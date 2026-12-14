/**
 * Shared, UI-normalized status vocabulary for campaigns and alpha nodes.
 *
 * These are the StatusPill enum values (see STATUS_LABELS in
 * components/atoms/StatusPill.jsx) after mapStatus normalization. They live
 * here — not inside a single view — so every surface that needs the same
 * groupings (AlphaMiningView detail, campaign lifecycle controls, the mining
 * list) derives them from one copy instead of drifting.
 */

/** Lifecycle statuses a research campaign can be shown with. */
export const CAMPAIGN_STATUS = Object.freeze({
  QUEUED: "queued",
  IN_PROGRESS: "in_progress",
  RUNNING: "running",
  COMPLETE: "complete",
  FAILED: "failed",
  INTERRUPTED: "interrupted",
  STOPPED: "stopped",
  CANCELLED: "cancelled",
  ARCHIVED: "archived",
});

/** Pill statuses an alpha node can render (verdicts and evaluation states). */
export const ALPHA_STATUS = Object.freeze({
  IN_PROGRESS: "in_progress",
  RUNNING: "running",
  QUEUED: "queued",
  TRAINING: "training",
  EVALUATING: "evaluating",
  ACCEPTED: "accepted",
  REJECTED: "rejected",
  PROMISING: "promising",
  FAILED: "failed",
  COMPLETE: "complete",
});

/**
 * Campaign statuses after which no further evaluation happens. Shared by the
 * lifecycle controls (canResume/canStop/canDelete) and the alpha status
 * reconciliation in AlphaMiningView (spec 018).
 */
export const TERMINAL_CAMPAIGN_STATUSES = Object.freeze(
  new Set([
    CAMPAIGN_STATUS.CANCELLED,
    CAMPAIGN_STATUS.FAILED,
    CAMPAIGN_STATUS.COMPLETE,
    CAMPAIGN_STATUS.ARCHIVED,
    CAMPAIGN_STATUS.INTERRUPTED,
    CAMPAIGN_STATUS.STOPPED,
  ])
);

/**
 * Alpha-node statuses that imply evaluation is still under way. An alpha in
 * one of these states under a terminal campaign has ended with the campaign
 * and must not render an active pill (spec 018).
 */
export const ACTIVE_ALPHA_STATUSES = Object.freeze(
  new Set([
    ALPHA_STATUS.IN_PROGRESS,
    ALPHA_STATUS.RUNNING,
    ALPHA_STATUS.QUEUED,
    ALPHA_STATUS.TRAINING,
    ALPHA_STATUS.EVALUATING,
  ])
);
