"""ForgeAI MCP server: eight business tools with authorization, tenant context, timeouts and tracing.

Transports
* **Streamable HTTP** at ``/mcp`` (mounted in the API): every request must carry ``Authorization: Bearer <token>``
  (the same JWT access tokens as the REST API). Tenant and role come only from that token.
* **stdio** (``python mcp_server.py``) for local MCP clients: the operator fixes the tenant and role through
  ``FORGE_MCP_TENANT`` / ``FORGE_MCP_ROLE`` (default ``sales``). Tool arguments never choose the tenant.
* **In-process** (``forgeai.mcp_client.ForgeMCPClient.in_process``): backend agents act with the calling user's principal.

Guardrails
* Each tool requires an RBAC permission. Cost and margin are removed unless the principal has ``cost:read``.
* There is deliberately **no approve, send or order tool**. Agents can draft quotations; humans approve them.
* Every call is time-limited (``FORGE_MCP_TOOL_TIMEOUT``, default 10 s; 60 s for drafting), rate-limited per principal and
  recorded in the audit log (tool, status, duration, redacted arguments, trace id).
"""
from __future__ import annotations

import logging
import os
import time
import uuid
from contextvars import ContextVar
from typing import Any, Callable

import anyio
from fastapi import HTTPException
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from sqlalchemy import select

from forgeai import cache
from forgeai import models as m
from forgeai import services as s
from forgeai.api.deps import Principal, ensure_ready
from forgeai.db import session_scope
from forgeai.extraction import extract_request
from forgeai.observability import metrics, tracing
from forgeai.pricing import price
from forgeai.search import hybrid_search, make_semantic
from forgeai.security import rate_limit

log = logging.getLogger("forgeai.mcp")

server = FastMCP(
    "ForgeAI",
    instructions=("Industrial sales tools for one tenant. Search the catalog, check stock, estimate prices, read customers and "
                  "quotations, extract RFQs and create draft quotations. Drafts always require human review; you cannot approve, "
                  "send or order. Product suggestions must be verified against stated specifications."),
    stateless_http=True,
    json_response=True,
    streamable_http_path="/",
)

TOOL_PERMISSIONS: dict[str, str] = {
    "search_catalog": "catalog:read",
    "check_inventory": "catalog:read",
    "estimate_price": "customer:read",
    "get_customer": "customer:read",
    "get_quote": "quote:read",
    "list_pending_approvals": "quote:approve",
    "extract_rfq": "rfq:create",
    "create_rfq_draft": "rfq:create",
}
SLOW_TOOLS = {"create_rfq_draft": 60.0, "extract_rfq": 30.0}
READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, destructiveHint=False, openWorldHint=False)

_principal_override: ContextVar[Principal | None] = ContextVar("forge_mcp_principal", default=None)
_stdio_principal: Principal | None = None


def tool_timeout(tool: str) -> float:
    base = float(os.getenv("FORGE_MCP_TOOL_TIMEOUT", "10"))
    return max(base, SLOW_TOOLS[tool]) if tool in SLOW_TOOLS else base


def current_principal(ctx: Context | None) -> tuple[Principal, str]:
    """Resolve (principal, transport). HTTP principals are set by the authenticating ASGI wrapper."""
    request = None
    if ctx is not None:
        try:
            request = ctx.request_context.request
        except (ValueError, LookupError):
            request = None
    principal = getattr(getattr(request, "state", None), "forge_principal", None) if request is not None else None
    if principal is not None:
        return principal, "http"
    if (override := _principal_override.get()) is not None:
        return override, "in_process"
    if _stdio_principal is not None:
        return _stdio_principal, "stdio"
    raise ToolError("Unauthenticated: no principal for this MCP session")


def _redact(arguments: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in arguments.items():
        if isinstance(v, str) and len(v) > 120:
            out[k] = v[:120] + f"... ({len(v)} chars)"
        else:
            out[k] = v
    return out


def _trace(principal: Principal, transport: str, tool: str, status: str, started: float, arguments: dict[str, Any], trace_id: str,
           error: str | None = None) -> None:
    duration = round((time.perf_counter() - started) * 1000, 2)
    metrics.MCP_CALLS.labels(tool, status, transport).inc()
    metrics.MCP_LATENCY.labels(tool).observe(duration / 1000)
    log.info("mcp tool=%s status=%s duration_ms=%s tenant=%s actor=%s transport=%s trace=%s", tool, status, duration, principal.tenant,
             principal.actor, transport, trace_id)
    try:
        with session_scope() as session:
            tid = s.tenant_id(session, principal.tenant)
            s.audit(session, tid, "mcp_tool_call", tool, principal.actor, principal.role, "mcp_tool",
                    {"status": status, "duration_ms": duration, "transport": transport, "trace_id": trace_id, "arguments": _redact(arguments),
                     **({"error": error[:300]} if error else {})})
    except Exception as exc:  # pragma: no cover - tracing must not break tool calls
        log.warning("mcp trace write failed: %s", type(exc).__name__)


async def _invoke(ctx: Context | None, tool: str, arguments: dict[str, Any], fn: Callable[[Principal], Any]) -> dict[str, Any]:
    with tracing.span(f"mcp.tool {tool}", **{"forgeai.tool": tool}) as span:
        try:
            return await _invoke_inner(ctx, tool, arguments, fn)
        except ToolError as exc:
            tracing.set_error(span, str(exc).split(":")[0])
            raise


async def _invoke_inner(ctx: Context | None, tool: str, arguments: dict[str, Any], fn: Callable[[Principal], Any]) -> dict[str, Any]:
    principal, transport = current_principal(ctx)
    trace_id = uuid.uuid4().hex[:16]
    started = time.perf_counter()
    permission = TOOL_PERMISSIONS[tool]
    if not principal.can(permission):
        await anyio.to_thread.run_sync(_trace, principal, transport, tool, "denied", started, arguments, trace_id, f"missing {permission}")
        raise ToolError(f"Forbidden: {tool} requires permission {permission}")
    allowed, retry = await anyio.to_thread.run_sync(rate_limit, f"mcp:{principal.tenant}:{principal.actor}",
                                                    int(os.getenv("FORGE_MCP_RATE_PER_MINUTE", "120")), 60)
    if not allowed:
        raise ToolError(f"Rate limit exceeded; retry in {retry}s")
    limit = tool_timeout(tool)
    try:
        with anyio.fail_after(limit):
            result = await anyio.to_thread.run_sync(lambda: fn(principal), abandon_on_cancel=True)
    except TimeoutError:
        await anyio.to_thread.run_sync(_trace, principal, transport, tool, "timeout", started, arguments, trace_id, f"exceeded {limit}s")
        raise ToolError(f"{tool} timed out after {limit:g}s") from None
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else (exc.detail or {}).get("message", "Request failed")
        await anyio.to_thread.run_sync(_trace, principal, transport, tool, "error", started, arguments, trace_id, detail)
        raise ToolError(detail) from None
    except ToolError as exc:
        await anyio.to_thread.run_sync(_trace, principal, transport, tool, "error", started, arguments, trace_id, str(exc))
        raise
    except Exception as exc:
        await anyio.to_thread.run_sync(_trace, principal, transport, tool, "error", started, arguments, trace_id, type(exc).__name__)
        raise ToolError(f"{tool} failed ({type(exc).__name__})") from None
    await anyio.to_thread.run_sync(_trace, principal, transport, tool, "ok", started, arguments, trace_id)
    return {"data": s.visible(result, principal.can("cost:read")), "trace_id": trace_id, "tenant": principal.tenant}


def _tid(session, p: Principal) -> int:
    ensure_ready()
    return s.tenant_id(session, p.tenant)


# ---------------------------------------------------------------- tool implementations (sync, tenant-scoped)

def _search(p: Principal, description: str, unit: str) -> dict[str, Any]:
    with session_scope() as session:
        tid = _tid(session, p)
        products = s.catalog(session, tid)
    r = hybrid_search(description, unit, products, make_semantic(products, session_scope, tid), limit=5)
    return {"decision": r["decision"], "reason": r["reason"], "selected": r["selected"], "confidence": r["confidence"],
            "candidates": [{"sku": c["product"]["id"], "name": c["product"]["name"], "unit": c["product"]["unit"], "stock": c["product"]["stock"],
                            "score": c["score"], "method": c["method"], "specs_verified": c["compatibility"]["verified"],
                            "explanation": c["explanation"]} for c in r["candidates"]],
            "rejected": r["rejected"],
            "note": "Suggestions are not approved substitutes; verify specifications with the customer."}


def _inventory(p: Principal, sku: str) -> dict[str, Any]:
    with session_scope() as session:
        product = s.get_product(session, _tid(session, p), sku)
        inv = product.inventory
        return {"sku": product.sku, "name": product.name, "unit": product.unit, "on_hand": inv.on_hand if inv else 0,
                "reserved": inv.reserved if inv else 0, "available": (inv.on_hand - inv.reserved) if inv else 0}


def _estimate(p: Principal, sku: str, customer_id: str, quantity: int) -> dict[str, Any]:
    if not 0 < quantity <= 1_000_000:
        raise ToolError("quantity must be between 1 and 1,000,000")
    with session_scope() as session:
        tid = _tid(session, p)
        estimate = price(s.product_dict(s.get_product(session, tid, sku)), quantity, s.customer_dict(s.get_customer(session, tid, customer_id)),
                         s.pricing_policy(session, tid))
    if not p.can("cost:read"):
        estimate.pop("approval_reasons", None)  # reason texts quote margins; approval_required is kept
    return {**estimate, "binding": False, "note": "Estimate only; quotations are created and approved through the workflow."}


def _customer(p: Principal, customer_id: str) -> dict[str, Any]:
    with session_scope() as session:
        return s.customer_dict(s.get_customer(session, _tid(session, p), customer_id))


def _quote(p: Principal, quote_id: str) -> dict[str, Any]:
    with session_scope() as session:
        q = s.get_quote(session, _tid(session, p), quote_id)
        d = s.quote_dict(q, p.can("cost:read"))
        intel = d.get("intelligence") or {}
        return {"id": d["id"], "number": d.get("number"), "status": d["status"], "customer": d["customer"], "total": d["total"],
                **({"cost": d["cost"]} if "cost" in d else {}), "items": d["items"], "issues": d["issues"],
                "questions": intel.get("questions", []), "valid_until": d.get("valid_until"), "created_at": d.get("created_at")}


def _pending(p: Principal) -> list[dict[str, Any]]:
    with session_scope() as session:
        tid = _tid(session, p)
        rows = session.scalars(select(m.Quote).where(m.Quote.tenant_id == tid, m.Quote.status == "approval")
                               .order_by(m.Quote.created_at.desc()).limit(50)).unique()
        out = []
        for q in rows:
            approval = session.scalars(select(m.Approval).where(m.Approval.quote_id == q.id, m.Approval.decision.is_(None))).first()
            out.append({"id": q.id, "number": q.number, "customer": q.customer.code, "total": q.total_cents,
                        "reasons": approval.reasons if approval else [], "submitted_by": q.created_by})
        return out


def _extract(p: Principal, text: str) -> dict[str, Any]:
    if not text.strip() or len(text) > 20000:
        raise ToolError("text must be 1-20,000 characters")
    extracted, mode = extract_request(text)
    return {"mode": mode, "lines": [i.model_dump() for i in extracted.items], "issues": extracted.issues, "questions": extracted.questions,
            "delivery": extracted.delivery.model_dump() if extracted.delivery else None,
            "customer": extracted.customer.model_dump() if extracted.customer else None, "injection_flags": extracted.injection_flags,
            "confidence": extracted.confidence}


def _draft(p: Principal, text: str, source_id: str, customer_id: str | None, sender_email: str | None) -> dict[str, Any]:
    from forgeai.workflow import process_rfq

    if not text.strip() or len(text) > 20000 or not source_id.strip() or len(source_id) > 200:
        raise ToolError("text must be 1-20,000 characters and source_id 1-200 characters")
    request = {"text": text, "source_id": f"mcp:{source_id}", "customer": customer_id, "sender_email": sender_email}
    q = process_rfq(p.tenant, request, actor=p.actor, role=p.role, channel="mcp")
    with session_scope() as session:
        cache.bump(_tid(session, p))
    return {"id": q["id"], "number": q.get("number"), "status": q["status"], "customer": q["customer"], "total": q["total"],
            "issues": q["issues"], "questions": (q.get("intelligence") or {}).get("questions", []),
            "next_step": "Human review required" if q["status"] != "clarification" else "Clarify with the customer"}


# ---------------------------------------------------------------- tool registrations

@server.tool(annotations=READ_ONLY)
async def search_catalog(description: str, unit: str, ctx: Context) -> dict:
    """Hybrid catalog search (SKU, keyword, fuzzy, semantic) with unit and specification checks. Returns ranked, explained candidates."""
    return await _invoke(ctx, "search_catalog", {"description": description, "unit": unit}, lambda p: _search(p, description, unit))


@server.tool(annotations=READ_ONLY)
async def check_inventory(sku: str, ctx: Context) -> dict:
    """On-hand, reserved and available stock for an exact SKU."""
    return await _invoke(ctx, "check_inventory", {"sku": sku}, lambda p: _inventory(p, sku))


@server.tool(annotations=READ_ONLY)
async def estimate_price(sku: str, customer_id: str, quantity: int, ctx: Context) -> dict:
    """Customer-specific, non-binding price estimate in integer cents (contract, tier and volume rules applied)."""
    return await _invoke(ctx, "estimate_price", {"sku": sku, "customer_id": customer_id, "quantity": quantity},
                         lambda p: _estimate(p, sku, customer_id, quantity))


@server.tool(annotations=READ_ONLY)
async def get_customer(customer_id: str, ctx: Context) -> dict:
    """CRM account profile: name, tier, segment, region, contacts and active contract prices."""
    return await _invoke(ctx, "get_customer", {"customer_id": customer_id}, lambda p: _customer(p, customer_id))


@server.tool(annotations=READ_ONLY)
async def get_quote(quote_id: str, ctx: Context) -> dict:
    """Quotation status, lines, issues and open clarification questions."""
    return await _invoke(ctx, "get_quote", {"quote_id": quote_id}, lambda p: _quote(p, quote_id))


@server.tool(annotations=READ_ONLY)
async def list_pending_approvals(ctx: Context) -> dict:
    """Quotations waiting for manager approval, with the reasons they were escalated (managers only)."""
    return await _invoke(ctx, "list_pending_approvals", {}, _pending)


@server.tool(annotations=READ_ONLY)
async def extract_rfq(text: str, ctx: Context) -> dict:
    """Extract evidence-backed lines, delivery terms, customer hints and clarification questions from RFQ text. Persists nothing."""
    return await _invoke(ctx, "extract_rfq", {"text": text}, lambda p: _extract(p, text))


@server.tool(annotations=ToolAnnotations(readOnlyHint=False, idempotentHint=True, destructiveHint=False, openWorldHint=False))
async def create_rfq_draft(text: str, source_id: str, ctx: Context, customer_id: str | None = None, sender_email: str | None = None) -> dict:
    """Run the RFQ workflow and create a DRAFT quotation (idempotent per source_id). Never approves, sends or orders."""
    return await _invoke(ctx, "create_rfq_draft", {"text": text, "source_id": source_id, "customer_id": customer_id},
                         lambda p: _draft(p, text, source_id, customer_id, sender_email))


# ---------------------------------------------------------------- HTTP transport (mounted at /mcp)

class MCPHttpApp:
    """ASGI app: authenticates the bearer token, then hands the request to a stateless streamable-HTTP session manager."""

    def __init__(self) -> None:
        self.manager = None

    async def __call__(self, scope, receive, send):
        from starlette.responses import JSONResponse

        if scope["type"] != "http":
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        from forgeai.api.deps import resolve_principal

        try:
            principal = await anyio.to_thread.run_sync(resolve_principal, headers.get("authorization", ""))
        except HTTPException as exc:
            await JSONResponse({"error": exc.detail}, status_code=exc.status_code, headers=exc.headers)(scope, receive, send)
            return
        if self.manager is None:
            await JSONResponse({"error": "MCP transport not started"}, status_code=503)(scope, receive, send)
            return
        scope.setdefault("state", {})["forge_principal"] = principal
        await self.manager.handle_request(scope, receive, send)

    def lifespan(self):
        """Async context manager to run inside the API lifespan (a fresh session manager per lifespan)."""
        from contextlib import asynccontextmanager

        from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

        @asynccontextmanager
        async def run():
            self.manager = StreamableHTTPSessionManager(app=server._mcp_server, json_response=True, stateless=True)
            async with self.manager.run():
                yield
            self.manager = None

        return run()


http_app = MCPHttpApp()


def main() -> None:
    """stdio entry point: the operator fixes tenant and role."""
    global _stdio_principal
    tenant = os.environ.get("FORGE_MCP_TENANT", "demo")
    role = os.environ.get("FORGE_MCP_ROLE", "sales")
    if role not in ("sales", "manager", "admin"):
        raise SystemExit("FORGE_MCP_ROLE must be sales, manager or admin")
    ensure_ready()
    _stdio_principal = Principal(tenant=tenant, role=role, actor=os.environ.get("FORGE_MCP_ACTOR", f"mcp-stdio:{tenant}"))
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
