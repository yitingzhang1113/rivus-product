# Spec 028: WorldviewChip — switching is broken, edit is dead, and the popover needs search/memory

**Status**: Proposed (unassigned)
**Date**: 2026-08-24
**Priority**: High
**Type**: Bug + Feature request
**Source element**: `button[aria-label^="worldview"]` / `WorldviewChip` popover (`ui/src/WorldviewChip.jsx`)

## Root cause (confirmed by investigation, 2026-08-24)

Two bugs and three missing affordances, all in `ui/src/WorldviewChip.jsx`.

### Bug 1 — picking a different worldview silently reverts

`onPick` (`WorldviewChip.jsx:547-553`) does:
```js
writeWorldviewParam(wv.id);   // fires react-router setSearchParams — not guaranteed to land same render
setActiveWorldviewId(wv.id);  // local state, updates immediately
```
The "sync FROM url" effect (`WorldviewChip.jsx:210-219`) lists `activeWorldviewId` as a dependency, so the optimistic `setActiveWorldviewId` re-triggers it on the next render. If the router's `searchParams` closure hasn't yet reflected the new URL (common — `setSearchParams` isn't synchronized with plain `useState`), the effect still reads the *old* id from `fromUrl` and reverts `activeWorldviewId` back. The write-back effect (`:227-240`) then re-persists the reverted id to the URL — the switch collapses to a no-op.

**This exact race was already found and fixed once** — `AlphaPoolView.jsx:839-852` has a fix comment describing and solving the identical bug via deferred URL writes + a generation guard. `WorldviewChip.jsx` never got that fix. Fix this by reusing the same pattern (or extracting it into a shared hook so it can't drift again).

Compounding: `StrategiesView.jsx:887` and `MLTrainingView.jsx:1542` render `<WorldviewChip worldview_id={...} />` with **no `onChange` prop at all**, unlike `AlphaPoolView.jsx:1515-1518`. Even after the race is fixed, these two views have no way to react to a successful pick beyond the shared URL param.

### Bug 2 — "edit" button is a confirmed no-op

`PopoverHeader` (`WorldviewChip.jsx:587-606`):
```js
onClick={(e) => {
  e.stopPropagation();
  // Edit hook is intentional placeholder — wired by parent later.
}}
```
Zero handler. `WorldviewChip`'s prop signature (`:161-169`) has no `onEdit` prop for `PopoverHeader` to call through to yet — this was left as a deliberate stub, never finished.

### Missing affordances (confirmed absent)

1. **No memory of last-selected worldview**: default selection is
   `fetchedList[0]` (`:270-278`) — API list order (effectively alphabetical),
   no localStorage/session persistence across loads.
2. **No search/filter**: `WorldviewSwitcher` (`:750-834`) renders the full
   list with no filter input, even though many worldviews are listed.
3. **Dead "— usage counts unavailable —" footer**: `PopoverFooter`
   (`:710-724`), driven by `EMPTY_FOOTER` (`:44-48`) since no backend
   aggregate endpoint exists (per comment at `:95-96`).

## Acceptance Criteria

1. Clicking a different worldview in the "SWITCH WORLDVIEW" list actually
   switches — no revert-to-previous race. Fix by adopting `AlphaPoolView`'s
   deferred-write + generation-guard pattern (extract to a shared hook if
   that avoids duplicating the fix a third time).
2. `StrategiesView.jsx` and `MLTrainingView.jsx` pass a real `onChange` to
   `WorldviewChip` so a successful switch is observable by those views too,
   not just via the shared URL param.
3. The "edit" button either opens a real edit flow for the current
   worldview (wire an `onEdit` prop through from the parent view that has
   navigation/edit-modal access) or is removed if no such flow is in scope —
   do not ship a clickable dead button either way.
4. The popover remembers the last-selected worldview across page
   loads/view changes (e.g. localStorage keyed by account), instead of
   always defaulting to list order.
5. The "SWITCH WORLDVIEW" list has a search/filter input that narrows the
   list as the operator types.
6. The "— usage counts unavailable —" footer line is removed.
7. Tests cover: switching does not revert (regression test for Bug 1),
   edit button behavior (either real navigation or removed), last-selection
   persistence, and search filtering.

## Reproduction

1. Sign in → any view with a `WorldviewChip` (e.g. Strategies) →
   `ashare-csi300-moutai-1d`.
2. Open the popover, click "edit" → nothing happens.
3. Click a different worldview in "SWITCH WORLDVIEW" → the chip reverts to
   the original worldview.

## Files

| File | Relevance |
|------|-----------|
| `ui/src/WorldviewChip.jsx` | All 5 issues — `onPick` (547-553), sync effect (210-219), write-back effect (227-240), `PopoverHeader` (587-606), `WorldviewSwitcher` (750-834), `PopoverFooter` (710-724), `EMPTY_FOOTER` (44-48) |
| `ui/src/AlphaPoolView.jsx` | Reference fix for the same race, `:839-852` |
| `ui/src/StrategiesView.jsx`, `ui/src/MLTrainingView.jsx` | Missing `onChange` wiring |

## Out of scope

- Building the backend usage-counts aggregate endpoint (footer is being
  removed, not fixed, in this spec).
- A full worldview-edit modal/flow, if that turns out to require net-new UI
  beyond what `WorldviewsView.jsx`'s existing edit form already provides —
  reuse it if possible.

## Handoff

Fix the switch-revert race first (it's the most severe — the chip is
currently unusable for its core purpose); the other 4 items are independent
and can ship together or separately.
