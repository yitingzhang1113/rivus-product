"""Machine-readable workflow contract resolver (Spec 007).

Projects the machine-readable authoring contract a client fetches with
``get_contract(topic, worldview_id?, if_contract_revision?)``. The contract is
derived, never copied:

- ``allowed_data`` comes from the formula-engine operator / numpy-function
  registries and the ingestion-owned external field definitions;
- ``validation.bar_frequencies`` comes from
  ``rivus.worldviews.ALLOWED_WORLDVIEW_FREQUENCIES`` and
  ``validation.config_override_keys`` from ``VALID_CONFIG_OVERRIDE_KEYS``;
- worldview defaults come from the caller's stored worldview record through
  the same internal ``GET /api/worldviews/{id}`` path the ``worldview`` tool
  uses;
- the per-topic rule bundles live as typed constants in
  ``rivus.mcp.contracts.TOPIC_CONTRACT_RULES`` — the guide-sync source the CI
  test checks against the guides' prose.

The resolver is read-only: it never writes campaign, worldview, or user
state, and never includes credentials or data payloads in the response.
"""

from __future__ import annotations

import json
import urllib.parse

from flow_framework.v3.features.formula_engine import ALLOWED_NP_FUNCS, operator_signatures
from flow_framework.v3.features.ops import GLOBAL_OPS
from rivus.config import get_internal_api_url
from rivus.mcp.contracts import (
    CONTRACT_REVISION,
    RUNTIME_IDENTITY_FIELDS,
    TOPIC_CONTRACT_RULES,
    VALID_CONFIG_OVERRIDE_KEYS,
    GuideTopic,
    TopicContractRules,
    WorkflowContract,
    WorkflowWorldviewDefaults,
)
from rivus.mcp.tools_base import _internal_api_auth_headers, _mcp_http_get

_AUTHORING_LIFECYCLES: frozenset[str] = frozenset(
    {
        GuideTopic.ALPHA_MINING.value,
        GuideTopic.ML_RESEARCH.value,
        GuideTopic.STRATEGY_LIFECYCLE.value,
    }
)


def _derive_bar_frequencies() -> list[str]:
    """Sorted worldview bar-frequency vocabulary (single source, never copied)."""
    from rivus.worldviews import ALLOWED_WORLDVIEW_FREQUENCIES

    return sorted(ALLOWED_WORLDVIEW_FREQUENCIES)


def _external_field_names() -> list[str]:
    """Sorted external (non-bar) field names from the ingestion-owned catalog."""
    from flow_framework.v3.data.field_ingestion.definitions import (
        external_field_definitions,
    )

    return sorted(external_field_definitions())


def derive_allowed_data(topic: str, rules: TopicContractRules) -> list[str]:
    """Project one topic's allowed-data entries for the contract wire.

    Static entries come from the guide's typed rule bundle; registry-derived
    entries are added per topic so the contract never re-defines an allowlist:
    alpha-mining projects the live formula-engine registries, and the ML /
    strategy lifecycles project the declarable external field catalog.

    Operator entries carry their full signature (ADR-197 amendment), not just
    a bare name -- ``tsresid`` is ``(y, x, window)`` while ``tscorr`` is
    ``(x, y, window)``, reversed, so a name-only listing cannot tell a caller
    which argument order to use. Safe within this ``kind:value`` catalog only
    because ``operator_signatures()`` strips type annotations, which is also
    what keeps every rendered signature free of a second ``:``. ``np:``
    entries stay bare names: ``inspect.signature`` is unreliable on numpy's
    C-level ufuncs.
    """
    entries = list(rules.allowed_data)
    if topic == GuideTopic.ALPHA_MINING.value:
        signatures = operator_signatures()
        entries.extend(f"operator:{name}{signatures[name]}" for name in sorted(GLOBAL_OPS))
        entries.extend(f"np:{name}" for name in sorted(ALLOWED_NP_FUNCS))
    elif topic in (GuideTopic.ML_RESEARCH.value, GuideTopic.STRATEGY_LIFECYCLE.value):
        entries.extend(f"external_field:{name}" for name in _external_field_names())
    return entries


def build_contract(
    topic: str,
    worldview: WorkflowWorldviewDefaults | None = None,
) -> WorkflowContract:
    """Build the typed contract for ``topic`` from its rule bundle.

    Raises ``KeyError`` for an unknown topic — the tool translates that into
    the NOT_FOUND envelope before calling this.
    """
    rules = TOPIC_CONTRACT_RULES[topic]
    validation = dict(rules.validation)
    if topic in _AUTHORING_LIFECYCLES:
        validation["bar_frequencies"] = _derive_bar_frequencies()
    if topic == GuideTopic.BACKTEST_CONFIG.value:
        validation["config_override_keys"] = sorted(VALID_CONFIG_OVERRIDE_KEYS)
        validation["runtime_identity_fields_not_client_settable"] = sorted(RUNTIME_IDENTITY_FIELDS)
    return WorkflowContract(
        topic=topic,
        contract_revision=CONTRACT_REVISION,
        worldview=worldview,
        worldview_required=rules.requires_worldview,
        allowed_data=derive_allowed_data(topic, rules),
        runtime_rules=dict(rules.runtime_rules),
        validation=validation,
        product_defaults=dict(rules.product_defaults),
    )


def resolve_worldview_defaults(worldview_id: str) -> WorkflowWorldviewDefaults:
    """Fetch and project the caller's worldview record (read-only).

    Uses the same internal ``GET /api/worldviews/{id}`` path the ``worldview``
    tool uses, so the contract sees exactly the stored record the authoring
    lifecycle would. Missing required fields fail loudly rather than
    substituting values.

    Raises:
        LookupError: the worldview does not exist (HTTP 404).
        RuntimeError: the server is unreachable, returned an error status, or
            returned a malformed record.
        httpx.HTTPError: transport-level failure.
    """
    base = get_internal_api_url()
    if not base:
        raise RuntimeError("Rivus server is not available. Please try again later.")
    quoted_id = urllib.parse.quote(worldview_id, safe="")
    resp = _mcp_http_get(
        f"{base}/api/worldviews/{quoted_id}",
        headers=_internal_api_auth_headers(base),
        timeout=30.0,
    )
    if resp.status_code == 404:
        raise LookupError(f"Worldview {worldview_id!r} was not found")
    if resp.status_code >= 400:
        raise RuntimeError(f"API returned {resp.status_code}: {resp.text[:500]}")
    try:
        data = resp.json()
    except json.JSONDecodeError:
        raise RuntimeError("Worldview get endpoint returned non-JSON response") from None
    if not isinstance(data, dict):  # typed-product-ignore: MCP wire boundary
        raise RuntimeError("Worldview get endpoint returned malformed payload")
    missing = [key for key in ("universe", "horizon", "benchmark") if key not in data]
    if missing:
        raise RuntimeError(
            f"Worldview {worldview_id!r} is missing required field(s): " f"{', '.join(missing)}"
        )
    fees: dict[str, str | int | float | None] = {
        key: data[key]
        for key in (
            "fee_taker_bps",
            "fee_maker_bps",
            "fee_model_kind",
            "fee_taker_rate",
            "fee_maker_rate",
            "fee_maker_rebate_rate",
        )
        if key in data
    }
    return WorkflowWorldviewDefaults(
        worldview_id=worldview_id,
        universe=list(data["universe"]),
        horizon=str(data["horizon"]),
        benchmark=str(data["benchmark"]),
        fees=fees,
        bar_frequency=data.get("bar_frequency"),
    )
