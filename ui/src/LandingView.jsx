import React, { useEffect, useMemo, useState } from "react";
import Button from "./components/atoms/Button";
import Card from "./components/atoms/Card";
import Chip from "./components/atoms/Chip";
import Kicker from "./components/atoms/Kicker";
import StatusPill from "./components/atoms/StatusPill";
import { fetchMcpTools } from "./api";

const USAGE_METRICS = [
  {
    label: "Service endpoint",
    value: "/mcp",
    code: true,
    detail: "MCP tools available through the Rivus service endpoint",
  },
  {
    label: "Usage source",
    value: "Pending",
    detail: "Hook MCP calls into Rivus billing usage and audit events",
  },
  {
    label: "Endpoint history",
    value: "Pending",
    detail: "Show recent tool calls after the MCP audit ledger is exposed",
  },
  {
    label: "Auth path",
    value: "Token",
    detail: "Use your Rivus account token from Settings",
  },
];

const STRIPE_LIFECYCLE_STEPS = [
  "Publish billing tiers from the backend",
  "Create a Stripe checkout session",
  "Return with confirmed subscription state",
  "Expose MCP entitlement from Rivus billing",
];

const LANDING_NAV_ITEMS = [
  { id: "usage-heading", label: "Usage" },
  { id: "documentation-heading", label: "Documentation" },
  { id: "subscription-heading", label: "Subscription" },
];

function errorMessage(error) {
  return error?.message || String(error || "Unknown error");
}

async function loadCatalogSource(key, loader) {
  try {
    return { key, data: await loader() };
  } catch (error) {
    return { key, error };
  }
}

function LandingMetric({ metric }) {
  return (
    <div className="landing-summary-row">
      <Kicker>{metric.label}</Kicker>
      <div className={metric.code ? "landing-summary-value code" : "landing-summary-value"}>
        {metric.value}
      </div>
      <div className="landing-muted">{metric.detail}</div>
    </div>
  );
}

function SourceError({ label, error, onRetry }) {
  return (
    <div className="landing-empty-note">
      <span>
        {label} could not be loaded from Rivus: {errorMessage(error)}
      </span>
      {onRetry && (
        <Button
          variant="ghost"
          size="sm"
          onClick={onRetry}
          style={{ marginLeft: 8 }}
        >
          Retry
        </Button>
      )}
    </div>
  );
}

function SourceEmpty({ children }) {
  return <div className="landing-empty-note">{children}</div>;
}

export default function LandingView({ onOpenSettings }) {
  const [catalog, setCatalog] = useState({
    tools: null,
    errors: {},
  });
  // Retry affordance (spec 016): bumping the token re-runs the catalog load
  // below without requiring a route change or full page reload.
  const [reloadToken, setReloadToken] = useState(0);
  useEffect(() => {
    let cancelled = false;
    Promise.all([
      loadCatalogSource("tools", () => fetchMcpTools()),
    ]).then((results) => {
      if (cancelled) return;
      const next = {
        tools: null,
        errors: {},
      };
      for (const result of results) {
        if (result.error) {
          next.errors[result.key] = result.error;
        } else {
          next[result.key] = result.data;
        }
      }
      setCatalog(next);
    });
    return () => {
      cancelled = true;
    };
  }, [reloadToken]);

  function retryCatalogLoad() {
    setCatalog({ tools: null, errors: {} });
    setReloadToken((token) => token + 1);
  }

  const mcpTools = useMemo(
    () => (Array.isArray(catalog.tools) ? catalog.tools : []),
    [catalog.tools],
  );
  const toolPages = [...new Set(mcpTools.map((tool) => tool.page).filter(Boolean))];
  const jumpToSection = (id) => {
    document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  return (
    <div className="view view-narrow landing-view" data-testid="landing-view">
      <div className="landing-shell">
        <aside className="landing-rail" aria-label="MCP service summary">
          <div className="landing-rail-head">
            <Kicker>MCP service</Kicker>
            <div className="landing-rail-title">Rivus through MCP</div>
            <StatusPill status="draft">USAGE SOURCE PENDING</StatusPill>
          </div>
          <nav className="landing-rail-nav" aria-label="MCP service sections">
            {LANDING_NAV_ITEMS.map((item) => (
              <button
                key={item.id}
                type="button"
                className="landing-rail-nav-item"
                onClick={() => jumpToSection(item.id)}
              >
                {item.label}
              </button>
            ))}
          </nav>
          <div className="landing-summary-stack">
            {USAGE_METRICS.map((metric) => (
              <LandingMetric key={metric.label} metric={metric} />
            ))}
          </div>
        </aside>

        <main className="landing-content">
          <header className="landing-header">
        <div>
          <div className="page-eyebrow">MCP workspace</div>
          <h1 className="page-title">Rivus service console</h1>
          <p className="page-sub">
            Use Rivus through MCP: inspect endpoint activity, confirm available
            research inputs, and choose the subscription path that unlocks the
            service.
          </p>
        </div>
        <div className="landing-header-actions">
          <Button variant="ghost" onClick={onOpenSettings}>
            Open Settings
          </Button>
        </div>
      </header>

      <section className="landing-section" aria-labelledby="usage-heading">
        <div className="section-head">
          <div>
            <Kicker>Usage</Kicker>
            <h2 id="usage-heading" className="section-title">
              Endpoint usage and recent history
            </h2>
          </div>
          <StatusPill status="draft">USAGE SOURCE PENDING</StatusPill>
        </div>
        <div className="landing-usage-grid">
          <Card padding="none" className="landing-history-card">
            <div className="landing-card-head">
              <Kicker>Recent endpoint history</Kicker>
              <span className="landing-muted">Waiting on MCP audit events</span>
            </div>
            <div className="landing-empty-note">
              No MCP calls are available in this UI yet. History should come from
              a server-side MCP audit ledger, joined with the existing Rivus
              billing usage summaries for request counts, token usage, model,
              cost, status, and timestamp.
            </div>
          </Card>
        </div>
      </section>

      <section
        className="landing-section"
        aria-labelledby="documentation-heading"
      >
        <div className="section-head">
          <div>
            <Kicker>Documentation</Kicker>
            <h2 id="documentation-heading" className="section-title">
              Data inputs, ranges, instruments, and alphas
            </h2>
          </div>
        </div>
        <div className="landing-doc-grid">
          <Card padding="md">
            <Kicker>Available data inputs</Kicker>
            <div className="landing-doc-stack">
              <div className="landing-doc-group">
                <h3>MCP tool groups</h3>
                <p>Global tool categories published by the shared MCP catalog.</p>
                <div className="landing-chip-row">
                  {toolPages.length === 0 ? (
                    <Chip>no published tool groups</Chip>
                  ) : (
                    toolPages.map((page) => <Chip key={page}>{page}</Chip>)
                  )}
                </div>
              </div>
              <div className="landing-doc-group">
                <h3>Global data catalog</h3>
                <p>
                  Data availability should be loaded from a public catalog, not
                  account worldviews. That catalog should cover input type,
                  instrument universe, interval, and history range.
                </p>
                <div className="landing-chip-row">
                  <Chip tone="amber">global source pending</Chip>
                </div>
              </div>
              {catalog.errors.tools && (
                <SourceError
                  label="MCP tool groups"
                  error={catalog.errors.tools}
                  onRetry={retryCatalogLoad}
                />
              )}
            </div>
          </Card>
          <Card padding="md">
            <Kicker>Data availability</Kicker>
            <SourceEmpty>
              The global data catalog is not exposed yet. Connect a public
              catalog endpoint before showing coverage windows, instruments, and
              intervals here.
            </SourceEmpty>
            <div className="landing-chip-row instruments" aria-label="Data availability">
              <Chip>inputs pending</Chip>
              <Chip>ranges pending</Chip>
              <Chip>instruments pending</Chip>
            </div>
          </Card>
          <Card padding="md">
            <Kicker>Public alphas</Kicker>
            <SourceEmpty>
              No public alpha catalog is exposed yet. This section should show
              global published alpha families and metadata, not account alpha pool
              entries.
            </SourceEmpty>
          </Card>
        </div>
      </section>

      <section
        className="landing-section"
        aria-labelledby="subscription-heading"
      >
        <div className="section-head">
          <div>
            <Kicker>Subscription lifecycle</Kicker>
            <h2 id="subscription-heading" className="section-title">
              Select a tier and connect Stripe
            </h2>
          </div>
          <Chip tone="amber">Billing source required</Chip>
        </div>
        <Card padding="md" className="landing-billing-empty-card">
          <div>
            <Kicker>Subscription tiers</Kicker>
            <h3>Billing catalog not connected</h3>
            <p className="landing-muted">
              Rivus does not expose a production billing-tier or entitlement
              endpoint to this UI yet. Tier selection will appear here after
              the backend provides a real Stripe-backed contract.
            </p>
          </div>
          <Button variant="primary" onClick={onOpenSettings}>
            Open Stripe setup
          </Button>
        </Card>
        <Card padding="md" className="landing-stripe-card">
          <div>
            <Kicker>Stripe hookup path</Kicker>
            <p className="landing-muted">
              This lifecycle is blocked until Rivus exposes billing tiers,
              checkout creation, and entitlement state through real backend
              endpoints.
            </p>
          </div>
          <ol className="landing-step-list">
            {STRIPE_LIFECYCLE_STEPS.map((step) => (
              <li key={step}>{step}</li>
            ))}
          </ol>
          <div className="landing-checkout-actions">
            <StatusPill status="staged">
              STRIPE HANDOFF REQUIRED
            </StatusPill>
          </div>
        </Card>
      </section>
        </main>
      </div>
    </div>
  );
}
