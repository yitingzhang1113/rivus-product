import React from "react";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";
import { describe, it, expect, afterEach, vi } from "vitest";
import JobsTray from "./JobsTray";

const BASE_JOB = {
  id: "job-1",
  kind: "ml_train",
  name: "test-run",
  state: "done",
  pct: 1.0,
};

afterEach(cleanup);

describe("JobsTray — collapsed pill counts", () => {
  it("counts running/done/failed/interrupted correctly", () => {
    const jobs = [
      { ...BASE_JOB, id: "j1", state: "running" },
      { ...BASE_JOB, id: "j2", state: "done" },
      { ...BASE_JOB, id: "j3", state: "done" },
      { ...BASE_JOB, id: "j4", state: "failed" },
      { ...BASE_JOB, id: "j5", state: "interrupted" },
    ];
    render(<JobsTray jobs={jobs} />);
    const pill = screen.getByRole("button", { name: /open jobs tray/i });
    expect(pill.textContent).toMatch(/1 running/);
    expect(pill.textContent).toMatch(/2 done/);
    expect(pill.textContent).toMatch(/1 failed/);
    expect(pill.textContent).toMatch(/1 interrupted/);
  });
});

describe("JobsTray — expanded job row status text", () => {
  it("shows 'failed' for state=failed (regression: previously showed 'done')", () => {
    const job = { ...BASE_JOB, state: "failed", eta_s: undefined };
    render(<JobsTray jobs={[job]} defaultExpanded />);
    expect(screen.getByText("failed")).toBeInTheDocument();
    // Confirm "done" is NOT displayed for a failed job
    expect(screen.queryByText("done")).not.toBeInTheDocument();
  });

  it("shows 'done' for state=done", () => {
    render(<JobsTray jobs={[{ ...BASE_JOB, state: "done" }]} defaultExpanded />);
    expect(screen.getByText("done")).toBeInTheDocument();
  });

  it("shows 'interrupted' for state=interrupted", () => {
    render(<JobsTray jobs={[{ ...BASE_JOB, state: "interrupted" }]} defaultExpanded />);
    expect(screen.getByText("interrupted")).toBeInTheDocument();
  });

  it("shows ETA for state=running when eta_s is set", () => {
    render(<JobsTray jobs={[{ ...BASE_JOB, state: "running", eta_s: 90 }]} defaultExpanded />);
    // formatEta(90) = "1m 30s"
    expect(screen.getByText("1m 30s")).toBeInTheDocument();
  });

  it("shows 'running' (not 'done') for state=running when eta_s is absent", () => {
    const job = { ...BASE_JOB, state: "running", eta_s: undefined };
    render(<JobsTray jobs={[job]} defaultExpanded />);
    expect(screen.queryByText("done")).not.toBeInTheDocument();
    expect(screen.getByText("running")).toBeInTheDocument();
  });
});

describe("JobsTray — job row click navigation", () => {
  it("calls onNavigate with the job object when a row is clicked", () => {
    const onNavigate = vi.fn();
    const job = { ...BASE_JOB, state: "done" };
    render(<JobsTray jobs={[job]} defaultExpanded onNavigate={onNavigate} />);
    const row = screen.getByRole("button", { name: /test-run/i });
    fireEvent.click(row);
    expect(onNavigate).toHaveBeenCalledTimes(1);
    expect(onNavigate).toHaveBeenCalledWith(expect.objectContaining({ id: "job-1" }));
  });

  it("calls onNavigate on Enter key", () => {
    const onNavigate = vi.fn();
    render(<JobsTray jobs={[BASE_JOB]} defaultExpanded onNavigate={onNavigate} />);
    const row = screen.getByRole("button", { name: /test-run/i });
    fireEvent.keyDown(row, { key: "Enter" });
    expect(onNavigate).toHaveBeenCalledTimes(1);
  });

  it("calls onNavigate on Space key", () => {
    const onNavigate = vi.fn();
    render(<JobsTray jobs={[BASE_JOB]} defaultExpanded onNavigate={onNavigate} />);
    const row = screen.getByRole("button", { name: /test-run/i });
    fireEvent.keyDown(row, { key: " " });
    expect(onNavigate).toHaveBeenCalledTimes(1);
  });

  it("renders rows as non-interactive when onNavigate is omitted", () => {
    render(<JobsTray jobs={[BASE_JOB]} defaultExpanded />);
    // No role=button for job rows when no onNavigate (only the close button exists)
    const buttons = screen.getAllByRole("button");
    // Only the close (×) button should be present, not the job row
    expect(buttons).toHaveLength(1);
    expect(buttons[0]).toHaveAttribute("aria-label", "close");
  });
});
