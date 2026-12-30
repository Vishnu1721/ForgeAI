import { test } from "@playwright/test";
const OUT = process.env.SHOT_DIR;
test.skip(!OUT, "screenshots only on demand");
test("screens", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  await page.getByRole("button", { name: /Sales manager/ }).click();
  await page.getByRole("link", { name: "Processing workspace" }).click();
  await page.getByLabel("Customer account").click();
  await page.getByRole("option", { name: /Acme Manufacturing/ }).click();
  await page.getByRole("button", { name: "Run agent pipeline" }).click();
  await page.getByRole("link", { name: "Open quote" }).click();
  await page.waitForTimeout(800);
  await page.screenshot({ path: `${OUT}/quote.png`, fullPage: true });
  await page.getByRole("link", { name: "Overview" }).click();
  await page.waitForTimeout(800);
  await page.screenshot({ path: `${OUT}/overview.png` });
});
