from datetime import timedelta
import unittest

import test_bif_learning as fixtures
from intelligence.bif_budget import configure, reserve, settle, view
from intelligence.bif_experiments import SimulationBudget
from intelligence.experiment_ledger import ExperimentLedger


class BifBudgetTests(unittest.TestCase):
    setUp = fixtures.BifLearningTests.setUp
    preview = fixtures.BifLearningTests.preview
    record = fixtures.BifLearningTests.record
    outcome = fixtures.BifLearningTests.outcome

    def configure(self, spend=100000, loss=500000):
        return configure(self.ledger, expected_revision=0, actor_ref="fixture-owner",
                         policy_ref="fixture-budget", budget=SimulationBudget(spend,loss))

    def reserve(self, revision=1, offset=1, ledger=None):
        return reserve(ledger or self.ledger,self.reviews,self.funnel,self.run,self.ident,
                       self.assumptions,budget=self.budget,
                       expected_review_sha256=self.event["sha256"],
                       expected_revision=revision,actor_ref="fixture-operator",
                       starts_on=(self.clock.date()+timedelta(days=offset)).isoformat(),
                       ends_on=(self.clock.date()+timedelta(days=offset+4)).isoformat())

    def view(self):
        return view(self.ledger,expected_head=self.ledger.snapshot()["head_sha256"])

    def settle(self, entry, revision=2, **changes):
        registered=next(e["data"] for e in self.ledger.snapshot()["events"]
                        if e["kind"]=="registered" and
                        e["data"]["baseline"]["experiment_ref"]==entry["experiment_ref"])
        return settle(self.ledger,entry["experiment_ref"],expected_revision=revision,
                      expected_baseline_sha256=registered["baseline_sha256"],
                      actor_ref="fixture-reconciler",outcome=self.outcome(**changes))

    def test_unconfigured_and_immutable(self):
        self.assertIsNone(self.view()["hypothetical_totals"])
        with self.assertRaises(ValueError):
            self.reserve(revision=0)
        self.configure()
        with self.assertRaises(ValueError):
            configure(self.ledger,expected_revision=1,actor_ref="fixture-owner",
                      policy_ref="fixture-other",budget=SimulationBudget(1,1))
        self.assertEqual(self.ledger.snapshot()["revision"],1)

    def test_exact_caps_concurrent_and_duplicate(self):
        self.configure()
        self.reserve()
        other=ExperimentLedger(self.path.parent/"learning.sqlite",archive_ref=self.archive,
                               clock=lambda:self.clock)
        self.addCleanup(other.close)
        self.event=self.record(event_id="fixture-review-2")
        with self.assertRaises(ValueError):
            self.reserve(revision=1,offset=5,ledger=other)
        self.reserve(revision=2,offset=5,ledger=other)
        totals=self.view()["hypothetical_totals"]
        self.assertEqual(totals["reserved_spend_minor"],100000)
        self.assertEqual(totals["reserved_loss_minor"],500000)
        self.assertEqual(totals["available_spend_minor"],0)
        self.assertEqual(totals["available_loss_minor"],0)
        self.event=self.record(event_id="fixture-review-3")
        with self.assertRaises(ValueError):
            self.reserve(revision=3,offset=9)
        self.assertEqual(self.ledger.snapshot()["revision"],3)

    def test_independent_loss_limit(self):
        self.configure(spend=100000,loss=249999)
        with self.assertRaises(ValueError):
            self.reserve()
        self.assertEqual(self.ledger.snapshot()["revision"],1)

    def test_settlement_and_no_profit_replenishment(self):
        self.configure()
        entry=self.reserve()
        self.clock+=timedelta(days=19)
        self.settle(entry)
        b=self.view()
        t=b["hypothetical_totals"]
        self.assertEqual(t["consumed_spend_minor"],50000)
        self.assertEqual(t["consumed_loss_minor"],0)
        self.assertEqual(t["available_spend_minor"],50000)
        self.assertEqual(t["available_loss_minor"],500000)
        self.assertEqual(t["reserved_spend_minor"],0)
        self.assertEqual(b["hypothetical_products"][entry["product_ref"]]["consumed_spend_minor"],50000)
        self.assertIsNone(b["actual_cash_available_minor"])
        self.assertFalse(b["spend_authorized"])
        with self.assertRaises(ValueError):
            self.settle(entry,revision=3)

    def test_overrun_preserved_and_frozen(self):
        self.configure()
        entry=self.reserve()
        self.clock+=timedelta(days=19)
        self.settle(entry,ad_spend_minor=900000)
        b=self.view()
        self.assertEqual(b["status"],"frozen-for-review")
        self.assertEqual(b["hypothetical_totals"]["consumed_spend_minor"],900000)
        self.assertEqual(b["hypothetical_totals"]["spend_deficit_minor"],800000)
        self.assertEqual(b["hypothetical_totals"]["consumed_loss_minor"],610000)
        self.assertEqual(b["hypothetical_totals"]["loss_deficit_minor"],110000)
        self.assertEqual(len(b["breaches"]),4)
        self.assertFalse(b["execution_authorized"])
        self.assertEqual(self.ledger.snapshot()["revision"],3)

    def test_pending_does_not_expire(self):
        self.configure()
        self.reserve()
        self.clock+=timedelta(days=100)
        self.assertEqual(self.view()["hypothetical_totals"]["reserved_spend_minor"],50000)
        with self.assertRaises(ValueError):
            view(self.ledger,expected_head="0"*64)


if __name__ == "__main__":
    unittest.main()
