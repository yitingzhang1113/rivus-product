"""Rivus-server proxy routes for compute-worker APIs (ADR-021).

Endpoint paths:
  POST /api/compute-eval/dispatch
  GET  /api/compute-jobs/{job_id}/status

The Rivus server owns authenticated dispatch/status proxying. It derives caller
identity and forwards to the compute worker with an internal service token.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
from fastapi import APIRouter, Header, HTTPException, Path
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from rivus.agent.dispatch_proposals import (
    GENERATED_ALPHA_FAMILY_PREFIX,
    proposal_from_dispatch_eval,
    proposal_payload_has_entries,
)
from rivus.alpha_eval_metrics import ALPHA_EVAL_RESULT_KEYS
from rivus.dispatch_rejection import dispatch_rejection_detail, parse_dispatch_rejection
from rivus.internal_service_client import (
    async_internal_service_request,
    internal_service_request,
    internal_worker_headers,
)
from rivus.preflight.admission import AdmissionGate, PreflightBlockedError
from rivus.preflight.dispatch import EvaluatorNotFoundError
from rivus.preflight.models import Artifact
from rivus.preflight.partitions import ACTOR_PREFLIGHT_SERVICE, VALIDATION
from rivus.preflight.registry import get_builtin_spec
from rivus.research_period import resolve_research_period
from rivus.research_period_request import (
    RequestedResearchWindow,
    ResearchLaunch,
    ResearchPhase,
    ResearchWindowRequestError,
    validate_requested_research_window,
)

# Job-id path constraint — mirrors _RC_ID_PATH in server.py.
# Applied at the FastAPI layer so malformed IDs are rejected before handler code runs,
# preventing path-segment injection into the outbound worker URL.
_JOB_ID_PATH = Path(..., pattern=r"^[A-Za-z0-9_-]{1,64}$")

logger = logging.getLogger("rivus.routes.compute_worker")
router = APIRouter()

_EVAL_RESULT_KEYS = set(ALPHA_EVAL_RESULT_KEYS)
_COMPUTE_DISPATCH_PROXY_TIMEOUT_S = float(
    os.environ.get("RIVUS_COMPUTE_DISPATCH_PROXY_TIMEOUT_S", "30.0")
)


def _server_module():
    import rivus.server as _server

    return _server


class EvalDispatchBody(BaseModel):
    model_config = ConfigDict(extra="allow")

    alpha_family: str
    universe: list[str]
    prediction_universes: list[dict[str, Any]] = Field(default_factory=list)
    is_start: str
    is_end: str
    campaign_id: str
    loop_num: int
    worldview_id: Optional[str] = None
    session_dir: Optional[str] = None
    oos_start: Optional[str] = None
    oos_end: Optional[str] = None
    alpha_source_ref: Optional[str] = None
    admission_phase: bool = False
    bar_frequency: str
    alpha_criteria: Optional[dict[str, Any]] = None
    alpha_metric_source_refs: list[str] = Field(default_factory=list)
    required_fields: list[str] = Field(default_factory=list)
    signal_transform: Optional[str] = None
    skip_is_eval: bool = False
    reused_is_metrics: Optional[dict[str, Any]] = None


def _internal_worker_headers() -> dict[str, str]:
    headers = internal_worker_headers()
    if not headers:
        raise HTTPException(status_code=503, detail="Internal worker token is not configured")
    return headers


def _campaign_preflight_artifact_ref(req: EvalDispatchBody) -> str:
    if req.alpha_source_ref:
        return req.alpha_source_ref
    raw = json.dumps(
        {
            "alpha_family": req.alpha_family,
            "campaign_id": req.campaign_id,
            "loop_num": req.loop_num,
            "is_start": req.is_start,
            "is_end": req.is_end,
            "worldview_id": req.worldview_id,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return f"campaign-alpha:{req.campaign_id}:{req.loop_num}:{digest}"


def _campaign_preflight_idempotency_key(req: EvalDispatchBody, user_id: str) -> str:
    raw = json.dumps(
        {
            "schema_version": "campaign-dispatch-preflight-idempotency/v2",
            "user_id": user_id,
            "evaluator_name": "alpha_eval",
            "evaluator_version": "v1",
            "data_partition": VALIDATION,
            "admission_phase": req.admission_phase,
            "alpha_family": req.alpha_family,
            "universe": req.universe,
            "prediction_universes": req.prediction_universes,
            "is_start": req.is_start,
            "is_end": req.is_end,
            "campaign_id": req.campaign_id,
            "loop_num": req.loop_num,
            "worldview_id": req.worldview_id,
            "session_dir": req.session_dir,
            "oos_start": req.oos_start,
            "oos_end": req.oos_end,
            "alpha_source_ref": req.alpha_source_ref,
            "bar_frequency": req.bar_frequency,
            "alpha_metric_source_refs": sorted(set(req.alpha_metric_source_refs)),
            "required_fields": sorted(set(req.required_fields)),
            "signal_transform": req.signal_transform,
            "skip_is_eval": bool(req.skip_is_eval),
            # reused_is_metrics is payload, not identity: the same candidate's
            # IS scalars can be rewritten after a mining re-run, and hashing
            # them would mint a new preflight key for the same admission job.
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"campaign-dispatch:v1:{digest}"


class _CampaignAdmissionOnlyDb:
    """Minimal Preflight DB adapter for environments without Preflight Postgres.

    Campaign compute dispatch only needs admission checks before worker dispatch.
    Durable Preflight run/result persistence remains Postgres-owned; AWS staging
    currently runs with DynamoDB job storage and no POSTGRES_DSN.
    """

    def __init__(self) -> None:
        self._artifacts: dict[str, Artifact] = {}
        self._preflight_reports: dict[str, Any] = {}

    def get_artifact(self, artifact_id: str) -> Artifact | None:
        return self._artifacts.get(artifact_id)

    def insert_artifact(self, artifact: Artifact) -> None:
        self._artifacts[artifact.artifact_id] = artifact

    def get_evaluator_spec(self, name: str, version: str) -> dict[str, Any] | None:
        spec = get_builtin_spec(name, version)
        if spec is None:
            return None
        return asdict(spec)

    def get_idempotency_key(self, key: str) -> None:
        _ = key
        return None

    def insert_preflight_report(self, report: Any) -> None:
        self._preflight_reports[report.preflight_report_id] = report


def _artifact_from_source_ref(req: EvalDispatchBody, *, user_id: str) -> Artifact | None:
    if not req.alpha_source_ref:
        return None
    try:
        from rivus.alpha_source_store import read_alpha_source_version_metadata

        source = read_alpha_source_version_metadata(source_ref=req.alpha_source_ref)
    except FileNotFoundError:
        return None
    now = datetime.now(timezone.utc).isoformat()
    provenance = {
        "source": "campaign_alpha_source_ref",
        "campaign_id": req.campaign_id,
        "loop_num": req.loop_num,
        "alpha_family": req.alpha_family,
        "worldview_id": req.worldview_id,
        "source_ref": req.alpha_source_ref,
        "source_version_id": source.get("version_id"),
        "source_code_hash": source.get("code_hash"),
    }
    return Artifact(
        artifact_id=req.alpha_source_ref,
        artifact_type=str(source.get("artifact_type") or "alpha_source_ref"),
        created_at=str(source.get("created_at") or now),
        created_by=str(source.get("user_id") or user_id),
        storage_uri=str(
            source.get("object_key") or source.get("code_object_key") or req.alpha_source_ref
        ),
        content_hash=str(
            source.get("code_hash")
            or hashlib.sha256(req.alpha_source_ref.encode("utf-8")).hexdigest()
        ),
        data_partition_id=VALIDATION,
        visibility="private",
        provenance=json.dumps(provenance, sort_keys=True, separators=(",", ":")),
    )


def _ensure_catalog_preflight_artifact(
    db_proxy: Any,
    *,
    req: EvalDispatchBody,
    user_id: str,
) -> None:
    artifact_id = _campaign_preflight_artifact_ref(req)
    if db_proxy.get_artifact(artifact_id) is not None:
        return
    source_artifact = _artifact_from_source_ref(req, user_id=user_id)
    if source_artifact is not None:
        db_proxy.insert_artifact(source_artifact)
        return
    if req.alpha_source_ref:
        return
    now = datetime.now(timezone.utc).isoformat()
    content_hash = hashlib.sha256(artifact_id.encode("utf-8")).hexdigest()
    artifact = Artifact(
        artifact_id=artifact_id,
        artifact_type="alpha_family_candidate",
        created_at=now,
        created_by=user_id,
        storage_uri=artifact_id,
        content_hash=content_hash,
        data_partition_id=VALIDATION,
        visibility="private",
        provenance=json.dumps(
            {
                "source": "campaign_compute_dispatch",
                "campaign_id": req.campaign_id,
                "loop_num": req.loop_num,
                "alpha_family": req.alpha_family,
                "worldview_id": req.worldview_id,
            },
            sort_keys=True,
            separators=(",", ":"),
        ),
    )
    db_proxy.insert_artifact(artifact)


def _dispatch_admission_only(
    *,
    compute_worker_url: str,
    user_id: str,
    req: EvalDispatchBody,
    ic_kwargs: dict[str, Any],
) -> dict[str, object]:
    db_proxy = _CampaignAdmissionOnlyDb()
    artifact_ref = _campaign_preflight_artifact_ref(req)
    _ensure_catalog_preflight_artifact(db_proxy, req=req, user_id=user_id)
    report = AdmissionGate().run(
        db=db_proxy,
        dsn=None,
        artifact_id=artifact_ref,
        evaluator_name="alpha_eval",
        evaluator_version="v1",
        data_partition=VALIDATION,
        idempotency_key=_campaign_preflight_idempotency_key(req, user_id),
        actor_role=ACTOR_PREFLIGHT_SERVICE,
    )
    db_proxy.insert_preflight_report(report)
    if report.status == "blocked":
        raise PreflightBlockedError(report)
    job_id = _dispatch_eval_via_worker_proxy(
        compute_worker_url=compute_worker_url,
        user_id=user_id,
        evaluator_name="alpha_eval",
        ic_kwargs=ic_kwargs,
    )
    return {
        "eval_job_id": None,
        "external_job_id": job_id,
        "status": "queued",
        "idempotent": False,
        "workspace_lease_id": None,
        "evaluator_spec_id": report.evaluator_spec_id,
        "preflight_persistence": "disabled_no_postgres_dsn",
    }


def _preflight_blocked_detail(exc: PreflightBlockedError) -> dict[str, object]:
    report = exc.report
    return {
        "error": "preflight_blocked",
        "preflight_report": {
            "preflight_report_id": report.preflight_report_id,
            "status": report.status,
            "blockers": list(report.blockers),
            "warnings": list(report.warnings),
        },
    }


def _dispatch_eval_via_worker_proxy(
    *,
    compute_worker_url: str,
    user_id: str,
    evaluator_name: str,
    ic_kwargs: dict[str, Any] | None,
) -> str:
    if evaluator_name != "alpha_eval":
        raise NotImplementedError(
            f"Compute worker proxy dispatch only supports alpha_eval, got {evaluator_name!r}"
        )
    if ic_kwargs is None:
        raise ValueError("ic_kwargs is required for alpha_eval compute worker dispatch")

    body = dict(ic_kwargs)
    body["user_id"] = user_id
    try:
        resp = internal_service_request(
            httpx.post,
            f"{compute_worker_url}/compute-eval/dispatch",
            base_url=compute_worker_url,
            json=body,
            headers=_internal_worker_headers(),
            timeout=_COMPUTE_DISPATCH_PROXY_TIMEOUT_S,
        )
    except httpx.TimeoutException as exc:
        logger.warning(
            "compute_eval_dispatch_proxy_timeout",
            extra={
                "user_id": user_id,
                "timeout_s": _COMPUTE_DISPATCH_PROXY_TIMEOUT_S,
                "error": str(exc),
            },
        )
        raise HTTPException(
            status_code=504,
            detail=(
                "DISPATCH_TRANSPORT_TIMEOUT: compute worker did not return a "
                "dispatch response within "
                f"{_COMPUTE_DISPATCH_PROXY_TIMEOUT_S:.1f}s; no job_id was confirmed"
            ),
        ) from exc
    except httpx.HTTPError as exc:
        logger.warning(
            "compute_eval_dispatch_proxy_error",
            extra={"user_id": user_id, "error": str(exc)},
        )
        raise RuntimeError(f"DISPATCH_TRANSPORT_ERROR: {exc}") from exc

    if resp.status_code >= 400:
        forwarded = parse_dispatch_rejection(_decode_json_text(resp.text))
        if forwarded is not None:
            rejection_class, message = forwarded
            raise HTTPException(
                status_code=resp.status_code,
                detail=dispatch_rejection_detail(message, rejection_class),
            )
        raise HTTPException(  # legacy path: bodies that carry no structured envelope
            status_code=resp.status_code,
            detail=f"Compute worker returned {resp.status_code}: {resp.text[:500]}",
        )

    data = resp.json()
    job_id = data.get("job_id")
    if not job_id:
        raise ValueError("Compute worker dispatch response missing job_id")
    return str(job_id)


def _decode_json_text(text: str) -> Any:
    """Decode a foreign process's HTTP response body as JSON, or ``None`` on failure.

    Justified try/except (ADR-137): ``text`` is a compute worker's raw HTTP body,
    non-deterministic I/O from another process -- not a value this codebase controls.
    """
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _append_alpha_compute_dispatch_event(
    srv,
    *,
    req: EvalDispatchBody,
    job_id: str,
) -> None:
    campaign_id = req.campaign_id
    try:
        store = srv._get_job_store()
        store.get_autoresearch_meta(campaign_id)
        event = {
            "event": "compute_dispatched",
            "job_id": job_id,
            "alpha_family": req.alpha_family,
            "is_start": req.is_start,
            "is_end": req.is_end,
            "oos_start": req.oos_start,
            "oos_end": req.oos_end,
        }
        if req.alpha_source_ref:
            event["alpha_source_ref"] = req.alpha_source_ref
        event["loop"] = req.loop_num
        store.append_autoresearch_event(campaign_id, event)
    except (
        Exception
    ) as exc:  # noqa: BLE001 - dispatch already succeeded; event is diagnostic/read-model state
        logger.warning(
            "alpha_compute_dispatch_event_append_failed",
            extra={"campaign_id": campaign_id, "job_id": job_id, "error": str(exc)},
        )


def _dispatch_should_persist_generated_proposal(req: EvalDispatchBody) -> bool:
    alpha_family = str(req.alpha_family or "").strip()
    return alpha_family.startswith(GENERATED_ALPHA_FAMILY_PREFIX) or bool(
        str(req.alpha_source_ref or "").strip()
    )


def _persist_dispatch_proposal_if_missing(
    srv: Any,
    *,
    req: EvalDispatchBody,
    job_id: str,
) -> None:
    if not _dispatch_should_persist_generated_proposal(req):
        return
    campaign_id = req.campaign_id
    event = {"job_id": job_id, "alpha_family": req.alpha_family}
    proposal = proposal_from_dispatch_eval(req.model_dump(), event)
    if proposal is None:
        return
    try:
        store = srv._get_job_store()
        store.get_autoresearch_meta(campaign_id)
        existing = store.get_autoresearch_loop_proposals(campaign_id, req.loop_num)
        if proposal_payload_has_entries(existing):
            return
        proposals = [proposal]
        store.write_autoresearch_loop_proposals(campaign_id, req.loop_num, proposals)
        store.append_autoresearch_event(
            campaign_id,
            {
                "event": "proposals",
                "loop": req.loop_num,
                "count": len(proposals),
                "proposals": proposals,
                "source": "dispatch_eval_fallback",
            },
        )
    except (
        Exception
    ) as exc:  # noqa: BLE001 - dispatch already succeeded; completion guard surfaces misses.
        logger.warning(
            "alpha_compute_dispatch_proposal_fallback_failed",
            extra={"campaign_id": campaign_id, "job_id": job_id, "error": str(exc)},
        )


def _apply_universe_asof_to_dispatch_body(body: dict[str, object]) -> None:
    """Filter the eval-dispatch universe to instruments tradeable at the IS start.

    Survivorship-safe seam for agent-supplied IC-eval universes: the
    ``dispatch_eval`` MCP tool (rivus/mcp/tools_research.py) forwards a raw
    universe to this server proxy, which owns the catalog store. Before the
    universe reaches the compute worker it is filtered through
    ``resolve_universe_asof`` keyed at the eval-window start (``is_start``), so a
    delisted or not-yet-listed instrument is excluded and a missing equity
    listing date fails loud (HTTP 422) rather than running survivorship-biased.

    Prediction-market universes are resolved at runtime by the runner and carry
    no listing truth, so a body with a non-empty ``prediction_universes`` and an
    empty ``universe`` is left untouched. ``body`` is mutated in place.
    """
    universe = body.get("universe")
    if not isinstance(universe, list) or not universe:
        return
    is_start = body.get("is_start")
    if not isinstance(is_start, str) or not is_start:
        raise HTTPException(
            status_code=422,
            detail="is_start is required to resolve a survivorship-safe eval universe",
        )
    from rivus.catalog.api import resolve_universe_asof
    from rivus_core.catalog.universe_asof import MissingListingDateError

    try:
        as_of = datetime.fromisoformat(is_start).date()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"is_start must be an ISO date: {exc}") from exc
    try:
        body["universe"] = resolve_universe_asof([str(i) for i in universe], as_of)
    except MissingListingDateError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"eval universe instrument not in the catalog: {exc}",
        ) from exc


async def _body_with_resolved_worldview_id(
    srv, req: EvalDispatchBody, user_id: str
) -> tuple[dict[str, object], dict[str, Any] | None]:
    """Resolve the dispatch body's worldview and return the record alongside it.

    The worldview record is read once and returned so the caller can run the
    ADR-099 Rule 2(a) window check against the same record that supplied
    ``alpha_criteria`` — two reads could otherwise see two different versions.
    """
    body = req.model_dump(
        include=set(EvalDispatchBody.model_fields),
        exclude_none=True,
    )
    body.pop("admission_phase", None)
    if not body.get("worldview_id"):
        campaign_id = str(req.campaign_id or "")
        if not campaign_id:
            return body, None
        meta = await srv.run_blocking(
            lambda: srv._get_job_store().get_autoresearch_meta(campaign_id)
        )
        if isinstance(meta, dict) and meta.get("worldview_id"):
            body["worldview_id"] = meta.get("worldview_id")
    if not body.get("worldview_id"):
        return body, None
    worldview_id = str(body["worldview_id"])

    def _load_detail() -> dict[str, Any] | None:
        from rivus.worldviews import load_worldview_detail

        detail = load_worldview_detail(worldview_id, user_id=user_id)
        return detail if isinstance(detail, dict) else None

    detail = await srv.run_blocking(_load_detail)
    if (
        detail is not None
        and "alpha_criteria" not in body
        and isinstance(detail.get("alpha_criteria"), dict)
    ):
        body["alpha_criteria"] = detail["alpha_criteria"]
    return body, detail


def _validate_eval_window_against_contract(
    worldview_detail: dict[str, Any] | None,
    req: EvalDispatchBody,
) -> None:
    """ADR-099 Rule 2(a) at the eval-dispatch boundary.

    Runs before the resource reservation and before anything reaches the compute
    worker, so an out-of-contract eval never consumes a slot. The IS window is
    always checked; the OOS window is checked when ``admission_phase`` — the
    shape gate above has already rejected OOS dates without it.

    A dispatch whose worldview record does not resolve carries no declaration to
    check against and is left alone: this proxy also serves internal dispatches
    that carry no ``worldview_id`` at all, and the campaign-launch route
    (``launch_autoresearch``) is where an unresolvable ``worldview_id`` is
    rejected outright.
    """
    if worldview_detail is None:
        return
    try:
        declared = resolve_research_period(worldview_detail)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    for requested_window in (
        RequestedResearchWindow(
            launch=ResearchLaunch.EVAL_DISPATCH,
            phase=ResearchPhase.IS,
            start=req.is_start,
            end=req.is_end,
            required=True,
        ),
        RequestedResearchWindow(
            launch=ResearchLaunch.EVAL_DISPATCH,
            phase=ResearchPhase.OOS,
            start=req.oos_start,
            end=req.oos_end,
            required=req.admission_phase,
        ),
    ):
        try:
            validate_requested_research_window(declared, requested_window)
        except ResearchWindowRequestError as exc:
            raise HTTPException(status_code=422, detail=exc.detail) from exc


def _validate_worldview_data_contract(worldview_detail: dict[str, Any] | None) -> None:
    """ADR-099 Rule 2(b) at the eval-dispatch boundary.

    Runs immediately after the Rule 2(a) window check and before the resource
    reservation, so an eval against a worldview whose data contract is broken never
    consumes a slot. Same ``has_errors``-only rejection as the backtest and
    campaign-creation gates: WARNING findings are advisory and must not block.

    A dispatch whose worldview record does not resolve carries no contract to check
    — identical reasoning to :func:`_validate_eval_window_against_contract`, which
    this mirrors deliberately rather than folding the two into one function: they
    enforce two different ADR-099 rules against two different sources of truth (the
    request vs. the declaration; the declaration vs. the stores).

    ``bar_root`` stays ``None``: this route dispatches to the compute worker, which
    prewarms bars into its own per-job scratch downstream, so nothing is
    materialized here to measure.
    """
    if worldview_detail is None:
        return
    from rivus.worldview_contract import validate_worldview_contract

    report = validate_worldview_contract(worldview_detail)
    if report.has_errors:
        raise HTTPException(status_code=422, detail=report.render(errors_only=True))


async def _resolve_compute_dispatch_user_id(
    srv: Any,
    req: EvalDispatchBody,
    x_session_id: Optional[str],
    x_rivus_token: Optional[str],
) -> str:
    caller_user_id = srv._resolve_caller_user_id(x_session_id, x_rivus_token)
    if caller_user_id:
        return caller_user_id
    if x_rivus_token and srv._is_valid_internal_service_token(x_rivus_token):
        campaign_id = str(req.campaign_id or "")
        meta = await srv.run_blocking(
            lambda: srv._get_job_store().get_autoresearch_meta(campaign_id)
        )
        owner = meta.get("user_id") if isinstance(meta, dict) else None
        if isinstance(owner, str) and owner.strip():
            return owner.strip()
    raise HTTPException(status_code=401, detail="Authentication required")


def _resolve_compute_status_user_id(
    srv: Any,
    job_id: str,
    x_session_id: Optional[str],
    x_rivus_token: Optional[str],
    meta: dict[str, Any],
) -> str:
    caller_user_id = srv._resolve_caller_user_id(x_session_id, x_rivus_token)
    if caller_user_id:
        return caller_user_id
    if x_rivus_token and srv._is_valid_internal_service_token(x_rivus_token):
        owner = meta.get("user_id")
        if isinstance(owner, str) and owner.strip():
            return owner.strip()
    raise HTTPException(status_code=401, detail="Authentication required")


def _maybe_fail_campaign_for_compute_ic(
    job_id: str,
    meta: Optional[dict],
    job_error: Optional[str],
) -> None:
    """Compute-IC failures are proposal-scoped, not campaign-terminal.

    Kept as an explicit hook for the status path and regression tests: a failed
    candidate compute job should surface its own error but must not mutate the
    parent campaign into failed/interrupted.
    """
    _ = (job_id, meta, job_error)
    return None


def _eval_meta_updates_from_worker_status(data: dict) -> dict[str, object]:
    # ADR-100: ``pid`` is deliberately absent from this tuple and must never be
    # re-added. The compute worker's ``pid`` is a number in the WORKER's pid
    # namespace; the server does not own that process. Copying it into the
    # server-readable ``eval`` record would let ``server._cancel_job`` killpg —
    # and ``server._maybe_flip_zombie`` liveness-probe — a local pid that means
    # something entirely different here (or nothing at all, after recycling).
    updates: dict[str, object] = {}
    for key in (
        "status",
        "exit_code",
        "error",
        "finished_at",
        "phase",
        "batch_job_id",
        "log_group",
        "log_stream",
        "log_tail",
        "failure_stage",
        "failure_message",
    ):
        if key in data:
            updates[key] = data.get(key)
    result = data.get("result")
    if isinstance(result, dict):
        for key in _EVAL_RESULT_KEYS:
            if key in result:
                updates[key] = result.get(key)
    return updates


async def _persist_eval_meta_status(  # typed-product-ignore: persisted eval-job metadata boundary
    srv, job_id: str, data: dict, meta: dict[str, Any]
) -> None:
    updates = _eval_meta_updates_from_worker_status(data)
    if not updates:
        return
    try:
        await srv.run_blocking(lambda: srv._get_job_store().update_eval_meta(job_id, updates))
    except Exception as exc:  # noqa: BLE001 - status endpoint must stay available.
        logger.warning(
            "compute_eval_meta_status_update_failed",
            extra={"job_id": job_id, "status": updates.get("status"), "error": str(exc)},
        )
    srv._release_resource_job_if_terminal({**meta, **updates})


async def _mark_eval_meta_dispatched(
    srv,
    job_id: str,
    worldview_id: object,
    reservation_fields: dict[str, str],
) -> bool:
    updates = {"status": "running"}
    if worldview_id:
        updates["worldview_id"] = worldview_id
    updates.update(reservation_fields)
    try:
        await srv.run_blocking(lambda: srv._get_job_store().update_eval_meta(job_id, updates))
    except Exception as exc:  # noqa: BLE001 - dispatch already succeeded on the worker.
        logger.warning(
            "compute_eval_meta_dispatch_update_failed",
            extra={"job_id": job_id, "error": str(exc)},
        )
        return False
    return True


@router.post("/api/compute-eval/dispatch")
async def dispatch_eval(
    req: EvalDispatchBody,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> JSONResponse:
    """Authenticated eval dispatch proxy.

    Caller identity is resolved by the Rivus server and forwarded to the
    compute worker via the internal service token. The worker route never trusts
    caller-controlled ``user_id`` JSON.
    """
    srv = _server_module()
    caller_user_id = await _resolve_compute_dispatch_user_id(
        srv,
        req,
        _caller_session_id,
        _caller_rivus_token,
    )

    compute_worker_url = srv._get_compute_worker_url()
    if not compute_worker_url:
        raise HTTPException(status_code=503, detail="Compute worker URL not configured")
    if "alpha_family_code" in (req.model_extra or {}):
        raise HTTPException(
            status_code=422,
            detail=(
                "alpha_family_code is no longer accepted; submit code with "
                "submit_user_code and pass alpha_source_ref"
            ),
        )
    if (req.oos_start or req.oos_end) and not req.admission_phase:
        raise HTTPException(
            status_code=422,
            detail=(
                "oos_start/oos_end require admission_phase=true; normal alpha mining must "
                "dispatch IS-only jobs and reserve OOS for once-per-freeze admission"
            ),
        )
    body, worldview_detail = await _body_with_resolved_worldview_id(srv, req, caller_user_id)
    _validate_eval_window_against_contract(worldview_detail, req)
    _validate_worldview_data_contract(worldview_detail)
    _apply_universe_asof_to_dispatch_body(body)
    resolved_req = EvalDispatchBody.model_validate(body)
    postgres_dsn = os.environ.get("POSTGRES_DSN")
    reservation_fields: dict[str, str] = {}

    def _reserve_eval_resource_job(operation_id: str) -> None:
        nonlocal reservation_fields
        reservation = srv._reserve_resource_job(
            caller_user_id,
            srv.JobKind.EVAL,
            operation_id=f"eval:{operation_id}",
        )
        reservation_fields = srv._resource_job_reservation_fields(reservation)

    if postgres_dsn:

        def _dispatch_preflight() -> dict[str, object]:
            from rivus.preflight import db as preflight_db
            from rivus.preflight.dispatch import dispatch_eval as preflight_dispatch_eval
            from rivus.preflight.routes import _DsnDbProxy

            db_proxy = _DsnDbProxy(preflight_db, postgres_dsn)
            _ensure_catalog_preflight_artifact(
                db_proxy,
                req=resolved_req,
                user_id=caller_user_id,
            )
            return preflight_dispatch_eval(
                db=db_proxy,
                dsn=postgres_dsn,
                user_id=caller_user_id,
                artifact_ref=_campaign_preflight_artifact_ref(resolved_req),
                evaluator_name="alpha_eval",
                evaluator_version="v1",
                data_partition=VALIDATION,
                resource_policy={},
                idempotency_key=_campaign_preflight_idempotency_key(resolved_req, caller_user_id),
                actor_role=ACTOR_PREFLIGHT_SERVICE,
                ic_kwargs=body,
                before_dispatch=_reserve_eval_resource_job,
                alpha_eval_dispatcher=lambda user_id, evaluator_name, ic_kwargs: (
                    _dispatch_eval_via_worker_proxy(
                        compute_worker_url=compute_worker_url,
                        user_id=user_id,
                        evaluator_name=evaluator_name,
                        ic_kwargs=ic_kwargs,
                    )
                ),
            )

    else:
        _reserve_eval_resource_job(uuid.uuid4().hex)

        def _dispatch_preflight() -> dict[str, object]:
            return _dispatch_admission_only(
                compute_worker_url=compute_worker_url,
                user_id=caller_user_id,
                req=resolved_req,
                ic_kwargs=body,
            )

    try:
        preflight_result = await srv.run_blocking(_dispatch_preflight)
    except PreflightBlockedError as exc:
        srv._release_resource_job_from_meta(reservation_fields)
        raise HTTPException(status_code=422, detail=_preflight_blocked_detail(exc)) from exc
    except EvaluatorNotFoundError as exc:
        srv._release_resource_job_from_meta(reservation_fields)
        raise HTTPException(
            status_code=422,
            detail={"error": "evaluator_not_found", "message": str(exc)},
        ) from exc
    except RuntimeError as exc:
        srv._release_resource_job_from_meta(reservation_fields)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except HTTPException:
        srv._release_resource_job_from_meta(reservation_fields)
        raise

    job_id = preflight_result.get("external_job_id") or preflight_result.get("eval_job_id")
    data = {
        "job_id": job_id,
        "eval_job_id": preflight_result.get("eval_job_id"),
        "external_job_id": preflight_result.get("external_job_id"),
        "status": preflight_result["status"],
        "idempotent": preflight_result["idempotent"],
        "workspace_lease_id": preflight_result.get("workspace_lease_id"),
        "evaluator_spec_id": preflight_result.get("evaluator_spec_id"),
        "preflight_persistence": preflight_result.get("preflight_persistence"),
    }
    if job_id:
        await srv.run_blocking(
            lambda: srv._get_job_store().remember_eval_job_owner(str(job_id), caller_user_id)
        )
        marked = await _mark_eval_meta_dispatched(
            srv,
            str(job_id),
            body.get("worldview_id"),
            reservation_fields,
        )
        if not marked:
            await srv.run_blocking(srv._terminate_job_on_owning_surface, "eval", str(job_id))
            srv._release_resource_job_from_meta(reservation_fields)
            raise HTTPException(
                status_code=502,
                detail="Compute eval job dispatched but reservation metadata could not be persisted",
            )
        await srv.run_blocking(
            _persist_dispatch_proposal_if_missing,
            srv,
            req=req,
            job_id=str(job_id),
        )
        await srv.run_blocking(
            _append_alpha_compute_dispatch_event,
            srv,
            req=req,
            job_id=str(job_id),
        )
    return JSONResponse(content=data)


@router.get("/api/compute-jobs/{job_id}/status")
async def get_compute_job_status(
    job_id: str = _JOB_ID_PATH,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> JSONResponse:
    """Return the current status of a compute job.

    Queries the compute worker registry for job status and returns it along
    with any available result data.
    """
    srv = _server_module()
    # Ownership check: verify the caller owns this job before proxying to the
    # worker — prevents cross-tenant reads of result/error fields (IDOR).
    meta = await srv.run_blocking(lambda: srv._get_job_store().get_eval_meta(job_id))
    if meta is None:
        raise HTTPException(status_code=404, detail=f"Compute job {job_id!r} not found")
    caller_user_id = _resolve_compute_status_user_id(
        srv,
        job_id,
        _caller_session_id,
        _caller_rivus_token,
        meta,
    )
    if not srv._ownership_check_read(caller_user_id, meta.get("user_id")):
        raise HTTPException(status_code=403, detail="Caller cannot read this compute job")

    compute_worker_url = srv._get_compute_worker_url()
    if not compute_worker_url:
        raise HTTPException(status_code=503, detail="Compute worker URL not configured")

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await async_internal_service_request(
                client.get,
                f"{compute_worker_url}/jobs/{job_id}",
                base_url=compute_worker_url,
                headers=_internal_worker_headers(),
            )
    except httpx.HTTPError as exc:
        logger.warning(
            "compute_job_status_fetch_error",
            extra={"job_id": job_id, "error": str(exc)},
        )
        raise HTTPException(
            status_code=502, detail=f"Error fetching compute job status: {exc}"
        ) from exc

    if resp.status_code == 404:
        raise HTTPException(status_code=404, detail=f"Compute job {job_id!r} not found")

    if resp.status_code >= 400:
        raise HTTPException(
            status_code=resp.status_code,
            detail=f"Compute worker returned {resp.status_code}",
        )

    data = resp.json()
    new_status = data.get("status", "unknown")
    await _persist_eval_meta_status(srv, job_id, data, meta)

    # Update associated Preflight EvalResult row if job is terminal
    if new_status in ("complete", "completed", "failed", "succeeded"):
        postgres_dsn = os.environ.get("POSTGRES_DSN")
        if postgres_dsn:
            from datetime import datetime, timezone

            now_iso = datetime.now(timezone.utc).isoformat()
            try:
                from rivus.preflight import db as preflight_db

                preflight_db.upsert_eval_result_by_job(
                    postgres_dsn,
                    job_id,
                    status=new_status,
                    finished_at=now_iso,
                )
            except (
                Exception
            ):  # noqa: BLE001 — external/indeterministic call; do not fail status response
                logger.warning("preflight_eval_result_update_failed", extra={"job_id": job_id})

    return JSONResponse(
        content={
            "job_id": job_id,
            "trace_id": meta.get("trace_id"),
            "status": new_status,
            "result": data.get("result"),
            "error": data.get("error"),
            "exit_code": data.get("exit_code"),
            "batch_job_id": data.get("batch_job_id"),
            "log_group": data.get("log_group"),
            "log_stream": data.get("log_stream"),
            "log_tail": data.get("log_tail"),
            "failure_stage": data.get("failure_stage"),
            "failure_message": data.get("failure_message"),
        }
    )
