import { expect, test, type Page, type Locator } from "@playwright/test";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";

const output = path.resolve("test-results", "demo-screenshots");
const RFQ = [
  "Hi team,",
  "",
  "Please quote:",
  "- 75 kg Potassium chloride food grade",
  "- 140 m Tinned copper wire 6mm2",
  "",
  "Delivery to Plant 2 by 2027-03-15.",
  "",
  "Thanks,",
  "Sam",
].join("\n");

async function signIn(page: Page, role: RegExp) {
  await page.goto("/");
  await page.getByRole("button", { name: role }).click();
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible({ timeout: 30_000 });
}

async function signOut(page: Page) {
  await page.getByRole("button", { name: "Sign out" }).first().click();
  await expect(page.getByRole("button", { name: /Demo tenant · Sales representative/ })).toBeVisible();
}

async function go(page: Page, name: string) {
  await page.getByRole("link", { name, exact: true }).first().click();
}

async function intake(page: Page, customer: RegExp, text: string) {
  await go(page, "Processing workspace");
  await page.getByLabel("Customer account").click();
  await page.getByRole("option", { name: customer }).click();
  await page.getByLabel("Request text").fill(text);
}

async function processRfq(page: Page) {
  const reply = page.waitForResponse((r) => r.request().method() === "POST" && new URL(r.url()).pathname === "/api/rfq");
  await page.getByRole("button", { name: "Run agent pipeline" }).click();
  const response = await reply;
  expect(response.ok()).toBeTruthy();
  return response.json();
}

async function confirm(page: Page, action: string, feedback: RegExp, scope: Page | Locator = page) {
  await scope.getByRole("button", { name: action, exact: true }).first().click();
  await page.getByRole("alertdialog").getByRole("button", { name: action, exact: true }).click();
  await expect(page.getByText(feedback)).toBeVisible();
}

async function settle(page: Page) {
  await page.evaluate(() => document.fonts.ready);
  await page.mouse.move(0, 0);
  // Allow transient notifications and chart animations to settle without altering the UI.
  await expect(page.locator('[data-sonner-toast][data-visible="true"]')).toHaveCount(0, { timeout: 10_000 });
  await page.waitForTimeout(750);
}

async function capture(page: Page, name: string) {
  await page.evaluate(() => window.scrollTo(0, 0));
  await settle(page);
  await page.screenshot({ path: path.join(output, name), animations: "disabled", caret: "hide" });
}

test("capture verified product screenshots and customer-safe PDF from a fresh demo", async ({ page }) => {
  test.setTimeout(150_000);
  await mkdir(output, { recursive: true });
  // Explicit viewport here as the Playwright Desktop Chrome device also defines one.
  await page.setViewportSize({ width: 1600, height: 1000 });
  const sales = /Demo tenant · Sales representative/;

  await signIn(page, sales);
  await intake(page, /Midwest Chemicals/, RFQ);
  await expect(page.getByLabel("Request text")).toHaveValue(RFQ);
  await page.getByLabel("Request text").blur();
  await capture(page, "02-rfq-input.png");

  const quote = await processRfq(page);
  expect(quote.status).toBe("review");
  expect(quote.items.map((item: { sku: string }) => item.sku)).toEqual(["SKU-1063", "SKU-1138"]);
  expect(quote.total).toBe(34070);
  const lines = page.getByRole("table", { name: "Quotation line items" });
  await expect(lines.getByText("SKU-1063")).toBeVisible();
  await expect(lines.getByText("SKU-1138")).toBeVisible();
  await expect(lines.getByRole("columnheader", { name: "Cost" })).toHaveCount(0);
  await go(page, "Open quote");
  await expect(page.getByRole("heading", { level: 1, name: /^Quotation / })).toBeVisible();
  const evidence = page.locator('[data-slot="card"]').filter({ has: page.getByText("Extraction evidence", { exact: true }) });
  await expect(evidence).toContainText("75 kg Potassium chloride food grade");
  await expect(evidence).toContainText("140 m Tinned copper wire 6mm2");
  await settle(page);
  await evidence.screenshot({ path: path.join(output, "03-extraction-review.png"), animations: "disabled" });

  await confirm(page, "Approve", /Quote is now approved/);
  await confirm(page, "Send to customer", /Quote is now sent/);
  await expect(page.getByRole("button", { name: /-v1\.pdf$/ })).toBeVisible();
  await expect(page.getByRole("table", { name: "Quotation line items" })).toContainText("$340.70");
  await capture(page, "04-quote-output.png");

  // Verify the generated PDF response, not a mocked/document design preview.
  const pdfResponse = page.waitForResponse((r) => /\/api\/quotes\/[^/]+\/pdf$/.test(r.url()));
  const popup = page.waitForEvent("popup");
  await page.getByRole("button", { name: "PDF", exact: true }).click();
  const pdf = await pdfResponse;
  expect(pdf.status()).toBe(200);
  expect(pdf.headers()["content-type"]).toBe("application/pdf");
  const bytes = await pdf.body();
  expect(bytes.subarray(0, 5).toString()).toBe("%PDF-");
  await writeFile(path.join(output, "sample-quotation.pdf"), bytes);
  await (await popup).close();

  const acceptedReply = page.waitForResponse((r) => r.request().method() === "POST" && new URL(r.url()).pathname === `/api/quotes/${quote.id}/accept`);
  await confirm(page, "Record acceptance", /Quote is now ordered/);
  const accepted = await (await acceptedReply).json();
  const orderNumber: string = accepted.fulfillment.order.number;
  expect(orderNumber).toMatch(/^SO-\d{4}-\d{6}$/);
  await go(page, "Orders");
  const orderRow = page.getByRole("row").filter({ has: page.getByRole("cell", { name: orderNumber, exact: true }) });
  await expect(orderRow.getByRole("cell", { name: "Reserved", exact: true })).toBeVisible();
  await capture(page, "06-fulfillment.png");

  // Actual lifecycle actions, not invented dashboard metrics; manager owns fulfillment.
  await signOut(page);
  await signIn(page, /Demo tenant · Sales manager/);
  await go(page, "Orders");
  await confirm(page, "Ship", /Order .* is now shipped/, orderRow);
  await confirm(page, "Deliver", /Order .* is now delivered/, orderRow);
  await expect(orderRow.getByRole("cell", { name: "Delivered", exact: true })).toBeVisible();
  await signOut(page);
  await signIn(page, sales);

  // The full demo seed already contains a synthetic quotation and order history.

  await go(page, "Guided selling");
  await page.getByLabel("Product description").fill("ethyl alcohol 99%");
  await page.getByLabel("Unit").click();
  await page.getByRole("option", { name: "L", exact: true }).click();
  await page.getByRole("button", { name: "Find products" }).click();
  await expect(page.getByText("Ethanol 99%", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("Spec concentration_pct = 99 confirmed").first()).toBeVisible();
  await capture(page, "05-guided-selling.png");

  await go(page, "Analytics");
  await expect(page.getByText("Recognized revenue", { exact: true })).toBeVisible();
  await expect(page.getByText("Booked vs recognized", { exact: true })).toBeVisible();
  await expect(page.getByText("Recognized gross profit")).toHaveCount(0);
  await capture(page, "07-analytics.png");

  await go(page, "Overview");
  await expect(page.getByText("Open pipeline", { exact: true })).toBeVisible();
  await expect(page.getByText("Midwest Chemicals").first()).toBeVisible();
  await page.locator(".recharts-wrapper").first().waitFor({ state: "visible" });
  await capture(page, "01-overview.png");

  await go(page, "Quotations");
  await expect(page.getByRole("heading", { level: 1, name: "Quotations" })).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(1);
  await capture(page, "08-mobile.png");

  await writeFile(path.join(output, "capture-summary.json"), JSON.stringify({
    mode: "deterministic",
    customer: "Midwest Chemicals (C2)",
    input: RFQ,
    draftStatus: quote.status,
    matchedSkus: quote.items.map((item: { sku: string }) => item.sku),
    totalCents: quote.total,
    fulfillment: "delivered",
    source: "real FastAPI / Next.js, isolated SQLite database (full demo seed), mock ERP/CRM, simulated email",
  }, null, 2) + "\n");
});
