import React from "react";

/**
 * StatusPill — canonical status badge.
 *
 * Backed by the `.pill` class system in `index.css`. Each canonical
 * status maps to a tone (`up`, `down`, `warn`, `info`, `accent`,
 * `violet`, or neutral) and a default human label. Pulsing is
 * auto-enabled for in-flight statuses (`training`, `evaluating`,
 * `running`) and may be forced on / off via the `pulse` prop.
 *
 * The CSS keyframe `pulse-dot` lives in `index.css`.
 *
 * @param {{
 *   status?: (
 *     'live' | 'dry-run' | 'draft' | 'paused' | 'stopped' | 'archived' | 'queued' |
 *     'training' | 'in_progress' | 'complete' | 'deployed' | 'failed' | 'cancelled' | 'evaluating' |
 *     'staged' | 'accepted' | 'rejected' | 'deprecated' | 'running' |
 *     'paper' | 'ready' | 'active' | 'filled' |
 *     'alpha_pool' | 'high' | 'med' | 'low' | 'warning' | 'interrupted'
 *   ),
 *   pulse?: boolean,
 *   size?: 'sm' | 'md' | 'lg',
 *   dot?: boolean,
 *   className?: string,
 *   style?: React.CSSProperties,
 *   children?: React.ReactNode,
 * }} props
 */
const STATUS_TONE = {
  // up — success / positive / live
  live: "up",
  running: "up",
  complete: "up",
  alpha_pool: "up",
  active: "up",
  filled: "up",
  accepted: "up",
  deployed: "up",
  promising: "up",

  // info — paper / queued / pending
  paper: "info",
  ready: "info",
  queued: "info",
  training: "info",
  in_progress: "info",
  evaluating: "info",
  staged: "info",
  "dry-run": "info",

  // warn — paused / attention
  paused: "warn",
  // "stopped" — a live-mode strategy whose engine is not currently running.
  // Distinct from "paused" (a lifecycle status entered via Pause/Resume).
  // Rendered as a neutral grey pill so users don't read it as an error.
  stopped: "",
  warning: "warn",
  high: "warn",
  interrupted: "warn",

  // down — failure / danger
  failed: "down",
  rejected: "down",
  fault: "down",

  // neutral
  draft: "",
  archived: "",
  cancelled: "",
  deprecated: "",
  med: "info",
  low: "",
};

export const STATUS_LABELS = {
  live: "LIVE",
  running: "RUNNING",
  paused: "PAUSED",
  stopped: "STOPPED",
  paper: "PAPER",
  draft: "DRAFT",
  queued: "QUEUED",
  training: "TRAINING",
  in_progress: "IN PROGRESS",
  complete: "COMPLETE",
  deployed: "DEPLOYED",
  failed: "FAILED",
  cancelled: "CANCELLED",
  archived: "ARCHIVED",
  accepted: "ACCEPTED",
  rejected: "REJECTED",
  fault: "FAULT",
  evaluating: "EVALUATING",
  staged: "STAGED",
  "dry-run": "DRY-RUN",
  alpha_pool: "ALPHA POOL",
  ready: "READY",
  active: "ACTIVE",
  filled: "FILLED",
  high: "HIGH",
  med: "MEDIUM",
  low: "LOW",
  warning: "WARNING",
  deprecated: "DEPRECATED",
  promising: "PROMISING",
  interrupted: "INTERRUPTED",
};

const PULSE_BY_DEFAULT = new Set(["training", "in_progress", "evaluating", "running"]);

// Per-status tooltip text — surfaced on the rendered span's `title` attr so
// hovering the pill explains what the state means. Statuses with no entry
// here fall back to undefined (no tooltip). Callers may override with the
// `title` prop.
const STATUS_TOOLTIPS = {
  stopped: "Live config, engine not running",
  paused: "Engine actively halted by user",
  interrupted: "Run was interrupted (SIGINT or worker restart)",
};

function StatusPill({
  status = "draft",
  pulse,
  size = "md",
  dot = true,
  className = "",
  style,
  title,
  children,
}) {
  const tone = STATUS_TONE[status] || "";
  const label = STATUS_LABELS[status] || String(status ?? "UNKNOWN").toUpperCase();
  const showPulse =
    pulse !== undefined ? pulse : PULSE_BY_DEFAULT.has(status);
  const resolvedTitle = title !== undefined ? title : STATUS_TOOLTIPS[status];

  const cls = [
    "pill",
    tone,
    size === "lg" ? "lg" : "",
    showPulse ? "pulsing" : "",
    className,
  ]
    .filter(Boolean)
    .join(" ");

  // The `sm` size has no canonical class — render at the default `.pill`
  // height but trim padding/font slightly via inline style so existing
  // callers that asked for `sm` still get a visibly smaller pill.
  const sizeOverride =
    size === "sm" ? { height: 18, padding: "0 7px", fontSize: 9.5 } : null;

  return (
    <span
      className={cls}
      style={{ ...sizeOverride, ...style }}
      data-status={status}
      title={resolvedTitle}
    >
      {dot && <span className="pill-dot" aria-hidden="true" />}
      {children !== undefined ? children : label}
    </span>
  );
}

export { StatusPill };
export default StatusPill;
