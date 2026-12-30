# Capturing ForgeAI UI, input and output screenshots

> **Status:** Screenshot assets are not yet committed. This guide is the capture checklist. Do **not** substitute imagined UI artwork or claim that examples are screenshots.

## Start the actual application

Run the checked-out feature branch with a local Docker stack:

```sh
./scripts/start.sh
open http://localhost:3000
```

For the full workflow with Mailpit and Temporal, use `./scripts/start.sh full`. The legacy page at http://localhost:8000 is **not** the Next.js UI.

## Required captures

| File under `docs/screenshots/` | Route/view | Visible proof |
|---|---|---|
| `01-overview.png` | Overview | Sidebar, live KPI cards, quote status chart |
| `02-rfq-input.png` | Processing workspace | Customer selection and the source RFQ |
| `03-extraction-review.png` | RFQ review or quotation detail | Evidence-backed extracted quantities, source snippets and clarification |
| `04-quote-output.png` | Quotation detail | SKUs, quantities, totals, status, approval; do not show privileged data to the sales role |
| `05-guided-selling.png` | Guided selling | Specification-safe suggestions, stock, price estimate |
| `06-fulfillment.png` | Orders or outbox | Simulated email / order lifecycle with labels |
| `07-analytics.png` | Analytics | Bookings vs recognized revenue charts |
| `08-mobile.png` | 390×844 responsive view | Accessible navigation and usable workflow |

### Reproducible example input

Use the **Midwest Chemicals (C2)** demo customer, fresh synthetic seed data and this example from [DEMO.md](DEMO.md):

```text
Hi team,

Please quote:
- 75 kg Potassium chloride food grade
- 140 m Tinned copper wire 6mm2

Delivery to Plant 2 by 2027-03-15.

Thanks,
Sam
```

The [demo walkthrough](DEMO.md) reports a review-status quote with two matched items, **SKU-1063** and **SKU-1138**, and a **$340.70** total on its recorded seed data. Re-run and check current results before annotating screenshots: prices can change with policies and seed data.

## Capture, privacy and repository rules

1. Use the same demo role and synthetic tenant throughout. Avoid real customer names, addresses, emails, tokens, or browser account menus.
2. Capture **actual application output** with a browser or Playwright screenshot; crop to the application region or use `page.screenshot({path:'docs/screenshots/01-overview.png',fullPage:true})`.
3. Generate screenshot files on a local machine that can reach `localhost:3000`; the GitHub connector cannot access your local app.
4. Review images visually for secrets and personal data before committing.
5. Keep PNG images reasonably sized and descriptive. Don't embed full-page screenshots so tall they're unreadable; also include focused crops for input, extraction and output.
6. Commit screenshots and README references in a feature branch; open a PR and get review before merge. Do not commit a placeholder path as if it were an existing screenshot.

After capture, replace the README gallery placeholders with these image references:

```markdown
![ForgeAI overview with live KPI cards and quote status chart](docs/screenshots/01-overview.png)
![Industrial RFQ text input and selected demo customer](docs/screenshots/02-rfq-input.png)
![Evidence-backed extracted product lines](docs/screenshots/03-extraction-review.png)
![Approved quotation output and line items](docs/screenshots/04-quote-output.png)
```

## Acceptance

- Images correspond to the current merged UI and API behavior.
- At least four genuine screenshots present **input → extraction → quotation output → overview UI**.
- A Mermaid system architecture diagram renders in README.
- Screenshot alt text and captions explain what the user is seeing.
