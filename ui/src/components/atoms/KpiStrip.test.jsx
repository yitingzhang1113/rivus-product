/**
 * KpiStrip.test.jsx — rendered cells, labels, values, and delta tones.
 */
import React from "react";
import { render, cleanup } from "@testing-library/react";
import { describe, it, expect, afterEach } from "vitest";
import KpiStrip from "./KpiStrip";

afterEach(cleanup);

const ITEMS = [
  { label: "Sharpe", value: "1.42" },
  { label: "P&L", value: "+8.3%", delta: "+1.2%", tone: "up" },
  { label: "DD", value: "-4.1%", delta: "-0.5%", tone: "down" },
  { label: "Win", value: "61%", delta: "0", tone: "neutral" },
];

describe("KpiStrip — structure", () => {
  it("renders .kpi-strip root", () => {
    render(<KpiStrip items={ITEMS} />);
    expect(document.querySelector(".kpi-strip")).not.toBeNull();
  });

  it("renders one .kpi-cell per item", () => {
    render(<KpiStrip items={ITEMS} />);
    const cells = document.querySelectorAll(".kpi-cell");
    expect(cells.length).toBe(ITEMS.length);
  });

  it("renders the label text inside each cell", () => {
    render(<KpiStrip items={ITEMS} />);
    const cells = document.querySelectorAll(".kpi-cell");
    expect(cells[0].textContent).toContain("Sharpe");
    expect(cells[1].textContent).toContain("P&L");
  });

  it("renders the value text inside each cell", () => {
    render(<KpiStrip items={ITEMS} />);
    const cells = document.querySelectorAll(".kpi-cell");
    expect(cells[0].querySelector(".kpi-value").textContent).toBe("1.42");
    expect(cells[1].querySelector(".kpi-value").textContent).toBe("+8.3%");
  });

  it("renders delta only when provided", () => {
    render(<KpiStrip items={ITEMS} />);
    const cells = document.querySelectorAll(".kpi-cell");
    // cell[0] has no delta
    expect(cells[0].querySelector(".kpi-delta")).toBeNull();
    // cell[1] has delta
    const delta = cells[1].querySelector(".kpi-delta");
    expect(delta).not.toBeNull();
    expect(delta.textContent).toBe("+1.2%");
  });

  it("sets gridTemplateColumns based on item count", () => {
    render(<KpiStrip items={ITEMS} />);
    const strip = document.querySelector(".kpi-strip");
    expect(strip.style.gridTemplateColumns).toContain(`repeat(${ITEMS.length}`);
  });

  it("renders an empty strip when items is empty", () => {
    render(<KpiStrip items={[]} />);
    expect(document.querySelector(".kpi-strip")).not.toBeNull();
    expect(document.querySelectorAll(".kpi-cell").length).toBe(0);
  });
});
