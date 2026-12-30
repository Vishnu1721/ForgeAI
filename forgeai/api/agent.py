"""Agent tool endpoints: MCP discovery and invocation through the MCP client, with the caller's principal."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from forgeai.api.deps import Principal, auth
from forgeai.mcp_client import ForgeMCPClient, ToolCallError

router = APIRouter(prefix="/api/agent")


class ToolCall(BaseModel):
    tool: str = Field(min_length=1, max_length=64, pattern=r"^[a-z_]+$")
    arguments: dict[str, Any] = Field(default_factory=dict)


@router.get("/tools")
async def list_tools(p: Principal = Depends(auth)):
    """Tools discovered over MCP, with whether the caller is allowed to use each one."""
    from forgeai.mcp_server import TOOL_PERMISSIONS

    async with ForgeMCPClient.in_process(p) as client:
        return [t | {"permitted": p.can(TOOL_PERMISSIONS.get(t["name"], "-"))} for t in client.catalog()]


@router.post("/tools/call")
async def call_tool(body: ToolCall, p: Principal = Depends(auth)):
    """Invoke one MCP tool as the caller (authorization, tenant scoping, timeouts and auditing apply inside the server)."""
    if len(str(body.arguments)) > 25000:
        raise HTTPException(413, "Arguments too large")
    error: str | None = None
    async with ForgeMCPClient.in_process(p) as client:
        try:
            result = await client.call(body.tool, body.arguments)
        except ToolCallError as exc:  # raised outside the client's task group so FastAPI sees a plain HTTP error
            error = str(exc)
    if error:
        raise HTTPException(422, error)
    return result.as_dict()
