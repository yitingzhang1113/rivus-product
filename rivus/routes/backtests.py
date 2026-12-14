"""Backtest routes for the Rivus server.

Endpoint paths: ``/backtests*``, ``/api/backtests*``.

Handlers reference server-level singletons, helpers, and Pydantic models via
the ``rivus.server`` module object (``_server``) at call time. This avoids an
import cycle and preserves ``monkeypatch.setattr(rivus.server, "X", ...)``.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response

import rivus.server as _server
from rivus.backtest_batching import (
    backtest_batch_parent_child_ids,
    backtest_batch_parent_window_plan,
)
from rivus.engine_launch import build_engine_config, launch_engine_job
from rivus.mcp.contracts import BATCH_PARENT_OWNED_FIELDS, RUNTIME_IDENTITY_FIELDS
from rivus.research_period import resolve_research_period
from rivus.research_period_request import (
    RequestedResearchWindow,
    ResearchLaunch,
    ResearchPhase,
    ResearchWindowRequestError,
    validate_requested_research_window,
)
from rivus.routes._envelope import unwrap_tool_envelope

logger = _server.logger.getChild("routes.backtests")
router = APIRouter()


def _resolve_caller_user_id(
    session_id: Optional[str],
    rivus_token: Optional[str],
) -> Optional[str]:
    return _server._resolve_caller_user_id(session_id, rivus_token)


def _require_caller_user_id(
    session_id: Optional[str],
    rivus_token: Optional[str],
) -> str:
    user_id = _resolve_caller_user_id(session_id, rivus_token)
    if not user_id:
        raise HTTPException(status_code=401, detail="Authentication required")
    return user_id


def _universe_asof_for_backtest(universe: object, start_date: object) -> list:
    """Filter a backtest universe to instruments tradeable at ``start_date``.

    Routes the resolved universe through the catalog's survivorship-safe
    resolver keyed at the backtest start, so a backtest never runs over the
    current survivor list. A delisted or not-yet-listed instrument is dropped;
    a missing equity listing date fails loud (HTTP 422) rather than silently
    running survivorship-biased. An empty universe (prediction-market backtest)
    is returned unchanged — it carries no listing truth.
    """
    if not isinstance(universe, list) or not universe:
        return universe if isinstance(universe, list) else []
    if not isinstance(start_date, str) or not start_date:
        raise HTTPException(
            status_code=422,
            detail="start_date is required to resolve a survivorship-safe backtest universe",
        )
    import datetime as _dt

    from rivus.catalog.api import resolve_universe_asof
    from rivus_core.catalog.universe_asof import MissingListingDateError

    try:
        as_of = _dt.date.fromisoformat(start_date)
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail=f"start_date must be an ISO date: {exc}"
        ) from exc
    try:
        return resolve_universe_asof([str(i) for i in universe], as_of)
    except MissingListingDateError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(
            status_code=422, detail=f"backtest universe instrument not in the catalog: {exc}"
        ) from exc


def _resolve_backtest_worldview_id(caller_user_id: str, requested: object) -> Optional[str]:
    if isinstance(requested, str) and requested.strip():
        return requested.strip()
    from rivus.strategy_registry_service import get_active_worldview_id

    return get_active_worldview_id(_server._get_user_store(caller_user_id))


def _mark_registry_backtest_started(
    caller_user_id: str,
    worldview_id: Optional[str],
    strategy_id: str,
) -> bool:
    """Confirm the owning strategy record exists; report whether it does.

    Under the 4-state model this no longer flips any lifecycle_state (there is
    no persisted "backtest in flight" state -- see
    ``rivus.strategy_lifecycle.derive_run_state``'s BACKTEST branch). Returns
    ``True`` only when a real, non-archived registry record was found. The
    caller uses that to decide whether to capture the ``(strategy_id,
    worldview_id)`` attribution on the job record (AC4) — the owning strategy
    is known exactly here, so this is the single dispatch-time point where the
    backtest job's registry target can be captured unambiguously.
    """
    if not worldview_id:
        return False
    from rivus.strategy_registry_service import (
        StrategyNotFoundError,
        verify_strategy_backtest_dispatchable,
    )

    try:
        verify_strategy_backtest_dispatchable(caller_user_id, worldview_id, strategy_id)
    except StrategyNotFoundError:
        logger.debug(
            "backtest_registry_start_skipped",
            extra={
                "user_id": caller_user_id,
                "worldview_id": worldview_id,
                "strategy_id": strategy_id,
            },
        )
        return False
    return True


def _ensure_backtest_strategy_dispatchable(
    caller_user_id: str,
    worldview_id: Optional[str],
    strategy_id: str,
    variant_id: Optional[str],
) -> None:
    """Seed built-ins and reject unknown strategy ids before enqueueing work."""
    if not worldview_id:
        return

    from rivus.strategy_registry_service import (
        StrategyRegistryError,
        ensure_system_strategy_registered,
        resolve_for_session,
    )

    if variant_id:
        try:
            runtime = resolve_for_session(
                caller_user_id,
                strategy_id,
                worldview_id=worldview_id,
                variant_id=variant_id,
            )
        except StrategyRegistryError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    else:
        try:
            ensure_system_strategy_registered(
                caller_user_id,
                strategy_id,
                worldview_id=worldview_id,
            )
            runtime = resolve_for_session(
                caller_user_id,
                strategy_id,
                worldview_id=worldview_id,
            )
        except StrategyRegistryError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    if runtime is None:
        raise HTTPException(
            status_code=422,
            detail=f"Strategy {strategy_id!r} not found in worldview catalog",
        )


def _require_backtest_read(job_id: str, caller_user_id: str) -> Dict[str, Any]:
    store = _server._get_backtest_job_store()
    load_backtest_batch = getattr(store, "load_backtest_batch", None)
    parent = load_backtest_batch(job_id, caller_user_id) if callable(load_backtest_batch) else None
    if parent is not None:
        return parent
    job = _server._lookup_backtest_job(job_id, caller_user_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Backtest job not found")
    if not _server._ownership_check_read(caller_user_id, job.get("user_id")):
        raise HTTPException(status_code=404, detail="Backtest job not found")
    return job


def _legacy_backtest_row(job: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "job_id": job.get("job_id", ""),
        "strategy_id": job.get("strategy_id", "unknown"),
        "status": job.get("status"),
        "start_date": job.get("start_date"),
        "end_date": job.get("end_date"),
        "created_at": job.get("created_at"),
        "result": job.get("result"),
    }


def _backtest_status_counts(entries: list[Dict[str, Any]]) -> Dict[str, int]:
    by_status = {"completed": 0, "running": 0, "failed": 0, "queued": 0, "interrupted": 0}
    for entry in entries:
        status = entry.get("status")
        if status in by_status:
            by_status[status] += 1
    return by_status


def _parse_created_at(created_at_value: object) -> Optional[datetime]:
    """Parse a timestamp for backtest created_at filtering."""
    if not isinstance(created_at_value, str):
        return None
    normalized = created_at_value.strip()
    if not normalized:
        return None
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _collect_visible_backtest_entries(
    caller_user_id: Optional[str],
) -> list[Dict[str, Any]]:
    entries = []
    for job in _server._collect_backtest_jobs(caller_user_id).values():
        if not _server._ownership_check_read(caller_user_id, job.get("user_id")):
            continue
        if job.get("status") is None:
            continue
        if job.get("parent_batch_id"):
            continue
        entries.append(_server._build_backtest_entry(job))
    if caller_user_id:
        store = _server._get_backtest_job_store()
        list_batches = getattr(store, "list_backtest_batches_for_list", None)
        if list_batches is None:
            list_batches = getattr(store, "list_backtest_batches", None)
        for parent in list_batches(caller_user_id) if callable(list_batches) else []:
            shaped = dict(parent)
            shaped.setdefault("job_id", parent.get("batch_id"))
            shaped["config_overrides"] = (parent.get("normalized_config") or {}).get(
                "overrides", {}
            )
            entries.append(_server._build_backtest_entry(shaped))
    entries.sort(key=lambda e: e["created_at"] or "", reverse=True)
    return entries


def _filter_backtest_entries(
    entries: list[Dict[str, Any]],
    *,
    source: Optional[str],
    strategy_id: Optional[str],
    batch_id: Optional[str] = None,
    created_since: Optional[datetime] = None,
    created_before: Optional[datetime] = None,
    limit: Optional[int] = None,
    offset: int = 0,
) -> list[Dict[str, Any]]:
    filtered = list(entries)
    if source is not None:
        if source == "strategy_tuning":
            filtered = [e for e in filtered if e.get("source") in ("strategy_tuning", None)]
        else:
            filtered = [e for e in filtered if e.get("source") == source]
    if strategy_id is not None:
        filtered = [e for e in filtered if e.get("strategy_id") == strategy_id]
    if batch_id is not None:
        filtered = [e for e in filtered if e.get("batch_id") == batch_id]
    if created_since is not None or created_before is not None:
        by_time = []
        for entry in filtered:
            entry_created = _parse_created_at(entry.get("created_at"))
            if entry_created is None:
                continue
            if created_since is not None and entry_created < created_since:
                continue
            if created_before is not None and entry_created > created_before:
                continue
            by_time.append(entry)
        filtered = by_time
    if offset:
        filtered = filtered[offset:]
    if limit is not None:
        filtered = filtered[:limit]
    return filtered


def _backtest_entries_envelope(entries: list[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "backtests": entries,
        "count": len(entries),
        "by_status": _backtest_status_counts(entries),
    }


def _build_backtest_metadata_updates(
    *,
    source: str,
    strategy: str,
    universe: Any,
    caller_user_id: str,
    worldview_id: Optional[str] = None,
    variant_id: Optional[str] = None,
) -> Dict[str, Any]:
    updates: Dict[str, Any] = {
        "user_id": caller_user_id,
        "source": source,
        "strategy_family": strategy,
        "universe": list(universe) if isinstance(universe, list) else [universe],
    }
    if variant_id:
        updates["strategy_id"] = variant_id
        updates["variant_id"] = variant_id
    if source == "strategy_tuning":
        all_templates = list(_server._scan_user_strategies(caller_user_id))
        if worldview_id:
            try:
                all_templates.extend(
                    _server._catalog_deploy_templates(caller_user_id, worldview_id)
                )
            except HTTPException as exc:
                # Best-effort display enrichment: a 4xx registry error for the
                # caller's worldview must not fail the backtest submit; infra
                # 5xx still surfaces.
                if exc.status_code >= 500:
                    raise
                logger.warning(
                    "catalog_deploy_templates_skipped",
                    extra={"wv_id": worldview_id, "status_code": exc.status_code},
                )
        tmpl = next((t for t in all_templates if t["strategy_id"] == strategy), None)
        if tmpl is None and variant_id:
            tmpl = next((t for t in all_templates if t["strategy_id"] == variant_id), None)
        if tmpl is None and variant_id:
            tmpl = _server._resolve_catalog_variant_template(
                variant_id,
                caller_user_id,
                "research",
            )
        if tmpl:
            updates["strategy_display_name"] = tmpl["display_name"]
            # Path(None) raises TypeError; strategy_catalog: sentinels must
            # resolve to the variant id, not the raw sentinel string.
            config_path = str(tmpl.get("config_path") or "")
            if config_path.startswith("strategy_catalog:"):
                updates["config_name"] = config_path.split(":", 1)[1]
            elif config_path:
                updates["config_name"] = Path(config_path).name
    return updates


# Non-``V3Config`` stateful-batch routing keys (ADR-103) that a client must
# never supply. The ``V3Config`` batch fields themselves are stripped via the
# shared ``BATCH_PARENT_OWNED_FIELDS`` (checkpoint identity/paths/window bounds);
# these three are batch routing keys that never reach ``KNOWN_CONFIG_FIELDS``.
_CLIENT_BACKTEST_BATCH_ROUTING_FIELDS: frozenset[str] = frozenset(
    {
        "backtest_prior_checkpoint_ref",
        "parent_batch_id",
        "batch_child_index",
    }
)

# Parent-injected fields a caller must never set via ``config_overrides`` — the
# batch coordinator injects them when it dispatches a child job, and letting a
# client supply them could hijack another job's checkpoint identity/paths.
_CLIENT_STRIPPED_OVERRIDE_FIELDS: frozenset[str] = (
    RUNTIME_IDENTITY_FIELDS | BATCH_PARENT_OWNED_FIELDS | _CLIENT_BACKTEST_BATCH_ROUTING_FIELDS
)


def _sanitize_client_config_overrides(overrides: Dict[str, Any]) -> Dict[str, Any]:
    """Drop runtime implementation identity fields from caller-supplied config.

    Strategy implementation metadata must come from the authenticated user's
    worldview catalog. Letting clients submit these fields directly would allow
    one user to point a job at another user's package/source artifact. The
    parent-injected stateful-batch child fields are stripped for the same
    reason — they are set by the batch coordinator, never by a caller.
    """
    return {
        key: value
        for key, value in overrides.items()
        if key not in _CLIENT_STRIPPED_OVERRIDE_FIELDS
    }


# ---------------------------------------------------------------------------
# GET /backtests — legacy listing
# ---------------------------------------------------------------------------


@router.get("/backtests")
async def list_backtests(
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    entries = _collect_visible_backtest_entries(caller_user_id)
    return [_legacy_backtest_row(entry) for entry in entries]


# ---------------------------------------------------------------------------
# POST /backtests — run a backtest directly from the UI (not via MCP)
# ---------------------------------------------------------------------------


@router.post("/backtests")
async def run_backtest_direct(
    body: dict,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Run a backtest directly from the UI (not via MCP).

    The caller MAY include a ``source`` field to tag which Research tab
    launched the job.  Recognised values: ``"alpha_mining"`` (launched
    from the Alpha Mining tab) and ``"strategy_tuning"`` (launched from
    the Strategy Tuning tab).  Jobs without a source tag default to
    ``"alpha_mining"`` for backwards-compatibility with any callers that
    do not yet send the field.

    Auth is optional: when an ``X-Rivus-Token`` is present the
    ``strategy_tuning`` job card is enriched with metadata from the
    caller's strategies dir; without a token the tuning enrichment is
    skipped (non-UI callers — e.g. CLI scripts — do not always carry a
    JWT).
    """
    strategy = body.get("strategy_name")
    if not strategy:
        raise HTTPException(status_code=422, detail="strategy_name required")
    universe = body.get("universe") or []
    config_body = body.get("config") if isinstance(body.get("config"), dict) else {}
    extra_overrides = body.get("config_overrides") or {}
    if not extra_overrides and config_body:
        extra_overrides = {
            k: config_body[k]
            for k in (
                "worldview_id",
                "variant_id",
                "exchange",
                "prediction_universes",
                "reference_instruments",
                "bar_frequencies",
                "primary_frequency",
                "fees_bps",
                "fees_maker_bps",
                "slippage_bps",
                "max_historical_bars",
                "limit_order_ttl_bars",
                "strategy_variant_id",
                "strategy_params",
                "streaming",
            )
            if k in config_body
        }
    extra_overrides = _sanitize_client_config_overrides(dict(extra_overrides))
    variant_id = body.get("strategy_id") or extra_overrides.get("variant_id")
    if variant_id and variant_id != strategy:
        extra_overrides.setdefault("variant_id", variant_id)
    if (
        not universe
        and not (extra_overrides.get("prediction_universes") or [])
        and not extra_overrides.get("variant_id")
    ):
        raise HTTPException(
            status_code=422,
            detail=("universe required (or prediction_universes/variant_id in config_overrides)"),
        )
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    resolved_worldview_id = _resolve_backtest_worldview_id(
        caller_user_id, extra_overrides.get("worldview_id")
    )
    if resolved_worldview_id:
        extra_overrides["worldview_id"] = resolved_worldview_id

    # Read once and reuse for the period preset, the ADR-099 explicit-date gate
    # and the data-contract preflight below — three checks of one declaration
    # must not see three reads of a record that can change between them.
    _worldview_detail = (
        _server._load_worldview_detail(resolved_worldview_id, user_id=caller_user_id)
        if resolved_worldview_id
        else None
    )

    start_date: Optional[str]
    end_date: Optional[str]
    period_raw = body.get("period")
    if period_raw is not None:
        if "start_date" in body or "end_date" in body:
            raise HTTPException(
                status_code=422,
                detail="period=is|oos cannot be combined with start_date/end_date",
            )
        if not resolved_worldview_id:
            raise HTTPException(
                status_code=422,
                detail="period=is|oos requires a resolved worldview_id",
            )
        from rivus.backtest_period import resolve_worldview_backtest_period

        if _worldview_detail is None:
            raise HTTPException(
                status_code=422,
                detail=f"worldview_id={resolved_worldview_id!r} not found",
            )
        try:
            resolved_period = resolve_worldview_backtest_period(_worldview_detail, period_raw)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        start_date = resolved_period.start_date
        end_date = resolved_period.end_date
    else:
        # ADR-099 Rule 5: no magic dates. The former "2021-01-01"/"2024-12-31"
        # defaults meant a dateless request silently backtested a window nobody
        # chose. Rule 2(a) then requires the explicit window to be authorized by
        # the worldview, so an explicit-date backtest needs a resolvable one.
        start_date = body.get("start_date")
        end_date = body.get("end_date")
        if _worldview_detail is None:
            raise HTTPException(
                status_code=422,
                detail=(
                    "a backtest window must come from a worldview: pass period='is'|'oos', "
                    "or pass start_date/end_date together with a resolvable worldview_id "
                    f"(worldview_id={resolved_worldview_id!r} did not resolve)"
                ),
            )
        try:
            _declared = resolve_research_period(_worldview_detail)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        try:
            validate_requested_research_window(
                _declared,
                RequestedResearchWindow(
                    launch=ResearchLaunch.BACKTEST,
                    phase=ResearchPhase.UNNAMED,
                    start=start_date,
                    end=end_date,
                    required=True,
                    end_is_exclusive=True,
                ),
            )
        except ResearchWindowRequestError as exc:
            raise HTTPException(status_code=422, detail=exc.detail) from exc
    # Both branches guarantee a non-None window by this point: the period path
    # resolves one from resolve_worldview_backtest_period (never None), and
    # required=True above already raised (as a 422) if the explicit-date path's
    # start_date/end_date were missing. These asserts document that invariant
    # for mypy, which can't see it through the exception-raising call above.
    assert start_date is not None
    assert end_date is not None
    # Survivorship-safe backtest universe: filter to instruments listed and
    # tradeable at the backtest start (whether the universe came from the
    # worldview via _resolve_worldview_data_contract or from explicit config).
    # Prediction-market universes carry no listing truth and are left untouched.
    universe = _universe_asof_for_backtest(universe, start_date)
    initial_capital = body.get("initial_capital")
    if initial_capital is None:
        raise HTTPException(status_code=422, detail="initial_capital required")
    if resolved_worldview_id:
        # Data-contract preflight: reject the backtest at submission with the full
        # set of BLOCKING worldview data-contract violations rather than surfacing
        # them one at a time inside the engine. bar_root is omitted (bars are
        # prewarmed by the DataManager during the job), so the coverage check is
        # skipped here. Reject only on ERROR-severity findings — WARNING-severity
        # ones (e.g. a missing fee the launcher defaults) are advisory, keeping the
        # gate no stricter than the launcher it guards.
        if _worldview_detail is not None:
            from rivus.worldview_contract import validate_worldview_contract

            _report = validate_worldview_contract(_worldview_detail)
            if _report.has_errors:
                raise HTTPException(status_code=422, detail=_report.render(errors_only=True))
    from rivus.backtest_memory_profile import resolve, set_preference

    requested_memory_profile = body.get("memory_profile")
    if requested_memory_profile is not None and not resolved_worldview_id:
        raise HTTPException(status_code=422, detail="memory_profile requires a resolved worldview")
    store = _server._get_user_store(caller_user_id)
    try:
        if requested_memory_profile is not None:
            memory_profile = set_preference(store, resolved_worldview_id, requested_memory_profile)
        elif resolved_worldview_id:
            memory_profile = resolve(store, resolved_worldview_id)
        else:
            memory_profile = "standard"
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    source = body.get("source") or "alpha_mining"
    # Instruments and reference_instruments stay CANONICAL on the wire. Canonical
    # -> prefixed fetch-id resolution, plus exchange derivation, happens exactly
    # once inside the worker's config builder (``_finalize_fetch_instruments_and_
    # exchange``), after every config source — client overrides, the variant's
    # registry ``config_params``, and worldview params — has converged. Resolving
    # here would only cover the client-override subset and be re-merged over by the
    # variant config_params inside the worker (the rolling_btc crash).
    overrides = {"instruments": universe, **extra_overrides}
    batch_kwargs: Dict[str, Any] = {}
    if any(key in body for key in ("days_per_job", "batch_semantics")):
        batch_kwargs = {
            "days_per_job": body.get("days_per_job"),
            "batch_semantics": body.get("batch_semantics", "stateful"),
        }
    if "batch_id" in body:
        batch_kwargs["batch_id"] = body.get("batch_id")
    _ensure_backtest_strategy_dispatchable(
        caller_user_id,
        resolved_worldview_id,
        strategy,
        extra_overrides.get("variant_id"),
    )
    # Use run_backtest_subprocess directly to avoid the API delegation check
    # in run_backtest() — that check would POST back to this same endpoint,
    # causing infinite recursion (RIVUS_INTERNAL_API_URL is always set in the
    # server process).
    try:
        raw = _server.run_backtest_subprocess(
            strategy_id=strategy,
            start_date=start_date,
            end_date=end_date,
            initial_capital=initial_capital,
            overrides=overrides,
            user_id=caller_user_id,
            memory_profile=memory_profile,
            **batch_kwargs,
        )
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        raise exc
    # ADR-031's envelope is the MCP tool surface's contract, not this route's
    # HTTP contract (docs/mcp/mcp-first-redesign.md Non-goals) -- unwrap here
    # so the client always gets a flat body with job_id at the top level.
    data = unwrap_tool_envelope(raw, error_status=422)
    job_id = data.get("job_id")
    if job_id:
        marked = _mark_registry_backtest_started(caller_user_id, resolved_worldview_id, strategy)
        metadata_updates = _build_backtest_metadata_updates(
            source=source,
            strategy=strategy,
            universe=universe,
            caller_user_id=caller_user_id,
            worldview_id=resolved_worldview_id,
            variant_id=variant_id,
        )
        # AC4/AC3: capture the OWNING registry strategy explicitly so the
        # terminal-status writeback resolves the target from these fields
        # alone — never from the fuzzy strategy_name / variant-overwritten
        # strategy_id, which could stamp a failure on the wrong record.
        # Attribution is captured whenever the resolved worldview/strategy
        # pair is known, independent of whether `_mark_registry_backtest_
        # started` actually flipped the DRAFT->BACKTESTING lifecycle state
        # (it can raise StrategyNotFoundError for reasons other than "no
        # such strategy", e.g. the resolved worldview being the wrong one
        # for this particular strategy) — dropping attribution silently in
        # that case left failed backtest jobs with no failure metadata on
        # the strategy record (AC3).
        if resolved_worldview_id and strategy:
            metadata_updates["registry_strategy_id"] = strategy
            metadata_updates["registry_worldview_id"] = resolved_worldview_id
            if not marked:
                logger.warning(
                    "backtest_registry_attribution_unmarked",
                    extra={
                        "user_id": caller_user_id,
                        "worldview_id": resolved_worldview_id,
                        "strategy_id": strategy,
                        "job_id": job_id,
                    },
                )
        _server.update_active_backtest_job_metadata(job_id, metadata_updates)
    # A new backtest job just landed in _backtest_jobs -- drop the cached
    # listing (and the activity-feed copy) so the next poll surfaces it.
    # activity_backtest_jobs is keyed per caller (activity_backtest_jobs:<user_id>)
    # so it needs prefix invalidation; exact-match would no-op.
    _server._invalidate_cache("backtests", "jobs_list_all")
    _server._invalidate_cache_prefix("activity_backtest_jobs")
    return JSONResponse(content=data)


# ---------------------------------------------------------------------------
# POST /api/backtests — alias of POST /backtests
# ---------------------------------------------------------------------------


@router.post("/api/backtests")
async def run_backtest_direct_api(
    body: dict,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> JSONResponse:
    """Alias of POST /backtests for the /api/* namespace; see run_backtest_direct for behaviour."""
    return await run_backtest_direct(
        body,
        _caller_session_id=_caller_session_id,
        _caller_rivus_token=_caller_rivus_token,
    )


# ---------------------------------------------------------------------------
# GET /backtests/{job_id} — legacy single-job lookup
# ---------------------------------------------------------------------------


@router.get("/backtests/{job_id}")
async def get_backtest_job(
    job_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Get status and result of a single backtest job."""
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    _require_backtest_read(job_id, caller_user_id)
    raw = _server.get_research_results(job_id, _user_id=caller_user_id)
    data = unwrap_tool_envelope(raw, error_status=404)
    return JSONResponse(content=data)


# ---------------------------------------------------------------------------
# POST /api/backtests/{job_id}/promote — one-click promote
# ---------------------------------------------------------------------------


def _live_discovery_for_promote(
    prediction_universes: list[Any],
) -> tuple[Optional[str], list[str]]:
    """Translate backtest prediction_universes into a valid live (paper) discovery.

    A backtest stores raw prediction universe dicts (with ``asset_class``,
    ``universe_id``, etc.). A live paper/live engine config must never carry
    ``prediction_universes`` — instead it needs a proper ``exchange`` and
    ``instruments`` that the framework recognises in paper/live mode.

    Returns:
        ``(exchange, instruments)`` where:
        - ``"nba"`` → ``("nba", [])`` — NbaPollingDataClient is schedule-driven;
                                         V3Config.validate() allows empty instruments
                                         when exchange=="nba" and mode in ("paper", "live").

    Raises:
        HTTPException(400): if any entry is missing ``asset_class``, if the
            universes carry mixed asset_class values, or if the asset_class is
            anything other than ``"nba"`` (tennis and other prediction markets are
            not yet wired to the promote-to-paper path — a loud 400 beats a silent
            crash-on-start that would occur if exchange defaulted to "coinbase").
    """
    if not prediction_universes:
        return None, []

    # All entries must carry asset_class.
    asset_classes: list[str] = []
    for i, pu in enumerate(prediction_universes):
        if not isinstance(pu, dict) or not pu.get("asset_class"):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"prediction_universes[{i}] is missing 'asset_class'; "
                    "cannot determine live exchange for promote"
                ),
            )
        asset_classes.append(str(pu["asset_class"]).lower())

    # Enforce homogeneous asset_class before selecting the canonical one.
    # Mixed-asset backtests are not supported; fail loudly rather than silently
    # pick the first and misconfigure the live engine.
    if len(set(asset_classes)) > 1:
        raise HTTPException(
            status_code=400,
            detail=(
                f"prediction_universes has mixed asset_class values "
                f"{sorted(set(asset_classes))}; not supported"
            ),
        )

    asset_class = asset_classes[0]

    if asset_class == "nba":
        # exchange="nba" + instruments=[] → V3Config routes to NbaPollingDataClient
        # (schedule-driven; auto-resolves polymarket_nba:schedule_driven).
        # See flow_framework/v3/config.py _nba_schedule_driven + runner.py:542.
        return "nba", []

    # Any other asset_class (tennis, mlb, …) is not yet supported for
    # promote-to-paper.  Tennis uses a separate runtime path; wiring it here
    # requires a distinct exchange constant that does not yet exist.  A loud 400
    # is far safer than silently emitting exchange="coinbase" (the default), which
    # would cause the trading worker to instantiate CoinbaseClient and crash on
    # start when no crypto instruments are present.
    raise HTTPException(
        status_code=400,
        detail=(
            f"promote-to-paper is not yet supported for asset_class={asset_class!r}; "
            "only 'nba' prediction markets can be promoted to a live paper engine"
        ),
    )


@router.post("/api/backtests/{job_id}/promote")
async def promote_backtest(
    job_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    job = _require_backtest_read(job_id, caller_user_id)
    if job["status"] != "completed":
        raise HTTPException(status_code=400, detail="Backtest is not completed")
    # ResultIndex-only historical summaries (``hydrated``) have no job-store
    # meta to update, so a promote could not be made durable. Reject loudly
    # rather than record a deploy that vanishes on the next read.
    if job.get("hydrated"):
        raise HTTPException(
            status_code=409,
            detail="historical summary job cannot be promoted; no persisted metadata to update",
        )
    result = job.get("result")
    if not result:
        raise HTTPException(status_code=400, detail="Backtest has no result data")
    if result.get("deployed"):
        raise HTTPException(status_code=409, detail="Backtest already promoted")
    sharpe = result.get("sharpe", 0)
    if sharpe < _server.MIN_PROMOTE_SHARPE:
        raise HTTPException(
            status_code=400,
            detail=f"Sharpe {sharpe:.2f} is below minimum {_server.MIN_PROMOTE_SHARPE:.1f}",
        )
    # ---- AC1: create the paper StrategyConfig from the backtest job ----
    overrides = job.get("config_overrides") or {}
    normalized_config = job.get("backtest_normalized_config")
    frozen_execution = (
        normalized_config.get("resolved_execution") if isinstance(normalized_config, dict) else None
    )
    execution_config: Dict[str, Any]
    if isinstance(frozen_execution, dict):
        has_frozen_execution = True
        execution_config = frozen_execution
    else:
        has_frozen_execution = False
        execution_config = overrides
    strategy_name = job.get("strategy_name") or job.get("strategy_id")
    if not strategy_name:
        raise HTTPException(status_code=400, detail="Backtest job has no strategy_name")
    instruments = (
        execution_config.get("instruments") or []
        if has_frozen_execution
        else job.get("universe") or execution_config.get("instruments") or []
    )
    prediction_universes = execution_config.get("prediction_universes") or []
    if not instruments and not prediction_universes:
        raise HTTPException(
            status_code=400,
            detail="Backtest job has no instruments/prediction_universes to promote",
        )
    initial_capital = job.get("initial_capital")
    if initial_capital is None or initial_capital <= 0:
        raise HTTPException(status_code=400, detail="Backtest job has no positive initial_capital")

    # ---- Translate prediction_universes to valid live discovery ----
    # A paper/live engine config must never carry prediction_universes (the
    # framework rejects them in live_runner.py:326).  When the backtest is a
    # prediction-market strategy we derive the correct exchange + instruments
    # from the asset_class instead.  For non-prediction (crypto) backtests,
    # prediction_universes is empty and we keep the real backtest instruments.
    paper_instruments: list[str]
    if prediction_universes:
        live_exchange, live_instruments = _live_discovery_for_promote(prediction_universes)
        paper_instruments = live_instruments
    else:
        # Crypto / non-prediction path: carry the BACKTEST's own exchange into
        # the paper engine. The backtest config always has an explicit exchange
        # post-default-removal, so there is no silent "coinbase" fallback here.
        # Fail loud below if it is somehow missing rather than emitting "".
        live_exchange = execution_config.get("exchange")
        paper_instruments = list(instruments)
        if not live_exchange:
            raise HTTPException(
                status_code=400,
                detail=(
                    "backtest config has no 'exchange'; cannot promote to a " "live paper engine"
                ),
            )

    deployment_id = f"paper_{uuid.uuid4().hex[:12]}"
    config_id = f"paper_{job_id}"

    # A frozen execution snapshot is the exact config the completed backtest
    # ran. It must remain authoritative on promotion: raw overrides and current
    # worldview/registry values may have changed after the result was produced.
    # Legacy jobs without that snapshot retain the old canonical resolver path.
    from rivus.mcp.backtest_worker_core import (
        DEFAULT_FEES_BPS,
        apply_worldview_backtest_params,
        launcher_engine_overrides,
        require_backtest_engine_fields,
    )
    from rivus.strategy_registry_service import (
        resolve_backtest_frequency,
        resolve_runtime_config_params,
    )

    # Execution-policy knobs the backtest ran with. Carried through verbatim so
    # a non-market policy is not silently downgraded to "market" on promotion —
    # the paper engine would then execute differently from the backtest that
    # justified it. Deliberately kept OUT of ``_engine_params``: these are
    # optional with EngineConfig defaults, so a key the backtest never pinned is
    # simply absent (never a literal ``None``, which would fail V3Config's
    # execution_policy allowlist check), and adding them to
    # ``require_backtest_engine_fields`` would 400 every legacy promote.
    _execution_policy_params = {
        key: execution_config[key]
        for key in (
            "execution_policy",
            "limit_timeout_bars",
            "limit_chase_max_bars",
            "theo_std_bps",
            "max_position_usd",
            "base_edge_bps",
            "diming_levels",
            "diming_protection_bps",
            "tick_size",
            "spread_fraction",
        )
        if key in execution_config
    }

    if has_frozen_execution:
        _engine_params = {
            key: execution_config.get(key)
            for key in (
                "fees_bps",
                "fees_maker_bps",
                "slippage_bps",
                "max_historical_bars",
                "limit_order_ttl_bars",
                "primary_frequency",
                "bar_frequencies",
                # ADR-118: the frozen resolved_execution snapshot is
                # authoritative on promotion (see the module docstring on why
                # raw worldview/registry values may have changed since the
                # backtest ran); carry price_domain across the same way as
                # every other field here.
                "price_domain",
            )
        }
    else:
        _engine_params = {
            key: execution_config[key]
            for key in (
                "fees_bps",
                "fees_maker_bps",
                "slippage_bps",
                "max_historical_bars",
                "limit_order_ttl_bars",
            )
            if key in execution_config
        }
        _promote_worldview_id = execution_config.get("worldview_id")
        try:
            _promote_primary_freq, _promote_bar_freqs = resolve_backtest_frequency(
                caller_user_id,
                config_overrides=execution_config,
                runtime_config_params=resolve_runtime_config_params(
                    caller_user_id,
                    worldview_id=_promote_worldview_id,
                    strategy_id=strategy_name,
                    variant_id=execution_config.get("variant_id"),
                ),
                worldview_id=_promote_worldview_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _engine_params["primary_frequency"] = _promote_primary_freq
        _engine_params["bar_frequencies"] = _promote_bar_freqs
        _promote_wv_detail = (
            _server._load_worldview_detail(_promote_worldview_id, user_id=caller_user_id)
            if _promote_worldview_id
            else None
        )
        apply_worldview_backtest_params(_engine_params, _promote_wv_detail)
        _engine_params.setdefault("fees_bps", DEFAULT_FEES_BPS)
        for _key, _value in launcher_engine_overrides().items():
            _engine_params.setdefault(_key, _value)
    try:
        require_backtest_engine_fields(_engine_params)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    paper_config: Dict[str, Any] = {
        "mode": "paper",  # AC3: paper only — never a live engine
        "strategy_name": strategy_name,
        "strategy_params": execution_config.get("strategy_params") or {},
        "instruments": paper_instruments,
        "initial_capital": initial_capital,
        "fees_bps": _engine_params["fees_bps"],
        "fees_maker_bps": _engine_params.get("fees_maker_bps"),
        # ADR-118: carries the resolved price-domain admission gate (if any)
        # into the promoted paper (and, by the same store-backed relaunch
        # path, live) engine's config -- mirrors the fees_maker_bps .get()
        # pattern; None when absent is the same as omitting the key once
        # round-tripped through V3Config.from_dict's price_domain coercion.
        "price_domain": _engine_params.get("price_domain"),
        "slippage_bps": _engine_params["slippage_bps"],
        "max_historical_bars": _engine_params["max_historical_bars"],
        "limit_order_ttl_bars": _engine_params["limit_order_ttl_bars"],
        "bar_frequencies": _engine_params["bar_frequencies"],
        "primary_frequency": _engine_params["primary_frequency"],
        "worldview_id": execution_config.get("worldview_id"),
        "promoted_from_backtest_id": job_id,
        **_execution_policy_params,
        # The OBSERVED metrics from the promoted backtest, under the ``is_*``
        # names ``_load_strategy_logic_metrics`` and the Logic tab's Backtest
        # Summary panel read (identical naming to
        # ``strategy_registry_service.record_strategy_backtest_success``).
        #
        # These used to live inside a ``_performance_gates`` block alongside the
        # promotion thresholds, and were only ever rendered by the gate panel.
        # ADR-106 removed the gate thresholds and that panel, so the measurements
        # are split out here into the real metrics block — a human approver is now
        # the only barrier to live capital and these are the numbers they judge.
        #
        # ``metrics_basis`` is load-bearing provenance, not a gate: no separate OOS
        # ran at promote time, so every value here is in-sample.
        "_backtest_metrics": {
            "source": "backtest_promote",
            "metrics_basis": "backtest_is",
            "validation_job_id": job_id,
            "is_period": (
                f"{job.get('start_date')} to {job.get('end_date')}"
                if job.get("start_date") and job.get("end_date")
                else None
            ),
            "is_sharpe": sharpe,
            "is_max_dd": result.get("max_dd"),
            "is_return": result.get("total_return"),
            "is_win_rate": result.get("win_rate"),
            "is_profit_factor": result.get("profit_factor"),
            "is_trades": result.get("trades"),
            "engine_build_hash": result.get("engine_build_hash"),
            "strategy_closure_hash": result.get("strategy_closure_hash"),
        },
    }
    # The frozen execution snapshot is the backtest's canonical runtime
    # contract when available.  Preserve data-only reference instruments on
    # promotion so the paper runner can derive each instrument's cadence from
    # one config, rather than minting a second paper-only frequency map.
    reference_instruments = execution_config.get("reference_instruments")
    if isinstance(reference_instruments, list):
        paper_config["reference_instruments"] = reference_instruments
    # Propagate the resolved exchange. Both paths now set live_exchange
    # explicitly (nba -> "nba"; crypto/non-prediction -> the backtest's own
    # exchange), so a paper/live config always carries an explicit exchange and
    # V3Config.validate() never raises "exchange must be set explicitly".
    # prediction_universes is intentionally NOT carried — a paper/live config
    # must never contain it (live_runner.py:326 explicitly rejects it).
    if live_exchange is not None:
        paper_config["exchange"] = live_exchange

    # AC1: reuse the existing config-creation path (StrategyConfigStore) —
    # the same store the PUT /api/strategy-configs endpoint and MCP
    # configure_strategy write through. No hand-rolled DynamoDB writes.
    # NOTE (HIGH-3 atomicity): we only *check* for an existing config here and
    # defer the actual ``config_store.create`` until AFTER a successful engine
    # dispatch. A dispatch failure would otherwise orphan the paper config and
    # wedge every retry on the 409 "config exists" path.
    config_store = _server._get_strategy_config_store()
    if config_store.get(caller_user_id, config_id) is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Backtest already promoted (config {config_id} exists)",
        )

    # ---- AC2: create + dispatch the paper engine via the SAME internals as
    # MCP start_engine (rivus.engine_launch.launch_engine_job) ----
    engine_id = f"paper_{job_id}"
    # IMPORTANT: "exchange" must remain a non-reserved key in build_engine_config
    # so it flows through to the dispatched engine config.  build_engine_config
    # merges extra keys that are not already in the base config dict, so
    # "exchange" from extra carries through for BOTH paths (nba -> "nba";
    # crypto -> the backtest's exchange).  If build_engine_config ever treats
    # "exchange" as a reserved/explicit param, this path breaks and the
    # test_promote_nba_engine_config_carries_exchange_and_instruments /
    # test_promote_crypto_sets_explicit_exchange assertions will catch it.
    engine_extra: Dict[str, Any] = {
        "strategy_params": paper_config["strategy_params"],
        "worldview_id": paper_config["worldview_id"],
        "config_id": config_id,
        "deployment_id": deployment_id,
        "_backtest_metrics": paper_config["_backtest_metrics"],
        "max_historical_bars": paper_config["max_historical_bars"],
        "limit_order_ttl_bars": paper_config["limit_order_ttl_bars"],
        **_execution_policy_params,
        **(
            {"reference_instruments": paper_config["reference_instruments"]}
            if "reference_instruments" in paper_config
            else {}
        ),
        **({"exchange": live_exchange} if live_exchange is not None else {}),
        # ADR-118: the venue price-domain admission gate must be active on the
        # engine dispatched RIGHT NOW at promotion time, not only on a later
        # relaunch from the store (build_engine_config_from_store_entry's
        # generic extra passthrough covers that path already) -- present-only,
        # mirroring reference_instruments above.
        **(
            {"price_domain": paper_config["price_domain"]}
            if paper_config.get("price_domain") is not None
            else {}
        ),
    }
    engine_config = build_engine_config(
        strategy_id=strategy_name,
        strategy_name=strategy_name,
        instruments=paper_instruments,
        initial_capital=initial_capital,
        owner_user_id=caller_user_id,
        mode="paper",
        fees_bps=paper_config["fees_bps"],
        fees_maker_bps=paper_config.get("fees_maker_bps"),
        slippage_bps=paper_config["slippage_bps"],
        bar_frequencies=paper_config["bar_frequencies"],
        primary_frequency=paper_config["primary_frequency"],
        extra=engine_extra,
    )

    trading_worker_url = _server._get_trading_worker_url()
    job_store = _server._get_backtest_job_store()

    def _dispatch(eid: str) -> None:
        _server._dispatch_to_worker(trading_worker_url, eid, "engine")

    reservation = _server._reserve_resource_job(
        caller_user_id,
        _server.JobKind.ENGINE,
        operation_id=f"engine:{engine_id}",
    )
    reservation_fields = _server._resource_job_reservation_fields(reservation)

    # Dispatch FIRST (HIGH-3 atomicity). launch_engine_job persists the engine
    # meta then dispatches; on dispatch failure it flips the meta to
    # ``interrupted`` and re-raises (FastAPI surfaces a 5xx). Because the paper
    # config is created only AFTER this returns, a dispatch failure leaves NO
    # orphaned config — the retry re-runs cleanly instead of wedging on the 409
    # "config exists" path.
    try:
        launch_engine_job(
            engine_id=engine_id,
            engine_config=engine_config,
            owner_user_id=caller_user_id,
            job_store=job_store,
            dispatch=_dispatch,
            extra_meta=reservation_fields,
        )
    except (HTTPException, RuntimeError, OSError):
        _server._release_resource_job_from_meta(reservation_fields)
        raise

    # Engine is live — now create the durable paper config. If this raised, the
    # engine meta is already persisted and will be reconciled by auto-restart;
    # the config 409 guard above prevents a duplicate on retry.
    config_store.create(caller_user_id, config_id, paper_config)

    # Mark the backtest deployed so re-promote short-circuits to 409 (AC3).
    # MED-4: persist the deploy flag to the durable store FIRST (for disk-sourced
    # jobs) before mutating the in-memory result, so a disk-backed job can never
    # show ``deployed`` in memory while the on-disk copy still reads not-deployed.
    updated_result = dict(result)
    updated_result["deployed"] = True
    updated_result["deployment_id"] = deployment_id
    updated_result["config_id"] = config_id
    updated_result["engine_id"] = engine_id
    if job_id in _server._backtest_jobs:
        result.update(updated_result)
        _server._backtest_jobs[job_id] = job
    else:
        job_store.update_backtest_meta(job_id, {"result": updated_result})
        result.update(updated_result)

    logger.info(
        "backtest_promoted_to_paper",
        extra={
            "job_id": job_id,
            "config_id": config_id,
            "engine_id": engine_id,
            "deployment_id": deployment_id,
            "user_id": caller_user_id,
        },
    )

    return {
        "status": "ok",
        "config_id": config_id,
        "engine_id": engine_id,
        "deployment_id": deployment_id,
        "mode": "paper",
        "strategy_id": strategy_name,
        "sharpe": sharpe,
    }


# ---------------------------------------------------------------------------
# GET /api/backtests/{job_id}/equity-curve
# ---------------------------------------------------------------------------


@router.get("/api/backtests/{job_id}/equity-curve")
async def get_backtest_equity_curve(
    job_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    job = _require_backtest_read(job_id, caller_user_id)
    result = _server._job_result(job)

    from rivus.backtest_artifact_adapter import (
        equity_curve_from_history,
        load_timeline_table_rows,
        resolve_result_key_for_read,
    )

    equity_curve = equity_curve_from_history(result.get("equity_history"))
    if not equity_curve:
        # The summary partition is the job owner's; pass the authenticated caller
        # (== owner, enforced by _require_backtest_read) so an unscoped
        # result_key still resolves (ADR-025: no user-less partition).
        equity_curve = _server._equity_curve_from_summary(result, owner_user_id=caller_user_id)
    if not equity_curve:
        result_key = resolve_result_key_for_read(job)
        if result_key is not None:
            timeline_rows = load_timeline_table_rows(result_key, "equity_curve")
            if timeline_rows is not None:
                equity_curve = timeline_rows

    trades_data = result.get("trades", [])

    metrics = {
        "sharpe": result.get("sharpe", 0.0),
        "max_dd": result.get("max_dd", 0.0),
        "total_return": result.get("total_return", 0.0),
        "win_rate": result.get("win_rate", 0.0),
    }

    return {
        "job_id": job_id,
        "equity_curve": equity_curve,
        "trades": trades_data,
        "metrics": metrics,
    }


# ---------------------------------------------------------------------------
# GET /api/backtests/{job_id}/trades
# ---------------------------------------------------------------------------


@router.get("/api/backtests/{job_id}/trades")
async def get_backtest_trades(
    job_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return the trade-level history for a completed backtest.

    Reads ``<result_key>/trades.json`` via the storage backend. Returns
    ``{"trades": []}`` when the job has no persisted result_key, when the
    trades.json file is absent, or when the file does not decode to a list.
    Raises 404 only when the job itself is unknown.
    """
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    job = _require_backtest_read(job_id, caller_user_id)
    from rivus.backtest_artifact_adapter import (
        load_json_list_artifact,
        resolve_result_key_for_read,
    )

    result_key = resolve_result_key_for_read(job)
    if not result_key:
        return {"trades": []}
    trades = load_json_list_artifact(result_key, "trades.json")
    # typed-product-ignore: storage blob decode boundary may return non-list JSON.
    return {"trades": trades if isinstance(trades, list) else []}


# ---------------------------------------------------------------------------
# GET /api/backtests/diff
# ---------------------------------------------------------------------------


@router.get("/api/backtests/diff")
async def get_backtest_diff(
    job_id_a: str = Query(...),
    job_id_b: str = Query(...),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Compare two backtest results and return a structured diff.

    Both ``job_id_a`` and ``job_id_b`` must reference existing backtest jobs; a
    404 is raised otherwise. Jobs that are still running (``result`` stored as
    ``None``) are coerced to empty dicts via :func:`_job_result`, so the diff
    endpoint never crashes with ``AttributeError`` on in-flight jobs.
    """
    from flow_framework.v3.analysis.backtest_diff import diff_backtests

    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    job_a = _require_backtest_read(job_id_a, caller_user_id)
    job_b = _require_backtest_read(job_id_b, caller_user_id)

    result_a = _server._job_result(job_a)
    result_b = _server._job_result(job_b)

    diff = diff_backtests(result_a, result_b)
    return {
        "job_id_a": job_id_a,
        "job_id_b": job_id_b,
        "metrics_improved": diff.metrics_improved,
        "metrics_regressed": diff.metrics_regressed,
        "metrics_unchanged": diff.metrics_unchanged,
        "regression_score": diff.regression_score,
    }


# ---------------------------------------------------------------------------
# GET /api/backtests/{job_id}/stream — SSE log streaming
# ---------------------------------------------------------------------------


@router.get("/api/backtests/{job_id}/stream")
async def stream_backtest_logs(
    job_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Stream log lines from a running backtest via SSE.

    Polls ``_backtest_jobs[job_id]["logs"]`` every 200ms and yields each new
    line as a ``data: <line>`` event. When the job reaches a terminal state
    (``completed`` or ``failed``), the generator drains any remaining lines
    and emits a final ``data: DONE`` event before closing the stream.

    Incremental streaming only applies to active jobs (present in
    ``_backtest_jobs`` with a live log feed). A completed/interrupted job
    resolved lazily from disk has no live feed, so its stored ``logs`` (if
    any) are drained once and the stream closes with ``DONE``.
    """
    from sse_starlette.sse import EventSourceResponse

    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    _require_backtest_read(job_id, caller_user_id)

    worker_url = _server._get_compute_worker_url()
    return EventSourceResponse(_server._worker_log_sse_generator(worker_url, job_id))


# ---------------------------------------------------------------------------
# GET /api/backtests — enriched listing
# ---------------------------------------------------------------------------


@router.get("/api/backtests")
async def list_backtests_api(
    source: Optional[str] = Query(None),
    strategy_id: Optional[str] = Query(None),
    batch_id: Optional[str] = Query(None),
    since: Optional[str] = Query(None),
    until: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Enriched backtest job listing with config (for retry), error (for failed rows),
    and deployed/deployment_id fields. Wrapped in an envelope with by_status counts.

    Each entry includes the accumulated ``logs`` array so in-progress jobs
    render correctly on first load and when navigating back to the page.

    Cached for ``BACKTESTS_CACHE_TTL`` seconds; invalidated by ``POST /backtests``
    so newly-enqueued jobs appear immediately.

    Optional query params:
      * ``source`` filters to jobs tagged with that UI source (e.g.
        ``?source=strategy_tuning``).  When ``source=strategy_tuning``,
        untagged historical jobs (``source=None``, hydrated from disk) are
        also included so the page is not empty for pre-migration runs.
      * ``strategy_id`` filters to jobs whose ``strategy_id`` matches. Used by
        the strategy detail view's "Recent Backtests" panel so the embedded
        table doesn't have to fetch every job in the system and filter
        client-side.
      * ``batch_id`` filters to jobs tagged with that caller-supplied
        ``run_backtest(batch_id=...)`` grouping identity (ADR-094).
      * ``since`` / ``until`` filter inclusive ``created_at`` bounds. Use
        ISO8601 strings. Defaults: ``limit=100`` (max 500), ``offset=0``.
    """

    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    parsed_since: Optional[datetime] = None
    parsed_until: Optional[datetime] = None
    if since is not None:
        parsed_since = _parse_created_at(since)
        if parsed_since is None:
            raise HTTPException(
                status_code=422,
                detail="since must be a valid ISO8601 timestamp",
            )
    if until is not None:
        parsed_until = _parse_created_at(until)
        if parsed_until is None:
            raise HTTPException(
                status_code=422,
                detail="until must be a valid ISO8601 timestamp",
            )
    if parsed_since is not None and parsed_until is not None and parsed_since > parsed_until:
        raise HTTPException(
            status_code=422,
            detail="since must be earlier than or equal to until",
        )

    def _build():
        return _backtest_entries_envelope(_collect_visible_backtest_entries(caller_user_id))

    if strategy_id is not None:
        # Filtering by strategy_id implies the strategy detail panel's "Recent
        # Backtests" view, which expects fresh state — cached entries built
        # from a stale ``_backtest_jobs`` snapshot would let just-completed
        # jobs disappear from the panel for up to BACKTESTS_CACHE_TTL seconds.
        _server._invalidate_cache("backtests")
    if _server._should_async_backtest_jobs_durable_hydration():
        data = await asyncio.to_thread(
            _server._cached,
            f"backtests:{caller_user_id}",
            _server.BACKTESTS_CACHE_TTL,
            _build,
        )
    else:
        data = await asyncio.to_thread(_build)
    filtered = _filter_backtest_entries(
        data["backtests"],
        source=source,
        strategy_id=strategy_id,
        batch_id=batch_id,
        created_since=parsed_since,
        created_before=parsed_until,
        limit=limit,
        offset=offset,
    )
    return _backtest_entries_envelope(filtered)


# ---------------------------------------------------------------------------
# GET /api/backtests/{job_id} — enriched single-job detail
# ---------------------------------------------------------------------------


@router.get("/api/backtests/{job_id}")
async def get_backtest_job_api(
    job_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return the full enriched detail of a single backtest job, including
    its accumulated ``logs`` list. Used by the Backtests UI when a row is
    deep-linked via ``?job=<id>`` so the row can be rendered without
    waiting for a list poll. Returns 404 when the job_id is unknown.

    Auth is REQUIRED — an anonymous caller is rejected with 401 (ADR-025 removed
    the user-less "system" result partition, so a deep link can no longer read a
    shared namespace). The ResultIndex fallback reads the authenticated caller's
    own result partition; the caller must also own the job.

    Not cached — running jobs produce new log lines continuously and a
    stale response here would defeat the deep-link UX.
    """
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    parent = _server._get_backtest_job_store().load_backtest_batch(job_id, caller_user_id)
    if parent is not None:
        shaped = dict(parent)
        shaped["config_overrides"] = (parent.get("normalized_config") or {}).get("overrides", {})
        detail = _server._build_backtest_entry(shaped)
        # ADR-057: an O(1) stateful parent persists neither list; derive both
        # for the detail view (independent/pre-ADR-057 parents keep returning
        # their stored plan verbatim via the same helpers).
        detail["children"] = backtest_batch_parent_child_ids(parent)
        detail["windows"] = [
            {
                "index": window.index,
                "start": window.start.isoformat(),
                "end": window.end.isoformat(),
            }
            for window in backtest_batch_parent_window_plan(parent)
        ]
        if parent.get("semantics") == "independent":
            # ADR-046: active_child_id/next_child_index are frozen sentinels
            # that never advance for this mode — surfacing them would mislead
            # a UI consumer into thinking sequential progress is happening.
            # windows_status is the only live-progress signal for this mode.
            detail[
                "windows_status"
            ] = _server._get_backtest_job_store().fan_out_backtest_batch_child_statuses(
                job_id, caller_user_id
            )
        else:
            detail["active_child_id"] = parent.get("active_child_id")
            detail["next_child_index"] = parent.get("next_child_index")
        return detail
    job = _server._lookup_backtest_job(job_id, caller_user_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Unknown backtest job_id: {job_id}")
    # The caller must own the job (the in-memory _backtest_jobs dict is a
    # process-global shared across tenants).
    if not _server._ownership_check_read(caller_user_id, job.get("user_id")):
        raise HTTPException(status_code=404, detail=f"Unknown backtest job_id: {job_id}")
    return _server._build_backtest_entry(job)


# ---------------------------------------------------------------------------
# GET /api/backtests/{job_id}/artifacts/{artifact_name} — ticket downloads
# ---------------------------------------------------------------------------


def _parse_byte_range(range_header: str, total: int) -> tuple[int, int] | None:
    """Parse a single ``bytes=start-end`` / ``bytes=start-`` Range header.

    Returns inclusive ``(start, end)`` bounds for a satisfiable range, or
    ``None`` when the header is absent, malformed, not a byte range, or a
    multi-range request (Spec 009 download endpoint honors one range only).
    Suffix ranges (``bytes=-N``) are not supported and count as malformed.
    """
    if not range_header:
        return None
    spec = range_header.strip()
    if not spec.startswith("bytes="):
        return None
    value = spec[len("bytes=") :].strip()
    if "," in value:
        return None
    dash = value.find("-")
    if dash <= 0:
        return None
    start_raw = value[:dash]
    end_raw = value[dash + 1 :]
    if not start_raw.isdigit():
        return None
    start = int(start_raw)
    end = int(end_raw) if end_raw.isdigit() else total - 1
    return (start, end)


@router.get("/api/backtests/{job_id}/artifacts/{artifact_name}")
async def download_backtest_artifact(
    job_id: str,
    artifact_name: str,
    ticket: str = Query(..., min_length=1),
    request: Request = None,  # type: ignore[assignment]  # FastAPI-injected
):
    """Download one backtest artifact blob via a single-use ticket (Spec 009).

    The ticket is issued by the MCP tool ``get_artifact_ticket``; the first
    valid request consumes it (single-use), so a second download with the same
    ticket returns 410 ``TICKET_EXPIRED``. The ticket pins the exact storage
    object key, so the URL's ``artifact_name`` is informational only. ``Range:
    bytes=start-end`` is honored for chunked/resumable downloads (206 +
    ``Content-Range``).
    """
    from rivus.mcp.artifact_tickets import consume_artifact_ticket

    consumed = consume_artifact_ticket(ticket.strip())
    if consumed is None:
        return JSONResponse(
            status_code=410,
            content={
                "error": {
                    "code": "TICKET_EXPIRED",
                    "message": "Ticket is expired or already used — re-request with get_artifact_ticket",
                }
            },
        )
    if consumed.job_id != job_id:
        return JSONResponse(
            status_code=404,
            content={
                "error": {
                    "code": "NOT_FOUND",
                    "message": f"Backtest job '{job_id}' not found",
                }
            },
        )

    from flow_framework.v3.paths import get_storage_backend

    try:
        payload = get_storage_backend().read_bytes(consumed.object_key)
    except FileNotFoundError:
        return JSONResponse(
            status_code=404,
            content={
                "error": {
                    "code": "NOT_FOUND",
                    "message": "Artifact blob no longer exists",
                }
            },
        )

    headers = {
        "Accept-Ranges": "bytes",
        "Content-Disposition": f'attachment; filename="{consumed.artifact_name}"',
    }
    range_header = request.headers.get("range") or ""
    parsed = _parse_byte_range(range_header, len(payload))
    if parsed is not None:
        start, end = parsed
        if start > end or start >= len(payload):
            return Response(
                status_code=416,
                headers={**headers, "Content-Range": f"bytes */{len(payload)}"},
                media_type="application/octet-stream",
            )
        end = min(end, len(payload) - 1)
        segment = payload[start : end + 1]
        return Response(
            content=segment,
            status_code=206,
            headers={
                **headers,
                "Content-Range": f"bytes {start}-{end}/{len(payload)}",
                "Content-Length": str(len(segment)),
            },
            media_type="application/octet-stream",
        )
    return Response(
        content=payload,
        status_code=200,
        headers={**headers, "Content-Length": str(len(payload))},
        media_type="application/octet-stream",
    )
