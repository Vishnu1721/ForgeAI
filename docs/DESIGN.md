# ForgeAI product design

## Goal

Help industrial-distribution sales staff turn unstructured customer RFQs into traceable, safe quotations and fulfilled orders. The **user controls all financially material decisions**. AI can parse and propose, but cannot authorize a price, inventory change, quote dispatch, or order.

## Personas and permissions

| Persona | Jobs | Boundaries |
|---|---|---|
| Sales representative | Intake, clarification, product search, quotes and customer follow-up | No privileged margin/cost data; no manager-only approvals |
| Sales manager | Review escalations, pricing policy, product costs, approval | Four-eyes checks; cannot self-approve |
| Admin | Tenant users, integrations, operational configuration | Still subject to audit and tenant boundaries |

## Page structure

- **Overview**: bookings, open pipeline, conversion, status distribution, next actions. All KPIs from current tenant API, with clear time period and definition.
- **RFQ workspace**: customer / source / text or document input; preview extracted evidence, missing-information questions, and candidate product matches before submission.
- **Quotations**: filters, detail table, explanations, versions, diff and approvals; draft vs approved vs sent vs ordered statuses.
- **Guided selling**: candidates organized by specification match, stock and customer-specific estimate; no silent replacements.
- **Pricing**: manager-only policy editor and transparent waterfall; financial units always labelled, with rounding rules.
- **Approvals**: human reviewer, reasons, confirmation, audit history.
- **Orders and outbox**: fulfillment milestones, immutable documents, local email capture and delivery status.
- **Analytics**: bookings clearly distinguished from recognized revenue; date / customer / product filters.
- **Workflows and audit**: actionable stage timeline, correlation ID and failure details.
- **Settings and integrations**: mock/live status labelled and safe demo defaults.

## Visual language

Dark navy sidebar / neutral white surfaces / restrained blue interactive accents / amber for pending/clarification / green for completed / red for destructive errors. Avoid color-only status communication. Use a consistent type scale, generous whitespace, 8px grid, left-aligned numeric tables, tabular numerals for monetary values and clear labels for dollars vs cents.

Use a responsive 3-part layout: left persistent sidebar (collapsible), top heading + primary action, main content with summary cards followed by detail panels. Mobile should collapse navigation into an accessible drawer and replace wide tables with scrollable or stacked presentation.

## Input → decision → output

1. Customer supplies a text RFQ, email or document. Uploaded content is **untrusted**.
2. Extracted product quantities, units and evidence are visible; unsupported or incomplete lines prompt clarification.
3. Matching explains SKU, unit and specification checks; the user reviews uncertain matches.
4. Pricing shows a deterministic breakdown (internal values only for authorized roles).
5. Human approver reviews and authorizes a quote; UI distinguishes 'review' from 'manager approval'.
6. Output displays a customer-safe PDF and local simulated/sandbox email; acceptance creates order with inventory reservation.
7. Fulfillment records shipping/delivery, and analytics distinguish booking vs recognized revenue.

## UX quality gates

- Never show a fake KPI, fabricated testimonial, or 'successful delivery' without a stored event.
- Make asynchronous loading, empty states and recoverable failures clear.
- Use confirmation dialogs for approval, send, inventory and cost changes.
- Provide keyboard-visible focus, semantic labels, adequate contrast, 390px mobile support, no dependence on hover.
- Display role restrictions and mock integration status explicitly.
- Distinguish local demo from production. Do not place real credentials, customers, addresses or API responses in public screenshots.
- Match every marketing claim to tested code or clearly label it as optional, simulated or planned.

## Design review checklist

- [ ] Desktop and mobile screenshots show the actual Next.js app (port 3000).
- [ ] Quote, RFQ, catalog and dashboard screenshots use the same synthetic tenant and seeded data.
- [ ] Every screenshot has descriptive alt text and its input source / expected result is documented.
- [ ] Backend cost/margin are not exposed through sales role or public documentation images.
- [ ] Navigation and primary tasks are clear without a tour.
