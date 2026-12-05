import copy
import json
import unittest

import test_marketing_reconciliation as fixtures
from intelligence.bif_reconciliation import project


class BifReconciliationTests(unittest.TestCase):
    archive_ref = "fixture-bif-reconciliation-test"
    setUp = fixtures.MarketingReconciliationTests.setUp
    settle = fixtures.MarketingReconciliationTests.settle

    def project(self, attribution):
        return project(self.ledger,self.metrics,attribution,
                       expected_head=self.ledger.snapshot()["head_sha256"])

    def test_consistent_mature_cohort_and_privacy(self):
        a = self.settle()
        before = self.ledger.snapshot()
        out = self.project(a)
        self.assertEqual(self.ledger.snapshot(),before)
        self.assertEqual(out["simulated_totals"]["contribution_minor"],-200000)
        self.assertEqual(out["simulated_comparison"]["simulated_net_minor"],-200000)
        self.assertEqual(out["simulated_totals"]["placed_orders"],3)
        self.assertEqual(out["simulated_paid"]["retained_orders"],1)
        self.assertEqual(out["simulated_nonpaid"]["ambiguous"]["failed_delivery_orders"],1)
        self.assertEqual(out["simulated_nonpaid"]["organic"]["returned_orders"],1)
        self.assertEqual(out["simulated_ratios"]["paid_retained_cpa_minor"],
                         {"numerator":600000,"denominator":1})
        self.assertIsNone(out["observed_metrics"])
        self.assertFalse(out["baa_purchase_verified"])
        self.assertFalse(out["source_authenticated"])
        self.assertFalse(out["commercial_authorized"])
        self.assertFalse(out["score_updated"])
        for key in (*self.keys,"settle-0","dropify.7.12","exp-1"):
            self.assertNotIn(key,json.dumps(out))
        self.assertEqual(out,self.project(dict(a,rows=list(reversed(a["rows"])))))

    def test_missing_and_mismatched_evidence(self):
        with self.assertRaises(ValueError):
            self.project({})
        a = self.settle()
        with self.assertRaises(ValueError):
            project(self.ledger,self.metrics,a,expected_head="0"*64)
        for key,value in (("complete",False),("ledger_revision",2),
                          ("sales_sha256","0"*64),("metrics_sha256","0"*64)):
            with self.assertRaises(ValueError):
                self.project(dict(a,**{key:value}))
        changed=copy.deepcopy(a)
        changed["rows"].pop()
        with self.assertRaises(ValueError):
            self.project(changed)

    def test_no_orders_does_not_hide_spend(self):
        out = self.project(self.settle(zero=True))
        self.assertEqual(out["simulated_totals"]["contribution_minor"],-700000)
        self.assertEqual(out["simulated_totals"]["ad_spend_minor"],600000)
        self.assertIsNone(out["simulated_ratios"]["paid_retained_cpa_minor"])
        self.assertIsNone(out["simulated_ratios"]["retained_rate"])

    def test_other_archive_rejected(self):
        self.ledger.archive_ref="commercial"
        with self.assertRaisesRegex(ValueError,"Dedicated synthetic"):
            project(self.ledger,self.metrics,{},expected_head="0"*64)


if __name__ == "__main__":
    unittest.main()
