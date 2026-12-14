"""Config and strategy MCP tools (Phase 3b family module).

Owns the read/configure tools for the disabled strategy surface. These tools
never start a subprocess and intentionally return empty/error responses while
Rivus runs as a reduced alpha/ML research shell.

Tools:
- :func:`get_strategies`
- :func:`get_user_strategies`
- :func:`get_strategy_params`
- :func:`configure_strategy`
"""

from rivus.mcp.contracts import ErrorCode, ok_envelope
from rivus.mcp.tools_base import _error_response, _log_tool

_STRATEGIES_DISABLED_NOTE = "Strategy workflows are disabled in this Rivus research shell."

# ---------------------------------------------------------------------------
# Tool: get_strategies
# ---------------------------------------------------------------------------


@_log_tool
def get_strategies() -> str:
    """Return an empty strategy surface while strategy workflows are disabled."""
    return ok_envelope({"strategies": [], "count": 0, "note": _STRATEGIES_DISABLED_NOTE})


# ---------------------------------------------------------------------------
# Tool: get_user_strategies
# ---------------------------------------------------------------------------


@_log_tool
def get_user_strategies() -> str:
    """Return an empty deployed-strategy surface while strategies are disabled."""
    return ok_envelope({"strategies": [], "count": 0, "note": _STRATEGIES_DISABLED_NOTE})


# ---------------------------------------------------------------------------
# Tool: get_strategy_params
# ---------------------------------------------------------------------------


@_log_tool
def get_strategy_params(strategy_id: str) -> str:
    """Reject strategy parameter lookup while strategies are disabled."""
    return _error_response(ErrorCode.INVALID_REQUEST, _STRATEGIES_DISABLED_NOTE)


# ---------------------------------------------------------------------------
# Tool: configure_strategy
# ---------------------------------------------------------------------------


@_log_tool
def configure_strategy(strategy_id: str, params: str) -> str:
    """Reject strategy config generation while strategies are disabled."""
    return _error_response(ErrorCode.INVALID_REQUEST, _STRATEGIES_DISABLED_NOTE)
