"""Read-only adapter from the existing synthetic BIF page to the BBA contract."""
from __future__ import annotations

import hashlib
import re

from intelligence.bif_screening import build_screening, validate_screening

DEFAULT_PORTFOLIO_POLICY = {
    "available_direct_spend_minor": 0,
    "available_loss_minor": 0,
    "max_supplier_loss_minor": 1,
    "max_products": 1,
    "max_per_supplier": 1,
    "max_per_category": 1,
    "min_score_bps": 1,
}


def _category_ref(candidate) -> str:
    categories = list(candidate.categories)
    if not categories:
        return "unknown-category"
    digest = hashlib.sha256("\n".join(sorted(categories)).encode("utf-8")).hexdigest()
    return "category-" + digest[:32]


def build_run_input(
    filter_result,
    candidates,
    *,
    run_id: str,
    portfolio_policy: dict | None = None,
    screening_by_id: dict | None = None,
) -> dict:
    """Bind one BIF-filtered page to BBA without inventing commercial evidence.

    BIF's current implementation is synthetic-only. The adapter rejects any
    different mode, duplicate identity, stale/mismatched page digest, or page
    that does not exactly cover the filter's shortlist. Every v2 candidate
    carries a validated insufficiency gate; it never receives a synthetic score.
    """
    if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", run_id):
        raise ValueError("Invalid BBA run ID.")
    if not callable(getattr(filter_result, "summary", None)):
        raise ValueError("BIF filter result required.")
    summary = filter_result.summary()
    if (
        summary.get("schema") != "bakata-bif-filter-v1"
        or summary.get("mode") != "synthetic"
        or summary.get("commercial_authorized") is not False
        or summary.get("coverage_verified") is not False
        or summary.get("provider_queries") != 0
    ):
        raise ValueError("Only bounded synthetic BIF pages are accepted.")
    if not isinstance(candidates, (tuple, list)) or len(candidates) > 100:
        raise ValueError("Bounded BIF candidate page required.")
    by_id = {}
    for candidate in candidates:
        candidate_id = getattr(candidate, "candidate_id", None)
        if not isinstance(candidate_id, str) or candidate_id in by_id:
            raise ValueError("Invalid or duplicate BIF candidate identity.")
        by_id[candidate_id] = candidate
    if not isinstance(summary.get("shortlist"), list) or set(summary["shortlist"]) - set(by_id):
        raise ValueError("BIF shortlist is outside its candidate page.")
    if screening_by_id is None:
        screening_by_id = {
            candidate_id: build_screening(candidate_id=candidate_id)
            for candidate_id in summary["shortlist"]
        }
    if (type(screening_by_id) is not dict
            or set(screening_by_id) != set(summary["shortlist"])):
        raise ValueError("BIF screening must exactly cover the shortlist.")

    decisions = {
        decision.candidate_id: decision for decision in filter_result.decisions
    }
    rows = []
    for candidate_id in summary["shortlist"]:
        candidate = by_id[candidate_id]
        decision = decisions.get(candidate_id)
        if (
            decision is None
            or decision.state != "shortlisted"
            or decision.source_digest != candidate.source_digest
            or decision.page_sha256 != candidate.page_sha256
            or decision.stock_reported != candidate.stock_reported
            or tuple(decision.evidence_flags) != tuple(candidate.quality_flags)
        ):
            raise ValueError("BIF candidate and filter evidence do not match.")
        if (
            not isinstance(candidate.source_digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", candidate.source_digest)
            or not isinstance(candidate.page_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", candidate.page_sha256)
            or not isinstance(candidate.title, str)
        ):
            raise ValueError("BIF candidate provenance is invalid.")
        screening = validate_screening(
            screening_by_id[candidate_id], candidate_id=candidate_id
        )
        rows.append({
            "candidate_id": candidate_id,
            "portfolio_ref": "bif-" + hashlib.sha256(candidate_id.encode()).hexdigest()[:32],
            "title": candidate.title[:200],
            "source_digest": candidate.source_digest,
            "page_sha256": candidate.page_sha256,
            "quality_flags": list(candidate.quality_flags),
            "stock_reported": candidate.stock_reported,
            "score_bps": None,
            "score_ref": None,
            "screening": screening,
            "supplier_ref": "unknown-supplier",
            "category_ref": _category_ref(candidate),
            "campaign": None,
            "evidence_domains": {
                "market": {"status": "missing", "refs": [], "facts": {}},
                "supplier": {"status": "missing", "refs": [], "facts": {}},
                "fulfillment": {"status": "missing", "refs": [], "facts": {}},
                "customer_policy": {"status": "missing", "refs": [], "facts": {}},
            },
        })
    return {
        "schema": "bakata-bba-run-v2",
        "run_id": run_id,
        "bif_filter": summary,
        "candidates": rows,
        "policy_ref": "bif-" + summary["policy_digest"][:32],
        "portfolio_policy": (
            DEFAULT_PORTFOLIO_POLICY.copy()
            if portfolio_policy is None else portfolio_policy
        ),
    }
