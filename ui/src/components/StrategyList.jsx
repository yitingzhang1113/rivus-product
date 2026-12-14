import React, { useMemo } from "react";
import { Button } from "./atoms";
import { fmtNum, fmtPct } from "../utils/formatters";

// ── AlphaChips — small pill row rendering each alpha id as a chip ──
function AlphaChips({ alphaIds, testId }) {
  const ids = Array.isArray(alphaIds) ? alphaIds : [];
  if (ids.length === 0) {
    return (
      <div
        data-testid={testId}
        className="mono muted"
        style={{ fontSize: 10, marginTop: 3 }}
      >
        —
      </div>
    );
  }
  return (
    <div
      data-testid={testId}
      className="row gap-4"
      style={{ marginTop: 3, flexWrap: "wrap" }}
    >
      {ids.map((id) => (
        <span
          key={id}
          className="alpha-chip"
          style={{
            fontSize: 10,
            background: "var(--bg-3)",
            border: "1px solid var(--stroke-ghost)",
            padding: "1px 6px",
            borderRadius: 3,
          }}
        >
          {id}
        </span>
      ))}
    </div>
  );
}

function chipToneForStage(stage, mode) {
  if (stage === "running") return "up";
  if (mode === "live") return "accent";
  if (stage === "paper") return "info";
  if (stage === "draft") return "info";
  if (stage === "stopped") return "warn";
  return "info";
}

function statusLabelForRow(stage, mode) {
  if (mode === "live") return "live";
  if (mode === "paper") return "paper";
  return null;
}

function formatMetric(value, formatter) {
  return Number.isFinite(value) ? formatter(value) : "—";
}

function formatTrades(value) {
  return Number.isFinite(value) && value >= 0 ? String(Math.floor(value)) : "—";
}

function formatLeverage(value) {
  const lev = Number.isFinite(value) && value > 0 ? value : 1;
  return `${lev.toFixed(2)}x`;
}

// ── StrategyList — design's .strat-group / .strat-row grouped cards ──
//
// Extracted from StrategiesView.jsx (formerly StrategyGroupCards). Groups
// strategies by stage (Live, Paper, Backtesting), and renders each row
// with name + id (+ alpha chips), optional metric chips, the status chip,
// and Stop/arrow action buttons.
//
// Keeps the legacy data-testid="strategies-table" on the wrapper so
// existing StrategiesView tests can still locate rows.
export default function StrategyList({ strategies, onSelect, onArrow, onStop }) {
  const groups = useMemo(() => {
    const live = [];
    const paper = [];
    const draft = [];
    for (const s of strategies) {
      if (s.mode === "live" || s.stage === "running") {
        live.push(s);
      } else if (s.mode === "paper") {
        paper.push(s);
      } else {
        draft.push(s);
      }
    }
    return [
      { id: "live", label: "Live", rows: live },
      { id: "paper", label: "Paper", rows: paper },
      { id: "draft", label: "Backtesting", rows: draft },
    ].filter((g) => g.rows.length > 0);
  }, [strategies]);

  return (
    <div data-testid="strategies-table">
      <div
        className="mono muted"
        style={{
          display: "grid",
          gridTemplateColumns: "minmax(220px, 1.6fr) repeat(7, minmax(64px, 1fr))",
          gap: 10,
          padding: "0 14px 8px",
          fontSize: 10,
          textTransform: "uppercase",
        }}
      >
        <span>STRATEGY</span>
        <span>STAGE</span>
        <span>WORLDVIEW</span>
        <span>SHARPE</span>
        <span>MDD</span>
        <span>OOS RET</span>
        <span>TRADES</span>
        <span>LEV</span>
      </div>
      {groups.map((g) => (
        <section key={g.id} className="card strat-group">
          <div className="card-head">
            <div className="row gap-8" style={{ alignItems: "baseline" }}>
              <h4 className="card-title">{g.label}</h4>
              <span className="card-sub mono">{g.rows.length}</span>
            </div>
          </div>
          <div className="strat-list">
            {g.rows.map((s) => {
              const stage = s.stage;
              const tone = chipToneForStage(stage, s.mode);
              const statusLabel = statusLabelForRow(stage, s.mode);
              return (
                <div
                  key={`${stage || "x"}-${s.strategy_id || s.id}`}
                  className="strat-row"
                  onClick={() => onSelect(s)}
                >
                  <div className="strat-row-l">
                    <div className="strat-row-id">
                      <div style={{ fontWeight: 600, fontSize: 14 }}>
                        {s.name}
                      </div>
                      <div className="mono muted" style={{ fontSize: 11 }}>
                        {s.id}
                      </div>
                      <AlphaChips
                        alphaIds={s.alpha_ids}
                        testId={`alpha-chips-${s.id}`}
                      />
                    </div>
                  </div>
                  <div className="strat-row-r">
                    <span className="mono muted" style={{ fontSize: 11 }}>
                      Sh {formatMetric(s.sharpe, fmtNum)}
                    </span>
                    <span
                      className="mono muted"
                      style={{
                        fontSize: 11,
                        color: Number.isFinite(s.ret30)
                          ? s.ret30 >= 0
                            ? "var(--up)"
                            : "var(--down)"
                          : "var(--ink-3)",
                      }}
                    >
                      Ret {formatMetric(s.ret30, fmtPct)}
                    </span>
                    <span
                      className="mono muted"
                      style={{
                        fontSize: 11,
                        color: Number.isFinite(s.mdd) ? "var(--down)" : "var(--ink-3)",
                      }}
                    >
                      DD {Number.isFinite(s.mdd) ? `${(Math.abs(s.mdd) * 100).toFixed(1)}%` : "—"}
                    </span>
                    <span className="mono muted" style={{ fontSize: 11 }}>
                      Trades {formatTrades(s.trades)}
                    </span>
                    <span className="mono muted" style={{ fontSize: 11 }}>
                      Lev {formatLeverage(s.lev)}
                    </span>
                    {statusLabel && (
                      <span className={`chip ${tone}`}>
                        <span className="chip-dot" />
                        {statusLabel}
                      </span>
                    )}
                    {stage === "running" && (
                      <Button
                        size="sm"
                        variant="red-outline"
                        data-testid={`stop-${s.strategy_id}`}
                        aria-label={`Stop ${s.name}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          onStop(s);
                        }}
                      >
                        ■ Stop
                      </Button>
                    )}
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={(e) => onArrow(s, e)}
                    >
                      →
                    </Button>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      ))}
    </div>
  );
}
