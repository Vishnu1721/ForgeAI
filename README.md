# ForgeAI — industrial sales automation prototype

Independent Poka Labs-inspired demo, not affiliated with Poka Labs.

## Run locally (macOS/Linux)

```sh
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app:app --reload            # SQLite at ./forgeai.db, migrated and seeded automatically
```

PostgreSQL + pgvector + Redis (recommended):

```sh
docker compose up -d db redis
export DATABASE_URL=postgresql://forgeai:forgeai-local-only@127.0.0.1:5432/forgeai REDIS_URL=redis://127.0.0.1:6379/0 FORGE_SEED=demo
uvicorn app:app --reload
```

Open http://localhost:8000/docs for the API. See [docs/DATABASE.md](docs/DATABASE.md) for the schema, seed data,
SQLite→PostgreSQL migration and backup/recovery. Copy `.env.example` for configuration.

Optional AI: export OPENAI_API_KEY before launching (OPENAI_MODEL defaults to gpt-4o-mini) to use structured-output extraction. Without a key, the deterministic parser handles emails, bullet lists and common line formats. Every extracted line must be backed by verbatim evidence, and unclear quantities or units become clarification questions. See [docs/RFQ_INTELLIGENCE.md](docs/RFQ_INTELLIGENCE.md). Product matching uses explainable hybrid search (SKU, keyword, fuzzy, pgvector semantic) with strict unit and specification checks. See [docs/SEARCH.md](docs/SEARCH.md). The pipeline runs as a LangGraph state graph with durable checkpoints and a human approval gate that agents cannot bypass. See [docs/ORCHESTRATION.md](docs/ORCHESTRATION.md). Eight sales tools are available over MCP (stdio, authenticated HTTP at `/mcp/`, and in-process for ForgeAI's own agents). See [docs/MCP.md](docs/MCP.md). After approval, sending, customer decisions, order creation and confirmations run as an idempotent fulfillment workflow on Temporal (or an inline engine when Temporal isn't configured). See [docs/WORKFLOWS.md](docs/WORKFLOWS.md). Prices come from a deterministic, explainable engine (integer cents, price waterfall, volume tiers, contracts with validity, versioned policies, stale-quote detection and revisions that require reapproval). See [docs/PRICING.md](docs/PRICING.md). Optional ERP/CRM integration runs against two separate local mock services (stand-ins, not vendor systems) through adapters with timeouts, retries, circuit breakers, incremental sync, idempotent order push and reconciliation. See [docs/INTEGRATIONS.md](docs/INTEGRATIONS.md). Approved quotations produce deterministic PDFs, stored immutably when sent, using tenant-editable sandboxed templates. Email goes to a local Mailpit capture server only (never real recipients) and is re-gated on approval at delivery time. See [docs/DOCUMENTS.md](docs/DOCUMENTS.md). A conversational **sales assistant** answers product, stock, price and quote questions through the same permission-checked MCP tools and can only *propose* drafts. **Analytics** separate bookings from revenue recognized at delivery, with backlog, funnel and cycle times. See [docs/ASSISTANT_AND_ANALYTICS.md](docs/ASSISTANT_AND_ANALYTICS.md). **Observability**: JSON logs with request and trace ids (secrets redacted), Prometheus metrics, and OpenTelemetry traces from the API through Temporal workers to email delivery, viewable in Jaeger. See [docs/OBSERVABILITY.md](docs/OBSERVABILITY.md). The OpenAI path is tested with a mocked client only. Do not submit confidential data.

## Enterprise frontend (Next.js)

A Next.js 16 + TypeScript + Tailwind + shadcn/ui workspace lives in `frontend/` with 15 pages
(overview, RFQ inbox, processing workspace, quotations, catalog, customers, guided selling, pricing,
approvals, orders, outbox, workflow monitor, analytics, audit logs, settings). It talks only to its own
origin; `/api/*` is proxied at request time to `FORGE_API_URL` (default `http://127.0.0.1:8000`).

```sh
uvicorn app:app --port 8000            # backend (terminal 1)
cd frontend && npm ci && npm run dev    # http://localhost:3000 (terminal 2)
npm run lint && npm run typecheck && npm run build
npx playwright install chromium && npm run e2e   # starts a fresh backend + production build
```

The original single-file UI at http://localhost:8000 is kept until the new frontend is accepted.

## Demo walkthrough
1. Select demo-sales and Acme; process the prefilled request.
2. Review items and pricing (API monetary amounts are integer USD cents).
3. Approve, send to simulated outbox, then accept to reserve inventory and create order.
4. Switch to demo-manager to update a product cost. A stale quote cannot be sent if recalculation changes its line prices.
5. Try an unknown product to trigger clarification. Try 1000 kg of a product with Globex to trigger margin approval.
6. Switch to other-sales to see a separate tenant. Inspect audit, orders and outbox.

## Tests
`pytest -q` runs on an isolated SQLite database. PostgreSQL + Redis integration: `FORGE_TEST_DATABASE_URL=postgresql://... FORGE_TEST_REDIS_URL=redis://... pytest -q` (the schema is dropped and recreated). Tests cover the quote lifecycle, tenant isolation, constraints, rollback, concurrent order conversion, inventory races, seed reproducibility, migrations and the legacy importer. They also include:
- an API sweep: every route rejects anonymous calls, other tenants get 404, the role matrix holds, and no cost or margin data reaches the sales role
- the CLI tools
- the scenario evaluation gates

Coverage: `pytest --cov=forgeai --cov=mock_services` (86% in-process; the CLI tools and the evaluator run in subprocesses and aren't counted). Scenario evaluation: `python -m forgeai.evaluation` (see [docs/EVALUATION.md](docs/EVALUATION.md)). Frontend: `cd frontend && npx playwright test` covers end-to-end flows, axe WCAG 2 A/AA checks on every page, keyboard skip-link navigation and a mobile viewport.

## Architecture and limitations
FastAPI (package `forgeai/`) serves the REST API, the MCP server (`/mcp/`) and the legacy UI. The Next.js app in `frontend/` is the primary UI. SQLAlchemy 2 models with Alembic migrations persist tenant-scoped data in PostgreSQL (pgvector) or SQLite, and Redis caches reads and rate limits. Authentication uses argon2 passwords, short-lived JWTs and rotating refresh cookies, with RBAC (sales/manager/admin). RFQs run through a LangGraph graph: an evidence-verified extractor (OpenAI optional), deterministic hybrid product search, integer-cent pricing, inventory checks, and a human approval interrupt that only signed, authorized grants can resume. Catalog and customer data are seeded and can be synced from the local mock ERP/CRM services. Customer email is simulated, or captured locally by Mailpit (never sent to real recipients). Post-approval fulfillment runs on Temporal when configured. Scenario-based evaluation results are in docs/EVALUATION.md. Still pending: deployment hardening. Human review stays mandatory.
