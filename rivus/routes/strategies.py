"""Strategy registry, alphas, strategy-health, and per-strategy admin routes.

Endpoint paths: ``/strategies*``, ``/alphas``, ``/api/strategies/health``,
``/api/strategies/{strategy_id}/mode``, ``/api/strategies/{strategy_id}``,
``/api/strategies/{strategy_id}/versions``.

Handlers reference server-level helpers
(``get_strategies``, ``get_strategy_params``, ``_resolve_deploy_template``,
``_invalidate_cache``, ``_resolve_caller_user_id``) via the ``rivus.server``
module object (``_server``) at call time. This preserves the historical
``monkeypatch.setattr(rivus.server, "X", ...)`` behaviour the test-suite relies
on and avoids an import cycle.
"""

from __future__ import annotations

import datetime
import json
import logging
from typing import Optional

from fastapi import APIRouter, Body, Header, HTTPException, Query

import rivus.server as _server
from rivus import engine_registry
from rivus.health import compute_health_score, health_label
from rivus.routes._envelope import unwrap_tool_envelope as _unwrap_tool_envelope

logger = logging.getLogger("rivus.routes.strategies")

router = APIRouter()


@router.get("/strategies")
async def list_strategies():
    raw = await _server.run_blocking(_server.get_strategies)
    return _unwrap_tool_envelope(raw, error_status=500)


@router.get("/strategies/list")
async def list_strategies_only():
    raw = await _server.run_blocking(_server.get_strategies)
    data = _unwrap_tool_envelope(raw, error_status=500)
    filtered = [s for s in data.get("strategies", []) if not s["name"].endswith("_cs")]
    return {"strategies": filtered, "count": len(filtered)}


@router.get("/alphas")
async def list_alphas():
    raw = await _server.run_blocking(_server.get_strategies)
    data = _unwrap_tool_envelope(raw, error_status=500)
    filtered = [s for s in data.get("strategies", []) if s["name"].endswith("_cs")]
    return {"alphas": filtered, "count": len(filtered)}


@router.get("/strategies/{strategy_id}/params")
async def get_strategy_params_endpoint(strategy_id: str):
    raw = await _server.run_blocking(_server.get_strategy_params, strategy_id)
    return _unwrap_tool_envelope(raw, error_status=404)


@router.get("/api/strategies/health")
async def get_strategy_health(
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Report per-engine health for the caller's own engines.

    Requires authentication and scopes ``_engines`` to the caller. Neither was
    in place: this route iterated the cross-tenant registry unauthenticated, so
    any caller reaching it read every tenant's ``status``, ``rolling_30d_sharpe``,
    ``win_rate``, ``last_signal_at``, ``health_score`` and ``health_label``
    (RV-engine-tenant-leak-b25f). Scoping only the two endpoints in
    ``rivus/server.py`` would have left the same data readable here.

    Evaluated against the shared ``RuntimeStatusProjection`` accessor
    (RV-engine-view-durable-union-1945) and confirmed to stay separate: this
    handler mutates ``rivus.server._engines`` in place (below) — not a read-only
    operation the projection layer can host — and reads ``sharpe``/``win_rate``/
    ``num_trades`` fields ``RuntimeEngineView`` does not carry. Its ``status``
    field is corrected separately via ``compute_user_engine_projection`` (below,
    RV-strategy-health-status-fix-e2b1 / PR #1440) rather than through this
    accessor, for the same reason.
    """
    caller_user_id = _server._resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")

    from rivus.strategy_runtime_status import (
        EngineMergePrecedence,
        EngineProjectionDepth,
        RuntimeStatusStoreError,
        compute_user_engine_projection,
    )

    corrected_status_by_engine_id: dict[str, str] = {}
    try:
        # TERMINAL_DURABLE_WINS (not DURABLE_WINS): this endpoint is read-only display
        # and gates no launch decision, so the reverse-direction miss (in-memory
        # `interrupted`, durable CAS'd back to `running` by Spot-reclaim) is acceptable
        # here -- that miss only matters on surfaces gating live-launch decisions
        # (/api/live/strategies, which already uses DURABLE_WINS).
        projection = compute_user_engine_projection(
            caller_user_id,
            mode=None,
            depth=EngineProjectionDepth.LIVENESS_SCOPED,
            precedence=EngineMergePrecedence.TERMINAL_DURABLE_WINS,
        )
        corrected_status_by_engine_id = {
            view.engine_id: view.status for view in projection.effective if view.status is not None
        }
    except RuntimeStatusStoreError:
        logger.error(
            "get_strategy_health_durable_store_unavailable",
            extra={"user_id": caller_user_id},
        )

    now = datetime.datetime.now(datetime.timezone.utc)  # noqa: F841 -- preserved for parity
    results = []

    for engine_id, engine in _server._engines_visible_to(caller_user_id):
        if not all(
            isinstance(engine.get(key), str) and engine.get(key)
            for key in ("strategy_id", "strategy_name", "mode")
        ):
            normalized = _server._normalize_restored_engine_identity(engine_id, engine)
            if normalized is None:
                engine_registry.pop_engine_record(engine_id)
                continue
            engine_registry.put_engine_record(engine_id, normalized)
            engine = normalized
        identity = _server._live_engine_identity(engine_id, engine)
        created_str = engine.get("created_at")
        last_signal_at = None
        if created_str:
            try:
                last_signal_at = datetime.datetime.fromisoformat(created_str)
                last_signal_at = last_signal_at.astimezone(datetime.timezone.utc)
            except (ValueError, TypeError):
                last_signal_at = None

        rolling_30d_sharpe = engine.get("sharpe", 0.0)
        win_rate = engine.get("win_rate", 0.0)
        trade_count = engine.get("num_trades", 0) or 0
        score = compute_health_score(rolling_30d_sharpe, win_rate, last_signal_at)
        label = health_label(score, last_signal_at, rolling_30d_sharpe, win_rate, trade_count)
        results.append(
            {
                "engine_id": engine_id,
                "strategy_id": identity.strategy_id,
                "strategy_name": identity.strategy_name,
                "mode": identity.mode,
                # health_score/health_label take no status input (compute_health_score/
                # health_label signatures unchanged) -- they remain status-blind after
                # this fix; only `status` itself is corrected here. See ADR-134 amendment.
                "status": corrected_status_by_engine_id.get(
                    engine_id, engine.get("status", "unknown")
                ),
                "rolling_30d_sharpe": rolling_30d_sharpe,
                "win_rate": win_rate,
                "last_signal_at": (last_signal_at.isoformat() if last_signal_at else None),
                "health_score": round(score, 1),
                "health_label": label,
            }
        )

    results.sort(key=lambda x: x["health_score"], reverse=True)
    healthy_count = sum(1 for r in results if r["health_label"] == "HEALTHY")
    return {
        "strategies": results,
        "count": len(results),
        "healthy_count": healthy_count,
    }


@router.patch("/api/strategies/{strategy_id}/mode")
async def set_strategy_mode(
    strategy_id: str,
    body: dict = Body(...),
    from_mode: Optional[str] = Query(
        default=None,
        alias="mode",
        description=(
            "Source mode (paper|live) of the config to flip. "
            "Required when two configs in the user's strategies dir share "
            "the same filename stem; otherwise the request is rejected "
            "with 409 to avoid silently picking the wrong file."
        ),
    ),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Flip a strategy's mode in-place by updating ``_meta.mode``."""
    target_mode = body.get("mode")
    if target_mode not in ("paper", "live"):
        raise HTTPException(status_code=400, detail="mode must be 'paper' or 'live'")
    caller_user_id = _server._resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    # Real-money gate (checked after authentication): flipping a strategy to
    # ``live`` here would bypass the approval-code flow. Flipping a live
    # strategy down to paper would bypass strategy_action("demote"), which owns
    # flat-position checks and live engine shutdown. This endpoint only supports
    # non-live paper-mode edits.
    if target_mode == "live":
        raise HTTPException(
            status_code=403,
            detail=(
                "flipping a strategy to live via mode change is not permitted — going "
                'live requires human approval via promote_strategy(strategy_id, to="live") '
                "and the approval-code flow."
            ),
        )
    if from_mode == "live":
        raise HTTPException(
            status_code=403,
            detail=(
                "flipping a live strategy to paper via mode change is not permitted — "
                'use strategy_action(strategy_id, action="demote") so live positions '
                "are confirmed flat and engines are stopped safely."
            ),
        )

    tmpl = await _server.run_blocking(
        _server._resolve_deploy_template,
        strategy_id,
        from_mode,
        caller_user_id,
    )
    if str(tmpl.get("mode") or "").lower() == "live":
        raise HTTPException(
            status_code=403,
            detail=(
                "flipping a live strategy to paper via mode change is not permitted — "
                'use strategy_action(strategy_id, action="demote") so live positions '
                "are confirmed flat and engines are stopped safely."
            ),
        )

    config_path_str = str(tmpl.get("config_path", ""))
    if config_path_str.startswith(_server._STRATEGY_CATALOG_SENTINEL):
        from rivus.mcp.contracts import StrategyLifecycleState
        from rivus.strategy_registry_service import (
            StrategyRegistryError,
            set_lifecycle_state,
            update_strategy_runtime_params,
        )

        for wv_id in await _server.run_blocking(_server._user_worldview_ids, caller_user_id):
            try:
                await _server.run_blocking(
                    update_strategy_runtime_params,
                    caller_user_id,
                    wv_id,
                    strategy_id,
                    {},
                    deploy_mode=target_mode,
                )
                await _server.run_blocking(
                    set_lifecycle_state,
                    caller_user_id,
                    wv_id,
                    strategy_id,
                    StrategyLifecycleState.PAPER.value,
                )
            except StrategyRegistryError:
                continue
            _server._invalidate_cache(f"deploy_templates:{caller_user_id}")
            return {"ok": True, "mode": target_mode, "strategy_id": strategy_id}
        raise HTTPException(status_code=404, detail=f"Strategy not found: {strategy_id}")

    if config_path_str.startswith(_server._USER_STRATEGY_STORE_SENTINEL):
        current_mode = tmpl["mode"]
        if current_mode == target_mode:
            return {"ok": True, "mode": target_mode, "strategy_id": strategy_id}
        rest = config_path_str[len(_server._USER_STRATEGY_STORE_SENTINEL) :]
        uid, cid = rest.split(":", 1)
        store = _server._get_strategy_config_store()
        try:
            existing = await _server.run_blocking(store.get, uid, cid)
        except (
            Exception
        ) as exc:  # noqa: BLE001 — DynamoDB/network call, must not crash the endpoint
            raise HTTPException(status_code=500, detail=f"Failed to read strategy config: {exc}")
        if not isinstance(existing, dict):
            raise HTTPException(status_code=404, detail=f"Strategy not found: {strategy_id}")
        meta = existing.get("_meta")
        if not isinstance(meta, dict):
            meta = {}
        meta["mode"] = target_mode
        existing["_meta"] = meta
        try:
            await _server.run_blocking(store.update, uid, cid, existing)
        except (
            Exception
        ) as exc:  # noqa: BLE001 — DynamoDB/network call, must not crash the endpoint
            raise HTTPException(status_code=500, detail=f"Failed to write strategy config: {exc}")
        _server._invalidate_cache(f"deploy_templates:{caller_user_id}")
        return {"ok": True, "mode": target_mode, "strategy_id": strategy_id}

    raise HTTPException(
        status_code=500,
        detail=(
            f"Unrecognised config_path form (expected {_server._STRATEGY_CATALOG_SENTINEL} or "
            f"{_server._USER_STRATEGY_STORE_SENTINEL} sentinel): {config_path_str!r}"
        ),
    )


@router.patch("/api/strategies/{strategy_id}")
async def rename_strategy(
    strategy_id: str,
    body: dict = Body(...),
    mode: Optional[str] = Query(
        default=None,
        description=(
            "Disambiguates between two configs in the user's strategies "
            "dir that share a filename stem; 409 is returned when "
            "duplicates exist and mode is omitted."
        ),
    ),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Update strategy metadata fields (display_name, archived)."""
    if not isinstance(body, dict) or not body:
        raise HTTPException(status_code=400, detail="Request body must be a non-empty object")
    caller_user_id = _server._resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")

    updates: dict = {}

    if "display_name" in body:
        raw_display_name = body.get("display_name")
        if not isinstance(raw_display_name, str):
            raise HTTPException(status_code=400, detail="display_name must be 1..80 chars")
        display_name = raw_display_name.strip()
        if (
            not display_name
            or len(display_name) > 80
            or "\n" in display_name
            or "\r" in display_name
        ):
            raise HTTPException(status_code=400, detail="display_name must be 1..80 chars")
        updates["display_name"] = display_name

    if "archived" in body:
        if not isinstance(body["archived"], bool):
            raise HTTPException(status_code=400, detail="archived must be a boolean")
        updates["archived"] = body["archived"]

    if not updates:
        raise HTTPException(status_code=400, detail="No recognised fields in body")

    tmpl = await _server.run_blocking(
        _server._resolve_deploy_template,
        strategy_id,
        mode,
        caller_user_id,
    )

    config_path_str = str(tmpl.get("config_path", ""))
    if config_path_str.startswith(_server._STRATEGY_CATALOG_SENTINEL):
        from rivus.strategy_registry_service import (
            StrategyNotFoundError,
            StrategyRegistryError,
            update_strategy_display,
            update_variant_display,
        )

        wv_id = tmpl.get("worldview_id") or tmpl.get("worldview")
        if not wv_id:
            raise HTTPException(
                status_code=500,
                detail=f"Resolved template for {strategy_id!r} is missing worldview_id",
            )
        try:
            if tmpl.get("legacy_variant_id"):
                # Legacy variant row (may be orphaned -- its parent strategy
                # record deleted). Writes the variant directly; never touches
                # a parent record, so archiving works even when orphaned.
                updated = await _server.run_blocking(
                    update_variant_display,
                    caller_user_id,
                    wv_id,
                    strategy_id,
                    label=updates.get("display_name"),
                    archived=updates.get("archived"),
                )
            else:
                updated = await _server.run_blocking(
                    update_strategy_display,
                    caller_user_id,
                    wv_id,
                    strategy_id,
                    display_name=updates.get("display_name"),
                    archived=updates.get("archived"),
                )
        except StrategyNotFoundError:
            raise HTTPException(status_code=404, detail=f"Strategy not found: {strategy_id}")
        except StrategyRegistryError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        _server._invalidate_cache(f"deploy_templates:{caller_user_id}")
        return {**tmpl, **updates, **updated}

    if config_path_str.startswith(_server._USER_STRATEGY_STORE_SENTINEL):
        rest = config_path_str[len(_server._USER_STRATEGY_STORE_SENTINEL) :]
        uid, cid = rest.split(":", 1)
        store = _server._get_strategy_config_store()
        try:
            existing = await _server.run_blocking(store.get, uid, cid)
        except (
            Exception
        ) as exc:  # noqa: BLE001 — DynamoDB/network call, must not crash the endpoint
            raise HTTPException(status_code=500, detail=f"Failed to read strategy config: {exc}")
        if not isinstance(existing, dict):
            raise HTTPException(status_code=404, detail=f"Strategy not found: {strategy_id}")
        existing.update(updates)
        try:
            await _server.run_blocking(store.update, uid, cid, existing)
        except (
            Exception
        ) as exc:  # noqa: BLE001 — DynamoDB/network call, must not crash the endpoint
            raise HTTPException(status_code=500, detail=f"Failed to write strategy config: {exc}")
        _server._invalidate_cache(f"deploy_templates:{caller_user_id}")
        updated = await _server.run_blocking(
            _server._resolve_deploy_template,
            strategy_id,
            mode,
            caller_user_id,
        )
        return updated

    raise HTTPException(
        status_code=500,
        detail=(
            f"Unrecognised config_path form (expected {_server._STRATEGY_CATALOG_SENTINEL} or "
            f"{_server._USER_STRATEGY_STORE_SENTINEL} sentinel): {config_path_str!r}"
        ),
    )


@router.get("/api/strategies/{strategy_id}/versions")
async def get_strategy_versions(
    strategy_id: str,
    mode: Optional[str] = Query(default=None),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return the version history for a strategy from the caller's user-dir config."""
    caller_user_id = _server._resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")

    tmpl = await _server.run_blocking(
        _server._resolve_deploy_template,
        strategy_id,
        mode,
        caller_user_id,
    )
    config_path_str = str(tmpl["config_path"])
    try:
        config = await _server.run_blocking(_server._load_config_by_path, config_path_str)
    except (OSError, json.JSONDecodeError, FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=500, detail=f"Failed to read config: {exc}")

    meta = config.get("_meta") or {}
    versions = meta.get("versions") or []
    return {"strategy_id": strategy_id, "versions": versions}


@router.get("/api/strategies/registry")
async def list_strategy_registry(
    worldview_id: Optional[str] = Query(default=None),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """List strategies registered in the caller's worldview catalog."""
    from rivus.strategy_registry_service import StrategyRegistryError, list_strategies

    caller_user_id = _server._resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    wv_ids = (
        []
        if worldview_id
        else await _server.run_blocking(_server._user_worldview_ids, caller_user_id)
    )
    wv_id = worldview_id or next(iter(wv_ids), None)
    if not wv_id:
        return {"strategies": [], "count": 0, "worldview_id": None}
    try:
        records = await _server.run_blocking(list_strategies, caller_user_id, wv_id)
    except StrategyRegistryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"strategies": records, "count": len(records), "worldview_id": wv_id}


@router.post("/api/strategies/registry/variants")
async def register_strategy_variant_entry(
    body: dict = Body(...),
    worldview_id: Optional[str] = Query(default=None),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Deprecated: parent/child strategy variants are no longer writable."""

    caller_user_id = _server._resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    wv_ids = (
        []
        if worldview_id
        else await _server.run_blocking(_server._user_worldview_ids, caller_user_id)
    )
    wv_id = worldview_id or next(iter(wv_ids), None)
    if not wv_id:
        raise HTTPException(status_code=400, detail="No active worldview")
    del body, wv_id
    raise HTTPException(
        status_code=410,
        detail=(
            "parent/child strategy variants are deprecated. Submit a standalone "
            "strategy_id, or resubmit the existing strategy_id to create a new version."
        ),
    )


@router.delete("/api/strategies/registry/{strategy_id}")
async def archive_strategy_catalog_entry(
    strategy_id: str,
    worldview_id: Optional[str] = Query(default=None),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Archive a catalog entry (soft delete)."""
    from rivus.strategy_registry_service import StrategyNotFoundError, archive_strategy

    caller_user_id = _server._resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    wv_ids = (
        []
        if worldview_id
        else await _server.run_blocking(_server._user_worldview_ids, caller_user_id)
    )
    wv_id = worldview_id or next(iter(wv_ids), None)
    if not wv_id:
        raise HTTPException(status_code=400, detail="No active worldview")
    try:
        record = await _server.run_blocking(archive_strategy, caller_user_id, wv_id, strategy_id)
    except StrategyNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True, "strategy": record, "worldview_id": wv_id}
