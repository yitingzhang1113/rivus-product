/**
 * MLTrainingForm — compute-worker Launch gate (spec AC 4).
 *
 * When the parent passes ``computeWorkerConfigured={false}``, the
 * Queue training button must be disabled, ``aria-disabled="true"`` must
 * be set, and the blocker copy
 * ``"Compute worker not configured — contact admin to set COMPUTE_WORKER_URL."``
 * must appear in the validation strip.
 *
 * Fail-closed semantics: when the prop is ``undefined`` (default) or
 * ``false``, the button must be gated by this rule. Only an explicit
 * ``true`` enables launch.
 *
 * The other "blockers" (run name, alphas, worldview, instruments,
 * date validity) are all satisfied in the fixtures below so the
 * compute-worker rule is the ONLY remaining blocker under test.
 */

import React from "react";
import { describe, expect, test, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import MLTrainingForm from "./MLTrainingForm";

const noop = () => {};

const VALID_PROPS = {
  onClose: noop,
  mode: "new",
  source: null,
  worldviews: [{ id: "wv-1", name: "Worldview 1" }],
  alphaPool: [{ id: "alpha-x", name: "alpha_x" }],
  alphaPoolLoading: false,
  availableInstruments: [{ id: "okx_perp:BTC-USDT-SWAP" }],
  onSubmit: noop,
  submitting: false,
  launchError: null,
};

const BLOCKER_COPY =
  "Compute worker not configured — contact admin to set COMPUTE_WORKER_URL.";

describe("MLTrainingForm — compute worker Launch gate", () => {
  test("Launch button is disabled and aria-disabled when computeWorkerConfigured is false", () => {
    render(
      <MLTrainingForm
        {...VALID_PROPS}
        computeWorkerConfigured={false}
      />,
    );

    const btn = screen.getByRole("button", { name: /Queue training run/i });
    expect(btn).toBeTruthy();
    // Button is rendered, but disabled.
    expect(btn.disabled).toBe(true);
    expect(btn.getAttribute("aria-disabled")).toBe("true");
  });

  test("blocker copy appears in the validation strip when compute worker is not configured", () => {
    render(
      <MLTrainingForm
        {...VALID_PROPS}
        computeWorkerConfigured={false}
      />,
    );

    // The validation strip joins blockers with " · ", so a substring match
    // against the unique blocker copy is the most reliable assertion.
    const validationText = screen.getByText(
      (content) => content.includes(BLOCKER_COPY),
    );
    expect(validationText).toBeTruthy();
  });

  test("Launch button is enabled when computeWorkerConfigured is true", () => {
    render(
      <MLTrainingForm
        {...VALID_PROPS}
        computeWorkerConfigured={true}
      />,
    );

    // model_backend is required (no default) — select one so the compute-worker
    // rule is the only variable under test.
    fireEvent.change(screen.getByTestId("model-backend-select"), {
      target: { value: "lightgbm" },
    });

    const btn = screen.getByRole("button", { name: /Queue training run/i });
    expect(btn.disabled).toBe(false);
    expect(btn.getAttribute("aria-disabled")).toBe("false");
    // Blocker copy must not appear.
    const found = screen.queryByText(
      (content) => content.includes(BLOCKER_COPY),
    );
    expect(found).toBeNull();
  });

  test("Launch button is disabled when computeWorkerConfigured is undefined (fail-closed default)", () => {
    render(<MLTrainingForm {...VALID_PROPS} />);

    const btn = screen.getByRole("button", { name: /Queue training run/i });
    expect(btn.disabled).toBe(true);
    expect(btn.getAttribute("aria-disabled")).toBe("true");
    const found = screen.getByText(
      (content) => content.includes(BLOCKER_COPY),
    );
    expect(found).toBeTruthy();
  });

  test("clicking the disabled Launch button does NOT fire onSubmit (no toast)", () => {
    const onSubmit = vi.fn();
    render(
      <MLTrainingForm
        {...VALID_PROPS}
        onSubmit={onSubmit}
        computeWorkerConfigured={false}
      />,
    );

    const btn = screen.getByRole("button", { name: /Queue training run/i });
    btn.click();
    // ``handleSubmit`` early-returns when ``blockers.length > 0`` so
    // the parent's onSubmit must not be invoked → no "Failed to launch"
    // toast can be triggered downstream.
    expect(onSubmit).not.toHaveBeenCalled();
  });
});
