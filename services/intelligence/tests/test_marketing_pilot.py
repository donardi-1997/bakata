import copy
from datetime import datetime, timezone, timedelta
import unittest

from intelligence.marketing_attribution import report as manifest_report
from intelligence.marketing_pilot import report
from test_experiment_evidence import ExperimentEvidenceTests
from test_product_lifecycle import LifecycleTests
from test_marketing_attribution import fixture


class MarketingPilotTests(unittest.TestCase):
    def setUp(self):
        self.case=ExperimentEvidenceTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.ledger=self.case.ledger
        self.product="dropify.7.96"
        self.ledger.configure_budget(0,actor_ref="owner",policy_ref="budget",
            direct_spend_minor=2000000,loss_minor=5000000,evidence_required=True,sales_required=True)
        life=LifecycleTests()
        self.addCleanup(life.doCleanups)
        life.setUp()
        cfg=life.config
        cfg["first_due"]=self.case.now.date().isoformat()
        row=cfg["products"][0]
        row["product_ref"]=self.product
        row["operations"]["reviewed_on"]=cfg["first_due"]
        row["demand"].update(product_ref=self.product,as_of=cfg["first_due"])
        row["next_plan"].update(product_ref=self.product,reviewed_on=cfg["first_due"],campaign=self.case.campaign)
        self.ledger.enroll_product(1,actor_ref="reviewer",product_ref=self.product,
                                   decision_ref="enroll",discovery_ref="catalog")
        p=self.ledger.lifecycle_preview(self.product,cfg)
        self.ledger.transition_product(2,actor_ref="reviewer",product_ref=self.product,
            decision_ref="approve",reason_ref="review",action="approve-test",config=cfg,
            expected_evaluation_sha256=p["evaluation_sha256"])
        m=fixture()
        m.update(product_ref=self.product,experiment_ref="test-1",
            start_utc="2026-11-27T00:00:00Z",end_utc="2026-12-07T00:00:00Z")
        sha=manifest_report(m)["manifest_sha256"]
        self.case.register(3,attribution_ref=sha)
        self.case.now=datetime(2026,11,27,0,5,tzinfo=timezone.utc)
        s=self.ledger.snapshot()
        self.config=dict(version="marketing-pilot-v1",mode="offline-rehearsal",pilot_ref="pilot-1",
            archive_ref=s["archive_ref"],ledger_revision=s["revision"],ledger_head_sha256=s["head_sha256"],
            reviewed_at_utc="2026-11-27T00:00:00Z",review_ref="pilot-review",account_ref="account-review",
            account_cap_minor=1000000,controls={k:"fixture-"+k for k in
            ("privacy","payment","fulfillment","account-cap","manual-stop","access","monitoring")},
            selections=[dict(manifest=m,manifest_sha256=sha,experiment_ref="test-1",
                provider_cap_minor=1000000,creative_review_ref="creative-review",
                operations_review_ref="ops-review")])

    def test_valid_reservation_is_review_only(self):
        before=self.ledger.snapshot()
        out=report(self.ledger,self.config)
        self.assertEqual(out["status"],"offline-review-ready")
        self.assertEqual(out["totals"],dict(reserved_spend_minor=2000000,
            reserved_loss_minor=5000000,provider_cap_minor=1000000))
        self.assertEqual(out["rows"][0]["product_ref"],self.product)
        self.assertEqual(before,self.ledger.snapshot())
        for k in ("launch_authorized","spend_authorized","execution_authorized","provider_controls_verified"):
            self.assertIs(out[k],False)
        self.assertEqual(out,report(self.ledger,copy.deepcopy(self.config)))

    def test_caps_cannot_exceed_frozen_plan(self):
        bad=copy.deepcopy(self.config)
        bad["account_cap_minor"]=1000001
        bad["selections"][0]["provider_cap_minor"]=1000001
        self.assertEqual(report(self.ledger,bad)["status"],"blocked")
        bad=copy.deepcopy(self.config);bad["account_cap_minor"]=999999
        self.assertEqual(report(self.ledger,bad)["status"],"blocked")

    def test_stale_future_and_outside_window(self):
        for stamp in ("2026-11-26T23:49:59Z","2026-11-27T00:06:00Z"):
            bad=dict(self.config,reviewed_at_utc=stamp)
            self.assertEqual(report(self.ledger,bad)["status"],"blocked")
        self.case.now=datetime(2026,12,7,tzinfo=timezone.utc)
        bad=dict(self.config,reviewed_at_utc="2026-12-07T00:00:00Z")
        self.assertEqual(report(self.ledger,bad)["status"],"blocked")

    def test_suspension_and_stale_ledger(self):
        self.ledger.transition_product(4,actor_ref="reviewer",product_ref=self.product,
            decision_ref="suspend-now",reason_ref="risk",action="suspend")
        self.assertEqual(report(self.ledger,self.config)["status"],"blocked")
        s=self.ledger.snapshot()
        bad=dict(self.config,ledger_revision=s["revision"],ledger_head_sha256=s["head_sha256"])
        self.assertEqual(report(self.ledger,bad)["status"],"blocked")

    def test_invalid_manifest_and_duplicate_scope(self):
        bad=copy.deepcopy(self.config)
        bad["selections"][0]["manifest"]["destination"]="https://evil.invalid/product/a/"
        with self.assertRaises(ValueError): report(self.ledger,bad)
        for selection in ([],self.config["selections"]*2,self.config["selections"]*6):
            with self.assertRaises(ValueError): report(self.ledger,dict(self.config,selections=selection))
        bad=copy.deepcopy(self.config)
        bad["selections"][0]["manifest_sha256"]="0"*64
        with self.assertRaises(ValueError): report(self.ledger,bad)

    def test_missing_controls_and_no_real_mode(self):
        for change in (dict(mode="live"),dict(controls={}),dict(account_cap_minor=True),
                       dict(ledger_revision=True),dict(extra=True)):
            with self.assertRaises(ValueError):report(self.ledger,dict(self.config,**change))
        with self.assertRaises(ValueError):report({},self.config)
