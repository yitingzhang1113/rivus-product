import React from "react";

/**
 * Card — atomic, presentational container.
 *
 * Backed by the `.card` class in `index.css`. The `variant` prop tweaks
 * the border / background to communicate semantic state (`warn`, `red`,
 * `accent`); `default` and `ghost` map to the canonical card and a
 * borderless transparent surface respectively. The `padding` prop
 * remains for backwards compatibility with callers that need to opt
 * out of the default `var(--pad-card)` padding.
 *
 * @param {{
 *   variant?: 'default' | 'warn' | 'red' | 'accent' | 'ghost',
 *   padding?: 'sm' | 'md' | 'lg' | 'none',
 *   className?: string,
 *   style?: React.CSSProperties,
 *   children?: React.ReactNode,
 *   onClick?: (e: React.MouseEvent<HTMLDivElement>) => void,
 * }} props
 */
const VARIANT_INLINE = {
  default: null,
  warn: {
    borderColor: "color-mix(in srgb, var(--warn) 40%, transparent)",
    background: "color-mix(in srgb, var(--warn) 8%, var(--bg-1))",
  },
  red: {
    borderColor: "color-mix(in srgb, var(--down) 40%, transparent)",
    background: "color-mix(in srgb, var(--down) 8%, var(--bg-1))",
  },
  accent: {
    borderColor: "color-mix(in srgb, var(--accent) 40%, transparent)",
    background: "var(--accent-soft)",
  },
  ghost: {
    border: "none",
    background: "transparent",
  },
};

const PADDING_OVERRIDES = {
  sm: { padding: "8px 10px" },
  md: null, // use the default --pad-card from .card
  lg: { padding: "20px 22px" },
  none: { padding: 0 },
};

function Card({
  variant = "default",
  padding = "md",
  className = "",
  style,
  children,
  onClick,
  ...rest
}) {
  const variantStyle = VARIANT_INLINE[variant] || null;
  const paddingStyle = PADDING_OVERRIDES[padding] || null;

  return (
    <div
      className={`card ${className}`.trim()}
      style={{ ...variantStyle, ...paddingStyle, ...style }}
      onClick={onClick}
      data-variant={variant}
      {...rest}
    >
      {children}
    </div>
  );
}

export { Card };
export default Card;
