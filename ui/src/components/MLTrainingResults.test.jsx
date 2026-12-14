import React from "react";
import { describe, expect, test } from "vitest";
import { render, screen } from "@testing-library/react";
import MLTrainingResults from "./MLTrainingResults";

const noop = () => {};

describe("MLTrainingResults", () => {
  test("renders complete-job KPI strip and tabs", () => {
    const job = {
      job_id: "abc123",
      name: "my_run",
      arch: "lgbm",
      label_type: "fwd_ret_48h",
      status: "complete",
      val_ic: 0.123,
      icir: 1.5,
      rank_ic: 0.1,
      hit_rate: 0.52,
      started_at: "2026-05-25T00:00:00Z",
    };
    render(
      <MLTrainingResults
        job={job}
        onFork={noop}
        onDeploy={noop}
        onCancel={noop}
        onLog={noop}
        onDelete={noop}
        onRerun={noop}
      />,
    );
    expect(screen.getByText("my_run")).toBeTruthy();
    // KPI labels rendered by Kicker — both the KPI strip and the per-fold
    // section share the "Val IC" label, so use getAllByText for robustness.
    expect(screen.getAllByText(/val ic/i).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/icir/i).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/hit rate/i).length).toBeGreaterThan(0);
  });

  test("reads completed-run VAL IC from nested metrics payload", () => {
    const job = {
      job_id: "seeded-complete",
      name: "Test Model v1",
      arch: "lgbm",
      label_type: "residual_cs_rank",
      status: "completed",
      metrics: { val_ic: 0.112 },
    };
    render(
      <MLTrainingResults
        job={job}
        onFork={noop}
        onDeploy={noop}
        onCancel={noop}
        onLog={noop}
        onDelete={noop}
        onRerun={noop}
      />,
    );
    expect(screen.getByText("0.112")).toBeTruthy();
  });

  test("renders failed state with error banner", () => {
    const job = {
      job_id: "abc456",
      name: "broken_run",
      arch: "xgb",
      label_type: "sign",
      status: "failed",
      error: "OOM during fold 3",
    };
    render(
      <MLTrainingResults
        job={job}
        onFork={noop}
        onDeploy={noop}
        onCancel={noop}
        onLog={noop}
        onDelete={noop}
        onRerun={noop}
      />,
    );
    // Both StatusPill and the inline failure banner render "FAILED" text.
    expect(screen.getAllByText("FAILED").length).toBeGreaterThan(0);
    expect(screen.getByText(/OOM during fold 3/)).toBeTruthy();
  });

  test("hides backend exception paths in failed state", () => {
    const job = {
      job_id: "abc789",
      name: "raw_exception_run",
      status: "failed",
      error:
        "flow_framework.v3.ml.trainer.InsufficientDataError: No models were trained — all folds had insufficient data.",
    };
    render(
      <MLTrainingResults
        job={job}
        onFork={noop}
        onDeploy={noop}
        onCancel={noop}
        onLog={noop}
        onDelete={noop}
        onRerun={noop}
      />,
    );
    expect(screen.queryByText(/flow_framework/)).toBeNull();
    expect(screen.queryByText(/InsufficientDataError/)).toBeNull();
    expect(screen.getByText(/No models were trained/)).toBeTruthy();
  });

  test("hides raw worker setup errors in failed state", () => {
    const job = {
      job_id: "worker-auth",
      name: "worker_auth_run",
      status: "failed",
      error: "worker dispatch failed: RIVUS_INTERNAL_SERVICE_TOKEN is required for worker reads",
    };
    render(
      <MLTrainingResults
        job={job}
        onFork={noop}
        onDeploy={noop}
        onCancel={noop}
        onLog={noop}
        onDelete={noop}
        onRerun={noop}
      />,
    );
    expect(screen.queryByText(/RIVUS_INTERNAL_SERVICE_TOKEN/)).toBeNull();
    expect(screen.getByText(/Worker authentication was not configured/)).toBeTruthy();
  });
});
