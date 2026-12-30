import { defineConfig } from "@playwright/test";
import base from "./playwright.config";

// Separate process and fresh demo DB; screenshots do not depend on test-suite state.
const servers = Array.isArray(base.webServer) ? base.webServer : base.webServer ? [base.webServer] : [];

export default defineConfig({
  ...base,
  testDir: "./screenshots",
  outputDir: "test-results/screenshot-run",
  retries: 0,
  webServer: servers.map((server) => server.command.includes("uvicorn app:app")
    ? { ...server, env: { ...server.env, FORGE_SEED: "demo", FORGE_EMAIL_MODE: "simulated" } }
    : server),
  use: { ...base.use, colorScheme: "light", viewport: { width: 1600, height: 1000 } },
});
