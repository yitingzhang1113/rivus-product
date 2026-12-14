import React from "react";

/**
 * Divider — 1px ghost line, horizontal by default.
 *
 * Pass `vertical` for a vertical rule (commonly used inside flex toolbars).
 *
 * @param {{
 *   vertical?: boolean,
 *   className?: string,
 *   style?: React.CSSProperties,
 * }} props
 */
function Divider({ vertical = false, className = "", style, ...rest }) {
  const baseStyle = vertical
    ? {
        width: 1,
        background: "var(--stroke-ghost)",
        alignSelf: "stretch",
      }
    : {
        height: 1,
        width: "100%",
        background: "var(--stroke-ghost)",
      };

  return (
    <div
      className={className}
      style={{ ...baseStyle, ...style }}
      role="separator"
      aria-orientation={vertical ? "vertical" : "horizontal"}
      {...rest}
    />
  );
}

export { Divider };
export default Divider;
