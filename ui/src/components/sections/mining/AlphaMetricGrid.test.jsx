import React from "react";
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import AlphaMetricGrid from "./AlphaMetricGrid";

vi.mock("../../charts/LineChart", () => ({
  default: ({ data, yDomain }) => (
    <div
      data-testid="line-chart"
      data-points={Array.isArray(data) ? data.length : 0}
      data-y-domain={yDomain ? yDomain.join(",") : ""}
    />
  ),
}));

vi.mock("../../charts/BarChart", () => ({
  default: () => <div data-testid="bar-chart" />,
}));

vi.mock("../../charts/QuintileBar", () => ({
  default: () => <div data-testid="quintile-bar" />,
}));

describe("AlphaMetricGrid", () => {
  it("explains bounded metrics and pins turnover/coverage charts to 0..1", () => {
    render(
      <AlphaMetricGrid
        metrics={{
          turnover: [
            { t: 1, v: 0 },
            { t: 2, v: 0 },
          ],
          coverage: [
            { t: 1, v: 1 },
            { t: 2, v: 1 },
          ],
        }}
      />,
    );

    const lineCharts = screen.getAllByTestId("line-chart");
    expect(lineCharts).toHaveLength(2);
    expect(lineCharts.map((chart) => chart.dataset.yDomain)).toEqual([
      "0,1",
      "0,1",
    ]);
    expect(
      screen.getByLabelText(/Normalized mean rank change between adjacent bars/),
    ).toBeInTheDocument();
    expect(
      screen.getByLabelText(/Fraction of worldview instruments with finite signal values/),
    ).toBeInTheDocument();
  });
});
