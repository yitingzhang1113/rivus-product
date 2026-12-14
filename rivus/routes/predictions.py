"""Macro events and fund overview routes.

Endpoint paths: ``/macro``, ``/fund``.

Handlers reference server-level singletons and helpers via the ``rivus.server``
module object (``_server``) at call time. This preserves the historical
``monkeypatch.setattr(rivus.server, "X", ...)`` behaviour the test-suite relies
on and avoids an import cycle.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
from datetime import datetime
from datetime import timezone as _tz
from typing import Optional

from fastapi import APIRouter, Depends, Header

from rivus.macro_events import get_events as _get_macro_events

logger = logging.getLogger("rivus.routes.predictions")

router = APIRouter()


def _server_module():
    """Return ``rivus.server`` lazily to keep this router import-light."""
    return importlib.import_module("rivus.server")


async def _require_auth(
    x_rivus_token: Optional[str] = Header(None, alias="X-Rivus-Token"),
) -> None:
    await _server_module()._require_auth(x_rivus_token)


@router.get("/macro")
async def list_macro_events(days: int = 90, past: int = 7):
    events = _get_macro_events(upcoming_days=days, include_past_days=past)
    return {"events": events, "count": len(events)}


@router.get("/fund")
async def fund_overview():
    from rivus.strategy_registry_service import get_active_worldview_id, list_catalog_entries
    from rivus.user_storage import open_user_storage_backend

    backend = open_user_storage_backend("system")
    wv_id = get_active_worldview_id(backend)
    if wv_id:
        entries = list_catalog_entries("system", wv_id)
        all_names = [e.get("strategy_id", "") for e in entries if e.get("strategy_id")]
    else:
        all_names = []
    strategies = [n for n in all_names if not n.endswith("_cs")]
    alphas = [n for n in all_names if n.endswith("_cs")]
    server = _server_module()
    all_backtest_jobs = server._collect_backtest_jobs()
    backtests_done = sum(1 for j in all_backtest_jobs.values() if j.get("status") == "completed")
    backtests_running = sum(1 for j in all_backtest_jobs.values() if j.get("status") == "running")
    # Read campaigns from the global in-memory job dict (_autoresearch_jobs),
    # which is hydrated at startup from the job store and covers all users.
    campaigns_list = list(server._autoresearch_jobs.values())
    research_running = sum(1 for c in campaigns_list if c.get("status") == "running")
    research_done = sum(1 for c in campaigns_list if c.get("status") == "complete")
    next_events = _get_macro_events(upcoming_days=14, include_past_days=0)
    return {
        "strategies": len(strategies),
        "alphas": len(alphas),
        "backtests": {
            "completed": backtests_done,
            "running": backtests_running,
            "total": len(all_backtest_jobs),
        },
        "research": {
            "running": research_running,
            "completed": research_done,
            "total": len(campaigns_list),
        },
        "next_events": next_events[:3],
    }


@router.get("/api/public/performance")
async def public_performance():
    """Paper trading track record — no auth required."""
    from rivus.paper_trading.db import list_bets, summary_stats

    return {
        "stats": summary_stats(),
        "bets": list_bets(limit=200),
        "generated_at": datetime.now(_tz.utc).isoformat(),
    }


@router.get("/api/predictions/tennis")
async def get_tennis_paper_bets(_auth: None = Depends(_require_auth)):
    """Tennis Grand Slam equal-profit paper trading results — requires auth."""
    from rivus.paper_trading.db import list_tennis_bets, tennis_summary_stats

    return {
        "strategy": "tennis_gs_ep",
        "mode": "paper",
        "stats": await asyncio.to_thread(tennis_summary_stats),
        "bets": await asyncio.to_thread(list_tennis_bets, 200),
        "generated_at": datetime.now(_tz.utc).isoformat(),
    }
