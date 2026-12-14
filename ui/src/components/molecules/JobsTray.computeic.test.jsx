/**
 * JobsTray — compute_ic kind rendering tests.
 *
 * Verifies that compute-IC jobs (kind="compute_ic") and campaigns
 * (kind="mining") are rendered correctly in the expanded tray and counted
 * correctly in the collapsed pill.
 */
import React from "react";
import { render, screen, cleanup } from "@testing-library/react";
import { describe, it, expect, afterEach } from "vitest";
import JobsTray from "./JobsTray";

afterEach(cleanup);

describe("JobsTray — compute_ic kind", () => {
  it("counts a running compute_ic job in the pill", () => {
    const jobs = [
      {
        id: "compute:eval-001",
        kind: "compute_ic",
        name: "Computing Alpha... — RC-volume-climax-reversal-0606",
        state: "running",
      },
    ];
    render(<JobsTray jobs={jobs} />);
    const pill = screen.getByRole("button", { name: /open jobs tray/i });
    expect(pill.textContent).toMatch(/1 running/);
    expect(pill.textContent).toMatch(/0 done/);
    expect(pill.textContent).toMatch(/0 failed/);
  });

  it("counts a done compute_ic job in the pill", () => {
    const jobs = [
      {
        id: "compute:eval-002",
        kind: "compute_ic",
        name: "Computing Alpha... — RC-volume-climax-reversal-0606",
        state: "done",
      },
    ];
    render(<JobsTray jobs={jobs} />);
    const pill = screen.getByRole("button", { name: /open jobs tray/i });
    expect(pill.textContent).toMatch(/0 running/);
    expect(pill.textContent).toMatch(/1 done/);
  });

  it("shows job name in expanded tray for compute_ic", () => {
    const jobs = [
      {
        id: "compute:eval-003",
        kind: "compute_ic",
        name: "Computing Alpha... — RC-volume-climax-reversal-0606",
        state: "running",
      },
    ];
    render(<JobsTray jobs={jobs} defaultExpanded />);
    expect(
      screen.getByText("Computing Alpha... — RC-volume-climax-reversal-0606")
    ).toBeInTheDocument();
  });

  it("shows 'running' status text for a running compute_ic job", () => {
    const jobs = [
      {
        id: "compute:eval-004",
        kind: "compute_ic",
        name: "Computing Alpha... — eval-004",
        state: "running",
      },
    ];
    render(<JobsTray jobs={jobs} defaultExpanded />);
    expect(screen.getByText("running")).toBeInTheDocument();
  });

  it("shows 'done' status text for a done compute_ic job", () => {
    const jobs = [
      {
        id: "compute:eval-005",
        kind: "compute_ic",
        name: "Computing Alpha... — eval-005",
        state: "done",
      },
    ];
    render(<JobsTray jobs={jobs} defaultExpanded />);
    expect(screen.getByText("done")).toBeInTheDocument();
  });
});

describe("JobsTray — mining campaign kind from compute_jobs surface", () => {
  it("counts running campaign in the pill", () => {
    const jobs = [
      {
        id: "campaign:camp-001",
        kind: "mining",
        name: "Alpha Mining Campaign — volume-climax-reversal",
        state: "running",
      },
    ];
    render(<JobsTray jobs={jobs} />);
    const pill = screen.getByRole("button", { name: /open jobs tray/i });
    expect(pill.textContent).toMatch(/1 running/);
  });

  it("shows campaign name in expanded tray", () => {
    const jobs = [
      {
        id: "campaign:camp-002",
        kind: "mining",
        name: "Alpha Mining Campaign — volume-climax-reversal",
        state: "running",
      },
    ];
    render(<JobsTray jobs={jobs} defaultExpanded />);
    expect(screen.getByText("Alpha Mining Campaign — volume-climax-reversal")).toBeInTheDocument();
  });
});

describe("JobsTray — combined ML + compute_ic + campaign counts", () => {
  it("pill reflects combined counts across all job kinds", () => {
    const jobs = [
      { id: "ml-1", kind: "ml_train", name: "ml train A", state: "running" },
      { id: "compute:e-1", kind: "compute_ic", name: "Computing Alpha... — camp1", state: "running" },
      { id: "compute:e-2", kind: "compute_ic", name: "Computing Alpha... — camp2", state: "done" },
      { id: "campaign:c-1", kind: "mining", name: "Alpha Mining Campaign — camp1", state: "running" },
      { id: "campaign:c-2", kind: "mining", name: "Alpha Mining Campaign — camp2", state: "failed" },
    ];
    render(<JobsTray jobs={jobs} />);
    const pill = screen.getByRole("button", { name: /open jobs tray/i });
    expect(pill.textContent).toMatch(/3 running/);
    expect(pill.textContent).toMatch(/1 done/);
    expect(pill.textContent).toMatch(/1 failed/);
  });
});
