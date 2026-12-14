import React from "react";

/**
 * Tag — small mono badge, optionally removable via the `×` affordance.
 *
 * Backed by the `.tag` CSS class. The `color` prop layers a thin
 * inline override on top of the class so semantic tints (`accent`,
 * `amber`, `red`) keep working without polluting the stylesheet with
 * one-off variants.
 *
 * @param {{
 *   children?: React.ReactNode,
 *   onRemove?: (e: React.MouseEvent<HTMLSpanElement>) => void,
 *   color?: 'default' | 'accent' | 'amber' | 'red',
 *   className?: string,
 *   style?: React.CSSProperties,
 * }} props
 */
const COLOR_INLINE = {
  default: null,
  accent: {
    background: "var(--accent-soft)",
    color: "var(--accent)",
    borderColor: "color-mix(in srgb, var(--accent) 35%, transparent)",
  },
  amber: {
    background: "color-mix(in srgb, var(--warn) 12%, transparent)",
    color: "var(--warn)",
    borderColor: "color-mix(in srgb, var(--warn) 35%, transparent)",
  },
  red: {
    background: "color-mix(in srgb, var(--down) 12%, transparent)",
    color: "var(--down)",
    borderColor: "color-mix(in srgb, var(--down) 35%, transparent)",
  },
};

function Tag({
  children,
  onRemove,
  color = "default",
  className = "",
  style,
  ...rest
}) {
  const palette = COLOR_INLINE[color] || null;

  // The base `.tag` class is `display: inline-block`; switch to inline-flex
  // when the close button is present so the `×` aligns with the label.
  const layout = onRemove
    ? { display: "inline-flex", alignItems: "center", gap: 4 }
    : null;

  const removeStyle = {
    fontSize: 10,
    cursor: "pointer",
    opacity: 0.6,
    transition: "opacity 100ms",
    lineHeight: 1,
  };

  const onRemoveMouseEnter = (e) => {
    e.currentTarget.style.opacity = "1";
  };
  const onRemoveMouseLeave = (e) => {
    e.currentTarget.style.opacity = "0.6";
  };

  return (
    <span
      className={`tag ${className}`.trim()}
      style={{ ...layout, ...palette, ...style }}
      data-color={color}
      {...rest}
    >
      {children}
      {onRemove && (
        <span
          role="button"
          aria-label="Remove"
          onClick={onRemove}
          onMouseEnter={onRemoveMouseEnter}
          onMouseLeave={onRemoveMouseLeave}
          style={removeStyle}
        >
          ×
        </span>
      )}
    </span>
  );
}

export { Tag };
export default Tag;
