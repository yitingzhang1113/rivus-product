# Spec 023: Production-ready Stripe billing/subscription in Settings

**Status**: Proposed (unassigned)
**Date**: 2026-08-24
**Live capture**: 2026-08-24, MCP Service landing page (local `make rivus`)
**Priority**: High
**Type**: Feature request
**Source element**: `section.landing-section` (Subscription lifecycle), `LandingView`

## Usability problem

The only billing/subscription surface today lives on the MCP Service landing
page as a "blocked" card: "Billing catalog not connected... Rivus does not
expose a production billing-tier or entitlement endpoint to this UI yet,"
with an inert "Open Stripe setup" button and a static 4-step "Stripe hookup
path" checklist. There is no real subscription lifecycle anywhere in the
product, and this doesn't belong on the landing page — billing is account
configuration, which is what Settings is for.

## What we saw (2026-08-24)

- Section **SUBSCRIPTION LIFECYCLE** — "Select a tier and connect Stripe",
  chip "Billing source required".
- Card **SUBSCRIPTION TIERS** — "Billing catalog not connected" + explanatory
  paragraph + disabled-in-spirit "Open Stripe setup" button (real button,
  but nothing behind it).
- Card **STRIPE HOOKUP PATH** — static ordered list: publish billing tiers →
  create Stripe checkout session → return with confirmed subscription state →
  expose MCP entitlement. Pill "STRIPE HANDOFF REQUIRED".
- Source: `ui/src/LandingView.jsx` (`STRIPE_LIFECYCLE_STEPS`, lines 33-38,
  and the subscription section JSX further down).
- `ui/src/SettingsView.jsx` already has a card-based pattern for account
  config (`AgentRuntimeSettingsCard`, `ApiTokensCard`, broker cards) — this
  is the right home for billing, following the same pattern.

## Desired UX

Move billing/subscription out of the landing page and into **Settings**, as
a real, production Stripe-backed subscription lifecycle:

1. **Current plan**: Settings shows the account's actual current
   subscription tier/plan and status (active, trialing, past_due, canceled,
   etc.) sourced from a real Stripe-backed entitlement endpoint — not a
   placeholder.
2. **Tier selection page**: a page/section listing available subscription
   tiers (name, price, features) that the operator can select from, wired to
   a real Stripe Checkout session creation flow, with the account landing
   back on a confirmed subscription state.

## Acceptance Criteria

1. Backend exposes real endpoints for: (a) billing tier catalog, (b) Stripe
   Checkout session creation, (c) current subscription/entitlement state for
   the signed-in account. No mocked/fabricated tier or price data.
2. Settings has a new billing/subscription card (or section) showing the
   account's current plan and status, following the existing Settings card
   pattern (`ui/src/SettingsView.jsx`).
3. A tier-selection view lists real tiers from the backend catalog and lets
   the operator start a real Stripe Checkout session for upgrade/downgrade.
4. After Stripe Checkout completes, the account's subscription state in
   Settings reflects the confirmed entitlement (real webhook or polling
   round-trip — no client-side optimistic fake-success state).
5. The landing page's "Subscription lifecycle" card/section is removed once
   the Settings version ships (no duplicate/stale billing UI left behind).
6. Loading/error states follow existing conventions (`LoadingState`/`ErrorState`).

## Reproduction

1. Sign in → **MCP Service** (landing page).
2. Scroll to "Subscription lifecycle": everything is inert placeholder UI.

## Files

| File | Relevance |
|------|-----------|
| `ui/src/LandingView.jsx` | Current (to-be-removed) subscription section, `STRIPE_LIFECYCLE_STEPS` |
| `ui/src/SettingsView.jsx` | New home; existing card pattern (`ApiTokensCard`, `AgentRuntimeSettingsCard`) to follow |
| `rivus/server.py` | Needs billing-tier catalog, checkout-session, and entitlement endpoints |
| `ui/src/api.js` | Needs new fetch/mutation functions for the above |

## Out of scope

- MCP usage/audit charting (see [Spec 022](../022_mcp_usage_endpoint_charts/spec.md)).
- Any live-money action beyond wiring the standard Stripe Checkout hosted
  flow (no direct card handling in-app).

## Handoff

Backend-first (Stripe product/price catalog + Checkout + webhook/entitlement
sync), then a new Settings billing card + tier-selection view, then delete
the landing-page placeholder in the same PR that ships the Settings version.
