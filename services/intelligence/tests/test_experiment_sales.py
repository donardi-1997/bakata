from datetime import datetime,timezone
from pathlib import Path
import copy
import tempfile
import unittest

from intelligence.experiment_ledger import ExperimentLedger
from intelligence.experiment_sales import digest
from test_campaign_economics import fixture


class SalesTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.now=datetime(2026,10,1,tzinfo=timezone.utc)
        self.ledger=ExperimentLedger.initialize(Path(temp.name)/"sales.sqlite",archive_ref="sales",maturity_days=14,clock=lambda:self.now)
        self.addCleanup(self.ledger.close)
        self.ledger.configure_budget(0,actor_ref="owner",policy_ref="p",direct_spend_minor=32000000,
                                     loss_minor=72000000,sales_required=True)
        for i,eid in enumerate(("a","b"),1):
            self.ledger.register(i,actor_ref="operator",experiment_ref=eid,product_ref="p"+eid,
                                 attribution_ref="attr-"+eid,starts_on="2026-10-02",ends_on="2026-10-12",campaign=fixture())
        self.now=datetime(2026,10,26,tzinfo=timezone.utc)

    def batch(self,eid="a"):
        order_keys=[str(i)*64 for i in (1,2,3)]
        s={"schema":"bakata-sales-orders-v1","currency":"COP","store_ref":"store","token_namespace":"a"*64,
           "product_ref":"p"+eid,"woo_product_id":"1" if eid=="a" else "2","mapping_ref":"map-"+eid,
           "attribution_ref":"attr-"+eid,"starts_on":"2026-10-02","ends_on":"2026-10-12",
           "captured_at":"2026-10-26T00:00:00+00:00","orders":[
               dict(order_ref=order_keys[0],placed_on="2026-10-03",status="completed",paid_date_present=True,total_minor=9000000,refund_minor=0),
               dict(order_ref=order_keys[1],placed_on="2026-10-04",status="cancelled",paid_date_present=False,total_minor=9000000,refund_minor=0),
               dict(order_ref=order_keys[2],placed_on="2026-10-05",status="refunded",paid_date_present=True,total_minor=9000000,refund_minor=9000000)]}
        r={"snapshot_sha256":digest(s),"evidence_ref":"outcome-"+eid,"coverage_ref":"coverage-"+eid,
           "advertising_ref":"ads-"+eid,"fixed_cost_ref":"fixed-"+eid,"complete":True,
           "ad_spend_minor":4500000,"fixed_test_cost_minor":1000000,"orders":[
               dict(order_ref=k,outcome=o,settlement_ref="settlement-"+eid+str(i),fulfillment_ref="fulfill-"+eid+str(i),
                    settled_revenue_minor=9000000 if i==0 else 0,net_cost_minor=c)
               for i,(k,o,c) in enumerate(zip(order_keys,("retained","failed-delivery-or-cancelled","returned"),(5000000,1500000,2000000)))]}
        return {"snapshot":s,"review":r}

    def settle(self,batch=None,eid="a",revision=3):
        batch=self.batch(eid) if batch is None else batch
        base=next(e["data"]["baseline_sha256"] for e in self.ledger.snapshot()["events"]
                  if e["kind"]=="registered" and e["data"]["baseline"]["experiment_ref"]==eid)
        return self.ledger.reconcile_sales(revision,actor_ref="reviewer",experiment_ref=eid,
                                          expected_baseline_sha256=base,batch=batch,expected_batch_sha256=digest(batch))

    def test_aggregate_and_budget(self):
        self.settle()
        s=self.ledger.snapshot()
        actual=s["events"][-1]["data"]["actual"]
        self.assertEqual((actual["placed_orders"],actual["retained_orders"],actual["failed_delivery_orders"],actual["returned_orders"]),(3,1,1,1))
        self.assertEqual(s["budget"]["consumed_spend_minor"],5500000)
        self.assertEqual(s["budget"]["consumed_loss_minor"],5000000)
        self.assertEqual(s["sales"]["unique_order_count"],3)
        self.assertFalse(s["sales"]["source_authenticated"])
        self.assertEqual(self.ledger.learning_input("pa",policy_ref="p",min_completed=2)["experiments"][0]["actual"],actual)

    def test_duplicate_order_across_experiments(self):
        self.settle()
        with self.assertRaisesRegex(ValueError,"Order already"):
            self.settle(eid="b",revision=4)
        self.assertEqual(self.ledger.snapshot()["revision"],4)

    def test_namespace_change_blocks(self):
        self.settle()
        b=self.batch("b")
        b["snapshot"]["token_namespace"]="b"*64
        b["review"]["snapshot_sha256"]=digest(b["snapshot"])
        with self.assertRaisesRegex(ValueError,"scope or token"):
            self.settle(b,eid="b",revision=4)

    def test_invalid_snapshot_and_review(self):
        for mutate in (lambda b:b["snapshot"].update(product_ref="wrong"),
                       lambda b:b["snapshot"]["orders"][0].update(status="processing"),
                       lambda b:b["snapshot"]["orders"][0].update(placed_on="2026-10-12"),
                       lambda b:b["snapshot"]["orders"][0].update(refund_minor=1),
                       lambda b:b["review"]["orders"][1].update(settled_revenue_minor=1),
                       lambda b:b["review"]["orders"].pop(),
                       lambda b:b["review"].update(complete=False)):
            b=self.batch()
            mutate(b)
            b["review"]["snapshot_sha256"]=digest(b["snapshot"])
            with self.assertRaises(ValueError):
                self.settle(b)
        self.assertEqual(self.ledger.snapshot()["revision"],3)

    def test_review_digest_and_maturity(self):
        b=self.batch()
        with self.assertRaises(ValueError):
            self.ledger.reconcile_sales(3,actor_ref="reviewer",experiment_ref="a",
                expected_baseline_sha256="0"*64,batch=b,expected_batch_sha256="0"*64)
        self.now=datetime(2026,10,25,tzinfo=timezone.utc)
        b["snapshot"]["captured_at"]="2026-10-25T00:00:00+00:00"
        b["review"]["snapshot_sha256"]=digest(b["snapshot"])
        with self.assertRaises(ValueError):
            self.settle(b)

    def test_zero_orders_still_consumes_ad_spend(self):
        b=self.batch()
        b["snapshot"]["orders"]=[]
        b["review"]["orders"]=[]
        b["review"]["snapshot_sha256"]=digest(b["snapshot"])
        self.settle(b)
        self.assertEqual(self.ledger.snapshot()["budget"]["consumed_loss_minor"],5500000)

    def test_manual_bypass_blocked(self):
        b=self.batch()
        from intelligence.experiment_sales import aggregate
        base=self.ledger.snapshot()["events"][1]["data"]
        actual=aggregate(b,base["baseline"],self.now)
        actual.pop("recorded_on")
        with self.assertRaisesRegex(ValueError,"Woo sales"):
            self.ledger.reconcile(3,actor_ref="reviewer",experiment_ref="a",
                expected_baseline_sha256=base["baseline_sha256"],actual=actual)
        self.assertEqual(self.ledger.snapshot()["revision"],3)


if __name__=="__main__":
    unittest.main()
