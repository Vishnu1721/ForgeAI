import { defineConfig } from "@playwright/test";
import base from "./playwright.config";

// Separate process and fresh demo DB; screenshots do not depend on test-suite state.
export default defineConfig({
  ...base,
  testDir: "./screenshots",
  outputDir: "test-results/screenshot-run",
  retries: 0,
  use: { ...base.use, colorScheme: "light", viewport: { width: 1600, height: 1000 } },
});
