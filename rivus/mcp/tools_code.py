"""MCP tools for user-scoped custom code artifacts."""

from typing import Optional

from flow_framework.v3.paths import get_storage_backend
from rivus.alpha_source_store import (
    decode_user_id_from_source_ref,
    materialize_alpha_source_version,
    read_alpha_source_version_metadata,
)
from rivus.artifact_type import ArtifactType
from rivus.mcp.contracts import ErrorCode, ok_envelope
from rivus.mcp.tools_base import (
    _INTERNAL_RESEARCH_USER_PREFIXES,
    _campaign_metadata,
    _error_response,
    _log_tool,
    _research_relay_campaign_key,
    _session_user_id,
    effective_owner_user_id,
)
from rivus.user_code_service import submit_user_code_version
from rivus.user_storage import open_user_storage_backend
from rivus.worldviews import resolve_worldview_bar_frequency

_MAX_USER_CODE_BYTES = 65_536


def _active_user_id() -> Optional[str]:
    user_id = _session_user_id().strip()
    return user_id or None


def _require_local_agent_lifecycle(campaign_id: str) -> None:
    """Reject a non-relay ``submit_user_code`` against a non-local-agent campaign.

    Scoped to ``submit_user_code`` deliberately: the shared
    ``effective_owner_user_id`` chokepoint must NOT carry this check, or
    chat-driven ``dispatch_eval`` / ``run_backtest`` would newly reject every
    cloud-lifecycle campaign.
    """
    # Function-local: rivus.server imports rivus.mcp.http -> rivus.mcp.server ->
    # tools_research -> this module at module-load time, so a top-level import
    # here would be circular (same reasoning as campaign_drafts.py::to_meta(),
    # which stamps the value this reads).
    import rivus.server as _server

    meta = _campaign_metadata(campaign_id)
    lifecycle_owner = str(meta.get(_server.LIFECYCLE_OWNER_FIELD) or "").strip()
    if lifecycle_owner != _server.LIFECYCLE_OWNER_LOCAL_AGENT:
        raise PermissionError(
            "campaign_id can only be used by the owning user for local-agent campaigns"
        )


def _effective_submission_user_id(session_user_id: str, campaign_id: Optional[str]) -> str:
    if not campaign_id:
        return session_user_id
    owner_user_id = effective_owner_user_id(session_user_id, campaign_id)
    if not session_user_id.startswith(_INTERNAL_RESEARCH_USER_PREFIXES):
        _require_local_agent_lifecycle(campaign_id)
    return owner_user_id


def _session_may_read_user_code(
    session_user_id: str,
    owner_user_id: str,
    campaign_id: str | None,
) -> bool:
    """Allow the owner, or a research relay scoped to the artifact's campaign."""
    if session_user_id == owner_user_id:
        return True
    relay_key = _research_relay_campaign_key(session_user_id)
    if relay_key is None:
        return False
    # typed-product-ignore: metadata boundary may omit optional campaign_id.
    if not isinstance(campaign_id, str) or not campaign_id.strip():
        return False
    return campaign_id.replace("-", "_") == relay_key


@_log_tool
def submit_user_code(
    artifact_type: str,
    artifact_id: str,
    rel_path: str,
    source_code: str,
    class_name: str,
    worldview_id: Optional[str] = None,
    campaign_id: Optional[str] = None,
    bar_frequency: Optional[str] = None,
) -> str:
    """Submit user-owned code into the private workspace and return a source ref.

    ``rel_path`` is relative to ``<user_id>_strategies/``. The source is written
    into the user's workspace, committed when the workspace is a git repository,
    snapshotted into immutable source storage, and returned as ``source_ref``.
    Evaluation tools should consume that ``source_ref`` instead of receiving raw
    code bodies.

    ``bar_frequency`` is the worldview bar frequency; it is threaded into
    ml_feature interface validation so an AlphaFamily authored for a 4h/1d
    worldview is validated against that frequency instead of a hardcoded 1h.
    """
    session_user_id = _active_user_id()
    if not session_user_id:
        return _error_response(
            ErrorCode.AUTH_REQUIRED, "User session not initialized — please authenticate first"
        )
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if not isinstance(source_code, str):
        return _error_response(ErrorCode.INVALID_REQUEST, "source_code must be a string")
    if len(source_code.encode("utf-8")) > _MAX_USER_CODE_BYTES:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            f"source_code too large ({len(source_code.encode('utf-8'))} bytes); "
            f"max {_MAX_USER_CODE_BYTES}"
        )

    try:
        user_id = _effective_submission_user_id(session_user_id, campaign_id)
    except (PermissionError, ValueError) as exc:
        return _error_response(ErrorCode.OWNERSHIP_MISMATCH, str(exc))

    metadata_backend = open_user_storage_backend(user_id)
    resolved_worldview_id = worldview_id
    # ADR-195: bar_frequency is a property of the worldview the artifact is
    # authored for, and is NEVER guessed. An explicit argument always wins.
    #
    # Only ml_feature validation consumes it (its smoke context is built at that
    # frequency), so only ml_feature resolves it from the worldview. An alpha or
    # strategy source blob is not frequency-determined: resolving one for those
    # types would add a failure mode -- an unreachable or absent worldview would
    # refuse a submission whose validation never reads the value. When it is
    # genuinely needed and genuinely absent, the ml_feature branch of
    # ``validate_artifact_interface`` raises with an actionable message.
    resolved_bar_frequency: Optional[str]
    if isinstance(bar_frequency, str) and bar_frequency.strip():
        resolved_bar_frequency = bar_frequency.strip()
    elif resolved_worldview_id and artifact_type == ArtifactType.ML_FEATURE:
        resolved_bar_frequency = resolve_worldview_bar_frequency(
            resolved_worldview_id, user_id=user_id
        )
    else:
        resolved_bar_frequency = None
    try:
        version = submit_user_code_version(
            user_id=user_id,
            artifact_type=artifact_type,
            artifact_id=artifact_id,
            source_code=source_code,
            rel_path=rel_path,
            class_name=class_name,
            metadata_backend=metadata_backend,
            object_backend=get_storage_backend(),
            campaign_id=campaign_id,
            worldview_id=resolved_worldview_id,
            commit_message=f"{artifact_type}: submit {artifact_id}",
            bar_frequency=resolved_bar_frequency,
        )
    except (RuntimeError, ValueError) as exc:
        return _error_response(ErrorCode.INTERNAL_ERROR, str(exc))

    return ok_envelope(
        {
            "artifact_type": version.artifact_type.value,
            "artifact_id": version.artifact_id,
            "source_ref": version.source_ref,
            "source_version_id": version.version_id,
            "source_object_key": version.object_key,
            "code_hash": version.code_hash,
            "rel_path": version.rel_path,
            "module_path": version.module_path,
            "class_name": version.class_name,
            "entrypoint": f"{version.module_path}:{version.class_name}",
            "alpha_family": f"{version.module_path}:{version.class_name}",
            "git_commit": version.git_commit,
            "worldview_id": resolved_worldview_id,
            "user_id": user_id,
            "session_user_id": session_user_id,
            "campaign_id": campaign_id,
        }
    )


@_log_tool
def get_user_code(source_ref: str) -> str:
    """Return the immutable user-authored source and metadata for a source ref.

    Read counterpart to :func:`submit_user_code`. The owner partition is decoded
    from ``source_ref`` so the immutable metadata record is read from the correct
    per-user store; access is allowed only for the owning user or a trusted
    internal research relay session. The verified (sha256-checked) source body is
    returned alongside metadata fields symmetric with ``submit_user_code``.
    """
    session_user_id = _active_user_id()
    if not session_user_id:
        return _error_response(
            ErrorCode.AUTH_REQUIRED, "User session not initialized — please authenticate first"
        )
    # typed-product-ignore: MCP boundary validates untyped JSON input.
    if not isinstance(source_ref, str) or not source_ref.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "source_ref is required")

    try:
        owner_user_id = decode_user_id_from_source_ref(source_ref)
    except ValueError as exc:
        return _error_response(ErrorCode.INVALID_REQUEST, str(exc))

    metadata_backend = open_user_storage_backend(owner_user_id)
    object_backend = get_storage_backend()
    try:
        metadata = read_alpha_source_version_metadata(
            source_ref=source_ref, metadata_backend=metadata_backend
        )
    except (FileNotFoundError, ValueError) as exc:
        return _error_response(
            ErrorCode.NOT_FOUND if isinstance(exc, FileNotFoundError) else ErrorCode.INVALID_REQUEST,
            str(exc),
        )

    owner = str(metadata["user_id"])
    campaign_id = metadata.get("campaign_id")
    if not _session_may_read_user_code(session_user_id, owner, campaign_id):
        return _error_response(
            ErrorCode.OWNERSHIP_MISMATCH, "source_ref belongs to a different Rivus user"
        )

    try:
        source_code = materialize_alpha_source_version(
            source_ref=source_ref,
            expected_code_hash=str(metadata["code_hash"]),
            metadata_backend=metadata_backend,
            object_backend=object_backend,
        )
    except (FileNotFoundError, ValueError) as exc:
        return _error_response(
            ErrorCode.NOT_FOUND if isinstance(exc, FileNotFoundError) else ErrorCode.INVALID_REQUEST,
            str(exc),
        )

    module_path = str(metadata["module_path"])
    class_name = str(metadata["class_name"])
    return ok_envelope(
        {
            "source_ref": source_ref,
            "artifact_id": metadata["alpha_id"],
            "artifact_type": metadata["artifact_type"],
            "source_version_id": metadata["version_id"],
            "code_hash": metadata["code_hash"],
            "module_path": module_path,
            "class_name": class_name,
            "entrypoint": f"{module_path}:{class_name}",
            "campaign_id": campaign_id,
            "worldview_id": metadata.get("worldview_id"),
            "created_at": metadata["created_at"],
            "user_id": owner,
            "session_user_id": session_user_id,
            "source_code": source_code,
        }
    )
