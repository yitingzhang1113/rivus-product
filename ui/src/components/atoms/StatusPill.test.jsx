/**
 * StatusPill.test.jsx — every documented status must render a valid label.
 *
 * The StatusPill component (atoms/StatusPill.jsx) ships with two parallel
 * maps:
 *   - STATUS_TONE   → tone class (up/down/warn/info/...)
 *   - STATUS_LABELS → human-readable text shown inside the pill
 *
 * If a status appears in STATUS_TONE but not in STATUS_LABELS (or vice
 * versa), users see the raw fallback "UNKNOWN" (or a lowercase status
 * string) — both of which look like bugs. This test iterates every
 * documented status and pins the contract that:
 *   1. The label renders verbatim from STATUS_LABELS.
 *   2. The label never falls back to "UNKNOWN".
 *   3. The component is rendered with the expected data-status hook so
 *      higher-level consumers (CampaignList, AlphaRow) can target it.
 *
 * STATUS_LABELS is exported from StatusPill.jsx and imported directly, so
 * this test automatically covers any new status added to the source map.
 */
import React from "react";
import { render, cleanup } from "@testing-library/react";
import { describe, it, expect, afterEach } from "vitest";
import StatusPill, { STATUS_LABELS } from "./StatusPill";

afterEach(cleanup);

describe("StatusPill — all documented statuses render valid labels", () => {
  Object.entries(STATUS_LABELS).forEach(([status, expectedLabel]) => {
    it(`status '${status}' renders '${expectedLabel}' not 'UNKNOWN'`, () => {
      render(<StatusPill status={status} />);
      // StatusPill stamps data-status on its root span. Use it as the stable
      // selector instead of role/text so we capture the actual pill node
      // (rather than e.g. the pill-dot child).
      const pill = document.querySelector(`[data-status="${status}"]`);
      expect(pill).not.toBeNull();
      expect(pill.textContent).toContain(expectedLabel);
      expect(pill.textContent).not.toContain("UNKNOWN");
    });
  });

  it("unknown status falls back to the uppercased status string (not the literal 'UNKNOWN' word)", () => {
    // The fallback path renders String(status).toUpperCase() — so a status
    // of "made_up" yields "MADE_UP", not the sentinel word "UNKNOWN". This
    // pins the fallback contract so a future refactor can't accidentally
    // surface "UNKNOWN" to users.
    render(<StatusPill status="made_up" />);
    const pill = document.querySelector('[data-status="made_up"]');
    expect(pill).not.toBeNull();
    expect(pill.textContent).toContain("MADE_UP");
  });

  it("nullish status falls back to 'UNKNOWN' only when status is truly missing", () => {
    // The String(status ?? "UNKNOWN").toUpperCase() fallback only kicks in
    // when status is null/undefined. Verify the explicit-missing path so
    // we know the UNKNOWN sentinel is reachable (and not accidentally
    // surfaced by any documented status above).
    render(<StatusPill status={null} />);
    // data-status will be the attribute string "null" when React stringifies it.
    const pill = document.querySelector("span.pill");
    expect(pill).not.toBeNull();
    expect(pill.textContent).toContain("UNKNOWN");
  });
});
