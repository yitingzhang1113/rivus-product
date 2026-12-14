import React from "react";

/**
 * BarChart — vertical or horizontal bar chart. Used for attribution
 * (diverging horizontal), quintile bars (vertical), IC-by-horizon (vertical).
 * Pure SVG.
 *
 * @param {object} props
 * @param {Array<{ label: string, value: number, color?: string }>} [props.data]
 * @param {'horizontal'|'vertical'} [props.orientation='vertical']
 * @param {number} [props.width=300]
 * @param {number} [props.height=160]
 * @param {boolean} [props.showLabels=true]
 * @param {boolean} [props.showValues=true]
 * @param {boolean} [props.diverging=false] If true, zero is the center.
 * @param {string} [props.positiveColor]
 * @param {string} [props.negativeColor]
 * @param {number} [props.barRadius=2]
 * @param {string} [props.className]
 */
function BarChart({
  data = [],
  orientation = "vertical",
  width = 300,
  height = 160,
  showLabels = true,
  showValues = true,
  diverging = false,
  positiveColor = "var(--accent)",
  negativeColor = "var(--red)",
  barRadius = 2,
  className,
}) {
  const safeData = Array.isArray(data) ? data : [];

  if (orientation === "horizontal") {
    return (
      <HorizontalBars
        data={safeData}
        width={width}
        height={height}
        showLabels={showLabels}
        showValues={showValues}
        diverging={diverging}
        positiveColor={positiveColor}
        negativeColor={negativeColor}
        barRadius={barRadius}
        className={className}
      />
    );
  }

  return (
    <VerticalBars
      data={safeData}
      width={width}
      height={height}
      showLabels={showLabels}
      showValues={showValues}
      diverging={diverging}
      positiveColor={positiveColor}
      negativeColor={negativeColor}
      barRadius={barRadius}
      className={className}
    />
  );
}

function VerticalBars({
  data,
  width,
  height,
  showLabels,
  showValues,
  diverging,
  positiveColor,
  negativeColor,
  barRadius,
  className,
}) {
  const M_LEFT = 6;
  const M_RIGHT = 6;
  const M_TOP = showValues ? 16 : 8;
  const M_BOTTOM = showLabels ? 18 : 8;

  const innerX0 = M_LEFT;
  const innerY0 = M_TOP;
  const innerX1 = width - M_RIGHT;
  const innerY1 = height - M_BOTTOM;
  const innerW = Math.max(0, innerX1 - innerX0);
  const innerH = Math.max(0, innerY1 - innerY0);

  const hasData = data.length > 0;
  const values = hasData ? data.map((d) => d.value) : [0];
  const rawMax = Math.max(...values, 0);
  const rawMin = Math.min(...values, 0);

  let yMin;
  let yMax;
  if (diverging) {
    const m = Math.max(Math.abs(rawMin), Math.abs(rawMax)) || 1;
    yMin = -m;
    yMax = m;
  } else {
    yMin = rawMin < 0 ? rawMin : 0;
    yMax = rawMax > 0 ? rawMax : 1;
  }
  const range = yMax - yMin || 1;

  const yFromVal = (v) => innerY1 - ((v - yMin) / range) * innerH;
  const zeroY = yFromVal(0);

  const slotCount = Math.max(1, data.length);
  const slot = innerW / slotCount;
  const barW = slot * 0.6;

  return (
    <svg
      className={className}
      viewBox={`0 0 ${width} ${height}`}
      width={width}
      height={height}
      style={{ display: "block" }}
    >
      {/* Zero baseline */}
      <line
        x1={innerX0}
        y1={zeroY}
        x2={innerX1}
        y2={zeroY}
        stroke="var(--ink-dim, #a3a3a3)"
        strokeWidth={1}
        strokeDasharray="2 3"
        opacity={0.5}
      />

      {data.map((d, i) => {
        const cx = innerX0 + (i + 0.5) * slot;
        const x = cx - barW / 2;
        const isPos = d.value >= 0;
        const yTop = isPos ? yFromVal(d.value) : zeroY;
        const yBot = isPos ? zeroY : yFromVal(d.value);
        const h = Math.max(0, yBot - yTop);
        const fill = d.color || (isPos ? positiveColor : negativeColor);

        return (
          <g key={`vb-${i}`}>
            <rect
              x={x}
              y={yTop}
              width={barW}
              height={h}
              fill={fill}
              opacity={0.88}
              rx={barRadius}
              ry={barRadius}
            />
            {showValues && (
              <text
                x={cx}
                y={isPos ? yTop - 4 : yBot + 11}
                fill={isPos ? positiveColor : negativeColor}
                fontFamily="var(--mono)"
                fontSize={9}
                textAnchor="middle"
                style={{ fontVariantNumeric: "tabular-nums" }}
              >
                {formatBarValue(d.value)}
              </text>
            )}
            {showLabels && (
              <text
                x={cx}
                y={height - 5}
                fill="var(--ink-fade, #6b6b6b)"
                fontFamily="var(--mono)"
                fontSize={9}
                textAnchor="middle"
                letterSpacing="0.04em"
              >
                {d.label}
              </text>
            )}
          </g>
        );
      })}
    </svg>
  );
}

function HorizontalBars({
  data,
  width,
  height,
  showLabels,
  showValues,
  diverging,
  positiveColor,
  negativeColor,
  barRadius,
  className,
}) {
  const M_TOP = 6;
  const M_BOTTOM = 6;
  const labelW = showLabels ? 110 : 6;
  const valueW = showValues ? 52 : 6;
  const M_LEFT = labelW;
  const M_RIGHT = valueW;

  const innerX0 = M_LEFT;
  const innerY0 = M_TOP;
  const innerX1 = width - M_RIGHT;
  const innerY1 = height - M_BOTTOM;
  const innerW = Math.max(0, innerX1 - innerX0);
  const innerH = Math.max(0, innerY1 - innerY0);

  const hasData = data.length > 0;
  const values = hasData ? data.map((d) => d.value) : [0];
  const rawMax = Math.max(...values, 0);
  const rawMin = Math.min(...values, 0);

  let xMin;
  let xMax;
  if (diverging) {
    const m = Math.max(Math.abs(rawMin), Math.abs(rawMax)) || 1;
    xMin = -m;
    xMax = m;
  } else {
    xMin = rawMin < 0 ? rawMin : 0;
    xMax = rawMax > 0 ? rawMax : 1;
  }
  const range = xMax - xMin || 1;

  const xFromVal = (v) => innerX0 + ((v - xMin) / range) * innerW;
  const zeroX = xFromVal(0);

  const slotCount = Math.max(1, data.length);
  const slot = innerH / slotCount;
  const barH = Math.max(4, slot * 0.65);

  return (
    <svg
      className={className}
      viewBox={`0 0 ${width} ${height}`}
      width={width}
      height={height}
      style={{ display: "block" }}
    >
      {/* Zero / center divider */}
      <line
        x1={zeroX}
        y1={innerY0}
        x2={zeroX}
        y2={innerY1}
        stroke="var(--stroke-ghost, #2a2a2a)"
        strokeWidth={1}
      />

      {data.map((d, i) => {
        const cy = innerY0 + (i + 0.5) * slot;
        const y = cy - barH / 2;
        const isPos = d.value >= 0;
        const xLeft = isPos ? zeroX : xFromVal(d.value);
        const xRight = isPos ? xFromVal(d.value) : zeroX;
        const w = Math.max(0, xRight - xLeft);
        const fill = d.color || (isPos ? positiveColor : negativeColor);

        return (
          <g key={`hb-${i}`}>
            {showLabels && (
              <text
                x={labelW - 6}
                y={cy + 3}
                fill="var(--ink-dim, #a3a3a3)"
                fontFamily="var(--mono)"
                fontSize={10}
                textAnchor="end"
              >
                {d.label}
              </text>
            )}
            <rect
              x={xLeft}
              y={y}
              width={w}
              height={barH}
              fill={fill}
              opacity={0.85}
              rx={barRadius}
              ry={barRadius}
            />
            {showValues && (
              <text
                x={isPos ? xRight + 4 : xLeft - 4}
                y={cy + 3}
                fill={isPos ? positiveColor : negativeColor}
                fontFamily="var(--mono)"
                fontSize={10}
                textAnchor={isPos ? "start" : "end"}
                style={{ fontVariantNumeric: "tabular-nums" }}
              >
                {formatBarValue(d.value)}
              </text>
            )}
          </g>
        );
      })}
    </svg>
  );
}

function formatBarValue(v) {
  const sign = v >= 0 ? "+" : "";
  const a = Math.abs(v);
  if (a >= 1000) return `${sign}${(v / 1000).toFixed(1)}k`;
  if (a >= 10) return `${sign}${v.toFixed(1)}`;
  if (a >= 1) return `${sign}${v.toFixed(2)}`;
  return `${sign}${v.toFixed(3)}`;
}

export default BarChart;
export { BarChart };
