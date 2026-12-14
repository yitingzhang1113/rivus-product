import React, { useEffect, useState } from "react";
import { Turnstile } from "@marsidev/react-turnstile";
import { RivusLogo } from "./components/atoms";
import { BASE } from "./api";

/**
 * Forgot-password form. Posts to ``/auth/forgot-password``.
 *
 * Always shows the same success message regardless of whether the
 * email exists — prevents user enumeration.
 *
 * Props:
 *   onBackToLogin — called when the user clicks "Back to sign in"
 */
// retry: "auto" re-attempts on failure; 3 s is faster than the 8 s library default
// while still giving the Cloudflare edge time to respond.
const TURNSTILE_OPTIONS = { retry: "auto", retryInterval: 3000 };

export default function ForgotPasswordView({ onBackToLogin }) {
  const [email, setEmail] = useState("");
  const [turnstileToken, setTurnstileToken] = useState(null);
  const [turnstileError, setTurnstileError] = useState(null);
  const fallbackTurnstileSiteKey = import.meta.env.VITE_CLOUDFLARE_TURNSTILE_SITE_KEY || "";
  const [authConfig, setAuthConfig] = useState({
    turnstileRequired: false,
    turnstileSiteKey: "",
    loaded: false,
  });
  const [submitting, setSubmitting] = useState(false);
  const [submitted, setSubmitted] = useState(false);

  function resetTurnstile(msg) {
    setTurnstileToken(null);
    setTurnstileError(msg);
  }

  useEffect(() => {
    let cancelled = false;

    async function loadAuthConfig() {
      try {
        const resp = await fetch(`${BASE}/auth/config`);
        if (!resp.ok) {
          if (!cancelled) {
            setAuthConfig({
              turnstileRequired: Boolean(fallbackTurnstileSiteKey),
              turnstileSiteKey: fallbackTurnstileSiteKey,
              loaded: true,
            });
          }
          return;
        }
        const body = await resp.json();
        if (cancelled) return;
        setAuthConfig({
          turnstileRequired: Boolean(body.turnstile_required),
          turnstileSiteKey: body.turnstile_site_key || "",
          loaded: true,
        });
      } catch (err) {
        console.warn("auth config fetch failed:", err);
        if (!cancelled) {
          setAuthConfig({
            turnstileRequired: Boolean(fallbackTurnstileSiteKey),
            turnstileSiteKey: fallbackTurnstileSiteKey,
            loaded: true,
          });
        }
      }
    }

    loadAuthConfig();
    return () => {
      cancelled = true;
    };
  }, []);

  const siteKey = authConfig.turnstileSiteKey;
  const turnstileRequired = authConfig.turnstileRequired;
  const turnstileMisconfigured = turnstileRequired && !siteKey;

  const canSubmit =
    authConfig.loaded &&
    email.trim().length > 0 &&
    !turnstileMisconfigured &&
    (!turnstileRequired || Boolean(turnstileToken)) &&
    !submitting;

  async function handleSubmit(e) {
    if (e && e.preventDefault) e.preventDefault();
    if (!canSubmit) return;
    setSubmitting(true);

    try {
      await fetch(`${BASE}/auth/forgot-password`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email: email.trim(),
          cf_turnstile_response: turnstileToken,
        }),
      });
    } catch (err) {
      console.warn("forgot-password fetch failed:", err);
    }

    // Always show success to avoid user enumeration.
    setSubmitting(false);
    setSubmitted(true);
  }

  return (
    <div className="login">
      <form className="login-card" onSubmit={handleSubmit}>
        <div className="login-brand">
          <RivusLogo size={32} />
        </div>

        <div className="login-eyebrow accent">Rivus · Reset password</div>
        <h1 className="login-title">Forgot password?</h1>
        <p className="login-sub">
          Enter the email on your account and we&apos;ll send a reset link.
        </p>

        {submitted ? (
          <div className="login-success" data-testid="forgot-success">
            If that account exists, a reset email has been sent.
          </div>
        ) : (
          <>
            <div className="login-field">
              <label className="login-field-label" htmlFor="rivus-forgot-email">
                Email
              </label>
              <input
                id="rivus-forgot-email"
                data-testid="forgot-email"
                className="login-input"
                type="email"
                autoComplete="email"
                autoFocus
                placeholder="you@example.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                disabled={submitting}
              />
            </div>

            {turnstileRequired && siteKey && (
              <div className="login-turnstile">
                <Turnstile
                  siteKey={siteKey}
                  options={TURNSTILE_OPTIONS}
                  onSuccess={(token) => { setTurnstileToken(token); setTurnstileError(null); }}
                  onError={() => resetTurnstile("Bot check failed to load — retrying…")}
                  onExpire={() => resetTurnstile("Bot check expired — please wait…")}
                />
                {turnstileError && (
                  <div className="login-error" data-testid="turnstile-error" role="alert">
                    {turnstileError}
                  </div>
                )}
              </div>
            )}

            {turnstileMisconfigured && (
              <div className="login-error" data-testid="turnstile-config-error" role="alert">
                Password reset bot check is enabled, but the public Turnstile site key is missing.
              </div>
            )}

            <button
              type="submit"
              className="btn btn-primary login-btn"
              data-testid="forgot-submit"
              disabled={!canSubmit}
            >
              {submitting ? "Sending…" : "Send reset email →"}
            </button>
          </>
        )}

        <div className="login-foot">
          <span />
          {typeof onBackToLogin === "function" && (
            <button
              type="button"
              data-testid="forgot-go-login"
              className="login-foot-link"
              onClick={onBackToLogin}
            >
              Back to sign in
            </button>
          )}
        </div>
      </form>
    </div>
  );
}
