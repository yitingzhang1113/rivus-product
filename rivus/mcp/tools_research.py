"""Research and backtest MCP tools (Phase 3b family module).

Owns everything that queues / monitors a backtest job, kicks off a research
campaign, or starts an autoresearch run. Backtest worker state lives in
``rivus.mcp.tools_base._backtest_jobs`` so the persistence machinery stays
shared across modules.

Tools:
- :func:`run_backtest`, :func:`run_backtest_subprocess`, :func:`stream_job_logs`
- :func:`get_backtest_job`, :func:`get_backtest_artifacts`,
  :func:`get_artifact_ticket`, :func:`get_artifact_chunk`
- :func:`start_research_campaign`, :func:`get_research_results`
- :func:`start_autoresearch`, :func:`submit_alpha`, :func:`submit_formula_alpha`
"""

import base64
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import PurePath
from typing import Any, Dict, Final, Optional
from urllib.parse import quote

import httpx

from rivus.agent.campaign_contracts import (
    AlphaProposalContract,
    CampaignContractError,
    LoopProposalsContract,
    ProposalKind,
)
from rivus.agent.formula_alpha_codegen import addressable_field_names
from rivus.agent.formula_proposal_dedup import find_duplicate_formula_hash
from rivus.agent.navigation_cards import enrich_navigate_payload
from rivus.autoresearch_constants import DEFAULT_MAX_LOOPS
from rivus.backtest_batching import (
    BacktestBatchConfig,
    backtest_batch_parent_window_count,
    require_implemented_batch_execution,
)
from rivus.campaign_driver_session import (
    CAMPAIGN_WRITE_REJECTION_FIELD,
    DRIVER_SESSION_EPOCH_FIELD,
    CampaignWriteRejection,
    relay_session_epoch,
)
from rivus.dispatch_rejection import (
    REJECTION_CLASS_KEY,
    DispatchRejectionClass,
    parse_dispatch_rejection,
)
from rivus.internal_service_client import (
    fetch_gcp_id_token,
    internal_api_request,
    internal_service_headers,
    internal_service_request,
    internal_worker_headers,
)
from rivus.mcp.artifact_tickets import MAX_ARTIFACT_CHUNK_BYTES
from rivus.mcp.backtest_worker_core import (
    BacktestJobRecord,
    build_backtest_job_record,
    read_last_strategy_backtest_result,
    run_backtest_worker,
)
from rivus.mcp.contracts import SCHEMA_VERSION, ErrorCode, NextAction, error_envelope, ok_envelope
from rivus.mcp.tools_base import (
    MAX_CONCURRENT_BACKTESTS,
    _backtest_jobs,
    _error_response,
    _is_recent_job,
    _log_tool,
    _parse_date,
    _persist_backtest_job,
    _resolve_worldview_name_to_id,
    _session_auth_headers,
    _session_id,
    _session_user_id,
    _validate_strategy_id,
    effective_owner_user_id,
    explicit_backtest_window_error,
    unwrap_backtest_dispatch_response,
    validate_config_overrides_dict,
)
from rivus.worker.runtime_observability import redact_and_cap_log_tail

logger = logging.getLogger("rivus.mcp.tools")

_CAMPAIGN_INTERNAL_HTTP_TIMEOUT_S = float(
    os.environ.get("RIVUS_CAMPAIGN_INTERNAL_HTTP_TIMEOUT_S", "90.0")
)
_COMPUTE_DISPATCH_HTTP_TIMEOUT_S = float(
    os.environ.get("RIVUS_COMPUTE_DISPATCH_HTTP_TIMEOUT_S", "45.0")
)
AUTORESEARCH_LAUNCH_TIMEOUT_SECONDS = 180.0

# ``_executor`` and ``get_internal_api_url`` are referenced via the
# ``rivus.mcp.tools`` shim at call time (see ``_shim()`` below) so existing
# tests that do ``patch("rivus.mcp.tools._executor", ...)`` and
# ``patch("rivus.mcp.tools.get_internal_api_url", ...)`` take effect on the
# call sites here without test churn.


def _shim():
    """Late-bound reference to the ``rivus.mcp.tools`` re-export shim.

    Function-scoped to avoid the circular import that would occur at module
    load time (``tools.py`` imports from this module). By the time any tool
    function is actually called, ``tools.py`` has finished loading.
    """
    from rivus.mcp import tools as _tools

    return _tools


def _internal_worker_headers() -> Dict[str, str]:
    return internal_worker_headers()


def _gcp_id_token_for_url(audience: str) -> Optional[str]:
    return fetch_gcp_id_token(audience)


def _internal_api_auth_headers() -> Dict[str, str]:
    """Return app and cloud auth headers for internal Rivus API calls."""
    base = _shim().get_internal_api_url()
    return internal_service_headers(
        base or "",
        app_headers=_session_auth_headers(),
        gcp_id_token_factory=_gcp_id_token_for_url,
    )


def _mcp_http_get(url: str, **kwargs: Any) -> httpx.Response:
    return internal_service_request(
        httpx.get,
        url,
        gcp_id_token_factory=_gcp_id_token_for_url,
        **kwargs,
    )


def _mcp_api_get(base_url: str, route_path: str, **kwargs: Any) -> httpx.Response:
    return internal_api_request(
        httpx.get,
        base_url,
        route_path,
        gcp_id_token_factory=_gcp_id_token_for_url,
        **kwargs,
    )


def _mcp_http_post(url: str, **kwargs: Any) -> httpx.Response:
    return internal_service_request(
        httpx.post,
        url,
        gcp_id_token_factory=_gcp_id_token_for_url,
        **kwargs,
    )


def _campaign_detail_auth_headers() -> Dict[str, str]:
    """Return the best available auth header for campaign detail reads."""
    return _internal_api_auth_headers()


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


def _dispatch_requires_generated_source(
    alpha_family: str,
    alpha_source_ref: Optional[str],
) -> bool:
    if alpha_source_ref:
        return False
    if alpha_family.startswith("flow_framework.v3.features.families.") and ":" in alpha_family:
        return False
    if alpha_family.endswith("_cs"):
        return False
    return True


@dataclass(frozen=True)
class AutoresearchRequest:
    description: Optional[str]
    alpha_family: Optional[str]
    max_loops: int
    target_accepted_count: int
    is_start: Optional[str]
    is_end: Optional[str]
    oos_start: Optional[str]
    oos_end: Optional[str]
    worldview_id: str
    launch_mode: Optional[str] = None
    template_id: Optional[str] = None
    launch_spec: Optional[dict[str, Any]] = None
    runner: Optional[str] = None

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "description": self.description,
            "alpha_family": self.alpha_family,
            "max_loops": self.max_loops,
            "target_accepted_count": self.target_accepted_count,
            "is_start": self.is_start,
            "is_end": self.is_end,
            "oos_start": self.oos_start,
            "oos_end": self.oos_end,
            "worldview_id": self.worldview_id,
        }
        if self.launch_spec is not None:
            payload["launch_spec"] = self.launch_spec
        if self.runner is not None:
            payload["runner"] = self.runner
        return payload


@dataclass(frozen=True)
class EvalDispatchRequest:
    alpha_family: str
    universe: list[str]
    prediction_universes: list[dict[str, Any]]
    is_start: str
    is_end: str
    campaign_id: str
    loop_num: int
    worldview_id: Optional[str]
    session_dir: Optional[str]
    oos_start: Optional[str]
    oos_end: Optional[str]
    alpha_source_ref: Optional[str]
    bar_frequency: str
    required_fields: list[str]
    admission_phase: bool = False
    alpha_criteria: Optional[dict[str, Any]] = None
    alpha_metric_source_refs: tuple[str, ...] = ()
    signal_transform: Optional[str] = None
    skip_is_eval: bool = False
    reused_is_metrics: Optional[dict[str, Any]] = None

    def to_payload(self) -> dict[str, Any]:
        payload = {
            "alpha_family": self.alpha_family,
            "universe": list(self.universe),
            "prediction_universes": [dict(f) for f in self.prediction_universes],
            "is_start": self.is_start,
            "is_end": self.is_end,
            "campaign_id": self.campaign_id,
            "loop_num": self.loop_num,
            "worldview_id": self.worldview_id,
            "session_dir": self.session_dir,
            "oos_start": self.oos_start,
            "oos_end": self.oos_end,
            "alpha_source_ref": self.alpha_source_ref,
            "admission_phase": self.admission_phase,
            "bar_frequency": self.bar_frequency,
            "alpha_metric_source_refs": list(self.alpha_metric_source_refs),
            "required_fields": list(self.required_fields),
        }
        if self.alpha_criteria is not None:
            payload["alpha_criteria"] = self.alpha_criteria
        if self.signal_transform:
            payload["signal_transform"] = self.signal_transform
        if self.skip_is_eval:
            payload["skip_is_eval"] = True
        if self.reused_is_metrics:
            payload["reused_is_metrics"] = dict(self.reused_is_metrics)
        return payload


def _record_compute_dispatch_event(
    *,
    campaign_id: str,
    job_id: str,
    alpha_family: str,
    loop_num: int,
    is_start: str,
    is_end: str,
    oos_start: Optional[str],
    oos_end: Optional[str],
) -> None:
    try:
        from rivus.config import load_config
        from rivus.job_store import build_job_store

        cfg = load_config()
        store = build_job_store(
            table=cfg.rivus_dynamo_table,
            s3_bucket=cfg.rivus_s3_bucket,
            region=cfg.aws_region,
        )
        store.get_autoresearch_meta(campaign_id)
        events = store.get_autoresearch_events(campaign_id, since_seq=0)
        if any(
            isinstance(event, dict)
            and event.get("event") == "compute_dispatched"
            and str(event.get("job_id") or "") == job_id
            for event in events
        ):
            return
        store.append_autoresearch_event(
            campaign_id,
            {
                "event": "compute_dispatched",
                "job_id": job_id,
                "alpha_family": alpha_family,
                "loop": loop_num,
                "is_start": is_start,
                "is_end": is_end,
                "oos_start": oos_start,
                "oos_end": oos_end,
            },
        )
    # typed-product-ignore: dispatch succeeded; event append is a non-critical durable read model.
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "mcp_compute_dispatch_event_append_failed",
            extra={"campaign_id": campaign_id, "job_id": job_id, "error": str(exc)},
        )


# ---------------------------------------------------------------------------
# Backtest worker (runs in thread pool)
# ---------------------------------------------------------------------------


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
        repo_root=_shim()._REPO_ROOT,
        python_executable=_shim()._PYTHON,
        popen=_shim().subprocess.Popen,  # noqa: SLF001
        tempdir_factory=_shim().tempfile.mkdtemp,  # noqa: SLF001
        env_builder=_build_backtest_env,
    )


def _build_backtest_env(
    job: BacktestJobRecord,
    owner_user_id: str,
    env: dict[str, str],
) -> dict[str, str]:
    """Build environment extensions for a backtest subprocess.

    Keep this callback focused to preserve a separate research entrypoint while
    still sharing the generic process runner.
    """
    # Defense-in-depth: backtest workers are deterministic and must not hold
    # service tokens (they never make authenticated API calls).
    env.pop("RIVUS_INTERNAL_SERVICE_TOKEN", None)

    # If the job's user has a provisioned worktree, forward the worktree root so
    # subprocesses resolve user code from <RIVUS_WORKTREE_ROOT>/<user_id>/.
    from rivus.user_worktree import (
        RIVUS_WORKTREE_ROOT_ENV,
        get_user_worktree_root,
        user_worktree_exists,
    )

    if user_worktree_exists(owner_user_id):
        env[RIVUS_WORKTREE_ROOT_ENV] = str(get_user_worktree_root())
    return env


def _build_backtest_config(job: BacktestJobRecord, owner_user_id: str) -> dict[str, Any]:
    ov = job.config_overrides
    from rivus.mcp.backtest_worker_core import (
        DEFAULT_FEES_BPS,
        apply_worldview_backtest_params,
        launcher_engine_overrides,
        require_backtest_engine_fields,
    )

    # Derive frequency from config_overrides -> variant param_overrides ->
    # resolved worldview bar_frequency. Fails loudly instead of silently
    # defaulting to "1h" (RV-backtest-freq-f45d).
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

    config = {
        "mode": "backtest",
        "strategy_name": job.strategy_id,
        "instruments": ov.get("instruments", []),
        "bar_frequencies": bar_frequencies,
        "primary_frequency": primary_frequency,
        "initial_capital": job.initial_capital,
        "backtest_start": job.start_date,
        "backtest_end": job.end_date,
        # Owning user for result persistence (ADR-025). The CLI subprocess
        # reads this from config.user_id since this inline path sets no
        # job-scoped backtest_results_subdir.
        "user_id": owner_user_id,
    }
    for k, v in ov.items():
        if k not in config:
            config[k] = v
    # Derive the required ``exchange`` from the instrument prefixes rather than
    # silently defaulting to OKX (see rivus.worker.runner._backtest_config and
    # flow_framework.v3.data.backtest_exchange). A caller override (merged above)
    # always wins. Derivation runs only for a concrete universe; a genuinely
    # missing exchange (e.g. a pure prediction-market universe) is caught loudly
    # by V3Config.validate, never defaulted.
    if "exchange" not in config and config.get("instruments"):
        from flow_framework.v3.data.backtest_exchange import derive_backtest_exchange

        config["exchange"] = derive_backtest_exchange(config["instruments"])
    # Assemble the required backtest engine params EXPLICITLY (the silent
    # BACKTEST_CONFIG_DEFAULTS setdefault loop and the inline ["1h"]/5/1000/4
    # defaults have been removed). Precedence per field: caller value (merged
    # above) > worldview record > named engine constant. require_* fails loud on
    # any omission.
    # FEES: caller value (merged above) > worldview fee_taker_bps > venue-neutral
    # default. ``apply_worldview_backtest_params`` fills ONLY the fee — frequency
    # is owned by ``resolve_backtest_frequency`` above (single frequency path).
    worldview_id = ov.get("worldview_id")
    _wv_detail = None
    if worldview_id:
        from rivus.worldviews import load_worldview_detail

        _wv_detail = load_worldview_detail(worldview_id, user_id=owner_user_id)
    apply_worldview_backtest_params(config, _wv_detail)
    config.setdefault("fees_bps", DEFAULT_FEES_BPS)
    for k, v in launcher_engine_overrides().items():
        config.setdefault(k, v)
    require_backtest_engine_fields(config)
    return config


# ---------------------------------------------------------------------------
# Tool: run_backtest
# ---------------------------------------------------------------------------


def _backtest_nav_payload(job_id: str) -> dict:
    """Build the standard navigation payload for a queued backtest job."""
    instructions = f"Job {job_id} queued. Open Strategies to track progress."
    enriched = enrich_navigate_payload(
        {
            "component": "backtest_runner",
            "label": "View Backtest",
            "instructions": instructions,
        }
    )
    return {
        "job_id": job_id,
        "message": "backtest_queued",
        "component": "backtest_runner",
        "label": enriched.get("label", "View Backtest"),
        "instructions": instructions,
        "path": enriched.get("path", "/strategies"),
    }


def run_backtest_subprocess(
    strategy_id: str,
    start_date: str,
    end_date: str,
    initial_capital: float,
    overrides: dict,
) -> str:
    """Create a backtest job and run it directly as a subprocess.

    Called by the FastAPI route handlers in ``rivus.server`` which run in the
    same process as the server and therefore must bypass the API delegation
    check in ``run_backtest``. MCP tool callers should use ``run_backtest``
    instead so jobs are registered with the server and visible in the UI.

    ``overrides`` is the already-parsed config dict (instruments must be
    present as ``overrides["instruments"]``).
    """
    instruments = overrides.get("instruments") or []

    job_id = str(uuid.uuid4())[:8]

    job = build_backtest_job_record(
        job_id=job_id,
        strategy_id=strategy_id,
        start_date=start_date,
        end_date=end_date,
        initial_capital=initial_capital,
        overrides=overrides,
        user_id=_session_user_id(),
        strategy_name=strategy_id,
        universe=instruments,
        extra_fields={
            "source": "chat",
        },
    )
    _backtest_jobs[job_id] = job.to_dict()

    now = datetime.now(timezone.utc)
    active = sum(
        1
        for j in _backtest_jobs.values()
        if j.get("status") in ("queued", "running") and _is_recent_job(j, now)
    )
    if active > MAX_CONCURRENT_BACKTESTS:
        del _backtest_jobs[job_id]
        return _error_response(
            ErrorCode.QUOTA_EXCEEDED, f"Too many concurrent backtests ({active}). Try again later."
        )

    _shim()._executor.submit(_run_backtest_worker, job_id)
    return ok_envelope(_backtest_nav_payload(job_id))


@_log_tool
def run_backtest(
    strategy_id: str,
    start_date: str,
    end_date: str,
    initial_capital: Decimal,
    config_overrides: str = "{}",
    days_per_job: Optional[int] = None,
    batch_semantics: str = "stateful",
    period: Optional[str] = None,
) -> str:
    """Queue a backtest and return a job ID.

    Pass ``period='is'`` or ``period='oos'`` to use the worldview's
    ``is_period``/``oos_period`` (inclusive end mapped to exclusive API end).
    When ``period`` is set, ``start_date``/``end_date`` must be empty and
    ``config_overrides.worldview_id`` is required.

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
    try:
        batching = BacktestBatchConfig.from_public_args(
            days_per_job=days_per_job,
            batch_semantics=batch_semantics,
        )
        require_implemented_batch_execution(batching)
    except (ValueError, NotImplementedError) as exc:
        return _error_response(ErrorCode.INVALID_REQUEST, str(exc))

    try:
        overrides = json.loads(config_overrides)
    except (json.JSONDecodeError, TypeError):
        return _error_response(ErrorCode.INVALID_REQUEST, "Invalid JSON in config_overrides")

    validation_error = validate_config_overrides_dict(overrides)
    if validation_error:
        return validation_error

    # The strategy may be registered under a non-active worldview passed in
    # ``config_overrides``; thread it into resolution so validation checks that
    # worldview instead of defaulting to the user's active one. ``None`` keeps
    # the historical active-worldview fallback when no worldview_id is given.
    validation_worldview_id: Optional[str] = None
    if isinstance(overrides, dict):
        raw_worldview_id = overrides.get("worldview_id")
        if isinstance(raw_worldview_id, str) and raw_worldview_id.strip():
            validation_worldview_id = raw_worldview_id.strip()

    err = _validate_strategy_id(strategy_id, worldview_id=validation_worldview_id)
    if err:
        return err

    # A campaign relay session (``research_<campaign_id>``) owns no user partition;
    # resolve the real owner once, through the shared chokepoint, before any
    # user-partitioned worldview read below. A chat session passes through unchanged.
    resolved_owner = effective_owner_user_id(_session_user_id())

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
        from rivus.backtest_period import resolve_worldview_backtest_period
        from rivus.worldviews import load_worldview_detail

        owner = resolved_owner
        if not owner:
            return _error_response(
                ErrorCode.AUTH_REQUIRED, "period=is|oos requires an authenticated session user"
            )
        wv_detail = load_worldview_detail(validation_worldview_id, user_id=owner)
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
            validation_worldview_id, resolved_owner, start_date, end_date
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

    instruments = overrides.get("instruments") or []
    prediction_universes = overrides.get("prediction_universes") or []
    if not instruments and not prediction_universes:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "instruments required — pass via config_overrides as a JSON list, "
            'e.g. config_overrides=\'{"instruments": ["okx_perp:BTC-USDT-SWAP"]}\'. '
            "Format: okx_perp:<COIN>-USDT-SWAP (BTC/ETH/SOL/etc). "
            "or prediction_universes filter must be set",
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
    base = _shim().get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            "RIVUS_INTERNAL_API_URL is required to run backtests. "
            "Set it to your staging/server API base URL.",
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
    try:
        resp = _mcp_http_post(
            f"{base}/api/backtests",
            json=body,
            headers=_session_auth_headers(),
            # Must stay strictly above rivus.server._WORKER_DISPATCH_TIMEOUT_SECONDS
            # (plus margin) for the same reason as rivus.mcp.tools.run_backtest's
            # identical call site -- see that constant's definition for the full
            # rationale and tests/rivus/test_worker_dispatch.py for the regression
            # guard on the ordering invariant. Late-bound via _shim() to avoid the
            # circular import documented on that helper.
            timeout=_shim()._RUN_BACKTEST_API_DISPATCH_TIMEOUT_SECONDS,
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
            return _error_response(ErrorCode.API_UNAVAILABLE, real_reason)
        return _error_response(ErrorCode.API_UNAVAILABLE, "Backtest API response missing job_id")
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


# ADR-031 NAME COLLISION (Phase 2): the unified campaign verb
# ``start_research_campaign(kind, worldview_id, launch_spec, campaign_id?,
# confirmed?)`` reclaims this exact name (design §4.2). This legacy signature has
# no live hosted callers; Phase 2 replaces or renames it. Do not add new callers
# of this legacy form.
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
        "max_contracts": 10}]``).

    At least one of ``universe`` / ``prediction_universes`` must be non-empty.
    When ``prediction_universes`` is set, ``universe`` may be empty — the
    runner resolves the rolling filter into concrete instruments at backtest
    start time (see ``V3Runner._resolve_prediction_universes``).
    """
    # Resolve a human-readable worldview name to its stored id up front so the
    # strategy (``family``) is validated against the worldview the campaign will
    # actually target, rather than defaulting to the user's active worldview.
    # ``None`` preserves the historical active-worldview fallback when the
    # caller passes no worldview_id.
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
            "prediction_universes must be a JSON array of filter dicts "
            "(each element must be an object, not a string or number)",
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
    if len(universe_list) == 0 and len(prediction_universes_list) == 0 and worldview_id.strip():
        base_wv = _shim().get_internal_api_url()
        if not base_wv:
            return _error_response(
                ErrorCode.API_UNAVAILABLE,
                "worldview_id given but the internal API is unavailable to resolve "
                "its universe -- pass universe explicitly instead",
            )
        contract, wv_err = _shim()._resolve_worldview_data_contract(
            base_wv,
            worldview_id.strip(),
        )
        if contract is None:
            return _error_response(ErrorCode.API_UNAVAILABLE, wv_err)
        universe_list = contract["instruments"]
        prediction_universes_list = contract["prediction_universes"]
        if not reference_instruments_list:
            reference_instruments_list = contract["reference_instruments"]

    if len(universe_list) == 0 and len(prediction_universes_list) == 0:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "universe must be a non-empty JSON array of instrument IDs "
            "(or set worldview_id, or pass a non-empty prediction_universes "
            "filter for rolling worldviews)",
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

    caller_uid = _session_user_id()
    if not caller_uid:
        return _error_response(ErrorCode.AUTH_REQUIRED, "Authenticated session user is required")

    resolved_wv_id = worldview_id.strip() if worldview_id.strip() else None
    if not resolved_wv_id:
        from rivus.server import _user_worldview_ids

        wv_ids = _user_worldview_ids(caller_uid)
        if wv_ids:
            resolved_wv_id = wv_ids[0]
    if not resolved_wv_id:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "No worldview registered for user -- pass worldview_id explicitly",
        )

    # Data-contract preflight: reject the campaign at launch with the FULL set of
    # blocking data-contract violations (missing listing dates, bar-cache slug
    # collisions, unresolvable engine fields) rather than letting them detonate one
    # loud error at a time deep in the eval loop. bar_root is omitted here (bars are
    # prewarmed downstream), so the coverage check is skipped. Reject only on
    # ERROR-severity findings — WARNING-severity ones (e.g. a missing fee the
    # launcher defaults) are advisory and must not block a re-validation launch, so
    # the gate stays no stricter than the launcher. Reuses the same resolvers the
    # per-dispatch loud errors already use.
    from rivus.worldviews import load_worldview_record

    gate_worldview = load_worldview_record(caller_uid, resolved_wv_id)
    if gate_worldview is not None:
        from rivus.worldview_contract import validate_worldview_contract

        report = validate_worldview_contract(gate_worldview)
        if report.has_errors:
            return _error_response(ErrorCode.INVALID_SPEC, report.render(errors_only=True))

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
def get_research_results(campaign_id: str) -> str:
    """Return per-hypothesis verdicts for a campaign or backtest job."""
    # Look up the campaign in the on-disk registry via the store. Lazy
    # import to avoid the circular dependency with rivus.server (which
    # imports this module at load time). Scope to the calling user so a
    # campaign created under one user_id is visible to the same user's
    # follow-up tool calls.
    from rivus.server import _load_research_campaigns_file

    caller_uid = _session_user_id()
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

    batch_parent = _shim()._get_backtest_job_store().load_backtest_batch(campaign_id, caller_uid)
    if batch_parent is not None:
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

    # Check backtest jobs
    if campaign_id in _backtest_jobs:
        job = _backtest_jobs[campaign_id]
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
def get_backtest_job(job_id: str, log_tail: int = 40) -> str:
    """Return status and summary for one durable backtest job.

    Uses the same ownership-scoped lookup as the REST backtest detail API
    (memory → job store → result index). Agents should poll this instead of
    AWS Batch / S3. When ``status`` is ``completed``, call
    ``get_backtest_artifacts`` for trades / round_trips / timeline.

    For a batch/windowed parent (e.g. a walk-forward split into independent
    per-window jobs), the response also includes ``child_ids`` (each
    independently readable via ``get_backtest_job`` / ``get_backtest_artifacts``)
    and ``windows`` (each child's ``{index, start, end}`` date range). Loop
    over ``child_ids`` to pull per-window trades/timeline instead of guessing
    the internal child id format or reaching for raw AWS access. Non-batch
    jobs omit both keys.

    ``batch_id`` (ADR-094) is included when the job was submitted with a
    caller-supplied grouping identity (see ``run_backtest``). ``logical_
    backtest_job_id``, ``active_attempt_job_id``, and ``backtest_attempts``
    expose the platform's internal AWS-Batch-OOM retry relationship as
    read-only fields; all three are omitted for a job that has never been
    OOM-retried. All four keys follow the same omitted-not-``null``
    conditional-presence convention as ``child_ids``/``windows``.

    ADR-154: an independent (parallel-window) batch parent's ``job_status``
    is one of three outcomes — ``completed`` (every window succeeded),
    ``completed_with_gaps`` (a nonempty proper subset of windows failed/
    cancelled/interrupted; ``result`` aggregates only the surviving windows),
    or ``failed`` (every window failed/cancelled/interrupted; ``result`` is
    absent). Every independent-batch aggregate ``result`` unconditionally
    carries a ``coverage`` block — ``{windows_declared, windows_aggregated,
    windows_excluded, complete}`` — so ``result`` alone (without reading
    ``job_status``) always reveals whether it spans the full requested period
    or only a subset. ``excluded_windows`` (a list of ``{index, start, end,
    child_id, status, error}`` entries, one per excluded window) is present
    whenever coverage is not 100% — both ``completed_with_gaps`` and a
    ``failed`` parent that covers more than zero windows — and omitted
    entirely on a full-success ``completed`` parent, following the same
    omitted-not-``null`` conditional-presence convention as ``child_ids``/
    ``windows``. ``excluded_windows`` itself is bounded at
    ``MAX_BACKTEST_BATCH_EXCLUDED_WINDOW_ENTRIES`` entries regardless of how
    many windows actually failed — ``result["coverage"]["windows_excluded"]``
    (when present) always carries the TRUE total excluded count, but the
    itemized list may cover only the first
    ``MAX_BACKTEST_BATCH_EXCLUDED_WINDOW_ENTRIES`` of them. When truncated,
    ``excluded_windows_truncated`` is present and ``true`` (same
    conditional-presence convention — omitted, never ``false``, otherwise).
    """
    caller_uid = _session_user_id().strip()
    if not caller_uid:
        return _error_response(ErrorCode.AUTH_REQUIRED, "Authenticated session user is required")
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if not isinstance(job_id, str) or not job_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "job_id is required")
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if not isinstance(log_tail, int) or log_tail < 0 or log_tail > 500:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "log_tail must be an integer between 0 and 500"
        )

    from rivus.backtest_artifact_adapter import resolve_backtest_result_key
    from rivus.server import _build_backtest_entry

    job = _load_owned_backtest_read_target(job_id.strip(), caller_uid)
    if job is None:
        return _error_response(ErrorCode.NOT_FOUND, f"Backtest job '{job_id}' not found")

    entry = _build_backtest_entry(job)
    # typed-product-ignore: backtest entry logs are schemaless job-store lists.
    logs_raw = entry.get("logs")
    # typed-product-ignore: backtest entry logs are schemaless job-store lists.
    logs: list[Any] = logs_raw if isinstance(logs_raw, list) else []
    result_key = resolve_backtest_result_key(job)
    payload: dict[str, Any] = {
        "job_id": entry.get("job_id") or job_id.strip(),
        "strategy_id": entry.get("strategy_id"),
        "job_status": entry.get("status"),
        "start_date": entry.get("start_date"),
        "end_date": entry.get("end_date"),
        "created_at": entry.get("created_at"),
        "source": entry.get("source"),
        "config": entry.get("config"),
        "result": entry.get("result"),
        "result_key": result_key,
        "error": entry.get("error"),
        "deployed": entry.get("deployed"),
        "deployment_id": entry.get("deployment_id"),
        "logs": logs[-log_tail:] if log_tail else [],
        "log_count": len(logs),
    }
    if isinstance(entry.get("child_ids"), list):
        payload["child_ids"] = entry["child_ids"]
    if isinstance(entry.get("windows"), list):
        payload["windows"] = entry["windows"]
    if isinstance(entry.get("excluded_windows"), list):
        payload["excluded_windows"] = entry["excluded_windows"]
    if entry.get("excluded_windows_truncated") is True:
        payload["excluded_windows_truncated"] = True
    if isinstance(entry.get("batch_id"), str) and entry["batch_id"]:
        payload["batch_id"] = entry["batch_id"]
    if isinstance(entry.get("logical_backtest_job_id"), str) and entry["logical_backtest_job_id"]:
        payload["logical_backtest_job_id"] = entry["logical_backtest_job_id"]
    if isinstance(entry.get("active_attempt_job_id"), str) and entry["active_attempt_job_id"]:
        payload["active_attempt_job_id"] = entry["active_attempt_job_id"]
    if isinstance(entry.get("backtest_attempts"), list):
        payload["backtest_attempts"] = entry["backtest_attempts"]
    if isinstance(entry.get("runtime_observability"), dict):
        payload["runtime_observability"] = entry["runtime_observability"]
    return ok_envelope(payload)


@_log_tool
def get_backtest_logs(job_id: str, offset: int = 0, tail: int = 200) -> str:
    """Poll incremental log lines for one backtest job since ``offset``.

    Returns ``{log, next_offset, done}``. ``done`` reflects the durable job
    record's terminal status (independent of whether the compute worker's
    Batch record still exists); ``log``/``next_offset`` are a best-effort
    read of the live worker log stream and degrade to an unchanged offset
    with empty log text if the worker is unreachable or its Batch record has
    aged out of AWS retention. Call again with ``offset=next_offset`` from
    the previous response; stop once ``done`` is true.
    """
    caller_uid = _session_user_id().strip()
    if not caller_uid:
        return _error_response(ErrorCode.AUTH_REQUIRED, "Authenticated session user is required")
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if not isinstance(job_id, str) or not job_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "job_id is required")
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        return _error_response(ErrorCode.INVALID_REQUEST, "offset must be a non-negative integer")
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if not isinstance(tail, int) or isinstance(tail, bool) or tail < 1 or tail > 1000:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "tail must be an integer between 1 and 1000"
        )

    job = _load_owned_backtest_read_target(job_id.strip(), caller_uid)
    if job is None:
        return _error_response(ErrorCode.NOT_FOUND, f"Backtest job '{job_id}' not found")

    from fastapi import HTTPException

    from rivus.server import _get_compute_worker_url

    done = job.get("status") in _shim()._WORKER_TERMINAL  # noqa: SLF001

    log_text = ""
    next_offset = offset
    try:
        worker_url = _get_compute_worker_url()
        resp = _mcp_http_get(
            f"{worker_url}/jobs/{job_id.strip()}/logs",
            headers=_internal_worker_headers(),
            params={"offset": offset, "tail": tail},
            timeout=5.0,
        )
        if resp.status_code == 200:
            log_text = resp.text
            worker_offset = int(resp.headers.get("X-Log-Offset", offset))
            # BatchRegistry.read_logs resets to ("", 0) once the Batch job
            # record has aged out of AWS retention -- never regress the
            # cursor the caller already advanced past.
            next_offset = max(worker_offset, offset)
    except HTTPException:
        pass  # COMPUTE_WORKER_URL unset -- degrade to durable status only.
    except httpx.HTTPError:
        pass  # Worker unreachable -- degrade to durable status only.

    return ok_envelope(
        {
            "log": redact_and_cap_log_tail(log_text),
            "next_offset": next_offset,
            "done": done,
        }
    )


@_log_tool
def cancel_backtest(job_id: str) -> str:
    """Cancel a queued or running backtest job (single job or batch parent).

    Prevents a queued job from ever dispatching. For a running job, terminates
    the underlying AWS Batch container and marks the durable job ``cancelled``
    (not ``failed``); for an independent-batch parent, cancels every
    non-terminal child. Safe to call on an already-completed/failed/cancelled
    job: returns the job's actual terminal status and takes no action.
    """
    caller_uid = _session_user_id().strip()
    if not caller_uid:
        return _error_response(ErrorCode.AUTH_REQUIRED, "Authenticated session user is required")
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if not isinstance(job_id, str) or not job_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "job_id is required")
    jid = job_id.strip()

    job = _load_owned_backtest_read_target(jid, caller_uid)
    if job is None:
        return _error_response(ErrorCode.NOT_FOUND, f"Backtest job '{jid}' not found")

    current_status = job.get("status")
    if current_status in _shim()._WORKER_TERMINAL:  # noqa: SLF001
        return ok_envelope(
            {
                "job_id": jid,
                "job_status": current_status,
                "cancelled": False,
            }
        )

    from rivus.server import _cancel_job

    try:
        new_status = _cancel_job(jid, caller_uid)
    except PermissionError:
        return _error_response(
            ErrorCode.OWNERSHIP_MISMATCH, "Caller does not own this backtest job"
        )
    if new_status is None:
        return _error_response(ErrorCode.NOT_FOUND, f"Backtest job '{jid}' not found")
    return ok_envelope({"job_id": jid, "job_status": new_status, "cancelled": True})


def _load_owned_backtest_read_target(job_id: str, caller_uid: str) -> dict[str, Any] | None:
    """Resolve one caller-owned backtest detail target.

    Mirrors the REST read contract for backtest detail/artifact reads:
    durable batch parents are addressable directly by their parent ``job_id``,
    and standalone jobs still resolve through the normal lazy lookup. Without
    this, ``list_backtests`` can surface a batch parent the MCP detail/artifact
    tools can never read back.
    """
    from rivus.server import _lookup_backtest_job, _ownership_check_read

    batch_parent = _shim()._get_backtest_job_store().load_backtest_batch(job_id, caller_uid)
    if batch_parent is not None:
        shaped = dict(batch_parent)
        shaped["config_overrides"] = (batch_parent.get("normalized_config") or {}).get(
            "overrides", {}
        )
        return shaped

    job = _lookup_backtest_job(job_id, caller_uid)
    if job is None or not _ownership_check_read(caller_uid, job.get("user_id")):
        return None
    return job


def _parse_filter_datetime(value: object, *, label: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be an ISO8601 timestamp")
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(f"{label} must be an ISO8601 timestamp") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    else:
        parsed = parsed.astimezone(timezone.utc)
    return parsed


@_log_tool
def list_backtests(
    strategy_id: str | None = None,
    source: str | None = None,
    batch_id: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> str:
    """List the caller's backtest jobs by ID with minimal metadata.

    Filters by strategy_id, source, batch_id, and created_at timestamp bounds.
    Returns only ``job_id``, ``status``, ``created_at``, ``strategy_id``,
    ``source``, and ``batch_id`` for each backtest (no config/result data). Use
    ``get_backtest_job`` to fetch full details for a specific backtest.

    ``batch_id`` (ADR-094) retrieves every job tagged with the same caller-
    supplied ``run_backtest(batch_id=...)`` grouping identity — caller-trust
    -boundary data the platform does not validate the meaning of, so a
    malformed or unused value simply returns zero rows.

    Filters compose. ``source='strategy_tuning'`` also includes untagged
    (``source=None``) historical jobs hydrated from disk, matching the REST
    route.

    Returns the ``{"job_ids": [...], "count": <int>, "by_status": {...}}``
    envelope.

    Defaults:
      * ``limit`` defaults to 100 and returns newest jobs first.
      * ``since`` / ``until`` support inclusive ISO8601 bounds on
        ``created_at``.
    """
    caller_uid = _session_user_id().strip()
    if not caller_uid:
        return _error_response(ErrorCode.AUTH_REQUIRED, "Authenticated session user is required")
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if strategy_id is not None and (not isinstance(strategy_id, str) or not strategy_id.strip()):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "strategy_id must be a non-empty string when provided"
        )
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if source is not None and (not isinstance(source, str) or not source.strip()):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "source must be a non-empty string when provided"
        )
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if batch_id is not None and (not isinstance(batch_id, str) or not batch_id.strip()):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "batch_id must be a non-empty string when provided"
        )
    try:
        parsed_since = _parse_filter_datetime(since, label="since")
        parsed_until = _parse_filter_datetime(until, label="until")
    except ValueError as exc:
        return _error_response(ErrorCode.INVALID_REQUEST, str(exc))
    if parsed_since is not None and parsed_until is not None and parsed_since > parsed_until:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "since must be earlier than or equal to until"
        )
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if not isinstance(limit, int) or limit < 1 or limit > 500:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "limit must be an integer between 1 and 500"
        )
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if not isinstance(offset, int) or offset < 0:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "offset must be an integer greater than or equal to 0"
        )

    from rivus.routes.backtests import (
        _backtest_status_counts,
        _collect_visible_backtest_entries,
        _filter_backtest_entries,
    )

    entries = _collect_visible_backtest_entries(caller_uid)
    filtered = _filter_backtest_entries(
        entries,
        source=source,
        strategy_id=strategy_id,
        batch_id=batch_id,
        created_since=parsed_since,
        created_before=parsed_until,
        limit=limit,
        offset=offset,
    )
    minimal = [
        {
            "job_id": e.get("job_id"),
            "status": e.get("status"),
            "created_at": e.get("created_at"),
            "strategy_id": e.get("strategy_id"),
            "source": e.get("source"),
            "batch_id": e.get("batch_id"),
        }
        for e in filtered
    ]
    return ok_envelope(
        {
            "job_ids": minimal,
            "count": len(minimal),
            "by_status": _backtest_status_counts(filtered),
        }
    )


@_log_tool
def get_backtest_artifacts(
    job_id: str,
    artifact: str,
    limit: int = 500,
    offset: int = 0,
    timeline_table: str = "equity_curve",
) -> str:
    """Return persisted backtest artifacts for a completed job.

    ``artifact`` is one of ``trades``, ``round_trips``, ``timeline``, or
    ``equity_curve``. Blob reads use the job's ``result_key`` under
    ``backtest_results/...``. Missing blobs return ``artifact_status="missing"``
    rather than inventing data.
    """
    from rivus.backtest_artifact_adapter import (
        ALLOWED_TIMELINE_TABLES,
        ARTIFACTS,
        equity_curve_from_history,
        load_json_list_artifact,
        load_timeline_table_page,
        normalize_limit,
        normalize_offset,
        paginate_rows,
        resolve_result_key_for_read,
    )

    caller_uid = _session_user_id().strip()
    if not caller_uid:
        return _error_response(ErrorCode.AUTH_REQUIRED, "Authenticated session user is required")
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if not isinstance(job_id, str) or not job_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "job_id is required")
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if not isinstance(artifact, str) or artifact not in ARTIFACTS:
        return _error_response(
            ErrorCode.INVALID_REQUEST, f"Unknown artifact {artifact!r}; allowed={list(ARTIFACTS)}"
        )
    try:
        page_limit = normalize_limit(limit)
        page_offset = normalize_offset(offset)
    except ValueError as exc:
        return _error_response(ErrorCode.INTERNAL_ERROR, str(exc))

    from rivus.server import _equity_curve_from_summary, _job_result

    job = _load_owned_backtest_read_target(job_id.strip(), caller_uid)
    if job is None:
        return _error_response(ErrorCode.NOT_FOUND, f"Backtest job '{job_id}' not found")

    result = _job_result(job)
    result_key = resolve_result_key_for_read(job)
    base = {
        "job_id": job_id.strip(),
        "artifact": artifact,
        "result_key": result_key,
        "offset": page_offset,
        "limit": page_limit,
    }

    def _missing(**extra: Any) -> str:
        payload = {
            **base,
            "artifact_status": "missing",
            "items": [],
            "total": 0,
            "truncated": False,
            **extra,
        }
        return ok_envelope(payload)

    if artifact in ("trades", "round_trips"):
        filename = "trades.json" if artifact == "trades" else "round_trips.json"
        if result_key is None:
            return _missing()
        rows = load_json_list_artifact(result_key, filename)
        if rows is None:
            return _missing()
        page, total, truncated = paginate_rows(rows, limit=page_limit, offset=page_offset)
        return ok_envelope(
            {
                **base,
                "artifact_status": "ok",
                "items": page,
                "total": total,
                "truncated": truncated,
            }
        )

    if artifact == "timeline":
        # typed-product-ignore: MCP boundary validates untyped JSON input.
        if not isinstance(timeline_table, str) or timeline_table not in ALLOWED_TIMELINE_TABLES:
            return _error_response(
                ErrorCode.INVALID_REQUEST,
                f"Invalid timeline_table {timeline_table!r}; "
                f"allowed={list(ALLOWED_TIMELINE_TABLES)}",
            )
        timeline_extra = {
            "timeline_table": timeline_table,
            "available_tables": list(ALLOWED_TIMELINE_TABLES),
        }
        if result_key is None:
            return _missing(**timeline_extra)
        try:
            loaded = load_timeline_table_page(
                result_key, timeline_table, limit=page_limit, offset=page_offset
            )
        except ValueError as exc:
            return _error_response(ErrorCode.INTERNAL_ERROR, str(exc))
        if loaded is None:
            return _missing(**timeline_extra)
        page, total = loaded
        return ok_envelope(
            {
                **base,
                "artifact_status": "ok",
                **timeline_extra,
                "items": page,
                "total": total,
                "truncated": page_offset + len(page) < total,
            }
        )

    # equity_curve
    # typed-product-ignore: job result boundary may omit equity_history.
    equity_history = result.get("equity_history") if isinstance(result, dict) else None
    curve = equity_curve_from_history(equity_history)
    if not curve:
        curve = list(_equity_curve_from_summary(result, owner_user_id=caller_uid) or [])
    if not curve and result_key is not None:
        loaded = load_timeline_table_page(
            result_key, "equity_curve", limit=page_limit, offset=page_offset
        )
        if loaded is not None:
            page, total = loaded
            if total > 0:
                return ok_envelope(
                    {
                        **base,
                        "artifact_status": "ok",
                        "items": page,
                        "total": total,
                        "truncated": page_offset + len(page) < total,
                    }
                )
    if not curve and result_key is None:
        return _missing()
    page, total, truncated = paginate_rows(curve, limit=page_limit, offset=page_offset)
    return ok_envelope(
        {
            **base,
            "artifact_status": "ok" if curve else "missing",
            "items": page,
            "total": total,
            "truncated": truncated,
        }
    )


def _artifact_download_url(job_id: str, artifact_name: str) -> str:
    """Build the out-of-band artifact download URL for a ticket.

    The base is derived from ``RIVUS_MCP_PUBLIC_URL`` (required by the MCP
    transport), stripped of its ``/mcp`` mount suffix so the URL points at the
    root Rivus server where the ticket-validated download route lives
    (``/api/backtests/{job}/artifacts/{name}``, Spec 009).
    """
    public_url = os.environ.get("RIVUS_MCP_PUBLIC_URL", "").strip()
    if not public_url:
        raise RuntimeError("RIVUS_MCP_PUBLIC_URL is required to build artifact download URLs")
    origin = public_url.rstrip("/")
    if origin.endswith("/mcp") and len(origin) > len("/mcp"):
        origin = origin[: -len("/mcp")]
    origin = origin.rstrip("/")
    encoded_name = quote(artifact_name, safe="")
    return f"{origin}/api/backtests/{quote(job_id, safe='')}/artifacts/{encoded_name}"


def _artifact_save_name(artifact_name: str | None, blob_path: str) -> str:
    """Resolve the client-facing file name a downloaded artifact is saved as.

    Defaults to the blob path's basename (``timeline/equity_curve.parquet`` →
    ``equity_curve.parquet``); an explicit ``artifact_name`` is sanitized to a
    single basename so the local archive path can never escape the job
    directory. Raises ``ValueError`` on empty/dot/separator names.
    """
    raw = artifact_name if artifact_name is not None else blob_path
    name = PurePath(raw).name
    if not name or name in {".", ".."}:
        raise ValueError("artifact_name must be a non-empty file name")
    if "\\" in name or "/" in name or "\x00" in name:
        raise ValueError("artifact_name must be a plain file name")
    return name


@_log_tool
def get_artifact_ticket(
    job_id: str,
    artifact: str,
    artifact_name: str | None = None,
) -> str:
    """Issue a short-lived single-use download ticket for one artifact blob.

    Unlike ``get_backtest_artifacts`` (which streams row-list artifacts in-band
    over the result string), this tool is the delivery path for binary
    artifacts: parquet factor cards, full logs, PNGs, or any blob under the
    job's ``result_key``. ``artifact`` is the blob's relative key, e.g.
    ``timeline/equity_curve.parquet`` or ``trades.json``. The response carries
    ``size_bytes`` plus md5/sha256 checksums and a single-use
    ``download_url`` that expires in 15 minutes. See
    ``docs/mcp/result-archive.md`` for the client archive contract.
    """
    from rivus.backtest_artifact_adapter import (
        compute_checksums,
        resolve_artifact_blob_key,
        resolve_result_key_for_read,
        validate_artifact_name,
    )
    from rivus.mcp.artifact_tickets import issue_artifact_ticket

    caller_uid = _session_user_id().strip()
    if not caller_uid:
        return error_envelope(ErrorCode.AUTH_REQUIRED, "Authenticated session user is required")
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if not isinstance(job_id, str) or not job_id.strip():
        return error_envelope(ErrorCode.INVALID_SPEC, "job_id is required")
    try:
        blob_path = validate_artifact_name(artifact)
    except ValueError as exc:
        return error_envelope(ErrorCode.INVALID_SPEC, str(exc))
    try:
        save_name = _artifact_save_name(artifact_name, blob_path)
    except ValueError as exc:
        return error_envelope(ErrorCode.INVALID_SPEC, str(exc))

    job = _load_owned_backtest_read_target(job_id.strip(), caller_uid)
    if job is None:
        return error_envelope(ErrorCode.NOT_FOUND, f"Backtest job '{job_id}' not found")

    result_key = resolve_result_key_for_read(job)
    if result_key is None:
        return error_envelope(
            ErrorCode.NOT_FOUND, f"Artifact {blob_path!r} not found for job '{job_id}'"
        )

    try:
        object_key = resolve_artifact_blob_key(result_key, blob_path)
    except ValueError as exc:
        return error_envelope(ErrorCode.INVALID_SPEC, str(exc))
    if object_key is None:
        return error_envelope(
            ErrorCode.NOT_FOUND, f"Artifact {blob_path!r} not found for job '{job_id}'"
        )

    from flow_framework.v3.paths import get_storage_backend

    try:
        payload = get_storage_backend().read_bytes(object_key)
    except FileNotFoundError:
        return error_envelope(
            ErrorCode.NOT_FOUND, f"Artifact {blob_path!r} not found for job '{job_id}'"
        )

    try:
        download_url = _artifact_download_url(job_id.strip(), save_name)
    except RuntimeError as exc:
        return error_envelope(ErrorCode.INVALID_SPEC, str(exc))

    ticket = issue_artifact_ticket(
        job_id=job_id.strip(),
        artifact=blob_path,
        artifact_name=save_name,
        user_id=caller_uid,
        object_key=object_key,
        size_bytes=len(payload),
        checksums=compute_checksums(payload),
    )
    return ok_envelope(
        {
            **ticket.public_dict(),
            "download_url": f"{download_url}?ticket={ticket.ticket_id}",
        }
    )


@_log_tool
def get_artifact_chunk(
    job_id: str,
    artifact: str,
    offset: int = 0,
    length: int = MAX_ARTIFACT_CHUNK_BYTES,
    ticket_id: str = "",
) -> str:
    """Read one base64 chunk of an artifact via its single-use ticket.

    Chunked fallback for clients without out-of-band HTTP. The call validates
    the caller's single-use ticket (live, unexpired, bound to this
    job/artifact/caller) but does NOT consume it — a multi-chunk download uses
    one ticket. ``offset`` is the byte offset into the artifact and ``length``
    bounds the chunk (max ``MAX_ARTIFACT_CHUNK_BYTES``). The response carries
    ``remaining_bytes`` so a client knows when the artifact is fully read. A
    consumed or expired ticket returns ``TICKET_EXPIRED`` and the client
    re-requests via ``get_artifact_ticket``.
    """
    from rivus.mcp.artifact_tickets import validate_artifact_ticket

    caller_uid = _session_user_id().strip()
    if not caller_uid:
        return error_envelope(ErrorCode.AUTH_REQUIRED, "Authenticated session user is required")
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if not isinstance(job_id, str) or not job_id.strip():
        return error_envelope(ErrorCode.INVALID_SPEC, "job_id is required")
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if not isinstance(ticket_id, str) or not ticket_id.strip():
        return error_envelope(ErrorCode.INVALID_SPEC, "ticket_id is required")
    if not isinstance(offset, int) or offset < 0:
        return error_envelope(ErrorCode.INVALID_SPEC, "offset must be a non-negative integer")
    if not isinstance(length, int) or length < 1:
        return error_envelope(ErrorCode.INVALID_SPEC, "length must be a positive integer")
    if length > MAX_ARTIFACT_CHUNK_BYTES:
        return error_envelope(
            ErrorCode.INVALID_SPEC, f"length must be <= {MAX_ARTIFACT_CHUNK_BYTES}"
        )

    ticket = validate_artifact_ticket(
        ticket_id.strip(),
        job_id=job_id.strip(),
        artifact=artifact,
        user_id=caller_uid,
    )
    if ticket is None:
        return error_envelope(
            ErrorCode.TICKET_EXPIRED,
            f"Ticket {ticket_id!r} expired, already used, or does not match this "
            "job/artifact/caller — re-request with get_artifact_ticket",
        )

    from flow_framework.v3.paths import get_storage_backend

    try:
        payload = get_storage_backend().read_bytes(ticket.object_key)
    except FileNotFoundError:
        return error_envelope(
            ErrorCode.NOT_FOUND,
            f"Artifact {ticket.artifact!r} no longer exists for job '{job_id}'",
        )
    chunk = payload[offset : offset + length]
    remaining = max(0, ticket.size_bytes - (offset + len(chunk)))
    return ok_envelope(
        {
            "job_id": ticket.job_id,
            "artifact": ticket.artifact,
            "ticket_id": ticket.ticket_id,
            "offset": offset,
            "length": len(chunk),
            "size_bytes": ticket.size_bytes,
            "checksums": dict(ticket.checksums),
            "remaining_bytes": remaining,
            "data_base64": base64.b64encode(chunk).decode("ascii"),
        }
    )


@_log_tool
def list_research_campaigns(limit: int = 50, worldview_id: Optional[str] = None) -> str:
    """List research / alpha-mining campaigns visible to the session user."""
    if not isinstance(limit, int) or limit < 1 or limit > 500:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "limit must be an integer between 1 and 500"
        )
    base = _shim().get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Rivus server is not available. Please try again later."
        )
    params: dict[str, str] = {}
    if worldview_id:
        params["worldview_id"] = worldview_id
    try:
        resp = _mcp_api_get(
            base,
            "/api/research/campaigns",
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
    # typed-product-ignore: response JSON is an external API boundary payload.
    if isinstance(data, list):
        campaigns = data
    # typed-product-ignore: response JSON is an external API boundary payload.
    elif isinstance(data, dict):
        if "campaigns" not in data:
            return _error_response(
                ErrorCode.INVALID_REQUEST, "Research campaigns API returned malformed payload"
            )
        campaigns = data["campaigns"]
    else:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "Research campaigns API returned malformed payload"
        )
    if not isinstance(campaigns, list):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "Research campaigns API returned malformed payload"
        )
    return ok_envelope(_shim()._summarize_research_campaigns(campaigns, limit, worldview_id))


@_log_tool
def get_research_campaign(campaign_id: str) -> str:
    """Return detailed read-model data for one research / alpha-mining campaign."""
    if not campaign_id or not re.fullmatch(r"[A-Za-z0-9_-]+", campaign_id):
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "campaign_id must contain only letters, numbers, underscores, or hyphens",
        )
    base = _shim().get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Rivus server is not available. Please try again later."
        )
    try:
        resp = _mcp_api_get(
            base,
            f"/api/research/campaigns/{campaign_id}/detail",
            headers=_campaign_detail_auth_headers(),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"HTTP error reading research campaign: {exc}"
        )
    if resp.status_code >= 400:
        return _error_response(ErrorCode.API_UNAVAILABLE, _format_campaign_detail_http_error(resp))
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Research campaign API returned non-JSON response"
        )
    return ok_envelope({"campaign": data})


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
    launch_spec: Optional[dict[str, Any]] = None,
) -> str:
    """Kick off an alpha-mining research campaign via the Rivus HTTP API.

    Like ``start_ml_training``, this tool runs in-process with FastAPI but
    cannot call async routes directly without circular imports. When
    ``RIVUS_INTERNAL_API_URL`` is set (e.g. ``http://127.0.0.1:8000``), this
    tool POSTs to ``/api/research/autoresearch``.

    ``worldview_id`` is required. The worldview is authoritative for universe
    membership; this tool does not accept or forward a separate ``universe``.

    This tool launches the product alpha-mining flow. ``runner`` is required and
    must be ``"cloud_agent_worker"`` — Rivus-managed cloud research where the
    agent worker drives the mining loop. The server never silently chooses a
    runner from missing configuration.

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

    base = _shim().get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            "RIVUS_INTERNAL_API_URL is not configured; start the Rivus server "
            "or set it to the internal API base URL.",
        )

    # NOTE: alpha_family is a free-form label for the alpha family being mined,
    # not a worldview strategy catalog key. Alpha mining produces signals BEFORE they
    # become deployable strategies, so worldview strategy catalog validation does not
    # apply here. Backtest/live tools (run_backtest, start_engine) still
    # validate strategy_id against worldview strategy catalog as appropriate.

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

    body = AutoresearchRequest(
        description=description,
        alpha_family=alpha_family,
        max_loops=max_loops,
        target_accepted_count=target_accepted_count,
        is_start=is_start,
        is_end=is_end,
        oos_start=oos_start,
        oos_end=oos_end,
        worldview_id=worldview_id,
        launch_spec=launch_spec,
        runner=runner,
    ).to_payload()
    try:
        resp = _mcp_http_post(
            f"{base}/api/research/autoresearch",
            json=body,
            headers=_internal_api_auth_headers(),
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
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Autoresearch API response missing job_id"
        )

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


_SUBMIT_ALPHA_REQUIRED_LOGIC_FIELDS: Final[dict[str, type]] = {
    "formula": str,
    "inputs": list,
    "transforms": list,
    "parameters": dict,
    "direction": str,
    "implementation_notes": str,
    "guards": list,
    "scope": str,
}


def _submit_alpha_logic_error(alpha_logic: Any) -> str | None:
    if not isinstance(alpha_logic, dict):
        return "alpha_logic is required and must be a structured object"
    for field, expected_type in _SUBMIT_ALPHA_REQUIRED_LOGIC_FIELDS.items():
        value = alpha_logic.get(field)
        if not isinstance(value, expected_type):
            return f"alpha_logic.{field} is required"
        if expected_type is str and not value.strip():
            return f"alpha_logic.{field} is required"
    return None


def _submit_alpha_slug(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", value.strip()).strip("_").lower()
    return slug


@_log_tool
def submit_alpha(
    campaign_id: str,
    loop_num: int,
    worldview_id: str,
    alpha_id: str,
    title: str,
    hypothesis: str,
    alpha_family_code: str,
    alpha_family_class: str,
    is_start: str,
    is_end: str,
    implementation_plan: str,
    alpha_logic: dict[str, Any],
    bar_frequency: str,
    universe: "str | list[str]" = "[]",
    oos_start: Optional[str] = None,
    oos_end: Optional[str] = None,
    rel_path: Optional[str] = None,
) -> str:
    """Submit one locally researched alpha candidate, including code, for evaluation.

    This is the local-agent product action. The agent may brainstorm, generate a
    hypothesis, and implement the strategy class locally; then it calls this
    single tool with the proposal metadata and source code. Rivus persists the
    source, records the proposal row, dispatches evaluation, and returns the
    compute job id to poll.

    ``universe`` is OPTIONAL (ADR-109): ``worldview_id`` is already required, and
    the worldview owns both its instrument universe and its rolling
    ``prediction_universes`` filters — omit ``universe`` and it is resolved for
    you. This is the only way to submit against a prediction worldview, whose
    instruments are discovered at evaluation start rather than enumerated up
    front. Passing a universe that conflicts with the worldview's own fails loud.
    """
    if not campaign_id or not campaign_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "campaign_id is required")
    if loop_num < 1:
        return _error_response(ErrorCode.INVALID_REQUEST, "loop_num must be a positive integer")
    if not worldview_id or not worldview_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "worldview_id is required")
    if not alpha_id or not alpha_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "alpha_id is required")
    if not title or not title.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "title is required")
    if not hypothesis or not hypothesis.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "hypothesis is required")
    if not alpha_family_code or not isinstance(alpha_family_code, str):
        return _error_response(ErrorCode.INVALID_REQUEST, "alpha_family_code is required")
    if not alpha_family_class or not alpha_family_class.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "alpha_family_class is required")
    if not implementation_plan or not implementation_plan.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "implementation_plan is required")
    if oos_start or oos_end:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "submit_alpha is an IS-mining action and must not receive oos_start/oos_end; "
            "OOS is reserved for once-per-freeze admission via dispatch_eval(admission_phase=True)",
        )
    logic_error = _submit_alpha_logic_error(alpha_logic)
    if logic_error:
        return _error_response(ErrorCode.INVALID_REQUEST, logic_error)
    if not bar_frequency or not str(bar_frequency).strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "bar_frequency is required")

    from flow_framework.v3.features.alpha_family_validator import verified_alpha_required_fields
    from rivus.agent.alpha_family_code_normalization import ensure_alpha_family_import
    from rivus.mcp.tools_code import submit_user_code

    safe_alpha_id = _submit_alpha_slug(alpha_id)
    if not safe_alpha_id:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "alpha_id must contain at least one letter, number, underscore, or dash",
        )
    normalized_source = ensure_alpha_family_import(alpha_family_code)
    required_fields, input_error = verified_alpha_required_fields(
        normalized_source,
        alpha_logic.get("inputs") or [],
    )
    if input_error is not None:
        return _error_response(
            ErrorCode.INVALID_REQUEST, f"alpha_family_code failed input verification: {input_error}"
        )
    source_result = json.loads(
        submit_user_code(
            artifact_type="alpha",
            artifact_id=safe_alpha_id,
            rel_path=rel_path or f"alpha_families/{safe_alpha_id}.py",
            source_code=normalized_source,
            class_name=alpha_family_class,
            worldview_id=worldview_id,
            campaign_id=campaign_id,
        )
    )
    if source_result.get("ok") is False:
        return _stage_error_response("code_submission", _sibling_error_message(source_result))

    source_data = _sibling_tool_data(source_result)
    source_ref = str(source_data.get("source_ref") or "").strip()
    alpha_family = str(source_data.get("alpha_family") or "").strip()
    if not source_ref or not alpha_family:
        return _error_response(
            ErrorCode.INTERNAL_ERROR, "submit_user_code did not return source_ref and alpha_family"
        )

    proposal = {
        "alpha_id": safe_alpha_id,
        "slug": safe_alpha_id,
        "title": title,
        "hypothesis": hypothesis,
        "alpha_family_module": alpha_family.split(":", 1)[0],
        "alpha_family_class": alpha_family_class,
        "implementation_plan": implementation_plan,
        "alpha_logic": alpha_logic,
        "alpha_source_ref": source_ref,
        "required_fields": list(required_fields),
    }

    proposal_result = json.loads(
        write_loop_proposals(
            campaign_id=campaign_id,
            loop_num=loop_num,
            proposals=[proposal],
        )
    )
    if proposal_result.get("ok") is False:
        return _stage_error_response(
            "proposal_write",
            _sibling_error_message(proposal_result),
            extra={"source": source_result},
        )

    dispatch_result = json.loads(
        dispatch_eval(
            alpha_family=alpha_family,
            universe=universe,
            is_start=is_start,
            is_end=is_end,
            campaign_id=campaign_id,
            loop_num=loop_num,
            worldview_id=worldview_id,
            oos_start=oos_start,
            oos_end=oos_end,
            alpha_source_ref=source_ref,
            bar_frequency=bar_frequency,
            required_fields=list(required_fields),
        )
    )
    if dispatch_result.get("ok") is False:
        return _stage_error_response(
            "eval_dispatch",
            _sibling_error_message(dispatch_result),
            extra={"source": source_result, "proposal": proposal_result},
        )

    dispatch_data = _sibling_tool_data(dispatch_result)
    return ok_envelope(
        {
            "campaign_id": campaign_id,
            "loop": loop_num,
            "alpha_id": safe_alpha_id,
            "alpha_family": alpha_family,
            "alpha_source_ref": source_ref,
            "source": source_result,
            "proposal": proposal_result,
            "job_id": dispatch_data.get("job_id"),
            "job_status": dispatch_data.get("status", "queued"),
            "next_tool": "poll_compute_job",
        },
        # Spec 010: the verdict tool is advisory and read-only; the hint
        # exists so the next candidate is checked before first submission.
        next_actions=(
            NextAction(
                tool="dedup_alpha_context",
                args_template={
                    "worldview_id": worldview_id,
                    "source": alpha_family_code,
                    "description": hypothesis,
                    "allowed_data": [str(item) for item in alpha_logic.get("inputs", [])],
                    "campaign_id": campaign_id,
                },
                when="before the next first-time submission",
            ),
        ),
    )


# ---------------------------------------------------------------------------
# Tool: validate_formula_alpha  (formula MCP preview)
# ---------------------------------------------------------------------------


def _formula_required_fields(canonical_formula: str) -> tuple[str, ...]:
    # Delegates so the field namespace has exactly one definition; this module
    # still needs the names for the response payload's required_fields.
    from rivus.agent.formula_alpha_codegen import formula_required_fields

    return formula_required_fields(canonical_formula)


@_log_tool
def validate_formula_alpha(formula: str, lookback_bars: int) -> str:
    """Validate and preview one FormulaEngine expression alpha.

    This helper is side-effect free: it constructs the same deterministic
    wrapper metadata used by ``submit_formula_alpha`` but does not persist code,
    write a proposal, dispatch evaluation, or check campaign-local duplicates.
    Use it when a local appliance/client wants to guide a user before committing
    an alpha candidate to a research campaign.
    """
    if not formula or not isinstance(formula, str) or not formula.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "formula is required")

    from rivus.agent.formula_alpha_codegen import (
        FormulaAlphaValidationError,
        generate_formula_alpha_wrapper,
    )

    try:
        wrapper = generate_formula_alpha_wrapper(formula, lookback_bars)
    except FormulaAlphaValidationError as exc:
        return _error_response(ErrorCode.INVALID_REQUEST, str(exc))

    required_fields = _formula_required_fields(wrapper.canonical_formula)

    return ok_envelope(
        {
            "formula": formula,
            "canonical_formula": wrapper.canonical_formula,
            "formula_hash": wrapper.formula_hash,
            "class_name": wrapper.class_name,
            "alpha_family": f"{wrapper.class_name}",
            "feature_name": f"formula_alpha_{wrapper.formula_hash}",
            "lookback_bars": lookback_bars,
            "required_fields": list(required_fields),
            "allowed_fields": sorted(addressable_field_names()),
            "proposal_kind": ProposalKind.FORMULA.value,
        }
    )


# ---------------------------------------------------------------------------
# Tool: submit_formula_alpha  (RV-formula-campaign-5fc3)
# ---------------------------------------------------------------------------


@_log_tool
def submit_formula_alpha(
    campaign_id: str,
    loop_num: int,
    worldview_id: str,
    alpha_id: str,
    title: str,
    hypothesis: str,
    formula: str,
    lookback_bars: int,
    universe: "str | list[str]",
    is_start: str,
    is_end: str,
    implementation_plan: str,
    alpha_logic: dict[str, Any],
    bar_frequency: str,
    oos_start: Optional[str] = None,
    oos_end: Optional[str] = None,
    parent_slug: Optional[str] = None,
) -> str:
    """Submit one FormulaEngine expression alpha candidate for evaluation.

    Mirrors ``submit_alpha`` but takes a single ``formula`` expression string
    instead of a hand-authored Python class body. The formula is validated by
    constructing ``FormulaAlphaFamily(formula, lookback_bars)`` in-process
    (AST safety + closed operator/numpy allowlist); an unsafe or malformed
    expression fails loud with the validation reason, never a generic error.
    The formula's canonical hash is checked for a within-campaign duplicate
    before anything is persisted or dispatched — a hash-equal duplicate
    (including whitespace/formatting variants of the same expression) is
    rejected, not silently re-accepted as a new proposal.

    ``parent_slug`` is optional: set it to the alpha_id/slug of the prior
    candidate this formula evolves so its lineage is recorded; omit it for a
    fresh root idea (never fabricate a parent).
    """
    if not campaign_id or not campaign_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "campaign_id is required")
    if loop_num < 1:
        return _error_response(ErrorCode.INVALID_REQUEST, "loop_num must be a positive integer")
    if not worldview_id or not worldview_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "worldview_id is required")
    if not alpha_id or not alpha_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "alpha_id is required")
    if not title or not title.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "title is required")
    if not hypothesis or not hypothesis.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "hypothesis is required")
    if not formula or not isinstance(formula, str) or not formula.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "formula is required")
    if not implementation_plan or not implementation_plan.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "implementation_plan is required")
    if oos_start or oos_end:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "submit_formula_alpha is an IS-mining action and must not receive "
            "oos_start/oos_end; OOS is reserved for once-per-freeze admission via "
            "dispatch_eval(admission_phase=True)",
        )
    logic_error = _submit_alpha_logic_error(alpha_logic)
    if logic_error:
        return _error_response(ErrorCode.INVALID_REQUEST, logic_error)
    if not bar_frequency or not str(bar_frequency).strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "bar_frequency is required")

    from rivus.agent.formula_alpha_codegen import (
        FormulaAlphaValidationError,
        generate_formula_alpha_wrapper,
    )

    try:
        wrapper = generate_formula_alpha_wrapper(formula, lookback_bars)
    except FormulaAlphaValidationError as exc:
        return _error_response(ErrorCode.INVALID_REQUEST, str(exc))
    required_fields = _formula_required_fields(wrapper.canonical_formula)

    try:
        meta = _research_job_store().get_autoresearch_meta(campaign_id)
    except Exception as exc:  # noqa: BLE001 - meta read is best-effort dedup input
        logger.warning(
            "submit_formula_alpha_meta_read_failed",
            extra={"campaign_id": campaign_id, "error": str(exc)},
        )
        meta = None
    max_loop_num = int(meta.get("max_loops") or loop_num) if isinstance(meta, dict) else loop_num
    max_loop_num = max(max_loop_num, loop_num)

    duplicate_alpha_id = find_duplicate_formula_hash(
        campaign_id,
        wrapper.formula_hash,
        max_loop_num=max_loop_num,
    )
    if duplicate_alpha_id is not None:
        return _stage_error_response(
            "duplicate_check",
            (
                f"formula is a duplicate of proposal {duplicate_alpha_id!r} already "
                f"submitted in campaign {campaign_id!r} (formula_hash="
                f"{wrapper.formula_hash!r}); whitespace/formatting variants of an "
                "already-submitted formula cannot be resubmitted as new"
            ),
            code=ErrorCode.INVALID_REQUEST,
            extra={"duplicate_of_alpha_id": duplicate_alpha_id},
        )

    from rivus.mcp.tools_code import submit_user_code

    safe_alpha_id = _submit_alpha_slug(alpha_id)
    if not safe_alpha_id:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "alpha_id must contain at least one letter, number, underscore, or dash",
        )

    class_name = wrapper.class_name

    source_result = json.loads(
        submit_user_code(
            artifact_type="alpha",
            artifact_id=safe_alpha_id,
            rel_path=f"alpha_families/{safe_alpha_id}.py",
            source_code=wrapper.source_code,
            class_name=class_name,
            worldview_id=worldview_id,
            campaign_id=campaign_id,
        )
    )
    if source_result.get("ok") is False:
        return _stage_error_response("code_submission", _sibling_error_message(source_result))

    source_data = _sibling_tool_data(source_result)
    source_ref = str(source_data.get("source_ref") or "").strip()
    alpha_family = str(source_data.get("alpha_family") or "").strip()
    if not source_ref or not alpha_family:
        return _error_response(
            ErrorCode.INTERNAL_ERROR, "submit_user_code did not return source_ref and alpha_family"
        )

    proposal = {
        "alpha_id": safe_alpha_id,
        "slug": safe_alpha_id,
        "title": title,
        "hypothesis": hypothesis,
        "alpha_family_module": alpha_family.split(":", 1)[0],
        "alpha_family_class": class_name,
        "implementation_plan": implementation_plan,
        "alpha_logic": alpha_logic,
        "alpha_source_ref": source_ref,
        "proposal_kind": ProposalKind.FORMULA.value,
        "formula_expression": wrapper.canonical_formula,
        "formula_hash": wrapper.formula_hash,
        "lookback_bars": lookback_bars,
    }
    if parent_slug and parent_slug.strip():
        proposal["parent_slug"] = parent_slug.strip()

    proposal_result = json.loads(
        write_loop_proposals(
            campaign_id=campaign_id,
            loop_num=loop_num,
            proposals=[proposal],
        )
    )
    if proposal_result.get("ok") is False:
        return _stage_error_response(
            "proposal_write",
            _sibling_error_message(proposal_result),
            extra={"source": source_result},
        )

    dispatch_result = json.loads(
        dispatch_eval(
            alpha_family=alpha_family,
            universe=universe,
            is_start=is_start,
            is_end=is_end,
            campaign_id=campaign_id,
            loop_num=loop_num,
            worldview_id=worldview_id,
            oos_start=oos_start,
            oos_end=oos_end,
            alpha_source_ref=source_ref,
            bar_frequency=bar_frequency,
        )
    )
    if dispatch_result.get("ok") is False:
        return _stage_error_response(
            "eval_dispatch",
            _sibling_error_message(dispatch_result),
            extra={"source": source_result, "proposal": proposal_result},
        )

    dispatch_data = _sibling_tool_data(dispatch_result)
    return ok_envelope(
        {
            "campaign_id": campaign_id,
            "loop": loop_num,
            "alpha_id": safe_alpha_id,
            "alpha_family": alpha_family,
            "alpha_source_ref": source_ref,
            "formula_hash": wrapper.formula_hash,
            "canonical_formula": wrapper.canonical_formula,
            "source": source_result,
            "proposal": proposal_result,
            "job_id": dispatch_data.get("job_id"),
            "job_status": dispatch_data.get("status", "queued"),
            "next_tool": "poll_compute_job",
        },
        # Spec 010: the verdict tool is advisory and read-only; the hint
        # exists so the next candidate is checked before first submission.
        next_actions=(
            NextAction(
                tool="dedup_alpha_context",
                args_template={
                    "worldview_id": worldview_id,
                    "formula": formula,
                    "description": hypothesis,
                    "allowed_data": list(required_fields),
                    "campaign_id": campaign_id,
                },
                when="before the next first-time submission",
            ),
        ),
    )


# ---------------------------------------------------------------------------
# Tool: dispatch_eval  (ADR-021)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _DispatchUniverse:
    """The instrument universe and rolling filters a dispatch actually evaluates.

    ``prediction_universes`` carries the worldview-owned rolling-universe filter
    schema verbatim — the same boundary passthrough
    ``ResearchWorldviewContext.prediction_universes`` and
    ``CatalogRequirement.prediction_universes`` carry. The schema is owned by the
    universe resolver, so it is not re-modeled here.
    """

    universe: tuple[str, ...]
    prediction_universes: tuple[dict[str, Any], ...]


def _resolve_dispatch_universe(
    worldview_id: str,
    universe: list[str],
    prediction_universes: list[dict[str, Any]],
    *,
    is_start: str,
    owner_user_id: str,
) -> _DispatchUniverse:
    """Resolve a dispatch's universe from its worldview (ADR-109 defect A).

    The MCP dispatch surface goes through the SAME resolver the campaign launch
    route uses (``rivus.research_worldview.resolve_universe_for_job``, called by
    ``launch_autoresearch``), so a ``worldview_id`` resolves its own
    ``prediction_universes`` instead of requiring the caller to hand-retype the
    filter dicts the worldview already owns. Before this, ``dispatch_eval`` never
    consulted the ``worldview_id`` it received for universe resolution at all,
    which made ``submit_alpha`` unusable against every prediction worldview.

    The worldview is the source of truth. Resolution runs with NO caller override,
    then anything the caller supplied is compared against the result: an explicit
    ``universe`` or ``prediction_universes`` that CONFLICTS fails loud with an
    actionable message — never silent precedence, never a merge.

    The comparison target is the RESOLVED universe, not the worldview's raw
    instrument list. ``resolve_universe_for_job`` applies the survivorship-safe
    as-of filter, so the resolved list is legitimately a subset of the worldview's
    current universe — and the campaign launch route stores exactly that subset on
    the campaign request, which ``rivus.agent.dag_alpha._dispatch_eval`` then hands
    straight back here. Comparing against the raw list would reject that identity
    round-trip as a conflict.

    ``owner_user_id`` is the OWNER of the user-partitioned worldview store, already
    translated through ``effective_owner_user_id`` by the caller. It is not read
    from the session here: a campaign relay session's synthetic
    ``research_<campaign_id>`` id owns no partition, and reading it directly is
    what made every relay-bound dispatch fail with ``worldview not found``.

    Raises:
        ValueError: on any conflict, or on a worldview that cannot be resolved.
    """
    from rivus.research_worldview import resolve_research_context, resolve_universe_for_job

    if not owner_user_id.strip():
        raise ValueError(
            "dispatch_eval cannot resolve a worldview universe without an authenticated "
            "session user; re-authenticate and retry"
        )
    resolved_universe = resolve_universe_for_job(
        worldview_id,
        None,
        user_id=owner_user_id,
        is_start=is_start,
    )
    if universe and set(universe) != set(resolved_universe):
        raise ValueError(
            f"universe conflicts with worldview {worldview_id!r}, which resolves to "
            f"{len(resolved_universe)} instrument(s)"
            + (
                ": that worldview declares prediction_universes filters, so its contracts "
                "are discovered at evaluation start. Omit universe (or pass universe=[]) "
                "and let the worldview resolve them."
                if not resolved_universe
                else f" ({json.dumps(sorted(resolved_universe), separators=(',', ':'))}). "
                "Omit universe and let the worldview resolve it."
            )
        )

    ctx = resolve_research_context(worldview_id, user_id=owner_user_id)
    worldview_filters = [dict(f) for f in ctx.prediction_universes]
    if prediction_universes and prediction_universes != worldview_filters:
        raise ValueError(
            f"prediction_universes conflicts with worldview {worldview_id!r}: the worldview "
            f"declares {json.dumps(worldview_filters, separators=(',', ':'))}. Omit "
            "prediction_universes and let the worldview supply its own filters."
        )
    return _DispatchUniverse(
        universe=tuple(resolved_universe),
        prediction_universes=tuple(worldview_filters),
    )


def _decode_dispatch_response_text(text: str) -> Any:
    """Decode the compute-worker dispatch API's raw HTTP body as JSON, or ``None``.

    Justified try/except (ADR-137): ``text`` is another process's raw HTTP
    response body, non-deterministic I/O -- not a value this codebase controls.
    """
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _json_dispatch_error(message: str, rejection_class: DispatchRejectionClass) -> str:
    """MCP tool error result that carries the dispatch disposition structurally.

    ADR-031 error envelope with the rejection class stamped on the ``error``
    dict. ``parse_dispatch_rejection`` accepts the class both at the envelope
    top level and nested under ``error`` (ADR-137). Both arguments required --
    no defaulting path (ADR-137).
    """
    return json.dumps(
        {
            "ok": False,
            "schema_version": SCHEMA_VERSION,
            "error": {
                "code": ErrorCode.INVALID_SPEC.value,
                "message": message,
                "retryable": False,
                "blockers": [],
                REJECTION_CLASS_KEY: rejection_class.value,
            },
        }
    )


def _stage_error_response(
    stage: str,
    message: str,
    *,
    code: ErrorCode = ErrorCode.INTERNAL_ERROR,
    extra: dict[str, Any] | None = None,
) -> str:
    """ADR-031 error envelope carrying the failing sub-stage of a compound tool."""
    error: dict[str, Any] = {
        "code": code.value,
        "message": str(message),
        "retryable": False,
        "blockers": [],
        "stage": stage,
    }
    if extra:
        error.update(extra)
    return json.dumps({"ok": False, "schema_version": SCHEMA_VERSION, "error": error})


def _sibling_tool_data(payload: Any) -> dict[str, Any]:
    """Return the ADR-031 ``data`` body of a sibling tool result (Spec 008)."""
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, dict):
            return data
        return payload
    return {}


def _sibling_error_message(payload: Any) -> str:
    """Extract the human message from a sibling tool's ADR-031 error envelope."""
    if not isinstance(payload, dict):
        return str(payload)
    err = payload.get("error")
    if isinstance(err, dict):
        return str(err.get("message") or err)
    return str(err or payload.get("message") or payload)


@_log_tool
def dispatch_eval(
    alpha_family: str,
    is_start: str,
    is_end: str,
    campaign_id: str,
    loop_num: int,
    bar_frequency: str,
    universe: "str | list[str]" = "[]",
    worldview_id: Optional[str] = None,
    session_dir: Optional[str] = None,
    oos_start: Optional[str] = None,
    oos_end: Optional[str] = None,
    user_id: Optional[str] = None,
    alpha_source_ref: Optional[str] = None,
    admission_phase: bool = False,
    prediction_universes: "str | list[dict[str, Any]]" = "[]",
    alpha_criteria: Optional[dict[str, Any]] = None,
    alpha_metric_source_refs: "str | list[str]" = "[]",
    required_fields: Optional[list[str]] = None,
    signal_transform: Optional[str] = None,
    skip_is_eval: bool = False,
    reused_is_metrics: Optional[dict[str, Any]] = None,
) -> str:
    """Dispatch an alpha IC evaluation job through the Rivus server (ADR-021).

    Posts to the authenticated Rivus server proxy. The server resolves caller
    identity and forwards the request to the compute worker via the internal
    service token. Returns a job_id the caller can use with ``poll_compute_job``.

    Envelope constraints (all violations are returned in one error, never one at a time):

    ``alpha_family`` — required. Either a bare slug (``"pred_zscore_reversal_cs"``) or a
    fully-qualified ``"module:ClassName"`` ref. Module path must start with
    ``flow_framework.v3.features.families.<slug>:<ClassName>``.

    ``universe`` — not required when ``worldview_id`` is supplied: the worldview
    resolves its own instrument universe and rolling ``prediction_universes``
    filters (ADR-109). Accepted as either:
    - a Python list of instrument ID strings: ``["okx_perp:BTC-USDT-SWAP", ...]``
    - a JSON-array string: ``'["okx_perp:BTC-USDT-SWAP"]'``
    An explicit ``universe`` or ``prediction_universes`` that conflicts with the
    worldview's own is REJECTED — it never silently wins over, or merges with,
    worldview-declared state. Without a ``worldview_id``, ``universe`` is required
    unless ``prediction_universes`` is non-empty.
    ``prediction_universes`` — rolling prediction-market filters. When present,
    ``universe`` may be empty and is expanded by the runner at evaluation start.

    Generated/user-authored code must be submitted with ``submit_user_code`` first.
    Pass the returned ``source_ref`` as ``alpha_source_ref``; dispatch_eval never
    accepts raw source bodies.

    IS dates (``is_start`` / ``is_end``) are required ISO date strings.
    OOS dates (``oos_start`` / ``oos_end``) are reserved for once-per-freeze admission
    and require ``admission_phase=True``. Normal alpha mining must dispatch IS-only jobs.

    ``bar_frequency`` — required. Resolve it from the worldview; it drives the
    ADR-041 minimum-IC-observations acceptance floor and is never defaulted.
    """
    base = _shim().get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            "Compute IC dispatch is not available right now. Please try again later.",
        )

    if isinstance(universe, list):
        parsed_universe = universe
    else:
        try:
            parsed_universe = json.loads(universe)
        except (json.JSONDecodeError, TypeError):
            return _error_response(
                ErrorCode.INVALID_REQUEST, "universe must be a JSON array string"
            )

    if isinstance(prediction_universes, list):
        parsed_prediction_universes = prediction_universes
    else:
        try:
            parsed_prediction_universes = json.loads(prediction_universes)
        except (json.JSONDecodeError, TypeError):
            return _error_response(
                ErrorCode.INVALID_REQUEST, "prediction_universes must be a JSON array string"
            )

    if not isinstance(parsed_prediction_universes, list):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "prediction_universes must be a JSON array of filter dicts"
        )
    if not all(isinstance(f, dict) for f in parsed_prediction_universes):
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "prediction_universes must be a JSON array of filter dicts "
            '(for example [{"underlying":"BTC"}])',
        )
    if isinstance(alpha_metric_source_refs, list):
        parsed_alpha_metric_source_refs = alpha_metric_source_refs
    else:
        try:
            parsed_alpha_metric_source_refs = json.loads(alpha_metric_source_refs)
        except (json.JSONDecodeError, TypeError):
            return _error_response(
                ErrorCode.INVALID_REQUEST, "alpha_metric_source_refs must be a JSON array string"
            )
    if not isinstance(parsed_alpha_metric_source_refs, list):
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "alpha_metric_source_refs must be a JSON array of source refs",
        )
    if not all(isinstance(ref, str) and ref.strip() for ref in parsed_alpha_metric_source_refs):
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "alpha_metric_source_refs must be a JSON array of source refs",
        )

    if not isinstance(parsed_universe, list):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "universe must be a JSON array of instrument ids"
        )

    if not alpha_family:
        return _error_response(ErrorCode.INVALID_REQUEST, "alpha_family is required")
    if _dispatch_requires_generated_source(alpha_family, alpha_source_ref):
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "dispatch_eval requires alpha_source_ref for generated campaign alpha "
            f"{alpha_family!r}. Submit code with submit_user_code first and pass the "
            "returned source_ref.",
        )
    if not is_start or not is_end:
        return _error_response(ErrorCode.INVALID_REQUEST, "is_start and is_end are required")
    if not bar_frequency or not str(bar_frequency).strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "bar_frequency is required")
    if (oos_start or oos_end) and not admission_phase:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "oos_start/oos_end require admission_phase=True; normal alpha mining must dispatch "
            "IS-only jobs and reserve OOS for once-per-freeze admission",
        )
    campaign_id = campaign_id.strip()
    if not campaign_id:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "campaign_id is required for compute dispatch"
        )
    if loop_num < 1:
        return _error_response(ErrorCode.INVALID_REQUEST, "loop_num must be a positive integer")

    # ADR-109 defect A: a worldview_id resolves its OWN universe and rolling
    # prediction filters through the same resolver ``launch_autoresearch`` uses, so
    # the caller never has to hand-retype state the worldview already owns. Placed
    # after every cheap argument check (this one reads the worldview store) and
    # before the emptiness check — for a prediction worldview the resolved universe
    # is legitimately empty and the worldview-supplied filters are what satisfy it.
    if worldview_id and worldview_id.strip():
        from rivus_core.catalog.universe_asof import MissingListingDateError

        try:
            # The campaign relay session id owns no user partition; the worldview
            # store must be read as the campaign's real owner.
            owner_user_id = effective_owner_user_id(_session_user_id(), campaign_id)
            resolved = _resolve_dispatch_universe(
                worldview_id.strip(),
                parsed_universe,
                parsed_prediction_universes,
                is_start=is_start,
                owner_user_id=owner_user_id,
            )
        except (ValueError, PermissionError, MissingListingDateError) as exc:
            return _error_response(ErrorCode.INVALID_REQUEST, str(exc))
        parsed_universe = list(resolved.universe)
        parsed_prediction_universes = [dict(f) for f in resolved.prediction_universes]

    if not parsed_universe and not parsed_prediction_universes:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "universe must be a non-empty JSON array of instrument ids "
            "unless prediction_universes is non-empty",
        )
    body = EvalDispatchRequest(
        alpha_family=alpha_family,
        universe=parsed_universe,
        prediction_universes=parsed_prediction_universes,
        is_start=is_start,
        is_end=is_end,
        campaign_id=campaign_id,
        loop_num=loop_num,
        worldview_id=worldview_id,
        session_dir=session_dir,
        oos_start=oos_start,
        oos_end=oos_end,
        alpha_source_ref=alpha_source_ref,
        admission_phase=admission_phase,
        bar_frequency=bar_frequency,
        alpha_criteria=alpha_criteria,
        alpha_metric_source_refs=tuple(ref.strip() for ref in parsed_alpha_metric_source_refs),
        required_fields=list(required_fields or []),
        signal_transform=signal_transform,
        skip_is_eval=bool(skip_is_eval),
        reused_is_metrics=reused_is_metrics,
    ).to_payload()
    if user_id and user_id != _session_user_id():
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "user_id cannot be supplied by the caller; it is derived from session auth",
        )

    try:
        resp = _mcp_http_post(
            f"{base.rstrip('/')}/api/compute-eval/dispatch",
            json=body,
            headers=_session_auth_headers(),
            timeout=_COMPUTE_DISPATCH_HTTP_TIMEOUT_S,
        )
    except httpx.TimeoutException as exc:
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            "DISPATCH_TRANSPORT_TIMEOUT: compute-ic dispatch request timed out "
            f"after {_COMPUTE_DISPATCH_HTTP_TIMEOUT_S:.1f}s before a job_id was "
            f"confirmed: {exc}",
        )
    except httpx.HTTPError as exc:
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            f"DISPATCH_TRANSPORT_ERROR: compute-ic dispatch API error: {exc}",
        )

    if resp.status_code >= 400:
        detail = resp.text[:500]
        if resp.status_code == 504 and "DISPATCH_TRANSPORT_TIMEOUT" in detail:
            return _error_response(
                ErrorCode.API_UNAVAILABLE,
                f"DISPATCH_TRANSPORT_TIMEOUT: compute worker dispatch API returned 504: {detail}",
            )
        if resp.status_code == 502 and "DISPATCH_TRANSPORT_ERROR" in detail:
            return _error_response(
                ErrorCode.API_UNAVAILABLE,
                f"DISPATCH_TRANSPORT_ERROR: compute worker dispatch API returned 502: {detail}",
            )
        forwarded = parse_dispatch_rejection(_decode_dispatch_response_text(resp.text))
        if forwarded is not None:
            rejection_class, message = forwarded
            return _json_dispatch_error(message, rejection_class)
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            f"Compute worker dispatch API returned {resp.status_code}: {detail}",
        )

    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Compute worker dispatch API returned non-JSON response"
        )

    job_id = data.get("job_id")
    if not job_id:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Compute worker dispatch response missing job_id"
        )
    _record_compute_dispatch_event(
        campaign_id=campaign_id,
        job_id=str(job_id),
        alpha_family=alpha_family,
        loop_num=loop_num,
        is_start=is_start,
        is_end=is_end,
        oos_start=oos_start,
        oos_end=oos_end,
    )

    return ok_envelope(
        {
            "job_id": job_id,
            "status": data.get("status", "queued"),
            "message": f"Compute IC job {job_id} dispatched. Use poll_compute_job to track progress.",
        }
    )


# ---------------------------------------------------------------------------
# Tool: poll_compute_job  (ADR-021)
# ---------------------------------------------------------------------------


@_log_tool
def poll_compute_job(job_id: str) -> str:
    """Poll the status of a compute job dispatched via dispatch_eval (ADR-021).

    GETs the Rivus server status proxy, which performs ownership checks before
    querying the compute worker.
    """
    if not job_id:
        return _error_response(ErrorCode.INVALID_REQUEST, "job_id is required")

    server_base = _shim().get_internal_api_url()
    if not server_base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            "Compute job polling is not available right now. Please try again later.",
        )
    url = f"{server_base.rstrip('/')}/api/compute-jobs/{job_id}/status"
    headers = _session_auth_headers()

    try:
        resp = _mcp_http_get(
            url,
            headers=headers,
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error polling compute job: {exc}")

    if resp.status_code >= 400:
        detail = resp.text[:500]
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            f"Compute worker status API returned {resp.status_code}: {detail}",
        )

    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Compute worker status API returned non-JSON response"
        )

    return ok_envelope(
        {
            "job_id": job_id,
            "trace_id": data.get("trace_id"),
            "status": data.get("status", "unknown"),
            "result": data.get("result"),
            "error": data.get("error"),
            "batch_job_id": data.get("batch_job_id"),
            "log_group": data.get("log_group"),
            "log_stream": data.get("log_stream"),
            "log_tail": data.get("log_tail"),
            "failure_stage": data.get("failure_stage"),
            "failure_message": data.get("failure_message"),
        }
    )


# ---------------------------------------------------------------------------
# Tool: write_loop_proposals  (agent relay — Step 1 persistence)
# ---------------------------------------------------------------------------


_research_store: Any = None


def _research_job_store() -> Any:
    """Return a cached job store for campaign-meta reads on the hot relay path.

    Constructing ``RivusJobStore.from_env`` builds a new boto3 client and runs GSI
    validation, so it must NOT be recreated per ``write_loop_proposals`` call.
    Cached in a module-level singleton, mirroring ``campaign._campaign_job_store``.
    """
    global _research_store
    if _research_store is None:
        from rivus.config import load_config
        from rivus.job_store import build_job_store

        cfg = load_config()
        _research_store = build_job_store(
            table=cfg.rivus_dynamo_table,
            s3_bucket=cfg.rivus_s3_bucket,
            region=cfg.aws_region,
        )
    return _research_store


def _check_campaign_driver_session(campaign_id: str) -> Optional[str]:
    """Return a blocked-error JSON string when the caller does not hold the campaign driver lease.

    ADR-171: authorization is **driver-epoch membership**, never session-id
    identity. Every relay session created by a campaign-driver invocation is
    stamped with that invocation's ``driver_session_epoch``; the call is
    permitted iff the calling session's stamped epoch equals the campaign's
    currently stored epoch. Rotation (loop-boundary, retry, auto-resume) mints
    new session ids that carry the SAME epoch, so it is invisible here — which is
    what removes the whole class of "legitimate straggler fenced out by its own
    invocation's rotation" bugs the deleted two-slot session-id window tried and
    failed to cover.

    Refusals carry a producer-assigned :class:`CampaignWriteRejection` in the
    ADR-031 error envelope so consumers route on the typed value instead of
    matching prose (ADR-137/ADR-146):

    - ``SUPERSEDED_DRIVER`` — the caller IS a stamped relay session but its
      invocation lost the lease. It must stop immediately; ``resume_campaign`` is
      deliberately NOT suggested, because the relay is never the actor that
      should call it.
    - ``FOREIGN_SESSION`` — the caller carries no stamp at all (a chat session).
      ``resume_campaign`` IS the right advice here.

    The check is skipped (returns ``None``) when:
    - The campaign meta cannot be read (best-effort — do not block legitimate relay calls).
    - The campaign has no recorded ``driver_session_epoch`` (never dispatched, or
      pre-ADR-171 meta): nothing has claimed the lease, so there is nothing to fence.
    - The calling session_id is empty.

    Transport rationale for the empty-session_id ⇒ allow case: every accepted
    ``backend_type`` in ``SessionManager._create_backend`` — ``ClaudeSdkBackend`` (the
    default) and ``ClaudeCliBackend`` (opt-in local-dev only, ADR-095) — binds
    ``session_id`` into the tool-call context (``set_current_session_id``) before this
    function's caller (``write_loop_proposals``) ever runs, whether the call reaches it
    through ``ClaudeSdkBackend``'s in-process SDK MCP server
    (``build_rivus_sdk_action_bridge``) or ``ClaudeCliBackend``'s local-only stdio MCP
    server (``local_action_stdio_server.py``, added 2026-08-03 — this genuinely is a
    second, real transport that registers ``write_loop_proposals``, unlike when this
    docstring was first written). Both bind through the same
    ``action_runtime.invoke_rivus_action_text`` primitive, so the invariant this
    function relies on is unchanged: in production every real ``write_loop_proposals``
    call carries a bound session_id regardless of which of these two transports
    reached it. An empty session_id only occurs for callers outside both (standalone
    unit tests, direct Python invocation), where fail-open is the correct, safe
    behaviour.
    """
    calling_sid = _session_id()
    if not calling_sid:
        return None
    try:
        meta = _research_job_store().get_autoresearch_meta(campaign_id)
    except Exception as exc:  # noqa: BLE001 - meta read is best-effort; do not block relay
        logger.warning(
            "write_loop_proposals_driver_check_failed",
            extra={"campaign_id": campaign_id, "error": str(exc)},
        )
        return None
    if not isinstance(meta, dict):
        return None
    stored_epoch = meta.get(DRIVER_SESSION_EPOCH_FIELD)
    if stored_epoch is None:
        return None
    caller_epoch = relay_session_epoch(calling_sid)
    if caller_epoch is not None and caller_epoch == int(stored_epoch):
        return None
    if caller_epoch is not None:
        return _stage_error_response(
            "driver_session",
            "this relay session's driver lease was superseded by a newer campaign "
            "driver invocation; stop driving this campaign and exit",
            code=ErrorCode.INVALID_REQUEST,
            extra={
                "blocked": True,
                CAMPAIGN_WRITE_REJECTION_FIELD: CampaignWriteRejection.SUPERSEDED_DRIVER.value,
            },
        )
    return _stage_error_response(
        "driver_session",
        "campaign is driven by the agent-worker relay; "
        "to resume a stopped/failed campaign call resume_campaign",
        code=ErrorCode.INVALID_REQUEST,
        extra={
            "blocked": True,
            CAMPAIGN_WRITE_REJECTION_FIELD: CampaignWriteRejection.FOREIGN_SESSION.value,
        },
    )


def _check_campaign_ownership(campaign_id: str) -> Optional[str]:
    """Return a rejection JSON string when the calling session does not own campaign_id.

    Returns ``None`` when the call is permitted:
    - The calling session has no bound user_id (non-SDK caller — direct unit-test
      invocation). Same fail-open rationale as ``_check_campaign_driver_session``:
      ``rivus.agent.action_runtime.invoke_rivus_action_text`` binds session_user_id and
      session_id together for every real production tool call, so an empty
      session_user_id only occurs off that path.
    - The calling session is the internal research-relay identity
      (``_INTERNAL_RESEARCH_USER_PREFIXES``) SCOPED TO THIS CAMPAIGN — the relay's
      session user_id is a synthetic ``research_<campaign_id>`` token, not the real
      owner's id (see ``rivus.agent.dag_alpha`` / ``rivus.agent.campaign``). A relay
      bound to a DIFFERENT campaign is rejected; it used to be waved through.
    - The calling session's user_id matches the campaign's owning user_id.

    Delegates to the shared ``effective_owner_user_id`` chokepoint so relay
    identity obeys exactly one rule across every campaign-scoped path
    (``submit_user_code``, ``write_loop_proposals``, ``dispatch_eval``).
    """
    session_user_id = _session_user_id().strip()
    if not session_user_id:
        return None
    try:
        effective_owner_user_id(session_user_id, campaign_id)
    except PermissionError as exc:
        return _error_response(ErrorCode.OWNERSHIP_MISMATCH, str(exc))
    except ValueError as exc:
        return _error_response(ErrorCode.NOT_FOUND, str(exc))
    return None


def _campaign_meta_for_source_persistence(campaign_id: str) -> dict[str, Any]:
    meta = _research_job_store().get_autoresearch_meta(campaign_id)
    if not isinstance(meta, dict):
        raise CampaignContractError(f"campaign {campaign_id!r} was not found")
    user_id = str(meta.get("user_id") or "").strip()
    if not user_id:
        raise CampaignContractError(
            f"campaign {campaign_id!r} is missing owner user_id for source persistence"
        )
    return meta


def _persist_generated_proposal_source(
    *,
    campaign_id: str,
    loop_num: int,
    user_id: str,
    worldview_id: str | None,
    proposal: AlphaProposalContract,
) -> dict[str, Any]:
    from flow_framework.v3.features.alpha_family_validator import verified_alpha_required_fields
    from flow_framework.v3.paths import get_storage_backend
    from rivus.agent.alpha_family_code_normalization import ensure_alpha_family_import
    from rivus.agent.dag_alpha import _generated_alpha_rel_path
    from rivus.user_code_service import submit_user_code_version
    from rivus.user_storage import open_user_storage_backend

    payload = proposal.to_persisted_payload()
    if proposal.alpha_source_ref or not proposal.alpha_family_code:
        return payload
    normalized_source = ensure_alpha_family_import(proposal.alpha_family_code)
    required_fields, input_error = verified_alpha_required_fields(
        normalized_source,
        proposal.alpha_logic.inputs,
    )
    if input_error is not None:
        raise CampaignContractError(
            f"alpha_family_code failed input verification for {proposal.alpha_id}: {input_error}"
        )

    version = submit_user_code_version(
        user_id=user_id,
        artifact_type="alpha",
        artifact_id=proposal.alpha_id,
        source_code=normalized_source,
        rel_path=_generated_alpha_rel_path(campaign_id, loop_num, proposal.alpha_id),
        class_name=proposal.alpha_family_class,
        metadata_backend=open_user_storage_backend(user_id),
        object_backend=get_storage_backend(),
        campaign_id=campaign_id,
        loop_num=loop_num,
        worldview_id=worldview_id,
        commit_message=f"alpha: submit {proposal.alpha_id} for {campaign_id}",
        # ADR-195: an ALPHA source blob is not frequency-determined -- the
        # artifact-interface check ignores bar_frequency for this type and it is
        # not persisted, so resolving one here would only add a way to fail.
        bar_frequency=None,
    )
    payload.update(
        {
            "alpha_source_ref": version.source_ref,
            "source_ref": version.source_ref,
            "alpha_source_version_id": version.version_id,
            "source_version_id": version.version_id,
            "alpha_source_object_key": version.object_key,
            "source_object_key": version.object_key,
            "alpha_source_code_hash": version.code_hash,
            "code_hash": version.code_hash,
            "alpha_source_alpha_id": proposal.alpha_id,
            "required_fields": list(required_fields),
        }
    )
    return payload


def _persisted_proposal_payloads_with_source_refs(
    campaign_id: str,
    proposal_contract: LoopProposalsContract,
) -> list[dict[str, Any]]:
    if not any(
        proposal.alpha_family_code and not proposal.alpha_source_ref
        for proposal in proposal_contract.proposals
    ):
        return proposal_contract.persisted_payloads()
    meta = _campaign_meta_for_source_persistence(campaign_id)
    user_id = str(meta["user_id"])
    worldview_id = str(meta.get("worldview_id") or "") or None
    return [
        _persist_generated_proposal_source(
            campaign_id=campaign_id,
            loop_num=proposal_contract.loop_num,
            user_id=user_id,
            worldview_id=worldview_id,
            proposal=proposal,
        )
        for proposal in proposal_contract.proposals
    ]


@_log_tool
def write_loop_proposals(
    campaign_id: str,
    loop_num: int,
    proposals: list[dict[str, Any]],
) -> str:
    """Persist proposals for a campaign loop to DynamoDB so they appear in the UI.

    Call this immediately after generating proposals in Step 1, before dispatching
    IC evaluation jobs. Without this call, the research tab shows "No hypothesis
    data available".

    Args:
        campaign_id: Campaign identifier (e.g. "RC-momentum-c93f").
        loop_num: 1-indexed loop number.
        proposals: Native JSON array of proposal objects. Each must have:
            {"alpha_id": str, "title": str, "hypothesis": str,
             "alpha_family_module": str, "alpha_family_class": str,
             "implementation_plan": str,
             "alpha_logic": {
               "formula": str, "inputs": list[str], "transforms": list[str],
               "parameters": dict, "direction": str,
               "implementation_notes": str, "guards": list[str], "scope": str
             }}. Proposals whose ``alpha_family_module`` starts with
             ``agent_generated.`` must also include ``alpha_family_code`` or an
             already-persisted ``alpha_source_ref``.
    """
    blocked = _check_campaign_driver_session(campaign_id)
    if blocked is not None:
        return blocked

    ownership_blocked = _check_campaign_ownership(campaign_id)
    if ownership_blocked is not None:
        return ownership_blocked

    base = _shim().get_internal_api_url()
    if not base:
        return _error_response(ErrorCode.API_UNAVAILABLE, "Internal API unavailable")

    try:
        proposal_contract = LoopProposalsContract.from_tool_payload(
            loop_num=loop_num,
            proposals=proposals,
        )
    except CampaignContractError as exc:
        logger.warning(
            f"write_loop_proposals_contract_rejected: {exc}",
            extra={
                "campaign_id": campaign_id,
                "loop_num": loop_num,
                "error": str(exc),
            },
        )
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            f"alpha campaign proposal write rejected: {exc}",
        )

    # A proposal's own defect rejects that proposal, never the batch or the
    # campaign (RV-authoring-fault-isolation-b40e / ADR-196) -- report it
    # instead of silently dropping it, so the LLM can fix and resubmit just
    # that alpha_id on a later loop.
    rejected = [r.to_payload() for r in proposal_contract.rejections]
    if rejected:
        logger.warning(
            "write_loop_proposals_partial_rejection",
            extra={"campaign_id": campaign_id, "loop_num": loop_num, "rejected": rejected},
        )
    if not proposal_contract.proposals:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            f"alpha campaign proposal write rejected: every proposal in loop {loop_num} "
            f"failed authoring validation: {rejected}",
        )

    try:
        persisted_proposals = _persisted_proposal_payloads_with_source_refs(
            campaign_id,
            proposal_contract,
        )
    except (RuntimeError, ValueError, CampaignContractError) as exc:
        logger.warning(
            "write_loop_proposals_source_persistence_failed",
            extra={
                "campaign_id": campaign_id,
                "loop_num": loop_num,
                "error": str(exc),
            },
        )
        return _error_response(
            ErrorCode.INTERNAL_ERROR,
            f"alpha campaign source persistence failed: {exc}",
        )

    try:
        resp = _mcp_http_post(
            f"{base}/api/research/autoresearch/{campaign_id}/loops/{loop_num}/proposals",
            json={"proposals": persisted_proposals},
            headers=_session_auth_headers(),
            timeout=_CAMPAIGN_INTERNAL_HTTP_TIMEOUT_S,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error writing proposals: {exc}")

    if resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            f"API {resp.status_code}: {resp.text[:200]}",
        )

    try:
        payload = resp.json()
    except ValueError:
        payload = {}
    if isinstance(payload, dict) and payload.get("ok") is False:
        reason = payload.get("reason") or payload.get("error") or "proposal write rejected"
        extra: dict[str, Any] = {"campaign_id": campaign_id, "loop": loop_num}
        if payload.get("blocked"):
            extra["blocked"] = True
        # ADR-137: a producer-assigned disposition travels as structured data.
        # Forwarding is generic on purpose — before ADR-187 this branch dropped
        # every disposition the route supplied, so the only rejection class that
        # reached the agent typed was the driver gate's (stamped further up in
        # _check_campaign_driver_session). Any route that stamps the field now
        # gets it through, instead of the agent re-deriving intent from prose.
        raw_disposition = payload.get(CAMPAIGN_WRITE_REJECTION_FIELD)
        if isinstance(raw_disposition, str) and raw_disposition:
            extra[CAMPAIGN_WRITE_REJECTION_FIELD] = CampaignWriteRejection(raw_disposition).value
        repeated = payload.get("repeated_alpha_ids")
        if isinstance(repeated, list) and repeated:
            extra["repeated_alpha_ids"] = [str(item) for item in repeated]
        return _stage_error_response(
            "proposal_write",
            str(reason),
            code=ErrorCode.INVALID_REQUEST,
            extra=extra,
        )

    return ok_envelope(
        {
            "campaign_id": campaign_id,
            "loop": loop_num,
            "count": len(persisted_proposals),
            **({"rejected": rejected} if rejected else {}),
        }
    )


# ---------------------------------------------------------------------------
# Tool: resume_campaign  (chat-session resume path)
# ---------------------------------------------------------------------------


@_log_tool
def resume_campaign(campaign_id: str) -> str:
    """Resume a stopped/failed/interrupted alpha campaign under the supervised agent-worker relay.

    NEVER re-run campaign loops inside a chat session. Chat sessions emit no campaign
    heartbeats and the liveness watchdog will fail the campaign. This tool calls the
    server resume endpoint, which dispatches the supervised agent-worker relay
    (heartbeats + bounded auto-resume, PR #1862). Use this whenever the user asks to
    resume, restart, or continue an existing alpha-mining campaign.

    Args:
        campaign_id: The campaign identifier to resume (e.g. "RC-momentum-c93f").
    """
    if not campaign_id or not campaign_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "campaign_id is required")

    base = _shim().get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Rivus server is not available. Please try again later."
        )

    try:
        resp = _mcp_http_post(
            f"{base}/api/research/campaigns/{campaign_id.strip()}/resume",
            headers=_session_auth_headers(),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error resuming campaign: {exc}")

    if resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"Resume API returned {resp.status_code}: {resp.text[:500]}"
        )

    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(ErrorCode.API_UNAVAILABLE, "Resume API returned non-JSON response")

    if data.get("job_id") is None or data.get("status") is None:
        logger.warning(
            "resume_campaign_response_missing_fields",
            extra={
                "campaign_id": campaign_id,
                "has_job_id": data.get("job_id") is not None,
                "has_status": data.get("status") is not None,
            },
        )

    return ok_envelope(
        {
            "job_id": data.get("job_id", campaign_id),
            "campaign_status": data.get("status", "running"),
            "resumed_from": data.get("resumed_from", ""),
        }
    )


@_log_tool
def research_symbol_enrichment(symbol: str, asset_class: str = "stock") -> str:
    """Fetch live fundamental/alt-data enrichment for a symbol.

    Returns the ADR-031 success envelope with ``data`` (the enrichment
    sections) and ``adapters`` (per-adapter availability, see
    ``common.fundamental_data.adapter_status``). Never raises when vendor keys
    are absent: sections come back empty and the ``adapters`` reasons explain
    what is unconfigured.
    """
    if not symbol or not symbol.strip():
        return error_envelope(ErrorCode.INVALID_REQUEST, "symbol must be a non-empty string")
    try:
        from common.fundamental_data.enricher import EnrichmentService

        service = EnrichmentService()
        data = service.enrich(symbol.strip(), asset_class)
        adapters = [
            {
                "name": status.name,
                "enabled": status.enabled,
                "reason": status.reason,
                "configured": status.configured,
                "asset_classes": list(status.asset_classes),
            }
            for status in service.adapter_status()
        ]
        return ok_envelope({"data": data, "adapters": adapters})
    except Exception as exc:
        return error_envelope(ErrorCode.INTERNAL_ERROR, f"enrichment failed for {symbol}: {exc}")


@_log_tool
def data_adapters_status() -> str:
    """Report fundamental-data adapter availability (no network, no vendor imports).

    Returns the ADR-031 success envelope with ``adapters`` (per-adapter
    availability) and ``summary`` (counts of ready / missing-key /
    missing-dependency adapters). Uses only environment-variable presence and
    package importability checks, so it never touches the network and never
    requires vendor SDKs to be installed.
    """
    from common.fundamental_data.adapter_status import compute_adapter_statuses

    statuses = compute_adapter_statuses()
    adapters = [
        {
            "name": status.name,
            "enabled": status.enabled,
            "reason": status.reason,
            "configured": status.configured,
            "asset_classes": list(status.asset_classes),
        }
        for status in statuses
    ]
    summary = {
        "ready": sum(1 for status in statuses if status.enabled),
        "missing_key": sum(1 for status in statuses if not status.configured),
        "missing_dependency": sum(
            1 for status in statuses if status.configured and not status.enabled
        ),
    }
    logger.info(
        "data_adapter_availability ready=%d missing_key=%d missing_dependency=%d",
        summary["ready"],
        summary["missing_key"],
        summary["missing_dependency"],
    )
    return ok_envelope({"adapters": adapters, "summary": summary})
