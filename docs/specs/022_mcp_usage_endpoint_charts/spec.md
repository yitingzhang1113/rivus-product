# Spec 022: Complete the MCP usage source + endpoint history experience

**Status**: Proposed (unassigned)
**Date**: 2026-08-24
**Live capture**: 2026-08-24, MCP Service landing page (local `make rivus`)
**Priority**: Medium
**Type**: Feature request
**Source element**: `aside.landing-rail` (MCP service summary), `LandingView`

## Usability problem

The MCP Service landing page's summary rail advertises "Usage source" and
"Endpoint history" rows, but both are hardcoded to the literal string
`"Pending"` — there is no backend data behind them and no chart. An operator
signing in through MCP has no way to see what they've actually called or
how often.

## What we saw (2026-08-24)

- Rail labeled **MCP SERVICE**: "Rivus through MCP", pill "USAGE SOURCE PENDING".
- Rows: Service endpoint `/mcp` (real), Usage source `Pending`, Endpoint
  history `Pending`, Auth path `Token` (real).
- `USAGE_METRICS` in `ui/src/LandingView.jsx:9-31` hardcodes `value: "Pending"`
  for both rows — this isn't a loading state, it's a permanent placeholder.
- No backend endpoint currently exists for MCP call usage/audit data (grepped
  `rivus/server.py` for usage/audit/tool-call-log routes — none found).

## Desired UX

1. **Usage source**: show the operator's actual MCP usage — call volume over
   time, broken out by tool name — sourced from a real backend usage/audit
   endpoint, not a placeholder.
2. **Endpoint history**: a proper time-series chart of MCP tool calls (count
   over time, at minimum daily buckets), replacing the "Pending" text.
3. **Charting**: reuse the existing in-house SVG chart components at
   `ui/src/components/charts/` (`LineChart`, `BarChart`, `SparkLine`) — the
   codebase has no charting dependency (no recharts/d3/visx in
   `ui/package.json`) and none should be added. `LineChart` already supports
   time-series with x labels, crosshair tooltips, and CSS-var theming; it's
   the right fit for call-volume-over-time. `BarChart` fits a per-tool
   breakdown.

## Acceptance Criteria

1. A backend endpoint exists that returns real MCP usage data for the signed-in
   account: at minimum call count per day (for a time-series) and call count
   per tool name (for a breakdown). No mocked/synthetic data (per repo policy)
   — if usage data genuinely doesn't exist yet for an account, the endpoint
   returns real zero/empty data, not a fabricated sample.
2. "Usage source" row shows a live-computed value (e.g. total calls this
   period) instead of "Pending", once the backend endpoint exists.
3. "Endpoint history" renders a chart (`LineChart` or `BarChart` from
   `ui/src/components/charts/`) of MCP tool-call volume over time. Empty
   state (zero calls) renders a real empty state, not a fake chart.
4. No new charting dependency added to `ui/package.json`.
5. Loading and error states follow existing landing-page conventions
   (`LoadingState`/`ErrorState` molecules, same pattern as `fetchMcpTools`
   in `LandingView.jsx`).

## Reproduction

1. Sign in → **MCP Service** (landing page, `/#/landing`).
2. Look at the summary rail: Usage source and Endpoint history both read
   "Pending" regardless of actual account activity.

## Files

| File | Relevance |
|------|-----------|
| `ui/src/LandingView.jsx` | `USAGE_METRICS` (lines 9-31), rail rendering (~141-230) |
| `ui/src/components/charts/LineChart.jsx`, `BarChart.jsx` | Reuse for the new chart |
| `rivus/server.py` | Needs new usage/audit-backed endpoint |
| `ui/src/api.js` | Needs a new fetch function (pattern: `fetchMcpTools`) |

## Out of scope

- Billing/subscription (see [Spec 023](../023_settings_billing_subscription/spec.md)).
- Building a general-purpose audit log viewer — this is a summary chart only.

## Handoff

Backend-first: the chart is trivial once real usage data is queryable: reuse
`LineChart`/`BarChart`, no new UI library.
