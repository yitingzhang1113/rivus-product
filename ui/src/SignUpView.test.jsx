/**
 * SignUpView redesign tests.
 *
 * Pins:
 *   - posts to /auth/register
 *   - on 201/200 stores JWT and calls onComplete
 *   - on 409 shows "Username already taken"
 *   - inputs start empty (no mock data)
 *   - the redesigned brand card renders (login-card + brand-name)
 *   - "Already have an account?" fires onBackToLogin
 *   - Turnstile onError/onExpire shows error message and keeps submit disabled
 *   - Turnstile onSuccess clears the error
 */
import React from "react";
import { render, screen, fireEvent, waitFor, cleanup, act } from "@testing-library/react";
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";

import SignUpView from "./SignUpView";

// Mock Turnstile widget — captures callbacks via window.__turnstile so tests can invoke them.
vi.mock("@marsidev/react-turnstile", () => ({
  Turnstile: ({ onSuccess, onError, onExpire }) => {
    window.__turnstile = { onSuccess, onError, onExpire };
    return React.createElement("div", { "data-testid": "turnstile-widget" });
  },
}));

describe("SignUpView", () => {
  beforeEach(() => {
    localStorage.clear();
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

  it("renders the redesigned shell with empty inputs", () => {
    render(<SignUpView />);
    expect(screen.getByTestId("signup-username").value).toBe("");
    expect(screen.getByTestId("signup-email").value).toBe("");
    expect(screen.getByTestId("signup-password").value).toBe("");
    expect(screen.getByTestId("signup-confirm").value).toBe("");
    expect(document.querySelector(".login-card")).toBeTruthy();
    // Title appears in the h1 — match by role to avoid the submit button text.
    expect(screen.getByRole("heading", { name: /create account/i })).toBeTruthy();
    expect(screen.queryByText(/research & trading/i)).toBeNull();
  });

  it("posts to /auth/register and stores JWT on success", async () => {
    const onComplete = vi.fn();
    global.fetch.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => ({ turnstile_required: false, turnstile_site_key: "" }),
    });
    global.fetch.mockResolvedValueOnce({
      ok: true,
      status: 201,
      json: async () => ({
        token: "jwt-xyz",
        user_id: "u-9",
        username: "carol",
      }),
    });
    render(<SignUpView onComplete={onComplete} />);
    fireEvent.change(screen.getByTestId("signup-username"), { target: { value: "carol" } });
    fireEvent.change(screen.getByTestId("signup-email"), { target: { value: "c@example.com" } });
    fireEvent.change(screen.getByTestId("signup-password"), { target: { value: "longerthan8" } });
    fireEvent.change(screen.getByTestId("signup-confirm"), { target: { value: "longerthan8" } });
    await waitFor(() => expect(screen.getByTestId("signup-submit")).not.toBeDisabled());
    await act(async () => {
      fireEvent.click(screen.getByTestId("signup-submit"));
    });
    await waitFor(() => expect(onComplete).toHaveBeenCalledTimes(1));
    expect(global.fetch.mock.calls[0][0]).toBe("/auth/config");
    const [url, opts] = global.fetch.mock.calls[1];
    expect(url).toBe("/auth/register");
    expect(opts.method).toBe("POST");
    const body = JSON.parse(opts.body);
    expect(body.username).toBe("carol");
    expect(body.email).toBe("c@example.com");
    expect(body.password).toBe("longerthan8");
    expect(localStorage.getItem("rivus_jwt")).toBe("jwt-xyz");
  });

  it("shows 'Username already taken' on 409", async () => {
    global.fetch.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => ({ turnstile_required: false, turnstile_site_key: "" }),
    });
    global.fetch.mockResolvedValueOnce({ ok: false, status: 409 });
    render(<SignUpView />);
    fireEvent.change(screen.getByTestId("signup-username"), { target: { value: "dup" } });
    fireEvent.change(screen.getByTestId("signup-email"), { target: { value: "d@example.com" } });
    fireEvent.change(screen.getByTestId("signup-password"), { target: { value: "longerthan8" } });
    fireEvent.change(screen.getByTestId("signup-confirm"), { target: { value: "longerthan8" } });
    await waitFor(() => expect(screen.getByTestId("signup-submit")).not.toBeDisabled());
    await act(async () => {
      fireEvent.click(screen.getByTestId("signup-submit"));
    });
    await waitFor(() => {
      expect(screen.getByTestId("signup-error").textContent).toMatch(/username already taken/i);
    });
    expect(localStorage.getItem("rivus_jwt")).toBeNull();
  });

  it("explains backend bot-check enforcement when no Turnstile widget is configured", async () => {
    global.fetch.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => ({ turnstile_required: false, turnstile_site_key: "" }),
    });
    global.fetch.mockResolvedValueOnce({ ok: false, status: 403 });
    render(<SignUpView />);
    fireEvent.change(screen.getByTestId("signup-username"), { target: { value: "blocked" } });
    fireEvent.change(screen.getByTestId("signup-email"), { target: { value: "b@example.com" } });
    fireEvent.change(screen.getByTestId("signup-password"), { target: { value: "longerthan8" } });
    fireEvent.change(screen.getByTestId("signup-confirm"), { target: { value: "longerthan8" } });
    await waitFor(() => expect(screen.getByTestId("signup-submit")).not.toBeDisabled());
    await act(async () => {
      fireEvent.click(screen.getByTestId("signup-submit"));
    });
    await waitFor(() => {
      expect(screen.getByTestId("signup-error").textContent).toMatch(
        /bot check is required/i,
      );
    });
    expect(localStorage.getItem("rivus_jwt")).toBeNull();
  });

  it("fires onBackToLogin when 'Already have an account' is clicked", () => {
    const onBackToLogin = vi.fn();
    render(<SignUpView onBackToLogin={onBackToLogin} />);
    fireEvent.click(screen.getByTestId("signup-go-login"));
    expect(onBackToLogin).toHaveBeenCalledTimes(1);
  });
});

describe("SignUpView — Turnstile error feedback", () => {
  beforeEach(() => {
    localStorage.clear();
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
    render(<SignUpView />);
    await waitFor(() => expect(screen.getByTestId("turnstile-widget")).toBeTruthy());
    // Fill all required text fields so canSubmit depends only on turnstileToken
    fireEvent.change(screen.getByTestId("signup-username"), { target: { value: "alice" } });
    fireEvent.change(screen.getByTestId("signup-email"), { target: { value: "a@example.com" } });
    fireEvent.change(screen.getByTestId("signup-password"), { target: { value: "longerthan8" } });
    fireEvent.change(screen.getByTestId("signup-confirm"), { target: { value: "longerthan8" } });
    act(() => window.__turnstile.onError());
    expect(screen.getByTestId("turnstile-error").textContent).toBe(
      "Bot check failed to load — retrying…"
    );
    expect(screen.getByTestId("signup-submit")).toBeDisabled();
  });

  it("shows expiry message on Turnstile onExpire", async () => {
    render(<SignUpView />);
    await waitFor(() => expect(screen.getByTestId("turnstile-widget")).toBeTruthy());
    act(() => window.__turnstile.onExpire());
    expect(screen.getByTestId("turnstile-error").textContent).toBe(
      "Bot check expired — please wait…"
    );
  });

  it("clears Turnstile error and enables submit when onSuccess fires after an error", async () => {
    render(<SignUpView />);
    await waitFor(() => expect(screen.getByTestId("turnstile-widget")).toBeTruthy());
    fireEvent.change(screen.getByTestId("signup-username"), { target: { value: "alice" } });
    fireEvent.change(screen.getByTestId("signup-email"), { target: { value: "a@example.com" } });
    fireEvent.change(screen.getByTestId("signup-password"), { target: { value: "longerthan8" } });
    fireEvent.change(screen.getByTestId("signup-confirm"), { target: { value: "longerthan8" } });
    act(() => window.__turnstile.onError());
    expect(screen.getByTestId("turnstile-error")).toBeTruthy();
    act(() => window.__turnstile.onSuccess("valid-token"));
    expect(screen.queryByTestId("turnstile-error")).toBeNull();
    expect(screen.getByTestId("signup-submit")).not.toBeDisabled();
  });
});

describe("SignUpView — runtime auth config", () => {
  beforeEach(() => {
    localStorage.clear();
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

    render(<SignUpView />);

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

    render(<SignUpView />);

    await waitFor(() => {
      expect(screen.getByTestId("turnstile-config-error").textContent).toMatch(
        /public Turnstile site key is missing/i
      );
    });
    expect(screen.getByTestId("signup-submit")).toBeDisabled();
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

    render(<SignUpView />);

    await waitFor(() => expect(global.fetch.mock.calls[0][0]).toBe("/auth/config"));
    expect(screen.queryByTestId("turnstile-widget")).toBeNull();
  });
});
