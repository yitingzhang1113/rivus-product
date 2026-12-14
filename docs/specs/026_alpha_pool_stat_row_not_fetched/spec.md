# Spec 026: Alphas page-header stat row never loads on the Mining tab

**Status**: Proposed (unassigned)
**Date**: 2026-08-24
**Live capture**: 2026-08-24, Alpha Pool / Mining view, worldview `ashare-csi300-moutai-1d`
**Priority**: Medium
**Type**: Bug
**Source element**: `div[data-testid="alphas-stat-row"]`, `AlphaPoolView` header vs `AlphaMiningView` inline header

## Root cause (confirmed by investigation, 2026-08-24)

Two independent counters describe the same worldview's alpha pool and
disagree because one of them is never fetched:

- **Page-level header** (`ui/src/AlphaPoolView.jsx:1500-1512`,
  `data-testid="alphas-stat-row"`) derives its numbers from `data.summary`,
  populated only by `load(worldviewId)` → `fetchAlphaPool(...)`
  (`AlphaPoolView.jsx:854-903`).
- That `load()` call is gated by `activeTab === ALPHA_POOL_DEFAULT_TAB` in
  three places: the mount effect (`:916`, `:928` — explicitly skips `load()`
  and sets `loading=false` instead), the sync effect (`:945`), and the
  filter-change effect (`:959`).
- Navigating straight to the Mining/Campaigns tab (e.g. `?tab=campaigns`, the
  URL for a worldview's mining view) sets `activeTab = ALPHA_POOL_TAB_ID.CAMPAIGNS`
  on first render (`AlphaPoolView.jsx:788-797`). The stat row renders above
  the tabs, ungated by tab, so it renders immediately with `data === null` →
  `summary = {}` → every field falls back to `0`.
- **Mining-view header** (`ui/src/AlphaMiningView.jsx:2189-2190`,
  `miningSummary` built at `:2140-2155`) is computed independently from
  campaigns fetched via `fetchResearch(selectedWorldviewId ...)`
  (`:1561`), which is unconditional — so it correctly shows "3 tested".

This is a **display/loading bug**, not a genuine scope difference — both
headers are meant to describe the same worldview's pool, but the page
header's summary fetch silently never fires unless the operator manually
clicks over to the Pool tab first.

## What we saw (2026-08-24)

Header: "Alphas · 0 in pool · 0 tested · 0 evaluating · 0 rejected"
(page-level, stuck at zero). Mining view directly below it: "Alphas · 0 in
pool · 3 tested · 0 evaluating" (correct, worldview-scoped).

## Acceptance Criteria

1. The page-level `alphas-stat-row` shows correct, non-zero counts when the
   Mining/Campaigns tab is the initial/active tab (i.e. on direct navigation
   to a worldview's mining URL), not just after switching to the Pool tab.
2. Fix approach: either (a) drop the `activeTab === ALPHA_POOL_DEFAULT_TAB`
   guards at `AlphaPoolView.jsx:916, 928, 945, 959` so `load()` always fires
   on mount/worldview-change regardless of active tab, or (b) have the
   header stat row consume `AlphaMiningView`'s already-fetched
   `miningSummary` instead of maintaining a second independent
   fetch/derivation. Prefer (a) — smaller diff, reuses existing `data.summary`
   plumbing.
3. No regression to existing Pool-tab behavior or its own loading state.
4. Test coverage: landing directly on the Mining/Campaigns tab (not the
   default Pool tab) must assert the stat row shows real fetched counts, not
   zeros.

## Reproduction

1. Sign in → navigate directly to a worldview's Mining tab (e.g.
   `ashare-csi300-moutai-1d`, `?tab=campaigns`), not via clicking through
   Pool first.
2. Page header shows all zeros; the mining view's own inline stat line below
   it shows the real numbers.

## Files

| File | Relevance |
|------|-----------|
| `ui/src/AlphaPoolView.jsx` | `load()` gating (916, 928, 945, 959), stat row render (1500-1512), `data.summary` (1460-1468) |
| `ui/src/AlphaMiningView.jsx` | `miningSummary` (2140-2155, 2189-2190), independent `fetchResearch` (1561) |

## Out of scope

- Removing the page-header subtitle paragraph — see
  [Spec 025](../025_alphas_view_remove_subtitle/spec.md) (independent change,
  same header).
- Unifying the two summary computations into one shared source beyond what's
  needed to fix the zero-count bug.

## Handoff

Single-file fix in `AlphaPoolView.jsx` (drop the tab guard on `load()`).
Verify against real campaign data for a worldview with tested alphas.
