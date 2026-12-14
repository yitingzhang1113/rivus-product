import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: './tests/e2e',
  // Explicit timeouts prevent silent CI hangs if a test gets stuck waiting
  // for an unfulfilled mock or a route that never resolves.
  timeout: 20000,
  expect: { timeout: 10000 },
  retries: 0,
  use: { baseURL: 'http://127.0.0.1:5173' },
  webServer: {
    command: 'npm run dev -- --host 127.0.0.1',
    url: 'http://127.0.0.1:5173',
    reuseExistingServer: true,
  },
});
