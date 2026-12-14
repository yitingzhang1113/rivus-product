"""Authentication MCP tools for Rivus user JWTs."""

from __future__ import annotations

import time
from collections import deque
from threading import Lock
from typing import Final

from rivus.auth import (
    LoginInputValidationStatus,
    UserTokenValidationStatus,
    authenticate_user_login,
    validate_login_input,
    validate_user_token_identity,
)
from rivus.mcp.contracts import ErrorCode, ok_envelope
from rivus.mcp.tools_base import _error_response, _log_tool

_MCP_LOGIN_RATE_LIMIT_WINDOW_SECONDS: Final[float] = 60.0
_MCP_LOGIN_RATE_LIMIT_MAX_ATTEMPTS: Final[int] = 10
_MCP_LOGIN_RATE_LIMIT_MESSAGE: Final[str] = "Too many login attempts; try again later"
_MCP_LOGIN_GLOBAL_RATE_KEY: Final[str] = "__rivus_mcp_login_global__"

# Sliding-window limiter for the pre-auth OAuth state-creating endpoints
# (dynamic client registration, authorize, device authorization). It reuses the
# same lock, attempt map, window, and pruning primitives as the password-login
# limiter but lives in its own key namespace so an OAuth-endpoint burst and a
# password-login burst never share a bucket. The per-identity cap comfortably
# clears a legitimate handshake (register + authorize + one device-authorize is
# three requests; RFC 8628 device-token *polling* hits a different, unlimited
# endpoint), while the global cap bounds the aggregate state-creation rate on
# the single hosted MCP task regardless of how many distinct identities appear.
_MCP_OAUTH_STATE_RATE_LIMIT_MAX_ATTEMPTS: Final[int] = 30
_MCP_OAUTH_STATE_GLOBAL_RATE_LIMIT_MAX_ATTEMPTS: Final[int] = 300
_MCP_OAUTH_STATE_GLOBAL_RATE_KEY: Final[str] = "__rivus_mcp_oauth_state_global__"
_MCP_OAUTH_STATE_RATE_LIMIT_MESSAGE: Final[str] = "Too many OAuth requests; slow down and retry"

# Per-source-IP sliding-window limiter for ``POST /register`` (ADR-064,
# defense-in-depth on top of the global state limiter and the ephemeral
# ``clients`` capacity cap). The registration endpoint mints a server-side
# ``client_id`` and exposes no stable per-caller identity to the provider, so
# ``allow_mcp_oauth_state_request`` buckets every registration under one global
# sentinel; this limiter adds a per-IP bucket so a single flooding source is
# throttled without touching legitimate callers behind different IPs. The cap is
# generous — a real client registers once, so 20/min per IP never trips a
# legitimate registration while still bounding an abusive burst.
_MCP_REGISTER_IP_RATE_LIMIT_MAX_ATTEMPTS: Final[int] = 20
_MCP_REGISTER_IP_RATE_LIMIT_MESSAGE: Final[str] = "Too many registrations; slow down and retry"

_mcp_login_rate_lock = Lock()
_mcp_login_attempts: dict[str, deque[float]] = {}


MCP_LOGIN_RATE_LIMIT_MESSAGE: Final[str] = _MCP_LOGIN_RATE_LIMIT_MESSAGE
MCP_OAUTH_STATE_RATE_LIMIT_MESSAGE: Final[str] = _MCP_OAUTH_STATE_RATE_LIMIT_MESSAGE
MCP_REGISTER_IP_RATE_LIMIT_MESSAGE: Final[str] = _MCP_REGISTER_IP_RATE_LIMIT_MESSAGE


def _server():
    """Late-bound server module reference to avoid MCP import cycles."""
    import rivus.server as server

    return server


def _mcp_login_rate_keys(username: str) -> tuple[str, str]:
    # Namespace the per-user key so it can never collide with another limiter's
    # identity key in the shared ``_mcp_login_attempts`` map (e.g. the OAuth-state
    # limiter's ``oauth-state:<client-id>``). The separation is unconditional
    # rather than relying on no username ever equaling another namespace's key.
    return (_MCP_LOGIN_GLOBAL_RATE_KEY, f"login:{username.casefold()}")


def _prune_attempts(attempts: deque[float], now: float) -> None:
    while attempts and now - attempts[0] >= _MCP_LOGIN_RATE_LIMIT_WINDOW_SECONDS:
        attempts.popleft()


def _allow_mcp_login_attempt(username: str) -> bool:
    now = time.monotonic()
    keys = _mcp_login_rate_keys(username)
    with _mcp_login_rate_lock:
        for key in keys:
            attempts = _mcp_login_attempts.setdefault(key, deque())
            _prune_attempts(attempts, now)
            if len(attempts) >= _MCP_LOGIN_RATE_LIMIT_MAX_ATTEMPTS:
                return False
        for key in keys:
            _mcp_login_attempts[key].append(now)
    return True


def allow_mcp_login_attempt(username: str) -> bool:
    """Return whether a Rivus MCP login attempt may proceed."""
    return _allow_mcp_login_attempt(username)


def _mcp_oauth_state_rate_keys(identity: str) -> tuple[str, str]:
    return (_MCP_OAUTH_STATE_GLOBAL_RATE_KEY, f"oauth-state:{identity.casefold()}")


def _allow_mcp_oauth_state_request(identity: str) -> bool:
    now = time.monotonic()
    global_key, identity_key = _mcp_oauth_state_rate_keys(identity)
    with _mcp_login_rate_lock:
        global_attempts = _mcp_login_attempts.setdefault(global_key, deque())
        _prune_attempts(global_attempts, now)
        if len(global_attempts) >= _MCP_OAUTH_STATE_GLOBAL_RATE_LIMIT_MAX_ATTEMPTS:
            return False
        identity_attempts = _mcp_login_attempts.setdefault(identity_key, deque())
        _prune_attempts(identity_attempts, now)
        if len(identity_attempts) >= _MCP_OAUTH_STATE_RATE_LIMIT_MAX_ATTEMPTS:
            return False
        global_attempts.append(now)
        identity_attempts.append(now)
    return True


def _mcp_register_ip_rate_key(ip: str) -> str:
    return f"register-ip:{ip}"


def _allow_mcp_register_ip(ip: str) -> bool:
    now = time.monotonic()
    key = _mcp_register_ip_rate_key(ip)
    with _mcp_login_rate_lock:
        attempts = _mcp_login_attempts.setdefault(key, deque())
        _prune_attempts(attempts, now)
        if len(attempts) >= _MCP_REGISTER_IP_RATE_LIMIT_MAX_ATTEMPTS:
            return False
        attempts.append(now)
    return True


def allow_mcp_register_ip(ip: str) -> bool:
    """Return whether a ``POST /register`` from source ``ip`` may proceed.

    A per-source-IP sliding window (ADR-064) throttling a flooding source while
    leaving legitimate callers on other IPs untouched. The caller resolves the
    source IP from the trusted proxy hop (see :mod:`rivus.mcp.http`).
    """
    return _allow_mcp_register_ip(ip)


def allow_mcp_oauth_state_request(identity: str) -> bool:
    """Return whether a Rivus MCP OAuth state-creating request may proceed.

    ``identity`` is the OAuth ``client_id`` for the authorize and
    device-authorization endpoints (the stable pre-auth identity those endpoints
    carry); the dynamic-registration endpoint has no per-caller identity, so it
    passes a fixed sentinel and is bounded purely by the global window plus the
    registry's own hard capacity cap.
    """
    return _allow_mcp_oauth_state_request(identity)


@_log_tool
def auth_login(username: str, password: str) -> str:
    """Authenticate a Rivus user and return the canonical user JWT contract."""
    validation = validate_login_input(username, password)
    if validation.status is not LoginInputValidationStatus.VALID:
        return _error_response(ErrorCode.INVALID_REQUEST, validation.message)
    if validation.credentials is None:
        return _error_response(ErrorCode.INVALID_REQUEST, "Invalid login request")
    if not allow_mcp_login_attempt(validation.credentials.username):
        return _error_response(ErrorCode.AUTH_REQUIRED, MCP_LOGIN_RATE_LIMIT_MESSAGE)
    issued = authenticate_user_login(
        validation.credentials.username,
        validation.credentials.password,
        _server()._user_registry.verify,
    )
    if issued is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, "Invalid credentials")
    return ok_envelope(issued.to_dict())


@_log_tool
def auth_me(token: str) -> str:
    """Validate a Rivus user JWT and return the authenticated user identity."""
    validation = validate_user_token_identity(token, _server()._user_registry.get_by_id)
    if validation.status is UserTokenValidationStatus.MISSING_OR_INVALID:
        return _error_response(ErrorCode.AUTH_REQUIRED, "Missing or invalid token")
    if validation.status is UserTokenValidationStatus.UNKNOWN_USER:
        return _error_response(ErrorCode.AUTH_REQUIRED, "Unknown user")
    if validation.identity is None:
        return _error_response(ErrorCode.AUTH_REQUIRED, "Missing or invalid token")
    return ok_envelope(
        {
            "user_id": validation.identity.user_id,
            "username": validation.identity.username,
        }
    )
