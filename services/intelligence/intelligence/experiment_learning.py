"""Offline prospective experiment review; no automatic calibration or score writes."""
import argparse
from datetime import date, timedelta
from fractions import Fraction
import hashlib
import json
import re
import sys

from .campaign_economics import BPS, MAX_MINOR, MAX_ORDERS, report as campaign_report
from .references import ref

VERSION = "experiment-learning-v1"
MAX_INPUT = 524288
MAX_EXPERIMENTS = 100
MAX_TOTAL = MAX_MINOR * MAX_ORDERS


def fields(value, names):
    if not isinstance(value, dict) or set(value) != set(names):
        raise ValueError("Unexpected or missing experiment fields")


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("Invalid bounded integer")


def day(value):
    if not isinstance(value, str):
        raise ValueError("Expected canonical date")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value or not 2000 <= parsed.year <= 2099:
        raise ValueError("Expected canonical bounded date")
    return parsed


def rational(value):
    if value is None:
        return None
    value = Fraction(value)
    return {"numerator": value.numerator, "denominator": value.denominator}


def baseline_digest(baseline):
    """Canonical SHA-256 consistency reference; not a signature or trusted timestamp."""
    return hashlib.sha256(json.dumps(baseline, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, allow_nan=False).encode("ascii")).hexdigest()


def review(raw, as_of, maturity_days):
    fields(raw, ("baseline", "baseline_sha256", "actual"))
    b = raw["baseline"]
    fields(b, ("experiment_ref", "product_ref", "attribution_ref", "frozen_on",
               "starts_on", "ends_on", "campaign"))
    for key in ("experiment_ref", "product_ref", "attribution_ref"):
        ref(b[key])
    frozen, start, end = (day(b[key]) for key in ("frozen_on", "starts_on", "ends_on"))
    if not frozen < start < end or end-start > timedelta(days=90) or frozen > as_of:
        raise ValueError("Baseline must precede a bounded experiment window")
    sha = raw["baseline_sha256"]
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ValueError("Invalid baseline digest")
    campaign = campaign_report(b["campaign"])
    if baseline_digest(b) != sha:
        raise ValueError("Baseline digest mismatch")
    result = {key: b[key] for key in ("experiment_ref", "product_ref", "attribution_ref",
                                     "frozen_on", "starts_on", "ends_on")}
    result.update(baseline_sha256=sha, assumption_ref=campaign["assumption_ref"],
                  mature_on=(end+timedelta(days=maturity_days)).isoformat())
    if raw["actual"] is None:
        return {**result, "status": "awaiting-maturity" if as_of < end+timedelta(days=maturity_days)
                else "missing-outcome", "actual": None, "comparison": None}, None

    a = raw["actual"]
    fields(a, ("evidence_ref", "recorded_on", "reconciled", "placed_orders", "retained_orders",
               "failed_delivery_orders", "returned_orders", "retained_revenue_minor",
               "retained_cost_minor", "failed_delivery_loss_minor", "return_loss_minor",
               "ad_spend_minor", "fixed_test_cost_minor"))
    ref(a["evidence_ref"])
    recorded = day(a["recorded_on"])
    if a["reconciled"] is not True or not end+timedelta(days=maturity_days) <= recorded <= as_of:
        raise ValueError("Actuals must be reconciled, mature and available as of review")
    n = a["placed_orders"]
    integer(n, 0, MAX_ORDERS)
    counts = [a[key] for key in ("retained_orders", "failed_delivery_orders", "returned_orders")]
    for count in counts:
        integer(count, 0, n)
    if sum(counts) != n:
        raise ValueError("All placed orders require exclusive terminal outcomes")
    money = ("retained_revenue_minor", "retained_cost_minor", "failed_delivery_loss_minor",
             "return_loss_minor", "ad_spend_minor", "fixed_test_cost_minor")
    for key in money:
        integer(a[key], 0, MAX_TOTAL)
    for count, keys in zip(counts, (money[:2], money[2:3], money[3:4])):
        if not count and any(a[key] for key in keys):
            raise ValueError("Outcome-specific amounts require matching orders")

    cost, plan = campaign["costs"], campaign["plan"]
    units = (cost["sale_price_minor"]-cost["retained_cost_minor"],
             -cost["failed_delivery_loss_minor"], -cost["return_loss_minor"])
    base, stress = (campaign["scenarios"][name] for name in ("base", "stress"))
    planned = Fraction(base["expected_net_test_numerator"], BPS)
    stress_planned = Fraction(stress["expected_net_test_numerator"], BPS)
    actual_pre_ad = a[money[0]]-sum(a[key] for key in money[1:4])
    actual_net = actual_pre_ad-a["ad_spend_minor"]-a["fixed_test_cost_minor"]
    planned_pre_ad_per_order = Fraction(base["expected_pre_ad_per_placed_order_numerator"], BPS)
    expected_at_actual_volume = n*(planned_pre_ad_per_order-plan["ad_cpa_minor"])-plan["fixed_test_cost_minor"]
    actual_mix_at_planned_costs = sum(c*u for c, u in zip(counts, units))
    bridge = {
        "volume": expected_at_actual_volume-planned,
        "outcome_mix": actual_mix_at_planned_costs-n*planned_pre_ad_per_order,
        "revenue_and_non_ad_cost": actual_pre_ad-actual_mix_at_planned_costs,
        "advertising": n*plan["ad_cpa_minor"]-a["ad_spend_minor"],
        "fixed_cost": plan["fixed_test_cost_minor"]-a["fixed_test_cost_minor"],
    }
    delta = actual_net-planned
    if sum(bridge.values()) != delta:
        raise ValueError("Profit reconciliation failed")
    rate_errors = {}
    for name, count in zip(("retained", "failed_delivery", "returned"), counts):
        rate_errors[name] = Fraction(count, n)-Fraction(base["mix"][name+"_bps"], BPS) if n else None
    cpa = Fraction(a["ad_spend_minor"], n) if n else None
    compare = {
        "planned_orders": plan["placed_orders"], "actual_orders": n,
        "planned_base_net_minor": rational(planned), "planned_stress_net_minor": rational(stress_planned),
        "actual_net_minor": actual_net, "net_error_minor": rational(delta),
        "net_error_attribution_minor": {k: rational(v) for k, v in bridge.items()},
        "actual_cpa_minor": rational(cpa),
        "cpa_error_minor": rational(cpa-plan["ad_cpa_minor"] if cpa is not None else None),
        "outcome_rate_errors": {k: rational(v) for k,v in rate_errors.items()},
        "below_planned_stress": actual_net < stress_planned,
        "realized_loss_cap_exceeded": -actual_net > plan["max_loss_minor"],
        "actual_volume_matches_plan": n == plan["placed_orders"],
        "zero_order_ad_spend_minor": a["ad_spend_minor"] if n == 0 else 0,
    }
    return {**result, "status": "reconciled-for-review", "actual": a.copy(), "comparison": compare}, delta


def report(data):
    fields(data, ("currency", "as_of", "policy_ref", "maturity_days", "min_completed", "experiments"))
    if data["currency"] != "COP":
        raise ValueError("Only COP minor units supported")
    as_of = day(data["as_of"])
    ref(data["policy_ref"])
    maturity, minimum = data["maturity_days"], data["min_completed"]
    integer(maturity, 1, 90)
    integer(minimum, 2, MAX_EXPERIMENTS)
    raw = data["experiments"]
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_EXPERIMENTS:
        raise ValueError("Expected bounded experiment collection")
    pairs = [review(row, as_of, maturity) for row in raw]
    rows = sorted((row for row, _ in pairs), key=lambda row: row["experiment_ref"])
    for key in ("experiment_ref", "attribution_ref"):
        if len({row[key] for row in rows}) != len(rows):
            raise ValueError("Duplicate experiment or attribution reference")
    completed = [row for row in rows if row["actual"] is not None]
    if len({row["actual"]["evidence_ref"] for row in completed}) != len(completed):
        raise ValueError("Duplicate actual evidence reference")
    errors = [delta for _, delta in pairs if delta is not None]
    ready = len(completed) == len(rows) and len(completed) >= minimum
    summary = None
    if ready:
        summary = {
            "actual_net_minor": sum(row["comparison"]["actual_net_minor"] for row in completed),
            "mean_signed_net_error_minor": rational(sum(errors)/len(errors)),
            "mean_absolute_net_error_minor": rational(sum(map(abs, errors))/len(errors)),
            "below_stress_count": sum(row["comparison"]["below_planned_stress"] for row in completed),
            "loss_cap_exceeded_count": sum(row["comparison"]["realized_loss_cap_exceeded"] for row in completed),
            "zero_order_count": sum(row["actual"]["placed_orders"] == 0 for row in completed),
        }
    return {"version": VERSION, "currency": "COP", "as_of": as_of.isoformat(),
            "policy_ref": data["policy_ref"], "maturity_days": maturity, "min_completed": minimum,
            "experiment_count": len(rows), "completed_count": len(completed),
            "status": "descriptive-review-ready" if ready else "insufficient-evidence",
            "experiments": rows, "summary": summary,
            "evidence_authenticated": False, "forecast_validated": False,
            "score_updated": False, "spend_authorized": False, "woo_mutation": False}


def unique_object(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("Duplicate input key")
        result[k] = v
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.parse_args()
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT+1)
        if not 0 < len(raw) <= MAX_INPUT:
            raise ValueError("Invalid input size")
        result = report(json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object))
    except (ValueError, TypeError, RecursionError, OverflowError):
        p.exit(1, "Experiment review blocked: review input contract privately.\n")
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
