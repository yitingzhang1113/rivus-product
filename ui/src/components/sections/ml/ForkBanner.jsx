import React from "react";
import Card from "../../atoms/Card";
import Button from "../../atoms/Button";

/**
 * ForkBanner — amber banner shown when a run is forked from another run.
 *
 * @param {{
 *   parentRunId?: string,
 *   parentRunName?: string,
 *   parentSharpe?: number,
 *   onView?: () => void,
 *   onDetach?: () => void,
 * }} props
 */

function ForkBanner({
  parentRunId,
  parentRunName,
  parentSharpe,
  onView,
  onDetach,
}) {
  if (!parentRunId && !parentRunName) return null;

  return (
    <Card variant="warn" padding="sm">
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: 10,
          fontSize: 12,
          fontFamily: "var(--mono)",
          color: "var(--ink-dim)",
        }}
      >
        <span style={{ color: "var(--amber)", fontWeight: 600 }}>FORK</span>
        <span>
          forked from{" "}
          <span style={{ color: "var(--ink)" }}>
            {parentRunName || parentRunId}
          </span>
          {parentSharpe != null && (
            <span style={{ color: "var(--ink-fade)" }}>
              {" "}
              (sh {parentSharpe.toFixed(2)})
            </span>
          )}
        </span>
        <div style={{ flex: 1 }} />
        {onView && (
          <Button variant="ghost" size="sm" onClick={onView}>
            view parent
          </Button>
        )}
        {onDetach && (
          <Button variant="ghost" size="sm" onClick={onDetach}>
            detach
          </Button>
        )}
      </div>
    </Card>
  );
}

export { ForkBanner };
export default ForkBanner;
