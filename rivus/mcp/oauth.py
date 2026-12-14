"""OAuth helpers for hosted Rivus MCP authentication."""

from __future__ import annotations

import logging
import os
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock
from typing import Any, Final, Generic, Literal, TypeVar
from urllib.parse import urlencode, urlparse

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
    TokenVerifier,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyHttpUrl
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

from rivus.auth import (
    MISSING_USER_TOKEN_DETAIL,
    PAT_TOKEN_PREFIX,
    USER_TOKEN_TTL_HOURS,
    USER_TOKEN_TTL_SECONDS,
    UserTokenValidationStatus,
    create_user_token,
    decode_user_token,
    user_identity_from_record,
    validate_user_token_identity,
)
from rivus.mcp import oauth_client_store, oauth_refresh_store
from rivus.mcp.oauth_client_store import OAuthDurableClientCapacityError
from rivus.mcp.tools_auth import (
    MCP_LOGIN_RATE_LIMIT_MESSAGE,
    MCP_OAUTH_STATE_RATE_LIMIT_MESSAGE,
    allow_mcp_login_attempt,
    allow_mcp_oauth_state_request,
)

logger = logging.getLogger("rivus.mcp.oauth")

_MCP_SCOPE: Final[str] = "rivus.mcp"
_AUTH_CODE_TTL_SECONDS: Final[int] = 300
_DEVICE_CODE_TTL_SECONDS: Final[int] = 600
_DEVICE_POLL_INTERVAL_SECONDS: Final[int] = 5
_USER_CODE_BYTES: Final[int] = 4
_TOKEN_TYPE_BEARER: Final[Literal["Bearer"]] = "Bearer"
# Refresh tokens outlive the access JWT so a long-running executor can mint a
# fresh access token instead of dying when the access token expires. Kept
# strictly longer than ``USER_TOKEN_TTL_SECONDS`` (the access-token lifetime).
_REFRESH_TOKEN_TTL_SECONDS: Final[int] = 3 * USER_TOKEN_TTL_SECONDS
_RIVUS_APP_URL_ENV: Final[str] = "RIVUS_APP_URL"
_LOOPBACK_HOSTS: Final[frozenset[str]] = frozenset({"localhost", "127.0.0.1", "::1"})

# --- Application-level DoS bounds for the in-memory OAuth-state maps ----------
# The hosted MCP server runs as a single ECS task whose OAuth state lives only
# in process memory, so every pre-auth endpoint that inserts into a map is a
# potential memory-exhaustion (OOM) vector. Each map is therefore a bounded,
# TTL-swept store: entries expire on their protocol lifetime and a hard cap
# rejects new entries once capacity is reached (after sweeping expired ones).
#
# TTLs: an authorize-state and an auth-code are short-lived handshake artifacts;
# a device record lives for the device-code lifetime. The store TTL is set one
# minute past each artifact's own expiry so the SDK's / flow's expiry checks
# still fire (e.g. returning ``expired_token``) before the store reclaims the
# slot. Registered clients are only needed for the duration of a handshake plus
# device flow, so a one-hour TTL lets the ``clients`` cap self-heal quickly
# rather than staying full after a registration burst.
#
# ADR-064 ephemeral/durable client split: the in-memory ``clients`` store keeps
# its one-hour TTL so an anonymous ``/register`` flood self-heals within the
# hour and can never lock out onboarding. Raising this TTL to cover the 90-day
# refresh lifetime would reopen the #814/#829 DoS (a burst fills ``_MAX_CLIENTS``
# and a long TTL then locks out ALL new registration). Instead, a client is
# promoted to a DynamoDB-durable, per-user-partitioned store
# (:mod:`rivus.mcp.oauth_client_store`) the moment it mints a refresh token — an
# authenticated event — so the SDK's refresh-grant ``get_client`` re-auth
# resolves for the full refresh lifetime and across an ECS restart without
# widening the anonymous, floodable ephemeral store.
_STATE_TTL_SECONDS: Final[int] = 600
_AUTH_CODE_STORE_TTL_SECONDS: Final[int] = _AUTH_CODE_TTL_SECONDS + 60
_DEVICE_RECORD_STORE_TTL_SECONDS: Final[int] = _DEVICE_CODE_TTL_SECONDS + 60
_CLIENT_TTL_SECONDS: Final[int] = 3600

# Caps: each entry is at most ~1 KB, so a few thousand entries per map is a few
# MB total on the task — negligible — while still dwarfing realistic concurrent
# login volume (tens of simultaneous handshakes). The cap is a backstop the
# normal path never reaches; TTL sweeps keep steady-state occupancy far below it.
_MAX_CLIENTS: Final[int] = 2000
_MAX_STATES: Final[int] = 2000
_MAX_AUTH_CODES: Final[int] = 2000
_MAX_DEVICE_RECORDS: Final[int] = 2000

# Refresh grants are only minted after a successful authentication and are
# persisted to a DynamoDB-durable, per-user-partitioned store
# (:mod:`rivus.mcp.oauth_refresh_store`, ADR-064) so a long-running executor can
# refresh for the full refresh lifetime and across an ECS restart. Only a keyed
# hash of the secret is stored — never the plaintext — and the provider's own
# ``expires_at`` check returns the proper ``invalid_grant`` on a lapsed grant.

# The dynamic-registration endpoint mints a fresh server-side ``client_id`` per
# call and exposes no request/IP to the provider, so it has no stable per-caller
# identity to rate-limit on. It shares one sentinel bucket, which — together with
# the global window and the ``clients`` capacity cap — bounds registration flood.
_REGISTER_RATE_IDENTITY: Final[str] = "__rivus_mcp_register__"


def _reused_access_token_expires_in(rivus_token: str) -> int | None:
    """Advertise the real remaining life (RFC 6749 §5.1) of a reused access token.

    The device- and auth-code grants return the caller's own ``X-Rivus-Token``
    verbatim, which may be near the end of its lifetime — so a client scheduling
    proactive refresh off ``expires_in`` must see the token's actual remaining
    seconds, not the full TTL, or it would 401 early. A PAT carries no JWT ``exp``
    (its lifetime is managed by the PAT store), so its remaining life is
    advertised as unknown rather than decoded (which would raise).
    """
    if rivus_token.startswith(PAT_TOKEN_PREFIX):
        return None
    return max(0, int(decode_user_token(rivus_token)["exp"]) - int(time.time()))


_V = TypeVar("_V")


@dataclass
class _TtlEntry(Generic[_V]):
    value: _V
    expires_at_monotonic: float


class _BoundedTtlStore(Generic[_V]):
    """In-memory ``str``-keyed store with per-entry TTL and a hard capacity.

    Expiry uses a monotonic clock (immune to wall-clock jumps). ``try_put``
    sweeps expired entries first and then either stores the entry or, when the
    map is still at capacity, refuses it by returning ``False`` (an explicit,
    single-path capacity signal the caller turns into a proper OAuth error — no
    exceptions for this deterministic condition). A full scan on each write is
    acceptable because the store is hard-capped at a few thousand entries, so the
    sweep is O(capacity)-bounded and only runs on mutating calls; ``get``/``pop``
    additionally expire the touched key lazily.

    A ``threading.Lock`` guards every read-modify-write so the sweep/cap
    invariant holds even if the store is ever driven concurrently. Today's hosted
    deployment is a single cooperative-asyncio uvicorn worker where these sync
    methods never interleave, but nothing in the code enforces that; the lock
    keeps a future ``--workers``/thread-pool change from silently reopening the
    cap-bypass (and hence OOM) risk. At the few-thousand-entry cap the critical
    sections are trivial, so contention is negligible.
    """

    def __init__(
        self,
        *,
        ttl_seconds: float,
        max_entries: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        if max_entries <= 0:
            raise ValueError("max_entries must be positive")
        self._ttl_seconds = ttl_seconds
        self._max_entries = max_entries
        self._clock = clock
        self._lock = Lock()
        self._entries: dict[str, _TtlEntry[_V]] = {}

    def _sweep(self) -> None:
        # Caller must hold ``self._lock``.
        now = self._clock()
        expired = [key for key, entry in self._entries.items() if entry.expires_at_monotonic <= now]
        for key in expired:
            del self._entries[key]

    def try_put(self, key: str, value: _V) -> bool:
        """Store ``value`` under ``key``; return ``False`` if at capacity."""
        with self._lock:
            self._sweep()
            if key not in self._entries and len(self._entries) >= self._max_entries:
                return False
            self._entries[key] = _TtlEntry(
                value=value, expires_at_monotonic=self._clock() + self._ttl_seconds
            )
            return True

    def get(self, key: str) -> _V | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry.expires_at_monotonic <= self._clock():
                del self._entries[key]
                return None
            return entry.value

    def pop(self, key: str) -> _V | None:
        with self._lock:
            entry = self._entries.pop(key, None)
            if entry is None:
                return None
            if entry.expires_at_monotonic <= self._clock():
                return None
            return entry.value

    def __contains__(self, key: str) -> bool:
        return self.get(key) is not None

    def __len__(self) -> int:
        return len(self._entries)


@dataclass(frozen=True)
class _StateRecord:
    redirect_uri: str
    redirect_uri_provided_explicitly: bool
    code_challenge: str
    client_id: str
    resource: str | None


@dataclass(frozen=True)
class _AuthCodeRecord:
    code: AuthorizationCode
    rivus_token: str


@dataclass
class _DeviceRecord:
    client_id: str
    resource: str | None
    user_code: str
    created_at: float
    user_id: str | None = None
    username: str | None = None
    rivus_token: str | None = None


class RivusMcpTokenVerifier(TokenVerifier):
    """Verify hosted MCP bearer tokens through the existing Rivus user registry."""

    async def verify_token(self, token: str) -> AccessToken | None:
        validation = validate_user_token_identity(token, _server()._user_registry.get_by_id)
        if validation.status is not UserTokenValidationStatus.VALID:
            return None
        if validation.identity is None:
            return None
        # Stamp the identity's Rivus scope set alongside the protocol scope so the
        # per-tool wrapper can enforce it. ``_MCP_SCOPE`` is retained because the
        # SDK checks it against ``required_scopes``; the Rivus scopes are additive.
        return AccessToken(
            token=token,
            client_id="rivus-mcp-client",
            scopes=[_MCP_SCOPE, *validation.identity.scopes],
            expires_at=None,
            resource=None,
            subject=validation.identity.user_id,
            claims={"username": validation.identity.username},
        )


class RivusOAuthProvider(
    OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]
):
    """OAuth provider that issues existing Rivus user JWTs after browser login."""

    def __init__(self, server_url: str) -> None:
        self.server_url = server_url.rstrip("/")
        self.clients: _BoundedTtlStore[OAuthClientInformationFull] = _BoundedTtlStore(
            ttl_seconds=_CLIENT_TTL_SECONDS, max_entries=_MAX_CLIENTS
        )
        self.auth_codes: _BoundedTtlStore[_AuthCodeRecord] = _BoundedTtlStore(
            ttl_seconds=_AUTH_CODE_STORE_TTL_SECONDS, max_entries=_MAX_AUTH_CODES
        )
        self.states: _BoundedTtlStore[_StateRecord] = _BoundedTtlStore(
            ttl_seconds=_STATE_TTL_SECONDS, max_entries=_MAX_STATES
        )
        self.device_records: _BoundedTtlStore[_DeviceRecord] = _BoundedTtlStore(
            ttl_seconds=_DEVICE_RECORD_STORE_TTL_SECONDS, max_entries=_MAX_DEVICE_RECORDS
        )
        self.user_code_index: _BoundedTtlStore[str] = _BoundedTtlStore(
            ttl_seconds=_DEVICE_RECORD_STORE_TTL_SECONDS, max_entries=_MAX_DEVICE_RECORDS
        )

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        # Ephemeral (anonymous /register, 1h TTL) first, then the DynamoDB-durable
        # store a client is promoted into when it mints a refresh token. The SDK's
        # refresh-grant re-auth (ClientAuthenticator -> get_client) therefore
        # resolves for the full refresh lifetime and after an ECS restart (ADR-064).
        ephemeral = self.clients.get(client_id)
        if ephemeral is not None:
            return ephemeral
        return oauth_client_store.get_durable_client_by_id(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if not client_info.client_id:
            raise ValueError("client_id is required")
        if not allow_mcp_oauth_state_request(_REGISTER_RATE_IDENTITY):
            raise RegistrationError(
                error="invalid_client_metadata",
                error_description=MCP_OAUTH_STATE_RATE_LIMIT_MESSAGE,
            )
        if not self.clients.try_put(client_info.client_id, client_info):
            raise RegistrationError(
                error="invalid_client_metadata",
                error_description="Client registry is at capacity; retry shortly",
            )

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        if not client.client_id:
            raise ValueError("client_id is required")
        if params.code_challenge is None:
            raise ValueError("PKCE code_challenge is required")
        if not allow_mcp_oauth_state_request(client.client_id):
            raise AuthorizeError(
                error="temporarily_unavailable",
                error_description=MCP_OAUTH_STATE_RATE_LIMIT_MESSAGE,
            )
        state = params.state or secrets.token_urlsafe(24)
        record = _StateRecord(
            redirect_uri=str(params.redirect_uri),
            redirect_uri_provided_explicitly=bool(params.redirect_uri_provided_explicitly),
            code_challenge=params.code_challenge,
            client_id=client.client_id,
            resource=params.resource,
        )
        if not self.states.try_put(state, record):
            raise AuthorizeError(
                error="temporarily_unavailable",
                error_description="OAuth authorization state store is at capacity; retry shortly",
            )
        return f"{self.server_url}/login?state={state}"

    async def login_page(self, state: str) -> Response:
        if state not in self.states:
            raise HTTPException(status_code=400, detail="Invalid state")
        return RedirectResponse(url=_rivus_app_login_url(self.server_url, state), status_code=302)

    async def complete_login(self, request: Request) -> JSONResponse:
        body = await request.json()
        state = body.get("state")
        if not isinstance(state, str) or state == "":
            raise HTTPException(status_code=400, detail="state is required")
        token = request.headers.get("X-Rivus-Token")
        validation = validate_user_token_identity(token, _server()._user_registry.get_by_id)
        if validation.status is not UserTokenValidationStatus.VALID or validation.identity is None:
            raise HTTPException(status_code=401, detail=MISSING_USER_TOKEN_DETAIL)
        redirect_uri = self._create_authorization_redirect(
            state,
            validation.identity.user_id,
            token or "",
        )
        return JSONResponse({"redirect_uri": redirect_uri})

    def _create_authorization_redirect(self, state: str, user_id: str, rivus_token: str) -> str:
        state_record = self.states.pop(state)
        if state_record is None:
            raise HTTPException(status_code=400, detail="Invalid state")
        auth_code_value = f"rivus_mcp_{secrets.token_urlsafe(24)}"
        code = AuthorizationCode(
            code=auth_code_value,
            client_id=state_record.client_id,
            redirect_uri=AnyHttpUrl(state_record.redirect_uri),
            redirect_uri_provided_explicitly=state_record.redirect_uri_provided_explicitly,
            expires_at=time.time() + _AUTH_CODE_TTL_SECONDS,
            scopes=[_MCP_SCOPE],
            code_challenge=state_record.code_challenge,
            resource=state_record.resource,
            subject=user_id,
        )
        if not self.auth_codes.try_put(
            auth_code_value, _AuthCodeRecord(code=code, rivus_token=rivus_token)
        ):
            raise HTTPException(
                status_code=503, detail="Authorization code store is at capacity; retry login"
            )
        return construct_redirect_uri(state_record.redirect_uri, code=auth_code_value, state=state)

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        record = self.auth_codes.get(authorization_code)
        if record is None:
            return None
        if record.code.expires_at < time.time():
            self.auth_codes.pop(authorization_code)
            return None
        return record.code

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        record = self.auth_codes.pop(authorization_code.code)
        if record is None:
            raise ValueError("Invalid authorization code")
        user_id = authorization_code.subject
        if not user_id:
            raise ValueError("Authorization code is missing its resource owner")
        self._promote_durable_client(client, user_id)
        # ``issue_refresh_token`` always returns a token (it raises loudly when the
        # durable DynamoDB store is unreachable — no capacity ``None`` path).
        refresh_token = oauth_refresh_store.issue_refresh_token(
            user_id,
            authorization_code.client_id,
            tuple(authorization_code.scopes),
            int(time.time()) + _REFRESH_TOKEN_TTL_SECONDS,
        )
        return OAuthToken(
            access_token=record.rivus_token,
            token_type=_TOKEN_TYPE_BEARER,
            expires_in=_reused_access_token_expires_in(record.rivus_token),
            scope=" ".join(authorization_code.scopes),
            refresh_token=refresh_token,
        )

    async def load_access_token(self, token: str) -> AccessToken | None:
        return await RivusMcpTokenVerifier().verify_token(token)

    def _promote_durable_client(self, client: OAuthClientInformationFull, user_id: str) -> None:
        """Persist ``client`` to the durable store when it mints a refresh token.

        Promotion is the single authenticated trigger that writes to the durable
        store (ADR-064) — anonymous ``/register`` never reaches it. A per-user
        capacity breach surfaces as a proper OAuth ``invalid_client`` error
        without growing the store.
        """
        try:
            oauth_client_store.promote_client(
                user_id, client, int(time.time()) + _REFRESH_TOKEN_TTL_SECONDS
            )
        except OAuthDurableClientCapacityError as exc:
            raise TokenError("invalid_client", str(exc)) from exc

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        grant = oauth_refresh_store.load_grant(client.client_id or "", refresh_token)
        if grant is None:
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=grant.client_id,
            scopes=list(grant.scopes),
            expires_at=grant.expires_at,
            subject=grant.user_id,
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        grant = oauth_refresh_store.load_grant(client.client_id or "", refresh_token.token)
        if grant is None:
            raise TokenError("invalid_grant", "refresh token is not recognized")
        user = _server()._user_registry.get_by_id(grant.user_id)
        if user is None:
            oauth_refresh_store.revoke_by_token_id(grant.user_id, grant.token_id)
            raise TokenError("invalid_grant", "user for refresh token no longer exists")
        identity = user_identity_from_record(user)
        # Rotate: issue+persist the replacement FIRST while the presented grant is
        # still stored (AC8 / PR #816 FIX 1). If issuing raises (e.g. the durable
        # table is unreachable), the presented grant is left intact so the client
        # can retry with it instead of being stranded mid-run; only after the
        # replacement is persisted is the presented grant deleted (single-use).
        rotated_refresh = oauth_refresh_store.rotate_refresh_token(
            grant, int(time.time()) + _REFRESH_TOKEN_TTL_SECONDS
        )
        access_token = create_user_token(
            identity.user_id, identity.username, ttl_hours=USER_TOKEN_TTL_HOURS
        )
        return OAuthToken(
            access_token=access_token,
            token_type=_TOKEN_TYPE_BEARER,
            expires_in=USER_TOKEN_TTL_SECONDS,
            scope=" ".join(grant.scopes),
            refresh_token=rotated_refresh,
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        """Revoke a refresh grant (RFC 7009).

        The SDK's ``RevocationHandler`` resolves the raw string to an
        ``AccessToken``/``RefreshToken`` and authenticates + ownership-checks the
        client before calling this, so ``token`` is never the raw string. An
        earlier signature took ``str`` (silenced with ``type: ignore[override]``)
        and passed the model straight into ``revoke_refresh_token``, which does
        ``raw_token.startswith(...)`` — every real call raised AttributeError.

        Access tokens are stateless HS256 JWTs verified by signature and ``exp``
        with no denylist, so an already-issued one cannot be invalidated here and
        stays valid until it expires. Revoking the refresh grant is what stops
        the session being extended. Immediate access-token invalidation would
        need a durable denylist on the auth core contract — an architecture
        decision, not something to fake by returning success here.
        """
        if isinstance(token, RefreshToken):
            oauth_refresh_store.revoke_refresh_token(token.token)
            return
        logger.info(
            "mcp_oauth_revoke_access_token_not_invalidated",
            extra={
                "client_id": token.client_id,
                "reason": "stateless_jwt_no_denylist",
            },
        )

    async def create_device_authorization(self, request: Request) -> JSONResponse:
        form = await request.form()
        client_id = _require_form_text(form, "client_id")
        if not allow_mcp_oauth_state_request(client_id):
            return JSONResponse(
                {"error": "slow_down", "error_description": MCP_OAUTH_STATE_RATE_LIMIT_MESSAGE},
                status_code=429,
            )
        if client_id not in self.clients:
            return JSONResponse({"error": "invalid_client"}, status_code=400)
        resource = _optional_form_text(form, "resource")
        device_code = f"rivus_device_{secrets.token_urlsafe(32)}"
        user_code = secrets.token_hex(_USER_CODE_BYTES).upper()
        record = _DeviceRecord(
            client_id=client_id,
            resource=resource,
            user_code=user_code,
            created_at=time.time(),
        )
        capacity_error = JSONResponse(
            {
                "error": "slow_down",
                "error_description": "Device authorization store is at capacity; retry shortly",
            },
            status_code=429,
        )
        if not self.device_records.try_put(device_code, record):
            return capacity_error
        if not self.user_code_index.try_put(user_code, device_code):
            self.device_records.pop(device_code)
            return capacity_error
        return JSONResponse(
            {
                "device_code": device_code,
                "user_code": user_code,
                "verification_uri": _rivus_app_device_url(self.server_url, None),
                "verification_uri_complete": _rivus_app_device_url(self.server_url, user_code),
                "expires_in": _DEVICE_CODE_TTL_SECONDS,
                "interval": _DEVICE_POLL_INTERVAL_SECONDS,
            }
        )

    async def device_page(self, request: Request) -> RedirectResponse:
        # The device verification URI now lives in the Rivus app, mirroring the
        # authorization-code ``/login`` → app handshake: no password is ever typed
        # on the bare server origin. This server route survives only as a safe
        # redirect for any cached/old ``/device`` link — it never renders a form.
        user_code = request.query_params.get("user_code", "")
        return RedirectResponse(
            url=_rivus_app_device_url(self.server_url, user_code or None), status_code=302
        )

    async def approve_device(self, request: Request) -> Response:
        # Bind the pending device_code to the caller's EXISTING authenticated
        # session — the app POSTs the user's ``X-Rivus-Token`` (Bearer accepted via
        # the FB1 alias middleware), never a username/password. This mirrors
        # ``complete_login`` for the authorization-code flow.
        form = await request.form()
        user_code = _require_form_text(form, "user_code").upper()
        device_code = self.user_code_index.get(user_code)
        if device_code is None:
            raise HTTPException(status_code=400, detail="Invalid code")
        record = self.device_records.get(device_code)
        if record is None or _device_record_expired(record):
            raise HTTPException(status_code=400, detail="Expired code")
        # Rate-limit per user_code so brute-forcing the short device code space is
        # bounded, preserving the abuse guard the password path had.
        if not allow_mcp_login_attempt(user_code):
            raise HTTPException(status_code=429, detail=MCP_LOGIN_RATE_LIMIT_MESSAGE)
        token = request.headers.get("X-Rivus-Token")
        validation = validate_user_token_identity(token, _server()._user_registry.get_by_id)
        if validation.status is not UserTokenValidationStatus.VALID or validation.identity is None:
            raise HTTPException(status_code=401, detail=MISSING_USER_TOKEN_DETAIL)
        record.user_id = validation.identity.user_id
        record.username = validation.identity.username
        record.rivus_token = token
        return JSONResponse({"status": "approved", "user_code": user_code})

    async def exchange_device_token(self, request: Request) -> JSONResponse:
        form = await request.form()
        device_code = _require_form_text(form, "device_code")
        record = self.device_records.get(device_code)
        if record is None:
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
        if _device_record_expired(record):
            self.device_records.pop(device_code)
            self.user_code_index.pop(record.user_code)
            return JSONResponse({"error": "expired_token"}, status_code=400)
        if record.rivus_token is None or record.user_id is None:
            return JSONResponse({"error": "authorization_pending"}, status_code=428)
        token = record.rivus_token
        # Promote the client to the durable store, then mint the refresh grant
        # from it (ADR-064). Resolve through ``get_client`` (ephemeral AND durable)
        # rather than the ephemeral store alone: minting a refresh token for a
        # client that ``get_client`` cannot later resolve would hand back a token
        # that dies on its first use (the SDK re-auths the client via
        # ``get_client`` before every refresh) — the exact failure this feature
        # exists to prevent. If neither store has the client, fail loud with
        # ``invalid_client`` instead of issuing a dead-on-arrival token. A per-user
        # capacity breach is likewise surfaced to the polling client.
        client = await self.get_client(record.client_id)
        if client is None:
            return JSONResponse(
                {
                    "error": "invalid_client",
                    "error_description": "client registration expired; re-register and retry",
                },
                status_code=400,
            )
        try:
            oauth_client_store.promote_client(
                record.user_id,
                client,
                int(time.time()) + _REFRESH_TOKEN_TTL_SECONDS,
            )
        except OAuthDurableClientCapacityError as exc:
            return JSONResponse(
                {"error": "invalid_client", "error_description": str(exc)},
                status_code=400,
            )
        refresh_token = oauth_refresh_store.issue_refresh_token(
            record.user_id,
            record.client_id,
            (_MCP_SCOPE,),
            int(time.time()) + _REFRESH_TOKEN_TTL_SECONDS,
        )
        self.device_records.pop(device_code)
        self.user_code_index.pop(record.user_code)
        return JSONResponse(
            {
                "access_token": token,
                "token_type": _TOKEN_TYPE_BEARER,
                "scope": _MCP_SCOPE,
                "expires_in": _reused_access_token_expires_in(token),
                "refresh_token": refresh_token,
            }
        )


def mcp_scope() -> str:
    return _MCP_SCOPE


def _rivus_app_base_url(server_url: str) -> str:
    """Return the validated Rivus app origin for a browser handoff.

    Shared by the authorization-code login handoff and the device-approval
    handoff so both resolve the app URL through one path (``RIVUS_APP_URL`` for
    hosted deployments, ``http://localhost:5173`` for a loopback dev server).
    """
    configured = os.environ.get(_RIVUS_APP_URL_ENV)
    if configured:
        app_url = configured.rstrip("/")
    else:
        parsed = urlparse(server_url)
        if parsed.hostname in _LOOPBACK_HOSTS:
            app_url = "http://localhost:5173"
        else:
            raise RuntimeError("RIVUS_APP_URL is required for hosted Rivus MCP OAuth login")
    _validate_rivus_app_url(server_url, app_url)
    return app_url


def _rivus_app_login_url(server_url: str, state: str) -> str:
    return f"{_rivus_app_base_url(server_url)}/#/login?{urlencode({'mcp_state': state})}"


def _rivus_app_device_url(server_url: str, user_code: str | None) -> str:
    base = f"{_rivus_app_base_url(server_url)}/#/device"
    if user_code:
        return f"{base}?{urlencode({'user_code': user_code})}"
    return base


def _validate_rivus_app_url(server_url: str, app_url: str) -> None:
    parsed_server = urlparse(server_url)
    parsed_app = urlparse(app_url)
    if not parsed_app.scheme or not parsed_app.netloc:
        raise RuntimeError("RIVUS_APP_URL must be an absolute URL")
    hosted_mcp = parsed_server.hostname not in _LOOPBACK_HOSTS
    if hosted_mcp and parsed_app.hostname in _LOOPBACK_HOSTS:
        raise RuntimeError("RIVUS_APP_URL must point to the hosted Rivus UI for hosted MCP OAuth")


def _server():
    import rivus.server as server

    return server


def _device_record_expired(record: _DeviceRecord) -> bool:
    return time.time() - record.created_at > _DEVICE_CODE_TTL_SECONDS


def _require_form_text(form: Any, name: str) -> str:
    value = form.get(name)
    if not isinstance(value, str) or value == "":
        raise HTTPException(status_code=400, detail=f"{name} is required")
    return value


def _optional_form_text(form: Any, name: str) -> str | None:
    value = form.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail=f"{name} must be text")
    return value or None


__all__ = ["RivusMcpTokenVerifier", "RivusOAuthProvider", "mcp_scope"]
