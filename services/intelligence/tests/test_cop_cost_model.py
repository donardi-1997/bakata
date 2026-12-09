from datetime import datetime, timezone
from decimal import Decimal
import unittest

from intelligence.cost_model import CopCostModel
from intelligence.scoring import MAX_MINOR

NOW = 1796830000
AT = datetime(2026, 12, 9, tzinfo=timezone.utc)
KEY = ("dropify", "96", "2026-12-09T00:00:00+00:00")


def model(**changes):
    data = dict(supplier_cost_minor=40000, shipping_minor=10000, cod_fee_minor=1500,
                payment_fee_bps=250, fixed_fee_minor=500, return_reserve_minor=3000,
                other_cost_minor=0, advertising_minor=5000)
    data.update(changes)
    return CopCostModel(**data)


class CopCostModelTests(unittest.TestCase):
    def test_named_components_map_exactly(self):
        costs = model()
        economics = costs.economics(100000, key=KEY, evidence_ref="review-1", reviewed_at=AT)
        self.assertEqual(economics.fixed_fee_minor, 2000)
        self.assertEqual(economics.variable_deduction_bps, 250)
        self.assertEqual(economics.contribution_minor, 42500)
        self.assertEqual(costs.loaded_contribution_minor(100000, key=KEY,
                         evidence_ref="review-1", reviewed_at=AT), 37500)
        self.assertEqual(costs.loaded_margin_pct(100000, key=KEY,
                         evidence_ref="review-1", reviewed_at=AT), Decimal("37.5"))

    def test_advertising_changes_only_loaded_margin(self):
        costs = model(advertising_minor=0)
        self.assertEqual(costs.economics(100000, key=KEY, evidence_ref="r",
                         reviewed_at=AT).contribution_minor, 42500)
        self.assertEqual(costs.loaded_contribution_minor(100000, key=KEY,
                         evidence_ref="r", reviewed_at=AT), 42500)
        self.assertEqual(model().loaded_contribution_minor(100000, key=KEY,
                         evidence_ref="r", reviewed_at=AT), 37500)

    def test_unknown_supplier_cost_stays_unknown(self):
        costs = model(supplier_cost_minor=None)
        self.assertIsNone(costs.economics(100000, key=KEY, evidence_ref="r",
                          reviewed_at=AT).contribution_minor)
        self.assertIsNone(costs.loaded_contribution_minor(100000, key=KEY,
                          evidence_ref="r", reviewed_at=AT))
        self.assertIsNone(costs.loaded_margin_pct(100000, key=KEY,
                          evidence_ref="r", reviewed_at=AT))

    def test_zero_fee_defaults_are_explicit(self):
        costs = CopCostModel(supplier_cost_minor=4000, shipping_minor=1000)
        self.assertEqual(costs.economics(10000, key=KEY, evidence_ref="r",
                         reviewed_at=AT).contribution_minor, 5000)

    def test_policy_inputs_match_the_named_model(self):
        from intelligence.recommendation_policy import Evidence, evaluate
        costs = model()
        inputs = costs.as_policy_inputs(100000)
        self.assertEqual(inputs["fixed_fee_minor"], 2000)
        self.assertEqual(inputs["variable_deduction_bps"], 250)
        self.assertEqual(inputs["ad_cost_minor"], 5000)
        evidence = Evidence(product_ref="dropi-1-96", observed_at=NOW-60,
            traceability_ref="trace-1", safety_blocked=False, quality_flags=(),
            stock_reported=10, demand_score=80, competition_score=70, supplier_score=90,
            logistics_score=60, advertising_score=50, **inputs)
        result = evaluate(evidence, now=NOW)
        self.assertEqual(result["economics"]["loaded_contribution_minor"], 37500)
        self.assertEqual(result["total"], 83)
        self.assertEqual(costs.loaded_contribution_minor(100000, key=KEY,
            evidence_ref="review-1", reviewed_at=AT), 37500)

    def test_invalid_components_rejected(self):
        for bad in ({"cod_fee_minor": -1}, {"cod_fee_minor": True},
                    {"payment_fee_bps": 10001}, {"advertising_minor": MAX_MINOR+1},
                    {"supplier_cost_minor": -1}, {"shipping_minor": 1.5}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                model(**bad)
        with self.assertRaises(ValueError):
            model().economics(0, key=KEY, evidence_ref="r", reviewed_at=AT)
        with self.assertRaises(ValueError):
            model().economics(1000, key=KEY, evidence_ref="r", reviewed_at="now")


if __name__ == "__main__":
    unittest.main()
