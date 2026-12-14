"""Personal Access Token (PAT) management routes — ``/api/auth/tokens``.

Endpoint paths (all auth-scoped to the owning user; only a FULL credential
may mint/list/revoke; a scoped PAT is rejected with 403)::

    GET    /api/auth/tokens            → {tokens: [metadata...]}  (never the secret)
    POST   /api/auth/tokens            → {token, metadata}        (one-time secret)
    DELETE /api/auth/tokens/{token_id} → {ok}                     (immediate revoke)

Handlers reference the rate limiter via the ``rivus.server`` module object
(``_server``) at call time, mirroring ``rivus.routes.auth`` — this avoids an
import cycle and preserves the test-suite's monkeypatch behaviour.
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Body, Header, HTTPException, Request, Response
from fastapi import Path as ApiPath
from pydantic import BaseModel, ConfigDict, Field, field_validator

import rivus.server as _server
from rivus.auth import resolve_bearer_credential
from rivus.personal_access_token_store import (
    _MAX_EXPIRES_IN_DAYS,
    _MIN_EXPIRES_IN_DAYS,
    PersonalAccessTokenMetadata,
    create_personal_access_token,
    delete_personal_access_token,
    list_personal_access_tokens,
)
from rivus.token_scopes import RivusTokenScope

logger = logging.getLogger("rivus.routes.tokens")

router = APIRouter()


class CreateTokenRequest(BaseModel):
    """Body for ``POST /api/auth/tokens`` — reject unknown fields at the boundary."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    scopes: list[RivusTokenScope] = Field(min_length=1)
    expires_in_days: Optional[int] = Field(
        default=None, ge=_MIN_EXPIRES_IN_DAYS, le=_MAX_EXPIRES_IN_DAYS
    )

    @field_validator("name")
    @classmethod
    def name_must_not_be_blank(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("name must be a non-empty, non-whitespace string")
        return stripped


def _metadata_to_dict(metadata: PersonalAccessTokenMetadata) -> dict:
    return {
        "token_id": metadata.token_id,
        "name": metadata.name,
        "scopes": list(metadata.scopes),
        "created_at": metadata.created_at,
        "last_used_at": metadata.last_used_at,
        "key_tail": metadata.key_tail,
        "expires_at": metadata.expires_at,
    }


def _require_full_scope_owner(x_rivus_token: Optional[str]) -> str:
    """Resolve the caller's user_id, requiring a FULL-scope credential.

    Token management is a full-account operation: a scoped PAT (e.g.
    ``LIVE_EXECUTION``) is rejected with 403 so it cannot mint, list, or revoke
    tokens. Anonymous callers get 401.
    """
    resolved = resolve_bearer_credential(x_rivus_token)
    if resolved is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    if RivusTokenScope.FULL not in resolved.scopes:
        raise HTTPException(
            status_code=403,
            detail=(
                f"Token management requires a '{RivusTokenScope.FULL.value}'-scope "
                "credential; a scoped token cannot mint, list, or revoke tokens."
            ),
        )
    return resolved.user_id


# --- Shared implementations (one code path per verb; the route functions below
# are thin adapters that bind the two path prefixes to these). ---


def _list_tokens_impl(x_rivus_token: Optional[str]) -> dict:
    user_id = _require_full_scope_owner(x_rivus_token)
    tokens = list_personal_access_tokens(user_id)
    return {"tokens": [_metadata_to_dict(t) for t in tokens], "count": len(tokens)}


def _create_token_impl(x_rivus_token: Optional[str], payload: CreateTokenRequest) -> dict:
    user_id = _require_full_scope_owner(x_rivus_token)
    try:
        created = create_personal_access_token(
            user_id, payload.name, payload.scopes, expires_in_days=payload.expires_in_days
        )
    except RuntimeError as exc:
        logger.error("token_create_failed", extra={"user_id": user_id, "error": str(exc)})
        raise HTTPException(status_code=503, detail="Token storage unavailable")
    logger.info(
        "personal_access_token_created",
        extra={
            "user_id": user_id,
            "token_id": created.metadata.token_id,
            "expires_at": created.metadata.expires_at,
        },
    )
    return {"token": created.token, "metadata": _metadata_to_dict(created.metadata)}


def _delete_token_impl(x_rivus_token: Optional[str], token_id: str) -> dict:
    user_id = _require_full_scope_owner(x_rivus_token)
    removed = delete_personal_access_token(user_id, token_id)
    if not removed:
        raise HTTPException(status_code=404, detail="Token not found")
    return {"ok": True}


@router.get("/api/auth/tokens")
async def list_tokens(
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict:
    """List the calling user's PAT metadata (never the secret)."""
    return _list_tokens_impl(x_rivus_token)


@router.post("/api/auth/tokens")
@_server.limiter.limit("10/minute")
async def create_token(
    request: Request,
    response: Response,
    payload: CreateTokenRequest = Body(...),
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict:
    """Mint a PAT for the calling user.

    Returns the plaintext token EXACTLY ONCE alongside its metadata. Only a hash
    is persisted server-side — the plaintext is never retrievable again.
    """
    return _create_token_impl(x_rivus_token, payload)


@router.delete("/api/auth/tokens/{token_id}")
async def delete_token(
    token_id: str = ApiPath(..., min_length=1, max_length=128),
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict:
    """Revoke one of the calling user's PATs (immediate; idempotent 404 if absent).

    A user can only address their own partition, so this cannot revoke another
    user's token.
    """
    return _delete_token_impl(x_rivus_token, token_id)
