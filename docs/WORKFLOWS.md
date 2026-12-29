# Durable fulfillment workflows (Temporal)

After a human approves a quotation, the steps that commit the business (send, order, deduct inventory,
confirm) run as the **QuoteFulfillment** workflow. RFQ-to-draft orchestration is LangGraph (see ORCHESTRATION.md);
fulfillment is Temporal.

```
send_quotation ──► wait for signal customer_decision (until the quote's validity ends)
                     ├─ accept ─► convert_to_order ─► send_order_confirmation ─► completed
                     ├─ reject ─► record_rejection ─► rejected
                     └─ timer  ─► expire_quote ─────► expired
```

| Piece | Where |
|---|---|
| Idempotent steps (DB) | `forgeai/fulfillment/activities.py` |
| Workflow + activity definitions | `forgeai/fulfillment/temporal_defs.py` (task queue `forgeai-fulfillment`) |
| Engines | `forgeai/fulfillment/engine.py`: `TemporalEngine` when `TEMPORAL_ADDRESS` is set, otherwise `InlineEngine` |
| Worker | `python -m forgeai.fulfillment.worker` |

## Guarantees: no duplicate orders, emails or inventory deductions

| Risk | Protection |
|---|---|
| Double start (button pressed twice, API retry) | Workflow id `quote-fulfillment-<quote>` with `USE_EXISTING` conflict policy; `send_quotation` returns the existing message when already sent |
| Duplicate quotation email | Unique outbox `idempotency_key = quote-send:<quote>:v<version>` |
| Activity retried after its transaction committed (lost ack) | `convert_to_order` returns the existing order (unique `orders.quote_id`) instead of deducting again (tested by failing *after* commit) |
| Double inventory deduction | Deduction and order insert share one transaction; inventory rows are locked (`FOR UPDATE` on PostgreSQL) |
| Duplicate or concurrent customer decisions | The workflow applies only the first `customer_decision` signal. Each API request tags its signal, so only the winning request gets 200 (concurrent accepts: one 200, the rest 409) |
| Duplicate confirmation email | Unique key `order-confirm:<order>` |
| Business failures retried forever | `InvalidState`, `StaleQuote`, `Expired`, `InsufficientInventory`, `OrderConflict` are **non-retryable**. Transient errors retry with exponential backoff (1 s → 30 s, 6 attempts) |
| Stale quotation | Sending re-validates validity and current prices (409 "Price changed; create new quote"); acceptance after expiry expires the quote |

## Running with Temporal

```bash
docker compose --profile full up -d temporal          # dev server; UI at http://localhost:8233
TEMPORAL_ADDRESS=localhost:7233 python -m forgeai.fulfillment.worker
TEMPORAL_ADDRESS=localhost:7233 uvicorn app:app        # API routes send/accept/reject through Temporal
```

Without `TEMPORAL_ADDRESS`, the inline engine runs the same steps synchronously, with bounded retries for transient errors.
It has no durable timers: expiry is enforced when a decision arrives. If `TEMPORAL_ADDRESS` is set but the server is
unreachable, the API returns 503 instead of silently switching engines. Quotes sent before Temporal was enabled have no
workflow, so their decisions are processed by the inline engine (the steps are idempotent either way).

The workflow monitor lists fulfillment runs (`f-<quote>`) with engine, status and last error. Temporal's own UI shows
event histories.

## Tests

`tests/test_fulfillment.py` covers both engines:

* **Inline engine:** idempotent replays, retry after commit, non-retryable inventory failure, customer rejection,
  stale price, expiry.
* **Temporal**, against a real local dev server with an in-process worker: end-to-end with duplicate start and
  signal, retry after commit, non-retryable failure, rejection signal, concurrent acceptance with exactly one winner.
* **Temporal time-skipping server:** a 30-day validity timer expires instantly.

Each case asserts exact counts of outbox messages, orders and inventory changes.
