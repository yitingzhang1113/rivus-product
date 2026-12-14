"""MCP tools for user-agent production strategy sync."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Final, Protocol

from fastapi import HTTPException

from flow_framework.v3.runner import ExecutionMode
from rivus import engine_registry
from rivus.engine_run_record import (
    ENGINE_RUN_RECORD_TRADES_LIMIT,
    final_equity_from_equity_history,
)
from rivus.job_store import _JOB_ID_RE, live_relevant_engine_statuses
from rivus.mcp.broker_sync import (
    BrokerSyncAdapter,
    _intent_record_to_wire,
    resolve_broker_adapter,
    supported_sync_brokers,
)
from rivus.mcp.contracts import ErrorCode, StrategyLifecycleState, ok_envelope
from rivus.mcp.tools_base import (
    _error_response,
    _log_tool,
    _session_user_id,
)
from rivus.status_constants import JobStatus
from rivus.strategy_lifecycle import derive_run_state
from rivus.strategy_registry_service import (
    _META_KEY,
    EXECUTION_OWNER_USER_AGENT,
    SIGNAL_DELIVERY_MCP_PULL,
    StrategyNotFoundError,
    StrategyRegistryError,
    merge_effective_strategy_params,
    upsert_strategy,
    uses_trade_intent_outbox,
)
from rivus.strategy_runtime_status import (
    EngineRowDetail,
    EngineRowPayloadWithAdminDetail,
    RuntimeEngineView,
    RuntimeStatusProjection,
    RuntimeStatusStoreError,
    any_engine_running,
    compute_runtime_status,
    engine_status_filter_error,
    render_engine_row,
    resolve_engine_status_filter,
    resolve_strategy_worldview,
    select_engine_views,
)
from rivus.worker.runtime_observability import (
    RuntimeAttempt,
    RuntimeObservability,
    normalize_durable_status,
    redact_and_cap_log_tail,
    runtime_unavailable,
    safe_timestamp,
    sanitize_runtime_attempts,
    sanitize_runtime_observability,
)

_logger = logging.getLogger(__name__)


class _TradingWorkerServer(Protocol):
    def _get_trading_worker_url(self) -> str: ...

    def _internal_worker_headers(self) -> dict[str, str]: ...


class _EngineRunningCas(Protocol):
    def cas_mark_engine_running(
        self,
        job_id: str,
        *,
        expected_status: str | None,
        expected_error: str | None,
    ) -> bool: ...


class _JobStoreServer(Protocol):
    def _get_job_store(self) -> _EngineRunningCas: ...


class _ReconcileServer(_TradingWorkerServer, _JobStoreServer, Protocol):
    """Server surface for interrupted→running reconciliation: worker URL + job store."""


_AUTH_REQUIRED_MESSAGE: Final[str] = "Live strategy sync tools require an authenticated Rivus user"
_SUPPORTED_BROKERS: Final[tuple[str, ...]] = supported_sync_brokers()
_PAPER_MODE: Final[str] = ExecutionMode.PAPER.value
_LIVE_MODE: Final[str] = ExecutionMode.LIVE.value
_ENGINE_START_MODES: Final[tuple[str, ...]] = (_PAPER_MODE, _LIVE_MODE)
# ADR-050 §4: how long a strategy may go without a fresh
# report_strategy_execution_state call before a read flags
# state_report_overdue=true. 6x the reference executor's default 5s poll
# interval — generous enough to absorb a missed cycle or transient hiccup
# without flapping, tight enough to surface a genuinely stalled executor.
_STATE_REPORT_OVERDUE_THRESHOLD_MS: Final[int] = 30_000
_DURABLE_STORE_UNAVAILABLE_MESSAGE: Final[str] = "Strategy runtime state is temporarily unavailable"
_MAX_RUNTIME_OBSERVABILITY_WORKERS: Final[int] = 4
_TRADE_HISTORY_RUNTIME_FIELDS: Final[frozenset[str]] = frozenset({"status", "started_at"})
_BROKER_SNAPSHOT_REQUIRED: Final[str] = "broker_snapshot_required"
_BROKER_SNAPSHOT_STALE: Final[str] = "broker_snapshot_stale"
_ORDER_EVENTS_REQUIRED: Final[str] = "order_events_required"
_ORDER_EVENT_INVALID: Final[str] = "order_event_invalid"
_ORDER_EVENTS_STALE: Final[str] = "order_events_stale"
_BROKER_MISMATCH: Final[str] = "broker_mismatch"
_SNAPSHOT_MISSING_FIELD: Final[str] = "broker_snapshot_missing_field"
_BROKER_SNAPSHOT_FUTURE: Final[str] = "broker_snapshot_future"
_ORDER_EVENTS_FUTURE: Final[str] = "order_events_future"
_STRATEGY_LIFECYCLE_MODES: Final[tuple[str, ...]] = ("backtest", "paper", "live")
_MAX_SNAPSHOT_AGE_MS: Final[int] = 5_000
# Snapshot fields every broker must carry; broker-specific fields come from the
# resolved adapter's ``snapshot_field_spec`` (ADR-045 broker-adapter seam).
_GENERIC_SNAPSHOT_FIELDS: Final[tuple[str, ...]] = ("broker", "as_of")


def _required_snapshot_fields(adapter: BrokerSyncAdapter) -> tuple[str, ...]:
    return _GENERIC_SNAPSHOT_FIELDS + adapter.snapshot_field_spec()


def _latest_engine_activity_from_logs(
    engine_id: str,
    engine_dict: Mapping[str, object],
) -> dict[str, object] | None:
    """Return the latest structured engine activity visible to the MCP process."""
    logs = engine_dict.get("logs")
    if not isinstance(logs, list):
        return None

    for log_line in reversed(logs):
        if not isinstance(log_line, str):
            continue
        try:
            log_entry = json.loads(log_line)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(log_entry, dict):
            continue
        if log_entry.get("event_type") != "STRATEGY_EVALUATED":
            continue
        timestamp = log_entry.get("timestamp")
        if not isinstance(timestamp, str):
            continue
        parsed = _parse_timestamp(timestamp)
        if parsed is None:
            continue
        activity: dict[str, object] = {
            "source": "engine_logs",
            "engine_id": engine_id,
            "event_type": "STRATEGY_EVALUATED",
            "timestamp": parsed.isoformat(),
        }
        for key in ("instrument_id", "frequency", "evaluation_state", "signal_count"):
            if key in log_entry:
                activity[key] = log_entry[key]
        return activity

    return None


def _runtime_activity_from_observation(
    engine_id: str,
    observation: Mapping[str, object],
    observed_at: datetime,
) -> dict[str, object] | None:
    """Return a client-safe runtime activity event when the worker sees a live engine."""
    runtime = sanitize_runtime_observability(observation)
    if runtime["lifecycle"] != "running":
        return None
    return {
        "source": "worker_runtime",
        "engine_id": engine_id,
        "event_type": "ENGINE_RUNTIME_OBSERVED",
        "timestamp": observed_at.isoformat(),
        "runtime": runtime["runtime"],
        "lifecycle": runtime["lifecycle"],
        "batch_job_id": runtime["batch_job_id"],
        "started_at": runtime["timestamps"]["started_at"],
        "startup_stage": runtime["startup_stage"],
        "diagnostic_summary": runtime["diagnostic_summary"],
    }


def _activity_timestamp(activity: Mapping[str, object] | None) -> datetime | None:
    if activity is None:
        return None
    timestamp = activity.get("timestamp")
    return _parse_timestamp(timestamp) if isinstance(timestamp, str) else None


def _newer_activity(
    current: dict[str, object] | None,
    candidate: dict[str, object] | None,
) -> dict[str, object] | None:
    if candidate is None:
        return current
    current_ts = _activity_timestamp(current)
    candidate_ts = _activity_timestamp(candidate)
    if current_ts is None or (candidate_ts is not None and candidate_ts > current_ts):
        return candidate
    return current


def _state_report_status(
    *,
    last_reported_at: object,
    executor_report_overdue: bool,
) -> str:
    if not executor_report_overdue:
        return "fresh"
    if last_reported_at:
        return "executor_report_overdue"
    return "no_executor_report"


_SELF_EXECUTING_ACTIVE: Final[str] = "engine_active_self_executing"
_SELF_EXECUTING_IDLE: Final[str] = "self_executing_no_outbox"


def _activity_status(
    *,
    last_activity: Mapping[str, object] | None,
    state_report_status: str,
    outbox_routed: bool | None,
) -> str:
    # ``outbox_routed is False`` means the strategy's effective params were
    # positively resolved and do NOT carry execution_owner=user_agent (or the
    # other outbox-routing declarations — see uses_trade_intent_outbox): this
    # strategy self-executes simulated fills in-engine and will NEVER produce
    # a trade intent or an executor report, by design (ADR-045/050 only wraps
    # target instruments in IntentEmittingAdapter). Reporting
    # "no_executor_report"/"engine_running_without_executor_report" here would
    # be a permanent false alarm — see get_trade_intents docstring. Only a
    # confirmed False short-circuits; None (strategy record unresolved, e.g.
    # not yet registered) falls through to the prior staleness-based logic
    # unchanged, since routing genuinely cannot be determined.
    if outbox_routed is False:
        return _SELF_EXECUTING_ACTIVE if last_activity is not None else _SELF_EXECUTING_IDLE
    if last_activity is None:
        return state_report_status
    if state_report_status == "fresh":
        return "engine_active"
    if state_report_status == "no_executor_report":
        return "engine_running_without_executor_report"
    return "engine_active_executor_report_stale"


def _required_order_event_fields(adapter: BrokerSyncAdapter) -> tuple[str, ...]:
    return adapter.order_event_field_spec()


@_log_tool
def check_integration_readiness(workspace_id: str, broker: str) -> str:
    """Check whether a local agent has the minimum Rivus-side integration contract."""
    user_id = _authenticated_user_id_or_error()
    if user_id is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, _AUTH_REQUIRED_MESSAGE)
    if not workspace_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "workspace_id is required")
    broker_name = _normalize_broker(broker)
    if broker_name is None:
        return _error_response(ErrorCode.INVALID_REQUEST, _supported_broker_error())
    return ok_envelope(
        {
            "readiness": {
                "workspace_id": workspace_id,
                "broker": broker_name,
                "rivus_auth": "ok",
                "broker_mcp_detection": "agent_owned",
                "required_agent_capabilities": [
                    f"{broker_name}.account_snapshot",
                    f"{broker_name}.positions",
                    f"{broker_name}.open_orders",
                    f"{broker_name}.order_events",
                    f"{broker_name}.order_preview",
                ],
                "required_rivus_tools": [
                    "get_strategy_sync_requirements",
                    "get_trade_intents",
                    "report_strategy_execution_state",
                    "record_execution_events",
                ],
                "status": "ready_for_agent_broker_probe",
            }
        }
    )


@_log_tool
def submit_strategy(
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
    universe: Sequence[str] | str | None = None,
    bar_frequency: str = "",
    default_params: Mapping[str, object] | str | None = None,
    param_overrides: Mapping[str, object] | str | None = None,
    parent_strategy_id: str = "",
    variant_kind: str = "",
    change_description: str = "",
) -> str:
    """Submit/register a StrategyBase implementation as a first-class strategy.

    Rivus no longer creates parent/child strategy variants from this tool. A
    changed strategy is represented by the same ``strategy_id`` with a bumped
    registry version; a distinct candidate must be submitted with its own
    ``strategy_id``.
    """
    user_id = _authenticated_user_id_or_error()
    if user_id is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, _AUTH_REQUIRED_MESSAGE)
    clean_strategy_id = strategy_id.strip()
    clean_worldview_id = worldview_id.strip()
    clean_class_name = class_name.strip()
    clean_variant_id = variant_id.strip()
    clean_parent_id = parent_strategy_id.strip()
    storage_strategy_id = clean_variant_id or clean_strategy_id
    clean_lifecycle_mode = lifecycle_mode.strip()
    if not clean_strategy_id:
        return _error_response(ErrorCode.INVALID_REQUEST, "strategy_id is required")
    if not clean_worldview_id:
        return _error_response(ErrorCode.INVALID_REQUEST, "worldview_id is required")
    if not clean_class_name:
        return _error_response(ErrorCode.INVALID_REQUEST, "class_name is required")
    if clean_lifecycle_mode not in _STRATEGY_LIFECYCLE_MODES:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "lifecycle_mode must be one of: backtest, paper, live"
        )
    if clean_parent_id or variant_kind.strip():
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "parent/child strategy variants are deprecated. Submit this candidate as its "
            "own strategy_id, or resubmit the existing strategy_id to create a new version.",
        )
    # Real-money safety: submit_strategy must NEVER mint a live variant. A live
    # variant is the signal `strategy_is_live_approved`/`derive_lifecycle_state`
    # read to decide a real-money launch is human-approved, so allowing an
    # unapproved caller to register one here would forge that approval (a live
    # engine could then start with no promote_strategy human-approval code).
    # Live variants may only be created by the approval-gated promote path
    # (_promote_live → _ensure_deploy_variant, post approval-code consumption).
    if clean_lifecycle_mode == _LIVE_MODE:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "submit_strategy cannot register a live variant — going live requires "
            'human approval via promote_strategy(strategy_id, to="live"). Submit '
            'with lifecycle_mode="paper" or "backtest".',
        )
    try:
        parsed_default_params = _parse_strategy_params(default_params, "default_params")
        parsed_param_overrides = _parse_strategy_params(param_overrides, "param_overrides")
        model_version = _extract_model_version(parsed_param_overrides, parsed_default_params)
        if model_version is not None:
            model_error = _validate_strategy_model_version(
                user_id=user_id,
                worldview_id=clean_worldview_id,
                model_version=model_version,
            )
            if model_error is not None:
                return _error_response(ErrorCode.INVALID_REQUEST, model_error)
        _apply_strategy_submission_runtime_fields(
            parsed_param_overrides,
            universe=universe,
            bar_frequency=bar_frequency,
        )
        resolved_module_path, source = _resolve_or_submit_strategy_source(
            user_id=user_id,
            worldview_id=clean_worldview_id,
            strategy_id=storage_strategy_id,
            source_code=source_code,
            source_ref=source_ref,
            rel_path=rel_path,
            class_name=clean_class_name,
        )

        strategy_params = {**parsed_default_params, **parsed_param_overrides}
        strategy, strategy_status = upsert_strategy(
            user_id=user_id,
            worldview_id=clean_worldview_id,
            strategy_id=storage_strategy_id,
            module_path=resolved_module_path,
            class_name=clean_class_name,
            display_name=label.strip() or display_name.strip() or storage_strategy_id,
            description=description,
            default_params=strategy_params,
            source_metadata=source,
        )
    except (RuntimeError, ValueError, StrategyRegistryError) as exc:
        return _error_response(ErrorCode.INTERNAL_ERROR, str(exc))

    next_tool = "start_strategy" if clean_lifecycle_mode in _ENGINE_START_MODES else "run_backtest"
    return ok_envelope(
        {
            "strategy_submission": {
                "status": "ready",
                "strategy_id": storage_strategy_id,
                "submitted_strategy_id": clean_strategy_id,
                "worldview_id": clean_worldview_id,
                "lifecycle_mode": clean_lifecycle_mode,
                "module_path": resolved_module_path,
                "class_name": clean_class_name,
                "source": source,
                "strategy": strategy,
                "strategy_status": strategy_status,
                "version": strategy[_META_KEY]["version_number"],
                "next_tool": next_tool,
                "start_params": (
                    {"strategy_id": storage_strategy_id, "mode": clean_lifecycle_mode}
                    if clean_lifecycle_mode in _ENGINE_START_MODES
                    else None
                ),
            }
        }
    )


def _extract_model_version(
    param_overrides: Mapping[str, object],
    default_params: Mapping[str, object],
) -> object | None:
    """Return the ``model_version`` param when present (overrides win over defaults)."""
    if "model_version" in param_overrides:
        return param_overrides["model_version"]
    if "model_version" in default_params:
        return default_params["model_version"]
    return None


def _validate_strategy_model_version(
    *,
    user_id: str,
    worldview_id: str,
    model_version: object,
) -> str | None:
    """Enforce that a referenced ML model exists, is owned, and is PROMOTED.

    Returns an error string when the reference is invalid, else ``None``. The
    model is stored at ``models/{user_id}/{worldview_id}/{model_version}/`` so a
    read under the submitting user's identity structurally blocks cross-user
    references — a model owned by another user is simply not found. There is no
    fallback: a present-but-unpromoted (or missing) model fails the submission.
    """
    from flow_framework.v3.paths import get_storage_backend
    from rivus.mcp.contracts import MlModelState
    from rivus.ml_model_registry import lifecycle_state_for_metadata, read_model_metadata

    if not isinstance(model_version, str) or not model_version.strip():
        return "model_version must be a non-empty string when provided in strategy params"
    clean_model_version = model_version.strip()

    backend = get_storage_backend()
    try:
        metadata = read_model_metadata(
            backend,
            user_id=user_id,
            worldview_id=worldview_id,
            model_id=clean_model_version,
        )
    except FileNotFoundError:
        return (
            f"model_version {clean_model_version!r} does not exist for worldview "
            f"{worldview_id!r} under your account — train and promote it first "
            "(get_ml_training_setup → start_ml_training → promote_ml_model)"
        )

    state = lifecycle_state_for_metadata(metadata)
    if state != MlModelState.PROMOTED.value:
        return (
            f"model_version {clean_model_version!r} is in state {state!r}, not "
            f"{MlModelState.PROMOTED.value!r}; promote it with promote_ml_model "
            "before submitting a strategy that trades it"
        )
    return None


def _parse_strategy_params(
    value: Mapping[str, object] | str | None,
    field_name: str,
) -> dict[str, object]:
    if value is None:
        return {}
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str):
        if not value.strip():
            return {}
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{field_name} must be valid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ValueError(f"{field_name} must decode to a JSON object")
        return dict(parsed)
    raise ValueError(f"{field_name} must be an object or JSON object string")


def _apply_strategy_submission_runtime_fields(
    param_overrides: dict[str, object],
    *,
    universe: Sequence[str] | str | None,
    bar_frequency: str,
) -> None:
    if universe is not None:
        parsed_universe = _parse_strategy_universe(universe)
        if parsed_universe:
            param_overrides.setdefault("instruments", parsed_universe)
    clean_bar_frequency = bar_frequency.strip()
    if clean_bar_frequency:
        param_overrides.setdefault("primary_frequency", clean_bar_frequency)
        param_overrides.setdefault("bar_frequencies", [clean_bar_frequency])


def _parse_strategy_universe(universe: Sequence[str] | str) -> list[str]:
    if isinstance(universe, str):
        if not universe.strip():
            return []
        try:
            parsed = json.loads(universe)
        except json.JSONDecodeError as exc:
            raise ValueError(f"universe must be valid JSON: {exc}") from exc
    else:
        parsed = list(universe)
    if not isinstance(parsed, list) or any(not isinstance(item, str) for item in parsed):
        raise ValueError("universe must be a list of strings or JSON array string")
    return [item for item in parsed if item.strip()]


def _resolve_or_submit_strategy_source(
    *,
    user_id: str,
    worldview_id: str,
    strategy_id: str,
    source_code: str,
    source_ref: str,
    rel_path: str,
    class_name: str,
) -> tuple[str, dict[str, object]]:
    clean_source = source_code.strip()
    clean_source_ref = source_ref.strip()
    if clean_source and clean_source_ref:
        raise ValueError("provide either source_ref or source_code, not both")
    if clean_source_ref:
        from rivus.alpha_source_store import read_alpha_source_version_metadata

        metadata = read_alpha_source_version_metadata(source_ref=clean_source_ref)
        if metadata.get("user_id") != user_id:
            raise ValueError(
                "strategy source_ref belongs to a different user: "
                f"expected={user_id!r} stored={metadata.get('user_id')!r}"
            )
        if metadata.get("artifact_type") != "strategy":
            raise ValueError(
                f"strategy source_ref must have artifact_type 'strategy', got "
                f"{metadata.get('artifact_type')!r}"
            )
        if metadata.get("class_name") != class_name:
            raise ValueError(
                "strategy source_ref class mismatch: "
                f"expected={class_name!r} stored={metadata.get('class_name')!r}"
            )
        module_path = str(metadata.get("module_path") or "").strip()
        code_hash = str(metadata.get("code_hash") or "").strip()
        object_key = str(
            metadata.get("object_key") or metadata.get("code_object_key") or ""
        ).strip()
        rel_path_from_meta = str(metadata.get("rel_path") or rel_path or "").strip()
        if not module_path:
            raise ValueError("strategy source_ref metadata missing module_path")
        if not code_hash:
            raise ValueError("strategy source_ref metadata missing code_hash")
        if not object_key:
            raise ValueError("strategy source_ref metadata missing object_key")
        return module_path, {
            "kind": "submitted_user_code",
            "source_ref": clean_source_ref,
            "source_version_id": metadata.get("version_id"),
            "source_object_key": object_key,
            "code_hash": code_hash,
            "rel_path": rel_path_from_meta,
        }
    if clean_source:
        if not rel_path.strip():
            raise ValueError("rel_path is required when source_code is provided")
        from rivus.mcp.tools_code import submit_user_code

        source_result = json.loads(
            submit_user_code(
                artifact_type="strategy",
                artifact_id=strategy_id,
                rel_path=rel_path,
                source_code=source_code,
                class_name=class_name,
                worldview_id=worldview_id,
            )
        )
        if source_result.get("ok") is not True:
            err = source_result.get("error")
            raise ValueError(
                str(err.get("message") if isinstance(err, dict) else (err or source_result))
            )
        source_data = source_result.get("data")
        if not isinstance(source_data, dict):
            raise ValueError("submit_user_code returned a malformed envelope")
        submitted_module_path = str(source_data.get("module_path") or "").strip()
        if not submitted_module_path:
            raise ValueError("submit_user_code did not return module_path")
        return submitted_module_path, {
            "kind": "submitted_user_code",
            "source_ref": source_data.get("source_ref"),
            "source_version_id": source_data.get("source_version_id"),
            "source_object_key": source_data.get("source_object_key"),
            "code_hash": source_data.get("code_hash"),
            "rel_path": source_data.get("rel_path"),
        }
    raise ValueError("source_ref or source_code is required")


@_log_tool
def start_strategy(
    strategy_id: str,
    mode: str = _PAPER_MODE,
    initial_capital: float | None = None,
    geo: str | None = None,
) -> str:
    """Start a paper or live engine after backtest; ensures deploy variant and launches.

    Default ``mode`` is ``paper``. Does not run ``promote_strategy`` gates.
    ``mode=live`` launches a live engine; capital ``LIVE`` still requires
    ``promote_strategy(to=\"live\")``.

    ``initial_capital``, when given, must be positive and is threaded into the
    launched variant's stored config. When omitted, the launched variant falls back
    to the ``RIVUS_DEFAULT_PAPER_CAPITAL`` env-var-configurable default (see
    ``rivus.mcp.tools_strategy_lifecycle._default_paper_capital``).

    ``geo`` optionally pins the geography this strategy's BROKER order traffic
    egresses from — one of ``EgressGeo`` (``"us"``, ``"jp"``). It proxies only
    the exchange adapter's HTTP session; compute, state, and market data always
    stay in the primary region. Use it when a broker geoblocks the default
    egress IP. The value is persisted on the strategy record, so restarts and
    watchdog relaunches keep it; omitting it on a relaunch preserves whatever
    was set before rather than silently reverting to ``"us"``.
    """
    user_id = _authenticated_user_id_or_error()
    if user_id is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, _AUTH_REQUIRED_MESSAGE)
    clean_strategy_id = strategy_id.strip()
    if not clean_strategy_id:
        return _error_response(ErrorCode.INVALID_REQUEST, "strategy_id is required")
    clean_mode = mode.strip().lower()
    if clean_mode not in _ENGINE_START_MODES:
        return _error_response(
            ErrorCode.INVALID_REQUEST, f"mode must be one of: {', '.join(_ENGINE_START_MODES)}"
        )
    if initial_capital is not None and initial_capital <= 0:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "initial_capital must be a positive number"
        )

    from flow_framework.v3.contracts.egress_geo import EgressGeo

    clean_geo: str | None = None
    if geo is not None:
        try:
            clean_geo = EgressGeo(geo.strip().lower()).value
        except ValueError:
            return _error_response(
                ErrorCode.INVALID_REQUEST,
                f"geo must be one of: {', '.join(g.value for g in EgressGeo)}",
            )

    from rivus.mcp.contracts import StrategyLifecycleState
    from rivus.mcp.tools_strategy_lifecycle import (
        _ensure_deploy_variant,
        execution_identity_for_variant,
    )
    from rivus.strategy_registry_service import StrategyNotFoundError, set_lifecycle_state
    from rivus.strategy_runtime_status import strategy_is_live_approved

    try:
        worldview_id, gate_record = resolve_strategy_worldview(user_id, "", clean_strategy_id)
    except StrategyNotFoundError:
        return _error_response(ErrorCode.NOT_FOUND, f"strategy {clean_strategy_id!r} not found")
    gate_strategy_id = clean_strategy_id

    # Real-money gate: start_strategy is an UNAPPROVED entry point, so a live
    # engine may only launch for a strategy already human-approved to LIVE via
    # promote_strategy(to="live"). Otherwise fail loudly before any live deploy
    # variant is created. Paper is never gated. The decision keys off the parent
    # strategy (gate_strategy_id/gate_record); the error message keys off the id
    # the caller passed for a clear message.
    live_launch_approved = clean_mode == _LIVE_MODE and strategy_is_live_approved(
        user_id, worldview_id, gate_strategy_id, gate_record
    )
    if clean_mode == _LIVE_MODE and not live_launch_approved:
        return _error_response(
            ErrorCode.GATE_FAILED,
            f"strategy {clean_strategy_id!r} is not approved for live trading; "
            'run promote_strategy(strategy_id, to="live") and complete the '
            "approval-code flow before starting a live engine",
        )

    # ADR-054: the variant-registry launch guard is enforced inside
    # ``_ensure_deploy_variant`` (the shared choke point for start / promote /
    # demote), so a bypass here surfaces as ``ensure_err`` below.
    variant_id, ensure_err = _ensure_deploy_variant(
        user_id,
        worldview_id,
        gate_strategy_id,
        gate_record,
        clean_mode,
        initial_capital,
        egress_geo=clean_geo,
    )
    if ensure_err is not None:
        return _error_response(ErrorCode.INVALID_REQUEST, ensure_err)

    try:
        import rivus.server as server

        started = server._start_live_strategy_for_user(
            variant_id, clean_mode, user_id, live_launch_approved=live_launch_approved
        )
    except HTTPException as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, _http_exception_message(exc))

    if clean_mode == _PAPER_MODE:
        set_lifecycle_state(
            user_id, worldview_id, gate_strategy_id, StrategyLifecycleState.PAPER.value
        )
    execution_identity = execution_identity_for_variant(
        user_id,
        worldview_id,
        gate_strategy_id,
        variant_id,
        clean_mode,
        gate_record,
    )

    return ok_envelope(
        {
            "strategy": {
                "status": "started",
                "strategy_id": variant_id,
                "execution_identity": execution_identity,
                "lifecycle_state": (
                    StrategyLifecycleState.PAPER.value if clean_mode == _PAPER_MODE else None
                ),
                **started,
            }
        }
    )


@_log_tool
def start_paper_strategy(strategy_id: str, initial_capital: float | None = None) -> str:
    """Back-compat wrapper for ``start_strategy(..., mode=\"paper\")``."""
    payload = json.loads(
        start_strategy(strategy_id, mode=_PAPER_MODE, initial_capital=initial_capital)
    )
    if payload.get("ok") is not True:
        return json.dumps(payload)
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    started = data.get("strategy") or {}
    return ok_envelope({"paper_strategy": dict(started)})


@_log_tool
def get_strategy_status(
    strategy_id: str,
    mode: str = "",
    limit: int | None = None,
    status: str = "",
) -> str:
    """Return running and durable engine state for a catalog strategy.

    Optional ``mode`` filters to ``paper`` or ``live``; omit for both. Delegates to the
    shared ``compute_runtime_status`` projection (RV-paper-status-read-paths-fdea), so
    this surface and ``get_strategy(...).runtime`` can never disagree on which engines
    belong to this strategy.

    ``status`` keeps only ``durable_jobs`` rows with that exact engine status, or
    ``"active"`` to drop every terminally finished engine; ``limit`` (1-500) caps how
    many newest-first rows come back, and omitting it returns every row. Neither
    affects ``running`` or ``is_running`` — liveness is always derived from the full
    engine set — and ``durable_count`` always reports how many rows matched the
    ``status`` filter before ``limit`` was applied.

    ``run_state`` (``StrategyRunState``:
    ``RUNNING``/``STOPPED``/``RECOVERING``/``IDLE``/``NEEDS_ATTENTION``)
    is the same orthogonal intent-vs-liveness signal ``get_strategy``/``list_strategies``
    surface — derived from this same ``mode``-narrowed engine set, so it can never
    disagree with ``running``/``is_running`` on this response.
    """
    user_id = _authenticated_user_id_or_error()
    if user_id is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, _AUTH_REQUIRED_MESSAGE)
    clean_strategy_id = strategy_id.strip()
    if not clean_strategy_id:
        return _error_response(ErrorCode.INVALID_REQUEST, "strategy_id is required")
    clean_mode = mode.strip().lower()
    if clean_mode and clean_mode not in _ENGINE_START_MODES:
        return _error_response(
            ErrorCode.INVALID_REQUEST, f"mode must be one of: {', '.join(_ENGINE_START_MODES)}"
        )
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if limit is not None and (not isinstance(limit, int) or limit < 1 or limit > 500):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "limit must be an integer between 1 and 500"
        )
    status_error = engine_status_filter_error(status)
    if status_error is not None:
        return _error_response(ErrorCode.INVALID_REQUEST, status_error)

    try:
        projection = compute_runtime_status(user_id, clean_strategy_id, mode=clean_mode or None)
    except RuntimeStatusStoreError:
        _logger.exception("mcp_strategy_runtime_store_unavailable")
        return _error_response(ErrorCode.WORKER_UNAVAILABLE, _DURABLE_STORE_UNAVAILABLE_MESSAGE)

    running, durable = _narrow_projection_for_mode(projection, clean_mode)

    # These projection rows have already passed the strategy, mode, and owner
    # filters. Only paper engines are eligible for a worker runtime refresh;
    # the MCP process never contacts AWS Batch directly.
    import rivus.server as server

    paper_engine_ids = sorted(
        {view.engine_id for view in (*running, *durable) if view.mode == _PAPER_MODE}
    )
    runtime_by_engine_id = _worker_runtime_observability(server, paper_engine_ids)

    # A Spot reclaim flips the durable status to ``interrupted``, but AWS Batch
    # auto-retries the same job onto a new host: the durable record then reports
    # the engine dead while its runtime observability (computed live from Batch)
    # reports it running. Reconcile the stale terminal status back to running here
    # via the shared CAS before building the response; on success the projection is
    # recomputed so ``is_running`` and every row reflect the flip. This read-time
    # reconciler shares its decision+write core with the server-startup
    # auto-restart guard (``reconcile_interrupted_engine_if_batch_running``), which
    # applies the same Batch-liveness check before dispatching a takeover so a
    # deploy-time restart cannot double-run an engine still alive on a retry.
    if _reconcile_batch_running_over_interrupted(server, durable, runtime_by_engine_id):
        try:
            projection = compute_runtime_status(user_id, clean_strategy_id, mode=clean_mode or None)
        except RuntimeStatusStoreError:
            _logger.exception("mcp_strategy_runtime_store_unavailable")
            return _error_response(ErrorCode.WORKER_UNAVAILABLE, _DURABLE_STORE_UNAVAILABLE_MESSAGE)
        running, durable = _narrow_projection_for_mode(projection, clean_mode)

    # Filter/sort/slice only the durable rows handed back over the wire. Every
    # derived answer above and below — the reconciler's input, the runtime
    # observability lookup, and ``is_running`` — keeps reading the full view set,
    # so a caller-supplied page can never change the liveness answer.
    selected_durable, durable_count = select_engine_views(
        durable, statuses=resolve_engine_status_filter(status), limit=limit
    )
    durable_jobs = [
        _engine_view(view, runtime_by_engine_id.get(view.engine_id)) for view in selected_durable
    ]

    # run_state (AC3): this endpoint is engine-runtime-only (PAPER/LIVE), never
    # BACKTEST, so derive_run_state's PAPER/LIVE/RETIRED branches -- identical
    # logic across all three -- apply regardless of which stage the strategy's
    # registry record actually carries. StrategyLifecycleState.PAPER is used
    # as the non-BACKTEST sentinel so no extra registry-record fetch is
    # needed on this surface.
    #
    # Q1 fix (reviewer finding on PR #1382): derive from the mode-NARROWED
    # `running`/`durable` (the same sets `is_running` below is computed from),
    # never the raw `projection`. A blank `mode` narrows `projection.effective`
    # down to `_ENGINE_START_MODES` rows only (`_narrow_projection_for_mode`);
    # a legacy row with `mode=None` survives in the raw `projection` but drops
    # out of `running`, so deriving `run_state` from `projection` directly
    # could disagree with this same payload's own `is_running` field.
    # `running` is already mode-narrowed from `projection.effective`, which
    # `compute_runtime_status` constructs via `RuntimeStatusProjection.from_views`
    # -- i.e. `running` already includes any durable-only row via that union, so
    # `from_views`'s own re-application here is idempotent. Going through the
    # factory (rather than the dataclass constructor directly) keeps this the
    # one construction path for the type, per RV-engine-view-durable-union-1945.
    narrowed_projection = RuntimeStatusProjection.from_views(
        engine_id_set=projection.engine_id_set,
        merged=running,
        durable=durable,
    )
    run_state = derive_run_state(
        StrategyLifecycleState.PAPER,
        runtime_projection=narrowed_projection,
        has_active_backtest=False,
    )

    return ok_envelope(
        {
            "strategy": {
                "strategy_id": clean_strategy_id,
                "mode": clean_mode or None,
                "running": [
                    _engine_view(view, runtime_by_engine_id.get(view.engine_id)) for view in running
                ],
                "durable_jobs": durable_jobs,
                "durable_count": durable_count,
                "durable_returned": len(durable_jobs),
                "is_running": any_engine_running(running),
                "run_state": run_state.value,
            }
        }
    )


@_log_tool
def get_paper_strategy_status(
    strategy_id: str,
    limit: int | None = None,
    status: str = "",
) -> str:
    """Back-compat wrapper for ``get_strategy_status(..., mode=\"paper\")``."""
    payload = json.loads(
        get_strategy_status(strategy_id, mode=_PAPER_MODE, limit=limit, status=status)
    )
    if payload.get("ok") is not True:
        return json.dumps(payload)
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    engine_status = data["strategy"]
    return ok_envelope(
        {
            "paper_strategy": {
                "strategy_id": engine_status["strategy_id"],
                "running": engine_status["running"],
                "durable_jobs": engine_status["durable_jobs"],
                "durable_count": engine_status["durable_count"],
                "durable_returned": engine_status["durable_returned"],
                "is_running": bool(engine_status["is_running"]),
            }
        }
    )


@_log_tool
def get_strategy_run_history(strategy_id: str, mode: str = "", limit: int = 50) -> str:
    """List per-dispatch paper/live run history for a catalog strategy.

    One row per ``start_strategy`` dispatch (per ``engine_id``), newest
    first — no calendar-day rollup. Uses the shared ``compute_runtime_status``
    projection (RV-paper-status-read-paths-fdea) for strategy-id/variant
    matching and user/mode filtering, so this tool can never disagree with
    ``get_strategy_status`` on which engines belong to this strategy.
    Dispatch identity/status fields (``strategy_id``, ``mode``, ``status``,
    ``created_at``) come from that projection; ``started_at`` and the raw
    ``trades``/``equity_history`` come from a per-engine durable meta lookup.
    Optional ``mode`` filters to ``paper`` or ``live``; omit for both. Each
    row carries summary stats (``trade_count``, ``total_pnl``,
    ``final_equity``): the running engine snapshots them into the durable meta
    each time a bar seals (``rivus.engine_run_record``), so a stopped OR a
    Batch-dispatched engine reports its real stats straight from that meta. A
    dispatch running in *this* process with live in-memory stats (a local-dev
    in-process engine that carries ``trades``/``equity_history``) is preferred
    for freshness; a server-dispatched Batch engine leaves only a bookkeeping
    stub here, so its durable meta wins. ``trade_count`` counts every
    well-formed trade record;
    ``total_pnl`` sums only the subset with a numeric ``pnl`` (``None`` when
    none do) — the two can legitimately disagree on the same row. Use
    ``get_strategy_status`` for full live/in-memory detail on one dispatch.

    Each row also carries ``attempts``: the per-AWS-Batch-attempt history for
    that dispatch, oldest first, each with its own
    ``batch_job_id``/``started_at``/``finished_at``/``exit_code``/
    ``terminal_error``. One dispatch can silently span many Batch submissions
    (a crash restart re-submits under the same engine id), so the row's single
    ``started_at`` describes only the FIRST start; ``attempts`` is where a
    restart chain becomes visible. ``restart_count`` is ``len(attempts) - 1``,
    or ``None`` when the trading worker could not be reached — never 0, so a
    degraded read is not mistaken for a clean run. Only rows within ``limit``
    are enriched.
    """
    user_id = _authenticated_user_id_or_error()
    if user_id is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, _AUTH_REQUIRED_MESSAGE)
    clean_strategy_id = strategy_id.strip()
    if not clean_strategy_id:
        return _error_response(ErrorCode.INVALID_REQUEST, "strategy_id is required")
    clean_mode = mode.strip().lower()
    if clean_mode and clean_mode not in _ENGINE_START_MODES:
        return _error_response(
            ErrorCode.INVALID_REQUEST, f"mode must be one of: {', '.join(_ENGINE_START_MODES)}"
        )
    if not isinstance(limit, int) or limit < 1 or limit > 500:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "limit must be an integer between 1 and 500"
        )

    import rivus.server as server

    try:
        projection = compute_runtime_status(user_id, clean_strategy_id, mode=clean_mode or None)
    except RuntimeStatusStoreError:
        _logger.exception("mcp_strategy_runtime_store_unavailable")
        return _error_response(ErrorCode.WORKER_UNAVAILABLE, _DURABLE_STORE_UNAVAILABLE_MESSAGE)

    # ``projection.effective`` is the FULL unfiltered engine set (every status).
    # That is deliberate on this surface: ``get_strategy_run_history`` reports the
    # strategy's engine history, terminal rows included.
    if clean_mode:
        effective_views, durable_views = projection.effective, projection.durable
    else:
        # Omitted mode means "paper or live" (this tool's two valid engine
        # modes), not "any mode value whatsoever" — mirrors
        # get_strategy_status's own narrowing of compute_runtime_status's
        # broader "no filter at all" mode=None contract.
        effective_views = tuple(v for v in projection.effective if v.mode in _ENGINE_START_MODES)
        durable_views = tuple(v for v in projection.durable if v.mode in _ENGINE_START_MODES)

    effective_engine_ids = {view.engine_id for view in effective_views}
    job_store = server._get_job_store()
    rows: list[dict[str, object]] = []
    for view in durable_views:
        meta = job_store.get_engine_meta(view.engine_id)
        if not isinstance(meta, dict) or meta.get("user_id") != user_id:
            # Benign race (job deleted) or an identity disagreement between
            # this fresh per-engine lookup and the projection scan above —
            # either way, skip rather than fabricate a row from a source
            # that no longer agrees with the caller's own ownership filter.
            continue
        live_engine = None
        if view.engine_id in effective_engine_ids:
            live_engine = _live_engine_override(
                dict(engine_registry.engines_owned_by(user_id)),
                view.engine_id,
                user_id,
                view.mode or "",
            )
        rows.append(_run_history_row(view, meta, live_engine))

    rows.sort(
        key=lambda row: str(row.get("started_at") or row.get("created_at") or ""),
        reverse=True,
    )
    total = len(rows)
    limited = rows[:limit]

    # Per-ATTEMPT history is fetched only for the rows actually returned, so a
    # large ``limit`` never fans out a worker request per historical dispatch.
    attempts_by_engine_id = _worker_runtime_attempts(
        server, [str(row["engine_id"]) for row in limited]
    )
    for row in limited:
        _attach_run_attempts(row, attempts_by_engine_id.get(str(row["engine_id"])))

    return ok_envelope(
        {
            "strategy": {
                "strategy_id": clean_strategy_id,
                "mode": clean_mode or None,
                "runs": limited,
                "count": total,
                "returned": len(limited),
            }
        }
    )


@_log_tool
def get_engine_trades(
    engine_id: str,
    limit: int = 500,
    since: str = "1970-01-01T00:00:00Z",
) -> str:
    """Read the durable retained trade tail for one engine dispatch.

    The durable engine meta persists only the most recent
    ``ENGINE_RUN_RECORD_TRADES_LIMIT`` round trips plus exact aggregate fields
    like ``trade_count``/``total_pnl``. This endpoint therefore exposes the
    retained tail, not a guaranteed complete historical ledger.
    """
    user_id = _authenticated_user_id_or_error()
    if user_id is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, _AUTH_REQUIRED_MESSAGE)
    clean_engine_id = engine_id.strip()
    if not clean_engine_id:
        return _error_response(ErrorCode.INVALID_REQUEST, "engine_id is required")
    if not isinstance(limit, int) or limit < 1 or limit > 500:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "limit must be an integer between 1 and 500"
        )
    since_dt = _parse_timestamp(since)
    if since_dt is None:
        return _error_response(ErrorCode.INVALID_REQUEST, "since must be an ISO-8601 timestamp")

    meta = _resolve_owned_engine_meta(clean_engine_id, user_id)
    if meta is None:
        return _error_response(ErrorCode.NOT_FOUND, f"Engine '{clean_engine_id}' not found")

    durable_trades = meta.get("trades")
    if not isinstance(durable_trades, list):
        durable_trades = []

    oldest = datetime.min.replace(tzinfo=timezone.utc)
    sorted_trades: list[tuple[datetime, dict[str, object]]] = []
    for trade in durable_trades:
        if not isinstance(trade, dict):
            continue
        trade_ts = trade.get("timestamp")
        parsed_ts = _parse_timestamp(trade_ts) if isinstance(trade_ts, str) else None
        if parsed_ts is not None and parsed_ts < since_dt:
            continue
        sorted_trades.append((parsed_ts or oldest, trade))

    sorted_trades.sort(key=lambda item: item[0], reverse=True)
    selected_trades = [_trade_history_record(trade) for _, trade in sorted_trades[:limit]]
    trade_count, total_pnl = _durable_run_history_aggregates(meta, durable_trades)
    retained_trade_count = len(sorted_trades)

    return ok_envelope(
        {
            "engine": {
                "engine_id": clean_engine_id,
                "strategy_id": meta.get("strategy_id"),
                "mode": meta.get("mode"),
                "trade_count": trade_count,
                "total_pnl": total_pnl,
                "trades": selected_trades,
                "count": retained_trade_count,
                "retained_count": retained_trade_count,
                "returned": len(selected_trades),
                "retention": {
                    "kind": "retained_tail",
                    "trade_tail_limit": ENGINE_RUN_RECORD_TRADES_LIMIT,
                    "history_truncated": trade_count > retained_trade_count,
                },
            }
        }
    )


def _trade_history_record(trade: Mapping[str, object]) -> dict[str, object]:
    """Return one retained trade without engine runtime/liveness fields."""
    return {k: v for k, v in trade.items() if k not in _TRADE_HISTORY_RUNTIME_FIELDS}


@_log_tool
def get_engine_logs(strategy_id: str, mode: str, offset: int = 0, tail: int = 200) -> str:
    """Poll new log lines for a strategy's current running engine since ``offset``.

    Resolves the strategy's currently running engine internally via the
    shared ``compute_runtime_status`` projection (paper/live, ownership-scoped
    to the authenticated caller) rather than taking a raw ``engine_id`` --
    mirrors how ``get_strategy_status``/``get_trade_intents`` resolve "the
    running engine" for a strategy. Nothing in this codebase guarantees at
    most one running engine per ``(strategy_id, mode)``; if more than one is
    effectively running, the most recently created one is used.

    Returns ``{engine_id, log, next_offset, done}``. ``engine_id`` is
    ``None`` and ``done`` is ``True`` when no running engine exists for the
    strategy -- an expected polling state (the agent may poll before the
    engine has started, or after it stopped), not an error. ``log``/
    ``next_offset`` are a best-effort read of the live trading-worker log
    stream and degrade to an unchanged offset with empty log text if the
    worker is unreachable or its Batch record has aged out of AWS retention;
    in that degraded case ``done`` still reflects the resolved engine's own
    (nonterminal) status rather than flipping to ``True``, so callers keep
    polling instead of giving up on a transient worker blip. Call again with
    ``offset=next_offset`` from the previous response.
    """
    user_id = _authenticated_user_id_or_error()
    if user_id is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, _AUTH_REQUIRED_MESSAGE)
    clean_strategy_id = strategy_id.strip()
    if not clean_strategy_id:
        return _error_response(ErrorCode.INVALID_REQUEST, "strategy_id is required")
    clean_mode = _validate_mode(mode)
    if clean_mode is None:
        return _error_response(
            ErrorCode.INVALID_REQUEST, f"mode must be one of: {', '.join(_ENGINE_START_MODES)}"
        )
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        return _error_response(ErrorCode.INVALID_REQUEST, "offset must be a non-negative integer")
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if not isinstance(tail, int) or isinstance(tail, bool) or tail < 1 or tail > 1000:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "tail must be an integer between 1 and 1000"
        )

    try:
        projection = compute_runtime_status(
            user_id, clean_strategy_id, mode=clean_mode, liveness_scoped=True
        )
    except RuntimeStatusStoreError:
        _logger.exception("mcp_strategy_runtime_store_unavailable")
        return _error_response(ErrorCode.WORKER_UNAVAILABLE, _DURABLE_STORE_UNAVAILABLE_MESSAGE)

    candidates = projection.effectively_running
    if not candidates:
        return ok_envelope({"engine_id": None, "log": "", "next_offset": offset, "done": True})

    chosen = max(candidates, key=lambda view: view.created_at or "")
    # `chosen` is drawn from `projection.effectively_running`, which folds the
    # shared `is_view_effectively_running` predicate -- non-terminal, non-None
    # statuses only -- so `done` is always False here by construction, not a
    # re-derived worker signal.
    done = False

    import httpx

    import rivus.server as server

    log_text = ""
    next_offset = offset
    try:
        worker_url = server._get_trading_worker_url()
        resp = httpx.get(
            f"{worker_url}/jobs/{chosen.engine_id}/logs",
            headers=server._internal_worker_headers(),
            params={"offset": offset, "tail": tail},
            timeout=5.0,
        )
        if resp.status_code == 200:
            log_text = resp.text
            worker_offset = int(resp.headers.get("X-Log-Offset", offset))
            # Never regress the cursor the caller already advanced past.
            next_offset = max(worker_offset, offset)
    except HTTPException:
        pass  # TRADING_WORKER_URL unset -- degrade to no log content.
    except httpx.HTTPError:
        pass  # Worker unreachable -- degrade to no log content.

    return ok_envelope(
        {
            "engine_id": chosen.engine_id,
            "log": redact_and_cap_log_tail(log_text),
            "next_offset": next_offset,
            "done": done,
        }
    )


@_log_tool
def get_strategy_sync_requirements(
    engine_id: str,
    broker: str,
    cursor: Mapping[str, object] | str,
) -> str:
    """Return the broker snapshot and event requirements for the next strategy sync.

    The `engine_id` must resolve to an engine job owned by the authenticated user;
    an unknown or another user's engine id is rejected as not found.
    """
    user_id = _authenticated_user_id_or_error()
    if user_id is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, _AUTH_REQUIRED_MESSAGE)
    clean_engine_id = engine_id.strip()
    if not clean_engine_id:
        return _error_response(ErrorCode.INVALID_REQUEST, "engine_id is required")
    broker_name = _normalize_broker(broker)
    if broker_name is None:
        return _error_response(ErrorCode.INVALID_REQUEST, _supported_broker_error())
    adapter = resolve_broker_adapter(broker_name)
    if adapter is None:
        return _error_response(ErrorCode.INVALID_REQUEST, _supported_broker_error())
    cursor_payload = _parse_object("cursor", cursor)
    if isinstance(cursor_payload, str):
        return _error_response(ErrorCode.INVALID_REQUEST, cursor_payload)

    if _resolve_owned_engine_meta(clean_engine_id, user_id) is None:
        return _error_response(ErrorCode.NOT_FOUND, f"Engine '{clean_engine_id}' not found")

    now = _utc_now()
    required_as_of = now.isoformat()
    return ok_envelope(
        {
            "sync_requirements": {
                "engine_id": clean_engine_id,
                "execution_profile": _execution_profile(broker_name),
                "run_clock": {
                    "market_time": required_as_of,
                    "required_snapshot_as_of_after": required_as_of,
                    "max_snapshot_age_ms": _MAX_SNAPSHOT_AGE_MS,
                },
                "required_inputs": {
                    "broker_snapshot": {
                        "required": True,
                        "as_of_after": required_as_of,
                        "fields": list(_required_snapshot_fields(adapter)),
                    },
                    "order_events": {
                        "required": True,
                        "since_event_cursor": cursor_payload.get("last_order_event_cursor"),
                        "complete_as_of_after": required_as_of,
                        "fields": list(_required_order_event_fields(adapter)),
                    },
                },
                "next_tools": ["get_trade_intents", "report_strategy_execution_state"],
            }
        }
    )


def _validate_mode(mode: str) -> str | None:
    """Return the normalized mode, or ``None`` when invalid (paper/live only)."""
    clean_mode = mode.strip().lower()
    if clean_mode not in _ENGINE_START_MODES:
        return None
    return clean_mode


@_log_tool
def report_strategy_execution_state(
    strategy_id: str,
    mode: str,
    broker: str,
    broker_snapshot: Mapping[str, object] | str,
    order_events: Sequence[object] | str,
    order_events_complete_as_of: str,
    cursor: Mapping[str, object] | str,
) -> str:
    """Ingest broker order events into the trade-intent outbox (ADR-050 write path).

    Validates the broker snapshot/order-event shape and freshness (unchanged
    ``_MAX_SNAPSHOT_AGE_MS`` rail — ingesting stale state corrupts the
    event-sourced portfolio, so stale reports are still rejected loudly),
    ingests fills/cancels, runs the expiry sweep, and persists
    ``last_reported_at`` for ``(strategy_id, mode)``. Carries no trade-intent
    delivery — poll ``get_trade_intents`` separately for that.
    """
    user_id = _authenticated_user_id_or_error()
    if user_id is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, _AUTH_REQUIRED_MESSAGE)
    clean_strategy_id = strategy_id.strip()
    if not clean_strategy_id:
        return _error_response(ErrorCode.INVALID_REQUEST, "strategy_id is required")
    clean_mode = _validate_mode(mode)
    if clean_mode is None:
        return _error_response(
            ErrorCode.INVALID_REQUEST, f"mode must be one of: {', '.join(_ENGINE_START_MODES)}"
        )
    broker_name = _normalize_broker(broker)
    if broker_name is None:
        return _error_response(ErrorCode.INVALID_REQUEST, _supported_broker_error())
    adapter = resolve_broker_adapter(broker_name)
    if adapter is None:
        return _error_response(ErrorCode.INVALID_REQUEST, _supported_broker_error())
    cursor_payload = _parse_object("cursor", cursor)
    if isinstance(cursor_payload, str):
        return _error_response(ErrorCode.INVALID_REQUEST, cursor_payload)
    snapshot_payload = _parse_object("broker_snapshot", broker_snapshot)
    if isinstance(snapshot_payload, str):
        return _blocked(_BROKER_SNAPSHOT_REQUIRED, snapshot_payload, broker_name)
    events_payload = _parse_sequence("order_events", order_events)
    if isinstance(events_payload, str):
        return _blocked(_ORDER_EVENTS_REQUIRED, events_payload, broker_name)
    order_events_error = _validate_order_events(events_payload, broker_name, adapter)
    if order_events_error is not None:
        return order_events_error
    snapshot_error = _validate_snapshot(snapshot_payload, broker_name, adapter)
    if snapshot_error is not None:
        return snapshot_error
    now = _utc_now()
    as_of = _parse_timestamp(str(snapshot_payload["as_of"]))
    if as_of is None:
        return _blocked(
            _BROKER_SNAPSHOT_REQUIRED, "broker_snapshot.as_of must be ISO-8601", broker_name
        )
    events_complete_as_of = _parse_timestamp(order_events_complete_as_of)
    if events_complete_as_of is None:
        return _blocked(
            _ORDER_EVENTS_REQUIRED,
            "order_events_complete_as_of must be ISO-8601",
            broker_name,
        )
    snapshot_age_ms = int((now - as_of).total_seconds() * 1000)
    if snapshot_age_ms < 0:
        return _blocked(
            _BROKER_SNAPSHOT_FUTURE,
            "broker_snapshot.as_of must not be in the future",
            broker_name,
        )
    if snapshot_age_ms > _MAX_SNAPSHOT_AGE_MS:
        return _blocked(
            _BROKER_SNAPSHOT_STALE,
            "broker_snapshot is older than max_snapshot_age_ms",
            broker_name,
            {
                "snapshot_age_ms": snapshot_age_ms,
                "max_snapshot_age_ms": _MAX_SNAPSHOT_AGE_MS,
            },
        )
    order_events_age_ms = int((now - events_complete_as_of).total_seconds() * 1000)
    if order_events_age_ms < 0:
        return _blocked(
            _ORDER_EVENTS_FUTURE,
            "order_events_complete_as_of must not be in the future",
            broker_name,
        )
    if order_events_age_ms > _MAX_SNAPSHOT_AGE_MS:
        return _blocked(
            _ORDER_EVENTS_STALE,
            "order_events_complete_as_of is older than max_snapshot_age_ms",
            broker_name,
            {
                "order_events_age_ms": order_events_age_ms,
                "max_snapshot_age_ms": _MAX_SNAPSHOT_AGE_MS,
            },
        )

    import rivus.server as server

    store = server._get_trade_intent_store()
    result = adapter.ingest(
        user_id=user_id,
        strategy_id=clean_strategy_id,
        mode=clean_mode,
        events_payload=events_payload,
        now=now,
    )

    existing_state = store.get_report_state(user_id, clean_strategy_id, clean_mode, consistent=True)
    next_version = (existing_state.get("state_version", 0) if existing_state else 0) + 1
    store.record_report(
        user_id, clean_strategy_id, clean_mode, reported_at=now, state_version=next_version
    )

    strategy_clock = {
        "decision_as_of": now.isoformat(),
        "input_snapshot_as_of": as_of.isoformat(),
        "order_events_complete_as_of": events_complete_as_of.isoformat(),
        "max_snapshot_age_ms": _MAX_SNAPSHOT_AGE_MS,
    }
    reconciliation: dict[str, object] = {
        "status": "matched",
        "order_event_count": len(events_payload),
        "last_order_event_cursor": cursor_payload.get("last_order_event_cursor"),
    }
    reconciliation.update(result.reconciliation_extra)
    execution_state_report: dict[str, object] = {
        "strategy_id": clean_strategy_id,
        "mode": clean_mode,
        "broker": broker_name,
        "state_version": next_version,
        "cursor": {"last_order_event_cursor": cursor_payload.get("last_order_event_cursor")},
        "execution_profile": _execution_profile(broker_name),
        "strategy_clock": strategy_clock,
        "reconciliation": reconciliation,
        "status": "ok",
    }
    if result.blocker is not None:
        execution_state_report["blocker"] = {
            "reason": result.blocker.reason,
            "message": result.blocker.message,
        }
    return ok_envelope({"execution_state_report": execution_state_report})


@_log_tool
def get_trade_intents(strategy_id: str, mode: str, broker: str) -> str:
    """Pure read of the trade-intent outbox for ``(strategy_id, mode)`` (ADR-050 read path).

    Zero store writes; never rejects for staleness. Returns every non-expired
    PENDING intent, ``superseded_intent_ids`` (engine-superseded CANCELLED
    intents not yet acknowledged by an executor cancel event), the ``halt``
    directive (True when the strategy has no live running engine), and
    staleness metadata derived from the report-state record
    (``last_reported_at``, ``state_report_overdue``). Works from zero: an
    agent may call this before ever having called
    ``report_strategy_execution_state`` — ``last_reported_at`` is then
    ``None`` and ``state_report_overdue`` is ``True``, but intents are still
    served.

    An empty outbox is expected — not a fault — for a strategy whose effective
    params do not route through ADR-045/050 (see
    ``uses_trade_intent_outbox``): such a strategy self-executes simulated
    fills in-engine and never writes a ``TradeIntent`` or calls
    ``report_strategy_execution_state``, so its real trades live in
    ``get_engine_trades``/the engine's portfolio, not this outbox. When the
    strategy's routing can be resolved, ``activity.outbox_routed`` reports
    which case this is, and ``activity_status``/``state_report_message``
    describe the self-executing case distinctly from a genuinely stalled
    executor.
    """
    user_id = _authenticated_user_id_or_error()
    if user_id is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, _AUTH_REQUIRED_MESSAGE)
    clean_strategy_id = strategy_id.strip()
    if not clean_strategy_id:
        return _error_response(ErrorCode.INVALID_REQUEST, "strategy_id is required")
    clean_mode = _validate_mode(mode)
    if clean_mode is None:
        return _error_response(
            ErrorCode.INVALID_REQUEST, f"mode must be one of: {', '.join(_ENGINE_START_MODES)}"
        )
    broker_name = _normalize_broker(broker)
    if broker_name is None:
        return _error_response(ErrorCode.INVALID_REQUEST, _supported_broker_error())
    if resolve_broker_adapter(broker_name) is None:
        return _error_response(ErrorCode.INVALID_REQUEST, _supported_broker_error())

    # Resolve whether this strategy is even routed through the outbox at all
    # (see the docstring above). ``None`` means unresolvable — either a
    # strategy record for this id was never found in any of the user's
    # worldviews (a legitimate "works from zero" case this pure read must not
    # reject for), or the strategy-registry store itself is transiently
    # unavailable — and the staleness-based status computed below is left
    # exactly as before. This mirrors the ``RuntimeStatusStoreError`` handling
    # a few lines below for ``compute_runtime_status``: this tool's whole
    # contract is "pure read, never rejects for staleness" (see the guide at
    # rivus/mcp/guides/live-execution.md), so a registry-store hiccup degrades
    # ``outbox_routed`` to unresolved rather than failing the entire read —
    # trade_intents/superseded_intent_ids must still be served.
    outbox_routed: bool | None
    try:
        _owning_worldview_id, _strategy_record = resolve_strategy_worldview(
            user_id, "", clean_strategy_id
        )
    except StrategyNotFoundError:
        outbox_routed = None
    except Exception:  # noqa: BLE001 - strategy-registry store I/O, degrade per the comment above.
        _logger.exception("mcp_trade_intents_strategy_lookup_unavailable")
        outbox_routed = None
    else:
        outbox_routed = uses_trade_intent_outbox(merge_effective_strategy_params(_strategy_record))

    import rivus.server as server

    store = server._get_trade_intent_store()
    now = _utc_now()

    deliverable = store.list_deliverable(
        user_id, clean_strategy_id, clean_mode, now, consistent=True
    )
    trade_intents = [_intent_record_to_wire(record) for record in deliverable]

    superseded = store.list_superseded_unacknowledged(
        user_id, clean_strategy_id, clean_mode, consistent=True
    )
    superseded_intent_ids = [record["intent_id"] for record in superseded]

    try:
        projection = compute_runtime_status(
            user_id, clean_strategy_id, mode=clean_mode, liveness_scoped=True
        )
    except RuntimeStatusStoreError:
        _logger.exception("mcp_strategy_runtime_store_unavailable")
        return _error_response(ErrorCode.WORKER_UNAVAILABLE, _DURABLE_STORE_UNAVAILABLE_MESSAGE)

    # Same Spot-reclaim reconciliation the get_strategy_status read path uses: a
    # durable record flipped to ``interrupted`` by a host termination while AWS
    # Batch auto-retried the engine onto a new host reports the job dead even
    # though it is alive. Reconcile before computing ``halt`` so a live engine is
    # not halted off a stale terminal status. Paper-scoped via ``paper_engine_ids``
    # (the MCP process never contacts Batch for live engines), and the shared CAS
    # keeps a concurrent user-initiated stop winning. On a flip the projection is
    # recomputed so ``halted`` re-reads the corrected running set.
    #
    # ``projection.effective`` is merged from the engine registry (in-memory), which
    # is boot-seeded from EVERY historical engine record for this strategy
    # regardless of status (engine-registry restore, job_store.py's
    # ``_restore_typed_jobs`` preserves terminal statuses rather than dropping
    # them) — ``_merge_effective_views`` substitutes content per id but never
    # drops entries, so a strategy with 35 historical engines yields 35 probe
    # candidates every call unless filtered here. Only statuses
    # ``live_relevant_engine_statuses()`` already scopes the durable read to can
    # affect ``halt`` or the reconciler below, so the same set gates the probe
    # fan-out — this is the in-memory-side half of the same narrowing PR #822
    # applied to the durable side.
    # NOT a candidate for RuntimeStatusProjection.from_views /
    # union_durable_only_into_effective (RV-engine-view-durable-union-1945):
    # this is a deliberate per-side-predicate id over-approximation, not the same
    # operation as the view union. It applies the live-status predicate to BOTH
    # the effective and durable view of a shared engine id and keeps the id if
    # EITHER side passes; the shared union collapses to exactly one winning view
    # per id (effective wins), which can drop an id the union's own predicate
    # would keep. Reachable: `_reclassify_if_orphaned` can rewrite an in-memory
    # view to status=failed (terminal) while the durable row for the same id is
    # still `running` (non-terminal, so it never wins under
    # TERMINAL_DURABLE_WINS) -- under today's per-side predicate the id survives
    # via the durable half; migrating to the shared union would drop it, blinding
    # `_reconcile_batch_running_over_interrupted` for exactly the engine it
    # exists to reconcile. Do not "simplify" this onto the shared accessor.
    live_statuses = live_relevant_engine_statuses()
    paper_engine_ids = sorted(
        {
            view.engine_id
            for view in (*projection.effective, *projection.durable)
            if view.mode == _PAPER_MODE and view.status in live_statuses
        }
    )
    runtime_by_engine_id = _worker_runtime_observability(server, paper_engine_ids)
    if _reconcile_batch_running_over_interrupted(server, projection.durable, runtime_by_engine_id):
        try:
            projection = compute_runtime_status(
                user_id, clean_strategy_id, mode=clean_mode, liveness_scoped=True
            )
        except RuntimeStatusStoreError:
            _logger.exception("mcp_strategy_runtime_store_unavailable")
            return _error_response(ErrorCode.WORKER_UNAVAILABLE, _DURABLE_STORE_UNAVAILABLE_MESSAGE)

    # ``halt`` is the polarity flip of the projection's own liveness field: the
    # engine-mode filter is already applied inside ``compute_runtime_status(mode=...)``,
    # so ``projection.effective`` is exactly the set to test, and both surfaces share the
    # single ``any_engine_running`` predicate rather than re-deriving it here.
    halted = not projection.is_running

    report_state = store.get_report_state(user_id, clean_strategy_id, clean_mode, consistent=True)
    last_reported_at = report_state.get("last_reported_at") if report_state else None

    # Check engine logs and worker runtime for recent activity. A healthy paper
    # engine may run in AWS Batch, where the MCP server cannot read its CloudWatch
    # activity log directly. In that case the live worker-runtime probe is still a
    # current liveness observation that clients can show without CloudWatch access.
    last_executor_report_timestamp = (
        _parse_timestamp(str(last_reported_at)) if last_reported_at else None
    )
    last_activity: dict[str, object] | None = None
    runtime_activity: dict[str, object] | None = None

    # AC2 audit verdict (RV-running-engine-count-81c5): this activity scan walks
    # the FULL unfiltered ``projection.effective`` set on purpose, and that is
    # correct by construction — not the same defect as the count/id fields below.
    # (a) ``_latest_engine_activity_from_logs`` reads only the in-memory
    # ``engine_dict["logs"]`` already resident in the engine registry, so a
    # terminal engine costs no store/network I/O here — there is no cost scaling
    # with historical-engine count to fix. (b) ``runtime_by_engine_id`` was built
    # only over ``paper_engine_ids``, itself already narrowed to
    # ``live_relevant_engine_statuses()`` above, so a terminal engine's lookup
    # always misses and contributes nothing. (c) ``_newer_activity`` is a
    # newest-wins reduction, so a terminal engine's logged activity can surface
    # only when nothing live has anything newer — a correct "last known activity"
    # answer for an idle strategy, not a stale-liveness claim.
    if projection.effective:
        engines = dict(engine_registry.engines_owned_by(user_id))
        for engine_view in projection.effective:
            engine_dict = engines.get(engine_view.engine_id)
            if isinstance(engine_dict, dict):
                last_activity = _newer_activity(
                    last_activity,
                    _latest_engine_activity_from_logs(engine_view.engine_id, engine_dict),
                )
            runtime_activity = _newer_activity(
                runtime_activity,
                _runtime_activity_from_observation(
                    engine_view.engine_id,
                    runtime_by_engine_id.get(engine_view.engine_id, {}),
                    now,
                ),
            )

    last_activity = _newer_activity(last_activity, runtime_activity)
    last_engine_activity_timestamp = _activity_timestamp(last_activity)

    if last_executor_report_timestamp is None:
        state_report_overdue = True
    else:
        state_report_overdue = (now - last_executor_report_timestamp) > timedelta(
            milliseconds=_STATE_REPORT_OVERDUE_THRESHOLD_MS
        )
    engine_activity_overdue = (
        True
        if last_engine_activity_timestamp is None
        else (now - last_engine_activity_timestamp)
        > timedelta(milliseconds=_STATE_REPORT_OVERDUE_THRESHOLD_MS)
    )
    state_report_status = _state_report_status(
        last_reported_at=last_reported_at,
        executor_report_overdue=state_report_overdue,
    )
    activity_status = _activity_status(
        last_activity=last_activity,
        state_report_status=state_report_status,
        outbox_routed=outbox_routed,
    )
    # ``effectively_running`` — NOT ``effective`` — is what these two fields mean.
    # ``effective`` is every matching engine record regardless of status, so
    # counting it reported 37 "running" engines for a strategy with one live one
    # (RV-running-engine-count-81c5). Both fields fold the same non-terminal
    # predicate the sibling ``engine_running`` boolean does, so the payload can
    # never self-contradict (e.g. a ``queued`` engine yielding
    # ``engine_running: true`` alongside ``running_engine_count: 0``).
    effectively_running = projection.effectively_running
    activity = {
        "engine_running": projection.is_running,
        "running_engine_count": len(effectively_running),
        "running_engine_ids": [view.engine_id for view in effectively_running],
        "last_engine_activity_at": (
            last_engine_activity_timestamp.isoformat()
            if last_engine_activity_timestamp is not None
            else None
        ),
        "engine_activity_overdue": engine_activity_overdue,
        "last_activity": last_activity,
        "last_executor_report_at": last_reported_at,
        "executor_report_overdue": state_report_overdue,
        "state_report_status": state_report_status,
        "activity_status": activity_status,
        "outbox_routed": outbox_routed,
        "state_report_message": (
            "This strategy's effective params do not route through the ADR-045/050 "
            "trade-intent outbox (no execution_owner=user_agent/signal_delivery=mcp_pull "
            "or venue-aware routing) — it self-executes simulated fills directly, so no "
            "TradeIntent or executor report is ever expected here; real fills are visible "
            "via get_engine_trades, not this outbox."
            if activity_status in (_SELF_EXECUTING_ACTIVE, _SELF_EXECUTING_IDLE)
            else (
                "Engine runtime is active, but no executor has reported broker state yet."
                if activity_status == "engine_running_without_executor_report"
                else (
                    "Engine is active, but the executor broker-state report is overdue."
                    if activity_status == "engine_active_executor_report_stale"
                    else (
                        "Executor state report is overdue."
                        if state_report_overdue
                        else "Executor state report is fresh."
                    )
                )
            )
        ),
    }

    return ok_envelope(
        {
            "trade_intents_read": {
                "strategy_id": clean_strategy_id,
                "mode": clean_mode,
                "broker": broker_name,
                "trade_intents": trade_intents,
                "superseded_intent_ids": superseded_intent_ids,
                "halt": halted,
                "last_reported_at": last_reported_at,
                "state_report_overdue": state_report_overdue,
                "activity": activity,
                "status": "ok",
            }
        }
    )


@_log_tool
def record_execution_events(
    engine_id: str,
    broker: str,
    execution_events: Sequence[object] | str,
) -> str:
    """Validate execution-event records produced after broker MCP preview or placement.

    The `engine_id` must resolve to an engine job owned by the authenticated user;
    an unknown or another user's engine id is rejected as not found.
    """
    user_id = _authenticated_user_id_or_error()
    if user_id is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, _AUTH_REQUIRED_MESSAGE)
    clean_engine_id = engine_id.strip()
    if not clean_engine_id:
        return _error_response(ErrorCode.INVALID_REQUEST, "engine_id is required")
    broker_name = _normalize_broker(broker)
    if broker_name is None:
        return _error_response(ErrorCode.INVALID_REQUEST, _supported_broker_error())
    events_payload = _parse_sequence("execution_events", execution_events)
    if isinstance(events_payload, str):
        return _error_response(ErrorCode.INVALID_REQUEST, events_payload)
    for event in events_payload:
        if not isinstance(event, Mapping):
            return _error_response(
                ErrorCode.INVALID_REQUEST, "execution_events must contain JSON objects"
            )
        if not str(event.get("broker_order_id", "")).strip():
            return _error_response(
                ErrorCode.INVALID_REQUEST, "execution_events[].broker_order_id is required"
            )
        if not str(event.get("event_type", "")).strip():
            return _error_response(
                ErrorCode.INVALID_REQUEST, "execution_events[].event_type is required"
            )
        if not str(event.get("occurred_at", "")).strip():
            return _error_response(
                ErrorCode.INVALID_REQUEST, "execution_events[].occurred_at is required"
            )

    if _resolve_owned_engine_meta(clean_engine_id, user_id) is None:
        return _error_response(ErrorCode.NOT_FOUND, f"Engine '{clean_engine_id}' not found")

    return ok_envelope(
        {
            "execution_record": {
                "engine_id": clean_engine_id,
                "broker": broker_name,
                "accepted_event_count": len(events_payload),
                "status": "accepted",
            }
        }
    )


def _authenticated_user_id_or_error() -> str | None:
    user_id = _session_user_id()
    if not user_id:
        return None
    return user_id


def _resolve_owned_engine_meta(engine_id: str, user_id: str) -> dict[str, object] | None:
    """Return the engine meta ``user_id`` owns, or ``None`` when it does not resolve.

    Folds the three rejection cases into a single ``None`` so callers render them
    identically and an id's shape leaks nothing about whether it exists:

    1. A shape the job store would reject outright. ``get_engine_meta`` ->
       ``_validate_job_id`` raises a bare ``ValueError`` for anything outside
       ``_JOB_ID_RE`` (spaces, slashes, dots, leading hyphen, >64 chars,
       non-ASCII), which would escape ``_log_tool`` as an exception instead of a
       tool error envelope and leak the internal ``Invalid job_id`` text. Checked
       here with the store's own ``_JOB_ID_RE`` -- imported, never re-declared --
       using ``fullmatch`` exactly as ``_validate_job_id`` does, so this guard
       cannot drift from the check it exists to pre-empt.
    2. No engine meta under that id.
    3. An engine owned by a different user.
    """
    if not _JOB_ID_RE.fullmatch(engine_id):
        return None

    import rivus.server as server

    meta = server._get_job_store().get_engine_meta(engine_id)
    if not isinstance(meta, dict) or meta.get("user_id") != user_id:
        return None
    return meta


def _http_exception_message(exc: HTTPException) -> str:
    detail = exc.detail
    if isinstance(detail, str):
        return detail
    return json.dumps(detail, sort_keys=True)


def _engine_view(
    view: RuntimeEngineView,
    runtime_observability: Mapping[str, object] | None = None,
) -> EngineRowPayloadWithAdminDetail:
    safe_runtime = (
        _safe_runtime_observability(runtime_observability, view.status, view.created_at)
        if view.mode == _PAPER_MODE
        else None
    )
    return render_engine_row(view, observability=safe_runtime, detail=EngineRowDetail.STANDARD)


def _run_history_trade_count(trades: object) -> int:
    """Count well-formed trade records in a durable engine job's ``trades`` list."""
    if not isinstance(trades, list):
        return 0
    return sum(1 for trade in trades if isinstance(trade, dict))


def _run_history_total_pnl(trades: object) -> float | None:
    """Sum realized trade PnL; ``None`` when no trade carries a numeric ``pnl``.

    Missing/non-numeric ``pnl`` entries are silently skipped (never defaulted to
    0.0); returns the signed total.
    """
    if not isinstance(trades, list):
        return None
    total = 0.0
    counted = 0
    for trade in trades:
        if not isinstance(trade, dict):
            continue
        pnl = trade.get("pnl")
        if not isinstance(pnl, (int, float)):
            continue
        counted += 1
        total += float(pnl)
    return total if counted else None


def _run_history_final_equity(equity_history: object) -> float | None:
    """Wire-shaped (``float``) view of :func:`final_equity_from_equity_history`.

    The selection rule (latest point by PARSED ``ts``, malformed points skipped,
    ``None`` when none is well-formed) has a single definition in
    ``rivus.engine_run_record`` — beside the writer of that curve — and is not
    re-derived here. This adapter only converts the ``Decimal`` product value to the
    JSON number this response body carries.
    """
    final_equity = final_equity_from_equity_history(equity_history)
    return None if final_equity is None else float(final_equity)


def _live_engine_override(
    engines: Mapping[str, object],
    engine_id: str,
    user_id: str,
    row_mode: str,
) -> Mapping[str, object] | None:
    """Return ``engines[engine_id]`` (the engine registry) when safe to trust for stats.

    A durable row for ``engine_id`` already passed the caller's user/mode
    filters; this re-checks the same two fields on the live in-memory entry
    before letting it override the (always-empty) durable ``trades``/
    ``equity_history``, purely as defense in depth against the two stores
    ever disagreeing on identity for the same ``engine_id``.
    """
    live_engine = engines.get(engine_id)
    if not isinstance(live_engine, dict):
        return None
    if live_engine.get("user_id") != user_id:
        return None
    if str(live_engine.get("mode") or "") != row_mode:
        return None
    return live_engine


def _run_history_row(
    view: RuntimeEngineView,
    meta: Mapping[str, object],
    live_engine: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Build one history row.

    Identity/status fields (``strategy_id``, ``strategy_name``, ``mode``,
    ``status``, ``created_at``) come from ``view`` — the already
    user/mode/strategy-matched ``compute_runtime_status`` projection entry —
    not from ``meta``, so a row can never report identity fields that
    disagree with the filter that decided it belongs in this response.
    ``meta`` (a fresh per-engine durable lookup ``view`` doesn't carry) only
    supplies ``started_at`` and, absent a live override that actually carries
    stats, ``trades``/``equity_history``.

    A ``live_engine`` entry is preferred only when it actually carries
    ``trades``/``equity_history`` — an in-process engine that updates them live.
    A server-dispatched Batch engine leaves a bookkeeping-only stub in
    the engine registry (identity + status, no stats), while the real
    engine writes its stats to the durable meta from the Batch container; for
    that stub the durable meta is authoritative, so fall back to it rather than
    reporting the stub's absent trades as an empty run.
    """
    live_has_stats = live_engine is not None and (
        live_engine.get("trades") is not None or live_engine.get("equity_history") is not None
    )
    if live_has_stats:
        assert live_engine is not None
        trades = live_engine.get("trades")
        equity_history = live_engine.get("equity_history")
        # The live in-memory engine carries the full trades list; compute
        # aggregates from it. It never writes the bounded/aggregate durable
        # fields, so ignore any that leaked onto the same dict.
        trade_count = _run_history_trade_count(trades)
        total_pnl = _run_history_total_pnl(trades)
    else:
        trades = meta.get("trades")
        equity_history = meta.get("equity_history")
        # The durable meta persists only a bounded TAIL of ``trades`` but writes
        # the exact ``trade_count``/``total_pnl`` aggregates computed over ALL
        # fills (``rivus.engine_run_record``). Prefer those exact aggregates —
        # computing over the capped tail would undercount a long-running engine.
        # ``trade_count`` present (an int, possibly 0) is the "aggregates written"
        # signal; fall back to the list only for legacy records that predate it.
        trade_count, total_pnl = _durable_run_history_aggregates(meta, trades)
    return {
        "engine_id": view.engine_id,
        "strategy_id": view.strategy_id,
        "strategy_name": view.strategy_name,
        "mode": view.mode,
        "status": view.status,
        "created_at": view.created_at,
        "started_at": meta.get("started_at"),
        "trade_count": trade_count,
        "total_pnl": total_pnl,
        "final_equity": _run_history_final_equity(equity_history),
    }


def _worker_runtime_attempts(
    server: _TradingWorkerServer, engine_ids: Sequence[str]
) -> dict[str, list[RuntimeAttempt]]:
    """Read each engine's AWS Batch attempt history via the trading worker.

    The MCP process never touches AWS itself — the worker owns runtime-provider
    access and returns the same constrained projection the status path uses.
    A missing entry means "could not be read", which callers must distinguish
    from an empty attempt list.
    """
    if not engine_ids:
        return {}
    try:
        import httpx

        worker_url = server._get_trading_worker_url()
        headers = server._internal_worker_headers()
    except Exception:  # noqa: BLE001 - worker configuration is an external runtime dependency.
        _logger.exception("mcp_engine_attempts_worker_unavailable")
        return {}

    def _read(engine_id: str) -> tuple[str, list[RuntimeAttempt] | None]:
        try:
            response = httpx.get(
                f"{worker_url}/jobs/{engine_id}/attempts", headers=headers, timeout=10.0
            )
            if response.status_code != 200:
                _logger.info(
                    "mcp_engine_attempts_unavailable",
                    extra={"engine_id": engine_id, "status_code": response.status_code},
                )
                return engine_id, None
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            _logger.exception("mcp_engine_attempts_read_failed", extra={"engine_id": engine_id})
            return engine_id, None
        if not isinstance(payload, Mapping) or payload.get("job_id") != engine_id:
            _logger.warning("mcp_engine_attempts_response_mismatch", extra={"engine_id": engine_id})
            return engine_id, None
        return engine_id, sanitize_runtime_attempts(payload.get("attempts"))

    results: dict[str, list[RuntimeAttempt]] = {}
    with ThreadPoolExecutor(
        max_workers=min(_MAX_RUNTIME_OBSERVABILITY_WORKERS, len(engine_ids))
    ) as executor:
        futures = [executor.submit(_read, engine_id) for engine_id in engine_ids]
        for future in as_completed(futures):
            engine_id, attempts = future.result()
            if attempts is not None:
                results[engine_id] = attempts
    return results


def _attach_run_attempts(row: dict[str, object], attempts: list[RuntimeAttempt] | None) -> None:
    """Add the per-Batch-attempt history to one already-built run-history row.

    Purely additive: every pre-existing field keeps its meaning, so a caller
    that ignores ``attempts`` sees exactly the old response. ``started_at``
    stays the durable meta's value (the ORIGINAL dispatch's first start), while
    ``attempts[-1]["started_at"]`` is the CURRENT attempt's — the two
    disagreeing IS the restart signal, and collapsing them was the bug: engine
    ``…-17b45c5d`` reported one run spanning 2026-07-30 → 2026-08-01 while AWS
    held three submissions and four container attempts underneath it.
    """
    row["attempts"] = attempts or []
    row["attempt_count"] = len(attempts) if attempts is not None else 0
    # A restart is any attempt beyond the first. ``None`` (never 0) when the
    # worker could not be reached, so a degraded read is never reported as a
    # clean single-attempt run.
    row["restart_count"] = max(len(attempts) - 1, 0) if attempts is not None else None


def _durable_run_history_aggregates(
    meta: Mapping[str, object], trades: object
) -> tuple[int, float | None]:
    """Exact ``(trade_count, total_pnl)`` for a durable row.

    Prefers the writer's exact aggregates (computed over every fill, then
    persisted alongside a bounded ``trades`` tail); falls back to computing over
    the ``trades`` list for legacy records written before those fields existed.
    """
    stored_count = meta.get("trade_count")
    if isinstance(stored_count, int) and not isinstance(stored_count, bool):
        stored_pnl = meta.get("total_pnl")
        total_pnl = float(stored_pnl) if isinstance(stored_pnl, (int, float)) else None
        return stored_count, total_pnl
    return _run_history_trade_count(trades), _run_history_total_pnl(trades)


def _worker_runtime_observability(
    server: _TradingWorkerServer, engine_ids: Sequence[str]
) -> dict[str, Mapping[str, object]]:
    if not engine_ids:
        return {}
    try:
        import httpx

        worker_url = server._get_trading_worker_url()
        headers = server._internal_worker_headers()
    except Exception:  # noqa: BLE001 - worker configuration is an external runtime dependency.
        _logger.exception("mcp_paper_engine_worker_unavailable")
        return {}

    def _read(engine_id: str) -> tuple[str, Mapping[str, object] | None]:
        try:
            response = httpx.get(f"{worker_url}/jobs/{engine_id}", headers=headers, timeout=5.0)
            if response.status_code != 200:
                _logger.info(
                    "mcp_paper_engine_worker_status_unavailable",
                    extra={"engine_id": engine_id, "status_code": response.status_code},
                )
                return engine_id, None
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            _logger.exception("mcp_paper_engine_worker_read_failed", extra={"engine_id": engine_id})
            return engine_id, None
        if not isinstance(payload, Mapping) or payload.get("job_id") != engine_id:
            _logger.warning(
                "mcp_paper_engine_worker_response_mismatch", extra={"engine_id": engine_id}
            )
            return engine_id, None
        runtime = payload.get("runtime_observability")
        return engine_id, runtime if isinstance(runtime, Mapping) else None

    observations: dict[str, Mapping[str, object]] = {}
    with ThreadPoolExecutor(
        max_workers=min(_MAX_RUNTIME_OBSERVABILITY_WORKERS, len(engine_ids))
    ) as executor:
        futures = [executor.submit(_read, engine_id) for engine_id in engine_ids]
        for future in as_completed(futures):
            engine_id, runtime = future.result()
            if runtime is not None:
                observations[engine_id] = runtime
    return observations


def _safe_runtime_observability(
    value: Mapping[str, object] | None, durable_status: object, created_at: object
) -> RuntimeObservability:
    if value is None:
        return runtime_unavailable(durable_status, created_at)

    observation = sanitize_runtime_observability(value)
    # Durable metadata is the ownership authority, so its state must not be
    # replaced by a worker record that is stale or belongs to an old retry.
    observation["durable_status"] = normalize_durable_status(durable_status)
    if observation["timestamps"]["created_at"] is None:
        observation["timestamps"]["created_at"] = safe_timestamp(created_at)
    return observation


def _narrow_projection_for_mode(
    projection: RuntimeStatusProjection, clean_mode: str
) -> tuple[tuple[RuntimeEngineView, ...], tuple[RuntimeEngineView, ...]]:
    """Narrow a runtime projection's effective/durable tuples to this tool's modes.

    A non-blank ``clean_mode`` was already applied inside ``compute_runtime_status``
    (the projection carries only that mode), so it passes through. A blank
    ``clean_mode`` means "paper or live" — this tool's two valid engine modes — not
    "any mode value whatsoever", so the broader ``mode=None`` projection is narrowed
    back to those two here (mirroring get_strategy_status's documented contract).

    Narrows by MODE only: the returned first tuple stays ``projection.effective``'s
    full unfiltered status set, which is what ``get_strategy_status``'s ``running``
    wire field has always contracted (1 live + 12 stopped engines report 13 rows).
    """
    if clean_mode:
        return projection.effective, projection.durable
    return (
        tuple(v for v in projection.effective if v.mode in _ENGINE_START_MODES),
        tuple(v for v in projection.durable if v.mode in _ENGINE_START_MODES),
    )


def _reconcile_engine_interrupted_to_running(
    server: "_JobStoreServer",
    engine_id: str,
    expected_error: str | None,
    observation: Mapping[str, object] | None,
) -> bool:
    """CAS one durable ``interrupted`` engine → ``running`` iff Batch reports it running.

    The single shared decision + write for BOTH the read-time reconciliation
    (``_reconcile_batch_running_over_interrupted``) and the server-startup
    auto-restart guard (``reconcile_interrupted_engine_if_batch_running``), so the
    "is the Batch job actually alive?" test and the CAS write live in exactly one
    place. ``observation`` is this engine's runtime observability (``None`` when the
    worker had none). ``cas_mark_engine_running`` only writes when the stored
    status/error still equal what was observed, so a concurrent terminal writeback
    is never clobbered. Returns ``True`` only when the record was actually flipped.
    """
    if observation is None:
        return False
    sanitized = sanitize_runtime_observability(observation)
    if sanitized["runtime"] != "batch" or sanitized["lifecycle"] != "running":
        return False
    flipped = server._get_job_store().cas_mark_engine_running(
        engine_id,
        expected_status=JobStatus.INTERRUPTED,
        expected_error=expected_error,
    )
    if flipped:
        _logger.info("mcp_engine_status_reconciled_running", extra={"engine_id": engine_id})
    return flipped


def _reconcile_batch_running_over_interrupted(
    server: "_JobStoreServer",
    durable_views: Sequence[RuntimeEngineView],
    runtime_by_engine_id: Mapping[str, Mapping[str, object]],
) -> bool:
    """Flip durable ``interrupted`` → ``running`` when Batch reports the job running.

    Scoped to paper-mode engines: ``runtime_by_engine_id`` is populated by
    ``get_strategy_status`` only for ``paper_engine_ids`` (the MCP process never
    contacts AWS Batch for live engines), so a live-mode durable row never has an
    observation here and is skipped. For every paper durable engine whose stored
    status is ``interrupted`` but whose observation reports an AWS Batch job in the
    ``running`` lifecycle (a later retry attempt after a Spot reclaim), CAS the
    durable meta back to ``running``. Returns ``True`` when any record was flipped,
    signalling the caller to recompute the projection.
    """
    reconciled = False
    for view in durable_views:
        if view.status != JobStatus.INTERRUPTED:
            continue
        if _reconcile_engine_interrupted_to_running(
            server, view.engine_id, view.error, runtime_by_engine_id.get(view.engine_id)
        ):
            reconciled = True
    return reconciled


def reconcile_interrupted_engine_if_batch_running(
    server: "_ReconcileServer",
    engine_id: str,
    expected_error: str | None,
) -> bool:
    """Reconcile a single durable-interrupted engine → running iff its Batch job runs.

    The server-startup auto-restart reconciler
    (``rivus.server._auto_restart_interrupted_engines``) calls this BEFORE
    dispatching a takeover for an interrupted engine: if the underlying AWS Batch
    job is actually still running on a retry attempt (the Bug-2 Spot-reclaim
    scenario), re-dispatching would double-run a live-trading engine. This fetches
    the engine's live Batch runtime observability from the trading worker and, when
    it reports running, flips the durable status back to running via the same
    shared CAS as the read-time reconciler — returning ``True`` so the caller skips
    the takeover. Returns ``False`` (proceed with takeover) when Batch reports the
    job dead/absent or the worker is unreachable.
    """
    observation = _worker_runtime_observability(server, [engine_id]).get(engine_id)
    return _reconcile_engine_interrupted_to_running(server, engine_id, expected_error, observation)


def _normalize_broker(broker: str) -> str | None:
    broker_name = broker.strip().lower()
    if broker_name in _SUPPORTED_BROKERS:
        return broker_name
    return None


def _supported_broker_error() -> str:
    return f"broker must be one of: {', '.join(_SUPPORTED_BROKERS)}"


def _parse_object(name: str, value: Mapping[str, object] | str) -> Mapping[str, object] | str:
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return f"{name} must be a JSON object"
        if not isinstance(parsed, Mapping):
            return f"{name} must be a JSON object"
        return parsed
    if not isinstance(value, Mapping):
        return f"{name} must be a JSON object"
    return value


def _parse_sequence(name: str, value: Sequence[object] | str) -> Sequence[object] | str:
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return f"{name} must be a JSON array"
        if not isinstance(parsed, list):
            return f"{name} must be a JSON array"
        return parsed
    if isinstance(value, bytes) or not isinstance(value, Sequence):
        return f"{name} must be a JSON array"
    return value


def _validate_snapshot(
    snapshot: Mapping[str, object], broker_name: str, adapter: BrokerSyncAdapter
) -> str | None:
    # Generic presence (broker, as_of) → broker match → broker-specific presence
    # → broker-specific content. Broker match is checked BEFORE the adapter's
    # own required fields so a snapshot for the wrong broker is reported as a
    # mismatch, not as a missing field of a shape it was never meant to satisfy.
    for field_name in _GENERIC_SNAPSHOT_FIELDS:
        if field_name not in snapshot:
            return _blocked(
                _SNAPSHOT_MISSING_FIELD,
                f"broker_snapshot.{field_name} is required",
                broker_name,
            )
    if str(snapshot["broker"]).strip().lower() != broker_name:
        return _blocked(_BROKER_MISMATCH, "broker_snapshot.broker must match broker", broker_name)
    for field_name in adapter.snapshot_field_spec():
        if field_name not in snapshot:
            return _blocked(
                _SNAPSHOT_MISSING_FIELD,
                f"broker_snapshot.{field_name} is required",
                broker_name,
            )
    content_error = adapter.validate_snapshot(snapshot)
    if content_error is not None:
        return _blocked(_BROKER_SNAPSHOT_REQUIRED, content_error, broker_name)
    return None


def _validate_order_events(
    events: Sequence[object], broker_name: str, adapter: BrokerSyncAdapter
) -> str | None:
    required_fields = adapter.order_event_field_spec()
    for index, event in enumerate(events):
        if not isinstance(event, Mapping):
            return _blocked(
                _ORDER_EVENT_INVALID,
                f"order_events[{index}] must be a JSON object",
                broker_name,
            )
        for field_name in required_fields:
            if not str(event.get(field_name, "")).strip():
                return _blocked(
                    _ORDER_EVENT_INVALID,
                    f"order_events[{index}].{field_name} is required",
                    broker_name,
                )
        if _parse_timestamp(str(event["occurred_at"])) is None:
            return _blocked(
                _ORDER_EVENT_INVALID,
                f"order_events[{index}].occurred_at must be ISO-8601",
                broker_name,
            )
    return None


def _blocked(
    reason: str,
    message: str,
    broker_name: str,
    extra: Mapping[str, object] | None = None,
) -> str:
    strategy_sync: dict[str, object] = {
        "status": "blocked",
        "reason": reason,
        "message": message,
        "execution_profile": _execution_profile(broker_name),
    }
    if extra is not None:
        strategy_sync.update(extra)
    return ok_envelope({"strategy_sync": strategy_sync})


def _execution_profile(broker_name: str) -> dict[str, object]:
    return {
        "mode": _PAPER_MODE,
        "execution_owner": EXECUTION_OWNER_USER_AGENT,
        "broker": broker_name,
        "signal_delivery": SIGNAL_DELIVERY_MCP_PULL,
        "requires_broker_snapshot": True,
        "requires_order_events": True,
        "requires_order_preview": True,
        "requires_user_approval": True,
        "max_snapshot_age_ms": _MAX_SNAPSHOT_AGE_MS,
    }


def _parse_timestamp(value: str) -> datetime | None:
    normalized = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)
