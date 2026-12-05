from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest

import test_bif_reviews as fixtures
from test_research_local_census import NOW
from intelligence.bif_learning import freeze, reconcile, learning
from intelligence.experiment_ledger import ExperimentLedger
from intelligence.bif_experiments import SimulationBudget


class BifLearningTests(unittest.TestCase):
    def setUp(self):
        fixtures.BifReviewTests.setUp(self)
        self.clock = datetime.fromtimestamp(NOW, timezone.utc)
        self.archive = "fixture-bif-learning-test"
        self.ledger = ExperimentLedger.initialize(self.path.parent/"learning.sqlite",
                        archive_ref=self.archive, maturity_days=14, clock=lambda:self.clock)
        self.addCleanup(self.ledger.close)
        self.event = self.record()

    preview = fixtures.BifReviewTests.preview
    record = fixtures.BifReviewTests.record

    def freeze(self, **changes):
        args = dict(budget=self.budget, expected_review_sha256=self.event["sha256"],
                    expected_revision=0, actor_ref="fixture-operator",
                    starts_on=(self.clock.date()+timedelta(days=1)).isoformat(),
                    ends_on=(self.clock.date()+timedelta(days=5)).isoformat())
        args.update(changes)
        return freeze(self.ledger,self.reviews,self.funnel,self.run,self.ident,self.assumptions,**args)

    def outcome(self, **changes):
        value = dict(evidence_ref="fixture-settlement-1", reconciled=True,
                     placed_orders=10, retained_orders=8, failed_delivery_orders=1, returned_orders=1,
                     retained_revenue_minor=800000, retained_cost_minor=480000,
                     failed_delivery_loss_minor=10000, return_loss_minor=20000,
                     ad_spend_minor=50000, fixed_test_cost_minor=0)
        value.update(changes)
        return value

    def settle(self, entry, revision=1, **changes):
        events = self.ledger.snapshot()["events"]
        registered = next(e["data"] for e in events if e["kind"]=="registered"
                          and e["data"]["baseline"]["experiment_ref"]==entry["experiment_ref"])
        return reconcile(self.ledger, entry["experiment_ref"], expected_revision=revision,
                         expected_baseline_sha256=registered["baseline_sha256"],
                         actor_ref="fixture-reconciler", outcome=self.outcome(**changes))

    def test_freeze_and_mature(self):
        entry = self.freeze()
        self.assertFalse(entry["execution_authorized"])
        pending = learning(self.ledger,self.ident)
        self.assertIsNone(pending["simulated_summary"])
        self.assertEqual(pending["experiments"][0]["status"],"awaiting-maturity")
        self.assertIsNone(pending["experiments"][0]["simulated_outcome"])
        with self.assertRaises(ValueError):
            self.settle(entry)
        self.clock += timedelta(days=19)
        self.settle(entry)
        result = learning(self.ledger,self.ident)
        self.assertEqual(result["simulated_completed_count"],1)
        self.assertEqual(result["experiments"][0]["comparison"]["simulated_net_minor"],240000)
        self.assertIsNone(result["observed_metrics"])
        self.assertIsNone(result["simulated_summary"])
        self.assertFalse(result["score_updated"])
        with self.assertRaises(ValueError):
            self.settle(entry, revision=2)

    def test_two_complete_nonoverlapping(self):
        first = self.freeze()
        self.event = self.record(event_id="fixture-review-2")
        second = self.freeze(expected_revision=1,
                             starts_on=(self.clock.date()+timedelta(days=5)).isoformat(),
                             ends_on=(self.clock.date()+timedelta(days=9)).isoformat())
        self.clock += timedelta(days=23)
        self.settle(first,revision=2)
        self.assertIsNone(learning(self.ledger,self.ident)["simulated_summary"])
        self.settle(second,revision=3,evidence_ref="fixture-settlement-2")
        result = learning(self.ledger,self.ident)
        self.assertEqual(result["status"],"fixture-descriptive-review")
        self.assertEqual(result["simulated_summary"]["simulated_net_minor"],480000)
        self.assertFalse(result["forecast_validated"])

    def test_scope_and_replay(self):
        first = self.freeze()
        with self.assertRaises(ValueError):
            self.freeze(expected_revision=1)
        self.clock += timedelta(days=19)
        for changes in (dict(evidence_ref="observed"),dict(placed_orders=31),
                        dict(returned_orders=0),dict(reconciled=False)):
            with self.assertRaises(ValueError):
                self.settle(first,**changes)
        self.assertEqual(self.ledger.snapshot()["revision"],1)
        other = ExperimentLedger.initialize(self.path.parent/"other.sqlite",
                        archive_ref="commercial",maturity_days=14,clock=lambda:self.clock)
        self.addCleanup(other.close)
        with self.assertRaises(ValueError):
            learning(other,self.ident)

    def test_changed_review_blocks_registration(self):
        with self.assertRaises(ValueError):
            self.freeze(expected_review_sha256="0"*64)
        with self.assertRaises(ValueError):
            self.freeze(budget=SimulationBudget(0,0))
        self.reviews.revoke(self.ident,event_id="fixture-revoke",actor_ref="fixture-reviewer",
                            reason_ref="fixture-withdraw",expected_previous=self.event["sha256"],now=NOW)
        with self.assertRaises(ValueError):
            self.freeze()
        self.assertEqual(self.ledger.snapshot()["revision"],0)


if __name__ == "__main__":
    unittest.main()
