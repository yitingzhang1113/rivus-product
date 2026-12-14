import { describe, expect, it } from "vitest";

import {
  ACTIVE_ALPHA_STATUSES,
  ALPHA_STATUS,
  CAMPAIGN_STATUS,
  TERMINAL_CAMPAIGN_STATUSES,
} from "./statuses";

describe("utils/statuses — shared status vocabulary", () => {
  it("derives both groupings from the enums so they cannot drift", () => {
    for (const status of TERMINAL_CAMPAIGN_STATUSES) {
      expect(Object.values(CAMPAIGN_STATUS)).toContain(status);
    }
    for (const status of ACTIVE_ALPHA_STATUSES) {
      expect(Object.values(ALPHA_STATUS)).toContain(status);
    }
  });

  it("terminal campaigns and active alphas are disjoint vocabularies", () => {
    // The reconciliation rule in AlphaMiningView (spec 018) maps an active
    // alpha to the campaign's terminal status; that only makes sense if no
    // status is both "campaign terminal" and "alpha still evaluating".
    for (const status of ACTIVE_ALPHA_STATUSES) {
      expect(TERMINAL_CAMPAIGN_STATUSES.has(status)).toBe(false);
    }
  });

  it("keeps the terminal set identical to the lifecycle rules", () => {
    expect([...TERMINAL_CAMPAIGN_STATUSES].sort()).toEqual(
      ["archived", "cancelled", "complete", "failed", "interrupted", "stopped"]
    );
    expect([...ACTIVE_ALPHA_STATUSES].sort()).toEqual(
      ["evaluating", "in_progress", "queued", "running", "training"]
    );
  });
});
