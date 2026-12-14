/**
 * ViewCache.test.jsx — pins the lazy-mount / keep-mounted-after-activation contract.
 *
 * The motivation for ViewCache is preserving expensive view state across
 * sidebar navigation without eagerly mounting every workspace on first paint.
 * The load-bearing invariants:
 *   1. Only the active panel mounts initially.
 *   2. Once a panel becomes active it stays mounted across future switches.
 *   3. Inactive panels are still hidden via the HTML `hidden` attribute.
 */

import React, { useRef, useEffect } from "react";
import { render, screen, cleanup } from "@testing-library/react";
import { describe, it, expect, afterEach, vi } from "vitest";

import ViewCache from "./ViewCache.jsx";

afterEach(() => {
  cleanup();
});

describe("ViewCache", () => {
  it("mounts only the active panel on first render", () => {
    render(
      <ViewCache activeId="a">
        <ViewCache.Panel id="a"><div data-testid="content-a">A</div></ViewCache.Panel>
        <ViewCache.Panel id="b"><div data-testid="content-b">B</div></ViewCache.Panel>
        <ViewCache.Panel id="c"><div data-testid="content-c">C</div></ViewCache.Panel>
      </ViewCache>,
    );
    expect(screen.getByTestId("content-a")).toBeInTheDocument();
    expect(screen.queryByTestId("content-b")).not.toBeInTheDocument();
    expect(screen.queryByTestId("content-c")).not.toBeInTheDocument();
  });

  it("marks only the active panel with data-view-active=true", () => {
    render(
      <ViewCache activeId="b">
        <ViewCache.Panel id="a"><div data-testid="content-a" /></ViewCache.Panel>
        <ViewCache.Panel id="b"><div data-testid="content-b" /></ViewCache.Panel>
      </ViewCache>,
    );
    const panelA = screen.getByTestId("content-b")
      .closest("[data-view-cache='root']")
      .querySelector('[data-view-panel="a"]');
    const panelB = screen.getByTestId("content-b").closest("[data-view-panel]");
    expect(panelA).toHaveAttribute("data-view-active", "false");
    expect(panelB).toHaveAttribute("data-view-active", "true");
  });

  it("applies the HTML hidden attribute to inactive panels", () => {
    render(
      <ViewCache activeId="a">
        <ViewCache.Panel id="a"><div data-testid="content-a" /></ViewCache.Panel>
        <ViewCache.Panel id="b"><div data-testid="content-b" /></ViewCache.Panel>
      </ViewCache>,
    );
    const panelA = screen.getByTestId("content-a").closest("[data-view-panel]");
    const panelB = screen.getByTestId("content-a")
      .closest("[data-view-cache='root']")
      .querySelector('[data-view-panel="b"]');
    expect(panelA.hasAttribute("hidden")).toBe(false);
    expect(panelB.hasAttribute("hidden")).toBe(true);
  });

  it("switching activeId keeps a panel mounted after its first activation", () => {
    const mountSpy = vi.fn();
    function Tracker({ label }) {
      const ref = useRef(0);
      useEffect(() => {
        ref.current += 1;
        mountSpy(label, ref.current);
      }, [label]);
      return <div data-testid={`tracker-${label}`}>tracker-{label}</div>;
    }

    const { rerender } = render(
      <ViewCache activeId="a">
        <ViewCache.Panel id="a"><Tracker label="a" /></ViewCache.Panel>
        <ViewCache.Panel id="b"><Tracker label="b" /></ViewCache.Panel>
      </ViewCache>,
    );

    expect(mountSpy).toHaveBeenCalledTimes(1);
    expect(mountSpy).toHaveBeenCalledWith("a", 1);
    expect(screen.queryByTestId("tracker-b")).not.toBeInTheDocument();

    rerender(
      <ViewCache activeId="b">
        <ViewCache.Panel id="a"><Tracker label="a" /></ViewCache.Panel>
        <ViewCache.Panel id="b"><Tracker label="b" /></ViewCache.Panel>
      </ViewCache>,
    );

    expect(mountSpy).toHaveBeenCalledTimes(2);
    expect(mountSpy).toHaveBeenCalledWith("b", 1);
    expect(screen.getByTestId("tracker-b")).toBeInTheDocument();
    const panelB = screen.getByTestId("tracker-b").closest("[data-view-panel]");
    expect(panelB).toHaveAttribute("data-view-active", "true");

    rerender(
      <ViewCache activeId="a">
        <ViewCache.Panel id="a"><Tracker label="a" /></ViewCache.Panel>
        <ViewCache.Panel id="b"><Tracker label="b" /></ViewCache.Panel>
      </ViewCache>,
    );

    expect(mountSpy).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId("tracker-a")).toBeInTheDocument();
    expect(screen.getByTestId("tracker-b")).toBeInTheDocument();
  });

  it("stamps data-active-view on the cache root for outside introspection", () => {
    render(
      <ViewCache activeId="alpha-pool">
        <ViewCache.Panel id="alpha-pool"><div data-testid="rc" /></ViewCache.Panel>
      </ViewCache>,
    );
    const root = screen.getByTestId("rc").closest("[data-view-cache='root']");
    expect(root).toHaveAttribute("data-active-view", "alpha-pool");
  });

  it("throws when a Panel is rendered outside ViewCache", () => {
    // Suppress React's noisy error-boundary logging for this assertion
    // (the throw is the contract; the noise is not).
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    expect(() =>
      render(<ViewCache.Panel id="x"><div /></ViewCache.Panel>),
    ).toThrow(/ViewCache\.Panel/);
    spy.mockRestore();
  });
});
