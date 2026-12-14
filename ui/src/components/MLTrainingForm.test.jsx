import React from "react";
import { beforeEach, describe, expect, test, vi } from "vitest";
import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";
import MLTrainingForm from "./MLTrainingForm";

// Prevent unmocked network calls from the worldview-id useEffect.
// The guard test below provides its own override where needed.
vi.mock("../api", () => ({
  fetchMLTrainingReadiness: vi.fn(async () => ({
    suggested: null,
    instruments: [],
    warnings: [],
  })),
}));

const noop = () => {};

describe("MLTrainingForm", () => {
  beforeEach(async () => {
    const { fetchMLTrainingReadiness } = await import("../api");
    fetchMLTrainingReadiness.mockReset();
    fetchMLTrainingReadiness.mockResolvedValue({
      suggested: null,
      instruments: [],
      warnings: [],
    });
  });

  test("renders drawer with default new-run configuration", () => {
    render(
      <MLTrainingForm
        onClose={noop}
        mode="new"
        source={null}
        worldviews={[{ id: "wv-1", name: "Worldview 1" }]}
        alphaPool={[]}
        alphaPoolLoading={false}
        availableInstruments={[]}
        onSubmit={noop}
        submitting={false}
        launchError={null}
      />,
    );
    expect(screen.getByTestId("ml-composer-drawer")).toBeTruthy();
    expect(screen.getByText(/Configure a new training run/)).toBeTruthy();
  });

  test("renders fork-mode header when sourcing from existing run", () => {
    const source = {
      job_id: "j-7",
      worldview_id: "wv-1",
      label_type: "fwd_ret_48h",
      arch: "lgbm",
      alpha_signal_ids: ["a1"],
      universe: ["BTC-USD"],
    };
    render(
      <MLTrainingForm
        onClose={noop}
        mode="fork"
        source={source}
        worldviews={[{ id: "wv-1", name: "Worldview 1" }]}
        alphaPool={[]}
        alphaPoolLoading={false}
        availableInstruments={[{ id: "BTC-USD" }]}
        onSubmit={noop}
        submitting={false}
        launchError={null}
      />,
    );
    expect(screen.getByText(/Fork & re-configure/)).toBeTruthy();
  });

  test("datesManuallyEdited guard: auto-population does not overwrite user-edited dates", async () => {
    // Override the mock to return a suggested window that would normally populate dates.
    const { fetchMLTrainingReadiness } = await import("../api");
    let resolveReadiness;
    fetchMLTrainingReadiness.mockReturnValueOnce(
      new Promise((resolve) => {
        resolveReadiness = resolve;
      }),
    );

    render(
      <MLTrainingForm
        onClose={noop}
        mode="new"
        source={null}
        worldviews={[{ id: "wv-1", name: "Worldview 1" }]}
        alphaPool={[]}
        alphaPoolLoading={false}
        availableInstruments={[]}
        onSubmit={noop}
        submitting={false}
        launchError={null}
      />,
    );

    const trainStartInput = screen.getByTestId("train-start-input");
    fireEvent.change(trainStartInput, { target: { value: "2021-06-15" } });

    await act(async () => {
      resolveReadiness({
        suggested: {
          worldview_train_start: "2023-01-01",
          worldview_train_end: "2024-06-01",
          label_type: "fwd_ret_48h",
          lookback_bars: 168,
          universe: [],
        },
        instruments: [],
        warnings: [],
      });
    });

    await waitFor(() => {
      expect(trainStartInput.value).toBe("2021-06-15");
    });

    // Regardless, confirm the component renders without throwing.
    expect(screen.getByTestId("ml-composer-drawer")).toBeTruthy();
  });

  test("worldview readiness populates train, validation, and OOS splits", async () => {
    const { fetchMLTrainingReadiness } = await import("../api");
    fetchMLTrainingReadiness.mockResolvedValueOnce({
      suggested: {
        worldview_train_start: "2021-06-01",
        worldview_train_end: "2024-09-24",
        validation_start: "2024-09-25",
        validation_end: "2024-09-30",
        oos_start: "2024-10-01",
        oos_end: "2026-06-04",
        label_type: "fwd_ret_48h",
        lookback_bars: 168,
        universe: [],
      },
      instruments: [],
      warnings: [],
    });

    render(
      <MLTrainingForm
        onClose={noop}
        mode="new"
        source={null}
        worldviews={[{ id: "wv-1", name: "Worldview 1" }]}
        alphaPool={[]}
        alphaPoolLoading={false}
        availableInstruments={[]}
        onSubmit={noop}
        submitting={false}
        launchError={null}
      />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("train-start-input").value).toBe("2021-06-01");
      expect(screen.getByTestId("train-end-input").value).toBe("2024-09-24");
      expect(screen.getByTestId("validation-start-input").value).toBe("2024-09-25");
      expect(screen.getByTestId("validation-end-input").value).toBe("2024-09-30");
      expect(screen.getByTestId("oos-start-input").value).toBe("2024-10-01");
      expect(screen.getByTestId("oos-end-input").value).toBe("2026-06-04");
    });
  });

  test("alpha picker supports search and select-all for the visible window", async () => {
    render(
      <MLTrainingForm
        onClose={noop}
        mode="new"
        source={null}
        worldviews={[{ id: "wv-1", name: "Worldview 1" }]}
        alphaPool={[
          { id: "btc-mom", name: "BTC momentum", family: "momentum" },
          { id: "eth-mom", name: "ETH momentum", family: "momentum" },
          { id: "sol-value", name: "SOL value", family: "value" },
        ]}
        alphaPoolLoading={false}
        availableInstruments={[]}
        onSubmit={noop}
        submitting={false}
        launchError={null}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText(/3 of 3 selected/)).toBeTruthy();
    });

    const search = screen.getByPlaceholderText("search alphas");
    fireEvent.change(search, { target: { value: "momentum" } });

    expect(screen.getByText("BTC momentum")).toBeTruthy();
    expect(screen.getByText("ETH momentum")).toBeTruthy();
    expect(screen.queryByText("SOL value")).toBeNull();

    fireEvent.click(screen.getByTestId("alpha-picker-deselect-all"));
    await waitFor(() => {
      expect(screen.getByText(/1 of 3 selected/)).toBeTruthy();
    });

    fireEvent.click(screen.getByTestId("alpha-picker-select-all"));
    await waitFor(() => {
      expect(screen.getByText(/3 of 3 selected/)).toBeTruthy();
    });
  });

  test("worldview readiness instruments are auto-selected when they arrive", async () => {
    const { fetchMLTrainingReadiness } = await import("../api");
    fetchMLTrainingReadiness.mockResolvedValueOnce({
      suggested: {
        worldview_train_start: "2021-06-01",
        worldview_train_end: "2024-06-22",
        validation_start: "2024-06-23",
        validation_end: "2024-09-30",
        oos_start: "2024-10-01",
        oos_end: "2026-06-04",
        universe: ["okx_perp:BTC-USDT-SWAP", "okx_perp:ETH-USDT-SWAP"],
      },
      instruments: [
        {
          id: "okx_perp:BTC-USDT-SWAP",
          bar_start: "2021-06-01",
          bar_end: "2026-06-04",
        },
        {
          id: "okx_perp:ETH-USDT-SWAP",
          bar_start: "2021-06-01",
          bar_end: "2026-06-04",
        },
      ],
      warnings: [],
    });

    render(
      <MLTrainingForm
        onClose={noop}
        mode="new"
        source={null}
        worldviews={[{ id: "wv-1", name: "Worldview 1" }]}
        alphaPool={[{ id: "btc-mom", name: "BTC momentum" }]}
        alphaPoolLoading={false}
        availableInstruments={[
          { id: "okx_perp:BTC-USDT-SWAP" },
          { id: "okx_perp:ETH-USDT-SWAP" },
          { id: "okx_perp:SOL-USDT-SWAP" },
        ]}
        onSubmit={noop}
        submitting={false}
        launchError={null}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText(/2 of 2 selected/)).toBeTruthy();
      expect(screen.getByText(/okx_perp:BTC-USDT-SWAP/)).toBeTruthy();
      expect(screen.queryByText(/2021-06-01/)).toBeNull();
    });
  });

  test("launch payload omits date overrides", async () => {
    const onSubmit = vi.fn();
    render(
      <MLTrainingForm
        onClose={noop}
        mode="new"
        source={null}
        worldviews={[{ id: "wv-1", name: "Worldview 1" }]}
        alphaPool={[{ id: "btc-mom", name: "BTC momentum" }]}
        alphaPoolLoading={false}
        availableInstruments={[{ id: "okx_perp:BTC-USDT-SWAP" }]}
        onSubmit={onSubmit}
        submitting={false}
        launchError={null}
        computeWorkerConfigured={true}
      />,
    );

    // model_backend is required (no default) — pick one before the form is Ready.
    fireEvent.change(screen.getByTestId("model-backend-select"), {
      target: { value: "xgboost" },
    });
    await waitFor(() => {
      expect(screen.getByText(/Ready/)).toBeTruthy();
    });
    fireEvent.click(screen.getByRole("button", { name: "Queue training run" }));

    expect(onSubmit).toHaveBeenCalledTimes(1);
    const payload = onSubmit.mock.calls[0][0];
    expect(payload.worldview_id).toBe("wv-1");
    expect(payload.lookback_bars).toBe(60);
    expect(payload.model_backend).toBe("xgboost");
    expect(payload.start_date).toBeUndefined();
    expect(payload.end_date).toBeUndefined();
    expect(payload.splits).toBeUndefined();
  });

  test("launch payload omits `universe` entirely when the user has not narrowed the instrument selection", async () => {
    // RV-ml-readiness-equity-fix-e327 / ADR-133: the server falls back to the
    // worldview's full declared universe when `universe` is falsy. Submitting
    // any narrower slice (e.g. the top-10 `suggested.universe`) is the exact
    // bug this covers — the default, untouched selection must submit no
    // `universe` key at all, not a set of ids.
    const { fetchMLTrainingReadiness } = await import("../api");
    fetchMLTrainingReadiness.mockResolvedValueOnce({
      suggested: {
        worldview_train_start: "2021-06-01",
        worldview_train_end: "2024-06-22",
        universe: ["okx_perp:BTC-USDT-SWAP"],
      },
      instruments: [
        {
          id: "okx_perp:BTC-USDT-SWAP",
          bar_start: "2021-06-01",
          bar_end: "2026-06-04",
        },
        {
          id: "okx_perp:ETH-USDT-SWAP",
          bar_start: "2021-06-01",
          bar_end: "2026-06-04",
        },
      ],
      warnings: [],
    });

    const onSubmit = vi.fn();
    render(
      <MLTrainingForm
        onClose={noop}
        mode="new"
        source={null}
        worldviews={[{ id: "wv-1", name: "Worldview 1" }]}
        alphaPool={[{ id: "btc-mom", name: "BTC momentum" }]}
        alphaPoolLoading={false}
        availableInstruments={[
          { id: "okx_perp:BTC-USDT-SWAP" },
          { id: "okx_perp:ETH-USDT-SWAP" },
        ]}
        onSubmit={onSubmit}
        submitting={false}
        launchError={null}
        computeWorkerConfigured={true}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText(/2 of 2 selected/)).toBeTruthy();
    });

    fireEvent.change(screen.getByTestId("model-backend-select"), {
      target: { value: "lightgbm" },
    });
    await waitFor(() => {
      expect(screen.getByText(/Ready/)).toBeTruthy();
    });
    fireEvent.click(screen.getByRole("button", { name: "Queue training run" }));

    expect(onSubmit).toHaveBeenCalledTimes(1);
    const payload = onSubmit.mock.calls[0][0];
    expect("universe" in payload).toBe(false);
  });

  test("default selection matches the full covered instrument list, not the truncated suggested.universe slice, at the production prop shape", async () => {
    // The only production caller (MLTrainingView.jsx) always renders with
    // availableInstruments={[]} — readiness instruments arrive later, purely
    // async, via fetchMLTrainingReadiness. Prior to this fix, the default
    // selection was seeded from `suggested.universe` (server.py caps this at
    // compute_candidates[:10]), so a worldview with N > 10 covered
    // instruments displayed "10 of N selected" while `handleSubmit` (untouched
    // by the user) omitted `universe` and silently submitted all N — a
    // display/submission mismatch caught in review. The fix seeds the
    // default selection from the full `instruments` list instead, so the
    // display and the (omitted, server-defaulted) submission agree.
    const { fetchMLTrainingReadiness } = await import("../api");
    fetchMLTrainingReadiness.mockResolvedValueOnce({
      suggested: {
        worldview_train_start: "2021-06-01",
        worldview_train_end: "2024-06-22",
        // Deliberately narrower than `instruments` below, mirroring
        // server.py's real compute_candidates[:10] cap.
        universe: ["okx_perp:BTC-USDT-SWAP"],
      },
      instruments: [
        {
          id: "okx_perp:BTC-USDT-SWAP",
          bar_start: "2021-06-01",
          bar_end: "2026-06-04",
        },
        {
          id: "okx_perp:ETH-USDT-SWAP",
          bar_start: "2021-06-01",
          bar_end: "2026-06-04",
        },
        {
          id: "okx_perp:SOL-USDT-SWAP",
          bar_start: "2021-06-01",
          bar_end: "2026-06-04",
        },
      ],
      warnings: [],
    });

    const onSubmit = vi.fn();
    render(
      <MLTrainingForm
        onClose={noop}
        mode="new"
        source={null}
        worldviews={[{ id: "wv-1", name: "Worldview 1" }]}
        alphaPool={[{ id: "btc-mom", name: "BTC momentum" }]}
        alphaPoolLoading={false}
        availableInstruments={[]}
        onSubmit={onSubmit}
        submitting={false}
        launchError={null}
        computeWorkerConfigured={true}
      />,
    );

    // Display must reflect all 3 covered instruments, not suggested.universe's 1.
    await waitFor(() => {
      expect(screen.getByText(/3 of 3 selected/)).toBeTruthy();
    });

    fireEvent.change(screen.getByTestId("model-backend-select"), {
      target: { value: "lightgbm" },
    });
    await waitFor(() => {
      expect(screen.getByText(/Ready/)).toBeTruthy();
    });
    fireEvent.click(screen.getByRole("button", { name: "Queue training run" }));

    // Untouched selection -> `universe` omitted, server defaults to the
    // worldview's full declared universe (which, since the picker showed all
    // 3, is exactly what the user saw and approved).
    expect(onSubmit).toHaveBeenCalledTimes(1);
    const payload = onSubmit.mock.calls[0][0];
    expect("universe" in payload).toBe(false);
  });

  test("launch payload includes `universe` once the user explicitly interacts with the instrument selector", async () => {
    const { fetchMLTrainingReadiness } = await import("../api");
    fetchMLTrainingReadiness.mockResolvedValueOnce({
      suggested: {
        worldview_train_start: "2021-06-01",
        worldview_train_end: "2024-06-22",
        universe: ["okx_perp:BTC-USDT-SWAP"],
      },
      instruments: [
        {
          id: "okx_perp:BTC-USDT-SWAP",
          bar_start: "2021-06-01",
          bar_end: "2026-06-04",
        },
        {
          id: "okx_perp:ETH-USDT-SWAP",
          bar_start: "2021-06-01",
          bar_end: "2026-06-04",
        },
      ],
      warnings: [],
    });

    const onSubmit = vi.fn();
    render(
      <MLTrainingForm
        onClose={noop}
        mode="new"
        source={null}
        worldviews={[{ id: "wv-1", name: "Worldview 1" }]}
        alphaPool={[{ id: "btc-mom", name: "BTC momentum" }]}
        alphaPoolLoading={false}
        availableInstruments={[
          { id: "okx_perp:BTC-USDT-SWAP" },
          { id: "okx_perp:ETH-USDT-SWAP" },
        ]}
        onSubmit={onSubmit}
        submitting={false}
        launchError={null}
        computeWorkerConfigured={true}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText(/2 of 2 selected/)).toBeTruthy();
    });

    // Everything is already selected by default, so one click deselects all
    // and a second click re-selects all — round-tripping back to a valid,
    // non-empty selection while still having explicitly touched the picker.
    // Use the band-header `<button>` (role "button") rather than
    // InstrumentPicker's own checkbox-labeled toggle (role "checkbox") —
    // both render the same "select all"/"deselect all" text.
    fireEvent.click(screen.getByRole("button", { name: "deselect all" }));
    fireEvent.click(screen.getByRole("button", { name: "select all" }));
    await waitFor(() => {
      expect(screen.getByText(/2 of 2 selected/)).toBeTruthy();
    });

    fireEvent.change(screen.getByTestId("model-backend-select"), {
      target: { value: "lightgbm" },
    });
    await waitFor(() => {
      expect(screen.getByText(/Ready/)).toBeTruthy();
    });
    fireEvent.click(screen.getByRole("button", { name: "Queue training run" }));

    expect(onSubmit).toHaveBeenCalledTimes(1);
    const payload = onSubmit.mock.calls[0][0];
    expect(payload.universe).toEqual([
      "okx_perp:BTC-USDT-SWAP",
      "okx_perp:ETH-USDT-SWAP",
    ]);
  });

  test("launch is blocked until a model backend is chosen (no default)", async () => {
    const onSubmit = vi.fn();
    render(
      <MLTrainingForm
        onClose={noop}
        mode="new"
        source={null}
        worldviews={[{ id: "wv-1", name: "Worldview 1" }]}
        alphaPool={[{ id: "btc-mom", name: "BTC momentum" }]}
        alphaPoolLoading={false}
        availableInstruments={[{ id: "okx_perp:BTC-USDT-SWAP" }]}
        onSubmit={onSubmit}
        submitting={false}
        launchError={null}
        computeWorkerConfigured={true}
      />,
    );

    // With no backend selected the Queue button is gated and clicking is a no-op.
    const btn = screen.getByRole("button", { name: "Queue training run" });
    expect(btn.disabled).toBe(true);
    expect(
      screen.getByText((c) => c.includes("Model backend required")),
    ).toBeTruthy();
    btn.click();
    expect(onSubmit).not.toHaveBeenCalled();

    // Choosing a backend clears the blocker and enables launch.
    fireEvent.change(screen.getByTestId("model-backend-select"), {
      target: { value: "lightgbm" },
    });
    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: "Queue training run" }).disabled,
      ).toBe(false);
    });
  });
});
