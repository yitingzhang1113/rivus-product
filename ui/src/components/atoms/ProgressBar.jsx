import React from "react";

/**
 * ProgressBar — thin determinate bar. value is 0..1 (or 0..100 if max=100).
 *
 * @param {{
 *   value?: number,
 *   max?: number,
 *   tone?: 'accent' | 'up' | 'warn',
 *   className?: string,
 *   style?: React.CSSProperties,
 * }} props
 */
function ProgressBar({ value = 0, max = 1, tone = "accent", className = "", style, ...rest }) {
  const pct = Math.max(0, Math.min(100, (value / max) * 100));
  const toneClass = tone === "accent" ? "" : tone;
  return (
    <div
      className={`progress ${className}`.trim()}
      style={style}
      role="progressbar"
      aria-valuenow={pct}
      aria-valuemin={0}
      aria-valuemax={100}
      {...rest}
    >
      <div className={`progress-fill ${toneClass}`.trim()} style={{ width: `${pct}%` }} />
    </div>
  );
}

export { ProgressBar };
export default ProgressBar;
