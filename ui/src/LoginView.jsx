import React, { useEffect, useRef, useState } from "react";
import { BASE, fetchAuthConfig, loginWithGoogle } from "./api";
import { RivusLogo } from "./components/atoms";
import { setStorageItem } from "./safeStorage";

const TOKEN_EXPIRES_AT_KEY = "rivus_token_expires_at";

export default function LoginView({ onComplete, onSignUp, onForgot }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [googleSubmitting, setGoogleSubmitting] = useState(false);
  const [googleClientId, setGoogleClientId] = useState(null);
  const [error, setError] = useState(null);
  const googleButtonRef = useRef(null);
  const googleInitializedRef = useRef(false);

  const canSubmit =
    username.trim().length > 0 &&
    password.length > 0 &&
    !submitting;

  function completeLogin(body) {
    setStorageItem("rivus_jwt", body.token);
    setStorageItem("rivus_user_id", body.user_id);
    setStorageItem("rivus_username", body.username);
    setStorageItem("rivus_auth_complete", "1");
    if (typeof body?.expires_in === "number" && body.expires_in > 0) {
      setStorageItem(TOKEN_EXPIRES_AT_KEY, String(Date.now() + body.expires_in * 1000));
    }
    if (onComplete) onComplete();
  }

  useEffect(() => {
    let cancelled = false;
    fetchAuthConfig()
      .then((config) => {
        if (!cancelled && typeof config.google_client_id === "string") {
          setGoogleClientId(config.google_client_id);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!googleClientId || !googleButtonRef.current || googleInitializedRef.current) {
      return;
    }

    function initializeGoogleButton() {
      if (!window.google?.accounts?.id || !googleButtonRef.current) return;
      window.google.accounts.id.initialize({
        client_id: googleClientId,
        callback: handleGoogleCredential,
      });
      window.google.accounts.id.renderButton(googleButtonRef.current, {
        theme: "outline",
        size: "large",
        width: googleButtonRef.current.offsetWidth || 360,
      });
      googleInitializedRef.current = true;
    }

    if (window.google?.accounts?.id) {
      initializeGoogleButton();
      return;
    }

    const script = document.createElement("script");
    script.src = "https://accounts.google.com/gsi/client";
    script.async = true;
    script.defer = true;
    script.onload = initializeGoogleButton;
    script.onerror = () => setError("Cannot load Google Sign-In");
    document.head.appendChild(script);
  }, [googleClientId]);

  async function handleGoogleCredential(response) {
    const credential = response?.credential;
    if (!credential) {
      setError("Google Sign-In did not return a credential");
      return;
    }
    setGoogleSubmitting(true);
    setError(null);
    try {
      const body = await loginWithGoogle(credential);
      completeLogin(body);
    } catch (err) {
      setError(err?.message || "Google Sign-In failed");
    } finally {
      setGoogleSubmitting(false);
    }
  }

  async function handleSubmit(e) {
    if (e && e.preventDefault) e.preventDefault();
    if (!canSubmit) return;
    setSubmitting(true);
    setError(null);
    let resp;
    try {
      resp = await fetch(`${BASE}/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: username.trim(), password }),
      });
    } catch (err) {
      setError("Cannot reach Rivus server");
      setSubmitting(false);
      return;
    }
    if (resp.status === 401) {
      setError("Invalid credentials");
      setSubmitting(false);
      return;
    }
    if (!resp.ok) {
      setError(`Login failed (${resp.status})`);
      setSubmitting(false);
      return;
    }
    const body = await resp.json();
    setSubmitting(false);
    completeLogin(body);
  }

  return (
    <div className="login">
      <form className="login-card" onSubmit={handleSubmit}>
        <div className="login-brand">
          <RivusLogo size={26} />
        </div>

        <h1 className="login-title">Welcome back</h1>
        <p className="login-sub">Sign in to continue to your workspace.</p>

        {googleClientId && (
          <>
            <div
              className="login-google"
              data-testid="google-signin-slot"
              ref={googleButtonRef}
              aria-busy={googleSubmitting}
            />
            <div className="login-divider" aria-hidden="true">
              <span />
              <span>or</span>
              <span />
            </div>
          </>
        )}

        <div className="login-field">
          <label className="login-field-label" htmlFor="rivus-login-username">
            Username
          </label>
          <input
            id="rivus-login-username"
            data-testid="login-username"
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
          <label className="login-field-label" htmlFor="rivus-login-password">
            Password
          </label>
          <input
            id="rivus-login-password"
            data-testid="login-password"
            className="login-input"
            type="password"
            autoComplete="current-password"
            placeholder="••••••••"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            disabled={submitting}
          />
        </div>

        <button
          type="submit"
          className="btn btn-primary login-btn"
          data-testid="login-submit"
          disabled={!canSubmit}
        >
          {submitting ? "Signing in…" : "Sign in →"}
        </button>

        {error && (
          <div className="login-error" data-testid="login-error" role="alert">
            {error}
          </div>
        )}

        <div className="login-foot">
          {typeof onSignUp === "function" ? (
            <button
              type="button"
              data-testid="login-go-signup"
              className="login-foot-link"
              onClick={onSignUp}
            >
              Don&apos;t have an account? <span className="accent">Sign up</span>
            </button>
          ) : (
            <span />
          )}
          {typeof onForgot === "function" && (
            <button
              type="button"
              data-testid="login-go-forgot"
              className="login-foot-link"
              onClick={onForgot}
            >
              Forgot password?
            </button>
          )}
        </div>
      </form>
    </div>
  );
}
