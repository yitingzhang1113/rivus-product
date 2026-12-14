import React from "react";
import { StatusPill, ProgressBar } from "./atoms";
import {
  canonStatus,
  foldProgress,
  formatElapsed,
  formatStartedShort,
  progressPct,
} from "./mlTrainingHelpers";

// ---------- MLTrainingProgress — card for a single in-flight training job ----------
// Extracted from MLTrainingView.jsx (formerly ActiveRunCard). Preserves the
// data-testid="active-run-card-${job_id}" + onClick toggle so existing tests
// for log expansion keep working.
export default function MLTrainingProgress({ job, selected, onClick, nowMs }) {
  const status = canonStatus(job.status, job);
  const progress = foldProgress(job);
  const progressLabel =
    progress.total != null
      ? `${progress.current} / ${progress.total}`
      : `${progress.current}`;
  const pct = progressPct(job);
  return (
    <button
      type="button"
      data-testid={`active-run-card-${job.job_id}`}
      onClick={onClick}
      style={{
        textAlign: "left",
        padding: 14,
        cursor: "pointer",
        background: selected ? "var(--accent-soft)" : "var(--bg-1)",
        border: "1px solid " + (selected ? "var(--accent)" : "var(--line)"),
        borderRadius: "var(--r-md)",
        display: "flex",
        flexDirection: "column",
        gap: 8,
      }}
    >
      <div className="row gap-8">
        <StatusPill status={status} />
        <span
          className="muted mono"
          style={{ fontSize: 10, marginLeft: "auto" }}
        >
          {formatStartedShort(job.started_at)} ·{" "}
          {formatElapsed(job.started_at, nowMs)}
        </span>
      </div>
      <div
        className="mono"
        style={{
          fontSize: 12.5,
          fontWeight: 600,
          overflow: "hidden",
          textOverflow: "ellipsis",
          whiteSpace: "nowrap",
          color: selected ? "var(--accent)" : "var(--ink)",
        }}
      >
        {job.name || job.job_id}
      </div>
      <div className="muted mono" style={{ fontSize: 11 }}>
        {(job.arch || "—")} · {(job.label_type || "—")}
      </div>
      {status === "training" || status === "evaluating" ? (
        <>
          <ProgressBar value={pct} max={100} />
          <div className="row" style={{ justifyContent: "space-between" }}>
            <span className="mono muted" style={{ fontSize: 10 }}>
              fold {progressLabel}
            </span>
            <span className="mono muted" style={{ fontSize: 11 }}>
              {pct}%
            </span>
          </div>
        </>
      ) : (
        <div className="row gap-6" style={{ padding: "6px 0" }}>
          <span className="mono muted" style={{ fontSize: 11 }}>
            waiting for worker…
          </span>
        </div>
      )}
    </button>
  );
}
