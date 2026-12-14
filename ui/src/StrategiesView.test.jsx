import React from "react";
import { cleanup, render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import StrategiesView, { BacktestingJobDetail } from "./StrategiesView";

// ── Module mocks for the full-component test below ────────────────────────
vi.mock("./api", () => ({
  archiveStrategy: vi.fn(),
  createResearchFromMlModel: vi.fn(),
  fetchBacktestsV2: vi.fn(),
  fetchDeployTemplates: vi.fn(),
  fetchLiveEngineLogs: vi.fn(),
  fetchLiveEnginePnl: vi.fn(),
  fetchLiveStrategies: vi.fn(),
  fetchMLModels: vi.fn(),
  fetchResearchConfigs: vi.fn(),
  fetchStrategyConfig: vi.fn(),
  fetchStrategyVersions: vi.fn(),
  fetchWorldviews: vi.fn(),
  promoteResearchConfig: vi.fn(),
  setStrategyMode: vi.fn(),
  startLiveStrategy: vi.fn(),
  stopLiveStrategy: vi.fn(),
}));

vi.mock("./WorldviewChip", () => ({
  default: ({ worldview_id }) => <span>chip:{worldview_id ?? "—"}</span>,
}));

describe("BacktestingJobDetail", () => {
  afterEach(() => {
    cleanup();
  });

  it("renders percent-scale total_return and max_dd without rescaling", () => {
    render(
      <BacktestingJobDetail
        job={{
          job_id: "job-1",
          status: "completed",
          result: {
            total_return: -0.68,
            max_dd: -1.23,
            sharpe: 1.1,
            num_trades: 5,
          },
        }}
        strategyName="strategy-1"
      />
    );

    const panel = screen.getByTestId("backtesting-job-detail");
    expect(panel.textContent).toContain("-0.68%");
    expect(panel.textContent).toContain("-1.23%");
    expect(panel.textContent).not.toContain("-68.0%");
    expect(panel.textContent).not.toContain("-68.00%");
    expect(panel.textContent).not.toContain("-123.00%");
  });

  it("does not append % to the sharpe metric", () => {
    render(
      <BacktestingJobDetail
        job={{
          job_id: "job-1",
          status: "completed",
          result: {
            total_return: -0.68,
            max_dd: -1.23,
            sharpe: 1.1,
            num_trades: 5,
          },
        }}
        strategyName="strategy-1"
      />
    );

    expect(screen.getByText("1.1")).toBeInTheDocument();
    expect(screen.queryByText("1.1%")).not.toBeInTheDocument();
  });
});

describe("StrategiesView — View strategy on an out-of-worldview job", () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it("shows a toast instead of silently no-op'ing when the job's strategy isn't registered under the active worldview", async () => {
    const api = await import("./api");
    api.fetchWorldviews.mockResolvedValue([{ id: "wv-a", name: "wv-a" }]);
    // The strategy list (worldview-scoped) is empty — the backtest job below
    // references a strategy that isn't in it, simulating a job launched
    // under a different worldview than the one currently active.
    api.fetchDeployTemplates.mockResolvedValue([]);
    api.fetchResearchConfigs.mockResolvedValue([]);
    api.fetchLiveStrategies.mockResolvedValue([]);
    api.fetchBacktestsV2.mockResolvedValue({
      backtests: [
        {
          job_id: "job-1",
          strategy_id: "other-worldview-strategy",
          status: "running",
          created_at: "2026-01-01T00:00:00Z",
        },
      ],
    });

    render(
      <MemoryRouter initialEntries={["/"]}>
        <StrategiesView />
      </MemoryRouter>
    );

    const row = await screen.findByTestId("backtesting-row");
    fireEvent.click(row);
    const button = await screen.findByText("View strategy →");
    fireEvent.click(button);

    await waitFor(() => {
      expect(screen.getByTestId("promote-toast").textContent).toContain(
        "other-worldview-strategy"
      );
    });
  });
});
