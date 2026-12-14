# Spec 014: Worldview — online edit, delete, and create in the UI

**Status**: Proposed (unassigned)
**Date**: 2026-08-21
**Priority**: High
**Type**: Feature request (recorded from user bug report)
**Source element**: `div` (Worldviews page)
**Depends on**: None

## Problem Statement

The Worldviews page is effectively read-only in the UI. All create/update
copy and empty-state messaging points the user to MCP tools instead, even
though the client-side CRUD plumbing already exists.

### Current Behavior

- Page subtitle: *"Inspect worldview universes, horizons, benchmarks and fee
  models. Create or update them through MCP tools."*
- Header note (`role="note"`): *"Manage via MCP: `worldview` and
  `instrument_catalog`"*
- Empty state: *"No worldviews yet. Create one through MCP, then monitor it
  here."*
- Detail header note: *"Edit through MCP: `worldview`"*
- `WorldviewDetail` is always rendered with `isEditing={false}` (hardcoded),
  and there is no visible "New worldview" / "Edit" / "Delete" affordance on
  the page.

### Desired Behavior

Users can create, edit, and delete worldviews directly in the UI:

- A "New worldview" action opens the existing `WorldviewForm` in create mode.
- Each worldview card/detail exposes Edit and Delete actions with the existing
  confirmation flow.
- UI mutations call the same endpoints as the MCP tools
  (`createWorldview` / `updateWorldview` / `deleteWorldview`).

### Why This Matters

Worldview configuration is a core research-setup action; requiring an MCP
client for it makes the product unusable for non-agent users and forces users
to leave the app for basic CRUD.

## Root Cause Analysis

`ui/src/WorldviewsView.jsx` already contains the full CRUD machinery:

- `openCreate()` / `openEdit(wv)` / `handleSave` / `handleDelete` and the
  `WorldviewForm` component exist.
- `api.js` exposes `createWorldview`, `updateWorldview`, and
  `deleteWorldview`.

The UI simply never exposes the controls: the detail render hardcodes
`isEditing={false}`, no "New" button is rendered in the page header, and every
empty/action slot is replaced with MCP-only copy.

## Acceptance Criteria

1. On `/worldviews` with zero worldviews, the empty state offers a visible
   "Create worldview" action that opens the create form.
2. On `/worldviews` with ≥1 worldview, each worldview card or the selected
   detail offers visible Edit and Delete actions.
3. Edit pre-fills the existing worldview and saves via `updateWorldview`;
   create saves via `createWorldview`; delete asks for confirmation and calls
   `deleteWorldview`, then refreshes the list.
4. MCP-based management continues to work (no regression in the
   `worldview` / `instrument_catalog` tool paths).
5. `WorldviewsView.test.jsx` covers create, edit, and delete happy paths plus
   delete confirmation.

## Reproduction Steps

1. Open the local Product UI (`make rivus`) and sign in.
2. Navigate to **Worldviews** (sidebar, `/worldviews`).
3. Observe that the only way to create/update is the MCP copy; no create/edit/
   delete buttons are available in the UI.

## Evidence

User report 2026-08-21 with attached screenshot
(screenshot in this spec folder's `evidence/` if present,
OCR: A-share ticker list with prices/% changes — the worldview constituents
surface the report is about).

## Files to Inspect

| File | Relevance |
|------|-----------|
| `ui/src/WorldviewsView.jsx` | Page shell, CRUD handlers, hardcoded `isEditing={false}`, MCP-only copy |
| `ui/src/api.js` | `createWorldview` / `updateWorldview` / `deleteWorldview` |
| `ui/src/WorldviewsView.test.jsx` | Existing test coverage |

## Out of Scope

- `instrument_catalog` management (referenced by the header note) — separate
  surface.
- Backend changes; the API endpoints already exist.

## Handoff Notes

- Confirm the exact affordance placement against the attached screenshot
  (visual check is the first step for the picking agent).
- Follow feature-build; Product UI changes ship via PR on rivus-product.

