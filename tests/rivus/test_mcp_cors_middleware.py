"""MCP path-scoped CORS: credential-free reflect, REST policy unchanged."""

from __future__ import annotations

from fastapi.middleware.cors import CORSMiddleware
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from rivus.mcp.cors import (
    MCP_CORS_ALLOW_HEADERS,
    MCP_CORS_ALLOW_METHODS,
    MCP_CORS_EXPOSE_HEADERS,
    McpCorsMiddleware,
    is_mcp_cors_path,
)

_CURSOR_ORIGIN = "vscode-file://vscode-app"
_APP_ORIGIN = "https://app.rivus.global"
_PREFLIGHT_HEADERS = {
    "Origin": _CURSOR_ORIGIN,
    "Access-Control-Request-Method": "POST",
    "Access-Control-Request-Headers": (
        "content-type,authorization,mcp-protocol-version,mcp-session-id,x-rivus-mcp-target"
    ),
}


async def _health(_request):
    return JSONResponse({"ok": True})


async def _mcp(_request):
    return JSONResponse(
        {"error": "invalid_token", "error_description": "Authentication required"},
        status_code=401,
        headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
    )


async def _well_known(_request):
    return JSONResponse(
        {"resource": "https://mcp.rivus.global/mcp"},
        headers={"Access-Control-Allow-Origin": "*"},
    )


def _stack() -> Starlette:
    """REST CORS inside MCP CORS — the production registration order."""
    app = Starlette(
        routes=[
            Route("/api/health", _health, methods=["GET", "OPTIONS"]),
            Route("/mcp", _mcp, methods=["GET", "POST", "OPTIONS"]),
            Route("/mcp/", _mcp, methods=["GET", "POST", "OPTIONS"]),
            Route(
                "/.well-known/oauth-protected-resource/mcp",
                _well_known,
                methods=["GET"],
            ),
            Route(
                "/.well-known/oauth-authorization-server",
                _well_known,
                methods=["GET"],
            ),
        ]
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[_APP_ORIGIN],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(McpCorsMiddleware)
    return app


def _allow_origin_values(response) -> list[str]:
    return response.headers.get_list("access-control-allow-origin")


def test_is_mcp_cors_path_covers_mount_and_discovery() -> None:
    assert is_mcp_cors_path("/mcp") is True
    assert is_mcp_cors_path("/mcp/") is True
    assert is_mcp_cors_path("/mcp/healthz") is True
    assert is_mcp_cors_path("/.well-known/oauth-authorization-server") is True
    assert is_mcp_cors_path("/.well-known/oauth-authorization-server/mcp") is True
    assert is_mcp_cors_path("/.well-known/oauth-protected-resource/mcp") is True
    assert is_mcp_cors_path("/api/health") is False
    assert is_mcp_cors_path("/mcp-admin") is False


def test_options_mcp_from_cursor_origin_reflects_without_credentials() -> None:
    client = TestClient(_stack())
    response = client.options("/mcp/", headers=_PREFLIGHT_HEADERS)
    assert response.status_code == 204
    assert _allow_origin_values(response) == [_CURSOR_ORIGIN]
    assert "access-control-allow-credentials" not in response.headers
    assert response.headers["access-control-allow-headers"] == MCP_CORS_ALLOW_HEADERS
    assert response.headers["access-control-allow-methods"] == MCP_CORS_ALLOW_METHODS
    assert response.headers["vary"] == "Origin"


def test_options_mcp_from_rest_allowlisted_origin_is_not_dual_decorated() -> None:
    client = TestClient(_stack())
    response = client.options(
        "/mcp/",
        headers={
            "Origin": _APP_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,authorization",
        },
    )
    assert response.status_code == 204
    assert _allow_origin_values(response) == [_APP_ORIGIN]
    assert "access-control-allow-credentials" not in response.headers


def test_options_rest_from_cursor_origin_still_rejected() -> None:
    client = TestClient(_stack())
    response = client.options(
        "/api/health",
        headers={
            "Origin": _CURSOR_ORIGIN,
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.status_code == 400
    assert response.text == "Disallowed CORS origin"
    assert "access-control-allow-origin" not in response.headers


def test_get_mcp_from_cursor_origin_exposes_session_and_www_authenticate() -> None:
    client = TestClient(_stack())
    response = client.get("/mcp/", headers={"Origin": _CURSOR_ORIGIN})
    assert response.status_code == 401
    assert _allow_origin_values(response) == [_CURSOR_ORIGIN]
    assert "access-control-allow-credentials" not in response.headers
    assert response.headers["access-control-expose-headers"] == MCP_CORS_EXPOSE_HEADERS
    assert "WWW-Authenticate" in response.headers


def test_get_well_known_strips_wildcard_plus_credentials() -> None:
    client = TestClient(_stack())
    response = client.get(
        "/.well-known/oauth-protected-resource/mcp",
        headers={"Origin": _CURSOR_ORIGIN},
    )
    assert response.status_code == 200
    assert _allow_origin_values(response) == [_CURSOR_ORIGIN]
    assert "access-control-allow-credentials" not in response.headers
    assert response.json()["resource"] == "https://mcp.rivus.global/mcp"


def test_mcp_request_without_origin_is_untouched() -> None:
    client = TestClient(_stack())
    response = client.get("/mcp/")
    assert response.status_code == 401
    assert "access-control-allow-origin" not in response.headers
    assert "access-control-allow-credentials" not in response.headers
