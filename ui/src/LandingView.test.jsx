import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./api", () => ({
  fetchMcpTools: vi.fn(),
}));

import LandingView from "./LandingView";
import { fetchMcpTools } from "./api";

function mockCatalogSources() {
  fetchMcpTools.mockResolvedValue([
    {
      name: "start_autoresearch",
      description: "Launch an alpha or ML research campaign.",
      page: "alpha",
      prompt: "Start research",
    },
  ]);
}

describe("LandingView", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockCatalogSources();
  });

  it("presents MCP usage, documentation, and subscription surfaces", async () => {
    render(<LandingView />);

    expect(
      screen.getByRole("heading", { name: "Rivus service console" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("heading", {
        name: "Endpoint usage and recent history",
      }),
    ).toBeInTheDocument();
    expect(screen.getByText("/mcp")).toBeInTheDocument();
    expect(screen.getAllByText("Pending")).toHaveLength(2);
    expect(screen.getByText("Waiting on MCP audit events")).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "MCP service sections" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Documentation" })).toBeInTheDocument();
    expect(screen.getByText(/joined with the existing Rivus billing usage summaries/)).toBeInTheDocument();
    expect(screen.queryByText(/Until then, the guide below/)).not.toBeInTheDocument();
    expect(await screen.findByText("alpha", {}, { timeout: 2000 })).toBeInTheDocument();
    expect(screen.queryByText("start_autoresearch")).not.toBeInTheDocument();
    expect(screen.queryByText("READY")).not.toBeInTheDocument();

    expect(
      screen.getByRole("heading", {
        name: "Data inputs, ranges, instruments, and alphas",
      }),
    ).toBeInTheDocument();
    expect(screen.getByText("Global data catalog")).toBeInTheDocument();
    expect(screen.getByText("Data availability")).toBeInTheDocument();
    expect(screen.getByText("Public alphas")).toBeInTheDocument();
    expect(screen.queryByText("Crypto core")).not.toBeInTheDocument();
    expect(screen.queryByText("crypto:BTC-USD")).not.toBeInTheDocument();
    expect(screen.queryByText("Momentum alpha")).not.toBeInTheDocument();

    expect(
      screen.getByRole("heading", {
        name: "Select a tier and connect Stripe",
      }),
    ).toBeInTheDocument();
    expect(screen.getByText("Billing source required")).toBeInTheDocument();
    expect(screen.getByText("Billing catalog not connected")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Open Stripe setup" }),
    ).toBeInTheDocument();
    expect(fetchMcpTools).toHaveBeenCalledTimes(1);
  }, 10000);

  it("lets users select a subscription tier and use landing CTAs", () => {
    const onOpenSettings = vi.fn();
    const scrollIntoView = vi.fn();
    window.HTMLElement.prototype.scrollIntoView = scrollIntoView;
    render(<LandingView onOpenSettings={onOpenSettings} />);

    fireEvent.click(screen.getByRole("button", { name: "Open Settings" }));
    fireEvent.click(
      screen.getByRole("button", { name: "Open Stripe setup" }),
    );

    expect(onOpenSettings).toHaveBeenCalledTimes(2);
    fireEvent.click(screen.getByRole("button", { name: "Documentation" }));
    expect(scrollIntoView).toHaveBeenCalledWith({
      behavior: "smooth",
      block: "start",
    });
    expect(screen.getByText("STRIPE HANDOFF REQUIRED")).toBeInTheDocument();
  });

  it("shows all documented Stripe lifecycle steps in order", () => {
    render(<LandingView />);

    const steps = within(screen.getByText("Stripe hookup path").closest(".card"))
      .getAllByRole("listitem")
      .map((step) => step.textContent);

    expect(steps.slice(-4)).toEqual([
      "Publish billing tiers from the backend",
      "Create a Stripe checkout session",
      "Return with confirmed subscription state",
      "Expose MCP entitlement from Rivus billing",
    ]);
  });

  it("does not invent catalog entries when sources are empty", async () => {
    fetchMcpTools.mockResolvedValue([]);

    render(<LandingView />);

    await waitFor(() => {
      expect(screen.getByText("no published tool groups")).toBeInTheDocument();
    });
    expect(screen.getByText("global source pending")).toBeInTheDocument();
    expect(screen.getByText("instruments pending")).toBeInTheDocument();
    expect(screen.getByText(/No public alpha catalog is exposed yet/)).toBeInTheDocument();
  });

  it("catalog load failure renders Retry; clicking re-runs the load and clears the error", async () => {
    // First load fails; the beforeEach default mock resolves the retry.
    fetchMcpTools.mockRejectedValueOnce(new Error("catalog unavailable"));
    render(<LandingView />);

    const errorNotes = await screen.findAllByText(
      /could not be loaded from Rivus/i
    );
    // The tool-groups SourceError renders the retry affordance (spec 016).
    expect(errorNotes.length).toBe(1);
    const retryButtons = screen.getAllByRole("button", { name: "Retry" });
    expect(retryButtons.length).toBe(1);

    fireEvent.click(retryButtons[0]);

    expect(
      await screen.findByText("alpha", {}, { timeout: 2000 })
    ).toBeInTheDocument();
    expect(screen.queryByText(/could not be loaded from Rivus/i)).toBeNull();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    expect(fetchMcpTools).toHaveBeenCalledTimes(2);
  });
});
