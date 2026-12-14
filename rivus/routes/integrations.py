"""Integrations routes — /api/integrations/* for third-party agent connections.

Endpoint paths:
  GET  /api/integrations/robinhood-mcp/status           → {connected, account_id, provider, expires_at, has_refresh_token}
  POST /api/integrations/robinhood-mcp/token            → {ok}
  DELETE /api/integrations/robinhood-mcp/token          → {ok}
  GET  /api/integrations/robinhood-mcp/oauth/start      → {auth_url, state}
  GET  /api/integrations/robinhood-mcp/oauth/callback   → {connected}

  GET    /api/integrations/okx/status          → {connected, provider, storage_available}
  POST   /api/integrations/okx/credentials     → {ok}
  DELETE /api/integrations/okx/credentials     → {ok}
  GET    /api/integrations/polymarket/status   → {connected, saved, funder_tail, storage_available}
  POST   /api/integrations/polymarket/credentials → {ok}
  DELETE /api/integrations/polymarket/credentials → {ok}
  GET    /api/integrations/anthropic/status       → {connected, provider, auth_type}
  POST   /api/integrations/anthropic/credentials  → {ok}
  DELETE /api/integrations/anthropic/credentials  → {ok}
"""

from __future__ import annotations

import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Body, Header, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from rivus.auth import extract_rivus_user
from rivus.credential_store import INTEGRATION_KEYS, get_store
from rivus.robinhood_oauth import (
    build_auth_url,
    exchange_code,
    generate_pkce_pair,
    get_or_register_client,
)
from rivus.secrets_loader import EgressProxySecretsUnavailable
from rivus.user_credentials import (
    _utc_now,
    delete_user_anthropic_auth,
    delete_user_okx_creds,
    delete_user_polymarket_creds,
    load_user_anthropic_auth,
    load_user_okx_metadata,
    load_user_polymarket_metadata,
    save_user_anthropic_auth,
    save_user_okx_creds,
    save_user_polymarket_creds,
    update_user_okx_status,
    verify_okx_creds,
)

logger = logging.getLogger("rivus.routes.integrations")

router = APIRouter()

# Derive keys from the registry — single source of truth is INTEGRATION_KEYS.
_ROBINHOOD_AGENT_TOKEN_KEY = INTEGRATION_KEYS["robinhood_mcp"][0]
_ROBINHOOD_REFRESH_TOKEN_KEY = "ROBINHOOD_REFRESH_TOKEN"
_ROBINHOOD_TOKEN_EXPIRES_AT_KEY = "ROBINHOOD_TOKEN_EXPIRES_AT"

# Redirect URI used for the OAuth PKCE flow.
_OAUTH_REDIRECT_URI = "https://app.rivus.ai/api/integrations/robinhood-mcp/oauth/callback"

# PKCE state TTL — 10 minutes.
_PKCE_STATE_TTL_MINUTES = 10
_ANTHROPIC_AUTH_TYPES = frozenset({"api_key", "oauth_token"})


class RobinhoodMCPTokenRequest(BaseModel):
    token: str = Field(max_length=4096)

    @field_validator("token")
    @classmethod
    def token_must_not_be_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("Token must be a non-empty, non-whitespace string")
        return v


@router.get("/api/integrations/robinhood-mcp/status")
async def get_robinhood_mcp_status(
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict:
    """Return Robinhood Agent Account connection status.

    Returns ``{"connected": bool, "account_id": null, "provider": "robinhood_mcp",
    "expires_at": str|null, "has_refresh_token": bool}``.
    ``connected`` is True when ROBINHOOD_AGENT_TOKEN is stored in the credential store.
    ``account_id`` is always null (requires a live MCP call — out of scope).
    """
    if extract_rivus_user(x_rivus_token) is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    store = get_store()
    token_value = store.get(_ROBINHOOD_AGENT_TOKEN_KEY)
    expires_at = store.get(_ROBINHOOD_TOKEN_EXPIRES_AT_KEY)
    has_refresh_token = bool(store.get(_ROBINHOOD_REFRESH_TOKEN_KEY))
    return {
        "connected": bool(token_value),
        "account_id": None,
        "provider": "robinhood_mcp",
        "expires_at": expires_at,
        "has_refresh_token": has_refresh_token,
    }


@router.post("/api/integrations/robinhood-mcp/token")
async def save_robinhood_mcp_token(
    payload: RobinhoodMCPTokenRequest = Body(...),
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict:
    """Store the Robinhood agent token in the credential store.

    Body: ``{"token": "<non-empty string, max 4096 chars>"}``.
    Returns ``{"ok": true}`` on success.
    """
    if extract_rivus_user(x_rivus_token) is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    get_store().set(_ROBINHOOD_AGENT_TOKEN_KEY, payload.token)
    logger.info("Robinhood MCP agent token saved")
    return {"ok": True}


@router.delete("/api/integrations/robinhood-mcp/token")
async def delete_robinhood_mcp_token(
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict:
    """Clear the Robinhood agent token from the credential store.

    Idempotent — no-op if no token is stored.
    Returns ``{"ok": true}`` on success.
    """
    if extract_rivus_user(x_rivus_token) is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    get_store().delete(_ROBINHOOD_AGENT_TOKEN_KEY)
    logger.info("Robinhood MCP agent token cleared")
    return {"ok": True}


# ---------------------------------------------------------------------------
# Robinhood MCP — OAuth PKCE flow
# ---------------------------------------------------------------------------


def _pkce_state_key(user_id: str) -> str:
    """Return the credential store key for per-user PKCE state."""
    return f"ROBINHOOD_PKCE_STATE_{user_id}"


def _pkce_state_lookup_key(state: str) -> str:
    """Return the credential store key for a browser callback state lookup."""
    return f"ROBINHOOD_PKCE_STATE_LOOKUP_{state}"


@router.get("/api/integrations/robinhood-mcp/oauth/start")
async def robinhood_oauth_start(
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict:
    """Initiate a Robinhood OAuth PKCE flow.

    Generates a PKCE pair and state token, persists them in the credential
    store keyed per user, then returns the authorization URL for the client
    to open in a browser.

    Returns ``{"auth_url": str, "state": str}``.
    """
    user_id = extract_rivus_user(x_rivus_token)
    if user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")

    store = get_store()
    client_id = get_or_register_client(_OAUTH_REDIRECT_URI, store)

    verifier, challenge = generate_pkce_pair()
    state = secrets.token_urlsafe(32)

    expires_at = (
        datetime.now(timezone.utc) + timedelta(minutes=_PKCE_STATE_TTL_MINUTES)
    ).isoformat()
    pkce_blob = json.dumps(
        {
            "state": state,
            "user_id": user_id,
            "code_verifier": verifier,
            "expires_at": expires_at,
        }
    )
    store.set(_pkce_state_key(user_id), pkce_blob)
    store.set(_pkce_state_lookup_key(state), pkce_blob)

    auth_url = build_auth_url(
        client_id=client_id,
        redirect_uri=_OAUTH_REDIRECT_URI,
        state=state,
        code_challenge=challenge,
    )
    logger.info("OAuth PKCE start initiated", extra={"user_id": user_id})
    return {"auth_url": auth_url, "state": state}


@router.get("/api/integrations/robinhood-mcp/oauth/callback")
async def robinhood_oauth_callback(
    code: str = Query(...),
    state: str = Query(...),
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict:
    """Complete the Robinhood OAuth PKCE flow.

    Validates the ``state`` parameter against the stored PKCE state (including
    expiry), exchanges the authorization ``code`` for tokens, persists them
    in the credential store, and clears the transient PKCE state.

    Returns ``{"connected": true}`` on success.
    Raises HTTP 400 on invalid or expired state.
    """
    store = get_store()
    lookup_key = _pkce_state_lookup_key(state)
    raw = store.get(lookup_key)
    user_id = extract_rivus_user(x_rivus_token)
    if raw is None and user_id is not None:
        raw = store.get(_pkce_state_key(user_id))
    if not raw:
        raise HTTPException(status_code=400, detail="No pending OAuth session found")

    pkce_data = json.loads(raw)
    if not isinstance(pkce_data, dict):
        raise HTTPException(status_code=400, detail="Malformed PKCE state")

    if pkce_data.get("state") != state:
        raise HTTPException(status_code=400, detail="OAuth state mismatch")

    stored_user_id = pkce_data.get("user_id")
    if isinstance(stored_user_id, str) and stored_user_id:
        user_id = stored_user_id

    expires_at_str = pkce_data.get("expires_at", "")
    expires_at = datetime.fromisoformat(expires_at_str)
    # Ensure tz-aware for comparison — stored value is always UTC.
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) > expires_at:
        raise HTTPException(status_code=400, detail="OAuth session expired")

    code_verifier = pkce_data.get("code_verifier")
    if not code_verifier:
        raise HTTPException(status_code=400, detail="Malformed PKCE state: missing code_verifier")
    client_id = get_or_register_client(_OAUTH_REDIRECT_URI, store)

    tokens = exchange_code(
        client_id=client_id,
        redirect_uri=_OAUTH_REDIRECT_URI,
        code=code,
        code_verifier=code_verifier,
    )

    access_token = tokens.get("access_token", "")
    refresh_token = tokens.get("refresh_token", "")
    expires_in = tokens.get("expires_in", 0)
    token_expires_at = (datetime.now(timezone.utc) + timedelta(seconds=int(expires_in))).isoformat()

    store.set(_ROBINHOOD_AGENT_TOKEN_KEY, access_token)
    store.set(_ROBINHOOD_REFRESH_TOKEN_KEY, refresh_token)
    store.set(_ROBINHOOD_TOKEN_EXPIRES_AT_KEY, token_expires_at)
    store.delete(lookup_key)
    if user_id is not None:
        store.delete(_pkce_state_key(user_id))

    logger.info("OAuth PKCE flow completed, tokens stored", extra={"user_id": user_id})
    return {"connected": True}


# ---------------------------------------------------------------------------
# OKX per-user credentials
# ---------------------------------------------------------------------------


class OKXCredentialsRequest(BaseModel):
    api_key: str = Field(max_length=256)
    secret_key: str = Field(max_length=256)
    passphrase: str = Field(max_length=256)

    @field_validator("api_key", "secret_key", "passphrase")
    @classmethod
    def must_not_be_blank(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("Field must be a non-empty, non-whitespace string")
        return stripped


class PolymarketCredentialsRequest(BaseModel):
    api_key: str = Field(max_length=1024)
    secret: str = Field(max_length=1024)
    passphrase: str = Field(max_length=1024)
    private_key: str = Field(max_length=8192)
    funder_address: str = Field(max_length=256)

    @field_validator("api_key", "secret", "passphrase", "private_key", "funder_address")
    @classmethod
    def must_not_be_blank(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("Field must be a non-empty, non-whitespace string")
        return stripped


@router.get("/api/integrations/okx/status")
async def get_okx_status(
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict:
    """Return OKX credential status for the calling user.

    Returns ``{"connected": bool, "provider": "okx", "storage_available": bool,
    "status": ..., "last_verified_at": ..., "verify_error": ..., "key_tail": ...}``.
    Never returns secret material.
    """
    user = extract_rivus_user(x_rivus_token)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    try:
        meta = load_user_okx_metadata(user)
    except RuntimeError as exc:
        logger.error("okx_status_read_failed", extra={"user_id": user, "error": str(exc)})
        return {
            "connected": False,
            "provider": "okx",
            "storage_available": False,
            "status": None,
            "last_verified_at": None,
            "verify_error": "Credential storage unavailable",
            "key_tail": None,
        }
    if meta is None:
        return {
            "connected": False,
            "provider": "okx",
            "storage_available": True,
            "status": None,
            "last_verified_at": None,
            "verify_error": None,
            "key_tail": None,
        }
    return {
        "connected": True,
        "provider": "okx",
        "storage_available": True,
        "status": meta.get("status"),
        "last_verified_at": meta.get("last_verified_at"),
        "verify_error": meta.get("verify_error"),
        "key_tail": meta.get("key_tail"),
    }


@router.post("/api/integrations/okx/credentials")
async def save_okx_credentials(
    payload: OKXCredentialsRequest = Body(...),
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict:
    """Store and verify OKX credentials for the calling user.

    Body: ``{"api_key": ..., "secret_key": ..., "passphrase": ...}``.
    Calls ``verify_okx_creds`` before persisting ``status=valid``; returns HTTP 400
    with the OKX venue error message when verification fails.
    Returns ``{"ok": true}`` on success.
    """
    user = extract_rivus_user(x_rivus_token)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    try:
        save_user_okx_creds(
            user,
            payload.api_key,
            payload.secret_key,
            payload.passphrase,
        )
    except RuntimeError as exc:
        logger.error("okx_credentials_save_failed", extra={"user_id": user, "error": str(exc)})
        raise HTTPException(status_code=503, detail="Credential storage unavailable")

    # Verify directly from the request payload — no redundant DynamoDB re-read.
    #
    # Verification is deliberately NOT geo-routed: no strategy is attached to a
    # credential at save time, so there is no geo to route through. A key that is
    # region-locked at the broker can therefore save as "invalid" while trading
    # fine through the proxy — same limitation the health check documents.
    try:
        ok, err_msg = verify_okx_creds(
            {
                "OKX_API_KEY": payload.api_key,
                "OKX_SECRET_KEY": payload.secret_key,
                "OKX_PASSPHRASE": payload.passphrase,
            }
        )
    except EgressProxySecretsUnavailable as exc:
        # Transport failure reaching OKX. Previously this was swallowed into
        # (True, "") and the credential was stored "valid" without ever being
        # checked; it now raises. Report it as unavailable rather than invalid —
        # the credential is unverified, not known-bad, and the record already
        # persisted above carries status "unverified".
        logger.warning(
            "okx_credentials_verify_unreachable", extra={"user_id": user, "error": str(exc)}
        )
        raise HTTPException(status_code=503, detail="Could not reach OKX to verify credentials")
    err_msg = err_msg[:500]
    try:
        if ok:
            update_user_okx_status(user, "valid", _utc_now(), None)
        else:
            update_user_okx_status(user, "invalid", None, err_msg)
    except RuntimeError as exc:
        logger.error(
            "okx_credentials_status_update_failed", extra={"user_id": user, "error": str(exc)}
        )
        raise HTTPException(status_code=503, detail="Credential storage unavailable")
    if not ok:
        raise HTTPException(status_code=400, detail=err_msg)

    logger.info("OKX credentials verified and saved", extra={"user_id": user})
    return {"ok": True}


@router.delete("/api/integrations/okx/credentials")
async def delete_okx_credentials(
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict:
    """Remove OKX credentials for the calling user (idempotent).

    Returns ``{"ok": true}`` on success.
    """
    user = extract_rivus_user(x_rivus_token)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    delete_user_okx_creds(user)
    logger.info("OKX credentials deleted for user_id=%s", user)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Polymarket per-user credentials
# ---------------------------------------------------------------------------


@router.get("/api/integrations/polymarket/status")
async def get_polymarket_status(
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict:
    """Return Polymarket credential readiness for the calling user without secrets."""
    user = extract_rivus_user(x_rivus_token)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    try:
        meta = load_user_polymarket_metadata(user)
    except RuntimeError as exc:
        logger.error("polymarket_status_read_failed", extra={"user_id": user, "error": str(exc)})
        return {
            "connected": False,
            "saved": False,
            "storage_available": False,
            "funder_tail": None,
        }
    if meta is None:
        return {
            "connected": False,
            "saved": False,
            "storage_available": True,
            "funder_tail": None,
        }
    return {
        "connected": True,
        "saved": True,
        "storage_available": True,
        "funder_tail": meta.get("funder_tail"),
    }


@router.post("/api/integrations/polymarket/credentials")
async def save_polymarket_credentials(
    payload: PolymarketCredentialsRequest = Body(...),
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict:
    """Store Polymarket credentials for the calling user without echoing values."""
    user = extract_rivus_user(x_rivus_token)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    try:
        save_user_polymarket_creds(
            user,
            payload.api_key,
            payload.secret,
            payload.passphrase,
            payload.private_key,
            payload.funder_address,
        )
    except RuntimeError as exc:
        logger.error(
            "polymarket_credentials_save_failed",
            extra={"user_id": user, "error": str(exc)},
        )
        raise HTTPException(status_code=503, detail="Credential storage unavailable") from exc

    logger.info("Polymarket credentials saved", extra={"user_id": user})
    return {"ok": True}


@router.delete("/api/integrations/polymarket/credentials")
async def delete_polymarket_credentials(
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict:
    """Remove Polymarket credentials for the calling user (idempotent)."""
    user = extract_rivus_user(x_rivus_token)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    try:
        delete_user_polymarket_creds(user)
    except RuntimeError as exc:
        logger.error(
            "polymarket_credentials_delete_failed",
            extra={"user_id": user, "error": str(exc)},
        )
        raise HTTPException(status_code=503, detail="Credential storage unavailable") from exc
    logger.info("Polymarket credentials deleted for user_id=%s", user)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Anthropic / Claude per-user credentials
# ---------------------------------------------------------------------------


class AnthropicCredentialsRequest(BaseModel):
    value: str = Field(max_length=8192)
    auth_type: str = "api_key"

    @field_validator("value")
    @classmethod
    def value_must_not_be_blank(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("Credential must be a non-empty, non-whitespace string")
        return stripped

    @field_validator("auth_type")
    @classmethod
    def auth_type_must_be_supported(cls, v: str) -> str:
        normalized = v.strip().lower()
        if normalized not in _ANTHROPIC_AUTH_TYPES:
            raise ValueError("auth_type must be 'api_key' or 'oauth_token'")
        return normalized


@router.get("/api/integrations/anthropic/status")
async def get_anthropic_status(
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict:
    """Return Anthropic credential status for the calling user."""
    user = extract_rivus_user(x_rivus_token)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    saved = load_user_anthropic_auth(user)
    return {
        "connected": bool(saved),
        "provider": "anthropic",
        "auth_type": saved["auth_type"] if saved else None,
    }


@router.post("/api/integrations/anthropic/credentials")
async def save_anthropic_credentials(
    payload: AnthropicCredentialsRequest = Body(...),
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict:
    """Store Anthropic/Claude credentials for the calling user."""
    user = extract_rivus_user(x_rivus_token)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    save_user_anthropic_auth(user, payload.auth_type, payload.value)
    logger.info(
        "Anthropic credentials saved for user_id=%s auth_type=%s",
        user,
        payload.auth_type,
    )
    return {"ok": True}


@router.delete("/api/integrations/anthropic/credentials")
async def delete_anthropic_credentials(
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict:
    """Remove Anthropic/Claude credentials for the calling user."""
    user = extract_rivus_user(x_rivus_token)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    delete_user_anthropic_auth(user)
    logger.info("Anthropic credentials deleted for user_id=%s", user)
    return {"ok": True}
