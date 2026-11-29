"""Offline retail price screening using reviewed quotes and IC-01 economics."""
from dataclasses import dataclass, asdict
from decimal import localcontext, Context, ROUND_HALF_EVEN
from datetime import timedelta
from fractions import Fraction

from .campaign_economics import (
    BPS, MAX_MINOR, CampaignCosts, CampaignPlan, OutcomeMix, evaluate,
)
from .prices import market_comparison, Quote
from .references import ref

VERSION = "competitive-pricing-v1"


def integer(value, lower, upper):
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError("Invalid bounded pricing input")


@dataclass(frozen=True, slots=True)
class PricingCosts:
    retained_fixed_minor: int
    retained_variable_bps: int
    failed_delivery_loss_minor: int
    return_loss_minor: int
    evidence_ref: str

    def __post_init__(self):
        for value in (self.retained_fixed_minor, self.failed_delivery_loss_minor, self.return_loss_minor):
            integer(value, 0, MAX_MINOR)
        integer(self.retained_variable_bps, 0, BPS)
        ref(self.evidence_ref)

    def at_price(self, price):
        integer(price, 1, MAX_MINOR)
        fees = (price * self.retained_variable_bps + BPS - 1) // BPS
        return CampaignCosts(price, self.retained_fixed_minor + fees,
                             self.failed_delivery_loss_minor, self.return_loss_minor)


def screen(quotes: tuple[Quote, ...], links, *, as_of, max_age: timedelta,
           max_skew: timedelta, costs: PricingCosts, plan: CampaignPlan,
           base: OutcomeMix, stress: OutcomeMix, tick_minor: int,
           price_ceiling_minor: int, policy_ref: str):
    """Find exact lowest feasible tick; provide review points, never set prices.

    All prices are total customer payment for one delivered unit, including
    taxes and shipping. Retained cost includes corresponding merchant costs.
    """
    ref(policy_ref)
    integer(tick_minor, 1, MAX_MINOR)
    integer(price_ceiling_minor, tick_minor, MAX_MINOR)
    if not isinstance(costs, PricingCosts) or not isinstance(plan, CampaignPlan):
        raise ValueError("Explicit reviewed costs and plan required")
    if not isinstance(base, OutcomeMix) or not isinstance(stress, OutcomeMix):
        raise ValueError("Explicit base and stress assumptions required")
    if stress.retained_bps > base.retained_bps:
        raise ValueError("Stress cannot improve retained order rate")
    # Preserve deterministic existing Decimal calculations regardless of caller context.
    with localcontext(Context(prec=40, rounding=ROUND_HALF_EVEN)):
        market = market_comparison(quotes, links, as_of=as_of, max_age=max_age, max_skew=max_skew)
    if (market.currency != "COP" or market.price_kind != "retail" or
            market.condition != "new" or not market.destination.startswith("CO:")):
        raise ValueError("Require Colombian new retail COP delivered quotes")
    totals = sorted(value for _, value in market.totals)
    if any(not 1 <= v <= MAX_MINOR for v in totals):
        raise ValueError("Market totals outside supported positive price range")
    # Bound the entire search domain before evaluating; never silently truncate costs.
    costs.at_price(price_ceiling_minor)

    def check(price):
        unit = costs.at_price(price)
        b, s = evaluate(unit, base, plan), evaluate(unit, stress, plan)
        reasons = [name + ":" + reason for name, result in (("base", b), ("stress", s))
                   for reason in result["reasons"]]
        if s["expected_net_test_numerator"] > b["expected_net_test_numerator"]:
            reasons.append("stress-improves-expected-profit")
        return {"price_minor": price, "base": b, "stress": s, "reasons": reasons,
                "status": "price-review-ready" if not reasons else "blocked-by-assumptions"}

    # Retained contribution is nondecreasing (ceil of <=100% variable rate).
    # Expected profit and worst loss gates therefore improve monotonically.
    # Base minus stress expectation also cannot decrease: base retained rate >= stress.
    lo, hi = 1, price_ceiling_minor // tick_minor
    minimum = None
    if not check(hi * tick_minor)["reasons"]:
        while lo < hi:
            mid = (lo + hi) // 2
            if check(mid * tick_minor)["reasons"]:
                lo = mid + 1
            else:
                hi = mid
        minimum = lo * tick_minor
    count = len(totals)
    median = Fraction(totals[(count - 1) // 2] + totals[count // 2], 2)
    market_floor = ((totals[0] + tick_minor - 1) // tick_minor) * tick_minor
    market_ceiling = min(price_ceiling_minor, totals[-1]) // tick_minor * tick_minor
    overlap_floor = max(minimum, market_floor) if minimum is not None else None
    if overlap_floor is not None and overlap_floor <= market_ceiling:
        midpoint = (median.numerator // (median.denominator * tick_minor)) * tick_minor
        points = sorted({overlap_floor, max(overlap_floor, min(midpoint, market_ceiling)), market_ceiling})
        status = "market-overlap-for-review"
    else:
        points = []
        status = "no-feasible-price" if minimum is None else "no-sampled-range-overlap"
    return {
        "version": VERSION, "currency": "COP", "destination": market.destination,
        "policy_ref": policy_ref, "costs": asdict(costs), "plan": asdict(plan),
        "base_mix": asdict(base), "stress_mix": asdict(stress),
        "as_of": as_of.isoformat(), "max_age_seconds": max_age.total_seconds(),
        "max_skew_seconds": max_skew.total_seconds(),
        "tick_minor": tick_minor, "price_ceiling_minor": price_ceiling_minor,
        "sample_count": count, "sample_min_minor": totals[0], "sample_max_minor": totals[-1],
        "sample_median_numerator": median.numerator, "sample_median_denominator": median.denominator,
        "sample_totals": [{"observation_key": key, "total_minor": value} for key, value in market.totals],
        "review_refs": sorted(link.review_ref for link in links),
        "cost_context_refs": sorted(q.context.evidence_ref for q in quotes),
        "minimum_feasible_price_minor": minimum,
        "minimum_feasible_scenario": check(minimum) if minimum is not None else None,
        "sampled_range_review_points": [check(p) for p in points],
        "status": status, "market_representative": False, "demand_validated": False,
        "evidence_authenticated": False, "spend_authorized": False, "woo_mutation": False,
    }
