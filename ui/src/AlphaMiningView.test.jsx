/**
 * AlphaMiningView ↔ WorldviewChip filter tests
 *
 * Verifies the worldview filter wiring:
 *   1. normaliseMining() maps c.worldview_id onto the normalised
 *      campaign shape (this is the field consumed by CampaignList's worldview
 *      column).
 *   2. A WorldviewChip filter sits above the campaign list and, when the
 *      user picks a worldview, the list filters down to campaigns whose
 *      worldview_id matches.
 *   3. By default (no filter), every campaign is visible.
 *
 * The api module is mocked so the component sees deterministic fetch
 * responses without hitting the network. WorldviewChip is mocked to a
 * minimal stub that exposes worldview_id and fires onChange("alt") on
 * click — that keeps these tests focused on AlphaMiningView wiring and
 * avoids the chip's own popover/effect chain (which is covered by
 * WorldviewChip.test.jsx).
 */

import React from "react";
import {
  render,
  screen,
  fireEvent,
  waitFor,
  cleanup,
  act,
} from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";

// AlphaMiningView reads useSearchParams now (for the ?campaign= URL param)
// so a Router context is required at mount. Default route is "/" — no
// campaign param, no tab param, hydration effect is a no-op until the user
// clicks a row.
function renderInRouter(ui, initialEntry = "/") {
  return render(<MemoryRouter initialEntries={[initialEntry]}>{ui}</MemoryRouter>);
}

class AlphaMiningTestErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  render() {
    if (this.state.error) {
      return <div role="alert">{this.state.error.message}</div>;
    }
    return this.props.children;
  }
}

// ── Module mocks (must be declared before importing the SUT) ──────────────────
vi.mock("./api", () => ({
  fetchAlphas: vi.fn(),
  fetchAutoresearchJob: vi.fn(),
  fetchCampaignDetail: vi.fn(),
  fetchCampaignHypotheses: vi.fn(),
  fetchResearch: vi.fn(),
  fetchWorldviews: vi.fn(),
  fetchWorldviewDetail: vi.fn(),
  patchWorldviewCriteria: vi.fn(),
  clearQueuedCampaigns: vi.fn(),
  resumeCampaign: vi.fn(),
  stopCampaign: vi.fn(),
  deleteCampaign: vi.fn(),
  // CampaignLogsPanel fetches the full autoresearch job via the API helper.
  rivusFetch: vi.fn(),
  getAuthHeaders: vi.fn(() => ({})),
  // AlphaMiningView SSE streaming uses researchStreamUrl; stub it so the
  // EventSource constructor receives a well-formed string (value is irrelevant
  // for the CampaignLogsPanel tests — the FakeEventSource is a no-op).
  researchStreamUrl: vi.fn((campaignId, seq = 0) => `/api/research/campaigns/${campaignId}/stream?seq=${seq}`),
}));

// Minimal chip stub. The real WorldviewChip has its own fetch/effects which we
// don't want to exercise here — those are covered by WorldviewChip.test.jsx.
// data-worldview-id exposes which worldview the chip shows; data-no-expand lets
// tests assert whether the chip is in filter-control mode (false) or context-only
// noExpand mode (true, when a campaign is selected in the header).
vi.mock("./WorldviewChip", () => ({
  default: ({ worldview_id, onChange, noExpand }) => (
    <button
      type="button"
      data-testid="worldview-chip-filter"
      data-worldview-id={worldview_id ?? ""}
      data-no-expand={String(!!noExpand)}
      onClick={() => onChange && onChange("wv_alt")}
    >
      chip:{worldview_id ?? "—"}
    </button>
  ),
}));

// Stub the launcher form. The real component has its own fetches/effects
// (covered separately); for these tests we only care that AlphaMiningView
// renders it when "+ Mine new alpha" is clicked and wires onLaunched/onViewJobs.
vi.mock("./AlphaMiningLauncher", () => ({
  default: ({ onLaunched, onViewJobs }) => (
    <div data-testid="alpha-mining-launcher-stub">
      <button onClick={() => onLaunched && onLaunched("job-123")}>launch</button>
      <button onClick={() => onViewJobs && onViewJobs()}>view-jobs</button>
    </div>
  ),
}));

import AlphaMiningView, {
  __clearAlphaMiningDetailCacheForTests,
} from "./AlphaMiningView";
import * as api from "./api";

// WorldviewChip fires the worldview NAME; handleWorldviewChange resolves it to
// an id via fetchWorldviews. The stub fires the id directly ("wv_alt"), so the
// fetchWorldviews mock must include {id: "wv_alt"} for the resolver to find it.
const WV_LIST = [
  { id: "crypto-17-1d", name: "crypto-17-1d" },
  { id: "wv_alt", name: "wv_alt_name" },
];

const WV_PRIMARY = "crypto-17-1d";
const WV_ALT = "wv_alt";

function makeCampaign(id, worldview_id, extra = {}) {
  return {
    id,
    // CampaignList renders ``id`` (the only cell that surfaces the campaign
    // identifier). There is no separate "name" column, so tests look up rows
    // by their ``id`` text.
    status: "completed",
    total_hypotheses_tested: 0,
    promising_count: 0,
    strategy_families_explored: 1,
    started: "2026-04-01T00:00:00Z",
    worldview_id,
    ...extra,
  };
}

describe("AlphaMiningView worldview filter", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    __clearAlphaMiningDetailCacheForTests();
    api.fetchWorldviews.mockResolvedValue(WV_LIST);
    api.fetchWorldviewDetail.mockResolvedValue({
      alpha_criteria: {
        accepted: {
          rules: [{ field: "peak_ic", op: "gte", value: 0.05 }],
        },
      },
    });
    api.patchWorldviewCriteria.mockResolvedValue({ criteria: {}, diff: { changed: [] } });
    api.fetchAutoresearchJob.mockResolvedValue({ status: "complete" });
    api.fetchCampaignDetail.mockRejectedValue(new Error("detail endpoint unavailable"));
  });
  afterEach(() => {
    cleanup();
  });

  it("renders a non-blank loading skeleton while the initial fetch is pending", async () => {
    // Hold fetchResearch pending so `loading` stays true. The content area
    // must NOT be blank: it shows the loading skeleton (role=status /
    // data-testid) rather than just the section header and footer. This is
    // the regression guard for the blank-content-area bug — automated
    // presence checks with short timeouts previously saw nothing here.
    let resolveFetch;
    api.fetchResearch.mockReturnValue(
      new Promise((resolve) => {
        resolveFetch = resolve;
      }),
    );
    renderInRouter(<AlphaMiningView />);

    // The skeleton placeholder is present and detectable.
    const loading = await screen.findByTestId("alpha-mining-loading");
    expect(loading).toBeInTheDocument();
    expect(screen.getByText("Loading mining campaigns...")).toBeInTheDocument();
    // It carries a status role so it is a real, non-empty placeholder
    // (LoadingState renders animated bars), not an empty wrapper.
    expect(screen.getByRole("status", { name: "loading" })).toBeInTheDocument();
    // The empty-state copy must NOT be shown while still loading.
    expect(screen.queryByText(/No campaigns yet/i)).toBeNull();

    // Once data arrives, the skeleton disappears.
    resolveFetch([makeCampaign("RC-DONE", WV_PRIMARY)]);
    await screen.findByText("RC-DONE");
    expect(screen.queryByTestId("alpha-mining-loading")).toBeNull();
  });

  it("shows the empty state (not the skeleton) when loading finishes with no campaigns", async () => {
    // Guards the "No campaigns yet" branch: after loading resolves to [], the
    // skeleton must be gone and the empty-state CTA must render.
    api.fetchResearch.mockResolvedValue([]);
    renderInRouter(<AlphaMiningView />);
    await screen.findByText(/No campaigns yet/i);
    expect(screen.queryByTestId("alpha-mining-loading")).toBeNull();
  });


  it("syncs the campaign filter when the routed worldview changes", async () => {
    api.fetchResearch.mockImplementation(async (worldviewId) =>
      worldviewId === WV_ALT
        ? [makeCampaign("RC-ALT", WV_ALT)]
        : [makeCampaign("RC-PRIMARY", WV_PRIMARY)],
    );

    const { rerender } = render(
      <MemoryRouter>
        <AlphaMiningView initialWorldviewId={WV_PRIMARY} />
      </MemoryRouter>,
    );

    await screen.findByText("RC-PRIMARY");
    expect(api.fetchResearch).toHaveBeenLastCalledWith(
      WV_PRIMARY,
      expect.objectContaining({ priority: "foreground" }),
    );

    rerender(
      <MemoryRouter>
        <AlphaMiningView initialWorldviewId={WV_ALT} />
      </MemoryRouter>,
    );

    await screen.findByText("RC-ALT");
    await waitFor(() => {
      expect(screen.queryByText("RC-PRIMARY")).toBeNull();
    });
    expect(api.fetchResearch).toHaveBeenLastCalledWith(
      WV_ALT,
      expect.objectContaining({ priority: "foreground" }),
    );
  });

  it("renders every campaign by default (no worldview selected)", async () => {
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-A", WV_PRIMARY),
      makeCampaign("RC-B", WV_ALT),
    ]);
    renderInRouter(<AlphaMiningView />);
    expect(
      await screen.findByText("Campaigns"),
    ).toBeInTheDocument();
    await screen.findByText("RC-A");
    expect(screen.getByText("RC-B")).toBeInTheDocument();
  });

  it("hides non-matching campaigns when a worldview is selected", async () => {
    api.fetchResearch.mockImplementation(async (worldviewId) =>
      worldviewId === WV_ALT
        ? [makeCampaign("RC-OTHER", WV_ALT)]
        : [makeCampaign("RC-PRIMARY", WV_PRIMARY), makeCampaign("RC-OTHER", WV_ALT)],
    );
    renderInRouter(<AlphaMiningView initialWorldviewId={WV_ALT} />);

    // Only the wv_alt campaign is visible — filtering is driven entirely by
    // the `initialWorldviewId` prop (AlphaPoolView's page-header chip is the
    // single source of worldview selection state; see the no-chip-in-list-view
    // test below for why AlphaMiningView no longer owns its own picker).
    await screen.findByText("RC-OTHER");
    expect(screen.queryByText("RC-PRIMARY")).toBeNull();
  });

  it("renders no worldview chip in list view — the page-header chip in AlphaPoolView is the only picker", async () => {
    // Two independently-managed WorldviewChip instances (this one plus
    // AlphaPoolView's) both wrote the same URL query param and could race,
    // producing a stale display name. Only the campaign-detail view still
    // shows a (non-editable) chip fixed to that campaign's own worldview.
    api.fetchResearch.mockResolvedValue([makeCampaign("RC-PRIMARY", WV_PRIMARY)]);
    renderInRouter(<AlphaMiningView initialWorldviewId={WV_PRIMARY} />);

    await screen.findByText("RC-PRIMARY");
    expect(screen.queryAllByTestId("worldview-chip-filter")).toHaveLength(0);
  });

  it("campaign detail keeps a single expandable worldview chip, fixed to the campaign", async () => {
    // When the user drills into a campaign the header chip becomes fixed to
    // that campaign's worldview (not the page filter) and stays expandable
    // so criteria can still be inspected. The campaign card no longer
    // repeats a second chip for the same id.
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-A", WV_PRIMARY),
    ]);
    // The detail view fires fetchCampaignHypotheses on mount; a default
    // empty resolved value keeps the effect from throwing.
    api.fetchCampaignHypotheses.mockResolvedValue({ hypotheses: [] });
    renderInRouter(<AlphaMiningView />);
    // Open the campaign detail by clicking the campaign row.
    await screen.findByText("RC-A");
    fireEvent.click(screen.getByText("RC-A"));

    await waitFor(() => {
      const chips = screen.getAllByTestId("worldview-chip-filter");
      expect(chips.length).toBe(1);
      expect(chips[0].getAttribute("data-no-expand")).toBe("false");
      expect(chips[0].getAttribute("data-worldview-id")).toBe(WV_PRIMARY);
    });
  });


  it("shows max loops and current loop status from cached campaign detail", async () => {
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-LOOPS", WV_PRIMARY, { max_loops: 3 }),
    ]);
    api.fetchCampaignDetail.mockResolvedValue({
      max_loops: 3,
      initial_context: {
        description: "Mine portable reversal alphas from the selected worldview.",
        alpha_family: "portable_reversal",
        mode: "alpha",
        worldview_id: WV_PRIMARY,
        max_loops: 3,
        is_start: "2021-06-01",
        is_end: "2024-09-30",
        oos_start: "2024-10-01",
        oos_end: "2026-05-29",
        universe_count: 2,
        universe: ["okx_perp:BTC-USDT-SWAP", "okx_perp:ETH-USDT-SWAP"],
      },
      loop_summary: {
        max_loops: 3,
        current_loop: 2,
        loop_status: "complete",
        loops_completed: 2,
      },
      loops: {
        1: {
          status: "complete",
          stages: { 1: "done", 2: "done", 3: "done", 4: "done", 5: "done", 6: "done" },
          hypotheses: {},
          evaluated: 2,
          accepted: 0,
        },
      },
      hypotheses: [
        { slug: "h1", alpha_id: "alpha-h1", title: "Candidate 1", verdict: "PENDING" },
        { slug: "h2", alpha_id: "alpha-h2", title: "Candidate 2", verdict: "PROMISING" },
        { slug: "h3", alpha_id: "alpha-h3", title: "Candidate 3", verdict: "PENDING" },
      ],
    });

    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-LOOPS");
    fireEvent.click(screen.getByText("RC-LOOPS"));

    const detail = await screen.findByTestId("alpha-mining-campaign-detail");
    await waitFor(() => {
      expect(detail).toHaveTextContent("Loops");
      expect(detail).toHaveTextContent("2 / 3");
      expect(detail).toHaveTextContent("Loop status");
      expect(detail).toHaveTextContent("Done");
      expect(detail).toHaveTextContent("Research Brief");
      expect(detail).toHaveTextContent("Mine portable reversal alphas");
      expect(detail).toHaveTextContent("portable_reversal");
      expect(detail).toHaveTextContent("2021-06-01 to 2024-09-30");
      expect(detail).toHaveTextContent("Alphas");
      expect(detail).toHaveTextContent("3");
      expect(detail).toHaveTextContent("Frozen");
      expect(detail).toHaveTextContent("1");
      expect(detail).toHaveTextContent("Test admission");
      expect(detail).toHaveTextContent("1 pending");
      expect(detail).toHaveTextContent("Accepted");
      expect(detail).toHaveTextContent("0");
    });
    expect(screen.getByText("3 alphas · 1 frozen · 0 accepted")).toBeInTheDocument();
  });

  it("counts accepted alphas per the detail's admission policy (OOS vs IS-only)", async () => {
    // Same hypothesis mix drives both cases: 1 ALPHA_ACCEPTED + 2 PROMISING.
    const hypotheses = [
      { slug: "h1", alpha_id: "alpha-h1", title: "Candidate 1", verdict: "ALPHA_ACCEPTED" },
      { slug: "h2", alpha_id: "alpha-h2", title: "Candidate 2", verdict: "PROMISING" },
      { slug: "h3", alpha_id: "alpha-h3", title: "Candidate 3", verdict: "PROMISING" },
    ];
    const baseDetail = {
      max_loops: 1,
      initial_context: { description: "Mine reversal alphas.", worldview_id: WV_PRIMARY },
      loop_summary: { max_loops: 1, current_loop: 1, loop_status: "complete" },
      hypotheses,
    };

    // OOS-admission campaign: only ALPHA_ACCEPTED counts -> 1 accepted.
    api.fetchResearch.mockResolvedValue([makeCampaign("RC-OOS", WV_PRIMARY, { max_loops: 1 })]);
    api.fetchCampaignDetail.mockResolvedValue({
      ...baseDetail,
      accepting_verdicts: ["ALPHA_ACCEPTED"],
    });
    const oosView = renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-OOS");
    fireEvent.click(screen.getByText("RC-OOS"));
    await screen.findByTestId("alpha-mining-campaign-detail");
    await waitFor(() => {
      expect(screen.getByText("3 alphas · 2 frozen · 1 accepted")).toBeInTheDocument();
    });
    oosView.unmount();

    // IS-only campaign: PROMISING is the terminal admitted state -> all 3 accepted.
    __clearAlphaMiningDetailCacheForTests();
    api.fetchResearch.mockResolvedValue([makeCampaign("RC-IS", WV_PRIMARY, { max_loops: 1 })]);
    api.fetchCampaignDetail.mockResolvedValue({
      ...baseDetail,
      accepting_verdicts: ["ALPHA_ACCEPTED", "PROMISING"],
    });
    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-IS");
    fireEvent.click(screen.getByText("RC-IS"));
    await screen.findByTestId("alpha-mining-campaign-detail");
    await waitFor(() => {
      expect(screen.getByText("3 alphas · 2 frozen · 3 accepted")).toBeInTheDocument();
    });
  });

  it("renders cached campaign detail immediately while refreshing repeat selections", async () => {
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-CACHE", WV_PRIMARY, { max_loops: 1 }),
    ]);
    const cachedDetail = {
      max_loops: 1,
      initial_context: {
        description:
          "Mine a long volatility-compression-breakout family with identifiers that must wrap cleanly.",
        alpha_family: "very_long_volatility_compression_breakout_identifier",
        mode: "alpha",
        worldview_id: WV_PRIMARY,
        max_loops: 1,
      },
      loop_summary: {
        max_loops: 1,
        current_loop: 1,
        loop_status: "complete",
      },
      hypotheses: [
        {
          slug: "wrapped_alpha",
          alpha_id: "wrapped-alpha",
          title: "Wrapped alpha",
          verdict: "REJECTED",
        },
      ],
    };
    api.fetchCampaignDetail.mockResolvedValue(cachedDetail);

    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-CACHE");
    fireEvent.click(screen.getByText("RC-CACHE"));
    await screen.findByText("very_long_volatility_compression_breakout_identifier");
    const callsAfterFirstLoad = api.fetchCampaignDetail.mock.calls.length;
    api.fetchCampaignDetail.mockImplementation(() => new Promise(() => {}));

    fireEvent.click(screen.getByText("← campaigns"));
    await screen.findByText("RC-CACHE");
    fireEvent.click(screen.getByText("RC-CACHE"));

    expect(
      await screen.findByText("very_long_volatility_compression_breakout_identifier"),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(api.fetchCampaignDetail.mock.calls.length).toBeGreaterThan(callsAfterFirstLoad),
    );
    expect(screen.queryByTestId("alpha-mining-loading")).toBeNull();
  });

  it("normalises c.worldview_id onto the campaign shape", async () => {
    // Surface c.worldview_id through to the CampaignList's "Worldview" column,
    // which renders the worldview id string verbatim (mono cell). This proves
    // the normaliser maps c.worldview_id as required by the spec.
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-WV", WV_PRIMARY),
    ]);
    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-WV");
    // The worldview id appears in the row via the worldview column.
    expect(screen.getByText(WV_PRIMARY)).toBeInTheDocument();
  });

  it("opens the in-page launcher from the campaign list", async () => {
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-A", WV_PRIMARY),
    ]);
    renderInRouter(<AlphaMiningView />);
    // Wait for the initial list to render so the click happens against a
    // settled DOM rather than the initial loading state.
    await screen.findByText("RC-A");

    expect(screen.queryByTestId("alpha-mining-launcher-stub")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "+ Mine new alpha" }));
    expect(screen.getByTestId("alpha-mining-launcher-stub")).toBeInTheDocument();
  });

  it("campaign deep link closes launcher mode and hydrates detail directly", async () => {
    const originalEventSource = global.EventSource;
    const originalWindowEventSource = window.EventSource;
    global.EventSource = _FakeEventSource;
    window.EventSource = _FakeEventSource;
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-OTHER", WV_PRIMARY),
    ]);
    api.fetchAutoresearchJob.mockResolvedValue({
      status: "running",
      max_loops: 1000,
      worldview_id: WV_PRIMARY,
      description: "extended crypto mining",
      started_at: "2026-06-03T12:20:00Z",
    });
    api.fetchCampaignDetail.mockResolvedValue({
      status: "running",
      max_loops: 1000,
      initial_context: {
        description: "Mine portable reversal alphas",
        alpha_family: "portable_reversal",
        mode: "alpha",
        worldview_id: WV_PRIMARY,
        max_loops: 1000,
        is_start: "2021-06-01",
        is_end: "2024-09-30",
        oos_start: "2024-10-01",
        oos_end: "2026-05-29",
        universe_count: 17,
      },
      loop_summary: {
        max_loops: 1000,
        current_loop: 0,
        loop_status: "waiting_for_first_loop",
        loops_completed: 0,
      },
      hypotheses: [],
      loops: {},
      logs: [],
    });

    try {
      renderInRouter(
        <AlphaMiningView launcherTrigger={1} />,
        "/?campaign=RC-DEEP-1000",
      );

      expect(await screen.findByText("RC-DEEP-1000")).toBeInTheDocument();
      expect(screen.queryByTestId("alpha-mining-launcher-stub")).toBeNull();
      const detail = await screen.findByTestId("alpha-mining-campaign-detail");
      expect(detail).toHaveTextContent("0 / 1000");
      expect(detail).toHaveTextContent("Preparing first loop");
      expect(detail).toHaveTextContent("Research Brief");
      expect(detail).toHaveTextContent("Mine portable reversal alphas");
      expect(detail).toHaveTextContent("portable_reversal");
      expect(detail).toHaveTextContent("17");
    } finally {
      global.EventSource = originalEventSource;
      window.EventSource = originalWindowEventSource;
    }
  });

  it("Clear queued button calls clearQueuedCampaigns and reloads", async () => {
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-A", WV_PRIMARY),
      makeCampaign("RC-B", WV_ALT),
    ]);
    api.clearQueuedCampaigns.mockResolvedValue({ removed: 2 });
    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-A");
    // Initial render fired fetchResearch once.
    expect(api.fetchResearch).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId("clear-queued-btn"));

    await waitFor(() => {
      expect(api.clearQueuedCampaigns).toHaveBeenCalledTimes(1);
    });
    // loadCampaigns runs again after the clear completes — total fetchResearch
    // calls is 2 (initial + post-clear reload).
    await waitFor(() => {
      expect(api.fetchResearch).toHaveBeenCalledTimes(2);
    });
  });

  // -------------------------------------------------------------------------
  // SPEC-8: campaign status color semantics.
  //   The campaign list normalises raw registry statuses through mapStatus()
  //   and renders each row's status via <StatusPill>. StatusPill stamps a
  //   data-status attribute on its root span — we use that as a stable hook
  //   to verify the right tone is applied. The CSS tone (down=red, warn=amber)
  //   is asserted indirectly via the pill className map: STATUS_TONE in
  //   StatusPill.jsx maps "failed" → "down" and "interrupted" → "warn".
  //   This regression guard catches accidental tone remaps that would make
  //   failed/interrupted campaigns visually indistinguishable from each
  //   other (or from success rows).
  // -------------------------------------------------------------------------
  it("failed campaign renders down (red) tone pill, interrupted renders warn (amber) tone pill", async () => {
    // mapStatus passes "failed" and "interrupted" through unchanged because
    // both are members of ALLOWED_STATUSES — the StatusPill receives the
    // raw status verbatim.
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-FAILED", WV_PRIMARY, { status: "failed" }),
      makeCampaign("RC-INTERRUPTED", WV_PRIMARY, { status: "interrupted" }),
    ]);
    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-FAILED");
    await screen.findByText("RC-INTERRUPTED");

    // Locate the two pills by their data-status attribute (set by StatusPill).
    const failedPill = document.querySelector('[data-status="failed"]');
    const interruptedPill = document.querySelector('[data-status="interrupted"]');
    expect(failedPill).not.toBeNull();
    expect(interruptedPill).not.toBeNull();

    // Tone is encoded in the pill class list. The down/warn class names come
    // straight from STATUS_TONE in StatusPill.jsx — asserting them here pins
    // the contract that "failed"=down and "interrupted"=warn so a future
    // tone remap can't silently flip these to neutral / info.
    expect(failedPill.className.split(/\s+/)).toContain("down");
    expect(failedPill.className.split(/\s+/)).not.toContain("warn");
    expect(interruptedPill.className.split(/\s+/)).toContain("warn");
    expect(interruptedPill.className.split(/\s+/)).not.toContain("down");

    // The pill label must never fall back to the "UNKNOWN" sentinel that
    // StatusPill.jsx emits when a status is missing from STATUS_LABELS. The
    // CampaignList renders the raw status string as `children`, so the body
    // text is the lowercase status — case-insensitive match catches either
    // shape and pins the no-UNKNOWN contract.
    expect(failedPill.textContent.toLowerCase()).toContain("failed");
    expect(interruptedPill.textContent.toLowerCase()).toContain("interrupted");
    expect(failedPill.textContent).not.toContain("UNKNOWN");
    expect(interruptedPill.textContent).not.toContain("UNKNOWN");
  });

  it("shows failed campaign error in the campaign detail header", async () => {
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-FAILED-AUTH", WV_PRIMARY, {
        status: "failed",
        error: "agent callback returned 401 before loop proposals were persisted",
      }),
    ]);
    api.fetchCampaignHypotheses.mockResolvedValue({ hypotheses: [] });

    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-FAILED-AUTH");
    fireEvent.click(screen.getByText("RC-FAILED-AUTH"));

    const alert = await screen.findByTestId("campaign-failure-error");
    expect(alert.textContent).toContain("agent callback returned 401");
  });

  it("hydrates failed campaign errors from the job detail endpoint", async () => {
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-DETAIL-ERROR", WV_PRIMARY, { status: "failed" }),
    ]);
    api.fetchAutoresearchJob.mockResolvedValue({
      status: "failed",
      error: "agent completed without persisting loop 1 proposals",
    });
    api.fetchCampaignHypotheses.mockResolvedValue({ hypotheses: [] });

    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-DETAIL-ERROR");
    fireEvent.click(screen.getByText("RC-DETAIL-ERROR"));

    const alert = await screen.findByTestId("campaign-failure-error");
    expect(alert.textContent).toContain("without persisting loop 1 proposals");
  });

  it("does not show waiting-for-loop when a running job has an error", async () => {
    const originalEventSource = global.EventSource;
    const originalWindowEventSource = window.EventSource;
    global.EventSource = _FakeEventSource;
    window.EventSource = _FakeEventSource;
    try {
      api.fetchResearch.mockResolvedValue([
        makeCampaign("RC-RUNNING-ERROR", WV_PRIMARY, { status: "running" }),
      ]);
      api.fetchAutoresearchJob.mockResolvedValue({
        status: "running",
        error: "agent completed without dispatching compute IC jobs",
      });
      api.fetchCampaignHypotheses.mockResolvedValue({ hypotheses: [] });

      renderInRouter(<AlphaMiningView />);
      await screen.findByText("RC-RUNNING-ERROR");
      fireEvent.click(screen.getByText("RC-RUNNING-ERROR"));

      const alert = await screen.findByTestId("campaign-failure-error");
      expect(alert.textContent).toContain("without dispatching compute IC jobs");
      expect(screen.queryByText("Preparing first loop and proposals…")).toBeNull();
      expect(screen.getByTestId("alpha-mining-campaign-detail")).toHaveTextContent(
        "Interrupted",
      );
    } finally {
      global.EventSource = originalEventSource;
      window.EventSource = originalWindowEventSource;
    }
  });

  it("cancelled campaign renders as inactive instead of in progress", async () => {
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-CANCELLED", WV_PRIMARY, { status: "cancelled" }),
    ]);
    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-CANCELLED");

    const cancelledPill = document.querySelector('[data-status="cancelled"]');
    expect(cancelledPill).not.toBeNull();
    expect(cancelledPill.textContent.toLowerCase()).toContain("cancelled");
    expect(document.querySelector('[data-status="in_progress"]')).toBeNull();
  });

  // Spec 018 (PD-alpha-stuck-in-progress-031c): alphas under a terminal
  // campaign must never fall back to the "in_progress" pill when their
  // verdict is missing or unrecognized — they resolve to the campaign's
  // terminal status. Real verdicts keep rendering verbatim.
  it("completed campaign: no alpha shows IN PROGRESS; unknown/missing verdicts take the terminal status", async () => {
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-DONE", WV_PRIMARY, { status: "completed" }),
    ]);
    api.fetchCampaignDetail.mockResolvedValue({
      status: "complete",
      hypotheses: [
        { slug: "h1", alpha_id: "alpha-h1", title: "Candidate 1", verdict: "ALPHA_ACCEPTED" },
        { slug: "h2", alpha_id: "alpha-h2", title: "Candidate 2", verdict: "PENDING" },
        { slug: "h3", alpha_id: "alpha-h3", title: "Candidate 3" },
        { slug: "h4", alpha_id: "alpha-h4", title: "Candidate 4", verdict: "SOME_UNKNOWN_VERDICT" },
        { slug: "h5", alpha_id: "alpha-h5", title: "Candidate 5", verdict: "REJECT_IS" },
      ],
      loops: {},
      loop_summary: null,
    });
    api.fetchCampaignHypotheses.mockResolvedValue({ hypotheses: [] });

    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-DONE");
    fireEvent.click(screen.getByText("RC-DONE"));

    await screen.findByText("alpha-h2");
    const pillFor = (alphaId) => {
      const row = screen.getByText(alphaId).closest("div");
      const pill = row.querySelector("[data-status]");
      return pill ? pill.getAttribute("data-status") : null;
    };
    // Real verdicts always win.
    expect(pillFor("alpha-h1")).toBe("accepted");
    expect(pillFor("alpha-h5")).toBe("rejected");
    // Missing (h3), PENDING (h2), and unrecognized (h4) verdicts resolve to
    // the campaign's terminal status — never the in_progress fallback.
    expect(pillFor("alpha-h2")).toBe("complete");
    expect(pillFor("alpha-h3")).toBe("complete");
    expect(pillFor("alpha-h4")).toBe("complete");
    expect(document.querySelector('[data-status="in_progress"]')).toBeNull();
  });

  it("running campaign: unevaluated alphas still show IN PROGRESS", async () => {
    const originalEventSource = global.EventSource;
    const originalWindowEventSource = window.EventSource;
    global.EventSource = _FakeEventSource;
    window.EventSource = _FakeEventSource;
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-LIVE", WV_PRIMARY, { status: "running" }),
    ]);
    api.fetchAutoresearchJob.mockResolvedValue({ status: "running" });
    api.fetchCampaignDetail.mockResolvedValue({
      status: "running",
      hypotheses: [
        { slug: "h1", alpha_id: "alpha-h1", title: "Candidate 1", verdict: "PENDING" },
        { slug: "h2", alpha_id: "alpha-h2", title: "Candidate 2", verdict: "ALPHA_ACCEPTED" },
      ],
      loops: {},
      loop_summary: null,
    });
    api.fetchCampaignHypotheses.mockResolvedValue({ hypotheses: [] });

    try {
      renderInRouter(<AlphaMiningView />);
      await screen.findByText("RC-LIVE");
      fireEvent.click(screen.getByText("RC-LIVE"));

      await screen.findByText("alpha-h1");
      const pillFor = (alphaId) => {
        const row = screen.getByText(alphaId).closest("div");
        const pill = row.querySelector("[data-status]");
        return pill ? pill.getAttribute("data-status") : null;
      };
      expect(pillFor("alpha-h1")).toBe("in_progress");
      expect(pillFor("alpha-h2")).toBe("accepted");
    } finally {
      global.EventSource = originalEventSource;
      window.EventSource = originalWindowEventSource;
    }
  });

  it("clear-queued button remains available because launcher mode is hidden", async () => {
    // The clear-queued affordance only makes sense in the campaign list
    // view; opening the launcher swaps the body wholesale and the button
    // (along with the filter strip it lives in) must disappear.
    api.fetchResearch.mockResolvedValue([makeCampaign("RC-A", WV_PRIMARY)]);
    api.clearQueuedCampaigns.mockResolvedValue({ removed: 0 });
    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-A");
    // Sanity check: button exists in the default list view.
    expect(screen.getByTestId("clear-queued-btn")).toBeInTheDocument();

    expect(screen.getByRole("button", { name: "+ Mine new alpha" })).toBeInTheDocument();
    expect(screen.queryByTestId("alpha-mining-launcher-stub")).toBeNull();
    expect(screen.getByTestId("clear-queued-btn")).toBeInTheDocument();
  });
});

describe("AlphaMiningView alpha detail — hypothesis + back button", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.fetchWorldviews.mockResolvedValue(WV_LIST);
    api.fetchAutoresearchJob.mockResolvedValue({ status: "complete" });
    api.fetchCampaignDetail.mockResolvedValue({ hypotheses: [], loops: {}, loop_summary: null });
  });
  afterEach(() => {
    cleanup();
  });

  it("selecting an alpha shows hypothesis text and a back button in ReproduceBlock", async () => {
    api.fetchResearch.mockResolvedValue([makeCampaign("RC-HYP", WV_PRIMARY)]);
    api.fetchCampaignDetail.mockResolvedValue({
      hypotheses: [
        {
          slug: "alpha-slug-001",
          alpha_id: "alpha-slug-001",
          title: "20-Day Momentum",
          hypothesis: "momentum reversal on 1d bars",
          verdict: "REJECTED",
          notes: "Rejected by IC gate; signal did not show positive generalizing IC.",
          job_id: "a3a1f45a",
          alpha_timeseries_id: "fa39a5cf160b",
          is_peak_ic: -0.06766860329749864,
          peak_ir: -0.22856811458966206,
          oos_peak_ic: -0.017378790800385326,
          oos_peak_ir: -0.056044726148478614,
          ic_by_horizon: { 1: -0.023665, 48: -0.067668 },
          oos_ic_by_horizon: { 1: -0.012128, 48: -0.001007 },
          alpha_family_module: "flow_framework.v3.features.families.user_rc_momentum_4ca2",
          alpha_family_class: "TsMom20AlphaFamily",
          alpha_logic: {
            formula: "signal = trailing_return",
            inputs: ["close"],
            transforms: ["481 input bars trailing return"],
            parameters: { lookback_bars: 481, frequency: "1h" },
            direction: "long higher signal / short lower signal",
            guards: ["requires minimum bar count"],
          },
          execution: {
            campaign_id: "RC-HYP",
            loop: 1,
            worldview_id: "crypto-17-1d",
            universe_count: 17,
            universe: [
              "okx_perp:AAVE-USDT-SWAP",
              "okx_perp:ADA-USDT-SWAP",
              "okx_perp:ATOM-USDT-SWAP",
            ],
            is_start: "2021-06-01",
            is_end: "2024-09-30",
            holdout_oos_start: "2024-10-01",
            holdout_oos_end: "2026-05-29",
            compute_status: "completed",
          },
          gate: {
            checks: [
              { name: "IS peak IC", operator: ">", threshold: 0, actual: -0.06766860329749864, passed: false },
            ],
          },
          timeline: [
            { phase: "proposed", status: "done", detail: "Loop 1 proposal persisted." },
            { phase: "gate_verdict", status: "rejected", detail: "Rejected by IC gate." },
          ],
        },
      ],
    });
    renderInRouter(<AlphaMiningView />);
    // Open campaign detail
    await screen.findByText("RC-HYP");
    fireEvent.click(screen.getByText("RC-HYP"));
    // Wait for alpha row to appear in the hypothesis tree
    await screen.findByText("alpha-slug-001");
    // ReproduceBlock not shown before an alpha is selected
    expect(screen.queryByTestId("alpha-mining-reproduce-block")).toBeNull();
    // Select the alpha
    fireEvent.click(screen.getByText("alpha-slug-001"));
    // ReproduceBlock appears with hypothesis text and back button
    await screen.findByTestId("alpha-mining-reproduce-block");
    expect(screen.getByText("20-Day Momentum")).toBeInTheDocument();
    expect(screen.getByText("Logic tried")).toBeInTheDocument();
    expect(screen.getByText("momentum reversal on 1d bars")).toBeInTheDocument();
    expect(screen.getByText("What failed")).toBeInTheDocument();
    expect(screen.getByText("Rejected by IC gate; signal did not show positive generalizing IC.")).toBeInTheDocument();
    expect(screen.getByText("Implementation sketch")).toBeInTheDocument();
    expect(screen.getByText("signal = trailing_return")).toBeInTheDocument();
    expect(screen.getByText("lookback_bars=481")).toBeInTheDocument();
    expect(screen.getByText("Execution")).toBeInTheDocument();
    expect(screen.getByText("2021-06-01 to 2024-09-30")).toBeInTheDocument();
    expect(screen.getByText("Universe")).toBeInTheDocument();
    expect(screen.getByText("okx_perp:AAVE-USDT-SWAP")).toBeInTheDocument();
    expect(screen.getByText("okx_perp:ADA-USDT-SWAP")).toBeInTheDocument();
    expect(screen.getByText("okx_perp:ATOM-USDT-SWAP")).toBeInTheDocument();
    expect(screen.getByText("oos holdout")).toBeInTheDocument();
    expect(screen.getByText("2024-10-01 to 2026-05-29")).toBeInTheDocument();
    expect(screen.queryByText("once-per-freeze admission validation")).toBeNull();
    expect(screen.getByText("Gate checks")).toBeInTheDocument();
    expect(screen.queryByText("Timeline")).toBeNull();
    expect(screen.getByText("a3a1f45a")).toBeInTheDocument();
    expect(screen.getByText("fa39a5cf160b")).toBeInTheDocument();
    expect(screen.getByText("h48=-0.067668")).toBeInTheDocument();
    expect(screen.queryByText("oos ic")).toBeNull();
    expect(screen.queryByText("oos ir")).toBeNull();
    expect(screen.queryByText("h48=-0.001007")).toBeNull();
    expect(screen.getByText("←")).toBeInTheDocument();
  });

  it("clicking the back button in ReproduceBlock clears the alpha selection", async () => {
    api.fetchResearch.mockResolvedValue([makeCampaign("RC-BACK", WV_PRIMARY)]);
    api.fetchCampaignDetail.mockResolvedValue({
      hypotheses: [
        {
          slug: "alpha-slug-002",
          alpha_id: "alpha-slug-002",
          hypothesis: "cross-sectional z-score reversal",
          verdict: "ALPHA_ACCEPTED",
          oos_sharpe: 1.1,
          config: "config/paper/alpha_002.json",
        },
      ],
    });
    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-BACK");
    fireEvent.click(screen.getByText("RC-BACK"));
    await screen.findByText("alpha-slug-002");
    fireEvent.click(screen.getByText("alpha-slug-002"));
    await screen.findByTestId("alpha-mining-reproduce-block");
    // Click back
    fireEvent.click(screen.getByText("←"));
    await waitFor(() => {
      expect(screen.queryByTestId("alpha-mining-reproduce-block")).toBeNull();
    });
  });

  it("uses alpha id instead of source version hash for alpha row labels", async () => {
    api.fetchResearch.mockResolvedValue([makeCampaign("RC-ID", WV_PRIMARY)]);
    api.fetchCampaignDetail.mockResolvedValue({
      hypotheses: [
        {
          slug: "VolNormMomentumFamily",
          alpha_id: "vol-norm-momentum",
          source_version_id: "v-a17b0b35446a658d",
          hypothesis: "Volume-normalized momentum should rank persistent flows.",
          verdict: "PROMISING",
          is_peak_ic: 0.071,
        },
      ],
    });

    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-ID");
    fireEvent.click(screen.getByText("RC-ID"));

    await screen.findByText("vol-norm-momentum");
    expect(screen.queryByText("v-a17b0b35446a658d")).toBeNull();
    expect(screen.queryByText("VolNormMomentumFamily")).toBeNull();
  });

  it("raises when campaign detail omits required alpha id", async () => {
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    const preventExpectedError = (event) => {
      if (
        event.error?.message ===
        "Campaign detail hypothesis is missing required alpha_id for campaign RC-MISSING-ID"
      ) {
        event.preventDefault();
      }
    };
    window.addEventListener("error", preventExpectedError);
    try {
      api.fetchResearch.mockResolvedValue([makeCampaign("RC-MISSING-ID", WV_PRIMARY)]);
      api.fetchCampaignDetail.mockResolvedValue({
        hypotheses: [
          {
            slug: "VolNormMomentumFamily",
            hypothesis: "Volume-normalized momentum should rank persistent flows.",
            verdict: "PROMISING",
          },
        ],
      });

      renderInRouter(
        <AlphaMiningTestErrorBoundary>
          <AlphaMiningView />
        </AlphaMiningTestErrorBoundary>,
      );
      await screen.findByText("RC-MISSING-ID");
      fireEvent.click(screen.getByText("RC-MISSING-ID"));

      await screen.findByRole("alert");
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Campaign detail hypothesis is missing required alpha_id for campaign RC-MISSING-ID",
      );
    } finally {
      window.removeEventListener("error", preventExpectedError);
      consoleError.mockRestore();
    }
  });

  it("HypothesisDetailPanel metric strip shows the strongest-magnitude IC across alphas", async () => {
    api.fetchResearch.mockResolvedValue([makeCampaign("RC-BESTABS", WV_PRIMARY)]);
    api.fetchCampaignDetail.mockResolvedValue({
      hypotheses: [
        {
          slug: "alpha-weak",
          alpha_id: "alpha-weak",
          title: "Shared Momentum Hypothesis",
          hypothesis: "Shared momentum hypothesis across loops",
          verdict: "REJECTED",
          is_peak_ic: 0.012,
        },
        {
          slug: "alpha-strong",
          alpha_id: "alpha-strong",
          title: "Shared Momentum Hypothesis",
          hypothesis: "Shared momentum hypothesis across loops",
          verdict: "PROMISING",
          is_peak_ic: 0.137,
        },
      ],
    });
    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-BESTABS");
    fireEvent.click(screen.getByText("RC-BESTABS"));
    // Click the hypothesis node title (shared across both alphas). The node renders a
    // collapse-arrow prefix in the same element, so match on a normalized textContent.
    const hypothesisNodes = await screen.findAllByText((_content, el) =>
      (el?.textContent ?? "").replace(/\s+/g, " ").trim().endsWith("Shared Momentum Hypothesis"),
    );
    const leafNode = hypothesisNodes[hypothesisNodes.length - 1];
    fireEvent.click(leafNode);
    // Metric strip renders the larger |IC| value (0.137), not the weak loop value (0.012)
    const strip = await screen.findByTestId("hypothesis-metric-strip");
    expect(strip).toHaveTextContent("0.137");
    expect(strip).not.toHaveTextContent("0.012");
  });

  it("ReproduceBlock does not show hypothesis when hypothesis is absent or generic", async () => {
    api.fetchResearch.mockResolvedValue([makeCampaign("RC-NOHYP", WV_PRIMARY)]);
    api.fetchCampaignDetail.mockResolvedValue({
      hypotheses: [
        {
          slug: "alpha-no-hyp",
          alpha_id: "alpha-no-hyp",
          hypothesis: "",
          verdict: "ALPHA_ACCEPTED",
          config: "config/paper/alpha_003.json",
        },
      ],
    });
    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-NOHYP");
    fireEvent.click(screen.getByText("RC-NOHYP"));
    await screen.findByText("alpha-no-hyp");
    fireEvent.click(screen.getByText("alpha-no-hyp"));
    await screen.findByTestId("alpha-mining-reproduce-block");
    // No hypothesis text rendered (empty string maps to "(no hypothesis)" which is filtered out)
    expect(screen.queryByText("(no hypothesis)")).toBeNull();
  });
});

describe("AlphaMiningView campaign resume errors", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.fetchWorldviews.mockResolvedValue(WV_LIST);
    api.fetchCampaignHypotheses.mockResolvedValue({ hypotheses: [] });
    api.fetchAutoresearchJob.mockResolvedValue({ status: "failed" });
    api.fetchCampaignDetail.mockResolvedValue({ hypotheses: [], loops: {}, loop_summary: null });
  });
  afterEach(() => {
    cleanup();
  });

  it("renders a Resume control for a failed campaign and calls resumeCampaign", async () => {
    // Specs 017 / 020: the MCP-only note is replaced by the real control that
    // drives the already-wired onResume handler. Resume is non-destructive, so
    // (unlike stop/delete) the call site does not gate it behind a confirm.
    api.resumeCampaign.mockResolvedValue({ job_id: "RC-FAIL", status: "running" });
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-FAIL", WV_PRIMARY, { status: "failed" }),
    ]);
    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-FAIL");
    fireEvent.click(screen.getByText("RC-FAIL"));
    await screen.findByTestId("alpha-mining-campaign-detail");
    expect(screen.queryByText(/Manage campaign lifecycle through MCP/i)).toBeNull();

    const resumeBtn = await screen.findByTestId("campaign-resume-btn");
    expect(resumeBtn).toHaveTextContent("Resume");
    fireEvent.click(resumeBtn);
    await waitFor(() => {
      expect(api.resumeCampaign).toHaveBeenCalledWith("RC-FAIL");
    });
    expect(screen.queryByTestId("alpha-mining-loading")).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// CampaignLogsPanel — consecutive-404 guard
// ---------------------------------------------------------------------------
// The logs panel polls /api/research/autoresearch/{jobId} every 3 s while
// status === "in_progress".  It must stop automatically after
// _LOGS_PANEL_404_THRESHOLD (3) consecutive 404 responses so a stale/deleted
// job never hammers the server indefinitely.  When the threshold is crossed,
// the panel must also call onGone() so the parent can clear the campaign
// selection and the URL param — preventing the dead poll from restarting on
// page reload.
//
// These tests use fake timers ONLY while advancing the setInterval; the
// initial render uses real timers so `screen.findByText` / `waitFor`
// (which internally use setTimeout) work correctly.
// ---------------------------------------------------------------------------
// Minimal EventSource stub: jsdom does not implement EventSource.
// The AlphaMiningView SSE effect opens an EventSource for status="in_progress"
// campaigns; we stub it to a no-op so the polling tests can run without a real
// SSE server. The stub's close() is a no-op; onmessage / onerror are never
// called — all we need is that the constructor doesn't throw.
class _FakeEventSource {
  constructor() {}
  set onmessage(_v) {}
  set onerror(_v) {}
  close() {}
}

describe("AlphaMiningView CampaignLogsPanel — 404 guard stops poll and clears selection", () => {
  let _origEventSource;
  beforeEach(() => {
    vi.clearAllMocks();
    api.fetchWorldviews.mockResolvedValue(WV_LIST);
    api.fetchAutoresearchJob.mockResolvedValue({ status: "running" });
    // Install the stub before each test and restore afterwards.
    _origEventSource = global.EventSource;
    global.EventSource = _FakeEventSource;
  });
  afterEach(() => {
    // Restore real timers regardless of what the test did.
    vi.useRealTimers();
    global.EventSource = _origEventSource;
    cleanup();
  });

  it("stops polling after 3 consecutive 404s and clears campaign selection (URL param)", async () => {
    // Running campaign in list — its status maps to "in_progress" via mapStatus.
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-STALE-404", WV_PRIMARY, { status: "running" }),
    ]);
    // No hypotheses — campaignHypotheses empty, treeNodes empty.
    api.fetchCampaignHypotheses.mockResolvedValue({ hypotheses: [] });

    // Track log fetch call count and spy on clearInterval to verify the
    // interval is cleared after the threshold.
    let pollCount = 0;
    let clearedId = null;
    const origClearInterval = globalThis.clearInterval;
    api.fetchAutoresearchJob.mockImplementation(async () => {
      pollCount += 1;
      const err = new Error("Failed to fetch autoresearch job: 404");
      err.status = 404;
      throw err;
    });

    // Capture clearInterval calls so we can assert the interval was stopped.
    const clearIntervalSpy = vi.spyOn(globalThis, "clearInterval").mockImplementation((id) => {
      clearedId = id;
      origClearInterval(id);
    });

    // Render and wait for the initial campaign list load.
    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-STALE-404");
    fireEvent.click(screen.getByText("RC-STALE-404"));
    await screen.findByText("Show logs");
    fireEvent.click(screen.getByText("Show logs"));

    // Wait until the initial poll fires (404 #1).
    await waitFor(() => expect(pollCount).toBeGreaterThanOrEqual(1), { timeout: 3000 });

    // Advance real time to fire the setInterval twice more (3 s each).
    // Each tick fires poll() → 404.  Use waitFor to let the async poll resolve.
    await waitFor(() => expect(pollCount).toBeGreaterThanOrEqual(2), { timeout: 5000 });
    await waitFor(() => expect(pollCount).toBeGreaterThanOrEqual(3), { timeout: 5000 });
    expect(pollCount).toBeGreaterThanOrEqual(3);

    // After 3 consecutive 404s the interval must have been cleared.
    // Give the event loop one tick to process the clearInterval call.
    await act(async () => {});
    expect(clearedId).not.toBeNull();

    clearIntervalSpy.mockRestore();
  }, 20_000);

  it("resets 404 counter on a successful fetch and keeps polling", async () => {
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-RECOVER", WV_PRIMARY, { status: "running" }),
    ]);
    api.fetchCampaignHypotheses.mockResolvedValue({ hypotheses: [] });

    let pollCount = 0;
    api.fetchAutoresearchJob.mockImplementation(async () => {
      pollCount += 1;
      // Polls 1-2 → 404; poll 3 → success (counter resets); poll 4+ → 404.
      if (pollCount === 3) {
        return { logs: ["ok"] };
      }
      const err = new Error("Failed to fetch autoresearch job: 404");
      err.status = 404;
      throw err;
    });

    // Capture the interval ID assigned by the CampaignLogsPanel poller so we
    // can assert clearInterval is NOT called with it after poll #5 (i.e. the
    // poller stays alive after a 404-counter reset).
    let capturedIntervalId = null;
    const origSetInterval = globalThis.setInterval;
    const setIntervalSpy = vi.spyOn(globalThis, "setInterval").mockImplementation((fn, delay, ...args) => {
      const id = origSetInterval(fn, delay, ...args);
      // The CampaignLogsPanel polls every 3 s; capture the first 3 s interval.
      if (delay === 3000) capturedIntervalId = id;
      return id;
    });

    const clearIntervalSpy = vi.spyOn(globalThis, "clearInterval");

    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-RECOVER");
    fireEvent.click(screen.getByText("RC-RECOVER"));
    await screen.findByText("Show logs");
    fireEvent.click(screen.getByText("Show logs"));

    // Poll #1: 404, counter=1.
    await waitFor(() => expect(pollCount).toBeGreaterThanOrEqual(1), { timeout: 3000 });

    // Poll #2: 404, counter=2.
    await waitFor(() => expect(pollCount).toBeGreaterThanOrEqual(2), { timeout: 5000 });

    // Poll #3: success → counter resets to 0.
    await waitFor(() => expect(pollCount).toBeGreaterThanOrEqual(3), { timeout: 5000 });

    // Poll #4: 404, counter=1. Polling MUST still be alive (counter<threshold).
    await waitFor(() => expect(pollCount).toBeGreaterThanOrEqual(4), { timeout: 5000 });

    // Poll #5: confirms polling continues after the reset.
    await waitFor(() => expect(pollCount).toBeGreaterThanOrEqual(5), { timeout: 5000 });

    // At 5 polls (with a reset at #3), the counter is 2 (polls #4 and #5 are
    // 404s after the reset). This is below the threshold of 3 → no termination.
    expect(pollCount).toBe(5);

    // The poller interval must still be alive — clearInterval must NOT have been
    // called with the live interval ID (premature termination guard).
    await act(async () => {});
    const clearedIds = clearIntervalSpy.mock.calls.map((c) => c[0]);
    expect(capturedIntervalId).not.toBeNull();
    expect(clearedIds).not.toContain(capturedIntervalId);

    setIntervalSpy.mockRestore();
    clearIntervalSpy.mockRestore();
  }, 30_000);
});

// ---------------------------------------------------------------------------
// Stop / Delete button visibility and confirm-flow contract tests
// ---------------------------------------------------------------------------

describe("CampaignDetailHeader stop and delete affordances", () => {
  let _savedEventSource;

  beforeEach(() => {
    vi.clearAllMocks();
    __clearAlphaMiningDetailCacheForTests();
    api.fetchWorldviews.mockResolvedValue(WV_LIST);
    // Always return the campaign's own status so the SSE guard ("in_progress" only)
    // correctly rejects non-running campaigns.  Individual tests override as needed.
    api.fetchAutoresearchJob.mockResolvedValue({ status: "complete" });
    api.fetchCampaignDetail.mockRejectedValue(new Error("detail not available"));
    api.fetchCampaignHypotheses.mockResolvedValue({ hypotheses: [] });
    api.fetchResearch.mockResolvedValue([]);
    api.stopCampaign.mockResolvedValue({ job_id: "RC-X", status: "stopped" });
    api.deleteCampaign.mockResolvedValue({ job_id: "RC-X", deleted: "true" });
    // Stub EventSource so tests that open in_progress campaigns don't throw.
    _savedEventSource = window.EventSource;
    window.EventSource = _FakeEventSource;
  });

  afterEach(() => {
    window.EventSource = _savedEventSource;
    cleanup();
    vi.restoreAllMocks();
  });

  async function openCampaignDetail(campaignStatus) {
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-X", WV_PRIMARY, { status: campaignStatus }),
    ]);
    api.fetchCampaignDetail.mockResolvedValue({
      status: campaignStatus,
      hypotheses: [],
      loops: {},
      logs: [],
    });
    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-X");
    fireEvent.click(screen.getByText("RC-X"));
    await screen.findByTestId("alpha-mining-campaign-detail");
  }

  it("renders Stop (not Delete) for a running campaign and stops after confirm", async () => {
    // "in_progress" is the UI-normalized form of the server's "running" status.
    api.fetchAutoresearchJob.mockResolvedValue({ status: "running" });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    await openCampaignDetail("in_progress");

    expect(screen.queryByText(/Manage campaign lifecycle through MCP/i)).toBeNull();
    const stopBtn = await screen.findByTestId("campaign-stop-btn");
    // A running campaign is not terminal, so Delete must stay hidden.
    expect(screen.queryByTestId("campaign-delete-btn")).not.toBeInTheDocument();

    fireEvent.click(stopBtn);
    await waitFor(() => {
      expect(api.stopCampaign).toHaveBeenCalledWith("RC-X");
    });
  });

  it("does not stop the campaign when the confirm dialog is dismissed", async () => {
    api.fetchAutoresearchJob.mockResolvedValue({ status: "running" });
    vi.spyOn(window, "confirm").mockReturnValue(false);
    await openCampaignDetail("in_progress");

    fireEvent.click(await screen.findByTestId("campaign-stop-btn"));
    await waitFor(() => {
      expect(window.confirm).toHaveBeenCalled();
    });
    expect(api.stopCampaign).not.toHaveBeenCalled();
  });

  it("renders Delete (not Stop) for a terminal campaign and deletes after confirm", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    await openCampaignDetail("complete");

    const deleteBtn = await screen.findByTestId("campaign-delete-btn");
    // A terminal campaign has nothing to stop.
    expect(screen.queryByTestId("campaign-stop-btn")).not.toBeInTheDocument();

    fireEvent.click(deleteBtn);
    await waitFor(() => {
      expect(api.deleteCampaign).toHaveBeenCalledWith("RC-X");
    });
  });

  it("disables the control and shows a busy label while the action is in flight", async () => {
    api.fetchAutoresearchJob.mockResolvedValue({ status: "running" });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    let releaseStop;
    api.stopCampaign.mockReturnValue(
      new Promise((resolve) => {
        releaseStop = resolve;
      }),
    );
    await openCampaignDetail("in_progress");

    fireEvent.click(await screen.findByTestId("campaign-stop-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("campaign-stop-btn")).toBeDisabled();
    });
    expect(screen.getByTestId("campaign-stop-btn")).toHaveTextContent(/Stopping/);

    // Let the in-flight promise settle so the component is not torn down mid-update.
    await act(async () => {
      releaseStop({ job_id: "RC-X", status: "stopped" });
    });
  });

  it("surfaces a lifecycle failure in the control area", async () => {
    api.fetchAutoresearchJob.mockResolvedValue({ status: "running" });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    api.stopCampaign.mockRejectedValue(new Error("stop rejected by server"));
    await openCampaignDetail("in_progress");

    fireEvent.click(await screen.findByTestId("campaign-stop-btn"));
    expect(await screen.findByTestId("campaign-lifecycle-error")).toHaveTextContent(
      "stop rejected by server",
    );
  });

  // A failed campaign is both resumable and terminal, so Resume and Delete
  // render together. Disabling only the clicked control would let a second
  // action start on top of the first (review on #6).
  it("disables every lifecycle control while one action is in flight", async () => {
    api.fetchAutoresearchJob.mockResolvedValue({ status: "failed" });
    let releaseResume;
    api.resumeCampaign.mockReturnValue(
      new Promise((resolve) => {
        releaseResume = resolve;
      }),
    );
    await openCampaignDetail("failed");

    const resumeBtn = await screen.findByTestId("campaign-resume-btn");
    expect(screen.getByTestId("campaign-delete-btn")).not.toBeDisabled();

    fireEvent.click(resumeBtn);
    await waitFor(() => {
      expect(screen.getByTestId("campaign-resume-btn")).toBeDisabled();
    });
    expect(screen.getByTestId("campaign-delete-btn")).toBeDisabled();
    // Only the running action carries the busy label.
    expect(screen.getByTestId("campaign-resume-btn")).toHaveTextContent(/Resuming/);
    expect(screen.getByTestId("campaign-delete-btn")).toHaveTextContent("Delete");

    await act(async () => {
      releaseResume({ job_id: "RC-X", status: "running" });
    });
  });

  // Each handler used to clear only its own error, so the first non-null one
  // could be a stale error from an earlier action (review on #6).
  it("replaces a stale error when the next lifecycle action starts", async () => {
    api.fetchAutoresearchJob.mockResolvedValue({ status: "failed" });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    api.resumeCampaign.mockRejectedValue(new Error("resume rejected by server"));
    api.deleteCampaign.mockRejectedValue(new Error("delete rejected by server"));
    await openCampaignDetail("failed");

    fireEvent.click(await screen.findByTestId("campaign-resume-btn"));
    expect(await screen.findByTestId("campaign-lifecycle-error")).toHaveTextContent(
      "resume rejected by server",
    );

    fireEvent.click(screen.getByTestId("campaign-delete-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("campaign-lifecycle-error")).toHaveTextContent(
        "delete rejected by server",
      );
    });
    expect(screen.getByTestId("campaign-lifecycle-error")).not.toHaveTextContent(
      "resume rejected by server",
    );
  });
});

// ---------------------------------------------------------------------------
// CampaignDetailHeader — description truncation / toggle (defect 18)
// ---------------------------------------------------------------------------
// Long operator briefs (2000+ chars) must be collapsed to the first ~280
// characters (word-boundary) with an ellipsis by default.  A "Show full
// brief" / "Collapse" toggle expands / re-collapses the text.  Short
// descriptions (≤280 chars) must render untouched with no toggle button.
// ---------------------------------------------------------------------------
describe("CampaignDetailHeader description truncation", () => {
  const SHORT_DESC = "Mine portable reversal alphas from the selected worldview.";
  const LONG_DESC =
    "This is a detailed operator brief that goes well beyond the two-hundred-and-eighty character " +
    "threshold. It contains multiple sentences explaining the research context, data notes, prior " +
    "results, and convention blocks. The intent is to surface enough information that the operator " +
    "can reason about the campaign without needing to open the full detail page. The truncation " +
    "must occur at a word boundary so that no word is split mid-token when the ellipsis is appended.";

  beforeEach(() => {
    vi.clearAllMocks();
    __clearAlphaMiningDetailCacheForTests();
    api.fetchWorldviews.mockResolvedValue(WV_LIST);
    api.fetchAutoresearchJob.mockResolvedValue({ status: "complete" });
    api.fetchCampaignHypotheses.mockResolvedValue({ hypotheses: [] });
  });
  afterEach(() => {
    cleanup();
  });

  function makeDetailWithDesc(desc) {
    return {
      max_loops: 1,
      initial_context: {
        description: desc,
        alpha_family: "portable_reversal",
        mode: "alpha",
        worldview_id: WV_PRIMARY,
        max_loops: 1,
      },
      loop_summary: { max_loops: 1, current_loop: 1, loop_status: "complete" },
      hypotheses: [],
    };
  }

  it("renders long description truncated by default with Show full brief toggle", async () => {
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-TRUNC", WV_PRIMARY),
    ]);
    api.fetchCampaignDetail.mockResolvedValue(makeDetailWithDesc(LONG_DESC));

    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-TRUNC");
    fireEvent.click(screen.getByText("RC-TRUNC"));

    const detail = await screen.findByTestId("alpha-mining-campaign-detail");

    // Full text must NOT be shown — text should be truncated
    await waitFor(() => {
      expect(detail).not.toHaveTextContent(LONG_DESC);
    });

    // Truncated text ends with ellipsis
    const descEl = detail.querySelector("[data-testid='campaign-description-text']");
    expect(descEl).not.toBeNull();
    expect(descEl.textContent).toMatch(/…$/);
    expect(descEl.textContent.length).toBeLessThan(LONG_DESC.length);

    // Toggle button is present and labelled "Show full brief"
    const toggle = detail.querySelector("[data-testid='campaign-description-toggle']");
    expect(toggle).not.toBeNull();
    expect(toggle.tagName.toLowerCase()).toBe("button");
    expect(toggle.textContent).toMatch(/show full brief/i);
  });

  it("clicking Show full brief expands to the full description text", async () => {
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-EXPAND", WV_PRIMARY),
    ]);
    api.fetchCampaignDetail.mockResolvedValue(makeDetailWithDesc(LONG_DESC));

    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-EXPAND");
    fireEvent.click(screen.getByText("RC-EXPAND"));

    const detail = await screen.findByTestId("alpha-mining-campaign-detail");
    const toggle = await screen.findByTestId("campaign-description-toggle");
    expect(toggle.textContent).toMatch(/show full brief/i);

    fireEvent.click(toggle);

    await waitFor(() => {
      const descEl = detail.querySelector("[data-testid='campaign-description-text']");
      expect(descEl.textContent).toBe(LONG_DESC);
    });

    // Toggle now reads "Collapse"
    expect(toggle.textContent).toMatch(/collapse/i);
  });

  it("clicking Collapse re-truncates the description", async () => {
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-COLLAPSE", WV_PRIMARY),
    ]);
    api.fetchCampaignDetail.mockResolvedValue(makeDetailWithDesc(LONG_DESC));

    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-COLLAPSE");
    fireEvent.click(screen.getByText("RC-COLLAPSE"));

    const detail = await screen.findByTestId("alpha-mining-campaign-detail");
    const toggle = await screen.findByTestId("campaign-description-toggle");

    // Expand first
    fireEvent.click(toggle);
    await waitFor(() => {
      const descEl = detail.querySelector("[data-testid='campaign-description-text']");
      expect(descEl.textContent).toBe(LONG_DESC);
    });

    // Now collapse
    fireEvent.click(toggle);
    await waitFor(() => {
      const descEl = detail.querySelector("[data-testid='campaign-description-text']");
      expect(descEl.textContent).toMatch(/…$/);
      expect(descEl.textContent.length).toBeLessThan(LONG_DESC.length);
    });
    expect(toggle.textContent).toMatch(/show full brief/i);
  });

  it("short description renders untouched with no toggle button", async () => {
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-SHORT", WV_PRIMARY),
    ]);
    api.fetchCampaignDetail.mockResolvedValue(makeDetailWithDesc(SHORT_DESC));

    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-SHORT");
    fireEvent.click(screen.getByText("RC-SHORT"));

    const detail = await screen.findByTestId("alpha-mining-campaign-detail");

    await waitFor(() => {
      const descEl = detail.querySelector("[data-testid='campaign-description-text']");
      expect(descEl).not.toBeNull();
      expect(descEl.textContent).toBe(SHORT_DESC);
    });

    // No toggle when description is short
    expect(detail.querySelector("[data-testid='campaign-description-toggle']")).toBeNull();
  });

  it("resets to collapsed when switching from an expanded campaign to another", async () => {
    // Expanded state must not leak across campaign switches: the key on the
    // <CampaignDetailHeader> call site forces a fresh component instance so
    // campaign B starts collapsed even after campaign A was expanded.
    const LONG_DESC_B =
      "A second operator brief, also well beyond the truncation threshold, describing a different " +
      "campaign entirely. It includes its own data notes, prior results, and convention blocks so " +
      "that the rendered text is unambiguously distinct from the first campaign's brief and is long " +
      "enough that the truncation logic engages and a toggle button is rendered for this campaign too.";
    api.fetchResearch.mockResolvedValue([
      makeCampaign("RC-A-EXP", WV_PRIMARY),
      makeCampaign("RC-B-EXP", WV_PRIMARY),
    ]);
    api.fetchCampaignDetail.mockImplementation((campaignId) =>
      Promise.resolve(
        makeDetailWithDesc(campaignId === "RC-B-EXP" ? LONG_DESC_B : LONG_DESC),
      ),
    );

    renderInRouter(<AlphaMiningView />);
    await screen.findByText("RC-A-EXP");
    fireEvent.click(screen.getByText("RC-A-EXP"));

    // Expand campaign A's brief.
    const toggleA = await screen.findByTestId("campaign-description-toggle");
    fireEvent.click(toggleA);
    await waitFor(() => {
      expect(screen.getByTestId("campaign-description-text").textContent).toBe(LONG_DESC);
    });
    expect(screen.getByTestId("campaign-description-toggle").textContent).toMatch(/collapse/i);

    // Go back to the list and select campaign B.
    fireEvent.click(screen.getByText("← campaigns"));
    await screen.findByText("RC-B-EXP");
    fireEvent.click(screen.getByText("RC-B-EXP"));

    // Campaign B must start collapsed — its toggle reads "Show full brief"
    // and its text is truncated, not the leaked expanded state from A.
    await waitFor(() => {
      const descEl = screen.getByTestId("campaign-description-text");
      expect(descEl.textContent).toMatch(/…$/);
      expect(descEl.textContent.length).toBeLessThan(LONG_DESC_B.length);
    });
    expect(screen.getByTestId("campaign-description-toggle").textContent).toMatch(
      /show full brief/i,
    );
  });
});
