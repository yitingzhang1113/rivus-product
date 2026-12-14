"""Synchronous shape validation for ``run_backtest`` ``config_overrides`` entries.

``validate_config_overrides_dict`` (``rivus.mcp.tools_base``) checks the
top-level *key set* of ``config_overrides``. It does not look inside the values,
so a structurally wrong ``reference_instruments`` / ``prediction_universes``
payload was accepted at submission, returned an ADR-031 success envelope
(``{"ok": true, "schema_version": 1, "data": {"job_id": ...}}``), and only
failed 90s-2min later inside the spawned AWS Batch worker — with a
downstream error naming a *symptom* rather than the field the caller got wrong.

Scope is deliberately limited to what is unambiguously true for EVERY caller,
because a false rejection here blocks a working backtest at submission:

* ``reference_instruments`` -> ``rivus.worldviews._validated_reference_instruments``,
  the worldview loader's own validator, reused rather than reimplemented so the
  accepted shape cannot drift. It already accepts all three legitimate forms
  (canonical bare symbol, prefixed source id, and the
  ``{instrument_id, frequencies}`` object).
* ``prediction_universes`` -> must be a list of filter OBJECTS. This is the one
  invariant shared by every universe kind, and it is what catches the reported
  bug (a bare venue-name list such as ``["polymarket"]``).

Deliberately NOT validated here, and why — each was implemented, found to reject
working production configs, and removed:

* **Per-key schemas for prediction_universes.** ``prediction_universes`` is
  polymorphic on ``asset_class``, resolving to ``PredictionUniverseFilter``
  (crypto), ``NbaUniverseFilter``, or ``AiEventsFilter``. Their key sets are
  disjoint (``game_types``/``teams``/``require_bars`` vs ``criteria``/
  ``min_ai_score`` vs ``underlying``/``contract_subtype``). A flat allowlist
  rejects two kinds outright. Any future key validation MUST be a discriminated
  union on ``asset_class`` with each variant's fields derived from the
  corresponding ``from_dict``.
* **Requiring ``max_contracts``.** ``PredictionUniverseFilter`` declares it
  ``Optional[int] = None`` ("no cap"), ``NbaUniverseFilter`` has no such field,
  and the UI writes an explicit ``null``. The downstream
  ``_prediction_universe_closure_errors`` bound applies in its own context and
  is not a universal submission-time requirement.
* **Reproducing the worker's exchange derivation.** It cannot be done faithfully
  from ``config_overrides`` alone: ``rivus.worker.runner._backtest_config``
  overwrites ``instruments`` with ``meta["universe"]``, and ``exchange`` can
  arrive from the variant registry — so this module cannot see the merged config
  the worker actually branches on, and a mirrored condition false-rejects.
"""

from __future__ import annotations

from typing import Any, Optional

_REFERENCE_INSTRUMENTS_EXAMPLE = '[{"instrument_id": "BTC", "frequencies": ["1m"]}]'
_PREDICTION_UNIVERSES_EXAMPLE = (
    '[{"asset_class": "polymarket_crypto", "underlying": "BTC", '
    '"contract_subtype": "direction", "min_duration_minutes": 15, '
    '"max_duration_minutes": 15, "max_contracts": 10}]'
)


def validate_backtest_override_shapes(overrides: dict[str, Any]) -> Optional[str]:
    """Validate ``reference_instruments`` / ``prediction_universes`` value shapes.

    Returns a human-readable error message, or ``None`` when both fields are
    absent or well-formed. The caller wraps the message in the tool's standard
    error envelope.
    """
    if "reference_instruments" in overrides:
        # Reuse the worldview loader's own validator so the accepted shape has a
        # single definition. It raises ValueError with a field-specific message.
        from rivus.worldviews import _validated_reference_instruments

        try:
            _validated_reference_instruments(overrides["reference_instruments"])
        except ValueError as exc:
            return (
                f"{exc} — reference_instruments must be a list of objects like "
                f"{_REFERENCE_INSTRUMENTS_EXAMPLE}, or of instrument-id strings. "
                "It is NOT a list of exchange-prefixed venue strings such as "
                '["kraken:BTC-USD"].'
            )

    if "prediction_universes" in overrides:
        raw = overrides["prediction_universes"]
        if not isinstance(raw, list):
            return (
                "prediction_universes must be a list of filter objects, got "
                f"{type(raw).__name__}. Example: {_PREDICTION_UNIVERSES_EXAMPLE}"
            )
        for index, entry in enumerate(raw):
            if not isinstance(entry, dict):
                return (
                    f"prediction_universes[{index}] must be a filter object, got "
                    f"{type(entry).__name__} ({entry!r}). A prediction universe is a "
                    "structured filter, not a venue name — do NOT pass "
                    f'["polymarket"]. Example: {_PREDICTION_UNIVERSES_EXAMPLE}'
                )

    return None
