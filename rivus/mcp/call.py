"""The single in-process boundary for calling an MCP tool function.

MCP tool functions return a **serialized** ADR-031 envelope
(``{ok, schema_version, data|error}``) because their contract is the wire, not
the Python caller. Every in-process caller therefore has to re-parse that JSON
string, and for two years each one invented its own parser: PR #1417 migrated
``rivus/mcp/tools.py`` onto the envelope and left five callers reading the old
flat shape, which took four ship cycles and a production outage to fully patch.

There is exactly one parser now — :func:`parse_tool_envelope` — and exactly one
way to call a tool in-process — :func:`call_tool`. ``tests/rivus/
test_tool_envelope_callers.py`` AST-walks the tree and fails if a new caller
parses a tool's return value itself, so the next drift is a red test in review
rather than an outage.

Deliberately NO ``or {}`` default on ``data``: ``contracts.ok_envelope`` always
writes ``data``, so an envelope without it is a malformed producer, not a
caller's problem to paper over. It raises (CLAUDE.md: fail loudly, never
silently substitute).
"""

from __future__ import annotations

import json
from typing import Any, Callable

__all__ = ["ToolError", "call_tool", "envelope_data", "parse_tool_envelope"]


class ToolError(Exception):
    """An MCP tool returned ``ok: false``.

    Carries the envelope's error shape so callers can map it onto their own
    surface (an ``HTTPException``, a CLI message) without re-parsing anything.
    """

    def __init__(self, code: str, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable

    def __str__(self) -> str:
        return self.message


def parse_tool_envelope(  # typed-product-ignore: MCP wire boundary — free-form envelope payload
    raw: str,
) -> dict[str, Any]:
    """Parse a serialized ADR-031 envelope into its ``data`` object.

    Raises :class:`ToolError` on ``ok: false`` and :class:`ValueError` on any
    envelope that does not match the contract (not a JSON object, missing
    ``ok``, or a success envelope whose ``data`` is missing or not an object).
    """
    return envelope_data(json.loads(raw))


def envelope_data(  # typed-product-ignore: MCP wire boundary — free-form envelope payload
    envelope: object,
) -> dict[str, Any]:
    """Return the ``data`` object of an ALREADY-DECODED ADR-031 envelope.

    Same contract and same errors as :func:`parse_tool_envelope`, for the
    callers that receive the envelope as a Python object rather than as the
    serialized string a tool function returns — notably the DAG, which reads
    tool results back out of an LLM transcript that the SDK stream decoded for
    it (``rivus.agent.adapters.dag_tool_outputs``). Both entry points are this
    one contract: the payload fields a caller wants live inside ``data``, never
    at the envelope's top level.
    """
    if not isinstance(envelope, dict):
        raise ValueError(f"tool envelope is not a JSON object: {type(envelope).__name__}")
    if "ok" not in envelope:
        raise ValueError("tool envelope has no 'ok' field — not an ADR-031 envelope")
    if envelope["ok"] is False:
        error = envelope.get("error")
        if not isinstance(error, dict):
            raise ValueError("tool error envelope has no 'error' object")
        raise ToolError(
            str(error.get("code") or ""),
            str(error.get("message") or ""),
            retryable=bool(error.get("retryable")),
        )
    data = envelope.get("data")
    if not isinstance(data, dict):
        raise ValueError(
            "tool success envelope has no 'data' object "
            f"(got {type(data).__name__}) — contracts.ok_envelope always writes one"
        )
    return data


def call_tool(  # typed-product-ignore: MCP wire boundary — free-form envelope payload
    tool: Callable[..., str],
    /,
    **kwargs: Any,
) -> dict[str, Any]:
    """Call an MCP tool function in-process and return its envelope ``data``.

    Raises :class:`ToolError` when the tool reports ``ok: false``.
    """
    return parse_tool_envelope(tool(**kwargs))
