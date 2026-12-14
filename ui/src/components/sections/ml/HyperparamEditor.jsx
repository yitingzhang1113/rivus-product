import React from "react";
import Kicker from "../../atoms/Kicker";
import Input from "../../atoms/Input";
import Checkbox from "../../atoms/Checkbox";

/**
 * HyperparamEditor — pill selector for model architecture + per-arch fields.
 *
 * @param {{
 *   arch?: string,
 *   onArchChange?: (a: string) => void,
 *   params?: Object,
 *   onParamChange?: (key: string, value: any) => void,
 *   auto?: boolean,
 *   onAutoChange?: (v: boolean) => void,
 *   architectures?: Array<{ id: string, label: string }>,
 * }} props
 */

const DEFAULT_ARCH = [
  { id: "lgb", label: "LightGBM" },
  { id: "gated_mlp", label: "Gated MLP" },
  { id: "transformer", label: "Transformer" },
  { id: "gru", label: "GRU" },
];

const PARAMS_BY_ARCH = {
  lgb: [
    { key: "learning_rate", label: "Learning rate", default: 0.05 },
    { key: "num_leaves", label: "Num leaves", default: 63 },
    { key: "min_child_samples", label: "Min child samples", default: 200 },
    { key: "feature_fraction", label: "Feature fraction", default: 0.8 },
  ],
  gated_mlp: [
    { key: "hidden_dim", label: "Hidden dim", default: 128 },
    { key: "depth", label: "Depth", default: 3 },
    { key: "dropout", label: "Dropout", default: 0.1 },
    { key: "lr", label: "Learning rate", default: 0.001 },
  ],
  transformer: [
    { key: "d_model", label: "d_model", default: 128 },
    { key: "n_heads", label: "n_heads", default: 4 },
    { key: "depth", label: "Depth", default: 3 },
    { key: "lr", label: "Learning rate", default: 0.0005 },
  ],
  gru: [
    { key: "hidden_dim", label: "Hidden dim", default: 128 },
    { key: "depth", label: "Depth", default: 2 },
    { key: "dropout", label: "Dropout", default: 0.1 },
    { key: "lr", label: "Learning rate", default: 0.001 },
  ],
};

function HyperparamEditor({
  arch = "lgb",
  onArchChange,
  params = {},
  onParamChange,
  auto = false,
  onAutoChange,
  architectures = DEFAULT_ARCH,
}) {
  const fields = PARAMS_BY_ARCH[arch] || [];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
        <Kicker style={{ flex: 1 }}>HYPERPARAMS</Kicker>
        <Checkbox
          checked={auto}
          onChange={(e) =>
            onAutoChange && onAutoChange(e.target.checked)
          }
          label="AUTO"
        />
      </div>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
        {architectures.map((a) => {
          const active = a.id === arch;
          return (
            <button
              key={a.id}
              type="button"
              onClick={() => onArchChange && onArchChange(a.id)}
              disabled={auto}
              style={{
                padding: "4px 10px",
                borderRadius: 99,
                border: active
                  ? "1px solid var(--blue)"
                  : "1px solid var(--stroke-ghost)",
                background: active
                  ? "rgba(90,180,255,0.10)"
                  : "transparent",
                color: active ? "var(--blue)" : "var(--ink-dim)",
                fontFamily: "var(--mono)",
                fontSize: 10.5,
                cursor: auto ? "not-allowed" : "pointer",
                opacity: auto ? 0.5 : 1,
                letterSpacing: "0.04em",
              }}
            >
              {a.label}
            </button>
          );
        })}
      </div>
      {fields.length > 0 && (
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "1fr 1fr",
            gap: 8,
            padding: 10,
            border: "1px solid var(--stroke-ghost)",
            borderRadius: 4,
            opacity: auto ? 0.4 : 1,
            pointerEvents: auto ? "none" : "auto",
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
                disabled={auto}
              />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export { HyperparamEditor };
export default HyperparamEditor;
