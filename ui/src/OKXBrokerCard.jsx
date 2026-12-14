/**
 * OKXBrokerCard — per-user OKX broker credential management card.
 *
 * On mount: fetches GET /api/integrations/okx/status to show connection state.
 * Save: POST /api/integrations/okx/credentials with {api_key, secret_key, passphrase}.
 * Clear: DELETE /api/integrations/okx/credentials.
 *
 * Inputs are password type and are never pre-filled from the server response.
 * Secret values are never read back from the status endpoint.
 */

import React, { useCallback, useEffect, useState } from "react";
import { BASE, getAuthHeaders, rivusFetch } from "./api";
import DisclosureToggle from "./components/molecules/DisclosureToggle";

// Maps credential status values to badge colours.
function StatusBadge({ status }) {
  const label =
    status === "valid"
      ? "Connected"
      : status === "invalid"
        ? "Invalid"
        : status === "unverified"
          ? "Unverified"
          : "Not connected";

  const style = {
    display: "inline-block",
    padding: "2px 8px",
    borderRadius: "var(--r-sm, 4px)",
    fontSize: "0.75rem",
    fontWeight: 600,
    background:
      status === "valid"
        ? "color-mix(in srgb, var(--up, #22c55e) 18%, transparent)"
        : status === "invalid"
          ? "color-mix(in srgb, var(--down, #ef4444) 18%, transparent)"
          : "color-mix(in srgb, var(--ink-3, #666) 14%, transparent)",
    color:
      status === "valid"
        ? "var(--up, #22c55e)"
        : status === "invalid"
          ? "var(--down, #ef4444)"
          : "var(--ink-2, #888)",
    border: `1px solid ${
      status === "valid"
        ? "color-mix(in srgb, var(--up, #22c55e) 30%, transparent)"
        : status === "invalid"
          ? "color-mix(in srgb, var(--down, #ef4444) 30%, transparent)"
          : "color-mix(in srgb, var(--line, #333) 40%, transparent)"
    }`,
  };
  return (
    <span style={style} data-testid="badge-okx">
      {label}
    </span>
  );
}

function OKXBrokerCard({ collapsible = false }) {
  const [expanded, setExpanded] = useState(!collapsible);
  const [statusData, setStatusData] = useState(null);
  const [loadError, setLoadError] = useState("");

  const [apiKey, setApiKey] = useState("");
  const [secretKey, setSecretKey] = useState("");
  const [passphrase, setPassphrase] = useState("");

  const [saveStatus, setSaveStatus] = useState("idle"); // idle | saving | saved | clearing | error
  const [saveError, setSaveError] = useState("");

  const fetchStatus = useCallback(async () => {
    setLoadError("");
    try {
      const res = await rivusFetch(`${BASE}/api/integrations/okx/status`, {
        headers: getAuthHeaders(),
      });
      if (!res.ok) {
        setLoadError(`Failed to load OKX status (${res.status})`);
        return;
      }
      const data = await res.json();
      setStatusData(data);
    } catch (err) {
      setLoadError(String(err));
    }
  }, []);

  useEffect(() => {
    fetchStatus();
  }, [fetchStatus]);

  const handleSave = async () => {
    if (!apiKey.trim() || !secretKey.trim() || !passphrase.trim()) {
      setSaveStatus("error");
      setSaveError("All three credential fields are required.");
      return;
    }
    setSaveStatus("saving");
    setSaveError("");
    try {
      const res = await rivusFetch(`${BASE}/api/integrations/okx/credentials`, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...getAuthHeaders() },
        body: JSON.stringify({
          api_key: apiKey,
          secret_key: secretKey,
          passphrase: passphrase,
        }),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        setSaveStatus("error");
        setSaveError(data.detail || `Error ${res.status}`);
        return;
      }
      setApiKey("");
      setSecretKey("");
      setPassphrase("");
      setSaveStatus("saved");
      await fetchStatus();
      setTimeout(() => setSaveStatus("idle"), 2000);
    } catch (err) {
      setSaveStatus("error");
      setSaveError(String(err));
    }
  };

  const handleClear = async () => {
    setSaveStatus("clearing");
    setSaveError("");
    try {
      const res = await rivusFetch(`${BASE}/api/integrations/okx/credentials`, {
        method: "DELETE",
        headers: getAuthHeaders(),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        setSaveStatus("error");
        setSaveError(data.detail || `Error ${res.status}`);
        return;
      }
      setSaveStatus("idle");
      await fetchStatus();
    } catch (err) {
      setSaveStatus("error");
      setSaveError(String(err));
    }
  };

  const isBusy = saveStatus === "saving" || saveStatus === "clearing";
  const connected = statusData?.connected ?? false;
  const credStatus = statusData?.status ?? null;
  const storageAvailable = statusData?.storage_available ?? true;
  const keyTail = statusData?.key_tail ?? null;
  const lastVerified = statusData?.last_verified_at ?? null;
  const verifyError = statusData?.verify_error ?? null;

  const cardStyle = {
    marginBottom: "var(--gap-4, 16px)",
    padding: "var(--gap-4, 16px)",
    border: "1px solid var(--line, #333)",
    borderRadius: "var(--r-md, 6px)",
    background: "var(--bg-2, #1a1a1a)",
  };

  const inputStyle = {
    width: "100%",
    padding: "6px 8px",
    background: "var(--bg-3, #111)",
    border: "1px solid var(--line, #333)",
    borderRadius: "var(--r-sm, 4px)",
    color: "var(--ink, #fff)",
    fontSize: "0.875rem",
    fontFamily: "var(--mono, monospace)",
    boxSizing: "border-box",
  };

  const labelStyle = {
    display: "block",
    fontSize: "0.75rem",
    color: "var(--ink-2, #888)",
    marginBottom: "4px",
  };

  const formattedLastVerified = lastVerified
    ? new Date(lastVerified).toLocaleString()
    : null;

  return (
    <div className="card" style={cardStyle}>
      {/* Header */}
      <div
        className="band-head"
        style={{
          display: "flex",
          alignItems: "center",
          gap: "var(--gap-2, 8px)",
          marginBottom: "var(--gap-3, 12px)",
        }}
      >
        <span style={{ fontWeight: 600, fontSize: "1rem", color: "var(--ink, #fff)" }}>
          OKX
        </span>
        <StatusBadge status={connected ? credStatus : null} />
        {collapsible && (
          <DisclosureToggle
            id="okx"
            label="OKX"
            expanded={expanded}
            onToggle={() => setExpanded((current) => !current)}
          />
        )}
      </div>

      {expanded && (
      <div id="integration-panel-okx">
      {/* Status details */}
      {connected && (
        <div style={{ fontSize: "0.8rem", color: "var(--ink-2, #888)", marginBottom: "var(--gap-3, 12px)" }}>
          {keyTail && (
            <div>Key ending in <code style={{ color: "var(--ink, #fff)" }}>****{keyTail}</code></div>
          )}
          {formattedLastVerified && (
            <div>Last verified: {formattedLastVerified}</div>
          )}
        </div>
      )}

      {/* Invalid credential error */}
      {credStatus === "invalid" && verifyError && (
        <div
          style={{
            marginBottom: "var(--gap-3, 12px)",
            padding: "8px 12px",
            background: "color-mix(in srgb, var(--down, #ef4444) 10%, transparent)",
            border: "1px solid color-mix(in srgb, var(--down, #ef4444) 30%, transparent)",
            borderRadius: "var(--r-sm, 4px)",
            fontSize: "0.8rem",
            color: "var(--down, #ef4444)",
          }}
        >
          <strong>Credential invalid:</strong> {verifyError}
          <div style={{ marginTop: "4px", color: "var(--ink-2, #888)" }}>
            Re-enter your OKX keys below to reconnect.
          </div>
        </div>
      )}

      {!connected && (
        <div
          style={{
            marginBottom: "var(--gap-3, 12px)",
            padding: "8px 12px",
            background: "color-mix(in srgb, var(--info, #38bdf8) 8%, transparent)",
            border: "1px solid color-mix(in srgb, var(--info, #38bdf8) 25%, transparent)",
            borderRadius: "var(--r-sm, 4px)",
            fontSize: "0.8rem",
            color: "var(--ink-2, #888)",
            lineHeight: 1.5,
          }}
        >
          <strong style={{ color: "var(--ink, #fff)" }}>Optional:</strong>{" "}
          OKX credentials are only needed for OKX live trading or real execution.
          Alpha mining and research can run without them when real market data is available.
        </div>
      )}

      {(!storageAvailable || loadError) && (
        <div
          style={{
            marginBottom: "var(--gap-3, 12px)",
            padding: "8px 12px",
            background: "color-mix(in srgb, var(--warn, #f59e0b) 10%, transparent)",
            border: "1px solid color-mix(in srgb, var(--warn, #f59e0b) 30%, transparent)",
            borderRadius: "var(--r-sm, 4px)",
            fontSize: "0.8rem",
            color: "var(--warn, #f59e0b)",
            lineHeight: 1.5,
          }}
        >
          OKX credential storage is unavailable right now. This does not block alpha mining,
          but OKX trading keys cannot be saved until storage is back.
          {loadError ? <div style={{ marginTop: 4 }}>{loadError}</div> : null}
        </div>
      )}

      {/* Form fields */}
      <div
        className="form-grid"
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fill, minmax(220px, 1fr))",
          gap: "var(--gap-2, 8px)",
          marginBottom: "var(--gap-3, 12px)",
        }}
      >
        <div>
          <label htmlFor="okx-api-key" style={labelStyle}>API Key</label>
          <input
            id="okx-api-key"
            type="password"
            autoComplete="new-password"
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
            style={inputStyle}
          />
        </div>
        <div>
          <label htmlFor="okx-secret-key" style={labelStyle}>Secret Key</label>
          <input
            id="okx-secret-key"
            type="password"
            autoComplete="new-password"
            value={secretKey}
            onChange={(e) => setSecretKey(e.target.value)}
            style={inputStyle}
          />
        </div>
        <div>
          <label htmlFor="okx-passphrase" style={labelStyle}>Passphrase</label>
          <input
            id="okx-passphrase"
            type="password"
            autoComplete="new-password"
            value={passphrase}
            onChange={(e) => setPassphrase(e.target.value)}
            style={inputStyle}
          />
        </div>
      </div>

      {/* Inline save error */}
      {saveStatus === "error" && saveError && (
        <div
          style={{
            marginBottom: "8px",
            padding: "6px 10px",
            background: "color-mix(in srgb, var(--down, #ef4444) 10%, transparent)",
            border: "1px solid color-mix(in srgb, var(--down, #ef4444) 30%, transparent)",
            borderRadius: "var(--r-sm, 4px)",
            fontSize: "0.8rem",
            color: "var(--down, #ef4444)",
          }}
        >
          {saveError}
        </div>
      )}

      {saveStatus === "saved" && (
        <div
          style={{
            marginBottom: "8px",
            padding: "6px 10px",
            background: "color-mix(in srgb, var(--up, #22c55e) 10%, transparent)",
            border: "1px solid color-mix(in srgb, var(--up, #22c55e) 30%, transparent)",
            borderRadius: "var(--r-sm, 4px)",
            fontSize: "0.8rem",
            color: "var(--up, #22c55e)",
          }}
        >
          Credentials verified and saved.
        </div>
      )}

      {/* Action buttons */}
      <div style={{ display: "flex", gap: "var(--gap-2, 8px)", flexWrap: "wrap" }}>
        <button
          onClick={handleSave}
          disabled={isBusy || !storageAvailable}
          style={{
            padding: "6px 14px",
            background: "var(--accent, #3b82f6)",
            color: "#fff",
            border: "none",
            borderRadius: "var(--r-sm, 4px)",
            cursor: isBusy || !storageAvailable ? "not-allowed" : "pointer",
            fontSize: "0.875rem",
            opacity: isBusy || !storageAvailable ? 0.6 : 1,
          }}
          title={
            storageAvailable
              ? undefined
              : "OKX credential storage is unavailable. Alpha mining is still available."
          }
        >
          {saveStatus === "saving" ? "Verifying…" : "Save & verify"}
        </button>
        {connected && (
          <button
            onClick={handleClear}
            disabled={isBusy}
            style={{
              padding: "6px 14px",
              background: "transparent",
              color: "var(--ink-2, #888)",
              border: "1px solid var(--line, #333)",
              borderRadius: "var(--r-sm, 4px)",
              cursor: isBusy ? "not-allowed" : "pointer",
              fontSize: "0.875rem",
              opacity: isBusy ? 0.6 : 1,
            }}
          >
            {saveStatus === "clearing" ? "Clearing…" : "Clear"}
          </button>
        )}
      </div>

      {/* OKX setup guidance */}
      <div
        style={{
          marginTop: "var(--gap-4, 16px)",
          padding: "10px 14px",
          background: "color-mix(in srgb, var(--accent, #3b82f6) 8%, transparent)",
          border: "1px solid color-mix(in srgb, var(--accent, #3b82f6) 25%, transparent)",
          borderRadius: "var(--r-sm, 4px)",
          fontSize: "0.8rem",
          color: "var(--ink-2, #888)",
        }}
      >
        <div style={{ fontWeight: 600, color: "var(--ink, #fff)", marginBottom: "6px" }}>
          OKX API key requirements for trading
        </div>
        <ul style={{ margin: 0, paddingLeft: "16px", lineHeight: 1.7 }}>
          <li>
            Create the key with <strong style={{ color: "var(--ink, #fff)" }}>trade permission only</strong> — never grant withdrawal or transfer permissions.
          </li>
          <li>
            <strong style={{ color: "var(--ink, #fff)" }}>Bind the key to a static IP address.</strong>{" "}
            OKX auto-deletes trade keys with no IP binding after 14 days.
          </li>
        </ul>
      </div>
      </div>
      )}
    </div>
  );
}

export default OKXBrokerCard;
