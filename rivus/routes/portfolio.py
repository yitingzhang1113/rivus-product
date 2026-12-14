"""Portfolio and dashboard routes for the Rivus server.

Endpoint paths: ``/api/portfolio/*``, ``/api/dashboard/snapshot``.

Handlers reference server-level helpers, models, and singletons via the
``rivus.server`` module object (``_server``) at call time.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends

import rivus.server as _server
from rivus.server_utils import run_blocking

logger = logging.getLogger("rivus.routes.portfolio")

router = APIRouter()


# ---------------------------------------------------------------------------
# Portfolio PnL — /api/portfolio/pnl
# ---------------------------------------------------------------------------


@router.get("/api/portfolio/pnl")
async def get_portfolio_pnl(user_id: str = Depends(_server._caller_user_id_dep)):
    """P&L summed over the caller's own paper engines (ADR-161)."""
    return _server._get_pnl_snapshot(user_id)


# ---------------------------------------------------------------------------
# Portfolio Context — /api/portfolio/context
# ---------------------------------------------------------------------------


@router.get("/api/portfolio/context")
async def get_portfolio_context(user_id: str = Depends(_server._caller_user_id_dep)):
    """Portfolio summary over the caller's own paper engines (ADR-161)."""
    return _server._get_portfolio_context(user_id)


# ---------------------------------------------------------------------------
# Dashboard snapshot — /api/dashboard/snapshot
# ---------------------------------------------------------------------------


@router.get("/api/dashboard/snapshot")
async def get_dashboard_snapshot(user_id: str = Depends(_server._caller_user_id_dep)):
    """Aggregate live state for DashboardView.jsx.

    Returned shape:
      {
        "equity_curve": [{"date": <iso>, "value": <float>}, ...],
        "kpis": {"total_pnl", "daily_pnl", "sharpe", "max_dd"},
        "positions": [...],
        "running_jobs": [{"id", "name", "status", "pct"}, ...],
        "needs_you": [],
        "strategy_attribution": [],
      }

    ``needs_you`` and ``strategy_attribution`` are always empty for now —
    the UI must render an empty state rather than fall back to mock data.

    ``equity_curve``/``kpis``/``positions`` are scoped by strict ownership via
    ``engine_registry.engines_owned_by`` — never admin-widened, so an admin's
    dashboard shows the admin's own book rather than the whole platform's
    (ADR-161); widening those to platform-wide for an admin would report the
    entire platform's equity as that admin's personal portfolio.

    ``running_jobs`` uses the general Rivus ownership policy instead:
    ``_dashboard_running_jobs(user_id)`` filters both the backtest and ML job
    stores via ``_ownership_check_read``, the same pattern used by the
    backtest/ML job list endpoints (RV-dashboard-running-jobs-cross-tenant-leak)
    — which *does* admin-widen, so an admin sees every tenant's running jobs
    here even though the other three fields stay scoped to the admin's own.
    """

    def _build() -> dict:
        return {
            "equity_curve": _server._dashboard_equity_curve_from_engines(user_id),
            "kpis": _server._dashboard_kpis_from_engines(user_id),
            "positions": _server._dashboard_positions_from_engines(user_id),
            "running_jobs": _server._dashboard_running_jobs(user_id),
            "needs_you": [],
            "strategy_attribution": [],
        }

    return await run_blocking(_build)
