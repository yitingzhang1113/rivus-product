"""PM-batch-worker-crash-a117: Batch runtime evidence survives the terminal write.

Ported from the monorepo's ``tests/rivus/test_backtest_reconcile.py``. That file's
``_reconcile_backtest_job`` integration tests need the private worker/fake-job-store
conftest harness, which this repo does not carry; the ported coverage here targets
the same contracts at the two seams Product owns — the terminal-payload builders in
``rivus.mcp.tools`` and the read-side projection in ``_build_backtest_entry``
(persistence without projection is invisible to ``get_backtest_job``).
"""

from typing import Any

import pytest

# rivus.server builds its ServerContext (DynamoDB config, then the vendored
# rivus_platform wheel's transitive imports) at module import time. The wheel
# is a macOS-arm64 build only (vendor/wheels/rivus_platform-*-macosx_*.whl) —
# it cannot install on CI's Linux runners, and rivus.server needs real
# RIVUS_BACKEND/RIVUS_DYNAMO_TABLE env config even where it can. Skip cleanly
# here rather than failing CI; run locally via `make test` (which sources
# rivus.env.validate first, same as this file needs) on a macOS dev machine.
rivus_server = pytest.importorskip(
    "rivus.server", reason="needs the macOS-only vendored rivus_platform wheel + env config"
)
rivus_mcp_tools = pytest.importorskip("rivus.mcp.tools", reason="needs botocore + full requirements.txt")

_backtest_terminal_updates = rivus_mcp_tools._backtest_terminal_updates
_compose_worker_failure_error = rivus_mcp_tools._compose_worker_failure_error
_runtime_observability_from_worker_record = rivus_mcp_tools._runtime_observability_from_worker_record
_build_backtest_entry = rivus_server._build_backtest_entry


def _container_exit_runtime_observability() -> dict[str, Any]:
    """Sanitizable Batch payload matching AwsBatchRegistry._to_record."""
    return {
        "runtime": "batch",
        "durable_status": "failed",
        "lifecycle": "failed",
        "batch_job_id": "a1b2c3d4e5f6789012345678901234ab",
        "timestamps": {
            "created_at": "2026-08-21T06:00:00.000000Z",
            "started_at": "2026-08-21T06:01:00.000000Z",
            "finished_at": "2026-08-21T06:10:00.000000Z",
        },
        "startup_stage": "runtime_failed",
        "terminal_error": "runtime_failed",
        "diagnostic_summary": "AWS Batch job failed after start.",
        "attempts": [
            {
                "batch_job_id": "a1b2c3d4e5f6789012345678901234ab",
                "attempt_index": 0,
                "lifecycle": "failed",
                "started_at": "2026-08-21T06:01:00.000000Z",
                "finished_at": "2026-08-21T06:10:00.000000Z",
                "exit_code": 1,
                "terminal_error": "runtime_failed",
                "diagnostic_summary": "AWS Batch job failed after start.",
                "log_stream": ("rivus-backtest-highmem/default/c2384864a19e4a9fbe2b0bf9a739dab6"),
            }
        ],
    }


def test_runtime_observability_from_worker_record_sanitizes_batch_evidence():
    obs = _runtime_observability_from_worker_record(
        {"runtime_observability": _container_exit_runtime_observability()}
    )
    assert obs is not None
    assert obs["batch_job_id"] == "a1b2c3d4e5f6789012345678901234ab"
    assert obs["attempts"][0]["log_stream"] == (
        "rivus-backtest-highmem/default/c2384864a19e4a9fbe2b0bf9a739dab6"
    )
    assert obs["terminal_error"] == "runtime_failed"


def test_runtime_observability_absent_or_unsanitizable_is_none():
    assert _runtime_observability_from_worker_record(None) is None
    assert _runtime_observability_from_worker_record({}) is None
    assert _runtime_observability_from_worker_record({"runtime_observability": "x"}) is None
    # An empty payload sanitizes to runtime="unavailable", which is not evidence.
    assert _runtime_observability_from_worker_record({"runtime_observability": {}}) is None


def test_terminal_updates_carries_runtime_observability_and_omits_when_none():
    obs = _runtime_observability_from_worker_record(
        {"runtime_observability": _container_exit_runtime_observability()}
    )
    updates = _backtest_terminal_updates(
        final_status="failed",
        result=None,
        error="boom",
        finished_at="2026-08-21T06:10:00+00:00",
        checkpoint_fields={"checkpoint": 3},
        runtime_observability=obs,
        extra={"active_attempt_job_id": None},
    )
    assert updates["status"] == "failed"
    assert updates["error"] == "boom"
    assert updates["finished_at"] == "2026-08-21T06:10:00+00:00"
    assert updates["checkpoint"] == 3
    assert updates["active_attempt_job_id"] is None
    assert updates["runtime_observability"] == obs

    bare = _backtest_terminal_updates(
        final_status="completed",
        result={"sharpe_ratio": 1.5},
        error=None,
        finished_at="2026-08-21T06:10:00+00:00",
    )
    assert "runtime_observability" not in bare
    assert bare["result"] == {"sharpe_ratio": 1.5}
    assert bare["error"] is None


def test_compose_worker_failure_error_keeps_batch_reason_and_log_tail():
    """Batch reason AND Python traceback both survive.

    The previous ``tail or batch_reason`` composition dropped the container
    reason whenever a log tail existed, so operators only saw one side.
    """
    traceback = (
        "independent backtest batch window ended with open positions "
        "(flat-at-boundary invariant violated) "
        "polymarket:btc-updown-15m-1757936700"
    )
    error = _compose_worker_failure_error(
        "failed",
        1,
        {"error": "Essential container in task exited"},
        traceback,
    )
    assert error == (
        "Worker reported 'failed' (exit_code=1)\n"
        "Essential container in task exited\n" + traceback
    )


def test_compose_worker_failure_error_dedupes_and_tolerates_missing_sides():
    assert _compose_worker_failure_error("failed", 137, {}, "") == (
        "Worker reported 'failed' (exit_code=137)"
    )
    assert _compose_worker_failure_error("failed", 1, {"error": "OOM"}, "") == (
        "Worker reported 'failed' (exit_code=1)\nOOM"
    )
    assert _compose_worker_failure_error("failed", 1, {}, "Traceback: boom") == (
        "Worker reported 'failed' (exit_code=1)\nTraceback: boom"
    )
    # Identical reason and tail are not repeated.
    assert _compose_worker_failure_error("failed", 1, {"error": "OOM"}, "OOM") == (
        "Worker reported 'failed' (exit_code=1)\nOOM"
    )


def test_build_backtest_entry_projects_runtime_observability():
    """get_backtest_job is an allowlist; persistence without projection is invisible."""
    entry = _build_backtest_entry(
        {
            "job_id": "91554d0c-c01-deadbeef",
            "strategy_id": "rolling_btc_rich_side_fixed_entry_090_stoploss_075",
            "status": "failed",
            "error": "Worker reported 'failed' (exit_code=1)\nEssential container in task exited",
            "runtime_observability": _container_exit_runtime_observability(),
        }
    )
    assert entry["runtime_observability"]["batch_job_id"] == ("a1b2c3d4e5f6789012345678901234ab")
    assert entry["runtime_observability"]["attempts"][0]["log_stream"].startswith(
        "rivus-backtest-highmem/"
    )

    bare = _build_backtest_entry({"job_id": "x", "strategy_id": "s", "status": "queued"})
    assert "runtime_observability" not in bare
