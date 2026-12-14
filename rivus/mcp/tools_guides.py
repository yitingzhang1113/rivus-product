"""Guide-serving MCP tools (ADR-031 Phase 1).

Serves the one-pager agent guides (design §7) over MCP two ways:

- ``get_guide(topic)`` returns a guide's markdown verbatim (tool fallback for
  clients without MCP resource support).
- ``rivus://guides/<topic>`` resources (registered in ``rivus.mcp.http``) read
  the same files.

It also hosts the rewritten ``get_agent_startup_guide`` router (design §7.1,
§15.5): catalog tier, guide index with one-line summaries, the canonical first
call per lifecycle, and the caller's resume context (campaigns awaiting
confirmation or running).

Guide file location — single explicit path, no fallback: the canonical guides
live at ``rivus/mcp/guides/`` in the repo, resolved relative to ``_REPO_ROOT``
(``rivus/mcp/../../..``). ``Dockerfile.rivus`` copies that directory into the
image at the same ``rivus/mcp/guides/`` path so the one path works in dev and in
the deployed server. A missing guide file fails loudly (``FileNotFoundError``)
rather than substituting a default.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Final

from rivus.mcp.contracts import (
    GUIDE_REQUEST_TOPICS,
    GUIDE_STARTUP_TOPICS,
    GUIDE_TOPIC_ALIASES,
    Blocker,
    CampaignKind,
    CampaignState,
    ErrorCode,
    GuideTopic,
    NextAction,
    error_envelope,
    ok_envelope,
)
from rivus.mcp.tools_base import _log_tool, _session_user_id

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parent.parent.parent
_GUIDES_DIR: Final[Path] = _REPO_ROOT / "rivus" / "mcp" / "guides"

# One-line summaries for the startup-guide index. Keyed by advertised topic;
# the text matches the intent of each guide's opening sentence.
_GUIDE_SUMMARIES: Final[dict[str, str]] = {
    GuideTopic.INDEX.value: "What Rivus is, tiers, auth, and which guide to read.",
    GuideTopic.ALPHA_MINING.value: (
        "Discover new alpha signals via a cloud campaign (kind=alpha)."
    ),
    GuideTopic.ML_RESEARCH.value: (
        "Train, diagnose, and promote ML models via a cloud campaign (kind=ml)."
    ),
    "strategy": ("Build, backtest, and promote a tradeable strategy (kind=strategy)."),
    GuideTopic.LIVE_EXECUTION.value: ("Run the production trade loop against a broker MCP."),
    GuideTopic.BACKTEST_CONFIG.value: ("The full run_backtest config_overrides key schema."),
}

# Canonical first calls (design §7.1) — emit ONLY tools that are actually
# registered on the hosted-core catalog, so a client that follows a next_action
# literal never 404s (§15.3, §12 "no behavior change"). Alpha mining and ML
# research are both live lifecycles now that the unified verbs are registered;
# both first calls point at ``start_research_campaign`` (the alpha call is NOT
# the deprecated ``start_alpha_mining`` alias — ADR-031 Phase 4). Live
# execution graduated on 2026-07-16 (PR #638) when the ADR-045 broker-sync
# intent chain was registered on the hosted transport; the strategy first call
# stays advertised as upcoming (see ``_UPCOMING_LIFECYCLES``) because its
# entry verb is not registered yet.
_LIFECYCLE_FIRST_CALLS: Final[tuple[NextAction, ...]] = (
    NextAction(
        tool="start_research_campaign",
        args_template={"kind": "alpha", "worldview_id": "<worldview_id>"},
        when="user wants new alpha signals mined",
    ),
    NextAction(
        tool="start_research_campaign",
        args_template={"kind": "ml", "worldview_id": "<worldview_id>"},
        when="user wants an ML model trained and promoted",
    ),
    NextAction(
        tool="check_integration_readiness",
        args_template={"workspace_id": "<workspace_id>", "broker": "polymarket"},
        when="user wants an agent to execute a PAPER/LIVE strategy's trade intents via MCP pull",
    ),
)

# Lifecycles whose hosted verbs are designed but not yet registered. Surfaced as
# data (not as next_actions) so a client sees the roadmap without being handed a
# non-existent tool to call. ``first_call_when_available`` is documentation, not
# a literal to execute now. The ML lifecycle graduated to a live next_action
# above once ``start_research_campaign(kind='ml', ...)`` was registered, and
# live execution graduated on 2026-07-16 (PR #638) when the ADR-045 broker-sync
# intent chain was hosted; strategy remains Phase-3
# (``start_research_campaign`` rejects ``kind='strategy'``).
_UPCOMING_LIFECYCLES: Final[tuple[dict[str, str], ...]] = (
    {
        "kind": CampaignKind.STRATEGY.value,
        "guide": "strategy",
        "first_call_when_available": "start_research_campaign(kind='strategy', ...)",
        "status": "not_yet_available",
    },
)

# Draft-lifecycle statuses that mean the user has work to resume: an interview
# still in progress, or a brief awaiting confirmation. These are not campaign
# job statuses, so they have no equivalent in ``rivus.server``'s
# AUTORESEARCH_* status sets and are listed here directly.
_RESUMABLE_DRAFT_STATUS_TO_STATE: Final[dict[str, str]] = {
    "interview": CampaignState.INTERVIEW.value,
    "needs_interview": CampaignState.INTERVIEW.value,
    "ready_for_confirmation": CampaignState.READY_FOR_CONFIRMATION.value,
}


def _resumable_status_to_state() -> dict[str, str]:
    """Draft states plus the queued/running campaign-job statuses that mean work is resumable.

    The campaign-job half is derived from ``rivus.server``'s
    ``AUTORESEARCH_QUEUED_STATUSES``/``AUTORESEARCH_ACTIVE_STATUSES`` rather
    than restated here, so this map cannot drift from the vocabulary those
    constants own (including the legacy ``awaiting_local_agent``, which counts
    as RUNNING here since ``AUTORESEARCH_ACTIVE_STATUSES`` treats it as
    "holding the quota now"). Function-scoped import: ``rivus.server`` imports
    ``rivus.mcp.tools``, which imports this module, at module level.
    """
    from rivus.server import AUTORESEARCH_ACTIVE_STATUSES, AUTORESEARCH_QUEUED_STATUSES

    mapping = dict(_RESUMABLE_DRAFT_STATUS_TO_STATE)
    mapping.update({status: CampaignState.QUEUED.value for status in AUTORESEARCH_QUEUED_STATUSES})
    mapping.update({status: CampaignState.RUNNING.value for status in AUTORESEARCH_ACTIVE_STATUSES})
    return mapping


def read_guide_markdown(topic: str) -> str:
    """Return one guide's markdown verbatim.

    Raises ``FileNotFoundError`` when the topic is unknown or the file is
    missing — the single explicit path with no default substitution.
    """
    if topic not in GUIDE_REQUEST_TOPICS:
        raise FileNotFoundError(f"unknown guide topic: {topic!r}")
    if topic == "strategy":
        canonical_topic = GUIDE_TOPIC_ALIASES[topic]
    else:
        canonical_topic = topic
    path = _GUIDES_DIR / f"{canonical_topic}.md"
    return path.read_text(encoding="utf-8")


def guide_revision(topic: str) -> str:
    """Return the content-addressed revision of one guide.

    Deterministic SHA-256 (first 16 hex chars) of the canonical guide file's
    bytes, so a revision changes iff the guide content changes and alias
    topics share the canonical file's revision. Callers pass it back via
    ``get_guide(..., if_guide_revision=...)`` for a not-modified read.
    """
    markdown = read_guide_markdown(topic)
    return hashlib.sha256(markdown.encode("utf-8")).hexdigest()[:16]


@_log_tool
def get_guide(topic: str, if_guide_revision: str | None = None) -> str:
    """Return a one-pager agent guide's markdown verbatim.

    ``topic`` is one of the served guide topics, including ``strategy`` and
    its legacy ``strategy-lifecycle`` alias. Fallback for clients without MCP
    resource support. Every success carries ``revision`` (see
    :func:`guide_revision`); when ``if_guide_revision`` matches the current
    revision the response is a not-modified read with no markdown body.
    """
    if topic not in GUIDE_REQUEST_TOPICS:
        return error_envelope(
            ErrorCode.NOT_FOUND,
            f"Unknown guide topic {topic!r}. Valid topics: {', '.join(GUIDE_REQUEST_TOPICS)}.",
            blockers=(
                Blocker(
                    code=ErrorCode.NOT_FOUND,
                    message="Call get_agent_startup_guide for the guide index.",
                    resolve_with="get_agent_startup_guide",
                ),
            ),
        )
    revision = guide_revision(topic)
    if if_guide_revision == revision:
        return ok_envelope({"topic": topic, "revision": revision, "not_modified": True})
    markdown = read_guide_markdown(topic)
    return ok_envelope({"topic": topic, "revision": revision, "markdown": markdown})


def _resume_context_for_user() -> tuple[list[dict[str, object]], tuple[Blocker, ...]]:
    """Return the caller's resumable campaigns and any auth blocker.

    Unauthenticated callers get an empty list and an ``AUTH_REQUIRED`` blocker.
    Authenticated callers get campaigns in INTERVIEW / READY_FOR_CONFIRMATION /
    RUNNING states, resolved through the same campaign-listing path the hosted
    ``list_research_campaigns`` tool uses.
    """
    user_id = _session_user_id().strip()
    if not user_id:
        return [], (
            Blocker(
                code=ErrorCode.AUTH_REQUIRED,
                message="Authenticate with the Rivus OAuth flow, then call auth_me.",
                resolve_with="auth_me",
            ),
        )

    # Late import: the campaign listing lives in the tools shim and pulls in the
    # HTTP client machinery; keep this module importable in minimal envs.
    import json

    from rivus.mcp.tools import list_research_campaigns

    listed = json.loads(list_research_campaigns(limit=200))
    if listed.get("ok") is not True or not isinstance(listed.get("data"), dict):
        # The listing helper failed loudly; surface no resume context rather than
        # inventing one. This is not an auth problem, so no blocker is added.
        return [], ()

    # ``list_research_campaigns`` returns ok with a ``campaigns`` list; the rows
    # are the summarized external campaign payload (a boundary read model).
    campaign_rows = listed["data"].get("campaigns")
    if not isinstance(campaign_rows, list):
        return [], ()
    resumable_status_to_state = _resumable_status_to_state()
    resumable: list[dict[str, object]] = []
    for campaign in campaign_rows:
        raw_status = campaign.get("status")
        status = str(raw_status).strip().lower() if raw_status is not None else ""
        state = resumable_status_to_state.get(status)
        if state is None:
            continue
        row: dict[str, object] = {"state": state}
        for key in ("campaign_id", "worldview_id", "description", "status"):
            value = campaign.get(key)
            if value not in (None, ""):
                row[key] = value
        resumable.append(row)
    return resumable, ()


@_log_tool
def get_agent_startup_guide() -> str:
    """Return the Rivus MCP startup router (ADR-031 §7.1).

    Response ``data`` carries: the catalog tier, the guide index (topic +
    one-line summary), the caller's resume context (campaigns awaiting
    confirmation or running), and ``upcoming_lifecycles`` (strategy, whose
    entry verb is not yet registered). ``next_actions`` emits ONLY tools that
    are actually live — the alpha and ML first calls
    (``start_research_campaign(kind='alpha'|'ml', ...)``) and the
    live-execution first call (``check_integration_readiness``) — so a client
    that follows a literal never 404s. The alpha first call points at the
    unified verb, not the deprecated ``start_alpha_mining`` alias (ADR-031
    Phase 4).
    Unauthenticated callers get an empty resume list plus an ``AUTH_REQUIRED``
    blocker.
    """
    resume_context, blockers = _resume_context_for_user()
    guide_index = [
        {"topic": topic, "summary": _GUIDE_SUMMARIES[topic]} for topic in GUIDE_STARTUP_TOPICS
    ]
    data: dict[str, object] = {
        "catalog_tier": "hosted-core",
        "guides": guide_index,
        "read_guide_with": "get_guide(topic)",
        "resume_context": resume_context,
        "upcoming_lifecycles": [dict(entry) for entry in _UPCOMING_LIFECYCLES],
    }
    return ok_envelope(
        data,
        blockers=blockers,
        next_actions=_LIFECYCLE_FIRST_CALLS,
    )
