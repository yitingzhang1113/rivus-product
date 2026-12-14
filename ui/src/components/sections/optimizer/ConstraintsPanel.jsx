import React from "react";
import Kicker from "../../atoms/Kicker";
import Input from "../../atoms/Input";

/**
 * ConstraintsPanel — 3-column grid of editable optimiser constraints.
 *
 * @param {{
 *   constraints?: Object,
 *   onChange?: (key: string, value: string) => void,
 *   fields?: Array<{ key: string, label: string, hint?: string, mono?: boolean, type?: string }>,
 * }} props
 */

const DEFAULT_FIELDS = [
  { key: "max_gross", label: "Max gross", hint: "% of capital", type: "number" },
  { key: "max_net", label: "Max net", hint: "% of capital", type: "number" },
  { key: "max_per_strat", label: "Max per strat", hint: "% of capital", type: "number" },
  { key: "max_corr", label: "Max correlation", hint: "to existing book", type: "number" },
  { key: "min_oos_sharpe", label: "Min OOS Sharpe", type: "number" },
  { key: "max_var_1d", label: "Max VaR · 1d", hint: "USD", type: "number" },
  { key: "fee_taker_bps", label: "Taker fee (bps)", type: "number" },
  { key: "fee_maker_bps", label: "Maker fee (bps)", type: "number" },
  { key: "rebalance_min_bps", label: "Min rebalance edge", hint: "bps", type: "number" },
];

function ConstraintsPanel({
  constraints = {},
  onChange,
  fields = DEFAULT_FIELDS,
}) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      <Kicker>CONSTRAINTS</Kicker>
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(3, 1fr)",
          gap: 10,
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
              {f.hint && (
                <span style={{ color: "var(--ink-fade)" }}> · {f.hint}</span>
              )}
            </span>
            <Input
              value={constraints[f.key] ?? ""}
              onChange={(e) =>
                onChange && onChange(f.key, e.target.value)
              }
              size="sm"
              mono
              type={f.type || "text"}
            />
          </div>
        ))}
      </div>
    </div>
  );
}

export { ConstraintsPanel };
export default ConstraintsPanel;
