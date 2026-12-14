/**
 * AlphaPoolView ↔ WorldviewChip wiring tests
 *
 * Verifies the chip-driven worldview filter:
 *   1. fetchAlphaPool is called WITHOUT a worldview id on first mount.
 *   2. selectedWorldviewId is seeded from the first response's worldview_id
 *      so the worldview gate (and the chip label) reflect the active
 *      worldview returned by the backend.
 *   3. Picking a new worldview via the chip's onChange triggers a re-fetch
 *      keyed by the resolved id, and the table re-filters to that id.
 *   4. The chip receives selectedWorldviewId (not data.worldview_id) so the
 *      chip label updates when the user switches.
 *
 * The ./api module is mocked so the component sees deterministic fetch
 * responses without hitting the network.  WorldviewChip is also mocked to a
 * minimal stub that simply renders an HTML button labelled with its
 * worldview_id and invokes onChange when clicked — that keeps the test focused
 * on AlphaPoolView's wiring and avoids the chip's own popover/effect chain.
 */

import React from "react";
import {
  screen,
  fireEvent,
  waitFor,
  cleanup,
  act,
} from "@testing-library/react";
import { useLocation, useNavigate } from "react-router-dom";
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";

import { renderWithRouter } from "./testUtils/renderWithRouter.jsx";

// ── Module mocks (must be declared before importing the SUT) ──────────────────
vi.mock("./api", () => ({
  fetchAlphaPool: vi.fn(),
  fetchAlphaTimeseries: vi.fn(),
  fetchAlphaCorrelations: vi.fn().mockResolvedValue({ correlations: [], skip_count: 0 }),
  fetchWorldviews: vi.fn(),
  updateAlphaStatus: vi.fn(),
  fetchWorldviewDetail: vi.fn(),
  patchWorldviewCriteria: vi.fn(),
  reanalyzeAlphas: vi.fn(),
}));

// Minimal chip stub. The real WorldviewChip has its own fetch/effects which we
// don't want to exercise here — those are covered by WorldviewChip.test.jsx.
// Since PR #963, the real chip's onChange fires the worldview's `id` directly
// (WorldviewChip.jsx calls `onChange(wv.id)`), not a display name -- mirror
// that here so this stub matches the real contract AlphaPoolView now expects.
// `chipNextIdRef` lets a test redirect a click to a different id (for
// multi-switch race tests); it defaults to the historical hardcoded
// "wv-002" so every other test's single-click behavior is unchanged.
const chipNextIdRef = vi.hoisted(() => ({ current: "wv-002" }));
vi.mock("./WorldviewChip", () => ({
  default: ({ worldview_id, onChange }) => (
    <button
      type="button"
      data-testid="wv-chip"
      data-worldview-id={worldview_id ?? ""}
      onClick={() => onChange && onChange(chipNextIdRef.current)}
    >
      chip:{worldview_id ?? "—"}
    </button>
  ),
}));

vi.mock("./AlphaMiningView", () => ({
  default: ({ active = true, initialWorldviewId = null }) => (
    <div
      data-testid="alpha-mining-stub"
      data-active={active ? "true" : "false"}
      data-worldview-id={initialWorldviewId ?? ""}
    >
      AlphaMining
    </div>
  ),
}));

import AlphaPoolView from "./AlphaPoolView";
import * as api from "./api";

function LocationProbe() {
  const location = useLocation();
  return <div data-testid="route-probe">{location.pathname}{location.search}</div>;
}

function NavigateButton({ to }) {
  const navigate = useNavigate();
  return (
    <button type="button" onClick={() => navigate(to)}>
      navigate
    </button>
  );
}

// ── Fixtures ──────────────────────────────────────────────────────────────────
const WV_ALPHA_ID = "wv-001";
const WV_BETA_ID = "wv-002";
const WV_GAMMA_ID = "wv-003";

function makeAlpha(id, worldview_id, extra = {}) {
  return {
    id,
    name: id,
    strategy: "test",
    worldview_id,
    pool_status: "accepted",
    derived_status: "accepted",
    ic: 0.05,
    mean_ic: 0.04,
    peak_ir: 1.0,
    is_sharpe: 1.2,
    oos_sharpe: 1.1,
    ...extra,
  };
}

function makePoolResponse(worldview_id, alphas) {
  return {
    full_alpha: alphas,
    alpha_pool: alphas,
    summary: { total: alphas.length, accepted: alphas.length, promoted: 0 },
    worldview_id,
  };
}

describe("AlphaPoolView — merged campaign tabs", () => {
  beforeEach(() => {
    cleanup();
    vi.resetAllMocks();
    api.fetchWorldviews.mockResolvedValue([{ id: WV_ALPHA_ID, name: "alpha", active: true }]);
    api.fetchWorldviewDetail.mockResolvedValue({ alpha_criteria: { accepted: { rules: [] } } });
    api.fetchAlphaPool.mockResolvedValue(makePoolResponse(WV_ALPHA_ID, []));
    api.fetchAlphaTimeseries.mockResolvedValue({ equity_curve: [] });
  });
  afterEach(cleanup);

  it("shows Pool and Mining tabs without a separate Research tab", async () => {
    renderWithRouter(<AlphaPoolView />);

    expect(await screen.findByRole("tab", { name: /Pool/i })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Mining/i })).toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: /Research/i })).not.toBeInTheDocument();
    expect(screen.queryByText("AlphaMining")).not.toBeInTheDocument();
  });

  it("opens Alpha Mining campaigns from the New campaign action", async () => {
    renderWithRouter(
      <>
        <AlphaPoolView />
        <LocationProbe />
      </>
    );

    const buttons = await screen.findAllByText("+ New campaign");
    fireEvent.click(buttons[0]);

    expect(await screen.findByTestId("alpha-mining-stub")).toBeInTheDocument();
    expect(screen.getByTestId("route-probe")).toHaveTextContent("/mining?tab=campaigns");
    expect(screen.getByRole("tab", { name: /Mining/i })).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });

  it("switches to Mining and closes an open alpha detail drawer", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [makeAlpha("alpha-with-detail", WV_ALPHA_ID)])
    );
    api.fetchAlphaTimeseries.mockResolvedValue({});
    api.fetchAlphaCorrelations.mockResolvedValue({ correlations: [], skip_count: 0 });

    renderWithRouter(
      <>
        <AlphaPoolView />
        <LocationProbe />
      </>
    );

    fireEvent.click(await screen.findByText("alpha-with-detail"));
    expect(await screen.findByTestId("alpha-detail-drawer")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("tab", { name: /Mining/i }));

    expect(await screen.findByTestId("alpha-mining-stub")).toBeInTheDocument();
    expect(screen.getByTestId("route-probe")).toHaveTextContent("/mining?tab=campaigns");
    expect(screen.getByRole("tab", { name: /Mining/i })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.queryByTestId("alpha-detail-drawer")).toBeNull();
  });

  it("treats legacy /research links as the Mining tab", async () => {
    renderWithRouter(<AlphaPoolView />, { route: "/research" });

    expect(await screen.findByTestId("alpha-mining-stub")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Mining/i })).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });

  it("fetches the alpha-pool summary while the Mining tab is active (spec 026)", async () => {
    api.fetchAlphaPool.mockResolvedValue({
      full_alpha: [],
      alpha_pool: [],
      summary: { total: 3, accepted: 0, rejected: 0, evaluating: 0 },
      worldview_id: WV_ALPHA_ID,
    });
    renderWithRouter(<AlphaPoolView />, {
      route: "/mining?tab=campaigns&worldview_id=wv-001",
    });

    expect(await screen.findByTestId("alpha-mining-stub")).toHaveAttribute(
      "data-worldview-id",
      WV_ALPHA_ID,
    );
    await waitFor(() => {
      expect(api.fetchWorldviews).toHaveBeenCalledTimes(1);
      expect(api.fetchAlphaPool).toHaveBeenCalled();
    });
    const statRow = screen.getByTestId("alphas-stat-row");
    await waitFor(() => {
      expect(statRow).toHaveTextContent(/3\s*tested/i);
    });
  });

  it("opens worldview-scoped mining deep links on Mining when tab is omitted", async () => {
    renderWithRouter(<AlphaPoolView />, {
      route: "/mining?worldview_id=wv-001",
    });

    expect(await screen.findByTestId("alpha-mining-stub")).toHaveAttribute(
      "data-worldview-id",
      WV_ALPHA_ID,
    );
    expect(screen.getByRole("tab", { name: /Mining/i })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await waitFor(() => expect(api.fetchAlphaPool).toHaveBeenCalled());
  });

  it("opens bare mining links on Mining when tab is omitted", async () => {
    renderWithRouter(<AlphaPoolView />, { route: "/mining" });

    expect(await screen.findByTestId("alpha-mining-stub")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Mining/i })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await waitFor(() => expect(api.fetchAlphaPool).toHaveBeenCalled());
  });

  it("does not fetch the alpha pool while the cached mining workspace is inactive", async () => {
    renderWithRouter(<AlphaPoolView active={false} />, {
      route: `/mining?tab=pool&worldview_id=${WV_ALPHA_ID}`,
    });

    await waitFor(() =>
      expect(screen.queryByText(/loading/i)).not.toBeInTheDocument()
    );
    expect(api.fetchAlphaPool).not.toHaveBeenCalled();
  });
});

describe("AlphaPoolView ↔ WorldviewChip wiring", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    // Mount now resolves the worldview list FIRST (PR #1220 made /alpha-pool
    // require an explicit worldview_id; a bare unscoped load would 400). Every
    // test in this block therefore needs fetchWorldviews to resolve so the
    // mount effect can scope the first load() to worldviews[0].id.
    api.fetchWorldviews.mockResolvedValue([
      { id: WV_ALPHA_ID, name: "alpha" },
      { id: WV_BETA_ID, name: "beta" },
    ]);
  });
  afterEach(() => {
    vi.resetAllMocks();
    chipNextIdRef.current = "wv-002";
    cleanup();
  });

  it("scopes the first fetchAlphaPool call to the first worldview id on mount", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("a1", WV_ALPHA_ID),
      ])
    );
    renderWithRouter(<AlphaPoolView />);

    await waitFor(() => {
      expect(api.fetchAlphaPool).toHaveBeenCalled();
    });
    // The first call MUST carry the first worldview's id — never undefined.
    expect(api.fetchAlphaPool.mock.calls[0][0]).toBe(WV_ALPHA_ID);
  });

  it("seeds selectedWorldviewId from the first worldview and passes it to the chip", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("a1", WV_ALPHA_ID),
        makeAlpha("a2", WV_BETA_ID),
      ])
    );
    renderWithRouter(<AlphaPoolView />);

    await waitFor(() => {
      expect(screen.getByTestId("wv-chip").getAttribute("data-worldview-id")).toBe(WV_ALPHA_ID);
    });
  });

  it("filters the table to the seeded worldview after the first fetch", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("alpha-in-001", WV_ALPHA_ID),
        makeAlpha("alpha-in-002", WV_BETA_ID), // legacy, should be hidden
      ])
    );
    renderWithRouter(<AlphaPoolView />);

    await screen.findByText("alpha-in-001");
    // Default showLegacy=false + selectedWorldviewId=WV_ALPHA_ID hides the
    // wv-002 row.
    expect(screen.queryByText("alpha-in-002")).toBeNull();
  });

  it("re-fetches with the resolved id when the chip onChange fires", async () => {
    api.fetchAlphaPool
      .mockResolvedValueOnce(
        // call 1: scoped mount fetch (worldviews[0].id)
        makePoolResponse(WV_ALPHA_ID, [makeAlpha("a1", WV_ALPHA_ID)])
      )
      .mockResolvedValueOnce(
        // call 2: chip fires onChange("beta") → re-fetch with beta id
        makePoolResponse(WV_BETA_ID, [makeAlpha("b1", WV_BETA_ID)])
      );
    renderWithRouter(<AlphaPoolView />);

    // Wait for the scoped mount fetch to settle.
    await waitFor(() =>
      expect(screen.getByTestId("wv-chip").getAttribute("data-worldview-id")).toBe(WV_ALPHA_ID)
    );

    // Click the chip — our stub fires onChange("beta").
    fireEvent.click(screen.getByTestId("wv-chip"));

    await waitFor(() => {
      // 1 scoped mount call + 1 chip call = 2 total.
      expect(api.fetchAlphaPool).toHaveBeenCalledTimes(2);
      expect(api.fetchAlphaPool.mock.calls[1][0]).toBe(WV_BETA_ID);
    });
  });

  it("updates the chip prop and re-filters the table on worldview switch", async () => {
    api.fetchAlphaPool
      .mockResolvedValueOnce(
        // call 1: scoped mount fetch (worldviews[0].id)
        makePoolResponse(WV_ALPHA_ID, [
          makeAlpha("alpha-in-001", WV_ALPHA_ID),
          makeAlpha("beta-only", WV_BETA_ID),
        ])
      )
      .mockResolvedValueOnce(
        // call 2: chip fires onChange("beta") → re-fetch with beta id
        makePoolResponse(WV_BETA_ID, [
          makeAlpha("alpha-in-001", WV_ALPHA_ID), // backend may still echo, but
          makeAlpha("beta-only", WV_BETA_ID),     // the FE filter must hide it
        ])
      );
    renderWithRouter(<AlphaPoolView />);

    // Initial: alpha-in-001 visible, beta-only hidden.
    await screen.findByText("alpha-in-001");
    expect(screen.queryByText("beta-only")).toBeNull();

    // Switch to beta.
    fireEvent.click(screen.getByTestId("wv-chip"));

    // After switch: chip prop is the beta id, beta-only is now visible,
    // alpha-in-001 (wv-001) is hidden.  Re-query the chip on each poll so we
    // observe the latest attribute value rather than relying on a stale ref.
    await waitFor(() =>
      expect(
        screen.getByTestId("wv-chip").getAttribute("data-worldview-id")
      ).toBe(WV_BETA_ID)
    );
    await screen.findByText("beta-only");
    expect(screen.queryByText("alpha-in-001")).toBeNull();
  });

  it("keeps the optimistic worldview switch visible while the re-fetch is still pending (no revert-then-recorrect flicker)", async () => {
    // Regression test: the URL-sync effect used to include selectedWorldviewId
    // in its deps, so the eager optimistic set inside handleWorldviewChange
    // (before the deferred navigate() that only fires once load() succeeds)
    // immediately mismatched worldviewFromUrl and got reverted by that same
    // effect -- before the fetch below ever got a chance to resolve. On a
    // slow real network this made every worldview switch look like a no-op
    // for the full duration of the fetch, which is what "loading campaign is
    // SLOW" and "still shows the first worldview" were actually reports of.
    // Keyed by argument (not call order): the mount path can fire
    // fetchAlphaPool(WV_ALPHA_ID) more than once before the click, and a
    // once-chain would let an earlier redundant call consume the pending
    // promise meant for the click's WV_BETA_ID fetch.
    let resolveBetaFetch;
    api.fetchAlphaPool.mockImplementation((worldviewId) => {
      if (worldviewId === WV_BETA_ID) {
        return new Promise((resolve) => {
          resolveBetaFetch = resolve;
        });
      }
      return Promise.resolve(
        makePoolResponse(WV_ALPHA_ID, [makeAlpha("alpha-in-001", WV_ALPHA_ID)]),
      );
    });
    // Seed the URL with a worldview_id up front -- matches production, where
    // the URL already carries the active worldview before the user ever
    // touches the chip. (Omitting this left worldviewFromUrl null/falsy for
    // the whole test, which short-circuits the URL-sync effect's guard and
    // hides the bug entirely regardless of the deps array.)
    renderWithRouter(<AlphaPoolView />, {
      route: `/alpha-pool?worldview_id=${WV_ALPHA_ID}`,
    });

    await screen.findByText("alpha-in-001");
    expect(screen.getByTestId("wv-chip")).toHaveAttribute("data-worldview-id", WV_ALPHA_ID);

    fireEvent.click(screen.getByTestId("wv-chip"));

    // Must reflect the new id right away -- NOT wait for the fetch, and
    // NEVER bounce back to WV_ALPHA_ID while it's pending.
    await waitFor(() =>
      expect(screen.getByTestId("wv-chip")).toHaveAttribute("data-worldview-id", WV_BETA_ID),
    );

    resolveBetaFetch(makePoolResponse(WV_BETA_ID, [makeAlpha("beta-only", WV_BETA_ID)]));
    await screen.findByText("beta-only");
    expect(screen.getByTestId("wv-chip")).toHaveAttribute("data-worldview-id", WV_BETA_ID);
  });

  it("updates the URL worldview when switching from a URL-scoped pool", async () => {
    api.fetchAlphaPool.mockImplementation((worldviewId) =>
      Promise.resolve(
        worldviewId === WV_BETA_ID
          ? makePoolResponse(WV_BETA_ID, [makeAlpha("beta-only", WV_BETA_ID)])
          : makePoolResponse(WV_ALPHA_ID, [makeAlpha("alpha-in-001", WV_ALPHA_ID)])
      )
    );

    renderWithRouter(
      <>
        <LocationProbe />
        <AlphaPoolView />
      </>,
      { route: `/alpha-pool?worldview_id=${WV_ALPHA_ID}` },
    );

    await screen.findByText("alpha-in-001");
    fireEvent.click(screen.getByTestId("wv-chip"));

    await waitFor(() => {
      expect(api.fetchAlphaPool).toHaveBeenLastCalledWith(
        WV_BETA_ID,
        expect.objectContaining({ limit: expect.any(Number) }),
      );
    });
    expect(await screen.findByText("beta-only")).toBeInTheDocument();
    expect(screen.getByTestId("route-probe").textContent).toBe(
      `/alpha-pool?worldview_id=${WV_BETA_ID}`,
    );
  });

  it("scopes the mount fetch and shows only the scoped worldview's alphas", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      // scoped mount fetch — server sets worldview_id on each in-scope entry
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("a1", WV_ALPHA_ID),
        makeAlpha("a2", WV_BETA_ID), // out of scope, FE filter hides it
      ])
    );
    renderWithRouter(<AlphaPoolView />);

    // A single scoped call fires on mount, keyed to worldviews[0].id.
    await waitFor(() =>
      expect(api.fetchAlphaPool).toHaveBeenCalledTimes(1)
    );
    expect(api.fetchAlphaPool.mock.calls[0][0]).toBe(WV_ALPHA_ID);

    // Table shows the scoped alpha, not the other-worldview entry.
    await screen.findByText("a1");
    expect(screen.queryByText("a2")).toBeNull();
  });

  it("passes the resolved worldview id (never null/undefined) on the first fetch", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [makeAlpha("a1", WV_ALPHA_ID)])
    );
    renderWithRouter(<AlphaPoolView />);

    await waitFor(() => expect(api.fetchAlphaPool).toHaveBeenCalled());
    // The first call must carry a concrete worldview id so the /alpha-pool
    // endpoint does not 400 on a missing query param.
    const firstArg = api.fetchAlphaPool.mock.calls[0][0];
    expect(firstArg).toBe(WV_ALPHA_ID);
  });

  it("honors an explicit URL worldview when navigating from the cached mining route", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_BETA_ID, [makeAlpha("beta-row", WV_BETA_ID)])
    );

    renderWithRouter(
      <>
        <NavigateButton to={`/alpha-pool?worldview_id=${WV_BETA_ID}`} />
        <LocationProbe />
        <AlphaPoolView />
      </>,
      { route: "/mining" },
    );

    expect(await screen.findByTestId("alpha-mining-stub")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "navigate" }));

    await waitFor(() => {
      expect(api.fetchAlphaPool).toHaveBeenCalledWith(
        WV_BETA_ID,
        expect.objectContaining({ limit: expect.any(Number) }),
      );
    });
    expect(await screen.findByText("beta-row")).toBeInTheDocument();
    expect(screen.getByTestId("route-probe").textContent).toBe(
      `/alpha-pool?worldview_id=${WV_BETA_ID}`,
    );
  });

  it("shows an inline status-error banner (not full-page error) when a chip-driven switch's fetchAlphaPool call fails", async () => {
    // Mount succeeds for WV_ALPHA_ID; the chip-driven switch to WV_BETA_ID
    // (the stub always emits "wv-002") fails at fetchAlphaPool specifically —
    // this is the real failure point post-PR #963, since handleWorldviewChange
    // no longer calls fetchWorldviews().
    api.fetchAlphaPool.mockImplementation((worldviewId) => {
      if (worldviewId === WV_BETA_ID) {
        return Promise.reject(new Error("network down"));
      }
      return Promise.resolve(
        makePoolResponse(WV_ALPHA_ID, [makeAlpha("a1", WV_ALPHA_ID)])
      );
    });
    renderWithRouter(<AlphaPoolView />);
    await screen.findByText("a1");

    fireEvent.click(screen.getByTestId("wv-chip"));

    // The inline status-error banner appears (contains "Failed to switch worldview").
    await waitFor(() => {
      expect(screen.getByText(/Failed to switch worldview/i)).toBeInTheDocument();
    });
    // The previously-loaded pool table is still visible — full-page ErrorState
    // (which replaces the whole tab body and renders a "Retry" button) is not.
    expect(screen.getByText("a1")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();

    // The banner is dismissible.
    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByText(/Failed to switch worldview/i)).not.toBeInTheDocument();
  });

  it("does not fire a spurious retry-of-the-old-worldview that blanks the table when a switch fails during a broader outage", async () => {
    // Unlike the test above (only the NEW worldview's fetch fails), this
    // simulates every fetchAlphaPool call failing after the mount succeeds --
    // i.e. the backend actually going down, not just a worldview-scoped
    // error. handleWorldviewChange rolling selectedWorldviewId back on
    // failure previously left requestedWorldviewRef.current pointing at the
    // failed (new) worldview id, which desynced it from the reverted
    // selectedWorldviewId and tripped the auto-load effect into firing an
    // unrequested load(previousWorldviewId) retry WITHOUT throwOnError. If
    // that retry also fails -- as it does here -- it calls setError() and
    // replaces the whole table with the full-page ErrorState, silently
    // reintroducing the exact bug this PR fixes.
    const calls = [];
    api.fetchAlphaPool.mockImplementation((worldviewId) => {
      calls.push(worldviewId);
      if (calls.length === 1) {
        return Promise.resolve(
          makePoolResponse(WV_ALPHA_ID, [makeAlpha("a1", WV_ALPHA_ID)])
        );
      }
      return Promise.reject(new Error("backend down"));
    });
    renderWithRouter(<AlphaPoolView />);
    await screen.findByText("a1");
    expect(calls).toEqual([WV_ALPHA_ID]);

    fireEvent.click(screen.getByTestId("wv-chip"));

    await waitFor(() => {
      expect(screen.getByText(/Failed to switch worldview/i)).toBeInTheDocument();
    });
    // Flush any pending microtask-driven follow-up fetch triggered by the
    // rollback before asserting the final, settled state.
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    // Exactly the mount fetch plus the one failed switch attempt -- no
    // redundant retry of the old worldview.
    expect(calls).toEqual([WV_ALPHA_ID, WV_BETA_ID]);
    // The previously-loaded table is still visible; no full-page ErrorState.
    expect(screen.getByText("a1")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
  });

  it("keeps the SECOND switch's outcome as final when the FIRST switch's stale fetch rejects after the second has already committed", async () => {
    // A -> B -> C, clicked in rapid succession before A->B's fetch settles.
    // B's fetch is left pending; C's fetch is left pending too, then we
    // resolve C (the latest attempt) BEFORE rejecting B (the now-stale
    // first attempt). Without handleWorldviewChange tracking its own
    // request identity, B's load() call returns from its catch (gen
    // mismatch skips throwOnError entirely) instead of throwing, so
    // handleWorldviewChange("wv-002")'s try-block falls through past the
    // await and commits a stale navigate() to wv-002 -- clobbering the
    // already-succeeded switch to wv-003. See PR #1036 follow-up.
    let rejectB;
    let resolveC;
    const calls = [];
    api.fetchAlphaPool.mockImplementation((worldviewId) => {
      calls.push(worldviewId);
      if (worldviewId === WV_ALPHA_ID) {
        return Promise.resolve(
          makePoolResponse(WV_ALPHA_ID, [makeAlpha("a1", WV_ALPHA_ID)])
        );
      }
      if (worldviewId === WV_BETA_ID) {
        return new Promise((_resolve, reject) => {
          rejectB = reject;
        });
      }
      if (worldviewId === WV_GAMMA_ID) {
        return new Promise((resolve) => {
          resolveC = resolve;
        });
      }
      throw new Error(`unexpected worldview id in test: ${worldviewId}`);
    });

    // No explicit worldview_id in the initial route: the mount resolves
    // the id via fetchWorldviews() and fires exactly one fetchAlphaPool
    // call, keeping the call log free of the pre-existing (unrelated)
    // double-fetch that happens when the URL already carries a worldview_id
    // at mount.
    renderWithRouter(
      <>
        <LocationProbe />
        <AlphaPoolView />
      </>,
    );
    await screen.findByText("a1");
    expect(calls).toEqual([WV_ALPHA_ID]);

    // Click 1: A -> B. B's fetch is now pending (rejectB captured).
    chipNextIdRef.current = WV_BETA_ID;
    fireEvent.click(screen.getByTestId("wv-chip"));
    await waitFor(() => expect(calls).toEqual([WV_ALPHA_ID, WV_BETA_ID]));

    // Click 2: B -> C, fired before B's fetch has settled. C's fetch is now
    // pending too (resolveC captured).
    chipNextIdRef.current = WV_GAMMA_ID;
    fireEvent.click(screen.getByTestId("wv-chip"));
    await waitFor(() =>
      expect(calls).toEqual([WV_ALPHA_ID, WV_BETA_ID, WV_GAMMA_ID])
    );

    // C (the latest, second switch) resolves first and commits.
    await act(async () => {
      resolveC(makePoolResponse(WV_GAMMA_ID, [makeAlpha("c1", WV_GAMMA_ID)]));
      await Promise.resolve();
      await Promise.resolve();
    });
    await screen.findByText("c1");
    expect(
      new URLSearchParams(
        screen.getByTestId("route-probe").textContent.split("?")[1]
      ).get("worldview_id")
    ).toBe(WV_GAMMA_ID);

    // B (the now-stale first switch) rejects afterward.
    await act(async () => {
      rejectB(new Error("network down"));
      await Promise.resolve();
      await Promise.resolve();
    });

    // The final state must still reflect C, the second (latest) switch --
    // not a stale navigate/rollback from B's now-irrelevant rejection.
    expect(
      new URLSearchParams(
        screen.getByTestId("route-probe").textContent.split("?")[1]
      ).get("worldview_id")
    ).toBe(WV_GAMMA_ID);
    expect(
      screen.getByTestId("wv-chip").getAttribute("data-worldview-id")
    ).toBe(WV_GAMMA_ID);
    expect(screen.getByText("c1")).toBeInTheDocument();
    expect(screen.queryByText(/Failed to switch worldview/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// T5: Alpha arch redesign — STAGE_OPTIONS, PASSING_STAGES, CriteriaPanel
// ---------------------------------------------------------------------------
describe("AlphaPoolView — alpha arch redesign (T5)", () => {
  // Extend the api mock to include new functions
  beforeEach(() => {
    vi.clearAllMocks();
    api.fetchAlphaPool.mockResolvedValue(makePoolResponse(WV_ALPHA_ID, []));
    api.fetchWorldviews.mockResolvedValue([
      { id: WV_ALPHA_ID, name: "crypto-17-1d", active: true },
    ]);
    // Provide worldview detail so CriteriaPanel renders (not null-gated).
    api.fetchWorldviewDetail.mockResolvedValue({
      id: WV_ALPHA_ID,
      alpha_criteria: {
        full_alpha: { rules: [{ field: "peak_ic", op: "abs_gte", value: 0.05 }] },
        alpha_pool: { rules: [] },
      },
    });
  });

  afterEach(cleanup);

  it("STAGE_OPTIONS does not contain 'staged' value", () => {
    // Import STAGE_OPTIONS indirectly by checking the rendered filter pills
    renderWithRouter(<AlphaPoolView />);
    // The stage filter pills should not contain "Pool" (legacy label for "staged")
    // but the word may appear in labels — check that the data-value "staged" is absent
    const allButtons = document.querySelectorAll("button");
    const buttonValues = Array.from(allButtons).map((b) => b.textContent.trim().toLowerCase());
    // "staged" should not appear as a pill label
    expect(buttonValues).not.toContain("staged");
  });

  it("STAGE_OPTIONS does not contain 'full_alpha' option", async () => {
    renderWithRouter(<AlphaPoolView />);
    // Wait for component to mount
    await waitFor(() => {
      const buttons = Array.from(document.querySelectorAll("button"));
      const labels = buttons.map((b) => b.textContent.toLowerCase());
      // "Full Alpha" pill should NOT exist — collapsed into "Alpha Pool"
      const hasFullAlpha = labels.some((l) => l.includes("full alpha") || l.includes("full_alpha"));
      expect(hasFullAlpha).toBe(false);
    });
  });

  it("STAGE_OPTIONS renders all/evaluating/accepted/rejected filter buttons (no 'passing')", async () => {
    renderWithRouter(<AlphaPoolView />);
    await waitFor(() => {
      const buttons = Array.from(document.querySelectorAll("button"));
      const labels = buttons.map((b) => b.textContent.toLowerCase());
      // "Passing" was removed — it duplicated "Accepted" and was not in spec.
      expect(labels.some((l) => l.startsWith("passing"))).toBe(false);
      expect(labels.some((l) => l.startsWith("all"))).toBe(true);
      expect(labels.some((l) => l.startsWith("evaluating"))).toBe(true);
      expect(labels.some((l) => l.startsWith("accepted"))).toBe(true);
      expect(labels.some((l) => l.startsWith("rejected"))).toBe(true);
    });
  });

});

// ---------------------------------------------------------------------------
// Re-analyze button + timed-out warning icon (AC-8, AC-9, AC-10)
// ---------------------------------------------------------------------------
describe("Re-analyze action", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    // Provide default mocks for the unrelated calls every render triggers.
    api.fetchWorldviews.mockResolvedValue([
      { id: WV_ALPHA_ID, name: "alpha", active: true },
    ]);
    api.fetchWorldviewDetail.mockResolvedValue({
      id: WV_ALPHA_ID,
      alpha_criteria: { full_alpha: { rules: [] } },
    });
  });
  afterEach(async () => {
    cleanup();
    await act(async () => {
      await Promise.resolve();
    });
    vi.resetAllMocks();
  });

  async function selectAllRows() {
    // The component renders a master "select all" checkbox in the header.
    const master = screen.getByRole("checkbox", { name: /^select all$/i });
    fireEvent.click(master);
  }

  it("shows MCP guidance instead of local bulk mutation buttons", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("ev-1", WV_ALPHA_ID, {
          pool_status: "evaluating",
          derived_status: "evaluating",
        }),
        makeAlpha("acc-1", WV_ALPHA_ID, {
          pool_status: "accepted",
          derived_status: "accepted",
        }),
      ])
    );
    renderWithRouter(<AlphaPoolView />);
    // Switch stage filter to "All" so evaluating rows are visible.
    fireEvent.click(await screen.findByRole("tab", { name: /^all/i }));
    await screen.findByText("ev-1");

    // Select all visible rows (both ev-1 and acc-1).
    await selectAllRows();

    await waitFor(() => {
      expect(screen.getByText(/Manage selected alphas through MCP/i)).toBeInTheDocument();
    });
    expect(screen.queryByRole("button", { name: /re-analyze/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /mark accepted/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /^reject$/i })).toBeNull();
    expect(api.reanalyzeAlphas).not.toHaveBeenCalled();
  });

  it("renders ⚠ icon on EVALUATING row when timed_out is true", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("ev-timed", WV_ALPHA_ID, {
          pool_status: "evaluating",
          derived_status: "evaluating",
          timed_out: true,
        }),
      ])
    );
    renderWithRouter(<AlphaPoolView />);
    fireEvent.click(await screen.findByRole("tab", { name: /^all/i }));
    await screen.findByText("ev-timed");
    // The warning glyph should be visible somewhere on the row.
    expect(screen.getByText("⚠")).toBeInTheDocument();
  });

  it("does NOT render ⚠ on accepted row even if timed_out is true", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("acc-timed", WV_ALPHA_ID, {
          pool_status: "accepted",
          derived_status: "accepted",
          timed_out: true,
        }),
      ])
    );
    renderWithRouter(<AlphaPoolView />);
    await screen.findByText("acc-timed");
    expect(screen.queryByText("⚠")).toBeNull();
  });

  it("does not call reanalyzeAlphas when no worldview is selected", async () => {
    api.fetchAlphaPool.mockResolvedValue({ worldviews: [], alphas: [] });
    api.reanalyzeAlphas.mockResolvedValue({ job_id: "xyz", queued: 0 });
    renderWithRouter(<AlphaPoolView />);
    // With an empty alpha list there are no rows to select, so the Re-analyze
    // button (gated on an evaluating-alpha selection) never appears and the
    // worldview-guard path is never reached. Verify the api is never invoked.
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: /re-analyze/i })).toBeNull()
    );
    expect(api.reanalyzeAlphas).not.toHaveBeenCalled();
  });
});

// ---------------------------------------------------------------------------
// SPEC-5: alpha detail timeseries 404 must render graceful empty state.
//   The drawer fires fetchAlphaTimeseries when a row is clicked; a 404
//   rejection must NOT crash the component, render an error boundary, or
//   bleed "null"/"undefined" strings into the DOM. Regression guard for
//   the G4 Playwright finding that "no timeseries → unhandled error" took
//   down the alpha detail panel.
// ---------------------------------------------------------------------------
describe("AlphaPoolView — alpha detail timeseries graceful degradation", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.fetchWorldviews.mockResolvedValue([
      { id: WV_ALPHA_ID, name: "alpha", active: true },
    ]);
    api.fetchWorldviewDetail.mockResolvedValue({
      id: WV_ALPHA_ID,
      alpha_criteria: { full_alpha: { rules: [] } },
    });
    api.fetchAlphaCorrelations.mockResolvedValue({ correlations: [], skip_count: 0 });
  });
  afterEach(() => {
    cleanup();
  });

  it("shows empty state charts when timeseries endpoint returns 404 — no crash", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [makeAlpha("alpha-1", WV_ALPHA_ID)])
    );
    // 404 path: fetchAlphaTimeseries rejects with an HTTP-shaped error
    // mirroring the production rivus/api.js fetch wrapper (status attribute
    // attached to a normal Error). The drawer's `.catch(() => {})` must
    // silently absorb this without throwing or rendering an error boundary.
    api.fetchAlphaTimeseries.mockRejectedValue(
      Object.assign(new Error("Not Found"), { status: 404 })
    );

    renderWithRouter(<AlphaPoolView />);

    // Wait for the alpha row to appear, then click it to open the detail drawer.
    const row = await screen.findByText("alpha-1");
    fireEvent.click(row);

    // The drawer must mount without surfacing a React error-boundary banner.
    await waitFor(() => {
      expect(screen.queryByText(/something went wrong/i)).toBeNull();
    });

    // The drawer renders for the clicked alpha — assert by data-testid so a
    // stray "null"/"undefined" elsewhere on the page is not mistaken for the
    // happy path.
    expect(screen.getByTestId("alpha-detail-drawer")).toBeInTheDocument();

    // Guardrails: the broken-state JS sentinels must never be rendered as
    // bare text by the empty-state code paths (SparkLine / metric grid).
    expect(screen.queryByText("null")).toBeNull();
    expect(screen.queryByText("undefined")).toBeNull();
    expect(screen.queryByText("NaN")).toBeNull();

    // The fetch was actually attempted with the alpha's slug — proves we
    // are exercising the 404 catch path, not a code branch that skipped
    // the request entirely.
    await waitFor(() => {
      expect(api.fetchAlphaTimeseries).toHaveBeenCalled();
    });
    expect(api.fetchAlphaTimeseries.mock.calls[0][0]).toBe("alpha-1");
  });

  it("renders symmetric Insample and Test alpha metrics", async () => {
    api.fetchWorldviewDetail.mockResolvedValue({
      id: WV_ALPHA_ID,
      alpha_criteria: { full_alpha: { rules: [] } },
      is_period: ["2024-01-01", "2024-12-31"],
      oos_period: ["2025-01-01", "2026-01-01"],
    });
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("metric-alpha", WV_ALPHA_ID, {
          peak_ic: 0.1234,
          oos_peak_ic: 0.0876,
          is_return: 99,
          is_sharpe: 9.9,
          oos_return: 88,
          oos_sharpe: 8.8,
          oos_max_dd: -3.4,
          oos_profit_factor: 1.45,
        }),
      ])
    );
    api.fetchAlphaTimeseries.mockResolvedValue({
      rolling_ic: [
        { t: 1, v: 0.1 },
        { t: 2, v: 0.2 },
        { t: 3, v: 0.3 },
        { t: 4, v: 0.4 },
      ],
      cum_ic: [
        { t: 1, v: 0.1 },
        { t: 2, v: 0.3 },
        { t: 3, v: 0.6 },
        { t: 4, v: 1.0 },
      ],
      ls_equity: [
        { t: 1, v: 0.01 },
        { t: 2, v: 0.02 },
        { t: 3, v: 0.03 },
        { t: 4, v: 0.05 },
      ],
    });

    renderWithRouter(<AlphaPoolView />);
    fireEvent.click(await screen.findByText("metric-alpha"));

    const matrix = await screen.findByTestId("alpha-is-oos-matrix");
    expect(matrix).toHaveTextContent("INSAMPLE");
    expect(matrix).toHaveTextContent("TEST");
    expect(matrix).toHaveTextContent("IC");
    expect(matrix).toHaveTextContent("Rolling IC");
    expect(matrix).toHaveTextContent("Cumulative IC");
    expect(matrix).toHaveTextContent("Max drawdown");
    expect(matrix).toHaveTextContent("Backtest Profit Factor");
    await waitFor(() => {
      expect(matrix).toHaveTextContent("0.200");
      expect(matrix).toHaveTextContent("0.400");
      expect(matrix).toHaveTextContent("0.700");
      expect(matrix).toHaveTextContent("-3.40%");
      expect(matrix).toHaveTextContent("1.45");
      expect(matrix).not.toHaveTextContent("+99.00%");
      expect(matrix).not.toHaveTextContent("+88.00%");
      expect(matrix).not.toHaveTextContent("9.90");
      expect(matrix).not.toHaveTextContent("8.80");
    });
    expect(screen.getByText("Test shaded · 2025-01-01 to 2026-01-01")).toBeTruthy();
    expect(screen.queryByText(/last 30%/i)).toBeNull();
  });

  it("renders persisted proposal formula details in the alpha drawer", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("FA-vol-accel", WV_ALPHA_ID, {
          name: "vol_accel_cs",
          source_campaign: "RC-DETAILS",
          proposal_detail: {
            title: "vol_accel_cs",
            hypothesis:
              "Hybrid: 168h momentum scaled by volatility acceleration (24h vs 168h realized vol ratio).",
            alpha_logic: {
              formula:
                "mom = close[-1]/close[-169]-1; accel = std(ret[-24:])/std(ret[-168:]); signal = mom * accel",
              inputs: ["close"],
              transforms: [
                "hourly_returns",
                "trailing_return_168h",
                "rolling_std_24",
                "rolling_std_168",
                "ratio",
                "multiply",
              ],
              parameters: {
                momentum_hours: 168,
                short_vol_hours: 24,
                long_vol_hours: 168,
              },
              guards: [
                "len(bars) >= 169",
                "closes > 0",
                "long_vol != 0",
                "finite outputs",
              ],
              direction:
                "positive (momentum amplified when short-horizon vol is accelerating)",
              implementation_notes:
                "Hourly bars; momentum direction preserved, magnitude scaled by vol acceleration ratio.",
            },
          },
        }),
      ])
    );
    api.fetchAlphaTimeseries.mockResolvedValue({});

    renderWithRouter(<AlphaPoolView />);
    fireEvent.click(await screen.findByText("vol_accel_cs"));

    const detail = await screen.findByTestId("hypothesis-detail-panel");
    expect(detail).toHaveTextContent("Hypothesis Detail");
    expect(detail).toHaveTextContent("vol_accel_cs");
    expect(detail).toHaveTextContent("168h momentum scaled by volatility acceleration");
    expect(detail).toHaveTextContent("mom = close[-1]/close[-169]-1");
    expect(detail).toHaveTextContent("close");
    expect(detail).toHaveTextContent("hourly_returns");
    expect(detail).toHaveTextContent("momentum_hours=168");
    expect(detail).toHaveTextContent("long_vol != 0");
    expect(detail).toHaveTextContent("positive (momentum amplified");
    expect(detail).toHaveTextContent("Hourly bars; momentum direction preserved");
  });

  it("deep-links from an alpha drawer to its source campaign", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("alpha-with-campaign", WV_ALPHA_ID, {
          source_campaign: "RC-DANGLE-1",
        }),
      ])
    );
    api.fetchAlphaTimeseries.mockResolvedValue({});

    const { unmount } = renderWithRouter(
      <>
        <AlphaPoolView />
        <LocationProbe />
      </>
    );

    fireEvent.click(await screen.findByText("alpha-with-campaign"));
    const openCampaign = await screen.findByTestId("alpha-open-campaign-btn");
    fireEvent.click(openCampaign);

    expect(screen.getByTestId("route-probe")).toHaveTextContent(
      "/mining?tab=campaigns&campaign=RC-DANGLE-1&worldview_id=wv-001"
    );
    expect(await screen.findByTestId("alpha-mining-stub")).toBeInTheDocument();
    unmount();
  });
});

describe("AlphaPoolView — visible alpha timeseries prefetch", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.fetchWorldviews.mockResolvedValue([
      { id: WV_ALPHA_ID, name: "alpha", active: true },
    ]);
    api.fetchWorldviewDetail.mockResolvedValue({
      id: WV_ALPHA_ID,
      alpha_criteria: { full_alpha: { rules: [] } },
    });
    api.fetchAlphaCorrelations.mockResolvedValue({ correlations: [], skip_count: 0 });
  });

  afterEach(() => {
    api.fetchAlphaTimeseries.mockReset();
    cleanup();
  });

  it("prefetches detail timeseries for visible alpha rows once the list renders", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("visible-1", WV_ALPHA_ID, { has_timeseries: true }),
        makeAlpha("visible-2", WV_ALPHA_ID, { has_timeseries: true }),
      ])
    );
    api.fetchAlphaTimeseries.mockResolvedValue({ equity_curve: [] });

    renderWithRouter(<AlphaPoolView />);

    await screen.findByText("visible-1");
    await screen.findByText("visible-2");

    await waitFor(() => {
      const slugs = api.fetchAlphaTimeseries.mock.calls.map((call) => call[0]);
      expect(slugs.sort()).toEqual(["visible-1", "visible-2"]);
    });
    expect(api.fetchAlphaTimeseries).toHaveBeenCalledTimes(2);
    expect(api.fetchAlphaTimeseries).toHaveBeenCalledWith(
      "visible-1",
      168,
      WV_ALPHA_ID,
    );
    expect(api.fetchAlphaTimeseries).toHaveBeenCalledWith(
      "visible-2",
      168,
      WV_ALPHA_ID,
    );
  });

  it("caps eager timeseries prefetches for large alpha pools", async () => {
    const alphas = Array.from({ length: 45 }, (_unused, idx) =>
      makeAlpha(`visible-${idx + 1}`, WV_ALPHA_ID, { has_timeseries: true })
    );
    api.fetchAlphaPool.mockResolvedValue(makePoolResponse(WV_ALPHA_ID, alphas));
    api.fetchAlphaTimeseries.mockResolvedValue({ equity_curve: [] });

    renderWithRouter(<AlphaPoolView />);

    await screen.findByText("visible-1");
    await screen.findByText("visible-45");

    await waitFor(() => {
      expect(api.fetchAlphaTimeseries).toHaveBeenCalledTimes(40);
    });
    const slugs = api.fetchAlphaTimeseries.mock.calls.map((call) => call[0]);
    expect(slugs).toContain("visible-40");
    expect(slugs).not.toContain("visible-41");
  });

  it("reuses an in-flight visible-row prefetch when the row is opened", async () => {
    let resolveTimeseries;
    const timeseriesPromise = new Promise((resolve) => {
      resolveTimeseries = resolve;
    });
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("visible-1", WV_ALPHA_ID, { has_timeseries: true }),
      ])
    );
    api.fetchAlphaTimeseries.mockReturnValue(timeseriesPromise);

    renderWithRouter(<AlphaPoolView />);

    const row = await screen.findByText("visible-1");
    await waitFor(() => {
      expect(api.fetchAlphaTimeseries).toHaveBeenCalledTimes(1);
    });

    fireEvent.click(row);

    expect(api.fetchAlphaTimeseries).toHaveBeenCalledTimes(1);
    await act(async () => {
      resolveTimeseries({ equity_curve: [] });
      await timeseriesPromise;
    });
    await waitFor(() => {
      expect(screen.getByTestId("alpha-detail-drawer")).toBeInTheDocument();
    });
  });

  it("does not prefetch rows when the backend has no timeseries artifact", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("missing-timeseries", WV_ALPHA_ID),
        makeAlpha("explicitly-missing", WV_ALPHA_ID, { has_timeseries: false }),
      ])
    );
    api.fetchAlphaTimeseries.mockResolvedValue({ equity_curve: [] });

    renderWithRouter(<AlphaPoolView />);

    await screen.findByText("missing-timeseries");
    await screen.findByText("explicitly-missing");

    await waitFor(() => {
      expect(api.fetchAlphaTimeseries).not.toHaveBeenCalled();
    });
  });
});

// ---------------------------------------------------------------------------
// RC-3: fetch failure must not hide view chrome (header, action buttons, tabs)
// ---------------------------------------------------------------------------
describe("AlphaPoolView error state", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    // Mount resolves the worldview list first, then scopes load() to its id.
    // Without a resolvable worldview the pool fetch would be skipped entirely
    // (load(null) graceful no-op), so these error-path tests must seed one.
    api.fetchWorldviews.mockResolvedValue([
      { id: WV_ALPHA_ID, name: "alpha", active: true },
    ]);
  });
  afterEach(cleanup);

  it("shows header and New campaign button when fetchAlphaPool rejects", async () => {
    api.fetchAlphaPool.mockRejectedValue(new Error("500 Internal Server Error"));
    renderWithRouter(<AlphaPoolView />);
    await waitFor(() =>
      expect(screen.queryByText(/loading/i)).not.toBeInTheDocument()
    );
    expect(screen.getByRole("button", { name: /new campaign/i })).toBeInTheDocument();
  });

  it("shows Pool tab regardless of pool fetch failure", async () => {
    api.fetchAlphaPool.mockRejectedValue(new Error("500"));
    renderWithRouter(<AlphaPoolView />);
    await waitFor(() =>
      expect(screen.queryByText(/loading/i)).not.toBeInTheDocument()
    );
    expect(screen.getByRole("tab", { name: /pool/i })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /mining/i })).toBeInTheDocument();
  });

  it("renders ErrorState with retry inside pool tab on fetch failure", async () => {
    api.fetchAlphaPool.mockRejectedValue(new Error("network error"));
    renderWithRouter(<AlphaPoolView />);
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /retry/i })).toBeInTheDocument()
    );
  });
});

// Design-ref redesign: match AlphasView from rivus-demo-ui/views-1.jsx
// (accepted · total · rejected stat row, "new" badge for fresh alphas)
// ---------------------------------------------------------------------------
describe("AlphaPoolView — design ref redesign", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.fetchWorldviews.mockResolvedValue([
      { id: WV_ALPHA_ID, name: "alpha", active: true },
    ]);
    api.fetchWorldviewDetail.mockResolvedValue({
      id: WV_ALPHA_ID,
      alpha_criteria: { accepted: { rules: [] } },
    });
  });
  afterEach(cleanup);

  it("renders the validator summary row matching the Alphas contract", async () => {
    api.fetchAlphaPool.mockResolvedValue({
      full_alpha: [makeAlpha("a1", WV_ALPHA_ID)],
      alpha_pool: [makeAlpha("a1", WV_ALPHA_ID)],
      summary: { total: 310, accepted: 300, rejected: 6, evaluating: 4 },
      worldview_id: WV_ALPHA_ID,
    });
    renderWithRouter(<AlphaPoolView />);
    await screen.findByText("a1");

    const statRow = screen.getByTestId("alphas-stat-row");
    expect(statRow).toHaveTextContent(/300\s*in pool/i);
    expect(statRow).toHaveTextContent(/310\s*tested/i);
    expect(statRow).toHaveTextContent(/4\s*evaluating/i);
    expect(statRow).toHaveTextContent(/6\s*rejected/i);
  });

  it("renders a 'new' badge on alpha rows where fresh=true", async () => {
    api.fetchAlphaPool.mockResolvedValue({
      full_alpha: [
        makeAlpha("a-fresh", WV_ALPHA_ID, { fresh: true }),
        makeAlpha("a-stale", WV_ALPHA_ID, { fresh: false }),
      ],
      alpha_pool: [
        makeAlpha("a-fresh", WV_ALPHA_ID, { fresh: true }),
        makeAlpha("a-stale", WV_ALPHA_ID, { fresh: false }),
      ],
      summary: { total: 2, accepted: 2, rejected: 0, evaluating: 0 },
      worldview_id: WV_ALPHA_ID,
    });
    renderWithRouter(<AlphaPoolView />);
    await screen.findByText("a-fresh");

    const freshRow = screen.getByText("a-fresh").closest("tr");
    expect(freshRow).not.toBeNull();
    expect(freshRow.textContent.toLowerCase()).toContain("new");

    const staleRow = screen.getByText("a-stale").closest("tr");
    expect(staleRow).not.toBeNull();
    expect(staleRow.querySelector('[data-testid="alpha-fresh-badge"]')).toBeNull();
  });

  it("renders the Alphas title required by the mining contract", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [makeAlpha("a1", WV_ALPHA_ID)])
    );
    renderWithRouter(<AlphaPoolView />);
    await screen.findByText("a1");
    expect(screen.getByRole("heading", { name: "Alphas" })).toBeInTheDocument();
  });

  it("renders the Mining and counted Pool tabs", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("a1", WV_ALPHA_ID),
        makeAlpha("a2", WV_ALPHA_ID),
      ])
    );
    renderWithRouter(<AlphaPoolView />);
    await screen.findByText("a1");
    expect(screen.getByRole("tab", { name: /mining/i })).toBeInTheDocument();
    const poolTab = screen.getByRole("tab", { name: /pool 2/i });
    expect(poolTab).toBeInTheDocument();
    expect(poolTab.textContent).toBe("Pool 2");
    expect(poolTab.querySelector(".tab-count")).toBeNull();
  });

  it("shows the canonical alpha id even when the row has a friendly name", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("legacy-row-id", WV_ALPHA_ID, {
          alpha_id: "FA-TEST-001",
          name: "rsi_lag2_cross-cs",
          strategy: "rsi_lag2_cross_cs",
        }),
      ])
    );
    renderWithRouter(<AlphaPoolView />);

    const idCell = await screen.findByText("FA-TEST-001");
    const row = idCell.closest("tr");
    expect(row).not.toBeNull();
    expect(row.textContent).toContain("rsi_lag2_cross-cs");
    expect(row.textContent).not.toContain("legacy-row-id");
  });
});

// G4 autoheal regression: AlphaPoolView pool summary visibility,
// default-filter scope, filter-row spec, and full_alpha → REJECTED mapping.
// ---------------------------------------------------------------------------
describe("AlphaPoolView — pool summary visibility", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.fetchWorldviews.mockResolvedValue([
      { id: WV_ALPHA_ID, name: "alpha", active: true },
    ]);
    api.fetchWorldviewDetail.mockResolvedValue({
      id: WV_ALPHA_ID,
      alpha_criteria: { full_alpha: { rules: [] } },
    });
  });
  afterEach(() => {
    cleanup();
  });

  it("summary counts are visible after the scoped mount fetch", async () => {
    api.fetchAlphaPool.mockResolvedValue({
      alphas: [makeAlpha("a1", WV_ALPHA_ID), makeAlpha("a2", WV_ALPHA_ID)],
      summary: { total: 2, accepted: 2, promoted: 0, evaluating: 0 },
      worldview_id: WV_ALPHA_ID,
    });

    renderWithRouter(<AlphaPoolView />);

    // A single scoped fetch fires on mount (worldviews[0].id) — no redirect.
    await waitFor(() => {
      expect(api.fetchAlphaPool).toHaveBeenCalledTimes(1);
    });
    expect(api.fetchAlphaPool.mock.calls[0][0]).toBe(WV_ALPHA_ID);
    // The summary bar renders "2 in pool" (from summary.accepted=2).
    await waitFor(() => {
      const statRow = screen.getByTestId("alphas-stat-row");
      expect(statRow).toHaveTextContent(/2\s*in pool/i);
    });
    // Alpha rows also visible (not "No alphas in pool yet")
    expect(screen.queryByText(/no alphas in pool/i)).toBeNull();
  });

  it("default filter is 'all' but accepted alphas are surfaced first on first load", async () => {
    api.fetchAlphaPool.mockResolvedValue({
      alphas: [
        makeAlpha("eval-alpha", "wv-001", {
          pool_status: "evaluating",
          derived_status: "evaluating",
        }),
        makeAlpha("rejected-alpha", "wv-001", {
          pool_status: "rejected",
          derived_status: "rejected",
        }),
        makeAlpha("accepted-alpha", "wv-001", {
          pool_status: "accepted",
          derived_status: "accepted",
        }),
      ],
      summary: { total: 3, accepted: 3, promoted: 0, evaluating: 1 },
      worldview_id: "wv-001",
    });

    renderWithRouter(<AlphaPoolView />);

    await screen.findByText("eval-alpha");
    expect(screen.getByText("rejected-alpha")).toBeInTheDocument();
    expect(screen.getByText("accepted-alpha")).toBeInTheDocument();
    const idCells = Array.from(
      document.querySelectorAll('[data-testid="alpha-id-cell"]')
    );
    expect(idCells.map((el) => el.textContent.trim())).toEqual([
      "accepted-alpha",
      "eval-alpha",
      "rejected-alpha",
    ]);
  });

  it("stage filter row shows All, Evaluating, Accepted, Rejected — no 'Passing' button", async () => {
    api.fetchAlphaPool.mockResolvedValue({
      alphas: [],
      summary: { total: 10, accepted: 3, promoted: 0, evaluating: 4, rejected: 3 },
      worldview_id: "wv-001",
    });

    renderWithRouter(<AlphaPoolView />);

    await waitFor(() => expect(api.fetchAlphaPool).toHaveBeenCalled());

    expect(screen.getByRole("tab", { name: "All" })).toHaveTextContent("All10");
    expect(screen.getByRole("tab", { name: "Evaluating" })).toHaveTextContent("Evaluating4");
    expect(screen.getByRole("tab", { name: "Accepted" })).toHaveTextContent("Accepted3");
    expect(screen.getByRole("tab", { name: "Rejected" })).toHaveTextContent("Rejected3");
    expect(screen.queryByRole("tab", { name: /passing/i })).toBeNull();
    expect(screen.queryByRole("tab", { name: /fault/i })).toBeNull();
  });

  it("renders validator-required pool table labels and Search control", async () => {
    api.fetchAlphaPool.mockResolvedValue({
      alphas: [
        makeAlpha("label-contract-alpha", "wv-001", {
          pool_status: "accepted",
          derived_status: "accepted",
        }),
      ],
      summary: { total: 1, accepted: 1, promoted: 0, evaluating: 0 },
      worldview_id: "wv-001",
    });

    renderWithRouter(<AlphaPoolView />);

    await screen.findByText("label-contract-alpha");

    expect(
      screen.getByRole("columnheader", { name: "ALPHA ID" })
    ).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "STAGE" })).toBeInTheDocument();
    expect(screen.getByPlaceholderText("Search")).toHaveAccessibleName("Search");
    expect(screen.queryByRole("columnheader", { name: "SIGNAL" })).toBeNull();
    expect(screen.queryByRole("columnheader", { name: "STATUS" })).toBeNull();
  });

  it("uses displayed backend summary counts so faults collapse into rejected count", async () => {
    api.fetchAlphaPool.mockResolvedValue({
      alphas: [
        makeAlpha("rejected-one", "wv-001", {
          pool_status: "rejected",
          derived_status: "rejected",
        }),
        makeAlpha("rejected-two", "wv-001", {
          pool_status: "rejected",
          derived_status: "rejected",
        }),
        makeAlpha("faulted-one", "wv-001", {
          pool_status: "fault",
          derived_status: "fault",
        }),
      ],
      summary: { total: 3, accepted: 0, rejected: 2, evaluating: 0, by_status: { fault: 1 } },
      worldview_id: "wv-001",
    });

    renderWithRouter(<AlphaPoolView />);

    await screen.findByText("faulted-one");

    expect(screen.getByRole("tab", { name: /Rejected/i })).toBeInTheDocument();
    const rejectedTab = screen.getByRole("tab", { name: /Rejected/i });
    expect(rejectedTab.textContent).toMatch(/3/);
    expect(rejectedTab.textContent).not.toMatch(/^.*2\s*$/);
    expect(screen.queryByRole("tab", { name: /Rejected\s*2/i })).toBeNull();
  });

  it("alpha with pool_status 'full_alpha' renders as REJECTED stage badge", async () => {
    api.fetchAlphaPool.mockResolvedValue({
      alphas: [
        makeAlpha("legacy-alpha", "wv-001", {
          pool_status: "full_alpha",
          derived_status: "full_alpha",
        }),
      ],
      summary: { total: 1, accepted: 0, promoted: 0, evaluating: 0 },
      worldview_id: "wv-001",
    });

    renderWithRouter(<AlphaPoolView />);

    await screen.findByText("legacy-alpha");
    expect(screen.getByText("REJECTED")).toBeInTheDocument();
    expect(screen.queryByText("FULL_ALPHA")).toBeNull();
  });

  it("alpha with pool_status 'fault' renders as REJECTED stage badge", async () => {
    api.fetchAlphaPool.mockResolvedValue({
      alphas: [
        makeAlpha("fault-alpha", "wv-001", {
          pool_status: "fault",
          derived_status: "fault",
        }),
      ],
      summary: { total: 1, accepted: 0, promoted: 0, evaluating: 0 },
      worldview_id: "wv-001",
    });

    renderWithRouter(<AlphaPoolView />);

    await screen.findByText("fault-alpha");
    expect(screen.getByText("REJECTED")).toBeInTheDocument();
    expect(screen.queryByText("FAULT")).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// Mining-campaign is_* fallback: signal files written by mining campaigns use
// the in-sample prefix (is_peak_ic / is_peak_ir / is_residual_ic) rather than
// the bare peak_ic / peak_ir / residual_ic field names.  The Pool table must
// still render numeric IC / IR / RESID IC values for these alphas — not "—".
// ---------------------------------------------------------------------------
describe("AlphaPoolView — IC/IR getters read is_* prefixed fallbacks", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.fetchWorldviews.mockResolvedValue([
      { id: WV_ALPHA_ID, name: "alpha", active: true },
    ]);
    api.fetchWorldviewDetail.mockResolvedValue({
      id: WV_ALPHA_ID,
      alpha_criteria: { full_alpha: { rules: [] }, alpha_pool: { rules: [] } },
    });
  });
  afterEach(() => {
    cleanup();
  });

  function visibleAlphaIdsInOrder() {
    const idCells = Array.from(
      document.querySelectorAll('[data-testid="alpha-id-cell"]')
    );
    return idCells.map((el) => el.textContent.trim());
  }

  it("renders numeric IC/IR/RESID IC when alpha only has is_peak_ic / is_peak_ir / is_residual_ic", async () => {
    // Override defaults from makeAlpha so the bare-field branches all miss;
    // only the is_* prefixed values are present.  These are the exact shapes
    // mining campaigns write to DynamoDB signal files.
    const miningAlpha = makeAlpha("mined-001", WV_ALPHA_ID, {
      ic: null,
      peak_ic: null,
      peak_ir: null,
      ir: null,
      residual_ic: null,
      resid_ic: null,
      is_peak_ic: 0.123,
      is_peak_ir: 1.45,
      is_residual_ic: 0.087,
    });
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [miningAlpha])
    );

    renderWithRouter(<AlphaPoolView />);

    // Wait for the row to render in the Pool tab (default tab).
    const idCell = await screen.findByText("mined-001");
    const row = idCell.closest("tr");
    expect(row).not.toBeNull();

    // The numeric cells must render their formatted values, not "—".
    const numCells = row.querySelectorAll("td.num");
    // Pool table numeric cells: IC, IR, RESID IC, MAX DD.
    // IC / IR / RESID IC are driven by the getters under test.
    const ic = numCells[0].textContent.trim();
    const ir = numCells[1].textContent.trim();
    const residIc = numCells[2].textContent.trim();

    expect(ic).not.toBe("—");
    expect(ir).not.toBe("—");
    expect(residIc).not.toBe("—");

    // Spot-check the formatted values match fmt(x, digits).  IC uses 3 digits,
    // IR uses 2 digits, RESID IC uses 3 digits (see Pool table render).
    expect(ic).toBe("0.123");
    expect(ir).toBe("1.45");
    expect(residIc).toBe("0.087");
  });

  it("shows '—' when neither bare nor is_* prefixed IC/IR/RESID IC fields are set", async () => {
    // Sanity check: with all variants null, the getters return null and the
    // cells render the em-dash placeholder.  This guards against the fallback
    // accidentally picking up unrelated fields.
    const emptyAlpha = makeAlpha("empty-001", WV_ALPHA_ID, {
      ic: null,
      peak_ic: null,
      peak_ir: null,
      ir: null,
      residual_ic: null,
      resid_ic: null,
      is_peak_ic: null,
      is_peak_ir: null,
      is_residual_ic: null,
    });
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [emptyAlpha])
    );

    renderWithRouter(<AlphaPoolView />);
    const idCell = await screen.findByText("empty-001");
    const row = idCell.closest("tr");
    const numCells = row.querySelectorAll("td.num");
    expect(numCells[0].textContent.trim()).toBe("—");
    expect(numCells[1].textContent.trim()).toBe("—");
    expect(numCells[2].textContent.trim()).toBe("—");
  });

  it("keeps family-only API search matches visible", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("family-only-row", WV_ALPHA_ID, {
          name: "",
          strategy: "",
          family: "portable_reversal",
        }),
      ])
    );
    api.fetchAlphaTimeseries.mockResolvedValue({});

    renderWithRouter(<AlphaPoolView />);

    expect(await screen.findByText("family-only-row")).toBeInTheDocument();

    const searchInput = screen.getByRole("textbox", { name: "Search" });
    fireEvent.change(searchInput, { target: { value: "portable" } });

    await waitFor(() => {
      expect(api.fetchAlphaPool).toHaveBeenLastCalledWith(
        WV_ALPHA_ID,
        expect.objectContaining({ q: "portable" })
      );
    });
    expect(screen.getByText("family-only-row")).toBeInTheDocument();
  });

  it("keeps raw underscore family API search matches visible", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("raw-family-row", WV_ALPHA_ID, {
          name: "",
          strategy: "",
          family: "portable_reversal",
        }),
      ])
    );
    api.fetchAlphaTimeseries.mockResolvedValue({});

    renderWithRouter(<AlphaPoolView />);

    expect(await screen.findByText("raw-family-row")).toBeInTheDocument();

    const searchInput = screen.getByRole("textbox", { name: "Search" });
    fireEvent.change(searchInput, { target: { value: "portable_reversal" } });

    await waitFor(() => {
      expect(api.fetchAlphaPool).toHaveBeenLastCalledWith(
        WV_ALPHA_ID,
        expect.objectContaining({ q: "portable_reversal" })
      );
    });
    expect(screen.getByText("raw-family-row")).toBeInTheDocument();
  });

  it("renders legacy/backfilled nested metrics for headline cells", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("legacy-backfilled", WV_ALPHA_ID, {
          ic: null,
          peak_ic: null,
          ir: null,
          peak_ir: null,
          residual_ic: null,
          resid_ic: null,
          oos_max_dd: null,
          metrics: {
            peak_ic: -0.111,
            peak_ir: 1.23,
            residual_ic: 0.044,
            max_drawdown: -12.3,
            ic_decay: "slow",
            quintile_returns: [-0.5, -0.1, 0.2, 0.4, 0.7],
          },
        }),
      ])
    );
    api.fetchAlphaTimeseries.mockResolvedValue({});

    renderWithRouter(<AlphaPoolView />);
    const idCell = await screen.findByText("legacy-backfilled");
    const row = idCell.closest("tr");
    expect(row).not.toBeNull();

    const numCells = row.querySelectorAll("td.num");
    expect(numCells[0].textContent.trim()).toBe("-0.111");
    expect(numCells[1].textContent.trim()).toBe("1.23");
    expect(numCells[2].textContent.trim()).toBe("0.044");
    expect(numCells[3].textContent.trim()).toBe("-12.3%");
    expect(row.textContent).toContain("slow");
    expect(row.querySelector('[aria-label="quintile-bars"]')).toBeTruthy();

    fireEvent.click(idCell);
    const matrix = await screen.findByTestId("alpha-is-oos-matrix");
    expect(matrix).toHaveTextContent("-0.111");
    expect(matrix).toHaveTextContent("-12.30%");
    expect(screen.getByText(/residual IC 0.044/i)).toBeInTheDocument();
    expect(screen.getByText(/IR 1.23/i)).toBeInTheDocument();
  });

  it("renders the pool table in an initial window and loads more rows on demand", async () => {
    const rows = Array.from({ length: 85 }, (_, index) =>
      makeAlpha(`alpha-${String(index).padStart(3, "0")}`, WV_ALPHA_ID, {
        created_at: "2026-01-01T00:00:00Z",
      })
    );
    api.fetchAlphaPool.mockResolvedValue(makePoolResponse(WV_ALPHA_ID, rows));

    renderWithRouter(<AlphaPoolView />);

    await screen.findByText("alpha-000");
    expect(screen.getByText("alpha-079")).toBeInTheDocument();
    expect(screen.queryByText("alpha-080")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Show 5 more of 85" }));
    await waitFor(() => {
      expect(screen.getByText("alpha-084")).toBeInTheDocument();
    });
  });

  it("surfaces rejected alpha failure detail when metrics are missing", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("failed-eval", WV_ALPHA_ID, {
          pool_status: "rejected",
          derived_status: "rejected",
          ic: null,
          mean_ic: null,
          peak_ic: null,
          is_peak_ic: null,
          peak_ir: null,
          is_peak_ir: null,
          residual_ic: null,
          is_residual_ic: null,
          is_sharpe: null,
          oos_sharpe: null,
          oos_max_dd: null,
          failure_reason: "evaluation failed before metrics were written",
        }),
      ])
    );

    renderWithRouter(<AlphaPoolView />);

    await screen.findByText("failed-eval");
    expect(screen.getByTestId("alpha-failure-detail")).toHaveTextContent(
      "evaluation failed before metrics were written"
    );
  });
});

// ---------------------------------------------------------------------------
// Default sort by accepted / strongest alpha, with creation time descending as
// a stable tie-breaker. Timestamps are coalesced from current and legacy field
// names (created_at, added_at, written_at, ts, date-prefixed last_update). A
// visible CREATED column shows the parsed date, and clicking any column header
// (including CREATED) must still re-sort the table.
// ---------------------------------------------------------------------------
describe("AlphaPoolView — default sort by accepted/strongest alpha", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.fetchWorldviews.mockResolvedValue([
      { id: WV_ALPHA_ID, name: "alpha", active: true },
    ]);
    api.fetchWorldviewDetail.mockResolvedValue({
      id: WV_ALPHA_ID,
      alpha_criteria: { accepted: { rules: [] } },
    });
  });
  afterEach(cleanup);


  // Helper: read the ALPHA ID column values for every body row, in DOM order.
  function visibleAlphaIdsInOrder() {
    const idCells = Array.from(
      document.querySelectorAll('[data-testid="alpha-id-cell"]')
    );
    return idCells.map((el) => el.textContent.trim());
  }


  it("renders CREATED and IC metric column headers in the pool table", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("a1", WV_ALPHA_ID, { created_at: "2026-05-20T12:00:00Z" }),
      ])
    );
    renderWithRouter(<AlphaPoolView />);
    await screen.findByText("a1");
    const headers = Array.from(document.querySelectorAll("thead th")).map((th) =>
      th.textContent.trim().toUpperCase()
    );
    expect(headers).toContain("IC");
    expect(headers).toContain("RESID IC");
    expect(headers).toContain("CREATED");
    expect(headers).not.toContain("PNL ESTIMATE");
    expect(headers).not.toContain("SHARPE ESTIMATE");
    expect(headers).not.toContain("MOD");
  });

  it("uses created time descending as the default tie-breaker", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        // Deliberately out of order; oos_sharpe equal so only created time
        // distinguishes them.
        makeAlpha("old", WV_ALPHA_ID, { created_at: "2026-01-01T00:00:00Z", oos_sharpe: 1.0 }),
        makeAlpha("newest", WV_ALPHA_ID, { created_at: "2026-05-24T00:00:00Z", oos_sharpe: 1.0 }),
        makeAlpha("mid", WV_ALPHA_ID, { created_at: "2026-03-15T00:00:00Z", oos_sharpe: 1.0 }),
      ])
    );
    renderWithRouter(<AlphaPoolView />);
    await screen.findByText("newest");
    expect(visibleAlphaIdsInOrder()).toEqual(["newest", "mid", "old"]);
  });

  it("coalesces added_at / written_at / ts when created_at is absent", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("via-added", WV_ALPHA_ID, { added_at: "2026-04-10" }),
        makeAlpha("via-written", WV_ALPHA_ID, { written_at: "2026-04-25T08:00:00Z" }),
        makeAlpha("via-ts", WV_ALPHA_ID, { ts: "2026-04-01T00:00:00Z" }),
      ])
    );
    renderWithRouter(<AlphaPoolView />);
    await screen.findByText("via-written");
    // 2026-04-25 (written) > 2026-04-10 (added) > 2026-04-01 (ts)
    expect(visibleAlphaIdsInOrder()).toEqual(["via-written", "via-added", "via-ts"]);
  });

  it("prefers created_at over added_at and last_update when present", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("a-late", WV_ALPHA_ID, {
          created_at: "2026-05-30T00:00:00Z",
          added_at: "2026-01-01",
          last_update: "2026-02-01: re-evaluated",
        }),
        makeAlpha("b-early", WV_ALPHA_ID, {
          created_at: "2026-02-02T00:00:00Z",
          added_at: "2026-12-31",
          last_update: "2026-12-31: re-evaluated",
        }),
      ])
    );
    renderWithRouter(<AlphaPoolView />);
    await screen.findByText("a-late");
    expect(visibleAlphaIdsInOrder()).toEqual(["a-late", "b-early"]);
  });

  it("falls back to date-prefixed last_update when no creation fields exist", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("via-last-update", WV_ALPHA_ID, {
          last_update: "2026-05-01: Added to full_alpha (evaluating).",
        }),
        makeAlpha("via-created", WV_ALPHA_ID, {
          created_at: "2026-04-01T00:00:00Z",
        }),
      ])
    );
    renderWithRouter(<AlphaPoolView />);
    await screen.findByText("via-last-update");
    expect(visibleAlphaIdsInOrder()).toEqual(["via-last-update", "via-created"]);
  });

  it("sorts alphas with no creation timestamp to the bottom", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("no-ts", WV_ALPHA_ID, {
          created_at: null,
          last_update: null,
          added_at: null,
          written_at: null,
          ts: null,
        }),
        makeAlpha("has-ts", WV_ALPHA_ID, { created_at: "2026-05-01T00:00:00Z" }),
      ])
    );
    renderWithRouter(<AlphaPoolView />);
    await screen.findByText("has-ts");
    expect(visibleAlphaIdsInOrder()).toEqual(["has-ts", "no-ts"]);
  });

  it("displays the parsed date (not the free-text suffix) in the CREATED cell", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("a1", WV_ALPHA_ID, {
          last_update: "2026-05-20: Added to full_alpha (evaluating).",
        }),
      ])
    );
    renderWithRouter(<AlphaPoolView />);
    const idCell = await screen.findByText("a1");
    const row = idCell.closest("tr");
    // The CREATED cell shows the leading date token, not the trailing prose.
    expect(row.textContent).toContain("2026-05-20");
    expect(row.textContent).not.toContain("Added to full_alpha");
  });

  it("clicking the CREATED header sorts by created time and then toggles ascending", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("old", WV_ALPHA_ID, { created_at: "2026-01-01T00:00:00Z" }),
        makeAlpha("newest", WV_ALPHA_ID, { created_at: "2026-05-24T00:00:00Z" }),
      ])
    );
    renderWithRouter(<AlphaPoolView />);
    await screen.findByText("newest");
    // Default quality sort falls back to created-desc when quality is tied.
    expect(visibleAlphaIdsInOrder()).toEqual(["newest", "old"]);

    // Click the CREATED header — switches from quality to created-desc.
    const createdHeader = Array.from(document.querySelectorAll("thead th")).find(
      (th) => th.textContent.trim().toUpperCase() === "CREATED"
    );
    fireEvent.click(createdHeader);
    await waitFor(() =>
      expect(visibleAlphaIdsInOrder()).toEqual(["newest", "old"])
    );

    // Click again — now the active created sort flips to asc.
    fireEvent.click(createdHeader);
    await waitFor(() =>
      expect(visibleAlphaIdsInOrder()).toEqual(["old", "newest"])
    );
  });

  it("clicking a different header (IC) re-sorts away from created", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        // newest by created time but lowest IC.
        makeAlpha("recent-lowic", WV_ALPHA_ID, {
          created_at: "2026-05-24T00:00:00Z",
          peak_ic: 0.01,
        }),
        // oldest by created time but highest IC.
        makeAlpha("old-highic", WV_ALPHA_ID, {
          created_at: "2026-01-01T00:00:00Z",
          peak_ic: 0.5,
        }),
      ])
    );
    renderWithRouter(<AlphaPoolView />);
    await screen.findByText("recent-lowic");
    // Default quality sort falls back to created-desc order.
    expect(visibleAlphaIdsInOrder()).toEqual(["recent-lowic", "old-highic"]);

    // Click Peak IC header — switches sortKey to "ic", desc → highest IC first.
    const icHeader = Array.from(document.querySelectorAll("thead th")).find(
      (th) => th.textContent.trim().toUpperCase() === "IC"
    );
    fireEvent.click(icHeader);
    await waitFor(() =>
      expect(visibleAlphaIdsInOrder()).toEqual(["old-highic", "recent-lowic"])
    );
  });
});

// ---------------------------------------------------------------------------
// Dead-button contract tests (defects 5, 6, 7, 8)
// Every rendered, enabled button MUST do something.
// ---------------------------------------------------------------------------
describe("AlphaPoolView — dead-button contract (defects 5–8)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.fetchWorldviews.mockResolvedValue([
      { id: WV_ALPHA_ID, name: "alpha", active: true },
    ]);
    api.fetchWorldviewDetail.mockResolvedValue({
      id: WV_ALPHA_ID,
      alpha_criteria: { accepted: { rules: [] } },
    });
    api.fetchAlphaTimeseries.mockResolvedValue({});
    api.reanalyzeAlphas.mockResolvedValue({ queued: 1 });
    api.fetchAlphaCorrelations.mockResolvedValue({ correlations: [], skip_count: 0 });
  });
  afterEach(() => {
    cleanup();
    vi.resetAllMocks();
  });

  it("renders the validator-required 'Compare selected' button and shows empty selection feedback", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [makeAlpha("a1", WV_ALPHA_ID)])
    );
    renderWithRouter(<AlphaPoolView />);
    await screen.findByText("a1");

    const compareButton = screen.getByRole("button", { name: /compare selected/i });
    expect(compareButton).toBeEnabled();
    fireEvent.click(compareButton);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Select at least two alphas to compare."
    );
  });

  // DEFECT 6: drawer "Compare" ghost button must not exist
  it("does not render 'Compare' button in drawer (defect 6 removed)", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [makeAlpha("a1", WV_ALPHA_ID)])
    );
    renderWithRouter(<AlphaPoolView />);
    const row = await screen.findByText("a1");
    fireEvent.click(row);
    await screen.findByTestId("alpha-detail-drawer");
    // Must not find a button labelled exactly "Compare" (case-insensitive)
    const compareBtn = screen.queryByRole("button", { name: /^compare$/i });
    expect(compareBtn).toBeNull();
  });

  it("does not render retired strategy navigation for accepted alphas", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("accepted-alpha", WV_ALPHA_ID, {
          pool_status: "accepted",
          derived_status: "accepted",
        }),
      ])
    );
    renderWithRouter(
      <>
        <AlphaPoolView />
        <LocationProbe />
      </>
    );
    const row = await screen.findByText("accepted-alpha");
    fireEvent.click(row);
    await screen.findByTestId("alpha-detail-drawer");

    expect(screen.queryByTestId("use-in-strategy-btn")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /use in strategy/i })
    ).not.toBeInTheDocument();
    expect(screen.getByTestId("route-probe")).not.toHaveTextContent(
      "/strategies"
    );
  });

  it("drawer shows MCP guidance instead of local alpha decision actions", async () => {
    api.fetchAlphaPool.mockResolvedValue(
      makePoolResponse(WV_ALPHA_ID, [
        makeAlpha("rejected-alpha", WV_ALPHA_ID, {
          pool_status: "rejected",
          derived_status: "rejected",
        }),
      ])
    );
    renderWithRouter(<AlphaPoolView />);
    // Switch to "All" stage filter to make rejected rows visible.
    fireEvent.click(await screen.findByRole("tab", { name: /^all/i }));
    const row = await screen.findByText("rejected-alpha");
    fireEvent.click(row);
    await screen.findByTestId("alpha-detail-drawer");

    expect(screen.getByText(/Manage alpha decisions through MCP/i)).toBeInTheDocument();
    expect(screen.queryByTestId("drawer-re-evaluate-btn")).toBeNull();
    expect(screen.queryByRole("button", { name: /accept alpha/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /^reject$/i })).toBeNull();
    expect(api.reanalyzeAlphas).not.toHaveBeenCalled();
  });
});
