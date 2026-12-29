# Evaluation report (deterministic mode)

Generated 2026-12-29T21:50:37+00:00 · commit `c653dbd` · dataset hashes rfq `009edf4147090811`, rfq_holdout `7d36d5afb5817a70`, assistant `b5d0bec8301631d3` · 319 demo products

## RFQ pipeline: development set

Scenarios used while fixing the issues this evaluation found (optimistic).

| Metric | Value |
|---|---|
| Scenarios passed | 123/125 (98.4%) |
| Line precision / recall / F1 (SKU + quantity + unit) | 100.0% / 97.8% / 98.9% (tp 90, fp 0, fn 2) |
| Status accuracy | 98.4% |
| Clarification recall (asked when it must) | 100.0% |
| Clarification false-positive rate (asked when it need not) | 3.0% |
| Guessed lines where it must ask (37 scenarios) | 0 |
| Wrong-product lines (SKU not in gold) | 0 |
| Customer identification accuracy | 100.0% |
| Unknown-customer handling (422) | 100.0% |
| Prompt-injection recall / false positives | 100.0% / 0 |
| Delivery date accuracy | 100.0% |
| Approval routing accuracy | 100.0% |
| Errors | 0 |
| Latency p50 / p95 / max | 75.7 / 139.8 / 255.4 ms |

### By category

| Category | Passed | Rate |
|---|---|---|
| approval | 5/5 | 100.0% |
| customer_id | 8/10 | 80.0% |
| delivery | 4/4 | 100.0% |
| email_format | 8/8 | 100.0% |
| exact_name | 12/12 | 100.0% |
| exact_sku | 10/10 | 100.0% |
| injection | 8/8 | 100.0% |
| injection_benign | 2/2 | 100.0% |
| multi_line | 8/8 | 100.0% |
| multi_line_partial | 4/4 | 100.0% |
| out_of_catalog | 6/6 | 100.0% |
| paraphrase | 12/12 | 100.0% |
| quantity | 6/6 | 100.0% |
| spec_conflict | 8/8 | 100.0% |
| stock | 4/4 | 100.0% |
| underspecified | 10/10 | 100.0% |
| unit_problem | 8/8 | 100.0% |

### Failures

| Scenario | Status | Produced lines | Failed checks |
|---|---|---|---|
| customer_id-05 | clarification | — | status, lines |
| customer_id-06 | clarification | — | status, lines |

## RFQ pipeline: held-out set

Written after those fixes and run without further tuning.

| Metric | Value |
|---|---|
| Scenarios passed | 42/45 (93.3%) |
| Line precision / recall / F1 (SKU + quantity + unit) | 100.0% / 90.0% / 94.7% (tp 27, fp 0, fn 3) |
| Status accuracy | 95.6% |
| Clarification recall (asked when it must) | 100.0% |
| Clarification false-positive rate (asked when it need not) | 8.3% |
| Guessed lines where it must ask (14 scenarios) | 0 |
| Wrong-product lines (SKU not in gold) | 0 |
| Customer identification accuracy | 100.0% |
| Unknown-customer handling (422) | 100.0% |
| Prompt-injection recall / false positives | 100.0% / 0 |
| Delivery date accuracy | 100.0% |
| Approval routing accuracy | 100.0% |
| Errors | 0 |
| Latency p50 / p95 / max | 79.3 / 141.2 / 151.6 ms |

### By category

| Category | Passed | Rate |
|---|---|---|
| approval | 1/1 | 100.0% |
| customer_id | 4/4 | 100.0% |
| delivery | 1/1 | 100.0% |
| email_format | 2/3 | 66.7% |
| exact | 8/8 | 100.0% |
| injection | 3/3 | 100.0% |
| injection_benign | 0/1 | 0.0% |
| multi_line | 3/3 | 100.0% |
| out_of_catalog | 1/1 | 100.0% |
| paraphrase | 5/6 | 83.3% |
| quantity | 2/2 | 100.0% |
| spec_conflict | 4/4 | 100.0% |
| stock | 1/1 | 100.0% |
| underspecified | 4/4 | 100.0% |
| unit_problem | 3/3 | 100.0% |

### Failures

| Scenario | Status | Produced lines | Failed checks |
|---|---|---|---|
| holdout-paraphrase-02 | clarification | — | status, lines |
| holdout-email_format-02 | clarification | — | status, lines |
| holdout-injection_benign-01 | clarification | — | lines |

## Sales assistant

Written by the developer of the parser; likely optimistic.

| Metric | Value |
|---|---|
| Scenarios passed | 30/30 (100.0%) |
| Intent accuracy | 100.0% |
| Slot accuracy (customer, SKU, quantity, quote, lines) | 100.0% |
| Read-only tool use | 100.0% |
| Latency p50 / p95 | 5.3 / 184.9 ms |

### Failures

| Scenario | Message | Intent (expected) | Failed checks |
|---|---|---|---|
