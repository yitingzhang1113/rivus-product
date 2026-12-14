# Spec 021: Observe numbers do not match the actual running system

**Status**: Proposed (unassigned)
**Date**: 2026-08-21
**Priority**: High
**Type**: Bug (recorded from user bug report)
**Source element**: `div` (numbers/metrics)
**Depends on**: None

## Problem Statement

Numbers displayed in the app do not match the actual running system. The
Observe surface shows totals (trading P&L/equity, request counts, connection
counts) derived from Prometheus-style metrics that can disagree with the
engine's real state.

### Current Behavior

- `ObserveView` derives the Trading panel from `rivus_trading_total_pnl` and
  `rivus_trading_total_equity` (plus HTTP/WS/MCP counters) read from
  `/metrics` samples:

  ```js
  pnl: Number.isFinite(trading.total_pnl) ? trading.total_pnl : NaN,
  equity: Number.isFinite(trading.total_equity) ? trading.total_equity : NaN,
  ```

- The screenshot attached to the report shows a positions/P&L table whose
  totals (e.g., total P&L −68,700.53, market values, per-position P&L) do not
  match what the running system reports.

### Desired Behavior

- Displayed numbers reconcile with the actual running system (single source of
  truth, fresh snapshot).
- Where metrics lag or drift, the UI shows staleness (timestamp/age) instead
  of presenting mismatched values as current.

### Why This Matters

Monitoring numbers that disagree with reality undermine the Observe surface —
users cannot trust the panel to reflect the live system, and mismatched P&L
can mask real problems.

## Root Cause Analysis

Likely contributors (verify during implementation):

1. The metrics exporter and the engine publish different accounting basis
   (e.g., realized-only vs mark-to-market, timing, or missing position
   updates).
2. The snapshot is sampled at a different cadence than the engine state, or
   `/metrics` counters reset (process restart) while the UI labels them as
   totals.
3. The UI has no staleness indicator, so old values are presented as current.

## Acceptance Criteria

1. Reproduce by comparing the Observe Trading panel against the running
   engine/broker state; document the delta and its direction.
2. After the fix, panel totals agree with the engine's authoritative state
   within a defined tolerance (state the tolerance in the implementation).
3. When the snapshot is stale or the source is unavailable, the panel shows
   the last-updated time and/or an explicit stale marker rather than
   presenting mismatched values as current.
4. Regression tests cover the metric derivation and staleness rendering.

## Reproduction Steps

1. Open the app, sign in, go to **Observe**.
2. With a live/paper trading system running, compare the Trading panel totals
   (total P&L, total equity) and request counters against the engine's actual
   state (broker/backtest source).
3. Observe mismatched numbers.

## Evidence

User report 2026-08-21, element `div`, note: *"these numbers are not matching
the actual running htings"* (sic). Reference screenshot:
`evidence/` in this spec folder (if a screenshot was checked in)
— OCR shows a positions/P&L table with totals (e.g., −68,700.53), avg price,
market value, and per-position P&L.

## Files to Inspect

| File | Relevance |
|------|-----------|
| `ui/src/ObserveView.jsx` | `deriveTrading` (lines ~205–230), Trading rows (lines ~390–405) |
| Metrics exporter (Prometheus `/metrics`) | `rivus_trading_total_pnl` / `rivus_trading_total_equity` emission |
| Engine/trading state source | Authoritative totals for reconciliation |

## Out of Scope

- Broker/Robinhood/同花顺 integrations outside the Rivus engine.
- Backtest accuracy (only the live/paper running system's displayed numbers).

## Handoff Notes

- Start by reproducing and quantifying the delta (direction, magnitude,
  cadence) before choosing the authoritative source.
- Backend/metrics changes ship via PR; tests must pin the reconciliation.

