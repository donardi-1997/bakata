"""Offline BIF-06B preparation for a local observed research snapshot.

A caller must supply the current owner-side snapshot and reviewed assumptions.
This contract checks structure, exact observation binding and time, not the
authenticity of operator attestations or whether the snapshot remains latest.
No storage, network, dispatch, scoring decision or commercial authorization.
"""
from datetime import datetime, timezone
import re
import json

from .economics_contract import COST_FIELDS
from .observed_market import validate, digest
from .scoring import UnitEconomics, MAX_MINOR

SCHEMA = "bakata-observed-cost-review-v1"
FIELDS = ("sale_price_minor", *COST_FIELDS)
REF = re.compile(r"[A-Za-z0-9._-]{1,128}")
REVIEW_FIELDS = {
    "schema", "identity", "observed_at", "observation_digest",
    "currency", "variant_ref", "variant_evidence_ref", "reviewer_ref",
    "review_ref", "reviewed_at", "valid_until", "inputs",
}
MAX_REVIEW_AGE = 86400


def _ref(value):
    if type(value) is not str or not REF.fullmatch(value):
        raise ValueError("Explicit bounded review reference required")


def prepare(snapshot, review, *, now):
    """Recompute economics only from separately reviewed, explicit inputs.

    Reuse the local snapshot validator (including exact PHP identity and byte
    digest, 24-hour observation age and positive stock). Review references are
    operator attestations, not signatures; do not publish this output as facts.
    """
    if type(now) is not int or not 0 < now < 4102444800:
        raise ValueError("Explicit UTC epoch required")
    validate(snapshot, now)
    if type(review) is not dict or set(review) != REVIEW_FIELDS or review["schema"] != SCHEMA:
        raise ValueError("Cost review contract")
    for key in ("identity", "observed_at", "observation_digest"):
        if review[key] != snapshot[key]:
            raise ValueError("Cost review belongs to a different observation")
    if review["currency"] != "COP":
        raise ValueError("Explicit COP minor units required")
    for key in ("variant_ref", "variant_evidence_ref", "reviewer_ref", "review_ref"):
        _ref(review[key])
    reviewed, until = review["reviewed_at"], review["valid_until"]
    observed = int(datetime.fromisoformat(snapshot["observed_at"].replace("Z", "+00:00")).timestamp())
    if (type(reviewed) is not int or type(until) is not int
            or not observed <= reviewed <= now < until < 4102444800
            or until - reviewed > MAX_REVIEW_AGE
            or now >= observed + MAX_REVIEW_AGE):
        raise ValueError("Expired, future or unbounded review")
    inputs = review["inputs"]
    if type(inputs) is not dict or set(inputs) != set(FIELDS):
        raise ValueError("Explicit economic inputs required")
    values = {}
    for key in FIELDS:
        item = inputs[key]
        if type(item) is not dict or set(item) != {"value", "evidence_ref"}:
            raise ValueError("Input evidence shape")
        value, evidence = item["value"], item["evidence_ref"]
        if value is None:
            if evidence is not None:
                raise ValueError("Unknown input cannot claim reviewed evidence")
        else:
            cap = 10000 if key == "variable_deduction_bps" else MAX_MINOR
            lower = 1 if key == "sale_price_minor" else 0
            if type(value) is not int or not lower <= value <= cap:
                raise ValueError("Invalid economic input")
            _ref(evidence)
        values[key] = value
    missing = [key for key in FIELDS if values[key] is None]
    economics = UnitEconomics(
        ("observed:dropify", snapshot["identity"], snapshot["observed_at"] + ":" + snapshot["observation_digest"]),
        review["review_ref"], datetime.fromtimestamp(reviewed, timezone.utc),
        "COP", *(values[key] for key in FIELDS))
    contribution = economics.contribution_minor
    margin = economics.margin_pct
    # Do not turn an unprofitable unit into an apparent zero-cost opportunity.
    ceiling = contribution if contribution is not None and contribution > 0 else None
    result = {
        "schema": "bakata-observed-economics-preparation-v1",
        "identity": snapshot["identity"], "observed_at": snapshot["observed_at"],
        "observation_digest": snapshot["observation_digest"],
        "request_id": snapshot["request_id"], "prepared_at": now,
        "review_sha256": digest(json.dumps(review, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)),
        "reviewed_at": reviewed, "valid_until": min(until, observed + MAX_REVIEW_AGE),
        "currency": "COP", "unit": "minor-100-per-peso",
        "variant_ref": review["variant_ref"],
        "missing_inputs": missing,
        "status": ("incomplete" if missing else "nonpositive-contribution"
                   if contribution <= 0 else "scenario-prepared"),
        "contribution_minor": contribution,
        "margin_pct": str(margin) if margin is not None else None,
        "unit_break_even_ad_cost_minor": ceiling,
        "cost_evidence_authenticated": False, "variant_verified": False,
        "latest_observation_verified": False, "market_equivalence_verified": False,
        "forecast_validated": False, "score": None,
        "eligible_for_test": False, "commercial_authorized": False,
        "spend_authorized": False, "dispatch_authorized": False,
    }
    return result
