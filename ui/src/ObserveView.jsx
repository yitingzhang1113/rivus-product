/**
 * ObserveView — Rivus operations dashboard.
 *
 * Renders the six-panel grid (HTTP, WebSocket, Chat, MCP, System,
 * Trading) defined by the design reference. Every panel is backed by a
 * real REST endpoint — no mock data anywhere:
 *
 *   • ``GET /metrics``              — Prometheus exposition (HTTP, WS,
 *                                     Chat, MCP, System derived rows).
 *   • ``GET /api/metrics/trading``  — Authoritative trading snapshot
 *                                     for the Trading panel.
 *   • ``GET /api/health``           — Uptime + dependency status used
 *                                     in the page header status line.
 *   • ``GET /api/strategies/health``— Strategy-level health counts for
 *                                     the page header subtitle.
 *   • ``GET /api/ml/jobs``          — Running ML job count for the
 *                                     page header subtitle.
 *
 * The Prometheus poll keeps its existing 10s cadence; the REST calls
 * piggy-back on the same interval. JSON endpoints use ``rivusFetch`` +
 * ``getAuthHeaders`` so the JWT in ``localStorage`` is forwarded.
 *
 * Loading / error / empty states are surfaced via the molecules
 * (``LoadingState``, ``ErrorState``, ``EmptyState``). The design's
 * ``page-head`` / ``obs-grid`` / ``obs-panel`` / ``obs-row`` classes are
 * defined in ``index.css``.
 */

import React, { useCallback, useEffect, useRef, useState } from "react";
import { BASE, getAuthHeaders, rivusFetch } from "./api.js";
import Button from "./components/atoms/Button";
import {
  EmptyState,
  ErrorState,
  LoadingState,
} from "./components/molecules";
import {
  histogramQuantile,
  parsePromText,
  pickByLabels,
  sumByName,
} from "./utils/prom.js";

const POLL_INTERVAL_MS = 10_000;
const GRAFANA_URL = "http://localhost:3000";

// ─── Formatting helpers ─────────────────────────────────────────────
function formatNumber(n, digits = 2) {
  if (!Number.isFinite(n)) return "—";
  if (Math.abs(n) >= 1e6) return `${(n / 1e6).toFixed(digits)}M`;
  if (Math.abs(n) >= 1e3) return `${(n / 1e3).toFixed(digits)}K`;
  return n.toFixed(digits);
}

function formatPct(n) {
  if (!Number.isFinite(n)) return "—";
  return `${n.toFixed(1)}%`;
}

function formatBytes(n) {
  if (!Number.isFinite(n)) return "—";
  const mb = n / (1024 * 1024);
  if (mb >= 1024) return `${(mb / 1024).toFixed(2)} GB`;
  return `${mb.toFixed(1)} MB`;
}

function formatDuration(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "—";
  const s = Math.floor(seconds);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  return `${h}h ${m}m ${sec}s`;
}

function formatSeconds(s) {
  if (!Number.isFinite(s)) return "—";
  if (s < 0.001) return `${(s * 1e6).toFixed(0)}µs`;
  if (s < 1) return `${(s * 1000).toFixed(1)}ms`;
  return `${s.toFixed(2)}s`;
}

function formatRate(n) {
  if (!Number.isFinite(n)) return "—";
  return `${(n * 100).toFixed(1)}%`;
}

function singleValue(samples, name) {
  const found = samples.find((s) => s.name === name);
  return found ? found.value : NaN;
}

// ─── Derivation from Prometheus samples ─────────────────────────────
function deriveHttp(samples) {
  const inFlight = singleValue(samples, "http_requests_in_flight");
  const reqTotal = sumByName(samples, "http_requests_total");
  const buckets = pickByLabels(samples, "http_request_duration_seconds_bucket");
  const p95 = histogramQuantile(buckets, 0.95);
  return { inFlight, reqTotal, p95 };
}

function deriveWs(samples) {
  const activeSamples = pickByLabels(samples, "rivus_ws_connections_active");
  const totalSamples = pickByLabels(samples, "rivus_ws_connections_total");
  const endpoints = new Set();
  for (const s of activeSamples) {
    if (s.labels.endpoint) endpoints.add(s.labels.endpoint);
  }
  for (const s of totalSamples) {
    if (s.labels.endpoint) endpoints.add(s.labels.endpoint);
  }
  const rows = [];
  for (const ep of [...endpoints].sort()) {
    const active = activeSamples.filter((s) => s.labels.endpoint === ep);
    const total = totalSamples.filter((s) => s.labels.endpoint === ep);
    rows.push({
      endpoint: ep,
      active: active.length > 0 ? active[0].value : 0,
      total: total.length > 0 ? total[0].value : 0,
    });
  }
  return rows;
}

function deriveChat(samples) {
  const received = pickByLabels(samples, "rivus_chat_messages_total", {
    status: "received",
  });
  const ok = pickByLabels(samples, "rivus_chat_messages_total", {
    status: "ok",
  });
  const err = pickByLabels(samples, "rivus_chat_messages_total", {
    status: "error",
  });
  const sum = singleValue(samples, "rivus_chat_response_chars_sum");
  const count = singleValue(samples, "rivus_chat_response_chars_count");
  const avgChars =
    Number.isFinite(sum) && Number.isFinite(count) && count > 0
      ? sum / count
      : NaN;
  return {
    received: received.length > 0 ? received[0].value : 0,
    ok: ok.length > 0 ? ok[0].value : 0,
    error: err.length > 0 ? err[0].value : 0,
    avgChars,
  };
}

function deriveMcp(samples) {
  const callSamples = pickByLabels(samples, "rivus_mcp_tool_calls_total");
  const byTool = new Map();
  for (const s of callSamples) {
    const tool = s.labels.tool;
    if (!tool) continue;
    byTool.set(tool, (byTool.get(tool) || 0) + s.value);
  }
  const sumSamples = pickByLabels(
    samples,
    "rivus_mcp_tool_duration_seconds_sum",
  );
  const countSamples = pickByLabels(
    samples,
    "rivus_mcp_tool_duration_seconds_count",
  );
  const meanByTool = new Map();
  for (const s of sumSamples) {
    const tool = s.labels.tool;
    if (!tool) continue;
    const cs = countSamples.find((c) => c.labels.tool === tool);
    if (cs && cs.value > 0) {
      meanByTool.set(tool, s.value / cs.value);
    }
  }
  const rows = [...byTool.entries()]
    .map(([tool, calls]) => ({
      tool,
      calls,
      meanSec: meanByTool.has(tool) ? meanByTool.get(tool) : NaN,
    }))
    .sort((a, b) => b.calls - a.calls)
    .slice(0, 5);
  return rows;
}

function deriveSystem(samples, health) {
  // ``/api/health`` is the authoritative source for system metrics
  // (psutil snapshot collected by the server) but we fall back to the
  // raw gauge values when the health endpoint hasn't responded yet.
  const sys = (health && health.system) || {};
  return {
    cpu: Number.isFinite(sys.cpu_percent)
      ? sys.cpu_percent
      : singleValue(samples, "rivus_system_cpu_percent"),
    mem: Number.isFinite(sys.memory_percent)
      ? sys.memory_percent
      : singleValue(samples, "rivus_system_memory_percent"),
    rss: Number.isFinite(sys.memory_rss_bytes)
      ? sys.memory_rss_bytes
      : singleValue(samples, "rivus_system_memory_rss_bytes"),
    uptime: Number.isFinite(health && health.uptime_seconds)
      ? health.uptime_seconds
      : singleValue(samples, "rivus_service_uptime_seconds"),
  };
}

function deriveTrading(samples, trading) {
  // The ``/api/metrics/trading`` payload is the canonical snapshot —
  // engines/win rate/drawdown all surface there. Prometheus is used as
  // a last-resort fallback so the card still has something to show
  // before the first REST response arrives.
  if (trading && typeof trading === "object") {
    return {
      pnl: Number.isFinite(trading.total_pnl) ? trading.total_pnl : NaN,
      equity: Number.isFinite(trading.total_equity)
        ? trading.total_equity
        : NaN,
      engines: Number.isFinite(trading.active_engines)
        ? trading.active_engines
        : NaN,
      winRate: Number.isFinite(trading.win_rate) ? trading.win_rate : NaN,
      maxDd: Number.isFinite(trading.max_drawdown)
        ? trading.max_drawdown
        : NaN,
    };
  }
  return {
    pnl: singleValue(samples, "rivus_trading_total_pnl"),
    equity: singleValue(samples, "rivus_trading_total_equity"),
    engines: singleValue(samples, "rivus_trading_active_engines"),
    winRate: singleValue(samples, "rivus_trading_win_rate"),
    maxDd: singleValue(samples, "rivus_trading_max_drawdown"),
  };
}

// ─── Polling hook ───────────────────────────────────────────────────
/**
 * Poll every observability endpoint on the same cadence.
 *
 * Each endpoint settles independently so a transient JSON failure
 * never blocks the prometheus-derived cards (and vice versa). The hook
 * tracks a single ``loading`` flag for the very first response cycle
 * so the view can render a skeleton before any data lands.
 */
function useObservabilityData(intervalMs) {
  const [state, setState] = useState({
    samples: [],
    trading: null,
    health: null,
    strategyHealth: null,
    mlJobs: null,
    lastUpdated: null,
    metricsError: null,
    apiError: null,
    loading: true,
  });
  const cancelledRef = useRef(false);

  const tick = useCallback(async () => {
    const headers = getAuthHeaders();
    // Skip polling if not authenticated — avoids 401 spam that triggers
    // the rivus:unauthorized → handleResetAuth() forced-logout chain.
    if (!headers["X-Rivus-Token"]) {
      setState((prev) => ({ ...prev, loading: false }));
      return;
    }
    // Fire all five requests in parallel. We use Promise.allSettled so
    // one slow/failing endpoint never blocks the rest.
    const requests = [
      fetch(`${BASE}/metrics`, { cache: "no-store" }).then(async (r) => {
        if (!r.ok) throw new Error(`/metrics HTTP ${r.status}`);
        return parsePromText(await r.text()).samples;
      }),
      rivusFetch(`${BASE}/api/metrics/trading`, {
        headers,
        rivusLogoutOnUnauthorized: false,
      }).then(async (r) => {
        if (!r.ok) throw new Error(`/api/metrics/trading HTTP ${r.status}`);
        return r.json();
      }),
      rivusFetch(`${BASE}/api/health`, {
        headers,
        rivusLogoutOnUnauthorized: false,
      }).then(async (r) => {
        if (!r.ok) throw new Error(`/api/health HTTP ${r.status}`);
        return r.json();
      }),
      rivusFetch(`${BASE}/api/strategies/health`, {
        headers,
        rivusLogoutOnUnauthorized: false,
      }).then(async (r) => {
        if (!r.ok) throw new Error(`/api/strategies/health HTTP ${r.status}`);
        return r.json();
      }),
      rivusFetch(`${BASE}/api/ml/jobs`, {
        headers,
        rivusLogoutOnUnauthorized: false,
      }).then(async (r) => {
        if (!r.ok) throw new Error(`/api/ml/jobs HTTP ${r.status}`);
        return r.json();
      }),
    ];

    const [metricsRes, tradingRes, healthRes, stratRes, jobsRes] =
      await Promise.allSettled(requests);

    if (cancelledRef.current) return;

    setState((prev) => {
      const metricsError =
        metricsRes.status === "rejected"
          ? metricsRes.reason && metricsRes.reason.message
            ? metricsRes.reason.message
            : String(metricsRes.reason)
          : null;
      // Aggregate REST failures into a single string so the header
      // strip stays compact instead of growing per-endpoint rows.
      const apiErrors = [tradingRes, healthRes, stratRes, jobsRes]
        .filter((r) => r.status === "rejected")
        .map((r) =>
          r.reason && r.reason.message ? r.reason.message : String(r.reason),
        );
      const apiError = apiErrors.length > 0 ? apiErrors.join("; ") : null;
      return {
        samples:
          metricsRes.status === "fulfilled" ? metricsRes.value : prev.samples,
        trading:
          tradingRes.status === "fulfilled" ? tradingRes.value : prev.trading,
        health:
          healthRes.status === "fulfilled" ? healthRes.value : prev.health,
        strategyHealth:
          stratRes.status === "fulfilled" ? stratRes.value : prev.strategyHealth,
        mlJobs: jobsRes.status === "fulfilled" ? jobsRes.value : prev.mlJobs,
        lastUpdated: new Date(),
        metricsError,
        apiError,
        loading: false,
      };
    });
  }, []);

  useEffect(() => {
    cancelledRef.current = false;
    tick();
    const id = setInterval(tick, intervalMs);
    return () => {
      cancelledRef.current = true;
      clearInterval(id);
    };
  }, [intervalMs, tick]);

  return { ...state, refresh: tick };
}

// ─── Panel row builders ─────────────────────────────────────────────
function httpRows(http) {
  return [
    ["requests total", formatNumber(http.reqTotal, 0)],
    ["in flight", formatNumber(http.inFlight, 0)],
    ["p95 latency", formatSeconds(http.p95)],
  ];
}

function wsRows(ws) {
  if (ws.length === 0) return null;
  return ws.map((row) => [
    row.endpoint,
    `${formatNumber(row.active, 0)} active · ${formatNumber(row.total, 0)} total`,
  ]);
}

function chatRows(chat) {
  return [
    ["received", formatNumber(chat.received, 0)],
    ["ok", formatNumber(chat.ok, 0)],
    ["error", formatNumber(chat.error, 0)],
    ["avg response chars", formatNumber(chat.avgChars, 0)],
  ];
}

function mcpRows(mcp) {
  if (mcp.length === 0) return null;
  return mcp.map((row) => [
    row.tool,
    `${formatNumber(row.calls, 0)} · ${formatSeconds(row.meanSec)}`,
  ]);
}

function systemRows(system) {
  return [
    ["CPU", formatPct(system.cpu)],
    ["memory", formatPct(system.mem)],
    ["RSS", formatBytes(system.rss)],
    ["uptime", formatDuration(system.uptime)],
  ];
}

function tradingRows(trading) {
  return [
    ["total P&L", `$${formatNumber(trading.pnl, 2)}`],
    ["total equity", `$${formatNumber(trading.equity, 2)}`],
    ["active engines", formatNumber(trading.engines, 0)],
    ["win rate", formatRate(trading.winRate)],
    ["max drawdown", formatRate(trading.maxDd)],
  ];
}

// ─── Subtitle composition ───────────────────────────────────────────
function buildSubtitle({
  lastUpdated,
  samples,
  strategyHealth,
  mlJobs,
  health,
}) {
  const ago = lastUpdated
    ? `${Math.max(0, Math.round((Date.now() - lastUpdated.getTime()) / 1000))}s ago`
    : "—";
  const parts = [
    `updated ${ago}`,
    `polling /metrics every ${POLL_INTERVAL_MS / 1000}s`,
    `${samples.length} samples`,
  ];
  // Strategy health summary — surface the strategy count when the
  // endpoint returns a list; ignore otherwise so the subtitle stays
  // honest about what was loaded.
  if (strategyHealth && Array.isArray(strategyHealth.strategies)) {
    parts.push(`${strategyHealth.strategies.length} strategies`);
  }
  if (mlJobs && Array.isArray(mlJobs.jobs)) {
    const running = mlJobs.jobs.filter(
      (j) => j && j.status === "running",
    ).length;
    parts.push(`${running} ML jobs running`);
  }
  if (health && typeof health.status === "string") {
    parts.push(`status ${health.status}`);
  }
  return parts.join(" · ");
}

// ─── Panel primitive ────────────────────────────────────────────────
function ObsPanel({ label, rows, emptyMessage, testid }) {
  return (
    <div className="card obs-panel" data-testid={testid}>
      <div className="card-head">
        <h4 className="card-title">{label}</h4>
      </div>
      <div className="obs-rows">
        {rows === null || rows === undefined ? (
          <EmptyState message={emptyMessage} />
        ) : (
          rows.map(([k, v], i) => (
            <div key={`${k}-${i}`} className="obs-row">
              <span className="obs-row-k mono">{k}</span>
              <span className="obs-row-v mono">{v}</span>
            </div>
          ))
        )}
      </div>
    </div>
  );
}

// ─── View ───────────────────────────────────────────────────────────
export default function ObserveView() {
  const {
    samples,
    trading,
    health,
    strategyHealth,
    mlJobs,
    lastUpdated,
    metricsError,
    apiError,
    loading,
    refresh,
  } = useObservabilityData(POLL_INTERVAL_MS);

  const http = deriveHttp(samples);
  const ws = deriveWs(samples);
  const chat = deriveChat(samples);
  const mcp = deriveMcp(samples);
  const system = deriveSystem(samples, health);
  const tradingDerived = deriveTrading(samples, trading);

  const subtitle = buildSubtitle({
    lastUpdated,
    samples,
    strategyHealth,
    mlJobs,
    health,
  });

  // Both data sources broken on the first cycle and nothing rendered
  // yet — show a recoverable error card instead of a misleading empty
  // grid. ``metricsError`` is the more visible failure because every
  // card depends on the prometheus snapshot.
  const fatalError =
    !loading && metricsError && samples.length === 0 ? metricsError : null;

  return (
    <div className="view">
      <header className="view-header page-head">
        <div className="page-head-l">
          <div className="kicker page-eyebrow">Operations</div>
          <h1 className="view-title page-title">Observe</h1>
          <div className="view-subtitle page-sub" data-testid="observe-status">
            {subtitle}
          </div>
        </div>
        <div className="view-actions page-head-r">
          <a
            href={GRAFANA_URL}
            target="_blank"
            rel="noreferrer"
            className="btn btn-outline btn-sm"
          >
            Open Grafana ↗
          </a>
        </div>
      </header>

      <div className="page-body">
        {/*
         * Single consolidated alert strip. We render *either* the
         * compact strip *or* the larger ErrorState card — never both —
         * so accessibility tooling sees one ``role=alert`` per error
         * cycle instead of duplicating the message.
         */}
        {!fatalError && (metricsError || apiError) && (
          <div
            role="alert"
            data-testid="observe-alert-strip"
            style={{
              background: "var(--bg-3)",
              border: "1px solid var(--line-2)",
              color: "var(--ink)",
              padding: "8px 12px",
              fontFamily: "var(--mono)",
              fontSize: 12,
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 12,
            }}
          >
            <div
              style={{
                display: "flex",
                flexDirection: "column",
                gap: 4,
                minWidth: 0,
              }}
            >
              {metricsError && <span>/metrics fetch error: {metricsError}</span>}
              {apiError && <span>REST endpoint error: {apiError}</span>}
            </div>
            {/* Same affordance as the fatal ErrorState below so both error
                surfaces recover the same way (spec 016). */}
            <Button variant="ghost" size="sm" onClick={refresh}>
              Retry
            </Button>
          </div>
        )}

        {loading && (
          <LoadingState rows={6} cols={3} style={{ marginTop: 4 }} />
        )}

        {fatalError && !loading && (
          <ErrorState error={fatalError} onRetry={refresh} />
        )}

        {!loading && (
          <div className="obs-grid">
            <ObsPanel
              label="HTTP"
              rows={httpRows(http)}
              testid="card-http"
            />
            <ObsPanel
              label="WebSocket"
              rows={wsRows(ws)}
              emptyMessage="no traffic yet"
              testid="card-ws"
            />
            <ObsPanel
              label="Chat"
              rows={chatRows(chat)}
              testid="card-chat"
            />
            <ObsPanel
              label="MCP Tools"
              rows={mcpRows(mcp)}
              emptyMessage="no calls yet"
              testid="card-mcp"
            />
            <ObsPanel
              label="System"
              rows={systemRows(system)}
              testid="card-system"
            />
            <ObsPanel
              label="Trading"
              rows={tradingRows(tradingDerived)}
              testid="card-trading"
            />
          </div>
        )}
      </div>
    </div>
  );
}
