import json
import unittest
import test_marketing_reconciliation as fixture
from intelligence.marketing_center import export, encode

class MarketingCenterTests(unittest.TestCase):
    setUp = fixture.MarketingReconciliationTests.setUp
    settle = fixture.MarketingReconciliationTests.settle

    def test_projection_minimized_and_reconciled(self):
        a=self.settle()
        p=dict(policy_ref="mkt",min_paid_orders=2,min_retained_bps=7000,
               min_margin_bps=1000,max_uncertain_bps=1000,max_group_loss_minor=300000)
        d=export(self.ledger,self.metrics,a,p)
        self.assertEqual(d["totals"]["contribution_minor"],-200000)
        self.assertEqual(d["totals"]["ad_spend_minor"],600000)
        self.assertEqual(d["variants"][0]["impressions"],1000)
        self.assertEqual(d["variants"][0]["link_clicks"],50)
        self.assertEqual(d["variants"][0]["retained_orders"],1)
        self.assertEqual(d["nonpaid"][0]["classification"],"ambiguous")
        self.assertFalse(d["spend_authorized"])
        raw=encode(d)
        self.assertNotIn(self.keys[0],raw)
        self.assertNotIn("https://",raw)
        self.assertNotIn("settle-0",raw)
        self.assertEqual(json.loads(raw),d)
        self.assertEqual(d,export(self.ledger,self.metrics,dict(a,rows=list(reversed(a["rows"]))),p))

    def test_invalid_inputs_fail_closed(self):
        a=self.settle()
        p=dict(policy_ref="mkt",min_paid_orders=2,min_retained_bps=7000,
               min_margin_bps=1000,max_uncertain_bps=1000,max_group_loss_minor=300000)
        with self.assertRaises(ValueError):
            export(self.ledger,self.metrics,dict(a,ledger_revision=0),p)
        with self.assertRaises(ValueError):
            encode({"data":"x"*262144})
