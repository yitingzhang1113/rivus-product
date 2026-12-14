import React from "react";
import StatusPill from "../../atoms/StatusPill";

/**
 * CampaignTree — tree of hypotheses with their derived alphas.
 *
 * Hypothesis nodes are rendered amber-italic (kicker tone), each child alpha
 * row is mono with a status pill.
 *
 * ``onSelectAlpha`` is invoked with the FULL alpha node (not just its id) so
 * callers can pull reproducibility fields (``config``, ``code_commit``,
 * ``code_branch``, ``key_params``) straight off the selection.
 *
 * ``onSelectHypothesis`` is invoked with the FULL node object when a hypothesis
 * header is clicked so callers can show a HypothesisDetailPanel.
 *
 * @param {{
 *   nodes: Array<{
 *     hypothesis: string,
 *     title?: string,
 *     economic_rationale?: string,
 *     expected_mechanism?: string,
 *     falsification_criteria?: string,
 *     alphas: Array<{
 *       id: string, name: string, status: string,
 *       sharpe?: number, ic?: number,
 *       config?: string, code_commit?: string, code_branch?: string,
 *       key_params?: Record<string, unknown>,
 *     }>,
 *   }>,
 *   onSelectAlpha?: (alpha: object) => void,
 *   selectedAlphaId?: string,
 *   onSelectHypothesis?: (node: object) => void,
 *   selectedHypothesisKey?: string,
 * }} props
 */

function CampaignTree({ nodes = [], onSelectAlpha, selectedAlphaId, onSelectHypothesis, selectedHypothesisKey }) {
  if (nodes.length === 0) {
    return (
      <div
        style={{
          padding: 20,
          color: "var(--ink-fade)",
          fontFamily: "var(--mono)",
          fontSize: 12,
          textAlign: "center",
        }}
      >
        no hypotheses
      </div>
    );
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {nodes.map((node) => (
        <HypothesisNode
          key={node.hypothesis}
          node={node}
          hypothesis={node.hypothesis}
          alphas={node.alphas || []}
          onSelectAlpha={onSelectAlpha}
          selectedAlphaId={selectedAlphaId}
          onSelectHypothesis={onSelectHypothesis}
          selectedHypothesisKey={selectedHypothesisKey}
        />
      ))}
    </div>
  );
}

function HypothesisNode({
  node,
  hypothesis,
  alphas,
  onSelectAlpha,
  selectedAlphaId,
  onSelectHypothesis,
  selectedHypothesisKey,
}) {
  const isSelected = selectedHypothesisKey === hypothesis;
  // Use node.title if present, otherwise truncate the hypothesis string for display
  const displayLabel = node?.title
    ? node.title
    : hypothesis.length > 80
    ? hypothesis.slice(0, 80) + "…"
    : hypothesis;

  return (
    <div>
      <div
        onClick={onSelectHypothesis ? () => onSelectHypothesis(node) : undefined}
        style={{
          fontFamily: "var(--mono)",
          fontStyle: "italic",
          fontSize: 12,
          color: "var(--amber)",
          marginBottom: 4,
          letterSpacing: "0.02em",
          cursor: onSelectHypothesis ? "pointer" : "default",
          borderLeft: isSelected ? "2px solid var(--amber)" : "2px solid transparent",
          paddingLeft: isSelected ? 6 : 0,
          transition: "border-left 100ms, padding-left 100ms",
        }}
      >
        ▸ {displayLabel}
      </div>
      <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
        {alphas.map((a) => (
          <AlphaNode
            key={a.id}
            alpha={a}
            onClick={onSelectAlpha}
            selected={selectedAlphaId === a.id}
          />
        ))}
        {alphas.length === 0 && (
          <div
            style={{
              fontFamily: "var(--mono)",
              fontSize: 11,
              color: "var(--ink-fade)",
              paddingLeft: 14,
            }}
          >
            — no alphas yet —
          </div>
        )}
      </div>
    </div>
  );
}

function AlphaNode({ alpha, onClick, selected }) {
  const fmt = (value) => {
    if (value === null || value === undefined || value === "") return "n/a";
    const numeric = Number(value);
    return Number.isFinite(numeric) ? numeric.toFixed(4) : String(value);
  };
  const checks = Array.isArray(alpha.gate?.checks) ? alpha.gate.checks : [];
  const failedChecks = checks.filter((check) => check && check.passed === false);
  const detailBits = [];
  if (alpha.notes) detailBits.push(alpha.notes);
  if (failedChecks.length > 0) {
    detailBits.push(
      failedChecks
        .map((check) => `${check.name}: actual ${fmt(check.actual)}, required ${check.operator || ">"} ${fmt(check.threshold)}`)
        .join("; ")
    );
  } else if (alpha.status === "rejected") {
    detailBits.push(`Insample IC ${fmt(alpha.ic)}; Test admission pending`);
  }
  if (alpha.execution?.compute_status) {
    detailBits.push(`compute ${alpha.execution.compute_status}`);
  }
  const detail = detailBits.filter(Boolean).join(" · ");
  const rowStyle = {
    display: "flex",
    alignItems: "flex-start",
    gap: 10,
    padding: "5px 10px 5px 18px",
    fontFamily: "var(--mono)",
    fontSize: 12,
    cursor: onClick ? "pointer" : "default",
    background: selected ? "rgba(59,214,166,0.04)" : "transparent",
    borderLeft: selected
      ? "2px solid var(--accent)"
      : "2px solid transparent",
    borderRadius: 3,
    transition: "background 100ms",
  };

  return (
    <div
      style={rowStyle}
      onClick={onClick ? () => onClick(alpha) : undefined}
      onMouseEnter={(e) => {
        if (!selected) e.currentTarget.style.background = "var(--bg-3)";
      }}
      onMouseLeave={(e) => {
        if (!selected) e.currentTarget.style.background = "transparent";
      }}
    >
      <span style={{ color: "var(--ink)", flex: 1, minWidth: 0 }}>
        <span style={{ display: "block" }}>{alpha.name}</span>
        {detail && (
          <span
            style={{
              display: "block",
              marginTop: 3,
              color: "var(--ink-fade)",
              fontSize: 10,
              lineHeight: 1.4,
              whiteSpace: "normal",
            }}
          >
            {detail}
          </span>
        )}
      </span>
      {alpha.sharpe != null && (
        <span style={{ color: "var(--ink-dim)", fontSize: 10 }}>
          sh {alpha.sharpe.toFixed(2)}
        </span>
      )}
      {alpha.ic != null && (
        <span style={{ color: "var(--ink-dim)", fontSize: 10 }}>
          ic {alpha.ic.toFixed(2)}
        </span>
      )}
      <StatusPill status={alpha.status} size="sm" />
    </div>
  );
}

export { CampaignTree };
export default CampaignTree;
