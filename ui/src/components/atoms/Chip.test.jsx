/**
 * Chip.test.jsx — rendered structure and tone variants.
 */
import React from "react";
import { render, cleanup } from "@testing-library/react";
import { describe, it, expect, afterEach } from "vitest";
import Chip from "./Chip";

afterEach(cleanup);

describe("Chip — structure", () => {
  it("renders with .chip base class", () => {
    render(<Chip>label</Chip>);
    const chip = document.querySelector(".chip");
    expect(chip).not.toBeNull();
    expect(chip.textContent).toContain("label");
  });

  it("renders chip-dot when dot=true", () => {
    render(<Chip dot={true}>label</Chip>);
    expect(document.querySelector(".chip-dot")).not.toBeNull();
  });

  it("does not render chip-dot by default", () => {
    render(<Chip>label</Chip>);
    expect(document.querySelector(".chip-dot")).toBeNull();
  });

  it("forwards extra props to the span", () => {
    render(<Chip data-testid="my-chip">X</Chip>);
    expect(document.querySelector("[data-testid='my-chip']")).not.toBeNull();
  });
});

describe("Chip — tone variants", () => {
  it.each([
    ["neutral", ""],
    ["accent", "accent"],
    ["up", "up"],
    ["down", "down"],
    ["warn", "warn"],
    ["info", "info"],
    ["violet", "violet"],
  ])("tone=%s gets class '%s'", (tone, expectedClass) => {
    render(<Chip tone={tone}>{tone}</Chip>);
    const chip = document.querySelector(".chip");
    expect(chip).not.toBeNull();
    if (expectedClass) {
      expect(chip.classList.contains(expectedClass)).toBe(true);
    } else {
      // neutral — no tone class beyond .chip
      expect(chip.className.trim()).toBe("chip");
    }
    expect(chip.textContent).toContain(tone);
  });
});
