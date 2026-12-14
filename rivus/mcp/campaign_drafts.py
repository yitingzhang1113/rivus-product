"""Persistent research-campaign interview drafts (ADR-031 Phase 2, P3/§6).

A *draft* is a campaign in the ``INTERVIEW`` /
``READY_FOR_CONFIRMATION`` / ``QUEUED`` pre-launch states. It captures the
user-intent interview (§6) before a campaign is dispatched to a runner. Drafts
live in the existing autoresearch meta namespace on
:class:`rivus.job_store.RivusJobStore` (ADR-031 §13.3 — no new store), so they
survive agent-session restarts and are indexed alongside launched campaigns.

Server-side rules enforced here (§3 P3, §6, §15):

* at most ONE open draft per ``(user, kind, worldview)`` across BOTH the
  ``INTERVIEW`` and ``READY_FOR_CONFIRMATION`` states — the draft id is
  deterministically derived from ``(user, kind, worldview)`` so the store's own
  key uniqueness makes duplicate creation impossible (closes the scan-then-create
  TOCTOU race for retry-happy clients, §15.4);
* once a draft launches (state ``QUEUED`` with ``launched_campaign_id`` set) it
  is frozen — :meth:`CampaignDraftStore.answer` refuses to mutate it so the
  confirmed brief stays pinned in the audit log (§6.2);
* drafts are excluded from default campaign list output;
* ``expires_at`` = ``created_at`` + 7 days, enforced on read — an expired draft
  is treated as absent (no background reaper this phase);
* interview questions are generated from the existing alpha preflight tables for
  ``kind=alpha`` and a minimal question set for ``kind=ml`` / ``kind=strategy``
  (the strategy interview confirms objective + capital; the full StrategySpec is
  preserved verbatim under ``DRAFT_STRATEGY_SPEC_FIELD`` and forwarded at launch);
* answers carry :class:`ProvenanceKind`; ``AGENT_INFERRED`` is hard-rejected
  only for capital/risk-tagged questions;
* once all required questions are answered the draft compiles a *brief* and a
  deterministic ``brief_token`` bound to the resolved-spec content hash;
* editing the spec after a token is issued invalidates the token and reopens
  the interview;
* alpha/ml drafts additionally require a ``time_axis_ack`` question — the
  caller resolves the worldview's *current* horizon/bar_frequency and passes
  it into every question/completeness call as ``time_axis``; the stored
  answer embeds the acknowledged values, so if the worldview's time axis
  changes after an answer was recorded the acknowledgment goes stale and the
  interview reopens automatically the next time it is evaluated.

The typed :class:`CampaignDraft` / :class:`InterviewQuestion` /
:class:`InterviewAnswer` dataclasses are the internal contract; serialization to
and from the meta ``dict`` boundary happens only in this module.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from typing import Any, Final, Mapping, Optional

from rivus.agent.alpha_launch_preflight import _QUESTIONS_BY_FIELD as _ALPHA_QUESTIONS
from rivus.agent.alpha_launch_preflight import (
    REQUIRED_LAUNCH_SPEC_FIELDS as _ALPHA_REQUIRED_FIELDS,
)
from rivus.ws_metrics import CampaignInterviewStage, record_campaign_interview

logger = logging.getLogger("rivus.mcp.campaign_drafts")

# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class ProvenanceKind(StrEnum):
    """How an interview answer was obtained (§6.1).

    ``contracts.py`` does not own this enum, so it is defined here (per the
    build brief: define ONLY the enums contracts does not own). If a future
    ``rivus.mcp.contracts`` adds ``ProvenanceKind`` this module should import it
    instead — there must never be two definitions.
    """

    USER_VERBATIM = "USER_VERBATIM"
    USER_CONFIRMED = "USER_CONFIRMED"
    AGENT_INFERRED = "AGENT_INFERRED"


class DraftState(StrEnum):
    """Pre-launch campaign draft states (subset of the §5 campaign machine).

    These string values match the ``CampaignState`` members phase-1 defines in
    ``contracts.py`` so a draft's ``state`` maps 1:1 onto the unified campaign
    read model without translation.
    """

    INTERVIEW = "INTERVIEW"
    READY_FOR_CONFIRMATION = "READY_FOR_CONFIRMATION"
    QUEUED = "QUEUED"


class CampaignKind(StrEnum):
    """Research campaign kind (§4.2 ``CampaignKind``).

    Mirrors :class:`rivus.campaign_mode.CampaignMode` for the two implemented
    kinds and adds ``STRATEGY`` (rejected until Phase 3) so the interview layer
    can name it in an ``INVALID_SPEC`` error rather than a bare string.

    PENDING-MERGE (reviewer finding #8): phase-1 ``rivus.mcp.contracts`` aliases
    ``CampaignKind = CampaignMode`` with ``CampaignMode`` extended to carry a
    ``STRATEGY`` member. This local definition is a temporary stand-in and MUST
    be replaced by ``from rivus.mcp.contracts import CampaignKind`` once that
    module merges — there must not be two allowlists (CLAUDE.md). On this branch
    ``rivus/campaign_mode.py`` still has only ALPHA/ML, so there is no live
    duplicate today; the reconciliation is deferred to the contracts merge.
    """

    ALPHA = "alpha"
    ML = "ml"
    STRATEGY = "strategy"


# ---------------------------------------------------------------------------
# Interview question tables
# ---------------------------------------------------------------------------

# Capital / risk questions reject AGENT_INFERRED provenance (§6.1). Tagging is
# by question_id so the rule is data-driven, not a scattered conditional.
_CAPITAL_RISK_QUESTION_IDS: Final[frozenset[str]] = frozenset(
    {"capital", "risk_limit", "max_drawdown", "per_trade_loss", "leverage"}
)

# Blocking time-axis acknowledgment question, required on both alpha and ml
# drafts. Appended (not merged into) the per-kind required-field tuples so
# ``_seed_spec``'s allowed-keys logic and ``alpha_launch_preflight.py`` stay
# untouched.
_TIME_AXIS_ACK_QUESTION_ID: Final[str] = "time_axis_ack"

# Minimal ML interview (§ P3 deliverable 1). worldview_id is resolved before the
# draft is minted, so the ML questions the user must answer are the loop budget
# and the research description.
_ML_REQUIRED_FIELDS: Final[tuple[str, ...]] = ("target_loops", "description")
_ML_QUESTIONS: Final[dict[str, str]] = {
    "target_loops": ("How many research loops should the ML campaign run before stopping (1-100)?"),
    "description": (
        "What should this ML campaign improve or explore, for example a new "
        "label transform, a feature family, or a hyperparameter direction?"
    ),
}

# Minimal strategy interview (ADR-031 §8.3, rivus/mcp/guides/strategy-lifecycle.md).
# The full StrategySpec arrives on ``launch_spec`` and is preserved verbatim under
# ``DRAFT_STRATEGY_SPEC_FIELD``; the user-sourced fields the interview confirms are
# the objective and the capital commitment. ``capital`` is capital/risk-tagged so
# it rejects AGENT_INFERRED provenance (§6.1) — the user must state it.
_STRATEGY_REQUIRED_FIELDS: Final[tuple[str, ...]] = ("objective", "capital")
_STRATEGY_QUESTIONS: Final[dict[str, str]] = {
    "objective": (
        "In one sentence, what should this strategy do — the trading objective "
        "and the custom requirements it must satisfy?"
    ),
    "capital": (
        "How much capital should this strategy be sized for (the user's own "
        "figure — this must come from the user, not an inferred default)?"
    ),
}


@dataclass(frozen=True)
class InterviewQuestion:
    """A single interview question (§6.1)."""

    question_id: str
    prompt: str
    required: bool
    rejects_inferred: bool

    def to_payload(self) -> dict[str, Any]:
        return {
            "question_id": self.question_id,
            "prompt": self.prompt,
            "required": self.required,
            "rejects_inferred": self.rejects_inferred,
            # A machine-usable example answer object so the weakest client can
            # copy the shape (§15.3).
            "example_answer": {
                "question_id": self.question_id,
                "answer": "<user answer>",
                "provenance": ProvenanceKind.USER_VERBATIM.value,
                "user_quote": "<the user's exact words>",
            },
        }


@dataclass(frozen=True)
class InterviewAnswer:
    """A recorded interview answer with provenance (§6.1)."""

    question_id: str
    answer: str
    provenance: ProvenanceKind
    user_quote: Optional[str] = None

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "question_id": self.question_id,
            "answer": self.answer,
            "provenance": self.provenance.value,
        }
        if self.user_quote is not None:
            payload["user_quote"] = self.user_quote
        return payload

    @classmethod
    def from_payload(cls, raw: Mapping[str, Any]) -> "InterviewAnswer":
        return cls(
            question_id=str(raw["question_id"]),
            answer=str(raw["answer"]),
            provenance=ProvenanceKind(str(raw["provenance"])),
            user_quote=(str(raw["user_quote"]) if raw.get("user_quote") is not None else None),
        )


class DraftError(Exception):
    """Raised for interview/draft rule violations.

    Carries a stable ``code`` string matching the ADR-031 canonical error enum
    (§10) so the tool layer maps it straight onto the envelope error code
    without re-deriving intent.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# ADR-031 §10 codes used by this layer. The tool layer owns the canonical enum
# import from ``contracts.py``; these string literals must stay equal to it.
_ERR_INVALID_SPEC: Final[str] = "INVALID_SPEC"
_ERR_NOT_FOUND: Final[str] = "NOT_FOUND"
_ERR_PROVENANCE_REJECTED: Final[str] = "ANSWER_PROVENANCE_REJECTED"
_ERR_USER_CONFIRMATION_REQUIRED: Final[str] = "USER_CONFIRMATION_REQUIRED"

_DRAFT_TTL_DAYS: Final[int] = 7
# Marks a meta row as a draft so it can be filtered out of default campaign
# lists (§ P3) and recognised on read regardless of which state it is in.
# Exported (no underscore alias needed) so the tool layer imports the constant
# rather than repeating the bare literal (reviewer finding #13).
DRAFT_FLAG_FIELD: Final[str] = "is_interview_draft"
DRAFT_SPEC_FIELD: Final[str] = "draft_spec"
# The full raw StrategySpec dict a kind='strategy' draft was seeded with. Kept
# separate from the answered ``spec`` fields so the complete spec is forwarded to
# dag_strategy verbatim at launch (the interview only confirms objective/capital).
DRAFT_STRATEGY_SPEC_FIELD: Final[str] = "draft_strategy_spec"
DRAFT_ANSWERS_FIELD: Final[str] = "draft_answers"
LAUNCHED_CAMPAIGN_ID_FIELD: Final[str] = "launched_campaign_id"
# Set on the draft meta when a confirmed launch's dispatch call raises after
# ``confirm()`` already persisted QUEUED (AC2, RV-launch-state-machine-cd36).
LAUNCH_ERROR_FIELD: Final[str] = "launch_error"
_DRAFT_ID_PREFIX: Final[str] = "draft-"

# ML loop budget bounds — mirror the server-side launch_ml_campaign validation
# (rivus/routes/research.py) so a bad answer fails at interview time, not launch.
_ML_TARGET_LOOPS_MIN: Final[int] = 1
_ML_TARGET_LOOPS_MAX: Final[int] = 100


@dataclass(frozen=True)
class CampaignDraft:
    """A persistent interview draft (internal typed contract).

    ``spec`` holds the resolved launch-spec fields answered so far (alpha:
    goal/research_direction/criteria; ml: target_loops/description). ``answers``
    is the full audited provenance record used by the brief.
    """

    campaign_id: str
    user_id: str
    kind: CampaignKind
    worldview_id: str
    state: DraftState
    created_at: str
    expires_at: str
    spec: dict[str, Any] = field(default_factory=dict)
    answers: tuple[InterviewAnswer, ...] = ()
    brief_token: Optional[str] = None
    launched_campaign_id: Optional[str] = None
    # The full raw StrategySpec dict for kind='strategy' drafts (verbatim, not the
    # answered fields). Empty for alpha/ml.
    strategy_spec: dict[str, Any] = field(default_factory=dict)
    # Set when a previous ``confirmed=true`` reached ``_launch_confirmed_campaign``
    # and the dispatch call raised (AC2, RV-launch-state-machine-cd36): the draft
    # stays QUEUED with no ``launched_campaign_id`` (relaunchable) and this field
    # carries the last dispatch failure for display in the QUEUED-unlaunched
    # envelope. Display-only diagnostic data, not a state gate.
    launch_error: Optional[str] = None

    # -- required questions ------------------------------------------------

    def required_questions(self, time_axis: Mapping[str, Any]) -> tuple[InterviewQuestion, ...]:
        time_axis_question = InterviewQuestion(
            question_id=_TIME_AXIS_ACK_QUESTION_ID,
            prompt=_time_axis_ack_prompt(time_axis),
            required=True,
            rejects_inferred=False,
        )
        if self.kind is CampaignKind.ALPHA:
            return tuple(
                InterviewQuestion(
                    question_id=field_name,
                    prompt=_ALPHA_QUESTIONS[field_name],
                    required=True,
                    rejects_inferred=field_name in _CAPITAL_RISK_QUESTION_IDS,
                )
                for field_name in _ALPHA_REQUIRED_FIELDS
            ) + (time_axis_question,)
        if self.kind is CampaignKind.ML:
            return tuple(
                InterviewQuestion(
                    question_id=field_name,
                    prompt=_ML_QUESTIONS[field_name],
                    required=True,
                    rejects_inferred=field_name in _CAPITAL_RISK_QUESTION_IDS,
                )
                for field_name in _ML_REQUIRED_FIELDS
            ) + (time_axis_question,)
        if self.kind is CampaignKind.STRATEGY:
            return tuple(
                InterviewQuestion(
                    question_id=field_name,
                    prompt=_STRATEGY_QUESTIONS[field_name],
                    required=True,
                    rejects_inferred=field_name in _CAPITAL_RISK_QUESTION_IDS,
                )
                for field_name in _STRATEGY_REQUIRED_FIELDS
            ) + (time_axis_question,)
        raise DraftError(
            _ERR_INVALID_SPEC,
            f"kind={self.kind.value!r} is not a supported campaign kind",
        )

    def open_question_ids(self, time_axis: Mapping[str, Any]) -> tuple[str, ...]:
        # A required question is satisfied either by an explicit answer or by a
        # non-empty seeded spec field (a full launch_spec on ``start``) — except
        # time_axis_ack, which has no seeded-spec equivalent and is satisfied
        # only when the stored answer matches the CURRENT time_axis (staleness
        # check: a worldview edit after a 'confirmed' answer reopens it).
        answers_by_id = {answer.question_id: answer for answer in self.answers}
        seeded = {key for key, value in self.spec.items() if _is_present(value)}
        expected_ack = _time_axis_ack_expected_value(time_axis)
        open_ids: list[str] = []
        for q in self.required_questions(time_axis):
            if q.question_id == _TIME_AXIS_ACK_QUESTION_ID:
                answer = answers_by_id.get(q.question_id)
                if answer is None or answer.answer != expected_ack:
                    open_ids.append(q.question_id)
                continue
            if q.question_id in answers_by_id or q.question_id in seeded:
                continue
            open_ids.append(q.question_id)
        return tuple(open_ids)

    def is_complete(self, time_axis: Mapping[str, Any]) -> bool:
        return not self.open_question_ids(time_axis)

    # -- spec + brief ------------------------------------------------------

    def resolved_spec(self) -> dict[str, Any]:
        """Return the launch spec assembled from answers (deterministic order).

        For kind='strategy' the full StrategySpec dict is the base; the answered
        ``objective`` / ``capital`` override the seeded values so the user's
        confirmed figures win. Alpha/ml keep the flat answered-fields shape.
        """
        spec: dict[str, Any] = dict(self.spec)
        for answer in sorted(self.answers, key=lambda a: a.question_id):
            spec[answer.question_id] = answer.answer
        if self.kind is CampaignKind.STRATEGY:
            merged: dict[str, Any] = dict(self.strategy_spec)
            if "objective" in spec:
                merged["objective"] = spec["objective"]
            if "capital" in spec:
                merged["capital"] = spec["capital"]
            return merged
        return spec

    def spec_hash(self) -> str:
        """Deterministic content hash of the resolved spec (§6.2)."""
        canonical = json.dumps(self.resolved_spec(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def compute_brief_token(self) -> str:
        """Deterministic token bound to spec content + campaign id (§6.2).

        Binding the id in means a token issued for one draft cannot confirm a
        different draft even if the two happen to share a spec hash.
        """
        material = f"{self.campaign_id}:{self.spec_hash()}"
        return hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]

    def compile_brief(self) -> dict[str, Any]:
        """Compile the campaign brief shown to the user before launch (§6.2)."""
        spec = self.resolved_spec()
        acceptance_criteria = _acceptance_criteria_for(self.kind, spec)
        return {
            "campaign_id": self.campaign_id,
            "kind": self.kind.value,
            "worldview_id": self.worldview_id,
            "resolved_spec": spec,
            "acceptance_criteria": acceptance_criteria,
            # Compute cost is not modelled in this phase; expose an explicit
            # placeholder rather than omitting the field so clients render a
            # stable brief shape.
            "compute_estimate": {"status": "not_estimated"},
            "user_quotes": [
                {"question_id": answer.question_id, "quote": answer.user_quote}
                for answer in sorted(self.answers, key=lambda a: a.question_id)
                if answer.user_quote is not None
            ],
            "spec_hash": self.spec_hash(),
        }

    # -- serialization -----------------------------------------------------

    def to_meta(self) -> dict[str, Any]:
        # Deferred: rivus.server imports rivus.mcp.http -> rivus.mcp.server ->
        # tools_campaigns -> this module at module-load time, so a top-level
        # import here would be circular whenever this module (rather than
        # rivus.server) is the first one imported in a process. Safe at call
        # time -- to_meta() only ever runs once the full module graph is
        # already loaded.
        import rivus.server as _server

        meta: dict[str, Any] = {
            "campaign_id": self.campaign_id,
            "job_id": self.campaign_id,
            "job_type": "autoresearch",
            DRAFT_FLAG_FIELD: True,
            "status": self.state.value,
            "state": self.state.value,
            "user_id": self.user_id,
            "owner_user_id": self.user_id,
            # An unconfirmed/never-launched draft is, by definition, driven by
            # the calling local agent, not the cloud agent worker (which only
            # takes ownership of the separate "RC-..." row a confirmed launch
            # creates, rivus/routes/research.py's LIFECYCLE_OWNER_AGENT_WORKER
            # stamp). This is what makes a draft's campaign_id usable with
            # submit_alpha/submit_user_code's local-agent ownership check
            # (rivus/mcp/tools_code.py::_effective_submission_user_id) without
            # requiring the caller to complete the interview or confirm launch.
            _server.LIFECYCLE_OWNER_FIELD: _server.LIFECYCLE_OWNER_LOCAL_AGENT,
            "kind": self.kind.value,
            "mode": self.kind.value,
            "worldview_id": self.worldview_id,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            DRAFT_SPEC_FIELD: dict(self.spec),
            DRAFT_ANSWERS_FIELD: [answer.to_payload() for answer in self.answers],
            # Persistence is a shallow merge onto the existing stored row
            # (RivusJobStore._update_typed_meta: {**existing, **updates}), so
            # brief_token must always be an explicit key here — a reopened
            # interview (spec edit or, now, a stale time_axis_ack) sets this
            # back to None and that None must actually overwrite the
            # previously-stored token, not be silently preserved by the merge.
            "brief_token": self.brief_token,
        }
        if self.strategy_spec:
            meta[DRAFT_STRATEGY_SPEC_FIELD] = dict(self.strategy_spec)
        if self.launched_campaign_id is not None:
            meta[LAUNCHED_CAMPAIGN_ID_FIELD] = self.launched_campaign_id
        if self.launch_error is not None:
            meta[LAUNCH_ERROR_FIELD] = self.launch_error
        return meta

    @classmethod
    def from_meta(cls, meta: Mapping[str, Any]) -> "CampaignDraft":
        return cls(
            campaign_id=str(meta["campaign_id"]),
            user_id=str(meta["user_id"]),
            kind=CampaignKind(str(meta["kind"])),
            worldview_id=str(meta.get("worldview_id") or ""),
            state=DraftState(str(meta["state"])),
            created_at=str(meta["created_at"]),
            expires_at=str(meta["expires_at"]),
            spec=dict(meta.get(DRAFT_SPEC_FIELD) or {}),
            strategy_spec=dict(meta.get(DRAFT_STRATEGY_SPEC_FIELD) or {}),
            answers=tuple(
                InterviewAnswer.from_payload(raw) for raw in (meta.get(DRAFT_ANSWERS_FIELD) or [])
            ),
            brief_token=(str(meta["brief_token"]) if meta.get("brief_token") is not None else None),
            launched_campaign_id=(
                str(meta[LAUNCHED_CAMPAIGN_ID_FIELD])
                if meta.get(LAUNCHED_CAMPAIGN_ID_FIELD) is not None
                else None
            ),
            launch_error=(
                str(meta[LAUNCH_ERROR_FIELD]) if meta.get(LAUNCH_ERROR_FIELD) is not None else None
            ),
        )


def _acceptance_criteria_for(kind: CampaignKind, spec: Mapping[str, Any]) -> list[dict[str, str]]:
    """Per-requirement acceptance criteria for the brief (§6.2).

    Kept deliberately small: each answered required field becomes one criterion
    the judge will hold the campaign to. Where the spec carries a freeform
    ``criteria`` list (alpha), each entry is pinned individually.
    """
    criteria: list[dict[str, str]] = []
    raw_criteria = spec.get("criteria")
    if isinstance(raw_criteria, list):
        for entry in raw_criteria:
            criteria.append({"requirement": str(entry), "acceptance": str(entry)})
    elif isinstance(raw_criteria, str) and raw_criteria.strip():
        criteria.append({"requirement": raw_criteria, "acceptance": raw_criteria})
    # kind='strategy' carries its custom requirements as the ``requirements`` list
    # on the StrategySpec; each becomes an acceptance criterion the judge holds
    # the strategy to (dag_strategy.interpret_spec makes them testable).
    if kind is CampaignKind.STRATEGY:
        raw_requirements = spec.get("requirements")
        if isinstance(raw_requirements, list):
            for entry in raw_requirements:
                criteria.append({"requirement": str(entry), "acceptance": str(entry)})
    goal = spec.get("goal") or spec.get("description") or spec.get("objective")
    if isinstance(goal, str) and goal.strip():
        criteria.append({"requirement": goal, "acceptance": f"campaign delivers: {goal}"})
    return criteria


def _is_present(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict)):
        return bool(value)
    return value is not None


def _time_axis_ack_prompt(time_axis: Mapping[str, Any]) -> str:
    """Build the time_axis_ack prompt, literally stating horizon/bar_frequency."""
    return (
        f"This worldview's prediction horizon is {time_axis['horizon']} and its "
        f"input bar frequency is {time_axis['bar_frequency']}. Confirm these are "
        "correct for this campaign by answering 'confirmed', or answer "
        "'needs_change' if the user wants a different horizon or bar frequency."
    )


def _time_axis_ack_expected_value(time_axis: Mapping[str, Any]) -> str:
    """Composite value a 'confirmed' answer must equal to satisfy the question.

    Embedding the acknowledged horizon/bar_frequency in the stored answer value
    itself (rather than a separate field) is what makes staleness detection
    possible with no schema change: if the worldview's time axis later differs
    from what was embedded, the comparison in ``open_question_ids`` stops
    matching and the question reopens.
    """
    return f"confirmed:horizon={time_axis['horizon']};bar_frequency={time_axis['bar_frequency']}"


def _validate_time_axis_ack(value: Any, time_axis: Mapping[str, Any], worldview_id: str) -> str:
    """Validate a raw ``time_axis_ack`` answer, returning the stored composite.

    ``"needs_change"`` must not complete the question — it raises so the answer
    is never merged into ``self.answers`` (finding pattern shared with
    ``_validate_target_loops``: bad values fail loudly at interview time).
    """
    normalized = str(value).strip().lower()
    if normalized == "needs_change":
        raise DraftError(
            _ERR_INVALID_SPEC,
            "time_axis_ack='needs_change' does not complete the interview. Call "
            f"worldview(action='update', id={worldview_id!r}, horizon=..., "
            "bar_frequency=...) to change the worldview's time axis (or create a "
            "new worldview), then re-answer time_axis_ack with 'confirmed' once "
            "the user agrees with the (possibly updated) values.",
        )
    if normalized != "confirmed":
        raise DraftError(
            _ERR_INVALID_SPEC,
            f"time_axis_ack must be 'confirmed' or 'needs_change' (got {value!r})",
        )
    return _time_axis_ack_expected_value(time_axis)


def _validate_target_loops(value: Any) -> int:
    """Parse ``target_loops`` as an int in [1, 100] or raise INVALID_SPEC.

    Free-text answer content is user-controlled; a bad value must fail loudly at
    interview time rather than silently defaulting at launch (finding #10).
    """
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        raise DraftError(
            _ERR_INVALID_SPEC,
            f"target_loops must be an integer in [{_ML_TARGET_LOOPS_MIN}, "
            f"{_ML_TARGET_LOOPS_MAX}] (got {value!r})",
        ) from None
    if not (_ML_TARGET_LOOPS_MIN <= parsed <= _ML_TARGET_LOOPS_MAX):
        raise DraftError(
            _ERR_INVALID_SPEC,
            f"target_loops must be an integer in [{_ML_TARGET_LOOPS_MIN}, "
            f"{_ML_TARGET_LOOPS_MAX}] (got {parsed})",
        )
    return parsed


# Optional launch-bound knobs a draft ``launch_spec`` may carry to override the
# launch-surface defaults. They are NOT interview questions — they are
# pass-through bounds, validated at seed time so a bad value fails loudly at
# draft creation rather than silently defaulting at launch (mirrors
# ``_validate_target_loops``).
_ALPHA_LAUNCH_BOUND_FIELDS: Final[tuple[str, ...]] = ("max_loops", "target_accepted_count")
_ML_LAUNCH_BOUND_FIELDS: Final[tuple[str, ...]] = ("max_days_per_experiment",)
_MAX_LOOPS_MIN: Final[int] = 1
_MAX_LOOPS_MAX: Final[int] = 1_000_000


def _validate_launch_bound(field_name: str, value: Any) -> int:
    """Parse a launch bound as a positive int or raise INVALID_SPEC.

    ``max_loops`` must be in ``[1, 1_000_000]``; ``target_accepted_count`` and
    ``max_days_per_experiment`` must be ``>= 1``. Only frequency-independent
    validation belongs here: this process cannot load a worldview, so it cannot
    derive the ``max_days_per_experiment`` ceiling (a bar budget converted at the
    worldview's ``bar_frequency``). That bound is checked once, at the server
    launch route.
    """
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        raise DraftError(
            _ERR_INVALID_SPEC,
            f"{field_name} must be a positive integer (got {value!r})",
        ) from None
    if field_name == "max_loops" and not (_MAX_LOOPS_MIN <= parsed <= _MAX_LOOPS_MAX):
        raise DraftError(
            _ERR_INVALID_SPEC,
            f"max_loops must be an integer in [{_MAX_LOOPS_MIN}, {_MAX_LOOPS_MAX}] (got {parsed})",
        )
    if field_name == "target_accepted_count" and parsed < 1:
        raise DraftError(
            _ERR_INVALID_SPEC,
            f"target_accepted_count must be an integer >= 1 (got {parsed})",
        )
    if field_name == "max_days_per_experiment" and parsed < 1:
        raise DraftError(
            _ERR_INVALID_SPEC,
            f"max_days_per_experiment must be an integer >= 1 (got {parsed})",
        )
    return parsed


def _launch_bound_fields_for(kind: CampaignKind) -> tuple[str, ...]:
    if kind is CampaignKind.ALPHA:
        return _ALPHA_LAUNCH_BOUND_FIELDS
    if kind is CampaignKind.ML:
        return _ML_LAUNCH_BOUND_FIELDS
    return ()


def resolve_launch_bound_overrides(
    kind: CampaignKind, launch_spec: Optional[Mapping[str, Any]]
) -> dict[str, int]:
    """Validate and extract launch bounds for the given campaign kind.

    Shared by ``_seed_spec`` (bare-call draft creation, seeded onto
    ``draft.spec``) and the confirm-time override path in
    ``tools_campaigns.start_research_campaign`` (applied directly at launch,
    bypassing ``draft.spec``/``brief_token`` entirely) so both call sites
    validate identically via ``_validate_launch_bound`` instead of drifting.
    Absent bounds return an empty mapping — the caller decides the default.
    """
    if not launch_spec:
        return {}
    overrides: dict[str, int] = {}
    for bound_key in _launch_bound_fields_for(kind):
        bound_value = launch_spec.get(bound_key)
        if bound_value is not None:
            overrides[bound_key] = _validate_launch_bound(bound_key, bound_value)
    return overrides


# Detection of a launch bound the caller stated in interview PROSE but never
# supplied on the structured ``launch_spec``.
#
# The alpha ``criteria`` question actively invites this ("...or accepted-alpha
# count?", alpha_launch_preflight._QUESTIONS_BY_FIELD), and prose answers are
# recorded verbatim as the campaign's acceptance criteria by
# ``_acceptance_criteria_for``. Nothing reads a bound back out of that prose, so
# before this check a campaign could run with the launch default while its own
# recorded acceptance criteria asserted a different number, with nothing raised.
# That is the silent substitution the Technical Quality Charter forbids.
#
# The regex deliberately requires the caller to have named the bound field
# itself (``max_loops``, ``max loops``, ``target accepted count``, ...) followed
# by a number. A bare "run 8 loops" is NOT matched: this check must never turn a
# vague sentence into a hard launch failure. Narrow and loud beats broad and
# guessy — a missed prose bound is the pre-existing behaviour, whereas a false
# positive would block a legitimate launch.
_STATED_BOUND_RES: Final[dict[str, re.Pattern[str]]] = {
    bound_field: re.compile(
        # Name, an optional bare separator, the integer, and then END OF CLAUSE.
        # "max_loops 8" / "max loops: 8" match. Two kinds of non-assertion do
        # NOT, and both were constructed against this pattern rather than
        # imagined:
        #   "max_loops should be higher than 8"          -- intervening words
        #   "last campaign's max_loops 8 config wasted"  -- number modifies a noun
        # The trailing-delimiter requirement is what rejects the second: a stated
        # bound ends its clause, a retrospective mention keeps going. False
        # positives are the asymmetric risk here because this HARD-BLOCKS a
        # launch, whereas a missed prose bound is only the pre-existing
        # behaviour, so the pattern is deliberately biased toward missing.
        r"\b" + bound_field.replace("_", r"[\s_]") + r"\b\s*[:=]?\s*(\d{1,7})\s*(?=[,.;:)\]]|$)",
        re.IGNORECASE | re.MULTILINE,
    )
    for bound_field in (*_ALPHA_LAUNCH_BOUND_FIELDS, *_ML_LAUNCH_BOUND_FIELDS)
}


@dataclass(frozen=True)
class StatedBoundDivergence:
    """A launch bound asserted in prose that does not match the executed value."""

    field: str
    stated: int
    # ``None`` means the launch applies no bound at all (unbounded), which is a
    # divergence from any stated number, not an absence of one.
    effective: int | None


def stated_launch_bound_divergences(
    kind: CampaignKind,
    spec: Mapping[str, Any],
    effective_bounds: Mapping[str, int | None],
) -> tuple[StatedBoundDivergence, ...]:
    """Return bounds the spec's prose asserts that the launch will not honour.

    ``effective_bounds`` is what the launch is actually about to execute with
    (structured override, seeded spec value, or launch-surface default) keyed by
    the bound field name. Only free-text spec values are scanned; a structured
    value for the same field is the authoritative answer, never prose about it.
    """
    divergences: list[StatedBoundDivergence] = []
    for bound_field in _launch_bound_fields_for(kind):
        if bound_field not in effective_bounds:
            continue
        # Present-but-None means the launch applies NO bound (ML's
        # max_days_per_experiment is unbounded when omitted -- there is no
        # literal default). A number stated in prose therefore still diverges:
        # None never equals an int.
        effective = effective_bounds[bound_field]
        pattern = _STATED_BOUND_RES[bound_field]
        for key, value in sorted(spec.items()):
            # A structured answer for this very field is not prose about it.
            if key == bound_field or not isinstance(value, str):
                continue
            for match in pattern.finditer(value):
                stated = int(match.group(1))
                if stated != effective:
                    divergences.append(
                        StatedBoundDivergence(
                            field=bound_field,
                            stated=stated,
                            effective=None if effective is None else int(effective),
                        )
                    )
    return tuple(divergences)


def raise_on_stated_bound_divergence(
    kind: CampaignKind,
    spec: Mapping[str, Any],
    effective_bounds: Mapping[str, int | None],
) -> None:
    """Fail loudly when recorded intent and the executed launch config disagree."""
    divergences = stated_launch_bound_divergences(kind, spec, effective_bounds)
    if not divergences:
        return
    detail = "; ".join(
        f"{d.field}: your answers state {d.stated}, this launch would use "
        f"{'no bound (unbounded)' if d.effective is None else d.effective}"
        for d in divergences
    )
    remedy = ", ".join(f'"{d.field}": {d.stated}' for d in divergences)
    raise DraftError(
        _ERR_INVALID_SPEC,
        f"launch bound stated in the interview answers is not the bound this "
        f"campaign would run with ({detail}). Launch bounds are structured "
        f"fields, not prose: re-confirm with launch_spec={{{remedy}}}, or "
        f"restate the answer without the number.",
    )


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse_iso(value: str) -> datetime:
    text = value.rstrip("Z")
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


class CampaignDraftStore:
    """Draft persistence + interview state machine over the job store.

    Wraps the autoresearch meta methods on :class:`rivus.job_store.RivusJobStore`
    so drafts share the launched-campaign namespace (§13.3). All time is
    injected via ``now_fn`` so expiry is testable with a frozen clock.
    """

    def __init__(self, job_store: Any, now_fn: Any = _now_iso) -> None:
        self._store = job_store
        self._now_fn = now_fn

    # -- lookup ------------------------------------------------------------

    def get_draft(self, campaign_id: str) -> Optional[CampaignDraft]:
        """Return the draft for ``campaign_id``, or ``None`` if absent/expired."""
        meta = self._store.get_autoresearch_meta(campaign_id)
        if not meta or not meta.get(DRAFT_FLAG_FIELD):
            return None
        draft = CampaignDraft.from_meta(meta)
        if self._is_expired(draft):
            return None
        return draft

    @staticmethod
    def _open_draft_id(user_id: str, kind: CampaignKind, worldview_id: str) -> str:
        """Deterministic draft id for the single open (user, kind, worldview) draft.

        Deriving the id from the tuple (rather than a random uuid) is the fix for
        the scan-then-create TOCTOU race (reviewer finding #6): two concurrent
        bare ``start`` calls compute the SAME id and therefore create/read the
        SAME store row — the store's last-writer-wins on an identical seed is a
        no-op, so no duplicate draft can exist. It also naturally covers the
        READY_FOR_CONFIRMATION state: dedup is id-based and state-agnostic while
        the draft is open; only expiry or a launch (which stamps
        ``launched_campaign_id`` via ``RivusJobStore.cas_set_launched_campaign_id``)
        frees the id.
        """
        material = f"{user_id}\x00{kind.value}\x00{worldview_id}"
        digest = hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]
        return f"{_DRAFT_ID_PREFIX}{digest}"

    def _is_expired(self, draft: CampaignDraft) -> bool:
        """Pure predicate: has ``draft`` crossed its TTL? No side effects.

        Deliberately telemetry-free. This method is called on every read
        (``get_draft`` is polled repeatedly by resume-by-id / submit_answers /
        status checks in ``tools_campaigns.py``), so emitting a funnel event
        here would count one abandonment N times. The single ``expired`` event
        is emitted from ``start_or_resume`` at the one call site that mutates
        the expired slot exactly once (see there).
        """
        return _parse_iso(self._now_fn()) >= _parse_iso(draft.expires_at)

    @staticmethod
    def _is_open_mid_interview(draft: CampaignDraft) -> bool:
        """True for a draft still in the pre-launch interview (never QUEUED)."""
        return draft.launched_campaign_id is None and draft.state in (
            DraftState.INTERVIEW,
            DraftState.READY_FOR_CONFIRMATION,
        )

    # -- mutation ----------------------------------------------------------

    def start_or_resume(
        self,
        *,
        user_id: str,
        kind: CampaignKind,
        worldview_id: str,
        time_axis: Mapping[str, Any],
        launch_spec: Optional[Mapping[str, Any]] = None,
    ) -> CampaignDraft:
        """Return the existing open draft, or mint a fresh one.

        Idempotent per (user, kind, worldview) (§15.4) via the deterministic
        open-draft id: a bare ``start`` returns the existing INTERVIEW /
        READY_FOR_CONFIRMATION draft unchanged. Once a draft launches (its id is
        rebound to ``launched_campaign_id``) or expires, a fresh call mints a new
        draft under the same deterministic id.
        """
        if not worldview_id:
            raise DraftError(_ERR_INVALID_SPEC, "worldview_id is required")

        draft_id = self._open_draft_id(user_id, kind, worldview_id)
        existing_meta = self._store.get_autoresearch_meta(draft_id)
        # ``slot_reusable`` means the deterministic-id row is free to hold a new
        # open interview. A frozen (launched/QUEUED) draft is NOT reusable — the
        # confirmed brief stays pinned there (finding #4) and the new interview
        # is minted under a distinct id so both coexist.
        slot_reusable = True
        if existing_meta and existing_meta.get(DRAFT_FLAG_FIELD):
            existing = CampaignDraft.from_meta(existing_meta)
            frozen = (
                existing.launched_campaign_id is not None or existing.state is DraftState.QUEUED
            )
            if not frozen and not self._is_expired(existing):
                # Still-open, unexpired draft → dedup, return as-is.
                return existing
            if frozen:
                slot_reusable = False
            elif self._is_expired(existing) and self._is_open_mid_interview(existing):
                # Funnel telemetry: an open (never-launched) draft crossed its TTL
                # and is about to be reused/superseded below. This is the ONE point
                # that mutates the expired slot, so the ``expired`` event fires
                # exactly once per abandonment — not on every read of the expired
                # draft (``_is_expired`` is a pure predicate polled repeatedly).
                # Best-effort; never affects control flow.
                record_campaign_interview(existing.kind.value, CampaignInterviewStage.EXPIRED)
            # (expired open draft → reuse the slot in place)

        now = self._now_fn()
        expires = (_parse_iso(now) + timedelta(days=_DRAFT_TTL_DAYS)).strftime(
            "%Y-%m-%dT%H:%M:%S.%fZ"
        )
        seed_spec = self._seed_spec(kind, launch_spec)
        strategy_spec = self._seed_strategy_spec(kind, launch_spec)
        fresh_id = draft_id if slot_reusable else f"{_DRAFT_ID_PREFIX}{uuid.uuid4().hex[:12]}"
        draft = CampaignDraft(
            campaign_id=fresh_id,
            user_id=user_id,
            kind=kind,
            worldview_id=worldview_id,
            state=DraftState.INTERVIEW,
            created_at=now,
            expires_at=expires,
            spec=seed_spec,
            strategy_spec=strategy_spec,
        )
        # Seeding may already complete the interview (a full launch_spec).
        draft = self._recompute_state(draft, time_axis)
        if fresh_id == draft_id:
            if existing_meta:
                # Reuse path: the deterministic slot holds an EXPIRED open draft
                # (the only way ``existing_meta`` is truthy here — a still-open,
                # unexpired draft already returned above, and a frozen one made
                # ``slot_reusable=False`` so ``fresh_id != draft_id``). An expired
                # open draft was never launched, so overwriting it in place is
                # correct and carries no duplicate-launch risk.
                #
                # RESIDUAL TOCTOU (accepted, not fixed): the expired-slot check
                # above and this unconditional ``update_autoresearch_meta`` are
                # not atomic. Two concurrent ``start_or_resume`` calls on the same
                # expired slot can both pass the ``_is_expired`` check and both
                # overwrite; the later write clobbers the earlier caller's fresh
                # draft state. This is benign — both drafts are brand-new empty
                # interviews under the same deterministic id with no launch yet,
                # so at most one interview's opening seed is lost, never a launched
                # campaign (the launch marker is protected by the set-once CAS in
                # ``cas_set_launched_campaign_id``). A fully atomic fix would need
                # a conditional-replace-if-expired primitive; deferred as the blast
                # radius is a lost empty seed, not a duplicate or lost launch. Same
                # rigor as the residual-race notes near ``_launch_confirmed_campaign``.
                self._store.update_autoresearch_meta(draft.campaign_id, draft.to_meta())
            else:
                # Create path: the deterministic slot was empty on our read. Use
                # the atomic create-if-absent primitive (RV-jobstore-conditional-
                # create-d533 AC1/AC3) instead of an unconditional create — if a
                # concurrent session created/froze the slot since our read, this
                # loses and returns False rather than silently overwriting it.
                created = self._store.create_autoresearch_job_if_absent(
                    draft.campaign_id, draft.to_meta()
                )
                if not created:
                    winner_meta = self._store.get_autoresearch_meta(draft_id)
                    if winner_meta is None:
                        raise RuntimeError(
                            f"create_autoresearch_job_if_absent reported an existing row "
                            f"for {draft_id!r} but get_autoresearch_meta returned None"
                        )
                    winner = CampaignDraft.from_meta(winner_meta)
                    logger.warning(
                        "campaign_draft_slot_created_concurrently",
                        extra={
                            "campaign_id": draft_id,
                            "launched_campaign_id": winner.launched_campaign_id,
                            "state": winner.state.value,
                        },
                    )
                    return winner
        else:
            # Distinct random id — no overwrite target, plain create.
            self._store.create_autoresearch_job(draft.campaign_id, draft.to_meta())
        logger.info(
            "campaign_draft_created",
            extra={
                "campaign_id": draft.campaign_id,
                "kind": draft.kind.value,
                "worldview_id": draft.worldview_id,
                "state": draft.state.value,
            },
        )
        # Funnel telemetry: a fresh draft was minted (not a dedup resume — those
        # early-returned above). Best-effort; never affects the return.
        record_campaign_interview(draft.kind.value, CampaignInterviewStage.STARTED)
        return draft

    @staticmethod
    def _required_fields_for(kind: CampaignKind) -> tuple[str, ...]:
        if kind is CampaignKind.ALPHA:
            return _ALPHA_REQUIRED_FIELDS
        if kind is CampaignKind.ML:
            return _ML_REQUIRED_FIELDS
        return _STRATEGY_REQUIRED_FIELDS

    @staticmethod
    def _seed_spec(kind: CampaignKind, launch_spec: Optional[Mapping[str, Any]]) -> dict[str, Any]:
        if not launch_spec:
            return {}
        allowed = CampaignDraftStore._required_fields_for(kind)
        seed: dict[str, Any] = {}
        for key in allowed:
            value = launch_spec.get(key)
            if key == "target_loops" and value is not None:
                # Validate the seeded loop budget the same way answered values are
                # (finding #10 — no silent fallback on user-supplied specs).
                seed[key] = str(_validate_target_loops(value))
            elif key == "capital" and value is not None:
                # Capital may arrive as a number in a full StrategySpec; normalise
                # to its string form so the answered/seeded shapes match.
                seed[key] = str(value)
            elif isinstance(value, str) and value.strip():
                seed[key] = value.strip()
            elif isinstance(value, list) and value:
                seed[key] = value
        # Optional launch bounds are seeded regardless of the per-kind allowed
        # research-brief fields: they are pass-through knobs, not interview
        # questions, so they never affect draft completeness. An explicit value
        # is validated (positive int in range) and preserved for the launch site
        # to forward; an absent value simply defaults at launch.
        seed.update(resolve_launch_bound_overrides(kind, launch_spec))
        return seed

    @staticmethod
    def _seed_strategy_spec(
        kind: CampaignKind, launch_spec: Optional[Mapping[str, Any]]
    ) -> dict[str, Any]:
        """Preserve the full raw StrategySpec dict for kind='strategy'.

        The strategy interview only confirms objective/capital; the rest of the
        spec (signal_sources, portfolio, risk, gates, requirements, …) must reach
        dag_strategy verbatim, so the whole launch_spec is stored separately.
        """
        if kind is not CampaignKind.STRATEGY or not launch_spec:
            return {}
        return dict(launch_spec)

    def answer(
        self,
        campaign_id: str,
        answers: list[InterviewAnswer],
        time_axis: Mapping[str, Any],
    ) -> CampaignDraft:
        """Record interview answers and advance the draft state (§6.1).

        Refuses to mutate a draft that has already launched (state ``QUEUED`` or
        ``launched_campaign_id`` set) so the confirmed brief stays pinned in the
        audit log (finding #4, §6.2).
        """
        draft = self.get_draft(campaign_id)
        if draft is None:
            raise DraftError(_ERR_NOT_FOUND, f"No interview draft {campaign_id!r}")
        if draft.state is DraftState.QUEUED or draft.launched_campaign_id is not None:
            raise DraftError(
                _ERR_INVALID_SPEC,
                "This campaign has already been confirmed and launched; its "
                "interview is frozen and cannot be edited",
            )

        valid_ids = {q.question_id: q for q in draft.required_questions(time_axis)}
        validated: list[InterviewAnswer] = []
        for answer in answers:
            question = valid_ids.get(answer.question_id)
            if question is None:
                raise DraftError(
                    _ERR_INVALID_SPEC,
                    f"Unknown question_id {answer.question_id!r} for kind {draft.kind.value!r}",
                )
            if question.rejects_inferred and answer.provenance is ProvenanceKind.AGENT_INFERRED:
                raise DraftError(
                    _ERR_PROVENANCE_REJECTED,
                    f"Question {answer.question_id!r} is capital/risk-tagged and "
                    "rejects AGENT_INFERRED provenance — ask the user for their "
                    "actual answer",
                )
            if answer.provenance is ProvenanceKind.USER_VERBATIM and not (
                answer.user_quote and answer.user_quote.strip()
            ):
                raise DraftError(
                    _ERR_INVALID_SPEC,
                    f"Answer to {answer.question_id!r} claims USER_VERBATIM "
                    "provenance but carries no user_quote",
                )
            # No silent fallback on free-text loop budgets (finding #10): validate
            # target_loops as an int in range at interview time, not at launch.
            if answer.question_id == "target_loops":
                _validate_target_loops(answer.answer)
            elif answer.question_id == _TIME_AXIS_ACK_QUESTION_ID:
                # Rewrite the stored value to the composite encoding so
                # open_question_ids can later detect staleness (§ module
                # docstring). A 'needs_change' answer raises and is never merged.
                encoded = _validate_time_axis_ack(answer.answer, time_axis, draft.worldview_id)
                answer = replace(answer, answer=encoded)
            validated.append(answer)

        merged = self._merge_answers(draft.answers, validated)
        updated = replace(draft, answers=merged)
        updated = self._recompute_state(updated, time_axis)
        self._persist(updated)
        logger.info(
            "campaign_draft_answered",
            extra={
                "campaign_id": updated.campaign_id,
                "answered_question_ids": sorted(a.question_id for a in answers),
                "state": updated.state.value,
                "spec_hash": updated.spec_hash(),
            },
        )
        return updated

    @staticmethod
    def _merge_answers(
        existing: tuple[InterviewAnswer, ...], incoming: list[InterviewAnswer]
    ) -> tuple[InterviewAnswer, ...]:
        by_id: dict[str, InterviewAnswer] = {a.question_id: a for a in existing}
        for answer in incoming:
            by_id[answer.question_id] = answer
        return tuple(by_id[k] for k in sorted(by_id))

    def _recompute_state(self, draft: CampaignDraft, time_axis: Mapping[str, Any]) -> CampaignDraft:
        """Move INTERVIEW→READY_FOR_CONFIRMATION when complete; mint token.

        A spec change (fewer answers than before, or a different resolved spec)
        that leaves the draft incomplete drops it back to INTERVIEW and clears
        the token (§6.2 — spec edit invalidates and reopens). A worldview time
        axis change after a ``time_axis_ack`` answer was recorded has the same
        effect: it goes stale (module docstring) and reopens the interview.
        """
        if draft.is_complete(time_axis):
            token = draft.compute_brief_token()
            return replace(
                draft,
                state=DraftState.READY_FOR_CONFIRMATION,
                brief_token=token,
            )
        return replace(draft, state=DraftState.INTERVIEW, brief_token=None)

    def _persist(self, draft: CampaignDraft) -> None:
        self._store.update_autoresearch_meta(draft.campaign_id, draft.to_meta())

    def confirm(
        self, campaign_id: str, brief_token: str, time_axis: Mapping[str, Any]
    ) -> CampaignDraft:
        """Validate the confirmation token and move the draft to QUEUED (§6.2).

        A blind ``confirmed=true`` (empty or stale token) raises
        ``USER_CONFIRMATION_REQUIRED``. On success the draft is marked QUEUED so
        a retry does not re-launch (the tool layer treats QUEUED as launched).

        A draft can sit in ``READY_FOR_CONFIRMATION`` for an arbitrary amount of
        time before the caller sends ``confirmed=true`` — long enough for the
        worldview's horizon/bar_frequency to have changed since ``time_axis_ack``
        was answered. Re-checking ``is_complete(time_axis)`` here (not just
        trusting the persisted ``state``) is what makes the module docstring's
        staleness guarantee hold at the one call site that actually launches a
        campaign, not only at ``answer``/``start_or_resume``.
        """
        draft = self.get_draft(campaign_id)
        if draft is None:
            raise DraftError(_ERR_NOT_FOUND, f"No interview draft {campaign_id!r}")
        if draft.state is DraftState.QUEUED:
            return draft
        if draft.state is not DraftState.READY_FOR_CONFIRMATION:
            raise DraftError(
                _ERR_USER_CONFIRMATION_REQUIRED,
                "Interview is not complete — answer all required questions first",
            )
        if not draft.is_complete(time_axis):
            reopened = self._recompute_state(draft, time_axis)
            self._persist(reopened)
            logger.warning(
                "campaign_draft_time_axis_stale_at_confirm",
                extra={"campaign_id": draft.campaign_id},
            )
            raise DraftError(
                _ERR_USER_CONFIRMATION_REQUIRED,
                "The worldview's horizon/bar_frequency changed since this "
                "campaign's time_axis_ack was confirmed; the interview has "
                "reopened — answer time_axis_ack again before launch",
            )
        expected = draft.compute_brief_token()
        if not brief_token or brief_token != expected or brief_token != draft.brief_token:
            raise DraftError(
                _ERR_USER_CONFIRMATION_REQUIRED,
                "confirmed=true requires the current brief_token from the "
                "compiled brief; relay the brief to the user and retry with it",
            )
        queued = replace(draft, state=DraftState.QUEUED)
        self._persist(queued)
        logger.info(
            "campaign_draft_confirmed",
            extra={
                "campaign_id": queued.campaign_id,
                "spec_hash": queued.spec_hash(),
                "brief_token": queued.brief_token,
            },
        )
        # Funnel telemetry: the interview reached QUEUED for the first time. The
        # idempotent re-confirm path returns early above, so this fires once per
        # draft. Best-effort; never affects the return.
        record_campaign_interview(queued.kind.value, CampaignInterviewStage.CONFIRMED)
        return queued

    def mark_launched_for_test(self, campaign_id: str, launched_campaign_id: str) -> None:
        """Record the launched campaign id on the draft meta for audit — TEST ONLY.

        Freezes the draft (see :meth:`answer`) — the confirmed brief stays
        pinned to exactly what launched.

        MUST NOT be called from production code paths. This does an UNCONDITIONAL
        ``update_autoresearch_meta`` of ``launched_campaign_id`` — the exact field
        the set-once CAS (``RivusJobStore.cas_set_launched_campaign_id``, added in
        RV-jobstore-conditional-create-d533) protects against double-launch races.
        Using it in production would bypass that CAS and reintroduce the
        duplicate-launch window it was built to close. Production launch code sets
        the marker exclusively through ``cas_set_launched_campaign_id``. This helper
        exists solely so tests can fabricate a frozen-draft fixture state directly.
        """
        self._store.update_autoresearch_meta(
            campaign_id, {LAUNCHED_CAMPAIGN_ID_FIELD: launched_campaign_id}
        )
        logger.info(
            "campaign_draft_launched",
            extra={
                "campaign_id": campaign_id,
                "launched_campaign_id": launched_campaign_id,
            },
        )
