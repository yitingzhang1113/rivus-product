/**
 * ForgotPasswordView redesign tests.
 *
 * Pins:
 *   - posts to /auth/forgot-password
 *   - always shows the same success message (no user enumeration)
 *   - input starts empty (no mock data)
 *   - the redesigned brand card renders
 *   - "Back to sign in" fires onBackToLogin
 *   - Turnstile onError/onExpire shows error message and keeps submit disabled
 */
import React from "react";
import { render, screen, fireEvent, waitFor, cleanup, act } from "@testing-library/react";
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";

import ForgotPasswordView from "./ForgotPasswordView";

// Mock Turnstile widget — captures callbacks via window.__turnstile so tests can invoke them.
vi.mock("@marsidev/react-turnstile", () => ({
  Turnstile: ({ onSuccess, onError, onExpire }) => {
    window.__turnstile = { onSuccess, onError, onExpire };
    return React.createElement("div", { "data-testid": "turnstile-widget" });
  },
}));

describe("ForgotPasswordView", () => {
  beforeEach(() => {
    global.fetch = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ turnstile_required: false, turnstile_site_key: "" }),
    });
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("renders the redesigned shell with an empty email field", () => {
    render(<ForgotPasswordView />);
    expect(screen.getByTestId("forgot-email").value).toBe("");
    expect(document.querySelector(".login-card")).toBeTruthy();
    expect(screen.getByRole("heading", { name: /forgot password/i })).toBeTruthy();
  });

  it("posts to /auth/forgot-password then shows success", async () => {
    global.fetch.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => ({ turnstile_required: false, turnstile_site_key: "" }),
    });
    global.fetch.mockResolvedValueOnce({ ok: true, status: 200 });
    render(<ForgotPasswordView />);
    fireEvent.change(screen.getByTestId("forgot-email"), {
      target: { value: "x@example.com" },
    });
    await waitFor(() => expect(screen.getByTestId("forgot-submit")).not.toBeDisabled());
    await act(async () => {
      fireEvent.click(screen.getByTestId("forgot-submit"));
    });
    await waitFor(() => expect(screen.getByTestId("forgot-success")).toBeTruthy());
    expect(global.fetch.mock.calls[0][0]).toBe("/auth/config");
    const [url, opts] = global.fetch.mock.calls[1];
    expect(url).toBe("/auth/forgot-password");
    expect(opts.method).toBe("POST");
    expect(JSON.parse(opts.body).email).toBe("x@example.com");
  });

  it("fires onBackToLogin when the footer link is clicked", () => {
    const onBackToLogin = vi.fn();
    render(<ForgotPasswordView onBackToLogin={onBackToLogin} />);
    fireEvent.click(screen.getByTestId("forgot-go-login"));
    expect(onBackToLogin).toHaveBeenCalledTimes(1);
  });
});

describe("ForgotPasswordView — Turnstile error feedback", () => {
  beforeEach(() => {
    global.fetch = vi.fn();
    vi.stubEnv("VITE_CLOUDFLARE_TURNSTILE_SITE_KEY", "test-site-key");
    delete window.__turnstile;
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.unstubAllEnvs();
  });

  it("shows error message and keeps submit disabled on Turnstile onError", async () => {
    render(<ForgotPasswordView />);
    await waitFor(() => expect(screen.getByTestId("turnstile-widget")).toBeTruthy());
    fireEvent.change(screen.getByTestId("forgot-email"), { target: { value: "x@example.com" } });
    act(() => window.__turnstile.onError());
    expect(screen.getByTestId("turnstile-error").textContent).toBe(
      "Bot check failed to load — retrying…"
    );
    expect(screen.getByTestId("forgot-submit")).toBeDisabled();
  });

  it("shows expiry message on Turnstile onExpire", async () => {
    render(<ForgotPasswordView />);
    await waitFor(() => expect(screen.getByTestId("turnstile-widget")).toBeTruthy());
    act(() => window.__turnstile.onExpire());
    expect(screen.getByTestId("turnstile-error").textContent).toBe(
      "Bot check expired — please wait…"
    );
  });
});

describe("ForgotPasswordView — runtime auth config", () => {
  beforeEach(() => {
    global.fetch = vi.fn();
    delete window.__turnstile;
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("renders Turnstile from /auth/config when the backend requires it", async () => {
    global.fetch.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => ({
        turnstile_required: true,
        turnstile_site_key: "runtime-site-key",
      }),
    });

    render(<ForgotPasswordView />);

    await waitFor(() => expect(screen.getByTestId("turnstile-widget")).toBeTruthy());
    expect(global.fetch.mock.calls[0][0]).toBe("/auth/config");
  });

  it("shows a configuration error when Turnstile is required but the site key is missing", async () => {
    global.fetch.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => ({
        turnstile_required: true,
        turnstile_site_key: "",
      }),
    });

    render(<ForgotPasswordView />);

    await waitFor(() => {
      expect(screen.getByTestId("turnstile-config-error").textContent).toMatch(
        /public Turnstile site key is missing/i
      );
    });
    expect(screen.getByTestId("forgot-submit")).toBeDisabled();
  });

  it("does not render Turnstile when runtime config disables it even with a site key", async () => {
    global.fetch.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => ({
        turnstile_required: false,
        turnstile_site_key: "runtime-site-key",
      }),
    });

    render(<ForgotPasswordView />);

    await waitFor(() => expect(global.fetch.mock.calls[0][0]).toBe("/auth/config"));
    expect(screen.queryByTestId("turnstile-widget")).toBeNull();
  });
});
