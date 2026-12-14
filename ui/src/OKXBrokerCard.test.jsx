import React from "react";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("./api", () => ({
  BASE: "",
  getAuthHeaders: vi.fn(() => ({ "X-Rivus-Token": "test-token" })),
  rivusFetch: vi.fn(),
}));

import { rivusFetch } from "./api";
import OKXBrokerCard from "./OKXBrokerCard";

function okResponse(body) {
  return {
    ok: true,
    json: async () => body,
  };
}

describe("OKXBrokerCard", () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it("renders OKX as optional when credentials are not connected", async () => {
    rivusFetch.mockResolvedValue(
      okResponse({
        connected: false,
        provider: "okx",
        storage_available: true,
        status: null,
        last_verified_at: null,
        verify_error: null,
        key_tail: null,
      }),
    );

    render(<OKXBrokerCard />);

    expect(await screen.findByText("Optional:")).toBeInTheDocument();
    expect(screen.getByText(/Alpha mining and research can run without them/i)).toBeInTheDocument();
    expect(screen.queryByText(/Failed to load OKX status/i)).toBeNull();
  });

  it("shows storage unavailability as a non-blocking warning", async () => {
    rivusFetch.mockResolvedValue(
      okResponse({
        connected: false,
        provider: "okx",
        storage_available: false,
        status: null,
        last_verified_at: null,
        verify_error: "Credential storage unavailable",
        key_tail: null,
      }),
    );

    render(<OKXBrokerCard />);

    expect(
      await screen.findByText(/OKX credential storage is unavailable right now/i),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /save & verify/i })).toBeDisabled();
    expect(screen.getByText(/This does not block alpha mining/i)).toBeInTheDocument();
  });
});
