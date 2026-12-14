"""Campaign loop/proposal read-model helpers."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from rivus.campaign_events import CampaignEventType

logger = logging.getLogger("rivus.routes.campaign_loop_read_model")


def loop_sort_key(value: Any) -> tuple[int, int | str]:
    text = str(value)
    return (0, int(text)) if text.isdigit() else (1, text)


def default_loop_stages(status: str, *, is_terminal_status: Callable[[str], bool]) -> dict[int, str]:
    terminal = is_terminal_status(status)
    return {stage: "done" if terminal else "pending" for stage in range(1, 7)}


def proposal_hypothesis_from_proposal(
    prop: dict[str, Any],
    loop_num: int,
    *,
    proposal_alpha_id: Callable[[dict[str, Any]], str],
    required_alpha_id: Callable[[Any, str], str],
    proposal_detail_fields: Callable[[dict[str, Any]], dict[str, Any]],
) -> dict[str, Any] | None:
    alpha_id = proposal_alpha_id(prop)
    if not alpha_id:
        return None
    slug = prop.get("slug") or alpha_id
    proposal_detail = proposal_detail_fields(prop)
    return {
        "slug": slug,
        "alpha_id": required_alpha_id(
            prop.get("alpha_id") or alpha_id,
            f"loop {loop_num} proposal {alpha_id}",
        ),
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


def apply_proposals_to_loop(
    loop: dict[str, Any],
    proposals: list[dict[str, Any]],
    loop_num: int,
    *,
    dedupe_proposals: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
    proposal_alpha_id: Callable[[dict[str, Any]], str],
    required_alpha_id: Callable[[Any, str], str],
    proposal_detail_fields: Callable[[dict[str, Any]], dict[str, Any]],
    preserve_proposals_count: bool,
) -> None:
    deduped_proposals = dedupe_proposals([p for p in proposals if isinstance(p, dict)])
    if preserve_proposals_count:
        loop["proposalsCount"] = max(
            int(loop.get("proposalsCount") or 0),
            len(deduped_proposals),
        )
    else:
        loop["proposalsCount"] = len(deduped_proposals)
    for prop in deduped_proposals:
        row = proposal_hypothesis_from_proposal(
            prop,
            loop_num,
            proposal_alpha_id=proposal_alpha_id,
            required_alpha_id=required_alpha_id,
            proposal_detail_fields=proposal_detail_fields,
        )
        if row is None:
            continue
        loop["hypotheses"].setdefault(row["alpha_id"], row)


def pending_hypotheses_from_loops(
    loops: Any,
    *,
    required_alpha_id: Callable[[Any, str], str],
    proposal_detail_fields: Callable[[dict[str, Any]], dict[str, Any]],
) -> list[dict[str, Any]]:
    """Flatten proposal-only loop state into top-level pending hypothesis rows."""
    if not isinstance(loops, dict):
        return []
    rows: list[dict[str, Any]] = []
    for loop_key in sorted(loops, key=loop_sort_key):
        loop = loops.get(loop_key)
        if not isinstance(loop, dict):
            continue
        hypotheses = loop.get("hypotheses")
        if not isinstance(hypotheses, dict):
            continue
        for slug, hyp in hypotheses.items():
            if not isinstance(hyp, dict):
                continue
            status = str(hyp.get("status") or "proposed")
            if hyp.get("verdict") or status == "verdict":
                continue
            alpha_id = required_alpha_id(
                hyp.get("alpha_id") or slug,
                f"loop {loop_key} hypothesis {slug}",
            )
            proposal_detail = proposal_detail_fields(hyp)
            rows.append(
                {
                    "slug": str(hyp.get("slug") or alpha_id),
                    "alpha_id": alpha_id,
                    "title": hyp.get("title") or hyp.get("slug") or alpha_id,
                    "family": hyp.get("family") or "",
                    "alpha_family_module": hyp.get("family") or "",
                    "alpha_family_class": hyp.get("alpha_family_class"),
                    "verdict": "PENDING",
                    "status": status,
                    "hypothesis": proposal_detail["hypothesis"],
                    "notes": "Proposed; waiting for IS compute result.",
                    "alpha_logic": proposal_detail["alpha_logic"],
                    "detail_status": proposal_detail.get("detail_status"),
                    "validation_error": proposal_detail.get("validation_error"),
                    "economic_rationale": proposal_detail.get("economic_rationale"),
                    "expected_mechanism": proposal_detail.get("expected_mechanism"),
                    "falsification_criteria": proposal_detail.get("falsification_criteria"),
                    "mechanism": proposal_detail.get("mechanism"),
                    "source_ref": proposal_detail.get("source_ref"),
                    "source_version_id": proposal_detail.get("source_version_id"),
                    "source_object_key": proposal_detail.get("source_object_key"),
                    "code_hash": proposal_detail.get("code_hash"),
                    "execution": {
                        "campaign_id": "",
                        "loop": int(loop_key) if str(loop_key).isdigit() else 1,
                        "phase": status,
                    },
                    "gate": {
                        "passed": False,
                        "reason": "pending_is_metrics",
                        "thresholds": {
                            "is_peak_ic": "> 0",
                            "oos": "reserved for once-per-freeze admission validation",
                        },
                    },
                    "timeline": [
                        {
                            "phase": "proposed",
                            "status": "done",
                            "detail": f"Loop {loop_key} proposal persisted.",
                        },
                        {
                            "phase": "compute_result",
                            "status": "pending",
                            "detail": "Waiting for IS compute result.",
                        },
                    ],
                    "date": "",
                    "job_id": hyp.get("job_id"),
                    "peak_ic": hyp.get("is_peak_ic"),
                    "peak_ir": None,
                    "oos_peak_ic": None,
                    "oos_peak_ir": None,
                    "is_sharpe": None,
                    "oos_sharpe": None,
                }
            )
    return rows


def derive_agent_campaign_activity_logs(
    campaign_name: str,
    job: dict[str, Any],
    *,
    rows: list[dict[str, Any]] | None,
    loops: dict[str, Any] | None,
    derive_evaluated_logs: Callable[[str, dict[str, Any], list[dict[str, Any]]], list[str]],
    read_events: Callable[[str], Any],
) -> list[str]:
    """Build log lines from durable proposals, dispatch events, and result rows."""
    if rows and any(str(row.get("verdict") or "") != "PENDING" for row in rows):
        evaluated_logs = derive_evaluated_logs(campaign_name, job, rows)
        if evaluated_logs:
            return evaluated_logs

    lines: list[str] = []
    if loops:
        for loop_key in sorted(loops, key=loop_sort_key):
            loop = loops.get(loop_key)
            if not isinstance(loop, dict):
                continue
            raw_hypotheses = loop.get("hypotheses")
            hypotheses = raw_hypotheses if isinstance(raw_hypotheses, dict) else {}
            props_count = int(loop.get("proposalsCount") or len(hypotheses))
            if props_count:
                lines.append(f"Loop {loop_key} proposals persisted: {props_count} candidate(s)")

    try:
        events = read_events(campaign_name)
    except Exception as exc:  # noqa: BLE001 - logs are a read-model convenience.
        logger.debug(
            "campaign_activity_events_read_failed",
            extra={"campaign_id": campaign_name, "error": str(exc)},
        )
        events = []
    for ev in events if isinstance(events, list) else []:
        if not isinstance(ev, dict):
            continue
        event_type = ev.get("event")
        if event_type == CampaignEventType.COMPUTE_DISPATCHED:
            job_id = ev.get("job_id") or "unknown"
            family = ev.get("alpha_family") or "candidate"
            lines.append(f"Compute IC dispatched: {job_id} — {family} (IS development)")
        elif event_type == CampaignEventType.COMPUTE_RESULT:
            job_id = ev.get("job_id") or "unknown"
            status = ev.get("status") or "completed"
            lines.append(f"Compute IC {status}: {job_id}")
        elif event_type == CampaignEventType.FAILED:
            lines.append(
                f"Campaign failed: {ev.get('error') or ev.get('detail') or 'unknown error'}"
            )
        elif event_type == CampaignEventType.PROGRESS:
            detail = ev.get("detail")
            if detail:
                lines.append(str(detail))
        elif event_type == CampaignEventType.WARNING:
            lines.append(f"⚠ {ev.get('detail') or 'unknown warning'}")

    if lines:
        status = str(job.get("status") or "unknown")
        pending_rows = rows or []
        has_pending_rows = any(str(row.get("verdict") or "") == "PENDING" for row in pending_rows)
        if status == "complete" and has_pending_rows:
            lines.append(
                "Campaign waiting_for_is_metrics: compute IC jobs dispatched; waiting for IS metrics"
            )
        elif status in {"running", "in_progress", "queued"}:
            lines.append(f"Campaign {status}: waiting for IS metrics")
    return lines[-30:]
