"""Rivus FastAPI proxy server -- bridges web UI to agent subprocesses."""

import asyncio
import concurrent.futures
import copy
import csv
import datetime
import functools
import hashlib
import itertools
import json
import logging
import math
import os
import re
import secrets
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Iterable, Iterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    AsyncGenerator,
    AsyncIterator,
    Callable,
    Dict,
    Final,
    Generic,
    List,
    Literal,
    NamedTuple,
    Optional,
    Sequence,
    TypeVar,
    Union,
)

from fastapi import (
    BackgroundTasks,
    Body,
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi import (
    Path as ApiPath,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from sse_starlette.sse import EventSourceResponse

import rivus.auth as _auth
from flow_framework.v3.cli.deprecation import CLI_DEPRECATION_ENV
from flow_framework.v3.config import VALID_FREQUENCIES as V3_VALID_FREQUENCIES
from flow_framework.v3.data.field_ingestion.definitions import external_field_definitions
from flow_framework.v3.fields.errors import FieldCoverageError
from flow_framework.v3.fields.field_store import FieldStore
from rivus import app_context as _app_context
from rivus import engine_registry
from rivus import worldviews as _worldview_store
from rivus.agent.chat_blocks import extract_chat_blocks_from_stream_chunk
from rivus.agent.dispatch_proposals import proposal_payload_has_entries
from rivus.agent.navigation_cards import navigation_hints_from_stream_chunk
from rivus.agent.pipeline import PostProcessor
from rivus.agent.stream_chunk import (
    extract_stream_text,
    iter_tool_result_blocks,
    iter_tool_use_blocks,
)
from rivus.agent_worker_affinity import (
    AgentWorkerAffinity,
    agent_worker_affinity_from_record,
    agent_worker_affinity_key,
)
from rivus.alert_thresholds import check_violations, load_thresholds
from rivus.alpha_acceptance import load_acceptance_criteria, save_acceptance_criteria
from rivus.auth import (
    LOGIN_PASSWORD_MAX_LENGTH,
    LOGIN_PASSWORD_MIN_LENGTH,
    LOGIN_USERNAME_MAX_LENGTH,
    LOGIN_USERNAME_MIN_LENGTH,
    RIVUS_USER_TOKEN_HEADER,
    USER_TOKEN_TTL_SECONDS,  # noqa: F401
    create_token,  # noqa: F401
    create_user_token,  # noqa: F401
    extract_session_user,
    require_session_token,  # noqa: F401
    verify_token,
)
from rivus.engine_registry import PlatformScopeReason
from rivus.mcp.cors import McpCorsMiddleware


def _current_auth():
    """Return the active rivus.auth module currently loaded in sys.modules."""
    import rivus.auth as _active_auth

    return _active_auth


# Compatibility exports for legacy call sites and fixtures that patch
# ``rivus.server.extract_rivus_user`` or ``rivus.server.resolve_bearer_credential``
# directly. Both names delegate to the canonical implementations in ``rivus.auth``.
def extract_rivus_user(x_rivus_token: Optional[str]) -> Optional[str]:
    return _current_auth().extract_rivus_user(x_rivus_token)


def resolve_bearer_credential(token: Optional[str]) -> Optional[Any]:
    return _current_auth().resolve_bearer_credential(token)


from rivus.autoresearch_constants import CAMPAIGN_LAUNCH_LOCK_FLAG, WORLDVIEW_ID_PATTERN
from rivus.backfill import logic as _backfill_logic
from rivus.billing import UsageSummary
from rivus.campaign_events import CampaignEventType
from rivus.campaign_mode import CampaignMode
from rivus.catalog.api import (
    ensure_field_catalog_store,
    list_instruments_by_asset_class,
    resolve_fetch_instrument_ids,
    set_catalog_store,
)
from rivus.config import (
    _RESERVED_USER_IDS,
    get_database_dir,
    is_dev_or_validate_env,
    is_local_env,
)
from rivus.config import get_user_database_dir as _validate_user_dir  # noqa: F401
from rivus.credential_store import INTEGRATION_KEYS, get_store  # noqa: F401
from rivus.edge_verify import (
    EDGE_EXEMPT_PATHS,
    EDGE_ORIGIN_AUTH_HEADER,
    edge_secret_configured,
    is_edge_verified,
)
from rivus.email_service import email_delivery_status, send_reset_email  # noqa: F401
from rivus.health import compute_health_score, health_label
from rivus.import_artifacts import resolve_existing_import_artifact
from rivus.internal_service_client import (
    async_internal_service_request as _async_internal_service_request,
)
from rivus.internal_service_client import (
    fetch_gcp_id_token as _fetch_gcp_id_token,
)
from rivus.internal_service_client import (
    internal_service_headers as _internal_service_headers,
)
from rivus.internal_service_client import (
    internal_service_request as _internal_service_request,
)
from rivus.internal_service_client import (
    internal_worker_headers as _central_internal_worker_headers,
)
from rivus.lifecycle_metrics import record_lifecycle_event
from rivus.local_backtest_identity import (
    loopback_local_backtest_user,
    selected_local_backtest_user_id,
)
from rivus.metrics import (
    collect_trading_metrics,
    refresh_prometheus_gauges,
    service_uptime_seconds,
)
from rivus.ml_diagnostics import aggregate_feature_importance_from_diagnostics
from rivus.ml_launch_preflight import (
    BarScopeKey,
    CoveragePrecision,
    MLLaunchPreflight,
    MLPreflightRequest,
    discover_consolidated_shard_instruments,
    discover_raw_parquet_coverage,
)
from rivus.ml_model_registry import (
    MODEL_ARTIFACT_FILENAME,
    MODEL_METADATA_FILENAME,
    MODEL_ROOT_PREFIX,
    MODEL_SOURCE_BACKEND,
    ModelMetadataEntry,
    detail_model_entry,
    iter_backend_model_metadata,
    model_entry_matches_scope,
    summarize_model_entry,
    validate_model_metadata,
)
from rivus.ml_readiness_disposition import (
    MlReadinessDispositionStatus,
    resolve_worldview_readiness_dispositions,
)
from rivus.ml_research_ledger import append_ml_research_experiment
from rivus.process_signal import OwnProcessGroupError, sigkill_process_group, sigterm_process_group

# Re-exported for backwards compatibility: `from rivus.server import
# AutoresearchRequest` / `CreateResearchFromMlModelRequest` is used by tests and
# callers. The models (and their default constants) live in the leaf module
# rivus.research_request_models so the research routes can import them without
# re-forming the server<->research import cycle.
from rivus.research_period import ResearchPeriod, resolve_research_period
from rivus.research_period_request import (
    RequestedResearchWindow,
    ResearchLaunch,
    ResearchPhase,
    ResearchWindowRequestError,
    _declared_pairs,
    reject_caller_supplied_window,
    validate_requested_research_window,
)
from rivus.research_request_models import (  # noqa: F401
    AutoresearchRequest,
    CreateResearchFromMlModelRequest,
)
from rivus.resource_limits.constant import (
    RESOURCE_JOB_ADMISSION_KIND_FIELD,
    RESOURCE_JOB_ADMISSION_TOKEN_FIELD,
    RESOURCE_JOB_ADMISSION_USER_FIELD,
)
from rivus.resource_limits.job_admission import JobCapExceeded
from rivus.resource_limits.models import JobKind, JobReservation
from rivus.store_dynamodb import DynamoDBBackend  # noqa: F401
from rivus.store_factory import (
    POSTGRES_DSN_ENV,
    make_campaign_store,
)
from rivus.strategy_ref import StrategyRef
from rivus.token_scopes import RivusTokenScope
from rivus.turnstile import verify_turnstile
from rivus.user_registry import UserRegistry
from rivus.validation import ThreeStageValidator
from rivus.vendor_tick_ingest.logic import TickDataKind, TickVendor
from rivus.worker.job_deadlines import poll_ceiling_for
from rivus.worker.runtime_observability import sanitize_runtime_observability
from rivus.worldview_contract import check_ml_training_bar_coverage
from rivus_core.bounded_lru_cache import BoundedLruCache
from rivus_core.catalog.canonical import canonicalize_source_id_if_needed
from rivus_core.catalog.data_client_mapping import NoAvailableDataClientError
from rivus_core.catalog.schema import AssetClass
from rivus_core.store import BACKTEST_TERMINAL_MARKER_FIELD, CachingBackend

CAMPAIGN_TYPE_FIELD: Final[str] = "campaign_type"
ML_RESEARCH_CAMPAIGN_TYPE: Final[str] = "ml_research"
STRATEGY_RESEARCH_CAMPAIGN_TYPE: Final[str] = "strategy_research"
LIFECYCLE_OWNER_FIELD: Final[str] = "lifecycle_owner"
LIFECYCLE_OWNER_AGENT_WORKER: Final[str] = "agent_worker"
LIFECYCLE_OWNER_LOCAL_AGENT: Final[str] = "local_agent"
CAMPAIGN_RUNNER_CLOUD_AGENT_WORKER: Final[str] = "cloud_agent_worker"
# ``awaiting_local_agent`` / ``local_agent`` are retained purely as legacy
# status/owner values so the ADR-031 stuck-queued reconciliation (zombie reaper,
# stop route, campaign state map) can still resolve campaign rows persisted
# before the local-agent runner was removed. No new campaign is ever created
# with them.
AUTORESEARCH_STATUS_AWAITING_LOCAL_AGENT: Final[str] = "awaiting_local_agent"
AUTORESEARCH_STATUS_RUNNING: Final[str] = "running"
AUTORESEARCH_STATUS_QUEUED: Final[str] = "queued"
AUTORESEARCH_ACTIVE_STATUSES: Final[frozenset[str]] = frozenset(
    {AUTORESEARCH_STATUS_AWAITING_LOCAL_AGENT, AUTORESEARCH_STATUS_RUNNING}
)
AUTORESEARCH_QUEUED_STATUSES: Final[frozenset[str]] = frozenset(
    {AUTORESEARCH_STATUS_AWAITING_LOCAL_AGENT, AUTORESEARCH_STATUS_QUEUED}
)
ML_RESEARCH_CAMPAIGN_META_FIELDS: Final[tuple[str, ...]] = (
    "job_type",
    CAMPAIGN_TYPE_FIELD,
    LIFECYCLE_OWNER_FIELD,
    "target_loops",
    "max_days_per_experiment",
    "current_loop",
    "experiments_launched",
    "experiments_completed",
    "winner_job_id",
    "winner_verdict",
    "full_train_job_id",
    "strategy_id",
)

if TYPE_CHECKING:
    import httpx

    from flow_framework.v3.ml.diagnostics import DiagnosticsReport
    from flow_framework.v3.storage.base import StorageBackend
    from rivus.with_cache import CachedDAO


# Shared 401 body naming the accepted auth headers/token type. The
# ``_bearer_user_jwt_alias_middleware`` promotes a signature-valid user JWT sent
# as ``Authorization: Bearer`` into ``X-Rivus-Token``, so both are advertised.
_AUTH_REQUIRED_DETAIL: Final[str] = (
    "Authorization required: send the Rivus user JWT as the X-Rivus-Token header "
    "or as Authorization: Bearer <token>"
)


async def _require_auth(
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> None:
    """Auth guard: requires a valid X-Rivus-Token user JWT.

    Unified with the standard token used by all other endpoints in this
    file — see ``_resolve_caller_user_id`` and ``extract_rivus_user``.
    Previously also accepted ``Authorization: Bearer`` (session token);
    that path is removed because ``/api/health`` and ``/api/metrics/trading``
    are REST endpoints scoped to the authenticated user, not to a specific
    WebSocket session.
    """
    if selected_local_backtest_user_id() is not None:
        return
    if _auth.extract_rivus_user(x_rivus_token) is None:
        raise HTTPException(status_code=401, detail=_AUTH_REQUIRED_DETAIL)


from common.trading_onboarding import prepare_trading_session
from rivus.agent.serialization.turn_records import WorkerTurnEventRecord
from rivus.agent.turn_store import AgentTurnStore as _AgentTurnStore
from rivus.agent.turns import AgentTurnEventType
from rivus.chat_store import RivusBackendChatStore as _RivusBackendChatStore
from rivus.chat_store import extract_preview as _extract_preview
from rivus.chat_store import strip_portfolio_prefix as _strip_portfolio_prefix
from rivus.job_store import (
    _INTERRUPTED_ERROR,
    _INTERRUPTED_STATUS,
    _JOB_ID_RE,
    _QUEUED_STATUS,
    _RUNNING_STATUS,
    _heartbeat_age_secs,
    engine_is_zombie,
)
from rivus.macro_events import get_events as _get_macro_events
from rivus.mcp.call import ToolError, call_tool
from rivus.mcp.cors import McpCorsMiddleware
from rivus.mcp.tools import (
    _BACKTEST_NONTERMINAL,
    _STRATEGIES_DISABLED_NOTE,
    _WORKER_TERMINAL,
    _backtest_capacity_lock,
    _backtest_jobs,
    _get_backtest_job_store,
    _recover_backtest_batches_at_startup,
    _start_backtest_reconciler,
    _trunc,
    get_research_results,  # noqa: F401
    get_strategies,
    get_strategy_params,
    run_backtest_subprocess,  # noqa: F401
    snapshot_backtest_jobs,
    start_engine,
)
from rivus.mcp.tools import backtest_reconciler_owns as _backtest_reconciler_owns
from rivus.status_constants import JobStatus, PoolStatus

logger = logging.getLogger("rivus.server")

FEATURE_SOURCE_ALPHA_POOL: Final[str] = "alpha_pool"
# Single source of truth: the worldview bar-frequency vocabulary lives in
# rivus.worldviews, so this Pydantic boundary and the worldview store gate
# validate against the exact same set (a mismatch used to 500 empty-universe
# worldviews). Support per instrument is the instrument catalog's decision.
ALLOWED_WORLDVIEW_FREQUENCIES: Final[frozenset[str]] = (
    _worldview_store.ALLOWED_WORLDVIEW_FREQUENCIES
)
# Compatibility hook for legacy tests that isolate the per-user strategy store
# by monkeypatching the old module-level database root. Runtime code leaves this
# unset and resolves through ``get_user_database_dir``.
_RIVUS_DATA_DIR: Optional[Path] = None
# One cache entry per distinct read scope — a caller user id, or ``"*"`` for
# the admin all-owners read. 500 is well above the number of distinct users a
# single server process serves between deploys, so the cap is never reached in
# normal operation; it exists so a process that *does* see unbounded distinct
# scopes (a long-lived replica, a scan, an abusive caller) retains at most 500
# durable job lists instead of every scope it has ever served.
_DURABLE_JOB_LIST_CACHE_MAX_SCOPES: Final[int] = 500

_SwrCacheValue = TypeVar("_SwrCacheValue")


class _SwrCache(Generic[_SwrCacheValue]):
    """Stale-while-revalidate cache for a per-scope durable read (ADR-211).

    A read for a scope never blocks on the loader:
      - First read for a scope (or one evicted by the LRU cap): a background
        load is kicked off and the call returns immediately with
        ``(None, hydrating=True)``.
      - Once a scope has a value, ``hydrated(scope)`` is True forever after
        (barring LRU eviction) — presence in the underlying
        ``BoundedLruCache`` is the ONLY signal; it is never inferred from
        truthiness of the loaded value, since an empty durable scan is a
        legitimate, fully-hydrated result. This one method is the single
        owner of "is this scope hydrated" for every caller.
      - A read for an already-hydrated scope returns the cached value
        immediately with hydrating=False. If ``max_age`` is passed and the
        value is older than that, a background refresh is kicked off (unless
        one is already in flight) — the caller still gets the current
        (possibly stale) value right away; nothing ever blocks on the
        refresh. Omitting ``max_age`` means a hydrated scope is never
        auto-revalidated — freshness comes from the in-memory registries and
        explicit invalidation, not from re-scanning DynamoDB on a timer.

    No code path here ever calls ``Future.result(timeout=...)``: results are
    only pulled from a future after ``future.done()`` is True, so ``.result()``
    never blocks.
    """

    def __init__(
        self,
        *,
        max_entries: int,
        loader: Callable[..., _SwrCacheValue],
        thread_name_prefix: str,
        max_workers: int = 2,
    ) -> None:
        self.cache: BoundedLruCache[tuple[_SwrCacheValue, float]] = BoundedLruCache(
            max_entries=max_entries
        )
        self._loader = loader
        self._futures: dict[str, concurrent.futures.Future] = {}
        self._lock = threading.Lock()
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix=thread_name_prefix,
        )

    def hydrated(self, scope: str) -> bool:
        return scope in self.cache

    def invalidate(self, scope: str) -> None:
        """Drop `scope`'s cached value so the next read re-hydrates from scratch."""
        self.cache.discard(scope)

    def peek(self, scope: str) -> Optional[_SwrCacheValue]:
        """Return the currently cached value for `scope`, or None. Never
        schedules a load — used to fold in a wildcard/admin scope's rows
        without implicitly triggering ITS hydration from an unrelated
        caller's read (matches existing "*" fallback semantics).
        """
        self._drain(scope)
        entry = self.cache.get(scope)
        return entry[0] if entry is not None else None

    def read(
        self,
        scope: str,
        *loader_args: Any,
        max_age: Optional[float] = None,
    ) -> tuple[Optional[_SwrCacheValue], bool]:
        self._drain(scope)
        entry = self.cache.get(scope)
        if entry is None:
            self._schedule(scope, loader_args)
            return None, True
        value, fetched_at = entry
        if max_age is not None and (time.monotonic() - fetched_at) > max_age:
            self._schedule(scope, loader_args)
        return value, False

    def _schedule(self, scope: str, loader_args: tuple) -> None:
        with self._lock:
            future = self._futures.get(scope)
            if future is not None and not future.done():
                return
            self._futures[scope] = self._executor.submit(self._loader, scope, *loader_args)

    def _drain(self, scope: str) -> None:
        with self._lock:
            future = self._futures.get(scope)
            if future is None or not future.done():
                return
            del self._futures[scope]
        try:
            value = future.result()
        except Exception as exc:  # noqa: BLE001 - keep serving whatever's cached.
            logger.warning("swr_cache_load_failed", extra={"scope": scope, "error": str(exc)})
            return
        self.cache[scope] = (value, time.monotonic())


# ---------------------------------------------------------------------------
# Worker dispatch helpers — AGT-worker
# ---------------------------------------------------------------------------


def _is_env_var_configured(name: str) -> bool:
    """Return True iff ``os.environ[name]`` is set to a non-whitespace value.

    Whitespace-only values count as unset — matches the ``.strip()`` rule
    used by the worker-URL extractors so the config-status endpoint and
    the URL extractors agree on what "configured" means.
    """
    return bool(os.environ.get(name, "").strip())


def _get_compute_worker_url() -> str:
    url = os.environ.get("COMPUTE_WORKER_URL", "").strip().rstrip("/")
    if not url:
        raise HTTPException(
            status_code=503,
            detail=(
                "COMPUTE_WORKER_URL env var is not set — ML training, "
                "autoresearch, and backfill jobs cannot launch until the "
                "compute worker URL is reconfigured."
            ),
        )
    return url


def _get_trading_worker_url() -> str:
    url = os.environ.get("TRADING_WORKER_URL", "").strip().rstrip("/") or os.environ.get(
        "ENGINE_WORKER_URL", ""
    ).strip().rstrip("/")
    if not url:
        raise HTTPException(
            status_code=503,
            detail=(
                "TRADING_WORKER_URL env var is not set — paper/live trading "
                "launches cannot dispatch until the trading worker "
                "URL is reconfigured."
            ),
        )
    return url


def _get_agent_worker_url() -> str:
    """Return AGENT_WORKER_URL, or empty string when unset (local fallback).

    Unlike compute/trading workers, the agent worker is optional — when this
    returns "" the caller falls back to the in-process SessionManager.
    This is a transport selector, NOT an error fallback: both paths produce
    identical results; the env var only controls where the work executes.
    """
    return os.environ.get("AGENT_WORKER_URL", "").strip().rstrip("/")


_AGENT_WORKER_AFFINITY_COOKIE_HEADER: Final[str] = "Cookie"


_AGENT_WORKER_AFFINITY_COOKIES: dict[str, AgentWorkerAffinity] = {}


def _positive_float_env(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, str(default)))
    except ValueError:
        return default
    return value if value > 0 else default


def _agent_worker_affinity_backend():
    return _store.backend


def _load_agent_worker_affinity(session_id: str) -> AgentWorkerAffinity | None:
    affinity = _AGENT_WORKER_AFFINITY_COOKIES.get(session_id)
    if affinity is not None:
        return affinity
    stored = agent_worker_affinity_from_record(
        _agent_worker_affinity_backend().read(agent_worker_affinity_key(session_id))
    )
    if stored is not None:
        if stored.session_id != session_id:
            raise ValueError("agent worker affinity session_id does not match lookup key")
        _AGENT_WORKER_AFFINITY_COOKIES[session_id] = stored
    return stored


def _store_agent_worker_affinity_cookie(
    session_id: str,
    response: Any,
    user_id: str | None = None,
) -> None:
    """Remember opaque worker-affinity cookies for proxied agent sessions."""
    cookies = getattr(response, "cookies", None)
    if cookies is None:
        return
    cookie_header = "; ".join(f"{name}={value}" for name, value in cookies.items())
    if cookie_header:
        affinity = AgentWorkerAffinity(
            session_id=session_id,
            user_id=user_id,
            cookie_header=cookie_header,
            updated_at=time.time(),
        )
        _AGENT_WORKER_AFFINITY_COOKIES[session_id] = affinity
        _agent_worker_affinity_backend().write(
            agent_worker_affinity_key(session_id),
            affinity.to_record(),
        )


def _drop_agent_worker_affinity_cookie(session_id: str) -> None:
    _AGENT_WORKER_AFFINITY_COOKIES.pop(session_id, None)
    _agent_worker_affinity_backend().delete(agent_worker_affinity_key(session_id))


def _agent_worker_headers_for_session(
    session_id: str | None = None, audience: str = ""
) -> dict[str, str]:
    headers = _agent_worker_auth_headers_if_configured(audience)
    if session_id:
        affinity = _load_agent_worker_affinity(session_id)
        if affinity is not None:
            headers[_AGENT_WORKER_AFFINITY_COOKIE_HEADER] = affinity.cookie_header
    return headers


async def _agent_session_alive(agent_url: str, session_id: str) -> bool:
    """GET {agent_url}/sessions/{session_id}/alive — returns False on any error."""
    import httpx as _httpx

    try:
        timeout = _positive_float_env("RIVUS_AGENT_SESSION_ALIVE_TIMEOUT_SECONDS", 15.0)
        async with _httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(
                f"{agent_url}/sessions/{session_id}/alive",
                headers=_agent_worker_headers_for_session(session_id, audience=agent_url),
            )
            _store_agent_worker_affinity_cookie(session_id, resp)
            if resp.status_code == 200:
                return bool(resp.json().get("alive", False))
            return False
    except (_httpx.HTTPError, _httpx.TimeoutException) as exc:
        logger.debug("_agent_session_alive: error checking %s: %s", session_id, exc)
        return False


async def _proxy_agent_messages(
    agent_url: str,
    session_id: str,
    message: str,
    *,
    auth_token: str = "",
) -> AsyncIterator[dict[str, Any]]:
    """Start a durable worker turn and stream its chunk events as chat frames.

    Uses ``timeout=None`` so long agent turns (ML training, research) do not
    time out in transit.  The caller (ws_chat fan-out) is unchanged.
    """
    import httpx as _httpx

    try:
        async with _httpx.AsyncClient(timeout=None) as client:
            turn_payload: dict[str, str] = {"message": message, "source": "chat"}
            if auth_token:
                turn_payload["auth_token"] = auth_token
            start_resp = await client.post(
                f"{agent_url}/sessions/{session_id}/turns",
                json=turn_payload,
                headers=_agent_worker_headers_for_session(session_id, audience=agent_url),
            )
            start_resp.raise_for_status()
            turn_response = start_resp.json()
            turn_id = str(turn_response["turn_id"])
            turn_user_id = str(turn_response["user_id"])
            _store_agent_worker_affinity_cookie(session_id, start_resp, user_id=turn_user_id)
            async with client.stream(
                "GET",
                f"{agent_url}/sessions/{session_id}/turns/{turn_id}/events",
                params={"user_id": turn_user_id},
                headers=_agent_worker_headers_for_session(session_id, audience=agent_url),
            ) as resp:
                _store_agent_worker_affinity_cookie(session_id, resp, user_id=turn_user_id)
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line.strip():
                        continue
                    event = WorkerTurnEventRecord.from_ndjson_line(line)
                    if event.event_type == AgentTurnEventType.CHUNK:
                        chunk = event.chunk_payload()
                        if chunk is not None:
                            yield chunk
                    elif event.event_type in {
                        AgentTurnEventType.TURN_FAILED,
                        AgentTurnEventType.TURN_CANCELLED,
                        AgentTurnEventType.TURN_INTERRUPTED,
                    }:
                        yield {
                            "type": "error",
                            "message": event.terminal_message(),
                        }
                        return
    except (KeyError, json.JSONDecodeError, _httpx.HTTPStatusError, _httpx.HTTPError) as exc:
        yield {"type": "error", "message": f"Agent worker error: {exc}"}


# This is the INNER budget for the dispatch call inside run_backtest's request
# chain (MCP tool -> POST /api/backtests -> run_backtest_subprocess ->
# _dispatch_to_worker). rivus.mcp.tools._RUN_BACKTEST_API_DISPATCH_TIMEOUT_SECONDS
# is the OUTER budget for that whole chain and must stay strictly greater than
# this value (plus margin) or a dispatch that succeeds within this window can
# still surface as a client-visible timeout one layer up. See
# tests/rivus/test_worker_dispatch.py for the regression guard.
_WORKER_DISPATCH_TIMEOUT_SECONDS = float(
    os.environ.get("RIVUS_WORKER_DISPATCH_TIMEOUT_SECONDS", "60")
)

# Cancelling a Batch-dispatched trading engine is a synchronous round trip whose
# server-side work is a live AWS control-plane call: DELETE /jobs/{id} -> the
# trading worker's cancel_job handler -> BatchRegistry.cancel() ->
# boto3 batch.terminate_job(). boto3's own default per-attempt read timeout is
# 60s and the standard retry mode can make several attempts on a throttle, so a
# terminate_job under real staging latency can take well over the 5s this call
# previously allowed. A client timeout shorter than that worst case raises
# httpx.TimeoutException *after* the worker has already begun (and will finish)
# the real cancellation, producing a false "stop failed" while the engine is in
# fact being terminated. 30s bounds the MCP/REST caller so it cannot hang on a
# genuinely wedged worker, while comfortably covering a slow terminate_job plus
# one boto3 retry and HTTP overhead. Kept distinct from the dispatch timeout
# because this path's latency profile (a mutating AWS API call) differs from a
# plain job-enqueue POST.
_TRADING_WORKER_CANCEL_TIMEOUT_SECONDS = float(
    os.environ.get("RIVUS_TRADING_WORKER_CANCEL_TIMEOUT_SECONDS", "30")
)


def _dispatch_to_worker(
    worker_url: str,
    job_id: str,
    job_type: str,
    *,
    backtest_user_id: str | None = None,
) -> None:
    """POST {job_id, type} to worker. Raises HTTPException 503 if unreachable."""
    import httpx as _httpx

    try:
        resp = _internal_service_request(
            _httpx.post,
            f"{worker_url}/jobs",
            base_url=worker_url,
            json={
                "job_id": job_id,
                "type": job_type,
                **({"backtest_user_id": backtest_user_id} if backtest_user_id is not None else {}),
            },
            headers=_internal_worker_headers(),
            timeout=_WORKER_DISPATCH_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
    except _httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail=f"Worker unreachable: {exc}")


def _internal_worker_headers() -> dict[str, str]:
    headers = _central_internal_worker_headers()
    if not headers:
        raise RuntimeError("RIVUS_INTERNAL_SERVICE_TOKEN is required for worker reads")
    return headers


def _gcp_id_token_for_url(audience: str) -> str | None:
    """Mint a GCP OIDC Identity Token using the shared internal-service client."""
    return _fetch_gcp_id_token(audience)


def _agent_worker_auth_headers_if_configured(audience: str = "") -> dict[str, str]:
    return _internal_service_headers(
        audience,
        app_headers=_central_internal_worker_headers(),
        gcp_id_token_factory=_gcp_id_token_for_url,
    )


_WORKER_AUTH_NOT_CONFIGURED_DETAIL = (
    "Worker authentication is not configured. Set RIVUS_INTERNAL_SERVICE_TOKEN "
    "on the Rivus server and worker processes before launching ML work."
)

# Agent campaign start is not just an enqueue call in the local/Cloud Run
# runner path: the worker may create a user runner, mount-backed worktree state,
# and Google ADK session before returning 200. Public GCP staging launches can
# exceed 60s just after revision changes, so keep this above the generic 10s
# worker-control timeout while still bounded below Cloud Run's request ceiling.
_DEFAULT_AGENT_DISPATCH_TIMEOUT_SECONDS = 180.0


def _require_internal_worker_auth_configured() -> None:
    try:
        _internal_worker_headers()
    except RuntimeError as exc:
        raise HTTPException(
            status_code=503,
            detail=_WORKER_AUTH_NOT_CONFIGURED_DETAIL,
        ) from exc


def _dispatch_internal_api_url() -> str:
    """Internal API URL safe to forward in a campaign dispatch payload.

    The server's own RIVUS_INTERNAL_API_URL defaults to loopback
    (rivus/__main__.py setdefault). A loopback URL is only meaningful on this
    host — forwarding it to a remote agent worker makes the worker call
    127.0.0.1 and fail with "All connection attempts failed" (staging
    2026-07-05, campaign b4868318 final full-training). Workers own their
    callback URL through their environment; forward the server's value only
    when it is routable off-host.
    """
    from urllib.parse import urlparse

    raw = os.environ.get("RIVUS_INTERNAL_API_URL", "").strip()
    if not raw:
        return ""
    host = urlparse(raw).hostname or ""
    if host in {"127.0.0.1", "localhost", "::1"}:
        return ""
    return raw


_AGENT_ERROR_BODY_MAX_LEN: Final[int] = 2000


def _agent_http_error_body(exc: "httpx.HTTPError") -> str:
    """Best-effort extraction of the agent worker's HTTP error response body.

    Returns an empty string when ``exc`` has no ``.response`` (e.g. a
    connection error or timeout, where there is no body to read). The
    caller surfaces this both in server logs and in the HTTPException
    detail returned to the calling client, so it must never carry
    anything beyond what the agent worker itself already returned in its
    error response (no headers, no credentials).
    """
    response = getattr(exc, "response", None)
    if response is None:
        return ""
    try:
        body = str(response.json())
    except ValueError:
        body = response.text
    return _truncate_tool_payload(body, limit=_AGENT_ERROR_BODY_MAX_LEN)


def _dispatch_campaign_to_agent(agent_url: str, job_id: str, meta: dict) -> None:
    """POST a campaign request to the agent worker.

    Used for alpha-mining and ML campaigns so the shared agent worker lifecycle
    drives each mode's long-running loop.
    Raises HTTPException 503 if the agent worker is unreachable.

    Side effect: ``meta`` is mutated in place to repair a stale in-memory job
    cache — its ``max_loops`` / ``target_accepted_count`` are overwritten with the
    durable steered values (if any) before the payload is built, so a re-dispatch
    honors a mid-flight steer instead of the original launch bounds.
    """
    import httpx as _httpx

    try:
        dispatch_timeout = float(
            os.environ.get(
                "RIVUS_AGENT_DISPATCH_TIMEOUT_SECONDS",
                str(_DEFAULT_AGENT_DISPATCH_TIMEOUT_SECONDS),
            )
        )
    except ValueError:
        dispatch_timeout = _DEFAULT_AGENT_DISPATCH_TIMEOUT_SECONDS

    # Resolve IS/OOS dates from the worldview's is_period/oos_period when the
    # stored campaign meta lacks the scalar fields (e.g. resumed campaigns
    # persisted before the resolution path, or worldviews that only carry the
    # tuple form). Without this the agent worker would f-string a Python None
    # into the agent prompt as the literal string "None" and crash the Batch job
    # at datetime.fromisoformat("None").
    is_start = meta.get("is_start")
    is_end = meta.get("is_end")
    oos_start = meta.get("oos_start")
    oos_end = meta.get("oos_end")
    wv_detail: dict | None = None
    if (not is_start or not is_end or not oos_start or not oos_end) and meta.get("worldview_id"):
        owner_user_id = meta.get("user_id")
        if not owner_user_id:
            raise HTTPException(status_code=400, detail="campaign user_id is required")
        wv_detail = _load_worldview_detail(meta["worldview_id"], user_id=owner_user_id)
        if not wv_detail:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"campaign worldview_id={meta['worldview_id']!r} was not found "
                    f"for user_id={owner_user_id!r}"
                ),
            )
        declared = resolve_research_period(wv_detail)
        if declared.is_start is not None and declared.is_end is not None and not is_start:
            is_start, is_end = declared.is_start.isoformat(), declared.is_end.isoformat()
        if declared.oos_start is not None and declared.oos_end is not None and not oos_start:
            oos_start, oos_end = declared.oos_start.isoformat(), declared.oos_end.isoformat()

    # For ML campaigns, resolve the worldview's ml_criteria and forward it so
    # the relay prompt embeds the exact same gates as the server-side auto-verdict.
    # Without this the agent and server compute different verdicts for custom gates.
    ml_criteria = None
    # OOS backtest acceptance gate (keep.rules shape) — resolved from the same
    # worldview detail so the ML campaign backtest_gate node applies the exact
    # per-worldview OOS threshold. None forwards the shared engine default.
    oos_backtest_criteria = None
    if meta.get("mode") == CampaignMode.ML and meta.get("worldview_id") and meta.get("user_id"):
        if wv_detail is None:
            wv_detail = _load_worldview_detail(meta["worldview_id"], user_id=meta["user_id"])
        if wv_detail:
            ml_criteria = wv_detail.get("ml_criteria")
            oos_backtest_criteria = wv_detail.get("oos_backtest_criteria")

    # Steered bounds are authoritative across every re-dispatch (deploy roll,
    # resume endpoint, liveness auto-recovery). steer_research_campaign writes the
    # new max_loops / target_accepted_count to the DURABLE autoresearch meta, but
    # the in-memory ``meta`` (server job cache) forwarded here can still carry the
    # original launch bounds when the server process survived the steer while the
    # agent worker rolled. Overlay the durable values onto ``meta`` so the
    # re-dispatch honors the steer instead of silently reverting to the launch
    # bounds. This is the single dispatch chokepoint, so the repair covers launch,
    # resume, and auto-recovery in one code path.
    durable_meta = _get_job_store().get_autoresearch_meta(job_id)
    if isinstance(durable_meta, dict):
        for _bound_key in ("max_loops", "target_accepted_count"):
            durable_bound = durable_meta.get(_bound_key)
            if durable_bound is not None and durable_bound != meta.get(_bound_key):
                logger.info(
                    "agent_campaign_dispatch_steered_bound_applied",
                    extra={
                        "campaign_id": job_id,
                        "bound": _bound_key,
                        "stale": meta.get(_bound_key),
                        "steered": durable_bound,
                    },
                )
                meta[_bound_key] = durable_bound

    # target_accepted_count is written into the durable job meta at launch
    # (see launch_autoresearch) and is a required field on CampaignRequest, so a
    # missing value here is a persistence/contract bug. Fail loudly rather than
    # forwarding a payload the agent worker would reject (or silently defaulting).
    target_accepted_count_raw = meta.get("target_accepted_count")
    if target_accepted_count_raw is None:
        raise HTTPException(
            status_code=500,
            detail=(
                f"campaign meta for job_id={job_id!r} is missing required " "target_accepted_count"
            ),
        )
    dispatch_target_accepted_count = int(target_accepted_count_raw)

    payload = {
        "campaign_id": job_id,
        "worldview_id": meta.get("worldview_id"),
        "description": meta.get("description"),
        "universe": meta.get("universe", []),
        "prediction_universes": meta.get("prediction_universes", []),
        "alpha_family": meta.get("alpha_family"),
        "max_loops": meta.get("max_loops", meta.get("target_loops", 5)),
        "target_accepted_count": dispatch_target_accepted_count,
        "is_start": is_start,
        "is_end": is_end,
        "oos_start": oos_start,
        "oos_end": oos_end,
        "bar_frequency": meta.get("bar_frequency"),
        "user_id": meta.get("user_id"),
        # session_dir is no longer forwarded — the agent worker derives it from
        # campaign_id via alpha_mining_session_dir(). Sending the stored relative
        # suffix would be silently ignored anyway (the worker ignores
        # req.session_dir).
        "internal_api_url": _dispatch_internal_api_url(),
        "mode": meta.get("mode", CampaignMode.ALPHA.value),
        "launch_mode": meta.get("launch_mode"),
        "launch_spec": meta.get("launch_spec"),
        "ml_criteria": ml_criteria,
        "oos_backtest_criteria": oos_backtest_criteria,
        "max_days_per_experiment": meta.get("max_days_per_experiment"),
        # Campaign chaining fields (campaign director meta-loop)
        "auto_continue": meta.get("auto_continue", False),
        "max_chain_length": meta.get("max_chain_length", 5),
        "predecessor_id": meta.get("predecessor_id"),
        "chain_depth": meta.get("chain_depth", 0),
    }
    dispatch_started = time.monotonic()
    logger.info(
        "agent_campaign_dispatch_start",
        extra={"campaign_id": job_id, "agent_url": agent_url, "timeout_s": dispatch_timeout},
    )
    try:
        resp = _httpx.post(
            f"{agent_url}/research/campaign",
            json=payload,
            headers=_agent_worker_auth_headers_if_configured(audience=agent_url),
            timeout=dispatch_timeout,
        )
        resp.raise_for_status()
        logger.info(
            "agent_campaign_dispatch_done",
            extra={
                "campaign_id": job_id,
                "status_code": resp.status_code,
                "elapsed_ms": round((time.monotonic() - dispatch_started) * 1000, 1),
            },
        )
    except _httpx.HTTPError as exc:
        response_body = _agent_http_error_body(exc)
        logger.warning(
            "agent_campaign_dispatch_failed",
            extra={
                "campaign_id": job_id,
                "error": str(exc),
                "response_body": response_body,
                "elapsed_ms": round((time.monotonic() - dispatch_started) * 1000, 1),
            },
        )
        detail = f"Agent worker unreachable: {exc}"
        if response_body:
            detail += f" — response body: {response_body}"
        raise HTTPException(status_code=503, detail=detail)


def _terminate_campaign_on_agent(agent_url: str, campaign_id: str) -> None:
    """POST a terminate request for a shared campaign task to the agent worker.

    Best-effort: a terminate against a campaign the agent worker no longer
    tracks returns 200 ``terminated=false``, so this is idempotent.
    Raises HTTPException 503 if the agent worker is unreachable.
    """
    import httpx as _httpx

    try:
        resp = _httpx.post(
            f"{agent_url}/research/campaign/{campaign_id}/terminate",
            headers=_agent_worker_auth_headers_if_configured(audience=agent_url),
            timeout=10.0,
        )
        resp.raise_for_status()
    except _httpx.HTTPError as exc:
        response_body = _agent_http_error_body(exc)
        logger.warning(
            "agent_campaign_terminate_failed",
            extra={
                "campaign_id": campaign_id,
                "error": str(exc),
                "response_body": response_body,
            },
        )
        detail = f"Agent worker unreachable: {exc}"
        if response_body:
            detail += f" — response body: {response_body}"
        raise HTTPException(status_code=503, detail=detail)


def _terminate_alpha_campaign_on_agent(agent_url: str, campaign_id: str) -> None:
    """Compatibility wrapper for alpha campaign termination."""
    _terminate_campaign_on_agent(agent_url, campaign_id)


# Maximum consecutive transport failures before _worker_log_sse_generator gives up.
# Independent of _RECONCILE_MAX_UNREACHABLE in rivus/mcp/tools.py — this generator
# polls at its own fixed 0.5s cadence for live log tailing, unlike the reconciler's
# job-status poll cadence, so the two are tuned separately and are not expected to
# stay numerically equal.
_SSE_MAX_CONSECUTIVE_UNREACHABLE = 20


async def _worker_log_sse_generator(worker_url: str, job_id: str) -> AsyncIterator[dict[str, str]]:
    """Async generator: polls worker GET /jobs/{id}/logs?offset=N, yields SSE lines.

    Terminates (yields a final ``DONE``) when the worker reports a terminal
    status, when either endpoint returns 404 (job gone from the worker), or
    after ``_SSE_MAX_CONSECUTIVE_UNREACHABLE`` consecutive unreachable polls
    (transport error or any non-200/non-404 response). The unreachable counter
    resets only after a fully successful poll cycle.
    """
    import asyncio

    import httpx as _httpx

    offset = 0
    consecutive_unreachable = 0
    headers = _internal_worker_headers()
    async with _httpx.AsyncClient() as client:
        while True:
            try:
                log_resp = await _async_internal_service_request(
                    client.get,
                    f"{worker_url}/jobs/{job_id}/logs",
                    base_url=worker_url,
                    params={"offset": offset},
                    headers=headers,
                    timeout=5.0,
                )
                # A 404 on the logs endpoint means the job is gone from the worker —
                # bail immediately rather than issuing the redundant status GET below.
                if log_resp.status_code == 404:
                    yield {"data": "DONE"}
                    return
                if log_resp.status_code == 200:
                    text = log_resp.text
                    new_offset = int(log_resp.headers.get("X-Log-Offset", offset))
                    if text:
                        for line in text.splitlines():
                            yield {"data": line}
                    offset = new_offset
                else:
                    # Any other non-200/non-404 logs response (e.g. 503) counts as
                    # unreachable so a persistently unhealthy worker drains the budget.
                    consecutive_unreachable += 1
                    if consecutive_unreachable >= _SSE_MAX_CONSECUTIVE_UNREACHABLE:
                        logger.warning(
                            "worker_sse_budget_exhausted",
                            extra={"job_id": job_id, "endpoint": "logs"},
                        )
                        yield {"data": "DONE"}
                        return
                    await asyncio.sleep(0.5)
                    continue

                status_resp = await _async_internal_service_request(
                    client.get,
                    f"{worker_url}/jobs/{job_id}",
                    base_url=worker_url,
                    headers=headers,
                    timeout=5.0,
                )
                if status_resp.status_code == 404:
                    yield {"data": "DONE"}
                    return
                if status_resp.status_code == 200:
                    # Any 200 from the status endpoint is a confirmed liveness signal —
                    # reset the budget before the terminal-status check.
                    consecutive_unreachable = 0
                    status = status_resp.json().get("status", "")
                    if status in (
                        JobStatus.COMPLETED,
                        JobStatus.FAILED,
                        JobStatus.INTERRUPTED,
                        JobStatus.CANCELLED,
                    ):
                        yield {"data": "DONE"}
                        return
                else:
                    consecutive_unreachable += 1
                    if consecutive_unreachable >= _SSE_MAX_CONSECUTIVE_UNREACHABLE:
                        logger.warning(
                            "worker_sse_budget_exhausted",
                            extra={"job_id": job_id, "endpoint": "status"},
                        )
                        yield {"data": "DONE"}
                        return
            except _httpx.HTTPError:
                consecutive_unreachable += 1
                if consecutive_unreachable >= _SSE_MAX_CONSECUTIVE_UNREACHABLE:
                    logger.warning(
                        "worker_sse_budget_exhausted",
                        extra={"job_id": job_id, "endpoint": "transport"},
                    )
                    yield {"data": "DONE"}
                    return
            await asyncio.sleep(0.5)


# ---------------------------------------------------------------------------
# Rivus data store
# ---------------------------------------------------------------------------
# Single canonical handle for global (non-user-partitioned) Rivus registries:
# ``task-registry``, ``findings`` (TSV via ``read_text``), ``alpha_acceptance``,
# and the ``research-configs/`` key family. ``research-campaigns`` is historical
# here — the campaign store of record is one row per campaign at ``campaign/<id>``
# on the per-user store (``DynamoCampaignStore``); only ``rivus.campaigns`` still
# touches the global key, and it has no production caller.
# The backend is chosen by ``make_store_backend`` from ``RIVUS_STORE_BACKEND``
# (DynamoDB by default, Postgres when set to ``postgres`` — required on GCP);
# tests may still monkeypatch this handle.
# Captured at import time — env changes after import are not reflected here.
# Per-user stores (_get_user_store) resolve lazily and do pick up env changes made in tests.
# Bound from the composition root (ADR-101 Phase A) — not constructed here.
# See rivus/app_context.py for why there is exactly one of each of these now,
# and why secrets are loaded before any storage client is built.
_settings = _app_context.settings

RIVUS_DYNAMO_TABLE = _app_context.RIVUS_DYNAMO_TABLE
RIVUS_S3_BUCKET = _app_context.RIVUS_S3_BUCKET
_GLOBAL_STORE_PK = _app_context.GLOBAL_STORE_PK
# StrategyConfigStore uses per-user partitioning (ADR-026): pk=enc_user_id.
# Every engine/config resolves under an explicit real owner user_id — there is
# no implicit admin/system default partition (the system-owner concept is gone).
# Explicit region for all DynamoDBBackend instantiations. boto3 reads
# AWS_DEFAULT_REGION, not AWS_REGION; passing region explicitly avoids silent
# fallback to us-east-1 when IRSA instance-metadata detection fails.
_AWS_REGION: str = _app_context.AWS_REGION
_store: CachingBackend = _app_context.store

# Username/password registry — backs /auth/login and /auth/me. See ADR-020.
_user_registry: UserRegistry = _app_context.user_registry


def get_backend() -> str:
    """Return the configured runtime backend name.

    Kept as a narrow compatibility seam for tests and diagnostics after the
    DynamoDB-only runtime migration.
    """
    return _settings.rivus_backend


# Per-user store cache. Each entry is a ``CachingBackend`` wrapping the
# partition ``pk=<user_id>``, built by ``rivus.store_factory.make_store_backend``
# (DynamoDB or Postgres — no filesystem directory per user). ``_get_user_store``
# lazily creates entries the first time a given user_id is seen; the global
# ``_store`` above continues to host global data (task-registry, findings,
# alpha_acceptance, research-configs/).
# Access through ``_user_stores_lock`` so concurrent first-time lookups
# (e.g. two FastAPI worker threads racing on a brand new user_id) don't
# instantiate two ``CachingBackend`` handles for the same key — that would
# silently split the cache and yield inconsistent reads across threads.
_user_stores: dict[str, "CachingBackend"] = _app_context.user_stores
_user_stores_lock = _app_context.user_stores_lock


# --- ADR-205: pool-membership overlay, computed off the request thread ------
# _compute_pool_membership is a greedy O(N^2) walk that reads one cached
# correlation per pair from durable storage. Running it inline on
# /api/alpha-pool cost 1275 sequential round trips for a 51-alpha accepted set
# and 7130 for a 149-alpha one (production, 2026-08-20), against a 30s client
# budget. It now runs here instead, and reads merge whatever it last produced.
POOL_MEMBERSHIP_TTL = 900  # seconds; the eventual-consistency bound (ADR-205)
# Keyed by (worldview, user), so the key space grows with tenants rather than
# with traffic -- but it is still unbounded without a cap, and an evicted entry
# costs only one recompute. Mirrors _ADMIN_CHECK_CACHE_MAX_SIZE.
_POOL_MEMBERSHIP_CACHE_MAX_SIZE = 2000
_POOL_MEMBERSHIP_OVERLAY: dict[str, tuple[dict[str, dict[str, Any]], float]] = {}
_POOL_MEMBERSHIP_INFLIGHT: set[str] = set()
_POOL_MEMBERSHIP_LOCK = threading.Lock()
# One worker: refreshes are per-worldview single-flight and never latency
# critical, so serializing them bounds the storage fan-out a burst can cause.
_POOL_MEMBERSHIP_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="pool-membership"
)


# Lazy singleton for the rivus-signals DAO. Constructed on first call to
# ``_get_signal_dao()`` so tests can monkeypatch ``rivus.server._signal_dao``
# with an in-memory fake before any AWS round-trip. Mirrors the
# ``_user_stores`` pattern: locked first-time lookup, no module-import-time
# boto3 client construction.
_signal_dao: "Any | None" = None
_signal_dao_lock = threading.Lock()


def _get_signal_dao() -> "Any":
    """Return (and cache) the typed ``SignalDAO`` over ``rivus-signals``.

    Lazily constructed so importing ``rivus.server`` does not require AWS
    creds. Tests should monkeypatch ``rivus.server._signal_dao`` with an
    in-memory fake before the first call.
    """
    global _signal_dao
    with _signal_dao_lock:
        if _signal_dao is None:
            from rivus.signal_dao import SignalDAO

            _signal_dao = SignalDAO(
                table_name=_settings.rivus_signals_table,
                region=_settings.aws_region,
            )
        return _signal_dao


def _get_user_store(user_id: str) -> "CachingBackend":
    """Return (and cache) a ``CachingBackend`` rooted at the user's dir.

    Raises ``ValueError`` when ``user_id`` is None/empty — callers must pass an
    explicit identity. The cache is guarded by ``_user_stores_lock`` to keep
    two concurrent first-time lookups from creating duplicate backends.
    """
    return _app_context.user_store_cache.get(user_id, stores=_user_stores)


# TTL for the WorldViewDAO read cache. Matches the existing 60s ALPHA_POOL_CACHE_TTL
# response-cache window so worldview detail reads expire on the same cadence as
# the rest of the per-user caches.
WORLDVIEW_DAO_CACHE_TTL = 60

# Attribute name under which a per-store WorldViewDAO is memoised on its owning
# CachingBackend. Tying the DAO's lifetime to the store handle means clearing
# ``_user_stores`` (as tests do) also discards the DAO + its TTL cache, so no
# stale worldview detail leaks across a store reset.
_WV_DAO_ATTR = "_worldview_dao"


def _get_worldview_dao(user_id: str) -> "CachedDAO[dict[str, Any]]":
    """Return (and memoise) a TTL-cached ``WorldViewDAO`` for ``user_id``.

    Built over the same per-user ``CachingBackend`` as ``_get_user_store`` so
    worldview detail reads share one backend handle with every other per-user
    artifact. The DAO is memoised *on the store object* (not a separate
    registry) so its lifetime is bound to the store: a new store handle (e.g.
    after ``_user_stores.clear()``) yields a fresh DAO with an empty cache.
    """
    if not user_id:
        raise ValueError("_get_worldview_dao requires a non-empty user_id")
    store = _get_user_store(user_id)
    dao = getattr(store, _WV_DAO_ATTR, None)
    if dao is None:
        from rivus.with_cache import with_cache
        from rivus.worldview_dao import WorldViewDAO

        dao = with_cache(WorldViewDAO(store), ttl_seconds=WORLDVIEW_DAO_CACHE_TTL)
        setattr(store, _WV_DAO_ATTR, dao)
    return dao


def _invalidate_worldview_caches(user_id: str, key: str) -> None:
    """Invalidate both worldview cache layers for a write.

    ``key`` is the ``worldview-{wv_id}`` cache key on the per-user store. The
    legacy ``CachingBackend`` entry is dropped, and — when the key names a
    worldview — the matching ``WorldViewDAO`` entry for ``wv_id`` is evicted so
    the next typed read reflects the write.
    """
    store = _get_user_store(user_id)
    store.invalidate_cache(key)
    if key.startswith("worldview-"):
        wv_id = key[len("worldview-") :]
        dao = getattr(store, _WV_DAO_ATTR, None)
        if dao is not None and wv_id:
            dao.invalidate(wv_id)


# Wire worldviews cache invalidator so write ops in worldviews.py invalidate
# both the per-user CachingBackend store and the typed WorldViewDAO cache.
# Callback signature is ``(user_id, key)`` so each invalidation routes to the
# correct user's caches.
_worldview_store.set_cache_invalidator(_invalidate_worldview_caches)


_ONBOARDING_CREDENTIALS: dict[str, bool] = {}


def _refresh_onboarding_credentials() -> dict[str, bool]:
    """Build a boolean-only credential availability snapshot for UI onboarding."""
    global _ONBOARDING_CREDENTIALS
    try:
        _ONBOARDING_CREDENTIALS = asdict(prepare_trading_session())
    except Exception as exc:  # pragma: no cover - defensive startup fallback
        logger.warning("Failed to prepare trading onboarding snapshot: %s", exc)
        _ONBOARDING_CREDENTIALS = {
            "okx_live": False,
            "coinbase_live": False,
            "robinhood_crypto_api": False,
            "robinhood_legacy_unofficial": False,
            "snaptrade_app": False,
            "polymarket_trading": False,
            "kalshi": False,
        }
    return _ONBOARDING_CREDENTIALS


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Timeouts / intervals (seconds)
SECONDS_PER_DAY = 86400
CLEANUP_LOOP_INTERVAL_SECONDS = 300
METRICS_PUBLISH_INTERVAL_SECONDS = _settings.rivus_metrics_interval
POLYMARKET_HTTP_TIMEOUT_SECONDS = 10

# Alert / activity limits
_MAX_ALERTS = 50
ALERT_QUEUE_MAXSIZE = 50

# Alpha decay fallback (insufficient signal data)
ALPHA_DECAY_MIN_COMMON_POINTS = 50

# Percentage conversion
PCT_SCALE = 100

# Chat agent trace: cap tool input/result payloads streamed to the UI so a
# single chatty tool can't blow up the WebSocket frame size or the browser
# DOM. 4000 chars is comfortably over a typical JSON arg blob but well under
# the 64 KiB practical-payload sweet spot.
_TOOL_PAYLOAD_MAX_CHARS = 4000


def _truncate_tool_payload(s: str, limit: int = _TOOL_PAYLOAD_MAX_CHARS) -> str:
    """Truncate ``s`` to ``limit`` chars, appending an ellipsis marker if cut."""
    if len(s) <= limit:
        return s
    return s[:limit] + "... [truncated]"


_alerts: list[dict] = []
_alert_queues: list[asyncio.Queue] = []

# ---------------------------------------------------------------------------
# TTL response cache
# ---------------------------------------------------------------------------
# Shared TTL cache for read-heavy endpoints that hit disk or scan large
# directories. The UI polls several endpoints every 5-10s (backtests,
# ml/jobs, ml/models, deploy/templates, alerts), but the underlying data
# changes at a much slower cadence. A short-lived response cache collapses
# repeated scans into a single hit per TTL window.
#
# Entries are (value, expires_at_epoch). Callers read via ``_cached()`` and
# explicitly invalidate via ``_invalidate_cache()`` when the upstream data
# changes (e.g., a new ml train completes or a new backtest is enqueued).

# The TTL response cache, its helpers, and the per-key TTL constants are
# owned by ``rivus.server_utils`` so the route modules (and the alpha-pool
# prefix invalidator) share a single ``_RESPONSE_CACHE`` instance instead of
# a per-module copy. Re-exported here so the historical ``rivus.server.X``
# references — and the many tests that ``monkeypatch.setattr(rivus.server, X)``
# — keep working unchanged.
from rivus.server_utils import (  # noqa: E402
    _RESPONSE_CACHE,  # noqa: F401
    ALERTS_CACHE_TTL,
    ALPHA_POOL_CACHE_TTL,
    BACKTESTS_CACHE_TTL,
    DEPLOY_TEMPLATES_CACHE_TTL,
    EXPLAINABILITY_CACHE_TTL,
    INSTRUMENTS_CACHE_TTL,
    JOBS_LIST_CACHE_TTL,
    ML_MODELS_CACHE_TTL,
    ML_READINESS_CACHE_TTL,
    RESEARCH_ALPHAS_CACHE_TTL,
    SIGNAL_DECAY_CACHE_TTL,
    TIMESERIES_CACHE_TTL,
    USER_SIGNALS_CACHE_TTL,
    _cached,
    _invalidate_cache,
    _invalidate_cache_prefix,
    run_blocking,
)

# Canonical id regexes — used by Pydantic models, FastAPI Query/Path validators.
# Length-cap prevents pathological inputs; hyphen escaped for regex correctness.
_ALPHA_ID_PATTERN = r"^[A-Za-z0-9_\-\.]{1,64}$"
_WV_ID_PATTERN = WORLDVIEW_ID_PATTERN


# ---------------------------------------------------------------------------
# Prometheus request metrics
# ---------------------------------------------------------------------------
# Expose /metrics for the Rivus server so Grafana/Prometheus (or any curl
# consumer) can track request latency and volume per endpoint. We use the
# ``prometheus_client`` library directly (the richer
# ``prometheus_fastapi_instrumentator`` package is not installed). Metrics
# are labeled by method, path template, and status so high-cardinality IDs
# in the URL don't blow out label cardinality.

from prometheus_client import (  # noqa: E402 -- keep near the cache block
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

# Dedicated registry so we don't pollute the global REGISTRY (important for
# test isolation: the FastAPI TestClient re-imports ``rivus.server`` across
# tests, and a shared registry would raise duplicate-metric errors).
_METRICS_REGISTRY = CollectorRegistry()

_HTTP_REQUEST_LATENCY = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency by method, path template, and status code.",
    labelnames=("method", "path", "status"),
    # Buckets span ~1ms to 10s so both fast hot paths and slow scans are
    # meaningfully represented.
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
    registry=_METRICS_REGISTRY,
)

_HTTP_REQUESTS_TOTAL = Counter(
    "http_requests_total",
    "Total HTTP requests by method, path template, and status code.",
    labelnames=("method", "path", "status"),
    registry=_METRICS_REGISTRY,
)

_HTTP_REQUESTS_IN_FLIGHT = Gauge(
    "http_requests_in_flight",
    "Number of HTTP requests currently being processed.",
    registry=_METRICS_REGISTRY,
)

# Register the WS / chat / MCP metrics against the same registry so
# ``/metrics`` exposes them even before the first event fires. Keeping
# the registration eager here means Prometheus discovers the names at
# the first scrape — no "metric not found" gaps in dashboards.
from rivus.lifecycle_metrics import _register as _register_lifecycle_metrics  # noqa: E402
from rivus.ws_metrics import _register as _register_ws_metrics  # noqa: E402

_register_lifecycle_metrics()
_register_ws_metrics()
from rivus.ws_metrics import (  # noqa: E402 — kept next to registration
    CHAT_STATUS_ERROR,
    CHAT_STATUS_OK,
    CHAT_STATUS_RECEIVED,
    record_chat_message,
    record_chat_response,
    record_chat_ttft,
    record_chat_turn_duration,
    record_ws_connect,
    record_ws_disconnect,
)

# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class AlertType(str, Enum):
    info = "info"
    warning = "warning"
    error = "error"


class DeployMode(str, Enum):
    paper = "paper"
    live = "live"


class AutoresearchKind(str, Enum):
    alpha_mining = "alpha_mining"
    ml_campaign = "ml_campaign"


class JobNamespaceType(str, Enum):
    ml_train = "ml_train"
    ml_labels = "ml_labels"
    backtest = "backtest"
    autoresearch = "autoresearch"
    engine = "engine"
    tune = "tune"
    backfill = "backfill"
    eval = "eval"


JOB_NAMESPACE_BY_JOB_TYPE: Final[dict[str, JobNamespaceType]] = {
    "ml_train": JobNamespaceType.ml_train,
    "ml_labels": JobNamespaceType.ml_labels,
    "backtest": JobNamespaceType.backtest,
    "autoresearch": JobNamespaceType.autoresearch,
    "engine": JobNamespaceType.engine,
    "tune": JobNamespaceType.tune,
    "backfill": JobNamespaceType.backfill,
    "reanalyze": JobNamespaceType.backfill,
    "field_ingestion": JobNamespaceType.backfill,
    "vendor_tick_ingest": JobNamespaceType.backfill,
    "eval": JobNamespaceType.eval,
}


AUTORESEARCH_KIND_FIELD: Final[str] = "autoresearch_kind"


class DeployLaunchRequest(BaseModel):
    strategy_id: str
    mode: DeployMode
    capital: Decimal
    instruments: List[str]


class CreateAlertRequest(BaseModel):
    type: AlertType
    title: str
    body: str
    strategy_id: Optional[str] = None


class BackendType(str, Enum):
    claude_agent_sdk = "claude_agent_sdk"
    google_adk = "google_adk"


class ProviderAuthRequest(BaseModel):
    """BYOK provider authentication for POST /sessions."""

    provider: str
    api_key: Optional[str] = None
    secret_ref: Optional[Union[str, dict]] = None
    base_url: Optional[str] = None


class AgentModelConfigRequest(BaseModel):
    """Non-secret model/provider selection for POST /sessions."""

    provider: Optional[str] = None
    model: Optional[str] = None
    billing_mode: str = "system_credit"


class CreateSessionRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    backend: BackendType
    api_key: Optional[str] = None
    user_id: Optional[str] = None
    provider_auth: Optional[ProviderAuthRequest] = None
    agent_model_config: Optional[AgentModelConfigRequest] = Field(None, alias="model_config")
    restore_session_id: Optional[str] = Field(None, max_length=128)
    use_subscription: bool = False


class CreateSessionResponse(BaseModel):
    session_id: str
    backend: str
    token: str


class DeleteSessionResponse(BaseModel):
    status: str


class SessionStatusResponse(BaseModel):
    session_id: str
    backend: str
    is_alive: bool
    created_at: str
    last_active_at: str


class LoginRequest(BaseModel):
    username: str = Field(
        min_length=LOGIN_USERNAME_MIN_LENGTH,
        max_length=LOGIN_USERNAME_MAX_LENGTH,
    )
    password: str = Field(
        min_length=LOGIN_PASSWORD_MIN_LENGTH,
        max_length=LOGIN_PASSWORD_MAX_LENGTH,
    )


class GoogleLoginRequest(BaseModel):
    credential: str = Field(min_length=1, max_length=4096)


class LoginResponse(BaseModel):
    user_id: str
    username: str
    token: str
    expires_in: int


class MeResponse(BaseModel):
    user_id: str
    username: str


class RegisterRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    email: str = Field(pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$", max_length=254)
    password: str = Field(min_length=8, max_length=1024)
    cf_turnstile_response: Optional[str] = None


class ForgotPasswordRequest(BaseModel):
    email: str = Field(pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$", max_length=254)
    cf_turnstile_response: Optional[str] = None


class ResetPasswordRequest(BaseModel):
    token: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=1024)


class ChangePasswordRequest(BaseModel):
    old_password: str = Field(min_length=8, max_length=1024)
    new_password: str = Field(min_length=8, max_length=1024)


# ---------------------------------------------------------------------------
# Module-level state
# ---------------------------------------------------------------------------

session_manager = _app_context.session_manager
# PostProcessor: rewrites assistant chunks (currently markdown-table → code).
# Module-level so the markdown-it parser is reused across websocket frames.
_post_processor = PostProcessor()
billing_ledger = _app_context.billing_ledger
job_admission_service = _app_context.job_admission_service
_cleanup_task: Optional[asyncio.Task] = None

# Rate limiter — @limiter.limit(...) decorators on individual endpoints.
limiter = _app_context.limiter

# Single ownership policy instance shared by every CRUD endpoint.
_ownership_policy = _app_context.ownership_policy


_INTERNAL_TOKEN_PREFIX = "internal:"


def _is_valid_internal_service_token(token: Optional[str]) -> bool:
    """Return True when ``token`` is a valid ``internal:<secret>`` service token.

    Canonical internal-token check shared across the API surface (the
    ``rivus.routes.research`` helper delegates here) so there is exactly one
    place that validates service-to-service auth.
    """
    if not token or not token.startswith(_INTERNAL_TOKEN_PREFIX):
        return False
    expected = os.environ.get("RIVUS_INTERNAL_SERVICE_TOKEN", "")
    if not expected:
        return False
    # Compare as bytes: ``token`` is attacker-controlled (now reached from the
    # outer edge-verify 403 path, ADR-066) and may hold non-ASCII octets, on
    # which ``secrets.compare_digest`` raises TypeError for a str. ``str.encode``
    # never raises and keeps the compare constant-time.
    presented = token[len(_INTERNAL_TOKEN_PREFIX) :]
    return secrets.compare_digest(presented.encode("utf-8"), expected.encode("utf-8"))


def _resolve_caller_user_id(
    x_session_id: Optional[str],
    x_rivus_token: Optional[str] = None,
) -> Optional[str]:
    """Return the caller's user_id from JWT (preferred) or ``X-Session-Id``.

    Precedence:
    1. ``X-Rivus-Token`` prefixed ``internal:<token>`` — validated against
       ``RIVUS_INTERNAL_SERVICE_TOKEN`` for service-to-service calls. It does
       not identify a user; endpoints that need ownership must read it from
       job metadata or receive a forwarded user token.
    2. ``X-Rivus-Token`` (stateless user JWT) — wins when present and valid.
    3. ``X-Session-Id`` (chat-session HMAC) — fallback for legacy callers.
    4. ``None`` — anonymous caller; callers should raise 401.
    """
    local_backtest_user_id = selected_local_backtest_user_id()
    if local_backtest_user_id is not None:
        return local_backtest_user_id
    if x_rivus_token and x_rivus_token.startswith(_INTERNAL_TOKEN_PREFIX):
        submitted = x_rivus_token[len(_INTERNAL_TOKEN_PREFIX) :]
        expected = os.environ.get("RIVUS_INTERNAL_SERVICE_TOKEN", "")
        if expected and secrets.compare_digest(submitted, expected):
            return None
        # Token present but wrong — return None so callers raise 401.
        return None
    if x_rivus_token:
        resolved = _auth.resolve_bearer_credential(x_rivus_token)
        if resolved is not None:
            # REST is full-scope only. A non-FULL PAT (e.g. LIVE_EXECUTION)
            # resolves to no user, so every caller — the ~41 that call this
            # resolver directly and the ``_require_caller_user_id`` funnel alike
            # — denies it (401). Scoped PATs are honored only on the MCP surface.
            if RivusTokenScope.FULL not in resolved.scopes:
                return None
            return resolved.user_id
    if not x_session_id:
        return None
    return extract_session_user(x_session_id, manager=session_manager)


# Per-user cache for _caller_is_admin registry lookups.
# Keyed by user_id; value is (expiry_monotonic, is_admin_bool).
# Negative (non-admin) results are cached with the same TTL.
# Exceptions are NOT cached — fail-closed semantics preserved.
_ADMIN_CHECK_CACHE: dict[str, tuple[float, bool]] = {}
_ADMIN_CHECK_CACHE_TTL: float = 30.0  # seconds; admin role changes propagate within this window
_ADMIN_CHECK_CACHE_MAX_SIZE: int = 2000  # prevents unbounded growth in multi-tenant deployments
_admin_check_cache_lock: threading.Lock = threading.Lock()


def _filter_by_owner(records: list[dict], user_id: Optional[str]) -> list[dict]:
    """Return ``records`` filtered to those readable by ``user_id``.

    Each record is a dict carrying a ``user_id`` field (resource owner).
    The caller may read records they own; the admin sees every record
    regardless of owner. Ownerless records are hidden from non-admin callers.

    ``user_id == None`` (anonymous caller — no resolvable ``X-Rivus-Token`` /
    ``X-Session-Id``) yields an EMPTY result: anonymous callers must never see
    any tenant's records. Endpoints that should reject anonymous callers
    outright instead of returning an empty list must use
    ``_require_caller_user_id`` (raises 401) before reaching this filter.
    """
    if user_id is None:
        return []
    if _caller_is_admin(user_id):
        return list(records)
    out: list[dict] = []
    policy = _ownership_policy
    for rec in records:
        owner = (rec or {}).get("user_id") if isinstance(rec, dict) else None
        if policy.check_read(user_id, owner):
            out.append(rec)
    return out


def _caller_is_admin(user_id: Optional[str]) -> bool:
    """Return True for token-admins or registered users with role=admin.

    The ``_ownership_policy.is_admin`` fast-path is always evaluated uncached
    (in-memory, no I/O).  Registry lookups (DynamoDB) are cached per user_id
    with a ``_ADMIN_CHECK_CACHE_TTL``-second TTL so that repeated calls within
    a single request (or burst of requests) for the same user do not each
    block on a cold DynamoDB round-trip.  Negative (non-admin) results are
    cached identically.  Exceptions are never cached — the function returns
    False (fail-closed) with a warning, exactly as before.
    """
    if _ownership_policy.is_admin(user_id):
        return True
    if not isinstance(user_id, str) or not user_id:
        return False

    now = time.monotonic()
    with _admin_check_cache_lock:
        entry = _ADMIN_CHECK_CACHE.get(user_id)
        if entry is not None and now < entry[0]:
            return entry[1]

    try:
        user = _user_registry.get_by_id(user_id)
    except Exception as exc:  # noqa: BLE001 - auth should fail closed, not break reads.
        logger.warning("user_registry.get_by_id failed for admin check: %s", exc)
        return False

    result = isinstance(user, dict) and str(user.get("role") or "").lower() == "admin"
    with _admin_check_cache_lock:
        if len(_ADMIN_CHECK_CACHE) >= _ADMIN_CHECK_CACHE_MAX_SIZE:
            cutoff = time.monotonic()
            expired = [k for k, v in _ADMIN_CHECK_CACHE.items() if v[0] <= cutoff]
            for k in expired:
                del _ADMIN_CHECK_CACHE[k]
        _ADMIN_CHECK_CACHE[user_id] = (time.monotonic() + _ADMIN_CHECK_CACHE_TTL, result)
    return result


def _ownership_check_read(caller_user_id: Optional[str], owner_user_id: Optional[str]) -> bool:
    """Return whether caller_user_id may read owner_user_id's record.

    User-owned routes should fail closed for anonymous callers.
    """
    if caller_user_id is None:
        return False
    if _caller_is_admin(caller_user_id):
        return True
    return _ownership_policy.check_read(caller_user_id, owner_user_id)


def _ownership_check_write(caller_user_id: Optional[str], owner_user_id: Optional[str]) -> bool:
    """Return whether caller_user_id may mutate owner_user_id's record.

    User-owned routes should fail closed for anonymous callers.
    """
    if caller_user_id is None:
        return False
    if _caller_is_admin(caller_user_id):
        return True
    return _ownership_policy.check_write(caller_user_id, owner_user_id)


def _require_caller_user_id(x_session_id: Optional[str], x_rivus_token: Optional[str]) -> str:
    """Resolve the caller user_id or raise 401 for anonymous callers.

    A non-FULL scoped PAT (e.g. ``LIVE_EXECUTION``) resolves to no user in
    ``_resolve_caller_user_id`` (REST is full-scope only), so it is denied here
    like any anonymous caller — no separate scope guard is needed, and the same
    default-deny holds for every endpoint that resolves the caller directly.
    """
    uid = _resolve_caller_user_id(x_session_id, x_rivus_token)
    if not uid:
        raise HTTPException(status_code=401, detail=_AUTH_REQUIRED_DETAIL)
    return uid


def _caller_user_id_dep(
    x_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> str:
    """Shared FastAPI dependency resolving the authenticated caller's user_id.

    THE raising dependency for any route that scopes data to its caller. Routes
    must not hand-roll the ``Header(...)`` + ``_resolve_caller_user_id`` + 401
    idiom, and must not use the non-raising ``_resolve_caller_user_id`` for a
    tenant-scoped read: an anonymous caller filtered to an empty result set
    renders a plausible zeroed aggregate instead of a 401 (ADR-161).
    """
    return _require_caller_user_id(x_session_id, x_rivus_token)


def _admin_caller_user_id_dep(
    x_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> str:
    """Resolve the caller's user_id and require that they are a platform admin.

    For operator surfaces that expose whole-platform aggregates across every
    tenant (``/api/health``, ``/api/metrics/trading``). Anonymous callers get
    401; authenticated non-admins get 403. Per-tenant equivalents of those
    numbers are served by ``/api/dashboard/snapshot`` and
    ``/api/portfolio/context`` (ADR-161).
    """
    user_id = _require_caller_user_id(x_session_id, x_rivus_token)
    if not _caller_is_admin(user_id):
        raise HTTPException(status_code=403, detail="Admin privileges required")
    return user_id


def _engines_visible_to(caller_user_id: Optional[str]) -> list[tuple[str, dict[str, Any]]]:
    """Return the ``(engine_id, engine)`` pairs of the registry ``caller_user_id`` may read.

    The engine registry is a single cross-tenant mapping, so every endpoint that
    surfaces engine state must scope it to the caller. This is the ONE place
    that decision is made — three read endpoints previously iterated the registry
    unscoped and leaked one tenant's engines (config, metrics, lease owner,
    health) to another (RV-engine-tenant-leak-b25f).

    Ownership uses the same policy as :func:`_filter_by_owner`: the admin sees
    every engine, everyone else sees only their own, and an anonymous caller
    (``None``) sees nothing. Ownerless engines are hidden from non-admins —
    ``OwnershipPolicy.check_read`` fails closed on a missing owner.

    Hiding an engine from its rightful owner is not a risk this filter carries:
    every engine record has a real ``user_id``. ``JobStore._create_typed_job``
    stamps one through ``_coerce_user_id``, which raises on a missing, invalid,
    or reserved id, and both boot restore (``_restore_typed_jobs``) and
    :func:`_normalize_restored_engine_identity` (``{**engine, **updates}``)
    carry it through unchanged.

    Returns a list — a snapshot — so callers may mutate the registry (e.g. drop
    a quarantined record) while iterating the result.

    ADR-161: this is a signature-preserving wrapper over
    ``rivus.engine_registry.engines_visible_to``, which owns the mapping. It is
    admin-WIDENED and therefore correct only for LISTING surfaces. Anything that
    sums engines must call ``engine_registry.engines_owned_by`` instead — an
    admin's own portfolio total is their own engines, not the platform's.
    """
    if caller_user_id is None:
        return []
    return engine_registry.engines_visible_to(
        caller_user_id, is_admin=_caller_is_admin(caller_user_id)
    )


def _engine_readable_by(engine_id: str, caller_user_id: Optional[str]) -> Optional[dict[str, Any]]:
    """Return the registry's engine record iff ``caller_user_id`` may read it, else ``None``.

    Companion to :func:`_engines_visible_to` for the routes that address one
    engine by id. Those took an ``engine_id`` straight off the path and served
    whatever it named, so any caller who could guess or enumerate an id read
    another tenant's logs, fills, and equity curve (RV-engine-tenant-leak-b25f).

    A non-owned engine is reported exactly like a missing one — callers turn
    both into the same empty response, with the same status code — so the
    response *content* reveals nothing about which engine ids exist. This
    mirrors the MCP surface, where a non-owned engine is likewise reported as
    "not found".

    Content, not timing: a hit here runs an ownership check that may cost a
    cold ``_caller_is_admin`` registry round-trip, while a miss returns before
    it, so existence is still distinguishable by latency. Engine ids are
    server-generated and not enumerable, so that residual side channel is
    accepted rather than papered over with a constant-time path.
    """
    return engine_registry.engine_readable_by(
        engine_id,
        caller_user_id,
        is_admin=_caller_is_admin(caller_user_id),
    )


def _startup_engine_user_id() -> str:
    """Return the real user that owns server-started engine jobs."""
    admin = _user_registry.get_first_admin() or {}
    user_id = str(admin.get("user_id") or "").strip()
    if not user_id or user_id in _RESERVED_USER_IDS:
        raise RuntimeError(
            "Server startup engine submission requires a real admin user in the "
            "Rivus user registry; no system/admin fallback is allowed."
        )
    return user_id


RESOURCE_JOB_TERMINAL_STATUSES: Final[frozenset[str]] = frozenset(
    {
        "cancelled",
        "complete",
        "completed",
        "done",
        "failed",
        "interrupted",
        "stopped",
        "success",
        "succeeded",
    }
)


def _reserve_resource_job(
    user_id: str,
    job_kind: JobKind,
    *,
    operation_id: str,
) -> JobReservation | None:
    """Reserve a hard resource-governance job slot when enforcement is enabled."""
    if job_admission_service is None:
        return None
    try:
        return job_admission_service.reserve(user_id, job_kind, operation_id=operation_id)
    except JobCapExceeded as exc:
        raise HTTPException(
            status_code=409,
            detail=(
                f"{job_kind.value} capacity is full for this user "
                f"({exc.active}/{exc.limit} active)"
            ),
        ) from exc


def _resource_job_reservation_fields(reservation: JobReservation | None) -> dict[str, str]:
    if reservation is None:
        return {}
    return {
        RESOURCE_JOB_ADMISSION_TOKEN_FIELD: reservation.token,
        RESOURCE_JOB_ADMISSION_KIND_FIELD: reservation.job_kind.value,
        RESOURCE_JOB_ADMISSION_USER_FIELD: reservation.user_id,
    }


def _release_resource_job_from_meta(meta: Mapping[str, Any] | None) -> None:
    if job_admission_service is None or meta is None:
        return
    token = str(meta.get(RESOURCE_JOB_ADMISSION_TOKEN_FIELD) or "").strip()
    user_id = str(meta.get(RESOURCE_JOB_ADMISSION_USER_FIELD) or meta.get("user_id") or "").strip()
    raw_kind = str(meta.get(RESOURCE_JOB_ADMISSION_KIND_FIELD) or "").strip()
    if not token or not user_id or not raw_kind:
        return
    try:
        job_admission_service.release(
            JobReservation(token=token, user_id=user_id, job_kind=JobKind(raw_kind))
        )
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning(
            "resource_job_admission_release_failed",
            extra={"user_id": user_id, "job_kind": raw_kind, "error": str(exc)},
        )


def _release_resource_job_if_terminal(meta: Mapping[str, Any] | None) -> None:
    if meta is None:
        return
    status = str(meta.get("status") or "").strip().lower()
    if status in RESOURCE_JOB_TERMINAL_STATUSES:
        _release_resource_job_from_meta(meta)


def _release_restored_terminal_resource_jobs(jobs: Mapping[str, Mapping[str, Any]]) -> None:
    for meta in jobs.values():
        _release_resource_job_if_terminal(meta)


_metrics_task: Optional[asyncio.Task] = None
_paper_scanner_task: Optional[asyncio.Task] = None
_batch_poll_task: Optional[asyncio.Task] = None
_campaign_child_compute_reconcile_task: Optional[asyncio.Task] = None


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------


async def _metrics_publish_loop() -> None:
    """Background loop: refresh Prometheus gauges and log a live metrics chain.

    Runs every METRICS_PUBLISH_INTERVAL_SECONDS (default 60 s). Publishing on a
    schedule means gauges are always current even when /metrics is not scraped,
    and the log line provides a human-readable chain of live trading + system
    health without requiring an HTTP request.
    """
    _log = logging.getLogger("rivus.metrics_loop")
    while True:
        await asyncio.sleep(METRICS_PUBLISH_INTERVAL_SECONDS)
        flat = await asyncio.to_thread(
            refresh_prometheus_gauges,
            engine_registry.engines_platform_scope(
                reason=PlatformScopeReason.PROMETHEUS_GAUGE_REFRESH
            ),
        )
        error_rate = _compute_http_error_rate()
        _log.info(
            "[chain] uptime=%.0fs engines=%d pnl=%.2f equity=%.2f trades=%d "
            "win_rate=%.1f%% max_dd=%.2f%% cur_dd=%.2f%% "
            "cpu=%.1f%% mem=%.1f%% rss_mb=%.1f "
            "err_rate=%s",
            flat.get("uptime_seconds", 0),
            int(flat.get("active_engines", 0)),
            flat.get("total_pnl", 0.0),
            flat.get("total_equity", 0.0),
            int(flat.get("total_trades", 0)),
            flat.get("win_rate", 0.0) * 100,
            flat.get("max_drawdown", 0.0) * 100,
            flat.get("current_drawdown", 0.0) * 100,
            flat.get("cpu_percent", 0.0),
            flat.get("memory_percent", 0.0),
            flat.get("memory_rss_bytes", 0.0) / 1024 / 1024,
            "%.4f" % error_rate if error_rate is not None else "n/a",
        )


async def _cleanup_loop():
    while True:
        await asyncio.sleep(CLEANUP_LOOP_INTERVAL_SECONDS)
        await session_manager.cleanup_idle_sessions()
        await _reclaim_expired_workspaces_tick()
        await _reclaim_terminal_backtest_admission_slots_tick()
        await _sweep_orphaned_backtest_jobs_tick()


async def _sweep_orphaned_backtest_jobs_tick() -> None:
    """Recurring sweep for backtest rows whose owning process is gone.

    Every other terminalization mechanism — the per-job reconciler thread, its
    ADR-149 Batch fallback, and its wall-clock timeout — lives in the server
    process that dispatched the job. A thread dies with its process, and a
    ``queued`` row in DynamoDB then has no owner and no timer of its own, so
    nothing ever asks whether it outlived its deadline. Until now the only
    process-independent path was the identical sweep run once at startup, which
    means a row orphaned at 00:05 stayed non-terminal until the next deploy.

    Cheap enough to run on the existing cleanup tick: enumeration is two
    status-filtered GSI-B queries (``queued#``/``running#``) bounded by the live
    non-terminal backlog, not by total job history.

    Safe to run repeatedly and concurrently with the startup sweep and with
    other server processes: ``_start_backtest_reconciler`` is idempotent per
    process (it refuses a job already in its ownership set), and cross-process
    contention is resolved by the set-once ``backtest_terminal_recorded_by``
    CAS marker, so exactly one process finalizes any given job.
    """
    try:
        worker_url = _get_compute_worker_url()
    except HTTPException:
        # No compute worker configured/reachable: the sweep's re-attach and
        # complete-from-result paths have nothing to talk to. Skipping is
        # correct — the next tick retries, and startup recovery still runs.
        return
    try:
        await asyncio.to_thread(_reconcile_backtest_jobs_at_startup, worker_url)
    except Exception as exc:  # noqa: BLE001 - a sweep fault must not kill the loop
        logger.warning("orphaned_backtest_sweep_failed", extra={"error": str(exc)})


async def _reclaim_expired_workspaces_tick() -> None:
    """Recurring workspace-kernel reclaim (ADR-029).

    Runs on the existing cleanup loop tick (every CLEANUP_LOOP_INTERVAL_SECONDS),
    not a new daemon. Marks expired active workspace leases as reclaimed. No-op
    when POSTGRES_DSN is unset. Failures are logged but never break the loop —
    the reclaim is best-effort and retried on the next tick.
    """
    postgres_dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not postgres_dsn:
        return

    def _reclaim_sync() -> list[str]:
        from rivus.preflight import db as preflight_db  # noqa: PLC0415
        from rivus.preflight.workspace_kernel import reclaim_expired_workspaces  # noqa: PLC0415

        return reclaim_expired_workspaces(preflight_db, dsn=postgres_dsn)

    try:
        reclaimed = await asyncio.to_thread(_reclaim_sync)
    except Exception as exc:  # pragma: no cover - defensive: keep loop alive
        logger.warning("workspace_kernel_reclaim_tick_failed", extra={"error": str(exc)})
        return
    if reclaimed:
        logger.info(
            "workspace_kernel_reclaim_tick",
            extra={"count": len(reclaimed), "workspace_ids": reclaimed},
        )


async def _reclaim_terminal_backtest_admission_slots_tick() -> None:
    """Backstop sweep that releases admission slots held by terminal jobs.

    Runs on the existing cleanup-loop tick (not a new daemon). Enumerates every
    held ``backtest-memory-admission`` slot and releases each whose holder job is
    already terminal — the server-side equivalent of the manual CAS-guarded sweep
    that recovered the 2026-07-16 staging incident (6 terminal holders collapsed
    concurrency to ~1 for ~4h). This is the backstop for slots the main
    reconciler and the lazy-heal paths never released because their reconciler
    died (rolling deploy / replica loss); the ~4h lease expiry remains the final
    safety net.

    Release is token-fenced + CAS-guarded, so it is safe under concurrent server
    replicas. Only slots whose holder meta is loadable AND terminal are released;
    a slot whose holder meta is missing (mid-creation / not yet visible) is left
    to lease expiry (conservative — never reclaim a slot for a live job). Failures
    are logged but never break the loop (best-effort, retried next tick).
    """
    from rivus.mcp.tools import _WORKER_TERMINAL

    def _sweep_sync() -> int:
        store = _get_backtest_job_store()
        held = store.list_held_backtest_profile_reservations()
        released = 0
        for reservation in held:
            holder = store.load_backtest_meta(reservation.attempt_job_id)
            if holder is None:
                continue
            if holder.get("status") not in _WORKER_TERMINAL:
                continue
            if store.release_backtest_profile_reservation(
                reservation.profile, reservation.reservation_token
            ):
                released += 1
        return released

    try:
        released = await asyncio.to_thread(_sweep_sync)
    except Exception as exc:  # pragma: no cover - defensive: keep loop alive
        logger.warning("backtest_admission_slot_reclaim_tick_failed", extra={"error": str(exc)})
        return
    if released:
        logger.info("backtest_admission_slot_reclaim_tick", extra={"released": released})


def _restore_autoresearch_jobs_from_disk() -> int:
    """Populate ``_autoresearch_jobs`` from the autoresearch-jobs namespace.

    ``restore_autoresearch_jobs`` rehydrates each persisted campaign meta and
    flips any zombie (dead-pid running / queued) entry to ``interrupted``. The
    persisted meta is written by :func:`launch_autoresearch` in the same dict
    shape the in-memory map expects, so downstream consumers (``GET /research``,
    ``GET /api/research/autoresearch/<id>``, :func:`_resolve_campaign_dir`,
    :func:`_campaign_is_running`) keep working unchanged. The ``source`` field
    is set to ``"restored"`` (distinct from the launch-time ``"chat"``) so UI
    clients can flag restart survivors if they wish.

    Live entries already present in ``_autoresearch_jobs`` are left untouched.

    Returns the number of restored entries.
    """
    restored_metas: dict[str, dict] = {}
    _get_job_store().restore_autoresearch_jobs(restored_metas)
    restored = 0
    for job_id, meta in restored_metas.items():
        if job_id in _autoresearch_jobs:
            continue  # never overwrite a live entry
        if meta.get(CAMPAIGN_LAUNCH_LOCK_FLAG):
            # Launch-lock marker rows share the autoresearch namespace but are
            # not campaigns — never hydrate them into the in-memory job map.
            continue
        family_label = meta.get("alpha_family") or meta.get("strategy_family", "")
        restored_job = dict(meta)
        restored_job.update(
            {
                "job_id": job_id,
                "campaign_id": meta.get("campaign_id") or job_id,
                AUTORESEARCH_KIND_FIELD: meta.get(AUTORESEARCH_KIND_FIELD),
                "description": meta.get("description", ""),
                "alpha_family": family_label,
                "family": family_label,
                "universe": list(meta.get("universe") or []),
                "max_loops": int(meta.get("max_loops") or 0),
                "worldview_id": meta.get("worldview_id"),
                "status": meta.get("status"),
                "source": "restored",
                "logs": [],  # in-memory tail starts empty; on-disk job.log preserved
                "started_at": meta.get("started_at") or meta.get("created_at"),
                "finished_at": meta.get("finished_at"),
                "error": meta.get("error"),
                "failure_reason": meta.get("failure_reason"),
                "user_id": meta.get("user_id"),
                "session_dir": meta.get("session_dir"),
            }
        )
        for field_name in ML_RESEARCH_CAMPAIGN_META_FIELDS:
            value = meta.get(field_name)
            if value is not None:
                restored_job[field_name] = value
        _autoresearch_jobs[job_id] = restored_job
        restored += 1
    logger.info("Restored %d autoresearch jobs from job store", restored)
    return restored


def _resolve_engine_config_from_store(entry: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Re-resolve an engine's launch config from the StrategyConfigStore.

    Thin wrapper binding the server's config-store singleton to the shared
    resolver (``rivus.engine_config_resolver``) used by both takeover paths
    (server-startup reconciler and trading-worker watchdog, ADR-027).

    Can raise ``MissingFrequencyError`` (``rivus.engine_launch``) for a store
    entry with neither ``primary_frequency`` nor ``bar_frequencies`` set — this
    wrapper does not catch it. ``attempt_engine_takeover``, the sole caller of
    this function via ``resolve_config=``, is the guard boundary that catches
    it per-engine so one corrupted entry doesn't abort the whole
    ``_auto_restart_interrupted_engines`` scan pass.
    """
    from rivus.engine_config_resolver import resolve_engine_config_from_store

    return resolve_engine_config_from_store(entry, _get_strategy_config_store)


def _auto_restart_interrupted_engines() -> None:
    """Re-dispatch engines that were running when the server last stopped.

    Called once at startup after ``restore_engine_jobs`` has flipped zombie
    "running" entries to "interrupted". As a self-healing backstop (the restore
    pass can time out on a cold DynamoDB and never persist the flip), this
    function also reconciles any engine still stuck at a stale ``running``/
    ``queued`` to ``interrupted`` using the SAME single-source liveness
    predicate (``engine_is_zombie``) before restarting it — so a zombie engine
    is revived even if the restore-time flip was missed.

    Eligibility is decided by ``desired_state`` alone; ``mode`` never gates it,
    so live engines recover exactly like paper ones. Repeated failing takeovers
    of the same engine are rate-limited by the durable per-engine backoff inside
    ``attempt_engine_takeover``.

    The actual CAS-guarded dispatch is delegated to ``attempt_engine_takeover``
    (ADR-027) — the shared implementation used by both this startup reconciler
    and the per-worker watchdog loop.  This prevents double-launch if both
    paths run concurrently: exactly one can win the CAS.
    """
    import httpx as _httpx

    from rivus.engine_desired_state import engine_wants_running
    from rivus.engine_takeover import attempt_engine_takeover

    trading_url = os.environ.get("TRADING_WORKER_URL", "").strip().rstrip("/") or os.environ.get(
        "ENGINE_WORKER_URL", ""
    ).strip().rstrip("/")
    if not trading_url:
        logger.info("engine_auto_restart_skipped", extra={"reason": "TRADING_WORKER_URL not set"})
        return

    # Read directly from the job store — the registry may be empty if restore_engine_jobs
    # timed out at startup (common on slow DynamoDB cold starts).
    store = _get_job_store()
    store_entries: dict[str, dict] = {}
    try:
        for engine_id, meta in store.list_engine_jobs():
            if isinstance(meta, dict):
                store_entries[engine_id] = meta
    except Exception as exc:
        logger.warning("engine_auto_restart_store_read_failed", extra={"error": str(exc)})
    # Merge with the in-memory registry (prefer job-store data for config completeness)
    all_candidates: dict[str, dict] = {**store_entries}
    for eid, entry in engine_registry.engines_platform_scope(
        reason=PlatformScopeReason.STARTUP_JOB_RESTORE
    ).items():
        if eid not in all_candidates:
            all_candidates[eid] = entry

    # Additive safety net (AC3): alert on any engine continuously stuck in a
    # non-clean recovery state past the threshold, independent of the
    # zombie-reconciliation/takeover loop below. Never touches the loop's
    # control flow or dispatch decisions -- see rivus/engine_recovery_stuck_alert.py.
    from rivus.engine_recovery_stuck_alert import scan_for_stuck_recovery_engines

    scan_for_stuck_recovery_engines(all_candidates.items(), source="server-startup")

    restarted = 0
    for engine_id, entry in all_candidates.items():
        if not isinstance(entry, dict):
            logger.warning("live_engine_restore_quarantined", extra={"engine_id": engine_id})
            continue
        entry = _normalize_restored_engine_identity(engine_id, entry)
        if entry is None:
            continue
        status = entry.get("status")

        # Intentional stop — never auto-resume.
        if not engine_wants_running(entry):
            logger.info(
                "engine_auto_restart_skipped",
                extra={
                    "engine_id": engine_id,
                    "reason": "desired_state is not running",
                    "desired_state": entry.get("desired_state"),
                    "status": status,
                },
            )
            continue

        # Zombie reconciliation (startup-only): flip engines still stuck at
        # running/queued (dead pid / stale heartbeat) to interrupted.
        # Genuinely-alive engines (including Batch with a fresh lease) are left
        # running and skipped.
        if status != _INTERRUPTED_STATUS:
            if not engine_is_zombie(entry):
                continue
            logger.info(
                "engine_zombie_reconciled",
                extra={
                    "engine_id": engine_id,
                    "prior_status": status,
                    "pid": entry.get("pid"),
                    "reason": "dead pid / stale heartbeat at startup auto-restart",
                },
            )
            try:
                _get_job_store().update_engine_meta(
                    engine_id,
                    {"status": _INTERRUPTED_STATUS, "error": _INTERRUPTED_ERROR},
                )
            except Exception as exc:  # pragma: no cover - defensive: never block startup
                logger.warning(
                    "engine_zombie_reconcile_failed",
                    extra={"engine_id": engine_id, "error": str(exc)},
                )
            entry = {
                **entry,
                "status": _INTERRUPTED_STATUS,
                "error": _INTERRUPTED_ERROR,
                "recovery_pause_state": None,
                "recovery_pause_since": None,
            }

        # Before dispatching a takeover for an interrupted engine, verify the
        # underlying AWS Batch job is not actually still running on a retry
        # attempt (the Bug-2 Spot-reclaim scenario): AWS Batch auto-retries the
        # same job onto a new host, so re-dispatching here would double-run a
        # live-trading engine. Reuse the SAME shared reconciliation the read-time
        # status path uses — on a live Batch job it flips the durable status back
        # to running via the shared CAS and we skip the takeover; on a
        # dead/absent job (or an unreachable worker) it returns False and we
        # dispatch as before.
        from rivus.mcp.tools_live_sync import reconcile_interrupted_engine_if_batch_running

        if reconcile_interrupted_engine_if_batch_running(
            sys.modules[__name__], engine_id, entry.get("error")
        ):
            logger.info(
                "engine_auto_restart_skipped",
                extra={
                    "engine_id": engine_id,
                    "reason": "batch job still running on retry attempt; reconciled to running",
                },
            )
            continue

        # Delegate the CAS-guarded dispatch to the shared takeover implementation.
        # This is the same function used by the watchdog — one code path, no
        # duplication.  The "server-startup" sentinel worker_id is used here
        # because the server does not renew its lease; it acquires once and
        # immediately hands off to the trading worker, which takes the next
        # renewal from there.
        def _make_dispatch(url: str) -> Any:
            def _dispatch(eid: str) -> None:
                resp = _internal_service_request(
                    _httpx.post,
                    f"{url}/jobs",
                    base_url=url,
                    json={"job_id": eid, "type": "engine"},
                    headers=_internal_worker_headers(),
                    timeout=10.0,
                )
                resp.raise_for_status()

            return _dispatch

        succeeded = attempt_engine_takeover(
            engine_id=engine_id,
            meta=entry,
            worker_id="server-startup",
            job_store=store,
            dispatch=_make_dispatch(trading_url),
            resolve_config=_resolve_engine_config_from_store,
            allow_interrupted_restart=True,
            # One-shot caller: no cross-tick dedup state to carry, same as the
            # stuck-recovery scan above.
            alerted_state=None,
        )
        if succeeded:
            # ``attempt_engine_takeover`` has just persisted
            # ``status=running, error=None`` to the durable job store
            # (rivus/engine_takeover.py). Re-read that fresh meta so the
            # in-memory registry mirrors the cleared durable state, instead of
            # rebuilding from the stale ``entry`` snapshot captured above — which
            # still carries the INTERRUPTED error string. Rebuilding from
            # ``entry`` and only overwriting ``status`` (the old behaviour) left
            # the registry record reporting ``status="running"`` with a ghost
            # ``error`` that get_paper_strategy_status then surfaced, making a
            # healthy engine look crashed. If the store cannot return the
            # just-written meta (unexpected — the takeover only succeeds after
            # the write), rebuild the running state explicitly with the
            # interrupted error cleared rather than silently propagating it.
            fresh = store.get_engine_meta(engine_id)
            if fresh is None:
                fresh = {**entry, "status": _RUNNING_STATUS, "error": None, "pid": None}
            engine_registry.put_engine_record(engine_id, fresh)
            restarted += 1

    if restarted:
        logger.info("engine_auto_restart_complete", extra={"count": restarted})


def _submit_tennis_engine_to_worker() -> None:
    """Submit the tennis GS EP paper engine to the trading worker as a standard engine job.

    Called once at server startup after ``_auto_restart_interrupted_engines`` runs.
    Reads engine params from env vars — same vars as the former in-process constructor
    call. If TRADING_WORKER_URL is not configured, logs a warning and returns with no
    in-process fallback (AC-4). If the job record already exists in the job store
    (i.e. server restart), skip create+POST and let ``_auto_restart_interrupted_engines``
    handle re-dispatch — prevents double-submission (409) on restart.
    """
    import httpx as _httpx

    trading_url = os.environ.get("TRADING_WORKER_URL", "").strip().rstrip("/") or os.environ.get(
        "ENGINE_WORKER_URL", ""
    ).strip().rstrip("/")
    if not trading_url:
        logger.warning(
            "tennis_engine_startup_skipped",
            extra={"reason": "TRADING_WORKER_URL not set"},
        )
        return

    engine_id = "tennis_gs_paper"

    # If a record already exists, _auto_restart_interrupted_engines has already
    # re-POSTed it (it runs before this function). Skip to avoid 409.
    existing = _get_backtest_job_store().get_engine_meta(engine_id)
    if existing is not None:
        logger.info(
            "tennis_engine_already_registered",
            extra={"engine_id": engine_id, "status": existing.get("status")},
        )
        return
    owner_user_id = _startup_engine_user_id()
    try:
        reservation = _reserve_resource_job(
            owner_user_id,
            JobKind.ENGINE,
            operation_id=f"engine:{engine_id}",
        )
    except HTTPException as exc:
        logger.warning(
            "tennis_engine_startup_skipped",
            extra={"reason": "engine resource capacity full", "detail": str(exc.detail)},
        )
        return
    reservation_fields = _resource_job_reservation_fields(reservation)

    engine_config: dict[str, Any] = {
        "strategy_name": "tennis_gs_ep",
        "mode": "paper",
        "initial_capital": float(os.environ.get("TENNIS_PAPER_CAPITAL", "10000")),
        "scan_interval": int(os.environ.get("TENNIS_SCAN_INTERVAL", str(2 * 3600))),
        "heartbeat_interval": int(os.environ.get("TENNIS_HEARTBEAT_INTERVAL", "60")),
        "signal_threshold": float(os.environ.get("TENNIS_SIGNAL_THRESHOLD", "4.5")),
        "target_win_pct": float(os.environ.get("TENNIS_TARGET_WIN_PCT", "0.01")),
        "max_stake_pct": float(os.environ.get("TENNIS_MAX_STAKE_PCT", "0.15")),
        "instruments": ["polymarket_tennis:grand_slams"],
    }

    store = _get_backtest_job_store()
    engine_meta = {
        "job_id": engine_id,
        "job_type": "engine",
        "status": "pending",
        "desired_state": "running",
        "user_id": owner_user_id,
        "pid": None,
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "config": engine_config,
        "strategy_id": "tennis_gs_ep",
        "strategy_name": "tennis_gs_ep",
        "mode": "paper",
        "instruments": ["polymarket_tennis:grand_slams"],
        **reservation_fields,
    }
    try:
        store.create_engine_job(engine_id, engine_meta)
    except (OSError, RuntimeError, ValueError):
        _release_resource_job_from_meta(reservation_fields)
        raise

    try:
        resp = _internal_service_request(
            _httpx.post,
            f"{trading_url}/jobs",
            base_url=trading_url,
            json={"job_id": engine_id, "type": "engine"},
            headers=_internal_worker_headers(),
            timeout=10.0,
        )
        resp.raise_for_status()
    except (_httpx.HTTPError, _httpx.TransportError) as exc:
        logger.warning(
            "tennis_engine_worker_post_failed",
            extra={"error": str(exc)},
        )
        # Mark interrupted so _auto_restart_interrupted_engines picks it up on
        # the next server restart rather than leaving a phantom "running" entry.
        store.update_engine_meta(engine_id, {"status": "interrupted"})
        _release_resource_job_from_meta(reservation_fields)
        return

    store.update_engine_meta(engine_id, {"status": "running"})

    engine_registry.put_engine_record(
        engine_id,
        {
            "engine_id": engine_id,
            "strategy_id": "tennis_gs_ep",
            "config": engine_config,
            "status": "running",
            "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "pid": None,
            "logs": [],
            "equity": engine_config["initial_capital"],
            "user_id": owner_user_id,
            **reservation_fields,
        },
    )
    logger.info(
        "tennis_engine_submitted",
        extra={"engine_id": engine_id, "trading_url": trading_url},
    )


@asynccontextmanager
async def _lifespan(app: FastAPI):
    global _cleanup_task, _metrics_task
    global _paper_scanner_task, _batch_poll_task, _campaign_child_compute_reconcile_task
    launch_id = os.environ.get("RIVUS_LAUNCH_ID", "")
    parent_pid = os.environ.get("RIVUS_PARENT_PID", "")
    logger.info(
        "rivus_lifespan_start",
        extra={
            "pid": os.getpid(),
            "ppid": os.getppid(),
            "parent_pid": parent_pid,
            "launch_id": launch_id,
        },
    )
    record_lifecycle_event("lifespan_start", "startup")
    app.state.onboarding_credentials = {}

    # Initialize the instrument catalog store on the shared catalog key space.
    # Store construction is deterministic; let it fail loud like the other
    # make_store_backend call sites in this file. make_catalog_store pins the
    # same partition key + sort-key prefix the migration writes with.
    from rivus.catalog.api import make_catalog_store

    set_catalog_store(
        make_catalog_store(
            table=RIVUS_DYNAMO_TABLE,
            region=_AWS_REGION,
            s3_bucket=RIVUS_S3_BUCKET,
        )
    )
    logger.info(
        "Instrument catalog store initialized",
        extra={"table": RIVUS_DYNAMO_TABLE, "region": _AWS_REGION},
    )

    if not getattr(app.state, "_quiet_access_filter_installed", False):
        logging.getLogger("uvicorn.access").addFilter(_QuietAccessFilter())
        app.state._quiet_access_filter_installed = True

    # Cache alert thresholds at startup so per-request handlers can read the
    # merged config (defaults only) without repeating disk I/O. Refresh
    # requires a server restart, which is fine for a config-style payload
    # that changes rarely.
    app.state.thresholds = load_thresholds()
    # Single-cloud coherence check (HARD RULE per spec_unify_worker_backend):
    # GCP host (RIVUS_CLOUD_BACKEND=gcp) must use WORKER_BACKEND=gcp_batch.
    # An aws_batch or local backend on a GCP server is a cross-cloud
    # misconfiguration that would silently dispatch to the wrong cloud.
    from rivus.cloud_backend import get_worker_backend as _get_worker_backend  # noqa: PLC0415

    _worker_backend = _get_worker_backend()
    if _settings.is_gcp and _worker_backend != "gcp_batch":
        raise RuntimeError(
            f"Single-cloud coherence violation: RIVUS_CLOUD_BACKEND=gcp (GCP-hosted server) "
            f"but WORKER_BACKEND={_worker_backend!r}. "
            "Set WORKER_BACKEND=gcp_batch on GCP deployments so all dispatch "
            "(preflight, compute, campaign) stays within GCP."
        )
    # GCP × store-backend compatibility is enforced in
    # rivus.store_factory._get_store_backend() — the single chokepoint every
    # factory call goes through — so a GCP+dynamodb misconfiguration fails at
    # module import, before this lifespan even runs.
    # Skip DynamoDB probe on GCP: no AWS credentials available in Cloud Run.
    if not _settings.is_gcp:
        asyncio.create_task(
            asyncio.to_thread(_probe_dynamodb_startup), name="dynamodb-startup-probe"
        )

    async def _refresh_creds_bg() -> None:
        try:
            await asyncio.to_thread(_refresh_onboarding_credentials)
        except Exception:
            logger.exception("Onboarding credentials refresh failed at startup")

    asyncio.create_task(_refresh_creds_bg())

    # Backtest jobs are NOT bulk-hydrated at startup. ``_backtest_jobs`` holds
    # only active (running/queued) jobs owned by a live thread in this
    # process; historical and completed jobs are served on demand by the lazy
    # read path (``_lookup_backtest_job`` / ``_collect_backtest_jobs``) which
    # merges the in-memory active jobs with the on-disk job store and the
    # ``BacktestResultStore`` summaries (ADR-025), flipping disk zombies to
    # ``interrupted`` lazily on first read. A proactive startup sweep
    # (``_reconcile_backtest_jobs_at_startup``, below) additionally reconciles
    # every job left ``running``/``queued`` by a lost process, routing each to
    # exactly one of three paths: complete from a durable result, re-attach a
    # live reconciler (external-executor jobs that may still be running --
    # hydrates ``_backtest_jobs`` for THAT job only, since the reconciler
    # needs a live in-memory row), or flip a genuinely-dead zombie to
    # ``interrupted``. Only the reattach path hydrates ``_backtest_jobs``; the
    # complete/flip paths never do, preserving the active-only in-memory
    # design.

    # Rehydrate ML training jobs from disk (ADR-014). Jobs still flagged
    # ``running`` whose subprocess PID is alive get reattached via a daemon
    # thread so log tailing and status finalisation resume without losing the
    # training run. Jobs whose PID is gone are reclassified as ``interrupted``.
    #
    # Job-store restore is a required startup dependency. We offload the
    # synchronous DynamoDB scan to a thread pool so the event loop is not
    # blocked, but timeout/setup failures must stop startup instead of leaving
    # Rivus running with an empty or stale job view.
    #
    # On GCP (RIVUS_CLOUD_BACKEND=gcp) there are no AWS credentials in Cloud
    # Run, so the DynamoDB scan raises NoCredentialsError immediately. Skip the
    # restore entirely — job state is always fresh on GCP deployments.
    _RESTORE_TIMEOUT_SECS = 10.0

    if _settings.is_gcp:
        logger.info("RIVUS_CLOUD_BACKEND=gcp — skipping DynamoDB job store restore at startup")
    else:
        try:
            _still_running = await asyncio.wait_for(
                asyncio.to_thread(
                    _get_job_store().restore_into_memory,
                    _ml_jobs,
                    include_logs=False,
                ),
                timeout=_RESTORE_TIMEOUT_SECS,
            )
            _release_restored_terminal_resource_jobs(_ml_jobs)
            for job_id, pid, phase in _still_running:
                threading.Thread(
                    target=_reattach_ml_worker,
                    args=(job_id, pid, phase),
                    daemon=True,
                    name=f"ml-reattach-{job_id}",
                ).start()
            # Reattach a compute-worker watcher to every non-terminal ML job the
            # restore hydrated. The in-process watcher dies with the previous
            # container (staging redeploys on every merge); without this, a job
            # that finishes on Batch post-restart never gets its terminal row and
            # permanently 409s the user's next launch. Local alive-PID jobs are
            # already owned by the reattach threads above, so skip them.
            try:
                _ml_watcher_worker_url = _get_compute_worker_url()
            except HTTPException as exc:
                logger.warning(
                    "ml_watcher_resume_no_worker_url",
                    extra={"detail": str(exc.detail)},
                )
            else:
                _resume_ml_job_watchers(
                    _ml_watcher_worker_url,
                    skip_job_ids=frozenset(job_id for job_id, _pid, _phase in _still_running),
                )
        except asyncio.TimeoutError:
            logger.error(
                "startup_restore_timeout: RivusJobStore restore did not finish; "
                "startup cannot continue with unknown job state",
                extra={"call": "restore_into_memory", "timeout_secs": _RESTORE_TIMEOUT_SECS},
            )
            raise
        except Exception:
            logger.exception("RivusJobStore restore failed during startup")
            raise

    # Initialise the chat session store and wire it to the session manager.
    # restore_index() scans existing sessions (no-op for now but reserved for
    # future in-memory indexing). This also sets session_manager.chat_store.
    try:
        await asyncio.wait_for(
            asyncio.to_thread(_get_chat_store().restore_index),
            timeout=_RESTORE_TIMEOUT_SECS,
        )
    except asyncio.TimeoutError:
        logger.warning(
            "startup_restore_timeout",
            extra={"call": "restore_index"},
        )
    except Exception as exc:  # pragma: no cover - defensive: never block startup
        logger.warning("Failed to restore chat sessions from disk: %s", exc)

    # Rehydrate the four typed job namespaces (autoresearch / tune / backfill /
    # engine) from DynamoDB. Each ``restore_*`` flips zombie (dead-pid running /
    # queued) entries to ``interrupted`` so /api/jobs never claims a dead worker
    # is alive. Backtest + ML jobs are hydrated separately (above / lazily).
    #
    # On GCP (RIVUS_CLOUD_BACKEND=gcp) no AWS credentials are available, so all
    # DynamoDB calls raise NoCredentialsError immediately. Skip the whole block.
    if _settings.is_gcp:
        logger.info(
            "RIVUS_CLOUD_BACKEND=gcp — skipping DynamoDB typed job store restores at startup"
        )
    else:
        try:
            await asyncio.wait_for(
                asyncio.to_thread(_get_job_store().restore_tune_jobs, _tune_jobs),
                timeout=_RESTORE_TIMEOUT_SECS,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "startup_restore_timeout",
                extra={"call": "restore_tune_jobs"},
            )
        except Exception as exc:  # pragma: no cover - defensive: never block startup
            logger.warning("Failed to restore tune jobs from job store: %s", exc)
        else:
            _release_restored_terminal_resource_jobs(_tune_jobs)
        try:
            await asyncio.wait_for(
                asyncio.to_thread(_get_job_store().restore_backfill_jobs, _backfill_jobs),
                timeout=_RESTORE_TIMEOUT_SECS,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "startup_restore_timeout",
                extra={"call": "restore_backfill_jobs"},
            )
        except Exception as exc:  # pragma: no cover - defensive: never block startup
            logger.warning("Failed to restore backfill jobs from job store: %s", exc)
        else:
            _release_restored_terminal_resource_jobs(_backfill_jobs)
        try:
            await asyncio.wait_for(
                asyncio.to_thread(
                    _get_job_store().restore_engine_jobs,
                    engine_registry.platform_mutable_registry(
                        reason=PlatformScopeReason.STARTUP_JOB_RESTORE
                    ),
                ),
                timeout=_RESTORE_TIMEOUT_SECS,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "startup_restore_timeout",
                extra={"call": "restore_engine_jobs"},
            )
        except Exception as exc:  # pragma: no cover - defensive: never block startup
            logger.warning("Failed to restore engine jobs from job store: %s", exc)
        else:
            _release_restored_terminal_resource_jobs(
                engine_registry.engines_platform_scope(
                    reason=PlatformScopeReason.STARTUP_JOB_RESTORE
                )
            )
            _normalize_restored_engines()

        # Auto-restart engines the operator still wants hosted
        # (``desired_state=running``), paper and live alike. Repeated failures
        # are rate-limited by durable per-engine takeover backoff.
        try:
            await asyncio.wait_for(
                asyncio.to_thread(_auto_restart_interrupted_engines),
                timeout=_RESTORE_TIMEOUT_SECS,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "startup_restore_timeout",
                extra={"call": "_auto_restart_interrupted_engines"},
            )
        except (
            OSError,
            RuntimeError,
            ValueError,
        ) as exc:  # pragma: no cover - defensive: never block startup
            logger.warning("Engine auto-restart failed at startup: %s", exc)

        # AGT-013: mirror persisted autoresearch campaigns back into
        # ``_autoresearch_jobs`` (flipping zombies) so the Mining UI sees
        # interrupted campaigns and the resume endpoint has the session_dir it needs.
        try:
            await asyncio.wait_for(
                asyncio.to_thread(_restore_autoresearch_jobs_from_disk),
                timeout=_RESTORE_TIMEOUT_SECS,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "startup_restore_timeout",
                extra={"call": "_restore_autoresearch_jobs_from_disk"},
            )
        except Exception as exc:  # pragma: no cover - defensive: never block startup
            logger.warning("Failed to restore autoresearch jobs from job store: %s", exc)
        else:
            _release_restored_terminal_resource_jobs(_autoresearch_jobs)

        # Proactively reconcile backtest jobs left running/queued by a lost
        # process (see the design comment above). Uses status-filtered GSI-B
        # queries only (never the unbounded full-history scan) and applies
        # exactly one of three healing paths per job: complete from a durable
        # result, re-attach a live reconciler (external executor mode,
        # hydrating ``_backtest_jobs`` for that job only), or flip a
        # genuinely-dead zombie to ``interrupted``. The compute worker URL is
        # re-derivable from COMPUTE_WORKER_URL; when it is unset there is no
        # worker to poll, so the sweep still runs (local-mode/dead-external
        # jobs still heal via paths 1/3) but external+alive jobs with no
        # durable result are left untouched and logged per-job (the lazy read
        # path remains the eventual safety net).
        try:
            _bt_worker_url = _get_compute_worker_url()
        except HTTPException as exc:
            _bt_worker_url = None
            logger.warning(
                "backtest_startup_recovery_no_worker_url",
                extra={"detail": str(exc.detail)},
            )
        try:
            # Caveat: wait_for cancels the *await*, not the underlying thread —
            # a timed-out sweep keeps running in the background to completion.
            # Accepted: enumeration is uniformly two status-filtered GSI-B
            # queries (queued#/running#), bounded by the live non-terminal
            # backlog rather than total job history, so an overrun is
            # short-lived and the healing it performs is still valid.
            await asyncio.wait_for(
                asyncio.to_thread(_reconcile_backtest_jobs_at_startup, _bt_worker_url),
                timeout=_RESTORE_TIMEOUT_SECS,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "startup_restore_timeout",
                extra={"call": "_reconcile_backtest_jobs_at_startup"},
            )
        except Exception as exc:  # pragma: no cover - defensive: never block startup
            logger.warning("Failed to reconcile backtest jobs at startup: %s", exc)

        try:
            await asyncio.wait_for(
                asyncio.to_thread(_recover_backtest_batches_at_startup, _bt_worker_url),
                timeout=_RESTORE_TIMEOUT_SECS,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "startup_restore_timeout",
                extra={"call": "_recover_backtest_batches_at_startup"},
            )
        except Exception as exc:  # pragma: no cover - defensive startup isolation
            logger.warning("Failed to recover stateful backtest batches: %s", exc)

        try:
            await asyncio.wait_for(
                asyncio.to_thread(_get_job_store().restore_label_jobs, _ml_jobs),
                timeout=_RESTORE_TIMEOUT_SECS,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "startup_restore_timeout",
                extra={"call": "restore_label_jobs"},
            )
        except Exception as exc:  # pragma: no cover - defensive: never block startup
            logger.warning("Failed to restore label jobs from job store: %s", exc)
        else:
            _release_restored_terminal_resource_jobs(_ml_jobs)

    _cleanup_task = asyncio.create_task(_cleanup_loop())
    _metrics_task = asyncio.create_task(_metrics_publish_loop())
    _batch_poll_task = asyncio.create_task(
        _poll_batch_autoresearch_events(), name="batch-autoresearch-poll"
    )
    from rivus.routes import research as _research_routes  # noqa: PLC0415

    _campaign_child_compute_reconcile_task = asyncio.create_task(
        _research_routes.campaign_child_compute_reconcile_loop(),
        name="campaign-child-compute-reconcile",
    )
    # Zombie job detection is now lazy: /api/jobs flips any running job with a
    # dead pid to ``interrupted`` on read (see _maybe_flip_zombie), so there is
    # no background sweeper task to spawn here.
    logger.info(
        "Metrics publish loop started (interval=%ds)",
        METRICS_PUBLISH_INTERVAL_SECONDS,
    )
    from rivus.paper_trading.scanner import run_forever as _run_paper_scanner

    _paper_scanner_task = asyncio.create_task(_run_paper_scanner(), name="paper-scanner")

    # Scheduled jobs — start the asyncio tick loop.
    global _rivus_scheduler
    _repo_root = str(Path(__file__).resolve().parent.parent)
    _rivus_scheduler = RivusScheduler(
        store=_get_scheduled_job_store(),
        agent_url=_get_agent_worker_url(),
        repo_root=_repo_root,
    )
    _rivus_scheduler._task = asyncio.create_task(
        _rivus_scheduler.start(), name="scheduled-jobs-scheduler"
    )
    logger.info("scheduled_jobs_scheduler_started")

    # Equity daily-history re-sync — periodic adjustment-basis staleness backstop.
    # No-op unless RIVUS_EQUITY_RESYNC_ENABLED is set; a registration error is
    # logged loudly but must not take down server startup.
    try:
        from rivus.equity_resync import register_equity_resync  # noqa: PLC0415
        from rivus.scheduler import compute_next_run as _resync_compute_next_run  # noqa: PLC0415

        _resync_job_id = await asyncio.to_thread(
            register_equity_resync,
            _get_scheduled_job_store(),
            get_by_id=_user_registry.get_by_id,
            compute_next_run=_resync_compute_next_run,
            now=datetime.datetime.now(datetime.timezone.utc),
        )
        if _resync_job_id is not None:
            logger.info("equity_resync_registration_done", extra={"job_id": _resync_job_id})
    except Exception as _resync_exc:
        logger.error("equity_resync_registration_failed", extra={"error": str(_resync_exc)})

    # Worldview OOS bar backfill — periodic cold-store gap-fill for actively
    # researched worldviews. No-op unless RIVUS_WORLDVIEW_BAR_BACKFILL_ENABLED is
    # set; a registration error is logged loudly but must not take down server
    # startup.
    try:
        from rivus.scheduler import compute_next_run as _backfill_compute_next_run  # noqa: PLC0415
        from rivus.worldview_bar_backfill import register_worldview_bar_backfill  # noqa: PLC0415

        _backfill_job_id = await asyncio.to_thread(
            register_worldview_bar_backfill,
            _get_scheduled_job_store(),
            get_by_id=_user_registry.get_by_id,
            compute_next_run=_backfill_compute_next_run,
            now=datetime.datetime.now(datetime.timezone.utc),
        )
        if _backfill_job_id is not None:
            logger.info(
                "worldview_bar_backfill_registration_done", extra={"job_id": _backfill_job_id}
            )
    except Exception as _backfill_exc:
        logger.error(
            "worldview_bar_backfill_registration_failed", extra={"error": str(_backfill_exc)}
        )

    # Field ingestion (DAILY) — periodic incremental vendor sync, submitted to
    # Batch/worker dispatch (not run in-process). No-op unless
    # RIVUS_FIELD_INGESTION_ENABLED is set; a registration error is logged
    # loudly but must not take down server startup.
    try:
        from rivus.field_ingestion_schedule import register_field_ingestion  # noqa: PLC0415
        from rivus.scheduler import compute_next_run as _fi_compute_next_run  # noqa: PLC0415

        _field_ingestion_job_id = await asyncio.to_thread(
            register_field_ingestion,
            _get_scheduled_job_store(),
            get_by_id=_user_registry.get_by_id,
            compute_next_run=_fi_compute_next_run,
            now=datetime.datetime.now(datetime.timezone.utc),
        )
        if _field_ingestion_job_id is not None:
            logger.info(
                "field_ingestion_schedule_registration_done",
                extra={"job_id": _field_ingestion_job_id},
            )
    except Exception as _field_ingestion_exc:
        logger.error(
            "field_ingestion_schedule_registration_failed",
            extra={"error": str(_field_ingestion_exc)},
        )

    # Worldview field reconciler — periodic additive-only data_fields sync
    # against observed catalog coverage, run in-process (no Batch/network
    # work). No-op unless RIVUS_FIELD_RECONCILE_ENABLED is set; a registration
    # error is logged loudly but must not take down server startup.
    try:
        from rivus.scheduler import compute_next_run as _fr_compute_next_run  # noqa: PLC0415
        from rivus.worldview_field_reconciler import register_field_reconciler  # noqa: PLC0415

        _field_reconciler_job_id = await asyncio.to_thread(
            register_field_reconciler,
            _get_scheduled_job_store(),
            get_by_id=_user_registry.get_by_id,
            compute_next_run=_fr_compute_next_run,
            now=datetime.datetime.now(datetime.timezone.utc),
        )
        if _field_reconciler_job_id is not None:
            logger.info(
                "field_reconciler_registration_done",
                extra={"job_id": _field_reconciler_job_id},
            )
    except Exception as _field_reconciler_exc:
        logger.error(
            "field_reconciler_registration_failed",
            extra={"error": str(_field_reconciler_exc)},
        )

    # OKX credential health check — daily periodic task.
    # Runs only when DynamoDB is configured (credentials exist in DynamoDB).
    if RIVUS_DYNAMO_TABLE:
        asyncio.create_task(_okx_credential_health_check_loop(), name="okx-credential-health-check")
        logger.info("okx_credential_health_check_task_started")

    # Preflight — initialise schema and seed built-in evaluator specs.
    # Runs only when POSTGRES_DSN is configured; server continues without Preflight
    # if Postgres is unreachable (degraded but not crashed).
    _postgres_dsn = os.environ.get(POSTGRES_DSN_ENV)
    if _postgres_dsn:

        def _init_preflight_sync() -> None:
            from rivus.preflight import db as preflight_db  # noqa: PLC0415
            from rivus.preflight.registry import seed_builtin_specs  # noqa: PLC0415
            from rivus.preflight.workspace_kernel import reclaim_expired_workspaces  # noqa: PLC0415

            preflight_db.ensure_schema(_postgres_dsn)
            seed_builtin_specs(preflight_db, _postgres_dsn)
            # Workspace kernel startup sweep: reclaim expired workspace leases.
            # Wired here (not a new daemon) per spec — runs once at startup to
            # mark any leases that expired during downtime as reclaimed.
            reclaimed = reclaim_expired_workspaces(preflight_db, dsn=_postgres_dsn)
            if reclaimed:
                logger.info(
                    "workspace_kernel_startup_reclaim",
                    extra={"count": len(reclaimed), "workspace_ids": reclaimed},
                )

        try:
            await asyncio.wait_for(asyncio.to_thread(_init_preflight_sync), timeout=5.0)
            logger.info("preflight_initialized")
        except asyncio.TimeoutError:
            logger.warning("preflight_schema_init_timeout", extra={"timeout_seconds": 5})
        except Exception as _preflight_exc:
            logger.warning(
                "preflight_schema_init_failed",
                extra={"error": str(_preflight_exc)},
            )

    _rivus_mcp_lifespan_cm = None
    _rivus_mcp_asgi_app = getattr(app.state, "rivus_mcp_asgi_app", None)
    if _rivus_mcp_asgi_app is not None:
        _rivus_mcp_lifespan_cm = _rivus_mcp_asgi_app.router.lifespan_context(_rivus_mcp_asgi_app)
        await _rivus_mcp_lifespan_cm.__aenter__()
        logger.info("rivus_mcp_streamable_http_started", extra={"path": "/mcp/"})

    try:
        yield
    finally:
        logger.warning(
            "rivus_lifespan_shutdown_begin",
            extra={
                "pid": os.getpid(),
                "ppid": os.getppid(),
                "parent_pid": parent_pid,
                "launch_id": launch_id,
            },
        )
        record_lifecycle_event("lifespan_shutdown_begin", "app_shutdown")
        # Shutdown scheduler
        if _rivus_scheduler is not None:
            await _rivus_scheduler.stop()

        if _metrics_task is not None:
            _metrics_task.cancel()
            _metrics_task = None
        if _batch_poll_task is not None:
            _batch_poll_task.cancel()
            try:
                await _batch_poll_task
            except asyncio.CancelledError:
                pass
            _batch_poll_task = None
        if _campaign_child_compute_reconcile_task is not None:
            _campaign_child_compute_reconcile_task.cancel()
            try:
                await _campaign_child_compute_reconcile_task
            except asyncio.CancelledError:
                pass
            _campaign_child_compute_reconcile_task = None
        if _paper_scanner_task is not None:
            _paper_scanner_task.cancel()
            try:
                await _paper_scanner_task
            except asyncio.CancelledError:
                pass
        if _rivus_mcp_lifespan_cm is not None:
            await _rivus_mcp_lifespan_cm.__aexit__(None, None, None)
        _cleanup_task.cancel()
        _cleanup_task = None

        logger.warning(
            "rivus_lifespan_shutdown_complete",
            extra={"pid": os.getpid(), "launch_id": launch_id},
        )
        record_lifecycle_event("lifespan_shutdown_complete", "app_shutdown")


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------

# Interactive API docs are exposed only on a developer's local machine. An
# unset RIVUS_ENV resolves to non-local (see rivus.config.get_rivus_env), so a
# misconfigured prod/staging server never exposes /docs or /openapi.json.
_docs_enabled = is_local_env()
app = FastAPI(
    title="Rivus Proxy Server",
    lifespan=_lifespan,
    docs_url="/docs" if _docs_enabled else None,
    redoc_url="/redoc" if _docs_enabled else None,
    openapi_url="/openapi.json" if _docs_enabled else None,
)

# Wire slowapi rate limiter into the FastAPI app.
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)


# Global exception handler: surface unhandled route exceptions in the
# rivus.server log (otherwise uvicorn swallows them into uvicorn.error,
# making dashboard crashes invisible). ``logger.exception`` prints the
# full stack automatically — do NOT wrap the call in try/except.
@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled exception on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"error": "internal_server_error", "detail": str(exc)},
    )


_LOCALHOST_CORS_ORIGINS: Final[tuple[str, ...]] = (
    "http://localhost:5173",
    "http://localhost:3000",
    "http://localhost:8000",
)


def _resolve_cors_origins() -> list[str]:
    """Return the exact CORS allow-origins for this deployment.

    Origins come from ``RIVUS_CORS_ORIGINS`` (comma-separated exact origins).
    When the var is unset the localhost dev defaults apply ONLY in
    local/validate mode; a production-like deployment with no configured
    origins gets an empty allow-list (no cross-origin browser access) rather
    than silently trusting localhost.

    The wildcard ``*`` is rejected: CORS is configured with
    ``allow_credentials=True``, and browsers forbid the wildcard-plus-credentials
    combination — accepting it here would be an insecure, silently-broken
    default. Fail loud at startup instead.
    """
    raw = os.environ.get("RIVUS_CORS_ORIGINS", "").strip()
    if not raw:
        if is_dev_or_validate_env():
            return list(_LOCALHOST_CORS_ORIGINS)
        return []
    origins = [origin.strip() for origin in raw.split(",") if origin.strip()]
    if any(origin == "*" for origin in origins):
        raise RuntimeError(
            "RIVUS_CORS_ORIGINS must not contain '*': CORS runs with "
            "allow_credentials=True, and the wildcard-plus-credentials "
            "combination is rejected by browsers. List exact origins instead."
        )
    return origins


app.add_middleware(
    CORSMiddleware,
    allow_origins=_resolve_cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# Registered after CORSMiddleware so this layer sits outside Starlette CORS
# (last add_middleware is outermost among add_middleware calls) but still
# inside the later @app.middleware("http") stack — including ADR-066
# edge-verify, which must remain the documented outermost middleware.
app.add_middleware(McpCorsMiddleware)


@app.middleware("http")
async def _local_backtest_loopback_identity_middleware(request: Request, call_next):
    """Enforce the preauthenticated single-user local-backtest boundary."""
    peer_host = request.client.host if request.client is not None else None
    local_user_id = loopback_local_backtest_user(peer_host)
    if local_user_id is not None:
        request.state.local_backtest_user_id = local_user_id
    return await call_next(request)


@app.middleware("http")
async def _bearer_user_jwt_alias_middleware(request: Request, call_next):
    """Accept a Rivus user JWT presented as ``Authorization: Bearer`` on REST.

    REST ownership guards resolve the caller through ``X-Rivus-Token`` (see
    ``_resolve_caller_user_id`` / ``_require_caller_user_id`` / ``_require_auth``,
    all of which call ``extract_rivus_user``). A caller holding a Rivus user JWT
    may instead present it as ``Authorization: Bearer <jwt>``. When no
    ``X-Rivus-Token`` header is present and the Bearer value validates as a
    signature-valid user JWT (``extract_rivus_user`` returns a subject), promote
    it into the request as ``X-Rivus-Token`` so every downstream resolver sees it
    uniformly.

    A chat-session HMAC on ``Authorization: Bearer`` is NOT a JWT, so
    ``extract_rivus_user`` returns None and the header is left untouched — the
    deliberately-removed session-token-on-REST behavior stays removed and no
    ambiguous dual meaning is introduced (see ``_require_auth``). ``X-Rivus-Token``
    wins when both headers are present because promotion only happens when it is
    absent.
    """
    if request.headers.get(RIVUS_USER_TOKEN_HEADER) is None:
        authorization = request.headers.get("authorization")
        if authorization is not None and authorization.startswith("Bearer "):
            bearer_value = authorization[len("Bearer ") :]
            if _auth.extract_rivus_user(bearer_value) is not None:
                request.scope["headers"] = [
                    *request.scope["headers"],
                    (
                        RIVUS_USER_TOKEN_HEADER.lower().encode("latin-1"),
                        bearer_value.encode("latin-1"),
                    ),
                ]
    return await call_next(request)


# ---------------------------------------------------------------------------
# Prometheus middleware + /metrics endpoint
# ---------------------------------------------------------------------------
# Use the route template (e.g. "/api/backtests/{job_id}") as the label
# instead of the raw path so we don't explode label cardinality with every
# UUID the UI generates. When the request doesn't match a route
# (404 / OPTIONS preflight / static), we fall back to the literal path.


def _prom_path_label(request: Request) -> str:
    route = request.scope.get("route")
    path = getattr(route, "path", None)
    if path:
        return path
    if request.url.path.startswith("/api/"):
        return "/api/{unmatched}"
    return request.url.path


# GET endpoints polled at high frequency whose 2xx responses clutter the log.
# Downgraded to DEBUG in the prometheus middleware and filtered from uvicorn.access.
_QUIET_POLL_PATHS = frozenset(
    {
        "/api/health",
        "/api/ml/jobs",
        "/api/live/strategies",
        "/api/portfolio/context",
        "/api/backtests",
        "/api/research/campaigns",
    }
)

_SLOW_REQUEST_LOG_SECONDS = float(os.environ.get("RIVUS_SLOW_REQUEST_LOG_SECONDS", "5.0"))


class _QuietAccessFilter(logging.Filter):
    """Suppress uvicorn.access log lines for high-frequency poll paths with 2xx status."""

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        if '" 2' not in msg:
            return True
        return not any(f'"GET {p} ' in msg for p in _QUIET_POLL_PATHS)


@app.middleware("http")
async def _prometheus_middleware(request: Request, call_next):
    t0 = time.perf_counter()
    _HTTP_REQUESTS_IN_FLIGHT.inc()
    status_code = "500"
    try:
        response = await call_next(request)
        status_code = str(response.status_code)
        return response
    finally:
        elapsed = time.perf_counter() - t0
        _HTTP_REQUESTS_IN_FLIGHT.dec()
        labels = (request.method, _prom_path_label(request), status_code)
        _HTTP_REQUEST_LATENCY.labels(*labels).observe(elapsed)
        _HTTP_REQUESTS_TOTAL.labels(*labels).inc()
        # Prometheus uses labels[1] (route template, e.g. /api/alphas/{slug}) for low cardinality.
        # Log line uses request.url.path (resolved, e.g. /api/alphas/btc-usd) for debuggability.
        # Both strip query strings — Starlette's url.path excludes them.
        # Level-aware so 5xx crashes surface in default-level logs instead of being buried at DEBUG.
        try:
            _status_int = int(status_code)
        except (TypeError, ValueError):
            _status_int = 0
        if _status_int >= 500:
            _log_fn = logger.error
        elif _status_int >= 400:
            _log_fn = logger.warning
        elif request.method == "GET" and request.url.path in _QUIET_POLL_PATHS:
            _log_fn = logger.debug
        else:
            _log_fn = logger.info
        if elapsed >= _SLOW_REQUEST_LOG_SECONDS and _status_int < 500:
            _log_fn = logger.warning
        _log_fn(
            "%s %s → %s  %.0fms",
            request.method,
            request.url.path,
            status_code,
            elapsed * 1000,
            extra={
                "method": request.method,
                "path": request.url.path,
                "path_template": labels[1],
                "status": status_code,
                "duration_ms": round(elapsed * 1000, 3),
                "slow_request": elapsed >= _SLOW_REQUEST_LOG_SECONDS,
                "slow_threshold_seconds": _SLOW_REQUEST_LOG_SECONDS,
            },
        )


@app.middleware("http")
async def _edge_origin_verify_middleware(request: Request, call_next):
    """Hard-reject direct-origin requests that didn't transit the Worker (ADR-066).

    Bypass order (all explicit, all covered by tests):
    1. Exempt health/scrape paths always pass (ECS probes hit these directly,
       with no Cloudflare header).
    2. When RIVUS_EDGE_ORIGIN_SECRET is unset, enforcement is a documented
       pass-through (local dev / in-process tests / non-hosted deploys) — the
       ONE explicit fail-open path this middleware implements.
    3. A valid X-Rivus-Edge-Auth header (Worker-injected, constant-time
       compared) passes.
    4. A valid ``X-Rivus-Token: internal:<...>`` (service-to-service /
       same-process loopback calls) passes, reusing the single-sourced
       ``_is_valid_internal_service_token``.
    5. Otherwise: 403, with a structured log line (no secret values logged).
    """
    path = request.url.path
    if path in EDGE_EXEMPT_PATHS:
        return await call_next(request)
    if not edge_secret_configured():
        return await call_next(request)
    if is_edge_verified(request.headers.get(EDGE_ORIGIN_AUTH_HEADER)):
        return await call_next(request)
    if _is_valid_internal_service_token(request.headers.get(RIVUS_USER_TOKEN_HEADER)):
        return await call_next(request)
    logger.warning(
        "edge_origin_verify_rejected",
        extra={"path": path, "method": request.method},
    )
    return JSONResponse(
        status_code=403,
        content={"error": "forbidden", "detail": "origin verification failed"},
    )


@app.get("/metrics")
async def get_metrics():
    """Expose Prometheus metrics in text exposition format.

    Refreshes the trading / system gauges from the latest engine-registry
    snapshot before serialising. ``refresh_prometheus_gauges`` reads psutil
    (host CPU + memory) which is a blocking syscall, so we offload it to a
    worker thread to keep the asyncio loop responsive — matches the pattern
    used by every other psutil call in this module (see
    ``PortfolioFetcher._fetcher.fetch_portfolio`` etc.).
    """
    await asyncio.to_thread(
        refresh_prometheus_gauges,
        engine_registry.engines_platform_scope(reason=PlatformScopeReason.PROMETHEUS_GAUGE_REFRESH),
    )
    payload = generate_latest(_METRICS_REGISTRY)
    return Response(content=payload, media_type=CONTENT_TYPE_LATEST)


@app.get("/livez")
async def get_livez():
    """Liveness probe: is the process up and the event loop responsive?

    Deliberately does no work — no auth, no psutil, no engine access — so a
    K8s liveness probe never restarts the pod for a reason other than "the
    process is wedged". Readiness/health concerns (dependencies, metrics)
    belong on /metrics and /api/health, not here: a liveness probe that runs
    application logic couples restart decisions to that logic's correctness.
    """
    return {"status": "ok"}


@app.get("/api/version")
async def get_version():
    """Release metadata for staging/prod smoke checks.

    The values are non-sensitive image/release identifiers injected by the
    deployment controller. They let operators confirm that frontend, backend,
    and agent worker artifacts were promoted as one unit.
    """
    return {
        "release_id": os.environ.get("RIVUS_RELEASE_ID"),
        "git_sha": os.environ.get("RIVUS_GIT_SHA"),
        "backend_image": os.environ.get("RIVUS_BACKEND_IMAGE"),
        "agent_worker_image": os.environ.get("RIVUS_AGENT_WORKER_IMAGE"),
        "compute_worker_image": os.environ.get("RIVUS_COMPUTE_WORKER_IMAGE"),
        "ui_image": os.environ.get("RIVUS_UI_IMAGE"),
    }


# ---------------------------------------------------------------------------
# /api/health + /api/metrics/trading helpers
# ---------------------------------------------------------------------------
#
# The two JSON endpoints below share their derivation helpers. We compute
# the trading snapshot, system metrics, uptime, and HTTP-derived error rate
# in plain sync functions so they can be reused from background jobs
# (alerting, reports) without spinning up an event loop, and so the
# `await asyncio.to_thread(...)` wrappers in the handlers can move all the
# blocking psutil + Prometheus reads off the event loop.


def _compute_http_error_rate() -> float | None:
    """Derive 5xx error rate from the ``http_requests_total`` Counter.

    Returns ``None`` when no requests have been observed yet so the alert
    machinery can skip the metric rather than treat 0/0 as "perfect".
    """
    total = 0.0
    errors = 0.0
    for sample in _HTTP_REQUESTS_TOTAL.collect():
        for s in sample.samples:
            if not s.name.endswith("_total"):
                continue
            count = float(s.value)
            total += count
            status = s.labels.get("status", "")
            # 5xx => server-side error. 4xx is client error and intentionally
            # excluded from the alerting envelope (auth failures, 404s, etc.).
            if status.startswith("5"):
                errors += count
    if total <= 0.0:
        return None
    return errors / total


def _probe_engines() -> dict[str, Any]:
    """Lightweight check that the paper-engine registry is reachable."""
    return {"status": "ok", "engine_count": engine_registry.engine_count()}


def _probe_rivus_server() -> dict[str, Any]:
    """Self-probe: server can serve a request, hence dependency is healthy."""
    return {"status": "ok"}


def _build_health_snapshot() -> dict[str, Any]:
    """Compose the ``/api/health`` payload.

    Aggregates uptime, system metrics, dependency probes, and the alert
    list derived from the freshly-refreshed gauges. Designed to be called
    via ``await asyncio.to_thread(...)`` because ``refresh_prometheus_gauges``
    blocks on psutil.
    """
    flat_metrics = refresh_prometheus_gauges(
        engine_registry.engines_platform_scope(reason=PlatformScopeReason.OPERATOR_HEALTH_PROBE)
    )
    system = {
        "cpu_percent": flat_metrics["cpu_percent"],
        "memory_percent": flat_metrics["memory_percent"],
        "memory_rss_bytes": flat_metrics["memory_rss_bytes"],
        "process_cpu_percent": flat_metrics["process_cpu_percent"],
        "process_thread_count": flat_metrics["process_thread_count"],
        "process_open_fds": flat_metrics["process_open_fds"],
    }
    uptime = service_uptime_seconds()

    # Enrich the flat metric dict with HTTP-derived error rate so the alert
    # machinery picks it up under the same evaluation pass. Latency quantiles
    # stay in Prometheus/Grafana via histogram_quantile instead of the Rivus
    # operator JSON surface.
    error_rate = _compute_http_error_rate()
    if error_rate is not None:
        flat_metrics["error_rate"] = error_rate

    thresholds = getattr(app.state, "thresholds", None) or load_thresholds()
    alerts = check_violations(flat_metrics, thresholds)

    # Derive overall status: critical alerts -> "degraded" (we don't surface
    # "down" from this in-process probe because the server is by definition
    # responding); none/warning -> "ok".
    has_critical = any(a["severity"] == "critical" for a in alerts)
    status = "degraded" if has_critical else "ok"

    return {
        "status": status,
        "uptime_seconds": uptime,
        "system": system,
        "dependencies": {
            "rivus_server": _probe_rivus_server(),
            "paper_engines": _probe_engines(),
        },
        "alerts": alerts,
        "error_rate": error_rate,
    }


def _build_trading_metrics_payload() -> dict[str, Any]:
    """Compose the ``/api/metrics/trading`` payload.

    Same refresh-then-evaluate flow as ``_build_health_snapshot`` but
    surfaces the trading snapshot fields at the top level (so the
    dashboard widget can consume them without nesting).
    """
    flat_metrics = refresh_prometheus_gauges(
        engine_registry.engines_platform_scope(reason=PlatformScopeReason.PROMETHEUS_GAUGE_REFRESH)
    )
    snapshot = collect_trading_metrics(
        engine_registry.engines_platform_scope(reason=PlatformScopeReason.TRADING_METRICS_SNAPSHOT)
    )

    error_rate = _compute_http_error_rate()
    if error_rate is not None:
        flat_metrics["error_rate"] = error_rate

    thresholds = getattr(app.state, "thresholds", None) or load_thresholds()
    alerts = check_violations(flat_metrics, thresholds)

    payload: dict[str, Any] = snapshot.to_dict()
    payload["alerts"] = alerts
    payload["error_rate"] = error_rate
    return payload


@app.get("/api/health")
async def get_health(_admin_user_id: str = Depends(_admin_caller_user_id_dep)):
    """Service health snapshot: uptime, dependencies, system, alerts.

    ADMIN-ONLY (ADR-161). This reports whole-platform state — the total engine
    count across every tenant, plus dependency and system health — so "any
    authenticated tenant" was the wrong bar: it let one customer read a
    cross-tenant aggregate. Nothing outside an operator's hands consumes it:
    every load balancer and tunnel health check resolves to ``/livez``, and no
    MOUNTED UI component fetches it (``ObserveView.jsx`` does, but ``App.jsx``
    never imports it). Prometheus consumers hit ``/metrics``, which stays
    unauthenticated and aggregate-numeric per ADR-066 -- a deliberate,
    documented trade-off (``EDGE_EXEMPT_PATHS``), not an oversight this route's
    narrowing was meant to close.
    """
    return await asyncio.to_thread(_build_health_snapshot)


@app.get("/api/metrics/trading")
async def get_trading_metrics(_admin_user_id: str = Depends(_admin_caller_user_id_dep)):
    """Platform-wide trading metrics + alerts, for operators.

    ADMIN-ONLY (ADR-161), same reasoning as ``/api/health``: the payload is
    ``collect_trading_metrics`` over every tenant's engines — cross-tenant total
    equity, total P&L, trade count, win rate and drawdown. A tenant wanting its
    own equivalents reads ``/api/dashboard/snapshot`` or
    ``/api/portfolio/context``, both strictly owner-scoped.
    """
    return await asyncio.to_thread(_build_trading_metrics_payload)


# ---------------------------------------------------------------------------
# REST endpoints
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# New auth endpoints: register, forgot-password, reset-password, change-password
# ---------------------------------------------------------------------------


async def _check_turnstile(token: Optional[str]) -> None:
    """Raise HTTP 403 if Turnstile is configured and the token fails verification.

    No-op when CLOUDFLARE_TURNSTILE_SECRET_KEY is unset (graceful local-dev degradation).
    Offloads the synchronous httpx call to a thread pool so it doesn't block the event loop.
    """
    if not os.environ.get("CLOUDFLARE_TURNSTILE_SECRET_KEY"):
        return
    if not token:
        raise HTTPException(status_code=403, detail="Bot check failed")
    ok = await asyncio.to_thread(verify_turnstile, token)
    if not ok:
        raise HTTPException(status_code=403, detail="Bot check failed")


# ---------------------------------------------------------------------------
# Claude auth endpoints — check local Claude CLI auth state
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# WebSocket endpoint
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Billing endpoints
# ---------------------------------------------------------------------------


def _summary_to_dict(s: UsageSummary) -> dict:
    return {
        "total_input_tokens": s.total_input_tokens,
        "total_output_tokens": s.total_output_tokens,
        "total_cache_read_tokens": s.total_cache_read_tokens,
        "total_cache_creation_tokens": s.total_cache_creation_tokens,
        "total_cost_usd": float(round(s.total_cost_usd, 6)),
        "num_requests": s.num_requests,
        "models_used": s.models_used,
    }


# ---------------------------------------------------------------------------
# MCP tool discovery
# ---------------------------------------------------------------------------

# Static page-to-tool mapping so the UI can surface relevant actions per page.
# Each entry: (tool_name, description, page_key, suggested_prompt)
_MCP_TOOL_CATALOG: list[dict] = [
    {
        "name": "start_autoresearch",
        "description": "Start alpha mining on the Rivus cloud agent worker. Dispatches worker-driven mining for the selected worldview.",
        "page": "alpha",
        "prompt": (
            "Open a cloud alpha research campaign for momentum strategies on BTC-USDT. "
            "Use runner=cloud_agent_worker, max_loops=5, and monitor the campaign progress."
        ),
    },
    {
        "name": "start_research_campaign",
        "description": "Create a research campaign configuration stub for a strategy-family backtest campaign (not alpha mining).",
        "page": "alpha",
        "prompt": "Create a research campaign config for rsi_momentum on BTC-USDT with 10 iterations",
    },
    {
        "name": "submit_alpha",
        "description": "Submit one locally researched alpha candidate with source code for Rivus evaluation.",
        "page": "alpha",
        "prompt": "Submit this local alpha candidate with its strategy class code and evaluate it",
    },
    {
        "name": "get_research_results",
        "description": "Get results for a running or completed research campaign.",
        "page": "alpha",
        "prompt": "Get research results for campaign ",
    },
    {
        "name": "worldview",
        "description": "Create, inspect, update, or list worldview definitions through the MCP contract.",
        "page": "worldviews",
        "prompt": "Inspect the active worldview and explain its universe, horizon, and acceptance gates",
    },
    {
        "name": "instrument_catalog",
        "description": "Inspect available instruments and catalog metadata before editing a worldview.",
        "page": "worldviews",
        "prompt": "Show instrument catalog entries that fit the active worldview",
    },
    {
        "name": "get_ml_training_setup",
        "description": "Check worldview-scoped bar-cache coverage and get a suggested ML training config. Always run this before starting training.",
        "page": "ml",
        "prompt": "Check ML training setup for the active worldview and suggest training parameters",
    },
    {
        "name": "start_ml_research_campaign",
        "description": "Start an agent-driven ML research campaign that iterates experiments before promoting any full training run.",
        "page": "ml",
        "prompt": "Start an ML research campaign for the active worldview",
    },
    {
        "name": "start_ml_training",
        "description": "Enqueue a direct one-off ML training job from an exact validated config. Prefer start_ml_research_campaign for ordinary Chat launch requests.",
        "page": "ml",
        "prompt": "Start a direct full-training job from this exact validated ML config",
    },
]

_CHAT_CAMPAIGN_ID_RE: Final[re.Pattern[str]] = re.compile(r"\bRC-[A-Za-z0-9][A-Za-z0-9_.@-]{0,126}")
_CHAT_DUPLICATE_TEXT_MIN_CHARS: Final[int] = 24
_CHAT_CHUNK_TYPE_ASSISTANT: Final[str] = "assistant"
_CHAT_CHUNK_TYPE_USER: Final[str] = "user"
_CHAT_CHUNK_TYPE_RESULT: Final[str] = "result"


def _chat_campaign_ids_from_text(text: str) -> list[str]:
    """Return distinct autoresearch campaign ids mentioned in assistant text."""
    seen: set[str] = set()
    ids: list[str] = []
    for match in _CHAT_CAMPAIGN_ID_RE.finditer(text):
        campaign_id = match.group(0).rstrip(".,;:!?)]}")
        if campaign_id and campaign_id not in seen:
            seen.add(campaign_id)
            ids.append(campaign_id)
    return ids


def _chat_is_duplicate_assistant_text(text: str, previous_text: str | None) -> bool:
    """Return True for duplicate assistant fragments repeated by agent transports."""
    if previous_text is None:
        return False
    normalized = text.strip()
    if len(normalized) < _CHAT_DUPLICATE_TEXT_MIN_CHARS:
        return False
    return normalized == previous_text.strip()


def _chat_mining_card_status(raw_status: Any) -> str:
    status = str(raw_status or "").strip().lower()
    if status in {"complete", "completed", "done", "success", "succeeded"}:
        return JobStatus.COMPLETED
    if status in {"failed", "error", "errored"}:
        return JobStatus.FAILED
    if status in {"interrupted", "stopped", "cancelled", "canceled"}:
        return JobStatus.INTERRUPTED
    # Daily-quota suspension is intentional idle state, not RUNNING — render it
    # distinctly so the mining card does not imply the loop is live
    # (RV-campaign-quota-suspend-resume-b7e2).
    if status == JobStatus.SUSPENDED.value:
        return JobStatus.SUSPENDED
    return JobStatus.RUNNING


def _chat_mining_card_int(raw_value: Any) -> int:
    try:
        return int(raw_value or 0)
    except (TypeError, ValueError):
        return 0


def _chat_mining_card_progress(meta: dict[str, Any], status: str) -> float:
    max_loops = _chat_mining_card_int(meta.get("max_loops") or meta.get("target_loops"))
    completed = _chat_mining_card_int(
        meta.get("completed_loops")
        or meta.get("loops_completed")
        or meta.get("current_loop")
        or meta.get("total_hypotheses_evaluated")
        or meta.get("evaluated_count")
    )
    if max_loops > 0 and completed > 0:
        return max(0.0, min(float(completed) / float(max_loops), 1.0))
    if status == "completed":
        return 1.0
    return 0.0 if status == "running" else 1.0


def _chat_mining_card_from_campaign_id(campaign_id: str) -> dict[str, Any] | None:
    """Build a live mining job chat block from durable campaign metadata."""
    meta = _autoresearch_jobs.get(campaign_id)
    if meta is None:
        try:
            meta = _get_job_store().get_autoresearch_meta(campaign_id)
        except Exception as exc:  # noqa: BLE001 - best-effort UI enrichment
            logger.debug(
                "chat campaign card lookup failed for %s: %s",
                campaign_id,
                type(exc).__name__,
            )
            meta = None
    if not isinstance(meta, dict):
        return None

    status = _chat_mining_card_status(meta.get("status"))
    progress = _chat_mining_card_progress(meta, status)
    max_loops = _chat_mining_card_int(meta.get("max_loops") or meta.get("target_loops"))
    evaluated = _chat_mining_card_int(
        meta.get("total_hypotheses_evaluated")
        or meta.get("completed_loops")
        or meta.get("loops_completed")
        or meta.get("current_loop")
    )
    accepted = _chat_mining_card_int(
        meta.get("total_hypotheses_accepted") or meta.get("accepted_count")
    )
    campaigns = []
    if max_loops > 0 or evaluated > 0 or accepted > 0:
        campaigns.append(
            {
                "id": "loops",
                "evaluated": evaluated,
                "survivors": accepted,
                "color": "danger" if status == "failed" else "accent",
                "pct": progress,
            }
        )
    return {
        "type": "job",
        "kind": "mining",
        "id": campaign_id,
        "campaign_id": meta.get("campaign_id") or campaign_id,
        "status": status,
        "progress": progress,
        "eta": "",
        "campaigns": campaigns,
        "survivors": [],
    }


@app.get("/api/mcp/tools")
async def get_mcp_tools(page: Optional[str] = None):
    """Return available MCP tools, optionally filtered by page.

    Each tool entry includes: name, description, page, and a suggested prompt
    that pre-fills the chat input when the user clicks a Quick Actions chip.

    Query params:
        page: Filter by page key (alpha | ml | strategies | production).
              Omit to return all tools.
    """
    tools = _MCP_TOOL_CATALOG
    if page:
        tools = [t for t in tools if t["page"] == page]
    return list(tools)


@app.get("/api/mcp/tools/hosted")
async def get_mcp_tools_hosted():
    """Return the live hosted MCP tool catalog with input schemas.

    Unlike ``/api/mcp/tools`` (the UI Quick-Actions catalog), this endpoint
    projects the actual MCP protocol surface: every tool the mounted
    Streamable HTTP transport hosts, with the JSON Schema each tool accepts.
    The catalog is read from the same FastMCP tool manager that answers
    ``tools/list``, so it cannot drift from what an authenticated MCP client
    sees.
    """
    mcp_asgi_app = app.state.rivus_mcp_asgi_app
    return await _hosted_tool_catalog(mcp_asgi_app.state.rivus_mcp_fastmcp)


async def _chat_turn_generator(
    session_id: str,
    message: str,
    agent_url: str,
    available_strategies: list[str],
    user_id: str | None = None,
    auth_token: str = "",
) -> AsyncGenerator[dict[str, Any], None]:
    """Shared async generator for a single chat turn.

    Encapsulates all dispatch and fan-out logic so the SSE endpoint and the
    WebSocket handler can both consume it without duplicating code.  Every
    frame is yielded as a dict; the caller decides how to serialise/send it.

    Always yields a terminal ``{"type": "done"}`` frame, even when an error
    is caught mid-stream.  This invariant lets both transport layers close the
    stream cleanly without special-casing.
    """
    if not message or not message.strip():
        yield {"type": "error", "message": "Empty message"}
        yield {"type": "done"}
        return

    record_chat_message(CHAT_STATUS_RECEIVED)
    total_text = 0
    _error_from_agent = False
    assistant_text_parts: list[str] = []
    last_assistant_text: str | None = None
    emitted_mining_card_ids: set[str] = set()
    clean_message = _strip_portfolio_prefix(message)
    try:
        if agent_url:
            chunk_iter = _proxy_agent_messages(
                agent_url,
                session_id,
                clean_message,
                auth_token=auth_token,
            )
        elif auth_token:
            chunk_iter = session_manager.send_message(
                session_id,
                clean_message,
                auth_token=auth_token,
            )
        else:
            chunk_iter = session_manager.send_message(session_id, clean_message)

        async for chunk in chunk_iter:
            # Error chunks from the agent worker (e.g. "Session is already
            # processing a message") arrive with type="error". Surface them
            # directly to the UI so the user sees feedback instead of silence.
            if chunk.get("type") == "error":
                _error_from_agent = True
                raw_msg = chunk.get("message", "")
                is_busy = "already processing" in raw_msg
                # Log only a coarse classification — never the raw message,
                # which may contain agent tool output or internal state.
                logger.warning(
                    "agent worker error chunk: session=%s kind=%s",
                    session_id,
                    "busy" if is_busy else "other",
                )
                if is_busy:
                    yield {
                        "type": "agent_busy",
                        "message": (
                            "Rivus is still finishing the previous turn. "
                            "Your draft is preserved; send it again once the current work settles."
                        ),
                    }
                else:
                    yield {"type": "error", "message": "Something went wrong. Please try again."}
                break

            if chunk.get("type") == "rivus_navigation":
                payload = chunk.get("payload") or {}
                if isinstance(payload, dict) and payload.get("path"):
                    yield {
                        "type": "navigation_card",
                        "path": payload.get("path"),
                        "label": payload.get("label", "Open"),
                        "instructions": payload.get("instructions", ""),
                        "component": payload.get("component", ""),
                    }
                continue

            for hint in navigation_hints_from_stream_chunk(chunk):
                logger.debug(
                    "chat nav_hint: session=%s path=%s",
                    session_id,
                    hint["path"],
                )
                yield {
                    "type": "navigation_card",
                    "path": hint["path"],
                    "label": hint.get("label", "Open"),
                    "instructions": hint.get("instructions", ""),
                    "component": hint.get("component", ""),
                }

            for block in extract_chat_blocks_from_stream_chunk(chunk):
                logger.debug(
                    "chat block: session=%s type=%s",
                    session_id,
                    block.get("type"),
                )
                if block.get("type") == "job" and block.get("kind") == "mining":
                    block_id = block.get("campaign_id") or block.get("id")
                    if isinstance(block_id, str) and block_id:
                        emitted_mining_card_ids.add(block_id)
                yield {"type": "chat_block", "block": block}

            if chunk.get("is_error") or chunk.get("subtype") == "error_during_execution":
                errors = chunk.get("errors") or []
                if errors:
                    error_msg = "; ".join(str(e) for e in errors)
                elif chunk.get("result"):
                    error_msg = chunk.get("result")
                else:
                    error_msg = "Agent encountered an error"
                _error_from_agent = True
                yield {"type": "error", "message": error_msg}
                break

            chunk_type = chunk.get("type")
            if chunk_type == _CHAT_CHUNK_TYPE_ASSISTANT:
                for tool_use in iter_tool_use_blocks(chunk):
                    logger.debug(
                        "chat tool_use: session=%s tool=%s id=%s",
                        session_id,
                        tool_use["name"],
                        tool_use["id"],
                    )
                    input_json = json.dumps(tool_use["input"], default=str, ensure_ascii=False)
                    yield {
                        "type": "tool_call",
                        "tool": tool_use["name"],
                        "input": _truncate_tool_payload(input_json),
                        "call_id": tool_use["id"],
                        "status": "running",
                    }
            elif chunk_type == _CHAT_CHUNK_TYPE_USER:
                for tool_result in iter_tool_result_blocks(chunk):
                    logger.debug(
                        "chat tool_result: session=%s call_id=%s",
                        session_id,
                        tool_result["tool_use_id"],
                    )
                    yield {
                        "type": "tool_result",
                        "call_id": tool_result["tool_use_id"],
                        "content": _truncate_tool_payload(tool_result["content_str"]),
                        "status": "done",
                    }

            text = extract_stream_text(chunk)
            if text:
                text = _post_processor.process(text, chunk_type or "")
                if chunk_type == _CHAT_CHUNK_TYPE_ASSISTANT:
                    if _chat_is_duplicate_assistant_text(text, last_assistant_text):
                        continue
                    last_assistant_text = text
                total_text += len(text)
                if chunk_type == _CHAT_CHUNK_TYPE_ASSISTANT:
                    assistant_text_parts.append(text)
                    for campaign_id in _chat_campaign_ids_from_text(text):
                        if campaign_id in emitted_mining_card_ids:
                            continue
                        block = _chat_mining_card_from_campaign_id(campaign_id)
                        if block is None:
                            continue
                        emitted_mining_card_ids.add(campaign_id)
                        yield {"type": "chat_block", "block": block}
                if chunk_type == _CHAT_CHUNK_TYPE_RESULT:
                    validation = ThreeStageValidator.validate(text, {}, available_strategies)
                    if not validation.get("passed_all_stages", True):
                        continue
                    continue
                yield {"type": "delta", "content": text}

        logger.debug("chat tx done: session=%s total_chars=%d", session_id, total_text)
        if _error_from_agent:
            record_chat_message(CHAT_STATUS_ERROR)
        else:
            record_chat_message(CHAT_STATUS_OK)
            record_chat_response(total_text)

    except (
        OSError,
        ValueError,
        RuntimeError,
        KeyError,
        TypeError,
        json.JSONDecodeError,
    ) as exc:
        logger.error("Error in chat turn for session %s: %s", session_id, exc)
        record_chat_message(CHAT_STATUS_ERROR)
        yield {"type": "error", "message": "Something went wrong. Please try again."}

    # Mirror session_updated → push AI-generated title/preview.
    # This block is intentionally OUTSIDE the outer try/except so that
    # an OSError/KeyError from load_session never triggers a false error
    # frame after a successful agent turn.
    if not _error_from_agent:
        try:
            session_obj = session_manager.get_session(session_id)
            stored_user_id = session_obj.user_id if session_obj is not None else user_id
            if stored_user_id:
                stored = await asyncio.to_thread(
                    _get_chat_store().load_session,
                    stored_user_id,
                    session_id,
                )
                if stored:
                    yield {
                        "type": "session_updated",
                        "session_id": session_id,
                        "title": _strip_portfolio_prefix(stored.get("title") or ""),
                        "preview": _extract_preview(stored.get("messages") or []),
                        "updatedAt": stored.get("updatedAt") or 0,
                    }
            elif agent_url:
                logger.debug(
                    "session_updated skipped for %s: worker-backed session has no user context",
                    session_id,
                )
        except Exception as _su_exc:
            logger.warning("session_updated skipped: %s", _su_exc)

    yield {"type": "done"}


@app.websocket("/ws/chat/{session_id}")
async def ws_chat(
    websocket: WebSocket,
    session_id: str,
    token: str = Query(default=""),
) -> None:
    # Validate token before accepting the connection
    if not token or not verify_token(session_id, token):
        logger.warning("WebSocket rejected for session %s: invalid token", session_id)
        await websocket.accept()
        await websocket.close(code=4001, reason="token_invalid")
        return

    await websocket.accept()
    logger.info("WebSocket connected for session %s", session_id)
    # Observability: count this accept. The companion ``record_ws_disconnect``
    # lives in the outer ``finally`` below so the active-gauge can never
    # leak — every successful accept is matched with exactly one
    # disconnect, no matter which ``return`` path fires.
    record_ws_connect("chat")
    try:
        # Session existence check: when AGENT_WORKER_URL is set the session
        # lives in the worker process, not in the local session_manager.
        # We use an alive preflight against the worker so the "not found"
        # close path still works identically in both transport modes.
        # When AGENT_WORKER_URL is unset, the local get_session check runs.
        agent_url = _get_agent_worker_url()
        if agent_url:
            session_exists = await _agent_session_alive(agent_url, session_id)
        else:
            session_exists = session_manager.get_session(session_id) is not None

        if not session_exists:
            await websocket.send_json(
                {"type": "error", "message": f"Session '{session_id}' not found"}
            )
            await websocket.close()
            return

        # Strategy list is static after startup — compute once outside the loop.
        _strategies_data = call_tool(get_strategies)
        available_strategies = [s["name"] for s in _strategies_data.get("strategies", [])]

        while True:
            try:
                data = await websocket.receive_json()
            except WebSocketDisconnect:
                logger.info("WebSocket disconnected for session %s", session_id)
                return

            # typed-product-ignore: inbound WebSocket JSON boundary validates raw payload shape
            if not isinstance(data, dict):
                await websocket.send_json(
                    {
                        "type": "error",
                        "message": "Invalid message format: expected a JSON object",
                    }
                )
                continue

            message = data.get("message", "")
            if not message:
                await websocket.send_json({"type": "error", "message": "Empty message"})
                continue

            logger.debug("chat rx: session=%s msg=%s", session_id, _trunc(message))
            t_start = time.perf_counter()
            ttft_recorded = False

            # Delegate all dispatch/fan-out logic to the shared generator.
            # Each frame is forwarded to the WebSocket; WebSocketDisconnect
            # on any send causes an early return (WS closed by client).
            async for frame in _chat_turn_generator(
                session_id,
                message,
                agent_url,
                available_strategies,
            ):
                if not ttft_recorded and frame.get("type") == "delta":
                    record_chat_ttft(time.perf_counter() - t_start)
                    ttft_recorded = True
                try:
                    await websocket.send_json(frame)
                except WebSocketDisconnect:
                    return

            record_chat_turn_duration(time.perf_counter() - t_start)
    finally:
        # Symmetric with the ``record_ws_connect("chat")`` above. Runs
        # no matter which branch returned (early session-not-found,
        # receive-loop disconnect, exception in the receive loop).
        record_ws_disconnect("chat")


# ---------------------------------------------------------------------------
# Read-only REST endpoints (no auth required)
# ---------------------------------------------------------------------------


def _wv_key(wv_id: str) -> str:
    """Return the per-item store key for a worldview (new layout)."""
    return f"wv/{wv_id}"


def _save_wv_item(wv: dict, user_id: str) -> None:
    """Persist a merged worldview record to ``"wv/{wv_id}"``.

    Reads the existing item to preserve ``alpha_criteria``; falls back to
    ``DEFAULT_ALPHA_CRITERIA`` when the item does not exist yet.
    Strips ``alpha_membership`` (owned by signal files per ADR-015).
    """
    wv_id = wv["id"]
    store = _get_user_store(user_id)
    existing = store.read(_wv_key(wv_id)) or {}
    merged = dict(wv)
    default_criteria = DEFAULT_ALPHA_CRITERIA  # ADR-221: one default for every worldview kind
    merged["alpha_criteria"] = (
        wv.get("alpha_criteria")
        or existing.get("alpha_criteria")
        or copy.deepcopy(default_criteria)
    )
    merged["ml_criteria"] = (
        wv.get("ml_criteria") or existing.get("ml_criteria") or copy.deepcopy(DEFAULT_ML_CRITERIA)
    )
    merged["user_id"] = wv.get("user_id") or user_id
    merged.pop("alpha_membership", None)
    store.write(_wv_key(wv_id), merged)


def _load_research_campaigns_file(
    caller_user_id: Optional[str] = None,
    wv_id: Optional[str] = None,
) -> list[dict]:
    """Read campaigns via the indexed campaign store.

    When ``wv_id`` is provided, only campaigns with matching ``worldview_id``
    are returned (an indexed query on the Postgres backend). Applies
    orphan-running-flip (running + no pid → failed) with best-effort write-back
    per item. ``caller_user_id`` is required; Rivus never routes campaign reads
    through an anonymous owner.
    """
    if not caller_user_id:
        raise ValueError("caller_user_id is required to load research campaigns")
    store = make_campaign_store(backend_factory=_get_user_store)
    all_campaigns = store.list_campaigns(caller_user_id, worldview_id=wv_id, limit=None)

    result: list[dict] = []
    for c in all_campaigns:
        if c.get("status") == "running" and c.get("pid") is None:
            repaired = {**c, "status": "failed"}
            result.append(repaired)
            campaign_id = c.get("campaign_id")
            if campaign_id:
                try:
                    store.save(caller_user_id, campaign_id, repaired)
                except Exception as exc:  # noqa: BLE001 - best-effort write-back; backend-agnostic
                    logger.warning("Failed to persist orphan campaign flip: %s", exc)
        else:
            result.append(c)
    return result


def _save_campaign(campaign: dict, caller_user_id: Optional[str] = None) -> None:
    """Persist ``campaign`` via the active campaign store (``save``).

    ``campaign_id`` and ``worldview_id`` must be present in the campaign dict.
    ``caller_user_id`` is required; campaigns are always owned by a real user.
    The concrete storage layout (Postgres row vs. DynamoDB item) is owned by
    the store implementation, not this caller.
    """
    if not caller_user_id:
        raise ValueError("caller_user_id is required to save a campaign")
    if not isinstance(campaign, dict):
        raise ValueError("campaign must be a dict")
    campaign_id = campaign.get("campaign_id")
    if not isinstance(campaign_id, str) or not campaign_id:
        raise ValueError(f"Cannot save campaign: campaign_id is absent for user {caller_user_id!r}")
    wv_id = campaign.get("worldview_id")
    if not isinstance(wv_id, str) or not wv_id:
        raise ValueError(
            "Cannot save campaign: worldview_id is absent from the campaign dict "
            f"for user {caller_user_id!r}"
        )
    make_campaign_store(backend_factory=_get_user_store).save(caller_user_id, campaign_id, campaign)


# ---------------------------------------------------------------------------
# Alpha classification (new arch — criteria-driven)
# ---------------------------------------------------------------------------
# classify_alpha applies worldview-level criteria to a flat metrics dict and
# returns one of three canonical labels (ADR-016):
#   "evaluating"  — at least one rule metric is None/absent
#   "rejected"    — all metrics present but a rule fails
#   "accepted"    — all rules pass
#
# Implementation is in rivus/alpha_criteria.py (single source of truth).

from rivus.alpha_criteria import (  # noqa: E402
    DEFAULT_ALPHA_CRITERIA,
    VALID_CLASSIFY_OPS,
    AlphaRejectionReason,
    bars_per_calendar_day,
    classify_alpha,
    divergence_gate_rejection_reason,
    frequency_unit,
    metrics_for_alpha_classification,
    pool_correlation_rejection_reason,
    resolve_max_pool_correlation,
)
from rivus.ml_criteria import DEFAULT_ML_CRITERIA  # noqa: E402
from rivus.worldviews import _migrate_legacy_default_alpha_criteria  # noqa: E402

# ---------------------------------------------------------------------------
# Alpha pool enrichment
# ---------------------------------------------------------------------------
# Wire-level statuses are produced by many different campaigns (legacy and
# current). The UI needs a small canonical vocabulary so the table, filters
# and summary stats stay consistent. ``ALPHA_POOL_STATUS_TO_STAGE`` maps
# every known wire status into one of: accepted, rejected, evaluating
# (ADR-016: standardised alpha pool vocabulary).
# Anything missing from this map (or a missing/empty wire status) is handled
# by ``_derive_alpha_stage`` below, which infers the stage from the alpha's
# data fields rather than defaulting to "evaluating" for every untagged row.


_CANONICAL_POOL_STATUSES: frozenset[str] = frozenset(s.value for s in PoolStatus)
ALPHA_EVALUATION_SOFT_TIMEOUT: Final[datetime.timedelta] = datetime.timedelta(hours=24)

ALPHA_POOL_STATUS_TO_STAGE = {
    "accepted": "accepted",
    "rejected": "rejected",
    "evaluating": "evaluating",
    "fault": "fault",
    "alpha_pool": "accepted",  # legacy wire value from pre-migration alpha_pools.json rows
}


def _derive_alpha_stage(entry: dict) -> str:
    """Return a canonical stage for an alpha entry.

    Order of precedence:
      1. ``pool_status`` mapped through ``ALPHA_POOL_STATUS_TO_STAGE``
      2. ``promoted_at`` set → ``accepted``
      3. Negative gate signal in ``gate_outcome`` → ``rejected``
      4. Otherwise → ``evaluating``
    """
    if not isinstance(entry, dict):
        return "evaluating"
    status = (entry.get("pool_status") or "").strip().lower()
    if status and status in ALPHA_POOL_STATUS_TO_STAGE:
        return ALPHA_POOL_STATUS_TO_STAGE[status]
    if not status or status == "unknown":
        if entry.get("promoted_at"):
            return "accepted"
        gate = (entry.get("gate_outcome") or "").upper()
        if gate.startswith("FAIL"):
            return "rejected"
    return "evaluating"


def _has_alpha_metric_evidence(entry: dict[str, Any]) -> bool:
    metric_keys = (
        "peak_ic",
        "peak_ir",
        "residual_ic",
        "positive_ic_ratio",
        "is_peak_ic",
        "oos_peak_ic",
    )
    for key in metric_keys:
        if entry.get(key) is not None:
            return True
    metrics = entry.get("metrics")
    if isinstance(metrics, dict):
        for key in metric_keys:
            if metrics.get(key) is not None:
                return True
    ic_by_horizon = entry.get("ic_by_horizon")
    if isinstance(ic_by_horizon, dict) and any(v is not None for v in ic_by_horizon.values()):
        return True
    return False


def _has_alpha_replay_identity(entry: dict[str, Any]) -> bool:
    identity_keys = (
        "formula_hash",
        "signal_hash",
        "alpha_timeseries_id",
        "job_id",
        "alpha_family",
        "alpha_family_module",
        "alpha_family_class",
        "strategy",
    )
    return any(entry.get(key) for key in identity_keys)


def _alpha_campaign_id(entry: dict[str, Any]) -> str:
    return str(
        entry.get("source_campaign") or entry.get("campaign_id") or entry.get("campaign") or ""
    )


def _alpha_campaign_status(campaign_id: str) -> str:
    if not campaign_id:
        return ""
    try:
        meta = _get_job_store().get_autoresearch_meta(campaign_id)
    except (FileNotFoundError, ValueError):
        return ""
    return str((meta or {}).get("status") or "").lower()


def _parse_alpha_timestamp(value: Any) -> datetime.datetime | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        # Timestamp field values are written by upstream producers and are not
        # schema-enforced; a non-ISO value means "unknown start", not an error.
        parsed = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.astimezone(datetime.timezone.utc)


def _alpha_evaluation_started_at(entry: dict[str, Any]) -> datetime.datetime | None:
    for field in ALPHA_EVALUATION_TIMESTAMP_FIELDS:
        parsed = _parse_alpha_timestamp(entry.get(field))
        if parsed is not None:
            return parsed
    return None


def _is_alpha_evaluation_timed_out(entry: dict[str, Any]) -> bool:
    started_at = _alpha_evaluation_started_at(entry)
    if started_at is None:
        return False
    now = datetime.datetime.now(datetime.timezone.utc)
    return now - started_at >= ALPHA_EVALUATION_SOFT_TIMEOUT


def _alpha_fault_reason(entry: dict[str, Any]) -> str:
    campaign_id = _alpha_campaign_id(entry)
    campaign_status = _alpha_campaign_status(campaign_id)
    if campaign_id and campaign_status:
        return (
            f"Evaluation is dangling because alpha campaign {campaign_id} is "
            f"{campaign_status} before metrics were written."
        )
    if _is_alpha_evaluation_timed_out(entry):
        return (
            "Evaluation timed out before classification metrics were written. "
            f"Timeout threshold: {ALPHA_EVALUATION_SOFT_TIMEOUT}."
        )
    return (
        "Evaluation was dangling: no metrics, no active compute identity, "
        "and no replayable signal/timeseries metadata."
    )


def _is_dangling_alpha_evaluation(entry: dict[str, Any]) -> bool:
    """True for stale legacy strategy rows that cannot finish evaluation.

    A signal row whose source campaign is failed/interrupted cannot still be
    genuinely evaluating. Bare legacy ``*_cs`` rows with no campaign and no
    replay identity are also not recoverable in-place. Surface both as
    operational faults so the UI does not keep showing an in-progress state
    forever.
    """
    if not isinstance(entry, dict):
        return False
    status = str(entry.get("pool_status") or entry.get("status") or "").lower()
    # "evaluating" is an alpha-pool status (see PoolStatus), not a JobStatus value,
    # so it stays a plain string alongside the job-lifecycle enum members.
    if status not in {"evaluating", JobStatus.IN_PROGRESS, JobStatus.RUNNING, JobStatus.QUEUED}:
        return False
    if _has_alpha_metric_evidence(entry):
        return False
    campaign_id = _alpha_campaign_id(entry)
    if campaign_id:
        campaign_status = _alpha_campaign_status(campaign_id)
        if campaign_status in {
            JobStatus.FAILED,
            JobStatus.INTERRUPTED,
            # "stopped" is a campaign-status alias with no JobStatus member.
            "stopped",
        }:
            return True
        if campaign_status in {JobStatus.IN_PROGRESS, JobStatus.RUNNING, JobStatus.QUEUED}:
            return False
        return _is_alpha_evaluation_timed_out(entry)
    if _is_alpha_evaluation_timed_out(entry):
        return True
    alpha_id = str(entry.get("id") or entry.get("alpha_id") or entry.get("name") or "")
    return alpha_id.endswith("_cs") and not _has_alpha_replay_identity(entry)


def _alpha_unique_key(entry: dict, fallback_idx: int) -> str:
    """Build a guaranteed-unique key for an alpha row.

    The wire data has duplicate ids (FA-349, FA-350) and 100+ duplicate
    names — using ``name || id`` as a React/selection key collapses those
    rows together, breaking the multiselect after sort (RV-bug-bc2fcc1c).
    Composing ``worldview_id`` with ``id`` yields a stable unique key for the
    DynamoDB signal table identity.
    """
    if not isinstance(entry, dict):
        return f"row-{fallback_idx}"
    eid = (entry.get("id") or "").strip()
    worldview_id = (entry.get("worldview_id") or "").strip()
    if eid and worldview_id:
        return f"{worldview_id}::{eid}"
    if eid:
        return f"{eid}::{fallback_idx}"
    name = (entry.get("name") or "").strip()
    if name:
        return f"{name}::{fallback_idx}"
    return f"row-{fallback_idx}"


# Canonical horizon sort order for ic_by_horizon charts.
_HORIZON_ORDER = ("1h", "4h", "12h", "1d", "2d", "3d", "7d", "14d", "30d")
_HORIZON_RANK = {h: i for i, h in enumerate(_HORIZON_ORDER)}
# RV-alpha-pool-missing-signal-path-6f2c: an ``accepted`` alpha whose signal
# scores were never persisted (no ``signal_store_path``) cannot be loaded for
# alpha-pool ML training and blows up the launch guard downstream. Demote such a
# row to ``PoolStatus.FAULT`` with this explicit, durable reason so the action is
# auditable and never silent.
_ACCEPTED_MISSING_SIGNAL_STORE_PATH_REASON: Final[str] = (
    "Demoted from accepted: alpha reached accepted status without a persisted "
    "signal_store_path, so its signal scores cannot be loaded for alpha-pool ML "
    "training. Re-run the alpha evaluation to regenerate the signal file."
)
_ALPHA_METRIC_PEAK_IC: Final[str] = "peak_ic"
_ALPHA_METRIC_PEAK_IR: Final[str] = "peak_ir"
_ALPHA_METRIC_RESIDUAL_IC: Final[str] = "residual_ic"
_ALPHA_METRIC_POSITIVE_IC_RATIO: Final[str] = "positive_ic_ratio"
_ALPHA_METRIC_MEAN_IC: Final[str] = "mean_ic"
_ALPHA_METRIC_IS_PEAK_IC: Final[str] = "is_peak_ic"
_ALPHA_METRIC_IS_PEAK_IR: Final[str] = "is_peak_ir"
_ALPHA_METRIC_IS_RESIDUAL_IC: Final[str] = "is_residual_ic"
_ALPHA_METRIC_OOS_PEAK_IC: Final[str] = "oos_peak_ic"
_ALPHA_METRIC_OOS_PEAK_IR: Final[str] = "oos_peak_ir"
_ALPHA_METRIC_ROLLING_IC: Final[str] = "rolling_ic"
_ALPHA_METRIC_CUM_IC: Final[str] = "cum_ic"
_ALPHA_METRIC_LS_EQUITY: Final[str] = "ls_equity"
_ALPHA_METRIC_LS_DRAWDOWN: Final[str] = "ls_drawdown"
_ALPHA_METRIC_SIGNAL_AUTOCORR: Final[str] = "signal_autocorr"
_ALPHA_METRIC_TURNOVER: Final[str] = "turnover"
_ALPHA_METRIC_COVERAGE: Final[str] = "coverage"
_ALPHA_METRIC_QUINTILE_RETURNS: Final[str] = "quintile_returns"
_ALPHA_METRIC_QUINTILES: Final[str] = "quintiles"
_ALPHA_CLASSIFICATION_METRIC_FIELDS: Final[tuple[str, ...]] = (
    _ALPHA_METRIC_PEAK_IC,
    _ALPHA_METRIC_PEAK_IR,
    _ALPHA_METRIC_RESIDUAL_IC,
    _ALPHA_METRIC_POSITIVE_IC_RATIO,
    _ALPHA_METRIC_MEAN_IC,
    _ALPHA_METRIC_IS_PEAK_IC,
    _ALPHA_METRIC_IS_PEAK_IR,
    _ALPHA_METRIC_IS_RESIDUAL_IC,
    _ALPHA_METRIC_OOS_PEAK_IC,
    _ALPHA_METRIC_OOS_PEAK_IR,
)
_ALPHA_POOL_RESPONSE_METRIC_FIELDS: Final[tuple[str, ...]] = (
    *_ALPHA_CLASSIFICATION_METRIC_FIELDS,
    _ALPHA_METRIC_ROLLING_IC,
    _ALPHA_METRIC_CUM_IC,
    _ALPHA_METRIC_LS_EQUITY,
    _ALPHA_METRIC_LS_DRAWDOWN,
    _ALPHA_METRIC_SIGNAL_AUTOCORR,
    _ALPHA_METRIC_TURNOVER,
    _ALPHA_METRIC_COVERAGE,
    _ALPHA_METRIC_QUINTILE_RETURNS,
    _ALPHA_METRIC_QUINTILES,
)


def _unknown_horizon_sort_key(item: tuple) -> tuple[int, int, str]:
    """Order an unrecognised horizon key: bar counts numerically, the rest as text.

    ``str.isdigit()`` alone is not enough — it is true for characters like "\u00b2"
    that ``int()`` rejects — so the ASCII check has to come with it.
    """
    key = str(item[0])
    if key.isascii() and key.isdigit():
        return (0, int(key), "")
    return (1, 0, key)


def _ic_by_horizon_to_sorted_array(d: dict) -> list:
    """Convert ic_by_horizon dict to sorted [{label, value}] array.

    Known horizons are sorted by duration (1h < 4h < ... < 30d); unknown
    horizons are appended at the end, numerically when they are bar counts
    (the AlphaIcRunner/FieldIcEvaluator paths key ``ic_by_horizon`` by BAR
    count, which round-trips through DynamoDB as a decimal string — sorting
    those as text ordered them "1", "24", "4", "48"), alphabetically
    otherwise. Non-numeric values (including None) are skipped.
    """
    known = [(k, v) for k, v in d.items() if k in _HORIZON_RANK]
    unknown = [(k, v) for k, v in d.items() if k not in _HORIZON_RANK]
    known.sort(key=lambda x: _HORIZON_RANK[x[0]])
    unknown.sort(key=_unknown_horizon_sort_key)
    result = []
    for k, v in known + unknown:
        try:
            result.append({"label": k, "value": float(v)})
        except (TypeError, ValueError):
            continue
    return result


def _alpha_metrics_for_classification(entry: dict[str, Any]) -> dict[str, Any]:
    metrics = entry.get("metrics")
    out: dict[str, Any] = dict(metrics) if isinstance(metrics, dict) else {}
    for field in _ALPHA_CLASSIFICATION_METRIC_FIELDS:
        value = entry.get(field)
        if value is not None and field not in out:
            out[field] = value
    if _ALPHA_METRIC_PEAK_IC not in out and out.get(_ALPHA_METRIC_IS_PEAK_IC) is not None:
        out[_ALPHA_METRIC_PEAK_IC] = out[_ALPHA_METRIC_IS_PEAK_IC]
    if _ALPHA_METRIC_PEAK_IR not in out and out.get(_ALPHA_METRIC_IS_PEAK_IR) is not None:
        out[_ALPHA_METRIC_PEAK_IR] = out[_ALPHA_METRIC_IS_PEAK_IR]
    if _ALPHA_METRIC_RESIDUAL_IC not in out and out.get(_ALPHA_METRIC_IS_RESIDUAL_IC) is not None:
        out[_ALPHA_METRIC_RESIDUAL_IC] = out[_ALPHA_METRIC_IS_RESIDUAL_IC]
    return out


def _alpha_timeseries_available(entry: dict[str, Any]) -> bool:
    """Return whether this alpha has a persisted diagnostics timeseries artifact."""
    alpha_id = entry.get("alpha_id") or entry.get("id") or entry.get("name")
    worldview_id = entry.get("worldview_id")
    if not alpha_id or not worldview_id:
        return False
    from flow_framework.v3.analysis.alpha_timeseries_store import AlphaTimeseriesStore
    from flow_framework.v3.paths import get_storage_backend

    try:
        return AlphaTimeseriesStore(get_storage_backend()).exists(
            str(alpha_id),
            worldview_id=str(worldview_id),
        )
    except Exception:
        logger.warning(
            "alpha_timeseries_availability_check_failed",
            extra={"alpha_id": str(alpha_id), "worldview_id": str(worldview_id)},
        )
        return False


def _enrich_alpha_pool_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach ``derived_status``, ``unique_key``, and ``metrics`` to each entry.

    Returns a new list of dicts (does not mutate inputs). Non-dict items are
    skipped — the upstream JSON is hand-written and occasionally drifts.

    ``metrics`` is a dict for the AlphaMetricGrid. ``ic_by_horizon`` (if
    present as a non-empty dict) is converted to a sorted array immediately
    so the drawer can render it without a round-trip to the timeseries endpoint.

    Read-time ``worldview_id`` backfill is intentionally NOT performed here —
    the JSON store is the source of truth (see scripts/backfill_worldview_ids.py).
    """
    enriched: list[dict] = []
    for idx, entry in enumerate(entries or []):
        if not isinstance(entry, dict):
            continue
        out = dict(entry)
        out["derived_status"] = _derive_alpha_stage(entry)
        out["unique_key"] = _alpha_unique_key(entry, idx)
        # ADR-167 AC-6d: pool_membership is a derived boolean distinct from
        # pool_status -- an accepted alpha can be excluded from membership by
        # correlation. Sourced from _load_worldview_pool_cache's per-entry
        # pool_membership flag (merged into `entry` by
        # _assemble_alpha_pool_payload before this function runs; one field
        # name end to end, not "in_pool_membership" internally vs
        # "pool_membership" on the wire).
        #
        # Tri-state via presence, not a False default (quality fix,
        # coordinator-flagged): "evaluating", "rejected", and the legacy
        # fallback path (bypasses the pool cache entirely) all used to read
        # as pool_membership=False, indistinguishable from "excluded by
        # correlation". The key is now OMITTED for any entry the
        # pool-membership pass never touched -- only a genuine
        # accepted-and-evaluated candidate ever carries a real True/False.
        if "pool_membership" in entry:
            out["pool_membership"] = bool(entry["pool_membership"])
            pool_membership_reason = entry.get("pool_membership_reason")
            if pool_membership_reason is not None:
                out["pool_membership_reason"] = pool_membership_reason
            conflict_member = entry.get("pool_membership_conflict_member")
            if conflict_member is not None:
                out["pool_membership_conflict_member"] = conflict_member
        existing_metrics = entry.get("metrics")
        metrics: dict = dict(existing_metrics) if isinstance(existing_metrics, dict) else {}
        ic_bh = entry.get("ic_by_horizon")
        if isinstance(ic_bh, dict) and ic_bh:
            arr = _ic_by_horizon_to_sorted_array(ic_bh)
            if arr:
                metrics["ic_by_horizon"] = arr
        for field in _ALPHA_POOL_RESPONSE_METRIC_FIELDS:
            value = entry.get(field)
            if value is not None and field not in metrics:
                metrics[field] = value
        out["metrics"] = metrics
        out["has_timeseries"] = _alpha_timeseries_available(out)
        # AC-4: surface ``analysis_timed_out`` as ``timed_out`` for EVALUATING
        # rows only.  Callers (_assemble_alpha_pool_payload) already merge signal
        # data into each entry before calling this function, so reading the flag
        # directly from the entry avoids an N+1 signal file re-read.
        if out.get("pool_status") == PoolStatus.EVALUATING and entry.get("analysis_timed_out"):
            out["timed_out"] = True
        enriched.append(out)
    return enriched


def _build_summary(alphas: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute summary counts (stages, wire statuses, strategies) for ``alphas``.

    Shared between the unfiltered cache builder and ``_filter_by_worldview`` so
    both paths produce identical summary shapes.
    """
    stages: dict[str, int] = {}
    wire_statuses: dict[str, int] = {}
    for a in alphas:
        stage = a.get("derived_status", "evaluating")
        stages[stage] = stages.get(stage, 0) + 1
        # by_status uses the canonical pool_status (ADR-016: legacy values must
        # not leave the server). The raw legacy value is available on each entry
        # under ``raw_pool_status`` for clients that need pre-migration forensics.
        wire = a.get("pool_status") or "unknown"
        wire_statuses[wire] = wire_statuses.get(wire, 0) + 1

    strategies: dict[str, int] = {}
    for a in alphas:
        s = a.get("strategy", "unknown") or "unknown"
        strategies[s] = strategies.get(s, 0) + 1

    return {
        "total": len(alphas),
        "accepted": stages.get("accepted", 0),
        "rejected": stages.get("rejected", 0),
        "evaluating": stages.get("evaluating", 0),
        "fault": stages.get("fault", 0),
        "by_stage": stages,
        "by_status": wire_statuses,
        "by_strategy": dict(sorted(strategies.items(), key=lambda x: -x[1])[:15]),
    }


def _filter_by_worldview(payload: dict, worldview_id: str | None) -> dict:
    """Filter alpha-pool payload to a single worldview (post-cache).

    When ``worldview_id`` is ``None``, the payload is returned unchanged.
    Otherwise, ``alphas`` is filtered to entries whose ``worldview_id``
    matches exactly; summary counts are recomputed for the filtered list.
    The top-level ``worldview_id`` (the active worldview, set by the
    builder) is left untouched.
    """
    if worldview_id is None:
        return dict(payload)  # shallow copy; FastAPI serializes lists, never mutates

    alphas = [
        a for a in payload.get("alphas", []) if a.get(_ALPHA_FIELD_WORLDVIEW_ID) == worldview_id
    ]

    out = dict(payload)
    out["alphas"] = alphas
    out["summary"] = _build_summary(alphas)
    return out


_ALPHA_METRIC_IC_BY_HORIZON: Final[str] = "ic_by_horizon"
_ALPHA_POOL_HEAVY_METRIC_FIELDS: Final[frozenset[str]] = frozenset(
    {
        _ALPHA_METRIC_ROLLING_IC,
        _ALPHA_METRIC_CUM_IC,
        _ALPHA_METRIC_LS_EQUITY,
        _ALPHA_METRIC_LS_DRAWDOWN,
        _ALPHA_METRIC_SIGNAL_AUTOCORR,
        _ALPHA_METRIC_TURNOVER,
        _ALPHA_METRIC_COVERAGE,
    }
)
_ALPHA_FIELD_METRICS: Final[str] = "metrics"
_ALPHA_FIELD_BACKTEST_METRICS: Final[str] = "backtest_metrics"
_ALPHA_FIELD_IS_METRICS: Final[str] = "is_metrics"
_ALPHA_FIELD_OOS_METRICS: Final[str] = "oos_metrics"
_ALPHA_FIELD_DERIVED_STATUS: Final[str] = "derived_status"
_ALPHA_FIELD_POOL_STATUS: Final[str] = "pool_status"
_ALPHA_FIELD_NAME: Final[str] = "name"
_ALPHA_FIELD_ID: Final[str] = "id"
_ALPHA_FIELD_ALPHA_ID: Final[str] = "alpha_id"
_ALPHA_FIELD_SLUG: Final[str] = "slug"
_ALPHA_FIELD_STRATEGY: Final[str] = "strategy"
_ALPHA_FIELD_FAMILY: Final[str] = "family"
_ALPHA_FIELD_WORLDVIEW_ID: Final[str] = "worldview_id"
_ALPHA_FIELD_CREATED_AT: Final[str] = "created_at"
_ALPHA_FIELD_ADDED_AT: Final[str] = "added_at"
_ALPHA_FIELD_WRITTEN_AT: Final[str] = "written_at"
_ALPHA_FIELD_TS: Final[str] = "ts"
_ALPHA_FIELD_LAST_UPDATE: Final[str] = "last_update"
_ALPHA_FIELD_EVALUATION_STARTED_AT: Final[str] = "evaluation_started_at"
_ALPHA_FIELD_STARTED_AT: Final[str] = "started_at"
# Ordered by specificity: an explicit evaluation start beats generic record
# timestamps. The first present, parseable value wins in
# _alpha_evaluation_started_at.
ALPHA_EVALUATION_TIMESTAMP_FIELDS: Final[tuple[str, ...]] = (
    _ALPHA_FIELD_EVALUATION_STARTED_AT,
    _ALPHA_FIELD_STARTED_AT,
    _ALPHA_FIELD_CREATED_AT,
    _ALPHA_FIELD_ADDED_AT,
    _ALPHA_FIELD_WRITTEN_AT,
    _ALPHA_FIELD_TS,
    _ALPHA_FIELD_LAST_UPDATE,
)
_ALPHA_METRIC_IC_FIELD: Final[str] = "ic"
_ALPHA_METRIC_IR_FIELD: Final[str] = "ir"
_ALPHA_METRIC_RESID_IC_FIELD: Final[str] = "resid_ic"
_ALPHA_METRIC_OOS_SHARPE_FIELD: Final[str] = "oos_sharpe"
_ALPHA_METRIC_SHARPE_FIELD: Final[str] = "sharpe"
_ALPHA_METRIC_OOS_MAX_DD_FIELD: Final[str] = "oos_max_dd"
_ALPHA_METRIC_MAX_DRAWDOWN_FIELD: Final[str] = "max_drawdown"
_ALPHA_METRIC_MAX_DD_FIELD: Final[str] = "max_dd"
_ALPHA_METRIC_MAX_DD_PCT_FIELD: Final[str] = "max_dd_pct"
_ALPHA_POOL_STAGE_ALL: Final[str] = "all"
_ALPHA_POOL_STAGE_ACCEPTED: Final[str] = "accepted"
_ALPHA_POOL_STAGE_REJECTED: Final[str] = "rejected"
_ALPHA_POOL_STAGE_EVALUATING: Final[str] = "evaluating"
_ALPHA_POOL_STAGE_FAULT: Final[str] = "fault"
_ALPHA_POOL_SORT_QUALITY: Final[str] = "quality"
_ALPHA_POOL_SORT_NAME: Final[str] = "name"
_ALPHA_POOL_SORT_STAGE: Final[str] = "stage"
_ALPHA_POOL_SORT_CREATED: Final[str] = "created"
_ALPHA_POOL_SORT_IC: Final[str] = "ic"
_ALPHA_POOL_SORT_IR: Final[str] = "ir"
_ALPHA_POOL_SORT_RESID_IC: Final[str] = "resid_ic"
_ALPHA_POOL_SORT_MDD: Final[str] = "mdd"
_ALPHA_POOL_SORT_OOS_SHARPE: Final[str] = "oos_sharpe"
_ALPHA_POOL_ALLOWED_SORTS: Final[frozenset[str]] = frozenset(
    {
        _ALPHA_POOL_SORT_QUALITY,
        _ALPHA_POOL_SORT_NAME,
        _ALPHA_POOL_SORT_STAGE,
        _ALPHA_POOL_SORT_CREATED,
        _ALPHA_POOL_SORT_IC,
        _ALPHA_POOL_SORT_IR,
        _ALPHA_POOL_SORT_RESID_IC,
        _ALPHA_POOL_SORT_MDD,
        _ALPHA_POOL_SORT_OOS_SHARPE,
    }
)
_ALPHA_POOL_REJECTED_FILTER_STAGES: Final[frozenset[str]] = frozenset(
    {_ALPHA_POOL_STAGE_REJECTED, _ALPHA_POOL_STAGE_FAULT}
)
_ALPHA_POOL_STAGE_SORT_RANK: Final[dict[str, int]] = {
    _ALPHA_POOL_STAGE_ACCEPTED: 3,
    _ALPHA_POOL_STAGE_EVALUATING: 2,
    _ALPHA_POOL_STAGE_FAULT: 1,
    _ALPHA_POOL_STAGE_REJECTED: 0,
}
_ALPHA_POOL_QUERY_FIELDS: Final[tuple[str, ...]] = (
    _ALPHA_FIELD_NAME,
    _ALPHA_FIELD_ID,
    _ALPHA_FIELD_ALPHA_ID,
    _ALPHA_FIELD_SLUG,
    _ALPHA_FIELD_STRATEGY,
    _ALPHA_FIELD_FAMILY,
)
_ALPHA_POOL_CREATED_TOP_FIELDS: Final[tuple[str, ...]] = (
    _ALPHA_FIELD_CREATED_AT,
    _ALPHA_FIELD_ADDED_AT,
    _ALPHA_FIELD_WRITTEN_AT,
    _ALPHA_FIELD_TS,
)
_ALPHA_POOL_CREATED_METRIC_FIELDS: Final[tuple[str, ...]] = (
    _ALPHA_FIELD_CREATED_AT,
    _ALPHA_FIELD_ADDED_AT,
)


def _alpha_pool_cursor_offset(cursor: str | None) -> int:
    if cursor is None or cursor == "":
        return 0
    try:
        offset = int(cursor)
    except (TypeError, ValueError):
        raise ValueError("cursor must be an integer offset")
    if offset < 0:
        raise ValueError("cursor must be non-negative")
    return offset


def _alpha_pool_sort_value(alpha: dict[str, Any], sort: str) -> Any:
    metrics = alpha.get(_ALPHA_FIELD_METRICS)
    metrics = metrics if isinstance(metrics, dict) else {}
    if sort == _ALPHA_POOL_SORT_STAGE:
        return str(
            alpha.get(_ALPHA_FIELD_DERIVED_STATUS) or alpha.get(_ALPHA_FIELD_POOL_STATUS) or ""
        )
    if sort == _ALPHA_POOL_SORT_CREATED:
        return _alpha_pool_created_value(alpha)
    if sort == _ALPHA_POOL_SORT_NAME:
        return str(alpha.get(_ALPHA_FIELD_NAME) or alpha.get(_ALPHA_FIELD_ID) or "").lower()
    if sort == _ALPHA_POOL_SORT_IC:
        return _alpha_pool_ic_value(alpha)
    if sort == _ALPHA_POOL_SORT_IR:
        return _alpha_pool_ir_value(alpha)
    if sort == _ALPHA_POOL_SORT_RESID_IC:
        return _alpha_pool_resid_ic_value(alpha)
    if sort == _ALPHA_POOL_SORT_MDD:
        return _alpha_pool_mdd_value(alpha)
    if sort == _ALPHA_POOL_SORT_OOS_SHARPE:
        return _alpha_pool_oos_sharpe_value(alpha)
    return (
        _stage_sort_rank(str(alpha.get(_ALPHA_FIELD_DERIVED_STATUS) or "")),
        _numeric_sort_value(
            metrics.get(_ALPHA_METRIC_PEAK_IC)
            if metrics.get(_ALPHA_METRIC_PEAK_IC) is not None
            else alpha.get(_ALPHA_METRIC_PEAK_IC)
        ),
        _alpha_pool_created_sort_key(alpha, reverse=True),
    )


def _numeric_sort_value(value: Any) -> float:
    if isinstance(value, str):
        value = value.strip().removeprefix("+").removesuffix("%")
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return float("-inf")
    if math.isnan(numeric) or math.isinf(numeric):
        return float("-inf")
    return numeric


def _first_present_numeric(*values: Any) -> float:
    for value in values:
        numeric = _numeric_sort_value(value)
        if numeric != float("-inf"):
            return numeric
    return float("-inf")


def _alpha_pool_mapping(alpha: dict[str, Any], field: str) -> dict[str, Any]:
    value = alpha.get(field)
    return value if isinstance(value, dict) else {}


def _first_alpha_pool_value(source: dict[str, Any], fields: tuple[str, ...]) -> Any:
    for field in fields:
        value = source.get(field)
        if value is not None:
            return value
    return None


def _alpha_pool_ic_value(alpha: dict[str, Any]) -> float:
    metrics = _alpha_pool_mapping(alpha, _ALPHA_FIELD_METRICS)
    backtest_metrics = _alpha_pool_mapping(alpha, _ALPHA_FIELD_BACKTEST_METRICS)
    is_metrics = _alpha_pool_mapping(alpha, _ALPHA_FIELD_IS_METRICS)
    return _first_present_numeric(
        alpha.get(_ALPHA_METRIC_PEAK_IC),
        alpha.get(_ALPHA_METRIC_IC_FIELD),
        alpha.get(_ALPHA_METRIC_IS_PEAK_IC),
        metrics.get(_ALPHA_METRIC_PEAK_IC),
        metrics.get(_ALPHA_METRIC_IC_FIELD),
        metrics.get(_ALPHA_METRIC_IS_PEAK_IC),
        backtest_metrics.get(_ALPHA_METRIC_PEAK_IC),
        backtest_metrics.get(_ALPHA_METRIC_IC_FIELD),
        backtest_metrics.get(_ALPHA_METRIC_IS_PEAK_IC),
        is_metrics.get(_ALPHA_METRIC_PEAK_IC),
        is_metrics.get(_ALPHA_METRIC_IC_FIELD),
        is_metrics.get(_ALPHA_METRIC_MEAN_IC),
    )


def _alpha_pool_ir_value(alpha: dict[str, Any]) -> float:
    metrics = _alpha_pool_mapping(alpha, _ALPHA_FIELD_METRICS)
    backtest_metrics = _alpha_pool_mapping(alpha, _ALPHA_FIELD_BACKTEST_METRICS)
    is_metrics = _alpha_pool_mapping(alpha, _ALPHA_FIELD_IS_METRICS)
    return _first_present_numeric(
        alpha.get(_ALPHA_METRIC_PEAK_IR),
        alpha.get(_ALPHA_METRIC_IR_FIELD),
        alpha.get(_ALPHA_METRIC_IS_PEAK_IR),
        metrics.get(_ALPHA_METRIC_PEAK_IR),
        metrics.get(_ALPHA_METRIC_IR_FIELD),
        metrics.get(_ALPHA_METRIC_IS_PEAK_IR),
        backtest_metrics.get(_ALPHA_METRIC_PEAK_IR),
        backtest_metrics.get(_ALPHA_METRIC_IR_FIELD),
        backtest_metrics.get(_ALPHA_METRIC_IS_PEAK_IR),
        is_metrics.get(_ALPHA_METRIC_PEAK_IR),
        is_metrics.get(_ALPHA_METRIC_IR_FIELD),
    )


def _alpha_pool_resid_ic_value(alpha: dict[str, Any]) -> float:
    metrics = _alpha_pool_mapping(alpha, _ALPHA_FIELD_METRICS)
    backtest_metrics = _alpha_pool_mapping(alpha, _ALPHA_FIELD_BACKTEST_METRICS)
    is_metrics = _alpha_pool_mapping(alpha, _ALPHA_FIELD_IS_METRICS)
    return _first_present_numeric(
        alpha.get(_ALPHA_METRIC_RESIDUAL_IC),
        alpha.get(_ALPHA_METRIC_RESID_IC_FIELD),
        alpha.get(_ALPHA_METRIC_IS_RESIDUAL_IC),
        metrics.get(_ALPHA_METRIC_RESIDUAL_IC),
        metrics.get(_ALPHA_METRIC_RESID_IC_FIELD),
        metrics.get(_ALPHA_METRIC_IS_RESIDUAL_IC),
        backtest_metrics.get(_ALPHA_METRIC_RESIDUAL_IC),
        backtest_metrics.get(_ALPHA_METRIC_RESID_IC_FIELD),
        backtest_metrics.get(_ALPHA_METRIC_IS_RESIDUAL_IC),
        is_metrics.get(_ALPHA_METRIC_RESIDUAL_IC),
        is_metrics.get(_ALPHA_METRIC_RESID_IC_FIELD),
    )


def _alpha_pool_mdd_value(alpha: dict[str, Any]) -> float:
    metrics = _alpha_pool_mapping(alpha, _ALPHA_FIELD_METRICS)
    backtest_metrics = _alpha_pool_mapping(alpha, _ALPHA_FIELD_BACKTEST_METRICS)
    oos_metrics = _alpha_pool_mapping(alpha, _ALPHA_FIELD_OOS_METRICS)
    is_metrics = _alpha_pool_mapping(alpha, _ALPHA_FIELD_IS_METRICS)
    return _first_present_numeric(
        alpha.get(_ALPHA_METRIC_OOS_MAX_DD_FIELD),
        alpha.get(_ALPHA_METRIC_MAX_DRAWDOWN_FIELD),
        alpha.get(_ALPHA_METRIC_MAX_DD_FIELD),
        metrics.get(_ALPHA_METRIC_OOS_MAX_DD_FIELD),
        metrics.get(_ALPHA_METRIC_MAX_DRAWDOWN_FIELD),
        metrics.get(_ALPHA_METRIC_MAX_DD_FIELD),
        metrics.get(_ALPHA_METRIC_MAX_DD_PCT_FIELD),
        backtest_metrics.get(_ALPHA_METRIC_OOS_MAX_DD_FIELD),
        backtest_metrics.get(_ALPHA_METRIC_MAX_DRAWDOWN_FIELD),
        backtest_metrics.get(_ALPHA_METRIC_MAX_DD_FIELD),
        backtest_metrics.get(_ALPHA_METRIC_MAX_DD_PCT_FIELD),
        oos_metrics.get(_ALPHA_METRIC_MAX_DRAWDOWN_FIELD),
        oos_metrics.get(_ALPHA_METRIC_MAX_DD_FIELD),
        oos_metrics.get(_ALPHA_METRIC_MAX_DD_PCT_FIELD),
        is_metrics.get(_ALPHA_METRIC_MAX_DRAWDOWN_FIELD),
        is_metrics.get(_ALPHA_METRIC_MAX_DD_FIELD),
        is_metrics.get(_ALPHA_METRIC_MAX_DD_PCT_FIELD),
    )


def _alpha_pool_oos_sharpe_value(alpha: dict[str, Any]) -> float:
    metrics = _alpha_pool_mapping(alpha, _ALPHA_FIELD_METRICS)
    backtest_metrics = _alpha_pool_mapping(alpha, _ALPHA_FIELD_BACKTEST_METRICS)
    oos_metrics = _alpha_pool_mapping(alpha, _ALPHA_FIELD_OOS_METRICS)
    return _first_present_numeric(
        alpha.get(_ALPHA_METRIC_OOS_SHARPE_FIELD),
        metrics.get(_ALPHA_METRIC_OOS_SHARPE_FIELD),
        backtest_metrics.get(_ALPHA_METRIC_OOS_SHARPE_FIELD),
        oos_metrics.get(_ALPHA_METRIC_SHARPE_FIELD),
    )


_ALPHA_POOL_ISO_TS_RE: Final[re.Pattern[str]] = re.compile(
    r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?Z?)?"
)


def _normalise_alpha_pool_timestamp(raw: Any) -> str:
    if raw is None:
        return ""
    text = str(raw).strip()
    if not text:
        return ""
    match = _ALPHA_POOL_ISO_TS_RE.match(text)
    return match.group(0) if match else text


def _alpha_pool_created_value(alpha: dict[str, Any]) -> str:
    metrics = _alpha_pool_mapping(alpha, _ALPHA_FIELD_METRICS)
    backtest_metrics = _alpha_pool_mapping(alpha, _ALPHA_FIELD_BACKTEST_METRICS)
    return _normalise_alpha_pool_timestamp(
        _first_alpha_pool_value(alpha, _ALPHA_POOL_CREATED_TOP_FIELDS)
        or _first_alpha_pool_value(metrics, _ALPHA_POOL_CREATED_METRIC_FIELDS)
        or backtest_metrics.get(_ALPHA_FIELD_CREATED_AT)
        or alpha.get(_ALPHA_FIELD_LAST_UPDATE)
    )


def _alpha_pool_created_sort_key(alpha: dict[str, Any], *, reverse: bool) -> tuple[bool, str]:
    created = _alpha_pool_created_value(alpha)
    if reverse:
        return created != "", created
    return created == "", created


def _alpha_pool_quality_sort_value(alpha: dict[str, Any], *, reverse: bool) -> Any:
    metrics = _alpha_pool_mapping(alpha, _ALPHA_FIELD_METRICS)
    return (
        _stage_sort_rank(str(alpha.get(_ALPHA_FIELD_DERIVED_STATUS) or "")),
        _numeric_sort_value(
            metrics.get(_ALPHA_METRIC_PEAK_IC)
            if metrics.get(_ALPHA_METRIC_PEAK_IC) is not None
            else alpha.get(_ALPHA_METRIC_PEAK_IC)
        ),
        _alpha_pool_created_sort_key(alpha, reverse=reverse),
    )


def _stage_sort_rank(stage: str) -> int:
    return _ALPHA_POOL_STAGE_SORT_RANK.get(stage, -1)


def _alpha_pool_table_row(alpha: dict[str, Any]) -> dict[str, Any]:
    row = dict(alpha)
    metrics = row.get(_ALPHA_FIELD_METRICS)
    if isinstance(metrics, dict):
        row[_ALPHA_FIELD_METRICS] = {
            key: value
            for key, value in metrics.items()
            if key not in _ALPHA_POOL_HEAVY_METRIC_FIELDS
        }
    for key in _ALPHA_POOL_HEAVY_METRIC_FIELDS:
        row.pop(key, None)
    return row


def _window_alpha_pool_payload(
    payload: dict[str, Any],
    *,
    limit: int,
    cursor: str | None,
    sort: str,
    stage: str | None,
    q: str | None,
    worldview_id: str,
) -> dict[str, Any]:
    offset = _alpha_pool_cursor_offset(cursor)
    alphas = list(payload.get("alphas") or [])
    summary = _build_summary(alphas)
    if stage and stage != _ALPHA_POOL_STAGE_ALL:
        if stage not in _CANONICAL_POOL_STATUSES:
            raise ValueError("stage must be one of all, accepted, rejected, evaluating, fault")
        if stage == _ALPHA_POOL_STAGE_REJECTED:
            alphas = [
                alpha
                for alpha in alphas
                if alpha.get(_ALPHA_FIELD_DERIVED_STATUS) in _ALPHA_POOL_REJECTED_FILTER_STAGES
            ]
        else:
            alphas = [alpha for alpha in alphas if alpha.get(_ALPHA_FIELD_DERIVED_STATUS) == stage]
    query = (q or "").strip().lower()
    if query:
        alphas = [alpha for alpha in alphas if _alpha_pool_row_matches_query(alpha, query)]
    reverse = not sort.startswith("-")
    sort_key = sort[1:] if sort.startswith("-") else sort
    if sort_key not in _ALPHA_POOL_ALLOWED_SORTS:
        raise ValueError(
            "sort must be one of quality, name, stage, created, ic, ir, "
            "resid_ic, mdd, oos_sharpe"
        )
    if sort_key == _ALPHA_POOL_SORT_CREATED:
        if reverse:
            alphas.sort(
                key=lambda alpha: _alpha_pool_created_sort_key(alpha, reverse=True),
                reverse=True,
            )
        else:
            alphas.sort(key=lambda alpha: _alpha_pool_created_sort_key(alpha, reverse=False))
    elif sort_key == _ALPHA_POOL_SORT_QUALITY:
        alphas.sort(
            key=lambda alpha: _alpha_pool_quality_sort_value(alpha, reverse=reverse),
            reverse=reverse,
        )
    else:
        alphas.sort(key=lambda alpha: _alpha_pool_sort_value(alpha, sort_key), reverse=reverse)
    window = [_alpha_pool_table_row(alpha) for alpha in alphas[offset : offset + limit]]
    next_offset = offset + len(window)
    out = dict(payload)
    out["alphas"] = window
    out["summary"] = summary
    out["page"] = {
        "limit": limit,
        "cursor": cursor,
        "next_cursor": str(next_offset) if next_offset < len(alphas) else None,
        "returned": len(window),
        "total": len(alphas),
        "sort": sort,
        "stage": stage or _ALPHA_POOL_STAGE_ALL,
        "q": q or "",
        "worldview_id": worldview_id,
    }
    return out


def _alpha_pool_row_matches_query(alpha: dict[str, Any], query: str) -> bool:
    normalized_query = query.replace("_", " ")
    for value in (
        *[alpha.get(field) for field in _ALPHA_POOL_QUERY_FIELDS],
        _alpha_campaign_id(alpha),
    ):
        if value is None:
            continue
        text = str(value).lower()
        normalized_text = text.replace("_", " ")
        family_text = normalized_text.split(".")[-1]
        if (
            query in text
            or query in normalized_text
            or normalized_query in normalized_text
            or normalized_query in family_text
        ):
            return True
    return False


def _merged_alpha_row(
    alpha_id: str,
    signal: dict[str, Any],
    entry: Optional[dict[str, Any]],
    worldview_id: str,
    criteria: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Merge one signal row (+ its thin pool-cache entry) and lazy-heal its status.

    Single owner for the merge-and-heal step that ``_assemble_alpha_pool_payload``
    runs per alpha and that ``_find_alpha_pool_entry_row`` needs for exactly one
    alpha. Extracted rather than copied: a second, drifting copy of the lazy-heal
    rules is how a drill-down starts disagreeing with the listing about an
    alpha's status.

    ``entry`` is the pool-cache projection when the caller has one, ``None`` on
    the cold-cache and single-row paths. Returns ``(merged_row, healed)``;
    ``healed`` is True when a durable ``pool_status`` write was issued, so the
    caller can invalidate the pool cache once for the whole batch.
    """
    merged: dict[str, Any] = {}
    merged.update(signal)
    if entry is not None:
        merged.update({k: v for k, v in entry.items() if v is not None})
    # Flatten metrics sub-dict into top-level fields.
    metrics_sub = _alpha_metrics_for_classification(signal)
    for k, v in metrics_sub.items():
        if k not in merged:
            merged[k] = v
    merged["id"] = alpha_id
    merged["worldview_id"] = worldview_id
    # Recompute status from the merged result — the signal file may already
    # carry the correct pool_status even when the thin pool cache entry doesn't
    # (e.g. cache written before the pool_status field was standardised).
    status = merged.get("pool_status") or PoolStatus.EVALUATING
    merged["pool_status"] = status
    healed = False
    # Lazy-heal never-classified rows. Do not silently mass-demote
    # accepted rows on a read path when older campaigns lack newer
    # criteria fields; explicit reclassification owns that data action.
    if status == PoolStatus.EVALUATING:
        correct = (
            classify_alpha(metrics_for_alpha_classification(metrics_sub), criteria)
            if metrics_sub
            else PoolStatus.EVALUATING
        )
        if correct != status:
            _set_signal_pool_status(alpha_id, correct, worldview_id=worldview_id)
            status = correct
            merged["pool_status"] = correct
            healed = True
    if _is_dangling_alpha_evaluation(merged):
        _set_signal_pool_status(alpha_id, PoolStatus.FAULT, worldview_id=worldview_id)
        merged["pool_status"] = PoolStatus.FAULT
        merged["fault_reason"] = _alpha_fault_reason(merged)
        healed = True
    return merged, healed


def _assemble_alpha_pool_payload(active_wv_id: str, user_id: str) -> dict[str, Any]:
    """Build an alpha-pool response payload for a worldview.

    ADR-015 (new arch): first tries to read from the in-memory pool cache
    built by ``_load_worldview_pool_cache`` (a TTL-cached projection over
    ``SignalDAO.query_by_worldview``, invalidated on every metrics write by
    ``_rebuild_pool_cache`` — no on-disk ``alpha-pool.json`` file is written
    or read; the cache is process-memory only); each cache entry is joined
    with its ``signals/{id}.json`` file for full metrics. Falls back to
    deriving membership directly from ``SignalDAO.query_by_worldview`` (the
    same correctly-paginated source the pool cache itself reads) when the
    pool cache is empty — never from ``alpha_membership`` on the worldview
    detail record, which ``_save_wv_item`` permanently strips per ADR-015.

    Returns a dict with keys: alphas, summary, worldview_id.
    """
    # --- ADR-015 path: read from pool cache + signal files ---
    # H1: user_id threaded through so pool_membership resolves THIS caller's
    # own max_pool_correlation, not a first-admin default (ADR-167).
    pool_cache: list[dict] = _load_worldview_pool_cache(active_wv_id, user_id=user_id)
    if pool_cache:
        raw_alphas: list[dict] = []
        # Load worldview criteria once; used for lazy-heal of stale pool_status.
        _wv_detail_cache: dict[str, Any] | None = _load_worldview_detail(
            active_wv_id, user_id=user_id
        )
        _wv_criteria: dict[str, Any] = (_wv_detail_cache or {}).get(
            "alpha_criteria"
        ) or DEFAULT_ALPHA_CRITERIA
        _stale_reclassified = False
        # ADR-015 N+1 fix: bulk-fetch every non-rejected signal in a single
        # ``BatchGetItem`` (or one local-file loop) instead of issuing one
        # ``get_item`` per alpha.  The original loop took ~26 s on the
        # 92-alpha pool because each signal load was a separate DynamoDB
        # round-trip.  We compute the wanted ids first, do one batch read,
        # then iterate the pool cache and pluck signals from the dict.
        _wanted_ids: list[str] = [
            entry["id"] for entry in pool_cache if isinstance(entry, dict) and entry.get("id")
        ]
        _signals_by_id: dict[str, dict | None] = _load_alpha_signals_batch(
            _wanted_ids, wv_id=active_wv_id
        )
        for entry in pool_cache:
            alpha_id = entry.get("id")
            if not alpha_id:
                continue
            # Signals live at users/{admin_user_id}/worldview-<wv_id>/signals/
            # after the per-worldview migration.
            signal = _signals_by_id.get(alpha_id) or {}
            merged, healed = _merged_alpha_row(alpha_id, signal, entry, active_wv_id, _wv_criteria)
            _stale_reclassified = _stale_reclassified or healed
            raw_alphas.append(merged)

        if _stale_reclassified:
            _rebuild_pool_cache(active_wv_id)

        alphas = _enrich_alpha_pool_entries(raw_alphas)
        return {
            "alphas": alphas,
            "summary": _build_summary(alphas),
            "worldview_id": active_wv_id,
        }

    # --- Legacy fallback: pool cache came back empty. Derive membership
    # directly from the signal DAO. ``alpha_membership`` is permanently
    # stripped off the worldview detail record by ``_save_wv_item`` (ADR-015 —
    # signal files own membership now), so reading it here would always
    # silently produce count:0 even when the worldview has real, current
    # pool rows. ``SignalDAO.query_by_worldview`` is the same
    # correctly-paginated source ``_load_worldview_pool_cache`` itself reads
    # from, so this fallback is functionally a cold-cache re-read, not a
    # structurally-broken path. ---
    detail = _load_worldview_detail(active_wv_id, user_id=user_id)
    if detail is None:
        return {"alphas": [], "summary": _build_summary([]), "worldview_id": active_wv_id}

    signals: list[dict[str, Any]] = _get_signal_dao().query_by_worldview(active_wv_id) or []
    raw_alphas = []

    _lg_criteria: dict[str, Any] = (detail or {}).get("alpha_criteria") or DEFAULT_ALPHA_CRITERIA
    _lg_stale = False
    for signal in signals:
        if not isinstance(signal, dict):
            continue
        alpha_id = signal.get("id") or signal.get("alpha_id")
        if not alpha_id:
            continue
        status = signal.get("pool_status") or PoolStatus.EVALUATING
        # Skip fully rejected entries from the main table lists (same as legacy).
        if status == PoolStatus.REJECTED:
            continue
        merged, healed = _merged_alpha_row(alpha_id, signal, None, active_wv_id, _lg_criteria)
        _lg_stale = _lg_stale or healed
        raw_alphas.append(merged)

    if _lg_stale:
        _rebuild_pool_cache(active_wv_id)

    alphas = _enrich_alpha_pool_entries(raw_alphas)
    return {
        "alphas": alphas,
        "summary": _build_summary(alphas),
        "worldview_id": active_wv_id,
    }


def _get_alpha_pool_for_user(worldview_id: str, caller_user_id: str) -> dict:
    """Assemble the alpha-pool payload for an explicitly requested worldview.

    ``worldview_id`` is required: the caller (the HTTP endpoint) must validate
    it and reject a missing value with a 400 before reaching here. There is no
    "first worldview" fallback — silently picking a worldview the caller did not
    ask for masks misconfiguration and returns data for the wrong worldview.

    ``caller_user_id`` scopes worldview-index and worldview-detail reads; pool/signal
    DAO writes during lazy-heal always run as admin (system-level operation).

    Cached for ``ALPHA_POOL_CACHE_TTL`` seconds (spec AC 10) under a
    per-(worldview, user) key so the Fork-strategy / ML training drawer flow
    no longer rebuilds the 1.2 MB payload on every open. Write paths that
    mutate pool membership invalidate via ``_invalidate_cache_prefix("alpha_pool:")``.
    """
    cache_key = "alpha_pool:" + worldview_id + ":" + caller_user_id

    def _build() -> dict:
        return _assemble_alpha_pool_payload(worldview_id, user_id=caller_user_id)

    return _cached(cache_key, ALPHA_POOL_CACHE_TTL, _build)


def _find_alpha_pool_entry_row(
    worldview_id: str, alpha_id: str, caller_user_id: str
) -> dict[str, Any] | None:
    """Look up one alpha-pool row by id, independent of quality ranking or pool size.

    Reads exactly one signal record (ADR-205). It used to assemble the entire
    worldview payload and scan it for a single id, which meant a drill-down
    inherited the full pool load — including, before ADR-205, the O(N^2)
    correlation walk — and timed out for the same reason the listing did. The
    documented invariant is unchanged and now literally true: the result is
    independent of quality ranking and of pool size, unlike the paginated
    ``/api/alpha-pool`` table view which caps at ``limit`` by quality rank.

    Returns ``None`` when the worldview has no signal row for ``alpha_id``.
    """
    signal = _get_signal_dao().get(worldview_id, alpha_id)
    if signal is None:
        return None
    detail = _load_worldview_detail(worldview_id, user_id=caller_user_id)
    criteria: dict[str, Any] = (detail or {}).get("alpha_criteria") or DEFAULT_ALPHA_CRITERIA
    merged, healed = _merged_alpha_row(alpha_id, signal, None, worldview_id, criteria)
    if healed:
        _rebuild_pool_cache(worldview_id)
    # Membership is pool-relative, so it comes from the same overlay the
    # listing merges (ADR-205) rather than from a per-request correlation
    # walk. Absent overlay row -> fields omitted, the established tri-state.
    info = _pool_membership_overlay(worldview_id, caller_user_id).get(alpha_id)
    if info is not None:
        merged["pool_membership"] = info["pool_membership"]
        reason = info.get("pool_membership_reason")
        if reason is not None:
            merged["pool_membership_reason"] = reason
        conflict_member = info.get("pool_membership_conflict_member")
        if conflict_member is not None:
            merged["pool_membership_conflict_member"] = conflict_member
    enriched = _enrich_alpha_pool_entries([merged])
    if not enriched:
        return None
    return _alpha_pool_table_row(enriched[0])


# ---------------------------------------------------------------------------
# Job 1: Alpha Research Wall — /api/findings
# ---------------------------------------------------------------------------


@app.get("/api/findings")
async def get_findings():
    findings_path = (
        Path(__file__).resolve().parent.parent / "docs" / "strategies" / "wiki" / "findings.tsv"
    )
    if not findings_path.exists():
        logger.warning("Findings file not found: %s", findings_path)
        return {"findings": [], "count": 0, "accepted": 0}
    try:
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
                        "oos_pass": row.get("oos_pass", ""),
                        "complexity": row.get("complexity", ""),
                        "date": row.get("date", ""),
                        "lesson": row.get("lesson", ""),
                    }
                )
        accepted = sum(1 for r in rows if r["verdict"] == "ALPHA_ACCEPTED")
        return {"findings": rows, "count": len(rows), "accepted": accepted}
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        logger.exception("Failed to read findings file %s: %s", findings_path, exc)
        return {"findings": [], "count": 0, "accepted": 0}


# ---------------------------------------------------------------------------
# Job 2: Live P&L — /api/portfolio/pnl
#
# The ``/ws/pnl`` websocket that used to live here was deleted in ADR-161: it
# called ``websocket.accept()`` before any authentication, and HTTP middleware
# (edge-origin verification included) never runs for websocket scopes, so it
# streamed every tenant's P&L to any connection. Its only client component was
# removed from the UI before that.
# ---------------------------------------------------------------------------


# A decimal literal, for the numeric-STRING equity/ts values engine status files
# carry ("10125.50"). Matching before converting keeps the parse deterministic —
# no try/except around a conversion that a regex can decide (CLAUDE.md).
_NUMERIC_LITERAL_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")


def _as_decimal_or_none(value: Any) -> Optional[Decimal]:
    """Return ``value`` as an exact ``Decimal``, or ``None`` when it is not numeric.

    Accepts ``int``/``float`` (through ``str`` so float imprecision is not
    inherited) and numeric strings, which is what engine ``status.json`` files
    actually write. ``bool`` is rejected: it is an ``int`` subclass and an
    equity of ``True`` is a bug, not the number 1.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    if isinstance(value, str) and _NUMERIC_LITERAL_RE.match(value.strip()):
        return Decimal(value.strip())
    return None


def _normalize_equity_points(history: Any) -> list[tuple[int, Decimal]]:
    """Parse an engine's raw ``equity_history`` into sorted ``(ts, equity)`` points.

    Engines append ``{"ts": <epoch seconds>, "equity": <number>}`` each bar; the
    values arrive as numbers from the in-memory registry and as numeric strings
    from an engine's on-disk ``status.json``. Malformed points are skipped,
    exactly as every prior reader of this field did — the shape is
    engine-produced, and a partial curve is the historical behaviour rather than
    a new silent default.

    THE one normalizer for this field on the aggregate path: both
    :func:`_get_pnl_snapshot` and :func:`_dashboard_equity_curve_from_engines`
    parse through here, so the two surfaces cannot drift apart.
    """
    points: list[tuple[int, Decimal]] = []
    if not isinstance(history, list):
        return points
    for point in history:
        if not isinstance(point, dict):
            continue
        ts = _as_decimal_or_none(point.get("ts"))
        equity = _as_decimal_or_none(point.get("equity"))
        if ts is None or equity is None:
            continue
        points.append((int(ts), equity))
    points.sort(key=lambda item: item[0])
    return points


def _merge_equity_curves(curves: list[list[tuple[int, Decimal]]]) -> list[tuple[int, Decimal]]:
    """Sum several engines' equity curves onto the union of their timestamps.

    At each timestamp in the sorted union, every engine contributes its
    last-known equity at or before that timestamp; an engine contributes
    nothing before its own first point (it did not exist yet). The result is
    deterministic and independent of the input order, and for a single curve it
    is the identity function — which is what keeps a one-engine caller's
    numbers exactly what they were before aggregation replaced "first engine
    found" (ADR-161).
    """
    non_empty = [curve for curve in curves if curve]
    if not non_empty:
        return []
    timestamps = sorted({ts for curve in non_empty for ts, _ in curve})
    cursors = [0] * len(non_empty)
    last_known: list[Optional[Decimal]] = [None] * len(non_empty)
    merged: list[tuple[int, Decimal]] = []
    for ts in timestamps:
        total = Decimal("0")
        for idx, curve in enumerate(non_empty):
            while cursors[idx] < len(curve) and curve[cursors[idx]][0] <= ts:
                last_known[idx] = curve[cursors[idx]][1]
                cursors[idx] += 1
            known = last_known[idx]
            if known is not None:
                total += known
        merged.append((ts, total))
    return merged


def _get_pnl_snapshot(caller_user_id: str) -> dict:
    """Build the P&L payload by summing the CALLER'S OWN paper engines.

    Strictly owner-scoped via ``engines_owned_by`` — never ``_engines_visible_to``,
    which is admin-widened and would report the whole platform's equity as an
    admin's personal P&L (ADR-161). This replaced a "first engine found across
    every tenant" read that served one arbitrary tenant's book to every caller.
    """
    equity = Decimal("0")
    initial = Decimal("0")
    curves: list[list[tuple[int, Decimal]]] = []
    has_data = False
    for _engine_id, engine_state in engine_registry.engines_owned_by(caller_user_id):
        portfolio = engine_state.get("portfolio")
        if portfolio is None:
            continue
        has_data = True
        engine_equity = Decimal(str(portfolio.get("equity", 0)))
        equity += engine_equity
        initial += Decimal(str(portfolio.get("initial_capital", engine_equity)))
        curves.append(_normalize_equity_points(engine_state.get("equity_history")))
    pnl_today = equity - initial
    pnl_pct = (pnl_today / initial * PCT_SCALE) if initial else Decimal("0")
    return {
        "equity": float(equity),
        "pnl_today": float(round(pnl_today, 2)),
        "pnl_pct": float(round(pnl_pct, 4)),
        "equity_history": [
            {"ts": ts, "equity": float(value)} for ts, value in _merge_equity_curves(curves)
        ],
        "has_data": has_data,
    }


# ---------------------------------------------------------------------------
# Job 3: One-Click Promote — /api/backtests/{job_id}/promote
# ---------------------------------------------------------------------------

MIN_PROMOTE_SHARPE = 1.0


# ---------------------------------------------------------------------------
# Job 5: Strategy Health — /api/strategies/health
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Job B1: Portfolio Context — /api/portfolio/context
# ---------------------------------------------------------------------------


def _get_portfolio_context(caller_user_id: str) -> dict:
    """Build a portfolio context summary from the CALLER'S OWN paper engines.

    Strictly owner-scoped via ``engines_owned_by`` (ADR-161): this previously
    iterated every tenant's engines, so ``total_equity``, ``daily_pnl``,
    ``open_positions``, the health histogram and ``top_strategy`` were all
    platform-wide. ``top_strategy`` is now the caller's own best strategy,
    which is what the field was always meant to report.
    """
    total_equity = Decimal("0")
    daily_pnl = Decimal("0")
    active_strategies = 0
    open_positions = 0
    top_strategy: Optional[str] = None
    top_sharpe = -float("inf")
    last_signal_at: Optional[str] = None
    healthy = 0
    degraded = 0
    stale = 0

    for engine_id, engine in engine_registry.engines_owned_by(caller_user_id):
        strategy_id = engine.get("strategy_id", engine_id)
        status = engine.get("status", "unknown")
        if status == "running":
            active_strategies += 1

        portfolio = engine.get("portfolio")
        if portfolio is not None:
            equity = Decimal(str(portfolio.get("equity", 0)))
            initial = Decimal(str(portfolio.get("initial_capital", equity)))
            total_equity += equity
            daily_pnl += equity - initial
            positions = portfolio.get("positions")
            if isinstance(positions, (list, dict)):
                open_positions += len(positions)

        rolling_sharpe = engine.get("sharpe", 0.0)
        if rolling_sharpe > top_sharpe:
            top_sharpe = rolling_sharpe
            top_strategy = strategy_id

        created_str = engine.get("created_at")
        sig_at = None
        if created_str:
            try:
                sig_at = datetime.datetime.fromisoformat(created_str)
                sig_at = sig_at.astimezone(datetime.timezone.utc)
            except (ValueError, TypeError):
                sig_at = None

        if sig_at and (last_signal_at is None or sig_at.isoformat() > last_signal_at):
            last_signal_at = sig_at.isoformat()

        win_rate = engine.get("win_rate", 0.0)
        trade_count = engine.get("num_trades", 0) or 0
        score = compute_health_score(rolling_sharpe, win_rate, sig_at)
        label = health_label(score, sig_at, rolling_sharpe, win_rate, trade_count)
        if label == "HEALTHY":
            healthy += 1
        elif label == "DEGRADED":
            degraded += 1
        else:
            # WARMING_UP folds into stale for the summary card so the
            # top-level chart stays a 3-way split; the granular label is
            # still surfaced in the per-strategy detail view.
            stale += 1

    return {
        "active_strategies": active_strategies,
        "total_equity": float(round(total_equity, 2)),
        "daily_pnl": float(round(daily_pnl, 2)),
        "top_strategy": top_strategy,
        "open_positions": open_positions,
        "last_signal_at": last_signal_at,
        "health_summary": {"healthy": healthy, "degraded": degraded, "stale": stale},
    }


# ---------------------------------------------------------------------------
# Dashboard snapshot — /api/dashboard/snapshot
#
# Single read-time aggregator that powers DashboardView.jsx. Every field is
# derived from in-memory state (paper engines, backtest jobs, ML jobs); when
# nothing is wired up the response is a well-formed empty envelope so the
# UI renders empty states (never fake data).
# ---------------------------------------------------------------------------


def _read_engine_status(engine_id: str) -> Optional[dict]:
    """Return engine status when an injected/local engine status file exists.

    Runtime persistence is DynamoDB-backed, but active local development engines
    can still write ephemeral status snapshots under ``RIVUS_DATA_ROOT``.
    """
    status_path = get_database_dir() / "engines" / engine_id / "status.json"
    try:
        mtime = status_path.stat().st_mtime
        if time.time() - mtime > 300:
            return None
        with open(status_path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _dashboard_float(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _dashboard_status_metric(status: dict, *keys: str) -> Optional[float]:
    for key in keys:
        value = _dashboard_float(status.get(key))
        if value is not None:
            return value
    return None


def _dashboard_equity_curve_from_engines(caller_user_id: str) -> list[dict]:
    """Merge equity history across the CALLER'S OWN fresh engine status snapshots.

    Owner-scoped via ``engines_owned_by`` (ADR-161), and a real timestamp-union
    merge rather than the previous "first engine with any history wins" — which
    was both cross-tenant and nondeterministic in dict-insertion order.

    Filtering the engine-id set by owner is the whole ownership check: the
    status files these ids name live under the engine's own directory, so an id
    the caller does not own is never read.
    """
    curves = [
        _normalize_equity_points((_read_engine_status(engine_id) or {}).get("equity_history"))
        for engine_id, _engine in engine_registry.engines_owned_by(caller_user_id)
    ]
    merged: list[dict] = []
    for ts, value in _merge_equity_curves(curves):
        try:
            date_str = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).isoformat()
        except (ValueError, OSError, OverflowError):
            date_str = str(ts)
        merged.append({"date": date_str, "value": float(value)})
    return merged


def _dashboard_kpis_from_engines(caller_user_id: str) -> dict:
    """Aggregate live P&L counters over the CALLER'S OWN engine status snapshots.

    Owner-scoped via ``engines_owned_by`` (ADR-161) — these sums previously ran
    across every tenant's engines.
    """
    total_pnl = Decimal("0")
    daily_pnl = Decimal("0")
    sharpe_values: list[float] = []
    max_dd_values: list[float] = []
    for engine_id, _engine in engine_registry.engines_owned_by(caller_user_id):
        status = _read_engine_status(engine_id)
        if not status:
            continue
        equity = Decimal(str(status.get("equity", 0)))
        initial = Decimal(str(status.get("initial_capital", equity)))
        pnl = equity - initial
        total_pnl += pnl
        daily_pnl += pnl

        sharpe = _dashboard_status_metric(status, "sharpe", "rolling_sharpe", "rolling_30d_sharpe")
        if sharpe is not None:
            sharpe_values.append(sharpe)

        max_dd = _dashboard_status_metric(
            status,
            "max_dd",
            "max_drawdown",
            "max_drawdown_pct",
        )
        if max_dd is not None:
            max_dd_values.append(max_dd)

    sharpe = round(sum(sharpe_values) / len(sharpe_values), 4) if sharpe_values else None
    if not max_dd_values:
        max_dd = None
    elif any(value < 0 for value in max_dd_values):
        max_dd = min(max_dd_values)
    else:
        max_dd = max(max_dd_values)
    return {
        "total_pnl": float(round(total_pnl, 2)),
        "daily_pnl": float(round(daily_pnl, 2)),
        "sharpe": sharpe,
        "max_dd": max_dd,
    }


def _dashboard_positions_from_engines(caller_user_id: str) -> list:
    """Concatenate open positions across the CALLER'S OWN engine status snapshots.

    Owner-scoped via ``engines_owned_by`` (ADR-161), and every owned engine
    contributes rather than only the first one found — the previous read served
    one arbitrary tenant's positions to every caller. Ordered by ``engine_id``
    ascending, then each engine's own order, so the list is deterministic.

    Deliberately does NOT stamp an ``engine_id`` onto each position: that would
    change the response contract ``DashboardView.jsx`` reads.
    """
    positions: list = []
    for engine_id, _engine in engine_registry.engines_owned_by(caller_user_id):
        status = _read_engine_status(engine_id)
        if not status:
            continue
        positions.extend(status.get("positions") or [])
    return positions


def _dashboard_running_jobs(caller_user_id: str) -> list[dict]:
    """Combine the CALLER'S OWN running backtest + ML jobs into the
    `{id, name, status, pct}` shape consumed by RunningJobs.jsx.

    Ownership-filtered via ``_ownership_check_read``, same pattern as the
    backtest/ML job list endpoints (see e.g. server.py's
    ``_ownership_check_read(caller_user_id, job.get("user_id"))`` uses) —
    fixes RV-dashboard-running-jobs-cross-tenant-leak.
    """
    jobs: list[dict] = []
    for job_id, job in snapshot_backtest_jobs().items():
        if job.get("status") != "running":
            continue
        if not _ownership_check_read(caller_user_id, job.get("user_id")):
            continue
        jobs.append(
            {
                "id": job_id,
                "name": job.get("strategy_id", job_id),
                "status": "running",
                "pct": None,
                "kind": "backtest",
            }
        )
    for job_id, job in _ml_jobs.items():
        if job.get("status") != "running":
            continue
        if not _ownership_check_read(caller_user_id, job.get("user_id")):
            continue
        label = job.get("label_type") or job.get("phase") or "ml_train"
        jobs.append(
            {
                "id": job_id,
                "name": job.get("name") or f"ml_train · {label}",
                "status": "running",
                "pct": None,
                "kind": "ml_train",
            }
        )
    return jobs


# ---------------------------------------------------------------------------
# Job B2: Alert Center — /api/alerts
# ---------------------------------------------------------------------------


@app.post("/api/alerts", status_code=201)
async def post_alert(req: CreateAlertRequest):
    alert = {
        "id": uuid.uuid4().hex[:12],
        "type": req.type.value,
        "title": req.title,
        "body": req.body,
        "strategy_id": req.strategy_id,
        "ts": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "read": False,
    }
    _alerts.append(alert)
    if len(_alerts) > _MAX_ALERTS:
        _alerts.pop(0)
    _invalidate_cache("alerts")
    for q in _alert_queues:
        try:
            q.put_nowait(alert)
        except asyncio.QueueFull:
            pass
    return alert


@app.get("/api/alerts")
async def get_alerts():
    def _build():
        sorted_alerts = list(reversed(_alerts))
        unread = sum(1 for a in _alerts if not a.get("read"))
        return {"alerts": sorted_alerts, "unread_count": unread}

    return _cached("alerts", ALERTS_CACHE_TTL, _build)


@app.delete("/api/alerts/{alert_id}")
async def dismiss_alert(alert_id: str):
    for i, a in enumerate(_alerts):
        if a["id"] == alert_id:
            _alerts.pop(i)
            _invalidate_cache("alerts")
            return {"status": "ok"}
    raise HTTPException(status_code=404, detail="Alert not found")


@app.delete("/api/alerts")
async def clear_all_alerts():
    _alerts.clear()
    _invalidate_cache("alerts")
    return {"status": "ok"}


@app.get("/api/alerts/stream")
async def alert_stream():
    queue: asyncio.Queue = asyncio.Queue(maxsize=ALERT_QUEUE_MAXSIZE)
    _alert_queues.append(queue)

    async def event_generator():
        try:
            while True:
                alert = await queue.get()
                yield {"event": "alert", "data": json.dumps(alert)}
        except asyncio.CancelledError:
            pass
        finally:
            if queue in _alert_queues:
                _alert_queues.remove(queue)

    return EventSourceResponse(event_generator())


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Backtest helpers
# ---------------------------------------------------------------------------


def _job_result(job: dict) -> dict:
    """Return a job's ``result`` as a dict, coercing ``None`` to ``{}``.

    Jobs in 'running'/'queued'/'failed' states often have ``result=None`` stored
    explicitly in the dict, so ``job.get("result", {})`` returns ``None`` rather
    than ``{}``. Any downstream ``.get(...)`` call then raises ``AttributeError``.
    Routing every access through this helper avoids that crash uniformly.
    """
    return job.get("result") or {}


def _equity_curve_from_summary(result: dict, owner_user_id: Optional[str] = None) -> list:
    """Build a month-by-month equity curve from the job's stored summary.

    Hydrated store-derived jobs do not carry ``equity_history`` in the in-memory
    result dict, so reconstruct the curve from ``monthly_returns`` persisted in
    the ``BacktestResultStore`` entry keyed by ``result_key`` (ADR-025). Each
    month's return is expressed as a percentage (e.g. ``1.786`` == +1.786%);
    cumulative equity starts at ``initial_capital`` and compounds
    ``(1 + pct/100)`` per sorted month.

    ``owner_user_id`` is the authenticated caller (the job's owner) used to read
    the summary partition when the ``result_key`` is unscoped (no owner encoded).
    There is no user-less partition, so without an owner the curve is empty.

    Returns an empty list when:
      - ``result_key`` is absent/empty,
      - the store has no entry for ``result_key``,
      - ``monthly_returns`` is missing, empty, or malformed,
      - ``initial_capital`` is missing or not numeric.

    No mock fallback is emitted — callers receive a truthful empty curve when
    real data is unavailable.
    """
    if not isinstance(result, dict):
        return []
    result_key = result.get("result_key", "")
    if not result_key:
        return []

    from flow_framework.v3.paths import get_backtest_result_store
    from flow_framework.v3.storage.user_partition import user_id_from_scope

    # The summary lives in the OWNING user's partition (ADR-025). Prefer the
    # owner encoded in a scoped result_key
    # (backtest_results/{user_id}/{worldview_id}/{job_id}/{ts}); otherwise fall
    # back to ``owner_user_id`` (the caller, supplied by the authenticated
    # endpoint). There is no user-less partition — without an owner there is no
    # summary to read, so return an empty curve.
    summary_owner = user_id_from_scope(result_key) or owner_user_id
    if not summary_owner:
        return []
    summary = get_backtest_result_store(user_id=summary_owner).get(result_key)
    if not isinstance(summary, dict):
        return []

    monthly_returns = summary.get("monthly_returns")
    if not isinstance(monthly_returns, dict) or not monthly_returns:
        return []

    initial_capital_raw = summary.get("initial_capital")
    if initial_capital_raw is None:
        return []
    # ``initial_capital`` is persisted as a string (Decimal→str); accept
    # numeric values too so callers with already-parsed summaries still work.
    equity = float(initial_capital_raw)

    curve = []
    for month in sorted(monthly_returns.keys()):
        pct = monthly_returns[month]
        if not isinstance(pct, (int, float)):
            continue
        # Parse "YYYY-MM" → unix timestamp of the first of that month (UTC).
        year_str, month_str = month.split("-", 1)
        month_start = datetime.datetime(
            int(year_str), int(month_str), 1, tzinfo=datetime.timezone.utc
        )
        equity = equity * (1.0 + float(pct) / 100.0)
        curve.append({"ts": int(month_start.timestamp()), "equity": round(equity, 2)})
    return curve


# ---------------------------------------------------------------------------
# Job A1: Backtest Equity Curve — /api/backtests/{job_id}/equity-curve
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Backtest Trades — /api/backtests/{job_id}/trades
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Backtest Diff — /api/backtests/diff
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Backtest log streaming — /api/backtests/{job_id}/stream
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Job A2: Deploy Wizard — /api/deploy/templates + /api/deploy/launch
# ---------------------------------------------------------------------------

# Repo root = parent of the rivus/ package directory.
_REPO_ROOT = Path(__file__).resolve().parent.parent


def _get_deploy_config_dirs() -> tuple[Path, Path]:
    """Resolve (paper_dir, live_dir) under config/ at the repo root."""
    return _REPO_ROOT / "config" / "paper", _REPO_ROOT / "config" / "live"


_RESEARCH_STORE_SENTINEL = "research-store:"
_RESEARCH_CONFIG_KEY_PREFIX = "research-configs/"
# Sentinel prefix for user-owned strategy configs stored in StrategyConfigStore
# (ADR-026, per-user DynamoDB partition).  Format: "<prefix><user_id>:<config_id>".
_USER_STRATEGY_STORE_SENTINEL = "user-strategy-store:"
# Sentinel prefix for catalog variants resolved via the strategy registry
# service.  Format: "<prefix><strategy_id>".
_STRATEGY_CATALOG_SENTINEL = "strategy_catalog:"
# Store key for per-user backfill spec (IS/OOS date ranges), written by
# PUT /api/alphas/backfill-spec and read by _load_backfill_spec. Owned by
# rivus.backfill.logic (see rivus/backfill/logic.py); re-exported here so
# the historical rivus.server.X reference keeps working unchanged.
_BACKFILL_SPEC_STORE_KEY = _backfill_logic._BACKFILL_SPEC_STORE_KEY


def _derive_strategy_kind(config: dict) -> str:
    if not isinstance(config, dict):
        return "rules"
    strategy_class = str(config.get("strategy_class") or config.get("strategy_name") or "").lower()
    params = config.get("strategy_params")
    # Optimizer and ML checks take priority over script_path (a config may set
    # script_path alongside a known optimizer/ML class; the class wins).
    if any(k in strategy_class for k in ("optimizer", "cvxpy")):
        return "optimizer"
    if isinstance(params, dict) and "objective" in params and "constraints" in params:
        return "optimizer"
    if isinstance(params, dict) and params.get("model_id"):
        return "ml_policy"
    if any(k in strategy_class for k in ("ml", "policy", "model")):
        return "ml_policy"
    if config.get("script_path") or "script" in strategy_class:
        return "script"
    return "rules"


# Cache of strategy_name -> trimmed first paragraph of the class docstring.
# Loaded lazily on first call so importing rivus.server does not drag in the
# full strategy registry.
_STRATEGY_DESCRIPTIONS: Optional[Dict[str, str]] = None


def _strategy_class_description(strategy_name: Optional[str]) -> Optional[str]:
    """Return a short human-readable description for ``strategy_name``.

    Reads ``cls.__doc__`` from the catalog and returns the first
    non-empty paragraph (collapsed onto a single line). Returns ``None`` for
    unknown / docstring-less strategies. Cached on first call.
    """
    global _STRATEGY_DESCRIPTIONS

    if not strategy_name:
        return None

    if _STRATEGY_DESCRIPTIONS is None:
        try:
            from rivus.strategy_registry_service import (
                get_active_worldview_id,
                list_catalog_entries,
                resolve_class_for_session,
            )
            from rivus.user_storage import open_user_storage_backend

            cache: Dict[str, str] = {}
            backend = open_user_storage_backend("system")
            wv_id = get_active_worldview_id(backend)
            if wv_id:
                entries = list_catalog_entries("system", wv_id)
                for entry in entries:
                    key = entry.get("strategy_id", "")
                    if not key:
                        continue
                    cls = resolve_class_for_session("system", key, worldview_id=wv_id)
                    if cls is None:
                        continue
                    doc = (getattr(cls, "__doc__", None) or "").strip()
                    if not doc:
                        continue
                    # Take the first non-empty paragraph as the short description.
                    # Most strategy docstrings start with a one-line summary
                    # followed by a blank line and the full description; we want
                    # the summary as a tooltip-friendly blurb.
                    first_paragraph = doc.split("\n\n", 1)[0]
                    # Collapse internal whitespace so multi-line summaries render
                    # cleanly in the deploy card.
                    collapsed = " ".join(first_paragraph.split())
                    if collapsed:
                        cache[key] = collapsed
            _STRATEGY_DESCRIPTIONS = cache
        except Exception:  # pragma: no cover - defensive
            _STRATEGY_DESCRIPTIONS = {}

    return _STRATEGY_DESCRIPTIONS.get(strategy_name)


_HEX_HASH_RE = re.compile(r"^[a-f0-9]{8,}$")


def _extract_meta_mode(payload: dict[str, Any], path: Optional[str] = None) -> str:
    """Return ``payload['_meta']['mode']`` or default ``"paper"``.

    Accepts only string ``"paper"`` / ``"live"`` values; anything else
    (missing key, wrong type, unknown value) falls back to ``"paper"`` so
    a malformed config doesn't surface as a broken row in the deploy UI.

    A present-but-invalid ``_meta.mode`` (e.g. ``"garbage"``, ``""``,
    a stray non-string) is logged as a warning — silently coercing such
    values would hide an upstream corruption from the operator. Missing
    ``_meta`` / missing ``mode`` is the normal "not yet promoted" state
    and is therefore NOT logged.
    """
    meta = payload.get("_meta") if isinstance(payload, dict) else None
    if isinstance(meta, dict):
        mode = meta.get("mode")
        if mode in ("paper", "live"):
            return mode
        if mode is not None:
            logger.warning(
                "Strategy config %s has invalid _meta.mode=%r; defaulting to 'paper'",
                path,
                mode,
            )
    return "paper"


def _scan_user_strategies(user_id: str) -> list[dict]:
    """Return deploy templates from the user's StrategyConfigStore partition.

    Each template carries ``mode`` extracted from ``_meta.mode`` (defaults
    to ``"paper"``) and uses ``_load_deploy_template_from_dict`` for the
    remaining fields.  ``config_path`` is a ``user-strategy-store:`` sentinel
    so downstream readers (``_load_config_by_path``, ``start_live_strategy``,
    etc.) fetch the config from the store, never from the filesystem.

    DynamoDB is the sole source of truth (ADR-026).  No filesystem fallback.
    """
    store = _get_strategy_config_store()
    try:
        configs = store.list(user_id)
    except Exception as exc:  # noqa: BLE001 — store unavailable must not crash the server
        logger.warning(
            "StrategyConfigStore.list failed for user %s; returning empty list: %s",
            user_id,
            exc,
        )
        return []
    templates: list[dict] = []
    for cfg in configs:
        if not isinstance(cfg, dict):
            continue
        config_id = cfg.get("config_id")
        if not isinstance(config_id, str) or not config_id:
            continue
        mode = _extract_meta_mode(cfg, path=f"{user_id}/{config_id}")
        tmpl = _load_deploy_template_from_dict(config_id, cfg, mode)
        if tmpl is None:
            continue
        # Override config_path to use the user-strategy-store sentinel so
        # downstream reads go to the store, not the filesystem.
        tmpl["config_path"] = f"{_USER_STRATEGY_STORE_SENTINEL}{user_id}:{config_id}"
        templates.append(tmpl)
    return templates


@app.get("/api/deploy/templates")
async def get_deploy_templates(
    worldview_id: str = Query(...),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """List deployable strategy configs for the authenticated caller.

    Reads the caller's strategy catalog for one explicit worldview. The
    response is cached per user and worldview so concurrent users do not see
    each other's strategies via cache bleed.
    """
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    cache_key = f"deploy_templates:{caller_user_id}:{worldview_id}"
    return await run_blocking(
        _cached,
        cache_key,
        DEPLOY_TEMPLATES_CACHE_TTL,
        lambda: _catalog_deploy_templates(caller_user_id, worldview_id),
    )


def _load_config_by_path(config_path_str: str) -> dict:
    """Load a strategy config from a ``user-strategy-store:`` sentinel.

    Any other form is an unrecognised config_path and raises ``ValueError`` — the
    system no longer reads strategy configs directly from the filesystem, and
    (as of the strategy-registry catalog migration) nothing produces a
    ``research-store:`` config_path anymore either — see
    ``_resolve_research_variant_template``, the sole ``mode="research"``
    resolver, which always returns a ``strategy_catalog:`` sentinel.
    """
    if config_path_str.startswith(_USER_STRATEGY_STORE_SENTINEL):
        rest = config_path_str[len(_USER_STRATEGY_STORE_SENTINEL) :]
        user_id, config_id = rest.split(":", 1)
        data = _get_strategy_config_store().get(user_id, config_id)
        if not isinstance(data, dict):
            raise FileNotFoundError(
                f"User strategy config not found in store: user_id={user_id!r} config_id={config_id!r}"
            )
        return data
    raise ValueError(
        f"Unrecognised config_path form (expected {_USER_STRATEGY_STORE_SENTINEL} sentinel): "
        f"{config_path_str!r}"
    )


def _load_deploy_template_from_dict(stem: str, config: dict, mode: str) -> Optional[dict]:
    """Build a deploy-template summary from an already-parsed config dict.

    Builds a deploy-template summary from a pre-loaded config dict and
    a stem string so callers that read from a store (DynamoDB) don't need to
    materialize a filesystem path.
    """
    if not isinstance(config, dict):
        return None

    strategy_id = config.get("strategy_id") or stem
    explicit_display = config.get("display_name")
    strategy_name_field = config.get("strategy_name") or config.get("strategy")
    if explicit_display:
        display_name = explicit_display
    elif strategy_name_field and strategy_name_field != stem:
        display_name = f"{strategy_name_field} ({stem})"
    else:
        display_name = stem

    metrics = config.get("_backtest_metrics") or {}
    if not isinstance(metrics, dict):
        metrics = {}
    oos_sharpe = metrics.get("oos_sharpe")
    if oos_sharpe is None:
        oos_sharpe = metrics.get("sharpe")
    oos_max_dd = metrics.get("oos_max_dd")
    if oos_max_dd is None:
        oos_max_dd = metrics.get("max_drawdown_pct")
    oos_period = metrics.get("oos_period")
    if oos_period is None:
        oos_period = metrics.get("validation_period")
    is_sharpe = metrics.get("is_sharpe")

    # config_path uses a "research-store:<stem>" sentinel so
    # _load_config_by_path can fetch the data from DynamoDB.
    config_path = f"{_RESEARCH_STORE_SENTINEL}{stem}"

    strategy_class = config.get(
        "strategy_name", config.get("strategy", config.get("strategy_class", "unknown"))
    )
    _strat = config.get("strategy_name", config.get("strategy", "Unknown"))

    explicit_description = config.get("description")
    if explicit_description:
        description = explicit_description
    else:
        registry_doc = _strategy_class_description(
            config.get("strategy_name") or config.get("strategy")
        )
        description = registry_doc or f"{_strat} strategy"

    return {
        "strategy_id": strategy_id,
        "display_name": display_name,
        "strategy_name": config.get("strategy_name"),
        "mode": mode,
        "worldview": config.get("worldview_id") or config.get("worldview"),
        "config_path": config_path,
        "is_sharpe": is_sharpe,
        "oos_sharpe": oos_sharpe,
        "oos_max_dd": oos_max_dd,
        "oos_period": oos_period,
        "_backtest_metrics": {
            k: v for k, v in metrics.items() if k not in {"result_doc", "_extraction_note"}
        },
        "alpha_ids": config.get("alpha_ids", config.get("alpha_signals", [])),
        "description": description,
        "strategy_class": strategy_class,
        "strategy_kind": _derive_strategy_kind(config),
        "archived": bool(config.get("archived", False)),
    }


def _worldview_bar_frequency(wv: dict) -> str:
    """Return the validated bar frequency for ``wv`` (ADR-195).

    Delegates to :func:`rivus.worldviews.worldview_bar_frequency`, which owns the
    single worldview frequency vocabulary.
    """
    return _worldview_store.worldview_bar_frequency(wv)


# Conservative trading-calendar padding for daily-or-longer bar frequencies:
# assume at most 5 trading days per 7 calendar days when converting a required
# bar count into a minimum calendar-day window. Safe/no-op for 24/7 markets
# (only ever raises the minimum required calendar span, never lowers it) and
# conservative for equities/futures with weekend closures.
_TRADING_DAY_FRACTION_FLOOR: float = 5.0 / 7.0
_CALENDAR_PADDED_FREQUENCY_UNITS: frozenset[str] = frozenset({"d", "w"})


def _min_bounded_experiment_window_days(bar_frequency: str, min_bars_needed: int) -> int:
    """Minimum ``max_days`` (calendar days) that can conservatively be expected
    to yield ``min_bars_needed`` bars at ``bar_frequency``.

    Daily-or-longer frequencies get a conservative 5/7 trading-calendar padding
    so the estimate never UNDER-counts the calendar span a daily/weekly
    worldview actually needs — it only ever requires MORE calendar days than a
    naive 86400-seconds ratio would, never fewer.
    """
    per_day = bars_per_calendar_day(bar_frequency)
    if frequency_unit(bar_frequency) in _CALENDAR_PADDED_FREQUENCY_UNITS:
        per_day *= _TRADING_DAY_FRACTION_FLOOR
    return math.ceil(min_bars_needed / per_day)


# A bounded ML experiment is a BAR budget, not a calendar budget: 2880 bars is
# the most one bounded experiment may consume at any frequency (= 120 days at
# 1h, the historical hardcoded ceiling). Both calendar endpoints of the window
# are derived from this budget by _min_bounded_experiment_window_days, so the
# ceiling scales with 1/bars_per_day exactly like the floor does. A frequency-
# blind calendar ceiling made the feasible interval empty for every frequency
# coarser than ~4h.
_MAX_BOUNDED_EXPERIMENT_BARS: Final[int] = 2880


def _bounded_experiment_window_bounds(
    bar_frequency: str, label_horizon_bars: int, feature_lookback_bars: int
) -> tuple[int, int]:
    """Inclusive ``(min_days, max_days)`` a bounded ML experiment may span.

    Sole owner of BOTH endpoints: they come from the same
    ``_min_bounded_experiment_window_days`` conversion at the same frequency, so
    the interval can never be empty for a reason the caller invented. When the
    worldview's own config makes it empty, that fails loud here rather than
    producing a pair of contradictory 400s at different call sites.
    """
    min_days = _min_bounded_experiment_window_days(
        bar_frequency, label_horizon_bars + feature_lookback_bars
    )
    max_days = _min_bounded_experiment_window_days(bar_frequency, _MAX_BOUNDED_EXPERIMENT_BARS)
    if min_days > max_days:
        raise ValueError(
            f"ml_lookback_bars={feature_lookback_bars} plus label horizon "
            f"{label_horizon_bars} bars exceeds the "
            f"{_MAX_BOUNDED_EXPERIMENT_BARS}-bar bounded-experiment budget "
            f"({min_days} > {max_days} calendar days at {bar_frequency}); "
            "reduce ml_lookback_bars or use non-bounded training."
        )
    return min_days, max_days


_DEPLOY_VALID_MODES = ("paper", "live")
# stop_live_strategy's mode filter must cover every mode the start path can
# actually produce. _resolve_deploy_template resolves "research" through its
# own early branch (never reaching the _DEPLOY_VALID_MODES check below), so a
# research-mode engine can be started via /api/live/strategies/{id}/start and
# must be stoppable by name too (ADR-160 Decision 2).
_STOP_VALID_MODES = _DEPLOY_VALID_MODES + ("research",)
_CATALOG_NON_CONSTRUCTOR_PARAM_KEYS = {
    "description",
    "research_doc",
    "strategy_spec_path",
    "config_version",
    "_backtest_metrics",
    "_performance_gates",
}
# Kept in sync with ``CONFIG_PARAM_KEYS`` (rivus/strategy_registry_service.py)
# minus ``worldview_id``, which ``_resolve_catalog_variant_config``
# sets explicitly elsewhere in the returned config dict. Cross-checked by
# tests/rivus/test_endpoint_aliases.py::test_catalog_optional_keys_track_config_param_keys
# (CLAUDE.md: an allowlist defined twice needs a drift-guard test).
_CATALOG_OPTIONAL_CONFIG_PARAM_KEYS = (
    "start_date",
    "end_date",
    "initial_capital",
    "bar_frequencies",
    "primary_frequency",
    "fees_bps",
    "fees_maker_bps",
    "slippage_bps",
    "max_historical_bars",
    "limit_order_ttl_bars",
    "exchange",
    "prediction_universes",
    "reference_instruments",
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
    # Lifted to top-level engine config so V3Config.from_dict does not drop it.
    # Mirrors strategy_registry_service.CONFIG_PARAM_KEYS.
    "egress_geo",
)


def _resolve_catalog_variant_config(strategy_id: str, user_id: str) -> Optional[dict[str, Any]]:
    """Return an API config object for a database-native strategy.

    First-class strategy records are preferred. Legacy variant rows are still
    readable as a migration bridge for old saved configs and running engines.
    """
    from rivus.research_request_models import ML_SCORE_STRATEGY_KEY
    from rivus.strategy_registry_service import (
        StrategyNotFoundError,
        get_strategy_record,
        list_variants,
        resolve_runtime,
    )

    for worldview_id in _user_worldview_ids(user_id):
        record: Optional[dict[str, Any]]
        try:
            record = get_strategy_record(user_id, worldview_id, strategy_id)
        except StrategyNotFoundError:
            record = None
        variant: Optional[dict[str, Any]] = None
        if record is not None:
            runtime = resolve_runtime(user_id, worldview_id, strategy_id)
            deploy_mode = record.get("deploy_mode")
            lifecycle_mode = deploy_mode if deploy_mode in {"paper", "live"} else "backtest"
            runtime_strategy_name = (
                ML_SCORE_STRATEGY_KEY
                if runtime.get("class_name") == "MLScoreStrategy"
                else runtime["strategy_id"]
            )
            display_name = record.get("display_name") or strategy_id
        else:
            variants = list_variants(user_id, worldview_id)
            variant = next((v for v in variants if v.get("variant_id") == strategy_id), None)
            if variant is None:
                continue
            # A legacy variant row can outlive the first-class strategy record
            # it points at (e.g. the base strategy was deleted/archived out of
            # the registry while the variant row itself wasn't cleaned up).
            # resolve_runtime() does its own get_strategy_record() lookup
            # keyed on variant["strategy_id"] and raises uncaught in that
            # case -- treat an orphaned variant the same as "no match in this
            # worldview" (continue) rather than letting it 500 the whole
            # caller (e.g. PATCH /api/strategies/{id} for archive/rename).
            try:
                runtime = resolve_runtime(
                    user_id,
                    worldview_id,
                    str(variant["strategy_id"]),
                    variant_id=str(variant["variant_id"]),
                )
            except StrategyNotFoundError:
                continue
            lifecycle_mode = variant.get("lifecycle_mode", "backtest")
            runtime_strategy_name = runtime["strategy_id"]
            display_name = runtime.get("display_name") or variant.get("label") or strategy_id
        params = dict(runtime.get("strategy_params") or {})
        config_params = dict(runtime.get("config_params") or {})
        runtime_config_keys = set(config_params)
        strategy_params = {
            k: v
            for k, v in params.items()
            if k not in runtime_config_keys and k not in _CATALOG_NON_CONSTRUCTOR_PARAM_KEYS
        }
        # NOTE: ``fees_bps`` is an engine/exchange-level cost-simulation param
        # (consumed by flow_framework.v3.paper.paper_exchange), never a strategy
        # constructor arg — no strategy class in flow_framework/v3/strategies/*.py
        # declares it. It is propagated to the TOP-LEVEL config via
        # ``_CATALOG_OPTIONAL_CONFIG_PARAM_KEYS`` below; it must NOT be re-injected
        # into ``strategy_params``. Doing so (commit 6de350d0e) crash-looped any
        # promoted strategy whose __init__ neither declares ``fees_bps`` nor
        # accepts ``**kwargs`` with ``TypeError: __init__() got an unexpected
        # keyword argument 'fees_bps'``.
        instruments = params.get("instruments") or []
        api_mode = lifecycle_mode if lifecycle_mode in {"paper", "live"} else "research"
        config: dict[str, Any] = {
            "mode": api_mode,
            "lifecycle_mode": lifecycle_mode,
            "strategy_id": strategy_id,
            "strategy_name": runtime_strategy_name,
            "variant_id": strategy_id,
            "worldview_id": worldview_id,
            "strategy_registry_user_id": user_id,
            "strategy_registry_worldview_id": worldview_id,
            "strategy_variant_id": strategy_id,
            "strategy_module_path": runtime["module_path"],
            "strategy_class_name": runtime["class_name"],
            "display_name": display_name,
            "description": params.get("description") or "",
            "strategy_spec_path": params.get("strategy_spec_path"),
            "instruments": instruments,
            "universe": instruments,
            "strategy_params": strategy_params,
        }
        # Thread the strategy's immutable-source addressing through so the
        # catalog-variant launch path (V3Runner._resolve_strategy_class's
        # strategy_module_path/strategy_class_name branch) can materialize
        # user-submitted code. Without these, a real user strategy's
        # source_ref/code_hash default to None on V3Config and
        # resolve_strategy_class_from_runtime raises "User strategy imports
        # require source_ref" at launch.
        if runtime.get("source_ref") is not None:
            config["strategy_source_ref"] = runtime["source_ref"]
        if runtime.get("code_hash") is not None:
            config["strategy_source_code_hash"] = runtime["code_hash"]
        if runtime.get("source_version_id") is not None:
            config["strategy_source_version_id"] = runtime["source_version_id"]
        if runtime.get("rel_path") is not None:
            config["strategy_source_rel_path"] = runtime["rel_path"]
        configured_config_version = str(params.get("config_version") or "").strip()
        legacy_bt_prefix = f"{runtime['strategy_id']}_bt_"
        if configured_config_version:
            config_version = configured_config_version
        elif strategy_id.startswith(legacy_bt_prefix):
            config_version = strategy_id.removeprefix(legacy_bt_prefix)
        elif strategy_id in {f"{runtime['strategy_id']}-paper", f"{runtime['strategy_id']}-live"}:
            config_version = runtime["strategy_id"]
        else:
            config_version = strategy_id
        config_hash_material = {
            "strategy_id": runtime["strategy_id"],
            "strategy_source_version_id": runtime.get("source_version_id"),
            "config_version": config_version,
            "config_params": config_params,
            "strategy_params": strategy_params,
        }
        config_hash = hashlib.sha256(
            json.dumps(
                config_hash_material, sort_keys=True, separators=(",", ":"), default=str
            ).encode("utf-8")
        ).hexdigest()
        config["config_version"] = config_version
        config["config_hash"] = config_hash
        config["execution_identity"] = {
            "strategy_id": runtime["strategy_id"],
            "strategy_source_version_id": runtime.get("source_version_id"),
            "config_version": config_version,
            "config_hash": config_hash,
            "mode": api_mode,
            "legacy_variant_id": strategy_id,
        }
        for key in _CATALOG_OPTIONAL_CONFIG_PARAM_KEYS:
            if key in config_params:
                config[key] = config_params[key]
        # EXCHANGE (display parity with the launch path): derive only when every
        # instrument is already a prefixed fetch id (contains ":") AND every prefix
        # is one ``derive_backtest_exchange`` can classify -- i.e. the exact same
        # non-raising precondition it checks internally, verified here up front so
        # the call can never raise. Mirrors the rule in
        # rivus.mcp.tools._build_backtest_config ("never silently default to OKX"),
        # scoped down: catalog `instruments` may still be bare canonical symbols
        # (e.g. "BTC" -- see rivus.catalog.fetch_resolution's canonical/bare
        # distinction; rivus.mcp.tools' own backtest help text uses "BTC" as its
        # canonical example) or fully-prefixed but non-prefix-routable contract ids
        # (e.g. "polymarket_tennis:grand_slams"). Resolving the former needs
        # primary_frequency plus a live catalog store lookup -- that belongs to the
        # worker choke point (rivus.worker.runner._finalize_fetch_instruments_and_exchange),
        # not this read-only display endpoint, and letting the latter reach
        # ``derive_backtest_exchange`` would raise ValueError uncaught here, which
        # this function's other caller (_start_live_strategy_for_user) would surface
        # as an unhandled 500 instead of the 400 its own downstream call to
        # ``_finalize_fetch_instruments_and_exchange`` already produces correctly.
        # Skip -- leave exchange absent, same as today -- rather than duplicate or
        # preempt that resolution here.
        if "exchange" not in config and instruments:
            all_prefixed = all(":" in str(i) for i in instruments)
            if all_prefixed:
                from flow_framework.v3.data.bar_fetch_source_factory import (
                    SOURCE_BACKED_INSTRUMENT_PREFIXES,
                )

                prefixes = {str(i).partition(":")[0] for i in instruments}
                if prefixes <= SOURCE_BACKED_INSTRUMENT_PREFIXES:
                    from flow_framework.v3.data.backtest_exchange import (
                        derive_backtest_exchange,
                    )

                    config["exchange"] = derive_backtest_exchange(instruments)
        return config
    return None


def _resolve_catalog_variant_template(
    strategy_id: str,
    user_id: str,
    mode: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Return a deploy-template-shaped row for a database-native variant."""
    catalog_config = _resolve_catalog_variant_config(strategy_id, user_id)
    if catalog_config is None:
        return None
    row_mode = catalog_config["mode"]
    if mode is not None and mode != row_mode:
        return None
    return {
        "strategy_id": catalog_config["strategy_id"],
        "display_name": catalog_config["display_name"],
        "strategy_name": catalog_config["strategy_name"],
        "mode": row_mode,
        "worldview": catalog_config.get("worldview_id"),
        "config_path": f"{_STRATEGY_CATALOG_SENTINEL}{strategy_id}",
        "description": catalog_config.get("description", ""),
        "strategy_class": catalog_config["strategy_name"],
        "strategy_kind": "ml_policy",
        "alpha_ids": catalog_config["strategy_params"].get("alpha_ids", []),
        "archived": False,
    }


def _resolve_research_variant_template(strategy_id: str, user_id: str) -> Optional[dict[str, Any]]:
    """Return a deploy-template-shaped row for a legacy catalog variant.

    Unlike ``_resolve_catalog_variant_template``, this never calls
    ``resolve_runtime()`` -- it only needs the variant row to exist, not a
    resolvable strategy class/module, so it still finds a variant whose
    parent strategy record has been deleted (an orphaned variant). Correct
    for ``mode="research"`` resolution specifically: that path only needs to
    archive/rename the variant row (``update_variant_display``, which writes
    the row directly and never touches the parent), never to launch it.
    """
    from rivus.strategy_registry_service import strategy_variant_dao

    for worldview_id in _user_worldview_ids(user_id):
        variant = strategy_variant_dao(user_id, worldview_id).get(strategy_id)
        if variant is None:
            continue
        return {
            "strategy_id": strategy_id,
            "display_name": variant.get("label") or strategy_id,
            "strategy_name": strategy_id,
            "mode": "research",
            "worldview": worldview_id,
            "worldview_id": worldview_id,
            "config_path": f"{_STRATEGY_CATALOG_SENTINEL}{strategy_id}",
            "description": variant.get("description", ""),
            "strategy_class": variant.get("strategy_kind") or "ml_policy",
            "strategy_kind": variant.get("strategy_kind") or "ml_policy",
            "alpha_ids": [],
            "archived": bool(variant.get("archived", False)),
            "legacy_variant_id": strategy_id,
        }
    return None


def _catalog_deploy_templates(user_id: str, worldview_id: str) -> list[dict[str, Any]]:
    from rivus.strategy_registry_service import StrategyRegistryError, list_deploy_entries

    if not worldview_id:
        raise ValueError("worldview_id is required to list deploy templates")
    try:
        return list_deploy_entries(user_id, worldview_id)
    except StrategyRegistryError as exc:
        logger.warning(
            "strategy_catalog_deploy_list_failed",
            extra={"user_id": user_id, "worldview_id": worldview_id, "error": str(exc)},
        )
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _resolve_deploy_template(
    strategy_id: str,
    mode: Optional[str],
    user_id: str,
) -> dict:
    """Resolve a single deploy template owned by ``user_id``.

    Scans the per-user strategies dir
    (``${RIVUS_DATA_ROOT}/rivus-database/users/{user_id}/strategies/``) and filters by
    ``strategy_id`` (and optional ``mode``). Because two configs in the
    same dir may carry the same filename stem (e.g. a paper / live pair),
    callers can disambiguate via ``?mode=paper|live``.

    Behaviour:
      * ``mode`` not given, exactly 1 match  → return it.
      * ``mode`` not given, 0 matches        → 404.
      * ``mode`` not given, >1 matches       → 409 listing available modes.
      * ``mode`` given, invalid value        → 400.
      * ``mode`` given, no match for that mode → 404.

    The 409 path replaces the previous silent "first paper wins" behaviour
    that made every live config with a duplicate stem unreachable from the
    UI (and is the bug behind the deploy-page 404 reports).
    """
    if mode in {"research", "paper", "live"}:
        catalog_template = _resolve_catalog_variant_template(strategy_id, user_id, mode)
        if catalog_template is not None:
            return catalog_template
    if mode == "research":
        variant_template = _resolve_research_variant_template(strategy_id, user_id)
        if variant_template is not None:
            return variant_template
        raise HTTPException(status_code=404, detail=f"Strategy not found: {strategy_id}")
    if mode is not None and mode not in _DEPLOY_VALID_MODES:
        raise HTTPException(
            status_code=400,
            detail=(f"Invalid mode '{mode}'. Must be one of: {', '.join(_DEPLOY_VALID_MODES)}."),
        )

    catalog_templates = [
        row
        for worldview_id in _user_worldview_ids(user_id)
        for row in _catalog_deploy_templates(user_id, worldview_id)
    ]
    templates = _scan_user_strategies(user_id) + catalog_templates
    matches = [t for t in templates if t["strategy_id"] == strategy_id]
    if mode is not None:
        matches = [t for t in matches if t["mode"] == mode]

    if not matches:
        suffix = f" (mode={mode})" if mode else ""
        raise HTTPException(
            status_code=404,
            detail=f"Strategy not found: {strategy_id}{suffix}",
        )
    if len(matches) > 1:
        available = sorted({t["mode"] for t in matches})
        raise HTTPException(
            status_code=409,
            detail={
                "error": "ambiguous_strategy_id",
                "message": (
                    f"strategy_id '{strategy_id}' is duplicated across modes "
                    f"{available}. Retry with ?mode=paper or ?mode=live."
                ),
                "strategy_id": strategy_id,
                "available_modes": available,
            },
        )
    return matches[0]


@app.get("/api/deploy/templates/{strategy_id}/config")
async def get_strategy_config(
    strategy_id: str,
    mode: Optional[str] = Query(
        default=None,
        description="Disambiguates between paper/ and live/ configs that share a stem.",
    ),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return the full config JSON for a strategy template.

    Resolves under the authenticated caller's strategies dir; returns 401
    when no auth token is present (the deploy view fetches the list with
    no auth and renders an empty state — this detail endpoint is only
    invoked once the user has logged in).
    """
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    tmpl = await run_blocking(_resolve_deploy_template, strategy_id, mode, caller_user_id)

    if tmpl.get("config_path") == f"{_STRATEGY_CATALOG_SENTINEL}{strategy_id}":
        catalog_config = await run_blocking(
            _resolve_catalog_variant_config,
            strategy_id,
            caller_user_id,
        )
        if catalog_config is None:
            raise HTTPException(status_code=404, detail=f"Strategy not found: {strategy_id}")
        return catalog_config

    # User-dir templates always carry an absolute config_path (the user
    # strategies dir lives outside the repo tree). Skip the legacy
    # _REPO_ROOT join that previously coerced repo-relative paths.
    config_path_str = tmpl["config_path"]

    try:
        return await run_blocking(_load_config_by_path, config_path_str)
    except (OSError, json.JSONDecodeError, FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.put("/api/deploy/templates/{strategy_id}")
async def update_strategy_config(
    strategy_id: str,
    body: dict,
    mode: Optional[str] = Query(
        default=None,
        description="Disambiguates between paper/ and live/ configs that share a stem.",
    ),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Shallow-merge ``body`` into the strategy's stored config.

    Resolves the strategy's ``config_path`` sentinel, reads the current
    config from its store (StrategyConfigStore), applies a shallow merge
    with the request body (top-level keys in ``body`` overwrite the
    corresponding keys in the config; nested objects are replaced wholesale
    — callers must send the full nested value they want persisted), and
    writes the result back to the same store. The per-user
    ``deploy_templates:{user_id}`` cache is invalidated so subsequent
    reads pick up the change.
    """
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Request body must be a JSON object")
    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")

    tmpl = await run_blocking(_resolve_deploy_template, strategy_id, mode, caller_user_id)

    config_path_str = tmpl["config_path"]

    try:
        config = await run_blocking(_load_config_by_path, config_path_str)
    except (OSError, json.JSONDecodeError, FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    if not isinstance(config, dict):
        raise HTTPException(
            status_code=500, detail=f"Config at {config_path_str} is not a JSON object"
        )

    for key, value in body.items():
        config[key] = value

    if config_path_str.startswith(_USER_STRATEGY_STORE_SENTINEL):
        rest = config_path_str[len(_USER_STRATEGY_STORE_SENTINEL) :]
        uid, cid = rest.split(":", 1)
        await run_blocking(_get_strategy_config_store().update, uid, cid, config)
    else:
        raise HTTPException(
            status_code=500,
            detail=f"Unrecognised config_path form (expected store sentinel): {config_path_str!r}",
        )

    _invalidate_cache(f"deploy_templates:{caller_user_id}")
    return {"ok": True, "strategy_id": strategy_id}


@app.post("/api/deploy/launch")
async def launch_deploy(
    req: DeployLaunchRequest,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    deployment_id = f"deploy_{uuid.uuid4().hex[:12]}"
    return {"deployment_id": deployment_id, "status": "launched"}


# ---------------------------------------------------------------------------
# Job D2: Strategy Versioning — /api/strategies/{id}/versions
# ---------------------------------------------------------------------------


@app.post("/api/strategies/{strategy_id}/version")
async def increment_strategy_version(
    strategy_id: str,
    body: dict,
    mode: Optional[str] = Query(default=None),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Record release notes against the strategy's next version.

    Version numbers are advanced automatically by ``StrategyConfigStore`` on
    every persisted change (``StrategyConfigStore.update``). This endpoint
    therefore doesn't compute or increment the version itself — it calls
    ``update`` with only the release notes (``_version_notes``) and lets the
    store perform the single authoritative bump and attach the notes to the
    new version. This guarantees no double-increment or skipped numbers when
    a save and an explicit notes call happen together.
    """
    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")

    tmpl = _resolve_deploy_template(strategy_id, mode, caller_user_id)
    config_path_str = tmpl["config_path"]
    notes = body.get("notes", "")

    if config_path_str.startswith(_USER_STRATEGY_STORE_SENTINEL):
        rest = config_path_str[len(_USER_STRATEGY_STORE_SENTINEL) :]
        uid, cid = rest.split(":", 1)
        merged = _get_strategy_config_store().update(uid, cid, {VERSION_NOTES_KEY: notes})
        new_version = merged["_meta"]["version_number"]
    else:
        raise HTTPException(
            status_code=500,
            detail=f"Unrecognised config_path form (expected store sentinel): {config_path_str!r}",
        )

    _invalidate_cache(f"deploy_templates:{caller_user_id}")
    return {"strategy_id": strategy_id, "version": new_version}


# ---------------------------------------------------------------------------
# Strategy Logic -- /api/strategies/{id}/logic
#
# No current UI consumer (the "Logic" tab it was built for was dead frontend
# code, removed). Returns enriched strategy metadata:
#   * class_name -- the Python class implementing the strategy
#   * description -- the class docstring (entry/exit rules, risk controls)
#   * registry_key -- resolved strategy catalog key (may differ from file stem)
#   * module_qualname -- fully-qualified import path of the strategy class
#   * source_file -- pathlib/str path to the defining module when discoverable
#   * strategy_spec_path / strategy_spec_markdown / strategy_spec_error --
#     markdown requirements under rivus/strategy_specs/ (config key
#     ``strategy_spec_path`` or ``_strategy_spec_path``)
#   * source_code -- trimmed Python source of the strategy class (implementation tab)
#   * source_truncated -- True when ``source_code`` was capped for payload size
#   * source_error -- optional message when ``inspect.getsource`` fails
#   * parameters -- tunable parameters (mirrors /strategies/{id}/params)
#   * backtest_metrics -- _backtest_metrics block from the paper/live config
#     (defaults to {} when no config exists or the block is absent)
#   * result_doc -- relative path to docs/strategies/results/<...> when set
#   * research_doc -- optional pointer to a research doc
#
# All metadata is read-only and required no auth: the same posture as the
# sibling /strategies/{id}/params endpoint.
# ---------------------------------------------------------------------------

_LOGIC_SOURCE_CODE_MAX_CHARS = 60_000


def _strategy_class_source_payload(cls: type) -> dict:
    """Build implementation metadata for the Logic tab 'Source' toggle."""
    import inspect

    module_qualname = f"{cls.__module__}.{cls.__qualname__}"
    source_artifact = resolve_existing_import_artifact(cls)
    source_file = str(source_artifact) if source_artifact is not None else None

    source_code: Optional[str] = None
    source_truncated = False
    source_error: Optional[str] = None
    try:
        raw = inspect.getsource(cls)
    except (OSError, TypeError) as exc:
        source_error = f"source unavailable: {exc}"
    else:
        if len(raw) > _LOGIC_SOURCE_CODE_MAX_CHARS:
            source_code = raw[:_LOGIC_SOURCE_CODE_MAX_CHARS] + "\n# … truncated …\n"
            source_truncated = True
        else:
            source_code = raw

    return {
        "module_qualname": module_qualname,
        "source_file": source_file,
        "source_code": source_code,
        "source_truncated": source_truncated,
        "source_error": source_error,
    }


_STRATEGY_SPEC_READ_MAX = 200_000


def _validate_strategy_spec_relative_path(raw: str) -> Optional[str]:
    """Return a repo-relative path under ``rivus/strategy_specs/`` or None.

    Rejects absolute paths, ``..`` segments, and paths outside the specs tree.
    Bare filenames are anchored under ``rivus/strategy_specs/``.
    """
    s = raw.strip().replace("\\", "/")
    if not s or s.startswith("/"):
        return None
    parts = Path(s).parts
    if ".." in parts:
        return None
    prefix = "rivus/strategy_specs/"
    if not s.startswith(prefix):
        if "/" in s:
            return None
        s = prefix + s
    try:
        full = (_REPO_ROOT / s).resolve()
        allowed = (_REPO_ROOT / "rivus/strategy_specs").resolve()
        full.relative_to(allowed)
    except (OSError, ValueError):
        return None
    return s


def _load_strategy_spec_bundle(strategy_id: str, user_id: Optional[str] = None) -> dict:
    """Load markdown strategy spec from the first matching deploy/research config.

    Looks first in the caller's StrategyConfigStore partition (when ``user_id``
    is supplied), then falls back to the research-config store (DynamoDB) for
    research configs that have not yet been promoted to a user.
    """
    out: dict[str, Optional[str]] = {
        "strategy_spec_path": None,
        "strategy_spec_markdown": None,
        "strategy_spec_error": None,
    }
    payload: Optional[dict] = None
    if user_id is not None:
        loaded = _get_strategy_config_store().get(user_id, strategy_id)
        if isinstance(loaded, dict):
            payload = loaded
    if payload is None:
        raw_research = _store.read(f"{_RESEARCH_CONFIG_KEY_PREFIX}{strategy_id}", consistent=False)
        if isinstance(raw_research, dict):
            payload = raw_research
    if not isinstance(payload, dict):
        return out
    raw = payload.get("strategy_spec_path") or payload.get("_strategy_spec_path")
    if not isinstance(raw, str) or not raw.strip():
        return out
    rel_key = _validate_strategy_spec_relative_path(raw)
    if rel_key is None:
        out["strategy_spec_error"] = (
            "invalid strategy_spec_path — must be a path under rivus/strategy_specs/ "
            "(no .. or absolute paths)"
        )
        return out
    out["strategy_spec_path"] = rel_key
    abs_path = (_REPO_ROOT / rel_key).resolve()
    try:
        text = abs_path.read_text(encoding="utf-8")
    except OSError as exc:
        out["strategy_spec_error"] = f"could not read spec file: {exc}"
        return out
    if len(text) > _STRATEGY_SPEC_READ_MAX:
        out["strategy_spec_markdown"] = text[:_STRATEGY_SPEC_READ_MAX] + "\n\n… truncated …\n"
    else:
        out["strategy_spec_markdown"] = text
    return out


def _load_strategy_logic_metrics(strategy_id: str, user_id: Optional[str] = None) -> dict:
    """Look up the _backtest_metrics block for a strategy.

    Searches the caller's StrategyConfigStore partition first (when ``user_id``
    is supplied), then falls back to the research-config store (DynamoDB) for
    un-promoted research configs. Returns empty dicts when no config is present
    or the payload is malformed (a missing config is a normal state for
    newly-registered strategies).
    """
    backtest_metrics: dict = {}
    result_doc: Optional[str] = None
    research_doc: Optional[str] = None
    config_mode: Optional[str] = None
    config_path: Optional[str] = None

    payload: Optional[dict] = None
    fixed_mode: Optional[str] = None
    store_sentinel: Optional[str] = None
    if user_id is not None:
        loaded = _get_strategy_config_store().get(user_id, strategy_id)
        if isinstance(loaded, dict):
            payload = loaded
            store_sentinel = f"{_USER_STRATEGY_STORE_SENTINEL}{user_id}:{strategy_id}"
    if payload is None:
        raw_research = _store.read(f"{_RESEARCH_CONFIG_KEY_PREFIX}{strategy_id}", consistent=False)
        if isinstance(raw_research, dict):
            payload = raw_research
            fixed_mode = "research"
            store_sentinel = f"{_RESEARCH_STORE_SENTINEL}{strategy_id}"

    if isinstance(payload, dict):
        bm = payload.get("_backtest_metrics")
        if isinstance(bm, dict):
            backtest_metrics = bm
            rd = bm.get("result_doc")
            if isinstance(rd, str) and rd:
                result_doc = rd
        rd_top = payload.get("research_doc") or payload.get("_research_doc")
        if isinstance(rd_top, str) and rd_top:
            research_doc = rd_top
        config_mode = (
            fixed_mode
            if fixed_mode is not None
            else _extract_meta_mode(payload, path=store_sentinel)
        )
        config_path = store_sentinel

    return {
        "backtest_metrics": backtest_metrics,
        "result_doc": result_doc,
        "research_doc": research_doc,
        "config_mode": config_mode,
        "config_path": config_path,
    }


def _build_strategy_parameters_payload(strategy_id: str) -> list:
    """Return the parameter list for ``strategy_id`` using the same shape
    as ``/strategies/{id}/params`` so the Logic tab can reuse the UI's
    existing parameter renderer."""
    try:
        data = call_tool(get_strategy_params, strategy_id=strategy_id)
    except HTTPException as exc:
        # Raised by the tool itself (not by the envelope) — a missing strategy
        # is an empty parameter list for the Logic tab, not an error.
        if exc.status_code == 404:
            return []
        raise
    except ToolError as exc:
        # Research-shell deployments disable strategy workflows entirely; the
        # Logic tab renders without parameters rather than 404-ing. Matched on
        # the shared constant, never a re-typed literal, and never widened to
        # the error CODE — INVALID_REQUEST also covers real failures.
        if _STRATEGIES_DISABLED_NOTE in exc.message:
            return []
        raise HTTPException(status_code=404, detail=exc.message) from exc
    return data.get("parameters", [])


@app.get("/api/strategies/{strategy_id}/logic")
async def get_strategy_logic(
    strategy_id: str,
    worldview_id: Optional[str] = Query(None, alias="worldview_id", pattern=r"^[A-Za-z0-9_-]+$"),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return enriched strategy metadata for the Logic tab.

    Resolves ``strategy_id`` from the caller's worldview catalog. Config file
    stems fall back to ``strategy_name`` inside the deployed JSON when the stem
    is not itself a catalog id.

    When ``?worldview_id=`` is provided, searches that specific worldview.
    When omitted, searches across **all** worldviews registered for the caller
    and uses the first one that contains the strategy.

    Authentication is required — the catalog is per user and per worldview.
    """
    from rivus.strategy_registry_service import (
        StrategyNotFoundError,
        get_strategy_record,
        resolve_class_for_session,
    )

    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")

    all_wv_ids = _user_worldview_ids(caller_user_id)
    if worldview_id is not None:
        if worldview_id not in all_wv_ids:
            raise HTTPException(status_code=404, detail="Worldview not found")
        wv_ids_to_search = [worldview_id]
    else:
        wv_ids_to_search = all_wv_ids
    if not wv_ids_to_search:
        raise HTTPException(status_code=404, detail="No worldviews found")
    wv_id = wv_ids_to_search[0]

    # Resolve candidate registry_key from config stems (config may use
    # strategy_name / strategy fields rather than the store key).
    # User-owned configs come from StrategyConfigStore; research configs come
    # from the research-config store (DynamoDB).
    registry_key = strategy_id
    candidate_configs: list[dict] = []
    _user_cfg = _get_strategy_config_store().get(caller_user_id, strategy_id)
    if isinstance(_user_cfg, dict):
        candidate_configs.append(_user_cfg)
    raw_research = _store.read(f"{_RESEARCH_CONFIG_KEY_PREFIX}{strategy_id}", consistent=False)
    if isinstance(raw_research, dict):
        candidate_configs.append(raw_research)
    for _cfg in candidate_configs:
        _sn = _cfg.get("strategy_name") or _cfg.get("strategy")
        if _sn:
            registry_key = str(_sn)
            break

    # Search across wv_ids_to_search — first worldview that contains the strategy wins.
    wv_id = None
    for _candidate_wv in wv_ids_to_search:
        try:
            get_strategy_record(caller_user_id, _candidate_wv, registry_key)
            wv_id = _candidate_wv
            break
        except StrategyNotFoundError:
            continue
    if wv_id is None:
        raise HTTPException(
            status_code=404,
            detail=f"Strategy '{strategy_id}' not found in worldview catalog",
        )

    cls = resolve_class_for_session(caller_user_id, registry_key, worldview_id=wv_id)
    if cls is None:
        raise HTTPException(
            status_code=404,
            detail=f"Strategy '{registry_key}' not found in worldview catalog",
        )
    description = (cls.__doc__ or "").strip()
    parameters = _build_strategy_parameters_payload(registry_key)
    impl = _strategy_class_source_payload(cls)
    # Use the original strategy_id (file stem) for metrics so the config-file
    # lookup in _load_strategy_logic_metrics finds the right .json file.
    metrics = _load_strategy_logic_metrics(strategy_id, user_id=caller_user_id)
    spec_bundle = _load_strategy_spec_bundle(strategy_id, user_id=caller_user_id)

    _BM_INTERNAL = {"result_doc", "_extraction_note"}
    return {
        "strategy_id": strategy_id,
        "registry_key": registry_key,
        "class_name": cls.__name__,
        "description": description,
        "parameters": parameters,
        "module_qualname": impl["module_qualname"],
        "source_file": impl["source_file"],
        "source_code": impl["source_code"],
        "source_truncated": impl["source_truncated"],
        "source_error": impl["source_error"],
        "strategy_spec_path": spec_bundle["strategy_spec_path"],
        "strategy_spec_markdown": spec_bundle["strategy_spec_markdown"],
        "strategy_spec_error": spec_bundle["strategy_spec_error"],
        "backtest_metrics": {
            k: v for k, v in metrics["backtest_metrics"].items() if k not in _BM_INTERNAL
        },
        "result_doc": metrics["result_doc"],
        "research_doc": metrics["research_doc"],
        "config_mode": metrics["config_mode"],
        "config_path": metrics["config_path"],
    }


# ---------------------------------------------------------------------------
# Job F2: Alpha Decay Curve -- /api/alphas/{alpha_id}/decay
# ---------------------------------------------------------------------------


def get_storage_backend_for_decay():
    """Return the configured storage backend for alpha decay signal reads."""
    from flow_framework.v3.paths import get_storage_backend

    return get_storage_backend()


def _signal_store_read_target(signal_store_path: str) -> tuple[str, Optional[Path]]:
    """Return the loader key and backend/base-dir mode for a persisted path.

    Canonical product writes persist ``signals/{stem}.parquet`` in object
    storage. Older rows may still carry repo-root-relative
    ``data/signals/{stem}.parquet`` paths. The decay endpoint accepts both so
    old metadata degrades gracefully during migration.
    """
    if signal_store_path.startswith("signals/"):
        stem = signal_store_path[len("signals/") :].removesuffix(".parquet")
        return stem, None
    if signal_store_path.startswith("data/signals/"):
        stem = signal_store_path[len("data/signals/") :].removesuffix(".parquet")
        signals_dir = Path(__file__).resolve().parent.parent / "data" / "signals"
        return stem, signals_dir
    raise RuntimeError(
        f"signal_store_path {signal_store_path!r} is not a supported persisted signal location"
    )


def _load_alpha_decay_meta(
    alpha_ref: str, worldview_id: Optional[str]
) -> tuple[dict | None, Optional[str]]:
    """Resolve decay metadata for canonical and compatibility routes.

    Canonical callers provide both ``alpha_id`` and ``worldview_id``. The
    compatibility route keeps the old path shape and can infer the worldview
    only when the alpha id is unique across known worldviews.
    """
    if worldview_id:
        return _load_alpha_signal_meta(alpha_ref, worldview_id), worldview_id
    matches: list[tuple[str, dict]] = []
    for candidate_wv in _known_worldview_ids():
        meta = _load_alpha_signal_meta(alpha_ref, candidate_wv)
        if meta is not None:
            matches.append((candidate_wv, meta))
    if len(matches) == 1:
        return matches[0][1], matches[0][0]
    if len(matches) > 1:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "worldview_required",
                "alpha_id": alpha_ref,
                "message": (
                    "Multiple worldviews contain this alpha_id. Retry with "
                    "the canonical endpoint and pass worldview_id explicitly."
                ),
            },
        )
    return None, None


@app.get("/api/alphas/{alpha_id}/decay")
@app.get("/api/signals/{alpha_id}/decay")
async def get_alpha_decay(
    alpha_id: str = ApiPath(..., pattern=_ALPHA_ID_PATTERN),
    worldview_id: Optional[str] = Query(default=None, pattern=_WV_ID_PATTERN),
):
    """Compute IC decay curve for a persisted alpha signal.

    Resolves the alpha through the signals DAO, requires a persisted
    ``signal_store_path``, then loads the signal series by canonical stem.
    Offloaded to a thread (heavy Parquet I/O + pandas compute) and cached per
    ``(worldview_id, alpha_id)`` for ``SIGNAL_DECAY_CACHE_TTL`` seconds.
    """
    from flow_framework.v3.analysis.alpha_decay import compute_alpha_decay_curve
    from flow_framework.v3.analysis.signal_store import load_signal_scores

    _NOT_FOUND = object()  # sentinel — cached alongside normal results
    _INSUFFICIENT = object()

    meta, resolved_worldview_id = _load_alpha_decay_meta(alpha_id, worldview_id)
    if meta is None:
        return JSONResponse(
            status_code=404,
            content={
                "error": "alpha_not_found",
                "alpha_id": alpha_id,
                "worldview_id": worldview_id,
                "message": (
                    "Alpha metadata not found for the requested worldview. "
                    "Run alpha generation first or verify the worldview_id "
                    "and alpha_id pair."
                ),
            },
        )
    signal_store_path = str(meta.get("signal_store_path") or "")
    if not signal_store_path:
        return JSONResponse(
            status_code=404,
            content={
                "error": "signal_not_found",
                "alpha_id": alpha_id,
                "worldview_id": worldview_id,
                "message": (
                    "Alpha metadata exists but no signal_store_path was "
                    "persisted. Run alpha generation or backfill signal "
                    "persistence before requesting the decay curve."
                ),
            },
        )

    try:
        signal_key, local_signals_dir = _signal_store_read_target(signal_store_path)
    except RuntimeError:
        return JSONResponse(
            status_code=404,
            content={
                "error": "signal_not_found",
                "alpha_id": alpha_id,
                "worldview_id": resolved_worldview_id,
                "message": (
                    "Alpha metadata points to an unsupported signal_store_path. "
                    "Re-run alpha generation or signal backfill to persist the "
                    "signal in a supported location."
                ),
            },
        )
    backend = None if local_signals_dir is not None else get_storage_backend_for_decay()

    def _build() -> object:
        if local_signals_dir is not None:
            r = load_signal_scores(signal_key, base_dir=local_signals_dir)
        else:
            r = load_signal_scores(signal_key, backend=backend)
        if r is None:
            return _NOT_FOUND
        df, _defn = r
        s_series = df.mean(axis=1).dropna()
        ret_series = s_series.pct_change().dropna()
        common_idx = s_series.index.intersection(ret_series.index)
        if len(common_idx) < ALPHA_DECAY_MIN_COMMON_POINTS:
            return (len(common_idx), _INSUFFICIENT)
        return compute_alpha_decay_curve(s_series.loc[common_idx], ret_series.loc[common_idx])

    result = await asyncio.to_thread(
        _cached,
        f"signal_decay:{resolved_worldview_id or worldview_id or 'unknown'}:{alpha_id}",
        SIGNAL_DECAY_CACHE_TTL,
        _build,
    )

    if result is _NOT_FOUND:
        return JSONResponse(
            status_code=404,
            content={
                "error": "signal_not_found",
                "alpha_id": alpha_id,
                "worldview_id": resolved_worldview_id,
                "message": (
                    "Signal scores not found. Run a backtest or alpha-mining "
                    "campaign to produce the signal series before requesting "
                    "the decay curve."
                ),
            },
        )
    if isinstance(result, tuple) and result[1] is _INSUFFICIENT:
        available = result[0]
        return JSONResponse(
            status_code=422,
            content={
                "error": "insufficient_data",
                "alpha_id": alpha_id,
                "worldview_id": resolved_worldview_id,
                "min_required_points": ALPHA_DECAY_MIN_COMMON_POINTS,
                "available_points": int(available),
                "message": (
                    f"Need at least {ALPHA_DECAY_MIN_COMMON_POINTS} common "
                    f"points between signal and returns; have {available}."
                ),
            },
        )
    return JSONResponse(content=result)


# ---------------------------------------------------------------------------
# Trade Explainability — /api/trades/{trade_id}/explain
# ---------------------------------------------------------------------------


@app.get("/api/trades/{trade_id}/explain")
async def get_trade_explanation(trade_id: str):
    """Return a structured trade explanation when implemented; until then,
    the endpoint advertises that the feature is not yet wired so clients
    can render an empty-state instead of synthetic data."""
    raise HTTPException(
        status_code=501,
        detail={
            "error": "not_implemented",
            "trade_id": trade_id,
            "message": (
                "Trade explainability is not yet implemented. The UI should "
                "display an empty state until the explainer pipeline is "
                "wired through ExplainEngine."
            ),
        },
    )


# ---------------------------------------------------------------------------
# Strategy Fork & Lineage — /api/strategies/{id}/fork, /api/strategies/{id}/lineage
# ---------------------------------------------------------------------------


_FORK_ID_RE = re.compile(r"^[a-zA-Z0-9_\-]{1,80}$")


class ForkStrategyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_id: str
    param_overrides: dict = {}
    description: str = ""


@app.post("/api/strategies/{strategy_id}/fork")
async def fork_strategy(
    strategy_id: str,
    body: ForkStrategyRequest,
    mode: Optional[str] = Query(
        default=None,
        description="Disambiguates paper vs live when two configs share a stem.",
    ),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Fork a strategy config in the caller's rivus-database strategies dir.

    Loads the source config, merges ``param_overrides`` into
    ``strategy_params``, stamps the result with the new ``strategy_id`` and
    ``display_name``, resets mode to ``"paper"`` (forks are new strategies that
    must go through the paper gate before going live), and writes the new
    config atomically to the caller's strategies directory.

    Returns a deploy-template summary (same shape as
    ``GET /api/deploy/templates``).
    """
    new_id = body.new_id.strip()
    if not _FORK_ID_RE.match(new_id):
        raise HTTPException(
            status_code=400,
            detail="new_id must be 1–80 characters: letters, digits, underscores, or hyphens",
        )

    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")

    # Resolve source config from the caller's StrategyConfigStore partition.
    tmpl = _resolve_deploy_template(strategy_id, mode, caller_user_id)

    try:
        config = _load_config_by_path(tmpl["config_path"])
    except (OSError, json.JSONDecodeError, FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=500, detail=f"Failed to read source config: {exc}")
    if not isinstance(config, dict):
        raise HTTPException(status_code=500, detail="Source config is not a JSON object")

    config_store = _get_strategy_config_store()
    if config_store.get(caller_user_id, new_id) is not None:
        raise HTTPException(
            status_code=409,
            detail=f"A strategy with id '{new_id}' already exists in your strategy store",
        )

    # Build the forked config: shallow-merge param_overrides into strategy_params,
    # stamp the new strategy_id and display_name, reset to paper mode.
    forked = dict(config)
    if body.param_overrides:
        existing_params = forked.get("strategy_params") or {}
        forked["strategy_params"] = {**existing_params, **body.param_overrides}
    forked["strategy_id"] = new_id
    if body.description:
        desc = body.description.strip()
        if len(desc) > 80 or "\n" in desc or "\r" in desc:
            raise HTTPException(
                status_code=400,
                detail="description must be 1–80 characters, no newlines",
            )
        forked["display_name"] = desc
    else:
        src_name = config.get("display_name") or config.get("strategy_name") or strategy_id
        forked["display_name"] = f"{src_name} (fork)"
    # Forks start as paper — they need the full paper gate before going live.
    meta = forked.get("_meta")
    if not isinstance(meta, dict):
        meta = {}
    meta["mode"] = "paper"
    meta["parent_id"] = strategy_id  # lineage chain — walked by GET .../lineage
    forked["_meta"] = meta
    forked.pop("mode", None)  # strip legacy top-level mode field

    try:
        config_store.create(caller_user_id, new_id, forked)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    _invalidate_cache(f"deploy_templates:{caller_user_id}")

    result = _load_deploy_template_from_dict(new_id, forked, "paper")
    if result is None:
        raise HTTPException(status_code=500, detail="Failed to build forked strategy template")
    result["config_path"] = f"{_USER_STRATEGY_STORE_SENTINEL}{caller_user_id}:{new_id}"
    return result


@app.get("/api/strategies/{strategy_id}/lineage")
async def get_strategy_lineage(
    strategy_id: str,
    mode: Optional[str] = Query(default=None),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return the fork ancestry chain for a strategy from the caller's store configs.

    Walks ``_meta.parent_id`` up the chain (cycle-safe). Returns the chain
    in root-first order. A strategy with no parent returns ``[strategy_id]``.
    """
    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")

    # Load all user strategy configs from the store once (single partition scan).
    config_store = _get_strategy_config_store()
    all_configs = config_store.list(caller_user_id)
    by_id: dict[str, dict] = {
        cfg["config_id"]: cfg
        for cfg in all_configs
        if isinstance(cfg, dict) and isinstance(cfg.get("config_id"), str)
    }
    if strategy_id not in by_id:
        raise HTTPException(status_code=404, detail=f"Strategy '{strategy_id}' not found")

    chain: list[str] = []
    current_id: Optional[str] = strategy_id
    seen: set[str] = set()
    while current_id and current_id not in seen:
        seen.add(current_id)
        chain.append(current_id)
        cfg_cur = by_id.get(current_id)
        if cfg_cur is None:
            break
        current_id = (cfg_cur.get("_meta") or {}).get("parent_id")

    chain.reverse()  # root-first
    return {"strategy_id": strategy_id, "lineage": chain}


# ---------------------------------------------------------------------------
# Activity Feed — /api/activity
# ---------------------------------------------------------------------------

ACTIVITY_CAP = 20


@app.get("/api/activity")
async def get_activity(
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    # Authenticated, per-caller feed: an anonymous caller is rejected with 401
    # (ADR-025 removed the user-less "system" result partition, so there is no
    # safe shared view to serve). ``_collect_backtest_jobs(caller_user_id)``
    # surfaces in-memory active jobs + the caller's job-store meta + the caller's
    # own ResultIndex partition. The ``activity_backtest_jobs`` cache key is
    # scoped per caller so tenants never share a cached feed.
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    items = []

    backtest_jobs = await run_blocking(
        _cached,
        f"activity_backtest_jobs:{caller_user_id}",
        BACKTESTS_CACHE_TTL,
        lambda: _collect_backtest_jobs(caller_user_id),
    )
    for job_id, job in backtest_jobs.items():
        # Ownership filter: _collect_backtest_jobs merges the process-global
        # _backtest_jobs dict and the shared "*" durable-list cache, both of
        # which can contain other tenants' jobs. Mirror the list endpoints
        # (_collect_visible_backtest_entries) and skip non-owned jobs so an
        # authed caller only ever sees their own jobs in the activity feed.
        if not _ownership_check_read(caller_user_id, job.get("user_id")):
            continue
        result = job.get("result")
        if result and isinstance(result, dict):
            summary = f"Sharpe {result.get('sharpe', 'N/A')}"
        else:
            summary = None
        items.append(
            {
                "id": job_id,
                "type": "backtest",
                "subject": job.get("strategy_id", "unknown"),
                "status": job.get("status", "unknown"),
                "started_at": job.get("created_at", ""),
                "result_summary": summary,
            }
        )

    # Same ownership rule as the backtest half above, for the same reason:
    # The engine registry is process-global and holds every tenant's engines, so an
    # unscoped merge put other tenants' engine_id/strategy_id/status/created_at
    # into an authenticated per-caller feed (RV-engine-tenant-leak-b25f).
    for engine_id, engine in _engines_visible_to(caller_user_id):
        items.append(
            {
                "id": engine_id,
                "type": "paper",
                "subject": engine.get("strategy_id", "unknown"),
                "status": engine.get("status", "unknown"),
                "started_at": engine.get("created_at", ""),
                "result_summary": None,
            }
        )

    items.sort(key=lambda x: x.get("started_at", ""), reverse=True)
    return items[:ACTIVITY_CAP]


# ---------------------------------------------------------------------------
# Enriched backtest listing — /api/backtests
# ---------------------------------------------------------------------------


def _result_index_job(strategy_id: str, entry: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize one ``BacktestResultStore`` summary into a job dict (ADR-025).

    Shared by :func:`_iter_result_index_jobs` and the single-job lazy lookup
    so the store → job-dict shape lives in exactly one place. Jobs built here
    are tagged ``hydrated: True`` — they are historical summaries with no
    job-store meta to update (so e.g. promote rejects them).

    ``entry`` is the full ``summary_data`` payload persisted by the runner, so
    metric field names are the canonical summary names (``sharpe_ratio``,
    ``total_return_pct``, ``max_drawdown_pct``, ``rt_profit_factor``,
    ``rt_win_rate``).

    ``result`` delegates to :func:`project_backtest_result_summary` (ADR-122)
    so this call site shares the single summary→result projection with every
    other reader instead of hand-copying a subset of its fields; it returns
    ``None`` when ``entry`` matches neither the full-P&L nor alpha-only shape.
    """
    from rivus.backtest_result_projection_adapter import project_backtest_result_summary

    job_id = entry.get("ts") or f"hydrated-{strategy_id}"
    return {
        "job_id": job_id,
        "strategy_id": strategy_id,
        "start_date": entry.get("backtest_start") or "",
        "end_date": entry.get("backtest_end") or "",
        "initial_capital": 0,
        "config_overrides": {"instruments": entry.get("instruments", [])},
        "status": "completed",
        "created_at": entry.get("written_at") or entry.get("ts") or "",
        "result": project_backtest_result_summary(entry),
        "logs": [],
        "hydrated": True,
        "result_key": entry.get("result_key"),
        # Hydrated summaries may predate per-user attribution. Do not invent
        # ownership: rows without user_id remain unowned and are hidden from
        # non-admin callers by the normal ownership filter.
        "user_id": entry.get("user_id"),
    }


def _iter_result_index_jobs(caller_user_id: Optional[str] = None) -> list[Dict[str, Any]]:
    """Read the backtest-result store into job dicts (ADR-025).

    Read-only replacement for the retired ResultIndex scan. Reads the CALLER's
    own partition (``pk=enc_user_id``) so a user sees ONLY their own runs. There
    is no user-less partition: an anonymous caller (``caller_user_id=None``) gets
    an EMPTY list rather than reading a shared namespace — the in-memory and
    job-store job sources still serve unauthenticated reads. Uses
    ``BacktestResultStore.latest_per_strategy()`` so each strategy's newest run
    surfaces as one normalized job dict (lowest precedence — memory and the job
    store both win over these summaries on dedup).
    """
    if not caller_user_id:
        return []

    from flow_framework.v3.paths import get_backtest_result_store

    store = get_backtest_result_store(user_id=caller_user_id)
    latest_by_strategy = store.latest_per_strategy()
    return [
        _result_index_job(strategy_id, entry) for strategy_id, entry in latest_by_strategy.items()
    ]


def _result_index_jobs_by_id(caller_user_id: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    """Return store-derived jobs keyed by ``job_id`` for O(1) single-job lookup.

    Built from :func:`_iter_result_index_jobs` for the CALLER's partition
    (``caller_user_id=None`` → empty, since there is no user-less partition) and
    cached per-partition for ``BACKTESTS_CACHE_TTL`` seconds so a single-job
    lookup does not reload the store or linear-scan every entry on each call.
    """
    cache_key = f"result_index_jobs_by_id:{caller_user_id or '*'}"
    return _cached(
        cache_key,
        BACKTESTS_CACHE_TTL,
        lambda: {
            job_id: entry
            for entry in _iter_result_index_jobs(caller_user_id)
            if (job_id := entry.get("job_id"))
        },
    )


def _backtest_result_from_summary(summary: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Map a stored backtest summary into the API job ``result`` shape."""
    from rivus.backtest_result_projection_adapter import project_backtest_result_summary

    return project_backtest_result_summary(summary)


def _defer_to_recorded_backtest_terminal(
    job_id: str,
    meta: Dict[str, Any],
    computed_status: str,
) -> Dict[str, Any]:
    """Handle a lost terminal-CAS claim on a lazy read-heal path.

    A concurrent process (its daemon reconciler, or another lazy read) already
    recorded this job's terminal status. Re-read the persisted winner, refresh
    this process's possibly-stale in-memory ``_backtest_jobs`` entry from it (so
    subsequent reads short-circuit instead of re-racing every poll), log the
    same idempotent-skip event the reconciler uses, and return the winner's
    persisted meta. The caller must NOT write or fire a registry sync.
    """
    persisted = _get_backtest_job_store().load_backtest_meta(job_id)
    existing = _backtest_jobs.get(job_id)
    if persisted is not None and existing is not None:
        # In-place refresh: overlay the persisted terminal fields onto the live
        # entry (keeping in-memory-only keys like ``logs``) WITHOUT a
        # write-through re-persist — the winner already owns the durable row.
        existing.update(persisted)
    logger.info(
        "backtest.reconcile.terminal_already_recorded",
        extra={
            "job_id": job_id,
            "computed_status": computed_status,
            "recorded_status": (persisted or {}).get("status"),
            "recorded_by": (persisted or {}).get(BACKTEST_TERMINAL_MARKER_FIELD),
            "path": "lazy_read_heal",
        },
    )
    return persisted if persisted is not None else {**meta, "status": computed_status}


def _complete_backtest_from_result_store(
    job_id: str,
    meta: Dict[str, Any],
) -> Dict[str, Any]:
    """Hydrate a running/queued job from its job-scoped stored result if present.

    Cloud workers write stats to ``BacktestResultStore`` independently from the
    API process. If the in-memory reconciler is lost during rolling deploys or
    a different Cloud Run instance serves the read, the durable job row can stay
    ``queued`` even though the result was stored. This read-side reconciliation
    is job-scoped and tenant-scoped, so it cannot attribute another run's
    metrics to this job.

    Also advances the owning strategy out of ``BACKTESTING`` to ``IS_PASSED``
    (mirroring ``_flip_disk_zombie``'s failure-path sync): if the daemon
    reconciler thread never observes this job's success (e.g. it died with a
    server restart mid-backtest), this lazy read path is the only place that
    later discovers the completion, so it is also the only place left to
    advance the strategy record.

    Terminal-write integrity (AC1): the durable status write + registry sync are
    gated on the SAME ``cas_claim_backtest_terminal`` set-once marker the
    reconciler uses. Without it this lazy path is a second, un-gated terminal
    writer — a CAS-loser process whose in-memory row stayed stale non-terminal
    would blind-overwrite the winner's terminal status here (completed→failed→
    completed) and double-fire the sync. On a lost claim we defer to the
    recorded winner and skip both the write and the sync.
    """
    if meta.get("parent_batch_id"):
        return meta
    if meta.get("status") not in (_RUNNING_STATUS, _QUEUED_STATUS):
        return meta
    subdir = str(meta.get("backtest_results_subdir") or "").strip()
    if not subdir:
        return meta

    from flow_framework.v3.paths import get_backtest_result_store
    from flow_framework.v3.storage.user_partition import require_owner_user_id

    try:
        owner_user_id = require_owner_user_id(subdir, None)
        summary = get_backtest_result_store(user_id=owner_user_id).latest_for_result_prefix(
            f"backtest_results/{subdir}/"
        )
    except Exception as exc:  # noqa: BLE001 - hydration is opportunistic on read.
        logger.warning(
            "backtest_result_hydration_failed",
            extra={"job_id": job_id, "subdir": subdir, "error": str(exc)},
        )
        return meta
    if not isinstance(summary, dict):
        return meta

    result = _backtest_result_from_summary(summary)
    if result is None:
        return meta

    store = _get_backtest_job_store()
    recorded_by = f"{socket.gethostname()}:{os.getpid()}:completed(lazy)"
    from rivus.mcp.tools import _release_backtest_capacity

    updates = {
        "status": "completed",
        "result": result,
        "error": None,
        "finished_at": summary.get("written_at")
        or datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    # One conditional write for claim + status, same invariant as the
    # interrupted path below: the split claim-then-persist shape is what
    # stranded 51 rows on 2026-08-12. Losing here means another writer recorded
    # the terminal status, so release the (token-fenced, idempotent) slot and
    # defer to the recorded winner rather than writing anything.
    completed = store.conditional_terminalize_backtest(job_id, updates, recorded_by)
    if completed is None:
        _release_backtest_capacity(meta)
        return _defer_to_recorded_backtest_terminal(job_id, meta, "completed")
    if completed.get("status") != "completed":
        # Already terminal by another route (the row was terminal at read
        # time, not lost mid-write): same "another process already recorded
        # terminal" outcome _defer_to_recorded_backtest_terminal handles, so
        # refresh the possibly-stale in-memory entry the same way, or this
        # process's _backtest_jobs row never heals and every poll re-runs
        # this whole hydration. Interim harm-reduction only: see
        # RV-terminal-write-settlement-0afd (tasks/rivus.json) for the
        # settlement redesign this and its sibling in _flip_disk_zombie both
        # stand in for.
        existing = _backtest_jobs.get(job_id)
        if existing is not None:
            existing.update(completed)
        return completed

    from rivus.mcp.tools import _sync_strategy_registry_backtest_result

    _sync_strategy_registry_backtest_result(completed)
    # Release the admission slot as part of the terminal write (spec Deliverable
    # 1). ``_release_backtest_capacity`` is imported once above and is
    # token-fenced + idempotent; the acquire-side self-healing sweep is the
    # backstop when the token was never stamped onto the job row.
    _release_backtest_capacity(completed)
    # Mirror onto the logical job when this row is a retry attempt (ADR-181):
    # terminalizing the attempt alone leaves the logical row pinned queued.
    from rivus.mcp.tools import mirror_attempt_terminal_to_logical

    mirror_attempt_terminal_to_logical(
        completed,
        final_status="completed",
        result=result,
        finished_at=str(updates["finished_at"]),
        recorded_by_suffix="completed(lazy)",
    )
    return completed


def _flip_disk_zombie(job_id: str, meta: Dict[str, Any]) -> Dict[str, Any]:
    """Flip a disk-sourced running/queued job to interrupted (lazy, on read).

    Startup hydration no longer reclassifies zombies, so a backtest job left
    ``running``/``queued`` on disk (the worker died with the previous server,
    or a queued job never had a subprocess attached) is flipped the first time
    it is read — UNLESS its recorded pid is still alive, in which case the
    process outlived its server and is not a zombie at all (see the liveness
    guard below). The flip is persisted via ``update_backtest_meta`` so the
    next read is a no-op; if the meta has since vanished we mutate the in-hand
    dict. The flip is idempotent (running → interrupted), so the double-write
    between the list and single-job paths is harmless.

    Also reverts the owning strategy out of BACKTESTING (mirroring
    ``_cancel_job``/``_reconcile_backtest_job``): a server restart mid-backtest
    otherwise self-heals the job record to ``interrupted`` here while the
    strategy record stays stuck at lifecycle_state=BACKTESTING forever, since
    this lazy path never goes through the reconciler thread.

    Terminal-write integrity (AC1): the ``interrupted`` write + failure sync are
    gated on the ``cas_claim_backtest_terminal`` marker, exactly like the
    completed path above, so this lazy heal can never overwrite a terminal
    status another process already recorded (or double-fire the sync). A durable
    result found by ``_complete_backtest_from_result_store`` (which now resolves
    ANY terminal status, won or deferred) always wins over the interrupted flip.
    """
    if meta.get("parent_batch_id"):
        return meta
    if meta.get("status") not in (_RUNNING_STATUS, _QUEUED_STATUS):
        return meta
    completed = _complete_backtest_from_result_store(job_id, meta)
    if completed.get("status") not in (_RUNNING_STATUS, _QUEUED_STATUS):
        # A terminal status was already resolved on the completed path — either a
        # durable result we just recorded, or a concurrent winner we deferred to.
        # Never overwrite it with ``interrupted``.
        return completed
    # External-executor durability (RV-backtest-batch-durable-4239): a
    # running/queued backtest dispatched to AWS Batch executes independently of
    # this server process, so a redeploy/restart does NOT orphan it. Flipping it
    # to ``interrupted`` here — the lazy read/list heal path — would corrupt a
    # still-live job's durable state (and claim the terminal CAS marker so the
    # real result is later lost). Mirror the already-external-aware paths
    # (``_reconcile_backtest_jobs_at_startup`` path 2 and the ML
    # ``_load_ml_jobs_durable_rows`` hydrate): leave a fresh
    # cloud job untouched; only a job that has clearly outlived the Batch
    # deadline (``_cloud_job_is_dead``) is a genuine zombie and still reaped
    # below. Local mode falls through to the pid-liveness check next.
    if _external_executor_mode() and not _cloud_job_is_dead(meta):
        return completed
    # Local-mode liveness. This function used to assume "a restart truly kills
    # the in-process subprocess" and flip on that assumption alone, with no pid
    # check. That is false now that the backtest child is spawned with
    # ``start_new_session=True`` (ADR-100, ``mcp/backtest_worker_core.py``): the
    # child no longer dies with a group-directed server kill, so a recorded pid
    # that is still alive means a real process outlived its server.
    #
    # Mislabelling that live process ``interrupted`` is not a cosmetic error —
    # ``interrupted`` is in ``_WORKER_TERMINAL`` and ``_cancel_job``
    # short-circuits on any terminal status, so the orphan becomes permanently
    # uncancellable through the product and runs to the backtest timeout cap
    # while its row reports a terminal state. Leave it alone; a later read
    # reaps it once the pid is genuinely gone.
    #
    # ``_pid_value_is_alive`` (not ``_is_pid_alive``) is deliberate: a row with
    # no recorded pid — a queued job that never had a subprocess attached — is
    # treated as dead and still heals, which is this function's documented job.
    # Placement before ``cas_claim_backtest_terminal`` is also deliberate:
    # claiming the terminal marker and then returning would make the job's own
    # real terminal write a CAS loser and discard its result.
    if _pid_value_is_alive(meta.get("pid")):
        return completed
    store = _get_backtest_job_store()
    recorded_by = f"{socket.gethostname()}:{os.getpid()}:interrupted(lazy)"
    from rivus.mcp.tools import _release_backtest_capacity

    updates = {"status": _INTERRUPTED_STATUS, "error": _INTERRUPTED_ERROR}
    # ONE conditional write claims the marker and persists the status. The
    # previous shape — cas_claim_backtest_terminal, then a separate persist
    # guarded by ``if store.load_backtest_meta(job_id) is None`` — is what
    # stranded 51 production rows on 2026-08-12: the marker landed, the
    # persist took the in-memory branch, and the set-once marker then made the
    # row unrepairable forever.
    #
    # That guard was not merely racy, it was unreachable-by-truth:
    # ``conditional_set_field`` predicates on ``content_type == json``, so a
    # WON claim already proves the row exists. A ``None`` there could only ever
    # be a swallowed read error, and the branch turned it into silent data
    # loss. Nothing replaces it — a genuinely absent row now simply loses the
    # conditional write and defers, like any other non-winner.
    flipped = store.conditional_terminalize_backtest(job_id, updates, recorded_by)
    if flipped is None:
        # Not the winner (or the row is gone): release the slot — token-fenced
        # and idempotent — and defer to whoever recorded the terminal status.
        _release_backtest_capacity(meta)
        return _defer_to_recorded_backtest_terminal(job_id, meta, _INTERRUPTED_STATUS)
    if flipped.get("status") != _INTERRUPTED_STATUS:
        # Already terminal by another route (the row was terminal at read
        # time, not lost mid-write) — same "another process already recorded
        # terminal" outcome _defer_to_recorded_backtest_terminal handles for
        # the None branch above, so refresh the possibly-stale in-memory
        # entry the same way here too. Interim harm-reduction only: see
        # RV-terminal-write-settlement-0afd (tasks/rivus.json) for the
        # settlement redesign this and its sibling in
        # _complete_backtest_from_result_store both stand in for.
        existing = _backtest_jobs.get(job_id)
        if existing is not None:
            existing.update(flipped)
        return flipped
    from rivus.mcp.tools import _sync_strategy_registry_backtest_failure

    _sync_strategy_registry_backtest_failure({**flipped, "status": "failed"})
    # Release the admission slot as part of the terminal write (spec Deliverable
    # 1). ``_release_backtest_capacity`` is imported once above and is
    # token-fenced + idempotent; the acquire-side self-healing sweep is the
    # backstop when the token was never stamped onto the job row.
    _release_backtest_capacity(flipped)
    # Mirror onto the logical job when this row is a retry attempt (ADR-181).
    from rivus.mcp.tools import mirror_attempt_terminal_to_logical

    mirror_attempt_terminal_to_logical(
        flipped,
        final_status=_INTERRUPTED_STATUS,
        error=_INTERRUPTED_ERROR,
        finished_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        recorded_by_suffix="interrupted(lazy)",
    )
    return flipped


def _active_backtest_attempt(job_id: str, meta: Dict[str, Any]) -> tuple[str, Dict[str, Any]]:
    """Resolve the physical attempt row that currently speaks for ``job_id``.

    Returns ``(job_id, meta)`` unchanged when no retry ever happened (the
    attempt IS the logical row) or when the recorded attempt row has vanished
    from the store — the caller then behaves exactly as it did before retries
    existed. See ADR-181 for the durable identity model.
    """
    attempt_id = meta.get("active_attempt_job_id")
    if not isinstance(attempt_id, str) or not attempt_id or attempt_id == job_id:
        return job_id, meta
    attempt_meta = _get_backtest_job_store().load_backtest_meta(attempt_id)
    if not isinstance(attempt_meta, dict):
        return job_id, meta
    # ``load_backtest_meta`` does not guarantee the id is echoed inside the row.
    attempt_meta["job_id"] = attempt_id
    attempt_meta["logical_backtest_job_id"] = job_id
    return attempt_id, attempt_meta


@dataclass(frozen=True)
class _BacktestStartupRecoverySummary:
    """Per-path outcome of one ``_reconcile_backtest_jobs_at_startup`` sweep.

    ``healed`` counts only the jobs whose on-disk terminal status changed this
    sweep -- paths 1 (``completed_job_ids``) and 3 (``flipped_job_ids``).
    Re-attaching a reconciler (path 2, ``reattached_job_ids``) does not change
    the disk status, so it is excluded from ``healed`` -- this mirrors the
    original full-scan sweep's (PR #349) healed-count semantics exactly.
    """

    completed_job_ids: tuple[str, ...]
    reattached_job_ids: tuple[str, ...]
    flipped_job_ids: tuple[str, ...]
    skipped_job_ids: tuple[str, ...]

    @property
    def healed(self) -> int:
        return len(self.completed_job_ids) + len(self.flipped_job_ids)


def _reconcile_backtest_jobs_at_startup(
    worker_url: Optional[str],
    *,
    start_reconciler: Callable[[str, str], None] = _start_backtest_reconciler,
) -> _BacktestStartupRecoverySummary:
    """Consolidated startup sweep for backtest jobs left non-terminal by a lost process.

    Replaces the two startup-recovery mechanisms that previously shipped
    independently and overlapped: a full-history-scan lazy-flip sweep
    (PR #349) and a status-filtered reconciler re-attach sweep (PR #352).
    Enumerates ONLY via ``list_backtest_jobs_with_status`` for the
    non-terminal statuses (``_BACKTEST_NONTERMINAL`` -- ``queued``/``running``)
    -- never the unbounded ``list_backtest_jobs()`` full-history iterator --
    and applies exactly one of three mutually-exclusive healing paths per job:

      1. **Complete from a durable result** (``_complete_backtest_from_result_store``)
         when the worker already wrote a stored result, even though the
         in-memory reconciler that would normally observe it died with the
         previous process.
      2. **Re-attach a live reconciler** (external executor mode only, job not
         yet ``_cloud_job_is_dead``, no durable result found via path 1) --
         hydrates the job into ``_backtest_jobs`` and re-spawns
         ``_start_backtest_reconciler`` so a job that later reaches a true
         terminal state on the worker is finalized correctly instead of
         sticking at ``queued``/``running`` forever.
      3. **Flip a genuinely-dead zombie** to ``interrupted``
         (``_flip_disk_zombie``) -- local-mode jobs (a restart always kills
         the local process) and external jobs that have clearly outlived the
         Batch reap deadline.

    **Precedence (critical -- do not reorder):** for an external, possibly-
    still-alive job, the durable-result check (path 1) always runs BEFORE the
    reattach decision (path 2). A job whose worker already finished but whose
    reconciler thread died before writing the terminal status must be
    completed immediately from the result already on disk, not re-attached to
    a reconciler that polls a possibly-torn-down worker record.

    **Hydration rule (AC4):** ``_backtest_jobs`` is populated ONLY for path-2
    (reattached) jobs -- the reconciler needs a live in-memory row to satisfy
    its own idempotency guard (``_reconcile_backtest_job``'s guard #1). Jobs
    healed to a terminal state by paths 1/3 are never added to
    ``_backtest_jobs``, preserving the active-only in-memory design: that dict
    holds only jobs whose lifecycle is still owned by a live thread in this
    process.

    ``worker_url`` is resolved by the caller (``_lifespan``, via
    ``_get_compute_worker_url()``) rather than inside this function, keeping
    this a pure, directly unit-testable per-job router and keeping the HTTP-
    boundary ``HTTPException`` signalling out of DynamoDB + in-memory state
    routing. When ``None`` (no compute worker configured), external+alive
    jobs with no durable result are left completely untouched (counted in
    ``skipped_job_ids``, logged as a warning) rather than being incorrectly
    flipped -- dead externals and all local-mode jobs are unaffected by
    ``worker_url`` and still heal via paths 1/3.

    Lives in ``rivus.server`` (not ``rivus.mcp.tools``) because two of the
    three paths call the flip/complete primitives defined here, and the
    server -> tools top-level import edge already exists for the reconciler
    machinery -- the reverse direction would require lazy server imports.
    """
    store = _get_backtest_job_store()
    external = _external_executor_mode()
    completed: list[str] = []
    reattached: list[str] = []
    flipped: list[str] = []
    skipped: list[str] = []

    for status in sorted(_BACKTEST_NONTERMINAL):
        for job_id, meta in store.list_backtest_jobs_with_status(status):
            # A durable pending retry has not been submitted to the worker.
            # It is owned exclusively by the profile-admission scheduler in
            # ``_recover_backtest_batches_at_startup``; reattaching a generic
            # reconciler here would poll a guaranteed-absent worker row and
            # falsely terminalize its still-queued logical backtest.
            if meta.get("backtest_admission_pending") is True:
                skipped.append(job_id)
                continue
            if meta.get("parent_batch_id"):
                skipped.append(job_id)
                continue
            logical_id = meta.get("logical_backtest_job_id")
            if isinstance(logical_id, str) and logical_id and logical_id != job_id:
                # A physical retry attempt. Its LOGICAL row is visited by this
                # same sweep and owns the routing decision for both rows, so
                # handling the attempt here as if it were a job would spawn a
                # second reconciler for the same execution.
                skipped.append(job_id)
                continue
            # Durable identity (ADR-181): a logical job whose live execution is
            # a retry attempt carries no Batch id of its own, so every liveness
            # and reconciliation decision below must be made about the ACTIVE
            # ATTEMPT row, never the logical row. Reading the logical row here
            # is what pinned 30 production jobs at ``queued`` from 2026-08-12:
            # it never looked dead, so path 2 re-attached a reconciler to an id
            # the worker had never heard of and path 3's zombie flip was
            # unreachable forever.
            attempt_id, attempt_meta = _active_backtest_attempt(job_id, meta)
            # This sweep exists for rows THIS process lost track of. A job it is
            # already reconciling has a live thread that owns every decision
            # below, so touching it here is pure interference: path 2's
            # unconditional ``_backtest_jobs[attempt_id] = dict(attempt_meta)``
            # would overwrite in-memory state that thread is accumulating, and
            # path 1's result-store read would repeat every tick for nothing.
            #
            # Harmless at startup, where the ownership set is empty by
            # construction — this only takes effect on the recurring tick added
            # for orphan healing.
            if _backtest_reconciler_owns(attempt_id):
                skipped.append(job_id)
                continue
            if attempt_meta.get("status") in _WORKER_TERMINAL:
                # The attempt already finished; only the mirror is missing.
                from rivus.mcp.tools import mirror_attempt_terminal_to_logical

                mirror_attempt_terminal_to_logical(
                    attempt_meta,
                    final_status=str(attempt_meta["status"]),
                    result=attempt_meta.get("result"),
                    error=attempt_meta.get("error"),
                    finished_at=str(
                        attempt_meta.get("finished_at")
                        or datetime.datetime.now(datetime.timezone.utc).isoformat()
                    ),
                    recorded_by_suffix="startup_recovery",
                )
                flipped.append(job_id)
                logger.info(
                    "backtest.startup_recovery.mirrored_terminal_attempt",
                    extra={
                        "job_id": job_id,
                        "attempt_job_id": attempt_id,
                        "attempt_status": attempt_meta.get("status"),
                    },
                )
                continue
            if external and not _cloud_job_is_dead(attempt_meta):
                result = _complete_backtest_from_result_store(job_id, meta)
                if result.get("status") == "completed":
                    completed.append(job_id)
                    logger.info(
                        "backtest.startup_recovery.completed",
                        extra={"job_id": job_id, "prior_status": status},
                    )
                    continue

                if worker_url is None:
                    skipped.append(job_id)
                    logger.warning(
                        "backtest.startup_recovery.skipped_no_worker_url",
                        extra={"job_id": job_id, "prior_status": status},
                    )
                    continue

                # PATH 2: re-attach a live reconciler. Hydrate BEFORE spawning
                # -- _reconcile_backtest_job's idempotency guard #1 checks
                # `_backtest_jobs.get(job_id) is None` and no-ops if so, so the
                # hydration must land first or the freshly-spawned reconciler
                # immediately no-ops on its own job.
                #
                # The reconciler polls the worker by the id it was dispatched
                # under -- the ACTIVE ATTEMPT id -- matching the two batch
                # reattach paths (``_reattach_active_backtest_batch_child`` /
                # ``_reattach_independent_batch_children``). Its terminal write
                # then mirrors onto the logical row via
                # ``mirror_attempt_terminal_to_logical``.
                _backtest_jobs[attempt_id] = dict(attempt_meta)
                start_reconciler(worker_url, attempt_id)
                reattached.append(attempt_id)
                logger.info(
                    "backtest.startup_recovery.reattached",
                    extra={
                        "job_id": job_id,
                        "attempt_job_id": attempt_id,
                        "prior_status": status,
                    },
                )
                continue

            # Local mode, OR external-and-definitely-dead: no live process
            # could still be writing to this job, so re-attaching a
            # reconciler is never correct here. _flip_disk_zombie already
            # implements "try complete, else flip" as one call, so paths 1
            # and 3 share this single call site for this branch.
            # Flip the ACTIVE ATTEMPT, not the logical row: its own terminal
            # write mirrors across (ADR-181). When no retry ever happened the
            # attempt IS the logical row and this is the historical behaviour.
            result = _flip_disk_zombie(attempt_id, attempt_meta)
            if result.get("status") == "completed":
                completed.append(job_id)
                logger.info(
                    "backtest.startup_recovery.completed",
                    extra={"job_id": job_id, "prior_status": status},
                )
            else:
                flipped.append(job_id)
                logger.info(
                    "backtest.startup_recovery.flipped",
                    extra={
                        "job_id": job_id,
                        "prior_status": status,
                        "new_status": result.get("status"),
                    },
                )

    summary = _BacktestStartupRecoverySummary(
        completed_job_ids=tuple(completed),
        reattached_job_ids=tuple(reattached),
        flipped_job_ids=tuple(flipped),
        skipped_job_ids=tuple(skipped),
    )
    logger.info(
        "backtest.startup_recovery.summary",
        extra={
            "completed": len(completed),
            "reattached": len(reattached),
            "flipped": len(flipped),
            "skipped_no_worker_url": len(skipped),
            "healed": summary.healed,
        },
    )
    return summary


def _lookup_backtest_job(
    job_id: str, caller_user_id: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """Resolve a single backtest job lazily: memory → job store → ResultIndex.

    Active jobs live in ``_backtest_jobs`` (with live ``logs``) and win — they
    are returned untouched. Otherwise the on-disk job store is consulted via
    ``load_backtest_meta`` (applying the lazy zombie flip), then the
    ResultIndex summaries. The ResultIndex fallback reads the caller's own
    result partition (``caller_user_id`` → ``pk=enc_user_id``); an anonymous
    caller (``None``) reads no result partition at all (there is no user-less
    partition), so it never surfaces another tenant's run (ADR-025). Returns
    ``None`` when the job_id is unknown everywhere (callers raise 404).
    """
    job = _backtest_jobs.get(job_id)
    if job is not None:
        if _JOB_ID_RE.fullmatch(job_id) and job.get("status") in (_RUNNING_STATUS, _QUEUED_STATUS):
            durable = _get_backtest_job_store().load_backtest_meta(job_id)
            if durable is not None and durable.get("backtest_results_subdir"):
                job = {**job, "backtest_results_subdir": durable.get("backtest_results_subdir")}
        return _complete_and_heal_backtest_job(job_id, job)

    # The job store only accepts ids matching ``_JOB_ID_RE`` (no underscores).
    # ResultIndex/hydrated jobs use the ``ts`` field (``YYYYMMDD_HHMMSS``) as
    # their job_id, which always contains an underscore — passing those to
    # ``load_backtest_meta`` would raise ValueError. Skip the store lookup for
    # non-matching ids and fall straight through to the ResultIndex path.
    if _JOB_ID_RE.fullmatch(job_id):
        meta = _get_backtest_job_store().load_backtest_meta(job_id)
        if meta is not None:
            # ADR-181: a logical job whose live execution is a retry attempt
            # carries no liveness of its own. Flipping the LOGICAL row here is
            # what burned the terminal marker onto 51 rows that then stayed
            # ``queued`` forever. Decide about the ACTIVE ATTEMPT, exactly as
            # the sweep already does, and only flip when the attempt IS the row.
            attempt_id, attempt_meta = _active_backtest_attempt(job_id, meta)
            if attempt_id == job_id:
                meta = _flip_disk_zombie(job_id, meta)
            else:
                _flip_disk_zombie(attempt_id, attempt_meta)
                refreshed = _get_backtest_job_store().load_backtest_meta(job_id)
                meta = refreshed if refreshed is not None else meta
            meta["job_id"] = job_id
            return meta

    return _result_index_jobs_by_id(caller_user_id).get(job_id)


def _collect_backtest_jobs(caller_user_id: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    """Merge backtest jobs from all read sources, memory winning on dedup.

    Precedence (lowest → highest): ResultIndex summaries, job-store meta, then
    in-memory active jobs. Disk-sourced running/queued jobs are flipped to
    interrupted (and the flip persisted). Used by the list endpoints
    (``/api/backtests``, legacy ``/backtests``) and the activity feed so
    historical jobs remain visible after startup hydration was removed.
    """
    scope = caller_user_id or "*"
    if not _should_async_backtest_jobs_durable_hydration():
        merged = _load_backtest_jobs_durable_rows(scope, caller_user_id)
        for job_id, job in snapshot_backtest_jobs().items():
            merged[job_id] = _complete_and_heal_backtest_job(job_id, job)
        return merged

    value, _hydrating = _backtest_jobs_cache.read(scope, caller_user_id)
    if value is None and scope != "*":
        value = _backtest_jobs_cache.peek("*")
    merged: Dict[str, Dict[str, Any]] = dict(value or {})
    for job_id, job in snapshot_backtest_jobs().items():
        merged[job_id] = _complete_and_heal_backtest_job(job_id, job)
    return merged


def _complete_and_heal_backtest_job(job_id: str, job: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve ``job`` via ``_complete_backtest_from_result_store`` and, on a
    freshly-discovered completion, heal ``_backtest_jobs`` in place.

    Mirrors the self-heal ``_lookup_backtest_job`` already performs on its
    single-job path. Without this, a job that completed while its owning
    in-memory entry is never touched by ``_lookup_backtest_job`` (e.g. only
    ever observed through the polled list endpoints) stays ``running``/
    ``queued`` in ``_backtest_jobs`` forever, so every poll re-runs the full
    result-store hydration and re-triggers the strategy-registry sync write.
    """
    if job.get("parent_batch_id"):
        return job
    completed = _complete_backtest_from_result_store(job_id, job)
    if completed.get("status") == "completed" and completed is not job:
        _backtest_jobs[job_id] = completed
    return completed


def _should_async_backtest_jobs_durable_hydration() -> bool:
    """Use non-blocking durable hydration only for the real DynamoDB job store."""
    return _get_backtest_job_store().__class__.__name__ == "RivusJobStore"


def _load_backtest_jobs_durable_rows(
    scope: str,
    caller_user_id: Optional[str],
) -> Dict[str, Dict[str, Any]]:
    merged: Dict[str, Dict[str, Any]] = {}
    for entry in _iter_result_index_jobs(caller_user_id):
        job_id = entry.get("job_id")
        if job_id:
            merged[job_id] = entry
    store = _get_backtest_job_store()
    if caller_user_id and hasattr(store, "list_backtest_jobs_for_user"):
        durable_rows = list(store.list_backtest_jobs_for_user(caller_user_id))
    else:
        durable_rows = list(store.list_backtest_jobs())
    for job_id, meta in durable_rows:
        if meta.get("parent_batch_id"):
            continue
        # Same ADR-181 dereference as _lookup_backtest_job: never flip a logical
        # row whose active execution is a separate attempt.
        attempt_id, attempt_meta = _active_backtest_attempt(job_id, meta)
        if attempt_id == job_id:
            merged[job_id] = _flip_disk_zombie(job_id, meta)
        else:
            _flip_disk_zombie(attempt_id, attempt_meta)
            refreshed = store.load_backtest_meta(job_id)
            merged[job_id] = refreshed if refreshed is not None else meta
    return merged


# Presence in this cache IS the "scope is hydrated" marker (ADR-211) — never
# inferred from truthiness of the loaded rows, since a legitimately-empty scan
# is a fully-hydrated result.
_backtest_jobs_cache: _SwrCache[Dict[str, Dict[str, Any]]] = _SwrCache(
    max_entries=_DURABLE_JOB_LIST_CACHE_MAX_SCOPES,
    loader=_load_backtest_jobs_durable_rows,
    thread_name_prefix="backtest-jobs-hydrate",
)


def update_active_backtest_job_metadata(
    job_id: str, updates: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Update an active backtest job and persist the nested metadata mutation.

    ``_backtest_jobs`` is a write-through mapping only for top-level
    assignment. In-place nested mutations do not persist, so callers that add
    metadata after job creation should use this helper instead of relying on a
    visually no-op reassignment such as ``_backtest_jobs[id] = dict(...)``.
    Returns the updated job, or ``None`` when the active job is not present.
    """
    job = _backtest_jobs.get(job_id)
    if job is None:
        return None
    updated = dict(job)
    updated.update(updates)
    _backtest_jobs[job_id] = updated
    return updated


def _build_backtest_entry(j: Dict[str, Any]) -> Dict[str, Any]:
    """Build the enriched dict shape returned by /api/backtests list + detail.

    Includes the accumulated ``logs`` list so the Backtests UI can render
    running-job progress on first load (before opening the SSE stream) and
    after navigating away and back. Missing ``logs`` keys — possible for
    jobs hydrated from disk — are substituted with an empty list.

    For a batch parent that splits into independent per-window children (a
    windowed/walk-forward backtest), the input job dict may also carry
    ``child_ids`` and ``windows``. When present as lists, they are passed
    through under the same keys so callers can discover per-window children.
    Both keys are omitted entirely (never set to ``None``) for non-batch jobs
    and stateful batch parents that don't persist these fields.

    ADR-154: an independent batch parent that terminalized with some but not
    all windows succeeding (``status`` == ``completed_with_gaps``) or that
    failed with at least one durable per-window failure carries
    ``excluded_windows`` — a list of ``{index, start, end, child_id, status,
    error}`` entries, one per excluded window. Passed through under the same
    conditional-presence convention as ``child_ids``/``windows`` — omitted
    (never ``null``) when absent from the input job dict, which includes
    every full-success (``status`` == ``completed``) parent.

    ADR-094: the input job dict may also carry ``batch_id`` (a caller-supplied
    grouping identity for individually-submitted jobs) and the internal
    AWS-Batch-OOM retry relationship (``logical_backtest_job_id``,
    ``active_attempt_job_id``, ``backtest_attempts``). All four are passed
    through under the same keys, conditionally present exactly like
    ``child_ids``/``windows`` — omitted (never ``null``) when absent from the
    input job dict.

    PM-batch-worker-crash-a117: failed Batch children also carry sanitized
    ``runtime_observability`` (ARN + per-attempt CloudWatch log_stream). Same
    omitted-not-null convention. Raw AWS ``statusReason`` text is not copied.
    """
    result = j.get("result") or None
    overrides = j.get("config_overrides") or {}
    config = {
        "strategy_name": j.get("strategy_id", "unknown"),
        "universe": overrides.get("instruments", []),
    }
    # Merge any extra overrides so POST /backtests can re-run with the same params
    for k, v in overrides.items():
        if k not in ("instruments",):
            config[k] = v
    deployed = bool(result.get("deployed")) if isinstance(result, dict) else False
    deployment_id = result.get("deployment_id") if isinstance(result, dict) else None
    logs = j.get("logs") or []
    entry: Dict[str, Any] = {
        "job_id": j.get("job_id", ""),
        "strategy_id": j.get("strategy_id", "unknown"),
        "status": j.get("status"),
        "start_date": j.get("start_date"),
        "end_date": j.get("end_date"),
        "created_at": j.get("created_at"),
        "config": config,
        "result": result,
        "error": j.get("error"),
        "deployed": deployed,
        "deployment_id": deployment_id,
        "logs": list(logs),
        # UI source tag: "alpha_mining" | "strategy_tuning" | None (hydrated
        # historical jobs loaded from disk do not have a source tag).
        "source": j.get("source"),
        # Metadata for job card display. strategy_display_name and config_name
        # are set for strategy_tuning jobs; strategy_family and universe are set
        # for all POST /backtests jobs (alpha_mining + strategy_tuning).
        "strategy_display_name": j.get("strategy_display_name"),
        "config_name": j.get("config_name"),
        "strategy_family": j.get("strategy_family"),
        "universe": j.get("universe"),
        "finished_at": j.get("finished_at"),
    }
    # Batch-parent windowed backtests (independent semantics) persist
    # child_ids/windows on the parent record. Surface them so callers can
    # discover per-window children instead of guessing the internal id format.
    # Omitted (not null) for non-batch jobs and stateful batch parents that
    # don't persist these fields.
    child_ids = j.get("child_ids")
    if isinstance(child_ids, list):
        entry["child_ids"] = child_ids
    windows = j.get("windows")
    if isinstance(windows, list):
        entry["windows"] = windows
    # ADR-154: excluded_windows (independent batch parent, some/all windows
    # failed/cancelled/interrupted). Same conditional-presence convention as
    # child_ids/windows above — omitted (not null) on a full-success parent.
    excluded_windows = j.get("excluded_windows")
    if isinstance(excluded_windows, list):
        entry["excluded_windows"] = excluded_windows
    # ADR-154: excluded_windows_truncated (bool) is present, and only ever
    # ``true``, when the true excluded-window count exceeded
    # MAX_BACKTEST_BATCH_EXCLUDED_WINDOW_ENTRIES and excluded_windows above
    # therefore does not list every excluded window. Same conditional-presence
    # convention — omitted (not null/false) whenever the parent's terminal
    # payload didn't set it, which includes every non-truncated parent.
    if j.get("excluded_windows_truncated") is True:
        entry["excluded_windows_truncated"] = True
    # ADR-094: batch_id (caller-supplied grouping identity) and the internal
    # AWS-Batch-OOM retry relationship, surfaced read-only. Omitted (not null)
    # when absent from the underlying job record.
    #
    # A ``days_per_job`` batch PARENT record (``job_type == "backtest_batch"``,
    # set by ``_create_stateful_backtest_batch``/``_create_independent_backtest_
    # batch``) already stores its OWN identity under the pre-existing
    # ``batch_id`` key (== its own ``job_id``, ADR-046/ADR-057) — a field that
    # predates and means something entirely different from ADR-094's
    # caller-supplied grouping tag. AC1 rejects ``batch_id`` whenever
    # ``days_per_job`` is set, so a batch parent can never legitimately carry
    # the ADR-094 tag; excluding ``job_type == "backtest_batch"`` here keeps
    # the two identically-named, differently-meaning fields from colliding on
    # read.
    batch_id = j.get("batch_id")
    if j.get("job_type") != "backtest_batch" and isinstance(batch_id, str) and batch_id:
        entry["batch_id"] = batch_id
    logical_id = j.get("logical_backtest_job_id")
    if isinstance(logical_id, str) and logical_id:
        entry["logical_backtest_job_id"] = logical_id
    active_attempt_id = j.get("active_attempt_job_id")
    if isinstance(active_attempt_id, str) and active_attempt_id:
        entry["active_attempt_job_id"] = active_attempt_id
    attempts = j.get("backtest_attempts")
    if isinstance(attempts, list):
        entry["backtest_attempts"] = attempts
    # PM-batch-worker-crash-a117: sanitized Batch runtime evidence (ARN +
    # per-attempt log_stream). Omitted, never null, when the row has none —
    # same conditional-presence convention as child_ids/windows. Raw AWS
    # statusReason text is NOT copied; classification lives on this object.
    raw_obs = j.get("runtime_observability")
    if isinstance(raw_obs, dict):
        sanitized_obs = sanitize_runtime_observability(raw_obs)
        if sanitized_obs.get("runtime") != "unavailable":
            entry["runtime_observability"] = sanitized_obs
    return entry


# ---------------------------------------------------------------------------
# Enriched strategy list — /api/strategies
# ---------------------------------------------------------------------------


def _derive_category(strategy_id: str) -> str:
    """Category: ml_* -> 'ml', *_cs -> 'portfolio_mgmt', else 'momentum'."""
    if strategy_id.startswith("ml_"):
        return "ml"
    if strategy_id.endswith("_cs"):
        return "portfolio_mgmt"
    return "momentum"


def _collect_alpha_ids_by_registry_key(user_id: Optional[str]) -> dict[str, list[str]]:
    """Map ``strategy_name`` -> ``alpha_ids`` from the caller's strategy configs.

    Reads from the user's StrategyConfigStore partition (if ``user_id`` is set)
    and, for each config whose ``strategy_name`` is a strategy catalog key,
    records the config's ``alpha_ids`` list (legacy ``alpha_signals`` is honored
    when ``alpha_ids`` is absent — same precedence the deploy-template
    summary uses).
    When multiple configs target the same registry key, the first non-empty list
    wins (DynamoDB list ordering is newest-first by created_at so the choice is
    deterministic).

    Returns ``{}`` for unauthenticated callers — the endpoint then surfaces
    an empty ``alpha_ids: []`` per entry, which is the documented contract.
    """
    if not user_id:
        return {}
    try:
        configs = _get_strategy_config_store().list(user_id)
    except Exception as exc:  # noqa: BLE001 — store errors must not crash the endpoint
        logger.warning("_collect_alpha_ids_by_registry_key store error for %s: %s", user_id, exc)
        return {}
    mapping: dict[str, list[str]] = {}
    for payload in configs:
        if not isinstance(payload, dict):
            continue
        registry_key = payload.get("strategy_name") or payload.get("strategy")
        if not isinstance(registry_key, str) or not registry_key:
            continue
        alpha_ids = payload.get("alpha_ids")
        if not isinstance(alpha_ids, list):
            alpha_ids = payload.get("alpha_signals")
        if not isinstance(alpha_ids, list):
            alpha_ids = []
        # Only string entries make it through — guards against malformed
        # configs slipping junk values into the JSON contract.
        cleaned = [a for a in alpha_ids if isinstance(a, str)]
        # First non-empty wins; never overwrite an already-populated entry
        # with a later empty config.
        existing = mapping.get(registry_key)
        if existing is None or (not existing and cleaned):
            mapping[registry_key] = cleaned
    return mapping


def _preferred_engine(engines: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    """Pick the one engine whose health/summary fields represent a strategy.

    Takes ``(engine_id, engine)`` pairs. Selection rule, in order: (1) prefer an
    engine whose status is still non-terminal, decided by the shared
    ``strategy_runtime_status.is_effectively_running_status`` predicate rather
    than a second inline status check; (2) among engines that tie on that,
    prefer the greater ``created_at`` string; (3) among engines that tie on both,
    prefer the greater ``engine_id``.

    Rule 3 is what makes the result actually order-independent: ``max`` returns
    the FIRST maximal element, so without a total-order tiebreak two engines
    sharing a status class and a ``created_at`` would still resolve by
    engine-registry insertion order — the exact nondeterminism this function
    exists to remove after it made the listing report a long-dead engine's
    health (RV-running-engine-count-81c5). ``engine_id`` is unique per record,
    so the ordering is now total.

    Rule 2 sorts ``created_at`` lexically. That is chronological only for
    same-shaped UTC ISO-8601 timestamps, which is what the engine writers emit;
    a mixed-offset or mixed-precision corpus would order by string, not by time.
    It is a display-preference heuristic, not a correctness guarantee.

    This function itself still performs no durable read — the ranking above is pure
    computation over whatever it is handed. ADR-134: since 2026-08-06,
    :func:`list_strategies_enriched` durably corrects each candidate's ``status``
    (via the shared ``compute_user_engine_projection``) BEFORE calling this
    function, so a stale in-memory ``running`` engine whose durable record is
    already terminal is no longer preferred here as if it were still live — one
    batched per-user query away, not the "would cost a durable point read per
    historical engine" objection this docstring used to cite. ``engines`` must be
    non-empty.
    """
    from rivus.strategy_runtime_status import is_effectively_running_status

    _engine_id, engine = max(
        engines,
        key=lambda pair: (
            is_effectively_running_status(pair[1].get("status")),
            str(pair[1].get("created_at") or ""),
            pair[0],
        ),
    )
    return engine


@app.get("/api/strategies")
async def list_strategies_enriched(
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Merge worldview-catalog strategy metadata with paper-engine health.

    A strategy can own many registry records (the registry is boot-seeded
    with every historical engine, terminal ones included). The one whose
    ``status``/``health_label``/``rolling_30d_sharpe``/``win_rate``/
    ``last_signal_at`` this listing reports is chosen by
    :func:`_preferred_engine`: a still-running engine wins; among equals, the
    greater ``created_at`` wins; among engines tying on both, the greater
    ``engine_id`` wins. It is never "whichever engine the registry
    happened to iterate first", which was nondeterministic dict-insertion order
    and could report a long-dead engine's health for a live strategy
    (RV-running-engine-count-81c5).

    Hex-hash strategy ids are filtered out (``_HEX_HASH_RE``) to avoid
    surfacing auto-generated research configs.
    Unauthenticated callers receive an empty catalog.

    ADR-134: candidate engines now come from the shared per-user
    ``compute_user_engine_projection`` (``LIVENESS_SCOPED``/``TERMINAL_DURABLE_WINS``)
    instead of a hand-rolled unscoped ``_engines_visible_to`` pass — one batched
    durable query for the whole listing, not zero (as before). Disclosed behavior
    change: a candidate's ``status``/``error`` are now the durably-corrected view,
    not the possibly-stale raw in-memory value, so a crashed engine whose in-memory
    entry never got updated (the trading worker runs out-of-process) no longer
    looks "running" to :func:`_preferred_engine`'s ranking. Every other field
    (``config``, ``sharpe``, ``win_rate``, ``num_trades``, …) still comes from the
    raw registry entry unchanged — ``RuntimeEngineView`` does not carry them.
    Only ``status`` is corrected onto the candidate dict; ``error`` is not
    serialized anywhere on this route and is not merged in, so this listing
    stays a single-egress consumer of engine state rather than a second path
    that could someday leak an unredacted error string.

    A durable-store outage (``RuntimeStatusStoreError``) degrades to the
    pre-ADR-134 raw in-memory grouping (no durable correction) rather than
    failing the whole strategies catalog — logged loudly (``logger.error``) so
    the degrade is observable.
    """
    from rivus.strategy_registry_service import list_strategies as registry_list_strategies
    from rivus.strategy_runtime_status import (
        EngineMergePrecedence,
        EngineProjectionDepth,
        RuntimeStatusStoreError,
        compute_user_engine_projection,
    )

    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)

    # Scoped to the caller: the catalog below is already per-user, but this
    # merge was not, so two tenants sharing a catalog ``strategy_id`` (a
    # default-worldview strategy, say) meant one saw the other's ``status``,
    # ``health_label``, ``rolling_30d_sharpe``, ``win_rate``, ``num_trades`` and
    # ``last_signal_at`` (RV-engine-tenant-leak-b25f). A strategy whose only
    # engine belongs to someone else now reports as plain ``registered``.
    engines_by_strategy_id: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    if caller_user_id is not None:
        try:
            projection = compute_user_engine_projection(
                caller_user_id,
                mode=None,
                depth=EngineProjectionDepth.LIVENESS_SCOPED,
                precedence=EngineMergePrecedence.TERMINAL_DURABLE_WINS,
            )
            for view in projection.effective:
                sid = view.strategy_id
                if not sid:
                    continue
                raw = engine_registry.get_engine_record(view.engine_id) or {}
                corrected = {**raw, "status": view.status}
                engines_by_strategy_id.setdefault(sid, []).append((view.engine_id, corrected))
        except RuntimeStatusStoreError:
            logger.error(
                "list_strategies_enriched_durable_store_unavailable",
                extra={"user_id": caller_user_id},
            )
            for engine_id, engine in _engines_visible_to(caller_user_id):
                sid = engine.get("strategy_id")
                if sid:
                    engines_by_strategy_id.setdefault(sid, []).append((engine_id, engine))
    engines_by_strategy = {
        sid: _preferred_engine(candidates) for sid, candidates in engines_by_strategy_id.items()
    }

    def _load_catalog() -> tuple[dict[str, list[str]], list[dict]]:
        alpha_ids_by_key = _collect_alpha_ids_by_registry_key(caller_user_id)
        catalog: list[dict] = []
        if caller_user_id is not None:
            seen_strategy_ids: set[str] = set()
            for wv_id in _user_worldview_ids(caller_user_id):
                for record in registry_list_strategies(caller_user_id, wv_id):
                    sid = str(record.get("strategy_id", ""))
                    if sid and sid not in seen_strategy_ids:
                        seen_strategy_ids.add(sid)
                        catalog.append(record)
        return alpha_ids_by_key, catalog

    alpha_ids_by_key, catalog = await run_blocking(_load_catalog)

    results = []
    for record in catalog:
        strategy_id = str(record.get("strategy_id", ""))
        if not strategy_id or _HEX_HASH_RE.match(strategy_id):
            continue
        class_name = str(record.get("class_name", ""))
        alpha_ids = alpha_ids_by_key.get(strategy_id, [])
        engine = engines_by_strategy.get(strategy_id)
        if engine is None:
            entry = {
                "strategy_id": strategy_id,
                "class_name": class_name,
                "display_name": record.get("display_name", strategy_id),
                "category": _derive_category(strategy_id),
                "status": "registered",
                "health_label": None,
                "health_score": None,
                "rolling_30d_sharpe": None,
                "win_rate": None,
                "last_signal_at": None,
                "is_alpha": strategy_id.endswith("_cs"),
                "alpha_ids": alpha_ids,
            }
        else:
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
            entry = {
                "strategy_id": strategy_id,
                "class_name": class_name,
                "display_name": record.get("display_name", strategy_id),
                "category": _derive_category(strategy_id),
                "status": engine.get("status", "unknown"),
                "health_label": label,
                "health_score": round(score, 1),
                "rolling_30d_sharpe": rolling_30d_sharpe,
                "win_rate": win_rate,
                "last_signal_at": (last_signal_at.isoformat() if last_signal_at else None),
                "is_alpha": strategy_id.endswith("_cs"),
                "alpha_ids": alpha_ids,
            }
        results.append(entry)

    healthy_count = sum(1 for r in results if r["health_label"] == "HEALTHY")
    return {
        "strategies": results,
        "count": len(results),
        "healthy_count": healthy_count,
    }


# ---------------------------------------------------------------------------
# GET /api/instruments — available instruments from bar data cache
# ---------------------------------------------------------------------------


def _stem_to_instrument(stem: str) -> str:
    parts = stem.split("_")
    if len(parts) >= 3:
        return f"{parts[0]}_{parts[1]}:{parts[2]}"
    return parts[0].upper()


@app.get("/api/instruments")
async def get_instruments():
    """Return available instruments from bar data cache.

    Cached for ``INSTRUMENTS_CACHE_TTL`` seconds and offloaded to a thread
    to avoid blocking the event loop on the recursive Parquet glob. When the
    bar cache is unreachable or empty, an explicit ``warning`` field is set.
    """

    def _build() -> dict:
        try:
            from flow_framework.v3.paths import get_trading_bot_root

            bar_dir = get_trading_bot_root() / "bar"
        except Exception:
            return {"instruments": [], "warning": "bar cache not available"}

        if not bar_dir.exists():
            return {"instruments": [], "warning": "bar cache not available"}

        instruments = sorted(
            set(
                _stem_to_instrument(p.stem)
                for p in bar_dir.rglob("*.parquet")
                if not p.name.startswith(".")
            )
        )
        if not instruments:
            return {"instruments": [], "warning": "bar cache not available"}
        return {"instruments": instruments}

    return await asyncio.to_thread(_cached, "instruments", INSTRUMENTS_CACHE_TTL, _build)


# ---------------------------------------------------------------------------
# GET /api/research/alphas — accepted alphas from research campaigns
# ---------------------------------------------------------------------------

_RESEARCH_ALPHAS_CAP = 100


def _load_findings_rows() -> list[dict]:
    """Return parsed rows from ``findings`` (database layer) via the store.

    Returns ``[]`` when the TSV is missing or malformed. The store's text
    cache keeps repeated calls within the TTL window cheap.
    """
    raw = _store.read_text("findings", consistent=False)
    if not raw:
        return []
    reader = csv.DictReader(raw.splitlines(), delimiter="\t")
    return list(reader)


def _get_campaigns_dir() -> Path:
    """Resolve the path to the research campaigns directory."""
    return Path(__file__).resolve().parent.parent / "docs" / "strategies" / "campaigns"


def _parse_float_or_none(value: Optional[str]) -> Optional[float]:
    """Parse a string as float; return None when the value is missing or not parseable."""
    if value is None:
        return None
    stripped = value.strip()
    if not stripped or stripped in ("N/A", "--", "null"):
        return None
    try:
        result = float(stripped)
    except (TypeError, ValueError):
        return None
    if math.isnan(result) or math.isinf(result):
        return None
    return result


# ADR-016: _CANONICAL_POOL_STATUSES is the single source of truth.
# _ALLOWED_POOL_STATUSES kept as an alias so callers don't break.
_ALLOWED_POOL_STATUSES: frozenset[str] = _CANONICAL_POOL_STATUSES


def _build_research_alphas():
    findings_raw = _store.read_text("findings", consistent=False)
    campaigns_dir = _get_campaigns_dir()

    # Load campaign metadata from state.json files
    campaign_status: dict[str, str] = {}
    if campaigns_dir.is_dir():
        for entry in sorted(campaigns_dir.iterdir()):
            if not entry.is_dir():
                continue
            state_path = entry / "state.json"
            if not state_path.is_file():
                continue
            try:
                state = json.loads(state_path.read_text())
            except (OSError, json.JSONDecodeError):
                logger.exception("Failed to read campaign state file: %s", state_path)
                continue
            cid = state.get("campaign_id") or entry.name
            campaign_status[cid] = state.get("status", "unknown")

    # If no campaigns exist and no findings file, return empty shell per spec.
    if not campaign_status and not findings_raw:
        return {"alphas": [], "count": 0, "campaigns": []}

    # Parse findings.tsv (already cached via the store) and keep only
    # ALPHA_ACCEPTED rows.
    alphas: list[dict] = []
    if findings_raw:
        try:
            reader = csv.DictReader(findings_raw.splitlines(), delimiter="\t")
            for row in reader:
                if row.get("verdict", "").strip() != "ALPHA_ACCEPTED":
                    continue
                alphas.append(
                    {
                        "slug": row.get("slug", "").strip(),
                        "campaign_id": row.get("campaign", "").strip(),
                        "family": row.get("family", "").strip(),
                        "verdict": row.get("verdict", "").strip(),
                        "is_sharpe": _parse_float_or_none(row.get("is_sharpe")),
                        "oos_sharpe": _parse_float_or_none(row.get("oos_sharpe")),
                        "oos_pass": row.get("oos_pass", "").strip() or None,
                        "corr_to_baseline": _parse_float_or_none(row.get("corr_to_baseline")),
                        "hypothesis": (row.get("hypothesis") or "").strip() or None,
                        "result_doc": (row.get("result_doc") or "").strip() or None,
                        "date": row.get("date", "").strip(),
                    }
                )
        except (OSError, UnicodeDecodeError, csv.Error):
            logger.exception("Failed to read findings TSV from store")
            alphas = []

    # Sort by oos_sharpe desc (None treated as -inf so they fall to the bottom), cap at 100
    alphas.sort(
        key=lambda a: a["oos_sharpe"] if a["oos_sharpe"] is not None else float("-inf"),
        reverse=True,
    )
    alphas = alphas[:_RESEARCH_ALPHAS_CAP]

    # Build campaigns array: one entry per campaign with accepted_count and status
    accepted_counts: dict[str, int] = {}
    for a in alphas:
        cid = a.get("campaign_id", "")
        if cid:
            accepted_counts[cid] = accepted_counts.get(cid, 0) + 1

    campaign_ids = set(campaign_status.keys()) | set(accepted_counts.keys())
    campaigns_out = [
        {
            "campaign_id": cid,
            "accepted_count": accepted_counts.get(cid, 0),
            "status": campaign_status.get(cid, "unknown"),
        }
        for cid in sorted(campaign_ids)
    ]

    return {"alphas": alphas, "count": len(alphas), "campaigns": campaigns_out}


# ---------------------------------------------------------------------------
# GET /api/research/campaigns/{campaign_name}/hypotheses
# ---------------------------------------------------------------------------
# Returns ALL hypotheses tested in a campaign (any verdict), not just the
# ALPHA_ACCEPTED rows surfaced by /api/research/alphas. Reads per-loop
# results.json files under docs/strategies/campaigns/<name>/loop_*/. Falls
# back to findings.tsv (filtered by campaign) when no loop directory data is
# available, so older campaigns without the loop layout still render.


def _coerce_sharpe(value: Any) -> Optional[float]:
    """Coerce a results.json sharpe field (number / None / sentinel string) to float|None."""
    if value is None:
        return None
    if isinstance(value, bool):
        # bool is an int subclass — guard against accidental True/False slipping through
        return None
    if isinstance(value, (int, float)):
        if math.isnan(value) or math.isinf(value):
            return None
        return float(value)
    if isinstance(value, str):
        return _parse_float_or_none(value)
    return None


def _hypothesis_from_loop_result(result: dict, loop_date: str) -> dict:
    """Normalise a single per-loop result entry into the hypothesis API shape."""
    raw_verdict = result.get("verdict")
    verdict = (
        raw_verdict.strip() if isinstance(raw_verdict, str) and raw_verdict.strip() else "unknown"
    )
    hypothesis_text = (
        result.get("hypothesis")
        or result.get("notes")
        or result.get("description")
        or result.get("lesson")
        or ""
    )
    row: dict = {
        "slug": (result.get("slug") or "").strip(),
        "verdict": verdict,
        "is_sharpe": _coerce_sharpe(result.get("is_sharpe")),
        "oos_sharpe": _coerce_sharpe(result.get("oos_sharpe")),
        "hypothesis": hypothesis_text,
        "date": loop_date,
        "family": (result.get("family") or "").strip(),
    }
    # Alpha-mining uses IC/IR fields instead of Sharpe; pass them through so
    # the UI can display them alongside (or instead of) the Sharpe fields.
    for ic_field in (
        "is_peak_ic",
        "is_peak_ir",
        "is_residual_ic",
        "is_positive_ic_ratio",
        "oos_pass",
        "oos_peak_ic",
        "oos_peak_ir",
        "description",
        "is_classification",
        "title",
        "economic_rationale",
        "expected_mechanism",
        "falsification_criteria",
    ):
        value = result.get(ic_field)
        if value is not None:
            row[ic_field] = value
    return row


def _proposal_text_by_slug(loop_dir: Path) -> dict[str, str]:
    """Map proposal slug → hypothesis/title text from ``proposals.json`` in a loop dir."""
    proposals_path = loop_dir / "proposals.json"
    if not proposals_path.is_file():
        return {}
    try:
        payload = json.loads(proposals_path.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    proposals = payload.get("proposals") if isinstance(payload, dict) else None
    if not isinstance(proposals, list):
        return {}
    out: dict[str, str] = {}
    for prop in proposals:
        if not isinstance(prop, dict):
            continue
        slug = (prop.get("slug") or "").strip()
        if not slug:
            continue
        text = (
            (prop.get("hypothesis") or "").strip()
            or (prop.get("title") or "").strip()
            or (prop.get("economic_rationale") or "").strip()
        )
        if text:
            out[slug] = text
    return out


def _proposal_data_by_slug(loop_dir: Path) -> dict[str, dict[str, str]]:
    """Map proposal slug → full proposal data fields from ``proposals.json`` in a loop dir.

    Returns a dict keyed by slug. Each value is a dict containing the non-empty
    subset of: ``title``, ``hypothesis``, ``economic_rationale``,
    ``expected_mechanism``, ``falsification_criteria``.
    Returns ``{}`` on missing file or parse error.
    """
    proposals_path = loop_dir / "proposals.json"
    if not proposals_path.is_file():
        return {}
    try:
        payload = json.loads(proposals_path.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    proposals = payload.get("proposals") if isinstance(payload, dict) else None
    if not isinstance(proposals, list):
        return {}
    out: dict[str, dict[str, str]] = {}
    for prop in proposals:
        if not isinstance(prop, dict):
            continue
        slug = (prop.get("slug") or "").strip()
        if not slug:
            continue
        fields: dict[str, str] = {}
        for key in (
            "title",
            "hypothesis",
            "economic_rationale",
            "expected_mechanism",
            "falsification_criteria",
        ):
            value = (prop.get(key) or "").strip()
            if value:
                fields[key] = value
        if fields:
            out[slug] = fields
    return out


def _read_campaign_loop_hypotheses(campaign_dir: Path) -> list[dict]:
    """Walk loop_*/results.json (or loop_summary.json) files and collect hypothesis rows.

    Tries ``results.json`` first (classic autoresearch layout); falls back to
    ``loop_summary.json`` (legacy alpha-mining layout). Each file may use either a
    ``results`` list (standard shape) or a ``hypotheses`` list (older / loop_4 shape).
    The loop's ``timestamp`` or ``date`` field is propagated to each row.
    """
    hypotheses: list[dict] = []
    if not campaign_dir.is_dir():
        return hypotheses
    loop_dirs = sorted(
        (p for p in campaign_dir.iterdir() if p.is_dir() and p.name.startswith("loop_")),
        key=lambda p: p.name,
    )
    for ldir in loop_dirs:
        results_path = ldir / "results.json"
        if not results_path.is_file():
            # Legacy alpha-mining runs wrote loop_summary.json instead of results.json.
            results_path = ldir / "loop_summary.json"
        if not results_path.is_file():
            continue
        try:
            payload = json.loads(results_path.read_text())
        except (OSError, json.JSONDecodeError):
            logger.exception("Failed to read loop results: %s", results_path)
            continue
        if not isinstance(payload, dict):
            continue
        loop_date = ""
        for key in ("timestamp", "date"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                loop_date = value.strip()
                break
        rows = payload.get("results")
        if not isinstance(rows, list):
            rows = payload.get("hypotheses")
        if not isinstance(rows, list):
            continue
        proposal_data = _proposal_data_by_slug(ldir)
        for row in rows:
            if not isinstance(row, dict):
                continue
            enriched = dict(row)
            slug = (enriched.get("slug") or "").strip()
            # Enrich with all proposal fields (hypothesis text, title, rationale, etc.)
            # when available from proposals.json and not already set on the row.
            if slug and slug in proposal_data:
                pdata = proposal_data[slug]
                for rich_field in (
                    "hypothesis",
                    "title",
                    "economic_rationale",
                    "expected_mechanism",
                    "falsification_criteria",
                ):
                    if rich_field in pdata and not enriched.get(rich_field):
                        enriched[rich_field] = pdata[rich_field]
            hypotheses.append(_hypothesis_from_loop_result(enriched, loop_date))
            # Enrich with OOS fields from judge_<slug>.json (alpha-mining layout).
            # loop_summary.json intentionally omits numeric OOS values (OOS firewall);
            # judge_<slug>.json is the authoritative source for oos_metrics.
            if slug:
                judge_path = ldir / f"judge_{slug}.json"
                if judge_path.is_file():
                    try:
                        judge = json.loads(judge_path.read_text())
                        hyp = hypotheses[-1]
                        oos_m = judge.get("oos_metrics") or {}
                        if hyp.get("oos_peak_ic") is None and oos_m.get("peak_ic") is not None:
                            hyp["oos_peak_ic"] = oos_m["peak_ic"]
                        if hyp.get("oos_peak_ir") is None and oos_m.get("peak_ir") is not None:
                            hyp["oos_peak_ir"] = oos_m["peak_ir"]
                        if not hyp.get("description"):
                            hyp["description"] = (judge.get("description") or "")[:200]
                        if not hyp.get("is_classification"):
                            hyp["is_classification"] = judge.get("is_classification") or ""
                    except (OSError, json.JSONDecodeError):
                        pass
    return hypotheses


def _read_campaign_findings_hypotheses(campaign_name: str) -> list[dict]:
    """Build hypothesis rows from findings.tsv (via store) filtered by campaign."""
    raw = _store.read_text("findings", consistent=False)
    if not raw:
        return []
    rows: list[dict] = []
    try:
        reader = csv.DictReader(raw.splitlines(), delimiter="\t")
        for row in reader:
            if (row.get("campaign") or "").strip() != campaign_name:
                continue
            raw_verdict = (row.get("verdict") or "").strip()
            verdict = raw_verdict if raw_verdict else "unknown"
            hypothesis_text = (
                (row.get("hypothesis") or "").strip()
                or (row.get("lesson") or "").strip()
                or (row.get("description") or "").strip()
            )
            rows.append(
                {
                    "slug": (row.get("slug") or "").strip(),
                    "verdict": verdict,
                    "is_sharpe": _parse_float_or_none(row.get("is_sharpe")),
                    "oos_sharpe": _parse_float_or_none(row.get("oos_sharpe")),
                    "hypothesis": hypothesis_text,
                    "date": (row.get("date") or "").strip(),
                    "family": (row.get("family") or "").strip(),
                }
            )
    except csv.Error:
        logger.exception("Failed to parse findings TSV from store")
        return []
    return rows


# ---------------------------------------------------------------------------
# Campaign progress streaming helpers
# ---------------------------------------------------------------------------

_CAMPAIGN_STREAM_MAX_SECONDS = 1800  # 30 min hard cap — prevents leaked handles if campaign crashes


# Alpha-mining subprocess lines matching these prefixes/patterns are written to
# job.log on disk but omitted from the in-memory tail shown in the Rivus UI.
# Hypothesis progress uses progress.jsonl (RIVUS_EVENT); keep UI logs to stages,
# verdicts, and failures — not implementer / persistence / eval path chatter.
_ALPHA_MINING_UI_SUPPRESSED_PREFIXES: tuple[str, ...] = (
    "  Calling Opus implementer",
    "  Implementer done",
    "  Result:",
    "  Notes:",
    "  Files:",
    "  Strategy:",
    "  Running test gate",
    "  Test gate: PASS",
    "  Persisted ",
    "  Restoring ",
    "  Copied ",
    "  Loop dir:",
    "  Proposer done",
    "  [dry-run] Writing stub proposals",
    "  Wrote stub:",
)

_ALPHA_MINING_UI_SUPPRESSED_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s+Running (IS|OOS) evaluate_alpha_only:"),
    re.compile(r"^\s+\[dry-run\] wrote stub (IS|OOS) metrics"),
    re.compile(r"^\s+Impl worktree detected:"),
    re.compile(r"^\s+(IS|OOS) eval FAILED \(see "),
)


def _alpha_mining_log_suppressed_from_ui(line: str) -> bool:
    """Return True when an alpha-mining log line should not appear in the UI tail."""
    for prefix in _ALPHA_MINING_UI_SUPPRESSED_PREFIXES:
        if line.startswith(prefix):
            return True
    return any(pat.search(line) for pat in _ALPHA_MINING_UI_SUPPRESSED_PATTERNS)


def _resolve_campaign_dir(campaign_name: str) -> Path:
    """Return the filesystem directory for ``campaign_name``. Never returns None.

    Resolution order:
    1. ``docs/strategies/campaigns/<campaign_name>/`` — if it exists on disk
       (classic autoresearch layout).
    2. Otherwise derive from ``campaign_name`` (the job_id) via
       ``alpha_mining_session_dir`` against this process's own ``RIVUS_DATA_ROOT``.
       The server is EFS-free: alpha-mining session dirs are NEVER stat-checked
       here — the path is computed purely from the job_id. This always returns a
       Path, even when the directory does not exist locally (it lives on EFS).
    """
    from flow_framework.v3.paths import alpha_mining_session_dir as _asd

    campaigns_dir = _get_campaigns_dir()
    campaign_dir = campaigns_dir / campaign_name
    if campaign_dir.is_dir():
        return campaign_dir

    # Derive from job_id — pure computation, no filesystem stat on the server.
    return _asd(campaign_name)


def _campaign_is_running(campaign_name: str) -> bool:
    """Return True if an in-memory campaign is currently active."""
    # In-memory autoresearch jobs (including alpha-mining) are authoritative
    # when present, unless the durable store already records a terminal state.
    # That reconciliation prevents a restored/stale in-memory ``running`` copy
    # from keeping the UI polling after the job store has marked the campaign
    # failed or interrupted.
    job = _autoresearch_jobs.get(campaign_name)
    if job is not None:
        if job.get("status") in AUTORESEARCH_ACTIVE_STATUSES:
            try:
                stored_meta = _get_job_store().get_autoresearch_meta(campaign_name)
            except Exception:
                stored_meta = None
            if isinstance(stored_meta, dict) and _is_terminal_status(stored_meta.get("status")):
                for key in ("status", "finished_at", "error", "failure_reason"):
                    if key in stored_meta:
                        job[key] = stored_meta.get(key)
        return job.get("status") in AUTORESEARCH_ACTIVE_STATUSES
    return False


# ---------------------------------------------------------------------------
# Consolidated alphas feed — /api/alphas
# ---------------------------------------------------------------------------


# Cache key for the consolidated alpha-pool snapshot (all worldviews merged).
# Separate from the per-(worldview, user) "alpha_pool:<wv>:<user>" keys so it
# can be invalidated independently without a prefix scan. Owned by
# rivus.backfill.logic (see rivus/backfill/logic.py); re-exported here so
# the historical rivus.server.X reference keeps working unchanged.
_ALPHA_POOL_ALL_CACHE_KEY = _backfill_logic._ALPHA_POOL_ALL_CACHE_KEY


def _load_alpha_pool() -> dict[str, Any] | None:
    """Return ``{"alpha_pool": [signal, ...]}`` rebuilt from the signals DAO.

    Replaces the legacy denormalized 4.7 MB ``alpha_pools`` blob with a
    derived view: fan out one ``query_by_worldview`` per known worldview
    and concatenate the rows. The response shape (``alpha_pool`` key
    containing a list of signal dicts) matches what existing consumers
    expect — see ``_count_backfill_entries`` (line ~9148),
    ``_build_consolidated_alphas`` (line ~7947), and the backfill
    write-back path.

    Returns ``None`` (not ``{"alpha_pool": []}``) when there are zero
    signals across all worldviews so callers that branch on
    ``if pool_data:`` keep their original behaviour.

    The result is cached for ``ALPHA_POOL_CACHE_TTL`` seconds so repeated
    calls within that window — including the ``RESEARCH_ALPHAS_CACHE_TTL``
    (30 s) rebuilds of the consolidated-alphas feed — skip the DynamoDB
    fan-out and return immediately.
    """
    return _cached(_ALPHA_POOL_ALL_CACHE_KEY, ALPHA_POOL_CACHE_TTL, _fetch_alpha_pool)


def _fetch_alpha_pool() -> dict[str, Any] | None:
    """Execute the DynamoDB fan-out for :func:`_load_alpha_pool`.

    Separated from the public function so the ``_cached`` wrapper can call
    only the builder, keeping the cache-key logic in one place.
    """
    alpha_pool: list[dict[str, Any]] = []
    dao = _get_signal_dao()
    for wv_id in _known_worldview_ids():
        for sig in dao.query_by_worldview(wv_id):
            alpha_pool.append(sig)
    return {"alpha_pool": alpha_pool} if alpha_pool else None


def _load_findings() -> list[dict[str, str]]:
    """Return list of findings rows (dicts), or ``[]`` if missing/invalid."""
    return _load_findings_rows()


def _load_cs_registry():
    """Return a dict of {strategy_name: class_name} for _cs strategies."""
    from rivus.strategy_registry_service import get_active_worldview_id, list_catalog_entries
    from rivus.user_storage import open_user_storage_backend

    backend = open_user_storage_backend("system")
    wv_id = get_active_worldview_id(backend)
    if not wv_id:
        return {}
    entries = list_catalog_entries("system", wv_id)
    catalog_dict = {
        e["strategy_id"]: e.get("class_name", "")
        for e in entries
        if e.get("strategy_id", "").endswith("_cs")
    }
    return catalog_dict


def _family_from_class(class_name: str) -> str:
    """Strip trailing 'Strategy' from class name for a concise family label."""
    if not class_name:
        return "unknown"
    return class_name[: -len("Strategy")] if class_name.endswith("Strategy") else class_name


def _build_consolidated_alphas():
    """Build the consolidated list of alphas from registry + pool + findings.

    Returns (alphas_list, accepted_count, summary_dict).
    """
    registry = _load_cs_registry()
    pool = _load_alpha_pool()
    findings = _load_findings()

    findings_by_slug = {}
    findings_by_short = {}
    for row in findings:
        slug = (row.get("slug") or "").strip()
        if not slug:
            continue
        findings_by_slug[slug] = row
        if slug.startswith("h-"):
            findings_by_short[slug[2:]] = row

    def _finding_for(slug: str, short=None):
        if slug in findings_by_slug:
            return findings_by_slug[slug]
        if short and short in findings_by_short:
            return findings_by_short[short]
        return None

    alphas_by_slug: dict = {}

    for name, class_name in sorted(registry.items()):
        alphas_by_slug[name] = {
            "slug": name,
            "name": name,
            "class": class_name,
            "family": _family_from_class(class_name),
            "verdict": None,
            "is_sharpe": None,
            "is_period": None,
            "is_return": None,
            "is_max_dd": None,
            "oos_pass": None,
            "pool_status": "unknown",
            "date": None,
            "lesson": None,
            "in_registry": True,
            "in_alpha_pool": False,
            "in_findings": False,
        }

    if pool:
        # Phase 1 (rivus-signals DAO): the canonical key is ``alpha_pool``.
        # Legacy ``alphas``/``full_alpha`` were the denormalized-blob shape;
        # _load_alpha_pool now always returns ``alpha_pool``.
        for entry in pool.get("alpha_pool") or []:
            entry_name = (entry.get("name") or entry.get("id") or "").strip()
            if not entry_name:
                continue
            strategy = (entry.get("strategy") or "").strip()
            class_name = registry.get(strategy, "")
            row = {
                "slug": entry_name,
                "name": entry_name,
                "class": class_name,
                "family": strategy or _family_from_class(class_name),
                "verdict": None,
                "is_sharpe": None,
                "is_period": None,
                "is_return": None,
                "is_max_dd": None,
                "oos_pass": None,
                "pool_status": entry.get("pool_status", "unknown") or "unknown",
                "date": entry.get("added_at"),
                "lesson": entry.get("description"),
                "in_registry": False,
                "in_alpha_pool": True,
                "in_findings": False,
            }
            is_metrics = entry.get("is_metrics") or {}
            if is_metrics.get("sharpe") is not None:
                row["is_sharpe"] = is_metrics.get("sharpe")
            # IS period: prefer nested is_metrics.period, then top-level
            # is_period, then assemble from backtest_start/backtest_end.
            is_period = is_metrics.get("period") or entry.get("is_period")
            if not is_period:
                bs = entry.get("backtest_start")
                be = entry.get("backtest_end")
                if bs and be:
                    is_period = f"{bs} to {be}"
            if is_period:
                row["is_period"] = is_period
            is_return = is_metrics.get("total_return")
            if is_return is None:
                is_return = is_metrics.get("return_pct")
            if is_return is not None:
                row["is_return"] = is_return
            is_max_dd = is_metrics.get("max_drawdown")
            if is_max_dd is None:
                is_max_dd = is_metrics.get("max_dd")
            if is_max_dd is None:
                is_max_dd = is_metrics.get("max_dd_pct")
            if is_max_dd is not None:
                row["is_max_dd"] = is_max_dd
            alphas_by_slug[entry_name] = row

    for alpha in alphas_by_slug.values():
        short = alpha["slug"][2:] if alpha["slug"].startswith("h-") else alpha["slug"]
        finding = _finding_for(alpha["slug"], short)
        if finding is None:
            continue
        alpha["in_findings"] = True
        verdict = (finding.get("verdict") or "").strip() or None
        is_sharpe_raw = (finding.get("is_sharpe") or "").strip()
        oos_pass_raw = (finding.get("oos_pass") or "").strip()
        lesson = (finding.get("lesson") or "").strip() or None
        date = (finding.get("date") or "").strip() or None
        family = (finding.get("family") or "").strip()
        if verdict:
            alpha["verdict"] = verdict
        if is_sharpe_raw and is_sharpe_raw != "N/A":
            alpha["is_sharpe"] = is_sharpe_raw
        if oos_pass_raw and oos_pass_raw != "--":
            alpha["oos_pass"] = oos_pass_raw
        if lesson and not alpha["lesson"]:
            alpha["lesson"] = lesson
        if date and not alpha["date"]:
            alpha["date"] = date
        if family and alpha["family"] in (None, "unknown", ""):
            alpha["family"] = family

    for slug, row in findings_by_slug.items():
        if slug in alphas_by_slug:
            continue
        verdict = (row.get("verdict") or "").strip() or None
        is_sharpe_raw = (row.get("is_sharpe") or "").strip()
        oos_pass_raw = (row.get("oos_pass") or "").strip()
        alphas_by_slug[slug] = {
            "slug": slug,
            "name": slug,
            "class": "",
            "family": (row.get("family") or "").strip() or "unknown",
            "verdict": verdict,
            "is_sharpe": (is_sharpe_raw if is_sharpe_raw and is_sharpe_raw != "N/A" else None),
            "is_period": None,
            "is_return": None,
            "is_max_dd": None,
            "oos_pass": (oos_pass_raw if oos_pass_raw and oos_pass_raw != "--" else None),
            "pool_status": "unknown",
            "date": (row.get("date") or "").strip() or None,
            "lesson": (row.get("lesson") or "").strip() or None,
            "in_registry": False,
            "in_alpha_pool": False,
            "in_findings": True,
        }

    alphas = list(alphas_by_slug.values())
    alphas.sort(key=lambda a: a["slug"])

    by_status: dict = {}
    by_family: dict = {}
    accepted = 0
    for a in alphas:
        status = a.get("pool_status") or "unknown"
        by_status[status] = by_status.get(status, 0) + 1
        family = a.get("family") or "unknown"
        by_family[family] = by_family.get(family, 0) + 1
        if a.get("verdict") == "ALPHA_ACCEPTED":
            accepted += 1

    summary = {"by_status": by_status, "by_family": by_family}
    return alphas, accepted, summary


def _augment_with_user_signals(
    alphas: list[dict],
    accepted: int,
    summary: dict,
    user_id: str,
) -> tuple[list[dict], int, dict]:
    """Merge the authenticated caller's worldview-signal entries into the consolidated feed.

    Pool entries always win — if a slug already appears in ``alphas`` the
    signal entry is silently skipped (AC4 precedence). The merged result is
    re-sorted by slug and the summary counts are recomputed.

    Never modifies the cached ``alphas`` list in place; always builds a new list.
    """
    existing_slugs: set[str] = set()
    for a in alphas:
        slug_val = a.get("slug") or a.get("name") or a.get("id") or ""
        if slug_val:
            existing_slugs.add(slug_val)

    # Group alpha_ids by worldview so we can batch-load per worldview instead
    # of N individual GetItem calls (reduces to ceil(N/100) BatchGetItem calls).
    from collections import defaultdict

    wv_to_alphas: dict[str, list[str]] = defaultdict(list)
    for wv_id, alpha_id, _key in _enumerate_signal_keys(user_id):
        wv_to_alphas[wv_id].append(alpha_id)

    signal_by_id: dict[str, dict] = {}
    for wv_id, alpha_ids in wv_to_alphas.items():
        batch = _load_alpha_signals_batch(alpha_ids, wv_id)
        for alpha_id, sig in batch.items():
            if sig is not None:
                signal_by_id[alpha_id] = sig

    new_entries: list[dict] = []
    for alpha_id, sig in signal_by_id.items():
        slug_val = alpha_id
        if slug_val in existing_slugs:
            continue
        if not isinstance(sig, dict):
            continue
        # Use name as slug if it differs from alpha_id, but still deduplicate.
        name_val = sig.get("name") or slug_val
        if name_val in existing_slugs:
            continue
        metrics = sig.get("metrics") or {}
        row = {
            "slug": name_val,
            "name": name_val,
            "class": "",
            "family": sig.get("family") or "unknown",
            "verdict": None,
            "is_sharpe": metrics.get("sharpe"),
            "is_period": metrics.get("period"),
            "is_return": metrics.get("total_return") or metrics.get("return_pct"),
            "is_max_dd": metrics.get("max_drawdown") or metrics.get("max_dd"),
            "oos_pass": None,
            "pool_status": sig.get("pool_status") or "unknown",
            "date": sig.get("added_at"),
            "lesson": sig.get("description"),
            "in_registry": False,
            "in_alpha_pool": False,
            "in_findings": False,
        }
        new_entries.append(row)
        existing_slugs.add(name_val)
        existing_slugs.add(slug_val)

    if not new_entries:
        return alphas, accepted, summary

    merged = list(alphas) + new_entries
    merged.sort(key=lambda a: a.get("slug") or "")

    # Start from the already-correct pool counts; only tally the new entries
    # so we don't re-count pool entries whose verdict/status is already in summary.
    accepted_count = accepted
    by_status: dict = dict(summary.get("by_status") or {})
    by_family: dict = dict(summary.get("by_family") or {})
    for a in new_entries:
        status = a.get("pool_status") or "unknown"
        by_status[status] = by_status.get(status, 0) + 1
        family = a.get("family") or "unknown"
        by_family[family] = by_family.get(family, 0) + 1
        if a.get("verdict") == "ALPHA_ACCEPTED":
            accepted_count += 1

    return merged, accepted_count, {"by_status": by_status, "by_family": by_family}


@app.get("/api/alphas")
async def get_consolidated_alphas(
    scope: Optional[str] = Query(None),
    user_id: Optional[str] = Depends(
        lambda x_session_id=Header(None, alias="X-Session-Id"), x_rivus_token=Header(
            None, alias="X-Rivus-Token"
        ): (_resolve_caller_user_id(x_session_id, x_rivus_token))
    ),
):
    """Consolidated alpha feed merging registry + alpha_pools.json + findings.tsv.

    Authenticated callers additionally see worldview-signal entries from their
    own per-user store (post-cache merge, so the global cache is never polluted
    with per-user data). Anonymous callers see exactly the legacy-pool view.
    """
    try:
        alphas, accepted, summary = _cached(
            "alphas", RESEARCH_ALPHAS_CACHE_TTL, _build_consolidated_alphas
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError):
        logger.exception("Failed to build consolidated alphas feed")
        return {
            "alphas": [],
            "count": 0,
            "accepted": 0,
            "summary": {"by_status": {}, "by_family": {}},
        }

    # Per-user augmentation — the worldview signal fan-out inside
    # _enumerate_signal_keys is cached per user_id to avoid a DynamoDB
    # GetItem for every worldview on every poll cycle.
    if user_id:
        alphas, accepted, summary = _augment_with_user_signals(alphas, accepted, summary, user_id)

    if scope and scope.strip().lower() in {
        "ml",
        "ml_training",
        "ml-train",
        "alpha_pool",
    }:
        alphas = [a for a in alphas if bool(a.get("in_alpha_pool"))]
        by_status: Dict[str, int] = {}
        by_family: Dict[str, int] = {}
        accepted = 0
        for alpha in alphas:
            status = alpha.get("pool_status") or "unknown"
            by_status[status] = by_status.get(status, 0) + 1
            family = alpha.get("family") or "unknown"
            by_family[family] = by_family.get(family, 0) + 1
            if (alpha.get("pool_status") or "").lower() == "accepted" or alpha.get(
                "verdict"
            ) == "ALPHA_ACCEPTED":
                accepted += 1
        summary = {"by_status": by_status, "by_family": by_family}

    return {
        "alphas": alphas,
        "count": len(alphas),
        "accepted": accepted,
        "summary": summary,
    }


@app.get("/api/strategy-configs")
async def list_strategy_configs(
    user_id: str = Depends(_caller_user_id_dep),
):
    """List all strategy configs owned by the caller."""
    configs = _get_strategy_config_store().list(user_id)
    return {"configs": configs, "count": len(configs)}


@app.get("/api/strategy-configs/{config_id}")
async def get_strategy_config_item(
    config_id: str,
    user_id: str = Depends(_caller_user_id_dep),
):
    """Return a single strategy config, or 404 if it does not exist."""
    try:
        config = _get_strategy_config_store().get(user_id, config_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if config is None:
        raise HTTPException(status_code=404, detail=f"No strategy config {config_id!r}")
    return config


@app.put("/api/strategy-configs/{config_id}")
async def put_strategy_config(
    config_id: str,
    body: Dict[str, Any] = Body(...),
    user_id: str = Depends(_caller_user_id_dep),
):
    """Create or replace a strategy config.

    The body must parse as a valid ``V3Config`` (validated via ``from_dict``);
    invalid configs return 400.
    """
    from flow_framework.v3.config import ConfigValidationError, V3Config

    try:
        parsed = V3Config.from_dict(body)
        parsed.validate()
    except (ConfigValidationError, ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid config: {exc}") from exc

    store = _get_strategy_config_store()
    try:
        if store.get(user_id, config_id) is None:
            store.create(user_id, config_id, body)
        else:
            store.update(user_id, config_id, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    saved = store.get(user_id, config_id)
    return saved


@app.delete("/api/strategy-configs/{config_id}")
async def delete_strategy_config(
    config_id: str,
    user_id: str = Depends(_caller_user_id_dep),
):
    """Delete a strategy config; 404 if it does not exist."""
    store = _get_strategy_config_store()
    try:
        if store.get(user_id, config_id) is None:
            raise HTTPException(status_code=404, detail=f"No strategy config {config_id!r}")
        store.delete(user_id, config_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"deleted": config_id}


class AlphaAcceptanceCriteriaUpdate(BaseModel):
    version: Optional[str] = None
    gates: Dict[str, Any]


@app.get("/api/alphas/acceptance-criteria")
async def get_alpha_acceptance_criteria():
    return load_acceptance_criteria(_store)


@app.put("/api/alphas/acceptance-criteria")
async def put_alpha_acceptance_criteria(payload: AlphaAcceptanceCriteriaUpdate):
    return save_acceptance_criteria({"version": payload.version, "gates": payload.gates}, _store)


# ---------------------------------------------------------------------------
# Worldview manager — /api/worldviews CRUD + activate
# ---------------------------------------------------------------------------


@app.get("/api/instrument-catalog")
async def get_instrument_catalog(
    asset_class: Optional[AssetClass] = Query(None),
):
    """Return canonical instruments available for worldview editing.

    Instruments are identified by their canonical symbol only; no data
    source/client is exposed. When ``asset_class`` is omitted, every asset
    class is returned. An unknown ``asset_class`` is rejected by FastAPI with a
    422 listing the valid values.
    """
    asset_classes = [asset_class] if asset_class else list(AssetClass)
    instruments = [
        instrument.model_dump(mode="json")
        for ac in asset_classes
        for instrument in list_instruments_by_asset_class(ac.value)
    ]
    # Which DynamoDB table answered. The catalog is per-table (rivus-store vs
    # rivus-staging-store are separate catalogs); see docs/data/catalog.md.
    return {"instruments": instruments, "catalog_table": RIVUS_DYNAMO_TABLE}


@app.get("/api/instrument-availability")
async def get_instrument_availability_endpoint(
    instrument_id: str = Query(...),
):
    """Return a canonical instrument joined with its per-client availability.

    Internal / debugging endpoint. Exposes the hidden data-client windows so
    operators can inspect bar-loading resolution.
    """
    from rivus.catalog.api import get_data_availability

    try:
        detail = get_data_availability(instrument_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Instrument {instrument_id} not found")
    return detail.model_dump(mode="json")


_field_data_store: FieldStore | None = None


def _get_field_data_store() -> FieldStore:
    """Return the FieldStore used for real observation reads, built once.

    Definitions are the fixed external-field surface (same source
    field_catalog() exposes) — no DynamoDB/S3 pre-check, mirrors
    ensure_field_catalog_store's "pass config straight through" posture.
    Root defaults to get_rivus_database_dir()/rivus-database/fields.
    """
    global _field_data_store
    if _field_data_store is None:
        _field_data_store = FieldStore(external_field_definitions())
    return _field_data_store


@app.get("/api/field-catalog")
async def get_field_catalog():
    """Return every external (non-bar) field an agent may declare on a worldview.

    Source is :func:`external_field_definitions` — the ingestion-owned aggregate
    of every non-bar field name (funding_rate, ORATS IV, Tiingo/Polygon and SEC
    XBRL fundamentals, shares_outstanding, etf_premium). Built-in BAR and
    gamestate EVENT fields are intentionally excluded: they are not part of a
    worldview's declarable ``data_fields`` / a strategy's ``required_fields``
    surface.
    """
    fields = [
        definition.model_dump(mode="json") for definition in external_field_definitions().values()
    ]
    return {"fields": fields}


@app.get("/api/field-availability")
async def get_field_availability_endpoint(
    instrument_id: str = Query(...),
):
    """Return per-field data availability for one instrument.

    Only fields for which this instrument has at least one
    :class:`~rivus_core.catalog.field_client_availability.FieldClientAvailability`
    row are returned; an instrument with zero field coverage yields an empty
    ``fields`` list (not a 404 or 500).

    Implementation is a bounded scan: :class:`FieldCatalogStore` only supports a
    field-first query, and ADR-068 deferred building an instrument-first index
    ("an instrument-first index is needed only for introspection … can come with
    the catalog REST surface later" — this endpoint IS that later). Rather than
    add a storage index/migration, we enumerate every field name via
    ``list_definitions()`` and filter each field's availability rows to the
    requested instrument. This is O(n_fields) and acceptable at the current
    catalog scale (tens of fields). Add a real instrument-first index if the
    field catalog grows to hundreds of fields.
    """
    store = ensure_field_catalog_store()
    fields = [
        availability.model_dump(mode="json")
        for definition in store.list_definitions()
        for availability in store.list_availabilities_for_field(definition.name)
        if availability.instrument_id == instrument_id
    ]
    return {"instrument_id": instrument_id, "fields": fields}


class FieldCoverageRequest(BaseModel):
    instrument_ids: list[str]
    field_names: list[str] = []


# instrument_count x field_count upper-bounds the FieldClientAvailability rows
# this endpoint can return: each field contributes at most one row per
# instrument per serving client, and today's registered clients per field are
# few (a handful of real data vendors/venues — not a schema-enforced cap, see
# rivus_core.catalog.field_client_availability.FieldClientAvailability, one row per
# field x client x instrument). Rejecting a request whose cross-product
# exceeds this cap — rather than silently truncating rows, which would
# corrupt the missing_instruments/fully_covered_fields verdicts callers rely
# on — keeps a single response several times smaller than ClaudeCliBackend's
# 16MiB stream-json line limit (rivus/agent/claude_cli_backend.py::
# _STDOUT_STREAM_LIMIT) regardless of how large the universe or the field
# catalog grow. Unlike that limit, this bound is derived from what this
# endpoint actually emits, not raised reactively after a crash.
_FIELD_COVERAGE_MAX_CELLS = 4000


@app.post("/api/field-coverage")
async def check_field_coverage_endpoint(req: FieldCoverageRequest):
    """Bulk, single-pass field coverage check across an instrument set."""
    if not req.instrument_ids:
        raise HTTPException(status_code=422, detail="instrument_ids required")
    store = ensure_field_catalog_store()
    known = external_field_definitions()
    if req.field_names:
        unknown = [n for n in req.field_names if n not in known]
        if unknown:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Unknown field name(s): {unknown!r}. "
                    f"Known external fields: {sorted(known)!r}"
                ),
            )
        requested_names = req.field_names
    else:
        requested_names = list(known)
    # Deduplicated, order-preserved: the cap below is meaningless if a
    # duplicate-heavy instrument_ids list could dodge it while still
    # ballooning the echoed instrument_ids field in the response.
    deduped_instrument_ids = list(dict.fromkeys(req.instrument_ids))
    instrument_set = set(deduped_instrument_ids)
    cell_count = len(instrument_set) * len(requested_names)
    if cell_count > _FIELD_COVERAGE_MAX_CELLS:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Requested {len(instrument_set)} instrument(s) x {len(requested_names)} "
                f"field(s) = {cell_count} cells, over the {_FIELD_COVERAGE_MAX_CELLS}-cell "
                "limit for a single check_field_coverage call. Pass a narrower field_names "
                f"list (omitting field_names checks all {len(known)} known fields) or split "
                "instrument_ids into smaller batches."
            ),
        )
    from rivus_core.catalog.field_coverage import compute_field_coverage

    report = compute_field_coverage(store, requested_names, deduped_instrument_ids)
    fields: dict[str, dict[str, Any]] = {
        name: {
            "availabilities": [a.model_dump(mode="json") for a in entry.availabilities],
            "missing_instruments": list(entry.missing_instruments),
            "unavailable_instruments": list(entry.unavailable_instruments),
        }
        for name, entry in report.fields.items()
    }
    return {
        "instrument_ids": deduped_instrument_ids,
        "fields": fields,
        "fully_covered_fields": list(report.fully_covered_fields),
    }


@app.get("/api/field-presence")
async def get_field_presence_endpoint(
    field_name: str = Query(...),
    instrument_id: str = Query(...),
    start_date: str = Query(...),
    end_date: str = Query(...),
):
    """Bounded date-level presence report for one (field, instrument) pair."""
    import datetime as _dt

    known = external_field_definitions()
    definition = known.get(field_name)
    if definition is None:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Unknown or non-external field {field_name!r}. "
                f"Known external fields: {sorted(known)!r}"
            ),
        )
    try:
        start = _dt.date.fromisoformat(start_date)
        end = _dt.date.fromisoformat(end_date)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"start_date/end_date must be valid ISO dates (YYYY-MM-DD): {exc}",
        ) from exc
    if start > end:
        raise HTTPException(
            status_code=422,
            detail=f"start_date {start_date!r} must be <= end_date {end_date!r}",
        )
    asof = _dt.datetime.combine(end, _dt.time.max, tzinfo=_dt.timezone.utc)
    field_store = _get_field_data_store()
    try:
        observations = field_store.read_raw(instrument_id, field_name, None, asof)
    except FieldCoverageError:
        observations = []
    present_dates = sorted(
        {obs.timestamp.date() for obs in observations if obs.timestamp.date() >= start}
    )
    present_ranges: list[dict[str, str]] = []
    for d in present_dates:
        if (
            present_ranges
            and _dt.date.fromisoformat(present_ranges[-1]["end_date"]) + _dt.timedelta(days=1) == d
        ):
            present_ranges[-1]["end_date"] = d.isoformat()
        else:
            present_ranges.append({"start_date": d.isoformat(), "end_date": d.isoformat()})
    return {
        "field_name": field_name,
        "instrument_id": instrument_id,
        "cadence": definition.cadence.value,
        "window": {"start_date": start_date, "end_date": end_date},
        "present_ranges": present_ranges,
    }


class FieldObservationsRequest(BaseModel):
    instrument_id: str
    field_names: list[str]
    start_date: str
    end_date: str
    asof: str | None = None


# Caps: field_names per call, and observations returned per field. Both keep a
# single response several times smaller than ClaudeCliBackend's 16MiB
# stream-json line limit regardless of universe/history size — same rationale
# as _FIELD_COVERAGE_MAX_CELLS above.
_FIELD_OBSERVATIONS_MAX_FIELDS = 20
_FIELD_OBSERVATIONS_MAX_ROWS_PER_FIELD = 500


@app.post("/api/field-observations")
async def get_field_observations_endpoint(req: FieldObservationsRequest):
    """Bounded raw pass-through of stored observation series for one instrument.

    Returns a series per requested field, not a collapsed latest value. Makes
    no coverage/vendor-availability judgment: a registered-but-empty field
    yields ``status: "no_data"``, HTTP 200 — never an error.
    """
    import datetime as _dt

    if not req.field_names:
        raise HTTPException(status_code=422, detail="field_names required")
    if len(req.field_names) > _FIELD_OBSERVATIONS_MAX_FIELDS:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Requested {len(req.field_names)} field(s), over the "
                f"{_FIELD_OBSERVATIONS_MAX_FIELDS}-field limit for a single "
                "get_field_observations call. Split field_names into smaller batches."
            ),
        )
    known = external_field_definitions()
    unknown = [n for n in req.field_names if n not in known]
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Unknown or non-external field name(s): {unknown!r}. "
                f"Known external fields: {sorted(known)!r}"
            ),
        )
    try:
        start = _dt.date.fromisoformat(req.start_date)
        end = _dt.date.fromisoformat(req.end_date)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"start_date/end_date must be valid ISO dates (YYYY-MM-DD): {exc}",
        ) from exc
    if start > end:
        raise HTTPException(
            status_code=422,
            detail=f"start_date {req.start_date!r} must be <= end_date {req.end_date!r}",
        )
    if req.asof is None:
        asof = _dt.datetime.combine(end, _dt.time.max, tzinfo=_dt.timezone.utc)
    else:
        try:
            asof = _dt.datetime.fromisoformat(req.asof)
        except ValueError as exc:
            raise HTTPException(
                status_code=422, detail=f"asof must be a valid ISO datetime: {exc}"
            ) from exc
        if asof.tzinfo is None or asof.utcoffset() != _dt.timedelta(0):
            raise HTTPException(status_code=422, detail=f"asof {req.asof!r} must be tz-aware UTC")

    field_store = _get_field_data_store()
    fields: dict[str, dict[str, Any]] = {}
    for name in req.field_names:
        definition = known[name]
        try:
            observations = field_store.read_raw(req.instrument_id, name, None, asof)
        except FieldCoverageError:
            fields[name] = {
                "cadence": definition.cadence.value,
                "status": "no_data",
                "truncated": False,
                "observations": [],
            }
            continue
        windowed = [obs for obs in observations if start <= obs.timestamp.date() <= end]
        truncated = len(windowed) > _FIELD_OBSERVATIONS_MAX_ROWS_PER_FIELD
        kept = windowed[-_FIELD_OBSERVATIONS_MAX_ROWS_PER_FIELD:] if truncated else windowed
        fields[name] = {
            "cadence": definition.cadence.value,
            "status": "ok",
            "truncated": truncated,
            "observations": [
                {"timestamp": obs.timestamp.isoformat(), "value": obs.value} for obs in kept
            ],
        }
    return {
        "instrument_id": req.instrument_id,
        "asof": asof.isoformat(),
        "window": {"start_date": req.start_date, "end_date": req.end_date},
        "fields": fields,
    }


# Valid bar frequencies for ML feature computation.  Sub-minute bars ("15s", "60s")
# are excluded: they produce extremely large feature matrices that exceed memory
# limits during training and are not used by any registered ML worldview.
_ML_VALID_FREQUENCIES = frozenset({"1m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "1d"})


class WorldviewModel(BaseModel):
    """Editable fields of a worldview. `id`, `active`, and `created_at` are
    server-owned and ignored on POST/PUT (use the activate endpoint to flip
    the active flag).

    ``prediction_universes`` is the rolling-universe filter for prediction-market
    worldviews. When set (non-empty), the worldview's static ``universe`` list is
    typically empty and contracts are resolved at backtest-time from the filter
    (see ``PredictionUniverseFilter.from_dict`` for the dict schema).

    ``training_start`` and ``training_end`` are ISO date strings (YYYY-MM-DD) that
    define the ML training window for this worldview. When set,
    the ``GET /api/ml/training-readiness?worldview_id=<id>`` endpoint exposes
    them as worldview period metadata. Launch-time training dates are resolved
    server-side from the worldview and are not accepted as request overrides.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    universe: list[str]
    horizon: str
    benchmark: str = "equal-weight"
    fee_taker_bps: int
    fee_maker_bps: int
    # Pluggable fee model (ADR-065). Opt-in, present-only: an absent field never
    # fabricates or resets the stored fee configuration (see
    # rivus.worldviews._apply_worldview_payload). ``fee_model_kind`` is validated
    # against FeeModelKind by rivus.worldviews._validated_fee_model_kind; the three
    # rate fields are plain floats. Optional[...] = None (not the required int used
    # by fee_taker_bps) so omission is a true "not set" under
    # model_dump(exclude_unset=True).
    fee_model_kind: Optional[str] = None
    fee_taker_rate: Optional[float] = None
    fee_maker_rate: Optional[float] = None
    fee_maker_rebate_rate: Optional[float] = None
    # Venue price-domain admission opt-in (ADR-118). Opt-in, present-only, same
    # semantics as fee_model_kind above -- validated against
    # rivus.worldviews._validated_price_domain_kind. Deliberately NOT derived
    # from fee_model_kind (orthogonal, independently-selected field).
    price_domain_kind: Optional[str] = None
    prediction_universes: list[dict[str, Any]] = []
    # Data-only instruments made available to generated alphas/strategies via
    # MarketContext. They are not part of the tradable universe.
    reference_instruments: list[Any] = []
    # ADR-068 Phase B: the external (non-bar) field-name superset this worldview's
    # data domain includes (e.g. ["xbrl_roe"]). Optional; absent/empty means
    # bars-only. Declared here so the extra="forbid" model accepts it on POST/PUT;
    # names are validated against external_field_definitions() in the storage layer
    # (rivus.worldviews._validated_data_fields).
    data_fields: Optional[list[str]] = None
    # ADR-107: explicit "reviewed" declaration — see
    # rivus.worldviews._FIELD_DATA_FIELDS_REVIEWED. Present-only; omission is a
    # true "not set", matching fee_model_kind's semantics.
    data_fields_reviewed: Optional[bool] = None
    # IS/OOS date ranges for alpha-mining campaigns, stored as [start, end]
    # string pairs. The storage layer (worldviews.py) already reads these from
    # the payload; they are declared here so the extra="forbid" model accepts
    # them on POST/PUT instead of raising 422.
    is_period: Optional[list[str]] = None
    oos_period: Optional[list[str]] = None
    training_start: Optional[str] = None
    training_end: Optional[str] = None
    # Default label type used when start_ml_training is called without an
    # explicit label_type override. When unset the global _ML_DEFAULT_LABEL_TYPE
    # ("fwd_ret_48h") is used. Examples: "cs_rank", "fwd_ret_48h", "binary".
    ml_label_type: Optional[str] = None
    # Feature families to use for ML training. When set, overrides the default
    # ML_CSM_V4_SPEC family list. Each entry must be a registered AlphaFamily name.
    # Example: ["momentum", "volatility", "technical", "volume"]
    ml_families: Optional[list[str]] = None
    # Feature lookback window in bars. Overrides ML_CSM_V4_SPEC default of 720.
    ml_lookback_bars: Optional[int] = None
    # Bar frequency for feature computation. Overrides ML_CSM_V4_SPEC default of "1h".
    ml_frequency: Optional[str] = None
    # Bar frequency for signal generation and IC evaluation. Decoupled from
    # ``horizon`` (which is the forward-return holding-period label). Defaults
    # to "1h" — all current worldviews use 1-hour bars.
    bar_frequency: Optional[str] = None
    # Optional per-instrument bar metadata. Bar fetch routing is resolved from
    # the canonical instrument catalog (see rivus.catalog.api), never from a
    # user-supplied source; bar frequency must still match the scalar
    # ``bar_frequency`` until the engine has an explicit mixed-frequency
    # freshness contract.
    instrument_data: Optional[dict[str, dict[str, str]]] = None
    bar_frequencies_by_instrument: Optional[dict[str, str]] = None
    alpha_criteria: Optional[dict[str, Any]] = None
    # Per-worldview ML experiment acceptance thresholds (KEEP/DISCARD rules).
    # When unset, DEFAULT_ML_CRITERIA from rivus/ml_criteria.py applies.
    ml_criteria: Optional[dict[str, Any]] = None

    @field_validator("is_period", "oos_period", mode="before")
    @classmethod
    def _validate_period(cls, v: Any) -> Any:
        """Enforce [start, end] shape and ISO-date elements on period fields."""
        if v is None:
            return v
        if not isinstance(v, list) or len(v) != 2:
            raise ValueError(
                "is_period/oos_period must be a list of exactly two ISO dates: [start, end]"
            )
        parsed = []
        for item in v:
            try:
                parsed.append(datetime.date.fromisoformat(str(item)))
            except ValueError as exc:
                raise ValueError(
                    f"Period dates must be valid ISO dates (YYYY-MM-DD), got {item!r}"
                ) from exc
        if parsed[0] > parsed[1]:
            raise ValueError("Period start date must be <= end date")
        return v

    @field_validator("fee_model_kind", mode="before")
    @classmethod
    def _validate_fee_model_kind(cls, v: Any) -> Any:
        """Reject an unknown fee_model_kind at the request boundary (422) by
        delegating to the single store-layer validator (ADR-065) — no duplicate
        allow-list here. ``None`` (field absent/unset) passes through so
        present-only semantics are preserved."""
        if v is None:
            return v
        return _worldview_store._validated_fee_model_kind(v)

    @field_validator("price_domain_kind", mode="before")
    @classmethod
    def _validate_price_domain_kind(cls, v: Any) -> Any:
        """Reject an unknown price_domain_kind at the request boundary (422) by
        delegating to the single store-layer validator (ADR-118) — no duplicate
        allow-list here. ``None`` (field absent/unset) passes through so
        present-only semantics are preserved."""
        if v is None:
            return v
        return _worldview_store._validated_price_domain_kind(v)

    @field_validator("training_start", "training_end", mode="before")
    @classmethod
    def _validate_iso_date(cls, v: Any) -> Any:
        """Reject non-ISO-date strings at write time so fromisoformat is safe downstream."""
        if v is None:
            return v
        import datetime as _dt

        try:
            _dt.date.fromisoformat(str(v))
        except ValueError as exc:
            raise ValueError(
                f"training_start/training_end must be a valid ISO date (YYYY-MM-DD), got {v!r}"
            ) from exc
        return v

    @field_validator("ml_label_type", mode="before")
    @classmethod
    def _validate_ml_label_type(cls, v: Any) -> Any:
        """Reject unknown label types at write time; mirrors MLTrainRequest._validate_label_type."""
        if v is None:
            return v
        from flow_framework.v3.ml.label_types import _VALID_LABEL_TYPES  # noqa: PLC0415

        all_valid = _VALID_LABEL_TYPES | set(_UI_LABEL_TYPE_MAP.keys())
        if v not in all_valid:
            raise ValueError(f"Unknown ml_label_type {v!r}. Valid: {sorted(all_valid)}")
        return v

    @field_validator("ml_families", mode="before")
    @classmethod
    def _validate_ml_families(cls, v: Any) -> Any:
        """Reject unknown family names at write time."""
        if v is None:
            return v
        if not isinstance(v, list):
            raise ValueError("ml_families must be a list of family name strings")
        if not v:
            raise ValueError(
                "ml_families must not be empty if provided; omit the field to use the default"
            )
        from flow_framework.v3.features.family_catalog import list_builtin_families  # noqa: PLC0415

        known = set(list_builtin_families())
        unknown = [f for f in v if f not in known]
        if unknown:
            raise ValueError(
                f"Unknown ml_families entries: {unknown}. Built-in families: {sorted(known)}"
            )
        return v

    @field_validator("ml_lookback_bars", mode="before")
    @classmethod
    def _validate_ml_lookback_bars(cls, v: Any) -> Any:
        """Reject out-of-range lookback_bars at write time."""
        if v is None:
            return v
        try:
            iv = int(v)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"ml_lookback_bars must be an integer, got {v!r}") from exc
        if iv < 1 or iv > 10000:
            raise ValueError(f"ml_lookback_bars must be between 1 and 10000, got {iv}")
        return iv

    @field_validator("ml_frequency", mode="before")
    @classmethod
    def _validate_ml_frequency(cls, v: Any) -> Any:
        """Reject unknown bar frequencies at write time."""
        if v is None:
            return v
        if v not in _ML_VALID_FREQUENCIES:
            raise ValueError(
                f"ml_frequency {v!r} is not valid. Must be one of {sorted(_ML_VALID_FREQUENCIES)}"
            )
        return v

    @field_validator("bar_frequency", mode="before")
    @classmethod
    def _validate_bar_frequency(cls, v: Any) -> Any:
        """Reject unknown bar frequencies at write time."""
        if v is None:
            return v
        if v not in ALLOWED_WORLDVIEW_FREQUENCIES:
            raise ValueError(
                f"bar_frequency {v!r} is not valid. "
                f"Must be one of {sorted(ALLOWED_WORLDVIEW_FREQUENCIES)}"
            )
        return v

    @field_validator("bar_frequencies_by_instrument")
    @classmethod
    def _validate_bar_frequencies_by_instrument(
        cls, v: Optional[dict[str, str]]
    ) -> Optional[dict[str, str]]:
        """Reject unknown per-instrument bar frequencies at write time."""
        if v is None:
            return v
        invalid = {
            instrument_id: frequency
            for instrument_id, frequency in v.items()
            if frequency not in ALLOWED_WORLDVIEW_FREQUENCIES
        }
        if invalid:
            raise ValueError(
                "bar_frequencies_by_instrument contains unsupported frequencies: "
                f"{invalid}. Supported: {sorted(ALLOWED_WORLDVIEW_FREQUENCIES)}"
            )
        return v

    @field_validator("instrument_data")
    @classmethod
    def _validate_instrument_data(
        cls, v: Optional[dict[str, dict[str, str]]]
    ) -> Optional[dict[str, dict[str, str]]]:
        """Reject malformed per-instrument metadata rows at write time."""
        if v is None:
            return v
        for instrument_id, row in v.items():
            if "bar_source" in row:
                raise ValueError(
                    f"instrument_data[{instrument_id!r}].bar_source is no longer supported. "
                    "Bar routing is resolved through the instrument catalog; remove this key."
                )
            bar_frequency = row.get("bar_frequency")
            if bar_frequency is not None and bar_frequency not in ALLOWED_WORLDVIEW_FREQUENCIES:
                raise ValueError(
                    f"instrument_data[{instrument_id!r}].bar_frequency={bar_frequency!r} "
                    f"is not valid. Supported: {sorted(ALLOWED_WORLDVIEW_FREQUENCIES)}"
                )
        return v

    @field_validator("universe", mode="before")
    @classmethod
    def _validate_universe(cls, v: Any) -> Any:
        """Canonicalize universe entries to bare symbols at write time.

        Accepts canonical bare symbols or legacy exchange:PAIR ids; always
        stores the canonical bare symbol so bar-fetch routing resolves
        through the catalog bridge rather than a source-embedded id.
        """
        if not isinstance(v, list):
            raise ValueError("universe must be a list")
        normalized: list[str] = []
        for idx, item in enumerate(v):
            if not isinstance(item, str) or not item:
                raise ValueError(
                    f"universe entries must be non-empty strings, got entry {idx}: {item!r}"
                )
            normalized.append(canonicalize_source_id_if_needed(item))
        return normalized

    @field_validator("reference_instruments", mode="before")
    @classmethod
    def _validate_reference_instruments(cls, v: Any) -> Any:
        if v is None:
            return []
        if not isinstance(v, list):
            raise ValueError("reference_instruments must be a list")
        normalized: list[Any] = []
        for idx, ref in enumerate(v):
            if isinstance(ref, str):
                if not ref:
                    raise ValueError(
                        f"reference_instruments entries must be non-empty, got entry {idx}: {ref!r}"
                    )
                # Accept canonical bare symbols or legacy exchange:PAIR ids;
                # store the canonical bare symbol.
                normalized.append(canonicalize_source_id_if_needed(ref))
                continue
            if not isinstance(ref, dict):
                raise ValueError(
                    "reference_instruments entries must be strings or objects, "
                    f"got entry {idx}: {type(ref).__name__}"
                )
            instrument_id = ref.get("instrument_id")
            if not isinstance(instrument_id, str) or not instrument_id:
                raise ValueError(
                    "reference_instruments objects must include a non-empty "
                    f"instrument_id, got entry {idx}: {instrument_id!r}"
                )
            frequencies = ref.get("frequencies", ref.get("bar_frequencies"))
            if not isinstance(frequencies, list) or not frequencies:
                raise ValueError(
                    "reference_instruments objects must include a non-empty "
                    f"frequencies list, got entry {idx}: {frequencies!r}"
                )
            invalid = [freq for freq in frequencies if freq not in V3_VALID_FREQUENCIES]
            if invalid:
                raise ValueError(
                    f"reference_instruments entry {idx} has unsupported frequencies "
                    f"{invalid}. Supported: {list(V3_VALID_FREQUENCIES)}"
                )
            normalized_ref = dict(ref)
            normalized_ref["instrument_id"] = canonicalize_source_id_if_needed(instrument_id)
            normalized.append(normalized_ref)
        return normalized

    @field_validator("alpha_criteria", mode="before")
    @classmethod
    def _validate_alpha_criteria(cls, v: Any) -> Any:
        if v is None:
            return v
        if not isinstance(v, dict):
            raise ValueError("alpha_criteria must be a JSON object")
        for section_key in ("accepted", "full_alpha", "alpha_pool"):
            section = v.get(section_key)
            if section is None:
                continue
            if not isinstance(section, dict) or not isinstance(section.get("rules"), list):
                raise ValueError(f"alpha_criteria.{section_key}.rules must be a list")
            rules = section.get("rules") or []
            if section_key == "accepted" and not rules:
                raise ValueError("alpha_criteria.accepted.rules must contain at least one rule")
            for rule in rules:
                if not isinstance(rule, dict):
                    raise ValueError("alpha_criteria rules must be JSON objects")
                op = rule.get("op")
                if op not in VALID_CLASSIFY_OPS:
                    raise ValueError(f"Unknown op '{op}'; valid: {sorted(VALID_CLASSIFY_OPS)}")
                if "field" not in rule or "value" not in rule:
                    raise ValueError("alpha_criteria rules require field, op, and value")
        # ADR-167 AC-5: max_pool_correlation is a criteria sibling key (not
        # under accepted/full_alpha/alpha_pool) with no existing whitelist to
        # extend -- validate it explicitly here so a malformed value fails at
        # the write boundary rather than deep inside the pool-membership gate.
        if "max_pool_correlation" in v:
            max_pool_correlation = v.get("max_pool_correlation")
            if isinstance(max_pool_correlation, bool) or not isinstance(
                max_pool_correlation, (int, float)
            ):
                raise ValueError("alpha_criteria.max_pool_correlation must be a number")
            if not (0.0 < float(max_pool_correlation) <= 1.0):
                raise ValueError(
                    "alpha_criteria.max_pool_correlation must be in (0.0, 1.0], "
                    f"got {max_pool_correlation!r}"
                )
        return v

    @model_validator(mode="after")
    def _validate_training_window(self) -> "WorldviewModel":
        if self.training_start and self.training_end:
            start = datetime.date.fromisoformat(self.training_start)
            end = datetime.date.fromisoformat(self.training_end)
            if start > end:
                raise ValueError("training_start must be <= training_end")
        # ADR-195: never guess the worldview frequency. Per-instrument entries can
        # only be cross-checked against a declared worldview bar_frequency.
        declared: dict[str, str] = dict(self.bar_frequencies_by_instrument or {})
        if self.instrument_data is not None:
            declared.update(
                {
                    instrument_id: row["bar_frequency"]
                    for instrument_id, row in self.instrument_data.items()
                    if row.get("bar_frequency") is not None
                }
            )
        if declared and not self.bar_frequency:
            raise ValueError(
                "Per-instrument bar frequencies were supplied without a worldview "
                "bar_frequency to check them against; set bar_frequency explicitly. "
                f"Per-instrument entries: {declared}"
            )
        bar_frequency = self.bar_frequency
        mismatched = {
            instrument_id: frequency
            for instrument_id, frequency in declared.items()
            if frequency != bar_frequency
        }
        if mismatched:
            raise ValueError(
                "Mixed per-instrument bar frequencies are not supported yet. "
                f"Use the global bar_frequency={bar_frequency!r} for every instrument; "
                f"mismatched entries: {mismatched}"
            )
        return self

    @model_validator(mode="before")
    @classmethod
    def _strip_server_owned(cls, data: Any) -> Any:
        if isinstance(data, dict):
            for field in ("id", "active", "created_at"):
                data.pop(field, None)
        return data


@app.get("/api/worldviews")
async def list_worldviews(
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return every persisted worldview readable by the caller.

    Worldviews are user-owned records; callers read from their own partition.
    Reads via ``query_prefix("wv/")`` — one DynamoDB Query, no N+1.
    """
    effective_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)

    def _build() -> dict[str, list[dict]]:
        store = _get_user_store(effective_user_id)
        items = store.query_prefix("wv/")
        all_wvs: list[dict] = []
        for item in items:
            if item.get("content_type") != "json":
                continue
            try:
                wv = json.loads(item["content"])
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(wv, dict):
                normalized = _worldview_store._normalize_worldview_record(wv)
                if normalized is not wv:
                    store.write(str(item["key"]), normalized)
                    wv = normalized
                all_wvs.append(wv)
        # Worldviews are purely runtime records: nothing is auto-materialized here.
        # A user with no stored worldviews simply gets an empty list.
        visible = _filter_by_owner(all_wvs, effective_user_id)
        return {"worldviews": [_worldview_store.worldview_for_api(wv) for wv in visible]}

    return await run_blocking(_build)


def _enforce_worldview_instrument_catalog(payload: dict[str, Any]) -> None:
    """Reject a worldview payload whose instruments are not in the catalog.

    Applies the same canonical-instrument gate the MCP worldview tools use, so
    the REST create/update surface enforces the identical contract. Raises 422
    with a source-free message when validation fails.
    """
    from rivus.catalog.api import validate_worldview_instruments

    errors = validate_worldview_instruments(payload)
    if errors:
        raise HTTPException(
            status_code=422,
            detail="Worldview data selection is not available in the instrument catalog: "
            + "; ".join(errors),
        )


@app.post("/api/worldviews")
async def create_worldview(
    payload: WorldviewModel,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Create a new worldview. Always inactive; use /activate to switch."""
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)

    def _create() -> dict:
        payload_dict = payload.model_dump()
        _enforce_worldview_instrument_catalog(payload_dict)
        created = _worldview_store.create_worldview(payload_dict, user_id=caller_user_id)
        mirror = dict(created)
        if isinstance(payload_dict.get("alpha_criteria"), dict):
            mirror["alpha_criteria"] = copy.deepcopy(payload_dict["alpha_criteria"])
        if isinstance(payload_dict.get("ml_criteria"), dict):
            mirror["ml_criteria"] = copy.deepcopy(payload_dict["ml_criteria"])
        _save_wv_item(mirror, caller_user_id)
        return _worldview_store.worldview_for_api(created)

    return await run_blocking(_create)


def _check_worldview_write(wv_id: str, caller_user_id: Optional[str]) -> dict:
    """Raise 404/403 if the caller may not write to ``wv_id``.

    Uses ``_ownership_check_write`` so legacy callers (no ``X-Session-Id``
    header) bypass the ownership check during the rollout — header-aware
    callers get strict enforcement.

    Returns the existing worldview record so write handlers can update the
    canonical per-item layout without re-reading it.
    """
    if not caller_user_id:
        raise HTTPException(status_code=401, detail="Authentication required")
    store = _get_user_store(caller_user_id)
    existing: Optional[dict] = store.read(f"wv/{wv_id}")
    if existing is None:
        raise HTTPException(status_code=404, detail="Worldview not found")
    if not _ownership_check_write(caller_user_id, existing.get("user_id")):
        raise HTTPException(
            status_code=403,
            detail="Caller does not own this worldview",
        )
    return existing


def _update_wv_item_from_payload(
    existing: dict,
    payload: dict[str, Any],
    user_id: str,
) -> dict | None:
    """Update a worldview stored in the ``wv/{id}`` layout.

    The file-backed ``rivus.worldviews`` module remains the legacy persistence
    path, but some production records live only under ``wv/{id}``. This helper
    mirrors the editable-field behavior for that canonical item layout and
    returns ``None`` only for a real rename collision.
    """
    store = _get_user_store(user_id)
    old_id = str(existing.get("id") or "")
    if not old_id:
        old_key = next((k for k in ("name",) if existing.get(k)), None)
        old_id = str(existing[old_key]) if old_key else ""
    if not old_id:
        raise HTTPException(status_code=400, detail="Worldview record is missing an id")

    updated = dict(existing)
    new_name = payload.get("name")
    rename = new_name is not None and new_name != updated.get("name")
    new_id = old_id
    if rename:
        new_id = _worldview_store._validate_name(str(new_name))
        for item in store.query_prefix("wv/"):
            if item.get("content_type") != "json":
                continue
            try:
                other = json.loads(item["content"])
            except (json.JSONDecodeError, TypeError):
                continue
            if not isinstance(other, dict):
                continue
            if other.get("name") == new_id and other.get("id") != old_id:
                return None
        updated["id"] = new_id

    for field in (
        "name",
        "universe",
        "horizon",
        "bar_frequency",
        "instrument_data",
        "bar_frequencies_by_instrument",
        "benchmark",
        "fee_taker_bps",
        "fee_maker_bps",
        "fee_model_kind",
        "fee_taker_rate",
        "fee_maker_rate",
        "fee_maker_rebate_rate",
        "price_domain_kind",
        "prediction_universes",
        "reference_instruments",
        "is_period",
        "oos_period",
        "training_start",
        "training_end",
    ):
        if field not in payload:
            continue
        if field == "universe":
            updated[field] = [canonicalize_source_id_if_needed(v) for v in payload[field]]
        elif field == "prediction_universes":
            updated[field] = list(payload.get("prediction_universes") or [])
        elif field == "reference_instruments":
            updated[field] = _worldview_store._validated_reference_instruments(
                payload.get(field, [])
            )
        elif field in ("fee_taker_bps", "fee_maker_bps"):
            updated[field] = int(payload[field])
        elif field == "fee_model_kind":
            updated[field] = _worldview_store._validated_fee_model_kind(payload[field])
        elif field == "price_domain_kind":
            updated[field] = _worldview_store._validated_price_domain_kind(payload[field])
        elif field in ("fee_taker_rate", "fee_maker_rate", "fee_maker_rebate_rate"):
            updated[field] = float(payload[field])
        elif field == "bar_frequency":
            # ADR-195: the SAME guard as the legacy path. This layout is a
            # separate writer for the same records, so guarding only
            # ``_apply_worldview_payload`` would leave ``wv/{id}``-only
            # worldviews able to change frequency with signals already stored.
            updated[field] = _worldview_store.assert_bar_frequency_change_allowed(
                old_id,
                existing.get("bar_frequency"),
                payload[field],
            )
        elif field == "name" and rename:
            updated[field] = new_id
        elif field in ("is_period", "oos_period", "training_start", "training_end"):
            updated[field] = payload[field] or None
        else:
            updated[field] = payload[field]

    updated["user_id"] = updated.get("user_id") or user_id
    _save_wv_item(updated, user_id)
    if rename:
        store.delete(_wv_key(old_id))
    return updated


@app.put("/api/worldviews/{wv_id}")
async def update_worldview(
    wv_id: str,
    payload: WorldviewModel,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Update editable fields of an existing worldview."""
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    payload_dict = payload.model_dump(exclude_unset=True)

    def _update() -> dict:
        try:
            return _update_unguarded()
        except _worldview_store.BarFrequencyChangeRefusedError as exc:
            # HTTP boundary adapter: this refusal is caller-caused state
            # conflict (ADR-195), not a server fault, so it must not fall
            # through to the 500 handler. Catches exactly this type so an
            # unrelated ValueError from the update path still surfaces as a bug.
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    def _update_unguarded() -> dict:
        existing = _check_worldview_write(wv_id, caller_user_id)
        # Validate the merged (existing + updates) instrument selection so a
        # partial PUT that changes only bar_frequency is still checked against
        # the persisted universe.
        _enforce_worldview_instrument_catalog({**existing, **payload_dict})
        # Use ``exclude_unset=True`` so omitted fields (e.g. a PUT that updates
        # only ``horizon``) do not silently overwrite persisted state with
        # Pydantic defaults (e.g. ``prediction_universes=[]`` would clear a
        # rolling worldview's filter). The persistence layer's
        # ``if field in payload`` guard skips fields not present in the dict.
        updated = _worldview_store.update_worldview(
            wv_id,
            payload_dict,
            user_id=caller_user_id,
        )
        if updated is None:
            updated = _update_wv_item_from_payload(
                existing,
                payload_dict,
                caller_user_id,
            )
        if updated is None:
            raise HTTPException(status_code=409, detail="A worldview with that name already exists")
        if updated["id"] != wv_id:
            _get_user_store(caller_user_id).delete(_wv_key(wv_id))
        mirror = dict(updated)
        if isinstance(payload_dict.get("alpha_criteria"), dict):
            mirror["alpha_criteria"] = copy.deepcopy(payload_dict["alpha_criteria"])
        if isinstance(payload_dict.get("ml_criteria"), dict):
            mirror["ml_criteria"] = copy.deepcopy(payload_dict["ml_criteria"])
        _save_wv_item(mirror, caller_user_id)
        return _worldview_store.worldview_for_api(updated)

    return await run_blocking(_update)


@app.delete("/api/worldviews/{wv_id}")
async def delete_worldview(
    wv_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Delete a worldview by id."""
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)

    def _delete() -> None:
        _check_worldview_write(wv_id, caller_user_id)
        status = _worldview_store.delete_worldview(wv_id, user_id=caller_user_id)
        if status == "not_found":
            raise HTTPException(status_code=404, detail="Worldview not found")
        _get_user_store(caller_user_id).delete(_wv_key(wv_id))

    await run_blocking(_delete)
    return {"status": "ok"}


@app.post("/api/worldviews/{wv_id}/activate")
async def activate_worldview(
    wv_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Mark `wv_id` as active and clear the active flag everywhere else."""
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)

    def _activate() -> dict:
        _check_worldview_write(wv_id, caller_user_id)
        activated = _worldview_store.activate_worldview(wv_id, user_id=caller_user_id)
        if activated is None:
            raise HTTPException(status_code=404, detail="Worldview not found")
        # Sync active flag changes across all worldview items in the new store.
        effective_user_id = caller_user_id
        for wv in _worldview_store.load_worldviews(user_id=effective_user_id):
            _save_wv_item(wv, effective_user_id)
        return activated

    return await run_blocking(_activate)


# ---------------------------------------------------------------------------
# New alpha arch endpoints (Step 5)
# ---------------------------------------------------------------------------
# These endpoints implement the new per-file worldview detail, per-campaign
# detail, and per-alpha signal JSON layout introduced in the alpha arch redesign.
# They supplement (not replace) the existing endpoints so both old and new
# paths work during the transition.


def _load_worldview_pool_cache(wv_id: str, user_id: Optional[str] = None) -> list[dict]:
    """Return the per-worldview derived pool cache as a list.

    The pool cache is a *derived view* of the signals DAO — not a DynamoDB
    artifact. It is built live from ``query_by_worldview`` and held in an
    in-memory TTL cache so hot reads stay fast without persisting a redundant
    copy. Returns an empty list when the worldview has no signals so callers
    can iterate without ``None``-guards.

    Signals themselves are stored in a single shared DAO partitioned by
    worldview id, not by caller identity. ``user_id``, however, IS required
    to resolve the worldview's *own* ``alpha_criteria`` (specifically
    ``max_pool_correlation``) correctly: a worldview id is only unique within
    the owning user's per-user store (H1 correction, coordinator-flagged —
    the same "id is not globally unique" scoping bug C1 fixed for pair-cache
    keys, here for criteria resolution). The cache key includes ``user_id``
    so two users' worldviews that happen to share a ``wv_id`` string never
    share a resolved threshold; ``_rebuild_pool_cache`` invalidates by prefix
    accordingly.
    """
    cache_key = f"pool_cache_{wv_id}_{user_id or '_none'}"

    def _build():
        entries = _pool_cache_entries(wv_id)
        # ADR-205: the membership overlay is merged in, never computed here.
        # ADR-167 AC-6 put _compute_pool_membership inline at this point so
        # every admission path picked it up transitively via this cache's
        # invalidation; that made a greedy O(N^2) correlation walk part of
        # every synchronous alpha-pool read and blew the 30s client budget
        # once an accepted set reached ~50 alphas. The walk now runs off the
        # request thread (_pool_membership_overlay) and this build merges
        # whatever it last produced.
        #
        # An entry the overlay has no row for carries NO pool_membership
        # fields -- the same tri-state omission already used for
        # non-candidate entries and for the F2 unresolvable-criteria case
        # (see _pool_membership_criteria_for_worldview). It is never
        # defaulted to False and is never an error.
        membership = _pool_membership_overlay(wv_id, user_id)
        for entry in entries:
            info = membership.get(entry["id"])
            if info is not None:
                entry["pool_membership"] = info["pool_membership"]
                reason = info.get("pool_membership_reason")
                if reason is not None:
                    entry["pool_membership_reason"] = reason
                conflict_member = info.get("pool_membership_conflict_member")
                if conflict_member is not None:
                    entry["pool_membership_conflict_member"] = conflict_member
        return entries

    result = _cached(cache_key, ALPHA_POOL_CACHE_TTL, _build)
    return result if isinstance(result, list) else []


def _pool_cache_entries(wv_id: str) -> list[dict[str, Any]]:
    """Project one worldview's signal rows into thin pool-cache entries.

    One DynamoDB Query, no storage I/O. Extracted so the synchronous cache
    build and the off-thread membership refresh (ADR-205) read the same
    projection instead of maintaining two copies of it.
    """
    signals = _get_signal_dao().query_by_worldview(wv_id) or []
    return [
        {
            "id": s.get("id") or s.get("alpha_id"),
            "status": s.get("pool_status") or "evaluating",
            "campaign_id": s.get("source_campaign"),
            # Zero-extra-I/O: both are already flat fields on the
            # DynamoDB item returned by query_by_worldview (no
            # ProjectionExpression restricts it). peak_ic feeds
            # _compute_pool_membership's AC-6a total order;
            # signal_store_path lets it distinguish "no signal ever
            # recorded" (ADR-015, normal) from "recorded but the parquet
            # is gone" (a real anomaly) when logging an unloadable frame.
            "peak_ic": s.get("peak_ic"),
            "signal_store_path": s.get("signal_store_path"),
        }
        for s in signals
        if s.get("id") or s.get("alpha_id")
    ]


def _pool_membership_overlay(wv_id: str, user_id: Optional[str]) -> dict[str, dict[str, Any]]:
    """Return the last-computed ``pool_membership`` overlay for a worldview.

    ADR-205. ``pool_membership`` stays exactly what ADR-167 made it — derived,
    order-independent, unpersisted, computed by :func:`_compute_pool_membership`
    from the accepted set and the durable pair-correlation store. Only *where*
    it is computed changes: never on a synchronous read path, because that walk
    is O(N^2) in storage round trips and a read has a client budget.

    Returns the overlay when it is fresh; otherwise schedules one off-thread
    refresh (single-flight per worldview/user) and returns the previous overlay,
    or ``{}`` when none was ever computed. ``{}`` is the tri-state omission,
    not an error: callers leave the membership fields off the row entirely.

    Consequence, stated plainly: membership is eventually consistent with
    respect to an admission write, bounded by ``POOL_MEMBERSHIP_TTL`` seconds.
    ``_rebuild_pool_cache`` expires the overlay on a metrics write, so in
    practice the bound is one refresh, not one TTL window.
    """
    key = f"{wv_id}::{user_id or '_none'}"
    now = time.time()
    with _POOL_MEMBERSHIP_LOCK:
        entry = _POOL_MEMBERSHIP_OVERLAY.get(key)
        if entry is not None and now < entry[1]:
            return entry[0]
        if key not in _POOL_MEMBERSHIP_INFLIGHT:
            _POOL_MEMBERSHIP_INFLIGHT.add(key)
            _POOL_MEMBERSHIP_EXECUTOR.submit(_refresh_pool_membership, wv_id, user_id, key)
        return entry[0] if entry is not None else {}


def _refresh_pool_membership(wv_id: str, user_id: Optional[str], key: str) -> None:
    """Recompute one worldview's membership overlay off the request thread.

    Runs the same :func:`_compute_pool_membership` walk the read path used to
    run inline, with the same criteria resolution. Thousands of correlation
    round trips are acceptable here and are not acceptable on a request.
    """
    try:
        criteria = _pool_membership_criteria_for_worldview(wv_id, user_id)
        # F2 (ADR-167): criteria is None when it could not be resolved for
        # THIS worldview/user -- skip the membership pass entirely rather
        # than guess a threshold. The overlay stays whatever it was.
        if criteria is None:
            return
        membership = _compute_pool_membership(_pool_cache_entries(wv_id), criteria, wv_id)
        with _POOL_MEMBERSHIP_LOCK:
            if (
                len(_POOL_MEMBERSHIP_OVERLAY) >= _POOL_MEMBERSHIP_CACHE_MAX_SIZE
                and key not in _POOL_MEMBERSHIP_OVERLAY
            ):
                # Drop the entry closest to expiry. Evicting a live overlay
                # only costs a recompute; it never changes a membership answer.
                _POOL_MEMBERSHIP_OVERLAY.pop(
                    min(_POOL_MEMBERSHIP_OVERLAY, key=lambda k: _POOL_MEMBERSHIP_OVERLAY[k][1])
                )
            _POOL_MEMBERSHIP_OVERLAY[key] = (membership, time.time() + POOL_MEMBERSHIP_TTL)
    except Exception:
        # Nothing ever calls .result() on this Future, so an escaping
        # exception would be stored on it and never surfaced anywhere -- no
        # log, no traceback, a refresh that simply stops producing. Catching
        # it here is the only way it becomes visible. Recovery itself does
        # NOT depend on this catch: the finally below clears the in-flight
        # key either way, so the next read reschedules regardless.
        logger.error(
            "pool_membership_refresh_failed",
            extra={"worldview_id": wv_id, "user_id": user_id},
            exc_info=True,
        )
    finally:
        with _POOL_MEMBERSHIP_LOCK:
            _POOL_MEMBERSHIP_INFLIGHT.discard(key)


def _expire_pool_membership_overlay(wv_id: str) -> None:
    """Mark every user's overlay for ``wv_id`` stale so the next read refreshes it.

    Expiring rather than deleting is deliberate: the next read still serves the
    previous membership while the refresh runs, instead of dropping the fields
    to the tri-state omission and making an admitted alpha briefly look
    never-evaluated.
    """
    with _POOL_MEMBERSHIP_LOCK:
        for key, (value, _expiry) in list(_POOL_MEMBERSHIP_OVERLAY.items()):
            if key.split("::", 1)[0] == wv_id:
                _POOL_MEMBERSHIP_OVERLAY[key] = (value, 0.0)


def _pool_membership_criteria_for_worldview(
    wv_id: str, user_id: Optional[str]
) -> Optional[dict[str, Any]]:
    """Resolve the ``alpha_criteria`` dict used for ``max_pool_correlation``.

    H1 correction (coordinator-flagged, verified): the original version
    ignored the caller's own ``user_id`` and always resolved the worldview
    via the FIRST ADMIN's per-user store, so any worldview not owned by that
    admin silently fell back to :data:`DEFAULT_ALPHA_CRITERIA` (``CORR_MAX``)
    with no log and no error -- a silent default for a required input, on a
    gate, making a worldview's own ``max_pool_correlation`` inert. Callers
    (``_load_worldview_pool_cache``, ``_reclassify_worldview_membership``)
    now thread their own ``user_id`` through instead.

    F2 correction (coordinator-flagged): when ``user_id`` is genuinely
    unavailable, or the detail is unresolvable under it, this returns
    ``None`` rather than a default -- a fallback to ``DEFAULT_ALPHA_CRITERIA``
    would compute a confident ``pool_membership: False`` derived from a
    threshold that may not be this worldview's at all (the same failure
    class as C1, wrong threshold in place of a wrong cache key). ``None``
    tells the caller to skip the membership pass entirely rather than
    evaluate against a guessed threshold; entries carry no membership fields
    for this build, the same "never evaluated" tri-state omission already
    used for non-candidate entries. Always logs at ERROR first (no-fallbacks
    rule) -- see ADR-167 Consequences.
    """
    if not user_id:
        logger.error(
            "pool_membership_criteria_no_user_id",
            extra={"worldview_id": wv_id},
        )
        return None
    detail = _load_worldview_detail(wv_id, user_id=user_id)
    if detail is None:
        logger.error(
            "pool_membership_criteria_unresolvable",
            extra={"worldview_id": wv_id, "user_id": user_id},
        )
        return None
    return detail.get("alpha_criteria") or DEFAULT_ALPHA_CRITERIA


def _compute_pool_membership(
    accepted_entries: list[dict[str, Any]],
    criteria: dict[str, Any],
    worldview_id: str,
) -> dict[str, dict[str, Any]]:
    """Derive ``pool_membership`` for a worldview's accepted alphas (ADR-167 AC-6).

    Pure function of (accepted set, their ``peak_ic``, pairwise correlations,
    threshold): greedy-selects candidates over a pinned total order —
    ``peak_ic`` descending, ``alpha_id`` ascending tiebreak (AC-6a) — rejecting
    any candidate whose ``|corr|`` against an already-selected member is at or
    above the worldview's ``max_pool_correlation`` threshold. The result is
    invariant to the *arrival* order of ``accepted_entries``, because the sort
    key never depends on input order and ties are broken by ``alpha_id``.

    Reads pairwise correlations from the durable
    :class:`SignalPairCorrelationStore` (AC-6c), keyed on the full,
    worldview-scoped ``alpha_storage_id`` stem — NEVER a bare alpha id (C1
    correction: alpha ids are unique only within a worldview, e.g. agent
    proposal slugs like ``loop-3-proposal-1``; a bare-id key would let one
    worldview's cached correlation leak into another's). Pair VALUES are
    prefetched in one LIST plus one bulk read (``load_cached_values``), so a
    cache hit really is a zero-I/O dict lookup and only genuinely new pairs
    trigger a Parquet read. The earlier ``list_cached_keys`` prefetch made
    only the *existence* check free and still issued a GET per pair, which is
    what made this walk unaffordable on a request thread (ADR-205).

    ADR-205: this function is called from :func:`_refresh_pool_membership` on
    a background thread, never from a read endpoint. It is still O(N^2) in
    pair lookups; that cost is acceptable off the request path and is not
    acceptable on it.

    A candidate whose OWN signal frame cannot be loaded is handled PER ALPHA,
    not by aborting the whole walk: it gets
    ``POOL_CORRELATION_UNDETERMINED`` (never excluded — an unloadable signal
    cannot be proven redundant) and is never added to the selected-members
    set used for later conflict checks, so one unloadable alpha can never
    silently suppress a later, genuinely-correlated candidate (it is simply
    never compared against). ADR-015 makes "accepted without a signal file"
    a normal, everyday state (see
    ``tests/rivus/test_alpha_pool_accepted_requires_signal_store_path.py``),
    so this path is expected to fire routinely -- logged at debug when no
    ``signal_store_path`` was ever recorded, at error when a path WAS
    recorded but the parquet is absent (a real anomaly). A storage-level
    failure (S3 unreachable/misconfigured — H3) degrades EVERY candidate to
    undetermined rather than raising out of this function: before this gate
    existed, the pool cache had zero storage dependency, so letting a
    transient S3 problem propagate would 500 the whole ``/api/alpha-pool``
    listing, not just the membership overlay. S3 is an API call, squarely
    inside CLAUDE.md's try/except carve-out.

    Does NOT apply the family-concentration cap ``scripts/rebuild_alpha_pool.py``
    layers on top of the correlation gate (AC-6b) — this is the correlation
    gate only. Never reads or writes ``pool_status``.

    Returns, for every entry with ``status == PoolStatus.ACCEPTED``:
    ``{alpha_id: {"pool_membership": bool, "pool_membership_reason":
    AlphaRejectionReason | None, "pool_membership_conflict_member": str |
    None}}`` — the conflict-member field names which already-selected member
    triggered an exclusion or undetermined result, so an operator seeing
    ``REJECTED_POOL_CORRELATION`` can tell *against what*.
    """
    # F1 (reviewer-flagged): only storage/JSON/missing-signal failures are
    # "expected" here. get_or_compute's miss path runs compute_signal_correlation
    # -- our own pandas/scipy code -- and a KeyError/TypeError/ValueError from a
    # genuine bug there must propagate, not be reported as
    # POOL_CORRELATION_UNDETERMINED (the routine everyday outcome), or a real
    # logic bug becomes silently indistinguishable from thin overlap and the
    # gate quietly stops gating.
    from botocore.exceptions import BotoCoreError, ClientError

    from flow_framework.v3.analysis.signal_pair_correlation_store import (
        MissingSignalError,
        SignalPairCorrelationStore,
    )
    from flow_framework.v3.analysis.signal_store import _signal_key, load_signal_score_frame
    from flow_framework.v3.features.alpha_identity import (
        alpha_storage_id as _aid,
    )
    from flow_framework.v3.features.alpha_identity import safe_alpha_component

    _pair_compute_expected_exceptions: tuple[type[BaseException], ...] = (
        OSError,
        json.JSONDecodeError,
        ClientError,
        BotoCoreError,
        MissingSignalError,
    )

    def _sort_key(entry: dict[str, Any]) -> tuple[float, str]:
        peak_ic = entry.get("peak_ic")
        # AC-6a: peak_ic descending, alpha_id ascending tiebreak -- a pinned
        # total order, not "whatever order the DAO happened to return".
        return (-(peak_ic if peak_ic is not None else float("-inf")), entry.get("id") or "")

    candidates = [e for e in accepted_entries if e.get("status") == PoolStatus.ACCEPTED]
    candidates.sort(key=_sort_key)
    threshold = resolve_max_pool_correlation(criteria)

    def _undetermined_for_all() -> dict[str, dict[str, Any]]:
        return {
            e["id"]: {
                "pool_membership": True,
                "pool_membership_reason": AlphaRejectionReason.POOL_CORRELATION_UNDETERMINED,
                "pool_membership_conflict_member": None,
            }
            for e in candidates
            if e.get("id")
        }

    # H3: everything below is I/O against the storage backend. A failure here
    # (missing S3_BUCKET, throttling, network) must not take down the whole
    # listing -- degrade every candidate to undetermined instead.
    try:
        backend = get_storage_backend_for_correlations()
        store = SignalPairCorrelationStore(backend=backend)
        known_pair_values = store.load_cached_values(worldview_id)
        known_signal_keys = set(backend.list_keys(_signal_key(safe_alpha_component(worldview_id))))
    except Exception:
        logger.error(
            "pool_membership_storage_unavailable",
            extra={"worldview_id": worldview_id},
            exc_info=True,
        )
        return _undetermined_for_all()

    frame_cache: dict = {}

    def _load_frame(stem: str):
        if stem not in frame_cache:
            frame_cache[stem] = load_signal_score_frame(stem, backend=backend)
        return frame_cache[stem]

    def _frame_exists(stem: str) -> bool:
        # Prefetched set membership, not a per-alpha HEAD (H2).
        return _signal_key(f"{stem}.parquet") in known_signal_keys

    def _log_missing_signal(entry: dict[str, Any], alpha_id: str) -> None:
        if entry.get("signal_store_path"):
            # A path was recorded but the parquet is gone -- a genuine
            # data-integrity anomaly, not the normal ADR-015 case.
            logger.error(
                "pool_membership_signal_missing_from_storage",
                extra={
                    "worldview_id": worldview_id,
                    "alpha_id": alpha_id,
                    "signal_store_path": entry.get("signal_store_path"),
                },
            )
        else:
            # ADR-015: accepted without a signal file at all is expected.
            logger.debug(
                "pool_membership_signal_store_path_absent",
                extra={"worldview_id": worldview_id, "alpha_id": alpha_id},
            )

    selected_ids: list[str] = []
    selected_stems: list[str] = []
    result: dict[str, dict[str, Any]] = {}
    for entry in candidates:
        alpha_id = entry.get("id")
        if not alpha_id:
            continue
        stem = _aid(worldview_id, alpha_id)

        if not _frame_exists(stem):
            _log_missing_signal(entry, alpha_id)
            result[alpha_id] = {
                "pool_membership": True,
                "pool_membership_reason": AlphaRejectionReason.POOL_CORRELATION_UNDETERMINED,
                "pool_membership_conflict_member": None,
            }
            # Never added to selected_ids/selected_stems: an alpha we cannot
            # load can never be a correlation partner, so it must never sit
            # in the already-selected set later candidates are checked
            # against.
            continue

        try:
            member_corrs: dict[str, Optional[float]] = {
                member_id: store.get_or_compute(
                    stem, member_stem, _load_frame, known_values=known_pair_values
                )
                for member_id, member_stem in zip(selected_ids, selected_stems)
            }
        except _pair_compute_expected_exceptions:
            # A storage/JSON failure mid-walk (S3 throttle, transient network
            # error, a corrupt cache entry the store's own self-heal could not
            # recover, or a previously-verified frame vanishing mid-build)
            # degrades THIS alpha to undetermined rather than aborting the
            # whole build (H3 applied per-alpha, matching AC-7's own logic).
            # Deliberately narrow (F1, reviewer-flagged): get_or_compute's
            # miss path runs compute_signal_correlation -- our own code, not
            # I/O -- and a bug there (KeyError/TypeError/ValueError) must
            # raise, not be silently relabeled as the routine "undetermined"
            # outcome.
            logger.error(
                "pool_membership_pair_computation_failed",
                extra={"worldview_id": worldview_id, "alpha_id": alpha_id},
                exc_info=True,
            )
            result[alpha_id] = {
                "pool_membership": True,
                "pool_membership_reason": AlphaRejectionReason.POOL_CORRELATION_UNDETERMINED,
                "pool_membership_conflict_member": None,
            }
            continue

        reason, offending_member = pool_correlation_rejection_reason(member_corrs, threshold)
        if reason == AlphaRejectionReason.POOL_CORRELATION:
            result[alpha_id] = {
                "pool_membership": False,
                "pool_membership_reason": reason,
                "pool_membership_conflict_member": offending_member,
            }
            continue
        selected_ids.append(alpha_id)
        selected_stems.append(stem)
        result[alpha_id] = {
            "pool_membership": True,
            "pool_membership_reason": reason,
            "pool_membership_conflict_member": offending_member,
        }
    return result


def _load_worldview_detail(wv_id: str, user_id: Optional[str] = None) -> dict | None:
    """Load the merged worldview record for ``wv_id``.

    Read order (first non-None wins):
    1. New per-item key ``"wv/{wv_id}"`` (written by create/update/activate/patch_criteria).
    2. Legacy DAO key ``"worldview-{wv_id}"`` (written by ``rivus.worldviews._save_detail_backend``
       and by test fixtures seeding the DAO directly).
    3. Filesystem detail file written by :mod:`rivus.worldviews` create_worldview.

    ``user_id`` selects which per-user store to read from. When omitted the
    detail is considered unresolved; Rivus does not read a shared owner.
    Returns ``None`` when the worldview is absent in all sources.
    """
    if not user_id:
        return None
    uid = user_id
    store = _get_user_store(uid)
    # 1. New per-item key.
    result = store.read(_wv_key(wv_id))
    if result is not None:
        normalized = _worldview_store._normalize_worldview_record(result)
        if normalized is not result:
            result = normalized
            store.write(_wv_key(wv_id), result)
        migrated = _migrate_legacy_default_alpha_criteria(result.get("alpha_criteria"))
        if migrated is not result.get("alpha_criteria"):
            result = {**result, "alpha_criteria": migrated}
            store.write(_wv_key(wv_id), result)
        return result
    # 2. Legacy DAO path (backward compat for callers not yet writing the new key).
    result = _get_worldview_dao(uid).get(wv_id)
    if result is not None:
        migrated = _migrate_legacy_default_alpha_criteria(result.get("alpha_criteria"))
        if migrated is not result.get("alpha_criteria"):
            result = {**result, "alpha_criteria": migrated}
            _get_worldview_dao(uid).put(wv_id, result)
        return result
    # 3. Filesystem file.
    return _worldview_store.load_worldview_detail(wv_id, user_id=uid)


def _pick_worldview_bundle(wv_id: str, user_id: Optional[str] = None) -> dict | None:
    """Compatibility wrapper for launch-time worldview selection."""
    return _load_worldview_detail(wv_id, user_id=user_id)


def _load_alpha_signal_meta(alpha_id: str, wv_id: str) -> dict | None:
    """Load alpha signal metadata from the ``rivus-signals`` table.

    Signals are stored in a dedicated DynamoDB table keyed by
    ``(worldview_id, alpha_id)``; there is no per-user partitioning.
    """
    return _get_signal_dao().get(wv_id, alpha_id)


def _load_alpha_signals_batch(alpha_ids: list[str], wv_id: str) -> dict[str, dict | None]:
    """Bulk-load signal metadata for ``alpha_ids`` under one worldview.

    Uses the ``rivus-signals`` DAO's chunked ``BatchGetItem`` path; missing ids
    materialize as ``None`` so callers preserve their own ordering.
    """
    if not alpha_ids:
        return {}
    return _get_signal_dao().batch_get(wv_id, list(alpha_ids))


def _known_worldview_ids() -> list[str]:
    """Return every worldview id known to the first admin store.

    The DAO's ``rivus-signals`` table is partitioned by ``worldview_id``,
    so cross-worldview helpers (locate owning worldview, list every
    signal) fan out one ``query_by_worldview`` per id. A future GSI on
    ``alpha_id → worldview_id`` would let us collapse this into a single
    query.

    Reads the canonical per-item worldview records (``wv/{id}``).
    """
    admin = _user_registry.get_first_admin()
    admin_user_id = str((admin or {}).get("user_id") or "").strip()
    if not admin_user_id:
        return []
    store = _get_user_store(admin_user_id)
    items = store.query_prefix("wv/", consistent=False)
    out: list[str] = []
    for item in items:
        key = item.get("key", "")
        if key.startswith("wv/"):
            wv_id = key[len("wv/") :]
            if wv_id:
                out.append(wv_id)
    return out


def _user_worldview_ids(user_id: Optional[str]) -> list[str]:
    """Return all worldview IDs registered for ``user_id``.

    Reads the canonical per-item worldview records (``wv/{id}``) via one
    prefix query.
    Returns an empty list when no worldviews are found.
    """
    if not user_id:
        return []
    store = _get_user_store(user_id)
    items = store.query_prefix("wv/", consistent=False)
    out: list[str] = []
    for item in items:
        key = item.get("key", "")
        if key.startswith("wv/"):
            wv_id = key[len("wv/") :]
            if wv_id:
                out.append(wv_id)
    return out


def _find_signal_worldview_id(alpha_id: str, caller_user_id: Optional[str] = None) -> Optional[str]:
    """Locate which worldview owns ``alpha_id`` by scanning the signals table.

    Iterates over candidate worldviews and probes the ``rivus-signals`` DAO for
    a matching row. Returns the first worldview id whose ``(wv, alpha_id)``
    key exists; ``None`` when no candidate worldview owns the alpha.

    Tenant isolation: when ``caller_user_id`` is provided, the scan is bounded
    to that caller's own worldviews (``_user_worldview_ids``) so a strategy-slug
    collision across users cannot resolve to — and later mutate — another
    tenant's signal pool. When no caller is supplied, the scan is limited to
    admin-known worldviews and does not invent an owner.

    A future GSI on ``alpha_id → worldview_id`` would replace this scan.
    """
    dao = _get_signal_dao()
    if caller_user_id is not None:
        candidate_wv_ids = sorted(_user_worldview_ids(caller_user_id))
    else:
        candidate_wv_ids = sorted(_known_worldview_ids())
    for wv_id in candidate_wv_ids:
        if dao.get(wv_id, alpha_id) is not None:
            return wv_id
    return None


def _enumerate_signal_keys(user_id: str) -> list[tuple[str, str, str]]:
    """Return ``[(wv_id, alpha_id, store_key), ...]`` for every signal in the DAO.

    Replaces the previous filesystem / query_prefix scan with a fan-out
    over every known worldview's signals via the DAO. The ``store_key``
    third tuple element is kept for caller compat (formerly used to
    address ``DynamoDBBackend``); current callers ignore it.

    Result is cached per user_id for ``USER_SIGNALS_CACHE_TTL`` seconds to
    avoid a DynamoDB Query for every worldview on every /api/alphas poll cycle.
    A future GSI on ``alpha_id → worldview_id`` would replace this scan.
    """

    def _fetch() -> list[tuple[str, str, str]]:
        out: list[tuple[str, str, str]] = []
        dao = _get_signal_dao()
        for wv_id in sorted(_known_worldview_ids()):
            for sig in dao.query_by_worldview(wv_id):
                alpha_id = sig.get("id") or sig.get("alpha_id")
                if not isinstance(alpha_id, str) or not alpha_id:
                    continue
                out.append((wv_id, alpha_id, f"worldview-{wv_id}/signals/{alpha_id}"))
        return out

    return _cached(f"signal_keys:{user_id}", USER_SIGNALS_CACHE_TTL, _fetch)


def _find_signal_entry_by_slug(slug: str, user_id: Optional[str]) -> Optional[dict]:
    """Search every known worldview's signals for an alpha matching ``slug``.

    Two-pass design:
    1. Fast path: alpha_id IS the slug — probe each worldview directly.
    2. Slow path: enumerate all signals and match by the ``name`` field.

    A future GSI on ``alpha_id → worldview_id`` would let the fast path
    skip the per-worldview probe.
    """
    dao = _get_signal_dao()
    candidate_worldview_ids: list[str] = []
    if user_id:
        candidate_worldview_ids.extend(sorted(_user_worldview_ids(user_id)))
    candidate_worldview_ids.extend(sorted(_known_worldview_ids()))
    worldview_ids = list(dict.fromkeys(candidate_worldview_ids))
    # Fast path: alpha_id matches slug directly.
    for wv_id in worldview_ids:
        hit = dao.get(wv_id, slug)
        if hit is not None:
            out = dict(hit)
            out.setdefault("worldview_id", wv_id)
            return out
    # Slow path: scan every worldview and match by ``name``.
    for wv_id in worldview_ids:
        for sig in dao.query_by_worldview(wv_id):
            if isinstance(sig, dict) and sig.get("name") == slug:
                out = dict(sig)
                out.setdefault("worldview_id", wv_id)
                return out
    return None


def _has_signal_store_path(row: dict[str, Any]) -> bool:
    """True when ``row`` carries a non-empty ``signal_store_path`` string."""
    path = row.get("signal_store_path")
    return isinstance(path, str) and bool(path.strip())


def _demote_accepted_missing_signal_store_path(alpha_id: str, worldview_id: str) -> None:
    """Demote a broken accepted alpha (no signal_store_path) to FAULT, durably.

    Persists ``PoolStatus.FAULT`` plus an explicit ``pool_status_reason`` /
    ``fault_reason`` so the demotion is auditable and never silent
    (RV-alpha-pool-missing-signal-path-6f2c).
    """
    _set_signal_pool_status(alpha_id, PoolStatus.FAULT.value, worldview_id=worldview_id)
    _get_signal_dao().update_fields(
        worldview_id,
        alpha_id,
        pool_status_reason=_ACCEPTED_MISSING_SIGNAL_STORE_PATH_REASON,
        fault_reason=_ACCEPTED_MISSING_SIGNAL_STORE_PATH_REASON,
    )
    logger.warning(
        "alpha_pool_accepted_missing_signal_store_path_demoted",
        extra={"alpha_id": alpha_id, "worldview_id": worldview_id},
    )


def _set_signal_pool_status(
    alpha_id: str,
    pool_status: str,
    worldview_id: str,
    source_campaign: Optional[str] = None,
) -> None:
    """Write pool_status for ``(worldview_id, alpha_id)`` via the signals DAO.

    ADR-015: signals are the single source of truth for pool membership.
    Signals are keyed by worldview, so ``worldview_id`` is required to address
    the row and is always written back into the signal payload. There is no
    per-user partitioning; all writes go through ``_get_signal_dao()``.

    Raises ValueError for any pool_status not in the canonical value set.
    """
    if pool_status not in _CANONICAL_POOL_STATUSES:
        raise ValueError(
            f"Invalid pool_status '{pool_status}'. "
            f"Must be one of: {sorted(_CANONICAL_POOL_STATUSES)}"
        )
    dao = _get_signal_dao()
    existing = dao.get(worldview_id, alpha_id)
    if existing is None:
        # Signal does not exist yet — seed a minimal row so the pool_status
        # update is durable. ``put`` is full-replace, so we include the
        # composite-key fields the DAO needs to materialize a new item.
        seed: dict[str, Any] = {
            "id": alpha_id,
            "pool_status": pool_status,
        }
        if source_campaign is not None:
            seed["source_campaign"] = source_campaign
        dao.put(seed, worldview_id=worldview_id)
        return
    # Signal exists — partial UpdateItem keeps the rest of the row intact.
    fields: dict[str, Any] = {"pool_status": pool_status}
    if source_campaign is not None:
        fields["source_campaign"] = source_campaign
    dao.update_fields(worldview_id, alpha_id, **fields)


def _rebuild_pool_cache(wv_id: str) -> None:
    """Invalidate the in-memory pool cache for a worldview.

    ADR-015: the per-worldview pool cache is a derived view built from signal
    rows. Signals are authoritative in ``rivus-signals`` — there is no
    redundant DynamoDB copy to maintain. Invalidating the in-memory TTL entry
    forces the next ``_load_worldview_pool_cache`` call to re-fetch live from
    the DAO.

    Prefix, not exact-key: ``_load_worldview_pool_cache``'s cache key is
    ``pool_cache_{wv_id}_{user_id}`` (H1 — the criteria resolved inside it
    are per-user-owned-worldview, not global), so an exact-match invalidation
    of ``pool_cache_{wv_id}`` would silently miss every per-user variant.
    """
    _invalidate_cache_prefix(f"pool_cache_{wv_id}_")
    # ADR-205: membership is no longer recomputed by the cache build, so
    # dropping the cache entry alone would leave the overlay serving a
    # pre-write result for up to POOL_MEMBERSHIP_TTL. Expiring it here makes
    # the next read schedule a refresh, which is what keeps membership as
    # fresh in practice as it was when the walk ran inline.
    _expire_pool_membership_overlay(wv_id)
    # Also drop the per-(worldview, user) /api/alpha-pool response cache so
    # the next read rebuilds from the refreshed pool cache (spec AC 10).
    _invalidate_cache_prefix("alpha_pool:")
    # Drop the merged all-worldview snapshot so the next /api/alphas cold
    # build re-fetches from DynamoDB rather than serving a stale snapshot.
    _invalidate_cache(_ALPHA_POOL_ALL_CACHE_KEY)
    # Clear slug lookup cache so newly promoted/updated alphas are visible immediately.
    _ALPHA_SLUG_CACHE.clear()
    _ALPHA_WORLDVIEW_IDENTITY_CACHE.clear()


def _reclassify_worldview_membership(
    wv_id: str,
    user_id: Optional[str] = None,
) -> dict | None:
    """Re-run classify_alpha for all alphas in a worldview's pool cache.

    ADR-015: membership source of truth is the signals DAO + pool cache, not
    ``alpha_membership`` in the worldview detail. For each entry in the
    worldview's pool cache, load metrics from the signal row via the DAO,
    classify against the worldview criteria, and write the updated
    ``pool_status`` back through the DAO. Rebuilds the pool cache afterward.

    Returns a dict with keys:
        - 'changed': list of {id, old_classification, new_classification}
        - 'worldview_id': wv_id
    Returns None when the worldview detail file is absent (criteria unavailable).

    ``user_id`` routes worldview detail reads to the owner's per-user store.
    """
    detail = _load_worldview_detail(wv_id, user_id=user_id)
    if detail is None:
        return None

    criteria = detail.get("alpha_criteria") or {}

    # Read pool cache (new arch) — fall back to alpha_membership if cache absent.
    # The signals DAO is global; user_id also threads into pool_membership's
    # max_pool_correlation resolution (H1).
    pool_cache: list[dict] = _load_worldview_pool_cache(wv_id, user_id=user_id)
    if not pool_cache:
        pool_cache = [
            {"id": e.get("id"), "status": e.get("classification", "evaluating")}
            for e in (detail.get("alpha_membership") or [])
            if e.get("id")
        ]

    changed: list[dict] = []

    for entry in pool_cache:
        alpha_id = entry.get("id")
        if not alpha_id:
            continue

        signal = _load_alpha_signal_meta(alpha_id, wv_id=wv_id)
        metrics: dict = _alpha_metrics_for_classification(signal) if signal else {}

        old_status = entry.get("pool_status") or entry.get("status", "evaluating")
        classification_metrics = metrics_for_alpha_classification(metrics) if metrics else {}
        new_status = (
            classify_alpha(classification_metrics, criteria)
            if classification_metrics
            else "evaluating"
        )
        # Anti-overfitting Layer 9: an OOS-evaluated alpha whose IS/OOS peak_ic
        # diverges beyond tolerance is downgraded even if the metric rules
        # alone would accept it. An IS-only alpha (no oos_peak_ic yet) is
        # unaffected — divergence_gate_rejection_reason returns None when
        # either source metric is absent.
        if new_status == "accepted" and divergence_gate_rejection_reason(metrics) is not None:
            new_status = "rejected"

        if old_status != new_status:
            changed.append(
                {
                    "id": alpha_id,
                    "old_classification": old_status,
                    "new_classification": new_status,
                }
            )

        # Write updated pool_status back through the signals DAO.
        _set_signal_pool_status(alpha_id, new_status, worldview_id=wv_id)

    # Rebuild pool cache from the now-updated signal rows.
    _rebuild_pool_cache(wv_id)

    return {"worldview_id": wv_id, "changed": changed}


_WV_ID_PATH = ApiPath(..., pattern=r"^[A-Za-z0-9_-]+$")
_RC_ID_PATH = ApiPath(..., pattern=r"^[A-Za-z0-9_-]+$")
_ALPHA_ID_PATH = ApiPath(..., pattern=r"^[A-Za-z0-9_-]+$")


@app.get("/api/worldviews/{wv_id}")
async def get_worldview_detail(
    wv_id: str = _WV_ID_PATH,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return full worldview detail including alpha_criteria and alpha_membership."""
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    detail = _load_worldview_detail(wv_id, user_id=caller_user_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Worldview not found")
    return detail


@app.get("/api/worldviews/{wv_id}/validate")
async def validate_worldview_data_contract(
    wv_id: str = _WV_ID_PATH,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Run the data-contract preflight gate for a worldview and return the report.

    Single-pass validation of the whole data contract (listing dates, exchange
    calendars, bar-cache slug collisions, fee/engine fields) so a worldview can be
    validated at creation time. Returns the machine-readable report with all
    violations — HTTP 200 regardless of ``ok`` so the caller inspects
    ``violations`` (a 404 means the worldview id does not exist).
    """
    from rivus.worldview_contract import validate_worldview_contract

    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    detail = _load_worldview_detail(wv_id, user_id=caller_user_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Worldview not found")
    return validate_worldview_contract(detail).to_dict()


class CriteriaRuleModel(BaseModel):
    field: str
    op: str
    value: float


class CriteriaSectionModel(BaseModel):
    rules: list[CriteriaRuleModel]


class AlphaCriteriaModel(BaseModel):
    # ADR-016: new single-tier format; legacy two-tier fields kept as Optional.
    accepted: Optional[CriteriaSectionModel] = None
    full_alpha: Optional[CriteriaSectionModel] = None
    alpha_pool: Optional[CriteriaSectionModel] = None


def _reclassify_worldview_membership_background(wv_id: str, user_id: str) -> None:
    try:
        _reclassify_worldview_membership(wv_id, user_id=user_id)
    except ValueError:
        logger.exception("Worldview criteria reclassification rejected for %s", wv_id)


@app.patch("/api/worldviews/{wv_id}/criteria")
async def patch_worldview_criteria(
    background_tasks: BackgroundTasks,
    wv_id: str = _WV_ID_PATH,
    criteria: AlphaCriteriaModel = Body(...),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Update alpha criteria for a worldview, persist, and reclassify membership."""
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    detail = _load_worldview_detail(wv_id, user_id=caller_user_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Worldview not found")

    criteria_dict = criteria.model_dump()
    # Validate rules in all recognised criteria sections (new single-tier +
    # legacy two-tier formats for backward compatibility).
    for section_key in ("accepted", "full_alpha", "alpha_pool"):
        for rule in (criteria_dict.get(section_key) or {}).get("rules") or []:
            if rule.get("op") not in VALID_CLASSIFY_OPS:
                raise HTTPException(
                    status_code=400,
                    detail=f"Unknown op '{rule.get('op')}'; valid: {sorted(VALID_CLASSIFY_OPS)}",
                )

    updated_detail = dict(detail)
    updated_detail["alpha_criteria"] = criteria_dict
    # Write through the DAO: persists to the per-user store and invalidates
    # both the WorldViewDAO TTL cache and the CachingBackend entry for wv_id.
    _get_worldview_dao(caller_user_id).put(wv_id, updated_detail)
    # Mirror to new per-item key so _load_worldview_detail() reads updated criteria.
    store = _get_user_store(caller_user_id)
    existing_merged = store.read(_wv_key(wv_id)) or {}
    store.write(_wv_key(wv_id), {**existing_merged, "alpha_criteria": criteria_dict})

    background_tasks.add_task(
        _reclassify_worldview_membership_background,
        wv_id,
        caller_user_id,
    )

    return {
        "criteria": criteria_dict,
        "diff": {"status": "scheduled", "worldview_id": wv_id, "changed": []},
        "reclassification": {"status": "scheduled", "worldview_id": wv_id},
    }


@app.post("/api/worldviews/{wv_id}/reclassify")
async def reclassify_worldview(
    wv_id: str = _WV_ID_PATH,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Re-run classify_alpha for all membership alphas and return diff."""
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    detail = _load_worldview_detail(wv_id, user_id=caller_user_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Worldview not found")

    try:
        diff = _reclassify_worldview_membership(wv_id, user_id=caller_user_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {"diff": diff}


class AlphaMetricsPayload(BaseModel):
    """Metrics produced by a research campaign for a single alpha.

    The pipeline posts this right after evaluation so classification happens
    inline — no separate reclassify pass needed.
    """

    metrics: dict[str, Any]
    source_campaign: Optional[str] = None
    # Merge additional top-level signal fields (name, strategy, etc.).
    extra: Optional[dict[str, Any]] = None


def _apply_alpha_metrics(
    wv_id: str,
    alpha_id: str,
    metrics: dict[str, Any],
    source_campaign: Optional[str] = None,
    extra: Optional[dict[str, Any]] = None,
    user_id: Optional[str] = None,
) -> dict[str, Any]:
    """Write metrics to a signal file and classify against worldview criteria.

    Shared write path used by both the FastAPI handler
    ``POST /api/worldviews/{wv_id}/alphas/{alpha_id}/metrics`` and the
    in-process ``_reanalyze_worker`` -- factoring this out avoids a self-loop
    HTTP call from the worker (and the auth-header dance that comes with it).

    ``user_id`` selects which per-user signal store hosts the signal file;
    defaults to the registered admin when not supplied by the caller.

    Raises ``HTTPException(404)`` when the worldview cannot be loaded so the
    HTTP handler can surface the original 404 unchanged.

    Returns ``{"alpha_id", "pool_status", "worldview_id"}``.
    """
    if not user_id:
        raise RuntimeError("user_id is required to update alpha metrics")
    detail = _load_worldview_detail(wv_id, user_id=user_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Worldview not found")

    criteria = detail.get("alpha_criteria") or DEFAULT_ALPHA_CRITERIA

    # Build/update signal via the DAO: preserve existing fields, overlay new metrics.
    # user_id retained for caller compat; signals are now worldview-scoped only.
    _ = user_id
    dao = _get_signal_dao()
    signal: dict[str, Any] = dao.get(wv_id, alpha_id) or {"id": alpha_id}
    # AC-5: clearing ``analysis_timed_out`` here (rather than relying on the
    # worker to clear it up-front) makes the invariant explicit -- ANY path
    # that writes fresh metrics resets the timeout badge, independent of who
    # called us or which cache happened to be primed first.
    signal.pop("analysis_timed_out", None)
    signal["worldview_id"] = wv_id
    signal["metrics"] = {**signal.get("metrics", {}), **metrics}
    # Also flatten metrics to top-level for backward-compat readers.
    for k, v in metrics.items():
        if k not in signal:
            signal[k] = v
    if source_campaign:
        signal["source_campaign"] = source_campaign
    if extra:
        for k, v in extra.items():
            if k not in ("id", "pool_status", "worldview_id", "metrics"):
                signal[k] = v

    classification_metrics = metrics_for_alpha_classification(metrics) if metrics else {}
    pool_status = (
        classify_alpha(classification_metrics, criteria) if classification_metrics else "evaluating"
    )
    signal["pool_status"] = pool_status
    dao.put(signal, worldview_id=wv_id)
    _rebuild_pool_cache(wv_id)

    return {"alpha_id": alpha_id, "pool_status": pool_status, "worldview_id": wv_id}


@app.post("/api/worldviews/{wv_id}/alphas/{alpha_id}/metrics")
async def submit_alpha_metrics(
    wv_id: str = _WV_ID_PATH,
    alpha_id: str = _ALPHA_ID_PATH,
    body: AlphaMetricsPayload = ...,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Write alpha metrics to its signal file and classify it immediately.

    This is the canonical pipeline endpoint: call it once per alpha as soon as
    IC/IR/residual_ic are available from a backtest.  The server classifies the
    alpha against the worldview's current criteria, persists pool_status to the
    signal file, and updates the pool cache — so the alpha pool view always
    reflects up-to-date classifications without a separate reclassify pass.

    Returns {alpha_id, pool_status, worldview_id}.
    """
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    return _apply_alpha_metrics(
        wv_id,
        alpha_id,
        body.metrics,
        source_campaign=body.source_campaign,
        extra=body.extra,
        user_id=caller_user_id,
    )


@app.get("/api/campaigns")
async def list_campaigns(
    worldview_id: Optional[str] = Query(None, alias="worldview_id", pattern=r"^[A-Za-z0-9_-]+$"),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return research campaigns index visible to the caller.

    When ``?worldview_id=`` is provided, reads campaigns from that specific
    worldview.  When omitted, returns all campaigns for the caller via the
    indexed ``research_campaigns`` table — no per-worldview fan-out.
    """
    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)

    if worldview_id is not None:
        allowed_wv_ids = set(_user_worldview_ids(caller_user_id))
        if worldview_id not in allowed_wv_ids:
            raise HTTPException(status_code=404, detail="Worldview not found")

    campaigns = await run_blocking(
        _load_research_campaigns_file,
        caller_user_id=caller_user_id,
        wv_id=worldview_id,
    )
    return {"campaigns": _filter_by_owner(campaigns, caller_user_id)}


@app.get("/api/campaigns/{rc_id}")
async def get_campaign_detail(
    rc_id: str = _RC_ID_PATH,
    worldview_id: Optional[str] = Query(None, alias="worldview_id", pattern=r"^[A-Za-z0-9_-]+$"),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return full campaign detail from
    ``users/{uid}/worldview-{wv_id}/campaign-{rc_id}.json``.

    When ``?worldview_id=`` is provided, looks in that specific worldview.
    When omitted, searches across **all** worldviews registered for the caller
    and returns the first match — a worldview does not need to be flagged
    ``active`` to be used.  Returns 404 only when the campaign is not found in
    any worldview (not when a worldview context is absent).
    """
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)

    if worldview_id is not None:
        allowed_wv_ids = set(_user_worldview_ids(caller_user_id))
        if worldview_id not in allowed_wv_ids:
            raise HTTPException(status_code=404, detail="Worldview not found")

    store = make_campaign_store(backend_factory=_get_user_store)
    detail = await run_blocking(store.get, caller_user_id, rc_id)
    if detail is not None:
        return detail

    raise HTTPException(status_code=404, detail="Campaign not found")


# ---------------------------------------------------------------------------
# Alpha backfill — /api/alphas/backfill-spec  +  /api/alphas/backfill
#
# Job logic lives in rivus.backfill.logic (import-safe: never pulls in
# rivus.server_utils / load_server_secrets()) so the AWS Batch backfill
# entrypoint (rivus/backfill/__main__.py) can run it without importing
# rivus.server. The names below are thin wrappers that build a
# BackfillWorkerDeps from server.py's own module globals AT CALL TIME (bare
# name lookups inside each function body), which is what keeps every existing
# ``monkeypatch.setattr(rivus.server, "_name", fake)`` test working unchanged.
# ---------------------------------------------------------------------------

# Defaults applied when a user backfill spec is absent from the per-user store.
# Override via env vars so deployments do not require code changes as time passes
# (e.g. RIVUS_BACKFILL_OOS_END=2026-12-31). Owned by rivus.backfill.logic.
_BACKFILL_SPEC_DEFAULT: dict = _backfill_logic._BACKFILL_SPEC_DEFAULT

# Required keys that must all be present in a parsed metrics dict before we
# write it back to alpha_pools.json. Guards against partial parses (e.g.
# subprocess killed mid-output): without this, ``if metrics:`` would accept a
# dict containing only ``sharpe`` and overwrite a previously good record.
# Owned by rivus.backfill.logic.
_REQUIRED_BACKFILL_METRICS: frozenset[str] = _backfill_logic._REQUIRED_BACKFILL_METRICS

# Maximum seconds of stdout silence before we consider an alpha-eval subprocess
# hung and kill it. NOT a wall-clock budget for the whole backtest -- only
# the gap between consecutive output lines is measured.  Tests monkeypatch
# this to a small value for speed; production default per spec is 120s.
# Owned by rivus.backfill.logic; this is an independent binding (a plain
# `from ... import NAME`-style assignment), so `monkeypatch.setattr(srv,
# "ALPHA_EVAL_SUBPROCESS_TIMEOUT_SECS", ...)` only ever touches this copy.
ALPHA_EVAL_SUBPROCESS_TIMEOUT_SECS: float = _backfill_logic.ALPHA_EVAL_SUBPROCESS_TIMEOUT_SECS

# Same dict object as rivus.backfill.logic._backfill_jobs (AC-3): a plain
# binding, not a copy, so both modules' reads/writes mutate the shared state.
_backfill_jobs: dict = _backfill_logic._backfill_jobs

_flow_cli_subprocess_env = _backfill_logic._flow_cli_subprocess_env
_parse_backtest_metrics = _backfill_logic._parse_backtest_metrics


def _load_backfill_spec(user_id: Optional[str] = None) -> dict:
    return _backfill_logic._load_backfill_spec(
        user_id,
        get_user_store=_get_user_store,
        default_spec=_BACKFILL_SPEC_DEFAULT,
        store_key=_BACKFILL_SPEC_STORE_KEY,
    )


def _count_backfill_entries(tier: str) -> list:
    return _backfill_logic._count_backfill_entries(
        tier, load_alpha_pool=_load_alpha_pool, repo_root=_REPO_ROOT_PATH
    )


def _backfill_persist(job_id: str, updates: dict) -> None:
    _backfill_logic._backfill_persist(job_id, updates, job_store_factory=_get_job_store)
    job = _backfill_jobs.get(job_id)
    if isinstance(
        job, dict
    ):  # typed-product-ignore: backfill jobs are restored persisted metadata rows
        _release_resource_job_if_terminal({**job, **updates})


def _run_subprocess_with_stdout_timeout(
    cmd: list[str],
    env: dict[str, str],
    cwd: str,
    job: dict[str, Any],
    label: str,
) -> tuple[list[str], bool, int]:
    return _backfill_logic._run_subprocess_with_stdout_timeout(
        cmd, env, cwd, job, label, timeout_secs=ALPHA_EVAL_SUBPROCESS_TIMEOUT_SECS
    )


def _backfill_worker(job_id: str, tier: str, spec: dict) -> None:
    deps = _backfill_logic.BackfillWorkerDeps(
        count_entries=_count_backfill_entries,
        persist=_backfill_persist,
        parse_metrics=_parse_backtest_metrics,
        run_subprocess=_run_subprocess_with_stdout_timeout,
        find_signal_worldview_id=_find_signal_worldview_id,
        get_signal_dao=_get_signal_dao,
        invalidate_cache=_invalidate_cache,
        invalidate_cache_prefix=_invalidate_cache_prefix,
        ml_python=_ML_PYTHON,
        repo_root=_REPO_ROOT_PATH,
    )
    _backfill_logic._backfill_worker(job_id, tier, spec, _backfill_jobs, deps)


@app.get("/api/alphas/backfill-spec")
async def get_backfill_spec(
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    return _load_backfill_spec(caller_user_id)


class BackfillSpecModel(BaseModel):
    is_start: str
    is_end: str
    oos_start: str
    oos_end: str
    capital: int = 100000
    fees_bps: int = 10


@app.put("/api/alphas/backfill-spec")
async def save_backfill_spec(
    spec: BackfillSpecModel,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    data = spec.dict()
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    _get_user_store(caller_user_id).write(_BACKFILL_SPEC_STORE_KEY, data)
    return data


class BackfillRequest(BaseModel):
    tier: str = "all"


@app.post("/api/alphas/backfill")
async def launch_backfill(
    req: BackfillRequest,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    if req.tier not in ("accepted", "promising", "all"):
        raise HTTPException(
            status_code=422, detail="tier must be 'accepted', 'promising', or 'all'"
        )

    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    entries = _count_backfill_entries(req.tier)
    count = len(entries)

    job_id = uuid.uuid4().hex[:8]
    reservation = _reserve_resource_job(
        caller_user_id,
        JobKind.BACKFILL,
        operation_id=f"backfill:{job_id}",
    )
    _backfill_started_at = datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ"
    )
    _backfill_jobs[job_id] = {
        "job_id": job_id,
        # Discriminator for ``RivusJobStore.restore_into_memory`` — keeps
        # backfill jobs out of the ML jobs list on server restart.
        "job_type": "backfill",
        "tier": req.tier,
        "status": "running",
        "total": count,
        "completed": 0,
        "failed": 0,
        "logs": [],
        # Alpha ids whose IC-eval subprocess timed out (no stdout for the
        # ALPHA_EVAL_SUBPROCESS_TIMEOUT_SECS window).  Surfaced on the GET
        # endpoint so the UI can flag re-trigger candidates.
        "timed_out_entries": [],
        "created_at": _backfill_started_at,
        "started_at": _backfill_started_at,
        "finished_at": None,
        "user_id": caller_user_id,
        **_resource_job_reservation_fields(reservation),
    }

    # Persist initial state to the backfill namespace so a server restart still
    # surfaces the backfill job with its tier / progress counters intact.
    try:
        meta_for_disk = {k: v for k, v in _backfill_jobs[job_id].items() if k != "logs"}
        _get_job_store().create_backfill_job(job_id, meta_for_disk)
    except Exception as exc:  # noqa: BLE001 — persistence is best-effort
        logger.warning("backfill job_store.create_backfill_job failed for %s: %s", job_id, exc)

    try:
        _dispatch_to_worker(_get_compute_worker_url(), job_id, "backfill")
    except (HTTPException, RuntimeError, OSError) as exc:
        _release_resource_job_from_meta(_resource_job_reservation_fields(reservation))
        _backfill_jobs.pop(job_id, None)
        raise exc
    return {"job_id": job_id, "count": count}


# ---------------------------------------------------------------------------
# Vendor tick/depth ingest — /api/data/vendor-tick-ingest
# ---------------------------------------------------------------------------


class VendorTickIngestRequest(BaseModel):
    """On-demand raw vendor tick/depth archive pull: one symbol x one UTC-day window.

    Enum fields are typed as the execution module's StrEnums so FastAPI rejects
    an unknown vendor/data_kind with a 422 at the boundary, before any job-store
    write. ``dataset`` defaults to the vendor's standard US-equity dataset —
    the same default the developer CLI path uses.
    """

    vendor: TickVendor
    data_kind: TickDataKind
    symbol: str = Field(min_length=1)
    start: datetime.date
    end: datetime.date
    dataset: str = Field(default="DBEQ.BASIC", min_length=1)


@app.post("/api/data/vendor-tick-ingest")
async def launch_vendor_tick_ingest(
    req: VendorTickIngestRequest,
    caller_user_id: str = Depends(_caller_user_id_dep),
):
    """Queue a ``vendor_tick_ingest`` Batch job and return its job_id.

    Parameters are persisted to the job store under the job_id; the dispatch
    body carries only ``{job_id, type}`` (the ml_train shape), and the worker
    reads the typed request back by id. No credential material is accepted or
    persisted here — the Batch container resolves the vendor key from Secrets
    Manager itself.
    """
    if req.end < req.start:
        raise HTTPException(
            status_code=422,
            detail=f"end ({req.end.isoformat()}) is before start ({req.start.isoformat()})",
        )
    job_id = f"vendor-tick-ingest-{uuid.uuid4().hex[:8]}"
    _get_job_store().create_backfill_job(
        job_id,
        {
            "job_id": job_id,
            "job_type": "vendor_tick_ingest",
            "vendor": req.vendor.value,
            "data_kind": req.data_kind.value,
            "symbol": req.symbol,
            "dataset": req.dataset,
            "start": req.start.isoformat(),
            "end": req.end.isoformat(),
            "user_id": caller_user_id,
            "status": "queued",
        },
    )
    _dispatch_to_worker(_get_compute_worker_url(), job_id, "vendor_tick_ingest")
    return {"job_id": job_id}


# ---------------------------------------------------------------------------
# Alpha re-analyze — /api/alphas/reanalyze (AC-5/-7)
# ---------------------------------------------------------------------------


def _build_research_config_index() -> dict[str, Path]:
    """Return ``{strategy_name: Path}`` for every research config in the store.

    Built once per reanalyze job so the worker can resolve N alpha ids in
    constant time per id. Research configs live in DynamoDB under the
    ``research-configs/`` prefix; each one is materialized to a temp file so
    the ``flow_framework.v3 --config`` subprocess can read it (the CLI takes a
    filesystem path). Configs that lack a ``strategy_name`` are skipped; the
    first match wins on collision (multiple configs naming the same strategy
    already constitutes user error).
    """
    idx: dict[str, Path] = {}
    rows = _store.query_prefix(_RESEARCH_CONFIG_KEY_PREFIX)
    if not rows:
        return idx
    tmp_dir = Path(tempfile.mkdtemp(prefix="research_cfg_index_"))
    for row in rows:
        raw = row.get("content")
        if isinstance(raw, str):
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
        elif isinstance(raw, dict):
            data = raw
        else:
            continue
        if not isinstance(data, dict):
            continue
        name = data.get("strategy_name")
        if not isinstance(name, str) or name in idx:
            continue
        stem = (row.get("key") or "").rsplit("/", 1)[-1] or name
        cfg_path = tmp_dir / f"{stem}.json"
        cfg_path.write_text(json.dumps(data))
        idx[name] = cfg_path
    return idx


def _reanalyze_worker(job_id: str, alpha_ids: list[str], worldview_id: str) -> None:
    """Background worker that re-runs IC analysis for stuck EVALUATING alphas.

    For each alpha:
      1. Reads the signal file (skip if missing).
      2. Clears ``analysis_timed_out`` so the UI badge disappears immediately.
      3. Looks up its strategy name in the research-config index (skip with
         ``no_config`` if absent).
      4. Spawns the v3 backtest subprocess via the timeout-aware helper.
         If it times out, re-sets ``analysis_timed_out=True`` and continues.
      5. Parses any Sharpe / return / max-DD metrics from stdout and applies
         them via the shared ``_apply_alpha_metrics`` helper so the pool
         cache + signal classification update inline.
    """
    job = _backfill_jobs.get(job_id)
    if job is None:
        return
    job.setdefault("timed_out_entries", [])
    job.setdefault("no_config", [])

    cfg_index = _build_research_config_index()
    tmp_dirs = {Path(p).parent for p in cfg_index.values()}

    dao = _get_signal_dao()

    for alpha_id in alpha_ids:
        job["logs"].append(f"--- Re-analyzing {alpha_id} ---")
        # AC-6: ``dao.get`` is a single GetItem; ``isinstance`` below already
        # handles the "no signal in DAO" case (returns None).
        signal = dao.get(worldview_id, alpha_id)
        if not isinstance(signal, dict):
            job["logs"].append(f"  [signal missing] {alpha_id}")
            job["failed"] += 1
            continue

        # AC-5: clear the timeout flag up-front so the warning icon goes away
        # while the re-analysis is in flight.  If the subprocess hangs again
        # we will re-set it below.
        if signal.get("analysis_timed_out"):
            signal["analysis_timed_out"] = False
            try:
                dao.update_fields(worldview_id, alpha_id, analysis_timed_out=False)
            except Exception as exc:  # noqa: BLE001
                job["logs"].append(f"  [signal write error] {exc}")

        strategy_name = signal.get("strategy") or signal.get("strategy_name")
        if not strategy_name or strategy_name not in cfg_index:
            if alpha_id not in job["no_config"]:
                job["no_config"].append(alpha_id)
            job["logs"].append(f"  [no_config] {alpha_id} strategy={strategy_name!r}")
            job["failed"] += 1
            continue

        cfg_path = cfg_index[strategy_name]
        # Use the same IS window backfill uses so re-runs are reproducible.
        spec = _load_backfill_spec(job.get("user_id"))
        try:
            # Inherit TRADING_BOT_ROOT from the pod environment (EFS mount in
            # cloud, auto-detected repo/data locally). Overriding it here
            # would defeat the shared EFS bar cache.
            env = _flow_cli_subprocess_env(dict(os.environ))
            cmd = [
                _ML_PYTHON,
                "-m",
                "flow_framework.v3",
                "--config",
                str(cfg_path),
                "--backtest-start",
                spec["is_start"],
                "--backtest-end",
                spec["is_end"],
            ]
            run_logs, timed_out, returncode = _run_subprocess_with_stdout_timeout(
                cmd, env, str(_REPO_ROOT_PATH), job, f"reanalyze:{alpha_id}"
            )
        except Exception as exc:  # noqa: BLE001 -- never let the worker die
            job["logs"].append(f"  [reanalyze error] {alpha_id}: {exc}")
            job["failed"] += 1
            continue

        if timed_out:
            if alpha_id not in job["timed_out_entries"]:
                job["timed_out_entries"].append(alpha_id)
            try:
                dao.update_fields(worldview_id, alpha_id, analysis_timed_out=True)
            except Exception as exc:  # noqa: BLE001
                job["logs"].append(f"  [signal write error] {exc}")
            job["failed"] += 1
            continue

        # Subprocess exited normally.  Best-effort: parse what we can from
        # stdout and feed it through the shared classification path.  If the
        # output shape doesn't contain Sharpe/Return/MaxDD we just log it --
        # the alpha will remain in whatever state the subprocess wrote
        # directly (some pipelines post their own metrics).
        parsed = _parse_backtest_metrics(run_logs)
        if parsed:
            try:
                _apply_alpha_metrics(
                    worldview_id,
                    alpha_id,
                    parsed,
                    source_campaign="reanalyze",
                    user_id=job.get("user_id") or None,
                )
            except HTTPException as exc:
                job["logs"].append(f"  [apply metrics 4xx] {alpha_id}: {exc.detail}")
                job["failed"] += 1
                continue
            except Exception as exc:  # noqa: BLE001
                job["logs"].append(f"  [apply metrics error] {alpha_id}: {exc}")
                job["failed"] += 1
                continue
        else:
            job["logs"].append(f"  [no metrics parsed] {alpha_id} -- subprocess exit={returncode}")

        if returncode != 0:
            job["logs"].append(f"  [{alpha_id}] [exit code {returncode}]")
            job["failed"] += 1
        else:
            job["completed"] += 1
        _backfill_persist(
            job_id,
            {
                "completed": job["completed"],
                "failed": job["failed"],
                "timed_out_entries": list(job["timed_out_entries"]),
                "no_config": list(job["no_config"]),
            },
        )

    job["status"] = "completed"
    job["finished_at"] = datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ"
    )
    job["logs"].append(f"Re-analyze complete: {job['completed']} done, {job['failed']} failed.")
    _backfill_persist(
        job_id,
        {
            "status": job["status"],
            "finished_at": job["finished_at"],
            "completed": job["completed"],
            "failed": job["failed"],
            "timed_out_entries": list(job["timed_out_entries"]),
            "no_config": list(job["no_config"]),
        },
    )
    for tmp_dir in tmp_dirs:
        shutil.rmtree(tmp_dir, ignore_errors=True)


class ReanalyzeRequest(BaseModel):
    alpha_ids: list[str] = Field(..., min_length=1)
    worldview_id: str = Field(..., min_length=1, pattern=_WV_ID_PATTERN)


@app.post("/api/alphas/reanalyze")
async def launch_reanalyze(
    req: ReanalyzeRequest,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Spawn a background job that re-runs IC analysis for each alpha id.

    Body: ``{"alpha_ids": ["FA-1", ...], "worldview_id": "crypto-17-1d"}``.
    Returns ``{job_id, queued, no_config}``.  ``no_config`` lists alphas whose
    strategy name was not found in the research-config store -- these are skipped
    entirely (not even enqueued) so the count reported in ``queued`` reflects
    only the alphas the worker will actually re-run.
    """
    # AC-10: the research-config index used to be built here AND inside the
    # worker -- the endpoint call blocked the FastAPI event loop while the
    # worker re-did the work in a thread.  We now defer pre-flight filtering
    # entirely to the worker (which reports ``no_config`` via job state); the
    # endpoint simply enqueues every submitted id and returns immediately.
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)

    queued_ids = list(req.alpha_ids)
    job_id = uuid.uuid4().hex[:8]
    _reanalyze_started_at = datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ"
    )
    _backfill_jobs[job_id] = {
        "job_id": job_id,
        "job_type": "reanalyze",
        "status": "running",
        "total": len(queued_ids),
        "completed": 0,
        "failed": 0,
        "logs": [],
        "timed_out_entries": [],
        "no_config": [],
        "worldview_id": req.worldview_id,
        "created_at": _reanalyze_started_at,
        "started_at": _reanalyze_started_at,
        "finished_at": None,
        "user_id": caller_user_id,
    }
    # reanalyze jobs share the backfill namespace but keep job_type="reanalyze"
    # in their meta so the /api/jobs view classifies them correctly.
    try:
        meta_for_disk = {k: v for k, v in _backfill_jobs[job_id].items() if k != "logs"}
        _get_job_store().create_backfill_job(job_id, meta_for_disk)
    except Exception as exc:  # noqa: BLE001 -- persistence is best-effort
        logger.warning("reanalyze job_store.create_backfill_job failed for %s: %s", job_id, exc)

    if queued_ids:
        t = threading.Thread(
            target=_reanalyze_worker,
            args=(job_id, queued_ids, req.worldview_id),
            daemon=True,
        )
        t.start()
    else:
        # Nothing to do -- mark the job done so polling clients see ``completed``.
        _backfill_jobs[job_id]["status"] = "completed"
        _backfill_jobs[job_id]["finished_at"] = datetime.datetime.now(
            datetime.timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    return {
        "job_id": job_id,
        "queued": len(queued_ids),
    }


@app.get("/api/alphas/backfill/{job_id}")
async def get_backfill_job(
    job_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    job = _backfill_jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Backfill job not found")
    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if not _ownership_check_read(caller_user_id, job.get("user_id")):
        raise HTTPException(status_code=403, detail="Caller cannot read this backfill job")
    logs = job.get("logs", [])
    return {
        "job_id": job["job_id"],
        "tier": job.get("tier"),
        "status": job["status"],
        "total": job.get("total", 0),
        "completed": job.get("completed", 0),
        "failed": job.get("failed", 0),
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "logs": logs[-20:],
        # AC-3: alpha ids whose IC-eval subprocess timed out so the UI can
        # surface the re-analyze affordance without re-scanning signals.
        "timed_out_entries": job.get("timed_out_entries", []),
    }


# ---------------------------------------------------------------------------
# Alpha time-series endpoint — /api/alphas/{slug}/timeseries
# ---------------------------------------------------------------------------


_ALPHA_SLUG_CACHE: dict[str, tuple[float, "Optional[dict]"]] = {}
_ALPHA_WORLDVIEW_IDENTITY_CACHE: dict[str, tuple[float, "Optional[dict]"]] = {}
_ALPHA_SLUG_CACHE_TTL: float = (
    120.0  # 2 minutes — covers not-found results for RC-* campaign alphas
)


def _find_alpha_by_slug(slug: str, *, user_id: Optional[str] = None) -> Optional[dict]:
    """Look up an alpha entry by name or id matching ``slug``.

    Two-tier lookup:
    1. Fast path: the alpha pool (promoted signals + legacy entries).
    2. DAO fallback: ``_find_signal_entry_by_slug`` searches every known
       worldview so worldview-only alphas (not yet promoted) and admin-store
       alphas are reachable. ``user_id`` is retained for caller compatibility
       but signals are now worldview-scoped only (no per-user partition).

    Results (including None for not-found) are cached for ``_ALPHA_SLUG_CACHE_TTL``
    seconds to avoid repeated 12-second DAO fan-outs for campaign alphas not in
    the pool (e.g. RC-* loop alphas).
    """
    import time as _time

    _now = _time.time()
    if slug in _ALPHA_SLUG_CACHE:
        _exp, _entry = _ALPHA_SLUG_CACHE[slug]
        if _now < _exp:
            return _entry
    pool_data = _load_alpha_pool()
    if pool_data:
        for entry in pool_data.get("alpha_pool") or []:
            if not isinstance(entry, dict):
                continue
            if entry.get("name") == slug or entry.get("id") == slug:
                _ALPHA_SLUG_CACHE[slug] = (_now + _ALPHA_SLUG_CACHE_TTL, entry)
                return entry
    # DAO fallback: covers worldview-scoped signals not yet in the pool.
    result = _find_signal_entry_by_slug(slug, user_id=user_id or None)
    _ALPHA_SLUG_CACHE[slug] = (_now + _ALPHA_SLUG_CACHE_TTL, result)
    return result


def _find_alpha_identity_in_worldview(slug: str, worldview_id: str) -> Optional[dict]:
    """Resolve ``slug`` within one worldview without loading the alpha pool.

    Fast path treats ``slug`` as the canonical alpha id. If that misses, query
    only the requested worldview and match the signal ``name`` field. Results
    include misses so repeated chart opens for missing alphas do not repeat DAO
    work.
    """
    import time as _time

    _now = _time.time()
    cache_key = f"{worldview_id}|{slug}"
    if cache_key in _ALPHA_WORLDVIEW_IDENTITY_CACHE:
        _exp, _entry = _ALPHA_WORLDVIEW_IDENTITY_CACHE[cache_key]
        if _now < _exp:
            return _entry

    result = _load_alpha_signal_meta(slug, worldview_id)
    if result is None:
        dao = _get_signal_dao()
        for sig in dao.query_by_worldview(worldview_id):
            if isinstance(sig, dict) and sig.get("name") == slug:
                result = sig
                break

    if result is not None:
        alpha_id = result.get("alpha_id") or result.get("id") or slug
        result = {**result, "alpha_id": alpha_id, "id": result.get("id") or alpha_id}
        result["worldview_id"] = result.get("worldview_id") or worldview_id

    _ALPHA_WORLDVIEW_IDENTITY_CACHE[cache_key] = (
        _now + _ALPHA_SLUG_CACHE_TTL,
        result,
    )
    return result


@app.get("/api/alphas/{slug}/timeseries")
async def get_alpha_timeseries(
    slug: str = ApiPath(..., pattern=r"^[A-Za-z0-9_\-]+$"),
    stride: int = Query(168, ge=1, le=168),
    worldview_id: Optional[str] = Query(None, pattern=_WV_ID_PATTERN),
    user_id: Optional[str] = Depends(
        lambda x_session_id=Header(None, alias="X-Session-Id"), x_rivus_token=Header(
            None, alias="X-Rivus-Token"
        ): (_resolve_caller_user_id(x_session_id, x_rivus_token))
    ),
):
    """Return pre-computed time-series diagnostics for an alpha signal.

    The endpoint is a thin read of a per-alpha Parquet produced by
    ``scripts/backgen_alpha_metrics.py --phase3``. Optional auth — anonymous
    callers see legacy-pool alphas; authenticated callers also see their own
    worldview-signal alphas and the admin-store fallback. Successful results
    are cached for ``TIMESERIES_CACHE_TTL`` seconds; 404s are NOT cached.

    ``stride`` controls the row-sampling stride applied by ``to_wire``
    when emitting the line-series columns: 1 = hourly, 24 = daily,
    168 = weekly (default). Different strides cache independently.

    Cache key includes ``user_id`` to prevent cross-user cache poisoning for
    worldview-only alphas.
    """
    from flow_framework.v3.analysis.alpha_timeseries import to_wire
    from flow_framework.v3.analysis.alpha_timeseries_store import AlphaTimeseriesStore
    from flow_framework.v3.paths import get_storage_backend

    def _build() -> dict:
        entry = (
            _find_alpha_identity_in_worldview(slug, worldview_id)
            if worldview_id is not None
            else _find_alpha_by_slug(slug, user_id=user_id)
        )
        if entry is None:
            raise HTTPException(
                status_code=404,
                detail={"error": "alpha_not_found", "slug": slug},
            )

        t0 = time.perf_counter()
        ts_store = AlphaTimeseriesStore(get_storage_backend())
        alpha_id = entry.get("alpha_id") or entry.get("id") or slug
        resolved_worldview_id = entry.get("worldview_id")
        if not alpha_id or not resolved_worldview_id:
            raise HTTPException(
                status_code=404,
                detail={
                    "error": "alpha_identity_missing",
                    "slug": slug,
                    "hint": "alpha must have worldview_id + alpha_id",
                },
            )
        identity_key = f"{resolved_worldview_id}/{alpha_id}"
        df = ts_store.load(str(alpha_id), worldview_id=str(resolved_worldview_id))
        logger.info(
            "timeseries_load",
            extra={
                "slug": slug,
                "alpha_identity": identity_key,
                "hit": df is not None,
                "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
            },
        )
        if df is None:
            raise HTTPException(
                status_code=404,
                detail={
                    "error": "timeseries_not_found",
                    "slug": slug,
                    "identity": identity_key,
                    "hint": ("recompute alpha timeseries for worldview_id + alpha_id"),
                },
            )
        return to_wire(df, stride=stride)

    # Cache key includes user_id to prevent cross-user poisoning.
    # Use '|' as separator — slugs are alphanumeric+_+- only (enforced by Path pattern),
    # so '|' cannot appear in slug and avoids collision between e.g. "a:b" and "a" + "b".
    cache_key = f"timeseries|{slug}|{worldview_id or '_any'}|{stride}|{user_id or '_anon'}"
    # Run the I/O off the event loop so concurrent requests don't block.
    return await asyncio.to_thread(_cached, cache_key, TIMESERIES_CACHE_TTL, _build)


# ---------------------------------------------------------------------------
# Alpha Correlation vs Pool — /api/alphas/{alpha_id}/correlations
# ---------------------------------------------------------------------------

_DEFAULT_CORRELATIONS_LIMIT = 20
_REDUNDANCY_THRESHOLD = 0.3  # |corr| > this is flagged as redundant (advisory,
# not the enforced max_pool_correlation gate -- see ADR-167 AC-9)


def get_storage_backend_for_correlations():
    """Return the configured storage backend for signal score reads.

    Isolated into a named function so tests can monkeypatch it cleanly
    without touching the broader ``get_storage_backend`` symbol.
    """
    from flow_framework.v3.paths import get_storage_backend

    return get_storage_backend()


@app.get("/api/alphas/{alpha_id}/correlations")
async def get_alpha_correlations(
    alpha_id: str = ApiPath(..., pattern=_ALPHA_ID_PATTERN),
    worldview_id: str = Query(..., pattern=_WV_ID_PATTERN),
    limit: int = Query(_DEFAULT_CORRELATIONS_LIMIT, ge=1, le=200),
    x_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return Spearman correlation of ``alpha_id`` against accepted pool alphas.

    Reads pairwise correlation against EVERY accepted pool alpha that has
    signal data for the same worldview from the durable
    :class:`SignalPairCorrelationStore` (ADR-167 AC-8), then returns the top
    ``limit`` by |corr|.  The ``limit`` is a result cap, NOT an I/O bound: all
    correlations are resolved first so the ranking is exact, then trimmed.
    Pool members without signal data (or whose correlation is undefined —
    e.g. constant signal) are skipped and counted in ``skip_count``.  This
    endpoint and the ``pool_membership`` gate share the same pair-correlation
    store, so a pair computed once (by either path) is never recomputed by
    the other.

    Response shape::

        {
          "correlations": [
            {"alpha_id": str, "name": str, "family": str, "correlation": float},
            ...
          ],
          "skip_count": int
        }

    Sorted by |correlation| descending.  Computation runs in a thread to avoid
    blocking the event loop on any first-read Parquet I/O.  Cached pair values
    are prefetched for the worldview in one bulk read (ADR-205), so an
    already-computed pair really is an in-memory dict lookup -- before that,
    every "hit" still cost one storage GET, so this endpoint's round trips
    grew with the accepted-set size exactly as the pool listing's did.

    404 when the target alpha has no signal data; include an actionable message.
    """
    caller_user_id = _require_caller_user_id(x_session_id, x_rivus_token)

    # Tenant isolation: the caller may only request correlations for a worldview
    # they own. Mirrors the /api/campaigns membership gate.
    allowed_wv_ids = set(_user_worldview_ids(caller_user_id))
    if worldview_id not in allowed_wv_ids:
        raise HTTPException(status_code=404, detail="Worldview not found")

    return await asyncio.to_thread(_resolve_alpha_correlations, worldview_id, alpha_id, limit)


def _resolve_alpha_correlations(worldview_id: str, alpha_id: str, limit: int) -> dict:
    """Resolve one alpha's correlations against the accepted pool (blocking).

    Module-level rather than a closure so the round-trip bound ADR-205
    establishes is directly assertable in a test, without going through the
    auth/tenant layer the endpoint owns.
    """
    from flow_framework.v3.analysis.signal_pair_correlation_store import (
        MissingSignalError as _PairMissingSignalError,
    )
    from flow_framework.v3.analysis.signal_pair_correlation_store import (
        SignalPairCorrelationStore,
    )
    from flow_framework.v3.analysis.signal_store import load_signal_score_frame
    from flow_framework.v3.features.alpha_identity import alpha_storage_id as _aid

    t0 = time.perf_counter()
    backend = get_storage_backend_for_correlations()
    store = SignalPairCorrelationStore(backend=backend)
    # H2: memoize frame loads across the whole request -- the target
    # alpha's own frame would otherwise be re-read once per pool member.
    frame_cache: dict = {}

    def _load_frame(stem: str):
        if stem not in frame_cache:
            frame_cache[stem] = load_signal_score_frame(stem, backend=backend)
        return frame_cache[stem]

    # C1: the store's cache key is content-addressed on whatever id it is
    # given -- it must be the worldview-scoped stem, not the bare alpha
    # id, or two worldviews sharing an alpha id (agent-generated slugs
    # collide across worldviews) would silently share one cached corr.
    target_stem = _aid(worldview_id, alpha_id)

    # ADR-205: prefetch only the pairs involving THIS alpha -- N-1 values,
    # not the worldview's C(N,2). This endpoint returns one row per pool
    # member, so O(N) round trips is inherent to it; what must not happen is
    # a worldview-wide prefetch, which would make a single-alpha drill-down
    # pay the whole pool's correlation cost. A prefetched hit is zero-I/O;
    # list_cached_keys() only made the existence check free.
    known_values = store.load_cached_values(worldview_id, only_involving=target_stem)

    # --- Confirm the target alpha has signal data ---
    target_df = _load_frame(target_stem)
    if target_df is None:
        raise HTTPException(
            status_code=404,
            detail=(
                f"Signal scores not found for alpha {alpha_id!r} in worldview "
                f"{worldview_id!r}. Run a backtest or alpha-mining campaign to "
                "produce the signal series before requesting correlations."
            ),
        )

    # --- Enumerate accepted pool alphas for this worldview ---
    dao = _get_signal_dao()
    pool_entries = [
        e
        for e in dao.query_by_worldview(worldview_id)
        if (e.get("pool_status") or "").lower() == "accepted"
    ]

    rows: list[dict] = []
    skip_count = 0

    for entry in pool_entries:
        entry_id = (entry.get("id") or entry.get("alpha_id") or "").strip()
        if not entry_id or entry_id == alpha_id:
            # Skip self-correlation
            continue

        # This is a UI-facing best-effort view, not the admission gate: a
        # pool member with no signal data (or an undetermined pairwise
        # correlation) is a skip here, not a hard failure -- only the
        # pool_membership greedy over *accepted* alphas treats a missing
        # signal as a data-integrity bug (AC-7).
        try:
            corr = store.get_or_compute(
                target_stem,
                _aid(worldview_id, entry_id),
                _load_frame,
                known_values=known_values,
            )
        except _PairMissingSignalError:
            skip_count += 1
            continue
        if corr is None:
            skip_count += 1
            continue
        rows.append(
            {
                "alpha_id": entry_id,
                "name": entry.get("name") or entry_id,
                "family": entry.get("family") or entry.get("strategy") or "",
                "correlation": round(float(corr), 6),
            }
        )

    # Sort by |correlation| descending, then trim to the requested cap.
    # All correlations are computed above; ``limit`` only bounds the result
    # set, so the top-N ranking is exact.
    rows.sort(key=lambda r: abs(r["correlation"]), reverse=True)
    computed = len(rows)
    rows = rows[:limit]

    logger.info(
        "alpha_correlations",
        extra={
            "alpha_id": alpha_id,
            "worldview_id": worldview_id,
            "pool_size": len(pool_entries),
            "computed": computed,
            "skip_count": skip_count,
            "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
        },
    )

    return {"correlations": rows, "skip_count": skip_count}


# NOTE: This endpoint MUST be defined after all static /api/alphas/... routes
# (acceptance-criteria, backfill-spec, backfill, {slug}/timeseries,
# {alpha_id}/correlations) to avoid the catch-all {alpha_id} pattern
# intercepting those paths.
@app.get("/api/alphas/{alpha_id}")
async def get_alpha_detail(alpha_id: str = _ALPHA_ID_PATH):
    """Return per-alpha signal metadata.

    Signals are keyed by worldview in the signals DAO; this endpoint locates
    the owning worldview via ``_find_signal_worldview_id`` (a DAO fan-out over
    every known worldview) and returns the first match.
    """
    wv_id = _find_signal_worldview_id(alpha_id)
    if wv_id is None:
        raise HTTPException(status_code=404, detail=f"Alpha {alpha_id!r} not found")
    meta = _load_alpha_signal_meta(alpha_id, wv_id=wv_id)
    if meta is None:
        raise HTTPException(status_code=404, detail=f"Alpha {alpha_id!r} not found")
    return meta


# ---------------------------------------------------------------------------
# Fund overview alias — /api/fund
# ---------------------------------------------------------------------------


def _compute_aum_snapshot(caller_user_id: str) -> Optional[dict]:
    """Aggregate the CALLER'S OWN paper-engine portfolios into an AUM block.

    Strictly owner-scoped via ``engines_owned_by`` (ADR-161): "fund AUM"
    previously meant every tenant's equity summed together, served to any
    caller with no authentication at all. Returns ``None`` when the caller owns
    no engines, which is the same empty-state the platform-wide
    "registry is empty" guard used to produce.
    """
    owned = engine_registry.engines_owned_by(caller_user_id)
    if not owned:
        return None
    total_equity = Decimal("0")
    initial_capital = Decimal("0")
    for _engine_id, engine in owned:
        portfolio = engine.get("portfolio")
        if portfolio is None:
            continue
        equity = Decimal(str(portfolio.get("equity", 0)))
        initial = Decimal(str(portfolio.get("initial_capital", equity)))
        total_equity += equity
        initial_capital += initial
    return {
        "total_equity": float(round(total_equity, 2)),
        "initial_capital": float(round(initial_capital, 2)),
        "daily_pnl": float(round(total_equity - initial_capital, 2)),
    }


@app.get("/api/fund")
async def api_fund_overview(user_id: str = Depends(_caller_user_id_dep)):
    """Alias of /fund enriched with the CALLER'S OWN live AUM snapshot."""
    base = await fund_overview()
    return {**base, "aum": _compute_aum_snapshot(user_id)}


# ---------------------------------------------------------------------------
# Live P&L alias — /api/live-pnl
# ---------------------------------------------------------------------------


@app.get("/api/live-pnl")
async def get_global_live_pnl(user_id: str = Depends(_caller_user_id_dep)):
    """Alias of /api/portfolio/pnl, scoped to the caller's own engines.

    No ``stream_url``: the ``/ws/pnl`` websocket it advertised was deleted in
    ADR-161 (it accepted connections before authenticating).
    """
    return _get_pnl_snapshot(user_id)


# ---------------------------------------------------------------------------
# Macro events envelope — /api/macro
# ---------------------------------------------------------------------------


@app.get("/api/macro")
async def api_list_macro_events(
    days: int = Query(90, ge=1, le=365),
    past: int = Query(7, ge=0, le=30),
):
    events = _get_macro_events(upcoming_days=days, include_past_days=past)
    upcoming_count = sum(1 for e in events if not e["passed"])
    return {"events": events, "count": len(events), "upcoming_count": upcoming_count}


# ---------------------------------------------------------------------------
# Model-wide Explainability — /api/explainability
# ---------------------------------------------------------------------------

_EXPLAINABILITY_TOP_N = 10


def _rank_top_features(metadata: dict):
    """Rank features by mean_abs_shap (preferred) or LightGBM feature_importance."""
    feature_names = metadata.get("feature_names") or []
    mean_abs_shap = metadata.get("mean_abs_shap")
    if isinstance(mean_abs_shap, dict) and mean_abs_shap:
        pairs = [(name, float(val)) for name, val in mean_abs_shap.items()]
        pairs.sort(key=lambda p: p[1], reverse=True)
        top = [{"name": name, "importance": val} for name, val in pairs[:_EXPLAINABILITY_TOP_N]]
        return top, "mean_abs_shap"

    importance = metadata.get("feature_importance")
    if importance is not None and feature_names:
        if isinstance(importance, dict):
            pairs = [(str(k), float(v)) for k, v in importance.items()]
        else:
            pairs = [
                (feature_names[i], float(importance[i]))
                for i in range(min(len(feature_names), len(importance)))
            ]
        pairs.sort(key=lambda p: p[1], reverse=True)
        top = [{"name": name, "importance": val} for name, val in pairs[:_EXPLAINABILITY_TOP_N]]
        return top, "feature_importance"

    return [], None


def _build_model_summary(model_id: str, metadata: dict) -> dict:
    """Build the per-model summary dict for the /api/explainability response."""
    feature_names = metadata.get("feature_names") or []
    top_features, ranking_method = _rank_top_features(metadata)
    prediction_stats = metadata.get("prediction_stats") or {
        "count": 0,
        "mean": None,
        "std": None,
        "p05": None,
        "p95": None,
    }
    return {
        "model_id": model_id,
        "strategy_id": metadata.get("strategy_id"),
        "feature_count": len(feature_names),
        "top_features": top_features,
        "ranking_method": ranking_method,
        "prediction_stats": prediction_stats,
        "trained_at": metadata.get("trained_at"),
        "training_samples": metadata["training_samples"],
    }


def _get_ml_model_storage_backend():
    """Return the configured artifact backend for ML model reads."""
    from flow_framework.v3.paths import get_storage_backend

    return get_storage_backend()


def _collect_ml_model_entries() -> list[ModelMetadataEntry]:
    """Return canonical S3/ModelStore model metadata entries."""
    entries = list(iter_backend_model_metadata(_get_ml_model_storage_backend()))
    deduped: dict[tuple[str, Optional[str], Optional[str]], ModelMetadataEntry] = {}
    for entry in entries:
        deduped.setdefault(
            (
                entry.model_id,
                str(entry.metadata.get("user_id")) if entry.metadata.get("user_id") else None,
                (
                    str(entry.metadata.get("worldview_id"))
                    if entry.metadata.get("worldview_id")
                    else None
                ),
            ),
            entry,
        )
    return sorted(
        deduped.values(),
        key=lambda e: e.metadata["trained_at"],
        reverse=True,
    )


def _find_ml_model_entry(
    model_id: str,
    *,
    user_id: Optional[str] = None,
    worldview_id: Optional[str] = None,
) -> Optional[ModelMetadataEntry]:
    if not model_id:
        raise ValueError("model_id is required")
    if not user_id:
        raise ValueError("user_id is required")
    backend = _get_ml_model_storage_backend()
    index_rows = _read_model_index()
    if index_rows is None:
        index_rows = _rebuild_model_index()
    candidates = [
        row
        for row in index_rows
        if row["model_id"] == model_id
        and row["user_id"] == user_id
        and (worldview_id is None or row["worldview_id"] == worldview_id)
    ]
    if not candidates:
        return None
    if len(candidates) > 1 and worldview_id is None:
        raise ValueError(
            f"Multiple model entries named {model_id!r} for user_id={user_id!r}; "
            "worldview_id is required"
        )
    row = candidates[0]
    metadata_key = (
        f"{MODEL_ROOT_PREFIX}/{row['user_id']}/{row['worldview_id']}/{model_id}/"
        f"{MODEL_METADATA_FILENAME}"
    )
    model_key = (
        f"{MODEL_ROOT_PREFIX}/{row['user_id']}/{row['worldview_id']}/{model_id}/"
        f"{MODEL_ARTIFACT_FILENAME}"
    )
    if not backend.exists(model_key):
        raise FileNotFoundError(f"Model artifact missing: {model_key}")
    if not backend.exists(metadata_key):
        raise FileNotFoundError(f"Model metadata missing: {metadata_key}")
    metadata = validate_model_metadata(
        json.loads(backend.read_bytes(metadata_key).decode("utf-8")),
        storage_key=metadata_key,
    )
    if not model_entry_matches_scope(
        ModelMetadataEntry(
            model_id=metadata["model_version"],
            metadata=metadata,
            source=MODEL_SOURCE_BACKEND,
            storage_key=metadata_key,
        ),
        model_id=model_id,
        user_id=user_id,
        worldview_id=metadata["worldview_id"],
    ):
        raise ValueError(f"Model metadata scope mismatch for {metadata_key}")
    return ModelMetadataEntry(
        model_id=metadata["model_version"],
        metadata=metadata,
        source=MODEL_SOURCE_BACKEND,
        storage_key=metadata_key,
    )
    return None


@app.get("/api/explainability")
async def get_explainability_summary(
    model_id: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
):
    """Return a summary of trained models for the Explainability UI.

    The full model scan is cached for ``EXPLAINABILITY_CACHE_TTL`` seconds
    (keyed on model_id so a detail request for a specific model doesn't
    evict the unfiltered list). ``limit`` and ``total_available`` are applied
    post-cache. Invalidated by the same ``ml_models`` key the train workers use.
    """

    def _build_all() -> list[dict]:
        summaries = []
        for entry in _collect_ml_model_entries():
            summaries.append(_build_model_summary(entry.model_id, entry.metadata))
        return summaries

    cache_key = f"explainability_all:{MODEL_SOURCE_BACKEND}"
    all_models: list[dict] = await asyncio.to_thread(
        _cached, cache_key, EXPLAINABILITY_CACHE_TTL, _build_all
    )

    total_available = len(all_models)
    filtered_models = [m for m in all_models if model_id is None or m.get("model_id") == model_id]
    filtered_models.sort(key=lambda m: m.get("trained_at") or "", reverse=True)
    if len(filtered_models) > limit:
        filtered_models = filtered_models[:limit]

    return {
        "models": filtered_models,
        "count": len(filtered_models),
        "total_available": total_available,
        "limit": limit,
        "default_trade_id": None,
    }


# ---------------------------------------------------------------------------
# ML Training — /api/ml/*
# ---------------------------------------------------------------------------

_ml_jobs: dict[str, dict[str, Any]] = {}
# Guards the read-compute-write in launch_ml_train so concurrent requests
# for the same model_id cannot race to pick the same auto-incremented version.
_ml_jobs_version_lock: threading.Lock = threading.Lock()
# Retains references to in-flight _watch_ml_worker_job tasks so they aren't
# garbage-collected mid-run and so a done-callback can surface unhandled
# exceptions (a fire-and-forget task that raises would otherwise leave the
# job pinned at status=running with the error only on stderr).
_ml_watcher_tasks: dict[str, "asyncio.Task"] = {}
# Hard ceiling on how long a watcher polls a single ml_train job before giving
# up and recording it interrupted. Derived from the ml_train pod active deadline
# (``rivus.worker.job_deadlines.ACTIVE_DEADLINE_SECONDS["ml_train"]``, 21600s)
# plus the standard 300s margin (via ``job_deadlines.poll_ceiling_for``) that
# every other poll ceiling in the codebase carries for polling cadence / worker
# status-write latency near the deadline boundary — this watcher previously
# used a flat 21600s with zero margin, a coincidental round-number pick, not a
# deliberate zero-margin design choice. 21900s (~6.08h) is still well beyond any
# realistic training run.
_ML_WATCHER_MAX_POLL_SECONDS: float = poll_ceiling_for("ml_train", margin_seconds=300)
# Cadence of the watcher's status/log poll pair. Named so the "20 ticks ~= 40s"
# derivation below is single-sourced rather than restated as a bare literal.
_ML_WATCHER_POLL_INTERVAL_S: float = 2.0
# Consecutive unreachable ticks (non-200/non-404 status, non-200 logs, or an
# httpx transport error) tolerated before the watcher stops trusting the worker
# and reconciles the job directly against AWS Batch. What matters is the
# tolerated outage *duration*, not the tick count: each poller pairs its own
# count with its own interval, so the bare counts are NOT comparable across
# pollers and must not be kept numerically in sync. ``_RECONCILE_MAX_UNREACHABLE``
# (rivus/mcp/tools.py) is 3 at a 5s cadence for ~10s, and
# ``_SSE_MAX_CONSECUTIVE_UNREACHABLE`` (this file) is 20 at a 0.5s cadence for
# ~10s; both are far shorter than this watcher. At the 2.0s cadence above, 20
# ticks is ~40s of consecutive failure: long enough to ride out a rolling ECS
# deploy, short enough that a genuinely dead job is terminalized in under a
# minute instead of burning the full _ML_WATCHER_MAX_POLL_SECONDS (~6.08h)
# budget. Deliberately NOT derived from ``poll_ceiling_for``: that helper is
# deadline arithmetic (pod active deadline + margin), not a tick budget.
_ML_WATCHER_MAX_CONSECUTIVE_UNREACHABLE: int = 20
# Default label type and lookback window used in both _build_scoped_ml_training_readiness
# and _filter_readiness_for_worldview. Defined once to avoid silent drift.
_ML_DEFAULT_LABEL_TYPE = "fwd_ret_48h"
_ML_DEFAULT_LOOKBACK_BARS = 168
# Grace period (days) for the active-candidates filter in both readiness functions.
# An instrument is considered "active" if bar_end >= oos_cutoff - this many days.
# Changing this threshold requires updating it in only one place.
_ACTIVE_INSTRUMENT_GRACE_DAYS = 90
_ML_ACTIVE_STATUSES: frozenset[str] = frozenset({"running", "queued"})


def _load_ml_job_for_read(job_id: str) -> Optional[dict[str, Any]]:
    """Return one ML/label job, hydrating from the job store on demand.

    Startup restore is intentionally timeout-bounded so the app can boot when
    DynamoDB is slow. This read path gives the UI the same recovery behavior as
    alpha/backtest views: if the in-memory registry missed a durable job, a
    detail request can still surface its meta and logs.
    """
    job = _ml_jobs.get(job_id)
    if job is not None:
        if (
            job.get("_durable_hydrated")
            and not job.get("_logs_hydrated")
            and job.get("status") not in _ML_ACTIVE_STATUSES
        ):
            try:
                if job.get("job_type") == "ml_labels":
                    job["logs"] = _get_job_store().load_label_logs(job_id)
                else:
                    job["logs"] = _get_job_store().load_logs(job_id)
                job["_logs_hydrated"] = True
            except (FileNotFoundError, ValueError):
                job.setdefault("logs", [])
        return job

    store = _get_job_store()
    try:
        meta = store.load_meta(job_id)
    except ValueError:
        meta = None
    if isinstance(meta, dict):
        hydrated = dict(meta)
        hydrated["job_id"] = job_id
        if hydrated.get("status") in _ML_ACTIVE_STATUSES:
            hydrated.setdefault("logs", [])
            hydrated["_logs_hydrated"] = False
        else:
            hydrated["logs"] = store.load_logs(job_id)
            hydrated["_logs_hydrated"] = True
        hydrated["_durable_hydrated"] = True
        if hydrated.get("status") not in _ML_ACTIVE_STATUSES:
            hydrated = _merge_ml_job_config_for_read(job_id, hydrated)
        _ml_jobs[job_id] = hydrated
        return hydrated

    try:
        label_meta = store.load_label_meta(job_id)
    except ValueError:
        label_meta = None
    if isinstance(label_meta, dict):
        hydrated = dict(label_meta)
        hydrated["job_id"] = job_id
        hydrated.setdefault("job_type", "ml_labels")
        hydrated["logs"] = store.load_label_logs(job_id)
        hydrated["_logs_hydrated"] = True
        hydrated["_durable_hydrated"] = True
        _ml_jobs[job_id] = hydrated
        return hydrated

    return None


def _merge_ml_job_config_for_read(job_id: str, job: dict[str, Any]) -> dict[str, Any]:
    """Merge read-only ML job config fields from the durable DDB config item."""
    try:
        cfg = _get_job_store().load_config(job_id)
    except Exception as exc:  # noqa: BLE001 - detail should still render meta.
        logger.warning("job_store.load_config failed for %s: %s", job_id, exc)
        return job
    if not isinstance(cfg, dict):
        return job

    merged = dict(job)
    config_fields = {
        "train_start": cfg.get("training_start") or cfg.get("feature_start"),
        "train_end": cfg.get("training_end") or cfg.get("feature_end"),
        "worldview_id": cfg.get("worldview_id"),
        "universe": cfg.get("instruments") or [],
        "alpha_signal_ids": cfg.get("alpha_signal_ids") or [],
        "feature_source": FEATURE_SOURCE_ALPHA_POOL if cfg.get("include_alpha_pool") else None,
        "lookback_bars": cfg.get("label_horizon_bars"),
        "config": cfg,
    }
    for key, value in config_fields.items():
        merged[key] = value
    return merged


def _collect_ml_jobs_for_read(caller_user_id: str) -> tuple[list[dict[str, Any]], bool]:
    """Return (memory + durable ML/label jobs newest-first, hydrating).

    Non-blocking (ADR-211): a scope that has never been durably hydrated (or
    was LRU-evicted) returns whatever is in-memory right now with
    hydrating=True and kicks off a background durable load — callers must
    treat this as "poll again", never as "this is the complete list".

    ``caller_user_id`` must be a resolved user id — callers enforce this via
    ``_require_caller_user_id`` (401 for anonymous). Only the admin reads the
    ``*`` (all-owners) scope; anonymous callers must never reach this path.
    """
    if not caller_user_id:
        raise ValueError("caller_user_id is required for ML-jobs reads")
    read_all = _caller_is_admin(caller_user_id)
    scope = "*" if read_all else caller_user_id
    durable_user_id = None if read_all else caller_user_id

    value, hydrating = _ml_jobs_cache.read(scope, durable_user_id)
    jobs: dict[str, dict[str, Any]] = dict(value or {})
    if scope != "*":
        jobs.update(_ml_jobs_cache.peek("*") or {})
    jobs.update({job_id: job for job_id, job in _ml_jobs.items() if isinstance(job, dict)})

    return sorted(jobs.values(), key=lambda j: j.get("started_at") or "", reverse=True), hydrating


def _ml_jobs_read_scope(caller_user_id: str) -> str:
    if not caller_user_id:
        raise ValueError("caller_user_id is required for ML-jobs reads")
    return "*" if _caller_is_admin(caller_user_id) else caller_user_id


def _load_ml_jobs_durable_rows(
    scope: str,
    caller_user_id: Optional[str],
) -> dict[str, dict[str, Any]]:
    store = _get_job_store()
    durable_jobs: dict[str, dict[str, Any]] = {}

    _ZOMBIE_STATUSES = frozenset({"running", "queued"})
    external_executor = _external_executor_mode()

    def _hydrate_status(meta: dict[str, Any]) -> dict[str, Any]:
        hydrated = dict(meta)
        if hydrated.get("status") not in _ZOMBIE_STATUSES:
            return hydrated
        if external_executor and not _cloud_job_is_dead(hydrated):
            return hydrated
        hydrated["status"] = "interrupted"
        return hydrated

    if caller_user_id and hasattr(store, "list_jobs_for_user"):
        ml_metas = list(store.list_jobs_for_user(caller_user_id))
    else:
        ml_metas = list(store.list_jobs())

    for meta in ml_metas:
        if not isinstance(meta, dict):
            continue
        job_id = meta.get("job_id")
        if not isinstance(job_id, str):
            continue
        hydrated = _hydrate_status(meta)
        hydrated.setdefault("logs", [])
        hydrated["_logs_hydrated"] = False
        hydrated["_durable_hydrated"] = True
        durable_jobs[job_id] = hydrated

    if caller_user_id and hasattr(store, "list_label_jobs_for_user"):
        label_rows = list(store.list_label_jobs_for_user(caller_user_id))
    else:
        label_rows = list(store.list_label_jobs())

    for job_id, meta in label_rows:
        if not isinstance(meta, dict):
            continue
        hydrated = _hydrate_status(meta)
        hydrated["job_id"] = job_id
        hydrated.setdefault("job_type", "ml_labels")
        hydrated.setdefault("logs", [])
        hydrated["_logs_hydrated"] = False
        hydrated["_durable_hydrated"] = True
        durable_jobs[job_id] = hydrated

    return durable_jobs


def _load_ml_jobs_durable_rows_and_sync(
    scope: str, caller_user_id: Optional[str]
) -> dict[str, dict[str, Any]]:
    """Loader for ``_ml_jobs_cache``. Runs on the cache's background executor
    thread (never the request thread, since no request ever blocks on this
    any more) — folds freshly-loaded durable rows into ``_ml_jobs`` and drops
    the outer ``ml_jobs:`` response cache, exactly as the old blocking
    ``_finish_ml_jobs_durable_hydration`` did inline. Safe: ``_ml_jobs`` is a
    plain dict already mutated from other background contexts (ml-watcher
    tasks); individual dict ops are GIL-atomic, so no new locking requirement.
    """
    durable_jobs = _load_ml_jobs_durable_rows(scope, caller_user_id)
    _ml_jobs.update(durable_jobs)
    _invalidate_cache_prefix("ml_jobs:")
    return durable_jobs


# Presence in this cache IS the "scope is hydrated" marker (ADR-211) — never
# inferred from truthiness of the loaded rows, since a legitimately-empty scan
# is a fully-hydrated result.
_ml_jobs_cache: _SwrCache[dict[str, dict[str, Any]]] = _SwrCache(
    max_entries=_DURABLE_JOB_LIST_CACHE_MAX_SCOPES,
    loader=_load_ml_jobs_durable_rows_and_sync,
    thread_name_prefix="ml-jobs-hydrate",
)


def _next_model_version(model_id: str) -> int:
    """Return max(existing versions for model_id, default=0) + 1.

    Scans ``_ml_jobs`` for jobs whose ``model_id`` matches. Gap-aware: if
    existing versions are [1, 3, 5] the next version is 6, not 4.
    """
    versions = [
        j["version"]
        for j in _ml_jobs.values()
        if j.get("model_id") == model_id and isinstance(j.get("version"), int)
    ]
    return max(versions, default=0) + 1


# Lazy singleton — see ADR-014. Resolved on first access via ``_get_job_store``
# to avoid pulling ``flow_framework.v3.paths`` at server-import time (which
# would couple the server's import order to the path resolver and risk a
# circular import in some test layouts).
from rivus.job_store import (  # noqa: E402
    RivusJobStore,
    _cloud_job_is_dead,
    _external_executor_mode,
    _is_pid_alive,
    _pid_value_is_alive,
    build_job_store,
    engine_status_is_terminal,
)

_job_store: Optional["RivusJobStore"] = None


def _get_job_store() -> "RivusJobStore":
    """Return the module-level ``RivusJobStore`` singleton (init on first call).

    ML and backtest job state lives exclusively in DynamoDB (ADR-017) using
    per-user partitions (ADR-022). The legacy system/dual partition modes and
    env kill switch have been removed.

    There is no filesystem fallback — ``RIVUS_DYNAMO_TABLE`` must be
    configured (``load_config`` enforces this at startup).
    """
    global _job_store
    if _job_store is None:
        _job_store = build_job_store(
            table=RIVUS_DYNAMO_TABLE,
            s3_bucket=RIVUS_S3_BUCKET,
            region=_AWS_REGION,
        )
    return _job_store


# ---------------------------------------------------------------------------
# Scheduled-jobs store and scheduler singleton
# ---------------------------------------------------------------------------
from rivus.scheduled_job_store import ScheduledJobStore  # noqa: E402
from rivus.scheduler import RivusScheduler  # noqa: E402
from rivus.strategy_config_store import (  # noqa: E402
    VERSION_NOTES_KEY,
    StrategyConfigStore,
)

_scheduled_job_store: Optional["ScheduledJobStore"] = None
_scheduled_job_store_lock = threading.Lock()
_rivus_scheduler: Optional["RivusScheduler"] = None


def _get_scheduled_job_store() -> "ScheduledJobStore":
    """Return the ScheduledJobStore singleton (lazy init on first call)."""
    global _scheduled_job_store
    with _scheduled_job_store_lock:
        if _scheduled_job_store is None:
            _scheduled_job_store = ScheduledJobStore.from_env(
                RIVUS_DYNAMO_TABLE,
                RIVUS_S3_BUCKET,
                _AWS_REGION,
                user_id_enumerator=_user_registry.list_user_ids,
            )
        return _scheduled_job_store


_strategy_config_store: Optional["StrategyConfigStore"] = None
_strategy_config_store_lock = threading.Lock()


def _get_strategy_config_store() -> "StrategyConfigStore":
    """Return the StrategyConfigStore singleton (lazy init on first call)."""
    global _strategy_config_store
    with _strategy_config_store_lock:
        if _strategy_config_store is None:
            _strategy_config_store = StrategyConfigStore.from_env(
                RIVUS_DYNAMO_TABLE,
                RIVUS_S3_BUCKET,
                _AWS_REGION,
            )
        return _strategy_config_store


from rivus.trade_intent_store import TradeIntentStore  # noqa: E402

_trade_intent_store: Optional["TradeIntentStore"] = None
_trade_intent_store_lock = threading.Lock()


def _get_trade_intent_store() -> "TradeIntentStore":
    """Return the TradeIntentStore singleton (lazy init on first call, ADR-045)."""
    global _trade_intent_store
    with _trade_intent_store_lock:
        if _trade_intent_store is None:
            _trade_intent_store = TradeIntentStore.from_env(
                RIVUS_DYNAMO_TABLE,
                RIVUS_S3_BUCKET,
                _AWS_REGION,
            )
        return _trade_intent_store


def _get_scheduler() -> "RivusScheduler":
    """Return the module-level scheduler.

    Raises ``RuntimeError`` if called before ``_lifespan`` startup completes.
    """
    if _rivus_scheduler is None:
        raise RuntimeError("Scheduler not initialized — check _lifespan startup")
    return _rivus_scheduler


def _probe_dynamodb_startup() -> None:
    """Best-effort DynamoDB connectivity probe at server startup.

    Attempts a ``describe_table`` call against the configured table so
    misconfigured region/credentials surface in the server log immediately
    rather than on the first real request.  Never raises — a warning is
    logged on failure so startup is never blocked by a transient AWS hiccup.

    Uses a short connect/read timeout (3 s / 5 s) so a slow or unreachable
    endpoint does not stall the lifespan startup phase beyond an acceptable
    window.
    """
    if get_backend() != "dynamodb":
        return
    try:
        import boto3
        import botocore.config

        _client = boto3.client(
            "dynamodb",
            region_name=_AWS_REGION,
            config=botocore.config.Config(connect_timeout=3, read_timeout=5),
        )
        _client.describe_table(TableName=RIVUS_DYNAMO_TABLE)
        logger.info(
            "dynamodb_startup_probe_ok",
            extra={"table": RIVUS_DYNAMO_TABLE, "region": _AWS_REGION},
        )
    except Exception as _exc:
        logger.warning(
            "dynamodb_startup_probe_failed",
            extra={"table": RIVUS_DYNAMO_TABLE, "region": _AWS_REGION, "error": str(_exc)},
        )


# ---------------------------------------------------------------------------
# Chat session store singleton (ADR-014 pattern)
# ---------------------------------------------------------------------------

_chat_store: Optional[_RivusBackendChatStore] = None
_turn_store: Optional[_AgentTurnStore] = None


def _get_chat_store() -> _RivusBackendChatStore:
    """Return the module-level backend chat store singleton.

    Resolved lazily and wired to ``session_manager.chat_store`` on first
    access so SessionManager persists sessions automatically.
    """
    global _chat_store
    global _turn_store
    if _chat_store is None:
        _chat_store = _RivusBackendChatStore(_get_user_store)
        session_manager.chat_store = _chat_store
    if _turn_store is None:
        _turn_store = _AgentTurnStore(_get_user_store)
        session_manager.turn_store = _turn_store
    return _chat_store


_ML_ACTIVE_MODEL_FILENAME = "active_model.txt"

_REPO_ROOT_PATH = Path(__file__).resolve().parent.parent
_ML_PYTHON_CANDIDATE = _REPO_ROOT_PATH / "venv_real" / "bin" / "python"
_ML_PYTHON = str(_ML_PYTHON_CANDIDATE) if _ML_PYTHON_CANDIDATE.is_file() else sys.executable


def _read_active_model_id() -> Optional[str]:
    backend = _get_ml_model_storage_backend()
    key = f"{MODEL_ROOT_PREFIX}/{_ML_ACTIVE_MODEL_FILENAME}"
    if not backend.exists(key):
        return None
    model_id = backend.read_bytes(key).decode("utf-8").strip()
    if not model_id:
        raise ValueError(f"{key} must contain a non-empty model id")
    return model_id


_ML_MODEL_INDEX_FILENAME = "model_index.json"


def _invalidate_ml_model_caches() -> None:
    _invalidate_cache("ml_models", "ml_models_summary", "explainability_all")
    _invalidate_cache_prefix("ml_models:")
    _invalidate_cache_prefix("ml_models_summary:")
    _invalidate_cache_prefix("explainability_all:")


def _read_model_index() -> Optional[list[dict]]:
    """Read the backend model_index.json when present."""
    backend = _get_ml_model_storage_backend()
    key = f"{MODEL_ROOT_PREFIX}/{_ML_MODEL_INDEX_FILENAME}"
    if not backend.exists(key):
        return None
    payload = json.loads(backend.read_bytes(key).decode("utf-8"))
    if not isinstance(payload, list):
        raise ValueError(f"{key} must contain a JSON list")
    return [_validate_model_index_row(row, key=key) for row in payload]


def _validate_model_index_row(row: object, *, key: str) -> dict[str, Any]:
    if not isinstance(row, dict):
        raise ValueError(f"{key} contains a non-object row")
    required = (
        "model_id",
        "trained_at",
        "training_samples",
        "feature_count",
        "source",
        "user_id",
        "worldview_id",
    )
    for field in required:
        if field not in row:
            raise ValueError(f"{key} row is missing required field {field!r}")
    validated = dict(row)
    validated.setdefault("status", "completed")
    for field in ("model_id", "trained_at", "source", "user_id", "worldview_id", "status"):
        value = validated[field]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{key} row has invalid {field!r}: expected non-empty string")
        validated[field] = value.strip()
    for field in ("training_samples", "feature_count"):
        value = validated[field]
        if not isinstance(value, int) or value < 0:
            raise ValueError(f"{key} row has invalid {field!r}: expected int >= 0")
    return validated


def _model_entry_owner(entry: dict[str, Any]) -> Optional[str]:
    owner = entry.get("user_id")
    return owner if isinstance(owner, str) and owner else None


def _model_entry_visible_to_caller(
    entry: dict[str, Any],
    caller_user_id: Optional[str],
    *,
    all_users: bool = False,
) -> bool:
    """Return whether a model list/summary row belongs in this caller's store.

    Authenticated callers see their own partition by default; admins can
    request all users explicitly. Anonymous model listing is intentionally
    rejected at the route boundary.
    """
    if caller_user_id is None:
        raise ValueError("caller_user_id is required")
    if all_users and _caller_is_admin(caller_user_id):
        return True
    owner = _model_entry_owner(entry)
    return owner == caller_user_id


def _model_cache_scope(caller_user_id: Optional[str], all_users: bool) -> str:
    if caller_user_id is None:
        raise ValueError("caller_user_id is required")
    if all_users and _caller_is_admin(caller_user_id):
        return "all"
    return caller_user_id


def _write_model_index(entries: list[dict]) -> None:
    payload = json.dumps(entries).encode("utf-8")
    backend = _get_ml_model_storage_backend()
    backend.write_bytes(f"{MODEL_ROOT_PREFIX}/{_ML_MODEL_INDEX_FILENAME}", payload)


def _rebuild_model_index() -> list[dict]:
    """Rebuild the backend cache of canonical ModelStore model rows.

    Entries are {model_id, trained_at, training_samples, feature_count} sorted
    by trained_at descending. ``is_active`` is intentionally absent — it is
    computed at read time from active_model.txt so that set-active does not
    need to rewrite the index.

    Uses a .tmp → rename pattern for atomic writes on EFS.
    Called from worker threads on training completion; never on the hot path.
    """
    entries = []
    for entry in _collect_ml_model_entries():
        row = {
            key: value for key, value in summarize_model_entry(entry).items() if key != "is_active"
        }
        row["status"] = entry.metadata.get("status") or "completed"
        entries.append(row)
    _write_model_index(entries)
    return entries


@app.get("/api/ml/models")
async def list_ml_models(
    limit: Optional[int] = Query(
        None,
        ge=1,
        le=10000,
        description="Cap the returned list to the N most-recent models. Omit for all models.",
    ),
    all_users: bool = Query(
        False, description="Admins only: include every user's model partition."
    ),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return trained models with is_active flag for the ML Training view.

    Cached for ``ML_MODELS_CACHE_TTL`` seconds because the UI polls this
    after every ml train completion and the directory listing is the hot
    path. Cache is invalidated by ``_invalidate_ml_model_caches`` when a
    job finishes.

    The per-row ``feature_names`` array (≈370 strings × thousands of models)
    is intentionally **omitted** from this list projection (spec AC 6) — it
    inflated the cached payload to ~188 MB on a mature install. ``feature_count``
    is retained; the full list is served lazily by
    ``GET /api/ml/models/{model_id}`` (spec AC 7).

    ``limit`` slices the already-sorted (trained_at desc) list *after* reading
    from cache so all callers share one cache entry regardless of their limit.
    """

    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    scope = _model_cache_scope(caller_user_id, all_users)

    def _build():
        active_id = _read_active_model_id()
        entries = _read_model_index()
        if entries is None:
            entries = _rebuild_model_index()
        if not entries:
            raise HTTPException(status_code=404, detail="No trained model artifacts found")
        models = []
        for row in entries:
            model_id = row["model_id"]
            if not _model_entry_visible_to_caller(row, caller_user_id, all_users=all_users):
                continue
            model_row = {k: v for k, v in row.items() if k != "status"}
            model_row["is_active"] = model_id == active_id
            models.append(model_row)
        if not models:
            raise HTTPException(status_code=404, detail="No trained model artifacts found")
        return {"models": models}

    result = await asyncio.to_thread(
        _cached,
        f"ml_models:{scope}",
        ML_MODELS_CACHE_TTL,
        _build,
    )
    if limit is not None:
        return {"models": result["models"][:limit], "total": len(result["models"])}
    return result


@app.get("/api/ml/models/summary")
async def list_ml_models_summary(
    all_users: bool = Query(
        False, description="Admins only: include every user's model partition."
    ),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict[str, Any]:
    """Return status counts for trained models without the per-model rows.

    The ML Training view only needs aggregate counts for its filter chips at
    render time; it does not need all ~16k per-model dicts (~2.2 MB). This
    endpoint uses the same ``model_index.json`` source as
    :func:`list_ml_models` but only accumulates counts, so the response stays
    tiny and the view can stop blocking on a full filesystem scan.

    Models are paired with a ``model.lgb`` on disk, so they are "completed" by
    construction; ``metadata.get("status")`` is honoured when present so the
    shape stays correct if other statuses are written in the future.
    """

    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    scope = _model_cache_scope(caller_user_id, all_users)

    def _build():
        by_status: dict[str, int] = {}
        total = 0
        entries = _read_model_index()
        if entries is None:
            entries = _rebuild_model_index()
        if not entries:
            raise HTTPException(status_code=404, detail="No trained model artifacts found")
        for row in entries:
            if not _model_entry_visible_to_caller(row, caller_user_id, all_users=all_users):
                continue
            total += 1
            status = row["status"]
            by_status[status] = by_status.get(status, 0) + 1
        if total == 0:
            raise HTTPException(status_code=404, detail="No trained model artifacts found")
        return {"total": total, "by_status": by_status}

    return await asyncio.to_thread(
        _cached,
        f"ml_models_summary:{scope}",
        ML_MODELS_CACHE_TTL,
        _build,
    )


@app.get("/api/ml/models/{model_id}")
async def get_ml_model_detail(
    model_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return the full per-model metadata dict including ``feature_names``.

    Companion to :func:`list_ml_models` (spec AC 7), which drops
    ``feature_names`` from its list projection to keep the cached payload
    small. The UI fetches the full feature list lazily through this endpoint
    when the user expands a single model row.

    Returns a strict superset of the list-row shape — every key emitted by
    :func:`list_ml_models` plus the full ``metadata.json`` contents. Raises
    404 (model_id echoed) when no matching model dir exists. **Not cached**:
    the list endpoint serves polling traffic; detail is click-through and the
    on-disk walk is a bounded scan.
    """
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    active_id = _read_active_model_id()
    entry = _find_ml_model_entry(model_id, user_id=caller_user_id)
    if entry is not None:
        return detail_model_entry(entry, is_active=entry.model_id == active_id)
    raise HTTPException(status_code=404, detail=f"Model {model_id!r} not found")


def _project_diagnostics_report(report: "DiagnosticsReport") -> dict:
    """Project a stored ``DiagnosticsReport`` into an on-demand diagnostics payload.

    Reuses the same aggregation the /api/ml/jobs KPI cards use — no recomputation
    and no synthetic data. ``NaN`` metrics are surfaced as ``None`` so a consumer
    can distinguish "not computed" from a real numeric value.
    """
    ts = report.target_stats
    target_stats = None
    if ts and len(ts) >= 7:
        target_stats = {
            "mean": (None if math.isnan(ts[0]) else ts[0]),
            "std": (None if math.isnan(ts[1]) else ts[1]),
            "skew": (None if math.isnan(ts[2]) else ts[2]),
            "kurtosis": (None if math.isnan(ts[3]) else ts[3]),
            "min": (None if math.isnan(ts[4]) else ts[4]),
            "max": (None if math.isnan(ts[5]) else ts[5]),
            "pct_positive": (None if math.isnan(ts[6]) else ts[6]),
        }
    return {
        "model_version": report.model_version,
        "label_type": report.label_type,
        "n_instruments": report.n_instruments,
        "n_total_samples": report.n_total_samples,
        "overfitting_score": (
            None if math.isnan(report.overfitting_score) else report.overfitting_score
        ),
        "overfitting_flags": list(report.overfitting_flags),
        "mean_val_ic": (None if math.isnan(report.mean_val_ic) else report.mean_val_ic),
        "feature_stability": [
            {"name": name, "stability": float(value)} for name, value in report.feature_stability
        ],
        "feature_importance": aggregate_feature_importance_from_diagnostics(report),
        "per_instrument_ic": [
            {"instrument": inst, "ic": (None if math.isnan(ic) else float(ic))}
            for inst, ic in report.per_instrument_ic
        ],
        "fold_diagnostics": [
            {
                "fold_idx": f.fold_idx,
                "n_train": f.n_train,
                "n_val": f.n_val,
                "train_loss": (None if math.isnan(f.train_loss) else f.train_loss),
                "val_loss": (None if math.isnan(f.val_loss) else f.val_loss),
                "val_ic": (None if math.isnan(f.val_ic) else f.val_ic),
            }
            for f in report.fold_diagnostics
        ],
        "target_stats": target_stats,
    }


@app.get("/api/ml/models/{model_id}/diagnostics")
async def get_ml_model_diagnostics(
    model_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return on-demand training diagnostics for one of the caller's models.

    Per-user scoped: the model is resolved via :func:`_find_ml_model_entry` under
    the caller's identity, so a model owned by another user returns 404 — the
    diagnostics are never loaded for a model the caller does not own. The stored
    ``DiagnosticsReport`` (written at training time) is projected verbatim; when
    no report exists the model is still returned with
    ``diagnostics_available=False`` so the caller can tell "no diagnostics yet"
    apart from "not your model".
    """
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    entry = _find_ml_model_entry(model_id, user_id=caller_user_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"Model {model_id!r} not found")

    model_version = entry.metadata["model_version"]
    from flow_framework.v3.ml.diagnostics_store import DiagnosticsStore

    # Partition by the model's OWN (user_id, worldview_id) — the same scope the
    # report was written under — so a model_version hash that collides with
    # another user's cannot surface that user's diagnostics here.
    store = DiagnosticsStore(user_id=caller_user_id, worldview_id=entry.metadata["worldview_id"])
    if not store.exists(model_version):
        return {
            "model_id": model_id,
            "model_version": model_version,
            "diagnostics_available": False,
            "detail": "No DiagnosticsReport recorded for this model version.",
        }
    report = store.load(model_version)
    return {
        "model_id": model_id,
        "diagnostics_available": True,
        **_project_diagnostics_report(report),
    }


def _ml_bar_cache_has_files() -> bool:
    """Return True when bar artifacts are available through S3 or legacy /data."""
    if os.environ.get("RIVUS_S3_BUCKET") or os.environ.get("S3_BUCKET"):
        return True
    try:
        from flow_framework.v3.paths import get_trading_bot_root

        bar_dir = get_trading_bot_root() / "bar"
        if not bar_dir.is_dir():
            return False
        # Any parquet or feather file (including inside subdirectories) means data exists.
        for ext in ("*.parquet", "*.feather"):
            if next(bar_dir.rglob(ext), None) is not None:
                return True
        return False
    except Exception:  # noqa: BLE001 - path resolution errors should not crash the worker
        return False


def _ml_alpha_pool_entries_have_signals(entries: list[dict]) -> bool:
    """Return True when durable alpha-pool entries point at readable signal data."""
    return not _ml_alpha_pool_signal_resolution_errors(entries)


def _ml_alpha_pool_signal_resolution_errors(
    entries: list[dict],
    *,
    instruments: list[str] | tuple[str, ...] | None = None,
    training_start: str | None = None,
    training_end: str | None = None,
) -> list[str]:
    """Return per-alpha signal parquet resolution/coverage errors for alpha-pool ML launch."""
    try:
        from flow_framework.v3.features.alpha_pool_feature_loader import AlphaPoolFeatureLoader
    except Exception as exc:  # noqa: BLE001 - import/runtime setup failure is actionable here
        return [f"<loader>: <unavailable> ({type(exc).__name__}: {exc})"]

    start_ts = None
    end_ts = None
    if training_start:
        start_ts = _parse_ml_date_as_utc(training_start)
    if training_end:
        end_ts = _parse_ml_date_as_utc(training_end)
    requested_instruments = tuple(inst for inst in dict.fromkeys(instruments or ()) if inst)

    errors: list[str] = []
    for entry in entries:
        alpha_id = str(entry.get("alpha_id") or entry.get("id") or "<unknown>").strip()
        signal_path = str(entry.get("signal_store_path") or "").strip()
        if not signal_path:
            errors.append(f"{alpha_id}: <missing signal_store_path>")
            continue
        try:
            loaded = AlphaPoolFeatureLoader(entries=[entry]).load_per_instrument()
        except Exception as exc:  # noqa: BLE001 - storage/parquet failures should fail launch
            errors.append(f"{alpha_id}: {signal_path} ({type(exc).__name__}: {exc})")
            continue
        if not loaded:
            errors.append(f"{alpha_id}: {signal_path}")
            continue
        if start_ts is None and end_ts is None:
            if requested_instruments:
                missing = [inst for inst in requested_instruments if inst not in loaded]
                if missing:
                    errors.append(
                        f"{alpha_id}: {signal_path} missing requested instrument coverage "
                        f"for {', '.join(missing[:5])}"
                    )
            continue

        frames_to_check = (
            [(inst, loaded.get(inst)) for inst in requested_instruments]
            if requested_instruments
            else list(loaded.items())
        )
        if not frames_to_check:
            errors.append(f"{alpha_id}: {signal_path} (no timestamp coverage)")
            continue
        for inst, frame in frames_to_check:
            if frame is None or frame.empty:
                errors.append(f"{alpha_id}: {signal_path} missing requested instrument {inst}")
                continue
            index = frame.index
            if not hasattr(index, "min") or not hasattr(index, "max"):
                errors.append(f"{alpha_id}: {signal_path} {inst} has no timestamp index")
                continue
            signal_start = index.min()
            signal_end = index.max()
            if start_ts is not None and signal_start > start_ts:
                errors.append(
                    f"{alpha_id}: {signal_path} {inst} starts at {signal_start.isoformat()} "
                    f"after training_start {start_ts.isoformat()}"
                )
                continue
            if end_ts is not None and signal_end < end_ts:
                errors.append(
                    f"{alpha_id}: {signal_path} {inst} ends at {signal_end.isoformat()} "
                    f"before training_end {end_ts.isoformat()}"
                )
    return errors


def _ml_data_preflight(config_path: str) -> tuple[bool, str, dict]:
    """DAO-aware preflight for the ML training worker.

    Reads the job config once, checks the correct data source, and returns
    the parsed config alongside the result so callers avoid re-reading the file.

    - include_alpha_pool=True → require embedded ``alpha_pool_entries`` from
      the durable backend, then verify they have resolvable signals
    - otherwise → verify S3-backed bar artifacts are configured, falling back
      to the legacy /data bar cache only when no bucket is configured

    Returns (ok, error_message, cfg). A missing/unreadable config fails open
    (returns ok=True, cfg={}) so the subprocess can surface a clearer error.
    """
    cfg: dict = {}
    if config_path:
        try:
            with open(config_path) as fh:
                cfg = json.load(fh)
        except (OSError, json.JSONDecodeError):
            cfg = {}
    if cfg.get("include_alpha_pool"):
        alpha_pool_entries = cfg.get("alpha_pool_entries")
        if not isinstance(alpha_pool_entries, list):
            return False, "alpha_pool_entries must be a list for alpha-pool training", cfg
        if _ml_alpha_pool_entries_have_signals(alpha_pool_entries):
            return True, "", cfg
        return False, "alpha pool has no signals — run alpha mining first", cfg
    if _ml_bar_cache_has_files():
        return True, "", cfg
    return False, "bar cache empty — run bar download first", cfg


def _uses_alpha_pool(cfg: dict) -> bool:
    """Return True if the job config requests the alpha-pool feature path."""
    return bool(cfg.get("include_alpha_pool"))


def _parse_training_log(logs: list[str]) -> Optional[str]:
    """Extract the model_version hash from `ml train` stdout.

    The `ml train` subcommand prints a block of the form::

        Training complete. N unique model version(s) saved:
          <hash1>
          <hash2>

    Returns the LAST emitted hash (matches ``unique_versions[-1]`` chosen by
    ``run_ml_train_from_config`` when saving the DiagnosticsReport). Returns
    None if no such block is found.
    """
    found_header = False
    last_version: Optional[str] = None
    # Hashes are typically 16-char hex strings, but match conservatively:
    # any indented line (2+ leading spaces) of word characters that follows
    # the "Training complete." marker.
    hash_re = re.compile(r"^\s{2,}([A-Za-z0-9_\-]+)\s*$")
    for line in logs:
        if not found_header:
            if "Training complete." in line and "model version" in line:
                found_header = True
            continue
        m = hash_re.match(line)
        if m:
            last_version = m.group(1)
        else:
            # Stop at the first non-hash line after the header to avoid
            # picking up unrelated output ("Mean Val IC", "Overfitting score").
            stripped = line.strip()
            if (
                stripped
                and not stripped.startswith("Mean Val IC")
                and not stripped.startswith("Overfitting score")
            ):
                break
    return last_version


def _parse_fold_complete_line(line: str) -> Optional[dict]:
    """Parse 'FOLD_COMPLETE fold=N n_folds=N val_ic=F ...' -> dict or None."""
    if not line.startswith("FOLD_COMPLETE "):
        return None
    result: dict[str, int | float] = {}
    for token in line[len("FOLD_COMPLETE ") :].split():
        k, _, v = token.partition("=")
        if k in ("fold", "n_folds", "best_iter"):
            result[k] = int(v)
        elif k in ("val_ic", "train_ic", "elapsed_s"):
            result[k] = float(v)  # float("nan") parses "nan" correctly
    return result if "fold" in result else None


def _apply_fold_complete(job: dict, parsed: dict) -> None:
    """Mutate job dict with fold progress fields (never touches logs/status).

    Placement is keyed by the line's own ``fold`` index rather than appended, so
    replaying the same FOLD_COMPLETE line is idempotent. A watcher resumed after
    a server redeploy (``_resume_ml_job_watchers``) re-reads the worker log from
    offset 0 against a row already hydrated with earlier fold progress, so a
    blind counter would report twice the folds that actually ran.

    ``fold_ics`` is therefore indexed by fold, with ``None`` meaning "no
    FOLD_COMPLETE reported yet" — distinct from a reported NaN, which is what a
    fast-skipped or under-sampled fold emits. Folds finish out of order (the
    trainer runs them on a ThreadPoolExecutor), so gaps are normal mid-run.
    """
    fold_idx = int(parsed["fold"])
    val_ic = parsed.get("val_ic", float("nan"))
    n_folds = int(parsed.get("n_folds", 0))

    fold_ics: list = list(job.get("fold_ics") or [])
    while len(fold_ics) <= fold_idx:
        fold_ics.append(None)
    fold_ics[fold_idx] = val_ic
    job["fold_ics"] = fold_ics

    job["folds_completed"] = sum(1 for x in fold_ics if x is not None)
    job["total_folds"] = max(n_folds, int(job.get("total_folds") or 0), len(fold_ics))
    job["latest_fold_ic"] = val_ic
    finite = [x for x in fold_ics if x is not None and not math.isnan(x)]
    job["mean_val_ic_so_far"] = sum(finite) / len(finite) if finite else float("nan")


def _populate_job_from_diagnostics(job: dict, model_version: str) -> None:
    """Load the DiagnosticsReport for ``model_version`` and write KPI data into ``job``.

    Populates ``job["fold_diagnostics"]`` and ``job["target_stats"]`` so the
    /api/ml/jobs endpoints can render real values in the KPI cards. Failures
    are logged into ``job["logs"]`` and otherwise swallowed — diagnostics are
    a best-effort enhancement and must not fail the surrounding training run.
    """
    job_user_id = job.get("user_id")
    job_worldview_id = job.get("worldview_id")
    if not job_user_id or not job_worldview_id:
        job["logs"].append(
            "[diagnostics] job missing user_id/worldview_id; cannot resolve the "
            "per-user diagnostics partition"
        )
        return
    try:
        from flow_framework.v3.ml.diagnostics_store import DiagnosticsStore

        # Diagnostics are partitioned by (user_id, worldview_id) — read from the
        # job's own owning scope so KPI cards never surface another user's report.
        store = DiagnosticsStore(user_id=str(job_user_id), worldview_id=str(job_worldview_id))
        if not store.exists(model_version):
            job["logs"].append(f"[diagnostics] no DiagnosticsReport found for {model_version}")
            return
        report = store.load(model_version)
    except Exception as exc:  # noqa: BLE001 - diagnostics load is best-effort
        job["logs"].append(f"[diagnostics] failed to load for {model_version}: {exc}")
        return

    job["fold_diagnostics"] = [
        {
            "fold_idx": f.fold_idx,
            "n_train": f.n_train,
            "n_val": f.n_val,
            "train_loss": (None if math.isnan(f.train_loss) else f.train_loss),
            "val_loss": (None if math.isnan(f.val_loss) else f.val_loss),
            "val_ic": (None if math.isnan(f.val_ic) else f.val_ic),
        }
        for f in report.fold_diagnostics
    ]
    feature_importance = aggregate_feature_importance_from_diagnostics(report)
    if feature_importance:
        job["feature_importance"] = feature_importance
    else:
        job.pop("feature_importance", None)

    # target_stats is a 7-tuple: (mean, std, skew, kurtosis, min, max, pct_positive)
    ts = report.target_stats
    if ts and len(ts) >= 7:
        job["target_stats"] = {
            "mean": (None if math.isnan(ts[0]) else ts[0]),
            "std": (None if math.isnan(ts[1]) else ts[1]),
            "skew": (None if math.isnan(ts[2]) else ts[2]),
            "kurtosis": (None if math.isnan(ts[3]) else ts[3]),
            "min": (None if math.isnan(ts[4]) else ts[4]),
            "max": (None if math.isnan(ts[5]) else ts[5]),
            "pct_positive": (None if math.isnan(ts[6]) else ts[6]),
        }

    job["model_version"] = model_version

    # Compute and cache summary metrics so GET /api/ml/jobs returns real
    # numbers in val_ic/icir/hit_rate fields instead of null.
    fold_val_ics = [f["val_ic"] for f in job["fold_diagnostics"] if f.get("val_ic") is not None]
    if fold_val_ics:
        import statistics as _stats

        mean_ic = _stats.mean(fold_val_ics)
        std_ic = _stats.stdev(fold_val_ics) if len(fold_val_ics) > 1 else 0.0
        job["val_ic"] = mean_ic
        job["icir"] = (mean_ic / std_ic) if std_ic > 0 else None
        job["hit_rate"] = sum(1 for v in fold_val_ics if v > 0) / len(fold_val_ics)
    elif not math.isnan(report.mean_val_ic):
        job["val_ic"] = report.mean_val_ic

    # Overfitting signal for the ml_research ledger: mean val_loss minus mean
    # train_loss across folds (positive = validation worse than training).
    fold_pairs = [
        (f["train_loss"], f["val_loss"])
        for f in job["fold_diagnostics"]
        if f.get("train_loss") is not None and f.get("val_loss") is not None
    ]
    if fold_pairs:
        import statistics as _stats

        job["train_val_gap"] = _stats.mean(v for _t, v in fold_pairs) - _stats.mean(
            t for t, _v in fold_pairs
        )


def _fold_progress_snapshot(job: dict) -> dict:
    """Return the fold-progress fields that get persisted after each fold completes."""
    return {
        "folds_completed": job.get("folds_completed"),
        "total_folds": job.get("total_folds"),
        "fold_ics": job.get("fold_ics"),
        "latest_fold_ic": job.get("latest_fold_ic"),
        "mean_val_ic_so_far": job.get("mean_val_ic_so_far"),
    }


def _process_train_line(
    stripped: str,
    job: dict,
    persist_fn: "Callable[[dict], None]",
) -> None:
    """Append one training log line to job["logs"] and update fold IC state."""
    job["logs"].append(stripped)
    parsed = _parse_fold_complete_line(stripped)
    if parsed:
        _apply_fold_complete(job, parsed)
        persist_fn(_fold_progress_snapshot(job))


def _persist_ml_log_line(job_id: str, line: str) -> None:
    """Best-effort durable mirror for live ML worker log lines."""
    try:
        _get_job_store().append_log(job_id, line)
    except Exception as exc:  # noqa: BLE001 - log persistence must not break watching.
        logger.warning("job_store.append_log failed for %s: %s", job_id, exc)


def _backfill_ml_full_log(job_id: str, job: dict, all_lines: list[str]) -> None:
    """Replace live/durable logs with the full ordered worker log at terminal state."""
    if not all_lines:
        return
    existing = [str(line) for line in job.get("logs", []) or []]
    if existing == all_lines:
        return
    job["logs"] = list(all_lines)
    try:
        _get_job_store().replace_logs(job_id, all_lines)
    except Exception as exc:  # noqa: BLE001 - terminal state must still persist.
        logger.warning("job_store.replace_logs failed for %s: %s", job_id, exc)


def _flow_cli_subprocess_env(base_env: dict[str, str]) -> dict[str, str]:
    """Mark internal v3 CLI subprocesses so public deprecation warnings stay quiet."""
    base_env[CLI_DEPRECATION_ENV] = "1"
    return base_env


def _ml_subprocess_env(user_id: Optional[str] = None) -> dict:
    """Return an allowlisted environment for legacy ML subprocesses.

    Do not clone the host environment: that can leak deprecated local storage
    roots such as ``TRADING_BOT_ROOT`` or ``RIVUS_DATA_ROOT`` into a job that
    should be driven by DynamoDB config and S3 artifacts.
    """
    env = {
        "PYTHONUNBUFFERED": "1",
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "AWS_REGION": os.environ.get("AWS_REGION", ""),
        "AWS_DEFAULT_REGION": os.environ.get("AWS_DEFAULT_REGION", ""),
        "RIVUS_DYNAMO_TABLE": os.environ.get("RIVUS_DYNAMO_TABLE", ""),
    }
    if os.environ.get("RIVUS_S3_BUCKET"):
        env["RIVUS_S3_BUCKET"] = os.environ["RIVUS_S3_BUCKET"]
        env["S3_BUCKET"] = os.environ["RIVUS_S3_BUCKET"]
    env = _flow_cli_subprocess_env(env)
    if user_id:
        from rivus.user_worktree import (
            RIVUS_WORKTREE_ROOT_ENV,
            get_user_worktree_root,
            user_worktree_exists,
        )

        if user_worktree_exists(user_id):
            env[RIVUS_WORKTREE_ROOT_ENV] = str(get_user_worktree_root())
    return env


def _persist_ml_worker_config(job_id: str, config: dict, user_id: str) -> None:
    """Persist ML config to the job store.

    ML execution is DynamoDB/job-store driven. Do not return or advertise a
    local config path; compute workers and direct labels workers load the config
    through ``RivusJobStore.load_config(job_id)`` or the in-memory request dict.
    """
    _get_job_store().write_config(job_id, config, user_id)


def _ml_alpha_pool_entry(signal: dict, worldview_id: str, fallback_alpha_id: str = "") -> dict:
    """Return a normalized durable alpha-pool row suitable for ML worker config."""
    entry = dict(signal)
    alpha_id = str(entry.get("alpha_id") or entry.get("id") or fallback_alpha_id or "").strip()
    entry.setdefault("worldview_id", worldview_id)
    entry["alpha_id"] = alpha_id
    entry.setdefault("id", alpha_id)
    return entry


def _ml_alpha_pool_entries_for_job(worldview_id: str, alpha_signal_ids: list[str]) -> list[dict]:
    """Return durable alpha-pool rows for ML training.

    Pinned runs are strict: every requested signal id must exist and carry a
    signal_store_path. Unpinned alpha-pool runs embed all accepted rows that
    have signal data so direct workers never depend on process-local JSON.
    """
    if alpha_signal_ids:
        signals_by_id = _load_alpha_signals_batch(alpha_signal_ids, wv_id=worldview_id)
        missing = [alpha_id for alpha_id in alpha_signal_ids if not signals_by_id.get(alpha_id)]
        if missing:
            raise HTTPException(
                status_code=400,
                detail=f"Alpha signal(s) not found for worldview {worldview_id!r}: {missing}",
            )
        entries: list[dict] = []
        missing_paths: list[str] = []
        for alpha_id in alpha_signal_ids:
            entry = _ml_alpha_pool_entry(signals_by_id[alpha_id] or {}, worldview_id, alpha_id)
            if not entry.get("signal_store_path"):
                missing_paths.append(alpha_id)
            entries.append(entry)
        if missing_paths:
            raise HTTPException(
                status_code=400,
                detail=f"Alpha signal(s) missing signal_store_path: {missing_paths}",
            )
        return entries

    accepted = _get_signal_dao().query_accepted(worldview_id) or []
    entries = [
        _ml_alpha_pool_entry(signal, worldview_id)
        for signal in accepted
        if isinstance(signal, dict) and signal.get("signal_store_path")
    ]
    if not entries:
        raise HTTPException(
            status_code=400,
            detail=(
                f"No accepted alpha-pool signals with metadata were found for worldview "
                f"{worldview_id!r}. Run alpha mining or re-evaluate accepted alphas first."
            ),
        )
    return entries


def _ml_accepted_pool_entries_for_worldview(worldview_id: str, top_n: Optional[int]) -> list[dict]:
    """Return durable alpha-pool rows for every accepted signal in a worldview.

    ``top_n`` selection is by ``peak_ic`` descending (None/missing sorts last),
    aligned with ``AlphaPoolFeatureLoader._load_pool_entries`` so the launch
    resolver and the worker-side loader pick the same best-N subset.  Equal-IC
    ties break by ``alpha_id`` ascending so the ordering stays deterministic.
    ``top_n`` truncates the sorted list when supplied; ``None`` returns all
    accepted entries.

    Returns an empty list when the worldview has no accepted signals.
    Callers that need a hard failure on empty must check the return value.
    """
    entries: list[dict] = []
    for sig in _get_signal_dao().query_by_worldview(worldview_id):
        if not isinstance(sig, dict):
            continue
        if str(sig.get("pool_status") or "").lower() != "accepted":
            continue
        row = dict(sig)
        alpha_id = (row.get("alpha_id") or row.get("id") or "").strip()
        if not alpha_id:
            continue
        row["alpha_id"] = alpha_id
        row.setdefault("id", alpha_id)
        row.setdefault("worldview_id", worldview_id)
        entries.append(row)
    # Stable secondary tiebreak first (alpha_id asc), then the primary peak_ic
    # descending sort — Python's sort is stable, so equal-IC entries keep the
    # alpha_id ordering.  Matches AlphaPoolFeatureLoader's None -> -inf rule.
    entries.sort(key=lambda e: e["alpha_id"])
    entries.sort(
        key=lambda e: e["peak_ic"] if isinstance(e.get("peak_ic"), (int, float)) else float("-inf"),
        reverse=True,
    )
    if top_n is not None:
        entries = entries[:top_n]
    return entries


def _ml_accepted_pool_entries_for_worldview_or_raise(
    worldview_id: str, top_n: Optional[int]
) -> list[dict]:
    """Return accepted alpha-pool entries or raise HTTP 400 on an empty pool or
    any entry missing ``signal_store_path``.

    Use at job-launch time so the caller gets an immediate 400 instead of a
    silent worker-side crash minutes later.  This mirrors the pinned-path
    validation in ``_ml_alpha_pool_entries_for_job``.
    """
    entries = _ml_accepted_pool_entries_for_worldview(worldview_id, top_n)
    if not entries:
        raise HTTPException(
            status_code=400,
            detail=(
                f"alpha pool has no accepted signals for worldview {worldview_id!r}"
                " — run alpha mining first"
            ),
        )
    missing_paths = [e["alpha_id"] for e in entries if not e.get("signal_store_path")]
    if missing_paths:
        raise HTTPException(
            status_code=400,
            detail=f"Alpha signal(s) missing signal_store_path: {missing_paths}",
        )
    return entries


def _preflight_alpha_pool_signal_coverage_or_raise(
    alpha_pool_entries: list[dict],
    worldview_id: str,
    training_start: str,
    training_end: str,
) -> None:
    """Raise HTTP 400 when the ENTIRE alpha pool has zero signal coverage
    overlap with the requested training window.

    RV-alpha-pool-signal-coverage-gap-2026-07-21: ``AlphaIcRunner.run(start, end)``
    persists the signal DataFrame from exactly the evaluated window, so
    different alpha-eval campaigns dispatched with different ``is_start``/
    ``is_end`` for the same worldview silently overwrite each other's
    persisted coverage. When a training window falls entirely outside every
    accepted alpha's persisted coverage, ``feature_builder.py``'s left-join
    produces near-100% NaN alpha-pool columns and the job fails deep inside
    ``MLTrainer.train()`` with a generic, undiagnosable
    ``InsufficientDataError``. This check catches that condition at launch
    time with a message naming the actual coverage gap.

    Deliberately scoped to the ALL-entries-zero-overlap case, using
    ``SignalCoverage.overlaps_window`` (ANY intersection with the training
    window) rather than ``covers_window`` (FULL containment of the training
    window). An alpha whose persisted coverage is a narrow-but-overlapping
    slice of the training window (e.g. covers only the most recent 18 months
    of a 10-year window) still contributes some non-NaN rows via
    ``feature_builder.py``'s left-join, so it must not be classified as a gap
    here — only alphas with genuinely zero overlap are. When only some
    alphas in the pool have zero overlap but others overlap at all, a
    partial-pool gap is logged as a structured warning, not raised. Loads
    each entry's persisted signal parquet (one S3 GET per accepted alpha,
    bounded by pool size — acceptable for a launch-time check).

    ``report.gap_entries`` unions two distinct failure modes —
    ``NO_OVERLAP`` (persisted coverage exists but doesn't reach the window)
    and ``UNAVAILABLE`` (no persisted signal parquet at all) — and the raised
    message must not conflate them: only a ``NO_OVERLAP`` gap is fixable via
    ``scripts/backfill_alpha_signals.py`` re-evaluation; that script refuses
    to act on ``UNAVAILABLE`` entries (reports them as an error), so pointing
    an operator there for a missing-parquet condition sends them to a tool
    that cannot help.
    """
    import pandas as pd

    from flow_framework.v3.analysis.signal_coverage import WindowHasNoExpectedBarsError
    from rivus.alpha_pool_signal_coverage import compute_alpha_pool_signal_coverage

    if not alpha_pool_entries:
        return

    backend = get_storage_backend_for_correlations()
    window_start = pd.Timestamp(training_start)
    window_end = pd.Timestamp(training_end)

    try:
        report = compute_alpha_pool_signal_coverage(
            alpha_pool_entries, worldview_id, window_start, window_end, backend=backend
        )
    except WindowHasNoExpectedBarsError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    gap_entries = report.gap_entries
    if not gap_entries:
        return

    no_overlap_entries = report.no_overlap_entries
    unavailable_entries = report.unavailable_entries

    if len(gap_entries) < len(alpha_pool_entries):
        logger.warning(
            "alpha_pool_signal_coverage_partial_gap",
            extra={
                "worldview_id": worldview_id,
                "training_start": training_start,
                "training_end": training_end,
                "n_gap": len(gap_entries),
                "n_no_overlap": len(no_overlap_entries),
                "n_unavailable": len(unavailable_entries),
                "n_total": len(alpha_pool_entries),
                "gap_alpha_ids": [g.alpha_id for g in gap_entries],
            },
        )
        return

    coverage_starts = [
        str(g.coverage_start) for g in no_overlap_entries if g.coverage_start is not None
    ]
    coverage_summary = min(coverage_starts) if coverage_starts else "unknown"

    if not unavailable_entries:
        # Every gap entry has persisted coverage that simply doesn't reach the
        # training window — a genuine data gap, fixable by re-evaluation.
        detail = (
            f"alpha-pool signal coverage for {len(no_overlap_entries)}/{len(alpha_pool_entries)} "
            f"accepted alphas starts at {coverage_summary}, training window "
            f"{training_start}..{training_end} has zero overlap. Re-evaluate signal "
            "coverage for this worldview (see scripts/backfill_alpha_signals.py) before "
            "retraining."
        )
    elif not no_overlap_entries:
        # No persisted signal parquet exists at all for these alphas — not a
        # window mismatch, and scripts/backfill_alpha_signals.py refuses to
        # act on this class (it reports SignalBackfillAction.ERROR for a
        # missing parquet). Most likely cause: the alpha's signal_store_path
        # doesn't resolve to the canonical alpha_storage_id(worldview_id,
        # alpha_id) key the coverage lookup uses.
        missing_ids = [e.alpha_id for e in unavailable_entries[:10]]
        detail = (
            f"alpha-pool signal coverage lookup found no persisted signal parquet for "
            f"{len(unavailable_entries)}/{len(alpha_pool_entries)} accepted alphas "
            f"(e.g. {missing_ids}) — this is a missing-signal condition, not a training "
            f"window {training_start}..{training_end} mismatch. Re-run alpha evaluation "
            "for this worldview and verify the recorded signal_store_path matches the "
            "canonical alpha_storage_id(worldview_id, alpha_id) key; "
            "scripts/backfill_alpha_signals.py will not repair a missing parquet."
        )
    else:
        missing_ids = [e.alpha_id for e in unavailable_entries[:10]]
        detail = (
            f"alpha-pool signal coverage for {len(gap_entries)}/{len(alpha_pool_entries)} "
            f"accepted alphas has zero usable coverage for training window "
            f"{training_start}..{training_end}: {len(no_overlap_entries)} have persisted "
            f"coverage starting at {coverage_summary} that doesn't overlap the window, and "
            f"{len(unavailable_entries)} have no persisted signal parquet at all "
            f"(e.g. {missing_ids}). Re-evaluate signal coverage for this worldview (see "
            "scripts/backfill_alpha_signals.py) for the non-overlapping alphas; "
            "scripts/backfill_alpha_signals.py will not repair the missing-parquet alphas "
            "— re-run alpha evaluation for those instead."
        )

    raise HTTPException(status_code=400, detail=detail)


def _repair_worldview_accepted_missing_signal_store_path(worldview_id: str) -> list[str]:
    """Demote every ``accepted`` row in ``worldview_id`` that has no signal file.

    RV-alpha-pool-missing-signal-path-6f2c: legacy ``as_*`` entries reached
    ``accepted`` without a ``signal_store_path`` and block alpha-pool ML training
    at launch. This repair runs at launch time for the enumerate-accepted
    (unpinned) path only, before the launch guard, so the guard sees a clean
    pool. Each broken row is demoted to ``PoolStatus.FAULT`` with an explicit
    durable reason (never silently dropped). Pinned launches are NOT repaired —
    an explicitly requested pathless alpha must still fail loud.

    Returns the list of demoted alpha ids (for logging / caller visibility).
    """
    demoted: list[str] = []
    for sig in _get_signal_dao().query_by_worldview(worldview_id):
        if not isinstance(sig, dict):
            continue
        if str(sig.get("pool_status") or "").lower() != PoolStatus.ACCEPTED.value:
            continue
        if _has_signal_store_path(sig):
            continue
        alpha_id = str(sig.get("alpha_id") or sig.get("id") or "").strip()
        if not alpha_id:
            continue
        _demote_accepted_missing_signal_store_path(alpha_id, worldview_id)
        demoted.append(alpha_id)
    if demoted:
        _rebuild_pool_cache(worldview_id)
        logger.warning(
            "alpha_pool_accepted_missing_signal_store_path_repair",
            extra={"worldview_id": worldview_id, "demoted": demoted, "count": len(demoted)},
        )
    return demoted


def _write_ml_research_verdict(
    *,
    job_id: str,
    worldview_id: Optional[str],
    user_id: Optional[str],
    job_status: Literal["COMPLETE", "FAILED"],
    metrics: dict[str, Any],
) -> None:
    """Write an ML experiment verdict to the research ledger (best-effort).

    Called from ``_watch_ml_worker_job`` after job completion / failure.
    Skipped when worldview_id or user_id is absent.
    The outer try/except is intentional: this is a background DynamoDB write
    that must not crash the training thread on transient I/O failures.
    """
    if not worldview_id or not user_id:
        logger.warning(
            "ml_research_verdict_skipped_missing_context",
            extra={"job_id": job_id, "worldview_id": worldview_id, "user_id": user_id},
        )
        return
    import dataclasses

    from rivus.ml_criteria import DEFAULT_ML_CRITERIA, compute_ml_verdict_detail
    from rivus.ml_research_ledger import update_ml_research_experiment_metrics

    store = _get_user_store(user_id)
    wv = _load_worldview_detail(worldview_id, user_id=user_id)
    criteria = (wv or {}).get("ml_criteria") or DEFAULT_ML_CRITERIA
    failing_rules: Optional[list[dict[str, Any]]] = None
    if job_status == "FAILED":
        verdict: Literal["KEEP", "DISCARD", "FAILED"] = "FAILED"
        decision_summary = f"auto-verdict from job {job_id}: FAILED"
    else:
        detail = compute_ml_verdict_detail(metrics, criteria)
        raw_verdict = detail.verdict
        # INSUFFICIENT_DATA collapses to DISCARD for the ledger (the experiment
        # ran but did not produce enough data to keep). Surface the raw verdict
        # in the summary so the collapse is explicit, not silent.
        verdict = "KEEP" if raw_verdict == "KEEP" else "DISCARD"
        if raw_verdict == "INSUFFICIENT_DATA":
            decision_summary = f"auto-verdict from job {job_id}: DISCARD (insufficient_data)"
        else:
            decision_summary = f"auto-verdict from job {job_id}: {verdict}"
        if verdict != "KEEP":
            failing_rules = [
                dataclasses.asdict(o) for o in detail.rule_outcomes if o.outcome != "PASS"
            ]
    try:
        update_ml_research_experiment_metrics(
            store=store,
            worldview_id=worldview_id,
            job_id=job_id,
            status=job_status,
            val_ic=metrics.get("val_ic"),
            icir=metrics.get("icir"),
            hit_rate=metrics.get("hit_rate"),
            train_val_gap=metrics.get("train_val_gap"),
            verdict=verdict,
            decision_summary=decision_summary,
            ml_criteria=criteria,
            failing_rules=failing_rules,
        )
    except Exception as exc:  # noqa: BLE001 - verdict write-back is best-effort I/O
        logger.warning(
            "ml_research_verdict_writeback_failed",
            extra={"job_id": job_id, "worldview_id": worldview_id, "error": str(exc)},
        )


def _reattach_ml_worker(
    job_id: str, pid: int, phase: Literal["features", "features_load", "training"]
) -> None:
    """Reattach to an ML training subprocess that survived a server restart.

    Called as a daemon thread at startup for each (job_id, pid, phase) tuple
    returned by ``restore_into_memory``. Tails the job log from its current
    EOF so already-processed lines are not re-emitted, then finalises the job
    when the PID dies.

    ``phase`` is ``"features"`` or ``"features_load"`` (subprocess is building
    the feature cache) or ``"training"`` (subprocess is running ``ml train``).
    """
    job = _ml_jobs.get(job_id)
    if job is None:
        return
    if job.get("_reattach_active"):
        return
    job["_reattach_active"] = True

    def _persist(updates: dict) -> None:
        try:
            _get_job_store().update_meta(job_id, updates)
        except Exception as exc:  # noqa: BLE001
            logger.warning("job_store.update_meta failed for %s: %s", job_id, exc)

    log_path = _get_job_store().log_path(job_id)

    try:
        # On the DynamoDB backend ``log_path`` is None — there is no on-disk
        # log to tail. Skip the file-tail loop; the phase-finalisation block
        # below still inspects ``job["logs"]`` (pre-loaded by
        # ``restore_into_memory``) so reattach can still mark the job
        # complete/failed without touching the filesystem.
        if log_path is not None:
            # Wait briefly for the log file to appear in case the process just started
            while not log_path.is_file() and _is_pid_alive(pid):
                time.sleep(0.05)
                if job.get("status") == "cancelled":
                    return
            start_offset = log_path.stat().st_size if log_path.is_file() else 0
            if log_path.is_file():
                with open(log_path, "r", encoding="utf-8") as _tail:
                    _tail.seek(start_offset)
                    while _is_pid_alive(pid):
                        line = _tail.readline()
                        if line:
                            stripped = line.rstrip("\n")
                            if phase == "training":
                                _process_train_line(stripped, job, _persist)
                            else:
                                job["logs"].append(stripped)
                        else:
                            time.sleep(0.05)
                        if job.get("status") == "cancelled":
                            return
                    # Drain remaining lines after process exits
                    for line in _tail:
                        stripped = line.rstrip("\n")
                        if phase == "training":
                            _process_train_line(stripped, job, _persist)
                        else:
                            job["logs"].append(stripped)
                        if job.get("status") == "cancelled":
                            return

        if phase in ("features", "features_load"):
            combined_log = "\n".join(job["logs"])
            features_done = "--- features complete" in combined_log
            if features_done and log_path is None:
                # DynamoDB backend: features completed but we cannot pipe a
                # new training subprocess into a None log path. Surface a
                # clear status the user can act on instead of silently
                # remaining "running" or misclassifying as features_failed.
                job["status"] = "failed"
                job["phase"] = "training"
                job["error"] = (
                    "Cannot resume training after restart on cloud backend — "
                    "submit a new training request."
                )
                _persist(
                    {
                        "status": "failed",
                        "phase": "training",
                        "error": job["error"],
                    }
                )
            elif features_done:
                # Features succeeded — launch training now.
                job["phase"] = "training"
                _persist({"phase": "training"})
                train_start_offset = log_path.stat().st_size if log_path.is_file() else 0
                with open(log_path, "a") as _train_fd:
                    proc = subprocess.Popen(
                        [
                            _ML_PYTHON,
                            "-m",
                            "rivus.worker.ml_phase_entry",
                            "train",
                            job_id,
                        ],
                        stdout=_train_fd,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                        cwd=str(_REPO_ROOT_PATH),
                        env=_ml_subprocess_env(user_id=job.get("user_id")),
                    )
                job["pid"] = proc.pid
                _persist({"pid": proc.pid})

                with open(log_path, "r", encoding="utf-8") as _train_tail:
                    _train_tail.seek(train_start_offset)
                    while proc.poll() is None:
                        line = _train_tail.readline()
                        if line:
                            _process_train_line(line.rstrip("\n"), job, _persist)
                        else:
                            time.sleep(0.05)
                        if job.get("status") == "cancelled":
                            return
                    for line in _train_tail:
                        _process_train_line(line.rstrip("\n"), job, _persist)
                        if job.get("status") == "cancelled":
                            return

                proc.wait()
                if proc.returncode == 0:
                    job["status"] = "complete"
                    _invalidate_ml_model_caches()
                    _rebuild_model_index()
                    model_version = _parse_training_log(job["logs"])
                    if model_version:
                        job["model_version"] = model_version
                        _populate_job_from_diagnostics(job, model_version)
                    _persist(
                        {
                            "status": "complete",
                            "fold_diagnostics": job.get("fold_diagnostics"),
                            "target_stats": job.get("target_stats"),
                            "model_version": job.get("model_version"),
                            "val_ic": job.get("val_ic"),
                            "icir": job.get("icir"),
                            "hit_rate": job.get("hit_rate"),
                            "feature_importance": job.get("feature_importance") or [],
                        }
                    )
                else:
                    job["status"] = "failed"
                    _persist({"status": "failed"})
            else:
                # Features phase died without completing
                job["status"] = "failed"
                job["phase"] = "features_failed"
                _persist({"status": "failed", "phase": "features_failed"})

        else:
            # phase == "training"
            model_version = _parse_training_log(job["logs"])
            if model_version:
                job["status"] = "complete"
                job["model_version"] = model_version
                _invalidate_ml_model_caches()
                _rebuild_model_index()
                _populate_job_from_diagnostics(job, model_version)
                _persist(
                    {
                        "status": "complete",
                        "fold_diagnostics": job.get("fold_diagnostics"),
                        "target_stats": job.get("target_stats"),
                        "model_version": job.get("model_version"),
                        "val_ic": job.get("val_ic"),
                        "icir": job.get("icir"),
                        "hit_rate": job.get("hit_rate"),
                        "feature_importance": job.get("feature_importance") or [],
                    }
                )
            else:
                job["status"] = "failed"
                _persist({"status": "failed"})

    except Exception as exc:  # noqa: BLE001 — daemon thread; surface errors via job state
        if job.get("status") == "cancelled":
            return
        job["status"] = "failed"
        err_line = f"[error] reattach failed: {exc}"
        job["logs"].append(err_line)
        _persist({"status": "failed", "error": str(exc)})
    finally:
        if job.get("status") != "cancelled" and job.get("finished_at") is None:
            job["finished_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat() + "Z"
            _persist({"finished_at": job["finished_at"]})


class MLTrainRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # label_type is an optional legacy request field. start_date / end_date are
    # still accepted by the schema only so a caller that sends them gets the
    # actionable ADR-099 Rule 2(a) rejection from launch_ml_train (naming the
    # worldview as the training contract) rather than an opaque extra-field
    # error; the training window itself always comes from the worldview
    # (training_start/training_end, else is_period).
    label_type: Optional[str] = None
    lookback_bars: int
    universe: List[str] = Field(default_factory=list)
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    feature_source: Optional[str] = None
    alpha_signal_ids: Optional[List[str]] = None
    # ADR-031 §8.2 — user-authored code source refs. Each ml_feature ref points
    # at an immutable AlphaFamily-shaped source version; label_source_ref points
    # at an immutable ml_label source version. The trainer materializes them into
    # a user-scoped namespace (never the global family/target registry).
    feature_source_refs: Optional[List[str]] = None
    label_source_ref: Optional[str] = None
    worldview_id: str
    model_id: Optional[str] = None
    version: Optional[int] = Field(default=None, ge=1)
    name: Optional[str] = None
    # Declarative model architecture selection (ModelBackend registry). Required
    # at launch: launch_ml_train rejects a request that omits it (no silent
    # default). Optional here so the omitted case yields a 400 with the offered
    # set rather than a 422 shape error.
    model_backend: Optional[str] = None
    arch: Optional[str] = None
    arch_params: Optional[dict] = None
    arch_auto: Optional[bool] = None
    label_params: Optional[dict] = None
    splits: Optional[dict] = None
    run_labels_phase: bool = False
    experiment: Optional[bool] = False
    hypothesis: Optional[str] = None
    # No frequency-blind ceiling here: the usable maximum is derived from the
    # worldview's bar_frequency in the handler (_bounded_experiment_window_bounds).
    max_days: Optional[int] = Field(default=None, ge=1)
    alpha_pool_top_n: Optional[int] = Field(default=None, ge=1, le=2500)
    min_train_samples: Optional[int] = Field(default=None, ge=50, le=5000)
    lgb_n_estimators: Optional[int] = Field(default=None, ge=20, le=500)
    lgb_learning_rate: Optional[float] = Field(default=None, gt=0.0, le=0.3)
    lgb_max_depth: Optional[int] = Field(default=None, ge=2, le=12)
    lgb_num_leaves: Optional[int] = Field(default=None, ge=4, le=255)
    lgb_feature_fraction: Optional[float] = Field(default=None, gt=0.0, le=1.0)
    lgb_bagging_fraction: Optional[float] = Field(default=None, gt=0.0, le=1.0)
    lgb_lambda_l1: Optional[float] = Field(default=None, ge=0.0, le=10.0)
    lgb_lambda_l2: Optional[float] = Field(default=None, ge=0.0, le=10.0)
    n_seeds: Optional[int] = Field(default=None, ge=1, le=3)
    feature_selection_enabled: Optional[bool] = None
    feature_selection_top_k: Optional[int] = Field(default=None, ge=5, le=500)
    feature_normalization: Optional[str] = None
    feature_normalization_clip: Optional[float] = Field(default=None, gt=0.0, le=20.0)
    cs_rank_normalize_features: Optional[bool] = None
    sample_weighting: Optional[str] = None

    @field_validator("model_backend")
    @classmethod
    def _validate_model_backend(cls, value: Optional[str]) -> Optional[str]:
        """Reject unknown backends loud, with the valid set (spec AC2).

        Resolution goes through the ModelBackend registry so the accepted set is
        the single source of truth — no duplicated allowlist here.
        """
        if value is None:
            return None
        from flow_framework.v3.ml.models.model_backend import ModelBackend

        return ModelBackend.resolve(value).value

    @field_validator("label_type", mode="before")
    @classmethod
    def _validate_label_type(cls, v: Optional[str]) -> Optional[str]:
        """Reject unknown label types at request-parse time (spec AC1).

        None stays allowed — launch_ml_train falls back to the worldview's
        ml_label_type or the global default. Import the single source of
        truth; never duplicate the allowlist.
        """
        if v is None:
            return None
        from flow_framework.v3.ml.label_types import _VALID_LABEL_TYPES  # noqa: PLC0415

        all_valid = _VALID_LABEL_TYPES | set(_UI_LABEL_TYPE_MAP.keys())
        if v not in all_valid:
            raise ValueError(f"Unknown label_type {v!r}. Valid: {sorted(all_valid)}")
        return v


def _make_ml_job_id(model_id: Optional[str], version: Optional[int]) -> str:
    """Return a human-readable job id for an ML training run.

    Named runs:   ``{slug}-v{version}``  e.g. "ml-csm-v6-v1"
    Unnamed runs: ``train-{yyyymmdd}-{hex4}``  e.g. "train-20260516-a7b3"
    """
    if model_id and version is not None:
        slug = re.sub(r"[^a-z0-9]+", "-", model_id.lower()).strip("-")[:56]
        return f"{slug}-v{version}"
    date_str = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d")
    return f"train-{date_str}-{uuid.uuid4().hex[:4]}"


# Map UI label type aliases to (backend_label_type, horizon_bars_override).
# The UI uses descriptive names like "fwd_ret_48h"; the ML framework uses
# "log_return" with a label_horizon_bars. sign→binary, quintile→cs_rank.
_UI_LABEL_TYPE_MAP: dict = {
    "fwd_ret_24h": ("log_return", 24),
    "fwd_ret_48h": ("log_return", 48),
    "fwd_ret_168h": ("log_return", 168),
    "sign": ("binary", None),
    "quintile": ("cs_rank", None),
}


@app.get("/api/system/config-status")
async def get_system_config_status() -> dict[str, Any]:
    """Report deployment-time worker / storage configuration (spec AC 1).

    Lets the UI preflight Launch / autoresearch flows instead of surfacing a
    503 only after submission. Reflects whether the ``COMPUTE_WORKER_URL``,
    ``TRADING_WORKER_URL``, and ``RIVUS_S3_BUCKET`` env vars are set to a
    non-whitespace value. ``ENGINE_WORKER_URL`` is accepted as a legacy alias
    during the rename window.

    Intentionally unauthenticated — it surfaces deployment state, not user
    data.
    """
    return {
        "compute_worker_configured": _is_env_var_configured("COMPUTE_WORKER_URL"),
        "trading_worker_configured": (
            _is_env_var_configured("TRADING_WORKER_URL")
            or _is_env_var_configured("ENGINE_WORKER_URL")
        ),
        "s3_bucket_configured": _is_env_var_configured("RIVUS_S3_BUCKET"),
    }


@dataclass(frozen=True)
class _MlEligibilityCandidates:
    """Result of the shared instrument-eligibility filter used by both
    ``_build_scoped_ml_training_readiness`` and ``_shared_ml_coverage_diagnostics``.

    ``universe_candidates`` and ``compute_candidates`` are the widened sets
    those two functions have always used — see the ``*_fallback_used`` flags
    below for when the widening actually triggered.
    """

    universe_candidates: list[dict[str, Any]]
    compute_candidates: list[dict[str, Any]]
    hourly_fallback_used: bool
    active_fallback_used: bool
    # Instruments the `min_required_end` recency floor removed. Recorded so the
    # caller can DISCLOSE the narrowing: this filter runs before the
    # `excluded_subset_ids` pass, so an instrument dropped here is invisible to
    # every other warning, and `hourly_fallback_used`'s warning is suppressed on
    # non-1h worldviews — leaving an unlabelled gap between the reported
    # instrument list and `checked_instruments` as the only trace.
    stale_bar_excluded_ids: tuple[str, ...]


def _stale_bar_exclusion_warning(
    *,
    excluded_ids: tuple[str, ...],
    total_instruments: int,
    min_required_end: datetime.date,
    scope_label: str,
) -> str:
    """The one disclosure message for instruments dropped by the recency floor.

    Single source so both callers of :func:`_ml_eligibility_candidates` — the
    readiness suggestion path and the coverage-diagnostics path — cannot drift,
    and so one test covers both. Callers differ only in ``scope_label``.

    Deliberately NOT gated on worldview frequency, unlike the neighbouring
    hourly-fallback warning: the recency floor (``bar_end >= min_required_end``)
    runs before every other warning in these functions can observe an
    instrument, so a drop it causes is otherwise invisible — and because the
    floor is relative to ``today``, an instrument leaves the eligible set as the
    calendar advances, with no commit and no data change.

    Scope caveat, stated plainly because the surrounding ``warnings`` contract
    (see :func:`_shared_ml_coverage_diagnostics`) describes issues "that would
    cause training to fail": this one may fire when training would still
    SUCCEED. The launch path does not apply this exclusion (ADR-099 Rule 2(b) —
    it validates the declared universe against reality instead), so this warning
    reports that the DIAGNOSTIC scope was narrowed, not that a launch is doomed.
    Do not read it as a training blocker.
    """
    excluded_count = len(excluded_ids)
    return (
        f"{excluded_count} of {total_instruments} instrument(s) were excluded from "
        f"{scope_label} because their bars end before the "
        f"{min_required_end.isoformat()} recency floor: {', '.join(excluded_ids)}. "
        "Coverage figures and the suggested training window describe only the "
        f"remaining {total_instruments - excluded_count}."
    )


def _ml_eligibility_candidates(
    instruments: list[dict[str, Any]],
    *,
    oos_cutoff: datetime.date,
    min_required_end: datetime.date,
) -> _MlEligibilityCandidates:
    """Filter ``instruments`` down to the ML-training-eligible candidate sets.

    Behavior-preserving extraction of logic duplicated (near-verbatim) between
    ``_build_scoped_ml_training_readiness`` and ``_shared_ml_coverage_diagnostics``.
    The ``hourly or [...]`` and ``active_candidates or universe_candidates``
    widening fallbacks are load-bearing (daily-bar worldviews always have
    ``hourly == []``) and are retained exactly as both call sites already
    behaved — only the fallback-triggered flags are new, so callers can emit
    a warning without changing which instruments end up in the candidate set.

    ``oos_cutoff`` / ``min_required_end`` are ``datetime.date`` values computed
    by the caller (both callers already derive these from ``today`` the same
    way) so this helper stays a pure filter with no clock access of its own.
    """
    import datetime as _dt
    from datetime import date as _date

    hourly = [
        i
        for i in instruments
        if "1h" in i["timeframes"] and _date.fromisoformat(i["bar_end"]) >= min_required_end
    ]
    universe_candidates = hourly or [
        i for i in instruments if _date.fromisoformat(i["bar_end"]) >= min_required_end
    ]
    active_candidates = [
        i
        for i in universe_candidates
        if _date.fromisoformat(i["bar_end"])
        >= oos_cutoff - _dt.timedelta(days=_ACTIVE_INSTRUMENT_GRACE_DAYS)
        and _date.fromisoformat(i["bar_start"]) < oos_cutoff
    ]
    compute_candidates = active_candidates or universe_candidates
    # Derived from the recency predicate DIRECTLY, never as a set difference
    # against `universe_candidates`. When any instrument carries "1h",
    # `universe_candidates` collapses to `hourly` alone, so a set difference
    # would report every fresh 1d-only instrument as stale — a mixed-timeframe
    # worldview (1h crypto beside 1d equities) is exactly the case this
    # machinery exists for, and mislabelling it sends the operator hunting a
    # staleness problem that does not exist. Frequency-driven narrowing has its
    # own warning (`hourly_fallback_used`); this field means stale bars only.
    stale_bar_excluded_ids = tuple(
        sorted(
            str(i["id"])
            for i in instruments
            if _date.fromisoformat(i["bar_end"]) < min_required_end
        )
    )
    return _MlEligibilityCandidates(
        universe_candidates=universe_candidates,
        compute_candidates=compute_candidates,
        hourly_fallback_used=(not hourly) and bool(universe_candidates),
        active_fallback_used=(not active_candidates) and bool(universe_candidates),
        stale_bar_excluded_ids=stale_bar_excluded_ids,
    )


def _ml_readiness_full_catalog_scope(*, backend: "StorageBackend") -> tuple[BarScopeKey, ...]:
    """Every ``(instrument, frequency)`` pair the bar cold store actually holds.

    The widest scope a caller may legitimately ask for. It is built EXPLICITLY,
    from a listing this function performs itself — a caller choosing a wide scope,
    not a scope-blind corpus scan. Costs one cached listing and zero content reads.

    Consults the raw ``bar/`` parquet listing only when NO consolidated shard
    exists at all (the pre-consolidation storage layout), mirroring the two real
    layouts a bar cache can be in.
    """
    discovered = discover_consolidated_shard_instruments(backend)
    if discovered:
        return tuple(
            BarScopeKey(instrument_id=iid, frequency=tf)
            for iid in sorted(discovered)
            for tf in discovered[iid]
        )
    raw = discover_raw_parquet_coverage(backend)
    return tuple(
        BarScopeKey(instrument_id=iid, frequency=tf)
        for iid in sorted(raw)
        for tf in sorted(raw[iid])
    )


def _ml_readiness_worldview_scope(
    worldview_id: str, user_id: Optional[str], *, backend: "StorageBackend"
) -> tuple[BarScopeKey, ...]:
    """Scope for one worldview: its COVERED universe at its OWN ``bar_frequency``.

    Composes ``resolve_worldview_readiness_dispositions`` (ADR-133) instead of
    re-deriving the universe -> fetch-id -> coverage join, feeding it
    ``scanned_instrument_ids`` sourced from the FREE listing (filenames only)
    rather than from a completed expensive scan.

    Degrades to the full-catalog scope when the worldview cannot be identified (no
    active user, or no such worldview for that user) — the same graceful
    degradation ``_filter_readiness_for_worldview`` already applies downstream,
    where the accompanying warning is emitted.
    """
    if not user_id:
        return _ml_readiness_full_catalog_scope(backend=backend)
    wvs = _worldview_store.load_worldviews(user_id=user_id)
    wv = next((w for w in wvs if w.get("id") == worldview_id), None)
    if wv is None:
        return _ml_readiness_full_catalog_scope(backend=backend)
    universe = [str(i) for i in (wv.get("universe") or []) if str(i).strip()]
    frequency = str(wv.get("bar_frequency") or "").strip()
    if not universe or not frequency:
        return ()
    discovered = discover_consolidated_shard_instruments(backend)
    scanned_ids = {iid for iid, tfs in discovered.items() if frequency in tfs}
    if not discovered:
        raw = discover_raw_parquet_coverage(backend)
        scanned_ids = {iid for iid, tf_map in raw.items() if frequency in tf_map}
    dispositions = resolve_worldview_readiness_dispositions(
        universe,
        frequency,
        scanned_ids,
        resolver=resolve_fetch_instrument_ids,
    )
    return tuple(
        BarScopeKey(instrument_id=str(d.fetch_instrument_id), frequency=frequency)
        for d in dispositions
        if d.status is MlReadinessDispositionStatus.COVERED
    )


def _build_scoped_ml_training_readiness(
    scope: tuple[BarScopeKey, ...], *, backend: "StorageBackend"
) -> dict[str, Any]:
    """Assemble the ML readiness payload for EXACTLY ``scope`` (sync).

    Named boundary adapter — the one place this path shapes a ``dict[str, Any]``:
    a typed ``MLPreflightVerdict`` goes in, the existing wire payload comes out.
    Coverage itself is derived by ``rivus.ml_launch_preflight`` from the real
    cold-store shard listing plus real shard content (ADR-158) — never from
    ``bar/consolidated/_manifest.json``, and never estimated.

    Cost is ``O(len(scope))``: the scope is an INPUT to the derivation, never a
    filter applied to a corpus-wide result. That is the invariant that keeps this
    endpoint under its client timeout, so there is deliberately no scope-free
    entry point here for a future caller to reach for.

    Excludes ``compute_worker_configured`` — the endpoint recomputes that flag per
    request so a cached scan never masks a just-changed worker config.

    Returns: instruments, alpha_pool_available, alpha_count, suggested,
    available_backends, valid_label_types, warnings.
    """
    from datetime import date as _date

    verdict = MLLaunchPreflight(backend).assess(
        MLPreflightRequest(scope=scope, precision=CoveragePrecision.EXACT_TIMESTAMP)
    )
    warnings: list[str] = list(verdict.warnings)

    # {instrument_id: {frequency: {"start": date, "end": date}}}
    #
    # Kept keyed by (iid, tf) rather than merged into one instrument-level
    # min/max (RV-bar-manifest-stale-rebuild-9d4c): merging ACROSS DIFFERENT
    # timeframes would reintroduce the gap-blind-envelope bug — two timeframes
    # with disjoint already-trimmed coverage windows would silently union into a
    # span NEITHER timeframe actually supports. Guarded by
    # test_cross_timeframe_union_does_not_reintroduce_gap_blind_envelope.
    per_tf_coverage: dict[str, dict[str, dict[str, _date]]] = {}
    for coverage in verdict.coverages:
        if coverage.bar_start is None or coverage.bar_end is None:
            continue
        per_tf_coverage.setdefault(coverage.instrument_id, {})[coverage.frequency] = {
            "start": coverage.bar_start,
            "end": coverage.bar_end,
        }

    # Collapse per-timeframe coverage to one row per instrument: bar_start/
    # bar_end come from the SINGLE timeframe with the widest span (never a
    # cross-timeframe union — see the comment above).
    #
    # ``timeframes`` is filtered down to only those timeframes whose OWN
    # coverage window actually contains [bar_start, bar_end] — reporting the
    # full union here would relocate rather than remove the gap-blind-envelope
    # bug: a downstream eligibility check like
    # ``"1h" in i["timeframes"] and bar_end >= min_required_end`` would then
    # pass using a bound that "1h" itself may not support.
    instruments_out = []
    for iid, tf_map in sorted(per_tf_coverage.items()):
        best_tf = max(tf_map, key=lambda t: tf_map[t]["end"] - tf_map[t]["start"])
        best_bounds = tf_map[best_tf]
        eligible_timeframes = []
        for tf, bounds in tf_map.items():
            if bounds["start"] <= best_bounds["start"] and bounds["end"] >= best_bounds["end"]:
                eligible_timeframes.append(tf)
            else:
                # This timeframe's own coverage window does not span
                # [bar_start, bar_end]. Dropping it from `timeframes` silently
                # would be the gap-blind-envelope bug relocated one level down,
                # so make the drop explicit.
                warnings.append(
                    f"{iid}: timeframe {tf!r} dropped from reported timeframes "
                    f"(covers {bounds['start'].isoformat()}..{bounds['end'].isoformat()}, "
                    f"which does not span the reported bar_start/bar_end "
                    f"{best_bounds['start'].isoformat()}..{best_bounds['end'].isoformat()} "
                    f"from {best_tf!r})"
                )
        instruments_out.append(
            {
                "id": iid,
                "bar_start": best_bounds["start"].isoformat(),
                "bar_end": best_bounds["end"].isoformat(),
                "timeframes": sorted(eligible_timeframes),
            }
        )

    if not instruments_out:
        warnings.append("No bar data found in cache — populate the bar cache first")

    # --- alpha pool status: count accepted entries from the shared alpha pool file ---
    alpha_count = 0
    alpha_pool_available = False
    pool_data = _load_alpha_pool()
    if pool_data:
        alpha_count = sum(
            1
            for e in pool_data.get("alpha_pool", [])
            if isinstance(e, dict) and e.get("pool_status") == "accepted"
        )
        alpha_pool_available = alpha_count > 0

    # --- build suggested config ---
    # Pick the best-coverage universe: instruments with 1h bars that individually
    # span at least 365 days ending before the OOS cutoff. Taking the intersection
    # of ALL instruments would silently break when one outlier has a narrow or
    # non-overlapping window (e.g. a newly-added instrument with only 3 months of
    # bars collapses common_start > common_end -> suggested=None).
    suggested = None
    if instruments_out:
        import datetime as _dt

        today = _dt.date.today()
        oos_cutoff = today - _dt.timedelta(days=180)

        # Instruments that have 1h bars and reach at least 1 year before the OOS cutoff.
        # NOTE: the "1h" check below is frequency-blind (every worldview is filtered
        # against 1h regardless of its own bar_frequency) — a known, out-of-scope
        # defect flagged in ADR-133; do not fix inline here.
        min_required_end = oos_cutoff - _dt.timedelta(days=365)
        eligibility = _ml_eligibility_candidates(
            instruments_out, oos_cutoff=oos_cutoff, min_required_end=min_required_end
        )
        universe_candidates = eligibility.universe_candidates

        if universe_candidates:
            # Restrict to instruments active near the OOS cutoff to prevent stale
            # (bar_end=2024-12-31) or newly-listed (bar_start=2025-01-01) instruments
            # from producing an inverted intersection window. "Active" means:
            #   - bar_end >= oos_cutoff - 90d  (not expired more than 90 days ago)
            #   - bar_start < oos_cutoff        (existed before the OOS period)
            compute_candidates = eligibility.compute_candidates
            if eligibility.stale_bar_excluded_ids:
                warnings.append(
                    _stale_bar_exclusion_warning(
                        excluded_ids=eligibility.stale_bar_excluded_ids,
                        total_instruments=len(instruments_out),
                        min_required_end=min_required_end,
                        scope_label="the suggested training universe",
                    )
                )
            if eligibility.hourly_fallback_used:
                warnings.append(
                    "No 1h-timeframe instruments meet the coverage floor for the "
                    "suggested training universe — widened to all timeframes."
                )
            if eligibility.active_fallback_used:
                warnings.append(
                    "No instruments are active near the OOS cutoff for the suggested "
                    "training universe — widened to the full coverage-qualifying set."
                )

            common_start = max(_date.fromisoformat(i["bar_start"]) for i in compute_candidates)
            common_end = min(_date.fromisoformat(i["bar_end"]) for i in compute_candidates)
            if common_start >= common_end:
                warnings.append(
                    f"No overlapping bar coverage across instruments: "
                    f"earliest common start ({common_start}) is at or after "
                    f"latest common end ({common_end}). "
                    "Ensure all instruments in the universe have overlapping bar date ranges."
                )
            else:
                # Leave at least 6 months of OOS; use up to 2 years of IS
                train_end = min(common_end, oos_cutoff)
                train_start = max(common_start, train_end - _dt.timedelta(days=730))

                if train_start < train_end:
                    window_days = (train_end - train_start).days
                    suggested = {
                        "universe": [i["id"] for i in compute_candidates[:10]],
                        "start_date": train_start.isoformat(),
                        "end_date": train_end.isoformat(),
                        "train_start": train_start.isoformat(),
                        "train_end": train_end.isoformat(),
                        "label_type": _ML_DEFAULT_LABEL_TYPE,
                        "lookback_bars": _ML_DEFAULT_LOOKBACK_BARS,
                    }
                    if window_days < 365:
                        warnings.append(
                            f"Training window is only {window_days} days "
                            f"({train_start} – {train_end}). "
                            "Recommended minimum is 730 days (2 years) for reliable IS/OOS split."
                        )
                    if alpha_pool_available:
                        suggested["feature_source"] = FEATURE_SOURCE_ALPHA_POOL
                        suggested["note"] = (
                            f"alpha_pool adds {alpha_count} accepted signal(s) on top of "
                            "standard FeatureFamily features — bar cache still required"
                        )
                else:
                    warnings.append(
                        f"Bar cache window too narrow: {common_start} – {common_end}. "
                        "Need at least 2 years for a reliable IS/OOS split."
                    )
        else:
            warnings.append(
                "No instruments with sufficient bar coverage found. "
                "Need at least 1 year of 1h bars ending before the OOS cutoff."
            )

    from flow_framework.v3.ml.label_types import _VALID_LABEL_TYPES  # noqa: PLC0415

    return {
        "instruments": instruments_out,
        "alpha_pool_available": alpha_pool_available,
        "alpha_count": alpha_count,
        "suggested": suggested,
        "available_backends": _ml_available_backends_payload(),
        "valid_label_types": sorted(_VALID_LABEL_TYPES | set(_UI_LABEL_TYPE_MAP.keys())),
        "warnings": warnings,
    }


def _scoped_ml_training_readiness_scan(
    worldview_id: Optional[str], user_id: Optional[str]
) -> dict[str, Any]:
    """Resolve the request's bar scope FIRST, then assess exactly that scope.

    Scope-first is the whole point: a worldview-scoped request pays for its own
    universe (17-50 pairs), not for all ~205 catalog pairs. A request with no
    worldview explicitly asks for the full-catalog scope and is charged for it.
    """
    try:
        from flow_framework.v3.paths import get_storage_backend

        backend = get_storage_backend()
    except Exception:  # noqa: BLE001 - readiness degrades on a storage-config failure
        return {
            "instruments": [],
            "alpha_pool_available": False,
            "alpha_count": 0,
            "suggested": None,
            "warnings": ["bar cache not accessible"],
        }
    try:
        scope = (
            _ml_readiness_worldview_scope(worldview_id, user_id, backend=backend)
            if worldview_id
            else _ml_readiness_full_catalog_scope(backend=backend)
        )
    except Exception as exc:  # noqa: BLE001 - readiness degrades on a storage outage
        logger.warning("Failed to list bar shards for readiness scope: %s", exc)
        return {
            "instruments": [],
            "alpha_pool_available": False,
            "alpha_count": 0,
            "suggested": None,
            "warnings": [f"Bar cache not accessible ({exc})"],
        }
    return _build_scoped_ml_training_readiness(scope, backend=backend)


def _ml_launch_bar_coverage(
    prefixed_instruments: Sequence[str], frequency: str
) -> dict[str, tuple[datetime.date, datetime.date]]:
    """Real bar coverage for EXACTLY the launch universe at EXACTLY ``frequency``.

    The launch gate evaluates its coverage report at the worldview's
    ``bar_frequency`` (``check_ml_training_bar_coverage``), so coverage is measured
    at that same frequency. Scoping at a different frequency than the report is
    evaluated at would be a silent mismatch — the predecessor collapsed across ALL
    of an instrument's timeframes and reported the widest span, which could pass a
    launch on 1d history that 1h training would then fail to hydrate.

    Uncached by design: a launch must see current reality, which is affordable now
    that the cost is O(universe) rather than O(catalog).
    """
    from flow_framework.v3.paths import get_storage_backend

    verdict = MLLaunchPreflight(get_storage_backend()).assess(
        MLPreflightRequest(
            scope=tuple(
                BarScopeKey(instrument_id=pid, frequency=frequency) for pid in prefixed_instruments
            ),
            precision=CoveragePrecision.EXACT_TIMESTAMP,
        )
    )
    return {
        c.instrument_id: (c.bar_start, c.bar_end)
        for c in verdict.coverages
        if c.bar_start is not None and c.bar_end is not None
    }


def _ml_available_backends_payload() -> list[dict[str, Any]]:
    """List registered ML model backends with their tunable hyperparameters.

    Sourced from the ModelBackend registry so the setup surface advertises model
    selection declaratively — callers pick a ``backend`` and its hyperparameters
    from data, not from a hardcoded list. Feeds the ``get_ml_training_setup`` MCP
    tool (spec AC2).
    """
    from flow_framework.v3.ml.models.backend_registry import available_backends

    return [spec.to_dict() for spec in available_backends()]


def _shared_ml_coverage_diagnostics(
    instruments: list[dict[str, Any]],
    *,
    worldview_id: str,
    worldview_train_start: str | None = None,
    worldview_train_end: str | None = None,
    worldview_frequency: str | None = None,
    recommended_window_days: int = 730,
) -> dict[str, Any]:
    """Summarize the shared training window across worldview instruments.

    Returns the clamped training window plus the instrument ids responsible for
    the latest shared start / earliest shared end so callers can surface an
    actionable message instead of a generic "too short" warning.

    ``worldview_frequency`` gates the hourly-fallback warning: the "1h" check
    inside ``_ml_eligibility_candidates`` is frequency-blind by design (it
    checks every instrument's timeframes against the literal string "1h"
    regardless of this worldview's own bar frequency), so daily-bar worldviews
    always trigger that fallback. Without the gate, every non-1h worldview
    would carry a permanent "no 1h instruments" warning even when fully
    healthy — undermining the MCP contract that ``warnings`` names issues that
    would cause training to fail (``rivus/mcp/tools_ml.py``). Passing ``None``
    (the caller's own worldview_frequency is unknown/unavailable) suppresses
    the warning rather than guessing.
    """
    import datetime as _dt
    from datetime import date as _date

    from flow_framework.v3.ml.constant import (  # noqa: PLC0415
        MIN_TRAINING_WINDOW_COVERAGE_DAYS,
    )

    if not instruments:
        return {
            "eligible_instruments": [],
            "window_days": None,
            "train_start": None,
            "train_end": None,
            "latest_start_instruments": [],
            "earliest_end_instruments": [],
            "warnings": [],
        }

    today = _date.today()
    oos_cutoff = today - _dt.timedelta(days=180)
    min_required_end = oos_cutoff - _dt.timedelta(days=365)

    # NOTE: the "1h" check inside _ml_eligibility_candidates is frequency-blind
    # (every worldview is filtered against 1h regardless of its own
    # bar_frequency) — a known, out-of-scope defect flagged in ADR-133; the
    # candidate-set widening itself is not fixed inline here, only the
    # resulting warning is gated below on worldview_frequency == "1h" so a
    # daily-bar worldview does not carry a permanent false "no 1h instruments"
    # warning.
    eligibility = _ml_eligibility_candidates(
        instruments, oos_cutoff=oos_cutoff, min_required_end=min_required_end
    )
    universe_candidates = eligibility.universe_candidates
    if not universe_candidates:
        return {
            "eligible_instruments": [],
            "window_days": None,
            "train_start": None,
            "train_end": None,
            "latest_start_instruments": [],
            "earliest_end_instruments": [],
            "warnings": [
                "No instruments with sufficient bar coverage found in this worldview's universe."
            ],
        }

    fallback_warnings: list[str] = []
    if eligibility.stale_bar_excluded_ids:
        fallback_warnings.append(
            _stale_bar_exclusion_warning(
                excluded_ids=eligibility.stale_bar_excluded_ids,
                total_instruments=len(instruments),
                min_required_end=min_required_end,
                scope_label=f"ML coverage checking for worldview '{worldview_id}'",
            )
        )
    if eligibility.hourly_fallback_used and worldview_frequency == "1h":
        fallback_warnings.append(
            "No 1h-timeframe instruments meet the coverage floor for worldview "
            f"'{worldview_id}' — widened to all timeframes."
        )
    if eligibility.active_fallback_used:
        fallback_warnings.append(
            f"No instruments are active near the OOS cutoff for worldview '{worldview_id}' "
            "— widened to the full coverage-qualifying set."
        )
    compute_candidates = eligibility.compute_candidates
    excluded_subset_ids: list[str] = []
    if worldview_train_start is not None and worldview_train_end is not None:
        worldview_start = _date.fromisoformat(worldview_train_start)
        worldview_end = min(_date.fromisoformat(worldview_train_end), oos_cutoff)
        launchable_subset: list[dict[str, Any]] = []
        excluded_subset_ids = []
        for item in compute_candidates:
            instrument_id = str(item["id"])
            instrument_start = max(_date.fromisoformat(str(item["bar_start"])), worldview_start)
            instrument_end = min(_date.fromisoformat(str(item["bar_end"])), worldview_end)
            if (instrument_end - instrument_start).days >= MIN_TRAINING_WINDOW_COVERAGE_DAYS:
                launchable_subset.append(item)
            else:
                excluded_subset_ids.append(instrument_id)
        if launchable_subset:
            compute_candidates = launchable_subset

    start_by_id = {
        str(item["id"]): _date.fromisoformat(str(item["bar_start"])) for item in compute_candidates
    }
    end_by_id = {
        str(item["id"]): _date.fromisoformat(str(item["bar_end"])) for item in compute_candidates
    }
    common_start = max(start_by_id.values())
    common_end = min(end_by_id.values())
    latest_start_instruments = sorted(
        instrument_id for instrument_id, start in start_by_id.items() if start == common_start
    )
    earliest_end_instruments = sorted(
        instrument_id for instrument_id, end in end_by_id.items() if end == common_end
    )

    warnings: list[str] = list(fallback_warnings)
    if excluded_subset_ids and len(compute_candidates) < len(eligibility.compute_candidates):
        warnings.append(
            "Excluded instrument(s) from ML readiness subset because their real bar "
            "coverage does not provide at least "
            f"{MIN_TRAINING_WINDOW_COVERAGE_DAYS} trainable days inside worldview "
            f"'{worldview_id}' training window: {', '.join(sorted(excluded_subset_ids))}"
        )
    if common_start >= common_end:
        warnings.append(
            f"No overlapping bar coverage across instruments: earliest common start "
            f"({common_start}) is at or after latest common end ({common_end}). "
            "Ensure all instruments in the universe have overlapping bar date ranges."
        )
        return {
            "eligible_instruments": compute_candidates,
            "window_days": None,
            "train_start": None,
            "train_end": None,
            "latest_start_instruments": latest_start_instruments,
            "earliest_end_instruments": earliest_end_instruments,
            "warnings": warnings,
        }

    auto_train_end = min(common_end, oos_cutoff)
    auto_train_start = max(
        common_start, auto_train_end - _dt.timedelta(days=recommended_window_days)
    )
    train_start = common_start if worldview_train_start is not None else auto_train_start
    train_end = auto_train_end
    if worldview_train_start is not None:
        train_start = max(train_start, _date.fromisoformat(worldview_train_start))
    if worldview_train_end is not None:
        train_end = min(train_end, _date.fromisoformat(worldview_train_end), auto_train_end)

    window_days = (train_end - train_start).days if train_start < train_end else None
    if window_days is not None and window_days < 365:
        warnings.append(
            f"Training window is only {window_days} days ({train_start} – {train_end}) "
            f"for worldview '{worldview_id}'. Recommended minimum is 730 days (2 years) "
            f"for reliable IS/OOS split. latest-start instrument(s): "
            f"{', '.join(latest_start_instruments)}"
        )

    return {
        "eligible_instruments": compute_candidates,
        "window_days": window_days,
        "train_start": train_start,
        "train_end": train_end,
        "latest_start_instruments": latest_start_instruments,
        "earliest_end_instruments": earliest_end_instruments,
        "warnings": warnings,
    }


def _filter_readiness_for_worldview(
    scan: dict[str, Any],
    worldview_id: str,
    user_id: Optional[str] = None,
) -> dict[str, Any]:
    """Filter a cached readiness scan to a specific worldview's universe.

    The bar-cache scan (``scan``) is globally cached and expensive to recompute.
    This function runs per-request to apply worldview-specific filtering without
    mutating the cached result.

    Behaviour:
    - Loads worldviews (cheap, cached separately) and finds the worldview by id.
    - If the worldview is not found, returns ``scan`` unmodified so the endpoint
      degrades gracefully.
    - Filters ``instruments`` to those whose id is in the worldview's universe.
    - Recomputes ``suggested`` from the filtered instrument set (applying the
      active-candidates logic from ``_build_scoped_ml_training_readiness``).
    - If the worldview has an ``is_period``, exposes validation/OOS metadata
      for the UI. Launch-time training dates still come from the worldview
      itself, not from readiness payload fields or request overrides.

    Never mutates the cached ``scan`` dict — always returns a new dict.

    ``user_id`` must be supplied by callers that want worldview-specific
    filtering; otherwise the cached global scan is returned unchanged.
    """
    import datetime as _dt
    from datetime import date as _date

    if not user_id:
        return {
            **scan,
            "warnings": list(scan.get("warnings") or [])
            + [f"Worldview '{worldview_id}' was not filtered because no active user was supplied."],
        }
    wvs = _worldview_store.load_worldviews(user_id=user_id)
    wv = next((w for w in wvs if w.get("id") == worldview_id), None)
    if wv is None:
        return {
            **scan,
            "warnings": list(scan.get("warnings") or [])
            + [
                f"Worldview '{worldview_id}' was not found for the active user — "
                "returning global bar coverage."
            ],
        }

    universe = [str(i) for i in (wv.get("universe") or []) if str(i).strip()]
    worldview_frequency = str(wv.get("bar_frequency") or "").strip()
    scanned_ids = {i["id"] for i in scan["instruments"]}
    universe_resolution_warnings: list[str] = []
    if not universe:
        filtered_instruments: list[dict[str, Any]] = []
        universe_resolution_warnings.append(
            f"Worldview '{worldview_id}' declares an empty universe — "
            "add instruments in the Worldviews panel."
        )
    elif not worldview_frequency:
        filtered_instruments = []
        universe_resolution_warnings.append(
            f"Worldview '{worldview_id}' has no bar_frequency configured — "
            "cannot resolve instruments."
        )
    else:
        dispositions = resolve_worldview_readiness_dispositions(
            universe,
            worldview_frequency,
            scanned_ids,
            resolver=resolve_fetch_instrument_ids,
        )
        covered_fetch_ids = {
            d.fetch_instrument_id
            for d in dispositions
            if d.status is MlReadinessDispositionStatus.COVERED
        }
        filtered_instruments = [i for i in scan["instruments"] if i["id"] in covered_fetch_ids]
        unresolvable = sorted(
            d.canonical_id
            for d in dispositions
            if d.status is MlReadinessDispositionStatus.UNRESOLVABLE
        )
        no_bars = sorted(
            d.canonical_id for d in dispositions if d.status is MlReadinessDispositionStatus.NO_BARS
        )
        if unresolvable:
            universe_resolution_warnings.append(
                f"Worldview '{worldview_id}' has instrument(s) that cannot be resolved "
                f"to a data client at {worldview_frequency}: {', '.join(unresolvable)}."
            )
        if no_bars:
            universe_resolution_warnings.append(
                f"Worldview '{worldview_id}' has instrument(s) that resolved but have "
                f"no bar-cache coverage at {worldview_frequency}: {', '.join(no_bars)}."
            )
    worldview_alpha_entries: list[dict[str, Any]] = []
    try:
        worldview_alpha_entries = [
            entry
            for entry in _ml_accepted_pool_entries_for_worldview(worldview_id, top_n=None)
            if isinstance(entry, dict) and entry.get("signal_store_path")
        ]
    except Exception as exc:  # noqa: BLE001 - readiness should degrade, not fail
        logger.warning(
            "ml_readiness_worldview_alpha_pool_scan_failed",
            extra={"worldview_id": worldview_id, "error": str(exc)},
        )
    worldview_alpha_ids = [
        str(entry.get("alpha_id") or entry.get("id") or "")
        for entry in worldview_alpha_entries
        if str(entry.get("alpha_id") or entry.get("id") or "").strip()
    ]
    worldview_alpha_count = len(worldview_alpha_ids)

    # Recompute suggested from the filtered instrument set.
    suggested: dict[str, Any] | None = None
    # Worldview-scoped readiness must not inherit a global intersection warning
    # computed for unrelated instruments. Preserve global warnings only when the
    # global scan itself found no instruments at all (e.g. storage unavailable).
    warnings: list[str] = list(scan.get("warnings") or []) if not scan.get("instruments") else []
    warnings.extend(universe_resolution_warnings)
    ml_feature_store = _MlFeatureStoreReadinessPayload(status="unknown", blocking=False)

    if filtered_instruments:
        coverage = _shared_ml_coverage_diagnostics(
            filtered_instruments,
            worldview_id=worldview_id,
            worldview_train_start=wv.get("training_start"),
            worldview_train_end=wv.get("training_end"),
            worldview_frequency=worldview_frequency,
        )
        warnings.extend(coverage["warnings"])
        compute_candidates = coverage["eligible_instruments"]
        common_end = min(
            (_date.fromisoformat(str(item["bar_end"])) for item in compute_candidates),
            default=None,
        )
        train_start = coverage["train_start"]
        train_end = coverage["train_end"]

        if compute_candidates and train_start is not None and train_end is not None:
            validation_start = None
            validation_end = None
            is_period = wv.get("is_period") or []
            oos_period = wv.get("oos_period") or []
            wv_end_str: str | None = wv.get("training_end")

            if len(is_period) == 2:
                is_end = _date.fromisoformat(str(is_period[1]))
                is_days = max(1, (is_end - train_start).days + 1)
                validation_days = max(1, round(is_days * 0.10))
                validation_start_d = is_end - _dt.timedelta(days=validation_days - 1)
                validation_start_d = max(train_start + _dt.timedelta(days=1), validation_start_d)
                validation_end_d = min(is_end, common_end) if common_end is not None else is_end
                validation_start_d = min(validation_start_d, validation_end_d)
                train_end = min(validation_start_d - _dt.timedelta(days=1), train_end)
                validation_start = validation_start_d.isoformat()
                validation_end = validation_end_d.isoformat()

            if wv_end_str is not None and validation_start is not None:
                next_day = train_end + _dt.timedelta(days=1)
                current_validation_start = _date.fromisoformat(validation_start)
                if next_day < current_validation_start:
                    validation_start = next_day.isoformat()

            if train_start < train_end:
                if len(is_period) == 2:
                    is_end = _date.fromisoformat(str(is_period[1]))
                    if validation_start is None and train_end < is_end:
                        validation_start = (train_end + _dt.timedelta(days=1)).isoformat()
                        validation_end = is_end.isoformat()
                suggested = {
                    "universe": [i["id"] for i in compute_candidates[:10]],
                    "start_date": train_start.isoformat(),
                    "end_date": train_end.isoformat(),
                    "train_start": train_start.isoformat(),
                    "train_end": train_end.isoformat(),
                    "worldview_train_start": train_start.isoformat(),
                    "worldview_train_end": train_end.isoformat(),
                    "validation_start": validation_start,
                    "validation_end": validation_end,
                    "oos_start": str(oos_period[0]) if len(oos_period) == 2 else None,
                    "oos_end": str(oos_period[1]) if len(oos_period) == 2 else None,
                    "label_type": _ML_DEFAULT_LABEL_TYPE,
                    "lookback_bars": _ML_DEFAULT_LOOKBACK_BARS,
                }
                if worldview_alpha_count:
                    suggested["feature_source"] = FEATURE_SOURCE_ALPHA_POOL
                    suggested["alpha_signal_ids"] = worldview_alpha_ids[:10]
                    suggested["note"] = (
                        f"alpha_pool uses {worldview_alpha_count} accepted signal(s) "
                        "from this worldview as direct ML feature columns; launch "
                        "validates their signal_store_path parquet data separately"
                    )
                feature_diagnostics = _ml_feature_store_coverage_diagnostics(
                    worldview_id=worldview_id,
                    worldview_detail=wv,
                    instruments=[str(i["id"]) for i in compute_candidates],
                    training_start=suggested["train_start"],
                    training_end=suggested["train_end"],
                )
                feature_not_ready_reason = None
                if feature_diagnostics.blocking:
                    feature_not_ready_reason = _ml_feature_store_not_ready_detail(
                        worldview_id=worldview_id,
                        diagnostics=feature_diagnostics,
                        training_start=suggested["train_start"],
                        training_end=suggested["train_end"],
                    )
                ml_feature_store = _MlFeatureStoreReadinessPayload(
                    status=("ready" if feature_diagnostics.ready else "cache_miss"),
                    blocking=False,
                    reason=feature_not_ready_reason,
                    spec_hash=feature_diagnostics.spec_hash,
                    checked_instruments=feature_diagnostics.checked_instruments,
                    missing_instruments=feature_diagnostics.missing_instruments,
                    feature_start=feature_diagnostics.feature_start,
                    feature_end=feature_diagnostics.feature_end,
                    timestamp_count=feature_diagnostics.timestamp_count,
                    training_timestamp_count=feature_diagnostics.training_timestamp_count,
                    training_coverage_days=feature_diagnostics.training_coverage_days,
                    min_required_training_days=feature_diagnostics.min_required_training_days,
                    min_required_training_timestamps=(
                        feature_diagnostics.min_required_training_timestamps
                    ),
                )
            else:
                wv_end_label = wv_end_str or (
                    train_end.isoformat() if train_end is not None else "unknown"
                )
                warnings.append(
                    f"Worldview training_end ({wv_end_label}) falls at or before the "
                    f"computed train_start ({train_start}) — no training window can be "
                    "suggested. Adjust training_end to a later date."
                )

    return {
        "instruments": filtered_instruments,
        "alpha_pool_available": worldview_alpha_count > 0,
        "alpha_count": worldview_alpha_count,
        "suggested": suggested,
        "available_backends": scan.get("available_backends") or _ml_available_backends_payload(),
        "ml_feature_store": ml_feature_store.to_payload(),
        "warnings": warnings,
    }


@app.get("/api/ml/training-readiness")
async def get_ml_training_readiness(
    worldview_id: Optional[str] = None,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return bar-cache coverage per instrument and a suggested training config.

    Scope-first: when ``worldview_id`` is provided the bar scope is resolved to
    that worldview's universe at its own ``bar_frequency`` BEFORE any shard content
    is read, so the scan costs O(worldview universe) rather than O(catalog). A
    request without ``worldview_id`` explicitly asks for the full-catalog scope.

    The scan runs off the event loop via ``asyncio.to_thread`` and is cached per
    scope for ``ML_READINESS_CACHE_TTL`` seconds, so the UI's poll loop can never
    hang the server. ``compute_worker_configured`` is recomputed per request
    (cheap) so a cached scan never masks a just-changed worker config.

    Open endpoint: bar-cache filenames are not user-specific metadata.

    Response shape: instruments, alpha_pool_available, alpha_count, suggested,
    warnings, compute_worker_configured.
    """
    caller_user_id = (
        _resolve_caller_user_id(_caller_session_id, _caller_rivus_token) if worldview_id else None
    )
    cache_key = (
        f"ml_training_readiness:{caller_user_id}:{worldview_id}"
        if worldview_id
        else "ml_training_readiness:__full_catalog__"
    )
    scan = await asyncio.to_thread(
        _cached,
        cache_key,
        ML_READINESS_CACHE_TTL,
        functools.partial(_scoped_ml_training_readiness_scan, worldview_id, caller_user_id),
    )
    # Worldview-specific assembly (alpha pool, dispositions, suggested window)
    # runs per-request against the already-scoped scan, never cached.
    if worldview_id:
        scan = _filter_readiness_for_worldview(scan, worldview_id, caller_user_id)

    # Spec AC 2: recompute the worker-config flag per request — never cache it,
    # so a just-fixed/just-broken COMPUTE_WORKER_URL is reflected immediately.
    compute_worker_configured = _is_env_var_configured("COMPUTE_WORKER_URL")
    worker_auth_configured = _is_env_var_configured("RIVUS_INTERNAL_SERVICE_TOKEN")
    warnings = list(scan["warnings"])  # copy — never mutate the cached list
    if not compute_worker_configured:
        warnings.append("compute worker not configured — ML training cannot launch")
    if not worker_auth_configured:
        warnings.append("worker authentication not configured — ML training cannot launch")
    payload = {
        "instruments": scan["instruments"],
        "alpha_pool_available": scan["alpha_pool_available"],
        "alpha_count": scan["alpha_count"],
        "suggested": scan["suggested"],
        "warnings": warnings,
        "compute_worker_configured": compute_worker_configured,
    }
    if "ml_feature_store" in scan:
        payload["ml_feature_store"] = scan["ml_feature_store"]
    if not scan["warnings"]:
        payload["worker_auth_configured"] = worker_auth_configured
    return payload


# Bound on the unpinned path ("check the whole accepted pool"): one storage
# GET per alpha, callable in a loop by an autoresearch proposer. Mirrors the
# le=2500 hard ceiling on MLTrainRequest.alpha_pool_top_n; defaults lower
# since this is a read-only diagnostic call, not a launch, and has no reason
# to default to scanning the entire pool. Unlike the launch path (whose own
# unpinned default is unbounded), an unpinned pool over this cap is REJECTED
# with HTTP 422 rather than silently truncated — see the cap check below.
_SIGNAL_COVERAGE_UNPINNED_TOP_N_DEFAULT = 200

# validate_requested_research_window's containment branch is deliberately
# never exercised for this diagnostic. This tool intentionally does not
# block on window containment: coverage_start/coverage_end are the
# parquet's own persisted extent, already returned unconditionally
# regardless of the requested window, so blocking would withhold no
# information a caller couldn't already derive (see
# check_signal_coverage_endpoint's docstring; design decision made for this
# tool, not something ADR-099 Rule 3 mandates — Rule 3 forbids deriving a
# *declared* window from data availability, a different claim). Passing
# this unconstrained period lets the presence/parse-format validation and
# its ResearchWindowRequestError machinery run for window_start/window_end
# without the containment branch ever having a declared bound to fail
# against. The REAL declared period is still used separately below for the
# non-blocking window_advisory.
_UNBOUNDED_RESEARCH_PERIOD = ResearchPeriod(is_start=datetime.date.min, is_end=datetime.date.max)


class SignalCoverageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    worldview_id: str = Field(..., min_length=1, pattern=_WV_ID_PATTERN)
    alpha_signal_ids: Optional[List[str]] = None
    window_start: Optional[str] = None
    window_end: Optional[str] = None

    @field_validator("alpha_signal_ids")
    @classmethod
    def _validate_alpha_signal_ids(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return v
        invalid = [a for a in v if not re.fullmatch(_ALPHA_ID_PATTERN, a)]
        if invalid:
            raise ValueError(
                f"alpha_signal_ids must match {_ALPHA_ID_PATTERN}: invalid {invalid!r}"
            )
        return v


@app.post("/api/signal-coverage")
def check_signal_coverage_endpoint(
    req: SignalCoverageRequest,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Read-only per-alpha signal-parquet coverage report against a window.

    Diagnostic input for a human or autoresearch proposer deciding which
    alpha_signal_ids to select before launching ML training — NEVER a basis
    for narrowing a worldview's declared research window (ADR-099 Rule 3
    forbids deriving a window from data availability; the window itself
    always comes from resolve_research_period). Coverage is computed by the
    SAME rivus.alpha_pool_signal_coverage.compute_alpha_pool_signal_coverage
    traversal the ML-launch preflight uses, so this endpoint can never report
    "covered" where launch would report a gap.

    An explicit window_start/window_end is validated for presence (both or
    neither) and ISO date format only — never rejected for falling outside
    the worldview's declared IS/OOS period. ``coverage_start``/
    ``coverage_end`` are the parquet's own persisted extent and are always
    returned regardless of the requested window, so blocking an
    out-of-period request would withhold no information a windowless caller
    doesn't already see. Instead, ``declared_period`` names the worldview's
    own IS/OOS/training bounds and ``window_advisory`` carries a non-blocking
    note when the requested (or resolved) window straddles or falls outside
    them — informational, never a rejection.

    Synchronous (not ``async def``): the body below is pure CPU-bound/blocking
    I/O (storage GETs, up to one per alpha) with no ``await`` anywhere in it,
    so FastAPI runs it in its threadpool automatically rather than stalling
    the event loop for the duration of up to
    ``_SIGNAL_COVERAGE_UNPINNED_TOP_N_DEFAULT`` sequential round-trips.

    Tenant-scoped: identical resolution to launch_ml_train (caller resolved
    from X-Rivus-Token/X-Session-Id, worldview loaded only for that caller).
    """
    import pandas as pd

    from flow_framework.v3.analysis.signal_coverage import WindowHasNoExpectedBarsError
    from rivus.alpha_pool_signal_coverage import compute_alpha_pool_signal_coverage

    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(
            status_code=401,
            detail=(
                "Signal coverage check requires an authenticated Rivus session. "
                "Open the app, sign in, and retry."
            ),
        )

    worldview_snapshot = _pick_worldview_bundle(req.worldview_id, user_id=caller_user_id)
    if worldview_snapshot is None:
        raise HTTPException(status_code=404, detail=f"Unknown worldview_id: {req.worldview_id}")

    try:
        declared = resolve_research_period(worldview_snapshot)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # Presence ("both or neither") + ISO-format validation only. Uses the
    # unconstrained period above so the shared containment branch can never
    # fire here — see _UNBOUNDED_RESEARCH_PERIOD.
    try:
        validate_requested_research_window(
            _UNBOUNDED_RESEARCH_PERIOD,
            RequestedResearchWindow(
                launch=ResearchLaunch.SIGNAL_COVERAGE,
                phase=ResearchPhase.UNNAMED,
                start=req.window_start,
                end=req.window_end,
                required=False,
                start_field="window_start",
                end_field="window_end",
            ),
        )
    except ResearchWindowRequestError as exc:
        raise HTTPException(status_code=422, detail=exc.detail) from exc

    # Stripped, not raw: matches _parse's own "whitespace-only is not
    # supplied" semantics, so this branch and the presence check just above
    # agree on what counts as "a window was supplied" instead of the branch
    # using Python truthiness on the raw (unstripped) request field.
    raw_window_start = req.window_start.strip() if req.window_start is not None else None
    raw_window_end = req.window_end.strip() if req.window_end is not None else None
    if raw_window_start and raw_window_end:
        # validate_requested_research_window (above) accepts a strict
        # SUPERSET of what date.fromisoformat accepts — it also parses an
        # intraday ISO datetime bound (research_period_request._parse's own
        # docstring: "a prediction-market window can start mid-day"). So
        # presence/format validation having already passed does NOT
        # guarantee this parse succeeds; guard it explicitly rather than
        # assuming the two accept the same format.
        try:
            window_start_date = datetime.date.fromisoformat(raw_window_start)
            window_end_date = datetime.date.fromisoformat(raw_window_end)
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"window_start/window_end must each be an ISO date string YYYY-MM-DD: {exc}",
            ) from exc
        window_source = "explicit"
    else:
        window_start_date = declared.effective_training_start
        window_end_date = declared.effective_training_end
        window_source = "resolved_from_worldview"
        if window_start_date is None or window_end_date is None:
            raise HTTPException(
                status_code=400,
                detail=(
                    "window_start/window_end not provided and the worldview has no "
                    "training_start/training_end or is_period configured. "
                    "Set the IS period in the Worldviews panel first, or pass an "
                    "explicit window_start/window_end."
                ),
            )
    if window_start_date > window_end_date:
        raise HTTPException(
            status_code=422,
            detail=f"window_start {window_start_date} must be <= window_end {window_end_date}",
        )

    # Non-blocking advisory: does [window_start_date, window_end_date] fall
    # inside the worldview's REAL declared IS/OOS period? Only computed when
    # the worldview has declared something concrete to compare against — an
    # IS or OOS pair with BOTH bounds present, reusing
    # research_period_request._declared_pairs (the same "complete" concept
    # validate_requested_research_window itself gates containment checks
    # on) rather than re-deriving it. A worldview that has declared nothing
    # yet has nothing to be advised against — that is not an
    # advisory-worthy condition, it's simply "no declared period exists."
    #
    # The resolved_from_worldview branch above usually can't trigger this
    # advisory either, but NOT because it categorically can't — only because
    # when is_period is fully declared, effective_training_start/end is a
    # subset of it (ResearchPeriod.__post_init__ enforces training_start/
    # training_end ⊆ is_period, but ONLY when is_start AND is_end are both
    # present), so the resolved window is always contained in the IS pair
    # and containment succeeds trivially. The one path where it CAN still
    # fire: training_start/training_end are declared while is_period is
    # absent or incomplete, and some other complete pair (typically
    # oos_period) exists but doesn't contain the resolved window —
    # __post_init__ never validated the training sub-window against IS in
    # that case, so nothing already caught it. That combination — OOS
    # declared without a matching IS declaration — is itself a genuinely
    # misconfigured worldview, so flagging it here is correct, not a bug.
    #
    # Never raised even when a complete period exists to compare against:
    # this diagnostic tool intentionally does not block on window
    # containment. coverage_start/coverage_end are the parquet's own
    # persisted extent, already returned unconditionally regardless of the
    # requested window, so blocking would withhold no information a caller
    # couldn't already derive — a design decision made for this endpoint,
    # not something ADR-099 Rule 3 mandates (Rule 3 forbids deriving a
    # *declared* window from data availability, a different claim; see
    # _UNBOUNDED_RESEARCH_PERIOD above). The exception's own message becomes
    # the advisory text instead of a rejection.
    has_complete_declared_period = any(
        d_start is not None and d_end is not None
        for _field, d_start, d_end in _declared_pairs(declared, ResearchPhase.UNNAMED)
    )
    window_advisory: Optional[str] = None
    if has_complete_declared_period:
        try:
            validate_requested_research_window(
                declared,
                RequestedResearchWindow(
                    launch=ResearchLaunch.SIGNAL_COVERAGE,
                    phase=ResearchPhase.UNNAMED,
                    start=window_start_date.isoformat(),
                    end=window_end_date.isoformat(),
                    required=False,
                    start_field="window_start",
                    end_field="window_end",
                ),
            )
        except ResearchWindowRequestError as exc:
            window_advisory = exc.detail

    if req.alpha_signal_ids:
        entries = _ml_alpha_pool_entries_for_job(req.worldview_id, req.alpha_signal_ids)
    else:
        # Non-raising: entries missing signal_store_path flow through to
        # compute_alpha_pool_signal_coverage below and correctly surface as
        # UNAVAILABLE (it keys purely off alpha_id, never signal_store_path)
        # instead of this read-only diagnostic hard-400ing on a repair it
        # deliberately does not perform (unlike the launch path, which runs
        # _repair_worldview_accepted_missing_signal_store_path first).
        entries = _ml_accepted_pool_entries_for_worldview(req.worldview_id, top_n=None)
        if len(entries) > _SIGNAL_COVERAGE_UNPINNED_TOP_N_DEFAULT:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"worldview {req.worldview_id!r} has {len(entries)} accepted alpha-pool "
                    f"entries, over the {_SIGNAL_COVERAGE_UNPINNED_TOP_N_DEFAULT}-entry limit "
                    "for an unpinned check_signal_coverage call. Pass explicit "
                    "alpha_signal_ids to check a specific subset instead."
                ),
            )

    backend = get_storage_backend_for_correlations()
    window_start = pd.Timestamp(window_start_date.isoformat())
    window_end = pd.Timestamp(window_end_date.isoformat())
    try:
        report = compute_alpha_pool_signal_coverage(
            entries, req.worldview_id, window_start, window_end, backend=backend
        )
    except WindowHasNoExpectedBarsError as exc:
        # A caller-supplied window landing entirely on non-trading days (e.g. a
        # single A-share date over a holiday) is a bad request, not a server
        # fault -- 422 with the reason, exactly like every sibling validation
        # branch in this function. Deliberately narrow: an unregistered venue
        # prefix still raises a bare ValueError and still surfaces loudly,
        # because that is a config defect, not caller input.
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return {
        "worldview_id": req.worldview_id,
        "window": {
            "start": window_start_date.isoformat(),
            "end": window_end_date.isoformat(),
            "source": window_source,
        },
        "declared_period": {
            "is_start": declared.is_start.isoformat() if declared.is_start else None,
            "is_end": declared.is_end.isoformat() if declared.is_end else None,
            "oos_start": declared.oos_start.isoformat() if declared.oos_start else None,
            "oos_end": declared.oos_end.isoformat() if declared.oos_end else None,
            "training_start": (
                declared.training_start.isoformat() if declared.training_start else None
            ),
            "training_end": declared.training_end.isoformat() if declared.training_end else None,
        },
        "window_advisory": window_advisory,
        "entries": [
            {
                "alpha_id": e.alpha_id,
                "status": e.status.value,
                "coverage_start": str(e.coverage_start) if e.coverage_start is not None else None,
                "coverage_end": str(e.coverage_end) if e.coverage_end is not None else None,
                "covers_window": e.covers_window,
                "overlaps_window": e.overlaps_window,
            }
            for e in report.entries
        ],
    }


async def _watch_ml_worker_job(job_id: str, worker_url: str) -> None:
    """Background task: poll compute worker until ml_train finishes, then sync state.

    launch_ml_train returns immediately after dispatching to the compute worker.
    Nothing then updates _ml_jobs[job_id] — this coroutine fills that gap: it
    polls GET {worker_url}/jobs/{job_id} every two seconds, mirrors phase
    transitions (features → training) in real time, and on completion fetches
    the full log to parse the model version hash and populate fold diagnostics
    via _populate_job_from_diagnostics.
    """
    import httpx as _httpx

    def _update_store(updates: dict) -> None:
        try:
            _get_job_store().update_meta(job_id, updates)
        except Exception as exc:  # noqa: BLE001
            # A missed terminal-status write has durability consequences: a
            # server restart would reload the job as still-running. Log ERROR
            # for terminal writes, WARNING for transient phase mirrors.
            level = (
                logging.ERROR
                if updates.get("status") in ("complete", "failed", "cancelled")
                else logging.WARNING
            )
            logger.log(
                level, "_watch_ml_worker_job: store.update_meta failed for %s: %s", job_id, exc
            )

    worker_status: Optional[str] = None
    worker_exit_code: Optional[int] = None
    last_phase: Optional[str] = None
    worker_failure_reason: Optional[str] = None
    # Kept separate from worker_failure_reason: the latter is now also set from
    # the Batch-reconciliation path below, which must NOT fire an explicit
    # terminate (see the post-loop comment where this is consumed).
    needs_owning_surface_terminate = False
    log_offset = 0

    # Hard cap so a hung worker (stuck subprocess, OOM that never surfaces an
    # exit) cannot leave the job pinned at status=running forever. ~6.08h
    # (_ML_WATCHER_MAX_POLL_SECONDS, the ml_train deadline plus a 300s margin)
    # is well beyond any realistic training run; on timeout we record a failed
    # terminal.
    #
    # The cap is anchored to the job's durable started_at, not watcher-local
    # loop time: every _resume_ml_job_watchers resume (server redeploy) spawns
    # a fresh watcher coroutine, and a fresh asyncio.get_event_loop().time()
    # base would grant a brand-new ~6.08h budget on every redeploy — making total
    # wall-clock time unbounded across redeploys. Computing the REMAINING
    # budget from real elapsed wall-clock time closes that gap: a watcher
    # resumed for a job whose true age already exceeds the cap marks it failed
    # promptly instead of granting a fresh window.
    job_at_start = _ml_jobs.get(job_id)
    if job_at_start is None:
        # No row to derive wall-clock age from at all (e.g. the job was
        # deleted from _ml_jobs before this watcher got its first tick — the
        # existing "job disappeared" path below handles that outcome). Grant
        # the full cap; there is nothing to anchor to.
        remaining_budget_s = float(_ML_WATCHER_MAX_POLL_SECONDS)
    else:
        started_at_raw = job_at_start.get("started_at")
        if not started_at_raw:
            # Every ml_train/ml_labels row has carried started_at since job
            # creation was introduced, so this is a corrupted row. Raising here
            # would only hit _spawn_ml_watcher's log-and-drop error sink and
            # leave the row status=running forever — the exact phantom-job
            # failure the wall-clock cap exists to close. Mark the job failed
            # terminally instead: just as loud, and it keeps job state honest.
            logger.error(
                "_watch_ml_worker_job: job %s has no started_at — cannot compute the "
                "wall-clock poll cap; marking failed",
                job_id,
            )
            _mark_ml_job_failed(
                job_id,
                "job row is missing started_at — cannot compute the watcher wall-clock "
                "poll cap; marking failed instead of watching unbounded",
            )
            return
        started_dt = datetime.datetime.strptime(started_at_raw, "%Y-%m-%dT%H:%M:%S.%fZ").replace(
            tzinfo=datetime.timezone.utc
        )
        elapsed_wall_clock_s = (
            datetime.datetime.now(datetime.timezone.utc) - started_dt
        ).total_seconds()
        remaining_budget_s = max(_ML_WATCHER_MAX_POLL_SECONDS - elapsed_wall_clock_s, 0.0)
    deadline = asyncio.get_event_loop().time() + remaining_budget_s

    headers = _internal_worker_headers()
    consecutive_unreachable = 0
    async with _httpx.AsyncClient() as client:
        while True:
            # Unchanged, and still the ultimate backstop: even if the worker
            # stays reachable-but-running forever, this cap terminalizes.
            if asyncio.get_event_loop().time() > deadline:
                worker_failure_reason = (
                    f"polling timeout — no terminal status after "
                    f"{_ML_WATCHER_MAX_POLL_SECONDS}s; "
                    "compute worker did not report completion"
                )
                logger.error(
                    "_watch_ml_worker_job: %s exceeded %ss poll cap — marking failed",
                    job_id,
                    _ML_WATCHER_MAX_POLL_SECONDS,
                )
                worker_status = "failed"
                needs_owning_surface_terminate = True
                break
            # Which endpoint (if any) failed on THIS tick, and how.
            unreachable_endpoint: Optional[str] = None
            unreachable_status_code: Optional[int] = None
            unreachable_error: Optional[str] = None
            try:
                log_resp = await _async_internal_service_request(
                    client.get,
                    f"{worker_url}/jobs/{job_id}/logs",
                    base_url=worker_url,
                    params={"offset": log_offset},
                    headers=headers,
                    timeout=5.0,
                )
                if log_resp.status_code == 200:
                    new_offset = int(log_resp.headers.get("X-Log-Offset", log_offset))
                    if log_resp.text:
                        job_now = _ml_jobs.get(job_id)
                        if job_now is not None:
                            for line in log_resp.text.splitlines():
                                stripped = line.rstrip("\n")
                                _process_train_line(stripped, job_now, _update_store)
                                _persist_ml_log_line(job_id, stripped)
                    log_offset = new_offset
                else:
                    unreachable_endpoint = "logs"
                    unreachable_status_code = log_resp.status_code

                # Deliberately unconditional: gating this on the logs result
                # would let a logs-only fault stop terminal-status detection.
                resp = await _async_internal_service_request(
                    client.get,
                    f"{worker_url}/jobs/{job_id}",
                    base_url=worker_url,
                    headers=headers,
                    timeout=5.0,
                )
                if resp.status_code == 200:
                    # Any 200 from the status endpoint is a confirmed liveness
                    # signal — clear this tick's unreachable marks and reset the
                    # budget before the terminal-status check, so a worker whose
                    # logs endpoint alone is faulting is never terminalized.
                    unreachable_endpoint = None
                    unreachable_status_code = None
                    unreachable_error = None
                    consecutive_unreachable = 0

                    rec = resp.json()
                    new_status: str = rec.get("status", "")
                    new_phase: str = rec.get("meta", {}).get("phase") or ""
                    worker_exit_code = rec.get("exit_code")

                    # Mirror phase transitions (features → training) in real time
                    if new_phase and new_phase != last_phase:
                        last_phase = new_phase
                        job_now = _ml_jobs.get(job_id)
                        if job_now is not None and job_now.get("phase") != new_phase:
                            job_now["phase"] = new_phase
                            _update_store({"phase": new_phase})

                    worker_status = new_status
                    if new_status in ("completed", "failed", "cancelled", "interrupted"):
                        break
                elif resp.status_code == 404:
                    # Worker restarted and lost the record
                    worker_status = "interrupted"
                    break
                else:
                    unreachable_endpoint = "status"
                    unreachable_status_code = resp.status_code
            except _httpx.HTTPError as exc:
                unreachable_endpoint = "transport"
                unreachable_error = str(exc)

            if unreachable_endpoint is not None:
                consecutive_unreachable += 1
                # Logged per tick rather than only at budget exhaustion: the
                # consecutive count is the diagnostic, and it is only
                # meaningful per tick. Volume is bounded (it only happens
                # during an anomaly, and the budget caps the streak).
                logger.warning(
                    "ml_watcher_worker_unreachable",
                    extra={
                        "job_id": job_id,
                        "endpoint": unreachable_endpoint,
                        "status_code": unreachable_status_code,
                        "error": unreachable_error,
                        "consecutive_unreachable": consecutive_unreachable,
                    },
                )
                if consecutive_unreachable >= _ML_WATCHER_MAX_CONSECUTIVE_UNREACHABLE:
                    from botocore.exceptions import BotoCoreError, ClientError

                    from rivus.mcp.tools import _reconcile_job_against_batch
                    from rivus.worker.batch_registry import BatchJobLiveness, BatchLivenessStatus

                    # describe_batch_job_record does a BLOCKING boto3
                    # describe_jobs; running it inline would stall the event
                    # loop for every request on this server.
                    try:
                        evidence = await asyncio.to_thread(_reconcile_job_against_batch, job_id)
                    except (ClientError, BotoCoreError) as batch_exc:
                        # A genuinely misconfigured durable store raises
                        # RuntimeError and is deliberately left to propagate.
                        logger.error(
                            "ml_watcher_batch_state_unreadable",
                            extra={"job_id": job_id, "error": str(batch_exc)},
                        )
                        evidence = BatchJobLiveness(
                            BatchLivenessStatus.NO_EVIDENCE, None, str(batch_exc)
                        )

                    if evidence.status is BatchLivenessStatus.TERMINAL_FAILED:
                        assert evidence.record is not None  # guaranteed by the oracle's contract
                        worker_status = "failed"
                        worker_exit_code = evidence.record.get("exit_code")
                        # Reason chain, not a silent default: Batch's own
                        # container reason, then its raw statusReason, then an
                        # explicit statement that Batch supplied neither.
                        worker_failure_reason = (
                            evidence.record.get("error")
                            or evidence.record.get("batch_status_reason")
                            or "AWS Batch reports this job FAILED (no reason supplied by Batch)"
                        )
                        logger.error(
                            "ml_watcher_batch_reconciled_failure",
                            extra={
                                "job_id": job_id,
                                "consecutive_unreachable": consecutive_unreachable,
                                "batch_reason": worker_failure_reason,
                            },
                        )
                        break

                    # Anything other than TERMINAL_FAILED (i.e. ALIVE,
                    # NO_EVIDENCE, or TERMINAL_SUCCEEDED) is deliberately NOT
                    # acted on here — see rivus/mcp/tools.py's backtest
                    # reconciler for why TERMINAL_SUCCEEDED gets different
                    # treatment there (ADR-025 makes the backtest result path
                    # worker-independent; the ML result path is not, per the
                    # reasoning below about fetching the full log from the
                    # same unreachable worker). The wall-clock cap above still
                    # bounds how long this can keep polling.
                    #
                    # TERMINAL_SUCCEEDED is deliberately NOT acted on either:
                    # the post-loop completion path fetches the full log from
                    # the same unreachable worker, so it would get an empty
                    # log, parse no model_version, and mark the job complete
                    # with all-None metrics plus a COMPLETE experiment verdict
                    # — a fabricated success, strictly worse than the timeout
                    # it replaces.
                    logger.info(
                        "ml_watcher_batch_no_terminal_evidence",
                        extra={
                            "job_id": job_id,
                            "consecutive_unreachable": consecutive_unreachable,
                            "batch_evidence_status": evidence.status.value,
                        },
                    )
                    consecutive_unreachable = 0
            await asyncio.sleep(_ML_WATCHER_POLL_INTERVAL_S)

    # Fetch full log for completion post-processing
    all_lines: list[str] = []
    try:
        async with _httpx.AsyncClient() as client:
            log_resp = await _async_internal_service_request(
                client.get,
                f"{worker_url}/jobs/{job_id}/logs",
                base_url=worker_url,
                params={"tail": 9999},
                headers=headers,
                timeout=30.0,
            )
            if log_resp.status_code == 200:
                all_lines = log_resp.text.splitlines()
    except Exception as exc:  # noqa: BLE001
        logger.warning("_watch_ml_worker_job: log fetch failed for %s: %s", job_id, exc)

    job = _ml_jobs.get(job_id)
    if job is None:
        return

    _backfill_ml_full_log(job_id, job, all_lines)

    # Respect explicit cancellation that arrived via PATCH /cancel
    if job.get("status") == "cancelled":
        _release_resource_job_from_meta(job)
        return

    finished_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    # The worker always stamps exit_code before reporting "completed"
    # (runner.run_job). A completed status with a None exit_code means the
    # worker reported success without the code — treat it as success but
    # surface the anomaly rather than silently coercing None→0.
    if worker_status == "completed" and worker_exit_code is None:
        logger.warning("_watch_ml_worker_job: %s completed with no exit_code from worker", job_id)

    if worker_status == "completed" and worker_exit_code in (0, None):
        job["status"] = "complete"
        job["finished_at"] = finished_at

        model_version = _parse_training_log(all_lines)
        if model_version:
            job["model_version"] = model_version
            _populate_job_from_diagnostics(job, model_version)

        _invalidate_ml_model_caches()
        _rebuild_model_index()
        _update_store(
            {
                "status": "complete",
                "finished_at": finished_at,
                "phase": job.get("phase"),
                "model_version": job.get("model_version"),
                "fold_diagnostics": job.get("fold_diagnostics"),
                "target_stats": job.get("target_stats"),
                "val_ic": job.get("val_ic"),
                "icir": job.get("icir"),
                "hit_rate": job.get("hit_rate"),
                "train_val_gap": job.get("train_val_gap"),
                "feature_importance": job.get("feature_importance") or [],
            }
        )
        if job.get("experiment"):
            _write_ml_research_verdict(
                job_id=job_id,
                worldview_id=job.get("worldview_id"),
                user_id=job.get("user_id"),
                job_status="COMPLETE",
                metrics={
                    "val_ic": job.get("val_ic"),
                    "icir": job.get("icir"),
                    "hit_rate": job.get("hit_rate"),
                    "train_val_gap": job.get("train_val_gap"),
                },
            )
    elif worker_status == "cancelled":
        # The worker was cancelled directly (its own DELETE endpoint) while the
        # server-side _ml_jobs still showed running — record cancellation, not
        # failure, so the two views agree on the terminal state.
        job["status"] = "cancelled"
        job["finished_at"] = finished_at
        _update_store({"status": "cancelled", "finished_at": finished_at})
        # A cancelled experiment must still close out its ledger row (verdict
        # FAILED) so it never stays PENDING forever and corrupts campaign
        # loop history.
        if job.get("experiment"):
            _write_ml_research_verdict(
                job_id=job_id,
                worldview_id=job.get("worldview_id"),
                user_id=job.get("user_id"),
                job_status="FAILED",
                metrics={"val_ic": None, "icir": None, "hit_rate": None, "train_val_gap": None},
            )
    else:
        final_phase = last_phase or job.get("phase") or "failed"
        job["status"] = "failed"
        job["finished_at"] = finished_at
        job["phase"] = final_phase

        # Propagate the poll-cap failure_reason if set.
        if not job.get("failure_reason") and worker_failure_reason:
            job["failure_reason"] = worker_failure_reason
            job["error"] = worker_failure_reason

        if not job.get("error"):
            error_candidates = [
                line
                for line in all_lines
                if ("error" in line.lower() or line.startswith("Error:")) and len(line) < 200
            ]
            if error_candidates:
                job["error"] = error_candidates[-1].strip()

        _update_store(
            {
                "status": "failed",
                "finished_at": finished_at,
                "phase": final_phase,
                "error": job.get("error"),
                "failure_reason": job.get("failure_reason"),
            }
        )
        if job.get("experiment"):
            _write_ml_research_verdict(
                job_id=job_id,
                worldview_id=job.get("worldview_id"),
                user_id=job.get("user_id"),
                job_status="FAILED",
                metrics={"val_ic": None, "icir": None, "hit_rate": None, "train_val_gap": None},
            )
        if needs_owning_surface_terminate:
            # Only timeout/hung jobs need an explicit terminate call. When the
            # worker has already reported a terminal failure, local direct-ML
            # jobs may carry the worker process PID as their job PID; deleting
            # that already-failed job would SIGTERM the compute worker itself.
            #
            # A job AWS Batch already reports as terminal is excluded for the
            # same reason plus one more: BatchRegistry.cancel() on an
            # already-terminal job can raise BatchTerminationFailedError, and
            # the worker is unreachable anyway.
            await asyncio.to_thread(_terminate_job_on_owning_surface, "ml_train", job_id)
    _release_resource_job_from_meta(job)


def _spawn_ml_watcher(job_id: str, worker_url: str) -> None:
    """Schedule _watch_ml_worker_job and retain the task with an error sink.

    A bare ``asyncio.create_task`` discards the task; if the watcher raises an
    unhandled exception the job would stay status=running and the error would
    only hit stderr. Retaining the task and attaching a done-callback that
    reads ``task.exception()`` surfaces failures via the logger and lets the
    task be GC'd cleanly once finished.
    """
    task = asyncio.create_task(
        _watch_ml_worker_job(job_id, worker_url), name=f"ml-watcher-{job_id}"
    )
    _ml_watcher_tasks[job_id] = task

    def _on_done(t: "asyncio.Task") -> None:
        _ml_watcher_tasks.pop(job_id, None)
        if t.cancelled():
            return
        exc = t.exception()
        if exc is not None:
            logger.error("_watch_ml_worker_job crashed for %s: %r", job_id, exc)

    task.add_done_callback(_on_done)


def _resume_ml_job_watchers(
    worker_url: str,
    *,
    skip_job_ids: frozenset[str] = frozenset(),
) -> int:
    """Reattach a compute-worker watcher to every non-terminal ML job at startup.

    ``_watch_ml_worker_job`` lives inside the server process for the lifetime of
    a training run: it polls the compute worker / AWS Batch and mirrors the
    result onto the job row, writing the terminal status (and metrics /
    model_version) on completion. That task dies with the server container — and
    staging redeploys on every main merge — so a job that finishes on Batch after
    a restart never receives its terminal row. It stays ``status=running``
    forever, which both starves the launch concurrency guard (every subsequent
    launch for that user 409s against the phantom "running" job) and leaves the
    row without metrics.

    This runs once at startup, immediately after ``restore_into_memory`` has
    hydrated ``_ml_jobs`` (the watcher reads its row from that dict, so the row
    must already be present), and schedules a fresh watcher for every
    non-terminal ``ml_train`` row via the existing ``_spawn_ml_watcher`` helper —
    reusing its task-retention + error-sink logic. Jobs already tracked by a
    local reattach thread (``skip_job_ids`` — the still-alive PIDs returned by
    ``restore_into_memory``) are skipped so exactly one finaliser owns each job.

    Returns the number of watchers scheduled.
    """
    resumed = 0
    for job_id, job in list(_ml_jobs.items()):
        if job_id in skip_job_ids:
            continue
        job_type = job.get("job_type")
        # Only ml_train rows carry a compute-worker watcher. Label jobs
        # (job_type="ml_labels") have their own restore path; legacy ml_train
        # jobs predate the tag and carry job_type=None (mirrors the filter in
        # RivusJobStore.restore_into_memory).
        if job_type is not None and job_type != "ml_train":
            continue
        if job.get("status") not in (_RUNNING_STATUS, _QUEUED_STATUS):
            continue
        _spawn_ml_watcher(job_id, worker_url)
        resumed += 1
        logger.info("ml_watcher_resumed", extra={"job_id": job_id})
    logger.info("ml_watchers_resume_complete", extra={"resumed_count": resumed})
    return resumed


def _mark_ml_job_failed(job_id: str, error_msg: str) -> None:
    """Mirror a launch-time failure into memory and durable job metadata."""
    finished_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    job = _ml_jobs.get(job_id)
    failed_phase = "dispatch_failed"
    if job is not None:
        job["status"] = "failed"
        job["finished_at"] = finished_at
        job["error"] = error_msg
        job["phase"] = failed_phase
    try:
        _get_job_store().update_meta(
            job_id,
            {
                "status": "failed",
                "finished_at": finished_at,
                "error": error_msg,
                "phase": failed_phase,
            },
        )
    except (OSError, RuntimeError, ValueError) as persist_exc:
        logger.warning(
            "launch_ml_train: could not persist failed-state for %s: %s",
            job_id,
            persist_exc,
        )
    _release_resource_job_from_meta(job)
    _invalidate_cache_prefix("ml_jobs:")
    _invalidate_cache("jobs_list_all")


async def _dispatch_ml_worker_job(job_id: str, worker_url: str) -> None:
    """Dispatch ML work off-request and mirror worker progress until terminal.

    This coroutine is run inside the detached dispatcher thread's event loop.
    Awaiting the watcher here intentionally keeps that loop alive for the
    lifetime of the worker job; creating a background task in this temporary
    loop would cancel it as soon as ``asyncio.run`` returns, leaving the UI with
    a forever-running job and no streamed logs.
    """
    try:
        await asyncio.to_thread(_dispatch_to_worker, worker_url, job_id, "ml_train")
    except Exception as exc:  # noqa: BLE001 - external worker dispatch must not orphan jobs
        reason = exc.detail if isinstance(exc, HTTPException) else str(exc)
        error_msg = f"worker dispatch failed: {reason}"
        logger.warning("launch_ml_train: dispatch failed for %s: %s", job_id, reason)
        _mark_ml_job_failed(job_id, error_msg)
        return

    await _watch_ml_worker_job(job_id, worker_url)


async def _persist_and_dispatch_ml_worker_job(
    job_id: str,
    config: dict,
    caller_user_id: str,
    meta_for_disk: dict,
    worker_url: str,
) -> None:
    """Persist ML job state, then dispatch without blocking the request."""
    try:
        await asyncio.to_thread(_persist_ml_worker_config, job_id, config, caller_user_id)
        await asyncio.to_thread(_get_job_store().create_job, job_id, meta_for_disk)
    except Exception as exc:  # noqa: BLE001 - persistence failure must surface on the job
        logger.warning("launch_ml_train: persistence failed for %s: %s", job_id, exc)
        _mark_ml_job_failed(job_id, f"job persistence failed: {exc}")
        return

    _invalidate_cache_prefix("ml_jobs:")
    await _dispatch_ml_worker_job(job_id, worker_url)


def _start_ml_dispatcher_thread(
    job_id: str,
    config: dict,
    caller_user_id: str,
    meta_for_disk: dict,
    worker_url: str,
) -> None:
    """Detach ML persistence + dispatch from the request event loop."""

    def _runner() -> None:
        try:
            asyncio.run(
                _persist_and_dispatch_ml_worker_job(
                    job_id, config, caller_user_id, meta_for_disk, worker_url
                )
            )
        except Exception as exc:  # noqa: BLE001 - final guard for detached thread failures
            logger.error("_start_ml_dispatcher_thread crashed for %s: %r", job_id, exc)
            _mark_ml_job_failed(job_id, f"worker dispatch crashed: {exc}")

    threading.Thread(target=_runner, name=f"ml-dispatch-{job_id}", daemon=True).start()


def _parse_ml_date_as_utc(value: str) -> datetime.datetime:
    """Parse a UI ML date/datetime into an aware UTC datetime."""
    raw = str(value).strip()
    if not raw:
        raise ValueError("empty date")
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    parsed = datetime.datetime.fromisoformat(raw)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.astimezone(datetime.timezone.utc)


def _worldview_bar_frequencies_by_instrument(
    wv: dict,
    instruments: list[str],
    default_frequency: str,
) -> dict[str, str]:
    """Resolve the uniform bar frequency mirror for each instrument."""
    result: dict[str, str] = {}
    raw_frequency_map = wv.get("bar_frequencies_by_instrument") or {}
    instrument_data = wv.get("instrument_data") or {}
    for instrument_id in instruments:
        frequency = default_frequency
        instrument_row = instrument_data.get(instrument_id)
        if instrument_row is not None and instrument_row.get("bar_frequency") is not None:
            frequency = str(instrument_row["bar_frequency"])
        if instrument_id in raw_frequency_map:
            frequency = str(raw_frequency_map[instrument_id])
        if frequency not in ALLOWED_WORLDVIEW_FREQUENCIES:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Unsupported bar frequency {frequency!r} for {instrument_id}. "
                    f"Supported: {sorted(ALLOWED_WORLDVIEW_FREQUENCIES)}"
                ),
            )
        if frequency != default_frequency:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Mixed per-instrument bar frequencies are not supported yet. "
                    f"Use the global bar_frequency={default_frequency!r} for every "
                    f"instrument; {instrument_id} requested {frequency!r}."
                ),
            )
        result[instrument_id] = frequency
    return result


def _resolve_worldview_bar_fetch_instruments(
    universe: list[str],
    frequency: str,
) -> dict[str, str]:
    """Resolve each canonical instrument to its prefixed fetch_instrument_id.

    Thin HTTP-boundary wrapper over
    :func:`rivus.catalog.api.resolve_fetch_instrument_ids`, which picks the best
    data client deterministically by status priority and ``preference_rank`` and
    passes already-prefixed ids through unchanged. Returns
    ``{instrument_id: fetch_instrument_id}``.

    Raises ``HTTPException(400)`` immediately, with a source-free message, if any
    instrument cannot be resolved — no partial map, no fallback, no hardcoded
    client.
    """
    try:
        return resolve_fetch_instrument_ids(universe, frequency)
    except (NoAvailableDataClientError, KeyError) as exc:
        raise HTTPException(
            status_code=400,
            detail=(f"Cannot resolve bar data at frequency {frequency!r}: {exc}"),
        ) from exc


class _MissingInstrument(NamedTuple):
    """One instrument with no fetchable bars in the ML training preflight probe."""

    instrument_id: str
    reason: str


@dataclass(frozen=True)
class _MlFeatureStoreCoverageDiagnostics:
    """FeatureStore coverage for the exact ML feature spec a launch will train on."""

    spec_hash: str
    checked_instruments: tuple[str, ...]
    missing_instruments: tuple[str, ...]
    feature_start: str | None
    feature_end: str | None
    timestamp_count: int
    training_timestamp_count: int
    training_coverage_days: int | None = None
    min_required_training_days: int | None = None
    min_required_training_timestamps: int | None = None

    @property
    def ready(self) -> bool:
        if self.missing_instruments or self.training_timestamp_count <= 0:
            return False
        if (
            self.min_required_training_timestamps is not None
            and self.training_timestamp_count < self.min_required_training_timestamps
        ):
            return False
        if (
            self.training_coverage_days is not None
            and self.min_required_training_days is not None
            and self.training_coverage_days < self.min_required_training_days
        ):
            return False
        return True

    @property
    def blocking(self) -> bool:
        cached_count = len(self.checked_instruments) - len(self.missing_instruments)
        return cached_count > 0 and not self.ready


@dataclass(frozen=True)
class _MlFeatureStoreReadinessPayload:
    status: str
    blocking: bool
    reason: str | None = None
    spec_hash: str | None = None
    checked_instruments: tuple[str, ...] = ()
    missing_instruments: tuple[str, ...] = ()
    feature_start: str | None = None
    feature_end: str | None = None
    timestamp_count: int | None = None
    training_timestamp_count: int | None = None
    training_coverage_days: int | None = None
    min_required_training_days: int | None = None
    min_required_training_timestamps: int | None = None

    def to_payload(self) -> dict:
        payload = asdict(self)
        payload["checked_instruments"] = list(self.checked_instruments)
        payload["missing_instruments"] = list(self.missing_instruments)
        return payload


def _ml_worldview_training_dates(
    wv: dict,
    *,
    max_days: int | None = None,
) -> tuple[str, str]:
    """Return the worldview ML training window, optionally bounded for loop-1 experiments."""

    period = resolve_research_period(wv)
    training_start = period.effective_training_start
    training_end = period.effective_training_end
    if training_start is None or training_end is None:
        raise HTTPException(
            status_code=400,
            detail=(
                "Worldview has no training_start / training_end or is_period configured "
                "for ML research."
            ),
        )
    if max_days is None:
        return training_start.isoformat(), training_end.isoformat()

    start_dt = _parse_ml_date_as_utc(training_start.isoformat())
    end_dt = _parse_ml_date_as_utc(training_end.isoformat())
    bounded_end = min(end_dt, start_dt + datetime.timedelta(days=max_days))
    return training_start.isoformat(), bounded_end.isoformat()


def _worldview_bounded_experiment_window_bounds(worldview_detail: dict) -> tuple[int, int]:
    """``(min_days, max_days)`` for a bounded ML loop seeded from server defaults.

    The campaign surface never lets the caller pick the label horizon or feature
    lookback — loop 1 always uses the shared server defaults plus the
    worldview's own ``ml_lookback_bars``. Raises ``ValueError`` when the
    worldview's config is invalid or its bar budget is unsatisfiable.
    """

    from flow_framework.v3.features.alpha_spec import _DEFAULT_ML_LOOKBACK_BARS

    label_horizon_bars = _ML_DEFAULT_LOOKBACK_BARS
    if _ML_DEFAULT_LABEL_TYPE in _UI_LABEL_TYPE_MAP:
        _, mapped_horizon = _UI_LABEL_TYPE_MAP[_ML_DEFAULT_LABEL_TYPE]
        if mapped_horizon is not None:
            label_horizon_bars = mapped_horizon

    raw_ml_lookback_bars = worldview_detail.get("ml_lookback_bars")
    if raw_ml_lookback_bars is None:
        feature_lookback_bars = _DEFAULT_ML_LOOKBACK_BARS
    else:
        try:
            feature_lookback_bars = int(raw_ml_lookback_bars)
        except (TypeError, ValueError):
            raise ValueError(
                f"invalid ml_lookback_bars {raw_ml_lookback_bars!r}: must be an integer"
            ) from None
    if not 1 <= feature_lookback_bars <= 10_000:
        raise ValueError(
            f"invalid ml_lookback_bars {feature_lookback_bars}: must be between 1 and 10000"
        )

    return _bounded_experiment_window_bounds(
        _worldview_bar_frequency(worldview_detail),
        label_horizon_bars,
        feature_lookback_bars,
    )


def _ml_feature_store_coverage_diagnostics(
    *,
    worldview_id: str,
    worldview_detail: dict,
    instruments: list[str],
    training_start: str,
    training_end: str,
) -> _MlFeatureStoreCoverageDiagnostics:
    """Check cached ML features with the same spec hash and alignment used by MLTrainer."""

    import pandas as _pd

    from flow_framework.v3.features.alpha_spec import (
        _DEFAULT_ML_FAMILIES,
        _DEFAULT_ML_LOOKBACK_BARS,
        build_spec_from_params,
    )
    from flow_framework.v3.features.alpha_store import AlphaStore
    from flow_framework.v3.features.feature_store import FeatureStore

    wv_families = tuple(worldview_detail.get("ml_families") or _DEFAULT_ML_FAMILIES)
    wv_lookback = int(worldview_detail.get("ml_lookback_bars") or _DEFAULT_ML_LOOKBACK_BARS)
    wv_bar_frequency = _worldview_bar_frequency(worldview_detail)
    wv_frequency = str(worldview_detail.get("ml_frequency") or wv_bar_frequency)
    spec_hash = build_spec_from_params(
        wv_families,
        frequency=wv_frequency,
        lookback_bars=wv_lookback,
    ).version_hash

    unique_instruments = tuple(inst for inst in dict.fromkeys(instruments) if inst)
    if not unique_instruments:
        raise HTTPException(
            status_code=400,
            detail=f"Worldview {worldview_id!r} has no ML feature instruments to check.",
        )

    alpha_store = AlphaStore()
    feature_store = FeatureStore()
    feature_dfs: list[_pd.DataFrame] = []
    missing: list[str] = []
    for instrument_id in unique_instruments:
        try:
            df = alpha_store.load(spec_hash, instrument_id)
        except (FileNotFoundError, KeyError):
            try:
                df = feature_store.load(spec_hash, instrument_id)
            except (FileNotFoundError, KeyError):
                missing.append(instrument_id)
                continue
        feature_dfs.append(df)

    common_idx: _pd.DatetimeIndex | None = None
    for df in feature_dfs:
        index = _pd.DatetimeIndex(df.index)
        if index.tz is None:
            index = index.tz_localize("UTC")
        else:
            index = index.tz_convert("UTC")
        common_idx = index if common_idx is None else common_idx.intersection(index)

    if common_idx is None or len(common_idx) == 0:
        return _MlFeatureStoreCoverageDiagnostics(
            spec_hash=spec_hash,
            checked_instruments=unique_instruments,
            missing_instruments=tuple(missing),
            feature_start=None,
            feature_end=None,
            timestamp_count=0,
            training_timestamp_count=0,
        )

    training_start_ts = _pd.Timestamp(training_start, tz="UTC")
    training_end_ts = _pd.Timestamp(training_end, tz="UTC")
    training_idx = common_idx[(common_idx >= training_start_ts) & (common_idx <= training_end_ts)]
    training_coverage_days = None
    if len(training_idx) > 0:
        training_coverage_days = int(
            math.floor((training_idx.max() - training_idx.min()).total_seconds() / 86_400)
        )
    wv_bar_frequency = _worldview_bar_frequency(worldview_detail)
    try:
        expected_training_timestamps = len(
            _pd.date_range(start=training_start_ts, end=training_end_ts, freq=wv_bar_frequency)
        )
    except ValueError:
        expected_training_timestamps = 0
    min_required_training_timestamps = (
        max(1, math.ceil(expected_training_timestamps * 0.5))
        if expected_training_timestamps
        else None
    )
    min_required_training_days = _worldview_bounded_experiment_window_bounds(worldview_detail)[0]
    return _MlFeatureStoreCoverageDiagnostics(
        spec_hash=spec_hash,
        checked_instruments=unique_instruments,
        missing_instruments=tuple(missing),
        feature_start=common_idx.min().isoformat(),
        feature_end=common_idx.max().isoformat(),
        timestamp_count=int(len(common_idx)),
        training_timestamp_count=int(len(training_idx)),
        training_coverage_days=training_coverage_days,
        min_required_training_days=min_required_training_days,
        min_required_training_timestamps=min_required_training_timestamps,
    )


def _ml_feature_store_not_ready_detail(
    *,
    worldview_id: str,
    diagnostics: _MlFeatureStoreCoverageDiagnostics,
    training_start: str,
    training_end: str,
) -> str:
    """Human-readable launch/readiness reason for missing ML FeatureStore timestamps."""

    missing_suffix = (
        f" Missing feature files for: {', '.join(diagnostics.missing_instruments[:5])}."
        if diagnostics.missing_instruments
        else ""
    )
    feature_range = (
        f" Cached common feature range is {diagnostics.feature_start} to {diagnostics.feature_end}."
        if diagnostics.feature_start and diagnostics.feature_end
        else " No common cached feature timestamps were found."
    )
    if diagnostics.training_timestamp_count > 0:
        coverage_suffix = ""
        if (
            diagnostics.min_required_training_timestamps is not None
            and diagnostics.training_timestamp_count < diagnostics.min_required_training_timestamps
        ):
            coverage_suffix += (
                f" Cached training timestamps include "
                f"{diagnostics.training_timestamp_count} row(s), but expected at least "
                f"{diagnostics.min_required_training_timestamps} row(s)."
            )
        if (
            diagnostics.training_coverage_days is not None
            and diagnostics.min_required_training_days is not None
        ):
            coverage_suffix += (
                f" Cached training timestamps span {diagnostics.training_coverage_days} "
                f"calendar days, but loop 1 needs at least "
                f"{diagnostics.min_required_training_days} calendar days."
            )
        return (
            f"Worldview {worldview_id!r} is not ready for ML research: FeatureStore spec "
            f"{diagnostics.spec_hash[:12]} has only "
            f"{diagnostics.training_timestamp_count} common timestamps in the training range "
            f"[{training_start} -> {training_end}] across "
            f"{len(diagnostics.checked_instruments)} instrument(s)."
            f"{coverage_suffix}{missing_suffix}{feature_range} Run ML feature computation "
            "for this worldview before launching ML research."
        )

    return (
        f"Worldview {worldview_id!r} is not ready for ML research: FeatureStore spec "
        f"{diagnostics.spec_hash[:12]} has 0 common timestamps in the training range "
        f"[{training_start} -> {training_end}] across "
        f"{len(diagnostics.checked_instruments)} instrument(s)."
        f"{missing_suffix}{feature_range} Run ML feature computation for this worldview "
        "before launching ML research."
    )


def _preflight_ml_training_bar_fetch(
    instruments: list[str],
    start_date: str,
    end_date: str,
    *,
    frequency: str = "1h",
    probe_days: int = 7,
    allow_fetch_on_miss: bool = False,
    bar_frequencies_by_instrument: dict[str, str] | None = None,
) -> None:
    """Verify launch data through the same bar-fetch API used by ML training.

    Readiness can infer broad coverage from manifests/filenames, but the trainer
    ultimately calls ``HistoricalDataFetcher.fetch_bars_from_cache``. A stale or
    malformed cache can therefore look ready while label generation sees zero
    close prices. This preflight probes both ends of the requested feature
    window and rejects launches that would train with no fetchable bars.
    """
    unique_instruments = [inst for inst in dict.fromkeys(instruments) if inst]
    if not unique_instruments:
        raise HTTPException(status_code=400, detail="ML training universe is empty")

    try:
        start_dt = _parse_ml_date_as_utc(start_date)
        end_dt = _parse_ml_date_as_utc(end_date)
    except Exception as exc:  # noqa: BLE001 - surface a clean API error
        raise HTTPException(
            status_code=400, detail=f"Invalid ML training date range: {exc}"
        ) from exc

    if end_dt <= start_dt:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid ML training date range: end_date {end_date} must be after start_date {start_date}",
        )

    if bar_frequencies_by_instrument is not None:
        mismatched = {
            instrument_id: instrument_frequency
            for instrument_id, instrument_frequency in bar_frequencies_by_instrument.items()
            if instrument_frequency != frequency
        }
        if mismatched:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Mixed per-instrument bar frequencies are not supported yet. "
                    f"Use the global frequency={frequency!r} for every instrument; "
                    f"mismatched entries: {mismatched}"
                ),
            )

    probe_delta = datetime.timedelta(days=max(1, int(probe_days)))
    first_start = start_dt
    first_end = min(end_dt, start_dt + probe_delta)
    last_start = max(start_dt, end_dt - probe_delta)
    last_end = end_dt
    probe_windows = [(first_start, first_end)]
    if (last_start, last_end) != (first_start, first_end):
        probe_windows.append((last_start, last_end))

    def _source_fetcher():
        try:
            from flow_framework.v3.data.bar_fetch_source_factory import (
                create_source_backed_bar_fetcher,
            )

            return create_source_backed_bar_fetcher(instruments=unique_instruments)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        from flow_framework.v3.data.historical_data_fetcher import HistoricalDataFetcher

        fetcher = HistoricalDataFetcher()
        live_fetcher = None
        missing: list[_MissingInstrument] = []
        for instrument_id in unique_instruments:
            instrument_frequency = frequency
            if (
                bar_frequencies_by_instrument is not None
                and instrument_id in bar_frequencies_by_instrument
            ):
                instrument_frequency = bar_frequencies_by_instrument[instrument_id]
            has_bars = False
            last_error: str | None = None
            for probe_start, probe_end in probe_windows:
                try:
                    bars = fetcher.fetch_bars_from_cache(
                        instrument_id,
                        instrument_frequency,
                        probe_start,
                        probe_end,
                    )
                    if bars:
                        has_bars = True
                        break
                    if allow_fetch_on_miss:
                        if live_fetcher is None:
                            live_fetcher = _source_fetcher()
                        bars = live_fetcher.fetch_bars(
                            instrument_id=instrument_id,
                            frequency=instrument_frequency,
                            start=probe_start,
                            end=probe_end,
                            use_cache=True,
                            use_history_endpoint=True,
                        )
                        if bars:
                            has_bars = True
                            break
                except HTTPException:
                    raise
                except (
                    Exception
                ) as exc:  # noqa: BLE001 - per-instrument data-availability failure, isolated below
                    last_error = f"{type(exc).__name__}: {exc}"
                    logger.warning(
                        "ml_train_preflight_instrument_fetch_failed",
                        extra={
                            "instrument_id": instrument_id,
                            "probe_start": probe_start.isoformat(),
                            "probe_end": probe_end.isoformat(),
                            "error": last_error,
                        },
                    )
                    continue
            if not has_bars:
                reason = last_error if last_error is not None else "no bars returned"
                missing.append(_MissingInstrument(instrument_id, reason))
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 - storage/backend problems should be explicit
        raise HTTPException(
            status_code=503,
            detail=f"Could not verify ML bar cache through trainer fetch path: {exc}",
        ) from exc

    if missing:
        preview_items = [f"{m.instrument_id} ({m.reason})" for m in missing[:8]]
        preview = ", ".join(preview_items)
        if len(missing) > 8:
            preview += f", +{len(missing) - 8} more"
        raise HTTPException(
            status_code=400,
            detail=(
                f"ML training cannot start because the trainer bar cache returned no "
                f"{frequency} bars for {len(missing)} selected instrument(s) in probe "
                f"windows near {start_dt.date()} and {end_dt.date()}: {preview}. "
                "Refresh/rebuild the bar cache, enable supported bar auto-fetch, "
                "or choose instruments/dates with fetchable bars."
            ),
        )


_ML_EXPERIMENT_OPTIONAL_CONFIG_KEYS = {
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


def _apply_ml_experiment_overrides(config: dict[str, Any], req: MLTrainRequest) -> dict[str, Any]:
    """Apply bounded, Pydantic-validated experiment knobs to a train config."""
    overrides: dict[str, Any] = {}
    for key in sorted(_ML_EXPERIMENT_OPTIONAL_CONFIG_KEYS):
        value = getattr(req, key, None)
        if value is not None:
            config[key] = value
            overrides[key] = value

    if req.experiment:
        config["experiment"] = True
        if req.hypothesis:
            config["hypothesis"] = req.hypothesis[:1000]
        config["experiment_overrides"] = overrides
    return overrides


@app.post("/api/ml/train")
async def launch_ml_train(
    req: MLTrainRequest,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Spawn an ml train subprocess and return a job_id for progress streaming."""
    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        # Identity is resolved exclusively from the caller-supplied JWT
        # (``X-Rivus-Token``) or chat-session HMAC (``X-Session-Id``). There is
        # no IP-based / loopback identity substitution: MCP tools and internal
        # callers run on the same host but already hold the originating user's
        # session, so they forward it as ``X-Rivus-Token`` (see
        # ``rivus.mcp.tools_base._session_auth_headers``). A missing identity is
        # an authentication failure, not an anonymous caller.
        raise HTTPException(
            status_code=401,
            detail=(
                "ML training requires an authenticated Rivus session. "
                "Open the app, sign in, and retry the training request."
            ),
        )

    # Load worldview first — needed for deriving label_type, dates, and universe.
    worldview_snapshot: dict | None = None
    if req.worldview_id:
        worldview_snapshot = _pick_worldview_bundle(req.worldview_id, user_id=caller_user_id)
        if worldview_snapshot is None:
            raise HTTPException(status_code=404, detail=f"Unknown worldview_id: {req.worldview_id}")

    wv = worldview_snapshot or {}

    # Resolve label_type: explicit request value → worldview ml_label_type → global default.
    # Never silently accept a label_type that diverges from the worldview without the caller
    # explicitly overriding it.
    resolved_label_type: str = req.label_type or wv.get("ml_label_type") or _ML_DEFAULT_LABEL_TYPE

    # Translate UI label aliases to backend-valid label types. The UI exposes
    # fwd_ret_* / sign / quintile; the ML framework validates against its own
    # registry (log_return, binary, cs_rank, …).
    effective_label_type: str = resolved_label_type
    effective_horizon_bars: int = req.lookback_bars
    if resolved_label_type in _UI_LABEL_TYPE_MAP:
        mapped_type, mapped_horizon = _UI_LABEL_TYPE_MAP[resolved_label_type]
        effective_label_type = mapped_type
        if mapped_horizon is not None:
            effective_horizon_bars = mapped_horizon

    # Validate the resolved effective label type against the backend registry
    # (spec AC2). This covers stale worldview records whose ml_label_type was
    # written before _validate_ml_label_type existed at write time — without
    # this check, an invalid value launches a job that only fails minutes
    # later inside the worker (flow_framework/v3/cli/ml_cli.py).
    from flow_framework.v3.ml.label_types import _VALID_LABEL_TYPES  # noqa: PLC0415

    if effective_label_type not in _VALID_LABEL_TYPES:
        all_valid = _VALID_LABEL_TYPES | set(_UI_LABEL_TYPE_MAP.keys())
        raise HTTPException(
            status_code=400,
            detail=f"Unknown label_type {resolved_label_type!r}. Valid: {sorted(all_valid)}",
        )

    # Resolve start_date / end_date from the worldview only: the worldview is
    # the training contract, and allowing arbitrary request dates risks training
    # over OOS holdout periods. ADR-099 Rule 2(a) turns the former silent
    # discard of request dates into a loud rejection — a caller who believed
    # their window was honoured now learns it never was. Deliberately NOT a
    # containment check: honouring a request-supplied window, even a contained
    # one, reopens the surface this site exists to close.
    try:
        reject_caller_supplied_window(
            req.start_date, req.end_date, launch=ResearchLaunch.ML_TRAINING
        )
    except ResearchWindowRequestError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    training_window = resolve_research_period(wv)
    wv_start = training_window.effective_training_start
    wv_end = training_window.effective_training_end
    if wv_start is None or wv_end is None:
        raise HTTPException(
            status_code=400,
            detail=(
                "start_date / end_date not provided and the worldview has no "
                "training_start / training_end or is_period configured. "
                "Set the IS period in the Worldviews panel first."
            ),
        )
    effective_start_date: str = wv_start.isoformat()
    effective_end_date: str = wv_end.isoformat()

    # The worldview's declared universe is the only accepted training universe —
    # same ADR-099 Rule 2(a) argument as reject_caller_supplied_window above:
    # honouring a caller-supplied universe, even a set-equal one, reopens the
    # data-availability-narrowed-universe surface this launch route exists to
    # close (get_ml_training_setup's `suggested.universe` and the UI's
    # coverage-derived preset both populate this request field with a capped,
    # bar-store-derived subset — never the worldview's declaration). A caller
    # that supplies a universe must supply exactly the worldview's declared
    # one (by membership; order does not matter); anything else is refused
    # with attribution instead of silently accepted. When the caller omits the
    # field entirely, the worldview's declared universe is used automatically.
    declared_universe: List[str] = list(wv.get("universe") or [])
    # The equality check itself runs later, once ``resolved_fetch_instruments``
    # is available (see below): that resolver -- the same one that picks each
    # instrument's fetch client for this worldview -- is the only universal
    # normalizer from bare canonical id to prefixed source id, covering every
    # asset class the catalog knows about. ``canonicalize_source_id_if_needed``
    # was tried here first but only rewrites a fixed prefix allowlist (US
    # equity, okx*, binance_spot); an id like ``ashare_equity:000001.SZ`` -- the
    # exact form the ML readiness scan and the UI's MLTrainingForm.jsx submit
    # for A-share instruments -- passes through it unchanged and 400s against
    # the bare declared id ``000001`` even though it names the same
    # instrument. Deferring to ``resolved_fetch_instruments`` fixes that for
    # every asset class instead of extending the allowlist one prefix at a
    # time.
    #
    # Always the worldview's own declared universe, verbatim — including when
    # the caller's supplied universe merely matched by set-equality — so
    # instrument ordering (which flows into prefixed_instruments /
    # bar_frequencies_by_instrument below) is always canonical, never
    # dependent on caller-supplied order.
    effective_universe: List[str] = declared_universe
    if not effective_universe:
        raise HTTPException(
            status_code=400,
            detail="Worldview universe is empty — configure instruments in the Worldviews panel first",
        )

    # Resolve the declarative model backend. config["model_backend"] is now
    # load-bearing: MLTrainer resolves it through the ModelBackend registry and
    # gates training on it (see MLTrainer.__init__). Only backends with a passing
    # end-to-end walk-forward test (MLTrainer -> FoldTrainer -> ModelStore ->
    # diagnostics) are allowed here — this constant is the single source of truth
    # shared with MLTrainer.__init__'s own gate (cross-checked by
    # test_model_backend_gates_share_constant.py so they can never drift). Reject
    # unsupported backends here as an early-fail that mirrors the trainer's
    # NotImplementedError — surfacing the error at launch rather than minutes
    # later inside a worker job.
    from flow_framework.v3.ml.models.model_backend import (
        E2E_TESTED_MODEL_BACKENDS,
        ModelBackend,
    )

    # No silent default: the caller must consciously choose a model architecture.
    # A missing model_backend fails loud with the offered set (the E2E-tested
    # backends), mirroring ModelBackend.resolve's unknown-value error style.
    if req.model_backend is None:
        raise HTTPException(
            status_code=400,
            detail=(
                "model_backend is required — choose a model architecture explicitly. "
                "Valid backends: "
                f"{', '.join(sorted(b.value for b in E2E_TESTED_MODEL_BACKENDS))}."
            ),
        )
    resolved_backend = ModelBackend.resolve(req.model_backend)
    if resolved_backend not in E2E_TESTED_MODEL_BACKENDS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"model_backend={resolved_backend.value!r} is registered but has no "
                "passing end-to-end walk-forward test yet. Supported backends: "
                f"{', '.join(sorted(b.value for b in E2E_TESTED_MODEL_BACKENDS))}."
            ),
        )

    from flow_framework.v3.features.alpha_spec import (
        _DEFAULT_ML_FAMILIES,
        _DEFAULT_ML_LOOKBACK_BARS,
    )

    wv_families = tuple(wv.get("ml_families") or _DEFAULT_ML_FAMILIES)
    wv_lookback = int(wv.get("ml_lookback_bars") or _DEFAULT_ML_LOOKBACK_BARS)
    try:
        wv_bar_frequency = _worldview_bar_frequency(wv)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Bounded-experiment window: cap training/feature end at max_days after the
    # worldview's IS start, but only after validating that the resulting window
    # can structurally yield at least one retrain fold at this worldview's
    # bar_frequency. Computed here (not at effective_start_date/end_date
    # resolution, above) because it needs effective_horizon_bars (already in
    # scope) and wv_bar_frequency (just resolved) together.
    training_start = effective_start_date
    training_end = effective_end_date
    feature_end = effective_end_date
    if req.experiment and req.max_days is not None:
        # wv_lookback already folds in _DEFAULT_ML_LOOKBACK_BARS (720) when the
        # worldview has no explicit ml_lookback_bars override — using a
        # re-derived wv.get("ml_lookback_bars") here would silently drop that
        # default and under-report the true minimum window for the common
        # (no-override) case.
        try:
            min_days_needed, max_days_ceiling = _bounded_experiment_window_bounds(
                wv_bar_frequency, effective_horizon_bars, wv_lookback
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Worldview {req.worldview_id!r} cannot run a bounded ML " f"experiment: {exc}"
                ),
            ) from exc
        if req.max_days < min_days_needed:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"max_days={req.max_days} is too small for worldview "
                    f"{req.worldview_id!r} (bar_frequency={wv_bar_frequency!r}): "
                    f"this bounded experiment needs at least {min_days_needed} "
                    f"calendar days to cover retrain_interval_bars "
                    f"({effective_horizon_bars} bars) plus the feature lookback "
                    f"({wv_lookback} bars) at {wv_bar_frequency} resolution. "
                    f"Increase max_days to >= {min_days_needed}, widen the "
                    "worldview's IS period, or use non-bounded training instead."
                ),
            )
        if req.max_days > max_days_ceiling:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"max_days={req.max_days} is too large for worldview "
                    f"{req.worldview_id!r} (bar_frequency={wv_bar_frequency!r}): "
                    f"a bounded experiment may span at most {max_days_ceiling} "
                    f"calendar days, the {_MAX_BOUNDED_EXPERIMENT_BARS}-bar budget "
                    f"at {wv_bar_frequency} resolution. Reduce max_days to "
                    f"<= {max_days_ceiling} or use non-bounded training instead."
                ),
            )
        exp_start_dt = _parse_ml_date_as_utc(effective_start_date)
        requested_end_dt = _parse_ml_date_as_utc(effective_end_date)
        capped_end_dt = min(requested_end_dt, exp_start_dt + datetime.timedelta(days=req.max_days))
        feature_end = capped_end_dt.isoformat()
        training_end = feature_end

    # ML feature-compute frequency: an explicit worldview ``ml_frequency`` wins,
    # otherwise default to the worldview's own ``bar_frequency`` rather than a
    # hardcoded global 1h. A daily-only worldview thus carries a daily feature-spec
    # frequency instead of silently claiming 1h and requesting bars its
    # instruments' adapters cannot serve.
    wv_frequency = str(wv.get("ml_frequency") or wv_bar_frequency)

    # Features compute at wv_frequency for every instrument. When that differs
    # from the worldview's own bar_frequency (already validated below via
    # ``_resolve_worldview_bar_fetch_instruments``), the feature-compute
    # frequency is a second, separate set of bars this run fetches — validate
    # its availability here too, with the same fail-loud 400 naming the
    # instrument and frequency, instead of a bare error surfacing minutes into
    # the job.
    # Offloaded: catalog resolution issues one durable-store query per uncached
    # instrument, so a ~100-instrument universe would otherwise block the event
    # loop for the whole round-trip chain (this service runs one worker).
    if wv_frequency != wv_bar_frequency:
        await run_blocking(
            _resolve_worldview_bar_fetch_instruments, effective_universe, wv_frequency
        )

    bar_frequencies_by_instrument = _worldview_bar_frequencies_by_instrument(
        wv,
        effective_universe,
        wv_bar_frequency,
    )
    # Resolve each canonical instrument to its catalog-selected prefixed
    # fetch_instrument_id. This is the only bar-fetch routing path — no
    # code here selects a client from a user-supplied source value.
    resolved_fetch_instruments = await run_blocking(
        _resolve_worldview_bar_fetch_instruments,
        effective_universe,
        wv_bar_frequency,
    )
    # A caller-supplied universe must name exactly the worldview's declared
    # universe -- in either spelling: the declared bare-canonical form, or the
    # catalog-resolved prefixed fetch-id form (``resolved_fetch_instruments``,
    # just computed above) for those *same* instruments. Comparing against
    # both accepts the ML readiness scan's / MLTrainingForm.jsx's prefixed
    # default submit for any asset class the catalog resolves (crypto, US
    # equity, A-share, ...) while still refusing a genuinely different or
    # narrower universe, whose spelling won't match either accepted set.
    accepted_universe_spellings = {
        frozenset(declared_universe),
        frozenset(resolved_fetch_instruments.values()),
    }
    if req.universe and frozenset(req.universe) not in accepted_universe_spellings:
        raise HTTPException(
            status_code=400,
            detail=(
                "ML training does not accept a caller-supplied universe that diverges "
                "from the worldview's declared universe; the worldview is the training "
                f"contract. Requested universe={sorted(req.universe)!r}, worldview "
                f"{req.worldview_id!r} declares universe={sorted(declared_universe)!r}. "
                "Remediation: drop universe from the request (the worldview's declared "
                "universe is used automatically), or align it exactly with the "
                "worldview's declared universe."
            ),
        )
    prefixed_instruments = [resolved_fetch_instruments[c] for c in effective_universe]
    # Re-key frequency metadata by the resolved prefixed id, since downstream
    # bar-hydration code keys everything off config["instruments"] entries.
    bar_frequencies_by_instrument = {
        resolved_fetch_instruments[c]: f for c, f in bar_frequencies_by_instrument.items()
    }

    worldview_id_for_messages = str(wv.get("id") or req.worldview_id)
    # ADR-099 Rule 2(b): the declared universe/window either launches unchanged
    # or is refused with attribution — it is never silently re-scoped to what
    # the bar store happens to cover (see docs/architecture/v3/architecture_decisions.md
    # ADR-099). `_shared_ml_coverage_diagnostics` stays reserved for the
    # advisory readiness/suggestion surface (`_filter_readiness_for_worldview`);
    # this launch path only ever checks reality against the declaration.
    from flow_framework.v3.ml.constant import (  # noqa: PLC0415
        MIN_TRAINING_INSTRUMENTS,
        MIN_TRAINING_WINDOW_COVERAGE_DAYS,
    )

    # Scoped to exactly this launch's universe AND to `wv_bar_frequency` — the same
    # frequency `check_ml_training_bar_coverage` evaluates the report at.
    instrument_bar_coverage = await run_blocking(
        _ml_launch_bar_coverage, prefixed_instruments, wv_bar_frequency
    )
    declared_training_start = _parse_ml_date_as_utc(training_start).date()
    declared_training_end = _parse_ml_date_as_utc(training_end).date()
    # `req.lookback_bars`/`wv_lookback` are BAR counts; `check_ml_training_bar_coverage`'s
    # `min_shared_window_days` is a CALENDAR-DAY floor. Convert through the raw
    # (unpadded) bars-per-calendar-day ratio -- NOT `_min_bounded_experiment_window_days`,
    # which additionally applies a conservative 5/7 trading-calendar pad for
    # daily-or-longer frequencies. That pad is correct when the function answers
    # "how wide a window should I FETCH to guarantee enough bars" (over-estimating
    # is safe there); it is wrong here, where the result is a REJECTION FLOOR and
    # over-estimating makes real, sufficient bar coverage fail. A 24/7 crypto
    # worldview has no trading-calendar gaps at all, so padding its floor by 7/5
    # rejects perfectly adequate coverage (see ADR-099 Phase D AMEND round 2).
    min_bars_for_shared_window = max(int(req.lookback_bars), int(wv_lookback))
    min_shared_window_days = math.ceil(
        min_bars_for_shared_window / bars_per_calendar_day(wv_bar_frequency)
    )
    coverage_report = check_ml_training_bar_coverage(
        worldview_id_for_messages,
        {c: resolved_fetch_instruments[c] for c in effective_universe},
        wv_bar_frequency,
        declared_training_start,
        declared_training_end,
        instrument_bar_coverage,
        min_instruments=MIN_TRAINING_INSTRUMENTS,
        min_instrument_window_days=MIN_TRAINING_WINDOW_COVERAGE_DAYS,
        min_shared_window_days=min_shared_window_days,
    )
    if coverage_report.has_errors:
        raise HTTPException(status_code=400, detail=coverage_report.render(errors_only=True))

    config = {
        "ml_feature_spec_families": list(wv_families),
        "ml_feature_spec_frequency": wv_frequency,
        "ml_feature_spec_lookback_bars": wv_lookback,
        "label_type": effective_label_type,
        "model_backend": resolved_backend.value,
        "instruments": prefixed_instruments,
        "feature_start": effective_start_date,
        "feature_end": feature_end,
        "training_start": training_start,
        "training_end": training_end,
        "label_horizon_bars": effective_horizon_bars,
        "retrain_interval_bars": effective_horizon_bars,
        "min_train_samples": 500,
        "lgb_n_estimators": 150,
        "lgb_learning_rate": 0.03,
        "lgb_max_depth": 6,
        "lgb_num_leaves": 63,
        "lgb_feature_fraction": 0.8,
        "lgb_bagging_fraction": 0.8,
        "allow_bar_fetch_on_cache_miss": True,
        "bar_frequency": wv_bar_frequency,
        "bar_frequencies_by_instrument": bar_frequencies_by_instrument,
        "require_validation_metrics": True,
    }

    # The spec keys above are always populated from the (possibly defaulted)
    # worldview values, so the trainer must always resolve the spec from them
    # rather than a registered version hash.
    config["ml_feature_spec_version"] = "custom"

    experiment_overrides = _apply_ml_experiment_overrides(config, req)

    # Alpha-pool feature path: resolve accepted entries at launch time so the
    # worker config is self-contained (no runtime DynamoDB lookups in the worker).
    # Pinned path: caller supplies alpha_signal_ids — resolve those exact signals.
    # Unpinned path: no alpha_signal_ids — enumerate the worldview's accepted pool.
    # Both paths raise HTTP 400 immediately so failures surface at launch, not
    # minutes later inside a running worker job.
    if req.feature_source == FEATURE_SOURCE_ALPHA_POOL:
        if not req.worldview_id:
            raise HTTPException(
                status_code=400,
                detail="worldview_id is required for alpha-pool ML training",
            )
        config["include_alpha_pool"] = True
        if req.alpha_signal_ids:
            config["alpha_signal_ids"] = list(req.alpha_signal_ids)
            if req.alpha_pool_top_n is None:
                config["alpha_pool_top_n"] = len(req.alpha_signal_ids)
            config["alpha_pool_entries"] = _ml_alpha_pool_entries_for_job(
                req.worldview_id,
                req.alpha_signal_ids,
            )
        else:
            if req.alpha_pool_top_n is not None:
                config["alpha_pool_top_n"] = req.alpha_pool_top_n
            # RV-alpha-pool-missing-signal-path-6f2c: heal broken accepted rows
            # (accepted without a persisted signal_store_path) before the launch
            # guard runs, so it sees a clean pool. The guard below is unchanged
            # and still fails loud for any residual problem (defense-in-depth).
            _repair_worldview_accepted_missing_signal_store_path(req.worldview_id)
            config["alpha_pool_entries"] = _ml_accepted_pool_entries_for_worldview_or_raise(
                req.worldview_id,
                req.alpha_pool_top_n,
            )
        signal_errors = _ml_alpha_pool_signal_resolution_errors(
            config["alpha_pool_entries"],
            instruments=prefixed_instruments,
            training_start=training_start,
            training_end=training_end,
        )
        if signal_errors:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"alpha-pool ML training for worldview {req.worldview_id!r} could not "
                    "resolve or cover the requested signal_store_path parquet data. Verify "
                    "the accepted alpha signals exist in the configured S3/runtime storage "
                    "and cover the ML training window before launching. "
                    f"Unresolved signal(s): {signal_errors[:10]}"
                ),
            )

        # RV-alpha-pool-signal-coverage-gap-2026-07-21: catch a whole-pool
        # signal-coverage gap at launch time (both pinned and unpinned paths,
        # hence placed after the if/else above closes) instead of letting the
        # job dispatch and fail deep inside MLTrainer.train() with a generic
        # InsufficientDataError.
        _preflight_alpha_pool_signal_coverage_or_raise(
            config["alpha_pool_entries"],
            req.worldview_id,
            training_start,
            training_end,
        )

    # ADR-099 Rule 2(b) — contract-vs-reality preflight for ML training, the third
    # launch path (after backtest submission and campaign creation) to run the
    # shared worldview data-contract gate. Placed AFTER the alpha-pool block so an
    # alpha_pool launch can hand the gate its already-resolved pool: the per-alpha
    # ALPHA_SIGNAL_COVERAGE check is opt-in on exactly that input, and every other
    # feature_source simply passes None and does not get it.
    #
    # It does NOT replace _preflight_alpha_pool_signal_coverage_or_raise above:
    # that gate BLOCKS a whole-pool zero-overlap launch (an ERROR), this one
    # SURFACES per-alpha partial coverage (a WARNING the launcher tolerates by
    # zero-imputing). Both run, in that order.
    #
    # bar_root stays None here: ML bars are prewarmed by the compute worker's own
    # per-job scratch downstream, so nothing is materialized at launch time.
    # Rejection is on ERROR severity only.
    from rivus.worldview_contract import AlphaPoolCoverageInput, validate_worldview_contract

    alpha_pool_coverage_input: Optional[AlphaPoolCoverageInput] = None
    if req.feature_source == FEATURE_SOURCE_ALPHA_POOL and config["alpha_pool_entries"]:
        alpha_pool_coverage_input = AlphaPoolCoverageInput(
            # The SAME worldview id the pool was resolved against and the
            # whole-pool ERROR gate above used, so both read the same parquet.
            worldview_id=req.worldview_id,
            entries=tuple(config["alpha_pool_entries"]),
            training_start=_parse_ml_date_as_utc(training_start).date(),
            training_end=_parse_ml_date_as_utc(training_end).date(),
            backend=get_storage_backend_for_correlations(),
        )
    contract_report = await run_blocking(
        validate_worldview_contract, wv, alpha_pool_coverage=alpha_pool_coverage_input
    )
    if contract_report.has_errors:
        raise HTTPException(status_code=422, detail=contract_report.render(errors_only=True))

    # Validate and resolve model_id + version identity.
    # model_id is validated: 1–80 printable non-control characters.
    # version auto-increments per model_id when not supplied by the caller.
    # The read-compute-write is done under _ml_jobs_version_lock to prevent
    # concurrent requests from picking the same version for the same model_id.
    run_model_id: Optional[str] = None
    run_version: Optional[int] = None
    run_name: Optional[str] = None
    if req.model_id is not None:
        stripped = req.model_id.strip()
        if not stripped or len(stripped) > 80 or not stripped.isprintable():
            raise HTTPException(
                status_code=400,
                detail="model_id must be 1–80 printable non-control characters",
            )
        run_model_id = stripped

    # Forward identity context into the persisted training config so the
    # compute worker receives ``user_id`` and ``worldview_id`` from the job
    # store — required by the worldview-user-spine validator.
    config["user_id"] = caller_user_id
    config["worldview_id"] = req.worldview_id
    config["run_labels_phase"] = req.run_labels_phase
    if worldview_snapshot is not None:
        config["worldview_snapshot"] = worldview_snapshot

    # ADR-031 §8.2 — thread user-code source refs into the worker config so the
    # trainer materializes them into a user-scoped namespace. Only set when
    # supplied so the built-in-only path stays untouched.
    if req.feature_source_refs:
        config["feature_source_refs"] = list(req.feature_source_refs)
    if req.label_source_ref:
        config["label_source_ref"] = req.label_source_ref

    # The feature-store coverage diagnostic used to run here too. Its only
    # consumer on this path was:
    #
    #     if feature_diagnostics.blocking and not bool(
    #         config.get("allow_bar_fetch_on_cache_miss")
    #     ):
    #
    # and that second operand is a constant. `allow_bar_fetch_on_cache_miss` is
    # hardcoded True into `config` above, and it is not in
    # `_ML_EXPERIMENT_OPTIONAL_CONFIG_KEYS`, so `_apply_ml_experiment_overrides`
    # cannot change it either. The branch was therefore unreachable, and the
    # diagnostic it guarded cost a sequential AlphaStore.load + FeatureStore.load
    # per instrument — ~204 store reads for a 102-instrument worldview — to
    # compute a value that could not alter the outcome. Removing it is behaviour
    # preserving.
    #
    # `_ml_feature_store_coverage_diagnostics` itself STAYS: the readiness
    # surface is a live consumer, and `.blocking` there is a real computed
    # property (not a constant), so nothing about that path changes.

    await run_blocking(
        _preflight_ml_training_bar_fetch,
        prefixed_instruments,
        effective_start_date,
        feature_end,
        frequency=str(config["bar_frequency"]),
        allow_fetch_on_miss=bool(config.get("allow_bar_fetch_on_cache_miss")),
        bar_frequencies_by_instrument=config["bar_frequencies_by_instrument"],
    )
    worker_url = _get_compute_worker_url()
    _require_internal_worker_auth_configured()

    started_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    with _ml_jobs_version_lock:
        if run_model_id is not None:
            run_version = (
                req.version if req.version is not None else _next_model_version(run_model_id)
            )
            # Block caller-supplied duplicate (model_id, version) pairs.
            # Auto-incremented versions are always max+1 and cannot conflict.
            if req.version is not None:
                for existing in _ml_jobs.values():
                    if (
                        existing.get("model_id") == run_model_id
                        and existing.get("version") == run_version
                    ):
                        raise HTTPException(
                            status_code=409,
                            detail=f"A job with model_id={run_model_id!r} version={run_version} already exists",
                        )
            run_name = req.name or f"{run_model_id} v{run_version}"

        job_id = _make_ml_job_id(run_model_id, run_version)
        # ML research often launches comparison and alpha-pool validation jobs in
        # parallel. Do not reserve a per-user JobKind.ML_TRAIN admission slot here;
        # explicit (model_id, version) conflicts remain guarded above, and the
        # worker/platform owns physical capacity.
        reservation = None
        # Thread the platform-assigned globally-unique job_id into the worker
        # config. MLTrainer keys its per-run user-code scratch tree by this id
        # (ADR-031 §8.2), mirroring the alpha-eval worker; model_id/worldview_id
        # are shared and unsafe for scratch isolation across concurrent jobs.
        config["job_id"] = job_id

        job_entry = {
            "job_id": job_id,
            # Discriminator for ``RivusJobStore.restore_into_memory`` — without
            # this tag, backfill/tune ghosts would contaminate ``_ml_jobs`` on
            # every server restart (they share ``jobs/`` on disk).
            "job_type": "ml_train",
            "model_id": run_model_id,
            "version": run_version,
            # Derived human-readable label: "{model_id} v{version}" or None for CLI jobs.
            "name": run_name,
            "status": "running",
            # Starts at "labels" when run_labels_phase=True (Phase 0 runs first),
            # otherwise "features" (the default first phase). Advances through
            # "features" → "training", or to "*_failed" on error.
            "phase": "labels" if req.run_labels_phase else "features",
            "logs": [],
            "created_at": started_at,
            "started_at": started_at,
            "config_path": None,
            "label_type": req.label_type,
            "universe": effective_universe,
            "feature_source": req.feature_source,
            "alpha_signal_ids": req.alpha_signal_ids or [],
            "feature_source_refs": list(req.feature_source_refs or []),
            "label_source_ref": req.label_source_ref,
            "arch": req.arch,
            # The consciously-chosen model architecture (E2E-tested backend).
            # Persisted so re-launchers (rolling retrain, campaign final training)
            # can forward the original explicit choice instead of re-defaulting.
            "model_backend": resolved_backend.value,
            "arch_params": req.arch_params,
            "label_params": req.label_params,
            "splits": req.splits,
            "train_start": training_start,
            "train_end": training_end,
            "lookback_bars": req.lookback_bars,
            "worldview_id": req.worldview_id,
            "is_sharpe": None,
            "oos_sharpe": None,
            "error": None,
            "run_labels_phase": req.run_labels_phase,
            "experiment": bool(req.experiment),
            "hypothesis": req.hypothesis,
            "experiment_overrides": experiment_overrides,
            # Ownership tag — populated from the caller's session.
            "user_id": caller_user_id,
            **_resource_job_reservation_fields(reservation),
        }
        _ml_jobs[job_id] = job_entry
        # Capture snapshot for disk write inside the lock so meta_for_disk
        # is consistent with what was just inserted into _ml_jobs.
        meta_for_disk = {k: v for k, v in job_entry.items() if k != "logs"}

    # ML jobs are surfaced in ``GET /api/jobs`` by scanning the ml-jobs
    # namespace of the job store — no separate registry write is needed.
    if req.experiment and req.worldview_id:
        try:
            append_ml_research_experiment(
                store=_get_user_store(caller_user_id),
                worldview_id=req.worldview_id,
                job_id=job_id,
                started_at=started_at,
                hypothesis=req.hypothesis or "",
                label_type=req.label_type,
                lookback_bars=req.lookback_bars,
                feature_source=req.feature_source,
                training_start=training_start,
                training_end=training_end,
                universe_count=len(effective_universe),
                alpha_signal_ids=list(req.alpha_signal_ids or []),
                experiment_overrides=experiment_overrides,
            )
        except Exception as exc:  # noqa: BLE001 - job store remains authoritative.
            logger.warning(
                "ml_research_ledger_append_failed",
                extra={"job_id": job_id, "worldview_id": req.worldview_id, "error": str(exc)},
            )

    _start_ml_dispatcher_thread(job_id, config, caller_user_id, meta_for_disk, worker_url)
    _invalidate_cache("jobs_list_all")
    return {"job_id": job_id, "status": "running"}


def _summarize_compute_jobs_for_tray(caller_user_id: str) -> tuple[list[dict[str, Any]], bool]:
    """Return (compute-IC job summaries for the JobsTray, hydrating).

    Routed through the same non-blocking ``_SwrCache`` (ADR-211) as the
    ml_jobs/backtest lists so a cold DynamoDB GSI scan never blocks
    GET /api/ml/jobs. ``max_age=JOBS_LIST_CACHE_TTL`` preserves the previous
    TTL-based staleness bound.

    Cache invalidation: the only server-side endpoint that mutates eval-job
    state is ``cancel_unified_job`` (job-type-agnostic), which drops the
    caller's cached tray entry via ``_compute_jobs_tray_cache.invalidate``.
    Eval-job *dispatch* and *completion* are owned by the compute worker, not
    this process, so the TTL (not an explicit invalidation) bounds staleness
    for those transitions. The ML-train sites that invalidate
    ``jobs_list_all`` (launch_ml_train, _mark_ml_job_failed) never touch eval
    jobs, so they do not invalidate here.
    """
    value, hydrating = _compute_jobs_tray_cache.read(caller_user_id, max_age=JOBS_LIST_CACHE_TTL)
    return value or [], hydrating


def _fetch_compute_jobs_for_tray(caller_user_id: str) -> list[dict[str, Any]]:
    """Uncached inner read for ``_summarize_compute_jobs_for_tray``."""
    can_read_all = _caller_is_admin(caller_user_id)
    store = _get_job_store()
    result: list[dict[str, Any]] = []
    try:
        entries = list(store.list_eval_jobs_for_user(caller_user_id))
    except Exception as exc:  # noqa: BLE001 - tray is best-effort; must not break ML jobs list
        logger.warning("compute_jobs tray: list_eval_jobs_for_user failed: %s", exc)
        return result
    for job_id, meta in entries:
        if not isinstance(meta, dict):
            continue
        if not can_read_all and not _ownership_check_read(caller_user_id, meta.get("user_id")):
            continue
        raw_status = str(meta.get("status") or "running").lower()
        if raw_status in {"completed", "complete"}:
            state = "done"
        elif raw_status == "failed":
            state = "failed"
        elif raw_status in {"interrupted", "cancelled"}:
            state = "interrupted"
        else:
            state = "running"
        campaign_id = str(meta.get("campaign_id") or "")
        alpha_family = str(meta.get("alpha_family") or "")
        if campaign_id:
            name = f"Computing Alpha... — {campaign_id}"
        elif alpha_family:
            name = f"Computing Alpha... — {alpha_family}"
        else:
            name = f"Computing Alpha... — {job_id}"
        result.append(
            {
                "job_id": str(job_id),
                "kind": "compute_ic",
                "name": name,
                "worldview_id": meta.get("worldview_id"),
                "campaign_id": campaign_id or None,
                "state": state,
                "started_at": meta.get("started_at"),
                "finished_at": meta.get("finished_at"),
            }
        )
    return result


_compute_jobs_tray_cache: _SwrCache[list[dict[str, Any]]] = _SwrCache(
    max_entries=_DURABLE_JOB_LIST_CACHE_MAX_SCOPES,
    loader=_fetch_compute_jobs_for_tray,
    thread_name_prefix="compute-tray-hydrate",
)


def _summarize_campaigns_for_tray(caller_user_id: str) -> list[dict[str, Any]]:
    """Return running / recently-terminal autoresearch campaign summaries for the JobsTray."""
    can_read_all = _caller_is_admin(caller_user_id)
    result: list[dict[str, Any]] = []
    for job in _autoresearch_jobs.values():
        if not isinstance(job, dict):
            continue
        if job.get(CAMPAIGN_TYPE_FIELD) == ML_RESEARCH_CAMPAIGN_TYPE:
            continue
        if not can_read_all and not _ownership_check_read(caller_user_id, job.get("user_id")):
            continue
        raw_status = str(job.get("status") or "running").lower()
        if raw_status in {"complete", "completed"}:
            state = "done"
        elif raw_status == "failed":
            state = "failed"
        elif raw_status in {"interrupted", "cancelled"}:
            state = "interrupted"
        else:
            state = "running"
        campaign_id = str(job.get("campaign_id") or job.get("job_id") or "")
        description = str(job.get("description") or "")
        name = (
            f"Alpha Mining Campaign — {description[:40]}"
            if description
            else f"Alpha Mining Campaign — {campaign_id}"
        )
        result.append(
            {
                "job_id": campaign_id,
                "kind": "mining",
                "name": name,
                "worldview_id": job.get("worldview_id"),
                "campaign_id": campaign_id or None,
                "state": state,
                "started_at": job.get("started_at"),
                "finished_at": job.get("finished_at"),
            }
        )
    return result


@app.get("/api/ml/jobs")
async def list_ml_jobs(
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return all in-memory ML training jobs, most recent first.

    The ML Training view hits this on mount to hydrate running jobs that were
    started in a previous navigation cycle. Log bodies are not included —
    callers must fetch /api/ml/jobs/{job_id} for full logs.

    Additional fields (backward-compatible, additive):
    - ``compute_jobs``: list of compute-IC job summaries for the JobsTray
    - ``campaigns``: list of autoresearch campaign summaries for the JobsTray
    """
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    cache_scope = _ml_jobs_read_scope(caller_user_id)

    def _summarize_job(j: dict) -> dict:
        # fold_diagnostics / target_stats are populated by
        # _populate_job_from_diagnostics() after `ml train` exits 0. While a
        # job is still running these fields default to [] / None and the UI
        # renders em-dashes — the correct graceful-degradation path.
        fold_history = [
            {
                "fold_idx": f.get("fold_idx", 0),
                "train_loss": f.get("train_loss"),
                "val_loss": f.get("val_loss"),
                "val_ic": f.get("val_ic"),
                "n_train": f.get("n_train"),
                "n_val": f.get("n_val"),
            }
            for f in (j.get("fold_diagnostics") or [])
        ]
        target_stats = j.get("target_stats") or {}
        label_distribution = {
            "mean": target_stats.get("mean"),
            "std": target_stats.get("std"),
            "pct_positive": target_stats.get("pct_positive"),
        }
        val_ics = [f["val_ic"] for f in fold_history if f.get("val_ic") is not None]
        if val_ics:
            prediction_stats: dict | None = {
                "count": len(val_ics),
                "mean": statistics.mean(val_ics),
                "std": statistics.stdev(val_ics) if len(val_ics) > 1 else 0.0,
                "min": min(val_ics),
                "max": max(val_ics),
                "p50": statistics.median(val_ics),
            }
        else:
            prediction_stats = None
        return {
            "job_id": j["job_id"],
            "job_type": j.get("job_type", "ml_train"),
            "model_id": j.get("model_id"),
            "model_version": j.get("model_version"),
            "version": j.get("version"),
            "name": j.get("name"),
            "status": j["status"],
            "phase": j.get("phase"),
            "phase_timings": j.get("phase_timings"),
            "started_at": j.get("started_at"),
            "finished_at": j.get("finished_at"),
            "label_type": j.get("label_type"),
            "universe": j.get("universe", []),
            "feature_source": j.get("feature_source"),
            "arch": j.get("arch"),
            # The explicitly-chosen ModelBackend the launch resolved. Recorded on
            # the row since launch but never surfaced, so every read of a job
            # looked like it had no model architecture (only the free-form legacy
            # ``arch`` field was returned, and launchers do not set it).
            "model_backend": j.get("model_backend"),
            "worldview_id": j.get("worldview_id"),
            "is_sharpe": j.get("is_sharpe"),
            "oos_sharpe": j.get("oos_sharpe"),
            "log_lines": len(j.get("logs", [])),
            "error": j.get("error"),
            "fold_history": fold_history,
            "label_distribution": label_distribution,
            "prediction_stats": prediction_stats,
            "folds_completed": j.get("folds_completed", 0),
            "total_folds": j.get("total_folds", 0),
            "val_ic": j.get("val_ic"),
            "icir": j.get("icir"),
            "hit_rate": j.get("hit_rate"),
            "feature_importance": j.get("feature_importance") or [],
        }

    def _build() -> dict[str, Any]:
        can_read_all = _caller_is_admin(caller_user_id)
        all_jobs, ml_jobs_hydrating = _collect_ml_jobs_for_read(caller_user_id)
        jobs = [
            j
            for j in all_jobs
            if can_read_all or _ownership_check_read(caller_user_id, j.get("user_id"))
        ]
        compute_jobs, compute_hydrating = _summarize_compute_jobs_for_tray(caller_user_id)
        return {
            "jobs": [_summarize_job(j) for j in jobs],
            "compute_jobs": compute_jobs,
            "campaigns": _summarize_campaigns_for_tray(caller_user_id),
            "hydrating": ml_jobs_hydrating or compute_hydrating,
        }

    if not _ml_jobs_cache.hydrated(cache_scope):
        return await asyncio.to_thread(_build)

    return await asyncio.to_thread(
        _cached,
        f"ml_jobs:{cache_scope}",
        JOBS_LIST_CACHE_TTL,
        _build,
    )


_ML_JOB_PATCH_ALLOWED_FIELDS: frozenset[str] = frozenset(
    {"status", "phase", "error", "finished_at"}
)
_ML_JOB_VALID_STATUSES: frozenset[str] = frozenset(
    {"cancelled", "complete", "failed", "interrupted"}
)


@app.patch("/api/ml/jobs/{job_id}")
async def patch_ml_job(
    job_id: str,
    body: dict = Body(...),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Update an ML job's status/phase/error/finished_at (ADR-014).

    Workers (in-process today, distributed later) can PATCH job state through
    this endpoint without sharing the in-process ``_ml_jobs`` dict. Any
    accepted update is mirrored to the file-backed job store so the change
    survives a server restart.
    """
    job = await run_blocking(_load_ml_job_for_read, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="ML job not found")
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    if not _ownership_check_write(caller_user_id, job.get("user_id")):
        raise HTTPException(
            status_code=403,
            detail="Caller does not own this ML job",
        )

    updates: dict[str, Any] = {k: body[k] for k in _ML_JOB_PATCH_ALLOWED_FIELDS if k in body}
    if not updates:
        raise HTTPException(
            status_code=400,
            detail=(
                "no valid fields to update — accepted: "
                + ", ".join(sorted(_ML_JOB_PATCH_ALLOWED_FIELDS))
            ),
        )
    if "status" in updates and updates["status"] not in _ML_JOB_VALID_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=(
                f"invalid status '{updates['status']}' — must be one of "
                + ", ".join(sorted(_ML_JOB_VALID_STATUSES))
            ),
        )

    # Reject cancel attempts on already-terminal jobs. Without this guard the
    # bulk-cancel UI would flip "complete"/"failed" rows back to "cancelled"
    # just because they were selected when the user pressed Cancel.
    if "status" in updates and updates["status"] == "cancelled":
        current = job.get("status", "")
        terminal = {"complete", "failed", "interrupted"}
        if current in terminal:
            raise HTTPException(
                status_code=409,
                detail=f"Cannot cancel a job in terminal state '{current}'",
            )

    # In-memory mutation first (so any concurrent reader sees the update),
    # then mirror to disk. Both are best-effort independent operations —
    # an on-disk write failure should not undo the in-memory change.
    for k, v in updates.items():
        job[k] = v
    try:
        if job.get("job_type") == "ml_labels":
            await run_blocking(lambda: _get_job_store().update_label_meta(job_id, updates))
        else:
            await run_blocking(lambda: _get_job_store().update_meta(job_id, updates))
    except Exception as exc:  # noqa: BLE001 — persistence is best-effort
        logger.warning("job_store.update_meta failed for %s: %s", job_id, exc)
    if "status" in updates:
        _release_resource_job_if_terminal(job)
    _invalidate_cache_prefix("ml_jobs:")

    return {
        "job_id": job["job_id"],
        "model_id": job.get("model_id"),
        "version": job.get("version"),
        "name": job.get("name"),
        "status": job["status"],
        "phase": job.get("phase"),
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "label_type": job.get("label_type"),
        "universe": job.get("universe", []),
        "feature_source": job.get("feature_source"),
        "log_lines": len(job.get("logs", [])),
        "error": job.get("error"),
    }


@app.delete("/api/ml/jobs", status_code=204)
async def delete_all_ml_jobs(
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Clear all ML training jobs visible to the caller from memory and disk.

    Skips actively running/queued jobs (they must be cancelled first).
    Intended for housekeeping — clears the accumulated history.

    Best-effort read (ADR-211): this reads through the same non-blocking
    ``_collect_ml_jobs_for_read`` as the list endpoint, so on a cold/evicted
    scope it may only see the in-memory job set until the background durable
    load lands — a job durably persisted in the last refresh window can
    survive this call. This was already true before ADR-211 (jobs can be
    created between list and delete regardless of caching), and it is not a
    double-processing risk: deletion is by job_id and idempotent.
    """
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)

    def _delete_all() -> None:
        jobs, _hydrating = _collect_ml_jobs_for_read(caller_user_id)
        to_delete = [
            j["job_id"]
            for j in jobs
            if _ownership_check_read(caller_user_id, j.get("user_id"))
            and j.get("status") not in {"running", "queued"}
        ]
        for job_id in to_delete:
            job_entry = _ml_jobs.pop(job_id, None)
            try:
                if (job_entry or {}).get("job_type") == "ml_labels":
                    _get_job_store().delete_label_job(job_id)
                else:
                    _get_job_store().delete_job(job_id)
            except Exception:
                pass

    await run_blocking(_delete_all)
    _invalidate_cache_prefix("ml_jobs:")


@app.delete("/api/ml/jobs/{job_id}", status_code=204)
async def delete_ml_job(
    job_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Remove an ML training job from memory and from the job store on disk.

    Only the job owner (or an anonymous caller for anonymous jobs) may delete.
    Active (running) jobs must be cancelled before deletion.
    """
    job = await run_blocking(_load_ml_job_for_read, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="ML job not found")
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    if not _ownership_check_read(caller_user_id, job.get("user_id")):
        raise HTTPException(status_code=403, detail="Caller does not own this ML job")
    if job.get("status") in {"running", "queued"}:
        raise HTTPException(status_code=409, detail="Cancel the job before deleting it")
    _ml_jobs.pop(job_id, None)
    try:
        if job.get("job_type") == "ml_labels":
            await run_blocking(lambda: _get_job_store().delete_label_job(job_id))
        else:
            await run_blocking(lambda: _get_job_store().delete_job(job_id))
    except Exception:
        pass  # best-effort — job is already gone from memory
    _invalidate_cache_prefix("ml_jobs:")


def _load_n_total_samples_for_model_version(
    user_id: Optional[str], worldview_id: Optional[str], model_version: str
) -> Optional[int]:
    """Return ``DiagnosticsReport.n_total_samples`` for one model version.

    An on-demand read from the same durable ``DiagnosticsStore``
    ``_project_diagnostics_report`` uses — survives restarts without any job
    metadata whitelist change. Returns ``None`` when the report was never
    computed (the expected case for a job still in progress or one whose
    diagnostics never ran). No try/except: ``.exists()`` is the guard for
    that expected case; if it returns True and ``.load()`` still fails, that
    is a real bug and must surface, not be swallowed.
    """
    if not user_id or not worldview_id:
        return None
    from flow_framework.v3.ml.diagnostics_store import DiagnosticsStore

    store = DiagnosticsStore(user_id=str(user_id), worldview_id=str(worldview_id))
    if not store.exists(model_version):
        return None
    return store.load(model_version).n_total_samples


@app.get("/api/ml/jobs/{job_id}")
async def get_ml_job(
    job_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    job = await run_blocking(_load_ml_job_for_read, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="ML job not found")
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    if not _ownership_check_read(caller_user_id, job.get("user_id")):
        raise HTTPException(status_code=403, detail="Caller cannot read this ML job")
    if job.get("status") not in _ML_ACTIVE_STATUSES:
        job = await run_blocking(_merge_ml_job_config_for_read, job_id, job)

    # Extract per-fold diagnostics so the UI can show TRAIN/VAL loss KPIs
    # alongside the running fold curve. Fields default to None when the
    # backend trainer hasn't emitted them yet — the UI renders an em-dash.
    fold_history: list[dict] = []
    for fold in job.get("fold_diagnostics", []) or []:
        fold_history.append(
            {
                "fold_idx": fold.get("fold_idx", 0),
                "train_loss": fold.get("train_loss"),
                "val_loss": fold.get("val_loss"),
                "val_ic": fold.get("val_ic"),
                "n_train": fold.get("n_train"),
                "n_val": fold.get("n_val"),
            }
        )

    # Label distribution from target_stats. The trainer populates
    # ``target_stats`` after computing the labels for the run; the UI
    # renders the LABEL DIST KPI (% positive plus mean) from this dict.
    target_stats = job.get("target_stats", {}) or {}
    label_distribution = {
        "mean": target_stats.get("mean"),
        "std": target_stats.get("std"),
        "pct_positive": target_stats.get("pct_positive"),
    }

    # Prediction stats from per-fold val_ic values (cross-fold IC summary).
    val_ics = [f["val_ic"] for f in fold_history if f.get("val_ic") is not None]
    if val_ics:
        prediction_stats = {
            "count": len(val_ics),
            "mean": statistics.mean(val_ics),
            "std": statistics.stdev(val_ics) if len(val_ics) > 1 else 0.0,
            "min": min(val_ics),
            "max": max(val_ics),
            "p50": statistics.median(val_ics),
        }
    else:
        prediction_stats = None

    lv = job.get("latest_fold_ic")
    mv = job.get("mean_val_ic_so_far")

    # Anti-overfitting Layer 10: n_total_samples reaches the gate dag_ml._gate_check
    # polls via this on-demand DiagnosticsStore read (RV-antioverfit-gate-wiring-9c72).
    model_version = job.get("model_version")
    n_total_samples = (
        await run_blocking(
            _load_n_total_samples_for_model_version,
            job.get("user_id"),
            job.get("worldview_id"),
            model_version,
        )
        if model_version
        else None
    )

    return {
        "job_id": job["job_id"],
        "n_total_samples": n_total_samples,
        "model_id": job.get("model_id"),
        "model_version": job.get("model_version"),
        "version": job.get("version"),
        "name": job.get("name"),
        "status": job["status"],
        "phase": job.get("phase"),
        "logs": list(job.get("logs") or []),
        "started_at": job["started_at"],
        "finished_at": job.get("finished_at"),
        "label_type": job.get("label_type"),
        "universe": job.get("universe", []),
        "feature_source": job.get("feature_source"),
        "arch": job.get("arch"),
        # See the list endpoint: model_backend is the resolved architecture the
        # launch actually used; ``arch`` is the optional legacy free-form field.
        "model_backend": job.get("model_backend"),
        "worldview_id": job.get("worldview_id"),
        "is_sharpe": job.get("is_sharpe"),
        "oos_sharpe": job.get("oos_sharpe"),
        "error": job.get("error"),
        "fold_history": fold_history,
        "label_distribution": label_distribution,
        "prediction_stats": prediction_stats,
        "folds_completed": job.get("folds_completed", 0),
        "current_fold": job.get("folds_completed", 0),
        "total_folds": job.get("total_folds", 0),
        "fold_ics": [None if x is None or math.isnan(x) else x for x in job.get("fold_ics", [])],
        "latest_fold_ic": None if lv is not None and math.isnan(lv) else lv,
        "mean_val_ic_so_far": None if mv is not None and math.isnan(mv) else mv,
        "val_ic": job.get("val_ic"),
        "icir": job.get("icir"),
        "hit_rate": job.get("hit_rate"),
        "feature_importance": job.get("feature_importance") or [],
        "fold_diagnostics": job.get("fold_diagnostics") or [],
        "target_stats": job.get("target_stats") or {},
        "train_start": job.get("train_start"),
        "train_end": job.get("train_end"),
        "oos_ic": job.get("oos_ic"),
        "oos_icir": job.get("oos_icir"),
        "rank_ic": job.get("rank_ic"),
        "alpha_signal_ids": job.get("alpha_signal_ids") or [],
        "arch_params": job.get("arch_params"),
        "label_params": job.get("label_params"),
        "splits": job.get("splits"),
        "lookback_bars": job.get("lookback_bars"),
        "phase_timings": job.get("phase_timings") or {},
    }


@app.get("/api/ml/jobs/{job_id}/stream")
async def stream_ml_job(job_id: str):
    """Stream log lines from an ml train job using a cursor over the log list."""

    job = _ml_jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="ML job not found")

    worker_url = _get_compute_worker_url()
    return EventSourceResponse(_worker_log_sse_generator(worker_url, job_id))


@app.post("/api/ml/models/{model_id}/set-active")
async def set_active_ml_model(model_id: str):
    if not model_id.strip():
        raise HTTPException(status_code=400, detail="model_id is required")
    _get_ml_model_storage_backend().write_bytes(
        f"{MODEL_ROOT_PREFIX}/{_ML_ACTIVE_MODEL_FILENAME}",
        model_id.strip().encode("utf-8"),
    )
    # Active flag is part of the cached payload -- drop it so the next
    # listing reflects the new active model.
    _invalidate_ml_model_caches()
    return {"model_id": model_id, "is_active": True}


# ---------------------------------------------------------------------------
# Strategy Tuning — /api/tune/*
# ---------------------------------------------------------------------------

# In-memory read model for the tune views. Tune jobs execute on the compute
# worker (``_dispatch_to_worker(..., "tune")`` -> ``runner._run_tune_direct``);
# the server never spawns a tune subprocess and therefore never owns — or
# records — a tune pid (ADR-100).
_tune_jobs: dict = {}


class TuneRequest(BaseModel):
    strategy_id: str
    start_date: str
    end_date: str
    n_trials: int = 20
    instruments: list[str]
    initial_capital: int


@app.post("/api/tune/run")
async def launch_tune_job(
    req: TuneRequest,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Spawn an Optuna backtest optimization job and return a job_id."""
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    if not req.instruments:
        raise HTTPException(status_code=422, detail="instruments required")
    config = {
        "mode": "backtest",
        "strategy_name": req.strategy_id,
        "backtest_start": req.start_date,
        "backtest_end": req.end_date,
        "optimize": True,
        "n_trials": req.n_trials,
        "initial_capital": req.initial_capital,
        "instruments": req.instruments,
        "max_historical_bars": 1000,
        "limit_order_ttl_bars": 5,
    }

    job_id = uuid.uuid4().hex[:8]
    reservation = _reserve_resource_job(
        caller_user_id,
        JobKind.TUNE,
        operation_id=f"tune:{job_id}",
    )
    _tune_started_at = datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ"
    )
    _tune_jobs[job_id] = {
        "job_id": job_id,
        # Discriminator for ``RivusJobStore.restore_into_memory`` — keeps
        # tune jobs out of the ML jobs list on server restart.
        "job_type": "tune",
        "strategy_id": req.strategy_id,
        "start_date": req.start_date,
        "end_date": req.end_date,
        "n_trials": req.n_trials,
        "status": "running",
        "logs": [],
        "created_at": _tune_started_at,
        "started_at": _tune_started_at,
        "user_id": caller_user_id,
        **_resource_job_reservation_fields(reservation),
    }

    # Persist the initial state to the tune-jobs namespace so a server restart
    # before the worker writes anything still surfaces the tune job, and so the
    # worker can read the full ``config`` it dispatches via ``get_tune_meta``.
    try:
        meta_for_disk = {k: v for k, v in _tune_jobs[job_id].items() if k != "logs"}
        meta_for_disk["config"] = config
        await run_blocking(lambda: _get_job_store().create_tune_job(job_id, meta_for_disk))
    except Exception as exc:  # noqa: BLE001 — persistence is best-effort
        logger.warning("tune job_store.create_tune_job failed for %s: %s", job_id, exc)

    try:
        await run_blocking(_dispatch_to_worker, _get_compute_worker_url(), job_id, "tune")
    except (HTTPException, RuntimeError, OSError) as exc:
        _release_resource_job_from_meta(_resource_job_reservation_fields(reservation))
        _tune_jobs.pop(job_id, None)
        raise exc

    return {"job_id": job_id, "status": "running"}


@app.get("/api/tune/strategies")
async def get_tune_strategies(
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return available strategies for strategy tuning.

    Scoped per-user (cached as ``deploy_templates:{user_id}``); empty list
    when no auth token is supplied (the tune view renders an empty state
    until the user logs in).
    """
    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        return {"strategies": []}
    cache_key = f"deploy_templates:{caller_user_id}"
    templates = await run_blocking(
        _cached,
        cache_key,
        DEPLOY_TEMPLATES_CACHE_TTL,
        lambda: _scan_user_strategies(caller_user_id),
    )
    return {"strategies": templates}


@app.get("/api/tune/jobs")
async def list_tune_jobs(
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """List all tune jobs visible to the caller, most recent first."""
    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    jobs = sorted(
        _filter_by_owner(list(_tune_jobs.values()), caller_user_id),
        key=lambda j: j.get("started_at") or "",
        reverse=True,
    )
    return {
        "jobs": [
            {
                "job_id": j["job_id"],
                "strategy_id": j.get("strategy_id"),
                "status": j["status"],
                "started_at": j.get("started_at"),
                "finished_at": j.get("finished_at"),
                "log_lines": len(j.get("logs", [])),
                "n_trials": j.get("n_trials"),
            }
            for j in jobs
        ]
    }


@app.get("/api/tune/jobs/{job_id}")
async def get_tune_job(
    job_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return a tune job with full log buffer."""
    job = _tune_jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Tune job not found")
    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if not _ownership_check_read(caller_user_id, job.get("user_id")):
        raise HTTPException(status_code=403, detail="Caller cannot read this tune job")
    return {
        "job_id": job["job_id"],
        "strategy_id": job.get("strategy_id"),
        "status": job["status"],
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "n_trials": job.get("n_trials"),
        "start_date": job.get("start_date"),
        "end_date": job.get("end_date"),
        "logs": list(job["logs"]),
    }


# ---------------------------------------------------------------------------
# Robinhood connection endpoints — GET/POST /api/robinhood/status|connect
# ---------------------------------------------------------------------------

# Holds username/password between the first connect call (which returns
# mfa_required) and the MFA confirmation call. Entries expire after 48 hours.
_rh_pending_creds: dict = {}
_RH_CREDS_TTL_SECONDS = 48 * 3600  # 48 hours — matches Robinhood token lifetime
# Serializes concurrent MFA poll retries so only one rh_lib.login call runs
# at a time — robin_stocks writes shared module-level auth state.
_rh_mfa_login_lock: asyncio.Lock | None = None


def _get_rh_mfa_lock() -> asyncio.Lock:
    global _rh_mfa_login_lock
    if _rh_mfa_login_lock is None:
        _rh_mfa_login_lock = asyncio.Lock()
    return _rh_mfa_login_lock


# RV-bug-8dd757b2: Robinhood frequently uses on-device push approval (the
# ``challenge.type == 'prompt'`` flow in robin_stocks). The user taps
# "Approve" on their phone, but the UI never advances because the original
# /api/robinhood/connect call already returned ``mfa_required`` and the UI
# is sitting waiting for a numeric code that will never come.
#
# The fix is two-part:
#   1. The server provides a ``GET /api/robinhood/mfa_status`` endpoint that
#      retries the login (without an MFA code). If Robinhood has cached the
#      device approval, the retry succeeds and the cached pickle is written
#      so subsequent requests skip the challenge entirely.
#   2. The UI polls that endpoint every 3 s while the connection card is
#      sitting in the "mfa" phase, so the user doesn't have to do anything
#      after tapping Approve.
#
# We use a short blocking timeout for the retry login (``RH_DEVICE_POLL_TIMEOUT``)
# so a single poll never blocks the event loop for more than a couple of
# seconds. robin_stocks's internal ``_validate_sherrif_id`` polls for up to
# 2 minutes; we wrap the call in ``wait_for`` to bound that.
_RH_DEVICE_POLL_TIMEOUT = 4.0


class RobinhoodConnectRequest(BaseModel):
    mfa_code: str = ""


def _is_rh_logged_in() -> bool:
    """Return whether robinhood_client thinks we're logged in.

    Wrapped in a helper so tests can patch the module-level ``robinhood_client``
    import target without having to monkeypatch the bound name inside the
    endpoint body.
    """
    from broker_integrations import robinhood_client as rh_client

    return rh_client.is_logged_in()


@app.get("/api/robinhood/status")
async def get_robinhood_status():
    connected = _is_rh_logged_in()
    from rivus.credential_store import RobinhoodCreds

    creds = RobinhoodCreds.from_store(get_store())
    username = creds.username or None
    return {"connected": connected, "username": username}


@app.post("/api/robinhood/connect")
async def connect_robinhood(payload: RobinhoodConnectRequest):
    import robin_stocks.robinhood as rh_lib

    from broker_integrations import robinhood_client as rh_client
    from rivus.credential_store import RobinhoodCreds

    _rh_creds = RobinhoodCreds.from_store(get_store())
    username = _rh_creds.username or None
    password = _rh_creds.password or None
    if not username or not password:
        raise HTTPException(
            status_code=400,
            detail="ROBINHOOD_USERNAME and ROBINHOOD_PASSWORD must be set in the environment.",
        )

    mfa_code = payload.mfa_code.strip() or None
    if not mfa_code:
        # Record only the timestamp — username/password stay in env vars, not in heap.
        _rh_pending_creds["stored_at"] = time.monotonic()

        # Schedule automatic expiry so heap state doesn't persist indefinitely.
        async def _expire_rh_creds() -> None:
            await asyncio.sleep(_RH_CREDS_TTL_SECONDS)
            _rh_pending_creds.clear()

        asyncio.create_task(_expire_rh_creds())
    else:
        # Reject stale MFA flows
        stored_at = _rh_pending_creds.get("stored_at")
        if stored_at is None or (time.monotonic() - stored_at) > _RH_CREDS_TTL_SECONDS:
            _rh_pending_creds.clear()
            raise HTTPException(
                status_code=400,
                detail="MFA session expired — please restart the login flow.",
            )

    try:
        result = await asyncio.to_thread(
            rh_lib.login,
            username,
            password,
            pickle_path=".tokens",
            pickle_name="robinhood",
            mfa_code=mfa_code,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Robinhood login error: {exc}")

    if result is None and not mfa_code:
        return {
            "status": "mfa_required",
            "message": (
                "MFA code sent to your device. Enter it below, "
                "or approve the prompt on your Robinhood mobile app."
            ),
        }

    if result is not None:
        # Mark the module-level flag so the rest of the server sees it logged in
        rh_client._is_logged_in = True  # pylint: disable=protected-access
        _rh_pending_creds.clear()
        return {"status": "connected", "username": username}

    _rh_pending_creds.clear()
    raise HTTPException(status_code=401, detail="Login failed — check credentials.")


@app.get("/api/robinhood/mfa_status")
async def get_robinhood_mfa_status():
    """Poll endpoint to detect device-approval completion (RV-bug-8dd757b2).

    The UI calls this every few seconds while the connection card is in the
    ``mfa`` phase. The behaviour is:

    * If the global ``_is_logged_in`` flag is already true, return
      ``{"status": "connected"}`` immediately without re-issuing a login
      attempt. This keeps the cost low when polling.
    * Otherwise, attempt a no-MFA login (capped to ``_RH_DEVICE_POLL_TIMEOUT``
      seconds). If Robinhood has cached the user's recent device approval,
      the login succeeds and we mark the flag. If the call times out or
      returns ``None``, we report ``waiting`` so the UI keeps polling.
    """
    import robin_stocks.robinhood as rh_lib

    from broker_integrations import robinhood_client as rh_client
    from rivus.credential_store import RobinhoodCreds

    _mfa_creds = RobinhoodCreds.from_store(get_store())

    if rh_client.is_logged_in():
        return {
            "status": "connected",
            "username": _mfa_creds.username or None,
        }

    stored_at = _rh_pending_creds.get("stored_at")
    if stored_at is None or (time.monotonic() - stored_at) > _RH_CREDS_TTL_SECONDS:
        # No active connect attempt — polling is a no-op.
        return {"status": "idle"}

    username = _mfa_creds.username or None
    password = _mfa_creds.password or None
    if not username or not password:
        return {"status": "idle"}

    # Serialize concurrent poll requests — robin_stocks uses module-level
    # auth state and a shared pickle; concurrent logins corrupt both.
    lock = _get_rh_mfa_lock()
    if lock.locked():
        # Another poll tick is in flight; report waiting so the UI retries.
        return {"status": "waiting"}

    async with lock:
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(
                    rh_lib.login,
                    username,
                    password,
                    pickle_path=".tokens",
                    pickle_name="robinhood",
                    mfa_code=None,
                ),
                timeout=_RH_DEVICE_POLL_TIMEOUT,
            )
        except asyncio.TimeoutError:
            # Login is still polling Robinhood for device approval — try again next tick.
            return {"status": "waiting"}
        except Exception:
            logger.exception("Robinhood MFA status poll failed")
            return {"status": "error"}

    if result is not None:
        rh_client._is_logged_in = True  # pylint: disable=protected-access
        _rh_pending_creds.clear()
        return {"status": "connected", "username": username}

    return {"status": "waiting"}


@app.get("/api/tasks/rivus")
async def list_rivus_tasks():
    """Return all task entries from ``task-registry`` (database layer).

    Reads via the store. ``_store.read`` returns ``None`` when the file is
    missing or malformed, in which case the endpoint returns ``[]`` rather
    than raising. The legacy dict-keyed schema (``{"<id>": {...}, ...}`` at
    the top level) is also tolerated for backwards compatibility.
    """
    data = _store.read("task-registry", consistent=False)
    if data is None:
        return []
    tasks = data.get("tasks") if isinstance(data, dict) else None
    if isinstance(tasks, list):
        return [t for t in tasks if isinstance(t, dict) and "id" in t]
    if isinstance(data, dict):
        # Backward-compat path for the dict-keyed schema described in the spec.
        return [v for v in data.values() if isinstance(v, dict) and "id" in v]
    return []


# ---------------------------------------------------------------------------
# Autoresearch Campaign — /api/research/autoresearch
# ---------------------------------------------------------------------------


def _make_research_campaign_id(alpha_family_label: str, started_at: str) -> str:
    """Mint an RC-style campaign id from alpha_family_label + started_at.

    Format: ``RC-<slug>-<hash4>`` where slug is the lowercased alpha_family_label
    with non-alphanumeric runs replaced by ``-`` (truncated to 32 chars) and
    hash4 is the first 4 hex chars of sha256(f"{slug}:{started_at}").

    Empty/non-alphanumeric ``alpha_family_label`` falls back to slug ``campaign``.
    """
    raw = (alpha_family_label or "").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", raw).strip("-")[:32].strip("-") or "campaign"
    digest = hashlib.sha256(f"{slug}:{started_at}".encode("utf-8")).hexdigest()
    return f"RC-{slug}-{digest[:4]}"


_autoresearch_jobs: dict[str, dict[str, Any]] = {}

# Polling interval (seconds) for legacy batch autoresearch reconciliation.
_AUTORESEARCH_BATCH_POLL_INTERVAL: int = 5

# Maps AWS Batch / compute-worker terminal statuses → local autoresearch statuses.
# Imported from the shared leaf module to avoid defining it twice (server.py and
# routes/research.py both need it; importing from routes would be circular).
from rivus.autoresearch_constants import (
    BATCH_TO_AUTORESEARCH_STATUS as _BATCH_TO_AUTORESEARCH_STATUS_LOCAL,
)

# Tracks the next unread event sequence offset per autoresearch job.
# Key = job_id, value = count of events already dispatched (i.e. next since_seq).
_autoresearch_event_seq: dict[str, int] = {}

# Liveness tracker for agent campaigns.
# Key = job_id, value = UTC datetime of the most recent dispatched event.
# Populated only on first event arrival; the reaper falls back to ``started_at``
# from the job dict when a job_id is absent here.
_autoresearch_last_event_at: dict[str, datetime.datetime] = {}

# Timeout for zombie detection: an agent campaign with no events for this
# long is auto-transitioned to ``failed`` (the agent worker is presumed down or
# crashed before emitting progress events).
_AGENT_CAMPAIGN_EVENT_TIMEOUT_SEC: Final[int] = 15 * 60

# Auto-resume: max times the zombie reaper will attempt to re-dispatch before
# declaring a permanent failure.  Each attempt resets the liveness clock.
_ZOMBIE_MAX_AUTO_RESUME_ATTEMPTS: Final[int] = 2
_zombie_auto_resume_count: dict[str, int] = {}

# Bounded in-tick retry for the health probe: a single unhealthy reading can
# land mid-redeploy-drain (container stopping, replacement not yet accepting
# traffic) and must not be treated as "genuinely down". Total added latency
# per unhealthy job per tick is bounded to
# ``_ZOMBIE_HEALTH_PROBE_RETRIES * _ZOMBIE_HEALTH_PROBE_RETRY_DELAY_SEC`` (~4s).
_ZOMBIE_HEALTH_PROBE_RETRIES: Final[int] = 2
_ZOMBIE_HEALTH_PROBE_RETRY_DELAY_SEC: Final[float] = 2.0

# Cross-tick bound: an unhealthy-after-retries reading only starts counting
# toward give-up once it persists across multiple reaper ticks, not on a
# single tick. The reaper runs every ``_AUTORESEARCH_BATCH_POLL_INTERVAL``
# seconds (5s), so this constant is expressed as a multiple of that interval
# rather than a fixed tick count, to keep its wall-clock meaning stable if the
# poll interval ever changes. At the current 5s interval this is ~10 minutes,
# comfortably covering a routine agent-worker redeploy window.
_ZOMBIE_MAX_UNHEALTHY_TICKS: Final[int] = max(3, round(600 / _AUTORESEARCH_BATCH_POLL_INTERVAL))
_zombie_unhealthy_probe_streak: dict[str, int] = {}

# Bounded give-up for a missing durable-meta read on the terminal-write
# recheck below. ``get_autoresearch_meta`` returns None both when the record
# is genuinely gone AND when the read hit a transient DynamoDB ClientError
# (throttling, partial outage) that the store layer swallows and logs rather
# than raises — so a single miss is not distinguishable from a genuine
# orphan. Sized on the same 2-tick-minimum / time-based-minutes formula as
# ``_ZOMBIE_MAX_UNHEALTHY_TICKS`` (2 minutes here vs. that one's 10, since
# this is the last-resort recheck immediately before a terminal write against
# a possibly-healthy running campaign, not a whole redeploy-drain window) so a
# transient DynamoDB blip gets a comparable grace window before the job is
# treated as genuinely orphaned (e.g. deleted out-of-band while the
# in-process job dict still thinks it's running) and failed locally — without
# this cap the job would otherwise sit as an invisible phantom logged at INFO
# forever, with no automatic path to a terminal state.
_ZOMBIE_MAX_DURABLE_META_MISSING_TICKS: Final[int] = max(
    3, round(120 / _AUTORESEARCH_BATCH_POLL_INTERVAL)
)
_zombie_durable_meta_missing_streak: dict[str, int] = {}

# Stable agent-worker event contract: stdout lines starting with this prefix
# carry a one-line JSON payload that the worker writes to progress.jsonl (and
# never echoes to job.log).
RIVUS_EVENT_PREFIX = "RIVUS_EVENT: "


def _autoresearch_log_path(job_id: str, user_id: Optional[str]) -> Path:
    """Return the on-disk job.log path for an autoresearch campaign.

    Autoresearch ids are ``RC-<slug>-<hash>`` and therefore reject the
    hex-only allowlist enforced by :class:`RivusJobStore`. We write under
    ``<RIVUS_DATABASE_DIR>/users/<user_id>/jobs/<job_id>/job.log`` so each
    user's campaign output is isolated. ``/`` and ``\\`` in the job id are
    stripped so a malicious ``..`` cannot escape the jobs directory.
    """
    from rivus.config import get_user_database_dir

    safe = job_id.replace("/", "_").replace("\\", "_")
    resolved_user = (user_id or "").strip()
    if not resolved_user:
        raise ValueError("user_id is required for autoresearch log path")
    return get_user_database_dir(resolved_user) / "jobs" / safe / "job.log"


def _autoresearch_persist(job_id: str, updates: dict) -> None:
    """Mirror autoresearch state changes to the ``autoresearch-jobs`` namespace.

    Persisting the merged meta so ``GET /api/jobs`` reflects autoresearch
    campaigns alongside ML / backtest / engine jobs after a restart. The
    per-type ``_autoresearch_jobs`` dict remains the source of truth for
    in-flight log buffers and full per-campaign metadata.
    """
    try:
        _get_job_store().update_autoresearch_meta(job_id, updates)
    except Exception as exc:  # noqa: BLE001 — persistence is best-effort
        logger.warning(
            "autoresearch job_store.update_autoresearch_meta failed for %s: %s", job_id, exc
        )
    if _is_terminal_status(str(updates.get("status") or "")):
        _release_resource_job_from_meta(_autoresearch_jobs.get(job_id))


_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {"cancelled", "failed", "complete", "archived", "interrupted", "stopped"}
)


def _is_terminal_status(status: Optional[str]) -> bool:
    """Return True if status is a terminal state that must not be re-opened."""
    return status in _TERMINAL_STATUSES


def _is_agent_worker_autoresearch_job(job: dict[str, Any]) -> bool:
    """Return True for autoresearch jobs whose lifecycle is owned by the agent worker."""
    owner = job.get(LIFECYCLE_OWNER_FIELD)
    if owner is not None:
        return owner == LIFECYCLE_OWNER_AGENT_WORKER
    # Compatibility for in-flight/restored campaign rows created before
    # lifecycle_owner existed. New rows are stamped at creation time.
    legacy_alpha = job.get(AUTORESEARCH_KIND_FIELD) == AutoresearchKind.alpha_mining.value
    legacy_ml = job.get(CAMPAIGN_TYPE_FIELD) == ML_RESEARCH_CAMPAIGN_TYPE
    return legacy_alpha or legacy_ml


def _is_local_agent_autoresearch_job(job: Mapping[str, object]) -> bool:
    """Return True for campaigns driven by the user's local agent through MCP."""
    return job.get(LIFECYCLE_OWNER_FIELD) == LIFECYCLE_OWNER_LOCAL_AGENT


def _probe_agent_worker_health(agent_url: str) -> tuple[bool, str]:
    """Probe agent worker health. Returns (is_healthy, status_string)."""
    import httpx as _httpx

    try:
        resp = _httpx.get(
            f"{agent_url}/health",
            headers=_agent_worker_auth_headers_if_configured(audience=agent_url),
            timeout=2.0,
        )
        return resp.status_code < 500, f"http_{resp.status_code}"
    except Exception as exc:  # noqa: BLE001
        return False, f"error:{type(exc).__name__}"


async def _probe_agent_worker_health_with_retries(agent_url: str) -> tuple[bool, str]:
    """Probe agent worker health with a bounded in-tick retry.

    A single unhealthy reading can land mid-redeploy-drain (old container
    stopping, replacement not yet accepting traffic). Retrying a few times
    within the same reaper tick, short-circuiting on the first healthy
    reading, distinguishes "worker is currently mid-restart" from "worker is
    genuinely gone" without blocking the reaper loop for more than a few
    seconds. Returns the last observed ``(False, status)`` if every attempt
    fails.
    """
    is_healthy, status = False, "not_probed"
    for attempt in range(_ZOMBIE_HEALTH_PROBE_RETRIES + 1):
        is_healthy, status = await asyncio.to_thread(_probe_agent_worker_health, agent_url)
        if is_healthy:
            return is_healthy, status
        if attempt < _ZOMBIE_HEALTH_PROBE_RETRIES:
            await asyncio.sleep(_ZOMBIE_HEALTH_PROBE_RETRY_DELAY_SEC)
    return is_healthy, status


def _append_campaign_failure_event(
    job_id: str,
    detail: str,
    *,
    severity: str = "error",
    failed_stage: Optional[str] = None,
) -> None:
    """Append a diagnostic event to the campaign event stream for UI visibility.

    ``failed_stage`` labels the event at source so the read-model's
    ``_failed_campaign_event_stage`` reads an honest stage off the event instead
    of degrading it to the unknown marker. Callers that cannot name a stage omit
    it, and the appended event is then identical to an unlabeled failure — no
    ``failed_stage: None`` key is written.
    """
    event: dict[str, Any] = {
        "event": "failed" if severity == "error" else "warning",
        "detail": detail,
        "severity": severity,
        "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    if failed_stage is not None:
        event["failed_stage"] = failed_stage
    try:
        _get_job_store().append_autoresearch_event(job_id, event)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "append_campaign_event_failed",
            extra={"job_id": job_id, "error": str(exc)},
        )


_ZOMBIE_REAPABLE_STATUSES: Final[frozenset[str]] = frozenset(
    {AUTORESEARCH_STATUS_RUNNING} | AUTORESEARCH_QUEUED_STATUSES
)

# Discriminating failed_stage written by the server-side watchdog below. Keeps a
# reap distinguishable from a genuine agent-worker task crash
# (failed_stage="agent_task") from the persisted record alone, without
# cross-referencing the server and agent-worker CloudWatch log groups.
_ZOMBIE_REAPED_STAGE: Final[str] = "zombie_reaped"
_ZOMBIE_FAILED_STAGE_FIELD: Final[str] = "failed_stage"
_ZOMBIE_WORKER_STATUS_FIELD: Final[str] = "reap_worker_status"
_ZOMBIE_LAST_EVENT_AGE_FIELD: Final[str] = "reap_last_event_age_sec"
_ZOMBIE_AUTO_RESUME_ATTEMPTS_FIELD: Final[str] = "reap_auto_resume_attempts"
_ZOMBIE_UNHEALTHY_STREAK_FIELD: Final[str] = "reap_unhealthy_streak"
_ZOMBIE_DURABLE_HB_AGE_FIELD: Final[str] = "reap_durable_heartbeat_age_sec"
_ZOMBIE_DURABLE_META_MISSING_FIELD: Final[str] = "reap_durable_meta_missing"


async def _reap_zombie_agent_campaigns() -> None:
    """Transition stale agent campaign jobs to ``failed``.

    A campaign is considered a zombie if status is 'running' or still
    queued/awaiting_local_agent (dispatch/bootstrap never completed) and the
    last observed event (or job start if no events) is older than
    ``_AGENT_CAMPAIGN_EVENT_TIMEOUT_SEC`` seconds — the agent worker is presumed
    down or to have crashed before emitting progress events, or before ever
    dispatching at all.

    Convergence guarantees:
    - Terminal jobs (status not in {running, queued, awaiting_local_agent})
      are never touched.
    - The normal completion path writes a non-running status before this fires
      on the next poll tick, so races produce at most one redundant write.
    - Already-failed/complete/cancelled/interrupted jobs fail the status guard
      and are skipped, so repeated ticks converge (idempotent).

    False-positive guard: the staleness clock above runs entirely off
    ``_autoresearch_last_event_at``, an in-process dict that reflects only
    this server's own event-dispatch pipeline, not the agent-worker driver
    itself. Immediately before the terminal ``status=failed`` write, the
    function re-reads the durable campaign meta and requires it to still be
    in a reapable status AND stale by its own ``last_heartbeat`` (refreshed by
    the driver on a fixed cadence independent of event flow) — a fresh
    durable heartbeat aborts the write and resyncs the in-process tracker
    instead. This matters because the alpha DAG re-reads this same durable
    record before every LLM relay turn and exits SUPERSEDED the instant it
    sees a terminal status, so a false reap here would kill a healthy
    campaign outright rather than just going stale cosmetically.
    """
    now = datetime.datetime.now(datetime.timezone.utc)
    cutoff = datetime.timedelta(seconds=_AGENT_CAMPAIGN_EVENT_TIMEOUT_SEC)
    timeout_min = _AGENT_CAMPAIGN_EVENT_TIMEOUT_SEC // 60
    for job_id, job in list(_autoresearch_jobs.items()):
        if job.get(
            "status"
        ) not in _ZOMBIE_REAPABLE_STATUSES or not _is_agent_worker_autoresearch_job(job):
            continue
        # Use last-event time if available; fall back to started_at
        last_activity: datetime.datetime | None = _autoresearch_last_event_at.get(job_id)
        if last_activity is None:
            raw = job.get("started_at") or job.get("created_at")
            if raw is None:
                continue
            try:
                last_activity = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                continue
        last_event_age_sec = (now - last_activity).total_seconds()
        if (now - last_activity) < cutoff:
            continue

        attempt_count = _zombie_auto_resume_count.get(job_id, 0)
        agent_url = _get_agent_worker_url()

        # Probe worker health with a bounded in-tick retry so a single reading
        # taken mid-redeploy-drain isn't mistaken for "genuinely down".
        worker_healthy, worker_status = False, "not_configured"
        if agent_url:
            worker_healthy, worker_status = await _probe_agent_worker_health_with_retries(agent_url)

        attempts_exhausted = attempt_count >= _ZOMBIE_MAX_AUTO_RESUME_ATTEMPTS

        # False-positive guard before auto-resume too, not just terminal reap:
        # a healthy worker plus a stale in-process event clock means the driver
        # may still be alive and heartbeating. Re-dispatching in that state can
        # duplicate the campaign driver and restart deterministic polling work.
        durable_meta_for_resume = await asyncio.to_thread(
            _get_job_store().get_autoresearch_meta, job_id
        )
        if durable_meta_for_resume is not None:
            _zombie_durable_meta_missing_streak.pop(job_id, None)
            durable_status_for_resume = durable_meta_for_resume.get("status")
            if durable_status_for_resume not in _ZOMBIE_REAPABLE_STATUSES:
                _autoresearch_last_event_at[job_id] = now
                if _is_terminal_status(durable_status_for_resume):
                    job["status"] = durable_status_for_resume
                    for key in ("finished_at", "error", "failure_reason"):
                        if key in durable_meta_for_resume:
                            job[key] = durable_meta_for_resume.get(key)
                logger.info(
                    "autoresearch_zombie_auto_resume_aborted_durable_status_moved_on",
                    extra={"job_id": job_id, "durable_status": durable_status_for_resume},
                )
                continue
            durable_hb_age_for_resume = _heartbeat_age_secs(durable_meta_for_resume)
            if (
                durable_hb_age_for_resume is not None
                and durable_hb_age_for_resume < _AGENT_CAMPAIGN_EVENT_TIMEOUT_SEC
            ):
                _autoresearch_last_event_at[job_id] = now
                logger.info(
                    "autoresearch_zombie_auto_resume_aborted_durable_heartbeat_fresh",
                    extra={
                        "job_id": job_id,
                        "durable_heartbeat_age_sec": durable_hb_age_for_resume,
                    },
                )
                continue

        # Outcome (a): healthy and attempts remain -> resume dispatch.
        if worker_healthy and not attempts_exhausted and agent_url:
            _zombie_unhealthy_probe_streak.pop(job_id, None)
            _zombie_durable_meta_missing_streak.pop(job_id, None)
            _autoresearch_last_event_at[job_id] = now
            logger.info(
                "autoresearch_zombie_auto_resume",
                extra={
                    "job_id": job_id,
                    "attempt": attempt_count + 1,
                    "max_attempts": _ZOMBIE_MAX_AUTO_RESUME_ATTEMPTS,
                    "last_event_age_sec": last_event_age_sec,
                },
            )
            _append_campaign_failure_event(
                job_id,
                f"Auto-resuming campaign (attempt {attempt_count + 1}/{_ZOMBIE_MAX_AUTO_RESUME_ATTEMPTS}): "
                f"no progress for {timeout_min}m but agent worker is healthy.",
                severity="warning",
            )
            try:
                _dispatch_campaign_to_agent(agent_url, job_id, job)
                _zombie_auto_resume_count[job_id] = attempt_count + 1
                _get_job_store().append_autoresearch_event(
                    job_id,
                    {
                        "event": CampaignEventType.RESUMED,
                        "detail": (
                            f"Zombie reaper auto-resumed campaign "
                            f"(attempt {attempt_count + 1}/{_ZOMBIE_MAX_AUTO_RESUME_ATTEMPTS})."
                        ),
                        "ts": now.isoformat(),
                    },
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "autoresearch_zombie_auto_resume_dispatch_failed",
                    extra={"job_id": job_id, "error": str(exc)},
                )
                _append_campaign_failure_event(
                    job_id,
                    f"Auto-resume dispatch failed: {exc}",
                    severity="warning",
                )
            continue

        unhealthy_streak = _zombie_unhealthy_probe_streak.get(job_id, 0)

        # Outcome (b): unhealthy, but neither the attempt budget nor the
        # bounded unhealthy-tick streak is exhausted yet -> wait for the next
        # tick without burning an attempt or giving up. A redeploy can
        # outlast the in-tick retry window above. Requires ``agent_url`` to be
        # configured — an agent worker that was never configured at all is a
        # static misconfiguration, not a transient redeploy blip, and must
        # still give up immediately like before this fix (outcome c).
        if agent_url and not worker_healthy and not attempts_exhausted:
            unhealthy_streak += 1
            _zombie_unhealthy_probe_streak[job_id] = unhealthy_streak
            if unhealthy_streak < _ZOMBIE_MAX_UNHEALTHY_TICKS:
                logger.info(
                    "autoresearch_zombie_health_probe_unhealthy_retry_pending",
                    extra={
                        "job_id": job_id,
                        "unhealthy_streak": unhealthy_streak,
                        "max_unhealthy_ticks": _ZOMBIE_MAX_UNHEALTHY_TICKS,
                        "worker_status": worker_status,
                    },
                )
                continue

        # Outcome (c): give up — either the attempt budget is exhausted, or
        # the worker has been unhealthy for too many consecutive ticks.
        #
        # Durable-heartbeat recheck immediately before the terminal write:
        # everything above judges staleness from `_autoresearch_last_event_at`,
        # an in-process dict that only reflects this server's own event-dispatch
        # pipeline (SSE fan-out / DynamoDB event polling). It can go stale even
        # while the agent-worker driver is alive and healthy — e.g. after this
        # server restarts and loses the dict, or a transient event-fetch hiccup
        # — while the driver keeps refreshing durable `last_heartbeat` in
        # campaign meta on its own fixed cadence, independent of event flow.
        # Since PR #480 the alpha DAG re-reads this same durable record before
        # every LLM relay turn and exits SUPERSEDED the instant it sees a
        # terminal status, so a false reap here no longer just goes stale
        # cosmetically — it kills a healthy run outright. Re-read the durable
        # record fresh (closing the TOCTOU race against everything this tick
        # already did) and only proceed if it still looks like a genuine
        # zombie: still in a reapable status AND (no heartbeat signal at all,
        # matching legacy behavior, OR a heartbeat older than the same cutoff).
        # A read failure is treated as "can't confirm" and skips the write —
        # never clobber a status we can't verify.
        durable_meta = await asyncio.to_thread(_get_job_store().get_autoresearch_meta, job_id)
        durable_meta_missing_reason: str | None = None
        # None when the durable record was unavailable or carried no heartbeat at
        # all; a real age otherwise. Read below by the terminal write so the reap
        # diagnostics carry the same heartbeat signal this branch judged on.
        durable_hb_age: float | None = None
        if durable_meta is None:
            missing_streak = _zombie_durable_meta_missing_streak.get(job_id, 0) + 1
            _zombie_durable_meta_missing_streak[job_id] = missing_streak
            if missing_streak < _ZOMBIE_MAX_DURABLE_META_MISSING_TICKS:
                logger.info(
                    "autoresearch_zombie_reap_skipped_durable_meta_unavailable",
                    extra={
                        "job_id": job_id,
                        "missing_streak": missing_streak,
                        "max_missing_ticks": _ZOMBIE_MAX_DURABLE_META_MISSING_TICKS,
                    },
                )
                continue
            # Streak exhausted — escalate past INFO and fall through to the
            # terminal give-up write below instead of looping at INFO forever.
            logger.warning(
                "autoresearch_zombie_durable_meta_missing_streak_exhausted",
                extra={
                    "job_id": job_id,
                    "missing_streak": missing_streak,
                    "max_missing_ticks": _ZOMBIE_MAX_DURABLE_META_MISSING_TICKS,
                },
            )
            durable_meta_missing_reason = (
                f"durable campaign record unavailable for "
                f"{missing_streak}/{_ZOMBIE_MAX_DURABLE_META_MISSING_TICKS} consecutive ticks"
            )
        else:
            _zombie_durable_meta_missing_streak.pop(job_id, None)
            durable_status = durable_meta.get("status")
            if durable_status not in _ZOMBIE_REAPABLE_STATUSES:
                _autoresearch_last_event_at[job_id] = now
                # Resync the in-process status too (not just the liveness
                # clock) so this branch doesn't keep re-detecting "moved on"
                # on every subsequent tick — mirrors the reconcile fields
                # _load_autoresearch_job already applies on read. Only copy
                # when the durable status is a recognized terminal value
                # (matching _load_autoresearch_job's own guard) — a
                # missing/unrecognized status must not clobber job["status"]
                # with None/garbage, which would silently park the job
                # outside both the reapable and terminal sets forever.
                if _is_terminal_status(durable_status):
                    job["status"] = durable_status
                    for key in ("finished_at", "error", "failure_reason"):
                        if key in durable_meta:
                            job[key] = durable_meta.get(key)
                logger.info(
                    "autoresearch_zombie_reap_aborted_durable_status_moved_on",
                    extra={"job_id": job_id, "durable_status": durable_status},
                )
                continue
            durable_hb_age = _heartbeat_age_secs(durable_meta)
            # Reuses _AGENT_CAMPAIGN_EVENT_TIMEOUT_SEC (900s), not job_store's
            # own _ENGINE_HEARTBEAT_STALE_SECS (600s), so this abort stays on
            # the same staleness window the rest of this function already
            # judges event-based liveness against, rather than mixing two
            # different cutoffs for the same "is this campaign dead" question.
            if durable_hb_age is not None and durable_hb_age < _AGENT_CAMPAIGN_EVENT_TIMEOUT_SEC:
                _autoresearch_last_event_at[job_id] = now
                logger.info(
                    "autoresearch_zombie_reap_aborted_durable_heartbeat_fresh",
                    extra={"job_id": job_id, "durable_heartbeat_age_sec": durable_hb_age},
                )
                continue

        finished_at = now.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        failure_reason = (
            f"polling timeout — no status update for {timeout_min}m; "
            f"agent worker did not report progress "
            f"(worker_url={'configured' if agent_url else 'not_set'}, "
            f"worker_health={worker_status}, "
            f"auto_resume_attempts={attempt_count}/{_ZOMBIE_MAX_AUTO_RESUME_ATTEMPTS}, "
            f"unhealthy_streak={unhealthy_streak}/{_ZOMBIE_MAX_UNHEALTHY_TICKS})"
        )
        if durable_meta_missing_reason is not None:
            failure_reason = f"{failure_reason}; {durable_meta_missing_reason}"
        # Structured reap diagnostics. These mirror the autoresearch_zombie_reaped
        # log line below as real persisted fields, so a reaped campaign is
        # diagnosable from the record alone rather than by parsing failure_reason
        # or correlating two log groups.
        reap_diagnostics: dict[str, Any] = {
            _ZOMBIE_FAILED_STAGE_FIELD: _ZOMBIE_REAPED_STAGE,
            _ZOMBIE_WORKER_STATUS_FIELD: worker_status,
            _ZOMBIE_LAST_EVENT_AGE_FIELD: last_event_age_sec,
            _ZOMBIE_AUTO_RESUME_ATTEMPTS_FIELD: attempt_count,
            _ZOMBIE_UNHEALTHY_STREAK_FIELD: unhealthy_streak,
            _ZOMBIE_DURABLE_HB_AGE_FIELD: durable_hb_age,
            _ZOMBIE_DURABLE_META_MISSING_FIELD: durable_meta_missing_reason is not None,
        }
        job["status"] = "failed"
        job["finished_at"] = finished_at
        job["error"] = failure_reason
        job["failure_reason"] = failure_reason
        job.update(reap_diagnostics)
        _zombie_auto_resume_count.pop(job_id, None)
        _zombie_unhealthy_probe_streak.pop(job_id, None)
        _zombie_durable_meta_missing_streak.pop(job_id, None)
        logger.warning(
            "autoresearch_zombie_reaped",
            extra={
                "job_id": job_id,
                "last_activity": last_activity.isoformat(),
                "last_event_age_sec": last_event_age_sec,
                "timeout_sec": _AGENT_CAMPAIGN_EVENT_TIMEOUT_SEC,
                "failure_reason": failure_reason,
                "worker_status": worker_status,
                "auto_resume_attempts": attempt_count,
                "unhealthy_streak": unhealthy_streak,
                "durable_heartbeat_age_sec": durable_hb_age,
                "durable_meta_missing": durable_meta_missing_reason is not None,
                "failed_stage": _ZOMBIE_REAPED_STAGE,
            },
        )
        _append_campaign_failure_event(
            job_id,
            failure_reason,
            severity="error",
            failed_stage=_ZOMBIE_REAPED_STAGE,
        )
        _autoresearch_persist(
            job_id,
            {
                "status": "failed",
                "finished_at": finished_at,
                "error": failure_reason,
                "failure_reason": failure_reason,
                **reap_diagnostics,
            },
        )
        # Offload the blocking agent-worker HTTP call so the poll loop never stalls.
        await asyncio.to_thread(_terminate_job_on_owning_surface, "autoresearch", job_id)


async def _poll_batch_autoresearch_events_once() -> None:
    """Single polling tick: dispatch new DynamoDB events and reconcile Batch status.

    Only operates on jobs whose local status is ``"running"``.  For each such
    job it:
    1. Fetches events from the job store starting at the last known sequence
       offset and dispatches any new ones via ``_dispatch_rivus_event``.
    2. Queries the compute worker for the Batch job status; if the worker
       reports a terminal state (completed / failed) the local job dict and
       DynamoDB meta are updated so the UI stops showing the campaign as
       "running".

    All failures are swallowed (best-effort) so a transient DynamoDB or
    network error never crashes the background polling loop.
    """
    import httpx as _httpx

    running = {
        jid: job for jid, job in _autoresearch_jobs.items() if job.get("status") == "running"
    }
    if not running:
        return

    worker_url = _get_compute_worker_url()
    async with _httpx.AsyncClient(timeout=5.0) as c:
        for job_id, job in running.items():
            # --- Dispatch new events -----------------------------------------
            try:
                since = _autoresearch_event_seq.get(job_id, 0)
                new_events = _get_job_store().get_autoresearch_events(job_id, since_seq=since)
                for event in new_events:
                    _dispatch_rivus_event(job_id, job, event, persist=False)
                if new_events:
                    _autoresearch_event_seq[job_id] = since + len(new_events)
                    _autoresearch_last_event_at[job_id] = datetime.datetime.now(
                        datetime.timezone.utc
                    )
            except Exception:  # noqa: BLE001 — best-effort
                pass

            # --- Reconcile terminal Batch status (legacy compute-backed jobs only) ---
            # Agent-driven campaigns are not compute-worker jobs at launch.  The
            # user agent may later dispatch compute work through MCP action
            # tools, but this campaign id itself has no compute-worker record.
            if _is_agent_worker_autoresearch_job(job):
                try:
                    from rivus.routes import research as _research_routes

                    await _research_routes._reconcile_agent_campaign_liveness(job, job_id)
                except Exception:  # noqa: BLE001 — best-effort liveness repair
                    pass
                continue
            if _is_local_agent_autoresearch_job(job):
                continue

            try:
                r = await _async_internal_service_request(
                    c.get,
                    f"{worker_url}/jobs/{job_id}",
                    base_url=worker_url,
                    headers=_internal_worker_headers(),
                )
                if r.status_code == 200:
                    rec = r.json()
                    wc_status = rec.get("status", "")
                    if wc_status in _BATCH_TO_AUTORESEARCH_STATUS_LOCAL:
                        new_status = _BATCH_TO_AUTORESEARCH_STATUS_LOCAL[wc_status]
                        finished_at = rec.get("finished_at") or datetime.datetime.now(
                            datetime.timezone.utc
                        ).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
                        job["status"] = new_status
                        job["finished_at"] = finished_at
                        _autoresearch_persist(
                            job_id, {"status": new_status, "finished_at": finished_at}
                        )
                elif r.status_code == 404:
                    # Worker restarted and lost the record — stop polling and
                    # mark interrupted so the UI reflects the true state.
                    finished_at = datetime.datetime.now(datetime.timezone.utc).strftime(
                        "%Y-%m-%dT%H:%M:%S.%fZ"
                    )
                    job["status"] = "interrupted"
                    job["finished_at"] = finished_at
                    _autoresearch_persist(
                        job_id, {"status": "interrupted", "finished_at": finished_at}
                    )
                    logger.warning(
                        "autoresearch_job_lost_on_worker",
                        extra={"job_id": job_id},
                    )
            except Exception:  # noqa: BLE001 — best-effort
                pass


async def _poll_batch_autoresearch_events() -> None:
    """Background loop: poll every ``_AUTORESEARCH_BATCH_POLL_INTERVAL`` seconds.

    Wired into ``_lifespan`` via ``asyncio.create_task`` so it runs for the
    entire server lifetime without blocking the main event loop.  The zombie
    reaper runs on every tick here (not inside ``_poll_batch_autoresearch_events_once``)
    so the inner function remains a pure, side-effect-free unit-testable primitive.
    """
    while True:
        await asyncio.sleep(_AUTORESEARCH_BATCH_POLL_INTERVAL)
        try:
            await _poll_batch_autoresearch_events_once()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — never crash the background loop
            pass
        # Reap zombie agent campaigns that have not emitted events recently.
        try:
            await _reap_zombie_agent_campaigns()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — never crash the background loop
            pass


def _is_ml_campaign_proposal_row(row: dict) -> bool:
    return isinstance(row, dict) and str(row.get("experiment_type") or "") == "ml_campaign"


def _ml_proposal_row_identity(row: dict) -> str:
    """Merge identity for an ml_campaign proposal row.

    The identity is ``slug`` (the write_ml_experiment_result endpoint writes
    ``ml-experiment-loop-{loop}``). Legacy stripped rows carried ``job_id`` but no
    slug — a named legacy-row boundary adaptation — so fall back to ``job_id`` for
    those so they still merge into the full slug-bearing row.
    """
    slug = row.get("slug")
    if isinstance(slug, str) and slug.strip():
        return slug.strip()
    job_id = row.get("job_id")
    if isinstance(job_id, str) and job_id.strip():
        return job_id.strip()
    return ""


def _merge_ml_campaign_event_rows(existing: list, incoming: list) -> list:
    """Field-wise merge incoming ml_campaign event rows into existing durable rows.

    The event poller must not clobber the richer row the
    write_ml_experiment_result endpoint already persisted (slug, metrics, notes):
    a later event carrying only a projection would otherwise strip it (staging
    2026-07-16, campaign 584c7069). Each incoming row overlays the first existing
    row it matches — by slug, then job_id — via ``{**existing, **incoming}`` so the
    incoming verdict wins while keys the incoming row omits (metrics/slug/notes)
    survive. Unmatched incoming rows append.
    """
    merged: list[dict] = [dict(row) for row in existing if isinstance(row, dict)]

    def _find(target: dict) -> int:
        slug = target.get("slug")
        slug_key = slug.strip() if isinstance(slug, str) and slug.strip() else ""
        job = target.get("job_id")
        job_key = job.strip() if isinstance(job, str) and job.strip() else ""
        for idx, row in enumerate(merged):
            row_identity = _ml_proposal_row_identity(row)
            row_job = row.get("job_id")
            row_job_key = row_job.strip() if isinstance(row_job, str) and row_job.strip() else ""
            if slug_key and slug_key == row_identity:
                return idx
            if job_key and job_key == row_job_key:
                return idx
        return -1

    for row in incoming:
        if not isinstance(row, dict):
            continue
        idx = _find(row)
        if idx >= 0:
            merged[idx] = {**merged[idx], **row}
        else:
            merged.append(dict(row))
    return merged


def _handle_proposals_event(job_id: str, event: dict) -> None:
    """Persist the proposals list from a *proposals* RIVUS_EVENT to DynamoDB.

    ml_campaign rows are MERGED into the existing durable rows so the richer
    fields the write_ml_experiment_result endpoint persisted (slug, metrics,
    notes) survive an event that carries only a projection. Alpha (non-ml) events
    keep the prior full-replace semantics — the alpha proposals endpoint owns
    their durable merge, so the event poller must not second-guess it. The split
    is intentional: only ml_campaign rows flow through both the endpoint and the
    event poller and thus need clobber protection here.
    """
    loop_raw = event.get("loop")
    try:
        loop_num = int(loop_raw) if loop_raw is not None else None
    except (TypeError, ValueError):
        loop_num = None
    if loop_num is None:
        return
    proposals = event.get("proposals", [])
    incoming = proposals if isinstance(proposals, list) else []
    has_ml_rows = any(_is_ml_campaign_proposal_row(row) for row in incoming)
    if not has_ml_rows:
        try:
            _get_job_store().write_autoresearch_loop_proposals(job_id, loop_num, incoming)
        except Exception as exc:  # noqa: BLE001 — best-effort
            logger.warning(
                "autoresearch %s: write_autoresearch_loop_proposals failed: %s", job_id, exc
            )
        return
    try:
        existing_payload = _get_job_store().get_autoresearch_loop_proposals(job_id, loop_num)
    except Exception as exc:  # noqa: BLE001 — best-effort; fall back to no existing rows
        logger.warning("autoresearch %s: get_autoresearch_loop_proposals failed: %s", job_id, exc)
        existing_payload = None
    existing = existing_payload.get("proposals", []) if isinstance(existing_payload, dict) else []
    if not isinstance(existing, list):
        existing = []
    merged = _merge_ml_campaign_event_rows(existing, incoming)
    try:
        _get_job_store().write_autoresearch_loop_proposals(job_id, loop_num, merged)
    except Exception as exc:  # noqa: BLE001 — best-effort
        logger.warning("autoresearch %s: write_autoresearch_loop_proposals failed: %s", job_id, exc)


def _alpha_campaign_has_loop_proposals(job_id: str) -> bool:
    """Return True when the campaign persisted at least one loop-1 proposal."""
    try:
        proposals = _get_job_store().get_autoresearch_loop_proposals(job_id, 1)
    except Exception as exc:  # noqa: BLE001 — terminal status should expose the issue
        logger.warning("autoresearch %s: proposal invariant check failed: %s", job_id, exc)
        return False
    return proposal_payload_has_entries(proposals)


def _dispatch_rivus_event(
    job_id: str,
    job: Optional[dict],
    event: dict,
    *,
    persist: bool = True,
) -> None:
    """Route a RIVUS_EVENT to side-effect handlers, optionally persisting new events."""
    event_type = event.get("event")
    if event_type == "proposals":
        _handle_proposals_event(job_id, event)
    elif event_type == "done" and job is not None:
        finished_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        if job.get(
            AUTORESEARCH_KIND_FIELD
        ) == AutoresearchKind.alpha_mining.value and not _alpha_campaign_has_loop_proposals(job_id):
            error = (
                "alpha campaign completed without persisted loop proposals; "
                "treating as failed so missing output is visible"
            )
            job["status"] = "failed"
            job["finished_at"] = finished_at
            job["error"] = error
            job["failure_reason"] = error
            _autoresearch_persist(
                job_id,
                {
                    "status": "failed",
                    "finished_at": finished_at,
                    "error": error,
                    "failure_reason": error,
                },
            )
        else:
            job["status"] = "complete"
            job["finished_at"] = finished_at
            _autoresearch_persist(job_id, {"status": "complete", "finished_at": finished_at})
    elif event_type == "failed" and job is not None:
        finished_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        error = str(event.get("error") or "agent campaign failed")
        job["status"] = "failed"
        job["finished_at"] = finished_at
        job["error"] = error
        job["failure_reason"] = error
        _autoresearch_persist(
            job_id,
            {
                "status": "failed",
                "finished_at": finished_at,
                "error": error,
                "failure_reason": error,
            },
        )
    if persist:
        try:
            _get_job_store().append_autoresearch_event(job_id, event)
        except Exception as exc:  # noqa: BLE001 — best-effort
            logger.warning("autoresearch %s: append_autoresearch_event failed: %s", job_id, exc)


def _resolve_session_dir_arg(stored: Optional[str], job_id: str) -> str:
    """Normalize a persisted ``session_dir`` to an absolute, RIVUS_DATA_ROOT-anchored path.

    Backward-compat: a persisted ``session_dir`` may be the NEW relative suffix
    ``"alpha-mining/<job_id>"`` OR a legacy absolute path (possibly with a literal
    ``~``). This resolver tolerates both:

    - falsy or relative (not ``startswith "/"``) → derive from ``job_id`` via
      ``alpha_mining_session_dir`` against this process's own ``RIVUS_DATA_ROOT``.
    - absolute but starting with ``~`` → ``expanduser``.
    - already absolute → used as-is.
    """
    from flow_framework.v3.paths import alpha_mining_session_dir as _asd

    if not stored or not stored.startswith("/"):
        return str(_asd(job_id))
    if stored.startswith("~"):
        return str(Path(stored).expanduser())
    return stored


@app.get("/api/ml/experiment-registry")
async def get_ml_experiment_registry(
    worldview_id: Optional[str] = Query(None, alias="worldview_id", pattern=r"^[A-Za-z0-9_-]+$"),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return ``ml_models.json`` — the experiment-level ML model registry (per-user/per-worldview).

    Reads from the caller's per-user store at
    ``users/{user_id}/worldview-{wv_id}/ml_models.json``.
    When ``?worldview_id=`` is provided, reads from that specific worldview.
    When omitted, searches across all registered worldviews and returns the
    first match.
    Unauthenticated callers receive 401; authenticated callers whose file is
    absent in all worldviews receive an empty registry wrapper — no fallback to
    another user's data.
    """
    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    store = _get_user_store(caller_user_id)
    all_wv_ids = _user_worldview_ids(caller_user_id)
    if worldview_id is not None:
        if worldview_id not in all_wv_ids:
            raise HTTPException(status_code=404, detail="Worldview not found")
        wv_ids_to_search = [worldview_id]
    else:
        wv_ids_to_search = all_wv_ids
    from rivus.store_keys import ml_models_store_key

    for wv_id in wv_ids_to_search:
        data = store.read(ml_models_store_key(wv_id), consistent=False)
        if data is not None:
            return data
    return {"_schema": {}, "experiments": []}


@app.get("/api/ml/research-registry")
async def get_ml_research_registry(
    worldview_id: Optional[str] = Query(None, alias="worldview_id", pattern=r"^[A-Za-z0-9_-]+$"),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return ``ml_research.json`` — the ML hypothesis DAG (per-user/per-worldview).

    Reads from ``users/{user_id}/worldview-{wv_id}/ml_research.json``.
    When ``?worldview_id=`` is provided, reads from that specific worldview.
    When omitted, searches across all registered worldviews and returns the
    first match.
    Unauthenticated callers receive 401; authenticated callers whose file is
    absent in all worldviews receive an empty registry wrapper — no fallback to
    another user's data.
    """
    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    store = _get_user_store(caller_user_id)
    all_wv_ids = _user_worldview_ids(caller_user_id)
    if worldview_id is not None:
        if worldview_id not in all_wv_ids:
            raise HTTPException(status_code=404, detail="Worldview not found")
        wv_ids_to_search = [worldview_id]
    else:
        wv_ids_to_search = all_wv_ids
    for wv_id in wv_ids_to_search:
        data = store.read(f"worldview-{wv_id}/ml_research", consistent=False)
        if data is not None:
            return data
    return {"_schema": {}, "hypotheses": []}


class _MlVerdictWriteRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    worldview_id: str
    user_id: str
    status: str
    metrics: dict[str, Any] = Field(default_factory=dict)


@app.post("/api/ml/internal/write-verdict/{job_id}")
async def internal_write_ml_verdict(
    job_id: str,
    req: _MlVerdictWriteRequest,
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Internal-only endpoint: write an ML experiment verdict to the ledger.

    Used by the ML research campaign loop (running in the agent worker process)
    to ensure verdict write-back routes through the server's per-user store
    singleton, avoiding split-brain across processes. Internal token only.
    """
    if not _is_valid_internal_service_token(_caller_rivus_token):
        raise HTTPException(status_code=403, detail="Internal service token required")

    job_status = "FAILED" if req.status.upper() == "FAILED" else "COMPLETE"
    await asyncio.to_thread(
        _write_ml_research_verdict,
        job_id=job_id,
        worldview_id=req.worldview_id,
        user_id=req.user_id,
        job_status=job_status,
        metrics=req.metrics,
    )
    return {"ok": True, "job_id": job_id}


# ---------------------------------------------------------------------------
# Unified jobs API — /api/jobs/*
# ---------------------------------------------------------------------------
#
# Aggregates all six long-running job types (ml_train, backtest, autoresearch,
# engine, tune, backfill) behind a single REST surface. The per-type
# endpoints above stay as-is — this is purely additive — so existing UI
# code keeps working. ``RivusJobStore`` is the canonical registry: each job
# type lives in its own per-user sort-key namespace.


# The six per-user job_store namespaces fanned out by /api/jobs. ``reanalyze``
# jobs live in the backfill namespace but carry job_type="reanalyze" in meta,
# so the listed job_type is taken from meta when present (see _meta_to_job_view).
_JOB_TYPE_LISTERS: dict[str, str] = {
    "ml_train": "list_jobs",
    "ml_labels": "list_label_jobs",
    "backtest": "list_backtest_jobs",
    "autoresearch": "list_autoresearch_jobs",
    "engine": "list_engine_jobs",
    "tune": "list_tune_jobs",
    "backfill": "list_backfill_jobs",
    "eval": "list_eval_jobs",
}

# Per-type lazy zombie-flip updater + meta-getter, keyed by the job_type the
# namespace canonically holds (reanalyze uses the backfill updater).
_JOB_TYPE_UPDATERS: dict[str, str] = {
    "ml_train": "update_meta",
    "ml_labels": "update_label_meta",
    "backtest": "update_backtest_meta",
    "autoresearch": "update_autoresearch_meta",
    "engine": "update_engine_meta",
    "tune": "update_tune_meta",
    "backfill": "update_backfill_meta",
    "eval": "update_eval_meta",
}

_JOB_TYPE_GETTERS: dict[str, str] = {
    "ml_train": "load_meta",
    "ml_labels": "load_label_meta",
    "backtest": "load_backtest_meta",
    "autoresearch": "get_autoresearch_meta",
    "engine": "get_engine_meta",
    "tune": "get_tune_meta",
    "backfill": "get_backfill_meta",
    "eval": "get_eval_meta",
}

# Statuses that are still "live" — eligible for the lazy zombie-flip when their
# recorded pid is no longer alive.
_LIVE_STATUSES: frozenset[str] = frozenset({"running", "queued"})


def _meta_to_job_view(
    job_type: str, user_id: str, job_id: str, meta: dict[str, Any]
) -> dict[str, Any]:
    """Normalise a persisted job meta dict into the unified JobRecord wire shape.

    Preserves the historical ``/api/jobs`` contract: a flat dict with
    ``job_id`` / ``job_type`` / ``status`` / ``user_id`` / ``created_at`` /
    ``finished_at`` / ``pid`` top-level fields plus a ``meta`` sub-dict carrying
    the remaining per-type extras.

    ``job_type`` is taken from ``meta['job_type']`` when present (so reanalyze
    jobs stored under the backfill namespace report ``reanalyze``), otherwise
    the namespace's canonical type.
    """
    effective_type = meta.get("job_type") or job_type
    top_level = {"job_id", "job_type", "status", "user_id", "created_at", "finished_at", "pid"}
    extras = {k: v for k, v in meta.items() if k not in top_level}
    return {
        "job_id": job_id,
        "job_type": effective_type,
        "status": meta.get("status"),
        "user_id": meta.get("user_id") or user_id,
        # ML jobs predate created_at and use started_at; fall back so the
        # wire field is always populated.
        "created_at": meta.get("created_at") or meta.get("started_at"),
        "finished_at": meta.get("finished_at"),
        "pid": meta.get("pid"),
        "meta": extras,
    }


def _collect_namespace_jobs(namespace_type: str, lister_name: str) -> list[tuple[str, str, dict]]:
    """Collect all jobs from one namespace; returns list of (type, job_id, meta)."""
    store = _get_job_store()
    lister = getattr(store, lister_name)
    results: list[tuple[str, str, dict]] = []
    if namespace_type == "ml_train":
        for meta in lister():
            if isinstance(meta, dict):
                results.append((namespace_type, meta.get("job_id"), meta))
    else:
        for job_id, meta in lister():
            results.append((namespace_type, job_id, meta))
    return results


def _iter_all_job_metas() -> "Iterator[tuple[str, str, dict]]":
    """Yield ``(namespace_type, job_id, meta)`` across all 7 job_store namespaces.

    Scans all namespaces in parallel (ThreadPoolExecutor) to avoid the
    15-30s latency of 7 sequential DynamoDB Query calls.
    """
    with concurrent.futures.ThreadPoolExecutor(max_workers=7) as pool:
        futures = {
            pool.submit(_collect_namespace_jobs, ns, lister): ns
            for ns, lister in _JOB_TYPE_LISTERS.items()
        }
        for future in concurrent.futures.as_completed(futures):
            for item in future.result():  # raises on DynamoDB error — propagates to caller
                yield item


def _maybe_flip_zombie(namespace_type: str, job_id: str, meta: dict) -> dict:
    """Lazily flip a stale running job (dead pid) to interrupted, persisting it.

    Mirrors the restore-time semantics: a ``running`` job whose recorded pid is
    no longer alive is a zombie left by a crashed worker. We flip it to
    ``interrupted`` and persist via the namespace's updater so the next read is
    consistent. ``queued`` jobs are NOT flipped here (they may still be about to
    start); the restore path handles those at startup.
    """
    if meta.get("status") != "running":
        return meta
    pid = meta.get("pid")
    # Only flip when a pid was recorded AND that process is gone. A running job
    # with no pid yet (just launched, worker hasn't attached its subprocess) is
    # NOT a zombie — the startup restore path owns the no-pid reclassification.
    if pid is None or _is_pid_alive(int(pid)):
        return meta
    if job_id is None:
        return meta
    updater = getattr(_get_job_store(), _JOB_TYPE_UPDATERS[namespace_type])
    try:
        flipped = updater(
            job_id,
            {"status": "interrupted", "error": "process exited unexpectedly"},
        )
        _release_resource_job_if_terminal(flipped)
        return flipped
    except FileNotFoundError as exc:  # best-effort lazy flip
        logger.warning("lazy zombie-flip failed for %s: %s", job_id, exc)
        flipped = dict(meta)
        flipped["status"] = "interrupted"
        flipped["error"] = "process exited unexpectedly"
        _release_resource_job_if_terminal(flipped)
        return flipped


def _load_any_job_meta(job_id: str) -> Optional[tuple[str, str, str, dict[str, Any]]]:
    """Resolve ``job_id`` across all 6 namespaces.

    Returns ``(job_type, user_id, job_id, meta)`` for the first namespace that
    holds the id, or ``None`` if no namespace knows it. ``job_type`` reflects
    ``meta['job_type']`` when present (reanalyze).
    """
    store = _get_job_store()
    for namespace_type, getter_name in _JOB_TYPE_GETTERS.items():
        getter = getattr(store, getter_name)
        try:
            meta = getter(job_id)
        except ValueError:
            # Invalid job_id for the store allowlist — treat as "not in this ns".
            continue
        if meta is None:
            continue
        effective_type = meta.get("job_type") or namespace_type
        owner_user_id = str(meta.get("user_id") or "").strip()
        if not owner_user_id:
            continue
        return effective_type, owner_user_id, job_id, meta
    return None


def _live_data_for_job(job_id: str) -> Optional[dict]:
    """Look up live in-memory state for ``job_id`` across the per-type dicts.

    Returns the per-type dict's job entry if found, ``None`` otherwise.
    Used by ``GET /api/jobs/{job_id}`` to return live progress (logs,
    fold counters, etc.) when available, falling back to the orchestrator
    record for jobs that have already exited.
    """
    if job_id in _ml_jobs:
        return dict(_ml_jobs[job_id])
    if job_id in _backtest_jobs:
        # Drop the live ``proc`` reference — Popen is not JSON-serializable.
        snap = dict(_backtest_jobs[job_id])
        snap.pop("proc", None)
        return snap
    engine_record = engine_registry.get_engine_record(job_id)
    if engine_record is not None:
        snap = dict(engine_record)
        snap.pop("proc", None)
        return snap
    if job_id in _tune_jobs:
        return dict(_tune_jobs[job_id])
    if job_id in _autoresearch_jobs:
        return dict(_autoresearch_jobs[job_id])
    if job_id in _backfill_jobs:
        return dict(_backfill_jobs[job_id])
    return None


def _collect_all_job_views() -> list[dict]:
    """Collect and normalise all jobs across all 7 namespaces.

    Called inside ``asyncio.to_thread``; result is cached for
    ``JOBS_LIST_CACHE_TTL`` seconds so the UI's poll loop doesn't hammer
    DynamoDB on every tick. Zombie-flips happen on cache miss only (fine for
    an 8s TTL window).
    """
    views: list[dict] = []
    for namespace_type, job_id, meta in _iter_all_job_metas():
        if job_id is None:
            continue
        meta = _maybe_flip_zombie(namespace_type, job_id, meta)
        owner_user_id = str(meta.get("user_id") or "").strip()
        if not owner_user_id:
            continue
        view = _meta_to_job_view(namespace_type, owner_user_id, job_id, meta)
        views.append(view)
    return views


def _created_at_sort_key(v: dict) -> float:
    val = v.get("created_at", "")
    if not val:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    if not isinstance(val, str):
        return 0.0
    return datetime.datetime.fromisoformat(val.replace("Z", "+00:00")).timestamp()


@app.get("/api/jobs")
async def list_unified_jobs(
    type: Optional[str] = Query(default=None, description="Filter by job_type"),
    status: Optional[str] = Query(default=None, description="Filter by status"),
    user_id: Optional[str] = Query(default=None, description="Filter by user_id"),
    limit: Optional[int] = Query(default=None, ge=1, le=2000, description="Max jobs to return"),
    offset: int = Query(default=0, ge=0, description="Skip first N jobs (after sort)"),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """List the caller's jobs by fanning out across all 7 job_store namespaces.

    Auth is via ``X-Session-Id`` / ``X-Rivus-Token`` headers. Each running
    job with a dead pid is lazily flipped to ``interrupted`` and persisted.
    Optional ``type`` / ``status`` / ``limit`` / ``offset`` query params apply.
    Results are normalised to the historical JobRecord wire shape and sorted
    newest-first. The full unfiltered list is cached for ``JOBS_LIST_CACHE_TTL``
    seconds; per-caller ownership filtering is applied after the cache read.
    """
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)

    # ?user_id= filter is only allowed when caller == requested user or caller is admin.
    # Non-admin callers passing a foreign user_id would otherwise probe for job existence.
    if user_id is not None and caller_user_id is not None:
        _admin_uid = (_user_registry.get_first_admin() or {}).get("user_id")
        if caller_user_id != _admin_uid and user_id != caller_user_id:
            raise HTTPException(status_code=403, detail="Cannot filter by another user's id")

    all_views: list[dict] = await asyncio.to_thread(
        _cached, "jobs_list_all", JOBS_LIST_CACHE_TTL, _collect_all_job_views
    )

    views = _filter_by_owner(all_views, caller_user_id)

    if type is not None:
        views = [v for v in views if v["job_type"] == type]
    if status is not None:
        views = [v for v in views if v["status"] == status]
    if user_id is not None:
        views = [v for v in views if v["user_id"] == user_id]

    views = sorted(views, key=_created_at_sort_key, reverse=True)

    total = len(views)
    if offset:
        views = views[offset:]
    if limit is not None:
        views = views[:limit]

    return {"jobs": views, "total": total}


@app.get("/api/jobs/{job_id}")
async def get_unified_job(
    job_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return one job's record, augmented with live in-memory data when present.

    Resolution order:

    1. The per-type dict (``_ml_jobs`` / ``_backtest_jobs`` / etc.) — if the
       job is still tracked there, return its full live state under ``live``
       so the UI can render logs / progress without an extra round-trip.
    2. The persisted job_store meta (fanned across all 6 namespaces) — always
       returned under ``record`` so the caller has the canonical metadata even
       if no per-type entry exists (e.g. after a server restart).

    Returns 404 only if the job_id is unknown to BOTH the job store and every
    per-type dict. Header-aware callers may only read their own jobs.
    """
    resolved = await run_blocking(_load_any_job_meta, job_id)
    live = _live_data_for_job(job_id)
    if resolved is None and live is None:
        raise HTTPException(status_code=404, detail="Job not found")

    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    owner = None
    if resolved is not None:
        owner = resolved[1]
    elif isinstance(live, dict):
        owner = live.get("user_id")
    if not _ownership_check_read(caller_user_id, owner):
        raise HTTPException(status_code=403, detail="Caller cannot read this job")

    payload: dict = {"job_id": job_id}
    if resolved is not None:
        job_type, user_id_resolved, _jid, meta = resolved
        payload["record"] = _meta_to_job_view(job_type, user_id_resolved, job_id, meta)
    if live is not None:
        payload["live"] = live
    return payload


# Hard cap on the per-request log window. The default is 500 lines (plenty for
# a quick scroll in the UI); 2000 is the upper bound a single request can pull
# so a misbehaving client cannot accidentally pin gigabytes of log into memory.
_JOB_LOG_MAX_LIMIT = 2000


def _resolve_job_log_path(job_id: str) -> Optional[Path]:
    """Return the on-disk autoresearch ``job.log`` for ``job_id``, or ``None``.

    Autoresearch campaigns (``RC-<slug>-<hash>``) live under
    ``<RIVUS_DATABASE_DIR>/users/<user_id>/jobs/<job_id>/job.log``. The
    ``user_id`` is recorded in the in-memory ``_autoresearch_jobs`` map so we
    consult that first. If no owner is known, no filesystem log is returned.

    ML / generic jobs go through :class:`RivusJobStore`, whose logs live in
    DynamoDB (ADR-017) and have no filesystem path — those are served via
    :meth:`RivusJobStore.load_logs` in the endpoint, not here.

    Returning ``None`` lets the caller fall through to the DynamoDB-backed
    ML-job lookup (and ultimately a single 404) instead of leaking which
    backing store was probed.
    """
    user_id: Optional[str] = None
    job = _autoresearch_jobs.get(job_id)
    if isinstance(job, dict):
        user_id = job.get("user_id")
    if not user_id:
        return None
    candidate = _autoresearch_log_path(job_id, user_id)
    if candidate.is_file():
        return candidate
    return None


def _resolve_ml_job_log_lines(job_id: str) -> Optional[list[str]]:
    """Return the ML-job log lines for ``job_id`` from DynamoDB, or ``None``.

    ML job logs are stored in DynamoDB (ADR-017) via
    :meth:`RivusJobStore.append_log`. Returns ``None`` when the job_id is
    invalid (outside the hex/slug allowlist — e.g. ``RC-<slug>-<hash>``) or
    when the job has no persisted log at all, so the caller can emit a 404.
    """
    try:
        lines = _get_job_store().load_logs(job_id)
    except ValueError:
        # ``load_logs`` calls ``_validate_job_id`` which raises ``ValueError``
        # for ids outside the allowlist. That is a "not found" outcome from
        # the caller's perspective, not a 500.
        return None
    if not lines and _get_job_store().load_meta(job_id) is None:
        return None
    return lines


@app.get("/api/jobs/{job_id}/log")
async def get_unified_job_log(
    job_id: str,
    offset: int = Query(default=0, ge=0, description="0-indexed first line to return."),
    limit: int = Query(
        default=500,
        ge=1,
        description=(
            "Maximum lines to return. Hard-capped at "
            f"{_JOB_LOG_MAX_LIMIT} to bound per-request memory."
        ),
    ),
):
    """Return a paginated window of ``job.log`` from disk for ``job_id``.

    Unlike ``/api/research/autoresearch/{job_id}`` which only returns the tail
    of the in-memory log buffer, this endpoint reads the persisted ``job.log``
    so completed/failed jobs remain inspectable after the worker has exited.

    The file is never materialised as a Python list — we open it twice and
    use ``itertools.islice`` so a 100k-line log only costs O(limit) memory.

    Returns 404 if no log exists under either the autoresearch filesystem
    layout or the DynamoDB-backed :class:`RivusJobStore` layout.
    """
    effective_limit = min(limit, _JOB_LOG_MAX_LIMIT)

    log_path = _resolve_job_log_path(job_id)
    if log_path is not None:
        # Autoresearch layout — stream from the on-disk file. First pass counts
        # total lines without holding the file in memory; second pass uses
        # islice to read only the requested window.
        with log_path.open("r", encoding="utf-8", errors="replace") as fh:
            total_lines = sum(1 for _ in fh)
        lines = []
        if offset < total_lines and effective_limit > 0:
            with log_path.open("r", encoding="utf-8", errors="replace") as fh:
                for raw in itertools.islice(fh, offset, offset + effective_limit):
                    # Strip only the line terminator — preserve any internal
                    # whitespace so structured log payloads (JSON, indented
                    # stack traces) round-trip unchanged.
                    lines.append(raw.rstrip("\r\n"))
    else:
        # ML / generic job layout — logs live in DynamoDB; load and window
        # the in-memory list.
        all_lines = _resolve_ml_job_log_lines(job_id)
        if all_lines is None:
            raise HTTPException(status_code=404, detail="Job log not found")
        total_lines = len(all_lines)
        lines = all_lines[offset : offset + effective_limit] if effective_limit > 0 else []

    return {
        "job_id": job_id,
        "lines": lines,
        "total_lines": total_lines,
        "offset": offset,
        "limit": effective_limit,
        "has_more": offset + effective_limit < total_lines,
    }


def _terminate_job_on_owning_surface(job_type: str, job_id: str) -> None:
    """Send a stop signal to the surface that actually runs job_id.

    autoresearch    → agent worker POST /research/campaign/{id}/terminate for
                      legacy agent-worker-owned campaigns; local-agent-owned
                      campaigns have no remote surface to terminate
    all other types → compute worker DELETE /jobs/{id}

    The existing compute worker DELETE /jobs/{id} has terminate-semantics
    (SIGTERMs the subprocess, marks cancelled) — no new endpoint needed.

    Unreachable surface is tolerated: structured warning logged, function returns.
    Called from _cancel_job, _reap_zombie_agent_campaigns, and _watch_ml_worker_job.
    External HTTP calls — try/except permitted per the charter.
    """
    import httpx as _httpx

    if job_type == "autoresearch":
        meta = _get_job_store().get_autoresearch_meta(job_id)
        if meta and meta.get(LIFECYCLE_OWNER_FIELD) == LIFECYCLE_OWNER_LOCAL_AGENT:
            logger.info(
                "local_agent_campaign_terminate_noop",
                extra={"job_id": job_id},
            )
            return
        try:
            agent_url = _get_agent_worker_url()
            if not agent_url:
                logger.warning(
                    "agent_worker_terminate_skipped_no_url",
                    extra={"job_id": job_id},
                )
                return
            resp = _httpx.post(
                f"{agent_url}/research/campaign/{job_id}/terminate",
                headers=_agent_worker_auth_headers_if_configured(audience=agent_url),
                timeout=5.0,
            )
            logger.info(
                "agent_worker_campaign_terminated",
                extra={"job_id": job_id, "status_code": resp.status_code},
            )
        except Exception as exc:  # noqa: BLE001 — external HTTP call
            logger.warning(
                "agent_worker_terminate_unreachable",
                extra={"job_id": job_id, "error": str(exc)},
            )
    else:
        try:
            worker_url = _get_compute_worker_url()
            resp = _internal_service_request(
                _httpx.delete,
                f"{worker_url}/jobs/{job_id}",
                base_url=worker_url,
                headers=_internal_worker_headers(),
                timeout=5.0,
            )
            logger.info(
                "compute_worker_job_terminated",
                extra={"job_id": job_id, "status_code": resp.status_code},
            )
        except Exception as exc:  # noqa: BLE001 — external HTTP call
            logger.warning(
                "compute_worker_terminate_unreachable",
                extra={"job_id": job_id, "error": str(exc)},
            )


def _cancel_job(job_id: str, caller_user_id: Optional[str]) -> Optional[str]:
    """SIGTERM a job's pid (if any) and flip its persisted status to cancelled.

    Returns the new status (``"cancelled"``) on success, ``None`` if the job
    is unknown to every namespace. Raises ``PermissionError`` if a header-aware
    caller does not own the job, and ``RuntimeError`` when the job could not be
    stopped — either a trading-worker engine that stayed registered as running,
    or an ``OwnProcessGroupError`` refusal because the recorded pid resolved to
    this server's own process group (see :mod:`rivus.process_signal`). The
    cancel route maps ``RuntimeError`` to a 503 rather than reporting a
    cancellation that did not happen.
    """
    if caller_user_id:
        store = _get_job_store()
        load_batch = getattr(store, "load_backtest_batch", None)
        batch_parent = load_batch(job_id, caller_user_id) if callable(load_batch) else None
        if batch_parent is not None:
            finished_at = datetime.datetime.now(datetime.timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%S.%fZ"
            )
            terminal = store.claim_backtest_batch_terminal(
                job_id,
                caller_user_id,
                expected_statuses=frozenset({"queued", "running"}),
                expected_index=int(batch_parent["next_child_index"]),
                expected_active_child_id=batch_parent.get("active_child_id"),
                terminal={
                    "status": "cancelled",
                    "error": "cancelled by user",
                    "completed_at": finished_at,
                    "updated_at": finished_at,
                },
            )
            if terminal.get("status") != "cancelled":
                return str(terminal.get("status"))
            if batch_parent.get("semantics") == "independent":
                # ADR-046: fan cancellation out to every non-terminal child —
                # there is no single active_child_id for this mode. Each
                # terminated child's own already-running reconciler observes
                # the resulting worker terminal status and finalizes that
                # child row independently (same fire-and-forget pattern the
                # stateful single-child path below already relies on).
                for child_id in batch_parent.get("child_ids") or []:
                    if not isinstance(child_id, str):
                        continue
                    child_meta = store.load_backtest_meta(child_id)
                    if child_meta is not None and child_meta.get("status") in {
                        "queued",
                        "running",
                    }:
                        _terminate_job_on_owning_surface("backtest", child_id)
            else:
                active_child = terminal.get("active_child_id")
                if isinstance(active_child, str) and active_child:
                    _terminate_job_on_owning_surface("backtest", active_child)
            from rivus.mcp.tools import _sync_strategy_registry_backtest_failure

            _sync_strategy_registry_backtest_failure(
                {
                    **batch_parent,
                    "job_id": job_id,
                    "status": "failed",
                    "error": "cancelled by user",
                    "strategy_name": batch_parent.get("strategy_id"),
                    "config_overrides": (batch_parent.get("normalized_config") or {}).get(
                        "overrides", {}
                    ),
                }
            )
            return "cancelled"

    resolved = _load_any_job_meta(job_id)
    if resolved is None:
        return None
    job_type, owner, _jid, meta = resolved
    namespace_type_logical = JOB_NAMESPACE_BY_JOB_TYPE[job_type]
    if not _ownership_check_write(caller_user_id, owner):
        raise PermissionError("Caller cannot cancel this job")
    from rivus.mcp.tools import _WORKER_TERMINAL

    if (
        namespace_type_logical is not JobNamespaceType.engine
        and meta.get("status") in _WORKER_TERMINAL
    ):
        return str(meta.get("status"))
    pid = meta.get("pid")
    if namespace_type_logical is JobNamespaceType.engine and pid is None:
        if not _cancel_trading_worker_engine_job_sync(job_id):
            raise RuntimeError(
                "Failed to stop trading worker engine job; engine remains registered as running"
            )
        engine_registry.pop_engine_record(job_id)
        updater = getattr(_get_job_store(), _JOB_TYPE_UPDATERS[namespace_type_logical.value])
        finished_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        updater(job_id, {"status": "cancelled", "finished_at": finished_at})
        _release_resource_job_from_meta(meta)
        return "cancelled"
    if pid is not None:
        try:
            sigterm_process_group(job_id, int(pid))
        except PermissionError:
            logger.warning(
                "no permission to SIGTERM pgid for pid=%s (%s); falling back", pid, job_id
            )
            try:
                os.kill(int(pid), signal.SIGTERM)
            except OSError as exc:
                logger.warning("fallback SIGTERM failed for %s pid=%s: %s", job_id, pid, exc)
        except OSError as exc:
            logger.warning("killpg failed for %s pid=%s: %s", job_id, pid, exc)

        # Give the process group 10 s to exit gracefully; escalate to SIGKILL.
        def _deferred_sigkill(iped: int) -> None:
            import time as _time

            _time.sleep(10)
            if not _is_pid_alive(iped):
                return
            try:
                sigkill_process_group(job_id, iped)
            except OwnProcessGroupError:
                return
            except OSError:
                try:
                    os.kill(iped, signal.SIGKILL)
                except OSError:
                    pass

        threading.Thread(target=_deferred_sigkill, args=(int(pid),), daemon=True).start()
    updater = getattr(_get_job_store(), _JOB_TYPE_UPDATERS[namespace_type_logical.value])
    finished_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    updater(job_id, {"status": "cancelled", "finished_at": finished_at})
    # Sync each namespace's own in-memory dict so the GET detail endpoint does
    # not keep reporting "running" after a cancel (each dict is consulted
    # first by its own read path and would shadow the store's terminal status
    # without this update). Guard on the resolved type so a same-keyed job of
    # another type can never have its entry mutated here.
    if namespace_type_logical is JobNamespaceType.autoresearch:
        in_mem = _autoresearch_jobs.get(job_id)
        if in_mem is not None:
            in_mem["status"] = "cancelled"
            in_mem["finished_at"] = finished_at
            logger.info("autoresearch_in_memory_cancel_synced", extra={"job_id": job_id})
            _release_resource_job_from_meta(in_mem)
        else:
            _release_resource_job_from_meta(meta)
    elif namespace_type_logical is JobNamespaceType.ml_labels:
        in_mem = _ml_jobs.get(job_id)
        if in_mem is not None:
            in_mem["status"] = "cancelled"
            in_mem["finished_at"] = finished_at
            logger.info("ml_labels_in_memory_cancel_synced", extra={"job_id": job_id})
            _release_resource_job_from_meta(in_mem)
        else:
            _release_resource_job_from_meta(meta)
    elif namespace_type_logical is JobNamespaceType.backtest:
        with _backtest_capacity_lock:
            in_mem = _backtest_jobs.get(job_id)
            if in_mem is not None:
                # Re-assign (not in-place mutate) so _PersistingDict.__setitem__
                # persists the write and invalidates the list-view cache;
                # _lookup_backtest_job/_collect_backtest_jobs read this dict
                # first and would otherwise keep shadowing the durable
                # "cancelled" status written above with a stale "running".
                updated = {**in_mem, "status": "cancelled", "finished_at": finished_at}
                _backtest_jobs[job_id] = updated
                logger.info("backtest_in_memory_cancel_synced", extra={"job_id": job_id})
                _release_resource_job_from_meta(updated)
            else:
                _release_resource_job_from_meta(meta)
    else:
        _release_resource_job_from_meta(meta)
    # Revert the owning strategy out of BACKTESTING when a backtest job is
    # cancelled by the user. Without this, cancelling a running backtest
    # reproduces the exact bug fixed for the worker-failure path: the
    # strategy record stays at lifecycle_state=BACKTESTING forever because
    # this cancel path writes straight to the job store and never runs
    # through the reconciler's terminal-status branch
    # (_reconcile_backtest_job / _sync_strategy_registry_backtest_failure).
    # ``meta`` here is the same job dict shape the reconciler already builds
    # (strategy_name/strategy_id, user_id, worldview_id, config_overrides),
    # so we reuse the identical sync helper with a synthesized failure reason.
    if namespace_type_logical is JobNamespaceType.backtest:
        from rivus.mcp.tools import (
            _sync_strategy_registry_backtest_failure,
            mirror_attempt_terminal_to_logical,
        )

        _sync_strategy_registry_backtest_failure(
            {**meta, "status": "failed", "error": "cancelled by user"}
        )
        # Cancelling a retry attempt must terminalize the logical job too
        # (ADR-181); otherwise the cancel leaves it queued forever.
        mirror_attempt_terminal_to_logical(
            {**meta, "job_id": job_id, "status": "cancelled"},
            final_status="cancelled",
            error="cancelled by user",
            finished_at=finished_at,
            recorded_by_suffix="cancel",
        )
    # Terminate the job on whichever surface owns it (agent worker or compute worker).
    if namespace_type_logical is not JobNamespaceType.engine:
        _terminate_job_on_owning_surface(namespace_type_logical.value, job_id)
    return "cancelled"


@app.post("/api/jobs/{job_id}/cancel")
async def cancel_unified_job(
    job_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Cancel a job by SIGTERM'ing its pid and flipping its status to cancelled.

    Returns 200 on success, 404 if the job_id is unknown to every job_store
    namespace, 403 if a header-aware caller does not own the job.
    """
    caller_user_id = _require_caller_user_id(_caller_session_id, _caller_rivus_token)
    try:
        # _cancel_job does blocking work (SIGTERM + a terminate HTTP call to the
        # owning surface); offload it so the event loop is never stalled.
        new_status = await asyncio.to_thread(_cancel_job, job_id, caller_user_id)
    except PermissionError:
        raise HTTPException(status_code=403, detail="Caller cannot cancel this job")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if new_status is None:
        raise HTTPException(status_code=404, detail="Job not found")
    _invalidate_cache("jobs_list_all")
    # A cancelled eval/compute job must drop out of the JobsTray on the next
    # poll rather than lingering for up to JOBS_LIST_CACHE_TTL. The cancel
    # endpoint is job-type-agnostic, so invalidate the caller's tray slot
    # unconditionally (cheap no-op when the caller has no cached tray entry).
    _compute_jobs_tray_cache.invalidate(caller_user_id)
    return {"ok": True, "job_id": job_id, "status": new_status}


# ---------------------------------------------------------------------------
# Live strategy inspection — /api/live/*
# ---------------------------------------------------------------------------


_CONFIG_METADATA_KEYS = frozenset({"_backtest_metrics", "_performance_gates"})


@dataclass(frozen=True)
class LiveEngineIdentity:
    strategy_id: str
    strategy_name: str
    mode: str


def _engine_id_for_strategy_run(strategy_id: str) -> str:
    """Return a unique, filesystem-safe engine/job id for a strategy run."""
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", strategy_id).strip("-._")[:48]
    if not slug:
        raise HTTPException(status_code=400, detail="strategy_id must contain an id character")
    return f"{slug}-{uuid.uuid4().hex[:8]}"


def _engine_ids_for_ref(ref: StrategyRef) -> list[str]:
    """Every in-memory engine id recorded under a tenant-scoped strategy identity.

    No status filter — the registry is boot-seeded with EVERY historical engine
    record for the strategy (``job_store._restore_typed_jobs`` preserves
    terminal statuses), so this list includes long-dead engines. It was called
    ``_running_engine_ids_for_strategy``, a name that promised a liveness
    filter it never applied (RV-running-engine-count-81c5).

    ``strategy_id`` alone is NOT a unique key across the registry — the same
    string is legitimately shared by multiple tenants today (see ADR-152), so
    ``ref`` (which carries ``user_id``) is the only admissible argument. A
    caller that needs every tenant's engines for a given ``strategy_id`` must
    iterate tenants explicitly, not call this with a synthetic/omitted
    ``user_id``.

    ADR-161: the tenant scope is now structural — ``engines_owned_by`` returns
    strictly ``ref.user_id``'s engines, so the ownership half of the match is no
    longer a hand-written clause that a future edit could drop.

    A stop path must use :func:`_engine_ids_needing_stop` instead; a liveness
    read must use ``rivus.strategy_runtime_status``.
    """
    return [
        engine_id
        for engine_id, engine in engine_registry.engines_owned_by(ref.user_id)
        if engine.get("strategy_id") == ref.strategy_id
    ]


def _engine_has_live_local_process(engine_id: str) -> bool:
    """Whether ``engine_id``'s in-memory entry owns a not-yet-exited subprocess."""
    engine = engine_registry.get_engine_record(engine_id)
    if not isinstance(engine, dict):
        return False
    proc = engine.get("proc")
    if proc is None:
        return False
    return proc.poll() is None


def _durable_confirmed_terminal_ids(candidate_ids: frozenset[str]) -> Optional[frozenset[str]]:
    """Subset of ``candidate_ids`` the DURABLE store POSITIVELY confirms is dead.

    Two stages, because absence of evidence is not evidence of death here:

    1. The cheap ``live_relevant_engine_statuses()`` prefix scan (the same
       primitive ``strategy_runtime_status._scoped_durable_views`` uses) removes
       every candidate the durable store already reports as non-terminal.
    2. Each remaining candidate is point-read, and is confirmed dead ONLY when
       its durable row exists AND carries a terminal status.

    Stage 2 is not redundant belt-and-braces: it is the whole safety property.
    Both durable backends SWALLOW a failed status query and return zero rows
    rather than raising — ``store_dynamodb`` returns the accumulated (empty)
    page list on a first-page ``ClientError`` (AccessDenied, a missing or
    rebuilding GSI, ValidationException, post-retry throughput errors), and
    ``store_postgres`` returns ``[]`` on any ``psycopg2.Error``. Inferring
    "dead" from stage-1 absence alone therefore turned a store outage into
    "every candidate is confirmed dead", so the stop path reported success
    while a real AWS Batch engine kept trading. A missing durable row and an
    unreadable store now both mean ATTEMPT.

    The point reads cost nothing on the common path — they are bounded by the
    terminal-LOOKING subset, and this runs only on an explicit stop request,
    not on a polled endpoint.

    Returns ``None`` — never an empty set standing in for "confirmed nothing" —
    when the durable query itself raises, so the caller can tell "durable says
    these are dead" apart from "durable is unreadable, so nothing may be
    skipped".

    Evaluated against the shared ``RuntimeStatusProjection``/``union_durable_only_
    into_effective`` accessor (RV-engine-view-durable-union-1945) and confirmed to
    stay separate: this function's whole purpose is minimal, conservative
    *confirmation* ("does the durable store positively confirm death"), the
    opposite of the union's maximal-*visibility* purpose, and the union's
    effective-wins rule would let a stale in-memory terminal view mask a durable
    ``running`` row — exactly what this function's stop-path safety contract
    forbids. Its ``Optional[frozenset]`` return also distinguishes "confirmed
    dead" from "store unreadable", a distinction the projection layer cannot
    express (it raises ``RuntimeStatusStoreError`` instead of returning ``None``).
    """
    from rivus.job_store import engine_status_is_terminal, live_relevant_engine_statuses

    store = _get_job_store()
    try:
        non_terminal_ids = {
            job_id
            for job_id, _meta in store.list_engine_jobs_by_status(live_relevant_engine_statuses())
            if job_id in candidate_ids
        }
        confirmed: set[str] = set()
        for engine_id in candidate_ids - non_terminal_ids:
            meta = store.get_engine_meta(engine_id)
            if meta is not None and engine_status_is_terminal(meta.get("status")):
                confirmed.add(engine_id)
    except Exception as exc:  # noqa: BLE001 — durable-store I/O; unresolved means skip nobody
        logger.warning(
            "engine_stop_durable_confirmation_failed",
            extra={"candidate_count": len(candidate_ids), "error": str(exc)},
        )
        return None
    return frozenset(confirmed)


def _engine_ids_needing_stop_for_strategies(refs: Iterable[StrategyRef]) -> list[str]:
    """Engine ids across several tenant-scoped strategy refs a stop path must attempt.

    SAFETY CONTRACT (RV-running-engine-count-81c5 AC8). An engine may be
    excluded from a stop attempt ONLY when the DURABLE job store POSITIVELY
    confirms it is dead — never on the in-memory registry status alone,
    which is known to go stale in the terminal direction
    (RV-engine-status-stale-inmem-ed27 documents a production case reading
    in-memory ``interrupted`` while the durable record read ``running``;
    nothing refreshes the in-memory dict for Batch-dispatched engines). Three
    consequences, all deliberate:

    * A candidate whose in-memory status already looks non-terminal, or that
      owns a live local subprocess, is never durable-read at all — it goes
      straight into the attempt set. A live subprocess in particular is always
      attempted even when it has no durable row, because terminating it is the
      one stop action no later reconciler can recover.
    * A candidate with NO durable row is attempted. Absence is not proof of
      death; see :func:`_durable_confirmed_terminal_ids` for the swallowed
      store-error shape that made absence-based inference unsafe.
    * When the durable store cannot be read, EVERY candidate is attempted. That
      is the explicit safe path, not a fallback default: attempting a stop on an
      already-dead engine is a harmless idempotent no-op (see
      :func:`_cancel_trading_worker_engine_job_sync`'s own 404-plus-durable-
      terminal handling), whereas skipping a live one leaks a running engine —
      and ``strategy_action(stop)`` only kills local subprocesses, so a leaked
      AWS Batch engine keeps trading after being reported stopped.

    Takes the whole ref set at once so a multi-variant caller
    (``tools_strategy_lifecycle._stop_engines_for_variants``) pays ONE durable
    confirmation for every variant rather than one per variant.

    Returns the deduplicated candidates in ``refs``-then-registry order.
    """
    from rivus.strategy_runtime_status import is_effectively_running_status

    candidate_ids: list[str] = []
    seen: set[str] = set()
    for ref in refs:
        for engine_id in _engine_ids_for_ref(ref):
            if engine_id not in seen:
                seen.add(engine_id)
                candidate_ids.append(engine_id)
    if not candidate_ids:
        return []
    terminal_looking = frozenset(
        engine_id
        for engine_id in candidate_ids
        if not is_effectively_running_status(
            (engine_registry.get_engine_record(engine_id) or {}).get("status")
        )
        and not _engine_has_live_local_process(engine_id)
    )
    if not terminal_looking:
        return candidate_ids
    confirmed_terminal = _durable_confirmed_terminal_ids(terminal_looking)
    if confirmed_terminal is None:
        return candidate_ids
    return [engine_id for engine_id in candidate_ids if engine_id not in confirmed_terminal]


def _engine_ids_needing_stop(ref: StrategyRef) -> list[str]:
    """Single-ref spelling of :func:`_engine_ids_needing_stop_for_strategies`."""
    return _engine_ids_needing_stop_for_strategies((ref,))


def _start_live_strategy_for_user(
    strategy_id: str,
    mode: Optional[str],
    caller_user_id: str,
    *,
    live_launch_approved: bool = False,
) -> dict[str, Any]:
    """Start a paper/live strategy for an already-authenticated user.

    ``live_launch_approved`` is the fail-safe real-money gate: it defaults to
    ``False`` so any caller that does not explicitly assert human approval
    cannot dispatch a live engine. A live launch is only legitimate after
    ``promote_strategy(to="live")`` consumes a human approval code, so the two
    unapproved entry points (MCP ``start_strategy``, REST
    ``/api/live/strategies/{id}/start``) must pass ``True`` only when the
    strategy is already ``LIVE``-approved (``strategy_is_live_approved``).
    """
    tmpl = _resolve_deploy_template(strategy_id, mode, caller_user_id)

    if tmpl["mode"] == "live" and not live_launch_approved:
        raise HTTPException(
            status_code=403,
            detail=(
                "Real-money live launch requires a human-approved promotion. "
                'Run promote_strategy(strategy_id, to="live") and complete the '
                "approval-code flow; live engines cannot be started directly."
            ),
        )

    # Auth and template resolution are already done. Short-circuit here to
    # avoid spawning a second engine process for the same strategy/config row.
    # The resolver is scoped to caller_user_id, so an engine some other
    # tenant owns under a colliding strategy_id is never a dedupe candidate.
    for existing_engine_id in _engine_ids_for_ref(StrategyRef(caller_user_id, strategy_id)):
        existing = engine_registry.get_engine_record(existing_engine_id)
        if existing is None:
            continue
        if existing.get("mode") != tmpl["mode"]:
            continue
        proc = existing.get("proc")
        if proc is not None:
            if proc.poll() is None:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "error": "engine_already_running",
                        "engine_id": existing_engine_id,
                        "strategy_id": strategy_id,
                    },
                )
            # An exited local process is still a locally-owned lifecycle.  Do
            # not let a durable worker record override that ownership path;
            # its reaping and restart semantics remain unchanged here.
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "engine_already_running",
                    "engine_id": existing_engine_id,
                    "strategy_id": strategy_id,
                },
            )
        if existing.get("status") != "running":
            continue

        # Worker-owned engines have no local subprocess.  Do not let a stale
        # in-memory ``running`` entry block a new launch once its authoritative
        # durable record says that the previous run is terminal.  Any unknown
        # durable state remains a conflict: starting in that case could create
        # a duplicate engine.
        try:
            durable_meta = _get_job_store().get_engine_meta(existing_engine_id)
        except Exception as exc:
            logger.warning(
                "engine_start_durable_state_read_failed",
                extra={"engine_id": existing_engine_id, "error": str(exc)},
            )
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "engine_already_running",
                    "engine_id": existing_engine_id,
                    "strategy_id": strategy_id,
                },
            )
        durable_status = durable_meta.get("status") if isinstance(durable_meta, dict) else None
        if engine_status_is_terminal(durable_status):
            engine_registry.pop_engine_record(existing_engine_id)
            logger.info(
                "engine_start_stale_local_entry_reaped",
                extra={"engine_id": existing_engine_id, "durable_status": durable_status},
            )
            continue
        raise HTTPException(
            status_code=409,
            detail={
                "error": "engine_already_running",
                "engine_id": existing_engine_id,
                "strategy_id": strategy_id,
            },
        )

    rel_or_abs = tmpl["config_path"]
    if str(rel_or_abs).startswith(_STRATEGY_CATALOG_SENTINEL):
        config = _resolve_catalog_variant_config(strategy_id, caller_user_id)
        if config is None:
            raise HTTPException(status_code=404, detail=f"Strategy not found: {strategy_id}")

        config["mode"] = tmpl["mode"]
        from rivus.worker.runner import _finalize_fetch_instruments_and_exchange

        try:
            _finalize_fetch_instruments_and_exchange(config, config.get("primary_frequency"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    elif str(rel_or_abs).startswith(_USER_STRATEGY_STORE_SENTINEL):
        try:
            config = _load_config_by_path(str(rel_or_abs))
        except (FileNotFoundError, KeyError) as exc:
            raise HTTPException(status_code=404, detail=str(exc))
    else:
        raise HTTPException(
            status_code=500,
            detail=(
                f"Unrecognised config_path form (expected {_STRATEGY_CATALOG_SENTINEL} or "
                f"{_USER_STRATEGY_STORE_SENTINEL} sentinel): {rel_or_abs!r}"
            ),
        )

    config["mode"] = tmpl["mode"]
    config["user_id"] = caller_user_id

    registry_key = tmpl.get("strategy_name")
    if not isinstance(registry_key, str) or not registry_key:
        raise HTTPException(status_code=500, detail="Deploy template missing strategy_name")
    config["strategy_id"] = strategy_id

    if tmpl["mode"] == "live":
        from rivus.secrets_loader import preflight_user_scoped_engine_credentials

        try:
            preflight_user_scoped_engine_credentials(
                {
                    "job_type": "engine",
                    "user_id": caller_user_id,
                    "strategy_id": strategy_id,
                    "strategy_name": registry_key,
                    "mode": tmpl["mode"],
                    "exchange": config.get("exchange"),
                    "instruments": config.get("instruments"),
                    "config": config,
                }
            )
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    engine_id = _engine_id_for_strategy_run(strategy_id)

    from rivus.session_context import reset_current_session_user_id, set_current_session_user_id

    _session_user_restore = set_current_session_user_id(caller_user_id)
    try:
        try:
            data = call_tool(
                start_engine,
                strategy_id=registry_key,
                config=json.dumps(config),
                engine_id=engine_id,
                user_id=caller_user_id,
            )
        except ToolError as exc:
            raise HTTPException(
                status_code=400, detail=exc.message or "start_engine failed"
            ) from exc
    finally:
        reset_current_session_user_id(_session_user_restore)

    _invalidate_cache("jobs_list_all")
    return {
        "engine_id": engine_id,
        "mode": tmpl["mode"],
        "strategy_id": strategy_id,
        "pid": data.get("pid"),
    }


def _engine_cancel_404_is_terminal(engine_id: str) -> bool:
    """Disambiguate a trading-worker cancel 404 into idempotent-success vs failure.

    The worker returns 404 only when AWS Batch itself reports no live job for
    ``engine_id`` — ``BatchRegistry.cancel`` no longer stops at a missing
    durable mapping, it asks AWS by the engine's deterministic Batch job name
    and terminates whatever is still alive. So a 404 is never "a live engine we
    lost track of"; it is ambiguous only between an engine that already reached
    a terminal state (its cancellation already took effect) and one that was
    never actually dispatched (a genuine bug/race). The durable engine-job
    record disambiguates those two, and only those two — a
    terminal durable status means the desired end state is already achieved, so
    the 404 is idempotent success; any non-terminal (or unreadable) status means
    the caller believed the engine was running and the worker cannot confirm the
    stop, which stays a reported failure.
    """
    try:
        durable_meta = _get_job_store().get_engine_meta(engine_id)
    except Exception as exc:  # noqa: BLE001 — durable read is best-effort disambiguation
        logger.warning(
            "trading_worker_engine_cancel_durable_read_failed",
            extra={"engine_id": engine_id, "error": str(exc)},
        )
        return False
    durable_status = durable_meta.get("status") if isinstance(durable_meta, dict) else None
    if engine_status_is_terminal(durable_status):
        logger.info(
            "trading_worker_engine_cancel_already_terminal",
            extra={"engine_id": engine_id, "durable_status": durable_status},
        )
        return True
    logger.warning(
        "trading_worker_engine_cancel_not_found",
        extra={"engine_id": engine_id, "durable_status": durable_status},
    )
    return False


def _cancel_trading_worker_engine_job_sync(engine_id: str) -> bool:
    """Cancel the trading-worker job that owns a running engine id (sync).

    Shared core for both the async ``stop_live_strategy`` REST caller and the
    sync ``_stop_engine_for_user`` MCP caller — see
    ``_cancel_trading_worker_engine_job`` for the async wrapper. Returns
    True when the trading worker confirmed cancellation, OR when the worker
    reports the job is already gone (404) AND the durable engine-job record is
    already terminal — that is idempotent success: the desired end state
    (stopped) is already achieved, e.g. a retry after a cancel that succeeded
    server-side but timed out client-side. Returns False when the worker URL is
    unconfigured, the worker is unreachable, the worker rejected the cancel with
    any other error status (e.g. 502 — AWS refused the Batch TerminateJob, whose
    detail names the engine and Batch job ids), or the job is gone (404) while
    the durable record is NOT terminal (a genuine dispatch bug/race where the
    engine was never actually running) — callers MUST treat False as "the engine
    may still be running" and must not report a successful stop.
    """
    import httpx as _httpx

    try:
        worker_url = _get_trading_worker_url()
    except HTTPException:
        logger.warning(
            "trading_worker_engine_cancel_skipped_no_url",
            extra={"engine_id": engine_id},
        )
        return False

    try:
        headers = _internal_worker_headers()
        resp = _httpx.delete(
            f"{worker_url}/jobs/{engine_id}",
            headers=headers,
            timeout=_TRADING_WORKER_CANCEL_TIMEOUT_SECONDS,
        )
        if resp.status_code == 404:
            return _engine_cancel_404_is_terminal(engine_id)
        if resp.status_code >= 400:
            # The worker's body names the engine and the AWS Batch job it could
            # not terminate; raise_for_status() alone drops it, leaving the
            # operator a bare status code for an engine that may still trade.
            logger.error(
                "trading_worker_engine_cancel_rejected",
                extra={
                    "engine_id": engine_id,
                    "status_code": resp.status_code,
                    "worker_detail": resp.text,
                },
            )
            return False
        logger.info(
            "trading_worker_engine_cancelled",
            extra={"engine_id": engine_id, "worker_url": worker_url},
        )
        return True
    except (RuntimeError, _httpx.HTTPError) as exc:
        logger.warning(
            "trading_worker_engine_cancel_unreachable",
            extra={"engine_id": engine_id, "error": str(exc)},
        )
        return False


def _stop_engine_for_user(engine_id: str, caller_user_id: str) -> bool:
    """Terminate one running engine owned by ``caller_user_id``. Idempotent.

    Synchronous counterpart to the ``/api/live/strategies/{id}/stop`` route,
    for the strategy-lifecycle tools' pause/stop/retire/rollback actions.
    Returns True when the engine is confirmed stopped (already absent,
    local subprocess terminated, or the trading-worker Batch job cancelled).
    Returns False when a trading-worker cancellation was attempted and
    failed — the engine may still be running, and the caller must not
    report a successful stop. Raises on an ownership mismatch so one user
    can never stop another's engine.
    """
    engine = engine_registry.get_engine_record(engine_id)
    if engine is None:
        # No in-memory record to check ownership against directly. This
        # function has two callers with different preconditions:
        #
        # * tools_strategy_lifecycle._stop_engines_for_variants only reaches
        #   this function for an engine_id the tenant-scoped resolver
        #   (_engine_ids_for_ref, via StrategyRef(caller_user_id, ...)) just
        #   confirmed is both present in the registry AND owned by
        #   caller_user_id, so for that caller this branch is reachable only
        #   via a narrow same-request race (another thread popping the entry
        #   between that resolve and this call), not — per
        #   _engine_ids_for_ref's own docstring — "after a server restart"
        #   (the registry is boot-seeded with every historical engine record,
        #   so a real engine's id is never absent here post-restart for that
        #   caller).
        # * rivus.routes.admin.stop_admin_engine (ADR-160) passes a raw URL
        #   path parameter and does NOT get that guarantee for free — an
        #   admin can type any string. Its safety comes from an explicit
        #   existence check the route performs BEFORE calling this function
        #   (known via engine_registry.has_engine(engine_id), or the durable
        #   job store has a record), which raises 404 for an unknown
        #   engine_id and never reaches this function at all in that case.
        #   This branch is therefore still only reachable for the admin
        #   caller when the engine is durably known but absent from the
        #   registry (e.g. a worker-owned engine never locally seeded).
        #
        # Either way, look the engine up in the durable store instead of
        # writing blind for whatever engine_id was passed, so this durable
        # write still honors the ownership contract for both callers.
        try:
            durable_meta = _get_job_store().get_engine_meta(engine_id)
        except Exception as exc:  # noqa: BLE001 — durable-store I/O, ownership-gating read
            # Q3 fix (reviewer finding on PR #1382): a failed read is NOT the
            # same as "no record exists" (that case reaches the ownership
            # check below with durable_meta=None and correctly falls through
            # to write -- there is nothing to own). Here we genuinely do not
            # know who owns this engine_id, so refuse the write rather than
            # guess -- fail-open on an ownership-gating branch is exactly the
            # shape this function's own docstring promises it does not have.
            logger.warning("job_store.get_engine_meta failed for engine %s: %s", engine_id, exc)
            raise HTTPException(status_code=403, detail="Forbidden") from exc
        if durable_meta is not None and not _ownership_check_write(
            caller_user_id, durable_meta.get("user_id")
        ):
            raise HTTPException(status_code=403, detail="Forbidden")
        try:
            from rivus.engine_desired_state import DESIRED_STATE_STOPPED

            _get_job_store().update_engine_meta(engine_id, {"desired_state": DESIRED_STATE_STOPPED})
        except Exception as exc:  # noqa: BLE001 — persistence is best-effort
            logger.warning("job_store.update_engine_meta failed for engine %s: %s", engine_id, exc)
        return True
    if not _ownership_check_write(caller_user_id, engine.get("user_id")):
        raise HTTPException(status_code=403, detail="Forbidden")
    proc = engine.get("proc")
    if proc is not None:
        if proc.poll() is None:
            proc.terminate()
    else:
        if not _cancel_trading_worker_engine_job_sync(engine_id):
            return False
    engine_registry.pop_engine_record(engine_id)
    try:
        _release_resource_job_from_meta(engine)
        from rivus.engine_desired_state import DESIRED_STATE_STOPPED, ENGINE_STATUS_STOPPED

        _get_job_store().update_engine_meta(
            engine_id,
            {
                "status": ENGINE_STATUS_STOPPED,
                "desired_state": DESIRED_STATE_STOPPED,
                "finished_at": datetime.datetime.now(datetime.timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%S.%fZ"
                ),
            },
        )
    except Exception as exc:  # noqa: BLE001 — persistence is best-effort
        logger.warning("job_store.update_engine_meta failed for engine %s: %s", engine_id, exc)
    _invalidate_cache("jobs_list_all")
    return True


def _normalize_restored_engine_identity(engine_id: str, engine: dict) -> dict | None:
    """Migrate restored engine metadata into the current live-engine schema."""
    config = engine.get("config")
    if not isinstance(config, dict):
        logger.warning("live_engine_restore_quarantined", extra={"engine_id": engine_id})
        return None

    strategy_id = engine.get("strategy_id")
    strategy_name = engine.get("strategy_name")
    mode = engine.get("mode")
    updates: dict[str, Any] = {}
    config_strategy_id = config.get("strategy_id")
    config_strategy_name = config.get("strategy_name")

    if (
        (not isinstance(config_strategy_id, str) or not config_strategy_id)
        and isinstance(strategy_id, str)
        and strategy_id
        and strategy_id != engine_id
        and not re.fullmatch(r"[0-9a-f]{8}", engine_id)
        and (
            strategy_id == strategy_name
            or (isinstance(config_strategy_name, str) and strategy_id == config_strategy_name)
        )
    ):
        config = {**config, "strategy_id": engine_id}
        updates["strategy_id"] = engine_id
        updates["config"] = config
        strategy_id = engine_id
        config_strategy_id = engine_id

    if not isinstance(strategy_id, str) or not strategy_id:
        if not isinstance(config_strategy_id, str) or not config_strategy_id:
            logger.warning("live_engine_restore_quarantined", extra={"engine_id": engine_id})
            return None
        updates["strategy_id"] = config_strategy_id

    if not isinstance(strategy_name, str) or not strategy_name:
        config_strategy_name = config.get("strategy_name")
        if not isinstance(config_strategy_name, str) or not config_strategy_name:
            logger.warning("live_engine_restore_quarantined", extra={"engine_id": engine_id})
            return None
        updates["strategy_name"] = config_strategy_name

    if not isinstance(mode, str) or not mode:
        config_mode = config.get("mode")
        if not isinstance(config_mode, str) or not config_mode:
            logger.warning("live_engine_restore_quarantined", extra={"engine_id": engine_id})
            return None
        updates["mode"] = config_mode

    if not updates:
        return engine

    normalized = {**engine, **updates}
    try:
        _get_job_store().update_engine_meta(engine_id, updates)
    except Exception as exc:  # noqa: BLE001 - migration persistence is best-effort
        logger.warning("live_engine_restore_migration_persist_failed: %s", exc)
    return normalized


def _normalize_restored_engines() -> None:
    """Normalize or drop restored engine records before endpoint access."""
    registry = engine_registry.platform_mutable_registry(
        reason=PlatformScopeReason.STARTUP_JOB_RESTORE
    )
    for engine_id, engine in list(registry.items()):
        if not isinstance(engine, dict):
            engine_registry.pop_engine_record(engine_id)
            logger.warning("live_engine_restore_quarantined", extra={"engine_id": engine_id})
            continue
        normalized = _normalize_restored_engine_identity(engine_id, engine)
        if normalized is None:
            engine_registry.pop_engine_record(engine_id)
        else:
            engine_registry.put_engine_record(engine_id, normalized)


def _live_engine_identity(engine_id: str, engine: dict) -> LiveEngineIdentity:
    """Return required top-level identity fields for a live engine."""
    strategy_id = engine.get("strategy_id")
    strategy_name = engine.get("strategy_name")
    mode = engine.get("mode")
    if not all(isinstance(v, str) and v for v in (strategy_id, strategy_name, mode)):
        raise RuntimeError(
            "live engine identity is incomplete for "
            f"{engine_id}: strategy_id, strategy_name, and mode are required"
        )
    return LiveEngineIdentity(strategy_id=strategy_id, strategy_name=strategy_name, mode=mode)


async def _cancel_trading_worker_engine_job(engine_id: str) -> bool:
    """Cancel the trading-worker job that owns a running engine id (async wrapper).

    Delegates to ``_cancel_trading_worker_engine_job_sync`` in a worker
    thread so the async REST route and the sync MCP path share one
    request/response/error-handling implementation (this bug's root cause
    was two divergent copies — do not let a third one appear).
    """
    return await asyncio.to_thread(_cancel_trading_worker_engine_job_sync, engine_id)


@app.post("/api/live/strategies/{strategy_id}/start")
async def start_live_strategy(
    strategy_id: str,
    mode: Optional[str] = Query(
        default=None,
        description="Disambiguates between paper/ and live/ configs that share a stem.",
    ),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Start a trading engine for a promoted strategy.

    Resolves the strategy's config via :func:`_resolve_deploy_template`
    (paper/ or live/), then calls :func:`start_engine` in-process with a
    fresh engine/job instance id. The path ``strategy_id`` remains the
    strategy/config identity. Returns 409 when an engine is already running
    for the strategy, 404 when the config is missing.
    """
    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    # Only an already human-approved (lifecycle==LIVE) strategy may launch a
    # real-money live engine. For any other case the default-False gate in
    # _start_live_strategy_for_user rejects a live template with 403; a paper
    # template is unaffected because the gate only applies when mode=="live".
    from rivus.strategy_registry_service import StrategyNotFoundError
    from rivus.strategy_runtime_status import resolve_strategy_worldview, strategy_is_live_approved

    try:
        worldview_id, record = resolve_strategy_worldview(caller_user_id, "", strategy_id)
        live_launch_approved = strategy_is_live_approved(
            caller_user_id, worldview_id, strategy_id, record
        )
    except StrategyNotFoundError:
        live_launch_approved = False
    return _start_live_strategy_for_user(
        strategy_id, mode, caller_user_id, live_launch_approved=live_launch_approved
    )


@app.post("/api/live/strategies/{strategy_id}/stop")
async def stop_live_strategy(
    strategy_id: str,
    mode: Optional[str] = Query(default=None),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Terminate a running engine, scoped to the caller's own tenant.

    Idempotent: returns 200 with detail="not_running" when no engine is found.
    Config files are untouched - only matching in-memory registry entries are
    removed. The path parameter is the strategy/config identity. Requires
    authentication so unauthenticated callers cannot terminate another user's
    engine (mirrors the auth contract on the start endpoint).

    Candidates come from :func:`_engine_ids_needing_stop` given a
    ``StrategyRef(caller_user_id, strategy_id)`` (ADR-157): only the caller's
    OWN engines are ever resolved, before any durable point-read runs, so a
    colliding ``strategy_id`` belonging to another tenant is never in the
    candidate set. Because candidates are pre-scoped this way, there is no
    per-candidate ownership check left to perform — every candidate's
    ``user_id`` already equals ``caller_user_id`` by construction, so a check
    that could never fail is not kept as dead-but-harmless code (ADR-160).

    ``mode`` (query param), when supplied, filters the caller's own
    already-scoped candidates to one of ``_STOP_VALID_MODES`` (every mode the
    start path can actually produce, including ``"research"`` — ADR-160); any
    other non-null value is a 400. ``None`` stops every one of the caller's
    own engines for this ``strategy_id``, unchanged from prior behavior.

    A candidate is excluded by the ``mode`` filter ONLY when its ``mode``
    field is PRESENT and does not match the requested value. A candidate
    whose ``mode`` field is missing entirely is INCLUDED in the stop attempt
    (with a logged warning) rather than silently skipped — an unnecessary
    stop attempt on an already-dead or unrelated engine is an idempotent
    no-op, whereas skipping a genuinely running engine leaks it, which is the
    same bias :func:`_engine_ids_needing_stop_for_strategies` documents for
    its own filtering (ADR-160).

    A per-engine worker-cancel failure is accumulated rather than raised
    immediately, so one transient failure cannot abort the request before a
    genuinely-running sibling engine is stopped; the request still 503s at the
    end if any attempted engine could not be confirmed stopped.
    """
    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    if mode is not None and mode not in _STOP_VALID_MODES:
        raise HTTPException(
            status_code=400,
            detail=f"mode must be one of {_STOP_VALID_MODES}, got {mode!r}",
        )
    ref = StrategyRef(caller_user_id, strategy_id)
    engine_ids = _engine_ids_needing_stop(ref)
    if mode is not None:
        mode_filtered_ids: list[str] = []
        for engine_id in engine_ids:
            engine = engine_registry.get_engine_record(engine_id) or {}
            if "mode" not in engine:
                logger.warning(
                    "stop_candidate_missing_mode",
                    extra={
                        "engine_id": engine_id,
                        "strategy_id": strategy_id,
                        "requested_mode": mode,
                    },
                )
                mode_filtered_ids.append(engine_id)
            elif engine["mode"] == mode:
                mode_filtered_ids.append(engine_id)
        engine_ids = mode_filtered_ids
    if not engine_ids:
        return {"ok": True, "engine_id": strategy_id, "detail": "not_running"}

    stopped_ids: list[str] = []
    failed_ids: list[str] = []
    for engine_id in engine_ids:
        eng = engine_registry.get_engine_record(engine_id)
        if eng is None:
            continue

        proc = eng.get("proc")
        if proc is not None:
            if proc.poll() is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(
                        asyncio.get_event_loop().run_in_executor(None, proc.wait),
                        timeout=5.0,
                    )
                except asyncio.TimeoutError:
                    proc.kill()
        else:
            worker_cancelled = await _cancel_trading_worker_engine_job(engine_id)
            if not worker_cancelled:
                failed_ids.append(engine_id)
                continue

        engine_registry.pop_engine_record(engine_id)
        stopped_ids.append(engine_id)
        _release_resource_job_from_meta(eng)

        # Mark the engine as stopped in the engine-jobs namespace so /api/jobs
        # reflects the user-initiated termination (distinct from a crash that the
        # lazy zombie-flip catches).
        try:
            from rivus.engine_desired_state import DESIRED_STATE_STOPPED, ENGINE_STATUS_STOPPED

            _get_job_store().update_engine_meta(
                engine_id,
                {
                    "status": ENGINE_STATUS_STOPPED,
                    "desired_state": DESIRED_STATE_STOPPED,
                    "finished_at": datetime.datetime.now(datetime.timezone.utc).strftime(
                        "%Y-%m-%dT%H:%M:%S.%fZ"
                    ),
                },
            )
        except Exception as exc:  # noqa: BLE001 — persistence is best-effort
            logger.warning("job_store.update_engine_meta failed for engine %s: %s", engine_id, exc)

    if failed_ids:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "engine_stop_failed",
                "message": (
                    "Failed to stop trading worker engine job; "
                    "engine remains registered as running"
                ),
                "stopped_ids": stopped_ids,
                "failed_ids": failed_ids,
            },
        )

    return {
        "ok": True,
        "engine_id": stopped_ids[0] if len(stopped_ids) == 1 else strategy_id,
        "engine_ids": stopped_ids,
        "detail": "stopped",
    }


@app.get("/api/strategy-approvals")
async def list_strategy_approvals(
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """List the authenticated user's pending live-promotion approvals (code redacted).

    Backs the Rivus UI out-of-band approval surface (ADR-031 §6.4): a live promotion
    that clears every automated gate parks a pending approval here; the logged-in
    user approves it via the reveal endpoint below to obtain the single-use code.
    """
    from rivus.strategy_approval_channels import list_pending_approvals

    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    approvals = await run_blocking(list_pending_approvals, caller_user_id)
    return {"approvals": approvals}


@app.post("/api/strategy-approvals/{approval_id}/approve")
async def approve_strategy_promotion(
    approval_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Reveal a pending approval's single-use code to the authenticated user.

    The code is scoped to the caller's own storage partition and is only revealed to
    the logged-in human session — never to the agent. The user relays it back to
    ``promote_strategy(to="live", approval_code=...)``; single-use consumption is
    still enforced there.
    """
    from rivus.strategy_approval_channels import reveal_pending_approval

    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    revealed = await run_blocking(reveal_pending_approval, caller_user_id, approval_id)
    if revealed is None:
        raise HTTPException(status_code=404, detail=f"No pending approval {approval_id!r}")
    return {
        "approval_id": approval_id,
        "strategy_id": revealed.get("strategy_id"),
        "target_stage": revealed.get("target_stage"),
        "approval_code": revealed.get("code"),
        "expires_at": revealed.get("expires_at"),
    }


@app.get("/api/live/strategies")
async def get_live_strategies(
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """List the caller's strategies that are truly running.

    Only in-memory subprocess engines are considered. The registry names the
    candidates, but it is NOT on its own a liveness answer: it is boot-seeded
    with every historical engine record for a strategy, terminal statuses
    included. So each candidate's *effective* status decides membership, and
    only non-terminal engines are returned — see
    :func:`_engine_lease_view_and_status` for how that status is resolved
    (durable row authoritative when present, orphan-reclassified in-memory view
    otherwise). That makes the "truly running" contract in this docstring
    code-enforced rather than merely asserted (RV-running-engine-count-81c5),
    and closes all three staleness directions: a stale in-memory ``running``
    whose durable row is terminal, a stale in-memory *terminal* whose durable
    row is running, and the orphan-reclassify case (``running`` carrying a
    stale crash ``error``). The emitted ``status`` field is that same effective
    status, so a client can never filter on a value the server did not filter
    on.

    Config files in ``config/paper/`` and ``config/live/`` describe deployable
    strategies but do not, on their own, imply a running engine; surfacing them
    here previously made stopped strategies look "live" to the UI.

    Requires authentication and reports only engines the caller owns. Both were
    missing: the route had no auth dependency (there is no app-level one either)
    and iterated the registry unscoped, so any caller transiting the edge
    received every tenant's running engines — each with its ``config``,
    ``metrics``, and ``lease_worker_id`` (RV-engine-tenant-leak-b25f).

    ADR-134: the STATUS half of :func:`_engine_lease_view_and_status` now comes
    from one shared, batched ``compute_user_engine_projection`` call
    (``LIVENESS_SCOPED``/``DURABLE_WINS``) instead of a per-engine
    ``get_engine_meta`` read — ``DURABLE_WINS``, never ``TERMINAL_DURABLE_WINS``,
    is required here specifically (see :class:`EngineMergePrecedence`) to keep
    closing the RV-engine-status-stale-inmem-ed27 staleness direction. The LEASE
    half (``lease_worker_id``/``lease_expires_at``) keeps its own per-engine
    ``get_engine_meta`` read — those fields are not part of the shared
    ``RuntimeEngineView`` and are out of scope for the projection (lease
    mechanics, not liveness state; ADR-115's CAS reconciler depends on a raw-error
    read path this must not disturb).

    A durable-store outage on the batched prefix scan (``RuntimeStatusStoreError``)
    degrades to the pre-ADR-134 per-engine resolution — logged loudly
    (``logger.error``), once, rather than failing the whole endpoint. This is
    NOT a blanket "trust in-memory" fallback: each engine's own per-engine
    ``get_engine_meta`` lease read is independent of the failed batched scan
    (a partial outage can fail one and not the other) and still wins over the
    in-memory view when it succeeds — see
    :func:`_engine_lease_view_and_status`. A silent blanket fallback here would
    reintroduce RV-engine-status-stale-inmem-ed27 for exactly the engines whose
    own durable read remained available.
    """
    from rivus.strategy_runtime_status import (
        EngineMergePrecedence,
        EngineProjectionDepth,
        RuntimeStatusStoreError,
        compute_user_engine_projection,
        effective_engine_view,
        is_effectively_running_status,
    )

    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")

    try:
        engine_projection = compute_user_engine_projection(
            caller_user_id,
            mode=None,
            depth=EngineProjectionDepth.LIVENESS_SCOPED,
            precedence=EngineMergePrecedence.DURABLE_WINS,
        )
        view_by_engine_id: Optional[dict[str, Any]] = {
            view.engine_id: view for view in engine_projection.effective
        }
    except RuntimeStatusStoreError:
        logger.error(
            "get_live_strategies_durable_store_unavailable",
            extra={"user_id": caller_user_id},
        )
        view_by_engine_id = None

    def _engine_lease_view_and_status(
        engine_id: str, eng: dict[str, Any]
    ) -> tuple[dict[str, Any], Optional[str]]:
        """Owner worker_id + lease expiry (ADR-027 AC5), plus the effective status.

        The effective status is a lookup into ``view_by_engine_id`` (the shared
        ``DURABLE_WINS`` projection computed once above) — a durable row, when one
        exists, is authoritative here in BOTH staleness directions, unlike the
        default ``_merge_effective_views`` precedence, which lets a durable row
        win only when it is TERMINAL. Nothing refreshes the in-memory
        registry entry for a Batch-dispatched engine, so the confirmed
        production shape of in-memory ``interrupted`` against a durable
        ``running`` (RV-engine-status-stale-inmem-ed27) would otherwise drop a
        genuinely running engine from this response; the UI reads only this
        endpoint, so it would badge that engine Stopped, offer Start, and launch
        a SECOND engine alongside the one still trading (the duplicate guard in
        ``_start_live_strategy_for_user`` skips the same stale entry).

        The per-engine ``get_engine_meta`` read here is for the LEASE fields
        only now — status no longer depends on it, except during a durable-store
        outage (``view_by_engine_id is None``), where it degrades to the exact
        two-branch resolution this endpoint used before ADR-134: this
        ``get_engine_meta`` call is itself a per-engine durable read, wholly
        independent of the ``list_engine_jobs_by_status`` prefix scan that
        failed above (a partial outage — e.g. GSI-specific throttling — can
        fail the scan while per-engine ``GetItem`` reads keep succeeding), so
        its result, when non-``None``, is STILL the authoritative status; only
        a ``None`` result (no durable row at all for this id) falls back to the
        in-memory-only resolution. Reusing ``view_by_engine_id is None`` to mean
        "always trust in-memory" here would silently reintroduce
        RV-engine-status-stale-inmem-ed27 for exactly the id whose own durable
        read succeeded.
        """
        durable = _get_job_store().get_engine_meta(engine_id)
        lease_view = {
            "lease_worker_id": None if durable is None else durable.get("lease_worker_id"),
            "lease_expires_at": None if durable is None else durable.get("lease_expires_at"),
        }
        if view_by_engine_id is None:
            # Known, logged durable-store outage (the batched prefix scan
            # failed) — an intentional degrade, not a silently-masked bug. See
            # the RuntimeStatusStoreError handler above. Still prefer this
            # engine's own successfully-fetched durable status over the stale
            # in-memory one when available.
            if durable is None:
                return lease_view, effective_engine_view(engine_id, eng, None).status
            return lease_view, durable.get("status")
        view = view_by_engine_id.get(engine_id)
        if view is not None:
            return lease_view, view.status
        # The projection succeeded but has no entry for an engine_id this loop
        # is visiting — an invariant violation, not a legitimate outage: the
        # projection's in-memory pass uses the identical ownership (and
        # no-mode-filter) predicate _engines_visible_to itself uses, so every
        # engine_id here must already have a view above. Fail loudly rather than
        # silently falling back to the pre-ADR-134 resolution this ADR exists to
        # retire — a silent fallback here would reintroduce
        # RV-engine-status-stale-inmem-ed27 without any signal that it happened.
        raise RuntimeError(
            f"compute_user_engine_projection missing engine_id={engine_id!r} for "
            f"user_id={caller_user_id!r} despite matching _engines_visible_to's "
            "ownership predicate — projection/visibility predicates have diverged"
        )

    result: list[dict] = []
    for engine_id, eng in _engines_visible_to(caller_user_id):
        if not all(
            isinstance(eng.get(key), str) and eng.get(key)
            for key in ("strategy_id", "strategy_name", "mode")
        ):
            normalized = _normalize_restored_engine_identity(engine_id, eng)
            if normalized is None:
                engine_registry.pop_engine_record(engine_id)
                continue
            engine_registry.put_engine_record(engine_id, normalized)
            eng = normalized
        identity = _live_engine_identity(engine_id, eng)
        config = eng.get("config")
        if not isinstance(config, dict):
            raise RuntimeError(f"live engine config must be a dict for {engine_id}")
        lease_view, effective_status = await asyncio.to_thread(
            _engine_lease_view_and_status, engine_id, eng
        )
        if not is_effectively_running_status(effective_status):
            continue
        result.append(
            {
                "engine_id": engine_id,
                "strategy_id": identity.strategy_id,
                "strategy_name": identity.strategy_name,
                "mode": identity.mode,
                # The EFFECTIVE status that decided membership above, not the raw
                # in-memory ``eng["status"]`` — emitting the latter let the UI
                # filter on a different field than the server had filtered on.
                "status": effective_status,
                "started_at": eng.get("created_at"),
                "config": {k: v for k, v in config.items() if k not in _CONFIG_METADATA_KEYS},
                "metrics": config.get("_backtest_metrics"),
                **lease_view,
            }
        )
    return {"strategies": result}


@app.get("/api/live/{engine_id}/logs")
async def get_live_logs(
    engine_id: str,
    tail: int = Query(100, ge=1, le=1000),
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict[str, list[str]]:
    """Get recent logs from one of the caller's running engines.

    Checks TRADING_WORKER_URL first — if set and the worker has the job,
    proxies the plain-text log response and splits it into lines.
    Falls back to the in-memory registry record's ``logs`` list when:
      - TRADING_WORKER_URL is unset or empty
      - the worker returns non-200 (e.g. 404 for an unknown job)

    Returns HTTP 503 when TRADING_WORKER_URL is configured but the worker is
    unreachable (connect error, timeout, or other transport failure) so the UI
    can surface a "logsError" state rather than showing empty output that is
    indistinguishable from a running engine with no log lines yet.

    Ownership is resolved BEFORE the proxy, not after: the worker answers on
    ``engine_id`` alone, so checking only the registry fallback path would
    have left the proxy itself as an unauthenticated read of any tenant's logs
    (RV-engine-tenant-leak-b25f). An id the caller does not own is treated as
    absent, and absent ids are never proxied.
    """
    import httpx as _httpx

    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    eng = _engine_readable_by(engine_id, caller_user_id)
    if eng is None:
        return {"logs": []}

    worker_url = os.environ.get("TRADING_WORKER_URL", "").strip().rstrip("/") or os.environ.get(
        "ENGINE_WORKER_URL", ""
    ).strip().rstrip("/")
    if worker_url:
        try:
            async with _httpx.AsyncClient(timeout=5.0) as _client:
                resp = await _async_internal_service_request(
                    _client.get,
                    f"{worker_url}/jobs/{engine_id}/logs",
                    base_url=worker_url,
                    headers=_internal_worker_headers(),
                    params={"tail": tail},
                )
            if resp.status_code == 200:
                lines = [ln for ln in resp.text.splitlines() if ln]
                return {"logs": lines}
            if resp.status_code != 404:
                logger.warning(
                    "engine_log_proxy_worker_rejected",
                    extra={
                        "engine_id": engine_id,
                        "worker_url": worker_url,
                        "status_code": resp.status_code,
                    },
                )
        except _httpx.HTTPError as exc:
            logger.warning(
                "engine_log_proxy_failed",
                extra={"engine_id": engine_id, "worker_url": worker_url, "error": str(exc)},
            )
            raise HTTPException(
                status_code=503,
                detail="Trading worker unreachable — logs temporarily unavailable",
            )

    logs = eng.get("logs", [])
    return {"logs": logs[-tail:]}


@app.get("/api/live/{engine_id}/trades")
async def get_live_trades(
    engine_id: str,
    limit: int = 100,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Recent trades from one of the caller's running engines, backing the Trades tab.

    Trades come straight from the registry record's ``trades``,
    a list of ``{timestamp, symbol, side, qty, price, pnl}`` dicts the
    engine appends as fills land. ``limit`` truncates to the most
    recent N entries (last N of the list, original order preserved).

    Requires authentication and ownership of ``engine_id``: this served
    per-fill symbol/side/qty/price/P&L for whatever engine the path named, to
    any caller, with no check at all (RV-engine-tenant-leak-b25f).
    """
    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    eng = _engine_readable_by(engine_id, caller_user_id)
    if not eng:
        return {"trades": []}
    trades = eng.get("trades", []) or []
    if limit > 0:
        trades = trades[-limit:]
    return {"trades": trades}


@app.get("/api/live/{engine_id}/pnl")
async def get_engine_live_pnl(
    engine_id: str,
    _caller_session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    _caller_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Per-engine equity curve + daily P&L bars for the caller's own engine.

    Derives the curve from ``equity_history`` (a list of
    ``{ts, equity}`` points the engine appends each bar) and the
    daily-P&L bars from successive equity differences. Snapshot fields
    (``equity``, ``pnl_total``) come from the in-memory portfolio.
    Returns an empty curve / zero P&L when the engine has no history
    yet — the UI renders an empty-state in that case.

    Requires authentication and ownership of ``engine_id``: this served a
    tenant's full equity history and total P&L to any caller who named their
    engine id (RV-engine-tenant-leak-b25f). A non-owned id yields the same
    empty-state response as an unknown one.
    """
    caller_user_id = _resolve_caller_user_id(_caller_session_id, _caller_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    eng = _engine_readable_by(engine_id, caller_user_id)
    if not eng:
        return {"equity_curve": [], "daily_pnl": [], "equity": 0.0, "pnl_total": 0.0}

    history = eng.get("equity_history") or []
    equity_curve: list[dict] = []
    for pt in history:
        ts = pt.get("ts")
        equity = pt.get("equity")
        if ts is None or equity is None:
            continue
        equity_curve.append({"ts": ts, "equity": float(equity)})

    daily_pnl: list[dict] = []
    for prev, cur in zip(equity_curve, equity_curve[1:]):
        daily_pnl.append({"ts": cur["ts"], "pnl": float(cur["equity"] - prev["equity"])})

    portfolio = eng.get("portfolio") or {}
    equity_now = float(portfolio.get("equity", 0))
    initial = float(portfolio.get("initial_capital", equity_now))
    pnl_total = float(equity_now - initial)

    return {
        "equity_curve": equity_curve,
        "daily_pnl": daily_pnl,
        "equity": equity_now,
        "pnl_total": pnl_total,
    }


# ---------------------------------------------------------------------------
# Route modules (Phase 3a) — extracted endpoint groups.
# Imported at the bottom so each router's `import rivus.server as _server`
# resolves against a fully-initialised module (app, models, helpers all
# defined). Mounted BEFORE the static catch-all below so their paths stay
# reachable.
# ---------------------------------------------------------------------------
from starlette.routing import Mount  # noqa: E402

from rivus.mcp.http import create_rivus_mcp_app as _create_rivus_mcp_app  # noqa: E402
from rivus.mcp.http import hosted_tool_catalog as _hosted_tool_catalog  # noqa: E402
from rivus.mcp.http import (
    mcp_mount_root_route as _mcp_mount_root_route,  # noqa: E402
)
from rivus.mcp.http import (
    mcp_protocol_openapi_path as _mcp_protocol_openapi_path,  # noqa: E402
)
from rivus.mcp.http import (
    parent_oauth_route_aliases as _mcp_parent_oauth_route_aliases,  # noqa: E402
)
from rivus.mcp.workflows.routes import router as _mcp_workflows_router  # noqa: E402
from rivus.routes.admin import router as _admin_router  # noqa: E402
from rivus.routes.auth import router as _auth_router  # noqa: E402
from rivus.routes.backtests import router as _backtests_router  # noqa: E402
from rivus.routes.compute_worker import router as _compute_router  # noqa: E402
from rivus.routes.integrations import (  # noqa: E402,F401
    delete_anthropic_credentials,
    delete_robinhood_mcp_token,
    save_anthropic_credentials,
    save_robinhood_mcp_token,
)
from rivus.routes.integrations import router as _integrations_router  # noqa: E402
from rivus.routes.portfolio import router as _portfolio_router  # noqa: E402
from rivus.routes.predictions import router as _predictions_router  # noqa: E402
from rivus.routes.research import router as _research_router  # noqa: E402
from rivus.routes.scheduled_jobs import router as _scheduled_jobs_router  # noqa: E402
from rivus.routes.sessions import router as _sessions_router  # noqa: E402
from rivus.routes.strategies import router as _strategies_router  # noqa: E402
from rivus.routes.tokens import router as _tokens_router  # noqa: E402

app.include_router(_auth_router)
app.include_router(_admin_router)
app.include_router(_sessions_router)
app.include_router(_predictions_router)
app.include_router(_strategies_router)
app.include_router(_backtests_router)
app.include_router(_research_router)
app.include_router(_portfolio_router)
app.include_router(_compute_router)
app.include_router(_integrations_router)
app.include_router(_tokens_router)
app.include_router(_scheduled_jobs_router)
app.include_router(_mcp_workflows_router)
_rivus_mcp_asgi_app = _create_rivus_mcp_app()
app.state.rivus_mcp_asgi_app = _rivus_mcp_asgi_app
for _mcp_oauth_route in _mcp_parent_oauth_route_aliases(_rivus_mcp_asgi_app):
    app.router.routes.append(_mcp_oauth_route)
_rivus_mcp_mount = Mount("/mcp", app=_rivus_mcp_asgi_app, name="rivus-mcp")
app.router.routes.append(_rivus_mcp_mount)
app.router.routes.append(_mcp_mount_root_route(_rivus_mcp_mount))

# The /mcp protocol endpoint is served by the Starlette mount above, which
# FastAPI cannot document (mounted sub-apps are excluded from OpenAPI). Inject
# a documentation entry for the JSON-RPC endpoint and a tag description that
# links the OAuth discovery metadata, while keeping the OAuth/device flows out
# of the schema (they are OAuth/JSON-RPC protocols, not REST operations).
app.openapi_tags = [
    {
        "name": "mcp",
        "description": (
            "MCP protocol and management surface. `POST /mcp/` is the "
            "Streamable HTTP JSON-RPC transport (not REST); discover OAuth "
            "metadata at `/.well-known/oauth-authorization-server` and "
            "`/.well-known/oauth-protected-resource/mcp`. The REST "
            "management APIs are tagged `mcp-workflows`."
        ),
    }
]

# Bind the original bound method before overriding, so the wrapper always
# delegates to the real schema generator (including its route-version cache).
_openapi_with_mcp_protocol_original = app.openapi


def _openapi_with_mcp_protocol() -> dict[str, Any]:
    """Return the app OpenAPI schema with the MCP protocol endpoint documented."""
    schema = _openapi_with_mcp_protocol_original()
    schema.setdefault("paths", {})["/mcp/"] = _mcp_protocol_openapi_path()
    return schema


app.openapi = _openapi_with_mcp_protocol  # type: ignore[method-assign]

from rivus.preflight.routes import (  # noqa: E402,F401
    cancel_run,
    pause_run,
    resume_run,
)
from rivus.preflight.routes import router as _preflight_router  # noqa: E402

app.include_router(_preflight_router)

# Re-export extracted handler functions under their historical
# ``rivus.server.<name>`` paths. Contract tests and the endpoint matrix look
# the handlers up by name on this module; keep that working after the move.
# /mcp/login/complete is served inside the MCP mount; the module-level handler
# in rivus.mcp.http is the registered route, re-exported so endpoint-matrix
# lookups resolve the live handler by name.
from rivus.mcp.http import oauth_login_complete  # noqa: E402,F401
from rivus.mcp.workflows.routes import (  # noqa: E402,F401
    api_create_workflow_run,
    api_record_workflow_event,
)
from rivus.routes.auth import (  # noqa: E402,F401
    # Single definition lives in rivus.routes.auth (its only active user);
    # re-exported so historic rivus.server._READONLY_CREDENTIAL_KEYS lookups resolve.
    _READONLY_CREDENTIAL_KEYS,
    auth_me,
    change_password,
    delete_settings_credentials,
    forgot_password,
    get_onboarding_credentials,
    get_settings_credentials,
    google_login,
    login,
    logout,
    post_settings_credentials,
    register,
    reset_password,
)
from rivus.routes.auth import (
    post_agent_runtime_settings as save_agent_runtime_settings,  # noqa: E402,F401
)
from rivus.routes.backtests import (  # noqa: E402,F401
    get_backtest_diff,
    get_backtest_equity_curve,
    get_backtest_job,
    get_backtest_job_api,
    get_backtest_trades,
    list_backtests,
    list_backtests_api,
    promote_backtest,
    run_backtest_direct,
    run_backtest_direct_api,
    stream_backtest_logs,
)
from rivus.routes.portfolio import (  # noqa: E402,F401
    get_dashboard_snapshot,
    get_portfolio_context,
    get_portfolio_pnl,
)
from rivus.routes.predictions import (  # noqa: E402,F401
    fund_overview,
    get_tennis_paper_bets,
    list_macro_events,
    public_performance,
)
from rivus.routes.research import (  # noqa: E402,F401
    clear_queued_campaigns,
    create_research_config_from_ml_model,
    delete_autoresearch_campaign,
    get_alpha_pool,
    get_alpha_pool_api,
    get_autoresearch_job,
    get_campaign_hypotheses,
    get_research_alphas,
    get_wiki_findings,
    launch_autoresearch,
    launch_ml_campaign,
    list_research,
    list_research_configs,
    promote_research_config,
    queue_research_campaign,
    resume_autoresearch_campaign,
    stop_autoresearch_campaign,
    stream_campaign_progress,
    terminate_ml_campaign,
    update_alpha_status,
)

start_ml_research_campaign = launch_ml_campaign
terminate_ml_research_campaign = terminate_ml_campaign
from rivus.routes.scheduled_jobs import (  # noqa: E402,F401
    create_scheduled_job,
    delete_scheduled_job,
    get_scheduled_job_runs,
    list_scheduled_jobs,
    patch_scheduled_job,
    run_scheduled_job_now,
)
from rivus.routes.sessions import (  # noqa: E402,F401
    create_session,
    delete_session,
    get_session,
    list_sessions,
)
from rivus.routes.strategies import (  # noqa: E402,F401
    get_strategy_versions,
    list_alphas,
    list_strategies,
    rename_strategy,
    set_strategy_mode,
)

_OKX_HEALTH_CHECK_INTERVAL_SECS: int = 86400  # 24 hours


async def _okx_credential_health_check_loop() -> None:
    """Background loop: verify OKX credentials daily for all running OKX engines.

    Wired into ``_lifespan`` via ``asyncio.create_task`` when ``RIVUS_DYNAMO_TABLE``
    is configured. Runs ``_run_okx_health_check`` from ``rivus.scheduler`` in a
    thread once per day. Never raises — errors are logged and the loop continues.
    """
    while True:
        await asyncio.sleep(_OKX_HEALTH_CHECK_INTERVAL_SECS)
        try:
            from rivus.scheduler import _run_okx_health_check  # noqa: PLC0415

            result = await asyncio.to_thread(_run_okx_health_check)
            logger.info("okx_credential_health_check_completed", extra={"result": result})
        except asyncio.CancelledError:
            raise
        except Exception as _exc:  # noqa: BLE001 — never crash the background loop
            logger.warning("okx_credential_health_check_error", extra={"error": str(_exc)})


# UI serving moved to Cloudflare Pages (rivus.global/app/*).
# ---------------------------------------------------------------------------
# This server now only serves API (/api/*) and WebSocket (/ws/*) routes.
# In production the React bundle is served by Cloudflare Pages; locally
# developers run `cd rivus/ui && npm run dev`. FastAPI no longer mounts the
# built UI under "/".
