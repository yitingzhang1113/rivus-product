import React from "react";
import { describe, expect, test, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import CampaignList from "./CampaignList";

const BASE = {
  alphas: 3,
  accepted: 1,
  frozen: 1,
  hyp: "Mine RSI variants",
  worldview_id: "crypto-17-1d",
  started: "2026-06-11",
};

describe("CampaignList", () => {
  test("renders user-facing status labels", () => {
    render(
      <CampaignList
        campaigns={[
          {
            id: "RC-rsi-7970",
            status: "in_progress",
            ...BASE,
          },
        ]}
      />,
    );

    expect(screen.getByText("In progress")).toBeTruthy();
    expect(screen.queryByText("in_progress")).toBeNull();
  });

  test("renders canonical running status for active campaigns", () => {
    render(
      <CampaignList
        campaigns={[
          {
            id: "RC-running-1234",
            status: "running",
            ...BASE,
          },
        ]}
      />,
    );

    expect(screen.getByText("running")).toBeTruthy();
    expect(screen.queryByText("In progress")).toBeNull();
  });

  test("expands a row to show hypothesis, counts, and universe", () => {
    render(
      <CampaignList
        campaigns={[
          {
            id: "RC-expand",
            status: "running",
            ...BASE,
          },
        ]}
      />,
    );

    fireEvent.click(screen.getByTestId("campaign-expand-RC-expand"));
    const detail = screen.getByTestId("campaign-inline-detail-RC-expand");
    expect(detail).toHaveTextContent("Mine RSI variants");
    expect(detail).toHaveTextContent("3 alphas");
    expect(detail).toHaveTextContent("crypto-17-1d");
  });

  test("row actions call resume/stop/delete without requiring detail selection", () => {
    const onResume = vi.fn();
    const onStop = vi.fn();
    const onDelete = vi.fn();
    const onSelect = vi.fn();
    render(
      <CampaignList
        campaigns={[
          { id: "RC-run", status: "running", ...BASE },
          { id: "RC-fail", status: "failed", ...BASE },
        ]}
        onSelect={onSelect}
        onResume={onResume}
        onStop={onStop}
        onDelete={onDelete}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    expect(onStop).toHaveBeenCalledWith(expect.objectContaining({ id: "RC-run" }));
    expect(onSelect).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Resume" }));
    expect(onResume).toHaveBeenCalledWith(expect.objectContaining({ id: "RC-fail" }));

    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(onDelete).toHaveBeenCalledWith(expect.objectContaining({ id: "RC-fail" }));
  });
});
