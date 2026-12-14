# Spec 027: Finish wiring the restored alpha-mining launcher

**Status**: Proposed (unassigned) — continuation of [PR #16](https://github.com/rivusglobal/rivus-product/pull/16)
**Date**: 2026-08-24 (updated 2026-08-25 after live click-through — see "Confirmed blocker" below)
**Priority**: High (raised from Medium — the restored form does not currently work at all)
**Type**: Bug + Feature request (follow-up)
**Source element**: `div.mcp-action-note` ("Start alpha campaigns through MCP tool `start_autoresearch`"), `AlphaMiningView.jsx:2233`

## Confirmed blocker (2026-08-25, live click-through on `make rivus`)

**`AlphaMiningLauncher.jsx`'s form cannot successfully launch a campaign as
currently built — this is not a UI polish gap, it's dead on arrival.**

`POST /api/research/autoresearch` (`rivus/routes/research.py:5720`) now runs
every non-ML-mode request through `evaluate_alpha_launch_preflight`
(`rivus/agent/alpha_launch_preflight.py`, shipped in the vendored
`rivus_platform` wheel). That preflight requires
`launch_spec.{criteria, goal, research_direction}`
(`REQUIRED_LAUNCH_SPEC_FIELDS`). When any are missing, the endpoint returns
**HTTP 200** with `{"status": "needs_interview", "launch_ready": false, ...}`
— not an error, just no campaign created. The client renders this as the
"LAUNCH READINESS — Needs interview" panel already visible in the form.

`AlphaMiningLauncher.jsx` has **zero fields** for `criteria`, `goal`, or
`research_direction` (`grep` confirms "Needs interview" is only ever
rendered, never resolved) — it predates this preflight gate, which was
evidently added to the backend after commit `c7c74b772bad8...` (#231)
removed the UI trigger, while `start_autoresearch` (the MCP tool) presumably
was updated to collect these fields and this form never was.

**Verified live**: filled the form (strategy family, hypothesis, dates,
worldview) and clicked "Start Campaign" three times. All three requests
returned `200 OK` (1.3–2.2s each — real server-side work, not a fast-fail).
Queried the job store directly afterward
(`GET /api/research/campaigns?worldview_id=test-wv-001`): still only the 2
originally-seeded campaigns (`TC-TEST-001`, `TC-TEST-002`) — **none of the
three submissions created anything.**

## Background

PR #16 restored the minimal "+ Mine new alpha" trigger button (on the
campaign list header and the empty state) that opens the still-fully-wired
`AlphaMiningLauncher` form against the still-live `/api/research/autoresearch`
backend endpoint. Both had been kept in the codebase; only the UI trigger
was removed in commit `c7c74b772bad812ff96453818a5e6ee7a8d8ed56`
("feat(rivus): align research UI with MCP workflows (#231)", 2026-07-06) —
no ADR documents that removal as an intentional MCP-only policy (checked
`docs/architecture/v3/architecture_decisions.md`; the closest related
context, `docs/mcp/mcp-first-redesign.md`, describes MCP tool consolidation
but doesn't mandate stripping the UI form).

## What's still open after PR #16

1. **No page-level trigger**: `AlphaMiningView` accepts a `launcherTrigger`
   prop that, when incremented, opens the launcher
   (`AlphaMiningView.jsx:1487-1489`, now un-inverted by PR #16 to
   `setShowLauncher(true)`). Nothing currently passes/increments this prop —
   `AlphaPoolView.jsx` (the parent) has no button wired to it. Before PR
   #16, this same commit (#231) also downgraded `AlphaPoolView.jsx`'s
   "New campaign →" button to "View campaigns →" — that button now only
   navigates to the Mining tab, it doesn't open the launcher.
2. **Copy referencing MCP-only start**: `AlphaPoolView.jsx`'s subtitle
   ("...monitor mining campaigns started through MCP") is being removed
   entirely by [spec 025](../025_alphas_view_remove_subtitle/spec.md), so
   it self-resolves there — but any other MCP-only campaign-start copy
   found on the page should be updated to reflect that UI start is
   available again.
3. **No full local-env click-through verification yet**: PR #16 restored the
   trigger and updated the two tests that asserted its absence, but has not
   been through a `make rivus` local click-through of the actual launch
   flow (form submit → campaign starts → streams), nor a full
   `make test-smart` gate pass — only the CI-run `UI tests + build` check.

## Acceptance Criteria

1. **`AlphaMiningLauncher.jsx` collects `criteria`, `goal`, and
   `research_direction`** and sends them on `launch_spec` in the
   `/api/research/autoresearch` request body. Suggested UX: 3 textareas
   using the exact question text the backend already provides per-field
   (`_QUESTIONS_BY_FIELD` in `alpha_launch_preflight.py` — surface these as
   field labels/placeholders instead of duplicating new copy), so the form
   and the server-side "Needs interview" fallback stay in sync if the
   backend adds/renames a required field later.
2. Submitting a fully-filled form actually creates a campaign — verified by
   querying `GET /api/research/campaigns?worldview_id=<id>` afterward (or
   the SSE stream) and confirming a new row, not just a `200` response.
   Re-verify against the "0 in pool" false-success bug found above: a `200`
   with `needs_interview: true` must be surfaced in the UI as unmet
   requirements, not treated as launched.
3. `AlphaPoolView.jsx` passes a real trigger to `AlphaMiningView`'s
   `launcherTrigger` prop (or an equivalent direct call to open the
   launcher) from a visible action — e.g. restoring a page-level "New
   campaign" button, or confirming the "+ Mine new alpha" button PR #16
   already added to the Mining tab itself is sufficient and this prop can
   be considered dead/removable instead. Pick one; don't leave
   `launcherTrigger` half-wired with no caller.
4. No remaining UI copy claims campaign starts are MCP-only once this and
   spec 025 both ship.
5. Manual click-through on `make rivus` local env: click the launcher
   trigger, fill the form (including the 3 new fields), submit, confirm a
   campaign actually starts (present in `GET /api/research/campaigns`) and
   its SSE stream renders.
6. Full `make test-smart` gate pass before merge (PR #16 only has the CI
   check, not a local gate run).
7. Mandatory reviewer pass per repo policy (independent of whoever builds
   this).

## Files

| File | Relevance |
|------|-----------|
| `ui/src/AlphaMiningLauncher.jsx` | **Needs the 3 new fields** (`criteria`, `goal`, `research_direction`) wired into the request's `launch_spec` — this is now the primary work item, not a no-op restoration |
| `rivus/agent/alpha_launch_preflight.py` (vendored wheel) | Source of truth for required fields, their question text, and the `needs_interview` response shape — read-only reference, not editable here |
| `rivus/routes/research.py:5720` | `launch_autoresearch` — where the preflight gate is invoked; confirms the contract the form must satisfy |
| `ui/src/AlphaMiningView.jsx` | `launcherTrigger` prop (1451, 1487-1489) — currently wired but uncalled |
| `ui/src/AlphaPoolView.jsx` | Needs to actually pass/increment `launcherTrigger`, or the prop should be removed if PR #16's in-tab button is judged sufficient |

## Out of scope

- Any change to the `/api/research/autoresearch` backend endpoint — it's
  already live and unchanged by PR #16 or this spec.
- Re-litigating whether UI-driven campaign starts should exist at all —
  the user has already decided this should work; PR #231's removal was
  undocumented product decision, not an architectural mandate.

## Handoff

No longer small. The trigger-wiring decision (keep-vs-remove
`launcherTrigger`) is still a quick call, but the real work is the 3-field
form addition (AC 1) plus surfacing `needs_interview` correctly in the UI
(AC 2) — without those, PR #16 restores a button that opens a form that can
never successfully launch anything. Recommend treating this as its own PR
on top of #16 rather than trying to land both as one change: #16's trigger
restoration is independently correct and reviewed; the launch-spec fields
are new frontend work against an existing backend contract.
