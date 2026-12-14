"""Worldview launch briefing contract for the research-campaign MCP verbs.

Produces the self-revealing ``worldview_launch_context`` (with its nested
``time_axis`` and ``agent_guidance`` fields) that ``rivus.mcp.tools_campaigns``
attaches to every campaign envelope. The launch flow must be self revealing:
clients should not have to know Rivus terminology to distinguish the
prediction horizon from the market-data bar frequency. This module also owns
the interview-time hard-fail variant (:func:`_resolve_time_axis_for_interview`)
that gates the ``time_axis_ack`` question — unlike the launch-context helper,
missing worldview detail there fails loudly instead of degrading to
"unknown"-valued prompts.
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Optional

from rivus.mcp.campaign_drafts import DraftError
from rivus.mcp.contracts import ErrorCode


def _load_worldview_detail(worldview_id: str, user_id: str) -> Optional[dict[str, Any]]:
    from rivus.worldviews import load_worldview_detail

    return load_worldview_detail(worldview_id, user_id=user_id)


def _text_or_unknown(value: Any) -> str:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return "unknown"


def _worldview_time_axis(detail: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    horizon = _text_or_unknown(detail.get("horizon") if detail else None)
    bar_frequency = _text_or_unknown(detail.get("bar_frequency") if detail else None)
    same = horizon != "unknown" and horizon == bar_frequency
    return {
        "horizon": horizon,
        "horizon_meaning": (
            "Prediction/label horizon: the forward return window the alpha is evaluated against."
        ),
        "bar_frequency": bar_frequency,
        "bar_frequency_meaning": (
            "Input data sampling frequency: the market-data bar interval used to compute features."
        ),
        "same_value": same,
        "same_value_note": (
            "Horizon and bar_frequency are equal in this worldview because the "
            "worldview is configured that way; Rivus does not require them to match."
            if same
            else "Horizon and bar_frequency are independent worldview fields."
        ),
    }


def _worldview_agent_guidance(worldview_id: str, time_axis: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "must_review_with_user": [
            f"Worldview: {worldview_id}",
            f"Horizon: {time_axis['horizon']}; bar frequency: {time_axis['bar_frequency']}.",
        ],
        "launch_confirmation_instruction": (
            "The time_axis_ack interview question enforces this: answer it "
            "'confirmed' after telling the user the horizon and bar frequency, "
            "or 'needs_change' to update the worldview first."
        ),
    }


def _worldview_launch_context(worldview_id: str, user_id: str) -> dict[str, Any]:
    """Return a compact, user-facing worldview briefing for launch responses.

    The launch flow must be self revealing: clients should not have to know
    Rivus terminology to distinguish the prediction horizon from the market-data
    bar frequency. This helper is best-effort because legacy tests and some
    deployments can start a draft before the detail record is materialized.
    """
    detail = _load_worldview_detail(worldview_id, user_id)
    time_axis = _worldview_time_axis(detail)
    context: dict[str, Any] = {
        "worldview_id": worldview_id,
        "available": detail is not None,
        "time_axis": time_axis,
        "agent_guidance": _worldview_agent_guidance(worldview_id, time_axis),
        "next_actions": [
            {
                "tool": "worldview",
                "args_template": {"action": "get", "params": json.dumps({"id": worldview_id})},
                "when": "inspect or explain the full worldview before launch",
            },
            {
                "tool": "worldview",
                "args_template": {
                    "action": "update",
                    "params": json.dumps(
                        {
                            "id": worldview_id,
                            "horizon": "<prediction_horizon>",
                            "bar_frequency": "<bar_frequency>",
                        }
                    ),
                },
                "when": "if the user's intended horizon or bar frequency differs",
            },
        ],
    }
    if detail is None:
        context["status"] = "worldview_detail_unavailable"
        context["note"] = (
            "Worldview detail was not found locally; call worldview(action='get') "
            "before confirming launch."
        )
        return context

    for key in (
        "id",
        "name",
        "asset_class",
        "universe",
        "prediction_universes",
        "reference_instruments",
        "is_period",
        "oos_period",
        "alpha_criteria",
    ):
        value = detail.get(key)
        if value not in (None, "", [], {}):
            context[key] = value
    return context


def _resolve_time_axis_for_interview(worldview_id: str, user_id: str) -> dict[str, Any]:
    """Resolve the horizon/bar_frequency used to gate the ``time_axis_ack`` question.

    Unlike :func:`_worldview_launch_context` (best-effort, informational), this
    is a hard dependency of interview question-generation: without real
    worldview detail there is nothing true to ask the user to acknowledge, so a
    missing detail record fails loudly here instead of falling back to an
    "unknown"-valued prompt.
    """
    detail = _load_worldview_detail(worldview_id, user_id)
    if detail is None:
        raise DraftError(
            ErrorCode.INVALID_SPEC.value,
            f"Worldview detail for {worldview_id!r} is unavailable; call "
            "worldview(action='get') before the time-axis interview question "
            "can be generated.",
        )
    return _worldview_time_axis(detail)
