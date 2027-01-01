import { fileURLToPath } from "node:url";
import { defineConfig, devices } from "@playwright/test";

const port = Number(process.env.EXPLORER_E2E_PORT ?? 8797);
const baseURL = `http://127.0.0.1:${port}`;
const demo = process.env.EXPLORER_DEMO_SNAPSHOT;

export default defineConfig({
  testDir: "./e2e",
  testMatch: demo ? "demo.spec.ts" : "explorer.spec.ts",
  forbidOnly: !!process.env.CI,
  workers: 1,
  use: { ...devices["Desktop Chrome"], baseURL, trace: "retain-on-failure", screenshot: "only-on-failure" },
  webServer: {
    command: `uv run --locked --extra rag python -m apps.repo_graph_explorer.tests.fixture_repo --port ${port}${demo ? ' --snapshot "$EXPLORER_DEMO_SNAPSHOT"' : ""}`,
    cwd: fileURLToPath(new URL("../../../", import.meta.url)),
    url: `${baseURL}/`,
    timeout: 120_000,
    gracefulShutdown: { signal: "SIGINT", timeout: 5000 },
  },
});
