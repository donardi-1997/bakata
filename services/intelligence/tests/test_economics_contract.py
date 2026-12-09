from datetime import datetime, timezone
import unittest

from intelligence.economics_contract import break_even_price
from intelligence.market_economics import Costs, min_viable_price
from intelligence.scoring import UnitEconomics


def economics(price, fixed, bps):
    return UnitEconomics(("fixture-a", "001", "2026-01-01T00:00:00+00:00"),
                         "review", datetime(2026, 1, 1, tzinfo=timezone.utc),
                         "COP", price, fixed, 0, 0, 0, 0, bps)


class BreakEvenTests(unittest.TestCase):
    def test_exact_for_shared_engine_rounding(self):
        for fixed in (0, 1, 999, 100000, 4166666):
            for bps in (0, 1, 400, 9999):
                with self.subTest(fixed=fixed, bps=bps):
                    price = break_even_price(fixed, bps)
                    self.assertGreaterEqual(economics(price, fixed, bps).contribution_minor, 0)
                    if price > 1:
                        self.assertLess(economics(price-1, fixed, bps).contribution_minor, 0)

    def test_market_minimum_matches_shared_formula(self):
        costs = Costs(supplier_cost_minor=100000, shipping_minor=50000,
                      fixed_fee_minor=1000, return_reserve_minor=2000,
                      variable_fee_bps=400)
        self.assertEqual(min_viable_price(costs),
                         break_even_price(153000, 400))

    def test_market_scenarios_preserve_other_cost(self):
        from intelligence.market_economics import Costs, min_viable_price, scenario, unit_economics
        costs = Costs(supplier_cost_minor=1000, shipping_minor=0, other_cost_minor=500)
        self.assertEqual(unit_economics(3000, costs).contribution_minor, 1500)
        self.assertEqual(min_viable_price(costs), 1500)
        self.assertEqual(scenario(3000, costs)["contribution_minor"], 1500)

    def test_no_retained_share_and_invalid_inputs(self):
        self.assertIsNone(break_even_price(1000, 10000))
        for fixed, bps in ((-1, 0), (1.5, 0), (True, 0), (0, -1), (0, 10001), (0, False)):
            with self.subTest(fixed=fixed, bps=bps), self.assertRaises(ValueError):
                break_even_price(fixed, bps)


if __name__ == "__main__":
    unittest.main()
