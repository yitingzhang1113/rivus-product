import React from "react";

// StrategyControls — extracted filter bar (All/Backtest/Paper/Live pills +
// search input) from StrategiesView.jsx. Pure presentation; state lives in
// the parent and is wired through props/callbacks.
export default function StrategyControls({
  stageFilter,
  onStageFilterChange,
  search,
  onSearchChange,
  stageCounts,
}) {
  const filters = [
    { value: "all", label: "All", count: stageCounts?.all ?? 0 },
    { value: "backtest", label: "Backtest", count: stageCounts?.backtest ?? 0 },
    { value: "paper", label: "Paper", count: stageCounts?.paper ?? 0 },
    { value: "live", label: "Live", count: stageCounts?.live ?? 0 },
  ];
  return (
    <div
      className="row mb-12"
      style={{ justifyContent: "space-between", gap: 16, flexWrap: "wrap" }}
    >
      <div className="filter-row">
        {filters.map((t) => (
          <button
            key={t.value}
            type="button"
            className={`filter-pill ${stageFilter === t.value ? "active" : ""}`}
            onClick={() => onStageFilterChange(t.value)}
          >
            {t.label}
            {" · "}
            <span className="filter-pill-count">{t.count}</span>
          </button>
        ))}
      </div>
      <div className="search">
        <span className="search-icon">⌕</span>
        <input
          placeholder="search strategy id…"
          value={search}
          onChange={(e) => onSearchChange(e.target.value)}
        />
      </div>
    </div>
  );
}
