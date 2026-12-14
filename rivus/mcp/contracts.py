"""ADR-031 MCP-first catalog contracts.

Single source of truth for the hosted MCP catalog's typed surface:

- ``SCHEMA_VERSION`` — the envelope schema version.
- ``ErrorCode`` — the exhaustive error/blocker code enum (design §10).
- Lifecycle state StrEnums (campaign, loop, ml model, strategy).
- ``CampaignKind`` — alias of the canonical ``rivus.campaign_mode.CampaignMode``
  (never a duplicated allowlist).
- ``Blocker`` / ``NextAction`` frozen dataclasses and the ``ok_envelope`` /
  ``error_envelope`` builders that produce the new ADR-031 response shape.
- ``GUIDE_TOPICS`` / guide-ownership registry and the live + designed tool-name
  registries used by the CI guide-sync test.

Every hosted tool — new and legacy alike — returns the ADR-031 envelope
(Spec 008 completed the migration; the ``{"status": ...}`` shape is gone).
This module is import-light on purpose — it re-exports ``CampaignMode`` so
callers have one canonical campaign-kind enum.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any, Final

from pydantic import BaseModel, ConfigDict

from flow_framework.v3.config import KNOWN_CONFIG_FIELDS
from rivus.campaign_mode import CampaignMode

# ---------------------------------------------------------------------------
# Envelope
# ---------------------------------------------------------------------------

# Only ever increments on breaking shape changes (design §10). Fields are added,
# never repurposed, so generic integrations that hard-code shapes keep working.
SCHEMA_VERSION: Final[int] = 1


# ---------------------------------------------------------------------------
# Error / blocker codes — exhaustive (design §10)
# ---------------------------------------------------------------------------


class ErrorCode(StrEnum):
    """The single canonical error/blocker code enum.

    This list is exhaustive, not illustrative — the CI guide-sync test checks
    every error/blocker code named in a guide against these members. Adding a
    code means adding it here first.
    """

    AUTH_REQUIRED = "AUTH_REQUIRED"
    NEEDS_INTERVIEW = "NEEDS_INTERVIEW"
    USER_CONFIRMATION_REQUIRED = "USER_CONFIRMATION_REQUIRED"
    ANSWER_PROVENANCE_REJECTED = "ANSWER_PROVENANCE_REJECTED"
    GATE_FAILED = "GATE_FAILED"
    HUMAN_APPROVAL_REQUIRED = "HUMAN_APPROVAL_REQUIRED"
    QUOTA_EXCEEDED = "QUOTA_EXCEEDED"
    TIER_NOT_ALLOWED = "TIER_NOT_ALLOWED"
    TIER_NOT_ENABLED = "TIER_NOT_ENABLED"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    NOT_FOUND = "NOT_FOUND"
    TICKET_EXPIRED = "TICKET_EXPIRED"
    OWNERSHIP_MISMATCH = "OWNERSHIP_MISMATCH"
    INVALID_SPEC = "INVALID_SPEC"
    WORKER_UNAVAILABLE = "WORKER_UNAVAILABLE"
    POSITIONS_NOT_FLAT = "POSITIONS_NOT_FLAT"
    SYNC_STALE = "SYNC_STALE"
    RISK_HALT = "RISK_HALT"
    # General-purpose codes added by the ADR-031 envelope migration (Spec 008)
    # so every legacy error path maps onto a canonical code. Transport and
    # HTTP-layer failures are ``API_UNAVAILABLE`` (retryable at the caller's
    # discretion); a server-side error with no more specific code is
    # ``INTERNAL_ERROR``; a payload that is well-formed JSON but the wrong
    # shape for the endpoint is ``INVALID_REQUEST``.
    API_UNAVAILABLE = "API_UNAVAILABLE"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    INVALID_REQUEST = "INVALID_REQUEST"


# ---------------------------------------------------------------------------
# Lifecycle state machines (design §5)
# ---------------------------------------------------------------------------


class AnswerProvenance(StrEnum):
    """Provenance an agent declares per interview answer (design §6.1).

    Contracts-only in Phase 1 (the interview state machine lands in Phase 2);
    defined here because the guides already reference these values and the CI
    sync test needs a typed source to tell them apart from error/blocker codes.
    """

    USER_VERBATIM = "USER_VERBATIM"
    USER_CONFIRMED = "USER_CONFIRMED"
    AGENT_INFERRED = "AGENT_INFERRED"


class CampaignState(StrEnum):
    """Campaign lifecycle, shared across alpha / ml / strategy families."""

    INTERVIEW = "INTERVIEW"
    READY_FOR_CONFIRMATION = "READY_FOR_CONFIRMATION"
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUSPENDED = "SUSPENDED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    STOPPED = "STOPPED"


class LoopStage(StrEnum):
    """Stage of one research loop inside a RUNNING campaign."""

    HYPOTHESIZING = "HYPOTHESIZING"
    IMPLEMENTING = "IMPLEMENTING"
    EVALUATING = "EVALUATING"
    JUDGED = "JUDGED"


class StrategyLifecycleState(StrEnum):
    """Strategy registry-record lifecycle stage (ADR amending ADR-031, ADR-106).

    Exactly 4 values. The IS/OOS gate distinction and the pre-deploy
    draft/backtesting split are no longer surfaced at this level — see
    ``StrategyCampaignStage`` for the research-campaign vocabulary that still
    tracks that progression in campaign meta, a separate system entirely.
    ``PAUSED``/``REJECTED`` are gone: a paused deploy is ``PAPER``/``LIVE`` with
    ``StrategyRunState.STOPPED``; a rejected campaign candidate is ``RETIRED``.
    """

    BACKTEST = "BACKTEST"
    PAPER = "PAPER"
    LIVE = "LIVE"
    RETIRED = "RETIRED"


class StrategyRunState(StrEnum):
    """Whether a strategy's engine/backtest is actually active right now.

    Orthogonal to ``StrategyLifecycleState`` (stage) — computed by a separate,
    explicitly-named function over pre-fetched evidence, never inside
    ``derive_lifecycle_state``. Distinguishes operator intent from liveness so
    a deliberately-paused strategy (``STOPPED``) is never conflated with a
    crashed one awaiting the ADR-115 watchdog (``RECOVERING``).

    ``RECOVERING`` does NOT unconditionally mean "auto-restart pending" — it
    means the newest engine's terminal status is one ADR-115's watchdog will
    actually take over (``interrupted``, today; see
    ``engine_desired_state.terminal_status_is_watchdog_resumable``).
    ``NEEDS_ATTENTION`` covers the remaining case: ``desired_state=running``
    paired with a terminal status the watchdog will never resume (e.g.
    ``failed``, ``cancelled``, ``completed``) — that stale operator intent has
    no auto-restart path and requires an explicit ``strategy_action(resume)``.
    """

    RUNNING = "RUNNING"
    STOPPED = "STOPPED"
    RECOVERING = "RECOVERING"
    IDLE = "IDLE"
    NEEDS_ATTENTION = "NEEDS_ATTENTION"


class StrategyCampaignStage(StrEnum):
    """Research-campaign progression toward a frozen strategy candidate.

    Written to campaign meta only (``dag_strategy._LIFECYCLE_STAGE_META_KEY``
    and the direct ``ctx.dag_state["lifecycle_state"]`` writes), never to the
    strategy registry record. Unchanged in vocabulary/semantics from the prior
    9-value ``StrategyLifecycleState`` minus the deploy states — kept as its
    own type so campaign progress and registry stage can never be conflated.
    """

    DRAFT = "DRAFT"
    BACKTESTING = "BACKTESTING"
    IS_PASSED = "IS_PASSED"
    OOS_VALIDATED = "OOS_VALIDATED"
    REJECTED = "REJECTED"


class BacktestProvenanceStatus(StrEnum):
    """Derived, read-time-only freshness of a backtest result's engine/strategy
    code-identity stamp against the CURRENT resolvable identity.

    FRESH: every compared leg (engine build hash, and strategy closure hash
    when the strategy class is resolvable) matches its current value.
    STALE: at least one compared leg's recorded hash differs from current.
    UNKNOWN: a recorded hash is absent (the job predates provenance stamping,
    or its leg was never resolvable) or the CURRENT hash could not be
    resolved (e.g. the strategy class isn't importable on this read path).

    Derived at read time from durable hash evidence, per ADR-111 — never
    persisted, never cached across requests. NEVER an input to
    ``rivus.strategy_lifecycle.derive_lifecycle_state`` / ``OOS_VALIDATED`` —
    this is carry-through provenance evidence, not a lifecycle or promotion
    gate (ADR-106 already removed threshold gating from that path; this does
    not reintroduce it under a new name).
    """

    FRESH = "FRESH"
    STALE = "STALE"
    UNKNOWN = "UNKNOWN"


def derive_backtest_provenance_leg(
    recorded_hash: str | None, current_hash: str | None
) -> BacktestProvenanceStatus:
    """Compare one provenance leg's recorded hash against its current value.

    Explicit branches only — a missing/None hash on either side is UNKNOWN,
    never a swallowed exception.
    """
    if recorded_hash is None or current_hash is None:
        return BacktestProvenanceStatus.UNKNOWN
    if recorded_hash == current_hash:
        return BacktestProvenanceStatus.FRESH
    return BacktestProvenanceStatus.STALE


_PROVENANCE_LEG_SEVERITY: Final[dict[BacktestProvenanceStatus, int]] = {
    BacktestProvenanceStatus.STALE: 2,
    BacktestProvenanceStatus.UNKNOWN: 1,
    BacktestProvenanceStatus.FRESH: 0,
}


def combine_backtest_provenance_legs(
    *legs: BacktestProvenanceStatus,
) -> BacktestProvenanceStatus:
    """Combine one or more leg verdicts: the least-trusted leg wins
    (STALE > UNKNOWN > FRESH)."""
    return max(legs, key=lambda leg: _PROVENANCE_LEG_SEVERITY[leg])


# Backtest result fields the engine emits on a 0-100 percentage scale
# (flow_framework/v3/engine/engine_result.py multiplies by 100), while
# ``PerformanceGates`` (rivus/strategy_spec/models.py) expresses every gate as
# a fraction of 1. Every consumer that compares one against the other must
# divide these fields by 100 first. Single source of truth — dag_strategy's
# gate evaluation and strategy_lifecycle's stored-gate-report evaluation both
# derive from this set; never redefine it locally (CLAUDE.md duplicated-
# allowlist rule).
PERCENTAGE_SCALE_BACKTEST_METRIC_KEYS: Final[frozenset[str]] = frozenset(
    {"win_rate", "total_return", "max_dd"}
)


# ---------------------------------------------------------------------------
# Canonical serialized ``_performance_gates`` schema
# ---------------------------------------------------------------------------


class GateValueKind(StrEnum):
    """Serialization format of one canonical ``_performance_gates`` value."""

    RATIO = "ratio"  # unitless number, e.g. 1.0 (sharpe, profit factor)
    PERCENT = "percent"  # percent-string, e.g. "15%" == fraction 0.15


@dataclass(frozen=True)
class PerformanceGateSpec:
    """One gate in the canonical serialized ``_performance_gates`` schema.

    ``canonical_key`` is the documented human-facing key (CLAUDE.md "Trading
    Config Standards"; percent gates carry percent-string values). ``legacy_key``
    is the ``_pct``-suffixed fraction-of-1 alias ``dag_strategy._gates_metadata``
    wrote before the schema normalization — identical to ``canonical_key`` for
    unitless gates. Legacy keys remain readable (records already registered in
    DynamoDB carry them) but are never written by any producer anymore. The
    legacy key is also, by construction, the matching
    ``rivus.strategy_spec.models.PerformanceGates`` field name — cross-checked
    by test, never redefined (CLAUDE.md duplicated-allowlist rule).
    """

    canonical_key: str
    legacy_key: str
    kind: GateValueKind


PERFORMANCE_GATE_SCHEMA: Final[tuple[PerformanceGateSpec, ...]] = (
    PerformanceGateSpec("min_oos_sharpe", "min_oos_sharpe", GateValueKind.RATIO),
    PerformanceGateSpec("min_oos_profit_factor", "min_oos_profit_factor", GateValueKind.RATIO),
    PerformanceGateSpec("min_oos_win_rate", "min_oos_win_rate_pct", GateValueKind.PERCENT),
    PerformanceGateSpec("min_oos_return_3m", "min_oos_return_3m_pct", GateValueKind.PERCENT),
    PerformanceGateSpec("max_oos_dd_3m", "max_oos_dd_3m_pct", GateValueKind.PERCENT),
    PerformanceGateSpec("max_oos_largest_loss", "max_oos_largest_loss_pct", GateValueKind.PERCENT),
    PerformanceGateSpec("min_recent_3m_sharpe", "min_recent_3m_sharpe", GateValueKind.RATIO),
    PerformanceGateSpec("min_recent_3m_return", "min_recent_3m_return_pct", GateValueKind.PERCENT),
    PerformanceGateSpec("max_recent_3m_dd", "max_recent_3m_dd_pct", GateValueKind.PERCENT),
)

# Non-gate keys documented inside ``_performance_gates`` blocks: the CLAUDE.md
# ``check_instructions`` field, plus the backtest-promote provenance keys
# ``rivus/routes/backtests.py`` writes (observed IS metrics + source pointers —
# recorded for humans, never evaluated as gates).
PERFORMANCE_GATES_METADATA_KEYS: Final[frozenset[str]] = frozenset(
    {
        "check_instructions",
        "source",
        "backtest_job_id",
        "metrics_basis",
        "sharpe",
        "max_dd",
        "total_return",
        "win_rate",
        "trades",
    }
)


def percent_string_to_fraction(value: str) -> Decimal:
    """Parse a canonical percent-string gate value: ``"15%"`` → ``Decimal("0.15")``.

    Accepts an optional sign (``"+5%"``, ``"-5%"``). Anything without a ``%``
    suffix or with a non-numeric magnitude raises ``ValueError`` — a bare
    number is ambiguous (15 vs 0.15) and must never be guessed at.
    """
    text = value.strip()
    if not text.endswith("%"):
        raise ValueError(f"not a percent-string (missing '%' suffix): {value!r}")
    magnitude = text[:-1].strip()
    try:
        return Decimal(magnitude) / Decimal("100")
    except InvalidOperation as exc:
        raise ValueError(f"unparseable percent-string: {value!r}") from exc


def fraction_to_percent_string(value: Decimal) -> str:
    """Render a fraction-of-1 gate value as the canonical percent-string.

    ``Decimal("0.15")`` → ``"15%"``. Exact inverse of
    ``percent_string_to_fraction`` for every canonical gate value.
    """
    scaled = value * Decimal("100")
    if scaled == scaled.to_integral_value():
        return f"{scaled.quantize(Decimal('1'))}%"
    return f"{scaled.normalize()}%"


class AlphaArtifactState(StrEnum):
    """Alpha artifact lifecycle (design §5 — exists, unchanged).

    Kept here as the typed source of the state names the alpha-mining guide's
    state machine references; acceptance is per-worldview ``alpha_criteria``.
    """

    PROPOSED = "PROPOSED"
    EVALUATING = "EVALUATING"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    ERROR = "ERROR"


class MlModelState(StrEnum):
    """ML model artifact lifecycle."""

    PROPOSED = "PROPOSED"
    TRAINING = "TRAINING"
    DIAGNOSING = "DIAGNOSING"
    REGISTERED = "REGISTERED"
    PROMOTED = "PROMOTED"
    REJECTED = "REJECTED"
    ARCHIVED = "ARCHIVED"


class MlIcDecayStatus(StrEnum):
    """Live IC-decay status recorded on a promoted model.

    Set by the IC-decay monitor when it measures a promoted model's live IC against
    the model's training-time IC. Never a bare string literal on the metadata — this
    enum is the single source of truth for the three outcomes.
    """

    OK = "OK"  # live IC has not decayed past the configured threshold
    DECAYED = "DECAYED"  # live IC dropped below the configured threshold
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"  # not enough live samples to measure IC


# ``CampaignKind`` is the ADR-031 name for a research-campaign family. It is the
# canonical ``CampaignMode`` enum (extended with ``STRATEGY``) rather than a
# second allowlist — see the ``_VALID_LABEL_TYPES`` duplication lesson in
# CLAUDE.md. Anything that needs the alpha/ml/strategy set imports this alias.
CampaignKind = CampaignMode


# ---------------------------------------------------------------------------
# Envelope building blocks (design §10)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Blocker:
    """A structured, actionable reason a call could not complete.

    ``resolve_with`` is always a concrete tool name or URL so the weakest client
    can act without prose parsing.
    """

    code: ErrorCode
    message: str
    resolve_with: str

    def to_dict(self) -> dict[str, Any]:  # typed-product-ignore: MCP wire boundary
        return {
            "code": self.code.value,
            "message": self.message,
            "resolve_with": self.resolve_with,
        }


@dataclass(frozen=True)
class NextAction:
    """A machine-usable next step: a literal tool call the caller can copy."""

    tool: str
    # A literal MCP tool-call argument map bound for the wire — free-form by
    # contract (design §10 args_template), not product state.
    args_template: dict[str, Any]  # typed-product-ignore: MCP wire boundary
    when: str

    def to_dict(self) -> dict[str, Any]:  # typed-product-ignore: MCP wire boundary
        return {
            "tool": self.tool,
            "args_template": dict(self.args_template),
            "when": self.when,
        }


ENVELOPE_OWNED_KEYS: Final[frozenset[str]] = frozenset({"blockers", "next_actions"})


def strip_envelope_keys(data: dict[str, Any]) -> dict[str, Any]:  # typed-product-ignore: MCP wire boundary
    """Inverse of ``ok_payload``'s affordance injection: artifact only, never an envelope payload.

    A boundary that has already unwrapped an envelope frame (e.g.
    ``unwrap_tool_envelope``) must call this before handing the result to any
    caller, so an envelope payload's affordance keys never survive to look
    like a raw artifact dict — which is exactly what ``ok_payload``'s reserved-
    key guard below rejects if it does.
    """
    return {k: v for k, v in data.items() if k not in ENVELOPE_OWNED_KEYS}


def ok_payload(  # typed-product-ignore: MCP wire boundary — free-form envelope payload
    data: dict[str, Any],
    *,
    state: str | None = None,
    blockers: tuple[Blocker, ...] = (),
    next_actions: tuple[NextAction, ...] = (),
    poll_after_seconds: int | None = None,
) -> dict[str, Any]:
    """Build the ``data`` half of a success envelope (design §10, P2).

    Every self-driving read carries ``state``, ``blockers[]`` and
    ``next_actions[]`` alongside the artifact payload; long-poll reads add
    ``poll_after_seconds``. ``blockers`` and ``next_actions`` are envelope-owned
    keys (``ENVELOPE_OWNED_KEYS``): they are unconditionally written from the
    typed ``blockers=``/``next_actions=`` keyword arguments, so a caller must
    never place a ``"blockers"`` or ``"next_actions"`` key directly in
    ``data`` — doing so is rejected rather than silently discarded (a
    caller-supplied raw dict here was previously overwritten with an empty
    list without warning). See ``strip_envelope_keys`` for the inverse.
    """
    reserved_keys = ENVELOPE_OWNED_KEYS & data.keys()
    if reserved_keys:
        raise ValueError(
            f"data must not set envelope-owned key(s) {sorted(reserved_keys)}; "
            "pass typed Blocker/NextAction instances via the blockers=/next_actions= keywords"
        )
    payload = dict(data)
    if state is not None:
        payload["state"] = state
    payload["blockers"] = [blocker.to_dict() for blocker in blockers]
    payload["next_actions"] = [action.to_dict() for action in next_actions]
    if poll_after_seconds is not None:
        payload["poll_after_seconds"] = poll_after_seconds
    return payload


def ok_envelope(  # typed-product-ignore: MCP wire boundary — free-form envelope payload
    data: dict[str, Any],
    *,
    state: str | None = None,
    blockers: tuple[Blocker, ...] = (),
    next_actions: tuple[NextAction, ...] = (),
    poll_after_seconds: int | None = None,
) -> str:
    """Serialize a success envelope: ``{ok, schema_version, data}``."""
    return json.dumps(
        {
            "ok": True,
            "schema_version": SCHEMA_VERSION,
            "data": ok_payload(
                data,
                state=state,
                blockers=blockers,
                next_actions=next_actions,
                poll_after_seconds=poll_after_seconds,
            ),
        }
    )


def error_envelope(
    code: ErrorCode,
    message: str,
    *,
    retryable: bool = False,
    blockers: tuple[Blocker, ...] = (),
) -> str:
    """Serialize an error envelope: ``{ok:false, schema_version, error}``."""
    return json.dumps(
        {
            "ok": False,
            "schema_version": SCHEMA_VERSION,
            "error": {
                "code": code.value,
                "message": message,
                "retryable": retryable,
                "blockers": [blocker.to_dict() for blocker in blockers],
            },
        }
    )


# ---------------------------------------------------------------------------
# Soft deprecation (ADR-031 Phase 4)
# ---------------------------------------------------------------------------

# Legacy alpha-mining tool names mapped to the unified research-campaign verb
# that supersedes each one. The legacy tools stay fully functional and stay
# registered on the hosted catalog (Out of Scope: removal). This map is the
# single source of truth for both the response-envelope deprecation signal and
# the guide-facing "deprecated → use X instead" wording, so the replacement a
# caller is pointed at never drifts between the wire and the docs.
DEPRECATED_TOOL_SUPERSEDED_BY: Final[dict[str, str]] = {
    "start_alpha_mining": "start_research_campaign",
    "get_alpha_mining_campaign": "get_research_campaign",
    "list_alpha_mining_campaigns": "list_research_campaigns",
}


def annotate_deprecated(response: str, *, superseded_by: str) -> str:
    """Stamp a soft-deprecation signal onto a legacy tool's JSON response.

    The legacy alpha-mining aliases return the ADR-031 envelope produced in
    ``rivus.mcp.tools``; this is the wire boundary where those envelopes are
    annotated so a calling agent learns the tool is deprecated and which verb
    replaces it, without changing any existing field. Behaviour is otherwise
    untouched — ``deprecated`` and ``superseded_by`` are stamped inside
    ``data`` on a success envelope and inside ``error`` on an error envelope
    (the spec's invariant: deprecated aliases keep the same envelope shape).
    """
    envelope = json.loads(response)  # typed-product-ignore: MCP wire boundary
    if not isinstance(envelope, dict):
        raise TypeError(
            f"cannot annotate deprecation onto non-object response: {type(envelope).__name__}"
        )
    if envelope.get("ok") is True and isinstance(envelope.get("data"), dict):
        envelope["data"]["deprecated"] = True
        envelope["data"]["superseded_by"] = superseded_by
    elif envelope.get("ok") is False and isinstance(envelope.get("error"), dict):
        envelope["error"]["deprecated"] = True
        envelope["error"]["superseded_by"] = superseded_by
    else:
        raise TypeError(
            "cannot annotate deprecation onto a non-ADR-031 envelope: "
            "expected {ok, schema_version, data|error}"
        )
    return json.dumps(envelope)


# ---------------------------------------------------------------------------
# Guide + tool-name registry (design §4, §7 — single source for the CI test)
# ---------------------------------------------------------------------------


class GuideTopic(StrEnum):
    """The served one-pager guide topics (design §7.1)."""

    INDEX = "index"
    ALPHA_MINING = "alpha-mining"
    ML_RESEARCH = "ml-research"
    STRATEGY_LIFECYCLE = "strategy-lifecycle"
    LIVE_EXECUTION = "live-execution"
    BACKTEST_CONFIG = "backtest-config"


GUIDE_TOPICS: Final[tuple[str, ...]] = tuple(topic.value for topic in GuideTopic)

# Client-facing aliases resolve to the existing file-backed guide topic. Keep
# aliases separate from ``GUIDE_TOPICS`` so the guide catalog continues to
# describe the one markdown file that owns each lifecycle's content.
GUIDE_TOPIC_ALIASES: Final[dict[str, str]] = {
    "strategy": GuideTopic.STRATEGY_LIFECYCLE.value,
}

# Topics accepted by ``get_guide`` and registered as MCP resources. The
# concise ``strategy`` entry is advertised first; ``strategy-lifecycle`` stays
# available for existing callers.
GUIDE_STARTUP_TOPICS: Final[tuple[str, ...]] = (
    GuideTopic.INDEX.value,
    GuideTopic.ALPHA_MINING.value,
    GuideTopic.ML_RESEARCH.value,
    "strategy",
    GuideTopic.LIVE_EXECUTION.value,
    GuideTopic.BACKTEST_CONFIG.value,
)
GUIDE_REQUEST_TOPICS: Final[tuple[str, ...]] = GUIDE_STARTUP_TOPICS + tuple(
    topic for topic in GUIDE_TOPICS if topic not in GUIDE_STARTUP_TOPICS
)

# Lifecycle guides must follow the fixed template (design §7.2); ``index`` is the
# router and is exempt from the section check.
LIFECYCLE_GUIDE_TOPICS: Final[tuple[str, ...]] = (
    GuideTopic.ALPHA_MINING.value,
    GuideTopic.ML_RESEARCH.value,
    GuideTopic.STRATEGY_LIFECYCLE.value,
    GuideTopic.LIVE_EXECUTION.value,
)

# The seven fixed template sections every lifecycle guide must contain (§7.2).
GUIDE_TEMPLATE_SECTIONS: Final[tuple[str, ...]] = (
    "What this does",
    "Prerequisites",
    "Tools",
    "Happy path",
    "States & blockers",
    "Rules",
    "Errors",
)

GUIDE_MAX_LINES: Final[int] = 120

# Design §4.2 ``hosted-live`` tier: the live-execution plane. Registered on the
# hosted transport since 2026-07-16 (PR #638, product decision — the ADR-045
# MCP-pull intent chain must be pollable by remote agents). Interim access
# control is bearer auth + per-user engine ownership inside each tool;
# call-time TIER_NOT_ENABLED gating (§15.1) backed by persisted readiness
# state remains future Phase-2 work. Listed here so the guide-sync test
# resolves the live-execution guide's owned tools, and cross-checked against
# ``hosted_tool_names()`` so registration cannot silently drift again.
HOSTED_LIVE_TOOL_NAMES: Final[tuple[str, ...]] = (
    "check_integration_readiness",
    "get_strategy_sync_requirements",
    "get_trade_intents",
    "report_strategy_execution_state",
    "record_execution_events",
)

# Pure-read hosted tools reachable by a ``READ_ONLY``-scoped PAT — the credential
# an external dashboard or trade-intent poller uses. Every entry only reads state
# (no start/stop, promote, submit, or config mutation), so a leaked READ_ONLY PAT
# cannot move money or change any strategy. Cross-checked against
# ``hosted_tool_names()`` by the CI sync test so a rename cannot silently grant or
# drop access. ``get_trade_intents`` is included so the intent-polling client this
# scope exists for can run without the broader LIVE_EXECUTION plane.
HOSTED_READ_ONLY_TOOL_NAMES: Final[tuple[str, ...]] = (
    "auth_me",
    "check_field_coverage",
    "check_integration_readiness",
    "check_signal_coverage",
    "dedup_alpha_context",
    "field_catalog",
    "get_agent_startup_guide",
    "get_alpha_mining_campaign",
    "get_alpha_pool_entry",
    "get_alpha_pool_summary",
    "get_artifact_chunk",
    "get_artifact_ticket",
    "get_backtest_artifacts",
    "get_backtest_job",
    "get_contract",
    "get_field_availability",
    "get_field_presence",
    "get_guide",
    "get_ml_diagnostics",
    "get_ml_job",
    "get_ml_model",
    "get_ml_training_setup",
    "get_paper_strategy_status",
    "get_research_campaign",
    "get_strategy",
    "get_strategy_run_history",
    "get_strategy_status",
    "get_strategy_sync_requirements",
    "get_trade_intents",
    "get_user_code",
    "instrument_catalog",
    "list_active_engines",
    "list_all_engines",
    "list_alpha_mining_campaigns",
    "list_backtests",
    "list_ml_jobs",
    "list_ml_models",
    "list_research_campaigns",
    "list_strategies",
    "search_recent_failures",
)

# Hosted tools reachable by a ``BACKTEST_RUNNER``-scoped PAT — the credential a
# CI/CD system uses to validate a strategy. It may launch backtests and read
# their results plus the strategy/data-field context needed to build a run, but
# has no start/stop, promote, or config-mutation power. Cross-checked against
# ``hosted_tool_names()`` by the CI sync test.
HOSTED_BACKTEST_RUNNER_TOOL_NAMES: Final[tuple[str, ...]] = (
    "auth_me",
    "check_field_coverage",
    "field_catalog",
    "get_agent_startup_guide",
    "get_artifact_chunk",
    "get_artifact_ticket",
    "get_backtest_artifacts",
    "get_backtest_job",
    "get_field_availability",
    "get_field_presence",
    "get_guide",
    "get_strategy",
    "instrument_catalog",
    "list_backtests",
    "list_strategies",
    "run_backtest",
)

# ADR-141: every hosted list tool's DEFAULT (no-argument) response must stay
# under a declared, checked-in char budget for a realistic-scale fixture -- a
# CI-time regression guard
# (test_hosted_list_tool_default_responses_stay_under_budget), not a runtime
# cap or truncation. Values are ~1.7-1.85x the ADR-141 measured post-fix
# figures for a 100-strategy/100-backtest-entry fixture (list_strategies:
# 48,647 measured -> 90,000 budget; list_backtests: 17,534 measured ->
# 30,000 budget -- see ADR log for the pre-fix baseline too), not invented or
# pinned to the exact measured value. The margin absorbs ordinary per-row
# scalar-field growth; a future unbounded nested-collection addition (the
# job_history mistake this ADR fixes) is exactly the kind of regression sized
# to blow through it. Covers list-shaped tools only -- check_field_coverage
# is a different tool shape (hard 422-reject, not a listing) and is
# deliberately not in this mapping (ADR-141 Out of Scope).
HOSTED_LIST_TOOL_RESPONSE_BUDGET_CHARS: Final[dict[str, int]] = {
    "list_strategies": 90000,
    "list_backtests": 30000,
    # ADR-152: the admin cross-tenant engine listing -- structurally the
    # largest-N surface here (every engine of every tenant, terminal ones
    # included, no status filter). MEASURED at 66,064 chars for a 100-engine,
    # two-tenant, fully-populated fixture -- every admin-detail field non-null,
    # realistic id/timestamp widths and a one-line terminal-reason ``error``
    # tail -- by test_list_all_engines_default_response_stays_under_budget.
    # Budgeted at ~1.74x that, inside the 1.7-1.85x margin ratio the two
    # entries above carry. The row is O(1) in fields by construction (every
    # admin-detail field is a scalar off the engine-job meta, and this tool
    # performs no worker fan-out), so the margin absorbs ordinary per-row
    # scalar growth while an unbounded nested-collection addition -- the
    # job_history mistake ADR-141 exists to catch -- blows straight through it.
    "list_all_engines": 115000,
}

# Tools designed in ADR-031 but not yet wired on any hosted tier. The guides
# document the target surface, so the CI sync test resolves guide-named tools
# against the guide-owned catalog plus INTERNAL without weakening the "tool
# exists" invariant. Empty today: submit_alpha/dispatch_eval were wired onto
# the hosted-core (FULL-scope) tier, mirroring submit_formula_alpha.
DESIGNED_TOOL_NAMES: Final[tuple[str, ...]] = ()

# Guide ownership map (design §7.3, relaxed): each catalog tool is OWNED by
# exactly one guide. The index owns the core tools + the unified campaign verbs;
# each lifecycle guide owns its artifact/promotion tools. Guides MAY *reference*
# tools they do not own — ownership, not mention, is what the CI test asserts is
# unique. This is the single source of truth for that assertion.
GUIDE_TOOL_OWNERSHIP: Final[dict[str, tuple[str, ...]]] = {
    GuideTopic.INDEX.value: (
        "auth_me",
        "get_agent_startup_guide",
        "get_contract",
        "get_guide",
        "worldview",
        # Worldview-editing helper: canonical symbols for universe /
        # reference_instruments selection (catalog-driven worldviews, #134).
        "instrument_catalog",
        # Worldview-editing helper: field names for data_fields / required_fields
        # selection, and per-instrument field coverage checks (ADR-068).
        "field_catalog",
        "get_field_availability",
        # Bulk cross-sectional coverage check + bounded date-level presence report
        # (companions to field_catalog/get_field_availability above).
        "check_field_coverage",
        "get_field_presence",
        "start_research_campaign",
        "answer_interview",
        "get_research_campaign",
        "list_research_campaigns",
        "search_recent_failures",
        "steer_research_campaign",
        "stop_research_campaign",
        # Legacy alpha aliases live under the unified-verb umbrella the index owns.
        "start_alpha_mining",
        "get_alpha_mining_campaign",
        "list_alpha_mining_campaigns",
    ),
    GuideTopic.ALPHA_MINING.value: (
        "dedup_alpha_context",
        "get_alpha_pool_summary",
        "get_alpha_pool_entry",
        "validate_formula_alpha",
        "submit_alpha",
        "submit_formula_alpha",
        "dispatch_eval",
        "poll_compute_job",
    ),
    GuideTopic.ML_RESEARCH.value: (
        "list_ml_models",
        "get_ml_model",
        "promote_ml_model",
        # Hosted ML training/diagnostics surface (PR #566): bounded setup,
        # launch, job reads, and on-demand diagnostics for user-directed ML work.
        "get_ml_diagnostics",
        "get_ml_training_setup",
        "check_signal_coverage",
        "start_ml_training",
        "list_ml_jobs",
        "get_ml_job",
    ),
    GuideTopic.STRATEGY_LIFECYCLE.value: (
        "get_strategy",
        "get_strategy_status",
        "get_paper_strategy_status",
        "list_strategies",
        "list_active_engines",
        "list_all_engines",
        "promote_strategy",
        "run_backtest",
        "get_backtest_job",
        "get_backtest_artifacts",
        "list_backtests",
        "cancel_backtest",
        "start_strategy",
        "start_paper_strategy",
        "strategy_action",
        "submit_user_code",
        "get_user_code",
        "submit_strategy",
        "get_artifact_ticket",
        "get_artifact_chunk",
    ),
    GuideTopic.LIVE_EXECUTION.value: (
        "check_integration_readiness",
        "get_strategy_sync_requirements",
        "get_trade_intents",
        "report_strategy_execution_state",
        "record_execution_events",
    ),
    # Documents run_backtest's config_overrides parameter schema but does not
    # own the tool — strategy-lifecycle keeps sole ownership of run_backtest.
    GuideTopic.BACKTEST_CONFIG.value: (),
}


# Internal- / advanced-local-tier tools that guides legitimately *name* (to tell
# the agent they are NOT on the hosted catalog) but never own. They exist as real
# MCP functions; the CI sync test resolves guide-named tools against
# LIVE ∪ DESIGNED ∪ INTERNAL so a genuine tool name is never flagged missing, yet
# they carry no ownership.
INTERNAL_TOOL_NAMES: Final[tuple[str, ...]] = (
    "get_instrument_availability",
    "start_ml_experiment",
)


# The full designed catalog the guides may name and the ownership map covers.
# Hosted transport registration is discovered from ``rivus.mcp.server``; this
# catalog is the guide/documentation ownership surface, not a transport allowlist.
CATALOG_TOOL_NAMES: Final[tuple[str, ...]] = tuple(
    dict.fromkeys(tool for tools in GUIDE_TOOL_OWNERSHIP.values() for tool in tools)
)


ALL_KNOWN_TOOL_NAMES: Final[frozenset[str]] = frozenset(CATALOG_TOOL_NAMES + INTERNAL_TOOL_NAMES)


# ---------------------------------------------------------------------------
# Tool-domain registry (Spec 013) — one stable domain per tool.
# ---------------------------------------------------------------------------


class ToolDomain(StrEnum):
    """Closed set of tool domains (stable strings, never ``auto()``).

    Domains are NOT a rename: public tool names stay stable snake_case verbs.
    The registry gives agents and future surfaces (e.g. the contract tool in
    Spec 007) a machine-readable "which lifecycle does this tool belong to".
    Shared campaign verbs get their own domain rather than the index guide's
    ownership, because they serve alpha, ML, and strategy lifecycles alike.
    """

    GUIDES = "guides"
    AUTH = "auth"
    CATALOG = "catalog"
    RESEARCH_CAMPAIGNS = "research-campaigns"
    ALPHA_MINING = "alpha-mining"
    ML_RESEARCH = "ml-research"
    STRATEGY_LIFECYCLE = "strategy-lifecycle"
    BACKTEST = "backtest"
    BACKTEST_CONFIG = "backtest-config"
    LIVE_EXECUTION = "live-execution"
    WORKFLOWS = "workflows"
    INTERNAL = "internal"


# Every hosted, catalog, and internal tool name maps to exactly one domain.
# The CI guide-sync test asserts complete coverage and the closed domain set,
# so a new tool cannot be added without declaring its domain.
TOOL_DOMAINS: Final[dict[str, str]] = {
    # auth / guides / catalog context
    "auth_me": ToolDomain.AUTH.value,
    "get_agent_startup_guide": ToolDomain.GUIDES.value,
    "get_guide": ToolDomain.GUIDES.value,
    "get_contract": ToolDomain.GUIDES.value,
    "worldview": ToolDomain.CATALOG.value,
    "instrument_catalog": ToolDomain.CATALOG.value,
    "field_catalog": ToolDomain.CATALOG.value,
    "get_field_availability": ToolDomain.CATALOG.value,
    "get_field_presence": ToolDomain.CATALOG.value,
    "check_field_coverage": ToolDomain.CATALOG.value,
    "start_vendor_tick_ingest": ToolDomain.CATALOG.value,
    # unified research-campaign verbs (shared across alpha/ml/strategy)
    "start_research_campaign": ToolDomain.RESEARCH_CAMPAIGNS.value,
    "answer_interview": ToolDomain.RESEARCH_CAMPAIGNS.value,
    "get_research_campaign": ToolDomain.RESEARCH_CAMPAIGNS.value,
    "list_research_campaigns": ToolDomain.RESEARCH_CAMPAIGNS.value,
    "search_recent_failures": ToolDomain.RESEARCH_CAMPAIGNS.value,
    "steer_research_campaign": ToolDomain.RESEARCH_CAMPAIGNS.value,
    "stop_research_campaign": ToolDomain.RESEARCH_CAMPAIGNS.value,
    "get_campaign_logs": ToolDomain.RESEARCH_CAMPAIGNS.value,
    "research_symbol_enrichment": ToolDomain.RESEARCH_CAMPAIGNS.value,
    "data_adapters_status": ToolDomain.RESEARCH_CAMPAIGNS.value,
    # alpha mining
    "start_alpha_mining": ToolDomain.ALPHA_MINING.value,
    "get_alpha_mining_campaign": ToolDomain.ALPHA_MINING.value,
    "list_alpha_mining_campaigns": ToolDomain.ALPHA_MINING.value,
    "submit_alpha": ToolDomain.ALPHA_MINING.value,
    "submit_formula_alpha": ToolDomain.ALPHA_MINING.value,
    "validate_formula_alpha": ToolDomain.ALPHA_MINING.value,
    "dispatch_eval": ToolDomain.ALPHA_MINING.value,
    "poll_compute_job": ToolDomain.ALPHA_MINING.value,
    "get_alpha_pool_summary": ToolDomain.ALPHA_MINING.value,
    "get_alpha_pool_entry": ToolDomain.ALPHA_MINING.value,
    "dedup_alpha_context": ToolDomain.ALPHA_MINING.value,
    # ML research
    "start_ml_training": ToolDomain.ML_RESEARCH.value,
    "get_ml_training_setup": ToolDomain.ML_RESEARCH.value,
    "get_ml_job": ToolDomain.ML_RESEARCH.value,
    "get_ml_job_logs": ToolDomain.ML_RESEARCH.value,
    "list_ml_jobs": ToolDomain.ML_RESEARCH.value,
    "get_ml_model": ToolDomain.ML_RESEARCH.value,
    "list_ml_models": ToolDomain.ML_RESEARCH.value,
    "promote_ml_model": ToolDomain.ML_RESEARCH.value,
    "get_ml_diagnostics": ToolDomain.ML_RESEARCH.value,
    "check_signal_coverage": ToolDomain.ML_RESEARCH.value,
    # strategy lifecycle
    "get_strategy": ToolDomain.STRATEGY_LIFECYCLE.value,
    "list_strategies": ToolDomain.STRATEGY_LIFECYCLE.value,
    "get_strategy_status": ToolDomain.STRATEGY_LIFECYCLE.value,
    "get_paper_strategy_status": ToolDomain.STRATEGY_LIFECYCLE.value,
    "get_strategy_run_history": ToolDomain.STRATEGY_LIFECYCLE.value,
    "list_active_engines": ToolDomain.STRATEGY_LIFECYCLE.value,
    "list_all_engines": ToolDomain.STRATEGY_LIFECYCLE.value,
    "start_strategy": ToolDomain.STRATEGY_LIFECYCLE.value,
    "start_paper_strategy": ToolDomain.STRATEGY_LIFECYCLE.value,
    "strategy_action": ToolDomain.STRATEGY_LIFECYCLE.value,
    "promote_strategy": ToolDomain.STRATEGY_LIFECYCLE.value,
    "submit_strategy": ToolDomain.STRATEGY_LIFECYCLE.value,
    "submit_user_code": ToolDomain.STRATEGY_LIFECYCLE.value,
    "get_user_code": ToolDomain.STRATEGY_LIFECYCLE.value,
    # backtest execution / artifacts
    "run_backtest": ToolDomain.BACKTEST.value,
    "get_backtest_job": ToolDomain.BACKTEST.value,
    "get_backtest_logs": ToolDomain.BACKTEST.value,
    "get_artifact_ticket": ToolDomain.BACKTEST.value,
    "get_artifact_chunk": ToolDomain.BACKTEST.value,
    "list_backtests": ToolDomain.BACKTEST.value,
    "cancel_backtest": ToolDomain.BACKTEST.value,
    "get_backtest_artifacts": ToolDomain.BACKTEST.value,
    # live execution
    "check_integration_readiness": ToolDomain.LIVE_EXECUTION.value,
    "get_strategy_sync_requirements": ToolDomain.LIVE_EXECUTION.value,
    "get_trade_intents": ToolDomain.LIVE_EXECUTION.value,
    "report_strategy_execution_state": ToolDomain.LIVE_EXECUTION.value,
    "record_execution_events": ToolDomain.LIVE_EXECUTION.value,
    "get_engine_logs": ToolDomain.LIVE_EXECUTION.value,
    "get_engine_trades": ToolDomain.LIVE_EXECUTION.value,
    "get_signals": ToolDomain.LIVE_EXECUTION.value,
    # internal / advanced-local surfaces
    "start_ml_experiment": ToolDomain.INTERNAL.value,
    "get_instrument_availability": ToolDomain.INTERNAL.value,
}


# Every lifecycle-state name a guide's state-machine line may reference must be a
# member of one of these StrEnums. This is the single source the CI sync test
# checks guide state-machine tokens against.
GUIDE_STATE_NAMES: Final[frozenset[str]] = frozenset(
    member.value
    for enum in (
        CampaignState,
        LoopStage,
        AlphaArtifactState,
        MlModelState,
        StrategyLifecycleState,
        StrategyRunState,
        StrategyCampaignStage,
    )
    for member in enum
)


# ---------------------------------------------------------------------------
# Machine-readable workflow contract (Spec 007)
# ---------------------------------------------------------------------------

# Product defaults exposed by ``get_contract``. ``HOSTED_CORE_TIER`` is the
# default hosted catalog tier; ``DEFAULT_BAR_FREQUENCY`` mirrors the server's
# documented bar-frequency default ("1h" — see the WorldviewModel docstring
# and the worldview-creation default in ``rivus.worldviews``, the ORIGIN of a
# worldview's bar_frequency; consumers resolve it from the worldview and never
# default it, per ADR-195);
# ``CONTRACT_POLL_AFTER_SECONDS`` is the long-poll cadence advertised to
# contract consumers. Cross-checked by tests so they cannot drift from the
# runtime sources they document.
HOSTED_CORE_TIER: Final[str] = "hosted-core"
DEFAULT_BAR_FREQUENCY: Final[str] = "1h"
CONTRACT_POLL_AFTER_SECONDS: Final[int] = 15

# Revision stamp for the machine-readable contract. Increments ONLY on a
# breaking change to the contract shape or rules; adding a field never bumps
# it (Spec 007 invariant 2).
CONTRACT_REVISION: Final[str] = "2026-08-08.1"

# Guides that expose a machine-readable contract via ``get_contract``. Every
# topic here must mention ``get_contract(`` in its guide (CI sync test) and
# must resolve a non-empty contract through the resolver.
GUIDE_MACHINE_CONTRACT_TOPICS: Final[tuple[str, ...]] = tuple(topic.value for topic in GuideTopic)


class WorkflowWorldviewDefaults(BaseModel):
    """Worldview projection inside a workflow contract (Spec 007).

    Read-only projection of the caller's worldview record: universe, horizon,
    benchmark, fees, and bar frequency. Built fresh per call from the stored
    record — never a cached copy the resolver can mutate.
    """

    model_config = ConfigDict(extra="forbid")

    worldview_id: str
    universe: list[str]
    horizon: str
    benchmark: str
    # typed-product-ignore: MCP wire boundary — fee fields are present-only
    # projections of the stored record.
    fees: dict[str, str | int | float | None]
    # Absent on stored records that predate the server's "1h" default; the
    # resolver projects the stored value verbatim, never a substitute.
    bar_frequency: str | None = None


class WorkflowContract(BaseModel):
    """One machine-readable authoring contract (Spec 007).

    ``topic`` selects the guide's rule bundle, ``contract_revision`` stamps
    staleness, ``worldview`` carries the caller's worldview defaults when a
    ``worldview_id`` was supplied (or ``worldview_required: true`` when an
    authoring lifecycle omitted it), and ``allowed_data`` / ``runtime_rules`` /
    ``validation`` / ``product_defaults`` carry the machine form of the
    guide's authoring rules.
    """

    model_config = ConfigDict(extra="forbid")

    topic: str
    contract_revision: str
    worldview: WorkflowWorldviewDefaults | None
    worldview_required: bool
    allowed_data: list[str]
    # typed-product-ignore: MCP wire boundary — free-form rule maps by design
    # (the contract is the machine-readable projection of prose guide rules).
    runtime_rules: dict[str, Any]  # typed-product-ignore: MCP wire boundary
    validation: dict[str, Any]  # typed-product-ignore: MCP wire boundary
    product_defaults: dict[str, Any]  # typed-product-ignore: MCP wire boundary


@dataclass(frozen=True)
class TopicContractRules:
    """Typed per-topic rule bundle the contract resolver projects.

    ``runtime_rules`` / ``validation`` / ``product_defaults`` are the
    structured form of the guide's authoring rules — Spec 007's "guides' rule
    sections extracted to the existing guide-sync source", never a fourth
    prose copy. ``allowed_data`` carries the topic's static allowed-data
    entries; the resolver adds registry-derived entries (operators, numpy
    functions, external fields, bar frequencies, config-override keys) at
    call time so the contract never duplicates an allowlist.
    """

    topic: str
    requires_worldview: bool
    runtime_rules: dict[str, Any]  # typed-product-ignore: MCP wire boundary
    validation: dict[str, Any]  # typed-product-ignore: MCP wire boundary
    product_defaults: dict[str, Any]  # typed-product-ignore: MCP wire boundary
    allowed_data: tuple[str, ...] = ()


def _product_defaults() -> dict[str, Any]:  # typed-product-ignore: MCP wire boundary
    """Common hosted-core product defaults every contract topic advertises."""
    return {
        "tier": HOSTED_CORE_TIER,
        "default_bar_frequency": DEFAULT_BAR_FREQUENCY,
        "poll_after_seconds": CONTRACT_POLL_AFTER_SECONDS,
    }


TOPIC_CONTRACT_RULES: Final[dict[str, TopicContractRules]] = {
    GuideTopic.INDEX.value: TopicContractRules(
        topic=GuideTopic.INDEX.value,
        requires_worldview=False,
        runtime_rules={
            "no_broker_credentials": True,
            "no_fabricated_data": True,
            "report_errors": True,
            "poll_not_abandon": True,
            "resume_via_startup_guide": True,
            "failures_first_tool": "search_recent_failures",
        },
        validation={},
        product_defaults=_product_defaults(),
    ),
    GuideTopic.ALPHA_MINING.value: TopicContractRules(
        topic=GuideTopic.ALPHA_MINING.value,
        requires_worldview=True,
        allowed_data=("$close", "$high", "$low", "$open", "$volume"),
        runtime_rules={
            "output_shape": "1D per instrument",
            "is_only": True,
            "oos_reserved": True,
            "duplicate_formula_rejected": True,
        },
        validation={
            "formula_operators_rule": (
                "registered FormulaEngine operators or allowlisted pure " "np.<fn> calls only"
            ),
            "lookback_bars_rule": ("positive integer large enough for the longest rolling window"),
            "output_shape_rule": (
                "expression must produce one 1D score per instrument; bare "
                "rolling 2D windows are invalid unless reduced to a "
                "cross-section"
            ),
        },
        product_defaults=_product_defaults(),
    ),
    GuideTopic.ML_RESEARCH.value: TopicContractRules(
        topic=GuideTopic.ML_RESEARCH.value,
        requires_worldview=True,
        runtime_rules={
            "sandbox_only": True,
            "campaign_owns_loop": True,
            "internal_worker_verb": "start_ml_experiment",
            "promoted_models_only": True,
        },
        validation={
            "signal_coverage_required_before_training": True,
            "training_window_worldview_declared": True,
        },
        product_defaults=_product_defaults(),
    ),
    GuideTopic.STRATEGY_LIFECYCLE.value: TopicContractRules(
        topic=GuideTopic.STRATEGY_LIFECYCLE.value,
        requires_worldview=True,
        runtime_rules={
            "human_approval_required_for_live": True,
            "oos_once_per_candidate": True,
            "sandbox_only": True,
            "pipeline_strategy_required": True,
        },
        validation={
            "submit_user_code_first": True,
            "target_intents_required": True,
        },
        product_defaults=_product_defaults(),
    ),
    GuideTopic.LIVE_EXECUTION.value: TopicContractRules(
        topic=GuideTopic.LIVE_EXECUTION.value,
        requires_worldview=False,
        runtime_rules={
            "intent_authorization_required": True,
            "never_modify_intent": True,
            "stale_state_stops": True,
            "ambiguity_stops": True,
        },
        validation={"execution_state_reports_rejected_when_stale": True},
        product_defaults=_product_defaults(),
    ),
    GuideTopic.BACKTEST_CONFIG.value: TopicContractRules(
        topic=GuideTopic.BACKTEST_CONFIG.value,
        requires_worldview=False,
        runtime_rules={},
        validation={},
        product_defaults=_product_defaults(),
    ),
}


# ---------------------------------------------------------------------------
# ``run_backtest`` ``config_overrides`` allowlist (RV-config-overrides-
# discoverability) — single source of truth for what a client may set via
# ``config_overrides``. Composed from ``KNOWN_CONFIG_FIELDS`` (everything
# ``V3Config`` accepts) minus the server-managed runtime-identity fields, plus
# the one routing-only key that never reaches ``V3Config``.
# ---------------------------------------------------------------------------

# Server-managed runtime-identity fields. A client must never set these
# directly via ``config_overrides`` — they are resolved by the server from
# the authenticated caller, never supplied by the client. Two related but
# distinct concerns are covered:
#
#   * Strategy implementation-identity fields (the original 9) — come from
#     the authenticated user's worldview catalog. Letting a client submit
#     them would let one user point a job at another user's package/source
#     artifact.
#   * Job-ownership / result-partition identity fields (the 2 below) — come
#     from the authenticated caller's session, not the client. Letting a
#     client submit them would let one user attribute a job to another
#     user's account or write results into another user's result partition.
RUNTIME_IDENTITY_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "strategy_module_path",
        "strategy_class_name",
        "strategy_registry_user_id",
        "strategy_registry_worldview_id",
        "strategy_source_ref",
        "strategy_source_code_hash",
        "strategy_source_version_id",
        "strategy_source_rel_path",
        "strategy_runtime_id",
        # Job-ownership / result-partition identity — resolved from the
        # authenticated caller's session, never the client.
        "user_id",
        "backtest_results_subdir",
        # Worker-resolved job identity + batch/window provenance. It feeds
        # ``user_id`` / ``worldview_id`` / ``parent_batch_id`` straight into the
        # ADR-025 DynamoDB result row AND into the S3 ``manifest.json`` sidecar,
        # so a client-settable value would forge result ownership and batch
        # membership in both places at once.
        "backtest_result_metadata",
        # Parent-side prediction-universe resolution outcome. Set by the
        # trusted parent's ``materialize_closure`` after it resolves
        # ``prediction_universes`` into concrete contracts and rewrites
        # ``instruments`` to that resolved list. ``V3Config.validate()`` trusts
        # ``prediction_universe_preresolved`` to exempt the resolved instrument
        # count from ``MAX_DECLARED_INSTRUMENTS_PER_JOB`` (ADR-038 decision 4
        # update) — a client-settable ``True`` would let an arbitrary declared
        # ``instruments`` list bypass that bound entirely, which is exactly the
        # declaration-driven amplification the bound exists to block.
        "prediction_universe_preresolved",
        "resolved_contract_specs",
    }
)

# Stateful-batch child fields (ADR-103). These are ``V3Config`` fields — so they
# live in ``KNOWN_CONFIG_FIELDS`` and ``from_dict`` must accept them when the
# batch coordinator builds a child config — but they are injected by the parent
# coordinator, never by a caller. A client that set ``backtest_checkpoint_*`` or
# ``backtest_batch_*`` via ``config_overrides`` could hijack another job's
# checkpoint identity/paths, so they are excluded from the client override
# allowlist exactly like ``RUNTIME_IDENTITY_FIELDS``. The broader worker-owned
# rejection set (``rivus.backtest_batching.WORKER_OWNED_BACKTEST_OVERRIDE_FIELDS``)
# is a superset of this; the drift-guard test in
# ``tests/rivus/test_backtest_batching_contract.py`` cross-checks the two.
BATCH_PARENT_OWNED_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "backtest_checkpoint_identity",
        "backtest_prior_checkpoint_path",
        "backtest_checkpoint_output_path",
        "backtest_checkpoint_manifest_output_path",
        "backtest_batch_is_final",
        "backtest_batch_parent_start",
        "backtest_batch_parent_end",
        "backtest_batch_flat_at_boundary_required",
    }
)

# ``variant_id`` selects a registry variant at the MCP/route layer; it never
# reaches ``V3Config`` (``strategy_variant_id`` does, separately, and is
# already inside ``KNOWN_CONFIG_FIELDS``) — the one routing-only key not
# already covered by ``KNOWN_CONFIG_FIELDS``.
_ROUTING_ONLY_CONFIG_OVERRIDE_KEYS: Final[frozenset[str]] = frozenset({"variant_id"})

VALID_CONFIG_OVERRIDE_KEYS: Final[frozenset[str]] = (
    KNOWN_CONFIG_FIELDS - RUNTIME_IDENTITY_FIELDS - BATCH_PARENT_OWNED_FIELDS
) | _ROUTING_ONLY_CONFIG_OVERRIDE_KEYS


__all__ = [
    "ALL_KNOWN_TOOL_NAMES",
    "AlphaArtifactState",
    "AnswerProvenance",
    "Blocker",
    "CATALOG_TOOL_NAMES",
    "CampaignKind",
    "CampaignMode",
    "CampaignState",
    "CONTRACT_POLL_AFTER_SECONDS",
    "CONTRACT_REVISION",
    "DEFAULT_BAR_FREQUENCY",
    "DEPRECATED_TOOL_SUPERSEDED_BY",
    "DESIGNED_TOOL_NAMES",
    "ENVELOPE_OWNED_KEYS",
    "ErrorCode",
    "GUIDE_MACHINE_CONTRACT_TOPICS",
    "GUIDE_MAX_LINES",
    "GUIDE_STATE_NAMES",
    "GUIDE_TEMPLATE_SECTIONS",
    "GUIDE_REQUEST_TOPICS",
    "GUIDE_STARTUP_TOPICS",
    "GUIDE_TOPIC_ALIASES",
    "GUIDE_TOOL_OWNERSHIP",
    "GUIDE_TOPICS",
    "GuideTopic",
    "HOSTED_BACKTEST_RUNNER_TOOL_NAMES",
    "HOSTED_LIST_TOOL_RESPONSE_BUDGET_CHARS",
    "HOSTED_LIVE_TOOL_NAMES",
    "HOSTED_READ_ONLY_TOOL_NAMES",
    "INTERNAL_TOOL_NAMES",
    "LIFECYCLE_GUIDE_TOPICS",
    "LoopStage",
    "MlIcDecayStatus",
    "MlModelState",
    "GateValueKind",
    "NextAction",
    "PERCENTAGE_SCALE_BACKTEST_METRIC_KEYS",
    "PERFORMANCE_GATES_METADATA_KEYS",
    "PERFORMANCE_GATE_SCHEMA",
    "PerformanceGateSpec",
    "BATCH_PARENT_OWNED_FIELDS",
    "RUNTIME_IDENTITY_FIELDS",
    "SCHEMA_VERSION",
    "StrategyCampaignStage",
    "StrategyLifecycleState",
    "StrategyRunState",
    "TOPIC_CONTRACT_RULES",
    "TopicContractRules",
    "VALID_CONFIG_OVERRIDE_KEYS",
    "WorkflowContract",
    "WorkflowWorldviewDefaults",
    "annotate_deprecated",
    "fraction_to_percent_string",
    "percent_string_to_fraction",
    "error_envelope",
    "ok_envelope",
    "ok_payload",
    "strip_envelope_keys",
]
