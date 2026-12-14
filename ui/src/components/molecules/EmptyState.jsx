import React from "react";
import Button from "../atoms/Button";

/**
 * EmptyState — centered placeholder with optional call-to-action.
 *
 * @param {{
 *   message?: React.ReactNode,
 *   action?: { label: string, onClick: () => void },
 *   icon?: React.ReactNode,
 *   className?: string,
 *   style?: React.CSSProperties,
 * }} props
 */
function EmptyState({ message = "No data", action, icon, className = "", style }) {
  const wrapStyle = {
    display: "flex",
    flexDirection: "column",
    alignItems: "center",
    justifyContent: "center",
    gap: 12,
    padding: 40,
    color: "var(--ink-dim)",
    fontSize: 13,
    textAlign: "center",
    ...style,
  };

  return (
    <div className={className} style={wrapStyle} role="status">
      {icon && (
        <div
          style={{
            fontSize: 24,
            opacity: 0.4,
            color: "var(--ink-fade)",
            lineHeight: 1,
          }}
        >
          {icon}
        </div>
      )}
      <div>{message}</div>
      {action && (
        <Button variant="primary" size="sm" onClick={action.onClick}>
          {action.label}
        </Button>
      )}
    </div>
  );
}

export { EmptyState };
export default EmptyState;
