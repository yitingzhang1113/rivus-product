import React from "react";

/**
 * Banner — a verdict / callout strip with an accent left-rule, a round
 * glyph mark, a headline + sub, and an optional actions slot.
 *
 * @param {{
 *   tone?: 'accent' | 'up' | 'warn' | 'down' | 'info',
 *   mark?: React.ReactNode,
 *   title?: React.ReactNode,
 *   children?: React.ReactNode,
 *   actions?: React.ReactNode,
 *   className?: string,
 *   style?: React.CSSProperties,
 * }} props
 */
function Banner({ tone = "accent", mark, title, children, actions, className = "", style, ...rest }) {
  const toneClass = tone === "accent" ? "" : `tone-${tone}`;
  const defaultMark =
    tone === "up"
      ? "✓"
      : tone === "down"
        ? "✕"
        : tone === "warn"
          ? "!"
          : tone === "info"
            ? "i"
            : "▦";
  return (
    <div className={`banner ${toneClass} ${className}`.trim()} style={style} {...rest}>
      <div className="banner-mark" aria-hidden="true">{mark ?? defaultMark}</div>
      <div className="grow">
        {title && <div className="banner-head">{title}</div>}
        {children && <div className="banner-sub">{children}</div>}
      </div>
      {actions && <div className="banner-actions">{actions}</div>}
    </div>
  );
}

export { Banner };
export default Banner;
