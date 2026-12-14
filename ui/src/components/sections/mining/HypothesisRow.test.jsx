import React from "react";
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import HypothesisRow from "./HypothesisRow";

describe("HypothesisRow", () => {
  it("shows Insample development stages and no tuning-loop Test metric", () => {
    render(
      <HypothesisRow
        hyp={{
          slug: "mfs-rev-72",
          family: "pkg:Reversal72",
          status: "verdict",
          is_peak_ic: 0.042,
          oos_peak_ic: 0.91,
        }}
      />,
    );

    expect(screen.getByText("Proposed")).toBeInTheDocument();
    expect(screen.getByText("Impl")).toBeInTheDocument();
    expect(screen.getByText("Insample Eval")).toBeInTheDocument();
    expect(screen.getByText("Verdict")).toBeInTheDocument();
    expect(screen.queryByText("Test Eval")).toBeNull();
  });

  it("renders verdict text pill when verdict is present", () => {
    render(
      <HypothesisRow
        hyp={{
          slug: "mfs-rev-72",
          family: "pkg:Reversal72",
          status: "verdict",
          verdict: "PROMISING",
          is_peak_ic: 0.042,
        }}
      />,
    );
    expect(screen.getByText("PROMISING")).toBeInTheDocument();
  });

  it("renders is_peak_ic pill when present", () => {
    render(
      <HypothesisRow
        hyp={{
          slug: "mfs-rev-72",
          family: "pkg:Reversal72",
          status: "verdict",
          is_peak_ic: 0.042,
        }}
      />,
    );
    expect(screen.getByText(/Insample IC:.*0\.042/)).toBeInTheDocument();
  });

  it("renders is_peak_ir pill when present", () => {
    render(
      <HypothesisRow
        hyp={{
          slug: "mfs-rev-72",
          family: "pkg:Reversal72",
          status: "verdict",
          is_peak_ir: 0.25,
        }}
      />,
    );
    expect(screen.getByText(/Insample IR:.*0\.250/)).toBeInTheDocument();
  });

  it("renders residual_ic pill when present", () => {
    render(
      <HypothesisRow
        hyp={{
          slug: "mfs-rev-72",
          family: "pkg:Reversal72",
          status: "verdict",
          residual_ic: 0.031,
        }}
      />,
    );
    expect(screen.getByText(/Res IC:.*0\.031/)).toBeInTheDocument();
  });

  it("renders oos_peak_ic pill when present", () => {
    render(
      <HypothesisRow
        hyp={{
          slug: "mfs-rev-72",
          family: "pkg:Reversal72",
          status: "verdict",
          oos_peak_ic: 0.09,
        }}
      />,
    );
    expect(screen.getByText(/Test IC:.*0\.090/)).toBeInTheDocument();
  });

  it("omits pills for null/undefined fields — no 0.000 placeholders", () => {
    render(
      <HypothesisRow
        hyp={{
          slug: "mfs-rev-72",
          family: "pkg:Reversal72",
          status: "verdict",
          is_peak_ic: null,
          is_peak_ir: undefined,
          residual_ic: null,
          oos_peak_ic: null,
        }}
      />,
    );
    expect(screen.queryByText(/Insample IC/)).toBeNull();
    expect(screen.queryByText(/Insample IR/)).toBeNull();
    expect(screen.queryByText(/Res IC/)).toBeNull();
    expect(screen.queryByText(/Test IC/)).toBeNull();
  });

  it("does not render metric pills when status is not verdict", () => {
    render(
      <HypothesisRow
        hyp={{
          slug: "mfs-rev-72",
          family: "pkg:Reversal72",
          status: "implementing",
          is_peak_ic: 0.042,
          verdict: "PROMISING",
        }}
      />,
    );
    expect(screen.queryByText(/Insample IC/)).toBeNull();
    expect(screen.queryByText("PROMISING")).toBeNull();
  });
});
