import React, { useRef, useState, useCallback } from "react";

/**
 * LineChart — workhorse SVG line/area chart used for IC, equity, drawdown,
 * turnover, coverage, and other time-series panels. Pure functional, no
 * external chart libs.
 *
 * @param {object} props
 * @param {Array<{ t: string|number, v: number }>} [props.data] x is index if number, date if string.
 * @param {number} [props.width=300]
 * @param {number} [props.height=160]
 * @param {string} [props.color] CSS var or hex; defaults to var(--accent).
 * @param {number} [props.fillOpacity=0] 0–1; > 0 enables area fill.
 * @param {number} [props.strokeWidth=1.5]
 * @param {boolean} [props.dashed=false]
 * @param {boolean} [props.showAxes=true]
 * @param {string[]} [props.xLabels] Optional month/tick labels for x axis.
 * @param {[number, number]} [props.yDomain] Optional explicit y-axis [min, max].
 * @param {number} [props.oosBoundaryFrac] 0–1; when set, draws an amber Test band from this fraction to 1.0.
 * @param {boolean} [props.negative=false] If true, fill below zero with red tint.
 * @param {boolean} [props.gridLines=true]
 * @param {string} [props.className]
 * @param {boolean} [props.crosshair=false] When true, shows a vertical cursor line + dot + tooltip on mouse move.
 * @param {(point: { t: string|number, v: number }, index: number) => string} [props.formatTooltip]
 *        Optional formatter returning the tooltip label for the snapped point.
 */
function LineChart({
  data = [],
  width = 300,
  height = 160,
  color = "var(--accent)",
  fillOpacity = 0,
  strokeWidth = 1.5,
  dashed = false,
  showAxes = true,
  xLabels,
  yDomain,
  oosBoundaryFrac,
  negative = false,
  gridLines = true,
  className,
  crosshair = false,
  formatTooltip,
  style,
}) {
  const svgRef = useRef(null);
  const [cursorIdx, setCursorIdx] = useState(null);

  const M_LEFT = 44;
  const M_RIGHT = 8;
  const M_TOP = 10;
  const M_BOTTOM = 18;

  const innerX0 = M_LEFT;
  const innerY0 = M_TOP;
  const innerX1 = width - M_RIGHT;
  const innerY1 = height - M_BOTTOM;
  const innerW = Math.max(0, innerX1 - innerX0);
  const innerH = Math.max(0, innerY1 - innerY0);

  const hasData = Array.isArray(data) && data.length > 0;
  const values = hasData ? data.map((d) => d.v) : [];

  let yMin;
  let yMax;
  if (yDomain && yDomain.length === 2) {
    yMin = yDomain[0];
    yMax = yDomain[1];
  } else if (hasData) {
    yMin = Math.min(...values);
    yMax = Math.max(...values);
    if (yMin === yMax) {
      const d = Math.max(Math.abs(yMin) * 0.1, 1);
      yMin -= d;
      yMax += d;
    } else {
      const pad = (yMax - yMin) * 0.08;
      yMin -= pad;
      yMax += pad;
    }
  } else {
    yMin = 0;
    yMax = 1;
  }

  const yRange = yMax - yMin || 1;

  const xFromIdx = (i) => {
    if (!hasData || data.length <= 1) return innerX0;
    return innerX0 + (i / (data.length - 1)) * innerW;
  };
  const yFromVal = (v) => innerY1 - ((v - yMin) / yRange) * innerH;

  // Build line path
  let pathD = "";
  for (let i = 0; i < data.length; i++) {
    const x = xFromIdx(i);
    const y = yFromVal(data[i].v);
    pathD += (i === 0 ? "M" : "L") + x.toFixed(2) + "," + y.toFixed(2) + " ";
  }

  // Area fill closes path to baseline (zero if visible, else yMin)
  let areaD = null;
  if (hasData && fillOpacity > 0) {
    const baselineVal = yMin <= 0 && yMax >= 0 ? 0 : yMin;
    const yBase = yFromVal(baselineVal);
    areaD =
      pathD +
      `L${xFromIdx(data.length - 1).toFixed(2)},${yBase.toFixed(2)} ` +
      `L${xFromIdx(0).toFixed(2)},${yBase.toFixed(2)} Z`;
  }

  // Y ticks: aim for ~4–5 ticks based on inner height (~30px spacing)
  const tickCount = Math.max(2, Math.min(5, Math.round(innerH / 30) + 1));
  const yTicks = [];
  for (let k = 0; k < tickCount; k++) {
    const t = yMin + (yRange * k) / (tickCount - 1);
    yTicks.push(t);
  }

  // X tick positions for labels
  let xTickPositions = [];
  if (xLabels && xLabels.length > 0 && hasData) {
    xTickPositions = xLabels.map(
      (_, i) =>
        innerX0 + (xLabels.length === 1 ? innerW / 2 : (i / (xLabels.length - 1)) * innerW)
    );
  } else if (xLabels && xLabels.length > 0) {
    xTickPositions = xLabels.map(
      (_, i) =>
        innerX0 + (xLabels.length === 1 ? innerW / 2 : (i / (xLabels.length - 1)) * innerW)
    );
  }

  // Test band geometry
  let oosX = null;
  if (
    typeof oosBoundaryFrac === "number" &&
    oosBoundaryFrac >= 0 &&
    oosBoundaryFrac <= 1
  ) {
    oosX = innerX0 + oosBoundaryFrac * innerW;
  }

  // Negative fill below zero (clip area path to y >= zeroY)
  let negFillD = null;
  let negClipId = null;
  if (negative && hasData && yMin < 0 && yMax > 0) {
    const zeroY = yFromVal(0);
    negFillD =
      pathD +
      `L${xFromIdx(data.length - 1).toFixed(2)},${zeroY.toFixed(2)} ` +
      `L${xFromIdx(0).toFixed(2)},${zeroY.toFixed(2)} Z`;
    negClipId = `lc-neg-clip-${Math.abs(
      ((width * 31 + height * 17 + data.length * 7) | 0)
    )}`;
  }

  const formatTick = (v) => {
    const a = Math.abs(v);
    if (a >= 1000) return `${(v / 1000).toFixed(a >= 10000 ? 0 : 1)}k`;
    if (a >= 100) return v.toFixed(0);
    if (a >= 1) return v.toFixed(2);
    if (a >= 0.01) return v.toFixed(3);
    return v.toFixed(4);
  };

  const zeroVisible = yMin <= 0 && yMax >= 0;
  const zeroY = zeroVisible ? yFromVal(0) : null;

  // Convert a clientX/clientY mouse event into the nearest data index.
  // We use viewBox coords (0..width, 0..height) so this stays correct even when
  // the SVG is CSS-scaled to fit a container.
  const handleCursorMove = useCallback(
    (e) => {
      if (!crosshair || !hasData || !svgRef.current) return;
      const svg = svgRef.current;
      const rect = svg.getBoundingClientRect();
      if (rect.width === 0) return;
      // Map client X into viewBox X.
      const localX = ((e.clientX - rect.left) / rect.width) * width;
      // Clamp to plot area.
      const clampedX = Math.max(innerX0, Math.min(innerX1, localX));
      // Snap to nearest data index.
      const denom = data.length > 1 ? innerW : 1;
      const frac = data.length > 1 ? (clampedX - innerX0) / denom : 0;
      const idx = Math.max(
        0,
        Math.min(data.length - 1, Math.round(frac * (data.length - 1)))
      );
      setCursorIdx(idx);
    },
    [crosshair, hasData, data, width, innerX0, innerX1, innerW]
  );

  const handleCursorLeave = useCallback(() => {
    if (!crosshair) return;
    setCursorIdx(null);
  }, [crosshair]);

  // Crosshair geometry — only computed when active and the index is valid.
  let crosshairView = null;
  if (crosshair && cursorIdx !== null && hasData && data[cursorIdx]) {
    const point = data[cursorIdx];
    const cx = xFromIdx(cursorIdx);
    const cy = yFromVal(point.v);
    const label =
      typeof formatTooltip === "function"
        ? formatTooltip(point, cursorIdx)
        : formatTick(point.v);
    // Tooltip box geometry: ~6px char width, 14px tall, padded.
    const charWidth = 6;
    const padX = 6;
    const padY = 3;
    const labelText = String(label);
    const boxW = Math.max(28, labelText.length * charWidth + padX * 2);
    const boxH = 16;
    // Prefer right of cursor; flip to left if it would overflow plot area.
    let boxX = cx + 8;
    if (boxX + boxW > innerX1) boxX = cx - 8 - boxW;
    let boxY = cy - boxH - 6;
    if (boxY < innerY0) boxY = cy + 8;
    crosshairView = (
      <g pointerEvents="none">
        <line
          x1={cx}
          y1={innerY0}
          x2={cx}
          y2={innerY1}
          stroke="var(--ink-dim, #a3a3a3)"
          strokeWidth={1}
          strokeDasharray="2 3"
          opacity={0.7}
        />
        <circle
          cx={cx}
          cy={cy}
          r={3}
          fill={color}
          stroke="var(--bg-1, #000)"
          strokeWidth={1}
        />
        <rect
          x={boxX}
          y={boxY}
          width={boxW}
          height={boxH}
          rx={2}
          ry={2}
          fill="var(--bg-1, #111)"
          stroke="var(--stroke-dim, #444)"
          strokeWidth={1}
          opacity={0.95}
        />
        <text
          x={boxX + boxW / 2}
          y={boxY + boxH - padY - 1}
          fill="var(--ink, #eee)"
          fontFamily="var(--mono)"
          fontSize={10}
          textAnchor="middle"
        >
          {labelText}
        </text>
      </g>
    );
  }

  return (
    <svg
      ref={svgRef}
      className={className}
      viewBox={`0 0 ${width} ${height}`}
      width={width}
      height={height}
      style={{ display: "block", ...style }}
      onMouseMove={crosshair ? handleCursorMove : undefined}
      onMouseLeave={crosshair ? handleCursorLeave : undefined}
    >
      {negClipId && (
        <defs>
          <clipPath id={negClipId}>
            <rect
              x={innerX0}
              y={zeroY}
              width={innerW}
              height={Math.max(0, innerY1 - zeroY)}
            />
          </clipPath>
        </defs>
      )}

      {/* Test amber band (behind grid + line) */}
      {oosX !== null && (
        <g>
          <rect
            x={oosX}
            y={innerY0}
            width={innerX1 - oosX}
            height={innerH}
            fill="rgba(240,180,41,0.08)"
          />
          <line
            x1={oosX}
            y1={innerY0}
            x2={oosX}
            y2={innerY1}
            stroke="var(--amber, #f0b429)"
            strokeWidth={1}
            strokeDasharray="3 3"
          />
          <text
            x={oosX + 4}
            y={innerY0 + 9}
            fill="var(--amber, #f0b429)"
            fontFamily="var(--mono)"
            fontSize={9}
            fontWeight={600}
            letterSpacing="0.06em"
          >
            Test
          </text>
        </g>
      )}

      {/* Grid lines + y-axis ticks */}
      {showAxes &&
        yTicks.map((tv, i) => {
          const y = yFromVal(tv);
          return (
            <g key={`yt-${i}`}>
              {gridLines && (
                <line
                  x1={innerX0}
                  y1={y}
                  x2={innerX1}
                  y2={y}
                  stroke="var(--stroke-ghost, #2a2a2a)"
                  strokeWidth={1}
                  strokeDasharray="2 4"
                />
              )}
              <text
                x={innerX0 - 4}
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

      {/* Zero line (if zero is in range and showAxes) */}
      {showAxes && zeroY !== null && (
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

      {/* Area fill */}
      {areaD && (
        <path d={areaD} fill={color} fillOpacity={fillOpacity} stroke="none" />
      )}

      {/* Negative fill (red tint below zero, clipped) */}
      {negFillD && negClipId && (
        <path
          d={negFillD}
          fill="var(--red, #ff5000)"
          fillOpacity={0.18}
          stroke="none"
          clipPath={`url(#${negClipId})`}
        />
      )}

      {/* Line */}
      {hasData && (
        <path
          d={pathD}
          fill="none"
          stroke={color}
          strokeWidth={strokeWidth}
          strokeDasharray={dashed ? "3 3" : undefined}
          strokeLinejoin="round"
          strokeLinecap="round"
        />
      )}

      {/* X-axis labels */}
      {showAxes &&
        xLabels &&
        xLabels.map((lbl, i) => (
          <text
            key={`xl-${i}`}
            x={xTickPositions[i]}
            y={height - 5}
            fill="var(--ink-fade, #6b6b6b)"
            fontFamily="var(--mono)"
            fontSize={9}
            textAnchor="middle"
            letterSpacing="0.04em"
          >
            {lbl}
          </text>
        ))}

      {/* Crosshair overlay (rendered last so it sits on top of the line) */}
      {crosshairView}
    </svg>
  );
}

export default LineChart;
export { LineChart };
