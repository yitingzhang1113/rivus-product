/**
 * SettingsView tests — TDD step 10
 *
 * Verifies:
 *   1. Integration cards render with correct labels.
 *   2. "Configured" badge shown when flag is true; "Not configured" otherwise.
 *   3. Inputs are type="password" and never pre-filled (value always empty).
 *   4. Clicking Save fires POST /api/settings/credentials/<integration>.
 *   5. On Save success, badge updates to "Configured".
 *   6. Clicking Clear fires DELETE /api/settings/credentials/<integration>.
 *   7. On Clear success, badge updates to "Not configured".
 */

import React from "react";
import {
  render,
  screen,
  fireEvent,
  waitFor,
  cleanup,
} from "@testing-library/react";
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";

// Mock the api module
vi.mock("./api", () => ({
  BASE: "",
  rivusFetch: vi.fn(),
  getAuthHeaders: vi.fn(() => ({ "X-Rivus-Token": "test-token" })),
}));

import { rivusFetch } from "./api";
import SettingsView from "./SettingsView";

// All four credential cards are collapsed by default; open one to reach its inputs.
async function expandCard(integration) {
  fireEvent.click(await screen.findByTestId(`disclosure-${integration}`));
}

const ALL_INTEGRATIONS = [
  "Polymarket",
  "Coinbase",
  "OKX",
  "Kalshi",
];

const INITIAL_FLAGS = {
  coinbase: false,
  okx: false,
  kalshi: false,
};

function makeGetResponse(flags) {
  return {
    ok: true,
    json: async () => flags,
  };
}

function makePostDeleteResponse(flags) {
  return {
    ok: true,
    json: async () => flags,
  };
}

function mockSettingsApi({ updatedFlags = INITIAL_FLAGS } = {}) {
  rivusFetch.mockImplementation((url, opts = {}) => {
    if (url === "/api/integrations/polymarket/status") {
      return Promise.resolve(
        makeGetResponse({
          connected: true,
          saved: true,
          storage_available: true,
          funder_tail: "BEEF",
        }),
      );
    }
    if (url === "/api/integrations/polymarket/credentials") {
      return Promise.resolve(makePostDeleteResponse({ ok: true }));
    }
    if (url === "/api/integrations/okx/status") {
      return Promise.resolve(
        makeGetResponse({
          connected: false,
          provider: "okx",
          storage_available: true,
          status: null,
          last_verified_at: null,
          verify_error: null,
          key_tail: null,
        }),
      );
    }
    if (
      url.includes("/api/settings/credentials/") &&
      ["POST", "DELETE"].includes(opts?.method)
    ) {
      return Promise.resolve(makePostDeleteResponse(updatedFlags));
    }
    return Promise.resolve(makeGetResponse(INITIAL_FLAGS));
  });
}

describe("SettingsView", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    mockSettingsApi();
  });

  afterEach(() => {
    cleanup();
  });

  it("renders integration cards", async () => {
    render(<SettingsView token="test-token" />);
    for (const name of ALL_INTEGRATIONS) {
      expect((await screen.findAllByText(name)).length).toBeGreaterThan(0);
    }
  });

  it("renders accessible disclosure controls for credential cards", async () => {
    render(<SettingsView token="test-token" />);

    for (const integration of ["okx", "polymarket", "coinbase", "kalshi"]) {
      const control = await screen.findByTestId(`disclosure-${integration}`);
      expect(control).toHaveAttribute("aria-expanded", "false");
      expect(control).toHaveAccessibleName(/credentials/i);
      // All four use the same `.card` container with the badge in the header.
      const card = control.closest(".card");
      expect(card).not.toBeNull();
      expect(card.querySelector(`[data-testid="badge-${integration}"]`)).not.toBeNull();
    }
  });

  it("toggles integration disclosure panels without changing route", async () => {
    window.location.hash = "#/settings";

    render(<SettingsView token="test-token" />);
    const disclosure = await screen.findByTestId("disclosure-polymarket");

    expect(disclosure).toHaveAttribute("aria-expanded", "false");
    expect(
      screen.queryByLabelText("API Key", { selector: "#polymarket-api-key" }),
    ).not.toBeInTheDocument();

    fireEvent.click(disclosure);

    expect(disclosure).toHaveAttribute("aria-expanded", "true");
    expect(
      await screen.findByLabelText("API Key", { selector: "#polymarket-api-key" }),
    ).toBeInTheDocument();
    expect(window.location.hash).toBe("#/settings");

    fireEvent.click(disclosure);

    expect(disclosure).toHaveAttribute("aria-expanded", "false");
    expect(
      screen.queryByLabelText("API Key", { selector: "#polymarket-api-key" }),
    ).not.toBeInTheDocument();
    expect(window.location.hash).toBe("#/settings");
  });

  it("surfaces a credential-status load failure as an inline error", async () => {
    rivusFetch.mockImplementation((url) => {
      if (url === "/api/settings/credentials") {
        return Promise.resolve({ ok: false, status: 500 });
      }
      return Promise.resolve(makeGetResponse(INITIAL_FLAGS));
    });

    render(<SettingsView token="test-token" />);

    expect(
      await screen.findByText("Failed to load credential status (500)"),
    ).toBeInTheDocument();
  });

  it("shows Configured badge when flag is true", async () => {
    mockSettingsApi({ updatedFlags: { ...INITIAL_FLAGS, coinbase: true } });
    rivusFetch.mockImplementation((url, opts = {}) => {
      if (url === "/api/settings/credentials") {
        return Promise.resolve(makeGetResponse({ ...INITIAL_FLAGS, coinbase: true }));
      }
      if (url === "/api/integrations/polymarket/status") {
        return Promise.resolve(
          makeGetResponse({
            connected: true,
            saved: true,
            storage_available: true,
            funder_tail: "BEEF",
          }),
        );
      }
      if (url === "/api/integrations/okx/status") {
        return Promise.resolve(
          makeGetResponse({
            connected: false,
            provider: "okx",
            storage_available: true,
            status: null,
            last_verified_at: null,
            verify_error: null,
            key_tail: null,
          }),
        );
      }
      if (
        url.includes("/api/settings/credentials/") &&
        ["POST", "DELETE"].includes(opts?.method)
      ) {
        return Promise.resolve(makePostDeleteResponse({ ...INITIAL_FLAGS, coinbase: true }));
      }
      return Promise.resolve(makeGetResponse({ ...INITIAL_FLAGS, coinbase: true }));
    });

    render(<SettingsView token="test-token" />);
    expect(await screen.findByTestId("badge-coinbase")).toHaveTextContent("Configured");
    expect(await screen.findByTestId("badge-polymarket")).toHaveTextContent("Connected");
  });

  it("shows Not configured badge when flag is false", async () => {
    render(<SettingsView token="test-token" />);
    const badges = await screen.findAllByText("Not configured");
    expect(badges.length).toBeGreaterThanOrEqual(1);
  });

  it("renders inputs as type=password", async () => {
    render(<SettingsView token="test-token" />);
    await expandCard("polymarket");
    await screen.findByLabelText("API Key", { selector: "#polymarket-api-key" });
    const inputs = document.querySelectorAll("input[type='password']");
    expect(inputs.length).toBeGreaterThan(0);
  });

  it("inputs are never pre-filled — value is always empty string", async () => {
    render(<SettingsView token="test-token" />);
    await expandCard("polymarket");
    await screen.findByLabelText("API Key", { selector: "#polymarket-api-key" });
    const inputs = document.querySelectorAll("input[type='password']");
    for (const input of inputs) {
      expect(input.value).toBe("");
    }
  });

  it("uses the dedicated Polymarket card instead of the legacy settings credentials UI", async () => {
    render(<SettingsView token="test-token" />);
    await screen.findByTestId("badge-polymarket");
    await expandCard("polymarket");

    expect(screen.queryByTestId("save-polymarket")).not.toBeInTheDocument();
    expect(
      screen.queryByLabelText("API Key", { selector: "#polymarket-POLY_API_KEY" }),
    ).not.toBeInTheDocument();
    expect(screen.getByTestId("save-polymarket-integration")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("API Key", { selector: "#polymarket-api-key" }), {
      target: { value: "poly-api-key" },
    });
    fireEvent.change(screen.getByLabelText("Secret", { selector: "#polymarket-secret" }), {
      target: { value: "poly-secret" },
    });
    fireEvent.change(screen.getByLabelText("Passphrase", { selector: "#polymarket-passphrase" }), {
      target: { value: "poly-passphrase" },
    });
    fireEvent.change(screen.getByLabelText("Private Key", { selector: "#polymarket-private-key" }), {
      target: { value: "poly-private-key" },
    });
    fireEvent.change(
      screen.getByLabelText("Funder Address", { selector: "#polymarket-funder-address" }),
      {
        target: { value: "0xFunderBEEF" },
      },
    );
    fireEvent.click(screen.getByTestId("save-polymarket-integration"));

    await waitFor(() => {
      expect(
        rivusFetch.mock.calls.some(
          ([url, opts]) =>
            url === "/api/integrations/polymarket/credentials" && opts?.method === "POST",
        ),
      ).toBe(true);
    });
    expect(
      rivusFetch.mock.calls.some(([url]) =>
        String(url).includes("/api/settings/credentials/polymarket"),
      ),
    ).toBe(false);
  });

  it("does not render legacy Polymarket clear controls", async () => {
    mockSettingsApi();

    render(<SettingsView token="test-token" />);
    await screen.findByTestId("badge-polymarket");
    await expandCard("polymarket");

    expect(screen.queryByTestId("clear-polymarket")).not.toBeInTheDocument();
    expect(screen.getByTestId("clear-polymarket-integration")).toBeInTheDocument();
  });
});
