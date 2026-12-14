import React, { useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import {
  fetchAlphaPool,
  fetchAlphaCorrelations,
  fetchAlphaTimeseries,
  fetchWorldviews,
  fetchWorldviewDetail,
  reanalyzeAlphas,
  updateAlphaStatus,
} from "./api";
import AlphaMetricGrid from "./components/sections/mining/AlphaMetricGrid";
import HypothesisDetailPanel from "./components/sections/mining/HypothesisDetailPanel";
import AlphaMiningView from "./AlphaMiningView";
import WorldviewChip from "./WorldviewChip";
import SparkLine from "./components/charts/SparkLine";
import {
  EmptyState,
  ErrorState,
  LoadingState,
} from "./components/molecules";
import {
  Button,
  StatusPill,
  Kicker,
  Input,
  Tag,
  Chip,
  Tabs,
} from "./components/atoms";
import {
  ALPHA_POOL_DEFAULT_TAB,
  ALPHA_POOL_TAB_ID,
  ALPHA_POOL_TAB_IDS,
  URL_PARAM,
  buildTabSearch,
} from "./viewUrlParams";
import {
  parseNumericLike,
  fmtLike as fmt,
  fmtPctLike as fmtPct,
  fmtSignedPctLike as fmtSignedPct,
} from "./utils/formatters";

// ---------- Stage filter pills ----------
//
// Canonical stage tokens:
//   "accepted"    — validated alpha; passed acceptance criteria
//   "evaluating"  — metrics not yet computed
//   "rejected"    — failed criteria gates
//   "all"         — unfiltered
const STAGE_OPTIONS = [
  { value: "all", label: "All" },
  { value: "evaluating", label: "Evaluating" },
  { value: "accepted", label: "Accepted" },
  { value: "rejected", label: "Rejected" },
];

const TIMESERIES_PREFETCH_CONCURRENCY = 4;
const TIMESERIES_PREFETCH_LIMIT = 40;
const INITIAL_TABLE_ROWS = 80;
const TABLE_ROWS_INCREMENT = 80;
const ALPHA_POOL_PAGE_LIMIT = 100;
const ALPHA_POOL_METRIC_HELP = {
  IC:
    "Signed peak rank correlation between alpha scores and future returns. Positive means high scores predict positive returns; negative means the signal is inverted.",
  "Rolling IC":
    "Latest rolling rank correlation window. It shows recent directional consistency, not return.",
  "Cumulative IC":
    "Cumulative sum of daily mean IC. It measures ranking quality rather than portfolio payoff.",
  "Max drawdown":
    "Worst drop from the diagnostic long-short curve's running high. It should be zero or negative; very large negative values are a quality warning.",
  "Backtest Profit Factor":
    "Gross winners divided by gross losers from validation backtests when available. Missing means that validation metric was not computed or not stored.",
};

// Map wire-level statuses to the three canonical stage tokens. This MUST
// stay in sync with ALPHA_POOL_STATUS_TO_STAGE in rivus/server.py
// (ADR-016 / PR #822 standardised vocabulary). The raw backend "fault"
// status remains distinct here for API parity, then collapses to "rejected"
// at the display/filter boundary. Only alpha_pool / promoted /
// pool / accepted collapse into "accepted"; every other legacy status
// (full_alpha, corr_pass, staged, candidate, ic_passed, ...) is "rejected".
// A static cross-file test in tests/rivus/test_ui_static_contracts.py
// guards this contract. Exported so other alpha-pool views share this
// single definition instead of copying it.
export const STATUS_TO_STAGE = {
  // Canonical new-arch statuses.
  accepted: "accepted",
  rejected: "rejected",
  evaluating: "evaluating",
  fault: "fault",
  // Legacy → accepted.
  alpha_pool: "accepted",
  alpha_accepted: "accepted",
  promoted: "accepted",
  pool: "accepted",
  // Legacy → rejected.
  full_alpha: "rejected",
  full_alpha_corr_fail: "rejected",
  full_alpha_is_fail: "rejected",
  corr_pass: "rejected",
  corr_fail: "rejected",
  corr_failed: "rejected",
  ic_passed: "rejected",
  ic_passed_corr_fail: "rejected",
  ic_failed: "rejected",
  reject_is: "rejected",
  candidate: "rejected",
  staged: "rejected",
  deprecated: "rejected",
};

// Map derived_status (backend-computed via _derive_alpha_stage) to canonical
// stage tokens. Mirrors ALPHA_POOL_STATUS_TO_STAGE for the legacy keys that
// can flow through derived_status: full_alpha and staged are rejected.
const DERIVED_TO_STAGE = {
  accepted: "accepted",
  alpha_pool: "accepted",
  pool: "accepted",
  promoted: "accepted",
  full_alpha: "rejected",
  staged: "rejected",
  rejected: "rejected",
  evaluating: "evaluating",
  fault: "fault",
};

function displayStage(stage) {
  return stage === "fault" ? "rejected" : stage;
}

function toStage(row) {
  if (row && typeof row === "object") {
    const status = row.pool_status;
    if (status && STATUS_TO_STAGE[status]) return displayStage(STATUS_TO_STAGE[status]);
    const derived = row.derived_status;
    if (derived && DERIVED_TO_STAGE[derived]) return displayStage(DERIVED_TO_STAGE[derived]);
    return "evaluating";
  }
  if (!row) return "evaluating";
  return displayStage(STATUS_TO_STAGE[row] || "evaluating");
}

function periodBounds(period) {
  let parts = null;
  if (Array.isArray(period) && period.length === 2) {
    parts = period;
  } else if (typeof period === "string") {
    parts = period.split(/\s+(?:to|through)\s+|[–—]/i);
  }
  if (!parts || parts.length < 2) return null;
  const start = String(parts[0] || "").slice(0, 10);
  const end = String(parts[1] || "").slice(0, 10);
  const startMs = Date.parse(`${start}T00:00:00Z`);
  const endMs = Date.parse(`${end}T00:00:00Z`);
  if (!Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs <= startMs) {
    return null;
  }
  return {
    start,
    end,
    days: Math.max(1, (endMs - startMs) / 86400000),
  };
}

function periodLabel(period) {
  const bounds = periodBounds(period);
  return bounds ? `${bounds.start} to ${bounds.end}` : null;
}

function oosFractionFromPeriods(isPeriod, oosPeriod) {
  const isBounds = periodBounds(isPeriod);
  const oosBounds = periodBounds(oosPeriod);
  if (!isBounds || !oosBounds) return null;
  const total = isBounds.days + oosBounds.days;
  if (!Number.isFinite(total) || total <= 0) return null;
  return Math.max(0.05, Math.min(0.95, oosBounds.days / total));
}

function annualizePct(cumulativePct, period) {
  const n = parseNumericLike(cumulativePct);
  const bounds = periodBounds(period);
  if (!Number.isFinite(n) || !bounds) return null;
  const gross = 1 + n / 100;
  if (gross <= 0) return null;
  return (Math.pow(gross, 365 / bounds.days) - 1) * 100;
}

function MetricInfo({ text }) {
  if (!text) return null;
  return (
    <span
      className="metric-info"
      tabIndex={0}
      title={text}
      aria-label={text}
    >
      i
      <span className="metric-info-tooltip" role="tooltip">
        {text}
      </span>
    </span>
  );
}

function MetricLabel({ label }) {
  return (
    <span className="metric-label-with-info">
      <span>{label}</span>
      <MetricInfo text={ALPHA_POOL_METRIC_HELP[label]} />
    </span>
  );
}

// ---------- Field readers ----------
function readNumeric(...values) {
  for (const value of values) {
    const n = parseNumericLike(value);
    if (Number.isFinite(n)) return n;
  }
  return null;
}

function getOosSharpe(a) {
  return readNumeric(
    a?.oos_sharpe,
    a?.metrics?.oos_sharpe,
    a?.backtest_metrics?.oos_sharpe,
    a?.oos_metrics?.sharpe
  );
}
function getIsSharpe(a) {
  return readNumeric(
    a?.is_sharpe,
    a?.metrics?.is_sharpe,
    a?.backtest_metrics?.is_sharpe,
    a?.is_metrics?.sharpe
  );
}
function getOosReturn(a) {
  return readNumeric(
    a?.oos_return,
    a?.metrics?.oos_return,
    a?.backtest_metrics?.oos_return,
    a?.oos_metrics?.total_return,
    a?.oos_metrics?.return_pct
  );
}
function getIsReturn(a) {
  return readNumeric(
    a?.is_return,
    a?.is_pnl_pct,
    a?.backtest_metrics?.is_return,
    a?.is_metrics?.total_return,
    a?.is_metrics?.return_pct,
    a?.metrics?.is_return
  );
}
function getOosMaxDd(a) {
  return readNumeric(
    a?.oos_max_dd,
    a?.max_drawdown,
    a?.max_dd,
    a?.metrics?.oos_max_dd,
    a?.metrics?.max_drawdown,
    a?.metrics?.max_dd,
    a?.metrics?.max_dd_pct,
    a?.backtest_metrics?.oos_max_dd,
    a?.backtest_metrics?.max_drawdown,
    a?.backtest_metrics?.max_dd,
    a?.backtest_metrics?.max_dd_pct,
    a?.oos_metrics?.max_drawdown,
    a?.oos_metrics?.max_dd,
    a?.oos_metrics?.max_dd_pct,
    a?.is_metrics?.max_drawdown,
    a?.is_metrics?.max_dd,
    a?.is_metrics?.max_dd_pct
  );
}
function getProfitFactor(a) {
  return (
    a?.oos_profit_factor ??
    a?.backtest_metrics?.oos_profit_factor ??
    a?.oos_metrics?.profit_factor ??
    null
  );
}
function getIc(a) {
  return readNumeric(
    a?.peak_ic,
    a?.is_peak_ic,
    a?.metrics?.peak_ic,
    a?.metrics?.is_peak_ic,
    a?.backtest_metrics?.peak_ic,
    a?.backtest_metrics?.is_peak_ic,
    a?.is_metrics?.peak_ic,
    a?.is_metrics?.ic,
    a?.ic,
    a?.metrics?.ic,
    a?.backtest_metrics?.ic,
    a?.is_metrics?.mean_ic
  );
}
function getOosIc(a) {
  const n = readNumeric(
    a?.oos_peak_ic,
    a?.oos_ic,
    a?.backtest_metrics?.oos_peak_ic,
    a?.backtest_metrics?.oos_ic,
    a?.oos_metrics?.peak_ic,
    a?.oos_metrics?.ic,
    a?.oos_metrics?.mean_ic,
    a?.metrics?.oos_peak_ic,
    a?.metrics?.oos_ic
  );
  return n == null ? null : n;
}
function getMeanIc(a) {
  return readNumeric(
    a?.mean_ic,
    a?.metrics?.mean_ic,
    a?.backtest_metrics?.mean_ic,
    a?.is_metrics?.mean_ic
  );
}
function getPeakIr(a) {
  return readNumeric(
    a?.peak_ir,
    a?.ir,
    a?.is_peak_ir,
    a?.metrics?.peak_ir,
    a?.metrics?.ir,
    a?.metrics?.is_peak_ir,
    a?.backtest_metrics?.peak_ir,
    a?.backtest_metrics?.ir,
    a?.backtest_metrics?.is_peak_ir,
    a?.is_metrics?.peak_ir,
    a?.is_metrics?.ir
  );
}
function getResidIc(a) {
  return readNumeric(
    a?.residual_ic,
    a?.resid_ic,
    a?.is_residual_ic,
    a?.metrics?.residual_ic,
    a?.metrics?.resid_ic,
    a?.metrics?.is_residual_ic,
    a?.backtest_metrics?.residual_ic,
    a?.backtest_metrics?.resid_ic,
    a?.backtest_metrics?.is_residual_ic,
    a?.is_metrics?.residual_ic,
    a?.is_metrics?.resid_ic
  );
}
function getIsSharpeMetric(a) {
  return readNumeric(
    a?.is_metrics?.sharpe,
    a?.is_sharpe,
    a?.metrics?.is_sharpe,
    a?.backtest_metrics?.is_sharpe
  );
}
function getPeakHorizon(a) {
  return (
    a?.peak_ic_horizon ??
    a?.peak_horizon ??
    a?.metrics?.peak_ic_horizon ??
    a?.metrics?.peak_horizon ??
    a?.backtest_metrics?.peak_ic_horizon ??
    a?.backtest_metrics?.peak_horizon ??
    a?.is_metrics?.peak_ic_horizon ??
    a?.is_metrics?.peak_horizon ??
    null
  );
}
function getDecay(a) {
  return (
    a?.decay ??
    a?.ic_decay ??
    a?.metrics?.decay ??
    a?.metrics?.ic_decay ??
    a?.backtest_metrics?.decay ??
    a?.backtest_metrics?.ic_decay ??
    a?.is_metrics?.decay ??
    a?.is_metrics?.ic_decay ??
    null
  );
}
function getQuintiles(a) {
  const candidates = [
    a?.quintile_returns,
    a?.quintiles,
    a?.metrics?.quintile_returns,
    a?.metrics?.quintiles,
    a?.backtest_metrics?.quintile_returns,
    a?.backtest_metrics?.quintiles,
    a?.is_metrics?.quintile_returns,
    a?.is_metrics?.quintiles,
    a?.oos_metrics?.quintile_returns,
    a?.oos_metrics?.quintiles,
  ];
  for (const candidate of candidates) {
    if (!Array.isArray(candidate) || candidate.length === 0) continue;
    const values = candidate.map(parseNumericLike);
    if (values.every(Number.isFinite)) return values;
  }
  return null;
}
function getFamily(a) {
  const raw = a?.strategy || a?.family || null;
  if (!raw) return null;
  const text = String(raw);
  const last = text.includes(".") ? text.split(".").filter(Boolean).pop() : text;
  return last
    .replace(/AlphaFamily$/i, "")
    .replace(/Family$/i, "")
    .replace(/_/g, " ");
}
function getCampaign(a) {
  return a?.source_campaign || a?.campaign_id || a?.campaign || null;
}

function getFailureDetail(a) {
  if (!a || typeof a !== "object") return null;
  const detail =
    a.fault_reason ||
    a.failure_reason ||
    a.error ||
    a.reject_reason ||
    a.rejection_reason ||
    a.status_detail ||
    a.detail ||
    null;
  if (detail == null || detail === "") return null;
  if (typeof detail === "object") {
    return String(detail.message || detail.error || detail.reason || JSON.stringify(detail));
  }
  return String(detail);
}

function hasHeadlineMetrics(a) {
  return (
    getIc(a) != null ||
    getPeakIr(a) != null ||
    getResidIc(a) != null ||
    getOosMaxDd(a) != null
  );
}

function alphaMatchesSearch(alpha, rawQuery) {
  const query = String(rawQuery || "").trim().toLowerCase();
  if (!query) return true;
  const normalizedQuery = query.replace(/_/g, " ");
  const values = [
    alpha?.name,
    alpha?.id,
    alpha?.alpha_id,
    alpha?.slug,
    alpha?.strategy,
    alpha?.family,
    getFamily(alpha),
    getCampaign(alpha),
  ];
  return values.some((value) => {
    if (value == null) return false;
    const text = String(value).toLowerCase();
    const normalizedText = text.replace(/_/g, " ");
    const familyText = normalizedText.split(".").filter(Boolean).pop() || normalizedText;
    return (
      text.includes(query) ||
      normalizedText.includes(query) ||
      normalizedText.includes(normalizedQuery) ||
      familyText.includes(normalizedQuery)
    );
  });
}

function stagePriority(alpha) {
  const order = { accepted: 0, evaluating: 1, rejected: 2 };
  const stage = toStage(alpha);
  return order[stage] ?? 3;
}

function alphaQualityScore(alpha) {
  return readNumeric(
    getOosSharpe(alpha),
    getIc(alpha),
    getPeakIr(alpha),
    getResidIc(alpha),
  );
}

function buildAlphaProposalDetail(alpha) {
  if (!alpha || typeof alpha !== "object") return null;
  const stored =
    alpha.proposal_detail && typeof alpha.proposal_detail === "object"
      ? alpha.proposal_detail
      : {};
  const logic =
    stored.alpha_logic && typeof stored.alpha_logic === "object"
      ? stored.alpha_logic
      : alpha.alpha_logic && typeof alpha.alpha_logic === "object"
      ? alpha.alpha_logic
      : null;
  const hypothesis =
    stored.hypothesis_full ||
    stored.hypothesis ||
    alpha.hypothesis ||
    alpha.description ||
    "";
  const hasDetail =
    logic ||
    hypothesis ||
    stored.economic_rationale ||
    stored.expected_mechanism ||
    stored.falsification_criteria ||
    stored.mechanism;
  if (!hasDetail) return null;

  const alphaId = alpha.alpha_id || alpha.id || alpha.slug || stored.alpha_id || stored.slug;
  const alphaName = alpha.name || stored.title || alphaId || "alpha";
  return {
    ...stored,
    title: stored.title || alphaName,
    hypothesis_full: hypothesis,
    economic_rationale: stored.economic_rationale || alpha.economic_rationale,
    expected_mechanism: stored.expected_mechanism || alpha.expected_mechanism,
    falsification_criteria: stored.falsification_criteria || alpha.falsification_criteria,
    mechanism: stored.mechanism || alpha.mechanism,
    alpha_logic: logic,
    alphas:
      Array.isArray(stored.alphas) && stored.alphas.length
        ? stored.alphas
        : [
            {
              id: alphaId || alphaName,
              name: alphaName,
              status: toStage(alpha),
              ic: getIc(alpha),
            },
          ],
    peak_ic: getIc(alpha),
    peak_ir: getPeakIr(alpha),
    residual_ic: getResidIc(alpha),
    oos_peak_ic: getOosIc(alpha),
  };
}

// ---------- Timestamp readers ----------
//
// Alphas carry their timestamps under several field names depending on which
// writer produced them. `created_at` / `added_at` are creation-oriented; older
// rows may only have writer timestamps or a date-prefixed last_update string.
//
// These helpers extract the leading ISO date / datetime token so values are
// both sortable (lexicographic ISO ordering == chronological ordering) and
// clean enough to display. Returns null when no timestamp field is present so
// callers can sort such rows last.
const _ISO_TS_RE =
  /^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?Z?)?/;

function normaliseTimestamp(raw) {
  if (raw == null) return null;
  const s = String(raw).trim();
  if (!s) return null;
  const m = s.match(_ISO_TS_RE);
  return m ? m[0] : s;
}

function getCreatedAt(a) {
  if (!a || typeof a !== "object") return null;
  return normaliseTimestamp(
    a.created_at ??
      a.added_at ??
      a.written_at ??
      a.ts ??
      a.metrics?.created_at ??
      a.metrics?.added_at ??
      a.backtest_metrics?.created_at ??
      a.last_update ??
      null
  );
}

function getUpdatedAt(a) {
  if (!a || typeof a !== "object") return null;
  return normaliseTimestamp(a.last_update ?? a.added_at ?? a.written_at ?? a.ts ?? null);
}

function lastFinite(arr, start = 0, end = arr.length) {
  for (let i = Math.min(end, arr.length) - 1; i >= start; i -= 1) {
    const n = parseNumericLike(arr[i]);
    if (Number.isFinite(n)) return n;
  }
  return null;
}

function buildIsOosSeriesMetrics(series, oosFraction = 0.3) {
  const rolling = series.rolling_ic || [];
  const cum = series.cum_ic || [];
  const spread = series.ls_equity || [];
  const split = (arr) => {
    if (!arr.length) return 0;
    return Math.max(1, Math.min(arr.length, Math.floor(arr.length * (1 - oosFraction))));
  };

  const rollingSplit = split(rolling);
  const cumSplit = split(cum);
  const spreadSplit = split(spread);
  const isCum = lastFinite(cum, 0, cumSplit);
  const fullCum = lastFinite(cum);
  const isSpread = lastFinite(spread, 0, spreadSplit);
  const fullSpread = lastFinite(spread);

  return {
    isRollingIc: lastFinite(rolling, 0, rollingSplit),
    oosRollingIc: lastFinite(rolling, rollingSplit),
    isCumIc: isCum,
    oosCumIc: isCum != null && fullCum != null ? fullCum - isCum : null,
    isSpreadPct: isSpread != null ? isSpread * 100 : null,
    oosSpreadPct:
      isSpread != null && fullSpread != null ? (fullSpread - isSpread) * 100 : null,
  };
}

// ---------- Row identity ----------
function alphaRowKey(a) {
  if (!a) return "row";
  if (a.unique_key) return a.unique_key;
  const id = a.id || "";
  const hash = a.formula_hash || a.signal_store_path || "";
  if (id && hash) return `${id}::${hash}`;
  if (id) return id;
  return a.name || "row";
}

// ---------- Quintile bars (svg, 5 vertical bars colored by sign) ----------
function QuintileBars({ values, height = 36, width = 90 }) {
  if (!Array.isArray(values) || values.length === 0) {
    return (
      <span
        className="muted mono"
        style={{ fontSize: 10 }}
        aria-label="quintile bars unavailable"
      >
        —
      </span>
    );
  }
  const maxAbs = Math.max(...values.map((v) => Math.abs(v))) || 1;
  const n = values.length;
  const slot = width / n;
  const barW = slot * 0.65;
  const mid = height / 2;
  return (
    <svg
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      style={{ display: "block" }}
      role="img"
      aria-label="quintile-bars"
    >
      <line
        x1={0}
        y1={mid}
        x2={width}
        y2={mid}
        stroke="var(--line, #2a2a2a)"
        strokeWidth={0.5}
        opacity={0.5}
      />
      {values.map((v, i) => {
        const cx = (i + 0.5) * slot;
        const x = cx - barW / 2;
        const isPos = v >= 0;
        const h = (Math.abs(v) / maxAbs) * (height / 2 - 2);
        const y = isPos ? mid - h : mid;
        const fill = isPos ? "var(--up)" : "var(--down)";
        return (
          <rect
            key={i}
            x={x}
            y={y}
            width={barW}
            height={Math.max(1, h)}
            fill={fill}
            opacity={0.9}
            rx={1}
          />
        );
      })}
    </svg>
  );
}

function AlphaPoolLoadingShell() {
  return (
    <div className="view" data-screen-label="Alpha Pool">
      <div className="view-header">
        <div>
          <h1 className="view-title">Alpha Pool</h1>
          <div className="view-subtitle">
            Loading alpha inventory, criteria, and latest evaluation status.
          </div>
        </div>
      </div>
      <div className="alpha-pool-info-tag mb-12">
        <span className="pill info">Preparing table</span>
        <span>Rendering the first {INITIAL_TABLE_ROWS} rows as soon as the pool arrives.</span>
      </div>
      <LoadingState rows={6} cols={5} />
    </div>
  );
}

// ---------- Main view ----------
function alphaPoolApiSort(sortKey, sortDir) {
  const key = [
    "quality",
    "name",
    "stage",
    "created",
    "ic",
    "ir",
    "resid_ic",
    "mdd",
    "oos_sharpe",
  ].includes(sortKey)
    ? sortKey
    : "quality";
  return sortDir === "asc" ? `-${key}` : key;
}

export default function AlphaPoolView({ setActiveView, active = true } = {}) {
  const navigate = useNavigate();
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState(null);
  const loadGenRef = useRef(0);
  const worldviewSwitchGenRef = useRef(0);

  // Default to "all" so EVALUATING alphas are visible immediately.
  const [stageFilter, setStageFilter] = useState("all");
  const [search, setSearch] = useState("");

  const [selectedSet, setSelectedSet] = useState(() => new Set());
  const [selectedAlpha, setSelectedAlpha] = useState(null);

  // Default sort: surface accepted / strongest alphas first while keeping
  // rejected/evaluating rows visible under the default All filter.
  const [sortKey, setSortKey] = useState("quality");
  const [sortDir, setSortDir] = useState("desc");
  const [visibleRowLimit, setVisibleRowLimit] = useState(INITIAL_TABLE_ROWS);

  const [statusUpdating, setStatusUpdating] = useState(null);
  const [statusError, setStatusError] = useState(null);
  // One-line "Re-analysis queued for N alpha(s)" banner shown for ~5s after a
  // successful POST /api/alphas/reanalyze.  AC-9: tracked via a ref-held
  // timer id so we can (a) cancel a pending dismissal when the user triggers
  // another re-analyze (no overlapping setTimeouts) and (b) clear it from
  // the component's unmount cleanup so we never call setState on an
  // unmounted component.
  const [reanalyzeMsg, setReanalyzeMsg] = useState(null);
  const reanalyzeTimerRef = useRef(null);

  const [metricsCache, setMetricsCache] = useState({});
  const [metricsLoading, setMetricsLoading] = useState({});
  const [metricsError, setMetricsError] = useState({});
  const [tsStride, setTsStride] = useState(168);
  const metricsCacheRef = useRef(metricsCache);
  const metricsLoadingRef = useRef(metricsLoading);
  const metricsForegroundRef = useRef(new Set());
  const mountedRef = useRef(false);
  const requestedWorldviewRef = useRef(undefined);

  // Tab state is driven from the URL so deep links (and back/forward) land
  // on the same sub-page. Alphas owns both the pool table and mining campaigns.
  const location = useLocation();
  const [searchParams] = useSearchParams();
  const tabFromUrl = searchParams.get(URL_PARAM.TAB);
  const worldviewFromUrl = searchParams.get(URL_PARAM.WORLDVIEW_ID);
  const campaignFromUrl = searchParams.get(URL_PARAM.CAMPAIGN);
  const tabFallback =
    location.pathname === "/mining" && !tabFromUrl
      ? ALPHA_POOL_TAB_ID.CAMPAIGNS
      : ALPHA_POOL_DEFAULT_TAB;
  const activeTab =
    location.pathname === "/research"
      ? ALPHA_POOL_TAB_ID.CAMPAIGNS
      : ALPHA_POOL_TAB_IDS.includes(tabFromUrl)
        ? tabFromUrl
        : tabFallback;

  function setActiveTab(nextTab) {
    if (!ALPHA_POOL_TAB_IDS.includes(nextTab)) return;
    if (nextTab !== ALPHA_POOL_DEFAULT_TAB) setSelectedAlpha(null);
    if (nextTab === activeTab) return;
    if (nextTab === ALPHA_POOL_TAB_ID.CAMPAIGNS) {
      const nextSearch = new URLSearchParams(searchParams);
      nextSearch.set(URL_PARAM.TAB, ALPHA_POOL_TAB_ID.CAMPAIGNS);
      navigate({
        pathname: "/mining",
        search: nextSearch.toString() ? `?${nextSearch.toString()}` : "",
      });
      return;
    }
    const nextSearch = buildTabSearch(searchParams, nextTab, tabFallback);
    navigate({
      pathname: "/mining",
      search: nextSearch ? `?${nextSearch}` : "",
    });
  }

  function openCampaign(campaignId) {
    if (!campaignId) return;
    const nextSearch = new URLSearchParams(searchParams);
    nextSearch.set(URL_PARAM.CAMPAIGN, campaignId);
    if (selectedWorldviewId) {
      nextSearch.set(URL_PARAM.WORLDVIEW_ID, selectedWorldviewId);
    }
    nextSearch.set(URL_PARAM.TAB, ALPHA_POOL_TAB_ID.CAMPAIGNS);
    navigate({
      pathname: "/mining",
      search: `?${nextSearch.toString()}`,
    });
  }

  const [selectedWorldviewId, setSelectedWorldviewId] = useState(
    () => worldviewFromUrl
  );
  const [launcherTrigger, setLauncherTrigger] = useState(0);

  // Deps deliberately omit `selectedWorldviewId`: this effect exists to pick
  // up a genuine external URL change (browser back/forward, a deep link),
  // not to re-affirm the URL against in-flight internal state. handleWorldviewChange
  // below sets `selectedWorldviewId` optimistically and defers the URL
  // navigate() until its load() succeeds -- with `selectedWorldviewId` in
  // this effect's deps, that optimistic set alone re-triggered the effect
  // while worldviewFromUrl was still the old value, and it reverted the
  // switch before load() ever got a chance to resolve. That made every
  // worldview-chip switch look like a no-op (and worse the longer load()
  // took), regardless of whether the fetch would have succeeded.
  useEffect(() => {
    if (worldviewFromUrl && selectedWorldviewId !== worldviewFromUrl) {
      setSelectedWorldviewId(worldviewFromUrl);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [worldviewFromUrl]);

  async function load(worldviewId, { cursor = null, append = false, throwOnError = false } = {}) {
    // The /alpha-pool endpoint requires worldview_id (PR #1220 removed the
    // silent "default to first worldview" fallback; an unscoped request now
    // 400s). When the caller has no worldview to scope to (empty list on a
    // fresh workspace), skip the network call and render the empty state.
    if (worldviewId == null) {
      requestedWorldviewRef.current = worldviewId;
      setLoading(false);
      if (!append) setData(null);
      setError(null);
      return;
    }
    requestedWorldviewRef.current = worldviewId;
    const gen = ++loadGenRef.current;
    if (append) setLoadingMore(true);
    else setLoading(true);
    setError(null);
    try {
      const d = await fetchAlphaPool(worldviewId, {
        limit: ALPHA_POOL_PAGE_LIMIT,
        cursor,
        sort: alphaPoolApiSort(sortKey, sortDir),
        stage: stageFilter,
        q: search.trim(),
      });
      if (gen !== loadGenRef.current) return;
      setData((prev) => {
        if (!append || !prev) return d;
        const prevAlphas = Array.isArray(prev.alphas) ? prev.alphas : [];
        const nextAlphas = Array.isArray(d.alphas) ? d.alphas : [];
        return { ...d, alphas: [...prevAlphas, ...nextAlphas] };
      });
      if (d?.worldview_id) {
        setSelectedWorldviewId((prev) => (prev === null ? d.worldview_id : prev));
      }
    } catch (err) {
      if (gen !== loadGenRef.current) return;
      // Callers driving a worldview switch (as opposed to the initial mount
      // or an error-page retry) want the failure surfaced as a dismissible
      // inline banner over the previously-loaded table, not the full-page
      // ErrorState `error` drives below — rethrow so they can handle it.
      if (throwOnError) throw err;
      setError(err);
    } finally {
      if (gen === loadGenRef.current) {
        setLoading(false);
        setLoadingMore(false);
      }
    }
  }

  useEffect(() => {
    mountedRef.current = true;
    let cancelled = false;
    // Resolve the initial worldview first. The campaigns tab should not block
    // on the full alpha-pool payload just to render campaign rows.
    fetchWorldviews()
      .then((list) => {
        if (cancelled) return;
        const arr = Array.isArray(list) ? list : list?.worldviews || [];
        const initialId = worldviewFromUrl || arr[0]?.id || null;
        setSelectedWorldviewId((prev) => prev ?? initialId);
        // Spec 026: the page-header stat row sits above the tabs and must
        // fetch pool summary even when Mining is the initial tab.
        if (active) {
          load(initialId);
        } else {
          requestedWorldviewRef.current = undefined;
          setLoading(false);
          setError(null);
        }
      })
      .catch((err) => {
        if (cancelled) return;
        console.warn("AlphaPoolView: fetchWorldviews failed on mount, falling back to unscoped load:", err);
        // No worldviews resolvable — render the empty state, not a 400 error.
        if (active) {
          load(null);
        } else {
          requestedWorldviewRef.current = undefined;
          setLoading(false);
          setData(null);
          setError(null);
        }
      });
    return () => {
      mountedRef.current = false;
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!active) return;
    if (selectedWorldviewId == null) {
      if (!loading) return;
      load(null);
      return;
    }
    if (requestedWorldviewRef.current === selectedWorldviewId) return;
    load(selectedWorldviewId);
    // load() identity is stable within this module scope; this effect keys off
    // worldview transitions rather than re-running on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, selectedWorldviewId, loading]);

  useEffect(() => {
    if (!active || selectedWorldviewId == null) {
      return;
    }
    if (requestedWorldviewRef.current !== selectedWorldviewId || data === null) {
      return;
    }
    load(selectedWorldviewId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stageFilter, sortKey, sortDir, search]);

  useEffect(() => {
    if (activeTab !== ALPHA_POOL_DEFAULT_TAB && selectedAlpha) {
      setSelectedAlpha(null);
    }
  }, [activeTab, selectedAlpha]);

  // AC-9: clear any pending reanalyzeMsg dismissal timer when the component
  // unmounts so we never invoke setReanalyzeMsg on an unmounted instance.
  useEffect(() => {
    return () => {
      if (reanalyzeTimerRef.current) {
        clearTimeout(reanalyzeTimerRef.current);
        reanalyzeTimerRef.current = null;
      }
    };
  }, []);

  async function handleWorldviewChange(worldviewId) {
    if (!worldviewId) return;
    const previousWorldviewId = selectedWorldviewId;
    // Claim this attempt's own generation so a superseded switch (the user
    // clicked again before this one's load() settled) is a no-op after the
    // await. load()'s stale-gen guard makes it return WITHOUT throwing when
    // a newer load() has since started, even with throwOnError set -- so a
    // stale attempt would otherwise fall through to a stale navigate() (or
    // its catch fire a stale rollback) after a later switch already
    // committed, regardless of which fetch resolves/rejects first.
    const switchGen = ++worldviewSwitchGenRef.current;
    // Update selectedWorldviewId eagerly (load()'s requestedWorldviewRef is
    // set synchronously too, so the two stay in lockstep for the
    // ref-vs-state check in the selectedWorldviewId effect below) but defer
    // the URL navigate until the load actually succeeds. Deferring the
    // navigate means a failed switch never touches the URL, so there is
    // nothing for the worldviewFromUrl-sync effect to re-impose after we
    // roll selectedWorldviewId back below. The catch block also has to
    // reset requestedWorldviewRef.current on rollback -- see the comment
    // there -- to keep it and selectedWorldviewId in lockstep.
    setSelectedWorldviewId(worldviewId);
    try {
      if (activeTab === ALPHA_POOL_DEFAULT_TAB) {
        await load(worldviewId, { throwOnError: true });
      }
      if (switchGen !== worldviewSwitchGenRef.current) return;
      const nextSearch = new URLSearchParams(searchParams);
      nextSearch.set(URL_PARAM.WORLDVIEW_ID, worldviewId);
      navigate({
        pathname: location.pathname,
        search: `?${nextSearch.toString()}`,
      }, { replace: true });
    } catch (err) {
      if (switchGen !== worldviewSwitchGenRef.current) return;
      // Roll back the optimistic worldview switch. `data` still holds the
      // previous worldview's alphas (load() never touched it on failure),
      // but the client-side filter below keys off selectedWorldviewId, so
      // without this revert the previously-loaded table would render empty
      // rather than staying visible under the inline banner.
      //
      // load() also set requestedWorldviewRef.current to the failed
      // worldviewId before it attempted the fetch, and never resets it on
      // failure. Left alone, that leaves requestedWorldviewRef.current
      // (failed id) mismatched against selectedWorldviewId (reverted here),
      // which trips the selectedWorldviewId effect below into firing an
      // unrequested `load(previousWorldviewId)` -- without throwOnError, so
      // if THAT retry also fails (e.g. a broader outage, not just a
      // worldview-scoped error) it calls setError() and blanks the table
      // via the full-page ErrorState anyway, defeating this whole fix.
      // Resetting the ref here keeps it in lockstep with the revert so no
      // redundant reload fires.
      requestedWorldviewRef.current = previousWorldviewId;
      setSelectedWorldviewId(previousWorldviewId);
      setStatusError("Failed to switch worldview: " + (err?.message || String(err)));
    }
  }

  const alphas = data?.alphas || data?.full_alpha || [];

  // ---------- Filtering ----------
  const filtered = useMemo(() => {
    let list = alphas;
    if (stageFilter !== "all") {
      list = list.filter((a) => toStage(a) === stageFilter);
    }
    if (search) {
      list = list.filter((a) => alphaMatchesSearch(a, search));
    }
    if (selectedWorldviewId) {
      list = list.filter((a) => a.worldview_id === selectedWorldviewId);
    }

    const sorter = (a, b) => {
      const num = (x) => (Number.isFinite(x) ? x : -Infinity);
      let av;
      let bv;
      switch (sortKey) {
        case "name":
          av = (a.name || a.id || "").toLowerCase();
          bv = (b.name || b.id || "").toLowerCase();
          return sortDir === "asc"
            ? av.localeCompare(bv)
            : bv.localeCompare(av);
        case "stage":
          av = toStage(a);
          bv = toStage(b);
          return sortDir === "asc"
            ? av.localeCompare(bv)
            : bv.localeCompare(av);
        case "created": {
          const at = getCreatedAt(a);
          const bt = getCreatedAt(b);
          if (at == null && bt == null) return 0;
          if (at == null) return 1;
          if (bt == null) return -1;
          return sortDir === "asc"
            ? at.localeCompare(bt)
            : bt.localeCompare(at);
        }
        case "quality": {
          const stageDelta = stagePriority(a) - stagePriority(b);
          if (stageDelta !== 0) {
            return sortDir === "asc" ? -stageDelta : stageDelta;
          }
          av = num(parseNumericLike(alphaQualityScore(a)));
          bv = num(parseNumericLike(alphaQualityScore(b)));
          if (av !== bv) return sortDir === "asc" ? av - bv : bv - av;
          const at = getCreatedAt(a);
          const bt = getCreatedAt(b);
          if (at == null && bt == null) return 0;
          if (at == null) return 1;
          if (bt == null) return -1;
          return sortDir === "asc"
            ? at.localeCompare(bt)
            : bt.localeCompare(at);
        }
        case "ic":
          av = num(parseNumericLike(getIc(a)));
          bv = num(parseNumericLike(getIc(b)));
          break;
        case "ir":
          av = num(parseNumericLike(getPeakIr(a)));
          bv = num(parseNumericLike(getPeakIr(b)));
          break;
        case "resid_ic":
          av = num(parseNumericLike(getResidIc(a)));
          bv = num(parseNumericLike(getResidIc(b)));
          break;
        case "mdd":
          av = num(parseNumericLike(getOosMaxDd(a)));
          bv = num(parseNumericLike(getOosMaxDd(b)));
          break;
        case "oos_sharpe":
        default:
          av = num(parseNumericLike(getOosSharpe(a)));
          bv = num(parseNumericLike(getOosSharpe(b)));
          break;
      }
      return sortDir === "asc" ? av - bv : bv - av;
    };

    return [...list].sort(sorter);
  }, [alphas, search, stageFilter, sortKey, sortDir, selectedWorldviewId]);

  const visibleTimeseriesCandidates = useMemo(() => {
    const seen = new Set();
    const candidates = [];
    for (const alpha of filtered.slice(0, Math.min(TIMESERIES_PREFETCH_LIMIT, visibleRowLimit))) {
      if (!hasPrefetchableTimeseries(alpha)) continue;
      const slug = alphaTimeseriesSlug(alpha);
      if (!slug) continue;
      const worldviewId = alpha.worldview_id || selectedWorldviewId;
      const key = alphaTimeseriesCacheKey(slug, tsStride, worldviewId);
      if (seen.has(key)) continue;
      seen.add(key);
      candidates.push({ slug, key, worldviewId });
    }
    return candidates;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filtered, selectedWorldviewId, tsStride, visibleRowLimit]);

  useEffect(() => {
    setVisibleRowLimit(INITIAL_TABLE_ROWS);
  }, [search, stageFilter, sortKey, sortDir, selectedWorldviewId]);

  const visibleRows = useMemo(
    () => filtered.slice(0, visibleRowLimit),
    [filtered, visibleRowLimit],
  );
  const hiddenRowCount = Math.max(0, filtered.length - visibleRows.length);

  const stageCounts = useMemo(() => {
    const source = selectedWorldviewId
      ? alphas.filter((a) => a.worldview_id === selectedWorldviewId)
      : alphas;
    const counts = {};
    for (const a of source) {
      const s = toStage(a);
      counts[s] = (counts[s] || 0) + 1;
    }
    counts.all = source.length;
    const summary = data?.summary || {};
    if (Number.isFinite(summary.total)) counts.all = summary.total;
    if (Number.isFinite(summary.accepted)) counts.accepted = summary.accepted;
    if (Number.isFinite(summary.evaluating)) counts.evaluating = summary.evaluating;
    if (Number.isFinite(summary.rejected)) {
      const faultCount = Number(summary.fault ?? summary.by_status?.fault ?? 0) || 0;
      counts.rejected = summary.rejected + faultCount;
    }
    return counts;
  }, [alphas, data?.summary, selectedWorldviewId]);

  // ---------- Selection / bulk actions ----------
  function toggleSelect(key) {
    setSelectedSet((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }

  function clearSelection() {
    setSelectedSet(new Set());
  }

  async function bulkUpdateStatus(targetStatus) {
    const selectedKeys = Array.from(selectedSet);
    if (selectedKeys.length === 0) return;
    setStatusUpdating("bulk");
    setStatusError(null);
    const sel = new Set(selectedKeys);
    const slugs = [];
    for (const a of alphas) {
      const k = alphaRowKey(a);
      if (sel.has(k)) {
        const slug = a.id || a.name;
        if (slug) slugs.push(slug);
      }
    }
    setData((prev) => {
      if (!prev) return prev;
      // API always returns "alphas"; fall back to legacy key names for safety.
      const list = prev.alphas || prev.alpha_pool || prev.full_alpha;
      if (!Array.isArray(list)) return prev;
      const updated = list.map((a) =>
        sel.has(alphaRowKey(a)) ? { ...a, pool_status: targetStatus } : a
      );
      if (prev.alphas) return { ...prev, alphas: updated };
      if (prev.alpha_pool) return { ...prev, alpha_pool: updated };
      return { ...prev, full_alpha: updated };
    });
    const failures = [];
    for (const slug of slugs) {
      try {
        // eslint-disable-next-line no-await-in-loop
        await updateAlphaStatus(slug, targetStatus);
      } catch (err) {
        failures.push({ slug, err });
      }
    }
    if (failures.length > 0) {
      setStatusError(
        `Failed to update ${failures.length} alpha${
          failures.length === 1 ? "" : "s"
        }: ${failures.map((f) => f.slug).join(", ")}`
      );
      load(selectedWorldviewId);
    }
    setStatusUpdating(null);
    clearSelection();
  }

  async function reanalyzeSelected() {
    const selectedKeys = Array.from(selectedSet);
    if (selectedKeys.length === 0) return;
    // AC-4: the reanalyze endpoint requires worldview_id (min_length=1).  If
    // the user has no worldview selected we'd send {worldview_id: null} and
    // get a 422 -- surface that as an inline error before the network call.
    if (!selectedWorldviewId) {
      setStatusError("No worldview selected — cannot re-analyze");
      setStatusUpdating(null);
      return;
    }
    const sel = new Set(selectedKeys);
    // AC-3: only send EVALUATING alphas. The slug-building loop used to include
    // every selected row, which meant a mixed selection would re-run accepted
    // alphas too.
    const slugs = [];
    for (const a of alphas) {
      const k = alphaRowKey(a);
      if (sel.has(k) && toStage(a) === "evaluating") {
        const slug = a.id || a.name;
        if (slug) slugs.push(slug);
      }
    }
    if (slugs.length === 0) return;
    setStatusUpdating("bulk");
    setStatusError(null);
    try {
      const resp = await reanalyzeAlphas(slugs, selectedWorldviewId);
      const queued =
        typeof resp?.queued === "number" ? resp.queued : slugs.length;
      setReanalyzeMsg(`Re-analysis queued for ${queued} alpha(s)`);
      clearSelection();
      // AC-9: cancel any pending dismissal before queuing a new one, and
      // remember the new timer id so the unmount cleanup can clear it.
      if (reanalyzeTimerRef.current) {
        clearTimeout(reanalyzeTimerRef.current);
      }
      reanalyzeTimerRef.current = setTimeout(() => {
        setReanalyzeMsg(null);
        reanalyzeTimerRef.current = null;
      }, 5000);
    } catch (err) {
      setStatusError(
        "Failed to re-analyze: " + (err?.message || String(err))
      );
    } finally {
      setStatusUpdating(null);
    }
  }

  function handleSort(key) {
    if (sortKey === key) {
      setSortDir((d) => (d === "asc" ? "desc" : "asc"));
    } else {
      setSortKey(key);
      setSortDir("desc");
    }
  }

  function loadMoreAlphas() {
    const nextCursor = data?.page?.next_cursor;
    if (!nextCursor || loadingMore) return;
    load(selectedWorldviewId, { cursor: nextCursor, append: true });
  }

  function alphaTimeseriesSlug(alpha) {
    return alpha?.alpha_id || alpha?.id || alpha?.slug || alpha?.name;
  }

  function alphaTimeseriesCacheKey(slug, stride, worldviewId = null) {
    return `${worldviewId || "_any"}:${slug}:${stride}`;
  }

  function hasPrefetchableTimeseries(alpha) {
    return alpha?.has_timeseries === true;
  }

  useEffect(() => {
    metricsCacheRef.current = metricsCache;
  }, [metricsCache]);

  useEffect(() => {
    metricsLoadingRef.current = metricsLoading;
  }, [metricsLoading]);

  function fetchTimeseriesIntoCache(slug, stride, { silent = false, worldviewId = null } = {}) {
    if (!slug) return;
    const key = alphaTimeseriesCacheKey(slug, stride, worldviewId);
    if (!silent) {
      metricsForegroundRef.current.add(key);
    }
    if (metricsCacheRef.current[key] || metricsLoadingRef.current[key]) {
      return Promise.resolve();
    }
    metricsLoadingRef.current = { ...metricsLoadingRef.current, [key]: true };
    if (mountedRef.current) {
      setMetricsLoading((prev) => {
        if (prev[key]) return prev;
        return { ...prev, [key]: true };
      });
    }
    if (!silent) {
      if (mountedRef.current) {
        setMetricsError((prev) => {
          const next = { ...prev };
          delete next[key];
          return next;
        });
      }
    }
    return Promise.resolve(fetchAlphaTimeseries(slug, stride, worldviewId))
      .then((d) => {
        if (!mountedRef.current) return;
        metricsCacheRef.current = { ...metricsCacheRef.current, [key]: d };
        setMetricsCache((prev) => ({ ...prev, [key]: d }));
        setMetricsError((prev) => {
          if (!prev[key]) return prev;
          const next = { ...prev };
          delete next[key];
          return next;
        });
      })
      .catch((err) => {
        if (
          mountedRef.current &&
          (!silent || metricsForegroundRef.current.has(key))
        ) {
          setMetricsError((prev) => ({
            ...prev,
            [key]: err?.message || "Timeseries unavailable",
          }));
        }
      })
      .finally(() => {
        metricsLoadingRef.current = { ...metricsLoadingRef.current };
        delete metricsLoadingRef.current[key];
        if (mountedRef.current) {
          setMetricsLoading((prev) => {
            const next = { ...prev };
            delete next[key];
            return next;
          });
        }
        metricsForegroundRef.current.delete(key);
      });
  }

  function ensureTimeseries(slug, stride, worldviewId = null) {
    fetchTimeseriesIntoCache(slug, stride, { silent: false, worldviewId });
  }

  useEffect(() => {
    if (loading || visibleTimeseriesCandidates.length === 0) return undefined;
    let cancelled = false;
    let nextIndex = 0;

    async function prefetchWorker() {
      while (!cancelled && nextIndex < visibleTimeseriesCandidates.length) {
        const candidate = visibleTimeseriesCandidates[nextIndex];
        nextIndex += 1;
        if (
          metricsCacheRef.current[candidate.key] ||
          metricsLoadingRef.current[candidate.key]
        ) {
          continue;
        }
        // eslint-disable-next-line no-await-in-loop
        await fetchTimeseriesIntoCache(candidate.slug, tsStride, {
          silent: true,
          worldviewId: candidate.worldviewId,
        });
      }
    }

    const workerCount = Math.min(
      TIMESERIES_PREFETCH_CONCURRENCY,
      visibleTimeseriesCandidates.length,
    );
    for (let i = 0; i < workerCount; i += 1) {
      prefetchWorker();
    }
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loading, visibleTimeseriesCandidates, tsStride]);

  function handleRowClick(alpha) {
    setSelectedAlpha(alpha);
    const slug = alphaTimeseriesSlug(alpha);
    ensureTimeseries(slug, tsStride, alpha.worldview_id || selectedWorldviewId);
  }

  function closeDrawer() {
    setSelectedAlpha(null);
  }

  useEffect(() => {
    if (selectedAlpha) {
      const slug = alphaTimeseriesSlug(selectedAlpha);
      ensureTimeseries(slug, tsStride, selectedAlpha.worldview_id || selectedWorldviewId);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tsStride, selectedAlpha]);

  // AC-8: preserve the evaluating-selection calculation for MCP-oriented
  // lifecycle status and legacy callback paths.
  const anyEvaluatingSelected = useMemo(() => {
    if (selectedSet.size === 0) return false;
    for (const a of alphas) {
      const k = alphaRowKey(a);
      if (selectedSet.has(k) && toStage(a) === "evaluating") return true;
    }
    return false;
  }, [alphas, selectedSet]);

  // ---------- Render ----------
  if (activeTab === ALPHA_POOL_DEFAULT_TAB && loading && data === null) {
    return <AlphaPoolLoadingShell />;
  }

  const summary = data?.summary || {};
  const acceptedCount = Number(stageCounts.accepted ?? summary.accepted ?? 0) || 0;
  const evaluatingCount =
    Number(stageCounts.evaluating ?? summary.evaluating ?? 0) || 0;
  const rejectedDisplayCount =
    (Number(summary.rejected) || 0) +
    (Number(summary.fault ?? summary.by_status?.fault ?? 0) || 0);
  const totalTested =
    Number(stageCounts.all ?? summary.total ?? 0) || 0;
  const tabs = [
    { id: ALPHA_POOL_TAB_ID.CAMPAIGNS, label: "Mining" },
    { id: ALPHA_POOL_TAB_ID.POOL, label: `Pool ${acceptedCount}` },
  ];

  const allVisibleKeys = visibleRows.map(alphaRowKey);
  const allSelected =
    allVisibleKeys.length > 0 && allVisibleKeys.every((k) => selectedSet.has(k));

  function toggleSelectAll() {
    setSelectedSet((prev) => {
      const next = new Set(prev);
      if (allSelected) {
        allVisibleKeys.forEach((k) => next.delete(k));
      } else {
        allVisibleKeys.forEach((k) => next.add(k));
      }
      return next;
    });
  }

  return (
    <div className="view view-narrow" data-screen-label="Alphas">
      {/* View header */}
      <div className="view-header">
        <div>
          <h1 className="view-title">Alphas</h1>
          <div
            data-testid="alphas-stat-row"
            className="row gap-12 mt-8 mono"
            style={{ fontSize: 12, color: "var(--ink-3)" }}
          >
            <span><strong>{acceptedCount}</strong> in pool</span>
            <span className="muted">·</span>
            <span><strong>{Math.max(acceptedCount, totalTested)}</strong> tested</span>
            <span className="muted">·</span>
            <span><strong>{evaluatingCount}</strong> evaluating</span>
            <span className="muted">·</span>
            <span><strong>{rejectedDisplayCount}</strong> rejected</span>
          </div>
        </div>
        <div className="view-actions">
          <WorldviewChip
            worldview_id={selectedWorldviewId}
            onChange={handleWorldviewChange}
          />
          <Input
            aria-label="Search"
            placeholder="Search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            style={{ minWidth: 220 }}
          />
          <Button
            size="sm"
            variant="ghost"
            onClick={() => {
              if (selectedSet.size < 2) {
                setStatusError("Select at least two alphas to compare.");
                return;
              }
              setStatusError("Alpha comparison is not available in this shell yet.");
            }}
          >
            Compare selected
          </Button>
          <Button
            size="sm"
            variant="primary"
            onClick={() => {
              setLauncherTrigger((n) => n + 1);
              setActiveTab(ALPHA_POOL_TAB_ID.CAMPAIGNS);
            }}
          >
            + New campaign
          </Button>
        </div>
      </div>

      {/* Tabs */}
      <Tabs
        tabs={tabs}
        value={activeTab}
        onChange={setActiveTab}
      />

      {/* Status error banner */}
      {statusError && (
        <div
          role="alert"
          className="mt-12"
          style={{
            padding: "8px 12px",
            borderRadius: 4,
            background: "color-mix(in srgb, var(--down) 10%, transparent)",
            border: "1px solid var(--down)",
            color: "var(--down)",
            fontFamily: "var(--mono)",
            fontSize: 12,
            display: "flex",
            gap: 8,
            alignItems: "center",
            justifyContent: "space-between",
          }}
        >
          <span>{statusError}</span>
          <Button variant="ghost" size="sm" onClick={() => setStatusError(null)}>
            Dismiss
          </Button>
        </div>
      )}

      {activeTab === ALPHA_POOL_DEFAULT_TAB && (
        <div className="mt-16">
          {error ? (
            <ErrorState error={error} onRetry={() => load(selectedWorldviewId)} />
          ) : (
          <>
          {/* Stage filter tabs */}
          <Tabs
            tabs={STAGE_OPTIONS.map((opt) => ({
              id: opt.value,
              label: opt.label,
              count: stageCounts[opt.value],
              ariaLabel: opt.label,
            }))}
            value={stageFilter}
            onChange={setStageFilter}
          />

          {/* Table */}
          <div className="card" style={{ padding: 0 }}>
            <table className="tbl">
                <thead>
                  <tr>
                    <th style={{ width: 28 }}>
                      <input
                        type="checkbox"
                        checked={allSelected}
                        onChange={toggleSelectAll}
                        aria-label="select all"
                      />
                    </th>
                    <th
                      onClick={() => handleSort("name")}
                      style={{ cursor: "pointer" }}
                    >
                      ALPHA ID
                    </th>
                    <th>FAMILY</th>
                    <th>UNIVERSE</th>
                    <th
                      onClick={() => handleSort("stage")}
                      style={{ cursor: "pointer" }}
                    >
                      STAGE
                    </th>
                    <th
                      className="num"
                      onClick={() => handleSort("ic")}
                      style={{ cursor: "pointer" }}
                    >
                      IC
                    </th>
                    <th
                      className="num"
                      onClick={() => handleSort("ir")}
                      style={{ cursor: "pointer" }}
                    >
                      IR
                    </th>
                    <th
                      className="num"
                      onClick={() => handleSort("resid_ic")}
                      style={{ cursor: "pointer" }}
                    >
                      RESID IC
                    </th>
                    <th
                      className="num"
                      onClick={() => handleSort("mdd")}
                      style={{ cursor: "pointer" }}
                    >
                      MAX DD
                    </th>
                    <th>DECAY</th>
                    <th>QUINTILES</th>
                    <th
                      onClick={() => handleSort("created")}
                      style={{ cursor: "pointer", whiteSpace: "nowrap" }}
                    >
                      CREATED
                    </th>
                    <th style={{ width: 60 }}></th>
                  </tr>
                </thead>
                <tbody>
                  {filtered.length === 0 ? (
                    <tr>
                      <td colSpan={13}>
                        <div style={{ padding: 24 }}>
                          <EmptyState
                            message={
                              alphas.length === 0
                                ? "No alphas in pool yet. Run a mining campaign to discover candidates."
                                : "No alphas match the current filters."
                            }
                            action={
                              alphas.length === 0
                                ? {
                                    label: "+ New campaign",
                                    onClick: () => {
                                      setLauncherTrigger((n) => n + 1);
                                      setActiveTab(ALPHA_POOL_TAB_ID.CAMPAIGNS);
                                    },
                                  }
                                : undefined
                            }
                          />
                        </div>
                      </td>
                    </tr>
                  ) : visibleRows.map((a) => {
                    const rowKey = alphaRowKey(a);
                    const stage = toStage(a);
                    const isSelected = selectedAlpha && alphaRowKey(selectedAlpha) === rowKey;
                    const isChecked = selectedSet.has(rowKey);
                    const mdd = getOosMaxDd(a);
                    const decay = getDecay(a);
                    const quintiles = getQuintiles(a);
                    const failureDetail = getFailureDetail(a);
                    const displayAlphaId = a.alpha_id || a.id || a.variant_id || a.name || "(unnamed)";
                    const displayAlphaName =
                      a.name && a.name !== displayAlphaId ? a.name : null;
                    const family = getFamily(a);
                    const showFailureDetail =
                      stage === "rejected" && failureDetail && !hasHeadlineMetrics(a);
                    const familyLabel = getFamily(a);
                    return (
                      <tr
                        key={rowKey}
                        className={`body-row ${isSelected ? "selected" : ""}`}
                        onClick={() => handleRowClick(a)}
                      >
                        <td onClick={(e) => e.stopPropagation()}>
                          <input
                            type="checkbox"
                            checked={isChecked}
                            onChange={() => toggleSelect(rowKey)}
                            aria-label={`select ${a.name || a.id}`}
                          />
                        </td>
                        <td>
                          <div
                            className="row gap-6"
                            style={{ alignItems: "center" }}
                          >
                            <span
                              data-testid="alpha-id-cell"
                              style={{ fontFamily: "var(--mono)", fontWeight: 600, fontSize: 12.5 }}
                            >
                              {displayAlphaId}
                            </span>
                            {a.fresh === true && (
                              <Tag
                                data-testid="alpha-fresh-badge"
                                color="accent"
                                style={{ fontSize: 10 }}
                              >
                                new
                              </Tag>
                            )}
                          </div>
                          <div className="muted" style={{ fontSize: 11 }}>
                            {displayAlphaName || family || "—"}
                          </div>
                          {displayAlphaName && family && (
                            <div className="muted" style={{ fontSize: 10 }}>
                              {family}
                            </div>
                          )}
                          {getCampaign(a) && (
                            <div className="muted" style={{ fontSize: 10, fontFamily: "var(--mono)", marginTop: 2 }}>
                              {getCampaign(a)}
                            </div>
                          )}
                          {showFailureDetail && (
                            <div
                              className="status-error"
                              data-testid="alpha-failure-detail"
                              title={failureDetail}
                              style={{ fontSize: 10, marginTop: 4, maxWidth: 340 }}
                            >
                              {failureDetail}
                            </div>
                          )}
                        </td>
                        <td>
                          {familyLabel
                            ? <Chip tone="violet">{familyLabel}</Chip>
                            : <span className="muted" style={{ fontSize: 11 }}>—</span>
                          }
                        </td>
                        <td>
                          {a.universe
                            ? <Tag>{a.universe}</Tag>
                            : <span className="muted" style={{ fontSize: 11 }}>—</span>
                          }
                        </td>
                        <td style={{ whiteSpace: "nowrap" }}>
                          <StatusPill status={stage} size="sm" />
                          {stage === "evaluating" && a.timed_out === true && (
                            <span
                              title="Analysis timed out"
                              aria-label="analysis timed out"
                              style={{ marginLeft: 6 }}
                            >
                              ⚠
                            </span>
                          )}
                        </td>
                        <td className="num">{fmt(getIc(a), 3)}</td>
                        <td className="num">{fmt(getPeakIr(a), 2)}</td>
                        <td className="num">{fmt(getResidIc(a), 3)}</td>
                        <td className="num down">
                          {mdd != null ? fmtPct(mdd, 1) : "—"}
                        </td>
                        <td className="mono" style={{ fontSize: 11 }}>
                          {decay != null ? String(decay) : "—"}
                        </td>
                        <td style={{ width: 100 }}>
                          {quintiles ? (
                            <QuintileBars values={quintiles} />
                          ) : (
                            <span
                              className="muted mono"
                              style={{ fontSize: 10 }}
                            >
                              —
                            </span>
                          )}
                        </td>
                        <td
                          className="mono"
                          style={{ fontSize: 11, whiteSpace: "nowrap" }}
                        >
                          {getCreatedAt(a) ?? "—"}
                        </td>
                        <td onClick={(e) => e.stopPropagation()}>
                          <Button
                            size="sm"
                            variant="ghost"
                            aria-label={`View details for ${a.id || a.variant_id || "alpha"}`}
                            onClick={() => handleRowClick(a)}
                          >
                            →
                          </Button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
          </div>
          {hiddenRowCount > 0 && (
            <div className="row mt-12" style={{ justifyContent: "center" }}>
              <Button
                size="sm"
                variant="ghost"
                onClick={() =>
                  setVisibleRowLimit((prev) =>
                    Math.min(filtered.length, prev + TABLE_ROWS_INCREMENT)
                  )
                }
              >
                Show {Math.min(TABLE_ROWS_INCREMENT, hiddenRowCount)} more of {filtered.length}
              </Button>
            </div>
          )}

          {data?.page?.next_cursor && (
            <div className="row mt-12" style={{ justifyContent: "center" }}>
              <Button
                size="sm"
                variant="ghost"
                disabled={loadingMore}
                onClick={loadMoreAlphas}
              >
                {loadingMore ? "Loading…" : "Load more"}
              </Button>
            </div>
          )}

          {/* Bulk action footer */}
          {selectedSet.size > 0 && (
            <div
              className="mt-12"
              style={{
                display: "flex",
                alignItems: "center",
                gap: 8,
                padding: "8px 12px",
                border: "1px solid var(--line)",
                borderRadius: 4,
                background: "var(--bg-1)",
              }}
            >
              <span className="mono" style={{ fontSize: 12 }}>
                {selectedSet.size} selected
              </span>
              <div className="grow" />
              <Button variant="ghost" size="sm" onClick={clearSelection}>
                Clear
              </Button>
              <div className="mcp-action-note" role="note">
                Manage selected alphas through MCP.
              </div>
            </div>
          )}
          {reanalyzeMsg && (
            <div
              className="mono mt-8"
              role="status"
              style={{ fontSize: 12, color: "var(--ink-2)" }}
            >
              {reanalyzeMsg}
            </div>
          )}
          </>
          )}
        </div>
      )}

      {/* Ideas tab: hidden for now — TODO: future work
      {activeTab === "ideas" && (
        <div className="mt-16">
          <EmptyState message="No ideas yet. Unmined hypotheses will appear here once generated." />
        </div>
      )}
      */}

      {activeTab === ALPHA_POOL_TAB_ID.CAMPAIGNS && (
        <div className="mt-16">
          <AlphaMiningView
            setActiveView={setActiveView}
            launcherTrigger={launcherTrigger}
            active={active}
            initialWorldviewId={selectedWorldviewId || worldviewFromUrl}
          />
        </div>
      )}

      {selectedAlpha && (
        <AlphaDetailDrawer
          alpha={selectedAlpha}
          onClose={closeDrawer}
          extraMetrics={
            metricsCache[
              alphaTimeseriesCacheKey(
                alphaTimeseriesSlug(selectedAlpha),
                tsStride,
                selectedAlpha.worldview_id || selectedWorldviewId,
              )
            ] || {}
          }
          loadingMetrics={
            !!metricsLoading[
              alphaTimeseriesCacheKey(
                alphaTimeseriesSlug(selectedAlpha),
                tsStride,
                selectedAlpha.worldview_id || selectedWorldviewId,
              )
            ]
          }
          timeseriesError={
            metricsError[
              alphaTimeseriesCacheKey(
                alphaTimeseriesSlug(selectedAlpha),
                tsStride,
                selectedAlpha.worldview_id || selectedWorldviewId,
              )
            ] || null
          }
          tsStride={tsStride}
          setTsStride={setTsStride}
          onBulkAction={bulkUpdateStatus}
          onOpenCampaign={openCampaign}
          selectedWorldviewId={selectedWorldviewId}
          onRefresh={() => load(selectedWorldviewId)}
        />
      )}
    </div>
  );
}

// ---------- Alpha detail drawer ----------
function AlphaDetailDrawer({
  alpha,
  onClose,
  extraMetrics = {},
  loadingMetrics = false,
  timeseriesError = null,
  tsStride = 168,
  setTsStride = () => {},
  onBulkAction = () => {},
  onOpenCampaign = () => {},
  selectedWorldviewId = null,
  onRefresh = () => {},
}) {
  // ESC to close
  useEffect(() => {
    function onKey(e) {
      if (e.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const [reEvalPending, setReEvalPending] = useState(false);
  const [reEvalError, setReEvalError] = useState(null);

  // Correlation panel state
  const [corrRows, setCorrRows] = useState(null); // null = not yet fetched
  const [corrLoading, setCorrLoading] = useState(false);
  const [corrError, setCorrError] = useState(null);
  const [corrSkipCount, setCorrSkipCount] = useState(0);
  const [worldviewDetail, setWorldviewDetail] = useState(null);

  // Defensive unmount guard: the drawer can be closed (unmounted) while a
  // reanalyze request is in flight. Mirror the file's loadGenRef pattern by
  // gating every post-await setState so we never write to a dead component.
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const reEvalIdentity =
    alpha?.alpha_id || alpha?.id || alpha?.slug || alpha?.name;

  // Clear any stale re-evaluate error when the drawer switches to a new alpha.
  useEffect(() => {
    setReEvalError(null);
  }, [reEvalIdentity]);

  // Single derived identity so the correlation effect fires once per drawer
  // open, not once per identity field that happens to change together.
  const corrAlphaId = alpha?.alpha_id || alpha?.id || alpha?.slug || null;

  // Fetch correlation data on drawer open (when alphaId + worldviewId are known).
  useEffect(() => {
    if (!corrAlphaId || !selectedWorldviewId) return;
    let cancelled = false;
    setCorrRows(null);
    setCorrError(null);
    setCorrSkipCount(0);
    setCorrLoading(true);
    fetchAlphaCorrelations(corrAlphaId, selectedWorldviewId)
      .then((data) => {
        if (cancelled) return;
        setCorrRows(data.correlations || []);
        setCorrSkipCount(data.skip_count || 0);
      })
      .catch((err) => {
        if (cancelled) return;
        setCorrError(err?.message || String(err));
        setCorrRows([]);
      })
      .finally(() => {
        if (!cancelled) setCorrLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [corrAlphaId, selectedWorldviewId]);

  useEffect(() => {
    if (!selectedWorldviewId) {
      setWorldviewDetail(null);
      return undefined;
    }
    let cancelled = false;
    fetchWorldviewDetail(selectedWorldviewId)
      .then((detail) => {
        if (!cancelled) setWorldviewDetail(detail || null);
      })
      .catch(() => {
        if (!cancelled) setWorldviewDetail(null);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedWorldviewId]);

  async function handleReEvaluate() {
    const slug = reEvalIdentity;
    if (!slug || !selectedWorldviewId) return;
    setReEvalPending(true);
    setReEvalError(null);
    try {
      await reanalyzeAlphas([slug], selectedWorldviewId);
      if (mountedRef.current) onRefresh();
    } catch (err) {
      if (mountedRef.current) {
        setReEvalError("Alpha refresh failed: " + (err?.message || String(err)));
      }
    } finally {
      if (mountedRef.current) setReEvalPending(false);
    }
  }

  const stage = toStage(alpha);
  const family = getFamily(alpha);
  const campaign = getCampaign(alpha);
  const ic = getIc(alpha);
  const ir = getPeakIr(alpha);
  const residIc = getResidIc(alpha);
  const oosIc = getOosIc(alpha);
  const oosMaxDd = getOosMaxDd(alpha);
  const profitFactor = getProfitFactor(alpha);
  const horizon = getPeakHorizon(alpha);
  const decay = getDecay(alpha);
  const alphaIdentity = alpha.alpha_id || alpha.id || alpha.slug || null;
  const proposalDetail = buildAlphaProposalDetail(alpha);

  const isPeriod =
    worldviewDetail?.is_period ??
    alpha.is_period ??
    alpha.metrics?.is_period ??
    alpha.backtest_metrics?.is_period ??
    null;
  const oosPeriod =
    worldviewDetail?.oos_period ??
    alpha.oos_period ??
    alpha.metrics?.oos_period ??
    alpha.metrics?.validation_period ??
    alpha.backtest_metrics?.oos_period ??
    null;
  const oosFrac = oosFractionFromPeriods(isPeriod, oosPeriod) ?? 0.3;
  const testPeriodLabel = periodLabel(oosPeriod);

  // Extract series for the metric grid. The /alpha/<slug>/timeseries endpoint
  // ships heterogeneous shapes; we defensively map common keys.
  const series = useMemo(() => {
    const m = { ...(alpha.metrics || {}), ...extraMetrics };
    function asArray(v) {
      if (!v) return [];
      if (Array.isArray(v)) {
        return v
          .map((p) => {
            if (typeof p === "number") return p;
            if (p && typeof p === "object") return p.v ?? p.value ?? p.y ?? null;
            return null;
          })
          .filter((x) => x != null && Number.isFinite(x));
      }
      return [];
    }
    return {
      rolling_ic: asArray(m.rolling_ic),
      cum_ic: asArray(m.cum_ic),
      ic_by_horizon: asArray(m.ic_by_horizon),
      ls_equity: asArray(m.ls_equity),
      ls_drawdown: asArray(m.ls_drawdown),
      signal_autocorr: asArray(m.signal_autocorr),
      turnover: asArray(m.turnover),
      coverage: asArray(m.coverage),
      quintile: getQuintiles({ ...alpha, metrics: m }),
    };
  }, [alpha, extraMetrics]);

  const seriesMetrics = useMemo(
    () => buildIsOosSeriesMetrics(series, oosFrac),
    [series, oosFrac]
  );
  const symmetricRows = [
    {
      label: "IC",
      isValue: fmt(ic, 3),
      oosValue: fmt(oosIc, 3),
      note: horizon ? `peak horizon ${horizon}` : "peak rank correlation",
    },
    {
      label: "Rolling IC",
      isValue: fmt(seriesMetrics.isRollingIc, 3),
      oosValue: fmt(seriesMetrics.oosRollingIc, 3),
      note: "latest value in each window",
    },
    {
      label: "Cumulative IC",
      isValue: fmt(seriesMetrics.isCumIc, 3),
      oosValue: fmt(seriesMetrics.oosCumIc, 3),
      note: "rank consistency, not return",
    },
  ];

  const metricFootnote = [
    residIc != null ? `residual IC ${fmt(residIc, 3)}` : null,
    ir != null ? `IR ${fmt(ir, 2)}` : null,
  ]
    .filter(Boolean)
    .join(" · ");

  const lastIc = series.rolling_ic.length
    ? series.rolling_ic[series.rolling_ic.length - 1]
    : null;
  const lastCumIc = series.cum_ic.length
    ? series.cum_ic[series.cum_ic.length - 1]
    : null;
  const lastEq = series.ls_equity.length
    ? series.ls_equity[series.ls_equity.length - 1]
    : null;
  const lastDd = series.ls_drawdown.length
    ? series.ls_drawdown[series.ls_drawdown.length - 1]
    : null;
  const lastTurn = series.turnover.length
    ? series.turnover[series.turnover.length - 1]
    : null;
  const lastCov = series.coverage.length
    ? series.coverage[series.coverage.length - 1]
    : null;

  // correlationRows is driven by the corrRows state populated by the fetch effect above.

  return (
    <>
      <div className="drawer-backdrop" onClick={onClose} />
      <aside
        className="drawer"
        role="dialog"
        aria-label={alpha.name || alpha.id}
        data-testid="alpha-detail-drawer"
      >
        <header className="drawer-header">
          <div className="grow">
            <div className="row gap-8" style={{ marginBottom: 6 }}>
              <span className="kicker">Alpha{family ? ` · ${family}` : ""}</span>
              {campaign && (
                <span className="muted mono" style={{ fontSize: 11 }}>
                  campaign · {campaign}
                </span>
              )}
              {alpha.last_update && (
                <span className="muted mono" style={{ fontSize: 11 }}>
                  updated · {alpha.last_update}
                </span>
              )}
            </div>
            <div
              className="row gap-12"
              style={{ alignItems: "center", marginBottom: 8 }}
            >
              <h2
                className="mono"
                style={{
                  fontSize: 20,
                  fontWeight: 600,
                  letterSpacing: "-0.01em",
                }}
              >
                {alpha.name || alpha.id || "(unnamed)"}
              </h2>
              <StatusPill status={stage} size="lg" />
            </div>
            {alphaIdentity && alphaIdentity !== alpha.name && (
              <div className="muted mono" style={{ fontSize: 11, marginBottom: 8 }}>
                alpha_id · {alphaIdentity}
                {alpha.worldview_id ? ` · worldview · ${alpha.worldview_id}` : ""}
              </div>
            )}
            {alpha.description && alpha.description !== alpha.name && (
              <p
                style={{
                  fontSize: 13,
                  color: "var(--ink-2)",
                  lineHeight: 1.55,
                  maxWidth: 680,
                }}
              >
                {alpha.description}
              </p>
            )}
          </div>
          <div className="col gap-8" style={{ alignItems: "flex-end" }}>
            <button
              className="drawer-close"
              onClick={onClose}
              title="Close · Esc"
              aria-label="close"
            >
              ✕
            </button>
            <div className="row gap-6">
              {campaign && (
                <Button
                  size="sm"
                  variant="ghost"
                  data-testid="alpha-open-campaign-btn"
                  onClick={() => onOpenCampaign(campaign)}
                >
                  Open campaign
                </Button>
              )}
            </div>
            <div className="row gap-6">
              <div className="mcp-action-note" role="note">
                Manage alpha decisions through MCP.
              </div>
            </div>
          </div>
        </header>

        <div className="drawer-body">
          {proposalDetail && (
            <div className="mb-16">
              <HypothesisDetailPanel hypothesis={proposalDetail} />
            </div>
          )}

          {/* Key params chips */}
          {alpha.key_params &&
            Object.keys(alpha.key_params).length > 0 && (
              <div className="row gap-6 mb-12" style={{ flexWrap: "wrap" }}>
                {Object.entries(alpha.key_params).map(([k, v]) => (
                  <Tag key={k}>
                    {k}={String(v)}
                  </Tag>
                ))}
                {horizon && <Tag>horizon={horizon}</Tag>}
              </div>
            )}

          {/* Insample + Test KPI matrix */}
          <div className="mb-16">
            <table
              className="alpha-metric-matrix"
              data-testid="alpha-is-oos-matrix"
              aria-label="Alpha Insample and Test metrics"
            >
              <thead>
                <tr>
                  <th>METRIC</th>
                  <th className="num">INSAMPLE</th>
                  <th className="num">TEST</th>
                  <th>CONTEXT</th>
                </tr>
              </thead>
              <tbody>
                {symmetricRows.map((row) => (
                  <tr key={row.label}>
                    <th>
                      <MetricLabel label={row.label} />
                    </th>
                    <td className="num mono">{row.isValue}</td>
                    <td className="num mono">{row.oosValue}</td>
                    <td className="muted">{row.note}</td>
                  </tr>
                ))}
                <tr>
                  <th>
                    <MetricLabel label="Max drawdown" />
                  </th>
                  <td className="num mono">
                    {lastDd != null ? fmtSignedPct(lastDd * 100, 2) : "—"}
                  </td>
                  <td className="num mono">
                    {oosMaxDd != null ? fmtSignedPct(oosMaxDd, 2) : "—"}
                  </td>
                  <td className="muted">
                    {decay != null ? `decay ${decay}` : "available when evaluated"}
                  </td>
                </tr>
                <tr>
                  <th>
                    <MetricLabel label="Backtest Profit Factor" />
                  </th>
                  <td className="num mono">—</td>
                  <td className="num mono">{fmt(profitFactor, 2)}</td>
                  <td className="muted">reported by validation backtest</td>
                </tr>
              </tbody>
            </table>
            {metricFootnote ? (
              <div className="alpha-metric-footnote">{metricFootnote}</div>
            ) : null}
          </div>

          {/* Metric grid header */}
          <div
            className="row"
            style={{
              justifyContent: "space-between",
              alignItems: "baseline",
              marginBottom: 10,
            }}
          >
            <div className="row gap-12">
              <Kicker>Metric Time Series</Kicker>
              <span className="muted mono" style={{ fontSize: 11 }}>
                {testPeriodLabel ? `Test shaded · ${testPeriodLabel}` : "Test shaded"}
              </span>
            </div>
            <div className="row gap-8">
              <span
                className="muted mono"
                style={{
                  fontSize: 10,
                  letterSpacing: "0.12em",
                  textTransform: "uppercase",
                }}
              >
                Resolution
              </span>
              <div className="seg">
                {[
                  { value: 168, label: "Weekly" },
                  { value: 24, label: "Daily" },
                  { value: 1, label: "Hourly" },
                ].map((opt) => (
                  <button
                    key={opt.value}
                    type="button"
                    className={tsStride === opt.value ? "active" : ""}
                    onClick={() => setTsStride(opt.value)}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>
          </div>

          {loadingMetrics && (
            <div
              style={{
                textAlign: "center",
                padding: "12px 0",
                color: "var(--ink-3)",
                fontFamily: "var(--mono)",
                fontSize: 11,
                letterSpacing: "0.04em",
              }}
            >
              loading charts…
            </div>
          )}
          {!loadingMetrics && timeseriesError && (
            <div
              role="status"
              style={{
                marginBottom: 10,
                padding: "10px 12px",
                border: "1px solid color-mix(in srgb, var(--amber) 35%, var(--line))",
                borderRadius: 4,
                color: "var(--ink-2)",
                background: "color-mix(in srgb, var(--amber) 8%, transparent)",
                fontSize: 12,
              }}
            >
              Timeseries diagnostics are not available for {alphaIdentity || alpha.name || "this alpha"}.
              <span className="muted"> Recompute diagnostics for this worldview alpha to populate the charts.</span>
            </div>
          )}

          {/* 3x3 metric grid — AlphaMetricGrid merges pool metrics + timeseries cache */}
          <AlphaMetricGrid metrics={{ ...alpha.metrics, ...extraMetrics }} oosFraction={oosFrac} />

          {/* Correlation block */}
          <div className="mt-16">
            <div
              className="section-head"
              data-testid="corr-section-head"
            >
              <Kicker>Correlation vs existing Alpha Pool</Kicker>
              <span className="muted mono" style={{ fontSize: 11 }}>
                pairwise Spearman · signal scores
              </span>
            </div>
            <div className="card" style={{ padding: 0 }}>
              {corrLoading ? (
                <div
                  className="muted"
                  style={{ padding: 16, fontSize: 12 }}
                  data-testid="corr-loading"
                >
                  Loading correlations…
                </div>
              ) : corrError ? (
                <div
                  style={{
                    padding: 16,
                    fontSize: 12,
                    background: "color-mix(in srgb, var(--down) 12%, transparent)",
                    color: "var(--down)",
                    fontFamily: "var(--mono)",
                  }}
                  data-testid="corr-error"
                >
                  {corrError}
                </div>
              ) : !corrRows || corrRows.length === 0 ? (
                <div
                  className="muted"
                  style={{ padding: 16, fontSize: 12 }}
                  data-testid="corr-empty"
                >
                  No signal data available to compare. Run a backtest or
                  alpha-mining campaign to produce signal scores.
                  {corrSkipCount > 0 && (
                    <span style={{ display: "block", marginTop: 4 }}>
                      {corrSkipCount} pool alpha{corrSkipCount !== 1 ? "s" : ""}{" "}
                      skipped (no signal data).
                    </span>
                  )}
                </div>
              ) : (
                <>
                  <table className="tbl" data-testid="corr-table">
                    <thead>
                      <tr>
                        <th>ALPHA</th>
                        <th>FAMILY</th>
                        <th className="num">CORR</th>
                        <th></th>
                      </tr>
                    </thead>
                    <tbody>
                      {corrRows.map((r) => {
                        const isHigh = Math.abs(r.correlation) > 0.3;
                        return (
                          <tr
                            key={r.alpha_id}
                            className="body-row"
                            data-testid="corr-row"
                            data-high-corr={isHigh ? "true" : "false"}
                          >
                            <td
                              className="mono"
                              style={{ fontSize: 12 }}
                            >
                              {r.name || r.alpha_id}
                            </td>
                            <td>
                              <span
                                className="muted"
                                style={{ fontSize: 12 }}
                              >
                                {r.family || "—"}
                              </span>
                            </td>
                            <td className="num">
                              <b
                                style={
                                  isHigh
                                    ? {
                                        color: "var(--warn)",
                                      }
                                    : {}
                                }
                              >
                                {r.correlation >= 0 ? "+" : ""}
                                {r.correlation.toFixed(3)}
                              </b>
                            </td>
                            <td>
                              {isHigh && (
                                <span
                                  style={{
                                    fontSize: 10,
                                    padding: "2px 6px",
                                    borderRadius: "var(--r-xs)",
                                    background:
                                      "color-mix(in srgb, var(--warn) 12%, transparent)",
                                    color: "var(--warn)",
                                    whiteSpace: "nowrap",
                                  }}
                                  data-testid="corr-warn-badge"
                                >
                                  redundant
                                </span>
                              )}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                  {corrSkipCount > 0 && (
                    <div
                      className="muted"
                      style={{
                        padding: "6px 12px",
                        fontSize: 11,
                        borderTop: "1px solid var(--line)",
                      }}
                    >
                      {corrSkipCount} pool alpha{corrSkipCount !== 1 ? "s" : ""}{" "}
                      skipped (no signal data).
                    </div>
                  )}
                </>
              )}
            </div>
          </div>
        </div>
      </aside>
    </>
  );
}

// ---------- Metric panel (mini chart card used inside the drawer) ----------
function MetricPanel({
  title,
  last,
  lastTone,
  lastMuted,
  data,
  color,
}) {
  const toneColor =
    lastTone === "up"
      ? "var(--up)"
      : lastTone === "down"
      ? "var(--down)"
      : "var(--ink)";
  const hasData = Array.isArray(data) && data.length >= 2;
  return (
    <div className="metric-panel">
      <div className="head">
        <Kicker>{title}</Kicker>
        <span
          className={`last ${lastMuted ? "muted" : ""}`}
          style={{ color: lastMuted ? undefined : toneColor, fontSize: 13 }}
        >
          {last}
        </span>
      </div>
      {hasData ? (
        <SparkLine
          data={data}
          width={220}
          height={70}
          color={color || "var(--accent)"}
        />
      ) : (
        <div
          className="muted mono"
          style={{
            fontSize: 10,
            textAlign: "center",
            padding: "20px 0",
            opacity: 0.7,
          }}
        >
          — no data —
        </div>
      )}
    </div>
  );
}
