"""Rivus FastAPI route modules (Phase 3a A1-A7).

| Router file          | Endpoint paths                                                    |
|----------------------|-------------------------------------------------------------------|
| ``auth.py``          | ``/auth/*``, ``/api/settings/credentials*``, ``/api/onboarding/*``|
| ``sessions.py``      | ``/api/chat/agent-worker-status``, ``/sessions*``, ``/api/billing/*``|
| ``backtests.py``     | ``/backtests*``, ``/api/backtests*``                              |
| ``research.py``      | ``/research*``, ``/api/research*``, ``/alpha-pool*``, ``/wiki/*`` |
| ``portfolio.py``     | ``/api/optimizer/*``, ``/api/portfolio/*``, ``/api/dashboard``    |
| ``predictions.py``   | ``/api/predictions/*``, ``/macro``, ``/fund``                     |
| ``strategies.py``    | ``/strategies*``, ``/alphas*``, ``/api/strategies/*``             |
| ``integrations.py``  | ``/api/integrations/*``                                           |
| ``tokens.py``        | ``/api/tokens*`` (scoped Personal Access Tokens)                  |
"""

from __future__ import annotations
