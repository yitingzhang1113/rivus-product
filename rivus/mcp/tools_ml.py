"""ML training and user-alpha MCP tools (Phase 3b family module).

Owns:
- ML training kickoff + readiness check (``start_ml_training``,
  ``get_ml_training_setup``).
- The user-defined alpha lifecycle: storage helpers and the three tools
  (``define_alpha``, ``list_user_alphas``, ``delete_user_alpha``).

The ``ast_validator`` import is wrapped in a defensive try/except so this
module stays importable in environments where ``rivus.sandbox`` is not yet
installed; the fallback stub is a no-op at call time.
"""

import json
import re
import textwrap
import threading
import urllib.parse
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx

from flow_framework.v3.paths import get_storage_backend
from flow_framework.v3.storage.user_partition import encode_user_id_for_pk
from rivus.agent.navigation_cards import enrich_navigate_payload
from rivus.internal_service_client import internal_worker_headers
from rivus.mcp.contracts import Blocker, ErrorCode, error_envelope, ok_envelope
from rivus.mcp.tools_base import (
    _ALPHA_ID_RE,
    _MAX_ALPHA_CODE_BYTES,
    _error_response,
    _internal_api_auth_headers,
    _log_tool,
    _mcp_http_get,
    _mcp_http_post,
    _session_user_id,
    logger,
)
from rivus.strategy_registry_service import get_active_worldview_id
from rivus.user_code_service import submit_user_code_version
from rivus.user_storage import open_user_storage_backend
from rivus.worker.runtime_observability import redact_and_cap_log_tail


def _shim():
    """Late-bound reference to ``rivus.mcp.tools`` (avoids circular import).

    ``get_internal_api_url`` is looked up here so existing tests can patch
    ``rivus.mcp.tools.get_internal_api_url`` and have it apply at call time.
    """
    from rivus.mcp import tools as _tools

    return _tools


def _internal_worker_headers() -> Dict[str, str]:
    return internal_worker_headers()


def _internal_api_url_or_error() -> tuple[str | None, str | None]:
    """Resolve the configured Rivus API without falling back to loopback."""
    base = _shim().get_internal_api_url()
    if not base:
        return None, "RIVUS_INTERNAL_API_URL is required for hosted ML tools"
    return base, None


# The AST validator lives under ``rivus.sandbox`` — import defensively so this
# module stays importable even when ``rivus.sandbox`` is not yet installed.
try:
    from rivus.sandbox.ast_validator import validate as _ast_validate
except ImportError:

    def _ast_validate(code: str) -> Optional[str]:  # type: ignore[misc]
        return None


# ---------------------------------------------------------------------------
# Tool: start_ml_training
# ---------------------------------------------------------------------------


def _resolve_default_worldview_id(base: str) -> Tuple[Optional[str], Optional[str]]:
    """Return ``(worldview_id, error)`` from ``GET /api/worldviews``.

    Used by ``start_ml_training`` as a fallback when the caller omits
    ``worldview_id`` (a required field on the server). The two-element tuple
    lets the caller distinguish three outcomes that previously all collapsed
    to ``None``:

    * ``("wv_abc", None)``      — success, first configured worldview.
    * ``(None, None)``          — endpoint reachable, response well-formed,
      but no worldviews exist. Caller should steer the user to the
      Worldviews panel.
    * ``(None, "<detail>")``    — endpoint unreachable, returned an HTTP
      error, or returned a malformed payload. Caller should surface the
      connectivity failure verbatim rather than blaming missing config.
    """
    try:
        resp = _mcp_http_get(f"{base}/api/worldviews", timeout=10.0)
    except httpx.HTTPError as exc:
        return None, f"could not reach worldviews endpoint: {exc}"
    if resp.status_code >= 400:
        return None, (f"worldviews endpoint returned HTTP {resp.status_code}: {resp.text[:200]}")
    try:
        data = resp.json()
    except json.JSONDecodeError as exc:
        return None, f"worldviews endpoint returned non-JSON response: {exc}"
    worldviews = data.get("worldviews") if isinstance(data, dict) else None
    if not isinstance(worldviews, list):
        return None, "worldviews endpoint returned malformed payload (expected list)"
    if not worldviews:
        # Empty but well-formed — no worldviews configured. Not an error
        # reason; caller surfaces the "create one" message.
        return None, None
    first = worldviews[0]
    if not isinstance(first, dict):
        return None, "worldviews endpoint returned malformed worldview entry"
    wv_id = first.get("id")
    if isinstance(wv_id, str) and wv_id:
        return wv_id, None
    return None, "worldviews endpoint returned worldview without a valid id"


def _validate_ml_source_ref_params(body: dict[str, Any]) -> Optional[str]:
    """Validate ``feature_source_refs`` / ``label_source_ref`` in a training body.

    Returns an error string when a ref is malformed, unauthenticated, missing,
    owned by another user, or of the wrong artifact_type — else ``None``. The
    validated refs stay in ``body`` unchanged and are threaded to the trainer.
    """
    from rivus.ml_source_refs import SourceRefValidationError, validate_ml_source_refs

    feature_refs = body.get("feature_source_refs")
    label_ref = body.get("label_source_ref")
    if feature_refs is None and label_ref is None:
        return None

    if feature_refs is not None:
        if not isinstance(feature_refs, list) or not all(
            isinstance(ref, str) and ref.strip() for ref in feature_refs
        ):
            return "feature_source_refs must be a list of non-empty source-ref strings"
    if label_ref is not None and not (isinstance(label_ref, str) and label_ref.strip()):
        return "label_source_ref must be a non-empty source-ref string"

    user_id = _session_user_id().strip()
    if not user_id:
        return "User session not initialized — authenticate before passing source refs"

    try:
        validate_ml_source_refs(
            user_id=user_id,
            feature_source_refs=feature_refs,
            label_source_ref=label_ref,
        )
    except SourceRefValidationError as exc:
        return str(exc)
    return None


@_log_tool
def start_ml_training(params_json: str) -> str:
    """Enqueue an ML training job via the Rivus HTTP API.

    IMPORTANT: ALWAYS call ``get_ml_training_setup`` first. Training fails
    immediately if bar data is missing for the worldview-derived date window
    or universe — the readiness check surfaces that before the job starts.

    ``params_json`` must be an object with ``lookback_bars``, ``worldview_id``
    and ``model_backend``. Optional: ``label_type``, ``universe``,
    ``feature_source``, ``alpha_signal_ids``, ``name``.
    ``model_backend`` is required — it selects a registered architecture (see
    ``get_ml_training_setup`` → ``available_backends``: lightgbm, xgboost, tra,
    double_ensemble). There is no default; omitting it, or passing an unknown
    backend, fails loud with the valid set. Date fields are not accepted here:
    the server derives the training window from the worldview.

    ``worldview_id`` is required. Chat should pass the active worldview from
    the UI/session instead of resolving a default behind the user's back.

    ``label_type`` (optional; falls back to the worldview's ml_label_type or
    the global default) must be one of the values in
    ``get_ml_training_setup`` → ``valid_label_types``; an unknown value fails
    loud with the valid set at launch.

    Use the non-date fields from the ``suggested`` block returned by
    ``get_ml_training_setup`` -- EXCEPT ``suggested.universe``: that field is a
    bar-coverage-derived subset (e.g. only the longest-history instrument out
    of several declared), not the worldview's declared universe, and this
    launch route rejects any ``universe`` that diverges from what the
    worldview declares. Omit ``universe`` entirely; the worldview's own
    declared universe is used automatically. The date window still comes from
    the worldview.
    """
    base, base_error = _internal_api_url_or_error()
    if base_error:
        return _error_response(ErrorCode.API_UNAVAILABLE, base_error)
    assert base is not None
    try:
        body = json.loads(params_json)
    except (json.JSONDecodeError, TypeError):
        return _error_response(ErrorCode.INVALID_REQUEST, "params_json must be a JSON object")

    if not isinstance(body, dict):
        return _error_response(ErrorCode.INVALID_REQUEST, "params_json must be a JSON object")

    forbidden_dates = sorted({"start_date", "end_date", "splits"} & set(body))
    if forbidden_dates:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "ML training dates are derived from the worldview; remove unsupported "
            f"field(s): {', '.join(forbidden_dates)}",
        )

    required = ("lookback_bars", "worldview_id", "model_backend")
    missing = [k for k in required if k not in body]
    if missing:
        return _error_response(ErrorCode.INVALID_REQUEST, f"Missing required fields: {', '.join(missing)}")

    supplied_wv = body.get("worldview_id")
    if not (isinstance(supplied_wv, str) and supplied_wv.strip()):
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "worldview_id is required. Use the active worldview from the chat/session "
            "and retry ML training.",
        )

    source_ref_error = _validate_ml_source_ref_params(body)
    if source_ref_error is not None:
        return _error_response(ErrorCode.INVALID_SPEC, source_ref_error)

    try:
        resp = _mcp_http_post(
            f"{base}/api/ml/train",
            json=body,
            headers=_internal_api_auth_headers(base),
            timeout=120.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error calling ML train API: {exc}")

    if resp.status_code >= 400:
        detail = resp.text[:500]
        return _error_response(ErrorCode.API_UNAVAILABLE, f"ML train API returned {resp.status_code}: {detail}")

    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(ErrorCode.API_UNAVAILABLE, "ML train API returned non-JSON response")

    job_id = data.get("job_id")
    api_status = data.get("status")
    if not job_id:
        return _error_response(ErrorCode.API_UNAVAILABLE, "ML train API response missing job_id")

    instructions = (
        f"Job {job_id} is running ({api_status or 'unknown'}). "
        "Open ML Training to watch logs and metrics."
    )
    enriched = enrich_navigate_payload(
        {
            "component": "ml_training",
            "label": "View ML training",
            "instructions": instructions,
        }
    )
    return ok_envelope(
        {
            "component": "ml_training",
            "label": enriched.get("label", "View ML training"),
            "instructions": instructions,
            "job_id": job_id,
            "job_status": api_status or "running",
            "path": enriched.get("path", "/ml-training"),
        }
    )


@_log_tool
def list_ml_jobs(limit: int = 50) -> str:
    """List ML training jobs visible to the session user."""
    if not isinstance(limit, int) or limit < 1 or limit > 500:
        return _error_response(ErrorCode.INVALID_REQUEST, "limit must be an integer between 1 and 500")
    base, base_error = _internal_api_url_or_error()
    if base_error:
        return _error_response(ErrorCode.API_UNAVAILABLE, base_error)
    assert base is not None
    try:
        resp = _mcp_http_get(
            f"{base}/api/ml/jobs",
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error listing ML jobs: {exc}")
    if resp.status_code >= 400:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"ML jobs API returned {resp.status_code}: {resp.text[:500]}")
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(ErrorCode.API_UNAVAILABLE, "ML jobs API returned non-JSON response")
    jobs = data.get("jobs", []) if isinstance(data, dict) else []
    if not isinstance(jobs, list):
        return _error_response(ErrorCode.INVALID_REQUEST, "ML jobs API returned malformed payload")
    rows = [j for j in jobs if isinstance(j, dict)][:limit]
    return ok_envelope(
        {
            "jobs": rows,
            "count": len(jobs),
            "returned": len(rows),
            "running_count": sum(
                1 for j in jobs if isinstance(j, dict) and j.get("status") in {"queued", "running"}
            ),
        }
    )


@_log_tool
def get_ml_job(job_id: str) -> str:
    """Return detailed status, metrics, and logs for one ML training job."""
    if not job_id or not re.fullmatch(r"[A-Za-z0-9_.:-]+", job_id):
        return _error_response(ErrorCode.INVALID_REQUEST, "job_id contains unsupported characters")
    base, base_error = _internal_api_url_or_error()
    if base_error:
        return _error_response(ErrorCode.API_UNAVAILABLE, base_error)
    assert base is not None
    try:
        resp = _mcp_http_get(
            f"{base}/api/ml/jobs/{urllib.parse.quote(job_id, safe='')}",
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error reading ML job: {exc}")
    if resp.status_code >= 400:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"ML job API returned {resp.status_code}: {resp.text[:500]}")
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(ErrorCode.API_UNAVAILABLE, "ML job API returned non-JSON response")
    return ok_envelope({"job": data})


@_log_tool
def list_ml_models(limit: int = 50) -> str:
    """List trained ML models visible to the ML Training surface."""
    if not isinstance(limit, int) or limit < 1 or limit > 500:
        return _error_response(ErrorCode.INVALID_REQUEST, "limit must be an integer between 1 and 500")
    base, base_error = _internal_api_url_or_error()
    if base_error:
        return _error_response(ErrorCode.API_UNAVAILABLE, base_error)
    assert base is not None
    try:
        resp = _mcp_http_get(
            f"{base}/api/ml/models",
            params={"limit": limit},
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error listing ML models: {exc}")
    if resp.status_code >= 400:
        if resp.status_code == 404:
            try:
                detail = resp.json().get("detail")
            except json.JSONDecodeError:
                detail = None
            if detail == "No trained model artifacts found":
                return ok_envelope(
                    {
                        "models": [],
                        "count": 0,
                        "returned": 0,
                        "active_model_id": None,
                        "detail": detail,
                    }
                )
        return _error_response(ErrorCode.API_UNAVAILABLE, f"ML models API returned {resp.status_code}: {resp.text[:500]}")
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(ErrorCode.API_UNAVAILABLE, "ML models API returned non-JSON response")
    models = data.get("models", []) if isinstance(data, dict) else []
    if not isinstance(models, list):
        return _error_response(ErrorCode.INVALID_REQUEST, "ML models API returned malformed payload")
    rows = [m for m in models if isinstance(m, dict)]
    return ok_envelope(
        {
            "models": rows,
            "count": data.get("total", len(models)) if isinstance(data, dict) else len(models),
            "returned": len(rows),
            "active_model_id": next(
                (m.get("model_id") for m in rows if m.get("is_active")),
                None,
            ),
        }
    )


@_log_tool
def get_ml_model(model_id: str) -> str:
    """Return detailed metadata for one trained ML model."""
    if not model_id or not re.fullmatch(r"[A-Za-z0-9_.:-]+", model_id):
        return _error_response(ErrorCode.INVALID_REQUEST, "model_id contains unsupported characters")
    base, base_error = _internal_api_url_or_error()
    if base_error:
        return _error_response(ErrorCode.API_UNAVAILABLE, base_error)
    assert base is not None
    try:
        resp = _mcp_http_get(
            f"{base}/api/ml/models/{urllib.parse.quote(model_id, safe='')}",
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error reading ML model: {exc}")
    if resp.status_code >= 400:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"ML model API returned {resp.status_code}: {resp.text[:500]}")
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(ErrorCode.API_UNAVAILABLE, "ML model API returned non-JSON response")
    return ok_envelope({"model": data})


@_log_tool
def get_ml_diagnostics(model_id: str) -> str:
    """Return training diagnostics for one of the caller's trained ML models.

    On-demand equivalent of the /ml-diagnostics skill for remote MCP users:
    overfitting score + flags, aggregated feature-importance stability,
    per-instrument IC, and a per-fold train/val summary. Scoped to the session
    user — the diagnostics endpoint resolves the model under the caller's
    identity, so a model owned by another user returns NOT_FOUND rather than
    leaking any diagnostics.

    Args:
        model_id: The trained model version returned by ``list_ml_models`` /
            ``get_ml_model``.
    """
    if not model_id or not re.fullmatch(r"[A-Za-z0-9_.:-]+", model_id):
        return _error_response(ErrorCode.INVALID_REQUEST, "model_id contains unsupported characters")
    base, base_error = _internal_api_url_or_error()
    if base_error:
        return _error_response(ErrorCode.API_UNAVAILABLE, base_error)
    assert base is not None
    try:
        resp = _mcp_http_get(
            f"{base}/api/ml/models/{urllib.parse.quote(model_id, safe='')}/diagnostics",
            headers=_internal_api_auth_headers(base),
            timeout=60.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error reading ML diagnostics: {exc}")
    if resp.status_code == 404:
        return _error_response(
            ErrorCode.NOT_FOUND,
            f"model {model_id!r} not found for the current user (NOT_FOUND) — "
            "it does not exist or is owned by another user",
        )
    if resp.status_code >= 400:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"ML diagnostics API returned {resp.status_code}: {resp.text[:500]}")
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(ErrorCode.API_UNAVAILABLE, "ML diagnostics API returned non-JSON response")
    return ok_envelope({"diagnostics": data})


# ---------------------------------------------------------------------------
# Tool: promote_ml_model (ADR-031 §4.2 / §13.1)
# ---------------------------------------------------------------------------

_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")


def _promote_gate_metric_fields(criteria: Dict[str, Any]) -> tuple[str, ...]:
    """Metric fields to pull off model metadata — derived from the active
    criteria's ``accepted.rules``, not a hardcoded pair.

    Mirrors ``rivus.agent.dag_ml._gate_metric_fields``: whatever fields the
    active criteria's rules reference are exactly the fields extracted. This
    keeps a criteria edit (e.g. folding in a new rule) from ever silently
    under-extracting and producing a spurious INSUFFICIENT_DATA blocker for
    every promotion.
    """
    rules = (criteria.get("accepted") or {}).get("rules") or []
    return tuple(
        str(rule["field"]) for rule in rules if isinstance(rule, dict) and rule.get("field")
    )


def _model_diagnostics_metrics(
    metadata: Dict[str, Any], criteria: Dict[str, Any]
) -> Dict[str, float]:
    """Extract the gate metrics from a model's recorded diagnostics.

    Reads the ``diagnostics`` block first (the canonical recorded metrics), then
    falls back to top-level metadata for models that surface metrics inline.
    Only finite numeric values are returned so a missing metric classifies as
    "evaluating"/INSUFFICIENT_DATA rather than silently passing or failing.
    Extracts exactly the fields ``criteria``'s ``accepted.rules`` reference.
    """
    block = metadata.get("diagnostics")
    source = block if isinstance(block, dict) else metadata
    out: Dict[str, float] = {}
    for field in _promote_gate_metric_fields(criteria):
        raw = source.get(field)
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            out[field] = float(raw)
    return out


def _promote_gate_blockers(
    metrics: Dict[str, float],
    criteria: Dict[str, Any],
    model_id: str,
) -> list[Dict[str, Any]]:
    """Return the failing-gate blockers (empty list = gate passes).

    Each blocker names the exact rule (field/op/value) and the model's actual
    value, so the report is actionable. A missing metric is its own blocker.
    """
    from rivus.alpha_criteria import apply_rule

    rules = (criteria.get("accepted") or {}).get("rules") or []
    blockers: list[Dict[str, Any]] = []
    for rule in rules:
        field = rule["field"]
        op = rule["op"]
        threshold = float(rule["value"])
        actual = metrics.get(field)
        if actual is None:
            blockers.append(
                {
                    "code": "INSUFFICIENT_DATA",
                    "message": (
                        f"model {model_id!r} has no recorded {field!r} — cannot check "
                        f"gate {field} {op} {threshold}"
                    ),
                    "resolve_with": "start_ml_training",
                }
            )
            continue
        if not apply_rule(float(actual), op, threshold):
            blockers.append(
                {
                    "code": "GATE_FAILED",
                    "message": (
                        f"gate failed: {field}={actual} does not satisfy "
                        f"{field} {op} {threshold}"
                    ),
                    "resolve_with": "start_ml_training",
                }
            )
    return blockers


def _resolve_worldview_ml_criteria(worldview_id: str) -> tuple[Dict[str, Any] | None, str | None]:
    """Return the worldview's ml acceptance criteria, or the reference defaults.

    Reads ``ml_criteria`` off the worldview detail when the worldview carries an
    override; otherwise uses ``DEFAULT_ML_ACCEPTANCE_CRITERIA`` from
    ``rivus.ml_criteria``. Isolated in a helper so tests can stub the resolver.
    """
    from rivus.ml_criteria import DEFAULT_ML_ACCEPTANCE_CRITERIA

    base, base_error = _internal_api_url_or_error()
    if base_error:
        return None, base_error
    assert base is not None
    try:
        resp = _mcp_http_get(
            f"{base}/api/worldviews/{urllib.parse.quote(worldview_id, safe='')}",
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError:
        return DEFAULT_ML_ACCEPTANCE_CRITERIA, None
    if resp.status_code >= 400:
        return DEFAULT_ML_ACCEPTANCE_CRITERIA, None
    try:
        detail = resp.json()
    except json.JSONDecodeError:
        return DEFAULT_ML_ACCEPTANCE_CRITERIA, None
    override = detail.get("ml_criteria") if isinstance(detail, dict) else None
    if isinstance(override, dict) and (override.get("accepted") or {}).get("rules"):
        return override, None
    return DEFAULT_ML_ACCEPTANCE_CRITERIA, None


# Per-(user, worldview, model) promotion locks serialize the read-gate-write on a
# single metadata.json within this process. The registry storage backend's
# metadata writes are CAS-protected cross-process (rivus.ml_model_registry
# ._read_modify_write_metadata, RV-antioverfit-gate-wiring-9c72 / AC6) so a
# lost update is impossible even without this lock — but the lock still avoids
# wasted CAS-retry churn between two promote_ml_model calls racing in the same
# process. Locks live for the process lifetime; the registry dict is guarded by
# its own lock so lock creation is itself race-free.
_PROMOTE_LOCKS: Dict[str, threading.Lock] = {}
_PROMOTE_LOCKS_GUARD = threading.Lock()


def _promote_lock(user_id: str, worldview_id: str, model_id: str) -> threading.Lock:
    key = f"{user_id}\x00{worldview_id}\x00{model_id}"
    with _PROMOTE_LOCKS_GUARD:
        lock = _PROMOTE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PROMOTE_LOCKS[key] = lock
        return lock


@_log_tool
def promote_ml_model(model_id: str, worldview_id: str) -> str:
    """Promote a REGISTERED ML model into exactly one worldview (ADR-031 §13.1).

    Per-worldview only: the model version is already stored under ``worldview_id``,
    and promotion enforces that worldview's ``ml_criteria`` gates against the
    model's recorded diagnostics. On failure returns ``GATE_FAILED`` with the gate
    report as blockers. On success records lifecycle state PROMOTED + the worldview
    binding in the registry. Re-promoting an already-PROMOTED model is idempotent
    and returns the current state. The read-gate-write is serialized under a
    per-(user, worldview, model) lock so concurrent promotions cannot lose a write.
    """
    from datetime import datetime, timezone

    # MlModelState / ErrorCode are owned by rivus/mcp/contracts.py (Phase 1);
    # do not duplicate the enum here.
    from rivus.mcp.contracts import MlModelState
    from rivus.ml_model_registry import (
        lifecycle_state_for_metadata,
        read_model_metadata,
        write_promotion_state,
    )

    if not model_id or not _MODEL_ID_RE.fullmatch(model_id):
        return _error_response(ErrorCode.INVALID_REQUEST, "model_id contains unsupported characters")
    if not worldview_id or not worldview_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "worldview_id is required for per-worldview promotion")
    worldview_id = worldview_id.strip()

    user_id = _session_user_id().strip()
    if not user_id:
        return _error_response(ErrorCode.AUTH_REQUIRED, "User session not initialized — please authenticate first")

    backend = get_storage_backend()
    with _promote_lock(user_id, worldview_id, model_id):
        try:
            metadata = read_model_metadata(
                backend, user_id=user_id, worldview_id=worldview_id, model_id=model_id
            )
        except FileNotFoundError:
            return _error_response(
                ErrorCode.NOT_FOUND,
                f"model {model_id!r} not found for worldview {worldview_id!r} "
                f"(NOT_FOUND) — train and register it first",
            )

        current_state = lifecycle_state_for_metadata(metadata)
        if current_state == MlModelState.PROMOTED.value:
            return ok_envelope(
                {
                    "model_id": model_id,
                    "worldview_id": worldview_id,
                    "state": MlModelState.PROMOTED.value,
                    "idempotent": True,
                    "message": (
                        f"model {model_id!r} is already promoted in worldview {worldview_id!r}"
                    ),
                }
            )

        criteria, criteria_error = _resolve_worldview_ml_criteria(worldview_id)
        if criteria_error:
            return _error_response(ErrorCode.API_UNAVAILABLE, criteria_error)
        assert criteria is not None
        metrics = _model_diagnostics_metrics(metadata, criteria)
        blockers = _promote_gate_blockers(metrics, criteria, model_id)
        if blockers:
            return error_envelope(
                ErrorCode.GATE_FAILED,
                (
                    f"model {model_id!r} did not pass worldview {worldview_id!r} "
                    f"ml_criteria gates"
                ),
                blockers=tuple(
                    Blocker(
                        code=ErrorCode(blocker["code"]),
                        message=blocker["message"],
                        resolve_with=blocker["resolve_with"],
                    )
                    for blocker in blockers
                ),
            )

        promoted_at = datetime.now(timezone.utc).isoformat()
        write_promotion_state(
            backend,
            user_id=user_id,
            worldview_id=worldview_id,
            model_id=model_id,
            promoted_state=MlModelState.PROMOTED.value,
            promoted_at=promoted_at,
        )
    logger.info(
        "promote_ml_model: model=%s worldview=%s user=%s metrics=%s",
        model_id,
        worldview_id,
        user_id,
        metrics,
    )
    return ok_envelope(
        {
            "model_id": model_id,
            "worldview_id": worldview_id,
            "state": MlModelState.PROMOTED.value,
            "promoted_at": promoted_at,
            "metrics": metrics,
            "message": f"model {model_id!r} promoted into worldview {worldview_id!r}",
        }
    )


_ML_EXPERIMENT_ALLOWED_KEYS = frozenset(
    {
        "label_type",
        "lookback_bars",
        "universe",
        "feature_source",
        "alpha_signal_ids",
        "worldview_id",
        "model_id",
        "name",
        "hypothesis",
        "max_days",
        "alpha_pool_top_n",
        "min_train_samples",
        "lgb_n_estimators",
        "lgb_learning_rate",
        "lgb_max_depth",
        "lgb_num_leaves",
        "lgb_feature_fraction",
        "lgb_bagging_fraction",
        "lgb_lambda_l1",
        "lgb_lambda_l2",
        "n_seeds",
        "feature_selection_enabled",
        "feature_selection_top_k",
        "feature_normalization",
        "feature_normalization_clip",
        "cs_rank_normalize_features",
        "sample_weighting",
        # ADR-031 §8.2 — user-code source refs threaded into the trainer.
        "feature_source_refs",
        "label_source_ref",
    }
)


@_log_tool
def start_ml_experiment(params_json: str) -> str:
    """Start a bounded ML research experiment via the standard training worker."""
    try:
        body = json.loads(params_json)
    except (json.JSONDecodeError, TypeError):
        return _error_response(ErrorCode.INVALID_REQUEST, "params_json must be a JSON object")
    if not isinstance(body, dict):
        return _error_response(ErrorCode.INVALID_REQUEST, "params_json must be a JSON object")

    unknown = sorted(set(body) - _ML_EXPERIMENT_ALLOWED_KEYS)
    if unknown:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            "Unsupported ML experiment key(s): "
            + ", ".join(unknown)
            + ". Use bounded model/preprocessing knobs only.",
        )
    if not isinstance(body.get("hypothesis"), str) or not body.get("hypothesis", "").strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "ML experiments require a short natural-language hypothesis")

    body["experiment"] = True
    body.setdefault("name", "ML experiment")
    body.setdefault(
        "model_id", f"ml-experiment-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
    )
    return start_ml_training(json.dumps(body))


@_log_tool
def start_ml_research_campaign(
    worldview_id: str,
    target_loops: int = 5,
    max_days_per_experiment: Optional[int] = None,
    description: Optional[str] = None,
) -> str:
    """Start an autonomous ML research campaign (self-evolving experiment loop).

    The campaign runs in the agent worker: each loop proposes a hypothesis,
    launches a cheap bounded experiment, waits for completion, records a verdict,
    then proposes the next round. After all loops, the best KEEP experiment is
    relaunched as a full training run and wired into a strategy variant.

    Args:
        worldview_id: Required — the worldview the campaign operates against.
        target_loops: Number of experiment loops (1-100). Defaults to 5.
        max_days_per_experiment: Bounded experiment window in calendar days
            (positive integer). Omit (None) for unbounded experiments. Both the
            minimum and the maximum are derived server-side from the worldview's
            bar_frequency and a fixed bar budget, so a daily worldview legally
            accepts far larger values than an hourly one. A value outside that
            derived interval fails with an HTTP 400 naming the actual bound —
            pick a value from that error rather than guessing.
        description: Optional human-readable description.
    """
    if not worldview_id or not str(worldview_id).strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "worldview_id is required")
    if not isinstance(target_loops, int) or not (1 <= target_loops <= 100):
        return _error_response(ErrorCode.INVALID_REQUEST, "target_loops must be an integer between 1 and 100")
    if max_days_per_experiment is not None and (
        not isinstance(max_days_per_experiment, int) or max_days_per_experiment < 1
    ):
        return _error_response(ErrorCode.INVALID_REQUEST, "max_days_per_experiment must be a positive integer or omitted")

    owner_user_id = _session_user_id()
    if not owner_user_id:
        return _error_response(ErrorCode.AUTH_REQUIRED, "An authenticated user session is required to start an ML campaign")

    base = _shim().get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            "RIVUS_INTERNAL_API_URL is not configured; start the Rivus server "
            "or set it to the internal API base URL.",
        )

    payload: dict[str, Any] = {
        "worldview_id": worldview_id,
        "target_loops": target_loops,
        "max_days_per_experiment": max_days_per_experiment,
    }
    if description is not None:
        payload["description"] = description

    try:
        resp = _mcp_http_post(
            f"{base}/api/research/ml-campaign",
            json=payload,
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error calling ML campaign API: {exc}")

    if resp.status_code >= 400:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"ML campaign API returned {resp.status_code}: {resp.text[:500]}")

    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(ErrorCode.API_UNAVAILABLE, "ML campaign API returned non-JSON response")

    campaign_id = data.get("campaign_id")
    if not campaign_id:
        return _error_response(ErrorCode.API_UNAVAILABLE, "ML campaign API response missing campaign_id")

    instructions = (
        f"ML research campaign {campaign_id} started. Open ML Research to watch progress."
    )
    enriched = enrich_navigate_payload(
        {
            "component": "ml_training",
            "label": "Open ML Research",
            "instructions": instructions,
        }
    )
    return ok_envelope(
        {
            "component": "ml_training",
            "label": enriched.get("label", "Open ML Research"),
            "instructions": instructions,
            "path": enriched.get("path", "/ml-training?tab=campaign"),
            "campaign_id": campaign_id,
            "campaign_status": data.get("status", "running"),
        }
    )


# ---------------------------------------------------------------------------
# Tool: get_ml_training_setup
# ---------------------------------------------------------------------------


@_log_tool
def get_ml_training_setup(worldview_id: str | None = None) -> str:
    """Check bar-cache coverage and return a ready-to-use ML training config.

    ALWAYS call this before ``start_ml_training`` to verify that the bar cache
    covers the worldview-derived training window and universe. Training will
    fail immediately if bar data is missing — this call prevents that.

    Args:
        worldview_id: Optional worldview ID. When provided, the bar-coverage scan is
            SCOPED to that worldview's universe at its own ``bar_frequency`` before
            any shard is read — so ``instruments[].timeframes`` carries the worldview
            frequency, not every frequency the instrument happens to have elsewhere.
            Omitting it asks for the full catalog, which is correspondingly slower.

    Returns a JSON object with:
    - ``instruments``: list of available instruments with ``bar_start``/``bar_end``
      (scoped to the worldview universe when ``worldview_id`` is provided)
    - ``suggested``: non-date params for ``start_ml_training``; dates stay worldview-derived
    - ``available_backends``: registered model backends (``backend`` id, ``label``, and
      tunable ``hyperparameters``) selectable via ``start_ml_training``'s ``model_backend``
    - ``valid_label_types``: backend label types + UI aliases accepted by
      ``start_ml_training``'s ``label_type`` field
    - ``warnings``: list of issues that would cause training to fail
    - ``alpha_pool_available`` / ``alpha_count``: whether alpha signals can be added
    - ``compute_worker_configured``: whether the compute worker URL is set
    """
    base, base_error = _internal_api_url_or_error()
    if base_error:
        return _error_response(ErrorCode.API_UNAVAILABLE, base_error)
    assert base is not None
    params = {"worldview_id": worldview_id} if worldview_id else {}
    try:
        resp = _mcp_http_get(
            f"{base}/api/ml/training-readiness",
            params=params,
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error checking ML training readiness: {exc}")

    if resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            f"Training readiness check returned {resp.status_code}: {resp.text[:300]}",
        )

    try:
        data = resp.json()
    except json.JSONDecodeError:
        return _error_response(ErrorCode.API_UNAVAILABLE, "Training readiness endpoint returned non-JSON")

    return ok_envelope(data)


@_log_tool
def get_ml_job_logs(job_id: str, offset: int = 0, tail: int = 200) -> str:
    """Poll incremental log lines for one ML training/experiment job since ``offset``.

    Returns ``{log, next_offset, done}``. ``offset`` is a single list-index
    space across the job's whole lifecycle: while the job is live it indexes
    the in-memory log mirror the compute-worker watcher keeps in lockstep
    with the worker; once terminal it indexes the durable ``RivusJobStore``
    log list the same in-process helper (``_load_ml_job_for_read``) falls
    back to. ``done`` reflects the job's own status, not worker liveness.
    Call again with ``offset=next_offset`` from the previous response; stop
    once ``done`` is true.

    If the job's terminal full-log backfill (``_backfill_ml_full_log``)
    replaces the mirrored list with a shorter one, a caller's now-stale
    ``offset`` (past the current list length) restarts from ``0`` instead of
    returning an empty window forever — this may re-return already-seen
    lines once, but never silently loses the backfilled tail.
    """
    caller_uid = _session_user_id().strip()
    if not caller_uid:
        return _error_response(ErrorCode.AUTH_REQUIRED, "Authenticated session user is required")
    if not isinstance(job_id, str) or not job_id.strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "job_id is required")
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        return _error_response(ErrorCode.INVALID_REQUEST, "offset must be a non-negative integer")
    if not isinstance(tail, int) or isinstance(tail, bool) or tail < 1 or tail > 1000:
        return _error_response(ErrorCode.INVALID_REQUEST, "tail must be an integer between 1 and 1000")

    from rivus.server import _ML_ACTIVE_STATUSES, _load_ml_job_for_read, _ownership_check_read

    job = _load_ml_job_for_read(job_id.strip())
    if job is None or not _ownership_check_read(caller_uid, job.get("user_id")):
        return _error_response(ErrorCode.NOT_FOUND, f"ML job '{job_id}' not found")

    logs_raw = job.get("logs")
    logs: list[Any] = logs_raw if isinstance(logs_raw, list) else []
    # A terminal-state full-log backfill (_backfill_ml_full_log) can replace
    # `logs` with a shorter list than what the caller already consumed. An
    # offset past the current length is stale, not merely "caught up" — start
    # over from 0 (re-serving already-seen lines once) rather than silently
    # returning an empty window forever and losing the backfilled tail.
    read_offset = offset if offset <= len(logs) else 0
    window = logs[read_offset : read_offset + tail]
    next_offset = read_offset + len(window)
    done = job.get("status") not in _ML_ACTIVE_STATUSES

    return ok_envelope(
        {
            "log": redact_and_cap_log_tail("\n".join(str(line) for line in window)),
            "next_offset": next_offset,
            "done": done,
        }
    )


# ---------------------------------------------------------------------------
# User-defined alpha storage helpers
# ---------------------------------------------------------------------------

_USER_ALPHA_INDEX_PREFIX = "user_alpha_index"
_USER_ALPHA_CLASS_NAME = "UserAlphaFamily"
_USER_ALPHA_SOURCE_CAMPAIGN = "user_alpha"
_USER_ALPHA_SOURCE_FORMAT = "compute_module"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _index_storage_key(alpha_id: str) -> str:
    return f"{_USER_ALPHA_INDEX_PREFIX}/{alpha_id}"


def _alpha_rel_path(alpha_id: str) -> str:
    return f"alphas/a_{alpha_id}.py"


def _user_alpha_module_source(name: str, description: str, code_body: str) -> str:
    body = textwrap.indent(code_body.rstrip() or "return {}", "    ")
    safe_name = json.dumps((name or "")[:200])
    safe_description = json.dumps((description or "")[:1000])
    return (
        '"""Rivus user alpha module."""\n\n'
        f"ALPHA_NAME = {safe_name}\n"
        f"ALPHA_DESCRIPTION = {safe_description}\n\n\n"
        "def compute(context):\n"
        f"{body}\n\n\n"
        "class UserAlphaFamily:\n"
        "    def compute(self, context):\n"
        "        return compute(context)\n"
    )


def _active_user_id() -> Optional[str]:
    user_id = _session_user_id().strip()
    if not user_id:
        return None
    try:
        encode_user_id_for_pk(user_id)
    except ValueError:
        return None
    return user_id


def _user_alpha_backend(user_id: str) -> Any:
    return open_user_storage_backend(user_id)


def _get_signal_dao() -> Any:
    from rivus import server as _server

    return _server._get_signal_dao()


def _get_signal_storage_backend() -> Any:
    return get_storage_backend()


def _resolve_user_alpha_worldview_id(user_id: str) -> Optional[str]:
    return get_active_worldview_id(_user_alpha_backend(user_id))


def _persist_user_alpha_source_version(
    user_id: str,
    alpha_id: str,
    name: str,
    description: str,
    code: str,
    worldview_id: str,
) -> Dict[str, Any]:
    """Write user alpha code into the workspace and update the mutable alpha index."""
    now = _utc_now_iso()
    backend = _user_alpha_backend(user_id)
    source_code = _user_alpha_module_source(name, description, code)
    source_version = submit_user_code_version(
        user_id=user_id,
        artifact_type="alpha",
        artifact_id=alpha_id,
        source_code=source_code,
        rel_path=_alpha_rel_path(alpha_id),
        class_name=_USER_ALPHA_CLASS_NAME,
        metadata_backend=backend,
        object_backend=_get_signal_storage_backend(),
        campaign_id=_USER_ALPHA_SOURCE_CAMPAIGN,
        loop_num=0,
        worldview_id=worldview_id,
        commit_message=f"alpha: submit {alpha_id}",
        # ADR-195: an ALPHA source blob is not frequency-determined -- the
        # artifact-interface check ignores bar_frequency for this type and it is
        # not persisted, so resolving one here would only add a way to fail.
        bar_frequency=None,
    )

    alpha = {
        "alpha_id": alpha_id,
        "user_id": user_id,
        "name": (name or "")[:200],
        "description": (description or "")[:1000],
        "status": "submitted",
        "created_at": now,
        "updated_at": now,
        "worldview_id": worldview_id,
        "current_version_id": source_version.version_id,
        "source_ref": source_version.source_ref,
        "code_hash": source_version.code_hash,
        "source_object_key": source_version.object_key,
        "module_path": source_version.module_path,
        "class_name": _USER_ALPHA_CLASS_NAME,
        "source_rel_path": source_version.rel_path,
        "source_format": _USER_ALPHA_SOURCE_FORMAT,
        "git_commit": source_version.git_commit,
        "source_campaign": _USER_ALPHA_SOURCE_CAMPAIGN,
        "deleted_at": None,
    }
    backend.write(_index_storage_key(alpha_id), alpha)
    return alpha


def _save_user_alpha_index(user_id: str, alpha: Dict[str, Any]) -> None:
    alpha["updated_at"] = _utc_now_iso()
    _user_alpha_backend(user_id).write(_index_storage_key(str(alpha["alpha_id"])), alpha)


def _load_user_alpha(user_id: str, alpha_id: str) -> Optional[Dict[str, Any]]:
    """Load a single user alpha index record by id.

    Rejects ``alpha_id`` values that don't match the safe character set,
    which prevents path traversal (e.g. ``"../../../etc/passwd"``).
    Returns ``None`` when the id is invalid, absent, or tombstoned.
    """
    if not isinstance(alpha_id, str) or not _ALPHA_ID_RE.fullmatch(alpha_id):
        return None
    alpha = _user_alpha_backend(user_id).read(_index_storage_key(alpha_id))
    if not isinstance(alpha, dict) or alpha.get("deleted_at"):
        return None
    return alpha


def _load_all_user_alphas(user_id: str) -> List[Dict[str, Any]]:
    """Load active user alpha index records from durable user storage."""
    rows = _user_alpha_backend(user_id).query_prefix(_USER_ALPHA_INDEX_PREFIX)
    results: List[Dict[str, Any]] = []
    for row in rows:
        if row.get("content_type") not in (None, "json"):
            continue
        content = row.get("content")
        if isinstance(content, str):
            content = json.loads(content)
        if isinstance(content, dict) and not content.get("deleted_at"):
            results.append(content)
    return sorted(results, key=lambda a: str(a.get("created_at") or ""), reverse=True)


def _remove_user_alpha(user_id: str, alpha_id: str) -> bool:
    """Tombstone a user alpha and remove its signal row. Source versions stay immutable."""
    if not isinstance(alpha_id, str) or not _ALPHA_ID_RE.fullmatch(alpha_id):
        return False
    alpha = _load_user_alpha(user_id, alpha_id)
    if alpha is None:
        return False
    alpha["status"] = "deleted"
    alpha["deleted_at"] = _utc_now_iso()
    _save_user_alpha_index(user_id, alpha)
    worldview_id = alpha.get("worldview_id")
    if isinstance(worldview_id, str) and worldview_id:
        _get_signal_dao().delete(worldview_id, alpha_id)
    return True


def _write_user_alpha_signal_row(
    user_id: str,
    alpha: Dict[str, Any],
    metrics: Dict[str, Dict[str, Any]],
    status: str,
    validation_error: Optional[str] = None,
) -> Optional[str]:
    """Upsert the rivus-signals row for a freshly-submitted user alpha."""
    alpha_id = str(alpha["alpha_id"])
    worldview_id = str(alpha["worldview_id"])
    source_ref = str(alpha["source_ref"])
    code_hash = str(alpha["code_hash"])
    module_path = str(alpha["module_path"])
    class_name = str(alpha["class_name"])
    signal_store_path: Optional[str] = alpha.get("signal_store_path")

    row: Dict[str, Any] = {
        "id": alpha_id,
        "name": str(alpha.get("name") or alpha_id),
        "description": str(alpha.get("description") or ""),
        "strategy": alpha_id,
        "family": _USER_ALPHA_SOURCE_CAMPAIGN,
        "pool_status": "evaluating",
        "source_campaign": _USER_ALPHA_SOURCE_CAMPAIGN,
        "source_ref": source_ref,
        "source_version_id": str(alpha["current_version_id"]),
        "code_hash": code_hash,
        "module_path": module_path,
        "class_name": class_name,
        "metrics": metrics,
        "alpha_status": status,
        "validation_error": validation_error,
        "signal_store_path": signal_store_path,
        "updated_at": _utc_now_iso(),
        "user_id": user_id,
    }
    _get_signal_dao().put(row, worldview_id=worldview_id)
    return signal_store_path


# ---------------------------------------------------------------------------
# Tool: define_alpha
# ---------------------------------------------------------------------------


@_log_tool
def define_alpha(name: str, description: str, code: str) -> str:
    """Submit a user-defined alpha signal for validation and storage.

    ``code`` is the body of ``compute(context)`` — not the ``def`` line itself.
    The context exposes ``.closes(inst)``, ``.highs(inst)``, ``.lows(inst)``,
    ``.volumes(inst)``, ``.returns(inst)``, ``.instruments`` (list), and
    ``.timestamps(inst)``. The body must return
    ``{instrument_id: {feature_name: float}}``. Imports are not allowed.

    Args:
        name: Short human-readable name (truncated to 200 chars).
        description: Plain-English description (truncated to 1000 chars).
        code: Function body string (max 8 KB).
    """
    user_id = _active_user_id()
    if not user_id:
        return _error_response(ErrorCode.AUTH_REQUIRED, "User session not initialized — please authenticate first")

    if not isinstance(code, str):
        return _error_response(ErrorCode.INVALID_REQUEST, "code must be a string")
    if len(code.encode("utf-8")) > _MAX_ALPHA_CODE_BYTES:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            f"Code too large ({len(code.encode('utf-8'))} bytes); max {_MAX_ALPHA_CODE_BYTES}",
        )

    # AST validation first — fast, no container needed.
    err = _ast_validate(code)
    if err:
        return _error_response(ErrorCode.INVALID_REQUEST, f"Code validation failed: {err}")

    worldview_id = _resolve_user_alpha_worldview_id(user_id)
    if not worldview_id:
        return _error_response(
            ErrorCode.INVALID_SPEC,
            "No active worldview found — create or select a worldview before defining an alpha",
        )

    alpha_id = str(uuid.uuid4())[:8]
    try:
        alpha = _persist_user_alpha_source_version(
            user_id=user_id,
            alpha_id=alpha_id,
            name=name,
            description=description,
            code=code,
            worldview_id=worldview_id,
        )
    except ValueError as exc:
        return _error_response(ErrorCode.INVALID_REQUEST, str(exc))

    _write_user_alpha_signal_row(user_id, alpha, {}, "submitted")
    logger.info(
        "define_alpha: stored alpha_id=%s user=%s worldview_id=%s source_ref=%s",
        alpha_id,
        user_id,
        worldview_id,
        alpha["source_ref"],
    )
    return ok_envelope(
        {
            "alpha_id": alpha_id,
            "alpha_status": "submitted",
            "worldview_id": worldview_id,
            "source_ref": alpha["source_ref"],
            "source_version_id": alpha["current_version_id"],
            "code_hash": alpha["code_hash"],
            "module_path": alpha["module_path"],
            "class_name": alpha["class_name"],
            "source_rel_path": alpha["source_rel_path"],
            "git_commit": alpha["git_commit"],
            "message": (
                f"Alpha '{alpha['name']}' submitted and stored. "
                "List stored alphas with list_user_alphas."
            ),
        }
    )


# ---------------------------------------------------------------------------
# Tool: list_user_alphas
# ---------------------------------------------------------------------------


@_log_tool
def list_user_alphas() -> str:
    """List all user-defined alphas with their status and last backtest metrics."""
    user_id = _active_user_id()
    if not user_id:
        return _error_response(ErrorCode.AUTH_REQUIRED, "User session not initialized — please authenticate first")

    alphas = _load_all_user_alphas(user_id)
    summary = [
        {
            "alpha_id": a.get("alpha_id"),
            "name": a.get("name"),
            "alpha_status": a.get("status"),
            "created_at": a.get("created_at"),
            "worldview_id": a.get("worldview_id"),
            "source_ref": a.get("source_ref"),
            "source_version_id": a.get("current_version_id"),
            "code_hash": a.get("code_hash"),
            "module_path": a.get("module_path"),
            "class_name": a.get("class_name"),
            "source_rel_path": a.get("source_rel_path"),
            "git_commit": a.get("git_commit"),
        }
        for a in alphas
    ]
    return ok_envelope({"alphas": summary, "count": len(summary)})


# ---------------------------------------------------------------------------
# Tool: delete_user_alpha
# ---------------------------------------------------------------------------


@_log_tool
def delete_user_alpha(alpha_id: str) -> str:
    """Remove a user-defined alpha permanently.

    Args:
        alpha_id: ID returned by ``define_alpha``.
    """
    user_id = _active_user_id()
    if not user_id:
        return _error_response(ErrorCode.AUTH_REQUIRED, "User session not initialized — please authenticate first")

    removed = _remove_user_alpha(user_id, alpha_id)
    if not removed:
        return _error_response(ErrorCode.NOT_FOUND, f"Alpha '{alpha_id}' not found")
    return ok_envelope({"deleted": alpha_id})


# ---------------------------------------------------------------------------
# Tool: write_ml_experiment_result
# ---------------------------------------------------------------------------

_ML_EXPERIMENT_VALID_VERDICTS = frozenset({"KEEP", "DISCARD", "INSUFFICIENT_DATA"})


@_log_tool
def write_ml_experiment_result(
    campaign_id: str,
    loop_num: int,
    job_id: str,
    hypothesis: str,
    verdict: str,
    metrics_json: str,
    notes: str = "",
) -> str:
    """Record a completed ML experiment result inside an active ML campaign.

    Called by the ml-mining skill after each training-and-diagnose cycle to
    write the experiment verdict and metrics into the campaign's loop proposals
    store.  The server endpoint is the same one used by alpha campaigns — the
    ML row is distinguished by ``experiment_type="ml_campaign"`` in the payload.

    Args:
        campaign_id: Campaign ID returned by ``start_ml_research_campaign``.
        loop_num: 1-based loop number (first experiment is loop 1).
        job_id: The ML training job ID for this experiment.
        hypothesis: Short description of what was tested.
        verdict: One of "KEEP", "DISCARD", or "INSUFFICIENT_DATA".
        metrics_json: JSON object of metric name -> numeric value.
            Required keys: ``val_ic``, ``train_val_ic_gap``.
        notes: Optional free-text reasoning for the verdict.
    """
    if not campaign_id or not str(campaign_id).strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "campaign_id is required")
    if not isinstance(loop_num, int) or loop_num < 1:
        return _error_response(ErrorCode.INVALID_REQUEST, "loop_num must be a positive integer (1-based)")
    if not job_id or not str(job_id).strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "job_id is required")
    if not hypothesis or not str(hypothesis).strip():
        return _error_response(ErrorCode.INVALID_REQUEST, "hypothesis is required")
    if verdict not in _ML_EXPERIMENT_VALID_VERDICTS:
        return _error_response(
            ErrorCode.INVALID_REQUEST,
            f"verdict must be one of {sorted(_ML_EXPERIMENT_VALID_VERDICTS)}; got {verdict!r}",
        )
    try:
        metrics = json.loads(metrics_json)
    except (json.JSONDecodeError, TypeError):
        return _error_response(ErrorCode.INVALID_REQUEST, "metrics_json must be a valid JSON object")
    if not isinstance(metrics, dict):
        return _error_response(ErrorCode.INVALID_REQUEST, "metrics_json must be a JSON object, not an array or scalar")

    base = _shim().get_internal_api_url()
    if not base:
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            "RIVUS_INTERNAL_API_URL is not configured; start the Rivus server "
            "or set it to the internal API base URL.",
        )

    slug = f"ml-experiment-loop-{loop_num}"
    payload = {
        "proposals": [
            {
                "slug": slug,
                "experiment_type": "ml_campaign",
                "job_id": str(job_id),
                "hypothesis": str(hypothesis),
                "verdict": verdict,
                "metrics": metrics,
                "notes": str(notes),
                "loop_num": loop_num,
                "submitted_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
        ]
    }

    url = (
        f"{base}/api/research/autoresearch/"
        f"{urllib.parse.quote(str(campaign_id), safe='')}/"
        f"loops/{loop_num}/proposals"
    )
    try:
        resp = _mcp_http_post(
            url,
            json=payload,
            headers=_internal_api_auth_headers(base),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        return _error_response(ErrorCode.API_UNAVAILABLE, f"HTTP error writing ML experiment result: {exc}")

    if resp.status_code >= 400:
        return _error_response(
            ErrorCode.API_UNAVAILABLE,
            f"ML experiment result write returned {resp.status_code}: {resp.text[:500]}",
        )

    return ok_envelope(
        {
            "campaign_id": campaign_id,
            "loop_num": loop_num,
            "slug": slug,
            "job_id": job_id,
            "verdict": verdict,
            "message": f"ML experiment result for loop {loop_num} written to campaign {campaign_id}.",
        }
    )
