import { defineConfig, devices } from "@playwright/test";
import path from "node:path";
import os from "node:os";

/**
 * End-to-end tests run the real FastAPI backend (fresh SQLite database, no API keys)
 * and the production Next.js build. Nothing is mocked.
 */
const repo = path.resolve(__dirname, "..");
const python = process.env.FORGE_PYTHON ?? path.join(repo, ".venv", "bin", "python");
const db = path.join(os.tmpdir(), `forge-e2e-${process.pid}.db`);
const apiPort = Number(process.env.E2E_API_PORT ?? 8765);
const webPort = Number(process.env.E2E_WEB_PORT ?? 3765);
const erpPort = apiPort + 10;
const crmPort = apiPort + 11;

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  reporter: [["list"]],
  use: { baseURL: `http://127.0.0.1:${webPort}`, trace: "retain-on-failure" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    // Mock ERP/CRM stand-ins (separate processes), so the integration UI is exercised over real HTTP.
    ...[["erp", erpPort], ["crm", crmPort]].map(([name, port]) => ({
      command: `${python} -m uvicorn mock_services.${name}:app --host 127.0.0.1 --port ${port}`,
      cwd: repo,
      env: { PYTHONPATH: repo },
      url: `http://127.0.0.1:${port}/health`,
      reuseExistingServer: false,
      timeout: 60_000,
    })),
    {
      command: `${python} -m uvicorn app:app --host 127.0.0.1 --port ${apiPort}`,
      cwd: repo,
      // The suite signs in many times within a minute; failed-password lockout is still enforced and tested.
      env: { FORGE_DB: db, OPENAI_API_KEY: "", PYTHONPATH: repo, FORGE_LOGIN_RATE_PER_IP: "1000", FORGE_LOGIN_RATE_PER_EMAIL: "1000",
        FORGE_ERP_URL: `http://127.0.0.1:${erpPort}`, FORGE_ERP_API_KEY: "mock-erp-dev-key",
        FORGE_CRM_URL: `http://127.0.0.1:${crmPort}`, FORGE_CRM_API_KEY: "mock-crm-dev-key", ...(process.env.E2E_BACKEND_ENV ? JSON.parse(process.env.E2E_BACKEND_ENV) : {}) },
      url: `http://127.0.0.1:${apiPort}/docs`,
      reuseExistingServer: false,
      timeout: 60_000,
    },
    {
      command: `npx next start -p ${webPort} -H 127.0.0.1`,
      env: { FORGE_API_URL: `http://127.0.0.1:${apiPort}` },
      url: `http://127.0.0.1:${webPort}`,
      reuseExistingServer: false,
      timeout: 60_000,
    },
  ],
});
