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

Optional AI: export OPENAI_API_KEY before launching (OPENAI_MODEL defaults to gpt-4o-mini) to use structured-output extraction. Without a key, the deterministic parser handles emails, bullet lists and common line formats. Every extracted line must be backed by verbatim evidence, and unclear quantities or units become clarification questions. See [docs/RFQ_INTELLIGENCE.md](docs/RFQ_INTELLIGENCE.md). Product matching uses explainable hybrid search (SKU, keyword, fuzzy, pgvector semantic) with strict unit and specification checks. See [docs/SEARCH.md](docs/SEARCH.md). The pipeline runs as a LangGraph state graph with durable checkpoints and a human approval gate that agents cannot bypass. See [docs/ORCHESTRATION.md](docs/ORCHESTRATION.md). The OpenAI path is tested with a mocked client only. Do not submit confidential data.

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
`pytest -q` runs on an isolated SQLite database. PostgreSQL + Redis integration: `FORGE_TEST_DATABASE_URL=postgresql://... FORGE_TEST_REDIS_URL=redis://... pytest -q` (the schema is dropped and recreated). Tests cover the quote lifecycle, tenant isolation, constraints, rollback, concurrent order conversion, inventory races, seed reproducibility, migrations and the legacy importer.

## Architecture and limitations
FastAPI (package `forgeai/`) serves the REST API and the legacy UI; SQLAlchemy 2 models with Alembic migrations persist tenant-scoped relational data in PostgreSQL (pgvector) or SQLite; Redis caches tenant-scoped reads. Optional OpenAI extraction uses validated Pydantic output. Product matching uses exact SKU/name and fuzzy string matching, not embeddings. Pricing uses integer cents and Decimal rounding, with seeded discounts and contract overrides. Quote lifecycle is explicit and persistent; send is simulated, not email. Catalog and customer data are mock ERP/CRM records. The `minimal` seed has five products and three customers per tenant; the `demo` seed has 300+ products, 30+ accounts and history across three tenants. Guidance is a rule-based candidate list, not a validated substitute recommendation. No real email, ERP/CRM connectors, document uploads, PDF quote export, Temporal, LangGraph, MCP, vector search, production authentication, comprehensive evaluations or cloud deployment are implemented. The browser exposes demo credentials intentionally; do not deploy publicly. No quote editing/versioning or full extraction completeness validation; human review is mandatory. Production work must add robust identity, authorization, audit timestamps, secure secrets, connector retries/outbox delivery, document ingestion, validation and expanded testing. This is a runnable vertical slice, not full feature parity.
