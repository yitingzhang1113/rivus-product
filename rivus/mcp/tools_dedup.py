"""Pre-submission duplicate-risk verdict for alpha drafts (Spec 010).

Owns the read-only, advisory ``dedup_alpha_context`` tool: the agent calls it
with a draft (``source``, ``description``, ``formula``, ``allowed_data``,
``worldview_id``, optional ``campaign_id``) *before* ``submit_alpha`` /
``submit_formula_alpha``, and receives a ``LOW_RISK`` / ``MEDIUM_RISK`` /
``HIGH_RISK`` / ``EXACT_DUPLICATE`` verdict plus top-k ``similar_factors``
with a labeled basis.

The tool never writes a draft, campaign, proposal, or pool entry. It reads
the worldview's alpha pool through the same assembled ``/api/alpha-pool``
payload the other alpha-pool tools read, and — for formula drafts — reuses
the existing per-campaign ``formula_hash`` semantics (Spec 010 invariant 4),
so the verdict and ``submit_formula_alpha``'s submission-time rejection
agree on exact duplicates.

Similarity bases (labeled on every factor):

* ``formula_hash`` — exact match of the canonical formula hash, the same key
  ``submit_formula_alpha`` uses for within-campaign dedup.
* ``formula_text`` — token-set Jaccard over the canonical formulas, computed
  when the pool entry's formula expression can be recovered from its source
  campaign's loop proposals.
* ``source_code`` — token-set Jaccard over the hand-authored AlphaFamily
  source bodies (the code-path draft has no formula).
* ``description_embedding`` — token-overlap similarity over the draft vs pool
  entry descriptions. v1 uses a deterministic token-overlap proxy; a real
  embedding model is the optional enhancement the spec explicitly defers.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Final, Iterable, Mapping

import httpx

from rivus.config import get_internal_api_url
from rivus.mcp.contracts import (
    ErrorCode,
    NextAction,
    error_envelope,
    ok_envelope,
)
from rivus.mcp.tools_base import (
    _log_tool,
    _mcp_http_get,
    _session_auth_headers,
)

# Pool pagination is bounded by the /api/alpha-pool page size (max 500).
_POOL_PAGE_LIMIT: Final[int] = 500
# Maximum number of similar_factors returned (spec: top-k, bounded).
_MAX_SIMILAR_FACTORS: Final[int] = 5
# A draft with any basis score at or above this is a HIGH_RISK verdict.
_HIGH_RISK_SIMILARITY: Final[float] = 0.75
# A draft with any basis score at or above this is a MEDIUM_RISK verdict.
_MEDIUM_RISK_SIMILARITY: Final[float] = 0.5
# Campaign loop-proposal scan bound for exact-hash / formula-text recovery.
# Mirrors the bounded scan the submission-time dedup check performs; a
# campaign beyond this loop count is pathological and the lookup just
# reports no match rather than scanning unboundedly.
_MAX_LOOP_SCAN: Final[int] = 512

# Field tokens are canonical-formula identifiers: $field refs, registered
# operator names, numbers, and parentheses. Splitting on non-word characters
# is intentionally coarse — similarity is advisory, not a gate.
_FORMULA_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_$]+")
_DESCRIPTION_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_]+")
_SOURCE_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_]+")


@dataclass(frozen=True)
class _SimilarFactor:
    """One pool candidate projected against the draft."""

    alpha_id: str
    similarity: float
    metric: str
    basis: str
    campaign_id: str
    pool_status: str


def _token_set(text: str, pattern: re.Pattern[str]) -> frozenset[str]:
    return frozenset(pattern.findall(text.lower()))


def _jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    union = a | b
    if not union:
        return 0.0
    return len(a & b) / len(union)


def _scored_factor(
    candidate: Mapping[str, Any],
    *,
    draft_formula_tokens: frozenset[str],
    draft_source_tokens: frozenset[str],
    draft_description_tokens: frozenset[str],
    pool_formula_text: str | None,
) -> _SimilarFactor | None:
    """Project one pool entry onto the draft, returning its strongest basis."""
    alpha_id = candidate.get("alpha_id") or candidate.get("slug") or candidate.get("name")
    if not isinstance(alpha_id, str) or not alpha_id.strip():
        return None

    pool_status = str(candidate.get("pool_status") or "unknown").strip() or "unknown"
    campaign_id = (
        candidate.get("source_campaign")
        or candidate.get("campaign_id")
        or candidate.get("campaign")
        or ""
    )
    campaign_id = str(campaign_id or "").strip()

    best_similarity = 0.0
    best_basis = ""
    best_metric = ""

    if draft_formula_tokens and pool_formula_text:
        similarity = _jaccard(draft_formula_tokens, _token_set(pool_formula_text, _FORMULA_TOKEN_RE))
        if similarity > best_similarity:
            best_similarity, best_basis, best_metric = similarity, "formula_text", "jaccard"

    if draft_source_tokens:
        pool_source = candidate.get("alpha_family_code") or candidate.get("source_code")
        if isinstance(pool_source, str) and pool_source.strip():
            similarity = _jaccard(draft_source_tokens, _token_set(pool_source, _SOURCE_TOKEN_RE))
            if similarity > best_similarity:
                best_similarity, best_basis, best_metric = similarity, "source_code", "jaccard"

    if draft_description_tokens:
        pool_description = candidate.get("description")
        if isinstance(pool_description, str) and pool_description.strip():
            similarity = _jaccard(
                draft_description_tokens,
                _token_set(pool_description, _DESCRIPTION_TOKEN_RE),
            )
            if similarity > best_similarity:
                best_similarity, best_basis, best_metric = (
                    similarity,
                    "description_embedding",
                    "jaccard",
                )

    if best_similarity <= 0.0:
        return None
    return _SimilarFactor(
        alpha_id=alpha_id.strip(),
        similarity=round(best_similarity, 4),
        metric=best_metric,
        basis=best_basis,
        campaign_id=campaign_id,
        pool_status=pool_status,
    )


def _recover_pool_formula_text(
    campaign_id: str,
    formula_hash: str,
    *,
    store: Any,
) -> str | None:
    """Recover a pool entry's canonical formula from its source campaign.

    Pool rows persist ``formula_hash`` but not the expression text; the
    expression lives on the source campaign's per-loop proposals. v1 uses this
    bounded scan to label ``formula_text`` similarity; a missing/foreign
    campaign just yields ``None`` and the entry falls back to its other bases.
    """
    if not campaign_id or not formula_hash:
        return None
    for loop_num in range(1, _MAX_LOOP_SCAN + 1):
        data = store.get_autoresearch_loop_proposals(campaign_id, loop_num)
        if not isinstance(data, dict):
            continue
        proposals = data.get("proposals", [])
        if not isinstance(proposals, list):
            continue
        for proposal in proposals:
            if not isinstance(proposal, dict):
                continue
            if proposal.get("formula_hash") != formula_hash:
                continue
            expression = proposal.get("formula_expression")
            if isinstance(expression, str) and expression.strip():
                return expression.strip()
    return None


def _fetch_pool_candidates(worldview_id: str, *, base: str) -> list[dict[str, Any]]:
    """Fetch every alpha-pool row for a worldview (bounded pagination)."""
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    cursor: str | None = None
    for _ in range(10_000):
        params: dict[str, Any] = {
            "worldview_id": worldview_id,
            "limit": _POOL_PAGE_LIMIT,
        }
        if cursor is not None:
            params["cursor"] = cursor
        resp = _mcp_http_get(
            f"{base}/api/alpha-pool",
            params=params,
            headers=_session_auth_headers(),
            timeout=30.0,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Alpha Pool API returned {resp.status_code}: {resp.text[:500]}")
        try:
            payload = resp.json()
        except json.JSONDecodeError as exc:
            raise RuntimeError("Alpha Pool API returned non-JSON response") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("Alpha Pool API returned malformed payload")
        alphas = payload.get("alphas", [])
        if not isinstance(alphas, list):
            raise RuntimeError("Alpha Pool API returned malformed payload")
        page_raw = payload.get("page")
        page = page_raw if isinstance(page_raw, dict) else {}
        for alpha in alphas:
            if not isinstance(alpha, dict):
                continue
            alpha_id = alpha.get("alpha_id") or alpha.get("slug") or alpha.get("name")
            if not isinstance(alpha_id, str) or not alpha_id.strip() or alpha_id in seen:
                continue
            seen.add(alpha_id)
            candidates.append(dict(alpha))
        next_cursor = page.get("next_cursor")
        if next_cursor is None:
            break
        cursor = str(next_cursor)
    return candidates


def _exact_hash_matches(
    candidates: Iterable[Mapping[str, Any]],
    draft_formula_hash: str,
) -> list[_SimilarFactor]:
    matches: list[_SimilarFactor] = []
    for candidate in candidates:
        if candidate.get("formula_hash") != draft_formula_hash:
            continue
        alpha_id = candidate.get("alpha_id") or candidate.get("slug") or candidate.get("name")
        if not isinstance(alpha_id, str) or not alpha_id.strip():
            continue
        matches.append(
            _SimilarFactor(
                alpha_id=alpha_id.strip(),
                similarity=1.0,
                metric="exact",
                basis="formula_hash",
                campaign_id=str(
                    candidate.get("source_campaign")
                    or candidate.get("campaign_id")
                    or candidate.get("campaign")
                    or ""
                ).strip(),
                pool_status=str(candidate.get("pool_status") or "unknown").strip() or "unknown",
            )
        )
    return matches


def _verdict(max_similarity: float, exact: bool) -> tuple[str, float]:
    if exact:
        return "EXACT_DUPLICATE", 1.0
    if max_similarity >= _HIGH_RISK_SIMILARITY:
        return "HIGH_RISK", round(max_similarity, 4)
    if max_similarity >= _MEDIUM_RISK_SIMILARITY:
        return "MEDIUM_RISK", round(max_similarity, 4)
    return "LOW_RISK", round(max_similarity, 4)


def _note_for(verdict: str, factors: list[_SimilarFactor], worldview_id: str) -> str:
    if verdict == "EXACT_DUPLICATE":
        ids = ", ".join(factor.alpha_id for factor in factors)
        return (
            f"EXACT_DUPLICATE: draft formula_hash matches existing alpha(s) "
            f"{ids} in worldview {worldview_id!r}."
        )
    if not factors:
        return f"{verdict}: no similar factors found in worldview {worldview_id!r}."
    top = factors[0]
    return (
        f"{verdict}: {top.basis} similarity {top.similarity:.2f} with "
        f"{top.pool_status} alpha {top.alpha_id!r} in worldview {worldview_id!r}."
    )


def _allowed_data_used(
    allowed_data: list[str],
    canonical_formula: str | None,
    description: str | None,
) -> list[str]:
    """Fields the draft demonstrably uses, restricted to ``allowed_data``."""
    if canonical_formula:
        used = sorted(
            {
                field
                for field in allowed_data
                if field in canonical_formula
                or (field[1:] if field.startswith("$") else field) in canonical_formula
            }
        )
        return used
    if description:
        description_lower = description.lower()
        return sorted(
            field
            for field in allowed_data
            if field in description_lower
            or (field[1:] if field.startswith("$") else field) in description_lower
        )
    return []


@_log_tool
def dedup_alpha_context(
    worldview_id: str,
    source: str = "",
    description: str = "",
    formula: str = "",
    allowed_data: "list[str] | None" = None,
    campaign_id: str = "",
) -> str:
    """Return a pre-submission duplicate-risk verdict for an alpha draft.

    Read-only and advisory: this call never writes a draft, campaign,
    proposal, or pool entry, and it never blocks a later
    ``submit_alpha``/``submit_formula_alpha`` call — a ``HIGH_RISK`` draft may
    still be submitted when the user has a reason. Resolve
    ``HIGH_RISK``/``EXACT_DUPLICATE`` drafts (rename, adjust, or abandon) with
    the user before spending compute on IS evaluation.
    """
    if not isinstance(worldview_id, str) or not worldview_id.strip():
        return error_envelope(
            ErrorCode.INVALID_SPEC,
            "worldview_id is required. Use the active worldview from the chat/session "
            "before checking an alpha draft for duplicates.",
        )
    worldview_id = worldview_id.strip()
    if not isinstance(source, str):
        source = str(source)
    if not isinstance(description, str):
        description = str(description)
    if not isinstance(formula, str):
        formula = str(formula)
    if campaign_id is not None and not isinstance(campaign_id, str):
        campaign_id = str(campaign_id)
    campaign_id = (campaign_id or "").strip()
    if isinstance(allowed_data, str):
        allowed_data = [allowed_data]
    if allowed_data is None:
        allowed_data = []
    if not isinstance(allowed_data, list) or not all(
        isinstance(item, str) for item in allowed_data
    ):
        return error_envelope(
            ErrorCode.INVALID_SPEC,
            "allowed_data must be a list of field names (e.g. [\"$close\", \"$high\"])",
        )
    if not (source.strip() or description.strip() or formula.strip()):
        return error_envelope(
            ErrorCode.INVALID_SPEC,
            "at least one of source, description, or formula is required",
        )

    canonical_formula: str | None = None
    draft_formula_hash: str | None = None
    if formula.strip():
        from flow_framework.v3.features.formula_engine import canonicalize_formula, formula_hash

        try:
            canonical_formula = canonicalize_formula(formula)
            draft_formula_hash = formula_hash(formula)
        except (ValueError, SyntaxError) as exc:
            return error_envelope(
                ErrorCode.INVALID_SPEC,
                f"formula failed validation: {exc}",
            )

    base = get_internal_api_url()
    if not base:
        return error_envelope(
            ErrorCode.WORKER_UNAVAILABLE,
            "Alpha Pool is not available right now. Please try again later.",
        )

    try:
        candidates = _fetch_pool_candidates(worldview_id, base=base)
    except (httpx.HTTPError, RuntimeError) as exc:
        return error_envelope(
            ErrorCode.WORKER_UNAVAILABLE,
            f"Error reading Alpha Pool: {exc}",
        )

    exact_factors: list[_SimilarFactor] = []
    if draft_formula_hash:
        exact_factors = _exact_hash_matches(candidates, draft_formula_hash)
        if not exact_factors and campaign_id:
            from rivus.agent.formula_proposal_dedup import find_duplicate_formula_hash
            from rivus.mcp.tools_research import _research_job_store

            store = _research_job_store()
            try:
                duplicate_alpha_id = find_duplicate_formula_hash(
                    campaign_id,
                    draft_formula_hash,
                    max_loop_num=_MAX_LOOP_SCAN,
                )
            except Exception:  # noqa: BLE001 - campaign-store reads are best-effort
                duplicate_alpha_id = None
            if duplicate_alpha_id is not None:
                exact_factors.append(
                    _SimilarFactor(
                        alpha_id=duplicate_alpha_id,
                        similarity=1.0,
                        metric="exact",
                        basis="formula_hash",
                        campaign_id=campaign_id,
                        pool_status="submitted",
                    )
                )

    if exact_factors:
        verdict, risk = "EXACT_DUPLICATE", 1.0
        factors = exact_factors[:_MAX_SIMILAR_FACTORS]
    else:
        draft_formula_tokens = (
            _token_set(canonical_formula, _FORMULA_TOKEN_RE) if canonical_formula else frozenset()
        )
        draft_source_tokens = (
            _token_set(source, _SOURCE_TOKEN_RE) if source.strip() else frozenset()
        )
        draft_description_tokens = (
            _token_set(description, _DESCRIPTION_TOKEN_RE) if description.strip() else frozenset()
        )

        # The campaign proposal store is only needed to recover a pool entry's
        # formula expression for formula_text similarity. Skip constructing it
        # (boto3 backend) when no candidate can trigger a recovery — the tool
        # stays a pure pool read for description/source-only drafts.
        from rivus.mcp.tools_research import _research_job_store

        needs_formula_recovery = any(
            isinstance(candidate.get("formula_hash"), str) and candidate.get("formula_hash")
            for candidate in candidates
        )
        store = _research_job_store() if needs_formula_recovery else None
        formula_text_cache: dict[str, str | None] = {}
        scored: list[_SimilarFactor] = []
        for candidate in candidates:
            pool_formula_hash = candidate.get("formula_hash")
            pool_formula_text: str | None = None
            if store is not None and isinstance(pool_formula_hash, str) and pool_formula_hash:
                source_campaign = str(
                    candidate.get("source_campaign")
                    or candidate.get("campaign_id")
                    or candidate.get("campaign")
                    or ""
                ).strip()
                if source_campaign not in formula_text_cache:
                    formula_text_cache[source_campaign] = _recover_pool_formula_text(
                        source_campaign,
                        pool_formula_hash,
                        store=store,
                    )
                pool_formula_text = formula_text_cache[source_campaign]
            factor = _scored_factor(
                candidate,
                draft_formula_tokens=draft_formula_tokens,
                draft_source_tokens=draft_source_tokens,
                draft_description_tokens=draft_description_tokens,
                pool_formula_text=pool_formula_text,
            )
            if factor is not None:
                scored.append(factor)

        scored.sort(key=lambda factor: factor.similarity, reverse=True)
        factors = scored[:_MAX_SIMILAR_FACTORS]
        max_similarity = factors[0].similarity if factors else 0.0
        verdict, risk = _verdict(max_similarity, exact=False)

    return ok_envelope(
        {
            "verdict": verdict,
            "draft_duplicate_risk": risk,
            "similar_factors": [
                {
                    "alpha_id": factor.alpha_id,
                    "similarity": factor.similarity,
                    "metric": factor.metric,
                    "basis": factor.basis,
                    "campaign_id": factor.campaign_id,
                    "pool_status": factor.pool_status,
                }
                for factor in factors
            ],
            "allowed_data_used": _allowed_data_used(
                [item for item in allowed_data],
                canonical_formula,
                description if description.strip() else None,
            ),
            "note": _note_for(verdict, factors, worldview_id),
        },
        next_actions=(
            (
                NextAction(
                    tool="submit_formula_alpha",
                    args_template={"campaign_id": campaign_id, "formula": formula},
                    when="proceed only after the user resolves HIGH_RISK/EXACT_DUPLICATE",
                ),
            )
            if campaign_id and formula.strip()
            else ()
        ),
    )
