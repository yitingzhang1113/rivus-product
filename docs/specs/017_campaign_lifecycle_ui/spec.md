# Spec 017: Campaign lifecycle management in the UI

**Status**: Proposed (unassigned)
**Date**: 2026-08-21
**Priority**: High
**Type**: Feature request (recorded from user bug report)
**Source element**: `note`
**Depends on**: [Spec 020](020_campaign_card_ui_controls/spec.md) (same surface)

## Problem Statement

Campaign lifecycle actions are only reachable through MCP tools. In the
mining UI, when a campaign supports lifecycle actions, the header renders the
note *"Manage campaign lifecycle through MCP."* and nothing else — even though
the handlers and API calls are fully implemented in the client.

### Current Behavior

`AlphaMiningView` `CampaignDetailHeader` computes:

```js
const canResume = typeof onResume === "function" && (failed | interrupted | stopped);
const canStop = typeof onStop === "function" && isActiveCampaignStatus(status);
const canDelete = typeof onDelete === "function" && UI_TERMINAL_STATUSES.has(status);
```

but when any of these is true it renders only:

```jsx
<div className="mcp-action-note" role="note">
  Manage campaign lifecycle through MCP.
</div>
```

`resumeCampaign`, `stopCampaign`, and `deleteCampaign` exist in `api.js` and
the call site already wires `onResume` / `onStop` / `onDelete` with confirm
dialogs and error states — the buttons are simply never rendered.

### Desired Behavior

The campaign detail surface renders direct UI controls:

- **Resume** when the campaign is `failed` / `interrupted` / `stopped`.
- **Stop** when the campaign is `running` / `in_progress`.
- **Delete** when the campaign is terminal (`cancelled`, `failed`,
  `complete`, `archived`, `interrupted`, `stopped`).

Buttons call the existing handlers (confirmation included) and the MCP tools
keep working for agent-driven flows.

### Why This Matters

Users who start campaigns through the UI cannot stop, resume, or delete them
from the UI, leaving stuck or unwanted campaigns with no recovery path.

## Root Cause Analysis

The capability flags (`canResume` / `canStop` / `canDelete`) and callbacks are
all present in `AlphaMiningView.jsx`; the render path intentionally degraded
the actions to an MCP note. The UI work is: render the buttons and bind the
already-wired handlers.

## Acceptance Criteria

1. A failed/interrupted/stopped campaign shows a **Resume** button that calls
   the wired `onResume` (with the existing confirm/error flow).
2. A running/in-progress campaign shows a **Stop** button that calls the wired
   `onStop` and flips the row to `stopped`.
3. A terminal campaign shows a **Delete** button that calls the wired
   `onDelete` with confirmation and removes the row.
4. The MCP note is removed (or kept only as supplementary copy) once real
   controls render; MCP lifecycle tools still work.
5. `AlphaMiningView.test.jsx` covers the three button states and their
   handlers.

## Reproduction Steps

1. Open the app, sign in, go to **Alpha Pool** (`/alpha-pool`) → Mining.
2. Start a campaign (or open an existing failed/completed one).
3. Open the campaign detail: only the note *"Manage campaign lifecycle
   through MCP."* is shown; no Resume/Stop/Delete buttons.

## Evidence

User report 2026-08-21, element `note`, text: *"Manage campaign lifecycle
through MCP. allow lifecycle management through UI"*. Matches the exact
`mcp-action-note` string at `AlphaMiningView.jsx:531-532`.

## Files to Inspect

| File | Relevance |
|------|-----------|
| `ui/src/AlphaMiningView.jsx` | `CampaignDetailHeader` (lines ~334–545), call site (lines ~2357–2440) |
| `ui/src/api.js` | `resumeCampaign` / `stopCampaign` / `deleteCampaign` (lines ~619–643) |
| `ui/src/components/atoms/Button.jsx` | Button variants |

## Out of Scope

- Backend lifecycle endpoints (already exist).
- Strategy lifecycle (Strategies page) — separate surface.

## Handoff Notes

- Pair with spec 020: the same render path should switch from a passive card
  to an interactive control surface in one change set.
- UI change → PR on rivus-product.

