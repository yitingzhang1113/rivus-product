import React from "react";

/**
 * SparkLine — tiny inline trend line. No axes, no labels, no fill. Pure SVG.
 *
 * @param {object} props
 * @param {number[]} [props.data] Numeric values; normalized to fit height.
 * @param {number} [props.width=80]
 * @param {number} [props.height=24]
 * @param {string} [props.color] Defaults to var(--accent).
 * @param {number} [props.strokeWidth=1.5]
 * @param {boolean} [props.flat] If true, render in muted ink-fade color.
 * @param {string} [props.className]
 */
function SparkLine({
  data = [],
  width = 80,
  height = 24,
  color = "var(--accent)",
  strokeWidth = 1.5,
  flat = false,
  className,
}) {
  const stroke = flat ? "var(--ink-fade, #6b6b6b)" : color;

  const pad = 2;
  const innerW = Math.max(0, width - pad * 2);
  const innerH = Math.max(0, height - pad * 2);

  const values = Array.isArray(data) ? data : [];
  const n = values.length;

  let pathD = "";
  if (n >= 2) {
    const min = Math.min(...values);
    const max = Math.max(...values);
    const range = max - min || 1;
    for (let i = 0; i < n; i++) {
      const x = pad + (i / (n - 1)) * innerW;
      const y = pad + innerH - ((values[i] - min) / range) * innerH;
      pathD += (i === 0 ? "M" : "L") + x.toFixed(2) + "," + y.toFixed(2) + " ";
    }
  } else if (n === 1) {
    const y = pad + innerH / 2;
    pathD = `M${pad.toFixed(2)},${y.toFixed(2)} L${(pad + innerW).toFixed(2)},${y.toFixed(2)}`;
  }

  return (
    <svg
      className={className}
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      style={{ display: "block" }}
    >
      {pathD && (
        <path
          d={pathD}
          fill="none"
          stroke={stroke}
          strokeWidth={strokeWidth}
          strokeLinejoin="round"
          strokeLinecap="round"
        />
      )}
    </svg>
  );
}

export default SparkLine;
export { SparkLine };
