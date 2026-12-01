import copy
from datetime import datetime, timezone
import json
import unittest
from unittest.mock import patch

import test_marketing_review_store as fixture
from test_campaign_economics import fixture as campaign
from intelligence.marketing_attribution import report as manifest_report
from intelligence.marketing_metrics import report as metrics_report
from intelligence.experiment_sales import digest
from intelligence.marketing_review_store import ReviewStore
from intelligence.marketing_portfolio import report


class MarketingPortfolioTests(unittest.TestCase):
    setUp = fixture.MarketingReviewStoreTests.setUp
    settle = fixture.MarketingReviewStoreTests.settle
    policy = fixture.MarketingReviewStoreTests.policy
    prepare = fixture.MarketingReviewStoreTests.prepare
    save = fixture.MarketingReviewStoreTests.save

    def test_selected_review_is_minimized_and_read_only(self):
        self.prepare()
        self.save()
        before = self.ledger.snapshot()
        out = report(self.ledger, [self.store])
        self.assertEqual(before, self.ledger.snapshot())
        self.assertEqual(out, report(self.ledger, [self.store]))
        row = out["experiments"][0]
        self.assertEqual(row["totals"]["contribution_minor"], -200000)
        self.assertEqual(row["paid_attributed"]["roas_retained"], {"numerator":15,"denominator":1})
        self.assertEqual(row["review_revision"], 1)
        self.assertEqual(row["campaign_count"], 2)
        self.assertEqual(row["variant_count"], 3)
        self.assertIsNone(out["portfolio_totals"])
        self.assertFalse(out["spend_authorized"])
        self.assertFalse(out["comparative_winner_declared"])
        self.assertNotIn(self.keys[0], json.dumps(out))
        self.assertEqual(list(self.view.iterdir()), [])

    def test_two_real_review_stores_on_same_ledger(self):
        self.prepare()
        second = copy.deepcopy(self.metrics)
        manifest = second["manifest"]
        manifest.update(experiment_ref="exp-2", product_ref="dropify.7.13",
                        destination="https://bakata.store/product/test-two/",
                        start_utc="2027-01-01T00:00:00Z",end_utc="2027-01-08T00:00:00Z")
        second.update(manifest_sha256=manifest_report(manifest)["manifest_sha256"],
                      source_ref="export-2",start_utc=manifest["start_utc"],
                      end_utc=manifest["end_utc"],reviewed_at_utc="2027-01-09T00:00:00Z")
        for row in second["rows"]:
            row.update(start_utc=second["start_utc"],end_utc=second["end_utc"])
        m = metrics_report(second)
        self.ledger.register(3,actor_ref="owner",experiment_ref="exp-2",
            product_ref=manifest["product_ref"],attribution_ref=m["manifest_sha256"],
            starts_on="2027-01-01",ends_on="2027-01-08",campaign=campaign())
        self.now = datetime(2027,1,22,tzinfo=timezone.utc)
        snap = dict(schema="bakata-sales-orders-v1",currency="COP",store_ref="store",
            token_namespace="a"*64,product_ref=manifest["product_ref"],woo_product_id="13",
            mapping_ref="map-13",attribution_ref=m["manifest_sha256"],starts_on="2027-01-01",
            ends_on="2027-01-08",captured_at="2027-01-22T00:00:00+00:00",orders=[])
        review = dict(snapshot_sha256=digest(snap),evidence_ref="sales-2",coverage_ref="coverage-2",
            advertising_ref=m["metrics_sha256"],fixed_cost_ref="fixed-2",complete=True,
            ad_spend_minor=600000,fixed_test_cost_minor=100000,orders=[])
        batch = dict(snapshot=snap,review=review)
        base = self.ledger.snapshot()["events"][3]["data"]["baseline_sha256"]
        self.ledger.reconcile_sales(4,actor_ref="reviewer",experiment_ref="exp-2",
            expected_baseline_sha256=base,batch=batch,expected_batch_sha256=digest(batch))
        final = self.ledger.snapshot()
        current = dict(ledger_revision=final["revision"],ledger_head_sha256=final["head_sha256"])
        self.attribution.update(current)
        self.save()
        other = ReviewStore.initialize(self.root/"second.sqlite",archive_ref="marketing",experiment_ref="exp-2")
        self.addCleanup(other.close)
        attribution = dict(self.attribution, **current)
        attribution.update(manifest_sha256=m["manifest_sha256"],metrics_sha256=m["metrics_sha256"],
                           sales_sha256=digest(batch),rows=[])
        other.accept(self.ledger,0,metrics_batch=second,attribution=attribution,
                     policy=self.policy(),reviewer_ref="reviewer")
        out = report(self.ledger,[other,self.store])
        self.assertEqual(out,report(self.ledger,[self.store,other]))
        self.assertEqual(out["experiment_count"],2)
        self.assertEqual(out["ledger_experiment_count"],2)
        self.assertEqual([r["experiment_ref"] for r in out["experiments"]],["exp-1","exp-2"])
        row = out["experiments"][1]
        self.assertEqual(row["totals"]["contribution_minor"],-700000)
        self.assertIsNone(row["paid_attributed"]["cpa_retained_minor"])
        self.assertEqual(row["paid_attributed"]["roas_retained"],{"numerator":0,"denominator":1})
        self.assertIsNone(out["portfolio_totals"])
        self.assertEqual(self.ledger.snapshot(),final)

    def test_duplicate_empty_and_unreviewed_selection(self):
        self.prepare()
        for selection in ([], [self.store,self.store], [self.store]*11, [object()]):
            with self.subTest(selection=len(selection)),self.assertRaises(ValueError):
                report(self.ledger,selection)
        with self.assertRaisesRegex(ValueError,"lacks accepted review"):
            report(self.ledger,[self.store])
        self.save()
        other = ReviewStore.initialize(self.root/"empty.sqlite",archive_ref="marketing",experiment_ref="exp-2")
        self.addCleanup(other.close)
        with self.assertRaisesRegex(ValueError,"lacks accepted review"):
            report(self.ledger,[self.store,other])

    def test_changed_ledger_blocks_entire_view(self):
        self.prepare()
        self.save()
        self.ledger.enroll_product(3,actor_ref="owner",product_ref="other",
                                   decision_ref="other-enroll",discovery_ref="discovery")
        with self.assertRaises(ValueError):
            report(self.ledger,[self.store])

    def test_ledger_change_during_export_blocks_view(self):
        self.prepare()
        self.save()
        from intelligence import marketing_portfolio
        original = marketing_portfolio.export
        def changed(ledger, **config):
            view = original(ledger, **config)
            ledger.enroll_product(3,actor_ref="owner",product_ref="other",
                                  decision_ref="other-enroll",discovery_ref="discovery")
            return view
        with patch.object(marketing_portfolio,"export",side_effect=changed):
            with self.assertRaisesRegex(ValueError,"Ledger changed"):
                report(self.ledger,[self.store])
        self.assertFalse(self.store.db.in_transaction)

    def test_other_archive_denied(self):
        self.prepare()
        other = ReviewStore.initialize(self.root/"foreign.sqlite",archive_ref="other",experiment_ref="exp-2")
        self.addCleanup(other.close)
        with self.assertRaisesRegex(ValueError,"scope mismatch"):
            report(self.ledger,[self.store,other])
