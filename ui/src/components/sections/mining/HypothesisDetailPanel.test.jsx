/**
 * HypothesisDetailPanel — unit tests
 *
 * Verifies that the panel renders title, hypothesis text, alpha rows,
 * labeled sections, and fires onBack when the back button is clicked.
 */

import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import { describe, it, expect, vi } from "vitest";

import HypothesisDetailPanel from "./HypothesisDetailPanel";

const MOCK_HYPOTHESIS = {
  title: "Vol Spike Fade",
  hypothesis_full: "IF vol spikes THEN fade BECAUSE mean reversion applies",
  economic_rationale: "Excess volatility gets arb'd away by market makers",
  expected_mechanism: "Liquidity providers rebalance after vol shock",
  falsification_criteria: "Insample IC < 0.02 over 30-day rolling window",
  alpha_logic: {
    formula: "signal = -return_3d",
    inputs: ["close"],
    transforms: ["3 input bars trailing return", "cross-sectional rank"],
    parameters: { lookback_bars: 3 },
    direction: "long lower signal / short higher signal",
    implementation_notes: "Invert short-horizon momentum.",
  },
  implementation_code: "score = -(close / close.shift(3) - 1)",
  alphas: [
    { id: "h-vol-spike-001", name: "h-vol-spike-001", status: "accepted", ic: 0.12 },
    { id: "h-vol-spike-002", name: "h-vol-spike-002", status: "rejected", ic: 0.03 },
  ],
};

describe("HypothesisDetailPanel", () => {
  it("renders the data-testid", () => {
    render(<HypothesisDetailPanel hypothesis={MOCK_HYPOTHESIS} />);
    expect(screen.getByTestId("hypothesis-detail-panel")).toBeTruthy();
  });

  it("renders the title in amber bold when present", () => {
    render(<HypothesisDetailPanel hypothesis={MOCK_HYPOTHESIS} />);
    expect(screen.getByText("Vol Spike Fade")).toBeTruthy();
  });

  it("renders the full hypothesis text", () => {
    render(<HypothesisDetailPanel hypothesis={MOCK_HYPOTHESIS} />);
    expect(screen.getByText("IF vol spikes THEN fade BECAUSE mean reversion applies")).toBeTruthy();
  });

  it("renders economic_rationale section when present", () => {
    render(<HypothesisDetailPanel hypothesis={MOCK_HYPOTHESIS} />);
    expect(screen.getByText("Excess volatility gets arb'd away by market makers")).toBeTruthy();
  });

  it("renders expected_mechanism section when present", () => {
    render(<HypothesisDetailPanel hypothesis={MOCK_HYPOTHESIS} />);
    expect(screen.getByText("Liquidity providers rebalance after vol shock")).toBeTruthy();
  });

  it("renders falsification_criteria section when present", () => {
    render(<HypothesisDetailPanel hypothesis={MOCK_HYPOTHESIS} />);
    expect(screen.getByText("Insample IC < 0.02 over 30-day rolling window")).toBeTruthy();
  });

  it("renders formula, parameters, and expandable implementation snippet", () => {
    render(<HypothesisDetailPanel hypothesis={MOCK_HYPOTHESIS} />);
    expect(screen.getByText("Formula")).toBeTruthy();
    expect(screen.getByText("signal = -return_3d")).toBeTruthy();
    expect(screen.getByText("lookback_bars=3")).toBeTruthy();
    expect(screen.getByText("Implementation snippet")).toBeTruthy();
    expect(screen.getByText("score = -(close / close.shift(3) - 1)")).toBeTruthy();
  });

  it("renders alpha rows with name and status", () => {
    render(<HypothesisDetailPanel hypothesis={MOCK_HYPOTHESIS} />);
    expect(screen.getByText("h-vol-spike-001")).toBeTruthy();
    expect(screen.getByText("h-vol-spike-002")).toBeTruthy();
  });

  it("calls onBack when back button is clicked", () => {
    const onBack = vi.fn();
    render(<HypothesisDetailPanel hypothesis={MOCK_HYPOTHESIS} onBack={onBack} />);
    const backBtn = screen.getByRole("button", { name: /←/ });
    fireEvent.click(backBtn);
    expect(onBack).toHaveBeenCalledOnce();
  });

  it("does not render missing optional sections", () => {
    const hyp = {
      title: "Minimal Hypothesis",
      hypothesis_full: "IF A THEN B",
      alphas: [],
    };
    render(<HypothesisDetailPanel hypothesis={hyp} />);
    // The labeled section headers for missing fields should not appear
    expect(screen.queryByText(/Rationale/i)).toBeNull();
    expect(screen.queryByText(/Mechanism/i)).toBeNull();
    expect(screen.queryByText(/Falsification/i)).toBeNull();
  });

  it("renders without title gracefully", () => {
    const hyp = {
      hypothesis_full: "IF vol spikes THEN fade",
      alphas: [],
    };
    render(<HypothesisDetailPanel hypothesis={hyp} />);
    expect(screen.getByTestId("hypothesis-detail-panel")).toBeTruthy();
    expect(screen.getByText("IF vol spikes THEN fade")).toBeTruthy();
  });

  it("renders metric strip with peak_ic, peak_ir, residual_ic, oos_peak_ic", () => {
    const hyp = {
      title: "Test Alpha",
      alphas: [],
      peak_ic: 0.12,
      peak_ir: 0.31,
      residual_ic: 0.08,
      oos_peak_ic: 0.09,
    };
    render(<HypothesisDetailPanel hypothesis={hyp} />);
    expect(screen.getByTestId("hypothesis-metric-strip")).toBeTruthy();
    expect(screen.getByText(/Insample IC/)).toBeInTheDocument();
    expect(screen.getByText(/0\.120/)).toBeInTheDocument();
    expect(screen.getByText(/Insample IR/)).toBeInTheDocument();
    expect(screen.getByText(/0\.310/)).toBeInTheDocument();
    expect(screen.getByText(/Res IC/)).toBeInTheDocument();
    expect(screen.getByText(/0\.080/)).toBeInTheDocument();
    expect(screen.getByText(/Test IC/)).toBeInTheDocument();
    expect(screen.getByText(/0\.090/)).toBeInTheDocument();
  });

  it("omits metric strip when no quantitative metrics are present", () => {
    const hyp = {
      title: "No Metrics Yet",
      hypothesis_full: "IF A THEN B",
      alphas: [],
    };
    render(<HypothesisDetailPanel hypothesis={hyp} />);
    expect(screen.queryByTestId("hypothesis-metric-strip")).toBeNull();
  });

  it("renders partial metric strip — omits null fields, shows non-null only", () => {
    const hyp = {
      title: "Partial Metrics",
      alphas: [],
      peak_ic: 0.05,
      peak_ir: null,
      residual_ic: null,
      oos_peak_ic: null,
    };
    render(<HypothesisDetailPanel hypothesis={hyp} />);
    expect(screen.getByTestId("hypothesis-metric-strip")).toBeTruthy();
    expect(screen.getByText(/Insample IC/)).toBeInTheDocument();
    expect(screen.getByText(/0\.050/)).toBeInTheDocument();
    expect(screen.queryByText(/Insample IR/)).toBeNull();
    expect(screen.queryByText(/Res IC/)).toBeNull();
    expect(screen.queryByText(/Test IC/)).toBeNull();
  });
});
