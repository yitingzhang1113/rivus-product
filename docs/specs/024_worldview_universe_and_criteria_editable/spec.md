# Spec 024: Make worldview universe and alpha acceptance criteria editable in place

**Status**: Proposed (unassigned)
**Date**: 2026-08-24
**Live capture**: 2026-08-24, Worldview detail page (local `make rivus`)
**Priority**: Medium
**Type**: Feature request
**Source element**: `div.card` (Universe), `WorldviewDetail` in `ui/src/WorldviewsView.jsx`

## Usability problem

The worldview detail view (`WorldviewDetail`, `ui/src/WorldviewsView.jsx:665-779`)
renders the universe as a flat, read-only wall of tags — 50 instrument codes
with no filter, no search, no per-item removal, and no bulk-add. The only
way to change the universe today is to click "Edit" and open the full
`WorldviewForm`, which swaps in `InstrumentPicker`
(`ui/src/components/sections/ml/InstrumentPicker.jsx`) — but that component
has no CSV/bulk-paste import either (grepped for csv/import/paste/bulk —
none found).

Separately, **alpha acceptance criteria** (`wv.alpha_criteria` — the
`peak_ic`/`peak_ir`/`residual_ic` gate rules used to accept an alpha) has no
presence at all in the read-only detail view. It's only reachable by opening
the full edit form, where it's a single raw JSON textarea
(`form.alpha_criteria_text`, line ~1274) — not a structured, reviewable
field.

## What we saw (2026-08-24)

- **Universe** card: "50 instruments" header, then 50 plain `Tag` chips
  (000001, 000002, ... 600570) with no interaction at all — not even a
  tooltip or copy affordance.
- No "Alpha acceptance criteria" card anywhere in the detail view.
- The create/edit form (`WorldviewForm`) does support editing the universe
  via `InstrumentPicker` and editing criteria via a raw JSON text field, but
  only inside full edit mode, not as a direct, scoped edit from the detail
  view.

## Desired UX

1. **Universe** becomes editable directly from the detail view (not gated
   behind "Edit" for the whole worldview):
   - Filter/search box over the current instrument list.
   - Add/remove individual instruments inline.
   - Bulk import from CSV (paste or file) — comma or newline-delimited
     instrument codes, validated against the existing catalog before adding.
2. **Alpha acceptance criteria** gets its own card in the detail view. **The
   rule-editing UI itself (dropdowns, add/remove row, validation) is
   [spec 029](../029_alpha_criteria_formula_editor/spec.md)'s design, not a
   second one designed here** — this spec only calls for placing that
   component in a detail-page card, wired to the existing
   `patchWorldviewCriteria` API call (`ui/src/api.js`, `WorldviewsView.jsx:7`),
   instead of independently redesigning the rule editor.

## Acceptance Criteria

1. From the worldview detail view, an operator can filter the universe list,
   remove an instrument, add an instrument by code, and bulk-import a list
   of instrument codes from pasted/CSV text — without opening the full
   "Edit worldview" form.
2. Bulk import validates each code against the instrument catalog
   (`fetchInstrumentCatalog`, already imported in `WorldviewsView.jsx:8`)
   before adding; invalid codes are rejected with a clear error, not silently
   dropped or silently added.
3. **Prerequisite: [spec 029](../029_alpha_criteria_formula_editor/spec.md)
   ships first, or in the same PR.** A new "Alpha acceptance criteria" card
   on the detail view places spec 029's rule-editor component over
   `wv.alpha_criteria`, independent of whether the worldview is rolling or
   fixed-universe. Do not build a second, bespoke rule list here — see
   "Out of scope" below.
4. That card saves through `patchWorldviewCriteria` (or equivalent) using
   spec 029's component's existing save path — no new save logic is defined
   by this spec.
5. Existing full-form editing (`WorldviewForm`) keeps working unchanged for
   operators who prefer it — this is an additive, faster path, not a
   replacement. (Superseded if spec 029 removes the raw-JSON textarea per
   its own AC 1 — in that case this AC no longer applies; do not resurrect
   the textarea to satisfy it.)
6. Tests cover: universe filter, add, remove, bulk-import validation
   (good + bad rows), and that the detail-page criteria card renders and
   saves via spec 029's component (a placement/wiring test — the rule-editor
   behavior itself is covered by spec 029's own tests, not duplicated here).

## Reproduction

1. Sign in → **Worldviews** → open any worldview with a non-trivial universe
   (e.g. `ashare-csi300-moutai-1d`, 50 instruments).
2. Universe card: no filter, no per-tag remove, no import affordance.
3. No acceptance-criteria card anywhere on the page.

## Files

| File | Relevance |
|------|-----------|
| `ui/src/WorldviewsView.jsx` | `WorldviewDetail` (665-779), `patchWorldviewCriteria` import (line 7), `DEFAULT_ALPHA_CRITERIA` (35-43) — criteria card placement only; the rule-editor component itself lives wherever spec 029 puts it |
| `ui/src/components/sections/ml/InstrumentPicker.jsx` | Existing picker — needs CSV/bulk-paste support, or a new lightweight import affordance reusing its validation |
| `ui/src/api.js` | `fetchInstrumentCatalog`, `patchWorldviewCriteria` — existing endpoints to build on |

## Out of scope

- Designing the criteria rule-editor itself (dropdowns, validation, per-rule
  add/remove, formula-mode decision) — that is spec 029's design and a
  prerequisite for AC 3-4 here, not something to re-derive in this spec.
- Changing the acceptance-criteria rule schema itself (`peak_ic`/`peak_ir`/`residual_ic`
  fields, valid ops) — this is a UI editability change only.
- Rolling-universe filter editing (`prediction_universes`) — this spec covers
  the fixed-instrument-list case; rolling filters already have their own
  summary/edit path.

## Blocking dependency (found 2026-08-25)

**Bulk-import validation (AC 2) will time out before it can ship, and this
needs fixing first, not discovered mid-build.** `fetchInstrumentCatalog`
— the exact function AC 2 calls to validate pasted codes — already fails in
practice: live-reproduced as "Failed to load instrument catalog: Rivus
request timed out after 30000ms" on the existing single-instrument catalog
picker (`CatalogPickerField`, same file).

Root-caused: `rivus/server.py`'s `get_instrument_catalog` handler loops over
all 4 `AssetClass` values and, for each, runs an **unbounded, unfiltered
DynamoDB `Query`** over the entire `instruments` partition
(`CatalogStore.list_instruments` → `backend.query_prefix("canonical/")`,
paginating on `LastEvaluatedKey` with no `Limit`) — asset-class filtering
happens client-side in Python *after* the full fetch, so the whole-catalog
scan repeats 4x per page load, synchronously blocking the event loop (no
`run_in_executor`). Same class of bug as specs 014/015 in the sibling
`rivus` monorepo (unbounded namespace-wide scan on the request path).

This spec and that fix should be **one piece of work, not two**: building
AC 2's bulk-import UI against a catalog endpoint that already times out at
30s just moves the same failure into the new component. Recommended order:
1. Fix `get_instrument_catalog` to scope the DynamoDB query by asset class
   server-side (not client-side-after-fetch) and add a `Limit`/pagination
   bound — or, better, add a `?q=` search-as-you-type endpoint, since the
   picker's UX (search box, match count) already assumes filtered results
   rather than a full in-browser list.
2. Build AC 2's bulk-import validation against the fixed/search-capable
   endpoint.

## Handoff

Two independent pieces that touch the same file but different cards, with
different blockers:

- **Universe editing (AC 1-2)** is gated on the `get_instrument_catalog`
  backend fix above (see "Blocking dependency"). Can ship on its own once
  that's fixed, regardless of spec 029's status.
- **Criteria card (AC 3-4)** is gated on [spec 029](../029_alpha_criteria_formula_editor/spec.md)
  landing first, or in the same PR — 029 owns the rule-editor design; this
  spec only places it. Do not pick up AC 3-4 before 029 is at least in
  progress, and coordinate with whoever's building 029 rather than building
  a second criteria editor in parallel.

If only one side is being picked up, prefer universe editing (AC 1-2) —
it has no cross-spec dependency once the catalog fix lands.
