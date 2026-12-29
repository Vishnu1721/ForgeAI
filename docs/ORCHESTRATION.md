# Agent orchestration (LangGraph)

`forgeai/graph.py` defines the RFQ → quotation workflow as a LangGraph `StateGraph` with a typed state
(`QuoteState`), durable checkpoints, and a human approval gate. Each RFQ gets one thread (`thread_id` = workflow run id,
derived from tenant + source id).

```mermaid
graph TD;
	__start__([<p>__start__</p>]):::first
	extract(extract)
	identify_customer(identify_customer)
	match_products(match_products)
	price_quote(price_quote)
	validate_inventory(validate_inventory)
	route_and_persist(route_and_persist)
	human_approval(human_approval)
	apply_decision(apply_decision)
	__end__([<p>__end__</p>]):::last
	__start__ --> extract;
	extract --> identify_customer;
	human_approval --> apply_decision;
	identify_customer -.-> __end__;
	identify_customer -.-> match_products;
	match_products --> price_quote;
	price_quote --> validate_inventory;
	route_and_persist -.-> __end__;
	route_and_persist -.-> human_approval;
	validate_inventory --> route_and_persist;
	apply_decision --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc

```

| Node | Kind | What it does |
|---|---|---|
| `extract` | **LLM (optional)** | Structured extraction with evidence verification. Falls back to the deterministic parser (see RFQ_INTELLIGENCE.md) |
| `identify_customer` | deterministic | CRM lookup and duplicate check. Ends the run if the customer is unknown (API returns 422) |
| `match_products` | deterministic | Hybrid search per line (see SEARCH.md) |
| `price_quote` | deterministic | Pricing engine, integer cents |
| `validate_inventory` | deterministic | Stock check and compatible alternatives (never substituted) |
| `route_and_persist` | deterministic | Status routing (clarification / review / approval), persists RFQ, quote, lines and approval request idempotently |
| `human_approval` | **interrupt** | Pauses the run until a human decides |
| `apply_decision` | deterministic | Applies approve/reject with audit |

## Guarantees

* **Language models never decide money, stock or authorization.** Only `extract` can call a model, and its output is
  verified against the request text.
* **Agents can't self-approve.** `human_approval` resumes only with an HMAC-signed *grant* that the approval API mints
  after RBAC and four-eyes checks. The grant is bound to quote, decision, actor and role, and expires after 5 minutes.
  The node checks the grant again (signature, role ≥ manager for escalations, actor ≠ submitter). A forged, altered,
  expired, wrong-quote, under-privileged or self-approval grant is refused, and the run stays paused (tested).
* **Durable checkpoints.** PostgreSQL uses `langgraph-checkpoint-postgres` in a dedicated `langgraph` schema (kept out of
  Alembic's scope). SQLite uses `langgraph-checkpoint-sqlite` in a sidecar file (`<FORGE_DB>.checkpoints.sqlite` or
  `FORGE_GRAPH_DB`). A paused approval survives restarts.
* **Retries resume, not restart.** If a node fails, the API returns 503 and the run becomes `retryable`. Re-posting the
  same RFQ (same `source_id`) resumes at the failed node: completed nodes, including any LLM call, are not repeated
  (tested with a flaky pricing node). Leases keep two workers from driving one run. Replays of a completed RFQ return
  the existing quote.
* **Real traces.** Every node execution is written to `agent_steps` (attempt, sequence, duration, status, summary, tool
  calls such as `catalog.hybrid_search`, `openai.chat.completions` with tokens, `erp.inventory`). Quote and workflow views
  read that table. `GET /api/workflows/{id}` also returns the pending interrupt and the LangGraph checkpoint history.
  `GET /api/workflows/graph` returns the Mermaid diagram above.

## Run states

`running` → `awaiting_approval` (paused at `human_approval`) → `completed`, or `retryable` (node failure), or
`needs_customer` (customer unidentified). Quotes created before this phase (seed data) keep using the direct
approval path.

## Not included

There is no free-form "agent loop" or tool-calling LLM planner. Every transition is an explicit edge, which keeps
execution auditable. Phase 7 exposes the same deterministic tools over MCP, and Phase 8 moves post-approval steps
(send, order, inventory) into Temporal workflows.
