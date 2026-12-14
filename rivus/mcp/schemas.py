"""Typed request models for the hosted MCP boundary (Spec 011).

The hosted wrappers in ``rivus.mcp.server`` historically exposed string-encoded
JSON blobs (``params``, ``params_json``, ``config_overrides``), so FastMCP
advertised ``{"type": "string"}`` in ``tools/list``. These pydantic models give
those tools a real JSON-Schema object while keeping the wire contract
backward compatible: every model accepts both the object form and its
JSON-string form through ``JsonCoercible``/``BacktestConfigOverrides``, and
the wrapper serializes the validated model back to the JSON string the
underlying tools expect.

Models use ``extra="allow"`` so unknown fields pass through unchanged — the
underlying tool/API remains the authority for new fields; this boundary only
adds structure and early, loud validation for what it knows. ``BacktestConfigOverrides``
is deliberately a loose ``RootModel[dict[str, Any]]``: per-key validation
stays with ``validate_config_overrides_dict`` +
``rivus.mcp.backtest_override_shapes`` rather than being reimplemented here.
"""

from __future__ import annotations

import json
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field, RootModel, model_validator


class JsonCoercible(BaseModel):
    """Accept either an object or its JSON-string form at the boundary.

    A JSON string is parsed with ``json.loads``; a non-object payload (or
    unparseable string) raises ``ValueError`` with a param-specific message
    instead of being silently substituted.
    """

    model_config = ConfigDict(extra="allow")

    _coerce_error: ClassVar[str] = "params must be a valid JSON object string"

    @model_validator(mode="before")
    @classmethod
    def _coerce_json_string(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(cls._coerce_error) from exc
        if not isinstance(parsed, dict):
            raise ValueError(cls._coerce_error)
        return parsed


class WorldviewParams(JsonCoercible):
    """Typed ``worldview(action=..., params=...)`` payload (action-agnostic).

    Known fields are typed; unknown fields are preserved via ``extra="allow"``
    so the action-specific validation in ``rivus.mcp.tools_worldview`` stays
    authoritative.
    """

    id: str | None = Field(default=None, description="Worldview id (get/activate/update/delete).")
    name: str | None = Field(default=None, description="Worldview name (create).")
    universe: list[str] | None = Field(
        default=None, description="Canonical instrument symbols from instrument_catalog."
    )
    reference_instruments: list[Any] | None = Field(
        default=None, description="Canonical reference instruments (id strings or objects)."
    )
    data_fields: list[str] | None = None
    required_fields: list[str] | None = None
    bar_frequency: str | None = None
    horizon: str | None = None
    benchmark: str | None = None
    fee_taker_bps: int | None = None
    fee_maker_bps: int | None = None
    is_start: str | None = None
    is_end: str | None = None
    oos_start: str | None = None
    oos_end: str | None = None
    training_start: str | None = None
    training_end: str | None = None
    prediction_universes: list[Any] | None = Field(
        default=None, description="Rolling contract-universe filter objects."
    )
    instrument_data: dict[str, Any] | None = None
    activate: bool | None = None


class MlTrainingParams(JsonCoercible):
    """Typed ``start_ml_training(params_json=...)`` payload.

    Mirrors the launch contract in ``rivus.mcp.tools_ml``: required
    ``lookback_bars`` / ``worldview_id`` / ``model_backend``, optional
    ``label_type`` / ``universe`` / ``feature_source`` / ``alpha_signal_ids`` /
    ``name``, and the three date fields stay rejected (the window is derived
    from the worldview).
    """

    _coerce_error: ClassVar[str] = "params_json must be a JSON object"

    lookback_bars: int
    worldview_id: str
    model_backend: str
    label_type: str | None = None
    universe: list[str] | None = None
    feature_source: str | None = None
    alpha_signal_ids: list[str] | None = None
    name: str | None = None

    @model_validator(mode="after")
    def _reject_date_fields(self) -> "MlTrainingParams":
        extras = getattr(self, "__pydantic_extra__", None) or {}
        forbidden = sorted({"start_date", "end_date", "splits"} & set(extras))
        if forbidden:
            raise ValueError(
                "ML training dates are derived from the worldview; remove unsupported "
                f"field(s): {', '.join(forbidden)}"
            )
        return self

    @model_validator(mode="after")
    def _require_nonempty_worldview_id(self) -> "MlTrainingParams":
        if not self.worldview_id.strip():
            raise ValueError(
                "worldview_id is required. Use the active worldview from the chat/session "
                "instead of resolving a default behind the user's back."
            )
        return self


class BacktestConfigOverrides(RootModel[dict[str, Any]]):
    """Typed ``run_backtest(config_overrides=...)`` payload.

    Deliberately loose: it only guarantees an object and (optionally) coerces
    the historical JSON-string form. Per-key validation remains in the existing
    ``validate_config_overrides_dict`` / ``backtest_override_shapes`` pipeline,
    so this model cannot silently diverge from the accepted key set.
    """

    @model_validator(mode="before")
    @classmethod
    def _coerce_json_string(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError("config_overrides must be a JSON object string") from exc
        if not isinstance(parsed, dict):
            raise ValueError("config_overrides must be a JSON object string")
        return parsed


class VendorTickIngestParams(JsonCoercible):
    """Typed ``start_vendor_tick_ingest(params_json=...)`` payload.

    Mirrors the route contract in ``rivus.server``: required ``vendor`` /
    ``data_kind`` / ``symbol`` / ``start`` / ``end`` (dates ``YYYY-MM-DD``,
    inclusive), optional ``dataset``. The route remains the authority on valid
    enum values and window ordering.
    """

    _coerce_error: ClassVar[str] = "params_json must be a JSON object"

    vendor: str
    data_kind: str
    symbol: str
    start: str
    end: str
    dataset: str | None = None
