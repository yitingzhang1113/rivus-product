/**
 * WorldviewsView tests — redesigned layout from views-1.jsx reference.
 *
 * The redesigned view must:
 *   1. Render a 3-column card grid (`.wv-grid`), one card per worldview, each
 *      with id eyebrow, name, summary, and horizon/alphas/live stat row.
 *   2. Show an "active" chip on the active worldview's card.
 *   3. Show a detail panel (`.wv-detail`) for the selected worldview with a
 *      Configuration card (horizon/benchmark/fee taker/fee maker) and a
 *      Universe card (tags).
 *   4. Pull EVERY value from real API endpoints — no hardcoded arrays,
 *      summaries, or stat values may leak into the JSX source.
 *   5. Handle loading / error / empty states via the molecule primitives.
 *
 * The test suite mocks `fetch` globally so the network never fires; we then
 * assert on the rendered DOM after the component's useEffect resolves.
 */

import React from "react";
import {
  render,
  screen,
  waitFor,
  within,
  fireEvent,
  cleanup,
} from "@testing-library/react";
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";

// Mock the api module BEFORE the view imports it. Each test wires the
// fetchWorldviews implementation through `apiMock` below. We import the
// real CRUD helpers as no-ops so the WorldviewsView component can still
// reference them without throwing.
vi.mock("./api", () => ({
  fetchWorldviews: vi.fn(),
  invalidateWorldviewsCache: vi.fn(),
  createWorldview: vi.fn(),
  updateWorldview: vi.fn(),
  deleteWorldview: vi.fn(),
  patchWorldviewCriteria: vi.fn(),
  fetchInstrumentCatalog: vi.fn(),
  fetchWorldviewInstrumentMetrics: vi.fn(),
}));

// Pull the mocked module AFTER vi.mock has been registered so the spies
// share identity with the ones the component will import.
import * as api from "./api"; // eslint-disable-line import/first

// ── Fixtures ────────────────────────────────────────────────────────────────
const WV_ONE = {
  id: "crypto-17-1d",
  name: "crypto-17-1d",
  active: true,
  universe: [
    "okx_perp:BTC-USDT-SWAP",
    "okx_perp:ETH-USDT-SWAP",
    "okx_perp:SOL-USDT-SWAP",
  ],
  horizon: "1d",
  benchmark: "equal-weight",
  fee_taker_bps: 8,
  fee_maker_bps: 2,
  alphas: 32,
  live: 4,
  prediction_universes: [],
};

const WV_TWO = {
  id: "crypto-2-universe-4h",
  name: "crypto-2-universe-4h",
  active: false,
  universe: ["okx_perp:BTC-USDT-SWAP", "okx_perp:ETH-USDT-SWAP"],
  horizon: "4h",
  benchmark: "equal-weight",
  fee_taker_bps: 8,
  fee_maker_bps: 2,
  alphas: 8,
  live: 0,
  prediction_universes: [],
};

const WV_PREDICTION = {
  id: "prediction",
  name: "prediction",
  universe: [],
  horizon: "1h",
  benchmark: "equal-weight",
  fee_taker_bps: 8,
  fee_maker_bps: 2,
  alphas: 6,
  live: 0,
  prediction_universes: [
    {
      underlying: "BTC",
      contract_subtype: "threshold_below",
      max_contracts: 20,
    },
  ],
};

const ALL_WVS = [WV_ONE, WV_TWO, WV_PREDICTION];

// Canonical instrument catalog served by GET /api/instrument-catalog. The
// worldview form's universe / reference_instruments pickers are driven by this.
const CATALOG = {
  instruments: [
    {
      instrument_id: "AAPL",
      asset_class: "us_equity",
      frequencies: [{ frequency: "1d", start: "2020-01-01", end: null }],
    },
    {
      instrument_id: "MSFT",
      asset_class: "us_equity",
      frequencies: [{ frequency: "1d", start: "2020-01-01", end: null }],
    },
    {
      instrument_id: "BTC",
      asset_class: "crypto_perp",
      frequencies: [{ frequency: "1h", start: "2019-01-01", end: null }],
    },
    {
      instrument_id: "ETH",
      asset_class: "crypto_perp",
      frequencies: [{ frequency: "1h", start: "2019-01-01", end: null }],
    },
  ],
};

// ── Helpers ─────────────────────────────────────────────────────────────────
function mockApiList(list = ALL_WVS) {
  api.fetchWorldviews.mockResolvedValue(list);
  return api.fetchWorldviews;
}

// Click the catalog picker checkbox whose label starts with `symbol`, scoped to
// the given picker testid so the two pickers (which list the same catalog) do
// not collide. Waits for the async catalog fetch to paint the row first.
async function pickInstrument(pickerTestId, symbol) {
  const picker = screen.getByTestId(pickerTestId);
  const label = await waitFor(() => {
    const labelText = within(picker).getByText((t) =>
      t.startsWith(`${symbol} `)
    );
    return labelText.closest("label");
  });
  fireEvent.click(label);
}

function mockApiError(message = "boom") {
  api.fetchWorldviews.mockRejectedValue(new Error(message));
  return api.fetchWorldviews;
}

function mockApiPending() {
  api.fetchWorldviews.mockReturnValue(new Promise(() => {}));
  return api.fetchWorldviews;
}

async function loadView() {
  const mod = await import("./WorldviewsView.jsx");
  return mod.default;
}

// Readiness gate: wait for the card grid to paint before asserting on it.
//
// Deliberately a cheap CSS-selector poll. `getByRole("heading", { name })`
// recomputes accessible names across the entire rendered tree on every 50ms
// waitFor tick, which is measurably slow against a component the size of
// WorldviewsView. The heading role/level contract is still asserted — once,
// after the gate, in the layout test below — rather than 100x inside a poll.
async function waitForCards() {
  await waitFor(() =>
    expect(document.querySelector(".wv-grid .wv-card-title")).not.toBeNull()
  );
}

beforeEach(() => {
  // Reset mock call history between tests so spy assertions don't bleed.
  api.fetchWorldviews.mockReset();
  api.invalidateWorldviewsCache.mockReset();
  api.createWorldview.mockReset();
  api.updateWorldview.mockReset();
  api.deleteWorldview.mockReset();
  api.patchWorldviewCriteria.mockReset();
  api.patchWorldviewCriteria.mockResolvedValue({ criteria: {}, diff: { changed: [] } });
  api.fetchInstrumentCatalog.mockReset();
  api.fetchInstrumentCatalog.mockResolvedValue(CATALOG);
  api.fetchWorldviewInstrumentMetrics.mockReset();
  api.fetchWorldviewInstrumentMetrics.mockResolvedValue({
    instruments: [],
    available: false,
  });
});

afterEach(() => {
  cleanup();
});

// ═════════════════════════════════════════════════════════════════════════════
// AC1: Layout matches the design reference (3-card grid + wv-detail panel)
// ═════════════════════════════════════════════════════════════════════════════
describe("WorldviewsView — layout structure", () => {
  it("renders a header with title 'Worldviews' and a create action", async () => {
    mockApiList();
    const View = await loadView();
    render(<View />);
    await waitForCards();
    // Card titles must be real level-3 headings, not styled divs. Asserted
    // once here rather than inside every test's readiness poll — see
    // waitForCards above.
    expect(
      screen.getByRole("heading", { level: 3, name: WV_ONE.name })
    ).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: /worldviews/i })
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "+ New worldview" })
    ).toBeInTheDocument();
  });

  it("renders one wv-card per worldview returned by the API", async () => {
    mockApiList();
    const View = await loadView();
    const { container } = render(<View />);
    await waitForCards();
    const cards = container.querySelectorAll(".wv-grid .wv-card");
    expect(cards.length).toBe(ALL_WVS.length);
  });

  it("renders worldview cards as accessible selectable buttons", async () => {
    mockApiList();
    const View = await loadView();
    render(<View />);
    await waitForCards();
    expect(
      screen.getByRole("button", { name: `Select worldview ${WV_TWO.name}` })
    ).toHaveAttribute("aria-pressed", "false");
  });

  it("each card surfaces the worldview id, name, horizon, alphas, and live stats", async () => {
    mockApiList();
    const View = await loadView();
    const { container } = render(<View />);
    await waitForCards();
    const cards = container.querySelectorAll(".wv-grid .wv-card");
    const firstCard = cards[0];
    expect(firstCard.textContent).toContain(WV_ONE.id);
    expect(firstCard.textContent).toContain(WV_ONE.name);
    expect(firstCard.textContent).toContain(WV_ONE.horizon);
    expect(firstCard.textContent).toContain(String(WV_ONE.alphas));
    expect(firstCard.textContent).toContain(String(WV_ONE.live));
  });

  it("renders an 'active' chip on the active worldview card only", async () => {
    mockApiList();
    const View = await loadView();
    const { container } = render(<View />);
    await waitForCards();
    const activeChips = container.querySelectorAll(".chip.accent");
    // One active worldview in fixture → exactly one active chip.
    expect(activeChips.length).toBe(1);
    // The chip must live inside the active worldview's card.
    const cards = container.querySelectorAll(".wv-grid .wv-card");
    const activeCardChips = cards[0].querySelectorAll(".chip.accent");
    expect(activeCardChips.length).toBe(1);
  });

  it("renders a detail panel with Configuration and Universe cards", async () => {
    mockApiList();
    const View = await loadView();
    const { container } = render(<View />);
    await waitForCards();
    const detail = container.querySelector(".wv-detail");
    expect(detail).not.toBeNull();
    // The detail panel must surface a Configuration and a Universe card.
    // We scope to the detail panel so the "Universe" label inside the edit
    // form (when open) doesn't collide with the section heading.
    const headings = detail.querySelectorAll("h4.card-title");
    const headingText = Array.from(headings).map((h) => h.textContent);
    expect(headingText).toContain("Configuration");
    expect(headingText).toContain("Universe");
  });

  it("configuration card shows horizon, benchmark, fee taker, fee maker from API data", async () => {
    mockApiList();
    const View = await loadView();
    const { container } = render(<View />);
    await waitForCards();
    const config = container.querySelector(".wv-config");
    expect(config).not.toBeNull();
    expect(config.textContent).toContain(WV_ONE.horizon);
    expect(config.textContent).toContain(WV_ONE.benchmark);
    // Fees rendered as "<n> bps" — assert both numbers appear.
    expect(config.textContent).toContain(String(WV_ONE.fee_taker_bps));
    expect(config.textContent).toContain(String(WV_ONE.fee_maker_bps));
  });

  it("universe card renders one tag per instrument from API data", async () => {
    mockApiList();
    const View = await loadView();
    const { container } = render(<View />);
    await waitForCards();
    const universe = container.querySelector(".wv-universe");
    expect(universe).not.toBeNull();
    const tags = universe.querySelectorAll(".tag");
    expect(tags.length).toBe(WV_ONE.universe.length);
    for (let i = 0; i < tags.length; i += 1) {
      expect(tags[i].textContent).toBe(WV_ONE.universe[i]);
    }
  });

  it("clicking a different card updates the detail panel to that worldview", async () => {
    mockApiList();
    const View = await loadView();
    const { container } = render(<View />);
    await waitForCards();
    const cards = container.querySelectorAll(".wv-grid .wv-card");
    fireEvent.click(cards[1]);
    // Detail panel updates: the second worldview's universe tags must show.
    await waitFor(() => {
      const universe = container.querySelector(".wv-universe");
      const tags = universe ? universe.querySelectorAll(".tag") : [];
      expect(tags.length).toBe(WV_TWO.universe.length);
    });
  });
});

// ═════════════════════════════════════════════════════════════════════════════
// AC2: All data from real API endpoints — no hardcoded arrays / objects
// ═════════════════════════════════════════════════════════════════════════════
describe("WorldviewsView — real data only", () => {
  it("calls fetchWorldviews via the real api module", async () => {
    const spy = mockApiList();
    const View = await loadView();
    render(<View />);
    await waitFor(() => expect(spy).toHaveBeenCalled());
  });

  it("renders zero cards when the API returns an empty list", async () => {
    mockApiList([]);
    const View = await loadView();
    const { container } = render(<View />);
    // Wait for the loading state to clear by waiting for the empty CTA.
    await waitFor(() =>
      expect(screen.getByText(/no worldviews yet/i)).toBeInTheDocument()
    );
    const grid = container.querySelector(".wv-grid");
    if (grid !== null) {
      const cards = grid.querySelectorAll(".wv-card");
      expect(cards.length).toBe(0);
    }
  });

  it("source contains no hardcoded worldview fixture strings", async () => {
    // Read the WorldviewsView source directly and assert design-ref demo
    // data strings (id="crypto-17-1d", "okx_perp:AAVE-USDT-SWAP", etc.)
    // are NOT inlined anywhere in the component. Real data must come from
    // the API.
    const fs = await import("node:fs");
    const path = await import("node:path");
    const file = path.resolve(
      __dirname,
      "WorldviewsView.jsx"
    );
    const src = fs.readFileSync(file, "utf8");
    // These are demo-data leaks that would betray a copy-paste from data.jsx.
    expect(src).not.toMatch(/okx_perp:AAVE-USDT-SWAP/);
    expect(src).not.toMatch(/crypto-17-1d/);
    expect(src).not.toMatch(/crypto-2-universe-4h/);
    expect(src).not.toMatch(/window\.WV_DATA/);
  });
});

// ═════════════════════════════════════════════════════════════════════════════
// AC3: Loading, error, empty states
// ═════════════════════════════════════════════════════════════════════════════
describe("WorldviewsView — loading / error / empty states", () => {
  it("renders LoadingState while the fetch is in-flight", async () => {
    mockApiPending();
    const View = await loadView();
    render(<View />);
    // LoadingState exposes role=status with aria-label=loading.
    const loaders = screen.getAllByRole("status");
    expect(loaders.length).toBeGreaterThan(0);
    expect(
      loaders.some((el) => el.getAttribute("aria-label") === "loading")
    ).toBe(true);
  });

  it("renders ErrorState when the API rejects", async () => {
    mockApiError("worldviews unreachable");
    const View = await loadView();
    render(<View />);
    await waitFor(() =>
      expect(screen.getByRole("alert")).toBeInTheDocument()
    );
    expect(screen.getByText(/worldviews unreachable/i)).toBeInTheDocument();
    // ErrorState exposes a Retry button when onRetry is wired.
    expect(
      screen.getByRole("button", { name: /retry/i })
    ).toBeInTheDocument();
  });

  it("renders EmptyState with a Create worldview action when the list is empty", async () => {
    mockApiList([]);
    const View = await loadView();
    render(<View />);
    await waitFor(() =>
      expect(screen.getByText(/no worldviews yet/i)).toBeInTheDocument()
    );
    expect(
      screen.getByRole("button", { name: /create worldview/i })
    ).toBeInTheDocument();
  });
});

// ═════════════════════════════════════════════════════════════════════════════
// Spec 014: UI CRUD — create / edit / delete happy paths + delete confirmation
// ═════════════════════════════════════════════════════════════════════════════
describe("WorldviewsView — UI CRUD (spec 014)", () => {
  it("empty state 'Create worldview' opens the create form", async () => {
    mockApiList([]);
    const View = await loadView();
    render(<View />);
    await waitFor(() =>
      expect(screen.getByText(/no worldviews yet/i)).toBeInTheDocument()
    );
    fireEvent.click(screen.getByRole("button", { name: /create worldview/i }));
    expect(
      screen.getByRole("form", { name: "New worldview" })
    ).toBeInTheDocument();
    // Create mode starts from an empty name.
    expect(screen.getByLabelText("Name").value).toBe("");
  });

  it("creates a worldview via createWorldview and refreshes the list", async () => {
    mockApiList();
    api.createWorldview.mockResolvedValue({});
    const View = await loadView();
    render(<View />);
    await waitForCards();
    fireEvent.click(screen.getByRole("button", { name: "+ New worldview" }));
    fireEvent.change(screen.getByLabelText("Name"), {
      target: { value: "ui-created-wv" },
    });
    await pickInstrument("universe-picker", "BTC");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.createWorldview).toHaveBeenCalledTimes(1));
    expect(api.createWorldview).toHaveBeenCalledWith(
      expect.objectContaining({ name: "ui-created-wv", universe: ["BTC"] })
    );
    // The form closes and the list reloads after the save.
    await waitFor(() => expect(api.fetchWorldviews).toHaveBeenCalledTimes(2));
    expect(
      screen.queryByRole("form", { name: "New worldview" })
    ).toBeNull();
  });

  it("edits the selected worldview with prefilled values via updateWorldview", async () => {
    mockApiList();
    api.updateWorldview.mockResolvedValue({});
    const View = await loadView();
    render(<View />);
    await waitForCards();
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    const form = screen.getByRole("form", { name: `Edit ${WV_ONE.name}` });
    const nameInput = within(form).getByLabelText("Name");
    expect(nameInput.value).toBe(WV_ONE.name);
    fireEvent.change(nameInput, { target: { value: "renamed-wv" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.updateWorldview).toHaveBeenCalledTimes(1));
    expect(api.updateWorldview).toHaveBeenCalledWith(
      WV_ONE.id,
      expect.objectContaining({ name: "renamed-wv" })
    );
    await waitFor(() => expect(api.fetchWorldviews).toHaveBeenCalledTimes(2));
  });

  it("asks for confirmation before deleting, then calls deleteWorldview", async () => {
    mockApiList();
    api.deleteWorldview.mockResolvedValue({});
    const View = await loadView();
    render(<View />);
    await waitForCards();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    const dialog = screen.getByRole("dialog");
    expect(
      within(dialog).getByText(`Delete worldview ${WV_ONE.id}?`)
    ).toBeInTheDocument();
    // Nothing is deleted until the confirm button is clicked.
    expect(api.deleteWorldview).not.toHaveBeenCalled();
    fireEvent.click(
      within(dialog).getByRole("button", { name: "Delete worldview" })
    );
    await waitFor(() =>
      expect(api.deleteWorldview).toHaveBeenCalledWith(WV_ONE.id)
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(api.fetchWorldviews).toHaveBeenCalledTimes(2));
  });

  it("cancelling the delete dialog leaves the worldview intact", async () => {
    mockApiList();
    const View = await loadView();
    render(<View />);
    await waitForCards();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(api.deleteWorldview).not.toHaveBeenCalled();
  });
});

// ═════════════════════════════════════════════════════════════════════════════
// Spec 015: interactive cards + instrument metrics (no synthetic numbers)
// ═════════════════════════════════════════════════════════════════════════════
describe("WorldviewsView — interactive metrics (spec 015)", () => {
  it("worldview cards are keyboard-activatable buttons with hover/focus classes", async () => {
    mockApiList();
    const View = await loadView();
    render(<View />);
    await waitForCards();
    const card = screen.getByRole("button", {
      name: `Select worldview ${WV_ONE.name}`,
    });
    expect(card).toHaveClass("wv-card");
    expect(card.getAttribute("type")).toBe("button");
    expect(card).toHaveAttribute("aria-pressed", "true");
  });

  it("renders an explicit empty state when the metrics feed is unavailable", async () => {
    mockApiList();
    const View = await loadView();
    render(<View />);
    await waitForCards();
    const panel = await screen.findByTestId("wv-instrument-metrics");
    expect(panel.textContent).toMatch(/not available/i);
    expect(panel.textContent).toMatch(/no synthetic/i);
    expect(panel.querySelector("table")).toBeNull();
  });

  it("renders price, % change, and MACD/KDJ/RSI when the feed returns them", async () => {
    mockApiList();
    api.fetchWorldviewInstrumentMetrics.mockResolvedValue({
      available: true,
      instruments: [
        {
          instrument_id: "okx_perp:BTC-USDT-SWAP",
          price: 65000.5,
          pct_change: 1.25,
          macd: 12.4,
          kdj: 62.1,
          rsi: 55.8,
        },
      ],
    });
    const View = await loadView();
    render(<View />);
    await waitForCards();
    const panel = await screen.findByTestId("wv-instrument-metrics");
    await waitFor(() => {
      expect(panel.textContent).toContain("okx_perp:BTC-USDT-SWAP");
    });
    expect(panel.textContent).toContain("65000.50");
    expect(panel.textContent).toContain("1.25");
    expect(panel.textContent).toContain("12.40");
    expect(panel.textContent).toContain("62.10");
    expect(panel.textContent).toContain("55.80");
    expect(panel.textContent).toContain("MACD");
    expect(panel.textContent).toContain("KDJ");
    expect(panel.textContent).toContain("RSI");
  });

  it("clicking an instrument drills into Alpha Pool with worldview + instrument params", async () => {
    mockApiList();
    const assign = vi.fn();
    vi.stubGlobal("location", { assign });
    const View = await loadView();
    render(<View />);
    await waitForCards();
    fireEvent.click(
      screen.getByRole("button", {
        name: "Open okx_perp:BTC-USDT-SWAP in Alpha Pool",
      })
    );
    expect(assign).toHaveBeenCalledWith(
      "/alpha-pool?worldview_id=crypto-17-1d&instrument=okx_perp%3ABTC-USDT-SWAP"
    );
    vi.unstubAllGlobals();
  });

  it("clicking a metrics row drills into the same instrument surface", async () => {
    mockApiList();
    api.fetchWorldviewInstrumentMetrics.mockResolvedValue({
      available: true,
      instruments: [
        {
          instrument_id: "okx_perp:ETH-USDT-SWAP",
          price: 3200,
          pct_change: -0.4,
          macd: null,
          kdj: null,
          rsi: 41,
        },
      ],
    });
    const assign = vi.fn();
    vi.stubGlobal("location", { assign });
    const View = await loadView();
    render(<View />);
    await waitForCards();
    const panel = await screen.findByTestId("wv-instrument-metrics");
    await waitFor(() => {
      expect(panel.textContent).toContain("okx_perp:ETH-USDT-SWAP");
    });
    fireEvent.click(within(panel).getByText("okx_perp:ETH-USDT-SWAP"));
    expect(assign).toHaveBeenCalledWith(
      "/alpha-pool?worldview_id=crypto-17-1d&instrument=okx_perp%3AETH-USDT-SWAP"
    );
    vi.unstubAllGlobals();
  });
});
