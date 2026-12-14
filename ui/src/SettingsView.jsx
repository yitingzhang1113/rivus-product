/**
 * SettingsView — credential configuration page for all integrations.
 *
 * Shows one card per integration (Polymarket, Coinbase, OKX,
 * Kalshi) with a configured/not-configured badge, write-only
 * password inputs, and Save + Clear buttons.
 *
 * Inputs are NEVER pre-filled — they are write-only. The server never returns
 * raw credential values, only boolean flags.
 *
 * API contract:
 *   GET  /api/settings/credentials              → {integration: bool}
 *   POST /api/settings/credentials/{integration} → body {ENV_VAR: value} → updated flags
 *   DELETE /api/settings/credentials/{integration} → updated flags
 */

import React, { useEffect, useState, useCallback } from "react";
import {
  BASE,
  getAuthHeaders,
  rivusFetch,
} from "./api";
import EmptyState from "./components/molecules/EmptyState";
import DisclosureToggle from "./components/molecules/DisclosureToggle";
import OKXBrokerCard from "./OKXBrokerCard";
import PolymarketBrokerCard from "./PolymarketBrokerCard";

// Integration definitions: id matches the API path segment, label is display name,
// fields is an ordered list of {key: ENV_VAR, label: display label}.
const INTEGRATIONS = [
  {
    id: "coinbase",
    label: "Coinbase",
    fields: [
      { key: "COINBASE_API_KEY", label: "API Key" },
      { key: "COINBASE_API_SECRET", label: "API Secret" },
      { key: "COINBASE_URL", label: "API URL (optional)" },
    ],
  },
  // OKX and Polymarket are handled by dedicated per-user credentials endpoints.
  // They are rendered separately below — not via the generic IntegrationCard.
  {
    id: "kalshi",
    label: "Kalshi",
    fields: [
      { key: "KALSHI_API_KEY", label: "API Key" },
      // KALSHI_PRIVATE_KEY_PATH is a filesystem path — it must be set via env/file,
      // not through the web UI (path-manipulation risk).
      { key: "KALSHI_PRIVATE_KEY_PATH", label: "Private Key Path", readonly: true },
    ],
  },
];

function Badge({ configured, integration }) {
  const label = configured ? "Configured" : "Not configured";
  const style = {
    display: "inline-block",
    padding: "2px 8px",
    borderRadius: "var(--r-sm, 4px)",
    fontSize: "0.75rem",
    fontWeight: 600,
    background: configured
      ? "color-mix(in srgb, var(--up, #22c55e) 18%, transparent)"
      : "color-mix(in srgb, var(--ink-3, #666) 14%, transparent)",
    color: configured ? "var(--up, #22c55e)" : "var(--ink-2, #888)",
    border: `1px solid ${configured ? "color-mix(in srgb, var(--up, #22c55e) 30%, transparent)" : "color-mix(in srgb, var(--line, #333) 40%, transparent)"}`,
  };
  return (
    <span style={style} data-testid={`badge-${integration}`}>
      {label}
    </span>
  );
}

function IntegrationCard({ integration, configured, onFlagsUpdated }) {
  const [expanded, setExpanded] = useState(false);
  const [formValues, setFormValues] = useState({});
  const [status, setStatus] = useState("idle"); // idle | saving | saved | clearing | error
  const [errorMsg, setErrorMsg] = useState("");
  const panelId = `integration-panel-${integration.id}`;

  const handleChange = (key, value) => {
    setFormValues((prev) => ({ ...prev, [key]: value }));
  };

  const handleSave = async () => {
    setStatus("saving");
    setErrorMsg("");
    // Only submit writable fields that have a non-empty value in the form
    const payload = {};
    for (const field of integration.fields) {
      if (!field.readonly && formValues[field.key]) {
        payload[field.key] = formValues[field.key];
      }
    }
    if (Object.keys(payload).length === 0) {
      setStatus("error");
      setErrorMsg("Enter at least one credential field to save.");
      return;
    }
    try {
      const res = await rivusFetch(`${BASE}/api/settings/credentials/${integration.id}`, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...getAuthHeaders() },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        setStatus("error");
        setErrorMsg(data.detail || `Error ${res.status}`);
        return;
      }
      const flags = await res.json();
      setFormValues({});
      setStatus("saved");
      onFlagsUpdated(flags);
      // Reset status after a brief success flash
      setTimeout(() => setStatus("idle"), 2000);
    } catch (err) {
      setStatus("error");
      setErrorMsg(String(err));
    }
  };

  const handleClear = async () => {
    setStatus("clearing");
    setErrorMsg("");
    try {
      const res = await rivusFetch(`${BASE}/api/settings/credentials/${integration.id}`, {
        method: "DELETE",
        headers: getAuthHeaders(),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        setStatus("error");
        setErrorMsg(data.detail || `Error ${res.status}`);
        return;
      }
      const flags = await res.json();
      setFormValues({});
      setStatus("idle");
      onFlagsUpdated(flags);
    } catch (err) {
      setStatus("error");
      setErrorMsg(String(err));
    }
  };

  const isBusy = status === "saving" || status === "clearing";
  const hasWritableInput = integration.fields.some(
    (field) => !field.readonly && formValues[field.key],
  );

  return (
    <div
      className="card"
      style={{
        marginBottom: "var(--gap-4, 16px)",
        padding: "var(--gap-4, 16px)",
        border: "1px solid var(--line, #333)",
        borderRadius: "var(--r-md, 6px)",
        background: "var(--bg-2, #1a1a1a)",
      }}
    >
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
          {integration.label}
        </span>
        <Badge configured={configured} integration={integration.id} />
        <DisclosureToggle
          id={integration.id}
          label={integration.label}
          expanded={expanded}
          onToggle={() => setExpanded((current) => !current)}
        />
      </div>

      {expanded && (
        <div id={panelId}>
          <div
            className="form-grid"
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fill, minmax(220px, 1fr))",
              gap: "var(--gap-2, 8px)",
              marginBottom: "var(--gap-3, 12px)",
            }}
          >
            {integration.fields.map((field) => (
              <div key={field.key}>
                <label
                  htmlFor={field.readonly ? undefined : `${integration.id}-${field.key}`}
                  style={{ display: "block", fontSize: "0.75rem", color: "var(--ink-2, #888)", marginBottom: "4px" }}
                >
                  {field.label}
                </label>
                {field.readonly ? (
                  <div
                    style={{
                      padding: "6px 8px",
                      background: "var(--bg-3, #111)",
                      border: "1px solid var(--line, #333)",
                      borderRadius: "var(--r-sm, 4px)",
                      color: "var(--ink-2, #888)",
                      fontSize: "0.75rem",
                      fontStyle: "italic",
                    }}
                  >
                    Set via environment variable
                  </div>
                ) : (
                  <input
                    id={`${integration.id}-${field.key}`}
                    type="password"
                    autoComplete="new-password"
                    placeholder={configured ? "configured" : ""}
                    value={formValues[field.key] || ""}
                    onChange={(e) => handleChange(field.key, e.target.value)}
                    style={{
                      width: "100%",
                      padding: "6px 8px",
                      background: "var(--bg-3, #111)",
                      border: "1px solid var(--line, #333)",
                      borderRadius: "var(--r-sm, 4px)",
                      color: "var(--ink, #fff)",
                      fontSize: "0.875rem",
                      fontFamily: "var(--mono, monospace)",
                      boxSizing: "border-box",
                    }}
                  />
                )}
              </div>
            ))}
          </div>

          {errorMsg && (
            <div
              role="alert"
              style={{
                color: "var(--down, #ef4444)",
                fontSize: "0.75rem",
                marginBottom: "var(--gap-2, 8px)",
              }}
            >
              {errorMsg}
            </div>
          )}

          <div style={{ display: "flex", gap: "var(--gap-2, 8px)" }}>
            <button
              type="button"
              className="btn btn-sm btn-primary"
              data-testid={`save-${integration.id}`}
              onClick={handleSave}
              disabled={isBusy || !hasWritableInput}
              title={
                configured && !hasWritableInput
                  ? "Already configured. Enter a new value to rotate credentials."
                  : !hasWritableInput
                    ? "Enter at least one credential field to save."
                    : undefined
              }
              style={{
                opacity: isBusy || !hasWritableInput ? 0.6 : 1,
                cursor: isBusy || !hasWritableInput ? "not-allowed" : "pointer",
              }}
            >
              {status === "saving" ? "Saving…" : status === "saved" ? "Saved" : "Save"}
            </button>
            <button
              type="button"
              className="btn btn-sm"
              data-testid={`clear-${integration.id}`}
              onClick={handleClear}
              disabled={isBusy || !configured}
              style={{
                opacity: isBusy || !configured ? 0.5 : 1,
                cursor: isBusy || !configured ? "not-allowed" : "pointer",
              }}
            >
              {status === "clearing" ? "Clearing…" : "Clear"}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

export default function SettingsView() {
  const [flags, setFlags] = useState(null);
  const [loadError, setLoadError] = useState("");

  const loadFlags = useCallback(async () => {
    setLoadError("");
    try {
      const res = await rivusFetch(`${BASE}/api/settings/credentials`, {
        headers: getAuthHeaders(),
      });
      if (!res.ok) {
        setLoadError(`Failed to load credential status (${res.status})`);
        return;
      }
      const data = await res.json();
      setFlags(data);
    } catch (err) {
      setLoadError(String(err));
    }
  }, []);

  useEffect(() => {
    loadFlags();
  }, [loadFlags]);

  const handleFlagsUpdated = useCallback(async (newFlags) => {
    setFlags(newFlags);
  }, []);

  return (
    <div className="view-content" style={{ padding: "var(--gap-4, 16px)", maxWidth: 900 }}>
      <div className="view-header" style={{ marginBottom: "var(--gap-4, 16px)" }}>
        <h2 style={{ margin: 0, fontSize: "1.25rem", fontWeight: 700, color: "var(--ink, #fff)" }}>
          Settings
        </h2>
        <p style={{ margin: "4px 0 0", color: "var(--ink-2, #888)", fontSize: "0.875rem" }}>
          Configure credentials for each integration. Inputs are write-only — existing
          values are never shown.
        </p>
      </div>

      {loadError && (
        <div
          role="alert"
          style={{
            padding: "12px 16px",
            background: "color-mix(in srgb, var(--down, #ef4444) 12%, transparent)",
            color: "var(--down, #ef4444)",
            borderRadius: "var(--r-md, 6px)",
            marginBottom: "var(--gap-4, 16px)",
          }}
        >
          {loadError}
        </div>
      )}

      {flags === null && !loadError && (
        <EmptyState
          message={
            <>
              <div>Loading credentials…</div>
              <div>Checking which integrations are configured.</div>
            </>
          }
        />
      )}

      {flags !== null && (
        <>
          <div className="integrations-list">
            <div style={{ marginBottom: "var(--gap-2, 8px)" }}>
              <h3
                style={{
                  margin: 0,
                  fontSize: "0.875rem",
                  fontWeight: 600,
                  color: "var(--ink-2, #888)",
                  textTransform: "uppercase",
                  letterSpacing: "0.05em",
                }}
              >
                API Credentials
              </h3>
            </div>
            {/* Polymarket and OKX use dedicated per-user credential cards, but
                render with the same card/badge/disclosure treatment as the rest. */}
            <PolymarketBrokerCard collapsible />
            <OKXBrokerCard collapsible />
            {INTEGRATIONS.map((integration) => (
              <IntegrationCard
                key={integration.id}
                integration={integration}
                configured={!!flags[integration.id]}
                onFlagsUpdated={handleFlagsUpdated}
              />
            ))}
          </div>
        </>
      )}
    </div>
  );
}
