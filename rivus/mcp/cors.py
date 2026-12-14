"""Path-scoped CORS for the MCP Streamable HTTP and OAuth discovery surfaces.

REST/UI CORS stays on FastAPI ``CORSMiddleware`` (allow-listed origins,
credentials on). Chromium MCP clients (Cursor's Shared MCP process) send an
``Origin`` that is not the Rivus app origin, so that global policy 400s the
preflight. This middleware owns ``/mcp`` and ``/.well-known/oauth-*`` instead:
it reflects the request Origin, never emits ``Allow-Credentials``, and
overwrites any CORS headers the inner credentialed middleware would add so a
response never carries both policies.
"""

from __future__ import annotations

from typing import Final

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MCP_CORS_EXACT_PATHS: Final[frozenset[str]] = frozenset({"/mcp"})
MCP_CORS_PREFIXES: Final[tuple[str, ...]] = ("/mcp/", "/.well-known/oauth-")
MCP_CORS_ALLOW_HEADERS: Final[str] = (
    "Authorization, Content-Type, Accept, MCP-Protocol-Version, MCP-Session-Id, "
    "X-Rivus-MCP-Target, X-Rivus-Token"
)
MCP_CORS_EXPOSE_HEADERS: Final[str] = "MCP-Session-Id, WWW-Authenticate"
MCP_CORS_ALLOW_METHODS: Final[str] = "DELETE, GET, HEAD, OPTIONS, POST"
MCP_CORS_MAX_AGE: Final[str] = "600"

_HEADER_ALLOW_ORIGIN: Final[bytes] = b"access-control-allow-origin"
_HEADER_ALLOW_CREDENTIALS: Final[bytes] = b"access-control-allow-credentials"
_HEADER_ALLOW_HEADERS: Final[bytes] = b"access-control-allow-headers"
_HEADER_ALLOW_METHODS: Final[bytes] = b"access-control-allow-methods"
_HEADER_EXPOSE: Final[bytes] = b"access-control-expose-headers"
_HEADER_MAX_AGE: Final[bytes] = b"access-control-max-age"
_HEADER_VARY: Final[bytes] = b"vary"
_STRIP_ON_RESPONSE: Final[frozenset[bytes]] = frozenset(
    {
        _HEADER_ALLOW_ORIGIN,
        _HEADER_ALLOW_CREDENTIALS,
        _HEADER_EXPOSE,
    }
)


def is_mcp_cors_path(path: str) -> bool:
    """Return whether ``path`` is owned by the MCP CORS policy."""
    return path in MCP_CORS_EXACT_PATHS or path.startswith(MCP_CORS_PREFIXES)


def apply_mcp_cors_response_headers(
    raw_headers: list[tuple[bytes, bytes]], origin: str
) -> list[tuple[bytes, bytes]]:
    """Replace inner CORS headers with the credential-free MCP policy."""
    vary_parts: list[str] = []
    kept: list[tuple[bytes, bytes]] = []
    for name, value in raw_headers:
        lowered = name.lower()
        if lowered in _STRIP_ON_RESPONSE:
            continue
        if lowered == _HEADER_VARY:
            vary_parts.extend(
                part.strip() for part in value.decode("latin-1").split(",") if part.strip()
            )
            continue
        kept.append((name, value))
    if "Origin" not in vary_parts:
        vary_parts.append("Origin")
    kept.append((_HEADER_VARY, ", ".join(vary_parts).encode("latin-1")))
    kept.append((_HEADER_ALLOW_ORIGIN, origin.encode("latin-1")))
    kept.append((_HEADER_EXPOSE, MCP_CORS_EXPOSE_HEADERS.encode("latin-1")))
    return kept


class McpCorsMiddleware:
    """Reflect Origin on MCP/discovery paths; never emit Allow-Credentials."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path") or ""
        if not is_mcp_cors_path(path):
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        origin = headers.get("origin")
        if origin is None:
            await self.app(scope, receive, send)
            return
        if scope["method"] == "OPTIONS" and "access-control-request-method" in headers:
            await _send_preflight(origin, send)
            return

        async def send_with_mcp_cors(message: Message) -> None:
            if message["type"] == "http.response.start":
                message = {
                    **message,
                    "headers": apply_mcp_cors_response_headers(
                        list(message.get("headers") or []), origin
                    ),
                }
            await send(message)

        await self.app(scope, receive, send_with_mcp_cors)


async def _send_preflight(origin: str, send: Send) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": 204,
            "headers": [
                (_HEADER_ALLOW_ORIGIN, origin.encode("latin-1")),
                (_HEADER_ALLOW_METHODS, MCP_CORS_ALLOW_METHODS.encode("latin-1")),
                (_HEADER_ALLOW_HEADERS, MCP_CORS_ALLOW_HEADERS.encode("latin-1")),
                (_HEADER_MAX_AGE, MCP_CORS_MAX_AGE.encode("latin-1")),
                (_HEADER_VARY, b"Origin"),
                (b"content-length", b"0"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": b""})
