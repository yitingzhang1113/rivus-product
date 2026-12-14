import React from "react";
import Kicker from "./Kicker";

/**
 * KpiStrip — the dashboard headline metric row.
 *
 * @param {{
 *   items?: Array<{label: string, value: React.ReactNode, delta?: React.ReactNode, tone?: 'up' | 'down' | string, valueColor?: string}>,
 *   className?: string,
 *   style?: React.CSSProperties,
 * }} props
 */
function KpiStrip({ items = [], className = "", style, ...rest }) {
  return (
    <div
      className={`kpi-strip ${className}`.trim()}
      style={{ gridTemplateColumns: `repeat(${items.length || 1}, minmax(0, 1fr))`, ...style }}
      {...rest}
    >
      {items.map((it, i) => {
        const deltaColor =
          it.tone === "up"
            ? "var(--up)"
            : it.tone === "down"
              ? "var(--down)"
              : "var(--ink-3)";
        return (
          <div className="kpi-cell" key={it.label ?? i}>
            <Kicker>{it.label}</Kicker>
            <div className="kpi-value" style={it.valueColor ? { color: it.valueColor } : undefined}>
              {it.value}
            </div>
            {it.delta != null && (
              <div className="kpi-delta" style={{ color: deltaColor }}>
                {it.delta}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

export { KpiStrip };
export default KpiStrip;
