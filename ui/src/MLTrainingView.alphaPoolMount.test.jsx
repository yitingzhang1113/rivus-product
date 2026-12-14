import React from "react";
import { render, screen, waitFor, cleanup } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";

vi.mock("./api", () => ({
  fetchWorldviews: vi.fn(async () => ({
    worldviews: [{ id: "wv-1", name: "Worldview 1" }],
  })),
  fetchMLJobs: vi.fn(async () => ({ jobs: [] })),
  fetchMLJob: vi.fn(async () => ({})),
  fetchMlResearchRegistry: vi.fn(async () => ({ hypotheses: [] })),
  fetchMlCampaign: vi.fn(async () => ({})),
  fetchMlCampaigns: vi.fn(async () => ({ campaigns: [] })),
  startMlResearchCampaign: vi.fn(async () => ({
    campaign_id: "ml-campaign-1",
    status: "running",
  })),
  terminateMlResearchCampaign: vi.fn(async () => ({})),
}));

import MLTrainingView from "./MLTrainingView.jsx";
import * as api from "./api";

describe("MLTrainingView — MCP-controlled research surface", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    cleanup();
  });

  function renderView() {
    render(
      <MemoryRouter>
        <MLTrainingView />
      </MemoryRouter>,
    );
  }

  it("renders MCP guidance without manual launch controls", async () => {
    renderView();

    expect(await screen.findByText("ML Research")).toBeInTheDocument();
    expect(screen.getByText("MCP controlled")).toBeInTheDocument();
    expect(screen.getByRole("note")).toHaveTextContent("start_ml_research_campaign");
    expect(screen.queryByTestId("ml-campaign-section")).toBeNull();
    expect(screen.queryByTestId("ml-campaign-start-btn")).toBeNull();
    expect(
      screen.queryByRole("button", { name: /New training run/i }),
    ).toBeNull();
    expect(
      screen.queryByRole("button", { name: /Templates/i }),
    ).toBeNull();
    // The composer drawer is lazily mounted — absent until a launch control is used.
    expect(screen.queryByTestId("ml-composer-drawer")).toBeNull();
  });

  it("does not fetch composer-only alpha-pool or readiness data", async () => {
    renderView();

    await waitFor(() => {
      expect(api.fetchWorldviews).toHaveBeenCalled();
      expect(api.fetchMLJobs).toHaveBeenCalled();
    });

    await waitFor(() => {
      expect(api.fetchMlResearchRegistry).toHaveBeenCalled();
    });
    expect("fetchAlphaPool" in api).toBe(false);
    expect("fetchMLTrainingReadiness" in api).toBe(false);
  });
});
