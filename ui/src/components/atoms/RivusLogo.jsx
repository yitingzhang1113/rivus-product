import React from "react";

/**
 * RivusLogo — the text wordmark "Rivus." with aqua period.
 * The echo/ripple logo mark is retired; brand is wordmark-only.
 *
 * @param {{ size?: number }} props
 */
function RivusLogo({ size = 19 }) {
  return (
    <span
      className="brand"
      style={{ fontSize: size }}
      aria-label="Rivus"
    >
      Rivus<span className="brand-dot" style={{ color: "var(--accent)" }}>.</span>
    </span>
  );
}

export { RivusLogo };
export default RivusLogo;
