import React, { useEffect, useState } from "react";
import { Turnstile } from "@marsidev/react-turnstile";
import { RivusLogo } from "./components/atoms";
import { setStorageItem } from "./safeStorage";
import { BASE } from "./api";

const TOKEN_EXPIRES_AT_KEY = "rivus_token_expires_at";

/**
 * Open registration form. Posts to ``/auth/register``.
 *
 * On 201: stores JWT with the same keys as LoginView and calls
 * ``onComplete()``. Optional Cloudflare Turnstile widget is rendered from
 * runtime ``/auth/config`` or ``VITE_CLOUDFLARE_TURNSTILE_SITE_KEY``.
 *
 * Props:
 *   onComplete     — called after successful registration + local storage write
 *   onBackToLogin  — called when the user clicks "Already have an account"
 */
// retry: "auto" re-attempts on failure; 3 s is faster than the 8 s library default
// while still giving the Cloudflare edge time to respond.
const TURNSTILE_OPTIONS = { retry: "auto", retryInterval: 3000 };

export default function SignUpView({ onComplete, onBackToLogin }) {
  const [username, setUsername] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [turnstileToken, setTurnstileToken] = useState(null);
  const [turnstileError, setTurnstileError] = useState(null);
  const fallbackTurnstileSiteKey = import.meta.env.VITE_CLOUDFLARE_TURNSTILE_SITE_KEY || "";
  const [authConfig, setAuthConfig] = useState({
    turnstileRequired: false,
    turnstileSiteKey: "",
    loaded: false,
  });
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState(null);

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
    username.trim().length > 0 &&
    email.trim().includes("@") &&
    password.length >= 8 &&
    password === confirm &&
    !turnstileMisconfigured &&
    (!turnstileRequired || Boolean(turnstileToken)) &&
    !submitting;

  async function handleSubmit(e) {
    if (e && e.preventDefault) e.preventDefault();
    if (!canSubmit) return;
    setSubmitting(true);
    setError(null);

    let resp;
    try {
      resp = await fetch(`${BASE}/auth/register`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          username: username.trim(),
          email: email.trim(),
          password,
          cf_turnstile_response: turnstileToken,
        }),
      });
    } catch (err) {
      console.warn("register fetch failed:", err);
      setError("Cannot reach Rivus server");
      setSubmitting(false);
      return;
    }

    if (resp.status === 409) {
      setError("Username already taken");
      setSubmitting(false);
      return;
    }
    if (resp.status === 403) {
      setError(
        siteKey
          ? "Bot check failed — please retry"
          : "Bot check is required, but the signup widget is not configured."
      );
      setSubmitting(false);
      return;
    }
    if (resp.status === 422) {
      setError("Password must be at least 8 characters");
      setSubmitting(false);
      return;
    }
    if (!resp.ok) {
      setError(`Registration failed (${resp.status})`);
      setSubmitting(false);
      return;
    }

    const body = await resp.json();
    setStorageItem("rivus_jwt", body.token);
    setStorageItem("rivus_user_id", body.user_id);
    setStorageItem("rivus_username", body.username);
    setStorageItem("rivus_auth_complete", "1");
    if (typeof body?.expires_in === "number" && body.expires_in > 0) {
      setStorageItem(TOKEN_EXPIRES_AT_KEY, String(Date.now() + body.expires_in * 1000));
    }
    setSubmitting(false);
    if (onComplete) onComplete();
  }

  return (
    <div className="login">
      <form className="login-card" onSubmit={handleSubmit}>
        <div className="login-brand">
          <RivusLogo size={32} />
        </div>

        <div className="login-eyebrow accent">Rivus · Sign up</div>
        <h1 className="login-title">Create account</h1>
        <p className="login-sub">Get started with your Rivus workspace.</p>

        <div className="login-field">
          <label className="login-field-label" htmlFor="rivus-signup-username">
            Username
          </label>
          <input
            id="rivus-signup-username"
            data-testid="signup-username"
            className="login-input"
            type="text"
            autoComplete="username"
            autoFocus
            placeholder="username"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            disabled={submitting}
          />
        </div>

        <div className="login-field">
          <label className="login-field-label" htmlFor="rivus-signup-email">
            Email
          </label>
          <input
            id="rivus-signup-email"
            data-testid="signup-email"
            className="login-input"
            type="email"
            autoComplete="email"
            placeholder="you@example.com"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            disabled={submitting}
          />
        </div>

        <div className="login-field">
          <label className="login-field-label" htmlFor="rivus-signup-password">
            Password
          </label>
          <input
            id="rivus-signup-password"
            data-testid="signup-password"
            className="login-input"
            type="password"
            autoComplete="new-password"
            placeholder="at least 8 characters"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            disabled={submitting}
          />
        </div>

        <div className="login-field">
          <label className="login-field-label" htmlFor="rivus-signup-confirm">
            Confirm password
          </label>
          <input
            id="rivus-signup-confirm"
            data-testid="signup-confirm"
            className="login-input"
            type="password"
            autoComplete="new-password"
            placeholder="repeat password"
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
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
            Registration bot check is enabled, but the public Turnstile site key is missing.
          </div>
        )}

        <button
          type="submit"
          className="btn btn-primary login-btn"
          data-testid="signup-submit"
          disabled={!canSubmit}
        >
          {submitting ? "Creating account…" : "Create account →"}
        </button>

        {error && (
          <div className="login-error" data-testid="signup-error" role="alert">
            {error}
          </div>
        )}

        <div className="login-foot">
          <span />
          {typeof onBackToLogin === "function" && (
            <button
              type="button"
              data-testid="signup-go-login"
              className="login-foot-link"
              onClick={onBackToLogin}
            >
              Already have an account? <span className="accent">Sign in</span>
            </button>
          )}
        </div>
      </form>
    </div>
  );
}
