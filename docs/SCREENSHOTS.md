# Reproducing the verified ForgeAI demo screenshots

The files in [screenshots/](screenshots/) are genuine browser captures and a generated PDF from the synthetic demo, captured on Linux Chromium by [the Playwright screenshot suite](../frontend/screenshots/demo.spec.ts). It starts the production Next.js build, a real FastAPI API and local mock ERP/CRM using an isolated SQLite database with the full synthetic demo seed. No API keys are required. Email is simulated; nothing is sent to a real customer.

## Capture locally

From the repository root, using Python 3.12 and Node.js 24:

```sh
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cd frontend
npm ci
npx playwright install chromium
npm run build
FORGE_PYTHON="$(cd .. && pwd)/.venv/bin/python" npx playwright test --config=playwright.screenshots.config.ts
```

The suite starts and stops its own servers on loopback (default ports 8765, 3765, 8775 and 8776). Ensure these ports are free. Its database is unique to the process and does not touch a development or production database. It saves files under `frontend/test-results/demo-screenshots/`; The dedicated CI demo-capture job also uploads them as the `forgeai-demo-screenshots` artifact. The checked-in files came from [this successful capture job](https://github.com/Vishnu1721/ForgeAI/actions/runs/52659819188) on commit `882476c935d4a4bbbebb139f08d9b50d6449067b`.

## Captures

| File | What is visible |
|---|---|
| [01-overview.png](screenshots/01-overview.png) | Live KPI cards, mixed workflow statuses, pending approvals and recent quotes |
| [02-rfq-input.png](screenshots/02-rfq-input.png) | Customer and source RFQ |
| [03-extraction-review.png](screenshots/03-extraction-review.png) | Extracted quantities, units, specifications and source evidence |
| [04-quote-output.png](screenshots/04-quote-output.png) | Sent quotation, line items and total |
| [05-guided-selling.png](screenshots/05-guided-selling.png) | Compatible product candidates and specification checks |
| [06-fulfillment.png](screenshots/06-fulfillment.png) | Accepted order and reserved inventory |
| [07-analytics.png](screenshots/07-analytics.png) | Booked orders versus recognized revenue after delivery |
| [08-mobile.png](screenshots/08-mobile.png) | Responsive quotation list at 390×844 (table scrolls horizontally) |
| [sample-quotation.pdf](screenshots/sample-quotation.pdf) | Actual generated quotation PDF, verified HTTP 200 and PDF signature |
| [capture-summary.json](screenshots/capture-summary.json) | Exact RFQ input, matched SKUs, quote total and resulting lifecycle |

The primary RFQ is the Midwest Chemicals (C2) scenario from [DEMO.md](DEMO.md). The capture asserts `review` status, exact matched SKUs `SKU-1063` and `SKU-1138`, and a quote total of **$340.70**. The representative approves the ordinary review quote, sends it into the simulated outbox and accepts it; a manager ships and delivers it. The full demo seed supplies the synthetic historical quotations and orders shown in the dashboard; only the captured new order is shipped and delivered during the walkthrough. All screenshots are taken as the sales representative. The fulfillment screenshot captures the reservation stage; delivery is verified in the scenario and recorded in the capture summary. The extraction panel's rightmost columns are reached by scrolling.

## Updating images

Capture from a fresh run, inspect each image and the PDF for readability and unintended personal data or credentials, then copy the verified files to `docs/screenshots/`. Keep the README captions synchronized with the actual results. Do not replace real screenshots with mockups or edit captured values. The screenshot test checks expected results, PDF signature, role visibility, and mobile viewport overflow.

The browser suite confirms the local demo and deterministic workflow, not a public deployment or live vendor integrations. Appearance can vary slightly by OS, Chromium version and current dates.
