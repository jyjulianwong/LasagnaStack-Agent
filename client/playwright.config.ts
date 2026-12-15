import { defineConfig } from "@playwright/test";

// End to end: the built frontend (dist/), served by the real backend and chat engine
// with a scripted LLM (tests/server/scenario.py), so no Gemini key is needed. Build first:
//   npm run build && npm run e2e
// PW_CHROMIUM_PATH points at an already-downloaded Chromium if `npx playwright install`
// hasn't been run for this Playwright version.
const port = 8299;

export default defineConfig({
  testDir: "e2e",
  timeout: 120_000,
  use: {
    baseURL: `http://127.0.0.1:${port}`,
    trace: "off",
    launchOptions: process.env.PW_CHROMIUM_PATH
      ? { executablePath: process.env.PW_CHROMIUM_PATH }
      : {},
  },
  webServer: {
    command: `uv run python -m tests.server.scenario ${port}`,
    cwd: "..",
    url: `http://127.0.0.1:${port}/`,
    reuseExistingServer: false,
    timeout: 60_000,
  },
});
