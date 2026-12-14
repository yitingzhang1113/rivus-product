import React, { useState } from "react";

/**
 * Select — atomic native `<select>` styled to match Input.
 *
 * Uses the same border, radius, and background as Input. The default
 * browser chevron is suppressed via `appearance: none` and replaced with
 * a chevron rendered via `background-image` (a tiny inline SVG).
 *
 * @param {{
 *   value?: string | number,
 *   onChange?: (e: React.ChangeEvent<HTMLSelectElement>) => void,
 *   children?: React.ReactNode,
 *   className?: string,
 *   style?: React.CSSProperties,
 *   size?: 'sm' | 'md',
 *   disabled?: boolean,
 * }} props
 */
const SIZE_STYLES = {
  sm: { padding: "4px 22px 4px 8px" },
  md: { padding: "6px 24px 6px 10px" },
};

// Inline chevron — colored via `currentColor` won't work for background-image,
// so we hard-encode the muted ink-fade hex from the design tokens. This is
// the chevron *icon*, not a theme color, so it is acceptable per the spec.
const CHEVRON_SVG =
  "url(\"data:image/svg+xml;charset=utf-8,%3Csvg xmlns='http://www.w3.org/2000/svg' width='8' height='8' viewBox='0 0 8 8'%3E%3Cpath fill='none' stroke='%2354657a' stroke-width='1.2' d='M1.5 3 L4 5.5 L6.5 3'/%3E%3C/svg%3E\")";

function Select({
  value,
  onChange,
  children,
  className = "",
  style,
  size = "md",
  disabled = false,
  ...rest
}) {
  const [focused, setFocused] = useState(false);

  const sizing = SIZE_STYLES[size] || SIZE_STYLES.md;

  const selectStyle = {
    border: `1px solid ${focused ? "var(--stroke-dim)" : "var(--stroke-ghost)"}`,
    borderRadius: 5,
    background: `${CHEVRON_SVG} no-repeat right 8px center, var(--bg-2)`,
    color: "var(--ink)",
    fontFamily: "var(--sans)",
    fontSize: 12,
    fontWeight: 450,
    outline: "none",
    appearance: "none",
    WebkitAppearance: "none",
    MozAppearance: "none",
    cursor: disabled ? "not-allowed" : "pointer",
    ...sizing,
    ...style,
  };

  const onFocus = (e) => {
    setFocused(true);
    if (rest.onFocus) rest.onFocus(e);
  };
  const onBlur = (e) => {
    setFocused(false);
    if (rest.onBlur) rest.onBlur(e);
  };

  const { onFocus: _onFocus, onBlur: _onBlur, ...passthrough } = rest;

  return (
    <select
      value={value}
      onChange={onChange}
      disabled={disabled}
      className={`rivus-atom-select ${className}`}
      style={selectStyle}
      onFocus={onFocus}
      onBlur={onBlur}
      {...passthrough}
    >
      {children}
    </select>
  );
}

export { Select };
export default Select;
