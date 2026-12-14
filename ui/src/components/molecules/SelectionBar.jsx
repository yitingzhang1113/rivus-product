import React from "react";

/**
 * SelectionBar — fixed bottom action bar shown when N rows are selected.
 *
 * @param {{
 *   count: number,
 *   onClear?: () => void,
 *   children?: React.ReactNode,
 *   label?: string,
 *   'data-testid'?: string,
 * }} props
 */
function SelectionBar({ count = 0, onClear, children, label, ...rest }) {
  if (!count || count <= 0) return null;

  const testId = rest["data-testid"];

  const barStyle = {
    position: "fixed",
    bottom: 0,
    left: 0,
    right: 0,
    height: 44,
    background: "var(--bg-3)",
    borderTop: "1px solid var(--stroke-dim)",
    display: "flex",
    alignItems: "center",
    padding: "0 16px",
    gap: 12,
    zIndex: 100,
  };

  const leftStyle = {
    fontFamily: "var(--mono)",
    fontSize: 11,
    color: "var(--ink-dim)",
    letterSpacing: "0.04em",
  };

  const rightStyle = {
    marginLeft: "auto",
    display: "flex",
    alignItems: "center",
    gap: 8,
  };

  const clearBtnStyle = {
    background: "transparent",
    border: "1px solid var(--stroke-ghost)",
    color: "var(--ink-dim)",
    width: 24,
    height: 24,
    borderRadius: 4,
    cursor: "pointer",
    fontSize: 12,
    lineHeight: 1,
    padding: 0,
  };

  return (
    <div
      style={barStyle}
      role="region"
      aria-label="selection actions"
      data-testid={testId}
    >
      <span style={leftStyle}>
        {label || `${count} selected`}
      </span>
      <div style={rightStyle}>
        {children}
        {onClear && (
          <button
            type="button"
            onClick={onClear}
            aria-label="clear selection"
            style={clearBtnStyle}
          >
            ×
          </button>
        )}
      </div>
    </div>
  );
}

export { SelectionBar };
export default SelectionBar;
