from dataclasses import replace
import hashlib
from pathlib import Path
import tempfile
import unittest

from intelligence.bif_catalog import Candidate
from intelligence.bif_filter import FilterPolicy
from intelligence.bif_orchestrator import _allocate, research_plan
from intelligence.bif_market import FixtureListing, FixtureSearch
from intelligence.bif_economics import FixtureCosts
from intelligence.bif_ledger import FunnelLedger
from intelligence.bif_experiments import ExperimentAssumption, SimulationBudget, prepare
from intelligence.campaign_economics import CampaignPlan, OutcomeMix
from test_research_local_census import NOW


class BifExperimentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ledger = FunnelLedger.initialize(Path(tmp.name)/"runs.sqlite")
        self.addCleanup(self.ledger.close)
        digest = hashlib.sha256(b"fixture").hexdigest()
        row = Candidate("synthetic:dropify:7:1", "1", "Botella acero 500 ml",
                        "", "simple", ("Hogar",), "", None, None, 10,
                        NOW, NOW, "fixture-a", digest, digest,
                        ("currency-unverified", "acquisition-cost-unknown"))
        self.plan = _allocate(now=NOW, policy=FilterPolicy(), page_size=1,
                              max_pages=1, history_head=("fixture-a", digest, NOW),
                              pages=((row,),), truncated=False)
        self.searches = (FixtureSearch(row.candidate_id, "ok", (
            FixtureListing("fixture:a", row.title, "COP", 100000, True),)),)
        market = research_plan(self.plan, self.searches)[0]
        self.costs = (FixtureCosts(row.candidate_id, market["report_digest"],
                                  "fixture-cost", NOW, 40000, 10000, 0, 5000, 0, 1000),)
        self.run = self.ledger.register(self.plan, self.searches, self.costs, now=NOW)
        self.budget = SimulationBudget(100000, 500000)

    def complete(self, run=None):
        run = self.run if run is None else run
        lease = self.ledger.claim(run, now=NOW)
        self.ledger.step(lease, now=NOW)
        self.ledger.step(lease, now=NOW)

    def assumption(self):
        return ExperimentAssumption(self.plan.shortlist[0], "fixture-test",
                                    self.ledger.result(self.run)["report_digest"],
                                    10000, 20000, CampaignPlan(10, 5000, 0, 500000, 1000),
                                    OutcomeMix(9000, 700, 300),
                                    OutcomeMix(7000, 2000, 1000))

    def test_inert_and_reconciled_campaign(self):
        self.complete()
        a = self.assumption()
        result = prepare(self.ledger, self.run, (a,), budget=self.budget, now=NOW)
        r = result["rows"][0]
        self.assertEqual(r["campaign"]["costs"]["retained_cost_minor"], 60000)
        self.assertEqual(r["campaign"]["scenarios"]["base"]["expected_net_test_floor_minor"], 297000)
        self.assertEqual(result["hypothetical_direct_spend_minor"], 50000)
        self.assertEqual(result["hypothetical_worst_loss_minor"], 250000)
        self.assertTrue(result["hypothetical_budget_respected"])
        self.assertEqual(r["draft"]["status"], "draft")
        self.assertEqual(r["draft"]["visibility"], "hidden")
        self.assertEqual(r["draft"]["sellable_stock"], 0)
        self.assertIsNone(r["draft"]["active_price_minor"])
        self.assertFalse(r["eligible_for_test"])
        self.assertFalse(result["spend_authorized"])
        self.assertFalse(result["woo_mutation"])
        self.assertEqual(result, prepare(self.ledger, self.run, (a,), budget=self.budget, now=NOW))

    def test_budget_is_hypothetical_only(self):
        self.complete()
        result = prepare(self.ledger, self.run, (self.assumption(),),
                         budget=SimulationBudget(0, 0), now=NOW)
        self.assertFalse(result["hypothetical_budget_respected"])
        self.assertFalse(result["execution_authorized"])

    def test_missing_inputs_remain_missing(self):
        self.complete()
        result = prepare(self.ledger, self.run, budget=self.budget, now=NOW)
        self.assertIsNone(result["rows"][0]["campaign"])
        self.assertIn("missing-campaign-assumptions", result["rows"][0]["reasons"])
        run = self.ledger.register(self.plan, now=NOW)
        self.complete(run)
        result = prepare(self.ledger, run, budget=self.budget, now=NOW)
        self.assertIsNone(result["rows"][0]["draft"])
        self.assertIn("missing-unit-costs", result["rows"][0]["reasons"])

    def test_terminal_and_freshness(self):
        with self.assertRaises(ValueError):
            prepare(self.ledger, self.run, budget=self.budget, now=NOW)
        self.complete()
        for now in (NOW-1, NOW+86401):
            with self.assertRaises(ValueError):
                prepare(self.ledger, self.run, budget=self.budget, now=now)

    def test_scope_and_stress(self):
        self.complete()
        a = self.assumption()
        for items in ((a, a), (replace(a, report_digest="0"*64),),
                      (replace(a, candidate_id="synthetic:dropify:7:2"),),
                      (replace(a, stress=OutcomeMix(10000, 0, 0)),)):
            with self.assertRaises(ValueError):
                prepare(self.ledger, self.run, items, budget=self.budget, now=NOW)
        with self.assertRaises(ValueError):
            replace(a, plan=CampaignPlan(31, 0, 0, 0, 0))
        with self.assertRaises(ValueError):
            SimulationBudget(True, 0)


if __name__ == "__main__":
    unittest.main()
