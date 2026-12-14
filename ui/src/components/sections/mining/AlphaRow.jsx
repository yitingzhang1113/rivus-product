import React from "react";
import StatusPill from "../../atoms/StatusPill";
import SparkLine from "../../charts/SparkLine";

/**
 * AlphaRow — single dense row in the alpha pool list.
 *
 * Composes mono name + status pill + sparkline + key numerics + click-target.
 *
 * @param {{
 *   alpha: {
 *     id: string,
 *     name: string,
 *     family?: string,
 *     status: string,
 *     is_sharpe?: number,
 *     oos_sharpe?: number,
 *     ic?: number,
 *     equity?: Array<{ t: number, v: number } | number>,
 *   },
 *   selected?: boolean,
 *   onClick?: (alpha) => void,
 * }} props
 */

function fmt(v, digits = 2) {
  if (v == null || Number.isNaN(v)) return "—";
  return v.toFixed(digits);
}

function AlphaRow({ alpha, selected = false, onClick }) {
  const rowStyle = {
    display: "grid",
    gridTemplateColumns:
      "1.4fr 0.6fr 0.7fr 0.6fr 0.6fr 0.6fr 1.2fr",
    alignItems: "center",
    gap: 8,
    padding: "6px 10px",
    fontFamily: "var(--mono)",
    fontSize: 11,
    background: selected ? "rgba(59,214,166,0.04)" : "transparent",
    borderLeft: selected
      ? "2px solid var(--accent)"
      : "2px solid transparent",
    borderBottom: "1px dotted var(--stroke-ghost)",
    cursor: onClick ? "pointer" : "default",
    transition: "background 100ms",
  };

  // Normalise sparkline data — accept raw numbers or {t, v} objects.
  const equity = Array.isArray(alpha.equity)
    ? alpha.equity.map((p, i) =>
        typeof p === "number" ? { t: i, v: p } : p,
      )
    : [];

  return (
    <div
      style={rowStyle}
      onClick={onClick ? () => onClick(alpha) : undefined}
      onMouseEnter={(e) => {
        if (!selected) e.currentTarget.style.background = "var(--bg-3)";
      }}
      onMouseLeave={(e) => {
        if (!selected) e.currentTarget.style.background = "transparent";
      }}
    >
      <span style={{ color: "var(--ink)" }}>{alpha.name}</span>
      <span style={{ color: "var(--ink-fade)", fontSize: 10 }}>
        {alpha.family || "—"}
      </span>
      <StatusPill status={alpha.status} size="sm">
        {alpha.status}
      </StatusPill>
      <span style={{ color: "var(--ink-dim)", textAlign: "right" }}>
        Insample {fmt(alpha.is_sharpe)}
      </span>
      <span style={{ color: "var(--ink)", textAlign: "right" }}>
        Test {fmt(alpha.oos_sharpe)}
      </span>
      <span style={{ color: "var(--ink-dim)", textAlign: "right" }}>
        IC {fmt(alpha.ic)}
      </span>
      <div style={{ minWidth: 0 }}>
        {equity.length > 0 ? (
          <SparkLine data={equity} width={120} height={20} />
        ) : (
          <span style={{ color: "var(--ink-fade)", fontSize: 10 }}>—</span>
        )}
      </div>
    </div>
  );
}

export { AlphaRow };
export default AlphaRow;
