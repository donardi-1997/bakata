"""Deterministic learning profile from reconciled experiment reviews.

Aggregates comparisons already computed by ``experiment_learning``. It never
changes policy weights, scores or commercial authorization.
"""
from fractions import Fraction
import hashlib
import json
import re

SCHEMA = "bakata-learning-profile-v1"
POLICY_SCHEMA = "bakata-learning-policy-v1"
ATTRIBUTIONS = ("volume", "outcome_mix", "revenue_and_non_ad_cost", "advertising", "fixed_cost")
RATES = ("retained", "failed_delivery", "returned")
DEFAULT_POLICY = {"schema": POLICY_SCHEMA, "version": "learning-2026-12-09-v1",
                  "min_samples": 3, "alignment_tolerance_bps": 500, "max_samples": 100}
POLICY_FIELDS = ("schema", "version", "min_samples", "alignment_tolerance_bps", "max_samples")
REF = re.compile(r"[A-Za-z0-9._:-]{1,128}")
COMPARISON = ("planned_orders", "actual_orders", "planned_base_net_minor", "actual_net_minor",
              "net_error_minor", "net_error_attribution_minor", "actual_cpa_minor",
              "cpa_error_minor", "outcome_rate_errors", "below_planned_stress",
              "realized_loss_cap_exceeded")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def policy(data=DEFAULT_POLICY):
    if not isinstance(data, dict) or set(data) != set(POLICY_FIELDS) or data.get("schema") != POLICY_SCHEMA:
        raise ValueError("Unexpected learning policy")
    if (not isinstance(data["version"], str) or REF.fullmatch(data["version"]) is None
            or type(data["min_samples"]) is not int or not 1 <= data["min_samples"] <= 100
            or type(data["alignment_tolerance_bps"]) is not int
            or not 0 <= data["alignment_tolerance_bps"] <= 10000
            or type(data["max_samples"]) is not int or not 1 <= data["max_samples"] <= 1000):
        raise ValueError("Invalid learning policy")
    return data


def rational(value):
    """Parse the exact rational representation used by experiment reviews."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"numerator", "denominator"}:
        raise ValueError("Invalid rational")
    numerator, denominator = value["numerator"], value["denominator"]
    if type(numerator) is not int or type(denominator) is not int or denominator <= 0:
        raise ValueError("Invalid rational")
    return Fraction(numerator, denominator)


def as_rational(value):
    if value is None:
        return None
    value = Fraction(value)
    return {"numerator": value.numerator, "denominator": value.denominator}


def observation(review):
    """Compact evidence from one reconciled experiment review."""
    if not isinstance(review, dict) or review.get("status") != "reconciled-for-review":
        raise ValueError("Reconciled experiment review required")
    reference = review.get("experiment_ref")
    if not isinstance(reference, str) or REF.fullmatch(reference) is None:
        raise ValueError("Experiment reference required")
    comparison = review.get("comparison")
    if not isinstance(comparison, dict) or any(key not in comparison for key in COMPARISON):
        raise ValueError("Incomplete experiment comparison")
    for key in COMPARISON[:5]:
        if type(comparison[key]) is not int:
            raise ValueError("Invalid experiment comparison")
    attribution = comparison["net_error_attribution_minor"]
    if not isinstance(attribution, dict) or set(attribution) != set(ATTRIBUTIONS):
        raise ValueError("Unexpected profit attribution")
    rates = comparison["outcome_rate_errors"]
    if not isinstance(rates, dict) or set(rates) != set(RATES):
        raise ValueError("Unexpected outcome rate errors")
    if (type(comparison["below_planned_stress"]) is not bool
            or type(comparison["realized_loss_cap_exceeded"]) is not bool):
        raise ValueError("Explicit boolean comparisons required")
    planned = comparison["planned_base_net_minor"]
    return {"experiment_ref": reference,
            "net_error_bps": (None if planned == 0
                              else Fraction(comparison["net_error_minor"]*10000, abs(planned))),
            "attribution": {key: rational(attribution[key]) for key in ATTRIBUTIONS},
            "cpa_error_minor": rational(comparison["cpa_error_minor"]),
            "rate_errors": {key: rational(rates[key]) for key in RATES},
            "below_planned_stress": comparison["below_planned_stress"],
            "loss_cap_exceeded": comparison["realized_loss_cap_exceeded"]}


def _median(values):
    values = sorted(value for value in values if value is not None)
    if not values:
        return None
    middle = len(values)//2
    return values[middle] if len(values) % 2 else (values[middle-1]+values[middle])/2


def _total(values):
    present = [value for value in values if value is not None]
    return sum(present, Fraction(0)) if present else None


def profile(reviews, policy_value=DEFAULT_POLICY):
    """Describe error patterns; never tune the policy automatically."""
    reviewed = policy(policy_value)
    if not isinstance(reviews, (list, tuple)) or len(reviews) > reviewed["max_samples"]:
        raise ValueError("Bounded experiment reviews required")
    observations = [observation(review) for review in reviews]
    if len({item["experiment_ref"] for item in observations}) != len(observations):
        raise ValueError("Duplicate experiment reference")
    count = len(observations)
    tolerance = reviewed["alignment_tolerance_bps"]
    net = _median([item["net_error_bps"] for item in observations])
    cpa = _median([item["cpa_error_minor"] for item in observations])
    rates = {key: _median([item["rate_errors"][key] for item in observations]) for key in RATES}
    attribution = {key: _total([item["attribution"][key] for item in observations])
                   for key in ATTRIBUTIONS}
    signals = []
    if count >= reviewed["min_samples"]:
        if net is not None and abs(net) > tolerance:
            signals.append("net-error-outside-tolerance")
        if attribution["advertising"] is not None and attribution["advertising"] < 0:
            signals.append("advertising-overrun")
        if rates["returned"] is not None and rates["returned"] > 0:
            signals.append("return-rate-underestimated")
        if any(item["below_planned_stress"] for item in observations):
            signals.append("stress-plan-breached")
        if any(item["loss_cap_exceeded"] for item in observations):
            signals.append("loss-cap-breached")
    return {"schema": SCHEMA, "policy_version": reviewed["version"],
            "policy_sha256": digest(reviewed), "samples": count,
            "state": ("insufficient-evidence" if count < reviewed["min_samples"] else "review"),
            "median_net_error_bps": as_rational(net),
            "attribution_totals": {key: as_rational(value) for key, value in attribution.items()},
            "median_cpa_error_minor": as_rational(cpa),
            "median_rate_errors": {key: as_rational(value) for key, value in rates.items()},
            "signals": sorted(signals),
            "auto_policy_change": False, "weights_changed": False,
            "commercial_authorized": False}
