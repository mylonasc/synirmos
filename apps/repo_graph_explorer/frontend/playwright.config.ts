import { fileURLToPath } from "node:url";
import { defineConfig, devices } from "@playwright/test";

const port = Number(process.env.EXPLORER_E2E_PORT ?? 8797);
const url = (port: number) => `http://127.0.0.1:${port}`;
const demo = process.env.EXPLORER_DEMO_SNAPSHOT;
const server = (port: number, args = "") => ({
  command: `uv run --locked --extra rag python -m apps.repo_graph_explorer.tests.fixture_repo --port ${port}${args}`,
  cwd: fileURLToPath(new URL("../../../", import.meta.url)),
  url: `${url(port)}/`,
  timeout: 120_000,
  gracefulShutdown: { signal: "SIGINT" as const, timeout: 5000 },
});

export default defineConfig({
  testDir: "./e2e",
  forbidOnly: !!process.env.CI,
  workers: 1,
  use: { ...devices["Desktop Chrome"], trace: "retain-on-failure", screenshot: "only-on-failure" },
  projects: demo ? [{ name: "demo", testMatch: "demo.spec.ts", use: { baseURL: url(port) } }] : [
    { name: "indexed", testMatch: "explorer.spec.ts", use: { baseURL: url(port) } },
    { name: "index-free", testMatch: "fallback.spec.ts", use: { baseURL: url(port + 1) } },
  ],
  webServer: demo ? server(port, ' --snapshot "$EXPLORER_DEMO_SNAPSHOT"')
    : [server(port), server(port + 1, " --no-index")],
});
