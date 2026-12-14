/**
 * DisclosureToggle — shared Expand/Collapse control for credential cards.
 *
 * Every credential card on the Settings page (Polymarket, Coinbase, OKX,
 * Kalshi) uses this so the accessibility contract and the visual treatment
 * stay identical across all of them.
 */

import React from "react";

export default function DisclosureToggle({ id, label, expanded, onToggle }) {
  return (
    <button
      type="button"
      className="btn btn-sm"
      data-testid={`disclosure-${id}`}
      aria-controls={`integration-panel-${id}`}
      aria-expanded={expanded}
      aria-label={`${expanded ? "Collapse" : "Expand"} ${label} credentials`}
      onClick={onToggle}
      style={{ marginLeft: "auto" }}
    >
      {expanded ? "Collapse" : "Expand"}
    </button>
  );
}
