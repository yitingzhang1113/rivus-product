import React from "react";
import { LoadingState } from "../../molecules";
import HypothesisRow from "./HypothesisRow";

const STAGE_NAMES = ["Setup", "Propose", "Implement", "Insample Eval", "Judge", "Decide"];

function StageDot({ status }) {
  if (status === "done")
    return <span style={{ color: "var(--up)", fontSize: 10 }}>●</span>;
  if (status === "active")
    return (
      <span
        className="job-pulse-dot"
        style={{ width: 6, height: 6, display: "inline-block" }}
      />
    );
  return <span style={{ color: "var(--ink-fade)", fontSize: 10 }}>○</span>;
}

export default function LoopProgressView({ loops, campaignStatus }) {
  const loopNums = Object.keys(loops)
    .map(Number)
    .sort((a, b) => b - a);

  if (loopNums.length === 0) {
    return (
      <div style={{ padding: "16px 0" }}>
        <LoadingState rows={2} cols={4} />
        <div
          style={{
            color: "var(--ink-fade)",
            fontFamily: "var(--mono)",
            fontSize: 11,
            marginTop: 12,
          }}
        >
          Preparing first loop and proposals…
        </div>
      </div>
    );
  }

  return (
    <div>
      {loopNums.map((loopNum) => {
        const loopState = loops[loopNum];
        const hyps = Object.values(loopState.hypotheses || {});
        return (
          <div
            key={loopNum}
            style={{
              marginBottom: 24,
              paddingBottom: 16,
              borderBottom: "1px solid var(--stroke-ghost)",
            }}
          >
            {/* Loop header */}
            <div
              style={{
                display: "flex",
                alignItems: "center",
                gap: 10,
                marginBottom: 10,
              }}
            >
              <span
                style={{
                  fontFamily: "var(--mono)",
                  fontSize: 11,
                  textTransform: "uppercase",
                  letterSpacing: 1,
                  color: "var(--ink-fade)",
                }}
              >
                Loop {loopNum}
              </span>
              {loopState.evaluated > 0 && (
                <span
                  style={{
                    fontFamily: "var(--mono)",
                    fontSize: 10,
                    color: "var(--ink-fade)",
                  }}
                >
                  {loopState.evaluated} evaluated · {loopState.accepted} accepted
                </span>
              )}
            </div>
            {/* 6-stage pipeline bar */}
            <div
              style={{
                display: "flex",
                alignItems: "center",
                gap: 4,
                marginBottom: 12,
                flexWrap: "wrap",
              }}
            >
              {[1, 2, 3, 4, 5, 6].map((stageNum) => {
                const stageStatus = (loopState.stages || {})[stageNum] || "pending";
                return (
                  <div
                    key={stageNum}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: 4,
                      padding: "3px 8px",
                      borderRadius: 3,
                      background: "var(--bg-2)",
                      border: `1px solid ${
                        stageStatus === "active"
                          ? "var(--accent)"
                          : "var(--stroke-ghost)"
                      }`,
                    }}
                  >
                    <StageDot status={stageStatus} />
                    <span
                      style={{
                        fontFamily: "var(--mono)",
                        fontSize: 10,
                        color:
                          stageStatus === "active"
                            ? "var(--accent)"
                            : "var(--ink-fade)",
                      }}
                    >
                      {STAGE_NAMES[stageNum - 1]}
                    </span>
                  </div>
                );
              })}
            </div>
            {/* Hypothesis rows */}
            {hyps.length > 0 && (
              <div>
                {hyps.map((hyp) => (
                  <HypothesisRow key={hyp.slug} hyp={hyp} />
                ))}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
