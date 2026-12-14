"""Bearer token authentication for Rivus REST and WebSocket endpoints."""

import hashlib
import hmac
import logging
import os
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from typing import Any, Callable, Final, Mapping, Optional

import jwt
from fastapi import Header, HTTPException
from google.auth.transport import requests as google_auth_requests
from google.oauth2 import id_token as google_id_token

from rivus.config import is_dev_or_validate_env
from rivus.personal_access_token_store import (
    PAT_TOKEN_PREFIX,
    verify_personal_access_token,
)
from rivus.token_scopes import RivusTokenScope

logger = logging.getLogger("rivus.auth")


_server_secret: Optional[str] = None
_warned_short_secret = False
_warned_transient_secret = False


def _get_server_secret() -> str:
    """Return the current token secret, honoring env populated after import.

    ``RIVUS_SERVER_SECRET`` is mandatory in every production-like deployment:
    a transient per-process secret invalidates every issued token across a
    restart and breaks JWT verification across replicas. When the env var is
    unset the server fails loudly, except under ``local`` / ``validate`` mode
    where a transient secret is generated for developer convenience.
    """
    global _server_secret, _warned_short_secret, _warned_transient_secret
    env_secret = os.environ.get("RIVUS_SERVER_SECRET")
    if env_secret:
        if len(env_secret) < 32 and not _warned_short_secret:
            logger.warning(
                "RIVUS_SERVER_SECRET is shorter than 32 characters — "
                "use a high-entropy secret in production"
            )
            _warned_short_secret = True
        # INVARIANT: an environment-supplied secret is read from os.environ fresh
        # on every call and is never mirrored into `_server_secret` -- restoring
        # the environment (e.g. monkeypatch teardown) is sufficient to restore
        # this function's behavior, with no process-global left to reset.
        return env_secret

    if not is_dev_or_validate_env():
        raise RuntimeError(
            "RIVUS_SERVER_SECRET must be set outside local/validate mode. A "
            "transient per-process secret invalidates issued tokens on restart "
            "and breaks JWT verification across replicas — set a durable, "
            "high-entropy RIVUS_SERVER_SECRET for this deployment."
        )

    if _server_secret is None:
        _server_secret = secrets.token_hex(32)
        if not _warned_transient_secret:
            logger.warning(
                "RIVUS_SERVER_SECRET not set; using a transient in-process secret. "
                "Set RIVUS_SERVER_SECRET for tokens that survive restart."
            )
            _warned_transient_secret = True
    return _server_secret


_USER_TOKEN_TTL_SECONDS_ENV: Final[str] = "RIVUS_USER_TOKEN_TTL_SECONDS"
_DEFAULT_USER_TOKEN_TTL_SECONDS: Final[int] = 7 * 24 * 3600


def _get_user_token_ttl_seconds() -> int:
    raw = os.environ.get(_USER_TOKEN_TTL_SECONDS_ENV)
    if raw is None:
        return _DEFAULT_USER_TOKEN_TTL_SECONDS

    try:
        ttl_seconds = int(raw)
    except ValueError as exc:
        raise ValueError(
            f"{_USER_TOKEN_TTL_SECONDS_ENV} must be an integer number of seconds"
        ) from exc

    if ttl_seconds <= 0:
        raise ValueError(f"{_USER_TOKEN_TTL_SECONDS_ENV} must be greater than zero")

    return ttl_seconds


def create_token(session_id: str) -> str:
    """Create an HMAC-SHA256 token for the given session ID."""
    secret = _get_server_secret()
    return hmac.new(secret.encode(), session_id.encode(), hashlib.sha256).hexdigest()


def verify_token(session_id: str, token: str) -> bool:
    """Verify that a token matches the expected value for a session."""
    expected = create_token(session_id)
    return hmac.compare_digest(expected, token)


async def require_session_token(
    session_id: str,
    authorization: Optional[str] = Header(None),
) -> str:
    """FastAPI dependency: verify Bearer token for a session endpoint.

    Returns the session_id on success, raises HTTPException(401) on failure.
    """
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization header")
    token = authorization[len("Bearer ") :]
    if not verify_token(session_id, token):
        raise HTTPException(status_code=401, detail="Invalid token")
    return session_id


def _resolve_session_manager(manager: Optional[Any]) -> Optional[Any]:
    """Return the SessionManager to consult, defaulting to the server singleton.

    The default server-level singleton lives in ``rivus.server.session_manager``;
    we import it lazily to avoid a circular import (``rivus.server`` imports
    ``rivus.auth`` at module load).
    """
    if manager is not None:
        return manager
    from rivus.server import session_manager as default_manager

    return default_manager


def extract_session_user(
    session_id: Optional[str],
    manager: Optional[Any] = None,
) -> Optional[str]:
    """Return the ``user_id`` associated with ``session_id`` or None.

    Looks the session up in ``SessionManager`` (defaulting to the
    server-level singleton). Returns None for unknown / falsy session
    ids — callers decide whether that is an error or a fall-through to
    legacy unauthenticated behaviour.
    """
    if not session_id:
        return None
    resolved = _resolve_session_manager(manager)
    if resolved is None:
        return None
    session = resolved.get_session(session_id)
    if session is None:
        return None
    return getattr(session, "user_id", None)


# ---------------------------------------------------------------------------
# User-level JWT helpers (X-Rivus-Token header)
# ---------------------------------------------------------------------------
#
# These are deliberately separate from the chat-session HMAC tokens above.
# Chat-session tokens live on the ``Authorization: Bearer`` header and are
# validated against the SessionManager singleton (stateful). User-level
# JWTs live on the ``X-Rivus-Token`` header and are stateless — they
# encode (sub, username, iat, exp) signed with ``RIVUS_SERVER_SECRET``.
#
# ``RIVUS_SERVER_SECRET`` is mandatory outside local/validate mode (see
# ``_get_server_secret``): startup fails loudly when it is unset in a
# production-like deployment. Only local/validate mode falls back to a
# transient in-process secret.

_JWT_ALGORITHM = "HS256"
RIVUS_USER_TOKEN_HEADER: Final[str] = "X-Rivus-Token"
# Canonical 401 body for a missing/invalid user JWT. A signature-valid user JWT
# is accepted either as ``X-Rivus-Token`` or (via the server middleware) as
# ``Authorization: Bearer``, so both are named. Shared by ``rivus.routes.auth``
# (/auth/me) and ``rivus.mcp.oauth`` (/login/complete) to avoid duplicating the
# string.
MISSING_USER_TOKEN_DETAIL: Final[str] = (
    "Missing or invalid token; send the Rivus user JWT as the X-Rivus-Token "
    "header or as Authorization: Bearer <token>"
)
LOGIN_USERNAME_MIN_LENGTH: Final[int] = 1
LOGIN_USERNAME_MAX_LENGTH: Final[int] = 64
LOGIN_PASSWORD_MIN_LENGTH: Final[int] = 1
LOGIN_PASSWORD_MAX_LENGTH: Final[int] = 1024
# Token TTL (seconds) for access tokens issued by auth routes.
# This defaults to seven days unless the deployment sets
# ``RIVUS_USER_TOKEN_TTL_SECONDS`` (integer seconds).
USER_TOKEN_TTL_SECONDS: Final[int] = _get_user_token_ttl_seconds()
USER_TOKEN_TTL_HOURS: Final[int] = USER_TOKEN_TTL_SECONDS // 3600
GOOGLE_CLIENT_ID_ENV: Final[str] = "RIVUS_GOOGLE_CLIENT_ID"


class LoginInputValidationStatus(StrEnum):
    VALID = "valid"
    INVALID_USERNAME = "invalid_username"
    INVALID_PASSWORD = "invalid_password"


class UserTokenValidationStatus(StrEnum):
    VALID = "valid"
    MISSING_OR_INVALID = "missing_or_invalid"
    UNKNOWN_USER = "unknown_user"


@dataclass(frozen=True)
class LoginCredentials:
    username: str
    password: str


@dataclass(frozen=True)
class LoginInputValidation:
    status: LoginInputValidationStatus
    credentials: LoginCredentials | None
    message: str


@dataclass(frozen=True)
class UserTokenIdentity:
    user_id: str
    username: str
    # Scope set the credential carries. The user-JWT path always yields the FULL
    # sentinel (JWT-equivalent, unchanged behaviour); a scoped PAT yields its
    # stored scope set. Immutable so the identity cannot be widened after resolve.
    scopes: tuple[str, ...] = (RivusTokenScope.FULL,)


@dataclass(frozen=True)
class UserLoginToken:
    user_id: str
    username: str
    token: str
    expires_in: int

    def to_dict(self) -> dict[str, str | int]:
        return {
            "user_id": self.user_id,
            "username": self.username,
            "token": self.token,
            "expires_in": self.expires_in,
        }


@dataclass(frozen=True)
class GoogleTokenIdentity:
    google_sub: str
    email: str
    name: str


@dataclass(frozen=True)
class UserTokenValidation:
    status: UserTokenValidationStatus
    identity: UserTokenIdentity | None


def _require_non_empty_user_text(field_name: str, value: Any) -> str:
    if not isinstance(value, str) or value == "":
        raise ValueError(f"user record missing required {field_name!r}")
    return value


def validate_login_input(username: Any, password: Any) -> LoginInputValidation:
    """Validate username/password shape before expensive password verification."""
    if not isinstance(username, str):
        return LoginInputValidation(
            LoginInputValidationStatus.INVALID_USERNAME,
            None,
            "username must be a string",
        )
    if not LOGIN_USERNAME_MIN_LENGTH <= len(username) <= LOGIN_USERNAME_MAX_LENGTH:
        return LoginInputValidation(
            LoginInputValidationStatus.INVALID_USERNAME,
            None,
            (
                "username length must be between "
                f"{LOGIN_USERNAME_MIN_LENGTH} and {LOGIN_USERNAME_MAX_LENGTH}"
            ),
        )
    if not isinstance(password, str):
        return LoginInputValidation(
            LoginInputValidationStatus.INVALID_PASSWORD,
            None,
            "password must be a string",
        )
    if not LOGIN_PASSWORD_MIN_LENGTH <= len(password) <= LOGIN_PASSWORD_MAX_LENGTH:
        return LoginInputValidation(
            LoginInputValidationStatus.INVALID_PASSWORD,
            None,
            (
                "password length must be between "
                f"{LOGIN_PASSWORD_MIN_LENGTH} and {LOGIN_PASSWORD_MAX_LENGTH}"
            ),
        )
    return LoginInputValidation(
        LoginInputValidationStatus.VALID,
        LoginCredentials(username=username, password=password),
        "",
    )


def user_identity_from_record(user: Mapping[str, Any]) -> UserTokenIdentity:
    """Return the typed auth identity from a persisted user record."""
    return UserTokenIdentity(
        user_id=_require_non_empty_user_text("user_id", user.get("user_id")),
        username=_require_non_empty_user_text("username", user.get("username")),
    )


def issue_user_login_token(user_id: str, username: str) -> UserLoginToken:
    """Issue the canonical Rivus user login token contract."""
    identity = UserTokenIdentity(
        user_id=_require_non_empty_user_text("user_id", user_id),
        username=_require_non_empty_user_text("username", username),
    )
    token = create_user_token(
        identity.user_id,
        identity.username,
        ttl_hours=USER_TOKEN_TTL_HOURS,
    )
    return UserLoginToken(
        user_id=identity.user_id,
        username=identity.username,
        token=token,
        expires_in=USER_TOKEN_TTL_SECONDS,
    )


def authenticate_user_login(
    username: str,
    password: str,
    verify_user: Callable[[str, str], Mapping[str, Any] | None],
) -> UserLoginToken | None:
    """Verify username/password and issue the canonical Rivus login token."""
    user = verify_user(username, password)
    if user is None:
        return None
    identity = user_identity_from_record(user)
    return issue_user_login_token(identity.user_id, identity.username)


def get_google_client_id() -> str | None:
    """Return the configured Google OAuth web client ID, if enabled."""
    value = os.environ.get(GOOGLE_CLIENT_ID_ENV, "").strip()
    return value or None


def verify_google_id_token(credential: str, client_id: str) -> GoogleTokenIdentity:
    """Verify a Google Identity Services ID token and return its stable identity."""
    if not credential:
        raise ValueError("credential is required")
    if not client_id:
        raise ValueError("Google client ID is required")
    payload = google_id_token.verify_oauth2_token(
        credential,
        google_auth_requests.Request(),
        client_id,
    )
    google_sub = payload.get("sub")
    email = payload.get("email")
    email_verified = payload.get("email_verified")
    if not isinstance(google_sub, str) or not google_sub:
        raise ValueError("Google token missing subject")
    if not isinstance(email, str) or not email:
        raise ValueError("Google token missing email")
    if email_verified is not True:
        raise ValueError("Google email is not verified")
    name = payload.get("name")
    return GoogleTokenIdentity(
        google_sub=google_sub,
        email=email,
        name=name if isinstance(name, str) and name else email,
    )


def create_user_token(user_id: str, username: str, ttl_hours: int = 8) -> str:
    """Return a signed JWT for ``user_id``/``username`` with the given TTL.

    Payload: ``{"sub": user_id, "username": username, "iat": <int>, "exp": <int>}``.
    Negative ``ttl_hours`` yield a pre-expired token (useful for tests).
    """
    now = datetime.now(timezone.utc)
    exp = now + timedelta(hours=ttl_hours)
    payload = {
        "sub": user_id,
        "username": username,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    return jwt.encode(payload, _get_server_secret(), algorithm=_JWT_ALGORITHM)


def decode_user_token(token: str) -> dict[str, Any]:
    """Decode and verify a Rivus user JWT.

    Raises ``jwt.InvalidTokenError`` (or a subclass such as
    ``jwt.ExpiredSignatureError``) when the token is malformed, signed
    with the wrong key, or expired.
    """
    return jwt.decode(token, _get_server_secret(), algorithms=[_JWT_ALGORITHM])


def extract_rivus_user(x_rivus_token: Optional[str]) -> Optional[str]:
    """Return the ``sub`` claim from ``x_rivus_token`` or None on any failure.

    Never raises. Callers treat a None result as "anonymous caller" — the
    same semantics ``extract_session_user`` uses for an unknown
    ``X-Session-Id``. The try/except guards a non-deterministic boundary
    (JWT decode can fail for many legitimate reasons — bad signature,
    expired, malformed) and is the canonical place to swallow it.
    """
    if not x_rivus_token:
        return None
    # PAT shape: self-locating ``rivus_pat_`` credential resolved through the
    # per-user PAT store. One explicit path per credential shape — a malformed or
    # revoked PAT resolves to None, never falling through to JWT decode.
    if x_rivus_token.startswith(PAT_TOKEN_PREFIX):
        verified = verify_personal_access_token(x_rivus_token)
        if verified is None:
            return None
        # REST is full-scope only: a non-FULL PAT (e.g. LIVE_EXECUTION) resolves
        # to no user here, so every bare ``extract_rivus_user`` caller denies it.
        # Scoped PATs are honored only on the MCP surface (see
        # ``validate_user_token_identity`` + ``_enforce_tool_scope``).
        if RivusTokenScope.FULL not in verified.scopes:
            return None
        return verified.user_id
    try:
        payload = decode_user_token(x_rivus_token)
    except jwt.InvalidTokenError:
        return None
    sub = payload.get("sub")
    return sub if isinstance(sub, str) and sub else None


def validate_user_token_identity(
    x_rivus_token: Optional[str],
    get_user_by_id: Callable[[str], Mapping[str, Any] | None],
) -> UserTokenValidation:
    """Validate ``x_rivus_token`` and resolve its persisted user identity.

    Accepts either a user JWT (yields the FULL scope) or a ``rivus_pat_`` PAT
    (yields the PAT's stored scope set). The PAT's username is resolved through
    the same user registry as the JWT path — no parallel identity source.
    """
    if not x_rivus_token:
        return UserTokenValidation(UserTokenValidationStatus.MISSING_OR_INVALID, None)
    if x_rivus_token.startswith(PAT_TOKEN_PREFIX):
        verified = verify_personal_access_token(x_rivus_token)
        if verified is None:
            return UserTokenValidation(UserTokenValidationStatus.MISSING_OR_INVALID, None)
        user = get_user_by_id(verified.user_id)
        if user is None:
            return UserTokenValidation(UserTokenValidationStatus.UNKNOWN_USER, None)
        base_identity = user_identity_from_record(user)
        return UserTokenValidation(
            UserTokenValidationStatus.VALID,
            UserTokenIdentity(
                user_id=base_identity.user_id,
                username=base_identity.username,
                scopes=verified.scopes,
            ),
        )
    try:
        payload = decode_user_token(x_rivus_token)
    except jwt.InvalidTokenError:
        return UserTokenValidation(UserTokenValidationStatus.MISSING_OR_INVALID, None)
    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub:
        return UserTokenValidation(UserTokenValidationStatus.MISSING_OR_INVALID, None)
    user = get_user_by_id(sub)
    if user is None:
        return UserTokenValidation(UserTokenValidationStatus.UNKNOWN_USER, None)
    return UserTokenValidation(
        UserTokenValidationStatus.VALID,
        user_identity_from_record(user),
    )


@dataclass(frozen=True)
class BearerResolution:
    """Resolved owner + scope set for a raw REST/MCP bearer credential."""

    user_id: str
    scopes: tuple[str, ...]


def resolve_bearer_credential(x_rivus_token: Optional[str]) -> Optional[BearerResolution]:
    """Resolve a raw bearer credential to ``(user_id, scopes)`` or ``None``.

    One explicit path per shape: a ``rivus_pat_`` prefix resolves through the PAT
    store (stored scopes); anything else is decoded as a user JWT (FULL scope).
    Never raises — an invalid/anonymous credential yields ``None``. Used by the
    REST caller funnel and the token-management router, which need the scope set
    (not just the user id) to enforce scope.
    """
    if not x_rivus_token:
        return None
    if x_rivus_token.startswith(PAT_TOKEN_PREFIX):
        verified = verify_personal_access_token(x_rivus_token)
        if verified is None:
            return None
        return BearerResolution(user_id=verified.user_id, scopes=verified.scopes)
    uid = extract_rivus_user(x_rivus_token)
    if not uid:
        return None
    return BearerResolution(user_id=uid, scopes=(RivusTokenScope.FULL,))


def require_resource_owner(
    session_id: Optional[str] = Header(None, alias="X-Session-Id"),
    manager: Optional[Any] = None,
) -> str:
    """FastAPI dependency: resolve the caller's user_id from ``X-Session-Id``.

    Used by ownership-aware endpoints to enforce per-user scoping.
    Raises ``HTTPException(401)`` if the session is missing or unknown.
    Returns the resolved ``user_id`` on success.
    """
    user_id = extract_session_user(session_id, manager=manager)
    if not user_id:
        raise HTTPException(
            status_code=401,
            detail="X-Session-Id header missing or session not found",
        )
    return user_id
