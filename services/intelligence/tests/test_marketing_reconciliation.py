from datetime import datetime, timezone
from pathlib import Path
import copy
import json
import tempfile
import unittest

from intelligence.experiment_ledger import ExperimentLedger
from intelligence.experiment_sales import digest
from intelligence.marketing_metrics import report as metrics_report
from intelligence.marketing_reconciliation import report
from test_campaign_economics import fixture as campaign
from test_marketing_metrics import batch as metrics_batch


class MarketingReconciliationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.now = datetime(2026, 11, 30, tzinfo=timezone.utc)
        self.ledger = ExperimentLedger.initialize(Path(temp.name)/"mkt.sqlite",
            archive_ref=getattr(self,"archive_ref","marketing"), maturity_days=14, clock=lambda: self.now)
        self.addCleanup(self.ledger.close)
        self.metrics = metrics_batch()
        self.m = metrics_report(self.metrics)
        self.ledger.configure_budget(0, actor_ref="owner", policy_ref="budget",
                                     direct_spend_minor=32000000, loss_minor=72000000, sales_required=True)
        self.ledger.register(1, actor_ref="owner", experiment_ref="exp-1", product_ref="dropify.7.12",
            attribution_ref=self.m["manifest_sha256"], starts_on="2026-12-01",
            ends_on="2026-12-08", campaign=campaign())
        self.now = datetime(2026, 12, 22, tzinfo=timezone.utc)
        self.keys = [str(i)*64 for i in (1,2,3)]

    def settle(self, zero=False):
        orders = [] if zero else [
            dict(order_ref=self.keys[0], placed_on="2026-12-03", status="completed",
                 paid_date_present=True, total_minor=9000000, refund_minor=0),
            dict(order_ref=self.keys[1], placed_on="2026-12-04", status="cancelled",
                 paid_date_present=False, total_minor=9000000, refund_minor=0),
            dict(order_ref=self.keys[2], placed_on="2026-12-05", status="refunded",
                 paid_date_present=True, total_minor=9000000, refund_minor=9000000)]
        s = dict(schema="bakata-sales-orders-v1", currency="COP", store_ref="store",
                 token_namespace="a"*64, product_ref="dropify.7.12", woo_product_id="12",
                 mapping_ref="map-12", attribution_ref=self.m["manifest_sha256"],
                 starts_on="2026-12-01", ends_on="2026-12-08",
                 captured_at="2026-12-22T00:00:00+00:00", orders=orders)
        r = dict(snapshot_sha256=digest(s), evidence_ref="sales-1", coverage_ref="coverage-1",
                 advertising_ref=self.m["metrics_sha256"], fixed_cost_ref="fixed-1", complete=True,
                 ad_spend_minor=600000, fixed_test_cost_minor=100000,
                 orders=[] if zero else [
                     dict(order_ref=k, outcome=o, settlement_ref=f"settle-{i}",
                          fulfillment_ref=f"fulfill-{i}", settled_revenue_minor=9000000 if i==0 else 0,
                          net_cost_minor=c)
                     for i,(k,o,c) in enumerate(zip(self.keys,
                         ("retained","failed-delivery-or-cancelled","returned"),
                         (5000000,1500000,2000000)))])
        b = dict(snapshot=s, review=r)
        base = self.ledger.snapshot()["events"][1]["data"]["baseline_sha256"]
        self.ledger.reconcile_sales(2, actor_ref="reviewer", experiment_ref="exp-1",
                                    expected_baseline_sha256=base,batch=b,expected_batch_sha256=digest(b))
        snap=self.ledger.snapshot()
        rows=[] if zero else [
            dict(order_ref=self.keys[0], classification="paid", evidence_ref="attribution-1",
                 campaign_ref="c-1", variant_ref="v-1", click_utc="2026-12-02T00:00:00Z",
                 placed_utc="2026-12-03T00:00:00Z"),
            dict(order_ref=self.keys[1], classification="ambiguous", evidence_ref="attribution-2",
                 campaign_ref=None, variant_ref=None, click_utc=None, placed_utc=None),
            dict(order_ref=self.keys[2], classification="organic", evidence_ref="attribution-3",
                 campaign_ref=None, variant_ref=None, click_utc=None, placed_utc=None)]
        return dict(version="marketing-reconciliation-v1", archive_ref=self.ledger.archive_ref,
                    ledger_revision=snap["revision"], ledger_head_sha256=snap["head_sha256"],
                    manifest_sha256=self.m["manifest_sha256"], metrics_sha256=self.m["metrics_sha256"],
                    sales_sha256=digest(b), review_ref="review-attribution", coverage_ref="coverage-attribution",
                    complete=True, rows=rows)

    def test_real_ledger_projection_and_privacy(self):
        a=self.settle()
        before=self.ledger.snapshot()
        out=report(self.ledger,self.metrics,a)
        self.assertEqual(before,self.ledger.snapshot())
        self.assertEqual(out["totals"]["placed_orders"],3)
        self.assertEqual(out["totals"]["retained_orders"],1)
        self.assertEqual(out["totals"]["returned_orders"],1)
        self.assertEqual(out["totals"]["failed_delivery_orders"],1)
        self.assertEqual(out["totals"]["contribution_minor"],-200000)
        self.assertEqual(out["paid_variants"][0]["outcomes"]["retained_orders"],1)
        self.assertEqual(out["paid_variants"][0]["ad_spend_minor"],200000)
        self.assertEqual(out["nonpaid"]["ambiguous"]["failed_delivery_orders"],1)
        self.assertEqual(out["nonpaid"]["organic"]["returned_orders"],1)
        self.assertEqual(out["unallocated_fixed_test_cost_minor"],100000)
        self.assertFalse(out["source_authenticated"])
        self.assertFalse(out["spend_authorized"])
        self.assertFalse(out["causality_verified"])
        self.assertNotIn(self.keys[0],json.dumps(out))
        self.assertNotIn("settle-0",json.dumps(out))
        self.assertEqual(out,report(self.ledger,self.metrics,dict(a,rows=list(reversed(a["rows"])))))

    def test_missing_pending_or_mismatched_ledger_fails_closed(self):
        with self.assertRaises(ValueError): report(self.ledger,self.metrics,{})
        a=self.settle()
        for key,value in [("ledger_revision",2),("ledger_head_sha256","0"*64),("sales_sha256","0"*64),
                          ("metrics_sha256","0"*64),("manifest_sha256","0"*64),("complete",False),
                          ("archive_ref","wrong")]:
            with self.subTest(key=key),self.assertRaises(ValueError):
                report(self.ledger,self.metrics,dict(a,**{key:value}))
        changed=copy.deepcopy(self.metrics)
        changed["rows"][0]["spend_minor"]+=1
        with self.assertRaises(ValueError): report(self.ledger,changed,a)

    def test_rejects_omissions_duplicates_and_unknown_variants(self):
        a=self.settle()
        for change in ("missing","duplicate","foreign","variant","evidence","nonpaid-variant","unknown-class"):
            bad=copy.deepcopy(a); rows=bad["rows"]
            if change=="missing": rows.pop()
            if change=="duplicate": rows[1]=dict(rows[0],evidence_ref="other")
            if change=="foreign": rows[0]["order_ref"]="9"*64
            if change=="variant": rows[0]["variant_ref"]="unknown"
            if change=="evidence": rows[1]["evidence_ref"]=rows[0]["evidence_ref"]
            if change=="nonpaid-variant": rows[1]["variant_ref"]="v-1"
            if change=="unknown-class": rows[1]["classification"]="paid-social"
            with self.subTest(change=change),self.assertRaises(ValueError): report(self.ledger,self.metrics,bad)

    def test_rejects_inconsistent_click_and_order_times(self):
        a=self.settle()
        for key,value in [("click_utc","2026-12-04T00:00:00Z"),
                          ("click_utc","2026-11-30T23:59:59Z"),
                          ("placed_utc","2026-12-04T00:00:00Z"),
                          ("placed_utc","2026-12-03T00:00:00+00:00"),
                          ("click_utc",None)]:
            bad=copy.deepcopy(a);bad["rows"][0][key]=value
            with self.subTest(key=key,value=value),self.assertRaises(ValueError):
                report(self.ledger,self.metrics,bad)

    def test_zero_orders_retains_spend_and_loss(self):
        a=self.settle(zero=True)
        out=report(self.ledger,self.metrics,a)
        self.assertEqual(out["totals"]["placed_orders"],0)
        self.assertEqual(out["totals"]["ad_spend_minor"],600000)
        self.assertEqual(out["totals"]["contribution_minor"],-700000)
        self.assertEqual(out["paid_variants"][0]["outcomes"]["placed_orders"],0)

    def test_rejects_fake_ledger(self):
        with self.assertRaises(ValueError): report({},self.metrics,{})
