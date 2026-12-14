"""Research, campaigns, alpha-pool, and findings routes for the Rivus server.

Endpoint paths: ``/research``, ``/api/research/*``, ``/alpha-pool``,
``/api/alpha-pool``, ``/wiki/findings``.

Handlers reference server-level helpers, models, and singletons via the
``rivus.server`` module object (``_server``) at call time. This preserves the
historical ``monkeypatch.setattr(rivus.server, "X", ...)`` behaviour the
test-suite relies on and avoids an import cycle.
"""

from __future__ import annotations

import asyncio
import csv
import datetime
import functools
import json
import logging
import os
import re
import subprocess
import time
import uuid
from collections.abc import Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass
from dataclasses import field as dataclass_field
from pathlib import Path
from typing import Any, Final, Optional

import httpx
from fastapi import APIRouter, Header, HTTPException, Query

from rivus.agent.alpha_launch_preflight import evaluate_alpha_launch_preflight
from rivus.agent.alpha_mining_details import (
    proposal_detail_fields as _proposal_detail_fields,
)
from rivus.agent.alpha_mining_details import (
    strip_source_bodies as _strip_source_bodies,
)
from rivus.agent.campaign import CampaignTerminalStatus
from rivus.agent.campaign_admission import _oos_admission_required
from rivus.agent.dispatch_proposals import proposal_payload_has_entries
from rivus.agent.loop_proposal_repeats import (
    CAMPAIGN_REPEAT_REJECTION_FIELD,
    all_proposals_are_repeats,
    prior_loop_alpha_ids,
    repeated_alpha_ids,
    structured_lineage_target,
)
from rivus.agent.metric_evidence import (
    IS_CORE_METRIC_EVIDENCE_FIELDS,
    IS_IC_BY_HORIZON_FIELD,
    OOS_CORE_METRIC_EVIDENCE_FIELDS,
    OOS_IC_BY_HORIZON_FIELD,
    has_is_metric_evidence,
    has_oos_metric_evidence,
    row_is_infra_retry_candidate,
)
from rivus.agent.oos_admission_state import (
    OOS_ADMISSION_STATE_ROW_FIELD,
    OosAdmissionPhase,
    OosAdmissionState,
    OosTerminalFailureClass,
)
from rivus.alpha_criteria import (
    COMPUTE_JOB_FAILED_VERDICTS,
    DEFAULT_ALPHA_CRITERIA,
    NEVER_DISPATCHED_VERDICTS,
    AlphaRejectionReason,
    CampaignComputeHealth,
    NoIcEvidenceVerdict,
    classify_alpha,
    divergence_gate_rejection_reason,
    rejection_flips_pool_status,
    resolve_canonical_alpha_id,
    resolve_min_coverage,
    resolve_min_ic_observations,
    sample_coverage_rejection_reason,
)
from rivus.alpha_eval_metrics import ALPHA_EVAL_RESULT_KEYS
from rivus.autoresearch_constants import (
    BATCH_TO_AUTORESEARCH_STATUS as _BATCH_TO_AUTORESEARCH_STATUS,
)
from rivus.autoresearch_constants import (
    CAMPAIGN_LAUNCH_LOCK_FLAG as _CAMPAIGN_LAUNCH_LOCK_FLAG,
)
from rivus.autoresearch_constants import (
    WORLDVIEW_ID_PATTERN as _WORLDVIEW_ID_PATTERN,
)
from rivus.campaign_driver_fencing import DRIVER_LEASE_TTL_SECONDS
from rivus.campaign_driver_session import DRIVER_HEARTBEAT_AT_FIELD, CampaignWriteRejection
from rivus.campaign_mode import (
    CAMPAIGN_LIVENESS_FIELD,
    CampaignLiveness,
    CampaignMode,
)
from rivus.campaign_quota import (
    CAMPAIGN_RESUME_AT_FIELD,
    CAMPAIGN_RESUME_ATTEMPTS_FIELD,
    CAMPAIGN_SUSPENSION_REASON_FIELD,
    MAX_SUSPENDED_RESUME_ATTEMPTS,
    PREWARM_ALPHA_EVAL_FAILURE_STAGE,
    SYMBOL_FORMAT_REJECTED_ERROR_FRAGMENT,
    CampaignSuspendedStatus,
    compute_failure_diagnostic_text,
    is_vendor_rate_limit_exhaustion,
)
from rivus.config import _RESERVED_USER_IDS
from rivus.field_data_feedback import compact_field_data_gaps, merge_field_data_gaps
from rivus.internal_service_client import (
    async_internal_service_request,
    internal_service_request,
)
from rivus.research_period import ResearchPeriod, resolve_research_period
from rivus.research_period_request import (
    RequestedResearchWindow,
    ResearchLaunch,
    ResearchPhase,
    ResearchWindowRequestError,
    validate_requested_research_window,
)
from rivus.research_request_models import (
    ML_SCORE_STRATEGY_KEY,
    AutoresearchRequest,
    CreateResearchFromMlModelRequest,
)
from rivus.routes.campaign_detail_read_model import (
    detail_loop_summary_for_status as _read_model_detail_loop_summary_for_status,
)
from rivus.routes.campaign_detail_read_model import (
    retarget_cached_campaign_detail as _read_model_retarget_cached_campaign_detail,
)
from rivus.routes.campaign_loop_read_model import (
    CampaignEventType,
)
from rivus.routes.campaign_loop_read_model import (
    apply_proposals_to_loop as _loop_read_model_apply_proposals_to_loop,
)
from rivus.routes.campaign_loop_read_model import (
    default_loop_stages as _loop_read_model_default_loop_stages,
)
from rivus.routes.campaign_loop_read_model import (
    derive_agent_campaign_activity_logs as _loop_read_model_derive_activity_logs,
)
from rivus.routes.campaign_loop_read_model import (
    pending_hypotheses_from_loops as _loop_read_model_pending_hypotheses_from_loops,
)
from rivus.status_constants import JobStatus
from rivus.worldviews import worldview_bar_frequency

logger = logging.getLogger("rivus.routes.research")
router = APIRouter()

STRATEGY_MODE_PAPER = "paper"
STRATEGY_STORAGE_REGISTRY = "strategy_registry"
STRATEGY_LIFECYCLE_MODE_FIELD = "lifecycle_mode"

# 15: hypothesis rows carry OOS_ADMISSION_STATE_ROW_FIELD (ADR-111), so details
# cached under 14 must be rebuilt rather than served without the field.
# 16: the detail carries ``compute_health`` (RV-campaign-compute-health-rollup-4e2a).
# The cache gate below is exact-equality, so without this bump a campaign whose
# detail was cached under 15 would keep serving WITHOUT the new key -- i.e. the
# "17/17 jobs died" campaign this rollup exists to surface would stay invisible
# on exactly the already-running campaigns that motivated it.
# 17: never-dispatched rows carry NEVER_DISPATCHED instead of REJECT_NO_METRICS
# (ADR-200). The verdict is re-derived on a cache MISS, but a HIT serves
# `cached_rows` straight to `_reconcile_terminal_campaign_status` (see below)
# without rebuilding, and the rebuild trigger is `has_pending_rows or not
# cached_rows` -- neither of which a legacy never-dispatched row satisfies. So
# without this bump, a campaign cached under 16 keeps its old spelling forever,
# `_all_hypotheses_never_dispatched` no longer matches it, and the reconciler
# falls through to the "accepted alpha target not reached" branch and DURABLY
# writes status=complete over what should be status=failed / "agent completed
# without dispatching compute IC jobs". That is an active corruption of exactly
# the campaigns this ADR exists to fix (RC-campaign-a086's detail is already
# cached under the old spelling), not a stale display.
_CAMPAIGN_DETAIL_SCHEMA_VERSION = 17
_CAMPAIGN_LOOP_FULL_SCAN_LIMIT = 5
_CAMPAIGN_LOOP_INITIAL_SCAN_LIMIT = 5
_CAMPAIGN_DETAIL_CACHE_TTL = 60
_CAMPAIGN_DETAIL_ACTIVE_CACHE_TTL = 2
_CAMPAIGN_LIST_DURABLE_TIMEOUT_S = 5.0
_CAMPAIGN_TRACE_EVENT_LIMIT = 50
_COMPUTE_JOB_ACTIVE_STATUSES: Final[frozenset[str]] = frozenset(
    {"queued", "running", "in_progress", "pending"}
)
_COMPUTE_JOB_COMPLETED_STATUSES: Final[frozenset[str]] = frozenset(
    {"complete", "completed", "succeeded"}
)
_COMPUTE_JOB_STALE_TERMINAL_STATUSES: Final[frozenset[str]] = frozenset(
    {"cancelled", "interrupted"}
)
_COMPUTE_JOB_FAILED_TERMINAL_STATUSES: Final[frozenset[str]] = frozenset(
    {"failed", "error", "timeout"}
)
_COMPUTE_JOB_MATCH_STALE_STATUS_BUCKET: Final[int] = 0
_COMPUTE_JOB_MATCH_UNKNOWN_STATUS_BUCKET: Final[int] = 1
_COMPUTE_JOB_MATCH_FRESH_STATUS_BUCKET: Final[int] = 2
_COMPUTE_JOB_MATCH_TIMESTAMP_FIELDS: Final[tuple[str, ...]] = (
    "finished_at",
    "updated_at",
    "started_at",
    "created_at",
)
# ADR-171: derived from the driver lease TTL, not an independent number. A sweep
# that fires faster than the lease can expire would burn a dispatch on every pass
# that _claim_campaign_driver_epoch is then guaranteed to refuse.
_AGENT_CAMPAIGN_LIVENESS_GRACE_S = float(
    os.environ.get("RIVUS_AGENT_CAMPAIGN_LIVENESS_GRACE_S", str(DRIVER_LEASE_TTL_SECONDS))
)
_CAMPAIGN_LIST_DURABLE_EXECUTOR = ThreadPoolExecutor(
    max_workers=2,
    thread_name_prefix="campaign-list-durable",
)
_REQUIRED_ALPHA_LOGIC_FIELDS = {
    "formula": str,
    "inputs": list,
    "transforms": list,
    "parameters": dict,
    "direction": str,
    "implementation_notes": str,
    "guards": list,
    "scope": str,
}


def _validate_ml_campaign_loop1_window(
    worldview_id: str, worldview_detail: dict[str, Any], max_days: int | None
) -> None:
    """Fail fast when loop 1's bounded ML experiment cannot fit the worldview window.

    The ML campaign prompt always seeds loop 1 from training-readiness'
    suggested label template, which uses the shared server defaults plus the
    worldview's feature lookback + bar frequency. Reject the launch before we
    persist a ``running`` campaign row when that first bounded experiment is
    structurally impossible.

    ``max_days is None`` means unbounded — there is no bounded window to check.
    """
    if max_days is None:
        return

    try:
        period = resolve_research_period(worldview_detail)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Worldview {worldview_id!r} has an invalid research period "
                f"(is_period / oos_period / training_start / training_end) for "
                f"ML research: {exc}"
            ),
        ) from exc
    start_date = period.effective_training_start
    end_date = period.effective_training_end
    if start_date is None or end_date is None:
        return

    try:
        min_days_needed, max_days_ceiling = _server._worldview_bounded_experiment_window_bounds(
            worldview_detail
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=(f"Worldview {worldview_id!r} cannot run a bounded ML experiment: {exc}"),
        ) from exc

    if max_days > max_days_ceiling:
        raise HTTPException(
            status_code=400,
            detail=(
                f"max_days_per_experiment={max_days} is too large for worldview "
                f"{worldview_id!r}: a bounded experiment may span at most "
                f"{max_days_ceiling} calendar days at this worldview's bar "
                "frequency. Reduce max_days_per_experiment to <= "
                f"{max_days_ceiling}, or omit it entirely for unbounded experiments."
            ),
        )

    bounded_end = min(end_date, start_date + datetime.timedelta(days=max_days))
    bounded_window_days = (bounded_end - start_date).days

    if bounded_window_days >= min_days_needed:
        return

    raise HTTPException(
        status_code=400,
        detail=(
            "Loop 1 bounded ML experiment is impossible for worldview "
            f"{worldview_id!r}: the bounded training window would cover only "
            f"{bounded_window_days} days ({start_date} – {bounded_end}) but needs at least "
            f"{min_days_needed} calendar days to cover the default retrain interval "
            "plus the worldview feature lookback at its bar frequency. "
            f"Increase max_days_per_experiment to >= {min_days_needed} (at most "
            f"{max_days_ceiling}) and/or widen the worldview training window "
            "before launching ML research."
        ),
    )


def _validate_ml_campaign_feature_store_not_blocked(
    worldview_id: str,
    worldview_detail: dict,
    max_days: int | None,
) -> None:
    """Validate ML feature inputs that must be known before campaign persistence.

    Stale or short FeatureStore rows are recomputable by the worker's ``features``
    phase because Rivus ML launches enable source-backed bar hydration. Keep the
    fail-fast checks for empty universes and unresolvable bar routes, but do not
    reject solely because the FeatureStore cache needs refresh.
    """

    training_start, training_end = _server._ml_worldview_training_dates(
        worldview_detail,
        max_days=max_days,
    )
    universe = [str(item) for item in (worldview_detail.get("universe") or []) if str(item)]
    if not universe:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Worldview {worldview_id!r} has an empty universe; configure "
                "instruments before launching ML research."
            ),
        )

    try:
        bar_frequency = _server._worldview_bar_frequency(worldview_detail)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    resolved = _server._resolve_worldview_bar_fetch_instruments(universe, bar_frequency)
    diagnostics = _server._ml_feature_store_coverage_diagnostics(
        worldview_id=worldview_id,
        worldview_detail=worldview_detail,
        instruments=[resolved[item] for item in universe],
        training_start=training_start,
        training_end=training_end,
    )
    if diagnostics.blocking:
        logger.info(
            "ml_campaign_feature_store_refresh_needed",
            extra={
                "worldview_id": worldview_id,
                "spec_hash": diagnostics.spec_hash,
                "training_timestamp_count": diagnostics.training_timestamp_count,
                "feature_start": diagnostics.feature_start,
                "feature_end": diagnostics.feature_end,
            },
        )


# Re-exported from the shared leaf module so this module and rivus.agent keep
# exactly one definition of "metric evidence" between them (ADR-111).
_IS_CORE_METRIC_EVIDENCE_FIELDS: Final[tuple[str, ...]] = IS_CORE_METRIC_EVIDENCE_FIELDS
_OOS_CORE_METRIC_EVIDENCE_FIELDS: Final[tuple[str, ...]] = OOS_CORE_METRIC_EVIDENCE_FIELDS
_IS_IC_BY_HORIZON_FIELD: Final[str] = IS_IC_BY_HORIZON_FIELD
_OOS_IC_BY_HORIZON_FIELD: Final[str] = OOS_IC_BY_HORIZON_FIELD


def _consume_campaign_list_future(fut: Future) -> None:
    try:
        fut.exception()
    except Exception:
        pass


@dataclass(frozen=True)
class CampaignInitialContext:
    description: str
    alpha_family: str
    worldview_id: str
    max_loops: Any
    session_dir: str
    is_start: str
    is_end: str
    oos_start: str
    oos_end: str
    universe_count: Optional[int]
    universe: list[Any]


def _campaign_detail_cache_key(campaign_name: str) -> str:
    return f"campaign_detail:{campaign_name}"


def _campaign_detail_cache_keys(campaign_name: str) -> tuple[str, str, str]:
    base_key = _campaign_detail_cache_key(campaign_name)
    return (base_key, f"{base_key}:active", f"{base_key}:stable")


def _campaign_detail_cache_lane(campaign_name: str, job: dict[str, object]) -> tuple[str, float]:
    base_key = _campaign_detail_cache_key(campaign_name)
    status = str(job.get("status") or "")
    if status and _server._is_terminal_status(status):
        return f"{base_key}:stable", _CAMPAIGN_DETAIL_CACHE_TTL
    return f"{base_key}:active", _CAMPAIGN_DETAIL_ACTIVE_CACHE_TTL


def _cached_campaign_detail_read_model(campaign_name: str, job: dict[str, Any]) -> dict[str, Any]:
    cache_key, cache_ttl = _campaign_detail_cache_lane(campaign_name, job)
    return _server._cached(
        cache_key,
        cache_ttl,
        lambda: _get_campaign_detail_read_model(campaign_name, job),
    )


def _hydrated_campaign_job(campaign_name: str, job: dict[str, Any]) -> dict[str, Any]:
    """Merge persisted campaign meta into a possibly stale in-memory job dict."""
    try:
        stored = _server._get_job_store().get_autoresearch_meta(campaign_name)
    except Exception as exc:  # noqa: BLE001 - caller can still use the supplied job.
        logger.debug(
            "campaign_meta_hydrate_failed",
            extra={"campaign_id": campaign_name, "error": str(exc)},
        )
        return job
    if not isinstance(stored, dict):
        return job
    hydrated = {**job, **stored}
    job.update(hydrated)
    return job


def _read_campaign_events(campaign_name: str) -> list[dict[str, Any]]:
    """Return the durable campaign event log, or ``[]`` when it cannot be read.

    Every consumer of the event log inside a read-model build wants the same
    item, so the build reads it once and passes the list down rather than each
    consumer issuing its own ``get_autoresearch_events`` round trip.
    """
    try:
        events = _server._get_job_store().get_autoresearch_events(campaign_name, since_seq=0)
    except Exception as exc:  # noqa: BLE001 - read model falls back to proposals/results.
        logger.debug(
            "campaign_events_read_failed",
            extra={"campaign_id": campaign_name, "error": str(exc)},
        )
        return []
    return events if isinstance(events, list) else []


def _invalidate_campaign_detail_cache(campaign_name: str) -> None:
    _server._invalidate_cache(*_campaign_detail_cache_keys(campaign_name))
    job = _server._autoresearch_jobs.get(campaign_name)
    if job is not None:
        job.pop("_proposal_payload_cache", None)


def _is_valid_internal_service_token(token: Optional[str]) -> bool:
    """Delegate to the canonical check in ``rivus.server`` (single source)."""
    return _server._is_valid_internal_service_token(token)


def _fail_running_autoresearch_job(job_id: str, error: str) -> None:
    """Persist an immediate failed state for a running autoresearch job."""
    job = _load_autoresearch_job(job_id)
    if job is None:
        return
    if _server._is_terminal_status(job.get("status")):
        return

    finished_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    updates = {
        "status": "failed",
        "finished_at": finished_at,
        "error": error,
        "failure_reason": error,
    }
    job.update(updates)
    logs = job.setdefault("logs", [])
    if isinstance(logs, list):
        logs.append(error)
    _server._autoresearch_persist(job_id, updates)
    _invalidate_campaign_detail_cache(job_id)


def _campaign_compute_metas(campaign_name: str, job: dict[str, Any]) -> dict[str, dict[str, Any]]:
    _ensure_autoresearch_owner_index(campaign_name, job)
    user_id = str(job.get("user_id") or "")
    if not user_id:
        raise RuntimeError(f"campaign {campaign_name} is missing user_id")
    try:
        store = _server._get_job_store()
        entries = store.list_eval_jobs_for_user(user_id)
    except Exception as exc:  # noqa: BLE001 - durable read-model failure should surface.
        raise RuntimeError(
            f"failed to list compute IC jobs for campaign {campaign_name}: {exc}"
        ) from exc
    rows: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if isinstance(entry, tuple) and len(entry) == 2:
            job_id, meta = entry
        else:
            meta = entry
            job_id = meta.get("job_id") if isinstance(meta, dict) else None
        if not isinstance(meta, dict):
            continue
        if str(meta.get("campaign_id") or "") != campaign_name:
            continue
        if job_id:
            rows[str(job_id)] = dict(meta)
    return rows


def _ensure_autoresearch_owner_index(campaign_name: str, job: dict[str, Any]) -> None:
    """Seed the job-store owner cache from loaded campaign meta when available."""
    user_id = str(job.get("user_id") or "").strip()
    if not user_id:
        return
    try:
        index = getattr(_server._get_job_store(), "_id_to_user_autoresearch", None)
    except Exception:  # noqa: BLE001 - read paths can still fall back to store lookup.
        return
    if isinstance(index, dict):
        index[campaign_name] = user_id


# Module-level aliases onto the shared leaf module (ADR-111). Kept under the
# private names so the existing call sites in this module are untouched.
_has_is_metric_evidence = has_is_metric_evidence
_has_oos_metric_evidence = has_oos_metric_evidence


def _read_agent_campaign_ic_results(
    job_ids: set[str],
    compute_metas: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return durable compute-IC result rows for an agent campaign."""
    rows: list[dict[str, Any]] = []
    wanted = {str(job_id) for job_id in job_ids if job_id}
    for job_id, meta in compute_metas.items():
        if wanted and str(job_id) not in wanted:
            continue
        if not isinstance(meta, dict):
            continue
        status = str(meta.get("status") or "").lower()
        has_result = _has_is_metric_evidence(meta)
        if status != "completed" and not has_result:
            continue
        family_module, family_class = _split_alpha_family_ref(meta.get("alpha_family"))
        row = {
            "job_id": str(job_id),
            "loop_num": meta.get("loop_num"),
            "alpha_family_module": family_module or meta.get("alpha_family_module"),
            "alpha_family_class": family_class or meta.get("alpha_family_class"),
            "peak_ic": meta.get("peak_ic"),
            "peak_ir": meta.get("peak_ir"),
            "residual_ic": meta.get("residual_ic"),
            "positive_ic_ratio": meta.get("positive_ic_ratio"),
            "signal_transform": meta.get("signal_transform"),
            "ic_by_horizon": meta.get("ic_by_horizon"),
            # F1/F2 data-sufficiency evidence — enforced by the acceptance gate.
            "peak_ic_n_observations": meta.get("peak_ic_n_observations"),
            "n_instruments_requested": meta.get("n_instruments_requested"),
            "n_instruments_evaluated": meta.get("n_instruments_evaluated"),
            "instrument_coverage": meta.get("instrument_coverage"),
            "is_span_coverage": meta.get("is_span_coverage"),
            "field_coverage_summary": meta.get("field_coverage_summary"),
            "skipped_fields": meta.get("skipped_fields"),
            "missing_instruments_by_field": meta.get("missing_instruments_by_field"),
            "total_field_coverage_skip_count": meta.get("total_field_coverage_skip_count"),
            "zero_instruments_qualified_due_to_field_coverage": meta.get(
                "zero_instruments_qualified_due_to_field_coverage"
            ),
            "oos_peak_ic": meta.get("oos_peak_ic"),
            "oos_peak_ir": meta.get("oos_peak_ir"),
            "oos_residual_ic": meta.get("oos_residual_ic"),
            "oos_ic_by_horizon": meta.get("oos_ic_by_horizon"),
            "computed_at": meta.get("finished_at")
            or meta.get("updated_at")
            or meta.get("started_at"),
            "worldview_id": meta.get("worldview_id"),
            "universe": meta.get("universe"),
            "is_start": meta.get("is_start"),
            "is_end": meta.get("is_end"),
            "alpha_timeseries_id": meta.get("alpha_timeseries_id"),
            "signal_store_path": meta.get("signal_store_path"),
            "source_ref": meta.get("alpha_source_ref"),
            "alpha_id": meta.get("alpha_source_alpha_id") or meta.get("alpha_id"),
            "alpha_source_alpha_id": meta.get("alpha_source_alpha_id"),
            "source_version_id": meta.get("alpha_source_version_id"),
            "source_object_key": meta.get("alpha_source_object_key"),
            "code_hash": meta.get("alpha_source_code_hash"),
        }
        field_data_gaps = compact_field_data_gaps(meta)
        if field_data_gaps is not None:
            row["field_data_gaps"] = field_data_gaps
        if not row["alpha_family_module"] or not row["alpha_family_class"]:
            row["alpha_family_module"] = row["alpha_family_module"] or meta.get(
                "alpha_family_module"
            )
            row["alpha_family_class"] = row["alpha_family_class"] or meta.get("alpha_family_class")
        rows.append(row)
    return rows


@dataclass
class CampaignLoopResultIndex:
    by_loop_key: dict[tuple[int, str, str], dict[str, Any]] = dataclass_field(default_factory=dict)
    by_loop_alpha_id: dict[tuple[int, str], dict[str, Any]] = dataclass_field(default_factory=dict)
    results_by_loop: dict[int, list[dict[str, Any]]] = dataclass_field(default_factory=dict)
    proposal_count_by_loop: dict[int, int] = dataclass_field(default_factory=dict)

    def add_result(self, result_row: dict[str, Any]) -> None:
        key = _proposal_result_loop_key(result_row)
        if key[0] <= 0:
            return
        self.results_by_loop.setdefault(key[0], []).append(result_row)
        current = self.by_loop_key.get(key)
        if current is None or (
            _has_oos_metric_evidence(result_row) and not _has_oos_metric_evidence(current)
        ):
            self.by_loop_key[key] = result_row
        alpha_id = str(result_row.get("alpha_id") or "").strip()
        if alpha_id:
            alpha_key = (key[0], alpha_id)
            current_by_alpha = self.by_loop_alpha_id.get(alpha_key)
            if current_by_alpha is None or (
                _has_oos_metric_evidence(result_row)
                and not _has_oos_metric_evidence(current_by_alpha)
            ):
                self.by_loop_alpha_id[alpha_key] = result_row

    def add_proposal(self, prop: dict[str, Any]) -> None:
        loop_num = _proposal_loop_num(prop)
        self.proposal_count_by_loop[loop_num] = self.proposal_count_by_loop.get(loop_num, 0) + 1

    def match_for_proposal(
        self,
        prop: dict[str, Any],
        loop_num: int,
    ) -> Optional[dict[str, Any]]:
        alpha_id = _proposal_alpha_id(prop)
        if alpha_id:
            match = self.by_loop_alpha_id.get((loop_num, alpha_id))
            if match is not None:
                return match
        match = self.by_loop_key.get(_proposal_result_loop_key(prop, loop_num))
        if match is not None:
            match_alpha_id = str(match.get("alpha_id") or "").strip()
            if alpha_id and match_alpha_id and match_alpha_id != alpha_id:
                return None
            return match
        if self.proposal_count_by_loop.get(loop_num) != 1:
            return None
        loop_results = self.results_by_loop.get(loop_num) or []
        if len(loop_results) != 1:
            return None
        return loop_results[0]


def _compute_job_match_status_bucket(meta: Mapping[str, object]) -> int:
    status = str(meta.get("status") or "").lower()
    if (
        status in _COMPUTE_JOB_COMPLETED_STATUSES
        or status in _COMPUTE_JOB_ACTIVE_STATUSES
        or status in _COMPUTE_JOB_FAILED_TERMINAL_STATUSES
    ):
        return _COMPUTE_JOB_MATCH_FRESH_STATUS_BUCKET
    if status in _COMPUTE_JOB_STALE_TERMINAL_STATUSES:
        return _COMPUTE_JOB_MATCH_STALE_STATUS_BUCKET
    return _COMPUTE_JOB_MATCH_UNKNOWN_STATUS_BUCKET


def _compute_job_has_stale_terminal_status(meta: Mapping[str, object]) -> bool:
    return str(meta.get("status") or "").lower() in _COMPUTE_JOB_STALE_TERMINAL_STATUSES


def _compute_job_match_timestamp(meta: Mapping[str, object]) -> str:
    values = [
        str(meta.get(field) or "")
        for field in _COMPUTE_JOB_MATCH_TIMESTAMP_FIELDS
        if meta.get(field) is not None
    ]
    return max(values) if values else ""


def _compute_meta_matches_proposal(
    meta: Mapping[str, object],
    *,
    prop_alpha_id: str,
    prop_key: tuple[str, str],
    loop_num: int,
) -> bool:
    try:
        candidate_loop = int(meta.get("loop_num") or 0)
    except (TypeError, ValueError):
        candidate_loop = 0
    if candidate_loop != loop_num:
        return False
    candidate_alpha_id = str(
        meta.get("alpha_source_alpha_id") or meta.get("alpha_id") or ""
    ).strip()
    if prop_alpha_id and candidate_alpha_id == prop_alpha_id:
        return True
    if prop_alpha_id and candidate_alpha_id:
        return False
    candidate_module, candidate_cls = _split_alpha_family_ref(meta.get("alpha_family"))
    candidate_key = (
        str(candidate_cls or meta.get("alpha_family_class") or ""),
        str(candidate_module or meta.get("alpha_family_module") or ""),
    )
    return candidate_key == prop_key


def _best_compute_job_match_for_proposal(
    *,
    prop: Mapping[str, object],
    loop_num: int,
    compute_meta_by_job: Mapping[str, Mapping[str, object]],
) -> Optional[str]:
    """Choose the best matching compute job independent of durable store order."""
    prop_alpha_id = _proposal_alpha_id(prop)
    prop_key = _proposal_result_match_key(prop)
    best: tuple[int, str, str] | None = None
    best_job_id: str | None = None
    for candidate_job_id, candidate_meta in compute_meta_by_job.items():
        if not _compute_meta_matches_proposal(
            candidate_meta,
            prop_alpha_id=prop_alpha_id,
            prop_key=prop_key,
            loop_num=loop_num,
        ):
            continue
        candidate_key = (
            _compute_job_match_status_bucket(candidate_meta),
            _compute_job_match_timestamp(candidate_meta),
            str(candidate_job_id),
        )
        if best is None or candidate_key > best:
            best = candidate_key
            best_job_id = str(candidate_job_id)
    return best_job_id


def _oos_admission_metas_for_proposal(
    *,
    prop: dict[str, Any],
    loop_num: int,
    compute_meta_by_job: Mapping[str, Mapping[str, object]],
) -> list[tuple[str, Mapping[str, object]]]:
    """Every durable eval job dispatched as an OOS-admission job for this candidate.

    Discriminates on the job's ``oos_start``/``oos_end`` bounds via the shared
    ``_oos_admission_required`` predicate, NEVER on ``meta["admission_phase"]``
    — the server pops that field before proxying to the worker
    (``rivus/routes/compute_worker.py``, PR #327), so it reads ``False`` on
    every durable admission record.

    Ordered ascending by match timestamp, so the newest job is ``[-1]``.
    """
    prop_alpha_id = _proposal_alpha_id(prop)
    prop_key = _proposal_result_match_key(prop)
    matches: list[tuple[str, Mapping[str, object]]] = []
    for candidate_job_id, candidate_meta in compute_meta_by_job.items():
        if not _compute_meta_matches_proposal(
            candidate_meta,
            prop_alpha_id=prop_alpha_id,
            prop_key=prop_key,
            loop_num=loop_num,
        ):
            continue
        if not _oos_admission_required(
            candidate_meta.get("oos_start"), candidate_meta.get("oos_end")
        ):
            continue
        matches.append((str(candidate_job_id), candidate_meta))
    matches.sort(key=lambda item: (_compute_job_match_timestamp(item[1]), item[0]))
    return matches


def _classify_oos_terminal_failure(meta: Mapping[str, object]) -> OosTerminalFailureClass:
    """Why a terminal OOS-admission job produced no usable metrics.

    Ordering mirrors the verdict elif-chain below: symbol rejection is checked
    BEFORE the broader exhaustion check, because a symbol-format rejection's
    error text also contains the bar-fetch fragment.
    """
    meta_dict = dict(meta)
    if _compute_failed_from_symbol_format_rejection(meta_dict):
        return OosTerminalFailureClass.SYMBOL_REJECTED
    if _compute_failed_from_bar_fetch_exhaustion(meta_dict):
        return OosTerminalFailureClass.DATA_SOURCE_EXHAUSTED
    if _compute_completed_without_signal_store(meta_dict):
        return OosTerminalFailureClass.NO_SIGNAL_STORE
    status = str(meta.get("status") or "").lower()
    if status == "timeout":
        return OosTerminalFailureClass.POLL_TIMEOUT
    if status in _COMPUTE_JOB_STALE_TERMINAL_STATUSES:
        return OosTerminalFailureClass.STALE_TERMINAL
    return OosTerminalFailureClass.UNCLASSIFIED


def _derive_oos_admission_state(
    *,
    prop: dict[str, Any],
    loop_num: int,
    compute_meta_by_job: Mapping[str, Mapping[str, object]],
) -> OosAdmissionState:
    """Reduce this candidate's OOS-admission jobs to one lifecycle state (ADR-111).

    Precedence: metrics answer the question and a stray later job cannot
    un-answer it; an active job outranks a prior terminal failure (every meta
    here is already worker-status reconciled, so "active" is trustworthy); any
    other recognised terminal status is a terminal-without-metrics record.
    """
    metas = _oos_admission_metas_for_proposal(
        prop=prop,
        loop_num=loop_num,
        compute_meta_by_job=compute_meta_by_job,
    )
    if not metas:
        return OosAdmissionState.not_dispatched()
    attempts = len(metas)

    with_metrics = [item for item in metas if has_oos_metric_evidence(dict(item[1]))]
    if with_metrics:
        job_id, meta = with_metrics[-1]
        return OosAdmissionState(
            phase=OosAdmissionPhase.COMPLETE_WITH_METRICS,
            job_id=job_id,
            job_status=str(meta.get("status") or "") or None,
            attempts=attempts,
        )

    active = [
        item
        for item in metas
        if str(item[1].get("status") or "").lower() in _COMPUTE_JOB_ACTIVE_STATUSES
    ]
    if active:
        job_id, meta = active[-1]
        return OosAdmissionState(
            phase=OosAdmissionPhase.IN_FLIGHT,
            job_id=job_id,
            job_status=str(meta.get("status") or "") or None,
            attempts=attempts,
        )

    terminal_statuses = (
        _COMPUTE_JOB_COMPLETED_STATUSES
        | _COMPUTE_JOB_FAILED_TERMINAL_STATUSES
        | _COMPUTE_JOB_STALE_TERMINAL_STATUSES
    )
    terminal = [
        item for item in metas if str(item[1].get("status") or "").lower() in terminal_statuses
    ]
    if terminal:
        job_id, meta = terminal[-1]
        return OosAdmissionState(
            phase=OosAdmissionPhase.TERMINAL_NO_METRICS,
            job_id=job_id,
            job_status=str(meta.get("status") or "") or None,
            failure_class=_classify_oos_terminal_failure(meta),
            attempts=attempts,
        )
    return OosAdmissionState.not_dispatched()


def _proposal_result_match_key(row: dict[str, Any]) -> tuple[str, str]:
    alpha_family = row.get("alpha_family")
    if alpha_family:
        module, cls = _split_alpha_family_ref(alpha_family)
        return (str(cls or row.get("alpha_family_class") or ""), str(module or ""))
    return (
        str(row.get("alpha_family_class") or row.get("alpha_family_class_name") or ""),
        str(row.get("alpha_family_module") or ""),
    )


def _proposal_result_loop_key(
    row: dict[str, Any], loop_num: int | None = None
) -> tuple[int, str, str]:
    raw_loop = loop_num if loop_num is not None else row.get("loop_num") or row.get("_loop_num")
    try:
        loop = int(raw_loop or 0)
    except (TypeError, ValueError):
        loop = 0
    cls, module = _proposal_result_match_key(row)
    return (loop, cls, module)


def _split_alpha_family_ref(ref: Any) -> tuple[str, str]:
    text = str(ref or "")
    if ":" not in text:
        return text, ""
    module, cls = text.split(":", 1)
    return module, cls


def _proposal_identity(prop: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(prop.get("alpha_id") or prop.get("slug") or ""),
        str(prop.get("alpha_family_class") or ""),
        str(prop.get("alpha_family_module") or ""),
    )


def _proposal_alpha_id(prop: dict[str, Any]) -> str:
    raw_alpha_id = prop.get("alpha_id")
    if isinstance(raw_alpha_id, str) and raw_alpha_id.strip():
        return raw_alpha_id.strip()
    legacy_slug = prop.get("slug")
    if isinstance(legacy_slug, str) and legacy_slug.strip():
        return legacy_slug.strip()
    return ""


def _proposal_display_key(prop: dict[str, Any]) -> str:
    return _proposal_alpha_id(prop) or str(prop.get("alpha_family_class") or "candidate")


def _compute_meta_for_proposal_detail(
    compute_meta: Optional[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    if compute_meta is None:
        return None
    detail_meta = dict(compute_meta)
    for source_key, detail_key in (
        ("alpha_source_ref", "source_ref"),
        ("alpha_source_version_id", "source_version_id"),
        ("alpha_source_object_key", "source_object_key"),
        ("alpha_source_code_hash", "code_hash"),
    ):
        if detail_meta.get(detail_key) is None and detail_meta.get(source_key) is not None:
            detail_meta[detail_key] = detail_meta[source_key]
    return detail_meta


def _meta_started_at(meta: dict[str, Any]) -> str:
    return str(meta.get("started_at") or meta.get("created_at") or meta.get("updated_at") or "")


def _compute_meta_alpha_id_index(
    compute_metas: dict[str, dict[str, Any]],
) -> dict[tuple[int, str, str], str]:
    """Return latest source alpha id by loop/family for legacy proposal migration."""
    source_indexed: dict[tuple[int, str, str], tuple[str, str]] = {}
    legacy_indexed: dict[tuple[int, str, str], tuple[str, str]] = {}
    for meta in compute_metas.values():
        if not isinstance(meta, dict):
            continue
        source_alpha_id = meta.get("alpha_source_alpha_id")
        legacy_alpha_id = meta.get("alpha_id")
        alpha_id = source_alpha_id if isinstance(source_alpha_id, str) else legacy_alpha_id
        if not isinstance(alpha_id, str) or not alpha_id.strip():
            continue
        key = _proposal_result_loop_key(meta)
        if key[0] <= 0:
            continue
        started_at = _meta_started_at(meta)
        indexed = source_indexed if isinstance(source_alpha_id, str) else legacy_indexed
        current = indexed.get(key)
        if current is None or started_at > current[0]:
            indexed[key] = (started_at, alpha_id.strip())
    merged = dict(legacy_indexed)
    merged.update(source_indexed)
    return {key: alpha_id for key, (_started_at, alpha_id) in merged.items()}


def _migrate_proposal_alpha_ids(
    proposals: list[dict[str, Any]],
    loop_num: int,
    compute_metas: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Ensure every proposal has canonical product identity field ``alpha_id``.

    New campaigns must emit ``alpha_id`` directly. Existing durable rows may
    predate that contract, so read/write paths migrate them from the latest
    matching compute/source metadata or their legacy display identity. The UI
    read model still exposes ``slug`` for compatibility; new writes need not
    send it.
    """
    alpha_ids_by_loop_key = _compute_meta_alpha_id_index(compute_metas or {})
    source_ids_by_loop_key: dict[tuple[int, str, str], set[str]] = {}
    for meta in (compute_metas or {}).values():
        if not isinstance(meta, dict):
            continue
        source_alpha_id = meta.get("alpha_source_alpha_id")
        if not isinstance(source_alpha_id, str) or not source_alpha_id.strip():
            continue
        key = _proposal_result_loop_key(meta)
        if key[0] <= 0:
            continue
        source_ids_by_loop_key.setdefault(key, set()).add(source_alpha_id.strip())
    migrated: list[dict[str, Any]] = []
    changed = False
    for prop in proposals:
        if type(prop) is not dict:
            continue
        next_prop = dict(prop)
        raw_alpha_id = next_prop.get("alpha_id")
        loop_key = _proposal_result_loop_key(next_prop, loop_num)
        source_alpha_id = alpha_ids_by_loop_key.get(loop_key)
        source_alpha_ids = source_ids_by_loop_key.get(loop_key) or set()
        raw_alpha_id_text = raw_alpha_id.strip() if type(raw_alpha_id) is str else ""
        if source_alpha_id and (not raw_alpha_id_text or len(source_alpha_ids) == 1):
            next_prop["alpha_id"] = source_alpha_id
            changed = changed or raw_alpha_id_text != source_alpha_id
        elif raw_alpha_id_text:
            next_prop["alpha_id"] = raw_alpha_id_text
        elif isinstance(next_prop.get("slug"), str) and next_prop["slug"].strip():
            next_prop["alpha_id"] = next_prop["slug"].strip()
            changed = True
        elif str(next_prop.get("experiment_type") or "") == "ml_campaign":
            # ml_campaign rows have no compute-meta alpha source. A slugless,
            # alpha_id-less row (e.g. a clobbered legacy projection — staging
            # 2026-07-16, campaign 584c7069) must derive its identity from job_id
            # rather than raise and 500 the proposals endpoint. Mirrors the
            # read-model derivation (slug or job_id or f"ml-loop-{loop_num}");
            # slug is already absent in this branch, so job_id-or-loop is used.
            derived_job_id = next_prop.get("job_id")
            next_prop["alpha_id"] = (
                derived_job_id.strip()
                if isinstance(derived_job_id, str) and derived_job_id.strip()
                else f"ml-loop-{loop_num}"
            )
            changed = True
        else:
            raise ValueError(
                f"proposal missing required alpha_id for loop {loop_num}: "
                f"{next_prop.get('slug') or '<unknown>'}"
            )
        if not isinstance(next_prop.get("slug"), str) or not next_prop["slug"].strip():
            next_prop["slug"] = next_prop["alpha_id"]
            changed = True
        migrated.append(next_prop)
    return migrated, changed


def _required_alpha_id(value: Any, context: str) -> str:
    if isinstance(value, str) and value.strip():
        return value.strip()
    raise ValueError(f"{context} missing required alpha_id")


def _proposal_loop_num(prop: dict[str, Any]) -> int:
    try:
        return int(prop.get("_loop_num") or 1)
    except (TypeError, ValueError):
        return 1


def _dedupe_proposals(proposals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    deduped: dict[tuple[str, str, str], dict[str, Any]] = {}
    for prop in proposals:
        key = _proposal_identity(prop)
        if not any(key):
            key = (str(len(deduped)), "", "")
        deduped[key] = prop
    return list(deduped.values())


def _merge_hypothesis_rows_by_slug(
    existing: list[dict[str, Any]],
    pending: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Merge pending proposal rows into top-level campaign hypotheses."""
    rows: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for row in [*existing, *pending]:
        if not isinstance(row, dict):
            continue
        slug = _proposal_alpha_id(row)
        if not slug:
            continue
        if slug not in rows:
            order.append(slug)
        if slug in rows and rows[slug].get("verdict") and not row.get("verdict"):
            rows[slug] = {**row, **rows[slug]}
        else:
            rows[slug] = {**rows.get(slug, {}), **row}
    return [rows[slug] for slug in order]


def _all_metric_values_missing(values: Any) -> bool:
    if not isinstance(values, dict) or not values:
        return True
    return all(v is None or v == "" for v in values.values())


def _no_metrics_reason(match: Optional[dict[str, Any]]) -> str:
    if not match:
        return "No compute result artifact was found for this proposal."
    field_summary = match.get("field_coverage_summary")
    if isinstance(field_summary, dict) and field_summary.get(
        "zero_instruments_qualified_due_to_field_coverage"
    ):
        skipped = field_summary.get("skipped_fields")
        fields = ", ".join(str(name) for name in skipped[:3]) if isinstance(skipped, list) else ""
        suffix = f" for field(s): {fields}" if fields else ""
        return (
            "Compute wrote a result artifact, but field coverage skipped every "
            f"qualified instrument{suffix}."
        )
    if not str(match.get("signal_store_path") or "").strip():
        return (
            "Compute completed without persisting a signal store, so no IS metrics "
            "could be computed. Most likely the alpha scored no instruments."
        )
    if match.get("peak_ic") is None and _all_metric_values_missing(match.get("ic_by_horizon")):
        return (
            "Compute wrote a result artifact, but every IC horizon was null. "
            "Most likely the generated signal was all NaN/constant or there were not enough aligned forward returns."
        )
    return "Compute completed, but no usable IC metric passed the parser."


def _criteria_and_frequency_for_job(
    job: dict[str, Any],
) -> tuple[dict[str, Any], str | None]:
    """Return (alpha_criteria, bar_frequency) for a campaign job.

    Both the metric rules and the F1/F2 data-sufficiency gate resolve from the
    same worldview detail, so a single load feeds both.

    ``bar_frequency`` is ``None`` when the job names no resolvable worldview.
    This is a READ path building a display model, and ADR-195 forbids GUESSING
    a frequency -- it does not require a GET to 500. The frequency feeds exactly
    one thing here, the F1/F2 data-gate EXPLANATION, so an unresolved frequency
    suppresses that explanation instead of fabricating a `"1h"` that would make
    the gate lie on a 1d campaign. Callers must treat ``None`` as "the data gate
    was not evaluated", never as "the gate passed".

    A job that DOES name a worldview still resolves strictly: a missing or
    malformed record raises, because that is real corruption rather than the
    ordinary absence this ``None`` covers.
    """
    worldview_id = str(job.get("worldview_id") or "")
    user_id = str(job.get("user_id") or "")
    if not worldview_id or not user_id:
        return DEFAULT_ALPHA_CRITERIA, None
    detail = _server._load_worldview_detail(worldview_id, user_id=user_id)
    if not isinstance(detail, dict):
        raise ValueError(
            f"Worldview {worldview_id!r} not found for user {user_id!r}; cannot resolve "
            "its alpha_criteria/bar_frequency"
        )
    criteria: dict[str, Any] = DEFAULT_ALPHA_CRITERIA
    if isinstance(detail.get("alpha_criteria"), dict):
        criteria = detail["alpha_criteria"]
    # ADR-195: the worldview owns bar_frequency -- never fall back to the job copy.
    return criteria, worldview_bar_frequency(detail)


def _criteria_rules_for_job(job: dict[str, Any]) -> list[dict[str, Any]]:
    criteria, _ = _criteria_and_frequency_for_job(job)
    return list((criteria.get("accepted") or {}).get("rules") or [])


def _data_gate_reason(
    match: Optional[dict[str, Any]],
    criteria: dict[str, Any],
    bar_frequency: str,
) -> Optional[AlphaRejectionReason]:
    """Return the F1/F2 rejection reason for a metric-accepted match, else None.

    An alpha that clears the IS metric rules on a data-starved evaluation (too
    few cross-sectional IC observations, or a silently-truncated panel) must be
    rejected before OOS admission — never accepted.
    """
    if match is None:
        return None
    return sample_coverage_rejection_reason(
        criteria,
        bar_frequency,
        n_ic_observations=match.get("peak_ic_n_observations"),
        instrument_coverage=match.get("instrument_coverage"),
        is_span_coverage=match.get("is_span_coverage"),
    )


def _rule_operator_label(op: str) -> str:
    if op == "abs_gte":
        return "|x| >="
    if op == "abs_gt":
        return "|x| >"
    return {
        "gte": ">=",
        "gt": ">",
        "lt": "<",
        "lte": "<=",
    }.get(op, op)


def _rule_passed(actual: Any, op: str, threshold: float) -> bool:
    if actual is None:
        return False
    value = float(actual)
    if op == "abs_gte":
        return abs(value) >= threshold
    if op == "abs_gt":
        return abs(value) > threshold
    if op == "gte":
        return value >= threshold
    if op == "gt":
        return value > threshold
    if op == "lt":
        return value < threshold
    if op == "lte":
        return value <= threshold
    raise ValueError(f"Unknown alpha gate op {op!r}")


def _metrics_from_result(match: Optional[dict[str, Any]]) -> dict[str, Any]:
    return {
        "peak_ic": match.get("peak_ic") if match else None,
        "peak_ir": match.get("peak_ir") if match else None,
        "residual_ic": match.get("residual_ic") if match else None,
    }


def _oos_metrics_from_result(match: Optional[dict[str, Any]]) -> dict[str, Any]:
    return {
        "peak_ic": match.get("oos_peak_ic") if match else None,
        "peak_ir": match.get("oos_peak_ir") if match else None,
        "residual_ic": match.get("oos_residual_ic") if match else None,
    }


def _non_null_metrics(metrics: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in metrics.items() if value is not None}


def _declared_research_period(worldview_id: str, user_id: str) -> ResearchPeriod:
    """Load a worldview and resolve its declared period, degrading to empty.

    ADR-099 Rule 1 routes every worldview-record-to-dates translation through
    ``resolve_research_period``. Both callers are read-model / writeback paths
    that must survive an unreadable or malformed worldview, so a failure is
    logged and yields an all-``None`` :class:`ResearchPeriod` instead of
    propagating.
    """
    try:
        wv_detail = _server._load_worldview_detail(worldview_id, user_id=user_id)
    except Exception as exc:  # noqa: BLE001 - callers can still use persisted context.
        logger.debug(
            "declared_research_period_worldview_read_failed",
            extra={"worldview_id": worldview_id, "user_id": user_id, "error": str(exc)},
        )
        return ResearchPeriod()
    if not isinstance(wv_detail, dict):
        return ResearchPeriod()
    try:
        return resolve_research_period(wv_detail)
    except ValueError as exc:
        logger.debug(
            "declared_research_period_invalid",
            extra={"worldview_id": worldview_id, "user_id": user_id, "error": str(exc)},
        )
        return ResearchPeriod()


def _first_window_bound(*candidates: Any) -> str:
    """First non-blank ISO date string among ``candidates``, else ``""``."""
    for candidate in candidates:
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ""


def _admission_window_fields(
    *,
    execution: Mapping[str, Any],
    job: Mapping[str, Any],
    has_oos_metrics: bool,
) -> dict[str, str]:
    """ADR-099 Rule 4 — the window that produced the metrics being written back.

    Only the row's own record is consulted: ``execution`` (built by
    ``_execution_summary``) carries the IS bounds the compute eval itself
    recorded, already falling back to the campaign job's launch-time dates, plus
    the campaign's declared OOS holdout. A bound absent from both is omitted —
    the worldview's *current* declared period is deliberately NOT used as a
    fallback, because Rule 4 forbids synthesizing a window from it.

    That prohibition has teeth here specifically because this writeback is not a
    once-at-acceptance event: ``_build_campaign_detail_read_model`` re-runs it on
    every campaign-detail rebuild, and ``SignalDAO.update_fields`` is an
    unconditional ``UpdateItem SET``. A worldview-derived fallback would
    therefore re-resolve and clobber on each rebuild, so an edit to the declared
    period between two rebuilds would silently rewrite an already-stamped row's
    provenance — the exact drift Rule 4 exists to prevent. A row that predates
    window recording keeps unknown provenance rather than acquiring a
    plausible-looking value at some arbitrary later rebuild.

    OOS bounds are read only for a row that actually carries OOS metrics: an
    IS-only row has no OOS window to attribute.
    """
    is_start = _first_window_bound(execution.get("is_start"), job.get("is_start"))
    is_end = _first_window_bound(execution.get("is_end"), job.get("is_end"))
    oos_start = ""
    oos_end = ""
    if has_oos_metrics:
        oos_start = _first_window_bound(execution.get("holdout_oos_start"), job.get("oos_start"))
        oos_end = _first_window_bound(execution.get("holdout_oos_end"), job.get("oos_end"))

    return {
        key: value
        for key, value in (
            ("is_start", is_start),
            ("is_end", is_end),
            ("oos_start", oos_start),
            ("oos_end", oos_end),
        )
        if value
    }


def _write_alpha_admission_evidence(
    worldview_id: str,
    alpha_id: str,
    fields: dict[str, Any],
) -> None:
    _server._get_signal_dao().update_fields(worldview_id, alpha_id, **fields)


def _writeback_alpha_pool_admission(
    *,
    campaign_name: str,
    job: dict[str, Any],
    row: dict[str, Any],
) -> None:
    verdict = str(row.get("verdict") or "").upper()
    # Data-sufficiency rejections (F1/F2) reject at the IS stage, before any OOS
    # metrics exist, so they must still write back to correct the pool row.
    data_gate_verdicts = {
        AlphaRejectionReason.INSUFFICIENT_DATA.value,
        AlphaRejectionReason.MIN_IC_OBSERVATIONS.value,
    }
    if verdict == "ALPHA_ACCEPTED":
        pool_status = "accepted"
    elif verdict in {"REJECTED_OOS", "REJECTED_OOS_GATE_FAILED"} or verdict in data_gate_verdicts:
        pool_status = "rejected"
    elif verdict == "PROMISING":
        pool_status = "evaluating"
    else:
        return

    raw_execution = row.get("execution")
    execution: Mapping[str, Any] = raw_execution if isinstance(raw_execution, dict) else {}
    worldview_id = str(row.get("worldview_id") or execution.get("worldview_id") or "")
    user_id = str(job.get("user_id") or "")
    # F4: resolve the SAME canonical pool key the compute eval wrote under, using
    # the identical priority as ``alpha_eval_cli._resolve_alpha_id`` (version id >
    # alpha_id > source slug). ``alpha_id`` is NOT always redundant: a version-less
    # alpha whose eval keyed on ``cfg.alpha_id`` (no ``alpha_source_version_id`` /
    # ``alpha_source_alpha_id``) is only reachable through ``row['alpha_id']`` —
    # dropping it would leave that eval's row uncorrected (F4 miss).
    if not any(
        isinstance(candidate, str) and candidate.strip()
        for candidate in (
            row.get("source_version_id"),
            row.get("alpha_id"),
            row.get("alpha_source_alpha_id"),
        )
    ):
        return
    alpha_id = resolve_canonical_alpha_id(
        source_version_id=row.get("source_version_id"),
        alpha_id=row.get("alpha_id"),
        source_alpha_id=row.get("alpha_source_alpha_id"),
    )
    if not worldview_id or not user_id:
        return

    is_metrics = _non_null_metrics(_metrics_from_result(row))
    oos_metrics = _non_null_metrics(_oos_metrics_from_result(row))
    field_data_gaps = compact_field_data_gaps(row.get("field_data_gaps"))
    if not is_metrics or (
        pool_status != "evaluating" and verdict not in data_gate_verdicts and not oos_metrics
    ):
        if field_data_gaps is not None:
            _write_alpha_admission_evidence(
                worldview_id,
                alpha_id,
                {
                    "campaign_admission_verdict": verdict,
                    "pool_status_reason": row.get("notes")
                    or "Alpha evaluation skipped unavailable field data.",
                    "field_data_gaps": field_data_gaps,
                },
            )
        return

    reason = str(row.get("notes") or "")
    evidence = {
        "campaign_id": campaign_name,
        "job_id": row.get("job_id"),
        "verdict": verdict,
        "is_metrics": is_metrics,
        "oos_metrics": oos_metrics,
    }
    fields: dict[str, Any] = {
        "campaign_admission_verdict": verdict,
        "pool_status_reason": reason,
        "admission_evidence": evidence,
    }
    # ADR-099 Rule 4: stamp the window these metrics were produced over, so a
    # later edit to the worldview's declared period cannot retroactively make
    # this result's provenance ambiguous. Bounds the row does not record are
    # left off — never resolved from the worldview, which this writeback would
    # otherwise re-resolve and clobber on every campaign-detail rebuild.
    fields.update(
        _admission_window_fields(
            execution=execution,
            job=job,
            has_oos_metrics=bool(oos_metrics),
        )
    )
    # Surface the data-sufficiency flag (e.g. LEGACY_EVIDENCE_MISSING) on the row
    # without letting it drive pool_status — a legacy accepted alpha keeps its
    # status until re-evaluated (ADR-041 F2).
    data_sufficiency = row.get("data_sufficiency")
    if data_sufficiency is not None:
        fields["data_sufficiency"] = str(data_sufficiency)
    if field_data_gaps is not None:
        fields["field_data_gaps"] = field_data_gaps
    metrics = {
        **is_metrics,
        **{f"oos_{key}": value for key, value in oos_metrics.items()},
    }
    _server._apply_alpha_metrics(
        worldview_id,
        alpha_id,
        metrics,
        source_campaign=campaign_name,
        extra=fields,
        user_id=user_id,
    )
    _server._set_signal_pool_status(
        alpha_id,
        pool_status,
        worldview_id=worldview_id,
        source_campaign=campaign_name,
    )
    # RV-alpha-pool-missing-signal-path-6f2c: surface the corruption at its true
    # source. pool_status is intentionally decoupled from signal_store_path
    # (ADR-015), so acceptance here does not require a signal file — but an
    # accepted alpha with no persisted signal scores cannot be loaded for
    # alpha-pool ML training and will be demoted to FAULT at launch. Log it
    # loudly now so the origin is visible instead of only the downstream symptom.
    if pool_status == "accepted":
        accepted_row = _server._get_signal_dao().get(worldview_id, alpha_id) or {}
        if not _server._has_signal_store_path(accepted_row):
            logger.warning(
                "alpha_pool_admission_accepted_without_signal_store_path",
                extra={
                    "worldview_id": worldview_id,
                    "alpha_id": alpha_id,
                    "campaign_id": campaign_name,
                    "verdict": verdict,
                },
            )
    _write_alpha_admission_evidence(worldview_id, alpha_id, fields)
    _server._rebuild_pool_cache(worldview_id)


def _writeback_alpha_pool_admissions(
    campaign_name: str,
    job: dict[str, Any],
    hypotheses: list[dict[str, Any]],
) -> None:
    for row in hypotheses:
        if isinstance(row, dict):
            _writeback_alpha_pool_admission(campaign_name=campaign_name, job=job, row=row)


def _accepted_by_rules(metrics: dict[str, Any], rules: list[dict[str, Any]]) -> bool:
    criteria = {"accepted": {"rules": rules}}
    return classify_alpha(metrics, criteria) == "accepted"


def _data_sufficiency_checks(
    match: dict[str, Any],
    criteria: dict[str, Any],
    bar_frequency: str | None,
) -> list[dict[str, Any]]:
    """Structured F1/F2 gate checks for the UI, mirroring the metric-rule checks.

    Each check reports the actual evidence, threshold, and pass/fail. A missing
    (legacy) evidence value is reported as ``passed=None`` (not evaluated) so the
    UI can distinguish "never computed" from "computed and failed".

    ADR-195: ``bar_frequency`` is ``None`` when the campaign job names no
    resolvable worldview. The min-IC-observations threshold is DERIVED from the
    frequency (ADR-041), so that one check cannot be computed and is omitted
    rather than computed against a guessed frequency -- a `"1h"` guess on a 1d
    campaign overstates the required observation count by 24x and would render
    a healthy alpha as failing. The two coverage checks are frequency-independent
    and are still reported.
    """
    min_instr_cov, min_span_cov = resolve_min_coverage(criteria)
    specs = [
        ("IS instrument coverage", "instrument_coverage", ">=", min_instr_cov),
        ("IS span coverage", "is_span_coverage", ">=", min_span_cov),
    ]
    if bar_frequency is not None:
        min_obs = resolve_min_ic_observations(criteria, bar_frequency)
        specs.insert(0, ("IS min IC observations", "peak_ic_n_observations", ">=", float(min_obs)))
    checks: list[dict[str, Any]] = []
    for name, field, operator, threshold in specs:
        actual = match.get(field)
        checks.append(
            {
                "name": name,
                "operator": operator,
                "threshold": threshold,
                "actual": actual,
                "passed": (float(actual) >= threshold) if actual is not None else None,
            }
        )
    return checks


def _gate_evaluation(
    verdict: str,
    match: Optional[dict[str, Any]],
    rules: Optional[list[dict[str, Any]]] = None,
    *,
    criteria: Optional[dict[str, Any]] = None,
    # ADR-195: no default. ``None`` means "not resolvable", not "1h".
    bar_frequency: str | None,
) -> dict[str, Any]:
    if match is None:
        return {
            "verdict": verdict,
            "checks": [],
            "context": {"reason": "compute did not write usable IS metrics"},
        }
    metrics = _metrics_from_result(match)
    active_rules = rules or list(DEFAULT_ALPHA_CRITERIA["accepted"]["rules"])
    checks = []
    for rule in active_rules:
        field = str(rule.get("field") or "")
        op = str(rule.get("op") or "")
        threshold = float(rule.get("value"))
        actual = metrics.get(field)
        checks.append(
            {
                "name": f"IS {field}",
                "operator": _rule_operator_label(op),
                "threshold": threshold,
                "actual": actual,
                "passed": _rule_passed(actual, op, threshold) if actual is not None else False,
            }
        )
    # F1/F2 data-sufficiency checks alongside the metric rules.
    checks.extend(
        _data_sufficiency_checks(
            match,
            criteria if criteria is not None else DEFAULT_ALPHA_CRITERIA,
            bar_frequency,
        )
    )
    return {
        "verdict": verdict,
        "checks": checks,
        "context": {
            "peak_ir": metrics.get("peak_ir"),
            "positive_ic_ratio": match.get("positive_ic_ratio") if match else None,
        },
    }


def _execution_summary(
    *,
    campaign_name: str,
    job: dict[str, Any],
    loop_num: int,
    match: Optional[dict[str, Any]],
    compute_meta: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    universe = match.get("universe") if match else job.get("universe")
    summary = {
        "campaign_id": campaign_name,
        "loop": loop_num,
        "worldview_id": (match.get("worldview_id") if match else None) or job.get("worldview_id"),
        "universe_count": len(universe) if isinstance(universe, list) else None,
        "universe": universe if isinstance(universe, list) else [],
        "universe_sample": universe[:6] if isinstance(universe, list) else [],
        "is_start": (match.get("is_start") if match else None) or job.get("is_start"),
        "is_end": (match.get("is_end") if match else None) or job.get("is_end"),
        "holdout_oos_start": job.get("oos_start"),
        "holdout_oos_end": job.get("oos_end"),
        "computed_at": match.get("computed_at") if match else None,
        "compute_status": compute_meta.get("status") if compute_meta else None,
        "compute_started_at": compute_meta.get("started_at") if compute_meta else None,
        "compute_created_at": compute_meta.get("created_at") if compute_meta else None,
        "compute_worker": (
            compute_meta.get("backend") or compute_meta.get("worker") if compute_meta else None
        ),
        "alpha_family": compute_meta.get("alpha_family") if compute_meta else None,
    }
    field_data_gaps = merge_field_data_gaps([match, compute_meta])
    if field_data_gaps is not None:
        summary["field_data_gaps"] = field_data_gaps
    return summary


def _campaign_initial_context(job: dict[str, Any]) -> dict[str, Any]:
    universe = job.get("universe")
    is_start = job.get("is_start") or ""
    is_end = job.get("is_end") or ""
    oos_start = job.get("oos_start") or ""
    oos_end = job.get("oos_end") or ""
    worldview_id = str(job.get("worldview_id") or "")
    owner_user_id = str(job.get("user_id") or "")
    if worldview_id and owner_user_id and not (is_start and is_end and oos_start and oos_end):
        declared = _declared_research_period(worldview_id, owner_user_id)
        is_start = is_start or (declared.is_start.isoformat() if declared.is_start else "")
        is_end = is_end or (declared.is_end.isoformat() if declared.is_end else "")
        oos_start = oos_start or (declared.oos_start.isoformat() if declared.oos_start else "")
        oos_end = oos_end or (declared.oos_end.isoformat() if declared.oos_end else "")
    context = CampaignInitialContext(
        description=job.get("description") or "",
        alpha_family=job.get("alpha_family") or job.get("family") or "",
        worldview_id=worldview_id,
        max_loops=job.get("max_loops"),
        session_dir=job.get("session_dir") or "",
        is_start=is_start,
        is_end=is_end,
        oos_start=oos_start,
        oos_end=oos_end,
        universe_count=len(universe) if isinstance(universe, list) else None,
        universe=universe if isinstance(universe, list) else [],
    )
    return asdict(context)


@functools.lru_cache(maxsize=1)
def _worker_job_backend() -> Any:
    """Return the process-wide backend for the shared ``worker`` partition.

    Constructing a ``DynamoDBBackend`` builds a boto3 resource and loads the
    DynamoDB service model, so building one per lookup made compute-status
    reconciliation pay a fresh client for every eval job in a campaign. The
    partition is fixed and holds no per-user data, so one handle serves all
    callers. Returns ``None`` when no table is configured.
    """
    from rivus.config import load_config
    from rivus.store_dynamodb import DynamoDBBackend

    settings = load_config()
    if not settings.rivus_dynamo_table:
        return None
    return DynamoDBBackend(
        settings.rivus_dynamo_table,
        pk="worker",
        s3_bucket=settings.rivus_s3_bucket,
        region=settings.aws_region,
    )


def _read_worker_job_record(job_id: str) -> Optional[dict[str, Any]]:
    try:
        backend = _worker_job_backend()
        if backend is None:
            return None
        record = backend.read(f"worker-jobs/{job_id}")
    except Exception as exc:  # noqa: BLE001 - campaign detail must degrade gracefully.
        logger.debug(
            "worker_job_record_read_failed",
            extra={"job_id": job_id, "error": str(exc)},
        )
        return None
    return record if isinstance(record, dict) else None


def _reconcile_compute_meta_with_worker_status(
    store: Any,
    job_id: str,
    compute_meta: Optional[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    if not compute_meta:
        return compute_meta
    status = str(compute_meta.get("status") or "").lower()
    if status not in {"queued", "running", "in_progress"}:
        return compute_meta
    worker_record = _read_worker_job_record(job_id)
    worker_status = str((worker_record or {}).get("status") or "").lower()
    if worker_status not in {"completed", "failed", "interrupted", "cancelled"}:
        return compute_meta
    updates = {
        "status": worker_status,
        "finished_at": worker_record.get("finished_at"),
        "exit_code": worker_record.get("exit_code"),
        "error": worker_record.get("error"),
    }
    updates = {key: value for key, value in updates.items() if value is not None}
    try:
        merged = store.update_eval_meta(job_id, updates)
        return merged if isinstance(merged, dict) else {**compute_meta, **updates}
    except Exception as exc:  # noqa: BLE001 - visible read should still reconcile in memory.
        logger.debug(
            "compute_meta_worker_status_persist_failed",
            extra={"job_id": job_id, "status": worker_status, "error": str(exc)},
        )
        return {**compute_meta, **updates}


def _alpha_timeline(
    *,
    loop_num: int,
    verdict: str,
    notes: str,
    match: Optional[dict[str, Any]],
    compute_meta: Optional[dict[str, Any]] = None,
) -> list[dict[str, Any]]:
    timeline = [
        {"phase": "proposed", "status": "done", "detail": f"Loop {loop_num} proposal persisted."},
    ]
    if compute_meta:
        timeline.append(
            {
                "phase": "compute_dispatched",
                "status": compute_meta.get("status") or "done",
                "at": compute_meta.get("started_at") or compute_meta.get("created_at"),
                "detail": f"Compute IC job {compute_meta.get('job_id') or ''} was dispatched.".strip(),
            }
        )
    if match:
        timeline.extend(
            [
                {
                    "phase": "compute_completed",
                    "status": "done",
                    "at": match.get("computed_at"),
                    "detail": "Compute IC result artifact was written.",
                },
                {
                    "phase": "metrics_parsed",
                    "status": "done" if verdict != "REJECT_NO_METRICS" else "failed",
                    "detail": notes,
                },
            ]
        )
    else:
        timeline.append(
            {
                "phase": "compute_result_missing",
                "status": "failed",
                "detail": "No result artifact matched this proposal.",
            }
        )
    timeline.append({"phase": "gate_verdict", "status": verdict.lower(), "detail": notes})
    return timeline


def _prefer_fresher_compute_meta(
    existing: Optional[dict[str, Any]],
    candidate: dict[str, Any],
) -> dict[str, Any]:
    """Prefer terminal/OOS-bearing meta over a less-complete snapshot.

    Used when merging the eventually-consistent GSI-scanned bulk listing
    with the strongly-consistent per-event ``get_eval_meta`` read for the
    same job_id — the bulk scan must never regress a row that the
    consistent read already advanced to a more complete state.
    """
    if existing is None:
        return candidate
    if _has_oos_metric_evidence(candidate) and not _has_oos_metric_evidence(existing):
        return candidate
    if _has_oos_metric_evidence(existing) and not _has_oos_metric_evidence(candidate):
        return existing
    if _has_is_metric_evidence(candidate) and not _has_is_metric_evidence(existing):
        return candidate
    if _has_is_metric_evidence(existing) and not _has_is_metric_evidence(candidate):
        return existing
    # Equal evidence tier — prefer the row with the newer terminal timestamp.
    if _compute_job_match_timestamp(candidate) > _compute_job_match_timestamp(existing):
        return candidate
    return existing


def _derive_agent_campaign_hypotheses(
    campaign_name: str,
    job: dict[str, Any],
    *,
    events: Optional[list[dict[str, Any]]] = None,
) -> list[dict[str, Any]]:
    """Build rejected/promising hypothesis rows from proposals + IC artifacts."""
    job = _hydrated_campaign_job(campaign_name, job)
    _ensure_autoresearch_owner_index(campaign_name, job)
    store = _server._get_job_store()
    proposal_payload_cache: dict[int, Any] = job.setdefault("_proposal_payload_cache", {})

    def read_loop_proposals(loop_num: int) -> Any:
        if loop_num not in proposal_payload_cache:
            proposal_payload_cache[loop_num] = store.get_autoresearch_loop_proposals(
                campaign_name, loop_num
            )
        return proposal_payload_cache[loop_num]

    proposals: list[dict[str, Any]] = []
    max_loops = int(job.get("max_loops") or 1)
    if events is None:
        events = _read_campaign_events(campaign_name)
    if max_loops <= _CAMPAIGN_LOOP_FULL_SCAN_LIMIT:
        loop_nums = range(1, max_loops + 1)
    else:
        event_loop_nums: set[int] = set()
        for ev in events:
            if not isinstance(ev, dict):
                continue
            loop_raw = ev.get("loop")
            if loop_raw is None:
                continue
            try:
                event_loop_nums.add(int(loop_raw))
            except (TypeError, ValueError):
                pass
        loop_nums = sorted(
            event_loop_nums | set(range(1, min(max_loops, _CAMPAIGN_LOOP_INITIAL_SCAN_LIMIT) + 1))
        )

    for loop_num in loop_nums:
        data = read_loop_proposals(loop_num)
        loop_props = data.get("proposals", []) if isinstance(data, dict) else []
        if isinstance(loop_props, list):
            proposals.extend(
                [{**p, "_loop_num": loop_num} for p in loop_props if isinstance(p, dict)]
            )

    if not proposals:
        return []
    campaign_compute_metas = _campaign_compute_metas(campaign_name, job)
    migrated_proposals: list[dict[str, Any]] = []
    proposals_changed = False
    for loop_num in sorted({_proposal_loop_num(prop) for prop in proposals}):
        loop_props = [prop for prop in proposals if _proposal_loop_num(prop) == loop_num]
        normalized, changed = _migrate_proposal_alpha_ids(
            loop_props,
            loop_num,
            campaign_compute_metas,
        )
        migrated_proposals.extend([{**prop, "_loop_num": loop_num} for prop in normalized])
        if changed:
            proposals_changed = True
            if hasattr(store, "write_autoresearch_loop_proposals"):
                store.write_autoresearch_loop_proposals(
                    campaign_name,
                    loop_num,
                    [_strip_source_bodies(prop) for prop in normalized],
                )
    if proposals_changed:
        _invalidate_campaign_detail_cache(campaign_name)
    proposals = _dedupe_proposals(migrated_proposals)

    result_job_ids = {
        str(ev.get("job_id"))
        for ev in events
        if isinstance(ev, dict) and ev.get("event") == "compute_dispatched" and ev.get("job_id")
    }
    compute_meta_by_job: dict[str, dict[str, Any]] = dict(campaign_compute_metas)

    def index_dispatched_job(job_id: str, family_ref: Any) -> None:
        module, cls = _split_alpha_family_ref(family_ref)
        if module or cls:
            result_job_ids.add(job_id)

    # These stay point reads of each dispatched job's meta on purpose: the
    # campaign-scoped listing above is an eventually-consistent bulk read and
    # can lag a just-written OOS result, so the per-job read is the
    # authoritative one (see
    # test_oos_admission_completion_survives_stale_bulk_scan). What changed is
    # that they are issued as one BatchGetItem instead of one GetItem per
    # dispatched job — the N+1 that made campaign detail latency scale with
    # hypothesis count.
    dispatched_job_ids = [
        str(ev["job_id"])
        for ev in events
        if isinstance(ev, dict) and ev.get("event") == "compute_dispatched" and ev.get("job_id")
    ]
    try:
        dispatched_metas = store.batch_get_eval_metas(dispatched_job_ids)
    except Exception as exc:  # noqa: BLE001 - non-deterministic store I/O.
        # A batched read fails for the whole chunk, where a point read degrades
        # to None for just the one job. Falling back to point reads keeps a
        # single transient error (or one malformed id) from flipping every
        # hypothesis in the campaign to PENDING at once.
        logger.warning(
            "agent_campaign_dispatched_meta_batch_read_failed",
            extra={
                "campaign_id": campaign_name,
                "job_count": len(dispatched_job_ids),
                "error": str(exc),
            },
        )
        dispatched_metas = {}
        for dispatched_job_id in dispatched_job_ids:
            try:
                fallback_meta = store.get_eval_meta(dispatched_job_id)
            except Exception as point_exc:  # noqa: BLE001 - event identity may be enough.
                logger.debug(
                    "agent_campaign_dispatched_meta_read_failed",
                    extra={
                        "campaign_id": campaign_name,
                        "job_id": dispatched_job_id,
                        "error": str(point_exc),
                    },
                )
                continue
            if isinstance(fallback_meta, dict):
                dispatched_metas[dispatched_job_id] = fallback_meta

    for ev in events:
        if not isinstance(ev, dict):
            continue
        if ev.get("event") != "compute_dispatched" or not ev.get("job_id"):
            continue
        job_id = str(ev["job_id"])
        index_dispatched_job(job_id, ev.get("alpha_family"))
        meta = dispatched_metas.get(job_id)
        if isinstance(meta, dict):
            meta = _reconcile_compute_meta_with_worker_status(store, job_id, meta) or meta
            compute_meta_by_job[job_id] = meta
            index_dispatched_job(job_id, meta.get("alpha_family"))
    for job_id, meta in list(campaign_compute_metas.items()):
        meta = _reconcile_compute_meta_with_worker_status(store, job_id, meta) or meta
        compute_meta_by_job[job_id] = _prefer_fresher_compute_meta(
            compute_meta_by_job.get(job_id), meta
        )
        index_dispatched_job(job_id, meta.get("alpha_family"))
    result_rows = _read_agent_campaign_ic_results(
        result_job_ids,
        compute_meta_by_job,
    )
    result_index = CampaignLoopResultIndex()
    for result_row in result_rows:
        result_index.add_result(result_row)
    rows: list[dict[str, Any]] = []
    for prop in proposals:
        result_index.add_proposal(prop)
    campaign_running = not _server._is_terminal_status(str(job.get("status") or "running"))
    dispatched_without_result = any(
        type(ev) is dict and ev.get("event") == "compute_dispatched" for ev in events
    ) and not any(type(ev) is dict and ev.get("event") == "compute_result" for ev in events)
    criteria_full, criteria_bar_frequency = _criteria_and_frequency_for_job(job)
    criteria_rules = list((criteria_full.get("accepted") or {}).get("rules") or [])
    for prop in proposals:
        loop_num = int(prop.get("_loop_num") or 1)
        match = result_index.match_for_proposal(prop, loop_num)
        compute_meta = None
        compute_job_id = match.get("job_id") if match else None
        best_compute_job_id = _best_compute_job_match_for_proposal(
            prop=prop,
            loop_num=loop_num,
            compute_meta_by_job=compute_meta_by_job,
        )
        if compute_job_id is None:
            compute_job_id = best_compute_job_id
        elif best_compute_job_id is not None and best_compute_job_id != str(compute_job_id):
            matched_compute_meta = compute_meta_by_job.get(str(compute_job_id))
            if matched_compute_meta is not None and _compute_job_has_stale_terminal_status(
                matched_compute_meta
            ):
                compute_job_id = best_compute_job_id
                match = None
        peak_ic = match.get("peak_ic") if match else None
        if compute_job_id:
            compute_meta = compute_meta_by_job.get(str(compute_job_id))
            if compute_meta is None:
                try:
                    maybe_meta = store.get_eval_meta(str(compute_job_id))
                    compute_meta = maybe_meta if isinstance(maybe_meta, dict) else None
                except Exception as exc:  # noqa: BLE001 - read-model enrichment is best-effort.
                    logger.debug(
                        "agent_campaign_compute_meta_read_failed",
                        extra={
                            "campaign_id": campaign_name,
                            "job_id": compute_job_id,
                            "error": str(exc),
                        },
                    )
            compute_meta = _reconcile_compute_meta_with_worker_status(
                store,
                str(compute_job_id),
                compute_meta,
            )
        # ADR-111: per-candidate OOS-admission lifecycle, joined from the durable
        # eval-job metas. This is the only place the join can happen — the DAG
        # node reads this read model over HTTP and never sees compute metas.
        oos_admission_state = _derive_oos_admission_state(
            prop=prop,
            loop_num=loop_num,
            compute_meta_by_job=compute_meta_by_job,
        )
        compute_status = str((compute_meta or {}).get("status") or "").lower()
        oos_peak_ic = match.get("oos_peak_ic") if match else None
        oos_ic_by_horizon = match.get("oos_ic_by_horizon") if match else None
        has_oos_metrics = _has_oos_metric_evidence(match or {})
        is_metrics = _metrics_from_result(match)
        is_rule_accepted = _accepted_by_rules(is_metrics, criteria_rules) if match else False
        # F1/F2: an IS that clears the metric rules but rests on too few IC
        # observations or a truncated panel is data-starved, not accepted. A
        # LEGACY_EVIDENCE_MISSING reason (evidence never computed) is surfaced
        # but does NOT block acceptance or flip pool_status — only a
        # state-flipping rejection does.
        # ADR-195: a None frequency means the job named no resolvable worldview,
        # so the F1/F2 gate CANNOT be evaluated. Skipping it is the honest
        # outcome; guessing a frequency would make the gate's observation floor
        # wrong by the ratio of the two frequencies.
        data_gate_reason = (
            _data_gate_reason(match, criteria_full, criteria_bar_frequency)
            if is_rule_accepted and criteria_bar_frequency is not None
            else None
        )
        is_accepted = is_rule_accepted and not rejection_flips_pool_status(data_gate_reason)
        oos_metrics = _oos_metrics_from_result(match)
        # Anti-overfitting Layer 9: an IS/OOS peak_ic divergence beyond tolerance
        # rejects OOS admission even when the IS and OOS metric rules both pass
        # individually — only evaluated when OOS evidence exists, so an IS-only
        # (pre-OOS) alpha is never affected.
        divergence_reason = (
            divergence_gate_rejection_reason(
                {"is_peak_ic": is_metrics.get("peak_ic"), "oos_peak_ic": oos_metrics.get("peak_ic")}
            )
            if has_oos_metrics
            else None
        )
        oos_accepted = (
            _accepted_by_rules(oos_metrics, criteria_rules) and divergence_reason is None
            if has_oos_metrics
            else False
        )
        if match is None and compute_status in {"interrupted", "cancelled"}:
            verdict = "INTERRUPTED"
            notes = "Compute IC job was interrupted before IS metrics were written."
        elif (
            match is None
            and compute_status == "failed"
            and _compute_failed_from_symbol_format_rejection(compute_meta)
        ):
            verdict = str(NoIcEvidenceVerdict.SYMBOL_REJECTED)
            notes = (
                "Compute IC job failed because a live bar-fetch candidate vendor "
                "rejected the ticker's wire-format symbol outright before IS "
                "metrics could be computed."
            )
        elif (
            match is None
            and compute_status == "failed"
            and _compute_failed_from_bar_fetch_exhaustion(compute_meta)
        ):
            verdict = str(NoIcEvidenceVerdict.DATA_SOURCE_EXHAUSTED)
            notes = (
                "Compute IC job failed because every live bar-fetch candidate for "
                "the requested window was rate-limited, failed, or returned no "
                "data before IS metrics could be computed."
            )
        elif match is None and compute_status == "failed":
            verdict = "FAILED"
            notes = "Compute IC job failed before usable IS metrics were written."
        elif match is None and compute_status in {"complete", "completed", "succeeded"}:
            verdict = "REJECT_NO_METRICS"
            notes = "Compute IC job completed without usable IS metrics."
        elif match is None and (
            campaign_running or (compute_job_id is not None and dispatched_without_result)
        ):
            verdict = "PENDING"
            notes = "Proposed; waiting for IS compute result."
        elif match is None and compute_job_id is None:
            verdict = str(NoIcEvidenceVerdict.NEVER_DISPATCHED)
            notes = "Proposal was not dispatched to compute before the campaign finished."
        elif peak_ic is None:
            verdict = "REJECT_NO_METRICS"
            notes = _no_metrics_reason(match)
        elif is_rule_accepted and rejection_flips_pool_status(data_gate_reason):
            verdict = str(data_gate_reason)
            if data_gate_reason is AlphaRejectionReason.INSUFFICIENT_DATA:
                notes = (
                    "Cleared IS metric rules but the evaluation covered too little of the "
                    "requested panel (instruments/IS span below the coverage floor); "
                    "rejected as data-starved before OOS admission."
                )
            else:
                notes = (
                    "Cleared IS metric rules but peak IC rests on too few cross-sectional "
                    "observations for the worldview bar frequency; rejected before OOS admission."
                )
        elif is_accepted and has_oos_metrics:
            if oos_accepted:
                verdict = "ALPHA_ACCEPTED"
                notes = "Passed IS and once-per-freeze OOS admission validation."
            elif divergence_reason is not None:
                verdict = "REJECTED_OOS"
                notes = (
                    "Passed IS and OOS metric rules individually, but the IS/OOS peak_ic "
                    "divergence gap exceeded the anti-overfitting tolerance."
                )
            else:
                verdict = "REJECTED_OOS_GATE_FAILED"
                notes = "Passed IS, but failed once-per-freeze OOS admission validation."
        elif is_accepted:
            verdict = "PROMISING"
            notes = "Passed worldview IS criteria; OOS admission validation is pending for the frozen candidate."
        else:
            verdict = "REJECTED"
            notes = "Rejected by worldview IS criteria before OOS admission validation."

        proposal_detail = _proposal_detail_fields(
            prop,
            _compute_meta_for_proposal_detail(compute_meta),
        )
        field_data_gaps = merge_field_data_gaps([match, compute_meta])

        is_ml_campaign_proposal = (
            # Launch meta stores the mode under "mode"; "campaign_mode" is the
            # legacy key kept for rows persisted before the rename.
            str(job.get("campaign_mode") or job.get("mode") or "") == CampaignMode.ML
            or str(job.get(_server.AUTORESEARCH_KIND_FIELD) or "") == "ml_campaign"
            or str(prop.get("experiment_type") or "") == "ml_campaign"
        )
        if is_ml_campaign_proposal:
            slug = str(prop.get("slug") or prop.get("job_id") or f"ml-loop-{loop_num}")
            row = {
                "slug": slug,
                "alpha_id": None,
                "experiment_type": "ml_campaign",
                "title": prop.get("title") or prop.get("hypothesis") or slug,
                "family": "",
                "alpha_family_module": None,
                "alpha_family_class": None,
                "verdict": prop.get("verdict") or verdict,
                "hypothesis": proposal_detail["hypothesis"],
                "notes": prop.get("notes") or notes,
                "alpha_logic": proposal_detail["alpha_logic"],
                "detail_status": proposal_detail.get("detail_status"),
                "validation_error": proposal_detail.get("validation_error"),
                "execution": _execution_summary(
                    campaign_name=campaign_name,
                    job=job,
                    loop_num=loop_num,
                    match=match,
                    compute_meta=compute_meta,
                ),
                "gate": None,
                "timeline": [],
                "date": prop.get("submitted_at") or job.get("finished_at") or "",
                "job_id": str(prop.get("job_id")) if prop.get("job_id") else None,
                "metrics": prop.get("metrics"),
                "peak_ic": None,
                "peak_ir": None,
                "residual_ic": None,
                "positive_ic_ratio": None,
                "ic_by_horizon": None,
                "oos_peak_ic": None,
                "oos_peak_ir": None,
                "oos_residual_ic": None,
                "oos_ic_by_horizon": None,
                "is_sharpe": None,
                "oos_sharpe": None,
                # ML rows never enter the OOS admission gate; the field is kept
                # present so no consumer has to branch on a missing key.
                OOS_ADMISSION_STATE_ROW_FIELD: (OosAdmissionState.not_dispatched().to_payload()),
            }
            rows.append(row)
            continue

        raw_alpha_id = prop.get("alpha_id") or (match.get("alpha_id") if match else None)
        alpha_id = _required_alpha_id(
            raw_alpha_id,
            f"campaign {campaign_name} proposal {_proposal_display_key(prop)}",
        )
        row = {
            "slug": str(prop.get("slug") or alpha_id),
            "alpha_id": str(alpha_id),
            "title": prop.get("title") or alpha_id,
            "family": prop.get("alpha_family_module") or prop.get("family") or "",
            "alpha_family_module": prop.get("alpha_family_module"),
            "alpha_family_class": prop.get("alpha_family_class"),
            # Optional per-hypothesis lineage link (parent candidate's slug).
            # Surfaced onto the row so the deterministic lineage builder can chain
            # descendants across the campaign's rows; absent = root (None).
            "parent_slug": prop.get("parent_slug"),
            "verdict": verdict,
            "hypothesis": proposal_detail["hypothesis"],
            "notes": notes,
            "alpha_logic": proposal_detail["alpha_logic"],
            "detail_status": proposal_detail.get("detail_status"),
            "validation_error": proposal_detail.get("validation_error"),
            "execution": _execution_summary(
                campaign_name=campaign_name,
                job=job,
                loop_num=loop_num,
                match=match,
                compute_meta=compute_meta,
            ),
            "gate": _gate_evaluation(
                verdict,
                match,
                criteria_rules,
                criteria=criteria_full,
                bar_frequency=criteria_bar_frequency,
            ),
            "data_sufficiency": (str(data_gate_reason) if data_gate_reason is not None else None),
            "field_data_gaps": field_data_gaps,
            "timeline": (
                [
                    {
                        "phase": "proposed",
                        "status": "done",
                        "detail": f"Loop {loop_num} proposal persisted.",
                    },
                    {
                        "phase": "compute_result",
                        "status": "pending",
                        "detail": "Waiting for IS compute result.",
                    },
                ]
                if verdict == "PENDING"
                else _alpha_timeline(
                    loop_num=loop_num,
                    verdict=verdict,
                    notes=notes,
                    match=match,
                    compute_meta=compute_meta,
                )
            ),
            "date": match.get("computed_at") if match else job.get("finished_at") or "",
            "job_id": str(compute_job_id) if compute_job_id else None,
            "worldview_id": (match.get("worldview_id") if match else None)
            or job.get("worldview_id"),
            "alpha_source_alpha_id": match.get("alpha_source_alpha_id") if match else None,
            "alpha_timeseries_id": match.get("alpha_timeseries_id") if match else None,
            "source_ref": match.get("source_ref") if match else None,
            "source_version_id": match.get("source_version_id") if match else None,
            "source_object_key": match.get("source_object_key") if match else None,
            "code_hash": match.get("code_hash") if match else None,
            "peak_ic": peak_ic,
            "peak_ir": match.get("peak_ir") if match else None,
            "residual_ic": match.get("residual_ic") if match else None,
            "positive_ic_ratio": match.get("positive_ic_ratio") if match else None,
            "signal_transform": match.get("signal_transform") if match else None,
            "ic_by_horizon": match.get("ic_by_horizon") if match else None,
            "field_coverage_summary": match.get("field_coverage_summary") if match else None,
            "skipped_fields": match.get("skipped_fields") if match else None,
            "missing_instruments_by_field": (
                match.get("missing_instruments_by_field") if match else None
            ),
            "total_field_coverage_skip_count": (
                match.get("total_field_coverage_skip_count") if match else None
            ),
            "zero_instruments_qualified_due_to_field_coverage": (
                match.get("zero_instruments_qualified_due_to_field_coverage") if match else None
            ),
            "oos_peak_ic": oos_peak_ic,
            "oos_peak_ir": match.get("oos_peak_ir") if match else None,
            "oos_residual_ic": match.get("oos_residual_ic") if match else None,
            "oos_ic_by_horizon": oos_ic_by_horizon,
            # Keep legacy fields present so existing UI/tests that display
            # Sharpe-oriented rows do not branch on missing keys.
            "is_sharpe": None,
            "oos_sharpe": None,
            OOS_ADMISSION_STATE_ROW_FIELD: oos_admission_state.to_payload(),
        }
        row.update(
            {
                key: value
                for key, value in proposal_detail.items()
                if key
                in {
                    "economic_rationale",
                    "expected_mechanism",
                    "falsification_criteria",
                    "mechanism",
                    "source_ref",
                    "source_version_id",
                    "source_object_key",
                    "code_hash",
                }
            }
        )
        if field_data_gaps is None:
            row.pop("field_data_gaps", None)
        rows.append(row)
    return rows


def _derive_agent_campaign_logs(
    campaign_name: str,
    job: dict[str, Any],
    rows: Optional[list[dict[str, Any]]] = None,
) -> list[str]:
    """Build a compact log tail for agent campaigns from durable artifacts."""
    if rows is None:
        rows = _derive_agent_campaign_hypotheses(campaign_name, job)
    if not rows:
        return []
    rows_by_loop: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        execution = row.get("execution") if isinstance(row.get("execution"), dict) else {}
        loop_num = int(execution.get("loop") or 1)
        rows_by_loop.setdefault(loop_num, []).append(row)

    lines: list[str] = []
    survivors = 0
    for loop_num in sorted(rows_by_loop):
        loop_rows = rows_by_loop[loop_num]
        lines.append(f"Loop {loop_num} evaluated: {len(loop_rows)} candidate(s)")
        for row in loop_rows:
            slug = row.get("slug") or row.get("alpha_family_class") or "candidate"
            verdict = row.get("verdict") or "unknown"
            peak_ic = row.get("peak_ic")
            if verdict == "PROMISING":
                survivors += 1
            if verdict in _CAMPAIGN_NO_IS_METRICS_VERDICTS:
                lines.append(
                    f"[{slug}] {verdict}: {row.get('notes') or 'compute did not produce IS metrics'}"
                )
            elif peak_ic is None:
                lines.append(f"[{slug}] {verdict}: no usable IC metrics")
            elif verdict == "ALPHA_ACCEPTED":
                lines.append(
                    f"[{slug}] {verdict}: is_peak_ic={peak_ic!r}, oos_peak_ic={row.get('oos_peak_ic')!r}"
                )
            elif verdict == "REJECTED_OOS_GATE_FAILED":
                lines.append(
                    f"[{slug}] {verdict}: is_peak_ic={peak_ic!r}, oos_peak_ic={row.get('oos_peak_ic')!r}"
                )
            else:
                lines.append(f"[{slug}] {verdict}: peak_ic={peak_ic!r} (OOS admission pending)")
    lines.append(
        f"Campaign {job.get('status', 'unknown')}: evaluated={len(rows)}, survivors={survivors}"
    )
    return lines[-30:]


def _pending_hypotheses_from_loops(loops: Any) -> list[dict[str, Any]]:
    return _loop_read_model_pending_hypotheses_from_loops(
        loops,
        required_alpha_id=_required_alpha_id,
        proposal_detail_fields=_proposal_detail_fields,
    )


def _derive_agent_campaign_activity_logs(
    campaign_name: str,
    job: dict[str, Any],
    *,
    rows: Optional[list[dict[str, Any]]] = None,
    loops: Optional[dict[str, Any]] = None,
    events: Optional[list[dict[str, Any]]] = None,
) -> list[str]:
    return _loop_read_model_derive_activity_logs(
        campaign_name,
        job,
        rows=rows,
        loops=loops,
        derive_evaluated_logs=_derive_agent_campaign_logs,
        read_events=(lambda _name: events) if events is not None else _read_campaign_events,
    )


def _default_loop_stages(status: str) -> dict[int, str]:
    return _loop_read_model_default_loop_stages(
        status,
        is_terminal_status=_server._is_terminal_status,
    )


def _pending_loop_stages(existing_stages: Any, *, compute_dispatched: bool) -> dict[int, str]:
    # typed-product-ignore: persisted campaign read-model boundary
    existing = existing_stages if isinstance(existing_stages, dict) else {}
    stages: dict[int, str] = {}
    for stage in range(1, 7):
        current = str(existing.get(stage) or existing.get(str(stage)) or "")
        if current == "done":
            stages[stage] = "done"
        elif compute_dispatched and stage < 4:
            stages[stage] = "done"
        elif compute_dispatched and stage == 4:
            stages[stage] = current if current == "active" else "active"
        elif not compute_dispatched and stage < 3:
            stages[stage] = "done"
        else:
            stages[stage] = current if current in {"active", "failed"} else "pending"
    return stages


def _loop_progress_from_durable_state(
    campaign_name: str,
    job: dict[str, Any],
    hypotheses: list[dict[str, Any]],
    *,
    events: Optional[list[dict[str, Any]]] = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the campaign loop read model from persisted events/proposals/results."""
    store = _server._get_job_store()
    proposal_payload_cache: dict[int, Any] = job.setdefault("_proposal_payload_cache", {})

    def read_loop_proposals(loop_num: int) -> Any:
        if loop_num not in proposal_payload_cache:
            proposal_payload_cache[loop_num] = store.get_autoresearch_loop_proposals(
                campaign_name, loop_num
            )
        return proposal_payload_cache[loop_num]

    status = str(job.get("status") or "running")
    max_loops = int(job.get("max_loops") or 0)
    loops: dict[int, dict[str, Any]] = {}
    pending_rows_seen = False

    def ensure_loop(loop_num: int) -> dict[str, Any]:
        nonlocal max_loops
        if loop_num > max_loops:
            max_loops = loop_num
        if loop_num not in loops:
            loops[loop_num] = {
                "status": "complete" if _server._is_terminal_status(status) else "pending",
                "stages": _default_loop_stages(status),
                "hypotheses": {},
                "proposalsCount": 0,
                "evaluated": 0,
                "accepted": 0,
            }
        return loops[loop_num]

    if events is None:
        events = _read_campaign_events(campaign_name)

    for ev in events:
        if not isinstance(ev, dict):
            continue
        loop_raw = ev.get("loop")
        try:
            loop_num = int(loop_raw) if loop_raw is not None else None
        except (TypeError, ValueError):
            loop_num = None
        event_type = ev.get("event")
        if loop_num is None:
            continue
        loop = ensure_loop(loop_num)
        if event_type == CampaignEventType.LOOP_START:
            loop["status"] = "running"
        elif event_type == CampaignEventType.STAGE_START:
            stage = ev.get("stage")
            if isinstance(stage, int):
                stages = dict(loop.get("stages") or {})
                for prior in range(1, stage):
                    if stages.get(prior) == "active":
                        stages[prior] = "done"
                    else:
                        stages.setdefault(prior, "done")
                stages[stage] = "active"
                loop["stages"] = stages
                loop["status"] = "running"
        elif event_type == CampaignEventType.PROPOSALS:
            proposals = ev.get("proposals")
            if isinstance(proposals, list):
                _loop_read_model_apply_proposals_to_loop(
                    loop,
                    proposals,
                    loop_num,
                    dedupe_proposals=_dedupe_proposals,
                    proposal_alpha_id=_proposal_alpha_id,
                    required_alpha_id=_required_alpha_id,
                    proposal_detail_fields=_proposal_detail_fields,
                    preserve_proposals_count=False,
                )
        elif event_type == CampaignEventType.LOOP_END:
            loop["status"] = "complete"
            loop["stages"] = {stage: "done" for stage in range(1, 7)}

    proposal_loop_nums = set(loops)
    for row in hypotheses:
        execution = row.get("execution") if isinstance(row.get("execution"), dict) else {}
        try:
            loop_num = int(execution.get("loop") or 1)
        except (TypeError, ValueError):
            loop_num = 1
        proposal_loop_nums.add(loop_num)
    if max_loops <= _CAMPAIGN_LOOP_FULL_SCAN_LIMIT:
        proposal_loop_nums.update(range(1, max_loops + 1))
    else:
        proposal_loop_nums.update(range(1, min(max_loops, _CAMPAIGN_LOOP_INITIAL_SCAN_LIMIT) + 1))

    for loop_num in sorted(n for n in proposal_loop_nums if n >= 1):
        try:
            data = read_loop_proposals(loop_num)
        except Exception as exc:  # noqa: BLE001 - best-effort read-model enrichment.
            logger.debug(
                "campaign_detail_proposals_read_failed",
                extra={"campaign_id": campaign_name, "loop": loop_num, "error": str(exc)},
            )
            continue
        proposals = data.get("proposals", []) if isinstance(data, dict) else []
        if not isinstance(proposals, list) or not proposals:
            continue
        loop = ensure_loop(loop_num)
        _loop_read_model_apply_proposals_to_loop(
            loop,
            proposals,
            loop_num,
            dedupe_proposals=_dedupe_proposals,
            proposal_alpha_id=_proposal_alpha_id,
            required_alpha_id=_required_alpha_id,
            proposal_detail_fields=_proposal_detail_fields,
            preserve_proposals_count=True,
        )

    # Per-loop "accepted" must use the same admission-aware verdict set as the
    # top-level counter (``_sync_campaign_counters_from_hypotheses``): for an
    # OOS-admission campaign a PROMISING row is pending admission, not accepted.
    accepting_verdicts = _campaign_accepting_verdicts(job)
    for row in hypotheses:
        execution = row.get("execution") if isinstance(row.get("execution"), dict) else {}
        loop_num = int(execution.get("loop") or 1)
        loop = ensure_loop(loop_num)
        alpha_id = _required_alpha_id(
            row.get("alpha_id") or row.get("slug"),
            f"campaign detail row {_proposal_display_key(row)}",
        )
        slug = row.get("slug") or alpha_id
        verdict = row.get("verdict")
        pending = verdict == "PENDING"
        pending_compute_dispatched = pending and bool(row.get("job_id"))
        if pending:
            pending_rows_seen = True
        existing = loop["hypotheses"].get(alpha_id) or loop["hypotheses"].get(slug)
        existing_detail = existing if isinstance(existing, dict) else {}
        loop["hypotheses"][alpha_id] = {
            "slug": slug,
            "alpha_id": alpha_id,
            "title": row.get("title") or alpha_id,
            "family": row.get("family") or "",
            "alpha_family_class": row.get("alpha_family_class")
            or existing_detail.get("alpha_family_class"),
            "hypothesis": row.get("hypothesis") or existing_detail.get("hypothesis") or "",
            "economic_rationale": row.get("economic_rationale")
            or existing_detail.get("economic_rationale"),
            "expected_mechanism": row.get("expected_mechanism")
            or existing_detail.get("expected_mechanism"),
            "falsification_criteria": row.get("falsification_criteria")
            or existing_detail.get("falsification_criteria"),
            "mechanism": row.get("mechanism") or existing_detail.get("mechanism"),
            "source_ref": row.get("source_ref") or existing_detail.get("source_ref"),
            "source_version_id": row.get("source_version_id")
            or existing_detail.get("source_version_id"),
            "source_object_key": row.get("source_object_key")
            or existing_detail.get("source_object_key"),
            "code_hash": row.get("code_hash") or existing_detail.get("code_hash"),
            "alpha_logic": row.get("alpha_logic") or existing_detail.get("alpha_logic"),
            "field_data_gaps": row.get("field_data_gaps") or existing_detail.get("field_data_gaps"),
            "complexity_estimate": "",
            "status": (
                "impl_done"
                if pending_compute_dispatched
                else ("proposed" if pending else "verdict")
            ),
            "impl_result": (
                "success"
                if pending_compute_dispatched
                else (None if pending else ("success" if row.get("job_id") else None))
            ),
            "verdict": None if pending else verdict,
            "job_id": row.get("job_id") or existing_detail.get("job_id"),
            "is_peak_ic": row.get("peak_ic"),
            "oos_peak_ic": None,
        }
        if not pending:
            loop["evaluated"] = max(int(loop.get("evaluated") or 0), len(loop["hypotheses"]))
        if str(verdict or "").upper() in accepting_verdicts:
            loop["accepted"] = int(loop.get("accepted") or 0) + 1
        if pending:
            loop["status"] = "waiting_for_is_metrics"
            loop["stages"] = _pending_loop_stages(
                loop.get("stages"),
                compute_dispatched=pending_compute_dispatched,
            )
        elif _server._is_terminal_status(status):
            loop["status"] = "complete"
            loop["stages"] = {stage: "done" for stage in range(1, 7)}

    if max_loops == 0:
        max_loops = max(loops.keys(), default=0)
    current_loop = max(loops.keys(), default=0)
    if status == "running":
        loop_status = "waiting_for_first_loop" if current_loop == 0 else "running"
    elif status == "complete" and pending_rows_seen:
        loop_status = "waiting_for_is_metrics"
    elif status == "complete":
        loop_status = "complete"
    elif status in {"failed", "interrupted"}:
        loop_status = status
    else:
        loop_status = status or "unknown"
    loops_completed = sum(1 for loop in loops.values() if loop.get("status") == "complete")
    summary = {
        "max_loops": max_loops,
        "current_loop": current_loop,
        "loop_status": loop_status,
        "loops_completed": loops_completed,
    }
    return {str(k): v for k, v in sorted(loops.items())}, summary


_CAMPAIGN_PENDING_VERDICTS: frozenset[str] = frozenset({"", "PENDING", "PROMISING"})
_CAMPAIGN_ACCEPTED_VERDICTS: frozenset[str] = frozenset({"ALPHA_ACCEPTED"})
# A compute job existed and failed. Derived from the ADR-200 partition, so
# NEVER_DISPATCHED can never leak in: `CampaignComputeHealth.failed` and
# `never_dispatched` are deliberate complements (see alpha_criteria.py), and a
# proposal with no job never "failed compute".
_CAMPAIGN_FAILED_COMPUTE_VERDICTS: frozenset[str] = (
    frozenset({"FAILED", "INTERRUPTED"}) | COMPUTE_JOB_FAILED_VERDICTS
)
# Every verdict whose row has no IS metrics to print, so the campaign log and
# the ideator's continuation prompt must show its `notes` instead of claiming
# "no usable IC metrics" -- which for a never-dispatched proposal is a false
# statement to the LLM that proposed it.
_CAMPAIGN_NO_IS_METRICS_VERDICTS: frozenset[str] = (
    _CAMPAIGN_FAILED_COMPUTE_VERDICTS | NEVER_DISPATCHED_VERDICTS
)


def _campaign_compute_health(hypotheses: list[dict[str, Any]]) -> CampaignComputeHealth:
    """Project the per-hypothesis verdicts into a campaign-level compute-health count.

    Folds over verdicts ALREADY computed for the rows -- deliberately never
    re-reads ``compute_meta``. Every improvement to the per-row classifiers
    therefore flows into this rollup for free, and the rollup cannot disagree
    with the rows it summarizes. Re-deriving from the raw meta would make this a
    fourth classifier keyed off ``compute_meta`` fields, which is precisely the
    bug shape fixed twice in PR #1672 and PR #1684.

    Reuses ``_CAMPAIGN_FAILED_COMPUTE_VERDICTS`` -- the same set
    ``_reconcile_terminal_campaign_status`` uses to decide a campaign failed
    wholesale -- so the surfaced count and the campaign's own terminal status
    can never disagree about what "failed compute" means.

    ``never_dispatched`` reads the ``NEVER_DISPATCHED`` verdict directly (ADR-200).
    Both this rollup and ``_all_hypotheses_never_dispatched`` previously had to
    reproduce one ``(REJECT_NO_METRICS, no compute identity)`` predicate pair
    exactly to stay in agreement; now the single branch that knows
    ``compute_job_id is None`` records that in the verdict, and the two consumers
    have nothing left to disagree about.

    That also retires a known ceiling this carried: an ML-campaign row takes
    ``job_id`` from the proposal object rather than from the ``compute_job_id``
    that drove its verdict, so a stale proposal ``job_id`` used to read as
    "dispatched" here and go uncounted. The verdict is derived from
    ``compute_job_id`` alone, so that miscount is gone rather than inherited.
    """
    by_verdict: dict[str, int] = {}
    never_dispatched = 0
    total = 0
    for row in hypotheses:
        if not isinstance(row, dict):
            continue
        total += 1
        verdict = str(row.get("verdict") or "").upper()
        if verdict in _CAMPAIGN_FAILED_COMPUTE_VERDICTS:
            by_verdict[verdict] = by_verdict.get(verdict, 0) + 1
        # The verdict itself now carries this (ADR-200) -- the row is written
        # NEVER_DISPATCHED at the one branch that knows `compute_job_id is None`,
        # so this no longer reconstructs the fact from a paired identity
        # predicate that `_all_hypotheses_never_dispatched` had to reproduce
        # exactly to stay in agreement.
        elif verdict in NEVER_DISPATCHED_VERDICTS:
            never_dispatched += 1
    return CampaignComputeHealth(
        total=total,
        failed=sum(by_verdict.values()),
        never_dispatched=never_dispatched,
        by_verdict=dict(sorted(by_verdict.items())),
    )


_CAMPAIGN_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {"complete", "completed", "failed", "interrupted", "cancelled", "canceled"}
)
_ALL_DISPATCHES_FAILED_FRAGMENT: Final[str] = (
    "DAG node 'dispatch_eval' failed: All dispatches failed:"
)
_ALPHA_FAMILY_VALIDATION_FAILED_FRAGMENT: Final[str] = "alpha_family_code failed validation"
_AGENT_CAMPAIGN_NO_ACTIVE_TASK_REASON: Final[str] = (
    "agent worker has no active campaign task for this running metadata row"
)
_AGENT_CAMPAIGN_AUTO_RECOVERY_MESSAGE: Final[str] = (
    "Campaign automatically resumed after the agent worker lost its in-memory task."
)
_AGENT_CAMPAIGN_LIVE_STATUS_NOT_FOUND: Final[str] = "not_found"
_AGENT_CAMPAIGN_WORKER_LOST_TASK_REASON: Final[str] = (
    "Agent worker no longer has this campaign task in memory (process "
    "restart or crash); no failure detail was recorded before it was lost."
)


def _is_liveness_interrupted_campaign(job: dict[str, Any]) -> bool:
    """Return true for the synthetic liveness interruption this module creates."""
    return (
        str(job.get("status") or "").lower() == "interrupted"
        and str(job.get("error") or "").strip() == _AGENT_CAMPAIGN_NO_ACTIVE_TASK_REASON
    )


def _is_candidate_validation_failed_campaign(job: dict[str, Any]) -> bool:
    if str(job.get("status") or "").lower() != "failed":
        return False
    error = str(job.get("error") or job.get("failure_reason") or job.get("status_reason") or "")
    return (
        _ALL_DISPATCHES_FAILED_FRAGMENT in error
        and _ALPHA_FAMILY_VALIDATION_FAILED_FRAGMENT in error
    )


def _row_has_active_pending_compute(row: dict[str, Any]) -> bool:
    if str(row.get("verdict") or "").upper() != "PENDING":
        return False
    if not row.get("job_id"):
        return True
    execution = row.get("execution")
    if not isinstance(execution, dict):
        return True
    compute_status = str(execution.get("compute_status") or "").lower()
    if not compute_status:
        return True
    return compute_status in _CHILD_COMPUTE_PENDING_STATUSES


def _compute_completed_without_signal_store(compute_meta: Optional[dict[str, Any]]) -> bool:
    """True when the evaluator ran to completion but persisted no signal store.

    Keyed off the durable ``signal_store_path`` the evaluator writes into its own
    eval meta (``alpha_eval_cli.run_alpha_eval_config``), not off error text: a
    missing signal store is NOT a job failure there -- the CLI logs
    ``alpha_eval_signal_scores_absent`` and completes -- so no failure message for
    this case is ever produced to match on.
    """
    if not isinstance(compute_meta, dict):
        return False
    if str(compute_meta.get("status") or "").lower() not in _COMPUTE_JOB_COMPLETED_STATUSES:
        return False
    return not str(compute_meta.get("signal_store_path") or "").strip()


def _compute_failed_from_bar_fetch_exhaustion(compute_meta: Optional[dict[str, Any]]) -> bool:
    """Detect a compute_ic failure caused by live bar-fetch (vendor) exhaustion.

    Thin delegate to `campaign_quota.is_vendor_rate_limit_exhaustion` — the
    single source of truth for this signal, shared with the DAG's own
    `_poll_compute` whole-loop aggregate detection (`dag_alpha.py`) so the
    per-hypothesis verdict classifier here and the campaign-suspension trigger
    there can never drift apart on what counts as vendor exhaustion.
    """
    return is_vendor_rate_limit_exhaustion(compute_meta)


def _compute_failed_from_symbol_format_rejection(compute_meta: Optional[dict[str, Any]]) -> bool:
    """Detect a compute_ic failure caused specifically by a vendor rejecting a
    ticker's wire-format symbol outright (`bar_provider.VendorSymbolFormatRejectedError`).

    Matches on `campaign_quota.SYMBOL_FORMAT_REJECTED_ERROR_FRAGMENT` — the
    same constant `is_vendor_rate_limit_exhaustion` itself excludes on, so
    this classifier and that predicate can never disagree about what counts
    as a symbol rejection. Checked BEFORE the broader exhaustion check in the
    verdict elif-chain below so a symbol-rejection failure -- which also
    contains the "Live backfill failed for" fragment -- gets this more
    specific classification rather than being swallowed into
    `DATA_SOURCE_EXHAUSTED`; `is_vendor_rate_limit_exhaustion`'s own internal
    guard makes that ordering a belt-and-suspenders redundancy here, not the
    only protection (see `_poll_compute` in `dag_alpha.py`, which has no
    elif-chain and relies solely on the predicate's own guard).
    """
    if not isinstance(compute_meta, dict):
        return False
    if str(compute_meta.get("failure_stage") or "") != PREWARM_ALPHA_EVAL_FAILURE_STAGE:
        return False
    error = compute_failure_diagnostic_text(compute_meta)
    return SYMBOL_FORMAT_REJECTED_ERROR_FRAGMENT in error


def _campaign_target_accepted_count(job: dict[str, Any]) -> int:
    """Read the campaign's accepted-alpha target from stored job meta.

    The value is written explicitly at launch (see ``launch_autoresearch``), so a
    missing or invalid key here is a persistence/contract bug, not a normal
    state. Per the Technical Quality Charter (no silent defaults) fail loudly
    rather than substituting 1.
    """
    raw = job.get("target_accepted_count")
    if raw is None:
        raise HTTPException(
            status_code=500,
            detail="campaign job meta is missing required target_accepted_count",
        )
    value = int(raw)
    if value < 1:
        raise HTTPException(
            status_code=500,
            detail=f"campaign job meta has invalid target_accepted_count={value!r} (must be >= 1)",
        )
    return value


def _campaign_alpha_accepted_count(job: Mapping[str, Any], hypotheses: list[dict[str, Any]]) -> int:
    # Cross-reference: keep in lockstep with the DAG-side twin
    # rivus.agent.campaign._completion_accepted_hypothesis_count. Both apply the same
    # admission-aware branching: OOS admission (oos_start and oos_end set) counts only
    # ALPHA_ACCEPTED; IS-only campaigns count IS survivors via _ACCEPTING_VERDICTS
    # (PROMISING, ALPHA_ACCEPTED). NOTE: unlike the DAG-side twin's
    # _HISTORY_ACCEPTED_VERDICTS, _ACCEPTING_VERDICTS does not include the legacy
    # "ACCEPTED" verdict — a known pre-existing gap (RV-legacy-accepted-verdict-parity),
    # not introduced or closed by this delegation.
    accepting_verdicts = _campaign_accepting_verdicts(job)
    return sum(
        1
        for row in hypotheses
        if isinstance(row, dict) and str(row.get("verdict") or "").upper() in accepting_verdicts
    )


def _terminal_campaign_observability_payload(
    campaign_name: str,
    job: Mapping[str, Any],
    updates: Mapping[str, Any],
    *,
    current_loop: Optional[int] = None,
    max_loops: Optional[int] = None,
    accepted_count: Optional[int] = None,
    target_accepted_count: Optional[int] = None,
    terminal_reason: Optional[str] = None,
) -> dict[str, Any]:
    status = str(updates.get("status") or job.get("status") or "")
    error = updates.get("error")
    failure_reason = updates.get("failure_reason")
    completion_reason = updates.get("completion_reason")
    reason = str(
        terminal_reason or failure_reason or error or completion_reason or status or "terminal"
    )
    payload: dict[str, Any] = {
        "event": "campaign_terminal",
        "campaign_id": campaign_name,
        "status": status,
        "reason": reason,
        "error": error,
        "failure_reason": failure_reason,
        "completion_reason": completion_reason,
        "failed_stage": updates.get("failed_stage") or job.get("failed_stage"),
        "current_loop": current_loop,
        "max_loops": max_loops if max_loops is not None else job.get("max_loops"),
        "accepted_count": (
            accepted_count if accepted_count is not None else job.get("total_hypotheses_accepted")
        ),
        "target_accepted_count": (
            target_accepted_count
            if target_accepted_count is not None
            else job.get("target_accepted_count")
        ),
        "worldview_id": job.get("worldview_id"),
        "runner": job.get("runner"),
        "mode": job.get("mode"),
        "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    return payload


def _record_campaign_terminal_observability(
    campaign_name: str,
    job: Mapping[str, Any],
    updates: Mapping[str, Any],
    *,
    current_loop: Optional[int] = None,
    max_loops: Optional[int] = None,
    accepted_count: Optional[int] = None,
    target_accepted_count: Optional[int] = None,
    terminal_reason: Optional[str] = None,
) -> None:
    """Persist and log one explicit terminal campaign diagnostic event."""
    payload = _terminal_campaign_observability_payload(
        campaign_name,
        job,
        updates,
        current_loop=current_loop,
        max_loops=max_loops,
        accepted_count=accepted_count,
        target_accepted_count=target_accepted_count,
        terminal_reason=terminal_reason,
    )
    if str(payload.get("status") or "").lower() == "failed":
        logger.error("campaign_terminal_status", extra=payload)
    else:
        logger.warning("campaign_terminal_status", extra=payload)
    try:
        _server._get_job_store().append_autoresearch_event(campaign_name, payload)
    except Exception as exc:  # noqa: BLE001 - terminal status must still surface.
        logger.debug(
            "campaign_terminal_observability_event_failed",
            extra={"campaign_id": campaign_name, "error": str(exc)},
        )


def _all_hypotheses_never_dispatched(hypotheses: list[dict[str, Any]]) -> bool:
    rows = [row for row in hypotheses if isinstance(row, dict)]
    if not rows:
        return False
    return all(str(row.get("verdict") or "").upper() in NEVER_DISPATCHED_VERDICTS for row in rows)


def _reconcile_terminal_campaign_status(
    campaign_name: str,
    job: dict[str, Any],
    hypotheses: list[dict[str, Any]],
    loop_summary: dict[str, Any],
) -> dict[str, Any]:
    """Close stale running campaigns whose durable compute rows are terminal."""
    status = str(job.get("status") or "").lower()
    can_reconcile_failed = _is_candidate_validation_failed_campaign(job)
    if (
        status not in {"running", "in_progress", "queued"}
        and not _is_liveness_interrupted_campaign(job)
        and not can_reconcile_failed
    ):
        return job
    failed_event = _latest_failed_campaign_event(campaign_name)
    if failed_event is not None:
        return _reconcile_failed_campaign_event(campaign_name, job, failed_event)
    if _has_open_resume_attempt(campaign_name):
        return job
    if not hypotheses:
        return job
    try:
        current_loop = int(loop_summary.get("current_loop") or 0)
        max_loops = int(loop_summary.get("max_loops") or job.get("max_loops") or 0)
    except (TypeError, ValueError):
        return job
    if max_loops <= 0 or current_loop < max_loops:
        return job
    verdicts = {
        str(row.get("verdict") or "").upper() for row in hypotheses if isinstance(row, dict)
    }
    if not verdicts:
        return job
    if "PROMISING" in verdicts:
        return job
    if "" in verdicts:
        return job
    if "PENDING" in verdicts and any(
        _row_has_active_pending_compute(row) for row in hypotheses if isinstance(row, dict)
    ):
        return job

    finished_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    if _all_hypotheses_never_dispatched(hypotheses):
        error = "agent completed without dispatching compute IC jobs"
        updates = {
            "status": "failed",
            "finished_at": finished_at,
            "error": job.get("error") or error,
            "failure_reason": job.get("failure_reason") or error,
            "failed_stage": job.get("failed_stage") or "compute_dispatch",
        }
        try:
            _server._get_job_store().update_autoresearch_meta(campaign_name, updates)
        except Exception as exc:  # noqa: BLE001 - still reconcile the response body.
            logger.debug(
                "campaign_terminal_reconcile_persist_failed",
                extra={"campaign_id": campaign_name, "error": str(exc)},
            )
        _record_campaign_terminal_observability(
            campaign_name,
            job,
            updates,
            current_loop=current_loop,
            max_loops=max_loops,
            terminal_reason=error,
        )
        return {**job, **updates}

    accepted_count = _campaign_alpha_accepted_count(job, hypotheses)
    target_accepted_count = _campaign_target_accepted_count(job)
    if accepted_count >= target_accepted_count:
        updates = {
            "status": "complete",
            "finished_at": finished_at,
            "error": None,
            "failure_reason": None,
            "completion_reason": "accepted_target_reached",
        }
    elif verdicts.issubset(_CAMPAIGN_FAILED_COMPUTE_VERDICTS):
        error = "all loop candidates failed before usable IS metrics were written"
        updates = {
            "status": "failed",
            "finished_at": finished_at,
            "error": job.get("error") or error,
            "failure_reason": job.get("failure_reason") or error,
        }
    else:
        if _campaign_requires_oos_admission(job):
            completion_detail = (
                "accepted alpha target not reached after OOS admission "
                f"({accepted_count}/{target_accepted_count} ALPHA_ACCEPTED; "
                f"max_loops={max_loops})"
            )
        else:
            completion_detail = (
                "accepted alpha target not reached before max_loops "
                f"({accepted_count}/{target_accepted_count} accepted; "
                f"max_loops={max_loops})"
            )
        updates = {
            "status": "complete",
            "finished_at": finished_at,
            "error": None,
            "failure_reason": None,
            "completion_reason": job.get("completion_reason") or completion_detail,
        }
    try:
        _server._get_job_store().update_autoresearch_meta(campaign_name, updates)
    except Exception as exc:  # noqa: BLE001 - still reconcile the response body.
        logger.debug(
            "campaign_terminal_reconcile_persist_failed",
            extra={"campaign_id": campaign_name, "error": str(exc)},
        )
    _record_campaign_terminal_observability(
        campaign_name,
        job,
        updates,
        current_loop=current_loop,
        max_loops=max_loops,
        accepted_count=accepted_count,
        target_accepted_count=target_accepted_count,
    )
    return {**job, **updates}


_CAMPAIGN_CHILD_COMPUTE_RECONCILE_INTERVAL_SECS: float = float(
    os.environ.get("RIVUS_CAMPAIGN_CHILD_COMPUTE_RECONCILE_INTERVAL_S", "1800")
)
_CHILD_COMPUTE_PENDING_STATUSES: frozenset[str] = frozenset(
    {"created", "queued", "pending", "submitted", "starting", "running", "in_progress"}
)
_CHILD_COMPUTE_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {"complete", "completed", "succeeded", "failed", "cancelled", "interrupted"}
)
_CHILD_COMPUTE_RESULT_KEYS: frozenset[str] = frozenset(
    (
        *ALPHA_EVAL_RESULT_KEYS,
        "alpha_family",
        "alpha_id",
        "worldview_id",
        "loop_num",
        "is_start",
        "is_end",
        "oos_start",
        "oos_end",
    )
)


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse_iso_timestamp(raw: Any) -> Optional[datetime.datetime]:
    if not isinstance(raw, str) or not raw.strip():
        return None
    value = raw.strip()
    if value.endswith("Z"):
        value = f"{value[:-1]}+00:00"
    try:
        parsed = datetime.datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.astimezone(datetime.timezone.utc)


def _campaign_child_compute_entries(
    campaign_name: str,
    job: dict[str, Any],
) -> list[tuple[str, dict[str, Any]]]:
    user_id = str(job.get("user_id") or "").strip()
    if not user_id:
        return []
    try:
        entries = list(_server._get_job_store().list_eval_jobs_for_user(user_id))
    except Exception as exc:  # noqa: BLE001 - campaign detail should still render cached state.
        logger.debug(
            "campaign_child_compute_list_failed",
            extra={"campaign_id": campaign_name, "user_id": user_id, "error": str(exc)},
        )
        return []
    child_entries: list[tuple[str, dict[str, Any]]] = []
    for entry in entries:
        if isinstance(entry, tuple) and len(entry) == 2:
            job_id, meta = entry
        elif isinstance(entry, dict):
            job_id, meta = entry.get("job_id"), entry
        else:
            continue
        if not isinstance(meta, dict) or meta.get("campaign_id") != campaign_name:
            continue
        job_id_str = str(job_id or meta.get("job_id") or "").strip()
        if not job_id_str:
            continue
        child_entries.append((job_id_str, meta))
    return child_entries


def _campaign_child_compute_reconcile_due(job: dict[str, Any]) -> bool:
    last = _parse_iso_timestamp(job.get("last_child_compute_reconcile_at"))
    if last is None:
        return True
    elapsed = datetime.datetime.now(datetime.timezone.utc) - last
    return elapsed.total_seconds() >= _CAMPAIGN_CHILD_COMPUTE_RECONCILE_INTERVAL_SECS


def _refresh_child_compute_from_worker(
    child_entries: list[tuple[str, dict[str, Any]]],
) -> None:
    pollable_entries = [
        (job_id, meta)
        for job_id, meta in child_entries
        if str(meta.get("status") or "").lower() not in _CHILD_COMPUTE_TERMINAL_STATUSES
    ]
    if not pollable_entries:
        return
    try:
        worker_url = _server._get_compute_worker_url()
        headers = _server._internal_worker_headers()
    except Exception as exc:  # noqa: BLE001 - stale eval meta remains the fallback.
        logger.debug("campaign_child_compute_worker_unavailable", extra={"error": str(exc)})
        return
    store = _server._get_job_store()
    with httpx.Client(timeout=10.0) as client:
        for job_id, meta in pollable_entries:
            try:
                resp = internal_service_request(
                    client.get,
                    f"{worker_url}/jobs/{job_id}",
                    base_url=worker_url,
                    headers=headers,
                )
            except httpx.HTTPError as exc:
                logger.debug(
                    "campaign_child_compute_status_fetch_failed",
                    extra={"job_id": job_id, "error": str(exc)},
                )
                continue
            if resp.status_code != 200:
                continue
            data = resp.json()
            # ADR-100: ``pid`` is deliberately absent from this tuple and must
            # never be re-added — the worker's pid is meaningless (and, once
            # signalled or liveness-probed by the server, dangerous) in the
            # server's own pid namespace.
            updates = {
                key: data.get(key)
                for key in ("status", "exit_code", "error", "finished_at", "phase")
                if key in data
            }
            result = data.get("result")
            if isinstance(result, dict):
                updates.update(
                    {key: result.get(key) for key in _CHILD_COMPUTE_RESULT_KEYS if key in result}
                )
            if not updates:
                continue
            try:
                merged = store.update_eval_meta(job_id, updates)
            except Exception as exc:  # noqa: BLE001 - serve current read model on write failure.
                logger.debug(
                    "campaign_child_compute_meta_update_failed",
                    extra={"job_id": job_id, "error": str(exc)},
                )
                continue
            meta.update(merged)


def _reconcile_campaign_child_compute_status(
    campaign_name: str,
    job: dict[str, Any],
) -> dict[str, Any]:
    """Lazy child-compute reconciler for agent alpha campaigns.

    The parent alpha campaign is agent-driven, but its IC jobs are durable
    compute-worker jobs. A parent polling timeout must not stay terminal while
    any child compute job is still pending; re-open it as running/waiting so a
    later detail read can ingest the late metrics.
    """
    child_entries = _campaign_child_compute_entries(campaign_name, job)
    if not child_entries:
        return job
    if _campaign_child_compute_reconcile_due(job):
        _refresh_child_compute_from_worker(child_entries)
        reconcile_at = _utc_now_iso()
        try:
            _server._get_job_store().update_autoresearch_meta(
                campaign_name, {"last_child_compute_reconcile_at": reconcile_at}
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "campaign_child_compute_reconcile_stamp_failed",
                extra={"campaign_id": campaign_name, "error": str(exc)},
            )
        else:
            job["last_child_compute_reconcile_at"] = reconcile_at

    has_pending_child = any(
        str(meta.get("status") or "").lower() in _CHILD_COMPUTE_PENDING_STATUSES
        for _, meta in child_entries
    )
    if not has_pending_child:
        return job
    status = str(job.get("status") or "").lower()
    if status == CampaignSuspendedStatus.SUSPENDED:
        # A quota-suspended campaign is intentional idle state awaiting its
        # scheduled resume; a pending child compute job must NOT re-open it to
        # running (that would clobber resume_at and defeat the suspension).
        return job
    if status in {"running", "queued", "in_progress"} and job.get("finished_at") is None:
        return job
    updates = {
        "status": "running",
        "finished_at": None,
        "error": None,
        "failure_reason": None,
    }
    try:
        _server._get_job_store().update_autoresearch_meta(campaign_name, updates)
        _server._get_job_store().append_autoresearch_event(
            campaign_name,
            {
                "event": CampaignEventType.PROGRESS,
                "status": "waiting_for_is_metrics",
                "detail": "Parent campaign reconciled: child compute jobs are still running.",
            },
        )
    except Exception as exc:  # noqa: BLE001 - response body can still reflect the repair.
        logger.debug(
            "campaign_child_compute_parent_reopen_failed",
            extra={"campaign_id": campaign_name, "error": str(exc)},
        )
    return {**job, **updates}


def reconcile_alpha_campaign_child_compute_jobs_once() -> int:
    """Sweep alpha campaigns and repair parent status from child compute state."""
    store = _server._get_job_store()
    reconciled = 0
    try:
        entries = list(store.list_autoresearch_jobs())
    except Exception as exc:  # noqa: BLE001 - background sweep is best effort.
        logger.debug("campaign_child_compute_sweep_list_failed", extra={"error": str(exc)})
        return 0
    for campaign_name, meta in entries:
        if not isinstance(meta, dict):
            continue
        if meta.get(_server.AUTORESEARCH_KIND_FIELD) != _server.AutoresearchKind.alpha_mining.value:
            continue
        before = (meta.get("status"), meta.get("finished_at"), meta.get("error"))
        updated = _reconcile_campaign_child_compute_status(campaign_name, dict(meta))
        after = (updated.get("status"), updated.get("finished_at"), updated.get("error"))
        if after != before:
            reconciled += 1
    return reconciled


def _latest_failed_campaign_event(job_id: str) -> Optional[dict[str, Any]]:
    """Return the newest durable failed event for a campaign, if one exists."""
    try:
        events = _server._get_job_store().get_autoresearch_events(job_id, 0)
    except Exception as exc:  # noqa: BLE001 - liveness can still mark interrupted.
        logger.debug(
            "agent_campaign_failed_event_read_failed",
            extra={"job_id": job_id, "error": str(exc)},
        )
        return None
    last_resume_idx: Optional[int] = None
    for idx, event in enumerate(events):
        if isinstance(event, dict) and event.get("event") == CampaignEventType.RESUMED:
            last_resume_idx = idx
    active_events = events[last_resume_idx + 1 :] if last_resume_idx is not None else events
    failed_events = [
        event
        for event in active_events
        if isinstance(event, dict) and event.get("event") == CampaignEventType.FAILED
    ]
    return failed_events[-1] if failed_events else None


def _failed_campaign_event_stage(
    failed_event: dict[str, Any], job: dict[str, Any], reason: str
) -> str:
    raw_stage = failed_event.get("failed_stage") or failed_event.get("stage")
    if isinstance(raw_stage, str) and raw_stage.strip():
        return raw_stage.strip()
    reason_lc = reason.lower()
    if "proposal" in reason_lc and "persist" in reason_lc:
        return _PROPOSAL_PERSISTENCE_STAGE
    # The failed event itself carries no stage (a bare liveness-timeout event,
    # e.g. from _reap_zombie_agent_campaigns finding no progress at all — see
    # RC-campaign-e0db incident, 2026-07-27). last_successful_stage is the
    # durable record of the last stage the campaign driver actually reached
    # (rivus.agent.campaign._persist_campaign_progress_status) — real
    # diagnostic data already sitting on the same record, not a fabricated
    # default, so prefer it over the fully generic _UNKNOWN_STAGE.
    last_stage = job.get(_LAST_SUCCESSFUL_STAGE_FIELD)
    if isinstance(last_stage, str) and last_stage.strip():
        return last_stage.strip()
    return _UNKNOWN_STAGE


def _reconcile_failed_campaign_event(
    campaign_name: str,
    job: dict[str, Any],
    failed_event: dict[str, Any],
) -> dict[str, Any]:
    now_str = _utc_now_iso()
    reason = str(
        failed_event.get("error")
        or failed_event.get("failure_reason")
        or failed_event.get("status_detail")
        or job.get("error")
        or job.get("failure_reason")
        # Same rationale as last_successful_stage above: the campaign's own
        # last-known progress detail (e.g. "Relay agent session is ready;
        # sending the first-loop mining prompt.") is real, already-persisted
        # diagnostic text — surface it before falling back to the fully
        # generic "campaign failed".
        or job.get(_STATUS_DETAIL_FIELD)
        or "campaign failed"
    ).strip()
    failed_stage = _failed_campaign_event_stage(failed_event, job, reason)
    updates = {
        "status": "failed",
        "finished_at": failed_event.get("finished_at") or failed_event.get("ts") or now_str,
        "error": reason,
        "failure_reason": reason,
        "failed_stage": failed_stage,
    }
    try:
        _server._get_job_store().update_autoresearch_meta(campaign_name, updates)
    except Exception as exc:  # noqa: BLE001 - still reconcile the response body.
        logger.debug(
            "campaign_failed_event_reconcile_persist_failed",
            extra={"campaign_id": campaign_name, "error": str(exc)},
        )
    return {**job, **updates}


def _fail_suspended_campaign(job_id: str, in_memory: Optional[dict[str, Any]], reason: str) -> None:
    """Mark a suspended campaign FAILED when resume can never succeed (or budget spent)."""
    finished_at = _utc_now_iso()
    fail_updates = {
        "status": "failed",
        "finished_at": finished_at,
        "error": reason,
        "failure_reason": reason,
        "failed_stage": "quota_resume",
        CAMPAIGN_RESUME_AT_FIELD: None,
        CAMPAIGN_SUSPENSION_REASON_FIELD: None,
    }
    _server._get_job_store().update_autoresearch_meta(job_id, fail_updates)
    if in_memory is not None:
        in_memory.update(fail_updates)
    _server._get_job_store().append_autoresearch_event(
        job_id,
        {
            "event": CampaignEventType.FAILED,
            "status": "failed",
            "message": reason,
            "ts": finished_at,
        },
    )
    _invalidate_campaign_detail_cache(job_id)
    logger.warning("campaign_suspended_resume_gave_up", extra={"job_id": job_id, "reason": reason})


def _resume_suspended_campaign(job_id: str, job: dict[str, Any]) -> bool:
    """Redispatch one quota-suspended campaign through the epoch-fenced resume path.

    RV-campaign-quota-suspend-resume-b7e2: flips ``suspended`` back to
    ``running`` (clearing ``resume_at``/``suspension_reason``) and re-POSTs the
    campaign to the agent worker. The agent worker re-enters
    ``_run_research_campaign``, which claims a FRESH ``driver_session_epoch``
    (``rivus.campaign_driver_fencing``) — so this is the fenced resume path, not
    a bare redispatch. Returns True when the campaign was dispatched.

    Bounded: a permanent config error (HTTP 400) fails the campaign at once; a
    transient dispatch failure (HTTP 503, worker unreachable) is retried on the
    next sweep until ``MAX_SUSPENDED_RESUME_ATTEMPTS`` is reached, after which the
    campaign is marked FAILED with the last transport reason — never retried
    forever silently.
    """
    if not _server._is_agent_worker_autoresearch_job(job):
        return False
    agent_url = _server._get_agent_worker_url()
    if not agent_url:
        logger.warning("campaign_suspended_resume_no_agent_url", extra={"job_id": job_id})
        return False
    in_memory = _server._autoresearch_jobs.get(job_id)
    attempt = int(job.get(CAMPAIGN_RESUME_ATTEMPTS_FIELD) or 0) + 1
    now_str = _utc_now_iso()
    resume_updates = {
        "status": "running",
        "finished_at": None,
        "error": None,
        "failure_reason": None,
        # Clear the rest of the prior failure evidence too — the meta write is a
        # shallow merge, so a surviving failed_stage/status_detail would keep
        # advertising a failure the resumed campaign no longer has.
        "failed_stage": None,
        "status_detail": None,
        CAMPAIGN_RESUME_AT_FIELD: None,
        CAMPAIGN_SUSPENSION_REASON_FIELD: None,
        CAMPAIGN_RESUME_ATTEMPTS_FIELD: attempt,
        "last_heartbeat": now_str,
    }
    resumed_meta = {**job, **resume_updates}
    _server._get_job_store().update_autoresearch_meta(job_id, resume_updates)
    if in_memory is not None:
        in_memory.update(resume_updates)
    _invalidate_campaign_detail_cache(job_id)
    try:
        _server._dispatch_campaign_to_agent(agent_url, job_id, resumed_meta)
    except HTTPException as exc:
        permanent = 400 <= exc.status_code < 500
        if permanent:
            _fail_suspended_campaign(
                job_id,
                in_memory,
                f"campaign resume rejected permanently ({exc.status_code}): {exc.detail}",
            )
            return False
        if attempt >= MAX_SUSPENDED_RESUME_ATTEMPTS:
            _fail_suspended_campaign(
                job_id,
                in_memory,
                (
                    f"campaign resume failed after {attempt} attempts; last transport "
                    f"error ({exc.status_code}): {exc.detail}"
                ),
            )
            return False
        # Transient: roll back to suspended (keeping the incremented attempt
        # counter and original resume_at) so the next sweep retries.
        rollback = {
            "status": CampaignSuspendedStatus.SUSPENDED.value,
            CAMPAIGN_RESUME_AT_FIELD: job.get(CAMPAIGN_RESUME_AT_FIELD),
            CAMPAIGN_SUSPENSION_REASON_FIELD: job.get(CAMPAIGN_SUSPENSION_REASON_FIELD),
        }
        _server._get_job_store().update_autoresearch_meta(job_id, rollback)
        if in_memory is not None:
            in_memory.update(rollback)
        _invalidate_campaign_detail_cache(job_id)
        logger.warning(
            "campaign_suspended_resume_dispatch_failed",
            extra={"job_id": job_id, "attempt": attempt, "error": str(exc.detail)},
        )
        return False
    # Success: clear the attempt budget so a later suspension starts fresh.
    _server._get_job_store().update_autoresearch_meta(job_id, {CAMPAIGN_RESUME_ATTEMPTS_FIELD: 0})
    if in_memory is not None:
        in_memory[CAMPAIGN_RESUME_ATTEMPTS_FIELD] = 0
    _server._get_job_store().append_autoresearch_event(
        job_id,
        {
            "event": CampaignEventType.RESUMED,
            "status": "running",
            "message": "Campaign resumed after LLM daily-quota reset.",
            "ts": now_str,
        },
    )
    _invalidate_campaign_detail_cache(job_id)
    logger.info("campaign_suspended_resume_dispatched", extra={"job_id": job_id})
    return True


def _resolve_suspended_campaign_mode(meta: dict[str, Any]) -> CampaignMode:
    """Resolve the dispatchable campaign mode for a suspended row.

    The redispatch path (``_dispatch_campaign_to_agent``) routes purely on
    ``meta["mode"]`` — the documented single source of truth in
    ``rivus.campaign_mode`` — and defaults an absent value to ``ALPHA`` exactly
    as the dispatch payload builder does. Resolve the resume-sweep kind on the
    SAME axis so classification and routing can never diverge
    (RV-ml-campaign-resume-sweep-8c3f).

    Every ``CampaignMode`` (alpha / ml / strategy) is legitimately dispatchable
    and resumable — dispatch is mode-agnostic, and the agent worker's
    ``_campaign_task_coro`` fans ``mode`` out to the correct driver — so all of
    them must be swept. Only a genuinely unknown ``mode`` string is an error:
    ``CampaignMode(...)`` raises ``ValueError``, and the caller isolates that to
    the offending row instead of aborting the whole sweep.
    """
    mode_value = str(meta.get("mode") or CampaignMode.ALPHA.value)
    return CampaignMode(mode_value)


def resume_due_suspended_campaigns_once() -> int:
    """Sweep suspended campaigns (alpha/ml/strategy) and redispatch those whose resume_at passed."""
    store = _server._get_job_store()
    resumed = 0
    try:
        entries = list(store.list_autoresearch_jobs())
    except Exception as exc:  # noqa: BLE001 - background sweep is best effort.
        logger.debug("campaign_suspended_resume_list_failed", extra={"error": str(exc)})
        return 0
    now = datetime.datetime.now(datetime.timezone.utc)
    for campaign_name, meta in entries:
        if not isinstance(meta, dict):
            continue
        if str(meta.get("status") or "").lower() != CampaignSuspendedStatus.SUSPENDED:
            continue
        resume_at = _parse_iso_timestamp(meta.get(CAMPAIGN_RESUME_AT_FIELD))
        if resume_at is None:
            logger.warning(
                "campaign_suspended_missing_resume_at",
                extra={"job_id": campaign_name},
            )
            continue
        if resume_at > now:
            continue
        # Per-row isolation: an unclassifiable/poison row (unknown mode, or a
        # transient store error inside the resume) must fail loud and be skipped,
        # never propagate to the outer best-effort handler and starve every
        # remaining due campaign this tick (RV-ml-campaign-resume-sweep-8c3f).
        try:
            mode = _resolve_suspended_campaign_mode(meta)
            dispatched = _resume_suspended_campaign(campaign_name, dict(meta))
        except Exception as exc:  # noqa: BLE001 - isolate one bad row from the sweep.
            logger.error(
                "campaign_suspended_resume_row_failed",
                extra={
                    "job_id": campaign_name,
                    "mode": meta.get("mode"),
                    "error": str(exc),
                },
            )
            continue
        if dispatched:
            logger.info(
                "campaign_suspended_resume_dispatched_by_mode",
                extra={"job_id": campaign_name, "mode": mode.value},
            )
            resumed += 1
    return resumed


async def campaign_child_compute_reconcile_loop(
    interval_secs: float = _CAMPAIGN_CHILD_COMPUTE_RECONCILE_INTERVAL_SECS,
) -> None:
    """Periodically reconcile alpha parent campaigns against child compute jobs.

    Also redispatches quota-suspended campaigns whose ``resume_at`` has passed
    (RV-campaign-quota-suspend-resume-b7e2), reusing this existing periodic
    sweep rather than spawning a second background task.
    """
    while True:
        try:
            reconciled = await asyncio.to_thread(reconcile_alpha_campaign_child_compute_jobs_once)
            if reconciled:
                logger.info(
                    "campaign_child_compute_sweep_reconciled",
                    extra={"count": reconciled},
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - never kill the server on sweep failure.
            logger.debug("campaign_child_compute_sweep_failed", extra={"error": str(exc)})
        try:
            resumed = await asyncio.to_thread(resume_due_suspended_campaigns_once)
            if resumed:
                logger.info(
                    "campaign_suspended_resume_sweep",
                    extra={"count": resumed},
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - never kill the server on sweep failure.
            logger.debug("campaign_suspended_resume_sweep_failed", extra={"error": str(exc)})
        await asyncio.sleep(interval_secs)


def _has_open_resume_attempt(campaign_name: str) -> bool:
    """Return True when a resume event has not yet produced a compute result."""
    # Absence of event data should not disable reconciliation.
    try:
        events = _server._get_job_store().get_autoresearch_events(campaign_name, since_seq=0)
    except Exception as exc:  # noqa: BLE001
        logger.debug(
            "campaign_resume_event_read_failed",
            extra={"campaign_id": campaign_name, "error": str(exc)},
        )
        return False
    last_resume_idx: Optional[int] = None
    for idx, event in enumerate(events):
        if isinstance(event, dict) and event.get("event") == CampaignEventType.RESUMED:
            last_resume_idx = idx
    if last_resume_idx is None:
        return False
    post_resume = [event for event in events[last_resume_idx + 1 :] if isinstance(event, dict)]
    return not any(event.get("event") == "compute_result" for event in post_resume)


# IS-only campaigns have no OOS gate, so an IS survivor (PROMISING) IS the
# terminal admitted state and counts as accepted. OOS-admission campaigns freeze
# IS survivors as PROMISING and only admit them as ALPHA_ACCEPTED after
# once-per-freeze OOS validation, so PROMISING must NOT count as accepted there
# (that is ``_CAMPAIGN_ACCEPTED_VERDICTS``).
_ACCEPTING_VERDICTS: frozenset[str] = frozenset({"PROMISING", "ALPHA_ACCEPTED"})


def _campaign_requires_oos_admission(job: Mapping[str, Any]) -> bool:
    """True when the campaign gates acceptance behind OOS admission.

    Delegates to the shared predicate (``rivus.agent.campaign_admission._oos_admission_required``)
    so all call sites share one source of truth for the OOS-admission condition:
    the presence of both OOS bounds is the signal that PROMISING IS survivors are
    pending admission rather than already accepted.
    """
    return _oos_admission_required(job.get("oos_start"), job.get("oos_end"))


def _campaign_accepting_verdicts(job: Mapping[str, Any]) -> frozenset[str]:
    if _campaign_requires_oos_admission(job):
        return _CAMPAIGN_ACCEPTED_VERDICTS
    return _ACCEPTING_VERDICTS


def _sync_campaign_counters_from_hypotheses(
    campaign_name: str,
    job: dict[str, Any],
    hypotheses: list[dict[str, Any]],
) -> None:
    """Sync evaluated/accepted counters into the job dict and persisted meta.

    Counts hypotheses with a non-PENDING terminal verdict as *evaluated* and
    those with an admission-aware accepted verdict (see
    ``_campaign_accepting_verdicts``) as *accepted*.  Writes through to DynamoDB
    only when either counter changed so the list endpoint and the detail endpoint
    can never diverge after a detail build.

    Thread-safety contract: this runs inside the detail-build thread
    (``asyncio.to_thread``) and writes *absolute* ground-truth counts derived
    from the durable hypothesis rows — never increments.  ``_autoresearch_persist``
    merges only the two counter fields into the meta, so a concurrent supervisor
    status flip (e.g. running→complete) on other fields cannot be clobbered.
    """
    evaluated = sum(
        1
        for h in hypotheses
        if isinstance(h, dict) and str(h.get("verdict") or "").upper() not in {"", "PENDING"}
    )
    accepting_verdicts = _campaign_accepting_verdicts(job)
    accepted = sum(
        1
        for h in hypotheses
        if isinstance(h, dict) and str(h.get("verdict") or "").upper() in accepting_verdicts
    )
    # Normalize None/absent to 0 so a genuinely-empty campaign (counters never
    # written) does not register as "changed" on every detail call and persist
    # a no-op write each TTL.
    old_evaluated = job.get("total_hypotheses_evaluated") or 0
    old_accepted = job.get("total_hypotheses_accepted") or 0
    if evaluated == old_evaluated and accepted == old_accepted:
        return
    job["total_hypotheses_evaluated"] = evaluated
    job["total_hypotheses_accepted"] = accepted
    updates: dict[str, Any] = {
        "total_hypotheses_evaluated": evaluated,
        "total_hypotheses_accepted": accepted,
    }
    _server._autoresearch_persist(campaign_name, updates)


def _build_campaign_detail_read_model(campaign_name: str, job: dict[str, Any]) -> dict[str, Any]:
    job = _hydrated_campaign_job(campaign_name, job)
    # The event log is re-read only where a step in between may have appended to
    # it (the two reconcilers). The passes that share an ``events`` list below
    # used to each issue their own identical read — six per build.
    events = _read_campaign_events(campaign_name)
    hypotheses = _derive_agent_campaign_hypotheses(campaign_name, job, events=events)
    loops, loop_summary = _loop_progress_from_durable_state(
        campaign_name, job, hypotheses, events=events
    )
    job = _reconcile_campaign_child_compute_status(campaign_name, job)
    events = _read_campaign_events(campaign_name)
    loops, loop_summary = _loop_progress_from_durable_state(
        campaign_name, job, hypotheses, events=events
    )
    job = _reconcile_terminal_campaign_status(campaign_name, job, hypotheses, loop_summary)
    events = _read_campaign_events(campaign_name)
    _writeback_alpha_pool_admissions(campaign_name, job, hypotheses)
    loops, loop_summary = _loop_progress_from_durable_state(
        campaign_name, job, hypotheses, events=events
    )
    if not hypotheses:
        hypotheses = _pending_hypotheses_from_loops(loops)
        if hypotheses:
            loops, loop_summary = _loop_progress_from_durable_state(
                campaign_name, job, hypotheses, events=events
            )
    logs = _derive_agent_campaign_activity_logs(
        campaign_name,
        job,
        rows=hypotheses,
        loops=loops,
        events=events,
    )
    return {
        "schema_version": _CAMPAIGN_DETAIL_SCHEMA_VERSION,
        "campaign_id": campaign_name,
        # asdict at the JSON cache/API boundary -- the typed shape is what the
        # rest of the code path carries; this dict is the serialization adapter.
        "compute_health": asdict(_campaign_compute_health(hypotheses)),
        "job_id": job.get("job_id") or campaign_name,
        "status": job.get("status"),
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "error": job.get("error"),
        "failure_reason": job.get("failure_reason"),
        "failed_stage": job.get("failed_stage"),
        "completion_reason": job.get("completion_reason"),
        CAMPAIGN_RESUME_AT_FIELD: job.get(CAMPAIGN_RESUME_AT_FIELD),
        CAMPAIGN_SUSPENSION_REASON_FIELD: job.get(CAMPAIGN_SUSPENSION_REASON_FIELD),
        "max_loops": loop_summary.get("max_loops"),
        "accepting_verdicts": sorted(_campaign_accepting_verdicts(job)),
        "initial_context": _campaign_initial_context(job),
        "loop_summary": loop_summary,
        "loops": loops,
        "hypotheses": hypotheses,
        "logs": logs,
        "built_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "predecessor_id": job.get("predecessor_id"),
        "successor_id": job.get("successor_id"),
        "chain_depth": job.get("chain_depth", 0),
    }


def _fresh_campaign_detail_read_model(campaign_name: str, job: dict[str, Any]) -> dict[str, Any]:
    """Rebuild campaign detail from durable state and replace stale cache entries."""
    job.pop("_proposal_payload_cache", None)
    detail = _build_campaign_detail_read_model(campaign_name, job)
    _sync_campaign_counters_from_hypotheses(campaign_name, job, detail.get("hypotheses") or [])
    try:
        _server._get_job_store().write_autoresearch_detail(campaign_name, detail)
    except Exception as exc:  # noqa: BLE001 - serve the fresh model even if cache write fails.
        logger.debug(
            "campaign_detail_fresh_write_failed",
            extra={"campaign_id": campaign_name, "error": str(exc)},
        )
    _invalidate_campaign_detail_cache(campaign_name)
    return detail


def _detail_loop_summary_for_status(
    loop_summary: Any,
    status: Any,
) -> dict[str, Any]:
    return _read_model_detail_loop_summary_for_status(
        loop_summary,
        status,
        is_terminal_status=_server._is_terminal_status,
    )


def _retarget_cached_campaign_detail(
    campaign_name: str,
    job: dict[str, Any],
    cached: dict[str, Any],
) -> dict[str, Any]:
    return _read_model_retarget_cached_campaign_detail(
        campaign_name,
        job,
        cached,
        schema_version=_CAMPAIGN_DETAIL_SCHEMA_VERSION,
        initial_context=_campaign_initial_context,
        pending_hypotheses_from_loops=_pending_hypotheses_from_loops,
        derive_activity_logs=_derive_agent_campaign_activity_logs,
        is_terminal_status=_server._is_terminal_status,
    )


def _get_campaign_detail_read_model(campaign_name: str, job: dict[str, Any]) -> dict[str, Any]:
    """Return cached campaign detail, building/persisting it on a cache miss."""
    job = _hydrated_campaign_job(campaign_name, job)
    store = _server._get_job_store()
    try:
        cached = store.get_autoresearch_detail(campaign_name)
    except Exception as exc:  # noqa: BLE001 - fall through to rebuild.
        logger.debug(
            "campaign_detail_cache_read_failed",
            extra={"campaign_id": campaign_name, "error": str(exc)},
        )
        cached = None
    if (
        isinstance(cached, dict)
        and cached.get("schema_version") == _CAMPAIGN_DETAIL_SCHEMA_VERSION
        and isinstance(cached.get("loop_summary"), dict)
    ):
        cached_rows = cached.get("hypotheses") if isinstance(cached.get("hypotheses"), list) else []
        has_pending_rows = any(str(row.get("verdict") or "") == "PENDING" for row in cached_rows)
        # An EMPTY hypotheses list is also a rebuild trigger: details persisted
        # before durable loop artifacts existed (or by a read model that has
        # since been fixed) would otherwise shadow the rebuilt derivation
        # forever — the cache must self-heal once durable progress appears.
        # Genuinely-empty campaigns just rebuild cheaply per cache miss; the
        # in-process TTL still throttles request-rate rebuilds.
        job = _reconcile_campaign_child_compute_status(campaign_name, job)
        job = _reconcile_terminal_campaign_status(
            campaign_name,
            job,
            cached_rows,
            cached.get("loop_summary") or {},
        )
        if has_pending_rows or not cached_rows:
            detail = _build_campaign_detail_read_model(campaign_name, job)
            # Only write through when the rebuild produced data (or we were on
            # the PENDING-refresh path). Re-persisting an empty detail over an
            # empty cache would otherwise rebuild-and-write once per TTL for
            # every campaign that genuinely has no hypotheses yet.
            if has_pending_rows or detail.get("hypotheses"):
                try:
                    store.write_autoresearch_detail(campaign_name, detail)
                except (
                    Exception
                ) as exc:  # noqa: BLE001 - serve rebuilt detail even if cache write fails.
                    logger.debug(
                        "campaign_detail_pending_rebuild_write_failed",
                        extra={"campaign_id": campaign_name, "error": str(exc)},
                    )
            _sync_campaign_counters_from_hypotheses(
                campaign_name, job, detail.get("hypotheses") or []
            )
            return detail
        patched = _retarget_cached_campaign_detail(campaign_name, job, cached)
        _writeback_alpha_pool_admissions(campaign_name, job, patched.get("hypotheses") or [])
        _sync_campaign_counters_from_hypotheses(campaign_name, job, patched.get("hypotheses") or [])
        if cached == patched:
            return cached
        try:
            store.write_autoresearch_detail(campaign_name, patched)
        except Exception as exc:  # noqa: BLE001 - serve patched detail even if cache write fails.
            logger.debug(
                "campaign_detail_status_patch_write_failed",
                extra={"campaign_id": campaign_name, "error": str(exc)},
            )
        return patched

    detail = _build_campaign_detail_read_model(campaign_name, job)
    _sync_campaign_counters_from_hypotheses(campaign_name, job, detail.get("hypotheses") or [])
    try:
        store.write_autoresearch_detail(campaign_name, detail)
    except Exception as exc:  # noqa: BLE001 - endpoint can still serve the freshly built model.
        logger.debug(
            "campaign_detail_cache_write_failed",
            extra={"campaign_id": campaign_name, "error": str(exc)},
        )
    return detail


def _build_metric_execution_spec(
    req: AutoresearchRequest,
    job_id: str,
    session_dir: Optional[str],
    image_ref: str,
) -> dict[str, Any]:
    """Build the immutable worker contract for deterministic metric stages."""
    command = req.metric_command or ["python", "-m", "rivus.worker.metric_stage_runner"]
    args = req.metric_args or []
    env_allowlist = req.metric_env_allowlist or [
        "RIVUS_BAR_CACHE_ROOT",
        "RIVUS_DATA_ROOT",
        "RIVUS_S3_BUCKET",
        "AWS_REGION",
    ]
    artifact_paths = req.metric_artifact_paths or {
        "inputs": ["proposals.json", "impl_*.json", "*_is.json", "is_metrics_*.json"],
        "outputs": ["is_metrics_*.json", "oos_metrics_*.json", "judge_*.json", "loop_summary.json"],
    }
    resource_profile = req.metric_resource_profile or {
        "cpu": "2",
        "memory": "4Gi",
        "timeout_sec": 3600,
    }
    return {
        "version": "v1",
        "job_id": job_id,
        "image_ref": image_ref,
        "command": [str(part) for part in command],
        "args": [str(part) for part in args],
        "env_allowlist": [str(name) for name in env_allowlist],
        "artifact_paths": artifact_paths,
        "resource_profile": resource_profile,
        "session_dir": session_dir or "",
    }


def _maybe_publish_campaign_image(repo_root: Path, job_id: str, default_image_ref: str) -> str:
    """Build and push a per-job metric image when explicitly enabled."""
    if os.environ.get("RIVUS_BUILD_IMAGE_PER_JOB", "0").lower() not in {"1", "true"}:
        return default_image_ref

    image_repo = os.environ.get("RIVUS_METRIC_IMAGE_REPO", "").strip()
    if not image_repo:
        raise HTTPException(
            status_code=500,
            detail="RIVUS_METRIC_IMAGE_REPO is required when RIVUS_BUILD_IMAGE_PER_JOB=1",
        )

    dockerfile = os.environ.get("RIVUS_METRIC_DOCKERFILE", "Dockerfile.batch")
    image_ref = f"{image_repo}:alpha-metrics-{job_id}"
    try:
        subprocess.run(
            ["docker", "build", "-f", dockerfile, "-t", image_ref, "."],
            cwd=str(repo_root),
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            ["docker", "push", image_ref],
            cwd=str(repo_root),
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        msg = (exc.stderr or exc.stdout or str(exc)).strip()
        raise HTTPException(
            status_code=500,
            detail=f"per-job image publish failed: {msg[:300]}",
        ) from exc
    return image_ref


# ---------------------------------------------------------------------------
# GET /research  +  GET /api/research/campaigns  (shared handler)
# ---------------------------------------------------------------------------

_LABEL_TYPE_FIELD = "label_type"


def _is_ml_research_campaign_record(record: dict[str, Any]) -> bool:
    """Return True for ML campaign rows, including older restored metadata."""
    if record.get(_server.AUTORESEARCH_KIND_FIELD) == _server.AutoresearchKind.alpha_mining.value:
        return False
    return (
        record.get(_server.CAMPAIGN_TYPE_FIELD) == _server.ML_RESEARCH_CAMPAIGN_TYPE
        or record.get(_LABEL_TYPE_FIELD) == _server.ML_RESEARCH_CAMPAIGN_TYPE
        or any(
            record.get(field_name) is not None
            for field_name in _server.ML_RESEARCH_CAMPAIGN_META_FIELDS
        )
    )


def _research_campaign_row_from_autoresearch_job(
    campaign_id: str,
    job: dict[str, Any],
    *,
    default_source: str = "chat",
) -> dict[str, Any]:
    """Build the Alpha Mining campaign-list row from canonical job metadata."""
    return {
        "campaign_id": campaign_id,
        "worldview_id": job.get("worldview_id"),
        "family": (job.get("family") or job.get("alpha_family") or job.get("strategy_family")),
        "universe": list(job.get("universe") or []),
        "status": job.get("status"),
        "max_loops": job.get("max_loops"),
        "created_at": job.get("started_at") or job.get("created_at"),
        "started_at": job.get("started_at") or job.get("created_at"),
        "description": job.get("description"),
        "error": job.get("error"),
        "failure_reason": job.get("failure_reason"),
        "completion_reason": job.get("completion_reason"),
        "source": job.get("source", default_source),
        "user_id": job.get("user_id"),
        "owner": job.get("user_id"),
        "total_hypotheses_tested": job.get("total_hypotheses_evaluated"),
        "accepted_count": job.get("total_hypotheses_accepted"),
    }


@router.get("/research")
@router.get("/api/research/campaigns")
async def list_research(
    worldview_id: Optional[str] = Query(None, alias="worldview_id", pattern=r"^[A-Za-z0-9_-]+$"),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return the list of research campaigns visible to the caller.

    The job store (``_autoresearch_jobs``, backed by DynamoDB) is authoritative
    for running campaigns. Queued per-user campaign records are merged behind it
    so "create campaign" is immediately visible in the campaign inventory, with
    job-store rows winning when a queued campaign is promoted to a running job.
    """
    caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)
    rows: list[dict[str, Any]] = []
    seen_campaign_ids: set[str] = set()
    caller_is_admin = _server._caller_is_admin(caller_user_id)

    for j in _server._autoresearch_jobs.values():
        if _is_ml_research_campaign_record(j):
            continue
        if not caller_is_admin and not _server._ownership_policy.check_read(
            caller_user_id,
            j.get("user_id"),
        ):
            continue
        if worldview_id and j.get("worldview_id") != worldview_id:
            continue
        campaign_id = j.get("campaign_id") or j.get("job_id")
        if isinstance(campaign_id, str) and campaign_id:
            seen_campaign_ids.add(campaign_id)
        rows.append(_research_campaign_row_from_autoresearch_job(campaign_id, j))

    try:
        durable_autoresearch_jobs = list(_server._get_job_store().list_autoresearch_jobs())
    except Exception:  # noqa: BLE001 - durable read failure should not hide live rows.
        logger.exception("campaign_list_autoresearch_job_store_load_failed")
        durable_autoresearch_jobs = []
    for campaign_id, meta in durable_autoresearch_jobs:
        if not isinstance(meta, dict):
            continue
        if _is_campaign_launch_lock(meta):
            # Launch-lock marker rows are not campaigns — skip them so they never
            # render in the inventory or hydrate into _autoresearch_jobs.
            continue
        if _is_ml_research_campaign_record(meta):
            continue
        resolved_campaign_id = meta.get("campaign_id") or meta.get("job_id") or campaign_id
        if not isinstance(resolved_campaign_id, str) or not resolved_campaign_id:
            continue
        if resolved_campaign_id in seen_campaign_ids:
            continue
        if not caller_is_admin and not _server._ownership_policy.check_read(
            caller_user_id,
            meta.get("user_id"),
        ):
            continue
        if worldview_id and meta.get("worldview_id") != worldview_id:
            continue
        _ensure_autoresearch_owner_index(resolved_campaign_id, meta)
        try:
            _server._autoresearch_jobs.setdefault(
                resolved_campaign_id,
                _autoresearch_job_from_meta(resolved_campaign_id, meta),
            )
        except Exception:  # noqa: BLE001 - list rows can still render from meta.
            logger.debug(
                "campaign_list_autoresearch_memory_hydrate_failed",
                extra={"campaign_id": resolved_campaign_id},
                exc_info=True,
            )
        seen_campaign_ids.add(resolved_campaign_id)
        rows.append(
            _research_campaign_row_from_autoresearch_job(
                resolved_campaign_id,
                meta,
            )
        )

    loop = asyncio.get_running_loop()
    durable_future = loop.run_in_executor(
        _CAMPAIGN_LIST_DURABLE_EXECUTOR,
        lambda: _server._load_research_campaigns_file(
            caller_user_id=caller_user_id,
            wv_id=worldview_id,
        ),
    )
    durable_future.add_done_callback(_consume_campaign_list_future)
    done, _pending = await asyncio.wait(
        {durable_future},
        timeout=_CAMPAIGN_LIST_DURABLE_TIMEOUT_S,
    )
    if done:
        try:
            queued_campaigns = durable_future.result()
        except HTTPException:
            queued_campaigns = []
    else:
        logger.warning(
            "campaign_list_durable_load_timeout",
            extra={
                "caller_user_id": caller_user_id,
                "worldview_id": worldview_id,
                "timeout_s": _CAMPAIGN_LIST_DURABLE_TIMEOUT_S,
            },
        )
        queued_campaigns = []
    for c in queued_campaigns:
        if _is_ml_research_campaign_record(c):
            continue
        campaign_id = c.get("campaign_id")
        if not isinstance(campaign_id, str) or not campaign_id:
            continue
        if campaign_id in seen_campaign_ids:
            continue
        rows.append(
            {
                "campaign_id": campaign_id,
                "worldview_id": c.get("worldview_id"),
                "family": c.get("family") or c.get("strategy_name"),
                "universe": list(c.get("universe") or []),
                "status": c.get("status"),
                "max_loops": c.get("max_loops") or c.get("max_iterations"),
                "created_at": c.get("created_at"),
                "started_at": c.get("started_at") or c.get("created_at"),
                "description": c.get("description") or c.get("hypothesis_text"),
                "error": c.get("error"),
                "failure_reason": c.get("failure_reason"),
                "completion_reason": c.get("completion_reason"),
                "source": c.get("source", "mcp"),
                "user_id": c.get("user_id") or caller_user_id,
                "owner": c.get("user_id") or caller_user_id,
                "total_hypotheses_tested": c.get("total_hypotheses_evaluated"),
                "accepted_count": c.get("total_hypotheses_accepted"),
            }
        )

    return rows


# ---------------------------------------------------------------------------
# POST /api/research/campaigns
# ---------------------------------------------------------------------------


@router.post("/api/research/campaigns")
async def queue_research_campaign(
    body: dict,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Queue a new research campaign from the Research UI.

    Persists the campaign entry to ``research-campaigns`` (database layer) with
    status="queued". Does NOT spawn a subprocess — running the campaign is
    out of scope; this endpoint only records intent.
    """
    import datetime

    hypothesis_text = (body or {}).get("hypothesis_text", "")
    strategy_name = (body or {}).get("strategy_name")
    universe = (body or {}).get("universe") or []

    if not strategy_name:
        raise HTTPException(status_code=400, detail="strategy_name is required")
    if not isinstance(universe, list):
        raise HTTPException(status_code=400, detail="universe must be a list")

    campaign_id = uuid.uuid4().hex[:8]
    created_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)

    # Resolve worldview_id from request body or first registered worldview.
    wv_id_from_body = (body or {}).get("worldview_id")
    if isinstance(wv_id_from_body, str) and wv_id_from_body:
        worldview_id_resolved = wv_id_from_body
    else:
        wv_ids = await _server.run_blocking(_server._user_worldview_ids, caller_user_id)
        if not wv_ids:
            raise HTTPException(status_code=400, detail="No worldview registered for user")
        worldview_id_resolved = wv_ids[0]

    await _server.run_blocking(
        _server._save_campaign,
        {
            "campaign_id": campaign_id,
            "hypothesis_text": hypothesis_text,
            "strategy_name": strategy_name,
            "family": strategy_name,
            "universe": universe,
            "status": "queued",
            "created_at": created_at,
            "iterations": 0,
            "hypotheses": [],
            "config_path": None,
            "user_id": caller_user_id,
            "worldview_id": worldview_id_resolved,
        },
        caller_user_id=caller_user_id,
    )

    return {"campaign_id": campaign_id, "status": "queued"}


# ---------------------------------------------------------------------------
# DELETE /api/research/campaigns/queued
# ---------------------------------------------------------------------------


@router.delete("/api/research/campaigns/queued")
async def clear_queued_campaigns(
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict[str, int]:
    """Remove all queued (and unknown-status) campaigns from the caller's store.

    Lists all campaigns via the indexed campaign store and deletes those with
    queued/unknown/missing status. Operates across all worldviews for the caller.
    """
    caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)

    def _do_clear() -> int:
        store = _server.make_campaign_store(backend_factory=_server._get_user_store)
        removed = 0
        for c in store.list_campaigns(caller_user_id, limit=None):
            if c.get("status") in ("queued", "unknown", None):
                campaign_id = c.get("campaign_id")
                if campaign_id:
                    store.delete(caller_user_id, campaign_id)
                    removed += 1
        return removed

    removed = await _server.run_blocking(_do_clear)
    return {"removed": removed}


# ---------------------------------------------------------------------------
# GET /alpha-pool
# ---------------------------------------------------------------------------


@router.get("/alpha-pool")
async def get_alpha_pool(
    worldview_id: str | None = Query(None, pattern=_WORLDVIEW_ID_PATTERN),
    limit: int = Query(100, ge=1, le=500),
    cursor: str | None = Query(None),
    sort: str = Query("quality"),
    stage: str | None = Query(None),
    q: str | None = Query(None, max_length=200),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    if worldview_id is None:
        raise HTTPException(status_code=400, detail="worldview_id is required")
    caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)
    # Offload to worker thread: pool assembly may issue blocking DynamoDB calls
    # (signals DAO + lazy-heal writes) which would otherwise stall the event loop.
    payload = await _server.run_blocking(
        _server._get_alpha_pool_for_user,
        worldview_id,
        caller_user_id,
    )
    try:
        return _server._window_alpha_pool_payload(
            payload,
            limit=limit,
            cursor=cursor,
            sort=sort,
            stage=stage,
            q=q,
            worldview_id=worldview_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


# ---------------------------------------------------------------------------
# GET /api/alpha-pool
# ---------------------------------------------------------------------------


@router.get("/api/alpha-pool")
async def get_alpha_pool_api(
    worldview_id: str | None = Query(None, pattern=_WORLDVIEW_ID_PATTERN),
    limit: int = Query(100, ge=1, le=500),
    cursor: str | None = Query(None),
    sort: str = Query("quality"),
    stage: str | None = Query(None),
    q: str | None = Query(None, max_length=200),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict:
    """Alias of GET /alpha-pool for the /api/* namespace."""
    if worldview_id is None:
        raise HTTPException(status_code=400, detail="worldview_id is required")
    caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)
    payload = await _server.run_blocking(
        _server._get_alpha_pool_for_user,
        worldview_id,
        caller_user_id,
    )
    try:
        return _server._window_alpha_pool_payload(
            payload,
            limit=limit,
            cursor=cursor,
            sort=sort,
            stage=stage,
            q=q,
            worldview_id=worldview_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


# ---------------------------------------------------------------------------
# GET /api/alpha-pool/entry/{alpha_id}
# ---------------------------------------------------------------------------


@router.get("/api/alpha-pool/entry/{alpha_id}")
async def get_alpha_pool_entry_api(
    alpha_id: str,
    worldview_id: str | None = Query(None, pattern=_WORLDVIEW_ID_PATTERN),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict:
    """Single-alpha drill-down lookup, unaffected by /api/alpha-pool pagination."""
    if worldview_id is None:
        raise HTTPException(status_code=400, detail="worldview_id is required")
    caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)
    row = await _server.run_blocking(
        _server._find_alpha_pool_entry_row, worldview_id, alpha_id, caller_user_id
    )
    if row is None:
        raise HTTPException(
            status_code=404,
            detail=f"alpha_id {alpha_id!r} not found in worldview {worldview_id!r} alpha pool",
        )
    return {"worldview_id": worldview_id, "alpha_id": alpha_id, "alpha": row}


# ---------------------------------------------------------------------------
# GET /wiki/findings
# ---------------------------------------------------------------------------


@router.get("/wiki/findings")
async def get_wiki_findings():
    findings_path = (
        Path(__file__).resolve().parent.parent.parent
        / "docs"
        / "strategies"
        / "wiki"
        / "findings_full.tsv"
    )
    if not findings_path.exists():
        return {"findings": [], "count": 0}
    rows = []
    with findings_path.open() as f:
        reader = csv.DictReader(f, delimiter="\t")
        for row in reader:
            rows.append(
                {
                    "slug": row.get("slug", ""),
                    "campaign": row.get("campaign", ""),
                    "family": row.get("family", ""),
                    "verdict": row.get("verdict", ""),
                    "is_sharpe": row.get("is_sharpe", ""),
                    "oos_sharpe": row.get("oos_sharpe", ""),
                    "oos_max_dd": row.get("oos_max_dd", ""),
                    "date": row.get("date", ""),
                }
            )
    return {"findings": rows, "count": len(rows)}


# ---------------------------------------------------------------------------
# GET /api/research/configs
# ---------------------------------------------------------------------------


@router.get("/api/research/configs")
async def list_research_configs(
    worldview_id: str = Query(...),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """List Backtesting-stage strategy entries.

    Source is the per-user/per-worldview strategy catalog.
    """
    caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)
    catalog_entries: list[dict[str, Any]] = []
    from rivus.strategy_registry_service import StrategyRegistryError, list_backtest_entries

    try:
        catalog_entries.extend(
            await _server.run_blocking(list_backtest_entries, caller_user_id, worldview_id)
        )
    except StrategyRegistryError as exc:
        logger.warning(
            "strategy_catalog_backtest_list_failed",
            extra={"user_id": caller_user_id, "worldview_id": worldview_id, "error": str(exc)},
        )
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return catalog_entries


# ---------------------------------------------------------------------------
# POST /api/research/configs/{strategy_id}/promote
# ---------------------------------------------------------------------------


@router.post("/api/research/configs/{strategy_id}/promote")
async def promote_research_config(
    strategy_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Promote a Backtest-stage strategy into paper mode.

    DB-native catalog strategies update ``deploy_mode`` in place.

    Returns 401 when no auth token is supplied — promote writes to a
    user-owned directory, so the caller must identify themselves.
    """
    caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)

    from rivus.strategy_registry_service import (
        StrategyRegistryError,
        get_strategy_record,
        update_strategy_runtime_params,
    )

    for wv_id in _server._user_worldview_ids(caller_user_id):
        try:
            await _server.run_blocking(get_strategy_record, caller_user_id, wv_id, strategy_id)
        except StrategyRegistryError:
            continue
        try:
            await _server.run_blocking(
                update_strategy_runtime_params,
                caller_user_id,
                wv_id,
                strategy_id,
                {},
                deploy_mode=STRATEGY_MODE_PAPER,
            )
        except StrategyRegistryError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        _server._invalidate_cache(
            f"deploy_templates:{caller_user_id}:{wv_id}",
            f"deploy_templates:{caller_user_id}",
        )
        return {
            "strategy_id": strategy_id,
            "mode": STRATEGY_MODE_PAPER,
            "storage": STRATEGY_STORAGE_REGISTRY,
            "next_steps": (
                "Before promoting to live - verify recent "
                "3m/6m OOS metrics (Sharpe>=0.5, return>=0%, MaxDD<=10%) and "
                "complete paper trading per CLAUDE.md gates."
            ),
        }
    raise HTTPException(status_code=404, detail=f"Research config not found: {strategy_id}")


# ---------------------------------------------------------------------------
# POST /api/research/configs/create-from-ml-model
# ---------------------------------------------------------------------------


@router.post("/api/research/configs/create-from-ml-model")
async def create_research_config_from_ml_model(
    body: CreateResearchFromMlModelRequest,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Create a DB-native Backtest-stage strategy wiring ``ml_score`` to a trained model.

    This is the lifecycle bridge after ML training: the model artifact exists on
    disk (``model_version`` hash) but execution needs a strategy catalog variant
    under the same worldview universe as training / alpha pool.

    Template: score-proportional ``ml_score`` (fixed ``model_version``, no CSM
    cross-sectional template in this path — see strategy docstring).
    """
    import re as _re

    mv = body.model_version.strip()
    if not mv:
        raise HTTPException(status_code=400, detail="model_version is required")

    if body.strategy_registry_key != ML_SCORE_STRATEGY_KEY:
        raise HTTPException(
            status_code=400,
            detail=(
                "Only strategy_registry_key=" f"{ML_SCORE_STRATEGY_KEY!r} is supported for now."
            ),
        )

    config_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)
    wv = _server._load_worldview_detail(body.worldview_id, user_id=config_user_id)
    if wv is None:
        raise HTTPException(status_code=404, detail="Worldview not found")
    wv_id = wv.get("id")
    universe = wv.get("universe")
    if not isinstance(universe, list) or not universe:
        raise HTTPException(
            status_code=400,
            detail="Selected worldview has an empty universe — edit it in Worldviews.",
        )

    model_entry = _server._find_ml_model_entry(
        mv,
        user_id=config_user_id,
        worldview_id=str(wv_id),
    )
    model_ok = model_entry is not None
    if not model_ok:
        raise HTTPException(
            status_code=404,
            detail=(
                f"No trained model artifact found for model_version={mv!r} in the "
                f"cloud ModelStore registry for user_id={config_user_id!r} "
                f"worldview_id={wv_id!r}. Finish training or pick "
                "another model from GET /api/ml/models."
            ),
        )

    try:
        bar_freq = _server._worldview_bar_frequency(wv)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # Worldview universes are canonical instrument ids; the backtest worker
    # loads bars under prefixed fetch ids. Resolve here — same contract as
    # launch_ml_train — or the created ml_score strategy queries ids that are
    # never present in the loaded bars and every backtest fails at runtime.
    # (Already-prefixed ids pass through unchanged.)
    # Offloaded for the same reason as the ``launch_ml_train`` call sites: catalog
    # resolution issues one durable-store query per uncached instrument, and this
    # endpoint is on the event loop.
    resolved_fetch_ids = await _server.run_blocking(
        _server._resolve_worldview_bar_fetch_instruments, universe, bar_freq
    )
    universe = [resolved_fetch_ids[c] for c in universe]
    fees_bps = float(wv.get("fee_taker_bps") or 8.0)
    fee_maker_bps = wv.get("fee_maker_bps")
    min_inst = max(1, min(3, len(universe)))

    safe_mv = _re.sub(r"[^a-zA-Z0-9._-]+", "_", mv)[:24]
    stem = f"rivus_ml_{safe_mv}_{uuid.uuid4().hex[:6]}"

    short_mv = mv[:12] + ("…" if len(mv) > 12 else "")
    disp = body.display_name.strip() if body.display_name else None
    if not disp:
        disp = f"RIVUS ML score · {short_mv}"

    # Single source of truth for strategy params — used in both the catalog
    # variant and the immediately-enqueued backtest so they always match.
    _strategy_params: dict = {
        "instruments": list(universe),
        "user_id": config_user_id,
        "worldview_id": wv_id,
        "model_version": mv,
        "walk_forward": False,
        "feature_spec_version": body.feature_spec_version,
        "max_gross": 0.9,
        "fees_bps": fees_bps,
        "rebalance_bars": 24,
        "min_instruments": min_inst,
        "frequency": bar_freq,
    }
    if fee_maker_bps is not None:
        _strategy_params["fees_maker_bps"] = float(fee_maker_bps)

    description = (
        "RIVUS template — prediction-proportional ml_score strategy using a fixed "
        f"model_version={mv}. Same worldview universe as ML training / alpha pool; "
        "edit dates and risk knobs before running a backtest."
    )
    from rivus.strategy_registry_service import (
        StrategyRegistryError,
        upsert_strategy,
    )

    try:
        upsert_strategy(
            user_id=config_user_id,
            worldview_id=str(wv_id),
            strategy_id=stem,
            module_path="flow_framework.v3.strategies.ml_score_strategy",
            class_name="MLScoreStrategy",
            display_name=disp,
            description=description,
            default_params={
                **_strategy_params,
                "start_date": body.start_date,
                "end_date": body.end_date,
                "initial_capital": str(body.initial_capital),
                "bar_frequencies": [bar_freq],
                "primary_frequency": bar_freq,
                "fees_bps": fees_bps,
                "slippage_bps": 4.0,
                "max_historical_bars": 5500,
                "description": description,
                "strategy_spec_path": "rivus/strategy_specs/rivus_ml_score_template.md",
            },
        )
    except StrategyRegistryError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    _server._invalidate_cache(f"deploy_templates:{config_user_id}")

    job_id: Optional[str] = None
    backtest_error: Optional[str] = None
    if body.run_backtest:
        from rivus.backtest_memory_profile import resolve

        backtest_overrides = {
            "instruments": list(universe),
            "worldview_id": wv_id,
            "bar_frequencies": [bar_freq],
            "primary_frequency": bar_freq,
            "fees_bps": fees_bps,
            "slippage_bps": 4.0,
            "max_historical_bars": 5500,
            "strategy_params": _strategy_params,
        }
        if fee_maker_bps is not None:
            backtest_overrides["fees_maker_bps"] = float(fee_maker_bps)
        memory_profile = resolve(_server._get_user_store(config_user_id), str(wv_id))
        try:
            bt_result = json.loads(
                _server.run_backtest_subprocess(
                    # ``stem`` — the first-class strategy record just upserted —
                    # is what every resolver keys on (``resolve_runtime`` ->
                    # ``get_strategy_record``). Dispatching the built-in key
                    # ``ml_score`` with ``variant_id=stem`` instead made the
                    # dispatch resolve as a VARIANT of the built-in; no variant
                    # row is ever written here, so every ML OOS gate died with
                    # "variant_id ... not found". The MLScoreStrategy class is
                    # reached via the record's module_path/class_name, exactly
                    # as the paper/live deploy-config path does.
                    strategy_id=stem,
                    start_date=body.start_date,
                    end_date=body.end_date,
                    # ``run_backtest_subprocess`` accepts ``float``; coerce at
                    # this boundary rather than widening its signature.
                    initial_capital=float(body.initial_capital),
                    overrides=backtest_overrides,
                    user_id=config_user_id,
                    memory_profile=memory_profile,
                )
            )
        except (OSError, RuntimeError, ValueError, TypeError) as exc:
            raise exc
        if bt_result.get("ok") is False:
            err = bt_result.get("error")
            error_message = err.get("message") if isinstance(err, dict) else None
            backtest_error = (
                str(error_message) if error_message else "Backtest could not be enqueued"
            )
        else:
            data = bt_result.get("data")
            job_id = data.get("job_id") if isinstance(data, dict) else None
            if job_id and job_id in _server._backtest_jobs:
                _server.update_active_backtest_job_metadata(
                    job_id,
                    {
                        "source": "strategy_tuning",
                        "user_id": config_user_id,
                        "worldview_id": wv_id,
                        "strategy_id": stem,
                        # No ``variant_id``: the worker resolves with
                        # ``meta.get("variant_id") or overrides.get("variant_id")``
                        # (rivus/worker/runner.py), so stamping the record id
                        # here would reintroduce the variant lookup that fails.
                        "strategy_display_name": disp,
                    },
                )
                # activity_backtest_jobs is keyed per caller
                # (activity_backtest_jobs:<user_id>) so it needs prefix
                # invalidation; exact-match would no-op.
                _server._invalidate_cache("backtests")
                _server._invalidate_cache_prefix("activity_backtest_jobs")

    if job_id:
        next_steps = (
            "Backtest enqueued — monitor progress in Strategies → Backtesting section. "
            "Promote to paper when metrics look acceptable."
        )
    else:
        next_steps = (
            "Backtest-stage strategy created. Open Strategies → find this row → "
            "run backtest / promote to paper when metrics look acceptable."
        )

    return {
        "strategy_id": stem,
        "mode": "research",
        "worldview_id": wv_id,
        "user_id": config_user_id,
        "model_version": mv,
        "display_name": disp,
        "variant_id": stem,
        "storage": "strategy_registry",
        "job_id": job_id,
        "backtest_error": backtest_error,
        "next_steps": next_steps,
    }


# ---------------------------------------------------------------------------
# PUT /api/research/alphas/{slug}/status
# ---------------------------------------------------------------------------


@router.put("/api/research/alphas/{slug}/status")
async def update_alpha_status(
    slug: str,
    body: dict,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Update the ``pool_status`` recorded in an alpha's stored summary.

    Reads the alpha's newest backtest summary from the DynamoDB-backed
    ``BacktestResultStore`` (ADR-025), mutates ``pool_status``, writes it back
    via the store, and invalidates the ``alphas`` / ``alpha_pool`` TTL caches so
    the UI picks up the change on its next poll. ADR-015: the signal file remains
    the source of truth for pool membership; this summary mirror is for legacy
    UI consumers.
    """
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Request body must be a JSON object")
    new_status = body.get("pool_status")
    if not isinstance(new_status, str) or new_status not in _server._ALLOWED_POOL_STATUSES:
        allowed = ", ".join(sorted(_server._ALLOWED_POOL_STATUSES))
        raise HTTPException(
            status_code=400,
            detail=f"pool_status must be one of: {allowed}",
        )

    from flow_framework.v3.paths import get_backtest_result_store

    # The alpha summary lives in the OWNING (caller's) partition (ADR-025).
    # There is no user-less "system" partition, so auth is REQUIRED — an
    # anonymous caller is rejected with 401 rather than reading a shared
    # namespace.
    caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)
    store = get_backtest_result_store(user_id=caller_user_id)
    summary = store.latest_for_strategy(slug)
    if summary is None:
        raise HTTPException(status_code=404, detail=f"Alpha not found: {slug}")

    summary["pool_status"] = new_status
    store.put(summary)

    # ADR-015: also write pool_status to the signal file when it exists.
    # The signal file is the source of truth for pool membership; the
    # summary mirror update above is preserved for legacy UI consumers.
    # Signals are keyed by worldview, so prefer the worldview_id on the
    # summary and fall back to scanning the per-user worldview dirs to find
    # which worldview owns this alpha.
    alpha_id = summary.get("id") or slug
    # Tenant isolation: bound the worldview scan to the CALLER's worldviews so a
    # strategy-slug collision across users cannot resolve to — and mutate —
    # another tenant's signal pool (rivus-signals is process-global per worldview).
    wv_id = summary.get("worldview_id") or _server._find_signal_worldview_id(
        alpha_id, caller_user_id=caller_user_id
    )
    # When the worldview_id rode in on the (caller-scoped) summary, verify it
    # still belongs to the caller before writing. An authenticated caller may
    # only mutate signal pool_status in one of their own worldviews; otherwise
    # skip the secondary write rather than touch a colliding cross-tenant pool.
    if (
        wv_id is not None
        and caller_user_id is not None
        and wv_id not in set(_server._user_worldview_ids(caller_user_id))
    ):
        wv_id = None
    # _set_signal_pool_status seeds a minimal stub row if the signal is not yet
    # in rivus-signals; stub is overwritten when _apply_alpha_metrics next runs.
    if wv_id is not None:
        _server._set_signal_pool_status(alpha_id, new_status, worldview_id=wv_id)
        _server._invalidate_cache("alphas", f"pool_cache_{wv_id}")
    else:
        _server._invalidate_cache("alphas")
    # The /api/alpha-pool response cache is keyed per (worldview, user); a
    # status change invalidates every variant via prefix (spec AC 10).
    _server._invalidate_cache_prefix("alpha_pool:")
    return {"ok": True, "slug": slug, "pool_status": new_status}


# ---------------------------------------------------------------------------
# GET /api/research/alphas
# ---------------------------------------------------------------------------


@router.get("/api/research/alphas")
async def get_research_alphas():
    return await _server.run_blocking(
        _server._cached,
        "research_alphas",
        _server.RESEARCH_ALPHAS_CACHE_TTL,
        _server._build_research_alphas,
    )


# ---------------------------------------------------------------------------
# GET /api/research/campaigns/{campaign_name}/hypotheses
# ---------------------------------------------------------------------------


@router.get("/api/research/campaigns/{campaign_name}/hypotheses")
async def get_campaign_hypotheses(
    campaign_name: str,
    refresh: bool = Query(False),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return every hypothesis tested in a campaign (any verdict).

    Requires an authenticated caller (401 on anonymous) who owns the campaign
    (403 otherwise). A campaign with no job-store meta returns 404.

    Reads ``docs/strategies/campaigns/<campaign_name>/loop_*/results.json``
    first; falls back to ``findings.tsv`` filtered by campaign when the loop
    directory layout is missing. Returns
    ``{"hypotheses": [], "message": "No hypothesis data available"}`` when the
    owned campaign exists but neither source has data for it yet.
    """
    # ``campaign_name`` arrives directly from the URL path; reject anything that
    # isn't a simple slug to prevent ``..`` traversal into arbitrary directories.
    if not re.fullmatch(r"[A-Za-z0-9_-]+", campaign_name):
        raise HTTPException(status_code=404, detail="Campaign not found")

    job = _load_autoresearch_job(campaign_name)
    if job is None:
        caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)
        for campaign in _server._load_research_campaigns_file(caller_user_id=caller_user_id):
            if campaign.get("campaign_id") != campaign_name:
                continue
            hypotheses = list(campaign.get("hypotheses") or [])
            if hypotheses:
                return {"hypotheses": hypotheses, "cached": False}
            return {
                "hypotheses": [],
                "message": "No hypothesis data available",
                "cached": False,
            }
        raise HTTPException(status_code=404, detail="Campaign not found")
    if _is_valid_internal_service_token(_caller_rivus_token):
        caller_user_id = str(job.get("user_id") or "").strip()
        if not caller_user_id:
            raise HTTPException(status_code=400, detail="campaign user_id is required")
    else:
        caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)
    if not _server._ownership_check_read(caller_user_id, job.get("user_id")):
        raise HTTPException(status_code=403, detail="Caller cannot read this campaign")

    campaign_dir = _server._resolve_campaign_dir(campaign_name) or (
        _server._get_campaigns_dir() / campaign_name
    )

    is_alpha_campaign = (
        job.get(_server.AUTORESEARCH_KIND_FIELD) == _server.AutoresearchKind.alpha_mining.value
    )
    if is_alpha_campaign:
        builder = (
            _fresh_campaign_detail_read_model if refresh else _cached_campaign_detail_read_model
        )
        detail = await asyncio.to_thread(builder, campaign_name, job)
        hypotheses = detail.get("hypotheses") if isinstance(detail, dict) else []
        if hypotheses:
            return {"hypotheses": hypotheses, "cached": True}
        return {
            "hypotheses": [],
            "message": "No hypothesis data available",
            "cached": True,
        }
    else:
        hypotheses = []

    if not hypotheses:
        hypotheses = _server._read_campaign_loop_hypotheses(campaign_dir)

    if not hypotheses:
        hypotheses = _server._read_campaign_findings_hypotheses(campaign_name)

    if not hypotheses and is_alpha_campaign:
        hypotheses = _derive_agent_campaign_hypotheses(campaign_name, job)

    if not hypotheses:
        return {"hypotheses": [], "message": "No hypothesis data available"}

    # Enrich hypotheses with reproducibility info from alpha_pools.json:
    # match each hypothesis ``slug`` against ``alpha_pool`` entries by ``name``
    # first, then ``id``. Surviving alphas already record ``code_commit``,
    # ``code_branch``, ``config`` and ``key_params`` — surface them on the
    # hypothesis so the UI can render a "Reproduce" block. Hypotheses with no
    # alpha-pool match (e.g. rejected ones) are left untouched.
    pool = _server._load_alpha_pool()
    if isinstance(pool, dict):
        alpha_pool = pool.get("alpha_pool", [])
        if isinstance(alpha_pool, list):
            by_name: dict[str, dict] = {}
            by_id: dict[str, dict] = {}
            for entry in alpha_pool:
                if not isinstance(entry, dict):
                    continue
                name = entry.get("name")
                if isinstance(name, str) and name and name not in by_name:
                    by_name[name] = entry
                entry_id = entry.get("id")
                if isinstance(entry_id, str) and entry_id and entry_id not in by_id:
                    by_id[entry_id] = entry
            for hyp in hypotheses:
                slug = hyp.get("slug")
                if not slug:
                    continue
                match = by_name.get(slug) or by_id.get(slug)
                if match is None:
                    continue
                for field in ("code_commit", "code_branch", "config", "key_params"):
                    value = match.get(field)
                    if value is not None:
                        hyp[field] = value

    return {"hypotheses": hypotheses}


@router.get("/api/research/campaigns/{campaign_name}/detail")
async def get_campaign_detail(
    campaign_name: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return the cached campaign detail read model for the UI."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", campaign_name):
        raise HTTPException(status_code=404, detail="Campaign not found")

    job = _load_autoresearch_job(campaign_name)
    if job is None:
        caller_user_id = _server._require_caller_user_id(
            _caller_session_id,
            _caller_rivus_token,
        )
        for campaign in _server._load_research_campaigns_file(caller_user_id=caller_user_id):
            if campaign.get("campaign_id") != campaign_name:
                continue
            return {
                "campaign_id": campaign_name,
                "job_id": campaign.get("job_id") or campaign_name,
                "status": campaign.get("status"),
                "worldview_id": campaign.get("worldview_id"),
                "family": campaign.get("family") or campaign.get("strategy_name"),
                "universe": list(campaign.get("universe") or []),
                "max_loops": int(campaign.get("max_loops") or campaign.get("max_iterations") or 0),
                "loop_summary": {
                    "max_loops": int(
                        campaign.get("max_loops") or campaign.get("max_iterations") or 0
                    ),
                    "current_loop": 0,
                    "loop_status": campaign.get("status") or "unknown",
                    "loops_completed": 0,
                },
                "loops": {},
                "hypotheses": list(campaign.get("hypotheses") or []),
                "logs": list(campaign.get("logs") or [])[-30:],
                "cached": False,
            }
        raise HTTPException(status_code=404, detail="Campaign not found")
    if _is_valid_internal_service_token(_caller_rivus_token):
        caller_user_id = str(job.get("user_id") or "").strip()
        if not caller_user_id:
            raise HTTPException(status_code=400, detail="campaign user_id is required")
    else:
        caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)
    if not _server._ownership_check_read(caller_user_id, job.get("user_id")):
        raise HTTPException(status_code=403, detail="Caller cannot read this campaign")

    if job.get(_server.AUTORESEARCH_KIND_FIELD) != _server.AutoresearchKind.alpha_mining.value:
        hypotheses_resp = await get_campaign_hypotheses(
            campaign_name,
            _caller_session_id=_caller_session_id,
            _caller_rivus_token=_caller_rivus_token,
        )
        hypotheses = (
            hypotheses_resp.get("hypotheses", []) if isinstance(hypotheses_resp, dict) else []
        )
        return {
            "campaign_id": campaign_name,
            "job_id": job.get("job_id") or campaign_name,
            "status": job.get("status"),
            "max_loops": int(job.get("max_loops") or 0),
            "loop_summary": {
                "max_loops": int(job.get("max_loops") or 0),
                "current_loop": 0,
                "loop_status": job.get("status") or "unknown",
                "loops_completed": 0,
            },
            "loops": {},
            "hypotheses": hypotheses,
            "logs": list(job.get("logs") or [])[-30:],
            "cached": False,
        }

    detail = await asyncio.to_thread(_cached_campaign_detail_read_model, campaign_name, job)
    return {**detail, "cached": True}


# ---------------------------------------------------------------------------
# POST /api/research/autoresearch/{campaign_name}/loops/{loop_num}/proposals
# ---------------------------------------------------------------------------


def _proposal_declared_repair_target(prop: dict[str, Any]) -> Optional[str]:
    explicit = prop.get("repair_of") or prop.get("repairs_slug") or prop.get("parent_slug")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    text = " ".join(
        str(prop.get(key) or "") for key in ("title", "hypothesis", "description", "notes")
    )
    match = re.search(r"\bREPAIR\s+of\s+([A-Za-z0-9_-]+)", text, flags=re.IGNORECASE)
    return match.group(1) if match else None


def _infra_retry_exempt_alpha_ids(store: Any, campaign_name: str) -> frozenset[str]:
    """alpha_ids the ADR-187 repeat gate must not refuse (ADR-086(c) infra-retry).

    A candidate whose compute never received real market data is instructed by
    ``dag_alpha._build_infra_retry_prompt`` to re-dispatch UNMODIFIED -- same
    alpha_id, no lineage fields, "do not treat this as a repair task". The repeat
    gate would otherwise classify that as a within-campaign repeat and answer it
    with "propose materially different alphas", defeating the mechanism.

    Reads the PERSISTED detail artifact, deliberately not
    ``_cached_campaign_detail_read_model``: that one derives the read model, and
    the derivation itself writes loop proposals back (the alpha_id migration
    writeback). Calling it from the proposal-write path put a write side effect
    inside another write -- caught by a test asserting the store was written
    once. A plain store read has no such effect.

    Uses the shared ``row_is_infra_retry_candidate`` predicate -- the same one the
    agent prompt uses -- so agent and route can never disagree, and so nothing the
    proposal payload claims can manufacture an exemption.

    Best-effort, and stale-safe in the right direction: a missing or not-yet-
    refreshed artifact yields an empty set, leaving the gate STRICTER, never
    laxer. A wrongly-refused infra-retry costs one bounded repair turn; a
    wrongly-admitted repeat costs the Batch compute this gate exists to save.
    """
    try:
        detail = store.get_autoresearch_detail(campaign_name)
        rows = detail.get("hypotheses") if isinstance(detail, dict) else None
        if not isinstance(rows, list):
            return frozenset()
        # ALL-row, not ANY-row: an alpha_id is exempt only if it has an
        # infra-retry row AND no row showing it ever actually ran.
        #
        # Any-row semantics would be a third bypass of this gate if the artifact
        # ever carried more than one row per alpha_id: a loop-1
        # DATA_SOURCE_EXHAUSTED coexisting with a loop-3 FAILED would exempt that
        # alpha PERMANENTLY, including at loop 5 after it genuinely ran and
        # failed -- the exact c208 shape sailing through. Today
        # ``_merge_hypothesis_rows_by_slug`` collapses to one row per alpha_id so
        # the two readings coincide, but that is an invariant of a DIFFERENT
        # function; this must not silently become a bypass if it changes.
        exempt: set[str] = set()
        ran: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            alpha_id = _proposal_alpha_id(row)
            if not alpha_id:
                continue
            if row_is_infra_retry_candidate(row):
                exempt.add(alpha_id)
            elif row.get("verdict"):
                # Any OTHER recorded verdict means this alpha did run. A row with
                # no verdict at all is merely pending and proves nothing.
                ran.add(alpha_id)
        return frozenset(exempt - ran)
    except Exception as exc:  # noqa: BLE001 - enrichment must not break the write
        logger.warning(
            "infra_retry_exemption_lookup_failed",
            extra={"campaign_name": campaign_name, "error": str(exc)},
        )
        return frozenset()


def _record_repeat_rejection(
    store: Any, campaign_name: str, loop_num: int, alpha_ids: list[str]
) -> None:
    """Surface a within-campaign repeat on the campaign read model (ADR-187).

    Guarded: an unguarded raise would convert a designed-RETRYABLE rejection into
    a 500 the typed-disposition routing cannot recognise, and would do so hardest
    under exactly the store contention that makes this write fail. The structured
    log at the call site is the authoritative record.

    A blind overwrite of the LAST rejection, deliberately not a running total: a
    cumulative counter needs a read-modify-write on shared meta and can lose
    updates, and "loop N was refused for repeating X, Y" is more actionable than
    an integer.
    """
    try:
        store.update_autoresearch_meta(
            campaign_name,
            {
                CAMPAIGN_REPEAT_REJECTION_FIELD: {
                    "loop_num": loop_num,
                    "alpha_ids": alpha_ids,
                }
            },
        )
    except Exception as exc:  # noqa: BLE001 - observability must not break the refusal
        logger.warning(
            "repeat_rejection_meta_write_failed",
            extra={"campaign_name": campaign_name, "loop_num": loop_num, "error": str(exc)},
        )


def _merge_loop_proposals_by_alpha_id(
    existing: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for prop in [*existing, *incoming]:
        if not isinstance(prop, dict):
            continue
        alpha_id = _proposal_alpha_id(prop)
        if not alpha_id:
            continue
        if alpha_id not in merged:
            order.append(alpha_id)
            merged[alpha_id] = {}
        next_prop = {**prop, "alpha_id": alpha_id}
        if not isinstance(next_prop.get("slug"), str) or not next_prop["slug"].strip():
            next_prop["slug"] = alpha_id
        merged[alpha_id] = {**merged[alpha_id], **next_prop}
    return [merged[alpha_id] for alpha_id in order]


def _proposal_contract_error(prop: dict[str, Any], loop_num: int, index: int) -> str | None:
    if str(prop.get("experiment_type") or "") == "ml_campaign":
        if not isinstance(prop.get("job_id"), str) or not prop["job_id"].strip():
            return f"ML experiment proposal loop-{loop_num}-proposal-{index + 1} missing job_id"
        if not isinstance(prop.get("hypothesis"), str) or not prop["hypothesis"].strip():
            return (
                f"ML experiment proposal loop-{loop_num}-proposal-{index + 1} " "missing hypothesis"
            )
        return None
    alpha_id = _proposal_alpha_id(prop) or f"loop-{loop_num}-proposal-{index + 1}"
    logic = prop.get("alpha_logic")
    if not isinstance(logic, dict):
        return f"proposal {alpha_id} missing required structured alpha_logic"
    for field, expected_type in _REQUIRED_ALPHA_LOGIC_FIELDS.items():
        value = logic.get(field)
        if not isinstance(value, expected_type):
            return f"proposal {alpha_id} missing required structured " f"alpha_logic.{field}"
        if expected_type is str and not value.strip():
            return f"proposal {alpha_id} missing required structured " f"alpha_logic.{field}"
    return None


def _validate_loop_proposal_contract(proposals: list[Any], loop_num: int) -> None:
    for index, prop in enumerate(proposals):
        if not isinstance(prop, dict):
            raise HTTPException(
                status_code=422,
                detail=(
                    "alpha campaign proposal write rejected: "
                    f"proposal {index + 1} must be an object"
                ),
            )
        error = _proposal_contract_error(prop, loop_num, index)
        if error:
            raise HTTPException(
                status_code=422,
                detail=f"alpha campaign proposal write rejected: {error}",
            )


def _resolve_campaign_callback_user_id(
    campaign_name: str,
    x_session_id: Optional[str],
    x_rivus_token: Optional[str],
    store: Any,
) -> str:
    """Resolve proposal callback identity from user auth or internal service auth."""
    caller_user_id = _server._resolve_caller_user_id(x_session_id, x_rivus_token)
    if caller_user_id:
        return caller_user_id
    if x_rivus_token and _server._is_valid_internal_service_token(x_rivus_token):
        existing_job = _server._autoresearch_jobs.get(campaign_name)
        stored = store.get_autoresearch_meta(campaign_name)
        owner = (
            existing_job.get("user_id")
            if existing_job is not None
            else (
                stored.get("user_id")
                if isinstance(stored, dict) and stored.get("user_id") is not None
                else None
            )
        )
        if isinstance(owner, str) and owner.strip():
            return owner.strip()
    raise HTTPException(status_code=401, detail="Authorization required")


@router.post("/api/research/autoresearch/{campaign_name}/loops/{loop_num}/proposals")
async def post_campaign_loop_proposals(
    campaign_name: str,
    loop_num: int,
    body: dict,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Persist proposals for a loop (called by the research agent via action tool)."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", campaign_name):
        raise HTTPException(status_code=404, detail="Not found")
    store = _server._get_job_store()
    try:
        caller_user_id = _resolve_campaign_callback_user_id(
            campaign_name,
            _caller_session_id,
            _caller_rivus_token,
            store,
        )
    except HTTPException:
        _fail_running_autoresearch_job(
            campaign_name,
            (
                "alpha campaign proposal write failed authentication: "
                "agent callback returned 401 before loop proposals were persisted"
            ),
        )
        raise
    proposals = body.get("proposals", [])
    if not isinstance(proposals, list):
        raise HTTPException(status_code=422, detail="proposals must be a list")
    if not proposals:
        error = (
            "alpha campaign proposal write rejected: proposals must contain at "
            "least one generated hypothesis before compute dispatch"
        )
        _fail_running_autoresearch_job(campaign_name, error)
        raise HTTPException(status_code=422, detail=error)
    # Terminal-status guard: prevent a late relay/worker write from resurrecting
    # a cancelled or failed job.
    #
    # Ordering rule: the in-memory dict is authoritative in this server process.
    # resume_autoresearch_campaign flips job["status"] = "running" and persists
    # to DynamoDB BEFORE dispatching the relay, but DynamoDB read-after-write is
    # eventually consistent — a relay that calls back within milliseconds may see
    # the old "failed" status from get_autoresearch_meta().  Prefer in-memory
    # when an in-memory record exists; fall through to the persisted value only
    # when no in-memory record is present (i.e. the job was never loaded into
    # this process, which means it cannot be a just-resumed campaign).
    #
    # Single-process assumption: this correctness argument holds because the
    # server, agent worker, compute worker, and trading worker are co-located in
    # one process group sharing one _autoresearch_jobs dict (ADR-018 — four
    # co-located Rivus services). _autoresearch_jobs is process-local in-memory
    # state, not a shared store; if these services were ever split across
    # processes/hosts, the resumed job's in-memory "running" record would not be
    # visible to the surface handling the relay callback, and this gate would
    # need a strongly-consistent read (or a resume epoch/token) instead.
    existing_job = _server._autoresearch_jobs.get(campaign_name)
    stored = store.get_autoresearch_meta(campaign_name)
    current_status: Optional[str] = (
        existing_job.get("status")
        if existing_job is not None
        else (
            stored.get("status")
            if isinstance(stored, dict) and stored.get("status") is not None
            else None
        )
    )
    if _server._is_terminal_status(current_status):
        logger.warning(
            "proposals_write_blocked_terminal",
            extra={
                "campaign_name": campaign_name,
                "loop_num": loop_num,
                "status": current_status,
            },
        )
        return {"ok": False, "blocked": True, "reason": f"job is {current_status}"}
    owner_user_id = (
        existing_job.get("user_id")
        if existing_job is not None
        else (
            stored.get("user_id")
            if isinstance(stored, dict) and stored.get("user_id") is not None
            else None
        )
    )
    if not _server._ownership_check_write(caller_user_id, owner_user_id):
        logger.warning(
            "proposals_write_blocked_ownership",
            extra={
                "campaign_name": campaign_name,
                "loop_num": loop_num,
                "caller_user_id": caller_user_id,
            },
        )
        raise HTTPException(
            status_code=403, detail="Caller cannot write proposals for this campaign"
        )
    if current_status == _server.AUTORESEARCH_STATUS_AWAITING_LOCAL_AGENT:
        status_update = {"status": _server.AUTORESEARCH_STATUS_RUNNING}
        if existing_job is not None:
            existing_job.update(status_update)
        store.update_autoresearch_meta(campaign_name, status_update)
    existing_payload = store.get_autoresearch_loop_proposals(campaign_name, loop_num)
    existing_proposals = (
        existing_payload.get("proposals", []) if isinstance(existing_payload, dict) else []
    )
    if not isinstance(existing_proposals, list):
        existing_proposals = []
    try:
        existing_proposals, _existing_changed = _migrate_proposal_alpha_ids(
            [prop for prop in existing_proposals if isinstance(prop, dict)],
            loop_num,
        )
    except ValueError as exc:
        # A defective STORED row must never 500 the endpoint. Unlike the
        # incoming-proposals migration below, do NOT _fail_running_autoresearch_job
        # here — a stored-row defect is not the current write's fault and must not
        # kill the campaign; surface 422 and log it instead.
        logger.warning(
            "existing_loop_proposals_migration_failed",
            extra={"campaign_name": campaign_name, "loop_num": loop_num, "error": str(exc)},
        )
        raise HTTPException(
            status_code=422, detail=f"stored loop proposal row invalid: {exc}"
        ) from exc
    existing_alpha_ids = {
        _proposal_alpha_id(prop)
        for prop in existing_proposals
        if isinstance(prop, dict) and _proposal_alpha_id(prop)
    }
    for prop in proposals:
        if not isinstance(prop, dict):
            continue
        alpha_id = _proposal_alpha_id(prop)
        repair_target = _proposal_declared_repair_target(prop)
        if repair_target and repair_target != alpha_id and repair_target in existing_alpha_ids:
            raise HTTPException(
                status_code=422,
                detail=(
                    "alpha repair must reuse the original alpha_id; "
                    f"got alpha_id={alpha_id!r} repairing {repair_target!r}"
                ),
            )
    # Within-campaign repeat gate (ADR-187). Independent of the alpha pool and of
    # whether any metric was produced, so it works in the exact state that let
    # RC-campaign-c208 burn five loops on three alpha_ids: pool empty, zero
    # metrics, every verdict FAILED. Rejection is atomic and carries a typed
    # producer-assigned disposition (ADR-137/146) — never a prose-only reason.
    prior_alpha_ids = prior_loop_alpha_ids(
        loop_num,
        lambda prior: store.get_autoresearch_loop_proposals(campaign_name, prior),
        alpha_id_of=_proposal_alpha_id,
    )
    repeats = repeated_alpha_ids(
        [prop for prop in proposals if isinstance(prop, dict)],
        prior_alpha_ids,
        alpha_id_of=_proposal_alpha_id,
        declared_lineage_of=structured_lineage_target,
        exempt_alpha_ids=_infra_retry_exempt_alpha_ids(store, campaign_name),
    )
    if repeats and not all_proposals_are_repeats(
        proposals, repeats, alpha_id_of=_proposal_alpha_id
    ):
        # Partial repeat: DROP the repeated entries and keep the genuinely new
        # ones. Filtering individual entries costs nothing in atomicity — the
        # "rejecting the whole write discards progress" argument applies to
        # refusing the write, not to removing the specific proposals we have
        # already identified as spent. Logging alone would let a campaign burn
        # one dispatch slot per loop on a known repeat for its entire budget
        # while never tripping the hard rejection below.
        logger.warning(
            "loop_proposals_partial_within_campaign_repeat_dropped",
            extra={
                "campaign_name": campaign_name,
                "loop_num": loop_num,
                "repeated_alpha_ids": sorted(repeats),
                "dropped": len(repeats),
                "proposal_count": len(proposals),
            },
        )
        proposals = [
            prop
            for prop in proposals
            if not (isinstance(prop, dict) and _proposal_alpha_id(prop) in repeats)
        ]
        # Same observability as the atomic path. Without this an agent that pairs
        # one new alpha with one repeat every loop never trips the hard rejection
        # (which needs the write to be ALL repeats), never gets the typed
        # disposition, and keeps re-submitting the same spent alpha_id against a
        # cheerful ok:True forever. The dispatch waste is prevented either way;
        # this is what makes the waste visible.
        _record_repeat_rejection(store, campaign_name, loop_num, sorted(repeats))
    if repeats and all_proposals_are_repeats(proposals, repeats, alpha_id_of=_proposal_alpha_id):
        repeated = sorted(repeats)
        logger.warning(
            "loop_proposals_rejected_within_campaign_repeat",
            extra={
                "campaign_name": campaign_name,
                "loop_num": loop_num,
                "repeated_alpha_ids": repeated,
                "first_proposed_in_loops": [repeats[a] for a in repeated],
            },
        )
        # Surface it on the campaign read model, not only in the log. A blind
        # overwrite of the LAST rejection, deliberately not a running total: a
        # cumulative count would need a read-modify-write on shared meta and
        # could lose updates, and "loop N was rejected for repeating X, Y" is
        # more actionable to a human than a bare integer anyway. The structured
        # log above stays the complete history.
        _record_repeat_rejection(store, campaign_name, loop_num, repeated)
        # Deliberately NOT _fail_running_autoresearch_job: a repeat is a wasted
        # proposal turn, not a broken campaign. The soft-rejection shape routes
        # back through write_loop_proposals into the agent's existing bounded
        # hypothesize repair loop, which re-proposes with these ids named.
        return {
            "ok": False,
            "blocked": True,
            "disposition": CampaignWriteRejection.WITHIN_CAMPAIGN_REPEAT.value,
            "repeated_alpha_ids": repeated,
            "reason": (
                "every proposal in this write re-proposes an alpha_id this campaign "
                f"already ran in an earlier loop: {', '.join(repeated)}. Propose "
                "different alphas, or, if this is a deliberate refinement of a prior "
                "candidate, set parent_slug to the ancestor's alpha_id."
            ),
        }
    sanitized_proposals = [
        _strip_source_bodies(prop) if isinstance(prop, dict) else prop for prop in proposals
    ]
    try:
        sanitized_proposals, _changed = _migrate_proposal_alpha_ids(
            [prop for prop in sanitized_proposals if isinstance(prop, dict)],
            loop_num,
        )
    except ValueError as exc:
        error = f"alpha campaign proposal write rejected: {exc}"
        _fail_running_autoresearch_job(campaign_name, error)
        raise HTTPException(status_code=422, detail=error) from exc
    _validate_loop_proposal_contract(sanitized_proposals, loop_num)
    merged_proposals = _merge_loop_proposals_by_alpha_id(existing_proposals, sanitized_proposals)
    store.write_autoresearch_loop_proposals(campaign_name, loop_num, merged_proposals)
    try:
        job_for_detail = existing_job or store.get_autoresearch_meta(campaign_name) or {}
        cached = store.get_autoresearch_detail(campaign_name) or {}
        loops = cached.get("loops") if isinstance(cached.get("loops"), dict) else {}
        loop_key = str(loop_num)
        loop = loops.get(loop_key) if isinstance(loops.get(loop_key), dict) else {}
        hypotheses = {}
        for prop in merged_proposals:
            if not isinstance(prop, dict):
                continue
            alpha_id = _proposal_alpha_id(prop)
            if not alpha_id:
                continue
            slug = prop.get("slug") or alpha_id
            proposal_detail = _proposal_detail_fields(prop)
            hypotheses[alpha_id] = {
                "slug": str(slug),
                "alpha_id": alpha_id,
                "title": prop.get("title") or alpha_id,
                "family": prop.get("family") or prop.get("alpha_family_module") or "",
                "alpha_family_class": prop.get("alpha_family_class"),
                "hypothesis": proposal_detail["hypothesis"],
                "economic_rationale": proposal_detail.get("economic_rationale"),
                "expected_mechanism": proposal_detail.get("expected_mechanism"),
                "falsification_criteria": proposal_detail.get("falsification_criteria"),
                "mechanism": proposal_detail.get("mechanism"),
                "source_ref": proposal_detail.get("source_ref"),
                "source_version_id": proposal_detail.get("source_version_id"),
                "source_object_key": proposal_detail.get("source_object_key"),
                "code_hash": proposal_detail.get("code_hash"),
                "alpha_logic": proposal_detail["alpha_logic"],
                "detail_status": proposal_detail.get("detail_status"),
                "validation_error": proposal_detail.get("validation_error"),
                "complexity_estimate": prop.get("complexity_estimate") or "",
                "status": "proposed",
                "impl_result": None,
                "verdict": None,
                "is_peak_ic": None,
                "oos_peak_ic": None,
            }
        loop.update(
            {
                "status": "running",
                "stages": {stage: "done" if stage < 2 else "pending" for stage in range(1, 7)},
                "hypotheses": {**(loop.get("hypotheses") or {}), **hypotheses},
                "proposalsCount": len(merged_proposals),
                "evaluated": int(loop.get("evaluated") or 0),
                "accepted": int(loop.get("accepted") or 0),
            }
        )
        loops[loop_key] = loop
        max_loops = int(
            (job_for_detail or {}).get("max_loops") or cached.get("max_loops") or loop_num
        )
        detail_hypotheses = (
            cached.get("hypotheses") if isinstance(cached.get("hypotheses"), list) else []
        )
        detail_hypotheses = _merge_hypothesis_rows_by_slug(
            [row for row in detail_hypotheses if isinstance(row, dict)],
            _pending_hypotheses_from_loops(loops),
        )
        detail_logs = cached.get("logs") if isinstance(cached.get("logs"), list) else []
        if not detail_logs:
            detail_logs = _derive_agent_campaign_activity_logs(
                campaign_name,
                job_for_detail,
                rows=detail_hypotheses,
                loops=loops,
            )
        detail = {
            **cached,
            "schema_version": _CAMPAIGN_DETAIL_SCHEMA_VERSION,
            "accepting_verdicts": sorted(_campaign_accepting_verdicts(job_for_detail)),
            "campaign_id": campaign_name,
            "job_id": (job_for_detail or {}).get("job_id") or campaign_name,
            "status": (job_for_detail or {}).get("status") or cached.get("status") or "running",
            "max_loops": max(max_loops, loop_num),
            "loop_summary": {
                "max_loops": max(max_loops, loop_num),
                "current_loop": max(
                    loop_num, int((cached.get("loop_summary") or {}).get("current_loop") or 0)
                ),
                "loop_status": "running",
                "loops_completed": int(
                    (cached.get("loop_summary") or {}).get("loops_completed") or 0
                ),
            },
            "loops": loops,
            "hypotheses": detail_hypotheses,
            "logs": detail_logs,
            "built_at": datetime.datetime.now(datetime.timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%S.%fZ"
            ),
        }
        store.write_autoresearch_detail(campaign_name, detail)
        _invalidate_campaign_detail_cache(campaign_name)
    except (
        Exception
    ) as exc:  # noqa: BLE001 - proposal persistence succeeded; cache can rebuild later.
        logger.debug(
            "campaign_detail_cache_refresh_after_proposals_failed",
            extra={"campaign_name": campaign_name, "loop_num": loop_num, "error": str(exc)},
        )
    logger.info(
        "loop_proposals_written",
        extra={
            "campaign_name": campaign_name,
            "loop_num": loop_num,
            "count": len(merged_proposals),
            "caller_user_id": caller_user_id,
        },
    )
    return {"ok": True, "count": len(merged_proposals)}


# ---------------------------------------------------------------------------
# GET /api/research/campaigns/{campaign_name}/loops/{loop_num}/proposals
# ---------------------------------------------------------------------------


@router.get("/api/research/campaigns/{campaign_name}/loops/{loop_num}/proposals")
async def get_campaign_loop_proposals(
    campaign_name: str,
    loop_num: int,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return proposals for a specific loop of an alpha-mining campaign.

    Requires an authenticated caller (401 on anonymous) who owns the campaign
    (403 otherwise). Auth is checked before the proposals existence lookup so an
    anonymous caller cannot probe whether a campaign exists.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]+", campaign_name):
        raise HTTPException(status_code=404, detail="Not found")

    caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)

    job = _load_autoresearch_job(campaign_name)
    if job is None:
        raise HTTPException(status_code=404, detail="Campaign not found")
    if not _server._ownership_check_read(caller_user_id, job.get("user_id")):
        raise HTTPException(status_code=403, detail="Caller cannot read this campaign")

    try:
        data = _server._get_job_store().get_autoresearch_loop_proposals(campaign_name, loop_num)
    except ValueError:
        data = None
    if data is None:
        raise HTTPException(status_code=404, detail="proposals not found")

    proposals = data.get("proposals", []) if isinstance(data, dict) else []
    if isinstance(proposals, list):
        try:
            compute_metas = _campaign_compute_metas(campaign_name, job)
        except RuntimeError:
            compute_metas = {}
        normalized, changed = _migrate_proposal_alpha_ids(
            [prop for prop in proposals if isinstance(prop, dict)],
            loop_num,
            compute_metas,
        )
        if changed:
            _server._get_job_store().write_autoresearch_loop_proposals(
                campaign_name,
                loop_num,
                normalized,
            )
        proposals = normalized
    return {"loop": loop_num, "proposals": proposals}


# ---------------------------------------------------------------------------
# GET /api/research/campaigns/{campaign_name}/stream
# ---------------------------------------------------------------------------

_CAMPAIGN_STREAM_MAX_SECONDS = 1800  # 30 min hard cap — prevents leaked handles if campaign crashes


@router.get("/api/research/campaigns/{campaign_name}/stream")
async def stream_campaign_progress(
    campaign_name: str,
    seq: int = Query(0, ge=0),
    token: Optional[str] = Query(None),
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> Any:
    """Stream hypothesis verdicts and loop boundaries for an active campaign via SSE.

    Returns ``text/event-stream`` via EventSourceResponse. Each event carries a
    JSON-encoded RIVUS_EVENT record stored in DynamoDB by the autoresearch worker.
    A synthetic ``{"event": "done"}`` event is emitted once the campaign is no
    longer running and all stored events have been replayed.

    Each data event includes an SSE ``id:`` field set to the sequential event
    index (1-based), so clients can pass ``?seq=N`` on reconnect to resume
    without replaying already-seen events.

    Auth: ``?token=<jwt>`` query param OR ``X-Rivus-Token`` header. 401 if neither.
    Reconnect: ``?seq=N`` to resume from a known event index.
    """
    from sse_starlette.sse import EventSourceResponse

    from rivus.auth import extract_rivus_user

    effective_token = token or x_rivus_token
    caller_user_id = extract_rivus_user(effective_token) if effective_token else None
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Missing or invalid token")

    # Reject names that aren't simple slugs to prevent path traversal.
    if not re.fullmatch(r"[A-Za-z0-9_-]+", campaign_name):
        raise HTTPException(status_code=404, detail="Campaign not found")

    # Ownership gate: an authenticated caller may only stream a campaign they
    # own. Mirrors the proposals / hypotheses read endpoints so the SSE surface
    # isn't a cross-tenant bypass.
    job = _load_autoresearch_job(campaign_name)
    if job is None:
        raise HTTPException(status_code=404, detail="Campaign not found")
    if not _server._ownership_check_read(caller_user_id, job.get("user_id")):
        raise HTTPException(status_code=403, detail="Caller cannot read this campaign")

    async def event_generator():
        stream_start = time.monotonic()
        last_event_ts = stream_start
        current_seq = seq
        job_store = _server._get_job_store()
        while True:
            now = time.monotonic()
            if now - stream_start >= _CAMPAIGN_STREAM_MAX_SECONDS:
                yield {"data": json.dumps({"event": "done"})}
                return
            try:
                new_events = job_store.get_autoresearch_events(campaign_name, since_seq=current_seq)
            except ValueError:
                new_events = []
            except Exception:  # noqa: BLE001 — transient DynamoDB errors are retried
                await asyncio.sleep(1.0)
                continue
            if new_events:
                for ev in new_events:
                    current_seq += 1
                    yield {"data": json.dumps(ev), "id": str(current_seq)}
                last_event_ts = time.monotonic()
            else:
                if not _server._campaign_is_running(campaign_name):
                    yield {"data": json.dumps({"event": "done"})}
                    return
                if time.monotonic() - last_event_ts >= 15.0:
                    yield {"data": json.dumps({"event": "ping"})}
                    last_event_ts = time.monotonic()
                await asyncio.sleep(1.0)

    return EventSourceResponse(event_generator())


# ---------------------------------------------------------------------------
# Historical launch-lock marker rows (read-side only)
# ---------------------------------------------------------------------------
#
# Multiple concurrent campaigns per (user, kind, worldview) are permitted by
# design — there is no cap and nothing acquires a launch lock anymore. This
# helper survives only to filter out ``launch_lock=True`` marker rows written
# by the now-removed lock-acquisition code before it shipped; those rows are
# never cleaned up (no TTL job), so listing/hydration must keep skipping them
# indefinitely to avoid rendering them as phantom campaigns.


def _is_campaign_launch_lock(record: dict[str, Any]) -> bool:
    """Return True for a historical launch-lock marker row (never a real campaign)."""
    return bool(isinstance(record, dict) and record.get(_CAMPAIGN_LAUNCH_LOCK_FLAG))


# ---------------------------------------------------------------------------
# POST /api/research/autoresearch
# ---------------------------------------------------------------------------


@router.post("/api/research/autoresearch")
async def launch_autoresearch(
    req: AutoresearchRequest,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Launch an alpha-mining campaign with an explicitly selected runner."""
    import datetime

    started_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    campaign_id = _server._make_research_campaign_id(req.alpha_family or "", started_at)
    job_id = campaign_id
    caller_user_id = _server._resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if not caller_user_id or caller_user_id in _RESERVED_USER_IDS:
        raise HTTPException(status_code=401, detail="Authentication required for alpha mining")
    if not caller_user_id:
        raise HTTPException(status_code=401, detail="Authorization required")
    # Synthesise a default description when the caller (e.g. the chat MCP
    # relay) didn't provide one. Keeps downstream metadata + log displays
    # human-readable without forcing minimal callers to invent boilerplate.
    description = (
        req.description
        if req.description is not None
        else (
            f"Chat-initiated alpha research for {req.alpha_family}"
            if req.alpha_family
            else "Chat-initiated general alpha research"
        )
    )

    # Store only the relative suffix — never a host-local absolute path.
    # Each service that needs the filesystem path calls alpha_mining_session_dir(job_id)
    # against its own RIVUS_DATA_ROOT at runtime.
    alpha_session_dir: Optional[str] = f"alpha-mining/{job_id}"

    # Resolve IS/OOS dates: explicit request fields first, then the selected worldview.
    is_start = req.is_start
    is_end = req.is_end
    oos_start = req.oos_start
    oos_end = req.oos_end
    if not (req.worldview_id and str(req.worldview_id).strip()):
        raise HTTPException(
            status_code=400,
            detail="worldview_id is required for alpha mining (instruments and IS/OOS come from the worldview)",
        )

    wv_detail = _server._load_worldview_detail(req.worldview_id, user_id=caller_user_id)
    if wv_detail is None:
        # ADR-099 Rule 2(a): the worldview is the research contract, so a
        # campaign cannot launch against one that does not resolve. The former
        # contract-free bar_frequency="1h" default let an unresolvable
        # worldview_id mine an unvalidated window.
        raise HTTPException(
            status_code=400,
            detail=(
                f"worldview_id={req.worldview_id!r} not found; alpha mining resolves its "
                "universe and its IS/OOS window from the worldview record"
            ),
        )
    try:
        bar_frequency = _server._worldview_bar_frequency(wv_detail)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Resolved unconditionally, not only to fill blanks: a caller supplying all
    # four dates must still be checked against the declaration, and a malformed
    # declaration must surface here rather than silently at first use.
    try:
        declared = resolve_research_period(wv_detail)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not is_start and not is_end and declared.is_start and declared.is_end:
        is_start, is_end = declared.is_start.isoformat(), declared.is_end.isoformat()
    if not oos_start and not oos_end and declared.oos_start and declared.oos_end:
        oos_start, oos_end = declared.oos_start.isoformat(), declared.oos_end.isoformat()

    # ADR-099 Rule 1 makes OOS phase-scoped-optional at THIS boundary, but the
    # agent worker's prompt builder (rivus/agent/campaign.py::
    # _build_alpha_research_prompt) still hard-requires all four dates and
    # would fail the campaign asynchronously at the prompt_build stage if this
    # route accepted an IS-only launch — a confusing regression versus today's
    # immediate 400. OOS stays required here until that follow-up
    # (relaxing the agent contract in the same change) lands; see spec.md.
    # Both windows still go through the one shared validator
    # (rivus/research_period_request.py) — no per-route date comparison lives
    # here, so this PR still gets full containment checking on both pairs.
    for requested_window in (
        RequestedResearchWindow(
            launch=ResearchLaunch.ALPHA_MINING,
            phase=ResearchPhase.IS,
            start=is_start,
            end=is_end,
            required=True,
        ),
        RequestedResearchWindow(
            launch=ResearchLaunch.ALPHA_MINING,
            phase=ResearchPhase.OOS,
            start=oos_start,
            end=oos_end,
            required=True,
        ),
    ):
        try:
            validate_requested_research_window(declared, requested_window)
        except ResearchWindowRequestError as exc:
            raise HTTPException(status_code=400, detail=exc.detail) from exc

    # ADR-099 Rule 2(b) — contract-vs-reality preflight. The window is legal
    # (checked above); this asks whether the stores backing the worldview can
    # actually serve it. Reject the campaign at submission with the FULL set of
    # blocking violations rather than surfacing them one at a time inside the
    # mining loop. Reuses the worldview detail already resolved above. bar_root is
    # omitted: bars are prewarmed per-job downstream, so there is nothing
    # materialized to measure at launch time. Reject only on ERROR severity —
    # WARNING findings (e.g. a fee the launcher defaults) are advisory, keeping the
    # gate no stricter than the launcher it guards.
    from rivus.worldview_contract import validate_worldview_contract

    contract_report = validate_worldview_contract(wv_detail)
    if contract_report.has_errors:
        raise HTTPException(status_code=422, detail=contract_report.render(errors_only=True))

    from rivus.research_worldview import resolve_universe_for_job
    from rivus_core.catalog.universe_asof import MissingListingDateError

    # The worldview owns the universe — the contract AutoresearchRequest already
    # documents ("Alpha mining with a worldview resolves its universe from that
    # worldview, not from a request override"). Passing a request-supplied
    # universe as an override made this call a DIFFERENT call from the one
    # ``rivus.mcp.tools_research._resolve_dispatch_universe`` makes on every
    # dispatch, which re-resolves with no override and then compares by strict set
    # equality against the universe stored here. Two spellings of "resolve this
    # campaign's universe" is the drift this campaign cannot survive: any divergence
    # rejects every dispatch for the campaign's whole life. There is now one
    # spelling: ``None``. ``AutoresearchRequest`` has no ``universe`` field at all
    # (removed rather than left inert) — ``worldview_id`` is unconditionally
    # required above, and ``resolve_universe_for_job`` honors an explicit universe
    # ONLY when no worldview is supplied — so there was no no-worldview branch to
    # preserve here. A caller that still sends a ``universe`` key gets it silently
    # dropped by ``model_config = ConfigDict(extra="ignore")``, not a 422; see
    # test_launch_with_universe_field_is_silently_ignored.
    try:
        resolved_universe = resolve_universe_for_job(
            req.worldview_id,
            None,
            user_id=caller_user_id,
            is_start=is_start,
        )
    except (ValueError, MissingListingDateError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    raw_prediction_universes = (wv_detail or {}).get("prediction_universes") or []
    if not isinstance(raw_prediction_universes, list) or not all(
        isinstance(f, dict) for f in raw_prediction_universes
    ):
        raise HTTPException(
            status_code=400,
            detail="worldview prediction_universes must be a JSON array of filter dicts",
        )
    resolved_prediction_universes = [dict(f) for f in raw_prediction_universes]

    if str(req.mode) == CampaignMode.ML.value:
        launch_metadata: dict[str, Any] = {
            "launch_mode": req.launch_mode,
            "launch_ready": True,
            "launch_preflight_status": "skipped",
            "launch_preflight_source": "non_alpha_mode",
        }
    else:
        launch_preflight = evaluate_alpha_launch_preflight(
            description=description,
            alpha_family=req.alpha_family,
            launch_mode=req.launch_mode,
            template_id=req.template_id,
            launch_spec=req.launch_spec,
        )
        if not launch_preflight.launch_ready:
            return launch_preflight.response_payload()
        launch_metadata = launch_preflight.metadata()

    runner = str(req.runner or "").strip()
    if str(req.mode) == CampaignMode.ALPHA.value:
        if runner != _server.CAMPAIGN_RUNNER_CLOUD_AGENT_WORKER:
            raise HTTPException(
                status_code=400,
                detail="runner is required for alpha mining and must be 'cloud_agent_worker'",
            )
    elif not runner:
        runner = _server.CAMPAIGN_RUNNER_CLOUD_AGENT_WORKER

    metric_execution_spec: Optional[dict[str, Any]] = None
    image_ref = ""
    repo_root = Path(__file__).resolve().parents[2]
    image_ref = _maybe_publish_campaign_image(
        repo_root,
        job_id,
        req.image_ref or os.environ.get("RIVUS_DEFAULT_METRIC_IMAGE", ""),
    )
    metric_execution_spec = _build_metric_execution_spec(
        req,
        job_id,
        alpha_session_dir,
        image_ref,
    )
    agent_url = _server._get_agent_worker_url()
    if runner == _server.CAMPAIGN_RUNNER_CLOUD_AGENT_WORKER and not agent_url:
        raise HTTPException(
            status_code=503,
            detail="runner='cloud_agent_worker' requires AGENT_WORKER_URL to be configured",
        )
    lifecycle_owner = _server.LIFECYCLE_OWNER_AGENT_WORKER
    initial_status = _server.AUTORESEARCH_STATUS_RUNNING

    _job_store = _server._get_job_store()
    reservation = _server._reserve_resource_job(
        caller_user_id,
        _server.JobKind.AUTORESEARCH,
        operation_id=job_id,
    )

    _server._autoresearch_jobs[job_id] = {
        "job_id": job_id,
        "campaign_id": campaign_id,
        _server.AUTORESEARCH_KIND_FIELD: _server.AutoresearchKind.alpha_mining.value,
        _server.LIFECYCLE_OWNER_FIELD: lifecycle_owner,
        "description": description,
        "alpha_family": req.alpha_family,
        "family": req.alpha_family,
        "universe": resolved_universe,
        "prediction_universes": resolved_prediction_universes,
        "max_loops": req.max_loops,
        "target_accepted_count": req.target_accepted_count,
        "worldview_id": req.worldview_id,
        "status": initial_status,
        "source": "chat",
        "logs": [],
        "started_at": started_at,
        "finished_at": None,
        "user_id": caller_user_id,
        "session_dir": alpha_session_dir,
        "is_start": is_start,
        "is_end": is_end,
        "oos_start": oos_start,
        "oos_end": oos_end,
        "bar_frequency": bar_frequency,
        "image_ref": image_ref,
        "metric_execution_spec": metric_execution_spec,
        "launch_mode": launch_metadata["launch_mode"],
        "launch_spec": launch_metadata.get("launch_spec"),
        "launch_preflight": launch_metadata,
        "runner": runner,
        "mode": req.mode,
        "auto_continue": req.auto_continue,
        "max_chain_length": req.max_chain_length,
        "predecessor_id": req.predecessor_id,
        "successor_id": None,
        "chain_depth": req.chain_depth,
        **_server._resource_job_reservation_fields(reservation),
    }

    # Persist to the autoresearch-jobs namespace so the selected runner can
    # read the campaign dispatch meta (worldview / family / IS-OOS periods /
    # session_dir / max_loops) and so /api/jobs + resume survive a restart.
    # `campaign_id` is a deterministic hash of (alpha_family, started_at) —
    # now that concurrent alpha launches for the same worldview are allowed
    # (no more serializing launch lock), two launches with the same family at
    # the same microsecond could compute the same id. Use the CAS create so a
    # collision fails loud (caller retries and gets a fresh started_at)
    # instead of silently overwriting the first campaign's row. If the write
    # fails for any reason, drop the phantom in-memory entry.
    try:
        created = _job_store.create_autoresearch_job_if_absent(
            job_id,
            {
                "job_id": job_id,
                "job_type": "autoresearch",
                "status": initial_status,
                "user_id": caller_user_id,
                "pid": None,
                "created_at": started_at,
                "campaign_id": campaign_id,
                _server.AUTORESEARCH_KIND_FIELD: _server.AutoresearchKind.alpha_mining.value,
                _server.LIFECYCLE_OWNER_FIELD: lifecycle_owner,
                "alpha_family": req.alpha_family,
                "max_loops": req.max_loops,
                "target_accepted_count": req.target_accepted_count,
                # Restart-survival fields (AGT-013): replay-critical state used by
                # _restore_autoresearch_jobs_from_disk + resume endpoint.
                "session_dir": alpha_session_dir,
                "worldview_id": req.worldview_id,
                "description": description,
                "universe": resolved_universe,
                "prediction_universes": resolved_prediction_universes,
                "started_at": started_at,
                "is_start": is_start,
                "is_end": is_end,
                "oos_start": oos_start,
                "oos_end": oos_end,
                "bar_frequency": bar_frequency,
                "image_ref": image_ref,
                "metric_execution_spec": metric_execution_spec,
                "launch_mode": launch_metadata["launch_mode"],
                "launch_spec": launch_metadata.get("launch_spec"),
                "launch_preflight": launch_metadata,
                "runner": runner,
                "mode": req.mode,
                # Campaign chaining fields (director meta-loop)
                "auto_continue": req.auto_continue,
                "max_chain_length": req.max_chain_length,
                "predecessor_id": req.predecessor_id,
                "chain_depth": req.chain_depth,
                # Liveness signals for the startup interruption sweep (heartbeat-based
                # predicate for pid-less campaign jobs — see rivus/job_store.py).
                "launch_id": os.environ.get("RIVUS_LAUNCH_ID", ""),
                "last_heartbeat": started_at,
                **_server._resource_job_reservation_fields(reservation),
            },
        )
        if not created:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"campaign_id {job_id!r} already exists (alpha_family/started_at "
                    "hash collision) — retry the launch"
                ),
            )
    except Exception:
        _server._release_resource_job_from_meta(_server._autoresearch_jobs.get(job_id))
        _server._autoresearch_jobs.pop(job_id, None)
        raise

    if runner == _server.CAMPAIGN_RUNNER_CLOUD_AGENT_WORKER:
        try:
            _server._dispatch_campaign_to_agent(
                agent_url,
                job_id,
                _server._autoresearch_jobs[job_id],
            )
        except HTTPException as exc:
            finished_at = datetime.datetime.now(datetime.timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%S.%fZ"
            )
            failure_update = {
                "status": "failed",
                "error": f"agent dispatch failed: {exc.detail}",
                "finished_at": finished_at,
            }
            _server._autoresearch_jobs[job_id].update(failure_update)
            _server._autoresearch_persist(job_id, failure_update)
            raise

    return {
        "job_id": job_id,
        "campaign_id": campaign_id,
        "status": initial_status,
        "image_ref": image_ref,
        "metric_execution_spec": metric_execution_spec,
        "launch_mode": launch_metadata["launch_mode"],
        "runner": runner,
    }


# ---------------------------------------------------------------------------
# ML Research Campaign — /api/research/ml-campaign
# ---------------------------------------------------------------------------


def _ml_campaign_loop_limit(meta: dict[str, Any]) -> int:
    """Return the highest loop worth inspecting for persisted ML proposals."""
    candidates = [
        meta.get("current_loop"),
        meta.get("target_loops"),
        meta.get("max_loops"),
        meta.get("experiments_launched"),
    ]
    parsed = []
    for value in candidates:
        try:
            parsed.append(int(value))
        except (TypeError, ValueError):
            continue
    return max(parsed) if parsed else 0


def _ml_campaign_proposals_payload_proposals(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        proposals = payload.get("proposals")
    else:
        proposals = payload
    if not isinstance(proposals, list):
        return []
    return [proposal for proposal in proposals if isinstance(proposal, dict)]


def _ml_campaign_proposal_history_rows(
    campaign_id: str, meta: dict[str, Any]
) -> list[dict[str, Any]]:
    """Build UI-ready experiment rows from durable ML campaign loop proposals."""
    rows: list[dict[str, Any]] = []
    store = _server._get_job_store()
    for loop_num in range(1, _ml_campaign_loop_limit(meta) + 1):
        payload = store.get_autoresearch_loop_proposals(campaign_id, loop_num)
        proposals = _ml_campaign_proposals_payload_proposals(payload)
        for index, proposal in enumerate(proposals, start=1):
            if str(proposal.get("experiment_type") or "") != "ml_campaign":
                continue
            job_id = str(proposal.get("job_id") or "").strip()
            row_id = job_id or f"{campaign_id}-loop-{loop_num}-proposal-{index}"
            metrics = proposal.get("metrics") if isinstance(proposal.get("metrics"), dict) else {}
            row = {
                "id": row_id,
                "job_id": job_id,
                "campaign_id": campaign_id,
                "worldview_id": meta.get("worldview_id"),
                "loop_num": loop_num,
                "created_at": proposal.get("submitted_at") or meta.get("started_at"),
                "status": proposal.get("status") or ("PENDING" if job_id else "PROPOSED"),
                "verdict": proposal.get("verdict") or ("PENDING" if job_id else "PROPOSED"),
                "hypothesis": proposal.get("hypothesis") or proposal.get("title") or row_id,
                "experiment_type": "ml_campaign",
                "experiment": {
                    "delta": (
                        proposal.get("delta") if isinstance(proposal.get("delta"), dict) else {}
                    ),
                    "feature_source": proposal.get("feature_source"),
                    "label_type": proposal.get("label_type"),
                },
                "metrics": metrics,
                "notes": proposal.get("notes") or "",
                "source": "loop_proposals",
            }
            rows.append(row)
    return rows


def _attach_ml_campaign_experiment_history(
    campaign_id: str, meta: dict[str, Any]
) -> dict[str, Any]:
    row = dict(meta)
    row["campaign_id"] = campaign_id
    row["job_id"] = campaign_id
    row["experiment_history"] = _ml_campaign_proposal_history_rows(campaign_id, meta)
    return row


@router.post("/api/research/strategy-campaign")
async def launch_strategy_campaign(
    payload: dict[str, Any],
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Launch an autonomous strategy-development campaign on the agent worker (ADR-031 §8.3).

    Persists initial campaign meta to the autoresearch namespace (distinguished by
    ``campaign_type="strategy_research"``, ``mode="strategy"``) and dispatches to
    the agent worker, which drives the dag_strategy build pipeline. The full
    StrategySpec is forwarded verbatim as ``launch_spec``; dag_strategy validates
    it through the Pydantic boundary.
    """
    caller_user_id = _server._resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if not caller_user_id or caller_user_id in _RESERVED_USER_IDS:
        raise HTTPException(status_code=401, detail="Authentication required for strategy research")

    worldview_id = str(payload.get("worldview_id") or "").strip()
    if not worldview_id:
        raise HTTPException(
            status_code=400, detail="worldview_id is required for strategy research"
        )

    wv_detail = _server._load_worldview_detail(worldview_id, user_id=caller_user_id)
    if not wv_detail:
        raise HTTPException(status_code=404, detail=f"Worldview {worldview_id!r} not found")

    launch_spec = payload.get("launch_spec")
    if not isinstance(launch_spec, dict) or not launch_spec:
        raise HTTPException(
            status_code=400,
            detail="launch_spec (the StrategySpec) is required for strategy research",
        )

    # A strategy campaign has a bounded IS amend loop; validate the requested
    # budget with an explicit range check (fail-loud 400, never an unhandled 500)
    # and a sane upper bound consistent with the DAG's bounded-amend design —
    # mirrors launch_ml_campaign's target_loops validation.
    try:
        max_loops = int(payload.get("max_loops") or 3)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="max_loops must be an integer")
    if not (1 <= max_loops <= 10):
        raise HTTPException(status_code=400, detail="max_loops must be between 1 and 10")

    _job_store = _server._get_job_store()

    started_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    campaign_id = str(uuid.uuid4())
    objective = str(payload.get("objective") or launch_spec.get("objective") or "").strip()
    description = objective or f"Strategy development campaign for {worldview_id}"

    campaign_meta = {
        "job_id": campaign_id,
        "campaign_id": campaign_id,
        "job_type": "autoresearch",
        _server.CAMPAIGN_TYPE_FIELD: _server.STRATEGY_RESEARCH_CAMPAIGN_TYPE,
        _server.LIFECYCLE_OWNER_FIELD: _server.LIFECYCLE_OWNER_AGENT_WORKER,
        "status": "running",
        "user_id": caller_user_id,
        "owner_user_id": caller_user_id,
        "worldview_id": worldview_id,
        "description": description,
        "mode": CampaignMode.STRATEGY.value,
        "launch_spec": launch_spec,
        "max_loops": max_loops,
        # Strategy campaigns are bounded by max_loops, not an accepted-alpha
        # target, but target_accepted_count is a required field on the shared
        # CampaignRequest built during agent-worker dispatch. Set it explicitly to
        # 1 (strategy ignores the value) so dispatch never silently defaults it.
        "target_accepted_count": 1,
        "current_loop": 0,
        "strategy_id": None,
        "pid": None,
        "created_at": started_at,
        "started_at": started_at,
        "last_heartbeat": started_at,
        "finished_at": None,
        "error": None,
    }
    # Verify the agent worker is configured BEFORE persisting the running record.
    agent_url = _server._get_agent_worker_url()
    if not agent_url:
        raise HTTPException(
            status_code=503,
            detail="AGENT_WORKER_URL not configured — strategy research requires the agent worker",
        )
    _server._require_internal_worker_auth_configured()

    _job_store.create_autoresearch_job(campaign_id, campaign_meta)

    try:
        _server._dispatch_campaign_to_agent(agent_url, campaign_id, campaign_meta)
    except HTTPException as exc:
        _job_store.update_autoresearch_meta(
            campaign_id,
            {
                "status": "failed",
                "error": f"agent dispatch failed: {exc.detail}",
                "finished_at": datetime.datetime.now(datetime.timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%S.%fZ"
                ),
            },
        )
        raise

    return {"campaign_id": campaign_id, "status": "running"}


@router.post("/api/research/ml-campaign")
async def launch_ml_campaign(
    payload: dict[str, Any],
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Launch an autonomous ML research campaign on the agent worker.

    Persists initial campaign meta to the autoresearch namespace (distinguished
    by ``campaign_type="ml_research"``) and dispatches to the agent worker.
    """

    caller_user_id = _server._resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if not caller_user_id or caller_user_id in _RESERVED_USER_IDS:
        raise HTTPException(status_code=401, detail="Authentication required for ML research")

    worldview_id = str(payload.get("worldview_id") or "").strip()
    if not worldview_id:
        raise HTTPException(status_code=400, detail="worldview_id is required for ML research")

    wv_detail = _server._load_worldview_detail(worldview_id, user_id=caller_user_id)
    if not wv_detail:
        raise HTTPException(status_code=404, detail=f"Worldview {worldview_id!r} not found")

    try:
        target_loops = int(payload.get("target_loops") or 5)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="target_loops must be an integer")
    if not (1 <= target_loops <= 100):
        raise HTTPException(status_code=400, detail="target_loops must be between 1 and 100")
    # None/omitted means UNBOUNDED (matching /api/ml/train's max_days=None), not
    # a silent 30-day default. The usable ceiling is frequency-derived inside
    # _validate_ml_campaign_loop1_window — there is no literal bound here.
    raw_max_days = payload.get("max_days_per_experiment")
    max_days: int | None
    if raw_max_days is None:
        max_days = None
    else:
        try:
            max_days = int(raw_max_days)
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=400, detail="max_days_per_experiment must be an integer"
            )
        if max_days < 1:
            raise HTTPException(status_code=400, detail="max_days_per_experiment must be >= 1")
    # Pure date arithmetic -- stays inline.
    _validate_ml_campaign_loop1_window(worldview_id, wv_detail, max_days)
    # Offloaded: this validator issues BOTH of the O(universe) catalog passes
    # this change exists to get off the event loop --
    # `_resolve_worldview_bar_fetch_instruments` (one DynamoDB query per
    # instrument) and `_ml_feature_store_coverage_diagnostics` (a sequential
    # AlphaStore.load + FeatureStore.load per instrument). Running that inline
    # blocks the loop of a single-task service for the whole universe.
    #
    # Only the CALL SITE needs offloading; the validator stays a plain
    # synchronous function, so this is the same one-line shape used at the two
    # `launch_ml_train` sites and at line 4529 above.
    await _server.run_blocking(
        _validate_ml_campaign_feature_store_not_blocked, worldview_id, wv_detail, max_days
    )

    _job_store = _server._get_job_store()

    started_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    campaign_id = str(uuid.uuid4())
    description = (
        str(payload.get("description"))
        if payload.get("description")
        else f"ML research campaign for {worldview_id}"
    )

    campaign_meta = {
        "job_id": campaign_id,
        "campaign_id": campaign_id,
        "job_type": "autoresearch",
        _server.CAMPAIGN_TYPE_FIELD: _server.ML_RESEARCH_CAMPAIGN_TYPE,
        _server.LIFECYCLE_OWNER_FIELD: _server.LIFECYCLE_OWNER_AGENT_WORKER,
        "status": "running",
        "user_id": caller_user_id,
        "owner_user_id": caller_user_id,
        "worldview_id": worldview_id,
        "description": description,
        "mode": CampaignMode.ML.value,
        "max_loops": target_loops,
        # ML campaigns are bounded by target_loops, not an accepted-alpha target,
        # but target_accepted_count is a required field on the shared
        # CampaignRequest that the agent-worker dispatch builds. Set it explicitly
        # to 1 here (ML ignores the value) so dispatch has an explicit source and
        # never silently defaults it.
        "target_accepted_count": 1,
        "target_loops": target_loops,
        "max_days_per_experiment": max_days,
        "current_loop": 0,
        "experiments_launched": 0,
        "experiments_completed": 0,
        "winner_job_id": None,
        "winner_verdict": None,
        "full_train_job_id": None,
        "strategy_id": None,
        "pid": None,
        "created_at": started_at,
        "started_at": started_at,
        "last_heartbeat": started_at,
        "finished_at": None,
        "error": None,
    }
    # Verify the agent worker is configured BEFORE persisting the running record.
    agent_url = _server._get_agent_worker_url()
    if not agent_url:
        raise HTTPException(
            status_code=503,
            detail="AGENT_WORKER_URL not configured — ML research requires the agent worker",
        )
    _server._get_compute_worker_url()
    _server._require_internal_worker_auth_configured()

    _job_store.create_autoresearch_job(campaign_id, campaign_meta)

    # If dispatch fails, mark the persisted record failed for its own sake
    # (it should not appear to callers as a healthy running campaign).
    try:
        _server._dispatch_campaign_to_agent(agent_url, campaign_id, campaign_meta)
    except HTTPException as exc:
        _job_store.update_autoresearch_meta(
            campaign_id,
            {
                "status": "failed",
                "error": f"agent dispatch failed: {exc.detail}",
                "finished_at": datetime.datetime.now(datetime.timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%S.%fZ"
                ),
            },
        )
        raise

    return {"campaign_id": campaign_id, "status": "running"}


@router.get("/api/research/ml-campaign/{campaign_id}")
async def get_ml_campaign(
    campaign_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return the persisted state of an ML research campaign."""
    caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)
    meta = _server._get_job_store().get_autoresearch_meta(campaign_id)
    if not meta or meta.get(_server.CAMPAIGN_TYPE_FIELD) != _server.ML_RESEARCH_CAMPAIGN_TYPE:
        raise HTTPException(status_code=404, detail="ML campaign not found")
    if not _server._ownership_check_read(caller_user_id, meta.get("user_id")):
        raise HTTPException(status_code=403, detail="Caller cannot read this ML campaign")
    return _attach_ml_campaign_experiment_history(campaign_id, meta)


@router.get("/api/research/ml-campaigns")
async def list_ml_campaigns(
    worldview_id: Optional[str] = Query(None, alias="worldview_id", pattern=r"^[A-Za-z0-9_-]+$"),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return persisted ML research campaigns visible to the caller."""
    caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)
    rows: list[dict[str, Any]] = []
    for campaign_id, meta in _server._get_job_store().list_autoresearch_jobs():
        if (
            not isinstance(meta, dict)
            or meta.get(_server.CAMPAIGN_TYPE_FIELD) != _server.ML_RESEARCH_CAMPAIGN_TYPE
        ):
            continue
        campaign_id_str = str(campaign_id).strip()
        if not campaign_id_str:
            continue
        if worldview_id and meta.get("worldview_id") != worldview_id:
            continue
        if not _server._ownership_check_read(caller_user_id, meta.get("user_id")):
            continue
        row = _attach_ml_campaign_experiment_history(campaign_id_str, meta)
        rows.append(row)
    rows.sort(key=lambda row: str(row.get("started_at") or ""), reverse=True)
    return {"campaigns": rows}


@router.delete("/api/research/ml-campaign/{campaign_id}")
async def terminate_ml_campaign(
    campaign_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Terminate (not delete) a running ML research campaign.

    Cancels the agent-worker task and marks the campaign terminated. The
    persisted record is preserved (termination is distinct from deletion).
    """
    caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)
    meta = _server._get_job_store().get_autoresearch_meta(campaign_id)
    if not meta or meta.get(_server.CAMPAIGN_TYPE_FIELD) != _server.ML_RESEARCH_CAMPAIGN_TYPE:
        raise HTTPException(status_code=404, detail="ML campaign not found")
    if not _server._ownership_check_read(caller_user_id, meta.get("user_id")):
        raise HTTPException(status_code=403, detail="Caller cannot terminate this ML campaign")

    agent_url = _server._get_agent_worker_url()
    if agent_url:
        _server._terminate_campaign_on_agent(agent_url, campaign_id)

    finished_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    if not _server._is_terminal_status(meta.get("status")):
        _server._get_job_store().update_autoresearch_meta(
            campaign_id, {"status": "terminated", "finished_at": finished_at}
        )
    return {"campaign_id": campaign_id, "status": "terminated"}


@router.post("/api/research/ml-campaign/{campaign_id}/status")
async def update_ml_campaign_status(
    campaign_id: str,
    payload: dict[str, Any],
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Internal agent-worker callback to persist ML campaign progress/state."""
    if not _is_valid_internal_service_token(_caller_rivus_token):
        raise HTTPException(status_code=403, detail="Internal service token required")

    meta = _server._get_job_store().get_autoresearch_meta(campaign_id)
    if not meta or meta.get(_server.CAMPAIGN_TYPE_FIELD) != _server.ML_RESEARCH_CAMPAIGN_TYPE:
        raise HTTPException(status_code=404, detail="ML campaign not found")
    if _server._is_terminal_status(meta.get("status")):
        return {"ok": True, "campaign_id": campaign_id, "status": meta.get("status")}

    allowed_fields = {
        "status",
        "current_loop",
        "experiments_launched",
        "experiments_completed",
        "winner_job_id",
        "winner_verdict",
        "full_train_job_id",
        "strategy_id",
        "started_at",
        "finished_at",
        "error",
    }
    updates = {k: v for k, v in payload.items() if k in allowed_fields}
    _server._get_job_store().update_autoresearch_meta(campaign_id, updates)
    return {
        "ok": True,
        "campaign_id": campaign_id,
        "status": updates.get("status", meta.get("status")),
    }


# ---------------------------------------------------------------------------
# GET /api/research/autoresearch/{job_id}
# ---------------------------------------------------------------------------


async def _reconcile_batch_status(job: dict, job_id: str) -> None:
    """Best-effort: poll compute worker and flip status to terminal if Batch finished.

    Reads the compute worker's ``/jobs/{job_id}`` endpoint and maps
    ``completed``/``failed`` (BatchRegistry vocabulary) to the autoresearch
    status vocabulary via ``_BATCH_TO_AUTORESEARCH_STATUS``.  No-ops silently
    on any failure — the endpoint must return 200 with cached state regardless.

    Agent-worker-owned campaigns (alpha mining AND ML research) run as
    agent-relay tasks, not as compute-worker Batch jobs. The compute worker has
    no record of them, so querying it always returns 404 — which this function
    would translate into a bogus "interrupted". They are reconciled by
    ``_reconcile_agent_campaign_liveness`` instead. This is the same typed
    ``lifecycle_owner`` gate the background sweeper uses (server.py:20292).
    """
    if _server._is_agent_worker_autoresearch_job(job):
        return
    try:
        worker_url = _server._get_compute_worker_url()
        async with httpx.AsyncClient() as _wc:
            _wc_resp = await async_internal_service_request(
                _wc.get,
                f"{worker_url}/jobs/{job_id}",
                base_url=worker_url,
                headers=_server._internal_worker_headers(),
                timeout=5.0,
            )
            now_str = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            if _wc_resp.status_code == 200:
                _wc_rec = _wc_resp.json()
                _wc_status = _wc_rec.get("status", "")
                if _wc_status in _BATCH_TO_AUTORESEARCH_STATUS:
                    new_status = _BATCH_TO_AUTORESEARCH_STATUS[_wc_status]
                    finished_at = _wc_rec.get("finished_at") or now_str
                    job["status"] = new_status
                    job["finished_at"] = finished_at
                    _server._autoresearch_persist(
                        job_id, {"status": new_status, "finished_at": finished_at}
                    )
            elif _wc_resp.status_code == 404 and job.get("status") == "running":
                # The worker has no record of this job (no batch mapping) — it is
                # gone. Mark it interrupted so the UI stops re-polling. Guard on
                # "running" so a 404 can never clobber an already-terminal job.
                job["status"] = "interrupted"
                job["finished_at"] = now_str
                _server._autoresearch_persist(
                    job_id, {"status": "interrupted", "finished_at": now_str}
                )
            elif _wc_resp.status_code != 404:
                # 401/403/5xx are NOT "the job is gone" — never let them reach
                # the 404 branch, and never let them look like a clean poll.
                logger.warning(
                    "batch_status_reconcile_worker_rejected",
                    extra={
                        "job_id": job_id,
                        "status_code": _wc_resp.status_code,
                        "worker_url": worker_url,
                    },
                )
    except Exception as exc:  # noqa: BLE001 — best-effort; return cached state on any failure
        logger.debug(
            "batch_status_reconcile_failed",
            extra={"job_id": job_id, "error": str(exc)},
        )


def _agent_campaign_liveness_permits_reconcile(data: dict, job: dict, job_id: str) -> bool:
    """Return True when the worker's typed liveness answer justifies reconciling.

    ADR-171 / ADR-149. Three ways this returns False, all deliberate:

    * ``RUNNING`` — the worker owns a live task; nothing to reconcile.
    * ``NO_LOCAL_EVIDENCE`` with a fresh ``driver_heartbeat_at`` — this worker
      does not own the task, but SOMEONE is still renewing the driver lease, so
      the campaign is alive on another container. "I don't have it" is not
      "nobody has it". Defence in depth on top of the CLAIM_IF_STALE lease: even
      if a dispatch got through here, the claim would refuse it.
    * no ``liveness`` field at all — an old worker build. Fail closed and mutate
      nothing, matching the reaper's existing "cannot confirm, skip the write"
      rule. Never guess from ``status``/``running``.

    ``TERMINAL``, and ``NO_LOCAL_EVIDENCE`` with a stale-or-absent lease, permit
    the caller's existing reconcile/recovery path to run unchanged.
    """
    raw = data.get(CAMPAIGN_LIVENESS_FIELD)
    if not isinstance(raw, str):
        logger.warning(
            "agent_campaign_liveness_untyped_response",
            extra={"job_id": job_id, "agent_status": data.get("status")},
        )
        return False
    liveness = CampaignLiveness(raw)
    if liveness is CampaignLiveness.RUNNING:
        return False
    if liveness is CampaignLiveness.NO_LOCAL_EVIDENCE:
        lease_beat = _parse_iso_timestamp(job.get(DRIVER_HEARTBEAT_AT_FIELD))
        if lease_beat is not None:
            lease_age = (datetime.datetime.now(datetime.timezone.utc) - lease_beat).total_seconds()
            if lease_age < DRIVER_LEASE_TTL_SECONDS:
                logger.info(
                    "agent_campaign_liveness_alive_elsewhere",
                    extra={"job_id": job_id, "lease_age_s": lease_age},
                )
                return False
    return True


async def _reconcile_agent_campaign_liveness(job: dict, job_id: str) -> None:
    """Mark stale agent-owned running campaigns interrupted when the worker lost them.

    Agent campaigns are not compute-worker jobs, so the Batch 404 reconciler
    cannot be used for them. Instead, ask the configured agent worker whether
    it still owns a live campaign task. A short grace period avoids racing a
    just-dispatched campaign before the worker/runner has registered it.
    """
    if job.get("status") != "running" or job.get("finished_at") is not None:
        return
    if not _server._is_agent_worker_autoresearch_job(job):
        return

    last_activity = (
        _parse_iso_timestamp(job.get("last_heartbeat"))
        or _parse_iso_timestamp(job.get("started_at"))
        or _parse_iso_timestamp(job.get("created_at"))
    )
    if last_activity is not None:
        age = (datetime.datetime.now(datetime.timezone.utc) - last_activity).total_seconds()
        if age < _AGENT_CAMPAIGN_LIVENESS_GRACE_S:
            return

    agent_url = _server._get_agent_worker_url()
    if not agent_url:
        return
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(
                f"{agent_url}/research/campaign/{job_id}",
                headers=_server._agent_worker_auth_headers_if_configured(
                    audience=agent_url,
                ),
            )
        if resp.status_code != 200:
            return
        data = resp.json()
        if not _agent_campaign_liveness_permits_reconcile(data, job, job_id):
            return
        detail_status = ""
        try:
            detail = await asyncio.to_thread(_cached_campaign_detail_read_model, job_id, job)
            if isinstance(detail, dict):
                detail_status = str(detail.get("status") or "")
        except Exception as exc:  # noqa: BLE001 - liveness can still reconcile below.
            logger.debug(
                "agent_campaign_terminal_reconcile_before_liveness_failed",
                extra={"job_id": job_id, "error": str(exc)},
            )
        if _server._is_terminal_status(detail_status):
            job["status"] = detail_status
            if isinstance(detail, dict):
                job["finished_at"] = detail.get("finished_at")
                job["error"] = detail.get("error")
                job["failure_reason"] = detail.get("failure_reason")
            return
        failed_event = _latest_failed_campaign_event(job_id)
        if failed_event:
            now_str = _utc_now_iso()
            live_status = str(data.get("status") or "")
            live_error = str(data.get("error") or "").strip()
            event_error = str(failed_event.get("error") or "").strip()
            if live_status == CampaignTerminalStatus.FAILED.value and live_error:
                reason = live_error
                reason_source = "live_task_error"
            elif event_error:
                reason = event_error
                reason_source = "durable_failed_event"
            elif live_status == _AGENT_CAMPAIGN_LIVE_STATUS_NOT_FOUND:
                reason = _AGENT_CAMPAIGN_WORKER_LOST_TASK_REASON
                reason_source = "worker_lost_task"
            else:
                reason = "campaign failed"
                reason_source = "generic_fallback"
            job["status"] = "failed"
            job["finished_at"] = now_str
            job["error"] = reason
            job["failure_reason"] = reason
            job[_STATUS_DETAIL_FIELD] = reason
            _server._autoresearch_persist(
                job_id,
                {
                    "status": "failed",
                    "finished_at": now_str,
                    "error": reason,
                    "failure_reason": reason,
                    _STATUS_DETAIL_FIELD: reason,
                },
            )
            _invalidate_campaign_detail_cache(job_id)
            logger.warning(
                "agent_campaign_liveness_reconciled_failed_event",
                extra={
                    "job_id": job_id,
                    "agent_status": data.get("status"),
                    "reason_source": reason_source,
                },
            )
            return
        if _attempt_agent_campaign_auto_recovery(job, job_id, agent_url):
            logger.warning(
                "agent_campaign_liveness_auto_recovered",
                extra={"job_id": job_id, "agent_status": data.get("status")},
            )
            return
        logger.warning(
            "agent_campaign_liveness_auto_recovery_pending",
            extra={"job_id": job_id, "agent_status": data.get("status")},
        )
        return
    except Exception as exc:  # noqa: BLE001 - status reads are best-effort
        logger.debug(
            "agent_campaign_liveness_reconcile_failed",
            extra={"job_id": job_id, "error": str(exc)},
        )


def _attempt_agent_campaign_auto_recovery(job: dict, job_id: str, agent_url: str) -> bool:
    """Re-dispatch a durable running campaign after the worker lost local task state.

    ADR-171 invariant — **this function must never write ``driver_heartbeat_at``
    or ``driver_session_epoch``.** It refreshes ``last_heartbeat`` before
    dispatching (without it the just-resumed job is instantly re-reaped), and
    that field is deliberately NOT what the driver lease reads: writing the lease
    clock here would gate out the very recovery being performed. The new epoch is
    claimed by the redispatched worker invocation itself, which is what makes
    "claim only after the redispatch it authorizes succeeds" structural rather
    than a sequencing convention — a dispatch that raises below leaves the lease
    exactly as it found it, so a later sweep can still claim it.
    """
    now_str = _utc_now_iso()
    job["status"] = "running"
    job["finished_at"] = None
    job["error"] = None
    job["failure_reason"] = None
    job["last_heartbeat"] = now_str
    _server._autoresearch_persist(
        job_id,
        {
            "status": "running",
            "finished_at": None,
            "error": None,
            "failure_reason": None,
            "last_heartbeat": now_str,
        },
    )
    _invalidate_campaign_detail_cache(job_id)
    try:
        _server._dispatch_campaign_to_agent(agent_url, job_id, job)
    except Exception as exc:  # noqa: BLE001 - temporary worker outages should retry.
        error = str(exc)
        job["last_recovery_error"] = error
        _server._autoresearch_persist(
            job_id,
            {
                "last_heartbeat": now_str,
                "last_recovery_error": error,
            },
        )
        logger.warning(
            "agent_campaign_liveness_auto_recovery_dispatch_failed",
            extra={"job_id": job_id, "error": error},
        )
        return False
    _server._get_job_store().append_autoresearch_event(
        job_id,
        {
            "event": CampaignEventType.RESUMED,
            "status": "running",
            "message": _AGENT_CAMPAIGN_AUTO_RECOVERY_MESSAGE,
            "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        },
    )
    _invalidate_campaign_detail_cache(job_id)
    return True


@router.get("/api/research/autoresearch/{job_id}")
async def get_autoresearch_job(
    job_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return autoresearch job status and last 30 log lines."""
    job = _load_autoresearch_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Autoresearch job not found")
    caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)
    if not _server._ownership_check_read(caller_user_id, job.get("user_id")):
        raise HTTPException(status_code=403, detail="Caller cannot read this autoresearch job")

    if (
        job.get(_server.AUTORESEARCH_KIND_FIELD) == _server.AutoresearchKind.alpha_mining.value
        and job.get("status") == "running"
        and str(job.get("error") or "").strip()
    ):
        # Alpha campaigns are agent-driven jobs, so they skip compute-worker
        # parent-job reconciliation. A restored "running" alpha job with an error is not
        # healthy in-progress work; mark it interrupted so the UI stops showing
        # the live-loop placeholder and offers the normal resume path.
        finished_at = job.get("finished_at") or datetime.datetime.now(
            datetime.timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        job["status"] = "interrupted"
        job["finished_at"] = finished_at
        _server._autoresearch_persist(job_id, {"status": "interrupted", "finished_at": finished_at})

    is_alpha_campaign = (
        job.get(_server.AUTORESEARCH_KIND_FIELD) == _server.AutoresearchKind.alpha_mining.value
    )

    # Reconcile status from AWS Batch when the local subprocess never ran.
    # Agent-mode alpha campaigns are driven outside the compute worker
    # parent-job registry. Querying the compute worker for the campaign id
    # returns 404 and can incorrectly flip a live campaign to "interrupted"
    # before it persists Loop 1 proposals.
    if job.get("status") == "running" and job.get("finished_at") is None:
        await _reconcile_agent_campaign_liveness(job, job_id)
    if not is_alpha_campaign and job.get("status") == "running" and job.get("finished_at") is None:
        await _reconcile_batch_status(job, job_id)

    # Non-alpha autoresearch jobs are dispatched to the compute worker via
    # ``_dispatch_to_worker``; nothing writes to the in-memory ``job["logs"]``
    # list locally, so it stays empty and the UI shows "Waiting for output…".
    # Pull the tail from the compute worker's ``/jobs/{job_id}/logs`` endpoint as
    # a best-effort fallback so Batch jobs surface their CloudWatch output too.
    if is_alpha_campaign:
        cached_detail = await asyncio.to_thread(
            _cached_campaign_detail_read_model,
            job_id,
            job,
        )
        cached_logs = cached_detail.get("logs") if isinstance(cached_detail, dict) else None
        derived_logs = cached_logs if isinstance(cached_logs, list) else []
        if isinstance(cached_detail, dict):
            reconciled_status = str(cached_detail.get("status") or "").lower()
            if reconciled_status in _CAMPAIGN_TERMINAL_STATUSES:
                for field in ("status", "finished_at", "error", "failure_reason"):
                    if field in cached_detail:
                        job[field] = cached_detail.get(field)
                if cached_detail.get("completion_reason"):
                    job["completion_reason"] = cached_detail.get("completion_reason")
        if derived_logs:
            # Agent campaigns can have stale in-memory log tails from
            # an earlier read-model attempt. Prefer the current durable proposal
            # + IC artifact view so the UI cannot stay stuck on
            # REJECT_NO_METRICS after result artifacts become readable.
            local_logs = derived_logs
            job["logs"] = derived_logs
        else:
            local_logs = list(job["logs"])[-30:]
    else:
        local_logs = list(job["logs"])[-30:]

    # Only compute-worker-dispatched autoresearch jobs have a
    # ``/jobs/{campaign_id}`` record. Agent-worker-owned campaigns (alpha AND ML)
    # are dispatched as POST /research/campaign tasks; the compute worker only
    # holds the child training/eval jobs under their own ids, so asking it for
    # the campaign id can only ever 404.
    if not local_logs and not _server._is_agent_worker_autoresearch_job(job):
        try:
            worker_url = _server._get_compute_worker_url()
            async with httpx.AsyncClient() as client:
                log_resp = await async_internal_service_request(
                    client.get,
                    f"{worker_url}/jobs/{job_id}/logs",
                    base_url=worker_url,
                    headers=_server._internal_worker_headers(),
                    params={"tail": 30},
                    timeout=5.0,
                )
                if log_resp.status_code == 200:
                    if log_resp.text:
                        local_logs = [line for line in log_resp.text.splitlines() if line][-30:]
                        # Cache so subsequent UI polls serve from memory instead of
                        # re-fetching CloudWatch on every 15-second tick.
                        job["logs"] = local_logs
                elif log_resp.status_code != 404:
                    # An auth/server rejection is not "no output yet" — say so
                    # rather than letting it read as an empty log tail.
                    logger.warning(
                        "batch_log_fetch_worker_rejected",
                        extra={
                            "job_id": job_id,
                            "status_code": log_resp.status_code,
                            "worker_url": worker_url,
                        },
                    )
        except Exception as exc:  # noqa: BLE001 — best-effort; the status payload must return
            logger.warning(
                "batch_log_fetch_failed",
                extra={"job_id": job_id, "error": str(exc)},
            )

    response_error = job.get("error")
    if is_alpha_campaign and job.get("status") == "complete" and local_logs:
        # Older alpha runs could keep a stale failure string in meta even after
        # a resumed agent run produced durable proposals/compute artifacts and
        # completed cleanly. Do not let that stale field leak back into the UI.
        response_error = None
        if job.get("error") is not None or job.get("failure_reason") is not None:
            job["error"] = None
            job["failure_reason"] = None
            _server._autoresearch_persist(job_id, {"error": None, "failure_reason": None})

    return {
        "job_id": job["job_id"],
        "campaign_id": job.get("campaign_id", job["job_id"]),
        "status": job["status"],
        "error": response_error,
        "logs": local_logs,
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
    }


# ---------------------------------------------------------------------------
# POST /api/research/autoresearch/{job_id}/status
# ---------------------------------------------------------------------------

_AUTORESEARCH_TERMINAL_COMPLETE: Final[str] = "complete"
_AUTORESEARCH_TERMINAL_FAILED: Final[str] = "failed"
_AUTORESEARCH_TERMINAL_STATUSES: Final[frozenset[str]] = frozenset(
    {_AUTORESEARCH_TERMINAL_COMPLETE, _AUTORESEARCH_TERMINAL_FAILED}
)
_STATUS_FIELD: Final[str] = "status"
_STATUS_REASON_FIELD: Final[str] = "status_reason"
_STATUS_DETAIL_FIELD: Final[str] = "status_detail"
_FAILED_STAGE_FIELD: Final[str] = "failed_stage"
_LAST_SUCCESSFUL_STAGE_FIELD: Final[str] = "last_successful_stage"
_FINISHED_AT_FIELD: Final[str] = "finished_at"
_ERROR_FIELD: Final[str] = "error"
_FAILURE_REASON_FIELD: Final[str] = "failure_reason"
_COMPLETED_REASON: Final[str] = "completed"
_FAILED_REASON: Final[str] = "failed"
_COMPLETE_STAGE: Final[str] = "complete"
_MISSING_LOOP_PROPOSALS_REASON: Final[str] = "missing_loop_proposals"
_PROPOSAL_PERSISTENCE_STAGE: Final[str] = "proposal_persistence"
# Honest marker for a failed event that carries no derivable stage. Never guess a
# concrete stage here: this used to default to "agent_task", which silently
# relabelled server-side watchdog reaps as agent-worker task crashes and sent
# investigators to a log group that was correctly silent.
_UNKNOWN_STAGE: Final[str] = "unknown"
_TERMINAL_REASON_SOURCE_FIELDS: Final[tuple[str, ...]] = (
    _STATUS_REASON_FIELD,
    _FAILURE_REASON_FIELD,
    _ERROR_FIELD,
)


def _first_payload_text(payload: dict[str, Any], fields: tuple[str, ...]) -> str | None:
    for field in fields:
        value = payload.get(field)
        if value is not None:
            return str(value)
    return None


def _terminal_status_default_reason(status: str) -> str:
    if status == _AUTORESEARCH_TERMINAL_COMPLETE:
        return _COMPLETED_REASON
    return _FAILED_REASON


def _terminal_callback_reason(payload: dict[str, Any], status: str) -> str:
    # Internal callbacks predate reason fields, so synthesize the required
    # terminal contract from the older error/failure fields when needed.
    return _first_payload_text(payload, _TERMINAL_REASON_SOURCE_FIELDS) or (
        _terminal_status_default_reason(status)
    )


def _terminal_callback_updates(
    *,
    status: str,
    payload: dict[str, Any],
    job: dict[str, Any],
) -> dict[str, Any]:
    reason = _terminal_callback_reason(payload, status)
    detail = _first_payload_text(payload, (_STATUS_DETAIL_FIELD, _ERROR_FIELD)) or reason
    failed_stage = (
        payload.get(_FAILED_STAGE_FIELD) if status == _AUTORESEARCH_TERMINAL_FAILED else None
    )
    last_successful_stage = payload.get(_LAST_SUCCESSFUL_STAGE_FIELD)
    if status == _AUTORESEARCH_TERMINAL_COMPLETE and not last_successful_stage:
        last_successful_stage = _COMPLETE_STAGE

    return {
        _STATUS_FIELD: status,
        _STATUS_REASON_FIELD: reason,
        _STATUS_DETAIL_FIELD: detail,
        _FAILED_STAGE_FIELD: str(failed_stage) if failed_stage is not None else None,
        _LAST_SUCCESSFUL_STAGE_FIELD: (
            str(last_successful_stage) if last_successful_stage is not None else None
        ),
        _FINISHED_AT_FIELD: payload.get(_FINISHED_AT_FIELD)
        or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
    }


@router.post("/api/research/autoresearch/{job_id}/status")
async def update_autoresearch_job_status(
    job_id: str,
    payload: dict[str, Any],
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Internal agent-worker callback for terminal alpha-campaign status."""
    if not _is_valid_internal_service_token(_caller_rivus_token):
        raise HTTPException(status_code=403, detail="Internal service token required")

    status = str(payload.get(_STATUS_FIELD) or "")
    if status not in _AUTORESEARCH_TERMINAL_STATUSES:
        raise HTTPException(status_code=422, detail="status must be 'complete' or 'failed'")

    job = _load_autoresearch_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Autoresearch job not found")
    current_status = job.get("status")
    if _server._is_terminal_status(current_status) and not (
        current_status == "interrupted" and status == _AUTORESEARCH_TERMINAL_FAILED
    ):
        return {"ok": True, "job_id": job_id, "status": current_status}
    if not job.get("user_id"):
        raise HTTPException(status_code=400, detail="autoresearch job user_id is required")

    if (
        status == _AUTORESEARCH_TERMINAL_COMPLETE
        and job.get(_server.AUTORESEARCH_KIND_FIELD) == _server.AutoresearchKind.alpha_mining.value
    ):
        proposals = _server._get_job_store().get_autoresearch_loop_proposals(job_id, 1)
        if not proposal_payload_has_entries(proposals):
            status = _AUTORESEARCH_TERMINAL_FAILED
            payload = {
                **payload,
                _ERROR_FIELD: (
                    "alpha campaign completed without persisted loop proposals; "
                    "treating as failed so missing output is visible"
                ),
                _STATUS_REASON_FIELD: _MISSING_LOOP_PROPOSALS_REASON,
                _STATUS_DETAIL_FIELD: (
                    "Alpha campaign completed without persisted loop proposals; "
                    "treating as failed so missing output is visible."
                ),
                _FAILED_STAGE_FIELD: _PROPOSAL_PERSISTENCE_STAGE,
                _LAST_SUCCESSFUL_STAGE_FIELD: job.get(_LAST_SUCCESSFUL_STAGE_FIELD),
            }

    updates = _terminal_callback_updates(status=status, payload=payload, job=job)
    if status == _AUTORESEARCH_TERMINAL_COMPLETE:
        updates[_ERROR_FIELD] = None
        updates[_FAILURE_REASON_FIELD] = None
    for key in (_ERROR_FIELD, _FAILURE_REASON_FIELD):
        if payload.get(key):
            updates[key] = str(payload[key])

    job.update(updates)
    _server._autoresearch_persist(job_id, updates)
    _invalidate_campaign_detail_cache(job_id)
    return {"ok": True, "job_id": job_id, "status": status}


# ---------------------------------------------------------------------------
# POST /api/research/campaigns/{job_id}/resume
# ---------------------------------------------------------------------------


def _autoresearch_job_from_meta(
    job_id: str, meta: dict[str, Any]
) -> dict[str, Any]:  # typed-product-ignore: persisted autoresearch metadata boundary adapter
    """Build an in-memory autoresearch job dict from persisted meta."""
    family_label = meta.get("alpha_family") or meta.get("strategy_family") or ""
    description = meta["description"] if "description" in meta else ""
    restored_job = {
        "job_id": job_id,
        "campaign_id": meta.get("campaign_id") or job_id,
        _server.AUTORESEARCH_KIND_FIELD: meta.get(_server.AUTORESEARCH_KIND_FIELD),
        "description": description,
        "alpha_family": family_label,
        "family": family_label,
        "universe": list(meta.get("universe") or []),
        "max_loops": int(meta.get("max_loops") or 0),
        "worldview_id": meta.get("worldview_id"),
        "status": meta.get("status"),
        "source": "restored",
        "logs": [],
        "started_at": meta.get("started_at") or meta.get("created_at"),
        "finished_at": meta.get("finished_at"),
        "error": meta.get("error"),
        "failure_reason": meta.get("failure_reason"),
        "completion_reason": meta.get("completion_reason"),
        "user_id": meta.get("user_id"),
        "session_dir": meta.get("session_dir"),
        "is_start": meta.get("is_start"),
        "is_end": meta.get("is_end"),
        "oos_start": meta.get("oos_start"),
        "oos_end": meta.get("oos_end"),
        "image_ref": meta.get("image_ref"),
        "metric_execution_spec": meta.get("metric_execution_spec"),
        "total_hypotheses_evaluated": meta.get("total_hypotheses_evaluated"),
        "total_hypotheses_accepted": meta.get("total_hypotheses_accepted"),
        "target_accepted_count": meta.get("target_accepted_count"),
        "auto_continue": meta.get("auto_continue", False),
        "max_chain_length": meta.get("max_chain_length", 5),
        "predecessor_id": meta.get("predecessor_id"),
        "successor_id": meta.get("successor_id"),
        "chain_depth": meta.get("chain_depth", 0),
        _server.RESOURCE_JOB_ADMISSION_TOKEN_FIELD: meta.get(
            _server.RESOURCE_JOB_ADMISSION_TOKEN_FIELD
        ),
        _server.RESOURCE_JOB_ADMISSION_KIND_FIELD: meta.get(
            _server.RESOURCE_JOB_ADMISSION_KIND_FIELD
        ),
        _server.RESOURCE_JOB_ADMISSION_USER_FIELD: meta.get(
            _server.RESOURCE_JOB_ADMISSION_USER_FIELD
        ),
    }
    for field_name in _server.ML_RESEARCH_CAMPAIGN_META_FIELDS:
        value = meta.get(field_name)
        if value is not None:
            restored_job[field_name] = value
    return restored_job


def _load_autoresearch_job(job_id: str) -> Optional[dict[str, Any]]:
    """Return the autoresearch job, hydrating from the job store when needed.

    Belt-and-suspenders reconcile: if an in-memory entry is present with a
    non-terminal status but the job store already records a terminal status
    (cancelled/failed/complete/archived), update the in-memory entry so the
    detail endpoint never reports "running" after the job has ended.
    """
    job = _server._autoresearch_jobs.get(job_id)
    if job is not None:
        if not _server._is_terminal_status(job.get("status")):
            # In-memory is non-terminal — check the store for a terminal truth.
            stored_meta = _server._get_job_store().get_autoresearch_meta(job_id)
            if stored_meta is not None and _server._is_terminal_status(stored_meta.get("status")):
                logger.warning(
                    "autoresearch_status_reconciled_from_store",
                    extra={
                        "job_id": job_id,
                        "stale_status": job.get("status"),
                        "reconciled_status": stored_meta["status"],
                    },
                )
                for key in (
                    "status",
                    "finished_at",
                    "error",
                    "failure_reason",
                    "failed_stage",
                    "status_detail",
                ):
                    if key in stored_meta:
                        job[key] = stored_meta.get(key)
                _server._release_resource_job_from_meta(job)
        return job
    meta = _server._get_job_store().get_autoresearch_meta(job_id)
    if meta is None:
        return None
    job = _autoresearch_job_from_meta(job_id, meta)
    _server._autoresearch_jobs[job_id] = job
    return job


def _campaign_trace_meta(job: Mapping[str, Any]) -> dict[str, Any]:
    """Return campaign meta fields useful for operations without owner PII."""
    keys = (
        "job_id",
        "campaign_id",
        "status",
        "error",
        "failure_reason",
        "completion_reason",
        "failed_stage",
        "status_detail",
        "started_at",
        "finished_at",
        "alpha_family",
        "worldview_id",
        "max_loops",
        "target_accepted_count",
        "total_hypotheses_evaluated",
        "total_hypotheses_accepted",
        "runner",
        "mode",
        "last_heartbeat",
        "last_recovery_error",
    )
    return {key: job.get(key) for key in keys if key in job}


def _campaign_trace_job(campaign_name: str, job: Mapping[str, Any]) -> dict[str, Any]:
    """Prefer durable campaign metadata for trace fields after auth succeeds."""
    trace_job = dict(job)
    try:
        stored_meta = _server._get_job_store().get_autoresearch_meta(campaign_name)
    except Exception as exc:  # noqa: BLE001 - in-memory meta is still useful.
        logger.debug(
            "campaign_trace_meta_read_failed",
            extra={"campaign_id": campaign_name, "error": str(exc)},
        )
        return trace_job
    if isinstance(stored_meta, dict):
        trace_job.update(stored_meta)
    return trace_job


def _campaign_trace_events(campaign_name: str) -> tuple[list[dict[str, Any]], int]:
    store = _server._get_job_store()
    events = store.get_autoresearch_events(campaign_name, since_seq=0)
    if not isinstance(events, list):
        return [], 0
    dict_events = [event for event in events if isinstance(event, dict)]
    return dict_events[-_CAMPAIGN_TRACE_EVENT_LIMIT:], len(dict_events)


# ---------------------------------------------------------------------------
# GET /api/research/campaigns/{campaign_name}
# ---------------------------------------------------------------------------


@router.get("/api/research/campaigns/{campaign_name}/trace")
async def get_campaign_trace(
    campaign_name: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict[str, Any]:
    """Return bounded campaign trace metadata and recent durable events."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", campaign_name):
        raise HTTPException(status_code=404, detail="Campaign not found")
    job = _load_autoresearch_job(campaign_name)
    if job is None:
        raise HTTPException(status_code=404, detail="Campaign not found")
    caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)
    if not _server._ownership_check_read(caller_user_id, job.get("user_id")):
        raise HTTPException(status_code=403, detail="Caller cannot read this campaign")

    if job.get("status") == "running" and job.get("finished_at") is None:
        await _reconcile_agent_campaign_liveness(job, campaign_name)
    if job.get("status") == "running" and job.get("finished_at") is None:
        await _reconcile_batch_status(job, campaign_name)

    trace_job = _campaign_trace_job(campaign_name, job)
    try:
        recent_events, event_count = _campaign_trace_events(campaign_name)
    except Exception as exc:  # noqa: BLE001 - meta trace is still useful.
        logger.debug(
            "campaign_trace_events_read_failed",
            extra={"campaign_id": campaign_name, "error": str(exc)},
        )
        recent_events = []
        event_count = 0
    return {
        "campaign_id": campaign_name,
        "meta": _campaign_trace_meta(trace_job),
        "event_count": event_count,
        "events": recent_events,
        "event_limit": _CAMPAIGN_TRACE_EVENT_LIMIT,
    }


@router.get("/api/research/campaigns/{campaign_name}")
async def get_campaign_by_name(
    campaign_name: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict[str, Any]:
    """Return the full meta for a single campaign by name/id."""
    # Reject names that aren't simple slugs before touching the job store —
    # otherwise the store's stricter id validator raises ValueError → 500.
    # Mirrors the guard on the sibling campaign sub-path routes.
    if not re.fullmatch(r"[A-Za-z0-9_-]+", campaign_name):
        raise HTTPException(status_code=404, detail="Campaign not found")
    job = _load_autoresearch_job(campaign_name)
    if job is None:
        raise HTTPException(status_code=404, detail="Campaign not found")
    caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)
    if not _server._ownership_check_read(caller_user_id, job.get("user_id")):
        raise HTTPException(status_code=403, detail="Caller cannot read this campaign")
    # Reconcile a stale "running" Batch job to its terminal state, matching the
    # behaviour of GET /api/research/autoresearch/{job_id} so both campaign-read
    # endpoints surface the same status.
    if job.get("status") == "running" and job.get("finished_at") is None:
        await _reconcile_agent_campaign_liveness(job, campaign_name)
    if job.get("status") == "running" and job.get("finished_at") is None:
        await _reconcile_batch_status(job, campaign_name)
    return {
        "job_id": job["job_id"],
        "campaign_id": job.get("campaign_id", job["job_id"]),
        "status": job["status"],
        "error": job.get("error"),
        "completion_reason": job.get("completion_reason"),
        "logs": list(job.get("logs", []))[-30:],
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "description": job.get("description"),
        "alpha_family": job.get("alpha_family"),
        "worldview_id": job.get("worldview_id"),
        "max_loops": int(job.get("max_loops") or 0),
        "source": job.get("source"),
        "universe": list(job.get("universe") or []),
    }


@router.post("/api/research/campaigns/{job_id}/resume")
async def resume_autoresearch_campaign(
    job_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict[str, str]:
    """Resume an interrupted / failed alpha-mining or ML campaign from its session_dir.

    Validation order (status codes documented in AGT-013 spec):
      1. Job exists in memory or the job store      → 404 if not.
      2. Caller has write permission on the job     → 403 if not.
         Campaigns without a real owner are rejected before the ownership
         check; callers may only resume campaigns they own.
      3. Status is one of ``interrupted`` / ``failed`` (409 if already
         running; 400 for terminal statuses such as ``complete`` /
         ``cancelled`` / ``archived``).
      4. Legacy agent-worker-owned campaigns require a reachable agent worker;
         local-agent-owned campaigns only flip durable state so the user's
         local agent can continue through MCP.

    The server does NOT stat or create ``session_dir``: it is derived from
    ``job_id`` at runtime by whichever surface owns the job (compute worker /
    agent relay) against that process's own ``RIVUS_DATA_ROOT`` (EFS in prod).
    The server is EFS-free and could never see that path on its local disk.

    On success the in-memory status flips to ``running``, the persisted
    autoresearch meta is updated in place via ``update_autoresearch_meta``
    (NOT re-created — re-create would clobber ``created_at``), and the campaign
    is re-dispatched only for legacy agent-worker-owned campaigns.

    A resume clears the whole prior failure evidence set (``error``,
    ``failure_reason``, ``failed_stage``, ``status_detail``) so a resumed
    campaign carries no stale FAILED markers; every post-flip failure path
    restores all four from the pre-flip snapshot
    (RV-campaign-resume-stale-stage-2550).
    """
    job = _load_autoresearch_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Autoresearch job not found")
    if _is_liveness_interrupted_campaign(job):
        try:
            detail = _cached_campaign_detail_read_model(job_id, job)
        except Exception as exc:  # noqa: BLE001 - resume validation continues with loaded status.
            logger.debug(
                "campaign_resume_terminal_reconcile_failed",
                extra={"job_id": job_id, "error": str(exc)},
            )
        else:
            if isinstance(detail, dict) and _server._is_terminal_status(
                str(detail.get("status") or "")
            ):
                job["status"] = detail.get("status")
                job["finished_at"] = detail.get("finished_at")
                job["error"] = detail.get("error")
                job["failure_reason"] = detail.get("failure_reason")
    if _is_valid_internal_service_token(_caller_rivus_token):
        caller_user_id = str(job.get("user_id") or "").strip()
        if not caller_user_id:
            raise HTTPException(status_code=400, detail="campaign user_id is required")
    else:
        caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)
    if not _server._ownership_check_write(caller_user_id, job.get("user_id")):
        raise HTTPException(status_code=403, detail="Caller cannot resume this autoresearch job")
    status = job.get("status")
    if status == JobStatus.RUNNING:
        raise HTTPException(status_code=409, detail="Job is already running")
    if status not in {
        JobStatus.INTERRUPTED,
        JobStatus.FAILED,
        "stopped",
        CampaignSuspendedStatus.SUSPENDED.value,
    }:
        raise HTTPException(
            status_code=400,
            detail=(
                "Only interrupted/failed/stopped/suspended jobs may be resumed "
                f"(status={status!r})"
            ),
        )
    # Flip status early so there is a clean rollback point if dispatch fails:
    # status is restored before raising the error, ensuring the job never gets
    # stuck in "running" due to an unreachable worker / relay.
    prev_finished_at = job.get("finished_at")
    prev_error = job.get("error")
    prev_failure_reason = job.get("failure_reason")
    prev_failed_stage = job.get(_FAILED_STAGE_FIELD)
    prev_status_detail = job.get(_STATUS_DETAIL_FIELD)
    job["status"] = "running"
    job["finished_at"] = None
    job["error"] = None
    job["failure_reason"] = None
    job[_FAILED_STAGE_FIELD] = None
    job[_STATUS_DETAIL_FIELD] = None

    # session_dir is NOT stat'd or created here. It is persisted as the relative
    # suffix "alpha-mining/<job_id>" and re-derived from job_id by the owning
    # surface (worker/relay) at runtime; the EFS-free server must never touch it.
    session_dir = job.get("session_dir")

    is_agent_worker_owned = _server._is_agent_worker_autoresearch_job(job)
    agent_url = _server._get_agent_worker_url() if is_agent_worker_owned else ""
    if is_agent_worker_owned and not agent_url:
        job["status"] = status
        job["finished_at"] = prev_finished_at
        job["error"] = prev_error
        job["failure_reason"] = prev_failure_reason
        job[_FAILED_STAGE_FIELD] = prev_failed_stage
        job[_STATUS_DETAIL_FIELD] = prev_status_detail
        raise HTTPException(
            status_code=503,
            detail="AGENT_WORKER_URL not configured — alpha mining requires the agent worker",
        )
    prev_resource_fields = {
        _server.RESOURCE_JOB_ADMISSION_TOKEN_FIELD: job.get(
            _server.RESOURCE_JOB_ADMISSION_TOKEN_FIELD
        ),
        _server.RESOURCE_JOB_ADMISSION_KIND_FIELD: job.get(
            _server.RESOURCE_JOB_ADMISSION_KIND_FIELD
        ),
        _server.RESOURCE_JOB_ADMISSION_USER_FIELD: job.get(
            _server.RESOURCE_JOB_ADMISSION_USER_FIELD
        ),
    }
    reservation = _server._reserve_resource_job(
        caller_user_id,
        _server.JobKind.AUTORESEARCH,
        operation_id=f"{job_id}:resume:{datetime.datetime.now(datetime.timezone.utc).timestamp()}",
    )
    resource_fields = _server._resource_job_reservation_fields(reservation)
    job.update(resource_fields)
    # Persist the status flip only after the guard passes so DynamoDB never
    # gets stuck as "running" when the dispatch pre-condition fails.
    try:
        _server._get_job_store().update_autoresearch_meta(
            job_id,
            {
                "status": "running",
                "finished_at": None,
                "error": None,
                "failure_reason": None,
                # The meta write is a shallow merge, so the remaining failure
                # evidence has to be cleared explicitly or a resumed campaign
                # keeps advertising the stage that broke on its last run.
                _FAILED_STAGE_FIELD: None,
                _STATUS_DETAIL_FIELD: None,
                # Clear suspension markers so a resumed-from-suspended campaign is not
                # re-picked by the scheduled resume sweep (RV-campaign-quota-suspend).
                CAMPAIGN_RESUME_AT_FIELD: None,
                CAMPAIGN_SUSPENSION_REASON_FIELD: None,
                # Reset the liveness clock — without this a restart inside the
                # first heartbeat interval would measure age from the pre-crash
                # beat and immediately re-reap the resumed job.
                "last_heartbeat": datetime.datetime.now(datetime.timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%S.%fZ"
                ),
                **resource_fields,
            },
        )
    except (OSError, RuntimeError, ValueError):
        _server._release_resource_job_from_meta(job)
        job["status"] = status
        job["finished_at"] = prev_finished_at
        job["error"] = prev_error
        job["failure_reason"] = prev_failure_reason
        job[_FAILED_STAGE_FIELD] = prev_failed_stage
        job[_STATUS_DETAIL_FIELD] = prev_status_detail
        job.update(prev_resource_fields)
        raise
    _invalidate_campaign_detail_cache(job_id)
    if is_agent_worker_owned:
        try:
            _server._dispatch_campaign_to_agent(agent_url, job_id, job)
        except HTTPException:
            _server._release_resource_job_from_meta(job)
            job["status"] = status
            job["finished_at"] = prev_finished_at
            job["error"] = prev_error
            job["failure_reason"] = prev_failure_reason
            job[_FAILED_STAGE_FIELD] = prev_failed_stage
            job[_STATUS_DETAIL_FIELD] = prev_status_detail
            job.update(prev_resource_fields)
            _server._get_job_store().update_autoresearch_meta(
                job_id,
                {
                    "status": status,
                    "finished_at": prev_finished_at,
                    "error": prev_error,
                    "failure_reason": prev_failure_reason,
                    _FAILED_STAGE_FIELD: prev_failed_stage,
                    _STATUS_DETAIL_FIELD: prev_status_detail,
                    **prev_resource_fields,
                },
            )
            _invalidate_campaign_detail_cache(job_id)
            raise HTTPException(
                status_code=503,
                detail="Failed to dispatch campaign to agent worker",
            )
    _server._get_job_store().append_autoresearch_event(
        job_id,
        {
            "event": CampaignEventType.RESUMED,
            "status": "running",
            "message": (
                "Campaign resume dispatched."
                if is_agent_worker_owned
                else "Campaign resumed for local agent MCP control."
            ),
            "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        },
    )
    _invalidate_campaign_detail_cache(job_id)
    # resumed_from is informational; when no session_dir was persisted, report the
    # canonical relative suffix (the owning surface derives the absolute path from
    # job_id). Never None — the response model requires a string.
    return {
        "job_id": job_id,
        "status": "running",
        "resumed_from": session_dir or f"alpha-mining/{job_id}",
    }


# ---------------------------------------------------------------------------
# POST /api/research/campaigns/{job_id}/stop
# ---------------------------------------------------------------------------


@router.post("/api/research/campaigns/{job_id}/stop")
async def stop_autoresearch_campaign(
    job_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict[str, str]:
    """Stop a running alpha-mining campaign.

    Validation order:
      1. Job exists in memory or the job store  → 404 if not.
      2. Caller has write permission             → 403 if not.
      3. Status is ``running``, or the campaign is stuck in
         ``queued``/``awaiting_local_agent`` with an unresolved failure
         recorded (``failed_stage``/``error`` populated)  → 409 otherwise.
      4. Legacy agent-worker-owned campaigns signal the agent worker when
         configured; local-agent-owned campaigns have no remote task to cancel.
      5. Status is persisted as ``stopped`` + ``finished_at``.

    Stopped campaigns may be resumed via POST …/resume (operator-friendly).
    Stopping an already-terminal campaign returns 409. A healthy (non-failed)
    queued/awaiting_local_agent campaign also still 409s — only a queued
    campaign with recorded failure evidence is stoppable (staging incident
    2026-07-06/07: campaign RC-campaign-a155 failed mid-DAG while still
    awaiting_local_agent and could not be stopped or superseded).
    """
    job = _load_autoresearch_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Autoresearch job not found")
    caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)
    if not _server._ownership_check_write(caller_user_id, job.get("user_id")):
        raise HTTPException(status_code=403, detail="Caller cannot stop this autoresearch job")
    status = job.get("status")
    is_stuck_queued_failure = status in _server.AUTORESEARCH_QUEUED_STATUSES and (
        job.get("failed_stage") is not None or job.get("error") is not None
    )
    # A SUSPENDED campaign (daily-quota idle awaiting the scheduled resume) is
    # cancellable: the operator/agent may stop it instead of waiting for the
    # resume sweep (RV-campaign-quota-suspend-resume-b7e2).
    is_suspended = status == CampaignSuspendedStatus.SUSPENDED.value
    if (
        status != _server.AUTORESEARCH_STATUS_RUNNING
        and not is_stuck_queued_failure
        and not is_suspended
    ):
        raise HTTPException(
            status_code=409,
            detail=f"Only running campaigns may be stopped (status={status!r})",
        )

    agent_url = _server._get_agent_worker_url()
    if agent_url and _server._is_agent_worker_autoresearch_job(job):
        _server._terminate_alpha_campaign_on_agent(agent_url, job_id)

    finished_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    job["status"] = "stopped"
    job["finished_at"] = finished_at
    _server._autoresearch_persist(job_id, {"status": "stopped", "finished_at": finished_at})
    _invalidate_campaign_detail_cache(job_id)
    logger.info(
        "autoresearch_campaign_stopped",
        extra={"job_id": job_id, "user_id": caller_user_id},
    )
    return {"job_id": job_id, "status": "stopped"}


# ---------------------------------------------------------------------------
# DELETE /api/research/campaigns/{job_id}
# ---------------------------------------------------------------------------


@router.delete("/api/research/campaigns/{job_id}")
async def delete_autoresearch_campaign(
    job_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict[str, str]:
    """Delete an alpha-mining campaign record.

    Validation order:
      1. Job exists in memory or the job store  → 404 if not.
      2. Caller has write permission             → 403 if not.
      3. Status is not ``running``              → 409 if running (stop first).

    Removes the job from ``_autoresearch_jobs`` in-memory and deletes the
    persisted meta + events from the job store.  This is irreversible.
    """
    job = _load_autoresearch_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Autoresearch job not found")
    caller_user_id = _server._require_caller_user_id(_caller_session_id, _caller_rivus_token)
    if not _server._ownership_check_write(caller_user_id, job.get("user_id")):
        raise HTTPException(status_code=403, detail="Caller cannot delete this autoresearch job")
    status = job.get("status")
    if status == "running":
        raise HTTPException(
            status_code=409,
            detail="Cannot delete a running campaign; stop it first",
        )

    _server._autoresearch_jobs.pop(job_id, None)
    _server._get_job_store().delete_autoresearch_job(job_id)
    _invalidate_campaign_detail_cache(job_id)
    logger.info(
        "autoresearch_campaign_deleted",
        extra={"job_id": job_id, "user_id": caller_user_id},
    )
    return {"job_id": job_id, "deleted": "true"}


# Imported LAST, after ``router`` and every route handler are defined, to break
# the ``rivus.server`` <-> ``rivus.routes.research`` circular import. ``server``
# does ``from rivus.routes.research import router, <handlers>``; if this module
# imported ``server`` at the top (its original location), importing ``research``
# first would recurse into ``server`` before ``router``/the handlers existed and
# fail with ``ImportError: cannot import name 'router'``. Handlers reference
# ``_server.<attr>`` only at call time, and every FastAPI-evaluated import-time
# reference (request models, id patterns) resolves from leaf modules instead of
# ``server`` — so nothing above needs ``_server``, and by the time this import
# runs the whole module is defined regardless of which module was imported first.
import rivus.server as _server  # noqa: E402
