import copy
import unittest

from intelligence.marketing_evaluation import report
import test_marketing_reconciliation as reconciliation


class MarketingEvaluationTests(unittest.TestCase):
    setUp = reconciliation.MarketingReconciliationTests.setUp
    settle = reconciliation.MarketingReconciliationTests.settle

    def policy(self):
        return dict(policy_ref="policy-mkt",min_paid_orders=2,min_retained_bps=7000,
                    min_margin_bps=1000,max_uncertain_bps=1000,max_group_loss_minor=300000)

    def test_realized_metrics_and_no_false_winner(self):
        a=self.settle()
        out=report(self.ledger,self.metrics,a,self.policy())
        total=out["experiment"]
        self.assertEqual(total["contribution_minor"],-200000)
        self.assertEqual(total["recommendation"],"optimize-review")
        self.assertTrue(total["below_planned_stress"])
        self.assertEqual(total["paid_attributed"]["cpa_placed_minor"],{"numerator":600000,"denominator":1})
        self.assertEqual(total["paid_attributed"]["roas_retained"],{"numerator":15,"denominator":1})
        first=out["variants"][0]
        self.assertEqual(first["metrics"]["roas_retained"],{"numerator":45,"denominator":1})
        self.assertEqual(first["metrics"]["contribution_before_fixed_minor"],3800000)
        self.assertEqual(first["recommendation"],"hold-review")
        self.assertIn("insufficient-paid-orders",first["reasons"])
        self.assertIn("uncertain-attribution",first["reasons"])
        self.assertEqual(out["campaigns"][0]["metrics"]["ad_spend_minor"],400000)
        self.assertEqual(out["unallocated_fixed_test_cost_minor"],100000)
        self.assertFalse(out["winner_declared"])
        self.assertFalse(out["spend_authorized"])
        self.assertFalse(out["execution_authorized"])
        self.assertIsNone(first["metrics"]["roas_gross"])
        self.assertIsNone(first["metrics"]["delivery_rate"])

    def test_zero_orders_spend_and_loss_gate(self):
        a=self.settle(zero=True)
        out=report(self.ledger,self.metrics,a,self.policy())
        total=out["experiment"]
        self.assertEqual(total["contribution_minor"],-700000)
        self.assertIsNone(total["paid_attributed"]["cpa_placed_minor"])
        self.assertEqual(total["paid_attributed"]["roas_retained"],{"numerator":0,"denominator":1})
        self.assertEqual(out["campaigns"][0]["recommendation"],"suspend-review")
        self.assertEqual(out["campaigns"][1]["recommendation"],"hold-review")

    def test_loss_gate_overrides_coverage_and_sample(self):
        a=self.settle()
        p=dict(self.policy(),max_group_loss_minor=100000)
        out=report(self.ledger,self.metrics,a,p)
        self.assertEqual(out["variants"][1]["recommendation"],"suspend-review")
        self.assertEqual(out["experiment"]["recommendation"],"suspend-review")

    def test_policy_and_scope_validation(self):
        a=self.settle()
        for k,v in (("min_paid_orders",True),("min_paid_orders",41),("min_retained_bps",0),
                    ("max_uncertain_bps",10001),("min_margin_bps",False),
                    ("max_group_loss_minor",-1),("policy_ref","a@b"),("extra",1)):
            with self.subTest(key=k),self.assertRaises(ValueError):
                report(self.ledger,self.metrics,a,dict(self.policy(),**{k:v}))
        with self.assertRaises(ValueError):
            report(self.ledger,self.metrics,dict(a,ledger_revision=2),self.policy())

    def test_review_candidate_is_not_scale_authorization(self):
        a=self.settle()
        p=dict(self.policy(),min_paid_orders=1,max_uncertain_bps=10000)
        out=report(self.ledger,self.metrics,a,p)
        self.assertEqual(out["variants"][0]["recommendation"],"candidate-review")
        self.assertFalse(out["winner_declared"])
        self.assertFalse(out["causality_verified"])
        self.assertTrue(out["human_review_required"])
        self.assertEqual(out["experiment"]["recommendation"],"optimize-review")
        self.assertEqual(out,report(self.ledger,self.metrics,dict(a,rows=list(reversed(a["rows"]))),p))
