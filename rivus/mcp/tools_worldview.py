"""Worldview CRUD MCP tools (ADR-112 Phase 1, bucket 15).

Owns the single action-dispatch ``worldview`` tool and its per-action HTTP
helpers (``_worldview_list``/``_create``/``_get``/``_activate``/``_update``/
``_delete``) plus the ``_WORLDVIEW_EDITABLE_FIELDS`` constant that
``_worldview_update`` filters against.

Per ADR-112 this module imports only from ``tools_base``/domain code and never
from ``rivus.mcp.tools``.
"""

import json
import urllib.parse
from typing import Any

import httpx

from rivus.catalog.api import validate_worldview_instruments
from rivus.config import get_internal_api_url
from rivus.mcp.contracts import ErrorCode, ok_envelope
from rivus.mcp.tools_base import (
    _error_response,
    _internal_api_auth_headers,
    _log_tool,
    _mcp_http_delete,
    _mcp_http_get,
    _mcp_http_post,
    _mcp_http_put,
)

# ---------------------------------------------------------------------------
# Tool: worldview (single action-dispatch CRUD tool)
# ---------------------------------------------------------------------------

# Editable fields accepted by ``_worldview_update`` (mirrors WorldviewModel).
_WORLDVIEW_EDITABLE_FIELDS = (
    "name",
    "universe",
    "horizon",
    "bar_frequency",
    "instrument_data",
    "bar_frequencies_by_instrument",
    "benchmark",
    "fee_taker_bps",
    "fee_maker_bps",
    "fee_model_kind",
    "fee_taker_rate",
    "fee_maker_rate",
    "fee_maker_rebate_rate",
    "price_domain_kind",
    "prediction_universes",
    "reference_instruments",
    "is_period",
    "oos_period",
    "training_start",
    "training_end",
    "ml_label_type",
    "ml_families",
    "ml_lookback_bars",
    "ml_frequency",
    "alpha_criteria",
    "ml_criteria",
    "data_fields",
    "data_fields_reviewed",
)


def _worldview_list(base: str) -> str:
    """GET ``{base}/api/worldviews`` and return the worldview summaries."""
    try:
        resp = _mcp_http_get(
            f"{base}/api/worldviews",
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error listing worldviews: {exc}")

    if resp.status_code >= 400:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"API returned {resp.status_code}: {resp.text[:500]}")

    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(ErrorCode.API_UNAVAILABLE, "Worldviews endpoint returned non-JSON response")

    worldviews = data.get("worldviews", []) if isinstance(data, dict) else data
    if not isinstance(worldviews, list):
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            f"Unexpected response shape from worldviews endpoint: {type(worldviews).__name__}"
        )
    return ok_envelope({"worldviews": worldviews})


def _worldview_create(
    base: str,
    name: str,
    universe: list[str],
    horizon: str,
    benchmark: str,
    bar_frequency: str | None,
    instrument_data: dict[str, dict[str, str]] | None,
    bar_frequencies_by_instrument: dict[str, str] | None,
    fee_taker_bps: int,
    fee_maker_bps: int,
    is_start: str,
    is_end: str,
    oos_start: str,
    oos_end: str,
    training_start: str,
    training_end: str,
    prediction_universes: list[dict[str, Any]],
    reference_instruments: list[Any],
    activate: bool,
) -> str:
    """POST ``{base}/api/worldviews`` to create a worldview, optionally activating it.

    IS/OOS date pairs are only included in the request body when both ends of
    a window are supplied (non-empty), matching the storage layer's
    "empty/None = no window set" convention.
    """
    body: dict[str, Any] = {
        "name": name,
        "universe": list(universe),
        "horizon": horizon,
        "benchmark": benchmark,
        "fee_taker_bps": fee_taker_bps,
        "fee_maker_bps": fee_maker_bps,
        "prediction_universes": list(prediction_universes),
        "reference_instruments": list(reference_instruments),
    }
    if bar_frequency is not None:
        body["bar_frequency"] = bar_frequency
    if instrument_data is not None:
        body["instrument_data"] = instrument_data
    if bar_frequencies_by_instrument is not None:
        body["bar_frequencies_by_instrument"] = bar_frequencies_by_instrument
    if is_start and is_end:
        body["is_period"] = [is_start, is_end]
    if oos_start and oos_end:
        body["oos_period"] = [oos_start, oos_end]
    if training_start and training_end:
        body["training_start"] = training_start
        body["training_end"] = training_end

    catalog_errors = validate_worldview_instruments(body)
    if catalog_errors:
        return _error_response(
            ErrorCode.INVALID_SPEC,
            "Worldview data selection is not available in the instrument catalog: "
            + "; ".join(catalog_errors),
        )

    headers = _internal_api_auth_headers(base)
    try:
        resp = _mcp_http_post(
            f"{base}/api/worldviews",
            json=body,
            headers=headers,
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error creating worldview: {exc}")

    if resp.status_code >= 400:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"API returned {resp.status_code}: {resp.text[:500]}")

    try:
        created = resp.json()
    except json.JSONDecodeError:
        return _error_response(ErrorCode.API_UNAVAILABLE, "Worldview create endpoint returned non-JSON response")

    if not activate:
        return ok_envelope({"worldview": created, "activated": False})

    wv_id = created.get("id") if isinstance(created, dict) else None
    if not wv_id:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "Worldview created but the response had no id, so it could not be activated.",
        )

    quoted_id = urllib.parse.quote(wv_id, safe="")
    try:
        activate_resp = _mcp_http_post(
            f"{base}/api/worldviews/{quoted_id}/activate",
            headers=headers,
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"Worldview {wv_id} created but activation failed: {exc}")

    if activate_resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            f"Worldview {wv_id} created but activation returned "
            f"{activate_resp.status_code}: {activate_resp.text[:500]}",
        )

    try:
        activated_data = activate_resp.json()
    except (json.JSONDecodeError, ValueError):
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            f"Worldview {wv_id!r} was activated (HTTP {activate_resp.status_code}) "
            "but the server returned a non-JSON response body",
        )
    return ok_envelope({"worldview": activated_data, "activated": True})


def _worldview_get(base: str, wv_id: str) -> str:
    """GET ``{base}/api/worldviews/{wv_id}`` for a single worldview."""
    if not wv_id:
        return _error_response(ErrorCode.INVALID_REQUEST, "params must include a non-empty 'id' for the get action")
    quoted_id = urllib.parse.quote(wv_id, safe="")
    try:
        resp = _mcp_http_get(
            f"{base}/api/worldviews/{quoted_id}",
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error getting worldview: {exc}")

    if resp.status_code >= 400:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"API returned {resp.status_code}: {resp.text[:500]}")

    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(ErrorCode.API_UNAVAILABLE, "Worldview get endpoint returned non-JSON response")

    return ok_envelope({"worldview": data})


def _worldview_activate(base: str, wv_id: str) -> str:
    """POST ``{base}/api/worldviews/{wv_id}/activate`` to make a worldview active."""
    if not wv_id:
        return _error_response(ErrorCode.INVALID_REQUEST, "params must include a non-empty 'id' for the activate action")
    quoted_id = urllib.parse.quote(wv_id, safe="")
    try:
        resp = _mcp_http_post(
            f"{base}/api/worldviews/{quoted_id}/activate",
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error activating worldview: {exc}")

    if resp.status_code >= 400:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"API returned {resp.status_code}: {resp.text[:500]}")

    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(ErrorCode.API_UNAVAILABLE, "Worldview activate endpoint returned non-JSON response")

    return ok_envelope({"worldview": data, "activated": True})


def _worldview_update(base: str, wv_id: str, payload: dict[str, Any]) -> str:
    """PUT ``{base}/api/worldviews/{wv_id}`` with a merged full-object body.

    ``WorldviewModel`` requires several fields (name, universe, fee_taker_bps,
    fee_maker_bps) on every PUT.  To support partial updates the helper fetches
    the current worldview first, merges the caller's changes in, then sends the
    full merged object — so callers only need to supply the fields they want to
    change.

    NOTE: This helper is not atomic. Between the GET and PUT, a concurrent
    writer could overwrite fields. Prefer single-writer access to worldview
    configuration. A server-side PATCH endpoint would eliminate this race.
    """
    if not wv_id:
        return _error_response(ErrorCode.INVALID_REQUEST, "params must include a non-empty 'id' for the update action")
    quoted_id = urllib.parse.quote(wv_id, safe="")

    if "universe" in payload and not payload["universe"]:
        return _error_response(ErrorCode.INVALID_REQUEST, "'universe' cannot be set to an empty list")

    updates = {k: v for k, v in payload.items() if k in _WORLDVIEW_EDITABLE_FIELDS}
    if not updates:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "params must include at least one editable field to update. "
            f"Valid fields: {', '.join(_WORLDVIEW_EDITABLE_FIELDS)}",
        )

    # Fetch current state so we can send a full WorldviewModel body (PUT
    # requires all required fields; partial bodies produce 422).
    headers = _internal_api_auth_headers(base)
    try:
        get_resp = _mcp_http_get(
            f"{base}/api/worldviews/{quoted_id}",
            headers=headers,
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error fetching worldview before update: {exc}")
    if get_resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            f"Could not fetch worldview '{wv_id}' before update: "
            f"API returned {get_resp.status_code}: {get_resp.text[:200]}",
        )
    try:
        current = get_resp.json()
    except json.JSONDecodeError:
        return _error_response(ErrorCode.API_UNAVAILABLE, "Worldview get endpoint returned non-JSON response before update")
    if not isinstance(current, dict):
        return _error_response(ErrorCode.INVALID_REQUEST, "Worldview get endpoint returned unexpected shape before update")

    # Merge: seed editable fields that actually exist on the current record,
    # then apply caller overrides. Older worldview records may lack newer
    # optional fields; do not materialize those as explicit nulls.
    merged: dict[str, Any] = {k: current[k] for k in _WORLDVIEW_EDITABLE_FIELDS if k in current}
    merged.update(updates)

    catalog_errors = validate_worldview_instruments(merged)
    if catalog_errors:
        return _error_response(
            ErrorCode.INVALID_SPEC,
            "Worldview data selection is not available in the instrument catalog: "
            + "; ".join(catalog_errors),
        )

    try:
        resp = _mcp_http_put(
            f"{base}/api/worldviews/{quoted_id}",
            json=merged,
            headers=headers,
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error updating worldview: {exc}")

    if resp.status_code >= 400:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"API returned {resp.status_code}: {resp.text[:500]}")

    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(ErrorCode.API_UNAVAILABLE, "Worldview update endpoint returned non-JSON response")

    return ok_envelope({"worldview": data})


def _worldview_delete(base: str, wv_id: str) -> str:
    """DELETE ``{base}/api/worldviews/{wv_id}``."""
    if not wv_id:
        return _error_response(ErrorCode.INVALID_REQUEST, "params must include a non-empty 'id' for the delete action")
    quoted_id = urllib.parse.quote(wv_id, safe="")
    try:
        resp = _mcp_http_delete(
            f"{base}/api/worldviews/{quoted_id}",
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error deleting worldview: {exc}")

    if resp.status_code >= 400:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"API returned {resp.status_code}: {resp.text[:500]}")

    return ok_envelope({"deleted": wv_id})


@_log_tool
def worldview(action: str, params: str = "{}") -> str:
    """Manage worldviews via action dispatch.

    action — one of: list, create, get, activate, update, delete
    params — JSON string with action-specific fields (see below)

    Instruments (``universe`` and ``reference_instruments``) must be canonical
    symbols. Call ``instrument_catalog(asset_class=...)`` FIRST and choose values
    from its ``instrument_id`` results (e.g. "BTC", "SPY") — do not hand-type
    source-prefixed ids. The server rejects any symbol not in the catalog.

    Action schemas:
      list:     {} (no params needed)
      create:   {"name": "my-wv", "universe": ["BTC"],
                 "horizon": "1d", "benchmark": "equal-weight",
                 "bar_frequency": "1h",
                 "fee_taker_bps": 3, "fee_maker_bps": 0,
                 "is_start": "2025-01-01", "is_end": "2025-12-31",
                 "oos_start": "2026-01-01", "oos_end": "2026-04-16",
                 "training_start": "2025-01-01", "training_end": "2025-12-31",
                 "prediction_universes": [],
                 "reference_instruments": [{"instrument_id": "BTC",
                                            "frequencies": ["15m"]}],
                 "activate": false}
      get:      {"id": "my-wv"}
      activate: {"id": "my-wv"}
      update:   {"id": "my-wv", "horizon": "4h", ...editable fields...}
      delete:   {"id": "my-wv"}
    """
    base = get_internal_api_url()
    if not base:
        return _error_response(ErrorCode.API_UNAVAILABLE, "Rivus server is not available. Please try again later.")
    try:
        p = json.loads(params) if params and params.strip() else {}
    except json.JSONDecodeError:
        return _error_response(ErrorCode.INVALID_REQUEST, "params must be a valid JSON object string")
    if not isinstance(p, dict):
        return _error_response(ErrorCode.INVALID_REQUEST, "params must be a JSON object, not a primitive or array")

    if action == "list":
        return _worldview_list(base)
    elif action == "create":
        # Validate required fields before delegating; server Pydantic model would
        # catch these too, but early rejection gives a clearer error message.
        name = p.get("name", "")
        if not name or not isinstance(name, str):
            return _error_response(
                ErrorCode.INVALID_REQUEST,
                "'name' is required and must be a non-empty string for the create action",
            )
        universe = p.get("universe", [])
        if not isinstance(universe, list):
            return _error_response(
                ErrorCode.INVALID_REQUEST,
                "'universe' must be a list of canonical instrument symbols "
                '(e.g. ["BTC"]) from instrument_catalog, not a string',
            )
        prediction_universes = p.get("prediction_universes", [])
        if not isinstance(prediction_universes, list):
            return _error_response(ErrorCode.INVALID_REQUEST, "'prediction_universes' must be a list of filter objects")
        if not universe and not prediction_universes:
            return _error_response(
                ErrorCode.INVALID_REQUEST,
                "'universe' must be a non-empty list of instrument IDs unless "
                "'prediction_universes' declares a rolling contract universe",
            )
        reference_instruments = p.get("reference_instruments", [])
        if not isinstance(reference_instruments, list):
            return _error_response(ErrorCode.INVALID_REQUEST, "'reference_instruments' must be a list")
        instrument_data = p.get("instrument_data")
        if instrument_data is not None and not isinstance(instrument_data, dict):
            return _error_response(ErrorCode.INVALID_REQUEST, "'instrument_data' must be an object keyed by instrument_id")
        bar_frequencies_by_instrument = p.get("bar_frequencies_by_instrument")
        if bar_frequencies_by_instrument is not None and not isinstance(
            bar_frequencies_by_instrument, dict
        ):
            return _error_response(ErrorCode.INVALID_REQUEST, "'bar_frequencies_by_instrument' must be an object")
        return _worldview_create(
            base,
            name=name,
            universe=universe,
            horizon=p.get("horizon", "1d"),
            benchmark=p.get("benchmark", "equal-weight"),
            bar_frequency=p.get("bar_frequency"),
            instrument_data=instrument_data,
            bar_frequencies_by_instrument=bar_frequencies_by_instrument,
            # Pass fee values as-is; the server's WorldviewModel validates the type.
            fee_taker_bps=p.get("fee_taker_bps", 3),
            fee_maker_bps=p.get("fee_maker_bps", 0),
            is_start=p.get("is_start", ""),
            is_end=p.get("is_end", ""),
            oos_start=p.get("oos_start", ""),
            oos_end=p.get("oos_end", ""),
            training_start=p.get("training_start", ""),
            training_end=p.get("training_end", ""),
            prediction_universes=prediction_universes,
            reference_instruments=reference_instruments,
            activate=bool(p.get("activate", False)),
        )
    elif action == "get":
        return _worldview_get(base, wv_id=p.get("id", ""))
    elif action == "activate":
        return _worldview_activate(base, wv_id=p.get("id", ""))
    elif action == "update":
        # Use .get() consistently (not .pop()) to avoid mutating p.
        # _worldview_update filters by _WORLDVIEW_EDITABLE_FIELDS anyway so
        # id is always excluded from the PUT body.
        wv_id = p.get("id", "")
        payload = {k: v for k, v in p.items() if k != "id"}
        return _worldview_update(base, wv_id=wv_id, payload=payload)
    elif action == "delete":
        return _worldview_delete(base, wv_id=p.get("id", ""))
    else:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            f"Unknown action '{action}'. Valid actions: list, create, get, activate, update, delete",
        )
