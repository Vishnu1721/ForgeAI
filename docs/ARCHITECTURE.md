# Architecture

ForgeAI turns an industrial request for quotation (an email, uploaded document or portal text) into a priced, stock-checked draft quotation. It then routes the draft for human review and approval, and runs fulfillment (sending, acceptance, order, shipment, delivery) as a durable workflow. AI is used for extraction and conversation only. Prices, stock, approvals and money movements are deterministic code paths with audit trails.

```mermaid
flowchart LR
  subgraph Browser
    UI[Next.js 16 web app<br/>16 pages, shadcn/ui]
  end
  subgraph Web["web container :3000"]
    Proxy["/api/* same-origin proxy<br/>(header allowlist)"]
  end
  subgraph API["api container :8000 (FastAPI)"]
    REST[REST API<br/>JWT + RBAC + tenant scope]
    MCP["MCP server /mcp/<br/>8 sales tools"]
    Graph[LangGraph RFQ graph]
    Assist[Sales assistant<br/>read & propose only]
    Price[Pricing engine<br/>integer cents]
    Docs[PDF + email templates<br/>sandboxed Jinja]
    Obs[Logs · metrics · traces]
  end
  subgraph Data
    PG[(PostgreSQL + pgvector<br/>or SQLite)]
    Redis[(Redis<br/>or in-process)]
  end
  subgraph Fulfillment
    T[Temporal]:::opt
    W[Worker]:::opt
  end
  ERP[Mock ERP]:::opt
  CRM[Mock CRM]:::opt
  Mail[Mailpit<br/>local capture]:::opt
  LLM[OpenAI API]:::opt

  UI --> Proxy --> REST
  REST --> Graph --> Price
  REST --> Assist --> MCP
  Graph -. optional .-> LLM
  Assist -. optional .-> LLM
  REST --> PG
  REST --> Redis
  REST --> T --> W --> PG
  W --> Mail
  REST <--> ERP
  REST <--> CRM
  classDef opt stroke-dasharray: 4 3
```

Dashed components are optional. Without them, ForgeAI falls back to in-process equivalents: the inline workflow engine, the database as system of record, a simulated outbox and the deterministic extractor. The `lite` compose profile runs only `api` and `web`.

## Components

| Area | Code | Notes |
|---|---|---|
| HTTP API | `forgeai/main.py`, `forgeai/api/` | FastAPI. Every request gets a validated `X-Request-ID` and a trace id. Errors carry both. |
| Auth and RBAC | `forgeai/security.py`, `forgeai/api/deps.py` | argon2 passwords, 15-minute JWTs, rotating refresh cookies, roles `sales` / `manager` / `admin` with explicit permissions. Demo bearer tokens exist only outside production. |
| Tenancy | `forgeai/services.py` | Every query is filtered by `tenant_id`. Another tenant's ids return 404, never 403. Cost and margin fields are stripped for roles without `cost:read`. |
| RFQ intake | `forgeai/ingestion.py`, `forgeai/extraction.py` | TXT, CSV, XLSX, PDF and EML (OCR is optional). The deterministic parser is always available. The LLM extractor is optional, and every line it returns must quote verbatim evidence from the source. Prompt-injection phrases are flagged and force human review. |
| Orchestration | `forgeai/graph.py`, `forgeai/workflow.py` | LangGraph: extract → identify customer → match products → price → validate inventory → route and persist. Checkpoints live in PostgreSQL or SQLite. Approval is an interrupt that only a signed, authorized grant can resume. |
| Product search | `forgeai/search.py`, `forgeai/embeddings.py`, `forgeai/vector_store.py` | Hybrid ranking (SKU, keyword, fuzzy, pgvector or local embeddings). Units and stated specifications must match; a conflict produces a clarification question, never a substitution. |
| Pricing | `forgeai/pricing.py` | A deterministic waterfall: list or cost-plus price, customer tier, volume tier, discount cap, contract price, then manual override (revisions only). Integer cents throughout. Approval is required below the minimum margin, when the discount cap applies, when an override lowers the price, or above the total threshold. Policies are versioned. Stale quotes are detected and revisions need reapproval. |
| Fulfillment | `forgeai/fulfillment/` | Approve → send → accept → order (reserves inventory) → ERP transfer → confirmation email. Steps are idempotent and run on Temporal when `TEMPORAL_ADDRESS` is set, otherwise on the inline engine. |
| Orders and analytics | `forgeai/orders.py`, `forgeai/analytics.py` | Orders move reserved → shipped → delivered, or are cancelled. Bookings are kept separate from revenue recognized at delivery, with an enforced backlog invariant. |
| Integrations | `forgeai/integrations/`, `mock_services/` | ERP/CRM adapters with timeouts, retries, circuit breakers, incremental sync, idempotent order push and reconciliation. The only targets are the two local mock services. |
| Documents and email | `forgeai/documents/` | Deterministic ReportLab PDFs, stored immutably when sent. Templates are tenant-editable and sandboxed. Email is either simulated or delivered to an allowlisted local SMTP capture (Mailpit). |
| Assistant | `forgeai/assistant.py`, `forgeai/mcp_server.py` | Plans with the LLM (validated) or deterministically. It calls the same permission-checked MCP tools as the user and can only propose drafts, which a person must confirm. |
| Observability | `forgeai/observability/` | JSON logs with request, trace, tenant and actor ids and redacted secrets; Prometheus `/metrics`; OpenTelemetry spans from the API through Temporal workers to email, exported over OTLP when configured. |
| Evaluation | `forgeai/evaluation/`, `eval/` | 170 labelled RFQ scenarios and 30 assistant scenarios, with safety gates in CI. See [EVALUATION.md](EVALUATION.md). |

## Key flows

**RFQ to quote.**
1. `POST /api/rfq` (or an upload) runs the graph synchronously and returns a quote in one of these states:
   - `review`: a salesperson checks it
   - `approval`: a manager must approve; triggered by the margin, discount-cap, override or total rules
   - `clarification`: a question goes to the customer
2. Unknown customers return 422 with candidate accounts.
3. Duplicate requests are detected.

**Approval to delivery.**
1. A manager approves; the signed grant resumes the graph.
2. Sending generates the PDF and an outbox message. In the `full` profile the worker delivers it to Mailpit.
3. Acceptance creates an order, reserves inventory and pushes the order to the ERP.
4. Shipment and delivery come from the UI or from ERP status sync. Delivery recognizes revenue.

**Assistant.** Message → plan (intent and slots) → read-only MCP tool calls → answer. A draft quote is a proposal the user must confirm, and it then goes through the same RFQ graph and approval gates.

## Data

SQLAlchemy 2 models (`forgeai/models.py`) are migrated by Alembic (`migrations/`, applied automatically unless `FORGE_AUTO_MIGRATE=false`). Money is stored in integer cents. PostgreSQL with pgvector is recommended; SQLite is supported for development and the `lite` profile. LangGraph checkpoints live in a separate `langgraph` schema or SQLite file. See [DATABASE.md](DATABASE.md).

## Trust boundaries

- The browser talks only to the web origin, and the proxy forwards only allowlisted headers.
- The API trusts nothing from the client about tenant or role; both come from the verified token.
- LLM output is untrusted data: it's validated against a schema and must be backed by verbatim evidence. It can't set prices, approve or send.
- External systems (mock ERP/CRM, SMTP) are behind adapters with allowlists, timeouts and circuit breakers.
- Approval and sending can't be performed by agents or the assistant, only by authorized people.

See [SECURITY.md](SECURITY.md) for details and [DEPLOYMENT.md](DEPLOYMENT.md) for runtime topology.
