from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

from intelligence.experiment_ledger import ExperimentLedger, Conflict
from test_campaign_economics import fixture
from test_experiment_learning import experiment


class ExperimentBudgetTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/"budget.sqlite"
        self.now=datetime(2026,10,1,tzinfo=timezone.utc)
        self.ledger=ExperimentLedger.initialize(self.path,archive_ref="budget-fixture",maturity_days=14,clock=lambda:self.now)
        self.addCleanup(self.ledger.close)

    def configure(self, spend=32000000, loss=72000000, revision=0):
        return self.ledger.configure_budget(revision,actor_ref="owner",policy_ref="test-policy",
                                             direct_spend_minor=spend,loss_minor=loss)

    def register(self, revision, eid="a", ledger=None, start="2026-10-02",end="2026-10-12"):
        return (ledger or self.ledger).register(revision,actor_ref="operator",experiment_ref=eid,
            product_ref="product-"+eid,attribution_ref="attribution-"+eid,
            starts_on=start,ends_on=end,campaign=fixture())

    def settle(self, revision, eid="a", **changes):
        baseline=next(e["data"]["baseline_sha256"] for e in self.ledger.snapshot()["events"]
                      if e["kind"]=="registered" and e["data"]["baseline"]["experiment_ref"]==eid)
        actual=experiment()["actual"].copy()
        actual.pop("recorded_on")
        actual["evidence_ref"]="outcome-"+eid
        actual.update(changes)
        return self.ledger.reconcile(revision,actor_ref="reviewer",experiment_ref=eid,
                                      expected_baseline_sha256=baseline,actual=actual)

    def budget(self):
        return self.ledger.snapshot()["budget"]

    def mature(self):
        self.now=datetime(2026,10,26,tzinfo=timezone.utc)

    def test_exact_caps_and_no_double_reservation(self):
        self.configure()
        self.register(1)
        self.register(2,"b")
        b=self.budget()
        self.assertEqual((b["reserved_spend_minor"],b["reserved_loss_minor"]),(32000000,72000000))
        self.assertEqual((b["available_spend_minor"],b["available_loss_minor"]),(0,0))
        self.assertEqual(len(b["reservations"]),2)
        with self.assertRaises(ValueError):
            self.register(3,"c")
        self.assertEqual(self.ledger.snapshot()["revision"],3)

    def test_either_cap_blocks_atomic_registration(self):
        for key in ("spend","loss"):
            path=self.path.with_name(key+".sqlite")
            l=ExperimentLedger.initialize(path,archive_ref="budget-fixture",maturity_days=14,clock=lambda:self.now)
            try:
                l.configure_budget(0,actor_ref="owner",policy_ref="p",
                    direct_spend_minor=15999999 if key=="spend" else 16000000,
                    loss_minor=35999999 if key=="loss" else 36000000)
                with self.assertRaises(ValueError):
                    self.register(1,ledger=l)
                self.assertEqual(l.snapshot()["experiments"],[])
                self.assertEqual(l.snapshot()["revision"],1)
            finally:
                l.close()

    def test_two_connections_stale_revision(self):
        self.configure(16000000,36000000)
        other=ExperimentLedger(self.path,archive_ref="budget-fixture",clock=lambda:self.now)
        try:
            self.register(1)
            with self.assertRaises(Conflict):
                self.register(1,"b",ledger=other)
            with self.assertRaises(ValueError):
                self.register(2,"b",ledger=other)
            self.assertEqual(other.snapshot()["budget"],self.budget())
        finally:
            other.close()

    def test_settlement_consumes_and_releases_unused(self):
        self.configure()
        self.register(1)
        self.mature()
        self.settle(2)
        b=self.budget()
        self.assertEqual(b["consumed_spend_minor"],15600000)
        self.assertEqual(b["consumed_loss_minor"],600000)
        self.assertEqual(b["reserved_spend_minor"],0)
        self.assertEqual(b["reserved_loss_minor"],0)
        self.assertEqual(b["available_spend_minor"],16400000)
        self.assertEqual(b["available_loss_minor"],71400000)
        self.assertEqual(b["reservations"]["a"]["released_spend_minor"],400000)
        self.assertEqual(b["reservations"]["a"]["released_loss_minor"],35400000)
        self.register(3,"b",start="2026-10-27",end="2026-11-06")
        self.assertEqual(self.budget()["available_spend_minor"],400000)

    def test_profit_does_not_replenish_spend_or_loss(self):
        self.configure()
        self.register(1)
        self.register(2,"b")
        self.mature()
        self.settle(3)
        self.settle(4,"b",retained_revenue_minor=90000000)
        b=self.budget()
        self.assertEqual(b["consumed_loss_minor"],600000)
        self.assertEqual(b["consumed_spend_minor"],31200000)
        self.assertEqual(b["available_spend_minor"],800000)
        self.assertEqual(b["available_loss_minor"],71400000)

    def test_overrun_records_truth_and_freezes(self):
        self.configure(16000000,36000000)
        self.register(1)
        self.mature()
        self.settle(2,ad_spend_minor=50000000)
        b=self.budget()
        self.assertEqual(b["consumed_spend_minor"],51200000)
        self.assertEqual(b["consumed_loss_minor"],36200000)
        self.assertEqual(b["spend_deficit_minor"],35200000)
        self.assertEqual(b["loss_deficit_minor"],200000)
        self.assertEqual(b["status"],"frozen-for-review")
        self.assertEqual(len(b["breaches"]),4)
        self.assertEqual(self.ledger.snapshot()["revision"],3)
        with self.assertRaises(ValueError):
            self.register(3,"b",start="2026-10-27",end="2026-11-06")

    def test_individual_overrun_freezes_even_with_capacity(self):
        self.configure(100000000,100000000)
        self.register(1)
        self.mature()
        self.settle(2,ad_spend_minor=16000000)
        b=self.budget()
        self.assertEqual(b["status"],"frozen-for-review")
        self.assertGreater(b["available_spend_minor"],0)
        self.assertEqual([x["code"] for x in b["breaches"]],["reservation-spend-exceeded"])

    def test_pending_never_expires_or_releases(self):
        self.configure()
        self.register(1)
        self.now=datetime(2027,1,1,tzinfo=timezone.utc)
        b=self.budget()
        self.assertEqual(b["reserved_spend_minor"],16000000)
        self.assertEqual(b["reserved_loss_minor"],36000000)
        self.assertEqual(b["reservations"]["a"]["state"],"reserved")

    def test_policy_immutable_and_unbudgeted_legacy(self):
        self.assertEqual(self.budget()["status"],"review-only-unbudgeted")
        self.register(0)
        with self.assertRaises(ValueError):
            self.configure(revision=1)
        self.assertEqual(self.budget()["status"],"review-only-unbudgeted")

    def test_reconfigure_and_invalid_caps_rejected(self):
        for val in (True,-1,10**12+1):
            with self.assertRaises(ValueError):
                self.configure(spend=val)
        self.configure()
        with self.assertRaises(ValueError):
            self.configure(revision=1)
        self.assertEqual(self.ledger.snapshot()["revision"],1)

    def test_invalid_settlement_preserves_reservation(self):
        self.configure()
        self.register(1)
        with self.assertRaises(ValueError):
            self.settle(2)
        self.mature()
        with self.assertRaises(ValueError):
            self.settle(2,placed_orders=999)
        self.assertEqual(self.budget()["reserved_spend_minor"],16000000)
        self.assertEqual(self.ledger.snapshot()["revision"],2)
        self.assertFalse(self.budget()["spend_authorized"])


if __name__=="__main__":
    unittest.main()
