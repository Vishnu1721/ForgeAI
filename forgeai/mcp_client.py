"""MCP client used by ForgeAI agents (and usable against any MCP server).

* **Discovery:** ``discover()`` lists tools with their JSON schemas and annotations.
* **Safety:** only discovered tools can be called. Arguments are checked against the schema's required fields and
  properties. Each call has a timeout.
* **Retries:** transient failures (timeouts, transport errors) are retried with backoff, and **only** for tools that
  declare ``readOnlyHint`` or ``idempotentHint``.
* **Tracing:** every call is kept in ``calls`` (tool, status, attempts, duration, server trace id).

Transports: in-process (shares the user's principal with the in-app server), streamable HTTP (bearer token), stdio.
"""
from __future__ import annotations

import json
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, AsyncIterator

import anyio
from mcp import ClientSession


@dataclass
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    read_only: bool
    idempotent: bool

    @property
    def retryable(self) -> bool:
        return self.read_only or self.idempotent


@dataclass
class ToolResult:
    tool: str
    ok: bool
    data: Any = None
    error: str | None = None
    attempts: int = 1
    duration_ms: float = 0.0
    trace_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"tool": self.tool, "ok": self.ok, "data": self.data, "error": self.error, "attempts": self.attempts,
                "duration_ms": self.duration_ms, "trace_id": self.trace_id}


class ToolCallError(RuntimeError):
    pass


@dataclass
class ForgeMCPClient:
    session: ClientSession
    timeout: float = 15.0
    retries: int = 2
    tools: dict[str, ToolSpec] = field(default_factory=dict)
    calls: list[dict[str, Any]] = field(default_factory=list)

    # ------------------------------------------------------------ construction

    @classmethod
    @asynccontextmanager
    async def in_process(cls, principal, **kwargs) -> AsyncIterator["ForgeMCPClient"]:
        """Connect to the in-app server; tools execute with ``principal`` (tenant and role)."""
        from mcp.shared.memory import create_connected_server_and_client_session

        from forgeai.mcp_server import _principal_override, server

        token = _principal_override.set(principal)
        try:
            async with create_connected_server_and_client_session(server, read_timeout_seconds=timedelta(seconds=90)) as session:
                client = cls(session=session, **kwargs)
                await client.discover()
                yield client
        finally:
            _principal_override.reset(token)

    @classmethod
    @asynccontextmanager
    async def http(cls, url: str, token: str, **kwargs) -> AsyncIterator["ForgeMCPClient"]:
        from mcp.client.streamable_http import streamablehttp_client

        async with streamablehttp_client(url, headers={"Authorization": f"Bearer {token}"}) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                client = cls(session=session, **kwargs)
                await client.discover()
                yield client

    @classmethod
    @asynccontextmanager
    async def stdio(cls, command: str, args: list[str], env: dict[str, str] | None = None, **kwargs) -> AsyncIterator["ForgeMCPClient"]:
        from mcp.client.stdio import StdioServerParameters, stdio_client

        async with stdio_client(StdioServerParameters(command=command, args=args, env=env)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                client = cls(session=session, **kwargs)
                await client.discover()
                yield client

    # ------------------------------------------------------------ discovery

    async def discover(self) -> dict[str, ToolSpec]:
        listed = await self.session.list_tools()
        self.tools = {}
        for t in listed.tools:
            ann = t.annotations
            self.tools[t.name] = ToolSpec(name=t.name, description=t.description or "", input_schema=t.inputSchema or {},
                                          read_only=bool(ann and ann.readOnlyHint), idempotent=bool(ann and ann.idempotentHint))
        return self.tools

    def catalog(self) -> list[dict[str, Any]]:
        return [{"name": t.name, "description": t.description, "read_only": t.read_only, "idempotent": t.idempotent,
                 "parameters": t.input_schema.get("properties", {}), "required": t.input_schema.get("required", [])}
                for t in self.tools.values()]

    # ------------------------------------------------------------ calls

    def _validate(self, spec: ToolSpec, arguments: dict[str, Any]) -> None:
        props = spec.input_schema.get("properties", {})
        missing = [r for r in spec.input_schema.get("required", []) if r not in arguments]
        unknown = [k for k in arguments if props and k not in props]
        if missing or unknown:
            raise ToolCallError(f"Invalid arguments for {spec.name}: missing={missing} unknown={unknown}")

    async def call(self, name: str, arguments: dict[str, Any] | None = None, timeout: float | None = None) -> ToolResult:
        arguments = arguments or {}
        spec = self.tools.get(name)
        if spec is None:
            raise ToolCallError(f"Unknown tool: {name}")
        self._validate(spec, arguments)
        attempts = self.retries + 1 if spec.retryable else 1
        started = time.perf_counter()
        last_error = "unknown error"
        result: ToolResult | None = None
        for attempt in range(1, attempts + 1):
            try:
                with anyio.fail_after(timeout or self.timeout):
                    response = await self.session.call_tool(name, arguments)
            except TimeoutError:
                last_error = f"client timeout after {timeout or self.timeout:g}s"
            except Exception as exc:  # transport failure
                last_error = f"{type(exc).__name__}: {exc}"[:300]
            else:
                text = " ".join(getattr(c, "text", "") for c in response.content).strip()
                if response.isError:
                    error = re.sub(r"^Error executing tool \w+: ", "", text) or "tool error"
                    result = ToolResult(tool=name, ok=False, error=error, attempts=attempt)
                    break  # tool-level errors (forbidden, not found, validation) are not retried
                payload = response.structuredContent
                if payload is None and text:
                    try:
                        payload = json.loads(text)
                    except ValueError:
                        payload = text
                if isinstance(payload, dict) and set(payload) == {"result"}:
                    payload = payload["result"]
                result = ToolResult(tool=name, ok=True, data=(payload or {}).get("data") if isinstance(payload, dict) else payload,
                                    trace_id=(payload or {}).get("trace_id") if isinstance(payload, dict) else None, attempts=attempt)
                break
            if attempt < attempts:
                await anyio.sleep(min(2.0, 0.2 * 2 ** (attempt - 1)))
        if result is None:
            result = ToolResult(tool=name, ok=False, error=last_error, attempts=attempts)
        result.duration_ms = round((time.perf_counter() - started) * 1000, 2)
        self.calls.append(result.as_dict() | {"arguments": {k: (v[:80] if isinstance(v, str) else v) for k, v in arguments.items()}})
        return result
