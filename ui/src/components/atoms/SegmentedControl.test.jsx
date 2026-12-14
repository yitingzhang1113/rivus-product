/**
 * SegmentedControl.test.jsx — rendered structure, active state, and onChange.
 */
import React from "react";
import { render, cleanup, fireEvent } from "@testing-library/react";
import { describe, it, expect, afterEach, vi } from "vitest";
import SegmentedControl from "./SegmentedControl";

afterEach(cleanup);

const OPTIONS = [
  { value: "1d", label: "1D" },
  { value: "1w", label: "1W" },
  { value: "1m", label: "1M" },
];

describe("SegmentedControl — structure", () => {
  it("renders .seg root with role=group", () => {
    render(<SegmentedControl options={OPTIONS} value="1d" onChange={() => {}} />);
    const root = document.querySelector(".seg");
    expect(root).not.toBeNull();
    expect(root.getAttribute("role")).toBe("group");
  });

  it("renders one button per option", () => {
    render(<SegmentedControl options={OPTIONS} value="1d" onChange={() => {}} />);
    const buttons = document.querySelectorAll(".seg button");
    expect(buttons.length).toBe(OPTIONS.length);
  });

  it("renders option labels as button text", () => {
    render(<SegmentedControl options={OPTIONS} value="1d" onChange={() => {}} />);
    const buttons = document.querySelectorAll(".seg button");
    expect(buttons[0].textContent).toBe("1D");
    expect(buttons[1].textContent).toBe("1W");
    expect(buttons[2].textContent).toBe("1M");
  });

  it("marks the active option with .active and aria-pressed=true", () => {
    render(<SegmentedControl options={OPTIONS} value="1w" onChange={() => {}} />);
    const buttons = document.querySelectorAll(".seg button");
    expect(buttons[1].classList.contains("active")).toBe(true);
    expect(buttons[1].getAttribute("aria-pressed")).toBe("true");
    expect(buttons[0].getAttribute("aria-pressed")).toBe("false");
  });

  it("accepts string options (shorthand)", () => {
    render(<SegmentedControl options={["a", "b"]} value="a" onChange={() => {}} />);
    const buttons = document.querySelectorAll(".seg button");
    expect(buttons.length).toBe(2);
    expect(buttons[0].textContent).toBe("a");
  });
});

describe("SegmentedControl — interaction", () => {
  it("calls onChange with the option value when clicked", () => {
    const onChange = vi.fn();
    render(<SegmentedControl options={OPTIONS} value="1d" onChange={onChange} />);
    const buttons = document.querySelectorAll(".seg button");
    fireEvent.click(buttons[2]);
    expect(onChange).toHaveBeenCalledWith("1m");
  });
});
