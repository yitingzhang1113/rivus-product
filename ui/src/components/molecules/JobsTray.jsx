import React, { useState } from "react";
import { ProgressBar } from "../atoms";
import Kicker from "../atoms/Kicker";

/**
 * JobsTray — fixed bottom-right tray showing background job progress.
 *
 * The tray has two states:
 *   * collapsed: narrow pill summarising counts ("2 running · 1 done").
 *   * expanded: a card listing each job with a coloured kind dot, name,
 *     worldview, progress bar, and ETA / done flag.
 *
 * Pure presentational. Caller must pass a real `jobs` array; the default
 * (empty list) renders an explicit "no jobs" state — no synthetic data.
 *
 * @param {{
 *   jobs?: Array<{
 *     id: string|number,
 *     kind: 'mining'|'ml_train'|'backtest'|'optimizer'|'compute_ic',
 *     name: string,
 *     worldview?: string,
 *     state: 'running'|'done'|'failed'|'interrupted',
 *     pct?: number,
 *     eta_s?: number,
 *   }>,
 *   defaultExpanded?: boolean,
 *   onNavigate?: (job: {id, kind, name, worldview, state, pct, eta_s}) => void,
 * }} props
 */

const KIND_COLOR = {
  mining: "warn",
  ml_train: "accent",
  backtest: "accent",
  optimizer: "warn",
  compute_ic: "warn",
};

const KIND_DOT_COLOR = {
  mining: "var(--amber)",
  ml_train: "var(--blue)",
  backtest: "var(--accent)",
  optimizer: "var(--violet)",
  compute_ic: "var(--info)",
};

function formatEta(seconds) {
  if (!seconds || seconds <= 0) return "done";
  if (seconds < 60) return `${seconds}s`;
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  if (m < 60) return s ? `${m}m ${s}s` : `${m}m`;
  const h = Math.floor(m / 60);
  const mr = m % 60;
  return mr ? `${h}h ${mr}m` : `${h}h`;
}

function JobsTray({ jobs = [], defaultExpanded = false, onNavigate }) {
  const [expanded, setExpanded] = useState(defaultExpanded);

  const counts = jobs.reduce(
    (acc, j) => {
      if (j.state === "running") acc.running += 1;
      else if (j.state === "done") acc.done += 1;
      else if (j.state === "failed") acc.failed += 1;
      else if (j.state === "interrupted") acc.interrupted += 1;
      return acc;
    },
    { running: 0, done: 0, failed: 0, interrupted: 0 },
  );

  if (!expanded) {
    const pillStyle = {
      position: "fixed",
      bottom: 36,
      right: 20,
      zIndex: 150,
      background: "var(--bg-2)",
      border: "1px solid var(--stroke-dim)",
      borderRadius: 99,
      padding: "6px 14px",
      fontFamily: "var(--mono)",
      fontSize: 11,
      color: "var(--ink-dim)",
      cursor: "pointer",
      display: "flex",
      alignItems: "center",
      gap: 8,
      boxShadow: "var(--shadow-md)",
    };

    const dotStyle = {
      width: 7,
      height: 7,
      borderRadius: "50%",
      background: counts.running > 0 ? "var(--amber)" : "var(--ink-fade)",
      animation: counts.running > 0 ? "pulse-dot 1.5s infinite" : "none",
      flex: "0 0 auto",
    };

    return (
      <button
        type="button"
        style={pillStyle}
        onClick={() => setExpanded(true)}
        aria-label="open jobs tray"
      >
        <span style={dotStyle} aria-hidden="true" />
        <span>
          {counts.running} running · {counts.done} done · {counts.failed} failed{counts.interrupted > 0 ? ` · ${counts.interrupted} interrupted` : ""}
        </span>
      </button>
    );
  }

  // Expanded: card.
  const cardStyle = {
    position: "fixed",
    bottom: 36,
    right: 20,
    width: 280,
    maxHeight: 320,
    zIndex: 150,
    background: "var(--bg-2)",
    border: "1px solid var(--stroke-dim)",
    borderRadius: 8,
    boxShadow: "var(--shadow-lg)",
    display: "flex",
    flexDirection: "column",
    overflow: "hidden",
  };

  const headerStyle = {
    display: "flex",
    alignItems: "center",
    padding: "10px 12px",
    borderBottom: "1px solid var(--stroke-ghost)",
    flexShrink: 0,
  };

  const closeBtnStyle = {
    background: "transparent",
    border: "1px solid var(--stroke-ghost)",
    color: "var(--ink-dim)",
    width: 22,
    height: 22,
    borderRadius: 4,
    cursor: "pointer",
    fontSize: 12,
    lineHeight: 1,
    padding: 0,
    marginLeft: "auto",
  };

  const bodyStyle = {
    padding: "8px 12px",
    overflowY: "auto",
    display: "flex",
    flexDirection: "column",
    gap: 10,
  };

  return (
    <div style={cardStyle} role="region" aria-label="jobs tray">
      <div style={headerStyle}>
        <Kicker style={{ fontSize: 9.5 }}>JOBS · {jobs.length}</Kicker>
        <button
          type="button"
          style={closeBtnStyle}
          onClick={() => setExpanded(false)}
          aria-label="close"
        >
          ×
        </button>
      </div>
      <div style={bodyStyle}>
        {jobs.length === 0 && (
          <div
            style={{
              padding: "12px 4px",
              color: "var(--ink-fade)",
              fontFamily: "var(--mono)",
              fontSize: 11,
              textAlign: "center",
            }}
          >
            no active jobs
          </div>
        )}
        {jobs.map((j) => (
          <JobRow
            key={j.id}
            job={j}
            onClick={onNavigate ? () => onNavigate(j) : undefined}
          />
        ))}
      </div>
    </div>
  );
}

function JobRow({ job, onClick }) {
  const dotColor = KIND_DOT_COLOR[job.kind] || "var(--ink-dim)";
  const barColor = KIND_COLOR[job.kind] || "amber";
  const pct = typeof job.pct === "number" ? job.pct : 0;

  // Explicit per-state status text. Falling through to formatEta() for
  // unhandled states like "failed" silently produced "done" (formatEta(undefined)
  // → "done"), which contradicted the collapsed pill's "failed" count.
  let statusText;
  if (job.state === "done") {
    statusText = "done";
  } else if (job.state === "failed") {
    statusText = "failed";
  } else if (job.state === "interrupted") {
    statusText = "interrupted";
  } else {
    statusText = job.eta_s ? formatEta(job.eta_s) : "running";
  }

  // `onClick` is a parameterless thunk supplied by the parent (it already
  // closes over the job in scope), so we can wire it through directly with
  // no wrapper. Wrapping it in `() => onClick(job)` previously caused the
  // `job` arg to be silently ignored by the thunk — fragile if the contract
  // ever changes to expect the arg.
  const handleClick = onClick;
  const handleKeyDown = onClick
    ? (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onClick();
        }
      }
    : undefined;

  return (
    <div
      role={onClick ? "button" : undefined}
      tabIndex={onClick ? 0 : undefined}
      onClick={handleClick}
      onKeyDown={handleKeyDown}
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 4,
        cursor: onClick ? "pointer" : "default",
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: 6,
          fontFamily: "var(--mono)",
          fontSize: 11,
        }}
      >
        <span
          aria-hidden="true"
          style={{
            width: 7,
            height: 7,
            borderRadius: "50%",
            background: dotColor,
            flex: "0 0 auto",
          }}
        />
        <span
          style={{
            color: "var(--ink)",
            overflow: "hidden",
            textOverflow: "ellipsis",
            whiteSpace: "nowrap",
            flex: 1,
          }}
        >
          {job.name}
        </span>
        <span style={{ color: "var(--ink-fade)", fontSize: 10 }}>
          {statusText}
        </span>
      </div>
      {job.worldview && (
        <div
          style={{
            fontFamily: "var(--mono)",
            fontSize: 10,
            color: "var(--ink-fade)",
            paddingLeft: 13,
          }}
        >
          {job.worldview}
        </div>
      )}
      <ProgressBar value={pct} max={100} tone={barColor} />
    </div>
  );
}

export { JobsTray };
export default JobsTray;
