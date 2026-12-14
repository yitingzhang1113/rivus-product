/**
 * WorldviewChip unit tests
 *
 * Covers the two bugs fixed in PR #654:
 *
 *   1. First-paint "—" flash — activeName must be seeded from the warm
 *      module-level cache synchronously in the useState initialiser so the
 *      very first render already shows the resolved label.
 *
 *   2. Stale label / fallback — when worldview_id is not found in the loaded
 *      list the chip falls back to the raw id string instead of "—".
 *      The in-flight guard (wvList.length === 0) prevents clearing a correctly
 *      resolved label while the list fetch is still pending.
 *
 * Also covers findWorldviewByIdOrName helper extracted as cleanup follow-up.
 *
 * Architecture notes
 * ──────────────────
 * WorldviewChip.jsx keeps module-level singletons (worldviewListCache, etc.)
 * to deduplicate fetches across component instances.  Tests must isolate those
 * caches.  The canonical vitest approach is vi.resetModules() + dynamic import
 * in beforeEach so each test gets a freshly initialised module.
 *
 * URL side-effects: the component writes the resolved id to ?worldview_id=.
 * Once the URL is set, the route contract returns that value and
 * the resolution effect bails out (URL takes precedence over prop-based
 * resolution — that is the intended design).  Tests that do NOT want URL
 * interference must clear location.search before rendering.
 */

import React from "react";
import {
  render,
  screen,
  act,
  waitFor,
  cleanup,
} from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";

// WorldviewChip reads/writes the `worldview_id` query param via react-router's
// useSearchParams, so every render must be wrapped in a Router. MemoryRouter
// keeps the param in-memory (no window.location pollution between tests) and
// starts with an empty query — equivalent to "no worldview_id in URL".
function renderChip(ui, { initialEntries } = {}) {
  return render(
    <MemoryRouter initialEntries={initialEntries}>{ui}</MemoryRouter>,
  );
}

function RouteTransitionHarness({ Chip }) {
  const navigate = useNavigate();
  const location = useLocation();
  return (
    <>
      <button type="button" onClick={() => navigate("/?worldview_id=wv-002")}>
        go beta
      </button>
      <Chip worldview_id="wv-001" />
      <div data-testid="route-search">{location.search}</div>
    </>
  );
}

// ── Test fixtures ─────────────────────────────────────────────────────────────
const WV_ALPHA = { id: "wv-001", name: "alpha", active: true };
const WV_BETA  = { id: "wv-002", name: "beta" };
const WV_LIST  = [WV_ALPHA, WV_BETA];

// ── Helpers ───────────────────────────────────────────────────────────────────

// No per-test URL cleanup is needed: WorldviewChip now reads `worldview_id` via
// react-router useSearchParams, and renderChip() mounts a fresh MemoryRouter
// per test whose query string is isolated (empty unless `initialEntries` sets
// it). Tests that want a pre-set `worldview_id` pass `initialEntries`.
function clearUrlWv() {}

function mockFetchWithList(list = WV_LIST) {
  return vi.spyOn(global, "fetch").mockResolvedValue({
    ok: true,
    json: async () => ({ worldviews: list }),
  });
}

function mockFetchPending() {
  return vi.spyOn(global, "fetch").mockReturnValue(new Promise(() => {}));
}

/**
 * Load WorldviewChip from a module-isolated import so that module-level caches
 * (worldviewListCache, worldviewCache, worldviewListPromise) are reset.
 * Must be called AFTER vi.resetModules() in beforeEach.
 */
async function loadChip() {
  const mod = await import("./WorldviewChip.jsx");
  return mod.default;
}

// ═════════════════════════════════════════════════════════════════════════════
// Suite A: findWorldviewByIdOrName — tested through component behaviour
//
// The helper is private (not exported), so we verify it indirectly: the
// component's resolution effect must match on BOTH .id and .name.
// ═════════════════════════════════════════════════════════════════════════════
describe("findWorldviewByIdOrName (via resolution effect)", () => {
  beforeEach(() => {
    vi.resetModules();
    clearUrlWv();
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("resolves an id that matches wv.id", async () => {
    mockFetchWithList();
    const Chip = await loadChip();
    renderChip(<Chip worldview_id="wv-001" />);
    await waitFor(() =>
      expect(screen.getByText("alpha")).toBeInTheDocument()
    );
  });

  it("resolves an id that matches wv.name (name-as-id lookup)", async () => {
    mockFetchWithList();
    const Chip = await loadChip();
    // Pass the name string as worldview_id — the find should still match.
    renderChip(<Chip worldview_id="beta" />);
    await waitFor(() =>
      expect(screen.getByText("beta")).toBeInTheDocument()
    );
  });
});

// ═════════════════════════════════════════════════════════════════════════════
// Suite B: zero-flash init from warm cache (PR #654 fix 1)
// ═════════════════════════════════════════════════════════════════════════════
describe("WorldviewChip — zero-flash init from warm cache", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("shows the name on the very first render when cache is warm — no extra fetch", async () => {
    // Phase 1: prime the module-level cache via a normal fetch.
    vi.resetModules();
    clearUrlWv();
    mockFetchWithList();
    let Chip = await loadChip();

    const { unmount } = renderChip(<Chip worldview_id="wv-001" />);
    await waitFor(() =>
      expect(screen.getByText("alpha")).toBeInTheDocument()
    );
    unmount();
    vi.restoreAllMocks();

    // Phase 2: re-import the SAME module instance (no resetModules here) so
    // the warmed api.js#_worldviewsCache and WorldviewChip.jsx#worldviewCache
    // are still in scope. The component's useState initialiser must read from
    // worldviewCache synchronously and show "alpha" on frame 0 — before any effect fires.
    const fetchSpy = vi.spyOn(global, "fetch");
    Chip = await loadChip(); // same module, cache is warm

    clearUrlWv();
    renderChip(<Chip worldview_id="wv-001" />);

    // Synchronous assertion — no await — the name must already be there.
    expect(screen.getByText("alpha")).toBeInTheDocument();
    // The list fetch should NOT have been called again.
    expect(fetchSpy).not.toHaveBeenCalled();
  });
});

// ═════════════════════════════════════════════════════════════════════════════
// Suite C: resolution effect — label from fetch, fallback, in-flight guard
//          (PR #654 fix 2)
// ═════════════════════════════════════════════════════════════════════════════
describe("WorldviewChip — resolution effect", () => {
  beforeEach(() => {
    vi.resetModules();
    clearUrlWv();
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("resolves worldview_id to its display name after the list loads", async () => {
    mockFetchWithList();
    const Chip = await loadChip();
    renderChip(<Chip worldview_id="wv-002" />);
    await waitFor(() =>
      expect(screen.getByText("beta")).toBeInTheDocument()
    );
  });

  it("falls back to the raw worldview_id when the id is not in the list", async () => {
    mockFetchWithList(WV_LIST); // list does NOT contain "wv-999"
    const Chip = await loadChip();
    renderChip(<Chip worldview_id="wv-999" />);
    await waitFor(() =>
      expect(screen.getByText("wv-999")).toBeInTheDocument()
    );
  });

  it("URL worldview_id= takes precedence over prop worldview_id resolution", async () => {
    // The router URL already carries worldview_id=wv-002. Even though the prop
    // worldview_id="wv-001"
    // (which resolves to "alpha"), the resolution effect must bail out and the
    // chip must keep showing the URL-selected worldview.
    mockFetchWithList();
    const Chip = await loadChip();
    renderChip(<Chip worldview_id="wv-001" />, {
      initialEntries: ["/?worldview_id=wv-002"],
    });
    await waitFor(() =>
      expect(screen.getByText("beta")).toBeInTheDocument()
    );
    // The competing prop value must NOT win.
    expect(screen.queryByText("alpha")).toBeNull();
  });

  it("follows worldview_id changes after route navigation", async () => {
    mockFetchWithList();
    const Chip = await loadChip();
    renderChip(<RouteTransitionHarness Chip={Chip} />, {
      initialEntries: ["/?worldview_id=wv-001"],
    });

    await waitFor(() =>
      expect(screen.getByText("alpha")).toBeInTheDocument()
    );

    await act(async () => {
      screen.getByRole("button", { name: "go beta" }).click();
    });

    await waitFor(() =>
      expect(screen.getByText("beta")).toBeInTheDocument()
    );
    expect(screen.queryByText("alpha")).toBeNull();
    expect(screen.getByTestId("route-search").textContent).toBe("?worldview_id=wv-002");
  });

  it("does not clear activeName while the list fetch is in-flight (in-flight guard)", async () => {
    // The fetch never resolves — wvList will always be empty.
    mockFetchPending();
    const Chip = await loadChip();
    // name prop seeds activeName synchronously before any effect.
    renderChip(<Chip worldview_id="wv-001" name="alpha" />);

    // Name must be shown immediately.
    expect(screen.getByText("alpha")).toBeInTheDocument();

    // After a tick (effects have run), name must still be "alpha" — the guard
    // wvList.length === 0 must have prevented clearing it.
    await act(async () => {});
    expect(screen.getByText("alpha")).toBeInTheDocument();
  });

  it("renders '—' when no id, no name, and no active worldview in cache", async () => {
    // Fetch returns an empty list so there's nothing to adopt.
    mockFetchWithList([]);
    const Chip = await loadChip();
    renderChip(<Chip />);
    // activeName stays null — chip renders the em-dash fallback.
    await act(async () => {});
    expect(screen.getByText("—")).toBeInTheDocument();
  });
});

// ═════════════════════════════════════════════════════════════════════════════
// Suite D: name prop — immediate display
// ═════════════════════════════════════════════════════════════════════════════
describe("WorldviewChip — name prop", () => {
  beforeEach(() => {
    vi.resetModules();
    clearUrlWv();
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("shows the name prop immediately without waiting for a fetch", async () => {
    // fetch never resolves — name= must be self-sufficient
    mockFetchPending();
    const Chip = await loadChip();
    renderChip(<Chip name="gamma" />);
    expect(screen.getByText("gamma")).toBeInTheDocument();
  });
});

// ═════════════════════════════════════════════════════════════════════════════
// Suite E: explicit worldviews prop skips network
// ═════════════════════════════════════════════════════════════════════════════
describe("WorldviewChip — explicit worldviews prop", () => {
  beforeEach(() => {
    vi.resetModules();
    clearUrlWv();
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("does not fetch when worldviews prop is provided", async () => {
    const fetchSpy = vi.spyOn(global, "fetch");
    const Chip = await loadChip();
    const wvs = [{ id: "local-1", name: "local-alpha" }];
    renderChip(<Chip worldviews={wvs} name="local-alpha" />);
    expect(screen.getByText("local-alpha")).toBeInTheDocument();
    await act(async () => {});
    expect(fetchSpy).not.toHaveBeenCalled();
  });
});

// ═════════════════════════════════════════════════════════════════════════════
// Suite F: mismatch styling / noExpand
// ═════════════════════════════════════════════════════════════════════════════
describe("WorldviewChip — mismatch and noExpand props", () => {
  beforeEach(() => {
    vi.resetModules();
    clearUrlWv();
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("disables the button when noExpand is true", async () => {
    mockFetchPending();
    const Chip = await loadChip();
    renderChip(<Chip name="alpha" noExpand />);
    const btn = screen.getByRole("button");
    expect(btn).toBeDisabled();
  });

  it("button is enabled by default", async () => {
    mockFetchPending();
    const Chip = await loadChip();
    renderChip(<Chip name="alpha" />);
    const btn = screen.getByRole("button");
    expect(btn).not.toBeDisabled();
  });
});

// ═════════════════════════════════════════════════════════════════════════════
// Suite G: payloadFromWorldview derives bar_freq / ic_definition / eval_window
//          from horizon. Verified via the popover's rendered detail rows.
//
// We mock `fetch` to return the worldview list so the chip's fetch path
// populates `worldviewListCache` and `worldviewCache`; opening the popover
// then reads the already-resolved detail rows synchronously.
// ═════════════════════════════════════════════════════════════════════════════
describe("WorldviewChip — horizon-derived detail rows", () => {
  beforeEach(() => {
    vi.resetModules();
    clearUrlWv();
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  // Render a chip whose worldview list (returned from /api/worldviews)
  // contains exactly one entry with the given fields, open the popover, and
  // return the rendered text content. We rely on the fetch path rather than
  // the explicit ``worldviews=`` prop because the chip's resolution effect
  // only walks fetchedList, not the prop list.
  async function openPopoverFor(wv) {
    vi.spyOn(global, "fetch").mockResolvedValue({
      ok: true,
      json: async () => ({ worldviews: [wv] }),
    });
    const Chip = await loadChip();
    renderChip(<Chip worldview_id={wv.id} />);
    await waitFor(() => expect(screen.getByText(wv.name)).toBeInTheDocument());
    // The chip is the only element with role=button at this point; clicking
    // it toggles the popover.
    const chip = screen.getByRole("button", { name: /worldview/i });
    await act(async () => {
      chip.click();
    });
    // Wait for the dialog to appear.
    await waitFor(() =>
      expect(screen.getByRole("dialog")).toBeInTheDocument()
    );
    return screen.getByRole("dialog").textContent;
  }

  it("horizon=1d → bar_freq=1d, ic def, eval_window=252 bars (1y), benchmark", async () => {
    const wv = {
      id: "wv-1d",
      name: "crypto-17-1d",
      universe: ["BTC", "ETH"],
      horizon: "1d",
      benchmark: "equal-weight",
      fee_taker_bps: 8,
      fee_maker_bps: 2,
    };
    const text = await openPopoverFor(wv);
    expect(text).toContain("1d");
    expect(text).toContain("Rank IC, 1d fwd return");
    expect(text).toContain("252 bars (1y)");
    expect(text).toContain("equal-weight");
  });

  it("horizon=4h → eval_window=504 bars", async () => {
    const wv = {
      id: "wv-4h",
      name: "crypto-4h",
      universe: ["BTC"],
      horizon: "4h",
      benchmark: "equal-weight",
      fee_taker_bps: 8,
      fee_maker_bps: 2,
    };
    const text = await openPopoverFor(wv);
    expect(text).toContain("Rank IC, 4h fwd return");
    expect(text).toContain("504 bars");
  });

  it("horizon=1h → eval_window=720 bars", async () => {
    const wv = {
      id: "wv-1h",
      name: "crypto-1h",
      universe: ["BTC"],
      horizon: "1h",
      benchmark: "equal-weight",
      fee_taker_bps: 8,
      fee_maker_bps: 2,
    };
    const text = await openPopoverFor(wv);
    expect(text).toContain("Rank IC, 1h fwd return");
    expect(text).toContain("720 bars");
  });

  it("horizon=30m (unknown) → eval_window falls back to 252 bars", async () => {
    const wv = {
      id: "wv-30m",
      name: "crypto-30m",
      universe: ["BTC"],
      horizon: "30m",
      benchmark: "equal-weight",
      fee_taker_bps: 8,
      fee_maker_bps: 2,
    };
    const text = await openPopoverFor(wv);
    expect(text).toContain("Rank IC, 30m fwd return");
    // Exactly "252 bars" — NOT the "252 bars (1y)" 1d-specific string.
    expect(text).toContain("252 bars");
    expect(text).not.toContain("252 bars (1y)");
  });
});

// ═════════════════════════════════════════════════════════════════════════════
// Suite H: picking a different worldview actually switches (regression)
//
// Root cause: onPick fired both writeWorldviewParam(wv.id) (a setSearchParams
// call, not synchronous with local useState) and setActiveWorldviewId(wv.id)
// optimistically. On the next render, if react-router's searchParams hadn't
// caught up yet, the sync-FROM-url effect read the still-stale URL and
// reverted activeWorldviewId back to the old id before the URL ever landed —
// every pick looked like a no-op. Fixed by dropping the redundant direct URL
// write from onPick and having the sync-FROM-url effect distinguish a
// genuine external change from the URL catching up to our own pick.
// ═════════════════════════════════════════════════════════════════════════════
describe("WorldviewChip — picking a different worldview switches (no revert)", () => {
  beforeEach(() => {
    vi.resetModules();
    clearUrlWv();
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("switches the active label and stays switched after picking a different worldview", async () => {
    mockFetchWithList();
    const Chip = await loadChip();
    renderChip(<Chip worldview_id="wv-001" />, {
      initialEntries: ["/?worldview_id=wv-001"],
    });
    await waitFor(() => expect(screen.getByText("alpha")).toBeInTheDocument());

    const chip = screen.getByRole("button", { name: /worldview/i });
    await act(async () => {
      chip.click();
    });
    await waitFor(() => expect(screen.getByRole("dialog")).toBeInTheDocument());

    const betaOption = await waitFor(() =>
      screen.getByRole("option", { name: "beta" })
    );
    await act(async () => {
      betaOption.click();
    });

    // Must switch immediately...
    await waitFor(() => expect(screen.getByText("beta")).toBeInTheDocument());
    expect(screen.queryByText("alpha")).not.toBeInTheDocument();

    // ...and stay switched — the regression reverted it back to "alpha" on
    // the next effect pass once react-router's searchParams caught up.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(screen.getByText("beta")).toBeInTheDocument();
    expect(screen.queryByText("alpha")).not.toBeInTheDocument();
  });

  it("propagates the pick to onChange with the new worldview id", async () => {
    mockFetchWithList();
    const Chip = await loadChip();
    const onChange = vi.fn();
    renderChip(<Chip worldview_id="wv-001" onChange={onChange} />, {
      initialEntries: ["/?worldview_id=wv-001"],
    });
    await waitFor(() => expect(screen.getByText("alpha")).toBeInTheDocument());

    const chip = screen.getByRole("button", { name: /worldview/i });
    await act(async () => {
      chip.click();
    });
    const betaOption = await waitFor(() =>
      screen.getByRole("option", { name: "beta" })
    );
    await act(async () => {
      betaOption.click();
    });

    expect(onChange).toHaveBeenCalledWith("wv-002");
  });
});
