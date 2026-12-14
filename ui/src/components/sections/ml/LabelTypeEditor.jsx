import React from "react";
import Kicker from "../../atoms/Kicker";
import Input from "../../atoms/Input";

/**
 * LabelTypeEditor — pill selector for label types with per-type param block.
 *
 * @param {{
 *   value?: string,
 *   onChange?: (v: string) => void,
 *   params?: Object,
 *   onParamChange?: (key: string, value: any) => void,
 *   types?: Array<{ id: string, label: string }>,
 * }} props
 */

// Each label-type entry carries a 1-line description used both as a
// hover tooltip on the pill and as inline help text below the selector.
// Keep these short — they show in narrow side panels.
const DEFAULT_TYPES = [
  {
    id: "cs_rank",
    label: "Cross-Sectional Rank",
    description:
      "Rank of forward return across instruments at each timestamp; robust to scale.",
  },
  {
    id: "raw_return",
    label: "Raw Forward Return",
    description:
      "Plain forward log-return over the horizon; sensitive to regime/scale.",
  },
  {
    id: "kurtosis_zscore",
    label: "Kurtosis Z-Score",
    description:
      "Tail-risk-adjusted forward return — scaled by recent kurtosis estimate.",
  },
  {
    id: "vol_residual",
    label: "Vol Residual",
    description:
      "Forward return residualized against rolling realized volatility (EWMA).",
  },
];

const PARAMS_BY_TYPE = {
  cs_rank: [
    { key: "horizon_bars", label: "Horizon (bars)", default: 24 },
    { key: "winsorize", label: "Winsorize σ", default: 4 },
  ],
  raw_return: [{ key: "horizon_bars", label: "Horizon (bars)", default: 24 }],
  kurtosis_zscore: [
    { key: "lookback_bars", label: "Lookback (bars)", default: 60 },
    { key: "horizon_bars", label: "Horizon (bars)", default: 24 },
  ],
  vol_residual: [
    { key: "lookback_bars", label: "Lookback (bars)", default: 60 },
    { key: "horizon_bars", label: "Horizon (bars)", default: 24 },
  ],
};

function LabelTypeEditor({
  value = "cs_rank",
  onChange,
  params = {},
  onParamChange,
  types = DEFAULT_TYPES,
}) {
  const fields = PARAMS_BY_TYPE[value] || [];
  const activeType = types.find((t) => t.id === value) || null;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      <Kicker>LABEL TYPE</Kicker>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
        {types.map((t) => {
          const active = t.id === value;
          return (
            <button
              key={t.id}
              type="button"
              onClick={() => onChange && onChange(t.id)}
              // Description doubles as the native browser tooltip — cheap
              // way to surface label semantics without crowding the panel.
              title={t.description || t.label}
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
              {t.label}
            </button>
          );
        })}
      </div>
      {activeType && activeType.description && (
        <div
          style={{
            fontFamily: "var(--mono)",
            fontSize: 10.5,
            color: "var(--ink-fade)",
            lineHeight: 1.5,
          }}
        >
          {activeType.description}
        </div>
      )}
      {fields.length > 0 && (
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "1fr 1fr",
            gap: 8,
            padding: 10,
            border: "1px solid var(--stroke-ghost)",
            borderRadius: 4,
          }}
        >
          {fields.map((f) => (
            <div
              key={f.key}
              style={{ display: "flex", flexDirection: "column", gap: 3 }}
            >
              <span
                style={{
                  fontFamily: "var(--mono)",
                  fontSize: 10,
                  color: "var(--ink-dim)",
                }}
              >
                {f.label}
              </span>
              <Input
                value={params[f.key] ?? f.default}
                onChange={(e) =>
                  onParamChange && onParamChange(f.key, e.target.value)
                }
                size="sm"
                mono
                type="number"
              />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export { LabelTypeEditor };
export default LabelTypeEditor;
