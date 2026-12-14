#!/usr/bin/env python3
"""Seed the Product local moto fixture: user, worldviews, campaigns, alpha stats.

Login (G4 validator account, same as Private ``scripts/seed_rivus_test_data.py``):

    rivus-validator / TestPass2026!

Writes through production storage APIs (UserRegistry, DynamoDBBackend,
SignalDAO, RivusJobStore, DynamoCampaignStore) so the UI reads the same
shape as staging. Idempotent.
"""

from __future__ import annotations

import copy
import logging
import os
from typing import Any

from rivus.alpha_criteria import DEFAULT_ALPHA_CRITERIA
from rivus.campaign_store_dynamo import DynamoCampaignStore
from rivus.job_store import RivusJobStore
from rivus.ml_criteria import DEFAULT_ML_CRITERIA
from rivus.signal_dao import SignalDAO
from rivus.store_dynamodb import DynamoDBBackend
from rivus.user_registry import DynamoDBUserRegistryBackend, UserRegistry

logger = logging.getLogger("seed_product_fixture")

TEST_USERNAME = "rivus-validator"
TEST_PASSWORD = "TestPass2026!"
TEST_USER_ID = "rivustest01"
TEST_WV_ID = "test-wv-001"
TEST_IS_PERIOD = ["2021-06-01", "2024-09-30"]
TEST_OOS_PERIOD = ["2024-10-01", "2026-06-22"]
US_STOCKS_V2_WV_ID = "us_stocks_v2"

ALPHA_POOL: list[dict[str, Any]] = [
    {
        "id": "FA-TEST-001",
        "name": "rsi_lag2_cross-cs",
        "strategy": "rsi_lag2_cross_cs",
        "source_campaign": "TC-TEST-001",
        "session_id": None,
        "added_at": "2026-05-01",
        "formula_hash": "aaaa000000001",
        "worldview_id": TEST_WV_ID,
        "pool_status": "accepted",
        "signal_store_path": None,
        "metrics": {
            "peak_ic": 0.085,
            "peak_ir": 0.31,
            "peak_ic_horizon": "2d",
            "ic_halflife": None,
            "ic_stability": 0.62,
            "ic_spread": 0.14,
            "residual_ic": None,
            "is_metrics": {"sharpe": 0.92},
        },
    },
    {
        "id": "FA-TEST-002",
        "name": "vol_ratio_lag5_cross-cs",
        "strategy": "vol_ratio_lag5_cross_cs",
        "source_campaign": "TC-TEST-001",
        "session_id": None,
        "added_at": "2026-05-01",
        "formula_hash": "bbbb000000002",
        "worldview_id": TEST_WV_ID,
        "pool_status": "rejected",
        "signal_store_path": None,
        "metrics": {
            "peak_ic": 0.009,
            "peak_ir": 0.04,
            "peak_ic_horizon": "1d",
            "ic_halflife": None,
            "ic_stability": 0.21,
            "ic_spread": 0.03,
            "residual_ic": None,
            "is_metrics": {"sharpe": -0.12},
        },
    },
    {
        "id": "FA-TEST-003",
        "name": "momentum_lag10_cross-cs",
        "strategy": "momentum_lag10_cross_cs",
        "source_campaign": "TC-TEST-002",
        "session_id": None,
        "added_at": "2026-05-02",
        "formula_hash": "cccc000000003",
        "worldview_id": TEST_WV_ID,
        "pool_status": "evaluating",
        "signal_store_path": None,
        "metrics": {
            "peak_ic": None,
            "peak_ir": None,
            "peak_ic_horizon": None,
            "ic_halflife": None,
            "ic_stability": None,
            "ic_spread": None,
            "residual_ic": None,
            "is_metrics": None,
        },
    },
]

ML_JOBS: list[dict[str, Any]] = [
    {
        "job_id": "train-test-completed",
        "job_type": "ml_train",
        "model_id": "test-model-v1",
        "version": 1,
        "name": "Test Model v1",
        "status": "completed",
        "phase": "done",
        "started_at": "2026-05-01T10:00:00+00:00",
        "completed_at": "2026-05-01T11:30:00+00:00",
        "config_path": None,
        "label_type": "residual_cs_rank",
        "universe": ["okx_perp:BTC-USDT-SWAP", "okx_perp:ETH-USDT-SWAP"],
        "feature_source": "alpha_pool",
        "alpha_signal_ids": ["FA-TEST-001"],
        "worldview_id": TEST_WV_ID,
        "metrics": {
            "val_ic": 0.112,
            "val_ir": 0.45,
            "oos_sharpe": 1.12,
            "feature_count": 1,
        },
        "user_id": TEST_USER_ID,
    },
    {
        "job_id": "train-test-failed",
        "job_type": "ml_train",
        "model_id": None,
        "version": None,
        "name": None,
        "status": "failed",
        "phase": "training",
        "started_at": "2026-05-02T08:00:00+00:00",
        "completed_at": None,
        "config_path": None,
        "label_type": "fwd_ret_48h",
        "universe": ["okx_perp:BTC-USDT-SWAP", "okx_perp:ETH-USDT-SWAP"],
        "feature_source": "alpha_pool",
        "alpha_signal_ids": ["FA-TEST-001", "FA-TEST-002"],
        "worldview_id": TEST_WV_ID,
        "error": (
            "Training worker exited at boosting round 340/1000: out of memory "
            "(requested 14.2 GB, limit 16.0 GB)."
        ),
        "user_id": TEST_USER_ID,
    },
]

CAMPAIGNS: list[dict[str, Any]] = [
    {
        "id": "TC-TEST-001",
        "campaign_id": "TC-TEST-001",
        "name": "Test Campaign Alpha Mining",
        "status": "completed",
        "worldview_id": TEST_WV_ID,
        "family": "cross_sectional",
        "produced_alphas": ["FA-TEST-001", "FA-TEST-002"],
        "user_id": TEST_USER_ID,
        "created_at": "2026-05-01T00:00:00+00:00",
        "completed_at": "2026-05-01T06:00:00+00:00",
    },
    {
        "id": "TC-TEST-002",
        "campaign_id": "TC-TEST-002",
        "name": "Test Campaign Failed",
        "status": "failed",
        "worldview_id": TEST_WV_ID,
        "family": "cross_sectional",
        "produced_alphas": [],
        "user_id": TEST_USER_ID,
        "created_at": "2026-05-02T00:00:00+00:00",
        "completed_at": None,
        "error": "Configuration error: unknown strategy family 'bad_family'.",
    },
]

WORLDVIEW: dict[str, Any] = {
    "id": TEST_WV_ID,
    "name": TEST_WV_ID,
    "universe": ["BTC", "ETH"],
    "horizon": "1d",
    "bar_frequency": "1h",
    "benchmark": "equal-weight",
    "fee_taker_bps": 8,
    "fee_maker_bps": 2,
    "is_period": TEST_IS_PERIOD,
    "oos_period": TEST_OOS_PERIOD,
    "training_start": TEST_IS_PERIOD[0],
    "training_end": TEST_IS_PERIOD[1],
    "active": True,
    "created_at": "2026-05-01T00:00:00+00:00",
    "user_id": TEST_USER_ID,
    "prediction_universes": [],
}

US_STOCKS_V2_WORLDVIEW: dict[str, Any] = {
    "id": US_STOCKS_V2_WV_ID,
    "name": "us_stocks_v2",
    "universe": ["SPY", "QQQ", "AAPL"],
    "horizon": "1d",
    "bar_frequency": "1d",
    "benchmark": "equal-weight",
    "fee_taker_bps": 8,
    "fee_maker_bps": 2,
    "is_period": TEST_IS_PERIOD,
    "oos_period": TEST_OOS_PERIOD,
    "training_start": TEST_IS_PERIOD[0],
    "training_end": TEST_IS_PERIOD[1],
    "active": True,
    "created_at": "2026-05-01T00:00:00+00:00",
    "user_id": TEST_USER_ID,
    "prediction_universes": [],
}


def _flatten_signal_metrics(entry: dict[str, Any]) -> dict[str, Any]:
    flat = dict(entry)
    for key, value in (entry.get("metrics") or {}).items():
        if key not in flat:
            flat[key] = value
    return flat


def seed_all(*, store_table: str, signals_table: str, region: str, s3_bucket: str | None) -> str:
    registry = UserRegistry(DynamoDBUserRegistryBackend(table=store_table, region=region))
    existing = registry.get_by_username(TEST_USERNAME)
    if existing is not None:
        user_id = existing["user_id"]
        logger.info("user %s already exists (user_id=%s)", TEST_USERNAME, user_id)
    else:
        registry.create_with_fixed_id(TEST_USER_ID, TEST_USERNAME, TEST_PASSWORD)
        user_id = TEST_USER_ID
        logger.info("created user %s (user_id=%s)", TEST_USERNAME, user_id)

    user_backend = DynamoDBBackend(store_table, pk=user_id, s3_bucket=s3_bucket, region=region)
    dao = SignalDAO(table_name=signals_table, region=region)
    job_store = RivusJobStore(
        backend=user_backend,
        backend_factory=lambda _enc: user_backend,
    )
    campaign_store = DynamoCampaignStore(backend_factory=lambda _uid: user_backend)

    canonical = {**WORLDVIEW, "alpha_criteria": copy.deepcopy(DEFAULT_ALPHA_CRITERIA), "ml_criteria": copy.deepcopy(DEFAULT_ML_CRITERIA)}
    user_backend.write(f"wv/{TEST_WV_ID}", canonical)
    user_backend.write(f"worldview-{TEST_WV_ID}/worldview", WORLDVIEW)
    user_backend.write("worldviews", [WORLDVIEW])

    stocks = {
        **US_STOCKS_V2_WORLDVIEW,
        "alpha_criteria": copy.deepcopy(DEFAULT_ALPHA_CRITERIA),
        "ml_criteria": copy.deepcopy(DEFAULT_ML_CRITERIA),
    }
    user_backend.write(f"wv/{US_STOCKS_V2_WV_ID}", stocks)
    user_backend.write(f"worldview-{US_STOCKS_V2_WV_ID}/worldview", US_STOCKS_V2_WORLDVIEW)
    index = [WORLDVIEW, US_STOCKS_V2_WORLDVIEW]
    user_backend.write("worldviews", index)

    for entry in ALPHA_POOL:
        dao.put(_flatten_signal_metrics(entry), TEST_WV_ID)
    for job in ML_JOBS:
        job_store.create_job(job["job_id"], job)
    for campaign in CAMPAIGNS:
        campaign_store.save(user_id, campaign["campaign_id"], campaign)
    return user_id


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    os.environ.setdefault("AWS_ENDPOINT_URL", "http://localhost:4566")
    os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
    store = os.environ.get("RIVUS_DYNAMO_TABLE", "rivus-store")
    signals = os.environ.get("RIVUS_SIGNALS_TABLE", "rivus-signals")
    region = os.environ.get("AWS_REGION", "us-east-1")
    bucket = os.environ.get("RIVUS_S3_BUCKET") or None
    user_id = seed_all(store_table=store, signals_table=signals, region=region, s3_bucket=bucket)
    logger.info("Seed complete.")
    logger.info("  Login:        %s / %s", TEST_USERNAME, TEST_PASSWORD)
    logger.info("  User id:      %s", user_id)
    logger.info("  Worldviews:   %s, %s", TEST_WV_ID, US_STOCKS_V2_WV_ID)
    logger.info("  Campaigns:    TC-TEST-001 (completed), TC-TEST-002 (failed)")
    logger.info("  Alphas:       FA-TEST-001 accepted IC=0.085, FA-TEST-002 rejected, FA-TEST-003 evaluating")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
