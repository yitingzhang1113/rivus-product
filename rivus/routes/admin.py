"""Admin-only operator routes.

Endpoint paths: ``/api/admin/*``.

Every route here is gated on ``rivus.server._caller_is_admin`` — the existing
admin check (``RIVUS_ADMIN_TOKEN`` or a registry ``role=admin`` user), reused, not
reinvented — evaluated BEFORE any store read, so a non-admin caller cannot even
cause the cross-tenant scan. A mutating route acts on exactly one caller-supplied
``engine_id``; no route in this module ever resolves a mutation candidate set from
a non-unique key such as ``strategy_id`` (ADR-160).

Handlers reference ``rivus.server`` through the module object (``_server``) at call
time, matching ``rivus/routes/strategies.py``: it preserves the
``monkeypatch.setattr(rivus.server, "X", ...)`` behaviour the test-suite relies on
and avoids an import cycle.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from fastapi import APIRouter, Header, HTTPException

import rivus.server as _server
from rivus import engine_registry
from rivus.config import RIVUS_ENV_VAR, get_rivus_env
from rivus.strategy_runtime_status import (
    EngineRowDetail,
    RuntimeStatusStoreError,
    compute_admin_engine_projection,
    render_engine_row,
    select_engine_views,
)

logger = logging.getLogger("rivus.routes.admin")

router = APIRouter()


@router.get("/api/admin/engines")
async def list_admin_engines(
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Every paper/live engine of every tenant, with corrected status (ADR-152).

    Backs the admin engines page. View-only: an engine that is ``FAILED`` while its
    ``desired_state`` is still ``running`` is surfaced, never restarted — ``FAILED``
    engines are deliberately excluded from auto-recovery, and adding a restart
    control is a separate feature with its own safety review.

    Rows carry the corrected status, the operator's ``desired_state``, the CURRENT
    lease identity (no acquisition history), and the bounded run-record aggregates —
    all O(1) scalars off the engine-job meta the projection already reads, with no
    per-engine fan-out. ``env`` is the single configured deployment environment; an
    unset ``RIVUS_ENV`` is a 500, never a defaulted ``"prod"``, and no second
    environment's rows are ever synthesized here.
    """
    caller_user_id = _server._resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    if not _server._caller_is_admin(caller_user_id):
        raise HTTPException(status_code=403, detail="Admin access required")

    env = get_rivus_env()
    if not env:
        logger.error("admin_engines_env_unset")
        raise HTTPException(
            status_code=500,
            detail=(
                f"{RIVUS_ENV_VAR} is not configured; "
                "engine rows cannot declare their environment."
            ),
        )

    try:
        views = compute_admin_engine_projection(caller_user_id)
    except RuntimeStatusStoreError:
        logger.error("admin_engines_durable_store_unavailable", extra={"user_id": caller_user_id})
        raise HTTPException(
            status_code=503, detail="Engine runtime state is temporarily unavailable."
        ) from None

    selected, total = select_engine_views(views, statuses=None, limit=None)
    engines = [
        {
            **render_engine_row(view, observability=None, detail=EngineRowDetail.ADMIN),
            "env": env,
        }
        for view in selected
    ]
    return {"engines": engines, "count": total, "env": env}


@router.post("/api/admin/engines/{engine_id}/stop")
async def stop_admin_engine(
    engine_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Admin-only: stop exactly one caller-supplied ``engine_id``, cross-tenant (ADR-160).

    ADR-157 scoped ``POST /api/live/strategies/{strategy_id}/stop`` to the
    caller's own tenant via ``StrategyRef`` — correct, but it also means an
    admin can no longer stop a specific OTHER tenant's engine through that
    route at all, since a colliding ``strategy_id`` is never in the caller's
    own candidate set regardless of caller identity. This route restores that
    capability the only safe way: unambiguous targeting, not candidate
    widening. It never resolves a mutation candidate set from a non-unique
    key such as ``strategy_id`` — it acts on exactly the ``engine_id`` the
    admin supplied.

    Unlike :func:`rivus.server._stop_engine_for_user`'s other caller
    (``tools_strategy_lifecycle._stop_engines_for_variants``), this route's
    ``engine_id`` comes straight from the URL path — nothing has confirmed it
    names a real engine before this handler runs. So, BEFORE calling that
    function, this route explicitly checks the ``engine_id`` is known (in
    the registry or the durable job store); an unknown id is a ``404``, never
    a fake ``200``. Delegates the actual stop to the already-correct
    :func:`rivus.server._stop_engine_for_user` UNCHANGED; its
    ``_ownership_check_write`` call already transparently admin-bypasses, so
    nothing about that function's ownership logic needs to change here. The
    blocking call is off-loaded to a worker thread (``asyncio.to_thread``),
    matching the pattern ``_cancel_trading_worker_engine_job`` already
    established for the same reason on the sibling stop route.
    """
    caller_user_id = _server._resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    if not _server._caller_is_admin(caller_user_id):
        raise HTTPException(status_code=403, detail="Admin access required")

    engine = engine_registry.get_engine_record(engine_id)
    owner_user_id: Optional[str] = engine.get("user_id") if engine is not None else None
    if engine is None:
        try:
            durable_meta = await asyncio.to_thread(
                _server._get_job_store().get_engine_meta, engine_id
            )
        except Exception as exc:  # noqa: BLE001 — durable-store I/O, existence-gating read
            # A failed read is not the same as "no record exists" -- we
            # genuinely don't know whether this engine_id is real, so refuse
            # rather than guess (matching list_admin_engines's handling of
            # the same durable-store-unavailable case above).
            logger.error(
                "admin_engine_stop_durable_lookup_failed",
                extra={"engine_id": engine_id, "caller_user_id": caller_user_id, "error": str(exc)},
            )
            raise HTTPException(
                status_code=503, detail="Engine runtime state is temporarily unavailable."
            ) from exc
        if durable_meta is None:
            raise HTTPException(
                status_code=404,
                detail={"error": "engine_not_found", "engine_id": engine_id},
            )
        owner_user_id = durable_meta.get("user_id") if isinstance(durable_meta, dict) else None

    stopped = await asyncio.to_thread(_server._stop_engine_for_user, engine_id, caller_user_id)
    if not stopped:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "engine_stop_failed",
                "message": (
                    "Failed to stop trading worker engine job; "
                    "engine remains registered as running"
                ),
                "engine_id": engine_id,
            },
        )
    logger.info(
        "admin_engine_stop",
        extra={
            "caller_user_id": caller_user_id,
            "engine_id": engine_id,
            "owner_user_id": owner_user_id,
        },
    )
    return {"ok": True, "engine_id": engine_id, "detail": "stopped"}
