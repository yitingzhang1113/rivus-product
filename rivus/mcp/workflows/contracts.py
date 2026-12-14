"""Typed workflow-guidance domain and API contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from pydantic import BaseModel, ConfigDict, Field

from rivus.mcp.workflows.constants import (
    WorkflowEventType,
    WorkflowNodeStatus,
    WorkflowResearchExecutor,
    WorkflowRunPersistenceScope,
    WorkflowRunStatus,
)


@dataclass(frozen=True)
class WorkflowNode:
    node_id: str
    stage_id: str
    display_name: str
    required_artifacts: tuple[str, ...]
    creates: tuple[str, ...]
    allowed_tools: tuple[str, ...]
    research_executor_allowed_tools: Mapping[WorkflowResearchExecutor, tuple[str, ...]]
    completion_predicates: tuple[str, ...]
    blocking_conditions: tuple[str, ...]
    next_nodes: Mapping[str, str]


@dataclass(frozen=True)
class WorkflowDAG:
    workflow_id: str
    version: int
    dag_version: int
    runner: str
    guidance_owner: str
    description: str
    entry_node_id: str
    terminal_node_ids: tuple[str, ...]
    node_status_values: tuple[WorkflowNodeStatus, ...]
    nodes: tuple[WorkflowNode, ...]


@dataclass(frozen=True)
class WorkflowNodeState:
    node_id: str
    status: WorkflowNodeStatus
    missing_artifact_ids: tuple[str, ...]
    blocker_codes: tuple[str, ...]


@dataclass(frozen=True)
class WorkflowEvent:
    event_id: str
    run_id: str
    event_type: WorkflowEventType
    node_id: str
    artifact_id: str
    payload: Mapping[str, object]
    recorded_at: str
    idempotency_key: str | None = None
    intent_digest: str | None = None


@dataclass(frozen=True)
class WorkflowRun:
    run_id: str
    workflow_id: str
    dag_version: int
    dag_snapshot: WorkflowDAG
    workspace_id: str
    user_id: str
    runner: str
    guidance_owner: str
    research_executor: WorkflowResearchExecutor
    persistence_scope: WorkflowRunPersistenceScope
    status: WorkflowRunStatus
    created_at: str
    events: tuple[WorkflowEvent, ...]
    idempotency_key: str | None = None
    intent_digest: str | None = None


@dataclass(frozen=True)
class WorkflowBlocker:
    code: str
    node_id: str
    missing_artifact_ids: tuple[str, ...]
    message: str


@dataclass(frozen=True)
class NextStep:
    run_id: str
    workflow_id: str
    dag_version: int
    workspace_id: str
    current_node_id: str
    current_stage_id: str
    research_executor: WorkflowResearchExecutor
    status: WorkflowNodeStatus
    allowed_tools: tuple[str, ...]
    required_artifacts: tuple[str, ...]
    creates: tuple[str, ...]
    blockers: tuple[WorkflowBlocker, ...]


class WorkflowRunCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_id: str = Field(min_length=1)
    dag_version: int = Field(gt=0)
    workspace_id: str = Field(min_length=1)
    user_id: str | None = Field(default=None, min_length=1)
    research_executor: WorkflowResearchExecutor
    request_metadata: dict[str, object] | None = None
    idempotency_key: str = Field(min_length=1, max_length=128)


class WorkflowEventRecordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_id: str = Field(min_length=1)
    event_type: WorkflowEventType
    node_id: str = Field(min_length=1)
    artifact_id: str = Field(min_length=1)
    payload: dict[str, object]
    idempotency_key: str = Field(min_length=1, max_length=128)


class WorkflowNodeResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_id: str
    stage_id: str
    display_name: str
    required_artifacts: list[str]
    creates: list[str]
    allowed_tools: list[str]
    research_executor_allowed_tools: dict[WorkflowResearchExecutor, list[str]]
    completion_predicates: list[str]
    blocking_conditions: list[str]
    next: dict[str, str]


class WorkflowDAGResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_id: str
    version: int
    dag_version: int
    runner: str
    guidance_owner: str
    description: str
    entry_node_id: str
    terminal_node_ids: list[str]
    node_status_values: list[WorkflowNodeStatus]
    nodes: list[WorkflowNodeResponse]


class WorkflowSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_id: str
    dag_version: int
    runner: str
    guidance_owner: str
    description: str
    entry_node_id: str


class WorkflowEventResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str
    workflow_run_id: str
    dag_version: int
    workspace_id: str
    persistence_scope: WorkflowRunPersistenceScope
    event_type: WorkflowEventType
    node_id: str
    artifact_id: str
    payload: dict[str, object]
    recorded_at: str


class WorkflowRunResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_run_id: str
    workflow_id: str
    dag_version: int
    workspace_id: str
    user_id: str
    runner: str
    guidance_owner: str
    research_executor: WorkflowResearchExecutor
    persistence_scope: WorkflowRunPersistenceScope
    status: WorkflowRunStatus
    created_at: str
    events: list[WorkflowEventResponse]


class WorkflowNodeStateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_id: str
    status: WorkflowNodeStatus
    missing_artifact_ids: list[str]
    blocker_codes: list[str]


class WorkflowStateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_run_id: str
    workflow_id: str
    dag_version: int
    workspace_id: str
    runner: str
    guidance_owner: str
    research_executor: WorkflowResearchExecutor
    persistence_scope: WorkflowRunPersistenceScope
    nodes: list[WorkflowNodeResponse]
    node_states: list[WorkflowNodeStateResponse]
    current_node_ids: list[str]
    ready_node_ids: list[str]
    blocked_node_ids: list[str]
    blockers: list[WorkflowBlockerResponse]
    next_step: NextStepResponse


class WorkflowBlockerResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    node_id: str
    missing_artifact_ids: list[str]
    message: str


class NextStepResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_run_id: str
    workflow_id: str
    dag_version: int
    workspace_id: str
    persistence_scope: WorkflowRunPersistenceScope
    current_node_id: str
    current_node_ids: list[str]
    current_stage_id: str
    research_executor: WorkflowResearchExecutor
    status: WorkflowNodeStatus
    recommended_tools: list[str]
    allowed_tools: list[str]
    required_artifacts: list[str]
    missing_artifacts: list[str]
    creates: list[str]
    blockers: list[WorkflowBlockerResponse]
