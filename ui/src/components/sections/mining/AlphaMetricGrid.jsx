import React from "react";
import Kicker from "../../atoms/Kicker";
import LineChart from "../../charts/LineChart";
import BarChart from "../../charts/BarChart";
import QuintileBar from "../../charts/QuintileBar";

const METRIC_HELP = {
  "ROLLING IC · 60D":
    "Mean rank correlation over the latest 60-day window. It checks whether higher alpha scores tend to line up with higher forward returns; it does not include fees or portfolio construction.",
  "CUMULATIVE IC":
    "Cumulative sum of daily mean rank IC. A rising line means the signal has been directionally consistent over time; magnitude is not a portfolio return.",
  "IC BY HORIZON":
    "Rank IC measured at different forward-return horizons. The selected peak horizon can pass acceptance even when portfolio PnL is weak.",
  "LONG-SHORT RETURN":
    "Cumulative return of a no-fee diagnostic portfolio: long the highest-score bucket and short the lowest-score bucket. It is a simulation diagnostic, not a live trading result.",
  "LONG-SHORT DRAWDOWN":
    "Drawdown of the long-short diagnostic return curve from its running high. It should be zero or negative; larger negative values mean deeper losses.",
  "SIGNAL AUTOCORR":
    "Rank autocorrelation of the signal at lags 1-5. Values near 1 mean rankings barely change; values near 0 mean rankings refresh quickly.",
  TURNOVER:
    "Normalized mean rank change between adjacent bars. It is a 0-1 fraction, not a percent; 0 means the ranking is flat.",
  COVERAGE:
    "Fraction of worldview instruments with finite signal values at each timestamp. It is bounded from 0 to 1.",
  "QUINTILE RETURNS":
    "Forward returns by five score buckets. Ideally the buckets separate monotonically; messy buckets suggest weak economic signal even if IC passes.",
};

/**
 * AlphaMetricGrid — 3×3 grid of diagnostic charts for a single alpha.
 *
 * Panels (in row-major order):
 *   1. Rolling IC               — line, Test band overlay
 *   2. Cumulative IC            — line, Test band overlay
 *   3. IC by horizon            — bar
 *   4. Long-short return        — line
 *   5. Long-short drawdown      — line
 *   6. Signal autocorrelation   — bar
 *   7. Turnover                 — line
 *   8. Coverage                 — line
 *   9. Quintile bar             — QuintileBar
 *
 * Real data only — when a metric series is missing (or empty) the panel
 * renders an explicit empty-state instead of synthetic placeholder data.
 *
 * @param {{
 *   metrics?: {
 *     rolling_ic?: Array<{t: number, v: number}> | number[],
 *     cum_ic?: Array<{t: number, v: number}> | number[],
 *     ic_by_horizon?: Array<{label: string, value: number}>,
 *     ls_equity?: Array<{t: number, v: number}> | number[],
 *     ls_drawdown?: Array<{t: number, v: number}> | number[],
 *     signal_autocorr?: Array<{label: string, value: number}>,
 *     turnover?: Array<{t: number, v: number}> | number[],
 *     coverage?: Array<{t: number, v: number}> | number[],
 *     quintile?: Array<{quintile: number, bps: number}>,
 *   },
 *   oosFraction?: number,
 * }} props
 */

function isNonEmptyArray(value) {
  return Array.isArray(value) && value.length > 0;
}

function PanelEmpty({ message = "No data" }) {
  return (
    <div
      style={{
        height: 120,
        display: "flex",
        alignItems: "flex-start",
        justifyContent: "flex-start",
        color: "var(--ink-fade)",
        fontFamily: "var(--mono)",
        fontSize: 11,
        letterSpacing: "0.04em",
        opacity: 0.7,
        paddingTop: 10,
        textAlign: "left",
      }}
      role="status"
    >
      — {message} —
    </div>
  );
}

function AlphaMetricGrid({ metrics = {}, oosFraction = 0.3 }) {
  const m = metrics || {};

  const panels = [
    {
      kicker: "ROLLING IC · 60D",
      node: isNonEmptyArray(m.rolling_ic) ? (
        <LineChart
          data={m.rolling_ic}
          oosBoundaryFrac={1 - oosFraction}
          height={120}
        />
      ) : (
        <PanelEmpty message="rolling IC unavailable" />
      ),
    },
    {
      kicker: "CUMULATIVE IC",
      node: isNonEmptyArray(m.cum_ic) ? (
        <LineChart
          data={m.cum_ic}
          oosBoundaryFrac={1 - oosFraction}
          height={120}
        />
      ) : (
        <PanelEmpty message="cumulative IC unavailable" />
      ),
    },
    {
      kicker: "IC BY HORIZON",
      node: isNonEmptyArray(m.ic_by_horizon) ? (
        <BarChart data={m.ic_by_horizon} height={120} />
      ) : (
        <PanelEmpty message="IC-by-horizon unavailable" />
      ),
    },
    {
      kicker: "LONG-SHORT RETURN",
      node: isNonEmptyArray(m.ls_equity) ? (
        <LineChart
          data={m.ls_equity}
          oosBoundaryFrac={1 - oosFraction}
          height={120}
        />
      ) : (
        <PanelEmpty message="long-short return unavailable" />
      ),
    },
    {
      kicker: "LONG-SHORT DRAWDOWN",
      node: isNonEmptyArray(m.ls_drawdown) ? (
        <LineChart
          data={m.ls_drawdown}
          oosBoundaryFrac={1 - oosFraction}
          height={120}
          color="var(--red)"
          negative
        />
      ) : (
        <PanelEmpty message="long-short drawdown unavailable" />
      ),
    },
    {
      kicker: "SIGNAL AUTOCORR",
      node: isNonEmptyArray(m.signal_autocorr) ? (
        <BarChart data={m.signal_autocorr} height={120} />
      ) : (
        <PanelEmpty message="signal autocorr unavailable" />
      ),
    },
    {
      kicker: "TURNOVER",
      node: isNonEmptyArray(m.turnover) ? (
        <LineChart data={m.turnover} height={120} yDomain={[0, 1]} />
      ) : (
        <PanelEmpty message="turnover unavailable" />
      ),
    },
    {
      kicker: "COVERAGE",
      node: isNonEmptyArray(m.coverage) ? (
        <LineChart data={m.coverage} height={120} yDomain={[0, 1]} />
      ) : (
        <PanelEmpty message="coverage unavailable" />
      ),
    },
    {
      kicker: "QUINTILE RETURNS",
      node: isNonEmptyArray(m.quintile) ? (
        <QuintileBar data={m.quintile} height={120} />
      ) : (
        <PanelEmpty message="quintile returns unavailable" />
      ),
    },
  ];

  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "repeat(3, 1fr)",
        gap: 12,
      }}
    >
      {panels.map((p) => (
        <Panel key={p.kicker} kicker={p.kicker} help={METRIC_HELP[p.kicker]}>
          {p.node}
        </Panel>
      ))}
    </div>
  );
}

function MetricInfo({ text }) {
  if (!text) return null;
  return (
    <span
      className="metric-info"
      tabIndex={0}
      title={text}
      aria-label={`${text}`}
    >
      i
      <span className="metric-info-tooltip" role="tooltip">
        {text}
      </span>
    </span>
  );
}

function Panel({ kicker, help, children }) {
  return (
    <div
      style={{
        background: "var(--bg-2)",
        border: "1px solid var(--stroke-ghost)",
        borderRadius: 4,
        padding: 8,
        minWidth: 0,
        textAlign: "left",
      }}
    >
      <div className="metric-panel-title">
        <Kicker>{kicker}</Kicker>
        <MetricInfo text={help} />
      </div>
      <div style={{ minWidth: 0, overflow: "hidden" }}>{children}</div>
    </div>
  );
}

export { AlphaMetricGrid };
export default AlphaMetricGrid;
