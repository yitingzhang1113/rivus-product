# Spec 016: Alert strips need a Retry button

**Status**: Proposed (unassigned)
**Date**: 2026-08-21
**Priority**: Medium
**Type**: Bug (recorded from user bug report)
**Source element**: `alert`
**Depends on**: None

## Problem Statement

Inline alert banners that report fetch errors have no Retry action, so a user
who hits a transient failure cannot recover without reloading the page.

### Current Behavior

- `ObserveView` renders a consolidated `role="alert"` strip when the metrics
  or REST fetch fails:
  `/metrics fetch error: ...` and `REST endpoint error: ...`.
  The strip has no Retry button; only the full-screen `ErrorState` (fatal,
  no data) exposes `onRetry={refresh}`.
- `LandingView`'s `SourceError` ("MCP tool catalog could not be loaded from
  Rivus: ...") likewise has no retry affordance; recovery requires navigating
  away and back.

### Desired Behavior

Every transient-failure alert includes an explicit Retry action that
re-invokes the failed load without a full page reload:

- Observe alert strip → Retry calls the existing `refresh`.
- Landing `SourceError` → Retry re-runs `loadCatalogSource("tools", ...)`.

### Why This Matters

Transient network/API failures are common; a dead-end alert forces a reload
and erodes trust in the monitoring surface.

## Root Cause Analysis

The alert components were built as one-way status displays. `ObserveView`
wires `refresh` for the fatal `ErrorState` path only, and `LandingView`'s
`SourceError` is a static note with no callback prop at all.

## Acceptance Criteria

1. On `/observe` with `/metrics` or REST fetch failing, the `role="alert"`
   strip renders a Retry button; clicking it re-runs the failed fetch and the
   alert clears on success.
2. On `/landing` with the MCP catalog fetch failing, the error note renders a
   Retry button that re-runs the catalog load.
3. Tests cover the retry action for both surfaces (button present, click
   re-fetches, alert disappears on success).

## Reproduction Steps

1. Open the app and sign in.
2. Navigate to **Observe** and induce a metrics/REST fetch failure (e.g.,
   stop the local service while the page polls, or block the endpoint).
3. Observe the alert strip appears with no Retry button.
4. Same on **MCP Service** (`/landing`) when the MCP tool catalog fetch fails.

## Evidence

User report 2026-08-21, element `alert`, note: *"retry button"*. The attached
screenshot was not resolvable to a specific alert in the OCR pass; the two
alert surfaces above are the concrete code matches.

## Files to Inspect

| File | Relevance |
|------|-----------|
| `ui/src/ObserveView.jsx` | `role="alert"` strip (lines ~527–560) and `refresh` |
| `ui/src/LandingView.jsx` | `SourceError` / `loadCatalogSource` |
| `ui/src/components/molecules/ErrorState.jsx` | Existing retry pattern to reuse |

## Out of Scope

- Retry for auth/device-approval flows (separate UX).
- Automatic retry policies; this spec is only about the explicit button.

## Handoff Notes

- Reuse the existing `ErrorState`/Button patterns so the alert and the full
  error state behave consistently.
- UI change → PR on rivus-product.

