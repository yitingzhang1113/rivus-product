/**
 * PolymarketBrokerCard — per-user Polymarket credential management card.
 *
 * On mount: fetches GET /api/integrations/polymarket/status to show connection state.
 * Save: POST /api/integrations/polymarket/credentials with
 * {api_key, secret, passphrase, private_key, funder_address}.
 * Clear: DELETE /api/integrations/polymarket/credentials.
 *
 * Inputs are password type and are never pre-filled from the server response.
 * Secret values are never read back from the status endpoint.
 */

import React, { useCallback, useEffect, useState } from "react";
import { BASE, getAuthHeaders, rivusFetch } from "./api";
import DisclosureToggle from "./components/molecules/DisclosureToggle";

function StatusBadge({ connected }) {
  const style = {
    display: "inline-block",
    padding: "2px 8px",
    borderRadius: "var(--r-sm, 4px)",
    fontSize: "0.75rem",
    fontWeight: 600,
    background: connected
      ? "color-mix(in srgb, var(--up, #22c55e) 18%, transparent)"
      : "color-mix(in srgb, var(--ink-3, #666) 14%, transparent)",
    color: connected ? "var(--up, #22c55e)" : "var(--ink-2, #888)",
    border: `1px solid ${
      connected
        ? "color-mix(in srgb, var(--up, #22c55e) 30%, transparent)"
        : "color-mix(in srgb, var(--line, #333) 40%, transparent)"
    }`,
  };
  return (
    <span style={style} data-testid="badge-polymarket">
      {connected ? "Connected" : "Not connected"}
    </span>
  );
}

function PolymarketBrokerCard({ collapsible = false }) {
  const [expanded, setExpanded] = useState(!collapsible);
  const [statusData, setStatusData] = useState(null);
  const [loadError, setLoadError] = useState("");

  const [apiKey, setApiKey] = useState("");
  const [secret, setSecret] = useState("");
  const [passphrase, setPassphrase] = useState("");
  const [privateKey, setPrivateKey] = useState("");
  const [funderAddress, setFunderAddress] = useState("");

  const [saveStatus, setSaveStatus] = useState("idle"); // idle | saving | saved | clearing | error
  const [saveError, setSaveError] = useState("");

  const fetchStatus = useCallback(async () => {
    setLoadError("");
    try {
      const res = await rivusFetch(`${BASE}/api/integrations/polymarket/status`, {
        headers: getAuthHeaders(),
      });
      if (!res.ok) {
        setLoadError(`Failed to load Polymarket status (${res.status})`);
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
    if (
      !apiKey.trim() ||
      !secret.trim() ||
      !passphrase.trim() ||
      !privateKey.trim() ||
      !funderAddress.trim()
    ) {
      setSaveStatus("error");
      setSaveError("All five credential fields are required.");
      return;
    }
    setSaveStatus("saving");
    setSaveError("");
    try {
      const res = await rivusFetch(`${BASE}/api/integrations/polymarket/credentials`, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...getAuthHeaders() },
        body: JSON.stringify({
          api_key: apiKey,
          secret: secret,
          passphrase: passphrase,
          private_key: privateKey,
          funder_address: funderAddress,
        }),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        setSaveStatus("error");
        setSaveError(data.detail || `Error ${res.status}`);
        return;
      }
      setApiKey("");
      setSecret("");
      setPassphrase("");
      setPrivateKey("");
      setFunderAddress("");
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
      const res = await rivusFetch(`${BASE}/api/integrations/polymarket/credentials`, {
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
  const storageAvailable = statusData?.storage_available ?? true;
  const saved = statusData?.saved ?? null;
  const funderTail = statusData?.funder_tail ?? null;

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

  return (
    <div className="card" style={cardStyle}>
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
          Polymarket
        </span>
        <StatusBadge connected={connected} />
        {collapsible && (
          <DisclosureToggle
            id="polymarket"
            label="Polymarket"
            expanded={expanded}
            onToggle={() => setExpanded((current) => !current)}
          />
        )}
      </div>

      {expanded && (
      <div id="integration-panel-polymarket">
      {connected && (
        <div
          style={{
            fontSize: "0.8rem",
            color: "var(--ink-2, #888)",
            marginBottom: "var(--gap-3, 12px)",
          }}
        >
          {saved !== null && <div>Saved: {saved ? "yes" : "no"}</div>}
          {funderTail && (
            <div>
              Funder ending in <code style={{ color: "var(--ink, #fff)" }}>****{funderTail}</code>
            </div>
          )}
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
          <strong style={{ color: "var(--ink, #fff)" }}>Required for live launch:</strong>{" "}
          Save Polymarket credentials before starting live prediction-market execution.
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
          Polymarket credential storage is unavailable right now. Credentials cannot be saved
          until storage is back.
          {loadError ? <div style={{ marginTop: 4 }}>{loadError}</div> : null}
        </div>
      )}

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
          <label htmlFor="polymarket-api-key" style={labelStyle}>API Key</label>
          <input
            id="polymarket-api-key"
            type="password"
            autoComplete="new-password"
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
            style={inputStyle}
          />
        </div>
        <div>
          <label htmlFor="polymarket-secret" style={labelStyle}>Secret</label>
          <input
            id="polymarket-secret"
            type="password"
            autoComplete="new-password"
            value={secret}
            onChange={(e) => setSecret(e.target.value)}
            style={inputStyle}
          />
        </div>
        <div>
          <label htmlFor="polymarket-passphrase" style={labelStyle}>Passphrase</label>
          <input
            id="polymarket-passphrase"
            type="password"
            autoComplete="new-password"
            value={passphrase}
            onChange={(e) => setPassphrase(e.target.value)}
            style={inputStyle}
          />
        </div>
        <div>
          <label htmlFor="polymarket-private-key" style={labelStyle}>Private Key</label>
          <input
            id="polymarket-private-key"
            type="password"
            autoComplete="new-password"
            value={privateKey}
            onChange={(e) => setPrivateKey(e.target.value)}
            style={inputStyle}
          />
        </div>
        <div>
          <label htmlFor="polymarket-funder-address" style={labelStyle}>Funder Address</label>
          <input
            id="polymarket-funder-address"
            type="password"
            autoComplete="new-password"
            value={funderAddress}
            onChange={(e) => setFunderAddress(e.target.value)}
            style={inputStyle}
          />
        </div>
      </div>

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
          Credentials saved.
        </div>
      )}

      <div style={{ display: "flex", gap: "var(--gap-2, 8px)", flexWrap: "wrap" }}>
        <button
          type="button"
          data-testid="save-polymarket-integration"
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
              : "Polymarket credential storage is unavailable."
          }
        >
          {saveStatus === "saving" ? "Saving…" : "Save"}
        </button>
        {connected && (
          <button
            type="button"
            data-testid="clear-polymarket-integration"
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
      </div>
      )}
    </div>
  );
}

export default PolymarketBrokerCard;
