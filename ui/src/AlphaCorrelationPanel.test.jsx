/**
 * AlphaDetailDrawer — Correlation vs Alpha Pool panel tests.
 *
 * Verifies:
 *  1. fetchAlphaCorrelations is called with the correct alpha_id and worldview_id
 *     when the drawer opens.
 *  2. Loading state renders while fetch is in-flight.
 *  3. Rows render with name/family/correlation (3 decimals, signed).
 *  4. Rows with |corr| > 0.3 get the "redundant" warning badge (data-testid="corr-warn-badge").
 *  5. Empty state renders when no correlations are returned.
 *  6. Error state renders when fetch rejects.
 *  7. skip_count note renders when skipped > 0.
 */

import React from "react";
import {
  screen,
  waitFor,
  cleanup,
  act,
} from "@testing-library/react";
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";

import { renderWithRouter } from "./testUtils/renderWithRouter.jsx";

// ── Module mocks ────────────────────────────────────────────────────────────
vi.mock("./api", () => ({
  fetchAlphaPool: vi.fn(),
  fetchAlphaTimeseries: vi.fn(),
  fetchAlphaCorrelations: vi.fn(),
  fetchWorldviews: vi.fn(),
  fetchWorldviewDetail: vi.fn(),
  patchWorldviewCriteria: vi.fn(),
  reanalyzeAlphas: vi.fn(),
  updateAlphaStatus: vi.fn(),
}));

vi.mock("./WorldviewChip", () => ({
  default: ({ worldview_id, onChange }) => (
    <button
      type="button"
      data-testid="wv-chip"
      data-worldview-id={worldview_id ?? ""}
      onClick={() => onChange && onChange("wv-001")}
    >
      chip:{worldview_id ?? "—"}
    </button>
  ),
}));

vi.mock("./AlphaMiningView", () => ({
  default: () => <div data-testid="alpha-mining-stub">AlphaMining</div>,
}));

// Stub heavy sub-components used by AlphaDetailDrawer
vi.mock("./components/sections/mining/AlphaMetricGrid", () => ({
  default: () => <div data-testid="metric-grid-stub" />,
}));

import AlphaPoolView from "./AlphaPoolView";
import * as api from "./api";

// ── Fixtures ─────────────────────────────────────────────────────────────────
const WV_ID = "wv-001";

function makeAlpha(id = "alpha-target") {
  return {
    id,
    alpha_id: id,
    name: id,
    strategy: "test",
    worldview_id: WV_ID,
    pool_status: "accepted",
    derived_status: "accepted",
    ic: 0.05,
    mean_ic: 0.04,
    peak_ir: 1.0,
    is_sharpe: 1.2,
    oos_sharpe: 1.1,
  };
}

function makePoolResponse(alphas) {
  return {
    full_alpha: alphas,
    alpha_pool: alphas,
    summary: { total: alphas.length, accepted: alphas.length, promoted: 0 },
    worldview_id: WV_ID,
  };
}

// Opens the drawer for the given alpha by clicking its row.
async function openDrawerFor(alpha) {
  // Wait for the alpha row to appear and click it.
  const row = await screen.findByText(alpha.name);
  act(() => {
    row.click();
  });
  // Verify the drawer appeared.
  await screen.findByTestId("alpha-detail-drawer");
}

// ── Tests ─────────────────────────────────────────────────────────────────────
describe("AlphaDetailDrawer — Correlation Panel", () => {
  const alpha = makeAlpha("alpha-target");

  beforeEach(() => {
    vi.resetAllMocks();
    api.fetchWorldviews.mockResolvedValue([{ id: WV_ID, name: "alpha", active: true }]);
    api.fetchWorldviewDetail.mockResolvedValue({
      alpha_criteria: { accepted: { rules: [] } },
    });
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse([alpha]),
    );
    api.fetchAlphaTimeseries.mockResolvedValue({ equity_curve: [] });
  });

  afterEach(cleanup);

  it("calls fetchAlphaCorrelations with the correct alpha_id and worldview_id", async () => {
    api.fetchAlphaCorrelations.mockResolvedValue({ correlations: [], skip_count: 0 });

    renderWithRouter(<AlphaPoolView />);
    await openDrawerFor(alpha);

    await waitFor(() => {
      expect(api.fetchAlphaCorrelations).toHaveBeenCalledWith(
        alpha.alpha_id,
        WV_ID,
      );
    });
  });

  it("shows loading state while fetch is in-flight", async () => {
    // Never resolve — keeps the component in loading state.
    api.fetchAlphaCorrelations.mockReturnValue(new Promise(() => {}));

    renderWithRouter(<AlphaPoolView />);
    await openDrawerFor(alpha);

    await screen.findByTestId("corr-loading");
  });

  it("renders correlation rows with name, family, signed 3-decimal corr", async () => {
    api.fetchAlphaCorrelations.mockResolvedValue({
      correlations: [
        { alpha_id: "alpha-B", name: "Alpha B", family: "momentum", correlation: 0.15432 },
        { alpha_id: "alpha-C", name: "Alpha C", family: "reversal", correlation: -0.07891 },
      ],
      skip_count: 0,
    });

    renderWithRouter(<AlphaPoolView />);
    await openDrawerFor(alpha);

    // Wait for table to appear
    await screen.findByTestId("corr-table");

    const rows = screen.getAllByTestId("corr-row");
    expect(rows).toHaveLength(2);

    // First row: +0.154 (positive, 3dp)
    expect(rows[0].textContent).toContain("Alpha B");
    expect(rows[0].textContent).toContain("momentum");
    expect(rows[0].textContent).toContain("+0.154");

    // Second row: -0.079 (negative, 3dp)
    expect(rows[1].textContent).toContain("Alpha C");
    expect(rows[1].textContent).toContain("reversal");
    expect(rows[1].textContent).toContain("-0.079");
  });

  it("highlights rows with |corr| > 0.3 with a redundant badge", async () => {
    api.fetchAlphaCorrelations.mockResolvedValue({
      correlations: [
        { alpha_id: "alpha-B", name: "Alpha B", family: "momentum", correlation: 0.75 },
        { alpha_id: "alpha-C", name: "Alpha C", family: "reversal", correlation: 0.1 },
      ],
      skip_count: 0,
    });

    renderWithRouter(<AlphaPoolView />);
    await openDrawerFor(alpha);

    await screen.findByTestId("corr-table");

    const rows = screen.getAllByTestId("corr-row");
    // alpha-B: |0.75| > 0.3 → should have warn badge
    expect(rows[0].querySelector("[data-testid='corr-warn-badge']")).not.toBeNull();
    // alpha-C: |0.1| <= 0.3 → should NOT have warn badge
    expect(rows[1].querySelector("[data-testid='corr-warn-badge']")).toBeNull();
  });

  it("shows empty state when no correlations are returned", async () => {
    api.fetchAlphaCorrelations.mockResolvedValue({ correlations: [], skip_count: 0 });

    renderWithRouter(<AlphaPoolView />);
    await openDrawerFor(alpha);

    await screen.findByTestId("corr-empty");
  });

  it("shows error state when fetch rejects", async () => {
    api.fetchAlphaCorrelations.mockRejectedValue(
      new Error("Signal scores not found"),
    );

    renderWithRouter(<AlphaPoolView />);
    await openDrawerFor(alpha);

    await screen.findByTestId("corr-error");
    expect(screen.getByTestId("corr-error").textContent).toContain(
      "Signal scores not found",
    );
  });

  it("shows skip_count note when pool members were skipped", async () => {
    api.fetchAlphaCorrelations.mockResolvedValue({
      correlations: [
        { alpha_id: "alpha-B", name: "Alpha B", family: "momentum", correlation: 0.25 },
      ],
      skip_count: 3,
    });

    renderWithRouter(<AlphaPoolView />);
    await openDrawerFor(alpha);

    await screen.findByTestId("corr-table");
    // skip_count note should mention "3"
    expect(screen.getByTestId("corr-table").closest(".card")?.textContent).toContain("3");
  });
});
