# Spec 029: Alpha acceptance criteria — replace raw JSON with dropdown/form-based rule editing

**Status**: Proposed (unassigned)
**Date**: 2026-08-25
**Live capture**: 2026-08-24, Worldview edit form (local `make rivus`)
**Priority**: Medium
**Type**: Feature request
**Source element**: `textarea[value=form.alpha_criteria_text]`, `FieldLabel` "Alpha criteria", `WorldviewForm` in `ui/src/WorldviewsView.jsx` (~line 1316)

## Relationship to spec 024

Spec 024 already calls for a structured "Alpha acceptance criteria" card on the
Worldview **detail** page (AC 3–4 there), backed by `patchWorldviewCriteria`,
replacing the need to open the raw-JSON edit form for criteria changes. **This
spec is the same editor, not a second one.** It supersedes and extends 024's
criteria-specific ACs (3, 4, 6-for-criteria) with the concrete rule-editing UI
design; 024's universe-editing ACs (1, 2, 6-for-universe) are unaffected and
should ship independently. Do not build two different criteria editors — if
024 and this spec are picked up separately, the detail-page card described in
024 AC 3 should render the same per-rule component this spec defines, not a
second bespoke one, and 024's implementer should treat this spec as replacing
its AC 3/4 with the design below.

This spec additionally covers the **full edit form** (`WorldviewForm`,
`form.alpha_criteria_text`), which 024 explicitly left as unchanged raw JSON
(024 AC 5: "existing full-form editing keeps working unchanged"). That raw
textarea should also go away — there is no reason to keep a JSON-editing path
alive once a structured editor exists; a second, worse way to do the same
edit is a maintenance and correctness liability, not a feature.

## What we saw (2026-08-24)

`WorldviewForm`, field "Alpha criteria", renders a 7-row `<textarea>` bound to
`form.alpha_criteria_text`, pre-filled with:

```json
{
  "accepted": {
    "rules": [
      { "field": "peak_ic", "op": "gte", "value": 0.03 },
      { "field": "peak_ir", "op": "gte", "value": 0.1 },
      { "field": "residual_ic", "op": "gte", "value": 0.03 }
    ]
  }
}
```

Validation (`parseAlphaCriteria`, `WorldviewsView.jsx:249-276`) only runs at
submit time, via a `JSON.parse` + shape check. Typos in `field` are never
caught: the backend evaluator (`rivus/routes/research.py:_metrics_from_result`,
`_gate_evaluation`) does an unchecked `metrics.get(field)` — an unrecognized
field name silently resolves to `actual=None, passed=False` rather than
raising. A criteria rule with a misspelled field is not a parse error, it is a
rule that can never pass, discovered only when a legitimate alpha keeps
failing gate for no visible reason.

## Current data shape (verified against code, not assumed)

- `ui/src/WorldviewsView.jsx:37`: `VALID_ALPHA_CRITERIA_OPS = new Set(["abs_gte", "abs_gt", "gte", "gt", "lt", "lte"])` — the complete, closed op set.
- `ui/src/WorldviewsView.jsx:249-276`: three optional top-level sections — `accepted`, `full_alpha`, `alpha_pool` — each `{ rules: [{ field, op, value }] }`. Only `accepted.rules` is required; the other two are commonly absent.
- `rivus/routes/research.py:1209-1216` (`_metrics_from_result`) and `:1217-1222` (`_oos_metrics_from_result`): the **complete, closed set of valid `field` values** as actually consumed by the gate evaluator is exactly three — `peak_ic`, `peak_ir`, `residual_ic`. No other field name does anything but silently fail. There is no backend-side enum or validation of `field`/`op` at all; the frontend `VALID_ALPHA_CRITERIA_OPS` check is the only gate that exists today, and it does not cover `field`.

## Desired UX

1. Replace the raw-JSON textarea (both in `WorldviewForm` full-edit and in the
   024 detail-page card) with a structured, per-rule row:
   - `field`: closed dropdown — `peak_ic`, `peak_ir`, `residual_ic`.
   - `op`: closed dropdown — the six values of `VALID_ALPHA_CRITERIA_OPS`.
   - `value`: numeric input.
   - Row-level remove button; an "+ Add rule" button below the list.
2. Repeat the same per-rule list for each present section (`accepted` always
   shown; `full_alpha` / `alpha_pool` shown if present in the loaded worldview,
   or addable via an explicit "add section" control — do not silently invent
   sections that weren't there).
3. No JSON is shown or editable by default. If an operator needs to inspect
   the raw payload (e.g. for a bug report), a collapsed "view JSON" read-only
   preview is acceptable but must not be an editable input.

### Formula/expression mode — recommendation: skip it

Considered a secondary input mode parsing an expression like
`peak_ic >= 0.03 AND peak_ir >= 0.1` into the same rule list. **Recommend
against building it**: the field set is 3 values, the op set is 6 values, and
observed criteria blocks are 3-5 rules — a dropdown-row list covers that in
about the same number of clicks as typing a well-formed expression, with zero
parser/grammar surface to maintain and zero new failure mode (malformed
expression string) to design error messages for. A parser is justified once
the field/op vocabulary grows enough that dropdown rows become a wall (e.g.
double-digit field count, boolean nesting, cross-section references) — none
of which is true today. This is a recommendation, not a constraint: the
builder can add a formula mode later as a pure input-method addition on top
of the same rule-list state without touching the dropdown path, if usage data
says operators want it.

## Acceptance Criteria

1. No raw-JSON textarea is shown to the operator by default anywhere criteria
   are edited (full `WorldviewForm` and, if 024's detail-card ships first,
   the 024 card) — both converge on the same rule-row component.
2. `field` and `op` are closed dropdowns populated from the enumerated sets
   above (`peak_ic`/`peak_ir`/`residual_ic`; the six `VALID_ALPHA_CRITERIA_OPS`
   values) — an operator cannot type or construct an unrecognized field/op
   combination through the UI. This is enforced structurally (dropdown
   options), not only by a parse-time or submit-time error message.
3. `value` accepts numeric input only; empty/non-numeric value blocks
   save with an inline error, not a silent `NaN`/`null` write.
4. Add/remove rule works per-section; removing the last rule in a required
   section (`accepted`) is either blocked with an explanation or requires
   confirmation — an accepted-section with zero rules trivially always
   passes, which is a silent-acceptance foot-gun worth guarding against
   explicitly.
5. Saving reuses the existing `patchWorldviewCriteria` API call
   (`ui/src/api.js`) unchanged — this is a UI-only change. If the builder
   finds a reason the backend contract needs to change (e.g. to add
   server-side field/op validation to close the "unrecognized field
   silently fails" gap noted above), that is a separate, explicitly-scoped
   change — flag it, do not fold it into this PR silently.
6. Existing worldviews with a valid `accepted`/`full_alpha`/`alpha_pool`
   shape all round-trip through the new editor without data loss (load →
   render rows → save with no changes → payload is unchanged modulo key
   order).
7. Tests cover: rule add, rule remove, dropdown-only field/op entry (no
   free-text path exists to test against), numeric value validation, and
   round-trip load/save for a worldview with all three sections present.

## Reproduction

1. Sign in → **Worldviews** → open any worldview → **Edit**.
2. Scroll to the "Alpha criteria" field: a 7-row raw-JSON textarea, e.g. the
   `peak_ic`/`peak_ir`/`residual_ic` block quoted above.
3. Nothing stops an operator from typing `{"accepted":{"rules":[{"field":"pea_ik","op":"gte","value":0.03}]}}` (typo) — it parses as valid JSON, passes the shape check, saves, and the resulting rule silently never passes because `pea_ik` isn't a metric the evaluator knows.

## Files

| File | Relevance |
|------|-----------|
| `ui/src/WorldviewsView.jsx` | `VALID_ALPHA_CRITERIA_OPS` (37), `DEFAULT_ALPHA_CRITERIA`/`PREDICTION_ALPHA_CRITERIA` (40-57), `parseAlphaCriteria` (249-276), raw textarea (~1316-1330) |
| `ui/src/api.js` | `patchWorldviewCriteria` — reused unchanged |
| `rivus/routes/research.py` | `_metrics_from_result`/`_oos_metrics_from_result` (1209-1222) — authoritative closed set of valid `field` values; `_gate_evaluation` (1224+) — confirms unchecked `.get(field)`, no backend validation today |
| `docs/specs/024_worldview_universe_and_criteria_editable/spec.md` | Prior spec calling for the detail-page criteria card this spec's editor should fill; see "Relationship to spec 024" above |

## Out of scope

- Adding new `field` or `op` values to the underlying schema — this is a UI
  editability change over the existing closed set.
- Backend-side validation of `field`/`op` (noted as a gap above but not fixed
  here) — flag as a follow-up if the builder wants to pick it up, don't bundle
  it into this UI PR.
- The formula/expression input mode — recommended against above; leave as an
  optional future addition, not part of this spec's acceptance criteria.
- Universe editing (024 AC 1-2) — unaffected by this spec, ships independently.

## Handoff

If 024 and this spec are both unclaimed, prefer building this spec first (or
together) since it defines the concrete rule-row component; 024's detail-page
card should then just place that component, rather than someone independently
designing a criteria UI twice.
