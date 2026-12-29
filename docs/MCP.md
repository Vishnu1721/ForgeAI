# MCP integration

ForgeAI exposes its sales tools through the [Model Context Protocol](https://modelcontextprotocol.io). It also ships an
MCP client that in-app agents use (`forgeai/mcp_client.py`).

## Tools

| Tool | Permission | Kind | Purpose |
|---|---|---|---|
| `search_catalog(description, unit)` | `catalog:read` | read | Hybrid search with unit/spec checks and explanations |
| `check_inventory(sku)` | `catalog:read` | read | On-hand, reserved, available |
| `estimate_price(sku, customer_id, quantity)` | `customer:read` | read | Non-binding customer price (cost/margin only with `cost:read`) |
| `get_customer(customer_id)` | `customer:read` | read | CRM profile and contract prices |
| `get_quote(quote_id)` | `quote:read` | read | Status, lines, issues, open questions |
| `list_pending_approvals()` | `quote:approve` (managers) | read | Escalated quotes with reasons |
| `extract_rfq(text)` | `rfq:create` | read | Evidence-backed extraction preview (persists nothing) |
| `create_rfq_draft(text, source_id, customer_id?, sender_email?)` | `rfq:create` | write, idempotent | Runs the LangGraph workflow and creates a **draft** |

There is intentionally **no approve, send or order tool**. Agents can prepare work, but commercial commitments stay
with humans (see ORCHESTRATION.md).

## Transports and tenant context

| Transport | Identity | Use |
|---|---|---|
| Streamable HTTP `POST /mcp/` | `Authorization: Bearer <access token>` (same JWTs as the API) | Remote MCP clients. Stateless JSON responses |
| stdio `python mcp_server.py` | Operator-fixed `FORGE_MCP_TENANT` / `FORGE_MCP_ROLE` (default `sales`) | Local desktop clients |
| In-process | The calling user's principal | ForgeAI's own agents, `/api/agent/*` |

Tool arguments never select the tenant. Cross-tenant identifiers return "not found".

Example desktop-client configuration (stdio):

```json
{
  "mcpServers": {
    "forgeai": {
      "command": "/path/to/forgeai/.venv/bin/python",
      "args": ["/path/to/forgeai/mcp_server.py"],
      "env": { "FORGE_MCP_TENANT": "demo", "FORGE_MCP_ROLE": "sales", "DATABASE_URL": "postgresql://..." }
    }
  }
}
```

HTTP: obtain an access token with `POST /api/auth/login`, then point an MCP client at `http://localhost:8000/mcp/` with
that bearer token. Requests without a valid token get `401` before reaching the MCP layer.

## Guardrails

* **Authorization:** each tool checks its RBAC permission on the server. Denials are errors, audited, and never retried.
* **Timeouts:** every call is time-boxed (`FORGE_MCP_TOOL_TIMEOUT`, default 10 s; 30 s for `extract_rfq`, 60 s for
  `create_rfq_draft`). A timed-out call returns an error right away. The worker thread finishes in the background, and
  its database transaction is unaffected.
* **Rate limit:** `FORGE_MCP_RATE_PER_MINUTE` (default 120) per principal.
* **Tracing:** each call writes an `audit_logs` row (`action=mcp_tool_call`) with status (`ok`, `denied`, `timeout`,
  `error`), duration, transport, a trace id and arguments (long strings truncated). The trace id is returned to the client.

## Client

`ForgeMCPClient` (in-process, HTTP or stdio) does the following:

* **discovers** tools, schemas and annotations;
* **validates** calls: unknown tools and missing or unexpected arguments are rejected before anything is sent;
* **applies a client-side timeout** and **retries transport failures with backoff only for read-only or idempotent tools**.
  Tool errors (forbidden, not found) are never retried;
* **records** every call (tool, status, attempts, duration, server trace id).

**Settings → Agent tools (MCP)** in the UI lists the discovered tools, marks which ones your role may use, and lets you
invoke them. The calls go through `GET /api/agent/tools` and `POST /api/agent/tools/call`.

## Tests

`tests/test_mcp.py` covers the following: discovery returns exactly these tools; reads with cost redaction; authorization;
tenant isolation across transports; idempotent drafts that never approve; enforced, traced timeouts; audit redaction;
client retry and validation against a mock session; the REST facade; HTTP with no, forged and valid tokens; a real stdio
subprocess.
