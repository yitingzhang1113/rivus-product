"""Internal service functions for Rivus MCP workflow guidance."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Mapping
from uuid import NAMESPACE_URL, uuid5

from rivus.mcp.workflows.constants import (
    ALPHA_MINING_WORKFLOW_ID,
    DURABLE_WORKFLOW_RUN_ID_PREFIX,
    GUIDANCE_OWNER_RIVUS_MCP,
    RUNNER_USER_AGENT,
    WORKFLOW_EVENT_ID_PREFIX,
    WorkflowEventType,
    WorkflowResearchExecutor,
    WorkflowRunPersistenceScope,
    WorkflowRunStatus,
)
from rivus.mcp.workflows.contracts import (
    NextStep,
    WorkflowDAG,
    WorkflowEvent,
    WorkflowNode,
    WorkflowNodeState,
    WorkflowRun,
)
from rivus.mcp.workflows.evaluator import (
    evaluate_workflow_state,
    get_current_stage,
    get_lineage,
    get_next_step,
)
from rivus.mcp.workflows.resource_adapter import (
    list_workflow_dags,
    load_workflow_dag,
    load_workflow_dag_version,
)
from rivus.mcp.workflows.store import (
    DurableWorkflowRunStore,
    WorkflowOwnerIndexBackendFactory,
    WorkflowStorageBackendFactory,
)
from rivus.user_storage import open_global_storage_backend, open_user_storage_backend

_RUN_STORE = DurableWorkflowRunStore(open_user_storage_backend, open_global_storage_backend)


def list_workflows() -> tuple[WorkflowDAG, ...]:
    return list_workflow_dags()


def get_workflow_dag(workflow_id: str) -> WorkflowDAG:
    return load_workflow_dag(workflow_id)


def get_workflow_dag_version(workflow_id: str, dag_version: int) -> WorkflowDAG:
    return load_workflow_dag_version(workflow_id, dag_version)


def create_workflow_run(
    workflow_id: str,
    user_id: str,
    workspace_id: str,
    dag_version: int,
    research_executor: WorkflowResearchExecutor,
    idempotency_key: str,
) -> WorkflowRun:
    if not user_id.strip():
        raise ValueError("user_id is required to create a workflow run")
    if not workspace_id.strip():
        raise ValueError("workspace_id is required to create a workflow run")
    dag = get_workflow_dag_version(workflow_id, dag_version)
    if dag.workflow_id != ALPHA_MINING_WORKFLOW_ID:
        raise ValueError(f"unsupported workflow_id: {workflow_id}")
    intent_digest = _intent_digest(
        {
            "workflow_id": workflow_id,
            "user_id": user_id,
            "workspace_id": workspace_id,
            "dag_version": dag_version,
            "research_executor": research_executor.value,
        }
    )
    run_id = f"{DURABLE_WORKFLOW_RUN_ID_PREFIX}{uuid5(NAMESPACE_URL, f'{user_id}:{workspace_id}:{idempotency_key}').hex}"
    now = _utc_now_iso()
    return _RUN_STORE.put(
        WorkflowRun(
            run_id=run_id,
            workflow_id=workflow_id,
            dag_version=dag_version,
            dag_snapshot=dag,
            workspace_id=workspace_id,
            user_id=user_id,
            runner=RUNNER_USER_AGENT,
            guidance_owner=GUIDANCE_OWNER_RIVUS_MCP,
            research_executor=research_executor,
            persistence_scope=WorkflowRunPersistenceScope.DURABLE_USER_STORAGE,
            status=WorkflowRunStatus.ACTIVE,
            created_at=now,
            events=(),
            idempotency_key=idempotency_key,
            intent_digest=intent_digest,
        )
    )


def get_workflow_run(user_id: str, workspace_id: str, run_id: str) -> WorkflowRun:
    return _RUN_STORE.load(user_id, workspace_id, run_id)


def get_workflow_run_state(
    user_id: str,
    workspace_id: str,
    run_id: str,
) -> tuple[WorkflowNodeState, ...]:
    run = get_workflow_run(user_id, workspace_id, run_id)
    return evaluate_workflow_state(run.dag_snapshot, run)


def get_workflow_run_current_stage(
    user_id: str,
    workspace_id: str,
    run_id: str,
) -> WorkflowNodeState:
    run = get_workflow_run(user_id, workspace_id, run_id)
    return get_current_stage(run.dag_snapshot, run)


def get_workflow_run_next_step(user_id: str, workspace_id: str, run_id: str) -> NextStep:
    run = get_workflow_run(user_id, workspace_id, run_id)
    return get_next_step(run.dag_snapshot, run)


def record_workflow_event(
    user_id: str,
    workspace_id: str,
    run_id: str,
    event_type: WorkflowEventType,
    node_id: str,
    artifact_id: str,
    payload: Mapping[str, object],
    idempotency_key: str,
) -> WorkflowRun:
    run = get_workflow_run(user_id, workspace_id, run_id)
    dag = run.dag_snapshot
    try:
        node = _node_by_id(dag, node_id)
    except KeyError:
        raise ValueError(f"unknown workflow node: {node_id}")
    if artifact_id not in node.creates:
        raise ValueError(f"workflow node {node.node_id} does not create artifact {artifact_id}")
    intent_digest = _intent_digest(
        {
            "run_id": run_id,
            "event_type": event_type.value,
            "node_id": node_id,
            "artifact_id": artifact_id,
            "payload": dict(payload),
        }
    )
    event = WorkflowEvent(
        event_id=f"{WORKFLOW_EVENT_ID_PREFIX}{uuid5(NAMESPACE_URL, f'{run_id}:{idempotency_key}').hex}",
        run_id=run_id,
        event_type=event_type,
        node_id=node_id,
        artifact_id=artifact_id,
        payload=dict(payload),
        recorded_at=_utc_now_iso(),
        idempotency_key=idempotency_key,
        intent_digest=intent_digest,
    )
    # Stage admission is checked inside the store's CAS append retry loop. That
    # lets a same-key retry return its existing event after the original event
    # has advanced the workflow, while distinct events still fail against the
    # latest durable stage.
    return _RUN_STORE.append_event(user_id, workspace_id, run_id, event)


def get_workflow_run_lineage(
    user_id: str,
    workspace_id: str,
    run_id: str,
) -> tuple[WorkflowEvent, ...]:
    run = get_workflow_run(user_id, workspace_id, run_id)
    return get_lineage(run)


def reset_workflow_runs_for_tests() -> None:
    reset_workflow_run_store_for_tests(open_user_storage_backend, open_global_storage_backend)


def reset_workflow_run_store_for_tests(
    backend_factory: WorkflowStorageBackendFactory,
    owner_index_backend_factory: WorkflowOwnerIndexBackendFactory,
) -> None:
    global _RUN_STORE
    _RUN_STORE = DurableWorkflowRunStore(backend_factory, owner_index_backend_factory)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _intent_digest(intent: Mapping[str, object]) -> str:
    canonical = json.dumps(intent, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _node_by_id(dag: WorkflowDAG, node_id: str) -> WorkflowNode:
    for node in dag.nodes:
        if node.node_id == node_id:
            return node
    raise KeyError(node_id)
