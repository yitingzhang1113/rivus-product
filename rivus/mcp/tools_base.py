"""Shared infrastructure for the rivus.mcp tool-family modules (Phase 3b).

This module owns the cross-cutting concerns that every tool family relies on:
- Module-level singletons (``_backtest_jobs``, ``_executor``, ``_PYTHON``,
  ``_REPO_ROOT``). The engine registry is NOT one of them — it lives behind
  ``rivus.engine_registry``'s scoped accessors (ADR-161).
- The persistent backtest job store and its ``_PersistingDict`` wrapper.
- The ``_log_tool`` decorator + JSON OK/error envelopes.
- The internal-API HTTP wrappers (``_mcp_http_get``/``_post``/``_put``/
  ``_delete``) and ``_internal_api_auth_headers``.
- Strategy-id / params validation helpers.

The thin public ``rivus.mcp.tools`` module re-exports everything callers
need from here and from the four family modules. No tool logic lives here —
this is plumbing only.
"""

import asyncio
import functools
import inspect
import json
import logging
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Final, Mapping, Optional, TypeVar

import httpx

from rivus.internal_service_client import (
    fetch_gcp_id_token,
    internal_service_headers,
    internal_service_request,
)
from rivus.mcp.contracts import ErrorCode, error_envelope
from rivus.session_context import current_session_auth_token, current_session_user_id
from rivus.session_context import current_session_id as _current_session_id
from rivus.strategy_registry_service import resolve_class_for_session, resolve_for_session
from rivus.ws_metrics import record_mcp_call

logger = logging.getLogger("rivus.mcp.tools")

# Maximum size in bytes for user-submitted alpha code. Keeps storage bounded
# and prevents runaway uploads. 8 KB is enough for any reasonable signal body.
_MAX_ALPHA_CODE_BYTES = 8000
# alpha_id must be safe for filesystem use — alphanumeric + hyphens only.
_ALPHA_ID_RE = re.compile(r"^[a-zA-Z0-9\-]{1,64}$")
_INTERNAL_RESEARCH_USER_PREFIXES = ("research_", "research-")

# Module-level singletons
_executor = ThreadPoolExecutor(max_workers=4)
_REPO_ROOT = str(Path(__file__).resolve().parent.parent.parent)
_PYTHON_CANDIDATE = os.path.join(_REPO_ROOT, "venv_real", "bin", "python")
_PYTHON = _PYTHON_CANDIDATE if os.path.isfile(_PYTHON_CANDIDATE) else sys.executable
MAX_CONCURRENT_BACKTESTS = 10
# Jobs in queued/running state older than this are treated as zombies and excluded
# from the active count so historical autoresearch runs don't block new backtests.
_STALE_JOB_SECONDS = 7200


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


def _session_id() -> str:
    """Return the session id bound to the current agent tool-call context."""
    return _current_session_id()


def _session_user_id() -> str:
    """Return the caller's user_id for stamping on in-memory job records.

    In the Claude SDK runtime, the in-process action bridge binds this through a
    context variable for the duration of each action call. Returns an empty
    string when no action context is present. Callers that need ownership must
    fail or pass through authenticated API headers; Rivus does not synthesize an
    anonymous owner.
    """
    return current_session_user_id()


def _campaign_metadata(campaign_id: str) -> dict:
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if not isinstance(campaign_id, str) or not campaign_id.strip():
        raise ValueError("campaign_id is required for campaign-owned code submission")
    from rivus.mcp.tools_research import _research_job_store

    meta = _research_job_store().get_autoresearch_meta(campaign_id.strip())
    # typed-product-ignore: storage boundary validates schemaless campaign metadata.
    if not isinstance(meta, dict):
        raise ValueError(f"Campaign {campaign_id!r} was not found")
    return meta


def _campaign_owner_user_id(campaign_id: str, meta: Optional[dict] = None) -> str:
    meta = meta if meta is not None else _campaign_metadata(campaign_id)
    owner = str(meta.get("user_id") or "").strip()
    if not owner:
        raise ValueError(f"Campaign {campaign_id!r} has no owning user_id")
    return owner


def _research_relay_campaign_key(session_user_id: str) -> str | None:
    """Return the campaign key embedded in an internal research session user id.

    Campaign relay sessions are minted as ``research_{campaign_id}`` with ``-``
    normalized to ``_`` (see ``rivus.agent.campaign`` / ``dag_alpha``). A
    non-research session returns ``None``.
    """
    for prefix in _INTERNAL_RESEARCH_USER_PREFIXES:
        if session_user_id.startswith(prefix):
            key = session_user_id[len(prefix) :]
            return key or None
    return None


def _campaign_id_from_relay_key(relay_key: str) -> str:
    """Reverse the relay's ``-``→``_`` normalization back into a campaign id.

    Unambiguous only because no campaign-id generator in the tree emits ``_``:
    ``rivus.server._make_research_campaign_id`` slugs with
    ``re.sub(r"[^a-z0-9]+", "-", ...)``, and the ``rivus/routes/research.py``
    generators emit ``uuid4`` hex/hyphen ids. That constraint is VERIFIED rather
    than assumed — every caller passes the decoded id to ``_campaign_metadata``,
    which raises when the store holds no such campaign, so a future generator
    that emits ``_`` fails loudly instead of reading an empty partition.
    """
    return relay_key.replace("_", "-")


def effective_owner_user_id(
    session_user_id: str,
    campaign_id: Optional[str] = None,
) -> str:
    """Translate a session identity into the user id that owns partitioned state.

    The single chokepoint for relay-identity translation. A campaign relay session
    (``research_<campaign_id>``) is a TRANSPORT selector, not an ownership
    principal: it selects ``RIVUS_INTERNAL_SERVICE_TOKEN`` over a per-user JWT and
    owns no DynamoDB partition of its own. Any user-partitioned store read or
    write reached from a relay-bound session must resolve its owner here first,
    or it silently opens an empty partition.

    An empty ``session_user_id`` passes through unchanged — callers branch on the
    falsy value and emit their own "requires an authenticated session" error; this
    helper never synthesizes an owner. A real user with no ``campaign_id`` is a
    literal pass-through, so chat-driven callers are unaffected.

    Deliberately does NOT enforce ``LIFECYCLE_OWNER_LOCAL_AGENT``; that check
    belongs to ``submit_user_code`` alone (see
    ``rivus.mcp.tools_code._require_local_agent_lifecycle``) and imposing it here
    would newly reject chat-driven dispatch against cloud-lifecycle campaigns.

    Raises:
        PermissionError: cross-tenant access, or a relay scoped to a different
            campaign than the explicit ``campaign_id``.
        ValueError: the campaign is unknown or carries no owning ``user_id``.
    """
    if not session_user_id:
        return session_user_id

    relay_key = _research_relay_campaign_key(session_user_id)
    if relay_key is None:
        if not campaign_id:
            return session_user_id
        owner_user_id = _campaign_owner_user_id(campaign_id)
        if session_user_id != owner_user_id:
            raise PermissionError("campaign_id belongs to a different Rivus user")
        return owner_user_id

    relay_campaign_id = _campaign_id_from_relay_key(relay_key)
    if campaign_id and campaign_id.replace("-", "_") != relay_key:
        raise PermissionError(
            f"campaign_id {campaign_id!r} is not the campaign this internal research "
            f"session is bound to ({relay_campaign_id!r})"
        )
    return _campaign_owner_user_id(relay_campaign_id)


def _session_auth_headers() -> Dict[str, str]:
    """Return ``X-Rivus-Token`` headers for the originating session user.

    Endpoints that require an authenticated caller (e.g. ``/api/ml/train``)
    no longer trust loopback IP — they resolve identity exclusively from the
    ``X-Rivus-Token`` JWT or the ``X-Session-Id`` HMAC. The agent backends
    bind the originating ``user_id`` through session context. This helper mints
    a short-lived JWT for that user so the call carries the real caller
    identity rather than relying on any IP-based substitution.

    The JWT is signed with the same ``RIVUS_SERVER_SECRET`` the server uses,
    so the server validates it without a round-trip.

    Returns an empty dict when no real session user is present. The caller
    forwards no auth header in that case, and the server correctly rejects the
    request with 401; there is no anonymous/loopback fallback identity.
    """
    bound_auth_token = current_session_auth_token()
    if bound_auth_token:
        from rivus.auth import RIVUS_USER_TOKEN_HEADER

        return {RIVUS_USER_TOKEN_HEADER: bound_auth_token}

    user_id = _session_user_id()
    if not user_id:
        return {}
    # The synthetic research prefixes represent internal service sessions
    # (agent worker research loop, ADR-021). Use the shared service token only
    # for those explicit relay identities.
    _is_internal = user_id.startswith(_INTERNAL_RESEARCH_USER_PREFIXES)
    if _is_internal:
        service_token = os.environ.get("RIVUS_INTERNAL_SERVICE_TOKEN", "")
        if service_token:
            from rivus.auth import RIVUS_USER_TOKEN_HEADER

            return {RIVUS_USER_TOKEN_HEADER: f"internal:{service_token}"}
        return {}
    # Late import: rivus.auth pulls in the server secret machinery and we keep
    # this module importable in minimal MCP-only environments.
    from rivus.auth import RIVUS_USER_TOKEN_HEADER, create_user_token

    token = create_user_token(user_id, username=user_id)
    return {RIVUS_USER_TOKEN_HEADER: token}


# ---------------------------------------------------------------------------
# Internal-API HTTP helpers (canonical copy — ADR-112 Phase 1 prerequisite)
#
# Every rivus.mcp tool family that calls the internal Rivus API goes through
# these four wrappers plus ``_internal_api_auth_headers``. They live here so
# there is exactly one definition; family modules import them rather than
# re-declaring their own.
# ---------------------------------------------------------------------------


def _gcp_id_token_for_url(audience: str) -> Optional[str]:
    return fetch_gcp_id_token(audience)


def _internal_api_auth_headers(base: str) -> Dict[str, str]:
    """Return Rivus app auth plus cloud auth headers for internal API calls."""
    return internal_service_headers(
        base,
        app_headers=_session_auth_headers(),
        gcp_id_token_factory=_gcp_id_token_for_url,
    )


def _mcp_http_get(url: str, **kwargs: Any) -> httpx.Response:
    """MCP internal API GET wrapper.

    Keep MCP tool HTTP calls behind one helper so auth/header/timeout behavior
    can evolve centrally. The helper intentionally delegates to ``httpx.get``
    so existing tests can continue patching the transport boundary.
    """
    return internal_service_request(
        httpx.get,
        url,
        gcp_id_token_factory=_gcp_id_token_for_url,
        **kwargs,
    )


def _mcp_http_post(url: str, **kwargs: Any) -> httpx.Response:
    """MCP internal API POST wrapper."""
    return internal_service_request(
        httpx.post,
        url,
        gcp_id_token_factory=_gcp_id_token_for_url,
        **kwargs,
    )


def _mcp_http_put(url: str, **kwargs: Any) -> httpx.Response:
    """MCP internal API PUT wrapper."""
    return internal_service_request(
        httpx.put,
        url,
        gcp_id_token_factory=_gcp_id_token_for_url,
        **kwargs,
    )


def _mcp_http_delete(url: str, **kwargs: Any) -> httpx.Response:
    """MCP internal API DELETE wrapper."""
    return internal_service_request(
        httpx.delete,
        url,
        gcp_id_token_factory=_gcp_id_token_for_url,
        **kwargs,
    )


# In-memory store for backtest jobs. Paper engines are NOT kept here — the
# engine registry is private to ``rivus.engine_registry``, reachable only
# through its caller-scoped accessors (ADR-161). Campaign state is no longer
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


# ---------------------------------------------------------------------------
# Backtest job persistence (AGT-012)
# ---------------------------------------------------------------------------


_backtest_job_store: Optional[Any] = None


def _get_backtest_job_store() -> Any:
    """Return the module-level RivusJobStore singleton for backtest jobs.

    Lazy-imported so this module stays importable in environments that do
    not have ``rivus.job_store`` (e.g. ad-hoc MCP launches).

    Backtest job state lives exclusively in DynamoDB (ADR-017): the store is
    wired through :func:`rivus.job_store.build_job_store` (delegating to
    :meth:`RivusJobStore.from_env`) so ADR-022 per-user partitioning is
    preserved AND a missing-region misconfiguration surfaces as an actionable
    ``RuntimeError`` instead of an opaque ``NoRegionError`` (matching
    ``rivus.mcp.tools._get_backtest_job_store``). There is no filesystem
    fallback — ``RIVUS_DYNAMO_TABLE`` must be configured (``load_config``
    enforces this).

    NOTE (RV-jobstore-noregion-sweep-e7a1): this ``tools_base`` backtest-store
    cluster (``_get_backtest_job_store`` / ``_persist_backtest_job`` /
    ``_PersistingDict`` / ``_backtest_jobs``) has **no live production caller**.
    Its only writer is ``rivus.mcp.tools_research.run_backtest_subprocess``,
    which is invoked exclusively from tests — the live agent path
    (``rivus.agent.dag_strategy`` → ``tools_research.run_backtest``) POSTs to
    ``/api/backtests`` and drives the SEPARATE ``rivus.mcp.tools`` copy, never
    this one. The cluster is retained-but-converged (routed through
    ``build_job_store``) rather than deleted here because ``tools_research``
    still imports ``_backtest_jobs`` / ``_persist_backtest_job`` at module load;
    removing it requires reworking those imports, tracked as the consolidation
    follow-up RV-backtest-jobstore-dedup-cluster-c3b2.
    """
    global _backtest_job_store
    if _backtest_job_store is None:
        from rivus.config import load_config
        from rivus.job_store import build_job_store

        settings = load_config()
        _backtest_job_store = build_job_store(
            table=settings.rivus_dynamo_table,
            s3_bucket=settings.rivus_s3_bucket,
            region=settings.aws_region,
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

    This dict holds only *active* (running/queued) jobs created in the current
    process. Historical and completed jobs are served on demand by the server's
    lazy read path (``_lookup_backtest_job`` / ``_collect_backtest_jobs``); the
    server no longer hydrates this dict from disk at startup, so every write
    here persists unconditionally.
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


_backtest_jobs: _PersistingDict = _PersistingDict()


def snapshot_backtest_jobs() -> Dict[str, Any]:
    """Fresh shallow copy of this module's ``_backtest_jobs``.

    Contract identical to ``rivus.mcp.tools.snapshot_backtest_jobs``: the
    module keeps its own ``_PersistingDict`` instance (retained for the
    ``tools_research`` import surface), so iterating readers here must use the
    same snapshot discipline.
    """
    return dict(_backtest_jobs)


def _trunc(s: str, n: int = 120) -> str:
    """Truncate ``s`` to ``n`` chars with an ellipsis suffix when longer."""
    return s[:n] + ("…" if len(s) > n else "")


_REDACTED_TOOL_LOG_VALUE = "<redacted>"
_REDACTED_JSON_TOOL_LOG_VALUE = "<redacted-json>"
_SENSITIVE_TOOL_LOG_KEY_FRAGMENTS = frozenset(
    {
        "api_key",
        # Single-use out-of-band live-promotion approval codes (ADR-031 §6.4).
        # The server must never surface the code to the agent OR its own logs;
        # a logged code is a live replay window until it is consumed/expired.
        "approval_code",
        "credential",
        "password",
        "secret",
        "token",
    }
)
_SOURCE_TOOL_LOG_KEYS = frozenset(
    {
        "alpha_family_code",
        "family_code",
        "source_code",
    }
)
_JSON_TOOL_LOG_KEYS = frozenset()


def _is_sensitive_tool_log_key(key: str | None) -> bool:
    if key is None:
        return False
    normalized = key.lower()
    return any(fragment in normalized for fragment in _SENSITIVE_TOOL_LOG_KEY_FRAGMENTS)


def _is_source_tool_log_key(key: str | None) -> bool:
    if key is None:
        return False
    normalized = key.lower()
    return normalized in _SOURCE_TOOL_LOG_KEYS or normalized.endswith("_source_code")


def _redact_tool_log_value(key: str | None, value: Any) -> Any:
    """Return a log-safe value for MCP tool entry logs."""
    if _is_sensitive_tool_log_key(key) or _is_source_tool_log_key(key):
        return _REDACTED_TOOL_LOG_VALUE
    if key is not None and key.lower() in _JSON_TOOL_LOG_KEYS and isinstance(value, str):
        try:
            return json.dumps(
                _redact_tool_log_value(None, json.loads(value)),
                separators=(",", ":"),
                sort_keys=True,
            )
        except json.JSONDecodeError:
            return _REDACTED_JSON_TOOL_LOG_VALUE
    if isinstance(value, dict):
        return {
            item_key: _redact_tool_log_value(str(item_key), item_value)
            for item_key, item_value in value.items()
        }
    if isinstance(value, list):
        return [_redact_tool_log_value(None, item) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_tool_log_value(None, item) for item in value)
    return value


def _format_tool_log_args(args: tuple[Any, ...], kwargs: dict[str, Any]) -> str:
    """Format MCP tool args without leaking source bodies or credentials."""
    all_args = [str(_redact_tool_log_value(None, arg)) for arg in args]
    all_args.extend(f"{key}={_redact_tool_log_value(key, value)}" for key, value in kwargs.items())
    return _trunc(", ".join(all_args))


def _format_tool_log_call(
    fn: Callable[..., Any],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> str:
    """Format MCP tool args after binding positionals to parameter names."""
    try:
        bound = inspect.signature(fn).bind_partial(*args, **kwargs)
    except TypeError:
        return _format_tool_log_args(args, kwargs)
    return _format_tool_log_args((), dict(bound.arguments))


F = TypeVar("F", bound=Callable[..., str])


def _status_from_result(result: Any) -> str:
    """Extract a log/metric status label from a tool's JSON result string.

    Boundary adapter over a tool's wire output. Every MCP tool now returns the
    ADR-031 envelope (Spec 008), so this recognizes exactly that one shape and
    maps ``ok`` to the ``"ok"``/``"error"`` labels shared by logging and
    Prometheus metrics.
    Falls back to ``"?"`` when the result is not a JSON object or carries
    neither key, so the wrapper never masks the underlying tool behaviour.
    """
    try:
        parsed = json.loads(result)
        # ``.keys()`` exists only on a JSON object; a scalar/list raises
        # AttributeError and is treated as unlabelable.
        keys = parsed.keys()
    except (json.JSONDecodeError, TypeError, AttributeError):
        return "?"
    if "ok" in keys:
        return "ok" if parsed["ok"] else "error"
    return "?"


def _log_tool(fn: F) -> F:
    """Decorator that emits DEBUG entry/exit logs for public MCP tool functions.

    - Entry: function name + a short, truncated summary of args/kwargs.
    - Exit: ``status`` parsed from the ADR-031 ``{"ok": ...}`` envelope +
      elapsed milliseconds. Falls back to ``status="?"`` so the wrapper never
      masks the underlying tool behaviour. The exit log is emitted via
      ``try/finally`` so it always fires, even when ``fn`` raises.

    Supports both sync and async handler functions. Async handlers are detected
    via ``asyncio.iscoroutinefunction`` and wrapped in an async wrapper.
    """

    if asyncio.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def async_wrapper(*args: Any, **kwargs: Any) -> str:
            args_str = _format_tool_log_call(fn, args, kwargs)
            logger.debug("mcp.%s enter: %s", fn.__name__, args_str)
            t0 = time.monotonic()
            status = "raised"
            try:
                result = await fn(*args, **kwargs)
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
                record_mcp_call(fn.__name__, status, elapsed_s)

        return async_wrapper  # type: ignore[return-value]

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> str:
        args_str = _format_tool_log_call(fn, args, kwargs)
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


def _error_response(code: ErrorCode, message: str) -> str:
    """Build the ADR-031 error envelope for a tool error path (Spec 008).

    Thin convenience wrapper over ``contracts.error_envelope`` used by the
    migrated tool modules so every error response carries the canonical
    ``code`` / ``message`` / ``retryable`` / ``blockers`` fields. Transport and
    API-layer failures pass ``retryable=True``; validation failures default to
    non-retryable.
    """
    return error_envelope(code, message, retryable=code in _RETRYABLE_ERROR_CODES)


_RETRYABLE_ERROR_CODES: Final[frozenset[ErrorCode]] = frozenset(
    {
        ErrorCode.API_UNAVAILABLE,
        ErrorCode.WORKER_UNAVAILABLE,
    }
)


def explicit_backtest_window_error(
    worldview_id: Optional[str],
    user_id: Optional[str],
    start_date: str,
    end_date: str,
) -> Optional[str]:
    """ADR-099 Rule 2(a) for an explicit-date backtest, shared by both twins.

    ``rivus/mcp/tools.py`` and ``rivus/mcp/tools_research.py`` both expose a
    ``run_backtest``; routing them through this one helper — which calls the
    single ``validate_requested_research_window`` — keeps the containment rule
    from being re-derived per tool. Returns a ready-to-return ADR-031 error
    envelope string when the requested window is not authorized, ``None`` when
    it is.

    Checked here so an agent gets the actionable message without a round trip;
    ``/api/backtests`` re-checks it through the same validator, so a caller that
    bypasses this proxy is not unguarded. A ``worldview_id`` that is supplied but
    does not resolve is REJECTED here rather than passed through: returning
    ``None`` for it read as "window authorized" and silently bypassed ADR-099
    containment.
    """
    if not worldview_id or not user_id:
        return None
    from rivus.research_period import resolve_research_period
    from rivus.research_period_request import (
        RequestedResearchWindow,
        ResearchLaunch,
        ResearchPhase,
        validate_requested_research_window,
    )
    from rivus.worldviews import load_worldview_detail

    detail = load_worldview_detail(worldview_id, user_id=user_id)
    if not isinstance(detail, dict):
        return _error_response(
            ErrorCode.INVALID_SPEC,
            f"worldview_id={worldview_id!r} did not resolve for the resolved owner of this "
            "session, so its research window could not be checked. Verify the worldview id "
            "and that it is owned by the calling user."
        )
    try:
        validate_requested_research_window(
            resolve_research_period(detail),
            RequestedResearchWindow(
                launch=ResearchLaunch.BACKTEST,
                phase=ResearchPhase.UNNAMED,
                start=start_date,
                end=end_date,
                required=True,
                end_is_exclusive=True,
            ),
        )
    except ValueError as exc:
        return _error_response(ErrorCode.INVALID_SPEC, str(exc))
    return None


def unwrap_backtest_dispatch_response(
    data: Mapping[str, Any],
) -> tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Validate a ``POST /api/backtests`` dispatch response body, shared by both twins.

    ``rivus/mcp/tools.py`` and ``rivus/mcp/tools_research.py`` both dispatch a
    backtest via an internal HTTP call to this same endpoint. The route
    returns a flat body (``{job_id, message, ...}``) on a 2xx response and
    raises an ``HTTPException`` (non-2xx) on failure -- ADR-031's ``{ok,
    schema_version, data|error}`` tool envelope is the MCP tool surface's
    contract, not this raw HTTP route's (``docs/mcp/mcp-first-redesign.md``,
    Non-goals: "Replacing the internal REST API between services"). Both
    callers already branch on ``resp.status_code >= 400`` before reaching
    this function, so it only validates shape on an already-successful
    response -- it does not interpret disposition.

    This function previously unwrapped an ADR-031 envelope the route used to
    (incorrectly) return; that shape was reverted to a flat body once the
    same envelope leak was found breaking the Strategy Tuning UI
    (RV-strategy-tuning-job-id-envelope-348a). Every internal caller of this
    ROUTE (both MCP twins here) must read the flat shape, not the envelope.

    Do NOT reuse this function for any other producer's output, even one
    that also carries a ``job_id`` -- e.g. ``rivus/mcp/tools.py``'s
    ``_create_stateful_backtest_batch``/``_create_independent_backtest_batch``
    return a genuinely nested ``ok_envelope(...)`` directly (never touched
    by this route's flatten, since they are not this HTTP route), and
    routing that shape through this function silently drops ``job_id`` the
    same way this whole bug did. That exact mistake broke the backtest
    dispatch-dedup marker for every batch dispatch when this function was
    first simplified; read a different producer's envelope directly instead
    of sharing this one.

    Returns ``(payload, None)`` when ``job_id`` is present, where
    ``payload`` is the response body itself and any batching fields
    (``batch_status``, ``progress``) live at the top level. Returns
    ``(None, message)`` when the body isn't even a JSON object. Returns
    ``(None, None)`` when it is an object but missing ``job_id`` -- the
    caller supplies its own generic message/code for that case, since the
    two twins have historically chosen different ``ErrorCode`` values for it.
    """
    if not isinstance(data, Mapping):
        return None, "Backtest API returned a non-object response"
    job_id = data.get("job_id")
    if isinstance(job_id, str) and job_id:
        return dict(data), None
    return None, None


def validate_config_overrides_dict(overrides: Any) -> Optional[str]:
    """Validate a parsed ``config_overrides`` payload.

    Shared by every ``run_backtest`` entry point (``rivus/mcp/tools.py`` and
    ``rivus/mcp/tools_research.py``) so the accepted-key schema has a single
    enforcement point, not one per caller. Returns an ADR-031 error envelope
    string on failure, ``None`` when ``overrides`` is a valid dict.
    """
    from rivus.mcp.contracts import (
        BATCH_PARENT_OWNED_FIELDS,
        RUNTIME_IDENTITY_FIELDS,
        VALID_CONFIG_OVERRIDE_KEYS,
    )

    if not isinstance(overrides, dict):
        return _error_response(
            ErrorCode.INVALID_SPEC,
            "config_overrides must be a JSON object, e.g. "
            '\'{"instruments": ["BTC"]}\'. '
            f"Got a JSON {type(overrides).__name__}."
        )

    runtime_identity_keys = sorted(k for k in overrides if k in RUNTIME_IDENTITY_FIELDS)
    if runtime_identity_keys:
        return _error_response(
            ErrorCode.INVALID_SPEC,
            f"config_overrides contains server-managed identity field(s) "
            f"{runtime_identity_keys} — these cannot be set via config_overrides. "
            "Strategy implementation identity is resolved from your worldview "
            "catalog, not the caller."
        )

    batch_parent_keys = sorted(k for k in overrides if k in BATCH_PARENT_OWNED_FIELDS)
    if batch_parent_keys:
        return _error_response(
            ErrorCode.INVALID_SPEC,
            f"config_overrides contains stateful-batch child field(s) "
            f"{batch_parent_keys} — these cannot be set via config_overrides. "
            "Checkpoint identity, paths, and window bounds are injected by the "
            "batch coordinator; use days_per_job / batch_semantics "
            "instead."
        )

    unrecognized_keys = sorted(k for k in overrides if k not in VALID_CONFIG_OVERRIDE_KEYS)
    if unrecognized_keys:
        return _error_response(
            ErrorCode.INVALID_SPEC,
            f"config_overrides contains unrecognized key(s) {unrecognized_keys}. "
            "Call get_guide('backtest-config') for the full accepted-key schema."
        )

    # Key-set validation above says nothing about the VALUES. Validate the two
    # structured fields whose wrong shape is silently accepted here and only
    # fails ~2 minutes later inside the spawned Batch worker.
    from rivus.mcp.backtest_override_shapes import validate_backtest_override_shapes

    shape_error = validate_backtest_override_shapes(overrides)
    if shape_error:
        return _error_response(ErrorCode.INVALID_SPEC, shape_error)

    return None


def _validate_strategy_id(strategy_id: str, worldview_id: Optional[str] = None) -> Optional[str]:
    """Validate that ``strategy_id`` resolves in the session's strategy catalog.

    When ``worldview_id`` is supplied the strategy is resolved against that
    worldview; when it is ``None`` (the default) resolution falls back to the
    user's active worldview — preserving the historical behaviour for callers
    that do not carry a worldview.
    """
    if not strategy_id:
        return _error_response(ErrorCode.INVALID_SPEC, "strategy_id is required")
    user_id = effective_owner_user_id(_session_user_id())
    if not user_id:
        return _error_response(
            ErrorCode.AUTH_REQUIRED,
            "Strategy catalog requires an authenticated user session",
        )
    if resolve_for_session(user_id, strategy_id, worldview_id=worldview_id) is None:
        return _error_response(
            ErrorCode.NOT_FOUND, f"Strategy '{strategy_id}' not found in worldview catalog"
        )
    return None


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
    # ``get_tunable_parameters`` is a per-strategy convention, declared by
    # neither engine contract (``StrategyBase`` nor the pipeline ``Strategy``),
    # so this block is deliberately dynamic on the resolved class.
    cls: Any = resolve_class_for_session(
        effective_owner_user_id(_session_user_id()), strategy_id, worldview_id=worldview_id
    )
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
        return _error_response(ErrorCode.INVALID_SPEC, f"Parameter validation failed: {joined}")
    return None


def _resolve_worldview_name_to_id(worldview_id: Optional[str]) -> Optional[str]:
    """Resolve a human-readable worldview name to its stored ID.

    Reads ``rivus/worldviews.json`` and looks up the ``name`` field.  Returns
    the resolved ``id`` when a match is found, or the original *worldview_id*
    unchanged when:

    - *worldview_id* is ``None``
    - The worldviews.json file is absent (non-standard deployment)
    - No entry with a matching ``name`` is found (unknown name → pass through)
    - The matched entry has no ``id`` field

    Logs a structured warning for the last two cases so the behaviour is
    observable without being fatal.
    """
    if not worldview_id:
        return worldview_id
    _wv_file = Path(__file__).parent.parent / "worldviews.json"
    if not _wv_file.exists():
        return worldview_id
    try:
        _wvs = json.loads(_wv_file.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning(
            "worldview_name_resolution_read_error",
            extra={"error": str(exc)},
        )
        return worldview_id
    if not isinstance(_wvs, list):
        return worldview_id
    _match = next((w for w in _wvs if w.get("name") == worldview_id), None)
    if _match:
        _resolved_id = _match.get("id")
        if _resolved_id:
            return _resolved_id
        logger.warning(
            "worldview_name_resolution_missing_id",
            extra={"worldview_name": worldview_id},
        )
    else:
        logger.warning(
            "worldview_name_not_found",
            extra={"worldview_name": worldview_id},
        )
    return worldview_id
