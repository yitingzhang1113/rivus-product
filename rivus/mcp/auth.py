"""Authenticated context helpers for Rivus MCP tool calls."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from rivus.auth import (
    UserTokenIdentity,
    UserTokenValidationStatus,
    validate_user_token_identity,
)
from rivus.session_context import (
    reset_current_session_auth_token,
    reset_current_session_user_id,
    set_current_session_auth_token,
    set_current_session_user_id,
)


class McpAuthError(ValueError):
    """Raised when an MCP caller supplies an invalid Rivus user token."""


def _server():
    """Late-bound server module reference to avoid MCP import cycles."""
    import rivus.server as server

    return server


@contextmanager
def bind_rivus_user_token(token: str) -> Iterator[UserTokenIdentity]:
    """Validate ``token`` and bind its user identity for one MCP call context."""
    validation = validate_user_token_identity(token, _server()._user_registry.get_by_id)
    if validation.status is UserTokenValidationStatus.MISSING_OR_INVALID:
        raise McpAuthError("Missing or invalid token")
    if validation.status is UserTokenValidationStatus.UNKNOWN_USER:
        raise McpAuthError("Unknown user")
    if validation.identity is None:
        raise McpAuthError("Missing or invalid token")

    user_context_token = set_current_session_user_id(validation.identity.user_id)
    auth_context_token = set_current_session_auth_token(token)
    try:
        yield validation.identity
    finally:
        reset_current_session_auth_token(auth_context_token)
        reset_current_session_user_id(user_context_token)


def invoke_authenticated_mcp_tool(
    token: str,
    tool: Callable[..., str],
    arguments: Mapping[str, Any],
) -> str:
    """Invoke a registered MCP tool under a validated Rivus user-token context."""
    with bind_rivus_user_token(token):
        return tool(**dict(arguments))
