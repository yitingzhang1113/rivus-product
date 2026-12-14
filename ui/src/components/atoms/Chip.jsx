import React from "react";

/**
 * Chip — round, uppercase status/filter token. Optional leading dot.
 *
 * @param {{
 *   tone?: 'neutral' | 'accent' | 'up' | 'down' | 'warn' | 'info' | 'violet',
 *   dot?: boolean,
 *   children?: React.ReactNode,
 *   className?: string,
 *   style?: React.CSSProperties,
 * }} props
 */
function Chip({ tone = "neutral", dot = false, className = "", style, children, ...rest }) {
  const toneClass = tone === "neutral" ? "" : tone;
  return (
    <span className={`chip ${toneClass} ${className}`.trim()} style={style} {...rest}>
      {dot && <span className="chip-dot" aria-hidden="true" />}
      {children}
    </span>
  );
}

export { Chip };
export default Chip;
