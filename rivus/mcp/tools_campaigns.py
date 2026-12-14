"""Unified research-campaign MCP verbs (ADR-031 Phase 2, §4.2).

One verb set for the alpha and ML lifecycles (strategy is Phase 3): a local
agent that learned one lifecycle already knows the other. Each campaign moves
through the shared state machine (§5)::

    INTERVIEW -> READY_FOR_CONFIRMATION -> QUEUED -> RUNNING
              -> COMPLETED | FAILED | STOPPED

Interviews are persistent server-side drafts (§6, :mod:`rivus.mcp.campaign_drafts`):
a bare ``start_research_campaign`` mints or resumes an ``INTERVIEW`` draft; the
agent asks the user each question and submits answers via ``answer_interview``;
once complete the server compiles a brief with a ``brief_token``; the agent
relays the brief and retries with ``confirmed=true`` + that token, which
launches the campaign on the cloud agent worker.

These functions return the ADR-031 uniform envelope (§10). They are exported
for the hosted catalog; ``rivus.mcp.http`` (owned by another teammate) wires
them into the tool list. The alpha-mining aliases
(``start_alpha_mining``/``get_alpha_mining_campaign``/``list_alpha_mining_campaigns``)
stay untouched at the ``rivus.mcp.server`` layer.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Final, Mapping, Optional

from rivus.agent.campaign import (
    CAMPAIGN_ERROR_FIELD,
    CAMPAIGN_FAILED_STAGE_FIELD,
    CAMPAIGN_STATUS_DETAIL_FIELD,
)
from rivus.agent.loop_proposal_repeats import CAMPAIGN_REPEAT_REJECTION_FIELD
from rivus.autoresearch_constants import CAMPAIGN_LAUNCH_LOCK_FLAG, DEFAULT_MAX_LOOPS
from rivus.campaign_quota import (
    CAMPAIGN_RESUME_AT_FIELD,
    CAMPAIGN_SUSPENSION_REASON_FIELD,
)
from rivus.mcp.campaign_drafts import (
    DRAFT_FLAG_FIELD,
    LAUNCH_ERROR_FIELD,
    CampaignDraft,
    CampaignDraftStore,
    CampaignKind,
    DraftError,
    DraftState,
    InterviewAnswer,
    ProvenanceKind,
    raise_on_stated_bound_divergence,
    resolve_launch_bound_overrides,
)

# Canonical StrEnums + envelope constant come from the phase-1 contracts module.
# NOTE (pending-merge): as of this commit ``rivus.mcp.contracts`` is being
# authored by phase1-builder and may not yet be on the branch. This import is
# intentional per the build brief — do NOT duplicate the enums here. If the
# module is absent the tool layer will fail to import until Phase 1 lands.
from rivus.mcp.contracts import (  # type: ignore[import-not-found]
    SCHEMA_VERSION,
    CampaignState,
    ErrorCode,
    LoopStage,
)
from rivus.mcp.tools_base import (
    _resolve_worldview_name_to_id,
    _session_id,
    _session_user_id,
)
from rivus.mcp.worldview_briefing import (
    _resolve_time_axis_for_interview,
    _worldview_launch_context,
)
from rivus.worker.runtime_observability import redact_and_cap_log_tail

logger = logging.getLogger("rivus.mcp.tools")

_LEDGER_WINDOW = 10  # summary-first: last N loops (§5, §15.6)

# Resolved verdict that means "still evaluating"; mapped back to a null ledger
# verdict so AC5's "null only for genuinely pending" invariant holds.
_PENDING_VERDICT = "PENDING"

_CAMPAIGN_ID_RE = re.compile(r"[A-Za-z0-9_-]+")
_FIRST_LOOP_PROMPT_STATUS_DETAIL = (
    "Relay agent session is ready; sending the first-loop mining prompt."
)

# Accepted-alpha target for campaigns launched through the interview-driven
# ``start_research_campaign`` verb. ``CampaignRequest.target_accepted_count`` is
# now required (no silent Pydantic default), so this launch surface must supply
# a value explicitly. The interview/brief does not collect an accepted target,
# so this is the documented launch policy for that surface: a chat-initiated
# exploratory alpha campaign succeeds once one alpha clears the acceptance
# gates. It is passed openly at the single launch site below (not a hidden
# ``or 1`` / Pydantic default) and is greppable to one definition; steering the
# running campaign can raise it later via ``steer_research_campaign``.
_START_RESEARCH_CAMPAIGN_TARGET_ACCEPTED_COUNT: int = 1


def _alpha_launch_bounds_from_spec(
    spec: dict[str, Any], *, overrides: Optional[Mapping[str, Any]] = None
) -> dict[str, Any]:
    """Resolve alpha launch bounds from a resolved draft spec.

    ``max_loops`` / ``target_accepted_count`` reach the spec only when the
    launch_spec carried them (already validated to positive ints at draft seed
    time). When present they override the launch-surface defaults; when absent
    the defaults apply — ``start_autoresearch``'s own max_loops default, and the
    documented ``_START_RESEARCH_CAMPAIGN_TARGET_ACCEPTED_COUNT`` accepted
    target. Returns a ``max_loops_kwargs`` mapping so an absent bound omits the
    argument entirely (letting start_autoresearch apply its own default) rather
    than forwarding a hardcoded value here.

    ``overrides`` (already-validated bounds from a confirm-time ``launch_spec``
    passed alongside ``campaign_id``) take priority over ``spec`` — this is how
    bounds supplied on the confirm call reach the launch without ever being
    written into ``draft.spec`` (which would shift ``spec_hash()`` and
    invalidate an already-issued ``brief_token``).
    """
    overrides = overrides or {}
    max_loops_kwargs: dict[str, int] = {}
    raw_max_loops = overrides.get("max_loops", spec.get("max_loops"))
    if raw_max_loops is not None:
        max_loops_kwargs["max_loops"] = int(raw_max_loops)

    raw_target = overrides.get("target_accepted_count", spec.get("target_accepted_count"))
    target_accepted_count = (
        int(raw_target)
        if raw_target is not None
        else _START_RESEARCH_CAMPAIGN_TARGET_ACCEPTED_COUNT
    )
    return {
        "max_loops_kwargs": max_loops_kwargs,
        "target_accepted_count": target_accepted_count,
        # What this launch will ACTUALLY execute with, including the value that
        # applies by default when no structured bound was supplied. Only this
        # resolved view can be compared against the bounds the caller stated in
        # prose (ADR-187); ``max_loops_kwargs`` deliberately cannot, because its
        # whole job is to stay empty so start_autoresearch owns its own default.
        "effective_bounds": {
            "max_loops": max_loops_kwargs.get("max_loops", DEFAULT_MAX_LOOPS),
            "target_accepted_count": target_accepted_count,
        },
    }


def _ml_launch_bounds_from_spec(
    spec: Mapping[str, Any], *, overrides: Optional[Mapping[str, Any]] = None
) -> dict[str, int]:
    """Resolve ML launch bounds from a resolved draft spec.

    ``max_days_per_experiment`` is optional on the interview draft surface. When
    present on either the seeded spec or the confirm-time ``launch_spec``
    override, carry it through to the ML campaign launch route. Omitting it means
    UNBOUNDED, not a 30-day default -- see the ML launch route, "None/omitted
    means UNBOUNDED ... not a silent 30-day default". An earlier version of this
    docstring claimed a default of 30; it was wrong.
    """
    overrides = overrides or {}
    raw_max_days = overrides.get("max_days_per_experiment", spec.get("max_days_per_experiment"))
    if raw_max_days is None:
        return {}
    return {"max_days_per_experiment": int(raw_max_days)}


# ---------------------------------------------------------------------------
# Envelope helpers (§10)
# ---------------------------------------------------------------------------


def _ok(data: dict[str, Any]) -> str:
    return json.dumps({"ok": True, "schema_version": SCHEMA_VERSION, "data": data})


def _err(
    code: str,
    message: str,
    *,
    retryable: bool = False,
    blockers: Optional[list[dict[str, Any]]] = None,
) -> str:
    return json.dumps(
        {
            "ok": False,
            "schema_version": SCHEMA_VERSION,
            "error": {
                "code": code,
                "message": message,
                "retryable": retryable,
                "blockers": blockers or [],
            },
        }
    )


def _next_action(tool: str, args_template: dict[str, Any], when: str) -> dict[str, Any]:
    return {"tool": tool, "args_template": args_template, "when": when}


# ---------------------------------------------------------------------------
# Shared plumbing
# ---------------------------------------------------------------------------


def _job_store() -> Any:
    """Return the process job-store singleton (tests inject a fake here)."""
    from rivus.server import _get_job_store

    return _get_job_store()


def _draft_store() -> CampaignDraftStore:
    return CampaignDraftStore(_job_store())


def _require_user() -> Optional[str]:
    user_id = _session_user_id()
    return user_id or None


def _parse_kind(kind: str) -> Optional[CampaignKind]:
    try:
        return CampaignKind(str(kind).strip().lower())
    except ValueError:
        return None


def _draft_error_envelope(exc: DraftError) -> str:
    # DraftError.code strings are equal to the canonical ErrorCode members;
    # normalise through the enum so an unknown code fails loudly rather than
    # silently shipping a non-canonical string.
    code = ErrorCode(exc.code).value
    retryable = code in {ErrorCode.WORKER_UNAVAILABLE.value}
    return _err(code, exc.message, retryable=retryable)


# ---------------------------------------------------------------------------
# start_research_campaign
# ---------------------------------------------------------------------------


def start_research_campaign(
    kind: str,
    worldview_id: str,
    launch_spec: Optional[dict[str, Any]] = None,
    campaign_id: Optional[str] = None,
    confirmed: bool = False,
    brief_token: Optional[str] = None,
) -> str:
    """Launch or resume a cloud research campaign; interview-capable (§6).

    State machine (two sentences, §15.2): a bare call mints or resumes an
    INTERVIEW draft and returns its open questions; once every required question
    is answered via answer_interview the draft is READY_FOR_CONFIRMATION with a
    brief and brief_token, and calling again with confirmed=true plus that token
    moves it QUEUED -> RUNNING on the cloud agent worker.

    ``kind`` is ``alpha``, ``ml``, or ``strategy`` — all three share the same
    interview -> brief/confirm -> QUEUED -> RUNNING draft machinery; strategy
    dispatches to the dag_strategy build pipeline.
    """
    user_id = _require_user()
    if not user_id:
        return _err(ErrorCode.AUTH_REQUIRED.value, "Authenticated session user is required")

    campaign_kind = _parse_kind(kind)
    if campaign_kind is None:
        return _err(
            ErrorCode.INVALID_SPEC.value,
            f"kind must be 'alpha', 'ml', or 'strategy' (got {kind!r})",
        )

    resolved_wv = _resolve_worldview_name_to_id(str(worldview_id).strip() or None)
    if not resolved_wv:
        return _err(ErrorCode.INVALID_SPEC.value, "worldview_id is required")

    drafts = _draft_store()

    # Resume an explicit draft, or mint/resume the (user, kind, worldview) one.
    if campaign_id and not _CAMPAIGN_ID_RE.fullmatch(campaign_id):
        return _err(ErrorCode.INVALID_SPEC.value, "invalid campaign_id")
    try:
        if campaign_id:
            draft = drafts.get_draft(campaign_id)
            if draft is None:
                return _err(ErrorCode.NOT_FOUND.value, f"No campaign draft {campaign_id!r}")
            if draft.user_id != user_id:
                return _err(
                    ErrorCode.OWNERSHIP_MISMATCH.value,
                    "This campaign draft belongs to another user",
                )
            time_axis = _resolve_time_axis_for_interview(draft.worldview_id, user_id)
        else:
            time_axis = _resolve_time_axis_for_interview(resolved_wv, user_id)
            draft = drafts.start_or_resume(
                user_id=user_id,
                kind=campaign_kind,
                worldview_id=resolved_wv,
                time_axis=time_axis,
                launch_spec=launch_spec,
            )
    except DraftError as exc:
        return _draft_error_envelope(exc)

    # A frozen (already-launched) draft — reached either by resuming a launched
    # draft id, or when start_or_resume returned a slot a concurrent session
    # launched (finding #6) — resolves to the launched campaign's REAL state
    # (AC1), never a duplicate launch or a confusing empty interview.
    if draft.launched_campaign_id is not None:
        resolved = _resolved_launch_envelope(draft, draft.launched_campaign_id)
        if resolved is not None:
            return resolved
        # Dangling marker pointing at a vanished row — fall through and treat
        # this draft as unlaunched (its own state governs below).
    elif draft.state is DraftState.QUEUED and not confirmed:
        # QUEUED with no launched_campaign_id means a previous confirmed call's
        # dispatch crashed after confirm() persisted QUEUED (AC2, Option B —
        # see docstring on _launch_confirmed_campaign). A bare (non-confirmed)
        # resume must render the truth (QUEUED, not RUNNING with a fabricated
        # draft- id, not INTERVIEW) and tell the caller to retry with the same
        # brief_token. A confirmed=true retry, in contrast, falls through to
        # the confirmation path below — confirm() treats QUEUED-without-marker
        # as an idempotent no-op back to the same draft, so
        # _launch_confirmed_campaign actually re-attempts dispatch.
        return _queued_unlaunched_envelope(draft)

    # Confirmation path — launch.
    if confirmed:
        # A confirm on a genuinely-incomplete draft (e.g. confirmed=true as the
        # literal first call) must route to the open questions, NOT a fabricated
        # empty brief (finding #3). Branch on the real state exactly like the
        # not-confirmed path does before attempting to confirm.
        if draft.state is DraftState.INTERVIEW:
            return _interview_envelope(draft, time_axis)
        try:
            # Validate BEFORE drafts.confirm(...): an invalid bound on this call
            # must fail loudly with INVALID_SPEC before the draft transitions to
            # QUEUED, rather than after. These overrides come from the CALL-LEVEL
            # launch_spec (which may be passed together with campaign_id on a
            # confirm call) and are applied directly at launch — never merged
            # into draft.spec, so they cannot shift spec_hash()/brief_token
            # validity (Defect A fix).
            launch_bound_overrides = resolve_launch_bound_overrides(campaign_kind, launch_spec)
            queued = drafts.confirm(draft.campaign_id, brief_token or "", time_axis)
        except DraftError as exc:
            if exc.code == ErrorCode.USER_CONFIRMATION_REQUIRED.value:
                # Either a stale/missing token on a still-READY draft (relay the
                # current brief), or the time_axis_ack went stale and confirm()
                # just reopened the interview — re-read to see which actually
                # happened rather than trusting the pre-confirm() local `draft`.
                current = drafts.get_draft(draft.campaign_id) or draft
                if current.state is DraftState.READY_FOR_CONFIRMATION:
                    return _confirmation_required_envelope(current)
                return _interview_envelope(current, time_axis)
            return _draft_error_envelope(exc)
        return _launch_confirmed_campaign(queued, launch_bound_overrides=launch_bound_overrides)

    # Not confirmed. If complete → return brief. Otherwise → interview. A draft
    # persisted as READY_FOR_CONFIRMATION can still be stale here if the
    # worldview's time axis changed since time_axis_ack was answered — re-check
    # is_complete(time_axis) rather than trusting the persisted state alone.
    if draft.state is DraftState.READY_FOR_CONFIRMATION and draft.is_complete(time_axis):
        return _confirmation_required_envelope(draft)
    return _interview_envelope(draft, time_axis)


def _interview_envelope(draft: CampaignDraft, time_axis: Mapping[str, Any]) -> str:
    questions = [q.to_payload() for q in draft.required_questions(time_axis)]
    open_ids = list(draft.open_question_ids(time_axis))
    worldview_context = _worldview_launch_context(draft.worldview_id, draft.user_id)
    return _ok(
        {
            "campaign_id": draft.campaign_id,
            "kind": draft.kind.value,
            "worldview_id": draft.worldview_id,
            "worldview_launch_context": worldview_context,
            "worldview_time_axis": worldview_context["time_axis"],
            "agent_guidance": worldview_context["agent_guidance"],
            "state": CampaignState.INTERVIEW.value,
            "status": "needs_interview",
            "needs_interview": True,
            "questions": questions,
            "open_question_ids": open_ids,
            "blockers": [
                {
                    "code": ErrorCode.NEEDS_INTERVIEW.value,
                    "message": "Ask the user each open question, then submit answers.",
                    "resolve_with": "answer_interview",
                }
            ],
            "poll_after_seconds": None,
            "next_actions": [
                _next_action(
                    "answer_interview",
                    {
                        "campaign_id": draft.campaign_id,
                        "answers": [q["example_answer"] for q in questions],
                    },
                    "after asking the user each open question",
                )
            ],
        }
    )


def _confirmation_required_envelope(draft: CampaignDraft) -> str:
    brief = draft.compile_brief()
    worldview_context = _worldview_launch_context(draft.worldview_id, draft.user_id)
    brief["worldview_launch_context"] = worldview_context
    return _ok(
        {
            "campaign_id": draft.campaign_id,
            "kind": draft.kind.value,
            "worldview_id": draft.worldview_id,
            "worldview_launch_context": worldview_context,
            "worldview_time_axis": worldview_context["time_axis"],
            "agent_guidance": worldview_context["agent_guidance"],
            "state": CampaignState.READY_FOR_CONFIRMATION.value,
            "status": "ready_for_confirmation",
            "brief": brief,
            "brief_token": draft.brief_token,
            "blockers": [
                {
                    "code": ErrorCode.USER_CONFIRMATION_REQUIRED.value,
                    "message": "Relay the brief to the user; confirm with the brief_token.",
                    "resolve_with": "start_research_campaign",
                }
            ],
            "poll_after_seconds": None,
            "next_actions": [
                _next_action(
                    "start_research_campaign",
                    {
                        "kind": draft.kind.value,
                        "worldview_id": draft.worldview_id,
                        "campaign_id": draft.campaign_id,
                        "confirmed": True,
                        "brief_token": draft.brief_token,
                    },
                    "after the user agrees to the brief",
                )
            ],
        }
    )


def _launch_confirmed_campaign(
    draft: CampaignDraft, *, launch_bound_overrides: Optional[Mapping[str, int]] = None
) -> str:
    """Delegate to the existing launch path for the draft's kind.

    Idempotency (§15.4): if this draft already recorded a launched campaign id,
    return the running campaign instead of launching a second time.

    The launched-marker read below is a cheap pre-check, NOT the race guard —
    the check-then-act window between it and the launch spans the ENTIRE
    external launch call (``start_autoresearch`` dispatch for alpha; up to the
    180s HTTP timeout for ML), so two ``confirmed=true`` retries can both pass
    this pre-check. The actual guard is the atomic
    ``RivusJobStore.cas_set_launched_campaign_id`` CAS below (RV-jobstore-
    conditional-create-d533 AC2): only the first caller to reach the CAS
    persists the marker; a losing concurrent caller resolves to the winner's
    launched id instead of writing a second marker.

    Multiple concurrent campaigns for the same (user, kind, worldview) are
    permitted by design — there is no cap and no cross-campaign guard here.

    ``launch_bound_overrides``: already-validated ``max_loops``/
    ``target_accepted_count`` bounds from a confirm-time ``launch_spec``
    (passed together with ``campaign_id`` on the same call). These take
    priority over any bounds already seeded on ``draft.spec`` and are applied
    only at this dispatch site — never written back into ``draft.spec`` — so
    they cannot shift ``spec_hash()``/invalidate the caller's ``brief_token``.
    """
    store = _job_store()
    meta = store.get_autoresearch_meta(draft.campaign_id) or {}
    launched_id = meta.get("launched_campaign_id")
    if launched_id:
        # AC1: resolve the marker's REAL current state before trusting it —
        # a marker pointing at a since-FAILED campaign must not render RUNNING.
        resolved = _resolved_launch_envelope(draft, str(launched_id))
        if resolved is not None:
            return resolved
        # Dangling marker (row vanished) — fall through and attempt a fresh
        # launch rather than blocking forever on a marker to nothing.

    # AC2 (Option B — see spec/plan RV-launch-state-machine-cd36): the dispatch
    # calls below are the sole sanctioned try/except site here (non-deterministic
    # external I/O — cloud-agent-worker dispatch / ML HTTP launch / strategy
    # build). If dispatch raises, ``confirm()`` already persisted this draft as
    # QUEUED with no launched_campaign_id; rather than rolling the draft back to
    # READY_FOR_CONFIRMATION (which would reopen brief_token/is_complete
    # invariants for no benefit), we leave it QUEUED and treat
    # QUEUED-without-marker as relaunchable: confirm() already no-ops back to
    # returning the same QUEUED draft on the next confirmed=true call (idempotent
    # retry path, tested by test_reconfirm_same_spec_returns_same_campaign), so
    # the very next confirmed call re-enters this function and retries dispatch
    # for real. This reuses that existing idempotent-QUEUED-retry path instead of
    # adding a second recovery mechanism.
    spec = draft.resolved_spec()
    # Honor explicit launch bounds when the launch_spec carried them (validated to
    # positive ints at draft seed time — see campaign_drafts._validate_launch_bound
    # — or at confirm time via `launch_bound_overrides`, which takes priority over
    # `spec` without ever being written into it). Absent bounds fall back to the
    # documented launch-surface defaults rather than being applied silently:
    # max_loops defaults inside start_autoresearch, target_accepted_count defaults
    # to the constant above.
    #
    # Resolved and divergence-checked OUTSIDE the try below on purpose: that
    # handler maps everything to WORKER_UNAVAILABLE/retryable, which is the wrong
    # shape for a caller-supplied-spec error — retrying an unchanged spec would
    # fail identically forever.
    alpha_launch_bounds: dict[str, Any] = {}
    effective_bounds: dict[str, int | None] = {}
    if draft.kind is CampaignKind.ALPHA:
        alpha_launch_bounds = _alpha_launch_bounds_from_spec(spec, overrides=launch_bound_overrides)
        effective_bounds = alpha_launch_bounds["effective_bounds"]
    elif draft.kind is CampaignKind.ML:
        # ML's only pass-through bound. Omitted means UNBOUNDED (see the ML launch
        # route: "None/omitted means UNBOUNDED ... not a silent 30-day default"),
        # so the key is always present and None carries that meaning -- a number
        # stated in prose still diverges from "no bound at all".
        # ``target_loops`` is deliberately NOT checked: it is a real interview
        # question, so it already arrives structurally and cannot be dropped.
        effective_bounds = {
            "max_days_per_experiment": _ml_launch_bounds_from_spec(
                spec, overrides=launch_bound_overrides
            ).get("max_days_per_experiment")
        }
    if effective_bounds:
        try:
            raise_on_stated_bound_divergence(draft.kind, spec, effective_bounds)
        except DraftError as exc:
            logger.warning(
                "campaign_launch_stated_bound_divergence",
                extra={
                    "campaign_id": draft.campaign_id,
                    "kind": draft.kind.value,
                    "error": str(exc),
                },
            )
            return _draft_error_envelope(exc)
    try:
        if draft.kind is CampaignKind.ALPHA:
            from rivus.mcp.tools_research import start_autoresearch

            raw = start_autoresearch(
                worldview_id=draft.worldview_id,
                runner="cloud_agent_worker",
                target_accepted_count=alpha_launch_bounds["target_accepted_count"],
                description=spec.get("goal") or spec.get("description"),
                launch_spec={
                    "goal": spec.get("goal"),
                    "research_direction": spec.get("research_direction"),
                    "criteria": spec.get("criteria"),
                },
                **alpha_launch_bounds["max_loops_kwargs"],
            )
            launched = _extract_launched_id(raw, key="job_id")
            detail = raw
        elif draft.kind is CampaignKind.STRATEGY:
            launched, detail = _launch_strategy_campaign(draft, spec)
        else:  # ML
            launched, detail = _launch_ml_campaign(
                draft, spec, launch_bound_overrides=launch_bound_overrides
            )
    except Exception as exc:
        store.update_autoresearch_meta(draft.campaign_id, {LAUNCH_ERROR_FIELD: str(exc)})
        logger.error(
            "campaign_launch_dispatch_failed",
            extra={"campaign_id": draft.campaign_id, "kind": draft.kind.value, "error": str(exc)},
        )
        return _err(
            ErrorCode.WORKER_UNAVAILABLE.value,
            f"Launch failed: {exc}",
            retryable=True,
        )

    if launched is None:
        return _err(
            ErrorCode.WORKER_UNAVAILABLE.value,
            f"Launch did not return a campaign id: {detail}",
            retryable=True,
        )

    from rivus.job_store import AutoresearchMetaConflict

    try:
        store.cas_set_launched_campaign_id(draft.campaign_id, launched)
    except AutoresearchMetaConflict:
        # AutoresearchMetaConflict here is a control-flow signal from a store
        # CAS reporting a genuine concurrent-write outcome (a second
        # confirmed=true retry won the marker first) — not an indeterminate
        # I/O failure — so catching it is acceptable, the same way callers of
        # engine_lease's LeaseConflict branch on lost-CAS ownership rather than
        # treating it as an error to retry into. Resolve to the winner's
        # launched id instead of overwriting the marker with ours.
        winner_meta = store.get_autoresearch_meta(draft.campaign_id) or {}
        winner = winner_meta.get("launched_campaign_id")
        if not winner:
            # A conflict means a winner already persisted the marker, so the
            # re-read MUST surface a real launched id. A falsy value here is an
            # impossible state — fail loudly rather than coerce ``None`` into the
            # literal string "None" and return a fabricated campaign id. Mirrors
            # the analogous "impossible existing row" guard in campaign_drafts.
            raise RuntimeError(
                f"cas_set_launched_campaign_id raised AutoresearchMetaConflict for "
                f"{draft.campaign_id!r} but re-read launched_campaign_id is {winner!r}"
            )
        return _running_after_launch_envelope(draft, str(winner))
    return _running_after_launch_envelope(draft, launched)


def _launch_ml_campaign(
    draft: CampaignDraft,
    spec: Mapping[str, Any],
    *,
    launch_bound_overrides: Optional[Mapping[str, int]] = None,
) -> tuple[Optional[str], str]:
    """Delegate ML launch to the internal ML campaign route.

    Returns ``(launched_campaign_id | None, detail)``. Reuses the same internal
    HTTP bridge ``start_autoresearch`` uses so ML and alpha share one launch
    transport; the registered route is ``POST /api/research/ml-campaign``
    (hyphenated) behind ``launch_ml_campaign``.
    """
    import httpx

    from rivus.mcp.tools_research import (
        _internal_api_auth_headers,
        _mcp_http_post,
        _shim,
    )

    base = _shim().get_internal_api_url()
    if not base:
        return None, "internal API unavailable"
    # target_loops was validated to an int in [1,100] at interview time; parse
    # strictly here with no silent default (finding #10).
    target_loops = int(str(spec["target_loops"]).strip())
    ml_launch_bounds = _ml_launch_bounds_from_spec(spec, overrides=launch_bound_overrides)
    # try/except is the sanctioned case: this is a non-deterministic network call
    # (CLAUDE.md), matching the convention in tools_research.py (finding #12).
    try:
        resp = _mcp_http_post(
            f"{base}/api/research/ml-campaign",
            json={
                "worldview_id": draft.worldview_id,
                "target_loops": target_loops,
                "description": spec.get("description"),
                **ml_launch_bounds,
            },
            headers=_internal_api_auth_headers(),
            timeout=180.0,
        )
    except httpx.HTTPError as exc:
        logger.warning("ml_campaign_launch_transport_error", extra={"error": str(exc)})
        return None, f"transport error: {exc}"
    if resp.status_code >= 400:
        logger.warning(
            "ml_campaign_launch_failed",
            extra={"status": resp.status_code, "body": resp.text[:300]},
        )
        return None, f"ML campaign API {resp.status_code}: {resp.text[:200]}"
    try:
        payload = resp.json()
    except ValueError:
        return None, "ML campaign API returned non-JSON response"
    launched = payload.get("campaign_id") or payload.get("job_id")
    return (str(launched) if launched else None), "ml campaign launched"


def _launch_strategy_campaign(
    draft: CampaignDraft, spec: Mapping[str, Any]
) -> tuple[Optional[str], str]:
    """Delegate strategy launch to the internal strategy-campaign route.

    Returns ``(launched_campaign_id | None, detail)``. Reuses the same internal
    HTTP bridge the ML launch uses so all three campaign kinds share one launch
    transport; the registered route is ``POST /api/research/strategy-campaign``
    behind ``launch_strategy_campaign``. ``spec`` is the resolved StrategySpec
    dict, forwarded verbatim as ``launch_spec`` so dag_strategy validates it
    through the Pydantic boundary on the agent worker.
    """
    import httpx

    from rivus.mcp.tools_research import (
        _internal_api_auth_headers,
        _mcp_http_post,
        _shim,
    )

    base = _shim().get_internal_api_url()
    if not base:
        return None, "internal API unavailable"
    # try/except is the sanctioned case: this is a non-deterministic network call
    # (CLAUDE.md), matching the ML launch convention above.
    try:
        resp = _mcp_http_post(
            f"{base}/api/research/strategy-campaign",
            json={
                "worldview_id": draft.worldview_id,
                "launch_spec": dict(spec),
                "objective": spec.get("objective"),
            },
            headers=_internal_api_auth_headers(),
            timeout=180.0,
        )
    except httpx.HTTPError as exc:
        logger.warning("strategy_campaign_launch_transport_error", extra={"error": str(exc)})
        return None, f"transport error: {exc}"
    if resp.status_code >= 400:
        logger.warning(
            "strategy_campaign_launch_failed",
            extra={"status": resp.status_code, "body": resp.text[:300]},
        )
        return None, f"strategy campaign API {resp.status_code}: {resp.text[:200]}"
    try:
        payload = resp.json()
    except ValueError:
        return None, "strategy campaign API returned non-JSON response"
    launched = payload.get("campaign_id") or payload.get("job_id")
    return (str(launched) if launched else None), "strategy campaign launched"


def _extract_launched_id(raw: str, *, key: str) -> Optional[str]:
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if payload.get("ok") is False:
        return None
    data = payload.get("data")
    value = data.get(key) if isinstance(data, dict) else None
    return str(value) if value else None


def _running_after_launch_envelope(draft: CampaignDraft, launched_id: str) -> str:
    worldview_context = _worldview_launch_context(draft.worldview_id, draft.user_id)
    return _ok(
        {
            "campaign_id": launched_id,
            "draft_id": draft.campaign_id,
            "kind": draft.kind.value,
            "worldview_id": draft.worldview_id,
            "worldview_launch_context": worldview_context,
            "worldview_time_axis": worldview_context["time_axis"],
            "agent_guidance": worldview_context["agent_guidance"],
            "state": CampaignState.RUNNING.value,
            "status": "running",
            "blockers": [],
            "next_actions": [
                _next_action(
                    "get_research_campaign",
                    {"campaign_id": launched_id},
                    "poll for progress",
                )
            ],
        }
    )


def _campaign_error_blockers(meta: Mapping[str, Any], state: CampaignState) -> list[dict[str, Any]]:
    """Render stored failure detail as a blockers list (AC3).

    Only ``FAILED`` campaigns carry meaningful failure detail; any other state
    has nothing to report, so the blockers list stays empty rather than
    inventing one. Reused by both ``get_research_campaign`` (AC3) and
    ``_resolved_launch_envelope``'s terminal-state branch (AC1).
    """
    if state is not CampaignState.FAILED:
        return []
    error = meta.get(CAMPAIGN_ERROR_FIELD)
    failed_stage = meta.get(CAMPAIGN_FAILED_STAGE_FIELD)
    status_detail = meta.get(CAMPAIGN_STATUS_DETAIL_FIELD)
    if error is None and failed_stage is None and status_detail is None:
        return []
    blocker: dict[str, Any] = {
        # Deliberate reuse of the existing enum member rather than adding a
        # dedicated "campaign failed" code: ErrorCode is the CI-guarded
        # contract surface, and GATE_FAILED is its closest terminal-failure
        # semantic. The blocker's message/failed_stage carry the specifics.
        "code": ErrorCode.GATE_FAILED.value,
        "message": str(error or status_detail or "Campaign failed"),
    }
    if failed_stage is not None:
        blocker["failed_stage"] = str(failed_stage)
    if status_detail is not None:
        blocker["status_detail"] = str(status_detail)
    return [blocker]


def _resolved_launch_envelope(draft: CampaignDraft, launched_id: str) -> Optional[str]:
    """Render the launched campaign's real, freshly-read state (AC1).

    ``_running_after_launch_envelope`` used to be called directly by every
    caller holding a ``launched_campaign_id`` marker, rendering RUNNING
    unconditionally even when the referenced campaign had since reached a
    terminal state (staging incident 2026-07-04: a dead FAILED campaign kept
    blocking new launches because the marker alone was trusted). This helper
    re-reads ``get_autoresearch_meta`` fresh before deciding what to render:

    * meta missing entirely → returns ``None`` (a dangling marker pointing at
      a vanished row must not block forever; caller proceeds as unlaunched).
    * RUNNING/QUEUED → unchanged RUNNING envelope (now verified fresh).
    * COMPLETED/FAILED/STOPPED → the actual terminal state, with real
      blockers from ``_campaign_error_blockers`` instead of a phantom
      "running" status.
    """
    store = _job_store()
    meta = store.get_autoresearch_meta(launched_id)
    if not meta:
        return None
    state = _derive_campaign_state(meta)
    if state in {CampaignState.RUNNING, CampaignState.QUEUED}:
        return _running_after_launch_envelope(draft, launched_id)

    worldview_context = _worldview_launch_context(draft.worldview_id, draft.user_id)
    return _ok(
        {
            "campaign_id": launched_id,
            "draft_id": draft.campaign_id,
            "kind": draft.kind.value,
            "worldview_id": draft.worldview_id,
            "worldview_launch_context": worldview_context,
            "worldview_time_axis": worldview_context["time_axis"],
            "agent_guidance": worldview_context["agent_guidance"],
            "state": state.value,
            "status": meta.get("status"),
            "blockers": _campaign_error_blockers(meta, state),
            "poll_after_seconds": None,
            "next_actions": [],
        }
    )


def _queued_unlaunched_envelope(draft: CampaignDraft) -> str:
    """Render a QUEUED draft whose launch dispatch crashed (AC2).

    ``confirm()`` already persisted ``state=QUEUED`` before
    ``_launch_confirmed_campaign`` dispatches; if that dispatch raises, the
    draft has no ``launched_campaign_id`` and must never be rendered as
    RUNNING (fabricating a live campaign under the ``draft-`` id) or as
    INTERVIEW (losing the fact that it's already confirmed). This is the
    honest third rendering: real state QUEUED, a blocker naming the stored
    dispatch failure (if any), and a next_action that retries the exact same
    confirmed call — no new brief/token round trip needed.
    """
    worldview_context = _worldview_launch_context(draft.worldview_id, draft.user_id)
    message = draft.launch_error or "Launch did not complete; retry with the same brief_token"
    return _ok(
        {
            "campaign_id": draft.campaign_id,
            "kind": draft.kind.value,
            "worldview_id": draft.worldview_id,
            "worldview_launch_context": worldview_context,
            "worldview_time_axis": worldview_context["time_axis"],
            "agent_guidance": worldview_context["agent_guidance"],
            "state": DraftState.QUEUED.value,
            "status": "queued_launch_failed",
            "blockers": [
                {
                    "code": ErrorCode.WORKER_UNAVAILABLE.value,
                    "message": message,
                    "resolve_with": "start_research_campaign",
                }
            ],
            "poll_after_seconds": None,
            "next_actions": [
                _next_action(
                    "start_research_campaign",
                    {
                        "kind": draft.kind.value,
                        "worldview_id": draft.worldview_id,
                        "campaign_id": draft.campaign_id,
                        "confirmed": True,
                        "brief_token": draft.brief_token,
                    },
                    "to retry the launch",
                )
            ],
        }
    )


# ---------------------------------------------------------------------------
# answer_interview
# ---------------------------------------------------------------------------


def answer_interview(campaign_id: str, answers: list[dict[str, Any]]) -> str:
    """Submit interview answers on a draft (§6.1).

    ``answers`` is a list of ``{question_id, answer, provenance, user_quote?}``.
    ``provenance`` is one of USER_VERBATIM (quote required), USER_CONFIRMED,
    AGENT_INFERRED; AGENT_INFERRED is rejected for capital/risk questions.
    Returns the brief + brief_token once all required questions are answered.
    """
    user_id = _require_user()
    if not user_id:
        return _err(ErrorCode.AUTH_REQUIRED.value, "Authenticated session user is required")
    if not campaign_id or not _CAMPAIGN_ID_RE.fullmatch(campaign_id):
        return _err(ErrorCode.INVALID_SPEC.value, "invalid campaign_id")
    if not isinstance(answers, list) or not answers:
        return _err(ErrorCode.INVALID_SPEC.value, "answers must be a non-empty list")

    drafts = _draft_store()
    draft = drafts.get_draft(campaign_id)
    if draft is None:
        return _err(ErrorCode.NOT_FOUND.value, f"No campaign draft {campaign_id!r}")
    if draft.user_id != user_id:
        return _err(
            ErrorCode.OWNERSHIP_MISMATCH.value,
            "This campaign draft belongs to another user",
        )

    parsed: list[InterviewAnswer] = []
    for entry in answers:
        if not isinstance(entry, dict):
            return _err(ErrorCode.INVALID_SPEC.value, "each answer must be an object")
        missing = [k for k in ("question_id", "answer", "provenance") if k not in entry]
        if missing:
            return _err(
                ErrorCode.INVALID_SPEC.value,
                f"answer missing required field(s): {', '.join(missing)}",
            )
        try:
            provenance = ProvenanceKind(str(entry["provenance"]))
        except ValueError:
            return _err(
                ErrorCode.INVALID_SPEC.value,
                "provenance must be USER_VERBATIM, USER_CONFIRMED, or AGENT_INFERRED",
            )
        parsed.append(
            InterviewAnswer(
                question_id=str(entry["question_id"]),
                answer=str(entry["answer"]),
                provenance=provenance,
                user_quote=(
                    str(entry["user_quote"]) if entry.get("user_quote") is not None else None
                ),
            )
        )

    try:
        time_axis = _resolve_time_axis_for_interview(draft.worldview_id, user_id)
        updated = drafts.answer(campaign_id, parsed, time_axis)
    except DraftError as exc:
        return _draft_error_envelope(exc)

    if updated.state is DraftState.READY_FOR_CONFIRMATION:
        return _confirmation_required_envelope(updated)
    return _interview_envelope(updated, time_axis)


# ---------------------------------------------------------------------------
# get_research_campaign
# ---------------------------------------------------------------------------


def _campaign_compute_health_block(campaign_id: str, meta: dict[str, Any]) -> dict[str, Any] | None:
    """The campaign's compute-health rollup, or ``None`` if it can't be read.

    Surfaced on EVERY state, running included. A campaign burning its vendor
    quota mid-flight is exactly when this signal is worth having; a
    terminal-only surface can only explain the damage afterwards, which is the
    failure this rollup exists to prevent (RV-campaign-compute-health-rollup-4e2a).

    COST, accepted deliberately: the detail read model's ACTIVE cache lane is
    ~2s (``_CAMPAIGN_DETAIL_ACTIVE_CACHE_TTL``), so polling a RUNNING campaign
    rebuilds it on most calls, and that build is not read-only -- it runs the
    child-compute and terminal reconcilers plus the alpha-pool writeback. The
    neighbouring ledger-verdict enrichment restricts itself to terminal
    campaigns for exactly this reason; this one deliberately does not. If poll
    load ever becomes a problem the fix is a durable counter maintained on the
    write path, NOT dropping the signal back to terminal-only.

    Since ADR-200 the ledger rows' ``verdict`` alone does carry the
    never-dispatched distinction, so the historical reason this could not fold
    from them (they lack ``job_id``/``execution``, which the old paired identity
    predicate needed) no longer holds. Folding it is now viable and is the
    natural shape for the durable counter RV-campaign-health-durable-counter-6b3f
    tracks; it is deliberately not done here, which is a poll-cost change, not a
    correctness one.

    Best-effort and guarded, matching the ledger-verdict enrichment convention:
    a read-model failure degrades to an absent key, never a failed status poll.
    """
    # Function-scoped import: keep the routes/server layers off the MCP module
    # import path and guard against an import cycle (same rule as the
    # ledger-verdict enrichment below).
    from rivus.routes.research import _cached_campaign_detail_read_model

    try:
        detail = _cached_campaign_detail_read_model(campaign_id, dict(meta))
    except Exception as exc:  # noqa: BLE001 - a status poll must not depend on the read model.
        logger.debug(
            "campaign_compute_health_read_failed",
            extra={"campaign_id": campaign_id, "error": str(exc)},
        )
        return None
    health = detail.get("compute_health")
    return health if isinstance(health, dict) else None


def get_research_campaign(campaign_id: str) -> str:
    """Return campaign state, progress counters, and a summary-first loop ledger.

    State machine (§15.2): INTERVIEW/READY_FOR_CONFIRMATION are draft states
    read from the interview store; RUNNING/COMPLETED/FAILED/STOPPED are launched
    campaigns read from the autoresearch job store. The ledger returns the last
    10 loops plus a ledger_cursor for older loops so a long campaign never
    overflows a small client context.
    """
    if not campaign_id or not _CAMPAIGN_ID_RE.fullmatch(campaign_id):
        return _err(
            ErrorCode.INVALID_SPEC.value,
            "campaign_id must contain only letters, numbers, underscores, or hyphens",
        )
    user_id = _require_user()
    if not user_id:
        return _err(ErrorCode.AUTH_REQUIRED.value, "Authenticated session user is required")

    store = _job_store()

    # Draft (pre-launch) first.
    draft = _draft_store().get_draft(campaign_id)
    if draft is not None:
        if draft.user_id != user_id:
            return _err(ErrorCode.OWNERSHIP_MISMATCH.value, "Not your campaign")
        try:
            time_axis = _resolve_time_axis_for_interview(draft.worldview_id, user_id)
        except DraftError as exc:
            return _draft_error_envelope(exc)
        # A persisted READY_FOR_CONFIRMATION can still be stale if the
        # worldview's time axis changed since time_axis_ack was answered — a
        # status poll must surface that, not report a launchable brief.
        if draft.state is DraftState.READY_FOR_CONFIRMATION and draft.is_complete(time_axis):
            return _confirmation_required_envelope(draft)
        # AC2: QUEUED with no launched_campaign_id means a previous confirmed
        # call's dispatch crashed after confirm() persisted QUEUED. This must
        # render as QUEUED with a blocker (relaunchable), NOT fall through to
        # _interview_envelope, which would lie that the interview is still open.
        if draft.state is DraftState.QUEUED and draft.launched_campaign_id is None:
            return _queued_unlaunched_envelope(draft)
        return _interview_envelope(draft, time_axis)

    meta = store.get_autoresearch_meta(campaign_id)
    if not meta:
        return _err(ErrorCode.NOT_FOUND.value, f"Campaign {campaign_id!r} not found")
    if meta.get("user_id") != user_id:
        return _err(ErrorCode.OWNERSHIP_MISMATCH.value, "Not your campaign")

    state = _derive_campaign_state(meta)
    counters = _progress_counters(store, campaign_id, meta)
    ledger, cursor, total = _loop_ledger(store, campaign_id, counters, meta)
    next_actions: list[dict[str, Any]] = []
    if state is CampaignState.RUNNING:
        next_actions.append(
            _next_action(
                "get_research_campaign",
                {"campaign_id": campaign_id},
                "poll for progress",
            )
        )
    elif state is CampaignState.SUSPENDED:
        resume_at = meta.get(CAMPAIGN_RESUME_AT_FIELD)
        next_actions.append(
            _next_action(
                "resume_campaign",
                {"campaign_id": campaign_id},
                (
                    f"suspended until {resume_at} (LLM daily-quota); resumes "
                    "automatically, or call resume_campaign to force it now"
                    if resume_at
                    else "suspended on LLM daily-quota; resumes automatically after reset"
                ),
            )
        )

    worldview_id = str(meta.get("worldview_id") or "")
    worldview_context = _worldview_launch_context(worldview_id, user_id) if worldview_id else None
    payload: dict[str, Any] = {
        "campaign_id": campaign_id,
        "kind": str(meta.get("mode") or meta.get("kind") or ""),
        "worldview_id": meta.get("worldview_id"),
        "state": state.value,
        "status": meta.get("status"),
        "progress": counters,
        "loop_ledger": ledger,
        "ledger_cursor": cursor,
        "ledger_total": total,
        "blockers": _campaign_error_blockers(meta, state),
        "next_actions": next_actions,
    }
    health = _campaign_compute_health_block(campaign_id, meta)
    if health is not None:
        payload["compute_health"] = health
    if meta.get(CAMPAIGN_ERROR_FIELD) is not None:
        payload["error"] = meta[CAMPAIGN_ERROR_FIELD]
    if meta.get(CAMPAIGN_FAILED_STAGE_FIELD) is not None:
        payload["failed_stage"] = meta[CAMPAIGN_FAILED_STAGE_FIELD]
    if meta.get(CAMPAIGN_RESUME_AT_FIELD) is not None:
        payload["resume_at"] = meta[CAMPAIGN_RESUME_AT_FIELD]
    if meta.get(CAMPAIGN_SUSPENSION_REASON_FIELD) is not None:
        payload["suspension_reason"] = meta[CAMPAIGN_SUSPENSION_REASON_FIELD]
    status_detail = _effective_status_detail(meta, ledger)
    if status_detail is not None:
        payload["status_detail"] = status_detail
    if worldview_context is not None:
        payload["worldview_launch_context"] = worldview_context
        payload["worldview_time_axis"] = worldview_context["time_axis"]
        payload["agent_guidance"] = worldview_context["agent_guidance"]
    return _ok(payload)


def get_campaign_logs(campaign_name: str, offset: int = 0, limit: int = 100) -> str:
    """Poll incremental activity-log events for one research campaign since ``offset``.

    Returns ``{entries, next_offset, done}``. ``offset`` threads through as
    ``since_seq`` on the underlying event store (``RivusJobStore
    .get_autoresearch_events``) -- a real, monotonic per-event cursor, not
    the fixed last-30-line window ``derive_agent_campaign_activity_logs``
    uses elsewhere. ``campaign_name`` is the same identifier
    ``get_research_campaign`` calls ``campaign_id``. ``done`` reflects the
    campaign's terminal ``CampaignState`` (COMPLETED/FAILED/STOPPED);
    SUSPENDED is not terminal (auto-resumes). Call again with
    ``offset=next_offset`` from the previous response; stop once ``done``
    is true.
    """
    if not campaign_name or not _CAMPAIGN_ID_RE.fullmatch(campaign_name):
        return _err(
            ErrorCode.INVALID_SPEC.value,
            "campaign_name must contain only letters, numbers, underscores, or hyphens",
        )
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        return _err(ErrorCode.INVALID_SPEC.value, "offset must be a non-negative integer")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > 500:
        return _err(ErrorCode.INVALID_SPEC.value, "limit must be an integer between 1 and 500")

    user_id = _require_user()
    if not user_id:
        return _err(ErrorCode.AUTH_REQUIRED.value, "Authenticated session user is required")

    store = _job_store()
    meta = store.get_autoresearch_meta(campaign_name)
    if not meta:
        return _err(ErrorCode.NOT_FOUND.value, f"Campaign {campaign_name!r} not found")
    if meta.get("user_id") != user_id:
        return _err(ErrorCode.OWNERSHIP_MISMATCH.value, "Not your campaign")

    def _redact_value(value: Any) -> Any:
        if isinstance(value, str):
            return redact_and_cap_log_tail(value, max_chars=1000)
        if isinstance(value, dict):
            return {k: _redact_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [_redact_value(v) for v in value]
        return value

    def _redact_entry(entry: dict[str, Any]) -> dict[str, Any]:
        return {k: _redact_value(v) for k, v in entry.items()}

    all_events = store.get_autoresearch_events(campaign_name, since_seq=offset)
    window = all_events[:limit]
    next_offset = offset + len(window)
    entries = [_redact_entry(e) for e in window if isinstance(e, dict)]

    state = _derive_campaign_state(meta)
    done = state in (CampaignState.COMPLETED, CampaignState.FAILED, CampaignState.STOPPED)

    return _ok({"entries": entries, "next_offset": next_offset, "done": done})


_LOOP_PROBE_CAP: Final[int] = 200  # sane ceiling when max_loops is unset
# rivus/server.py::_handle_proposals_event persists a *proposals* event with
# an empty list for any loop >= 2 (only loop 1 is invariant-checked, via
# _loop_proposals_persisted in rivus/agent/campaign.py). Tolerate a small run
# of such rows before concluding the campaign actually stopped there, so one
# genuinely-empty loop doesn't under-report loop_num for later real loops.
_LOOP_PROBE_GAP_TOLERANCE: Final[int] = 2


def _derive_loop_num(store: Any, campaign_id: str, meta: Mapping[str, Any]) -> int:
    """Derive the true current loop count from persisted per-loop proposal
    rows (the same store primitive ``_loop_ledger`` trusts), since
    ``rivus/agent/campaign.py`` never persists ``current_loop``/``loop_num``
    back onto the meta record — only the in-memory DAG state tracks it
    during a run.

    This runs on every ``get_research_campaign`` poll, so the read count is
    bounded by ``meta["max_loops"]`` (a launch-time parameter that is small
    in practice — existing campaigns run single/low-double-digit loop
    counts). Only a campaign with ``max_loops`` unset falls back to the
    ``_LOOP_PROBE_CAP`` ceiling; that combination is rare enough not to
    warrant caching or a terminal-only gate for this fix's scope.
    """
    max_loops = int(meta.get("max_loops") or 0)
    upper_bound = max_loops if max_loops > 0 else _LOOP_PROBE_CAP
    highest = 0
    consecutive_gaps = 0
    for loop_num in range(1, upper_bound + 1):
        data = store.get_autoresearch_loop_proposals(campaign_id, loop_num)
        if data is not None and not isinstance(data, dict):
            logger.warning(
                "malformed_loop_proposals_payload",
                extra={
                    "campaign_id": campaign_id,
                    "loop_num": loop_num,
                    "payload_type": type(data).__name__,
                },
            )
        proposals = data.get("proposals") if isinstance(data, dict) else None
        if isinstance(proposals, list) and proposals:
            highest = loop_num
            consecutive_gaps = 0
            continue
        consecutive_gaps += 1
        if consecutive_gaps > _LOOP_PROBE_GAP_TOLERANCE:
            break
    return highest


def _progress_counters(store: Any, campaign_id: str, meta: Mapping[str, Any]) -> dict[str, Any]:
    loop_num = _derive_loop_num(store, campaign_id, meta)
    accepted = meta.get("total_hypotheses_accepted")
    if accepted is None:
        accepted = meta.get("accepted_count") or 0
    # ``current_stage`` is a placeholder (finding #17): the DAG does not yet
    # write a live loop stage onto meta, so it serializes null until a writer is
    # wired. The per-loop ledger entries carry a derived stage in the meantime.
    return {
        "loop_num": int(loop_num),
        "max_loops": int(meta.get("max_loops") or 0),
        "accepted_count": int(accepted or 0),
        "target_accepted_count": int(meta.get("target_accepted_count") or 0),
        "current_stage": meta.get("current_stage"),
        # ADR-187: the most recent proposal write refused as a within-campaign
        # repeat, or null. Null means "no repeat has been refused", which is the
        # normal state — it is not a placeholder for an unwired writer.
        "last_repeat_rejection": meta.get(CAMPAIGN_REPEAT_REJECTION_FIELD),
    }


def _resolved_hypothesis_index(
    campaign_id: str, meta: Mapping[str, Any]
) -> dict[str, dict[str, Any]]:
    """Map ``alpha_id -> compact resolved detail`` for terminal campaign hypotheses.

    Reuses ``_cached_campaign_detail_read_model`` (rivus/routes/research.py),
    the same cached wrapper around ``_derive_agent_campaign_hypotheses`` every
    other caller of a campaign's resolved hypotheses goes through (the detail
    route, the ``/hypotheses`` route, alpha-pool admission sync) — so the
    ledger never duplicates the IS/OOS verdict enum/string logic, and repeated
    polls of the same terminal campaign hit the read model's "stable" TTL
    cache lane instead of redoing the full derivation (event stream read,
    per-loop proposal reads, possible alpha_id-migration write) on every call.
    This is scoped to terminal campaigns only: ``get_research_campaign`` is
    the primary tool for polling a still-RUNNING campaign, and gating on
    ``_is_terminal_status`` (the same check ``_derive_agent_campaign_hypotheses``
    itself uses internally for ``campaign_running``) keeps that hot polling
    path exactly as cheap as before this feature. Non-terminal campaigns
    return an empty index and every hypothesis's verdict falls back to the
    pre-existing ``prop.get("verdict")`` (null). The call is additionally
    guarded best-effort (matching research.py's own read-model enrichment
    convention, e.g. ~1363-1370): a derivation error degrades the ledger
    verdict to null rather than 500-ing the poll. Rows whose ``verdict`` is
    still ``PENDING`` (or whose ``alpha_id`` is falsy, e.g. ML rows) are
    skipped so those ledger verdicts stay null.
    """
    # Function-scoped imports: keep the routes/server layers off the MCP module
    # import path and guard against any future import cycle (R3).
    from rivus.routes.research import _cached_campaign_detail_read_model
    from rivus.server import _is_terminal_status

    resolved: dict[str, dict[str, Any]] = {}
    if not _is_terminal_status(meta.get("status")):
        return resolved
    try:
        detail = _cached_campaign_detail_read_model(campaign_id, dict(meta))
        rows = detail.get("hypotheses") or []
    except Exception as exc:  # noqa: BLE001 - best-effort read-model enrichment (Q1)
        logger.debug(
            "campaign_ledger_verdict_enrich_failed",
            extra={"campaign_id": campaign_id, "error": str(exc)},
        )
        return resolved
    for row in rows:
        if not isinstance(row, dict):
            continue
        alpha_id = row.get("alpha_id")
        verdict = row.get("verdict")
        if not alpha_id or not verdict or verdict == _PENDING_VERDICT:
            continue
        detail = {"verdict": str(verdict)}
        field_data_gaps = row.get("field_data_gaps")
        if isinstance(field_data_gaps, dict):
            detail["field_data_gaps"] = field_data_gaps
        resolved[str(alpha_id)] = detail
    return resolved


def _resolved_verdict_index(campaign_id: str, meta: Mapping[str, Any]) -> dict[str, str]:
    """Map ``alpha_id -> resolved verdict`` for compatibility with older callers."""
    return {
        alpha_id: str(detail["verdict"])
        for alpha_id, detail in _resolved_hypothesis_index(campaign_id, meta).items()
        if detail.get("verdict")
    }


def _field_data_gap_index(
    campaign_id: str,
    meta: Mapping[str, Any],
    store: Any,
    counters: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    """Map ``alpha_id -> compact field_data_gaps`` for active or terminal campaigns."""
    from rivus.field_data_feedback import compact_field_data_gaps
    from rivus.routes.research import (
        _best_compute_job_match_for_proposal,
        _cached_campaign_detail_read_model,
        _campaign_compute_metas,
    )

    indexed: dict[str, dict[str, Any]] = {}
    proposal_by_alpha: dict[str, tuple[int, dict[str, Any]]] = {}
    highest = int(counters.get("loop_num") or 0)
    start = max(1, highest - _LEDGER_WINDOW + 1)
    has_missing_gap_candidate = False
    for loop_num in range(start, highest + 1):
        data = store.get_autoresearch_loop_proposals(campaign_id, loop_num)
        proposals = data.get("proposals") if isinstance(data, dict) else None
        if not isinstance(proposals, list):
            continue
        for prop in proposals:
            if not isinstance(prop, dict):
                continue
            alpha_id = prop.get("alpha_id")
            compact = compact_field_data_gaps(prop.get("field_data_gaps"))
            if alpha_id and compact is not None:
                indexed[str(alpha_id)] = compact
            elif alpha_id:
                has_missing_gap_candidate = True
                proposal_by_alpha[str(alpha_id)] = (loop_num, prop)
    if has_missing_gap_candidate:
        try:
            compute_metas = _campaign_compute_metas(campaign_id, dict(meta))
        except Exception as exc:  # noqa: BLE001 - campaign poll must stay best-effort.
            logger.debug(
                "campaign_ledger_field_gaps_compute_meta_failed",
                extra={"campaign_id": campaign_id, "error": str(exc)},
            )
            compute_metas = {}
        for alpha_id, (loop_num, prop) in proposal_by_alpha.items():
            compute_job_id = _best_compute_job_match_for_proposal(
                prop=prop,
                loop_num=loop_num,
                compute_meta_by_job=compute_metas,
            )
            compute_meta = compute_metas.get(str(compute_job_id)) if compute_job_id else None
            compact = compact_field_data_gaps(compute_meta)
            if compact is not None:
                indexed[alpha_id] = compact
    from rivus.server import _is_terminal_status

    if not _is_terminal_status(meta.get("status")):
        return indexed
    if not has_missing_gap_candidate:
        return indexed
    try:
        detail = _cached_campaign_detail_read_model(campaign_id, dict(meta))
        rows = detail.get("hypotheses") or []
    except Exception as exc:  # noqa: BLE001 - campaign poll must stay best-effort.
        logger.debug(
            "campaign_ledger_field_gaps_enrich_failed",
            extra={"campaign_id": campaign_id, "error": str(exc)},
        )
        return indexed
    for row in rows:
        if not isinstance(row, dict):
            continue
        alpha_id = row.get("alpha_id")
        field_data_gaps = row.get("field_data_gaps")
        if alpha_id and isinstance(field_data_gaps, dict):
            indexed[str(alpha_id)] = field_data_gaps
    return indexed


def _loop_ledger(
    store: Any, campaign_id: str, counters: Mapping[str, Any], meta: Mapping[str, Any]
) -> tuple[list[dict[str, Any]], Optional[int], int]:
    """Build a summary-first ledger: last N loops + a cursor for older ones.

    Source is the per-loop proposals already persisted in the job store. Each
    ledger entry summarises one loop's hypotheses and verdicts — full proposal
    bodies are not inlined so the response stays small (§5, §15.6). The resolved
    verdict per hypothesis is looked up once from ``_resolved_verdict_index`` and
    injected so a resolved alpha shows its real IS/OOS verdict instead of the
    stale LLM-authored proposal verdict. ``accepted_in_loop`` uses
    ``_campaign_accepting_verdicts`` (rivus/routes/research.py) — the single
    source of truth for which verdict counts as accepted for *this* campaign's
    type (``PROMISING`` is terminal-accepted for IS-only campaigns; only
    ``ALPHA_ACCEPTED`` counts once an OOS admission gate exists) — rather than a
    hardcoded verdict string.
    """
    # Function-scoped import: same import-cycle guard as _resolved_verdict_index.
    from rivus.routes.research import _campaign_accepting_verdicts

    resolved = _resolved_hypothesis_index(campaign_id, meta)
    field_gaps = _field_data_gap_index(campaign_id, meta, store, counters)
    accepting_verdicts = _campaign_accepting_verdicts(meta)
    highest = int(counters.get("loop_num") or 0)
    entries: list[dict[str, Any]] = []
    # Only the window of most-recent loops is materialised.
    start = max(1, highest - _LEDGER_WINDOW + 1)
    for loop_num in range(start, highest + 1):
        data = store.get_autoresearch_loop_proposals(campaign_id, loop_num)
        if not isinstance(data, dict):
            continue
        proposals = data.get("proposals") or []
        if not isinstance(proposals, list) or not proposals:
            continue
        entries.append(_ledger_entry(loop_num, proposals, resolved, field_gaps, accepting_verdicts))
    cursor = start - 1 if start > 1 else None
    return entries, cursor, len(entries)


def _effective_status_detail(meta: Mapping[str, Any], ledger: list[dict[str, Any]]) -> Any:
    status_detail = meta.get(CAMPAIGN_STATUS_DETAIL_FIELD)
    if status_detail != _FIRST_LOOP_PROMPT_STATUS_DETAIL or not ledger:
        return status_detail

    latest = ledger[-1]
    loop_num = latest.get("loop_num")
    proposal_count = int(latest.get("proposal_count") or 0)
    proposal_label = "proposal" if proposal_count == 1 else "proposals"
    if latest.get("stage") == LoopStage.EVALUATING.value:
        return f"Loop {loop_num} is evaluating {proposal_count} {proposal_label}."
    if latest.get("stage") == LoopStage.JUDGED.value:
        return f"Loop {loop_num} has judged {proposal_count} {proposal_label}."
    return status_detail


def _ledger_entry(
    loop_num: int,
    proposals: list[Any],
    resolved: Mapping[str, dict[str, Any]],
    field_gaps: Mapping[str, dict[str, Any]],
    accepting_verdicts: frozenset[str],
) -> dict[str, Any]:
    hypotheses: list[dict[str, Any]] = []
    verdicts: list[str] = []
    for prop in proposals:
        if not isinstance(prop, dict):
            continue
        # Resolved IS/OOS verdict wins; fall back to any pre-existing proposal
        # verdict; else null (genuinely pending/evaluating hypothesis).
        resolved_detail = resolved.get(str(prop.get("alpha_id"))) or {}
        verdict = resolved_detail.get("verdict") or prop.get("verdict")
        if verdict:
            verdicts.append(str(verdict))
        hypothesis = {
            "alpha_id": prop.get("alpha_id"),
            "title": prop.get("title"),
            "hypothesis": prop.get("hypothesis"),
            "verdict": verdict,
            "source_ref": prop.get("alpha_source_ref"),
        }
        field_data_gaps = (
            resolved_detail.get("field_data_gaps")
            or field_gaps.get(str(prop.get("alpha_id")))
            or prop.get("field_data_gaps")
        )
        if isinstance(field_data_gaps, dict):
            hypothesis["field_data_gaps"] = field_data_gaps
        hypotheses.append(hypothesis)
    stage = LoopStage.JUDGED.value if verdicts else LoopStage.EVALUATING.value
    return {
        "loop_num": loop_num,
        "stage": stage,
        "proposal_count": len(hypotheses),
        "accepted_in_loop": sum(
            1 for v in verdicts if v.lower() == "accepted" or v in accepting_verdicts
        ),
        "hypotheses": hypotheses,
    }


# ---------------------------------------------------------------------------
# list_research_campaigns
# ---------------------------------------------------------------------------


def list_research_campaigns(
    kind: Optional[str] = None,
    worldview_id: Optional[str] = None,
    limit: int = 50,
) -> str:
    """List the session user's launched campaigns (drafts excluded).

    Unified across alpha + ML kinds; ``INTERVIEW`` drafts are excluded from the
    default output (§ P3) — resume them by campaign_id. Summary-first (§15.6):
    at most ``limit`` newest campaigns.
    """
    if not isinstance(limit, int) or limit < 1 or limit > 500:
        return _err(ErrorCode.INVALID_SPEC.value, "limit must be an integer between 1 and 500")
    user_id = _require_user()
    if not user_id:
        return _err(ErrorCode.AUTH_REQUIRED.value, "Authenticated session user is required")

    kind_filter: Optional[CampaignKind] = None
    if kind:
        kind_filter = _parse_kind(kind)
        if kind_filter is None:
            return _err(
                ErrorCode.INVALID_SPEC.value, f"kind must be 'alpha' or 'ml' (got {kind!r})"
            )

    resolved_wv = _resolve_worldview_name_to_id(str(worldview_id).strip()) if worldview_id else None

    store = _job_store()
    rows: list[dict[str, Any]] = []
    skipped_unmapped = 0
    for _job_id, meta in store.list_autoresearch_jobs():
        if meta.get(DRAFT_FLAG_FIELD):
            continue
        # Launch-lock marker rows are bookkeeping, not campaigns — without this
        # they render as phantom "running" ml/alpha campaigns in the list.
        if meta.get(CAMPAIGN_LAUNCH_LOCK_FLAG):
            continue
        if meta.get("user_id") != user_id:
            continue
        meta_kind = str(meta.get("mode") or meta.get("kind") or "")
        if kind_filter is not None and meta_kind != kind_filter.value:
            continue
        if resolved_wv is not None and str(meta.get("worldview_id") or "") != resolved_wv:
            continue
        # Per-row isolation (finding #5): one legacy/unmapped status must not 500
        # the whole list — skip the bad row and surface a partial-result count.
        raw_status = str(meta.get("status") or "")
        try:
            state = _map_status_to_state(raw_status).value
        except ValueError:
            skipped_unmapped += 1
            logger.warning(
                "list_campaigns_unmapped_status",
                extra={"campaign_id": meta.get("campaign_id"), "status": raw_status},
            )
            continue
        rows.append(
            {
                "campaign_id": meta.get("campaign_id") or meta.get("job_id"),
                "kind": meta_kind,
                "worldview_id": meta.get("worldview_id"),
                "state": state,
                "status": meta.get("status"),
                "created_at": meta.get("created_at"),
            }
        )
    rows.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
    data: dict[str, Any] = {"campaigns": rows[:limit], "count": min(len(rows), limit)}
    if skipped_unmapped:
        data["partial"] = True
        data["skipped_unmapped_count"] = skipped_unmapped
    return _ok(data)


# ---------------------------------------------------------------------------
# search_recent_failures
# ---------------------------------------------------------------------------


def search_recent_failures(
    kind: Optional[str] = None,
    worldview_id: Optional[str] = None,
    limit: int = 50,
) -> str:
    """List recent terminal campaign failures for the authenticated user.

    This is a diagnostic read, not a log-search escape hatch: it returns only
    the durable campaign failure fields Rivus already owns and never exposes
    another user's campaigns, prompts, credentials, or arbitrary logs.
    """
    if not isinstance(limit, int) or limit < 1 or limit > 500:
        return _err(ErrorCode.INVALID_SPEC.value, "limit must be an integer between 1 and 500")
    user_id = _require_user()
    if not user_id:
        return _err(ErrorCode.AUTH_REQUIRED.value, "Authenticated session user is required")

    kind_filter: Optional[CampaignKind] = None
    if kind:
        kind_filter = _parse_kind(kind)
        if kind_filter is None:
            return _err(
                ErrorCode.INVALID_SPEC.value, f"kind must be 'alpha' or 'ml' (got {kind!r})"
            )
    resolved_wv = _resolve_worldview_name_to_id(str(worldview_id).strip()) if worldview_id else None

    failures: list[dict[str, Any]] = []
    for job_id, meta in _job_store().list_autoresearch_jobs():
        if meta.get(DRAFT_FLAG_FIELD) or meta.get(CAMPAIGN_LAUNCH_LOCK_FLAG):
            continue
        if meta.get("user_id") != user_id:
            continue
        meta_kind = str(meta.get("mode") or meta.get("kind") or "")
        if kind_filter is not None and meta_kind != kind_filter.value:
            continue
        if resolved_wv is not None and str(meta.get("worldview_id") or "") != resolved_wv:
            continue
        try:
            state = _map_status_to_state(str(meta.get("status") or ""))
        except ValueError:
            continue
        if state is not CampaignState.FAILED:
            continue
        failures.append(
            {
                "campaign_id": meta.get("campaign_id") or job_id,
                "kind": meta_kind,
                "worldview_id": meta.get("worldview_id"),
                "failed_at": meta.get("failed_at")
                or meta.get("updated_at")
                or meta.get("created_at"),
                "failed_stage": meta.get(CAMPAIGN_FAILED_STAGE_FIELD),
                "failure_reason": meta.get(CAMPAIGN_ERROR_FIELD)
                or meta.get(CAMPAIGN_STATUS_DETAIL_FIELD)
                or "Campaign failed without persisted diagnostic detail.",
                "status_detail": meta.get(CAMPAIGN_STATUS_DETAIL_FIELD),
            }
        )
    failures.sort(key=lambda row: str(row.get("failed_at") or ""), reverse=True)
    return _ok({"failures": failures[:limit], "count": min(len(failures), limit)})


# ---------------------------------------------------------------------------
# steer_research_campaign
# ---------------------------------------------------------------------------


def steer_research_campaign(
    campaign_id: str,
    guidance: Optional[str] = None,
    max_loops: Optional[int] = None,
    target_accepted_count: Optional[int] = None,
) -> str:
    """Redirect a running campaign: persist guidance and/or adjust bounds (§15.8).

    Bounds (``max_loops`` / ``target_accepted_count``) are persisted for the
    next campaign dispatch or resume; an already-running relay keeps its
    in-memory launch bounds for the current execution. Guidance is durable
    last-write-wins input for the next alpha or ML proposal
    node; that node atomically consumes it once, so it cannot replay after a
    retry or worker restart. Every steer is appended to the audit log stamped
    with session and user identity.
    """
    if not campaign_id or not _CAMPAIGN_ID_RE.fullmatch(campaign_id):
        return _err(ErrorCode.INVALID_SPEC.value, "invalid campaign_id")
    user_id = _require_user()
    if not user_id:
        return _err(ErrorCode.AUTH_REQUIRED.value, "Authenticated session user is required")
    if guidance is None and max_loops is None and target_accepted_count is None:
        return _err(
            ErrorCode.INVALID_SPEC.value,
            "provide at least one of guidance, max_loops, target_accepted_count",
        )
    if max_loops is not None and (
        not isinstance(max_loops, int) or not (1 <= max_loops <= 1_000_000)
    ):
        return _err(
            ErrorCode.INVALID_SPEC.value, "max_loops must be an integer between 1 and 1000000"
        )
    if target_accepted_count is not None and (
        not isinstance(target_accepted_count, int) or target_accepted_count < 1
    ):
        return _err(ErrorCode.INVALID_SPEC.value, "target_accepted_count must be an integer >= 1")

    store = _job_store()
    meta = store.get_autoresearch_meta(campaign_id)
    if not meta:
        return _err(ErrorCode.NOT_FOUND.value, f"Campaign {campaign_id!r} not found")
    if meta.get("user_id") != user_id:
        return _err(ErrorCode.OWNERSHIP_MISMATCH.value, "Not your campaign")
    current_state = _map_status_to_state(str(meta.get("status") or ""))
    if current_state is CampaignState.SUSPENDED:
        resume_at = meta.get(CAMPAIGN_RESUME_AT_FIELD)
        return _err(
            ErrorCode.INVALID_SPEC.value,
            (
                f"Campaign is suspended until {resume_at} (LLM daily-quota); it resumes "
                "automatically, or call resume_campaign to force it now, then steer."
                if resume_at
                else "Campaign is suspended on LLM daily-quota; call resume_campaign to force "
                "it, then steer."
            ),
        )
    if current_state is not CampaignState.RUNNING:
        return _err(
            ErrorCode.INVALID_SPEC.value,
            f"Only RUNNING campaigns can be steered (status={meta.get('status')!r})",
        )

    session_id = _session_id()
    updates: dict[str, Any] = {}
    if guidance is not None:
        # Guidance has its own durable CAS-consumed record so ordinary metadata
        # updates cannot resurrect a previously consumed instruction.
        store.set_autoresearch_pending_guidance(
            campaign_id,
            {
                "guidance": guidance,
                "session_id": session_id,
                "user_id": user_id,
            },
        )
    if max_loops is not None:
        updates["max_loops"] = max_loops
    if target_accepted_count is not None:
        updates["target_accepted_count"] = target_accepted_count

    updated = store.update_autoresearch_meta(campaign_id, updates)
    store.append_autoresearch_event(
        campaign_id,
        {
            "event": "campaign_steered",
            "session_id": session_id,
            "user_id": user_id,
            "guidance": guidance,
            "max_loops": max_loops,
            "target_accepted_count": target_accepted_count,
        },
    )
    return _ok(
        {
            "campaign_id": campaign_id,
            "state": CampaignState.RUNNING.value,
            "status": updated.get("status"),
            "applied": {
                "guidance": guidance,
                "max_loops": updated.get("max_loops"),
                "target_accepted_count": updated.get("target_accepted_count"),
            },
            "blockers": [],
            "next_actions": [
                _next_action(
                    "get_research_campaign",
                    {"campaign_id": campaign_id},
                    "to watch the bound changes take effect",
                )
            ],
        }
    )


# ---------------------------------------------------------------------------
# stop_research_campaign
# ---------------------------------------------------------------------------


def stop_research_campaign(campaign_id: str) -> str:
    """Gracefully stop a running campaign (§5).

    Delegates to the existing ``POST /api/research/campaigns/{id}/stop`` route,
    which actually terminates the campaign: it signals the cloud agent worker
    (``POST {agent_url}/research/campaign/{id}/terminate``) so the worker stops
    consuming compute, then persists ``status=stopped``. An already-terminal
    campaign returns its terminal state unchanged.
    """
    if not campaign_id or not _CAMPAIGN_ID_RE.fullmatch(campaign_id):
        return _err(ErrorCode.INVALID_SPEC.value, "invalid campaign_id")
    user_id = _require_user()
    if not user_id:
        return _err(ErrorCode.AUTH_REQUIRED.value, "Authenticated session user is required")

    store = _job_store()
    meta = store.get_autoresearch_meta(campaign_id)
    if not meta:
        return _err(ErrorCode.NOT_FOUND.value, f"Campaign {campaign_id!r} not found")
    if meta.get("user_id") != user_id:
        return _err(ErrorCode.OWNERSHIP_MISMATCH.value, "Not your campaign")

    # A SUSPENDED campaign (daily-quota idle) is not terminal — stop cancels it
    # like a RUNNING one: it falls through to the terminate route below, which
    # accepts "suspended" in its status allowlist.
    current = _map_status_to_state(str(meta.get("status") or ""))
    if current in {
        CampaignState.COMPLETED,
        CampaignState.FAILED,
        CampaignState.STOPPED,
    }:
        return _ok(
            {
                "campaign_id": campaign_id,
                "state": current.value,
                "status": meta.get("status"),
                "already_terminal": True,
                "blockers": [],
                "poll_after_seconds": None,
                "next_actions": [],
            }
        )

    return _terminate_via_stop_route(campaign_id)


def _terminate_via_stop_route(campaign_id: str) -> str:
    """Call the internal stop route so the cloud worker is actually terminated.

    The route (rivus/routes/research.py) owns the real termination: worker
    signalling + status persistence. Doing it here in the tool layer would
    duplicate that logic and — critically — skip the agent-worker terminate call
    (reviewer finding #1).
    """
    import httpx

    from rivus.mcp.tools_research import _mcp_http_post, _session_auth_headers, _shim

    base = _shim().get_internal_api_url()
    if not base:
        return _err(
            ErrorCode.WORKER_UNAVAILABLE.value,
            "Rivus internal API is unavailable to stop the campaign",
            retryable=True,
        )
    try:
        resp = _mcp_http_post(
            f"{base}/api/research/campaigns/{campaign_id}/stop",
            headers=_session_auth_headers(),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        logger.warning("stop_campaign_transport_error", extra={"error": str(exc)})
        return _err(
            ErrorCode.WORKER_UNAVAILABLE.value,
            f"Transport error stopping campaign: {exc}",
            retryable=True,
        )
    if resp.status_code == 404:
        return _err(ErrorCode.NOT_FOUND.value, f"Campaign {campaign_id!r} not found")
    if resp.status_code >= 400:
        return _err(
            ErrorCode.INVALID_SPEC.value,
            f"Stop route returned {resp.status_code}: {resp.text[:200]}",
        )
    return _ok(
        {
            "campaign_id": campaign_id,
            "state": CampaignState.STOPPED.value,
            "status": "stopped",
            "blockers": [],
            "poll_after_seconds": None,
            "next_actions": [],
        }
    )


# ---------------------------------------------------------------------------
# Status → CampaignState mapping
# ---------------------------------------------------------------------------

# Existing autoresearch statuses map onto the §5 CampaignState machine. The
# vocabulary is the exhaustive input set of ``_chat_mining_card_status``
# (rivus/server.py) — the authoritative normaliser for the same rows — so this
# table must stay in sync with it (finding #5). ``awaiting_local_agent`` /
# ``queued`` are pre-run; ``running`` is RUNNING; the terminal statuses collapse
# onto COMPLETED/FAILED/STOPPED.
_STATUS_TO_STATE: dict[str, str] = {
    "queued": CampaignState.QUEUED.value,
    "awaiting_local_agent": CampaignState.QUEUED.value,
    "running": CampaignState.RUNNING.value,
    # suspended: intentional idle awaiting the scheduled fenced resume (daily
    # LLM-quota exhaustion, RV-campaign-quota-suspend-resume-b7e2). Not terminal,
    # not reapable — distinct from every RUNNING/FAILED collapse.
    "suspended": CampaignState.SUSPENDED.value,
    # completed family
    "complete": CampaignState.COMPLETED.value,
    "completed": CampaignState.COMPLETED.value,
    "done": CampaignState.COMPLETED.value,
    "success": CampaignState.COMPLETED.value,
    "succeeded": CampaignState.COMPLETED.value,
    "archived": CampaignState.COMPLETED.value,
    # failed family
    "failed": CampaignState.FAILED.value,
    "error": CampaignState.FAILED.value,
    "errored": CampaignState.FAILED.value,
    "interrupted": CampaignState.FAILED.value,
    # stopped family (both US/UK spellings — server.py uses both)
    "cancelled": CampaignState.STOPPED.value,
    "canceled": CampaignState.STOPPED.value,
    "stopped": CampaignState.STOPPED.value,
    # Draft states persist their CampaignState value verbatim in ``status``.
    CampaignState.INTERVIEW.value.lower(): CampaignState.INTERVIEW.value,
    CampaignState.READY_FOR_CONFIRMATION.value.lower(): CampaignState.READY_FOR_CONFIRMATION.value,
    CampaignState.QUEUED.value.lower(): CampaignState.QUEUED.value,
}


def _map_status_to_state(status: str) -> CampaignState:
    mapped = _STATUS_TO_STATE.get(status.strip().lower())
    if mapped is None:
        # An unknown status must fail loudly rather than silently defaulting —
        # callers that iterate many rows isolate this per-row (see
        # list_research_campaigns) so one legacy record cannot 500 the whole call.
        raise ValueError(f"Unmapped campaign status {status!r} — add it to _STATUS_TO_STATE")
    return CampaignState(mapped)


def _derive_campaign_state(meta: Mapping[str, Any]) -> CampaignState:
    """Derive the observable ``CampaignState`` for a campaign row.

    A campaign that fails while still ``queued``/``awaiting_local_agent`` (a
    dispatch/bootstrap failure, or a DAG-node failure surfacing before the
    terminal write's raw ``status`` transition is observed) must be reported
    as FAILED, not stuck QUEUED forever (staging incident 2026-07-06/07,
    campaign RC-campaign-a155). ``_map_status_to_state`` alone only reflects
    the raw ``status`` string and cannot see this — it is intentionally left
    untouched (other callers, e.g. the RUNNING-only guard, want the literal
    raw-status view). This helper is the single place that overrides QUEUED
    (and, below, RUNNING) to FAILED when the row carries genuine failure
    evidence.

    The same staleness class hits ``running`` rows too: the agent worker's
    terminal write (``_persist_campaign_terminal_status`` in
    ``rivus/agent/campaign.py``) sets ``status``/``failed_stage``/``error``
    together in one atomic store update, and the auto-resume retry path
    (``_run_research_campaign``'s ``auto_resumes_remaining`` loop) never
    touches either field while a campaign is genuinely still running. A reader
    that observes ``status="running"`` alongside populated failure evidence is
    therefore seeing a stale/cached copy of a row that has already gone
    terminal, not a live campaign — confirmed 2026-07-27 (RC-campaign-e0db):
    ``get_research_campaign`` reported RUNNING past the campaign's own
    ``finished_at`` while the legacy ``get_alpha_mining_campaign`` read path
    (which self-heals via ``_reconcile_failed_campaign_event`` in
    ``rivus/routes/research.py``) correctly reported FAILED for the same row.

    Both fields — not either — must be present. Both campaign-resume paths in
    ``rivus/routes/research.py`` now clear ``error``, ``failure_reason``,
    ``failed_stage`` and ``status_detail`` together on every resume
    (RV-campaign-resume-stale-stage-2550), so the dual-field requirement is no
    longer load-bearing for the resume case. It stays as defence in depth: it
    still covers rows written before that fix (``RivusJobStore``'s meta update
    is a shallow merge, so those rows keep a stale ``failed_stage`` with
    ``error`` cleared, forever) and any future partial-clear writer. Every real
    terminal-FAILED write (``CampaignTerminalUpdate.data()``,
    ``_persist_campaign_failed_status``, ``_record_campaign_task_failure``)
    always sets both fields together, so requiring both — not just one —
    still catches every genuine terminal failure while not
    misclassifying a resumed, genuinely-running campaign as FAILED.
    """
    state = _map_status_to_state(str(meta.get("status") or ""))
    if state in (CampaignState.QUEUED, CampaignState.RUNNING) and (
        meta.get(CAMPAIGN_FAILED_STAGE_FIELD) is not None
        and meta.get(CAMPAIGN_ERROR_FIELD) is not None
    ):
        return CampaignState.FAILED
    return state
