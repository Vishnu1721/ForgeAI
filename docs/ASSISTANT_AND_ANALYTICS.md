# Sales assistant and analytics

## Sales assistant (`forgeai/assistant.py`, UI: **Sales assistant**)

A conversational front end for the same tools an MCP agent uses. Each message goes through
**plan → validate → execute tools → grounded reply**.

| Ask | Intent | MCP tools |
|---|---|---|
| "Find 316 stainless wire" | search | `search_catalog` (each unit if none given) |
| "Is SKU-002 in stock?" | stock | `check_inventory` |
| "Price 500 kg of sodium chloride for Acme" | price | `search_catalog`, `estimate_price`, `check_inventory` |
| "what about 200 kg?" | price (uses context) | as above |
| "Tell me about Midwest Chemicals" | customer | `get_customer` |
| "Status of Q-2026-000012?" | quote_status | `get_quote` |
| "Show pending approvals" | pending | `list_pending_approvals` (managers) |
| "Draft a quote for Acme: 25 kg of X, 10 L of Y" | draft | a proposal; `create_rfq_draft` only after the user confirms |

**Safety**

* **Same permissions as the user.** Tools run through the in-process MCP client as the signed-in principal, with
  tenant scoping, RBAC, rate limits, timeouts and the MCP audit trail. Sales reps get no cost, margin or floor data
  (`estimate_price` also drops approval reasons, whose text quotes margins).
* **Read and propose only.** The assistant has no approve, send or order tools. A draft needs explicit confirmation
  in the UI. It's idempotent (`source_id = assistant-<conversation>-<proposal>`), creates a draft that goes through
  the normal pipeline, and the draft then waits for human review.
* **Grounded replies.** Every number in a reply comes from a tool result; replies are templated, not generated.
  Estimates are labelled non-binding, and suggestions aren't approved substitutes.
* **Planner.** The default planner is deterministic (keywords, quantity/unit/SKU/quote-number parsing, customer name
  or code matching, follow-up context). With `OPENAI_API_KEY` set (and `FORGE_ASSISTANT_LLM` not `off`), an LLM can
  propose the plan as strict JSON from the user's message only, never tool output. The plan is then validated:
  * customers must exist and SKUs must appear in the message;
  * descriptions and quantities must be grounded in the message text;
  * draft lines must be copied verbatim from the message.

  Invalid plans fall back to the deterministic planner.
* **Private conversations.** Conversations belong to their author (tenant and actor); others get 404.

API: `POST /api/assistant/messages`, `GET /api/assistant/conversations[/{id}]`,
`DELETE /api/assistant/conversations/{id}`, `POST /api/assistant/conversations/{id}/confirm` (`rfq:create`).
Rate limit: 60 messages per minute per user.

**Limits.** The deterministic planner understands only the intents above and the units kg, L and m. Without an LLM,
unusual phrasing gets the help reply. The assistant doesn't negotiate, compare competitors or remember across
conversations.

## Order lifecycle (`forgeai/orders.py`)

`reserved → shipped → delivered`. `cancelled` is allowed only while reserved and before the order is transferred to
the ERP; it releases inventory.

* Transitions are idempotent, audited and carry the time they happened. Delivery can't precede shipment.
* Managers act from the Orders page (`order:fulfil`, `POST /api/orders/{id}/{ship|deliver|cancel}`).
* **ERP events:** the `erp/order_status` sync job applies shipments and deliveries recorded in the ERP, using the ERP's
  timestamps. In the mock ERP, `POST /_admin/sales-orders/{number}/status` simulates warehouse events.
* Migration 0007 adds `shipped_at`, `delivered_at` and `cancelled_at`, and maps the legacy `confirmed` status to
  `reserved`.

## Analytics (`forgeai/analytics.py`, `GET /api/analytics/overview`, `GET /api/analytics/revenue.csv`)

| Metric | Definition |
|---|---|
| Booked | Order value when the order is created (customer acceptance), before cancellations |
| Recognized | Order value when the order is **delivered** (simplified point-in-time recognition) |
| Cancelled | Order value cancelled in the period |
| Backlog | Booked, not delivered and not cancelled, at a point in time |
| Win rate | ordered ÷ (ordered + rejected + expired), for quotes created in the range |
| Funnel | Quotes created in the range → approved → sent → ordered → delivered |
| Cycle times | Median and p90 hours: draft→approval, approval→sent, sent→order, order→delivery |
| Weighted pipeline | Open quote value × illustrative stage weights (review 10%, approval 20%, approved 40%, sent 50%) |

* **Invariant (tested):** `backlog_end = backlog_start + booked − cancelled − recognized` for every period.
* Filters: date range (up to 3 years; daily granularity up to 400 days), day, week or month, customer, segment, region.
* Recognized gross profit and margin are shown only to roles with `cost:read`.
* Results are cached per tenant for 60 s and invalidated by any tenant write.

**Simplifications (not accounting advice).** There are no partial deliveries, returns, credit notes, rebates, taxes,
FX or multi-element arrangements. Revenue is recognized in full at delivery. Stage weights are illustrative, not a
trained forecast. The demo seed generates a fulfilment history (older orders delivered, recent ones shipped or
reserved, about 4% cancelled), so the charts have real shape.
