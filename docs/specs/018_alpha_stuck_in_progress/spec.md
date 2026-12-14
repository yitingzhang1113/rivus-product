# Spec 018: Campaign done, but alpha still shows IN PROGRESS

**Status**: Proposed (unassigned)
**Date**: 2026-08-21
**Priority**: High
**Type**: Bug (recorded from user bug report)
**Source element**: `span` (status pill)
**Depends on**: None

## Problem Statement

After a mining campaign finishes, alphas that belong to it can still display
the `IN PROGRESS` status pill (`span`), so the UI never reflects that the
campaign and its alphas are done.

### Current Behavior

- `StatusPill` renders `IN PROGRESS` for `in_progress` statuses.
- `AlphaMiningView.mapStatus(raw)` defaults any missing or unrecognized status
  to `in_progress`:

  ```js
  function mapStatus(raw) {
    if (!raw) return "in_progress";
    const lower = String(raw).toLowerCase();
    const mapped = STATUS_MAP[lower] ?? lower;
    return ALLOWED_STATUSES.has(mapped) ? mapped : "in_progress";
  }
  ```

- Campaign tree nodes derive status from the alpha verdict
  (`mapStatus(h.verdict === "ALPHA_ACCEPTED" ? "accepted" : h.verdict)`).
  When the campaign transitions to `complete` (SSE `done` →
  `mergeAutoresearchJob({ ...c, status: "complete" }, job)`), the per-alpha
  status/verdict is not reconciled, so rows can remain `in_progress`.

### Desired Behavior

When a campaign reaches a terminal state (`complete`, `failed`,
`interrupted`, `stopped`, `cancelled`), every alpha in that campaign reflects
its actual verdict/terminal state — no alpha shows `IN PROGRESS` after the
campaign is done.

### Why This Matters

The status pill is the primary signal of research progress; a permanently
spinning "IN PROGRESS" after completion makes the UI look hung and hides
results.

## Root Cause Analysis

Two compounding causes:

1. `mapStatus` treats unknown/missing alpha statuses as `in_progress` by
   default (fail-open to active instead of fail-closed to a determinate
   state).
2. Campaign completion updates the campaign record only; per-alpha status is
   not normalized from the terminal campaign state.

## Acceptance Criteria

1. Reproduce with a completed campaign: open **Alpha Pool** → Mining →
   campaign detail; no alpha row shows `IN PROGRESS`.
2. Terminal alphas show their real verdict/status (`accepted`, `rejected`,
   `complete`, etc.) rather than the `in_progress` fallback.
3. Alphas from a truly running campaign still show `IN PROGRESS`.
4. Regression test: campaign marked `complete` → all child alphas resolve to
   non-`in_progress` statuses; unknown status does not default to
   `in_progress` when the parent campaign is terminal.

## Reproduction Steps

1. Open the app, sign in, go to **Alpha Pool** (`/alpha-pool`) → Mining.
2. Open a campaign that has finished (status `complete`/`done`).
3. Observe alphas in the campaign tree/pool still showing the `IN PROGRESS`
   pill.

## Evidence

User report 2026-08-21, element `span`, text: *"IN PROGRESS — campaign done
but alpha still shows in progress"*. Matches the `StatusPill`
`IN PROGRESS` label (`StatusPill.jsx:85`) and the `mapStatus` fallback
(`AlphaMiningView.jsx:204-209`).

## Files to Inspect

| File | Relevance |
|------|-----------|
| `ui/src/AlphaMiningView.jsx` | `mapStatus` (line ~204), tree node status mapping (line ~2044), campaign `done` merge (lines ~1973–1990) |
| `ui/src/components/atoms/StatusPill.jsx` | `IN PROGRESS` label/tone |
| `ui/src/AlphaPoolView.jsx` | Alpha pool status rendering (`pool_status`) |

## Out of Scope

- Server-side status modeling changes unless the client cannot reconcile from
  existing payloads.
- Other status-defaulting issues unrelated to terminal campaign state.

## Handoff Notes

- Confirm the exact row that stays stuck (campaign tree vs alpha pool table)
  by reproducing first; fix the status reconciliation at the data layer so
  both surfaces agree.
- UI change → PR on rivus-product.

