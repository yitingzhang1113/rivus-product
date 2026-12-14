import React from "react";
import Card from "../../atoms/Card";
import Kicker from "../../atoms/Kicker";

/**
 * ValidationStrip — list of red blockers and amber warnings for a run config.
 *
 * The parent renders the actual `<Train>` button and uses `hasBlockers` (or
 * `blockers.length > 0`) to decide whether to disable it. This component is
 * pure presentational.
 *
 * @param {{
 *   blockers?: Array<{ message: string, source?: string }>,
 *   warnings?: Array<{ message: string, source?: string }>,
 * }} props
 */

function ValidationStrip({ blockers = [], warnings = [] }) {
  if (blockers.length === 0 && warnings.length === 0) {
    return (
      <Card variant="accent" padding="sm" style={{ fontSize: 12 }}>
        <span style={{ color: "var(--accent)", fontFamily: "var(--mono)" }}>
          ✓ ready to train
        </span>
      </Card>
    );
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
      {blockers.length > 0 && (
        <Card variant="red" padding="sm">
          <Kicker style={{ marginBottom: 4, color: "var(--red)" }}>
            BLOCKERS · {blockers.length}
          </Kicker>
          <ul
            style={{
              margin: 0,
              paddingLeft: 16,
              fontFamily: "var(--mono)",
              fontSize: 11,
              color: "var(--ink-dim)",
              lineHeight: 1.5,
            }}
          >
            {blockers.map((b, i) => (
              <li key={i}>
                {b.message}
                {b.source && (
                  <span style={{ color: "var(--ink-fade)" }}>
                    {" "}
                    — {b.source}
                  </span>
                )}
              </li>
            ))}
          </ul>
        </Card>
      )}
      {warnings.length > 0 && (
        <Card variant="warn" padding="sm">
          <Kicker style={{ marginBottom: 4, color: "var(--amber)" }}>
            WARNINGS · {warnings.length}
          </Kicker>
          <ul
            style={{
              margin: 0,
              paddingLeft: 16,
              fontFamily: "var(--mono)",
              fontSize: 11,
              color: "var(--ink-dim)",
              lineHeight: 1.5,
            }}
          >
            {warnings.map((w, i) => (
              <li key={i}>
                {w.message}
                {w.source && (
                  <span style={{ color: "var(--ink-fade)" }}>
                    {" "}
                    — {w.source}
                  </span>
                )}
              </li>
            ))}
          </ul>
        </Card>
      )}
    </div>
  );
}

export { ValidationStrip };
export default ValidationStrip;
