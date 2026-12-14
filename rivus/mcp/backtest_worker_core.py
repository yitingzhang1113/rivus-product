from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Optional

from flow_framework.v3.cli.deprecation import CLI_DEPRECATION_ENV
from flow_framework.v3.engine.price_domain import PriceDomain

_BACKTEST_TIMEOUT_SECONDS = 3600.0
_MAX_LOG_LINES = 5000


# ---------------------------------------------------------------------------
# Backtest engine-param contract (replaces the removed BACKTEST_CONFIG_DEFAULTS).
#
# Every backtest launcher must compose a config that carries these engine fields
# EXPLICITLY; a builder that receives one missing any of them fails loud
# (:func:`require_backtest_engine_fields`) rather than silently substituting a
# default. There is exactly one explicit path per field:
#   * ``bar_frequencies`` / ``primary_frequency`` — from ``config_overrides`` or
#     the resolved worldview's ``bar_frequency``;
#   * ``fees_bps`` — from ``config_overrides`` or the worldview's
#     ``fee_taker_bps``;
#   * ``slippage_bps`` / ``max_historical_bars`` / ``limit_order_ttl_bars`` —
#     engine-calibrated ``SimulatedAdapter`` params with no strategy/worldview
#     source, so they are injected EXPLICITLY by each launcher via
#     :func:`launcher_engine_overrides` (the single literal source below), never
#     silently defaulted inside a builder.
# ---------------------------------------------------------------------------

# Engine-calibrated SimulatedAdapter parameters. These are properties of the
# backtest engine, not of a strategy or worldview, so no worldview/variant record
# carries them. They are the SINGLE explicit source every launcher references
# when composing ``config_overrides``.
DEFAULT_SLIPPAGE_BPS: float = 5.0
DEFAULT_MAX_HISTORICAL_BARS: int = 1000
DEFAULT_LIMIT_ORDER_TTL_BARS: int = 4

# Venue-neutral taker-cost calibration used only when neither the launch request
# nor the resolved worldview supplies a cost model. Named single source (replaces
# the old ``BACKTEST_CONFIG_DEFAULTS["fees_bps"] = 5``); worldview ``fee_taker_bps``
# and an explicit request ``fees_bps`` both take precedence over it in the builder.
DEFAULT_FEES_BPS: float = 5.0

# Backtest engine fields that must be present (explicitly supplied) before a
# config reaches ``V3Config`` — the loud-failure contract that replaces the old
# silent ``setdefault`` loop.
REQUIRED_BACKTEST_ENGINE_FIELDS: tuple[str, ...] = (
    "bar_frequencies",
    "primary_frequency",
    "fees_bps",
    "slippage_bps",
    "max_historical_bars",
    "limit_order_ttl_bars",
)


def launcher_engine_overrides() -> dict[str, Any]:
    """Return the engine-param overrides every backtest launcher injects explicitly.

    These three fields have no strategy/worldview source, so each launcher adds
    them to ``config_overrides`` from this single named source. A caller-supplied
    value in the launch request still wins (launchers merge the request's
    overrides on top). This is NOT a silent default: it is applied at the launch
    boundary, visibly, and a builder that never receives them fails loud.
    """
    return {
        "slippage_bps": DEFAULT_SLIPPAGE_BPS,
        "max_historical_bars": DEFAULT_MAX_HISTORICAL_BARS,
        "limit_order_ttl_bars": DEFAULT_LIMIT_ORDER_TTL_BARS,
    }


def apply_worldview_backtest_params(
    config: dict[str, Any], worldview_detail: Optional[Mapping[str, Any]]
) -> None:
    """Fill worldview-derived backtest params into ``config`` in place.

    ``fee_taker_bps`` -> ``fees_bps`` (so a 2% Polymarket contract does not
    backtest at 0.05% crypto-perp costs). ``fee_maker_bps`` -> ``fees_maker_bps``
    on the same terms, so a venue with a genuine maker/taker split (e.g. a
    prediction market with free limit fills) actually reaches the simulator
    instead of silently falling back to the flat taker rate. A request value
    already in ``config`` always wins (never overwritten); the venue-neutral
    ``DEFAULT_FEES_BPS`` fallback is applied by the caller when neither request
    nor worldview supplies a fee.

    When the worldview declares ``polymarket_data_source`` (``live`` or ``rivus``),
    that value is copied unless the launch request already set it. Rolling BTC
    research strategies default to ``rivus`` (in-house durable trade bars).

    FREQUENCY is deliberately NOT handled here: it has a single canonical
    resolver, ``rivus.strategy_registry_service.resolve_backtest_frequency``
    (config_overrides -> variant param_overrides -> worldview bar_frequency,
    failing loud). Keeping frequency out of this helper guarantees one frequency
    path across every dispatch builder (RV-backtest-freq-f45d).
    """
    if worldview_detail:
        # ADR-065: a worldview that selects a pluggable fee model resolves into
        # config["fee_model"] INSTEAD OF the flat fees_bps/fees_maker_bps fields.
        # A caller-supplied fee_model or fees_bps in the launch request still
        # wins (never overwritten). When fee_model_kind is absent, the existing
        # flat-bps resolution path is unchanged.
        wv_fee_model_kind = worldview_detail.get("fee_model_kind")
        if wv_fee_model_kind is not None and "fee_model" not in config and "fees_bps" not in config:
            fee_taker_rate = worldview_detail.get("fee_taker_rate")
            if fee_taker_rate is None:
                raise ValueError(
                    "worldview declares fee_model_kind but no fee_taker_rate; "
                    "a pluggable fee model requires an explicit taker rate"
                )
            config["fee_model"] = {
                "kind": str(wv_fee_model_kind),
                "taker_rate": float(fee_taker_rate),
                "maker_rate": float(worldview_detail.get("fee_maker_rate") or 0.0),
                "maker_rebate_rate": float(worldview_detail.get("fee_maker_rebate_rate") or 0.0),
            }
        elif wv_fee_model_kind is None:
            fee_taker_bps = worldview_detail.get("fee_taker_bps")
            if "fees_bps" not in config and fee_taker_bps is not None:
                config["fees_bps"] = float(fee_taker_bps)
            fee_maker_bps = worldview_detail.get("fee_maker_bps")
            if "fees_maker_bps" not in config and fee_maker_bps is not None:
                config["fees_maker_bps"] = float(fee_maker_bps)
        if "polymarket_data_source" not in config:
            wv_source = worldview_detail.get("polymarket_data_source")
            if wv_source is not None:
                config["polymarket_data_source"] = wv_source
        # ADR-118: a worldview that opts into a venue price-domain admission gate
        # resolves into config["price_domain"]. Explicitly NOT derived from
        # fee_model_kind (ADR-033 precedent) -- its own independent selector. A
        # caller-supplied price_domain in the launch request always wins (never
        # overwritten); absent price_domain_kind leaves config untouched
        # (unbounded, today's existing behavior).
        wv_price_domain_kind = worldview_detail.get("price_domain_kind")
        if wv_price_domain_kind is not None and "price_domain" not in config:
            if wv_price_domain_kind == "probability_scaled":
                config["price_domain"] = PriceDomain.probability_scaled().to_dict()
            else:
                raise ValueError(f"unknown price_domain_kind: {wv_price_domain_kind!r}")
    if "polymarket_data_source" not in config:
        strategy_name = str(config.get("strategy_name") or "")
        if strategy_name.startswith("rolling_btc"):
            config["polymarket_data_source"] = "rivus"
    if "polymarket_dense_bars" not in config and config.get("mode") == "backtest":
        config["polymarket_dense_bars"] = True


def require_backtest_engine_fields(config: Mapping[str, Any]) -> None:
    """Fail loud, naming any required backtest engine field the launcher omitted.

    Replaces the silent ``BACKTEST_CONFIG_DEFAULTS`` ``setdefault`` loop: rather
    than substitute a hidden default, a config that reaches a builder without one
    of :data:`REQUIRED_BACKTEST_ENGINE_FIELDS` raises with the exact missing
    field(s) so the offending launcher is fixed, not masked.
    """
    missing = [
        name
        for name in REQUIRED_BACKTEST_ENGINE_FIELDS
        if config.get(name) is None or (name == "bar_frequencies" and not config.get(name))
    ]
    if missing:
        raise ValueError(
            "backtest config is missing required engine field(s) "
            f"{missing}: every backtest launcher must supply these explicitly "
            "(from config_overrides, the worldview record's bar_frequency / "
            "fee_taker_bps, or launcher_engine_overrides()). The silent "
            "BACKTEST_CONFIG_DEFAULTS that previously masked missing values has "
            "been removed."
        )


def _current_iso_time() -> str:
    return datetime.now(timezone.utc).isoformat()


_JOB_RECORD_FIELD_NAMES = {
    "job_id",
    "job_type",
    "strategy_id",
    "strategy_name",
    "universe",
    "start_date",
    "end_date",
    "initial_capital",
    "config_overrides",
    "worldview_id",
    "variant_id",
    "status",
    "created_at",
    "result",
    "logs",
    "user_id",
    "error",
    "pid",
    "finished_at",
    "result_key",
}


@dataclass
class BacktestJobRecord:
    job_id: str
    strategy_id: str
    start_date: str
    end_date: str
    initial_capital: float
    config_overrides: dict[str, Any]
    status: str = "queued"
    created_at: str = field(default_factory=_current_iso_time)
    result: Optional[dict[str, Any]] = None
    logs: list[str] = field(default_factory=list)
    user_id: Optional[str] = None
    job_type: str = "backtest"
    strategy_name: Optional[str] = None
    universe: list[str] = field(default_factory=list)
    worldview_id: Optional[str] = None
    variant_id: Optional[str] = None
    error: Optional[str] = None
    pid: Optional[int] = None
    finished_at: Optional[str] = None
    result_key: Optional[str] = None
    _extra_fields: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "BacktestJobRecord":
        raw_overrides = data.get("config_overrides")
        if not isinstance(raw_overrides, Mapping):
            # RV-backtest-overrides-fail-loud-ede8: every record written by
            # ``to_dict`` carries config_overrides. A missing or malformed
            # override map means the job's caller-supplied configuration was
            # lost — silently substituting "{}" would run a backtest the
            # caller did not ask for, so fail loud instead.
            raise ValueError(
                f"backtest job {str(data.get('job_id', '<unknown>'))!r} is missing "
                "its config_overrides map — refusing to reconstruct the job "
                "without the caller's overrides (silent fallback would drop "
                "job configuration)."
            )
        extras = {key: value for key, value in data.items() if key not in _JOB_RECORD_FIELD_NAMES}
        return cls(
            job_id=str(data["job_id"]),
            strategy_id=str(data["strategy_id"]),
            start_date=str(data["start_date"]),
            end_date=str(data["end_date"]),
            initial_capital=float(data["initial_capital"]),
            config_overrides=dict(raw_overrides),
            status=str(data.get("status", "queued")),
            created_at=str(data.get("created_at", _current_iso_time())),
            result=data.get("result"),
            logs=list(data.get("logs", [])),
            user_id=data.get("user_id"),
            job_type=str(data.get("job_type", "backtest")),
            strategy_name=data.get("strategy_name"),
            universe=list(data.get("universe", [])),
            worldview_id=data.get("worldview_id"),
            variant_id=data.get("variant_id"),
            error=data.get("error"),
            pid=data.get("pid"),
            finished_at=data.get("finished_at"),
            result_key=data.get("result_key"),
            _extra_fields=extras,
        )

    def to_dict(self) -> dict[str, Any]:
        def _copy_value(value: Any) -> Any:
            if isinstance(value, dict):
                return dict(value)
            if isinstance(value, list):
                return list(value)
            return value

        payload = {
            "job_id": self.job_id,
            "job_type": self.job_type,
            "strategy_id": self.strategy_id,
            "strategy_name": self.strategy_name,
            "universe": _copy_value(self.universe),
            "start_date": self.start_date,
            "end_date": self.end_date,
            "initial_capital": self.initial_capital,
            "config_overrides": _copy_value(self.config_overrides),
            "worldview_id": self.worldview_id,
            "variant_id": self.variant_id,
            "status": self.status,
            "created_at": self.created_at,
            "result": _copy_value(self.result),
            "logs": _copy_value(self.logs),
            "user_id": self.user_id,
            "error": self.error,
            "pid": self.pid,
            "finished_at": self.finished_at,
            "result_key": self.result_key,
        }
        for key, value in self._extra_fields.items():
            payload[key] = _copy_value(value)
        return payload


@dataclass(frozen=True)
class BacktestResultRecord:
    result: Optional[dict[str, Any]]
    error: Optional[str] = None
    result_key: Optional[str] = None


def build_backtest_job_record(
    *,
    job_id: str,
    strategy_id: str,
    start_date: str,
    end_date: str,
    initial_capital: float,
    overrides: dict[str, Any],
    user_id: Optional[str],
    strategy_name: Optional[str] = None,
    universe: Optional[list[str]] = None,
    worldview_id: Optional[str] = None,
    variant_id: Optional[str] = None,
    extra_fields: Optional[dict[str, Any]] = None,
) -> BacktestJobRecord:
    """Build the canonical queued backtest job record."""
    return BacktestJobRecord(
        job_id=job_id,
        strategy_id=strategy_id,
        start_date=start_date,
        end_date=end_date,
        initial_capital=initial_capital,
        config_overrides=overrides,
        user_id=user_id,
        strategy_name=strategy_name,
        universe=universe or [],
        worldview_id=worldview_id,
        variant_id=variant_id,
        _extra_fields=extra_fields or {},
    )


def read_last_strategy_backtest_result(
    owner_user_id: str,
    strategy_id: str,
) -> BacktestResultRecord:
    """Read the latest backtest result from the owner-scoped result store.

    ``result`` delegates to :func:`project_backtest_result_summary` (ADR-122)
    so this reader shares the single summary→result projection with every
    other caller instead of hand-copying a subset of its fields.
    """
    from flow_framework.v3.paths import get_backtest_result_store
    from rivus.backtest_result_projection_adapter import project_backtest_result_summary

    entry = get_backtest_result_store(user_id=owner_user_id).latest_for_strategy(strategy_id)
    if entry is None:
        return BacktestResultRecord(
            result=None,
            error=f"No backtest results found for strategy '{strategy_id}'",
            result_key=None,
        )

    result = project_backtest_result_summary(entry)
    if result is None:
        return BacktestResultRecord(
            result=None,
            error=(
                f"backtest summary for strategy '{strategy_id}' is neither a valid "
                f"P&L summary (missing 'sharpe_ratio') nor an alpha-only summary "
                f"(missing IC fields)"
            ),
            result_key=None,
        )

    return BacktestResultRecord(
        result=result,
        error=None,
        result_key=entry.get("result_key"),
    )


def run_backtest_worker(
    *,
    job_id: str,
    backtest_jobs: dict[str, Any],
    persist_backtest_job: Callable[[str, dict[str, Any]], None],
    config_builder: Callable[[BacktestJobRecord, str], dict[str, Any]],
    read_result: Callable[[BacktestJobRecord, str], BacktestResultRecord],
    repo_root: str,
    python_executable: str,
    popen: Callable[..., subprocess.Popen],
    tempdir_factory: Callable[[], str] = tempfile.mkdtemp,
    env_builder: Optional[
        Callable[[BacktestJobRecord, str, dict[str, str]], dict[str, str] | None]
    ] = None,
    timeout_seconds: float = _BACKTEST_TIMEOUT_SECONDS,
    max_log_lines: int = _MAX_LOG_LINES,
    owner_user_id_field: str = "user_id",
) -> None:
    """Shared implementation for backtest subprocess workers.

    The caller provides the strategy-specific config builder and result reader so
    research and MCP entrypoints can keep their own defaults while sharing this
    execution spine.
    """
    tmpdir = tempdir_factory()

    try:
        raw_job = backtest_jobs[job_id]
        job = (
            raw_job
            if isinstance(raw_job, BacktestJobRecord)
            else BacktestJobRecord.from_mapping(raw_job)
        )
        job.status = "running"
        backtest_jobs[job_id] = job.to_dict()
        persist_backtest_job(job_id, job.to_dict())

        owner_user_id = getattr(job, owner_user_id_field)
        if not owner_user_id:
            raise ValueError(
                "backtest job has no owning user_id — the user-less 'system' "
                "result partition has been removed (ADR-025); a backtest must be "
                "dispatched by an authenticated user"
            )

        config = config_builder(job, owner_user_id)
        config_path = os.path.join(tmpdir, "config.json")
        with open(config_path, "w") as f:
            json.dump(config, f)

        # Run through a tiny runtime shim instead of the removed
        # ``python -m flow_framework.v3 --config`` path. The v3 CLI now only
        # supports direct strategy execution via in-memory config, and backtests are
        # dispatched through ``_run_backtest_direct`` in modern worker flows.
        runtime = (
            "import json,sys,traceback;\n"
            "from flow_framework.v3.config import ConfigValidationError, V3Config;\n"
            "from flow_framework.v3.runner import RunnerError, V3Runner;\n"
            "\n"
            "def _run(path):\n"
            "    with open(path, 'r', encoding='utf-8') as f:\n"
            "        cfg = json.load(f)\n"
            "    try:\n"
            "        config = V3Config.from_dict(cfg)\n"
            "        config.validate()\n"
            "        V3Runner(config).run()\n"
            "        return 0\n"
            "    except (ConfigValidationError, RunnerError) as exc:\n"
            "        print(exc)\n"
            "        return 1\n"
            "    except Exception:\n"
            "        traceback.print_exc()\n"
            "        return 1\n"
            "\n"
            "raise SystemExit(_run(sys.argv[1]))\n"
        )

        env = {
            **os.environ,
            "PYTHONPATH": repo_root,
            "RIVUS_DATA_ROOT": os.environ.get("RIVUS_DATA_ROOT", "/data"),
            CLI_DEPRECATION_ENV: "1",
        }
        if env_builder is not None:
            env_updates = env_builder(job, owner_user_id, env)
            if env_updates:
                env.update(env_updates)

        # ADR-100: ``job.pid`` is written to the backtest job store below, and
        # ``server._cancel_job`` signals that pid's PROCESS GROUP. This worker
        # runs on a thread inside the FastAPI server process, so without
        # ``start_new_session=True`` the child would inherit the server's own
        # process group and the recorded pid would resolve back to it — the
        # exact self-signal ADR-100's guard now refuses (leaving cancel broken
        # with ``OwnProcessGroupError``). A dedicated session satisfies the
        # invariant by construction, so cancelling reaches the backtest and its
        # descendants only. Same precedent as
        # ``rivus.worker.subprocess_sandbox.run_bounded_child`` (used by
        # ``bounded_alpha_eval`` / ``bounded_strategy_backtest``) and
        # ``server._reattach_ml_worker``.
        proc = popen(
            [python_executable, "-c", runtime, config_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            bufsize=1,
            text=True,
            start_new_session=True,
        )
        raw_pid = proc.pid
        try:
            if raw_pid is None:
                job.pid = None
            elif isinstance(raw_pid, int):
                job.pid = raw_pid
            else:
                job.pid = int(raw_pid)
        except (TypeError, ValueError):
            job.pid = None
        backtest_jobs[job_id] = job.to_dict()

        assert proc.stdout is not None
        for line in iter(proc.stdout.readline, ""):
            stripped = line.rstrip("\\n")
            job.logs.append(stripped)
            if len(job.logs) > max_log_lines:
                del job.logs[: len(job.logs) - max_log_lines]
        proc.stdout.close()
        returncode = proc.wait(timeout=timeout_seconds)

        if returncode == 0:
            result_record = read_result(job, owner_user_id)
            if result_record.result is not None:
                job.result = result_record.result
                job.status = "completed"
                if result_record.result_key is not None:
                    job.result_key = result_record.result_key
            else:
                job.status = "failed"
                job.error = result_record.error or "Backtest finished without a result"
        else:
            job.status = "failed"
            tail = "\n".join(job.logs[-40:]) if job.logs else ""
            job.error = tail[-2000:] if tail else f"Process exited with code {returncode}"
        backtest_jobs[job_id] = job.to_dict()

    except Exception as exc:
        try:
            raw_job = backtest_jobs[job_id]
            job = (
                raw_job
                if isinstance(raw_job, BacktestJobRecord)
                else BacktestJobRecord.from_mapping(raw_job)
            )
            job.status = "failed"
            job.error = str(exc)[:2000]
            backtest_jobs[job_id] = job.to_dict()
        except Exception:
            pass

    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        finished_at = _current_iso_time()
        try:
            raw_job = backtest_jobs[job_id]
            job = (
                raw_job
                if isinstance(raw_job, BacktestJobRecord)
                else BacktestJobRecord.from_mapping(raw_job)
            )
            job.finished_at = finished_at
            backtest_jobs[job_id] = job.to_dict()
        except KeyError:
            pass
