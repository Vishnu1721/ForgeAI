# ForgeAI: agentic quoting for industrial distributors

ForgeAI reads a customer's request for quotation (an email, PDF, spreadsheet or pasted text) and turns it into a draft quotation. The draft is matched to the catalog, priced from policy and checked against stock. A person reviews and approves it; ForgeAI then sends it, books the order and tracks it through delivery. AI handles the unstructured parts: extraction and a conversational assistant. Prices, stock, approvals and money are handled by deterministic, audited code, and nothing reaches a customer without human approval.

Independent demo inspired by Poka Labs. Not affiliated with Poka Labs. All companies, products and the ERP/CRM systems are fictitious local stand-ins.

## Quick start

```bash
./scripts/start.sh          # lite: API + web UI, ~0.2 GB RAM, nothing else needed but Docker
open http://localhost:3000  # choose a demo role on the sign-in page
```

```bash
./scripts/start.sh full                    # + PostgreSQL/pgvector, Redis, Temporal + worker, mock ERP/CRM, Mailpit (~0.6 GB)
./scripts/start.sh full --observability    # + Jaeger and Prometheus
./scripts/smoke.sh                         # RFQ → approval → send → accept → order → ship → deliver
./scripts/start.sh stop
```

No API keys are needed. Set `OPENAI_API_KEY` to enable LLM extraction and assistant planning; without it, deterministic paths are used. To run without Docker, see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).


## Product design and screenshots

ForgeAI is organized around a sales representative's day: an incoming request, an evidence-backed extraction review, an explainable quotation, an approval decision, and tracked fulfillment. The **new Next.js workspace runs at http://localhost:3000**; the original FastAPI demo screen at :8000 is retained for backward compatibility.

The visual system uses a collapsible navigation rail, responsive content grids, status badges, actionable tables, approval confirmations, and role-aware views. Sales representatives can work with products and quote totals, while restricted internal cost and margin details remain unavailable to unauthorized roles. Read [Product design](docs/DESIGN.md) for page layout, user journeys, information hierarchy, interaction design, and acceptance criteria.

### Screenshots: input → processing → output

The screenshots should be **actual, reproducible browser captures**, not design mockups. Run the screenshot capture after the new frontend is running, and commit only scrubbed synthetic-data images. The README refers to `docs/screenshots/`; see [Screenshot capture guide](docs/SCREENSHOTS.md) for the exact pages, sample inputs, privacy checks, and capture workflow.

| Stage | View | Evidence |
|---|---|---|
| **Input** | [RFQ processing workspace](docs/SCREENSHOTS.md#required-captures) | Customer selection, pasted/email RFQ, document upload, extraction and clarification |
| **Processing** | [Evidence and match explanations](docs/SCREENSHOTS.md#required-captures) | Matched SKUs, source excerpts, specification validation, price waterfall |
| **Output** | [Quotation details and downloadable PDF](docs/SCREENSHOTS.md#required-captures) | Line items, quote version, human approval, customer-safe PDF |
| **UI** | [Overview and analytics](docs/SCREENSHOTS.md#required-captures) | Navigation, real KPI cards, status charts, fulfillment |

<!-- ForgeAI actual screenshot gallery: insert image links only after capture and review. -->
<!-- Example: ![RFQ processing input](docs/screenshots/02-rfq-input.png) -->

### Architecture at a glance

```mermaid
flowchart TB
  Customer["Customer RFQ<br/>email · PDF · spreadsheet · text"] --> Web["Next.js sales workspace"]
  Web --> API["FastAPI · JWT/RBAC · tenant-scoped API"]
  API --> RFQ["LangGraph RFQ pipeline"]
  RFQ --> Extract["Evidence-backed extraction<br/>LLM optional"]
  Extract --> Match["Hybrid product search<br/>SKU / fuzzy / vectors"]
  Match --> Pricing["Deterministic pricing<br/>contracts · discounts · stock"]
  Pricing --> Approve{"Human approval"}
  Approve -->|Approve| Fulfill["Temporal or inline fulfillment"]
  Approve -->|Clarify| Customer
  Fulfill --> PDF["Immutable quotation PDF"]
  Fulfill --> Email["Local Mailpit / simulated outbox"]
  Fulfill --> Order["Order · ship · deliver"]
  API --> DB[("PostgreSQL + pgvector<br/>or SQLite")]
  API --> MCP["Permission-checked MCP tools"]
  API --> ERP["Mock ERP & CRM adapters"]
  Fulfill --> DB
```

For deployment topology, data stores, trust boundaries and fallback modes, see [Architecture](docs/ARCHITECTURE.md). For the exact example RFQ and observed output, see [Demo scenarios](docs/DEMO.md).

## What it does

- **RFQ intake.** Email (with attachments), PDF, XLSX, CSV or text. Every extracted line is backed by verbatim evidence. Missing or ambiguous quantities, units, specs, customers and delivery details become clarification questions; they're never guessed. Prompt-injection attempts are flagged for human review.
- **Agent pipeline.** A LangGraph graph extracts the request, identifies the customer, matches products, prices them, validates inventory and routes the result. Checkpoints are durable, and approval is an interrupt that only a signed manager grant can resume.
- **Product matching.** Explainable hybrid search (SKU, keyword, fuzzy, pgvector semantic) with strict unit and specification checks. A schedule 80 request is never quoted as schedule 40.
- **Pricing.** An integer-cent waterfall: list or cost-plus price, customer tier, volume tier, discount cap, contracts. Policies are versioned and approval thresholds apply. Stale quotes are detected, and revisions need reapproval.
- **Human in the loop.** Four-eyes approval with role-based access (sales, manager, admin). Cost and margin are hidden from sales. Full audit trail.
- **Fulfillment.** Send (deterministic PDF and email), accept, order with inventory reserved, ERP push, ship, deliver. Each step is idempotent and runs on Temporal, or on an inline engine when Temporal isn't configured.
- **Integrations.** ERP and CRM adapters with retries, circuit breakers, incremental sync and reconciliation, running against local mock services. Email is captured by Mailpit and never sent to real recipients.
- **Sales assistant.** Answers product, stock, price and quote questions through permission-checked MCP tools, and can only *propose* drafts. ForgeAI also runs an MCP server (stdio and authenticated HTTP).
- **Analytics.** Bookings are kept separate from revenue recognized at delivery, alongside backlog, funnel and cycle times.
- **Operations.** Multi-tenant with PostgreSQL or SQLite, Redis, Alembic migrations, JSON logs with request and trace ids, Prometheus metrics, OpenTelemetry traces across API and workers.
- **Web app.** Next.js 16, 16 pages, accessible (axe-checked) and responsive.

## Quality

| Check | Result |
|---|---|
| Backend tests (pytest) | 348 passed on SQLite and on PostgreSQL 17 + Redis |
| Line coverage | 86% in-process. CLI tools and the evaluator run in subprocesses and aren't counted. |
| Scenario evaluation (170 labelled RFQs, deterministic mode) | Held-out set: 93.3% of scenarios pass, line precision 100% / recall 90.0%, 0 wrong-product lines, 0 guesses where it must ask, injection recall 100% with 0 false positives. Development set: 98.4%. |
| Assistant evaluation (30 scenarios) | 100% intent and slot accuracy (same author as the planner, so optimistic) |
| End-to-end (Playwright) | 20 passed, 1 skipped: workflows, axe WCAG 2 A/AA on every page, keyboard, mobile |
| CI | lint, tests on both databases, evaluation, frontend build, E2E, gitleaks, pip-audit, npm audit, Docker smoke test |

The method, failures and limitations are in [docs/EVALUATION.md](docs/EVALUATION.md).

```bash
pip install -r requirements-dev.txt && pytest -q          # backend
python -m forgeai.evaluation                              # scenario evaluation → eval/reports/
cd frontend && npm ci && npx playwright install chromium && npx playwright test
```

## Documentation

| | |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | Components, flows and trust boundaries |
| [Deployment](docs/DEPLOYMENT.md) | Profiles, configuration, production checklist, CI |
| [Demo scenarios](docs/DEMO.md) | Guided walkthrough with exact inputs |
| [Evaluation](docs/EVALUATION.md) | Datasets, metrics, results, known failures |
| [RFQ intelligence](docs/RFQ_INTELLIGENCE.md) · [Search](docs/SEARCH.md) · [Orchestration](docs/ORCHESTRATION.md) | The pipeline |
| [Pricing](docs/PRICING.md) · [Workflows](docs/WORKFLOWS.md) · [Documents](docs/DOCUMENTS.md) | Commercial logic and fulfillment |
| [Integrations](docs/INTEGRATIONS.md) · [MCP](docs/MCP.md) · [Assistant and analytics](docs/ASSISTANT_AND_ANALYTICS.md) | Interfaces |
| [Database](docs/DATABASE.md) · [Security](docs/SECURITY.md) · [Observability](docs/OBSERVABILITY.md) | Operations |

## Limitations

- **Integrations are mocks.** The ERP and CRM are local mock services, and email goes only to local capture. Real systems need new adapters.
- **The LLM path is barely tested.** It's tested with mocked clients, and the evaluation numbers are for deterministic mode only.
- **The evaluation data is synthetic.** Scenarios were written against a synthetic catalog. Real RFQs will be messier; label a sample of real requests before trusting the numbers.
- **Some prose isn't parsed.** The deterministic parser misses some phrasings (listed in EVALUATION.md). In those cases it asks for clarification instead of quoting.
- **No public deployment exists.** It hasn't been deployed publicly or load-tested, and the demo roles and tokens are for local use only (disabled in production).
- **The legacy UI is still served.** The original single-page UI remains at http://localhost:8000 until the new frontend is accepted.
