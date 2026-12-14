/**
 * Banner.test.jsx — rendered structure and each tone variant.
 */
import React from "react";
import { render, cleanup } from "@testing-library/react";
import { describe, it, expect, afterEach } from "vitest";
import Banner from "./Banner";

afterEach(cleanup);

describe("Banner — structure", () => {
  it("renders the banner-mark and banner-head", () => {
    render(<Banner tone="accent" title="Test heading">Sub text</Banner>);
    const root = document.querySelector(".banner");
    expect(root).not.toBeNull();
    const head = root.querySelector(".banner-head");
    expect(head).not.toBeNull();
    expect(head.textContent).toBe("Test heading");
    const sub = root.querySelector(".banner-sub");
    expect(sub).not.toBeNull();
    expect(sub.textContent).toBe("Sub text");
  });

  it("renders the default mark glyph for accent tone", () => {
    render(<Banner tone="accent" />);
    const mark = document.querySelector(".banner-mark");
    expect(mark).not.toBeNull();
    expect(mark.textContent).toBe("▦");
  });

  it("renders a custom mark when provided", () => {
    render(<Banner mark="X" title="Custom" />);
    const mark = document.querySelector(".banner-mark");
    expect(mark.textContent).toBe("X");
  });

  it("renders actions slot when provided", () => {
    render(<Banner title="T" actions={<button type="button">OK</button>} />);
    const actions = document.querySelector(".banner-actions");
    expect(actions).not.toBeNull();
    expect(actions.querySelector("button").textContent).toBe("OK");
  });

  it("omits actions slot when not provided", () => {
    render(<Banner title="T" />);
    expect(document.querySelector(".banner-actions")).toBeNull();
  });
});

describe("Banner — tone variants", () => {
  it.each([
    ["accent", "▦", ""],
    ["up", "✓", "tone-up"],
    ["warn", "!", "tone-warn"],
    ["down", "✕", "tone-down"],
    ["info", "i", "tone-info"],
  ])("tone=%s renders default mark %s and class %s", (tone, expectedMark, expectedClass) => {
    render(<Banner tone={tone} title={`${tone} title`} />);
    const root = document.querySelector(".banner");
    expect(root).not.toBeNull();
    if (expectedClass) {
      expect(root.classList.contains(expectedClass)).toBe(true);
    }
    const mark = root.querySelector(".banner-mark");
    expect(mark.textContent).toBe(expectedMark);
  });
});
