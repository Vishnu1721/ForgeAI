# ForgeAI repository audit (Phase 0)

Audited commit: `aae6968` (main, after PR #17).
Baseline measured locally (Python 3.12.16, disposable `FORGE_DB`):

| Check | Result |
|---|---|
| `pytest -q` | **21 passed**, 1 deprecation warning (starlette `BlockingPortal`) |
| `python evaluate.py` | precision 1.0, recall 1.0, clarification accuracy 1.0, matching accuracy 1.0 |
| Evaluation size | 6 extraction cases + 5 matching cases (too small to be statistically meaningful) |

## Architecture as found

* Flat Python modules at the repo root: `app.py` (FastAPI, ~200 lines), `extraction.py`, `matching.py`,
  `pricing.py`, `agents.py`, `connectors.py`, `analytics.py`, `quote_email.py`, `ingestion.py`, `mcp_server.py`, `evaluate.py`.
* Persistence: one SQLite file. Every table has the same shape `(tenant TEXT, id TEXT, data TEXT JSON)`,
  so the "schema" is really a key/value store. No foreign keys, constraints, indexes, timestamps or migrations.
* Auth: three static bearer tokens (`demo-sales`, `demo-manager`, `other-sales`) mapped to `(tenant, role)`.
* UI: a single `static/index.html` (inline CSS/JS), mounted at `/`.
* Seed data: 5 products and 3 customers per tenant, created as an import-time side effect of `app.py`.

## Findings

### Bugs and incomplete features
1. **The agent trace is hardcoded.** `agents.orchestrate` always returns the same `agent_trace` list,
   whatever actually ran. That is a fabricated trace.
2. **Self-approval.** A sales user can approve a quote in `review` that they created themselves.
   No approver identity is recorded.
3. **Audit records** have no timestamp, actor or details, and use random ids, so the order of events can't be recovered.
4. **Stale-price check only runs at `send`.** It compares whole dictionaries, including the nested `pricing`
   object, which is brittle. There are no validity dates, no versioning and no reprice flow ("create new quote" is the only option).
5. **`change_cost`** lists already-ordered quotes as "affected". It computes the recommended price with float `round`.
6. **`/api/guidance/{sku}`** suggests every product with the same unit as an "alternative" (for example ethanol for acetone).
   That is an unsafe substitution suggestion, and it also exposes internal cost.
7. **The deterministic parser** splits on commas, so `Steel sheet 304, 2mm` breaks. It supports only `kg/l/m` and integer quantities,
   with no `pcs/ea/ft/gal/...`.
8. **Email (`.eml`) ingestion rejects attachments**, and the scanned-PDF/OCR path doesn't exist.
9. **Duplicate detection** keys only on the client-supplied `source_id`. Identical RFQ content sent twice with new ids makes two quotes.
10. **Inside the workflow `try`**, an `HTTPException(409, 'lease lost')` is caught and re-raised as `503`.
11. **No quotation numbers, PDFs, real outbox delivery, or order status lifecycle** beyond `reserved`.
12. **The MCP server** imports `app` (which seeds the DB as an import side effect), takes its tenant from an env var, and exposes 3 tools.

### Security
1. **Demo tokens are the default credentials.** Production mode only checks that env tokens are long. There are no users,
   passwords, expiry or revocation, and token comparison uses a dict lookup rather than a constant-time compare.
2. **Internal cost and margin go to every role** (`/api/products`, `/api/quotes`, `/api/guidance`).
3. **No rate limiting, security headers or request-size middleware**, and CORS isn't configured explicitly.
4. **Uploads are validated by extension only** (no content sniffing). PDF decompression bombs are bounded only by page count.
5. **Sales users can read `/api/audit`.**
6. **The LLM call** uses raw `urllib` with no retry or backoff. Errors bubble up as a generic 503 (acceptable, but untyped).

### Concurrency
* SQLite `BEGIN IMMEDIATE` serializes writers, which is correct for one node. The workflow lease is time-based (300 s),
  with owner fencing on writes. On PostgreSQL this has to become row locks plus unique constraints.
* Inventory is decremented inside the same transaction as the order insert (good). Nothing stops a double order
  except the quote status check, and there is no unique constraint on `orders.quote_id`.

### Hardcoded business rules
* Units `kg/l/m`, match thresholds (`0.85`, gap `0.1`), customer discounts `5/10/15 %`, and stock `10000` are all hardcoded.
* Pricing policy defaults live in code, and volume discount is a single threshold rather than tiers.
* The tenants `demo`/`other` are hardcoded in `app.py` and `mcp_server.py`.

### Missing validation
* `RFQ.customer` isn't length-bounded. Path parameters (`table`, `action`, `sku`) are free strings.
* `catalog_search` has unbounded `description`/`unit` query parameters.
* `Cost.cost` has no upper bound.

### Dependencies
* `pytest` sits in the runtime `requirements.txt`. `pydantic`/`starlette` aren't pinned explicitly. There's no lock file and no dev/runtime split.
* `mcp` is a heavy runtime dependency even when the MCP server isn't used.

### Unimplemented integrations (README acknowledges these)
PostgreSQL, Redis, vector search, LangGraph, Temporal, real ERP/CRM, SMTP, PDF export and production auth are all
missing, along with observability, the frontend framework and E2E tests.

### Technical debt
* Dense one-line style, import-time side effects, generic `/api/{table}` route, JSON blobs instead of models.
* Tests use `tempfile.mktemp` (race-prone) and module-level environment mutation.
* README says "three automated API tests", which is stale.

## Development checklist

- [x] Phase 0: audit, baseline tests and benchmark recorded
- [ ] Phase 1: Next.js enterprise frontend (`feature/nextjs-enterprise-frontend`)
- [ ] Phase 2: SQLAlchemy/Alembic/PostgreSQL/pgvector/Redis + seed data (`feature/postgres-vector-infrastructure`)
- [ ] Phase 3: JWT auth, RBAC, tenant isolation, rate limiting (`feature/authentication-rbac`)
- [ ] Phase 4: advanced RFQ intelligence (`feature/advanced-rfq-intelligence`)
- [ ] Phase 5: hybrid product search (`feature/vector-hybrid-search`)
- [ ] Phase 6: LangGraph orchestration (`feature/langgraph-orchestration`)
- [ ] Phase 7: MCP client and server (`feature/mcp-agent-integration`)
- [ ] Phase 8: Temporal durable workflows (`feature/temporal-workflows`)
- [ ] Phase 9: advanced pricing engine (`feature/advanced-pricing-engine`)
- [ ] Phase 10: mock ERP/CRM services and adapters (`feature/enterprise-integration-services`)
- [ ] Phase 11: quotation PDFs and email automation (`feature/quotation-communication`)
- [ ] Phase 12: guided selling and analytics (`feature/guided-selling-analytics`)
- [ ] Phase 13: observability (`feature/observability`)
- [ ] Phase 14: comprehensive verification (`test/comprehensive-verification`)
- [ ] Phase 15: deployment and documentation (`chore/deployment-documentation`)
