/**
 * Tabs.test.jsx — rendered structure, active tab, and onChange wiring.
 */
import React from "react";
import { render, cleanup, fireEvent, screen } from "@testing-library/react";
import { describe, it, expect, afterEach, vi } from "vitest";
import Tabs from "./Tabs";

afterEach(cleanup);

const TABS = [
  { id: "overview", label: "Overview" },
  { id: "signals", label: "Signals", count: 12 },
  { id: "log", label: "Log" },
];

describe("Tabs — structure", () => {
  it("renders .tabs root with role=tablist", () => {
    render(<Tabs tabs={TABS} value="overview" onChange={() => {}} />);
    const root = document.querySelector(".tabs");
    expect(root).not.toBeNull();
    expect(root.getAttribute("role")).toBe("tablist");
  });

  it("renders one tab button per tab definition", () => {
    render(<Tabs tabs={TABS} value="overview" onChange={() => {}} />);
    const buttons = document.querySelectorAll("[role='tab']");
    expect(buttons.length).toBe(TABS.length);
  });

  it("renders tab labels as button text", () => {
    render(<Tabs tabs={TABS} value="overview" onChange={() => {}} />);
    const buttons = document.querySelectorAll("[role='tab']");
    expect(buttons[0].textContent).toContain("Overview");
    expect(buttons[1].textContent).toContain("Signals");
  });

  it("renders .tab-count when count is provided", () => {
    render(<Tabs tabs={TABS} value="signals" onChange={() => {}} />);
    const countEl = document.querySelector(".tab-count");
    expect(countEl).not.toBeNull();
    expect(countEl.textContent).toBe("12");
  });

  it("keeps count visible while exposing a stable accessible tab name", () => {
    render(
      <Tabs
        tabs={[{ id: "accepted", label: "Accepted", count: 3, ariaLabel: "Accepted" }]}
        value="accepted"
        onChange={() => {}}
      />
    );

    expect(screen.getByRole("tab", { name: "Accepted" })).toHaveTextContent("Accepted3");
    expect(screen.queryByRole("tab", { name: "Accepted 3" })).toBeNull();
  });

  it("marks the active tab with .active and aria-selected=true", () => {
    render(<Tabs tabs={TABS} value="signals" onChange={() => {}} />);
    const buttons = document.querySelectorAll("[role='tab']");
    expect(buttons[1].classList.contains("active")).toBe(true);
    expect(buttons[1].getAttribute("aria-selected")).toBe("true");
    expect(buttons[0].getAttribute("aria-selected")).toBe("false");
  });

  it("accepts string tabs (shorthand)", () => {
    render(<Tabs tabs={["a", "b"]} value="a" onChange={() => {}} />);
    const buttons = document.querySelectorAll("[role='tab']");
    expect(buttons.length).toBe(2);
    expect(buttons[0].textContent).toBe("a");
  });
});

describe("Tabs — interaction", () => {
  it("calls onChange with the tab id when clicked", () => {
    const onChange = vi.fn();
    render(<Tabs tabs={TABS} value="overview" onChange={onChange} />);
    const buttons = document.querySelectorAll("[role='tab']");
    fireEvent.click(buttons[2]);
    expect(onChange).toHaveBeenCalledWith("log");
  });
});
