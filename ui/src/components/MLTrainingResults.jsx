import React, { useMemo, useState } from "react";
import { Button, Kicker, StatusPill, ProgressBar } from "./atoms";
import { LineChart } from "./charts";
import {
  canonStatus,
  featureImportanceFromJob,
  foldProgress,
  formatJobError,
  formatNum,
  formatStartedAt,
  formatStartedShort,
  getHitRate,
  getIcir,
  getRankIc,
  getValIc,
  lossCurveFromJob,
  progressPct,
  valIcCurveFromJob,
} from "./mlTrainingHelpers";

// ---------- Tabs (small inline component used by the results panel) ----------
function Tabs({ tabs, active, onChange }) {
  return (
    <div className="tabs">
      {tabs.map((t) => (
        <button
          key={t.id}
          type="button"
          className={`tab ${active === t.id ? "active" : ""}`}
          onClick={() => onChange(t.id)}
        >
          {t.label}
        </button>
      ))}
    </div>
  );
}

function mean(values) {
  return values.reduce((acc, v) => acc + v, 0) / values.length;
}

function stddev(values) {
  if (values.length < 2) return 0;
  const avg = mean(values);
  const variance =
    values.reduce((acc, v) => acc + (v - avg) ** 2, 0) / (values.length - 1);
  return Math.sqrt(variance);
}

function foldLabel(fold, fallbackIndex) {
  const raw = fold?.fold_idx ?? fold?.fold ?? fold?.id ?? fallbackIndex + 1;
  return `Fold ${raw}`;
}

function foldValIcPoint(fold, index) {
  const rawFold = fold?.fold_idx ?? fold?.fold ?? fold?.id ?? index + 1;
  const foldNumber = Number(rawFold);
  if (Array.isArray(fold?.series) && fold.series.length > 0) {
    const finiteSeries = fold.series.map(Number).filter((v) => Number.isFinite(v));
    if (finiteSeries.length === 0) return null;
    return {
      id: foldLabel(fold, index),
      foldNumber: Number.isFinite(foldNumber) ? foldNumber : index + 1,
      value: finiteSeries[finiteSeries.length - 1],
    };
  }
  const v = fold?.val_ic ?? fold?.ic ?? null;
  if (v == null || !Number.isFinite(Number(v))) return null;
  return {
    id: foldLabel(fold, index),
    foldNumber: Number.isFinite(foldNumber) ? foldNumber : index + 1,
    value: Number(v),
  };
}

function uniqueTickIndices(length) {
  if (length <= 1) return [0];
  return Array.from(
    new Set([
      0,
      Math.floor((length - 1) * 0.25),
      Math.floor((length - 1) * 0.5),
      Math.floor((length - 1) * 0.75),
      length - 1,
    ]),
  );
}

// ---------- MLFoldChart — Val IC · per fold ----------
function MLFoldChart({ folds }) {
  if (!Array.isArray(folds) || folds.length === 0) return null;
  const points = folds.map(foldValIcPoint).filter(Boolean);
  if (points.length === 0) return null;

  const w = 560;
  const h = 178;
  const margin = { top: 14, right: 12, bottom: 38, left: 52 };
  const plotW = w - margin.left - margin.right;
  const plotH = h - margin.top - margin.bottom;
  const values = points.map((p) => p.value);
  const min = Math.min(0, ...values);
  const max = Math.max(0, ...values);
  const range = max - min || 1;
  const yS = (v) => margin.top + ((max - v) / range) * plotH;
  const xS = (i) =>
    margin.left + (points.length <= 1 ? 0 : (i / (points.length - 1)) * plotW);
  const yTicks = [max, max - range * 0.25, max - range * 0.5, max - range * 0.75, min];
  const xTickIndices = uniqueTickIndices(points.length);
  const path = points
    .map((p, idx) => `${idx === 0 ? "M" : "L"}${xS(idx).toFixed(1)},${yS(p.value).toFixed(1)}`)
    .join(" ");
  const latest = values[values.length - 1];
  const avg = mean(values);
  const spread = stddev(values);
  const hitRate = values.filter((v) => v > 0).length / values.length;
  const best = points.reduce((winner, p) => (p.value > winner.value ? p : winner), points[0]);
  const worst = points.reduce((loser, p) => (p.value < loser.value ? p : loser), points[0]);
  const recent = points.slice(-8).map((p, i, arr) => {
    const prev = points[points.length - arr.length + i - 1];
    return {
      ...p,
      delta: prev ? p.value - prev.value : null,
    };
  });
  const zeroY = yS(0);
  const summary = [
    ["Folds", String(values.length)],
    ["Mean", avg.toFixed(4)],
    ["Latest", latest.toFixed(4)],
    ["Std", spread.toFixed(4)],
    ["Hit rate", `${(hitRate * 100).toFixed(0)}%`],
    ["Range", `${min.toFixed(4)} to ${max.toFixed(4)}`],
  ];
  return (
    <div data-testid="ml-fold-summary">
      <svg
        viewBox={`0 0 ${w} ${h}`}
        width="100%"
        style={{ display: "block", minHeight: 178 }}
        preserveAspectRatio="none"
        data-testid="ml-fold-chart"
      >
        {yTicks.map((tick, i) => (
          <g key={`y-${i}`} data-testid="ml-fold-y-tick">
            <line
              x1={margin.left}
              x2={w - margin.right}
              y1={yS(tick)}
              y2={yS(tick)}
              stroke="var(--line)"
              strokeDasharray={i === 0 || i === yTicks.length - 1 ? "none" : "1 4"}
            />
            <text
              x={margin.left - 8}
              y={yS(tick) + 3}
              textAnchor="end"
              fill="var(--ink-3)"
              fontFamily="var(--mono)"
              fontSize="9.5"
            >
              {tick.toFixed(2)}
            </text>
          </g>
        ))}
        <line
          x1={margin.left}
          x2={w - margin.right}
          y1={zeroY}
          y2={zeroY}
          stroke="var(--muted)"
          strokeDasharray="3 4"
          opacity="0.75"
          data-testid="ml-fold-zero-line"
        />
        <line
          x1={margin.left}
          x2={margin.left}
          y1={margin.top}
          y2={h - margin.bottom}
          stroke="var(--line)"
        />
        <line
          x1={margin.left}
          x2={w - margin.right}
          y1={h - margin.bottom}
          y2={h - margin.bottom}
          stroke="var(--line)"
        />
        {xTickIndices.map((idx) => (
          <g key={`x-${idx}`} data-testid="ml-fold-x-tick">
            <line
              x1={xS(idx)}
              x2={xS(idx)}
              y1={h - margin.bottom}
              y2={h - margin.bottom + 4}
              stroke="var(--line)"
            />
            <text
              x={xS(idx)}
              y={h - margin.bottom + 16}
              textAnchor="middle"
              fill="var(--ink-3)"
              fontFamily="var(--mono)"
              fontSize="9.5"
            >
              {points[idx].foldNumber}
            </text>
          </g>
        ))}
        <text
          x={margin.left + plotW / 2}
          y={h - 7}
          textAnchor="middle"
          fill="var(--ink-3)"
          fontFamily="var(--mono)"
          fontSize="10"
          data-testid="ml-fold-x-axis-label"
        >
          Fold index
        </text>
        <text
          x={12}
          y={margin.top + plotH / 2}
          textAnchor="middle"
          fill="var(--ink-3)"
          fontFamily="var(--mono)"
          fontSize="10"
          transform={`rotate(-90 12 ${margin.top + plotH / 2})`}
          data-testid="ml-fold-y-axis-label"
        >
          Val IC
        </text>
        {points.length > 1 ? (
          <path
            d={path}
            fill="none"
            stroke="var(--up)"
            strokeWidth="2"
            opacity="0.9"
            strokeLinejoin="round"
            strokeLinecap="round"
          />
        ) : (
          <circle cx={xS(0)} cy={yS(points[0].value)} r="3" fill="var(--up)" />
        )}
        {points.length <= 40 &&
          points.map((p, idx) => (
            <circle
              key={`${p.id}-${idx}`}
              cx={xS(idx)}
              cy={yS(p.value)}
              r="2"
              fill="var(--up)"
              opacity="0.85"
            />
          ))}
      </svg>
      <div
        className="ml-legend"
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(92px, 1fr))",
          gap: 8,
        }}
      >
        {summary.map(([label, value]) => (
          <span
            key={label}
            className="ml-legend-band"
            style={{
              display: "inline-flex",
              justifyContent: "space-between",
              gap: 8,
              minWidth: 0,
            }}
          >
            <span>{label}</span>
            <span className="mono">{value}</span>
          </span>
        ))}
      </div>
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))",
          gap: 8,
          marginTop: 8,
        }}
      >
        <span className="ml-legend-band" style={{ display: "inline-flex", gap: 8 }}>
          Best <span className="mono">{best.id} · {best.value.toFixed(4)}</span>
        </span>
        <span className="ml-legend-band" style={{ display: "inline-flex", gap: 8 }}>
          Worst <span className="mono">{worst.id} · {worst.value.toFixed(4)}</span>
        </span>
      </div>
      <div
        className="form-grid"
        data-testid="ml-fold-recent-table"
        style={{
          marginTop: 10,
          paddingBottom: 36,
          gridTemplateColumns: "minmax(74px, 1fr) 1fr 1fr",
        }}
      >
        <div className="form-label">Recent</div>
        <div className="form-label">Val IC</div>
        <div className="form-label">Delta</div>
        {recent.map((p) => (
          <React.Fragment key={p.id}>
            <div className="mono">{p.id}</div>
            <div className="mono">{p.value.toFixed(4)}</div>
            <div className="mono">
              {p.delta == null ? "—" : `${p.delta >= 0 ? "+" : ""}${p.delta.toFixed(4)}`}
            </div>
          </React.Fragment>
        ))}
      </div>
    </div>
  );
}

// ---------- FeatureImportanceList — top-N bars ----------
function FeatureImportanceList({ rows }) {
  if (!Array.isArray(rows) || rows.length === 0) return null;
  const maxImp = Math.max(...rows.map((r) => r.importance));
  return (
    <div className="imp-list" data-testid="ml-importance-list">
      {rows.map((r, i) => (
        <div
          key={`${r.name}-${i}`}
          className="imp-row"
          data-testid={`ml-importance-row-${i}`}
        >
          <div className="imp-rank">{String(i + 1).padStart(2, "0")}</div>
          <div className="imp-id">
            <span className="mono">{r.name}</span>
            {r.fresh && <span className="pill accent">new</span>}
          </div>
          <div className="imp-family">{r.family}</div>
          <div className="imp-bar-wrap">
            <div
              className="imp-bar"
              style={{
                width: `${maxImp > 0 ? (r.importance / maxImp) * 100 : 0}%`,
              }}
            />
          </div>
          <div className="imp-pct">{(r.importance * 100).toFixed(1)}%</div>
        </div>
      ))}
    </div>
  );
}

// ---------- MLRunTabs (Training metrics / Data & config) ----------
function MLRunTabs({ job }) {
  const [tab, setTab] = useState("metrics");

  const trainLoss = useMemo(() => lossCurveFromJob(job), [job]);
  const valIcCurve = useMemo(() => valIcCurveFromJob(job), [job]);

  const panelChart = (data, color, fillOpacity) => {
    if (!data || data.length === 0) {
      return (
        <div
          className="muted"
          style={{
            height: 120,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            fontFamily: "var(--mono)",
            fontSize: 11,
            opacity: 0.7,
          }}
        >
          — not reported by backend yet —
        </div>
      );
    }
    return (
      <LineChart
        data={data}
        width={420}
        height={120}
        color={color}
        fillOpacity={fillOpacity}
        showAxes={true}
        style={{ width: "100%", height: 120 }}
      />
    );
  };

  const lastTrain =
    trainLoss.length > 0 ? trainLoss[trainLoss.length - 1].v : null;
  const lastVal =
    valIcCurve.length > 0 ? valIcCurve[valIcCurve.length - 1].v : null;

  return (
    <>
      <Tabs
        tabs={[
          { id: "metrics", label: "Training metrics" },
          { id: "data", label: "Data & config" },
        ]}
        active={tab}
        onChange={setTab}
      />

      {tab === "metrics" && (
        <div className="grid-2">
          <div className="metric-panel">
            <div className="head">
              <Kicker>Train loss · per fold</Kicker>
              <span className="last">
                {lastTrain != null ? lastTrain.toFixed(3) : "—"}
              </span>
            </div>
            {panelChart(trainLoss, "var(--down)", 0.12)}
          </div>
          <div className="metric-panel">
            <div className="head">
              <Kicker>Val IC · per fold</Kicker>
              <span className="last up">
                {lastVal != null ? lastVal.toFixed(3) : "—"}
              </span>
            </div>
            {panelChart(valIcCurve, "var(--up)", 0.12)}
          </div>
        </div>
      )}

      {tab === "data" && (
        <div className="form-grid">
          <div className="form-label">Worldview</div>
          <div className="mono">{job?.worldview_id || "—"}</div>
          <div className="form-label">Model version</div>
          <div className="mono">{job?.model_version || "—"}</div>
          <div className="form-label">Job id</div>
          <div className="mono" style={{ wordBreak: "break-all" }}>
            {job?.job_id || "—"}
          </div>
          <div className="form-label">Target</div>
          <div className="mono">{job?.label_type || "—"}</div>
          <div className="form-label">Architecture</div>
          <div className="mono">{job?.arch || "—"}</div>
          <div className="form-label">Universe</div>
          <div className="mono">
            {Array.isArray(job?.universe) && job.universe.length > 0
              ? `${job.universe.length} instruments`
              : "—"}
          </div>
          <div className="form-label">Feature source</div>
          <div className="mono">{job?.feature_source || "—"}</div>
          <div className="form-label">Train start</div>
          <div className="mono">{job?.train_start || "—"}</div>
          <div className="form-label">Train end</div>
          <div className="mono">{job?.train_end || "—"}</div>
          <div className="form-label">Started</div>
          <div className="mono">{formatStartedAt(job?.started_at)}</div>
          {(job?.oos_ic != null ||
            job?.oos_sharpe != null ||
            job?.oos_icir != null) && (
            <>
              <div
                className="form-label"
                style={{ gridColumn: "1 / -1", marginTop: 10, fontWeight: 600 }}
              >
                Out-of-sample metrics
              </div>
              <div className="form-label">OOS IC</div>
              <div className="mono">
                {job?.oos_ic != null ? Number(job.oos_ic).toFixed(3) : "—"}
              </div>
              <div className="form-label">OOS ICIR</div>
              <div className="mono">
                {job?.oos_icir != null ? Number(job.oos_icir).toFixed(2) : "—"}
              </div>
              <div className="form-label">OOS Sharpe</div>
              <div className="mono">
                {job?.oos_sharpe != null
                  ? Number(job.oos_sharpe).toFixed(2)
                  : "—"}
              </div>
            </>
          )}
          {Array.isArray(job?.alpha_signal_ids) &&
            job.alpha_signal_ids.length > 0 && (
              <>
                <div
                  className="form-label"
                  style={{
                    gridColumn: "1 / -1",
                    marginTop: 10,
                    fontWeight: 600,
                  }}
                >
                  Alpha features ({job.alpha_signal_ids.length})
                </div>
                <div
                  style={{
                    gridColumn: "1 / -1",
                    maxHeight: 160,
                    overflowY: "auto",
                    background: "var(--bg-2)",
                    borderRadius: "var(--r-sm)",
                    border: "1px solid var(--line)",
                    padding: "6px 10px",
                  }}
                >
                  {job.alpha_signal_ids.map((id) => (
                    <div
                      key={id}
                      className="mono"
                      style={{ fontSize: 11, lineHeight: 1.8 }}
                    >
                      {id}
                    </div>
                  ))}
                </div>
              </>
            )}
        </div>
      )}
    </>
  );
}

// ---------- ValIcPerFoldPanel — wraps MLFoldChart with section state ----------
function ValIcPerFoldPanel({ job }) {
  const status = canonStatus(job?.status, job);
  const folds = useMemo(() => {
    if (!Array.isArray(job?.fold_history)) return [];
    // Treat each fold as a single-point series so MLFoldChart can render any
    // available history. If the backend later returns per-step val_ic arrays,
    // pass them through unchanged.
    return job.fold_history.map((f, i) => {
      if (Array.isArray(f?.val_ic_series) && f.val_ic_series.length > 0) {
        return { id: f.id || `F${i + 1}`, series: f.val_ic_series };
      }
      return f;
    });
  }, [job]);
  if (folds.length === 0) {
    if (status === "training" || status === "evaluating" || status === "queued") {
      return (
        <div className="ml-section-state" data-testid="ml-val-ic-loading">
          Waiting for first fold to complete…
        </div>
      );
    }
    return (
      <div className="ml-section-state" data-testid="ml-val-ic-empty">
        — no fold history reported by backend —
      </div>
    );
  }
  return <MLFoldChart folds={folds} />;
}

// ---------- FeatureImportancePanel — wraps FeatureImportanceList ----------
function FeatureImportancePanel({ rows }) {
  return <FeatureImportanceList rows={rows} />;
}

// ---------- MLTrainingResults — run detail content ----------
// Extracted from MLTrainingView.jsx (formerly RunDetailContent). Renders the
// header, status banners, KPI strip, training-metrics tabs, val-IC fold panel,
// and feature-importance panel for a single training run.
export default function MLTrainingResults({
  job,
  onLog,
}) {
  const status = canonStatus(job.status, job);
  const [showLogs, setShowLogs] = useState(false);
  const ic = getValIc(job);
  const icir = getIcir(job);
  const rankIc = getRankIc(job);
  const hitRate = getHitRate(job);
  const featureImportanceRows = useMemo(() => featureImportanceFromJob(job, 8), [job]);
  const fp = foldProgress(job);
  const pct = progressPct(job);
  const epochLabel =
    fp.total != null ? `${fp.current} / ${fp.total}` : `${fp.current}`;

  return (
    <>
      <div
        className="row"
        style={{
          justifyContent: "space-between",
          alignItems: "flex-start",
          marginBottom: 14,
        }}
      >
        <div>
          <Kicker>Run Detail</Kicker>
          <div
            className="mono mt-8"
            style={{ fontSize: 14, fontWeight: 600, wordBreak: "break-all" }}
          >
            {job.name || job.job_id}
          </div>
          <div className="row gap-8 mt-8">
            <StatusPill status={status} />
            <span className="muted mono" style={{ fontSize: 11 }}>
              {(job.arch || "—")} · {(job.label_type || "—")}
            </span>
          </div>
        </div>
        <div className="row gap-8">
          <Button
            size="sm"
            variant={showLogs ? "primary" : "ghost"}
            onClick={() => {
              const opening = !showLogs;
              setShowLogs(opening);
              if (opening) onLog && onLog(job.job_id);
            }}
          >
            Logs
          </Button>
          <div className="mcp-action-note" role="note">
            Manage via MCP: <code>start_ml_research_campaign</code>
          </div>
        </div>
      </div>

      {showLogs && (
        <div
          style={{
            background: "var(--bg-2)",
            borderRadius: "var(--r-sm)",
            border: "1px solid var(--line)",
            padding: "12px 14px",
            marginBottom: 14,
            maxHeight: 320,
            overflowY: "auto",
          }}
        >
          {Array.isArray(job.logs) && job.logs.length > 0 ? (
            <pre
              style={{
                margin: 0,
                fontFamily: "var(--mono)",
                fontSize: 11,
                lineHeight: 1.6,
                whiteSpace: "pre-wrap",
                wordBreak: "break-all",
              }}
            >
              {job.logs.join("\n")}
            </pre>
          ) : (
            <div className="muted mono" style={{ fontSize: 11 }}>
              — loading logs…
            </div>
          )}
        </div>
      )}

      {(status === "training" || status === "evaluating") && (
        <div
          className="row gap-12 mb-12"
          style={{
            padding: "10px 14px",
            background: "var(--bg-2)",
            borderRadius: "var(--r-sm)",
            border: "1px solid var(--line)",
          }}
        >
          <div className="grow">
            <div className="row gap-8 mb-8">
              <span className="mono" style={{ fontSize: 11 }}>
                Fold {epochLabel}
              </span>
              <span className="muted mono" style={{ fontSize: 11 }}>
                val IC {ic != null ? ic.toFixed(3) : "—"}
              </span>
            </div>
            <ProgressBar value={pct} max={100} />
          </div>
          <span className="mono" style={{ fontSize: 11 }}>
            {formatStartedShort(job.started_at)}
          </span>
        </div>
      )}

      {status === "failed" && (
        <div
          className="row gap-12 mb-12"
          style={{
            padding: "10px 14px",
            background: "color-mix(in srgb, var(--down) 12%, transparent)",
            borderRadius: "var(--r-sm)",
            border:
              "1px solid color-mix(in srgb, var(--down) 30%, transparent)",
          }}
        >
          <span className="mono down" style={{ fontSize: 11, fontWeight: 600 }}>
            FAILED
          </span>
          <span style={{ fontSize: 12 }}>
            {formatJobError(job.error, "Unknown error")}
          </span>
        </div>
      )}

      {status === "interrupted" && (
        <div
          className="row gap-12 mb-12"
          style={{
            padding: "10px 14px",
            background: "color-mix(in srgb, var(--warn) 12%, transparent)",
            borderRadius: "var(--r-sm)",
            border:
              "1px solid color-mix(in srgb, var(--warn) 30%, transparent)",
          }}
        >
          <span className="mono warn" style={{ fontSize: 11, fontWeight: 600 }}>
            INTERRUPTED
          </span>
          <span style={{ fontSize: 12 }}>
            {formatJobError(job.error, "Run was interrupted")}
          </span>
        </div>
      )}

      {(status === "complete" ||
        status === "deployed" ||
        status === "archived") && (
        <div className="kpi-strip-sm mb-12">
          <div className="kpi-cell">
            <Kicker>Val IC</Kicker>
            <div className="kpi-value">{formatNum(ic, 3)}</div>
            <div className="kpi-delta muted">Pearson</div>
          </div>
          <div className="kpi-cell">
            <Kicker>ICIR</Kicker>
            <div className="kpi-value">{formatNum(icir, 2)}</div>
            <div className="kpi-delta muted">IC / std(IC)</div>
          </div>
          <div className="kpi-cell">
            <Kicker>Rank IC</Kicker>
            <div className="kpi-value">{formatNum(rankIc, 3)}</div>
            <div className="kpi-delta muted">Spearman</div>
          </div>
          <div className="kpi-cell">
            <Kicker>Hit Rate</Kicker>
            <div className="kpi-value">
              {hitRate != null ? `${(hitRate * 100).toFixed(1)}%` : "—"}
            </div>
            <div className="kpi-delta muted">sign agreement</div>
          </div>
        </div>
      )}

      <MLRunTabs job={job} />

      <div className="ml-detail-section" data-testid="ml-val-ic-section">
        <Kicker>Val IC · per fold</Kicker>
        <ValIcPerFoldPanel job={job} />
      </div>

      {featureImportanceRows.length > 0 && (
        <div className="ml-detail-section" data-testid="ml-importance-section">
          <Kicker>Feature importance · top 8</Kicker>
          <FeatureImportancePanel rows={featureImportanceRows} />
        </div>
      )}
    </>
  );
}
