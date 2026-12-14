import React from "react";
import StatusPill from "../../atoms/StatusPill";

/**
 * HypothesisDetailPanel — detail view rendered when a hypothesis node is clicked.
 *
 * Shows the full hypothesis text, title, rich proposal fields (economic_rationale,
 * expected_mechanism, falsification_criteria), and a compact alpha list with
 * status pills.
 *
 * Layout matches ReproduceBlock style (var(--bg-2), 14px padding, 6px border-radius).
 *
 * @param {{
 *   hypothesis: {
 *     title?: string,
 *     hypothesis_full?: string,
 *     economic_rationale?: string,
 *     expected_mechanism?: string,
 *     falsification_criteria?: string,
 *     alpha_logic?: {
 *       formula?: string,
 *       inputs?: Array<string>,
 *       transforms?: Array<string>,
 *       parameters?: Record<string, unknown>,
 *       direction?: string,
 *       implementation_notes?: string,
 *     },
 *     mechanism?: string,
 *     implementation_code?: string,
 *     alphas?: Array<{id: string, name: string, status: string, ic?: number}>,
 *   },
 *   onBack?: () => void,
 * }} props
 */
function HypothesisDetailPanel({ hypothesis, onBack }) {
  if (!hypothesis) return null;

  const {
    title,
    hypothesis_full,
    economic_rationale,
    expected_mechanism,
    falsification_criteria,
    mechanism,
    alpha_logic,
    implementation_code,
    alphas = [],
    peak_ic,
    peak_ir,
    residual_ic,
    oos_peak_ic,
  } = hypothesis;
  const logic = alpha_logic && typeof alpha_logic === "object" ? alpha_logic : null;
  const hasMetrics =
    peak_ic != null ||
    peak_ir != null ||
    residual_ic != null ||
    oos_peak_ic != null;

  return (
    <div
      data-testid="hypothesis-detail-panel"
      style={{
        border: "1px solid var(--stroke-ghost)",
        borderRadius: 6,
        padding: 14,
        display: "flex",
        flexDirection: "column",
        gap: 10,
        background: "var(--bg-2)",
      }}
    >
      {/* Header row */}
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        {onBack && (
          <button
            onClick={onBack}
            aria-label="← back"
            style={{
              background: "none",
              border: "none",
              cursor: "pointer",
              fontFamily: "var(--mono)",
              fontSize: 11,
              color: "var(--ink-fade)",
              padding: "0 4px 0 0",
            }}
          >
            ←
          </button>
        )}
        <div
          style={{
            fontFamily: "var(--mono)",
            fontSize: 11,
            color: "var(--ink-fade)",
            textTransform: "uppercase",
            letterSpacing: 1,
            flex: 1,
          }}
        >
          Hypothesis Detail
        </div>
      </div>

      {/* Title */}
      {title && (
        <div
          style={{
            fontFamily: "var(--mono)",
            fontWeight: 700,
            fontSize: 13,
            color: "var(--amber)",
          }}
        >
          {title}
        </div>
      )}

      {/* Compact metric summary strip — rendered when any metric is available */}
      {hasMetrics && (
        <div
          data-testid="hypothesis-metric-strip"
          style={{
            display: "flex",
            flexWrap: "wrap",
            gap: 8,
            padding: "6px 8px",
            background: "var(--bg)",
            border: "1px solid var(--stroke-ghost)",
            borderRadius: 4,
          }}
        >
          {peak_ic != null && (
            <MetricChip label="Insample IC" value={peak_ic.toFixed(3)} color="var(--accent)" />
          )}
          {peak_ir != null && (
            <MetricChip label="Insample IR" value={peak_ir.toFixed(3)} color="var(--ink-2)" />
          )}
          {residual_ic != null && (
            <MetricChip label="Res IC" value={residual_ic.toFixed(3)} color="var(--ink-2)" />
          )}
          {oos_peak_ic != null && (
            <MetricChip label="Test IC" value={oos_peak_ic.toFixed(3)} color="var(--info)" />
          )}
        </div>
      )}

      {/* Full hypothesis text */}
      {hypothesis_full && (
        <div
          style={{
            fontFamily: "var(--mono)",
            fontStyle: "italic",
            fontSize: 12,
            color: "var(--ink)",
            lineHeight: 1.5,
          }}
        >
          {hypothesis_full}
        </div>
      )}

      {/* Rich sections — only rendered when non-empty */}
      {logic && <AlphaLogicDetail logic={logic} />}
      {economic_rationale && (
        <RichSection label="What it captures" text={economic_rationale} />
      )}
      {expected_mechanism && (
        <RichSection label="Mechanism" text={expected_mechanism} />
      )}
      {mechanism && !expected_mechanism && (
        <RichSection label="Mechanism" text={mechanism} />
      )}
      {falsification_criteria && (
        <RichSection label="Falsification" text={falsification_criteria} />
      )}
      {implementation_code && (
        <details
          style={{
            border: "1px solid var(--stroke-ghost)",
            borderRadius: 4,
            padding: "6px 8px",
            background: "var(--bg)",
          }}
        >
          <summary
            style={{
              cursor: "pointer",
              fontFamily: "var(--mono)",
              fontSize: 10,
              color: "var(--ink-fade)",
              textTransform: "uppercase",
              letterSpacing: 1,
            }}
          >
            Implementation snippet
          </summary>
          <pre
            style={{
              margin: "8px 0 0",
              overflowX: "auto",
              whiteSpace: "pre-wrap",
              fontFamily: "var(--mono)",
              fontSize: 11,
              lineHeight: 1.45,
              color: "var(--ink)",
            }}
          >
            <code>{implementation_code}</code>
          </pre>
        </details>
      )}

      {/* Alpha list */}
      {alphas.length > 0 && (
        <div style={{ display: "flex", flexDirection: "column", gap: 3, marginTop: 4 }}>
          <div
            style={{
              fontFamily: "var(--mono)",
              fontSize: 10,
              color: "var(--ink-fade)",
              textTransform: "uppercase",
              letterSpacing: 1,
              marginBottom: 2,
            }}
          >
            Alphas
          </div>
          {alphas.map((a) => (
            <div
              key={a.id}
              style={{
                display: "flex",
                alignItems: "center",
                gap: 8,
                padding: "3px 8px",
                fontFamily: "var(--mono)",
                fontSize: 12,
              }}
            >
              <span style={{ color: "var(--ink)", flex: 1 }}>{a.name}</span>
              {a.ic != null && (
                <span style={{ color: "var(--ink-dim)", fontSize: 10 }}>
                  ic {a.ic.toFixed(2)}
                </span>
              )}
              <StatusPill status={a.status} size="sm" />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function MetricChip({ label, value, color }) {
  return (
    <span style={{ fontFamily: "var(--mono)", fontSize: 10, color: "var(--ink-fade)" }}>
      {label}{" "}
      <span style={{ color }}>{value}</span>
    </span>
  );
}

function AlphaLogicDetail({ logic }) {
  const params =
    logic.parameters && typeof logic.parameters === "object" && !Array.isArray(logic.parameters)
      ? Object.entries(logic.parameters).map(([key, value]) => `${key}=${String(value)}`)
      : [];
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 5 }}>
      {logic.formula && <RichSection label="Formula" text={logic.formula} />}
      <InlineList label="Inputs" values={logic.inputs} />
      <InlineList label="Transforms" values={logic.transforms} />
      <InlineList label="Params" values={params} />
      <InlineList label="Guards" values={logic.guards} />
      {logic.direction && <RichSection label="Direction" text={logic.direction} />}
      {logic.implementation_notes && (
        <RichSection label="Implementation notes" text={logic.implementation_notes} />
      )}
    </div>
  );
}

function InlineList({ label, values }) {
  if (!Array.isArray(values) || values.length === 0) return null;
  return (
    <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "baseline" }}>
      <span
        style={{
          fontFamily: "var(--mono)",
          fontSize: 10,
          color: "var(--ink-fade)",
          textTransform: "uppercase",
          letterSpacing: 1,
        }}
      >
        {label}
      </span>
      {values.map((value, index) => (
        <span
          key={`${label}-${index}`}
          style={{
            fontFamily: "var(--mono)",
            fontSize: 10,
            color: "var(--ink-2)",
            border: "1px solid var(--stroke-ghost)",
            borderRadius: 3,
            padding: "2px 6px",
          }}
        >
          {String(value)}
        </span>
      ))}
    </div>
  );
}

function RichSection({ label, text }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
      <span
        style={{
          fontFamily: "var(--mono)",
          fontSize: 10,
          color: "var(--ink-fade)",
          textTransform: "uppercase",
          letterSpacing: 1,
        }}
      >
        {label}
      </span>
      <span
        style={{
          fontFamily: "var(--mono)",
          fontSize: 12,
          color: "var(--ink-dim)",
          lineHeight: 1.5,
        }}
      >
        {text}
      </span>
    </div>
  );
}

export { HypothesisDetailPanel };
export default HypothesisDetailPanel;
