import React from "react";
import { describe, expect, test } from "vitest";
import { render, screen } from "@testing-library/react";
import MLTrainingProgress from "./MLTrainingProgress";

describe("MLTrainingProgress", () => {
  test("renders training job card with progress bar", () => {
    const job = {
      job_id: "job-1",
      name: "ml_csm_v6",
      arch: "lgbm",
      label_type: "fwd_ret_48h",
      status: "training",
      started_at: "2026-05-25T00:00:00Z",
      fold_history: [{ fold: 1 }],
    };
    render(
      <MLTrainingProgress
        job={job}
        selected={false}
        onClick={() => {}}
        nowMs={Date.now()}
      />,
    );
    expect(screen.getByTestId(`active-run-card-${job.job_id}`)).toBeTruthy();
    expect(screen.getByText(/ml_csm_v6/)).toBeTruthy();
  });

  test("renders queued state without progress bar", () => {
    const job = {
      job_id: "job-2",
      name: "queued_run",
      arch: "xgb",
      label_type: "sign",
      status: "queued",
      started_at: "2026-05-25T00:00:00Z",
    };
    render(
      <MLTrainingProgress
        job={job}
        selected
        onClick={() => {}}
        nowMs={Date.now()}
      />,
    );
    expect(screen.getByText(/waiting for worker/i)).toBeTruthy();
  });
});
