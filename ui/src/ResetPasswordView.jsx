import React, { useState } from "react";
import Kicker from "./components/atoms/Kicker";
import { BASE } from "./api";

/**
 * Password reset form. Reads the ``token`` prop (passed in from the URL hash),
 * posts to ``/auth/reset-password``, then shows a success message with a
 * "Sign in →" link.
 *
 * Props:
 *   token         — the reset token from the URL hash query string
 *   onBackToLogin — called when the user clicks "Sign in →" after success
 *                   or "Back to sign in" on error
 */
export default function ResetPasswordView({ token, onBackToLogin }) {
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [success, setSuccess] = useState(false);
  const [error, setError] = useState(null);

  const canSubmit =
    password === confirm &&
    password.length >= 8 &&
    Boolean(token) &&
    !submitting;

  async function handleSubmit(e) {
    if (e && e.preventDefault) e.preventDefault();
    if (!canSubmit) return;
    setSubmitting(true);
    setError(null);

    let resp;
    try {
      resp = await fetch(`${BASE}/auth/reset-password`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token, new_password: password }),
      });
    } catch (err) {
      console.warn("reset-password fetch failed:", err);
      setError("Cannot reach Rivus server");
      setSubmitting(false);
      return;
    }

    if (resp.status === 400) {
      setError("This reset link is invalid or has expired");
      setSubmitting(false);
      return;
    }
    if (resp.status === 422) {
      setError("Password must be at least 8 characters");
      setSubmitting(false);
      return;
    }
    if (!resp.ok) {
      setError(`Reset failed (${resp.status})`);
      setSubmitting(false);
      return;
    }

    setSubmitting(false);
    setSuccess(true);
  }

  const inputStyle = {
    width: "100%",
    padding: "8px 10px",
    fontFamily: "var(--mono)",
    fontSize: 13,
    color: "var(--ink)",
    background: "var(--bg-1)",
    border: "1px solid var(--stroke-ghost)",
    borderRadius: 3,
    outline: "none",
    marginBottom: 14,
    boxSizing: "border-box",
  };

  const labelStyle = {
    display: "block",
    fontSize: 11,
    color: "var(--ink-fade)",
    marginBottom: 4,
    letterSpacing: "0.04em",
  };

  return (
    <div
      style={{
        flex: 1,
        minHeight: "100vh",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        background: "var(--bg-1)",
        color: "var(--ink)",
        fontFamily: "var(--mono)",
        padding: 24,
      }}
    >
      <form
        onSubmit={handleSubmit}
        style={{
          width: "100%",
          maxWidth: 420,
          border: "1px solid var(--stroke-ghost)",
          padding: "32px 28px",
          background: "var(--bg-2, transparent)",
          borderRadius: 4,
        }}
      >
        <Kicker style={{ color: "var(--accent)", marginBottom: 6 }}>
          RIVUS · RESET PASSWORD
        </Kicker>
        <div
          style={{
            fontSize: 18,
            color: "var(--ink)",
            marginBottom: 16,
            letterSpacing: "0.04em",
          }}
        >
          Set new password
        </div>

        {success ? (
          <div>
            <div
              data-testid="reset-success"
              style={{ fontSize: 13, color: "var(--ink)", lineHeight: 1.6, marginBottom: 16 }}
            >
              Password updated.{" "}
              {typeof onBackToLogin === "function" && (
                <button
                  type="button"
                  data-testid="reset-go-login"
                  onClick={onBackToLogin}
                  style={{
                    background: "none",
                    border: "none",
                    color: "var(--accent)",
                    cursor: "pointer",
                    textDecoration: "underline",
                    fontFamily: "var(--mono)",
                    fontSize: 13,
                    padding: 0,
                  }}
                >
                  Sign in →
                </button>
              )}
            </div>
          </div>
        ) : (
          <>
            <label htmlFor="rivus-reset-password" style={labelStyle}>
              NEW PASSWORD
            </label>
            <input
              id="rivus-reset-password"
              data-testid="reset-password"
              type="password"
              autoComplete="new-password"
              autoFocus
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              disabled={submitting}
              style={inputStyle}
            />

            <label htmlFor="rivus-reset-confirm" style={labelStyle}>
              CONFIRM NEW PASSWORD
            </label>
            <input
              id="rivus-reset-confirm"
              data-testid="reset-confirm"
              type="password"
              autoComplete="new-password"
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
              disabled={submitting}
              style={{ ...inputStyle, marginBottom: 16 }}
            />

            <button
              type="submit"
              className="btn btn-primary"
              data-testid="reset-submit"
              disabled={!canSubmit}
              style={{ width: "100%", justifyContent: "center" }}
            >
              {submitting ? "Updating…" : "Update password"}
            </button>

            {error && (
              <div
                data-testid="reset-error"
                role="alert"
                style={{
                  marginTop: 12,
                  fontSize: 12,
                  color: "var(--red, #f55)",
                  lineHeight: 1.4,
                }}
              >
                {error}
              </div>
            )}

            <div style={{ marginTop: 16, textAlign: "center" }}>
              {typeof onBackToLogin === "function" && (
                <button
                  type="button"
                  data-testid="reset-go-login"
                  onClick={onBackToLogin}
                  style={{
                    background: "none",
                    border: "none",
                    color: "var(--ink-fade)",
                    cursor: "pointer",
                    textDecoration: "underline",
                    fontFamily: "var(--mono)",
                    fontSize: 12,
                    padding: 0,
                  }}
                >
                  Back to sign in
                </button>
              )}
            </div>
          </>
        )}
      </form>
    </div>
  );
}
