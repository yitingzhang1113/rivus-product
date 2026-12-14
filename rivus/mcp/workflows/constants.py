"""Stable workflow-guidance contract constants."""

from __future__ import annotations

from enum import StrEnum
from typing import Final

ALPHA_MINING_WORKFLOW_ID: Final = "alpha_mining"
WORKFLOW_RESOURCE_ROOT: Final = "rivus/workflows/agent"
LIFECYCLE_RESOURCE_NAME: Final = "lifecycle.yaml"
DAG_RESOURCE_DIR: Final = "dags"
YAML_SUFFIX: Final = ".yaml"

RUNNER_USER_AGENT: Final = "user_agent"
GUIDANCE_OWNER_RIVUS_MCP: Final = "rivus_mcp"

ENTRY_NODE_ALPHA_MINING_LAUNCH: Final = "alpha_mining_launch"
DEFAULT_WORKFLOW_RESEARCH_EXECUTOR: Final = "cloud_agent_worker"

BLOCKER_MISSING_REQUIRED_ARTIFACT: Final = "missing_required_artifact"
BLOCKER_UNSUPPORTED_PREDICATE: Final = "unsupported_completion_predicate"

EPHEMERAL_WORKFLOW_RUN_ID_PREFIX: Final = "wfep_"
DURABLE_WORKFLOW_RUN_ID_PREFIX: Final = "wfr_"
WORKFLOW_EVENT_ID_PREFIX: Final = "wfe_"

WORKFLOW_RUN_NOT_FOUND_ERROR: Final = "workflow_run_not_found"
WORKFLOW_RUN_FORBIDDEN_ERROR: Final = "workflow_run_forbidden"
WORKFLOW_DAG_VERSION_NOT_FOUND_ERROR: Final = "workflow_dag_version_not_found"

WORKFLOW_STORAGE_ROOT: Final = "mcp-workflows"
WORKFLOW_STORAGE_RUNS_SEGMENT: Final = "runs"
WORKFLOW_STORAGE_META_SEGMENT: Final = "meta"
WORKFLOW_STORAGE_EVENTS_SEGMENT: Final = "events"
WORKFLOW_RUN_OWNER_INDEX_PREFIX: Final = "mcp-workflows/run-index"
WORKFLOW_STORAGE_ID_PATTERN: Final = r"^[A-Za-z0-9_.-]{1,128}$"
WORKFLOW_STORAGE_SCHEMA_VERSION: Final = 2


class WorkflowRunStatus(StrEnum):
    ACTIVE = "active"
    COMPLETED = "completed"
    BLOCKED = "blocked"


class WorkflowResearchExecutor(StrEnum):
    CLOUD_AGENT_WORKER = "cloud_agent_worker"


class WorkflowRunPersistenceScope(StrEnum):
    PROCESS_EPHEMERAL = "process_ephemeral"
    DURABLE_USER_STORAGE = "durable_user_storage"


class WorkflowNodeStatus(StrEnum):
    NOT_STARTED = "not_started"
    PLANNED = "planned"
    READY = "ready"
    RUNNING = "running"
    BLOCKED = "blocked"
    NEEDS_HUMAN = "needs_human"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"


class WorkflowEventType(StrEnum):
    ARTIFACT_RECORDED = "artifact_recorded"
    VALIDATION_RECORDED = "validation_recorded"
    BLOCKER_RECORDED = "blocker_recorded"
    HUMAN_DECISION_RECORDED = "human_decision_recorded"


class WorkflowTransitionLabel(StrEnum):
    SUCCESS = "success"
    BLOCKED = "blocked"
    OPTIONAL = "optional"
