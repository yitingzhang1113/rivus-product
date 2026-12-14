import React from "react";

/**
 * Button — atomic, presentational button.
 *
 * Maps the (variant, size) prop pair onto the new CSS-class system in
 * `index.css`:
 *
 *   variant : "default" | "primary" | "ghost" | "red-outline"
 *   size    : "sm" | "md" | "lg" | "xl"
 *
 * The `red-outline` variant has no canonical class in the redesigned
 * stylesheet, so it falls back to a small inline style that uses the
 * `--down` token. Everything else is class-driven.
 *
 * @param {{
 *   variant?: 'primary' | 'ghost' | 'red-outline' | 'default',
 *   size?: 'sm' | 'md' | 'lg' | 'xl',
 *   disabled?: boolean,
 *   onClick?: (e: React.MouseEvent<HTMLButtonElement>) => void,
 *   children?: React.ReactNode,
 *   className?: string,
 *   style?: React.CSSProperties,
 *   type?: 'button' | 'submit' | 'reset',
 * }} props
 */
function Button({
  variant = "default",
  size = "md",
  disabled = false,
  onClick,
  children,
  className = "",
  style,
  type = "button",
  ...rest
}) {
  const variantClass =
    variant === "primary" ? "btn-primary"
      : variant === "ghost" ? "btn-ghost"
      : "";
  const sizeClass =
    size === "sm" ? "btn-sm"
      : size === "lg" ? "btn-lg"
      : size === "xl" ? "btn-xl"
      : "";

  const cls = ["btn", variantClass, sizeClass, className]
    .filter(Boolean)
    .join(" ");

  // The legacy red-outline variant has no class in the redesigned
  // stylesheet — recreate it inline using the down (loss / danger)
  // token so callers don't have to change.
  const inlineRed =
    variant === "red-outline"
      ? {
          background: "transparent",
          border: "1px solid var(--down)",
          color: "var(--down)",
        }
      : null;

  return (
    <button
      type={type}
      onClick={onClick}
      disabled={disabled}
      className={cls}
      style={{ ...inlineRed, ...style }}
      data-variant={variant}
      data-size={size}
      {...rest}
    >
      {children}
    </button>
  );
}

export { Button };
export default Button;
