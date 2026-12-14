"""Scheduled jobs CRUD and dispatch routes for the Rivus server.

Endpoint paths:
  GET    /api/scheduled-jobs
  POST   /api/scheduled-jobs
  PATCH  /api/scheduled-jobs/{job_id}
  DELETE /api/scheduled-jobs/{job_id}
  POST   /api/scheduled-jobs/{job_id}/run
  GET    /api/scheduled-jobs/{job_id}/runs
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, Header, HTTPException, Path
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

import rivus.server as _server
from rivus.scheduled_job_store import ScheduledJobStore
from rivus.scheduler import compute_next_run

# Job-id path constraint — matches the store's _JOB_ID_RE: must start with alphanumeric.
_JOB_ID_PATH = Path(..., pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

logger = logging.getLogger("rivus.routes.scheduled_jobs")
router = APIRouter()


def _get_store() -> ScheduledJobStore:
    """Return the ScheduledJobStore singleton (lazy init via server helper)."""
    return _server._get_scheduled_job_store()  # type: ignore[attr-defined]


def _get_scheduler() -> Any:
    """Return the RivusScheduler, raising HTTP 503 if not yet initialized."""
    try:
        return _server._get_scheduler()  # type: ignore[attr-defined]
    except RuntimeError:
        raise HTTPException(
            status_code=503, detail="Scheduler not initialized — server may still be starting"
        )


# ------------------------------------------------------------------
# Pydantic request models
# ------------------------------------------------------------------


class ScheduleSpec(BaseModel):
    kind: Literal["cron", "every", "at"]
    # cron
    expr: Optional[str] = None
    # every
    interval_seconds: Optional[int] = None
    # at — named at_datetime to avoid shadowing the stdlib datetime class
    at_datetime: Optional[str] = None


class CreateJobRequest(BaseModel):
    name: str = Field(..., min_length=1)
    description: str = ""
    job_type: Literal["agent_turn", "shell", "builtin"]
    schedule: ScheduleSpec
    payload: dict[str, Any]
    enabled: bool = True


class PatchJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = None
    description: Optional[str] = None
    schedule: Optional[ScheduleSpec] = None
    payload: Optional[dict[str, Any]] = None
    enabled: Optional[bool] = None


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------


def _validate_schedule(spec: ScheduleSpec) -> None:
    """Raise HTTPException 422 if the schedule spec is invalid."""
    if spec.kind == "cron":
        if not spec.expr:
            raise HTTPException(status_code=422, detail="schedule.expr is required for cron kind")
        from croniter import croniter

        if not croniter.is_valid(spec.expr):
            raise HTTPException(status_code=422, detail=f"Invalid cron expression: {spec.expr!r}")
    elif spec.kind == "every":
        if not spec.interval_seconds or spec.interval_seconds <= 0:
            raise HTTPException(
                status_code=422,
                detail="schedule.interval_seconds must be a positive integer for every kind",
            )
        if spec.interval_seconds < 60:
            raise HTTPException(
                status_code=422,
                detail="interval_seconds must be >= 60",
            )
    elif spec.kind == "at":
        if not spec.at_datetime:
            raise HTTPException(
                status_code=422, detail="schedule.at_datetime is required for at kind"
            )
        try:
            datetime.fromisoformat(spec.at_datetime.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"Invalid datetime format: {exc}") from exc


def _schedule_spec_to_dict(spec: ScheduleSpec) -> dict[str, Any]:
    # Keep at_datetime as the storage key — round-trip fidelity with the Pydantic model.
    # compute_next_run reads schedule["at_datetime"] for the "at" kind.
    return {k: v for k, v in spec.model_dump().items() if v is not None}


def _compute_initial_next_run(spec: ScheduleSpec) -> Optional[str]:
    """Compute the initial next_run timestamp for a new job."""
    now = datetime.now(timezone.utc)
    schedule_dict = _schedule_spec_to_dict(spec)
    next_dt = compute_next_run(schedule_dict, now)
    return next_dt.isoformat() if next_dt else None


# ------------------------------------------------------------------
# Routes
# ------------------------------------------------------------------


@router.get("/api/scheduled-jobs")
async def list_scheduled_jobs(
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> JSONResponse:
    """Return all scheduled jobs for the authenticated user."""
    caller_user_id = _server._resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    store = _get_store()
    jobs = await _server.run_blocking(store.list_jobs, caller_user_id)
    return JSONResponse({"data": jobs})


@router.post("/api/scheduled-jobs", status_code=201)
async def create_scheduled_job(
    req: CreateJobRequest,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> JSONResponse:
    """Create a new scheduled job."""
    caller_user_id = _server._resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    _validate_schedule(req.schedule)
    job_id = uuid.uuid4().hex[:12]
    next_run = _compute_initial_next_run(req.schedule)
    meta: dict[str, Any] = {
        "job_id": job_id,
        "user_id": caller_user_id,
        "name": req.name,
        "description": req.description,
        "job_type": req.job_type,
        "schedule": _schedule_spec_to_dict(req.schedule),
        "enabled": req.enabled,
        "payload": req.payload,
        "next_run": next_run,
    }
    store = _get_store()
    await _server.run_blocking(store.create_job, job_id, meta)
    logger.info(
        "scheduled_job_created_via_api",
        extra={"job_id": job_id, "user_id": caller_user_id},
    )
    if req.job_type == "shell":
        logger.warning(
            "shell_job_created",
            extra={
                "user_id": caller_user_id,
                "job_id": job_id,
                "command": req.payload.get("command", "")[:100],
            },
        )
    return JSONResponse({"job_id": job_id, "next_run": next_run}, status_code=201)


@router.patch("/api/scheduled-jobs/{job_id}")
async def patch_scheduled_job(
    req: PatchJobRequest,
    job_id: str = _JOB_ID_PATH,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> JSONResponse:
    """Update one or more fields on an existing scheduled job."""
    caller_user_id = _server._resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    store = _get_store()
    existing = await _server.run_blocking(store.get_job, job_id, caller_user_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"Job {job_id!r} not found")
    updates: dict[str, Any] = {}
    if req.name is not None:
        updates["name"] = req.name
    if req.description is not None:
        updates["description"] = req.description
    if req.payload is not None:
        updates["payload"] = req.payload
    if req.enabled is not None:
        updates["enabled"] = req.enabled
    if req.schedule is not None:
        _validate_schedule(req.schedule)
        updates["schedule"] = _schedule_spec_to_dict(req.schedule)
        next_run = _compute_initial_next_run(req.schedule)
        updates["next_run"] = next_run
    updated = await _server.run_blocking(store.update_job, job_id, caller_user_id, updates)
    return JSONResponse(updated)


@router.delete("/api/scheduled-jobs/{job_id}", status_code=204)
async def delete_scheduled_job(
    job_id: str = _JOB_ID_PATH,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> None:
    """Delete a scheduled job and its run history."""
    caller_user_id = _server._resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    store = _get_store()
    existing = await _server.run_blocking(store.get_job, job_id, caller_user_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"Job {job_id!r} not found")
    await _server.run_blocking(store.delete_job, job_id, caller_user_id)


@router.post("/api/scheduled-jobs/{job_id}/run", status_code=202)
async def run_scheduled_job_now(
    job_id: str = _JOB_ID_PATH,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> JSONResponse:
    """Trigger a scheduled job immediately (outside its schedule)."""
    caller_user_id = _server._resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    store = _get_store()
    job = await _server.run_blocking(store.get_job, job_id, caller_user_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job {job_id!r} not found")
    scheduler = _get_scheduler()
    run_record = await scheduler.trigger(job)
    return JSONResponse(
        {"run_id": run_record["run_id"], "status": run_record["status"]}, status_code=202
    )


@router.get("/api/scheduled-jobs/{job_id}/runs")
async def get_scheduled_job_runs(
    job_id: str = _JOB_ID_PATH,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> JSONResponse:
    """Return the run history for a scheduled job, newest-first."""
    caller_user_id = _server._resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    store = _get_store()
    job = await _server.run_blocking(store.get_job, job_id, caller_user_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job {job_id!r} not found")
    runs = await _server.run_blocking(store.get_runs, job_id, caller_user_id)
    return JSONResponse({"data": runs})
