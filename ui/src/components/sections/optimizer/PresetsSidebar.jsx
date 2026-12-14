import React from "react";
import Kicker from "../../atoms/Kicker";
import Button from "../../atoms/Button";

/**
 * PresetsSidebar — vertical list of saved optimiser presets.
 *
 * @param {{
 *   presets: Array<{ id: string, name: string, updated?: string }>,
 *   activeId?: string,
 *   onPick?: (preset) => void,
 *   onNew?: () => void,
 * }} props
 */

function PresetsSidebar({
  presets = [],
  activeId,
  onPick,
  onNew,
}) {
  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 8,
        padding: 12,
        background: "var(--bg-2)",
        border: "1px solid var(--stroke-ghost)",
        borderRadius: 4,
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: 8,
          marginBottom: 4,
        }}
      >
        <Kicker style={{ flex: 1 }}>PRESETS · {presets.length}</Kicker>
        {onNew && (
          <Button variant="ghost" size="sm" onClick={onNew}>
            + new
          </Button>
        )}
      </div>
      {presets.length === 0 && (
        <div
          style={{
            padding: 8,
            color: "var(--ink-fade)",
            fontFamily: "var(--mono)",
            fontSize: 11,
            textAlign: "center",
          }}
        >
          no saved presets
        </div>
      )}
      {presets.map((p) => {
        const active = p.id === activeId;
        return (
          <button
            key={p.id}
            type="button"
            onClick={() => onPick && onPick(p)}
            style={{
              padding: "6px 8px",
              borderRadius: 3,
              border: active
                ? "1px solid var(--accent)"
                : "1px solid var(--stroke-ghost)",
              background: active
                ? "rgba(59,214,166,0.06)"
                : "transparent",
              color: active ? "var(--accent)" : "var(--ink)",
              fontFamily: "var(--mono)",
              fontSize: 11,
              cursor: "pointer",
              textAlign: "left",
              display: "flex",
              flexDirection: "column",
              gap: 2,
            }}
          >
            <span>{p.name}</span>
            {p.updated && (
              <span style={{ color: "var(--ink-fade)", fontSize: 10 }}>
                {p.updated}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
}

export { PresetsSidebar };
export default PresetsSidebar;
