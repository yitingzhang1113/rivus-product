import React, { useState } from "react";

/**
 * Input — atomic text input mirroring the wireframe `.w-input` style.
 *
 * The component is controlled via `value` + `onChange` like a native input
 * and forwards any additional props (e.g. `type`, `min`, `max`, `step`,
 * `name`, `aria-*`) to the underlying `<input>`.
 *
 * @param {{
 *   value?: string | number,
 *   onChange?: (e: React.ChangeEvent<HTMLInputElement>) => void,
 *   placeholder?: string,
 *   mono?: boolean,
 *   size?: 'sm' | 'md',
 *   className?: string,
 *   style?: React.CSSProperties,
 *   disabled?: boolean,
 * }} props
 */
const SIZE_STYLES = {
  sm: { padding: "4px 8px" },
  md: { padding: "6px 10px" },
};

function Input({
  value,
  onChange,
  placeholder,
  mono = false,
  size = "md",
  className = "",
  style,
  disabled = false,
  ...rest
}) {
  const [focused, setFocused] = useState(false);

  const fontStyle = mono
    ? { fontFamily: "var(--mono)", fontSize: 11 }
    : { fontFamily: "var(--sans)", fontSize: 12, fontWeight: 450 };

  const sizing = SIZE_STYLES[size] || SIZE_STYLES.md;

  const inputStyle = {
    border: `1px solid ${focused ? "var(--stroke-dim)" : "var(--stroke-ghost)"}`,
    borderRadius: 5,
    background: "var(--bg-2)",
    color: "var(--ink)",
    outline: "none",
    ...fontStyle,
    ...sizing,
    ...style,
  };

  // Handlers compose with caller-supplied onFocus / onBlur in `rest`.
  const onFocus = (e) => {
    setFocused(true);
    if (rest.onFocus) rest.onFocus(e);
  };
  const onBlur = (e) => {
    setFocused(false);
    if (rest.onBlur) rest.onBlur(e);
  };

  // Strip the consumed handlers so they aren't double-applied.
  const { onFocus: _onFocus, onBlur: _onBlur, ...passthrough } = rest;

  return (
    <input
      value={value}
      onChange={onChange}
      placeholder={placeholder}
      disabled={disabled}
      className={`rivus-atom-input ${className}`}
      style={inputStyle}
      onFocus={onFocus}
      onBlur={onBlur}
      {...passthrough}
    />
  );
}

export { Input };
export default Input;
