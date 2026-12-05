from dataclasses import replace
from datetime import timedelta
import unittest

import test_bif_budget as fixtures
from test_research_local_census import NOW
from intelligence.bif_portfolio import FixtureClassification, plan
from intelligence.bif_experiments import prepare
from intelligence.experiment_portfolio import Policy


class BifPortfolioTests(unittest.TestCase):
    setUp=fixtures.BifBudgetTests.setUp
    preview=fixtures.BifBudgetTests.preview
    record=fixtures.BifBudgetTests.record
    outcome=fixtures.BifBudgetTests.outcome
    configure=fixtures.BifBudgetTests.configure
    reserve=fixtures.BifBudgetTests.reserve
    settle=fixtures.BifBudgetTests.settle

    def classification(self,score=8000):
        p=prepare(self.funnel,self.run,self.assumptions,budget=self.budget,now=NOW)
        return FixtureClassification(self.ident,p["preview_digest"],"fixture-supplier",
                                     "fixture-category",score,"fixture-score" if score is not None else None)

    def plan(self, classifications=(),**changes):
        args=dict(budget=self.budget,policy=Policy(100000,500000,500000,5,2,2,7000),
                  policy_ref="fixture-portfolio",max_product_spend_minor=100000,
                  max_product_loss_minor=500000,expected_head=self.ledger.snapshot()["head_sha256"],
                  now=NOW)
        args.update(changes)
        return plan(self.funnel,self.run,self.ledger,self.assumptions,classifications,**args)

    def test_no_score_no_selection(self):
        self.configure()
        self.assertEqual(self.plan()["selected_for_fixture_review"],[])
        out=self.plan((self.classification(None),))
        self.assertIn("missing-score",out["rows"][0]["reasons"])
        self.assertIsNone(out["observed_score"])

    def test_selection_is_read_only(self):
        self.configure()
        before=self.ledger.snapshot()
        out=self.plan((self.classification(),))
        self.assertEqual(len(out["selected_for_fixture_review"]),1)
        self.assertEqual(out["hypothetical_direct_spend_minor"],50000)
        self.assertEqual(out["hypothetical_worst_loss_minor"],250000)
        self.assertFalse(out["spend_authorized"])
        self.assertFalse(out["reservation_created"])
        self.assertEqual(before,self.ledger.snapshot())
        self.assertEqual(out,self.plan((self.classification(),)))

    def test_product_and_supplier_limits(self):
        self.configure()
        c=self.classification()
        out=self.plan((c,),max_product_spend_minor=49999)
        self.assertIn("cumulative-product-spend-cap",out["rows"][0]["reasons"])
        out=self.plan((c,),max_product_loss_minor=249999)
        self.assertIn("cumulative-product-loss-cap",out["rows"][0]["reasons"])
        out=self.plan((c,),policy=Policy(100000,500000,249999,5,2,2,7000))
        self.assertIn("supplier-loss-cap",out["rows"][0]["reasons"])
        self.reserve()
        out=self.plan((c,),max_product_spend_minor=99999)
        self.assertIn("cumulative-product-spend-cap",out["rows"][0]["reasons"])
        self.assertEqual(out["rows"][0]["hypothetical_prior_spend_minor"],50000)

    def test_budget_and_digest_gates(self):
        self.configure(spend=49999)
        c=self.classification()
        out=self.plan((c,))
        self.assertIn("direct-spend-cap",out["rows"][0]["reasons"])
        for items in ((c,c),(replace(c,preview_digest="0"*64),)):
            with self.assertRaises(ValueError):
                self.plan(items)
        with self.assertRaises(ValueError):
            self.plan((c,),expected_head="0"*64)

    def test_no_configured_budget(self):
        with self.assertRaises(ValueError):
            self.plan((self.classification(),))


if __name__=="__main__":
    unittest.main()
