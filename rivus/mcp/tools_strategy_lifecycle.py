"""Strategy-lifecycle MCP tools (ADR-031 Phase 3b).

Owns the promotion/operations half of the strategy lifecycle — the four tools the
strategy-lifecycle guide (``rivus/mcp/guides/strategy-lifecycle.md``) fixes:

* ``get_strategy(strategy_id, worldview_id?)`` — coherent lifecycle state +
  runtime + effective params + source pointer;
* ``list_strategies(worldview_id?, lifecycle_state?)`` — registry view, same
  per-strategy projection minus the detail-only runtime/effective-params blocks;
* ``promote_strategy(strategy_id, to=\"live\")`` — gated capital live transition with
  a genuine out-of-band human-approval gate (``to=\"paper\"`` is rejected — use
  ``start_strategy``);
* ``strategy_action(strategy_id, action)`` — ``pause`` / ``resume`` / ``stop`` /
  ``retire`` / ``demote``.

These wrap the existing service layer (``rivus.strategy_registry_service``) and the
existing launch primitives (``rivus.server._start_live_strategy_for_user`` via
``rivus.mcp.tools_live_sync.start_strategy``) — no parallel launch path. Paper
engines start through ``start_strategy(mode=\"paper\")`` after ``run_backtest``;
``promote_strategy`` is live-only. Lifecycle state is now first-class strategy
record state; legacy variant rows are read only for engine-id compatibility.
"""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Final, Optional

from flow_framework.v3.runner import ExecutionMode
from rivus import engine_registry
from rivus.backtest_batch_identity import (
    resolve_engine_build_hash,
    resolve_strategy_closure_hash,
    resolve_strategy_code_hash,
)
from rivus.job_store import backtest_status_is_terminal
from rivus.mcp.broker_sync import LIVE_EXECUTION_BROKERS
from rivus.mcp.contracts import (
    BacktestProvenanceStatus,
    Blocker,
    ErrorCode,
    StrategyLifecycleState,
    StrategyRunState,
    combine_backtest_provenance_legs,
    derive_backtest_provenance_leg,
    error_envelope,
    ok_envelope,
)
from rivus.mcp.tools_base import _log_tool, _session_user_id, logger
from rivus.strategy_approval_channels import (
    ChannelAvailability,
    deliver_email_code,
    record_pending_approval,
    resolve_channels,
)
from rivus.strategy_approval_store import (
    approval_binding_hash,
    consume_approval_code,
    issue_approval_code,
)
from rivus.strategy_lifecycle import derive_lifecycle_state, derive_run_state, newest_deploy_variant
from rivus.strategy_paper_history import (
    read_live_engine_state,
)
from rivus.strategy_ref import StrategyRef
from rivus.strategy_registry_service import (
    EXECUTION_OWNER_USER_AGENT,
    SIGNAL_DELIVERY_MCP_PULL,
    StrategyNotFoundError,
    archive_strategy,
    get_active_worldview_id,
    get_strategy_record,
    list_variants,
    mark_strategy_live_approved,
    merge_effective_strategy_params,
    resolve_class_for_session,
    set_lifecycle_state,
    update_strategy_runtime_params,
    uses_trade_intent_outbox,
)
from rivus.strategy_registry_service import (
    list_strategies as _list_strategy_records,
)
from rivus.strategy_runtime_status import (
    EngineMergePrecedence,
    EngineProjectionDepth,
    EngineRowDetail,
    RuntimeEngineView,
    RuntimeStatusProjection,
    RuntimeStatusStoreError,
    any_engine_running,
    build_engine_id_set,
    bulk_run_state_evidence,
    compute_admin_engine_projection,
    compute_runtime_status,
    compute_user_engine_projection,
    engine_status_filter_error,
    render_engine_row,
    resolve_engine_status_filter,
    resolve_strategy_worldview,
    select_engine_views,
    strategy_is_live_approved,
)
from rivus.user_storage import open_user_storage_backend

# Runtime-param keys that launches once wrote and that must now be actively deleted
# from already-stored runtime params. ``update_strategy_runtime_params`` merges, so
# simply no longer writing a key leaves every pre-existing copy in place forever.
# ``_performance_gates``: retired by ADR-106 (nothing evaluates it; the engine ignored
# it and ``server._CONFIG_METADATA_KEYS`` stripped it again downstream).
_RUNTIME_PARAM_KEYS_RETIRED_AT_LAUNCH: Final[tuple[str, ...]] = ("_performance_gates",)

_PROMOTE_TARGETS = ("live",)
_STRATEGY_ACTIONS = ("pause", "resume", "stop", "retire", "demote")
# Same canonical source ``tools_live_sync._ENGINE_START_MODES`` derives its own copy
# from (``ExecutionMode``) — this module keeps its own tuple rather than importing the
# other module's private constant, so ``list_active_engines``' ``mode`` validation
# accepts exactly the same two values as ``get_strategy_status``'s, without a
# cross-module private import.
_ENGINE_MODES: Final[tuple[str, ...]] = (ExecutionMode.PAPER.value, ExecutionMode.LIVE.value)
# Env-configurable default initial_capital for a launched paper/live variant,
# used whenever a caller of _ensure_deploy_variant omits an explicit value.
# Same disclosed-default pattern as TENNIS_PAPER_CAPITAL (rivus/server.py:2223).
_DEFAULT_PAPER_CAPITAL_ENV_VAR = "RIVUS_DEFAULT_PAPER_CAPITAL"
_DEFAULT_PAPER_CAPITAL_FALLBACK = "10000"

_AUTH_BLOCKER = Blocker(
    code=ErrorCode.AUTH_REQUIRED,
    message="Authenticate with the Rivus OAuth flow first.",
    resolve_with="auth_me",
)


def _auth_error() -> str:
    return error_envelope(
        ErrorCode.AUTH_REQUIRED,
        "User session not initialized — authenticate first.",
        blockers=(_AUTH_BLOCKER,),
    )


def _resolve_worldview(user_id: str, worldview_id: str) -> Optional[str]:
    clean = worldview_id.strip()
    if clean:
        return clean
    active = get_active_worldview_id(open_user_storage_backend(user_id))
    return active


def _default_params(record: dict[str, Any]) -> dict[str, Any]:
    params = record.get("default_params")
    return params if isinstance(params, dict) else {}


# Source-provenance fields projected onto every strategy read payload. The first
# four are the immutable user-code pointers written by ``register_strategy`` from
# ``rivus.strategy_registry_service.SOURCE_METADATA_KEYS`` (cross-checked against
# it by test_source_field_keys_track_the_registry_source_metadata_keys); the last
# two are the import identity, written by every registration path.
# ``source_object_key`` is deliberately excluded — it is the internal object-store
# location, while ``source_ref`` is the addressable handle callers pass to
# ``get_user_code``.
_SOURCE_FIELD_KEYS: Final[tuple[str, ...]] = (
    "source_ref",
    "source_version_id",
    "code_hash",
    "rel_path",
    "module_path",
    "class_name",
)


def _source_value(record: dict[str, Any], key: str) -> Optional[str]:
    """Return ``record[key]`` as a non-blank string, or ``None`` when absent.

    One representation for absence: ``None``. A record that never carried the
    field and one that carries an empty string are indistinguishable to a
    caller, so neither can be mistaken for a usable pointer.
    """
    value = str(record.get(key) or "").strip()
    return value or None


def _source_payload(record: dict[str, Any]) -> dict[str, Optional[str]]:
    """Return the strategy's source-provenance pointers.

    Pointers only — chain ``get_user_code(source_ref)`` for the code body. This
    is the only read path that surfaces ``source_ref`` for an already-registered
    strategy; without it the ref is visible solely in the ``submit_strategy``
    response, leaving ``get_user_code`` unreachable from a bare ``strategy_id``
    (the gap ``get_strategy_variant`` closed before the ADR-053 variant surface
    was removed).

    Every key is always present. ``source_ref``/``source_version_id``/
    ``code_hash``/``rel_path`` are ``None`` for a strategy registered against an
    SDK/builtin class by import path rather than submitted user code — that
    strategy has no user-code artifact to point at, and ``None`` says so instead
    of inventing a ref.

    Exposing the ref widens nothing: the record is already read under the
    caller's own ``user_id``/``worldview_id`` scope, and ``get_user_code``
    independently re-authorizes against the owner decoded from the ref.
    """
    return {key: _source_value(record, key) for key in _SOURCE_FIELD_KEYS}


def _not_found(strategy_id: str) -> str:
    return error_envelope(
        ErrorCode.NOT_FOUND,
        f"strategy {strategy_id!r} not found",
        blockers=(
            Blocker(
                code=ErrorCode.NOT_FOUND,
                message=f"no registered strategy {strategy_id!r} for this user/worldview",
                resolve_with="list_strategies",
            ),
        ),
    )


# ---------------------------------------------------------------------------
# Runtime status projection
# ---------------------------------------------------------------------------


def _paper_runtime_status(
    strategy_id: str,
    user_id: str,
    variants: list[dict[str, Any]],
    *,
    limit: Optional[int] = None,
    status: str = "",
) -> dict:
    """Return running paper/live engine status for the strategy.

    First-class strategy launches key engines by ``strategy_id``. The optional
    ``variants`` argument is only a legacy engine-id expansion for pre-migration
    rows, so old running engines can still be seen while new deploys stay
    strategy-version based. ``mode=None``: this surface covers both paper- and
    live-promoted strategies, so no mode filter is applied here.

    Reads the durable engine-job store too (``include_durable=True``): a crashed
    engine's real terminal ``error``/``status`` lands only in the durable job-store
    meta — the in-process registry entry keeps its dispatch-time
    ``status="running"``/``error=None`` after the engine crashes in the separate
    trading-worker process (the only post-creation writers of that entry are
    ``rivus.server._stop_engine_for_user``, which pops it, and the startup-only
    zombie reconciler), so this surface previously could never show a genuine
    crash reason.

    Merges the durable and in-process views by ``engine_id`` with
    TERMINAL-DURABLE precedence: when an engine_id is in both and the durable view
    is terminal (``is_terminal_engine_status`` — the trading-worker's authoritative
    ``record_engine_terminal_failure`` crash writeback), the durable record wins
    wholesale over the stale in-process ``running`` entry. Otherwise the in-process
    view wins (it is the freshest source for a genuinely still-running engine). An
    engine present only in the durable store (already popped from the engine registry)
    is still surfaced. ``is_running`` is recomputed from the merged views so a
    crashed-but-not-yet-reaped engine is not reported both ``status="failed"`` and
    ``is_running=True`` in the same payload.

    A durable-store outage (``RuntimeStatusStoreError``) degrades to the
    in-process-only result — the original ``include_durable=False`` behavior —
    rather than breaking ``get_strategy`` entirely, preserving the original
    outage-isolation intent.

    ``status`` (blank, one engine status, or the ``"active"`` shorthand for every
    non-terminal engine) and ``limit`` (``None`` = every row, no silent cap) shape
    only the returned ``running_engines`` list. ``is_running`` is always derived
    from the full unfiltered, unlimited merged view set, so a wall of historical
    stopped engines can never push the live one out of the liveness answer.
    ``count`` reports the post-filter, pre-limit total so the caller can see rows
    exist beyond the page it asked for; ``returned`` is the page size.
    """
    engine_id_set = build_engine_id_set(strategy_id, variants)
    try:
        projection = compute_runtime_status(
            user_id,
            strategy_id,
            mode=None,
            engine_id_set=engine_id_set,
            include_durable=True,
        )
        # ``projection.effective`` is the FULL unfiltered engine set (every status)
        # by design here — this surface contracts the complete engine history.
        # As of RuntimeStatusProjection.from_views (RV-engine-view-durable-union-1945),
        # ``compute_runtime_status`` already returns ``effective`` as the
        # durable-first, terminal-checked merge (including any durable-only row)
        # this hand-rolled loop used to compute independently — read it directly.
        views: dict[str, RuntimeEngineView] = {
            view.engine_id: view for view in projection.effective
        }
    except RuntimeStatusStoreError:
        projection = compute_runtime_status(
            user_id,
            strategy_id,
            mode=None,
            engine_id_set=engine_id_set,
            include_durable=False,
        )
        views = {view.engine_id: view for view in projection.effective}

    selected, total = select_engine_views(
        views.values(), statuses=resolve_engine_status_filter(status), limit=limit
    )
    running_engines = [
        render_engine_row(v, observability=None, detail=EngineRowDetail.STANDARD) for v in selected
    ]
    return {
        "running_engines": running_engines,
        "is_running": any_engine_running(views.values()),
        "count": total,
        "returned": len(running_engines),
    }


def _legacy_one_to_one_variant(
    strategy_id: str, variants: list[dict[str, Any]]
) -> Optional[dict[str, Any]]:
    """The pre-#958 1:1 variant row for ``strategy_id``, if one still exists.

    Only the variant whose ``variant_id`` equals the strategy id counts — that is
    the exact row :func:`rivus.strategy_registry_service.resolve_runtime` folds
    into an engine's params when no explicit variant is named. Sibling rows under
    the same parent are other strategies' history and must not leak into this
    strategy's params.
    """
    for variant in variants:
        if str(variant.get("variant_id") or "") == strategy_id:
            return variant
    return None


def _job_history_for_strategy(
    strategy_id: str,
    entries: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Project ``entries`` (already-collected visible backtest entries) down to
    the ``{job_id, batch_id, created_at, status}`` rows for one strategy (ADR-094).

    Newest-first, capped at 100 (``list_backtests``' documented default
    ``limit``) — reuses the same predicate ``_filter_backtest_entries`` already
    applies for the ``strategy_id`` filter on ``list_backtests``/``GET
    /api/backtests``, so this list is exactly what a follow-up
    ``list_backtests(strategy_id=...)`` call would return, just without a
    second round trip.
    """
    from rivus.routes.backtests import _filter_backtest_entries

    filtered = _filter_backtest_entries(entries, source=None, strategy_id=strategy_id, limit=100)
    return [
        {
            "job_id": e.get("job_id"),
            "batch_id": e.get("batch_id"),
            "created_at": e.get("created_at"),
            "status": e.get("status"),
        }
        for e in filtered
    ]


def _strategy_has_active_backtest(strategy_id: str, entries: list[dict[str, Any]]) -> bool:
    """Whether any already-collected backtest ``entries`` for ``strategy_id`` is non-terminal.

    Zero new I/O -- folds over the already-threaded ``visible_backtest_entries``
    projection ``_job_history_for_strategy`` also reads (ARCH_GUIDANCE item 4),
    never a second job-store query. This is the ``BACKTEST``-stage evidence
    ``rivus.strategy_lifecycle.derive_run_state`` consumes.
    """
    from rivus.routes.backtests import _filter_backtest_entries

    filtered = _filter_backtest_entries(entries, source=None, strategy_id=strategy_id, limit=None)
    return any(not backtest_status_is_terminal(e.get("status")) for e in filtered)


def _compute_runtime_projection(
    user_id: str, worldview_id: str, strategy_id: str, engine_id_set: frozenset[str]
) -> RuntimeStatusProjection:
    """Single-strategy runtime-status projection for the ``run_state`` signal.

    Degrades to the in-process-only projection on a durable-store outage
    rather than failing the caller entirely -- mirrors ``_paper_runtime_status``'s
    own outage isolation. Used by ``get_strategy`` and ``strategy_action``'s
    dispatcher (single-record paths); ``list_strategies`` uses the bulk entry
    point instead (ARCH_GUIDANCE item 3 -- never this per-record path in a loop).
    """
    try:
        return compute_runtime_status(
            user_id,
            strategy_id,
            mode=None,
            engine_id_set=engine_id_set,
            worldview_id=worldview_id,
            include_durable=True,
        )
    except RuntimeStatusStoreError as exc:
        logger.warning(
            "compute_runtime_status_degraded",
            extra={"user_id": user_id, "strategy_id": strategy_id, "error": str(exc)},
        )
        return compute_runtime_status(
            user_id,
            strategy_id,
            mode=None,
            engine_id_set=engine_id_set,
            worldview_id=worldview_id,
            include_durable=False,
        )


def _strategy_payload(
    strategy_id: str,
    record: dict[str, Any],
    variants: list[dict[str, Any]],
    *,
    user_id: str,
    include_runtime: bool,
    current_engine_build_hash: str,
    runtime_projection: Optional[RuntimeStatusProjection],
    include_effective_params: bool = False,
    include_job_history: bool = True,
    runtime_limit: Optional[int] = None,
    runtime_status: str = "",
    visible_backtest_entries: Optional[list[dict[str, Any]]] = None,
) -> tuple[dict[str, Any], StrategyLifecycleState, StrategyRunState]:
    state = derive_lifecycle_state(record, variants)
    params = _default_params(record)
    if visible_backtest_entries is not None:
        entries = visible_backtest_entries
    else:
        from rivus.routes.backtests import _collect_visible_backtest_entries

        entries = _collect_visible_backtest_entries(user_id)
    run_state = derive_run_state(
        state,
        runtime_projection=runtime_projection,
        has_active_backtest=_strategy_has_active_backtest(strategy_id, entries),
    )
    recorded_backtest_metrics = params.get(  # typed-product-ignore: params is the raw persisted strategy-config payload (ADR-094 job_history pattern above reads the same untyped storage boundary); _backtest_metrics is an optional block, absent on records predating provenance tracking
        "_backtest_metrics", {}
    )
    # Engine leg only (never the strategy leg -- that would require importing
    # arbitrary strategy code on this read path, per ARCH_GUIDANCE point 8).
    # ``current_engine_build_hash`` is computed ONCE by the caller (per
    # request, not per record) and passed in here.
    provenance_status = derive_backtest_provenance_leg(
        recorded_backtest_metrics.get("engine_build_hash"), current_engine_build_hash
    )
    # Copy, not mutate: params.get("_backtest_metrics", {}) may be a live
    # reference into the persisted strategy-config payload — spreading into a
    # new dict keeps job_history (and the derived provenance_status) out of
    # storage (ADR-094 pattern, ADR-111 derive-at-read-time).
    backtest_metrics: dict[str, Any] = {**recorded_backtest_metrics}
    if include_job_history:
        # ADR-141: job_history is detail-only and carries an unbounded nested
        # collection -- computed (and _filter_backtest_entries scanned) only
        # for get_strategy's single-row read, never per-row inside
        # list_strategies's loop. Skipping the call entirely here (not
        # deleting the key after computing it) is what removes the O(N x M)
        # scan cost, not just the response bytes.
        backtest_metrics["job_history"] = _job_history_for_strategy(strategy_id, entries)
    backtest_metrics["provenance_status"] = provenance_status.value
    payload: dict[str, Any] = {
        "strategy_id": strategy_id,
        "display_name": record.get("display_name", strategy_id),
        "lifecycle_state": state.value,
        "run_state": run_state.value,
        # No ``performance_gates`` projection (ADR-106). ``backtest_metrics``
        # stays: those are real measurements a human approver reads, not a gate
        # block. The stored ``_performance_gates`` block still exists on records
        # that carry it, but is no longer a state-derivation input (amends
        # ADR-031, ADR-106) and is not projected onto this surface.
        "backtest_metrics": backtest_metrics,
        "source": _source_payload(record),
    }
    if include_effective_params:
        payload["effective_params"] = merge_effective_strategy_params(
            record, legacy_variant=_legacy_one_to_one_variant(strategy_id, variants)
        )
    if include_runtime:
        payload["runtime"] = _paper_runtime_status(
            strategy_id, user_id, variants, limit=runtime_limit, status=runtime_status
        )
    return payload, state, run_state


# ---------------------------------------------------------------------------
# get_strategy / list_strategies
# ---------------------------------------------------------------------------


def _page_bounds_error(limit: Optional[int], offset: int) -> Optional[str]:
    """Return an INVALID_SPEC envelope when ``limit``/``offset`` are out of range."""
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if limit is not None and (not isinstance(limit, int) or limit < 1 or limit > 500):
        return error_envelope(ErrorCode.INVALID_SPEC, "limit must be an integer between 1 and 500")
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if not isinstance(offset, int) or offset < 0:
        return error_envelope(
            ErrorCode.INVALID_SPEC, "offset must be an integer greater than or equal to 0"
        )
    return None


@_log_tool
def get_strategy(
    strategy_id: str,
    worldview_id: str = "",
    limit: Optional[int] = None,
    status: str = "",
) -> str:
    """Return one strategy's lifecycle state, runtime, params, and source.

    NOTE: ``lifecycle_state`` does NOT indicate whether an engine is currently
    running — it is a registry workflow stage (``derive_lifecycle_state`` has zero
    engine/runtime dependency; a strategy can sit in ``BACKTESTING`` while a paper
    engine launched under an earlier version is still running). This ``runtime``
    block below is the actual liveness answer, as is ``get_paper_strategy_status``/
    ``get_strategy_status`` and the aggregate ``list_active_engines``.

    ``source`` carries the registered implementation's provenance —
    ``source_ref``, ``source_version_id``, ``code_hash``, ``rel_path``,
    ``module_path``, ``class_name``. Pass ``source.source_ref`` to
    ``get_user_code`` for the code body; it is ``None`` (as are the other
    user-code pointers) for a strategy registered against an SDK/builtin class
    rather than submitted source.

    ``worldview_id`` non-blank: resolve the strategy only in that worldview
    (``NOT_FOUND`` if absent there, no fallback). Blank: search the active
    worldview first, then the rest of the user's worldviews, first match wins.

    ``limit`` (1-500) caps how many newest-first ``runtime.running_engines`` rows
    come back; omit it for every row. ``status`` keeps only engines with that exact
    status, or pass ``"active"`` to drop every terminally finished engine.
    ``runtime.is_running`` is unaffected by either — it always reflects the full
    engine set — and ``runtime.count`` always reports how many rows matched before
    ``limit`` was applied.

    ``effective_params`` is the full parameter set an engine launched for this
    strategy id resolves to — the same layering ``resolve_runtime`` applies (see
    :func:`rivus.strategy_registry_service.merge_effective_strategy_params`), not
    ``default_params`` alone. It is what an out-of-process executor reads to
    decide whether a strategy id is safe to trade (ADR-071); ``list_strategies``
    omits it so a 500-row page stays small.

    ``backtest_metrics.job_history`` (ADR-094) is a newest-first, 100-row-capped
    list of ``{job_id, batch_id, created_at, status}`` for this strategy's
    backtest jobs, sourced from the same entries ``list_backtests(strategy_id=
    ...)`` filters — so reconstructing recent activity doesn't need N individual
    ``get_backtest_job`` calls. Always present (``[]`` when the strategy has no
    backtests yet); every other pre-existing ``backtest_metrics`` field's
    presence and value is unchanged — ``job_history`` is a strict addition.
    """
    user_id = _session_user_id().strip()
    if not user_id:
        return _auth_error()
    clean = strategy_id.strip()
    if not clean:
        return error_envelope(ErrorCode.INVALID_SPEC, "strategy_id is required")
    bounds_error = _page_bounds_error(limit, 0)
    if bounds_error is not None:
        return bounds_error
    status_error = engine_status_filter_error(status)
    if status_error is not None:
        return error_envelope(ErrorCode.INVALID_SPEC, status_error)

    try:
        resolved_worldview, record = resolve_strategy_worldview(user_id, worldview_id, clean)
    except StrategyNotFoundError:
        return _not_found(clean)

    from rivus.routes.backtests import _collect_visible_backtest_entries

    entries = _collect_visible_backtest_entries(user_id)
    variants = list_variants(user_id, resolved_worldview, strategy_id=clean)
    current_engine_build_hash = resolve_engine_build_hash()
    runtime_projection = _compute_runtime_projection(
        user_id, resolved_worldview, clean, build_engine_id_set(clean, variants)
    )
    payload, state, _run_state = _strategy_payload(
        clean,
        record,
        variants,
        user_id=user_id,
        include_runtime=True,
        current_engine_build_hash=current_engine_build_hash,
        runtime_projection=runtime_projection,
        include_effective_params=True,
        include_job_history=True,
        runtime_limit=limit,
        runtime_status=status,
        visible_backtest_entries=entries,
    )
    payload["worldview_id"] = resolved_worldview
    return ok_envelope(payload, state=state.value)


@_log_tool
def list_strategies(
    worldview_id: str = "",
    lifecycle_state: str = "",
    limit: Optional[int] = None,
    offset: int = 0,
) -> str:
    """List registry strategies for the user, optionally filtered by lifecycle state.

    Each row carries the same projection ``get_strategy`` returns, including the
    ``source`` provenance pointer (see :func:`get_strategy`), minus three
    detail-only blocks: ``runtime``, ``effective_params``, and
    ``backtest_metrics.job_history`` (ADR-141 — job_history is an unbounded
    nested list, unsafe to multiply across every row of a page). For a
    strategy's backtest job history, call ``list_backtests(strategy_id=...)``
    — the identical ``_filter_backtest_entries`` predicate ``get_strategy``'s
    ``job_history`` itself uses. For the full single-strategy detail view
    (runtime, effective_params, and job_history together), call
    ``get_strategy(strategy_id=...)``. NOTE: ``lifecycle_state``
    does NOT indicate whether an engine is currently running — it is a registry
    workflow stage (``derive_lifecycle_state`` has zero engine/runtime dependency).
    Use ``is_running``/``active_engine_count`` below, ``get_strategy_status``, or
    ``list_active_engines`` for actual liveness.

    ``is_running`` (bool), ``active_engine_count`` (int), and ``run_state`` all come
    from the SAME shared bulk projection call (``bulk_run_state_evidence``, ADR-134/
    ADR-136) for the whole listing, not one call per row and not two disagreeing
    calls — and, like ``get_strategy(strategy_id).runtime``, that projection resolves
    a strategy's registered deploy-variant ids, so an engine launched under a variant
    id distinct from its parent ``strategy_id`` is counted here too.

    ``limit`` (1-500) and ``offset`` (>= 0) page over the rows left after the
    ``lifecycle_state`` filter; omit ``limit`` to get every row. ``total_count``
    always reports how many strategies matched before paging.
    """
    user_id = _session_user_id().strip()
    if not user_id:
        return _auth_error()
    bounds_error = _page_bounds_error(limit, offset)
    if bounds_error is not None:
        return bounds_error

    resolved_worldview = _resolve_worldview(user_id, worldview_id)
    if not resolved_worldview:
        return ok_envelope({"strategies": [], "worldview_id": None, "total_count": 0})

    state_filter: Optional[StrategyLifecycleState] = None
    if lifecycle_state.strip():
        try:
            state_filter = StrategyLifecycleState(lifecycle_state.strip())
        except ValueError:
            return error_envelope(
                ErrorCode.INVALID_SPEC,
                f"lifecycle_state must be one of " f"{[s.value for s in StrategyLifecycleState]}",
            )

    from rivus.routes.backtests import _collect_visible_backtest_entries

    entries = _collect_visible_backtest_entries(user_id)
    # Memoized ONCE per request, not per record: resolve_engine_build_hash()
    # globs and hashes the entire flow_framework/v3 tree on every call.
    current_engine_build_hash = resolve_engine_build_hash()
    records = [
        record
        for record in _list_strategy_records(user_id, resolved_worldview)
        if str(record.get("strategy_id") or "")
    ]
    # Hoisted above the loop, same pattern as `entries`/`current_engine_build_hash`
    # above: one bulk list_engine_jobs() scan for every strategy in this page,
    # never once per record (ARCH_GUIDANCE item 3 — the exact perf regression
    # this bulk entry point exists to prevent).
    strategy_variants: dict[str, list[dict[str, Any]]] = {
        str(record["strategy_id"]): list_variants(
            user_id, resolved_worldview, strategy_id=str(record["strategy_id"])
        )
        for record in records
    }
    # ADR-136: ONE shared projection call (inside bulk_run_state_evidence)
    # feeds run_state, is_running, AND active_engine_count below -- previously
    # two separate calls (this function's own compute_user_engine_projection
    # for is_running/active_engine_count, plus bulk_run_state_evidence for
    # run_state) could disagree with each other and each paid a full scan.
    # Fails loud (WORKER_UNAVAILABLE) on a durable-store outage rather than
    # degrading to a silently-stale in-memory-only view -- an agent acting on
    # a stale "not running" signal for a live strategy is exactly the failure
    # mode ADR-134 exists to prevent; absence of durable evidence is not proof
    # a strategy stopped running, so this call site no longer guesses.
    # `get_strategy`'s `_compute_runtime_projection` is a different,
    # lower-frequency call site and is unaffected by this policy (ADR-136).
    try:
        run_state_evidence = bulk_run_state_evidence(user_id, strategy_variants)
    except RuntimeStatusStoreError:
        logger.exception("mcp_list_strategies_engine_projection_store_unavailable")
        return error_envelope(
            ErrorCode.WORKER_UNAVAILABLE,
            "Strategy runtime state is temporarily unavailable.",
        )

    rows: list[dict[str, Any]] = []
    for record in records:
        sid = str(record["strategy_id"])
        variants = strategy_variants[sid]
        payload, state, _run_state = _strategy_payload(
            sid,
            record,
            variants,
            user_id=user_id,
            include_runtime=False,
            current_engine_build_hash=current_engine_build_hash,
            runtime_projection=run_state_evidence[sid],
            include_job_history=False,
            visible_backtest_entries=entries,
        )
        if state_filter is not None and state != state_filter:
            continue
        strategy_projection = run_state_evidence[sid]
        payload["is_running"] = strategy_projection.is_running
        payload["active_engine_count"] = len(strategy_projection.effectively_running)
        rows.append(payload)

    total_count = len(rows)
    paged = rows[offset : offset + limit] if limit is not None else rows[offset:]
    return ok_envelope(
        {
            "strategies": paged,
            "worldview_id": resolved_worldview,
            "total_count": total_count,
        }
    )


# ---------------------------------------------------------------------------
# list_active_engines
# ---------------------------------------------------------------------------


@_log_tool
def list_active_engines(mode: str = "", status: str = "") -> str:
    """List every one of this user's currently non-terminal paper/live engines.

    ADR-134: answers "which of my engines are running right now" directly, as one
    filter over the shared per-user :func:`compute_user_engine_projection` — not one
    ``get_strategy_status`` call per registered strategy. Cross-strategy: use
    ``get_strategy_status(strategy_id)`` for one strategy's full detail (including a
    worker-observability refresh for paper engines), or ``list_strategies``'
    ``is_running``/``active_engine_count`` fields for a per-row liveness summary
    alongside the registry listing.

    ``mode`` (``"paper"`` or ``"live"``, omit for both) and ``status`` (one exact
    engine status, or the ``"active"`` shorthand for every non-terminal status) accept
    exactly the same values and reject an unusable value with the same message
    ``get_strategy_status`` does — the two tools share their filter-validation helpers.
    The base result set is always every non-terminal engine (there is no way to widen
    it to terminal/historical engines here — that is what ``get_strategy_status``'
    ``durable_jobs`` and ``list_backtests`` are for); ``status`` further narrows within
    that non-terminal base set.

    Each row is the same shape ``get_strategy_status``'s ``running``/``durable_jobs``
    rows use (``engine_id``, ``strategy_id``, ``strategy_name``, ``mode``, ``status``,
    ``created_at``, ``pid``, ``error``) — this tool never fetches per-engine
    worker-runtime observability (no ``batch_job_id``, no ``runtime_observability``
    key, no distinct ``started_at``: at this layer ``started_at`` is not a separate
    field from ``created_at``): that per-engine trading-worker fan-out is a real cost
    this aggregate listing exists specifically to avoid. Call ``get_strategy_status``
    or ``get_trade_intents`` for that per-engine detail once you know which engine you
    need it for. ``error`` carries the engine-authored failure text (redacted); it is
    this tool's diagnostic-summary field.
    """
    user_id = _session_user_id().strip()
    if not user_id:
        return _auth_error()

    clean_mode = mode.strip().lower()
    if clean_mode and clean_mode not in _ENGINE_MODES:
        return error_envelope(
            ErrorCode.INVALID_SPEC, f"mode must be one of: {', '.join(_ENGINE_MODES)}"
        )
    status_error = engine_status_filter_error(status)
    if status_error is not None:
        return error_envelope(ErrorCode.INVALID_SPEC, status_error)

    try:
        projection = compute_user_engine_projection(
            user_id,
            mode=clean_mode or None,
            depth=EngineProjectionDepth.LIVENESS_SCOPED,
            precedence=EngineMergePrecedence.TERMINAL_DURABLE_WINS,
        )
    except RuntimeStatusStoreError:
        logger.exception("mcp_list_active_engines_store_unavailable")
        return error_envelope(
            ErrorCode.WORKER_UNAVAILABLE,
            "Strategy runtime state is temporarily unavailable.",
        )

    selected, total = select_engine_views(
        projection.effectively_running,
        statuses=resolve_engine_status_filter(status),
        limit=None,
    )
    engines = [
        render_engine_row(view, observability=None, detail=EngineRowDetail.STANDARD)
        for view in selected
    ]
    return ok_envelope(
        {
            "engines": engines,
            "count": total,
            "mode": clean_mode or None,
        }
    )


# ---------------------------------------------------------------------------
# list_all_engines (admin-only)
# ---------------------------------------------------------------------------


@_log_tool
def list_all_engines() -> str:
    """Admin-only: every paper/live engine of EVERY tenant, view-only (ADR-152).

    Unlike ``list_active_engines`` (the caller's own non-terminal engines), this
    lists every engine in the configured environment for every tenant, terminal ones
    included — the crashed ``FAILED`` engine whose ``desired_state`` is still
    ``running`` is the case it exists to surface, and it is invisible to every
    per-user tool including a direct ``get_strategy`` on its exact id.

    Denied with ``TIER_NOT_ALLOWED`` for a non-admin caller, checked before any store
    read. Read-only: nothing here starts, stops, restarts, or otherwise mutates an
    engine.

    Each row carries ``engine_id``, ``strategy_id``, ``strategy_name``, ``mode``,
    corrected ``status``, ``desired_state``, ``created_at``, ``pid``, ``error``, the
    CURRENT lease triple (``lease_worker_id``, ``lease_expires_at``, ``lease_epoch``)
    and the bounded run-record aggregates (``trade_count``, ``total_pnl``,
    ``final_equity``). Every field is an O(1) scalar off the engine-job meta already
    read — this tool never fans out to the trading worker and never returns a
    per-engine collection. ``lease_*`` is current state only; there is no
    acquisition history. For a specific engine's per-trade detail call
    ``get_engine_trades`` **as that engine's owner** — it is deliberately not
    admin-widened.

    ``env`` is the single configured deployment environment every row belongs to.
    One environment per server process; a cross-environment view is not available
    here and is not faked.
    """
    import rivus.server as server
    from rivus.config import RIVUS_ENV_VAR, get_rivus_env

    user_id = _session_user_id().strip()
    if not user_id:
        return _auth_error()

    if not server._caller_is_admin(user_id):
        return error_envelope(
            ErrorCode.TIER_NOT_ALLOWED,
            "list_all_engines requires an admin caller.",
        )

    env = get_rivus_env()
    if not env:
        logger.error("mcp_list_all_engines_env_unset")
        return error_envelope(
            ErrorCode.INTERNAL_ERROR,
            f"{RIVUS_ENV_VAR} is not configured; engine rows cannot declare their environment.",
        )

    try:
        views = compute_admin_engine_projection(user_id)
    except RuntimeStatusStoreError:
        logger.exception("mcp_list_all_engines_store_unavailable")
        return error_envelope(
            ErrorCode.WORKER_UNAVAILABLE,
            "Strategy runtime state is temporarily unavailable.",
        )

    selected, total = select_engine_views(views, statuses=None, limit=None)
    engines = [
        {
            **render_engine_row(view, observability=None, detail=EngineRowDetail.ADMIN),
            "env": env,
        }
        for view in selected
    ]
    return ok_envelope({"engines": engines, "count": total, "env": env})


# ---------------------------------------------------------------------------
# promote_strategy
# ---------------------------------------------------------------------------


def _worldview_launch_config(
    user_id: str, worldview_id: str
) -> tuple[dict[str, Any], Optional[str]]:
    """Resolve the worldview's tradable universe for a paper/live variant.

    Returns ``(config, error)``. Reads the worldview record directly (no HTTP) so the
    universe is explicit — a worldview with no tradable universe is a loud failure,
    never a silent empty launch. Also derives ``primary_frequency``/``bar_frequencies``
    from the worldview's own ``bar_frequency`` field, so callers never have to pass an
    explicit frequency override for the common case of "trade at the worldview's own
    clock". A worldview record missing ``bar_frequency`` entirely is a loud failure
    (legacy/corrupted record) rather than a silent ``"1h"`` default — canonically
    written records always carry the field (``_new_worldview_record``).
    """
    from rivus.worldviews import load_worldview_detail

    detail = load_worldview_detail(worldview_id, user_id=user_id)
    if not isinstance(detail, dict):
        return {}, f"worldview {worldview_id!r} not found"
    instruments = detail.get("instruments") or detail.get("universe") or []
    prediction_universes = detail.get("prediction_universes") or []
    reference_instruments = detail.get("reference_instruments") or []
    if not instruments and not prediction_universes:
        return {}, (
            f"worldview {worldview_id!r} has no tradable universe — configure its "
            "instruments or prediction_universes before promoting"
        )
    bar_frequency = detail.get("bar_frequency")
    if not isinstance(bar_frequency, str) or not bar_frequency.strip():
        return {}, (
            f"worldview {worldview_id!r} is missing bar_frequency — cannot derive "
            "primary_frequency/bar_frequencies for the launched variant"
        )
    config: dict[str, Any] = {}
    if instruments:
        config["instruments"] = list(instruments)
    if prediction_universes:
        config["prediction_universes"] = list(prediction_universes)
    if reference_instruments:
        config["reference_instruments"] = list(reference_instruments)
    config["primary_frequency"] = bar_frequency
    config["bar_frequencies"] = [bar_frequency]
    return config, None


def _default_paper_capital() -> float:
    """Env-configurable ``initial_capital`` default for a launched paper/live strategy.

    Applied by :func:`_ensure_deploy_variant` whenever a caller omits an explicit
    ``initial_capital`` and no runtime value exists already — a disclosed,
    env-var-configurable product default, never a silent launch-time invention.
    """
    return float(os.environ.get(_DEFAULT_PAPER_CAPITAL_ENV_VAR, _DEFAULT_PAPER_CAPITAL_FALLBACK))


def _resolve_variant_capital(
    initial_capital: Optional[float], existing: Optional[dict[str, Any]]
) -> float:
    """Resolve the ``initial_capital`` to store on a launched paper/live strategy.

    An explicit caller value always wins. When omitted (``None``) on a relaunch of
    an already-configured strategy, the previously stored runtime
    ``initial_capital`` is preserved rather than reset — so a
    deliberately set capital (e.g. 200 or 50000) survives a bare
    ``start_strategy``/``promote_strategy`` call. Only a genuine first launch, or an
    existing strategy with no stored capital, falls back to :func:`_default_paper_capital`.
    """
    if initial_capital is not None:
        return float(initial_capital)
    if existing is not None:
        stored = (existing.get("param_overrides") or {}).get("initial_capital")
        if stored is not None:
            return float(stored)
    return _default_paper_capital()


def _resolve_variant_egress_geo(geo: Optional[str], existing: Optional[dict[str, Any]]) -> str:
    """Resolve the ``egress_geo`` to store on a launched paper/live strategy.

    Mirrors :func:`_resolve_variant_capital`: an explicit caller value wins, and
    when omitted on a relaunch the previously stored geo is preserved. That
    persistence is the point of the parameter — a watchdog relaunch or restart
    that quietly reverted to US egress would submit orders from a geoblocked IP
    and read as a broker outage rather than a lost setting.

    Raises:
        ValueError: ``geo`` is not a known :class:`EgressGeo`.
    """
    from flow_framework.v3.contracts.egress_geo import EgressGeo

    if geo is not None:
        return EgressGeo(geo).value
    if existing is not None:
        stored = (existing.get("param_overrides") or {}).get("egress_geo")
        if stored is not None:
            return EgressGeo(str(stored)).value
    return EgressGeo.US.value


def _ensure_deploy_variant(
    user_id: str,
    worldview_id: str,
    strategy_id: str,
    record: dict[str, Any],
    stage: str,
    initial_capital: Optional[float] = None,
    *,
    deploy_variant_id: Optional[str] = None,
    launch_config: Optional[dict[str, Any]] = None,
    egress_geo: Optional[str] = None,
) -> tuple[str, Optional[str]]:
    """Prepare a ``stage`` (paper|live) strategy record for launch.

    Builds runtime params from the worldview universe. The record's stored
    ``_performance_gates`` block is NOT copied into runtime params (ADR-106) — it was
    inert at the engine (``rivus/engine_launch.py`` carries unknown keys through and
    the worker ignores them) and stripped again downstream. ``initial_capital`` is threaded
    into the stored strategy params too; when omitted (``None``) on a relaunch, the
    existing strategy's stored capital is preserved (see :func:`_resolve_variant_capital`),
    otherwise it falls back to :func:`_default_paper_capital`. Custom keys already
    stored on the strategy (e.g. strategy constructor params set
    via ``submit_strategy``) are preserved across relaunches; launch-computed keys
    always refresh and win on conflict. Returns ``(strategy_id, error)``.

    ``deploy_variant_id`` is accepted only as a legacy no-op when equal to
    ``strategy_id``. New launches use the first-class strategy id as the engine
    identity; parent/child deploy variants are no longer minted.
    """
    if deploy_variant_id and deploy_variant_id != strategy_id:
        return (
            "",
            "parent/child strategy variants are deprecated; launch the standalone "
            f"strategy_id {deploy_variant_id!r} directly after migrating it to a strategy record",
        )

    if launch_config is None:
        launch_config, err = _worldview_launch_config(user_id, worldview_id)
        if err is not None:
            return "", err

    try:
        current_record = get_strategy_record(user_id, worldview_id, strategy_id)
    except StrategyNotFoundError:
        current_record = record
    stored_runtime = dict(current_record.get("runtime_params") or {})
    existing = {"param_overrides": stored_runtime}

    resolved_capital = _resolve_variant_capital(initial_capital, existing)
    try:
        resolved_geo = _resolve_variant_egress_geo(egress_geo, existing)
    except ValueError as exc:
        return "", str(exc)
    default_params = _default_params(record)
    existing_overrides: dict[str, Any] = stored_runtime
    overrides = {
        **existing_overrides,
        **launch_config,
        "description": record.get("description", ""),
        "initial_capital": resolved_capital,
        "egress_geo": resolved_geo,
    }
    if uses_trade_intent_outbox({**default_params, **overrides}):
        overrides["execution_owner"] = EXECUTION_OWNER_USER_AGENT
        overrides["signal_delivery"] = SIGNAL_DELIVERY_MCP_PULL
    update_strategy_runtime_params(
        user_id,
        worldview_id,
        strategy_id,
        overrides,
        deploy_mode=stage,
        remove_keys=_RUNTIME_PARAM_KEYS_RETIRED_AT_LAUNCH,
    )
    return strategy_id, None


def _launch_engine(
    variant_id: str, stage: str, user_id: str, *, live_launch_approved: bool = False
) -> tuple[dict[str, Any], Optional[str]]:
    """Launch the paper/live engine via the existing launch primitive (no parallel path).

    ``live_launch_approved`` threads the real-money live gate through to
    ``_start_live_strategy_for_user``. It defaults to ``False`` (fail-safe):
    only the post-approval promote path and a resume of an already-approved
    live variant assert ``True``.
    """
    from fastapi import HTTPException

    import rivus.server as server

    try:
        started = server._start_live_strategy_for_user(
            variant_id, stage, user_id, live_launch_approved=live_launch_approved
        )
    except HTTPException as exc:
        detail = exc.detail
        message = detail if isinstance(detail, str) else json.dumps(detail)
        return {}, message
    return started, None


def _config_hash_for_launch(overrides: dict[str, Any]) -> str:
    """Stable hash for the resolved paper/live launch config."""

    canonical = json.dumps(overrides, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _config_version_for_launch(
    *, strategy_id: str, deploy_id: str, overrides: dict[str, Any]
) -> str:
    """Human-readable config version; legacy deploy ids are only a compatibility label."""

    configured = str(overrides.get("config_version") or "").strip()
    if configured:
        return configured
    legacy_prefix = f"{strategy_id}_bt_"
    if deploy_id.startswith(legacy_prefix):
        return deploy_id.removeprefix(legacy_prefix)
    for suffix in ("-paper", "-live"):
        if deploy_id == f"{strategy_id}{suffix}":
            return strategy_id
    return deploy_id


def execution_identity_for_variant(
    user_id: str,
    worldview_id: str,
    strategy_id: str,
    deploy_id: str,
    mode: str,
    record: dict[str, Any],
) -> dict[str, Any]:
    """Canonical execution identity shared by paper/live launch surfaces."""

    variant = next(
        (
            v
            for v in list_variants(user_id, worldview_id, strategy_id=strategy_id)
            if str(v.get("variant_id")) == deploy_id
        ),
        None,
    )
    overrides = dict(variant.get("param_overrides") or {}) if variant is not None else {}
    return {
        "strategy_id": strategy_id,
        "strategy_source_version_id": record.get("source_version_id"),
        "config_version": _config_version_for_launch(
            strategy_id=strategy_id, deploy_id=deploy_id, overrides=overrides
        ),
        "config_hash": _config_hash_for_launch(overrides),
        "mode": mode,
        "legacy_deploy_id": deploy_id,
    }


def _spec_hash_for_record(record: dict[str, Any], launch_config: dict[str, Any]) -> str:
    """Stable hash of the exact strategy version approved for live launch."""
    meta = record.get("_meta") if isinstance(record.get("_meta"), dict) else {}
    version_number = meta.get("version_number")
    if not isinstance(version_number, int):
        version_number = 1
    backtest_metrics = _default_params(record).get("_backtest_metrics") or {}
    material = {
        "strategy_id": record.get("strategy_id"),
        "module_path": record.get("module_path"),
        "class_name": record.get("class_name"),
        "code_hash": record.get("code_hash"),
        "version_number": version_number,
        "default_params": record.get("default_params") or {},
        "runtime_params": record.get("runtime_params") or {},
        "launch_config": launch_config,
        "engine_build_hash": backtest_metrics.get("engine_build_hash"),
        "strategy_closure_hash": backtest_metrics.get("strategy_closure_hash"),
    }
    canonical = json.dumps(material, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _promote_provenance_warning(
    user_id: str,
    worldview_id: str,
    strategy_id: str,
    # typed-product-ignore: same raw persisted strategy-config record every function in this module already reads (see _spec_hash_for_record above, this module's established representation)
    record: dict[str, Any],
) -> Optional[str]:
    """Provenance staleness note for the human-approval envelope.

    Compares the engine leg unconditionally and the strategy-closure leg only
    when the strategy class is resolvable on this cold, single-record path
    (never on the ``_strategy_payload`` read path — see ARCH_GUIDANCE point 8).
    Returns ``None`` when FRESH (nothing to warn about).

    Can raise: ``resolve_engine_build_hash`` raises ``ValueError`` when an
    engine-identity source file is missing; ``resolve_class_for_session`` can
    raise ``ModuleNotFoundError`` via a live ``importlib.import_module`` if a
    strategy's module isn't importable in the server process;
    ``resolve_strategy_closure_hash`` reads files and can raise ``OSError``.
    This is a deliberate fail-loud choice (CLAUDE.md: no try/except for
    deterministic failures), not a guarantee that this function never raises
    — callers must call it only where an unhandled exception is acceptable.

    AC7 of R2 (RV-backtest-identity-resolver-race-d333) — the closure-hash
    derivation this compares against changed (redundant in-repo MRO source
    reads dropped, see ``resolve_strategy_closure_hash``). This function makes
    the accepted, deliberate transition: it always compares a stamp's recorded
    ``strategy_closure_hash`` against the NEW derivation, with no version-gate
    branch kept alive for the old one. A stamp written before this change
    reads STALE on its first post-change read (``derive_backtest_provenance_leg``
    sees two differently-derived hashes and reports a mismatch) — a one-time,
    non-blocking transition (this is a compare-at-approval-time warning, never
    a promotion block), not a silent side effect.
    """
    backtest_metrics = _default_params(record).get("_backtest_metrics") or {}
    current_engine_build_hash = resolve_engine_build_hash()
    legs = [
        derive_backtest_provenance_leg(
            backtest_metrics.get("engine_build_hash"), current_engine_build_hash
        )
    ]
    strategy_class = resolve_class_for_session(
        user_id, strategy_id, worldview_id=worldview_id or None
    )
    if strategy_class is not None:
        current_code_hash = resolve_strategy_code_hash(
            strategy_class, registry_code_hash=record.get("code_hash")
        )
        if current_code_hash is not None:
            current_closure_hash, _closure_hash_version = resolve_strategy_closure_hash(
                strategy_class, current_code_hash, current_engine_build_hash
            )
            legs.append(
                derive_backtest_provenance_leg(
                    backtest_metrics.get("strategy_closure_hash"), current_closure_hash
                )
            )
    status = combine_backtest_provenance_legs(*legs)
    if status is BacktestProvenanceStatus.FRESH:
        return None
    return (
        f"provenance: {status.value} — the engine and/or strategy code that "
        f"produced this strategy's recorded backtest metrics may no longer "
        f"match the current code (compare-at-approval-time signal, not a block)"
    )


def _promote_paper(
    user_id: str, worldview_id: str, strategy_id: str, record: dict[str, Any]
) -> str:
    """Removed paper promote path — kept only for import/test discovery safety.

    Paper engines are started via ``start_strategy(mode=\"paper\")``.
    """
    del user_id, worldview_id, strategy_id, record
    return error_envelope(
        ErrorCode.INVALID_SPEC,
        'promote_strategy(to="paper") is removed — use start_strategy(strategy_id, mode="paper")',
        blockers=(
            Blocker(
                code=ErrorCode.INVALID_SPEC,
                message='use start_strategy(strategy_id, mode="paper") after run_backtest',
                resolve_with="start_strategy",
            ),
        ),
    )


def _human_approval_required_envelope(
    strategy_id: str,
    channels: ChannelAvailability,
    approval_id: str,
    expires_at: str,
    provenance_note: Optional[str] = None,
) -> str:
    channel_names = ", ".join(c.value for c in channels.available)
    message = (
        f"live promotion of {strategy_id!r} needs out-of-band human approval; "
        f"a code was issued now and delivered via: {channel_names}; it expires at "
        f"{expires_at} (single use, bound to this strategy+spec). Approve in the "
        "Rivus UI (Strategies → pending approvals) or relay the code with "
        "approval_code=..."
    )
    if provenance_note:
        message = f"{message} ({provenance_note})"
    return error_envelope(
        ErrorCode.HUMAN_APPROVAL_REQUIRED,
        message,
        blockers=(
            Blocker(
                code=ErrorCode.HUMAN_APPROVAL_REQUIRED,
                message=(
                    f"approve via one of: {channel_names} "
                    f"(approval_id={approval_id}); channels unavailable: "
                    f"{json.dumps(channels.unavailable)}"
                ),
                resolve_with="promote_strategy",
            ),
        ),
    )


def _outbox_execution_brokers(params: dict[str, Any]) -> set[str]:
    """Collect the outbox execution broker/venue names declared in strategy params.

    The user-agent trade-intent outbox declares its per-instrument venue in
    ``venue_execution_specs`` (each spec's ``venue`` is a broker-equivalent name,
    e.g. ``"polymarket"``); an explicit ``broker`` param, if present, is also
    honored. Returns the lowercased set (empty when none is declared).
    """
    if not uses_trade_intent_outbox(params):
        return set()
    brokers: set[str] = set()
    specs = params.get("venue_execution_specs")
    if isinstance(specs, dict):
        for spec in specs.values():
            if isinstance(spec, dict):
                venue = str(spec.get("venue", "")).strip().lower()
                if venue:
                    brokers.add(venue)
    rotating_prefix = str(params.get("rotating_polymarket_prefix", "")).strip().lower()
    if rotating_prefix:
        brokers.add("polymarket")
    explicit = str(params.get("broker", "")).strip().lower()
    if explicit:
        brokers.add(explicit)
    return brokers


def _live_execution_broker_blocker(record: dict[str, Any]) -> Optional[Blocker]:
    """Defense-in-depth: never set ``lifecycle_state=LIVE`` for an outbox broker
    that has no real live execution path.

    Applies to all strategies that are on the user-agent trade-intent
    outbox path. Explicit execution-owner + signal-delivery flags still work,
    and outbox routing declaration via ``venue_execution_specs`` or
    ``rotating_polymarket_prefix`` is now accepted without those flags.
    For an outbox strategy, every declared execution broker/venue must be in
    ``rivus.mcp.broker_sync.LIVE_EXECUTION_BROKERS`` (only Polymarket has a real
    emission path today; the equities adapter emits nothing). An outbox strategy
    with an unresolved or non-allowlisted broker is blocked loudly. Returns
    ``None`` when the guard does not apply or passes.
    """
    params = _default_params(record)
    if not uses_trade_intent_outbox(params):
        return None

    brokers = _outbox_execution_brokers(params)
    disallowed = sorted(b for b in brokers if b not in LIVE_EXECUTION_BROKERS)
    if brokers and not disallowed:
        return None

    offending = ", ".join(disallowed) if disallowed else "(unresolved)"
    return Blocker(
        code=ErrorCode.GATE_FAILED,
        message=(
            f"live execution is not available for outbox broker(s): {offending} — only "
            f"{sorted(LIVE_EXECUTION_BROKERS)} have a real live execution path "
            "(rivus.mcp.broker_sync.LIVE_EXECUTION_BROKERS)"
        ),
        resolve_with="get_strategy",
    )


def _promote_live(
    user_id: str,
    worldview_id: str,
    strategy_id: str,
    record: dict[str, Any],
    approval_code: str,
    egress_geo: Optional[str] = None,
) -> str:
    # Defense-in-depth: an outbox strategy may only go live on a broker that has a
    # real live execution path (rivus.mcp.broker_sync.LIVE_EXECUTION_BROKERS).
    broker_blocker = _live_execution_broker_blocker(record)
    if broker_blocker is not None:
        return error_envelope(
            ErrorCode.GATE_FAILED,
            f"live promotion of {strategy_id!r} blocked: broker has no live execution path",
            blockers=(broker_blocker,),
        )

    launch_config, launch_config_err = _worldview_launch_config(user_id, worldview_id)
    if launch_config_err is not None:
        return error_envelope(ErrorCode.INVALID_SPEC, launch_config_err)
    spec_hash = _spec_hash_for_record(record, launch_config)
    binding = approval_binding_hash(
        strategy_id=strategy_id,
        target_stage="live",
        spec_hash=spec_hash,
    )

    if not approval_code.strip():
        # No lifecycle-state precondition here -- ADR-126 (PR #1363, merged
        # 2026-08-06) deliberately removed the PAPER/PAUSED gate that used to
        # live in this branch (and the mirror check below), accepting that an
        # already-LIVE/RETIRED strategy can be re-promoted. This lifecycle
        # refactor does not reintroduce it -- see ADR-126 and this task's own
        # ADR entry, which references ADR-126 as adjacent, not superseded.
        # Resolved only on this issue/deliver path -- its result is used
        # exclusively in the envelope built below, and it can raise
        # (ValueError/ModuleNotFoundError/OSError, see its docstring) if the
        # strategy class, engine identity, or closure hash cannot be
        # resolved. Narrowed to this branch so the approval-code-consumption
        # path (which actually launches a live engine) is never exposed to
        # that risk.
        provenance_note = _promote_provenance_warning(user_id, worldview_id, strategy_id, record)
        channels = resolve_channels(user_id)
        issued = issue_approval_code(
            user_id,
            strategy_id=strategy_id,
            target_stage="live",
            spec_hash=spec_hash,
        )
        approval_id = issued.code_hash[:16]
        record_pending_approval(
            user_id,
            approval_id=approval_id,
            code=issued.code,
            strategy_id=strategy_id,
            target_stage="live",
            display_name=str(record.get("display_name", strategy_id)),
            expires_at=issued.expires_at,
        )
        if channels_has_email(channels):
            deliver_email_code(
                user_id,
                code=issued.code,
                strategy_id=strategy_id,
                display_name=str(record.get("display_name", strategy_id)),
            )
        return _human_approval_required_envelope(
            strategy_id, channels, approval_id, issued.expires_at, provenance_note
        )

    # A code was supplied: the single-use consumption is now the sole gate before launch.
    rejection = consume_approval_code(user_id, approval_code, expected_binding_hash=binding)
    if rejection is not None:
        return error_envelope(
            ErrorCode.HUMAN_APPROVAL_REQUIRED,
            f"approval code rejected ({rejection.value}) — no promotion performed",
            blockers=(
                Blocker(
                    code=ErrorCode.HUMAN_APPROVAL_REQUIRED,
                    message=f"approval code {rejection.value}; request a fresh code",
                    resolve_with="promote_strategy",
                ),
            ),
        )

    deploy_id, err = _ensure_deploy_variant(
        user_id,
        worldview_id,
        strategy_id,
        record,
        "live",
        launch_config=launch_config,
        egress_geo=egress_geo,
    )
    if err is not None:
        return error_envelope(ErrorCode.INVALID_SPEC, err)
    # Human approval code was just consumed above — assert the real-money gate.
    started, launch_err = _launch_engine(deploy_id, "live", user_id, live_launch_approved=True)
    if launch_err is not None:
        return error_envelope(
            ErrorCode.WORKER_UNAVAILABLE,
            f"live launch failed: {launch_err}",
            blockers=(
                Blocker(
                    code=ErrorCode.WORKER_UNAVAILABLE,
                    message=launch_err,
                    resolve_with="get_strategy",
                ),
            ),
        )
    mark_strategy_live_approved(user_id, worldview_id, strategy_id)
    logger.info(
        "promote_strategy_live",
        extra={"user_id": user_id, "strategy_id": strategy_id, "deploy_id": deploy_id},
    )
    execution_identity = execution_identity_for_variant(
        user_id, worldview_id, strategy_id, deploy_id, "live", record
    )
    return ok_envelope(
        {
            "strategy_id": strategy_id,
            "deploy_id": deploy_id,
            "execution_identity": execution_identity,
            "engine": started,
            "lifecycle_state": StrategyLifecycleState.LIVE.value,
            "run_state": StrategyRunState.RUNNING.value,
        },
        state=StrategyLifecycleState.LIVE.value,
    )


def channels_has_email(channels: ChannelAvailability) -> bool:
    from rivus.strategy_approval_channels import ApprovalChannel

    return ApprovalChannel.EMAIL in channels.available


@_log_tool
def promote_strategy(
    strategy_id: str, to: str, approval_code: str = "", geo: str | None = None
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
    """
    user_id = _session_user_id().strip()
    if not user_id:
        return _auth_error()
    clean = strategy_id.strip()
    target = to.strip().lower()
    if not clean:
        return error_envelope(ErrorCode.INVALID_SPEC, "strategy_id is required")

    from flow_framework.v3.contracts.egress_geo import EgressGeo

    clean_geo: Optional[str] = None
    if geo is not None:
        try:
            clean_geo = EgressGeo(geo.strip().lower()).value
        except ValueError:
            return error_envelope(
                ErrorCode.INVALID_SPEC,
                f"geo must be one of {[g.value for g in EgressGeo]}",
            )
    if target == "paper":
        return _promote_paper(user_id, "", clean, {})
    if target not in _PROMOTE_TARGETS:
        return error_envelope(ErrorCode.INVALID_SPEC, f"to must be one of {list(_PROMOTE_TARGETS)}")

    worldview_id = _resolve_worldview(user_id, "")
    if not worldview_id:
        return _not_found(clean)
    try:
        record = get_strategy_record(user_id, worldview_id, clean)
    except StrategyNotFoundError:
        return _not_found(clean)

    return _promote_live(user_id, worldview_id, clean, record, approval_code, clean_geo)


# ---------------------------------------------------------------------------
# strategy_action
# ---------------------------------------------------------------------------


def _stop_engines_for_variants(user_id: str, worldview_id: str, strategy_id: str) -> bool:
    """Stop any running engines for the strategy's variants (real stop).

    Returns True iff every engine that still needed a stop attempt was confirmed
    stopped. Returns False if any such engine's trading-worker cancellation
    failed — callers must not proceed to flip lifecycle state as if the stop
    succeeded.

    Candidates come from ``server._engine_ids_needing_stop_for_strategies``,
    called with one ``StrategyRef(user_id, variant_id)`` per variant so every
    candidate is already scoped to ``user_id`` at the resolver — a colliding
    variant/strategy id another tenant owns is never a candidate (ADR-152).
    The resolver also excludes only the engines the durable job store
    positively confirms are dead (see its safety contract). A long-dead
    historical engine therefore no longer receives a redundant cancel call
    whose transient failure would flip ``all_stopped`` to False and block the
    pause/stop/retire/demote transition. Every variant id is resolved in ONE
    call so the durable confirmation is paid once for the whole strategy
    rather than once per variant.
    """
    import rivus.server as server

    variant_ids = {
        str(v.get("variant_id"))
        for v in list_variants(user_id, worldview_id, strategy_id=strategy_id)
        if v.get("variant_id")
    }
    variant_ids.add(strategy_id)
    refs = (StrategyRef(user_id, variant_id) for variant_id in sorted(variant_ids))
    all_stopped = True
    for engine_id in server._engine_ids_needing_stop_for_strategies(refs):
        engine = engine_registry.get_engine_record(engine_id)
        if engine is None:
            # Concurrently popped between the resolver call above and here —
            # not an ownership question, the resolver already scoped this id.
            continue
        if not server._stop_engine_for_user(engine_id, user_id):
            all_stopped = False
    return all_stopped


def _live_variant_open_positions(user_id: str, strategy_id: str) -> Optional[int]:
    """Return open-position count for the strategy's live engine, or None if not found.

    Reads the LIVE-mode engine state (``read_live_engine_state``, mode
    ``"live"``) so the ``demote`` flatness check reflects the live engine's real
    open positions — the emergency live→paper demote safety valve gates on this.
    """
    live_state = read_live_engine_state(strategy_id, user_id)
    if live_state is None:
        return None
    return live_state.open_positions


def _run_state_for_strategy(
    user_id: str,
    worldview_id: str,
    strategy_id: str,
    state: StrategyLifecycleState,
    variants: list[dict[str, Any]],
) -> StrategyRunState:
    """Single-strategy run-state evidence for ``strategy_action``'s dispatcher.

    Computed once and threaded into every handler (mirroring how ``state`` is
    already computed once and threaded), so ``resume``'s gate and every
    handler's response can consult the same run-state without re-deriving it.
    """
    from rivus.routes.backtests import _collect_visible_backtest_entries

    entries = _collect_visible_backtest_entries(user_id)
    has_active_backtest = _strategy_has_active_backtest(strategy_id, entries)
    runtime_projection = _compute_runtime_projection(
        user_id, worldview_id, strategy_id, build_engine_id_set(strategy_id, variants)
    )
    return derive_run_state(
        state, runtime_projection=runtime_projection, has_active_backtest=has_active_backtest
    )


@_log_tool
def strategy_action(strategy_id: str, action: str) -> str:
    """Apply a lifecycle action: pause / resume / stop / retire / demote."""
    user_id = _session_user_id().strip()
    if not user_id:
        return _auth_error()
    clean = strategy_id.strip()
    act = action.strip().lower()
    if not clean:
        return error_envelope(ErrorCode.INVALID_SPEC, "strategy_id is required")
    if act not in _STRATEGY_ACTIONS:
        return error_envelope(
            ErrorCode.INVALID_SPEC, f"action must be one of {list(_STRATEGY_ACTIONS)}"
        )

    worldview_id = _resolve_worldview(user_id, "")
    if not worldview_id:
        return _not_found(clean)
    try:
        record = get_strategy_record(user_id, worldview_id, clean)
    except StrategyNotFoundError:
        return _not_found(clean)

    # Real variants, not [] -- see the identical note in _promote_live (AC16);
    # every read/gate-facing caller of derive_lifecycle_state must forward them.
    variants = list_variants(user_id, worldview_id, strategy_id=clean)
    state = derive_lifecycle_state(record, variants)

    if act == "pause":
        # Not computed here -- _action_pause derives its OWN run_state after
        # it stops engines (a post-transition read), so a pre-transition
        # dispatcher-level call would be thrown away unused.
        return _action_pause(user_id, worldview_id, clean, state, variants)
    if act == "resume":
        # Consulted for resume's own not-RUNNING/not-RECOVERING gate --
        # computed here (pre-transition, before any launch) rather than
        # inside the handler, same rationale `state` already follows.
        run_state = _run_state_for_strategy(user_id, worldview_id, clean, state, variants)
        return _action_resume(user_id, worldview_id, clean, record, state, run_state)
    if act == "stop":
        return _action_stop(user_id, worldview_id, clean, state)
    if act == "retire":
        # Consulted for the already-RETIRED early-return report (no transition
        # happens on that path, so there is no fresher value to compute).
        run_state = _run_state_for_strategy(user_id, worldview_id, clean, state, variants)
        return _action_retire(user_id, worldview_id, clean, state, run_state)
    return _action_demote(user_id, worldview_id, clean, record, state)


def _invalid_transition(strategy_id: str, action: str, state: StrategyLifecycleState) -> str:
    return error_envelope(
        ErrorCode.INVALID_SPEC,
        f"{action!r} is not a valid transition from {state.value} for {strategy_id!r}",
    )


def _ok_action(
    strategy_id: str,
    state: StrategyLifecycleState,
    run_state: StrategyRunState,
    action: str,
) -> str:
    return ok_envelope(
        {
            "strategy_id": strategy_id,
            "lifecycle_state": state.value,
            "run_state": run_state.value,
            "action": action,
        },
        state=state.value,
    )


def _action_pause(
    user_id: str,
    worldview_id: str,
    strategy_id: str,
    state: StrategyLifecycleState,
    variants: list[dict[str, Any]],
) -> str:
    if state not in (StrategyLifecycleState.PAPER, StrategyLifecycleState.LIVE):
        return _invalid_transition(strategy_id, "pause", state)
    if not _stop_engines_for_variants(user_id, worldview_id, strategy_id):
        return error_envelope(
            ErrorCode.WORKER_UNAVAILABLE,
            f"failed to stop the running trading-worker engine for {strategy_id!r}; "
            "lifecycle state was not changed",
            blockers=(
                Blocker(
                    code=ErrorCode.WORKER_UNAVAILABLE,
                    message="trading worker engine cancellation failed; retry the action",
                    resolve_with="strategy_action",
                ),
            ),
        )
    # Stage is unchanged -- PAUSED no longer exists in the 4-state model. Only
    # the engines stop (above). Report the ACTUAL post-stop run_state rather
    # than assuming STOPPED: _stop_engines_for_variants skips engines the
    # durable store already confirms terminal, so when no engine needed
    # stopping this strategy can legitimately derive RECOVERING (terminal
    # status is watchdog-resumable, e.g. "interrupted") or NEEDS_ATTENTION (a
    # terminal-status engine with stale desired_state="running" that the
    # watchdog will never take over, e.g. "failed" -- a real, documented
    # combination, see rivus.engine_desired_state) rather than STOPPED. No
    # set_lifecycle_state call here.
    post_run_state = _run_state_for_strategy(user_id, worldview_id, strategy_id, state, variants)
    return _ok_action(strategy_id, state, post_run_state, "pause")


def _resume_live_reapproval_required_envelope(strategy_id: str) -> str:
    """HUMAN_APPROVAL_REQUIRED envelope for a resume whose live approval lapsed.

    Same error code / blocker shape ``_promote_live`` returns for the sibling
    "no valid live approval" conditions (the no-code and rejected-code
    branches above) — reused, not reinvented, so every live-approval failure
    across this file reports through one recognizable shape.
    """
    return error_envelope(
        ErrorCode.HUMAN_APPROVAL_REQUIRED,
        f"resume of {strategy_id!r} blocked: live approval is no longer valid "
        "(a resubmission revokes prior real-money approval) — no engine was "
        'launched; re-run promote_strategy(strategy_id, to="live") to reapprove',
        blockers=(
            Blocker(
                code=ErrorCode.HUMAN_APPROVAL_REQUIRED,
                message=(
                    "live approval is version-scoped and was cleared by a later "
                    "resubmission; obtain a fresh approval code via promote_strategy"
                ),
                resolve_with="promote_strategy",
            ),
        ),
    )


def _action_resume(
    user_id: str,
    worldview_id: str,
    strategy_id: str,
    record: dict[str, Any],
    state: StrategyLifecycleState,
    run_state: StrategyRunState,
) -> str:
    # Under the 4-state model there is no PAUSED stage to gate on -- resume
    # requires a PAPER/LIVE stage strategy that is not currently RUNNING (would
    # double-launch) and not RECOVERING (the ADR-115 watchdog already owns that
    # restart -- resume must not race a takeover the watchdog will actually
    # attempt). This is the run-state consultation ARCH_GUIDANCE item 10
    # requires for this handler.
    #
    # STOPPED (an operator-paused engine with durable evidence), IDLE (no
    # engine evidence found at all -- e.g. a launch path whose durable
    # job-store row never materialized, or evidence has aged out), and
    # NEEDS_ATTENTION (a terminal status the watchdog will never resume --
    # "failed"/"cancelled"/"completed" -- with stale desired_state="running")
    # are all accepted: none of them is RUNNING/RECOVERING, so relaunching is
    # safe, and NEEDS_ATTENTION otherwise has no other path back to running --
    # the watchdog will never take it over.
    if state not in (StrategyLifecycleState.PAPER, StrategyLifecycleState.LIVE):
        return _invalid_transition(strategy_id, "resume", state)
    if run_state not in (
        StrategyRunState.STOPPED,
        StrategyRunState.IDLE,
        StrategyRunState.NEEDS_ATTENTION,
    ):
        return _invalid_transition(strategy_id, "resume", state)
    # Resume to the strategy's first-class deploy stage, with a legacy fallback
    # for engines that predate the strategy-version migration.
    deploy_mode = record.get("deploy_mode")
    target_stage = deploy_mode if deploy_mode in ("live", "paper") else None
    if target_stage is None:
        variants = list_variants(user_id, worldview_id, strategy_id=strategy_id)
        target_stage = _resume_stage(variants)
    if target_stage is None:
        return _invalid_transition(strategy_id, "resume", state)
    deploy_id = strategy_id
    # Real-money gate: `state` deriving LIVE here does NOT by itself mean live
    # approval is still valid. `upsert_strategy` strips `lifecycle_state` /
    # `deploy_mode` / the live-approved-version marker on every resubmit
    # (real-money-safety by design), but `derive_lifecycle_state`'s rule-4
    # fallback re-derives LIVE from the strategy's still-live, un-archived
    # deploy variant regardless — that variant row is untouched by a resubmit.
    # So a resubmit-then-resume must NOT inherit the prior approval just
    # because the stage still reads LIVE; `strategy_is_live_approved` is the
    # single source of truth for "is this version actually approved" (see its
    # SECURITY INVARIANT docstring), and only its answer may set
    # `live_launch_approved` — never a bare `target_stage == "live"` check.
    if target_stage == "live" and not strategy_is_live_approved(
        user_id, worldview_id, strategy_id, record
    ):
        return _resume_live_reapproval_required_envelope(strategy_id)
    started, launch_err = _launch_engine(
        deploy_id, target_stage, user_id, live_launch_approved=(target_stage == "live")
    )
    if launch_err is not None:
        return error_envelope(
            ErrorCode.WORKER_UNAVAILABLE,
            f"resume launch failed: {launch_err}",
            blockers=(
                Blocker(
                    code=ErrorCode.WORKER_UNAVAILABLE,
                    message=launch_err,
                    resolve_with="get_strategy",
                ),
            ),
        )
    resumed_state = (
        StrategyLifecycleState.LIVE if target_stage == "live" else StrategyLifecycleState.PAPER
    )
    # Stage never actually changed (it was already PAPER/LIVE) -- same-value
    # rewrite, kept for the "explicit field always wins" stamping convention
    # every other promotion/action call site in this file relies on.
    set_lifecycle_state(user_id, worldview_id, strategy_id, resumed_state.value)
    return _ok_action(strategy_id, resumed_state, StrategyRunState.RUNNING, "resume")


def _resume_stage(variants: list[dict[str, Any]]) -> Optional[str]:
    """Newest non-archived paper/live variant's mode, or ``None``.

    Reuses ``rivus.strategy_lifecycle.newest_deploy_variant`` -- the same
    "newest deploy variant" tie-break ``derive_lifecycle_state`` uses -- so
    this handler's resume target can never disagree with the dispatcher's own
    derived ``state`` on a same-timestamp tie (previously an independent sort
    with no archived filter).
    """
    variant = newest_deploy_variant(variants)
    if variant is None:
        return None
    return str(variant["lifecycle_mode"])


def _action_stop(
    user_id: str, worldview_id: str, strategy_id: str, state: StrategyLifecycleState
) -> str:
    # D3: "stop" already targets RETIRED, same outcome as "retire" -- pre-existing
    # behavior, unaffected by the state collapse. PAUSED dropped from the gate
    # set (no longer exists); a currently-stopped PAPER/LIVE strategy is still
    # stage PAPER/LIVE, so it remains reachable here without it.
    if state not in (StrategyLifecycleState.PAPER, StrategyLifecycleState.LIVE):
        return _invalid_transition(strategy_id, "stop", state)
    if not _stop_engines_for_variants(user_id, worldview_id, strategy_id):
        return error_envelope(
            ErrorCode.WORKER_UNAVAILABLE,
            f"failed to stop the running trading-worker engine for {strategy_id!r}; "
            "lifecycle state was not changed",
            blockers=(
                Blocker(
                    code=ErrorCode.WORKER_UNAVAILABLE,
                    message="trading worker engine cancellation failed; retry the action",
                    resolve_with="strategy_action",
                ),
            ),
        )
    set_lifecycle_state(user_id, worldview_id, strategy_id, StrategyLifecycleState.RETIRED.value)
    return _ok_action(strategy_id, StrategyLifecycleState.RETIRED, StrategyRunState.STOPPED, "stop")


def _action_retire(
    user_id: str,
    worldview_id: str,
    strategy_id: str,
    state: StrategyLifecycleState,
    run_state: StrategyRunState,
) -> str:
    if state == StrategyLifecycleState.RETIRED:
        # Already retired -- report the dispatcher-computed evidence rather
        # than assuming STOPPED, since no transition happens on this path.
        return _ok_action(strategy_id, StrategyLifecycleState.RETIRED, run_state, "retire")
    if not _stop_engines_for_variants(user_id, worldview_id, strategy_id):
        return error_envelope(
            ErrorCode.WORKER_UNAVAILABLE,
            f"failed to stop the running trading-worker engine for {strategy_id!r}; "
            "lifecycle state was not changed",
            blockers=(
                Blocker(
                    code=ErrorCode.WORKER_UNAVAILABLE,
                    message="trading worker engine cancellation failed; retry the action",
                    resolve_with="strategy_action",
                ),
            ),
        )
    archive_strategy(user_id, worldview_id, strategy_id)
    return _ok_action(
        strategy_id, StrategyLifecycleState.RETIRED, StrategyRunState.STOPPED, "retire"
    )


def _action_demote(
    user_id: str,
    worldview_id: str,
    strategy_id: str,
    record: dict[str, Any],
    state: StrategyLifecycleState,
) -> str:
    if state != StrategyLifecycleState.LIVE:
        return _invalid_transition(strategy_id, "demote", state)

    open_positions = _live_variant_open_positions(user_id, strategy_id)
    if open_positions is None:
        # No live engine state to confirm flatness — do not roll back blind.
        return error_envelope(
            ErrorCode.POSITIONS_NOT_FLAT,
            f"cannot confirm {strategy_id!r} live positions are flat (no engine state)",
            blockers=(
                Blocker(
                    code=ErrorCode.POSITIONS_NOT_FLAT,
                    message="live engine state unavailable; wait for it to report flat positions",
                    resolve_with="strategy_action",
                ),
            ),
        )
    if open_positions > 0:
        return error_envelope(
            ErrorCode.POSITIONS_NOT_FLAT,
            f"{strategy_id!r} has {open_positions} open live position(s) — demote waits for flat",
            blockers=(
                Blocker(
                    code=ErrorCode.POSITIONS_NOT_FLAT,
                    message=f"{open_positions} open position(s); retry demote once flat",
                    resolve_with="strategy_action",
                ),
            ),
        )

    if not _stop_engines_for_variants(user_id, worldview_id, strategy_id):
        return error_envelope(
            ErrorCode.WORKER_UNAVAILABLE,
            f"failed to stop the running trading-worker engine for {strategy_id!r}; "
            "lifecycle state was not changed",
            blockers=(
                Blocker(
                    code=ErrorCode.WORKER_UNAVAILABLE,
                    message="trading worker engine cancellation failed; retry the action",
                    resolve_with="strategy_action",
                ),
            ),
        )
    deploy_id, err = _ensure_deploy_variant(user_id, worldview_id, strategy_id, record, "paper")
    if err is not None:
        return error_envelope(ErrorCode.INVALID_SPEC, err)
    started, launch_err = _launch_engine(deploy_id, "paper", user_id)
    if launch_err is not None:
        return error_envelope(
            ErrorCode.WORKER_UNAVAILABLE,
            f"demote paper relaunch failed: {launch_err}",
            blockers=(
                Blocker(
                    code=ErrorCode.WORKER_UNAVAILABLE,
                    message=launch_err,
                    resolve_with="get_strategy",
                ),
            ),
        )
    set_lifecycle_state(user_id, worldview_id, strategy_id, StrategyLifecycleState.PAPER.value)
    execution_identity = execution_identity_for_variant(
        user_id, worldview_id, strategy_id, deploy_id, "paper", record
    )
    return ok_envelope(
        {
            "strategy_id": strategy_id,
            "deploy_id": deploy_id,
            "execution_identity": execution_identity,
            "engine": started,
            "lifecycle_state": StrategyLifecycleState.PAPER.value,
            "run_state": StrategyRunState.RUNNING.value,
            "action": "demote",
        },
        state=StrategyLifecycleState.PAPER.value,
    )
