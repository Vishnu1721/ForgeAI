# Quotation documents and customer email

## PDFs (`forgeai/documents/pdf.py`)

* Quotation and order-confirmation PDFs rendered with ReportLab. They contain the header and branding, customer,
  number, version, date, validity, requested delivery date/destination/Incoterm when supplied, line table, total, terms, the approval statement and page footers. Requested terms are not a delivery commitment. Document issue and approval dates use UTC; calendar validity dates are date-only. The web UI displays timestamps with the browser timezone label and calendar dates without shifting them. Already stored PDFs remain unchanged.
* **Deterministic.** ReportLab runs with `invariant=1` and no clock values, so the same data gives byte-identical files.
* **Draft watermark.** Quotes without a human approval render with "DRAFT - NOT APPROVED" and cannot be sent.
* **Immutable when sent.** Sending stores the exact PDF in `documents` (SHA-256, size, template version), and that file
  is attached to the email. `GET /api/quotes/{id}/pdf` returns the stored file once sent
  (`X-Document-Stored: true`, `X-Document-SHA256`). Later template or price changes never alter it.
* Customer documents contain no cost or margin data.

## Numbering

* Quotations: `Q-<year>-<6 digits>` per tenant, allocated under a row lock (`sequences` table).
* Revisions keep their own number and a version: the file name is `Q-2026-000012-v2.pdf`.
* Orders: `SO-<year>-<6 digits>`; the confirmation PDF is `SO-2026-000003.pdf`.
* Stored documents are unique per (tenant, kind, reference), so retries never create a second document.

## Templates (`forgeai/documents/templates.py`)

| Kind | Fields |
|---|---|
| `branding` | company name, address, email, phone, terms, signature, PDF footer, accent colour |
| `quotation_email` | subject, plain-text body, HTML body |
| `order_confirmation_email` | subject, plain-text body, HTML body |

* Defaults live in code; tenants override them through `PUT /api/templates/{kind}` (`policy:write`). Each save bumps a
  version and is audited with before and after values. `DELETE` restores the defaults.
* Rendering uses a **Jinja2 sandbox** (`ImmutableSandboxedEnvironment`) with `StrictUndefined`. Templates see only a
  prepared context (`company`, `customer`, `quote`, `delivery`, `lines`, `order`, `attachment`) with money preformatted from cents.
  Unknown variables, syntax errors and sandbox escapes (`''.__class__...`) are rejected with 422 before saving.
* HTML bodies are auto-escaped. Subjects are flattened to one line, which prevents header injection.
* `POST /api/templates/{kind}/preview` renders unsaved content against a quote or sample data (branding previews return
  a PDF). The UI is under Settings → Documents & email templates.

## Email delivery (`forgeai/documents/mailer.py`): never real email

| `FORGE_EMAIL_MODE` | Behaviour |
|---|---|
| `simulated` (default) | Messages stay in the outbox (`simulated`); no network connection is opened (tested) |
| `smtp` | Delivery over SMTP **only** to `FORGE_SMTP_ALLOWED_HOSTS` (default `localhost,127.0.0.1,::1,mailpit`). Any other host → `blocked` (tested with `smtp.gmail.com`). There's no mode for real providers |

* **Approval gate (re-checked at delivery).** A quotation email needs a recorded human approval and a sent quote; a
  confirmation needs its order. Otherwise the message is marked `blocked`.
* **Exactly-once claim.** Delivery atomically moves `queued`/`failed` → `sending`, so concurrent dispatchers send once
  (tested with 4 threads). A crash after SMTP acceptance but before the status update can duplicate a message
  (at-least-once); the deterministic `Message-ID <outbox-id@forgeai.local>` lets receivers deduplicate.
* **Retries.** Failures set `failed` with exponential backoff (30 s → 15 min); after 5 attempts the status is `dead`.
  A delivery failure never fails the business step: the quote is sent and the outbox holds the message.
  Retry from the outbox UI or `POST /api/outbox/{id}/retry` (`workflow:operate`). `POST /api/outbox/dispatch` delivers
  due messages for the tenant, and `python -m forgeai.documents.mailer --every 30` runs the dispatcher.
* **Workflows.** Both engines call `deliver_message` after `send_quotation` and `send_order_confirmation`. In Temporal
  this is guarded by `workflow.patched("email-delivery-v1")`, so executions started before the change replay
  deterministically.

### Mailpit

```bash
docker compose --profile full up -d mailpit      # SMTP :1025, UI http://localhost:8025
FORGE_EMAIL_MODE=smtp FORGE_SMTP_HOST=127.0.0.1 FORGE_SMTP_PORT=1025 uvicorn app:app
```

Approve and send a quotation, then open http://localhost:8025: the email has HTML and text parts and the PDF attachment.

## Tests

* `tests/test_documents.py`:
  * PDF content, watermark and determinism; stored-document immutability and tenant isolation.
  * Template validation, sandbox, escaping and header injection; versioning.
  * Real SMTP delivery (aiosmtpd) with exact attachment bytes; duplicate-free redelivery and concurrent claims.
  * Outage, then retry; blocked non-local host; gate for unapproved quotes; simulated mode never connects.
* `tests/test_fulfillment.py`: emails delivered through the Temporal workflow.
* Manual check with the real Mailpit container (v1.35.1): quotation and confirmation received with
  `Q-2026-000001-v1.pdf` and `SO-2026-000001.pdf` attached.
