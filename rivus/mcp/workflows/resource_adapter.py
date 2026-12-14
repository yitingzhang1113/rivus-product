"""YAML resource adapter for Rivus MCP workflow guidance."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

import yaml

from rivus.mcp.workflows.constants import (
    DAG_RESOURCE_DIR,
    GUIDANCE_OWNER_RIVUS_MCP,
    LIFECYCLE_RESOURCE_NAME,
    RUNNER_USER_AGENT,
    WORKFLOW_RESOURCE_ROOT,
    YAML_SUFFIX,
    WorkflowNodeStatus,
    WorkflowResearchExecutor,
    WorkflowTransitionLabel,
)
from rivus.mcp.workflows.contracts import WorkflowDAG, WorkflowNode


class WorkflowResourceError(ValueError):
    """Raised when packaged workflow resources violate the typed contract."""


def load_workflow_dag(workflow_id: str, *, repo_root: Path | None = None) -> WorkflowDAG:
    _validate_workflow_id(workflow_id)
    dags = _load_workflow_dags(workflow_id, repo_root=repo_root)
    if not dags:
        raise WorkflowResourceError(f"workflow_id not found: {workflow_id}")
    return sorted(dags, key=lambda dag: dag.dag_version)[0]


def load_workflow_dag_version(
    workflow_id: str,
    dag_version: int,
    *,
    repo_root: Path | None = None,
) -> WorkflowDAG:
    _validate_workflow_id(workflow_id)
    if dag_version <= 0:
        raise WorkflowResourceError("dag_version must be a positive integer")
    dags = _load_workflow_dags(workflow_id, repo_root=repo_root)
    for dag in dags:
        if dag.dag_version == dag_version:
            return dag
    if not dags:
        raise WorkflowResourceError(f"workflow_id not found: {workflow_id}")
    raise WorkflowResourceError(
        f"workflow dag_version {dag_version!r} not found for workflow_id {workflow_id!r}"
    )


def list_workflow_dags(*, repo_root: Path | None = None) -> tuple[WorkflowDAG, ...]:
    root = _resource_root(repo_root)
    lifecycle = _load_yaml_mapping(root / LIFECYCLE_RESOURCE_NAME)
    dags = []
    for path in sorted((root / DAG_RESOURCE_DIR).glob(f"*{YAML_SUFFIX}")):
        dags.append(_parse_dag(_load_yaml_mapping(path), lifecycle))
    return _require_unique_versions(tuple(dags))


def _load_workflow_dags(
    workflow_id: str,
    *,
    repo_root: Path | None = None,
) -> tuple[WorkflowDAG, ...]:
    root = _resource_root(repo_root)
    lifecycle = _load_yaml_mapping(root / LIFECYCLE_RESOURCE_NAME)
    dags = []
    for path in sorted((root / DAG_RESOURCE_DIR).glob(f"{workflow_id}*{YAML_SUFFIX}")):
        dag = _parse_dag(_load_yaml_mapping(path), lifecycle)
        if dag.workflow_id == workflow_id:
            dags.append(dag)
    return _require_unique_versions(tuple(dags))


def _require_unique_versions(dags: tuple[WorkflowDAG, ...]) -> tuple[WorkflowDAG, ...]:
    seen_versions: set[tuple[str, int]] = set()
    for dag in dags:
        key = (dag.workflow_id, dag.dag_version)
        if key in seen_versions:
            raise WorkflowResourceError(
                f"duplicate dag_version {dag.dag_version!r} for workflow_id {dag.workflow_id!r}"
            )
        seen_versions.add(key)
    return dags


def _resource_root(repo_root: Path | None) -> Path:
    if repo_root is not None:
        return repo_root / WORKFLOW_RESOURCE_ROOT
    return Path(__file__).resolve().parents[2] / "workflows" / "agent"


def _validate_workflow_id(workflow_id: str) -> None:
    if not workflow_id or "/" in workflow_id or "\\" in workflow_id or ".." in workflow_id:
        raise WorkflowResourceError(f"invalid workflow_id: {workflow_id}")


def _load_yaml_mapping(path: Path) -> Mapping[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        raw = yaml.safe_load(handle)
    if not isinstance(raw, dict):
        raise WorkflowResourceError(f"{path} must contain a YAML mapping")
    return raw


def _parse_dag(raw: Mapping[str, Any], lifecycle: Mapping[str, Any]) -> WorkflowDAG:
    workflow_id = _required_str(raw, "workflow_id")
    runner = _required_str(raw, "runner")
    guidance_owner = _required_str(raw, "guidance_owner")
    if runner != RUNNER_USER_AGENT:
        raise WorkflowResourceError(f"{workflow_id} runner must be {RUNNER_USER_AGENT}")
    if guidance_owner != GUIDANCE_OWNER_RIVUS_MCP:
        raise WorkflowResourceError(
            f"{workflow_id} guidance_owner must be {GUIDANCE_OWNER_RIVUS_MCP}"
        )

    lifecycle_status_values = _lifecycle_status_values(lifecycle)
    dag_status_values = tuple(
        WorkflowNodeStatus(value) for value in _required_list(raw, "node_status_values")
    )
    if dag_status_values != lifecycle_status_values:
        raise WorkflowResourceError(f"{workflow_id} node_status_values differ from lifecycle")

    nodes_raw = _required_mapping(raw, "nodes")
    nodes = tuple(_parse_node(node_id, node_raw) for node_id, node_raw in nodes_raw.items())
    node_ids = {node.node_id for node in nodes}
    entry_node_id = _required_str(raw, "entry_node_id")
    if entry_node_id not in node_ids:
        raise WorkflowResourceError(f"{workflow_id} entry_node_id {entry_node_id} is not a node")

    terminal_node_ids = tuple(str(value) for value in _required_list(raw, "terminal_node_ids"))
    missing_terminal_ids = [node_id for node_id in terminal_node_ids if node_id not in node_ids]
    if missing_terminal_ids:
        raise WorkflowResourceError(
            f"{workflow_id} terminal_node_ids missing nodes: {missing_terminal_ids}"
        )

    stage_ids = _lifecycle_stage_ids(lifecycle)
    for node in nodes:
        if node.stage_id not in stage_ids:
            raise WorkflowResourceError(f"{node.node_id} references unknown stage {node.stage_id}")
        for label, target in node.next_nodes.items():
            _validate_next_target(workflow_id, node.node_id, label, target, node_ids)

    return WorkflowDAG(
        workflow_id=workflow_id,
        version=_required_int(raw, "version"),
        dag_version=_required_int(raw, "dag_version"),
        runner=runner,
        guidance_owner=guidance_owner,
        description=_required_str(raw, "description"),
        entry_node_id=entry_node_id,
        terminal_node_ids=terminal_node_ids,
        node_status_values=dag_status_values,
        nodes=nodes,
    )


def _parse_node(node_id: str, raw_value: Any) -> WorkflowNode:
    if not isinstance(raw_value, dict):
        raise WorkflowResourceError(f"{node_id} must be a mapping")
    return WorkflowNode(
        node_id=node_id,
        stage_id=_required_str(raw_value, "stage_id"),
        display_name=_required_str(raw_value, "display_name"),
        required_artifacts=tuple(
            str(value) for value in _required_list(raw_value, "required_artifacts")
        ),
        creates=tuple(str(value) for value in _required_list(raw_value, "creates")),
        allowed_tools=tuple(str(value) for value in _required_list(raw_value, "allowed_tools")),
        research_executor_allowed_tools=_research_executor_allowed_tools(raw_value),
        completion_predicates=tuple(
            str(value) for value in _required_list(raw_value, "completion_predicates")
        ),
        blocking_conditions=tuple(
            str(value) for value in _required_list(raw_value, "blocking_conditions")
        ),
        next_nodes=dict(_required_mapping(raw_value, "next")),
    )


def _research_executor_allowed_tools(
    raw_value: Mapping[str, Any],
) -> Mapping[WorkflowResearchExecutor, tuple[str, ...]]:
    raw_tools = raw_value.get("research_executor_allowed_tools")
    if raw_tools is None:
        return {}
    if not isinstance(raw_tools, dict):
        raise WorkflowResourceError("research_executor_allowed_tools must be a mapping")
    parsed: dict[WorkflowResearchExecutor, tuple[str, ...]] = {}
    for executor, tools in raw_tools.items():
        try:
            parsed_executor = WorkflowResearchExecutor(str(executor))
        except ValueError as exc:
            raise WorkflowResourceError(f"unknown research executor {executor!r}") from exc
        if not isinstance(tools, list):
            raise WorkflowResourceError(
                f"research_executor_allowed_tools.{executor} must be a list"
            )
        parsed[parsed_executor] = tuple(str(tool) for tool in tools)
    return parsed


def _validate_next_target(
    workflow_id: str,
    node_id: str,
    label: str,
    target: str,
    node_ids: set[str],
) -> None:
    allowed_labels = {transition.value for transition in WorkflowTransitionLabel}
    if label not in allowed_labels:
        raise WorkflowResourceError(f"{node_id} has unsupported transition label {label}")
    if (
        target in node_ids
        or target == "done"
        or target.startswith("revise_")
        or target.startswith("inspect_")
    ):
        return
    raise WorkflowResourceError(f"{workflow_id} node {node_id} points to unknown target {target}")


def _lifecycle_status_values(lifecycle: Mapping[str, Any]) -> tuple[WorkflowNodeStatus, ...]:
    contract = _required_mapping(lifecycle, "dag_contract")
    return tuple(
        WorkflowNodeStatus(value) for value in _required_list(contract, "node_status_values")
    )


def _lifecycle_stage_ids(lifecycle: Mapping[str, Any]) -> set[str]:
    return set(_required_mapping(lifecycle, "stages").keys())


def _required_mapping(raw: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    if key not in raw:
        raise WorkflowResourceError(f"missing required mapping field {key}")
    value = raw[key]
    if not isinstance(value, dict):
        raise WorkflowResourceError(f"{key} must be a mapping")
    return value


def _required_list(raw: Mapping[str, Any], key: str) -> list[Any]:
    if key not in raw:
        raise WorkflowResourceError(f"missing required list field {key}")
    value = raw[key]
    if not isinstance(value, list):
        raise WorkflowResourceError(f"{key} must be a list")
    return value


def _required_str(raw: Mapping[str, Any], key: str) -> str:
    if key not in raw:
        raise WorkflowResourceError(f"missing required string field {key}")
    value = raw[key]
    if not isinstance(value, str) or not value:
        raise WorkflowResourceError(f"{key} must be a non-empty string")
    return value


def _required_int(raw: Mapping[str, Any], key: str) -> int:
    if key not in raw:
        raise WorkflowResourceError(f"missing required integer field {key}")
    value = raw[key]
    if not isinstance(value, int):
        raise WorkflowResourceError(f"{key} must be an integer")
    return value
