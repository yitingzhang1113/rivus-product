"""Chat session, agent session, and billing routes.

Endpoint paths: ``/api/chat/agent-worker-status``, ``/sessions*``, ``/api/billing/*``.

Handlers reference server-level singletons, helpers, Pydantic models, and the
FastAPI app via the ``rivus.server`` module object (``_server``) at call time.
This preserves the historical ``monkeypatch.setattr(rivus.server, "X", ...)``
behaviour the test-suite relies on and avoids an import cycle.
"""

from __future__ import annotations

import datetime
import hashlib
import logging
import os
from typing import Any, Optional, Union

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import JSONResponse

import rivus.server as _server
from rivus.agent.campaign import _default_provider_auth_for
from rivus.agent.model_config import (
    AgentBackend,
    AgentModelConfig,
    AgentRuntimeConfigError,
    runtime_config_for_user,
)
from rivus.agent.provider_auth import ProviderAuth, SecretRef, resolve_provider_auth
from rivus.auth import create_token, extract_rivus_user, require_session_token
from rivus.billing import UsageSummary
from rivus.mcp.tools_base import _INTERNAL_RESEARCH_USER_PREFIXES
from rivus.routes.integrations import load_user_anthropic_auth

logger = logging.getLogger("rivus.routes.sessions")

router = APIRouter()

_DEFAULT_AGENT_STATUS_TIMEOUT_SECONDS = 5.0
_DEFAULT_AGENT_SESSION_CREATE_TIMEOUT_SECONDS = 60.0


def _timeout_from_env(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, str(default)))
    except ValueError:
        return default
    return value if value > 0 else default


# ---------------------------------------------------------------------------
# Agent worker proxy helpers (AC5)
# ---------------------------------------------------------------------------


async def _agent_worker_status(agent_url: str) -> dict[str, Any]:
    """Return agent worker reachability without raising on offline workers."""
    import httpx as _httpx

    if not agent_url:
        return {"configured": False, "available": True, "active_sessions": None}
    headers = _server._agent_worker_auth_headers_if_configured(audience=agent_url)
    timeout = _timeout_from_env(
        "RIVUS_AGENT_STATUS_TIMEOUT_SECONDS",
        _DEFAULT_AGENT_STATUS_TIMEOUT_SECONDS,
    )
    try:
        async with _httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(f"{agent_url}/health", headers=headers)
    except _httpx.TimeoutException as exc:
        if _server._settings.is_gcp:
            return {
                "configured": True,
                "available": True,
                "warming": True,
                "reason": f"Agent worker health check exceeded {timeout:g}s; treating as warming",
            }
        return {
            "configured": True,
            "available": False,
            "reason": f"Agent worker health check timed out: {exc}",
        }
    except _httpx.HTTPError as exc:
        return {
            "configured": True,
            "available": False,
            "reason": f"Agent worker unreachable: {exc}",
        }
    if resp.status_code >= 500:
        return {
            "configured": True,
            "available": False,
            "reason": "Agent worker health check failed",
        }
    # 401/403 from Cloud Run IAM means the service IS running — the request
    # was rejected at the ingress auth layer, not by a dead container.
    if resp.status_code in {401, 403}:
        pass  # fall through to available=True
    elif resp.status_code >= 400:
        return {
            "configured": True,
            "available": False,
            "reason": f"Agent worker health check returned {resp.status_code}",
        }
    try:
        body = resp.json()
    except ValueError:
        body = {}
    return {
        "configured": True,
        "available": True,
        "active_sessions": body.get("active_sessions"),
        "runtimes": body.get("runtimes"),
    }


@router.get("/api/chat/agent-worker-status")
async def get_agent_worker_status(
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> dict[str, Any]:
    """Return agent worker availability for chat UI preflight.

    This route intentionally returns HTTP 200 for unavailable workers so the
    browser can render an offline chat state without logging a failed resource.
    """
    if not extract_rivus_user(x_rivus_token):
        raise HTTPException(status_code=401, detail="Authentication required")
    return await _agent_worker_status(_server._get_agent_worker_url())


async def _proxy_create_session(
    agent_url: str,
    req: Any,
    user_id: str,
    api_key: Optional[str],
    provider_auth: Any,
    backend: AgentBackend | None = None,
    model_config: AgentModelConfig | None = None,
    use_subscription: bool = False,
) -> str:
    """POST resolved session fields to the agent worker; return the session_id.

    Identity / provider-auth resolution stays in routes/sessions.py (server-
    side, trusted).  The worker receives pre-resolved fields and just calls
    SessionManager.create_session without re-validating JWT or secrets.

    Raises HTTPException 429 / 422 to mirror what the local path raises.
    """
    import httpx as _httpx

    resolved_backend = backend or AgentBackend(str(req.backend.value))
    resolved_model_config = model_config or req.agent_model_config or AgentModelConfig()
    payload: dict[str, Any] = {
        "user_id": user_id,
        "backend_type": resolved_backend.value,
        "api_key": api_key,
        "restore_session_id": req.restore_session_id,
        "use_subscription": use_subscription,
        "model_config": {
            "provider": resolved_model_config.provider,
            "model": resolved_model_config.model,
            "billing_mode": resolved_model_config.billing_mode,
        },
    }
    if provider_auth is not None:
        payload["provider_auth"] = {
            "provider": provider_auth.provider,
            "api_key": provider_auth.api_key,
            "base_url": provider_auth.base_url,
        }
    headers = _server._agent_worker_auth_headers_if_configured(audience=agent_url)
    timeout = _timeout_from_env(
        "RIVUS_AGENT_SESSION_CREATE_TIMEOUT_SECONDS",
        _DEFAULT_AGENT_SESSION_CREATE_TIMEOUT_SECONDS,
    )
    try:
        async with _httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(f"{agent_url}/sessions", json=payload, headers=headers)
    except _httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail=f"Agent worker unreachable: {exc}") from exc

    if resp.status_code >= 500:
        try:
            detail = resp.json().get("detail", "")
        except ValueError:
            detail = resp.text
        logger.warning(
            "Agent worker session create failed with status %s: %s",
            resp.status_code,
            detail,
        )
        raise HTTPException(
            status_code=503,
            detail="Agent worker session create failed",
        )
    if resp.status_code >= 400:
        raise HTTPException(
            status_code=resp.status_code,
            detail=resp.json().get("detail", ""),
        )
    session_id = str(resp.json()["session_id"])
    _server._store_agent_worker_affinity_cookie(session_id, resp, user_id=user_id)
    return session_id


async def _proxy_delete_session(agent_url: str, session_id: str) -> None:
    """DELETE the session from the agent worker.  Maps 404 to HTTPException."""
    import httpx as _httpx

    headers = _server._agent_worker_headers_for_session(session_id, audience=agent_url)
    try:
        async with _httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.delete(f"{agent_url}/sessions/{session_id}", headers=headers)
    except _httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail=f"Agent worker unreachable: {exc}") from exc

    if resp.status_code == 404:
        raise HTTPException(status_code=404, detail="Session not found")
    resp.raise_for_status()
    _server._drop_agent_worker_affinity_cookie(session_id)


# ---------------------------------------------------------------------------
# Agent session lifecycle endpoints
# ---------------------------------------------------------------------------


@router.post(
    "/sessions",
    response_model=_server.CreateSessionResponse,
    responses={429: {"description": "Session limit reached"}},
)
async def create_session(
    req: "_server.CreateSessionRequest",
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
):
    jwt_user = extract_rivus_user(x_rivus_token)
    try:
        runtime_config = runtime_config_for_user(_server.get_store(), jwt_user)
    except AgentRuntimeConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # LLM routing is fixed at the code-level default; ``req.backend`` and
    # ``req.agent_model_config`` are never read for routing so a request body
    # cannot pick a backend/provider/model. Only billing_mode carries through
    # the resolved runtime config.
    effective_backend = runtime_config.backend
    runtime_model_config = runtime_config.session_model_config()
    effective_api_key = req.api_key
    provider_auth: Optional[ProviderAuth] = None

    # Reject untrusted identity claims before any credential resolution runs —
    # provider_auth lookups touch the deployment's own API keys, so a caller
    # claiming a reserved/mismatched user_id must never reach that far.
    if jwt_user and req.user_id and req.user_id != jwt_user:
        return JSONResponse(
            status_code=403,
            content={"detail": "Authenticated sessions must use the JWT user_id"},
        )

    user_id: Optional[str] = None
    if req.user_id:
        if req.user_id.startswith(_INTERNAL_RESEARCH_USER_PREFIXES):
            # The research_/research- namespace is reserved for the internal
            # campaign relay, which mints its sessions via direct in-process
            # SessionManager.create_session() calls (rivus/agent/campaign.py)
            # and never goes through this HTTP route. An external caller
            # claiming this prefix here would let it impersonate the relay
            # and fail open through the campaign-ownership check in
            # rivus/mcp/tools_research.py.
            return JSONResponse(
                status_code=403,
                content={
                    "detail": "user_id prefix 'research_'/'research-' is reserved for "
                    "internal use"
                },
            )
        try:
            _server._validate_user_dir(req.user_id)  # rejects reserved names / traversal
        except ValueError as exc:
            return JSONResponse(status_code=422, content={"detail": f"Invalid user_id: {exc}"})
        user_id = req.user_id

    if req.provider_auth:
        pa = req.provider_auth
        secret_ref_obj: Optional[Union[str, SecretRef]] = None
        if isinstance(pa.secret_ref, dict):
            source = str(pa.secret_ref.get("source", ""))
            provider_name = str(pa.secret_ref.get("provider", ""))
            ref_id = str(pa.secret_ref.get("id", ""))
            if not source or not provider_name or not ref_id:
                return JSONResponse(
                    status_code=422,
                    content={"detail": "Invalid provider_auth.secret_ref"},
                )
            secret_ref_obj = SecretRef(source=source, provider=provider_name, id=ref_id)
        else:
            secret_ref_obj = pa.secret_ref
        try:
            provider_auth = resolve_provider_auth(
                provider=pa.provider,
                api_key=pa.api_key,
                secret_ref=secret_ref_obj,
                base_url=pa.base_url,
            )
        except ValueError as exc:
            return JSONResponse(status_code=422, content={"detail": str(exc)})
        effective_api_key = provider_auth.api_key
    elif effective_backend == AgentBackend.CLAUDE_AGENT_SDK and jwt_user and not effective_api_key:
        saved_auth = load_user_anthropic_auth(jwt_user)
        if saved_auth is not None:
            provider = (
                "anthropic_oauth" if saved_auth["auth_type"] == "oauth_token" else "anthropic"
            )
            provider_auth = ProviderAuth(provider=provider, api_key=saved_auth["value"])
            effective_api_key = provider_auth.api_key

    if (
        provider_auth is None
        and effective_backend == AgentBackend.CLAUDE_AGENT_SDK
        and not effective_api_key
    ):
        provider_auth = _default_provider_auth_for(runtime_model_config)
        if provider_auth is not None:
            effective_api_key = provider_auth.api_key

    # Derive a stable anonymous user ID from the API key (never store raw key as identity).
    # Precedence: JWT sub > body user_id > api_key hash > 401.
    # (req.user_id case already resolved above, before credential resolution.)
    if user_id is None:
        # JWT identity wins over the api_key hash so a logged-in BYOK user's
        # sessions land in their persistent per-user store, not under an
        # opaque hashed-key id that's invisible in their account history.
        if jwt_user:
            try:
                _server._validate_user_dir(jwt_user)  # reject reserved names / traversal
            except ValueError:
                return JSONResponse(status_code=422, content={"detail": "Invalid user_id"})
            user_id = jwt_user
        elif effective_api_key:
            user_id = hashlib.sha256(effective_api_key.encode()).hexdigest()[:16]
        else:
            return JSONResponse(
                status_code=401, content={"detail": "user_id or api_key is required"}
            )

    # Compute use_subscription: explicit flag wins; otherwise auto-infer when the
    # session is claude_agent_sdk + JWT-authenticated + no api_key/provider_auth.
    use_subscription: bool = req.use_subscription or (
        effective_backend == AgentBackend.CLAUDE_AGENT_SDK
        and not effective_api_key
        and not req.provider_auth
        and jwt_user is not None
    )

    # Transport selector: proxy to agent worker when AGENT_WORKER_URL is set;
    # fall back to local SessionManager when unset.
    agent_url = _server._get_agent_worker_url()
    if agent_url:
        proxy_req = req.model_copy(
            update={
                "backend": _server.BackendType(effective_backend.value),
                "agent_model_config": runtime_model_config,
            }
        )
        session_id = await _proxy_create_session(
            agent_url,
            proxy_req,
            user_id,
            effective_api_key,
            provider_auth,
            use_subscription=use_subscription,
        )
    else:
        try:
            session_id = await _server.session_manager.create_session(
                user_id=user_id,
                backend_type=effective_backend.value,
                api_key=effective_api_key,
                provider_auth=provider_auth,
                model_config=runtime_model_config,
                restore_session_id=req.restore_session_id,
                use_subscription=use_subscription,
            )
        except ValueError as exc:
            logger.warning("Session creation rejected: %s", exc)
            return JSONResponse(status_code=429, content={"detail": str(exc)})
    token = create_token(session_id)
    logger.info("Session %s created for user %s", session_id, user_id)
    return _server.CreateSessionResponse(
        session_id=session_id, backend=effective_backend.value, token=token
    )


@router.get("/sessions")
async def list_sessions():
    result = []
    for session in _server.session_manager.list_sessions():
        result.append(
            {
                "session_id": session.session_id,
                "backend": session.backend_type,
                "is_alive": session.backend.is_alive(session.session_id),
                "created_at": datetime.datetime.fromtimestamp(
                    session.created_at, tz=datetime.timezone.utc
                ).isoformat(),
                "last_active_at": datetime.datetime.fromtimestamp(
                    session.last_active_at, tz=datetime.timezone.utc
                ).isoformat(),
            }
        )
    return result


@router.delete("/sessions/{session_id}", response_model=_server.DeleteSessionResponse)
async def delete_session(
    session_id: str = Depends(require_session_token),
):
    agent_url = _server._get_agent_worker_url()
    if agent_url:
        # Proxy to agent worker — session lives there in proxy mode.
        await _proxy_delete_session(agent_url, session_id)
    else:
        session = _server.session_manager.get_session(session_id)
        if session is None:
            return JSONResponse(status_code=404, content={"detail": "Session not found"})
        await _server.session_manager.terminate_session(session_id)
    logger.info("Session %s deleted via REST", session_id)
    return _server.DeleteSessionResponse(status="terminated")


@router.get("/sessions/{session_id}", response_model=_server.SessionStatusResponse)
async def get_session(
    session_id: str = Depends(require_session_token),
):
    session = _server.session_manager.get_session(session_id)
    if session is None:
        return JSONResponse(status_code=404, content={"detail": "Session not found"})
    return _server.SessionStatusResponse(
        session_id=session.session_id,
        backend=session.backend_type,
        is_alive=session.backend.is_alive(session.session_id),
        created_at=datetime.datetime.fromtimestamp(
            session.created_at, tz=datetime.timezone.utc
        ).isoformat(),
        last_active_at=datetime.datetime.fromtimestamp(
            session.last_active_at, tz=datetime.timezone.utc
        ).isoformat(),
    )


# ---------------------------------------------------------------------------
# Billing endpoints
# ---------------------------------------------------------------------------


def _summary_to_dict(s: UsageSummary) -> dict:
    return {
        "total_input_tokens": s.total_input_tokens,
        "total_output_tokens": s.total_output_tokens,
        "total_cache_read_tokens": s.total_cache_read_tokens,
        "total_cache_creation_tokens": s.total_cache_creation_tokens,
        "total_cost_usd": float(round(s.total_cost_usd, 6)),
        "num_requests": s.num_requests,
        "models_used": s.models_used,
    }


def _billing_owner_by_session(session_id: str) -> Optional[str]:
    """Return the user_id that owns ``session_id``'s billing records, if any."""
    for record in _server.billing_ledger.get_records():
        if record.session_id == session_id:
            return record.user_id
    return None


def _billing_owners_by_session() -> dict[str, Optional[str]]:
    """Return every session_id's owning user_id in a single ledger scan."""
    owners: dict[str, Optional[str]] = {}
    for record in _server.billing_ledger.get_records():
        owners.setdefault(record.session_id, record.user_id)
    return owners


def _billing_owner_by_campaign(campaign_id: str) -> Optional[str]:
    """Return the user_id that owns ``campaign_id``'s billing records, if any."""
    for record in _server.billing_ledger.get_records():
        if record.campaign_id == campaign_id:
            return record.user_id
    return None


@router.get("/api/billing/sessions/{session_id}")
async def get_billing_by_session(
    session_id: str, caller_user_id: str = Depends(_server._caller_user_id_dep)
):
    """Usage summary for a single session — caller must own the session.

    A session with no billing records yet has no owner to check against, so
    it resolves to an empty (harmless) summary rather than a 404 — only a
    session owned by a *different* user is rejected.
    """
    owner = _billing_owner_by_session(session_id)
    if owner is not None and not _server._ownership_check_read(caller_user_id, owner):
        raise HTTPException(status_code=404, detail="Session not found")
    summary = _server.billing_ledger.summary_by_session(session_id)
    return _summary_to_dict(summary)


@router.get("/api/billing/users/{user_id}")
async def get_billing_by_user(
    user_id: str, caller_user_id: str = Depends(_server._caller_user_id_dep)
):
    """Usage summary for a user across all sessions — caller must own user_id."""
    if not _server._ownership_check_read(caller_user_id, user_id):
        raise HTTPException(status_code=404, detail="User not found")
    summary = _server.billing_ledger.summary_by_user(user_id)
    return _summary_to_dict(summary)


@router.get("/api/billing/campaigns/{campaign_id}")
async def get_billing_by_campaign(
    campaign_id: str, caller_user_id: str = Depends(_server._caller_user_id_dep)
):
    """Usage summary for a single campaign — caller must own the campaign.

    A campaign with no billing records yet has no owner to check against, so
    it resolves to an empty (harmless) summary rather than a 404 — only a
    campaign owned by a *different* user is rejected.
    """
    owner = _billing_owner_by_campaign(campaign_id)
    if owner is not None and not _server._ownership_check_read(caller_user_id, owner):
        raise HTTPException(status_code=404, detail="Campaign not found")
    summary = _server.billing_ledger.summary_by_campaign(campaign_id)
    return _summary_to_dict(summary)


@router.get("/api/billing/sessions")
async def get_billing_all_sessions(caller_user_id: str = Depends(_server._caller_user_id_dep)):
    """Usage summaries for sessions the caller owns (all sessions if admin)."""
    owners = _billing_owners_by_session()
    return {
        sid: _summary_to_dict(s)
        for sid, s in _server.billing_ledger.all_summaries_by_session().items()
        if _server._ownership_check_read(caller_user_id, owners.get(sid))
    }


@router.get("/api/billing/users")
async def get_billing_all_users(caller_user_id: str = Depends(_server._caller_user_id_dep)):
    """Usage summaries for users the caller owns (all users if admin)."""
    return {
        uid: _summary_to_dict(s)
        for uid, s in _server.billing_ledger.all_summaries_by_user().items()
        if _server._ownership_check_read(caller_user_id, uid)
    }
