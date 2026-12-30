# RFQ intelligence

The pipeline turns an unstructured request (pasted text, TXT/CSV/XLSX/PDF upload, or an `.eml` email with attachments)
into evidence-backed, validated lines. Matching, pricing, inventory and approval stay **deterministic code**; a language
model, when configured, only proposes extractions, and code verifies every one of them.

## Extractors

| Mode | When | Notes |
|---|---|---|
| `deterministic` | No `OPENAI_API_KEY` (default) | Rule-based parser: bullets, `qty unit of desc`, `desc - qty unit`, `desc, qty unit`, `desc (qty unit)`, `50 x desc`, comma/semicolon/newline lists, greeting and signature noise |
| `openai` | `OPENAI_API_KEY` set | Chat Completions **structured outputs** (`strict` JSON schema, temperature 0, 25 s timeout, 3 attempts with backoff on 408/409/429/5xx). Output is re-validated with a strict Pydantic model |
| `deterministic_fallback` | Any LLM error, timeout, refusal, truncation or schema violation | The RFQ is never lost; a warning is recorded on the quote |

The OpenAI integration is implemented against the public API contract and is **covered only by mocked tests in this
repository**; it has not been verified against the live API here.

## Guarantees

* **Evidence:** every line carries a verbatim excerpt of the request. LLM lines are rejected (and reported as issues)
  when the evidence is not an exact substring, the description has words the evidence lacks, or the quantity/unit
  can't be found in the evidence.
* **No invented quantities or units:** quantities must be positive whole numbers ≤ 1,000,000. Only exact conversions
  are applied (t→kg, km→m, kl→l). Gallons, pounds, feet, drums, pails, boxes, fractional quantities, negative numbers
  and missing units produce **clarification issues and questions**, never guesses.
* **Specifications** (concentration, mm²/mm, thread, DN, ISO VG, grade, material, size) are pulled from the text only.
* **Prompt injection:** RFQ text is wrapped in random boundary markers and labeled untrusted. Instruction-like content
  ("ignore previous instructions", "approve this quote", "100% discount", `<system>` tags...) is detected
  deterministically, and those segments are never parsed as products. The quote goes to `clarification` (human review), and the UI
  shows a warning. The model can't set prices, statuses or approvals: its schema has no such fields.
* **Customer identification:** sender email domain → exact company name (legal suffixes ignored) → fuzzy name match
  (≥0.85 similarity, confidence scaled down). Ambiguous or unknown customers return `422` with candidates, and the user
  picks the account. A mismatch between the chosen account and the sender adds a warning.
* **Delivery:** ISO, US and written dates, a "deliver/ship to" location, Incoterms 2020 codes and urgency. When no
  delivery date is given, a clarification question asks for one.
* **Duplicates:** the same normalized content for the same customer within 30 days under a different source ID
  routes to clarification with a link to the original. `allow_duplicate: true` (UI checkbox) records an intentional repeat.
* **Confidence:** the minimum line confidence, halved when there are open issues.
* **Attachments:** emails can have up to 5 attachments (TXT/CSV/XLSX/PDF). Other types are listed as skipped. Every
  format enforces size, page and row limits plus magic-byte checks.
* **OCR (optional):** a scanned PDF without a text layer uses Tesseract via `pip install -r requirements-ocr.txt` plus the
  `tesseract` binary, limited to 5 pages. Without them, the upload fails with a clear message.

## Trace

Every quote stores a timed trace (`extraction → catalog_resolution → pricing → inventory_validation →
approval_routing`) with real durations and summaries. LLM model, latency and token usage are stored in
`intelligence.llm`. Phase 6 replaces this with a LangGraph execution trace.
