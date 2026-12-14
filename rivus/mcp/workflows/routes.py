"""FastAPI routes for Rivus MCP workflow guidance."""

from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException, Query

from rivus.auth import extract_rivus_user, extract_session_user
from rivus.mcp.workflows.constants import (
    WORKFLOW_RUN_FORBIDDEN_ERROR,
    WORKFLOW_RUN_NOT_FOUND_ERROR,
)
from rivus.mcp.workflows.contracts import (
    NextStepResponse,
    WorkflowDAGResponse,
    WorkflowEventRecordRequest,
    WorkflowEventResponse,
    WorkflowNodeStateResponse,
    WorkflowRunCreateRequest,
    WorkflowRunResponse,
    WorkflowStateResponse,
    WorkflowSummaryResponse,
)
from rivus.mcp.workflows.resource_adapter import WorkflowResourceError
from rivus.mcp.workflows.serializers import (
    workflow_dag_response,
    workflow_event_response,
    workflow_next_step_response,
    workflow_node_state_response,
    workflow_run_response,
    workflow_state_response,
    workflow_summary_response,
)
from rivus.mcp.workflows.service import (
    create_workflow_run,
    get_workflow_dag,
    get_workflow_dag_version,
    get_workflow_run,
    get_workflow_run_current_stage,
    get_workflow_run_lineage,
    get_workflow_run_next_step,
    get_workflow_run_state,
    list_workflows,
    record_workflow_event,
)
from rivus.mcp.workflows.store import WorkflowRunForbiddenError, WorkflowRunNotFoundError

router = APIRouter(prefix="/api/mcp", tags=["mcp-workflows"])


@router.get("/workflows", response_model=list[WorkflowSummaryResponse])
async def api_list_workflows() -> list[WorkflowSummaryResponse]:
    try:
        return [workflow_summary_response(dag) for dag in list_workflows()]
    except WorkflowResourceError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/workflows/{workflow_id}/dag", response_model=WorkflowDAGResponse)
async def api_get_workflow_dag(
    workflow_id: str,
    dag_version: int | None = Query(default=None, gt=0),
) -> WorkflowDAGResponse:
    try:
        if dag_version is None:
            return workflow_dag_response(get_workflow_dag(workflow_id))
        return workflow_dag_response(get_workflow_dag_version(workflow_id, dag_version))
    except WorkflowResourceError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/workflow-runs", response_model=WorkflowRunResponse)
async def api_create_workflow_run(
    request: WorkflowRunCreateRequest,
    x_session_id: str | None = Header(None, alias="X-Session-Id"),
    x_rivus_token: str | None = Header(None, alias="X-Rivus-Token"),
) -> WorkflowRunResponse:
    caller_user_id = _resolve_required_caller_user_id(x_session_id, x_rivus_token)
    _enforce_create_user_id(request.user_id, caller_user_id)
    try:
        return workflow_run_response(
            create_workflow_run(
                request.workflow_id,
                caller_user_id,
                request.workspace_id,
                request.dag_version,
                request.research_executor,
                request.idempotency_key,
            )
        )
    except WorkflowResourceError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/workflow-runs/{run_id}", response_model=WorkflowRunResponse)
async def api_get_workflow_run(
    run_id: str,
    workspace_id: str = Query(..., min_length=1),
    x_session_id: str | None = Header(None, alias="X-Session-Id"),
    x_rivus_token: str | None = Header(None, alias="X-Rivus-Token"),
) -> WorkflowRunResponse:
    caller_user_id = _resolve_required_caller_user_id(x_session_id, x_rivus_token)
    try:
        run = get_workflow_run(caller_user_id, workspace_id, run_id)
    except WorkflowRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=WORKFLOW_RUN_NOT_FOUND_ERROR) from exc
    except WorkflowRunForbiddenError as exc:
        raise HTTPException(status_code=403, detail=WORKFLOW_RUN_FORBIDDEN_ERROR) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return workflow_run_response(run)


@router.get("/workflow-runs/{run_id}/state", response_model=WorkflowStateResponse)
async def api_get_workflow_run_state(
    run_id: str,
    workspace_id: str = Query(..., min_length=1),
    x_session_id: str | None = Header(None, alias="X-Session-Id"),
    x_rivus_token: str | None = Header(None, alias="X-Rivus-Token"),
) -> WorkflowStateResponse:
    caller_user_id = _resolve_required_caller_user_id(x_session_id, x_rivus_token)
    try:
        run = get_workflow_run(caller_user_id, workspace_id, run_id)
        states = get_workflow_run_state(caller_user_id, workspace_id, run_id)
        next_step = get_workflow_run_next_step(caller_user_id, workspace_id, run_id)
    except WorkflowRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=WORKFLOW_RUN_NOT_FOUND_ERROR) from exc
    except WorkflowRunForbiddenError as exc:
        raise HTTPException(status_code=403, detail=WORKFLOW_RUN_FORBIDDEN_ERROR) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return workflow_state_response(run, run.dag_snapshot, states, next_step)


@router.get("/workflow-runs/{run_id}/current-stage", response_model=WorkflowNodeStateResponse)
async def api_get_workflow_run_current_stage(
    run_id: str,
    workspace_id: str = Query(..., min_length=1),
    x_session_id: str | None = Header(None, alias="X-Session-Id"),
    x_rivus_token: str | None = Header(None, alias="X-Rivus-Token"),
) -> WorkflowNodeStateResponse:
    caller_user_id = _resolve_required_caller_user_id(x_session_id, x_rivus_token)
    try:
        return workflow_node_state_response(
            get_workflow_run_current_stage(caller_user_id, workspace_id, run_id)
        )
    except WorkflowRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=WORKFLOW_RUN_NOT_FOUND_ERROR) from exc
    except WorkflowRunForbiddenError as exc:
        raise HTTPException(status_code=403, detail=WORKFLOW_RUN_FORBIDDEN_ERROR) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/workflow-runs/{run_id}/next-step", response_model=NextStepResponse)
async def api_get_workflow_run_next_step(
    run_id: str,
    workspace_id: str = Query(..., min_length=1),
    x_session_id: str | None = Header(None, alias="X-Session-Id"),
    x_rivus_token: str | None = Header(None, alias="X-Rivus-Token"),
) -> NextStepResponse:
    caller_user_id = _resolve_required_caller_user_id(x_session_id, x_rivus_token)
    try:
        run = get_workflow_run(caller_user_id, workspace_id, run_id)
        return workflow_next_step_response(
            get_workflow_run_next_step(caller_user_id, workspace_id, run_id),
            run,
        )
    except WorkflowRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=WORKFLOW_RUN_NOT_FOUND_ERROR) from exc
    except WorkflowRunForbiddenError as exc:
        raise HTTPException(status_code=403, detail=WORKFLOW_RUN_FORBIDDEN_ERROR) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/workflow-runs/{run_id}/events", response_model=WorkflowRunResponse)
async def api_record_workflow_event(
    run_id: str,
    request: WorkflowEventRecordRequest,
    x_session_id: str | None = Header(None, alias="X-Session-Id"),
    x_rivus_token: str | None = Header(None, alias="X-Rivus-Token"),
) -> WorkflowRunResponse:
    caller_user_id = _resolve_required_caller_user_id(x_session_id, x_rivus_token)
    try:
        return workflow_run_response(
            record_workflow_event(
                caller_user_id,
                request.workspace_id,
                run_id,
                request.event_type,
                request.node_id,
                request.artifact_id,
                request.payload,
                request.idempotency_key,
            )
        )
    except WorkflowRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=WORKFLOW_RUN_NOT_FOUND_ERROR) from exc
    except WorkflowRunForbiddenError as exc:
        raise HTTPException(status_code=403, detail=WORKFLOW_RUN_FORBIDDEN_ERROR) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/workflow-runs/{run_id}/lineage", response_model=list[WorkflowEventResponse])
async def api_get_workflow_run_lineage(
    run_id: str,
    workspace_id: str = Query(..., min_length=1),
    x_session_id: str | None = Header(None, alias="X-Session-Id"),
    x_rivus_token: str | None = Header(None, alias="X-Rivus-Token"),
) -> list[WorkflowEventResponse]:
    caller_user_id = _resolve_required_caller_user_id(x_session_id, x_rivus_token)
    try:
        run = get_workflow_run(caller_user_id, workspace_id, run_id)
        return [
            workflow_event_response(event, run)
            for event in get_workflow_run_lineage(caller_user_id, workspace_id, run_id)
        ]
    except WorkflowRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=WORKFLOW_RUN_NOT_FOUND_ERROR) from exc
    except WorkflowRunForbiddenError as exc:
        raise HTTPException(status_code=403, detail=WORKFLOW_RUN_FORBIDDEN_ERROR) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _resolve_optional_caller_user_id(
    x_session_id: str | None,
    x_rivus_token: str | None,
) -> str | None:
    if x_rivus_token:
        user_id = extract_rivus_user(x_rivus_token)
        if user_id is None:
            raise HTTPException(status_code=401, detail="invalid_workflow_user_token")
        return user_id
    if x_session_id:
        user_id = extract_session_user(x_session_id)
        if user_id is None:
            raise HTTPException(status_code=401, detail="invalid_workflow_session")
        return user_id
    return None


def _resolve_required_caller_user_id(
    x_session_id: str | None,
    x_rivus_token: str | None,
) -> str:
    caller_user_id = _resolve_optional_caller_user_id(x_session_id, x_rivus_token)
    if caller_user_id is None:
        raise HTTPException(status_code=401, detail="workflow_user_required")
    return caller_user_id


def _enforce_create_user_id(request_user_id: str | None, caller_user_id: str) -> None:
    if request_user_id and request_user_id != caller_user_id:
        raise HTTPException(status_code=403, detail="workflow_user_mismatch")
