import React from "react";

/**
 * Checkbox — atomic, custom-styled checkbox with optional label.
 *
 * The native `<input type="checkbox">` is visually hidden (1px,
 * sr-only-style) so screen readers and keyboards still see a real
 * control while we render the wireframe-styled `.w-check` square.
 *
 * @param {{
 *   checked?: boolean,
 *   onChange?: (e: React.ChangeEvent<HTMLInputElement>) => void,
 *   label?: React.ReactNode,
 *   disabled?: boolean,
 *   className?: string,
 *   style?: React.CSSProperties,
 * }} props
 */
function Checkbox({
  checked = false,
  onChange,
  label,
  disabled = false,
  className = "",
  style,
  ...rest
}) {
  const ariaLabel =
    typeof label === "string" && rest["aria-label"] === undefined
      ? label
      : rest["aria-label"];

  const wrapperStyle = {
    display: "inline-flex",
    alignItems: "center",
    gap: 6,
    cursor: disabled ? "not-allowed" : "pointer",
    opacity: disabled ? 0.4 : 1,
    ...style,
  };

  const boxStyle = {
    display: "inline-flex",
    alignItems: "center",
    justifyContent: "center",
    width: 16,
    height: 16,
    borderRadius: 3,
    border: `1px solid ${checked ? "var(--accent)" : "var(--stroke-dim)"}`,
    background: checked ? "rgba(59,214,166,0.10)" : "transparent",
    color: "var(--accent)",
    fontFamily: "var(--mono)",
    fontSize: 10,
    flex: "0 0 auto",
  };

  const labelStyle = {
    fontFamily: "var(--sans)",
    fontSize: 12,
    color: "var(--ink-dim)",
    marginLeft: 8,
  };

  // Hidden native input for accessibility — keeps focus + keyboard
  // behavior while the visible square shows the rendered state.
  const hiddenInputStyle = {
    position: "absolute",
    width: 1,
    height: 1,
    opacity: 0,
    pointerEvents: "none",
    margin: -1,
  };

  const { "aria-label": _ariaLabel, ...passthrough } = rest;

  return (
    <label className={className} style={wrapperStyle}>
      <input
        type="checkbox"
        checked={checked}
        onChange={onChange}
        disabled={disabled}
        aria-label={ariaLabel}
        style={hiddenInputStyle}
        {...passthrough}
      />
      <span style={boxStyle} aria-hidden="true">
        {checked ? "✓" : ""}
      </span>
      {label !== undefined && label !== null && (
        <span style={labelStyle}>{label}</span>
      )}
    </label>
  );
}

export { Checkbox };
export default Checkbox;
