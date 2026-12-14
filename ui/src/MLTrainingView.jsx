import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import {
  fetchMLJob,
  fetchMLJobs,
  fetchMlCampaign,
  fetchMlCampaigns,
  fetchMlResearchRegistry,
  fetchWorldviews,
  launchMLTrain,
  startMlResearchCampaign,
  terminateMlResearchCampaign,
} from "./api";
import {
  EmptyState,
  ErrorState,
  LoadingState,
  SelectionBar,
} from "./components/molecules";
import { Button, Card, StatusPill, Kicker, ProgressBar } from "./components/atoms";
import MLTrainingProgress from "./components/MLTrainingProgress";
import MLTrainingResults from "./components/MLTrainingResults";
import MLTrainingForm from "./components/MLTrainingForm";
import MLTrainingTemplatesModal from "./components/MLTrainingTemplates";
import WorldviewChip from "./WorldviewChip";
import { URL_PARAM } from "./viewUrlParams";
import {
  STATUS_MAP as SHARED_STATUS_MAP,
  canonStatus as sharedCanonStatus,
  formatElapsed as sharedFormatElapsed,
  formatJobError as sharedFormatJobError,
  formatStartedShort as sharedFormatStartedShort,
  formatNum as sharedFormatNum,
  foldProgress as sharedFoldProgress,
  progressPct as sharedProgressPct,
  getValIc as sharedGetValIc,
  getIcir as sharedGetIcir,
  getRankIc as sharedGetRankIc,
  getHitRate as sharedGetHitRate,
  isRunning as sharedIsRunning,
} from "./components/mlTrainingHelpers";

const POLL_INTERVAL_MS = 5000;
const BOOTSTRAP_JOB_REFRESH_MS = 30000;
// Active-run log streaming: poll GET /api/ml/jobs/{id} every 3s and slice
// new lines from the returned logs array using a client-side cursor.
const LOG_POLL_INTERVAL_MS = 3000;
const LOG_LINE_CAP = 500;

// Status helpers and other ML-job derivations now live in
// ./components/mlTrainingHelpers — re-exported via aliases above. Re-bind
// to module-local names so the existing call sites keep working unchanged.
const STATUS_MAP = SHARED_STATUS_MAP;
const canonStatus = sharedCanonStatus;

const isRunning = sharedIsRunning;

function isPollableJobId(value) {
  if (typeof value !== "string") return false;
  const id = value.trim();
  if (!id) return false;
  return !["n/a", "na", "null", "undefined", "--"].includes(id.toLowerCase());
}

// Group canonical statuses into the filter-bar stages.
// Canonical → stage chip bucket. Anything not in this map falls to "complete"
// only if it's the literal "complete" / "deployed" status; otherwise it does
// not participate in any chip count except "all".
//
// "interrupted" is intentionally NOT bucketed into "failed": a SIGINT/restart
// is a warn-tone state (amber), not a red-tone failure. It still renders an
// amber StatusPill on the row itself; we just don't want it inflating the
// Failed chip count.
function stageBucket(rawStatus, job = undefined) {
  const s = canonStatus(rawStatus, job);
  if (s === "training" || s === "evaluating") return "training";
  if (s === "queued") return "queued";
  if (s === "complete" || s === "deployed") return "complete";
  if (s === "failed") return "failed";
  if (s === "archived") return "archived";
  if (s === "interrupted") return "interrupted";
  return null;
}

const formatStartedShort = sharedFormatStartedShort;
const formatElapsed = sharedFormatElapsed;
const formatNum = sharedFormatNum;
const formatJobError = sharedFormatJobError;
const getValIc = sharedGetValIc;
const getIcir = sharedGetIcir;
const getRankIc = sharedGetRankIc;
const getHitRate = sharedGetHitRate;
const foldProgress = sharedFoldProgress;
const progressPct = sharedProgressPct;

// Active-strip card extracted to ./components/MLTrainingProgress.jsx (imported
// as MLTrainingProgress above). Kept the original test-id contract intact.

// ---------- Log panel (used inline under the active-runs strip) ----------
function LogPanel({ jobId, logLines }) {
  const preRef = useRef(null);
  useEffect(() => {
    const el = preRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [logLines]);
  return (
    <pre
      ref={preRef}
      data-testid={`active-run-log-${jobId}`}
      style={{
        margin: "10px 0 0 0",
        maxHeight: 220,
        overflowY: "auto",
        fontFamily: "var(--mono)",
        fontSize: 11,
        lineHeight: 1.45,
        color: "var(--ink-dim)",
        background: "var(--bg-2, transparent)",
        border: "1px solid var(--stroke-ghost)",
        borderRadius: 4,
        padding: "8px 10px",
        whiteSpace: "pre-wrap",
        wordBreak: "break-word",
      }}
    >
      {logLines.length === 0 ? "— waiting for log lines —" : logLines.join("\n")}
    </pre>
  );
}

// MLFoldChart, FeatureImportanceList, MLRunTabs extracted to ./components/MLTrainingResults.jsx


const CAMPAIGN_POLL_INTERVAL_MS = 5000;
const CAMPAIGN_STATUS = Object.freeze({
  CANCELLED: "cancelled",
  COMPLETE: "complete",
  DRAFT: "draft",
  FAILED: "failed",
  RUNNING: "running",
  STARTED: "started",
  TERMINATED: "terminated",
});
const CAMPAIGN_TERMINAL_STATUSES = new Set([
  CAMPAIGN_STATUS.COMPLETE,
  CAMPAIGN_STATUS.FAILED,
  CAMPAIGN_STATUS.TERMINATED,
]);
const CAMPAIGN_VERDICT = Object.freeze({
  DISCARD: "DISCARD",
  FAILED: "FAILED",
  KEEP: "KEEP",
  NO_WINNER: "NO_WINNER",
  PENDING: "PENDING",
});
const ML_VERDICT_STATUS = Object.freeze({
  ACCEPTED: "accepted",
  REJECTED: "rejected",
  FAILED: "failed",
  PROMISING: "promising",
  NONE: "none",
  UNKNOWN: "unknown",
});
const RUN_KIND_CAMPAIGN = "ml_research_campaign";
const CAMPAIGN_RUN_ID_PREFIX = "ml-campaign-";
const ML_RESEARCH_LABEL_TYPE = "ml_research";
const ML_RESEARCH_ARCH = "agent_campaign";
const CAMPAIGN_TRAINING_RUN_ROLE = Object.freeze({
  EXPERIMENT: "experiment",
  FULL_TRAIN: "full_train",
  WINNER: "winner",
});

function _fmtMetric(value) {
  if (value === null || value === undefined) return "—";
  const num = Number(value);
  if (Number.isNaN(num)) return "—";
  return num.toFixed(4);
}

function _verdictStatus(verdict) {
  const v = String(verdict || "").toUpperCase();
  if (!v || v === CAMPAIGN_VERDICT.PENDING) return ML_VERDICT_STATUS.NONE;
  if (
    v === CAMPAIGN_VERDICT.KEEP ||
    v === "ALPHA_ACCEPTED" ||
    v === "ACCEPTED"
  ) {
    return ML_VERDICT_STATUS.ACCEPTED;
  }
  if (
    v === CAMPAIGN_VERDICT.DISCARD ||
    v === CAMPAIGN_VERDICT.NO_WINNER ||
    v === "REJECTED" ||
    v.startsWith("REJECT_")
  ) {
    return ML_VERDICT_STATUS.REJECTED;
  }
  if (v === CAMPAIGN_VERDICT.FAILED || v === "EVAL_FAIL") {
    return ML_VERDICT_STATUS.FAILED;
  }
  if (v === "PROMISING") return ML_VERDICT_STATUS.PROMISING;
  return ML_VERDICT_STATUS.UNKNOWN;
}

function _verdictTone(verdict) {
  const status = _verdictStatus(verdict);
  if (status === ML_VERDICT_STATUS.ACCEPTED) return "ok";
  if (
    status === ML_VERDICT_STATUS.REJECTED ||
    status === ML_VERDICT_STATUS.FAILED
  ) {
    return "danger";
  }
  return "info";
}

function _verdictLabel(verdict) {
  const status = _verdictStatus(verdict);
  if (status === ML_VERDICT_STATUS.ACCEPTED) return "Accepted";
  if (status === ML_VERDICT_STATUS.REJECTED) return "Rejected";
  if (status === ML_VERDICT_STATUS.FAILED) return "Failed";
  if (status === ML_VERDICT_STATUS.PROMISING) return "Promising";
  if (String(verdict || "").toUpperCase() === "PROPOSED") return "Proposed";
  if (status === ML_VERDICT_STATUS.NONE) return "No verdict yet";
  return String(verdict || "Unknown");
}

function _latestTimestamp(rows) {
  const values = rows
    .map((row) => row?.created_at || row?.started_at || row?.updated_at)
    .filter(Boolean)
    .sort();
  return values.length > 0 ? values[values.length - 1] : null;
}

function _campaignStatus(campaign, registryRows) {
  const rawStatus = String(campaign?.status || "").toLowerCase();
  if (rawStatus === CAMPAIGN_STATUS.STARTED) return CAMPAIGN_STATUS.RUNNING;
  if (rawStatus === CAMPAIGN_STATUS.TERMINATED) return CAMPAIGN_STATUS.CANCELLED;
  if (rawStatus) return rawStatus;
  if (
    registryRows.some(
      (row) =>
        String(row?.verdict || row?.status || "").toUpperCase() ===
        CAMPAIGN_VERDICT.PENDING,
    )
  ) {
    return CAMPAIGN_STATUS.RUNNING;
  }
  if (
    registryRows.some(
      (row) => String(row?.status || "").toUpperCase() === CAMPAIGN_VERDICT.FAILED,
    )
  ) {
    return CAMPAIGN_STATUS.FAILED;
  }
  return registryRows.length > 0 ? CAMPAIGN_STATUS.COMPLETE : CAMPAIGN_STATUS.DRAFT;
}

function _bestCampaignValIc(registryRows) {
  const values = registryRows
    .map((row) => Number(row?.metrics?.val_ic))
    .filter((value) => !Number.isNaN(value));
  return values.length > 0 ? Math.max(...values) : null;
}

function _rowJobId(row) {
  return String(row?.job_id || "").trim();
}

function _formatExperimentDelta(delta) {
  if (!delta || typeof delta !== "object" || Object.keys(delta).length === 0) return "—";
  return JSON.stringify(delta);
}

function _campaignTrainingRuns(campaign, registryRows, jobs) {
  const jobsById = new Map(
    (Array.isArray(jobs) ? jobs : [])
      .filter((job) => job?.job_id)
      .map((job) => [String(job.job_id), job]),
  );
  const seen = new Set();
  const runs = [];
  const addRun = (jobId, role, row = null) => {
    const normalized = String(jobId || "").trim();
    if (!normalized || seen.has(normalized)) return;
    seen.add(normalized);
    runs.push({
      job_id: normalized,
      role,
      row,
      job: jobsById.get(normalized) || null,
    });
  };
  registryRows.forEach((row) =>
    addRun(_rowJobId(row), CAMPAIGN_TRAINING_RUN_ROLE.EXPERIMENT, row),
  );
  addRun(campaign?.winner_job_id, CAMPAIGN_TRAINING_RUN_ROLE.WINNER);
  addRun(campaign?.full_train_job_id, CAMPAIGN_TRAINING_RUN_ROLE.FULL_TRAIN);
  return runs;
}

function _campaignExperimentHistory(campaign, registryRows) {
  const byId = new Map();
  const addRow = (row) => {
    if (!row || typeof row !== "object") return;
    const key = String(row.job_id || row.id || "").trim();
    if (!key) return;
    byId.set(key, row);
  };
  (Array.isArray(campaign?.experiment_history) ? campaign.experiment_history : []).forEach(addRow);
  registryRows.forEach(addRow);
  return Array.from(byId.values()).sort((a, b) =>
    String(a?.created_at || "").localeCompare(String(b?.created_at || "")),
  );
}

function _campaignReportedExperimentCount(campaign) {
  const counts = [
    campaign?.experiments_completed,
    campaign?.experiments_launched,
    campaign?.current_loop,
  ]
    .map((value) => Number(value))
    .filter((value) => Number.isFinite(value));
  return counts.length > 0 ? Math.max(...counts) : 0;
}

function _campaignExperimentProgress(campaign, rows) {
  const rowCount = Array.isArray(rows) ? rows.length : 0;
  const reportedCompleted = Number(campaign?.experiments_completed);
  const reportedLaunched = Number(campaign?.experiments_launched);
  return {
    completed: Number.isFinite(reportedCompleted) ? reportedCompleted : rowCount,
    launched: Number.isFinite(reportedLaunched) ? reportedLaunched : rowCount,
    reportedCount: _campaignReportedExperimentCount(campaign),
  };
}

function _campaignExperimentEmptyMessage(campaign, rows) {
  const progress = _campaignExperimentProgress(campaign, rows);
  if (progress.reportedCount > 0) {
    return `Experiment details are still syncing; the campaign reports ${progress.completed} / ${progress.launched} experiments complete.`;
  }
  return "No experiments recorded yet for this campaign.";
}

function _campaignTrainingEmptyMessage(campaign, trainingRuns) {
  if (trainingRuns.length > 0) return null;
  const status = canonStatus(_campaignStatus(campaign, []));
  const reportedCount = _campaignReportedExperimentCount(campaign);
  if (status === CAMPAIGN_STATUS.COMPLETE) {
    return "Final ML training job details are still syncing for this completed campaign.";
  }
  if (reportedCount > 0) {
    return "Training job details are still syncing for this campaign.";
  }
  return "No ML training job has been reported for this campaign yet.";
}

function buildCampaignRun({ campaign, registryRows, jobs = [] }) {
  const campaignId = String(campaign?.campaign_id || "").trim();
  if (!campaignId) return null;
  const experimentHistory = _campaignExperimentHistory(campaign, registryRows);
  return {
    job_id: `${CAMPAIGN_RUN_ID_PREFIX}${campaignId}`,
    run_kind: RUN_KIND_CAMPAIGN,
    name: `ML Research Campaign — ${campaignId}`,
    status: _campaignStatus(campaign, experimentHistory),
    started_at: campaign?.started_at || _latestTimestamp(experimentHistory),
    label_type: ML_RESEARCH_LABEL_TYPE,
    arch: ML_RESEARCH_ARCH,
    val_ic: _bestCampaignValIc(experimentHistory),
    worldview_id: campaign?.worldview_id,
    hypothesis: experimentHistory.map((row) => row?.hypothesis).filter(Boolean).join(" "),
    campaign,
    experiment_history: experimentHistory,
    training_runs: _campaignTrainingRuns(campaign, experimentHistory, jobs),
  };
}

function mergeCampaignRuns({ campaigns, currentCampaign, registryRows, jobs }) {
  const byCampaignId = new Map();
  (Array.isArray(campaigns) ? campaigns : []).forEach((campaign) => {
    const campaignId = String(campaign?.campaign_id || "").trim();
    if (!campaignId) return;
    byCampaignId.set(campaignId, {
      ...campaign,
      campaign_id: campaignId,
    });
  });
  if (currentCampaign?.campaign_id) {
    byCampaignId.set(currentCampaign.campaign_id, {
      ...byCampaignId.get(currentCampaign.campaign_id),
      ...currentCampaign,
    });
  }

  const rowsByCampaignId = new Map();
  registryRows.forEach((row) => {
    const campaignId = String(row?.campaign_id || "").trim();
    if (!campaignId) return;
    const bucket = rowsByCampaignId.get(campaignId) || [];
    bucket.push(row);
    rowsByCampaignId.set(campaignId, bucket);
  });

  const runs = [];
  byCampaignId.forEach((campaign, campaignId) => {
    const run = buildCampaignRun({
      campaign,
      registryRows: rowsByCampaignId.get(campaignId) || [],
      jobs,
    });
    if (run) runs.push(run);
  });

  return runs.sort((a, b) => (b.started_at || "").localeCompare(a.started_at || ""));
}

function isCampaignRun(run) {
  return run?.run_kind === RUN_KIND_CAMPAIGN;
}

function isSelectableRun(run) {
  return !isCampaignRun(run);
}

// MLResearchCampaignPanel owns the campaign start control and live status.
// Experiment history is rendered in the selected campaign run detail below.
function MLResearchCampaignPanel({
  activeWorldviewId,
  worldviews,
  worldviewId,
  onWorldviewIdChange,
  onRegistryRefresh,
  onCampaignChange,
}) {
  const [campaignId, setCampaignId] = useState(null);
  const [campaign, setCampaign] = useState(null);
  const [targetLoops, setTargetLoops] = useState(5);
  const [maxDays, setMaxDays] = useState(30);
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState(null);

  useEffect(() => {
    if (!worldviewId && activeWorldviewId) {
      onWorldviewIdChange(activeWorldviewId);
    }
  }, [activeWorldviewId, onWorldviewIdChange, worldviewId]);

  useEffect(() => {
    if (onCampaignChange) onCampaignChange(campaign);
  }, [campaign, onCampaignChange]);

  // Poll campaign status while a campaign is active. Stop polling once the
  // campaign reaches a terminal status (complete/failed/terminated).
  useEffect(() => {
    if (!campaignId) return undefined;
    let cancelled = false;
    let id = null;
    const tick = () => {
      fetchMlCampaign(campaignId)
        .then((data) => {
          if (cancelled || !data) return;
          setCampaign(data);
          if (onRegistryRefresh) onRegistryRefresh();
          if (CAMPAIGN_TERMINAL_STATUSES.has(data.status) && id !== null) {
            clearInterval(id);
            id = null;
          }
        })
        .catch(() => {});
    };
    tick();
    id = setInterval(tick, CAMPAIGN_POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      if (id !== null) clearInterval(id);
    };
  }, [campaignId, onRegistryRefresh]);

  const isRunningCampaign = campaign?.status === "running";

  const handleWorldviewChange = useCallback(
    (nextWorldviewId) => {
      onWorldviewIdChange(nextWorldviewId);
      setCampaignId(null);
      setCampaign(null);
    },
    [onWorldviewIdChange],
  );

  const handleStart = useCallback(() => {
    if (!worldviewId) {
      setStartError("Select a worldview first.");
      return;
    }
    setStarting(true);
    setStartError(null);
    startMlResearchCampaign({
      worldview_id: worldviewId,
      target_loops: Number(targetLoops),
      max_days_per_experiment: String(maxDays).trim() === '' ? null : Number(maxDays),
    })
      .then((data) => {
        setCampaignId(data.campaign_id);
        setCampaign({
          campaign_id: data.campaign_id,
          status: data.status || "running",
          worldview_id: worldviewId,
        });
        if (onRegistryRefresh) onRegistryRefresh();
      })
      .catch((err) => setStartError(String(err?.message || err)))
      .finally(() => setStarting(false));
  }, [worldviewId, targetLoops, maxDays]);

  const handleTerminate = useCallback(() => {
    if (!campaignId) return;
    terminateMlResearchCampaign(campaignId)
      .then(() => {
        setCampaign((prev) => (prev ? { ...prev, status: "terminated" } : prev));
      })
      .catch((err) => setStartError(String(err?.message || err)));
  }, [campaignId]);

  return (
    <div className="ml-campaign-section mb-16" data-testid="ml-campaign-section">
      <Card>
        <div className="row" style={{ justifyContent: "space-between", marginBottom: 12 }}>
          <Kicker>ML Research Campaign</Kicker>
          {campaign?.status && (
            <StatusPill status={campaign.status}>{campaign.status}</StatusPill>
          )}
        </div>

        {!isRunningCampaign ? (
          <div className="ml-campaign-start" data-testid="ml-campaign-start">
            <div className="row gap-8" style={{ flexWrap: "wrap", alignItems: "flex-end" }}>
              <label className="field">
                <span className="field-label">Worldview</span>
                <select
                  data-testid="ml-campaign-worldview"
                  value={worldviewId}
                  onChange={(e) => handleWorldviewChange(e.target.value)}
                >
                  <option value="">Select worldview…</option>
                  {worldviews.map((wv) => (
                    <option key={wv.id} value={wv.id}>
                      {wv.name || wv.id}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                <span className="field-label">Target loops</span>
                <input
                  data-testid="ml-campaign-loops"
                  type="number"
                  min={1}
                  max={100}
                  value={targetLoops}
                  onChange={(e) => setTargetLoops(e.target.value)}
                />
              </label>
              <label className="field">
                <span className="field-label">Max days / experiment</span>
                <input
                  data-testid="ml-campaign-maxdays"
                  type="number"
                  min={1}
                  placeholder="blank = unbounded"
                  value={maxDays}
                  onChange={(e) => setMaxDays(e.target.value)}
                />
              </label>
              <Button
                size="sm"
                variant="primary"
                data-testid="ml-campaign-start-btn"
                disabled={starting}
                onClick={handleStart}
              >
                {starting ? "Starting…" : "Start Campaign"}
              </Button>
            </div>
            {startError && (
              <div className="error-text" style={{ marginTop: 8 }}>
                {startError}
              </div>
            )}
          </div>
        ) : (
          <div className="ml-campaign-status" data-testid="ml-campaign-status">
            <div className="row gap-16" style={{ flexWrap: "wrap" }}>
              <div>
                <div className="muted mono" style={{ fontSize: 10 }}>
                  CURRENT LOOP
                </div>
                <div className="mono">
                  {campaign?.current_loop ?? 0} / {campaign?.target_loops ?? "?"}
                </div>
              </div>
              <div>
                <div className="muted mono" style={{ fontSize: 10 }}>
                  EXPERIMENTS LAUNCHED
                </div>
                <div className="mono">{campaign?.experiments_launched ?? 0}</div>
              </div>
              <div>
                <div className="muted mono" style={{ fontSize: 10 }}>
                  EXPERIMENTS COMPLETED
                </div>
                <div className="mono">{campaign?.experiments_completed ?? 0}</div>
              </div>
              {campaign?.full_train_job_id && (
                <div>
                  <div className="muted mono" style={{ fontSize: 10 }}>
                    FULL TRAIN JOB
                  </div>
                  <div className="mono">{campaign.full_train_job_id}</div>
                </div>
              )}
              {campaign?.strategy_id && (
                <div>
                  <div className="muted mono" style={{ fontSize: 10 }}>
                    STRATEGY
                  </div>
                  <div className="mono">{campaign.strategy_id}</div>
                </div>
              )}
            </div>
            <Button
              size="sm"
              variant="ghost"
              data-testid="ml-campaign-terminate-btn"
              onClick={handleTerminate}
              style={{ marginTop: 12 }}
            >
              Terminate
            </Button>
          </div>
        )}
      </Card>
    </div>
  );
}

function CampaignRunDetail({ run, onOpenTrainingRun }) {
  const campaign = run.campaign || {};
  const rows = Array.isArray(run.experiment_history) ? run.experiment_history : [];
  const trainingRuns = Array.isArray(run.training_runs) ? run.training_runs : [];
  const experimentProgress = _campaignExperimentProgress(campaign, rows);
  const experimentEmptyMessage = _campaignExperimentEmptyMessage(campaign, rows);
  const trainingEmptyMessage = _campaignTrainingEmptyMessage(campaign, trainingRuns);
  const [selectedTrainingJobId, setSelectedTrainingJobId] = useState(null);
  const [selectedJobDetail, setSelectedJobDetail] = useState(null);
  const [jobDetailLoading, setJobDetailLoading] = useState(false);
  const [jobDetailError, setJobDetailError] = useState(null);
  const selectedTrainingRun = trainingRuns.find(
    (item) => item.job_id === selectedTrainingJobId,
  );
  const selectedExperiment = selectedTrainingRun?.row || null;
  const selectedExperimentConfig = selectedExperiment?.experiment || {};
  const selectedDelta = selectedExperimentConfig?.delta || {};
  const selectedJob = selectedJobDetail || selectedTrainingRun?.job || null;
  const selectedLogs = Array.isArray(selectedJob?.logs) ? selectedJob.logs : [];
  const selectedError = selectedJob?.error || selectedTrainingRun?.job?.error;

  useEffect(() => {
    if (trainingRuns.length === 0) {
      setSelectedTrainingJobId(null);
      return;
    }
    if (selectedTrainingJobId && trainingRuns.some((item) => item.job_id === selectedTrainingJobId)) {
      return;
    }
    const active = trainingRuns.find((item) => isRunning(item.job || item.row || {}));
    setSelectedTrainingJobId((active || trainingRuns[0]).job_id);
  }, [selectedTrainingJobId, trainingRuns]);

  useEffect(() => {
    if (!selectedTrainingJobId) {
      setSelectedJobDetail(null);
      setJobDetailError(null);
      setJobDetailLoading(false);
      return undefined;
    }
    const localRun = trainingRuns.find((item) => item.job_id === selectedTrainingJobId);
    if (localRun && !localRun.job) {
      setSelectedJobDetail(null);
      setJobDetailError(null);
      setJobDetailLoading(false);
      return undefined;
    }
    let cancelled = false;
    setJobDetailLoading(true);
    setJobDetailError(null);
    fetchMLJob(selectedTrainingJobId)
      .then((data) => {
        if (cancelled) return;
        setSelectedJobDetail(data);
      })
      .catch((err) => {
        if (cancelled) return;
        setSelectedJobDetail(null);
        setJobDetailError(err?.message || String(err));
      })
      .finally(() => {
        if (!cancelled) setJobDetailLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedTrainingJobId, trainingRuns]);

  return (
    <div data-testid="ml-campaign-run-detail">
      <div className="row" style={{ justifyContent: "space-between", marginBottom: 14 }}>
        <div>
          <Kicker>Campaign Detail</Kicker>
          <h2 style={{ margin: "6px 0 0", fontSize: 20 }}>{run.name}</h2>
        </div>
        <StatusPill status={canonStatus(run.status)} />
      </div>

      <div className="grid-4" style={{ marginBottom: 18 }}>
        <div>
          <div className="muted mono" style={{ fontSize: 10 }}>WORLDVIEW</div>
          <div className="mono">{run.worldview_id || "—"}</div>
        </div>
        <div>
          <div className="muted mono" style={{ fontSize: 10 }}>LOOP</div>
          <div className="mono">
            {campaign.current_loop ?? "—"} / {campaign.target_loops ?? "—"}
          </div>
        </div>
        <div>
          <div className="muted mono" style={{ fontSize: 10 }}>EXPERIMENTS</div>
          <div className="mono">
            {experimentProgress.completed} / {experimentProgress.launched}
          </div>
        </div>
        <div>
          <div className="muted mono" style={{ fontSize: 10 }}>BEST VAL IC</div>
          <div className="mono">{_fmtMetric(run.val_ic)}</div>
        </div>
      </div>

      {(campaign.full_train_job_id || campaign.strategy_id) && (
        <div className="grid-2" style={{ marginBottom: 18 }}>
          <div>
            <div className="muted mono" style={{ fontSize: 10 }}>FULL TRAIN JOB</div>
            <div className="mono">{campaign.full_train_job_id || "—"}</div>
          </div>
          <div>
            <div className="muted mono" style={{ fontSize: 10 }}>STRATEGY</div>
            <div className="mono">{campaign.strategy_id || "—"}</div>
          </div>
        </div>
      )}

      <div data-testid="ml-campaign-experiment-history">
        <Kicker>Experiment History</Kicker>
        {rows.length === 0 ? (
          <div className="muted" style={{ marginTop: 8 }} data-testid="ml-registry-empty">
            {experimentEmptyMessage}
          </div>
        ) : (
          <table className="data-table" style={{ marginTop: 8 }}>
            <thead>
              <tr>
                <th>Hypothesis</th>
                <th>Delta</th>
                <th>val_ic</th>
                <th>icir</th>
                <th>hit_rate</th>
                <th>Training run</th>
                <th>Verdict</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => {
                const metrics = row.metrics || {};
                const delta = (row.experiment || {}).delta || {};
                const jobId = _rowJobId(row);
                const linkedRun = trainingRuns.find((item) => item.job_id === jobId);
                const linkedJob = linkedRun?.job;
                const rowSelected = Boolean(jobId && jobId === selectedTrainingJobId);
                return (
                  <tr
                    key={row.job_id || row.id}
                    className={`campaign-experiment-row ${rowSelected ? "selected" : ""}`}
                    data-testid={`ml-campaign-experiment-row-${row.job_id || row.id}`}
                    role={jobId ? "button" : undefined}
                    tabIndex={jobId ? 0 : undefined}
                    onClick={() => {
                      if (jobId) setSelectedTrainingJobId((prev) => prev === jobId ? null : jobId);
                    }}
                    onKeyDown={(event) => {
                      if (!jobId) return;
                      if (event.key === "Enter" || event.key === " ") {
                        event.preventDefault();
                        setSelectedTrainingJobId((prev) => prev === jobId ? null : jobId);
                      }
                    }}
                  >
                    <td title={row.hypothesis}>
                      {String(row.hypothesis || "").slice(0, 80) || "—"}
                    </td>
                    <td className="mono" style={{ fontSize: 10 }}>
                      {Object.keys(delta).length
                        ? JSON.stringify(delta).slice(0, 60)
                        : "—"}
                    </td>
                    <td className="mono">{_fmtMetric(metrics.val_ic)}</td>
                    <td className="mono">{_fmtMetric(metrics.icir)}</td>
                    <td className="mono">{_fmtMetric(metrics.hit_rate)}</td>
                    <td className="mono" style={{ fontSize: 10 }}>
                      {jobId ? (
                        <>
                          {jobId}
                          {linkedJob?.status ? ` · ${canonStatus(linkedJob.status)}` : ""}
                        </>
                      ) : (
                        "no training yet"
                      )}
                    </td>
                    <td>
                      <span
                        className={`pill ${_verdictTone(row.verdict)}`}
                        title={
                          _verdictStatus(row.verdict) === ML_VERDICT_STATUS.NONE
                            ? "This experiment has no recorded Accepted, Rejected, or Failed verdict yet. Check the campaign status and linked training run to see whether work is currently running."
                            : undefined
                        }
                      >
                        {_verdictLabel(row.verdict)}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>

      <div
        className="ml-campaign-training-runs"
        data-testid="ml-campaign-training-runs"
        style={{ marginTop: 18 }}
      >
        <Kicker>Training Runs</Kicker>
        {trainingRuns.length === 0 ? (
          <div className="muted" style={{ marginTop: 8 }}>
            {trainingEmptyMessage}
          </div>
        ) : (
          <div className="ml-campaign-run-log" data-testid="ml-campaign-run-log">
            <div
              className="row"
              style={{
                justifyContent: "space-between",
                gap: 12,
                marginTop: 10,
                alignItems: "flex-start",
              }}
            >
              <div style={{ minWidth: 0 }}>
                <div className="mono" style={{ fontSize: 12, fontWeight: 600 }}>
                  {selectedTrainingJobId || "—"}
                </div>
                <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                  {selectedJob?.phase || selectedTrainingRun?.job?.phase || "phase pending"} ·{" "}
                  {selectedJob?.status || selectedTrainingRun?.job?.status || "status pending"}
                </div>
              </div>
              {selectedTrainingJobId && (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => onOpenTrainingRun?.(selectedTrainingJobId)}
                >
                  Open run
                </Button>
              )}
            </div>
            {jobDetailError ? (
              <div className="muted" style={{ marginTop: 10 }}>
                Training job details are not available yet for this hypothesis.
              </div>
            ) : (
              <>
                {selectedExperiment && (
                  <div
                    className="ml-campaign-experiment-metadata"
                    data-testid="ml-campaign-experiment-metadata"
                    style={{ marginTop: 12 }}
                  >
                    <Kicker>Experiment Metadata</Kicker>
                    <div className="grid-3" style={{ marginTop: 8 }}>
                      <div>
                        <div className="muted mono" style={{ fontSize: 10 }}>FEATURE SOURCE</div>
                        <div className="mono">{selectedExperimentConfig.feature_source || "—"}</div>
                      </div>
                      <div>
                        <div className="muted mono" style={{ fontSize: 10 }}>LABEL</div>
                        <div className="mono">{selectedExperimentConfig.label_type || "—"}</div>
                      </div>
                      <div>
                        <div className="muted mono" style={{ fontSize: 10 }}>LOOKBACK</div>
                        <div className="mono">{selectedExperimentConfig.lookback_bars ?? "—"}</div>
                      </div>
                      <div>
                        <div className="muted mono" style={{ fontSize: 10 }}>TRAIN WINDOW</div>
                        <div className="mono">
                          {selectedExperimentConfig.train_start || "—"} →{" "}
                          {selectedExperimentConfig.train_end || "—"}
                        </div>
                      </div>
                      <div>
                        <div className="muted mono" style={{ fontSize: 10 }}>UNIVERSE</div>
                        <div className="mono">
                          {selectedExperimentConfig.universe_count ?? "—"} assets
                        </div>
                      </div>
                      <div>
                        <div className="muted mono" style={{ fontSize: 10 }}>ALPHA SIGNALS</div>
                        <div className="mono">
                          {Array.isArray(selectedExperimentConfig.alpha_signal_ids)
                            ? selectedExperimentConfig.alpha_signal_ids.length
                            : "—"}
                        </div>
                      </div>
                    </div>
                    <div style={{ marginTop: 10 }}>
                      <div className="muted mono" style={{ fontSize: 10 }}>HYPOTHESIS</div>
                      <div style={{ fontSize: 12, lineHeight: 1.45 }}>
                        {selectedExperiment.hypothesis || "—"}
                      </div>
                    </div>
                    <div style={{ marginTop: 10 }}>
                      <div className="muted mono" style={{ fontSize: 10 }}>DELTA</div>
                      <div className="mono" style={{ fontSize: 11, lineHeight: 1.45 }}>
                        {_formatExperimentDelta(selectedDelta)}
                      </div>
                    </div>
                  </div>
                )}
                <pre
                  data-testid="ml-campaign-training-log-lines"
                  style={{
                    margin: "10px 0 0",
                    maxHeight: 240,
                    overflowY: "auto",
                    fontFamily: "var(--mono)",
                    fontSize: 11,
                    lineHeight: 1.45,
                    color: "var(--ink-dim)",
                    background: "var(--bg-2, transparent)",
                    border: "1px solid var(--stroke-ghost)",
                    borderRadius: 4,
                    padding: "8px 10px",
                    whiteSpace: "pre-wrap",
                    wordBreak: "break-word",
                  }}
                >
                  {jobDetailLoading
                    ? "Loading training run logs..."
                    : selectedLogs.length > 0
                      ? selectedLogs.slice(-LOG_LINE_CAP).join("\n")
                      : selectedError
                        ? `[error] ${formatJobError(selectedError)}`
                        : "No log lines recorded yet for this training run."}
                </pre>
              </>
            )}
          </div>
        )}
      </div>
    </div>
  );
}


// ---------- Main MLTrainingView ----------
export default function MLTrainingView({ focusJobId, onFocusApplied } = {}) {
  const location = useLocation();
  const [jobs, setJobs] = useState([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(null);
  // ADR-211: GET /api/ml/jobs never blocks on durable I/O — a cold/evicted
  // scope returns hydrating=true with a partial/empty list instead. Drives a
  // loading state (not the empty state) and keeps the poll loop alive until
  // the background load lands.
  const [hydrating, setHydrating] = useState(false);
  const [selectedJobId, setSelectedJobId] = useState(null);
  const [showTemplates, setShowTemplates] = useState(false);
  const [showRunForm, setShowRunForm] = useState(false);
  const [runTemplateSource, setRunTemplateSource] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [launchError, setLaunchError] = useState(null);

  // Consume an external focus target (e.g. a routed ML job deep link). When the
  // parent sets focusJobId we mirror it into selectedJobId and immediately
  // clear the parent's copy via onFocusApplied so future in-view selections
  // are not clobbered on the next render.
  useEffect(() => {
    if (isPollableJobId(focusJobId)) {
      setSelectedJobId(focusJobId);
      if (onFocusApplied) onFocusApplied();
    }
  }, [focusJobId, onFocusApplied]);

  // Filter / sort state for the runs list.
  const [stage, setStage] = useState("all");
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState("recent");
  const [collapseArchived, setCollapseArchived] = useState(true);

  // Worldview data feeds the agent-campaign starter.
  const [worldviews, setWorldviews] = useState([]);
  const [campaignWorldviewId, setCampaignWorldviewId] = useState("");
  const [currentCampaign, setCurrentCampaign] = useState(null);
  const [mlCampaigns, setMlCampaigns] = useState([]);
  const [researchRegistry, setResearchRegistry] = useState([]);
  const activeWorldviewId = useMemo(() => {
    const hashQuery =
      typeof window !== "undefined" ? window.location.hash.split("?")[1] || "" : "";
    const params = new URLSearchParams(location.search || hashQuery);
    return params.get(URL_PARAM.WORLDVIEW_ID) || worldviews[0]?.id || "";
  }, [location.pathname, location.search, worldviews]);

  useEffect(() => {
    if (!campaignWorldviewId && activeWorldviewId) {
      setCampaignWorldviewId(activeWorldviewId);
    }
  }, [activeWorldviewId, campaignWorldviewId]);

  const registryWorldviewId = campaignWorldviewId || activeWorldviewId;

  const loadResearchRegistry = useCallback(() => {
    if (!registryWorldviewId) {
      setResearchRegistry([]);
      return;
    }
    fetchMlResearchRegistry(registryWorldviewId)
      .then((data) => {
        const rows = Array.isArray(data?.hypotheses) ? data.hypotheses : [];
        if (mountedRef.current) setResearchRegistry(rows);
      })
      .catch(() => {
        if (mountedRef.current) setResearchRegistry([]);
      });
  }, [registryWorldviewId]);

  const loadMlCampaigns = useCallback(() => {
    if (!registryWorldviewId) {
      setMlCampaigns([]);
      return;
    }
    fetchMlCampaigns(registryWorldviewId)
      .then((data) => {
        const rows = Array.isArray(data?.campaigns)
          ? data.campaigns
          : Array.isArray(data)
            ? data
            : [];
        if (mountedRef.current) setMlCampaigns(rows);
      })
      .catch((err) => {
        if (mountedRef.current) {
          setLoadError(err?.message || String(err));
        }
      });
  }, [registryWorldviewId]);

  const openTrainingComposer = useCallback(
    (source = null) => {
      const baseSource = {
        ...(source || {}),
        worldview_id: source?.worldview_id || registryWorldviewId,
      };
      setRunTemplateSource(baseSource);
      setLaunchError(null);
      setShowRunForm(true);
    },
    [registryWorldviewId],
  );

  const handleUseTemplate = useCallback(
    (template) => {
      setShowTemplates(false);
      openTrainingComposer(template);
    },
    [openTrainingComposer],
  );

  // Active Runs log streaming state.
  const [activeLogJob, setActiveLogJob] = useState(null);
  const [logLines, setLogLines] = useState([]);
  const logCursorRef = useRef(0);
  const logTimerRef = useRef(null);
  const [nowMs, setNowMs] = useState(() => Date.now());

  // Bulk selection — multi-select + cancel/delete actions. The header
  // checkbox toggles every currently-filtered row; clicking a single row's
  // checkbox only flips that row's membership (row-body clicks still drive
  // the detail-view selection, untouched here).
  const [selectedIds, setSelectedIds] = useState(() => new Set());
  const clearSelection = useCallback(() => setSelectedIds(new Set()), []);
  const toggleSelected = useCallback((jobId) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(jobId)) next.delete(jobId);
      else next.add(jobId);
      return next;
    });
  }, []);
  const toggleSelectAll = useCallback((filteredRows) => {
    setSelectedIds((prev) => {
      const selectableRows = filteredRows.filter((run) => isSelectableRun(run));
      const allSelected =
        selectableRows.length > 0 && selectableRows.every((j) => prev.has(j.job_id));
      if (allSelected) {
        const next = new Set(prev);
        selectableRows.forEach((j) => next.delete(j.job_id));
        return next;
      }
      const next = new Set(prev);
      selectableRows.forEach((j) => next.add(j.job_id));
      return next;
    });
  }, []);

  // Header indeterminate checkbox — ref + effect to mirror the partial state.
  const headerCheckboxRef = useRef(null);

  const mountedRef = useRef(true);
  const pollTimerRef = useRef(null);
  const bootstrapPollTimerRef = useRef(null);

  useEffect(() => {
    loadResearchRegistry();
    loadMlCampaigns();
  }, [loadMlCampaigns, loadResearchRegistry]);

  const loadJobs = useCallback(async () => {
    try {
      const resp = await fetchMLJobs({ logoutOnUnauthorized: false });
      if (!mountedRef.current) return;
      const list = Array.isArray(resp?.jobs) ? resp.jobs : [];
      // Stable ordering: active jobs first, then by started_at descending.
      list.sort((a, b) => {
        const ar = isRunning(a) ? 0 : 1;
        const br = isRunning(b) ? 0 : 1;
        if (ar !== br) return ar - br;
        return (b.started_at || "").localeCompare(a.started_at || "");
      });
      setJobs(list);
      setLoadError(null);
      setHydrating(Boolean(resp?.hydrating));
    } catch (err) {
      // A failed fetch says nothing about hydration state — leave it as-is
      // rather than flipping it based on a request error.
      if (mountedRef.current) setLoadError(err.message || String(err));
    } finally {
      if (mountedRef.current) setLoading(false);
    }
  }, []);

  const refreshJob = useCallback(async (jobId) => {
    if (!isPollableJobId(jobId)) return;
    const data = await fetchMLJob(jobId).catch(() => null);
    if (!mountedRef.current || !data) return;
    setJobs((prev) =>
      prev.map((j) => {
        if (j.job_id !== jobId) return j;
        // Guard against the detail endpoint downgrading a terminal status
        // (complete / deployed / failed) back to an in-flight one. The list
        // endpoint is the source of truth for status transitions; refreshJob
        // is only meant to enrich the in-flight job with fold/curve detail.
        const prevTerminal = !isRunning(j);
        if (prevTerminal && isRunning(data)) {
          return { ...j, ...data, status: j.status };
        }
        return { ...j, ...data };
      }),
    );
  }, []);

  const setComposer = useCallback((value) => {
    if (value === null) setShowRunForm(false);
  }, []);

  const handleLaunch = useCallback(
    async (payload) => {
      if (submitting) return;
      setSubmitting(true);
      setLaunchError(null);
      try {
        const resp = await launchMLTrain(payload);
        if (!mountedRef.current) return;
        const newJob = {
          ...payload,
          ...resp,
          job_id: resp.job_id,
          status: resp.status || "running",
        };
        setJobs((prev) => [newJob, ...prev.filter((j) => j.job_id !== resp.job_id)]);
        setComposer(null);
        setRunTemplateSource(null);
        setSelectedJobId(null);
        if (resp?.job_id) refreshJob(resp.job_id);
      } catch (err) {
        if (mountedRef.current) setLaunchError(err?.message || String(err));
      } finally {
        if (mountedRef.current) setSubmitting(false);
      }
    },
    [submitting, refreshJob],
  );

  // Bootstrap on mount.
  useEffect(() => {
    mountedRef.current = true;
    loadJobs();
    const bootstrapStartedAt = Date.now();
    bootstrapPollTimerRef.current = setInterval(() => {
      if (!mountedRef.current) return;
      if (Date.now() - bootstrapStartedAt > BOOTSTRAP_JOB_REFRESH_MS) {
        clearInterval(bootstrapPollTimerRef.current);
        bootstrapPollTimerRef.current = null;
        return;
      }
      loadJobs();
    }, POLL_INTERVAL_MS);
    // Worldviews are cached by the api helper and feed the ML research
    // campaign selector.
    fetchWorldviews()
      .then((list) => {
        if (!mountedRef.current) return;
        const arr = Array.isArray(list)
          ? list
          : Array.isArray(list?.worldviews)
            ? list.worldviews
            : [];
        setWorldviews(arr);
      })
      .catch(() => {
        // Non-fatal — the campaign panel renders its explicit selector state.
      });
    return () => {
      mountedRef.current = false;
      if (pollTimerRef.current) {
        clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
      if (bootstrapPollTimerRef.current) {
        clearInterval(bootstrapPollTimerRef.current);
        bootstrapPollTimerRef.current = null;
      }
      if (logTimerRef.current) {
        clearTimeout(logTimerRef.current);
        logTimerRef.current = null;
      }
    };
  }, [loadJobs]);

  // Active jobs subset, re-derived whenever the jobs list changes.
  const activeJobs = useMemo(
    () => jobs.filter((j) => isRunning(j)),
    [jobs],
  );

  const campaignRuns = useMemo(() => {
    return mergeCampaignRuns({
      campaigns: mlCampaigns,
      currentCampaign,
      registryRows: researchRegistry,
      worldviewId: registryWorldviewId,
      jobs,
    });
  }, [currentCampaign, jobs, mlCampaigns, registryWorldviewId, researchRegistry]);

  const runs = useMemo(() => [...jobs, ...campaignRuns], [campaignRuns, jobs]);

  // 1Hz elapsed-time tick while the active strip is visible.
  useEffect(() => {
    if (activeJobs.length === 0) return undefined;
    const t = setInterval(() => {
      if (mountedRef.current) setNowMs(Date.now());
    }, 1000);
    return () => clearInterval(t);
  }, [activeJobs.length]);

  // Collapse log if currently expanded job left the active set.
  useEffect(() => {
    if (!activeLogJob) return;
    const stillActive = activeJobs.some((j) => j.job_id === activeLogJob);
    if (!stillActive) setActiveLogJob(null);
  }, [activeJobs, activeLogJob]);

  // Stable ref mirror so the poll loop can detect job switches without
  // capturing a stale closure value.
  const activeLogJobRef = useRef(activeLogJob);
  useEffect(() => {
    activeLogJobRef.current = activeLogJob;
  }, [activeLogJob]);

  // Log polling for the expanded active job.
  useEffect(() => {
    if (logTimerRef.current) {
      clearTimeout(logTimerRef.current);
      logTimerRef.current = null;
    }
    logCursorRef.current = 0;
    setLogLines([]);

    if (!isPollableJobId(activeLogJob)) return undefined;

    const ownedJob = activeLogJob;
    let cancelled = false;

    const schedule = () => {
      logTimerRef.current = setTimeout(poll, LOG_POLL_INTERVAL_MS);
    };

    const poll = async () => {
      if (cancelled || !mountedRef.current) return;
      if (activeLogJobRef.current !== ownedJob) return;
      const cursor = logCursorRef.current;
      try {
        const job = await fetchMLJob(ownedJob);
        if (cancelled || !mountedRef.current) return;
        if (activeLogJobRef.current !== ownedJob) return;
        const allLogs = Array.isArray(job?.logs) ? job.logs : [];
        if (allLogs.length < cursor) {
          logCursorRef.current = 0;
          setLogLines([]);
        } else {
          const newLines = allLogs.slice(cursor);
          logCursorRef.current = allLogs.length;
          if (newLines.length > 0) {
            setLogLines((prev) => {
              const merged = prev.concat(newLines);
              return merged.length > LOG_LINE_CAP
                ? merged.slice(merged.length - LOG_LINE_CAP)
                : merged;
            });
          }
        }
      } catch (_err) {
        // Network blip — let the next scheduled tick retry.
      }
      schedule();
    };

    poll();
    return () => {
      cancelled = true;
      if (logTimerRef.current) {
        clearTimeout(logTimerRef.current);
        logTimerRef.current = null;
      }
    };
  }, [activeLogJob]); // eslint-disable-line react-hooks/exhaustive-deps

  // 5s polling of the jobs list when anything is in-flight.
  useEffect(() => {
    // Pass j.status (not j) deliberately: interrupted jobs (status="running",
    // error=sentinel) should keep the poll loop alive so the next loadJobs()
    // tick discovers their terminal state. Sentinel detection only matters for
    // the display path, not the polling gate. ``hydrating`` also keeps the
    // loop alive (ADR-211): a scope that hasn't finished its background
    // durable load yet has zero running jobs by definition, but is not done.
    const anyRunning = jobs.some((j) => isRunning(j.status)) || hydrating;
    if (!anyRunning) {
      if (pollTimerRef.current) {
        clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
      return undefined;
    }
    if (pollTimerRef.current) return undefined;
    pollTimerRef.current = setInterval(() => {
      loadJobs();
      if (selectedJobId) refreshJob(selectedJobId);
    }, POLL_INTERVAL_MS);
    return () => {
      if (pollTimerRef.current) {
        clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
    };
  }, [jobs, hydrating, selectedJobId, loadJobs, refreshJob]);

  // Stage chip counts — recomputed on every run change.
  const counts = useMemo(() => {
    const c = {
      all: runs.length,
      training: 0,
      queued: 0,
      complete: 0,
      failed: 0,
      archived: 0,
      interrupted: 0,
    };
    for (const j of runs) {
      const b = stageBucket(j.status, j);
      if (b && c[b] != null) c[b] += 1;
    }
    return c;
  }, [runs]);

  // Filtered + sorted run list for the left panel.
  const filtered = useMemo(() => {
    let rows = runs;
    if (stage !== "all") rows = rows.filter((j) => stageBucket(j.status, j) === stage);
    if (collapseArchived && stage === "all") {
      rows = rows.filter((j) => stageBucket(j.status, j) !== "archived");
    }
    if (query.trim()) {
      const q = query.toLowerCase();
      rows = rows.filter((j) => {
        const id = (j.job_id || "").toLowerCase();
        const name = (j.name || "").toLowerCase();
        const tgt = (j.label_type || "").toLowerCase();
        const ar = (j.arch || "").toLowerCase();
        const hypothesis = (j.hypothesis || "").toLowerCase();
        return (
          id.includes(q) ||
          name.includes(q) ||
          tgt.includes(q) ||
          ar.includes(q) ||
          hypothesis.includes(q)
        );
      });
    }
    const stageOrder = {
      training: 0,
      queued: 1,
      complete: 2,
      failed: 3,
      interrupted: 4,
      archived: 5,
    };
    rows = [...rows].sort((a, b) => {
      if (sort === "ic") {
        const ai = getValIc(a);
        const bi = getValIc(b);
        return (bi == null ? -Infinity : bi) - (ai == null ? -Infinity : ai);
      }
      if (sort === "name") {
        return (a.name || a.job_id || "").localeCompare(
          b.name || b.job_id || "",
        );
      }
      const so =
        (stageOrder[stageBucket(a.status, a)] ?? 9) -
        (stageOrder[stageBucket(b.status, b)] ?? 9);
      if (so !== 0) return so;
      return (b.started_at || "").localeCompare(a.started_at || "");
    });
    return rows;
  }, [runs, stage, query, sort, collapseArchived]);

  const selectableFiltered = useMemo(
    () => filtered.filter((run) => isSelectableRun(run)),
    [filtered],
  );

  // Prune bulk-selected ids that are no longer in the filtered set — e.g.
  // when the user changes the stage filter or types in the search box, ids
  // that became hidden must drop out of the selection so the SelectionBar
  // count never lies about what's visible.
  useEffect(() => {
    setSelectedIds((prev) => {
      if (prev.size === 0) return prev;
      const visible = new Set(selectableFiltered.map((j) => j.job_id));
      const next = new Set();
      prev.forEach((id) => {
        if (visible.has(id)) next.add(id);
      });
      return next.size === prev.size ? prev : next;
    });
  }, [selectableFiltered]);

  // Header select-all flags + indeterminate mirror.
  const allFilteredSelected =
    selectableFiltered.length > 0 &&
    selectableFiltered.every((j) => selectedIds.has(j.job_id));
  const someFilteredSelected =
    !allFilteredSelected && selectableFiltered.some((j) => selectedIds.has(j.job_id));
  useEffect(() => {
    if (headerCheckboxRef.current) {
      headerCheckboxRef.current.indeterminate = someFilteredSelected;
    }
  }, [someFilteredSelected, allFilteredSelected]);

  // Initialise selection once jobs arrive.
  useEffect(() => {
    if (selectedJobId) return;
    if (runs.length === 0) return;
    setSelectedJobId(runs[0].job_id);
  }, [runs, selectedJobId]);

  const selectedJob = useMemo(
    () => runs.find((j) => j.job_id === selectedJobId) || null,
    [runs, selectedJobId],
  );

  const handleToggleActiveLog = useCallback((jobId) => {
    if (!isPollableJobId(jobId)) return;
    setActiveLogJob((prev) => (prev === jobId ? null : jobId));
  }, []);

  const handleSelectRun = useCallback((jobId) => {
    if (!isPollableJobId(jobId)) return;
    setSelectedJobId(jobId);
    const run = runs.find((j) => j.job_id === jobId);
    if (!isCampaignRun(run)) refreshJob(jobId);
  }, [refreshJob, runs]);

  // ---------- Render ----------
  const trainingCount = activeJobs.filter(
    (j) => canonStatus(j.status) === "training" || canonStatus(j.status) === "evaluating",
  ).length;
  const queuedCount = activeJobs.filter(
    (j) => canonStatus(j.status) === "queued",
  ).length;
  const workerPoolBusy = activeJobs.length;
  const workerPoolTotal = 4;

  return (
    <div
      className="view"
      data-testid="ml-training-view"
      data-screen-label="ML Research"
    >
      <div className="view-header">
        <div>
          <h1 className="view-title">ML Research</h1>
          <div className="view-subtitle">
            Monitor MCP-started ML research campaigns and training results.
          </div>
        </div>
        <div className="view-actions">
          <WorldviewChip worldview_id={activeWorldviewId || undefined} />
          <div className="mcp-action-note" role="note">
            Start ML work through MCP tools <code>get_ml_training_setup</code> and{" "}
            <code>start_ml_research_campaign</code>.
          </div>
        </div>
      </div>

      {showTemplates && (
        <MLTrainingTemplatesModal
          onClose={() => setShowTemplates(false)}
          onUseTemplate={handleUseTemplate}
        />
      )}

      {showRunForm && (
        <MLTrainingForm
          mode="new"
          source={runTemplateSource || { worldview_id: registryWorldviewId }}
          worldviews={
            worldviews.length > 0
              ? worldviews
              : registryWorldviewId
                ? [{ id: registryWorldviewId, name: registryWorldviewId }]
                : []
          }
          alphaPool={[]}
          alphaPoolLoading={false}
          availableInstruments={[]}
          onClose={() => {
            setShowRunForm(false);
            setRunTemplateSource(null);
            setLaunchError(null);
          }}
          onSubmit={handleLaunch}
          submitting={submitting}
          launchError={launchError}
        />
      )}

      <Card className="mb-16">
        <div className="row" style={{ justifyContent: "space-between", marginBottom: 8 }}>
          <Kicker>ML Research Campaign</Kicker>
          <StatusPill status="info">MCP controlled</StatusPill>
        </div>
        <div className="muted" style={{ fontSize: 13, lineHeight: 1.5 }}>
          Use your MCP client to run <code>get_ml_training_setup</code>, then
          <code> start_ml_research_campaign</code>. Campaign progress, spawned
          training runs, and results appear here after the server records them.
        </div>
      </Card>

      {/* Active runs strip — visible only when in-flight jobs exist */}
      {activeJobs.length > 0 && (
        <div
          className="active-runs-strip mb-16"
          data-testid="active-runs-section"
        >
          <div
            className="row"
            style={{ justifyContent: "space-between", marginBottom: 10 }}
          >
            <div className="row gap-8">
              <Kicker>Active Runs · {activeJobs.length} running</Kicker>
              <span className="pill warn">
                <span className="pill-dot" />
                {trainingCount} TRAINING
              </span>
              {queuedCount > 0 && (
                <span className="pill info">
                  <span className="pill-dot" />
                  {queuedCount} QUEUED
                </span>
              )}
            </div>
            <span className="muted mono" style={{ fontSize: 10 }}>
              WORKER POOL · {workerPoolBusy} of {workerPoolTotal} busy
            </span>
          </div>
          <div className="grid-4">
            {activeJobs.slice(0, 4).map((j) => (
              <MLTrainingProgress
                key={j.job_id}
                job={j}
                selected={j.job_id === selectedJobId}
                onClick={() => {
                  setSelectedJobId(j.job_id);
                  handleToggleActiveLog(j.job_id);
                }}
                nowMs={nowMs}
              />
            ))}
          </div>
          {activeLogJob && (
            <div style={{ marginTop: 12 }}>
              <LogPanel jobId={activeLogJob} logLines={logLines} />
            </div>
          )}
        </div>
      )}

      {/* Filter bar */}
      <div className="filter-bar mb-16">
        <div className="row gap-6" style={{ flexWrap: "wrap" }}>
          {[
            { id: "all", label: "All", count: counts.all },
            { id: "training", label: "Training", count: counts.training },
            { id: "queued", label: "Queued", count: counts.queued },
            { id: "complete", label: "Complete", count: counts.complete },
            { id: "failed", label: "Failed", count: counts.failed },
            { id: "archived", label: "Archived", count: counts.archived },
            { id: "interrupted", label: "Interrupted", count: counts.interrupted },
          ].map((s) => (
            <button
              key={s.id}
              type="button"
              className={`status-chip ${stage === s.id ? "active" : ""}`}
              onClick={() => setStage(s.id)}
            >
              {s.label}
              <span className="status-chip-count">{s.count}</span>
            </button>
          ))}
        </div>
        <div className="grow" />
        <div className="input-search" style={{ minWidth: 280 }}>
          <span className="input-search-icon">⌕</span>
          <input
            placeholder="filter by id, target, arch…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
        <select
          className="select"
          value={sort}
          onChange={(e) => setSort(e.target.value)}
        >
          <option value="recent">Recent</option>
          <option value="ic">Val IC ↓</option>
          <option value="name">Name</option>
        </select>
      </div>

      {/* Loading / error / empty states above the grid */}
      {loading && runs.length === 0 && <LoadingState rows={5} cols={3} />}
      {/* ADR-211: an empty-but-hydrating response means the background
          durable load hasn't landed yet, not "no runs exist" — show the
          loading state (the poll loop above keeps re-fetching) instead of
          falling through to the empty state. */}
      {!loading && hydrating && runs.length === 0 && <LoadingState rows={5} cols={3} />}
      {loadError && (
        <ErrorState
          error={formatJobError(loadError, "Unable to load ML training jobs")}
          onRetry={() => {
            setLoading(true);
            setLoadError(null);
            loadJobs();
          }}
        />
      )}
      {!loading && !loadError && !hydrating && runs.length === 0 && (
        <EmptyState
          message="No training runs yet. Start an ML research campaign through MCP, then monitor generated candidates here."
        />
      )}

      {!loadError && runs.length > 0 && (
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "300px 1fr",
            gap: 16,
            alignItems: "flex-start",
          }}
        >
          {/* Runs list */}
          <div
            style={{
              display: "flex",
              flexDirection: "column",
              maxHeight: 760,
              overflow: "hidden",
              border: "1px solid var(--line)",
              borderRadius: "var(--r-md)",
            }}
          >
            <div
              className="row"
              style={{
                padding: "14px 18px",
                borderBottom: "1px solid var(--line)",
                justifyContent: "space-between",
                flexShrink: 0,
              }}
            >
              <div className="row gap-10" style={{ alignItems: "center" }}>
                <input
                  ref={headerCheckboxRef}
                  type="checkbox"
                  data-testid="ml-select-all-checkbox"
                  aria-label="select all visible runs"
                  checked={allFilteredSelected}
                  disabled={selectableFiltered.length === 0}
                  onChange={() => toggleSelectAll(filtered)}
                  style={{ cursor: "pointer" }}
                />
                <Kicker>Runs</Kicker>
              </div>
              <span className="muted mono" style={{ fontSize: 10 }}>
                {filtered.length} of {runs.length}
              </span>
            </div>
            <div style={{ overflowY: "auto", flex: 1 }}>
              {filtered.length === 0 && (
                <div
                  className="muted"
                  style={{
                    padding: "60px 24px",
                    textAlign: "center",
                    fontSize: 13,
                  }}
                >
                  No runs match this filter.
                </div>
              )}
              {filtered.map((j) => {
                const status = canonStatus(j.status, j);
                const ic = getValIc(j);
                const pct = progressPct(j);
                const fp = foldProgress(j);
                const job = j;
                const epochLabel =
                  fp.total != null ? `${fp.current} / ${fp.total}` : `${fp.current}`;
                const isSelected = j.job_id === selectedJobId;
                const isChecked = selectedIds.has(j.job_id);
                const isSelectable = isSelectableRun(j);
                const rowClassName = [
                  "run-row",
                  isSelected ? "selected" : "",
                  isSelectable ? "" : "campaign-run-row",
                ]
                  .filter(Boolean)
                  .join(" ");
                return (
                  <div
                    key={j.job_id}
                    className={rowClassName}
                    data-testid={`run-row-${j.job_id}`}
                    role={isSelectable ? undefined : "button"}
                    tabIndex={isSelectable ? undefined : 0}
                    aria-label={isSelectable ? undefined : `open details for ${j.name || j.job_id}`}
                    onClick={() => handleSelectRun(j.job_id)}
                    onKeyDown={(event) => {
                      if (isSelectable) return;
                      if (event.key === "Enter" || event.key === " ") {
                        event.preventDefault();
                        handleSelectRun(j.job_id);
                      }
                    }}
                  >
                    {isSelectable ? (
                      <input
                        type="checkbox"
                        data-testid={`run-row-checkbox-${j.job_id}`}
                        aria-label={`select run ${j.name || j.job_id}`}
                        checked={isChecked}
                        onClick={(e) => e.stopPropagation()}
                        onChange={() => toggleSelected(j.job_id)}
                        style={{
                          marginTop: 4,
                          cursor: "pointer",
                          flexShrink: 0,
                        }}
                      />
                    ) : (
                      <span
                        className="run-row-detail-control"
                        data-testid={`run-row-detail-${j.job_id}`}
                        title="Open campaign detail"
                        aria-hidden="true"
                      >
                        &gt;
                      </span>
                    )}
                    <div className="grow" style={{ minWidth: 0 }}>
                      <div
                        className="row gap-10"
                        style={{ alignItems: "center" }}
                      >
                        <span
                          className="mono"
                          style={{
                            fontSize: 13,
                            fontWeight: isSelected ? 600 : 500,
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            whiteSpace: "nowrap",
                            flex: 1,
                            minWidth: 0,
                          }}
                        >
                          {job.name || job.job_id}
                        </span>
                        <StatusPill status={status} />
                      </div>
                      <div
                        className="row gap-8"
                        style={{
                          fontSize: 11.5,
                          color: "var(--ink-3)",
                          marginTop: 6,
                          fontFamily: "var(--mono)",
                        }}
                      >
                        <span>{j.arch || "—"}</span>
                        <span style={{ opacity: 0.5 }}>·</span>
                        <span>{j.label_type || "—"}</span>
                        <span style={{ opacity: 0.5 }}>·</span>
                        <span>{formatStartedShort(j.started_at)}</span>
                      </div>
                      {status === "training" && (
                        <div
                          className="row gap-10"
                          style={{ alignItems: "center", marginTop: 10 }}
                        >
                          <div style={{ flex: 1 }}>
                            <ProgressBar value={pct} max={100} tone="warn" />
                          </div>
                          <span
                            className="mono muted"
                            style={{ fontSize: 10.5 }}
                          >
                            {epochLabel}
                          </span>
                        </div>
                      )}
                      {status === "failed" && j.error && (
                        <div
                          className="mono"
                          style={{
                            fontSize: 11,
                            color: "var(--down)",
                            marginTop: 8,
                            opacity: 0.85,
                            lineHeight: 1.4,
                          }}
                        >
                          {formatJobError(j.error).slice(0, 200)}
                        </div>
                      )}
                    </div>
                    <div
                      className="col"
                      style={{
                        alignItems: "flex-end",
                        flexShrink: 0,
                        marginLeft: 14,
                      }}
                    >
                      <span
                        className="mono"
                        style={{
                          fontSize: 14,
                          fontWeight: 600,
                          color: ic != null ? "var(--ink)" : "var(--ink-4)",
                        }}
                      >
                        {ic != null ? ic.toFixed(3) : "—"}
                      </span>
                      <span
                        className="muted mono"
                        style={{
                          fontSize: 9.5,
                          letterSpacing: "0.14em",
                          marginTop: 2,
                        }}
                      >
                        VAL IC
                      </span>
                    </div>
                  </div>
                );
              })}
              {stage === "all" && collapseArchived && counts.archived > 0 && (
                <div
                  className="run-row"
                  style={{
                    justifyContent: "center",
                    color: "var(--ink-3)",
                    fontSize: 12,
                    cursor: "pointer",
                    padding: 14,
                  }}
                  onClick={() => setCollapseArchived(false)}
                >
                  ↓ Show {counts.archived} archived
                </div>
              )}
            </div>
          </div>

          {/* Run detail */}
          <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
            {selectedJob && isCampaignRun(selectedJob) ? (
              <Card>
                <CampaignRunDetail run={selectedJob} onOpenTrainingRun={handleSelectRun} />
              </Card>
            ) : selectedJob ? (
              <MLTrainingResults
                job={selectedJob}
                onLog={(jobId) => refreshJob(jobId)}
              />
            ) : (
              <Card>
                <EmptyState message="Pick a training run from the list to view its detail panel." />
              </Card>
            )}
          </div>
        </div>
      )}

      {selectedIds.size > 0 && (
        <SelectionBar
          data-testid="ml-selection-bar"
          count={selectedIds.size}
          label={`${selectedIds.size} runs selected`}
          onClear={clearSelection}
        >
          <div className="mcp-action-note" role="note">
            List and inspect selected runs via MCP (list_ml_jobs / get_ml_job).
          </div>
        </SelectionBar>
      )}
    </div>
  );
}

// RunDetailContent, ValIcPerFoldPanel, FeatureImportancePanel extracted to
// ./components/MLTrainingResults.jsx — imported as MLTrainingResults above.
