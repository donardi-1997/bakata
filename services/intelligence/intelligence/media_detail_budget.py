"""Fail-closed detail budget gate for media capture (contract v3 §7).

`details_per_window` is zero unless a written media authorization is present,
current and bound by digest to the server-side census policy that already
exists. This module never calls a provider and never creates a policy.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re

POLICY_SCHEMA = "bakata-media-detail-policy-v1"
CENSUS_SCHEMA = "bakata-real-census-policy-v2"
POLICY_FIELDS = {"schema", "approved", "supplier_store_id", "details_total",
                 "details_per_day", "details_per_window", "valid_until",
                 "approval_ref", "census_policy_digest"}
MAX_DETAILS_PER_WINDOW = 10


def canonical_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def policy_digest(policy) -> str:
    return hashlib.sha256(canonical_json(policy).encode("utf-8")).hexdigest()


def _non_negative_int(value) -> bool:
    return type(value) is int and value >= 0


def details_per_window(policy, census_policy, *, now: int,
                       charged_day: int = 0, charged_total: int = 0,
                       charged_details_total: int = 0, pages_count: int = 0,
                       expected_digest: str | None = None) -> int:
    """Authorized details for this window, or 0 on any missing/invalid input.

    The census policy is the existing server-side authorization: its approval,
    validity, digest and per-day/total budget bound the shared quota. Anything
    absent, expired or digest-mismatched fails closed to zero calls.
    """
    try:
        if type(now) is not int:
            return 0
        if not isinstance(policy, dict) or set(policy) != POLICY_FIELDS:
            return 0
        if policy.get("schema") != POLICY_SCHEMA or policy.get("approved") is not True:
            return 0
        digest = policy_digest(policy)
        if expected_digest is not None:
            if not isinstance(expected_digest, str) or not hmac.compare_digest(digest, expected_digest):
                return 0
        supplier = policy.get("supplier_store_id")
        if not isinstance(supplier, str) or not re.fullmatch(r"[1-9][0-9]{0,9}", supplier):
            return 0
        if not isinstance(policy.get("approval_ref"), str) \
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", policy["approval_ref"]):
            return 0
        for key in ("details_total", "details_per_day", "details_per_window", "valid_until"):
            if not _non_negative_int(policy.get(key)):
                return 0
        if not now < policy["valid_until"]:
            return 0
        if not 0 <= policy["details_per_window"] <= MAX_DETAILS_PER_WINDOW:
            return 0
        if not isinstance(census_policy, dict) or census_policy.get("approved") is not True:
            return 0
        if census_policy.get("schema") != CENSUS_SCHEMA:
            return 0
        if not _non_negative_int(census_policy.get("valid_until")) or not now < census_policy["valid_until"]:
            return 0
        if not hmac.compare_digest(policy.get("census_policy_digest", ""), policy_digest(census_policy)):
            return 0
        if str(census_policy.get("store")) != supplier:
            return 0
        max_day = census_policy.get("max_requests_per_day")
        max_total = census_policy.get("total_request_budget")
        if not _non_negative_int(max_day) or not _non_negative_int(max_total):
            return 0
        if not all(_non_negative_int(value)
                   for value in (charged_day, charged_total, charged_details_total, pages_count)):
            return 0
        if pages_count > census_policy.get("pages_per_window", 0):
            return 0
        # Census pages reserve first; detail uses only the remainder (§7.4).
        request_available = min(
            max_total - charged_total,
            max_day - charged_day,
            policy["details_per_day"],
            policy["details_total"] - charged_details_total,
        )
        return max(0, min(policy["details_per_window"], request_available - pages_count,
                          MAX_DETAILS_PER_WINDOW))
    except Exception:
        return 0


def capture_authorized(products, fetch, policy, census_policy, *, now: int,
                       charged_day: int = 0, charged_total: int = 0,
                       charged_details_total: int = 0,
                       expected_digest: str | None = None,
                       known=None):
    """End-to-end gate: zero calls unless the written authorization is current."""
    from .media_references import capture_details

    limit = details_per_window(
        policy, census_policy, now=now, charged_day=charged_day,
        charged_total=charged_total, charged_details_total=charged_details_total,
        expected_digest=expected_digest)
    return capture_details(products, fetch, details_per_window=limit, known=known)
