"""
MCP tool implementations for the Rivus trading engine.

Each function returns a JSON string with structured output.
All errors are returned as JSON with status="error", never raw stack traces.
"""

import functools
import inspect
import json
import logging
import math
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Dict, Final, List, Optional, Tuple, TypeVar

import httpx
from botocore.exceptions import BotoCoreError, ClientError

from rivus.agent.navigation_cards import enrich_navigate_payload
from rivus.autoresearch_constants import DEFAULT_MAX_LOOPS
from rivus.backtest_batching import (
    BacktestBatchConfig,
    BacktestBatchSemantics,
    backtest_batch_parent_window_count,
    dispatchable_independent_windows,
    require_implemented_batch_execution,
)
from rivus.backtest_dispatch_view import (
    BacktestDispatchKind,
    BacktestDispatchViewUnavailable,
    IndependentBatchLiveState,
    StatefulBatchLiveState,
    independent_batch_progress,
    render_backtest_dispatch_view,
)
from rivus.config import (
    get_database_dir,
    get_internal_api_url,
    get_user_database_dir,  # noqa: F401 - public monkeypatch surface for user alpha tools
)
from rivus.engine_launch import build_engine_config, launch_engine_job
from rivus.engine_registry import get_engine_record, put_engine_record
from rivus.internal_service_client import (
    internal_worker_headers,
)
from rivus.job_store import _JOB_ID_RE
from rivus.mcp.backtest_worker_core import (
    BacktestJobRecord,
    build_backtest_job_record,
    read_last_strategy_backtest_result,
    run_backtest_worker,
)
from rivus.mcp.contracts import ErrorCode, ok_envelope
from rivus.mcp.tools_base import (
    _error_response,
    _internal_api_auth_headers,
    _mcp_http_get,
    _mcp_http_post,
    _resolve_worldview_name_to_id,
    _session_auth_headers,
    _session_user_id,
    _status_from_result,
    effective_owner_user_id,
    explicit_backtest_window_error,
    unwrap_backtest_dispatch_response,
    validate_config_overrides_dict,
)
from rivus.normalized_backtest_request import NormalizedBacktestRequest
from rivus.resource_limits.constant import (
    RESOURCE_JOB_ADMISSION_KIND_FIELD,
    RESOURCE_JOB_ADMISSION_TOKEN_FIELD,
    RESOURCE_JOB_ADMISSION_USER_FIELD,
    RESOURCE_LIMITS_ENABLED_ENV,
)
from rivus.resource_limits.factory import build_job_admission_service_from_environment
from rivus.resource_limits.job_admission import JobAdmissionService, JobCapExceeded
from rivus.resource_limits.models import JobKind, JobReservation
from rivus.status_constants import JobStatus
from rivus.strategy_registry_service import (
    StrategyNotFoundError,
    StrategyRegistryError,
    UnregisteredStrategyVariantError,
    _is_user_strategy_module,
    assert_variant_dispatch_registered,
    ensure_system_strategy_registered,
    record_strategy_backtest_failure,
    record_strategy_backtest_result,
    resolve_class_for_session,
    resolve_for_session,
)
from rivus.worker.batch_registry import BatchJobLiveness, BatchLivenessStatus
from rivus.worker.job_deadlines import poll_ceiling_for
from rivus.worker.runtime_observability import (
    RuntimeObservability,
    sanitize_runtime_observability,
)
from rivus.ws_metrics import record_mcp_call

# The AST validator lives under ``rivus.sandbox`` — import defensively so this
# module stays importable even when ``rivus.sandbox`` is not yet installed.
try:
    from rivus.sandbox.ast_validator import validate as _ast_validate
except ImportError:

    def _ast_validate(code: str) -> Optional[str]:  # type: ignore[misc]
        return None


logger = logging.getLogger(__name__)

# Maximum size in bytes for user-submitted alpha code. Keeps storage bounded
# and prevents runaway uploads. 8 KB is enough for any reasonable signal body.
_MAX_ALPHA_CODE_BYTES = 8000
AUTORESEARCH_LAUNCH_TIMEOUT_SECONDS = 180.0
# alpha_id must be safe for filesystem use — alphanumeric + hyphens only.
_ALPHA_ID_RE = re.compile(r"^[a-zA-Z0-9\-]{1,64}$")
_STRATEGIES_DISABLED_NOTE = "Strategy workflows are disabled in this Rivus research shell."

# Module-level singletons
_executor = ThreadPoolExecutor(max_workers=4)
_REPO_ROOT = str(Path(__file__).resolve().parent.parent.parent)
_PYTHON_CANDIDATE = os.path.join(_REPO_ROOT, "venv_real", "bin", "python")
_PYTHON = _PYTHON_CANDIDATE if os.path.isfile(_PYTHON_CANDIDATE) else sys.executable
# One local process owns the workstation's memory. Daily independent windows
# must therefore serialize locally even though they never consume cloud slots.
_LOCAL_BACKTEST_CONCURRENCY_CAP = 1
# Jobs in queued/running state older than this are treated as zombies and excluded
# from the active count so historical autoresearch runs don't block new backtests.
_STALE_JOB_SECONDS = 7200
_INTERNAL_PATH_RE = re.compile(r"\b(?:flow_framework|rivus)\.[A-Za-z0-9_.$:-]+")

# run_backtest's outer MCP-tool -> server HTTP call must budget strictly more
# time than the inner server -> worker dispatch call it depends on
# (rivus.server._WORKER_DISPATCH_TIMEOUT_SECONDS, default 60s), plus margin for
# the pre-dispatch synchronous work done inside the same request (worldview
# resolution, strategy validation, DynamoDB job/dedup CAS writes). If the outer
# budget is ever <= the inner one, a dispatch that would have succeeded within
# the inner window can still be reported as a client-visible timeout. See
# rivus.server._WORKER_DISPATCH_TIMEOUT_SECONDS for the dependency direction and
# tests/rivus/test_worker_dispatch.py for the regression guard on this ordering.
_RUN_BACKTEST_API_DISPATCH_TIMEOUT_SECONDS = float(
    os.environ.get("RIVUS_RUN_BACKTEST_API_DISPATCH_TIMEOUT_SECONDS", "120")
)
# Minimum margin the outer constant must clear above the inner one, in addition
# to being strictly greater — covers pre-dispatch synchronous work, not just
# transport latency. Shared by the ordering regression test.
_RUN_BACKTEST_TIMEOUT_MARGIN_SECONDS = 20.0


def _user_facing_text(value: Any, max_length: int = 180) -> Optional[str]:
    if not isinstance(value, str):
        return None
    text = _INTERNAL_PATH_RE.sub("internal feature family", value).strip()
    if not text:
        return None
    if len(text) <= max_length:
        return text
    return text[: max_length - 3].rstrip() + "..."


def _campaign_status(campaign: dict[str, Any]) -> str:
    status = campaign.get("status") or "unknown"
    return str(status).strip().lower() or "unknown"


def _compact_research_campaign(campaign: dict[str, Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {}
    for key in (
        "campaign_id",
        "job_id",
        "name",
        "title",
        "worldview_id",
        "created_at",
        "started_at",
        "updated_at",
        "completed_at",
        "max_loops",
        "target_accepted_count",
        "current_loop",
        "loop",
        "progress",
        "accepted_count",
        "rejected_count",
        "candidate_count",
        "total_candidates",
        "error",
    ):
        value = campaign.get(key)
        if value not in (None, "", [], {}):
            compact[key] = value
    compact["status"] = _campaign_status(campaign)
    description = _user_facing_text(campaign.get("description") or campaign.get("hypothesis"))
    if description:
        compact["description"] = description
    return compact


def _summarize_research_campaigns(
    campaigns: list[Any],
    limit: int,
    worldview_id: Optional[str] = None,
) -> dict[str, Any]:
    """Summarize campaign rows, including a count/list of the "live" ones.

    "Live" is the union of the two campaign-status allowlists ``rivus.server``
    already owns — ``AUTORESEARCH_ACTIVE_STATUSES`` (holding the quota now) and
    ``AUTORESEARCH_QUEUED_STATUSES`` (about to). Those constants are imported
    rather than restated: an allowlist defined twice drifts, and the campaign
    status vocabulary they encode (including the legacy
    ``awaiting_local_agent``) is not derivable from a locally-guessed set.
    """
    from rivus.server import AUTORESEARCH_ACTIVE_STATUSES, AUTORESEARCH_QUEUED_STATUSES

    live_statuses = AUTORESEARCH_ACTIVE_STATUSES | AUTORESEARCH_QUEUED_STATUSES
    campaign_rows = [c for c in campaigns if isinstance(c, dict)]
    status_counts: dict[str, int] = {}
    active_rows: list[dict[str, Any]] = []
    for campaign in campaign_rows:
        status = _campaign_status(campaign)
        status_counts[status] = status_counts.get(status, 0) + 1
        if status in live_statuses:
            active_rows.append(_compact_research_campaign(campaign))
    rows = [_compact_research_campaign(c) for c in campaign_rows[:limit]]
    payload: dict[str, Any] = {
        "campaigns": rows,
        "count": len(campaign_rows),
        "returned": len(rows),
        "running_count": len(active_rows),
        "active_campaigns": active_rows,
        "active_returned": len(active_rows),
        "status_counts": status_counts,
    }
    if worldview_id:
        payload["worldview_id"] = worldview_id
    return payload


def _internal_worker_headers() -> Dict[str, str]:
    return internal_worker_headers()


def _campaign_detail_auth_headers() -> Dict[str, str]:
    """Return the best available auth header for campaign detail reads."""
    return _internal_api_auth_headers(get_internal_api_url() or "")


def _strip_html_for_tool_error(text: str) -> str:
    without_tags = re.sub(r"<[^>]+>", " ", text)
    return " ".join(without_tags.split())[:500]


def _format_campaign_detail_http_error(resp: httpx.Response) -> str:
    body = _strip_html_for_tool_error(resp.text)
    if resp.status_code == 401:
        return (
            "Authentication required reading research campaign detail (401). "
            f"Server response: {body}"
        )
    if resp.status_code == 403:
        return (
            "Forbidden reading research campaign detail (403). "
            "The campaign exists but the current session/internal service token is not allowed "
            f"to read it. Server response: {body}"
        )
    if resp.status_code == 404:
        return f"Research campaign detail not found (404): {body}"
    return f"Research campaign API returned {resp.status_code}: {body}"


def _is_recent_job(job: Dict[str, Any], now: datetime) -> bool:
    """Return True if the job was created within _STALE_JOB_SECONDS.

    Jobs without a ``created_at`` field are treated as recent (safe side).
    Naive datetimes from legacy compact timestamps (e.g. ``"20260412_004931"``)
    are assumed UTC so the subtraction never raises TypeError.
    """
    raw = job.get("created_at")
    if not raw:
        return True
    try:
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return (now - parsed).total_seconds() < _STALE_JOB_SECONDS
    except (TypeError, ValueError):
        return True


# In-memory stores for jobs and paper engines. Campaign state is no longer
# kept in process memory — it lives under the ``"research-campaigns"`` store key
# via ``rivus.server._store`` (backend from ``rivus.store_factory.make_store_backend``;
# canonical writer is ``rivus.server._save_campaign``). The ``_campaigns``
# dict that previously lived here was a split-brain source of truth alongside
# the JSON file; routes that need to read or write campaign state now hit the
# store directly through helpers in ``rivus.server``.
#
# AGT-012: ``_backtest_jobs`` is now a write-through ``_PersistingDict`` that
# mirrors every ``__setitem__`` to ``RivusJobStore`` so backtest jobs survive
# process restarts. Mutations on the nested dict (``job["status"] = "completed"``)
# do NOT automatically persist — callers must re-assign through the top-level
# key (``_backtest_jobs[job_id] = job``) or call ``_persist_backtest_job(job_id)``
# explicitly.
#
# Paper engines are NOT kept here. The engine registry is private to
# ``rivus.engine_registry`` and reachable only through its caller-scoped
# accessors (ADR-161).


# ---------------------------------------------------------------------------
# Backtest job persistence (AGT-012)
# ---------------------------------------------------------------------------


_backtest_job_store: Optional[Any] = None


def _get_backtest_job_store() -> Any:
    """Return the module-level RivusJobStore singleton for backtest jobs.

    Lazy-imported so this module stays importable in environments that do
    not have ``rivus.job_store`` (e.g. ad-hoc MCP launches).

    Backtest job state lives exclusively in DynamoDB (ADR-017) using
    per-user partitions (ADR-022), keeping this store consistent with
    ``rivus.server._get_job_store``. There is no filesystem fallback —
    ``RIVUS_DYNAMO_TABLE`` must be configured (``load_config`` enforces this).
    """
    global _backtest_job_store
    if _backtest_job_store is None:
        from rivus.config import load_config
        from rivus.job_store import build_job_store

        settings = load_config()
        _backtest_job_store = build_job_store(
            table=settings.rivus_dynamo_table,
            s3_bucket=settings.rivus_s3_bucket,
            region=getattr(settings, "aws_region", None) or None,
        )
    return _backtest_job_store


def _persist_backtest_job(job_id: str, job: Dict[str, Any]) -> None:
    """Write a backtest job dict through to the on-disk RivusJobStore.

    Best-effort: persistence failures are logged but do not break the
    in-memory hot path. The disk copy is a durability mirror, not the
    source of truth for live reads.
    """
    try:
        _get_backtest_job_store().persist_backtest_job(job_id, job)
    except Exception as exc:  # noqa: BLE001 — best-effort write-through
        logger.warning("backtest job persist failed for %s: %s", job_id, exc)


def _invalidate_backtest_job_views() -> None:
    try:
        import rivus.server as server

        server._invalidate_cache("backtests", "jobs_list_all")
        # activity_backtest_jobs is keyed per caller (activity_backtest_jobs:<user_id>)
        # so exact-match invalidation no-ops — clear every per-caller variant.
        server._invalidate_cache_prefix("activity_backtest_jobs")
        server._invalidate_cache_prefix("backtests:")
    except Exception as exc:  # noqa: BLE001 - cache invalidation must not break persistence.
        logger.debug("backtest job cache invalidation failed: %s", exc)


class _PersistingDict(Dict[str, Dict[str, Any]]):
    """Dict subclass that mirrors every ``__setitem__`` to ``RivusJobStore``.

    Used for ``_backtest_jobs`` so callers — both internal code and tests —
    get write-through persistence automatically when they do
    ``_backtest_jobs[job_id] = {...}``. Deletes also propagate to disk via
    ``RivusJobStore.delete_job``.

    Mutations on the *nested* dict (``_backtest_jobs[job_id]["status"] = "x"``)
    are NOT auto-persisted; callers that mutate in place must call
    ``_persist_backtest_job(job_id, _backtest_jobs[job_id])`` themselves, or
    re-assign through the top-level key.

    This dict holds only *active* (running/queued) jobs. Historical and
    completed jobs are served on demand by the server's lazy read path
    (``_lookup_backtest_job`` / ``_collect_backtest_jobs``). The one startup
    hydration exception is ``rivus.server._reconcile_backtest_jobs_at_startup``,
    which re-seeds a non-terminal (queued/running) job left behind by a prior
    process ONLY when it re-attaches that job's status reconciler; every other
    read stays lazy, and every write here persists unconditionally.
    """

    def __setitem__(self, key: str, value: Dict[str, Any]) -> None:  # type: ignore[override]
        super().__setitem__(key, value)
        _persist_backtest_job(key, value)
        _invalidate_backtest_job_views()

    def __delitem__(self, key: str) -> None:  # type: ignore[override]
        super().__delitem__(key)
        try:
            _get_backtest_job_store().delete_backtest_job(key)
        except Exception as exc:  # noqa: BLE001 — best-effort
            logger.warning("backtest job delete failed for %s: %s", key, exc)
        _invalidate_backtest_job_views()


# Active-only in-memory store. Not hydrated from disk at import; the only
# startup hydration is rivus.server._reconcile_backtest_jobs_at_startup
# re-seeding a non-terminal (queued/running) job when it re-attaches that
# job's reconciler. Historical/completed jobs are read on demand by the
# server (see rivus.server lazy read helpers).
_backtest_jobs: _PersistingDict = _PersistingDict()
_backtest_reconciler_owned_jobs: set[str] = set()
_backtest_reconciler_ownership_lock = threading.Lock()


def snapshot_backtest_jobs() -> Dict[str, Any]:
    """Return a fresh shallow copy of ``_backtest_jobs`` for lock-free iteration.

    ``_backtest_jobs`` is a process-global ``_PersistingDict`` that request
    threads insert into and delete from without a lock; iterating the live
    dict raises ``RuntimeError: dictionary changed size during iteration`` the
    moment a writer lands mid-loop. Every iterating read must run against a
    snapshot. The copy is shallow (nested job dicts are shared, never mutated
    by readers) and never memoized -- each call reflects the dict *now*.
    """
    return dict(_backtest_jobs)


_BACKTEST_BATCH_DISPATCH_RESERVED_FIELD = "backtest_batch_dispatch_reserved"
# Guards `_backtest_jobs` bookkeeping: single-key set/delete/count, plus (via
# `_persist_backtest_batch_capacity_reservation`) one `update_backtest_meta`
# write -- one store round trip, not the up-to-`profile_cap(profile)` round
# trips the admission-slot scan itself does. The slow scan uses
# `_admission_scan_lock` below instead, sharded per profile, so this lock's
# hold time stays bounded regardless of how large a profile's cap gets.
_backtest_capacity_lock = threading.RLock()
# Per-profile locks guarding the admission-slot scan
# (`acquire_backtest_profile_reservation` / `release_backtest_profile_reservation`),
# which does real DynamoDB round trips per candidate slot -- up to
# `profile_cap(profile)` of them. A single process-wide lock here would let a
# slow HIGH_MEMORY scan (cap=30) serialize every STANDARD/MEDIUM_MEMORY
# admission behind it even though the profiles have disjoint slot spaces.
# "__local__" is a dedicated key (not a profile) for RIVUS_LOCAL_BACKTEST_MODE:
# that mode's cap is a single workstation-wide budget counted across every
# profile (see `_local_backtest_active_count`), so it must stay serialized
# against itself regardless of which profile a given job declares.
_backtest_admission_scan_locks: dict[str, threading.RLock] = {}
_backtest_admission_scan_locks_bootstrap_lock = threading.Lock()
_resource_job_admission_service: JobAdmissionService | None = None
_resource_job_admission_service_loaded = False


def _admission_scan_lock(profile: str, *, local_mode: bool) -> threading.RLock:
    """Return the lock serializing the admission-slot scan for one profile."""
    key = "__local__" if local_mode else profile
    lock = _backtest_admission_scan_locks.get(key)
    if lock is not None:
        return lock
    with _backtest_admission_scan_locks_bootstrap_lock:
        lock = _backtest_admission_scan_locks.get(key)
        if lock is None:
            lock = threading.RLock()
            _backtest_admission_scan_locks[key] = lock
        return lock


def _get_resource_job_admission_service() -> JobAdmissionService | None:
    global _resource_job_admission_service
    global _resource_job_admission_service_loaded
    if _resource_job_admission_service_loaded:
        return _resource_job_admission_service
    raw_enabled = (
        os.environ[RESOURCE_LIMITS_ENABLED_ENV].strip().lower()
        if RESOURCE_LIMITS_ENABLED_ENV in os.environ
        else ""
    )
    if raw_enabled not in {"1", "true", "yes"}:
        _resource_job_admission_service_loaded = True
        return None
    from rivus.config import load_config

    settings = load_config()
    _resource_job_admission_service = build_job_admission_service_from_environment(
        table=settings.rivus_dynamo_table,
        s3_bucket=settings.rivus_s3_bucket,
        region=settings.aws_region or "",
    )
    _resource_job_admission_service_loaded = True
    return _resource_job_admission_service


def _reserve_resource_job(
    user_id: str,
    job_kind: JobKind,
    *,
    operation_id: str,
) -> JobReservation | None:
    service = _get_resource_job_admission_service()
    if service is None:
        return None
    return service.reserve(user_id, job_kind, operation_id=operation_id)


def _resource_job_reservation_fields(reservation: JobReservation | None) -> dict[str, str]:
    if reservation is None:
        return {}
    return {
        RESOURCE_JOB_ADMISSION_TOKEN_FIELD: reservation.token,
        RESOURCE_JOB_ADMISSION_KIND_FIELD: reservation.job_kind.value,
        RESOURCE_JOB_ADMISSION_USER_FIELD: reservation.user_id,
    }


def _release_resource_job_from_meta(
    meta: dict[str, Any],
) -> (
    None
):  # typed-product-ignore: boundary adapter for persisted job metadata shared across job namespaces
    service = _get_resource_job_admission_service()
    if service is None:
        return
    token = str(meta.get(RESOURCE_JOB_ADMISSION_TOKEN_FIELD) or "").strip()
    user_id = str(meta.get(RESOURCE_JOB_ADMISSION_USER_FIELD) or meta.get("user_id") or "").strip()
    raw_kind = str(meta.get(RESOURCE_JOB_ADMISSION_KIND_FIELD) or "").strip()
    if not token or not user_id or not raw_kind:
        return
    service.release(JobReservation(token=token, user_id=user_id, job_kind=JobKind(raw_kind)))


def _reserve_backtest_resource_job(
    job_id: str, job: dict[str, Any]
) -> None:  # typed-product-ignore: boundary adapter for persisted backtest job metadata
    if job.get(RESOURCE_JOB_ADMISSION_TOKEN_FIELD):
        return
    user_id = str(job.get(RESOURCE_JOB_ADMISSION_USER_FIELD) or job.get("user_id") or "").strip()
    if not user_id:
        return
    reservation = _reserve_resource_job(
        user_id,
        JobKind.BACKTEST,
        operation_id=f"backtest:{job_id}",
    )
    job.update(_resource_job_reservation_fields(reservation))


def _resource_job_fields_from_meta(
    job: dict[str, Any],
) -> dict[str, str]:  # typed-product-ignore: boundary adapter for persisted job metadata
    fields: dict[str, str] = {}
    for key in (
        RESOURCE_JOB_ADMISSION_TOKEN_FIELD,
        RESOURCE_JOB_ADMISSION_KIND_FIELD,
        RESOURCE_JOB_ADMISSION_USER_FIELD,
    ):
        value = job.get(key)
        if (
            isinstance(value, str) and value
        ):  # typed-product-ignore: boundary adapter for persisted job metadata
            fields[key] = value
    return fields


def _occupies_backtest_capacity(job: dict[str, Any], now: datetime) -> bool:
    if job.get("backtest_admission_pending") is True:
        return False
    if job.get("status") not in {"queued", "running"} or not _is_recent_job(job, now):
        return False
    if job.get("parent_batch_id"):
        return job.get(_BACKTEST_BATCH_DISPATCH_RESERVED_FIELD) is True
    return True


def _backtest_profile(job: dict[str, Any]) -> str:
    """Read the scheduler-owned profile persisted with a logical attempt."""
    from rivus.backtest_memory_profile import require

    return require(job.get("backtest_memory_profile", "standard"))


def _profile_admission_cap(profile: str) -> int:
    """Return the scheduler capacity cap for a validated memory profile.

    ``PROFILE_CAPS`` in ``rivus.backtest_memory_escalation`` is the single
    source of truth for every tier's cap; tests override it directly
    (``monkeypatch.setitem``) rather than through a second constant here.
    """
    from rivus.backtest_memory_escalation import profile_cap

    return profile_cap(profile)


def _is_local_backtest_mode() -> bool:
    """Return whether this is the fully-scoped loopback local-backtest runtime.

    This predicate gates removal of cloud admission controls, so every launcher
    boundary must be present. A partial or cloud configuration fails closed and
    retains the durable cloud profile reservation.
    """
    if os.environ.get("RIVUS_LOCAL_BACKTEST_MODE", "").strip() != "1":
        return False
    if os.environ.get("RIVUS_BIND_HOST", "").strip() not in {"127.0.0.1", "::1"}:
        return False
    from rivus.cloud_backend import WORKER_BACKEND_LOCAL, get_worker_backend
    from rivus.local_backtest_identity import selected_local_backtest_user_id

    try:
        return (
            get_worker_backend() == WORKER_BACKEND_LOCAL
            and selected_local_backtest_user_id() is not None
        )
    except (RuntimeError, ValueError):
        return False


def _persist_backtest_batch_capacity_reservation(
    store: Any, child_id: str, extra_fields: Optional[dict[str, Any]] = None
) -> dict[str, Any]:
    with _backtest_capacity_lock:
        reserved = store.update_backtest_meta(
            child_id,
            {_BACKTEST_BATCH_DISPATCH_RESERVED_FIELD: True, **(extra_fields or {})},
        )
        dict.__setitem__(_backtest_jobs, child_id, reserved)
        _invalidate_backtest_job_views()
        return reserved


def _local_backtest_active_count(now: datetime) -> int:
    """Count every active local backtest sharing the workstation memory budget."""
    return sum(
        1 for job in snapshot_backtest_jobs().values() if _occupies_backtest_capacity(job, now)
    )


def _reserve_backtest_batch_capacity(
    store: Any, child_id: str, *, profile: str | None = None
) -> dict[str, Any]:
    """Durably reserve one shared backtest slot before worker submission.

    ``profile`` selects which per-profile scan lock (see
    ``_admission_scan_lock``) this call serializes under, and must match the
    child's durable ``backtest_memory_profile`` -- it is asserted against the
    durable record once the lock is held, never trusted blindly, because a
    wrong value would let two same-profile reservations run under different
    locks and silently defeat the ``occupied >= cap`` check below. Callers
    that already hold the child's record (both production call sites do, per
    ``build_backtest_job_record``) should pass it directly to skip an extra
    store round trip; other callers may omit it and pay one extra
    ``load_backtest_meta`` to look it up authoritatively before picking a
    lock.
    """

    from rivus.backtest_batch_coordinator import BacktestBatchCapacityDeferred

    def _persist_reserved_child(  # typed-product-ignore: boundary adapter for persisted backtest metadata
        current: dict[
            str, Any
        ],  # typed-product-ignore: boundary adapter for persisted backtest metadata
        extra_fields: (
            dict[str, Any] | None
        ) = None,  # typed-product-ignore: boundary adapter for persisted backtest metadata
    ) -> dict[str, Any]:
        try:
            _reserve_backtest_resource_job(child_id, current)
            return _persist_backtest_batch_capacity_reservation(
                store,
                child_id,
                {**(extra_fields or {}), **_resource_job_fields_from_meta(current)},
            )
        except JobCapExceeded as exc:
            _release_backtest_capacity(current)
            raise BacktestBatchCapacityDeferred(
                f"backtest resource capacity is full ({exc.active}/{exc.limit})"
            ) from exc
        except (OSError, RuntimeError, ValueError):
            _release_backtest_capacity(current)
            raise

    # consistent=True on both reads: the caller persisted this child's row
    # microseconds ago, so these are read-after-write verifications. An
    # eventually-consistent miss here raises "disappeared before dispatch",
    # which the independent coordinator converts into a durable window failure
    # for a window that was never actually broken (batch 570e12c6 window 7).
    if profile is None:
        pre_read = store.load_backtest_meta(child_id, consistent=True)
        if pre_read is None:
            raise FileNotFoundError(f"batch child {child_id!r} disappeared before dispatch")
        profile = _backtest_profile(pre_read)

    local_mode = _is_local_backtest_mode()
    with _admission_scan_lock(profile, local_mode=local_mode):
        current = store.load_backtest_meta(child_id, consistent=True)
        if current is None:
            raise FileNotFoundError(f"batch child {child_id!r} disappeared before dispatch")
        if current.get(_BACKTEST_BATCH_DISPATCH_RESERVED_FIELD) is True:
            return current
        actual_profile = _backtest_profile(current)
        if actual_profile != profile:
            raise ValueError(
                f"batch child {child_id!r} profile mismatch: caller passed {profile!r}, "
                f"durable record has {actual_profile!r}"
            )
        if local_mode:
            with _backtest_capacity_lock:
                local_active = _local_backtest_active_count(datetime.now(timezone.utc))
            if local_active >= _LOCAL_BACKTEST_CONCURRENCY_CAP:
                raise BacktestBatchCapacityDeferred(
                    "local backtest capacity is full "
                    f"({local_active}/{_LOCAL_BACKTEST_CONCURRENCY_CAP})"
                )
            return _persist_reserved_child(current)
        cap = _profile_admission_cap(profile)
        acquire = getattr(store, "acquire_backtest_profile_reservation", None)
        token: str | None = None
        if callable(acquire):
            token = acquire(
                profile,
                str(current.get("logical_backtest_job_id") or child_id),
                child_id,
            )
            if token is None:
                raise BacktestBatchCapacityDeferred(
                    f"backtest {profile} capacity is full (durable reservation unavailable)"
                )
            current["backtest_capacity_reservation"] = token
        with _backtest_capacity_lock:
            now = datetime.now(timezone.utc)
            occupied = sum(
                1
                for job in snapshot_backtest_jobs().values()
                if _occupies_backtest_capacity(job, now) and _backtest_profile(job) == profile
            )
        if occupied >= cap:
            if token is not None:
                release = getattr(store, "release_backtest_profile_reservation", None)
                if callable(release):
                    release(profile, token)
            raise BacktestBatchCapacityDeferred(
                f"backtest {profile} capacity is full ({occupied}/{cap})"
            )
        return _persist_reserved_child(
            current,
            {"backtest_capacity_reservation": token} if token is not None else None,
        )


def _admit_single_backtest_capacity(job_id: str, job: dict[str, Any]) -> Optional[int]:
    """Atomically admit one ordinary job against batch and ordinary slots."""

    profile = _backtest_profile(job)
    local_mode = _is_local_backtest_mode()
    with _admission_scan_lock(profile, local_mode=local_mode):
        try:
            _reserve_backtest_resource_job(job_id, job)
        except JobCapExceeded:
            return _profile_admission_cap(profile) + 1
        if local_mode:
            with _backtest_capacity_lock:
                _backtest_jobs[job_id] = job
                active = _local_backtest_active_count(datetime.now(timezone.utc))
                over_local_cap = active > _LOCAL_BACKTEST_CONCURRENCY_CAP
                if over_local_cap:
                    del _backtest_jobs[job_id]
            if over_local_cap:
                _release_backtest_capacity(job)
                return active
            return None
        store = _get_backtest_job_store()
        acquire = getattr(store, "acquire_backtest_profile_reservation", None)
        if callable(acquire) and not job.get("backtest_capacity_reservation"):
            token = acquire(
                profile,
                str(job.get("logical_backtest_job_id") or job_id),
                job_id,
            )
            if token is None:
                _release_backtest_capacity(job)
                return _profile_admission_cap(profile) + 1
            job["backtest_capacity_reservation"] = token
        cap = _profile_admission_cap(profile)
        with _backtest_capacity_lock:
            _backtest_jobs[job_id] = job
            now = datetime.now(timezone.utc)
            occupied = sum(
                1
                for active_job in snapshot_backtest_jobs().values()
                if _occupies_backtest_capacity(active_job, now)
                and _backtest_profile(active_job) == profile
            )
            over_cap = occupied > cap
            if over_cap:
                del _backtest_jobs[job_id]
        if over_cap:
            _release_backtest_capacity(job)
            return occupied
        return None


def _release_backtest_capacity(job: dict[str, Any]) -> None:
    _release_resource_job_from_meta(job)
    token = job.get("backtest_capacity_reservation")
    if not isinstance(token, str) or not token:
        return
    release = getattr(_get_backtest_job_store(), "release_backtest_profile_reservation", None)
    if callable(release):
        release(_backtest_profile(job), token)


def _initial_backtest_attempt(job: dict[str, Any]) -> dict[str, Any]:
    """Attach scheduler-owned logical/physical attempt state before dispatch."""
    profile = _backtest_profile(job)
    job_id = str(job["job_id"])
    now = datetime.now(timezone.utc).isoformat()
    return {
        **job,
        "logical_backtest_job_id": job_id,
        "active_attempt_job_id": job_id,
        "selected_memory_profile": profile,
        "backtest_attempts": [
            {
                "attempt_job_id": job_id,
                "attempt_number": 1,
                "memory_profile": profile,
                "status": "queued",
                "created_at": now,
            }
        ],
    }


def _schedule_backtest_oom_retry(
    worker_url: str,
    attempt: dict[str, Any],
    worker_record: dict[str, Any],
) -> bool:
    """Create and dispatch exactly one successor attempt after explicit Batch OOM.

    The physical attempt is terminalized in durable history before a fresh id is
    allocated.  No resource choice crosses the worker boundary: the retry row
    itself is the BatchRegistry authority.
    """
    from fastapi import HTTPException

    from rivus.backtest_memory_escalation import is_explicit_batch_oom, successor

    if not is_explicit_batch_oom(worker_record):
        return False
    current_profile = _backtest_profile(attempt)
    retry_profile = successor(current_profile)
    if retry_profile is None:
        return False
    store = _get_backtest_job_store()
    attempt_id = str(attempt["job_id"])
    logical_id = str(attempt.get("logical_backtest_job_id") or attempt_id)
    logical = store.load_backtest_meta(logical_id) or _backtest_jobs.get(logical_id)
    if not isinstance(logical, dict):
        raise RuntimeError(f"logical backtest {logical_id!r} disappeared during OOM retry")
    if logical.get("active_attempt_job_id") != attempt_id:
        return True
    # A set-once terminal claim makes overlapping reconcilers harmless.  The
    # logical record remains queued while the replacement physical attempt runs.
    if not store.cas_claim_backtest_retry(attempt_id, f"oom-retry:{attempt_id}"):
        return True
    _release_backtest_capacity(attempt)
    retry_id = (
        f"{logical_id}-r{len(logical.get('backtest_attempts') or []) + 1}-{uuid.uuid4().hex[:6]}"
    )
    now = datetime.now(timezone.utc).isoformat()
    attempts = list(logical.get("backtest_attempts") or [])
    for item in attempts:
        if isinstance(item, dict) and item.get("attempt_job_id") == attempt_id:
            item.update(
                {
                    "status": "failed",
                    "finished_at": now,
                    "batch_status_reason": worker_record.get("batch_status_reason"),
                    "batch_container_reason": worker_record.get("batch_container_reason"),
                }
            )
            break
    else:
        attempts.append(
            {
                "attempt_job_id": attempt_id,
                "attempt_number": len(attempts) + 1,
                "memory_profile": current_profile,
                "status": "failed",
                "finished_at": now,
            }
        )
    attempts.append(
        {
            "attempt_job_id": retry_id,
            "attempt_number": len(attempts) + 1,
            "memory_profile": retry_profile,
            "status": "queued",
            "created_at": now,
        }
    )
    updated_logical = {
        **logical,
        "status": "queued",
        "active_attempt_job_id": retry_id,
        "selected_memory_profile": retry_profile,
        "escalation_reason": "explicit_aws_batch_oom",
        "retry_job_id": retry_id,
        "backtest_attempts": attempts,
        "error": None,
        "updated_at": now,
    }
    retry = {
        **attempt,
        "job_id": retry_id,
        "status": "queued",
        "backtest_memory_profile": retry_profile,
        "selected_memory_profile": retry_profile,
        "logical_backtest_job_id": logical_id,
        "active_attempt_job_id": retry_id,
        "attempt_number": len(attempts),
        "created_at": now,
        "finished_at": None,
        "error": None,
        "result": None,
    }
    # Persist the retry before admission/transport so BatchRegistry can only
    # read a durable, server-created tier.
    _backtest_jobs[logical_id] = updated_logical
    if _admit_single_backtest_capacity(retry_id, retry) is not None:
        # Admission contention is not a terminal failure. Keep the fresh,
        # immutable retry attempt durable but explicitly out of capacity counts
        # until the recovery scheduler retries its submission.
        retry["backtest_admission_pending"] = True
        _backtest_jobs[retry_id] = retry
        _schedule_pending_backtest_retry(worker_url, retry_id)
        return True
    owner = str(retry.get("user_id") or "")
    if not owner:
        raise RuntimeError("backtest retry is missing owner")
    from rivus.server import _dispatch_to_worker

    try:
        _dispatch_to_worker(worker_url, retry_id, "backtest", backtest_user_id=owner)
    except (HTTPException, RuntimeError) as exc:
        # The physical attempt was persisted before transport but has not
        # crossed a confirmed worker boundary. Release its reservation and let
        # the scheduler retry the same physical id instead of terminalizing the
        # logical backtest (or leaking its scarce tier forever).
        logger.warning(
            "backtest.oom_retry_dispatch_deferred",
            extra={"job_id": retry_id, "error": str(exc)},
        )
        _release_backtest_capacity(retry)
        retry = {
            **retry,
            "backtest_admission_pending": True,
            "backtest_capacity_reservation": None,
        }
        _backtest_jobs[retry_id] = retry
        _schedule_pending_backtest_retry(worker_url, retry_id)
        return True
    _start_backtest_reconciler(worker_url, retry_id)
    worldview_id = retry.get("worldview_id")
    if isinstance(worldview_id, str) and worldview_id:
        from rivus.backtest_memory_profile import raise_preference_floor
        from rivus.server import _get_user_store

        raise_preference_floor(_get_user_store(owner), worldview_id, retry_profile)
    return True


def _schedule_pending_backtest_retry(worker_url: str, retry_id: str) -> None:
    """Re-attempt a profile-capped retry without replaying its logical job."""

    def retry() -> None:
        store = _get_backtest_job_store()
        pending = store.load_backtest_meta(retry_id)
        if not isinstance(pending, dict) or pending.get("backtest_admission_pending") is not True:
            return
        logical_id = str(pending.get("logical_backtest_job_id") or "")
        logical = store.load_backtest_meta(logical_id) if logical_id else None
        if not isinstance(logical, dict) or logical.get("active_attempt_job_id") != retry_id:
            return
        candidate = {**pending, "backtest_admission_pending": False}
        if _admit_single_backtest_capacity(retry_id, candidate) is not None:
            _backtest_jobs[retry_id] = pending
            _schedule_pending_backtest_retry(worker_url, retry_id)
            return
        from rivus.server import _dispatch_to_worker

        try:
            _dispatch_to_worker(
                worker_url,
                retry_id,
                "backtest",
                backtest_user_id=str(candidate["user_id"]),
            )
        except Exception as exc:  # noqa: BLE001 - requeue after a transport failure.
            logger.warning(
                "backtest.pending_retry_dispatch_deferred",
                extra={"job_id": retry_id, "error": str(exc)},
            )
            _release_backtest_capacity(candidate)
            _backtest_jobs[retry_id] = {
                **pending,
                "backtest_admission_pending": True,
                "backtest_capacity_reservation": None,
            }
            _schedule_pending_backtest_retry(worker_url, retry_id)
            return
        _start_backtest_reconciler(worker_url, retry_id)

    timer = threading.Timer(1.0, retry)
    timer.daemon = True
    timer.start()


def _runtime_observability_from_worker_record(
    worker_record: Dict[str, Any] | None,
) -> RuntimeObservability | None:
    """Return sanitized Batch/local runtime evidence, or None when absent.

    PM-batch-worker-crash-a117: ``AwsBatchRegistry._to_record`` already produces
    ``runtime_observability`` (batch_job_id + per-attempt log_stream). The
    reconciler used to drop it at the terminal write, so child Dynamo rows had
    no ARN and CloudWatch queries keyed on the rivus child_id found nothing.
    """
    if not isinstance(worker_record, dict):
        return None
    raw = worker_record.get("runtime_observability")
    if not isinstance(raw, dict):
        return None
    sanitized = sanitize_runtime_observability(raw)
    if sanitized.get("runtime") == "unavailable":
        return None
    return sanitized


def _backtest_terminal_updates(
    *,
    final_status: str,
    result: Optional[Dict[str, Any]],
    error: Optional[str],
    finished_at: str,
    checkpoint_fields: Optional[Dict[str, Any]] = None,
    runtime_observability: RuntimeObservability | None = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Single terminal-payload builder for every backtest finalize site.

    RV-terminal-write-settlement-0afd owns the eventual redesign of this family.
    Until then, every writer that HAS a worker_record must go through here so
    ``runtime_observability`` cannot be persisted on the attempt and omitted on
    the logical/child row (the #1659 shape).
    """
    updates: Dict[str, Any] = {
        "status": final_status,
        "result": result,
        "error": error,
        "finished_at": finished_at,
    }
    if checkpoint_fields:
        updates.update(checkpoint_fields)
    if runtime_observability is not None:
        updates["runtime_observability"] = runtime_observability
    if extra:
        updates.update(extra)
    return updates


def _compose_worker_failure_error(
    worker_status: str,
    exit_code: object,
    worker_record: Dict[str, Any],
    log_tail: str,
) -> str:
    """Batch classification first, log tail last — never ``or``.

    ``worker_record["error"]`` on the Batch path is the container reason
    (e.g. ``Essential container in task exited``). The Python exception lives
    in the log tail. Using ``tail or batch_reason`` discarded the Batch reason
    whenever any tail existed, and discarded the traceback whenever the tail
    fetch missed. Keep both, de-duplicated.
    """
    header = f"Worker reported '{worker_status}' (exit_code={exit_code})"
    batch_reason = str(worker_record.get("error") or "").strip()
    tail = (log_tail or "").strip()
    parts = [header]
    if batch_reason:
        parts.append(batch_reason)
    if tail and tail != batch_reason:
        parts.append(tail)
    return "\n".join(parts)


def _finalize_retry_attempt(
    attempt: dict[str, Any],
    *,
    final_status: str,
    result: Optional[dict[str, Any]],
    error: Optional[str],
    finished_at: str,
    checkpoint_fields: dict[str, Any],
    runtime_observability: RuntimeObservability | None = None,
) -> bool:
    """Finalize a physical retry through its deterministic logical child/job.

    Daily coordinators own the deterministic logical child id.  A retry has a
    fresh physical id, so it must never be handed directly to the parent
    coordinator: doing so would make the first OOM look terminal or advance a
    different child.  This mirrors the retry outcome onto the logical row and
    advances exactly that row once.
    """
    attempt_id = str(attempt["job_id"])
    logical_id = str(attempt.get("logical_backtest_job_id") or attempt_id)
    if logical_id == attempt_id:
        return False
    store = _get_backtest_job_store()
    # One conditional write for the attempt row's claim + status, same
    # invariant as every other terminal write: a burned marker on a row that
    # stayed non-terminal is unrepairable, because the claim is set-once.
    persisted_attempt = store.conditional_terminalize_backtest(
        attempt_id,
        _backtest_terminal_updates(
            final_status=final_status,
            result=result,
            error=error,
            finished_at=finished_at,
            checkpoint_fields=checkpoint_fields,
            runtime_observability=runtime_observability,
        ),
        f"retry-final:{attempt_id}",
    )
    if persisted_attempt is None or persisted_attempt.get("status") != final_status:
        return True
    _release_backtest_capacity(attempt)
    # Persisted fields win; the in-hand attempt supplies identity and
    # in-memory-only keys (logs) the durable row does not carry.
    physical_final = {**attempt, **persisted_attempt}
    dict.__setitem__(_backtest_jobs, attempt_id, physical_final)
    _invalidate_backtest_job_views()
    mirror_attempt_terminal_to_logical(
        physical_final,
        final_status=final_status,
        result=result,
        error=error,
        finished_at=finished_at,
        checkpoint_fields=checkpoint_fields,
        recorded_by_suffix="retry",
        runtime_observability=runtime_observability,
    )
    return True


def mirror_attempt_terminal_to_logical(
    attempt: dict[str, Any],
    *,
    final_status: str,
    result: Optional[dict[str, Any]] = None,
    error: Optional[str] = None,
    finished_at: str,
    checkpoint_fields: Optional[dict[str, Any]] = None,
    recorded_by_suffix: str,
    runtime_observability: RuntimeObservability | None = None,
) -> Optional[dict[str, Any]]:
    """Mirror a physical attempt's terminal outcome onto its logical job row.

    Durable-identity invariant (ADR-181): **a physical attempt's status is
    never the logical job's status**. ``logical_backtest_job_id`` names the
    stable job a user/coordinator asked for; ``active_attempt_job_id`` names
    the one physical execution currently allowed to speak for it;
    ``backtest_attempts`` is the append-only history. A terminal write to an
    attempt row therefore does NOT terminalize the job — the job stays
    non-terminal (pinned ``queued``/``running``, holding its admission slot,
    invisible to every reaper that only reads ``status``) until something
    mirrors the outcome across. This is that something, and it is the ONLY
    writer of logical ``status`` outside the reconciler's own single-row case.

    Returns the finalized logical row, or ``None`` when there is nothing to
    mirror: the attempt IS the logical row (no retry ever happened), the
    logical row is already terminal, the caller's attempt has been superseded
    by a newer one, or the terminal CAS was lost to a concurrent writer.

    Also releases the logical row's admission reservation and clears the
    token: the OOM-retry path releases only the *attempt*'s slot, so without
    this the logical row's own reservation is held for as long as its status
    stays non-terminal — and
    ``_reclaim_terminal_backtest_admission_slots_tick`` only reclaims from
    terminal holders, so "non-terminal forever" means "leaked forever".

    Shaped as a single chokepoint so the deferred redesign (logical status
    DERIVED from ``backtest_attempts`` rather than independently written) can
    replace this body with a ``terminalize_backtest()`` that recomputes rather
    than mirrors, without touching any call site.
    """
    attempt_id = str(attempt["job_id"])
    logical_id = str(attempt.get("logical_backtest_job_id") or attempt_id)
    if logical_id == attempt_id:
        return None
    store = _get_backtest_job_store()
    logical = store.load_backtest_meta(logical_id) or _backtest_jobs.get(logical_id)
    if not isinstance(logical, dict):
        raise RuntimeError(f"logical backtest {logical_id!r} disappeared during finalization")
    if logical.get("status") in _WORKER_TERMINAL:
        return None
    active = logical.get("active_attempt_job_id")
    if active is not None and active != attempt_id:
        # A superseded attempt's late terminal write. Mirroring it would
        # terminalize the job from a stale outcome AND null the pointer to the
        # genuinely-active attempt, whose own terminal write would then no-op
        # on the guard above — losing the real result. The chokepoint checks
        # this once rather than asking six callers to reason it out forever.
        logger.info(
            "backtest.attempt_terminal_mirror_superseded",
            extra={
                "job_id": logical_id,
                "attempt_job_id": attempt_id,
                "active_attempt_job_id": active,
            },
        )
        return None
    extra_fields = dict(checkpoint_fields or {})
    attempts = list(logical.get("backtest_attempts") or [])
    for item in attempts:
        if isinstance(item, dict) and item.get("attempt_job_id") == attempt_id:
            item.update({"status": final_status, "finished_at": finished_at, "error": error})
            break
    _release_backtest_capacity(logical)
    terminal_updates = _backtest_terminal_updates(
        final_status=final_status,
        result=result,
        error=error,
        finished_at=finished_at,
        checkpoint_fields=extra_fields,
        runtime_observability=runtime_observability,
        extra={
            "active_attempt_job_id": None,
            "backtest_attempts": attempts,
            "backtest_admission_pending": False,
            "backtest_capacity_reservation": None,
        },
    )
    recorded_by = f"{socket.gethostname()}:{os.getpid()}:{recorded_by_suffix}:{final_status}"
    # ONE conditional write claims the marker and persists the status together,
    # for batch children and standalone jobs alike. The previous standalone
    # branch claimed the marker first and persisted after; a failure between
    # the two burned the set-once marker onto a row that stayed non-terminal,
    # which no later reader could repair because the CAS refuses forever. That
    # stranded 51 rows on 2026-08-12 (see conditional_terminalize_backtest).
    persisted = store.conditional_terminalize_backtest(logical_id, terminal_updates, recorded_by)
    if persisted is None:
        logger.info(
            "backtest.attempt_terminal_mirror_cas_lost",
            extra={"job_id": logical_id, "attempt_job_id": attempt_id},
        )
        return None
    if persisted.get("status") != final_status:
        # Already terminal by another route: the store returns the existing row
        # UNCHANGED rather than None, so "not None" alone does not mean this
        # caller won. The dispatch below keys off ``final_status`` (this
        # caller's intent), so without this guard an interrupted-mirror would
        # fire the FAILURE registry sync against a row that actually completed,
        # reverting a strategy's lifecycle from a successful backtest. The
        # top-of-function terminal pre-check cannot cover this: it reads
        # without ``consistent=True``, so a concurrent winner can land between
        # that stale read and this write.
        # Skipping the dispatch below cannot strand a batch parent: whichever
        # writer actually won always advances it — either _reconcile_backtest_job's
        # batch branch, which re-checks and advances even on a lost CAS, or another
        # mirror call, whose happy path advances. Same invariant the
        # ``persisted is None`` branch above relies on.
        logger.info(
            "backtest.attempt_terminal_mirror_already_terminal",
            extra={
                "job_id": logical_id,
                "attempt_job_id": attempt_id,
                "recorded_status": persisted.get("status"),
                "attempted_status": final_status,
            },
        )
        return persisted
    logical_final = persisted
    if logical_final.get("parent_batch_id"):
        # dict.__setitem__ bypasses _PersistingDict's write-through: the
        # conditional write above already owns the durable row, and a
        # write-through here would clobber it with an unconditional replace.
        dict.__setitem__(_backtest_jobs, logical_id, logical_final)
        _invalidate_backtest_job_views()
        _advance_backtest_batch_for_child(logical_final)
    else:
        dict.__setitem__(_backtest_jobs, logical_id, logical_final)
        _invalidate_backtest_job_views()
        if final_status == "completed":
            _sync_strategy_registry_backtest_result(logical_final)
        else:
            _sync_strategy_registry_backtest_failure(logical_final)
    logger.info(
        "backtest.attempt_terminal_mirrored",
        extra={
            "job_id": logical_id,
            "attempt_job_id": attempt_id,
            "status": final_status,
            "source": recorded_by_suffix,
        },
    )
    return logical_final


def _trunc(s: str, n: int = 120) -> str:
    """Truncate ``s`` to ``n`` chars with an ellipsis suffix when longer."""
    return s[:n] + ("…" if len(s) > n else "")


_LOG_REDACT_KEYS = frozenset(
    {
        "api_key",
        "alpha_family_code",
        "authorization",
        "credential",
        "password",
        "secret",
        "token",
    }
)


def _is_sensitive_log_key(key: str | None) -> bool:
    if key is None:
        return False
    normalized = key.lower()
    return any(fragment in normalized for fragment in _LOG_REDACT_KEYS)


def _redact_log_value(value: Any) -> Any:
    if isinstance(value, dict):
        redacted: dict[Any, Any] = {}
        for key, item in value.items():
            if _is_sensitive_log_key(str(key)):
                redacted[key] = "<redacted>"
            else:
                redacted[key] = _redact_log_value(item)
        return redacted
    if isinstance(value, list):
        return [_redact_log_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_log_value(item) for item in value)
    return value


def _format_tool_arg_for_log(name: str | None, value: Any) -> str:
    if _is_sensitive_log_key(name):
        return f"{name}=<redacted>"
    rendered = _redact_log_value(value)
    return f"{name}={rendered}" if name is not None else str(rendered)


def _format_tool_args_for_log(
    fn: Callable[..., Any],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> str:
    try:
        bound = inspect.signature(fn).bind_partial(*args, **kwargs)
    except TypeError:
        all_args = [_format_tool_arg_for_log(None, a) for a in args] + [
            _format_tool_arg_for_log(k, v) for k, v in kwargs.items()
        ]
        return _trunc(", ".join(all_args))
    all_args = [_format_tool_arg_for_log(name, value) for name, value in bound.arguments.items()]
    return _trunc(", ".join(all_args))


F = TypeVar("F", bound=Callable[..., str])


def _log_tool(fn: F) -> F:
    """Decorator that emits DEBUG entry/exit logs for public MCP tool functions.

    - Entry: function name + a short, truncated summary of args/kwargs.
    - Exit: ``status`` parsed from the ADR-031 ``{"ok": ...}`` envelope (via
      ``_status_from_result``) + elapsed milliseconds. Unparseable results
      fall back to ``status="?"`` so the wrapper never masks the underlying
      tool behaviour. The exit log is emitted via ``try/finally`` so it always
      fires, even when ``fn`` raises.
    """

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> str:
        args_str = _format_tool_args_for_log(fn, args, kwargs)
        logger.debug("mcp.%s enter: %s", fn.__name__, args_str)
        t0 = time.monotonic()
        status = "raised"
        try:
            result = fn(*args, **kwargs)
            status = _status_from_result(result)
            return result
        finally:
            elapsed_s = time.monotonic() - t0
            elapsed_ms = elapsed_s * 1000
            logger.debug(
                "mcp.%s exit: status=%s elapsed=%.1fms",
                fn.__name__,
                status,
                elapsed_ms,
            )
            # Prometheus observability — recorded after the log so a
            # misbehaving instrument can never swallow the log line.
            # ``record_mcp_call`` is best-effort (try/except internally),
            # so observability failures never escape the wrapper.
            record_mcp_call(fn.__name__, status, elapsed_s)

    return wrapper  # type: ignore[return-value]


def _validate_strategy_id(
    strategy_id: str,
    user_id: Optional[str] = None,
    worldview_id: Optional[str] = None,
) -> Optional[str]:
    if not strategy_id:
        return _error_response(ErrorCode.INVALID_REQUEST, "strategy_id is required")
    effective_user_id = (user_id or _session_user_id()).strip()
    if not effective_user_id:
        return _error_response(
            ErrorCode.AUTH_REQUIRED, "Strategy catalog requires an authenticated user session"
        )
    if resolve_for_session(effective_user_id, strategy_id, worldview_id=worldview_id) is None:
        return _error_response(
            ErrorCode.NOT_FOUND, f"Strategy '{strategy_id}' not found in worldview catalog"
        )
    return None


def _strategy_class_for_id(strategy_id: str, worldview_id: Optional[str] = None):
    user_id = _session_user_id()
    return resolve_class_for_session(user_id, strategy_id, worldview_id=worldview_id)


def _parse_date(date_str: str) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(date_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return dt
    except (ValueError, TypeError):
        return None


def _validate_params_against_bounds(
    param_dict: dict, strategy_id: str, worldview_id: Optional[str] = None
) -> Optional[str]:
    """Validate parameter values against strategy tunable parameter bounds.

    When ``worldview_id`` is supplied the strategy class is resolved against
    that worldview; when it is ``None`` resolution falls back to the user's
    active worldview, preserving the historical behaviour.

    Returns an error JSON string if validation fails, None if all params are valid.
    """
    cls = _strategy_class_for_id(strategy_id, worldview_id=worldview_id)
    if cls is None:
        return _error_response(
            ErrorCode.NOT_FOUND, f"Strategy '{strategy_id}' not found in worldview catalog"
        )
    if not hasattr(cls, "get_tunable_parameters"):
        return None

    try:
        instance = cls(params={})
        tunable = instance.get_tunable_parameters()
    except Exception:
        return None

    violations = []
    for pname, pvalue in param_dict.items():
        if pname not in tunable:
            continue
        prange = tunable[pname]
        if isinstance(prange, tuple) and len(prange) >= 2:
            if isinstance(prange[0], bool):
                if pvalue not in prange:
                    violations.append(f"'{pname}' must be one of {list(prange)}, got {pvalue}")
            elif isinstance(prange[0], (int, float)):
                lo, hi = prange[0], prange[1]
                if isinstance(pvalue, (int, float)) and not (lo <= pvalue <= hi):
                    violations.append(f"'{pname}' must be between {lo} and {hi}, got {pvalue}")
        elif isinstance(prange, list):
            if pvalue not in prange:
                violations.append(f"'{pname}' must be one of {prange}, got {pvalue}")

    if violations:
        joined = "; ".join(violations)
        return _error_response(ErrorCode.INVALID_REQUEST, f"Parameter validation failed: {joined}")
    return None


# ---------------------------------------------------------------------------
# Tool: get_strategies
# ---------------------------------------------------------------------------


@_log_tool
def get_strategies() -> str:
    """Return an empty strategy surface while strategy workflows are disabled."""
    return ok_envelope({"strategies": [], "count": 0, "note": _STRATEGIES_DISABLED_NOTE})


# ---------------------------------------------------------------------------
# Tool: get_user_strategies
# ---------------------------------------------------------------------------


@_log_tool
def get_user_strategies() -> str:
    """Return an empty deployed-strategy surface while strategies are disabled."""
    return ok_envelope({"strategies": [], "count": 0, "note": _STRATEGIES_DISABLED_NOTE})


# ---------------------------------------------------------------------------
# Tool: get_strategy_params
# ---------------------------------------------------------------------------


@_log_tool
def get_strategy_params(strategy_id: str) -> str:
    """Reject strategy parameter lookup while strategies are disabled."""
    return _error_response(ErrorCode.INTERNAL_ERROR, _STRATEGIES_DISABLED_NOTE)


# ---------------------------------------------------------------------------
# Tool: configure_strategy
# ---------------------------------------------------------------------------


@_log_tool
def configure_strategy(strategy_id: str, params: str) -> str:
    """Reject strategy config generation while strategies are disabled."""
    return _error_response(ErrorCode.INTERNAL_ERROR, _STRATEGIES_DISABLED_NOTE)


# ---------------------------------------------------------------------------
# Backtest worker (runs in thread pool)
# ---------------------------------------------------------------------------

# Reconciler tuning. The compute worker is polled at this cadence until it
# reports a terminal status. ``max_unreachable`` consecutive failed polls or
# the wall-clock ceiling mark the job failed so a thread can never loop
# forever. The tolerated outage is ``(max_unreachable - 1) * poll_interval_s``
# — the loop sleeps only *between* failed polls, not after the last one — so
# ``max_unreachable`` is derived from ``_RECONCILE_UNREACHABLE_BUDGET_S`` below
# rather than hand-tuned: the count alone is meaningless without the interval,
# and a duration-based budget survives future retuning of the interval without
# silently shrinking the tolerated outage (see ADR-149).
#
# The ceiling must stay above the compute worker's own pod active deadline for
# backtest/tune jobs
# (``rivus.worker.job_deadlines.BACKTEST_ROLLING_UNIVERSE_DEADLINE_SECONDS``,
# 14400s as of the 2026-07-12 rolling-universe deadline raise) — otherwise the
# reconciler gives up and reports "failed" while the worker subprocess is
# still legitimately running, mislabeling an in-progress job as timed out
# (reproduced 2026-07-29 on job 8d33f8cc: a 9-day 1s-frequency backtest was
# reported "Reconciler timed out after 3600s" with zero captured logs while
# still inside the worker's real 14400s budget). 300s margin above 14400s
# covers polling cadence and worker status-write latency near the deadline
# boundary, derived via ``job_deadlines.poll_ceiling_for`` (single source of
# truth for the deadline; the margin is still chosen per call site). All are
# overridable per-call for fast, deterministic tests.
_RECONCILE_POLL_INTERVAL_S = 5.0
# Outage-budget floor: an observed real ECS compute-worker redeploy took ~210s;
# >=300s gives margin so a routine redeploy is ridden out, not terminal-failed.
_RECONCILE_UNREACHABLE_BUDGET_S = 300.0
# Derived so the tolerated outage, (n-1)*poll_interval_s, is >= the budget by
# construction. The "+1" accounts for the loop's own off-by-one (n polls, n-1
# sleeps): ceil(budget/interval) sleeps requires ceil(budget/interval)+1 polls.
_RECONCILE_MAX_UNREACHABLE = (
    math.ceil(_RECONCILE_UNREACHABLE_BUDGET_S / _RECONCILE_POLL_INTERVAL_S) + 1
)
_RECONCILE_MAX_WALL_SECONDS = poll_ceiling_for("backtest", margin_seconds=300)
# When the worker reports ``completed`` the job-scoped result summary is read
# from the eventually-consistent DynamoDB result store (ADR-025). A read that
# comes back empty (missing subdir in meta, or the summary not yet visible) is
# retried with a bounded backoff before the job is declared terminal, so a
# transient read miss on a genuinely successful run is never mapped to a
# terminal ``failed`` (the false-failed bug). All overridable per-call for
# fast, deterministic tests.
_RECONCILE_RESULT_READ_MAX_ATTEMPTS = 6
_RECONCILE_RESULT_READ_BACKOFF_S = 1.0
# Worker terminal-status set — mirrors ``_worker_log_sse_generator`` in
# rivus/server.py so the reconciler and SSE poller agree on what "done" means.
# "completed_with_gaps" (ADR-154) is an independent backtest batch parent's
# partial-success terminal status — terminal, never cancellable/still-active.
_WORKER_TERMINAL = {"completed", "failed", "interrupted", "cancelled", "completed_with_gaps"}


def _parse_backtest_summary(
    subdir: str,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Read the job-scoped backtest summary from the result store and map it.

    Returns ``(result_dict, None)`` on success or ``(None, error_message)`` when
    no summary exists under the scope or it is neither a valid P&L summary
    (has ``sharpe_ratio``) NOR a valid alpha-only summary (has the IC fields the
    alpha-eval writer emits). Fail loud — no fabricated all-None metrics.

    Two summary shapes are accepted:
      * Full P&L backtest (``report_writer.print_and_save_results``): has
        ``sharpe_ratio`` plus drawdown/return/trade fields.
      * Alpha-only evaluation (``report_writer.print_and_save_alpha_only``):
        has NO ``sharpe_ratio`` but carries ``evaluate_alpha_only`` true and IC
        metrics (``mean_ic``/``peak_ic``/``peak_ir``/``ic_by_horizon`` …). A
        worker-dispatched alpha-eval job must NOT be falsely failed for lacking
        ``sharpe_ratio``.

    Stats are read EXCLUSIVELY through the DynamoDB-backed
    ``BacktestResultStore`` (ADR-025). ``subdir`` (the result scope persisted on
    the child meta at dispatch by the worker) is REQUIRED: its first segment is
    the owning user whose partition holds the summary, and it narrows the lookup
    to the newest entry whose ``result_key`` starts with
    ``backtest_results/{subdir}/``. Because each scope is UNIQUE to one job — a
    standalone job scopes to its own ``job_id`` and an independent batch child
    scopes to its own ``child_id`` (a stateful batch scopes its final canonical
    result to the parent id, which only one child emits) — this prefix read
    returns only THIS job's own summary and can never cross-attribute a sibling's
    metrics. There is no user-less partition — a job with no owning user in its
    scope cannot be read (the caller fails the job loudly instead).
    """
    from flow_framework.v3.paths import get_backtest_result_store
    from flow_framework.v3.storage.user_partition import require_owner_user_id

    # The completed path always passes the job-scoped subdir
    # ({user_id}/{worldview_id}/{job_id}); its first segment is the owning user,
    # whose partition holds the summary (ADR-025). ``require_owner_user_id``
    # fails loud if the scope carries no owner.
    owner_user_id = require_owner_user_id(subdir, None)
    store = get_backtest_result_store(user_id=owner_user_id)
    prefix = f"backtest_results/{subdir}/"
    summary = store.latest_for_result_prefix(prefix)
    if summary is None:
        return None, f"No backtest summary found under {prefix}"

    from rivus.backtest_result_projection_adapter import project_backtest_result_summary

    result = project_backtest_result_summary(summary)
    if result is None:
        # Neither a valid P&L summary nor a valid alpha-only summary — fail
        # loudly rather than fabricating a "completed" job with all-None
        # metrics.
        return None, (
            f"backtest summary at {summary.get('result_key')} is neither a valid "
            f"backtest summary (missing 'sharpe_ratio') nor an alpha-only summary "
            f"(missing IC fields)"
        )
    return result, None


def _run_backtest_worker(job_id: str) -> None:
    """Execute a backtest in a background thread.

    Captures stdout+stderr line-by-line into ``_backtest_jobs[job_id]["logs"]``
    so that SSE clients can stream progress. Stderr is merged into stdout via
    ``stderr=subprocess.STDOUT``.
    """
    run_backtest_worker(
        job_id=job_id,
        backtest_jobs=_backtest_jobs,
        persist_backtest_job=_persist_backtest_job,
        config_builder=_build_backtest_config,
        read_result=lambda job, owner_user_id: read_last_strategy_backtest_result(
            owner_user_id,
            job.strategy_id,
        ),
        repo_root=_REPO_ROOT,
        python_executable=_PYTHON,
        popen=subprocess.Popen,
        tempdir_factory=tempfile.mkdtemp,
    )
    _sync_strategy_registry_backtest_result(_backtest_jobs.get(job_id))


def _build_backtest_config(job: BacktestJobRecord, owner_user_id: str) -> dict[str, Any]:
    ov = job.config_overrides
    from rivus.mcp.backtest_worker_core import (
        DEFAULT_FEES_BPS,
        apply_worldview_backtest_params,
        launcher_engine_overrides,
        require_backtest_engine_fields,
    )

    config = {
        "mode": "backtest",
        "strategy_name": job.strategy_id,
        "instruments": ov.get("instruments", []),
        "initial_capital": job.initial_capital,
        "backtest_start": job.start_date,
        "backtest_end": job.end_date,
        # Owning user for result persistence (ADR-025). The CLI subprocess
        # reads this from config.user_id since this inline path sets no
        # job-scoped backtest_results_subdir.
        "user_id": owner_user_id,
        "strategy_runtime_id": job.job_id,
    }
    for k, v in ov.items():
        config.setdefault(k, v)
    # EXCHANGE: derive from the instrument prefixes rather than silently defaulting
    # to OKX (see rivus.worker.runner._backtest_config and
    # flow_framework.v3.data.backtest_exchange). A caller override (merged above)
    # wins. Derivation runs only for a concrete universe; a genuinely missing
    # exchange is caught loudly by V3Config.validate, never defaulted.
    if "exchange" not in config and config.get("instruments"):
        from flow_framework.v3.data.backtest_exchange import derive_backtest_exchange

        config["exchange"] = derive_backtest_exchange(config["instruments"])
    # FREQUENCY: the single canonical resolver (RV-backtest-freq-f45d) —
    # config_overrides -> variant param_overrides (incl. the implicit 1:1 variant,
    # resolved here since the in-process path has no pre-loaded runtime) ->
    # worldview bar_frequency, failing loud instead of silently defaulting to "1h".
    from rivus.strategy_registry_service import (
        resolve_backtest_frequency,
        resolve_runtime_config_params,
    )

    primary_frequency, bar_frequencies = resolve_backtest_frequency(
        owner_user_id,
        config_overrides=ov,
        runtime_config_params=resolve_runtime_config_params(
            owner_user_id,
            worldview_id=ov.get("worldview_id"),
            strategy_id=job.strategy_id,
            variant_id=ov.get("variant_id"),
        ),
        worldview_id=ov.get("worldview_id"),
    )
    config["primary_frequency"] = primary_frequency
    config["bar_frequencies"] = bar_frequencies
    # FEES: caller value (merged above) > worldview fee_taker_bps > venue-neutral
    # default. ``apply_worldview_backtest_params`` fills ONLY the fee from the
    # worldview record — frequency is owned by the resolver above.
    worldview_id = ov.get("worldview_id")
    _wv_detail = None
    if worldview_id:
        from rivus.worldviews import load_worldview_detail

        _wv_detail = load_worldview_detail(worldview_id, user_id=owner_user_id)
    apply_worldview_backtest_params(config, _wv_detail)
    config.setdefault("fees_bps", DEFAULT_FEES_BPS)
    # slippage_bps / max_historical_bars / limit_order_ttl_bars: engine sim params
    # with no strategy/worldview source, from the single named launcher source.
    for k, v in launcher_engine_overrides().items():
        config.setdefault(k, v)
    require_backtest_engine_fields(config)
    return config


# ---------------------------------------------------------------------------
# Worker-dispatched backtest reconciler
# ---------------------------------------------------------------------------
#
# Backtests dispatched to the compute worker are fire-and-forget at the HTTP
# layer: ``_dispatch_to_worker`` POSTs the job and returns, and the worker is a
# separate process that cannot mutate the server's in-memory ``_backtest_jobs``.
# Without a reconciler the job stays ``queued`` forever. This server-side daemon
# thread polls the worker's ``GET /jobs/{job_id}`` until a terminal status, then
# writes the same terminal state the old inline ``_run_backtest_worker`` wrote
# (status / result / error / finished_at + orchestrator + persist mirrors). The
# worker stays dumb — no callback/webhook back to the server.


def _poll_worker_job_status(worker_url: str, job_id: str) -> Dict[str, Any]:
    """GET {worker_url}/jobs/{job_id} → parsed JSON. Raises ``httpx.HTTPError``.

    Network call, so try/except is only at the caller's poll loop (it counts a
    raised error toward the unreachable budget). A non-200 response is also
    treated as unreachable by raising via ``raise_for_status``.
    """
    resp = _mcp_http_get(
        f"{worker_url}/jobs/{job_id}",
        headers=_internal_worker_headers(),
        timeout=5.0,
    )
    resp.raise_for_status()
    return resp.json()


def _fetch_worker_log_tail(worker_url: str, job_id: str) -> str:
    """Best-effort log tail used only to enrich a failure ``error`` message.

    Never used to fabricate success. Returns an empty string if the worker is
    unreachable — the failure message degrades gracefully to the exit code.
    """
    try:
        resp = _mcp_http_get(
            f"{worker_url}/jobs/{job_id}/logs",
            headers=_internal_worker_headers(),
            params={"tail": 40},
            timeout=5.0,
        )
        if resp.status_code != 200:
            logger.debug(
                "backtest.reconcile.log_tail_unavailable",
                extra={"job_id": job_id, "http_status": resp.status_code},
            )
            return ""
        return resp.text[-2000:]
    except httpx.HTTPError as exc:
        logger.debug(
            "backtest.reconcile.log_tail_unavailable",
            extra={"job_id": job_id, "error": str(exc)},
        )
        return ""


def _read_completed_backtest_result(
    job_id: str,
    *,
    max_attempts: int,
    backoff_s: float,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Read a worker-``completed`` job's result summary with bounded retries.

    The result store is eventually consistent (ADR-025): immediately after the
    worker reports ``completed`` the job-scoped summary — or even the job-scoped
    subdir persisted in the backtest meta — may not yet be visible to the
    process running the reconciler. Retrying with a bounded backoff lets a
    genuinely successful run resolve instead of being mapped to a terminal
    ``failed`` on a transient read miss (the false-failed bug this closes).

    Returns ``(result, None)`` once the summary is readable, or
    ``(None, reason)`` when the bounded budget is exhausted. ``reason`` records
    the true ambiguity (result unreadable after N attempts) and is distinct from
    an engine/parse failure so callers can tell "the run failed" from "we could
    not read the result of a run the worker said completed".

    ``_parse_backtest_summary`` is NEVER called without a job-scoped subdir — a
    missing subdir is itself an unreadable-retry reason, never a root scan.
    When the durable stamp is missing but the job's identity fields are present,
    reconstruct the exact worker scope via
    ``resolve_backtest_results_subdir_from_meta`` and heal the meta row.
    """
    from rivus.worker.runner import resolve_backtest_results_subdir_from_meta

    last_reason: Optional[str] = None
    for attempt in range(1, max_attempts + 1):
        meta = _get_backtest_job_store().load_backtest_meta(job_id)
        subdir: Optional[str] = None
        if meta:
            subdir = resolve_backtest_results_subdir_from_meta(meta, job_id)
            if subdir and meta.get("backtest_results_subdir") != subdir:
                # Heal a lost/missing stamp so later readers and terminal writes
                # see the immutable identity field.
                _get_backtest_job_store().update_backtest_meta(
                    job_id, {"backtest_results_subdir": subdir}
                )
                in_memory = _backtest_jobs.get(job_id)
                if isinstance(in_memory, dict):
                    in_memory["backtest_results_subdir"] = subdir
        if not subdir:
            last_reason = f"no job-scoped result subdir in backtest meta for {job_id}"
        else:
            result, parse_error = _parse_backtest_summary(subdir=subdir)
            if result is not None:
                return result, None
            last_reason = parse_error
        if attempt < max_attempts:
            logger.info(
                "backtest.reconcile.result_unreadable_retry",
                extra={"job_id": job_id, "attempt": attempt, "reason": last_reason},
            )
            time.sleep(backoff_s)
    return None, (
        f"backtest result unreadable after {max_attempts} attempts "
        f"(worker reported completed) — {last_reason}"
    )


def _reconcile_job_against_batch(job_id: str) -> BatchJobLiveness:
    """Default seam: reconcile ``job_id`` directly against AWS Batch.

    Job-type agnostic — it serves both ``_reconcile_backtest_job`` here and
    ``_watch_ml_worker_job`` (``rivus/server.py``), which consults it when the
    compute worker has been unreachable for a bounded number of consecutive
    polls.

    Lazily builds the compute-worker's durable store backend and returns
    typed Batch-liveness evidence (:class:`BatchJobLiveness`) — never a
    collapsed ``None``. Degrades to ``BatchLivenessStatus.NO_EVIDENCE`` ONLY
    when no durable store is configured at all (e.g. an ad-hoc MCP launch
    with no ``RIVUS_DYNAMO_TABLE`` and not GCP) so the reconciler keeps its
    existing terminal-unreachable behavior. This shares the
    ``settings.is_durable_store_configured`` predicate ``_build_worker_backend``
    guards on so the two cannot drift; a genuine
    store MISconfiguration (invalid backend, GCP/backend mismatch, missing
    Postgres DSN, scoped-role misconfig) instead raises and bubbles to the
    caller's fail-loud path rather than silently dropping a real Batch signal. A
    boto ``ClientError`` / ``BotoCoreError`` from a configured-but-unreadable
    Batch API likewise propagates rather than resurrecting a dead job.
    """
    from rivus.config import load_config
    from rivus.worker.batch_registry import describe_batch_job_record
    from rivus.worker.job_api import _build_worker_backend

    settings = load_config()
    if not settings.is_durable_store_configured:
        return BatchJobLiveness(
            BatchLivenessStatus.NO_EVIDENCE, None, "no durable store configured"
        )
    backend = _build_worker_backend()
    return describe_batch_job_record(backend, job_id)


def _advance_backtest_job_status(job_id: str, worker_status: str) -> None:
    """Write-through a non-terminal worker status observed mid-poll.

    Without this, ``_backtest_jobs`` (and everything reading it — e.g.
    ``get_backtest_job``) stays frozen at "queued" for a job's entire real
    execution: the poll loop below previously discarded every intermediate
    ``worker_record`` and only ever wrote a status on the terminal path,
    so callers had no way to tell a job that is actually running from one
    still waiting on a worker.

    Self-limiting to the first observed transition: the in-memory guard
    reads the *current* stored status, so once it flips off ``"queued"``
    (by this call or a concurrent one) every later poll observing the same
    non-terminal status is a no-op — no repeated writes for a status that
    hasn't changed.

    ``_backtest_jobs[job_id] = ...`` (via ``_PersistingDict``) is a blind
    full-replace write-through to the durable store with no CAS of its own,
    so a plain check-then-write here would be unsafe: this job's own
    reconciler thread is not the only writer of "queued"/"running" jobs —
    ``rivus.server._complete_and_heal_backtest_job`` lazily completes a job
    straight from its stored result on any concurrent read (e.g. a
    ``get_backtest_job`` poll racing this same reconciler). Both that lazy
    heal and every terminal writer in this module gate their write behind
    ``store.cas_claim_backtest_terminal`` (a real claim on
    ``BACKTEST_TERMINAL_MARKER_FIELD``). Delegate the actual write to
    ``RivusJobStore.conditional_advance_backtest_status``, which performs
    one version-guarded ``conditional_replace_json`` requiring BOTH the
    durable status to still equal "queued" AND the terminal marker to still
    be absent — a terminal claim landing anywhere in that window loses the
    row's version guard (or the marker check) and this write is cleanly
    rejected instead of erasing the claim or the winner's terminal content.
    """
    current = _backtest_jobs.get(job_id)
    if current is None or current.get("status") != "queued":
        return
    merged = _get_backtest_job_store().conditional_advance_backtest_status(
        job_id, "queued", worker_status
    )
    if merged is None:
        return
    # The store write already succeeded (and is the source of truth); mirror
    # it into the in-memory hot path without re-triggering another blind
    # write-through persist (``_PersistingDict.__setitem__``), mirroring the
    # batch-child terminal write's use of the same ``dict.__setitem__`` bypass.
    dict.__setitem__(_backtest_jobs, job_id, merged)
    _invalidate_backtest_job_views()


def _reconcile_backtest_job(
    worker_url: str,
    job_id: str,
    *,
    poll_status: Optional[Callable[[str, str], Dict[str, Any]]] = None,
    log_tail: Optional[Callable[[str, str], str]] = None,
    reconcile_batch_state: Optional[Callable[[str], BatchJobLiveness]] = None,
    poll_interval_s: float = _RECONCILE_POLL_INTERVAL_S,
    max_unreachable: int = _RECONCILE_MAX_UNREACHABLE,
    max_wall_seconds: float = _RECONCILE_MAX_WALL_SECONDS,
    result_read_max_attempts: int = _RECONCILE_RESULT_READ_MAX_ATTEMPTS,
    result_read_backoff_s: float = _RECONCILE_RESULT_READ_BACKOFF_S,
) -> None:
    """Poll the worker for ``job_id`` until terminal, then write terminal state.

    Every non-terminal poll that observes a real status transition (e.g.
    "queued" -> "running") is also written through immediately via
    ``_advance_backtest_job_status`` — not just at the end — so a caller
    polling ``get_backtest_job`` mid-run sees "running", not a "queued"
    status frozen since dispatch.

    ``poll_status`` / ``log_tail`` / ``reconcile_batch_state`` are injectable for
    tests; production uses the module-level helpers. Idempotent: a no-op if the
    job is missing or already terminal, re-checked immediately before the
    terminal write so a race (deletion or a second reconciler) never clobbers or
    raises.
    """
    poll_status = poll_status or _poll_worker_job_status
    log_tail = log_tail or _fetch_worker_log_tail
    reconcile_batch_state = reconcile_batch_state or _reconcile_job_against_batch

    # Idempotency guard #1: skip entirely if absent or already terminal.
    existing = _backtest_jobs.get(job_id)
    if existing is None or existing.get("status") in _WORKER_TERMINAL:
        return

    # Intermediate (non-final) children of a batch never emit a job-scoped
    # result summary -- their trusted parent verifies and attaches the
    # checkpoint instead. ``existing["backtest_batch_is_final"]`` is stamped
    # once at creation (never mutated), so this reads identically whether
    # checked before or after the poll loop below.
    is_intermediate_child = bool(
        existing.get("parent_batch_id") and not existing.get("backtest_batch_is_final", False)
    )

    final_status = "failed"
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    persisted_checkpoint_fields: dict[str, Any] = {}
    worker_status: Optional[str] = None
    worker_record: Dict[str, Any] = {}

    try:
        deadline = time.monotonic() + max_wall_seconds
        consecutive_unreachable = 0
        # Populated only when a Batch-TERMINAL_SUCCEEDED evidence read resolves
        # inline below, so the post-loop "completed" mapping reuses it instead
        # of spending a second, fresh bounded-retry budget on the same read.
        batch_confirmed_result: Optional[Dict[str, Any]] = None

        while True:
            if time.monotonic() >= deadline:
                error = f"Reconciler timed out after {max_wall_seconds:.0f}s"
                break

            try:
                worker_record = poll_status(worker_url, job_id)
                consecutive_unreachable = 0
            except httpx.HTTPError as exc:
                consecutive_unreachable += 1
                if consecutive_unreachable >= max_unreachable:
                    # Before terminalizing on worker unreachability, reconcile
                    # the child's real state against AWS Batch: a genuine OOM
                    # that coincided with a 503 window must still escalate to
                    # the next memory tier via the reachable-worker OOM path
                    # below, and a Batch-confirmed-alive or -succeeded child
                    # must never be terminal-failed on a merely-unreachable
                    # worker (the false-negative class this reconciler exists
                    # to close — see ADR-149).
                    try:
                        liveness = reconcile_batch_state(job_id)
                    except (ClientError, BotoCoreError) as batch_exc:
                        # Fail loud: the true Batch state is unreadable, so
                        # never resurrect a dead job as a retry — terminalize
                        # as unreachable (safe) and surface the read failure.
                        logger.error(
                            "backtest.reconcile.batch_state_unreadable",
                            extra={"job_id": job_id, "error": str(batch_exc)},
                        )
                        error = (
                            f"Worker unreachable for {consecutive_unreachable} consecutive "
                            f"polls ({exc}) and AWS Batch state is unreadable: {batch_exc}"
                        )
                        break

                    if liveness.status is BatchLivenessStatus.ALIVE:
                        logger.info(
                            "backtest.reconcile.batch_alive_resume_polling",
                            extra={
                                "job_id": job_id,
                                "consecutive_unreachable": consecutive_unreachable,
                            },
                        )
                        consecutive_unreachable = 0
                        time.sleep(poll_interval_s)
                        continue

                    if liveness.status is BatchLivenessStatus.TERMINAL_FAILED:
                        assert liveness.record is not None  # guaranteed by BatchJobLiveness
                        worker_record = liveness.record
                        worker_status = "failed"
                        break
                    if liveness.status is BatchLivenessStatus.TERMINAL_SUCCEEDED:
                        assert liveness.record is not None  # guaranteed by BatchJobLiveness
                        if is_intermediate_child:
                            # Intermediate children never emit a job-scoped
                            # result summary (their trusted parent verifies
                            # and attaches the checkpoint instead), so
                            # _read_completed_backtest_result can never
                            # resolve for one -- attempting it would just spin
                            # until the wall clock. Break straight to the
                            # post-loop intermediate-child branch, which reads
                            # the checkpoint, not a result summary.
                            worker_record = liveness.record
                            worker_status = "completed"
                            break
                        inline_result, unreadable_reason = _read_completed_backtest_result(
                            job_id,
                            max_attempts=result_read_max_attempts,
                            backoff_s=result_read_backoff_s,
                        )
                        if inline_result is not None:
                            worker_record = liveness.record
                            worker_status = "completed"
                            batch_confirmed_result = inline_result
                            break
                        logger.info(
                            "backtest.reconcile.batch_succeeded_result_unreadable_resume_polling",
                            extra={"job_id": job_id, "reason": unreadable_reason},
                        )
                        consecutive_unreachable = 0
                        time.sleep(poll_interval_s)
                        continue

                    # NO_EVIDENCE: preserve today's terminal-unreachable behavior.
                    error = (
                        f"Worker unreachable for {consecutive_unreachable} consecutive "
                        f"polls ({exc}) and AWS Batch has no evidence for this job "
                        f"({liveness.reason})"
                    )
                    break
                time.sleep(poll_interval_s)
                continue

            status = worker_record.get("status", "")
            if status in _WORKER_TERMINAL:
                worker_status = status
                break
            if status and status != "queued":
                _advance_backtest_job_status(job_id, status)
            time.sleep(poll_interval_s)

        # Map the worker's terminal status to the server's terminal state.
        if worker_status == "completed" and is_intermediate_child:
            # Intermediate children intentionally emit no terminal result
            # summary. Their trusted worker parent has already verified and
            # durably attached checkpoint_ref/hash/identity to the child meta.
            persisted_child = _get_backtest_job_store().load_backtest_meta(job_id) or {}
            if persisted_child.get("checkpoint_ref"):
                persisted_checkpoint_fields = {
                    key: persisted_child[key]
                    for key in ("checkpoint_ref", "checkpoint_sha256", "checkpoint_identity")
                    if key in persisted_child
                }
                final_status = "completed"
            else:
                error = "intermediate child completed without a durable checkpoint artifact"
        elif worker_status == "completed" and batch_confirmed_result is not None:
            # The result was already read inline, once, when a Batch-confirmed
            # TERMINAL_SUCCEEDED verdict resolved above while the worker was
            # unreachable — reuse it rather than re-spending a fresh bounded
            # retry budget on the same read (see ADR-149).
            result = batch_confirmed_result
            final_status = "completed"
        elif worker_status == "completed":
            # The worker succeeded — read the job-scoped result summary with
            # bounded retries so a transient, eventually-consistent read miss
            # (missing subdir in meta or a summary not yet visible) does NOT
            # mask a successful run as ``failed``. Only after the budget is
            # exhausted is the job declared ``failed``, and then with a distinct
            # "result unreadable" error, not an engine/parse failure. The read is
            # always job-scoped so concurrent jobs can't cross-attribute metrics.
            #
            # (The Batch-confirmed-unreachable path above, when it resolves the
            # result inline, sets ``batch_confirmed_result`` and is handled by
            # the prior ``elif`` — it never reaches here with ``result`` already
            # populated, so there is no double-read to guard against in this
            # branch.)
            result, unreadable_error = _read_completed_backtest_result(
                job_id,
                max_attempts=result_read_max_attempts,
                backoff_s=result_read_backoff_s,
            )
            if result is not None:
                final_status = "completed"
            else:
                final_status = "failed"
                error = unreadable_error
        elif worker_status in {"failed", "interrupted", "cancelled"}:
            final_status = "failed"
            exit_code = worker_record.get("exit_code")
            # Batch classification first, log tail last (PM-batch-worker-crash-a117).
            # The previous ``tail or batch_reason`` discarded whichever side
            # arrived second, which is how operators only saw
            # ``Essential container in task exited`` or a truncated traceback.
            error = _compose_worker_failure_error(
                worker_status,
                exit_code,
                worker_record,
                log_tail(worker_url, job_id),
            )
        # else: error already set (timeout / unreachable budget); final_status stays "failed".

    except Exception as exc:  # noqa: BLE001 — top-level guard (AC4c): never wedge the job
        # Log with traceback so a deterministic bug in the reconciler is visible
        # rather than silently surfacing as an opaque job failure.
        logger.exception("backtest.reconcile.unexpected_error", extra={"job_id": job_id})
        final_status = "failed"
        result = None
        error = str(exc)[:2000]

    # Idempotency guard #2: cheap in-process re-check before the terminal write.
    # (The authoritative cross-process gate is the CAS claim below; this process
    # cannot see another process's terminal write in its own in-memory dict.)
    current = _backtest_jobs.get(job_id)
    if current is None or current.get("status") in _WORKER_TERMINAL:
        return

    # Only AWS Batch's structured OOM reason is eligible for a next-tier
    # attempt.  Exit-137, SIGKILL/-9, arbitrary "memory" logs and every other
    # failure remain terminal through the established path below.
    if final_status == "failed" and worker_status == "failed":
        try:
            if _schedule_backtest_oom_retry(worker_url, current, worker_record):
                logger.info(
                    "backtest.reconcile.oom_retry_scheduled",
                    extra={"job_id": job_id, "retry_job_id": current.get("retry_job_id")},
                )
                return
        except Exception:  # noqa: BLE001 - keep a scheduler bug visible and terminalize safely.
            logger.exception("backtest.reconcile.oom_retry_failed", extra={"job_id": job_id})

    finished_at = datetime.now(timezone.utc).isoformat()
    runtime_observability = _runtime_observability_from_worker_record(worker_record)

    if _finalize_retry_attempt(
        current,
        final_status=final_status,
        result=result,
        error=error,
        finished_at=finished_at,
        checkpoint_fields=persisted_checkpoint_fields,
        runtime_observability=runtime_observability,
    ):
        return

    recorded_by = f"{socket.gethostname()}:{os.getpid()}:{final_status}"
    terminal_updates = _backtest_terminal_updates(
        final_status=final_status,
        result=result,
        error=error,
        finished_at=finished_at,
        checkpoint_fields=persisted_checkpoint_fields,
        runtime_observability=runtime_observability,
    )
    final_job = dict(current)
    final_job.update(terminal_updates)

    store = _get_backtest_job_store()
    _release_backtest_capacity(current)
    if final_job.get("parent_batch_id"):
        # Batch-child status/result/checkpoint fields and the terminal claim are
        # one version-conditional write. A crash can therefore occur before the
        # transition or after it, never between a marker and terminal content.
        persisted_final = store.conditional_finalize_backtest_batch_child(
            job_id,
            terminal_updates,
            recorded_by,
        )
        if persisted_final is None:
            persisted = store.load_backtest_meta(job_id) or {}
            if persisted.get("status") in _WORKER_TERMINAL:
                _advance_backtest_batch_for_child(persisted)
            return
        final_job = persisted_final
        dict.__setitem__(_backtest_jobs, job_id, final_job)
        _invalidate_backtest_job_views()
    else:
        # Standalone jobs get the SAME one-write guarantee the batch branch
        # above already had. The previous shape claimed the marker and then
        # relied on _PersistingDict's write-through to persist the status; a
        # failure between the two burned the set-once marker onto a row that
        # stayed non-terminal, which nothing could later repair.
        persisted_final = store.conditional_terminalize_backtest(
            job_id,
            terminal_updates,
            recorded_by,
        )
        if persisted_final is None or persisted_final.get("status") != final_status:
            return
        final_job = persisted_final
        dict.__setitem__(_backtest_jobs, job_id, final_job)
        _invalidate_backtest_job_views()

    logger.info(
        "backtest.reconcile.terminal",
        extra={"job_id": job_id, "status": final_status},
    )
    if final_job.get("parent_batch_id"):
        _advance_backtest_batch_for_child(final_job)
    elif final_status == "completed":
        _sync_strategy_registry_backtest_result(final_job)
    else:
        _sync_strategy_registry_backtest_failure(final_job)


def _advance_backtest_batch_for_child(child: dict[str, Any]) -> None:
    """Completion hook: reconcile the durable parent after one child terminal."""

    parent_batch_id = str(child.get("parent_batch_id") or "")
    user_id = str(child.get("user_id") or "")
    if not parent_batch_id or not user_id:
        raise ValueError("batch child terminal record is missing parent ownership")
    parent_probe = _get_backtest_job_store().load_backtest_batch(parent_batch_id, user_id)
    semantics = (parent_probe or {}).get("semantics", "stateful")
    coordinator = (
        _make_independent_backtest_batch_coordinator()
        if semantics == "independent"
        else _make_backtest_batch_coordinator()
    )
    parent = coordinator.reconcile(parent_batch_id, user_id)
    if parent.get("status") in {JobStatus.COMPLETED.value, JobStatus.COMPLETED_WITH_GAPS.value}:
        # ADR-154: a completed_with_gaps parent carries a real aggregate over
        # its surviving windows (a coverage-annotated partial result, not an
        # absent one) -- it is a successful terminal outcome, not a failure,
        # so it takes the same registry-writeback path as a full "completed".
        _sync_strategy_registry_backtest_result(
            {
                **parent,
                "job_id": parent_batch_id,
                "strategy_name": parent.get("strategy_id"),
                "config_overrides": (parent.get("normalized_config") or {}).get("overrides", {}),
            }
        )
    elif parent.get("status") in {JobStatus.FAILED.value, JobStatus.CANCELLED.value}:
        _sync_strategy_registry_backtest_failure(
            {
                **parent,
                "job_id": parent_batch_id,
                "strategy_name": parent.get("strategy_id"),
                "config_overrides": (parent.get("normalized_config") or {}).get("overrides", {}),
            }
        )


def _run_owned_backtest_reconciler(worker_url: str, job_id: str) -> None:
    try:
        _reconcile_backtest_job(worker_url, job_id)
    finally:
        with _backtest_reconciler_ownership_lock:
            _backtest_reconciler_owned_jobs.discard(job_id)


def backtest_reconciler_owns(job_id: str) -> bool:
    """True while THIS process has a live reconciler thread driving ``job_id``.

    Read under the ownership lock rather than touching the set directly, so
    callers cannot observe it mid-mutation.

    Ownership is bounded, which is what makes it safe to skip an owned job: the
    entry is released in ``_run_owned_backtest_reconciler``'s ``finally``, and
    the reconciler cannot poll forever — ``_RECONCILE_MAX_WALL_SECONDS`` makes
    it terminalize and exit. A wedged thread therefore releases its claim
    instead of hiding its job from the sweep permanently.
    """
    with _backtest_reconciler_ownership_lock:
        return job_id in _backtest_reconciler_owned_jobs


def _start_backtest_reconciler(worker_url: str, job_id: str) -> bool:
    """Own and spawn exactly one process-local reconciler for ``job_id``."""

    with _backtest_reconciler_ownership_lock:
        if job_id in _backtest_reconciler_owned_jobs:
            return False
        _backtest_reconciler_owned_jobs.add(job_id)
    thread = threading.Thread(
        target=_run_owned_backtest_reconciler,
        args=(worker_url, job_id),
        daemon=True,
        name=f"bt-reconcile-{job_id}",
    )
    try:
        thread.start()
    except Exception:
        with _backtest_reconciler_ownership_lock:
            _backtest_reconciler_owned_jobs.discard(job_id)
        raise
    return True


def _recover_pending_backtest_retries_at_startup(worker_url: str) -> list[str]:
    """Dispatch durable pending retries after restart through normal admission.

    Pending rows are physical attempts that were persisted before a failed or
    capacity-deferred submit.  They are not worker jobs to reattach: the server
    first verifies their logical owner still names them active, then acquires a
    fresh durable profile slot and submits that exact attempt id.
    """
    store = _get_backtest_job_store()
    recovered: list[str] = []
    for retry_id, pending in store.list_backtest_jobs_with_status("queued"):
        if pending.get("backtest_admission_pending") is not True:
            continue
        logical_id = pending.get("logical_backtest_job_id")
        if not isinstance(logical_id, str) or not logical_id:
            continue
        logical = store.load_backtest_meta(logical_id)
        if not isinstance(logical, dict) or logical.get("active_attempt_job_id") != retry_id:
            continue
        candidate = {
            **pending,
            "job_id": retry_id,
            "backtest_admission_pending": False,
            "backtest_capacity_reservation": None,
        }
        if _admit_single_backtest_capacity(retry_id, candidate) is not None:
            _backtest_jobs[retry_id] = pending
            _schedule_pending_backtest_retry(worker_url, retry_id)
            continue
        try:
            from rivus.server import _dispatch_to_worker

            _dispatch_to_worker(
                worker_url,
                retry_id,
                "backtest",
                backtest_user_id=str(candidate["user_id"]),
            )
        except Exception as exc:  # noqa: BLE001 - retain durable pending state.
            logger.warning(
                "backtest.pending_retry_startup_dispatch_deferred",
                extra={"job_id": retry_id, "error": str(exc)},
            )
            _release_backtest_capacity(candidate)
            _backtest_jobs[retry_id] = {
                **pending,
                "backtest_admission_pending": True,
                "backtest_capacity_reservation": None,
            }
            _schedule_pending_backtest_retry(worker_url, retry_id)
            continue
        _start_backtest_reconciler(worker_url, retry_id)
        recovered.append(retry_id)
    return recovered


def _heal_orphaned_batch_children_at_startup() -> list[str]:
    """Cancel non-terminal children whose parent batch is already terminal.

    Complements ``_recover_backtest_batches_at_startup``, which only walks
    parents still in ``queued``/``running``. Without this heal, a cancelled
    (or failed/completed) parent leaves ``queued``/``running`` child rows
    forever: the generic startup sweeper skips ``parent_batch_id`` jobs, and
    Batch being empty does not clear Rivus job meta.
    """

    from rivus.backtest_batch_coordinator import TERMINAL_PARENT_STATUSES

    store = _get_backtest_job_store()
    healed: list[str] = []
    now = datetime.now(timezone.utc).isoformat()
    for status in sorted(_BACKTEST_NONTERMINAL):
        for job_id, meta in store.list_backtest_jobs_with_status(status):
            parent_batch_id = meta.get("parent_batch_id")
            user_id = meta.get("user_id")
            if not isinstance(parent_batch_id, str) or not parent_batch_id:
                continue
            if not isinstance(user_id, str) or not user_id:
                continue
            parent = store.load_backtest_batch(parent_batch_id, user_id)
            if parent is None:
                parent_status = "missing"
            else:
                parent_status = parent.get("status")
                if parent_status not in TERMINAL_PARENT_STATUSES:
                    continue
            error = (
                f"parent batch {parent_batch_id} is {parent_status}; "
                "cancelling orphaned batch child"
            )
            store.update_backtest_meta(
                job_id,
                {
                    "status": "cancelled",
                    "error": error,
                    "finished_at": now,
                    "updated_at": now,
                    "backtest_admission_pending": False,
                    "backtest_capacity_reservation": None,
                },
            )
            if job_id in _backtest_jobs:
                dict.__setitem__(
                    _backtest_jobs,
                    job_id,
                    {
                        **_backtest_jobs[job_id],
                        "status": "cancelled",
                        "error": error,
                        "finished_at": now,
                        "updated_at": now,
                        "backtest_admission_pending": False,
                        "backtest_capacity_reservation": None,
                    },
                )
                _invalidate_backtest_job_views()
            # The cancelled row may itself be a retry attempt of a logical
            # child; mirror across so the logical row terminalizes too
            # (ADR-181).
            mirror_attempt_terminal_to_logical(
                {**meta, "job_id": job_id, "status": "cancelled"},
                final_status="cancelled",
                error=error,
                finished_at=now,
                recorded_by_suffix="orphan_child_heal",
            )
            healed.append(job_id)
            logger.info(
                "backtest.batch.orphan_child_healed",
                extra={
                    "job_id": job_id,
                    "parent_batch_id": parent_batch_id,
                    "parent_status": parent_status,
                    "prior_status": status,
                },
            )
    if healed:
        logger.info(
            "backtest.batch.orphan_child_heal_summary",
            extra={"healed_count": len(healed), "healed_job_ids": healed[:50]},
        )
    return healed


def _recover_backtest_batches_at_startup(worker_url: Optional[str]) -> list[str]:
    """Reconcile every durable non-terminal parent after an API-process restart."""

    recovered: list[str] = []
    store = _get_backtest_job_store()
    if worker_url is not None:
        _recover_pending_backtest_retries_at_startup(worker_url)
    parents = [
        parent
        for status in ("queued", "running")
        for parent in store.list_backtest_batches_with_status(status)
    ]
    for parent in parents:
        batch_id = parent.get("batch_id")
        user_id = parent.get("user_id")
        if not isinstance(batch_id, str) or not isinstance(user_id, str):
            continue
        is_independent = parent.get("semantics") == "independent"
        # The active_child_id short-circuit is meaningful only for the
        # stateful single-active-child model; an independent parent never
        # sets active_child_id (thin parent — ADR-046), so it always attempts
        # reconcile at startup rather than being skipped by this check.
        if not is_independent and worker_url is None and parent.get("active_child_id") is None:
            continue
        try:
            if worker_url is not None:
                if is_independent:
                    _reattach_independent_batch_children(parent, worker_url)
                else:
                    _reattach_active_backtest_batch_child(parent, worker_url)
            coordinator = (
                _make_independent_backtest_batch_coordinator()
                if is_independent
                else _make_backtest_batch_coordinator()
            )
            coordinator.reconcile(batch_id, user_id)
        except Exception:
            logger.exception("backtest.batch.startup_recovery_failed", extra={"batch_id": batch_id})
            continue
        recovered.append(batch_id)
    # Terminal parents are not visited above — heal their leftover children.
    _heal_orphaned_batch_children_at_startup()
    return recovered


def _reattach_active_backtest_batch_child(parent: dict[str, Any], worker_url: str) -> bool:
    """Re-own one worker-visible active child after the API process restarts."""

    child_id = parent.get("active_child_id")
    user_id = parent.get("user_id")
    if not isinstance(child_id, str) or not isinstance(user_id, str):
        return False
    store = _get_backtest_job_store()
    child = store.load_backtest_meta(child_id)
    if (
        child is None
        or child.get("user_id") != user_id
        or child.get("status") not in _BACKTEST_NONTERMINAL
    ):
        return False
    attempt_id = child.get("active_attempt_job_id")
    if not isinstance(attempt_id, str) or not attempt_id:
        attempt_id = child_id
    attempt = store.load_backtest_meta(attempt_id)
    if (
        attempt is None
        or attempt.get("user_id") != user_id
        or attempt.get("status") not in _BACKTEST_NONTERMINAL
    ):
        return False
    try:
        _poll_worker_job_status(worker_url, attempt_id)
    except httpx.HTTPError:
        # No worker record: coordinator lease expiry owns deterministic replay.
        return False
    if attempt_id not in _backtest_jobs:
        dict.__setitem__(_backtest_jobs, attempt_id, dict(attempt))
        _invalidate_backtest_job_views()
    _start_backtest_reconciler(worker_url, attempt_id)
    return True


def _reattach_independent_batch_children(parent: dict[str, Any], worker_url: str) -> int:
    """Re-own every worker-visible non-terminal child of an independent parent.

    Independent-mode analogue of ``_reattach_active_backtest_batch_child``:
    loops every window's child_id (there is no single ``active_child_id`` for
    this mode) and reattaches a reconciler for each one whose own status is
    still non-terminal. Returns the count reattached.
    """

    user_id = parent.get("user_id")
    child_ids = parent.get("child_ids")
    if not isinstance(user_id, str) or not isinstance(child_ids, list):
        return 0
    store = _get_backtest_job_store()
    reattached = 0
    for child_id in child_ids:
        if not isinstance(child_id, str):
            continue
        child = store.load_backtest_meta(child_id)
        if (
            child is None
            or child.get("user_id") != user_id
            or child.get("status") not in _BACKTEST_NONTERMINAL
        ):
            continue
        attempt_id = child.get("active_attempt_job_id")
        if not isinstance(attempt_id, str) or not attempt_id:
            attempt_id = child_id
        attempt = store.load_backtest_meta(attempt_id)
        if (
            attempt is None
            or attempt.get("user_id") != user_id
            or attempt.get("status") not in _BACKTEST_NONTERMINAL
        ):
            continue
        try:
            _poll_worker_job_status(worker_url, attempt_id)
        except httpx.HTTPError:
            # No worker record: this window's per-window lease expiry owns
            # deterministic replay via the coordinator's reconcile() call.
            continue
        if attempt_id not in _backtest_jobs:
            dict.__setitem__(_backtest_jobs, attempt_id, dict(attempt))
            _invalidate_backtest_job_views()
        _start_backtest_reconciler(worker_url, attempt_id)
        reattached += 1
    return reattached


# Non-terminal persisted backtest statuses. A job stored in either state at
# server startup had its per-job reconciler daemon thread die with the previous
# process, so it must be re-owned. Mirrors the store's zombie set (queued /
# running) — the complement of ``_WORKER_TERMINAL``.
_BACKTEST_NONTERMINAL: frozenset[str] = frozenset({"queued", "running"})


def _resolve_registry_attribution(
    job: dict[str, Any], *, event: str
) -> Optional[Tuple[str, str, str]]:
    """Return ``(user_id, worldview_id, strategy_id)`` from a job's captured
    attribution, or ``None`` (logged) when it is absent.

    Attribution hardening (AC4): the owning strategy is resolved ONLY from the
    ``registry_strategy_id`` / ``registry_worldview_id`` fields captured on the
    job record at dispatch time (``routes/backtests._mark_registry_backtest_started``).
    The fuzzy ``strategy_name`` / ``config_overrides.worldview_id`` fallbacks are
    deliberately NOT consulted — a display name or a variant id could collide
    with a different registry record and stamp a failure / revert lifecycle on
    the wrong strategy. A job with no captured attribution (a legacy record, or
    one never marked BACKTESTING) is skipped, not guessed.
    """
    user_id = str(job.get("user_id") or "").strip()
    worldview_id = str(job.get("registry_worldview_id") or "").strip()
    strategy_id = str(job.get("registry_strategy_id") or "").strip()
    if not user_id or not worldview_id or not strategy_id:
        logger.info(
            "backtest.registry_sync_skipped_no_attribution",
            extra={
                "event": event,
                "job_id": job.get("job_id"),
                "has_user_id": bool(user_id),
                "has_registry_worldview_id": bool(worldview_id),
                "has_registry_strategy_id": bool(strategy_id),
            },
        )
        return None
    return user_id, worldview_id, strategy_id


def _sync_strategy_registry_backtest_result(job: Optional[dict[str, Any]]) -> None:
    """Persist completed direct-backtest metrics onto the owning strategy record.

    ADR-154: also accepts an independent-batch parent terminal as
    ``completed_with_gaps`` -- its ``result`` is a real aggregate over the
    surviving windows (coverage-annotated, never a full-period number
    presented as complete), so it is a successful terminal outcome and must
    not be silently dropped by this guard the way the dispatch site's own
    routing already treats it.
    """
    if not isinstance(job, dict) or job.get("status") not in {
        JobStatus.COMPLETED.value,
        JobStatus.COMPLETED_WITH_GAPS.value,
    }:
        return
    result = job.get("result")
    if not isinstance(result, dict):
        return
    attribution = _resolve_registry_attribution(job, event="result")
    if attribution is None:
        return
    user_id, worldview_id, strategy_id = attribution
    # ADR-154: only a completed_with_gaps job's result is a partial-coverage
    # independent-batch aggregate -- explicitly extract its coverage block
    # here and pass it through. A plain "completed" job (single backtest or a
    # full-coverage batch aggregate) has no partial coverage to declare, so it
    # passes None; record_strategy_backtest_result never reads result itself
    # for this.
    coverage = (
        result.get("coverage") if job.get("status") == JobStatus.COMPLETED_WITH_GAPS.value else None
    )
    try:
        record_strategy_backtest_result(
            user_id,
            worldview_id,
            strategy_id,
            job_id=str(job.get("job_id") or ""),
            start_date=str(job.get("start_date") or ""),
            end_date=str(job.get("end_date") or ""),
            result=result,
            dispatched_at=str(job.get("created_at") or ""),
            coverage=coverage,
        )
    except StrategyNotFoundError:
        # Elevated from debug to warning (AC3): an attribution that resolves to
        # a worldview/strategy pair the registry can't find must be observable
        # in default-level logs, not just debug — otherwise a dropped writeback
        # is silent.
        logger.warning(
            "backtest.registry_writeback_skipped",
            extra={
                "user_id": user_id,
                "worldview_id": worldview_id,
                "strategy_id": strategy_id,
            },
        )
    except (OSError, RuntimeError, ClientError, BotoCoreError):
        # The durable writeback exhausted its retry budget and re-raised. Both
        # callers run this off the request path (a daemon reconciler thread and
        # a discarded ThreadPoolExecutor future), so an unhandled raise would
        # only reach the default thread excepthook as an unstructured stderr
        # traceback. Log it loudly with attribution so retry-exhaustion is
        # actually observable; the job's own terminal status is already
        # persisted separately (the CAS write), so containing it here does not
        # lose the job state.
        logger.exception(
            "backtest.registry_writeback_failed",
            extra={
                "user_id": user_id,
                "worldview_id": worldview_id,
                "strategy_id": strategy_id,
                "job_id": str(job.get("job_id") or ""),
                "terminal_status": job.get("status"),
            },
        )


def _sync_strategy_registry_backtest_failure(job: Optional[dict[str, Any]]) -> None:
    """Record a failed backtest terminal state on the owning strategy record.

    Counterpart to ``_sync_strategy_registry_backtest_result`` for the terminal
    ``failed`` path (worker-reported failure, missing result, timeout, or
    unreachable-worker budget). ``record_strategy_backtest_failure`` writes the
    failure marker unconditionally so the failed run is MCP-visible for a
    strategy in ANY lifecycle state — a Batch container that crashed before
    completing no longer leaves ``_backtest_metrics`` empty (making a dead job
    indistinguishable from a running one). Only a strategy still in
    ``BACKTESTING`` has its lifecycle reverted (to ``DRAFT``); a
    promoted/paused/validated record keeps its state but still gets the marker.
    """
    if not isinstance(job, dict) or job.get("status") != JobStatus.FAILED.value:
        return
    attribution = _resolve_registry_attribution(job, event="failure")
    if attribution is None:
        return
    user_id, worldview_id, strategy_id = attribution
    try:
        record_strategy_backtest_failure(
            user_id,
            worldview_id,
            strategy_id,
            job_id=str(job.get("job_id") or ""),
            error=str(job.get("error") or "")[:2000],
            dispatched_at=str(job.get("created_at") or ""),
        )
    except StrategyNotFoundError:
        # Elevated from debug to warning (AC3): see the matching comment in
        # _sync_strategy_registry_backtest_result — an unresolvable attribution
        # must be observable at default log levels, not just debug.
        logger.warning(
            "backtest.registry_failure_writeback_skipped",
            extra={
                "user_id": user_id,
                "worldview_id": worldview_id,
                "strategy_id": strategy_id,
            },
        )
    except (OSError, RuntimeError, ClientError, BotoCoreError):
        # See _sync_strategy_registry_backtest_result: make retry-exhaustion of
        # the durable writeback observable rather than letting it vanish into a
        # background thread's excepthook / a discarded future.
        logger.exception(
            "backtest.registry_writeback_failed",
            extra={
                "user_id": user_id,
                "worldview_id": worldview_id,
                "strategy_id": strategy_id,
                "job_id": str(job.get("job_id") or ""),
                "terminal_status": "failed",
            },
        )


# ---------------------------------------------------------------------------
# Tool: run_backtest
# ---------------------------------------------------------------------------


def _record_backtest_dispatch_dedup(
    store: Any, owner_user_id: str, idempotency_key: str, job_id: str
) -> None:
    """Record the dedup marker for an already-confirmed successful dispatch.

    Callers must have already confirmed the dispatch succeeded and extracted
    a real ``job_id`` -- this function has no envelope knowledge, so it
    cannot silently no-op on a future envelope-shape change the way its
    predecessor did (it read a since-nested field at the top level from
    #1417 through 2026-08-10, so the marker was never written and the
    dedup short-circuit below could never fire).
    """
    store.record_backtest_dispatch_dedup(
        owner_user_id,
        idempotency_key,
        job_id=job_id,
        dispatched_at=datetime.now(timezone.utc).isoformat(),
    )


def _record_backtest_dispatch_dedup_if_succeeded(
    store: Any, owner_user_id: str, idempotency_key: str, result_json: str
) -> None:
    """Record the dedup marker only on a real success (a job/batch_id exists).

    Deliberately skipped on every error-envelope path (validation failures,
    capacity rejections, unreachable worker before dispatch) -- those created
    no job, so recording them would block a caller who
    immediately fixes their request and retries within the window.

    For the batch dispatch paths, ``result_json`` is a locally-produced
    ADR-031 envelope (``ok_envelope(...)``/``_error_response(...)``) returned
    directly by ``_create_stateful_backtest_batch``/
    ``_create_independent_backtest_batch`` -- a different producer from the
    ``POST /api/backtests`` HTTP response ``unwrap_backtest_dispatch_response``
    unwraps, and still genuinely nested (unaffected by that route's flatten).
    Read the envelope directly rather than sharing that HTTP-boundary helper
    -- routing an unrelated producer's shape through it silently broke this
    dedup marker for every batch dispatch when that helper was simplified for
    the route's new flat contract (RV-strategy-tuning-job-id-envelope-348a).
    """
    try:
        parsed = json.loads(result_json)
    except json.JSONDecodeError:
        return
    if not isinstance(parsed, dict) or parsed.get("ok") is not True:
        return
    payload = parsed.get("data")
    if not isinstance(payload, dict):
        return
    job_id = payload.get("job_id")
    if not isinstance(job_id, str) or not job_id:
        return
    _record_backtest_dispatch_dedup(store, owner_user_id, idempotency_key, job_id)


def _make_backtest_batch_coordinator():
    from rivus.backtest_batch_coordinator import (
        BacktestBatchCoordinator,
        BacktestCheckpointArtifact,
    )

    store = _get_backtest_job_store()

    def load_child(child_id: str, user_id: str) -> Optional[dict[str, Any]]:
        # consistent=True: the coordinator uses "no child record exists" as its
        # proof that a failed dispatch cannot be misrepresenting a live job, and
        # turns that proof into a durable per-window failure. An eventually
        # consistent miss would make that proof false.
        child = store.load_backtest_meta(child_id, consistent=True)
        if child is None or child.get("user_id") != user_id:
            return None
        return child

    def load_artifact(child: dict[str, Any]) -> BacktestCheckpointArtifact:
        checkpoint_ref = str(child["checkpoint_ref"])
        checkpoint_bytes, manifest_bytes = store.load_backtest_batch_checkpoint(
            checkpoint_ref, str(child["user_id"])
        )
        return BacktestCheckpointArtifact(
            checkpoint_bytes=checkpoint_bytes,
            manifest_bytes=manifest_bytes,
            checkpoint_ref=checkpoint_ref,
        )

    return BacktestBatchCoordinator(
        store=store,
        dispatch_child=_dispatch_backtest_batch_child,
        load_child=load_child,
        load_checkpoint_artifact=load_artifact,
    )


def _dispatch_backtest_batch_child(spec: Any) -> None:
    """Create/submit one ordinary child using the durable CAS-winner id."""

    store = _get_backtest_job_store()
    parent = store.load_backtest_batch(spec.parent_batch_id, spec.user_id)
    if parent is None:
        raise FileNotFoundError(f"backtest batch parent {spec.parent_batch_id!r} disappeared")
    normalized = spec.normalized_config
    overrides = dict(normalized["overrides"])
    child = build_backtest_job_record(
        job_id=spec.child_id,
        strategy_id=str(parent["strategy_id"]),
        start_date=spec.window_start,
        end_date=spec.window_end,
        initial_capital=float(parent["initial_capital"]),
        overrides=overrides,
        user_id=spec.user_id,
        strategy_name=str(parent["strategy_id"]),
        universe=list(overrides.get("instruments") or []),
        worldview_id=overrides.get("worldview_id"),
        variant_id=overrides.get("variant_id"),
        extra_fields={
            "source": parent.get("source", "chat"),
            "parent_batch_id": spec.parent_batch_id,
            "batch_child_index": spec.index,
            "backtest_checkpoint_identity": spec.identity.to_dict(),
            "backtest_batch_is_final": spec.is_final,
            "backtest_batch_parent_start": parent["start_date"],
            "backtest_batch_parent_end": parent["end_date"],
            "backtest_prior_checkpoint_ref": spec.prior_checkpoint_ref,
            "backtest_normalized_config": normalized,
            "backtest_memory_profile": parent.get("backtest_memory_profile", "standard"),
            _BACKTEST_BATCH_DISPATCH_RESERVED_FIELD: False,
            "registry_strategy_id": parent.get("registry_strategy_id"),
            "registry_worldview_id": parent.get("registry_worldview_id"),
        },
    ).to_dict()
    from rivus.worker.runner import backtest_results_scope, resolve_worldview_for_scope

    # Stateful/legacy children share the parent result scope (final canonical
    # surface). Stamp at first persist so the reconciler never races a missing
    # subdir after restart.
    stateful_worldview = resolve_worldview_for_scope(
        spec.user_id, overrides.get("worldview_id") or parent.get("registry_worldview_id")
    )
    child["backtest_results_subdir"] = backtest_results_scope(
        spec.user_id, stateful_worldview, spec.parent_batch_id
    )
    # consistent=True: this discriminates "first attempt" from "a prior attempt
    # already persisted (and possibly submitted) this child". An eventually
    # consistent miss would report a live child as absent and let the branch
    # below overwrite its row with a fresh one.
    existing = store.load_backtest_meta(spec.child_id, consistent=True)
    child_already_persisted = existing is not None
    with _backtest_capacity_lock:
        if existing is None:
            _backtest_jobs[spec.child_id] = child
        else:
            if existing.get("user_id") != spec.user_id:
                raise PermissionError("batch child id is already owned by another user")
            _backtest_jobs[spec.child_id] = existing

    from rivus.backtest_batch_coordinator import BacktestBatchDispatchAmbiguous
    from rivus.server import (
        _dispatch_to_worker,
        _get_compute_worker_url,
        _internal_worker_headers,
    )

    worker_url = _get_compute_worker_url()
    # Authentication/prerequisite failures are deterministic and happen before
    # the ambiguous worker transport seam.
    _internal_worker_headers()
    if child_already_persisted:
        try:
            _poll_worker_job_status(worker_url, spec.child_id)
        except httpx.HTTPError:
            pass
        else:
            if existing.get(_BACKTEST_BATCH_DISPATCH_RESERVED_FIELD) is not True:
                _persist_backtest_batch_capacity_reservation(store, spec.child_id)
            try:
                _start_backtest_reconciler(worker_url, spec.child_id)
            except Exception as exc:
                raise BacktestBatchDispatchAmbiguous(
                    f"batch child {spec.child_id} is visible but reconciler start failed"
                ) from exc
            return
    # A durable child row with no worker record is the recoverable
    # crash-before-submit case. A visible worker record (including terminal) is
    # never resubmitted; its reconciler is merely reattached above.
    _reserve_backtest_batch_capacity(
        store, spec.child_id, profile=_backtest_profile(existing if existing is not None else child)
    )
    try:
        _dispatch_to_worker(
            worker_url,
            spec.child_id,
            "backtest",
            backtest_user_id=spec.user_id,
        )
    except Exception as exc:
        raise BacktestBatchDispatchAmbiguous(
            f"batch child {spec.child_id} submission outcome is ambiguous"
        ) from exc
    try:
        _start_backtest_reconciler(worker_url, spec.child_id)
    except Exception as exc:
        raise BacktestBatchDispatchAmbiguous(
            f"batch child {spec.child_id} was submitted but reconciler start failed"
        ) from exc


def _create_stateful_backtest_batch(
    *,
    strategy_id: str,
    start_date: str,
    end_date: str,
    initial_capital: float,
    overrides: dict[str, Any],
    request: NormalizedBacktestRequest,
    user_id: str,
    batching: BacktestBatchConfig,
    memory_profile: str = "standard",
) -> str:
    """Create a stateful batch parent from the choke point's single resolve.

    ``overrides`` are already normalized by
    ``normalize_backtest_dispatch_overrides`` and ``request`` is already
    resolved against exactly those overrides (ADR-131) -- this function never
    re-resolves identity.
    """
    import re
    from datetime import date

    from flow_framework.v3.backtest.continuation_checkpoint import normalized_config_sha256
    from flow_framework.v3.strategy_capabilities import (
        strategy_class_supports_backtest_continuation,
    )
    from rivus.backtest_batch_coordinator import BacktestBatchDispatchAmbiguous
    from rivus.backtest_batching import (
        MAX_BACKTEST_BATCH_DISPATCH_WINDOWS,
        MAX_BACKTEST_BATCH_ERROR_CHARS,
        backtest_batch_child_id,
        require_backtest_batch_parent_lifecycle_budget,
        require_backtest_batch_parent_size,
    )

    strict_date = re.compile(r"^\d{4}-\d{2}-\d{2}$")
    if not strict_date.fullmatch(start_date) or not strict_date.fullmatch(end_date):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "stateful batch boundaries must use YYYY-MM-DD exactly"
        )
    try:
        start_day = date.fromisoformat(start_date)
        end_day = date.fromisoformat(end_date)
    except ValueError:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "stateful batch boundaries must use valid YYYY-MM-DD dates"
        )

    safe_overrides = overrides
    try:
        # ADR-057: the window plan is O(1)-derivable from
        # (start, end, days_per_job); compute only its count here (which also
        # validates start < end) rather than materializing an N-length list to
        # persist on the parent. window_count() does not itself re-apply the
        # dispatch-latency/cost sanity bound (see its docstring), so it is
        # checked explicitly here rather than left to surface as an unhandled
        # ValueError out of store.create_backtest_batch further down.
        window_count = batching.window_count(start_day, end_day)
        if window_count > MAX_BACKTEST_BATCH_DISPATCH_WINDOWS:
            raise ValueError(
                "stateful backtest batching exceeds "
                f"MAX_BACKTEST_BATCH_DISPATCH_WINDOWS={MAX_BACKTEST_BATCH_DISPATCH_WINDOWS}"
            )
    except ValueError as exc:
        return _error_response(ErrorCode.INVALID_REQUEST, str(exc))
    store = _get_backtest_job_store()
    supports_conditional = getattr(store, "supports_backtest_batch_conditional_transitions", None)
    if not callable(supports_conditional) or not supports_conditional(user_id):
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "stateful backtest batching requires a store backend with atomic conditional parent transitions",
        )
    batch_id = str(uuid.uuid4())[:8]
    normalized = request.normalized
    strategy_class = request.strategy_class
    resolved = normalized.get("resolved_execution")
    if not isinstance(resolved, dict):
        return _error_response(
            ErrorCode.INTERNAL_ERROR, "stateful batch execution snapshot is missing"
        )
    primary_frequency = resolved.get("primary_frequency")
    bar_frequencies = resolved.get("bar_frequencies")
    if not (
        isinstance(primary_frequency, str)
        and isinstance(bar_frequencies, list)
        and bar_frequencies == [primary_frequency]
    ):
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "stateful backtest batching currently requires exactly one bar frequency",
        )
    if not strategy_class_supports_backtest_continuation(strategy_class):
        return _error_response(
            ErrorCode.INVALID_SPEC,
            f"Strategy {strategy_id!r} does not support exact stateful backtest continuation",
        )
    parent = {
        "batch_id": batch_id,
        "job_id": batch_id,
        "job_type": "backtest_batch",
        "user_id": user_id,
        "status": "queued",
        "strategy_id": strategy_id,
        "start_date": start_date,
        "end_date": end_date,
        # ADR-057: days_per_job is the only extra field the O(1) parent needs to
        # derive its window boundaries on demand — no persisted windows/child_ids.
        "days_per_job": batching.days_per_job,
        "initial_capital": initial_capital,
        "source": "chat",
        "backtest_memory_profile": memory_profile,
        "strategy_identity_ref": request.code_identity.strategy_identity_ref,
        "strategy_code_hash": request.code_identity.strategy_code_hash,
        "strategy_closure_hash": request.code_identity.strategy_closure_hash,
        "engine_build_hash": request.code_identity.engine_build_hash,
        "normalized_config_hash": normalized_config_sha256(normalized),
        "normalized_config": normalized,
        "registry_strategy_id": strategy_id,
        "registry_worldview_id": safe_overrides.get("worldview_id"),
        "next_child_index": 0,
        "active_child_id": None,
        "prior_checkpoint_hash": None,
        "prior_checkpoint_ref": None,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        require_backtest_batch_parent_size(parent)
        require_backtest_batch_parent_lifecycle_budget(parent)
    except ValueError as exc:
        return _error_response(ErrorCode.INVALID_REQUEST, str(exc))
    if not store.create_backtest_batch(batch_id, parent):
        return _error_response(ErrorCode.INTERNAL_ERROR, "stateful backtest batch id collision")
    try:
        current = _make_backtest_batch_coordinator().reconcile(batch_id, user_id)
    except BacktestBatchDispatchAmbiguous as exc:
        # Durable child ownership + lease were written before transport. The
        # worker may have accepted the submission, so terminalizing would race
        # a real job. Leave the parent recoverable and report its durable state.
        logger.warning(
            "backtest.batch.initial_dispatch_ambiguous",
            extra={"batch_id": batch_id, "error": str(exc)},
        )
        current = store.load_backtest_batch(batch_id, user_id)
        if current is None:
            return _error_response(
                ErrorCode.NOT_FOUND, "stateful backtest batch disappeared after dispatch"
            )
    except Exception as exc:
        store = _get_backtest_job_store()
        failed_parent = store.load_backtest_batch(batch_id, user_id)
        if failed_parent is not None and failed_parent.get("status") not in {
            "completed",
            "failed",
            "cancelled",
        }:
            store.claim_backtest_batch_terminal(
                batch_id,
                user_id,
                expected_statuses=frozenset({"queued", "running"}),
                expected_index=int(failed_parent["next_child_index"]),
                expected_active_child_id=failed_parent.get("active_child_id"),
                terminal={
                    "status": "failed",
                    "error": str(exc)[:MAX_BACKTEST_BATCH_ERROR_CHARS],
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
            )
            # A child dispatch (_dispatch_backtest_batch_child) can durably
            # acquire an admission-slot reservation and then fail before that
            # token is ever stamped onto the child's own job row (see
            # _reserve_backtest_batch_capacity's acquire-then-persist race) --
            # such an exception is not one of the named, caught types above,
            # so it lands here with the parent now terminally failed but the
            # child row untouched, non-terminal, and never revisited. Mark
            # every non-terminal child failed (best-effort direct release on
            # each) so the self-healing sweep in
            # RivusJobStore.acquire_backtest_profile_reservation has a
            # terminal holder job to reclaim even when this direct release
            # can't find the token (the structural race above).
            child_error = f"parent batch {batch_id} failed: {exc}"[:MAX_BACKTEST_BATCH_ERROR_CHARS]
            recorded_by = f"{socket.gethostname()}:{os.getpid()}:orphaned-child-cleanup"
            # ADR-057: child ids are deterministic (sha256(batch_id:index)) and
            # derived from the in-scope window_count rather than a persisted
            # child_ids list, which the O(1) parent no longer carries.
            for index in range(window_count):
                child_id = backtest_batch_child_id(batch_id, index)
                child_meta = store.load_backtest_meta(child_id)
                if child_meta is None or child_meta.get("status") in _WORKER_TERMINAL:
                    continue
                # Durable, CAS-gated write via the same terminal-write primitive
                # every other batch-child terminal transition in this file uses
                # (conditional_finalize_backtest_batch_child) -- not a plain
                # update_backtest_meta -- so this participates in the
                # "exactly one process writes terminal status" invariant
                # (BACKTEST_TERMINAL_MARKER_FIELD) instead of being silently
                # overwritable by a later legitimate reconciler. The
                # self-healing sweep in acquire_backtest_profile_reservation
                # reads the holder's status via load_backtest_meta (a durable
                # store read), so an in-memory-only update would be invisible
                # to it and defeat the whole point of marking the child failed.
                failed_child = store.conditional_finalize_backtest_batch_child(
                    child_id, {"status": "failed", "error": child_error}, recorded_by
                )
                if failed_child is None:
                    continue
                _backtest_jobs[child_id] = failed_child
                _release_backtest_capacity(failed_child)
        return _error_response(ErrorCode.INVALID_REQUEST, str(exc))
    view = render_backtest_dispatch_view(
        job_id=batch_id,
        kind=BacktestDispatchKind.BATCH_STATEFUL,
        owner_user_id=user_id,
        stateful=StatefulBatchLiveState(
            batch_status=current.get("status"),
            completed_windows=current.get("next_child_index", 0),
            total_windows=window_count,
            active_child_id=current.get("active_child_id"),
        ),
    )
    return ok_envelope(view.to_payload())


def _parse_strict_batch_boundaries(start_date: str, end_date: str) -> tuple[Any, Any]:
    """Parse ``start_date``/``end_date`` as strict ``YYYY-MM-DD`` calendar dates.

    Shared by both batch-semantics creation paths (stateful and independent) —
    both require exact, unambiguous window boundaries so downstream window
    planning never has to guess a format. Raises ``ValueError`` with a
    caller-facing message on any deviation.
    """
    import re as _re
    from datetime import date as _date

    strict_date = _re.compile(r"^\d{4}-\d{2}-\d{2}$")
    if not strict_date.fullmatch(start_date) or not strict_date.fullmatch(end_date):
        raise ValueError("backtest batch boundaries must use YYYY-MM-DD exactly")
    try:
        return _date.fromisoformat(start_date), _date.fromisoformat(end_date)
    except ValueError as exc:
        raise ValueError("backtest batch boundaries must use valid YYYY-MM-DD dates") from exc


def _make_independent_backtest_batch_coordinator():
    from rivus.independent_backtest_batch_coordinator import (
        IndependentBacktestBatchCoordinator,
    )

    store = _get_backtest_job_store()

    def load_child(child_id: str, user_id: str) -> Optional[dict[str, Any]]:
        # consistent=True: the coordinator uses "no child record exists" as its
        # proof that a failed dispatch cannot be misrepresenting a live job, and
        # turns that proof into a durable per-window failure. An eventually
        # consistent miss would make that proof false.
        child = store.load_backtest_meta(child_id, consistent=True)
        if child is None or child.get("user_id") != user_id:
            return None
        return child

    return IndependentBacktestBatchCoordinator(
        store=store,
        dispatch_child=_dispatch_independent_backtest_batch_child,
        load_child=load_child,
    )


def _dispatch_independent_backtest_batch_child(spec: Any) -> None:
    """Create/submit one standalone (non-checkpointed) independent-batch child."""

    store = _get_backtest_job_store()
    parent = store.load_backtest_batch(spec.parent_batch_id, spec.user_id)
    if parent is None:
        raise FileNotFoundError(f"backtest batch parent {spec.parent_batch_id!r} disappeared")
    normalized = spec.normalized_config
    overrides = dict(normalized["overrides"])
    child = build_backtest_job_record(
        job_id=spec.child_id,
        strategy_id=str(parent["strategy_id"]),
        start_date=spec.window_start,
        end_date=spec.window_end,
        initial_capital=float(parent["initial_capital"]),
        overrides=overrides,
        user_id=spec.user_id,
        strategy_name=str(parent["strategy_id"]),
        universe=list(overrides.get("instruments") or []),
        worldview_id=overrides.get("worldview_id"),
        variant_id=overrides.get("variant_id"),
        extra_fields={
            "source": parent.get("source", "chat"),
            "parent_batch_id": spec.parent_batch_id,
            "batch_child_index": spec.index,
            # Every independent child is terminal on its own — none chains to
            # a successor, so the reconciler must take the "final/legacy
            # child" branch (read the full result summary), never the
            # "intermediate child, expect a checkpoint" branch (discovery #7).
            "backtest_batch_is_final": True,
            # Explicit discriminator the worker keys its result-scope decision
            # on: independent children scope their result to their OWN child id
            # (so each reads back only its own summary), while stateful/legacy
            # children (no field) keep the shared parent scope. Absence == legacy
            # stateful; only independent dispatch stamps this (see runner.py
            # ``_backtest_config`` and spec AC1/AC9).
            "batch_semantics": BacktestBatchSemantics.INDEPENDENT.value,
            # Enforces the flat-at-boundary invariant (ADR-046) inside the
            # executor — without this, an independent window that ends with
            # open positions would silently succeed via ADR-024 D1's
            # synthetic settlement close instead of failing loudly.
            "backtest_batch_flat_at_boundary_required": True,
            "backtest_normalized_config": normalized,
            "backtest_memory_profile": parent.get("backtest_memory_profile", "standard"),
            _BACKTEST_BATCH_DISPATCH_RESERVED_FIELD: False,
            "registry_strategy_id": parent.get("registry_strategy_id"),
            "registry_worldview_id": parent.get("registry_worldview_id"),
        },
    ).to_dict()
    from rivus.worker.runner import backtest_results_scope, resolve_worldview_for_scope

    # Stamp the immutable result scope at first persist (before worker runs)
    # so reconciler reattach after restart never sees a missing subdir.
    child_worldview = resolve_worldview_for_scope(
        spec.user_id, overrides.get("worldview_id") or parent.get("registry_worldview_id")
    )
    child["backtest_results_subdir"] = backtest_results_scope(
        spec.user_id, child_worldview, spec.child_id
    )
    # consistent=True: this discriminates "first attempt" from "a prior attempt
    # already persisted (and possibly submitted) this child". An eventually
    # consistent miss would report a live child as absent and let the branch
    # below overwrite its row with a fresh one.
    existing = store.load_backtest_meta(spec.child_id, consistent=True)
    child_already_persisted = existing is not None
    with _backtest_capacity_lock:
        if existing is None:
            _backtest_jobs[spec.child_id] = child
        else:
            if existing.get("user_id") != spec.user_id:
                raise PermissionError("batch child id is already owned by another user")
            _backtest_jobs[spec.child_id] = existing

    from rivus.backtest_batch_coordinator import BacktestBatchCapacityDeferred
    from rivus.independent_backtest_batch_coordinator import (
        BacktestBatchDispatchAmbiguous,
        BacktestBatchDispatchNeverReachedWorker,
    )
    from rivus.server import (
        _dispatch_to_worker,
        _get_compute_worker_url,
        _internal_worker_headers,
    )

    try:
        worker_url = _get_compute_worker_url()
        _internal_worker_headers()
        if child_already_persisted:
            try:
                _poll_worker_job_status(worker_url, spec.child_id)
            except httpx.HTTPError:
                pass
            else:
                if existing.get(_BACKTEST_BATCH_DISPATCH_RESERVED_FIELD) is not True:
                    _persist_backtest_batch_capacity_reservation(store, spec.child_id)
                try:
                    _start_backtest_reconciler(worker_url, spec.child_id)
                except Exception as exc:
                    raise BacktestBatchDispatchAmbiguous(
                        f"batch child {spec.child_id} is visible but reconciler start failed"
                    ) from exc
                return
        _reserve_backtest_batch_capacity(
            store,
            spec.child_id,
            profile=_backtest_profile(existing if existing is not None else child),
        )
    except (BacktestBatchCapacityDeferred, BacktestBatchDispatchAmbiguous):
        raise
    except Exception as exc:
        # A record persisted earlier in *this* attempt (child_already_persisted
        # is False) cannot yet be a live worker job — nothing after this point
        # has run. Only when the record predates this call (a genuinely prior
        # dispatch attempt) is the failure ambiguous enough to require the
        # caller's conservative defer-if-record-exists handling.
        if child_already_persisted:
            raise
        raise BacktestBatchDispatchNeverReachedWorker(
            f"batch child {spec.child_id} failed before reaching the worker"
        ) from exc
    try:
        _dispatch_to_worker(
            worker_url,
            spec.child_id,
            "backtest",
            backtest_user_id=spec.user_id,
        )
    except Exception as exc:
        raise BacktestBatchDispatchAmbiguous(
            f"batch child {spec.child_id} submission outcome is ambiguous"
        ) from exc
    try:
        _start_backtest_reconciler(worker_url, spec.child_id)
    except Exception as exc:
        raise BacktestBatchDispatchAmbiguous(
            f"batch child {spec.child_id} was submitted but reconciler start failed"
        ) from exc


def _create_independent_backtest_batch(
    *,
    strategy_id: str,
    start_date: str,
    end_date: str,
    initial_capital: float,
    overrides: dict[str, Any],
    request: NormalizedBacktestRequest,
    user_id: str,
    batching: BacktestBatchConfig,
    memory_profile: str = "standard",
) -> str:
    """Create an independent batch parent from the choke point's single resolve.

    ``overrides`` are already normalized by
    ``normalize_backtest_dispatch_overrides`` and ``request`` is already
    resolved against exactly those overrides (ADR-131) -- this function never
    re-resolves identity.
    """
    from flow_framework.v3.backtest.continuation_checkpoint import normalized_config_sha256
    from flow_framework.v3.backtest.strategy_base import StrategyBase
    from flow_framework.v3.strategy_capabilities import (
        strategy_class_supports_independent_windowing,
    )
    from rivus.backtest_batching import (
        MAX_BACKTEST_BATCH_ERROR_CHARS,
        backtest_batch_child_id,
        require_backtest_batch_parent_size,
        require_independent_backtest_batch_parent_lifecycle_budget,
    )
    from rivus.independent_backtest_batch_coordinator import BacktestBatchDispatchAmbiguous

    try:
        start_day, end_day = _parse_strict_batch_boundaries(start_date, end_date)
    except ValueError as exc:
        return _error_response(ErrorCode.INVALID_REQUEST, str(exc))

    safe_overrides = overrides
    try:
        raw_windows = batching.windows(start_day, end_day)
    except ValueError as exc:
        return _error_response(ErrorCode.INVALID_REQUEST, str(exc))
    store = _get_backtest_job_store()
    supports_conditional = getattr(store, "supports_backtest_batch_conditional_transitions", None)
    if not callable(supports_conditional) or not supports_conditional(user_id):
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "independent backtest batching requires a store backend with atomic conditional parent transitions",
        )
    batch_id = str(uuid.uuid4())[:8]
    normalized = request.normalized
    strategy_class = request.strategy_class
    resolved = normalized.get("resolved_execution")
    if not isinstance(resolved, dict):
        return _error_response(
            ErrorCode.INTERNAL_ERROR, "independent batch execution snapshot is missing"
        )
    # AC3 re-evaluation: the single-bar-frequency requirement exists in
    # stateful mode only because continuation-checkpoint state fidelity
    # across a frequency change is unproven. Independent windows have no
    # continuation state to prove fidelity for, so this restriction is
    # deliberately NOT enforced here.
    if not strategy_class_supports_independent_windowing(strategy_class):
        if issubclass(strategy_class, StrategyBase):
            return _error_response(
                ErrorCode.INVALID_SPEC,
                f"Strategy {strategy_id!r} does not support independent backtest batch windowing because it has opted out; set independent_windowing_enabled = True only when the strategy has no cross-window state",
            )
        return _error_response(
            ErrorCode.INVALID_SPEC,
            f"Strategy {strategy_id!r} does not support independent backtest batch windowing because it has not declared eligibility. It is a pipeline Strategy, so the StrategyBase-only independent_windowing_enabled flag does not apply to it; declare eligibility by implementing flow_framework.v3.pipeline.independent_windowing.IndependentWindowingDeclaring — a supports_independent_windowing() classmethod returning True — only when the strategy has no cross-window state",
        )
    windows = dispatchable_independent_windows(
        raw_windows, list(safe_overrides.get("instruments") or [])
    )
    if not windows:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "independent backtest batch has no dispatchable windows for the resolved trading calendar in this date range",
        )
    parent = {
        "batch_id": batch_id,
        "job_id": batch_id,
        "job_type": "backtest_batch",
        "user_id": user_id,
        "status": "queued",
        "semantics": "independent",
        "strategy_id": strategy_id,
        "start_date": start_date,
        "end_date": end_date,
        "initial_capital": initial_capital,
        "source": "chat",
        "backtest_memory_profile": memory_profile,
        "strategy_identity_ref": request.code_identity.strategy_identity_ref,
        "strategy_code_hash": request.code_identity.strategy_code_hash,
        "normalized_config_hash": normalized_config_sha256(normalized),
        "normalized_config": normalized,
        "registry_strategy_id": strategy_id,
        "registry_worldview_id": safe_overrides.get("worldview_id"),
        "windows": [
            {"index": w.index, "start": w.start.isoformat(), "end": w.end.isoformat()}
            for w in windows
        ],
        # Frozen sentinels, never mutated (thin parent, child rows are truth
        # — ADR-046 / AC11): reused unmodified by
        # conditional_update_backtest_batch/claim_backtest_batch_terminal.
        "next_child_index": 0,
        "active_child_id": None,
        "child_ids": [backtest_batch_child_id(batch_id, w.index) for w in windows],
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        require_backtest_batch_parent_size(parent)
        require_independent_backtest_batch_parent_lifecycle_budget(parent)
    except ValueError as exc:
        return _error_response(ErrorCode.INVALID_REQUEST, str(exc))
    if not store.create_backtest_batch(batch_id, parent):
        return _error_response(ErrorCode.INTERNAL_ERROR, "independent backtest batch id collision")
    try:
        current = _make_independent_backtest_batch_coordinator().reconcile(batch_id, user_id)
    except BacktestBatchDispatchAmbiguous as exc:
        logger.warning(
            "backtest.independent_batch.initial_dispatch_ambiguous",
            extra={"batch_id": batch_id, "error": str(exc)},
        )
        current = store.load_backtest_batch(batch_id, user_id)
        if current is None:
            return _error_response(
                ErrorCode.NOT_FOUND, "independent backtest batch disappeared after dispatch"
            )
    except Exception as exc:
        failed_parent = store.load_backtest_batch(batch_id, user_id)
        if failed_parent is not None and failed_parent.get("status") not in {
            "completed",
            "failed",
            "cancelled",
        }:
            store.claim_backtest_batch_terminal(
                batch_id,
                user_id,
                expected_statuses=frozenset({"queued", "running"}),
                expected_index=0,
                expected_active_child_id=None,
                terminal={
                    "status": "failed",
                    "error": str(exc)[:MAX_BACKTEST_BATCH_ERROR_CHARS],
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
            )
        return _error_response(ErrorCode.INVALID_REQUEST, str(exc))
    windows_status = store.fan_out_backtest_batch_child_statuses(batch_id, user_id)
    view = render_backtest_dispatch_view(
        job_id=batch_id,
        kind=BacktestDispatchKind.BATCH_INDEPENDENT,
        owner_user_id=user_id,
        independent=IndependentBatchLiveState(
            batch_status=current.get("status"),
            windows=windows_status,
            progress=independent_batch_progress(windows_status),
        ),
    )
    return ok_envelope(view.to_payload())


def _validate_batch_id(batch_id: Optional[str]) -> Optional[str]:
    """Return an error message, or None if ``batch_id`` is absent/well-shaped.

    ADR-094 decision 1: the platform validates only basic shape (non-empty,
    bounded length, job-id character class) — it never interprets,
    deduplicates, or validates the value's meaning. That is the caller's
    concern, the same trust boundary ``config_overrides`` already operates
    under.
    """
    if batch_id is None:
        return None
    if not isinstance(batch_id, str) or not batch_id.strip():
        return "batch_id must be a non-empty string when provided"
    if not _JOB_ID_RE.fullmatch(batch_id):
        return (
            "batch_id must match the job-id character class "
            "(alphanumeric, '_', '-', 1-64 chars, starting alphanumeric)"
        )
    return None


def run_backtest_subprocess(
    strategy_id: str,
    start_date: str,
    end_date: str,
    initial_capital: float,
    overrides: dict,
    user_id: Optional[str] = None,
    days_per_job: Optional[int] = None,
    batch_semantics: str = "stateful",
    memory_profile: str = "standard",
    batch_id: Optional[str] = None,
) -> str:
    """Create a backtest job and run it directly as a subprocess.

    Called by the FastAPI route handlers in ``rivus.server`` which run in the
    same process as the server and therefore must bypass the API delegation
    check in ``run_backtest``. MCP tool callers should use ``run_backtest``
    instead so jobs are registered with the server and visible in the UI.

    ``overrides`` is the already-parsed config dict (instruments must be
    present as ``overrides["instruments"]``).

    ``batch_id`` (ADR-094) groups individually-submitted jobs under a caller-
    supplied identity; rejected when combined with ``days_per_job`` (the
    platform already assigns ``parent_batch_id`` on that path).
    """
    if batch_id is not None and days_per_job is not None:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "batch_id cannot be combined with days_per_job — the platform already assigns parent_batch_id on that path (ADR-046)",
        )
    batch_id_error = _validate_batch_id(batch_id)
    if batch_id_error:
        return _error_response(ErrorCode.INTERNAL_ERROR, batch_id_error)

    from rivus.backtest_batching import reject_worker_owned_backtest_overrides

    try:
        overrides = reject_worker_owned_backtest_overrides(overrides)
    except (TypeError, ValueError) as exc:
        return _error_response(ErrorCode.INVALID_REQUEST, str(exc))

    owner_user_id = user_id or _session_user_id()

    registration_worldview_id = overrides.get("worldview_id")
    if isinstance(registration_worldview_id, str):
        registration_worldview_id = registration_worldview_id.strip() or None
    else:
        registration_worldview_id = None

    # Read-through registration must happen on the shared server-side dispatch
    # path too, not only in the hosted MCP proxy. Raw REST /api/backtests and
    # other in-process callers bypass that proxy but still need built-in
    # catalog strategies to become runnable inside a fresh user worldview.
    if owner_user_id:
        try:
            ensure_system_strategy_registered(
                owner_user_id,
                strategy_id,
                worldview_id=registration_worldview_id,
            )
        except StrategyRegistryError as exc:
            return _error_response(ErrorCode.INVALID_REQUEST, str(exc))

    # ADR-054: this is the shared choke point every backtest dispatch reaches
    # (the MCP ``run_backtest`` proxy, the ``/api/backtests`` route, and the
    # autoresearch route all call here), so the variant-registry guard lives
    # here rather than in the outer proxy. A variant-shaped strategy_id with no
    # variant record linking it to its registered parent is rejected loudly.
    if owner_user_id:
        try:
            assert_variant_dispatch_registered(
                owner_user_id, overrides.get("worldview_id"), strategy_id
            )
        except UnregisteredStrategyVariantError as exc:
            return _error_response(ErrorCode.INVALID_REQUEST, str(exc))

    from rivus.backtest_memory_profile import require

    try:
        memory_profile = require(memory_profile)
        batching = BacktestBatchConfig.from_public_args(
            days_per_job=days_per_job,
            batch_semantics=batch_semantics,
        )
        require_implemented_batch_execution(batching)
    except (ValueError, NotImplementedError) as exc:
        return _error_response(ErrorCode.INVALID_REQUEST, str(exc))

    # ADR-131: ONE resolve per submit, here at the choke point, feeding both the
    # dispatch idempotency key and the frozen ``backtest_normalized_config``
    # every branch stamps. ``resolve_engine_build_hash`` content-hashes the
    # whole v3 source surface, so a second resolve is a real submit-latency
    # cost, not a rounding error. The per-semantics override rules are applied
    # FIRST because the batch branches freeze their normalized overrides, not
    # the caller's raw ones.
    from rivus.backtest_batch_identity import build_normalized_batch_request
    from rivus.backtest_batching import (
        normalize_backtest_dispatch_overrides,
        require_backtest_job_freeze_size,
    )

    try:
        effective_overrides = normalize_backtest_dispatch_overrides(
            semantics=batching.semantics,
            is_legacy_single_job=batching.is_legacy_single_job,
            overrides=overrides,
        )
    except ValueError as exc:
        return _error_response(ErrorCode.INVALID_REQUEST, str(exc))
    try:
        request = build_normalized_batch_request(
            user_id=owner_user_id,
            strategy_id=strategy_id,
            start_date=start_date,
            end_date=end_date,
            initial_capital=initial_capital,
            overrides=effective_overrides,
        )
        # The freeze rides on every job meta row this dispatch creates -- one
        # single-window row, or one per batch child.
        require_backtest_job_freeze_size(request.normalized)
    except (TypeError, ValueError) as exc:
        return _error_response(ErrorCode.INVALID_REQUEST, str(exc))

    from rivus.backtest_dispatch_dedup import (
        BACKTEST_DISPATCH_DEDUP_WINDOW_SECONDS,
        compute_backtest_dispatch_idempotency_key,
    )

    idempotency_key = compute_backtest_dispatch_idempotency_key(
        user_id=owner_user_id,
        strategy_id=strategy_id,
        start_date=start_date,
        end_date=end_date,
        initial_capital=initial_capital,
        days_per_job=days_per_job,
        batch_semantics=batch_semantics,
        overrides=overrides,
        code_identity=request.code_identity,
    )
    store = _get_backtest_job_store()
    existing_dispatch = store.load_backtest_dispatch_dedup(owner_user_id, idempotency_key)
    if isinstance(existing_dispatch, dict):
        dispatched_at = existing_dispatch.get("dispatched_at")
        existing_job_id = existing_dispatch.get("job_id")
        if isinstance(dispatched_at, str) and isinstance(existing_job_id, str) and existing_job_id:
            try:
                age_seconds = (
                    datetime.now(timezone.utc) - datetime.fromisoformat(dispatched_at)
                ).total_seconds()
            except ValueError:
                age_seconds = None
            if (
                age_seconds is not None
                and 0 <= age_seconds <= BACKTEST_DISPATCH_DEDUP_WINDOW_SECONDS
            ):
                logger.info(
                    "backtest.dispatch_dedup_hit",
                    extra={"job_id": existing_job_id, "age_seconds": age_seconds},
                )
                dedup_kind = BacktestDispatchKind.from_batching(
                    is_legacy_single_job=batching.is_legacy_single_job,
                    semantics=batching.semantics,
                )
                try:
                    view = render_backtest_dispatch_view(
                        job_id=existing_job_id,
                        kind=dedup_kind,
                        owner_user_id=owner_user_id,
                        store=store,
                        dedup_hit=True,
                    )
                except BacktestDispatchViewUnavailable as exc:
                    # A BATCH_* dedup marker whose batch parent can no longer be
                    # read (purged, or a transient store read returning None) is
                    # a stale-marker condition, not a fresh-dispatch failure --
                    # surface it as a structured error rather than letting it
                    # bubble as an uncaught RuntimeError to an opaque HTTP 500.
                    # Deliberately does not fall through to a fresh dispatch:
                    # that would silently violate the "raise, never downgrade"
                    # invariant render_backtest_dispatch_view enforces.
                    logger.warning(
                        "backtest.dispatch_dedup_hit_unavailable",
                        extra={"job_id": existing_job_id, "error": str(exc)},
                    )
                    return _error_response(ErrorCode.NOT_FOUND, str(exc))
                return ok_envelope(view.to_payload())

    instruments = effective_overrides.get("instruments") or []

    job_id = str(uuid.uuid4())[:8]

    if not batching.is_legacy_single_job:
        if batching.semantics is BacktestBatchSemantics.STATEFUL:
            result_json = _create_stateful_backtest_batch(
                strategy_id=strategy_id,
                start_date=start_date,
                end_date=end_date,
                initial_capital=initial_capital,
                overrides=effective_overrides,
                request=request,
                user_id=owner_user_id,
                batching=batching,
                memory_profile=memory_profile,
            )
        else:
            result_json = _create_independent_backtest_batch(
                strategy_id=strategy_id,
                start_date=start_date,
                end_date=end_date,
                initial_capital=initial_capital,
                overrides=effective_overrides,
                request=request,
                user_id=owner_user_id,
                batching=batching,
                memory_profile=memory_profile,
            )
        _record_backtest_dispatch_dedup_if_succeeded(
            store, owner_user_id, idempotency_key, result_json
        )
        return result_json

    job = build_backtest_job_record(
        job_id=job_id,
        strategy_id=strategy_id,
        start_date=start_date,
        end_date=end_date,
        initial_capital=initial_capital,
        overrides=overrides,
        user_id=owner_user_id,
        strategy_name=strategy_id,
        # ``strategy_name`` + ``universe`` mirror the worker-facing fields so
        # the write-through persistence carries everything the out-of-process
        # worker reads via ``load_backtest_meta`` (and survives subsequent
        # ``_PersistingDict`` overwrites that drop keys not in this dict).
        universe=instruments,
        worldview_id=overrides.get("worldview_id"),
        variant_id=overrides.get("variant_id"),
        # Backtests launched via the action layer pick up the caller from
        # explicit FastAPI scope or in-process session context.
        extra_fields={
            "source": "chat",
            "backtest_memory_profile": memory_profile,
            # ADR-131: the code identity this job was submitted against. The
            # worker verifies it before running and refuses the job if the
            # strategy registry or the engine build has moved underneath --
            # the freeze that legacy single-window dispatch never carried.
            "backtest_normalized_config": request.normalized,
            **({"batch_id": batch_id} if batch_id else {}),
        },
    ).to_dict()

    if owner_user_id:
        from rivus.worker.runner import backtest_results_scope, resolve_worldview_for_scope

        job_worldview = resolve_worldview_for_scope(owner_user_id, overrides.get("worldview_id"))
        job["backtest_results_subdir"] = backtest_results_scope(
            owner_user_id, job_worldview, job_id
        )

    job = _initial_backtest_attempt(job)
    active = _admit_single_backtest_capacity(job_id, job)
    if active is not None:
        profile = _backtest_profile(job)
        from rivus.backtest_memory_escalation import profile_cap

        return _error_response(
            ErrorCode.QUOTA_EXCEEDED,
            f"Too many concurrent {profile} backtests ({active}/{profile_cap(profile)}). Try again later.",
        )

    # The write-through ``_backtest_jobs[job_id] = {...}`` above already
    # persisted the full backtest meta (including the worker-facing
    # strategy_name / universe / dates / capital / overrides) to the
    # backtest-jobs namespace via ``persist_backtest_job``, so the
    # out-of-process worker can read it via ``load_backtest_meta``.

    from fastapi import HTTPException

    from rivus.server import _dispatch_to_worker, _get_compute_worker_url

    try:
        # _get_compute_worker_url() raises HTTPException when COMPUTE_WORKER_URL
        # is unset — keep it inside the try so that path cleans up the queued
        # job instead of leaking it (the "permanent queued" bug this prevents).
        worker_url = _get_compute_worker_url()
        _dispatch_to_worker(
            worker_url,
            job_id,
            "backtest",
            backtest_user_id=owner_user_id,
        )
    except HTTPException as exc:
        _release_backtest_capacity(job)
        with _backtest_capacity_lock:
            del _backtest_jobs[job_id]
        return _error_response(ErrorCode.INVALID_REQUEST, str(exc.detail))
    except RuntimeError as exc:
        _release_backtest_capacity(job)
        with _backtest_capacity_lock:
            del _backtest_jobs[job_id]
        return _error_response(ErrorCode.INVALID_REQUEST, str(exc))
    # Reconcile the dispatched job back to a terminal state without requiring an
    # SSE client. Spawned only on the dispatch-success path.
    _start_backtest_reconciler(worker_url, job_id)
    _record_backtest_dispatch_dedup(store, owner_user_id, idempotency_key, job_id)
    view = render_backtest_dispatch_view(
        job_id=job_id,
        kind=BacktestDispatchKind.SINGLE,
        owner_user_id=owner_user_id,
    )
    return ok_envelope(view.to_payload())


@_log_tool
def run_backtest(
    strategy_id: str,
    start_date: str,
    end_date: str,
    initial_capital: Decimal,
    config_overrides: str = "{}",
    days_per_job: Optional[int] = None,
    batch_semantics: str = "stateful",
    memory_profile: Optional[str] = None,
    period: Optional[str] = None,
    batch_id: Optional[str] = None,
) -> str:
    """Queue a backtest and return a job ID.

    Pass ``period='is'`` or ``period='oos'`` to use the worldview's
    ``is_period``/``oos_period`` (inclusive end mapped to exclusive API end).
    When ``period`` is set, ``start_date``/``end_date`` must be empty and
    ``config_overrides.worldview_id`` is required.

    ``batch_id`` (ADR-094) tags individually-submitted (non-``days_per_job``)
    jobs with a caller-supplied identity so they can later be retrieved
    together via ``list_backtests(batch_id=...)``. Caller-trust-boundary data,
    like ``config_overrides`` — the platform does not interpret, deduplicate,
    or validate its meaning beyond basic shape. Rejected when combined with
    ``days_per_job`` (the platform already assigns ``parent_batch_id`` there).

    ``config_overrides`` is a JSON object string. The two structured fields
    agents most often get wrong (both validated synchronously here, so a bad
    shape fails at this call rather than inside the Batch worker):

    ``reference_instruments`` — a list of objects, NOT exchange-prefixed venue
    strings. ``["kraken:BTC-USD"]`` is wrong::

        "reference_instruments": [{"instrument_id": "BTC", "frequencies": ["1m"]}]

    ``prediction_universes`` — a list of structured filter objects, NOT venue
    names. ``["polymarket"]`` is wrong. ``max_contracts`` is required::

        "prediction_universes": [{"asset_class": "polymarket_crypto",
                                  "underlying": "BTC",
                                  "contract_subtype": "direction",
                                  "min_duration_minutes": 15,
                                  "max_duration_minutes": 15,
                                  "max_contracts": 10}]

    Call ``get_guide('backtest-config')`` for the full accepted-key schema.
    """
    if batch_id is not None and days_per_job is not None:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "batch_id cannot be combined with days_per_job — the platform already assigns parent_batch_id on that path (ADR-046)",
        )
    batch_id_error = _validate_batch_id(batch_id)
    if batch_id_error:
        return _error_response(ErrorCode.INTERNAL_ERROR, batch_id_error)

    try:
        batching = BacktestBatchConfig.from_public_args(
            days_per_job=days_per_job,
            batch_semantics=batch_semantics,
        )
        require_implemented_batch_execution(batching)
    except (ValueError, NotImplementedError) as exc:
        return _error_response(ErrorCode.INVALID_REQUEST, str(exc))

    try:
        overrides_for_load = json.loads(config_overrides)
    except (json.JSONDecodeError, TypeError):
        overrides_for_load = {}
    uses_catalog_variant = bool(
        isinstance(overrides_for_load, dict) and str(overrides_for_load.get("variant_id") or "")
    )
    # A campaign relay session owns no user partition — resolve the real owner
    # through the shared chokepoint before it reaches the user-partitioned
    # strategy-registry write below or the worldview reads further down.
    effective_uid = effective_owner_user_id(_session_user_id())

    # The strategy may be registered under a non-active worldview supplied in
    # ``config_overrides``. Thread it into resolution so validation checks that
    # worldview rather than defaulting to the user's active one. ``None`` keeps
    # the historical active-worldview fallback for callers that omit it.
    validation_worldview_id: Optional[str] = None
    if isinstance(overrides_for_load, dict):
        raw_worldview_id = overrides_for_load.get("worldview_id")
        if isinstance(raw_worldview_id, str) and raw_worldview_id.strip():
            validation_worldview_id = raw_worldview_id.strip()

    # Read-through registration (ADR-019 addendum): a built-in
    # SYSTEM_STRATEGY_CATALOG strategy is already reviewed in-codebase, so
    # register it into the target worldview on first backtest so it becomes
    # runnable. This never touches the user-code AST sandbox — module_path /
    # class_name are derived from the catalog class object, not caller input.
    # No-op for user-submitted or unknown strategy ids.
    if effective_uid:
        try:
            ensure_system_strategy_registered(
                effective_uid, strategy_id, worldview_id=validation_worldview_id
            )
        except StrategyRegistryError as exc:
            return _error_response(ErrorCode.INVALID_REQUEST, str(exc))

    err = _validate_strategy_id(strategy_id, worldview_id=validation_worldview_id)
    if err:
        return err

    # ADR-054: the variant-registry dispatch guard is enforced in
    # ``run_backtest_subprocess`` — the shared choke point this proxy, the
    # ``/api/backtests`` route, and the autoresearch route all reach — so it
    # cannot be skipped by a caller that bypasses this MCP proxy.

    if period is not None:
        if str(start_date or "").strip() or str(end_date or "").strip():
            return _error_response(
                ErrorCode.INVALID_REQUEST,
                "period=is|oos cannot be combined with start_date/end_date",
            )
        if not validation_worldview_id:
            return _error_response(
                ErrorCode.INVALID_REQUEST, "period=is|oos requires worldview_id in config_overrides"
            )
        if not effective_uid:
            return _error_response(
                ErrorCode.AUTH_REQUIRED, "period=is|oos requires an authenticated session user"
            )
        from rivus.backtest_period import resolve_worldview_backtest_period
        from rivus.worldviews import load_worldview_detail

        wv_detail = load_worldview_detail(validation_worldview_id, user_id=effective_uid)
        if wv_detail is None:
            return _error_response(
                ErrorCode.NOT_FOUND, f"worldview_id={validation_worldview_id!r} not found"
            )
        try:
            resolved = resolve_worldview_backtest_period(wv_detail, period)
        except ValueError as exc:
            return _error_response(ErrorCode.INVALID_REQUEST, str(exc))
        start_date = resolved.start_date
        end_date = resolved.end_date
    else:
        window_error = explicit_backtest_window_error(
            validation_worldview_id, effective_uid, start_date, end_date
        )
        if window_error:
            return window_error

    start = _parse_date(start_date)
    if start is None:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            f"Invalid start_date: '{start_date}'. Use ISO format (YYYY-MM-DD).",
        )

    end = _parse_date(end_date)
    if end is None:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            f"Invalid end_date: '{end_date}'. Use ISO format (YYYY-MM-DD).",
        )

    if start >= end:
        return _error_response(ErrorCode.INVALID_REQUEST, "start_date must be before end_date")

    if not isinstance(initial_capital, Decimal):
        try:
            initial_capital = Decimal(str(initial_capital))
        except (InvalidOperation, ValueError):
            return _error_response(
                ErrorCode.INVALID_REQUEST, "initial_capital must be a positive decimal amount"
            )
    if not initial_capital.is_finite() or initial_capital <= 0:
        return _error_response(ErrorCode.INVALID_REQUEST, "initial_capital must be positive")

    try:
        overrides = json.loads(config_overrides)
    except (json.JSONDecodeError, TypeError):
        return _error_response(ErrorCode.INVALID_REQUEST, "Invalid JSON in config_overrides")

    validation_error = validate_config_overrides_dict(overrides)
    if validation_error:
        return validation_error

    instruments = overrides.get("instruments") or []
    prediction_universes = overrides.get("prediction_universes") or []
    # Explicit instruments / prediction_universes win. When neither is given,
    # derive the instrument universe from ``worldview_id`` so the list is not
    # duplicated into config_overrides.
    worldview_id = overrides.get("worldview_id")
    if (
        not instruments
        and not prediction_universes
        and isinstance(worldview_id, str)
        and worldview_id.strip()
    ):
        base_wv = get_internal_api_url()
        if not base_wv:
            return _error_response(
                ErrorCode.INVALID_SPEC,
                "worldview_id given but the internal API is unavailable to resolve its instruments — pass instruments explicitly instead",
            )
        contract, wv_err = _resolve_worldview_data_contract(base_wv, worldview_id.strip())
        if contract is None:
            return _error_response(ErrorCode.INTERNAL_ERROR, wv_err)
        instruments = contract["instruments"]
        prediction_universes = contract["prediction_universes"]
        overrides["instruments"] = instruments
        if prediction_universes:
            overrides["prediction_universes"] = prediction_universes
        if contract["reference_instruments"] and "reference_instruments" not in overrides:
            overrides["reference_instruments"] = contract["reference_instruments"]
    if not instruments and not prediction_universes and not uses_catalog_variant:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            'instruments required — pass via config_overrides as a JSON list of canonical symbols from instrument_catalog, e.g. config_overrides=\'{"instruments": ["BTC"]}\'. or set worldview_id, prediction_universes, or variant_id',
        )

    # From the agent action bridge, delegate to the FastAPI server's
    # /api/backtests endpoint so the job is tracked in the server's job store
    # and visible in the UI job list.
    #
    # IMPORTANT: ``server.py`` routes must call ``run_backtest_subprocess``
    # directly to avoid recursion — the server process always has
    # RIVUS_INTERNAL_API_URL set, so calling this function from a server route
    # would POST to /api/backtests, re-entering the same route infinitely.
    #
    # We intentionally do not support local subprocess backtests here. Missing
    # ``RIVUS_INTERNAL_API_URL`` is considered an infrastructure/config error.
    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.INVALID_SPEC,
            "RIVUS_INTERNAL_API_URL is required to run backtests. Set it to your staging/server API base URL.",
        )

    extra = {k: v for k, v in overrides.items() if k != "instruments"}
    body: Dict[str, Any] = {
        "strategy_name": strategy_id,
        "universe": instruments,
        "start_date": start_date,
        "end_date": end_date,
        "initial_capital": (
            int(initial_capital)
            if initial_capital == initial_capital.to_integral_value()
            else float(initial_capital)
        ),
        "source": "chat",
    }
    if extra:
        body["config_overrides"] = extra
    if not batching.is_legacy_single_job:
        body.update(
            {
                "days_per_job": batching.days_per_job,
                "batch_semantics": batching.semantics.value,
            }
        )
    if memory_profile is not None:
        body["memory_profile"] = memory_profile
    if batch_id:
        body["batch_id"] = batch_id
    try:
        resp = _mcp_http_post(
            f"{base}/api/backtests",
            json=body,
            headers=_session_auth_headers(),
            timeout=_RUN_BACKTEST_API_DISPATCH_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error calling backtest API: {exc}")
    if resp.status_code >= 400:
        detail = resp.text[:500]
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"Backtest API returned {resp.status_code}: {detail}"
        )
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(ErrorCode.API_UNAVAILABLE, "Backtest API returned non-JSON response")
    dispatch_data, real_reason = unwrap_backtest_dispatch_response(data)
    if dispatch_data is None:
        if real_reason:
            return _error_response(ErrorCode.INVALID_REQUEST, real_reason)
        return _error_response(ErrorCode.NOT_FOUND, "Backtest API response missing job_id")
    # dispatch_data is the route's already-rendered BacktestDispatchView payload
    # (rivus/routes/backtests.py unwraps run_backtest_subprocess's ok_envelope
    # and returns its `data` verbatim) -- job_id/kind/component/label/path/
    # instructions/batch_status/progress are all already present, so this
    # re-projects the same view rather than rebuilding a divergent one.
    # `windows` is deliberately dropped here (unlike the direct MCP batch-
    # creation tools, whose caller expects per-window detail): an independent
    # batch can carry up to MAX_BACKTEST_BATCH_DISPATCH_WINDOWS rows, and this
    # response feeds directly into agent/LLM context. batch_status/progress
    # are enough to track a dispatch; a caller that needs per-window detail
    # reads get_research_results.
    return ok_envelope({k: v for k, v in dispatch_data.items() if k != "windows"})


# ---------------------------------------------------------------------------
# Tool: stream_job_logs
# ---------------------------------------------------------------------------


@_log_tool
def stream_job_logs(job_id: str, tail: int = 50) -> str:
    """Return the tail of log lines for a running or completed backtest job.

    Snapshot-style poll (no SSE): callers re-invoke this tool to fetch the
    latest log lines. ``tail`` is silently clamped to ``[1, 200]``. Unknown
    ``job_id`` returns an ADR-031 error envelope ("Job not found: <job_id>")
    rather than raising, so the agent loop can recover gracefully.
    """
    job = _backtest_jobs.get(job_id)
    if job is None:
        return _error_response(ErrorCode.NOT_FOUND, f"Job not found: {job_id}")

    if tail < 1:
        tail = 1
    elif tail > 200:
        tail = 200

    logs = job.get("logs") or []
    total_lines = len(logs)
    lines = list(logs[-tail:])

    started_at = job.get("started_at") or 0.0
    elapsed_seconds = max(0.0, time.time() - started_at)

    return ok_envelope(
        {
            "status": job.get("status", "unknown"),
            "total_lines": total_lines,
            "elapsed_seconds": elapsed_seconds,
            "lines": lines,
        }
    )


# ---------------------------------------------------------------------------
# Tool: start_research_campaign
# ---------------------------------------------------------------------------


@_log_tool
def start_research_campaign(
    family: str,
    universe: str,
    max_iterations: int = 10,
    prediction_universes: str = "[]",
    reference_instruments: str = "[]",
    worldview_id: str = "",
) -> str:
    """Create a research campaign and return a campaign ID.

    The authoritative record is persisted to ``research-campaigns.json``
    (per-user store) via :func:`rivus.server._save_campaign`. No file is
    written under ``config/research/`` — the legacy on-disk stub had no
    consumer and produced ghost DRAFT rows in the Strategies UI.

    A campaign may declare either:
      * a static ``universe`` (non-empty JSON array of instrument IDs), or
      * a rolling ``prediction_universes`` filter (non-empty JSON array of
        PredictionUniverseFilter dicts, e.g.
        ``[{"underlying": "BTC", "contract_subtype": "threshold_above",
        "max_contracts": 10}]``), or
      * a ``worldview_id`` whose universe is resolved from the worldview so
        the instrument list is not duplicated into the campaign request.

    ``reference_instruments`` is an optional JSON array of data-only instruments.
    Each element may be a canonical instrument symbol string or an object such as
    ``{"instrument_id": "BTC", "frequencies": ["15m"]}`` (symbols come from
    instrument_catalog).

    At least one of ``universe`` / ``prediction_universes`` / ``worldview_id``
    must be non-empty. Explicit ``universe`` and ``prediction_universes`` win;
    when only ``worldview_id`` is given, the data contract is fetched from the
    worldview. Rolling worldviews may have an empty static ``universe``.
    """
    # Resolve worldview name → canonical ID before validating ``family`` so the
    # strategy is checked against the worldview the campaign will target rather
    # than the user's active worldview. Callers may pass the human-readable name
    # (e.g. "crypto-17-1d") instead of the wv_-prefixed ID. ``None`` preserves
    # the historical active-worldview fallback when no worldview_id is given.
    worldview_id = _resolve_worldview_name_to_id(worldview_id.strip() or None) or worldview_id
    validation_worldview_id: Optional[str] = worldview_id.strip() or None

    err = _validate_strategy_id(family, worldview_id=validation_worldview_id)
    if err:
        return err

    try:
        universe_list = json.loads(universe)
    except (json.JSONDecodeError, TypeError):
        return _error_response(ErrorCode.INVALID_REQUEST, "Invalid JSON in universe")

    if not isinstance(universe_list, list):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "universe must be a JSON array of instrument IDs"
        )

    try:
        prediction_universes_list = json.loads(prediction_universes)
    except (json.JSONDecodeError, TypeError):
        return _error_response(ErrorCode.INVALID_REQUEST, "Invalid JSON in prediction_universes")

    if not isinstance(prediction_universes_list, list):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "prediction_universes must be a JSON array of filter dicts"
        )

    # Each element must be a dict (PredictionUniverseFilter shape). Callers
    # occasionally pass a JSON array of strings (``'["BTC"]'``) which passes
    # the ``isinstance(..., list)`` check above but would crash later when
    # ``PredictionUniverseFilter.from_dict`` is called on a string.
    if not all(isinstance(f, dict) for f in prediction_universes_list):
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "prediction_universes must be a JSON array of filter dicts (each element must be an object, not a string or number)",
        )

    try:
        reference_instruments_list = json.loads(reference_instruments)
    except (json.JSONDecodeError, TypeError):
        return _error_response(ErrorCode.INVALID_REQUEST, "Invalid JSON in reference_instruments")

    if not isinstance(reference_instruments_list, list):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "reference_instruments must be a JSON array"
        )

    # ``worldview_id`` was already resolved from name to canonical ID above
    # (before strategy validation); no second resolution is needed here.

    # Explicit ``universe`` / ``prediction_universes`` win. When both are empty
    # and ``worldview_id`` is given, resolve the data contract from the
    # worldview so the campaign request never duplicates the instrument list.
    if len(universe_list) == 0 and len(prediction_universes_list) == 0 and worldview_id.strip():
        base_wv = get_internal_api_url()
        if not base_wv:
            return _error_response(
                ErrorCode.INVALID_SPEC,
                "worldview_id given but the internal API is unavailable to resolve its universe — pass universe explicitly instead",
            )
        contract, wv_err = _resolve_worldview_data_contract(base_wv, worldview_id.strip())
        if contract is None:
            return _error_response(ErrorCode.INTERNAL_ERROR, wv_err)
        universe_list = contract["instruments"]
        prediction_universes_list = contract["prediction_universes"]
        if not reference_instruments_list:
            reference_instruments_list = contract["reference_instruments"]

    if len(universe_list) == 0 and len(prediction_universes_list) == 0:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "universe must be a non-empty JSON array of instrument IDs (or set worldview_id, or pass a non-empty prediction_universes filter for rolling worldviews)",
        )

    campaign_id = str(uuid.uuid4())[:8]

    # NOTE: We deliberately do NOT write ``config/research/{campaign_id}.json``
    # here anymore. The on-disk stub had ``initial_capital: 0`` and no
    # ``_backtest_metrics`` — no consumer reads it, and ``_scan_research_dir``
    # used to render every stub as a ghost DRAFT row in the Strategies UI.
    # The authoritative record lives in ``research-campaigns.json``.

    # Persist to ``rivus/database/research-campaigns.json`` via the server-side store.
    # The import is lazy to avoid a circular import: rivus.server imports
    # rivus.mcp.tools at module load.
    from rivus.server import _save_campaign

    # Resolve worldview_id: use explicit param if set, otherwise take the first
    # registered worldview for the caller so _save_campaign never receives a
    # campaign without worldview_id.
    resolved_wv_id = worldview_id.strip() if worldview_id.strip() else None
    if not resolved_wv_id:
        from rivus.server import _user_worldview_ids

        caller_uid = _session_user_id()
        if not caller_uid:
            return _error_response(
                ErrorCode.AUTH_REQUIRED, "Authenticated session user is required"
            )
        wv_ids = _user_worldview_ids(caller_uid)
        if wv_ids:
            resolved_wv_id = wv_ids[0]
    if not resolved_wv_id:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "No worldview registered for user — pass worldview_id explicitly",
        )

    campaign_record: Dict[str, Any] = {
        "campaign_id": campaign_id,
        "family": family,
        "universe": universe_list,
        "max_iterations": max_iterations,
        "status": "queued",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "hypotheses": [],
        "worldview_id": resolved_wv_id,
    }
    if prediction_universes_list:
        campaign_record["prediction_universes"] = prediction_universes_list
    if reference_instruments_list:
        campaign_record["reference_instruments"] = reference_instruments_list

    caller_uid = _session_user_id()
    if not caller_uid:
        return _error_response(ErrorCode.AUTH_REQUIRED, "Authenticated session user is required")
    _save_campaign(campaign_record, caller_user_id=caller_uid)

    response: Dict[str, Any] = {
        "campaign_id": campaign_id,
        "message": "campaign_queued",
        "family": family,
        "universe": universe_list,
    }
    if prediction_universes_list:
        response["prediction_universes"] = prediction_universes_list
    if reference_instruments_list:
        response["reference_instruments"] = reference_instruments_list

    return ok_envelope(response)


# ---------------------------------------------------------------------------
# Tool: get_research_results
# ---------------------------------------------------------------------------


@_log_tool
def get_research_results(campaign_id: str, *, _user_id: Optional[str] = None) -> str:
    """Return per-hypothesis verdicts for a campaign or backtest job.

    ``_user_id`` may be provided by REST handlers that already know the caller
    (e.g. ``GET /backtests/{job_id}``); when omitted the session user is used
    (the MCP / agent path).  Passing ``_user_id`` explicitly avoids the
    ``_session_user_id()`` call that always returns ``None`` outside an MCP
    session context.  The leading underscore excludes this parameter from the
    agent-facing JSON schema (see ``schema_for_callable``), preventing agents
    from impersonating arbitrary users (SEC-1 tenant isolation).
    """
    # Look up the campaign in the on-disk registry via the store. Lazy
    # import to avoid the circular dependency with rivus.server (which
    # imports this module at load time). Scope to the calling user so a
    # campaign created under one user_id is visible to the same user's
    # follow-up tool calls.
    from rivus.server import _load_research_campaigns_file

    # Use _user_id when provided (REST path); fall back to session (MCP path).
    # NOTE: use `is not None` not `or` — the sentinel is None per Optional[str];
    # `or` would incorrectly fall through on an empty string (PY-1).
    caller_uid = _user_id if _user_id is not None else _session_user_id()
    if not caller_uid:
        return _error_response(ErrorCode.AUTH_REQUIRED, "Authenticated session user is required")
    for campaign in _load_research_campaigns_file(caller_user_id=caller_uid):
        if campaign.get("campaign_id") == campaign_id:
            return ok_envelope(
                {
                    "campaign_id": campaign_id,
                    "campaign_status": campaign.get("status"),
                    "family": campaign.get("family"),
                    "hypotheses": campaign.get("hypotheses", []),
                }
            )

    batch_parent = _get_backtest_job_store().load_backtest_batch(campaign_id, caller_uid)
    if batch_parent is not None:
        if batch_parent.get("semantics") == "independent":
            # ADR-046: no aggregate result — per-window list only, each
            # window's own result is fetched individually via its child_id.
            windows_status = _get_backtest_job_store().fan_out_backtest_batch_child_statuses(
                campaign_id, caller_uid
            )
            return ok_envelope(
                {
                    "job_id": campaign_id,
                    "status": batch_parent.get("status"),
                    "error": batch_parent.get("error"),
                    "windows": windows_status,
                    "progress": independent_batch_progress(windows_status).to_payload(),
                }
            )
        return ok_envelope(
            {
                "job_id": campaign_id,
                "status": batch_parent.get("status"),
                "result": batch_parent.get("result"),
                "error": batch_parent.get("error"),
                "progress": {
                    "completed_windows": batch_parent.get("next_child_index", 0),
                    "total_windows": backtest_batch_parent_window_count(batch_parent),
                    "active_child_id": batch_parent.get("active_child_id"),
                },
            }
        )

    # Check backtest jobs — scope to caller to close the unscoped-read hole
    # (SEC-2): an agent passing another user's job_id must get the same
    # not-found error, not the victim's result.
    if campaign_id in _backtest_jobs:
        job = _backtest_jobs[campaign_id]
        if job.get("user_id") != caller_uid:
            return _error_response(
                ErrorCode.NOT_FOUND, f"Campaign or job '{campaign_id}' not found"
            )
        result_data = job.get("result")
        # If equity_curve is missing from a completed job's result, the
        # backend simply omits it from the response. Do NOT synthesise a
        # plausible-looking curve from summary stats — that hides missing
        # data from downstream consumers.
        return ok_envelope(
            {
                "job_id": campaign_id,
                "status": job["status"],
                "result": result_data,
                "error": job.get("error"),
            }
        )

    return _error_response(ErrorCode.NOT_FOUND, f"Campaign or job '{campaign_id}' not found")


@_log_tool
def list_research_campaigns(limit: int = 50, worldview_id: Optional[str] = None) -> str:
    """List research / alpha-mining campaigns visible to the session user."""
    if not isinstance(limit, int) or limit < 1 or limit > 500:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "limit must be an integer between 1 and 500"
        )
    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Rivus server is not available. Please try again later."
        )

    params: dict[str, str] = {}
    if worldview_id:
        params["worldview_id"] = worldview_id
    try:
        resp = _mcp_http_get(
            f"{base}/api/research/campaigns",
            params=params,
            headers=_session_auth_headers(),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"HTTP error listing research campaigns: {exc}"
        )

    if resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            f"Research campaigns API returned {resp.status_code}: {resp.text[:500]}",
        )
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Research campaigns API returned non-JSON response"
        )

    campaigns = (
        data
        if isinstance(data, list)
        else data.get("campaigns", [])
        if isinstance(data, dict)
        else []
    )
    if not isinstance(campaigns, list):
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Research campaigns API returned malformed payload"
        )
    return ok_envelope(_summarize_research_campaigns(campaigns, limit, worldview_id))


@_log_tool
def get_research_campaign(campaign_id: str) -> str:
    """Return detailed read-model data for one research / alpha-mining campaign."""
    if not campaign_id or not re.fullmatch(r"[A-Za-z0-9_-]+", campaign_id):
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "campaign_id must contain only letters, numbers, underscores, or hyphens",
        )
    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Rivus server is not available. Please try again later."
        )

    try:
        resp = _mcp_http_get(
            f"{base}/api/research/campaigns/{campaign_id}/detail",
            headers=_campaign_detail_auth_headers(),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"HTTP error reading research campaign: {exc}"
        )

    if resp.status_code >= 400:
        return _error_response(ErrorCode.INVALID_REQUEST, _format_campaign_detail_http_error(resp))
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Research campaign API returned non-JSON response"
        )
    return ok_envelope({"campaign": data})


# ---------------------------------------------------------------------------
# Tool: start_engine
# ---------------------------------------------------------------------------


def _reject_user_strategy_missing_source_ref(
    config_dict: Dict[str, Any], strategy_id: str
) -> Optional[str]:
    """Return an error message when *config_dict* dispatches a user-submitted
    strategy without the immutable ``strategy_source_ref`` provenance field.

    Fires in the trusted parent process, before ``start_engine`` dispatches
    to the sandboxed engine subprocess, so a dispatch-config builder that
    forgets to copy ``source_ref`` from the resolved runtime record (the bug
    class fixed in ``rivus.server._resolve_catalog_variant_config``) fails
    loud here -- naming the strategy/module responsible -- instead of
    surfacing deep inside ``V3Runner._resolve_strategy_class()`` in the child
    with the generic "User strategy imports require source_ref" message.

    Returns ``None`` (no rejection) for built-in strategies -- identified the
    same way ``is_user_submitted_strategy``
    (``rivus.worker.bounded_strategy_backtest``) identifies them, via
    ``_is_user_strategy_module`` -- and for any config that has no explicit
    module path / registry user id to classify at all.
    """
    registry_user_id = str(config_dict.get("strategy_registry_user_id") or "").strip()
    module_path = str(config_dict.get("strategy_module_path") or "").strip()
    if not registry_user_id or not module_path:
        return None
    if not _is_user_strategy_module(registry_user_id, module_path):
        return None
    if str(config_dict.get("strategy_source_ref") or "").strip():
        return None
    return (
        f"Dispatch config for strategy_id={strategy_id!r} targets user-submitted "
        f"module {module_path!r} (strategy_registry_user_id={registry_user_id!r}) "
        "but is missing strategy_source_ref. The dispatch-config builder must copy "
        "source_ref from the resolved runtime record before starting the engine "
        "(see rivus.server._resolve_catalog_variant_config or "
        "rivus.worker.runner._backtest_config for the correct conditional-copy "
        "pattern)."
    )


@_log_tool
def start_engine(
    strategy_id: str,
    config: str,
    engine_id: Optional[str] = None,
    user_id: Optional[str] = None,
) -> str:
    """Start a paper or live trading engine.

    Args:
        strategy_id: Strategy name from worldview strategy catalog.
        config: JSON string of engine configuration. The ``mode`` key is
            read from ``config`` (defaults to ``"paper"`` if absent).
        engine_id: Optional engine ID. If omitted, a random 8-char UUID
            is generated. Callers that need a deterministic key (e.g. the
            REST endpoint using ``"config:<strategy_id>"``) should pass
            their own.
    """
    try:
        config_dict = json.loads(config)
    except (json.JSONDecodeError, TypeError):
        return _error_response(ErrorCode.INVALID_REQUEST, "Invalid JSON in config")

    session_user_id = _session_user_id()
    requested_user_id = str(user_id or "").strip()
    if not session_user_id:
        return _error_response(
            ErrorCode.AUTH_REQUIRED, "start_engine requires an authenticated user_id"
        )
    if requested_user_id and requested_user_id != session_user_id:
        return _error_response(
            ErrorCode.AUTH_REQUIRED,
            "start_engine user_id must match the authenticated session user",
        )
    owner_user_id = session_user_id

    has_explicit_strategy_impl = bool(
        config_dict.get("strategy_module_path") and config_dict.get("strategy_class_name")
    )
    if has_explicit_strategy_impl:
        source_ref_err = _reject_user_strategy_missing_source_ref(config_dict, strategy_id)
        if source_ref_err:
            return _error_response(ErrorCode.INTERNAL_ERROR, source_ref_err)
    if not has_explicit_strategy_impl:
        # The strategy may be registered under a non-active worldview supplied
        # in ``config``; thread it into resolution so validation checks that
        # worldview instead of defaulting to the user's active one. ``None``
        # keeps the historical active-worldview fallback.
        validation_worldview_id: Optional[str] = None
        raw_worldview_id = config_dict.get("worldview_id")
        if isinstance(raw_worldview_id, str) and raw_worldview_id.strip():
            validation_worldview_id = raw_worldview_id.strip()
        err = _validate_strategy_id(
            strategy_id, user_id=owner_user_id, worldview_id=validation_worldview_id
        )
        if err:
            return err

    if engine_id is None:
        engine_id = str(uuid.uuid4())[:8]
    if "strategy_id" not in config_dict:
        config_dict["strategy_id"] = strategy_id
    if "mode" not in config_dict:
        config_dict["mode"] = "paper"
    engine_strategy_id = str(config_dict["strategy_id"])
    engine_strategy_name = str(strategy_id)
    engine_mode = str(config_dict["mode"])

    # Explicit instruments win. When absent, derive the universe from the
    # worldview referenced by ``worldview_id`` so the caller never duplicates
    # the list the worldview already owns. The engine consumes ``instruments``;
    # ``worldview_id`` rides along in the merged config as provenance metadata.
    instruments = config_dict.get("instruments") or []
    prediction_universes = config_dict.get("prediction_universes") or []
    worldview_id = config_dict.get("worldview_id")
    if (
        not instruments
        and not prediction_universes
        and isinstance(worldview_id, str)
        and worldview_id.strip()
    ):
        base = get_internal_api_url()
        if not base:
            return _error_response(
                ErrorCode.INVALID_SPEC,
                "worldview_id given but the internal API is unavailable to resolve its instruments — pass instruments explicitly instead",
            )
        contract, wv_err = _resolve_worldview_data_contract(base, worldview_id.strip())
        if contract is None:
            return _error_response(ErrorCode.INTERNAL_ERROR, wv_err)
        instruments = contract["instruments"]
        prediction_universes = contract["prediction_universes"]
        if prediction_universes:
            config_dict["prediction_universes"] = prediction_universes
        if contract["reference_instruments"] and "reference_instruments" not in config_dict:
            config_dict["reference_instruments"] = contract["reference_instruments"]
    if not instruments and not prediction_universes:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "instruments required (non-empty list, or set worldview_id with prediction_universes)",
        )
    initial_capital = config_dict.get("initial_capital", 0)
    if not initial_capital or initial_capital <= 0:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "initial_capital required (positive number)"
        )

    raw_primary_frequency = config_dict.get("primary_frequency")
    raw_bar_frequencies = config_dict.get("bar_frequencies")
    bar_frequencies_valid = isinstance(raw_bar_frequencies, list) and len(raw_bar_frequencies) > 0
    if isinstance(raw_primary_frequency, str) and raw_primary_frequency.strip():
        # Explicit primary wins verbatim. bar_frequencies must stay consistent
        # with it: build_engine_config's own fallback
        # (`list(bar_frequencies or _DEFAULT_BAR_FREQUENCIES)`,
        # rivus/engine_launch.py) silently mints ["1h"] when bar_frequencies is
        # None/invalid, independent of primary_frequency — that would produce a
        # mismatched engine config (e.g. primary_frequency="15m" paired with
        # bar_frequencies=["1h"]) surfacing only as an async V3Config crash in
        # the trading worker. Pin bar_frequencies to the explicit primary in
        # that case so the two can never diverge.
        primary_frequency = raw_primary_frequency.strip()
        bar_frequencies = raw_bar_frequencies if bar_frequencies_valid else [primary_frequency]
    elif bar_frequencies_valid:
        bar_frequencies = raw_bar_frequencies
        # No separate primary set: derive it from the first declared bar
        # frequency, the same documented rule as
        # build_engine_config_from_store_entry (rivus/engine_launch.py:134-140)
        # — the engine's primary cadence must match its data feed. Single
        # explicit derivation path, not a silent global default.
        primary_frequency = bar_frequencies[0]
    else:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "primary_frequency or bar_frequencies required: set primary_frequency explicitly, or a non-empty bar_frequencies list so the first entry is used as the primary cadence (same rule as build_engine_config_from_store_entry in rivus/engine_launch.py)",
        )

    # Assemble the engine config through the ONE shared builder
    # (rivus.engine_launch.build_engine_config) so config assembly + reserved-key
    # enforcement (incl. the SAFETY ``mode`` reservation that keeps a paper
    # engine from ever being flipped to live) live in a single place shared with
    # the REST promote-to-paper path. Leftover caller keys ride along via
    # ``extra``; the builder refuses to let ``extra`` clobber any reserved key.
    _reserved_keys = {
        "mode",
        "strategy_id",
        "strategy_name",
        "instruments",
        "bar_frequencies",
        "primary_frequency",
        "initial_capital",
        "fees_bps",
        "fees_maker_bps",
        "slippage_bps",
        "user_id",
    }
    extra = {k: v for k, v in config_dict.items() if k not in _reserved_keys}
    engine_config = build_engine_config(
        strategy_id=engine_strategy_id,
        strategy_name=engine_strategy_name,
        instruments=instruments,
        initial_capital=initial_capital,
        owner_user_id=owner_user_id,
        mode=engine_mode,
        fees_bps=config_dict.get(
            "fees_bps", 5.0
        ),  # typed-product-ignore: boundary adapter for legacy strategy config dict
        fees_maker_bps=config_dict.get("fees_maker_bps"),
        slippage_bps=config_dict.get(
            "slippage_bps", 5.0
        ),  # typed-product-ignore: boundary adapter for legacy strategy config dict
        bar_frequencies=bar_frequencies,
        primary_frequency=primary_frequency,
        extra=extra,
    )

    # Persist the live engine to the engine-jobs namespace (so GET /api/jobs
    # surfaces it and the out-of-process trading worker reads its ``config``)
    # and dispatch it to the trading worker — both via the ONE shared
    # engine-start helper that the REST promote-to-paper path also calls
    # (rivus.engine_launch), so there is no duplicate dispatch logic.
    raw_trading_worker_url = os.environ.get("TRADING_WORKER_URL")
    raw_engine_worker_url = os.environ.get("ENGINE_WORKER_URL")
    _trading_worker_url = (
        raw_trading_worker_url.strip().rstrip("/") if raw_trading_worker_url else ""
    )
    if not _trading_worker_url and raw_engine_worker_url:
        _trading_worker_url = raw_engine_worker_url.strip().rstrip("/")
    if not _trading_worker_url:
        return _error_response(ErrorCode.INVALID_SPEC, "TRADING_WORKER_URL not configured")
    try:
        reservation = _reserve_resource_job(
            owner_user_id,
            JobKind.ENGINE,
            operation_id=f"engine:{engine_id}",
        )
    except JobCapExceeded as exc:
        return _error_response(
            ErrorCode.QUOTA_EXCEEDED, f"engine capacity is full ({exc.active}/{exc.limit} active)"
        )
    reservation_fields = _resource_job_reservation_fields(reservation)

    def _dispatch(eid: str) -> None:
        _resp = _mcp_http_post(
            f"{_trading_worker_url}/jobs",
            json={"job_id": eid, "type": "engine"},
            timeout=10.0,
        )
        _resp.raise_for_status()

    try:
        launch_engine_job(
            engine_id=engine_id,
            engine_config=engine_config,
            owner_user_id=owner_user_id,
            job_store=_get_backtest_job_store(),
            dispatch=_dispatch,
            extra_meta=reservation_fields,
        )
    except httpx.HTTPError as exc:
        _release_resource_job_from_meta(reservation_fields)
        return _error_response(ErrorCode.WORKER_UNAVAILABLE, f"Trading worker unreachable: {exc}")

    put_engine_record(
        engine_id,
        {
            "engine_id": engine_id,
            "strategy_id": engine_strategy_id,
            "strategy_name": engine_strategy_name,
            "mode": engine_mode,
            "config": engine_config,
            "status": "running",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "pid": None,
            "logs": [],
            "equity": engine_config.get("initial_capital", 0.0),
            "user_id": owner_user_id,
            **reservation_fields,
        },
    )

    return ok_envelope(
        {
            "engine_id": engine_id,
            "message": "engine_started",
            "strategy_id": engine_strategy_id,
            "strategy_name": engine_strategy_name,
        }
    )


# ---------------------------------------------------------------------------
# Tool: get_portfolio_status
# ---------------------------------------------------------------------------


@_log_tool
def get_portfolio_status(engine_id: str) -> str:
    """Return portfolio status for a paper engine."""
    engine = get_engine_record(engine_id)
    if engine is None:
        return _error_response(ErrorCode.NOT_FOUND, f"Paper engine '{engine_id}' not found")

    caller_user_id = _session_user_id()
    if not caller_user_id:
        return _error_response(ErrorCode.AUTH_REQUIRED, "Authenticated session user is required")
    if engine.get("user_id") not in (None, caller_user_id):
        return _error_response(ErrorCode.NOT_FOUND, f"Paper engine '{engine_id}' not found")

    # Check if process is still alive
    proc = engine.get("proc")
    if proc is not None:
        if proc.poll() is not None:
            engine["status"] = "stopped"
    elif engine.get("pid") is not None:
        # fallback for engines restored without proc object
        try:
            os.kill(engine["pid"], 0)
        except (OSError, ProcessLookupError):
            engine["status"] = "stopped"

    # Try to read status file
    _rdb = str(get_database_dir())
    status_path = os.path.join(_rdb, "engines", engine_id, "status.json")
    if os.path.exists(status_path):
        try:
            with open(status_path) as f:
                status_data = json.load(f)
            return ok_envelope(
                {
                    "engine_id": engine_id,
                    "strategy_id": engine["strategy_id"],
                    "engine_status": engine["status"],
                    "positions": status_data.get("positions", []),
                    "equity": status_data.get("equity", engine.get("equity", 0.0)),
                    "pnl": status_data.get("pnl", 0),
                    "uptime_seconds": status_data.get("uptime_seconds", 0),
                }
            )
        except (OSError, ValueError):
            pass  # fall through to default response

    # Default response when no status file exists
    return ok_envelope(
        {
            "engine_id": engine_id,
            "strategy_id": engine["strategy_id"],
            "engine_status": engine["status"],
            "positions": [],
            "equity": engine.get("equity", 0.0),
            "pnl": 0,
            "uptime_seconds": 0,
        }
    )


# ---------------------------------------------------------------------------
# Tool: get_signals
# ---------------------------------------------------------------------------


@_log_tool
def execute(subject: str, mode: str, params_json: str = "{}") -> str:
    """Unified entry point that routes to the right backend based on subject and mode.

    Args:
        subject: Strategy name
        mode: 'backtest' or 'paper'
        params_json: JSON string of additional parameters
    """
    try:
        params = json.loads(params_json)
    except (json.JSONDecodeError, TypeError):
        return _error_response(ErrorCode.INVALID_REQUEST, "Invalid JSON in params_json")

    if not isinstance(params, dict):
        return _error_response(ErrorCode.INVALID_REQUEST, "params_json must be a JSON object")

    # Route: strategy + backtest
    if mode == "backtest":
        start_date = params.get("start_date", "2025-01-01")
        end_date = params.get("end_date", "2025-06-01")
        # No silent capital fallback — surface invalid input via run_backtest's
        # built-in "initial_capital must be positive" error rather than masking
        # a missing field with a magic 100000.
        initial_capital = params.get("initial_capital", 0)
        config_overrides = json.dumps(
            {
                k: v
                for k, v in params.items()
                if k not in ("start_date", "end_date", "initial_capital")
            }
        )
        return run_backtest(
            strategy_id=subject,
            start_date=start_date,
            end_date=end_date,
            initial_capital=initial_capital,
            config_overrides=config_overrides,
        )

    # Route: strategy + paper
    if mode == "paper":
        return start_engine(strategy_id=subject, config=json.dumps(params))

    if resolve_for_session(_session_user_id(), subject) is None:
        return _error_response(ErrorCode.INVALID_REQUEST, f"Unknown subject '{subject}'")

    return _error_response(
        ErrorCode.INVALID_REQUEST,
        f"Unsupported mode '{mode}' for subject '{subject}'. Supported: ['backtest', 'paper']",
    )


# ``get_signals`` sources per-window signal/evaluation data from the same
# ``STRATEGY_EVALUATED`` / ``SIGNAL_GENERATED`` structured JSON log lines
# every engine already emits unconditionally on every bar evaluation
# (``flow_framework/v3/engine/structured_logger.py``), fetched via the same
# trading-worker log-proxy ``get_engine_logs`` uses. Holds/vetoes are
# included because ``STRATEGY_EVALUATED`` fires on every dispatch, not only
# on accepted (order-producing) signals. The optional ``diagnostics`` field is
# passed through verbatim so a strategy's own bounded
# ``set_evaluation_diagnostics`` payload — typically the gate that blocked an
# entry — is visible here and not just in the local decision ledger.
_SIGNAL_LOG_EVENT_TYPES: Final[frozenset] = frozenset({"STRATEGY_EVALUATED", "SIGNAL_GENERATED"})
_SIGNAL_LOG_MAX_PAGES: Final[int] = 50
_SIGNAL_LOG_PAGE_TAIL: Final[int] = 1000
_STRATEGY_EVALUATED_FIELDS: Final[Tuple[str, ...]] = (
    "instrument_id",
    "frequency",
    "evaluation_state",
    "evaluation_count",
    "signal_count",
    "execution_state",
    "evaluation_id",
    "decision_index",
    "decision_count",
    "signal_type",
    "effective_direction",
    "target_value",
    "current_position_quantity",
    "effective_order_quantity",
    "target_position_quantity",
    "order_type",
    "reason",
    "diagnostics",
)
_SIGNAL_GENERATED_FIELDS: Final[Tuple[str, ...]] = (
    "instrument_id",
    "signal_type",
    "direction",
    "value",
    "confidence",
    "order_type",
    "reason",
    "current_position_quantity",
    "effective_order_quantity",
    "target_position_quantity",
)


def _fetch_engine_signals_from_logs(
    engine_id: str, since_dt: Optional[datetime]
) -> List[Dict[str, Any]]:
    """Fetch STRATEGY_EVALUATED/SIGNAL_GENERATED events for an engine.

    Pages the trading worker's log-proxy endpoint (the same mechanism
    ``get_engine_logs`` uses) starting from offset 0 to cover the full
    ``since_dt`` window, not just the latest tail. Degrades to an empty
    result (not an error) when the trading worker URL is unset or the
    worker is unreachable, matching ``get_engine_logs``'s own convention.
    """
    from fastapi import HTTPException

    import rivus.server as server

    try:
        worker_url = server._get_trading_worker_url()
    except HTTPException:
        return []
    headers = server._internal_worker_headers()

    log_lines: List[str] = []
    offset = 0
    for _ in range(_SIGNAL_LOG_MAX_PAGES):
        try:
            resp = httpx.get(
                f"{worker_url}/jobs/{engine_id}/logs",
                headers=headers,
                params={"offset": offset, "tail": _SIGNAL_LOG_PAGE_TAIL},
                timeout=5.0,
            )
        except httpx.HTTPError:
            break
        if resp.status_code != 200:
            break
        log_lines.extend(line for line in resp.text.splitlines() if line.strip())
        next_offset = int(resp.headers.get("X-Log-Offset", offset))
        if next_offset <= offset:
            break
        offset = next_offset
    else:
        logger.warning(
            "get_signals_log_pagination_cap_hit",
            extra={"engine_id": engine_id, "pages": _SIGNAL_LOG_MAX_PAGES},
        )

    signals: List[Dict[str, Any]] = []
    for line in log_lines:
        try:
            entry = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(entry, dict):
            continue
        event_type = entry.get("event_type")
        if event_type not in _SIGNAL_LOG_EVENT_TYPES:
            continue
        timestamp = entry.get("timestamp")
        if not isinstance(timestamp, str):
            continue
        event_dt = _parse_date(timestamp)
        if since_dt is None or event_dt is None or event_dt < since_dt:
            continue
        item: Dict[str, Any] = {
            "engine_id": engine_id,
            "event_type": event_type,
            "timestamp": timestamp,
        }
        fields = (
            _STRATEGY_EVALUATED_FIELDS
            if event_type == "STRATEGY_EVALUATED"
            else _SIGNAL_GENERATED_FIELDS
        )
        for key in fields:
            if key in entry:
                item[key] = entry[key]
        signals.append(item)
    return signals


@_log_tool
def get_signals(engine_id: str, since: str = "1970-01-01T00:00:00Z") -> str:
    """Return recent signals for a paper engine."""
    clean_engine_id = engine_id.strip()
    if not clean_engine_id:
        return _error_response(ErrorCode.INVALID_REQUEST, "engine_id is required")
    caller_user_id = _session_user_id()
    if not caller_user_id:
        return _error_response(ErrorCode.AUTH_REQUIRED, "Authenticated session user is required")

    engine = get_engine_record(clean_engine_id)
    if isinstance(engine, dict):
        if str(engine.get("user_id") or "") not in (caller_user_id, ""):
            return _error_response(ErrorCode.NOT_FOUND, f"Paper engine '{engine_id}' not found")
    else:
        import rivus.server as server

        meta = server._get_job_store().get_engine_meta(clean_engine_id)
        if not isinstance(meta, dict):
            return _error_response(ErrorCode.NOT_FOUND, f"Paper engine '{engine_id}' not found")
        meta_user = meta.get("user_id")
        if str(meta_user or "") != caller_user_id:
            return _error_response(ErrorCode.NOT_FOUND, f"Paper engine '{engine_id}' not found")

    since_dt = _parse_date(since)
    signals = _fetch_engine_signals_from_logs(clean_engine_id, since_dt)

    return ok_envelope({"engine_id": engine_id, "signals": signals, "count": len(signals)})


# ---------------------------------------------------------------------------
# Tool: navigate_user
# ---------------------------------------------------------------------------


@_log_tool
def navigate_user(component: str, label: str, instructions: str) -> str:
    """Guide user to a UI component with natural language instructions.

    Args:
        component: UI component name (e.g., 'strategy_selector', 'backtest_runner')
        label: Short label for the action (e.g., 'Select a strategy')
        instructions: Clear, step-by-step instructions for the user

    Returns:
        JSON with status, message, and navigation metadata.
    """
    if not isinstance(component, str):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "component is required and must be a string"
        )
    if not isinstance(label, str):
        return _error_response(ErrorCode.INVALID_REQUEST, "label is required and must be a string")
    if not isinstance(instructions, str):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "instructions are required and must be a string"
        )

    component = component.strip()
    label = label.strip()
    instructions = instructions.strip()

    if not component or not label or not instructions:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "component, label, and instructions cannot be empty"
        )

    if len(label) > 200:
        label = label[:200]
    if len(instructions) > 1000:
        instructions = instructions[:1000]

    payload = enrich_navigate_payload(
        {
            "component": component,
            "label": label,
            "instructions": instructions,
        }
    )
    return ok_envelope(payload)


# ---------------------------------------------------------------------------
# Tool: emit_rich_block
# ---------------------------------------------------------------------------


@_log_tool
def emit_rich_block(block_json: str) -> str:
    """Emit a rich UI block (verdict, plan, kpis, job, ...) to the chat stream.

    The Rivus chat front-end renders these as inline cards instead of plain
    text. The block schema is defined by ``rivus/ui/src/components/ChatRichBlocks.jsx``
    — the only contract enforced here is that ``block_json`` parses to a JSON
    object with a non-empty ``"type"`` field. Validation beyond that is the
    renderer's responsibility (unknown types fall back to ``null``).

    Args:
        block_json: JSON-encoded object representing a single chat block.

    Returns:
        ADR-031 success envelope carrying
        ``{"type": "chat_block", "block": <parsed>}`` in ``data``, or an
        ADR-031 error envelope.
    """
    if not isinstance(block_json, str):
        return _error_response(ErrorCode.INVALID_REQUEST, "block_json must be a string")
    if len(block_json) > 200_000:
        return _error_response(ErrorCode.INVALID_REQUEST, "block_json too large")
    try:
        parsed = json.loads(block_json)
    except json.JSONDecodeError:
        return _error_response(ErrorCode.INVALID_REQUEST, "block_json must be valid JSON")
    if not isinstance(parsed, dict):
        return _error_response(ErrorCode.INVALID_REQUEST, "block_json must decode to a JSON object")
    block_type = parsed.get("type")
    if not isinstance(block_type, str) or not block_type.strip():
        return _error_response(
            ErrorCode.INVALID_REQUEST, "block must have a non-empty 'type' field"
        )
    # Normalize: strip surrounding whitespace so the frontend dispatcher
    # (which keys on exact ``type`` strings) does not render null for a
    # type that passed the non-empty check but contained padding.
    parsed["type"] = block_type.strip()
    return ok_envelope({"type": "chat_block", "block": parsed})


# ---------------------------------------------------------------------------
# Tool: show_mining_progress
# ---------------------------------------------------------------------------


@_log_tool
def show_mining_progress(
    id: str,
    status: str,
    progress: float,
    eta: str = "",
    campaigns_json: str = "[]",
    survivors_json: str = "[]",
) -> str:
    """Render an alpha-mining progress card in the chat UI.

    Call this immediately after ``start_autoresearch`` succeeds, and again on
    any meaningful status update (e.g. when the run completes). The card shows
    a progress bar, per-campaign bars, and the current survivor list.

    Args:
        id: Campaign / run identifier returned by ``start_autoresearch``
            (e.g. ``"a8f3c1"``). Shown in the card header. This value is also
            the autoresearch/campaign id the chat card uses to open its live
            SSE stream when ``campaign_id`` (below) is not supplied.
        status: One of ``"running"``, ``"done"``, ``"failed"``.
        progress: Completion fraction, **0.0–1.0** (e.g. ``0.45`` for 45 %).
        eta: Human-readable time-remaining string shown in the header
            (e.g. ``"~12 min"``). Empty string hides the field.
        campaigns_json: JSON array of per-campaign progress objects.
            Each entry: ``{"id": str, "evaluated": int, "survivors": int,
            "color": "accent"|"up"|"warn"|"info"|"violet", "pct": float}``.
            Pass ``"[]"`` when no per-campaign breakdown is available yet.
        survivors_json: JSON array of current survivors.
            Each entry: ``{"id": str, "ic": float, "ir": float, "sharpe": float,
            "corr": float, "decay": str, "spark": list[float], "strong": bool}``.
            Only populate the fields you have — the UI renders a stat column only
            when the field is present and a finite number (sparse payloads are
            fine; a survivor with just ``id`` and ``sharpe`` shows one column).
            At minimum include ``id`` and at least one of ``sharpe`` or ``ic``.
            Pass ``"[]"`` when no survivors yet.

    Returns:
        ADR-031 success envelope carrying
        ``{"type": "chat_block", "block": {...}}`` in ``data``, or an
        ADR-031 error envelope on bad input.
    """
    # Validate id
    if not isinstance(id, str) or not id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "id must be a non-empty string")
    # Validate status
    valid_statuses = {"running", "done", "failed"}
    if status not in valid_statuses:
        return _error_response(
            ErrorCode.INVALID_REQUEST, f"status must be one of {sorted(valid_statuses)}"
        )
    # Validate progress
    try:
        progress_f = float(progress)
    except (TypeError, ValueError):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "progress must be a number between 0.0 and 1.0"
        )
    if not 0.0 <= progress_f <= 1.0:
        return _error_response(ErrorCode.INVALID_REQUEST, "progress must be between 0.0 and 1.0")
    # Parse optional arrays
    try:
        campaigns = json.loads(campaigns_json) if campaigns_json else []
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "campaigns_json must be a valid JSON array"
        )
    if not isinstance(campaigns, list):
        return _error_response(ErrorCode.INVALID_REQUEST, "campaigns_json must be a JSON array")
    try:
        survivors = json.loads(survivors_json) if survivors_json else []
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "survivors_json must be a valid JSON array"
        )
    if not isinstance(survivors, list):
        return _error_response(ErrorCode.INVALID_REQUEST, "survivors_json must be a JSON array")

    block = {
        "type": "job",
        "kind": "mining",
        "id": id.strip(),
        "status": status,
        "progress": progress_f,
        "eta": str(eta) if eta else "",
        "campaigns": campaigns,
        "survivors": survivors,
    }
    return ok_envelope({"type": "chat_block", "block": block})


# ---------------------------------------------------------------------------
# Tool: show_training_progress
# ---------------------------------------------------------------------------


@_log_tool
def show_training_progress(
    id: str,
    status: str,
    progress: float,
    fold: str = "",
    epoch: str = "",
    chart_json: str = "",
) -> str:
    """Render an ML training progress card in the chat UI.

    Call this immediately after ``start_ml_training`` succeeds, and again when
    training completes or fails. The card shows a progress bar and an optional
    fold-IC chart.

    Args:
        id: Job identifier returned by ``start_ml_training``
            (e.g. ``"job-42"``). Shown in the card header.
        status: One of ``"running"``, ``"done"``, ``"failed"``.
        progress: Completion fraction, **0.0–1.0** (e.g. ``0.30`` for 30 %).
        fold: Human-readable current fold label (e.g. ``"3/10"``).
            Empty string hides the field.
        epoch: Human-readable current epoch label (e.g. ``"42/100"``).
            Empty string hides the field.
        chart_json: Optional JSON object for the fold-IC sparkline chart.
            Shape: ``{"label": str, "folds": [{"series": [float, ...]}, ...]}``.
            The UI skips the chart section entirely when this is empty or the
            folds array contains no data points.

    Returns:
        ADR-031 success envelope carrying
        ``{"type": "chat_block", "block": {...}}`` in ``data``, or an
        ADR-031 error envelope on bad input.
    """
    # Validate id
    if not isinstance(id, str) or not id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "id must be a non-empty string")
    # Validate status
    valid_statuses = {"running", "done", "failed"}
    if status not in valid_statuses:
        return _error_response(
            ErrorCode.INVALID_REQUEST, f"status must be one of {sorted(valid_statuses)}"
        )
    # Validate progress
    try:
        progress_f = float(progress)
    except (TypeError, ValueError):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "progress must be a number between 0.0 and 1.0"
        )
    if not 0.0 <= progress_f <= 1.0:
        return _error_response(ErrorCode.INVALID_REQUEST, "progress must be between 0.0 and 1.0")
    # Parse optional chart
    chart: dict = {}
    if chart_json:
        try:
            chart = json.loads(chart_json)
        except json.JSONDecodeError:
            return _error_response(
                ErrorCode.INVALID_REQUEST, "chart_json must be valid JSON or empty"
            )
        if not isinstance(chart, dict):
            return _error_response(
                ErrorCode.INVALID_REQUEST, "chart_json must be a JSON object or empty"
            )

    block: dict = {
        "type": "job",
        "kind": "training",
        "id": id.strip(),
        "status": status,
        "progress": progress_f,
        "fold": str(fold) if fold else "",
        "epoch": str(epoch) if epoch else "",
    }
    if chart:
        block["chart"] = chart
    return ok_envelope({"type": "chat_block", "block": block})


# ---------------------------------------------------------------------------
# Tool: start_ml_training
# ---------------------------------------------------------------------------


def _resolve_default_worldview_id(base: str) -> tuple[Optional[str], Optional[str]]:
    """Return ``(worldview_id, error)`` from ``GET /api/worldviews``.

    Used by ``start_ml_training`` as a fallback when the caller omits
    ``worldview_id`` (a required field on the server). The two-element tuple
    lets the caller distinguish three outcomes that previously all collapsed
    to ``None``:

    * ``("wv_abc", None)``      — success, first configured worldview.
    * ``(None, None)``          — endpoint reachable, response well-formed,
      but no worldviews exist. Caller should steer the user to the
      Worldviews panel.
    * ``(None, "<detail>")``    — endpoint unreachable, returned an HTTP
      error, or returned a malformed payload. Caller should surface the
      connectivity failure verbatim rather than blaming missing config.
    """
    try:
        resp = _mcp_http_get(
            f"{base}/api/worldviews",
            headers=_session_auth_headers(),
            timeout=10.0,
        )
    except httpx.HTTPError as exc:
        return None, f"could not reach worldviews endpoint: {exc}"
    if resp.status_code >= 400:
        return None, (f"worldviews endpoint returned HTTP {resp.status_code}: {resp.text[:200]}")
    try:
        data = resp.json()
    except json.JSONDecodeError as exc:
        return None, f"worldviews endpoint returned non-JSON response: {exc}"
    worldviews = data.get("worldviews") if isinstance(data, dict) else None
    if not isinstance(worldviews, list):
        return None, "worldviews endpoint returned malformed payload (expected list)"
    if not worldviews:
        # Empty but well-formed — no worldviews configured. Not an error
        # reason; caller surfaces the "create one" message.
        return None, None
    first = worldviews[0]
    if not isinstance(first, dict):
        return None, "worldviews endpoint returned malformed worldview entry"
    wv_id = first.get("id")
    if isinstance(wv_id, str) and wv_id:
        return wv_id, None
    return None, "worldviews endpoint returned worldview without a valid id"


def _resolve_worldview_data_contract(
    base: str, worldview_id: str
) -> tuple[Optional[dict[str, list[Any]]], Optional[str]]:
    """Return the tradable + reference data contract for ``worldview_id``.

    Fetches ``GET /api/worldviews/{worldview_id}`` (full detail) and reads the
    static universe, rolling prediction filters, and reference instruments.
    """
    try:
        resp = _mcp_http_get(
            f"{base}/api/worldviews/{worldview_id}",
            headers=_session_auth_headers(),
            timeout=10.0,
        )
    except httpx.HTTPError as exc:
        return None, f"could not reach worldview '{worldview_id}': {exc}"
    if resp.status_code >= 400:
        return None, (
            f"worldview '{worldview_id}' lookup returned HTTP {resp.status_code}: {resp.text[:200]}"
        )
    try:
        detail = resp.json()
    except json.JSONDecodeError as exc:
        return None, f"worldview '{worldview_id}' returned non-JSON response: {exc}"
    if not isinstance(detail, dict):
        return None, f"worldview '{worldview_id}' returned malformed payload (expected object)"
    # Canonical shape stores the universe under ``universe`` (WorldviewModel);
    # ``instruments`` is accepted as an alias. Prefer whichever is present and
    # non-empty — never merge, never default.
    raw = detail.get("instruments")
    if not raw:
        raw = detail.get("universe")
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        return None, f"worldview '{worldview_id}' universe is malformed (expected list)"
    if not all(isinstance(i, str) and i for i in raw):
        return None, f"worldview '{worldview_id}' universe contains a non-string instrument id"

    prediction_universes = detail.get("prediction_universes") or []
    if not isinstance(prediction_universes, list) or not all(
        isinstance(f, dict) for f in prediction_universes
    ):
        return None, (
            f"worldview '{worldview_id}' prediction_universes must be a JSON array "
            "of filter objects"
        )

    reference_instruments = detail.get("reference_instruments") or []
    if not isinstance(reference_instruments, list):
        return None, f"worldview '{worldview_id}' reference_instruments must be a list"

    if not raw and not prediction_universes:
        return None, (
            f"worldview '{worldview_id}' has no instruments — configure its "
            "universe or prediction_universes in the Worldviews panel first"
        )

    return {
        "instruments": list(raw),
        "prediction_universes": list(prediction_universes),
        "reference_instruments": list(reference_instruments),
    }, None


def _resolve_worldview_instruments(
    base: str, worldview_id: str
) -> tuple[Optional[list[str]], Optional[str]]:
    """Return ``(instruments, error)`` for ``worldview_id`` from the server."""
    contract, err = _resolve_worldview_data_contract(base, worldview_id)
    if contract is None:
        return None, err
    instruments = contract["instruments"]
    if not instruments:
        return None, (
            f"worldview '{worldview_id}' has no instruments — configure its "
            "universe in the Worldviews panel first"
        )
    return [str(inst) for inst in instruments], None


@_log_tool
def start_ml_training(params_json: str) -> str:
    """Enqueue an ML training job via the Rivus HTTP API.

    IMPORTANT: ALWAYS call ``get_ml_training_setup`` first. Training fails
    immediately if bar data is missing for the worldview-derived date window
    or universe — the readiness check surfaces that before the job starts.

    ``params_json`` must be an object with ``lookback_bars``, ``worldview_id``
    and ``model_backend``. Optional: ``label_type``, ``universe``,
    ``feature_source``, ``alpha_signal_ids``, ``name``. Date fields are not
    accepted here: the server derives the training window from the worldview.

    ``worldview_id`` is required. Chat should pass the active worldview from
    the UI/session instead of resolving a default behind the user's back.

    ``model_backend`` is required — pick one of the E2E-tested backends listed
    in ``get_ml_training_setup`` → ``available_backends`` (lightgbm, xgboost,
    tra, double_ensemble). There is no default; omitting it fails loud.

    Use the non-date fields from the ``suggested`` block returned by
    ``get_ml_training_setup``; the date window still comes from the worldview.
    """
    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.INVALID_SPEC, "RIVUS_INTERNAL_API_URL is required for hosted ML tools"
        )
    try:
        body = json.loads(params_json)
    except (json.JSONDecodeError, TypeError):
        return _error_response(ErrorCode.INVALID_REQUEST, "params_json must be a JSON object")

    if not isinstance(body, dict):
        return _error_response(ErrorCode.INVALID_REQUEST, "params_json must be a JSON object")

    forbidden_dates = sorted({"start_date", "end_date", "splits"} & set(body))
    if forbidden_dates:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            f"ML training dates are derived from the worldview; remove unsupported field(s): {', '.join(forbidden_dates)}",
        )

    required = ("lookback_bars", "worldview_id", "model_backend")
    missing = [k for k in required if k not in body]
    if missing:
        return _error_response(
            ErrorCode.INVALID_REQUEST, f"Missing required fields: {', '.join(missing)}"
        )

    supplied_wv = body.get("worldview_id")
    if not (isinstance(supplied_wv, str) and supplied_wv.strip()):
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "worldview_id is required. Use the active worldview from the chat/session and retry ML training.",
        )

    try:
        resp = _mcp_http_post(
            f"{base}/api/ml/train",
            json=body,
            headers=_internal_api_auth_headers(base),
            timeout=120.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error calling ML train API: {exc}")

    if resp.status_code >= 400:
        detail = resp.text[:500]
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"ML train API returned {resp.status_code}: {detail}"
        )

    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(ErrorCode.API_UNAVAILABLE, "ML train API returned non-JSON response")

    job_id = data.get("job_id")
    api_status = data.get("status")
    if not job_id:
        return _error_response(ErrorCode.NOT_FOUND, "ML train API response missing job_id")

    instructions = (
        f"Job {job_id} is running ({api_status or 'unknown'}). "
        "Open ML Training to watch logs and metrics."
    )
    enriched = enrich_navigate_payload(
        {
            "component": "ml_training",
            "label": "View ML training",
            "instructions": instructions,
        }
    )
    return ok_envelope(
        {
            "component": "ml_training",
            "label": enriched.get("label", "View ML training"),
            "instructions": instructions,
            "job_id": job_id,
            "job_status": api_status or "running",
            "path": enriched.get("path", "/ml-training"),
        }
    )


@_log_tool
def list_ml_jobs(limit: int = 50) -> str:
    """List ML training jobs visible to the session user."""
    if not isinstance(limit, int) or limit < 1 or limit > 500:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "limit must be an integer between 1 and 500"
        )
    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.INVALID_SPEC, "RIVUS_INTERNAL_API_URL is required for hosted ML tools"
        )

    try:
        resp = _mcp_http_get(
            f"{base}/api/ml/jobs",
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error listing ML jobs: {exc}")

    if resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"ML jobs API returned {resp.status_code}: {resp.text[:500]}"
        )
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(ErrorCode.API_UNAVAILABLE, "ML jobs API returned non-JSON response")

    jobs = data.get("jobs", []) if isinstance(data, dict) else []
    if not isinstance(jobs, list):
        return _error_response(ErrorCode.API_UNAVAILABLE, "ML jobs API returned malformed payload")
    rows = [j for j in jobs if isinstance(j, dict)][:limit]
    return ok_envelope(
        {
            "jobs": rows,
            "count": len(jobs),
            "returned": len(rows),
            "running_count": sum(
                (
                    1
                    for j in jobs
                    if isinstance(j, dict) and j.get("status") in {"queued", "running"}
                )
            ),
        }
    )


@_log_tool
def get_ml_job(job_id: str) -> str:
    """Return detailed status, metrics, and logs for one ML training job."""
    if not job_id or not re.fullmatch(r"[A-Za-z0-9_.:-]+", job_id):
        return _error_response(ErrorCode.INVALID_REQUEST, "job_id contains unsupported characters")
    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.INVALID_SPEC, "RIVUS_INTERNAL_API_URL is required for hosted ML tools"
        )

    try:
        resp = _mcp_http_get(
            f"{base}/api/ml/jobs/{urllib.parse.quote(job_id, safe='')}",
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error reading ML job: {exc}")

    if resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"ML job API returned {resp.status_code}: {resp.text[:500]}"
        )
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(ErrorCode.API_UNAVAILABLE, "ML job API returned non-JSON response")
    return ok_envelope({"job": data})


@_log_tool
def list_ml_models(limit: int = 50) -> str:
    """List trained ML models visible to the ML Training surface."""
    if not isinstance(limit, int) or limit < 1 or limit > 500:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "limit must be an integer between 1 and 500"
        )
    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.INVALID_SPEC, "RIVUS_INTERNAL_API_URL is required for hosted ML tools"
        )

    try:
        resp = _mcp_http_get(
            f"{base}/api/ml/models",
            params={"limit": limit},
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error listing ML models: {exc}")

    if resp.status_code >= 400:
        if resp.status_code == 404:
            try:
                detail = resp.json().get("detail")
            except json.JSONDecodeError:
                detail = None
            if detail == "No trained model artifacts found":
                return ok_envelope(
                    {
                        "models": [],
                        "count": 0,
                        "returned": 0,
                        "active_model_id": None,
                        "detail": detail,
                    }
                )
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            f"ML models API returned {resp.status_code}: {resp.text[:500]}",
        )
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "ML models API returned non-JSON response"
        )

    models = data.get("models", []) if isinstance(data, dict) else []
    if not isinstance(models, list):
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "ML models API returned malformed payload"
        )
    rows = [m for m in models if isinstance(m, dict)]
    return ok_envelope(
        {
            "models": rows,
            "count": data.get("total", len(models)) if isinstance(data, dict) else len(models),
            "returned": len(rows),
            "active_model_id": next((m.get("model_id") for m in rows if m.get("is_active")), None),
        }
    )


@_log_tool
def get_ml_model(model_id: str) -> str:
    """Return detailed metadata for one trained ML model."""
    if not model_id or not re.fullmatch(r"[A-Za-z0-9_.:-]+", model_id):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "model_id contains unsupported characters"
        )
    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.INVALID_SPEC, "RIVUS_INTERNAL_API_URL is required for hosted ML tools"
        )

    try:
        resp = _mcp_http_get(
            f"{base}/api/ml/models/{urllib.parse.quote(model_id, safe='')}",
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error reading ML model: {exc}")

    if resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            f"ML model API returned {resp.status_code}: {resp.text[:500]}",
        )
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(ErrorCode.API_UNAVAILABLE, "ML model API returned non-JSON response")
    return ok_envelope({"model": data})


_ML_EXPERIMENT_ALLOWED_KEYS = frozenset(
    {
        "label_type",
        "lookback_bars",
        "universe",
        "feature_source",
        "alpha_signal_ids",
        "worldview_id",
        "model_backend",
        "model_id",
        "name",
        "hypothesis",
        "max_days",
        "alpha_pool_top_n",
        "min_train_samples",
        "lgb_n_estimators",
        "lgb_learning_rate",
        "lgb_max_depth",
        "lgb_num_leaves",
        "lgb_feature_fraction",
        "lgb_bagging_fraction",
        "lgb_lambda_l1",
        "lgb_lambda_l2",
        "n_seeds",
        "feature_selection_enabled",
        "feature_selection_top_k",
        "feature_normalization",
        "feature_normalization_clip",
        "cs_rank_normalize_features",
        "sample_weighting",
    }
)


@_log_tool
def start_ml_experiment(params_json: str) -> str:
    """Start a bounded ML research experiment via the standard training worker.

    This is the Agent SDK research-loop primitive. It accepts only whitelisted
    ML knobs, tags the run as an experiment, and relies on the Rivus server's
    Pydantic bounds before dispatching to the compute worker.
    """
    try:
        body = json.loads(params_json)
    except (json.JSONDecodeError, TypeError):
        return _error_response(ErrorCode.INVALID_REQUEST, "params_json must be a JSON object")
    if not isinstance(body, dict):
        return _error_response(ErrorCode.INVALID_REQUEST, "params_json must be a JSON object")

    unknown = sorted(set(body) - _ML_EXPERIMENT_ALLOWED_KEYS)
    if unknown:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "Unsupported ML experiment key(s): "
            + ", ".join(unknown)
            + ". Use bounded model/preprocessing knobs only.",
        )
    if not isinstance(body.get("hypothesis"), str) or not body.get("hypothesis", "").strip():
        return _error_response(
            ErrorCode.INVALID_REQUEST, "ML experiments require a short natural-language hypothesis"
        )
    if not isinstance(body.get("model_backend"), str) or not body.get("model_backend", "").strip():
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "ML experiments require an explicit model_backend (no default) — pick one of the E2E-tested backends from get_ml_training_setup → available_backends (lightgbm, xgboost, tra, double_ensemble).",
        )

    body["experiment"] = True
    body.setdefault("name", "ML experiment")
    body.setdefault(
        "model_id", f"ml-experiment-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
    )
    return start_ml_training(json.dumps(body))


# ---------------------------------------------------------------------------
# Tool: get_ml_training_setup
# ---------------------------------------------------------------------------


@_log_tool
def get_ml_training_setup(worldview_id: str) -> str:
    """Check bar-cache coverage and return a ready-to-use ML training config.

    ALWAYS call this before ``start_ml_training`` to verify that the bar cache
    covers the worldview-derived training window and universe. Training will
    fail immediately if bar data is missing — this call prevents that.

    Returns a JSON object with:
    - ``instruments``: list of available instruments with ``bar_start``/``bar_end``
      (filtered to the required worldview universe)
    - ``suggested``: non-date params for ``start_ml_training``; dates stay worldview-derived
    - ``warnings``: list of issues that would cause training to fail
    - ``alpha_pool_available`` / ``alpha_count``: whether alpha signals can be added
    """
    if not isinstance(worldview_id, str) or not worldview_id.strip():
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "worldview_id is required. Use the active worldview from the chat/session before checking ML training setup.",
        )
    worldview_id = worldview_id.strip()

    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.INVALID_SPEC, "RIVUS_INTERNAL_API_URL is required for hosted ML tools"
        )
    params = {"worldview_id": worldview_id}
    try:
        resp = _mcp_http_get(
            f"{base}/api/ml/training-readiness",
            params=params,
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"HTTP error checking ML training readiness: {exc}"
        )

    if resp.status_code >= 400:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            f"Training readiness check returned {resp.status_code}: {resp.text[:300]}",
        )

    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Training readiness endpoint returned non-JSON"
        )

    return ok_envelope(data)


# ---------------------------------------------------------------------------
# Tool: start_autoresearch
# ---------------------------------------------------------------------------


@_log_tool
def start_autoresearch(
    worldview_id: str,
    runner: str,
    target_accepted_count: int,
    alpha_family: Optional[str] = None,
    description: Optional[str] = None,
    max_loops: int = DEFAULT_MAX_LOOPS,
    is_start: Optional[str] = None,
    is_end: Optional[str] = None,
    oos_start: Optional[str] = None,
    oos_end: Optional[str] = None,
    launch_mode: Optional[str] = None,
    template_id: Optional[str] = None,
    launch_spec: Optional[Dict[str, Any]] = None,
) -> str:
    """Kick off an alpha-mining research campaign via the Rivus HTTP API.

    Like ``start_ml_training``, this tool runs in-process with FastAPI but
    cannot call async routes directly without circular imports. When
    ``RIVUS_INTERNAL_API_URL`` is set (e.g. ``http://127.0.0.1:8000``), this
    tool POSTs to ``/api/research/autoresearch``.

    ``worldview_id`` is required. The worldview is authoritative for universe
    membership; this tool does not accept or forward a separate ``universe``.

    This public tool is alpha-only. ``runner`` is required and must be
    ``"cloud_agent_worker"`` — Rivus-managed cloud research where the agent
    worker drives the mining loop. The server never silently chooses a runner
    from missing configuration.

    ``worldview_id`` is the **primary driver** of an alpha-mining campaign — it
    links results to a worldview in rivus/database/worldviews.json (e.g.
    ``crypto-17-1d``) and supplies the universe, IS/OOS dates,
    and research direction. Strongly recommended for any alpha-mining run.

    ``alpha_family`` is an **optional human-readable label** describing the
    alpha family being explored (e.g. ``"prediction_cs"``, ``"momentum_cs"``).
    It is NOT validated against ``worldview strategy catalog`` — alpha mining is the
    research stage that produces signals BEFORE they become deployable
    strategies. ``worldview strategy catalog`` is reserved for the backtest/live path
    (``run_backtest``, ``start_engine``, ``configure_strategy``), never for
    alpha mining. Defaults to ``None``.

    ``description`` is optional — the server synthesises a default when omitted.

    IS/OOS dates (``is_start``, ``is_end``, ``oos_start``, ``oos_end``) are
    optional. When omitted the endpoint inherits them from the active
    worldview's ``is_period`` / ``oos_period``. Dates that are supplied are
    still validated here so the client gets a fast, descriptive error instead
    of a 422 from the API layer.
    """
    if not worldview_id or not str(worldview_id).strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "worldview_id is required")
    # NOTE: alpha_family is a free-form label for the alpha family being mined,
    # not a worldview strategy catalog key. Alpha mining produces signals BEFORE they
    # become deployable strategies, so worldview strategy catalog validation does not
    # apply here. Backtest/live tools (run_backtest, start_engine) still
    # validate strategy_id against worldview strategy catalog as appropriate.

    if not isinstance(max_loops, int) or not (1 <= max_loops <= 1_000_000):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "max_loops must be an integer between 1 and 1000000"
        )
    if not isinstance(target_accepted_count, int) or target_accepted_count < 1:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "target_accepted_count must be an integer >= 1"
        )
    if runner != "cloud_agent_worker":
        return _error_response(
            ErrorCode.INVALID_REQUEST, "runner is required and must be 'cloud_agent_worker'"
        )

    is_dt = ie_dt = oos_s_dt = oos_e_dt = None
    if is_start is not None:
        is_dt = _parse_date(is_start)
        if is_dt is None:
            return _error_response(
                ErrorCode.INVALID_REQUEST,
                f"Invalid is_start: '{is_start}'. Use ISO format (YYYY-MM-DD).",
            )
    if is_end is not None:
        ie_dt = _parse_date(is_end)
        if ie_dt is None:
            return _error_response(
                ErrorCode.INVALID_REQUEST,
                f"Invalid is_end: '{is_end}'. Use ISO format (YYYY-MM-DD).",
            )
    if oos_start is not None:
        oos_s_dt = _parse_date(oos_start)
        if oos_s_dt is None:
            return _error_response(
                ErrorCode.INVALID_REQUEST,
                f"Invalid oos_start: '{oos_start}'. Use ISO format (YYYY-MM-DD).",
            )
    if oos_end is not None:
        oos_e_dt = _parse_date(oos_end)
        if oos_e_dt is None:
            return _error_response(
                ErrorCode.INVALID_REQUEST,
                f"Invalid oos_end: '{oos_end}'. Use ISO format (YYYY-MM-DD).",
            )
    if is_dt is not None and ie_dt is not None and is_dt >= ie_dt:
        return _error_response(ErrorCode.INVALID_REQUEST, "is_start must be before is_end")
    if oos_s_dt is not None and oos_e_dt is not None and oos_s_dt >= oos_e_dt:
        return _error_response(ErrorCode.INVALID_REQUEST, "oos_start must be before oos_end")
    if ie_dt is not None and oos_s_dt is not None and ie_dt > oos_s_dt:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "is_end must not be after oos_start (IS/OOS must not overlap)",
        )

    worldview_id = _resolve_worldview_name_to_id(worldview_id)

    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.INVALID_SPEC,
            "RIVUS_INTERNAL_API_URL is not configured; start the Rivus server or set it to the internal API base URL.",
        )

    body: Dict[str, Any] = {
        "description": description,
        "alpha_family": alpha_family,
        "max_loops": max_loops,
        "target_accepted_count": target_accepted_count,
        "is_start": is_start,
        "is_end": is_end,
        "oos_start": oos_start,
        "oos_end": oos_end,
        "worldview_id": worldview_id,
        "runner": runner,
    }
    if launch_spec is not None:
        body["launch_spec"] = launch_spec
    try:
        resp = _mcp_http_post(
            f"{base}/api/research/autoresearch",
            json=body,
            headers=_internal_api_auth_headers(base),
            timeout=AUTORESEARCH_LAUNCH_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"HTTP error calling autoresearch API: {exc}"
        )

    if resp.status_code >= 400:
        detail = resp.text[:500]
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"Autoresearch API returned {resp.status_code}: {detail}"
        )

    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Autoresearch API returned non-JSON response"
        )

    job_id = data.get("job_id")
    api_status = data.get("status")
    if api_status == "needs_interview" and data.get("launch_ready") is False:
        return ok_envelope(
            {
                "status": "needs_interview",
                "needs_interview": True,
                "launch_ready": False,
                "launch_mode": data.get("launch_mode"),
                "missing_fields": data.get("missing_fields", []),
                "questions": data.get("questions", []),
                "template_suggestions": data.get("template_suggestions", []),
                "message": "Alpha launch needs a short research interview before starting.",
            }
        )
    if not job_id:
        return _error_response(ErrorCode.NOT_FOUND, "Autoresearch API response missing job_id")

    instructions = f"Job {job_id} started. Open Alpha Mining to watch progress."
    enriched = enrich_navigate_payload(
        {
            "component": "alpha_mining",
            "label": "Open Alpha Mining",
            "instructions": instructions,
        }
    )
    return ok_envelope(
        {
            "component": "alpha_mining",
            "label": enriched.get("label", "Open Alpha Mining"),
            "instructions": instructions,
            "path": enriched.get("path", "/alpha-pool"),
            "job_id": job_id,
            "job_status": api_status or "running",
        }
    )


# ---------------------------------------------------------------------------
# User-defined alpha storage helpers
# ---------------------------------------------------------------------------


def _tools_ml_user_alpha():
    """Return tools_ml with monkeypatched compatibility names mirrored across."""
    from rivus.mcp import tools_ml as ml

    for name in (
        "get_user_database_dir",
        "_session_user_id",
        "_ast_validate",
        "_get_signal_dao",
        "_get_signal_storage_backend",
        "_resolve_user_alpha_worldview_id",
        "_user_alpha_backend",
    ):
        if name in globals():
            setattr(ml, name, globals()[name])
    return ml


def _load_user_alpha(user_id: str, alpha_id: str) -> Optional[Dict[str, Any]]:
    return _tools_ml_user_alpha()._load_user_alpha(user_id, alpha_id)


def _load_all_user_alphas(user_id: str) -> List[Dict[str, Any]]:
    return _tools_ml_user_alpha()._load_all_user_alphas(user_id)


def _remove_user_alpha(user_id: str, alpha_id: str) -> bool:
    return _tools_ml_user_alpha()._remove_user_alpha(user_id, alpha_id)


# ---------------------------------------------------------------------------
# Tool: define_alpha
# ---------------------------------------------------------------------------


@_log_tool
def define_alpha(name: str, description: str, code: str) -> str:
    return _tools_ml_user_alpha().define_alpha(name=name, description=description, code=code)


# ---------------------------------------------------------------------------
# Tool: list_user_alphas
# ---------------------------------------------------------------------------


@_log_tool
def list_user_alphas() -> str:
    return _tools_ml_user_alpha().list_user_alphas()


# ---------------------------------------------------------------------------
# Tool: delete_user_alpha
# ---------------------------------------------------------------------------


@_log_tool
def delete_user_alpha(alpha_id: str) -> str:
    return _tools_ml_user_alpha().delete_user_alpha(alpha_id=alpha_id)


# ---------------------------------------------------------------------------
# ADR-021: compute IC dispatch tools — re-exported from tools_research
# ---------------------------------------------------------------------------

# ML research campaign launcher — re-exported from tools_ml so the agent's
# tool auto-discovery (rivus/agent/rivus_actions.py) exposes it to chat.
from rivus.mcp.tools_auth import (  # noqa: E402, F401
    auth_login,
    auth_me,
)
from rivus.mcp.tools_code import (  # noqa: E402, F401
    get_user_code,
    submit_user_code,
)
from rivus.mcp.tools_contract import get_contract  # noqa: E402, F401
from rivus.mcp.tools_guides import (  # noqa: E402, F401
    get_agent_startup_guide,
    get_guide,
)
from rivus.mcp.tools_live_sync import (  # noqa: E402, F401
    check_integration_readiness,
    get_engine_logs,
    get_engine_trades,
    get_paper_strategy_status,
    get_strategy_run_history,
    get_strategy_status,
    get_strategy_sync_requirements,
    get_trade_intents,
    record_execution_events,
    report_strategy_execution_state,
    start_paper_strategy,
    start_strategy,
    submit_strategy,
)
from rivus.mcp.tools_ml import (
    get_ml_diagnostics,  # noqa: E402, F401
    get_ml_job_logs,  # noqa: E402, F401
    start_ml_research_campaign,  # noqa: E402, F401
    write_ml_experiment_result,  # noqa: E402, F401
)
from rivus.mcp.tools_research import (
    cancel_backtest,  # noqa: E402, F401
    data_adapters_status,  # noqa: E402, F401
    dispatch_eval,  # noqa: E402, F401
    get_artifact_chunk,  # noqa: E402, F401
    get_artifact_ticket,  # noqa: E402, F401
    get_backtest_artifacts,  # noqa: E402, F401
    get_backtest_job,  # noqa: E402, F401
    get_backtest_logs,  # noqa: E402, F401
    list_backtests,  # noqa: E402, F401
    poll_compute_job,  # noqa: E402, F401
    research_symbol_enrichment,  # noqa: E402, F401
    resume_campaign,  # noqa: E402, F401
    submit_alpha,  # noqa: E402, F401
    submit_formula_alpha,  # noqa: E402, F401
    validate_formula_alpha,  # noqa: E402, F401
    write_loop_proposals,  # noqa: E402, F401
)
from rivus.mcp.tools_workflows import (  # noqa: E402, F401
    create_workflow_run,
    get_workflow_dag,
    get_workflow_lineage,
    get_workflow_next_step,
    get_workflow_run,
    get_workflow_state,
    list_workflows,
    record_workflow_event,
)
