from datetime import datetime,timezone,timedelta
from pathlib import Path
import tempfile
import unittest

from intelligence.experiment_ledger import ExperimentLedger, Conflict
from intelligence.product_lifecycle import transition, hash_value
from intelligence.operational_evaluation import evaluate
from test_commercial_action import good
from test_campaign_economics import fixture


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"ledger.sqlite"
        self.now=datetime(2026,11,29,tzinfo=timezone.utc)
        self.ledger=ExperimentLedger.initialize(self.path,archive_ref="lifecycle",maturity_days=14,clock=lambda:self.now)
        self.addCleanup(self.ledger.close)
        self.ledger.configure_budget(0,actor_ref="owner",policy_ref="budget",direct_spend_minor=60000000,loss_minor=150000000)
        g=good()
        self.product=g["product_ref"]
        self.config={"schedule_ref":"lifecycle-review","policy_ref":"policy","interval_days":1,"first_due":"2026-11-29",
                     "products":[{"product_ref":self.product,"policy":{k:v for k,v in g["policy"].items() if not k.startswith("available_")},
                                  "operations":g["operations"],"demand":g["demand"],"next_plan":g["next_plan"]}]}

    def enroll(self,rev=1):
        return self.ledger.enroll_product(rev,actor_ref="reviewer",product_ref=self.product,
                                         decision_ref="enroll",discovery_ref="catalog-review")

    def change(self,action,rev,decision=None,config=None,sha=None):
        return self.ledger.transition_product(rev,actor_ref="reviewer",product_ref=self.product,
                    decision_ref=decision or action+"-"+str(rev),reason_ref="review",action=action,config=config,
                    expected_evaluation_sha256=sha)

    def approve(self,rev=2):
        p=self.ledger.lifecycle_preview(self.product,self.config)
        return self.change("approve-test",rev,config=self.config,sha=p["evaluation_sha256"])

    def row(self):
        return self.ledger.snapshot()["lifecycle"][self.product]

    def register(self,rev=3,product=None,campaign=None):
        return self.ledger.register(rev,actor_ref="operator",experiment_ref="new-test",
                     product_ref=product or self.product,attribution_ref="attr",
                     starts_on="2026-11-30",ends_on="2026-12-05",campaign=campaign or fixture())

    def test_enroll_and_approval_are_review_only(self):
        self.enroll()
        self.assertEqual(self.row()["state"],"discovered")
        self.approve()
        r=self.row()
        self.assertEqual(r["state"],"test-review-ready")
        self.assertTrue(r["approval_current"])
        self.assertFalse(r["spend_authorized"])
        self.assertFalse(r["execution_authorized"])
        self.assertEqual(self.ledger.snapshot()["budget"]["reserved_spend_minor"],0)

    def test_direct_registration_cannot_bypass(self):
        self.enroll()
        with self.assertRaisesRegex(ValueError,"fresh matching linked"):
            self.register(2)
        self.approve()
        with self.assertRaisesRegex(ValueError,"fresh matching linked"):
            self.register(3,campaign=self.config["products"][0]["next_plan"]["campaign"])
        self.assertEqual(self.ledger.snapshot()["revision"],3)

    def test_stale_digest_and_revision(self):
        self.enroll()
        p=self.ledger.lifecycle_preview(self.product,self.config)
        with self.assertRaisesRegex(ValueError,"changed since review"):
            self.change("approve-test",2,config=self.config,sha="0"*64)
        self.change("suspend",2)
        with self.assertRaises(Conflict):
            self.change("approve-test",2,config=self.config,sha=p["evaluation_sha256"])
        self.assertEqual(self.row()["state"],"suspended")

    def test_suspend_resume_and_unique_decisions(self):
        self.enroll()
        self.approve()
        self.change("suspend",3)
        self.assertIsNone(self.row()["approval"])
        with self.assertRaises(ValueError):
            self.approve(4)
        with self.assertRaisesRegex(ValueError,"duplicate"):
            self.change("resume",4,decision="enroll")
        self.change("resume",4)
        self.assertEqual(self.row()["state"],"review-pending")
        self.approve(5)
        self.assertTrue(self.row()["approval_current"])

    def test_approval_expires_with_date_or_any_event(self):
        self.enroll()
        self.approve()
        self.now+=timedelta(days=1)
        self.assertFalse(self.row()["approval_current"])
        self.now-=timedelta(days=1)
        self.ledger.enroll_product(3,actor_ref="reviewer",product_ref="other",decision_ref="other-discovery",discovery_ref="catalog")
        self.assertFalse(self.row()["approval_current"])

    def test_legacy_product_can_enroll_with_pending_history(self):
        self.register(1)
        self.enroll(2)
        self.assertEqual(self.row()["state"],"testing")
        self.assertEqual(self.row()["pending"],["new-test"])
        self.change("suspend",3)
        with self.assertRaisesRegex(ValueError,"pending"):
            self.change("resume",4)
        self.now=datetime(2026,12,19,tzinfo=timezone.utc)
        base=self.ledger.snapshot()["events"][1]["data"]
        actual=dict(evidence_ref="actual",reconciled=True,placed_orders=0,retained_orders=0,failed_delivery_orders=0,
                    returned_orders=0,retained_revenue_minor=0,retained_cost_minor=0,failed_delivery_loss_minor=0,
                    return_loss_minor=0,ad_spend_minor=0,fixed_test_cost_minor=0)
        self.ledger.reconcile(4,actor_ref="reviewer",experiment_ref="new-test",expected_baseline_sha256=base["baseline_sha256"],actual=actual)
        self.assertEqual(self.row()["pending"],[])
        self.assertEqual(self.row()["state"],"suspended")
        self.change("resume",5)
        self.assertEqual(self.row()["state"],"review-pending")

    def test_scale_discard_require_recommendation(self):
        self.enroll()
        p=self.ledger.lifecycle_preview(self.product,self.config)
        for action in ("approve-scale-review","discard","optimize"):
            with self.assertRaises(ValueError):
                self.change(action,2,config=self.config,sha=p["evaluation_sha256"])
        self.assertEqual(self.ledger.snapshot()["revision"],2)

    def test_positive_transition_contract(self):
        p=self.ledger.lifecycle_preview(self.product,self.config)["evaluation"]
        row=p["rows"][0]
        row.update(recommendation="scale",evidence_gaps=[],risk_flags=[])
        target,sha=transition("review-pending","approve-scale-review",[],p,self.config)
        self.assertEqual(target,"scale-review-ready")
        self.assertEqual(sha,hash_value(self.config["products"][0]["next_plan"]["campaign"]))
        row["recommendation"]="discard"
        self.assertEqual(transition("review-pending","discard",[],p,self.config),("discarded",None))
        with self.assertRaises(ValueError):
            transition("discarded","resume",[],None,None)

    def test_reopen_replays_same_decision(self):
        self.enroll()
        self.approve()
        second=ExperimentLedger(self.path,archive_ref="lifecycle",clock=lambda:self.now)
        try:
            self.assertEqual(second.snapshot()["lifecycle"],self.ledger.snapshot()["lifecycle"])
        finally:
            second.close()


    def test_linked_approval_and_reservation_atomic(self):
        from test_experiment_evidence import ExperimentEvidenceTests
        case=ExperimentEvidenceTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.configure()
        ledger=case.ledger
        product="dropify.7.96"
        config=self.config
        config["first_due"]=case.now.date().isoformat()
        row=config["products"][0]
        row["product_ref"]=product
        row["operations"]["reviewed_on"]=config["first_due"]
        row["demand"].update(product_ref=product,as_of=config["first_due"])
        row["next_plan"].update(product_ref=product,reviewed_on=config["first_due"],campaign=case.campaign)
        ledger.enroll_product(1,actor_ref="reviewer",product_ref=product,decision_ref="enroll",discovery_ref="catalog")
        p=ledger.lifecycle_preview(product,config)
        ledger.transition_product(2,actor_ref="reviewer",product_ref=product,decision_ref="approve",reason_ref="review",
                                  action="approve-test",config=config,expected_evaluation_sha256=p["evaluation_sha256"])
        case.register(3)
        s=ledger.snapshot()
        self.assertEqual(s["lifecycle"][product]["state"],"testing")
        self.assertEqual(s["lifecycle"][product]["pending"],["test-1"])
        self.assertEqual(s["budget"]["reserved_spend_minor"],2000000)
        self.assertFalse(s["lifecycle"][product]["approval_current"])
        case.now=datetime(2026,12,21,tzinfo=timezone.utc)
        actual=dict(evidence_ref="actual",reconciled=True,placed_orders=0,retained_orders=0,
                    failed_delivery_orders=0,returned_orders=0,retained_revenue_minor=0,
                    retained_cost_minor=0,failed_delivery_loss_minor=0,return_loss_minor=0,
                    ad_spend_minor=0,fixed_test_cost_minor=0)
        ledger.reconcile(4,actor_ref="reviewer",experiment_ref="test-1",
                         expected_baseline_sha256=s["events"][-1]["data"]["baseline_sha256"],actual=actual)
        s=ledger.snapshot()
        self.assertEqual(s["lifecycle"][product]["state"],"review-pending")
        self.assertEqual(s["budget"]["reserved_spend_minor"],0)

if __name__=="__main__":
    unittest.main()
