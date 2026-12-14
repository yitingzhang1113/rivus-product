import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(() => {
  const backendPort = process.env.VITE_BACKEND_PORT || "8000";
  const uiPort = Number(process.env.VITE_UI_PORT || "5173");
  const backendBase = `http://127.0.0.1:${backendPort}`;
  const wsBase = `ws://127.0.0.1:${backendPort}`;

  return {
    base: "/",
    plugins: [react()],
    test: {
      environment: "jsdom",
      globals: true,
      setupFiles: ["./src/test-setup.js"],
      // Explicit budget for jsdom mount cost. vitest's 5s default was never
      // deliberately chosen here, and it is thin for a suite that mounts
      // components of this size: the cold mount of WorldviewsView measured
      // 1.6s worst-case under CPU contention (16 cores, load avg ~45 plus 24
      // synthetic burners) before the query fix, 0.8s after. Dev machines here
      // routinely run at 10x oversubscription, where those figures scale past
      // the 5s default. 15s is a budget, not a flake mask — a test exceeding
      // it is genuinely wrong, not merely unlucky.
      testTimeout: 15000,
      // Playwright e2e specs use playwright's own test() — exclude from vitest.
      exclude: ["tests/**", "node_modules/**"],
      coverage: {
        provider: "v8",
        include: ["src/**/*.{js,jsx}"],
      },
    },
    build: {
      rollupOptions: {
        output: {
          manualChunks: {
            "vendor-react": ["react", "react-dom", "react-router-dom"],
            "vendor-misc": ["@marsidev/react-turnstile", "react-aria-components"],
          },
        },
      },
    },
    server: {
      port: uiPort,
      strictPort: true,
      proxy: {
        "/sessions":   backendBase,
        "/api":        backendBase,
        "/auth":       backendBase,
        "/mcp":        backendBase,
        "/metrics":    backendBase,
        "/ws": {
          target: wsBase,
          ws: true,
          changeOrigin: true,
        },
      },
    },
  };
});
