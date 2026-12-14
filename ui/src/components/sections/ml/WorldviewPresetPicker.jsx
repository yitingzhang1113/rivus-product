import React from "react";
import Kicker from "../../atoms/Kicker";

/**
 * WorldviewPresetPicker — clickable pill row for selecting a named
 * worldview preset. Rendered above the InstrumentPicker so users land
 * on a sensible default universe (e.g. "crypto-top20-1d") with one click.
 *
 * Selecting a pill calls ``onSelect(worldview)`` with the full worldview
 * record; the caller is responsible for translating that into selected
 * instruments / horizon / fees as appropriate.
 *
 * Props:
 *   worldviews:  Array of { id, name, universe, horizon, ... } — typically
 *                the response body from GET /api/worldviews.
 *   selectedId:  Currently-selected worldview id, or null.
 *   onSelect:    (worldview) => void.  Called with the full record.
 *   loading:     Optional loading flag — render a placeholder if true.
 *   error:       Optional error message — render inline if present.
 */
function WorldviewPresetPicker({
  worldviews = [],
  selectedId = null,
  onSelect,
  loading = false,
  error = null,
}) {
  return (
    <div
      data-testid="worldview-preset-picker"
      style={{ display: "flex", flexDirection: "column", gap: 6 }}
    >
      <Kicker>WORLDVIEW PRESET</Kicker>
      {loading && (
        <div
          style={{
            fontFamily: "var(--mono)",
            fontSize: 11,
            color: "var(--ink-fade)",
          }}
        >
          Loading presets...
        </div>
      )}
      {error && (
        <div
          style={{
            fontFamily: "var(--mono)",
            fontSize: 11,
            color: "var(--red)",
          }}
        >
          {error}
        </div>
      )}
      {!loading && !error && worldviews.length === 0 && (
        <div
          style={{
            fontFamily: "var(--mono)",
            fontSize: 11,
            color: "var(--ink-fade)",
          }}
        >
          No preset worldviews available
        </div>
      )}
      {!loading && !error && worldviews.length > 0 && (
        <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
          {worldviews.map((wv) => {
            const active = selectedId === wv.id;
            const universeSize = Array.isArray(wv.universe)
              ? wv.universe.length
              : 0;
            const tooltip =
              `${wv.name || wv.id} — ${universeSize} instruments` +
              (wv.horizon ? `, horizon ${wv.horizon}` : "");
            return (
              <button
                key={wv.id || wv.name}
                type="button"
                title={tooltip}
                onClick={() => onSelect && onSelect(wv)}
                style={{
                  padding: "4px 10px",
                  borderRadius: 99,
                  border: active
                    ? "1px solid var(--accent)"
                    : "1px solid var(--stroke-ghost)",
                  background: active
                    ? "rgba(59,214,166,0.10)"
                    : "transparent",
                  color: active ? "var(--accent)" : "var(--ink-dim)",
                  fontFamily: "var(--mono)",
                  fontSize: 10.5,
                  cursor: "pointer",
                  letterSpacing: "0.04em",
                }}
              >
                {wv.name || wv.id}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

export { WorldviewPresetPicker };
export default WorldviewPresetPicker;
