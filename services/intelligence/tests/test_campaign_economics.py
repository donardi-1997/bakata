import json
import subprocess
import sys
import unittest
from itertools import product

from intelligence.campaign_economics import (
    CampaignCosts, CampaignPlan, OutcomeMix, evaluate, report, MAX_INPUT,
)


def fixture():
    return {
        "currency": "COP", "assumption_ref": "synthetic-test",
        "costs": {"sale_price_minor": 9000000, "retained_cost_minor": 5000000,
                  "failed_delivery_loss_minor": 1500000, "return_loss_minor": 2000000},
        "plan": {"placed_orders": 10, "ad_cpa_minor": 1500000,
                 "fixed_test_cost_minor": 1000000, "max_loss_minor": 36000000,
                 "target_profit_per_placed_order_minor": 100000},
        "scenarios": {"base": {"retained_bps": 8000, "failed_delivery_bps": 1500, "returned_bps": 500},
                      "stress": {"retained_bps": 6000, "failed_delivery_bps": 3000, "returned_bps": 1000}},
    }


class CampaignEconomicsTests(unittest.TestCase):
    def test_base_stress_and_no_authority(self):
        result = report(fixture())
        base, stress = (result["scenarios"][name] for name in ("base", "stress"))
        self.assertEqual(base["expected_net_test_floor_minor"], 12750000)
        self.assertEqual(stress["expected_net_test_floor_minor"], 1500000)
        self.assertEqual(base["expected_retained_orders_numerator"], 80000)
        self.assertEqual(base["expected_retained_revenue_numerator"], 720000000000)
        self.assertEqual(base["max_break_even_cpa_minor"], 2775000)
        self.assertEqual(stress["max_target_cpa_minor"], 1550000)
        self.assertEqual(base["worst_case_test_loss_minor"], 36000000)
        self.assertEqual(base["max_loss_cap_cpa_minor"], 1500000)
        self.assertEqual(base["max_orders_under_loss_cap"], 10)
        self.assertEqual(result["status"], "scenario-review-ready")
        for flag in ("forecast_validated", "spend_authorized", "woo_mutation"):
            self.assertIs(result[flag], False)

    def test_loss_cap_blocks_even_positive_expectation(self):
        data = fixture()
        data["plan"]["max_loss_minor"] -= 1
        result = report(data)
        self.assertEqual(result["status"], "blocked-by-assumptions")
        self.assertIn("declared-loss-cap-exceeded", result["scenarios"]["base"]["reasons"])
        self.assertEqual(result["scenarios"]["base"]["max_orders_under_loss_cap"], 9)

    def test_stress_can_block_base_pass(self):
        data = fixture()
        data["scenarios"]["stress"] = dict(retained_bps=2000, failed_delivery_bps=6000, returned_bps=2000)
        result = report(data)
        self.assertEqual(result["scenarios"]["base"]["status"], "scenario-review-ready")
        self.assertIn("nonpositive-expected-test-profit", result["scenarios"]["stress"]["reasons"])
        self.assertEqual(result["status"], "blocked-by-assumptions")

    def test_positive_but_below_target(self):
        data = fixture()
        data["plan"]["target_profit_per_placed_order_minor"] = 200000
        result = report(data)
        self.assertEqual(result["scenarios"]["stress"]["reasons"], ["below-target-profit"])

    def test_fractional_expected_amount_and_fixed_cost_not_rounded_early(self):
        costs = CampaignCosts(4, 0, 1, 2)
        mix = OutcomeMix(7500, 2500, 0)
        result = evaluate(costs, mix, CampaignPlan(3, 2, 2, 20, 0))
        self.assertEqual(result["expected_net_test_numerator"], 2500)
        self.assertEqual(result["expected_net_test_floor_minor"], 0)
        self.assertEqual(result["max_break_even_cpa_minor"], 2)
        self.assertEqual(result["worst_case_test_loss_minor"], 14)

    def test_negative_fraction_floors(self):
        result = evaluate(CampaignCosts(1, 0, 1, 0), OutcomeMix(2500, 7500, 0),
                          CampaignPlan(1, 0, 0, 10, 0))
        self.assertEqual(result["expected_net_test_numerator"], -5000)
        self.assertEqual(result["expected_net_test_floor_minor"], -1)

    def test_no_feasible_cpa_vs_zero(self):
        mix = OutcomeMix(0, 10000, 0)
        plan = CampaignPlan(1, 0, 0, 10, 0)
        self.assertIsNone(evaluate(CampaignCosts(1, 0, 1, 0), mix, plan)["max_break_even_cpa_minor"])
        result = evaluate(CampaignCosts(1, 0, 0, 0), mix, plan)
        self.assertEqual(result["max_break_even_cpa_minor"], 0)
        self.assertIn("nonpositive-expected-test-profit", result["reasons"])

    def test_worst_case_includes_zero_weight_and_negative_retained_margin(self):
        result = evaluate(CampaignCosts(1, 9, 0, 0), OutcomeMix(0, 10000, 0),
                          CampaignPlan(2, 1, 0, 18, 0))
        self.assertEqual(result["worst_case_test_loss_minor"], 18)

    def test_fixed_cost_exceeds_cap_and_zero_variable_loss(self):
        costs, mix = CampaignCosts(1, 0, 0, 0), OutcomeMix(10000, 0, 0)
        result = evaluate(costs, mix, CampaignPlan(2, 0, 4, 3, 0))
        self.assertEqual(result["max_orders_under_loss_cap"], 0)
        self.assertIsNone(result["max_loss_cap_cpa_minor"])
        result = evaluate(costs, mix, CampaignPlan(2, 0, 3, 3, 0))
        self.assertEqual(result["max_orders_under_loss_cap"], 100000)
        self.assertEqual(result["max_loss_cap_cpa_minor"], 0)

    def test_invalid_inputs(self):
        for value in (True, -1, 0, 1.0, None, 10**12+1):
            with self.subTest(value=value), self.assertRaises(ValueError):
                CampaignCosts(value, 0, 0, 0)
        for values in ((5000, 5000, 1), (True, 9999, 0), (10001, 0, 0)):
            with self.assertRaises(ValueError):
                OutcomeMix(*values)
        for values in ((0, 0, 0, 0, 0), (100001, 0, 0, 0, 0), (1, False, 0, 0, 0)):
            with self.assertRaises(ValueError):
                CampaignPlan(*values)

    def test_missing_unknown_wrong_currency_and_invalid_reference(self):
        for key, value in (("currency", "USD"), ("assumption_ref", "contains space"), ("extra", 0)):
            data = fixture()
            data[key] = value
            with self.assertRaises(ValueError):
                report(data)
        data = fixture()
        del data["costs"]["return_loss_minor"]
        with self.assertRaises(ValueError):
            report(data)

    def test_stress_cannot_improve_rate_or_expectation(self):
        for weights in ((9000, 1000, 0), (8000, 2000, 0)):
            data = fixture()
            data["scenarios"]["stress"] = dict(zip(("retained_bps", "failed_delivery_bps", "returned_bps"), weights))
            with self.assertRaises(ValueError):
                report(data)

    def test_exact_caps_against_small_exhaustive_search(self):
        # Independently enumerate integer CPA and possible worst-case outcome losses.
        for n, fixed, target, cap, retained_cost, fail, returned in product(range(1, 4), range(3), range(2), range(5), range(3), range(2), range(2)):
            costs = CampaignCosts(4, retained_cost, fail, returned)
            mix = OutcomeMix(6500, 2000, 1500)
            result = evaluate(costs, mix, CampaignPlan(n, 0, fixed, cap, target))
            gross = n * (6500 * (4-retained_cost) - 2000*fail - 1500*returned)
            for field, threshold in (("max_break_even_cpa_minor", 0), ("max_target_cpa_minor", target*n)):
                feasible = [cpa for cpa in range(6) if gross - 10000*(fixed+n*cpa) >= 10000*threshold]
                self.assertEqual(result[field], max(feasible, default=None))
            losses = [sum(outcomes) for outcomes in product((retained_cost-4, fail, returned), repeat=n)]
            feasible = [cpa for cpa in range(6) if max(losses)+fixed+n*cpa <= cap]
            self.assertEqual(result["max_loss_cap_cpa_minor"], max(feasible, default=None))

    def test_cli_round_trip_and_rejections(self):
        def run(raw):
            return subprocess.run([sys.executable, "-m", "intelligence.campaign_economics"],
                                  input=raw, capture_output=True, timeout=10)
        good = run(json.dumps(fixture()).encode())
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertEqual(json.loads(good.stdout), report(fixture()))
        for bad in (b"", b"x", b"\xff", b" "*(MAX_INPUT+1), b'{"currency":"COP","currency":"COP"}'):
            result = run(bad)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"")
            self.assertNotIn(b"Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
