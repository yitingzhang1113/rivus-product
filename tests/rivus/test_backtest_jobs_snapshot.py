"""Regression tests for the ``_backtest_jobs`` read/write race.

``_backtest_jobs`` is a process-global ``_PersistingDict`` (one copy in
``rivus.mcp.tools``, a second in ``rivus.mcp.tools_base``) that
request-handling threads insert into and delete from with no lock. Every
iterating read therefore has to run against a snapshot; iterating the live
dict raises ``RuntimeError: dictionary changed size during iteration`` the
moment a writer lands mid-loop.

Each concurrency test here is paired with a negative control that runs the
identical load against the pre-fix shape (raw ``.items()`` iteration) and
asserts it *does* raise -- a race test that cannot fail is not a race test.
"""

from __future__ import annotations

import importlib
import sys
import threading
from types import ModuleType
from typing import Any, Callable, Dict, List

import pytest

# rivus.server and rivus.mcp.tools both import rivus.worker.runtime_observability
# (and other rivus.worker.*/rivus.agent.* modules) at module level, which ship
# only inside the vendored rivus_platform wheel (macOS-arm64 build only — see
# vendor/wheels/). It can't install on CI's Linux runners. Skip cleanly here
# rather than failing CI collection; run locally on a macOS dev machine with
# the wheel installed (`make setup`).
mcp_tools = pytest.importorskip(
    "rivus.mcp.tools", reason="needs the macOS-only vendored rivus_platform wheel"
)
server = pytest.importorskip(
    "rivus.server", reason="needs the macOS-only vendored rivus_platform wheel"
)

# Enough resident entries that a reader's Python-level loop spans many
# bytecode boundaries, so a concurrent size change is observed rather than
# missed by luck. Kept small enough that the whole module runs in ~1s.
_RESIDENT_JOBS = 1000
_READ_ROUNDS = 60
_CHURN_KEY = "churn-job"


class _StubJobStore:
    """Stands in for RivusJobStore so ``__delitem__`` does no store round trip."""

    def delete_backtest_job(self, job_id: str) -> None:
        return None


def _install_isolated_jobs(module: ModuleType, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Swap ``module._backtest_jobs`` for a fresh, non-persisting instance.

    The replacement is a real ``_PersistingDict`` so the write path under test
    is the production one; only its two side effects (store write-through and
    cache invalidation) are stubbed, per the "no real disk I/O per write"
    requirement.
    """
    monkeypatch.setattr(module, "_persist_backtest_job", lambda job_id, job: None)
    monkeypatch.setattr(module, "_invalidate_backtest_job_views", lambda: None)
    monkeypatch.setattr(module, "_get_backtest_job_store", _StubJobStore)

    jobs = module._PersistingDict()
    for i in range(_RESIDENT_JOBS):
        jobs[f"resident-{i}"] = {"status": "running", "strategy_id": f"strat-{i}"}
    monkeypatch.setattr(module, "_backtest_jobs", jobs)
    return jobs


def _run_under_churn(jobs: Any, read_once: Callable[[], None], rounds: int) -> None:
    """Call ``read_once`` ``rounds`` times while a writer thread changes size.

    Re-raises whatever the reader raised, so a caller can assert on it. The
    writer's own failures are surfaced too -- a writer that died early would
    make a passing reader meaningless.
    """
    # A resident-1000-item dict iteration can complete inside one GIL hold,
    # so the churn writer would never interleave and the negative control
    # could never observe the race it exists to prove. A microsecond switch
    # interval forces the interpreter to hand the GIL to the writer between
    # iterator steps, making the race deterministic.
    previous_switch_interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    stop = threading.Event()
    writer_failures: List[BaseException] = []

    def _churn() -> None:
        try:
            while not stop.is_set():
                jobs[_CHURN_KEY] = {"status": "running", "strategy_id": "churn"}
                del jobs[_CHURN_KEY]
        except BaseException as exc:  # noqa: BLE001 - reported to the main thread
            writer_failures.append(exc)

    writer = threading.Thread(target=_churn, name="backtest-jobs-churn", daemon=True)
    writer.start()
    try:
        for _ in range(rounds):
            read_once()
    finally:
        stop.set()
        writer.join(timeout=10)
        sys.setswitchinterval(previous_switch_interval)
        assert not writer.is_alive(), "churn writer thread did not stop"

    assert not writer_failures, f"churn writer failed: {writer_failures[0]!r}"


def _raw_iteration_reader(jobs: Any) -> Callable[[], None]:
    """The pre-fix read shape: iterate the live dict directly."""

    def _read() -> None:
        for _job_id, job in jobs.items():
            if job.get("status") == "running":
                continue

    return _read


# ---------------------------------------------------------------------------
# Accessor contract
# ---------------------------------------------------------------------------


@pytest.fixture(params=["rivus.mcp.tools", "rivus.mcp.tools_base"])
def jobs_module(request: pytest.FixtureRequest) -> ModuleType:
    """Both modules own a separate ``_backtest_jobs``; both need the accessor."""
    return importlib.import_module(request.param)


@pytest.fixture
def isolated_jobs(jobs_module: ModuleType, monkeypatch: pytest.MonkeyPatch) -> Any:
    return _install_isolated_jobs(jobs_module, monkeypatch)


def test_snapshot_is_a_fresh_shallow_plain_dict(jobs_module: ModuleType, isolated_jobs: Any):
    """The snapshot copies top-level keys and shares the nested job dicts."""
    snapshot = jobs_module.snapshot_backtest_jobs()

    assert type(snapshot) is dict, "snapshot must be a plain dict, not the live _PersistingDict"
    assert snapshot is not isolated_jobs
    assert snapshot == dict(isolated_jobs)
    assert len(snapshot) == _RESIDENT_JOBS
    assert snapshot["resident-7"] == {"status": "running", "strategy_id": "strat-7"}
    # Shallow: the nested dicts are the live objects, not copies.
    assert snapshot["resident-7"] is isolated_jobs["resident-7"]


def test_snapshot_is_not_cached_and_tracks_later_writes(
    jobs_module: ModuleType, isolated_jobs: Any
):
    """Every call returns a new object reflecting the dict as it is *now*."""
    first = jobs_module.snapshot_backtest_jobs()
    second = jobs_module.snapshot_backtest_jobs()
    assert first is not second, "accessor must not memoize or cache its result"

    isolated_jobs["added-later"] = {"status": "queued", "strategy_id": "later"}
    third = jobs_module.snapshot_backtest_jobs()

    assert "added-later" not in first
    assert third["added-later"] == {"status": "queued", "strategy_id": "later"}
    assert len(third) == len(first) + 1


def test_mutating_the_snapshot_does_not_mutate_the_live_dict(
    jobs_module: ModuleType, isolated_jobs: Any
):
    snapshot = jobs_module.snapshot_backtest_jobs()
    del snapshot["resident-0"]
    snapshot["only-in-snapshot"] = {"status": "running"}

    assert "resident-0" in isolated_jobs
    assert "only-in-snapshot" not in isolated_jobs
    assert len(isolated_jobs) == _RESIDENT_JOBS


def test_snapshot_survives_concurrent_size_changes(jobs_module: ModuleType, isolated_jobs: Any):
    """Snapshot-then-iterate never raises while a writer adds/removes keys."""

    def _read() -> None:
        for _job_id, job in jobs_module.snapshot_backtest_jobs().items():
            if job.get("status") == "running":
                continue

    _run_under_churn(isolated_jobs, _read, _READ_ROUNDS)


def test_negative_control_live_iteration_raises_under_the_same_load(
    jobs_module: ModuleType, isolated_jobs: Any
):
    """Proof the harness detects the bug: the pre-fix shape must still break.

    Without this, ``test_snapshot_survives_concurrent_size_changes`` could pass
    on a machine where the writer never interleaves, and would be asserting
    nothing.
    """
    with pytest.raises(RuntimeError, match="changed size during iteration"):
        _run_under_churn(isolated_jobs, _raw_iteration_reader(isolated_jobs), _READ_ROUNDS)


# ---------------------------------------------------------------------------
# Real server read paths
# ---------------------------------------------------------------------------


@pytest.fixture
def isolated_server_jobs(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Point both ``rivus.server`` and ``rivus.mcp.tools`` at one isolated dict.

    ``rivus.server`` binds ``_backtest_jobs`` by ``from ... import`` at module
    load, so the two names must be patched together for the server read paths
    to see the same object the accessor reads.
    """
    jobs = _install_isolated_jobs(mcp_tools, monkeypatch)
    monkeypatch.setattr(server, "_backtest_jobs", jobs)
    return jobs


def test_dashboard_running_jobs_survives_concurrent_size_changes(
    monkeypatch: pytest.MonkeyPatch, isolated_server_jobs: Any
):
    monkeypatch.setattr(server, "_ml_jobs", {})
    # Admin caller so ownership filtering (RV-dashboard-running-jobs-cross-tenant-leak)
    # does not change which of the resident jobs are visible for this race test.
    monkeypatch.setenv("RIVUS_ADMIN_TOKEN", "admin-token")
    caller = "admin-token"

    result = server._dashboard_running_jobs(caller)
    assert len(result) == _RESIDENT_JOBS
    assert result[0]["kind"] == "backtest"
    assert result[0]["status"] == "running"

    _run_under_churn(isolated_server_jobs, lambda: server._dashboard_running_jobs(caller), 12)


def test_dashboard_running_jobs_filters_by_owner(
    monkeypatch: pytest.MonkeyPatch, isolated_server_jobs: Any
):
    """RV-dashboard-running-jobs-cross-tenant-leak: a caller must only see
    their own running backtest/ML jobs, never another tenant's."""
    monkeypatch.delenv("RIVUS_ADMIN_TOKEN", raising=False)
    isolated_server_jobs.clear()
    isolated_server_jobs["mine"] = {
        "status": "running",
        "strategy_id": "strat-mine",
        "user_id": "tenant-a",
    }
    isolated_server_jobs["theirs"] = {
        "status": "running",
        "strategy_id": "strat-theirs",
        "user_id": "tenant-b",
    }
    monkeypatch.setattr(
        server,
        "_ml_jobs",
        {
            "ml-mine": {"status": "running", "name": "ml-mine", "user_id": "tenant-a"},
            "ml-theirs": {"status": "running", "name": "ml-theirs", "user_id": "tenant-b"},
        },
    )

    result = server._dashboard_running_jobs("tenant-a")

    ids = {job["id"] for job in result}
    assert ids == {"mine", "ml-mine"}
    assert "theirs" not in ids
    assert "ml-theirs" not in ids


def test_collect_backtest_jobs_survives_concurrent_size_changes(
    monkeypatch: pytest.MonkeyPatch, isolated_server_jobs: Any
):
    """``_collect_backtest_jobs`` writes to ``_backtest_jobs`` from inside its
    own read loop (via ``_complete_and_heal_backtest_job``), so it is both the
    hottest read site and the one that can race itself."""
    monkeypatch.setattr(server, "_should_async_backtest_jobs_durable_hydration", lambda: False)
    monkeypatch.setattr(
        server,
        "_load_backtest_jobs_durable_rows",
        lambda scope, caller_user_id: {"durable-only": {"status": "completed"}},
    )
    monkeypatch.setattr(
        server,
        "_complete_backtest_from_result_store",
        lambda job_id, meta: meta,
    )

    merged: Dict[str, Dict[str, Any]] = server._collect_backtest_jobs("user-1")
    assert len(merged) == _RESIDENT_JOBS + 1
    assert merged["durable-only"] == {"status": "completed"}
    assert merged["resident-3"] == {"status": "running", "strategy_id": "strat-3"}

    _run_under_churn(isolated_server_jobs, lambda: server._collect_backtest_jobs("user-1"), 12)
