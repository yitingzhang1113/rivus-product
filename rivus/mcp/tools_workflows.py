"""First-class MCP workflow guidance tools."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass

from pydantic import BaseModel

from rivus.mcp.contracts import ErrorCode, ok_envelope
from rivus.mcp.tools_base import _error_response, _log_tool, _session_user_id
from rivus.mcp.workflows.constants import (
    WORKFLOW_DAG_VERSION_NOT_FOUND_ERROR,
    WORKFLOW_RUN_FORBIDDEN_ERROR,
    WORKFLOW_RUN_NOT_FOUND_ERROR,
    WorkflowEventType,
    WorkflowResearchExecutor,
)
from rivus.mcp.workflows.resource_adapter import WorkflowResourceError
from rivus.mcp.workflows.serializers import (
    workflow_dag_response,
    workflow_event_response,
    workflow_next_step_response,
    workflow_run_response,
    workflow_state_response,
    workflow_summary_response,
)
from rivus.mcp.workflows.service import (
    create_workflow_run as _create_workflow_run,
)
from rivus.mcp.workflows.service import (
    get_workflow_dag_version as _get_workflow_dag_version,
)
from rivus.mcp.workflows.service import (
    get_workflow_run as _get_workflow_run,
)
from rivus.mcp.workflows.service import (
    get_workflow_run_lineage as _get_workflow_run_lineage,
)
from rivus.mcp.workflows.service import (
    get_workflow_run_next_step as _get_workflow_run_next_step,
)
from rivus.mcp.workflows.service import (
    get_workflow_run_state as _get_workflow_run_state,
)
from rivus.mcp.workflows.service import (
    list_workflows as _list_workflows,
)
from rivus.mcp.workflows.service import (
    record_workflow_event as _record_workflow_event,
)
from rivus.mcp.workflows.store import (
    WorkflowRunForbiddenError,
    WorkflowRunNotFoundError,
    WorkflowRunStorageError,
)

_WORKFLOW_AUTH_REQUIRED_MESSAGE = "Workflow tools require an authenticated Rivus user"


@dataclass(frozen=True)
class WorkflowPayloadParseResult:
    payload: Mapping[str, object] | None
    error_message: str | None


@_log_tool
def list_workflows(workspace_id: str) -> str:
    """List packaged MCP workflow DAGs for the authenticated user context."""
    user_id = _authenticated_user_id_or_error()
    if user_id is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, _WORKFLOW_AUTH_REQUIRED_MESSAGE)
    if not workspace_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "workspace_id is required")
    try:
        return ok_envelope(
            {
                "workflows": [
                    _dump_model(workflow_summary_response(dag)) for dag in _list_workflows()
                ]
            }
        )
    except WorkflowResourceError as exc:
        return _error_response(ErrorCode.INTERNAL_ERROR, str(exc))


@_log_tool
def get_workflow_dag(workspace_id: str, workflow_id: str, dag_version: int) -> str:
    """Return the typed DAG for one MCP workflow."""
    user_id = _authenticated_user_id_or_error()
    if user_id is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, _WORKFLOW_AUTH_REQUIRED_MESSAGE)
    if not workspace_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "workspace_id is required")
    if not workflow_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "workflow_id is required")
    if dag_version <= 0:
        return _error_response(ErrorCode.INVALID_REQUEST, "dag_version must be a positive integer")
    try:
        dag = _get_workflow_dag_version(workflow_id, dag_version)
        return ok_envelope({"workflow_dag": _dump_model(workflow_dag_response(dag))})
    except WorkflowResourceError as exc:
        if "dag_version" in str(exc):
            return _error_response(ErrorCode.NOT_FOUND, WORKFLOW_DAG_VERSION_NOT_FOUND_ERROR)
        return _error_response(ErrorCode.INTERNAL_ERROR, str(exc))


@_log_tool
def create_workflow_run(
    workflow_id: str,
    workspace_id: str,
    dag_version: int,
    research_executor: str,
    idempotency_key: str,
) -> str:
    """Create a durable workflow run for the selected alpha research executor."""
    user_id = _authenticated_user_id_or_error()
    if user_id is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, _WORKFLOW_AUTH_REQUIRED_MESSAGE)
    if not workflow_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "workflow_id is required")
    if not workspace_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "workspace_id is required")
    if dag_version <= 0:
        return _error_response(ErrorCode.INVALID_REQUEST, "dag_version must be a positive integer")
    try:
        parsed_executor = WorkflowResearchExecutor(research_executor)
    except ValueError:
        return _error_response(
            ErrorCode.INVALID_REQUEST, f"invalid research_executor: {research_executor}"
        )
    try:
        run = _create_workflow_run(
            workflow_id,
            user_id,
            workspace_id,
            dag_version,
            parsed_executor,
            idempotency_key,
        )
        return ok_envelope({"workflow_run": _dump_model(workflow_run_response(run))})
    except (WorkflowResourceError, ValueError) as exc:
        return _error_response(ErrorCode.INTERNAL_ERROR, str(exc))


@_log_tool
def get_workflow_run(workspace_id: str, workflow_run_id: str) -> str:
    """Load a durable workflow run for the authenticated owner."""
    user_id = _authenticated_user_id_or_error()
    if user_id is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, _WORKFLOW_AUTH_REQUIRED_MESSAGE)
    if not workspace_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "workspace_id is required")
    if not workflow_run_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "workflow_run_id is required")
    try:
        run = _get_workflow_run(user_id, workspace_id, workflow_run_id)
        return ok_envelope({"workflow_run": _dump_model(workflow_run_response(run))})
    except WorkflowRunNotFoundError:
        return _error_response(ErrorCode.NOT_FOUND, WORKFLOW_RUN_NOT_FOUND_ERROR)
    except WorkflowRunForbiddenError:
        return _error_response(ErrorCode.OWNERSHIP_MISMATCH, WORKFLOW_RUN_FORBIDDEN_ERROR)
    except (WorkflowRunStorageError, ValueError) as exc:
        return _error_response(ErrorCode.INTERNAL_ERROR, str(exc))


@_log_tool
def get_workflow_state(workspace_id: str, workflow_run_id: str) -> str:
    """Evaluate workflow state from durable run events."""
    user_id = _authenticated_user_id_or_error()
    if user_id is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, _WORKFLOW_AUTH_REQUIRED_MESSAGE)
    if not workspace_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "workspace_id is required")
    if not workflow_run_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "workflow_run_id is required")
    try:
        run = _get_workflow_run(user_id, workspace_id, workflow_run_id)
        states = _get_workflow_run_state(user_id, workspace_id, workflow_run_id)
        next_step = _get_workflow_run_next_step(user_id, workspace_id, workflow_run_id)
        return ok_envelope(
            {
                "workflow_state": _dump_model(
                    workflow_state_response(run, run.dag_snapshot, states, next_step)
                )
            }
        )
    except WorkflowResourceError as exc:
        return _error_response(ErrorCode.INTERNAL_ERROR, str(exc))
    except WorkflowRunNotFoundError:
        return _error_response(ErrorCode.NOT_FOUND, WORKFLOW_RUN_NOT_FOUND_ERROR)
    except WorkflowRunForbiddenError:
        return _error_response(ErrorCode.OWNERSHIP_MISMATCH, WORKFLOW_RUN_FORBIDDEN_ERROR)
    except (WorkflowRunStorageError, ValueError) as exc:
        return _error_response(ErrorCode.INTERNAL_ERROR, str(exc))


@_log_tool
def get_workflow_next_step(workspace_id: str, workflow_run_id: str) -> str:
    """Return the next recommended workflow step for a durable run."""
    user_id = _authenticated_user_id_or_error()
    if user_id is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, _WORKFLOW_AUTH_REQUIRED_MESSAGE)
    if not workspace_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "workspace_id is required")
    if not workflow_run_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "workflow_run_id is required")
    try:
        run = _get_workflow_run(user_id, workspace_id, workflow_run_id)
        next_step = _get_workflow_run_next_step(user_id, workspace_id, workflow_run_id)
        return ok_envelope({"next_step": _dump_model(workflow_next_step_response(next_step, run))})
    except WorkflowResourceError as exc:
        return _error_response(ErrorCode.INTERNAL_ERROR, str(exc))
    except WorkflowRunNotFoundError:
        return _error_response(ErrorCode.NOT_FOUND, WORKFLOW_RUN_NOT_FOUND_ERROR)
    except WorkflowRunForbiddenError:
        return _error_response(ErrorCode.OWNERSHIP_MISMATCH, WORKFLOW_RUN_FORBIDDEN_ERROR)
    except (WorkflowRunStorageError, ValueError) as exc:
        return _error_response(ErrorCode.INTERNAL_ERROR, str(exc))


@_log_tool
def record_workflow_event(
    workspace_id: str,
    workflow_run_id: str,
    event_type: str,
    node_id: str,
    artifact_id: str,
    payload: Mapping[str, object] | str,
    idempotency_key: str,
) -> str:
    """Record a workflow event payload for the authenticated run owner."""
    user_id = _authenticated_user_id_or_error()
    if user_id is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, _WORKFLOW_AUTH_REQUIRED_MESSAGE)
    if not workspace_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "workspace_id is required")
    if not workflow_run_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "workflow_run_id is required")
    if not node_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "node_id is required")
    if not artifact_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "artifact_id is required")
    parsed_payload = _parse_payload(payload)
    if parsed_payload.error_message is not None:
        return _error_response(ErrorCode.INVALID_REQUEST, parsed_payload.error_message)
    if parsed_payload.payload is None:
        return _error_response(ErrorCode.INVALID_REQUEST, "payload must be a JSON object")
    try:
        parsed_event_type = WorkflowEventType(event_type)
    except ValueError:
        return _error_response(ErrorCode.INVALID_REQUEST, f"invalid event_type: {event_type}")
    try:
        run = _record_workflow_event(
            user_id,
            workspace_id,
            workflow_run_id,
            parsed_event_type,
            node_id,
            artifact_id,
            parsed_payload.payload,
            idempotency_key,
        )
        return ok_envelope({"workflow_run": _dump_model(workflow_run_response(run))})
    except WorkflowResourceError as exc:
        return _error_response(ErrorCode.INTERNAL_ERROR, str(exc))
    except WorkflowRunNotFoundError:
        return _error_response(ErrorCode.NOT_FOUND, WORKFLOW_RUN_NOT_FOUND_ERROR)
    except WorkflowRunForbiddenError:
        return _error_response(ErrorCode.OWNERSHIP_MISMATCH, WORKFLOW_RUN_FORBIDDEN_ERROR)
    except (WorkflowRunStorageError, ValueError) as exc:
        return _error_response(ErrorCode.INTERNAL_ERROR, str(exc))


@_log_tool
def get_workflow_lineage(workspace_id: str, workflow_run_id: str) -> str:
    """Return artifact lineage events for a durable workflow run."""
    user_id = _authenticated_user_id_or_error()
    if user_id is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, _WORKFLOW_AUTH_REQUIRED_MESSAGE)
    if not workspace_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "workspace_id is required")
    if not workflow_run_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "workflow_run_id is required")
    try:
        run = _get_workflow_run(user_id, workspace_id, workflow_run_id)
        events = _get_workflow_run_lineage(user_id, workspace_id, workflow_run_id)
        return ok_envelope(
            {"events": [_dump_model(workflow_event_response(event, run)) for event in events]}
        )
    except WorkflowRunNotFoundError:
        return _error_response(ErrorCode.NOT_FOUND, WORKFLOW_RUN_NOT_FOUND_ERROR)
    except WorkflowRunForbiddenError:
        return _error_response(ErrorCode.OWNERSHIP_MISMATCH, WORKFLOW_RUN_FORBIDDEN_ERROR)
    except (WorkflowRunStorageError, ValueError) as exc:
        return _error_response(ErrorCode.INTERNAL_ERROR, str(exc))


def _authenticated_user_id_or_error() -> str | None:
    user_id = _session_user_id()
    if not user_id:
        return None
    return user_id


def _parse_payload(payload: Mapping[str, object] | str) -> WorkflowPayloadParseResult:
    # typed-product-ignore: MCP tool payloads arrive as raw JSON boundary values.
    if isinstance(payload, str):
        try:
            decoded = json.loads(payload)
        except json.JSONDecodeError as exc:
            return WorkflowPayloadParseResult(
                payload=None,
                error_message=f"payload must be a JSON object: {exc.msg}",
            )
        # typed-product-ignore: MCP tool payload JSON is validated at the boundary.
        if not isinstance(decoded, dict):
            return WorkflowPayloadParseResult(
                payload=None,
                error_message="payload must be a JSON object",
            )
        return WorkflowPayloadParseResult(payload=decoded, error_message=None)
    # typed-product-ignore: MCP tool payloads may be decoded raw JSON objects.
    if not isinstance(payload, Mapping):
        return WorkflowPayloadParseResult(
            payload=None,
            error_message="payload must be a JSON object",
        )
    return WorkflowPayloadParseResult(payload=payload, error_message=None)


def _dump_model(model: BaseModel) -> dict[str, object]:
    return model.model_dump(mode="json")
