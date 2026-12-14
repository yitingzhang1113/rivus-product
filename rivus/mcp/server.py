"""Compatibility exports for Rivus MCP server tools.

ADR-031 Phase 4 soft-deprecation: the ``start_alpha_mining`` /
``get_alpha_mining_campaign`` / ``list_alpha_mining_campaigns`` aliases are
superseded by the unified ``start_research_campaign`` / ``get_research_campaign``
/ ``list_research_campaigns`` verbs. The legacy trio stays fully functional and
stays registered on the hosted catalog (live callers exist); each now stamps a
``deprecated`` / ``superseded_by`` signal onto its response so agents migrate.
See ``DEPRECATED_TOOL_SUPERSEDED_BY`` in ``rivus.mcp.contracts`` for the map.
"""

from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any

from rivus.mcp.artifact_tickets import MAX_ARTIFACT_CHUNK_BYTES
from rivus.mcp.auth import bind_rivus_user_token, invoke_authenticated_mcp_tool
from rivus.mcp.contracts import DEPRECATED_TOOL_SUPERSEDED_BY, annotate_deprecated
from rivus.mcp.schemas import (
    BacktestConfigOverrides,
    MlTrainingParams,
    VendorTickIngestParams,
    WorldviewParams,
)
from rivus.mcp.tools import auth_login, auth_me
from rivus.mcp.tools import cancel_backtest as _cancel_backtest
from rivus.mcp.tools import check_integration_readiness as _check_integration_readiness
from rivus.mcp.tools import create_workflow_run as _create_workflow_run
from rivus.mcp.tools import data_adapters_status as _data_adapters_status
from rivus.mcp.tools import dispatch_eval as _dispatch_eval
from rivus.mcp.tools import get_agent_startup_guide as _get_agent_startup_guide
from rivus.mcp.tools import get_artifact_chunk as _get_artifact_chunk
from rivus.mcp.tools import get_artifact_ticket as _get_artifact_ticket
from rivus.mcp.tools import get_backtest_artifacts as _get_backtest_artifacts
from rivus.mcp.tools import get_backtest_job as _get_backtest_job
from rivus.mcp.tools import get_backtest_logs as _get_backtest_logs
from rivus.mcp.tools import get_engine_logs as _get_engine_logs
from rivus.mcp.tools import get_engine_trades as _get_engine_trades
from rivus.mcp.tools import get_guide as _get_guide
from rivus.mcp.tools import get_ml_diagnostics as _get_ml_diagnostics
from rivus.mcp.tools import get_ml_job as _get_ml_job
from rivus.mcp.tools import get_ml_job_logs as _get_ml_job_logs
from rivus.mcp.tools import get_ml_model as _get_ml_model
from rivus.mcp.tools import get_ml_training_setup as _get_ml_training_setup
from rivus.mcp.tools import get_paper_strategy_status as _get_paper_strategy_status
from rivus.mcp.tools import get_research_campaign as _legacy_alpha_campaign_read
from rivus.mcp.tools import get_signals as _get_signals
from rivus.mcp.tools import get_strategy_run_history as _get_strategy_run_history
from rivus.mcp.tools import get_strategy_status as _get_strategy_status
from rivus.mcp.tools import get_strategy_sync_requirements as _get_strategy_sync_requirements
from rivus.mcp.tools import get_trade_intents as _get_trade_intents
from rivus.mcp.tools import get_user_code as _get_user_code
from rivus.mcp.tools import get_workflow_dag as _get_workflow_dag
from rivus.mcp.tools import get_workflow_lineage as _get_workflow_lineage
from rivus.mcp.tools import get_workflow_next_step as _get_workflow_next_step
from rivus.mcp.tools import get_workflow_run as _get_workflow_run
from rivus.mcp.tools import get_workflow_state as _get_workflow_state
from rivus.mcp.tools import list_backtests as _list_backtests
from rivus.mcp.tools import list_ml_jobs as _list_ml_jobs
from rivus.mcp.tools import list_ml_models as _list_ml_models
from rivus.mcp.tools import list_research_campaigns as _legacy_alpha_campaign_list
from rivus.mcp.tools import list_workflows as _list_workflows
from rivus.mcp.tools import poll_compute_job as _poll_compute_job
from rivus.mcp.tools import record_execution_events as _record_execution_events
from rivus.mcp.tools import record_workflow_event as _record_workflow_event
from rivus.mcp.tools import (
    report_strategy_execution_state as _report_strategy_execution_state,
)
from rivus.mcp.tools import research_symbol_enrichment as _research_symbol_enrichment
from rivus.mcp.tools import run_backtest as _run_backtest
from rivus.mcp.tools import show_mining_progress as _show_mining_progress
from rivus.mcp.tools import start_autoresearch as _start_autoresearch
from rivus.mcp.tools import start_ml_experiment as _start_ml_experiment
from rivus.mcp.tools import start_ml_research_campaign as _start_ml_research_campaign
from rivus.mcp.tools import start_ml_training as _start_ml_training
from rivus.mcp.tools import start_paper_strategy as _start_paper_strategy
from rivus.mcp.tools import start_strategy as _start_strategy
from rivus.mcp.tools import submit_alpha as _submit_alpha
from rivus.mcp.tools import submit_formula_alpha as _submit_formula_alpha
from rivus.mcp.tools import submit_strategy as _submit_strategy
from rivus.mcp.tools import submit_user_code as _submit_user_code
from rivus.mcp.tools import validate_formula_alpha as _validate_formula_alpha
from rivus.mcp.tools import write_loop_proposals as _write_loop_proposals
from rivus.mcp.tools import write_ml_experiment_result as _write_ml_experiment_result
from rivus.mcp.tools_alpha_pool import get_alpha_pool_entry as _get_alpha_pool_entry
from rivus.mcp.tools_alpha_pool import get_alpha_pool_summary as _get_alpha_pool_summary

# ADR-031 §4.2 unified research-campaign verbs (kind=alpha|ml) and the ML
# per-user promotion verb. These are the phase-2/3b implementations that read
# the authenticated session user from context; the thin wrappers below adapt
# them to the token-first hosted signature the transport expects.
from rivus.mcp.tools_campaigns import answer_interview as _answer_interview
from rivus.mcp.tools_campaigns import get_campaign_logs as _get_campaign_logs
from rivus.mcp.tools_campaigns import get_research_campaign as _get_research_campaign
from rivus.mcp.tools_campaigns import list_research_campaigns as _list_research_campaigns
from rivus.mcp.tools_campaigns import search_recent_failures as _search_recent_failures
from rivus.mcp.tools_campaigns import start_research_campaign as _start_research_campaign
from rivus.mcp.tools_campaigns import steer_research_campaign as _steer_research_campaign
from rivus.mcp.tools_campaigns import stop_research_campaign as _stop_research_campaign
from rivus.mcp.tools_catalog import check_field_coverage as _check_field_coverage
from rivus.mcp.tools_catalog import check_signal_coverage as _check_signal_coverage
from rivus.mcp.tools_catalog import field_catalog as _field_catalog
from rivus.mcp.tools_catalog import get_field_availability as _get_field_availability
from rivus.mcp.tools_catalog import get_field_presence as _get_field_presence
from rivus.mcp.tools_catalog import instrument_catalog as _instrument_catalog
from rivus.mcp.tools_catalog import start_vendor_tick_ingest as _start_vendor_tick_ingest
from rivus.mcp.tools_contract import get_contract as _get_contract
from rivus.mcp.tools_dedup import dedup_alpha_context as _dedup_alpha_context
from rivus.mcp.tools_ml import promote_ml_model as _promote_ml_model
from rivus.mcp.tools_strategy_lifecycle import get_strategy as _get_strategy
from rivus.mcp.tools_strategy_lifecycle import list_active_engines as _list_active_engines
from rivus.mcp.tools_strategy_lifecycle import list_all_engines as _list_all_engines
from rivus.mcp.tools_strategy_lifecycle import list_strategies as _list_strategies
from rivus.mcp.tools_strategy_lifecycle import promote_strategy as _promote_strategy
from rivus.mcp.tools_strategy_lifecycle import strategy_action as _strategy_action
from rivus.mcp.tools_worldview import worldview as _worldview

_HOSTED_MCP_TOOL_ATTR = "__rivus_hosted_mcp_tool__"


def hosted_mcp_tool(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Mark a server wrapper as part of the hosted MCP tool catalog."""
    setattr(fn, _HOSTED_MCP_TOOL_ATTR, True)
    return fn


def is_hosted_mcp_tool(value: Any) -> bool:
    """Return whether ``value`` is an explicitly hosted MCP wrapper."""
    return bool(getattr(value, _HOSTED_MCP_TOOL_ATTR, False))


def hosted_tool_names() -> tuple[str, ...]:
    """Return hosted MCP tool names discovered from marked server wrappers."""
    return tuple(
        sorted(
            name
            for name, value in globals().items()
            if callable(value) and is_hosted_mcp_tool(value)
        )
    )


auth_me = hosted_mcp_tool(auth_me)


@hosted_mcp_tool
def get_agent_startup_guide(token: str) -> str:
    """Return the Rivus MCP startup router under an authenticated context.

    Binds the caller's user identity so the router can resolve resume context
    (campaigns awaiting confirmation or running). Unauthenticated callers cannot
    reach the hosted transport; the underlying tool still degrades gracefully to
    an ``AUTH_REQUIRED`` blocker when no session user is bound.
    """
    return invoke_authenticated_mcp_tool(token, _get_agent_startup_guide, {})


@hosted_mcp_tool
def get_guide(token: str, topic: str, if_guide_revision: str | None = None) -> str:
    """Return one one-pager agent guide's markdown verbatim (design §7.1).

    Pass ``if_guide_revision`` (from a prior response's ``revision``) for a
    not-modified read when the guide has not changed.
    """
    return invoke_authenticated_mcp_tool(
        token, _get_guide, {"topic": topic, "if_guide_revision": if_guide_revision}
    )


@hosted_mcp_tool
def get_contract(
    token: str,
    topic: str,
    worldview_id: str | None = None,
    if_contract_revision: str | None = None,
) -> str:
    """Return the machine-readable authoring contract for a guide topic (Spec 007).

    Read-only projection of the guide rules + worldview defaults + field /
    operator registries, revision-stamped for staleness detection
    (``if_contract_revision``). The human guides stay the primary layer; this
    tool is the ergonomic machine layer on top.
    """
    return invoke_authenticated_mcp_tool(
        token,
        _get_contract,
        {
            "topic": topic,
            "worldview_id": worldview_id,
            "if_contract_revision": if_contract_revision,
        },
    )


@hosted_mcp_tool
def start_alpha_mining(
    token: str,
    worldview_id: str,
    target_accepted_count: int,
    max_loops: int = 1_000_000,
    launch_spec: Mapping[str, object] | None = None,
    alpha_family: str | None = None,
    description: str | None = None,
    launch_mode: str | None = None,
    template_id: str | None = None,
) -> str:
    """Launch Rivus-managed cloud alpha mining through the hosted MCP surface.

    DEPRECATED (ADR-031 Phase 4): superseded by
    ``start_research_campaign(kind="alpha", ...)``. Still fully functional and
    registered on the hosted catalog; the response carries a ``deprecated`` /
    ``superseded_by`` signal pointing at the unified verb.
    """
    response = invoke_authenticated_mcp_tool(
        token,
        _start_autoresearch,
        {
            "alpha_family": alpha_family,
            "description": description,
            "max_loops": max_loops,
            "target_accepted_count": target_accepted_count,
            "runner": "cloud_agent_worker",
            "worldview_id": worldview_id,
            "launch_mode": launch_mode,
            "template_id": template_id,
            "launch_spec": dict(launch_spec) if launch_spec is not None else None,
        },
    )
    return annotate_deprecated(
        response, superseded_by=DEPRECATED_TOOL_SUPERSEDED_BY["start_alpha_mining"]
    )


def start_autoresearch(
    token: str,
    worldview_id: str,
    runner: str,
    max_loops: int,
    target_accepted_count: int,
    launch_mode: str | None = None,
    launch_spec: Mapping[str, object] | None = None,
    alpha_family: str | None = None,
    description: str | None = None,
    is_start: str | None = None,
    is_end: str | None = None,
    oos_start: str | None = None,
    oos_end: str | None = None,
    template_id: str | None = None,
) -> str:
    """Launch alpha mining through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _start_autoresearch,
        {
            "alpha_family": alpha_family,
            "description": description,
            "max_loops": max_loops,
            "target_accepted_count": target_accepted_count,
            "runner": runner,
            "is_start": is_start,
            "is_end": is_end,
            "oos_start": oos_start,
            "oos_end": oos_end,
            "worldview_id": worldview_id,
            "launch_mode": launch_mode,
            "template_id": template_id,
            "launch_spec": dict(launch_spec) if launch_spec is not None else None,
        },
    )


@hosted_mcp_tool
def submit_alpha(
    token: str,
    campaign_id: str,
    loop_num: int,
    worldview_id: str,
    alpha_id: str,
    title: str,
    hypothesis: str,
    alpha_family_code: str,
    alpha_family_class: str,
    is_start: str,
    is_end: str,
    implementation_plan: str,
    alpha_logic: Mapping[str, object],
    bar_frequency: str,
    universe: str | list[str] = "[]",
    oos_start: str | None = None,
    oos_end: str | None = None,
    rel_path: str | None = None,
) -> str:
    """Submit one local alpha candidate and dispatch evaluation."""
    return invoke_authenticated_mcp_tool(
        token,
        _submit_alpha,
        {
            "campaign_id": campaign_id,
            "loop_num": loop_num,
            "worldview_id": worldview_id,
            "alpha_id": alpha_id,
            "title": title,
            "hypothesis": hypothesis,
            "alpha_family_code": alpha_family_code,
            "alpha_family_class": alpha_family_class,
            "universe": universe,
            "is_start": is_start,
            "is_end": is_end,
            "oos_start": oos_start,
            "oos_end": oos_end,
            "implementation_plan": implementation_plan,
            "alpha_logic": dict(alpha_logic),
            "rel_path": rel_path,
            "bar_frequency": bar_frequency,
        },
    )


@hosted_mcp_tool
def validate_formula_alpha(token: str, formula: str, lookback_bars: int) -> str:
    """Validate and preview one FormulaEngine expression alpha without side effects."""
    return invoke_authenticated_mcp_tool(
        token,
        _validate_formula_alpha,
        {"formula": formula, "lookback_bars": lookback_bars},
    )


@hosted_mcp_tool
def submit_formula_alpha(
    token: str,
    campaign_id: str,
    loop_num: int,
    worldview_id: str,
    alpha_id: str,
    title: str,
    hypothesis: str,
    formula: str,
    lookback_bars: int,
    universe: str | list[str],
    is_start: str,
    is_end: str,
    implementation_plan: str,
    alpha_logic: Mapping[str, object],
    bar_frequency: str,
    oos_start: str | None = None,
    oos_end: str | None = None,
) -> str:
    """Submit one FormulaEngine-expression alpha candidate and dispatch evaluation."""
    return invoke_authenticated_mcp_tool(
        token,
        _submit_formula_alpha,
        {
            "campaign_id": campaign_id,
            "loop_num": loop_num,
            "worldview_id": worldview_id,
            "alpha_id": alpha_id,
            "title": title,
            "hypothesis": hypothesis,
            "formula": formula,
            "lookback_bars": lookback_bars,
            "universe": universe,
            "is_start": is_start,
            "is_end": is_end,
            "oos_start": oos_start,
            "oos_end": oos_end,
            "implementation_plan": implementation_plan,
            "alpha_logic": dict(alpha_logic),
            "bar_frequency": bar_frequency,
        },
    )


@hosted_mcp_tool
def worldview(token: str, action: str, params: WorldviewParams | None = None) -> str:
    """Manage worldviews through the authenticated MCP server surface.

    ``params`` accepts the object form or its JSON-string form; it is typed so
    MCP clients see a structured schema for the create/get/activate/update/
    delete action payloads.
    """
    params_str = (
        "{}"
        if params is None
        else WorldviewParams.model_validate(params).model_dump_json(exclude_unset=True)
    )
    return invoke_authenticated_mcp_tool(
        token,
        _worldview,
        {"action": action, "params": params_str},
    )


@hosted_mcp_tool
def instrument_catalog(token: str, asset_class: str = "") -> str:
    """List canonical instruments available for worldview editing."""
    return invoke_authenticated_mcp_tool(
        token,
        _instrument_catalog,
        {"asset_class": asset_class},
    )


@hosted_mcp_tool
def field_catalog(token: str) -> str:
    """List external (non-bar) field names for worldview/strategy field selection."""
    return invoke_authenticated_mcp_tool(
        token,
        _field_catalog,
        {},
    )


@hosted_mcp_tool
def start_vendor_tick_ingest(token: str, params_json: VendorTickIngestParams) -> str:
    """Queue a vendor tick/depth archive pull through the authenticated MCP surface.

    ``params_json`` accepts the object form or its JSON-string form; the route
    stays the authority on valid vendor/data_kind values and window ordering.
    """
    return invoke_authenticated_mcp_tool(
        token,
        _start_vendor_tick_ingest,
        {
            "params_json": VendorTickIngestParams.model_validate(params_json).model_dump_json(
                exclude_unset=True
            )
        },
    )


@hosted_mcp_tool
def get_field_availability(token: str, instrument_id: str) -> str:
    """Return per-field data availability for one instrument."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_field_availability,
        {"instrument_id": instrument_id},
    )


@hosted_mcp_tool
def check_field_coverage(
    token: str, instrument_ids: list[str], field_names: list[str] | None = None
) -> str:
    """Bulk-check field coverage across an instrument set in one call."""
    return invoke_authenticated_mcp_tool(
        token,
        _check_field_coverage,
        {"instrument_ids": instrument_ids, "field_names": field_names},
    )


@hosted_mcp_tool
def get_field_presence(
    token: str, field_name: str, instrument_id: str, start_date: str, end_date: str
) -> str:
    """Return date-level presence ranges for one field on one instrument."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_field_presence,
        {
            "field_name": field_name,
            "instrument_id": instrument_id,
            "start_date": start_date,
            "end_date": end_date,
        },
    )


@hosted_mcp_tool
def check_signal_coverage(
    token: str,
    worldview_id: str,
    alpha_signal_ids: list[str] | None = None,
    window_start: str | None = None,
    window_end: str | None = None,
) -> str:
    """Check per-alpha signal-parquet coverage against a training window."""
    return invoke_authenticated_mcp_tool(
        token,
        _check_signal_coverage,
        {
            "worldview_id": worldview_id,
            "alpha_signal_ids": alpha_signal_ids,
            "window_start": window_start,
            "window_end": window_end,
        },
    )


@hosted_mcp_tool
def start_research_campaign(
    token: str,
    kind: str,
    worldview_id: str,
    launch_spec: Mapping[str, object] | None = None,
    campaign_id: str | None = None,
    confirmed: bool = False,
    brief_token: str | None = None,
) -> str:
    """Launch or resume a unified research campaign (ADR-031 §4.2, §6).

    ``kind`` is ``alpha`` or ``ml`` (``strategy`` is Phase 3, rejected). A bare
    call mints/resumes an INTERVIEW draft; ``answer_interview`` completes it;
    calling again with ``confirmed=true`` plus the ``brief_token`` launches it.
    """
    return invoke_authenticated_mcp_tool(
        token,
        _start_research_campaign,
        {
            "kind": kind,
            "worldview_id": worldview_id,
            "launch_spec": dict(launch_spec) if launch_spec is not None else None,
            "campaign_id": campaign_id,
            "confirmed": confirmed,
            "brief_token": brief_token,
        },
    )


@hosted_mcp_tool
def answer_interview(
    token: str,
    campaign_id: str,
    answers: list[dict[str, object]],
) -> str:
    """Submit interview answers on a research-campaign draft (ADR-031 §6.1)."""
    return invoke_authenticated_mcp_tool(
        token,
        _answer_interview,
        {"campaign_id": campaign_id, "answers": answers},
    )


@hosted_mcp_tool
def get_research_campaign(token: str, campaign_id: str) -> str:
    """Read any research campaign (alpha/ml) with the ADR-031 envelope (§4.2)."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_research_campaign,
        {"campaign_id": campaign_id},
    )


@hosted_mcp_tool
def get_campaign_logs(token: str, campaign_name: str, offset: int = 0, limit: int = 100) -> str:
    """Poll new campaign activity-log entries since `offset` (ADR-031 envelope)."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_campaign_logs,
        {"campaign_name": campaign_name, "offset": offset, "limit": limit},
    )


@hosted_mcp_tool
def list_research_campaigns(
    token: str,
    kind: str | None = None,
    worldview_id: str | None = None,
    limit: int = 50,
) -> str:
    """List the session user's launched research campaigns (alpha/ml) (§4.2)."""
    return invoke_authenticated_mcp_tool(
        token,
        _list_research_campaigns,
        {"kind": kind, "worldview_id": worldview_id, "limit": limit},
    )


@hosted_mcp_tool
def search_recent_failures(
    token: str,
    kind: str | None = None,
    worldview_id: str | None = None,
    limit: int = 50,
) -> str:
    """Find the caller's recent failed research campaigns and stored diagnostics."""
    return invoke_authenticated_mcp_tool(
        token,
        _search_recent_failures,
        {"kind": kind, "worldview_id": worldview_id, "limit": limit},
    )


@hosted_mcp_tool
def steer_research_campaign(
    token: str,
    campaign_id: str,
    guidance: str | None = None,
    max_loops: int | None = None,
    target_accepted_count: int | None = None,
) -> str:
    """Redirect a RUNNING campaign: persist guidance and/or adjust bounds (§15.8)."""
    return invoke_authenticated_mcp_tool(
        token,
        _steer_research_campaign,
        {
            "campaign_id": campaign_id,
            "guidance": guidance,
            "max_loops": max_loops,
            "target_accepted_count": target_accepted_count,
        },
    )


@hosted_mcp_tool
def stop_research_campaign(token: str, campaign_id: str) -> str:
    """Gracefully stop a running research campaign (ADR-031 §5)."""
    return invoke_authenticated_mcp_tool(
        token,
        _stop_research_campaign,
        {"campaign_id": campaign_id},
    )


@hosted_mcp_tool
def promote_ml_model(token: str, model_id: str, worldview_id: str) -> str:
    """Promote a REGISTERED ML model into one worldview (ADR-031 §13.1)."""
    return invoke_authenticated_mcp_tool(
        token,
        _promote_ml_model,
        {"model_id": model_id, "worldview_id": worldview_id},
    )


@hosted_mcp_tool
def get_strategy(
    token: str,
    strategy_id: str,
    worldview_id: str = "",
    limit: int | None = None,
    status: str = "",
) -> str:
    """Read one strategy's lifecycle state, runtime, params, and source.

    NOTE: ``lifecycle_state`` does NOT indicate whether an engine is currently
    running — see the ``runtime`` block below, ``get_strategy_status``, or
    ``list_active_engines`` for actual liveness.

    ADR-031 Phase 3b. ``source`` carries the registered implementation's
    provenance (``source_ref``, ``source_version_id``, ``code_hash``,
    ``rel_path``, ``module_path``, ``class_name``) — pass ``source.source_ref``
    to ``get_user_code`` to read the strategy's code body. The user-code pointers
    are ``null`` for a strategy registered against a builtin/SDK class rather
    than submitted source.

    ``limit`` (1-500) caps the newest-first ``runtime.running_engines`` rows and
    ``status`` filters them (one exact engine status, or ``"active"`` for every
    non-terminal engine). Omit both for the full unbounded list;
    ``runtime.is_running`` never depends on either. Also returns
    ``effective_params`` — the resolved parameter set an engine for this strategy
    id launches with, which ``list_strategies`` does not carry.
    """
    return invoke_authenticated_mcp_tool(
        token,
        _get_strategy,
        {
            "strategy_id": strategy_id,
            "worldview_id": worldview_id,
            "limit": limit,
            "status": status,
        },
    )


@hosted_mcp_tool
def list_strategies(
    token: str,
    worldview_id: str = "",
    lifecycle_state: str = "",
    limit: int | None = None,
    offset: int = 0,
) -> str:
    """List registry strategies, optionally filtered by worldview / lifecycle state.

    Each row carries the same projection ``get_strategy`` returns, including the
    ``source`` provenance pointer, minus three detail-only blocks: ``runtime``,
    ``effective_params``, and ``backtest_metrics.job_history`` (ADR-141 —
    job_history is an unbounded nested list, unsafe to multiply across every
    row of a page). For a strategy's backtest job history, call
    ``list_backtests(strategy_id=...)``. For the full single-strategy detail
    view, call ``get_strategy(strategy_id=...)``. NOTE: ``lifecycle_state`` does
    NOT indicate whether an engine is currently running — see
    ``is_running``/``active_engine_count`` below, ``get_strategy_status``, or
    ``list_active_engines`` for actual liveness.

    ``is_running`` (bool) and ``active_engine_count`` (int) are computed from one
    shared per-user engine projection for the whole listing (ADR-134) — matched by
    the literal registered ``strategy_id`` only, no variant-id expansion.

    ``limit`` (1-500) and ``offset`` page the filtered rows; omit ``limit`` for all
    of them. ``total_count`` always reports the pre-paging match count.
    """
    return invoke_authenticated_mcp_tool(
        token,
        _list_strategies,
        {
            "worldview_id": worldview_id,
            "lifecycle_state": lifecycle_state,
            "limit": limit,
            "offset": offset,
        },
    )


@hosted_mcp_tool
def list_active_engines(token: str, mode: str = "", status: str = "") -> str:
    """List every one of the caller's currently non-terminal paper/live engines.

    One filter over the shared per-user engine projection (ADR-134) — not one
    ``get_strategy_status`` call per registered strategy. ``mode`` (``"paper"`` or
    ``"live"``, omit for both) and ``status`` (one exact engine status, or
    ``"active"`` for every non-terminal status) accept the same values and reject an
    unusable value the same way ``get_strategy_status`` does. Each row omits
    per-engine worker-runtime observability (no ``batch_job_id``, no distinct
    ``started_at``) — this listing never fans out to the trading worker; call
    ``get_strategy_status`` for that per-engine detail once you know which engine
    you need it for.
    """
    return invoke_authenticated_mcp_tool(
        token,
        _list_active_engines,
        {"mode": mode, "status": status},
    )


@hosted_mcp_tool
def list_all_engines(token: str) -> str:
    """Admin-only: every paper/live engine of EVERY tenant, view-only (ADR-152).

    Non-admin callers are denied with ``TIER_NOT_ALLOWED`` before any store read.
    Unlike ``list_active_engines`` (the caller's own non-terminal engines only), this
    lists every tenant's engines including terminal ones — a crashed ``FAILED`` engine
    whose ``desired_state`` is still ``running`` is exactly the case no per-user tool
    can surface.

    Each row adds ``desired_state``, the CURRENT lease triple
    (``lease_worker_id``/``lease_expires_at``/``lease_epoch``, no acquisition history)
    and the bounded run-record aggregates (``trade_count``/``total_pnl``/``final_equity``)
    to the standard engine row, plus the declared ``env`` this server's engines belong
    to. Every field is an O(1) scalar already on the engine-job meta — no trading-worker
    fan-out. For an engine's per-trade detail call ``get_engine_trades`` as that
    engine's owner; it is deliberately not admin-widened.
    """
    return invoke_authenticated_mcp_tool(token, _list_all_engines, {})


@hosted_mcp_tool
def promote_strategy(
    token: str, strategy_id: str, to: str, approval_code: str = "", geo: str | None = None
) -> str:
    """Gated promotion of a strategy to ``live`` (ADR-031 §6.4).

    ``to="paper"`` is rejected — start paper trading via ``start_strategy(mode="paper")``.

    Two-step flow: no ``approval_code`` exists until you make the first call. Call
    once with ``approval_code`` omitted — that call ALWAYS fails with
    ``HUMAN_APPROVAL_REQUIRED`` and issues a single-use code delivered out of band
    to the user via the Rivus UI (Strategies → pending approvals) and email. Never
    ask the user for a code before that first call; there is none yet. Then retry
    with ``approval_code=<the code the user relays back>``.

    ``geo`` optionally pins the geography this strategy's BROKER order traffic
    egresses from — one of ``EgressGeo`` (``"us"``, ``"jp"``). It proxies only
    the exchange adapter's HTTP session; compute and state always stay in the
    primary region. Persisted on the strategy record, so a restart or watchdog
    relaunch keeps it. Omitting it preserves any geo already stored rather than
    reverting to ``"us"`` — a silent revert would submit orders from a
    geoblocked IP and look like a broker outage.

    This docstring is the description remote MCP agents see; keep it identical to
    the in-process ``promote_strategy`` docstring in ``tools_strategy_lifecycle``.
    If the two ever diverge, this one is authoritative.
    """
    return invoke_authenticated_mcp_tool(
        token,
        _promote_strategy,
        {
            "strategy_id": strategy_id,
            "to": to,
            "approval_code": approval_code,
            "geo": geo,
        },
    )


@hosted_mcp_tool
def research_symbol_enrichment(token: str, symbol: str, asset_class: str = "stock") -> str:
    """Fetch live fundamental/alt-data enrichment through the hosted MCP boundary."""
    return invoke_authenticated_mcp_tool(
        token,
        _research_symbol_enrichment,
        {"symbol": symbol, "asset_class": asset_class},
    )


@hosted_mcp_tool
def data_adapters_status(token: str) -> str:
    """Report fundamental-data adapter availability through the hosted MCP boundary."""
    return invoke_authenticated_mcp_tool(token, _data_adapters_status, {})


@hosted_mcp_tool
def run_backtest(
    token: str,
    strategy_id: str,
    start_date: str = "",
    end_date: str = "",
    initial_capital: Decimal = Decimal("10000"),
    config_overrides: BacktestConfigOverrides | None = None,
    days_per_job: int | None = None,
    batch_semantics: str = "stateful",
    memory_profile: str | None = None,
    period: str | None = None,
) -> str:
    """Queue a strategy backtest through the authenticated hosted MCP boundary.

    ``config_overrides`` accepts the object form or its JSON-string form (e.g.
    ``{"instruments": ["BTC"]}``) with engine/risk/frequency settings plus the
    routing keys ``instruments`` / ``worldview_id`` / ``prediction_universes``
    / ``variant_id`` / ``reference_instruments``. Unrecognized keys are
    rejected by name — call ``get_guide('backtest-config')`` for the full
    accepted-key schema. ``memory_profile`` may be ``"standard"`` (4 GiB),
    ``"medium_memory"`` (8 GiB), or ``"high_memory"`` (16 GiB).
    This is a starting tier retained for later backtests of the same worldview;
    only the authenticated scheduler can raise it after explicit Batch OOM.

    Pass ``period='is'`` or ``period='oos'`` to use the active worldview's
    ``is_period``/``oos_period`` (leave ``start_date``/``end_date`` empty).
    """
    payload: dict[str, Any] = {
        "strategy_id": strategy_id,
        "start_date": start_date,
        "end_date": end_date,
        "initial_capital": initial_capital,
        "config_overrides": (
            "{}"
            if config_overrides is None
            else BacktestConfigOverrides.model_validate(config_overrides).model_dump_json()
        ),
    }
    if period is not None:
        payload["period"] = period
    if days_per_job is not None or batch_semantics != "stateful":
        payload.update(
            {
                "days_per_job": days_per_job,
                "batch_semantics": batch_semantics,
            }
        )
    if memory_profile is not None:
        payload["memory_profile"] = memory_profile
    return invoke_authenticated_mcp_tool(
        token,
        _run_backtest,
        payload,
    )


@hosted_mcp_tool
def get_backtest_job(token: str, job_id: str, log_tail: int = 40) -> str:
    """Return durable backtest job status and summary for a job_id."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_backtest_job,
        {"job_id": job_id, "log_tail": log_tail},
    )


@hosted_mcp_tool
def get_backtest_logs(token: str, job_id: str, offset: int = 0, tail: int = 200) -> str:
    """Poll new backtest log lines since `offset`; returns a cursor for the next poll."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_backtest_logs,
        {"job_id": job_id, "offset": offset, "tail": tail},
    )


@hosted_mcp_tool
def cancel_backtest(token: str, job_id: str) -> str:
    """Cancel a queued or running backtest job; safe no-op on an already-terminal job."""
    return invoke_authenticated_mcp_tool(
        token,
        _cancel_backtest,
        {"job_id": job_id},
    )


@hosted_mcp_tool
def list_backtests(
    token: str,
    strategy_id: str | None = None,
    source: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> str:
    """List the caller's backtest jobs, optionally filtered by strategy/source.

    ``since``/``until`` are inclusive ISO8601 bounds on ``created_at``; ``limit``
    (1-500, newest first) and ``offset`` page the filtered rows.
    """
    return invoke_authenticated_mcp_tool(
        token,
        _list_backtests,
        {
            "strategy_id": strategy_id,
            "source": source,
            "since": since,
            "until": until,
            "limit": limit,
            "offset": offset,
        },
    )


@hosted_mcp_tool
def get_backtest_artifacts(
    token: str,
    job_id: str,
    artifact: str,
    limit: int = 500,
    offset: int = 0,
    timeline_table: str = "equity_curve",
) -> str:
    """Return persisted trades, round trips, equity curve, or timeline rows."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_backtest_artifacts,
        {
            "job_id": job_id,
            "artifact": artifact,
            "limit": limit,
            "offset": offset,
            "timeline_table": timeline_table,
        },
    )


@hosted_mcp_tool
def get_artifact_ticket(
    token: str,
    job_id: str,
    artifact: str,
    artifact_name: str | None = None,
) -> str:
    """Issue a short-lived single-use download ticket for one artifact blob.

    ``artifact`` is the blob's key relative to the job's result prefix (e.g.
    ``timeline/equity_curve.parquet``). The response carries ``size_bytes``,
    md5/sha256 checksums, and a single-use ``download_url`` that expires in
    15 minutes; ``artifact_name`` optionally overrides the saved file name.
    See ``docs/mcp/result-archive.md`` for the archive contract.
    """
    return invoke_authenticated_mcp_tool(
        token,
        _get_artifact_ticket,
        {"job_id": job_id, "artifact": artifact, "artifact_name": artifact_name},
    )


@hosted_mcp_tool
def get_artifact_chunk(
    token: str,
    job_id: str,
    artifact: str,
    offset: int = 0,
    length: int = MAX_ARTIFACT_CHUNK_BYTES,
    ticket_id: str = "",
) -> str:
    """Read one base64 artifact chunk via its single-use ticket."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_artifact_chunk,
        {
            "job_id": job_id,
            "artifact": artifact,
            "offset": offset,
            "length": length,
            "ticket_id": ticket_id,
        },
    )


@hosted_mcp_tool
def strategy_action(token: str, strategy_id: str, action: str) -> str:
    """Apply a lifecycle action: pause / resume / stop / retire / demote."""
    return invoke_authenticated_mcp_tool(
        token,
        _strategy_action,
        {"strategy_id": strategy_id, "action": action},
    )


@hosted_mcp_tool
def get_alpha_mining_campaign(token: str, campaign_id: str) -> str:
    """Read one cloud alpha-mining campaign through the hosted MCP surface.

    DEPRECATED (ADR-031 Phase 4): superseded by ``get_research_campaign``, which
    reclaimed that base name for any campaign kind. Behaviour is unchanged from
    the pre-unification alias: a thin wrapper over the legacy alpha-only campaign
    read (``rivus.mcp.tools.get_research_campaign``). Still fully functional and
    registered on the hosted catalog; the response carries a ``deprecated`` /
    ``superseded_by`` signal pointing at the unified verb.
    """
    response = invoke_authenticated_mcp_tool(
        token,
        _legacy_alpha_campaign_read,
        {"campaign_id": campaign_id},
    )
    return annotate_deprecated(
        response, superseded_by=DEPRECATED_TOOL_SUPERSEDED_BY["get_alpha_mining_campaign"]
    )


@hosted_mcp_tool
def list_alpha_mining_campaigns(
    token: str,
    limit: int = 50,
    worldview_id: str | None = None,
) -> str:
    """List cloud alpha-mining campaigns through the hosted MCP surface.

    DEPRECATED (ADR-031 Phase 4): superseded by ``list_research_campaigns``.
    Behaviour is unchanged from the pre-unification alias: a thin wrapper over
    the legacy alpha-only campaign list (``rivus.mcp.tools.list_research_campaigns``).
    Still fully functional and registered on the hosted catalog; the response
    carries a ``deprecated`` / ``superseded_by`` signal pointing at the unified
    verb.
    """
    response = invoke_authenticated_mcp_tool(
        token,
        _legacy_alpha_campaign_list,
        {"limit": limit, "worldview_id": worldview_id},
    )
    return annotate_deprecated(
        response, superseded_by=DEPRECATED_TOOL_SUPERSEDED_BY["list_alpha_mining_campaigns"]
    )


def show_mining_progress(
    token: str,
    id: str,
    status: str,
    progress: float,
    eta: str = "",
    campaigns_json: str = "[]",
    survivors_json: str = "[]",
) -> str:
    """Render alpha-mining progress through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _show_mining_progress,
        {
            "id": id,
            "status": status,
            "progress": progress,
            "eta": eta,
            "campaigns_json": campaigns_json,
            "survivors_json": survivors_json,
        },
    )


@hosted_mcp_tool
def get_alpha_pool_summary(token: str, worldview_id: str, limit: int = 10) -> str:
    """Read Alpha Pool summary through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_alpha_pool_summary,
        {"worldview_id": worldview_id, "limit": limit},
    )


@hosted_mcp_tool
def get_alpha_pool_entry(token: str, worldview_id: str, alpha_id: str) -> str:
    """Read one Alpha Pool entry's metrics through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_alpha_pool_entry,
        {"worldview_id": worldview_id, "alpha_id": alpha_id},
    )


@hosted_mcp_tool
def dedup_alpha_context(
    token: str,
    worldview_id: str,
    source: str = "",
    description: str = "",
    formula: str = "",
    allowed_data: "list[str] | None" = None,
    campaign_id: str = "",
) -> str:
    """Read-only pre-submission duplicate-risk verdict through the hosted surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _dedup_alpha_context,
        {
            "worldview_id": worldview_id,
            "source": source,
            "description": description,
            "formula": formula,
            "allowed_data": allowed_data,
            "campaign_id": campaign_id,
        },
    )


def start_ml_research_campaign(
    token: str,
    worldview_id: str,
    target_loops: int = 5,
    max_days_per_experiment: int | None = None,
    description: str | None = None,
) -> str:
    """Launch autonomous ML research through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _start_ml_research_campaign,
        {
            "worldview_id": worldview_id,
            "target_loops": target_loops,
            "max_days_per_experiment": max_days_per_experiment,
            "description": description,
        },
    )


@hosted_mcp_tool
def get_ml_training_setup(token: str, worldview_id: str) -> str:
    """Check ML training readiness through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_ml_training_setup,
        {"worldview_id": worldview_id},
    )


@hosted_mcp_tool
def start_ml_experiment(token: str, params_json: str) -> str:
    """Launch a bounded ML experiment through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _start_ml_experiment,
        {"params_json": params_json},
    )


@hosted_mcp_tool
def start_ml_training(token: str, params_json: MlTrainingParams) -> str:
    """Launch final/full ML training through the authenticated MCP server surface.

    ``params_json`` accepts the object form or its JSON-string form; the typed
    model enforces the required fields and rejects worldview-derived date
    fields before dispatch.
    """
    return invoke_authenticated_mcp_tool(
        token,
        _start_ml_training,
        {
            "params_json": MlTrainingParams.model_validate(params_json).model_dump_json(
                exclude_unset=True
            )
        },
    )


@hosted_mcp_tool
def get_ml_job(token: str, job_id: str) -> str:
    """Read one ML training job through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_ml_job,
        {"job_id": job_id},
    )


@hosted_mcp_tool
def get_ml_job_logs(token: str, job_id: str, offset: int = 0, tail: int = 200) -> str:
    """Poll new ML job log lines since `offset`; returns a cursor for the next poll."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_ml_job_logs,
        {"job_id": job_id, "offset": offset, "tail": tail},
    )


@hosted_mcp_tool
def list_ml_jobs(token: str, limit: int = 50) -> str:
    """List ML training jobs through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _list_ml_jobs,
        {"limit": limit},
    )


@hosted_mcp_tool
def list_ml_models(token: str, limit: int = 50) -> str:
    """List ML models through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _list_ml_models,
        {"limit": limit},
    )


@hosted_mcp_tool
def get_ml_model(token: str, model_id: str) -> str:
    """Read one ML model through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_ml_model,
        {"model_id": model_id},
    )


@hosted_mcp_tool
def get_ml_diagnostics(token: str, model_id: str) -> str:
    """Read one ML model's training diagnostics through the authenticated MCP surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_ml_diagnostics,
        {"model_id": model_id},
    )


def write_ml_experiment_result(
    token: str,
    campaign_id: str,
    loop_num: int,
    job_id: str,
    hypothesis: str,
    verdict: str,
    metrics_json: str,
    notes: str = "",
) -> str:
    """Persist an ML research loop result through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _write_ml_experiment_result,
        {
            "campaign_id": campaign_id,
            "loop_num": loop_num,
            "job_id": job_id,
            "hypothesis": hypothesis,
            "verdict": verdict,
            "metrics_json": metrics_json,
            "notes": notes,
        },
    )


@hosted_mcp_tool
def get_user_code(token: str, source_ref: str) -> str:
    """Return the immutable user-authored source for a source_ref."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_user_code,
        {"source_ref": source_ref},
    )


@hosted_mcp_tool
def submit_user_code(
    token: str,
    artifact_type: str,
    artifact_id: str,
    rel_path: str,
    source_code: str,
    class_name: str,
    worldview_id: str | None = None,
    campaign_id: str | None = None,
    bar_frequency: str = "1h",
) -> str:
    """Submit user-owned code through the authenticated MCP server surface.

    ``bar_frequency`` is the worldview bar frequency threaded into ml_feature
    interface validation (ADR-031 §8.2); without it every hosted call silently
    validated against 1h, wrongly rejecting families authored for 4h/1d worldviews.
    """
    return invoke_authenticated_mcp_tool(
        token,
        _submit_user_code,
        {
            "artifact_type": artifact_type,
            "artifact_id": artifact_id,
            "rel_path": rel_path,
            "source_code": source_code,
            "class_name": class_name,
            "worldview_id": worldview_id,
            "campaign_id": campaign_id,
            "bar_frequency": bar_frequency,
        },
    )


def write_loop_proposals(
    token: str,
    campaign_id: str,
    loop_num: int,
    proposals: list[dict[str, object]],
) -> str:
    """Persist alpha-mining loop proposals through the authenticated MCP surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _write_loop_proposals,
        {
            "campaign_id": campaign_id,
            "loop_num": loop_num,
            "proposals": proposals,
        },
    )


@hosted_mcp_tool
def dispatch_eval(
    token: str,
    alpha_family: str,
    is_start: str,
    is_end: str,
    campaign_id: str,
    loop_num: int,
    bar_frequency: str,
    universe: str | list[str] = "[]",
    worldview_id: str | None = None,
    session_dir: str | None = None,
    oos_start: str | None = None,
    oos_end: str | None = None,
    alpha_source_ref: str | None = None,
    admission_phase: bool = False,
    prediction_universes: str | list[dict[str, Any]] = "[]",
) -> str:
    """Dispatch alpha evaluation through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _dispatch_eval,
        {
            "alpha_family": alpha_family,
            "universe": universe,
            "is_start": is_start,
            "is_end": is_end,
            "campaign_id": campaign_id,
            "loop_num": loop_num,
            "worldview_id": worldview_id,
            "session_dir": session_dir,
            "oos_start": oos_start,
            "oos_end": oos_end,
            "alpha_source_ref": alpha_source_ref,
            "admission_phase": admission_phase,
            "bar_frequency": bar_frequency,
            "prediction_universes": prediction_universes,
        },
    )


@hosted_mcp_tool
def poll_compute_job(token: str, job_id: str) -> str:
    """Poll alpha-evaluation compute status through the authenticated MCP surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _poll_compute_job,
        {"job_id": job_id},
    )


@hosted_mcp_tool
def check_integration_readiness(token: str, workspace_id: str, broker: str) -> str:
    """Check local-agent broker/Rivus readiness through the authenticated MCP surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _check_integration_readiness,
        {"workspace_id": workspace_id, "broker": broker},
    )


@hosted_mcp_tool
def start_strategy(
    token: str,
    strategy_id: str,
    mode: str = "paper",
    initial_capital: float | None = None,
    geo: str | None = None,
) -> str:
    """Start a paper or live strategy engine through the authenticated MCP surface.

    ``geo`` optionally pins where this strategy's broker order traffic egresses
    from ("us" | "jp"); it is persisted on the strategy record and survives
    restarts. Omit it unless a broker geoblocks the default egress IP.
    """
    return invoke_authenticated_mcp_tool(
        token,
        _start_strategy,
        {
            "strategy_id": strategy_id,
            "mode": mode,
            "initial_capital": initial_capital,
            "geo": geo,
        },
    )


@hosted_mcp_tool
def start_paper_strategy(
    token: str,
    strategy_id: str,
    initial_capital: float | None = None,
) -> str:
    """Start a paper strategy through the authenticated MCP surface (alias)."""
    return invoke_authenticated_mcp_tool(
        token,
        _start_paper_strategy,
        {"strategy_id": strategy_id, "initial_capital": initial_capital},
    )


@hosted_mcp_tool
def submit_strategy(
    token: str,
    strategy_id: str,
    worldview_id: str,
    class_name: str,
    source_code: str = "",
    source_ref: str = "",
    rel_path: str = "",
    display_name: str = "",
    description: str = "",
    variant_id: str = "",
    lifecycle_mode: str = "backtest",
    label: str = "",
    universe: list[str] | str | None = None,
    bar_frequency: str = "",
    default_params: Mapping[str, object] | str | None = None,
    param_overrides: Mapping[str, object] | str | None = None,
    parent_strategy_id: str = "",
    variant_kind: str = "",
    change_description: str = "",
) -> str:
    """Submit/register a strategy implementation through the MCP surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _submit_strategy,
        {
            "strategy_id": strategy_id,
            "worldview_id": worldview_id,
            "class_name": class_name,
            "source_code": source_code,
            "source_ref": source_ref,
            "rel_path": rel_path,
            "display_name": display_name,
            "description": description,
            "variant_id": variant_id,
            "lifecycle_mode": lifecycle_mode,
            "label": label,
            "universe": universe,
            "bar_frequency": bar_frequency,
            "default_params": default_params,
            "param_overrides": param_overrides,
            "parent_strategy_id": parent_strategy_id,
            "variant_kind": variant_kind,
            "change_description": change_description,
        },
    )


@hosted_mcp_tool
def get_strategy_status(
    token: str,
    strategy_id: str,
    mode: str = "",
    limit: int | None = None,
    status: str = "",
) -> str:
    """Read paper/live strategy runtime status through the authenticated MCP surface.

    ``limit`` (1-500) caps the newest-first ``durable_jobs`` rows and ``status``
    filters them (one exact engine status, or ``"active"`` for every non-terminal
    engine). Omit both for the full unbounded list; ``is_running`` never depends on
    either.
    """
    return invoke_authenticated_mcp_tool(
        token,
        _get_strategy_status,
        {"strategy_id": strategy_id, "mode": mode, "limit": limit, "status": status},
    )


@hosted_mcp_tool
def get_paper_strategy_status(
    token: str,
    strategy_id: str,
    limit: int | None = None,
    status: str = "",
) -> str:
    """Read paper strategy runtime status through the authenticated MCP surface (alias)."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_paper_strategy_status,
        {"strategy_id": strategy_id, "limit": limit, "status": status},
    )


@hosted_mcp_tool
def get_engine_logs(
    token: str, strategy_id: str, mode: str, offset: int = 0, tail: int = 200
) -> str:
    """Poll new engine log lines for a strategy's running engine since ``offset``.

    Returns a cursor (``next_offset``) for the next poll.
    """
    return invoke_authenticated_mcp_tool(
        token,
        _get_engine_logs,
        {"strategy_id": strategy_id, "mode": mode, "offset": offset, "tail": tail},
    )


@hosted_mcp_tool
def get_signals(token: str, engine_id: str, since: str = "1970-01-01T00:00:00Z") -> str:
    """Read paper engine signals through the authenticated MCP surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_signals,
        {"engine_id": engine_id, "since": since},
    )


@hosted_mcp_tool
def get_engine_trades(
    token: str,
    engine_id: str,
    limit: int = 500,
    since: str = "1970-01-01T00:00:00Z",
) -> str:
    """Read durable engine trade history through the authenticated MCP surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_engine_trades,
        {
            "engine_id": engine_id,
            "limit": limit,
            "since": since,
        },
    )


@hosted_mcp_tool
def get_strategy_run_history(token: str, strategy_id: str, mode: str = "", limit: int = 50) -> str:
    """Read paper/live per-dispatch run history through the authenticated MCP surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_strategy_run_history,
        {"strategy_id": strategy_id, "mode": mode, "limit": limit},
    )


@hosted_mcp_tool
def get_strategy_sync_requirements(
    token: str,
    engine_id: str,
    broker: str,
    cursor: Mapping[str, object] | str,
) -> str:
    """Read production sync requirements through the authenticated MCP surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_strategy_sync_requirements,
        {
            "engine_id": engine_id,
            "broker": broker,
            "cursor": cursor,
        },
    )


@hosted_mcp_tool
def report_strategy_execution_state(
    token: str,
    strategy_id: str,
    mode: str,
    broker: str,
    broker_snapshot: Mapping[str, object] | str,
    order_events: list[object] | str,
    order_events_complete_as_of: str,
    cursor: Mapping[str, object] | str,
) -> str:
    """Ingest broker order events into the trade-intent outbox (ADR-050 write path)."""
    return invoke_authenticated_mcp_tool(
        token,
        _report_strategy_execution_state,
        {
            "strategy_id": strategy_id,
            "mode": mode,
            "broker": broker,
            "broker_snapshot": broker_snapshot,
            "order_events": order_events,
            "order_events_complete_as_of": order_events_complete_as_of,
            "cursor": cursor,
        },
    )


@hosted_mcp_tool
def get_trade_intents(
    token: str,
    strategy_id: str,
    mode: str,
    broker: str,
) -> str:
    """Pure read of the trade-intent outbox (ADR-050 read path)."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_trade_intents,
        {
            "strategy_id": strategy_id,
            "mode": mode,
            "broker": broker,
        },
    )


@hosted_mcp_tool
def record_execution_events(
    token: str,
    engine_id: str,
    broker: str,
    execution_events: list[object] | str,
) -> str:
    """Record broker MCP execution events through the authenticated MCP surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _record_execution_events,
        {
            "engine_id": engine_id,
            "broker": broker,
            "execution_events": execution_events,
        },
    )


def list_workflows(token: str, workspace_id: str) -> str:
    """List workflow DAGs through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _list_workflows,
        {"workspace_id": workspace_id},
    )


def get_workflow_dag(token: str, workspace_id: str, workflow_id: str, dag_version: int) -> str:
    """Read a workflow DAG through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_workflow_dag,
        {
            "workspace_id": workspace_id,
            "workflow_id": workflow_id,
            "dag_version": dag_version,
        },
    )


def create_workflow_run(
    token: str,
    workflow_id: str,
    workspace_id: str,
    dag_version: int,
    research_executor: str,
    idempotency_key: str,
) -> str:
    """Create a durable workflow run through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _create_workflow_run,
        {
            "workflow_id": workflow_id,
            "workspace_id": workspace_id,
            "dag_version": dag_version,
            "research_executor": research_executor,
            "idempotency_key": idempotency_key,
        },
    )


def get_workflow_run(token: str, workspace_id: str, workflow_run_id: str) -> str:
    """Read a workflow run through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_workflow_run,
        {"workspace_id": workspace_id, "workflow_run_id": workflow_run_id},
    )


def get_workflow_state(token: str, workspace_id: str, workflow_run_id: str) -> str:
    """Read workflow state through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_workflow_state,
        {"workspace_id": workspace_id, "workflow_run_id": workflow_run_id},
    )


def get_workflow_next_step(token: str, workspace_id: str, workflow_run_id: str) -> str:
    """Read workflow next-step guidance through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_workflow_next_step,
        {"workspace_id": workspace_id, "workflow_run_id": workflow_run_id},
    )


def record_workflow_event(
    token: str,
    workspace_id: str,
    workflow_run_id: str,
    event_type: str,
    node_id: str,
    artifact_id: str,
    payload: dict[str, object] | str,
    idempotency_key: str,
) -> str:
    """Record a durable workflow event through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _record_workflow_event,
        {
            "workspace_id": workspace_id,
            "workflow_run_id": workflow_run_id,
            "event_type": event_type,
            "node_id": node_id,
            "artifact_id": artifact_id,
            "payload": payload,
            "idempotency_key": idempotency_key,
        },
    )


def get_workflow_lineage(token: str, workspace_id: str, workflow_run_id: str) -> str:
    """Read workflow artifact lineage through the authenticated MCP server surface."""
    return invoke_authenticated_mcp_tool(
        token,
        _get_workflow_lineage,
        {"workspace_id": workspace_id, "workflow_run_id": workflow_run_id},
    )


__all__ = [
    "answer_interview",
    "auth_login",
    "auth_me",
    "bind_rivus_user_token",
    "check_integration_readiness",
    "create_workflow_run",
    "data_adapters_status",
    "dedup_alpha_context",
    "get_agent_startup_guide",
    "get_alpha_mining_campaign",
    "get_alpha_pool_summary",
    "get_guide",
    "get_ml_diagnostics",
    "get_ml_job",
    "get_ml_model",
    "get_ml_training_setup",
    "get_signals",
    "get_research_campaign",
    "get_engine_trades",
    "get_strategy",
    "get_strategy_run_history",
    "get_strategy_status",
    "get_strategy_sync_requirements",
    "get_trade_intents",
    "get_workflow_dag",
    "get_workflow_lineage",
    "get_workflow_next_step",
    "get_workflow_run",
    "get_workflow_state",
    "hosted_mcp_tool",
    "hosted_tool_names",
    "invoke_authenticated_mcp_tool",
    "is_hosted_mcp_tool",
    "list_alpha_mining_campaigns",
    "list_ml_jobs",
    "list_ml_models",
    "list_research_campaigns",
    "list_strategies",
    "list_workflows",
    "poll_compute_job",
    "promote_ml_model",
    "promote_strategy",
    "record_execution_events",
    "record_workflow_event",
    "report_strategy_execution_state",
    "research_symbol_enrichment",
    "run_backtest",
    "show_mining_progress",
    "start_alpha_mining",
    "start_autoresearch",
    "start_ml_experiment",
    "start_ml_research_campaign",
    "start_ml_training",
    "start_research_campaign",
    "start_strategy",
    "start_vendor_tick_ingest",
    "steer_research_campaign",
    "stop_research_campaign",
    "strategy_action",
    "submit_alpha",
    "submit_formula_alpha",
    "validate_formula_alpha",
    "worldview",
    "write_ml_experiment_result",
]
