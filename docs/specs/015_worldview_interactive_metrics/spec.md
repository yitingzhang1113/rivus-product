# Spec 015: Worldview — redesign to be clickable and interactive, with metrics

**Status**: Proposed (unassigned)
**Date**: 2026-08-21
**Priority**: Medium
**Type**: UX redesign (recorded from user bug report)
**Source element**: `div` (Worldviews page)
**Depends on**: [Spec 014](014_worldview_online_crud/spec.md) (surface changes overlap)

## Problem Statement

The worldview surface reads as a static information display. Cards show only
three KPI fields (Horizon / Alphas / Live) and the detail/popover content is
not interactive, and the per-instrument quote and technical metrics the user
expects (from the attached screenshot) are absent.

### Current Behavior

- `WorldviewsView` renders a grid of `wv-card` buttons showing `id`, `name`,
  `summary`, and three stats: Horizon, Alphas, Live.
- `WorldviewChip` popover shows universe, horizon, bar frequency, IC
  definition, eval window, benchmark, costs, IS/OOS periods; footer counts
  (campaigns / models / strategies) render as empty until an aggregate
  endpoint exists.
- No hover/expand affordances, drill-down, or live per-instrument metrics.

### Desired Behavior

- Worldview cards/chips are clearly interactive (hover states, expandable
  sections, click-through to detail) and feel like a live research surface
  rather than a static card.
- The surface includes the metrics visible in the attached screenshot
  (per-instrument quote, % change, and technical indicator columns such as
  MACD / KDJ / RSI where available) for the worldview universe.

### Why This Matters

The worldview is the primary research context; a static card does not convey
the live market state the user works against.

## Root Cause Analysis

The current cards only render fields already present on the worldview record
(`horizon`, `alphas`, `live`). There is no universe-level metrics feed wired
into the view, and the interaction layer is limited to card selection plus a
read-only popover (`WorldviewChip.jsx`). Live metrics require a data source
(quote/technical endpoints or the existing market-data pipeline) plus
rendering/interaction work.

## Acceptance Criteria

1. Worldview cards have visible hover/focus states and keyboard activation;
   the selected worldview opens an interactive detail (not just a static
   config card).
2. The detail/popover surfaces the metric set from the attached screenshot:
   per-instrument price, % change, and technical indicators where the data
   source provides them; missing data renders an explicit empty state (no
   synthetic numbers).
3. Clicking a metric or instrument drills into the corresponding
   instrument/worldview surface rather than doing nothing.
4. No regression in worldview CRUD (spec 014) or in the `WorldviewChip`
   header behavior; tests updated for the new interaction layer.

## Reproduction Steps

1. Open the app and sign in.
2. Navigate to **Worldviews** (`/worldviews`).
3. Hover/click a worldview card: the surface is minimal, static, and lacks
   the live quote/technical metrics shown in the attached screenshot.

## Evidence

User report 2026-08-21. Reference screenshot:
`evidence/` in this spec folder (if a screenshot was checked in)
— OCR shows a ticker list with price, % change, quantity/PnL columns and
MACD / KDJ / RSI indicator chips ("the above metrics" in the report).

## Files to Inspect

| File | Relevance |
|------|-----------|
| `ui/src/WorldviewsView.jsx` | `wv-card` grid + `WorldviewDetail` |
| `ui/src/WorldviewChip.jsx` | Header chip popover metrics |
| `ui/src/api.js` | Existing worldview + market-data endpoints |

## Out of Scope

- Building a new market-data feed (may be reused from existing pipelines);
  the spec is about surfacing and interacting with the data.
- Backend/API changes unless required to expose the metric columns.

## Handoff Notes

- Confirm the intended metric columns by visually checking the attached
  screenshot first.
- Follow the `feature-build` loop; UI changes require `rivus-validate` and the
  ship gate.

