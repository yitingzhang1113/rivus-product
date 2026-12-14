import React from "react";
import Kicker from "../../atoms/Kicker";
import StatusPill from "../../atoms/StatusPill";
import Button from "../../atoms/Button";

/**
 * VersionTimeline — vertical timeline of strategy versions with row-level
 * actions (diff, rollback, clone).
 *
 * @param {{
 *   versions?: Array<{
 *     id: string,
 *     label: string,
 *     created_at?: string,
 *     status?: string,
 *     sharpe?: number,
 *     note?: string,
 *     active?: boolean,
 *   }>,
 *   onDiff?: (version) => void,
 *   onRollback?: (version) => void,
 *   onClone?: (version) => void,
 * }} props
 */

function VersionTimeline({
  versions = [],
  onDiff,
  onRollback,
  onClone,
}) {
  if (versions.length === 0) {
    return (
      <div
        style={{
          padding: 20,
          color: "var(--ink-fade)",
          fontFamily: "var(--mono)",
          fontSize: 12,
          textAlign: "center",
        }}
      >
        No version history
      </div>
    );
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 0 }}>
      <Kicker style={{ marginBottom: 8 }}>VERSIONS · {versions.length}</Kicker>
      {versions.map((v, i) => {
        const isLast = i === versions.length - 1;
        return (
          <div
            key={v.id}
            style={{
              display: "grid",
              gridTemplateColumns: "20px 1fr auto",
              gap: 10,
              padding: "8px 0",
              borderBottom: isLast
                ? "none"
                : "1px dotted var(--stroke-ghost)",
            }}
          >
            <div
              style={{
                position: "relative",
                width: 20,
                display: "flex",
                justifyContent: "center",
              }}
            >
              <span
                style={{
                  width: 9,
                  height: 9,
                  borderRadius: "50%",
                  background: v.active ? "var(--accent)" : "var(--stroke-dim)",
                  marginTop: 4,
                  zIndex: 1,
                }}
              />
              {!isLast && (
                <span
                  style={{
                    position: "absolute",
                    top: 14,
                    bottom: -8,
                    width: 1,
                    background: "var(--stroke-ghost)",
                  }}
                />
              )}
            </div>
            <div style={{ minWidth: 0 }}>
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 8,
                  fontFamily: "var(--mono)",
                  fontSize: 12,
                }}
              >
                <span style={{ color: "var(--ink)" }}>{v.label}</span>
                {v.status && (
                  <StatusPill status={v.status} size="sm">
                    {v.status}
                  </StatusPill>
                )}
                {v.sharpe != null && (
                  <span style={{ color: "var(--ink-dim)", fontSize: 10 }}>
                    sh {v.sharpe.toFixed(2)}
                  </span>
                )}
                {v.created_at && (
                  <span style={{ color: "var(--ink-fade)", fontSize: 10 }}>
                    {v.created_at}
                  </span>
                )}
              </div>
              {v.note && (
                <div
                  style={{
                    marginTop: 3,
                    fontSize: 11,
                    color: "var(--ink-dim)",
                    fontFamily: "var(--sans)",
                  }}
                >
                  {v.note}
                </div>
              )}
            </div>
            <div style={{ display: "flex", gap: 4 }}>
              {onDiff && (
                <Button variant="ghost" size="sm" onClick={() => onDiff(v)}>
                  diff
                </Button>
              )}
              {onRollback && !v.active && (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => onRollback(v)}
                >
                  rollback
                </Button>
              )}
              {onClone && (
                <Button variant="ghost" size="sm" onClick={() => onClone(v)}>
                  clone
                </Button>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}

export { VersionTimeline };
export default VersionTimeline;
