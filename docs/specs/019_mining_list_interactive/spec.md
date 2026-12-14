# Spec 019: Redesign the mining list to be more interactive

**Status**: Proposed (unassigned)
**Date**: 2026-08-21
**Priority**: Medium
**Type**: UX redesign (recorded from user bug report)
**Source element**: `div` (list)
**Depends on**: [Spec 017](017_campaign_lifecycle_ui/spec.md),
[Spec 020](020_campaign_card_ui_controls/spec.md) (shared mining surface)

## Problem Statement

The mining campaign/hypothesis list reads as a plain read-only table: rows
select a campaign but provide no inline context, actions, or richer
interaction, and the list does not feel like a live research console.

### Current Behavior

- The mining page renders `CampaignList` (a `DataTable` with ID, Status,
  α count, Accepted, Hypothesis, Worldview, Started) and a `CampaignTree` for
  the selected campaign's hypotheses.
- Row interaction is limited to select-on-click; there are no inline actions,
  expandable detail, or hover affordances for individual rows.
- The attached screenshot's reference list (ticker rows with live quote
  columns) shows the level of density/interactivity the user expects.

### Desired Behavior

The list is a first-class interactive surface:

- Rows have clear hover/focus states and affordances (expand chevron, action
  menu, click target).
- Inline actions where relevant (e.g., open detail, stop/resume/delete from
  the row, jump to the alpha pool).
- Density and columns comparable to the attached reference list, showing the
  metrics that matter per row.

### Why This Matters

The campaign list is the hub for research monitoring; a static table hides
the live state of campaigns and makes management feel indirect.

## Root Cause Analysis

`CampaignList` is a thin `DataTable` wrapper (119 lines) with no row
interaction beyond `onRowClick`, and `CampaignTree` renders a static tree.
There is no row-level action layer or expanded state.

## Acceptance Criteria

1. Each campaign row is keyboard-accessible and shows hover/focus states.
2. Rows can expand to reveal inline detail (hypothesis, counts, universe) or
   offer an explicit action menu without leaving the list.
3. Where a row-level action applies (stop/resume/delete), it reuses the
   handlers from spec 017 and does not require opening the detail card.
4. Existing sort + select behavior keeps working; tests cover expanded state
   and row actions.

## Reproduction Steps

1. Open the app, sign in, go to **Alpha Pool** (`/alpha-pool`) → Mining.
2. View the campaign list with several campaigns.
3. Observe rows only select-on-click with no inline actions or expandable
   detail.

## Evidence

User report 2026-08-21, element `div`, note: *"redesign list - make it more
interactive"*. Reference screenshot:
`evidence/` in this spec folder (if a screenshot was checked in)
— OCR shows a dense ticker list with live quote columns.

## Files to Inspect

| File | Relevance |
|------|-----------|
| `ui/src/components/sections/mining/CampaignList.jsx` | Campaign table |
| `ui/src/components/sections/mining/CampaignTree.jsx` | Hypothesis tree |
| `ui/src/AlphaMiningView.jsx` | List state + handlers (spec 017) |

## Out of Scope

- The alpha pool table in `AlphaPoolView` (already interactive; separate
  surface).
- Backend changes; this is presentation/interaction only.

## Handoff Notes

- Visually confirm the intended interaction pattern from the attached
  screenshot before building.
- UI change → PR on rivus-product.

