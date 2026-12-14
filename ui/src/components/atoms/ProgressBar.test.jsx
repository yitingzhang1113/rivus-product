/**
 * ProgressBar.test.jsx — rendered structure, clamping, and tone variants.
 */
import React from "react";
import { render, cleanup } from "@testing-library/react";
import { describe, it, expect, afterEach } from "vitest";
import ProgressBar from "./ProgressBar";

afterEach(cleanup);

describe("ProgressBar — structure", () => {
  it("renders .progress root with role=progressbar", () => {
    render(<ProgressBar value={0.5} />);
    const bar = document.querySelector(".progress");
    expect(bar).not.toBeNull();
    expect(bar.getAttribute("role")).toBe("progressbar");
  });

  it("renders .progress-fill child", () => {
    render(<ProgressBar value={0.5} />);
    expect(document.querySelector(".progress-fill")).not.toBeNull();
  });

  it("sets fill width to 50% for value=0.5 max=1", () => {
    render(<ProgressBar value={0.5} max={1} />);
    const fill = document.querySelector(".progress-fill");
    expect(fill.style.width).toBe("50%");
  });

  it("sets fill width to 75% for value=75 max=100", () => {
    render(<ProgressBar value={75} max={100} />);
    const fill = document.querySelector(".progress-fill");
    expect(fill.style.width).toBe("75%");
  });

  it("clamps negative values to 0%", () => {
    render(<ProgressBar value={-10} />);
    const fill = document.querySelector(".progress-fill");
    expect(fill.style.width).toBe("0%");
  });

  it("clamps values over max to 100%", () => {
    render(<ProgressBar value={2} max={1} />);
    const fill = document.querySelector(".progress-fill");
    expect(fill.style.width).toBe("100%");
  });

  it("sets aria-valuenow to the computed pct", () => {
    render(<ProgressBar value={0.25} max={1} />);
    const bar = document.querySelector(".progress");
    expect(bar.getAttribute("aria-valuenow")).toBe("25");
  });
});

describe("ProgressBar — tone variants", () => {
  it.each([
    ["accent", ""],
    ["up", "up"],
    ["warn", "warn"],
  ])("tone=%s gives fill class '%s'", (tone, expectedFillClass) => {
    render(<ProgressBar tone={tone} value={0.5} />);
    const fill = document.querySelector(".progress-fill");
    expect(fill).not.toBeNull();
    if (expectedFillClass) {
      expect(fill.classList.contains(expectedFillClass)).toBe(true);
    } else {
      // accent — no extra class
      expect(fill.className.trim()).toBe("progress-fill");
    }
  });
});
