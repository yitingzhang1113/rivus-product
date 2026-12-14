"""Auth, settings-credentials, and onboarding routes for the Rivus server.

Endpoint paths: ``/auth/*``, ``/api/settings/credentials*``,
``/api/onboarding/*``, ``/api/chat/claude-auth-status``.

Handlers reference server-level singletons, helpers, Pydantic models, the rate
limiter, and the FastAPI app via the ``rivus.server`` module object
(``_server``) at call time. This preserves the historical
``monkeypatch.setattr(rivus.server, "X", ...)`` behaviour the test-suite relies
on and avoids an import cycle (only attribute access happens at call time;
``rivus.server`` imports this router after it has finished defining ``app`` and
``limiter``).
"""

from __future__ import annotations

import asyncio
import datetime
import importlib
import json
import logging
import os
import re
import uuid
from pathlib import Path
from typing import Any, Final, Literal, Optional

from fastapi import (
    APIRouter,
    Body,
    Header,
    HTTPException,
    Request,
    Response,
)
from fastapi import (
    Path as ApiPath,
)
from pydantic import BaseModel, ConfigDict

import rivus.server as _server
from rivus.agent.model_config import (
    AgentBackend,
    AgentBillingMode,
    AgentModel,
    AgentProvider,
    AgentRuntimeConfig,
    AgentRuntimeConfigError,
    agent_runtime_options,
    runtime_config_for_user,
    save_runtime_config_for_user,
)
from rivus.auth import (
    MISSING_USER_TOKEN_DETAIL,
    UserTokenValidationStatus,
)
from rivus.email_service import send_demo_request_email, send_waitlist_request_email
from rivus.slack_notify import send_demo_request_slack_message, slack_configured

logger = logging.getLogger("rivus.routes.auth")


router = APIRouter()

# Keys that are filesystem paths — accepting them via the web UI would allow
# path-manipulation attacks, so they are read-only display fields only.
_READONLY_CREDENTIAL_KEYS: frozenset[str] = frozenset({"KALSHI_PRIVATE_KEY_PATH"})

# 401 body naming the accepted auth headers/token type, shared with
# rivus.mcp.oauth's /login/complete via the canonical constant in rivus.auth.
_MISSING_USER_TOKEN_DETAIL: Final[str] = MISSING_USER_TOKEN_DETAIL
_REQUEST_DEMOS_PATH = Path(__file__).resolve().parent.parent / "request_demos.jsonl"
_WAITLIST_REQUESTS_PATH = Path(__file__).resolve().parent.parent / "waitlist_requests.jsonl"
_CONTACT_EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_MAX_DEMO_FIELD_LENGTH = 500
_MAX_DEMO_RESEARCH_INTEREST_LENGTH = 2000
_MAX_WAITLIST_INTERESTS_LENGTH = 1200
_CONTROL_CHARS = re.compile(r"[\r\n\0]")


def _auth_module():
    """Return the current ``rivus.auth`` module.

    Some tests reload ``rivus.auth`` to validate secret/bootstrap behavior.
    Auth routes must resolve token issue/verify helpers from the live module at
    request time so signer and validator never drift across module generations.
    """
    return importlib.import_module("rivus.auth")


def get_google_client_id():
    return _auth_module().get_google_client_id()


def verify_google_id_token(credential: str, client_id: str):
    return _auth_module().verify_google_id_token(credential, client_id)


def authenticate_user_login(username: str, password: str, verify_user):
    return _auth_module().authenticate_user_login(username, password, verify_user)


def issue_user_login_token(user_id: str, username: str):
    return _auth_module().issue_user_login_token(user_id, username)


def validate_user_token_identity(x_rivus_token, get_user_by_id):
    return _auth_module().validate_user_token_identity(x_rivus_token, get_user_by_id)


def extract_rivus_user(x_rivus_token):
    return _auth_module().extract_rivus_user(x_rivus_token)


class AgentRuntimeSettingsRequest(BaseModel):
    """The only user-configurable agent runtime setting."""

    model_config = ConfigDict(extra="forbid")

    billing_mode: AgentBillingMode


class DemoRequestRequest(BaseModel):
    name: str = ""
    email: str = ""
    company: str = ""
    message: str = ""
    cf_turnstile_response: Optional[str] = None
    hp_field_9f2: str = ""


class DemoRequestNotificationRequest(BaseModel):
    name: str = ""
    email: str = ""
    company: str = ""
    role: Optional[str] = None
    teamSize: Optional[str] = None
    researchInterest: Optional[str] = None
    receivedAt: Optional[str] = None


class WaitlistRequestRequest(BaseModel):
    name: str = ""
    email: str = ""
    role: str = ""
    interests: str = ""
    source: str = ""
    cf_turnstile_response: Optional[str] = None
    hp_field_9f2: str = ""


class LogoutRequest(BaseModel):
    refresh_token: Optional[str] = None
    client_id: Optional[str] = None


def _clean_demo_field(value: str) -> str:
    return _CONTROL_CHARS.sub(" ", value).strip()


def _parse_demo_message_fields(
    message_lines: list[str],
) -> tuple[str | None, str | None, str | None]:
    role = None
    team_size = None
    research_interest = None
    for raw_line in message_lines:
        line = _clean_demo_field(raw_line)
        if line.startswith("Role / title:"):
            role = line.split(":", 1)[1].strip() or None
        elif line.startswith("AUM or team size:"):
            team_size = line.split(":", 1)[1].strip() or None
        elif line.startswith("Looking to research:"):
            research_interest = line.split(":", 1)[1].strip() or None
    return role, team_size, research_interest


def _utc_demo_received_at() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


async def _notify_demo_request_founders(
    *,
    name: str,
    email: str,
    company: str,
    role: str | None,
    team_size: str | None,
    research_interest: str | None,
    received_at: str,
) -> None:
    """Fan out a new demo request to every configured notification channel.

    Each channel is independent and best-effort: one being unconfigured or
    failing must never skip or block the other. (Previously email's configured
    check short-circuited the whole function, which would have silently
    skipped Slack too once it was added below.)
    """
    if _server.email_delivery_status(_server.get_store()).get("configured"):
        delivered = await asyncio.to_thread(
            send_demo_request_email,
            to_address="founders@rivus.global",
            name=name,
            email_address=email,
            company=company,
            role=role,
            team_size=team_size,
            research_interest=research_interest,
            received_at=received_at,
        )
        if not delivered:
            logger.warning("request-demo notification email failed for %s", company)

    if slack_configured(_server.get_store()):
        posted = await asyncio.to_thread(
            send_demo_request_slack_message,
            name=name,
            email_address=email,
            company=company,
            role=role,
            team_size=team_size,
            research_interest=research_interest,
            received_at=received_at,
        )
        if not posted:
            logger.warning("request-demo notification slack message failed for %s", company)


class AgentRuntimeSettingsResponse(BaseModel):
    """Public representation of the fixed runtime and user billing preference."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    backend: AgentBackend
    provider: AgentProvider
    model: AgentModel
    billing_mode: AgentBillingMode
    scope: Literal["user", "server_default"]
    options: dict[str, list[dict[str, object]]]


def _can_administer_settings_credentials(user_id: str) -> bool:
    if _server._caller_is_admin(user_id):
        return True
    user_ids = _server._user_registry.list_user_ids()
    if not user_ids or user_ids[0] != user_id:
        return False
    return _server._user_registry.get_first_admin() is None


def _turnstile_enabled() -> bool:
    raw = os.environ.get("RIVUS_AUTH_TURNSTILE_ENABLED", "true")
    return raw.strip().lower() not in {"0", "false", "no", "off"}


async def _check_turnstile(token: Optional[str]) -> None:
    """Raise HTTP 403 if Turnstile is configured and the token fails verification.

    No-op when disabled or when CLOUDFLARE_TURNSTILE_SECRET_KEY is unset.
    Offloads the synchronous httpx call to a thread pool so it doesn't block the event loop.
    """
    if not _turnstile_enabled() or not os.environ.get("CLOUDFLARE_TURNSTILE_SECRET_KEY"):
        return
    if not token:
        raise HTTPException(status_code=403, detail="Bot check failed")
    ok = await asyncio.to_thread(_server.verify_turnstile, token)
    if not ok:
        raise HTTPException(status_code=403, detail="Bot check failed")


@router.get("/auth/config")
async def get_auth_config() -> dict[str, object]:
    """Return non-secret auth UI config needed before login/registration."""
    turnstile_secret = os.environ.get("CLOUDFLARE_TURNSTILE_SECRET_KEY", "")
    turnstile_site_key = os.environ.get("VITE_CLOUDFLARE_TURNSTILE_SITE_KEY", "")
    turnstile_required = _turnstile_enabled() and bool(turnstile_secret)
    return {
        "turnstile_required": turnstile_required,
        "turnstile_site_key": turnstile_site_key,
        "google_client_id": get_google_client_id(),
    }


@router.post("/api/request-demo")
@_server.limiter.limit("10/hour")
async def request_demo(
    request: Request,
    response: Response,
    req: DemoRequestRequest,
) -> dict[str, object]:
    """Store a demo request and optionally notify the founders inbox."""
    if _clean_demo_field(req.hp_field_9f2):
        logger.warning("request-demo honeypot triggered; submission dropped")
        return {"ok": True}

    name = _clean_demo_field(req.name)
    email = _clean_demo_field(req.email)
    company = _clean_demo_field(req.company)
    message = _clean_demo_field(req.message)
    message_lines = req.message.splitlines()

    if not name or not email or not company:
        raise HTTPException(
            status_code=400,
            detail="Name, work email, and firm are required.",
        )
    if not _CONTACT_EMAIL_PATTERN.match(email):
        raise HTTPException(status_code=400, detail="Enter a valid work email address.")
    if any(len(field) > _MAX_DEMO_FIELD_LENGTH for field in (name, email, company)):
        raise HTTPException(status_code=400, detail="One or more fields is too long.")
    if len(message) > _MAX_DEMO_RESEARCH_INTEREST_LENGTH:
        raise HTTPException(status_code=400, detail="Research interest is too long.")

    await _check_turnstile(req.cf_turnstile_response)

    role, team_size, research_interest = _parse_demo_message_fields(message_lines)

    record = {
        "id": uuid.uuid4().hex,
        "received_at": _utc_demo_received_at(),
        "name": name,
        "email": email,
        "company": company,
        "role": role,
        "team_size": team_size,
        "research_interest": research_interest,
        "message": message or None,
    }
    try:
        _REQUEST_DEMOS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(_REQUEST_DEMOS_PATH, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
    except OSError as exc:
        logger.exception("request-demo storage failed")
        raise HTTPException(status_code=500, detail="Something went wrong on our end.") from exc

    await _notify_demo_request_founders(
        name=name,
        email=email,
        company=company,
        role=role,
        team_size=team_size,
        research_interest=research_interest,
        received_at=record["received_at"],
    )

    return {"ok": True}


@router.post("/api/internal/demo-request-notification")
async def notify_demo_request(
    req: DemoRequestNotificationRequest,
) -> dict[str, object]:
    """Send the edge-stored demo request to the founders inbox without rewriting storage."""
    name = _clean_demo_field(req.name)
    email = _clean_demo_field(req.email)
    company = _clean_demo_field(req.company)
    role = _clean_demo_field(req.role or "") or None
    team_size = _clean_demo_field(req.teamSize or "") or None
    research_interest = _clean_demo_field(req.researchInterest or "") or None
    received_at = _clean_demo_field(req.receivedAt or "") or _utc_demo_received_at()

    if not name or not email or not company:
        raise HTTPException(
            status_code=400,
            detail="Name, work email, and firm are required.",
        )
    if not _CONTACT_EMAIL_PATTERN.match(email):
        raise HTTPException(status_code=400, detail="Enter a valid work email address.")
    if any(len(field) > _MAX_DEMO_FIELD_LENGTH for field in (name, email, company)):
        raise HTTPException(status_code=400, detail="One or more fields is too long.")
    if any(field and len(field) > _MAX_DEMO_FIELD_LENGTH for field in (role, team_size)):
        raise HTTPException(status_code=400, detail="One or more fields is too long.")
    if research_interest and len(research_interest) > _MAX_DEMO_RESEARCH_INTEREST_LENGTH:
        raise HTTPException(status_code=400, detail="Research interest is too long.")

    await _notify_demo_request_founders(
        name=name,
        email=email,
        company=company,
        role=role,
        team_size=team_size,
        research_interest=research_interest,
        received_at=received_at,
    )
    return {"ok": True}


@router.post("/api/waitlist")
@_server.limiter.limit("10/hour")
async def request_waitlist(
    request: Request,
    response: Response,
    req: WaitlistRequestRequest,
) -> dict[str, object]:
    """Store an individual waitlist request and optionally notify the business inbox."""
    if _clean_demo_field(req.hp_field_9f2):
        logger.warning("waitlist honeypot triggered; submission dropped")
        return {"ok": True}

    name = _clean_demo_field(req.name)
    email = _clean_demo_field(req.email)
    role = _clean_demo_field(req.role)
    interests = _clean_demo_field(req.interests)
    source = _clean_demo_field(req.source)

    if not name or not email:
        raise HTTPException(status_code=400, detail="Name and email are required.")
    if not _CONTACT_EMAIL_PATTERN.match(email):
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    if any(len(field) > _MAX_DEMO_FIELD_LENGTH for field in (name, email, role, source)):
        raise HTTPException(status_code=400, detail="One or more fields is too long.")
    if len(interests) > _MAX_WAITLIST_INTERESTS_LENGTH:
        raise HTTPException(status_code=400, detail="Interests are too long.")

    await _check_turnstile(req.cf_turnstile_response)

    record = {
        "id": uuid.uuid4().hex,
        "received_at": datetime.datetime.now(datetime.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%S.%fZ"
        ),
        "name": name,
        "email": email,
        "role": role or None,
        "interests": interests or None,
        "source": source or None,
    }
    try:
        _WAITLIST_REQUESTS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(_WAITLIST_REQUESTS_PATH, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
    except OSError as exc:
        logger.exception("waitlist storage failed")
        raise HTTPException(status_code=500, detail="Something went wrong on our end.") from exc

    if _server.email_delivery_status(_server.get_store()).get("configured"):
        delivered = await asyncio.to_thread(
            send_waitlist_request_email,
            to_address="business@rivus.global",
            name=name,
            email_address=email,
            role=record["role"],
            interests=record["interests"],
            source=record["source"],
            received_at=record["received_at"],
        )
        if not delivered:
            logger.warning("waitlist notification email failed for %s", email)

    return {"ok": True}


@router.get("/api/onboarding/credentials")
async def get_onboarding_credentials():
    """Return non-secret credential readiness flags for onboarding UX."""
    app = _server.app
    snapshot = getattr(app.state, "onboarding_credentials", None)
    if snapshot is None:
        snapshot = _server._refresh_onboarding_credentials()
        app.state.onboarding_credentials = snapshot
    return {"credentials": snapshot}


@router.get("/api/settings/credentials")
@_server.limiter.limit("60/minute")
async def get_settings_credentials(
    request: Request,
    response: Response,
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict[str, bool]:
    """Return configured_flags() for all integrations.

    Returns boolean flags only — never raw credential values.
    Requires a valid X-Rivus-Token.
    """
    if not x_rivus_token or extract_rivus_user(x_rivus_token) is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return _server.get_store().configured_flags()


@router.get("/api/settings/email")
@_server.limiter.limit("60/minute")
async def get_email_settings_status(
    request: Request,
    response: Response,
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict[str, object]:
    """Return non-secret SMTP readiness flags for live registration operations."""
    if not x_rivus_token or extract_rivus_user(x_rivus_token) is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return _server.email_delivery_status(_server.get_store())


@router.get("/api/settings/agent-runtime", response_model=AgentRuntimeSettingsResponse)
@_server.limiter.limit("60/minute")
async def get_agent_runtime_settings(
    request: Request,
    response: Response,
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> AgentRuntimeSettingsResponse:
    """Return the caller's non-secret agent runtime setting."""

    user_id = extract_rivus_user(x_rivus_token) if x_rivus_token else None
    if user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    try:
        config = runtime_config_for_user(_server.get_store(), user_id)
    except AgentRuntimeConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return AgentRuntimeSettingsResponse(
        backend=config.backend,
        provider=config.provider,
        model=config.model,
        billing_mode=config.billing_mode,
        scope="user" if config.user_configured else "server_default",
        options=agent_runtime_options(),
    )


@router.post("/api/settings/agent-runtime", response_model=AgentRuntimeSettingsResponse)
@_server.limiter.limit("60/minute")
async def post_agent_runtime_settings(
    request: Request,
    response: Response,
    payload: AgentRuntimeSettingsRequest = Body(...),
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> AgentRuntimeSettingsResponse:
    """Persist the caller's required billing_mode; LLM routing is code-fixed."""

    user_id = extract_rivus_user(x_rivus_token) if x_rivus_token else None
    if user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    billing_mode = payload.billing_mode

    # Build from the fixed default runtime and layer only the chosen
    # billing_mode. Persisting this also overwrites any stale per-user routing
    # keys with the default, so previously-saved overrides become inert.
    config = AgentRuntimeConfig(billing_mode=billing_mode)
    save_runtime_config_for_user(_server.get_store(), user_id, config)
    logger.info(
        "Agent runtime billing_mode updated for user_id=%s: billing_mode=%s "
        "(backend/provider/model fixed at server default)",
        user_id,
        billing_mode.value,
    )
    return AgentRuntimeSettingsResponse(
        backend=config.backend,
        provider=config.provider,
        model=config.model,
        billing_mode=config.billing_mode,
        scope="server_default",
        options=agent_runtime_options(),
    )


@router.post("/api/settings/credentials/{integration}")
@_server.limiter.limit("60/minute")
async def post_settings_credentials(
    request: Request,
    response: Response,
    integration: str = ApiPath(...),
    payload: dict[str, str] = Body(...),
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict[str, bool]:
    """Persist credentials for an integration.

    Body: ``{ENV_VAR_NAME: value, ...}`` for the given integration.
    Returns updated configured_flags(). Never echoes submitted values.
    Requires admin role.
    """
    user_id = extract_rivus_user(x_rivus_token) if x_rivus_token else None
    if user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    if not _can_administer_settings_credentials(user_id):
        raise HTTPException(status_code=403, detail="Admin role required")
    if integration not in _server.INTEGRATION_KEYS:
        raise HTTPException(status_code=400, detail=f"Unknown integration: {integration!r}")
    allowed_keys = set(_server.INTEGRATION_KEYS[integration]) - _READONLY_CREDENTIAL_KEYS
    unknown = set(payload.keys()) - allowed_keys
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown keys for {integration!r}: {sorted(unknown)}",
        )
    for value in payload.values():
        if not value:
            raise HTTPException(
                status_code=422, detail="Credential values must be non-empty strings"
            )
        if len(value) > 8192:
            raise HTTPException(status_code=422, detail="Value exceeds maximum length")
    store = _server.get_store()
    for key, value in payload.items():
        store.set(key, str(value))
    logger.info(
        "Settings credentials updated: integration=%s count=%d",
        integration,
        len(payload),
    )
    return store.configured_flags()


@router.delete("/api/settings/credentials/{integration}")
@_server.limiter.limit("60/minute")
async def delete_settings_credentials(
    request: Request,
    response: Response,
    integration: str = ApiPath(...),
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict[str, bool]:
    """Clear all credential keys for the given integration.

    Returns updated configured_flags(). Never echoes credential values.
    Requires admin role.
    """
    user_id = extract_rivus_user(x_rivus_token) if x_rivus_token else None
    if user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    if not _can_administer_settings_credentials(user_id):
        raise HTTPException(status_code=403, detail="Admin role required")
    if integration not in _server.INTEGRATION_KEYS:
        raise HTTPException(status_code=400, detail=f"Unknown integration: {integration!r}")
    store = _server.get_store()
    for key in _server.INTEGRATION_KEYS[integration]:
        store.delete(key)
    logger.info("Settings credentials cleared: integration=%s", integration)
    return store.configured_flags()


@router.get("/api/chat/claude-auth-status")
async def get_claude_auth_status(
    backend: str | None = None,
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict[str, Any]:
    """Summarize Claude credential readiness for Rivus Chat.

    Remote users should connect a personal Anthropic/Claude credential in the
    browser. Host Claude CLI auth remains a local-development fallback only.
    Query ``backend``: only ``claude_agent_sdk`` is supported.
    """
    from rivus.agent.claude_auth_probe import probe_claude_auth_status
    from rivus.routes.integrations import load_user_anthropic_auth

    bk = (backend or "").strip().lower()
    if not bk:
        raise HTTPException(status_code=422, detail="backend is required")
    if bk and bk != "claude_agent_sdk":
        return {"skipped": True, "reason": "unknown_backend"}

    user_id = extract_rivus_user(x_rivus_token) if x_rivus_token else None
    saved_auth = load_user_anthropic_auth(user_id) if user_id else None
    if saved_auth is not None:
        return {
            "skipped": False,
            "show_login_banner": False,
            "user_credential_configured": True,
            "user_credential_auth_type": saved_auth["auth_type"],
        }

    probe = await probe_claude_auth_status()
    probe["skipped"] = False
    probe["show_login_banner"] = not bool(probe.get("logged_in"))
    probe["user_credential_configured"] = False
    probe["user_credential_auth_type"] = None
    # Never leak raw stderr beyond what we already capped in probe
    return probe


@router.post("/auth/login", response_model=_server.LoginResponse)
@_server.limiter.limit("10/minute")
async def login(request: Request, response: Response, req: _server.LoginRequest):
    """Issue a JWT for ``req.username`` after verifying the password.

    Login never creates accounts, even when the backing registry is empty.
    Users must be provisioned through explicit registration or operator-owned
    admin tooling before this endpoint can issue a token.
    """
    issued = authenticate_user_login(
        req.username,
        req.password,
        _server._user_registry.verify,
    )
    if issued is None:
        raise HTTPException(status_code=401, detail="Invalid credentials")

    return _server.LoginResponse(**issued.to_dict())


@router.post("/auth/google", response_model=_server.LoginResponse)
@_server.limiter.limit("10/minute")
async def google_login(
    request: Request,
    response: Response,
    req: _server.GoogleLoginRequest,
):
    """Verify a Google ID token and exchange it for the Rivus JWT contract."""
    client_id = get_google_client_id()
    if client_id is None:
        raise HTTPException(status_code=503, detail="Google Sign-In is not configured")
    try:
        identity = await asyncio.to_thread(
            verify_google_id_token,
            req.credential,
            client_id,
        )
        user = _server._user_registry.authenticate_google(
            identity.google_sub,
            identity.email,
            identity.name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="Invalid Google credential") from exc
    issued = issue_user_login_token(user["user_id"], user["username"])
    return _server.LoginResponse(**issued.to_dict())


@router.get("/auth/me", response_model=_server.MeResponse)
async def auth_me(
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    """Return the authenticated caller's ``{user_id, username}`` or 401."""
    validation = validate_user_token_identity(
        x_rivus_token,
        _server._user_registry.get_by_id,
    )
    if validation.status is UserTokenValidationStatus.MISSING_OR_INVALID:
        raise HTTPException(status_code=401, detail=_MISSING_USER_TOKEN_DETAIL)
    if validation.status is UserTokenValidationStatus.UNKNOWN_USER:
        # JWT is signed but the user record is gone (deleted between issue
        # and use). Treat as unauthenticated.
        raise HTTPException(status_code=401, detail="Unknown user")
    if validation.identity is None:
        raise HTTPException(status_code=401, detail=_MISSING_USER_TOKEN_DETAIL)
    return _server.MeResponse(
        user_id=validation.identity.user_id,
        username=validation.identity.username,
    )


@router.post("/auth/logout")
async def logout(
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
    req: LogoutRequest | None = Body(default=None),
) -> dict[str, object]:
    """Revoke the current OAuth session and acknowledge local logout."""
    validation = validate_user_token_identity(
        x_rivus_token,
        _server._user_registry.get_by_id,
    )
    if validation.status is UserTokenValidationStatus.MISSING_OR_INVALID:
        raise HTTPException(status_code=401, detail=_MISSING_USER_TOKEN_DETAIL)
    if validation.status is UserTokenValidationStatus.UNKNOWN_USER:
        raise HTTPException(status_code=401, detail="Unknown user")
    if validation.identity is None:
        raise HTTPException(status_code=401, detail=_MISSING_USER_TOKEN_DETAIL)

    revoked_refresh_token = False
    revoked_client = False
    if req is not None and req.refresh_token:
        from rivus.mcp import oauth_refresh_store

        oauth_refresh_store.revoke_refresh_token(req.refresh_token)
        revoked_refresh_token = True
    if req is not None and req.client_id:
        from rivus.mcp import oauth_client_store

        oauth_client_store.delete_durable_client(
            validation.identity.user_id,
            req.client_id,
        )
        revoked_client = True
    return {
        "ok": True,
        "revoked_refresh_token": revoked_refresh_token,
        "revoked_client": revoked_client,
    }


@router.post("/auth/register", status_code=201, response_model=_server.LoginResponse)
@_server.limiter.limit("5/hour")
async def register(request: Request, response: Response, req: _server.RegisterRequest):
    """Open registration for standard users.

    Turnstile gate is only enforced when CLOUDFLARE_TURNSTILE_SECRET_KEY is set.
    Returns 201 LoginResponse on success, 409 on duplicate username, 422 on short pw,
    403 on Turnstile failure.
    """
    await _check_turnstile(req.cf_turnstile_response)

    try:
        user = _server._user_registry.create(req.username, req.password, email=req.email)
    except ValueError as exc:
        if "already registered" in str(exc):
            detail = "An account with this email address already exists"
        else:
            detail = "Username already taken"
        raise HTTPException(status_code=409, detail=detail)

    issued = issue_user_login_token(user["user_id"], user["username"])
    return _server.LoginResponse(**issued.to_dict())


@router.post("/auth/forgot-password")
@_server.limiter.limit("10/hour")
async def forgot_password(
    request: Request, response: Response, req: _server.ForgotPasswordRequest
) -> dict:
    """Initiate a password reset flow.

    Always returns 200 {ok: true} regardless of whether the username exists
    (prevents user enumeration). Sends a reset email only when the user is
    known AND RIVUS_SMTP_HOST is configured.
    """
    await _check_turnstile(req.cf_turnstile_response)

    user = _server._user_registry.get_by_email(req.email)
    email_status = _server.email_delivery_status(_server.get_store())
    if user is not None and email_status["configured"]:
        # Read RIVUS_BASE_URL from os.environ each request so monkeypatched
        # values in tests are honored; falling back to the local dev origin
        # keeps the dev loop functional without forcing operators to set
        # the env var. Production deployments override via RIVUS_BASE_URL.
        base_url = os.environ.get("RIVUS_BASE_URL") or "http://localhost:5173"
        token = _server._user_registry.create_reset_token(user["user_id"])
        await asyncio.to_thread(_server.send_reset_email, user["email"], token, base_url)

    return {"ok": True}


@router.post("/auth/reset-password")
@_server.limiter.limit("10/hour")
async def reset_password(
    request: Request, response: Response, req: _server.ResetPasswordRequest
) -> dict:
    """Complete a password reset using a one-time token.

    Returns 200 {ok: true} on success, 400 if the token is invalid or expired,
    422 if new_password is too short. Single atomic write prevents the window
    between token consumption and password update.
    """
    ok = _server._user_registry.consume_reset_token_and_set_password(req.token, req.new_password)
    if not ok:
        raise HTTPException(status_code=400, detail="This reset link is invalid or has expired")
    return {"ok": True}


@router.post("/auth/change-password")
@_server.limiter.limit("10/hour")
async def change_password(
    request: Request,
    response: Response,
    req: _server.ChangePasswordRequest,
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict:
    """Change the password for the authenticated user.

    Requires a valid X-Rivus-Token. Returns 200 {ok: true} on success,
    401 on missing/invalid token or wrong old password, 422 on short new password.
    """
    user_id = extract_rivus_user(x_rivus_token)
    if not user_id:
        raise HTTPException(status_code=401, detail="Missing or invalid token")
    if not _server._user_registry.verify_by_id(user_id, req.old_password):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    _server._user_registry.update_password(user_id, req.new_password)
    return {"ok": True}
