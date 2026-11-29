"""Offline COP campaign scenarios. No forecasting, spend or store mutations."""
import argparse
from dataclasses import asdict, dataclass
import json
import re
import sys

BPS = 10_000
MAX_MINOR = 10**12
MAX_ORDERS = 100_000
MAX_INPUT = 32_768
VERSION = "campaign-economics-v1"


def _integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("Invalid bounded integer")


@dataclass(frozen=True, slots=True)
class CampaignCosts:
    sale_price_minor: int
    retained_cost_minor: int
    failed_delivery_loss_minor: int
    return_loss_minor: int

    def __post_init__(self):
        _integer(self.sale_price_minor, 1, MAX_MINOR)
        for value in (self.retained_cost_minor, self.failed_delivery_loss_minor,
                      self.return_loss_minor):
            _integer(value, 0, MAX_MINOR)

    @property
    def contributions(self):
        return (self.sale_price_minor - self.retained_cost_minor,
                -self.failed_delivery_loss_minor, -self.return_loss_minor)


@dataclass(frozen=True, slots=True)
class OutcomeMix:
    retained_bps: int
    failed_delivery_bps: int
    returned_bps: int

    def __post_init__(self):
        for value in self.weights:
            _integer(value, 0, BPS)
        if sum(self.weights) != BPS:
            raise ValueError("Exclusive outcome probabilities must total 10000 bps")

    @property
    def weights(self):
        return (self.retained_bps, self.failed_delivery_bps, self.returned_bps)


@dataclass(frozen=True, slots=True)
class CampaignPlan:
    placed_orders: int
    ad_cpa_minor: int
    fixed_test_cost_minor: int
    max_loss_minor: int
    target_profit_per_placed_order_minor: int

    def __post_init__(self):
        _integer(self.placed_orders, 1, MAX_ORDERS)
        for value in (self.ad_cpa_minor, self.fixed_test_cost_minor,
                      self.max_loss_minor, self.target_profit_per_placed_order_minor):
            _integer(value, 0, MAX_MINOR)


def _nonnegative_or_none(value):
    return value if value >= 0 else None


def evaluate(costs: CampaignCosts, mix: OutcomeMix, plan: CampaignPlan) -> dict:
    """Use exact integer numerators; floors are conservative display values.

    The loss bound is conditional on declared volume, costs and CPA. It includes
    outcomes assigned zero probability and is not a live budget control.
    """
    if not isinstance(costs, CampaignCosts) or not isinstance(mix, OutcomeMix) or not isinstance(plan, CampaignPlan):
        raise ValueError("Explicit campaign inputs required")
    contributions = costs.contributions
    n = plan.placed_orders
    expected_pre_ad_num = sum(v * w for v, w in zip(contributions, mix.weights))
    ad_spend = plan.ad_cpa_minor * n
    fixed = plan.fixed_test_cost_minor
    expected_net_num = expected_pre_ad_num * n - (ad_spend + fixed) * BPS
    target = plan.target_profit_per_placed_order_minor * n
    # No premature rounding of fractional expected contributions or fixed costs.
    break_even = (expected_pre_ad_num * n - fixed * BPS) // (n * BPS)
    target_cpa = (expected_pre_ad_num * n - (fixed + target) * BPS) // (n * BPS)
    unit_worst_loss = -min(contributions) + plan.ad_cpa_minor
    worst_loss = unit_worst_loss * n + fixed
    available = plan.max_loss_minor - fixed
    risk_cpa = available // n + min(contributions)
    if available < 0:
        max_orders = 0
    elif unit_worst_loss == 0:
        max_orders = MAX_ORDERS
    else:
        max_orders = min(MAX_ORDERS, available // unit_worst_loss)
    reasons = []
    if expected_net_num <= 0:
        reasons.append("nonpositive-expected-test-profit")
    if expected_net_num < target * BPS:
        reasons.append("below-target-profit")
    if worst_loss > plan.max_loss_minor:
        reasons.append("declared-loss-cap-exceeded")
    return {
        "expectation_denominator": BPS,
        "expected_retained_orders_numerator": n * mix.retained_bps,
        "expected_retained_revenue_numerator": n * mix.retained_bps * costs.sale_price_minor,
        "expected_pre_ad_per_placed_order_numerator": expected_pre_ad_num,
        "expected_net_test_numerator": expected_net_num,
        "expected_net_test_floor_minor": expected_net_num // BPS,
        "max_break_even_cpa_minor": _nonnegative_or_none(break_even),
        "max_target_cpa_minor": _nonnegative_or_none(target_cpa),
        "max_loss_cap_cpa_minor": _nonnegative_or_none(risk_cpa),
        "max_orders_under_loss_cap": max_orders,
        "planned_ad_spend_minor": ad_spend,
        "worst_case_test_loss_minor": worst_loss,
        "loss_cap_respected_in_model": worst_loss <= plan.max_loss_minor,
        "status": "blocked-by-assumptions" if reasons else "scenario-review-ready",
        "reasons": reasons,
    }


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate input key")
        result[key] = value
    return result


def _record(cls, value):
    if not isinstance(value, dict) or set(value) != set(cls.__dataclass_fields__):
        raise ValueError("Unexpected or missing input fields")
    return cls(**value)


def report(data: dict) -> dict:
    if not isinstance(data, dict) or set(data) != {"currency", "assumption_ref", "costs", "plan", "scenarios"}:
        raise ValueError("Unexpected campaign report contract")
    if data["currency"] != "COP":
        raise ValueError("Only COP minor units supported")
    ref = data["assumption_ref"]
    if not isinstance(ref, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", ref):
        raise ValueError("Explicit bounded assumption reference required")
    costs = _record(CampaignCosts, data["costs"])
    plan = _record(CampaignPlan, data["plan"])
    scenarios = data["scenarios"]
    if not isinstance(scenarios, dict) or set(scenarios) != {"base", "stress"}:
        raise ValueError("Explicit base and stress scenarios required")
    base, stress = (_record(OutcomeMix, scenarios[name]) for name in ("base", "stress"))
    results = {name: evaluate(costs, mix, plan) for name, mix in (("base", base), ("stress", stress))}
    if (stress.retained_bps > base.retained_bps or
            results["stress"]["expected_net_test_numerator"] > results["base"]["expected_net_test_numerator"]):
        raise ValueError("Stress must not improve retained rate or expected profit")
    return {
        "version": VERSION, "currency": "COP", "assumption_ref": ref,
        "costs": asdict(costs), "plan": asdict(plan),
        "scenarios": {name: {"mix": asdict(mix), **results[name]}
                      for name, mix in (("base", base), ("stress", stress))},
        "status": ("scenario-review-ready" if all(r["status"] == "scenario-review-ready" for r in results.values())
                   else "blocked-by-assumptions"),
        "forecast_validated": False, "spend_authorized": False, "woo_mutation": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if not 0 < len(raw) <= MAX_INPUT:
            raise ValueError("Invalid input size")
        result = report(json.loads(raw.decode("utf-8"), object_pairs_hook=_object))
    except (ValueError, TypeError, RecursionError):
        parser.exit(1, "Campaign simulation blocked: review input contract privately.\n")
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
