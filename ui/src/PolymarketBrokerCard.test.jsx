import React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("./api", () => ({
  BASE: "",
  getAuthHeaders: vi.fn(() => ({ "X-Rivus-Token": "test-token" })),
  rivusFetch: vi.fn(),
}));

import { rivusFetch } from "./api";
import PolymarketBrokerCard from "./PolymarketBrokerCard";

function okResponse(body) {
  return {
    ok: true,
    json: async () => body,
  };
}

function statusResponse(overrides = {}) {
  return okResponse({
    connected: false,
    saved: false,
    storage_available: true,
    funder_tail: null,
    ...overrides,
  });
}

function input(label, selector) {
  return screen.getByLabelText(label, { selector });
}

describe("PolymarketBrokerCard", () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it("renders disconnected status without displaying secrets", async () => {
    rivusFetch.mockResolvedValue(statusResponse());

    render(<PolymarketBrokerCard />);

    expect(await screen.findByTestId("badge-polymarket")).toHaveTextContent("Not connected");
    expect(screen.getByText(/Required for live launch/i)).toBeInTheDocument();
    expect(screen.queryByText(/POLY_SECRET/i)).not.toBeInTheDocument();
  });

  it("renders connected status with saved flag and funder tail only", async () => {
    rivusFetch.mockResolvedValue(
      statusResponse({
        connected: true,
        saved: true,
        funder_tail: "ABCD",
        secret: "must-not-render",
      }),
    );

    render(<PolymarketBrokerCard />);

    expect(await screen.findByTestId("badge-polymarket")).toHaveTextContent("Connected");
    expect(screen.getByText("Saved: yes")).toBeInTheDocument();
    expect(screen.getByText("****ABCD")).toBeInTheDocument();
    expect(screen.queryByText("must-not-render")).not.toBeInTheDocument();
  });

  it("save posts the snake_case body and clears secret inputs after save", async () => {
    const rawSecret = "poly-secret-should-never-render";
    rivusFetch
      .mockResolvedValueOnce(statusResponse())
      .mockResolvedValueOnce(okResponse({ ok: true }))
      .mockResolvedValueOnce(
        statusResponse({ connected: true, saved: true, funder_tail: "BEEF" }),
      );

    render(<PolymarketBrokerCard />);

    await screen.findByTestId("badge-polymarket");
    fireEvent.change(input("API Key", "#polymarket-api-key"), {
      target: { value: "poly-api-key" },
    });
    fireEvent.change(input("Secret", "#polymarket-secret"), {
      target: { value: rawSecret },
    });
    fireEvent.change(input("Passphrase", "#polymarket-passphrase"), {
      target: { value: "poly-passphrase" },
    });
    fireEvent.change(input("Private Key", "#polymarket-private-key"), {
      target: { value: "poly-private-key" },
    });
    fireEvent.change(input("Funder Address", "#polymarket-funder-address"), {
      target: { value: "0xFunderBEEF" },
    });

    fireEvent.click(screen.getByTestId("save-polymarket-integration"));

    await waitFor(() => {
      const postCall = rivusFetch.mock.calls.find(
        ([url, opts]) =>
          url === "/api/integrations/polymarket/credentials" && opts?.method === "POST",
      );
      expect(postCall).toBeTruthy();
      expect(JSON.parse(postCall[1].body)).toEqual({
        api_key: "poly-api-key",
        secret: rawSecret,
        passphrase: "poly-passphrase",
        private_key: "poly-private-key",
        funder_address: "0xFunderBEEF",
      });
    });

    await waitFor(() => {
      expect(screen.queryByDisplayValue(rawSecret)).not.toBeInTheDocument();
    });
    expect(input("API Key", "#polymarket-api-key")).toHaveValue("");
    expect(input("Secret", "#polymarket-secret")).toHaveValue("");
    expect(input("Passphrase", "#polymarket-passphrase")).toHaveValue("");
    expect(input("Private Key", "#polymarket-private-key")).toHaveValue("");
    expect(input("Funder Address", "#polymarket-funder-address")).toHaveValue("");
    expect(screen.queryByText(rawSecret)).not.toBeInTheDocument();
    expect(await screen.findByText("Credentials saved.")).toBeInTheDocument();
  });

  it("delete calls the dedicated DELETE endpoint and refreshes status", async () => {
    rivusFetch
      .mockResolvedValueOnce(statusResponse({ connected: true, saved: true, funder_tail: "BEEF" }))
      .mockResolvedValueOnce(okResponse({ ok: true }))
      .mockResolvedValueOnce(statusResponse());

    render(<PolymarketBrokerCard />);

    expect(await screen.findByTestId("badge-polymarket")).toHaveTextContent("Connected");
    fireEvent.click(screen.getByTestId("clear-polymarket-integration"));

    await waitFor(() => {
      const deleteCall = rivusFetch.mock.calls.find(
        ([url, opts]) =>
          url === "/api/integrations/polymarket/credentials" && opts?.method === "DELETE",
      );
      expect(deleteCall).toBeTruthy();
    });
    expect(await screen.findByTestId("badge-polymarket")).toHaveTextContent("Not connected");
  });

  it("storage unavailable disables save", async () => {
    rivusFetch.mockResolvedValue(statusResponse({ storage_available: false }));

    render(<PolymarketBrokerCard />);

    expect(
      await screen.findByText(/Polymarket credential storage is unavailable right now/i),
    ).toBeInTheDocument();
    expect(screen.getByTestId("save-polymarket-integration")).toBeDisabled();
  });
});
