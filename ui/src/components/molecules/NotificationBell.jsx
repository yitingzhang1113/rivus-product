import React from "react";

/**
 * NotificationBell — bell icon with unread count badge.
 *
 * Visual-only for now — caller may wire `onClick` later to open a panel.
 *
 * @param {{
 *   count?: number,
 *   onClick?: () => void,
 *   className?: string,
 *   style?: React.CSSProperties,
 * }} props
 */
function NotificationBell({ count = 0, onClick, className = "", style }) {
  const wrapStyle = {
    position: "relative",
    display: "inline-flex",
    alignItems: "center",
    justifyContent: "center",
    padding: "4px 8px",
    cursor: onClick ? "pointer" : "default",
    color: "var(--ink-dim)",
    background: "transparent",
    border: "none",
    ...style,
  };

  const badgeStyle = {
    position: "absolute",
    top: 0,
    right: 0,
    minWidth: 14,
    height: 14,
    padding: "0 4px",
    borderRadius: 7,
    background: "var(--red)",
    color: "var(--ink)",
    fontFamily: "var(--mono)",
    fontSize: 9,
    fontWeight: 600,
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    lineHeight: 1,
    pointerEvents: "none",
  };

  return (
    <button
      type="button"
      className={className}
      style={wrapStyle}
      onClick={onClick}
      aria-label={count > 0 ? `${count} notifications` : "notifications"}
    >
      <BellIcon />
      {count > 0 && <span style={badgeStyle}>{count > 99 ? "99+" : count}</span>}
    </button>
  );
}

function BellIcon() {
  return (
    <svg
      width={16}
      height={16}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.6}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9" />
      <path d="M13.73 21a2 2 0 0 1-3.46 0" />
    </svg>
  );
}

export { NotificationBell };
export default NotificationBell;
