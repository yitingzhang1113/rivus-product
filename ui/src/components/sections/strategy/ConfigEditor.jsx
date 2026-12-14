import React from "react";
import Kicker from "../../atoms/Kicker";

/**
 * ConfigEditor — split-pane config viewer with backtest-metrics summary.
 *
 * Left: read-only JSON config block (mono, syntax-flat).
 * Right: backtest metrics tile (key/value rows).
 *
 * @param {{
 *   config?: Object,
 *   metrics?: Object,
 *   readOnly?: boolean,
 * }} props
 */

function formatJson(obj) {
  if (!obj) return "{}";
  return JSON.stringify(obj, null, 2);
}

function ConfigEditor({ config = {}, metrics = {}, readOnly = true }) {
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "1.5fr 1fr",
        gap: 12,
        height: "100%",
        minHeight: 0,
      }}
    >
      <div
        style={{
          minWidth: 0,
          minHeight: 0,
          display: "flex",
          flexDirection: "column",
          gap: 6,
        }}
      >
        <Kicker>CONFIG · JSON {readOnly && "· READ-ONLY"}</Kicker>
        <pre
          style={{
            margin: 0,
            padding: 12,
            background: "var(--bg-2)",
            border: "1px solid var(--stroke-ghost)",
            borderRadius: 4,
            fontFamily: "var(--mono)",
            fontSize: 11,
            color: "var(--ink)",
            lineHeight: 1.5,
            overflow: "auto",
            flex: 1,
            minHeight: 0,
            whiteSpace: "pre-wrap",
            wordBreak: "break-word",
          }}
        >
          {formatJson(config)}
        </pre>
      </div>
      <div style={{ minWidth: 0 }}>
        <Kicker style={{ marginBottom: 8 }}>BACKTEST METRICS</Kicker>
        <div
          style={{
            display: "flex",
            flexDirection: "column",
            gap: 4,
            border: "1px solid var(--stroke-ghost)",
            borderRadius: 4,
            padding: 10,
          }}
        >
          {Object.keys(metrics).length === 0 && (
            <div
              style={{
                padding: 8,
                color: "var(--ink-fade)",
                fontFamily: "var(--mono)",
                fontSize: 11,
                textAlign: "center",
              }}
            >
              no backtest metrics
            </div>
          )}
          {Object.entries(metrics).map(([k, v]) => (
            <div
              key={k}
              style={{
                display: "flex",
                justifyContent: "space-between",
                fontFamily: "var(--mono)",
                fontSize: 11,
                padding: "3px 0",
                borderBottom: "1px dotted var(--stroke-ghost)",
              }}
            >
              <span style={{ color: "var(--ink-dim)" }}>{k}</span>
              <span style={{ color: "var(--ink)" }}>{String(v)}</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

export { ConfigEditor };
export default ConfigEditor;
