"""Machine-readable workflow contract MCP tool (Spec 007).

Hosts the single ``get_contract(topic, worldview_id?, if_contract_revision?)``
tool. The contract is a read-only, revision-stamped projection of the guide
rules, worldview defaults, and field/operator registries — an ergonomic
machine layer on top of the human guides, never a replacement for them
(Spec 007 decision). Responses use the ADR-031 envelope.
"""

from __future__ import annotations

import httpx

from rivus.mcp.contracts import (
    CONTRACT_REVISION,
    GUIDE_TOPIC_ALIASES,
    TOPIC_CONTRACT_RULES,
    Blocker,
    ErrorCode,
    error_envelope,
    ok_envelope,
)
from rivus.mcp.tools_base import _log_tool
from rivus.mcp.workflow_contract import build_contract, resolve_worldview_defaults

_VALID_TOPICS: tuple[str, ...] = tuple(TOPIC_CONTRACT_RULES)


@_log_tool
def get_contract(
    topic: str,
    worldview_id: str | None = None,
    if_contract_revision: str | None = None,
) -> str:
    """Return the machine-readable authoring contract for a guide topic.

    ``topic`` is one of the guide topics (``index``, ``alpha-mining``,
    ``ml-research``, ``strategy`` / ``strategy-lifecycle``,
    ``live-execution``, ``backtest-config``). The contract carries
    ``contract_revision``, ``allowed_data``, ``runtime_rules``,
    ``validation``, and ``product_defaults``, plus the caller's worldview
    defaults when ``worldview_id`` is supplied. Pass the previously received
    ``contract_revision`` back as ``if_contract_revision`` for a cheap
    not-modified response (``data.not_modified``), mirroring the guide
    revision pattern. Read-only: this tool never writes campaign, worldview,
    or user state.
    """
    canonical_topic = GUIDE_TOPIC_ALIASES[topic] if topic in GUIDE_TOPIC_ALIASES else topic
    if canonical_topic not in _VALID_TOPICS:
        return error_envelope(
            ErrorCode.NOT_FOUND,
            f"Unknown contract topic {topic!r}. Valid topics: {', '.join(_VALID_TOPICS)}.",
            blockers=(
                Blocker(
                    code=ErrorCode.NOT_FOUND,
                    message="Call get_agent_startup_guide for the guide index.",
                    resolve_with="get_agent_startup_guide",
                ),
            ),
        )
    if if_contract_revision == CONTRACT_REVISION:
        return ok_envelope({"contract_revision": CONTRACT_REVISION, "not_modified": True})

    worldview = None
    if worldview_id:
        try:
            worldview = resolve_worldview_defaults(worldview_id)
        except httpx.HTTPError as exc:
            return error_envelope(
                ErrorCode.WORKER_UNAVAILABLE,
                f"HTTP error resolving worldview: {exc}",
                retryable=True,
            )
        except LookupError as exc:
            return error_envelope(
                ErrorCode.NOT_FOUND,
                str(exc),
                blockers=(
                    Blocker(
                        code=ErrorCode.NOT_FOUND,
                        message="Inspect or create the worldview with the worldview tool.",
                        resolve_with="worldview",
                    ),
                ),
            )
        except RuntimeError as exc:
            return error_envelope(
                ErrorCode.WORKER_UNAVAILABLE,
                str(exc),
                retryable=True,
            )

    contract = build_contract(canonical_topic, worldview=worldview)
    return ok_envelope(contract.model_dump(mode="json"))
