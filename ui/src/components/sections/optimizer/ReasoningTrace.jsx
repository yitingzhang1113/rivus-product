import React, { useState } from "react";
import Kicker from "../../atoms/Kicker";

/**
 * ReasoningTrace — collapsible numbered list of optimiser reasoning steps.
 *
 * @param {{
 *   steps?: Array<{ label: string, detail?: React.ReactNode }>,
 *   defaultOpen?: boolean,
 * }} props
 */

function ReasoningTrace({ steps = [], defaultOpen = false }) {
  const [open, setOpen] = useState(defaultOpen);

  if (steps.length === 0) return null;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        style={{
          background: "transparent",
          border: "none",
          color: "var(--ink-dim)",
          fontFamily: "var(--mono)",
          fontSize: 11,
          padding: "4px 0",
          cursor: "pointer",
          textAlign: "left",
        }}
        aria-expanded={open}
      >
        <span style={{ display: "inline-block", width: 14 }}>
          {open ? "▾" : "▸"}
        </span>
        {open ? "hide reasoning" : `show reasoning · ${steps.length} steps`}
      </button>
      {open && (
        <div
          style={{
            border: "1px solid var(--stroke-ghost)",
            borderRadius: 4,
            padding: 12,
            display: "flex",
            flexDirection: "column",
            gap: 8,
          }}
        >
          <Kicker>REASONING</Kicker>
          <ol
            style={{
              margin: 0,
              paddingLeft: 22,
              fontFamily: "var(--mono)",
              fontSize: 11.5,
              color: "var(--ink-dim)",
              lineHeight: 1.6,
            }}
          >
            {steps.map((s, i) => (
              <li key={i} style={{ marginBottom: 6 }}>
                <span style={{ color: "var(--ink)" }}>{s.label}</span>
                {s.detail && (
                  <div
                    style={{
                      color: "var(--ink-dim)",
                      fontSize: 11,
                      marginTop: 2,
                    }}
                  >
                    {s.detail}
                  </div>
                )}
              </li>
            ))}
          </ol>
        </div>
      )}
    </div>
  );
}

export { ReasoningTrace };
export default ReasoningTrace;
