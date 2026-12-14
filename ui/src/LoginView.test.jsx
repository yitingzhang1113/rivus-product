/**
 * LoginView redesign tests.
 *
 * Pins the contract that survives the visual redesign:
 *   - the form posts to the real /auth/login endpoint (no mock data)
 *   - on 200 stores JWT in localStorage under "rivus_jwt"
 *   - on 200 calls onComplete()
 *   - on 401 shows "Invalid credentials" inline
 *   - inputs do NOT carry hardcoded credentials (no defaultValue="admin")
 *   - "Sign up" and "Forgot password" links fire onSignUp / onForgot
 *   - the redesigned brand card renders (login-card + brand-name)
 */
import React from "react";
import { render, screen, fireEvent, waitFor, cleanup, act } from "@testing-library/react";
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";

import LoginView from "./LoginView";

describe("LoginView", () => {
  beforeEach(() => {
    localStorage.clear();
    delete window.google;
    global.fetch = vi.fn((url) => {
      if (url === "/auth/config") {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({ google_client_id: null }),
        });
      }
      return Promise.reject(new Error(`Unhandled fetch: ${url}`));
    });
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    delete window.google;
  });

  it("renders the redesigned brand card with no hardcoded credentials", () => {
    render(<LoginView />);
    const username = screen.getByTestId("login-username");
    const password = screen.getByTestId("login-password");
    // No mock data: inputs must start empty.
    expect(username.value).toBe("");
    expect(password.value).toBe("");
    expect(screen.queryByText(/agent backend/i)).toBeNull();
    expect(screen.queryByDisplayValue(/claude agent sdk/i)).toBeNull();
    // Brand card is the design hallmark — verify the new shell renders.
    expect(document.querySelector(".login-card")).toBeTruthy();
    expect(screen.getByRole("heading", { name: /welcome back/i })).toBeTruthy();
    expect(screen.queryByText(/research & trading/i)).toBeNull();
  });

  it("posts to /auth/login, stores JWT and calls onComplete on 200", async () => {
    const onComplete = vi.fn();
    global.fetch.mockImplementation((url) => {
      if (url === "/auth/config") {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({ google_client_id: null }),
        });
      }
      if (url === "/auth/login") {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({
            token: "jwt-abc-123",
            user_id: "u-1",
            username: "alice",
          }),
        });
      }
      return Promise.reject(new Error(`Unhandled fetch: ${url}`));
    });
    render(<LoginView onComplete={onComplete} />);
    fireEvent.change(screen.getByTestId("login-username"), { target: { value: "alice" } });
    fireEvent.change(screen.getByTestId("login-password"), { target: { value: "secret" } });
    await act(async () => {
      fireEvent.click(screen.getByTestId("login-submit"));
    });
    await waitFor(() => expect(onComplete).toHaveBeenCalledTimes(1));
    const loginCall = global.fetch.mock.calls.find(([url]) => url === "/auth/login");
    expect(loginCall).toBeTruthy();
    const [url, opts] = loginCall;
    expect(url).toBe("/auth/login");
    expect(opts.method).toBe("POST");
    expect(JSON.parse(opts.body)).toEqual({ username: "alice", password: "secret" });
    expect(localStorage.getItem("rivus_jwt")).toBe("jwt-abc-123");
    expect(localStorage.getItem("rivus_username")).toBe("alice");
    expect(localStorage.getItem("rivus_backend")).toBeNull();
  });

  it("shows 'Invalid credentials' on 401 and does not store a JWT", async () => {
    global.fetch.mockImplementation((url) => {
      if (url === "/auth/config") {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({ google_client_id: null }),
        });
      }
      if (url === "/auth/login") {
        return Promise.resolve({ ok: false, status: 401 });
      }
      return Promise.reject(new Error(`Unhandled fetch: ${url}`));
    });
    render(<LoginView />);
    fireEvent.change(screen.getByTestId("login-username"), { target: { value: "bob" } });
    fireEvent.change(screen.getByTestId("login-password"), { target: { value: "wrong" } });
    await act(async () => {
      fireEvent.click(screen.getByTestId("login-submit"));
    });
    await waitFor(() => {
      expect(screen.getByTestId("login-error").textContent).toMatch(/invalid credentials/i);
    });
    expect(localStorage.getItem("rivus_jwt")).toBeNull();
  });

  it("renders Google Sign-In when configured and exchanges the credential", async () => {
    const onComplete = vi.fn();
    let googleCallback;
    window.google = {
      accounts: {
        id: {
          initialize: vi.fn((config) => {
            googleCallback = config.callback;
          }),
          renderButton: vi.fn((element) => {
            element.innerHTML = "<button type=\"button\">Continue with Google</button>";
          }),
        },
      },
    };
    global.fetch.mockImplementation((url, opts) => {
      if (url === "/auth/config") {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({ google_client_id: "google-client.apps.googleusercontent.com" }),
        });
      }
      if (url === "/auth/google") {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({
            token: "jwt-google-123",
            user_id: "u-google",
            username: "alice",
          }),
        });
      }
      return Promise.reject(new Error(`Unhandled fetch: ${url}`));
    });

    render(<LoginView onComplete={onComplete} />);

    await waitFor(() => expect(window.google.accounts.id.initialize).toHaveBeenCalled());
    expect(window.google.accounts.id.renderButton).toHaveBeenCalled();

    await act(async () => {
      googleCallback({ credential: "google-id-token" });
    });

    await waitFor(() => expect(onComplete).toHaveBeenCalledTimes(1));
    const googleCall = global.fetch.mock.calls.find(([url]) => url === "/auth/google");
    expect(JSON.parse(googleCall[1].body)).toEqual({ credential: "google-id-token" });
    expect(localStorage.getItem("rivus_jwt")).toBe("jwt-google-123");
    expect(localStorage.getItem("rivus_user_id")).toBe("u-google");
    expect(localStorage.getItem("rivus_username")).toBe("alice");
  });

  it("shows a Google Sign-In error without storing a JWT", async () => {
    let googleCallback;
    window.google = {
      accounts: {
        id: {
          initialize: vi.fn((config) => {
            googleCallback = config.callback;
          }),
          renderButton: vi.fn(),
        },
      },
    };
    global.fetch.mockImplementation((url) => {
      if (url === "/auth/config") {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({ google_client_id: "google-client.apps.googleusercontent.com" }),
        });
      }
      if (url === "/auth/google") {
        return Promise.resolve({
          ok: false,
          status: 401,
          text: async () => JSON.stringify({ detail: "Invalid Google credential" }),
        });
      }
      return Promise.reject(new Error(`Unhandled fetch: ${url}`));
    });

    render(<LoginView />);
    await waitFor(() => expect(window.google.accounts.id.initialize).toHaveBeenCalled());

    await act(async () => {
      googleCallback({ credential: "bad-google-id-token" });
    });

    await waitFor(() => {
      expect(screen.getByTestId("login-error").textContent).toMatch(/invalid google credential/i);
    });
    expect(localStorage.getItem("rivus_jwt")).toBeNull();
  });

  it("fires onSignUp / onForgot when footer links are clicked", () => {
    const onSignUp = vi.fn();
    const onForgot = vi.fn();
    render(<LoginView onSignUp={onSignUp} onForgot={onForgot} />);
    fireEvent.click(screen.getByTestId("login-go-signup"));
    fireEvent.click(screen.getByTestId("login-go-forgot"));
    expect(onSignUp).toHaveBeenCalledTimes(1);
    expect(onForgot).toHaveBeenCalledTimes(1);
  });
});
