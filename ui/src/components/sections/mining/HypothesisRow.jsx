import React from "react";

function computeStepStates(status) {
  switch (status) {
    case "proposed":
      return ["done", "pending", "pending", "pending"];
    case "implementing":
      return ["done", "active", "pending", "pending"];
    case "impl_done":
      return ["done", "done", "active", "pending"];
    case "impl_failed":
      return ["done", "failed", "pending", "pending"];
    case "verdict":
      return ["done", "done", "done", "done"];
    default:
      return ["pending", "pending", "pending", "pending"];
  }
}

function StepCircle({ s }) {
  if (s === "done")
    return (
      <span style={{ color: "var(--up)", fontSize: 14, lineHeight: 1 }}>●</span>
    );
  if (s === "active")
    return (
      <span
        className="job-pulse-dot"
        style={{ width: 8, height: 8, display: "inline-block", flexShrink: 0 }}
      />
    );
  if (s === "failed")
    return (
      <span
        style={{ color: "var(--down)", fontSize: 12, lineHeight: 1, fontWeight: 700 }}
      >
        ✗
      </span>
    );
  return (
    <span style={{ color: "var(--ink-fade)", fontSize: 14, lineHeight: 1 }}>○</span>
  );
}

const STEPS = ["Proposed", "Impl", "Insample Eval", "Verdict"];

export default function HypothesisRow({ hyp }) {
  const stepStates = computeStepStates(hyp.status);

  return (
    <div style={{ padding: "8px 0", borderBottom: "1px solid var(--stroke-ghost)" }}>
      {/* First row: slug + family badge */}
      <div style={{ display: "flex", alignItems: "center", gap: 6, marginBottom: 6 }}>
        <span style={{ fontFamily: "var(--mono)", fontSize: 11, color: "var(--ink-2)" }}>
          {hyp.slug.length > 35 ? hyp.slug.slice(0, 35) + "…" : hyp.slug}
        </span>
        {hyp.family && (
          <span
            style={{
              background: "var(--bg-2)",
              border: "1px solid var(--stroke-ghost)",
              borderRadius: 3,
              padding: "2px 7px",
              fontFamily: "var(--mono)",
              fontSize: 10,
              color: "var(--ink-2)",
            }}
          >
            {hyp.family}
          </span>
        )}
      </div>
      {/* Second row: 4-step stepper */}
      <div style={{ display: "flex", alignItems: "flex-start", gap: 16 }}>
        {STEPS.map((label, i) => (
          <div
            key={label}
            style={{
              display: "flex",
              flexDirection: "column",
              alignItems: "center",
              gap: 3,
              minWidth: 52,
            }}
          >
            <StepCircle s={stepStates[i]} />
            <span
              style={{
                fontSize: 9,
                color: "var(--ink-fade)",
                textTransform: "uppercase",
                letterSpacing: 0.5,
                textAlign: "center",
              }}
            >
              {label}
            </span>
          </div>
        ))}
      </div>
      {/* Third row: metric pills after verdict */}
      {hyp.status === "verdict" && (
        <div style={{ display: "flex", gap: 6, marginTop: 5, flexWrap: "wrap" }}>
          {hyp.verdict != null && (
            <span
              style={{
                fontFamily: "var(--mono)",
                fontSize: 10,
                color: hyp.verdict === "PROMISING" || hyp.verdict === "ALPHA_ACCEPTED"
                  ? "var(--up)"
                  : hyp.verdict && hyp.verdict.startsWith("REJECT")
                  ? "var(--down)"
                  : "var(--ink-2)",
                border: "1px solid var(--stroke-ghost)",
                borderRadius: 3,
                padding: "1px 5px",
              }}
            >
              {hyp.verdict}
            </span>
          )}
          {hyp.is_peak_ic != null && (
            <span
              style={{ fontFamily: "var(--mono)", fontSize: 10, color: "var(--accent)" }}
            >
              Insample IC: {hyp.is_peak_ic.toFixed(3)}
            </span>
          )}
          {hyp.is_peak_ir != null && (
            <span
              style={{ fontFamily: "var(--mono)", fontSize: 10, color: "var(--ink-2)" }}
            >
              Insample IR: {hyp.is_peak_ir.toFixed(3)}
            </span>
          )}
          {hyp.residual_ic != null && (
            <span
              style={{ fontFamily: "var(--mono)", fontSize: 10, color: "var(--ink-2)" }}
            >
              Res IC: {hyp.residual_ic.toFixed(3)}
            </span>
          )}
          {hyp.oos_peak_ic != null && (
            <span
              style={{ fontFamily: "var(--mono)", fontSize: 10, color: "var(--info)" }}
            >
              Test IC: {hyp.oos_peak_ic.toFixed(3)}
            </span>
          )}
        </div>
      )}
    </div>
  );
}
