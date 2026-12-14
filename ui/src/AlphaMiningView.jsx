import React, { useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import {
  clearQueuedCampaigns,
  deleteCampaign,
  fetchAlphas,
  fetchAutoresearchJob,
  fetchCampaignDetail,
  fetchCampaignHypotheses,
  fetchResearch,
  researchStreamUrl,
  resumeCampaign,
  stopCampaign,
} from "./api";
import WorldviewChip from "./WorldviewChip";
import AlphaMiningLauncher from "./AlphaMiningLauncher";
import { CampaignList, CampaignTree, HypothesisDetailPanel, LoopProgressView } from "./components/sections/mining";
import { Button } from "./components/atoms";
import {
  EmptyState,
  ErrorState,
  LoadingState,
} from "./components/molecules";
import { URL_PARAM, buildCampaignSearch } from "./viewUrlParams";
import {
  ACTIVE_ALPHA_STATUSES,
  CAMPAIGN_STATUS,
  TERMINAL_CAMPAIGN_STATUSES,
} from "./utils/statuses";

// ---------- Campaign data ----------

// StatusPill accepts a fixed enum; normalize raw registry statuses
// (see tasks/research-campaigns.json) onto that vocabulary.
const STATUS_MAP = {
  running: "running",
  completed: "complete",
  cancelled: "cancelled",
  canceled: "cancelled",
  not_started: "queued",
  abandoned: "archived",
  interrupted: "interrupted",
  stopped: "stopped",
  // Alpha-mining verdicts emitted by the agent-worker campaign flow.
  // mapStatus lowercases input before lookup so these lowercase keys match
  // uppercase verdicts like PROMISING / REJECT_IS.
  promising: "promising",
  rejected: "rejected",
  reject_is: "rejected",
  reject_oos: "rejected",
  reject_no_metrics: "rejected",
  eval_fail: "failed",
  reject_incomplete: "rejected",
  alpha_accepted: "accepted",
};
const ALLOWED_STATUSES = new Set([
  "live",
  "dry-run",
  "draft",
  "paused",
  "archived",
  "queued",
  "training",
  "in_progress",
  "running",
  "complete",
  "deployed",
  "failed",
  "cancelled",
  "evaluating",
  "accepted",
  "rejected",
  "deprecated",
  "promising",
  "interrupted",
  "stopped",
]);

const WRAP_TEXT = {
  minWidth: 0,
  overflowWrap: "anywhere",
  wordBreak: "break-word",
};

const META_GRID_STYLE = {
  display: "grid",
  gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))",
  gap: "10px 16px",
  fontFamily: "var(--mono)",
  fontSize: 12,
  minWidth: 0,
};

const META_VALUE_STYLE = {
  color: "var(--ink)",
  lineHeight: 1.35,
  ...WRAP_TEXT,
};

const CAMPAIGN_META_LABELS = {
  family: "Family",
  mode: "Mode",
  insample: "Insample",
  test: "Test",
  "max loops": "Max loops",
  universe: "Universe",
  status: "Status",
  loops: "Loops",
  "loop status": "Loop status",
  alphas: "Alphas",
  frozen: "Frozen",
  "test admission": "Test admission",
  accepted: "Accepted",
  started: "Started",
};

const CAMPAIGN_META_VALUES = {
  in_progress: "In progress",
  waiting_for_first_loop: "Preparing first loop",
  waiting_for_is_metrics: "Computing Alpha...",
  running: "Running",
  queued: "Queued",
  complete: "Done",
  completed: "Done",
  failed: "Failed",
  interrupted: "Interrupted",
  stopped: "Stopped",
};

function displayCampaignMetaLabel(label) {
  return CAMPAIGN_META_LABELS[label] || label;
}

function displayCampaignMetaValue(value) {
  if (value === null || value === undefined || value === "") return "—";
  const raw = String(value);
  return CAMPAIGN_META_VALUES[raw] || raw;
}

const CAMPAIGN_DETAIL_CACHE_MAX = 64;
const CAMPAIGN_PREFETCH_LIMIT = 8;
const BACKGROUND_DETAIL_TIMEOUT_MS = 12_000;
const CAMPAIGN_LIST_TIMEOUT_MS = 30_000;
const campaignDetailCache = new Map();
const campaignDetailInflight = new Map();

function isRivusTimeoutError(err) {
  return String(err?.message || err || "").includes("Rivus request timed out");
}

function getCachedCampaignDetail(campaignId) {
  return campaignDetailCache.get(campaignId)?.data ?? null;
}

function rememberCampaignDetail(campaignId, data) {
  if (!campaignId || !data) return data;
  campaignDetailCache.delete(campaignId);
  campaignDetailCache.set(campaignId, { data, fetchedAt: Date.now() });
  while (campaignDetailCache.size > CAMPAIGN_DETAIL_CACHE_MAX) {
    const oldestKey = campaignDetailCache.keys().next().value;
    campaignDetailCache.delete(oldestKey);
  }
  return data;
}

function fetchCachedCampaignDetail(
  campaignId,
  { force = false, priority = "normal" } = {}
) {
  if (!force) {
    const cached = getCachedCampaignDetail(campaignId);
    if (cached) return Promise.resolve(cached);
  }
  if (campaignDetailInflight.has(campaignId)) {
    return campaignDetailInflight.get(campaignId);
  }
  const request = fetchCampaignDetail(campaignId, {
    priority,
    timeoutMs: priority === "background" ? BACKGROUND_DETAIL_TIMEOUT_MS : undefined,
  })
    .then((data) => rememberCampaignDetail(campaignId, data))
    .finally(() => {
      campaignDetailInflight.delete(campaignId);
    });
  campaignDetailInflight.set(campaignId, request);
  return request;
}

function prefetchCampaignDetails(campaigns) {
  const ids = [];
  for (const campaign of campaigns) {
    const campaignId = campaign?.id;
    if (!campaignId) continue;
    if (getCachedCampaignDetail(campaignId)) continue;
    ids.push(campaignId);
    if (ids.length >= CAMPAIGN_PREFETCH_LIMIT) break;
  }
  for (const campaignId of ids) {
    fetchCachedCampaignDetail(campaignId, { priority: "background" }).catch(() => {});
  }
}

export function __clearAlphaMiningDetailCacheForTests() {
  campaignDetailCache.clear();
  campaignDetailInflight.clear();
}

function mapStatus(raw) {
  if (!raw) return "in_progress";
  const lower = String(raw).toLowerCase();
  const mapped = STATUS_MAP[lower] ?? lower;
  return ALLOWED_STATUSES.has(mapped) ? mapped : "in_progress";
}

// Resolve an alpha node's pill status from its verdict, reconciled against the
// parent campaign. mapStatus fails open: a missing or unrecognized verdict
// becomes "in_progress". That is correct while the campaign runs, but once the
// campaign is terminal the alpha's evaluation ended with the campaign — render
// the campaign's terminal status instead of a permanently spinning
// IN PROGRESS (spec 018). Real verdicts (accepted/rejected/…) always win.
// The ACTIVE_ALPHA_STATUSES / TERMINAL_CAMPAIGN_STATUSES groupings live in
// utils/statuses.js so other campaign surfaces share one copy.
function alphaNodeStatus(verdict, campaignStatus) {
  const mapped = mapStatus(verdict);
  if (
    ACTIVE_ALPHA_STATUSES.has(mapped) &&
    TERMINAL_CAMPAIGN_STATUSES.has(campaignStatus)
  ) {
    return campaignStatus;
  }
  return mapped;
}

function isActiveCampaignStatus(status) {
  return (
    status === CAMPAIGN_STATUS.RUNNING || status === CAMPAIGN_STATUS.IN_PROGRESS
  );
}

function isFrozenCandidate(verdict) {
  return String(verdict || "").toUpperCase() === "PROMISING";
}

// Verdicts that count as "accepted" follow the server's admission policy, stamped
// on the detail payload as `accepting_verdicts`: OOS-admission campaigns accept only
// ALPHA_ACCEPTED, while IS-only campaigns also accept PROMISING (the terminal admitted
// state when there is no OOS gate). Deriving the set from the payload keeps the client
// in exact lockstep with the server with zero duplicated policy logic.
function acceptingVerdictSet(detail = {}) {
  const raw = detail?.accepting_verdicts;
  // Boundary condition: only an older server during a rolling deploy omits this field.
  // Count ALPHA_ACCEPTED only — the strict subset of any real policy, identical to
  // pre-change behavior, so the count is never inflated. No other fallback paths.
  if (!Array.isArray(raw)) return new Set(["ALPHA_ACCEPTED"]);
  return new Set(raw.map((v) => String(v || "").toUpperCase()));
}

function isAcceptedCandidate(verdict, acceptingVerdicts) {
  return acceptingVerdicts.has(String(verdict || "").toUpperCase());
}

function mapCampaignStatus(rawStatus, error = "") {
  const status = mapStatus(rawStatus);
  if (isActiveCampaignStatus(status) && String(error || "").trim()) {
    return CAMPAIGN_STATUS.INTERRUPTED;
  }
  return status;
}

// Format an ISO timestamp as YYYY-MM-DD HH:MM:SS UTC; fall back to the raw string.
function formatStarted(value) {
  if (!value) return "—";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  const yyyy = d.getUTCFullYear();
  const mm = String(d.getUTCMonth() + 1).padStart(2, "0");
  const dd = String(d.getUTCDate()).padStart(2, "0");
  const hh = String(d.getUTCHours()).padStart(2, "0");
  const min = String(d.getUTCMinutes()).padStart(2, "0");
  const sec = String(d.getUTCSeconds()).padStart(2, "0");
  return `${yyyy}-${mm}-${dd} ${hh}:${min}:${sec} UTC`;
}

// Build the hypothesis-column blurb from the registry shape. The registry
// stores `strategy_families_explored` as an integer count, so render a
// human-readable summary; fall back to free-form description fields.
function buildHypothesisLabel(c) {
  if (c.hypothesis) return c.hypothesis;
  if (c.hyp) return c.hyp;
  if (c.description) return c.description;
  const families = c.strategy_families_explored;
  if (typeof families === "number") {
    return families === 1
      ? "1 strategy family explored"
      : `${families} strategy families explored`;
  }
  if (typeof families === "string" && families.trim()) return families;
  return c.id || "";
}

const DESCRIPTION_TRUNCATE_CHARS = 280;

/**
 * Renders a campaign description with word-boundary truncation and a
 * keyboard-accessible "Show full brief" / "Collapse" toggle.
 *
 * @param {{ description: string, style?: object }} props
 */
function DescriptionWithToggle({ description, style }) {
  const [expanded, setExpanded] = useState(false);

  if (!description) return null;

  const needsTruncation = description.length > DESCRIPTION_TRUNCATE_CHARS;

  let displayed = description;
  if (needsTruncation && !expanded) {
    // Slice at the last word boundary before/at the limit so no word is cut.
    const slice = description.slice(0, DESCRIPTION_TRUNCATE_CHARS);
    const lastSpace = slice.lastIndexOf(" ");
    // No-space fallback: a single token longer than the limit has no word
    // boundary to break on, so we hard-cut at exactly DESCRIPTION_TRUNCATE_CHARS.
    displayed = (lastSpace > 0 ? slice.slice(0, lastSpace) : slice) + "…";
  }

  return (
    <div style={style}>
      <span data-testid="campaign-description-text">{displayed}</span>
      {needsTruncation && (
        <button
          type="button"
          data-testid="campaign-description-toggle"
          onClick={() => setExpanded((prev) => !prev)}
          style={{
            display: "block",
            marginTop: 6,
            background: "none",
            border: "none",
            padding: 0,
            cursor: "pointer",
            fontSize: 11,
            fontFamily: "var(--mono)",
            color: "var(--accent)",
            textDecoration: "underline",
            textDecorationStyle: "dotted",
          }}
        >
          {expanded ? "Collapse" : "Show full brief"}
        </button>
      )}
    </div>
  );
}

// Detail strip rendered above the hypothesis tree once a campaign is
// selected. Surfaces the same fields the campaign list shows (status,
// owner, started, counts, hypothesis label) so the user gets immediate
// visual confirmation that the selection took effect — previously the
// body collapsed to just the tree (or an empty state) and made the page
// feel inert when the tree was loading or empty.
function CampaignDetailHeader({
  campaign,
  onResume,
  resumeError,
  resuming,
  onStop,
  stopError,
  stopping,
  onDelete,
  deleteError,
  deleting,
}) {
  if (!campaign) return null;
  const initialContext = campaign.initialContext || {};
  const universe = Array.isArray(initialContext.universe) ? initialContext.universe : [];
  const contextFields = [
    ["family", initialContext.alpha_family],
    ["mode", initialContext.mode],
    ["insample", [initialContext.is_start, initialContext.is_end].filter(Boolean).join(" to ")],
    ["test", [initialContext.oos_start, initialContext.oos_end].filter(Boolean).join(" to ")],
    ["max loops", initialContext.max_loops],
    ["universe", initialContext.universe_count ?? (universe.length || null)],
  ].filter(([, value]) => value !== null && value !== undefined && value !== "");
  const fields = [
    ["status", campaign.status],
    [
      "loops",
      campaign.loopSummary
        ? `${campaign.loopSummary.current_loop || 0} / ${
            campaign.loopSummary.max_loops || campaign.maxLoops || "—"
          }`
        : campaign.maxLoops
        ? `0 / ${campaign.maxLoops}`
        : "—",
    ],
    ["loop status", campaign.loopSummary?.loop_status],
    ["alphas", campaign.alphas],
    ["frozen", campaign.frozen],
    [
      "test admission",
      campaign.frozen > 0
        ? `${campaign.frozen} pending`
        : campaign.accepted > 0
        ? `${campaign.accepted} accepted`
        : null,
    ],
    ["accepted", campaign.accepted],
    ["started", campaign.started],
  ].filter(([, value]) => value !== null && value !== undefined && value !== "");
  // Failed / interrupted / stopped campaigns can be respawned from their
  // persisted session_dir via POST /api/research/campaigns/{id}/resume.
  // These are the UI-normalized status values (see utils/statuses.js).
  const canResume =
    typeof onResume === "function" &&
    (campaign.status === CAMPAIGN_STATUS.FAILED ||
      campaign.status === CAMPAIGN_STATUS.INTERRUPTED ||
      campaign.status === CAMPAIGN_STATUS.STOPPED);
  // Running campaigns can be stopped. Terminal campaigns (including "stopped")
  // can be deleted.
  const canStop =
    typeof onStop === "function" && isActiveCampaignStatus(campaign.status);
  const canDelete =
    typeof onDelete === "function" &&
    TERMINAL_CAMPAIGN_STATUSES.has(campaign.status);
  // The controls disable as a group while an action runs, so a second action
  // cannot be started on top of the first (review on #6: Resume and Delete
  // both render on a failed campaign and would otherwise race). Because a new
  // action also clears every stale error (see clearLifecycleErrors), the first
  // non-null error here is always the current one.
  const lifecycleBusy = Boolean(resuming || stopping || deleting);
  const lifecycleFailure = resumeError || stopError || deleteError || null;
  const lifecycleErrorText = lifecycleFailure
    ? lifecycleFailure.message || String(lifecycleFailure)
    : null;
  return (
    <div
      data-testid="alpha-mining-campaign-detail"
      style={{
        border: "1px solid var(--stroke-ghost)",
        borderRadius: 6,
        padding: 14,
        display: "flex",
        flexDirection: "column",
        gap: 10,
        background: "var(--bg-2)",
      }}
    >
      <div
        style={{
          fontFamily: "var(--mono)",
          fontSize: 11,
          color: "var(--ink-fade)",
          textTransform: "uppercase",
          letterSpacing: 1,
        }}
      >
        Campaign Detail
      </div>
      {campaign.hyp && (
        <DescriptionWithToggle
          description={campaign.hyp}
          style={{
            fontStyle: "italic",
            color: "var(--ink-dim)",
            fontSize: 13,
            lineHeight: 1.4,
          }}
        />
      )}
      {(initialContext.description || contextFields.length > 0) && (
        <div
          style={{
            borderTop: "1px solid var(--stroke-ghost)",
            paddingTop: 10,
            display: "flex",
            flexDirection: "column",
            gap: 8,
          }}
        >
          <div
            style={{
              fontFamily: "var(--mono)",
              fontSize: 10,
              color: "var(--ink-fade)",
              textTransform: "uppercase",
              letterSpacing: 1,
            }}
          >
            Research Brief
          </div>
          {initialContext.description && initialContext.description !== campaign.hyp && (
            <DescriptionWithToggle
              description={initialContext.description}
              style={{
                color: "var(--ink-dim)",
                fontSize: 13,
                lineHeight: 1.45,
                ...WRAP_TEXT,
              }}
            />
          )}
          {contextFields.length > 0 && (
            <div style={META_GRID_STYLE}>
              {contextFields.map(([label, value]) => (
                <div
                  key={label}
                  style={{ display: "flex", flexDirection: "column", gap: 2, minWidth: 0 }}
                >
                  <span
                    style={{
                      fontSize: 10,
                      color: "var(--ink-fade)",
                      textTransform: "uppercase",
                      letterSpacing: 1,
                    }}
                  >
                    {displayCampaignMetaLabel(label)}
                  </span>
                  <span style={META_VALUE_STYLE}>{displayCampaignMetaValue(value)}</span>
                </div>
              ))}
            </div>
          )}
          {universe.length > 0 && (
            <details style={{ fontFamily: "var(--mono)", fontSize: 11, color: "var(--ink-dim)" }}>
              <summary style={{ cursor: "pointer", color: "var(--ink-fade)" }}>
                Universe instruments
              </summary>
              <div style={{ marginTop: 6, display: "flex", flexWrap: "wrap", gap: 6 }}>
                {universe.map((inst) => (
                  <span key={inst} style={{ color: "var(--ink)", ...WRAP_TEXT }}>
                    {inst}
                  </span>
                ))}
              </div>
            </details>
          )}
        </div>
      )}
      <div style={META_GRID_STYLE}>
        {fields.map(([label, value]) => (
          <div key={label} style={{ display: "flex", flexDirection: "column", gap: 2, minWidth: 0 }}>
            <span
              style={{
                fontSize: 10,
                color: "var(--ink-fade)",
                textTransform: "uppercase",
                letterSpacing: 1,
              }}
            >
              {displayCampaignMetaLabel(label)}
            </span>
            <span style={META_VALUE_STYLE}>{displayCampaignMetaValue(value)}</span>
          </div>
        ))}
        {/* Worldview is already shown by the page-header WorldviewChip; the
            campaign-card popover was a redundant second control (removed
            per user request — see AlphaMiningView.test.jsx). */}
      </div>
      {(canResume || canStop || canDelete) && (
        <div
          data-testid="campaign-lifecycle-controls"
          style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}
        >
          {canResume && (
            <Button
              variant="primary"
              size="sm"
              data-testid="campaign-resume-btn"
              disabled={lifecycleBusy}
              onClick={onResume}
            >
              {resuming ? "Resuming…" : "Resume"}
            </Button>
          )}
          {canStop && (
            <Button
              size="sm"
              data-testid="campaign-stop-btn"
              disabled={lifecycleBusy}
              onClick={onStop}
            >
              {stopping ? "Stopping…" : "Stop"}
            </Button>
          )}
          {canDelete && (
            <Button
              variant="red-outline"
              size="sm"
              data-testid="campaign-delete-btn"
              disabled={lifecycleBusy}
              onClick={onDelete}
            >
              {deleting ? "Deleting…" : "Delete"}
            </Button>
          )}
        </div>
      )}
      {lifecycleErrorText ? (
        <div
          role="alert"
          data-testid="campaign-lifecycle-error"
          style={{
            border: "1px solid var(--red, #c44)",
            borderRadius: 6,
            padding: "10px 12px",
            background: "var(--bg-1)",
            color: "var(--ink)",
            fontFamily: "var(--mono)",
            fontSize: 12,
            lineHeight: 1.45,
            whiteSpace: "pre-wrap",
          }}
        >
          {lifecycleErrorText}
        </div>
      ) : null}
      {campaign.error ? (
        <div
          role="alert"
          data-testid="campaign-failure-error"
          style={{
            border: "1px solid var(--red, #c44)",
            borderRadius: 6,
            padding: "10px 12px",
            background: "var(--bg-1)",
            color: "var(--ink)",
            fontFamily: "var(--mono)",
            fontSize: 12,
            lineHeight: 1.45,
            whiteSpace: "pre-wrap",
          }}
        >
          {campaign.error}
        </div>
      ) : null}
    </div>
  );
}

// Normalise the /research response into the campaign card shape consumed
// by the CampaignList section component. The endpoint returns registry-backed
// campaign objects; malformed rows fail loudly instead of flowing into the UI
// as partial compatibility shapes.
function normaliseCampaigns(raw) {
  if (!raw) return [];
  const list = Array.isArray(raw) ? raw : raw.campaigns || raw.items || [];
  return list
    .map((c, i) => {
      if (!c || typeof c !== "object") {
        throw new Error(`Campaign row ${i} is not an object`);
      }
      if (!c.worldview_id) {
        throw new Error(`Campaign row ${c.id || c.campaign_id || i} is missing worldview_id`);
      }
      const error = c.error || c.failure_reason || "";
      return {
        id: c.id || c.campaign_id || `c${i}`,
        status: mapCampaignStatus(c.status, error),
        alphas: c.total_hypotheses_tested ?? c.alphas ?? c.alpha_count ?? 0,
        frozen: c.promising_count ?? c.frozen ?? 0,
        accepted: c.accepted ?? c.accepted_count ?? 0,
        maxLoops: c.max_loops ?? c.maxLoops ?? null,
        loopSummary: c.loop_summary ?? c.loopSummary ?? null,
        hyp: buildHypothesisLabel(c),
        error,
        worldview_id: c.worldview_id,
        started: formatStarted(c.started || c.started_at),
        owner: c.owner || "—",
      };
    })
    .filter(Boolean);
}

function mergeAutoresearchJob(campaign, job) {
  if (!campaign || !job) return campaign;
  const error = job.error || job.failure_reason || campaign.error || "";
  return {
    ...campaign,
    status: mapCampaignStatus(job.status || campaign.status, error),
    error,
  };
}

function campaignFromDetail(campaignId, job = {}, detail = {}) {
  const error = detail.error || detail.failure_reason || "";
  const hypotheses = Array.isArray(detail.hypotheses) ? detail.hypotheses : [];
  const acceptingVerdicts = acceptingVerdictSet(detail);
  return {
    id: campaignId,
    status: mapCampaignStatus(detail.status || job.status || "complete", error),
    alphas: hypotheses.length,
    frozen: hypotheses.filter((h) => isFrozenCandidate(h?.verdict)).length,
    accepted: hypotheses.filter((h) => isAcceptedCandidate(h?.verdict, acceptingVerdicts)).length,
    maxLoops: detail.max_loops ?? job.max_loops ?? null,
    loopSummary: detail.loop_summary ?? null,
    initialContext: detail.initial_context ?? job.initial_context ?? null,
    hyp: detail.initial_context?.description || job.description || "",
    error,
    worldview_id: detail.initial_context?.worldview_id || job.worldview_id || "",
    started: formatStarted(job.started_at || detail.started_at),
    owner: job.user_id || "—",
  };
}

function campaignPlaceholder(campaignId) {
  return {
    id: campaignId,
    status: "running",
    alphas: 0,
    frozen: 0,
    accepted: 0,
    maxLoops: null,
    loopSummary: null,
    hyp: "",
    error: "",
    worldview_id: "",
    started: "—",
    owner: "—",
  };
}

function formatAlphaMetric(value) {
  if (value === null || value === undefined || value === "") return "n/a";
  const numeric = Number(value);
  if (Number.isFinite(numeric)) return numeric.toFixed(6);
  return String(value);
}

function metricMapEntries(map) {
  if (!map || typeof map !== "object" || Array.isArray(map)) return [];
  return Object.entries(map)
    .filter(([, value]) => value !== null && value !== undefined && value !== "")
    .sort(([a], [b]) => Number(a) - Number(b));
}

function failureSummary(alpha) {
  if (alpha.notes) return alpha.notes;
  const status = String(alpha.status || "").toLowerCase();
  if (status.includes("reject_no_metrics")) {
    return "Compute job completed but returned no usable IC metrics.";
  }
  if (status.includes("rejected")) {
    const isIc = Number(alpha.ic);
    if (Number.isFinite(isIc)) {
      return `Rejected by Insample IC gate; peak IC ${formatAlphaMetric(alpha.ic)}. Test validation was not reached.`;
    }
    return "Rejected by the campaign gate.";
  }
  return null;
}

// Alpha audit detail rendered below the hypothesis tree. It keeps
// reproducibility fields for accepted alphas, but also surfaces failed alpha
// logic and IC outcomes for rejected campaign proposals.
function ReproduceBlock({ alpha, onBack, debug = false }) {
  if (!alpha) return null;
  const commit = alpha.code_commit
    ? String(alpha.code_commit).slice(0, 8)
    : null;
  const keyParams = alpha.key_params;
  const hasKeyParams =
    keyParams &&
    typeof keyParams === "object" &&
    !Array.isArray(keyParams) &&
    Object.keys(keyParams).length > 0;
  const failure = failureSummary(alpha);
  const family = [alpha.alpha_family_module, alpha.alpha_family_class]
    .filter(Boolean)
    .join(":");
  const metricRows = [
    ["job id", alpha.job_id],
    ["signal id", alpha.alpha_timeseries_id],
    ["peak ic", alpha.ic],
    ["peak ir", alpha.peak_ir],
    ["positive ic ratio", alpha.positive_ic_ratio],
    ["residual ic", alpha.residual_ic],
    ["status", alpha.status],
  ].filter(([, value]) => value !== null && value !== undefined && value !== "");
  const isHorizonRows = metricMapEntries(alpha.ic_by_horizon);
  const alphaLogic = alpha.alpha_logic && typeof alpha.alpha_logic === "object" ? alpha.alpha_logic : null;
  const execution = alpha.execution && typeof alpha.execution === "object" ? alpha.execution : null;
  const gate = alpha.gate && typeof alpha.gate === "object" ? alpha.gate : null;
  const timeline = Array.isArray(alpha.timeline) ? alpha.timeline : [];
  return (
    <div
      data-testid="alpha-mining-reproduce-block"
      style={{
        border: "1px solid var(--stroke-ghost)",
        borderRadius: 6,
        padding: 14,
        display: "flex",
        flexDirection: "column",
        gap: 10,
        background: "var(--bg-2)",
      }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        {onBack && (
          <button
            onClick={onBack}
            style={{
              background: "none",
              border: "none",
              cursor: "pointer",
              fontFamily: "var(--mono)",
              fontSize: 11,
              color: "var(--ink-fade)",
              padding: "0 4px 0 0",
            }}
          >
            ←
          </button>
        )}
        <div
          style={{
            fontFamily: "var(--mono)",
            fontSize: 11,
            color: "var(--ink-fade)",
            textTransform: "uppercase",
            letterSpacing: 1,
            flex: 1,
          }}
        >
          Alpha detail
        </div>
      </div>
      {alpha.title && (
        <div
          style={{
            fontFamily: "var(--mono)",
            fontWeight: 700,
            fontSize: 13,
            color: "var(--amber)",
          }}
        >
          {alpha.title}
        </div>
      )}
      {alpha.hypothesis && alpha.hypothesis !== "(no hypothesis)" && (
        <AlphaDetailSection label="Logic tried" text={alpha.hypothesis} accent />
      )}
      {alphaLogic && <AlphaLogicBlock logic={alphaLogic} />}
      {family && <AlphaDetailSection label="Alpha family" text={family} />}
      {failure && <AlphaDetailSection label="What failed" text={failure} />}
      {execution && <ExecutionBlock execution={execution} />}
      {gate && <GateBlock gate={gate} />}
      {metricRows.length > 0 && (
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          {metricRows.map(([label, value]) => (
            <div key={label} style={{ display: "flex", gap: 8, alignItems: "baseline" }}>
              <span
                style={{
                  fontFamily: "var(--mono)",
                  fontSize: 10,
                  color: "var(--ink-fade)",
                  textTransform: "uppercase",
                  letterSpacing: 1,
                  minWidth: 64,
                }}
              >
                {label}
              </span>
              <span
                style={{
                  fontFamily: "var(--mono)",
                  fontSize: 12,
                  color: "var(--ink)",
                  wordBreak: "break-all",
                }}
              >
                {typeof value === "number" ? formatAlphaMetric(value) : String(value)}
              </span>
            </div>
          ))}
        </div>
      )}
      {isHorizonRows.length > 0 && (
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          <div
            style={{
              fontFamily: "var(--mono)",
              fontSize: 10,
              color: "var(--ink-fade)",
              textTransform: "uppercase",
              letterSpacing: 1,
            }}
          >
            IC by horizon
          </div>
          <HorizonMetricRow label="is" rows={isHorizonRows} />
        </div>
      )}
      {debug && timeline.length > 0 && <TimelineBlock timeline={timeline} />}
      {alpha.config && (
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          <div style={{ display: "flex", gap: 8, alignItems: "baseline" }}>
            <span
              style={{
                fontFamily: "var(--mono)",
                fontSize: 10,
                color: "var(--ink-fade)",
                textTransform: "uppercase",
                letterSpacing: 1,
                minWidth: 56,
              }}
            >
              config
            </span>
            <span
              style={{
                fontFamily: "var(--mono)",
                fontSize: 12,
                color: "var(--ink)",
                wordBreak: "break-all",
              }}
            >
              {alpha.config}
            </span>
          </div>
          {commit && (
            <div style={{ display: "flex", gap: 8, alignItems: "baseline" }}>
              <span
                style={{
                  fontFamily: "var(--mono)",
                  fontSize: 10,
                  color: "var(--ink-fade)",
                  textTransform: "uppercase",
                  letterSpacing: 1,
                  minWidth: 56,
                }}
              >
                commit
              </span>
              <span
                style={{
                  fontFamily: "var(--mono)",
                  fontSize: 12,
                  color: "var(--ink)",
                }}
              >
                {commit}
              </span>
            </div>
          )}
        </div>
      )}
      {hasKeyParams && (
        <div
          style={{
            display: "flex",
            flexWrap: "wrap",
            gap: 4,
          }}
        >
          {Object.entries(keyParams)
            .filter(([, v]) => !Array.isArray(v) && (typeof v !== "object" || v === null))
            .map(([k, v]) => (
              <span
                key={k}
                style={{
                  fontFamily: "var(--mono)",
                  fontSize: 10,
                  padding: "2px 7px",
                  background: "var(--bg-2)",
                  border: "1px solid var(--stroke-ghost)",
                  borderRadius: 3,
                  color: "var(--ink-2)",
                }}
              >
                {k}={String(v)}
              </span>
            ))}
          {Array.isArray(keyParams.instruments) && (
            <span
              style={{
                fontFamily: "var(--mono)",
                fontSize: 10,
                padding: "2px 7px",
                background: "var(--bg-2)",
                border: "1px solid var(--stroke-ghost)",
                borderRadius: 3,
                color: "var(--ink-fade)",
              }}
            >
              instruments ({keyParams.instruments.length})
            </span>
          )}
        </div>
      )}
    </div>
  );
}

function AlphaDetailSection({ label, text, accent = false }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
      <span
        style={{
          fontFamily: "var(--mono)",
          fontSize: 10,
          color: "var(--ink-fade)",
          textTransform: "uppercase",
          letterSpacing: 1,
        }}
      >
        {label}
      </span>
      <span
        style={{
          fontFamily: "var(--mono)",
          fontStyle: accent ? "italic" : "normal",
          fontSize: 12,
          color: accent ? "var(--amber)" : "var(--ink-dim)",
          lineHeight: 1.5,
          wordBreak: "break-word",
        }}
      >
        {text}
      </span>
    </div>
  );
}

function DetailChip({ children, faded = false }) {
  return (
    <span
      style={{
        fontFamily: "var(--mono)",
        fontSize: 10,
        padding: "2px 7px",
        background: "var(--bg-2)",
        border: "1px solid var(--stroke-ghost)",
        borderRadius: 3,
        color: faded ? "var(--ink-fade)" : "var(--ink-2)",
        wordBreak: "break-word",
      }}
    >
      {children}
    </span>
  );
}

function ChipList({ label, values }) {
  if (!Array.isArray(values) || values.length === 0) return null;
  return (
    <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
      <span
        style={{
          fontFamily: "var(--mono)",
          fontSize: 10,
          color: "var(--ink-fade)",
          textTransform: "uppercase",
          minWidth: 68,
        }}
      >
        {label}
      </span>
      {values.map((value, index) => (
        <DetailChip key={`${label}-${index}`}>{String(value)}</DetailChip>
      ))}
    </div>
  );
}

function KeyValueRows({ rows }) {
  const visible = rows.filter(([, value]) => value !== null && value !== undefined && value !== "");
  if (visible.length === 0) return null;
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 5 }}>
      {visible.map(([label, value]) => (
        <div key={label} style={{ display: "flex", gap: 8, alignItems: "baseline" }}>
          <span
            style={{
              fontFamily: "var(--mono)",
              fontSize: 10,
              color: "var(--ink-fade)",
              textTransform: "uppercase",
              letterSpacing: 1,
              minWidth: 92,
            }}
          >
            {label}
          </span>
          <span
            style={{
              fontFamily: "var(--mono)",
              fontSize: 12,
              color: "var(--ink)",
              wordBreak: "break-word",
            }}
          >
            {typeof value === "number" ? formatAlphaMetric(value) : String(value)}
          </span>
        </div>
      ))}
    </div>
  );
}

function AlphaLogicBlock({ logic }) {
  const params = logic.parameters && typeof logic.parameters === "object" ? logic.parameters : {};
  const paramValues = Object.entries(params).map(([key, value]) => `${key}=${String(value)}`);
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
      <AlphaDetailSection label="Implementation sketch" text={logic.formula || "No formula summary recorded."} />
      <ChipList label="Inputs" values={logic.inputs} />
      <ChipList label="Transforms" values={logic.transforms} />
      <ChipList label="Params" values={paramValues} />
      <ChipList label="Guards" values={logic.guards} />
      {logic.direction && <AlphaDetailSection label="Direction" text={logic.direction} />}
      {logic.scope && <AlphaDetailSection label="Scope" text={logic.scope} />}
      {logic.implementation_notes && (
        <AlphaDetailSection label="Notes" text={logic.implementation_notes} />
      )}
    </div>
  );
}

function ExecutionBlock({ execution }) {
  const universe = Array.isArray(execution.universe)
    ? execution.universe
    : Array.isArray(execution.universe_sample)
      ? execution.universe_sample
      : [];
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
      <div
        style={{
          fontFamily: "var(--mono)",
          fontSize: 10,
          color: "var(--ink-fade)",
          textTransform: "uppercase",
          letterSpacing: 1,
        }}
      >
        Execution
      </div>
      <KeyValueRows
        rows={[
          ["campaign", execution.campaign_id],
          ["loop", execution.loop],
          ["worldview", execution.worldview_id],
          ["universe", execution.universe_count ? `${execution.universe_count} instruments` : null],
          ["is range", execution.is_start && execution.is_end ? `${execution.is_start} to ${execution.is_end}` : null],
          ["oos holdout", execution.holdout_oos_start && execution.holdout_oos_end ? `${execution.holdout_oos_start} to ${execution.holdout_oos_end}` : null],
          ["compute", execution.compute_status],
          ["computed", execution.computed_at],
        ]}
      />
      <ChipList label="Universe" values={universe} />
    </div>
  );
}

function GateBlock({ gate }) {
  const checks = Array.isArray(gate.checks) ? gate.checks : [];
  if (checks.length === 0) return null;
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
      <div
        style={{
          fontFamily: "var(--mono)",
          fontSize: 10,
          color: "var(--ink-fade)",
          textTransform: "uppercase",
          letterSpacing: 1,
        }}
      >
        Gate checks
      </div>
      {checks.map((check) => (
        <div key={check.name} style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
          <DetailChip faded>{check.name}</DetailChip>
          <DetailChip>
            actual={formatAlphaMetric(check.actual)}
          </DetailChip>
          <DetailChip>
            required {check.operator || ">"} {formatAlphaMetric(check.threshold)}
          </DetailChip>
          <DetailChip faded>{check.passed ? "pass" : "fail"}</DetailChip>
        </div>
      ))}
    </div>
  );
}

function TimelineBlock({ timeline }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
      <div
        style={{
          fontFamily: "var(--mono)",
          fontSize: 10,
          color: "var(--ink-fade)",
          textTransform: "uppercase",
          letterSpacing: 1,
        }}
      >
        Timeline
      </div>
      {timeline.map((event, index) => (
        <div key={`${event.phase || "event"}-${index}`} style={{ display: "flex", gap: 8, alignItems: "baseline" }}>
          <span
            style={{
              fontFamily: "var(--mono)",
              fontSize: 10,
              color: "var(--ink-fade)",
              textTransform: "uppercase",
              minWidth: 114,
            }}
          >
            {event.phase || "event"}
          </span>
          <span
            style={{
              fontFamily: "var(--mono)",
              fontSize: 12,
              color: "var(--ink-dim)",
              lineHeight: 1.4,
              wordBreak: "break-word",
            }}
          >
            {[event.status, event.at, event.detail].filter(Boolean).join(" - ")}
          </span>
        </div>
      ))}
    </div>
  );
}

function HorizonMetricRow({ label, rows }) {
  if (!rows || rows.length === 0) return null;
  return (
    <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
      <span
        style={{
          fontFamily: "var(--mono)",
          fontSize: 10,
          color: "var(--ink-fade)",
          textTransform: "uppercase",
          minWidth: 28,
        }}
      >
        {label}
      </span>
      {rows.map(([horizon, value]) => (
        <span
          key={`${label}-${horizon}`}
          style={{
            fontFamily: "var(--mono)",
            fontSize: 10,
            padding: "2px 7px",
            background: "var(--bg-2)",
            border: "1px solid var(--stroke-ghost)",
            borderRadius: 3,
            color: "var(--ink-2)",
          }}
        >
          h{horizon}={formatAlphaMetric(value)}
        </span>
      ))}
    </div>
  );
}

function DurableLoopSummary({ hypotheses }) {
  const rows = Array.isArray(hypotheses) ? hypotheses : [];
  if (rows.length === 0) return null;
  const accepted = rows.filter((h) => mapStatus(h.verdict) === "accepted").length;
  const frozen = rows.filter((h) => isFrozenCandidate(h.verdict)).length;
  const rejected = rows.filter((h) => mapStatus(h.verdict) === "rejected").length;
  const noMetrics = rows.filter((h) => String(h.verdict || "").toUpperCase() === "REJECT_NO_METRICS").length;
  // Counted separately from noMetrics, never folded into it (ADR-200): these
  // proposals were never dispatched to compute, so "no metrics" would read as
  // "we measured them and got nothing" for candidates nothing ever measured.
  const neverDispatched = rows.filter(
    (h) => String(h.verdict || "").toUpperCase() === "NEVER_DISPATCHED",
  ).length;
  return (
    <div
      style={{
        border: "1px solid var(--stroke-ghost)",
        borderRadius: 6,
        background: "var(--bg-2)",
        padding: "10px 14px",
        display: "flex",
        flexDirection: "column",
        gap: 6,
      }}
    >
      <div
        style={{
          fontFamily: "var(--mono)",
          fontSize: 11,
          color: "var(--ink-fade)",
          textTransform: "uppercase",
          letterSpacing: 1,
        }}
      >
        Loop 1 durable results
      </div>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <DetailChip>{rows.length} evaluated</DetailChip>
        {frozen > 0 && <DetailChip>{frozen} frozen / Test pending</DetailChip>}
        <DetailChip>{accepted} accepted</DetailChip>
        <DetailChip>{rejected} rejected</DetailChip>
        {noMetrics > 0 && <DetailChip faded>{noMetrics} need code repair/no metrics</DetailChip>}
        {neverDispatched > 0 && <DetailChip faded>{neverDispatched} never dispatched</DetailChip>}
      </div>
    </div>
  );
}

// Consecutive-404 threshold before the poller gives up and treats the job
// as gone. Matches the ChatRichBlocks MiningJob/TrainingJob convention so
// all three pollers behave identically.
const _LOGS_PANEL_404_THRESHOLD = 3;

function humanizeAlphaClassName(value) {
  return String(value || "")
    .replace(/Family$/i, "")
    .replace(/_/g, " ")
    .replace(/([a-z])([A-Z])/g, "$1 $2")
    .replace(/([A-Za-z])(\d)/g, "$1 $2")
    .trim();
}

function sanitizeCampaignLogLine(line) {
  const text = String(line ?? "");
  const dispatched = text.match(
    /^Compute IC dispatched:\s*([a-f0-9]{6,})\s+—\s+[^:]+:([A-Za-z0-9_]+)(.*)$/i,
  );
  if (dispatched) {
    const [, jobId, alphaClass, suffix] = dispatched;
    const readable = humanizeAlphaClassName(alphaClass);
    const labelSuffix = String(suffix || "")
      .replace(/\bIS development\b/g, "Insample development")
      .replace(/\bOOS\b/g, "Test");
    return `Computing Alpha... ${readable}${labelSuffix} · job ${jobId}`;
  }
  return text.replace(
    /flow_framework\.v3\.features\.families\.[A-Za-z0-9_.]+:([A-Za-z0-9_]+)/g,
    (_match, alphaClass) => humanizeAlphaClassName(alphaClass),
  )
    .replace(/\bcompute IC\b/gi, "Computing Alpha...")
    .replace(/\bCompute IC\b/g, "Computing Alpha...")
    .replace(/^Campaign running:/, "Alpha Mining Campaign running:")
    .replace(/\bIS metrics\b/g, "Insample metrics")
    .replace(/\bIS development\b/g, "Insample development")
    .replace(/\bOOS\b/g, "Test");
}

// Expandable log panel for in-progress campaigns. Polls
// /api/research/autoresearch/{jobId} every 3 seconds while running.
// Stops automatically after _LOGS_PANEL_404_THRESHOLD consecutive 404s so
// a stale/deleted job never hammers the server indefinitely. Calls onGone()
// when the threshold is crossed so the parent can clear the selection and
// the URL param — preventing the dead poll from restarting on page reload.
function CampaignLogsPanel({ jobId, status, onGone, initialLogs = [], active = true }) {
  const [open, setOpen] = useState(true);
  const [logs, setLogs] = useState(Array.isArray(initialLogs) ? initialLogs : []);
  const [fetchError, setFetchError] = useState("");
  const inFlightRef = useRef(false);
  const bottomRef = useRef(null);
  const intervalRef = useRef(null);
  const consecutive404Ref = useRef(0);
  const stoppedRef = useRef(false);

  useEffect(() => {
    if (Array.isArray(initialLogs)) setLogs(initialLogs);
  }, [initialLogs]);

  useEffect(() => {
    if (!active) return;
    if (!jobId) return;
    let cancelled = false;
    stoppedRef.current = false;
    async function poll() {
      if (stoppedRef.current) return;
      if (inFlightRef.current) return;
      inFlightRef.current = true;
      try {
        // Successful fetch — reset the transient-failure counter.
        consecutive404Ref.current = 0;
        const data =
          isActiveCampaignStatus(status)
            ? await fetchAutoresearchJob(jobId, {
                priority: "background",
                timeoutMs: BACKGROUND_DETAIL_TIMEOUT_MS,
              })
            : await fetchCampaignDetail(jobId, {
                priority: "background",
                timeoutMs: BACKGROUND_DETAIL_TIMEOUT_MS,
              });
        if (!cancelled) setLogs(data?.logs ?? []);
        if (!cancelled) setFetchError("");
      } catch (err) {
        // Count consecutive 404s. A transient 404 (server restart, job not yet
        // registered) must not immediately kill the panel. Only stop and call
        // onGone after _LOGS_PANEL_404_THRESHOLD consecutive 404s.
        if (err?.status === 404) {
          consecutive404Ref.current += 1;
          if (consecutive404Ref.current >= _LOGS_PANEL_404_THRESHOLD) {
            stoppedRef.current = true;
            clearInterval(intervalRef.current);
            intervalRef.current = null;
            if (!cancelled && onGone) onGone();
          }
          return;
        }
        if (!cancelled) {
          setFetchError(err?.message || "Failed to fetch campaign logs");
        }
      } finally {
        inFlightRef.current = false;
      }
    }
    poll();
    if (isActiveCampaignStatus(status)) {
      intervalRef.current = setInterval(poll, 3000);
    }
    return () => {
      cancelled = true;
      clearInterval(intervalRef.current);
    };
  }, [active, jobId, status, onGone]);

  useEffect(() => {
    if (!open || !bottomRef.current) return;
    const container = bottomRef.current.parentElement;
    if (!container) return;
    const isAtBottom = container.scrollHeight - container.scrollTop <= container.clientHeight + 20;
    if (isAtBottom) bottomRef.current.scrollIntoView({ behavior: "smooth" });
  }, [logs, open]);

  if (!jobId) return null;
  return (
    <div
      style={{
        border: "1px solid var(--stroke-ghost)",
        borderRadius: 6,
        background: "var(--bg-2)",
        overflow: "hidden",
      }}
    >
      <button
        onClick={() => setOpen((o) => !o)}
        style={{
          width: "100%",
          display: "flex",
          alignItems: "center",
          gap: 8,
          padding: "8px 14px",
          background: "none",
          border: "none",
          cursor: "pointer",
          fontFamily: "var(--mono)",
          fontSize: 11,
          color: "var(--ink-fade)",
          textTransform: "uppercase",
          letterSpacing: 1,
        }}
      >
        <span style={{ fontSize: 10 }}>{open ? "▼" : "▶"}</span>
        Logs
        {isActiveCampaignStatus(status) && (
          <span
            style={{
              marginLeft: "auto",
              width: 6,
              height: 6,
              borderRadius: "50%",
              background: "var(--accent)",
              flexShrink: 0,
            }}
          />
        )}
      </button>
      {open && (
        <div
          style={{
            padding: "4px 14px 12px",
            maxHeight: 280,
            overflowY: "auto",
            fontFamily: "var(--mono)",
            fontSize: 11,
            color: "var(--ink-dim)",
            lineHeight: 1.6,
            whiteSpace: "pre-wrap",
            wordBreak: "break-all",
          }}
        >
          {fetchError ? (
            <span style={{ color: "var(--danger)" }}>{fetchError}</span>
          ) : logs.length === 0 ? (
            <span style={{ color: "var(--ink-fade)" }}>
              {isActiveCampaignStatus(status) ? "Waiting for output…" : "No logs recorded"}
            </span>
          ) : (
            logs.map((line, i) => <div key={i}>{sanitizeCampaignLogLine(line)}</div>)
          )}
          <div ref={bottomRef} />
        </div>
      )}
    </div>
  );
}

// ---------- Top-level view ----------
export default function AlphaMiningView({
  setActiveView,
  launcherTrigger = 0,
  active = true,
  initialWorldviewId = null,
  focusCampaignId = null,
}) {
  // setActiveView is accepted so future promote / cross-view links can route
  // back into App's router; not used at present.
  void setActiveView;
  // fetchAlphas is preserved as an import so a follow-up can wire it without
  // re-touching the import block. The page itself drives off /research today.
  void fetchAlphas;

  // Campaign selection is mirrored to the ?campaign=<id> URL param so a
  // shareable link drops the user directly on the campaign's detail tree.
  // Reading the param up-front lets the post-load hydration effect match
  // it against the freshly-fetched registry without a render-to-render
  // race. selectByCampaign / clearCampaignSelection are the only writers
  // that touch the URL; setSelectedCampaign mutations elsewhere never
  // bypass them, so the URL and the component state stay in lockstep.
  const [searchParams, setSearchParams] = useSearchParams();
  const [focusedCampaignId, setFocusedCampaignId] = useState(focusCampaignId);
  useEffect(() => {
    setFocusedCampaignId(focusCampaignId);
  }, [focusCampaignId]);
  const campaignIdFromUrl = focusedCampaignId || searchParams.get(URL_PARAM.CAMPAIGN);
  const worldviewIdFromUrl =
    initialWorldviewId ||
    searchParams.get(URL_PARAM.WORLDVIEW_ID);

  const [campaigns, setCampaigns] = useState([]);
  const [selectedCampaign, setSelectedCampaign] = useState(null);
  const [showLauncher, setShowLauncher] = useState(false);
  const outerRef = useRef(null);
  useEffect(() => {
    if (launcherTrigger > 0 && !campaignIdFromUrl) setShowLauncher(true);
  }, [launcherTrigger, campaignIdFromUrl]);
  // Scroll the launcher into view whenever it opens so users don't have
  // to hunt for the form (it may appear below the fold in AlphaPoolView).
  useEffect(() => {
    if (showLauncher) {
      outerRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }, [showLauncher]);
  // Tracks the in-flight DELETE /api/research/campaigns/queued request so the
  // "Clear queued" button can disable itself and show a loading label while
  // the request is pending.
  const [clearing, setClearing] = useState(false);
  // Hold the full alpha object (not just the id) so the Reproduce block can
  // read ``config``, ``code_commit``, ``code_branch`` and ``key_params``
  // directly off the selection. CampaignTree's ``selectedAlphaId`` prop is
  // derived from ``selectedAlpha?.id`` below.
  const [selectedAlpha, setSelectedAlpha] = useState(null);
  const [selectedHypothesis, setSelectedHypothesis] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [resumeError, setResumeError] = useState(null);
  const [resuming, setResuming] = useState(false);
  const [stopError, setStopError] = useState(null);
  const [stopping, setStopping] = useState(false);
  const [deleteError, setDeleteError] = useState(null);
  const [deleting, setDeleting] = useState(false);
  // Each handler used to clear only its own error, so a stale resumeError
  // could mask a later deleteError on the same campaign (review on #6).
  // Any lifecycle action now starts from a clean slate.
  const clearLifecycleErrors = useCallback(() => {
    setResumeError(null);
    setStopError(null);
    setDeleteError(null);
  }, []);
  const [campaignHypotheses, setCampaignHypotheses] = useState([]);
  const [campaignMessage, setCampaignMessage] = useState(null);
  const [alphasLoading, setAlphasLoading] = useState(false);
  const [loops, setLoops] = useState({});
  const [campaignLoopSummary, setCampaignLoopSummary] = useState(null);
  const [campaignLogs, setCampaignLogs] = useState([]);
  const [showLogs, setShowLogs] = useState(false);

  const applyCampaignDetail = useCallback((campaignId, data) => {
    const list = Array.isArray(data?.hypotheses) ? data.hypotheses : [];
    const acceptingVerdicts = acceptingVerdictSet(data);
    const frozenCount = list.filter((h) => isFrozenCandidate(h?.verdict)).length;
    const acceptedCount = list.filter((h) => isAcceptedCandidate(h?.verdict, acceptingVerdicts)).length;
    setCampaignHypotheses(list);
    setLoops(data?.loops && typeof data.loops === "object" ? data.loops : {});
    setCampaignLoopSummary(
      data?.loop_summary && typeof data.loop_summary === "object"
        ? data.loop_summary
        : null
    );
    setCampaignLogs(Array.isArray(data?.logs) ? data.logs : []);
    setSelectedCampaign((prev) =>
      prev?.id === campaignId
        ? (() => {
            const detailError = data?.error || data?.failure_reason || "";
            return {
              ...prev,
              status: mapCampaignStatus(data?.status || prev.status, detailError),
              error: detailError,
              maxLoops: data?.max_loops ?? prev.maxLoops ?? null,
              loopSummary: data?.loop_summary ?? prev.loopSummary ?? null,
              initialContext: data?.initial_context ?? prev.initialContext ?? null,
              alphas: list.length,
              frozen: frozenCount,
              accepted: acceptedCount,
              hyp: data?.initial_context?.description || prev.hyp || "",
              worldview_id: data?.initial_context?.worldview_id || prev.worldview_id || "",
              started: data?.started_at ? formatStarted(data.started_at) : prev.started,
            };
          })()
        : prev
    );
    setCampaignMessage(list.length === 0 ? "No hypothesis data available" : null);
  }, []);

  // Sort state for the campaign table — owned here, the section component
  // is purely presentational.
  const [sortKey, setSortKey] = useState("started");
  const [sortDir, setSortDir] = useState("desc");

  // Worldview filter for the campaign list. null = show all campaigns
  // regardless of worldview. When set, the list filters to campaigns whose
  // canonical worldview_id matches the selected id.
  const [selectedWorldviewId, setSelectedWorldviewId] = useState(worldviewIdFromUrl);
  useEffect(() => {
    setSelectedWorldviewId(worldviewIdFromUrl || null);
  }, [worldviewIdFromUrl]);

  useEffect(() => {
    clearLifecycleErrors();
    setResuming(false);
  }, [selectedCampaign?.id, clearLifecycleErrors]);

  async function loadCampaigns() {
    setLoading(true);
    setError(null);
    try {
      const data = await fetchResearch(selectedWorldviewId || worldviewIdFromUrl || undefined, {
        priority: "foreground",
        timeoutMs: CAMPAIGN_LIST_TIMEOUT_MS,
      });
      const list = normaliseCampaigns(data);
      setCampaigns(list);
      prefetchCampaignDetails(list);
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (!active) return;
    loadCampaigns();
  }, [active, selectedWorldviewId]);

  useEffect(() => {
    if (!active) return undefined;
    if (loading || campaigns.length > 0 || !isRivusTimeoutError(error)) return undefined;
    const timer = setTimeout(() => {
      loadCampaigns();
    }, 2000);
    return () => clearTimeout(timer);
  }, [active, campaigns.length, error, loading, selectedWorldviewId]);

  // Hydrate selectedCampaign from the URL once campaigns have arrived. We
  // intentionally only run this when there is no existing selection so the
  // URL never clobbers a fresh in-view click that the user just performed.
  // When the URL param points at an unknown id (stale link, deleted
  // campaign) we drop the param so subsequent renders do not keep trying
  // to hydrate against a missing row.
  useEffect(() => {
    if (!active) return;
    if (!campaignIdFromUrl) return;
    if (selectedCampaign && selectedCampaign.id === campaignIdFromUrl) return;
    setShowLauncher(false);
    setSelectedAlpha(null);
    setSelectedHypothesis(null);
    setCampaignHypotheses([]);
    setCampaignMessage(null);
    setLoops({});
    setCampaignLoopSummary(null);
    setCampaignLogs([]);

    let cancelled = false;
    const hydrateFromDetail = () =>
      Promise.allSettled([
        fetchAutoresearchJob(campaignIdFromUrl, { priority: "foreground" }),
        fetchCachedCampaignDetail(campaignIdFromUrl, { priority: "foreground" }),
      ]).then(([jobResult, detailResult]) => {
        if (cancelled) return;
        if (jobResult.status !== "fulfilled" && detailResult.status !== "fulfilled") {
          if (focusedCampaignId) {
            setFocusedCampaignId(null);
            return;
          }
          setSearchParams(buildCampaignSearch(searchParams, null));
          return;
        }
        const job = jobResult.status === "fulfilled" ? jobResult.value : {};
        const detail = detailResult.status === "fulfilled" ? detailResult.value : {};
        setSelectedCampaign(campaignFromDetail(campaignIdFromUrl, job, detail));
      });

    setSelectedCampaign(campaignPlaceholder(campaignIdFromUrl));
    if (campaigns.length === 0) {
      if (loading) return;
      hydrateFromDetail();
      return () => {
        cancelled = true;
      };
    }
    const match = campaigns.find((c) => c.id === campaignIdFromUrl);
    if (match) {
      setSelectedCampaign(match);
    } else {
      hydrateFromDetail();
      return () => {
        cancelled = true;
      };
    }
    // selectedCampaign is read inside but only as a guard against the
    // hydration loop; including it would cause every selection change to
    // re-fire this effect against fresh closures. Same reasoning for
    // searchParams / setSearchParams (they update synchronously via the
    // browser history store after the navigate).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, campaigns, campaignIdFromUrl, focusedCampaignId]);

  // Writer helpers — every code path that changes the selection goes
  // through these so the URL param and component state never diverge.
  function selectByCampaign(c) {
    setSelectedCampaign(c);
    if (c) {
      setSearchParams(buildCampaignSearch(searchParams, c.id));
    } else {
      setSearchParams(buildCampaignSearch(searchParams, null));
    }
  }
  const clearCampaignSelection = useCallback(() => {
    setSelectedCampaign(null);
    setSelectedAlpha(null);
    setSelectedHypothesis(null);
    setFocusedCampaignId(null);
    setSearchParams((prev) => buildCampaignSearch(prev, null));
  }, [setSearchParams]);

  useEffect(() => {
    if (!active) return;
    if (!selectedCampaign?.id) return;
    const campaignId = selectedCampaign.id;
    let cancelled = false;
    fetchAutoresearchJob(campaignId, { priority: "foreground" })
      .then((job) => {
        if (cancelled) return;
        setCampaigns((prev) =>
          prev.map((c) =>
            c.id === campaignId ? mergeAutoresearchJob(c, job) : c
          )
        );
        setSelectedCampaign((prev) =>
          prev?.id === campaignId ? mergeAutoresearchJob(prev, job) : prev
        );
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [active, selectedCampaign?.id]);

  // When a campaign is selected, fetch every hypothesis tested in it via
  // /api/research/campaigns/{name}/hypotheses. The endpoint returns ALL
  // verdicts (ALPHA_ACCEPTED, REJECTED, PROMISING, etc.), not just accepted
  // alphas, so the detail panel renders even for campaigns with zero
  // accepted alphas. A `message` field on the response signals an empty
  // state we surface verbatim below.
  useEffect(() => {
    if (!active) return;
    if (!selectedCampaign) {
      setCampaignHypotheses([]);
      setCampaignMessage(null);
      setLoops({});
      setCampaignLoopSummary(null);
      setCampaignLogs([]);
      return;
    }
    let cancelled = false;
    const cachedDetail = getCachedCampaignDetail(selectedCampaign.id);
    if (cachedDetail) {
      applyCampaignDetail(selectedCampaign.id, cachedDetail);
      setAlphasLoading(false);
    } else {
      setAlphasLoading(true);
    }
    setCampaignMessage(null);
    fetchCachedCampaignDetail(selectedCampaign.id, {
      force: Boolean(cachedDetail),
      priority: cachedDetail ? "background" : "foreground",
    })
      .then((data) => {
        if (cancelled) return;
        applyCampaignDetail(selectedCampaign.id, data);
      })
      .catch(() => {
        if (cancelled) return;
        fetchCampaignHypotheses(selectedCampaign.id, {
          priority: cachedDetail ? "background" : "foreground",
          timeoutMs: cachedDetail ? BACKGROUND_DETAIL_TIMEOUT_MS : undefined,
        })
          .then((data) => {
            if (cancelled) return;
            const list = Array.isArray(data?.hypotheses) ? data.hypotheses : [];
            setCampaignHypotheses(list);
            setCampaignMessage(typeof data?.message === "string" ? data.message : null);
            setCampaignLogs([]);
          })
          .catch(() => {
            if (cancelled) return;
            if (cachedDetail) {
              setCampaignMessage(null);
            } else {
              setCampaignHypotheses([]);
              setCampaignMessage(
                "Campaign detail is temporarily unavailable; retrying without blocking the page."
              );
              setCampaignLogs([]);
            }
          });
      })
      .finally(() => {
        if (!cancelled) setAlphasLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [active, applyCampaignDetail, selectedCampaign?.id]);

  useEffect(() => {
    if (!active) return undefined;
    if (!selectedCampaign || !isActiveCampaignStatus(selectedCampaign.status)) return undefined;
    const campaignId = selectedCampaign.id;
    let cancelled = false;

    const refreshDetail = () => {
      fetchCachedCampaignDetail(campaignId, { force: true, priority: "background" })
        .then((data) => {
          if (!cancelled) applyCampaignDetail(campaignId, data);
        })
        .catch(() => {});
    };

    const timer = setInterval(refreshDetail, 5000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [active, applyCampaignDetail, selectedCampaign?.id, selectedCampaign?.status]);

  // SSE live stream for running campaigns. Opens an EventSource when a campaign
  // with active status is selected; closes on cleanup, error, or done event.
  // On transient errors, reconnects up to 5 times with exponential backoff, using
  // the last known byte offset (from SSE id: fields) so the full file is not
  // replayed on each reconnect.
  //
  // Dep array includes selectedCampaign?.status so that if the same campaign id
  // is restarted (status flips back to active), the effect re-fires and
  // opens a new stream. When the "done" event handler calls setSelectedCampaign
  // with status:"complete", this triggers a re-run, but the guard at the top of
  // the effect aborts immediately — no double-open.
  useEffect(() => {
    if (!active) return;
    if (!selectedCampaign || !isActiveCampaignStatus(selectedCampaign.status)) return;
    const campaignId = selectedCampaign.id;
    let currentEs;
    let errorCount = 0;
    let lastSeq = 0;
    let done = false;

    function openStream(seq) {
      if (done) return;
      currentEs = new EventSource(researchStreamUrl(campaignId, seq));
      currentEs.onmessage = (e) => {
        if (e.lastEventId) {
          const n = parseInt(e.lastEventId, 10);
          if (!isNaN(n)) lastSeq = n;
        }
        let ev;
        try {
          ev = JSON.parse(e.data);
        } catch {
          return;
        }

        if (ev.event === "loop_start") {
          setLoops((prev) => ({
            ...prev,
            [ev.loop]: {
              stages: { 1: "pending", 2: "pending", 3: "pending", 4: "pending", 5: "pending", 6: "pending" },
              hypotheses: {},
              proposalsCount: 0,
              evaluated: 0,
              accepted: 0,
            },
          }));
        } else if (ev.event === "stage_start") {
          setLoops((prev) => {
            const loop = prev[ev.loop] ?? {
              stages: { 1: "pending", 2: "pending", 3: "pending", 4: "pending", 5: "pending", 6: "pending" },
              hypotheses: {},
              proposalsCount: 0,
              evaluated: 0,
              accepted: 0,
            };
            const stages = { ...loop.stages };
            for (let s = 1; s < ev.stage; s++) {
              if (stages[s] === "active") stages[s] = "done";
            }
            stages[ev.stage] = "active";
            return { ...prev, [ev.loop]: { ...loop, stages } };
          });
        } else if (ev.event === "proposals") {
          const proposals = Array.isArray(ev.proposals) ? ev.proposals : [];
          setLoops((prev) => {
            const loop = prev[ev.loop] ?? {
              stages: { 1: "pending", 2: "pending", 3: "pending", 4: "pending", 5: "pending", 6: "pending" },
              hypotheses: {},
              proposalsCount: 0,
              evaluated: 0,
              accepted: 0,
            };
            const newHyps = { ...loop.hypotheses };
            for (const p of proposals) {
              if (p.slug && !newHyps[p.slug]) {
                newHyps[p.slug] = {
                  slug: p.slug,
                  title: p.title || p.slug,
                  family: p.family || "",
                  complexity_estimate: p.complexity_estimate || "",
                  status: "proposed",
                  impl_result: null,
                  verdict: null,
                  is_peak_ic: null,
                  oos_peak_ic: null,
                };
              }
            }
            return { ...prev, [ev.loop]: { ...loop, hypotheses: newHyps, proposalsCount: proposals.length } };
          });
        } else if (ev.event === "impl_start") {
          setLoops((prev) => {
            const loop = prev[ev.loop];
            if (!loop) return prev;
            const hyp = loop.hypotheses[ev.slug];
            if (!hyp) return prev;
            return {
              ...prev,
              [ev.loop]: {
                ...loop,
                hypotheses: { ...loop.hypotheses, [ev.slug]: { ...hyp, status: "implementing" } },
              },
            };
          });
        } else if (ev.event === "impl_end") {
          setLoops((prev) => {
            const loop = prev[ev.loop];
            if (!loop) return prev;
            const hyp = loop.hypotheses[ev.slug];
            if (!hyp) return prev;
            const newStatus = ev.result === "success" ? "impl_done" : "impl_failed";
            return {
              ...prev,
              [ev.loop]: {
                ...loop,
                hypotheses: {
                  ...loop.hypotheses,
                  [ev.slug]: { ...hyp, status: newStatus, impl_result: ev.result },
                },
              },
            };
          });
        } else if (ev.event === "hypothesis") {
          setCampaignHypotheses((prev) => {
            if (prev.some((h) => h.slug === ev.slug)) return prev;
            return [...prev, { ...ev, hypothesis: ev.description || "" }];
          });
          setLoops((prev) => {
            const loop = prev[ev.loop];
            if (!loop) return prev;
            const existing = loop.hypotheses[ev.slug] ?? {
              slug: ev.slug,
              title: ev.description || ev.slug,
              family: ev.family || "",
              complexity_estimate: "",
              status: "proposed",
              impl_result: null,
            };
            return {
              ...prev,
              [ev.loop]: {
                ...loop,
                hypotheses: {
                  ...loop.hypotheses,
                  [ev.slug]: {
                    ...existing,
                    status: "verdict",
                    verdict: ev.verdict,
                    is_peak_ic: ev.is_peak_ic ?? null,
                    is_peak_ir: ev.is_peak_ir ?? null,
                    residual_ic: ev.residual_ic ?? null,
                    oos_peak_ic: ev.oos_peak_ic ?? null,
                  },
                },
              },
            };
          });
        } else if (ev.event === "loop_end") {
          setCampaigns((prev) =>
            prev.map((c) =>
              c.id === campaignId
                ? {
                    ...c,
                    alphas: ev.evaluated ?? c.alphas,
                    accepted: ev.accepted ?? c.accepted,
                  }
                : c
            )
          );
          setLoops((prev) => {
            const loop = prev[ev.loop];
            if (!loop) return prev;
            const stages = Object.fromEntries(
              Object.keys(loop.stages).map((k) => [k, "done"])
            );
            return {
              ...prev,
              [ev.loop]: {
                ...loop,
                stages,
                evaluated: ev.evaluated ?? loop.evaluated,
                accepted: ev.accepted ?? loop.accepted,
              },
            };
          });
        } else if (ev.event === "done") {
          // Set done before close so onerror (which some browsers fire on close)
          // cannot trigger a reconnect after the stream has terminated cleanly.
          done = true;
          currentEs.close();
          fetchAutoresearchJob(campaignId, { priority: "foreground" })
            .then((job) => {
              setCampaigns((prev) =>
                prev.map((c) =>
                  c.id === campaignId
                    ? mergeAutoresearchJob({ ...c, status: "complete" }, job)
                    : c
                )
              );
              setSelectedCampaign((prev) =>
                prev?.id === campaignId
                  ? mergeAutoresearchJob({ ...prev, status: "complete" }, job)
                  : prev
              );
            })
            .catch(() => {
              setCampaigns((prev) =>
                prev.map((c) =>
                  c.id === campaignId ? { ...c, status: "complete" } : c
                )
              );
              setSelectedCampaign((prev) =>
                prev?.id === campaignId ? { ...prev, status: "complete" } : prev
              );
            });
          fetchCampaignHypotheses(campaignId)
            .then((data) => {
              if (data?.hypotheses) setCampaignHypotheses(data.hypotheses);
            })
            .catch(() => {});
        }
      };
      currentEs.onerror = () => {
        currentEs.close();
        errorCount += 1;
        if (errorCount < 5) {
          const delayMs = Math.min(1000 * Math.pow(2, errorCount - 1), 16000);
          setTimeout(() => openStream(lastSeq), delayMs);
        }
      };
    }

    openStream(0);
    return () => {
      done = true;
      if (currentEs) currentEs.close();
    };
  }, [active, selectedCampaign?.id, selectedCampaign?.status]);

  // Group hypotheses by hypothesis text for the CampaignTree shape. Each
  // bucket key is the hypothesis description (or "(no hypothesis)" when the
  // result row has no notes/description), matching the existing tree layout.
  // Reproducibility fields (``config``, ``code_commit``, ``code_branch``,
  // ``key_params``) are passed through verbatim when present so the
  // Reproduce block can render them off the selected alpha node.
  const treeNodes = React.useMemo(() => {
    if (!selectedCampaign || campaignHypotheses.length === 0) return [];
    const buckets = new Map();
    for (const h of campaignHypotheses) {
      const key = (h.hypothesis && h.hypothesis.trim()) || "(no hypothesis)";
      if (!buckets.has(key)) buckets.set(key, []);
      const alphaId = h.alpha_id;
      if (!alphaId) {
        throw new Error(
          `Campaign detail hypothesis is missing required alpha_id for campaign ${selectedCampaign.id}`,
        );
      }
      buckets.get(key).push({
        id: alphaId,
        name: alphaId,
        slug: h.slug ?? null,
        alpha_id: h.alpha_id ?? null,
        status: alphaNodeStatus(
          h.verdict === "ALPHA_ACCEPTED" ? "accepted" : h.verdict,
          selectedCampaign.status,
        ),
        sharpe: h.oos_sharpe ?? h.is_sharpe ?? null,
        ic: h.is_peak_ic ?? h.peak_ic ?? null,
        oos_ic: h.oos_peak_ic ?? null,
        config: h.config ?? null,
        code_commit: h.code_commit ?? null,
        code_branch: h.code_branch ?? null,
        job_id: h.job_id ?? null,
        alpha_timeseries_id: h.alpha_timeseries_id ?? null,
        alpha_family_module: h.alpha_family_module ?? null,
        alpha_family_class: h.alpha_family_class ?? null,
        key_params: h.key_params ?? null,
        hypothesis: key,
        title: h.title ?? null,
        notes: h.notes ?? null,
        peak_ir: h.peak_ir ?? null,
        residual_ic: h.residual_ic ?? null,
        positive_ic_ratio: h.positive_ic_ratio ?? null,
        ic_by_horizon: h.ic_by_horizon ?? null,
        oos_peak_ir: h.oos_peak_ir ?? null,
        oos_ic_by_horizon: h.oos_ic_by_horizon ?? null,
        alpha_logic: h.alpha_logic ?? null,
        execution: h.execution ?? null,
        gate: h.gate ?? null,
        timeline: h.timeline ?? null,
        economic_rationale: h.economic_rationale ?? null,
        expected_mechanism: h.expected_mechanism ?? null,
        falsification_criteria: h.falsification_criteria ?? null,
        mechanism: h.mechanism ?? null,
        implementation_code: h.implementation_code ?? null,
      });
    }
    return Array.from(buckets.entries()).map(([hypothesis, alphas]) => {
      const normalizedAlphas = alphas;
      // Pick first alpha that has these fields (they should be the same for all alphas
      // under the same hypothesis, since they come from the same proposals.json entry)
      const enriched = normalizedAlphas[0] || {};
      // pickFirst — first non-null value across alphas (structural/string fields).
      const pickFirst = (field) => {
        for (const a of normalizedAlphas) {
          if (a[field] != null) return a[field];
        }
        return null;
      };
      // pickBestAbs — strongest-magnitude value across alphas (quantitative metrics),
      // so a weak loop-1 value never becomes the headline for a multi-loop hypothesis.
      const pickBestAbs = (field) =>
        normalizedAlphas.reduce((best, a) => {
          const v = a[field];
          return v != null && (best == null || Math.abs(v) > Math.abs(best)) ? v : best;
        }, null);
      return {
        hypothesis,
        title: enriched.title || (hypothesis !== "(no hypothesis)" ? hypothesis.slice(0, 80) + (hypothesis.length > 80 ? "…" : "") : ""),
        economic_rationale: enriched.economic_rationale || null,
        expected_mechanism: enriched.expected_mechanism || null,
        falsification_criteria: enriched.falsification_criteria || null,
        mechanism: enriched.mechanism || null,
        alpha_logic: enriched.alpha_logic || null,
        implementation_code: enriched.implementation_code || null,
        peak_ic: pickBestAbs("ic"),
        peak_ir: pickBestAbs("peak_ir"),
        residual_ic: pickBestAbs("residual_ic"),
        oos_peak_ic: pickBestAbs("oos_ic"),
        alphas,
      };
    });
  }, [selectedCampaign, campaignHypotheses]);

  function handleSort(key) {
    if (sortKey === key) {
      setSortDir((d) => (d === "asc" ? "desc" : "asc"));
    } else {
      setSortKey(key);
      setSortDir("desc");
    }
  }

  async function handleResumeCampaign(campaign) {
    if (!campaign?.id) return;
    clearLifecycleErrors();
    setResuming(true);
    try {
      campaignDetailCache.delete(campaign.id);
      await resumeCampaign(campaign.id);
      setError(null);
      setSelectedCampaign((prev) =>
        prev && prev.id === campaign.id
          ? {
              ...prev,
              status: "running",
              error: null,
              loopSummary: {
                ...(prev.loopSummary || {}),
                loop_status: "running",
              },
            }
          : prev,
      );
      const data = await fetchResearch();
      const list = normaliseCampaigns(data);
      setCampaigns(list);
      const refreshed = list.find((c) => c.id === campaign.id);
      if (refreshed) setSelectedCampaign(refreshed);
    } catch (err) {
      setResumeError(err);
    } finally {
      setResuming(false);
    }
  }

  async function handleStopCampaign(campaign) {
    if (!campaign?.id) return;
    if (
      !window.confirm(
        `Stop campaign ${campaign.id}? Compute jobs in flight will finish but no new loops will run.`,
      )
    ) {
      return;
    }
    clearLifecycleErrors();
    setStopping(true);
    try {
      campaignDetailCache.delete(campaign.id);
      await stopCampaign(campaign.id);
      setSelectedCampaign((prev) =>
        prev && prev.id === campaign.id ? { ...prev, status: "stopped" } : prev,
      );
      const data = await fetchResearch();
      const list = normaliseCampaigns(data);
      setCampaigns(list);
    } catch (err) {
      setStopError(err);
    } finally {
      setStopping(false);
    }
  }

  async function handleDeleteCampaign(campaign) {
    if (!campaign?.id) return;
    if (
      !window.confirm(`Delete campaign ${campaign.id}? This cannot be undone.`)
    ) {
      return;
    }
    clearLifecycleErrors();
    setDeleting(true);
    try {
      await deleteCampaign(campaign.id);
      setSelectedCampaign((prev) =>
        prev && prev.id === campaign.id ? null : prev,
      );
      const data = await fetchResearch();
      const list = normaliseCampaigns(data);
      setCampaigns(list);
    } catch (err) {
      setDeleteError(err);
    } finally {
      setDeleting(false);
    }
  }


  // Apply worldview filter + sort order before rendering — DataTable is
  // presentational, caller owns sort. Default (selectedWorldviewId=null)
  // shows every campaign regardless of worldview.
  const sortedCampaigns = React.useMemo(() => {
    const filtered = selectedWorldviewId
      ? campaigns.filter((c) => c.worldview_id === selectedWorldviewId)
      : campaigns;
    if (!sortKey) return filtered;
    return [...filtered].sort((a, b) => {
      const av = a[sortKey] ?? "";
      const bv = b[sortKey] ?? "";
      const cmp = av < bv ? -1 : av > bv ? 1 : 0;
      return sortDir === "asc" ? cmp : -cmp;
    });
  }, [campaigns, sortKey, sortDir, selectedWorldviewId]);

  // ---------- Layout ----------
  const header = (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        gap: 12,
        padding: "12px 20px",
        borderBottom: "1px solid var(--stroke-ghost)",
      }}
    >
      <span
        style={{
          fontFamily: "var(--sans)",
          fontSize: 28,
          fontWeight: 600,
          color: "var(--ink)",
          letterSpacing: "-0.01em",
        }}
      >
        {selectedCampaign ? selectedCampaign.id : "Campaigns"}
      </span>
      {selectedCampaign && (
        <span
          style={{
            fontFamily: "var(--mono)",
            fontSize: 11,
            color: "var(--ink-fade)",
          }}
        >
          {selectedCampaign.alphas} alphas · {selectedCampaign.frozen || 0} frozen ·{" "}
          {selectedCampaign.accepted} accepted
        </span>
      )}
      {/* List view (no campaign selected): worldview is already controlled by
          AlphaPoolView's page-header chip (single source of worldview
          selection state) — a second interactive chip here duplicated it and
          the two independently-managed instances could drift/race on the
          same URL param. Campaign detail still shows its own fixed,
          non-editable chip below: that's the campaign's actual worldview,
          which can differ from whatever the page filter currently shows. */}
      {selectedCampaign && (
        <WorldviewChip
          worldview_id={selectedCampaign.worldview_id || undefined}
        />
      )}
      <div style={{ flex: 1 }} />
      {showLauncher ? (
        // Launcher view: only a back button — the launcher form has its own
        // submit/cancel affordances.
        <Button variant="primary" onClick={() => setShowLauncher(false)}>
          ← campaigns
        </Button>
      ) : selectedCampaign ? (
        <Button variant="primary" onClick={clearCampaignSelection}>
          ← campaigns
        </Button>
      ) : (
        <Button variant="primary" onClick={() => setShowLauncher(true)}>
          + Mine new alpha
        </Button>
      )}
    </div>
  );

  const body = (() => {
    // Launcher takes precedence over loading/error/list so the user can open
    // the form even while a background reload is in flight. The launcher
    // refreshes the campaign list via onLaunched and returns to the list view.
    if (showLauncher) {
      return (
        <div style={{ padding: 20 }}>
          <AlphaMiningLauncher
            autoOpen
            worldviewId={selectedWorldviewId || undefined}
            onLaunched={async (jobId) => {
              // Refresh the list, then auto-select the freshly launched
              // campaign so the user lands on its SSE stream without an
              // extra click. We refetch directly (instead of relying on
              // loadCampaigns + stale closure state) so we can match the
              // new campaign by id from the returned payload.
              setShowLauncher(false);
              try {
                setError(null);
                const data = await fetchResearch(
                  selectedWorldviewId || worldviewIdFromUrl || undefined,
                  {
                    priority: "foreground",
                    timeoutMs: CAMPAIGN_LIST_TIMEOUT_MS,
                  },
                );
                const list = normaliseCampaigns(data);
                setCampaigns(list);
                if (jobId) {
                  const launched = list.find((c) => c.id === jobId);
                  if (launched) selectByCampaign(launched);
                }
              } catch (err) {
                setError(err);
              }
            }}
            onViewJobs={() => setShowLauncher(false)}
          />
        </div>
      );
    }

    if (loading) {
      // Initial campaigns fetch in flight. Render a visible skeleton grid so
      // the content area is never blank during the ~5s load — automated
      // presence checks (and users) see an animated placeholder instead of an
      // empty page. The skeleton uses var(--stroke-ghost) via LoadingState (no
      // hardcoded colors) and disappears the moment loading flips to false.
      return (
        <div style={{ padding: 20 }} data-testid="alpha-mining-loading">
          <div
            className="mono"
            style={{ color: "var(--ink-3)", fontSize: 12, marginBottom: 12 }}
          >
            Loading mining campaigns...
          </div>
          <LoadingState rows={5} cols={4} />
        </div>
      );
    }

    // Surface a hard error only when there is also no data to show.
    if (error && campaigns.length === 0 && isRivusTimeoutError(error)) {
      return (
        <div style={{ padding: 20 }} data-testid="alpha-mining-timeout-retry">
          <div
            className="mono"
            style={{ color: "var(--ink-3)", fontSize: 12, marginBottom: 12 }}
          >
            Campaigns are still loading. Retrying...
          </div>
          <LoadingState rows={5} cols={4} />
        </div>
      );
    }

    if (error && campaigns.length === 0) {
      return (
        <div style={{ padding: 20 }}>
          <ErrorState error={error} onRetry={loadCampaigns} />
        </div>
      );
    }

    if (selectedCampaign) {
      // Always render the campaign-detail metadata strip so users can see
      // the campaign's status, owner, hypothesis label, and counts even
      // while the hypothesis tree is loading or empty. Previously the body
      // collapsed to a bare loading skeleton or empty-state and gave no
      // signal that selection had taken effect.
      const loopNumbers = Object.keys(loops)
        .map((key) => Number.parseInt(key, 10))
        .filter((value) => Number.isFinite(value));
      const hypothesisLoopNumbers = campaignHypotheses
        .map((row) => Number.parseInt(row?.execution?.loop ?? row?.loop ?? 1, 10))
        .filter((value) => Number.isFinite(value));
      const currentLoopFromRows = Math.max(0, ...loopNumbers, ...hypothesisLoopNumbers);
      const loopStatusFromRows = Object.values(loops).some(
        (loop) => loop && typeof loop === "object" && loop.status === "waiting_for_is_metrics"
      ) || campaignHypotheses.some((row) => row?.verdict === "PENDING")
        ? "waiting_for_is_metrics"
        : null;
      const displayLoopSummary = {
        ...(selectedCampaign.loopSummary || {}),
        ...(campaignLoopSummary || {}),
      };
      if (currentLoopFromRows > Number(displayLoopSummary.current_loop || 0)) {
        displayLoopSummary.current_loop = currentLoopFromRows;
      }
      if (
        loopStatusFromRows ||
        (currentLoopFromRows > 0 && displayLoopSummary.loop_status === "waiting_for_first_loop")
      ) {
        displayLoopSummary.loop_status = loopStatusFromRows || "running";
      }
      const detailHeader = (
        <CampaignDetailHeader
          key={selectedCampaign.id}
          campaign={{
            ...selectedCampaign,
            loopSummary: displayLoopSummary,
          }}
          resumeError={resumeError}
          resuming={resuming}
          onResume={() => handleResumeCampaign(selectedCampaign)}
          stopError={stopError}
          stopping={stopping}
          onStop={() => handleStopCampaign(selectedCampaign)}
          deleteError={deleteError}
          deleting={deleting}
          onDelete={() => handleDeleteCampaign(selectedCampaign)}
        />
      );

      if (alphasLoading) {
        return (
          <div style={{ padding: 20, display: "flex", flexDirection: "column", gap: 16 }}>
            {detailHeader}
            <LoadingState rows={4} cols={2} />
          </div>
        );
      }

      const isInProgress = isActiveCampaignStatus(selectedCampaign.status);

      const logsToggle = (
        <Button
          variant="ghost"
          onClick={() => setShowLogs((v) => !v)}
          style={{ fontSize: 11, alignSelf: "flex-start" }}
        >
          {showLogs ? "Hide logs" : "Show logs"}
        </Button>
      );

      if (isInProgress) {
        const hasLoopEvents = Object.keys(loops).length > 0;
        return (
          <div style={{ padding: 20, display: "flex", flexDirection: "column", gap: 16 }}>
            {detailHeader}
            {hasLoopEvents ? (
              <LoopProgressView loops={loops} campaignStatus={selectedCampaign.status} />
            ) : treeNodes.length > 0 ? (
              <DurableLoopSummary hypotheses={campaignHypotheses} />
            ) : (
              <LoopProgressView loops={loops} campaignStatus={selectedCampaign.status} />
            )}
            {treeNodes.length > 0 && (
              <CampaignTree
                nodes={treeNodes}
                onSelectAlpha={(a) => { setSelectedAlpha(a); setSelectedHypothesis(null); }}
                selectedAlphaId={selectedAlpha?.id ?? null}
                onSelectHypothesis={(node) => { setSelectedHypothesis(node); setSelectedAlpha(null); }}
                selectedHypothesisKey={selectedHypothesis?.hypothesis ?? null}
              />
            )}
            {selectedHypothesis && !selectedAlpha && (
              <HypothesisDetailPanel
                hypothesis={{
                  ...selectedHypothesis,
                  hypothesis_full: selectedHypothesis.hypothesis,
                }}
                onBack={() => setSelectedHypothesis(null)}
              />
            )}
            {logsToggle}
            {showLogs && (
              <CampaignLogsPanel
                jobId={selectedCampaign.id}
                status={selectedCampaign.status}
                onGone={clearCampaignSelection}
                initialLogs={campaignLogs}
                active={active}
              />
            )}
          </div>
        );
      }

      if (treeNodes.length === 0) {
        // When the backend reports an explicit empty-data signal (no loop
        // results AND no findings.tsv rows), surface its message verbatim;
        // otherwise fall back to the generic per-campaign empty state.
        const message =
          campaignMessage ?? `No hypotheses tested yet for ${selectedCampaign.id}.`;
        return (
          <div style={{ padding: 20, display: "flex", flexDirection: "column", gap: 16 }}>
            {detailHeader}
            <EmptyState message={message} />
            <CampaignLogsPanel
              jobId={selectedCampaign.id}
              status={selectedCampaign.status}
              onGone={clearCampaignSelection}
              initialLogs={campaignLogs}
              active={active}
            />
          </div>
        );
      }
      return (
        <div style={{ padding: 20, display: "flex", flexDirection: "column", gap: 16 }}>
          {detailHeader}
          <CampaignTree
            nodes={treeNodes}
            onSelectAlpha={(a) => { setSelectedAlpha(a); setSelectedHypothesis(null); }}
            selectedAlphaId={selectedAlpha?.id ?? null}
            onSelectHypothesis={(node) => { setSelectedHypothesis(node); setSelectedAlpha(null); }}
            selectedHypothesisKey={selectedHypothesis?.hypothesis ?? null}
          />
          {selectedHypothesis && !selectedAlpha && (
            <HypothesisDetailPanel
              hypothesis={{
                ...selectedHypothesis,
                hypothesis_full: selectedHypothesis.hypothesis,
              }}
              onBack={() => setSelectedHypothesis(null)}
            />
          )}
          {selectedAlpha && !selectedHypothesis && (
            <ReproduceBlock
              alpha={selectedAlpha}
              onBack={() => setSelectedAlpha(null)}
              debug={searchParams.get("debug") === "1"}
            />
          )}
          <CampaignLogsPanel
            jobId={selectedCampaign.id}
            status={selectedCampaign.status}
            onGone={clearCampaignSelection}
            initialLogs={campaignLogs}
            active={active}
          />
        </div>
      );
    }

    if (campaigns.length === 0) {
      return (
        <div style={{ display: "flex", flexDirection: "column" }}>
          <EmptyState
            message="No campaigns yet."
            action={{ label: "+ Mine new alpha", onClick: () => setShowLauncher(true) }}
          />
        </div>
      );
    }

    // Filter strip sits above the campaign list. The worldview-picker chip
    // has moved up into the page header (single source of worldview state);
    // this strip keeps only the "clear" button (when a worldview filter is
    // active) and the "Clear queued" affordance for stale campaign rows.
    const filterStrip = (
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: 10,
          padding: "12px 20px 4px",
          fontFamily: "var(--mono)",
          fontSize: 11,
          color: "var(--ink-fade)",
          textTransform: "uppercase",
          letterSpacing: 1,
        }}
      >
        {selectedWorldviewId && (
          <Button
            variant="ghost"
            onClick={() => setSelectedWorldviewId(null)}
          >
            clear
          </Button>
        )}
        {/* Wipe queued/unknown-status campaigns from the caller's registry.
            Useful after experimenting with the launcher leaves stale rows. */}
        <Button
          variant="ghost"
          size="sm"
          data-testid="clear-queued-btn"
          disabled={loading || clearing}
          onClick={async () => {
            setClearing(true);
            try {
              await clearQueuedCampaigns();
              await loadCampaigns();
            } catch (err) {
              setError(err);
            } finally {
              setClearing(false);
            }
          }}
        >
          {clearing ? "Clearing…" : "Clear queued"}
        </Button>
      </div>
    );

    return (
      <div style={{ display: "flex", flexDirection: "column" }}>
        {filterStrip}
        <CampaignList
          campaigns={sortedCampaigns}
          onSelect={(c) => {
            setSelectedAlpha(null);
            setSelectedHypothesis(null);
            selectByCampaign(c);
          }}
          sortKey={sortKey}
          sortDir={sortDir}
          onSort={handleSort}
          onResume={handleResumeCampaign}
          onStop={handleStopCampaign}
          onDelete={handleDeleteCampaign}
          lifecycleBusy={Boolean(resuming || stopping || deleting)}
        />
      </div>
    );
  })();

  return (
    <div
      ref={outerRef}
      style={{
        background: "var(--bg)",
        color: "var(--ink)",
        fontFamily: "var(--sans)",
        display: "flex",
        flexDirection: "column",
        minHeight: 600,
      }}
    >
      {header}
      <div>{body}</div>
    </div>
  );
}
