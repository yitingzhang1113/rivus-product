// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";

import viteConfig from "./vite.config.js";

describe("Vite websocket proxy routing", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("keeps /ws proxied to the Rivus server when an agent worker port is configured", () => {
    vi.stubEnv("VITE_BACKEND_PORT", "51091");
    vi.stubEnv("VITE_BACKEND_WS_PORT", "51095");

    const config = viteConfig();

    expect(config.server.proxy["/ws"].target).toBe("ws://127.0.0.1:51091");
  });

  it("binds the Vite dev server to VITE_UI_PORT and refuses to hop", () => {
    vi.stubEnv("VITE_UI_PORT", "10513");

    const config = viteConfig();

    expect(config.server.port).toBe(10513);
    expect(config.server.strictPort).toBe(true);
  });

  it("does not proxy frontend route paths that must render the React auth shell", () => {
    const config = viteConfig();
    const proxied = config.server.proxy;

    for (const route of ["/alpha-pool", "/strategies", "/backtests", "/research"]) {
      expect(proxied).not.toHaveProperty(route);
    }
    expect(proxied).toHaveProperty("/api");
    expect(proxied).toHaveProperty("/mcp");
    expect(proxied["/mcp"]).toBe("http://127.0.0.1:8000");
  });
});
