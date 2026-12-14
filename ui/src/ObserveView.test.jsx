/**
 * ObserveView component tests.
 *
 * Mock ``fetch`` to return a canned ``/metrics`` payload, render the
 * component, and assert that key metric values surface in the cards.
 * The test does not exercise the polling interval — that is the
 * responsibility of the parser test (``utils/prom.test.js``).
 */

import React from "react";
import { render, screen, waitFor, cleanup, fireEvent, within } from "@testing-library/react";
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";

import ObserveView from "./ObserveView.jsx";

const METRICS_BODY = `# HELP http_requests_total Total HTTP requests
# TYPE http_requests_total counter
http_requests_total{method="GET",path="/strategies",status="200"} 7
http_requests_total{method="GET",path="/metrics",status="200"} 3

# HELP http_requests_in_flight Number of HTTP requests currently being processed
# TYPE http_requests_in_flight gauge
http_requests_in_flight 1

# HELP http_request_duration_seconds HTTP request latency
# TYPE http_request_duration_seconds histogram
http_request_duration_seconds_bucket{method="GET",path="/x",status="200",le="0.005"} 0
http_request_duration_seconds_bucket{method="GET",path="/x",status="200",le="0.01"} 1
http_request_duration_seconds_bucket{method="GET",path="/x",status="200",le="0.05"} 4
http_request_duration_seconds_bucket{method="GET",path="/x",status="200",le="+Inf"} 5

# HELP rivus_ws_connections_active Active WS conns
# TYPE rivus_ws_connections_active gauge
rivus_ws_connections_active{endpoint="chat"} 2
rivus_ws_connections_active{endpoint="pnl"} 0

# HELP rivus_ws_connections_total Total WS conns
# TYPE rivus_ws_connections_total counter
rivus_ws_connections_total{endpoint="chat"} 9
rivus_ws_connections_total{endpoint="pnl"} 4

# HELP rivus_chat_messages_total Chat messages
# TYPE rivus_chat_messages_total counter
rivus_chat_messages_total{status="received"} 11
rivus_chat_messages_total{status="ok"} 10
rivus_chat_messages_total{status="error"} 1

# HELP rivus_chat_response_chars Chat response size
# TYPE rivus_chat_response_chars histogram
rivus_chat_response_chars_sum 4400
rivus_chat_response_chars_count 11

# HELP rivus_mcp_tool_calls_total MCP tool calls
# TYPE rivus_mcp_tool_calls_total counter
rivus_mcp_tool_calls_total{tool="get_strategies",status="ok"} 25
rivus_mcp_tool_calls_total{tool="run_backtest",status="ok"} 3

# HELP rivus_mcp_tool_duration_seconds MCP tool duration
# TYPE rivus_mcp_tool_duration_seconds histogram
rivus_mcp_tool_duration_seconds_sum{tool="get_strategies"} 1.25
rivus_mcp_tool_duration_seconds_count{tool="get_strategies"} 25

# HELP rivus_system_cpu_percent Host CPU %
# TYPE rivus_system_cpu_percent gauge
rivus_system_cpu_percent 13.5

# HELP rivus_system_memory_percent Host memory %
# TYPE rivus_system_memory_percent gauge
rivus_system_memory_percent 47.2

# HELP rivus_service_uptime_seconds Service uptime seconds
# TYPE rivus_service_uptime_seconds gauge
rivus_service_uptime_seconds 125

# HELP rivus_trading_total_pnl Total PnL
# TYPE rivus_trading_total_pnl gauge
rivus_trading_total_pnl 123.45

# HELP rivus_trading_active_engines Active engines
# TYPE rivus_trading_active_engines gauge
rivus_trading_active_engines 2
`;

// Default JSON payloads returned by the supplementary REST endpoints.
// Each test can override individual endpoints via ``mockObserveFetch``.
const DEFAULT_TRADING_METRICS = {
  total_pnl: 250.5,
  total_equity: 10_250.5,
  active_engines: 2,
  win_rate: 0.62,
  max_drawdown: 0.041,
};

const DEFAULT_HEALTH = {
  status: "ok",
  uptime_seconds: 125,
  system: { cpu_percent: 13.5, memory_percent: 47.2, memory_rss_bytes: 5e7 },
  dependencies: { rivus_server: { status: "ok" } },
  alerts: [],
};

const DEFAULT_STRATEGY_HEALTH = { strategies: [] };
const DEFAULT_ML_JOBS = { jobs: [] };

/**
 * Route mocked fetch responses by URL so the prometheus parser and the
 * supplementary REST calls each get the body they expect.
 *
 * The matcher walks a list of (substring → response factory) tuples to
 * keep the configuration data-driven; any unmatched URL falls through to
 * the prometheus body (back-compat for the older single-endpoint tests).
 */
function mockObserveFetch({
  metrics = METRICS_BODY,
  trading = DEFAULT_TRADING_METRICS,
  health = DEFAULT_HEALTH,
  strategyHealth = DEFAULT_STRATEGY_HEALTH,
  mlJobs = DEFAULT_ML_JOBS,
} = {}) {
  return vi.spyOn(global, "fetch").mockImplementation(async (url) => {
    const u = String(url);
    if (u.includes("/api/metrics/trading")) {
      return { ok: true, status: 200, json: async () => trading };
    }
    if (u.includes("/api/health")) {
      return { ok: true, status: 200, json: async () => health };
    }
    if (u.includes("/api/strategies/health")) {
      return { ok: true, status: 200, json: async () => strategyHealth };
    }
    if (u.includes("/api/ml/jobs")) {
      return { ok: true, status: 200, json: async () => mlJobs };
    }
    // Prometheus scrape — return text body.
    return { ok: true, status: 200, text: async () => metrics };
  });
}

function mockMetricsFetch(body = METRICS_BODY) {
  // Back-compat shim: previous tests called this helper directly. Route
  // through ``mockObserveFetch`` so the REST calls still resolve, while
  // the existing assertions about /metrics-derived cards stay intact.
  return mockObserveFetch({ metrics: body });
}

describe("ObserveView", () => {
  beforeEach(() => {
    // jsdom doesn't have ``fetch``; spy it into existence with vi.
    if (!global.fetch) {
      global.fetch = vi.fn();
    }
    // localStorage shim used by ``getAuthHeaders``.
    if (typeof window !== "undefined" && window.localStorage) {
      window.localStorage.setItem("rivus_jwt", "test-token");
    }
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    if (typeof window !== "undefined" && window.localStorage) {
      window.localStorage.removeItem("rivus_jwt");
    }
  });

  it("renders six observability cards after the first /metrics fetch", async () => {
    mockMetricsFetch();
    render(<ObserveView />);

    // Each card has a data-testid for stable selection.
    await waitFor(() => {
      expect(screen.getByTestId("card-http")).toBeInTheDocument();
      expect(screen.getByTestId("card-ws")).toBeInTheDocument();
      expect(screen.getByTestId("card-chat")).toBeInTheDocument();
      expect(screen.getByTestId("card-mcp")).toBeInTheDocument();
      expect(screen.getByTestId("card-system")).toBeInTheDocument();
      expect(screen.getByTestId("card-trading")).toBeInTheDocument();
    });
  });

  it("displays HTTP request totals from canned data", async () => {
    mockMetricsFetch();
    render(<ObserveView />);
    // 7 + 3 = 10 requests total
    await waitFor(() => {
      const http = screen.getByTestId("card-http");
      expect(http.textContent).toContain("10");
    });
  });

  it("renders WS active count per endpoint", async () => {
    mockMetricsFetch();
    render(<ObserveView />);
    await waitFor(() => {
      const ws = screen.getByTestId("card-ws");
      // chat endpoint label and active=2 must appear.
      expect(ws.textContent).toContain("chat");
      expect(ws.textContent).toContain("2 active");
    });
  });

  it("displays chat received / ok / error counts", async () => {
    mockMetricsFetch();
    render(<ObserveView />);
    await waitFor(() => {
      const chat = screen.getByTestId("card-chat");
      expect(chat.textContent).toContain("received");
      expect(chat.textContent).toContain("11");
      expect(chat.textContent).toContain("ok");
      expect(chat.textContent).toContain("10");
      expect(chat.textContent).toContain("error");
    });
  });

  it("ranks MCP tools by call count and renders top entry first", async () => {
    mockMetricsFetch();
    render(<ObserveView />);
    await waitFor(() => {
      const mcp = screen.getByTestId("card-mcp");
      // get_strategies (25) should rank above run_backtest (3).
      const idxStrategies = mcp.textContent.indexOf("get_strategies");
      const idxBacktest = mcp.textContent.indexOf("run_backtest");
      expect(idxStrategies).toBeGreaterThanOrEqual(0);
      expect(idxBacktest).toBeGreaterThanOrEqual(0);
      expect(idxStrategies).toBeLessThan(idxBacktest);
    });
  });

  it("displays an error strip when fetch fails", async () => {
    vi.spyOn(global, "fetch").mockRejectedValue(new Error("boom"));
    render(<ObserveView />);
    await waitFor(() => {
      expect(screen.getByRole("alert").textContent).toContain("boom");
    });
  });

  it("alert strip Retry re-runs the failed fetch and the alert clears on success", async () => {
    // First cycle: /metrics succeeds (samples exist, so the failure is
    // recoverable rather than fatal) while every REST endpoint fails —
    // the role=alert strip renders with a Retry action (spec 016).
    const fetchSpy = vi.spyOn(global, "fetch").mockImplementation(async (url) => {
      const u = String(url);
      if (u.includes("/api/")) {
        throw new Error("rest down");
      }
      return { ok: true, status: 200, text: async () => METRICS_BODY };
    });
    render(<ObserveView />);
    const strip = await screen.findByTestId("observe-alert-strip");
    expect(strip.textContent).toContain("rest down");
    expect(
      within(strip).getByRole("button", { name: "Retry" })
    ).toBeInTheDocument();

    // Recovery: every endpoint succeeds on the retried cycle, so the
    // alert (and its Retry button) disappears.
    fetchSpy.mockImplementation(async (url) => {
      const u = String(url);
      if (u.includes("/api/metrics/trading")) {
        return { ok: true, status: 200, json: async () => DEFAULT_TRADING_METRICS };
      }
      if (u.includes("/api/health")) {
        return { ok: true, status: 200, json: async () => DEFAULT_HEALTH };
      }
      if (u.includes("/api/strategies/health")) {
        return { ok: true, status: 200, json: async () => DEFAULT_STRATEGY_HEALTH };
      }
      if (u.includes("/api/ml/jobs")) {
        return { ok: true, status: 200, json: async () => DEFAULT_ML_JOBS };
      }
      return { ok: true, status: 200, text: async () => METRICS_BODY };
    });
    fireEvent.click(within(strip).getByRole("button", { name: "Retry" }));
    await waitFor(() =>
      expect(screen.queryByTestId("observe-alert-strip")).toBeNull()
    );
  });

  it("shows the Grafana link", async () => {
    mockMetricsFetch();
    render(<ObserveView />);
    await waitFor(() => {
      const link = screen.getByRole("link", { name: /Grafana/i });
      expect(link).toBeInTheDocument();
      expect(link.getAttribute("href")).toContain("localhost:3000");
    });
  });

  it("renders the page header with eyebrow, title and subtitle", async () => {
    mockObserveFetch();
    render(<ObserveView />);
    await waitFor(() => {
      // Eyebrow ('Operations'), title ('Observe') and a subtitle that
      // mentions the polling cadence are all part of the design ref.
      expect(screen.getByText(/Operations/i)).toBeInTheDocument();
      expect(
        screen.getByRole("heading", { name: /Observe/i }),
      ).toBeInTheDocument();
      expect(screen.getByTestId("observe-status").textContent).toMatch(
        /polling \/metrics every/i,
      );
    });
  });

  it("uses the design's obs-grid container for the cards", async () => {
    mockObserveFetch();
    const { container } = render(<ObserveView />);
    await waitFor(() => {
      // The cards should live inside an ``.obs-grid`` and each card
      // should carry the ``obs-panel`` modifier so the design CSS
      // applies the dashed-divider row treatment.
      expect(container.querySelector(".obs-grid")).not.toBeNull();
      expect(container.querySelectorAll(".obs-panel").length).toBe(6);
    });
  });

  it("calls every required REST endpoint with the auth header", async () => {
    const spy = mockObserveFetch();
    render(<ObserveView />);
    // All four supplementary REST endpoints must be hit so the cards
    // can be backed by real data. Prometheus is hit too but that one is
    // covered by the existing tests.
    await waitFor(() => {
      const urls = spy.mock.calls.map((c) => String(c[0]));
      expect(urls.some((u) => u.includes("/api/metrics/trading"))).toBe(true);
      expect(urls.some((u) => u.includes("/api/health"))).toBe(true);
      expect(urls.some((u) => u.includes("/api/strategies/health"))).toBe(
        true,
      );
      expect(urls.some((u) => u.includes("/api/ml/jobs"))).toBe(true);
    });

    // At least one REST call must carry the X-Rivus-Token header that
    // ``getAuthHeaders`` injects when a JWT lives in localStorage.
    const sawAuthHeader = spy.mock.calls.some((c) => {
      const init = c[1] || {};
      const headers = init.headers || {};
      return headers["X-Rivus-Token"] === "test-token";
    });
    expect(sawAuthHeader).toBe(true);
  });

  it("prefers the /api/metrics/trading payload over the prometheus snapshot", async () => {
    // Distinct numbers between the two sources let us assert which path
    // won; the JSON endpoint is the source of truth for trading.
    mockObserveFetch({
      trading: {
        total_pnl: 999.99,
        total_equity: 50_000,
        active_engines: 7,
        win_rate: 0.5,
        max_drawdown: 0.1,
      },
    });
    render(<ObserveView />);
    await waitFor(() => {
      const trading = screen.getByTestId("card-trading");
      expect(trading.textContent).toContain("999.99");
      expect(trading.textContent).toContain("50.00K");
      expect(trading.textContent).toContain("7");
    });
  });

  it("does not poll when no JWT is in localStorage", async () => {
    window.localStorage.removeItem("rivus_jwt");
    const fetchSpy = vi.spyOn(global, "fetch").mockResolvedValue(
      new Response(JSON.stringify({}), { status: 200 })
    );
    render(<ObserveView />);
    // Allow time for any tick to fire (the interval fires async)
    await new Promise((r) => setTimeout(r, 50));
    expect(fetchSpy).not.toHaveBeenCalled();
    fetchSpy.mockRestore();
  });

  it("shows an empty-state row when MCP tool calls have not happened yet", async () => {
    // Strip the MCP rows from the prometheus body so the derive helpers
    // return an empty list. The card should fall back to an empty state.
    const trimmed = METRICS_BODY
      .split("\n")
      .filter((l) => !l.includes("rivus_mcp_"))
      .join("\n");
    mockObserveFetch({ metrics: trimmed });
    render(<ObserveView />);
    await waitFor(() => {
      const mcp = screen.getByTestId("card-mcp");
      // The molecule-driven empty state surfaces the canonical "No data"
      // message; this is the user-visible cue that the card has nothing
      // to show yet — not a mock placeholder.
      expect(mcp.textContent.toLowerCase()).toContain("no calls");
    });
  });
});
