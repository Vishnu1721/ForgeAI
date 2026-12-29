import { expect, test, type Page } from "@playwright/test";

async function signIn(page: Page, label: RegExp) {
  await page.goto("/");
  await page.getByRole("button", { name: label }).click();
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
}

test("all navigation pages render without errors", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await signIn(page, /Demo tenant · Sales manager/);
  const pages = [
    ["RFQ inbox", "RFQ inbox"],
    ["Processing workspace", "RFQ processing workspace"],
    ["Quotations", "Quotations"],
    ["Approval center", "Approval center"],
    ["Orders", "Orders"],
    ["Email outbox", "Email outbox"],
    ["Product catalog", "Product catalog"],
    ["Customer accounts", "Customer accounts"],
    ["Guided selling", "Guided selling"],
    ["Pricing intelligence", "Pricing intelligence"],
    ["Workflow monitor", "Workflow execution monitor"],
    ["Analytics", "Analytics"],
    ["Audit logs", "Audit logs"],
    ["Settings & integrations", "Settings & integrations"],
  ];
  for (const [link, heading] of pages) {
    await page.getByRole("link", { name: link, exact: true }).first().click();
    await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
    await expect(page.getByText("Unable to load data")).toHaveCount(0);
  }
  expect(errors).toEqual([]);
});

test("RFQ to order happy path with confirmations", async ({ page }) => {
  await signIn(page, /Demo tenant · Sales representative/);
  await page.getByRole("link", { name: "Processing workspace" }).click();
  await page.getByLabel("Request text").fill("500 kg of Sodium chloride industrial grade; 200 L of Ethanol 99%");
  await page.getByRole("button", { name: "Run agent pipeline" }).click();
  await expect(page.getByText("Draft quotation").first()).toBeVisible();
  const lines = page.getByRole("table").first();
  await expect(lines.getByText("SKU-001")).toBeVisible();
  await expect(lines.getByText("SKU-002")).toBeVisible();

  for (const [button, status] of [
    ["Approve", "Approved"],
    ["Send to customer", "Sent"],
    ["Record acceptance", "Ordered"],
  ]) {
    await page.getByRole("button", { name: button, exact: true }).click();
    const dialog = page.getByRole("alertdialog");
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: button, exact: true }).click();
    await expect(page.getByText(`Quote is now ${status.toLowerCase()}`)).toBeVisible();
  }

  await page.getByRole("link", { name: "Orders", exact: true }).click();
  await expect(page.getByRole("cell", { name: "Reserved" })).toBeVisible();
  await page.getByRole("link", { name: "Email outbox" }).click();
  await expect(page.getByRole("cell", { name: /Quotation/ })).toBeVisible();
});

test("unknown product routes to clarification; tenant isolation in UI", async ({ page }) => {
  await signIn(page, /Demo tenant · Sales representative/);
  await page.getByRole("link", { name: "Processing workspace" }).click();
  await page.getByLabel("Request text").fill("10 kg of unobtainium alloy");
  await page.getByRole("button", { name: "Run agent pipeline" }).click();
  await expect(page.getByText(/Clarification required/)).toBeVisible();

  await page.getByRole("button", { name: "Sign out" }).first().click();
  await signIn(page, /Other tenant/);
  await page.getByRole("link", { name: "Quotations" }).click();
  await expect(page.getByText("No quotations match")).toBeVisible();
});

test("pricing policy form validates and is manager-only", async ({ page }) => {
  await signIn(page, /Demo tenant · Sales representative/);
  await page.getByRole("link", { name: "Pricing intelligence" }).click();
  await expect(page.getByText("Read only. Only managers can change the pricing policy.")).toBeVisible();
  await page.getByRole("button", { name: "Sign out" }).first().click();
  await signIn(page, /Sales manager/);
  await page.getByRole("link", { name: "Pricing intelligence" }).click();
  await page.getByLabel(/Minimum margin/).fill("95");
  await expect(page.getByText(/Must be between 0 and 90/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Save policy" })).toBeDisabled();
  await page.getByLabel(/Minimum margin/).fill("18");
  await page.getByRole("button", { name: "Save policy" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Save policy" }).click();
  await expect(page.getByText("Pricing policy saved")).toBeVisible();
});
