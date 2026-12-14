import React from "react";

// EquityCurve renders only real backend-supplied series. The `data` prop
// must be an array of {t, v} points sourced from /api/backtests/{id}/equity
// or equivalent — there is no synthetic fallback. Callers that have no
// data should render an EmptyState instead of mounting this chart.

const DEFAULT_X_LABELS = ["OCT", "NOV", "DEC", "JAN", "FEB", "MAR", "APR"];
const DEFAULT_TIMEFRAMES = ["1W", "1M", "3M", "6M", "YTD", "1Y", "ALL"];

function calcMaxDD(values) {
  if (!values || values.length === 0) {
    return { maxDD: 0, ddStart: 0, ddEnd: 0 };
  }
  let peak = values[0];
  let peakI = 0;
  let maxDD = 0;
  let ddStart = 0;
  let ddEnd = 0;
  for (let i = 0; i < values.length; i++) {
    if (values[i] > peak) {
      peak = values[i];
      peakI = i;
    }
    const dd = peak === 0 ? 0 : (values[i] - peak) / peak;
    if (dd < maxDD) {
      maxDD = dd;
      ddStart = peakI;
      ddEnd = i;
    }
  }
  return { maxDD, ddStart, ddEnd };
}

/**
 * EquityCurve — main portfolio equity chart vs. an optional benchmark. Pure SVG.
 * Renders timeframe pills above the SVG and shades the running max-drawdown
 * region. Extracted from wf_dashboard.jsx and made data-driven.
 *
 * @param {object} props
 * @param {Array<{t: string, v: number}>} [props.portfolioData] portfolio equity values.
 * @param {Array<{t: string, v: number}>} [props.benchmarkData] benchmark (BTC hold) values.
 * @param {number|string} [props.width] SVG width; defaults to '100%' (responsive viewBox).
 * @param {number} [props.height=240]
 * @param {string[]} [props.xLabels] Month labels.
 * @param {string} [props.activeTimeframe='6M']
 * @param {(tf: string) => void} [props.onTimeframeChange]
 * @param {string[]} [props.timeframes]
 * @param {string} [props.className]
 */
function EquityCurve({
  portfolioData = [],
  benchmarkData = [],
  width,
  height = 240,
  xLabels = DEFAULT_X_LABELS,
  activeTimeframe = "6M",
  onTimeframeChange,
  timeframes = DEFAULT_TIMEFRAMES,
  className,
}) {
  // Internal coordinate system — viewBox width fixed at 1000 so the SVG
  // scales fluidly via width="100%".
  const VB_W = 1000;
  const VB_H = height;
  const svgWidth = width == null ? "100%" : width;

  const padL = 50;
  const padR = 10;
  const padT = 20;
  const padB = 22;
  const innerW = VB_W - padL - padR;
  const innerH = VB_H - padT - padB;

  const portfolio = Array.isArray(portfolioData) ? portfolioData : [];
  const benchmark = Array.isArray(benchmarkData) ? benchmarkData : [];

  const portVals = portfolio.map((d) => d.v);
  const benchVals = benchmark.map((d) => d.v);
  const all = [...portVals, ...benchVals];
  const hasData = all.length > 0;

  let minV;
  let maxV;
  if (hasData) {
    minV = Math.min(...all) * 0.995;
    maxV = Math.max(...all) * 1.005;
    if (minV === maxV) {
      const d = Math.max(Math.abs(minV) * 0.05, 1);
      minV -= d;
      maxV += d;
    }
  } else {
    minV = 0;
    maxV = 1;
  }

  const n = portfolio.length;
  const xPort = (i) =>
    n <= 1 ? padL : padL + (i / (n - 1)) * innerW;
  const xBench = (i) =>
    benchmark.length <= 1
      ? padL
      : padL + (i / (benchmark.length - 1)) * innerW;
  const yScale = (v) =>
    padT + innerH - ((v - minV) / (maxV - minV || 1)) * innerH;

  const portPath = portfolio
    .map(
      (d, i) =>
        `${i === 0 ? "M" : "L"}${xPort(i).toFixed(1)},${yScale(d.v).toFixed(1)}`
    )
    .join(" ");
  const benchPath = benchmark
    .map(
      (d, i) =>
        `${i === 0 ? "M" : "L"}${xBench(i).toFixed(1)},${yScale(d.v).toFixed(1)}`
    )
    .join(" ");
  const areaPath =
    portfolio.length > 0
      ? `${portPath} L${xPort(n - 1).toFixed(1)},${(padT + innerH).toFixed(1)} L${padL},${(padT + innerH).toFixed(1)} Z`
      : "";

  const dd = calcMaxDD(portVals);

  const yTicks = [0, 1, 2, 3, 4].map((k) => minV + ((maxV - minV) * k) / 4);

  return (
    <div className={className}>
      {/* Timeframe pills row */}
      {timeframes && timeframes.length > 0 && (
        <div
          style={{
            display: "flex",
            gap: 4,
            marginBottom: 8,
            justifyContent: "flex-end",
          }}
        >
          {timeframes.map((tf) => {
            const active = tf === activeTimeframe;
            return (
              <span
                key={tf}
                onClick={() => onTimeframeChange && onTimeframeChange(tf)}
                style={{
                  fontFamily: "var(--mono)",
                  fontSize: 10,
                  letterSpacing: "0.06em",
                  padding: "3px 8px",
                  borderRadius: 3,
                  cursor: onTimeframeChange ? "pointer" : "default",
                  background: active ? "var(--ink, #f5f5f5)" : "transparent",
                  color: active ? "#0a1612" : "var(--ink-fade, #6b6b6b)",
                  userSelect: "none",
                }}
              >
                {tf}
              </span>
            );
          })}
        </div>
      )}

      <svg
        width={svgWidth}
        height={VB_H}
        viewBox={`0 0 ${VB_W} ${VB_H}`}
        preserveAspectRatio="none"
        style={{ display: "block" }}
      >
        {/* Grid + y-axis */}
        {yTicks.map((tv, i) => (
          <g key={`yt-${i}`}>
            <line
              x1={padL}
              x2={VB_W - padR}
              y1={yScale(tv)}
              y2={yScale(tv)}
              stroke="var(--stroke-ghost, #2a2a2a)"
              strokeWidth={1}
              strokeDasharray="2 4"
            />
            <text
              x={4}
              y={yScale(tv) + 3}
              fontSize={9.5}
              fontFamily="var(--mono)"
              fill="var(--ink-fade, #6b6b6b)"
              textAnchor="start"
            >
              ${(tv / 1000).toFixed(0)}k
            </text>
          </g>
        ))}

        {/* Drawdown shaded region */}
        {hasData && portfolio.length > 1 && dd.ddEnd > dd.ddStart && (
          <>
            <rect
              x={xPort(dd.ddStart)}
              y={padT}
              width={Math.max(xPort(dd.ddEnd) - xPort(dd.ddStart), 2)}
              height={innerH}
              fill="rgba(255,86,112,0.05)"
            />
            <text
              x={(xPort(dd.ddStart) + xPort(dd.ddEnd)) / 2}
              y={padT + 13}
              fontSize={9.5}
              fontFamily="var(--mono)"
              fill="var(--red, #ff5670)"
              textAnchor="middle"
            >
              max DD -{Math.abs(dd.maxDD * 100).toFixed(1)}%
            </text>
          </>
        )}

        {/* Benchmark line */}
        {benchmark.length > 0 && (
          <path
            d={benchPath}
            fill="none"
            stroke="var(--ink-ghost, #444)"
            strokeWidth={1.2}
            strokeDasharray="3 3"
          />
        )}

        {/* Equity area + line */}
        {portfolio.length > 0 && (
          <>
            <path d={areaPath} fill="rgba(59,214,166,0.06)" />
            <path
              d={portPath}
              fill="none"
              stroke="var(--accent, #3bd6a6)"
              strokeWidth={1.8}
            />
          </>
        )}

        {/* X-axis labels */}
        {xLabels &&
          xLabels.length > 0 &&
          xLabels.map((m, i) => {
            const x =
              padL +
              (xLabels.length === 1
                ? innerW / 2
                : (i / (xLabels.length - 1)) * innerW);
            return (
              <text
                key={`xl-${i}`}
                x={x}
                y={VB_H - 5}
                fontSize={9.5}
                fontFamily="var(--mono)"
                fill="var(--ink-fade, #6b6b6b)"
                textAnchor="middle"
              >
                {m}
              </text>
            );
          })}

        {/* Legend top-right */}
        <g transform={`translate(${VB_W - 220}, 14)`}>
          <circle cx={0} cy={0} r={3} fill="var(--accent, #3bd6a6)" />
          <text
            x={8}
            y={3}
            fontSize={10}
            fontFamily="var(--mono)"
            fill="var(--ink-dim, #a3a3a3)"
          >
            portfolio · net
          </text>
          <circle cx={120} cy={0} r={3} fill="var(--ink-ghost, #444)" />
          <text
            x={128}
            y={3}
            fontSize={10}
            fontFamily="var(--mono)"
            fill="var(--ink-fade, #6b6b6b)"
          >
            BTC hold
          </text>
        </g>
      </svg>
    </div>
  );
}

export default EquityCurve;
export { EquityCurve };
