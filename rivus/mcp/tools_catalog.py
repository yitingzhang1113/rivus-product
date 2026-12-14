"""Instrument-catalog and field/signal-coverage MCP tools (ADR-112 Phase 1, bucket 14).

Owns the read-only discovery surface an agent uses before declaring a
worldview's universe or ``data_fields``:
``instrument_catalog``, ``get_instrument_availability``, ``field_catalog``,
``get_field_availability``, ``check_field_coverage``, ``get_field_presence``,
``check_signal_coverage``.

Plus one data-plane write verb that belongs to the same surface:
``start_vendor_tick_ingest`` queues the ``vendor_tick_ingest`` Batch job that
fills the raw tick/depth archive an agent has just discovered a gap in.

``get_instrument_availability`` is registered as an MCP tool
(``rivus.mcp.contracts``) but is reached through the
``/api/instrument-availability`` HTTP endpoint in ``rivus.server`` rather than
a ``rivus.mcp.server`` import.

Per ADR-112 this module imports only from ``tools_base``/domain code and never
from ``rivus.mcp.tools``.
"""

import json
from typing import Any, Dict

import httpx

from rivus.config import get_internal_api_url
from rivus.mcp.contracts import ErrorCode, ok_envelope
from rivus.mcp.tools_base import (
    _error_response,
    _internal_api_auth_headers,
    _log_tool,
    _mcp_http_get,
    _mcp_http_post,
)

# ---------------------------------------------------------------------------
# Tool: instrument_catalog
# ---------------------------------------------------------------------------


@_log_tool
def instrument_catalog(
    asset_class: str = "",
) -> str:
    """List canonical instruments available for worldview editing.

    Instruments are identified by their canonical symbol only. Use this before
    creating or updating a worldview so ``universe`` and
    ``reference_instruments`` are chosen from known instruments. Pass
    ``asset_class`` (e.g. ``us_equity``, ``crypto_perp``) to filter.

    Membership here is necessary but not sufficient: a symbol still fails
    worldview validation if it has no data covering the worldview's
    ``bar_frequency`` and IS/OOS date window. When a symbol is rejected, call
    ``get_instrument_availability(instrument_id)`` to see its actual frequency
    and date coverage.
    """
    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Rivus server is not available. Please try again later."
        )
    params: dict[str, Any] = {}
    if asset_class:
        params["asset_class"] = asset_class
    try:
        resp = _mcp_http_get(
            f"{base}/api/instrument-catalog",
            params=params,
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error listing instrument catalog: {exc}")
    if resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"API returned {resp.status_code}: {resp.text[:500]}"
        )
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Instrument catalog endpoint returned non-JSON response"
        )
    instruments = data.get("instruments") if isinstance(data, dict) else None
    if not isinstance(instruments, list):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "Instrument catalog endpoint returned malformed payload"
        )
    return ok_envelope({"instruments": instruments, "count": len(instruments)})


@_log_tool
def get_instrument_availability(instrument_id: str) -> str:
    """Return a canonical instrument joined with its data availability.

    Internal/debug tool: exposes the per-client availability windows behind an
    instrument so operators can inspect why a frequency/date range does or does
    not resolve. Not intended for worldview construction.
    """
    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Rivus server is not available. Please try again later."
        )
    try:
        resp = _mcp_http_get(
            f"{base}/api/instrument-availability",
            params={"instrument_id": instrument_id},
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error fetching instrument availability: {exc}")
    if resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"API returned {resp.status_code}: {resp.text[:500]}"
        )
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Instrument availability endpoint returned non-JSON response"
        )
    return ok_envelope(data)


# ---------------------------------------------------------------------------
# Tool: field_catalog
# ---------------------------------------------------------------------------


@_log_tool
def field_catalog() -> str:
    """List every external (non-bar) field name available for a worldview.

    Use this before declaring a worldview's ``data_fields`` or a strategy's
    ``required_fields`` so both are chosen from real field names (e.g. ``roe``,
    ``funding_rate``, ``xbrl_roe``) rather than guessed. Built-in bar fields
    (``close``/``volume``/…) are not listed — they are always available and are
    not part of the declarable field surface.

    Membership here is necessary but not sufficient: a field still needs
    coverage for the specific instruments a worldview trades. Call
    ``get_field_availability(instrument_id)`` to check per-instrument coverage
    before adding a field.
    """
    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Rivus server is not available. Please try again later."
        )
    try:
        resp = _mcp_http_get(
            f"{base}/api/field-catalog",
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error listing field catalog: {exc}")
    if resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"API returned {resp.status_code}: {resp.text[:500]}"
        )
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Field catalog endpoint returned non-JSON response"
        )
    fields = data.get("fields") if isinstance(data, dict) else None
    if not isinstance(fields, list):
        return _error_response(
            ErrorCode.INVALID_REQUEST, "Field catalog endpoint returned malformed payload"
        )
    return ok_envelope({"fields": fields, "count": len(fields)})


@_log_tool
def get_field_availability(instrument_id: str) -> str:
    """Return per-field data availability for one instrument.

    Shows which client serves which field for the instrument and each field's
    date range. Use this to check whether a field a worldview wants to declare
    actually has coverage for a given instrument before adding it to
    ``data_fields`` / ``required_fields``. An instrument with no external-field
    coverage returns an empty ``fields`` list.
    """
    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Rivus server is not available. Please try again later."
        )
    try:
        resp = _mcp_http_get(
            f"{base}/api/field-availability",
            params={"instrument_id": instrument_id},
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error fetching field availability: {exc}")
    if resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"API returned {resp.status_code}: {resp.text[:500]}"
        )
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Field availability endpoint returned non-JSON response"
        )
    return ok_envelope(data)


@_log_tool
def check_field_coverage(instrument_ids: list[str], field_names: list[str] | None = None) -> str:
    """Bulk-check field coverage across an instrument set in one call.

    Use this instead of calling get_field_availability once per instrument
    when validating a worldview's data_fields / a strategy's required_fields
    against its whole universe — one call, one server-side pass. Empty/omitted
    field_names checks every field from field_catalog(). Run this BEFORE
    proposing an ingestion or research job for any instrument/field pair you
    haven't already verified — it tells you the disposition, not just whether
    a row exists.

    Returns, per field, the covering availability rows plus a tri-state split
    of the requested instruments: covered (has a real serving row, absent from
    both lists below), missing_instruments (no row at all — never attempted,
    so a job for it is untested territory), and unavailable_instruments (a row
    exists but the vendor has durably confirmed it cannot serve this
    instrument — do not propose an ingestion/research job for it; that
    disposition will not change on retry). A top-level fully_covered_fields
    convenience list names only fields with zero missing AND zero unavailable
    instruments.

    instrument_count x field_count is capped server-side (currently 3000
    cells) to keep the response well under the CLI backend's stream-json line
    limit; a request over the cap gets a 422 surfaced as this tool's error
    string — pass an explicit, narrower field_names list (a worldview's own
    declared data_fields, not the whole catalog) or split instrument_ids into
    smaller batches.
    """
    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Rivus server is not available. Please try again later."
        )
    body: Dict[str, Any] = {"instrument_ids": instrument_ids}
    if field_names:
        body["field_names"] = field_names
    try:
        resp = _mcp_http_post(
            f"{base}/api/field-coverage",
            json=body,
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error checking field coverage: {exc}")
    if resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"API returned {resp.status_code}: {resp.text[:500]}"
        )
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Field coverage endpoint returned non-JSON response"
        )
    if not isinstance(data, dict) or "fields" not in data:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "Field coverage endpoint returned malformed payload"
        )
    return ok_envelope(data)


@_log_tool
def get_field_presence(field_name: str, instrument_id: str, start_date: str, end_date: str) -> str:
    """Return date-level presence ranges for one field on one instrument.

    Reads real observation data over the required [start_date, end_date]
    window (no unbounded mode). Use to drill into a gap check_field_coverage
    flagged, or to confirm a field is safe to declare on a worldview with a
    specific IS/OOS window. present_ranges are merged consecutive-day ranges;
    gaps are the space between adjacent ranges.
    """
    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Rivus server is not available. Please try again later."
        )
    try:
        resp = _mcp_http_get(
            f"{base}/api/field-presence",
            params={
                "field_name": field_name,
                "instrument_id": instrument_id,
                "start_date": start_date,
                "end_date": end_date,
            },
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error fetching field presence: {exc}")
    if resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"API returned {resp.status_code}: {resp.text[:500]}"
        )
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Field presence endpoint returned non-JSON response"
        )
    return ok_envelope(data)


@_log_tool
def get_field_observations(
    instrument_id: str,
    field_names: list[str],
    start_date: str,
    end_date: str,
    asof: str | None = None,
) -> str:
    """Return real stored observation series (not a collapsed/latest value) for
    one or more fields on one instrument (e.g. insider trading, short
    interest, institutional ownership, filing sentiment).

    Bounded: pass at most a handful of field_names per call (over-cap
    requests are rejected with 422) and expect at most a few hundred
    observations per field (older rows are dropped and ``truncated: true`` is
    set when a field's history is capped). Call ``field_catalog()`` first if
    unsure which field names are known — an unknown/non-external field name
    is rejected with 422 listing the known names.

    A field with no ingested data yet returns ``status: "no_data"`` for that
    field, HTTP 200 — this is NOT an error, and must never be treated as one
    or filled in with an estimate. ``asof`` bounds what was knowable (defaults
    to end-of-day UTC of end_date) and is independent of end_date — it never
    collapses a range request into a single-point lookup.
    """
    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Rivus server is not available. Please try again later."
        )
    body: Dict[str, Any] = {
        "instrument_id": instrument_id,
        "field_names": field_names,
        "start_date": start_date,
        "end_date": end_date,
    }
    if asof:
        body["asof"] = asof
    try:
        resp = _mcp_http_post(
            f"{base}/api/field-observations",
            json=body,
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"HTTP error fetching field observations: {exc}"
        )
    if resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"API returned {resp.status_code}: {resp.text[:500]}"
        )
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Field observations endpoint returned non-JSON response"
        )
    return ok_envelope(data)


@_log_tool
def check_signal_coverage(
    worldview_id: str,
    alpha_signal_ids: list[str] | None = None,
    window_start: str | None = None,
    window_end: str | None = None,
) -> str:
    """Check whether alpha_signal_ids' persisted signal parquet covers a window.

    Diagnostic-only: reports per-alpha coverage_start/coverage_end/
    covers_window/overlaps_window against the worldview's resolved research
    window (or an explicit window_start/window_end override), computed by the
    SAME traversal the ML-training launch preflight uses — a "covers" result
    here can never disagree with what launch would find. Call this before
    selecting alpha_signal_ids for start_ml_training so a coverage gap
    surfaces now, not minutes later as a generic InsufficientDataError deep
    inside MLTrainer.train().

    NEVER use this to shrink or derive a worldview's declared research
    window — the window is the training contract
    (see rivus.research_period.resolve_research_period); this tool only
    reports whether the CURRENTLY declared window is covered by persisted
    data, it does not suggest a different window.

    is_span_coverage on get_alpha_pool_entry is evaluation-time-relative
    (computed against the window the alpha was last evaluated against); this
    tool is current-window-relative (computed against the worldview's window
    right now) — use this one when deciding what to launch.
    """
    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Rivus server is not available. Please try again later."
        )
    body: Dict[str, Any] = {"worldview_id": worldview_id}
    if alpha_signal_ids:
        body["alpha_signal_ids"] = alpha_signal_ids
    if window_start:
        body["window_start"] = window_start
    if window_end:
        body["window_end"] = window_end
    try:
        resp = _mcp_http_post(
            f"{base}/api/signal-coverage",
            json=body,
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error checking signal coverage: {exc}")
    if resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"API returned {resp.status_code}: {resp.text[:500]}"
        )
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Signal coverage endpoint returned non-JSON response"
        )
    if not isinstance(data, dict) or "entries" not in data:
        return _error_response(
            ErrorCode.INVALID_REQUEST, "Signal coverage endpoint returned malformed payload"
        )
    return ok_envelope(data)


# ---------------------------------------------------------------------------
# Tool: start_vendor_tick_ingest
# ---------------------------------------------------------------------------


@_log_tool
def start_vendor_tick_ingest(params_json: str) -> str:
    """Queue a vendor tick/depth archive pull (one symbol x one UTC-day window).

    ``params_json`` must be an object with ``vendor`` (``databento``),
    ``data_kind`` (``trades`` or ``depth``), ``symbol``, ``start`` and ``end``
    (``YYYY-MM-DD``, inclusive). Optional ``dataset`` (defaults to
    ``DBEQ.BASIC``). The job runs on the ingest-tier Batch queue and writes into
    the S3 tick archive; vendor credentials are resolved inside the job, never
    passed here.

    Returns the ``job_id`` — read its status through the jobs API.
    """
    base = get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Rivus server is not available. Please try again later."
        )
    try:
        body = json.loads(params_json)
    except (json.JSONDecodeError, TypeError):
        return _error_response(ErrorCode.INVALID_REQUEST, "params_json must be a JSON object")
    if not isinstance(body, dict):
        return _error_response(ErrorCode.INVALID_REQUEST, "params_json must be a JSON object")

    try:
        resp = _mcp_http_post(
            f"{base}/api/data/vendor-tick-ingest",
            json=body,
            headers=_internal_api_auth_headers(base),
            timeout=60.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, f"HTTP error calling vendor tick ingest API: {exc}"
        )
    if resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            f"Vendor tick ingest API returned {resp.status_code}: {resp.text[:500]}",
        )
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Vendor tick ingest API returned non-JSON response"
        )
    job_id = data.get("job_id") if isinstance(data, dict) else None
    if not job_id:
        return _error_response(
            ErrorCode.API_UNAVAILABLE, "Vendor tick ingest API response missing job_id"
        )
    return ok_envelope({"job_id": job_id})
