import React from "react";

/**
 * Kicker — small monospace, uppercase, wide-letter-spaced label.
 *
 * Backed by the `.kicker` CSS class. All visual styling now lives in
 * `index.css`; the component is a thin wrapper that adds the class
 * and forwards arbitrary props.
 *
 * @param {{
 *   children?: React.ReactNode,
 *   className?: string,
 *   style?: React.CSSProperties,
 * }} props
 */
function Kicker({ children, className = "", style, ...rest }) {
  return (
    <div className={`kicker ${className}`.trim()} style={style} {...rest}>
      {children}
    </div>
  );
}

export { Kicker };
export default Kicker;
