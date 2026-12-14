"""Shared ADR-031 tool-envelope unwrap helper for raw HTTP route handlers.

ADR-031's envelope ({ok, schema_version, data|error}) is the MCP tool
surface's contract (docs/mcp/mcp-first-redesign.md, "Non-goals": the internal
REST API between services is explicitly out of scope). A route handler that
proxies an MCP tool's return value onto the wire must unwrap here and return a
flat body -- never the raw envelope -- so the two contracts never leak into
each other. Route handlers that call an MCP tool internally without also
exposing its return value directly (e.g. only reading one field to compute
something else) do not need this.

This module is a thin HTTP adapter, not a second parser: the one envelope
parser lives in ``rivus.mcp.call``. Route handlers receive an already-produced
envelope string (often from inside ``run_blocking``), so they call
``parse_tool_envelope`` here rather than ``call_tool``; both go through the
same code path.
"""

from __future__ import annotations

from fastapi import HTTPException

from rivus.mcp.call import ToolError, parse_tool_envelope
from rivus.mcp.contracts import strip_envelope_keys


def unwrap_tool_envelope(raw: str, *, error_status: int) -> dict:
    """Unwrap an ADR-031 ``{ok, schema_version, data|error}`` tool envelope.

    Raises ``HTTPException(error_status)`` on ``ok: false``; returns a flat
    artifact dict (never an envelope payload) on success: the outer
    ``{ok, schema_version, data}`` frame is removed AND ``data``'s
    envelope-owned affordance keys (``ENVELOPE_OWNED_KEYS`` — ``blockers``,
    ``next_actions``) are stripped, so this function's return value can never
    be mistaken for (or fed back into) another envelope.
    """
    try:
        return strip_envelope_keys(parse_tool_envelope(raw))
    except ToolError as exc:
        raise HTTPException(status_code=error_status, detail=exc.message) from exc
