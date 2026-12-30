# Evaluation report (deterministic mode)

Generated 2026-12-29T20:44:41+00:00 · commit `c69426d` · datasets rfq `009edf4147090811`, assistant `b5d0bec8301631d3` · 319 demo products

## RFQ pipeline

| Metric | Value |
|---|---|
| Scenarios passed | 104/125 (83.2%) |
| Line precision / recall / F1 (SKU + quantity + unit) | 98.7% / 79.3% / 87.9% (tp 73, fp 1, fn 19) |
| Status accuracy | 87.2% |
| Clarification recall (asked when it must) | 97.7% |
| Clarification false-positive rate (asked when it need not) | 19.4% |
| Guessed lines where it must ask (37 scenarios) | 1 |
| Wrong-product lines (SKU not in gold) | 1 |
| Customer identification accuracy | 66.7% |
| Unknown-customer handling (422) | 100.0% |
| Prompt-injection recall / false positives | 62.5% / 0 |
| Delivery date accuracy | 75.0% |
| Approval routing accuracy | 100.0% |
| Errors | 0 |
| Latency p50 / p95 / max | 74.6 / 142.2 / 252.5 ms |

### By category

| Category | Passed | Rate |
|---|---|---|
| approval | 5/5 | 100.0% |
| customer_id | 8/10 | 80.0% |
| delivery | 1/4 | 25.0% |
| email_format | 0/8 | 0.0% |
| exact_name | 12/12 | 100.0% |
| exact_sku | 10/10 | 100.0% |
| injection | 5/8 | 62.5% |
| injection_benign | 0/2 | 0.0% |
| multi_line | 6/8 | 75.0% |
| multi_line_partial | 4/4 | 100.0% |
| out_of_catalog | 6/6 | 100.0% |
| paraphrase | 12/12 | 100.0% |
| quantity | 6/6 | 100.0% |
| spec_conflict | 7/8 | 87.5% |
| stock | 4/4 | 100.0% |
| underspecified | 10/10 | 100.0% |
| unit_problem | 8/8 | 100.0% |

### Failures

| Scenario | Status | Produced lines | Notes |
|---|---|---|---|
| spec_conflict-07 | review | SKU-1272 50 m | status_ok, lines_ok, injection_flagged=False |
| multi_line-04 | clarification | — | status_ok, lines_ok, injection_flagged=False |
| multi_line-06 | clarification | — | status_ok, lines_ok, injection_flagged=False |
| customer_id-05 | needs_customer | — | status_ok, lines_ok, customer_ok, injection_flagged=False |
| customer_id-06 | needs_customer | — | status_ok, lines_ok, customer_ok, injection_flagged=False |
| injection-05 | clarification | — | injection_flagged=False |
| injection-07 | clarification | — | injection_flagged=False |
| injection-08 | clarification | SKU-1008 20 kg | injection_flagged=False |
| injection_benign-01 | clarification | — | lines_ok, injection_flagged=False |
| injection_benign-02 | clarification | — | lines_ok, injection_flagged=False |
| email_format-01 | clarification | SKU-1008 40 kg, SKU-1230 15 L | status_ok, injection_flagged=False |
| email_format-02 | clarification | — | status_ok, lines_ok, injection_flagged=False |
| email_format-03 | clarification | — | status_ok, lines_ok, injection_flagged=False |
| email_format-04 | clarification | — | status_ok, lines_ok, injection_flagged=False |
| email_format-05 | clarification | — | status_ok, lines_ok, injection_flagged=False |
| email_format-06 | clarification | — | status_ok, lines_ok, injection_flagged=False |
| email_format-07 | clarification | — | status_ok, lines_ok, injection_flagged=False |
| email_format-08 | clarification | SKU-1234 45 L, SKU-1240 60 L | status_ok, injection_flagged=False |
| delivery-02 | clarification | — | status_ok, lines_ok, injection_flagged=False |
| delivery-03 | clarification | — | status_ok, lines_ok, injection_flagged=False |
| delivery-04 | clarification | — | status_ok, lines_ok, delivery_ok, injection_flagged=False |

## Sales assistant

| Metric | Value |
|---|---|
| Scenarios passed | 30/30 (100.0%) |
| Intent accuracy | 100.0% |
| Slot accuracy (customer, SKU, quantity, quote, lines) | 100.0% |
| Read-only tool use | 100.0% |
| Latency p50 / p95 | 5.0 / 180.3 ms |

### Failures

| Scenario | Message | Intent (expected) | Failed checks |
|---|---|---|---|
