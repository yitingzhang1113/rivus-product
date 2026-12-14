import React from "react";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./api", () => ({
  fetchAutoresearchJob: vi.fn(),
  fetchWorldviewDetail: vi.fn(),
  fetchWorldviews: vi.fn(),
  launchAutoresearch: vi.fn(),
}));

import AlphaMiningLauncher from "./AlphaMiningLauncher";
import * as api from "./api";

const datedWorldview = {
  id: "crypto-17-1d",
  name: "crypto-17-1d",
  universe: ["okx_perp:BTC-USDT-SWAP"],
  is_period: ["2021-06-01", "2024-09-30"],
  oos_period: ["2024-10-01", "2026-06-03"],
};

function mockDatedWorldview() {
  api.fetchWorldviews.mockResolvedValue([datedWorldview]);
  api.fetchWorldviewDetail.mockResolvedValue(datedWorldview);
}

describe("AlphaMiningLauncher", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    cleanup();
  });

  it("blocks launch locally when alpha mining dates are missing", async () => {
    api.fetchWorldviews.mockResolvedValue([
      {
        id: "crypto-17-1d",
        name: "crypto-17-1d",
        universe: ["okx_perp:BTC-USDT-SWAP"],
      },
    ]);
    api.fetchWorldviewDetail.mockResolvedValue({
      id: "crypto-17-1d",
      universe: ["okx_perp:BTC-USDT-SWAP"],
    });

    render(<AlphaMiningLauncher autoOpen worldviewId="crypto-17-1d" />);

    await screen.findByTestId("autoresearch-campaign-form");
    fireEvent.click(screen.getByTestId("autoresearch-campaign-launch-button"));

    expect(await screen.findByText(/Alpha mining setup incomplete/)).toBeInTheDocument();
    expect(api.launchAutoresearch).not.toHaveBeenCalled();
  });

  it("passes explicit Insample and Test dates from worldview setup", async () => {
    mockDatedWorldview();
    api.launchAutoresearch.mockResolvedValue({
      job_id: "RC-momentum-test",
      status: "running",
    });

    const onLaunched = vi.fn();
    render(
      <AlphaMiningLauncher
        autoOpen
        worldviewId="crypto-17-1d"
        onLaunched={onLaunched}
      />,
    );

    await screen.findByTestId("autoresearch-campaign-form");
    await waitFor(() =>
      expect(screen.getByLabelText("Insample Start")).toHaveValue("2021-06-01")
    );
    fireEvent.change(screen.getByTestId("autoresearch-launch-spec-criteria"), {
      target: { value: "peak_ic >= 0.03, residual_ic >= 0.03" },
    });
    fireEvent.change(screen.getByTestId("autoresearch-launch-spec-goal"), {
      target: { value: "Mine one deployable momentum alpha" },
    });
    fireEvent.change(screen.getByTestId("autoresearch-launch-spec-research_direction"), {
      target: { value: "Cross-sectional momentum, 5-20 day lookback" },
    });
    fireEvent.click(screen.getByTestId("autoresearch-campaign-launch-button"));

    await waitFor(() => expect(api.launchAutoresearch).toHaveBeenCalledTimes(1));
    expect(api.launchAutoresearch).toHaveBeenCalledWith(
      expect.objectContaining({
        worldview_id: "crypto-17-1d",
        is_start: "2021-06-01",
        is_end: "2024-09-30",
        oos_start: "2024-10-01",
        oos_end: "2026-06-03",
        runner: "cloud_agent_worker",
        launch_spec: {
          criteria: "peak_ic >= 0.03, residual_ic >= 0.03",
          goal: "Mine one deployable momentum alpha",
          research_direction: "Cross-sectional momentum, 5-20 day lookback",
        },
      }),
    );
    expect(api.launchAutoresearch.mock.calls[0][0]).not.toHaveProperty("universe");
    expect(onLaunched).toHaveBeenCalledWith("RC-momentum-test");
  });

  it("blocks launch locally when launch-spec fields (criteria/goal/research direction) are missing", async () => {
    mockDatedWorldview();

    render(<AlphaMiningLauncher autoOpen worldviewId="crypto-17-1d" />);

    await screen.findByTestId("autoresearch-campaign-form");
    await waitFor(() =>
      expect(screen.getByLabelText("Insample Start")).toHaveValue("2021-06-01")
    );
    fireEvent.click(screen.getByTestId("autoresearch-campaign-launch-button"));

    expect(await screen.findByText(/Launch readiness incomplete/)).toBeInTheDocument();
    expect(api.launchAutoresearch).not.toHaveBeenCalled();
  });

  it("keeps the form open and shows interview prompts for thin alpha seeds", async () => {
    mockDatedWorldview();
    api.launchAutoresearch.mockResolvedValue({
      status: "needs_interview",
      launch_ready: false,
      preflight: {
        missing_fields: [
          "criteria",
          "goal",
          "research_direction",
        ],
        questions: [
          {
            field: "research_direction",
            question: "What rough idea, hypothesis, paper, prior result, or reference should guide the cloud agent?",
          },
        ],
        templates: [],
      },
    });

    const onLaunched = vi.fn();
    render(
      <AlphaMiningLauncher
        autoOpen
        worldviewId="crypto-17-1d"
        onLaunched={onLaunched}
      />,
    );

    await screen.findByTestId("autoresearch-campaign-form");
    await waitFor(() =>
      expect(screen.getByLabelText("Insample Start")).toHaveValue("2021-06-01")
    );
    fireEvent.change(screen.getByPlaceholderText(/Describe what to explore/), {
      target: { value: "regime-based reversal" },
    });
    // Fill the launch-spec fields with something non-empty so the client-side
    // check passes and the request actually reaches the server — this test
    // exercises the SERVER deciding the content is still too thin, not the
    // client-side empty-field guard (covered separately above).
    fireEvent.change(screen.getByTestId("autoresearch-launch-spec-criteria"), {
      target: { value: "reasonable IC" },
    });
    fireEvent.change(screen.getByTestId("autoresearch-launch-spec-goal"), {
      target: { value: "explore" },
    });
    fireEvent.change(screen.getByTestId("autoresearch-launch-spec-research_direction"), {
      target: { value: "reversal" },
    });
    fireEvent.click(screen.getByTestId("autoresearch-campaign-launch-button"));

    expect(await screen.findByTestId("alpha-launch-interview-panel")).toBeInTheDocument();
    expect(screen.getByText("What rough idea, hypothesis, paper, prior result, or reference should guide the cloud agent?")).toBeInTheDocument();
    expect(screen.queryByText("Volatility Regime Reversal")).not.toBeInTheDocument();
    expect(screen.getByTestId("autoresearch-campaign-form")).toBeInTheDocument();
    expect(screen.queryByTestId("autoresearch-log-panel")).not.toBeInTheDocument();
    expect(onLaunched).not.toHaveBeenCalled();
  });
});
