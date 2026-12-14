"""Preflight-cache identity + payload contract for the IS-reuse dispatch fields.

Ported from the monorepo (tests/rivus/test_compute_worker_oos_admission.py,
test_mcp_dispatch_eval.py). rivus-product ships no conftest/moto fixtures, so
these exercise the model + payload layer directly instead of the HTTP stack.
"""

from __future__ import annotations

import pytest

# rivus.mcp.tools_research and rivus.routes.compute_worker both import from
# rivus.agent.* at module level, which ships only inside the vendored
# rivus_platform wheel (macOS-arm64 build only — see vendor/wheels/). It can't
# install on CI's Linux runners. Skip cleanly here rather than failing CI; run
# locally on a macOS dev machine with the wheel installed (`make setup`).
tools_research = pytest.importorskip(
    "rivus.mcp.tools_research", reason="needs the macOS-only vendored rivus_platform wheel"
)
compute_worker = pytest.importorskip(
    "rivus.routes.compute_worker", reason="needs the macOS-only vendored rivus_platform wheel"
)
EvalDispatchRequest = tools_research.EvalDispatchRequest


def _dispatch_body() -> dict:
    return {
        "alpha_family": "flow_framework.v3.features.families.momentum:MomentumFamily",
        "universe": ["okx_spot:BTC-USDT"],
        "is_start": "2024-01-01",
        "is_end": "2024-06-01",
        "campaign_id": "RC-test",
        "loop_num": 1,
        "worldview_id": "wv_test",
        "bar_frequency": "1h",
        "oos_start": "2024-06-01",
        "oos_end": "2024-12-01",
    }


def _key(**overrides: object) -> str:
    body = compute_worker.EvalDispatchBody.model_validate({**_dispatch_body(), **overrides})
    return compute_worker._campaign_preflight_idempotency_key(body, "user_001")


def test_signal_transform_and_skip_is_eval_are_preflight_identity() -> None:
    base = _key()
    assert _key(signal_transform="negate") != base
    assert _key(skip_is_eval=True) != base
    assert _key(signal_transform="negate") == _key(signal_transform="negate")


def test_reused_is_metrics_is_payload_not_identity() -> None:
    # IS scalars get rewritten by a mining re-run; hashing them would mint a new
    # preflight key for the same admission job.
    assert _key(reused_is_metrics={"peak_ic": 0.05}) == _key()
    assert _key(reused_is_metrics={"peak_ic": 0.09}) == _key()


def _request(**overrides: object) -> EvalDispatchRequest:
    return EvalDispatchRequest(
        alpha_family="pkg:Family",
        universe=["okx_spot:BTC-USDT"],
        prediction_universes=[],
        is_start="2024-01-01",
        is_end="2024-06-01",
        campaign_id="RC-test",
        loop_num=1,
        worldview_id="wv_test",
        session_dir=None,
        oos_start=None,
        oos_end=None,
        alpha_source_ref=None,
        bar_frequency="1h",
        required_fields=[],
        **overrides,
    )


def test_mcp_payload_omits_unset_is_reuse_fields() -> None:
    payload = _request().to_payload()
    assert "signal_transform" not in payload
    assert "skip_is_eval" not in payload
    assert "reused_is_metrics" not in payload


def test_mcp_payload_carries_is_reuse_fields() -> None:
    payload = _request(
        signal_transform="negate",
        skip_is_eval=True,
        reused_is_metrics={"peak_ic": 0.05, "signal_transform": "negate"},
    ).to_payload()
    assert payload["signal_transform"] == "negate"
    assert payload["skip_is_eval"] is True
    assert payload["reused_is_metrics"] == {"peak_ic": 0.05, "signal_transform": "negate"}
