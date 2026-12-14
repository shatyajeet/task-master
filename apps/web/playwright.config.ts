import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  workers: 1,
  retries: 0,
  use: { baseURL: "http://localhost:3000" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: {
    // Reset the test database before the services start, never while they run: a reset then
    // would drop the langgraph tables the agent creates at start-up, and runs would fail.
    command: "yarn db:reset --test && yarn dev --e2e",
    cwd: "../..",
    url: "http://localhost:3000",
    reuseExistingServer: false,
    timeout: 120_000,
  },
});
