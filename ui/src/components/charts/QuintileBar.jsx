import React from "react";

function formatBps(v) {
  const sign = v >= 0 ? "+" : "";
  return `${sign}${v.toFixed(1)} bps`;
}

/**
 * QuintileBar — vertical bar chart of forward-return-by-quintile (Q1–Q5).
 *
 * When `data` is empty or omitted the chart renders an explicit empty-state
 * — no synthetic placeholder bars. Real backend data must be passed via
 * `data` for the bars to render.
 *
 * @param {object} props
 * @param {Array<{quintile: 1|2|3|4|5, bps: number}>} [props.data]
 * @param {number} [props.width=200]
 * @param {number} [props.height=140]
 * @param {string} [props.headline] e.g. "Q5−Q1: +18.4 bps".
 * @param {string} [props.className]
 */
function QuintileBar({
  data,
  width = 200,
  height = 140,
  headline,
  className,
}) {
  const hasData = Array.isArray(data) && data.length > 0;

  // Reserve some height below the bar chart for the headline (when provided).
  const headlineH = headline ? 16 : 0;
  const chartH = Math.max(20, height - headlineH);

  if (!hasData) {
    return (
      <div className={className} style={{ width }}>
        <div
          style={{
            height: chartH,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            color: "var(--ink-fade)",
            fontFamily: "var(--mono)",
            fontSize: 11,
            opacity: 0.7,
          }}
          role="status"
        >
          — quintile returns unavailable —
        </div>
      </div>
    );
  }

  // Sort by quintile for stable Q1..Q5 layout.
  const sorted = [...data].sort((a, b) => a.quintile - b.quintile);

  return (
    <div className={className} style={{ width }}>
      <QuintileSvg data={sorted} width={width} height={chartH} />
      {headline && (
        <div
          style={{
            fontFamily: "var(--mono)",
            fontSize: 10,
            color: "var(--accent)",
            textAlign: "center",
            marginTop: 4,
            letterSpacing: "0.04em",
          }}
        >
          {headline}
        </div>
      )}
    </div>
  );
}

function QuintileSvg({ data, width, height }) {
  const M_LEFT = 6;
  const M_RIGHT = 6;
  const M_TOP = 16;
  const M_BOTTOM = 18;
  const innerX0 = M_LEFT;
  const innerY0 = M_TOP;
  const innerX1 = width - M_RIGHT;
  const innerY1 = height - M_BOTTOM;
  const innerW = Math.max(0, innerX1 - innerX0);
  const innerH = Math.max(0, innerY1 - innerY0);

  const values = data.map((d) => d.bps);
  const rawMax = Math.max(...values, 0);
  const rawMin = Math.min(...values, 0);
  const m = Math.max(Math.abs(rawMin), Math.abs(rawMax)) || 1;
  const yMin = -m;
  const yMax = m;
  const range = yMax - yMin || 1;
  const yFromVal = (v) => innerY1 - ((v - yMin) / range) * innerH;
  const zeroY = yFromVal(0);

  const slot = innerW / Math.max(1, data.length);
  const barW = slot * 0.6;

  return (
    <svg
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
        const isPos = d.bps >= 0;
        const yTop = isPos ? yFromVal(d.bps) : zeroY;
        const yBot = isPos ? zeroY : yFromVal(d.bps);
        const h = Math.max(0, yBot - yTop);
        const fill = isPos ? "var(--accent)" : "var(--red, #ff5670)";

        return (
          <g key={`q-${d.quintile}`}>
            <rect
              x={x}
              y={yTop}
              width={barW}
              height={h}
              fill={fill}
              opacity={0.88}
              rx={2}
              ry={2}
            />
            <text
              x={cx}
              y={isPos ? yTop - 4 : yBot + 11}
              fill={fill}
              fontFamily="var(--mono)"
              fontSize={9}
              textAnchor="middle"
              style={{ fontVariantNumeric: "tabular-nums" }}
            >
              {formatBps(d.bps)}
            </text>
            <text
              x={cx}
              y={height - 5}
              fill="var(--ink-fade, #6b6b6b)"
              fontFamily="var(--mono)"
              fontSize={9}
              textAnchor="middle"
              letterSpacing="0.04em"
            >
              Q{d.quintile}
            </text>
          </g>
        );
      })}
    </svg>
  );
}

export default QuintileBar;
export { QuintileBar };
