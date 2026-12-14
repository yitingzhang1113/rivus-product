import React from "react";
import Kicker from "../../atoms/Kicker";
import Input from "../../atoms/Input";
import Select from "../../atoms/Select";

/**
 * SplitConfig — IS/OOS date ranges + cross-validation scheme.
 *
 * @param {{
 *   isStart?: string,
 *   isEnd?: string,
 *   oosStart?: string,
 *   oosEnd?: string,
 *   cvScheme?: string,
 *   onChange?: (key: string, value: string) => void,
 *   schemes?: Array<{ value: string, label: string }>,
 * }} props
 */

const DEFAULT_SCHEMES = [
  { value: "rolling", label: "Rolling 5-fold" },
  { value: "expanding", label: "Expanding 5-fold" },
  { value: "purged", label: "Purged K-fold" },
  { value: "single", label: "Single fold" },
];

function Field({ label, children }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 3 }}>
      <span
        style={{
          fontFamily: "var(--mono)",
          fontSize: 10,
          color: "var(--ink-dim)",
        }}
      >
        {label}
      </span>
      {children}
    </div>
  );
}

function SplitConfig({
  isStart = "2022-01-01",
  isEnd = "2024-06-30",
  oosStart = "2024-07-01",
  oosEnd = "2025-01-01",
  cvScheme = "rolling",
  onChange,
  schemes = DEFAULT_SCHEMES,
}) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      <Kicker>IS / OOS SPLIT</Kicker>
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "1fr 1fr",
          gap: 8,
        }}
      >
        <Field label="IS start">
          <Input
            value={isStart}
            onChange={(e) => onChange && onChange("isStart", e.target.value)}
            size="sm"
            mono
            type="date"
          />
        </Field>
        <Field label="IS end">
          <Input
            value={isEnd}
            onChange={(e) => onChange && onChange("isEnd", e.target.value)}
            size="sm"
            mono
            type="date"
          />
        </Field>
        <Field label="OOS start">
          <Input
            value={oosStart}
            onChange={(e) => onChange && onChange("oosStart", e.target.value)}
            size="sm"
            mono
            type="date"
          />
        </Field>
        <Field label="OOS end">
          <Input
            value={oosEnd}
            onChange={(e) => onChange && onChange("oosEnd", e.target.value)}
            size="sm"
            mono
            type="date"
          />
        </Field>
      </div>
      <Field label="CV scheme">
        <Select
          value={cvScheme}
          onChange={(e) => onChange && onChange("cvScheme", e.target.value)}
          size="sm"
        >
          {schemes.map((s) => (
            <option key={s.value} value={s.value}>
              {s.label}
            </option>
          ))}
        </Select>
      </Field>
    </div>
  );
}

export { SplitConfig };
export default SplitConfig;
