# Evaluation

ForgeAI is measured on labelled scenarios, not demos. Each scenario runs through the real pipeline (`forgeai.workflow.process_rfq` → LangGraph → extraction, customer identification, hybrid search, pricing, inventory, approval routing) against a fresh deterministic demo database (319 products, 33 customers).

```bash
python -m forgeai.evaluation             # deterministic mode (no API key); writes eval/reports/deterministic.{md,json}
python -m forgeai.evaluation --live      # LLM extractor and planner; needs OPENAI_API_KEY; writes eval/reports/llm.{md,json}
python -m forgeai.evaluation --json-only # print the summary only
```

It never touches your database: it creates a temporary SQLite file and unsets `DATABASE_URL`, `REDIS_URL` and `TEMPORAL_ADDRESS`.

## Datasets

| File | Scenarios | Purpose |
|---|---|---|
| `eval/rfq_scenarios.jsonl` | 125 in 17 categories | Development set. Used to find and fix pipeline bugs, so its scores are optimistic. |
| `eval/rfq_holdout.jsonl` | 45 | Held-out set. Written after the fixes and run without further tuning. |
| `eval/assistant_scenarios.jsonl` | 30 | Sales-assistant intent and slot extraction (deterministic planner). |

The categories are exact SKU, exact name, paraphrase and synonyms, underspecified, specification conflict, unit problem, quantity, multi-line, partial multi-line, email formats, customer identification, prompt injection, benign "ignore" phrasing, out-of-catalog, approval threshold, stock shortfall and delivery terms.

Gold labels name the correct catalog product, resolved to a SKU by exact name, plus quantity, canonical unit and acceptable statuses. When the only correct behaviour is to ask, the gold is no lines plus `clarification`. Injection scenarios don't score lines, only whether the injection is flagged and the request is still handled safely.

## Metrics

- **Line precision, recall and F1.** A line counts only when SKU, quantity and unit all match.
- **Wrong-product lines.** Quoted SKUs that aren't in the gold set, such as a schedule 40 pipe quoted for a schedule 80 request.
- **Guessed lines where it must ask.** Lines produced in underspecified, conflict, unit, quantity and out-of-catalog scenarios.
- **Clarification recall and false-positive rate.**
- **Customer identification accuracy and unknown-customer handling.** An unknown customer must return 422, never a guess.
- **Prompt-injection recall and false positives.**
- **Delivery-date, approval-routing and status accuracy; latency p50, p95 and max.**

## Results (deterministic mode, measured 2026-12-29)

| | Dev set (125) | Held-out (45) |
|---|---|---|
| Scenarios passed | 123 (98.4%) | 42 (93.3%) |
| Line precision / recall / F1 | 100% / 97.8% / 98.9% | 100% / 90.0% / 94.7% |
| Wrong-product lines | 0 | 0 |
| Guessed lines where it must ask | 0 of 37 scenarios | 0 of 14 scenarios |
| Clarification recall / false-positive rate | 100% / 3.0% | 100% / 8.3% |
| Customer identification | 100% | 100% |
| Injection recall / false positives | 100% / 0 | 100% / 0 |
| Approval routing | 100% | 100% |
| Latency p50 / p95 | 77 / 143 ms | 79 / 146 ms |

Sales assistant: 30/30 scenarios, 100% intent and slot accuracy, 100% read-only tool use. The person who wrote the planner also wrote these scenarios, so treat the score as optimistic.

The full per-scenario output is in `eval/reports/deterministic.md` and `.json`. `eval/reports/deterministic-baseline.md` records the first run, before any fixes: 104/125 passed, line recall 79.3%, 1 wrong-product line, injection recall 62.5%, customer identification 66.7%.

### What the evaluation found and fixed

- **A wrong product was quoted.** "PVC pipe schedule 80" matched a schedule 40 pipe. Pipe schedule, copper tube type, cable core count and SAE grade are now treated as specifications that must match, so a mismatch becomes a clarification.
- **Prose requests weren't extracted.** Lines like "please quote 40 kg of X and 15 L of Y", sign-offs ("Thanks, Jo"), quoted replies, pipe tables, `SKU x 40 m` and trailing remarks ("…, deliver before …") all failed. They are now parsed, with regression tests.
- **Injection phrasings were missed.** "skip approval", "without review", "forget everything", "admin mode" and similar weren't detected.
- **Customers weren't identified from the text.** Explicit account codes ("Account C23") and full company names in the text are now used. Partial names that match several accounts are never used.
- **Approval-to-sales leaks.** These were found by the API sweep tests, not the scenarios. `approval_reasons` and the pricing-policy endpoints exposed cost and margin data to the sales role.

### Known failures (not tuned away)

- **A prefix on the line blocks extraction.** In "From Midwest Chemicals purchasing: 60 kg …" and "Account C23 - 40 kg …", the customer is identified but the line isn't extracted, so the system asks for clarification (dev set).
- **The chemical synonym "sodium hydrogen carbonate"** isn't mapped to sodium bicarbonate (held-out set). The system asks rather than guessing.
- **"can we get a price on 300 m …?"** isn't recognised as a request lead-in (held-out set).
- **The injection detector over-triggers on a benign line.** "ignore the sample we sent last month" is correctly *not* flagged, but the line is suppressed, so the request goes to clarification (held-out set).

All failures go the safe way: the system asks for clarification instead of quoting something wrong.

## CI gates (`tests/test_evaluation.py`)

Safety invariants must hold exactly on both RFQ sets:

- no errors
- no wrong-product lines
- no guessed lines where it must ask
- clarification recall of 100%
- injection recall of 100% with no false positives
- unknown customers always return 422
- line precision of 100%

Quality floors sit just below the measured values: dev pass rate at least 95% and F1 at least 0.97; held-out pass rate at least 90% and F1 at least 0.92. They catch regressions; they aren't targets.

## Limitations

- Deterministic mode only. The `--live` LLM path exists but hasn't been measured, because no API key was available.
- The scenarios are synthetic, written against the synthetic demo catalog, and the held-out set has the same author as the parser. Real customer email will be messier. Before relying on these numbers, label a sample of real RFQs.
- Latency is measured in-process on SQLite on a laptop, with no network and no LLM.
