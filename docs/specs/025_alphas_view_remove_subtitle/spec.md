# Spec 025: Remove the Alphas view subtitle paragraph

**Status**: Proposed (unassigned)
**Date**: 2026-08-24
**Live capture**: 2026-08-24, Alphas view header (local `make rivus`)
**Priority**: Low
**Type**: UX / trivial
**Source element**: `div.view-header` → `h1.view-title` + `div.view-subtitle`, `AlphaPoolView` (in `App.jsx:825`)

## Usability problem

The Alphas view header carries a subtitle paragraph ("Discovered, validated,
and rejected hypotheses. Review accepted alphas and monitor mining campaigns
started through MCP.") plus a stat row underneath. The title should just be
"Alphas" — the subtitle is redundant with the stat row and the page content
itself.

## What we saw (2026-08-24)

```html
<div>
  <h1 class="view-title">Alphas</h1>
  <div class="view-subtitle">Discovered, validated, and rejected hypotheses.
    Review accepted alphas and monitor mining campaigns started through MCP.</div>
  <div data-testid="alphas-stat-row" class="row gap-12 mt-8 mono">
    <span><strong>0</strong> in pool</span> · <span><strong>0</strong> tested</span> ·
    <span><strong>0</strong> evaluating</span> · <span><strong>0</strong> rejected</span>
  </div>
</div>
```

## Desired UX

Header shows just the title "Alphas" and the stat row — no subtitle
paragraph.

## Acceptance Criteria

1. The `div.view-subtitle` paragraph is removed from the Alphas view header.
2. `h1.view-title` ("Alphas") and the `data-testid="alphas-stat-row"` stat
   line remain unchanged.
3. No other view's header (which may share the same header component) loses
   its subtitle as a side effect — check for a shared header component before
   editing, and scope the change to `AlphaPoolView` only if the header is
   per-view.

## Reproduction

1. Sign in → **Alpha Pool** (Alphas view).
2. Header shows title + subtitle paragraph + stat row.

## Files

| File | Relevance |
|------|-----------|
| `ui/src/App.jsx` | `AlphaPoolView` rendering, ~line 825 |

## Out of scope

- The stat row itself (numbers/format) — see [Spec 026](../026_alpha_pool_count_mismatch/spec.md)
  for the count-mismatch investigation, once filed.

## Handoff

One-line-diff change; no test changes needed beyond removing/adjusting any
snapshot or text-content assertion that references the removed subtitle.
