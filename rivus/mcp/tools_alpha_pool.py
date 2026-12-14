"""Alpha-pool MCP tools (ADR-112 Phase 1, bucket 12).

Owns the two read-only alpha-pool inventory tools:
- ``get_alpha_pool_summary`` — per-worldview pool inventory + status counts.
- ``get_alpha_pool_entry`` — the unprojected IC/coverage record for one alpha.

Both read through the assembled ``/api/alpha-pool`` payload on the internal
Rivus API. Per ADR-112 this module imports only from ``tools_base``/domain
code and never from ``rivus.mcp.tools``.
"""

import json
import urllib.parse
from typing import Any

import httpx

from rivus.config import get_internal_api_url
from rivus.mcp.contracts import ErrorCode, ok_envelope
from rivus.mcp.tools_base import (
    _error_response,
    _log_tool,
    _mcp_http_get,
    _session_auth_headers,
)


@_log_tool
def get_alpha_pool_summary(worldview_id: str, limit: int = 10) -> str:
    """Return the current alpha-pool inventory summary for a worldview.

    Use this before telling the user the Alpha Pool is empty or deciding whether
    alpha-pool-backed ML training has source signals.
    """
    if not isinstance(worldview_id, str) or not worldview_id.strip():
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "worldview_id is required. Use the active worldview from the chat/session "
            "before checking Alpha Pool status.",
        )
    worldview_id = worldview_id.strip()
    if not isinstance(limit, int) or limit < 1 or limit > 100:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "limit must be an integer between 1 and 100"
        )
    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            "Alpha Pool is not available right now. Please try again later.",
        )

    try:
        resp = _mcp_http_get(
            f"{base}/api/alpha-pool",
            params={"worldview_id": worldview_id},
            headers=_session_auth_headers(),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error reading Alpha Pool: {exc}")

    if resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            f"Alpha Pool API returned {resp.status_code}: {resp.text[:500]}",
        )
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Alpha Pool API returned non-JSON response"
        )

    alphas = data.get("alphas", []) if isinstance(data, dict) else []
    if not isinstance(alphas, list):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "Alpha Pool API returned malformed payload"
        )
    summary = data.get("summary") if isinstance(data, dict) else {}
    by_status = summary.get("by_status", {}) if isinstance(summary, dict) else {}
    if not isinstance(by_status, dict):
        by_status = {}
    if not by_status and isinstance(summary, dict):
        by_status = {
            key: summary.get(key, 0)
            for key in ("accepted", "rejected", "evaluating", "fault")
            if summary.get(key, 0)
        }

    rows: list[dict[str, Any]] = []
    for alpha in alphas:
        if not isinstance(alpha, dict):
            continue
        alpha_id = alpha.get("alpha_id") or alpha.get("slug") or alpha.get("name")
        row: dict[str, Any] = {
            "alpha_id": alpha_id,
            "name": alpha.get("name") or alpha_id,
            "family": alpha.get("family") or alpha.get("class") or "unknown",
            "pool_status": alpha.get("pool_status") or "unknown",
            "stage": alpha.get("derived_status") or alpha.get("pool_status") or "unknown",
        }
        # ADR-167: pool_membership is a derived boolean, distinct from
        # pool_status -- an accepted alpha can be excluded from membership by
        # the correlation gate. This dict is hand-built (not a field-copy
        # loop), so a new field is invisible here until added explicitly.
        # Tri-state via presence (quality fix, coordinator-flagged): omitted
        # rather than defaulted to False for a non-candidate (evaluating,
        # rejected, legacy fallback), which would otherwise be indistinguishable
        # from "excluded by correlation".
        if "pool_membership" in alpha:
            row["pool_membership"] = bool(alpha["pool_membership"])
        rows.append(row)
        if len(rows) >= limit:
            break

    return ok_envelope(
        {
            "worldview_id": worldview_id,
            "count": (
                summary.get("total", len(alphas)) if isinstance(summary, dict) else len(alphas)
            ),
            "accepted": (
                summary.get("accepted", by_status.get("accepted", 0))
                if isinstance(summary, dict)
                else by_status.get("accepted", 0)
            ),
            "by_status": by_status,
            "top_alphas": rows,
            "returned": len(rows),
            "source": "/api/alpha-pool",
        }
    )


# Status/IC/coverage keys copied verbatim onto a ``get_alpha_pool_entry``
# response when present on the assembled ``/api/alpha-pool`` entry. Keys
# absent from the record are omitted, never defaulted to null (ADR-015: read
# through the signal-backed payload, do not fabricate fields).
_ALPHA_POOL_ENTRY_METADATA_FIELDS: tuple[str, ...] = (
    "name",
    "pool_status",
    "pool_status_reason",
    "peak_ic",
    "peak_ir",
    "peak_ic_horizon",
    "peak_ic_n_observations",
    "residual_ic",
    "coverage",
    "instrument_coverage",
    "is_span_coverage",
    "field_data_gaps",
    "data_unavailable_reason",
    "field_skip_reason",
    # ADR-167: pool_membership is a derived boolean distinct from
    # pool_status -- an accepted alpha can be excluded from membership by
    # the correlation gate. Omitting this key would make the field invisible
    # to get_alpha_pool_entry with no error (this tuple is an allowlist).
    # pool_membership_conflict_member names which already-selected member
    # triggered an exclusion/undetermined result -- omitting it would leave
    # an operator seeing REJECTED_POOL_CORRELATION with no way to tell
    # against what (quality fix, coordinator-flagged).
    "pool_membership",
    "pool_membership_reason",
    "pool_membership_conflict_member",
)


@_log_tool
def get_alpha_pool_entry(worldview_id: str, alpha_id: str) -> str:
    """Return the full IC metrics + rejection reason for one alpha in a worldview's pool.

    Drill-down companion to :func:`get_alpha_pool_summary`: call this with an
    ``alpha_id`` from that summary to see *why* an alpha was accepted or
    rejected — the numeric IC/IR metrics, coverage, and the verbatim
    ``pool_status_reason`` (an ``AlphaRejectionReason`` value) that the bulk
    summary omits.
    """
    if not isinstance(worldview_id, str) or not worldview_id.strip():
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "worldview_id is required. Use the active worldview from the chat/session "
            "before reading an Alpha Pool entry.",
        )
    if not isinstance(alpha_id, str) or not alpha_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "alpha_id is required")
    worldview_id = worldview_id.strip()
    alpha_id = alpha_id.strip()
    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            "Alpha Pool is not available right now. Please try again later.",
        )

    try:
        resp = _mcp_http_get(
            f"{base}/api/alpha-pool/entry/{urllib.parse.quote(alpha_id, safe='')}",
            params={"worldview_id": worldview_id},
            headers=_session_auth_headers(),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error reading Alpha Pool: {exc}")

    if resp.status_code == 404:
        return _error_response(
            ErrorCode.NOT_FOUND,
            f"alpha_id {alpha_id!r} not found in worldview {worldview_id!r} alpha pool",
        )
    if resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            f"Alpha Pool API returned {resp.status_code}: {resp.text[:500]}",
        )
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Alpha Pool API returned non-JSON response"
        )

    alpha = data.get("alpha") if isinstance(data, dict) else None
    if not isinstance(alpha, dict):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "Alpha Pool API returned malformed payload"
        )

    entry_id = alpha.get("alpha_id") or alpha.get("slug") or alpha.get("name")
    record: dict[str, Any] = {
        key: alpha[key] for key in _ALPHA_POOL_ENTRY_METADATA_FIELDS if key in alpha
    }
    record["alpha_id"] = entry_id
    # ``family``/``stage`` keep the same source precedence as
    # get_alpha_pool_summary, but are omitted (not defaulted to "unknown")
    # when neither source key is present on the record.
    if "family" in alpha:
        record["family"] = alpha["family"]
    elif "class" in alpha:
        record["family"] = alpha["class"]
    if "derived_status" in alpha:
        record["stage"] = alpha["derived_status"]
    record["worldview_id"] = worldview_id
    record["source"] = "/api/alpha-pool/entry"
    return ok_envelope(record)
