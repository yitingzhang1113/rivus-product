"""Durable workflow run store for the Rivus MCP guidance runtime."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace

from rivus.mcp.workflows.constants import (
    WORKFLOW_RUN_OWNER_INDEX_PREFIX,
    WORKFLOW_STORAGE_EVENTS_SEGMENT,
    WORKFLOW_STORAGE_ID_PATTERN,
    WORKFLOW_STORAGE_META_SEGMENT,
    WORKFLOW_STORAGE_ROOT,
    WORKFLOW_STORAGE_RUNS_SEGMENT,
    WORKFLOW_STORAGE_SCHEMA_VERSION,
    WorkflowEventType,
    WorkflowNodeStatus,
    WorkflowResearchExecutor,
    WorkflowRunPersistenceScope,
    WorkflowRunStatus,
)
from rivus.mcp.workflows.contracts import WorkflowDAG, WorkflowEvent, WorkflowNode, WorkflowRun
from rivus_core.store import StorageBackend

WorkflowStorageBackendFactory = Callable[[str], StorageBackend]
WorkflowOwnerIndexBackendFactory = Callable[[], StorageBackend]

_WORKFLOW_STORAGE_ID_RE = re.compile(WORKFLOW_STORAGE_ID_PATTERN)


class WorkflowRunNotFoundError(KeyError):
    """Raised when a workflow run id is unknown to the durable store."""


class WorkflowRunForbiddenError(PermissionError):
    """Raised when the authenticated user does not own a workflow run."""


class WorkflowRunStorageError(RuntimeError):
    """Raised when stored workflow records violate the durable contract."""


class WorkflowIdempotencyConflictError(ValueError):
    """Raised when an idempotency key is reused for a different intent."""


@dataclass(frozen=True)
class WorkflowRunLocation:
    run_id: str
    user_id: str
    workspace_id: str


class DurableWorkflowRunStore:
    """Persist workflow runs/events in user storage with an explicit owner index."""

    def __init__(
        self,
        backend_factory: WorkflowStorageBackendFactory,
        owner_index_backend_factory: WorkflowOwnerIndexBackendFactory,
    ) -> None:
        self._backend_factory = backend_factory
        self._owner_index_backend_factory = owner_index_backend_factory

    def put(self, run: WorkflowRun) -> WorkflowRun:
        _validate_storage_id(run.user_id, "user_id")
        _validate_storage_id(run.workspace_id, "workspace_id")
        _validate_storage_id(run.run_id, "workflow_run_id")
        backend = self._backend_factory(run.user_id)
        meta_key = _run_meta_key(run.workspace_id, run.run_id)
        meta_record = _run_meta_record(run)
        created = backend.write_if_absent_with_attrs(meta_key, meta_record, {})
        if not created:
            existing = _required_mapping(backend.read(meta_key), "workflow run meta")
            _assert_matching_idempotency(existing, meta_record, "workflow run")

        # Commit the run record first, then materialize its empty event stream.
        # A retry repairs an interrupted create without replacing immutable run
        # metadata or a previously written event stream.
        events_key = _run_events_key(run.workspace_id, run.run_id)
        backend.write_if_absent_with_attrs(
            events_key,
            {"events": [_event_record(event) for event in run.events]},
            {},
        )
        location = WorkflowRunLocation(
            run_id=run.run_id,
            user_id=run.user_id,
            workspace_id=run.workspace_id,
        )
        owner_backend = self._owner_index_backend()
        if not owner_backend.write_if_absent_with_attrs(
            _owner_index_key(run.run_id), _location_record(location), {}
        ):
            existing_location = _location_from_record(
                _required_mapping(
                    owner_backend.read(_owner_index_key(run.run_id)), "workflow owner index"
                )
            )
            if existing_location != location:
                raise WorkflowIdempotencyConflictError(
                    f"workflow run {run.run_id!r} belongs to a different owner or workspace"
                )
        return self.load(run.user_id, run.workspace_id, run.run_id)

    def load(self, user_id: str, workspace_id: str, run_id: str) -> WorkflowRun:
        location = WorkflowRunLocation(
            run_id=_validate_storage_id(run_id, "workflow_run_id"),
            user_id=_validate_storage_id(user_id, "user_id"),
            workspace_id=_validate_storage_id(workspace_id, "workspace_id"),
        )
        try:
            run = self._read_run(location)
        except WorkflowRunNotFoundError:
            indexed_location = self._indexed_location_for_run(run_id)
            if indexed_location is None:
                raise
            if indexed_location.user_id != location.user_id:
                raise WorkflowRunForbiddenError(run_id) from None
            if indexed_location.workspace_id != location.workspace_id:
                raise
            raise WorkflowRunNotFoundError(run_id)
        self._check_owner_index(location)
        return run

    def append_event(
        self,
        user_id: str,
        workspace_id: str,
        run_id: str,
        event: WorkflowEvent,
    ) -> WorkflowRun:
        run = self.load(user_id, workspace_id, run_id)
        if event.run_id != run.run_id:
            raise ValueError(
                f"workflow event run_id {event.run_id!r} does not match run {run.run_id!r}"
            )
        backend = self._backend_factory(run.user_id)
        events_key = _run_events_key(run.workspace_id, run.run_id)
        for _attempt in range(3):
            raw_events = backend.read(events_key)
            if isinstance(raw_events, list):
                # Legacy streams were bare lists. Convert once using the same
                # conditional primitive before attempting an idempotent append;
                # a competing migrator/appender simply causes this loop to reread.
                if backend.conditional_replace_json(
                    events_key,
                    {"events": raw_events},
                    {},
                    {"__raw__": raw_events},
                ):
                    continue
                continue
            if not isinstance(raw_events, Mapping):
                raise WorkflowRunStorageError(
                    "workflow event stream uses a legacy list representation; "
                    "create a new workflow run before recording idempotent events"
                )
            serialized_events = _required_list_field(raw_events, "events")
            existing_events = tuple(_event_from_record(item) for item in serialized_events)
            for existing in existing_events:
                if existing.event_id == event.event_id:
                    _assert_matching_event_idempotency(existing, event)
                    return self.load(user_id, workspace_id, run_id)
            # This check is deliberately inside the CAS retry loop. A competing
            # event can advance the workflow after the service-layer validation;
            # after a CAS loss we must validate the newly read event stream
            # before considering another append.
            from rivus.mcp.workflows.evaluator import get_current_stage

            current = get_current_stage(run.dag_snapshot, replace(run, events=existing_events))
            if event.node_id != current.node_id:
                raise ValueError(
                    f"workflow event node_id must match current node: {current.node_id}"
                )
            replacement = {"events": [*serialized_events, _event_record(event)]}
            if backend.conditional_replace_json(
                events_key,
                replacement,
                {},
                {"events": serialized_events},
            ):
                return self.load(user_id, workspace_id, run_id)
        raise WorkflowRunStorageError("concurrent workflow event update did not converge")

    def _indexed_location_for_run(self, run_id: str) -> WorkflowRunLocation | None:
        raw = self._owner_index_backend().read(_owner_index_key(run_id))
        if raw is None:
            return None
        return _location_from_record(_required_mapping(raw, "workflow owner index"))

    def _check_owner_index(self, location: WorkflowRunLocation) -> None:
        indexed_location = self._indexed_location_for_run(location.run_id)
        if indexed_location is None:
            raise WorkflowRunStorageError(
                f"workflow run {location.run_id!r} is missing its owner index"
            )
        if indexed_location != location:
            raise WorkflowRunStorageError(
                f"workflow run {location.run_id!r} does not match its owner index"
            )

    def _read_run(self, location: WorkflowRunLocation) -> WorkflowRun:
        backend = self._backend_factory(location.user_id)
        meta_raw = backend.read(_run_meta_key(location.workspace_id, location.run_id))
        events_raw = backend.read(_run_events_key(location.workspace_id, location.run_id))
        if meta_raw is None or events_raw is None:
            raise WorkflowRunNotFoundError(location.run_id)
        meta = _required_mapping(meta_raw, "workflow run meta")
        events = tuple(_event_from_record(item) for item in _event_records(events_raw))
        run = _run_from_meta_record(meta, events)
        if (
            run.run_id != location.run_id
            or run.user_id != location.user_id
            or run.workspace_id != location.workspace_id
        ):
            raise WorkflowRunStorageError(
                f"workflow run {location.run_id!r} does not match its owner index"
            )
        if (
            run.dag_snapshot.workflow_id != run.workflow_id
            or run.dag_snapshot.dag_version != run.dag_version
        ):
            raise WorkflowRunStorageError(
                f"workflow run {location.run_id!r} does not match its dag snapshot"
            )
        for event in run.events:
            if event.run_id != run.run_id:
                raise WorkflowRunStorageError(
                    f"workflow event {event.event_id!r} does not match run {run.run_id!r}"
                )
        return run

    def _owner_index_backend(self) -> StorageBackend:
        return self._owner_index_backend_factory()


def _validate_storage_id(value: str, label: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{label} is required")
    if stripped != value:
        raise ValueError(f"{label} must not contain leading or trailing whitespace")
    if _WORKFLOW_STORAGE_ID_RE.fullmatch(stripped) is None:
        raise ValueError(f"{label} {value!r} must match {WORKFLOW_STORAGE_ID_PATTERN}")
    return stripped


def _run_meta_key(workspace_id: str, run_id: str) -> str:
    safe_workspace_id = _validate_storage_id(workspace_id, "workspace_id")
    safe_run_id = _validate_storage_id(run_id, "workflow_run_id")
    return (
        f"{WORKFLOW_STORAGE_ROOT}/{safe_workspace_id}/{WORKFLOW_STORAGE_RUNS_SEGMENT}/"
        f"{safe_run_id}/{WORKFLOW_STORAGE_META_SEGMENT}"
    )


def _run_events_key(workspace_id: str, run_id: str) -> str:
    safe_workspace_id = _validate_storage_id(workspace_id, "workspace_id")
    safe_run_id = _validate_storage_id(run_id, "workflow_run_id")
    return (
        f"{WORKFLOW_STORAGE_ROOT}/{safe_workspace_id}/{WORKFLOW_STORAGE_RUNS_SEGMENT}/"
        f"{safe_run_id}/{WORKFLOW_STORAGE_EVENTS_SEGMENT}"
    )


def _owner_index_key(run_id: str) -> str:
    safe_run_id = _validate_storage_id(run_id, "workflow_run_id")
    return f"{WORKFLOW_RUN_OWNER_INDEX_PREFIX}/{safe_run_id}"


def _run_meta_record(run: WorkflowRun) -> dict[str, object]:
    return {
        "schema_version": WORKFLOW_STORAGE_SCHEMA_VERSION,
        "run_id": run.run_id,
        "workflow_id": run.workflow_id,
        "dag_version": run.dag_version,
        "dag_snapshot": _dag_record(run.dag_snapshot),
        "workspace_id": run.workspace_id,
        "user_id": run.user_id,
        "runner": run.runner,
        "guidance_owner": run.guidance_owner,
        "research_executor": run.research_executor.value,
        "persistence_scope": run.persistence_scope.value,
        "status": run.status.value,
        "created_at": run.created_at,
        "idempotency_key": run.idempotency_key,
        "intent_digest": run.intent_digest,
    }


def _location_record(location: WorkflowRunLocation) -> dict[str, object]:
    return {
        "schema_version": WORKFLOW_STORAGE_SCHEMA_VERSION,
        "run_id": location.run_id,
        "user_id": location.user_id,
        "workspace_id": location.workspace_id,
    }


def _event_record(event: WorkflowEvent) -> dict[str, object]:
    return {
        "event_id": event.event_id,
        "run_id": event.run_id,
        "event_type": event.event_type.value,
        "node_id": event.node_id,
        "artifact_id": event.artifact_id,
        "payload": dict(event.payload),
        "recorded_at": event.recorded_at,
        "idempotency_key": event.idempotency_key,
        "intent_digest": event.intent_digest,
    }


def _dag_record(dag: WorkflowDAG) -> dict[str, object]:
    return {
        "workflow_id": dag.workflow_id,
        "version": dag.version,
        "dag_version": dag.dag_version,
        "runner": dag.runner,
        "guidance_owner": dag.guidance_owner,
        "description": dag.description,
        "entry_node_id": dag.entry_node_id,
        "terminal_node_ids": list(dag.terminal_node_ids),
        "node_status_values": [status.value for status in dag.node_status_values],
        "nodes": [_node_record(node) for node in dag.nodes],
    }


def _node_record(node: WorkflowNode) -> dict[str, object]:
    return {
        "node_id": node.node_id,
        "stage_id": node.stage_id,
        "display_name": node.display_name,
        "required_artifacts": list(node.required_artifacts),
        "creates": list(node.creates),
        "allowed_tools": list(node.allowed_tools),
        "research_executor_allowed_tools": {
            backend.value: list(tools)
            for backend, tools in node.research_executor_allowed_tools.items()
        },
        "completion_predicates": list(node.completion_predicates),
        "blocking_conditions": list(node.blocking_conditions),
        "next": dict(node.next_nodes),
    }


def _run_from_meta_record(
    record: Mapping[str, object],
    events: tuple[WorkflowEvent, ...],
) -> WorkflowRun:
    _validate_schema_version(record, "workflow run meta")
    return WorkflowRun(
        run_id=_required_str(record, "run_id"),
        workflow_id=_required_str(record, "workflow_id"),
        dag_version=_required_int(record, "dag_version"),
        dag_snapshot=_dag_from_record(_required_mapping_field(record, "dag_snapshot")),
        workspace_id=_required_str(record, "workspace_id"),
        user_id=_required_str(record, "user_id"),
        runner=_required_str(record, "runner"),
        guidance_owner=_required_str(record, "guidance_owner"),
        research_executor=WorkflowResearchExecutor(_required_str(record, "research_executor")),
        persistence_scope=WorkflowRunPersistenceScope(_required_str(record, "persistence_scope")),
        status=WorkflowRunStatus(_required_str(record, "status")),
        created_at=_required_str(record, "created_at"),
        events=events,
        idempotency_key=_optional_str(record, "idempotency_key"),
        intent_digest=_optional_str(record, "intent_digest"),
    )


def _dag_from_record(record: Mapping[str, object]) -> WorkflowDAG:
    return WorkflowDAG(
        workflow_id=_required_str(record, "workflow_id"),
        version=_required_int(record, "version"),
        dag_version=_required_int(record, "dag_version"),
        runner=_required_str(record, "runner"),
        guidance_owner=_required_str(record, "guidance_owner"),
        description=_required_str(record, "description"),
        entry_node_id=_required_str(record, "entry_node_id"),
        terminal_node_ids=tuple(_required_str_list(record, "terminal_node_ids", "workflow dag")),
        node_status_values=tuple(
            WorkflowNodeStatus(value)
            for value in _required_str_list(record, "node_status_values", "workflow dag")
        ),
        nodes=tuple(_node_from_record(item) for item in _required_list_field(record, "nodes")),
    )


def _node_from_record(raw: object) -> WorkflowNode:
    record = _required_mapping(raw, "workflow dag node")
    return WorkflowNode(
        node_id=_required_str(record, "node_id"),
        stage_id=_required_str(record, "stage_id"),
        display_name=_required_str(record, "display_name"),
        required_artifacts=tuple(
            _required_str_list(record, "required_artifacts", "workflow dag node")
        ),
        creates=tuple(_required_str_list(record, "creates", "workflow dag node")),
        allowed_tools=tuple(_required_str_list(record, "allowed_tools", "workflow dag node")),
        research_executor_allowed_tools=_research_executor_allowed_tools_from_record(record),
        completion_predicates=tuple(
            _required_str_list(record, "completion_predicates", "workflow dag node")
        ),
        blocking_conditions=tuple(
            _required_str_list(record, "blocking_conditions", "workflow dag node")
        ),
        next_nodes=_required_str_mapping(record, "next"),
    )


def _research_executor_allowed_tools_from_record(
    record: Mapping[str, object],
) -> Mapping[WorkflowResearchExecutor, tuple[str, ...]]:
    raw = record.get("research_executor_allowed_tools")
    if raw is None:
        return {}
    mapping = _required_mapping(raw, "research_executor_allowed_tools")
    parsed: dict[WorkflowResearchExecutor, tuple[str, ...]] = {}
    for backend, tools in mapping.items():
        parsed[WorkflowResearchExecutor(backend)] = tuple(
            str(tool)
            for tool in _required_list(tools, f"research_executor_allowed_tools.{backend}")
        )
    return parsed


def _location_from_record(record: Mapping[str, object]) -> WorkflowRunLocation:
    _validate_schema_version(record, "workflow owner index")
    return WorkflowRunLocation(
        run_id=_required_str(record, "run_id"),
        user_id=_required_str(record, "user_id"),
        workspace_id=_required_str(record, "workspace_id"),
    )


def _event_from_record(raw: object) -> WorkflowEvent:
    record = _required_mapping(raw, "workflow event")
    return WorkflowEvent(
        event_id=_required_str(record, "event_id"),
        run_id=_required_str(record, "run_id"),
        event_type=WorkflowEventType(_required_str(record, "event_type")),
        node_id=_required_str(record, "node_id"),
        artifact_id=_required_str(record, "artifact_id"),
        payload=_required_object_mapping(record, "payload"),
        recorded_at=_required_str(record, "recorded_at"),
        idempotency_key=_optional_str(record, "idempotency_key"),
        intent_digest=_optional_str(record, "intent_digest"),
    )


def _validate_schema_version(record: Mapping[str, object], label: str) -> None:
    version = record["schema_version"] if "schema_version" in record else None
    if version != WORKFLOW_STORAGE_SCHEMA_VERSION:
        raise WorkflowRunStorageError(
            f"{label} schema_version must be {WORKFLOW_STORAGE_SCHEMA_VERSION}, got {version!r}"
        )


def _required_mapping(raw: object, label: str) -> Mapping[str, object]:
    # typed-product-ignore: durable storage deserialization accepts raw JSON records.
    if isinstance(raw, str):
        raw = json.loads(raw)
    # typed-product-ignore: durable storage deserialization accepts raw JSON records.
    if not isinstance(raw, Mapping):
        raise WorkflowRunStorageError(f"{label} must be a JSON object")
    return raw


def _required_object_mapping(record: Mapping[str, object], key: str) -> Mapping[str, object]:
    if key not in record:
        raise WorkflowRunStorageError(f"workflow event missing required field {key}")
    value = record[key]
    # typed-product-ignore: workflow event payloads are boundary JSON records.
    if not isinstance(value, Mapping):
        raise WorkflowRunStorageError(f"workflow event field {key} must be an object")
    return value


def _required_mapping_field(record: Mapping[str, object], key: str) -> Mapping[str, object]:
    if key not in record:
        raise WorkflowRunStorageError(f"workflow record missing required field {key}")
    return _required_mapping(record[key], key)


def _required_list(raw: object, label: str) -> list[object]:
    # typed-product-ignore: durable storage deserialization accepts raw JSON records.
    if isinstance(raw, str):
        raw = json.loads(raw)
    # typed-product-ignore: durable storage deserialization accepts raw JSON records.
    if not isinstance(raw, list):
        raise WorkflowRunStorageError(f"{label} must be a JSON array")
    return raw


def _event_records(raw: object) -> list[object]:
    """Read legacy list streams and CAS-safe current envelope streams."""
    if isinstance(raw, Mapping):
        return _required_list_field(raw, "events")
    return _required_list(raw, "events")


def _required_list_field(record: Mapping[str, object], key: str) -> list[object]:
    if key not in record:
        raise WorkflowRunStorageError(f"workflow record missing required field {key}")
    return _required_list(record[key], key)


def _required_str(record: Mapping[str, object], key: str) -> str:
    if key not in record:
        raise WorkflowRunStorageError(f"workflow record missing required field {key}")
    value = record[key]
    # typed-product-ignore: durable storage deserialization validates raw JSON fields.
    if not isinstance(value, str) or not value:
        raise WorkflowRunStorageError(f"workflow record field {key} must be a non-empty string")
    return value


def _optional_str(record: Mapping[str, object], key: str) -> str | None:
    value = record.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise WorkflowRunStorageError(f"workflow record field {key} must be a non-empty string")
    return value


def _assert_matching_idempotency(
    existing: Mapping[str, object],
    requested: Mapping[str, object],
    label: str,
) -> None:
    if existing.get("idempotency_key") != requested.get("idempotency_key") or existing.get(
        "intent_digest"
    ) != requested.get("intent_digest"):
        raise WorkflowIdempotencyConflictError(
            f"{label} idempotency key was already used for a different intent"
        )


def _assert_matching_event_idempotency(existing: WorkflowEvent, requested: WorkflowEvent) -> None:
    if (
        existing.idempotency_key != requested.idempotency_key
        or existing.intent_digest != requested.intent_digest
    ):
        raise WorkflowIdempotencyConflictError(
            "workflow event idempotency key was already used for a different intent"
        )


def _required_str_list(record: Mapping[str, object], key: str, label: str) -> list[str]:
    values = _required_list_field(record, key)
    out: list[str] = []
    for value in values:
        # typed-product-ignore: durable DAG snapshot deserialization validates raw JSON fields.
        if not isinstance(value, str) or not value:
            raise WorkflowRunStorageError(f"{label} field {key} must contain strings")
        out.append(value)
    return out


def _required_str_mapping(record: Mapping[str, object], key: str) -> dict[str, str]:
    value = _required_mapping_field(record, key)
    out: dict[str, str] = {}
    for item_key, item_value in value.items():
        # typed-product-ignore: durable DAG snapshot deserialization validates raw JSON fields.
        if not isinstance(item_key, str) or not isinstance(item_value, str) or not item_value:
            raise WorkflowRunStorageError(f"workflow dag field {key} must map strings to strings")
        out[item_key] = item_value
    return out


def _required_int(record: Mapping[str, object], key: str) -> int:
    if key not in record:
        raise WorkflowRunStorageError(f"workflow record missing required field {key}")
    value = record[key]
    # typed-product-ignore: durable storage deserialization validates raw JSON fields.
    if not isinstance(value, int):
        raise WorkflowRunStorageError(f"workflow record field {key} must be an integer")
    return value
