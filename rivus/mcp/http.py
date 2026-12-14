"""Hosted HTTP transport for the Rivus MCP boundary."""

from __future__ import annotations

import functools
import inspect
import os
from collections.abc import Callable
from ipaddress import ip_address
from typing import Any, Final
from urllib.parse import urlparse

import anyio
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl, TypeAdapter
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Match, Mount, Route
from starlette.types import Receive, Scope, Send

from rivus.edge_verify import EDGE_ORIGIN_AUTH_HEADER_BYTES, is_edge_verified
from rivus.mcp import server as mcp_server
from rivus.mcp.contracts import (
    GUIDE_REQUEST_TOPICS,
    HOSTED_BACKTEST_RUNNER_TOOL_NAMES,
    HOSTED_LIVE_TOOL_NAMES,
    HOSTED_READ_ONLY_TOOL_NAMES,
)
from rivus.mcp.oauth import RivusOAuthProvider, mcp_scope
from rivus.mcp.tools_auth import MCP_REGISTER_IP_RATE_LIMIT_MESSAGE, allow_mcp_register_ip
from rivus.mcp.tools_guides import read_guide_markdown
from rivus.token_scopes import RivusTokenScope

_MCP_SERVER_NAME: Final[str] = "rivus"
_MCP_STREAMABLE_HTTP_PATH: Final[str] = "/"
_MCP_PUBLIC_PATH: Final[str] = "/mcp"
_MCP_PUBLIC_URL_ENV: Final[str] = "RIVUS_MCP_PUBLIC_URL"

_PARENT_OAUTH_ROUTE_PATHS: Final[frozenset[str]] = frozenset(
    {
        "/.well-known/oauth-authorization-server",
        "/authorize",
        "/token",
        "/register",
        "/.well-known/oauth-protected-resource/mcp",
        "/login",
        "/login/complete",
        "/device/authorize",
        "/device",
        "/device/approve",
        "/device/token",
    }
)

# RFC 8414 section 3.1: for an issuer URL with a path component (Rivus's
# issuer is ``https://host/mcp``), the well-known suffix is inserted BEFORE
# the path, i.e. ``https://host/.well-known/oauth-authorization-server/mcp``
# -- not after it. This is the exact path spec-compliant OAuth clients (incl.
# the Claude connector) request for AS metadata discovery. The sub-app's own
# authorization-server-metadata route only exists at the un-suffixed
# ``/.well-known/oauth-authorization-server`` (see _PARENT_OAUTH_ROUTE_PATHS
# above), so without this alias the RFC-correct URL 404s.
_AS_METADATA_ROUTE_PATH: Final[str] = "/.well-known/oauth-authorization-server"
_AS_METADATA_ROUTE_RFC8414_ALIAS_PATH: Final[str] = "/.well-known/oauth-authorization-server/mcp"

# The SDK's dynamic-registration route, relative to the mounted sub-app.
_REGISTER_PATH: Final[str] = "/register"


def _is_loopback_host(host: str) -> bool:
    """Return whether ``host`` is a loopback IP (a local/direct deployment)."""
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def _register_source_ip(scope: Scope) -> str | None:
    """Resolve the source IP for a ``POST /register`` from a trusted header.

    Trust model (ADR-064): the hosted MCP task always sits behind Cloudflare (the
    ``mcp.rivus.global`` Worker) plus the ECS edge. The Worker stamps the real,
    Cloudflare-verified client IP into ``X-Rivus-Client-IP`` after stripping any
    client-supplied copy (and any ``X-Forwarded-For``), so that header — not any
    client-controllable one — is the authoritative source. We also accept
    ``CF-Connecting-IP`` (Cloudflare-set, non-spoofable via the Worker) as a
    fallback for the direct-Cloudflare path. We deliberately never trust
    ``X-Forwarded-For``: Cloudflare APPENDS to a client-supplied XFF rather than
    replacing it, so a left-most-XFF trust would be both bypassable (rotate the
    value to dodge the cap) and abusable (pin a victim's IP to lock it out).

    Fallback is loopback-only: only when the direct peer is a loopback address (a
    local-dev / in-process-test deployment) is it used as the key. In the hosted
    path the direct peer is the SHARED proxy/edge, so keying on it would bucket
    every caller together and let one flood lock out ALL onboarding — a
    self-inflicted DoS worse than the risk this guard exists to reduce. So when no
    trusted per-client header is present and the peer is not loopback, we return
    ``None`` and fail open: the global limiter, the ephemeral cap, and the
    authoritative Cloudflare WAF rate-limit rule all still apply.

    ADR-066 extension: the trusted ``X-Rivus-Client-IP`` / ``CF-Connecting-IP``
    headers are honored ONLY when the request also carries a valid
    Worker-injected ``X-Rivus-Edge-Auth`` header — closing the forge/rotate/frame
    vector even in fail-open mode (unconfigured edge secret), where an
    unverifiable edge header means the client-IP headers are never trusted and
    the loopback-only fallback below is the only path.
    """
    header_ip: dict[bytes, str] = {}
    edge_header_value: str | None = None
    for name, value in scope.get("headers") or ():
        if name in (b"x-rivus-client-ip", b"cf-connecting-ip"):
            decoded = value.decode("latin-1").strip()
            if decoded:
                header_ip[name] = decoded
        elif name == EDGE_ORIGIN_AUTH_HEADER_BYTES:
            edge_header_value = value.decode("latin-1").strip()
    if is_edge_verified(edge_header_value):
        trusted = header_ip.get(b"x-rivus-client-ip") or header_ip.get(b"cf-connecting-ip")
        if trusted:
            return trusted
    client = scope.get("client")
    if client and _is_loopback_host(str(client[0])):
        return str(client[0])
    return None


class _RegisterIpRateLimitMiddleware:
    """Throttle ``POST /register`` per source IP (ADR-064 defense-in-depth).

    Additive to the global OAuth-state limiter and the ephemeral ``clients``
    capacity cap: a single flooding source is slowed without touching legitimate
    callers on other IPs. The cap is generous, so a real one-shot registration is
    never throttled.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Only HTTP request scopes carry an HTTP method, so matching POST /register
        # implicitly excludes websocket/lifespan scopes (which pass straight
        # through to the wrapped app).
        if scope.get("method") == "POST" and scope.get("path") == _REGISTER_PATH:
            source_ip = _register_source_ip(scope)
            if source_ip is not None and not allow_mcp_register_ip(source_ip):
                response = JSONResponse(
                    {"error": "slow_down", "error_description": MCP_REGISTER_IP_RATE_LIMIT_MESSAGE},
                    status_code=429,
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def _mcp_public_url() -> str:
    configured = os.environ.get(_MCP_PUBLIC_URL_ENV)
    if configured:
        return _canonical_mcp_public_url(configured)
    raise RuntimeError(
        "RIVUS_MCP_PUBLIC_URL is required for Rivus MCP OAuth metadata; "
        "set it in rivus.env.local (or rivus.env for a shared value) to the "
        "publicly reachable URL where this server's /mcp mount is served, "
        "e.g. http://localhost:8000/mcp for local dev. This is a real "
        "per-developer value that must match your OAuth redirect URIs exactly — "
        "do not hardcode a default, as a guessed URL would break the OAuth flow."
    )


def _canonical_mcp_public_url(value: str) -> str:
    normalized = value.rstrip("/")
    parsed = urlparse(normalized)
    if not parsed.scheme or not parsed.netloc:
        raise RuntimeError("RIVUS_MCP_PUBLIC_URL must be an absolute URL")
    if parsed.path in {"", "/"}:
        return f"{normalized.rstrip('/')}{_MCP_PUBLIC_PATH}"
    if parsed.path == _MCP_PUBLIC_PATH:
        return normalized
    raise RuntimeError("RIVUS_MCP_PUBLIC_URL must be the mounted MCP URL ending in /mcp")


def _http_url(value: str) -> AnyHttpUrl:
    return TypeAdapter(AnyHttpUrl).validate_python(value)


def _current_bearer_token() -> str:
    access_token = get_access_token()
    if access_token is None or not access_token.token:
        raise ValueError("Missing authenticated Rivus MCP bearer token")
    return access_token.token


# The known Rivus scope values, used to filter the protocol scope out of the
# stamped AccessToken scope list when enforcing per-tool access.
_KNOWN_RIVUS_SCOPES: Final[frozenset[str]] = frozenset(scope.value for scope in RivusTokenScope)

# Per-scope hosted-tool allowlist for every NON-``FULL`` scope. ``FULL`` is
# absent because it is short-circuited to "all tools" before this map is
# consulted; every other member of ``RivusTokenScope`` MUST have an entry so the
# lookup below can index it without a default (a missing key is a real wiring bug
# and fails loudly). A scoped credential may call a tool iff it appears in the
# union of its scopes' allowlists — the scope→tool mapping is single-sourced from
# the ``contracts`` tuples.
_SCOPE_HOSTED_TOOL_NAMES: Final[dict[str, frozenset[str]]] = {
    RivusTokenScope.LIVE_EXECUTION.value: frozenset(HOSTED_LIVE_TOOL_NAMES),
    RivusTokenScope.BACKTEST_RUNNER.value: frozenset(HOSTED_BACKTEST_RUNNER_TOOL_NAMES),
    RivusTokenScope.READ_ONLY.value: frozenset(HOSTED_READ_ONLY_TOOL_NAMES),
}
# Compile-time invariant: exactly the non-FULL scopes are keyed, so the lookup in
# ``_enforce_tool_scope`` never needs a fallback and a newly added scope cannot
# ship without its allowlist.
assert set(_SCOPE_HOSTED_TOOL_NAMES) == {
    scope.value for scope in RivusTokenScope if scope is not RivusTokenScope.FULL
}


def _enforce_tool_scope(tool_name: str) -> None:
    """Reject the current call when the bearer credential's scope forbids ``tool_name``.

    A ``FULL``-scoped credential (user JWT or full PAT) passes every tool. A
    scoped PAT may call a tool only if that tool appears in the allowlist of one
    of its scopes (``_SCOPE_HOSTED_TOOL_NAMES``); any other hosted tool raises an
    auth error naming the caller's scopes. Referencing the ``contracts`` tuples
    through that map keeps the scope→tool mapping single-sourced.
    """
    access_token = get_access_token()
    if access_token is None:
        raise ValueError("Missing authenticated Rivus MCP bearer token")
    rivus_scopes = {scope for scope in access_token.scopes if scope in _KNOWN_RIVUS_SCOPES}
    if RivusTokenScope.FULL in rivus_scopes:
        return
    allowed: set[str] = set()
    for scope in rivus_scopes:
        allowed |= _SCOPE_HOSTED_TOOL_NAMES[scope]
    if tool_name in allowed:
        return
    raise ValueError(
        f"This token is scoped to {sorted(rivus_scopes)} and cannot call "
        f"'{tool_name}'; the '{RivusTokenScope.FULL.value}' scope is required, "
        "or a scope whose allowlist includes this tool."
    )


def _tool_with_context_bearer(tool: Callable[..., Any]) -> Callable[..., Any]:
    signature = inspect.signature(tool)
    inject_token = "token" in signature.parameters
    tool_name = tool.__name__
    public_parameters = [
        parameter
        for name, parameter in signature.parameters.items()
        if not (inject_token and name == "token")
    ]

    @functools.wraps(tool)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        _enforce_tool_scope(tool_name)
        call_kwargs = dict(kwargs)
        if inject_token:
            call_kwargs["token"] = _current_bearer_token()
        if inspect.iscoroutinefunction(tool):
            return await tool(*args, **call_kwargs)
        call = functools.partial(tool, *args, **call_kwargs)
        return await anyio.to_thread.run_sync(call)

    wrapper.__signature__ = signature.replace(parameters=public_parameters)  # type: ignore[attr-defined]
    return wrapper


def _register_guide_resources(hosted: FastMCP) -> None:
    """Register ``rivus://guides/<topic>`` resources serving guide markdown.

    Resource-capable clients read the same one-pagers the ``get_guide`` tool
    returns; a static resource per known topic keeps every URI concrete rather
    than relying on template matching. Guide files are resolved through the one
    explicit ``rivus/mcp/guides/`` path (no fallback); a missing file raises.
    """

    def _make_reader(topic: str) -> Callable[[], str]:
        def _read() -> str:
            return read_guide_markdown(topic)

        _read.__name__ = f"guide_resource_{topic.replace('-', '_')}"
        return _read

    for topic in GUIDE_REQUEST_TOPICS:
        hosted.resource(
            f"rivus://guides/{topic}",
            name=f"guide:{topic}",
            description=f"Rivus MCP agent guide: {topic}",
            mime_type="text/markdown",
        )(_make_reader(topic))


async def oauth_login_complete(request: Request) -> JSONResponse:
    """POST /mcp/login/complete — complete the Rivus-app OAuth login.

    Module-level (rather than a closure inside ``create_rivus_mcp_app``) so the
    endpoint matrix can resolve the live handler by name via ``rivus.server``;
    the provider instance is bound to the sub-app's state at creation time.
    """
    provider: RivusOAuthProvider = request.app.state.oauth_provider
    return await provider.complete_login(request)


def create_rivus_mcp_app() -> Starlette:
    """Create the hosted Rivus MCP Streamable HTTP ASGI app.

    The transport registers only existing MCP boundary functions from
    ``rivus.mcp.server``. It does not introduce a second tool registry, store, or
    domain model.
    """
    public_url = _mcp_public_url()
    oauth_provider = RivusOAuthProvider(public_url)
    scope = mcp_scope()
    hosted = FastMCP(
        _MCP_SERVER_NAME,
        instructions=(
            "Rivus is an MCP-first automated trading research platform. Routing: "
            "authenticate with the Rivus OAuth flow, then auth_me to confirm "
            "identity and tier; get_agent_startup_guide for the guide index and "
            "your resume context; get_guide(topic) for a lifecycle one-pager. "
            "Lifecycles: alpha mining (kind=alpha) discovers signals; ML research "
            "(kind=ml) trains and promotes models; strategy development "
            "(kind=strategy) builds and gates a tradeable strategy; live "
            "execution runs the paper/live trade loop. Broker credentials and "
            "broker order placement stay outside Rivus MCP."
        ),
        auth_server_provider=oauth_provider,
        auth=AuthSettings(
            issuer_url=_http_url(public_url),
            resource_server_url=_http_url(public_url),
            client_registration_options=ClientRegistrationOptions(
                enabled=True,
                valid_scopes=[scope],
                default_scopes=[scope],
            ),
            # Exposes POST /revoke (RFC 7009) so an MCP client can log out —
            # RivusOAuthProvider.revoke_token already implements the handler,
            # but the SDK only mounts the route/advertises it when this is on.
            revocation_options=RevocationOptions(enabled=True),
            required_scopes=[scope],
        ),
        streamable_http_path=_MCP_STREAMABLE_HTTP_PATH,
        stateless_http=True,
        json_response=True,
        # Hosted staging/prod run behind public HTTPS hostnames; Rivus MCP auth
        # remains the access boundary rather than the SDK's localhost guard.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    for tool_name in mcp_server.hosted_tool_names():
        tool = getattr(mcp_server, tool_name)
        hosted.tool(name=tool_name)(_tool_with_context_bearer(tool))

    _register_guide_resources(hosted)

    @hosted.custom_route("/login", methods=["GET"], include_in_schema=False)
    async def oauth_login(request: Request):
        state = request.query_params["state"] if "state" in request.query_params else ""
        return await oauth_provider.login_page(state)

    hosted.custom_route("/login/complete", methods=["POST"], include_in_schema=False)(
        oauth_login_complete
    )

    @hosted.custom_route("/device/authorize", methods=["POST"], include_in_schema=False)
    async def oauth_device_authorize(request: Request):
        return await oauth_provider.create_device_authorization(request)

    @hosted.custom_route("/device", methods=["GET"], include_in_schema=False)
    async def oauth_device_page(request: Request):
        return await oauth_provider.device_page(request)

    @hosted.custom_route("/device/approve", methods=["POST"], include_in_schema=False)
    async def oauth_device_approve(request: Request):
        return await oauth_provider.approve_device(request)

    @hosted.custom_route("/device/token", methods=["POST"], include_in_schema=False)
    async def oauth_device_token(request: Request):
        return await oauth_provider.exchange_device_token(request)

    @hosted.custom_route("/healthz", methods=["GET"], include_in_schema=False)
    async def healthz(_request):
        return JSONResponse(
            {
                "status": "ok",
                "server": _MCP_SERVER_NAME,
                "transport": "streamable_http",
                "tools": len(mcp_server.hosted_tool_names()),
                "auth": "rivus_oauth",
            }
        )

    app = hosted.streamable_http_app()
    # Per-source-IP guard on POST /register (ADR-064). Applied to the sub-app so
    # it covers the mounted registration endpoint (/mcp/register — the endpoint
    # advertised in AS metadata) and the in-process test client; the root-level
    # discovery aliases remain bounded by the global OAuth-state limiter.
    app.add_middleware(_RegisterIpRateLimitMiddleware)
    # The module-level /login/complete handler resolves the provider from the
    # sub-app's state — bind the instance created for this app.
    app.state.oauth_provider = oauth_provider
    # The REST tool-catalog endpoint reads the same FastMCP tool manager the
    # Streamable HTTP transport serves, so its schemas cannot drift from what
    # an authenticated client receives from ``tools/list``.
    app.state.rivus_mcp_fastmcp = hosted
    return app


def hosted_tool_names() -> tuple[str, ...]:
    """Return the discovered hosted MCP tool catalog for tests and diagnostics."""
    return mcp_server.hosted_tool_names()


async def hosted_tool_catalog(fastmcp: FastMCP) -> list[dict[str, Any]]:
    """Return the live hosted MCP tool catalog with input schemas.

    Reads the FastMCP instance behind the mounted Streamable HTTP transport
    (the same object whose tool manager answers ``tools/list``), so the REST
    catalog is a projection of the protocol surface rather than a second
    registry. Each entry carries the tool name, optional title, description,
    and the JSON Schema accepted as ``inputSchema`` by the MCP protocol.
    """
    tools = await fastmcp.list_tools()
    return [
        {
            "name": tool.name,
            "title": tool.title,
            "description": tool.description,
            "inputSchema": tool.inputSchema,
        }
        for tool in tools
    ]


def mcp_protocol_openapi_path() -> dict[str, Any]:
    """Return the OpenAPI path entry for the MCP Streamable HTTP endpoint.

    FastAPI cannot document the ``/mcp`` Starlette mount (mounted sub-apps are
    excluded from OpenAPI by design), so the parent app injects this entry
    into its generated schema. The path documents the real protocol endpoint
    the mount serves — ``POST /mcp/`` for JSON-RPC 2.0 messages — and points
    at the OAuth discovery metadata instead of exposing the OAuth/device
    routes themselves, which are JSON-RPC/OAuth flows rather than REST
    operations and stay out of OpenAPI.
    """
    return {
        "post": {
            "summary": "MCP Streamable HTTP (JSON-RPC protocol)",
            "description": (
                "Rivus's MCP server is exposed as a Streamable HTTP transport. "
                "This is a JSON-RPC 2.0 endpoint, not a REST API: send MCP "
                "messages such as `initialize`, `tools/list`, and "
                "`tools/call` with an `Authorization: Bearer` token obtained "
                "through the OAuth flow advertised by the discovery metadata "
                "below.\n\n"
                "Discovery and health:\n"
                "- Authorization-server metadata: `/.well-known/oauth-authorization-server`\n"
                "- Protected-resource metadata: `/.well-known/oauth-protected-resource/mcp`\n"
                "- Transport health: `/mcp/healthz`\n\n"
                "The REST management surface for MCP lives under `/api/mcp/*`."
            ),
            "tags": ["mcp"],
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "title": "JsonRpcRequest",
                            "description": "An MCP JSON-RPC 2.0 message.",
                            "properties": {
                                "jsonrpc": {"type": "string", "const": "2.0"},
                                "method": {"type": "string"},
                                "params": {"type": "object"},
                                "id": {"anyOf": [{"type": "integer"}, {"type": "string"}]},
                            },
                            "required": ["jsonrpc", "method", "id"],
                        }
                    }
                },
            },
            "responses": {
                "200": {
                    "description": (
                        "MCP JSON-RPC 2.0 response. Session-listen requests "
                        "stream server events as `text/event-stream`."
                    ),
                    "content": {
                        "application/json": {"schema": {"type": "object"}},
                        "text/event-stream": {"schema": {"type": "string"}},
                    },
                },
                "401": {"description": "Missing or invalid bearer token (OAuth required)."},
            },
        }
    }


def _parent_oauth_route_alias(route: Route, alias_path: str | None = None) -> Route:
    exposed_path = alias_path or route.path

    async def alias_endpoint(request: Request) -> Response:
        messages: list[dict[str, Any]] = []

        async def send(message: dict[str, Any]) -> None:
            messages.append(message)

        await route.app(request.scope, request.receive, send)

        status_code = 500
        raw_headers: list[tuple[bytes, bytes]] = []
        body_parts: list[bytes] = []
        for message in messages:
            message_type = message.get("type")
            if message_type == "http.response.start":
                status_code = int(message["status"])
                raw_headers = list(message.get("headers", []))
            elif message_type == "http.response.body":
                body_parts.append(message.get("body", b""))

        response = Response(content=b"".join(body_parts), status_code=status_code)
        response.raw_headers = tuple(raw_headers)
        return response

    alias_endpoint.__name__ = (
        f"mcp_parent_oauth_alias_{route.name or exposed_path.strip('/').replace('/', '_')}"
    )
    return Route(
        exposed_path,
        endpoint=alias_endpoint,
        methods=route.methods,
        name=route.name,
        include_in_schema=False,
    )


def parent_oauth_route_aliases(mcp_app: Starlette) -> tuple[Route, ...]:
    """Return root-level OAuth route aliases for a mounted ``/mcp`` app.

    RFC 9728 protected-resource metadata for ``https://host/mcp`` lives at
    ``https://host/.well-known/oauth-protected-resource/mcp``. Some clients also
    probe the authorization-server metadata at the issuer host before following
    the issuer path. Rivus mounts the Streamable HTTP MCP app at ``/mcp``, so the
    sub-app's auth routes would otherwise sit only under ``/mcp/...`` and these
    standard discovery probes would 404.

    The returned routes reuse the provider-bound handlers from ``mcp_app`` while
    presenting them as regular request endpoints to parent-app middleware. The
    MCP protocol route itself is intentionally not aliased to the parent app.
    """
    aliases: list[Route] = []
    for route in mcp_app.routes:
        if not isinstance(route, Route):
            continue
        if route.path not in _PARENT_OAUTH_ROUTE_PATHS:
            continue
        aliases.append(_parent_oauth_route_alias(route))
        if route.path == _AS_METADATA_ROUTE_PATH:
            aliases.append(
                _parent_oauth_route_alias(route, alias_path=_AS_METADATA_ROUTE_RFC8414_ALIAS_PATH)
            )
    return tuple(aliases)


class _MountRootDispatch:
    """ASGI pass-through that reuses ``mount`` for its own root path.

    Streaming, not buffering: the MCP streamable-HTTP transport's ``GET``
    listen-stream (server-sent events) is long-lived, so replaying it through
    a buffer-then-respond helper would hang the client and grow the buffer
    without bound. Forwarding ``receive``/``send`` straight into
    ``mount.handle`` keeps every method — including that stream — behaving
    identically to a real request against the mount's own trailing-slash
    root.
    """

    def __init__(self, mount: Mount) -> None:
        self._mount = mount
        # slowapi's SlowAPIMiddleware looks up ``route.endpoint.__name__`` to
        # decide rate-limit exemptions (see slowapi.middleware._get_route_name).
        # A function endpoint has this for free; a callable-class instance does
        # not, so it must be set explicitly here — the same reason
        # ``_parent_oauth_route_alias`` below sets ``alias_endpoint.__name__``.
        self.__name__ = f"mcp_mount_root_dispatch_{mount.name or mount.path.strip('/')}"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        probe_scope = dict(scope)
        probe_scope["path"] = probe_scope.get("root_path", "") + self._mount.path + "/"
        match, child_scope = self._mount.matches(probe_scope)
        if match != Match.FULL:  # pragma: no cover - mount.path is fixed at "/mcp"
            raise RuntimeError(
                f"Rivus MCP mount {self._mount.path!r} did not match its own root path"
            )
        await self._mount.handle({**probe_scope, **child_scope}, receive, send)


def mcp_mount_root_route(mount: Mount) -> Route:
    """Give the bare mount path (``/mcp``, no trailing slash) a FULL match.

    Starlette's ``Mount`` only FULL-matches ``<mount.path>/<anything>``
    (including empty, i.e. a trailing slash) — see ``Mount.__init__``'s
    ``compile_path(self.path + "/{path:path}")``. A bare request to
    ``<mount.path>`` therefore falls through to the router's
    ``redirect_slashes`` fallback and gets a 307, which drops the
    ``Authorization`` header for HTTP clients that don't forward it across a
    redirect. ``_canonical_mcp_public_url`` also advertises exactly the bare
    form as the canonical MCP endpoint, so this is the URL every hosted MCP
    client is handed and will call.

    This route reuses the same ``Mount``'s ``matches``/``handle`` against a
    synthetic scope for the mount's own root (``<mount.path>/``), so its
    behavior is guaranteed identical to what the mount already does for the
    trailing-slash form: same sub-app instance, same auth middleware, same
    OAuth state store — not a second app. It does not touch
    ``redirect_slashes`` for any other route. No ``methods`` list is passed:
    an ASGI-class endpoint (as opposed to a function/method endpoint) makes
    Starlette treat this route as matching any HTTP method, mirroring the
    mount's own sub-route (``methods=None``) exactly.
    """

    return Route(
        mount.path,
        endpoint=_MountRootDispatch(mount),
        name=f"{mount.name}-root" if mount.name else None,
        include_in_schema=False,
    )


__all__ = [
    "create_rivus_mcp_app",
    "hosted_tool_catalog",
    "hosted_tool_names",
    "mcp_protocol_openapi_path",
    "mcp_mount_root_route",
    "parent_oauth_route_aliases",
]
