from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

import test_linked_review
from intelligence.experiment_ledger import ExperimentLedger
from intelligence.experiment_evidence import preview
from test_campaign_economics import fixture


class ExperimentEvidenceTests(unittest.TestCase):
    def setUp(self):
        case=test_linked_review.LinkedReviewTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.case=case
        self.now=case.now
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ledger=ExperimentLedger.initialize(Path(self.temp.name)/"linked.sqlite",archive_ref="evidence-fixture",
                                                maturity_days=14,clock=lambda:self.now)
        self.addCleanup(self.ledger.close)
        self.campaign=fixture()
        self.campaign["costs"].update(sale_price_minor=5700000,retained_cost_minor=4028000,
                                      failed_delivery_loss_minor=200000,return_loss_minor=300000)
        self.campaign["plan"].update(ad_cpa_minor=100000,max_loss_minor=5000000)
        self.evidence=preview(case.db,case.commercial_db,"link-1",now=self.now)

    def configure(self,required=True,spend=2000000,loss=5000000):
        self.ledger.configure_budget(0,actor_ref="owner",policy_ref="budget",direct_spend_minor=spend,
                                     loss_minor=loss,evidence_required=required)

    def register(self,revision=1,**kw):
        args=dict(actor_ref="reviewer",experiment_ref="test-1",product_ref="dropify.7.96",attribution_ref="attr-1",
                  starts_on="2026-11-27",ends_on="2026-12-07",campaign=self.campaign,
                  bridge=self.case.db,commercial=self.case.commercial_db,link_id="link-1",
                  expected_dossier_sha256=self.evidence["dossier_sha256"],
                  failed_delivery_assumption_ref="fail-assumption",return_assumption_ref="return-assumption")
        args.update(kw)
        return self.ledger.register_linked(revision,**args)

    def test_link_and_reserve_atomically(self):
        self.configure()
        r=self.register()
        s=self.ledger.snapshot()
        self.assertEqual(s["revision"],2)
        self.assertEqual(s["budget"]["reserved_spend_minor"],2000000)
        self.assertEqual(s["budget"]["reserved_loss_minor"],5000000)
        event=s["events"][1]
        self.assertEqual(event["kind"],"registered-linked")
        self.assertEqual(event["data"]["evidence"]["evaluation_ref"],"eval-1")
        self.assertEqual(event["data"]["evidence"]["dossier_sha256"],self.evidence["dossier_sha256"])
        self.assertEqual(s["evidence"]["test-1"]["status"],"linked-at-registration")
        self.assertFalse(r["spend_authorized"])
        self.assertEqual(self.case.db.execute("PRAGMA query_only").fetchone()[0],1)
        self.assertEqual(self.case.commercial_db.execute("PRAGMA query_only").fetchone()[0],1)
        self.assertFalse(self.case.db.in_transaction)
        self.assertFalse(self.case.commercial_db.in_transaction)
        self.assertNotIn("title",event["data"]["evidence"])
        self.assertNotIn("url",event["data"]["evidence"])

    def test_required_policy_blocks_unlinked_registration(self):
        self.configure()
        with self.assertRaises(ValueError):
            self.ledger.register(1,actor_ref="reviewer",experiment_ref="test-1",product_ref="dropify.7.96",
                                 attribution_ref="attr-1",starts_on="2026-11-27",ends_on="2026-12-07",
                                 campaign=self.campaign)
        self.assertEqual(self.ledger.snapshot()["revision"],1)

    def test_wrong_digest_product_and_cost_reject(self):
        self.configure()
        for kwargs in ({"expected_dossier_sha256":"0"*64},{"product_ref":"dropify.7.97"},
                       {"failed_delivery_assumption_ref":""},{"starts_on":"2026-11-28"}):
            with self.assertRaises(ValueError):
                self.register(**kwargs)
        self.campaign["costs"]["retained_cost_minor"]+=200000
        with self.assertRaisesRegex(ValueError,"reviewed economics"):
            self.register()
        self.assertEqual(self.ledger.snapshot()["revision"],1)
        self.assertEqual(self.ledger.snapshot()["budget"]["reserved_spend_minor"],0)

    def test_stale_or_superseded_dossier(self):
        self.configure()
        self.now+=timedelta(days=1)
        with self.assertRaises(ValueError):
            self.register(starts_on="2026-11-28",ends_on="2026-12-08")
        self.assertEqual(self.ledger.snapshot()["revision"],1)

    def test_budget_rejects_linked_without_partial_event(self):
        self.configure(spend=1999999)
        with self.assertRaisesRegex(ValueError,"Insufficient experimental budget"):
            self.register()
        self.assertEqual(self.ledger.snapshot()["revision"],1)
        self.assertEqual(self.ledger.snapshot()["evidence"],{})

    def test_historical_link_does_not_require_fresh_source_for_learning(self):
        self.configure()
        self.register()
        self.now+=timedelta(days=30)
        data=self.ledger.learning_input("dropify.7.96",policy_ref="learning",min_completed=2)
        self.assertEqual(len(data["experiments"]),1)
        self.assertIsNone(data["experiments"][0]["actual"])
        self.assertNotIn("evidence",data["experiments"][0])
        self.assertEqual(self.ledger.snapshot()["evidence"]["test-1"]["status"],"linked-at-registration")

    def test_reconciliation_with_linked_reservation(self):
        self.configure()
        self.register()
        self.now=datetime(2026,12,21,tzinfo=timezone.utc)
        baseline=self.ledger.snapshot()["events"][1]["data"]["baseline_sha256"]
        actual=dict(evidence_ref="outcome",reconciled=True,placed_orders=0,retained_orders=0,
                    failed_delivery_orders=0,returned_orders=0,retained_revenue_minor=0,
                    retained_cost_minor=0,failed_delivery_loss_minor=0,return_loss_minor=0,
                    ad_spend_minor=0,fixed_test_cost_minor=0)
        self.ledger.reconcile(2,actor_ref="reviewer",experiment_ref="test-1",
                              expected_baseline_sha256=baseline,actual=actual)
        self.assertEqual(self.ledger.snapshot()["budget"]["reservations"]["test-1"]["state"],"settled")
        self.assertEqual(self.ledger.snapshot()["budget"]["available_spend_minor"],2000000)

    def test_unlinked_legacy_explicitly_visible(self):
        self.configure(required=False)
        self.ledger.register(1,actor_ref="reviewer",experiment_ref="test-1",product_ref="dropify.7.96",
                             attribution_ref="attr-1",starts_on="2026-11-27",ends_on="2026-12-07",
                             campaign=self.campaign)
        self.assertEqual(self.ledger.snapshot()["evidence"]["test-1"]["status"],"unlinked-review-only")

    def test_preview_digest_rechecked_at_registration(self):
        # Changing the linked review's mapping reference changes the reviewed dossier.
        import json
        db=self.case.db
        db.execute("PRAGMA query_only=OFF")
        row=json.loads(db.execute("SELECT payload FROM score_links").fetchone()[0])
        row["mapping_ref"]="other-map"
        db.execute("UPDATE score_links SET payload=?",(json.dumps(row),))
        db.commit()
        self.configure()
        with self.assertRaisesRegex(ValueError,"Dossier changed"):
            self.register()
        self.assertEqual(self.ledger.snapshot()["revision"],1)


if __name__=="__main__":
    unittest.main()
