import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

async function signIn(page: Page, label: RegExp) {
  await page.goto("/");
  await page.getByRole("button", { name: label }).click();
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
}

const PAGES: [string, string][] = [
  ["Overview", "Overview"],
  ["RFQ inbox", "RFQ inbox"],
  ["Processing workspace", "RFQ processing workspace"],
  ["Quotations", "Quotations"],
  ["Approval center", "Approval center"],
  ["Orders", "Orders"],
  ["Email outbox", "Email outbox"],
  ["Product catalog", "Product catalog"],
  ["Customer accounts", "Customer accounts"],
  ["Sales assistant", "Sales assistant"],
  ["Guided selling", "Guided selling"],
  ["Pricing intelligence", "Pricing intelligence"],
  ["Workflow monitor", "Workflow execution monitor"],
  ["Analytics", "Analytics"],
  ["Audit logs", "Audit logs"],
  ["Settings & integrations", "Settings & integrations"],
];

test("sign-in page has no serious or critical accessibility violations", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("button", { name: /Demo tenant · Sales manager/ })).toBeVisible();
  const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
  const serious = results.violations.filter((v) => ["serious", "critical"].includes(v.impact ?? ""));
  expect(serious.map((v) => `${v.id}: ${v.nodes.length} node(s) ${v.nodes[0]?.target}`)).toEqual([]);
});

test("every page has no serious or critical WCAG 2 A/AA violations", async ({ page }) => {
  test.setTimeout(120_000);
  await signIn(page, /Demo tenant · Sales manager/);
  const found: string[] = [];
  for (const [link, heading] of PAGES) {
    await page.getByRole("link", { name: link, exact: true }).first().click();
    await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
    await page.waitForTimeout(400); // let queries settle (pages poll, so network never goes idle)
    const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).exclude(".recharts-wrapper").analyze();
    for (const v of results.violations.filter((x) => ["serious", "critical"].includes(x.impact ?? ""))) {
      found.push(`${heading} · ${v.id} (${v.impact}): ${v.nodes.length} node(s), e.g. ${v.nodes[0]?.target}`);
    }
  }
  expect(found).toEqual([]);
});

test("keyboard: skip link and sidebar navigation work without a mouse", async ({ page }) => {
  await signIn(page, /Demo tenant · Sales representative/);
  await page.reload(); // fresh focus order, as for a user arriving on the page
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
  await page.keyboard.press("Tab");
  const skip = page.getByRole("link", { name: "Skip to content" });
  await expect(skip).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("#main")).toBeFocused();
});

test.describe("mobile viewport", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("navigation via the collapsed sidebar and a usable quotations table", async ({ page }) => {
    await signIn(page, /Demo tenant · Sales representative/);
    await page.getByRole("button", { name: /toggle sidebar/i }).first().click();
    await page.getByRole("link", { name: "Quotations", exact: true }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Quotations" })).toBeVisible();
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(1); // the page itself never scrolls sideways; wide tables scroll inside their container
  });
});
