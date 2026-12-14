"""Auditor for the exact signature that hid 57 hours of engine restarts:
a Batch job's stable job NAME (derived deterministically from the rivus
job_id, see rivus.worker.batch_registry._job_name) accumulating multiple
DISTINCT Batch job submissions in a short window, while durable state kept
reporting the engine as simply "running" throughout.

Deliberately independent of rivus.worker.batch_registry / the DynamoDB engine
registry: this reads directly from the AWS Batch ListJobs/DescribeJobs APIs
that PR #1219's list_attempts() also reads from, rather than importing or
re-deriving that module's internal DynamoDB schema. Two read-only synthetic
observers of the same public Batch API, not a fork of the app's own
bookkeeping — if this and batch_registry ever disagree, the disagreement
itself is the signal, not a bug in one of them.

ListJobs does not accept a status list, only one jobStatus per call and
returns non-terminal jobs by default with no jobStatus at all — so every
terminal status the incident could involve (SUCCEEDED, FAILED, plus every
non-terminal one) is queried explicitly and unioned by jobId before describing.

The job queue is shared with every other job type (autoresearch, ml_train,
backtest*, tune, backfill, compute_ic, ml_labels — see prod/batch.tf's
batch_job_specs), and rivus.worker.batch_registry names every dispatched job
"rivus-job-<job_id>" regardless of type, so there is no server-side way to
filter to engine jobs before describe_jobs. Each status's page walk is capped
(_MAX_LIST_JOBS_PAGES, same bound batch_registry.py's own liveness check uses)
so a large shared-queue history cannot make this run unboundedly against the
Lambda's fixed timeout; hitting the cap is reported via the
EngineRestartMonitorScanIncomplete metric rather than silently under-counting.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

METRIC_NAMESPACE = os.environ.get("METRIC_NAMESPACE", "Rivus/Engine")
JOB_QUEUE = os.environ["JOB_QUEUE"]
ENGINE_JOB_DEFINITION_NAME = os.environ.get("ENGINE_JOB_DEFINITION_NAME", "rivus-engine")
LOOKBACK_HOURS = float(os.environ.get("LOOKBACK_HOURS", "24"))
DESCRIBE_BATCH_SIZE = 100

# Mirrors batch_registry.py's _MAX_LIST_JOBS_PAGES: one status's page walk
# exceeding this means the shared queue's history is larger than this
# auditor can afford to fully describe on a 15-minute schedule, not that
# nothing is running — reported as an incomplete scan, never silently dropped.
_MAX_LIST_JOBS_PAGES_PER_STATUS = 50

_ALL_JOB_STATUSES = (
    "SUBMITTED",
    "PENDING",
    "RUNNABLE",
    "STARTING",
    "RUNNING",
    "SUCCEEDED",
    "FAILED",
)


def _list_all_job_ids(batch: Any) -> tuple[set[str], bool]:
    job_ids: set[str] = set()
    scan_incomplete = False
    for status in _ALL_JOB_STATUSES:
        next_token = None
        pages = 0
        while True:
            kwargs: dict[str, Any] = {"jobQueue": JOB_QUEUE, "jobStatus": status, "maxResults": 100}
            if next_token:
                kwargs["nextToken"] = next_token
            page = batch.list_jobs(**kwargs)
            job_ids.update(summary["jobId"] for summary in page.get("jobSummaryList", []))
            pages += 1
            next_token = page.get("nextToken")
            if not next_token:
                break
            if pages >= _MAX_LIST_JOBS_PAGES_PER_STATUS:
                logger.warning(
                    "engine_restart_monitor_scan_capped",
                    extra={"job_status": status, "pages_scanned": pages},
                )
                scan_incomplete = True
                break
    return job_ids, scan_incomplete


def _job_definition_name(job_definition_arn: str) -> str:
    # arn:aws:batch:<region>:<account>:job-definition/<name>:<revision>
    return job_definition_arn.rsplit("/", 1)[-1].rsplit(":", 1)[0]


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    batch = boto3.client("batch")
    cloudwatch = boto3.client("cloudwatch")

    job_ids_set, scan_incomplete = _list_all_job_ids(batch)
    job_ids = list(job_ids_set)
    cutoff_ms = (time.time() - LOOKBACK_HOURS * 3600) * 1000

    submissions_by_job_name: dict[str, int] = {}
    for i in range(0, len(job_ids), DESCRIBE_BATCH_SIZE):
        chunk = job_ids[i : i + DESCRIBE_BATCH_SIZE]
        described = batch.describe_jobs(jobs=chunk)
        for job in described.get("jobs", []):
            if _job_definition_name(job["jobDefinition"]) != ENGINE_JOB_DEFINITION_NAME:
                continue
            if job.get("createdAt", 0) < cutoff_ms:
                continue
            job_name = job["jobName"]
            submissions_by_job_name[job_name] = submissions_by_job_name.get(job_name, 0) + 1

    max_submissions = max(submissions_by_job_name.values(), default=0)
    restarted_engines = {name: count for name, count in submissions_by_job_name.items() if count > 1}

    cloudwatch.put_metric_data(
        Namespace=METRIC_NAMESPACE,
        MetricData=[
            {
                "MetricName": "EngineJobSubmissionsMax",
                "Value": float(max_submissions),
                "Unit": "Count",
            },
            {
                "MetricName": "EngineRestartMonitorScanIncomplete",
                "Value": 1.0 if scan_incomplete else 0.0,
                "Unit": "None",
            },
        ],
    )

    result = {
        "engines_checked": len(submissions_by_job_name),
        "max_submissions_single_engine": max_submissions,
        "restarted_engines": restarted_engines,
        "lookback_hours": LOOKBACK_HOURS,
        "scan_incomplete": scan_incomplete,
    }
    logger.info("engine_restart_monitor", extra=result)
    return result
