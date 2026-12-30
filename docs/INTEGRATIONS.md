# Enterprise integrations (mock ERP and CRM)

ForgeAI integrates with two **separate local services** that stand in for an ERP and a CRM. They have their own APIs,
auth schemes, data and failure modes, so the integration layer is exercised over real HTTP.

> These services are **not** SAP, Oracle, NetSuite, Dynamics, Salesforce, HubSpot or any other vendor product, and they
> don't emulate any vendor API. No real ERP or CRM connector is included. A real system would need its own adapter with
> the same methods as `MockERPAdapter` / `MockCRMAdapter`, plus vendor credentials.

| | Mock ERP (`mock_services/erp.py`) | Mock CRM (`mock_services/crm.py`) |
|---|---|---|
| Run | `uvicorn mock_services.erp:app --port 8101` | `uvicorn mock_services.crm:app --port 8102` |
| Auth | `Authorization: Bearer $MOCK_ERP_API_KEY` | `X-API-Key: $MOCK_CRM_API_KEY` |
| Data | item master (decimal-string costs, UOM codes), stock per warehouse, sales orders | accounts with contacts, activity timeline |
| Paging | offset `page_token`, `updated_since` | opaque `cursor`, `modified_since` |
| Writes | `POST /v1/sales-orders` with required `Idempotency-Key` (replay → same order; same key, different body → 422) | `POST /v1/activities` (same rules) |
| Faults | `POST /_admin/fault {mode: error, slow, flaky, drop, delay_ms, rate, remaining}` | same |
| State | in memory; set `MOCK_STATE_DIR` to persist JSON | same |

Datasets (`mock_services/data/*.json`) are generated from the deterministic demo seed by
`python -m forgeai.tools.export_mock_fixtures`. They include deliberate differences: 3 newer supplier costs, 3
ERP-only items, 1 discontinued item, stock split across warehouses, 2 CRM-only accounts, extra contacts and one renamed
account.

## ForgeAI side (`forgeai/integrations/`)

| Concern | Implementation |
|---|---|
| Timeouts | Pooled `httpx.Client` with connect (2 s) and read (`FORGE_INTEGRATION_TIMEOUT`, default 5 s) timeouts |
| Retries | `FORGE_INTEGRATION_RETRIES` (default 2) with exponential backoff and jitter, **only** for GETs and writes with an `Idempotency-Key`. Never retried: 4xx and auth failures |
| Circuit breaker | Per system: opens after `FORGE_BREAKER_THRESHOLD` consecutive failures (timeouts, connection errors, 5xx, 429); fails fast while open; one half-open probe after `FORGE_BREAKER_RESET_SECONDS`. Auth and validation errors don't trip it |
| Auth | Credentials from env, sent only as headers; never logged, returned by the status API or stored in run records |
| Mapping | Adapters convert vendor shapes into ForgeAI's model: decimal strings → integer cents (non-cent amounts are rejected), UOM codes, multi-warehouse stock, CRM tiers → discount tiers |
| Health | `GET /api/integrations/status`: mode, health, latency, circuit state, cursors, recent runs |

## Jobs

Every run is recorded in `integration_runs` with counts, duration and error kind.

| Job | What it does | Safety |
|---|---|---|
| `erp/items` | Incremental pull (cursor = last `updated_at`). Creates or updates products, list prices, active flags and categories. Cost changes go through `apply_cost_change`, which writes price history (`source=erp_sync`), audits and flags open quotes | Upsert by SKU. The cursor advances only after the transaction commits |
| `erp/stock` | Local stock = ERP available − quantities of local orders **not yet pushed** to the ERP | A sync never undoes a local deduction. Inventory rows are locked in the same order as order reservation |
| `erp/orders` | Pushes orders with `Idempotency-Key: forgeai-order-<id>` and stores the ERP order number | Retry after a dropped response → the ERP replays the same order (tested). Rejected orders are listed and don't block others; an outage stops the job |
| `crm/accounts` | Incremental pull of accounts and contacts. Unknown tiers are reported as warnings, never guessed | Upsert by customer code, contacts by email |
| `crm/activities` | Logs `order_placed` per order | Idempotent key per order |
| `reconcile` | Read-only drift report: missing items and products, cost, list price and stock mismatches, unpushed orders, ERP orders unknown to ForgeAI, order total and link mismatches, missing accounts, name and email differences | Up to 25 examples per section |

`full: true` (or CLI `--full`) ignores the cursors. Use it after a source-system restore, or when reconciliation shows
drift that an incremental sync can't see (the tests cover this case).

Known gap: an order pushed between the ERP stock read and the local write is briefly counted twice, until the next stock
sync (eventual consistency, documented rather than hidden).

## Running

```bash
uvicorn mock_services.erp:app --port 8101 &
uvicorn mock_services.crm:app --port 8102 &
export FORGE_ERP_URL=http://127.0.0.1:8101 FORGE_ERP_API_KEY=mock-erp-dev-key
export FORGE_CRM_URL=http://127.0.0.1:8102 FORGE_CRM_API_KEY=mock-crm-dev-key
uvicorn app:app --port 8000
python -m forgeai.integrations.sync --system all --reconcile          # once
python -m forgeai.integrations.sync --every 300                       # scheduled
```

With Docker: `docker compose --profile full up`, then set `FORGE_ERP_URL=http://mock-erp:8101` and
`FORGE_CRM_URL=http://mock-crm:8102` (plus keys) for the API.

In the UI, **Settings → Integrations** shows each connector's mode, health, latency and circuit state, plus recent runs.
Managers and admins (`integration:sync`) can **Sync now**, **Full resync** and **Reconcile**.

## Tests (`tests/test_integrations.py`)

* Circuit breaker transitions with a fake clock.
* Retry policy: GETs and idempotent writes only, never 4xx or auth; no credential in errors.
* Fail-fast while the circuit is open.
* Real timeout against a slow mock served by uvicorn.
* Incremental item sync with quote flagging.
* Stock that preserves unpushed deductions.
* Idempotent push, including a response dropped after commit.
* An outage that opens the circuit, then CRM accounts and activities.
* Reconciliation drift, API permissions and tenant scope, unconfigured mode.
* Bad credentials classified as auth errors rather than outages.
