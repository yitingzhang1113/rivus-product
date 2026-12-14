import React, { useState } from "react";
import ConfirmDialog from "../../molecules/ConfirmDialog";

/**
 * HaltDialog — extension of ConfirmDialog for strategy halts.
 *
 * Renders an unwind preview (positions to close, est. cost) inside the impact
 * summary, and exposes a mode toggle (immediate vs end-of-day) which is
 * passed to `onConfirm`.
 *
 * @param {{
 *   open: boolean,
 *   strategyName: string,
 *   positions?: Array<{ symbol: string, notional: string }>,
 *   estCost?: string,
 *   onConfirm?: (mode: 'immediate'|'eod') => void,
 *   onCancel?: () => void,
 *   requireType?: boolean,
 * }} props
 */

function HaltDialog({
  open,
  strategyName,
  positions = [],
  estCost,
  onConfirm,
  onCancel,
  requireType = true,
}) {
  const [mode, setMode] = useState("immediate");

  const summary = (
    <div
      style={{ fontFamily: "var(--mono)", fontSize: 12, lineHeight: 1.6 }}
    >
      <div style={{ marginBottom: 8, color: "var(--ink-dim)" }}>
        Halting <span style={{ color: "var(--ink)" }}>{strategyName}</span>{" "}
        will unwind the following positions:
      </div>
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          gap: 2,
          padding: "6px 8px",
          background: "rgba(0,0,0,0.2)",
          border: "1px solid var(--stroke-ghost)",
          borderRadius: 3,
          marginBottom: 8,
          maxHeight: 120,
          overflow: "auto",
        }}
      >
        {positions.length === 0 && (
          <span style={{ color: "var(--ink-fade)" }}>no open positions</span>
        )}
        {positions.map((p, i) => (
          <div
            key={i}
            style={{
              display: "flex",
              justifyContent: "space-between",
              fontSize: 11,
              color: "var(--ink-dim)",
            }}
          >
            <span>{p.symbol}</span>
            <span>{p.notional}</span>
          </div>
        ))}
      </div>
      {estCost && (
        <div style={{ color: "var(--amber)", fontSize: 11 }}>
          est. unwind cost: {estCost}
        </div>
      )}
      <div
        style={{
          display: "flex",
          gap: 8,
          marginTop: 12,
          fontSize: 11,
        }}
        onClick={(e) => e.stopPropagation()}
      >
        <label
          style={{
            display: "flex",
            alignItems: "center",
            gap: 4,
            cursor: "pointer",
            color:
              mode === "immediate" ? "var(--ink)" : "var(--ink-dim)",
          }}
        >
          <input
            type="radio"
            name="halt-mode"
            checked={mode === "immediate"}
            onChange={() => setMode("immediate")}
          />
          immediate
        </label>
        <label
          style={{
            display: "flex",
            alignItems: "center",
            gap: 4,
            cursor: "pointer",
            color: mode === "eod" ? "var(--ink)" : "var(--ink-dim)",
          }}
        >
          <input
            type="radio"
            name="halt-mode"
            checked={mode === "eod"}
            onChange={() => setMode("eod")}
          />
          end of day
        </label>
      </div>
    </div>
  );

  return (
    <ConfirmDialog
      open={open}
      title={`Halt strategy: ${strategyName}`}
      impactSummary={summary}
      severity="red"
      destructiveLabel="Halt and unwind"
      requireTypeName={requireType ? strategyName : undefined}
      onConfirm={() => onConfirm && onConfirm(mode)}
      onCancel={onCancel}
    />
  );
}

export { HaltDialog };
export default HaltDialog;
