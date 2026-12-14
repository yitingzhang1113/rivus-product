"""Deterministic workflow guidance evaluator."""

from __future__ import annotations

from collections.abc import Mapping

from rivus.mcp.workflows.constants import (
    BLOCKER_MISSING_REQUIRED_ARTIFACT,
    BLOCKER_UNSUPPORTED_PREDICATE,
    WorkflowEventType,
    WorkflowNodeStatus,
    WorkflowTransitionLabel,
)
from rivus.mcp.workflows.contracts import (
    NextStep,
    WorkflowBlocker,
    WorkflowDAG,
    WorkflowEvent,
    WorkflowNode,
    WorkflowNodeState,
    WorkflowRun,
)


def evaluate_workflow_state(dag: WorkflowDAG, run: WorkflowRun) -> tuple[WorkflowNodeState, ...]:
    artifacts = _latest_artifacts(run.events)
    explicit_blockers = {
        event.node_id
        for event in run.events
        if event.event_type == WorkflowEventType.BLOCKER_RECORDED
    }
    completed_nodes: set[str] = set()
    states: list[WorkflowNodeState] = []
    for node in dag.nodes:
        missing_artifact_ids = _missing_required_artifacts(node, artifacts)
        blocker_codes: tuple[str, ...] = ()
        is_reachable = node.node_id == dag.entry_node_id or _has_completed_predecessor(
            dag,
            node.node_id,
            completed_nodes,
        )
        if not is_reachable:
            status = WorkflowNodeStatus.NOT_STARTED
        elif node.node_id in explicit_blockers:
            status = WorkflowNodeStatus.BLOCKED
            blocker_codes = node.blocking_conditions
        elif _completion_predicates_satisfied(node, artifacts):
            status = WorkflowNodeStatus.COMPLETED
            completed_nodes.add(node.node_id)
        else:
            if missing_artifact_ids:
                status = WorkflowNodeStatus.BLOCKED
                blocker_codes = (BLOCKER_MISSING_REQUIRED_ARTIFACT, *node.blocking_conditions)
            else:
                status = WorkflowNodeStatus.READY
        states.append(
            WorkflowNodeState(
                node_id=node.node_id,
                status=status,
                missing_artifact_ids=missing_artifact_ids,
                blocker_codes=blocker_codes,
            )
        )
    return tuple(states)


def get_current_stage(dag: WorkflowDAG, run: WorkflowRun) -> WorkflowNodeState:
    states = evaluate_workflow_state(dag, run)
    for desired in (
        WorkflowNodeStatus.READY,
        WorkflowNodeStatus.BLOCKED,
        WorkflowNodeStatus.RUNNING,
        WorkflowNodeStatus.NEEDS_HUMAN,
    ):
        for state in states:
            if state.status == desired:
                return state
    return states[-1]


def get_next_step(dag: WorkflowDAG, run: WorkflowRun) -> NextStep:
    state = get_current_stage(dag, run)
    node = _node_by_id(dag, state.node_id)
    allowed_tools = node.research_executor_allowed_tools.get(run.research_executor, node.allowed_tools)
    blockers = tuple(
        WorkflowBlocker(
            code=code,
            node_id=node.node_id,
            missing_artifact_ids=state.missing_artifact_ids,
            message=f"{node.display_name}: {code}",
        )
        for code in state.blocker_codes
    )
    return NextStep(
        run_id=run.run_id,
        workflow_id=run.workflow_id,
        dag_version=run.dag_version,
        workspace_id=run.workspace_id,
        current_node_id=node.node_id,
        current_stage_id=node.stage_id,
        research_executor=run.research_executor,
        status=state.status,
        allowed_tools=allowed_tools,
        required_artifacts=node.required_artifacts,
        creates=node.creates,
        blockers=blockers,
    )


def get_lineage(run: WorkflowRun) -> tuple[WorkflowEvent, ...]:
    return tuple(
        event for event in run.events if event.event_type == WorkflowEventType.ARTIFACT_RECORDED
    )


def _latest_artifacts(events: tuple[WorkflowEvent, ...]) -> Mapping[str, Mapping[str, object]]:
    artifacts: dict[str, Mapping[str, object]] = {}
    for event in events:
        if event.event_type in (
            WorkflowEventType.ARTIFACT_RECORDED,
            WorkflowEventType.VALIDATION_RECORDED,
            WorkflowEventType.HUMAN_DECISION_RECORDED,
        ):
            artifacts[event.artifact_id] = event.payload
    return artifacts


def _missing_required_artifacts(
    node: WorkflowNode,
    artifacts: Mapping[str, Mapping[str, object]],
) -> tuple[str, ...]:
    missing = [
        artifact_id for artifact_id in node.required_artifacts if artifact_id not in artifacts
    ]
    return tuple(missing)


def _completion_predicates_satisfied(
    node: WorkflowNode,
    artifacts: Mapping[str, Mapping[str, object]],
) -> bool:
    return all(
        _predicate_satisfied(predicate, artifacts) for predicate in node.completion_predicates
    )


def _predicate_satisfied(predicate: str, artifacts: Mapping[str, Mapping[str, object]]) -> bool:
    if predicate.endswith(" exists"):
        value = _field_value(predicate.removesuffix(" exists"), artifacts)
        return value is not None
    if predicate.endswith(" recorded"):
        artifact_id = predicate.removesuffix(" recorded")
        return artifact_id in artifacts
    if " length > " in predicate:
        left, right = predicate.split(" length > ", 1)
        value = _field_value(left, artifacts)
        # typed-product-ignore: artifact payloads are external boundary records
        if not isinstance(value, list):
            return False
        return len(value) > int(right)
    if " in [" in predicate and predicate.endswith("]"):
        left, raw_options = predicate.split(" in [", 1)
        value = _field_value(left, artifacts)
        options = [option.strip() for option in raw_options.removesuffix("]").split(",")]
        return str(value) in options
    if " == " in predicate:
        left, right = predicate.split(" == ", 1)
        value = _field_value(left, artifacts)
        return value == _parse_scalar(right)
    raise ValueError(f"{BLOCKER_UNSUPPORTED_PREDICATE}: {predicate}")


def _field_value(path: str, artifacts: Mapping[str, Mapping[str, object]]) -> object | None:
    parts = path.split(".")
    artifact_id = parts[0]
    if artifact_id not in artifacts:
        return None
    value: object = artifacts[artifact_id]
    for field_name in parts[1:]:
        # typed-product-ignore: artifact payloads are external boundary records
        if not isinstance(value, Mapping) or field_name not in value:
            return None
        value = value[field_name]
    return value


def _parse_scalar(value: str) -> object:
    if value == "true":
        return True
    if value == "false":
        return False
    return value


def _has_completed_predecessor(
    dag: WorkflowDAG,
    node_id: str,
    completed_nodes: set[str],
) -> bool:
    return any(
        node.node_id in completed_nodes
        and node.next_nodes.get(WorkflowTransitionLabel.SUCCESS.value) == node_id
        for node in dag.nodes
    )


def _node_by_id(dag: WorkflowDAG, node_id: str) -> WorkflowNode:
    for node in dag.nodes:
        if node.node_id == node_id:
            return node
    raise KeyError(node_id)
