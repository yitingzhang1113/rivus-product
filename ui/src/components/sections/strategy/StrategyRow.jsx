import React from "react";
import StatusPill from "../../atoms/StatusPill";
import Button from "../../atoms/Button";

/**
 * StrategyRow — table row for a single strategy with lifecycle controls.
 *
 * The lifecycle transitions exposed depend on `strategy.status`:
 *   draft       → [Stage]
 *   staged      → [Promote] [Reject]
 *   live        → [Pause] [Halt]
 *   paused      → [Resume] [Halt]
 *   running     → [Stop]
 *   archived    → [Restore]
 *
 * Consumers MUST gate the "stop" action behind a confirmation
 * (e.g. window.confirm or ConfirmDialog) and call stopLiveStrategy()
 * from rivus/ui/src/api.js. See StrategiesView.handleStopFromRow for
 * the canonical implementation.
 *
 * @param {{
 *   strategy: {
 *     id: string,
 *     name: string,
 *     status: string,
 *     mode?: 'live'|'paper'|'dry-run',
 *     sharpe?: number,
 *     pnl_today?: string,
 *     last_run?: string,
 *   },
 *   onTransition?: (action: string, strategy: any) => void,
 *   onSelect?: (strategy: any) => void,
 *   selected?: boolean,
 * }} props
 */

const TRANSITIONS = {
  draft: [{ key: "stage", label: "Stage" }],
  staged: [
    { key: "promote", label: "Promote", primary: true },
    { key: "reject", label: "Reject", danger: true },
  ],
  live: [
    { key: "pause", label: "Pause" },
    { key: "halt", label: "Halt", danger: true },
  ],
  paused: [
    { key: "resume", label: "Resume", primary: true },
    { key: "halt", label: "Halt", danger: true },
  ],
  running: [{ key: "stop", label: "■ Stop", danger: true }],
  archived: [{ key: "restore", label: "Restore" }],
  deployed: [
    { key: "pause", label: "Pause" },
    { key: "halt", label: "Halt", danger: true },
  ],
};

function StrategyRow({
  strategy,
  onTransition,
  onSelect,
  selected = false,
}) {
  const transitions = TRANSITIONS[strategy.status] || [];

  const rowStyle = {
    display: "grid",
    gridTemplateColumns:
      "0.4fr 1.4fr 0.7fr 0.5fr 0.6fr 0.6fr 0.7fr 1.6fr",
    alignItems: "center",
    gap: 8,
    padding: "8px 10px",
    fontFamily: "var(--mono)",
    fontSize: 11,
    background: selected ? "rgba(59,214,166,0.04)" : "transparent",
    borderLeft: selected
      ? "2px solid var(--accent)"
      : "2px solid transparent",
    borderBottom: "1px dotted var(--stroke-ghost)",
    cursor: onSelect ? "pointer" : "default",
    transition: "background 100ms",
  };

  return (
    <div
      style={rowStyle}
      onClick={onSelect ? () => onSelect(strategy) : undefined}
      onMouseEnter={(e) => {
        if (!selected) e.currentTarget.style.background = "var(--bg-3)";
      }}
      onMouseLeave={(e) => {
        if (!selected) e.currentTarget.style.background = "transparent";
      }}
    >
      <span style={{ color: "var(--ink-fade)" }}>{strategy.id}</span>
      <span style={{ color: "var(--ink)" }}>{strategy.name}</span>
      <StatusPill status={strategy.status} size="sm">
        {strategy.status}
      </StatusPill>
      <span style={{ color: "var(--ink-dim)", fontSize: 10 }}>
        {strategy.mode || "—"}
      </span>
      <span
        style={{
          color: "var(--ink-dim)",
          textAlign: "right",
        }}
      >
        sh {strategy.sharpe != null ? strategy.sharpe.toFixed(2) : "—"}
      </span>
      <span
        style={{
          textAlign: "right",
          color: strategy.pnl_today
            ? strategy.pnl_today.startsWith("-")
              ? "var(--red)"
              : "var(--accent)"
            : "var(--ink-fade)",
        }}
      >
        {strategy.pnl_today || "—"}
      </span>
      <span style={{ color: "var(--ink-fade)", fontSize: 10 }}>
        {strategy.last_run || "—"}
      </span>
      <div
        style={{ display: "flex", gap: 4, justifyContent: "flex-end" }}
        onClick={(e) => e.stopPropagation()}
      >
        {transitions.map((t) => (
          <Button
            key={t.key}
            variant={
              t.danger
                ? "red-outline"
                : t.primary
                ? "primary"
                : "ghost"
            }
            size="sm"
            onClick={() => onTransition && onTransition(t.key, strategy)}
          >
            {t.label}
          </Button>
        ))}
      </div>
    </div>
  );
}

export { StrategyRow };
export default StrategyRow;
