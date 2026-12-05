from dataclasses import replace
import hashlib
import unittest
from unittest.mock import patch

from intelligence.bif_catalog import Candidate
from intelligence.bif_filter import screen
from intelligence.bif_market import FixtureListing, FixtureSearch, research
from intelligence.bif_economics import FixtureCosts, evaluate_page
from intelligence.scoring import MAX_MINOR


class BifEconomicsTests(unittest.TestCase):
    def setUp(self):
        digest = hashlib.sha256(b"fixture").hexdigest()
        self.row = Candidate("synthetic:dropify:7:1", "1", "Botella acero 500 ml",
                             "", "simple", ("Hogar",), "", "1000", None,
                             10, 100, 100, "fixture", digest, digest,
                             ("currency-unverified", "acquisition-cost-unknown"))
        self.page = (self.row,)
        with patch("intelligence.bif_filter.candidates", return_value=self.page):
            self.filtered = screen(None, now=100)
        self.searches = (FixtureSearch(self.row.candidate_id, "ok", (
            FixtureListing("fixture:a", self.row.title, "COP", 100000, True),)),)
        self.market = research(self.filtered, self.page, self.searches)
        self.cost = FixtureCosts(self.row.candidate_id, self.market["report_digest"],
                                 "fixture-cost", 100, 40000, 10000, 0, 5000, 0, 1000)

    def evaluate(self, costs=()):
        return evaluate_page(self.filtered, self.page, self.searches, costs)

    def test_known_cost_scenario(self):
        report = self.evaluate((self.cost,))
        row = report["results"][0]
        median = row["scenarios"]["median"]
        self.assertEqual(median["contribution_minor"], 35000)
        self.assertEqual(median["margin_pct"], "35.00")
        self.assertEqual(median["max_cpa_minor"], 35000)
        self.assertEqual(median["breakeven_roas"], "2.86")
        self.assertEqual(row["min_viable_price_minor"], 61112)
        self.assertIsNone(row["score"])
        self.assertFalse(row["eligible_for_test"])
        self.assertFalse(report["commercial_authorized"])
        self.assertEqual(report, self.evaluate((self.cost,)))

    def test_missing_costs_never_default_to_zero(self):
        for costs in ((), (replace(self.cost, other_cost_minor=None),)):
            row = self.evaluate(costs)["results"][0]
            self.assertIn("other_cost_minor", row["missing_costs"])
            self.assertIsNone(row["scenarios"])
            self.assertIsNone(row["min_viable_price_minor"])
            self.assertIn("unknown-costs", row["blockers"])

    def test_negative_margin_and_rounding(self):
        row = self.evaluate((replace(self.cost, supplier_cost_minor=100001),))["results"][0]
        self.assertLess(row["scenarios"]["median"]["contribution_minor"], 0)
        self.assertEqual(row["scenarios"]["median"]["max_cpa_minor"], 0)
        self.assertIsNone(row["scenarios"]["median"]["breakeven_roas"])
        self.assertIn("nonpositive-median-contribution", row["blockers"])
        tiny = replace(self.cost, supplier_cost_minor=1, shipping_minor=0,
                       return_reserve_minor=0, variable_deduction_bps=1)
        self.assertEqual(self.evaluate((tiny,))["results"][0]["min_viable_price_minor"], 2)

    def test_snapshot_and_identity_binding(self):
        for costs in ((replace(self.cost, as_of=101),),
                      (replace(self.cost, market_digest="0"*64),),
                      (replace(self.cost, candidate_id="synthetic:dropify:7:2"),)):
            with self.assertRaises(ValueError):
                self.evaluate(costs)
        with self.assertRaises(ValueError):
            self.evaluate((self.cost, self.cost))

    def test_invalid_costs_and_bounds(self):
        for kwargs in ({"variable_deduction_bps": 10000}, {"shipping_minor": True},
                       {"other_cost_minor": -1}, {"supplier_cost_minor": MAX_MINOR+1},
                       {"evidence_ref": "real-cost"}):
            with self.assertRaises(ValueError):
                replace(self.cost, **kwargs)
        row = self.evaluate((replace(self.cost, supplier_cost_minor=MAX_MINOR,
                                     variable_deduction_bps=9999),))["results"][0]
        self.assertIsNone(row["min_viable_price_minor"])
        self.assertIn("break-even-outside-economics-contract", row["blockers"])

    def test_missing_market(self):
        market = research(self.filtered, self.page, ())
        cost = replace(self.cost, market_digest=market["report_digest"])
        row = evaluate_page(self.filtered, self.page, (), (cost,))["results"][0]
        self.assertIsNone(row["scenarios"])
        self.assertIn("no-exploratory-prices", row["blockers"])
        self.assertEqual(row["min_viable_price_minor"], 61112)

    def test_price_above_contract(self):
        searches = (FixtureSearch(self.row.candidate_id, "ok", (
            FixtureListing("fixture:b", self.row.title, "COP", MAX_MINOR+1, True),)),)
        market = research(self.filtered, self.page, searches)
        cost = replace(self.cost, market_digest=market["report_digest"])
        row = evaluate_page(self.filtered, self.page, searches, (cost,))["results"][0]
        self.assertIsNone(row["scenarios"])
        self.assertIn("price-outside-economics-contract", row["blockers"])


if __name__ == "__main__":
    unittest.main()
