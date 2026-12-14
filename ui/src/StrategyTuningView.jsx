import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  fetchBacktestJobV2,
  fetchBacktestsV2,
  fetchDeployTemplates,
  fetchResearchConfigs,
  fetchRunBacktest,
  fetchStrategyConfig,
  fetchWorldviews,
  promoteBacktest,
} from "./api";
import { decodeStrategyName } from "./utils/strategyNames";
import LoadingState from "./components/molecules/LoadingState";
import ErrorState from "./components/molecules/ErrorState";
import EmptyState from "./components/molecules/EmptyState";

const DEFAULT_START_DATE = "2022-01-01";
const DEFAULT_END_DATE = "2024-06-30";
const QUERY_PARAM = Object.freeze({
  WORLDVIEW_ID: "worldview_id",
});
const STRATEGY_MODE = Object.freeze({
  RESEARCH: "research",
});
const BACKTEST_SOURCE = "strategy_tuning";
const MEMORY_PROFILE = Object.freeze({
  STANDARD: "standard",
  MEDIUM_MEMORY: "medium_memory",
  HIGH_MEMORY: "high_memory",
});
const CONFIG_FIELD = Object.freeze({
  STRATEGY_PARAMS: "strategy_params",
  WORLDVIEW_ID: "worldview_id",
  BAR_FREQUENCIES: "bar_frequencies",
  PRIMARY_FREQUENCY: "primary_frequency",
  FEES_BPS: "fees_bps",
  SLIPPAGE_BPS: "slippage_bps",
  MAX_HISTORICAL_BARS: "max_historical_bars",
});
const JOB_STATUS = Object.freeze({
  OK: "ok",
  QUEUED: "queued",
  RUNNING: "running",
  DONE: "done",
  COMPLETE: "complete",
  COMPLETED: "completed",
  FAILED: "failed",
  ERROR: "error",
});

const TERMINAL_STATUSES = new Set([
  JOB_STATUS.DONE,
  JOB_STATUS.COMPLETE,
  JOB_STATUS.COMPLETED,
  JOB_STATUS.FAILED,
  JOB_STATUS.ERROR,
]);

const POLL_INTERVAL_MS = 5000;

function activeWorldviewIdFromLocation() {
  if (typeof window === "undefined") return "";
  const search = window.location?.search || "";
  if (search) {
    const fromSearch = new URLSearchParams(search).get(QUERY_PARAM.WORLDVIEW_ID);
    if (fromSearch) return fromSearch;
  }
  const hash = window.location?.hash || "";
  const queryIndex = hash.indexOf("?");
  if (queryIndex < 0) return "";
  return new URLSearchParams(hash.slice(queryIndex + 1)).get(QUERY_PARAM.WORLDVIEW_ID) || "";
}

function replaceWorldviewIdInLocation(worldviewId) {
  if (typeof window === "undefined" || !worldviewId) return;
  const hash = window.location?.hash || "";
  const hashQueryIndex = hash.indexOf("?");
  if (hash.startsWith("#/") && hashQueryIndex >= 0) {
    const hashPath = hash.slice(0, hashQueryIndex);
    const hashParams = new URLSearchParams(hash.slice(hashQueryIndex + 1));
    hashParams.set(QUERY_PARAM.WORLDVIEW_ID, worldviewId);
    window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}${hashPath}?${hashParams.toString()}`);
    return;
  }
  if (hash.startsWith("#/")) {
    window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}${hash}?${QUERY_PARAM.WORLDVIEW_ID}=${encodeURIComponent(worldviewId)}`);
    return;
  }
  const params = new URLSearchParams(window.location.search || "");
  params.set(QUERY_PARAM.WORLDVIEW_ID, worldviewId);
  window.history.replaceState(null, "", `${window.location.pathname}?${params.toString()}${hash}`);
}

function isTerminal(status) {
  return TERMINAL_STATUSES.has(status);
}

function isRunning(status) {
  return status === JOB_STATUS.RUNNING || status === JOB_STATUS.QUEUED;
}

function timestampSortKey(value) {
  if (value === null || value === undefined || value === "") return "";
  if (typeof value === "number") return String(value).padStart(16, "0");
  return String(value);
}

// Demo design maps statuses to chip color classes: up (complete), accent
// (running), info (queued), down (failed/error). Anything else falls back
// to the default neutral chip.
function statusChipClass(status) {
  if (
    status === JOB_STATUS.COMPLETE ||
    status === JOB_STATUS.COMPLETED ||
    status === JOB_STATUS.DONE
  ) return "up";
  if (status === JOB_STATUS.RUNNING) return "accent";
  if (status === JOB_STATUS.QUEUED) return "info";
  if (status === JOB_STATUS.FAILED || status === JOB_STATUS.ERROR) return "down";
  return "";
}

// Infer a UI input type from the JS runtime type of the original config
// value. Booleans render as checkboxes, numbers as numeric inputs, arrays
// and objects fall back to a JSON text field, and everything else is a
// plain text input.
function inferParamType(value) {
  if (typeof value === "boolean") return "bool";
  if (typeof value === "number") return "number";
  if (Array.isArray(value) || (value !== null && typeof value === "object")) return "json";
  return "text";
}

// Parse a string edit back into the original value's type. Numbers and
// booleans keep their runtime type; JSON strings are parsed; empty numeric
// fields fall back to the default. Returns {ok, value, error}.
function parseParamValue(type, raw, fallback) {
  if (type === "bool") {
    return { ok: true, value: Boolean(raw) };
  }
  if (type === "number") {
    if (raw === "" || raw === null || raw === undefined) {
      return { ok: true, value: fallback };
    }
    const n = Number(raw);
    if (!Number.isFinite(n)) {
      return { ok: false, error: "not a number" };
    }
    return { ok: true, value: n };
  }
  if (type === "json") {
    if (raw === "") return { ok: true, value: fallback };
    try {
      return { ok: true, value: JSON.parse(raw) };
    } catch (e) {
      return { ok: false, error: `invalid JSON: ${e.message}` };
    }
  }
  return { ok: true, value: raw };
}

// Render the sharpe metric on a job row. Backend stores it as a float on
// `metrics.sharpe` (when the run is complete); we show "—" while the run is
// still pending or the field is missing so the table doesn't pretend a value
// exists.
function formatSharpe(job) {
  const v = job && job.metrics && job.metrics.sharpe;
  if (typeof v !== "number" || !Number.isFinite(v)) return "—";
  return v.toFixed(2);
}

// Same idea for the return column. The backend keeps it as a fractional
// number (0.184 → +18.4%); preserve the leading "+" for non-negative values
// so the chip styling can highlight wins.
function formatReturn(job) {
  const v = job && job.metrics && job.metrics.total_return;
  if (typeof v !== "number" || !Number.isFinite(v)) return "—";
  const pct = v * 100;
  const sign = pct >= 0 ? "+" : "";
  return `${sign}${pct.toFixed(1)}%`;
}

// Build a progress fraction in [0,1] for the bar. Backends that don't
// report explicit progress use 1.0 on terminal statuses and 0.0
// otherwise, so the bar stays meaningful even for older jobs.
function progressFraction(job) {
  if (typeof job.progress === "number" && Number.isFinite(job.progress)) {
    return Math.max(0, Math.min(1, job.progress));
  }
  if (isTerminal(job.status)) return 1;
  if (job.status === JOB_STATUS.RUNNING) return 0.5;
  return 0;
}

function formatStartedAt(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function numericCapital(value, fallback = 100000) {
  const n = Number(value);
  return Number.isFinite(n) && n > 0 ? n : fallback;
}

function LogTerminal({ lines, status }) {
  const preRef = useRef(null);
  useEffect(() => {
    const el = preRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [lines]);

  return (
    <div
      style={{
        marginTop: 8,
        border: "1px solid var(--line)",
        borderRadius: "var(--r-sm)",
        background: "var(--bg)",
        overflow: "hidden",
      }}
    >
      <div
        style={{
          padding: "6px 12px",
          borderBottom: "1px solid var(--line)",
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          color: "var(--accent)",
          fontFamily: "var(--mono)",
          fontSize: 11,
          textTransform: "uppercase",
          letterSpacing: 1,
        }}
      >
        <span>Backtest logs</span>
        <span style={{ color: isTerminal(status) ? "var(--up)" : "var(--ink-3)" }}>
          {isTerminal(status) ? "✓ " + status : "streaming..."}
        </span>
      </div>
      <pre
        ref={preRef}
        style={{
          margin: 0,
          padding: 12,
          maxHeight: 320,
          overflowY: "auto",
          color: "var(--ink)",
          fontFamily: "var(--mono)",
          fontSize: 12,
          lineHeight: 1.4,
          whiteSpace: "pre-wrap",
          wordBreak: "break-word",
        }}
      >
        {lines.length > 0
          ? lines.join("\n")
          : isRunning(status)
            ? "Waiting for output..."
            : "(no log output captured)"}
      </pre>
    </div>
  );
}

// Strategy Tuning: pick a strategy, see its default params, edit any of
// them, run a backtest with the overridden params. Scratchpad for testing
// a strategy with custom parameters before promoting changes.
//
// Layout (matches TuningView in the design reference):
//   ┌── page-head ─────────────────────────────────────────────┐
//   │ eyebrow / title / sub-copy        │   Start / End inputs │
//   └──────────────────────────────────────────────────────────┘
//   ┌── page-body ─────────────────────────────────────────────┐
//   │ Parameters card  ── Reset · Run sweep                    │
//   │ Backtest jobs card  ── status chip · progress · sharpe   │
//   └──────────────────────────────────────────────────────────┘
//
// Data sources (all real API calls — no mock data):
//   1. /api/deploy/templates  (fetchDeployTemplates)
//   2. /api/deploy/templates/{id}/config  (fetchStrategyConfig)
//      The selected strategy's full JSON config; `strategy_params` populates
//      the editable grid.
//   3. POST /backtests  (fetchRunBacktest)
//      Submits `{strategy_name, universe, start/end dates, initial_capital,
//      config_overrides}`. Returns a job_id which is appended to the table.
//   4. GET /api/backtests?source=strategy_tuning  (fetchBacktestsV2)
//      The Backtest jobs table; polled every 5s while any row is running.
//   5. GET /api/backtests/{job_id}  (fetchBacktestJobV2)
//      Enriches the row with the streaming log when a row is expanded.
// A completed backtest is promotable to paper iff it finished cleanly (not
// failed/errored) and has not already been promoted. The backend gate is
// exactly status === "completed" — "complete"/"done" would surface a button
// that returns a confusing 400, so we match the backend precisely here. The
// backend re-checks the sharpe gate + ownership; this only gates visibility.
function isPromotableJob(job) {
  if (!job) return false;
  if (job.status !== "completed") {
    return false;
  }
  return !job.deployed && !job.deployment_id;
}

export default function StrategyTuningView({ initialStrategyId, setActiveView } = {}) {
  // strategies is an array of { id, mode, key, label } objects.
  const [strategies, setStrategies] = useState([]);
  const [strategiesLoading, setStrategiesLoading] = useState(true);
  const [strategyId, setStrategyId] = useState("");
  const [startDate, setStartDate] = useState(DEFAULT_START_DATE);
  const [endDate, setEndDate] = useState(DEFAULT_END_DATE);
  const [memoryProfile, setMemoryProfile] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState(null);

  const [defaultParams, setDefaultParams] = useState({});
  const [paramEdits, setParamEdits] = useState({});
  const [paramsLoading, setParamsLoading] = useState(false);
  const [paramsError, setParamsError] = useState(null);
  const [selectedConfig, setSelectedConfig] = useState(null);

  const [jobs, setJobs] = useState([]);
  const [jobsLoading, setJobsLoading] = useState(true);
  const [jobsError, setJobsError] = useState(null);
  const [expanded, setExpanded] = useState({});
  // Per-job promote state keyed by job_id: {status:"pending"|"ok"|"error",
  // engineId, error}. Lets each completed row show its own spinner/result.
  const [promoteState, setPromoteState] = useState({});
  const [defaultWorldviewId, setDefaultWorldviewId] = useState("");
  const mountedRef = useRef(true);
  const pollTimerRef = useRef(null);
  const activeWorldviewId = activeWorldviewIdFromLocation() || defaultWorldviewId;

  const mergeJobUpdate = useCallback((jobId, patch) => {
    setJobs((prev) => prev.map((j) => (j.job_id === jobId ? { ...j, ...patch } : j)));
  }, []);

  const handlePromote = useCallback(
    async (jobId) => {
      setPromoteState((prev) => ({ ...prev, [jobId]: { status: "pending" } }));
      try {
        const res = await promoteBacktest(jobId);
        if (!mountedRef.current) return;
        // Reflect the new deployed state so the button hides on re-render.
        mergeJobUpdate(jobId, {
          deployed: true,
          deployment_id: res.deployment_id,
        });
        setPromoteState((prev) => ({
          ...prev,
          [jobId]: { status: "ok", engineId: res.engine_id },
        }));
      } catch (e) {
        if (!mountedRef.current) return;
        setPromoteState((prev) => ({
          ...prev,
          [jobId]: { status: "error", error: e.message || String(e) },
        }));
      }
    },
    [mergeJobUpdate],
  );

  useEffect(() => {
    if (activeWorldviewId) return undefined;
    let cancelled = false;
    fetchWorldviews()
      .then((worldviews) => {
        if (cancelled) return;
        const firstWorldview = Array.isArray(worldviews)
          ? worldviews.find((wv) => wv && (wv.id || wv.name))
          : null;
        const worldviewId = firstWorldview?.id || firstWorldview?.name || "";
        if (!worldviewId) {
          setStrategiesLoading(false);
          return;
        }
        replaceWorldviewIdInLocation(worldviewId);
        setDefaultWorldviewId(worldviewId);
      })
      .catch(() => {
        if (!cancelled) setStrategiesLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [activeWorldviewId]);

  // Populate the strategy dropdown from worldview-scoped deploy/research rows.
  useEffect(() => {
    let cancelled = false;
    if (!activeWorldviewId) {
      return () => {
        cancelled = true;
      };
    }
    setStrategiesLoading(true);
    (async () => {
      const [tmpls, researchConfigs] = await Promise.all([
        fetchDeployTemplates(activeWorldviewId).catch(() => null),
        fetchResearchConfigs(activeWorldviewId).catch(() => null),
      ]);
      const toItems = (rows, defaultMode = "") =>
        Array.isArray(rows)
          ? rows
              .filter((t) => t && typeof t.strategy_id === "string" && t.strategy_id.length > 0)
              .map((t) => {
                const rawName = t.display_name || t.strategy_name || t.strategy_id;
                const mode = typeof t.mode === "string" && t.mode ? t.mode : defaultMode;
                const modeSuffix = mode ? ` [${mode}]` : "";
                return {
                  id: t.strategy_id,
                  mode,
                  key: `${t.strategy_id}::${mode}`,
                  label: `${rawName}${modeSuffix}`,
                };
              })
          : [];
      const byKey = new Map();
      for (const item of [...toItems(researchConfigs, STRATEGY_MODE.RESEARCH), ...toItems(tmpls)]) {
        if (!byKey.has(item.key)) byKey.set(item.key, item);
      }
      const items = [...byKey.values()];
      function pickInitial(list, prev) {
        const keys = list.map((s) => s.key);
        if (initialStrategyId) {
          const match = list.find((s) => s.id === initialStrategyId);
          if (match) return match.key;
        }
        return keys.includes(prev) ? prev : list[0].key;
      }
      if (!cancelled) {
        setStrategies(items);
        if (items.length > 0) {
          setStrategyId((prev) => pickInitial(items, prev));
        } else {
          setStrategyId("");
        }
        setStrategiesLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [activeWorldviewId, initialStrategyId]);

  // When the selected strategy changes, fetch its full config and pull the
  // canonical strategy_params dict out.
  useEffect(() => {
    if (!strategyId) return undefined;
    let cancelled = false;
    setParamsLoading(true);
    setParamsError(null);
    setDefaultParams({});
    setParamEdits({});
    setSelectedConfig(null);
    (async () => {
      const sepIdx = strategyId.indexOf("::");
      const realId = sepIdx >= 0 ? strategyId.slice(0, sepIdx) : strategyId;
      const realMode = sepIdx >= 0 ? strategyId.slice(sepIdx + 2) : "";
      const cfg = realMode
        ? await fetchStrategyConfig(realId, realMode).catch((e) => ({ _error: e.message }))
        : null;
      if (cancelled) return;
      if (cfg && cfg._error) {
        setParamsError(cfg._error);
        setParamsLoading(false);
        return;
      }
      setSelectedConfig(cfg && typeof cfg === "object" ? cfg : null);
      const params = cfg && cfg[CONFIG_FIELD.STRATEGY_PARAMS];
      if (!params || typeof params !== "object") {
        setParamsError("Config is missing required strategy_params");
        setParamsLoading(false);
        return;
      }
      setDefaultParams(params);
      const edits = {};
      for (const [k, v] of Object.entries(params)) {
        const t = inferParamType(v);
        if (t === "bool") edits[k] = Boolean(v);
        else if (t === "json") edits[k] = JSON.stringify(v);
        else edits[k] = v === null || v === undefined ? "" : String(v);
      }
      setParamEdits(edits);
      setParamsLoading(false);
    })();
    return () => {
      cancelled = true;
    };
  }, [strategyId]);

  const loadJobs = useCallback(async () => {
    setJobsError(null);
    let resp;
    try {
      resp = await fetchBacktestsV2("strategy_tuning");
    } catch (e) {
      if (mountedRef.current) {
        setJobsError(e.message || String(e));
        setJobsLoading(false);
      }
      return;
    }
    if (!mountedRef.current || !resp || !Array.isArray(resp.backtests)) {
      if (mountedRef.current) setJobsLoading(false);
      return;
    }
    setJobs((prev) => {
      const existing = new Map(prev.map((j) => [j.job_id, j]));
      const merged = resp.backtests.map((j) => {
        const old = existing.get(j.job_id);
        const cfg = j.config || {};
        const { strategy_name: _sn, universe: _u, ...overrides } = cfg;
        return {
          job_id: j.job_id,
          strategy_id: j.strategy_id,
          strategy_display_name: j.strategy_display_name || null,
          config_name: j.config_name || null,
          status: j.status,
          progress: typeof j.progress === "number" ? j.progress : undefined,
          metrics: j.metrics || old?.metrics || {},
          start_date: j.start_date,
          end_date: j.end_date,
          started_at: j.created_at,
          overrides,
          log_lines: Array.isArray(j.logs) ? j.logs.length : 0,
          logs: Array.isArray(j.logs) && j.logs.length > 0
            ? j.logs
            : old?.logs || [],
        };
      });
      merged.sort((a, b) => {
        const ar = isRunning(a.status) ? 0 : 1;
        const br = isRunning(b.status) ? 0 : 1;
        if (ar !== br) return ar - br;
        return timestampSortKey(b.started_at).localeCompare(
          timestampSortKey(a.started_at)
        );
      });
      return merged;
    });
    setJobsLoading(false);
  }, []);

  const refreshJobLogs = useCallback(
    async (jobId) => {
      const data = await fetchBacktestJobV2(jobId).catch(() => null);
      if (!mountedRef.current || !data) return;
      const cfg = data.config || {};
      const { strategy_name: _sn, universe: _u, ...overrides } = cfg;
      mergeJobUpdate(jobId, {
        status: data.status || JOB_STATUS.RUNNING,
        strategy_id: data.strategy_id,
        strategy_display_name: data.strategy_display_name || null,
        config_name: data.config_name || null,
        progress: typeof data.progress === "number" ? data.progress : undefined,
        metrics: data.metrics,
        start_date: data.start_date,
        end_date: data.end_date,
        overrides,
        logs: Array.isArray(data.logs) ? data.logs : [],
      });
    },
    [mergeJobUpdate],
  );

  useEffect(() => {
    mountedRef.current = true;
    loadJobs();
    return () => {
      mountedRef.current = false;
      if (pollTimerRef.current) {
        clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
    };
  }, [loadJobs]);

  useEffect(() => {
    const anyRunning = jobs.some((j) => isRunning(j.status));
    if (!anyRunning) {
      if (pollTimerRef.current) {
        clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
      return undefined;
    }
    if (pollTimerRef.current) return undefined;

    const tick = async () => {
      await loadJobs();
      const runningExpanded = jobs.filter(
        (j) => isRunning(j.status) && expanded[j.job_id],
      );
      await Promise.all(runningExpanded.map((j) => refreshJobLogs(j.job_id)));
    };
    pollTimerRef.current = setInterval(tick, POLL_INTERVAL_MS);
    return () => {
      if (pollTimerRef.current) {
        clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
    };
  }, [jobs, expanded, loadJobs, refreshJobLogs]);

  function buildOverrides() {
    const out = {};
    for (const [k, v] of Object.entries(defaultParams)) {
      const t = inferParamType(v);
      const raw = paramEdits[k];
      const parsed = parseParamValue(t, raw, v);
      if (!parsed.ok) {
        throw new Error(`Parameter "${k}": ${parsed.error}`);
      }
      out[k] = parsed.value;
    }
    return out;
  }

  function handleReset() {
    const edits = {};
    for (const [k, v] of Object.entries(defaultParams)) {
      const t = inferParamType(v);
      if (t === "bool") edits[k] = Boolean(v);
      else if (t === "json") edits[k] = JSON.stringify(v);
      else edits[k] = v === null || v === undefined ? "" : String(v);
    }
    setParamEdits(edits);
    setError(null);
  }

  async function handleRun(e, period = null) {
    if (e) e.preventDefault();
    if (submitting) return;
    setSubmitting(true);
    setError(null);
    let overrides;
    try {
      overrides = buildOverrides();
    } catch (err) {
      setError(err.message);
      setSubmitting(false);
      return;
    }
    try {
      const sepIdx = strategyId.indexOf("::");
      const realId = sepIdx >= 0 ? strategyId.slice(0, sepIdx) : strategyId;
      const cfg = selectedConfig && typeof selectedConfig === "object" ? selectedConfig : {};
      const executableStrategy =
        typeof cfg.strategy_name === "string" && cfg.strategy_name.length > 0
          ? cfg.strategy_name
          : realId;
      const variantId =
        typeof cfg.variant_id === "string" && cfg.variant_id.length > 0
          ? cfg.variant_id
          : typeof cfg.strategy_variant_id === "string" && cfg.strategy_variant_id.length > 0
            ? cfg.strategy_variant_id
            : realId;
      const { instruments: universe, initial_capital: capital, ...rest } =
        overrides || {};
      const configUniverse =
        Array.isArray(cfg.instruments) && cfg.instruments.length > 0
          ? cfg.instruments
          : Array.isArray(cfg.universe) && cfg.universe.length > 0
            ? cfg.universe
            : [];
      const runUniverse = Array.isArray(universe) && universe.length > 0
        ? universe
        : configUniverse;
      if (!runUniverse || !Array.isArray(runUniverse) || runUniverse.length === 0) {
        throw new Error("universe (instruments) is required to run a backtest");
      }
      const configOverrides = { ...rest };
      if (cfg[CONFIG_FIELD.STRATEGY_PARAMS] && typeof cfg[CONFIG_FIELD.STRATEGY_PARAMS] === "object") {
        configOverrides[CONFIG_FIELD.STRATEGY_PARAMS] = {
          ...cfg[CONFIG_FIELD.STRATEGY_PARAMS],
          ...rest,
          instruments: runUniverse,
        };
      }
      if (variantId && variantId !== executableStrategy) {
        configOverrides.variant_id = variantId;
      }
      for (const key of [
        CONFIG_FIELD.WORLDVIEW_ID,
        CONFIG_FIELD.BAR_FREQUENCIES,
        CONFIG_FIELD.PRIMARY_FREQUENCY,
        CONFIG_FIELD.FEES_BPS,
        CONFIG_FIELD.SLIPPAGE_BPS,
        CONFIG_FIELD.MAX_HISTORICAL_BARS,
      ]) {
        if (cfg[key] !== undefined && configOverrides[key] === undefined) {
          configOverrides[key] = cfg[key];
        }
      }
      const initialCapital = capital !== undefined
        ? numericCapital(capital)
        : numericCapital(cfg.initial_capital);
      const payload = {
        strategy_name: executableStrategy,
        strategy_id: variantId,
        universe: runUniverse,
        initial_capital: initialCapital,
        config_overrides: configOverrides,
        source: BACKTEST_SOURCE,
      };
      if (period) {
        payload.period = period;
        if (!configOverrides[CONFIG_FIELD.WORLDVIEW_ID] && activeWorldviewId) {
          configOverrides[CONFIG_FIELD.WORLDVIEW_ID] = activeWorldviewId;
          payload.config_overrides = configOverrides;
        }
        if (!payload.config_overrides[CONFIG_FIELD.WORLDVIEW_ID]) {
          throw new Error("Run IS/OOS requires an active worldview");
        }
      } else {
        payload.start_date = startDate;
        payload.end_date = endDate;
      }
      if (memoryProfile) payload.memory_profile = memoryProfile;
      const resp = await fetchRunBacktest(payload);
      if (!mountedRef.current) return;
      const jobId = resp && resp.job_id;
      if (!jobId) {
        throw new Error("Backend did not return a job_id");
      }
      const selectedStrategy = strategies.find((s) => s.key === strategyId);
      const initialStatus =
        resp.status === JOB_STATUS.OK ? JOB_STATUS.RUNNING : resp.status || JOB_STATUS.RUNNING;
      const newJob = {
        job_id: jobId,
        strategy_id: realId,
        strategy_display_name: selectedStrategy ? selectedStrategy.label : null,
        config_name: null,
        status: initialStatus,
        progress: 0,
        metrics: {},
        start_date: period ? (resp.start_date || period) : startDate,
        end_date: period ? (resp.end_date || period) : endDate,
        started_at: new Date().toISOString(),
        overrides,
        log_lines: 0,
        logs: [],
      };
      setJobs((prev) => [newJob, ...prev.filter((j) => j.job_id !== jobId)]);
      setExpanded((prev) => ({ ...prev, [jobId]: true }));
    } catch (err) {
      if (mountedRef.current) setError(err.message);
    } finally {
      if (mountedRef.current) setSubmitting(false);
    }
  }

  async function toggleExpanded(jobId) {
    const willOpen = !expanded[jobId];
    setExpanded((prev) => ({ ...prev, [jobId]: willOpen }));
    if (willOpen) {
      await refreshJobLogs(jobId);
    }
  }

  const sortedJobs = useMemo(() => jobs, [jobs]);
  const paramEntries = useMemo(
    () => Object.entries(defaultParams),
    [defaultParams],
  );
  const strategyLabelMap = useMemo(() => {
    const byKey = Object.fromEntries(strategies.map((s) => [s.key, s.label]));
    const byId = Object.fromEntries(strategies.map((s) => [s.id, s.label]));
    return { ...byId, ...byKey };
  }, [strategies]);
  const selectedStrategyLabel = useMemo(() => {
    const composite = strategyId;
    if (strategyLabelMap[composite]) return strategyLabelMap[composite];
    const sepIdx = strategyId ? strategyId.indexOf("::") : -1;
    const bareId = sepIdx >= 0 ? strategyId.slice(0, sepIdx) : strategyId;
    return strategyLabelMap[bareId] || bareId || "Strategy Tuning";
  }, [strategyId, strategyLabelMap]);
  const runDisabled =
    submitting || !strategyId || !startDate.trim() || !endDate.trim() || paramsLoading;
  const periodRunDisabled =
    submitting || !strategyId || !activeWorldviewId || paramsLoading;

  return (
    <div data-testid="strategy-tuning-view" className="strategy-tuning-view">
      <header className="page-head">
        <div className="page-head-l">
          <div className="page-eyebrow">
            <span>Operations · Strategy Tuning</span>
          </div>
          <h1 className="page-title" data-testid="strategy-tuning-title">
            {selectedStrategyLabel}
          </h1>
          <p className="page-sub">
            Sweep parameters across a date range. Each run produces a backtest
            with full PnL, sharpe and turnover.
          </p>
        </div>
        <div className="page-head-r">
          <select
            className="select"
            value={strategyId}
            onChange={(e) => setStrategyId(e.target.value)}
            disabled={submitting || strategies.length === 0}
            data-testid="strategy-tuning-strategy-select"
            style={{ minWidth: 200 }}
            aria-label="Strategy"
          >
            {strategies.length === 0 && (
              <option value="">
                {strategiesLoading ? "(loading strategies...)" : "No strategies available"}
              </option>
            )}
            {strategies.map((s) => (
              <option key={s.key} value={s.key}>
                {s.label}
              </option>
            ))}
          </select>
          <div className="field">
            <div className="field-label">Start</div>
            <input
              className="input mono"
              value={startDate}
              onChange={(e) => setStartDate(e.target.value)}
              placeholder="YYYY-MM-DD"
              disabled={submitting}
              style={{ minWidth: 140 }}
              aria-label="Start date"
            />
          </div>
          <div className="field">
            <div className="field-label">End</div>
            <input
              className="input mono"
              value={endDate}
              onChange={(e) => setEndDate(e.target.value)}
              placeholder="YYYY-MM-DD"
              disabled={submitting}
              style={{ minWidth: 140 }}
              aria-label="End date"
            />
          </div>
          <div className="field">
            <div className="field-label">Memory profile</div>
            <select
              className="select"
              value={memoryProfile}
              onChange={(e) => setMemoryProfile(e.target.value)}
              disabled={submitting}
              data-testid="strategy-tuning-memory-profile-select"
              aria-label="Memory profile"
            >
              <option value="">Use saved profile</option>
              <option value={MEMORY_PROFILE.STANDARD}>Standard (4 GiB)</option>
              <option value={MEMORY_PROFILE.MEDIUM_MEMORY}>Medium memory (8 GiB)</option>
              <option value={MEMORY_PROFILE.HIGH_MEMORY}>High memory (16 GiB)</option>
            </select>
          </div>
        </div>
      </header>

      <div className="page-body">
        {/* ── Parameters card ───────────────────────────────────── */}
        <div className="card">
          <div className="card-head">
            <h4 className="card-title">Parameters</h4>
            <div className="row" style={{ gap: 6 }}>
              <button
                type="button"
                className="btn btn-sm"
                onClick={handleReset}
                disabled={submitting || paramEntries.length === 0}
                data-testid="strategy-tuning-reset-button"
              >
                Reset
              </button>
              <button
                type="button"
                className="btn btn-sm btn-primary"
                onClick={(e) => handleRun(e, null)}
                disabled={runDisabled}
                data-testid="strategy-tuning-run-button"
              >
                ▶ Run sweep
              </button>
              <button
                type="button"
                className="btn btn-sm"
                onClick={(e) => handleRun(e, "is")}
                disabled={periodRunDisabled}
                data-testid="strategy-tuning-run-is-button"
                title="Run over worldview is_period"
              >
                Run IS
              </button>
              <button
                type="button"
                className="btn btn-sm"
                onClick={(e) => handleRun(e, "oos")}
                disabled={periodRunDisabled}
                data-testid="strategy-tuning-run-oos-button"
                title="Run over worldview oos_period"
              >
                Run OOS
              </button>
            </div>
          </div>

          {paramsLoading && (
            <div data-testid="strategy-tuning-params-loading">
              <LoadingState rows={2} cols={3} />
            </div>
          )}
          {!paramsLoading && paramsError && (
            <div data-testid="strategy-tuning-params-error">
              <ErrorState
                error={`Failed to load config: ${paramsError}`}
                onRetry={() => {
                  // Re-trigger the params effect by toggling the strategyId
                  // back through state. We use the simplest approach: set the
                  // selection to the same value to force the effect to rerun.
                  const current = strategyId;
                  setStrategyId("");
                  setTimeout(() => setStrategyId(current), 0);
                }}
              />
            </div>
          )}
          {!paramsLoading && !paramsError && paramEntries.length === 0 && (
            <div data-testid="strategy-tuning-params-empty">
              <EmptyState message="No params in this config. Backtest will run with registry defaults." />
            </div>
          )}
          {!paramsLoading && !paramsError && paramEntries.length > 0 && (
            <div className="opt-grid">
              {paramEntries.map(([name, defaultValue]) => {
                const type = inferParamType(defaultValue);
                const raw = paramEdits[name];
                return (
                  <div
                    key={name}
                    className="field"
                    data-testid="strategy-tuning-param-row"
                  >
                    <div
                      className="field-label"
                      title={`default: ${
                        type === "json"
                          ? JSON.stringify(defaultValue)
                          : String(defaultValue)
                      }`}
                    >
                      {name}
                    </div>
                    {type === "bool" ? (
                      <input
                        type="checkbox"
                        checked={Boolean(raw)}
                        onChange={(e) =>
                          setParamEdits((prev) => ({
                            ...prev,
                            [name]: e.target.checked,
                          }))
                        }
                        disabled={submitting}
                        data-testid={`strategy-tuning-param-${name}`}
                      />
                    ) : type === "number" ? (
                      <input
                        className="input mono"
                        type="number"
                        step="any"
                        value={raw ?? ""}
                        onChange={(e) =>
                          setParamEdits((prev) => ({
                            ...prev,
                            [name]: e.target.value,
                          }))
                        }
                        disabled={submitting}
                        data-testid={`strategy-tuning-param-${name}`}
                      />
                    ) : (
                      <input
                        className="input"
                        type="text"
                        value={raw ?? ""}
                        onChange={(e) =>
                          setParamEdits((prev) => ({
                            ...prev,
                            [name]: e.target.value,
                          }))
                        }
                        disabled={submitting}
                        data-testid={`strategy-tuning-param-${name}`}
                      />
                    )}
                  </div>
                );
              })}
            </div>
          )}

          {error && (
            <div
              role="alert"
              style={{
                marginTop: 12,
                padding: "6px 10px",
                background: "var(--accent-soft)",
                border: "1px solid var(--down)",
                borderRadius: "var(--r-sm)",
                color: "var(--down)",
                fontFamily: "var(--mono)",
                fontSize: 12,
              }}
            >
              {error}
            </div>
          )}
        </div>

        {/* ── Backtest jobs card ────────────────────────────────── */}
        <div className="card">
          <div className="card-head">
            <h4 className="card-title">Backtest jobs</h4>
            <span className="card-sub mono">
              {sortedJobs.length} job{sortedJobs.length === 1 ? "" : "s"}
            </span>
          </div>

          {jobsLoading && (
            <div data-testid="strategy-tuning-jobs-loading">
              <LoadingState rows={3} cols={4} />
            </div>
          )}
          {!jobsLoading && jobsError && (
            <div data-testid="strategy-tuning-jobs-error">
              <ErrorState
                error={`Failed to load jobs: ${jobsError}`}
                onRetry={loadJobs}
              />
            </div>
          )}
          {!jobsLoading && !jobsError && sortedJobs.length === 0 && (
            <div data-testid="strategy-tuning-jobs-empty">
              <EmptyState message="No backtest jobs yet. Edit params above and press Run sweep." />
            </div>
          )}
          {!jobsLoading && !jobsError && sortedJobs.length > 0 && (
            <table className="tbl">
              <thead>
                <tr>
                  <th>Job</th>
                  <th>Started</th>
                  <th>Status</th>
                  <th>Progress</th>
                  <th className="num">Sharpe</th>
                  <th className="num">Return</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {sortedJobs.map((j) => {
                  const open = !!expanded[j.job_id];
                  const logLines = Array.isArray(j.logs) ? j.logs : [];
                  const frac = progressFraction(j);
                  const chipClass = statusChipClass(j.status);
                  const ret = formatReturn(j);
                  const retIsUp = ret.startsWith("+");
                  return (
                    <React.Fragment key={j.job_id}>
                      <tr
                        className="body-row"
                        data-testid="strategy-tuning-job-row"
                        onClick={() => toggleExpanded(j.job_id)}
                      >
                        <td className="mono">{j.job_id}</td>
                        <td className="mono muted">
                          {formatStartedAt(j.started_at)}
                        </td>
                        <td>
                          <span className={`chip ${chipClass}`.trim()}>
                            <span className="chip-dot"></span>
                            {j.status || "unknown"}
                          </span>
                        </td>
                        <td>
                          <div className="tune-progress">
                            <div className="bar">
                              <div
                                className={`bar-fill ${
                                  isTerminal(j.status) && j.status !== "failed" &&
                                  j.status !== "error"
                                    ? "up"
                                    : ""
                                }`}
                                data-testid="strategy-tuning-job-progress"
                                style={{ width: `${frac * 100}%` }}
                              />
                            </div>
                            <span
                              className="mono muted"
                              style={{ fontSize: 11 }}
                            >
                              {Math.round(frac * 100)}%
                            </span>
                          </div>
                        </td>
                        <td className="num mono">{formatSharpe(j)}</td>
                        <td className={`num mono ${retIsUp ? "up" : ""}`}>
                          {ret}
                        </td>
                        <td className="num">
                          <span className="muted">{open ? "▼" : "▶"}</span>
                        </td>
                      </tr>
                      {open && (
                        <tr>
                          <td colSpan={7} style={{ padding: "0 12px 12px" }}>
                            <div
                              className="muted mono"
                              style={{
                                marginBottom: 6,
                                fontSize: 11,
                              }}
                            >
                              {j.strategy_display_name ||
                                strategyLabelMap[`${j.strategy_id}::`] ||
                                strategyLabelMap[j.strategy_id] ||
                                (j.strategy_id
                                  ? decodeStrategyName(j.strategy_id)
                                  : "—")}
                              {" · "}
                              {j.start_date && j.end_date
                                ? `${j.start_date} → ${j.end_date}`
                                : "—"}
                            </div>
                            <LogTerminal lines={logLines} status={j.status} />
                            {(() => {
                              const ps = promoteState[j.job_id];
                              const pending = ps && ps.status === "pending";
                              if (ps && ps.status === "ok") {
                                return (
                                  <div
                                    className="mono"
                                    data-testid="strategy-tuning-promote-success"
                                    style={{
                                      marginTop: 8,
                                      fontSize: 12,
                                      color: "var(--up)",
                                    }}
                                  >
                                    ✓ Promoted to paper — engine{" "}
                                    {ps.engineId}.{" "}
                                    <button
                                      type="button"
                                      className="link-btn"
                                      data-testid="strategy-tuning-promote-live-link"
                                      onClick={() =>
                                        setActiveView && setActiveView("live")
                                      }
                                    >
                                      View in Live →
                                    </button>
                                  </div>
                                );
                              }
                              if (!isPromotableJob(j)) {
                                return j.deployed || j.deployment_id ? (
                                  <div
                                    className="muted mono"
                                    data-testid="strategy-tuning-promote-done"
                                    style={{ marginTop: 8, fontSize: 11 }}
                                  >
                                    Already promoted to paper.
                                  </div>
                                ) : null;
                              }
                              return (
                                <div style={{ marginTop: 8 }}>
                                  <button
                                    type="button"
                                    className="btn primary"
                                    data-testid="strategy-tuning-promote-btn"
                                    disabled={pending}
                                    onClick={() => handlePromote(j.job_id)}
                                  >
                                    {pending
                                      ? "Promoting…"
                                      : "Promote to paper"}
                                  </button>
                                  {ps && ps.status === "error" && (
                                    <span
                                      className="mono"
                                      data-testid="strategy-tuning-promote-error"
                                      style={{
                                        marginLeft: 8,
                                        fontSize: 12,
                                        color: "var(--down)",
                                      }}
                                    >
                                      {ps.error}
                                    </span>
                                  )}
                                </div>
                              );
                            })()}
                          </td>
                        </tr>
                      )}
                    </React.Fragment>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
}
