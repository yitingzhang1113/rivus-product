# Spec 020: Remove the passive campaign card; make the surface UI-controllable

**Status**: Proposed (unassigned)
**Date**: 2026-08-21
**Priority**: High
**Type**: Feature request (recorded from user bug report)
**Source element**: `div` (campaign detail card)
**Depends on**: [Spec 017](017_campaign_lifecycle_ui/spec.md) (same surface)

## Problem Statement

The campaign detail surface is a passive read-only card. When lifecycle
actions apply, the card only shows the note *"Manage campaign lifecycle
through MCP."* The user asked to remove the card and make the surface directly
controllable from the UI.

### Current Behavior

- `CampaignDetailHeader` renders a bordered `div` labeled **Campaign Detail**
  (`data-testid="alpha-mining-campaign-detail"`) with metadata, hypothesis
  description, research brief, and universe details.
- When `canResume` / `canStop` / `canDelete`, it shows the MCP note instead of
  controls; otherwise the card is entirely static.
- A related `campaign-card` popover was already removed in a prior change
  (see the code comment: *"the campaign-card popover was a redundant second
  control (removed per user request)"*).

### Desired Behavior

- The read-only "card" presentation is replaced (or restructured) into an
  interactive control surface: metadata stays scannable, but the primary
  affordances are direct **Resume / Stop / Delete** actions bound to the
  already-wired handlers.
- The surface reflects state (busy/error) while actions run.

### Why This Matters

A card that only tells the user to go use MCP gives no path to act inside the
app; removing it in favor of real controls is the same request as spec 017 and
should land together.

## Root Cause Analysis

`CampaignDetailHeader` was built as a display component: it computes
`canResume` / `canStop` / `canDelete` and receives fully wired callbacks, but
its render path substitutes the MCP note for buttons. The card chrome itself
is the only container, so the change is to render the action row inside it
(or replace the container) with the actual buttons.

## Acceptance Criteria

1. The campaign detail surface no longer presents lifecycle actions solely as
   an MCP note; Resume/Stop/Delete buttons render per the status rules from
   spec 017.
2. The surface keeps the scannable metadata (status, hypothesis, counts,
   started) in a compact form — a card is acceptable if it is interactive and
   contains the controls.
3. Busy/error states from the wired handlers (`resuming`, `stopping`,
   `deleting`, `*Error`) render in the control area.
4. Tests cover the control states and confirm dialogs (shared with spec 017).

## Reproduction Steps

1. Open the app, sign in, go to **Alpha Pool** (`/alpha-pool`) → Mining.
2. Open a campaign detail (running, failed, or completed).
3. Observe the passive card with only the MCP lifecycle note and no controls.

## Evidence

User report 2026-08-21, element `div`, note: *"remove the card and make it UI
controllable as well"*. Code comment in `AlphaMiningView.jsx` confirms a prior
related card-removal request.

## Files to Inspect

| File | Relevance |
|------|-----------|
| `ui/src/AlphaMiningView.jsx` | `CampaignDetailHeader` (lines ~334–545), call site (lines ~2357–2440), card-removal comment (~line 515) |
| `ui/src/AlphaMiningView.test.jsx` | Existing expectations for the detail card |
| `ui/src/api.js` | `resumeCampaign` / `stopCampaign` / `deleteCampaign` |

## Out of Scope

- Removing metadata entirely (still needs to be scannable).
- Backend changes.

## Handoff Notes

- Implement together with spec 017 — same component, one change set.
- UI change → PR on rivus-product.

