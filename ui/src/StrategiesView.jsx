import React, { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import {
  archiveStrategy,
  createResearchFromMlModel,
  fetchBacktestsV2,
  fetchDeployTemplates,
  fetchLiveEngineLogs,
  fetchLiveEnginePnl,
  fetchLiveStrategies,
  fetchMLModels,
  fetchResearchConfigs,
  fetchStrategyConfig,
  fetchStrategyVersions,
  fetchWorldviews,
  promoteResearchConfig,
  setStrategyMode,
  startLiveStrategy,
  stopLiveStrategy,
} from "./api";
import {
  EmptyState,
  ErrorState,
  LoadingState,
} from "./components/molecules";
import { Button, Card, Kicker, StatusPill } from "./components/atoms";
import { StrategyRow } from "./components/sections/strategy";
import StrategyList from "./components/StrategyList";
import StrategyControls from "./components/StrategyControls";
import { EquityCurve } from "./components/charts/EquityCurve";
import { BarChart } from "./components/charts/BarChart";
import StrategyTuningView from "./StrategyTuningView";
import WorldviewChip from "./WorldviewChip";
import { fmtNum, fmtPct } from "./utils/formatters";

// Module-level cache so navigating back shows the last data instantly.
const _deployCache = { data: null, ts: 0, worldviewId: "" };
const _CACHE_TTL_MS = 30_000;
const QUERY_PARAM = Object.freeze({
  DEPLOY_ML: "deploy_ml",
  MODEL_VERSION: "model_version",
  WORLDVIEW_ID: "worldview_id",
});
const STRATEGY_MODE = Object.freeze({
  RESEARCH: "research",
  PAPER: "paper",
  LIVE: "live",
});
const STRATEGY_STAGE = Object.freeze({
  BACKTEST: "backtest",
  RUNNING: "running",
  PAPER: "paper",
  LIVE: "live",
  STOPPED: "stopped",
  DRAFT: "draft",
});
const STRATEGY_FILTER = Object.freeze({
  ALL: "all",
  BACKTEST: "backtest",
  PAPER: "paper",
  LIVE: "live",
});
const ACTIVE_JOB_STATUS = Object.freeze({
  QUEUED: "queued",
  RUNNING: "running",
});

// Pretty-print a snake_case strategy id when no display_name is set.
function decodeStrategyName(raw) {
  if (!raw) return "Unknown";
  return raw
    .split("_")
    .map((w) =>
      w.length <= 2 ? w.toUpperCase() : w.charAt(0).toUpperCase() + w.slice(1)
    )
    .join(" ");
}

// Short job-id label (e.g. ``bt-abcde`` for ``bt-abcdef1234567890``) used
// in the Backtesting section rows. Falls back to the raw value when it is
// shorter than the prefix budget.
function shortJobId(jobId) {
  if (!jobId) return "";
  const s = String(jobId);
  return s.length > 8 ? s.slice(0, 8) : s;
}

// Parse a timestamp (ISO-8601 string, epoch-seconds, or epoch-ms) to epoch-seconds.
// Returns NaN when the value is missing or unparseable.
function _toEpochSec(ts) {
  if (ts === null || ts === undefined) return NaN;
  const n = typeof ts === "number" ? ts : Date.parse(ts);
  if (!Number.isFinite(n)) return NaN;
  return n > 1e12 ? n / 1000 : n;
}

// Elapsed-time formatter for a backtest job.
// When finishedAt is valid, returns the run duration (finishedAt - createdAt).
// When only createdAt is valid, returns job age (Date.now() - createdAt) for running jobs.
// Returns "—" when neither timestamp is available or parseable.
function formatElapsed(createdAt, finishedAt) {
  const startSec = _toEpochSec(createdAt);
  const endSec = _toEpochSec(finishedAt);
  const deltaSec = Number.isFinite(endSec) && Number.isFinite(startSec)
    ? Math.max(0, Math.round(endSec - startSec))
    : Number.isFinite(startSec)
      ? Math.max(0, Math.floor(Date.now() / 1000 - startSec))
      : null;
  if (deltaSec === null) return "—";
  if (deltaSec < 60) return `${deltaSec}s`;
  if (deltaSec < 3600) return `${Math.floor(deltaSec / 60)}m`;
  if (deltaSec < 86400) return `${Math.floor(deltaSec / 3600)}h`;
  return `${Math.floor(deltaSec / 86400)}d`;
}

// Map a strategy row to the design's stage vocabulary: backtest | running | paper |
// stopped | draft. Backtest-stage variants land in backtest. Live mode without a
// running engine maps to "stopped" — i.e. a live config whose engine is
// not currently running. (We deliberately do NOT use the word "paused"
// here because that conflicts with the lifecycle "paused" status entered
// via Pause/Resume; bug ea7a22f6 — users read "Paused · 1" in the filter
// chips as "the engine was actively halted by a user", which is wrong.)
function deriveStage(row, runningIds) {
  if (row.stage === STRATEGY_STAGE.BACKTEST) return STRATEGY_STAGE.BACKTEST;
  if (row.mode === STRATEGY_MODE.RESEARCH) return STRATEGY_STAGE.BACKTEST;
  const isRunning = runningIds.has(row.strategy_id);
  if (row.mode === STRATEGY_MODE.LIVE) {
    return isRunning ? STRATEGY_STAGE.RUNNING : STRATEGY_STAGE.STOPPED;
  }
  if (row.mode === STRATEGY_MODE.PAPER) {
    return isRunning ? STRATEGY_STAGE.RUNNING : STRATEGY_STAGE.PAPER;
  }
  return STRATEGY_STAGE.DRAFT;
}

// Strategies list table badge per spec — only PAPER and LIVE are valid;
// rows in any other mode render no badge. Kept separate from
// ``deriveStage`` because filter chips, drawer actions, and other call sites
// still rely on the full vocabulary (backtest/running/paper/paused/draft).
function listBadgeStage(row) {
  if (row.mode === STRATEGY_MODE.LIVE) return STRATEGY_STAGE.LIVE;
  if (row.mode === STRATEGY_MODE.PAPER) return STRATEGY_STAGE.PAPER;
  return null;
}

// Parse a metric value that might already be a number, a numeric string,
// or null/undefined. Returns ``null`` when unparseable.
function parseMetric(v) {
  if (v === null || v === undefined) return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

// Parse a percent metric that may arrive as a string ("+1.2%", "-3%") or
// a JSON number (already decimal-fraction). Returns the value normalised
// to a decimal fraction (1.2% -> 0.012) or ``null`` when unparseable.
function parsePctMetric(v) {
  if (v === null || v === undefined) return null;
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  const s = String(v).trim();
  const hasPct = s.includes("%");
  const stripped = s.replace("%", "").replace("+", "");
  const n = Number(stripped);
  if (!Number.isFinite(n)) return null;
  // If the string has a % sign, always divide by 100.
  // Otherwise fall back to magnitude heuristic for bare numeric values.
  return hasPct ? n / 100 : Math.abs(n) > 1 ? n / 100 : n;
}

export default function StrategiesView({ setActiveView, setSelectedStrategyId }) {
  const navigate = useNavigate();
  const [strategies, setStrategies] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [searchParams, setSearchParams] = useSearchParams();
  const selectedSid = searchParams.get("sid");
  const vtab = searchParams.get("vtab") || "list";

  const [search, setSearch] = useState("");
  const [stageFilter, setStageFilter] = useState(STRATEGY_FILTER.ALL);
  const [reloadKey, setReloadKey] = useState(0);

  // Set of strategy_ids whose engine is currently running.
  const [runningIds, setRunningIds] = useState(new Set());
  const [runningDetails, setRunningDetails] = useState([]);
  const [backtestJobs, setBacktestJobs] = useState([]);

  // Promote-toast surfaced after a successful mode change.
  const [promoteToast, setPromoteToast] = useState(null);
  const [dismissedReadinessIds, setDismissedReadinessIds] = useState(new Set());
  const [mlDeployHint, setMlDeployHint] = useState(null);

  // ML new-strategy wizard state.
  const [newStratOpen, setNewStratOpen] = useState(false);
  const [newStratLoading, setNewStratLoading] = useState(false);
  const [newStratModels, setNewStratModels] = useState([]);
  const [newStratModelsTotal, setNewStratModelsTotal] = useState(null);
  const [newStratWvs, setNewStratWvs] = useState([]);
  const [newStratPickModel, setNewStratPickModel] = useState("");
  const [newStratPickWv, setNewStratPickWv] = useState("");
  const [newStratBusy, setNewStratBusy] = useState(false);
  const [newStratErr, setNewStratErr] = useState(null);
  const activeWorldviewId = searchParams.get(QUERY_PARAM.WORLDVIEW_ID) || "";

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
          setLoading(false);
          return;
        }
        setSearchParams(
          (prev) => {
            if (prev.get(QUERY_PARAM.WORLDVIEW_ID)) return prev;
            const next = new URLSearchParams(prev);
            next.set(QUERY_PARAM.WORLDVIEW_ID, worldviewId);
            return next;
          },
          { replace: true },
        );
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err.message || String(err));
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [activeWorldviewId, setSearchParams]);

  const reload = useCallback(() => {
    _deployCache.ts = 0;
    setError(null);
    setLoading(true);
    setReloadKey((k) => k + 1);
  }, []);

  // Capture the deploy_ml deep link once on mount.
  useEffect(() => {
    if (searchParams.get(QUERY_PARAM.DEPLOY_ML) !== "1") return undefined;
    const mv = searchParams.get(QUERY_PARAM.MODEL_VERSION) || "";
    const wv = searchParams.get(QUERY_PARAM.WORLDVIEW_ID) || "";
    setMlDeployHint({ model_version: mv, worldview_id: wv });
    setSearchParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        p.delete(QUERY_PARAM.DEPLOY_ML);
        p.delete(QUERY_PARAM.MODEL_VERSION);
        p.delete(QUERY_PARAM.WORLDVIEW_ID);
        return p;
      },
      { replace: true },
    );
    return undefined;
  }, [searchParams, setSearchParams]);

  // Pull paper/live strategy templates + Backtest-stage strategy rows in parallel.
  useEffect(() => {
    let cancelled = false;
    if (!activeWorldviewId) {
      return () => {
        cancelled = true;
      };
    }
    if (
      _deployCache.worldviewId === activeWorldviewId &&
      Date.now() - _deployCache.ts < _CACHE_TTL_MS &&
      _deployCache.data !== null
    ) {
      setStrategies(_deployCache.data);
      setLoading(false);
    }
    async function load() {
      const [deployPayload, researchPayload] = await Promise.all([
        fetchDeployTemplates(activeWorldviewId).catch(() => []),
        fetchResearchConfigs(activeWorldviewId).catch(() => []),
      ]);
      const deployList = Array.isArray(deployPayload) ? deployPayload : [];
      const researchList = Array.isArray(researchPayload)
        ? researchPayload
        : [];
      const deployIds = new Set(deployList.map((s) => s.strategy_id));
      const dedupedResearch = researchList.filter(
        (s) => !deployIds.has(s.strategy_id)
      );
      const merged = [...deployList, ...dedupedResearch];
      _deployCache.data = merged;
      _deployCache.ts = Date.now();
      _deployCache.worldviewId = activeWorldviewId;
      if (!cancelled) {
        setStrategies(merged);
        setLoading(false);
        setError(null);
      }
    }
    load();
    const interval = setInterval(load, 15000);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, [reloadKey, activeWorldviewId]);

  // Poll /api/live/strategies every 5s.
  // fetchLiveStrategies() already unwraps the API response and returns the
  // strategies array directly (or [] on failure / non-array shape). Earlier
  // code looked for ``data?.strategies`` on the already-unwrapped array
  // which resolved to ``undefined``, hiding the Running side section even
  // when the engine was running.
  useEffect(() => {
    let alive = true;
    async function pollRunning() {
      try {
        const data = await fetchLiveStrategies();
        if (!alive) return;
        const list = Array.isArray(data)
          ? data
          : Array.isArray(data?.strategies)
            ? data.strategies
            : [];
        // /api/live/strategies now returns ONLY effectively-running engines and
        // emits the same effective status it filtered on, so every returned row
        // is a live engine and both the id set and the detail rows take the
        // whole list. Re-filtering here on `status === "running"` dropped a
        // `queued` engine — a genuinely live engine — from `runningIds`, so the
        // UI offered Start for it and would have launched a SECOND engine
        // alongside it.
        setRunningIds(new Set(list.map((s) => s.strategy_id).filter(Boolean)));
        setRunningDetails(list);
      } catch {
        /* ignore */
      }
    }
    pollRunning();
    const t = setInterval(pollRunning, 5000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, []);

  // Poll /api/backtests every 10s.
  useEffect(() => {
    let alive = true;
    async function pollBacktests() {
      try {
        const data = await fetchBacktestsV2().catch(() => null);
        if (!alive || !data) return;
        const list = Array.isArray(data?.backtests)
          ? data.backtests
          : Array.isArray(data)
            ? data
            : [];
        if (!alive) return;
        setBacktestJobs(list);
      } catch {
        /* ignore */
      }
    }
    pollBacktests();
    const t = setInterval(pollBacktests, 10000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, []);

  // Decorate every strategy row with derived presentation fields.
  const decoratedStrategies = useMemo(
    () =>
      strategies.map((s) => {
        const m = s._backtest_metrics || s.backtest_metrics || {};
        // OOS preferred — that's what gates live promotion.
        const sharpe = m.oos_sharpe ?? m.is_sharpe ?? null;
        const mdd = m.oos_max_dd ?? m.is_max_dd ?? null;
        const ret30 = m.oos_return ?? m.is_return ?? null;
        const trades = m.oos_trades ?? m.is_trades ?? null;
        return {
          ...s,
          id: s.strategy_id,
          name: s.display_name || decodeStrategyName(s.strategy_id),
          backtest_metrics: m,
          worldview: s.worldview || null,
          alpha_ids: Array.isArray(s.alpha_ids)
            ? s.alpha_ids
            : Array.isArray(s.alpha_signals)
              ? s.alpha_signals
              : [],
          // Numeric metric fields normalised to JS numbers (or null).
          sharpe: parseMetric(sharpe),
          mdd: parsePctMetric(mdd),
          ret30: parsePctMetric(ret30),
          trades: parseMetric(trades),
          lev: Number.isFinite(Number(s.leverage)) ? Number(s.leverage) : null,
        };
      }),
    [strategies]
  );

  // Strategy + stage pairing for filter/count calculations.
  const stagedStrategies = useMemo(
    () =>
      decoratedStrategies.map((s) => ({
        ...s,
        stage: deriveStage(s, runningIds),
      })),
    [decoratedStrategies, runningIds]
  );

  // Selected strategy looked up off the URL param. Derived from
  // stagedStrategies (not decoratedStrategies) so it carries the computed
  // `stage` field — the detail drawer's actions and status pill update
  // immediately when mode/runningIds change.
  const selectedStrategy = useMemo(
    () =>
      stagedStrategies.find(
        (s) => (s.strategy_id || s.id) === selectedSid
      ) || null,
    [stagedStrategies, selectedSid]
  );

  const stageCounts = useMemo(() => {
    // Paper and Live chip counts both filter by `mode` so the two chips are
    // symmetric — clicking "Paper" shows every paper-mode strategy (running
    // or not), mirroring how "Live" shows every live-mode strategy. Running
    // is a row/detail status, not a top-level lifecycle filter.
    const counts = {
      [STRATEGY_FILTER.ALL]: 0,
      [STRATEGY_FILTER.BACKTEST]: 0,
      [STRATEGY_FILTER.PAPER]: 0,
      [STRATEGY_FILTER.LIVE]: 0,
    };
    for (const s of stagedStrategies) {
      if (s.archived) continue;
      counts[STRATEGY_FILTER.ALL] += 1;
      if (s.stage === STRATEGY_STAGE.BACKTEST) counts[STRATEGY_FILTER.BACKTEST] += 1;
      if (s.mode === STRATEGY_MODE.PAPER) counts[STRATEGY_FILTER.PAPER] += 1;
      if (s.mode === STRATEGY_MODE.LIVE) counts[STRATEGY_FILTER.LIVE] += 1;
    }
    return counts;
  }, [stagedStrategies]);

  const filteredStrategies = useMemo(() => {
    let list = stagedStrategies.filter((s) => !s.archived);
    if (stageFilter === STRATEGY_FILTER.LIVE) {
      list = list.filter((s) => s.mode === STRATEGY_MODE.LIVE);
    } else if (stageFilter === STRATEGY_FILTER.PAPER) {
      // Mode-based filter (symmetric with "live") — a running paper-mode
      // strategy must still appear here.
      list = list.filter((s) => s.mode === STRATEGY_MODE.PAPER);
    } else if (stageFilter === STRATEGY_FILTER.BACKTEST) {
      list = list.filter((s) => s.stage === STRATEGY_STAGE.BACKTEST);
    }
    const q = search.trim().toLowerCase();
    if (q) {
      list = list.filter(
        (s) =>
          (s.name || "").toLowerCase().includes(q) ||
          (s.id || "").toLowerCase().includes(q) ||
          (s.worldview || "").toLowerCase().includes(q) ||
          (s.strategy_class || "").toLowerCase().includes(q)
      );
    }
    return list;
  }, [stagedStrategies, search, stageFilter]);

  // Verdict banner candidate — first paper-stage strategy. Banner only
  // renders when such a strategy exists. Intentionally uses stage === "paper"
  // (not mode === "paper") so the banner only appears when the engine is idle
  // and the user can act on it — not while it is actively running.
  const verdictCandidate = useMemo(
    () =>
      stagedStrategies.find(
        (s) =>
          s.stage === STRATEGY_STAGE.PAPER &&
          !s.archived &&
          !dismissedReadinessIds.has(s.id)
      ),
    [dismissedReadinessIds, stagedStrategies]
  );

  const activeBacktests = useMemo(
    () =>
      backtestJobs.filter((j) =>
        [ACTIVE_JOB_STATUS.QUEUED, ACTIVE_JOB_STATUS.RUNNING].includes(j.status)
      ),
    [backtestJobs]
  );

  // Strategy id -> display name lookup used by the running/backtesting rows.
  const strategyNameById = useMemo(() => {
    const m = new Map();
    for (const s of decoratedStrategies) {
      m.set(s.strategy_id || s.id, s.name);
    }
    return m;
  }, [decoratedStrategies]);

  function handleSelect(row) {
    const sid = row.strategy_id || row.id;
    // Backtest jobs and running engines are not worldview-scoped the way the
    // registered strategy list is (fetchDeployTemplates/fetchResearchConfigs
    // only return rows for `activeWorldviewId`). A job for a strategy under a
    // different worldview has no matching entry here, so the drawer would
    // silently fail to open — surface that instead of a no-op click.
    const known = stagedStrategies.some((s) => (s.strategy_id || s.id) === sid);
    if (!known) {
      setPromoteToast({
        message: `Strategy "${sid}" is not registered under the current worldview — switch worldview to view it.`,
      });
      return;
    }
    setSearchParams((prev) => {
      const p = new URLSearchParams(prev);
      p.set("sid", sid);
      return p;
    });
  }

  // Row click handler: open the in-place strategy drawer via the
  // ``?sid=<id>`` search param. Per spec (PR #907 revert), the main table
  // row click must NOT navigate to the backtests view — that hijacks the
  // drawer-based detail UX. The trailing → arrow column still navigates
  // to the backtests workspace for the strategy.
  function handleRowClick(row) {
    handleSelect(row);
  }

  function handleCloseDrawer() {
    setSearchParams((prev) => {
      const p = new URLSearchParams(prev);
      p.delete("sid");
      p.delete("dtab");
      return p;
    });
  }

  // Mode handlers — kept intact from the previous implementation.
  const handleModeToggle = useCallback(
    async (strategyId, targetMode) => {
      const row = strategies.find((s) => s.strategy_id === strategyId);
      const currentMode = row?.mode;
      if (currentMode === targetMode) return;

      // Real-money gate: a raw mode flip to live would ask the backend to mint a
      // live variant with no human approval — the exact signal that gates a
      // real-money engine launch. Live promotion must go through the approval
      // flow (promote_strategy → approval code); the PATCH /api/strategies/{id}/
      // mode route rejects mode="live" with 403. Never send that request from
      // here; direct the user to the approval flow instead.
      if (targetMode === STRATEGY_MODE.LIVE) {
        // eslint-disable-next-line no-alert
        alert(
          "Going live requires human approval. Run promote_strategy(strategy_id, " +
            'to="live") and complete the approval-code flow — the UI cannot flip a ' +
            "strategy to live directly."
        );
        return;
      }

      // Only paper/backtest flips reach here (live is gated above). The demote
      // path (live → paper) below stops any running live engine after the flip.
      setStrategies((prev) =>
        prev.map((s) =>
          s.strategy_id === strategyId ? { ...s, mode: targetMode } : s
        )
      );

      try {
        await setStrategyMode(strategyId, targetMode, currentMode);
      } catch (err) {
        // eslint-disable-next-line no-alert
        alert(`Failed to set mode: ${err.message}`);
        reload();
        return;
      }

      if (currentMode === STRATEGY_MODE.LIVE && targetMode === STRATEGY_MODE.PAPER) {
        try {
          await stopLiveStrategy(strategyId, STRATEGY_MODE.LIVE);
        } catch {
          /* ignore */
        }
        setRunningIds((prev) => {
          const s = new Set(prev);
          s.delete(strategyId);
          return s;
        });
        setPromoteToast({ message: `${strategyId} moved to paper` });
      }
      reload();
    },
    [strategies, runningIds, reload]
  );

  const handleRunToggle = useCallback(
    async (strategyId, isCurrentlyRunning) => {
      const row = strategies.find((s) => s.strategy_id === strategyId);
      const mode = row?.mode || STRATEGY_MODE.PAPER;
      try {
        if (isCurrentlyRunning) {
          await stopLiveStrategy(strategyId, mode);
          setRunningIds((prev) => {
            const s = new Set(prev);
            s.delete(strategyId);
            return s;
          });
          setRunningDetails((prev) =>
            prev.filter((engine) => engine.strategy_id !== strategyId)
          );
        } else {
          const started = await startLiveStrategy(strategyId, mode);
          setRunningIds((prev) => new Set([...prev, strategyId]));
          setRunningDetails((prev) => {
            const withoutExisting = prev.filter(
              (engine) => engine.strategy_id !== strategyId
            );
            return [
              ...withoutExisting,
              {
                engine_id: started?.engine_id || strategyId,
                strategy_id: strategyId,
                strategy_name: row?.display_name || row?.name || strategyId,
                status: STRATEGY_STAGE.RUNNING,
                mode,
                config: {},
              },
            ];
          });
        }
      } catch (err) {
        if (!isCurrentlyRunning && err.status === 409) {
          setRunningIds((prev) => new Set([...prev, strategyId]));
        } else {
          // eslint-disable-next-line no-alert
          alert(
            `${isCurrentlyRunning ? "Stop" : "Start"} failed: ${err.message}`
          );
        }
      }
    },
    [strategies]
  );

  // Inline-row stop handler for running strategies. Surfaces a
  // window.confirm with the spec-mandated wording, then delegates to
  // handleRunToggle (which calls stopLiveStrategy + clears runningIds).
  // Kept as a stable useCallback so StrategyList prop identity
  // doesn't change every render.
  const handleStopFromRow = useCallback(
    (row) => {
      // eslint-disable-next-line no-alert
      const ok = window.confirm(
        `Stop ${row.name}? This will terminate the running engine.`
      );
      if (!ok) return;
      handleRunToggle(row.strategy_id, true);
    },
    [handleRunToggle]
  );

  // Auto-dismiss the promote toast after 6s.
  useEffect(() => {
    if (!promoteToast) return undefined;
    const t = setTimeout(() => setPromoteToast(null), 6000);
    return () => clearTimeout(t);
  }, [promoteToast]);

  const handlePromoteResearch = useCallback(
    async (row) => {
      const id = row?.strategy_id || row?.id;
      if (!id) return;
      const ok = window.confirm(`Promote ${id} from research to paper?`);
      if (!ok) return;
      // Optimistic update: flip mode to "paper" immediately so the drawer
      // reflects the new stage without waiting for the async reload.
      setStrategies((prev) =>
        prev.map((s) =>
          (s.strategy_id || s.id) === id ? { ...s, mode: STRATEGY_MODE.PAPER } : s
        )
      );
      try {
        await promoteResearchConfig(id);
        setPromoteToast({ message: `${id} promoted to paper` });
        reload();
      } catch (err) {
        // Roll back the optimistic update on failure.
        setStrategies((prev) =>
          prev.map((s) =>
            (s.strategy_id || s.id) === id ? { ...s, mode: STRATEGY_MODE.RESEARCH } : s
          )
        );
        // eslint-disable-next-line no-alert
        alert(`Promote failed: ${err.message || err}`);
      }
    },
    [reload]
  );

  const handleArchive = useCallback(
    async (row, archive) => {
      const id = row?.strategy_id || row?.id;
      if (!id) return;
      try {
        await archiveStrategy(id, archive, row.mode);
        reload();
      } catch (err) {
        // eslint-disable-next-line no-alert
        alert(
          `${archive ? "Archive" : "Unarchive"} failed: ${err.message || err}`
        );
      }
    },
    [reload]
  );

  const openNewStrategyWizard = useCallback(async () => {
    setNewStratErr(null);
    setNewStratLoading(true);
    setNewStratOpen(true);
    try {
      const [modelsPayload, wvs] = await Promise.all([
        fetchMLModels(),
        fetchWorldviews(),
      ]);
      const models = Array.isArray(modelsPayload?.models)
        ? modelsPayload.models
        : [];
      const wvList = Array.isArray(wvs) ? wvs : [];
      setNewStratModels(models);
      setNewStratModelsTotal(modelsPayload?.total ?? null);
      setNewStratWvs(wvList);
      const active = wvList.find((w) => w.active);
      setNewStratPickModel(models[0]?.model_id || "");
      setNewStratPickWv((active || wvList[0])?.id || "");
    } catch (err) {
      setNewStratErr(err.message || String(err));
    } finally {
      setNewStratLoading(false);
    }
  }, []);

  const submitMlStrategyWizard = useCallback(async () => {
    if (!newStratPickModel) {
      setNewStratErr("Select a trained model.");
      return;
    }
    setNewStratBusy(true);
    setNewStratErr(null);
    try {
      const res = await createResearchFromMlModel({
        model_version: newStratPickModel,
        worldview_id: newStratPickWv || null,
        strategy_registry_key: "ml_score",
        run_backtest: true,
      });
      setNewStratOpen(false);
      setMlDeployHint(null);
      if (res.backtest_error) setNewStratErr(`Backtest not queued: ${res.backtest_error}`);
      reload();
      navigate(`/strategies?sid=${encodeURIComponent(res.strategy_id)}`);
    } catch (err) {
      setNewStratErr(err.message || String(err));
    } finally {
      setNewStratBusy(false);
    }
  }, [navigate, newStratPickModel, newStratPickWv, reload]);

  const createResearchFromMlHint = useCallback(async () => {
    if (!mlDeployHint?.model_version) return;
    setNewStratBusy(true);
    setNewStratErr(null);
    try {
      const res = await createResearchFromMlModel({
        model_version: mlDeployHint.model_version,
        worldview_id: mlDeployHint.worldview_id || null,
        strategy_registry_key: "ml_score",
        run_backtest: true,
      });
      setMlDeployHint(null);
      if (res.backtest_error) setNewStratErr(`Backtest not queued: ${res.backtest_error}`);
      reload();
      navigate(`/strategies?sid=${encodeURIComponent(res.strategy_id)}`);
    } catch (err) {
      setNewStratErr(err.message || String(err));
    } finally {
      setNewStratBusy(false);
    }
  }, [mlDeployHint, navigate, reload]);

  // ─── Render ──────────────────────────────────────────────────

  const tabStrip = (
    <div
      style={{
        display: "flex",
        gap: 6,
        padding: "8px 18px 0",
        borderBottom: "1px solid var(--line)",
      }}
    >
      {[
        { value: "list", label: "List" },
        { value: "tuning", label: "Tuning" },
      ].map((opt) => {
        const active = vtab === opt.value;
        return (
          <button
            key={opt.value}
            type="button"
            onClick={() =>
              setSearchParams((prev) => {
                const p = new URLSearchParams(prev);
                p.set("vtab", opt.value);
                return p;
              })
            }
            style={{
              padding: "6px 14px",
              fontFamily: "var(--mono)",
              fontSize: 11,
              letterSpacing: "0.04em",
              border: "none",
              borderBottom: active
                ? "2px solid var(--accent)"
                : "2px solid transparent",
              background: "transparent",
              color: active ? "var(--accent)" : "var(--ink-3)",
              cursor: "pointer",
              textTransform: "lowercase",
            }}
          >
            {opt.label}
          </button>
        );
      })}
    </div>
  );

  if (vtab === "tuning") {
    return (
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          height: "100%",
          background: "var(--bg)",
        }}
      >
        {tabStrip}
        <div style={{ flex: 1, minHeight: 0, overflow: "auto" }}>
          <StrategyTuningView />
        </div>
      </div>
    );
  }

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        height: "100%",
        background: "var(--bg)",
      }}
    >
      <div className="view view-narrow" data-screen-label="Strategies">
        {/* Header — design's .page-head with .page-eyebrow / .page-title / .page-sub */}
        <header className="page-head">
          <div className="page-head-l">
            <h1 className="page-title">Strategies</h1>
            <p className="page-sub">
              Strategies move through backtest and parameter search, then
              paper trading on a fixed config, then live trading.
            </p>
          </div>
          <div className="page-head-r">
            <WorldviewChip worldview_id={activeWorldviewId || undefined} />
            <Button
              size="sm"
              variant="ghost"
              onClick={() =>
                setSearchParams((prev) => {
                  const p = new URLSearchParams(prev);
                  p.set("vtab", "tuning");
                  p.delete("sid");
                  p.delete("dtab");
                  return p;
                })
              }
            >
              From template
            </Button>
            <Button
              size="sm"
              variant="primary"
              onClick={() => openNewStrategyWizard()}
            >
              + New strategy
            </Button>
          </div>
        </header>

        {/* Promote toast */}
        {promoteToast && (
          <div
            data-testid="promote-toast"
            style={{
              display: "flex",
              alignItems: "center",
              gap: 12,
              padding: "10px 14px",
              background: "var(--accent)",
              color: "var(--on-accent)",
              borderRadius: "var(--r-sm)",
              fontFamily: "var(--mono)",
              fontSize: 12,
              fontWeight: 700,
              marginBottom: 14,
            }}
          >
            <span style={{ flex: 1 }}>{promoteToast.message}</span>
            {typeof setActiveView === "function" &&
              promoteToast.showRunButton && (
                <button
                  type="button"
                  onClick={() => setPromoteToast(null)}
                  style={{
                    background: "transparent",
                    border: "1px solid var(--on-accent)",
                    color: "var(--on-accent)",
                    borderRadius: 4,
                    padding: "4px 10px",
                    fontFamily: "var(--mono)",
                    fontSize: 10,
                    fontWeight: 700,
                    textTransform: "uppercase",
                    letterSpacing: 0.5,
                    cursor: "pointer",
                  }}
                >
                  Dismiss
                </button>
              )}
            <button
              type="button"
              aria-label="Dismiss"
              onClick={() => setPromoteToast(null)}
              style={{
                background: "transparent",
                border: "none",
                color: "var(--on-accent)",
                cursor: "pointer",
                fontFamily: "var(--mono)",
                fontSize: 12,
                padding: "0 4px",
              }}
            >
              ×
            </button>
          </div>
        )}

        {/* ML deploy hint */}
        {mlDeployHint && mlDeployHint.model_version ? (
          <div
            data-testid="ml-deploy-hint"
            className="mb-16"
            style={{
              display: "flex",
              flexDirection: "column",
              gap: 10,
              padding: "12px 14px",
              border: "1px solid var(--accent)",
              borderRadius: "var(--r-sm)",
              background: "var(--accent-soft)",
            }}
          >
            <div
              style={{
                fontFamily: "var(--mono)",
                fontSize: 12,
                color: "var(--ink)",
              }}
            >
              Trained model <strong>{mlDeployHint.model_version}</strong>
              {mlDeployHint.worldview_id ? (
                <>
                  {" "}
                  · worldview <strong>{mlDeployHint.worldview_id}</strong>
                </>
              ) : null}
            </div>
            <div
              style={{
                fontFamily: "var(--sans)",
                fontSize: 12,
                color: "var(--ink-3)",
              }}
            >
              Create an ML strategy row and queue its first backtest using the
              score-proportional{" "}
              <code style={{ fontFamily: "var(--mono)" }}>ml_score</code>{" "}
              template and the worldview universe.
            </div>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <Button
                variant="primary"
                size="sm"
                disabled={newStratBusy}
                onClick={() => createResearchFromMlHint()}
              >
                Create strategy + backtest
              </Button>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => setMlDeployHint(null)}
              >
                Dismiss
              </Button>
            </div>
          </div>
        ) : null}

        {newStratErr ? (
          <div
            className="mb-16"
            style={{
              fontFamily: "var(--mono)",
              fontSize: 12,
              color: "var(--down)",
              padding: "8px 10px",
              border: "1px solid color-mix(in srgb, var(--down) 35%, transparent)",
              borderRadius: "var(--r-sm)",
            }}
          >
            {newStratErr}
          </div>
        ) : null}

        <div
          data-testid="strategy-funnel"
          className="mb-16"
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))",
            gap: 8,
          }}
        >
          {[
            {
              step: "1",
              title: "Backtest + param search",
              copy: "Find a simple config and keep the result evidence.",
            },
            {
              step: "2",
              title: "Paper trading",
              copy: "Run the chosen fixed config without tuning drift.",
            },
            {
              step: "3",
              title: "Live trading",
              copy: "Promote only after rollout gates and approval.",
            },
          ].map((item) => (
            <div
              key={item.step}
              style={{
                minWidth: 0,
                padding: "10px 12px",
                border: "1px solid var(--line)",
                borderRadius: "var(--r-sm)",
                background: "var(--bg-2)",
              }}
            >
              <div
                className="mono"
                style={{
                  fontSize: 10,
                  color: "var(--accent)",
                  marginBottom: 4,
                  textTransform: "uppercase",
                }}
              >
                Step {item.step}
              </div>
              <div style={{ fontSize: 13, fontWeight: 700 }}>
                {item.title}
              </div>
              <div
                className="muted"
                style={{ fontSize: 11, marginTop: 3, lineHeight: 1.35 }}
              >
                {item.copy}
              </div>
            </div>
          ))}
        </div>

        {/* Verdict / readiness banner — visible when a paper strategy exists.
            Uses the design's .banner / .banner-mark / .banner-head / .banner-sub
            / .banner-actions structure (views-2.jsx StrategiesView reference). */}
        {verdictCandidate && (
          <div className="banner tone-up">
            <div className="banner-mark">↻</div>
            <div className="grow">
              <div className="banner-head">
                {verdictCandidate.id} has been running cleanly in paper
              </div>
              <div className="banner-sub">
                Tracking IS metrics ·
                {Number.isFinite(verdictCandidate.sharpe)
                  ? ` Sharpe ${fmtNum(verdictCandidate.sharpe)}`
                  : " no live metrics yet"}
                {" · "}
                Complete paper trading and human approval (promote to live) before going live
              </div>
            </div>
            <div className="banner-actions">
              <Button
                variant="primary"
                size="sm"
                onClick={() => handleModeToggle(verdictCandidate.id, STRATEGY_MODE.LIVE)}
              >
                Promote to live
              </Button>
              <Button
                size="sm"
                variant="ghost"
                onClick={() =>
                  setDismissedReadinessIds((prev) => {
                    const next = new Set(prev);
                    next.add(verdictCandidate.id);
                    return next;
                  })
                }
              >
                Keep in paper
              </Button>
            </div>
          </div>
        )}

        {/* Filter bar — extracted to ./components/StrategyControls.jsx */}
        <StrategyControls
          stageFilter={stageFilter}
          onStageFilterChange={setStageFilter}
          search={search}
          onSearchChange={setSearch}
          stageCounts={stageCounts}
        />

        {/* Backtesting + running side sections (preserved for tests). */}
        {!loading && !error && activeBacktests.length > 0 && (
          <BacktestingSection
            jobs={activeBacktests}
            nameById={strategyNameById}
            onSelect={handleSelect}
          />
        )}
        {!loading && !error && runningDetails.length > 0 && (
          <RunningSection
            engines={runningDetails}
            nameById={strategyNameById}
            onSelect={(engine) =>
              handleSelect({ strategy_id: engine.strategy_id })
            }
            onStop={(engine) =>
              handleStopFromRow({
                strategy_id: engine.strategy_id,
                name:
                  strategyNameById.get(engine.strategy_id) ||
                  engine.strategy_name ||
                  engine.strategy_id,
              })
            }
          />
        )}

        {loading && <LoadingState rows={6} cols={6} />}
        {!loading && error && <ErrorState error={error} onRetry={reload} />}

        {!loading && !error && filteredStrategies.length === 0 && (
          <EmptyState
            message={
              decoratedStrategies.length === 0
                ? "No strategies registered yet."
                : "No strategies match the current filters."
            }
            action={
              decoratedStrategies.length === 0
                ? {
                    label: "+ New strategy",
                    onClick: () => openNewStrategyWizard(),
                  }
                : undefined
            }
          />
        )}

        {!loading && !error && filteredStrategies.length > 0 && (
          <div data-testid="all-strategies-section">
            <Kicker style={{ marginBottom: 6 }}>
              All Strategies · {filteredStrategies.length}
            </Kicker>
            {/* Extracted to ./components/StrategyList.jsx — wrapper keeps
                data-testid="strategies-table" so existing tests can still
                find rows. */}
            <StrategyList
              strategies={filteredStrategies}
              onSelect={handleRowClick}
              onArrow={(s, e) => {
                e.stopPropagation();
                const sid = s.strategy_id || s.id;
                if (
                  typeof setSelectedStrategyId === "function" &&
                  typeof setActiveView === "function"
                ) {
                  setSelectedStrategyId(sid);
                  setActiveView("backtests");
                  return;
                }
                handleSelect(s);
              }}
              onStop={handleStopFromRow}
            />
          </div>
        )}
      </div>

      {/* Slide-in drawer */}
      {selectedStrategy && (
        <StrategyDetailDrawer
          strategy={selectedStrategy}
          onClose={handleCloseDrawer}
          onModeToggle={(targetMode) =>
            handleModeToggle(selectedStrategy.id, targetMode)
          }
          onPromoteResearch={() => handlePromoteResearch(selectedStrategy)}
          onArchive={() => handleArchive(selectedStrategy, true)}
          onRunToggle={(running) =>
            handleRunToggle(selectedStrategy.id, running)
          }
          isRunning={runningIds.has(selectedStrategy.id)}
          engineId={
            runningDetails.find(
              (e) => e.strategy_id === selectedStrategy.id
            )?.engine_id ?? null
          }
        />
      )}

      {/* ML new-strategy wizard modal */}
      {newStratOpen ? (
        <div
          data-testid="new-strategy-ml-modal"
          style={{
            position: "fixed",
            inset: 0,
            background: "rgba(0,0,0,0.45)",
            zIndex: 80,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            padding: 16,
          }}
        >
          <div
            role="dialog"
            aria-modal="true"
            style={{
              background: "var(--bg)",
              border: "1px solid var(--line)",
              borderRadius: 8,
              maxWidth: 520,
              width: "100%",
              padding: 20,
              display: "flex",
              flexDirection: "column",
              gap: 12,
            }}
          >
            <div
              style={{ fontSize: 18, fontWeight: 600, color: "var(--ink)" }}
            >
              New strategy from ML model
            </div>
            <p
              style={{
                margin: 0,
                fontSize: 13,
                color: "var(--ink-3)",
                lineHeight: 1.45,
              }}
            >
              Creates an ML strategy config and queues a backtest using the score-proportional{" "}
              <code style={{ fontFamily: "var(--mono)" }}>ml_score</code>{" "}
              template (prediction magnitude drives sizing). Universe and fees
              come from the worldview — align it with ML training.
            </p>
            <label
              style={{
                fontFamily: "var(--mono)",
                fontSize: 11,
                color: "var(--ink-3)",
              }}
            >
              Trained model (model_version)
              {newStratModelsTotal != null && newStratModelsTotal > newStratModels.length
                ? ` · showing ${newStratModels.length} of ${newStratModelsTotal.toLocaleString()} most recent`
                : ""}
            </label>
            <select
              value={newStratPickModel}
              onChange={(e) => setNewStratPickModel(e.target.value)}
              disabled={newStratLoading}
              style={{
                width: "100%",
                fontFamily: "var(--mono)",
                fontSize: 12,
                padding: "8px 10px",
                borderRadius: 4,
                border: "1px solid var(--line)",
                background: "var(--bg-2)",
                color: "var(--ink)",
              }}
            >
              {newStratLoading ? (
                <option value="">Loading…</option>
              ) : newStratModels.length === 0 ? (
                <option value="">No trained models — train first</option>
              ) : (
                newStratModels.map((m) => (
                  <option key={m.model_id} value={m.model_id}>
                    {m.model_id}
                    {m.trained_at ? ` · ${m.trained_at.slice(0, 10)}` : ""}
                    {m.is_active ? " · active" : ""}
                  </option>
                ))
              )}
            </select>
            <label
              style={{
                fontFamily: "var(--mono)",
                fontSize: 11,
                color: "var(--ink-3)",
              }}
            >
              Worldview
            </label>
            <select
              value={newStratPickWv}
              onChange={(e) => setNewStratPickWv(e.target.value)}
              disabled={newStratLoading}
              style={{
                width: "100%",
                fontFamily: "var(--mono)",
                fontSize: 12,
                padding: "8px 10px",
                borderRadius: 4,
                border: "1px solid var(--line)",
                background: "var(--bg-2)",
                color: "var(--ink)",
              }}
            >
              {newStratLoading ? (
                <option value="">Loading…</option>
              ) : newStratWvs.length === 0 ? (
                <option value="">No worldviews — create one first</option>
              ) : (
                newStratWvs.map((w) => (
                  <option key={w.id} value={w.id}>
                    {w.name || w.id}
                  </option>
                ))
              )}
            </select>
            {newStratErr ? (
              <div
                style={{
                  fontFamily: "var(--mono)",
                  fontSize: 11,
                  color: "var(--down)",
                }}
              >
                {newStratErr}
              </div>
            ) : null}
            <div
              style={{
                display: "flex",
                gap: 8,
                justifyContent: "flex-end",
                marginTop: 8,
              }}
            >
              <Button
                variant="ghost"
                size="sm"
                onClick={() => {
                  setNewStratOpen(false);
                  setNewStratErr(null);
                }}
              >
                Cancel
              </Button>
              <Button
                variant="primary"
                size="sm"
                disabled={
                  newStratLoading || newStratBusy || !newStratPickModel || !newStratPickWv
                }
                onClick={() => submitMlStrategyWizard()}
              >
                {newStratBusy ? "Creating…" : "Create"}
              </Button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}

// ── Strategy detail drawer ─────────────────────────────────────

function StrategyDetailDrawer({
  strategy,
  onClose,
  onModeToggle,
  onPromoteResearch,
  onArchive,
  onRunToggle,
  isRunning,
  engineId,
}) {
  const [tab, setTab] = useState("perf");
  const [config, setConfig] = useState(null);
  const [versions, setVersions] = useState([]);
  const [pnlData, setPnlData] = useState(null);
  const [pnlLoading, setPnlLoading] = useState(false);
  const [logs, setLogs] = useState([]);
  const [logsLoading, setLogsLoading] = useState(false);

  // Close on Escape.
  useEffect(() => {
    function onKey(e) {
      if (e.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  // Lazy-fetch strategy config + versions when the drawer mounts. Mode
  // matters because paper/<id> and live/<id> may both exist on disk.
  useEffect(() => {
    let alive = true;
    if (!strategy?.id) return undefined;
    const deployMode = strategy.mode;
    fetchStrategyConfig(strategy.id, deployMode)
      .then((c) => alive && setConfig(c))
      .catch(() => {});
    // research strategies have no deploy template, so no version history exists
    if (strategy.mode !== STRATEGY_MODE.RESEARCH) {
      fetchStrategyVersions(strategy.id)
        .then((v) => alive && setVersions(Array.isArray(v) ? v : []))
        .catch(() => {});
    }
    return () => {
      alive = false;
    };
  }, [strategy?.id, strategy?.mode]);

  // Fetch live PnL from the running engine. Resets when engine changes.
  useEffect(() => {
    let alive = true;
    if (!isRunning || !engineId) {
      setPnlData(null);
      setPnlLoading(false);
      return undefined;
    }
    setPnlLoading(true);
    fetchLiveEnginePnl(engineId)
      .then((d) => {
        if (!alive) return;
        setPnlData(d);
        setPnlLoading(false);
      })
      .catch(() => {
        if (alive) setPnlLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [isRunning, engineId]);

  // Poll live engine logs from the same running engine id used for PnL.
  useEffect(() => {
    let alive = true;
    let timer;
    if (tab !== "logs" || !isRunning || !engineId) {
      setLogs([]);
      setLogsLoading(false);
      return undefined;
    }

    async function loadLogs() {
      setLogsLoading(true);
      try {
        const data = await fetchLiveEngineLogs(engineId, 100);
        if (!alive) return;
        setLogs(Array.isArray(data?.logs) ? data.logs : []);
      } catch {
        if (alive) setLogs([]);
      } finally {
        if (alive) setLogsLoading(false);
      }
    }

    loadLogs();
    timer = setInterval(loadLogs, 5000);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [isRunning, engineId, tab]);

  const stage = strategy.stage;
  // Drawer actions reflect the strategy's current stage. Paper/live
  // strategies expose explicit "Promote to live" / "Demote to paper"
  // buttons that drive the same `onModeToggle` mode flip as the segmented
  // toggle — required by the StrategiesView tests (`running stage updates
  // immediately after promote to live`, `clears running status immediately
  // when demoting live strategy to paper`, etc.).
  const actions = useMemo(() => {
    if (strategy.mode === STRATEGY_MODE.RESEARCH) {
      return [
        { label: "Promote to paper", variant: "primary", onClick: onPromoteResearch },
        { label: "Archive", variant: "ghost", onClick: onArchive },
      ];
    }
    if (strategy.mode === STRATEGY_MODE.PAPER) {
      const runAction = stage === STRATEGY_STAGE.RUNNING
        ? { label: "Halt", variant: "ghost", onClick: () => onRunToggle(true) }
        : { label: "Run", variant: "ghost", onClick: () => onRunToggle(false) };
      return [
        runAction,
        {
          label: "Promote to live",
          variant: "primary",
          onClick: () => onModeToggle(STRATEGY_MODE.LIVE),
        },
      ];
    }
    if (strategy.mode === STRATEGY_MODE.LIVE) {
      const runAction = stage === STRATEGY_STAGE.RUNNING
        ? { label: "Halt", variant: "ghost", onClick: () => onRunToggle(true) }
        : { label: "Resume", variant: "primary", onClick: () => onRunToggle(false) };
      return [
        runAction,
        {
          label: "Demote to paper",
          variant: "ghost",
          onClick: () => onModeToggle(STRATEGY_MODE.PAPER),
        },
      ];
    }
    return [
      { label: "Promote to paper", variant: "primary", onClick: onPromoteResearch },
      { label: "Archive", variant: "ghost", onClick: onArchive },
    ];
  }, [stage, strategy.mode, onPromoteResearch, onArchive, onRunToggle, onModeToggle]);

  const alphaIds = Array.isArray(strategy.alpha_ids) ? strategy.alpha_ids : [];

  return (
    <>
      <div className="drawer-backdrop" onClick={onClose} />
      <aside className="drawer" role="dialog" aria-label={strategy.id}>
        <header className="drawer-header">
          <div className="grow">
            <div className="row gap-8" style={{ marginBottom: 6 }}>
              <span className="kicker">
                Strategy · {strategy.worldview || strategy.mode}
              </span>
              <span className="muted mono" style={{ fontSize: 11 }}>
                {strategy.mode || STRATEGY_MODE.PAPER} mode
              </span>
            </div>
            <div
              className="row gap-12"
              style={{ alignItems: "center", marginBottom: 8 }}
            >
              <h2 className="mono" style={{ fontSize: 20, fontWeight: 600 }}>
                {strategy.id}
              </h2>
              <StatusPill status={stage} size="lg" />
            </div>
            <div className="muted" style={{ fontSize: 13 }}>
              {strategy.description ||
                `${strategy.name} on the ${
                  strategy.worldview || "default"
                } universe.`}
            </div>
          </div>
          <div className="col gap-8" style={{ alignItems: "flex-end" }}>
            <button className="drawer-close" onClick={onClose}>
              ✕
            </button>
            <div className="row gap-6" style={{ alignItems: "center" }}>
              {actions.map((a) => (
                <Button
                  key={a.label}
                  size="sm"
                  variant={a.variant}
                  onClick={a.onClick}
                >
                  {a.label}
                </Button>
              ))}
            </div>
          </div>
        </header>

        <div className="drawer-body">
          {/* KPI strip */}
          <div
            className="kpi-strip-sm mb-12"
            style={{ gridTemplateColumns: "repeat(6, 1fr)" }}
          >
            <div className="kpi-cell">
              <Kicker>Live Sharpe</Kicker>
              <div className="kpi-value">{fmtNum(strategy.sharpe)}</div>
              <div className="kpi-delta muted">30d</div>
            </div>
            <div className="kpi-cell">
              <Kicker>OOS Return</Kicker>
              <div
                className={`kpi-value ${
                  strategy.ret30 > 0 ? "up" : strategy.ret30 < 0 ? "down" : ""
                }`}
              >
                {Number.isFinite(strategy.ret30) ? fmtPct(strategy.ret30) : "—"}
              </div>
              <div className="kpi-delta muted">OOS period</div>
            </div>
            <div className="kpi-cell">
              <Kicker>Max DD</Kicker>
              <div className="kpi-value down">
                {Number.isFinite(strategy.mdd)
                  ? `${(Math.abs(strategy.mdd) * 100).toFixed(1)}%`
                  : "—"}
              </div>
              <div className="kpi-delta muted">peak-to-trough</div>
            </div>
            <div className="kpi-cell">
              <Kicker>Trades</Kicker>
              <div className="kpi-value">
                {Number.isFinite(strategy.trades) ? strategy.trades : "—"}
              </div>
              <div className="kpi-delta muted">30d</div>
            </div>
            <div className="kpi-cell">
              <Kicker>Leverage</Kicker>
              <div className="kpi-value">
                {Number.isFinite(strategy.lev)
                  ? `${strategy.lev.toFixed(2)}x`
                  : "—"}
              </div>
              <div className="kpi-delta muted">current</div>
            </div>
            <div className="kpi-cell">
              <Kicker>Vs IS</Kicker>
              <div className="kpi-value">
                {Number.isFinite(strategy.sharpe)
                  ? `${Math.round((strategy.sharpe / 1.8) * 100)}%`
                  : "—"}
              </div>
              <div className="kpi-delta muted">live/IS sharpe</div>
            </div>
          </div>

          <Tabs
            active={tab}
            onChange={setTab}
            tabs={[
              { id: "perf", label: "Performance" },
              { id: "config", label: "Config" },
              {
                id: "alphas",
                label: "Alphas used",
                count: alphaIds.length || undefined,
              },
              { id: "logs", label: "Logs" },
              { id: "versions", label: "Versions" },
            ]}
          />

          {tab === "perf" && (
            <>
              {!isRunning && (
                <EmptyState
                  message="Start the engine to see real-time metrics."
                />
              )}
              {isRunning && pnlLoading && (
                <EmptyState message="Loading live data…" />
              )}
              {isRunning && !pnlLoading && pnlData && (
                <>
                  {(pnlData.equity_curve || []).length > 0 && (
                    <Card>
                      <div className="row" style={{ justifyContent: "space-between" }}>
                        <Kicker>Live equity</Kicker>
                        <span className="mono muted" style={{ fontSize: 11 }}>
                          {pnlData.equity != null
                            ? `$${Number(pnlData.equity).toLocaleString(undefined, { maximumFractionDigits: 2 })}`
                            : ""}
                        </span>
                      </div>
                      <div className="mt-12">
                        <EquityCurve
                          portfolioData={pnlData.equity_curve.map((pt, i) => ({
                            t: String(i),
                            v: pt.equity,
                          }))}
                          height={200}
                          xLabels={[]}
                          timeframes={[]}
                        />
                      </div>
                    </Card>
                  )}
                  {(pnlData.daily_pnl || []).length > 0 && (
                    <div className="mt-12">
                      <div className="metric-panel">
                        <div className="head">
                          <Kicker>Daily PnL</Kicker>
                          <span className="last">
                            {pnlData.pnl_total != null
                              ? `${pnlData.pnl_total >= 0 ? "+" : ""}$${Math.abs(pnlData.pnl_total).toFixed(2)}`
                              : "—"}
                          </span>
                        </div>
                        <BarChart
                          data={pnlData.daily_pnl.map((pt, i) => ({
                            label: String(i),
                            value: pt.pnl,
                          }))}
                          height={96}
                          showLabels={false}
                          showValues={false}
                          diverging
                        />
                      </div>
                    </div>
                  )}
                  {(pnlData.equity_curve || []).length === 0 &&
                    (pnlData.daily_pnl || []).length === 0 && (
                      <EmptyState message="Engine is running — waiting for first bar." />
                    )}
                </>
              )}
              {isRunning && !pnlLoading && !pnlData && (
                <EmptyState message="Could not load live data." />
              )}
            </>
          )}

          {tab === "config" && (
            <Card>
              <div className="form-grid">
                <div className="form-label">Worldview</div>
                <div className="mono">{strategy.worldview || "—"}</div>
                <div className="form-label">Strategy class</div>
                <div className="mono">{strategy.strategy_class || "—"}</div>
                <div className="form-label">Mode</div>
                <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <span className="mono">{strategy.mode || STRATEGY_MODE.PAPER}</span>
                  {strategy.mode === STRATEGY_MODE.LIVE && (
                    <span
                      style={{
                        display: "inline-flex",
                        alignItems: "center",
                        gap: 4,
                        fontFamily: "var(--mono)",
                        fontSize: 10,
                        color: isRunning ? "var(--accent)" : "var(--ink-fade)",
                      }}
                    >
                      <span
                        style={{
                          width: 6,
                          height: 6,
                          borderRadius: "50%",
                          background: isRunning ? "var(--accent)" : "var(--ink-fade)",
                          boxShadow: isRunning
                            ? "0 0 4px color-mix(in srgb, var(--accent) 55%, transparent)"
                            : "none",
                        }}
                      />
                      {isRunning ? "engine running" : "engine stopped"}
                    </span>
                  )}
                </div>
                <div className="form-label">Display name</div>
                <div className="mono">{strategy.name}</div>
                {config?.strategy_params ? (
                  <>
                    <div className="form-label">Strategy params</div>
                    <pre
                      className="mono"
                      style={{
                        margin: 0,
                        fontSize: 11,
                        background: "var(--bg-2)",
                        padding: "8px 10px",
                        borderRadius: "var(--r-sm)",
                        overflow: "auto",
                        maxHeight: 220,
                      }}
                    >
                      {JSON.stringify(config.strategy_params, null, 2)}
                    </pre>
                  </>
                ) : null}
                {config?.fees ? (
                  <>
                    <div className="form-label">Fees</div>
                    <div className="mono">
                      {JSON.stringify(config.fees)}
                    </div>
                  </>
                ) : null}
                {config?.initial_capital ? (
                  <>
                    <div className="form-label">Initial capital</div>
                    <div className="mono">{config.initial_capital}</div>
                  </>
                ) : null}
              </div>
            </Card>
          )}

          {tab === "alphas" && (
            <Card padding="none">
              <table className="tbl">
                <thead>
                  <tr>
                    <th>ALPHA</th>
                    <th>STAGE</th>
                    <th className="num">WEIGHT</th>
                    <th className="num">CONTRIB · 30D</th>
                  </tr>
                </thead>
                <tbody>
                  {alphaIds.length === 0 ? (
                    <tr>
                      <td
                        colSpan={4}
                        className="muted mono"
                        style={{
                          padding: "16px 14px",
                          fontSize: 12,
                          textAlign: "center",
                        }}
                      >
                        no alphas declared for this strategy
                      </td>
                    </tr>
                  ) : (
                    alphaIds.map((id) => {
                      const weight = alphaIds.length
                        ? 1 / alphaIds.length
                        : 0;
                      return (
                        <tr key={id} className="body-row">
                          <td className="mono" style={{ fontSize: 12 }}>
                            {id}
                          </td>
                          <td>
                            <StatusPill status="active" />
                          </td>
                          <td className="num">{weight.toFixed(2)}</td>
                          <td className="num muted">—</td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </Card>
          )}

          {tab === "logs" && (
            <Card>
              {!isRunning || !engineId ? (
                <EmptyState message="Start the engine to see live logs." />
              ) : (
                <div className="col gap-8">
                  <div className="row" style={{ justifyContent: "space-between" }}>
                    <Kicker>Engine logs</Kicker>
                    <span className="mono muted" style={{ fontSize: 11 }}>
                      {engineId}
                    </span>
                  </div>
                  <pre
                    data-testid="strategy-live-logs"
                    className="mono"
                    style={{
                      margin: 0,
                      minHeight: 180,
                      maxHeight: 280,
                      overflow: "auto",
                      whiteSpace: "pre-wrap",
                      background: "var(--bg-2)",
                      border: "1px solid var(--line)",
                      borderRadius: "var(--r-sm)",
                      padding: "10px 12px",
                      fontSize: 11,
                      lineHeight: 1.5,
                    }}
                  >
                    {logs.length > 0
                      ? logs.join("\n")
                      : logsLoading
                        ? "Loading logs..."
                        : "Waiting for output..."}
                  </pre>
                </div>
              )}
            </Card>
          )}

          {tab === "versions" && (
            <div className="col gap-8">
              {versions.length === 0 ? (
                <div className="muted mono" style={{ fontSize: 12 }}>
                  no version history available
                </div>
              ) : (
                versions.map((v, i) => {
                  const isCurrent = i === 0;
                  const label = v.version || v.id || `v${versions.length - i}`;
                  const date = v.created_at
                    ? new Date(v.created_at).toLocaleDateString(undefined, {
                        month: "short",
                        day: "numeric",
                      })
                    : "—";
                  return (
                    <div
                      key={label}
                      className="row gap-12"
                      style={{
                        padding: "10px 14px",
                        border: "1px solid var(--line)",
                        borderRadius: "var(--r-sm)",
                        background: isCurrent
                          ? "var(--accent-soft)"
                          : "var(--bg-1)",
                      }}
                    >
                      <span
                        className="mono"
                        style={{ fontSize: 13, fontWeight: 600, width: 60 }}
                      >
                        {label}
                      </span>
                      <span
                        className="muted mono"
                        style={{ fontSize: 11, width: 60 }}
                      >
                        {date}
                      </span>
                      <span className="grow" style={{ fontSize: 13 }}>
                        {v.note || v.message || "—"}
                      </span>
                      {isCurrent && <StatusPill status="active" />}
                      <Button size="sm" variant="ghost">
                        Diff
                      </Button>
                      {!isCurrent && (
                        <Button size="sm" variant="ghost">
                          Restore
                        </Button>
                      )}
                    </div>
                  );
                })
              )}
            </div>
          )}
        </div>
      </aside>
    </>
  );
}

// ── Tabs (matches design Tabs component, .tabs CSS class) ───────

function Tabs({ tabs, active, onChange }) {
  return (
    <div className="tabs">
      {tabs.map((t) => {
        const cls = `tab ${active === t.id ? "active" : ""}`.trim();
        return (
          <div key={t.id} className={cls} onClick={() => onChange(t.id)}>
            {t.label}
            {t.count != null && <span className="tab-count">{t.count}</span>}
          </div>
        );
      })}
    </div>
  );
}

// ── Backtesting section ───────────────────────────────────────

function BacktestingSection({ jobs, nameById, onSelect }) {
  const [selectedJobId, setSelectedJobId] = React.useState(null);
  // Clear expanded state when the selected job is no longer in the active list
  // (e.g. job completes and is filtered out of the queued/running view).
  React.useEffect(() => {
    if (selectedJobId && !jobs.some((j) => j.job_id === selectedJobId)) {
      setSelectedJobId(null);
    }
  }, [jobs, selectedJobId]);
  return (
    <div
      data-testid="backtesting-section"
      className="mb-12"
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 6,
        border: "1px solid var(--line)",
        borderRadius: "var(--r-sm)",
        padding: 10,
        background: "var(--bg-1)",
      }}
    >
      <div style={{ display: "flex", alignItems: "baseline", gap: 8 }}>
        <Kicker>Backtesting</Kicker>
        <span
          style={{
            fontFamily: "var(--mono)",
            fontSize: 10,
            color: "var(--ink-3)",
          }}
        >
          {jobs.length}
        </span>
      </div>
      <div style={{ display: "flex", flexDirection: "column" }}>
        {jobs.map((j) => {
          const name = nameById.get(j.strategy_id) || j.strategy_id;
          const isExpanded = selectedJobId === j.job_id;
          return (
            <div key={j.job_id}>
              <div
                data-testid="backtesting-row"
                onClick={() =>
                  setSelectedJobId((cur) =>
                    cur === j.job_id ? null : j.job_id,
                  )
                }
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 12,
                  padding: "6px 4px",
                  borderBottom: "1px solid var(--line)",
                  cursor: "pointer",
                  fontSize: 12,
                  background: isExpanded ? "var(--bg-2)" : "transparent",
                }}
              >
                <span
                  style={{
                    color: "var(--ink)",
                    fontWeight: 500,
                    flex: "1 1 auto",
                    minWidth: 120,
                  }}
                >
                  {name}
                </span>
                <span
                  style={{
                    fontFamily: "var(--mono)",
                    fontSize: 10,
                    color: "var(--ink-3)",
                  }}
                >
                  {shortJobId(j.job_id)}
                </span>
                <StatusPill status={j.status} />
                <span
                  style={{
                    fontFamily: "var(--mono)",
                    fontSize: 10,
                    color: "var(--ink-3)",
                    minWidth: 36,
                    textAlign: "right",
                  }}
                >
                  {formatElapsed(j.created_at, j.finished_at)}
                </span>
              </div>
              {isExpanded && (
                <BacktestingJobDetail
                  job={j}
                  strategyName={name}
                  onViewStrategy={() => {
                    if (onSelect) onSelect({ strategy_id: j.strategy_id });
                  }}
                />
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

// Inline detail panel rendered directly below an expanded backtesting row.
// Surfaces job-level fields plus the four result metrics (em-dash when
// unavailable) and a "View strategy →" button that opens the strategy
// drawer via the same onSelect handler the row used to call.
export function BacktestingJobDetail({ job, strategyName, onViewStrategy }) {
  const r = job.result || {};
  const metric = (v) => (v === undefined || v === null || v === "" ? "—" : v);
  const metricPercent = (v) =>
    v === undefined || v === null || v === "" ? "—" : `${v.toFixed(2)}%`;
  const rows = [
    ["job_id", job.job_id],
    ["strategy", strategyName],
    ["status", job.status],
    [
      "range",
      job.start_date && job.end_date
        ? `${job.start_date} → ${job.end_date}`
        : "—",
    ],
    ["elapsed", formatElapsed(job.created_at, job.finished_at)],
    ["sharpe", metric(r.sharpe)],
    ["return", metricPercent(r.total_return ?? r.return)],
    ["max_dd", metricPercent(r.max_dd)],
    ["trades", metric(typeof r.trades === "number" ? r.trades : (r.num_trades ?? null))],
  ];
  return (
    <div
      data-testid="backtesting-job-detail"
      onClick={(e) => e.stopPropagation()}
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 8,
        padding: "10px 12px",
        borderBottom: "1px solid var(--line)",
        background: "var(--bg-2)",
        fontSize: 12,
      }}
    >
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))",
          gap: 8,
        }}
      >
        {rows.map(([label, value]) => (
          <div
            key={label}
            style={{ display: "flex", flexDirection: "column", gap: 2 }}
          >
            <span
              style={{
                fontFamily: "var(--mono)",
                fontSize: 10,
                color: "var(--ink-3)",
                textTransform: "lowercase",
              }}
            >
              {label}
            </span>
            <span
              style={{
                fontFamily: "var(--mono)",
                fontSize: 12,
                color: "var(--ink)",
              }}
            >
              {String(value ?? "—")}
            </span>
          </div>
        ))}
      </div>
      <div>
        <button
          type="button"
          onClick={onViewStrategy}
          style={{
            background: "transparent",
            border: "1px solid var(--line)",
            borderRadius: "var(--r-sm)",
            padding: "4px 10px",
            cursor: "pointer",
            color: "var(--ink)",
            fontSize: 12,
          }}
        >
          View strategy →
        </button>
      </div>
    </div>
  );
}

// ── Running section ───────────────────────────────────────────

function RunningSection({ engines, nameById, onSelect, onStop }) {
  return (
    <div
      data-testid="running-section"
      className="mb-12"
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 6,
        border: "1px solid var(--line)",
        borderRadius: "var(--r-sm)",
        padding: 10,
        background: "var(--bg-1)",
      }}
    >
      <div style={{ display: "flex", alignItems: "baseline", gap: 8 }}>
        <Kicker>Running</Kicker>
        <span
          style={{
            fontFamily: "var(--mono)",
            fontSize: 10,
            color: "var(--ink-3)",
          }}
        >
          {engines.length}
        </span>
      </div>
      <div style={{ display: "flex", flexDirection: "column" }}>
        {engines.map((e) => {
          const name =
            e.strategy_name ||
            nameById.get(e.strategy_id) ||
            e.strategy_id ||
            e.engine_id;
          const mode = e.mode || STRATEGY_MODE.PAPER;
          return (
            <div
              key={e.engine_id}
              data-testid="running-row"
              onClick={() => onSelect && onSelect(e)}
              style={{
                display: "flex",
                alignItems: "center",
                gap: 12,
                padding: "6px 4px",
                borderBottom: "1px solid var(--line)",
                cursor: "pointer",
                fontSize: 12,
              }}
            >
              <span
                style={{
                  color: "var(--ink)",
                  fontWeight: 500,
                  flex: "1 1 auto",
                  minWidth: 120,
                }}
              >
                {name}
              </span>
              <StatusPill status={mode === STRATEGY_MODE.LIVE ? STRATEGY_MODE.LIVE : STRATEGY_MODE.PAPER} />
              <StatusPill status={STRATEGY_STAGE.RUNNING} />
              <span
                style={{
                  fontFamily: "var(--mono)",
                  fontSize: 10,
                  color: "var(--ink-3)",
                }}
              >
                {e.engine_id}
              </span>
              <Button
                size="sm"
                variant="red-outline"
                data-testid={`running-stop-${e.strategy_id}`}
                aria-label={`Stop ${name}`}
                onClick={(event) => {
                  event.stopPropagation();
                  onStop && onStop(e);
                }}
              >
                ■ Stop
              </Button>
            </div>
          );
        })}
      </div>
    </div>
  );
}
// Spark, sparkSeriesForStrategy, chipToneForStage, statusLabelForRow,
// StrategyGroupCards, AlphaChips extracted to ./components/StrategyList.jsx.

// Re-export the StrategyRow integration helper so consumers wanting a
// row-renderer instead of a DataTable column can adopt it later.
export { StrategyRow };
