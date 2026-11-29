import unittest
from datetime import datetime, timedelta, timezone
from decimal import localcontext
from itertools import combinations

from intelligence.campaign_economics import CampaignPlan, OutcomeMix
from intelligence.competitive_pricing import PricingCosts, screen
from intelligence.matching import ReviewedLink
from intelligence.models import Observation
from intelligence.prices import Quote, ReviewedPriceContext

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)


def sample(prices=(8000000, 9000000, 10000000), **overrides):
    quotes = []
    for i, price in enumerate(prices):
        row = Observation("shop-" + str(i), "1", "Synthetic item", "https://example.test/item",
                          NOW, "COP", price)
        ctx = ReviewedPriceContext(row.key, "cost-" + str(i), "CO:bogota", "retail", "new", True, 0, 0)
        quotes.append(Quote(row, ctx))
    links = tuple(ReviewedLink(a.observation.key, b.observation.key, "match")
                  for a, b in combinations(quotes, 2))
    kwargs = dict(as_of=NOW, max_age=timedelta(days=1), max_skew=timedelta(hours=1),
                  costs=PricingCosts(5000000, 0, 1500000, 2000000, "review-cost"),
                  plan=CampaignPlan(10, 1500000, 1000000, 36000000, 100000),
                  base=OutcomeMix(8000, 1500, 500), stress=OutcomeMix(6000, 3000, 1000),
                  tick_minor=100000, price_ceiling_minor=12000000, policy_ref="synthetic-policy")
    kwargs.update(overrides)
    return tuple(quotes), links, kwargs


def run(prices=(8000000, 9000000, 10000000), **kw):
    quotes, links, kwargs = sample(prices, **kw)
    return screen(quotes, links, **kwargs)


class CompetitivePricingTests(unittest.TestCase):
    def test_baseline(self):
        r = run()
        self.assertEqual(r["minimum_feasible_price_minor"], 9000000)
        self.assertEqual(r["sample_median_numerator"], 9000000)
        self.assertEqual(r["sample_median_denominator"], 1)
        self.assertEqual(r["status"], "market-overlap-for-review")
        self.assertEqual([p["price_minor"] for p in r["sampled_range_review_points"]], [9000000, 10000000])
        for flag in ("market_representative", "demand_validated", "evidence_authenticated", "spend_authorized", "woo_mutation"):
            self.assertIs(r[flag], False)

    def test_no_overlap_or_no_price(self):
        self.assertEqual(run((7000000, 8000000))["status"], "no-sampled-range-overlap")
        self.assertEqual(run(price_ceiling_minor=8900000)["status"], "no-feasible-price")
        self.assertIsNone(run(price_ceiling_minor=8900000)["minimum_feasible_price_minor"])

    def test_variable_fee_and_rounding(self):
        costs = PricingCosts(5000000, 500, 1500000, 2000000, "review")
        self.assertEqual(costs.at_price(101).retained_cost_minor, 5000006)
        self.assertEqual(run(costs=costs)["minimum_feasible_price_minor"], 9400000)

    def test_exact_fraction_median_and_tick(self):
        r = run((9000001, 9000002), tick_minor=1)
        self.assertEqual((r["sample_median_numerator"], r["sample_median_denominator"]), (18000003, 2))
        self.assertEqual(r["minimum_feasible_price_minor"], 8916667)
        self.assertEqual([p["price_minor"] for p in r["sampled_range_review_points"]], [9000001, 9000002])

    def test_risk_cap_cannot_be_fixed_by_price(self):
        plan = CampaignPlan(10, 1500000, 1000000, 35999999, 100000)
        self.assertEqual(run(plan=plan)["status"], "no-feasible-price")

    def test_market_requires_pairwise_reviews(self):
        q, l, kw = sample()
        with self.assertRaises(ValueError):
            screen(q, l[:-1], **kw)
        with self.assertRaises(ValueError):
            screen(q, l, **{**kw, "as_of": NOW + timedelta(days=2)})

    def test_wrong_market_and_unknown_price(self):
        q, l, kw = sample()
        for overrides in ({"currency": "USD"}, {"price_minor": None}):
            from dataclasses import replace
            row = replace(q[0].observation, **overrides)
            with self.assertRaises(ValueError):
                screen((Quote(row, q[0].context), *q[1:]), l, **kw)
        for changes in ({"price_kind": "supplier"}, {"destination": "US:ny"}, {"condition": "used"}):
            from dataclasses import replace
            altered = tuple(Quote(x.observation, replace(x.context, **changes)) for x in q)
            with self.assertRaises(ValueError):
                screen(altered, l, **kw)

    def test_decimal_context_and_permutation(self):
        q, l, kw = sample()
        expected = screen(q, l, **kw)
        with localcontext() as ctx:
            ctx.prec = 2
            self.assertEqual(screen(tuple(reversed(q)), tuple(reversed(l)), **kw), expected)

    def test_invalid_inputs(self):
        for args in ({"tick_minor": True}, {"price_ceiling_minor": 0}, {"policy_ref": "bad ref"},
                     {"stress": OutcomeMix(9000, 1000, 0)}):
            with self.assertRaises(ValueError):
                run(**args)
        with self.assertRaises(ValueError):
            PricingCosts(0, 10001, 0, 0, "x")

    def test_search_vs_exhaustive(self):
        from intelligence.campaign_economics import evaluate
        for variable in (0, 3333, 10000):
            for fixed in (0, 2, 5):
                for cap in (0, 6, 20):
                    costs = PricingCosts(fixed, variable, 1, 2, "x")
                    plan = CampaignPlan(2, 1, 1, cap, 0)
                    base, stress = OutcomeMix(8000, 1000, 1000), OutcomeMix(6000, 3000, 1000)
                    feasible = []
                    for price in range(2, 21, 2):
                        b = evaluate(costs.at_price(price), base, plan)
                        s = evaluate(costs.at_price(price), stress, plan)
                        if not b["reasons"] and not s["reasons"] and s["expected_net_test_numerator"] <= b["expected_net_test_numerator"]:
                            feasible.append(price)
                    result = run((6, 12), costs=costs, plan=plan, base=base, stress=stress,
                                 tick_minor=2, price_ceiling_minor=20)
                    self.assertEqual(result["minimum_feasible_price_minor"], min(feasible, default=None))


if __name__ == "__main__":
    unittest.main()
