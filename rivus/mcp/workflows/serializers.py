"""Shared serializers for MCP workflow HTTP routes and tool envelopes."""

from __future__ import annotations

from rivus.mcp.workflows.constants import WorkflowNodeStatus
from rivus.mcp.workflows.contracts import (
    NextStep,
    NextStepResponse,
    WorkflowBlocker,
    WorkflowBlockerResponse,
    WorkflowDAG,
    WorkflowDAGResponse,
    WorkflowEvent,
    WorkflowEventResponse,
    WorkflowNode,
    WorkflowNodeResponse,
    WorkflowNodeState,
    WorkflowNodeStateResponse,
    WorkflowRun,
    WorkflowRunResponse,
    WorkflowStateResponse,
    WorkflowSummaryResponse,
)


def workflow_summary_response(dag: WorkflowDAG) -> WorkflowSummaryResponse:
    return WorkflowSummaryResponse(
        workflow_id=dag.workflow_id,
        dag_version=dag.dag_version,
        runner=dag.runner,
        guidance_owner=dag.guidance_owner,
        description=dag.description,
        entry_node_id=dag.entry_node_id,
    )


def workflow_dag_response(dag: WorkflowDAG) -> WorkflowDAGResponse:
    return WorkflowDAGResponse(
        workflow_id=dag.workflow_id,
        version=dag.version,
        dag_version=dag.dag_version,
        runner=dag.runner,
        guidance_owner=dag.guidance_owner,
        description=dag.description,
        entry_node_id=dag.entry_node_id,
        terminal_node_ids=list(dag.terminal_node_ids),
        node_status_values=list(dag.node_status_values),
        nodes=[workflow_node_response(node) for node in dag.nodes],
    )


def workflow_node_response(node: WorkflowNode) -> WorkflowNodeResponse:
    return WorkflowNodeResponse(
        node_id=node.node_id,
        stage_id=node.stage_id,
        display_name=node.display_name,
        required_artifacts=list(node.required_artifacts),
        creates=list(node.creates),
        allowed_tools=list(node.allowed_tools),
        research_executor_allowed_tools={
            backend: list(tools) for backend, tools in node.research_executor_allowed_tools.items()
        },
        completion_predicates=list(node.completion_predicates),
        blocking_conditions=list(node.blocking_conditions),
        next=dict(node.next_nodes),
    )


def workflow_run_response(run: WorkflowRun) -> WorkflowRunResponse:
    return WorkflowRunResponse(
        workflow_run_id=run.run_id,
        workflow_id=run.workflow_id,
        dag_version=run.dag_version,
        workspace_id=run.workspace_id,
        user_id=run.user_id,
        runner=run.runner,
        guidance_owner=run.guidance_owner,
        research_executor=run.research_executor,
        persistence_scope=run.persistence_scope,
        status=run.status,
        created_at=run.created_at,
        events=[workflow_event_response(event, run) for event in run.events],
    )


def workflow_event_response(event: WorkflowEvent, run: WorkflowRun) -> WorkflowEventResponse:
    return WorkflowEventResponse(
        event_id=event.event_id,
        workflow_run_id=event.run_id,
        dag_version=run.dag_version,
        workspace_id=run.workspace_id,
        persistence_scope=run.persistence_scope,
        event_type=event.event_type,
        node_id=event.node_id,
        artifact_id=event.artifact_id,
        payload=dict(event.payload),
        recorded_at=event.recorded_at,
    )


def workflow_state_response(
    run: WorkflowRun,
    dag: WorkflowDAG,
    states: tuple[WorkflowNodeState, ...],
    next_step: NextStep,
) -> WorkflowStateResponse:
    state_responses = [workflow_node_state_response(state) for state in states]
    next_step_response = workflow_next_step_response(next_step, run)
    return WorkflowStateResponse(
        workflow_run_id=run.run_id,
        workflow_id=run.workflow_id,
        dag_version=run.dag_version,
        workspace_id=run.workspace_id,
        runner=run.runner,
        guidance_owner=run.guidance_owner,
        research_executor=run.research_executor,
        persistence_scope=run.persistence_scope,
        nodes=[workflow_node_response(node) for node in dag.nodes],
        node_states=state_responses,
        current_node_ids=next_step_response.current_node_ids,
        ready_node_ids=[
            state.node_id for state in states if state.status == WorkflowNodeStatus.READY
        ],
        blocked_node_ids=[
            state.node_id for state in states if state.status == WorkflowNodeStatus.BLOCKED
        ],
        blockers=next_step_response.blockers,
        next_step=next_step_response,
    )


def workflow_node_state_response(state: WorkflowNodeState) -> WorkflowNodeStateResponse:
    return WorkflowNodeStateResponse(
        node_id=state.node_id,
        status=state.status,
        missing_artifact_ids=list(state.missing_artifact_ids),
        blocker_codes=list(state.blocker_codes),
    )


def workflow_next_step_response(next_step: NextStep, run: WorkflowRun) -> NextStepResponse:
    missing_artifacts = sorted(
        {
            artifact_id
            for blocker in next_step.blockers
            for artifact_id in blocker.missing_artifact_ids
        }
    )
    return NextStepResponse(
        workflow_run_id=next_step.run_id,
        workflow_id=next_step.workflow_id,
        dag_version=next_step.dag_version,
        workspace_id=next_step.workspace_id,
        persistence_scope=run.persistence_scope,
        current_node_id=next_step.current_node_id,
        current_node_ids=[next_step.current_node_id],
        current_stage_id=next_step.current_stage_id,
        research_executor=next_step.research_executor,
        status=next_step.status,
        recommended_tools=list(next_step.allowed_tools),
        allowed_tools=list(next_step.allowed_tools),
        required_artifacts=list(next_step.required_artifacts),
        missing_artifacts=missing_artifacts,
        creates=list(next_step.creates),
        blockers=[workflow_blocker_response(blocker) for blocker in next_step.blockers],
    )


def workflow_blocker_response(blocker: WorkflowBlocker) -> WorkflowBlockerResponse:
    return WorkflowBlockerResponse(
        code=blocker.code,
        node_id=blocker.node_id,
        missing_artifact_ids=list(blocker.missing_artifact_ids),
        message=blocker.message,
    )
