"""Campaign detail read-model status/cache orchestration helpers."""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any


def detail_loop_summary_for_status(
    loop_summary: Any,
    status: Any,
    *,
    is_terminal_status: Callable[[str], bool],
) -> dict[str, Any]:
    summary = dict(loop_summary) if isinstance(loop_summary, dict) else {}
    status_str = str(status or summary.get("loop_status") or "unknown")
    if is_terminal_status(status_str) or status_str in {"failed", "interrupted"}:
        summary["loop_status"] = status_str
        current_loop = int(summary.get("current_loop") or 0)
        if status_str in {"complete", "failed"} and current_loop > 0:
            loops_completed = int(summary.get("loops_completed") or 0)
            summary["loops_completed"] = max(loops_completed, current_loop)
    elif status_str == "running":
        cached_loop_status = str(summary.get("loop_status") or "")
        if cached_loop_status in {"interrupted", "failed", "queued"}:
            current_loop = int(summary.get("current_loop") or 0)
            summary["loop_status"] = "waiting_for_first_loop" if current_loop == 0 else "running"
    return summary


def retarget_cached_campaign_detail(
    campaign_name: str,
    job: dict[str, Any],
    cached: dict[str, Any],
    *,
    schema_version: int,
    initial_context: Callable[[dict[str, Any]], dict[str, Any]],
    pending_hypotheses_from_loops: Callable[[Any], list[dict[str, Any]]],
    derive_activity_logs: Callable[..., list[str]],
    is_terminal_status: Callable[[str], bool],
) -> dict[str, Any]:
    """Patch cheap meta fields when job status changed after the detail cache was built."""
    status = job.get("status")
    detail = dict(cached)
    detail.update(
        {
            "campaign_id": campaign_name,
            "job_id": job.get("job_id") or campaign_name,
            "status": status,
            "started_at": job.get("started_at") or detail.get("started_at"),
            "error": job.get("error"),
            "failure_reason": job.get("failure_reason"),
            "failed_stage": job.get("failed_stage"),
            "completion_reason": job.get("completion_reason"),
            "max_loops": int(job.get("max_loops") or detail.get("max_loops") or 0),
            "initial_context": initial_context(job),
            "loop_summary": detail_loop_summary_for_status(
                detail.get("loop_summary"),
                status,
                is_terminal_status=is_terminal_status,
            ),
            "schema_version": schema_version,
        }
    )
    cached_loops_raw = detail.get("loops")
    cached_loops: dict[Any, Any] = (
        cached_loops_raw if isinstance(cached_loops_raw, dict) else {}
    )
    loops: dict[Any, Any] = copy.deepcopy(cached_loops)
    if not detail.get("hypotheses"):
        detail["hypotheses"] = pending_hypotheses_from_loops(loops)
    rows_raw = detail.get("hypotheses")
    rows: list[dict[str, Any]] = [
        row for row in rows_raw if isinstance(row, dict)
    ] if isinstance(rows_raw, list) else []
    has_pending_rows = any(str(row.get("verdict") or "") == "PENDING" for row in rows)
    if str(status or "") == "complete" and has_pending_rows:
        summary = dict(detail.get("loop_summary") or {})
        summary["loop_status"] = "waiting_for_is_metrics"
        summary["loops_completed"] = sum(
            1
            for loop in loops.values()
            if isinstance(loop, dict) and loop.get("status") == "complete"
        )
        detail["loop_summary"] = summary
        for loop in loops.values():
            if isinstance(loop, dict):
                loop_hypotheses = loop.get("hypotheses")
                if isinstance(loop_hypotheses, dict) and any(
                    isinstance(hyp, dict)
                    and str(hyp.get("status") or "") == "proposed"
                    and not hyp.get("verdict")
                    for hyp in loop_hypotheses.values()
                ):
                    loop["status"] = "waiting_for_is_metrics"
        detail["loops"] = loops
    if not detail.get("logs") or has_pending_rows:
        detail["logs"] = derive_activity_logs(
            campaign_name,
            job,
            rows=rows,
            loops=loops,
        )
    return detail
