/**
 * ResetPasswordView tests.
 *
 * Pins:
 *   - posts to /auth/reset-password with { token, new_password } then shows success
 *   - inputs start empty (no mock data)
 *   - submit stays disabled on mismatch, short password, or missing token
 *   - 400 shows the invalid/expired-link error
 *   - 422 shows the password-too-short error
 *   - "Back to sign in" fires onBackToLogin
 */
import React from "react";
import { render, screen, fireEvent, waitFor, cleanup, act } from "@testing-library/react";
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";

import ResetPasswordView from "./ResetPasswordView";

function fillPasswords(value, confirmValue = value) {
  fireEvent.change(screen.getByTestId("reset-password"), {
    target: { value },
  });
  fireEvent.change(screen.getByTestId("reset-confirm"), {
    target: { value: confirmValue },
  });
}

describe("ResetPasswordView", () => {
  beforeEach(() => {
    global.fetch = vi.fn();
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("renders empty password fields with submit disabled", () => {
    render(<ResetPasswordView token="tok-1" />);
    expect(screen.getByTestId("reset-password").value).toBe("");
    expect(screen.getByTestId("reset-confirm").value).toBe("");
    expect(screen.getByTestId("reset-submit")).toBeDisabled();
  });

  it("posts to /auth/reset-password with the token then shows success", async () => {
    global.fetch.mockResolvedValueOnce({ ok: true, status: 200 });
    render(<ResetPasswordView token="tok-1" />);
    fillPasswords("longenough1");
    await waitFor(() => expect(screen.getByTestId("reset-submit")).not.toBeDisabled());
    await act(async () => {
      fireEvent.click(screen.getByTestId("reset-submit"));
    });
    await waitFor(() => expect(screen.getByTestId("reset-success")).toBeTruthy());
    expect(global.fetch).toHaveBeenCalledTimes(1);
    const [url, opts] = global.fetch.mock.calls[0];
    expect(url).toBe("/auth/reset-password");
    expect(opts.method).toBe("POST");
    expect(JSON.parse(opts.body)).toEqual({
      token: "tok-1",
      new_password: "longenough1",
    });
  });

  it("keeps submit disabled on mismatch, short password, or missing token", () => {
    const { unmount } = render(<ResetPasswordView token="tok-1" />);
    fillPasswords("longenough1", "different1");
    expect(screen.getByTestId("reset-submit")).toBeDisabled();
    fillPasswords("short");
    expect(screen.getByTestId("reset-submit")).toBeDisabled();
    unmount();

    render(<ResetPasswordView token="" />);
    fillPasswords("longenough1");
    expect(screen.getByTestId("reset-submit")).toBeDisabled();
    expect(global.fetch).not.toHaveBeenCalled();
  });

  it("shows the invalid/expired-link error on 400", async () => {
    global.fetch.mockResolvedValueOnce({ ok: false, status: 400 });
    render(<ResetPasswordView token="tok-1" />);
    fillPasswords("longenough1");
    await act(async () => {
      fireEvent.click(screen.getByTestId("reset-submit"));
    });
    await waitFor(() =>
      expect(screen.getByTestId("reset-error").textContent).toBe(
        "This reset link is invalid or has expired"
      )
    );
    expect(screen.queryByTestId("reset-success")).toBeNull();
  });

  it("shows the password-too-short error on 422", async () => {
    global.fetch.mockResolvedValueOnce({ ok: false, status: 422 });
    render(<ResetPasswordView token="tok-1" />);
    fillPasswords("longenough1");
    await act(async () => {
      fireEvent.click(screen.getByTestId("reset-submit"));
    });
    await waitFor(() =>
      expect(screen.getByTestId("reset-error").textContent).toBe(
        "Password must be at least 8 characters"
      )
    );
  });

  it("fires onBackToLogin when the footer link is clicked", () => {
    const onBackToLogin = vi.fn();
    render(<ResetPasswordView token="tok-1" onBackToLogin={onBackToLogin} />);
    fireEvent.click(screen.getByTestId("reset-go-login"));
    expect(onBackToLogin).toHaveBeenCalledTimes(1);
  });
});
