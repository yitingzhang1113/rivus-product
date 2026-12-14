import React from "react";

/**
 * ScatterChart — pure-SVG XY scatter for plotting alpha-pool style metrics
 * (e.g. peak IC vs. annualized return), grouped by color. Follows the same
 * viewBox/margin conventions as LineChart.jsx — no external chart lib.
 *
 * @param {object} props
 * @param {Array<{x:number, y:number, group?:string, label?:string}>} props.data
 * @param {number} [props.width=700]
 * @param {number} [props.height=420]
 * @param {string} [props.xLabel]
 * @param {string} [props.yLabel]
 * @param {Record<string,string>} [props.groupColors] group name -> CSS color.
 */
function ScatterChart({
  data = [],
  width = 700,
  height = 420,
  xLabel,
  yLabel,
  groupColors = {},
  className,
}) {
  const M_LEFT = 56;
  const M_RIGHT = 16;
  const M_TOP = 16;
  const M_BOTTOM = 36;

  const innerX0 = M_LEFT;
  const innerY0 = M_TOP;
  const innerX1 = width - M_RIGHT;
  const innerY1 = height - M_BOTTOM;
  const innerW = Math.max(0, innerX1 - innerX0);
  const innerH = Math.max(0, innerY1 - innerY0);

  const hasData = Array.isArray(data) && data.length > 0;
  const xs = hasData ? data.map((d) => d.x) : [0, 1];
  const ys = hasData ? data.map((d) => d.y) : [0, 1];

  const domain = (vals) => {
    let lo = Math.min(...vals);
    let hi = Math.max(...vals);
    if (lo === hi) {
      const pad = Math.max(Math.abs(lo) * 0.1, 1);
      lo -= pad;
      hi += pad;
    } else {
      const pad = (hi - lo) * 0.08;
      lo -= pad;
      hi += pad;
    }
    return [lo, hi];
  };
  const [xMin, xMax] = domain(xs);
  const [yMin, yMax] = domain(ys);
  const xRange = xMax - xMin || 1;
  const yRange = yMax - yMin || 1;

  const xFromVal = (v) => innerX0 + ((v - xMin) / xRange) * innerW;
  const yFromVal = (v) => innerY1 - ((v - yMin) / yRange) * innerH;

  const formatTick = (v) => {
    const a = Math.abs(v);
    if (a >= 1000) return `${(v / 1000).toFixed(1)}k`;
    if (a >= 10) return v.toFixed(0);
    if (a >= 1) return v.toFixed(2);
    return v.toFixed(3);
  };

  const tickCount = 5;
  const xTicks = Array.from({ length: tickCount }, (_, k) => xMin + (xRange * k) / (tickCount - 1));
  const yTicks = Array.from({ length: tickCount }, (_, k) => yMin + (yRange * k) / (tickCount - 1));

  const defaultColors = ["var(--accent)", "var(--down)", "#9b6bd8", "#3fb0c9", "#e0a339"];
  const groups = hasData
    ? Array.from(new Set(data.map((d) => d.group ?? "")))
    : [];
  const colorFor = (group) =>
    groupColors[group] || defaultColors[groups.indexOf(group) % defaultColors.length];

  const zeroYVisible = yMin <= 0 && yMax >= 0;
  const zeroY = zeroYVisible ? yFromVal(0) : null;

  return (
    <svg
      className={className}
      viewBox={`0 0 ${width} ${height}`}
      width={width}
      height={height}
      style={{ display: "block" }}
    >
      {/* Grid + y ticks */}
      {yTicks.map((tv, i) => {
        const y = yFromVal(tv);
        return (
          <g key={`yt-${i}`}>
            <line
              x1={innerX0}
              y1={y}
              x2={innerX1}
              y2={y}
              stroke="var(--stroke-ghost, #2a2a2a)"
              strokeWidth={1}
              strokeDasharray="2 4"
            />
            <text
              x={innerX0 - 6}
              y={y + 3}
              fill="var(--ink-fade, #6b6b6b)"
              fontFamily="var(--mono)"
              fontSize={9}
              textAnchor="end"
            >
              {formatTick(tv)}
            </text>
          </g>
        );
      })}

      {/* x ticks */}
      {xTicks.map((tv, i) => {
        const x = xFromVal(tv);
        return (
          <text
            key={`xt-${i}`}
            x={x}
            y={innerY1 + 14}
            fill="var(--ink-fade, #6b6b6b)"
            fontFamily="var(--mono)"
            fontSize={9}
            textAnchor="middle"
          >
            {formatTick(tv)}
          </text>
        );
      })}

      {zeroY !== null && (
        <line
          x1={innerX0}
          y1={zeroY}
          x2={innerX1}
          y2={zeroY}
          stroke="var(--ink-dim, #a3a3a3)"
          strokeWidth={1}
          strokeDasharray="2 3"
          opacity={0.45}
        />
      )}

      {/* Axis lines */}
      <line x1={innerX0} y1={innerY0} x2={innerX0} y2={innerY1} stroke="var(--stroke-dim, #444)" strokeWidth={1} />
      <line x1={innerX0} y1={innerY1} x2={innerX1} y2={innerY1} stroke="var(--stroke-dim, #444)" strokeWidth={1} />

      {/* Points */}
      {hasData &&
        data.map((d, i) => (
          <circle
            key={i}
            cx={xFromVal(d.x)}
            cy={yFromVal(d.y)}
            r={4}
            fill={colorFor(d.group ?? "")}
            fillOpacity={0.85}
            stroke="var(--bg-1, #000)"
            strokeWidth={0.5}
          >
            {d.label && <title>{d.label}</title>}
          </circle>
        ))}

      {/* Axis labels */}
      {xLabel && (
        <text
          x={innerX0 + innerW / 2}
          y={height - 4}
          fill="var(--ink-fade, #6b6b6b)"
          fontFamily="var(--mono)"
          fontSize={10}
          textAnchor="middle"
        >
          {xLabel}
        </text>
      )}
      {yLabel && (
        <text
          x={-(innerY0 + innerH / 2)}
          y={12}
          fill="var(--ink-fade, #6b6b6b)"
          fontFamily="var(--mono)"
          fontSize={10}
          textAnchor="middle"
          transform="rotate(-90)"
        >
          {yLabel}
        </text>
      )}
    </svg>
  );
}

export default ScatterChart;
export { ScatterChart };
