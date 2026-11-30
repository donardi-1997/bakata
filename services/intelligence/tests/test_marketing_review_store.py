import copy
import json
import sqlite3
import stat
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import test_marketing_evaluation as fixture
import test_marketing_reconciliation as reconciliation
from intelligence.marketing_meta import collect, FixtureTransport
from intelligence import marketing_review_store
from intelligence.marketing_review_store import ReviewStore, refresh
from test_marketing_meta import config as meta_config, pages as meta_pages


class MarketingReviewStoreTests(unittest.TestCase):
    setUp=fixture.MarketingEvaluationTests.setUp
    settle=fixture.MarketingEvaluationTests.settle
    policy=fixture.MarketingEvaluationTests.policy

    def prepare(self):
        self.attribution=self.settle()
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.view=self.root/"view"
        self.view.mkdir(mode=0o700)
        self.path=self.root/"reviews.sqlite"
        self.store=ReviewStore.initialize(self.path,archive_ref="marketing",experiment_ref="exp-1")
        self.addCleanup(self.store.close)

    def save(self, revision=0, **kw):
        args=dict(metrics_batch=self.metrics,attribution=self.attribution,policy=self.policy(),
                  reviewer_ref="reviewer")
        args.update(kw)
        return self.store.accept(self.ledger,revision,**args)

    def test_object_to_database_to_view_without_config_file(self):
        self.prepare()
        self.assertEqual(self.save()["revision"],1)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode),0o600)
        self.assertEqual(self.save(1)["status"],"already-reviewed")
        other=ReviewStore(self.path,archive_ref="marketing",experiment_ref="exp-1")
        try:
            self.assertEqual(refresh(other,self.ledger,self.view)["status"],"published")
            d=json.loads((self.view/"marketing.json").read_bytes())
            self.assertEqual(d["totals"]["contribution_minor"],-200000)
            self.assertNotIn(self.keys[0],json.dumps(d))
        finally:
            other.close()
        self.assertEqual(sorted(p.name for p in self.root.iterdir()),["reviews.sqlite","view"])

    def test_preview_is_read_only_and_exact_acceptance(self):
        self.prepare()
        args=dict(metrics_batch=self.metrics,attribution=self.attribution,policy=self.policy())
        candidate=self.store.preview(self.ledger,**args)
        self.assertEqual(candidate,self.store.preview(self.ledger,**args))
        self.assertEqual(candidate["review_revision"],0)
        self.assertFalse(candidate["review_authorized"])
        self.assertFalse(candidate["projection"]["spend_authorized"])
        self.assertFalse(candidate["projection"]["execution_authorized"])
        self.assertNotIn(self.keys[0],json.dumps(candidate))
        self.assertIsNone(self.store.latest())
        self.assertEqual(list(self.view.iterdir()),[])
        accepted=self.store.accept_preview(self.ledger,0,**args,reviewer_ref="reviewer",
                                           preview_sha256=candidate["preview_sha256"])
        self.assertEqual(accepted["config_sha256"],candidate["config_sha256"])
        self.assertEqual(accepted["revision"],1)
        with self.assertRaisesRegex(ValueError,"Stale review revision"):
            self.store.accept_preview(self.ledger,0,**args,reviewer_ref="reviewer",
                                      preview_sha256=candidate["preview_sha256"])
        with self.assertRaisesRegex(ValueError,"Review preview changed"):
            self.store.accept_preview(self.ledger,1,**args,reviewer_ref="reviewer",
                                      preview_sha256=candidate["preview_sha256"])
        self.assertEqual(self.store.latest()["revision"],1)

    def test_preview_rejects_changed_inputs_and_malformed_digest(self):
        self.prepare()
        args=dict(metrics_batch=self.metrics,attribution=self.attribution,policy=self.policy())
        candidate=self.store.preview(self.ledger,**args)
        changed=dict(args,policy=dict(self.policy(),min_paid_orders=3))
        with self.assertRaisesRegex(ValueError,"Review preview changed"):
            self.store.accept_preview(self.ledger,0,**changed,reviewer_ref="reviewer",
                                      preview_sha256=candidate["preview_sha256"])
        for bad in (None,True,"x"*64,"a"*63,"A"*64):
            with self.subTest(bad=bad),self.assertRaisesRegex(ValueError,"Invalid preview digest"):
                self.store.accept_preview(self.ledger,0,**args,reviewer_ref="reviewer",
                                          preview_sha256=bad)
        self.assertIsNone(self.store.latest())
        self.assertEqual(list(self.view.iterdir()),[])

    def test_preview_blocks_changed_ledger(self):
        self.prepare()
        args=dict(metrics_batch=self.metrics,attribution=self.attribution,policy=self.policy())
        candidate=self.store.preview(self.ledger,**args)
        self.ledger.enroll_product(3,actor_ref="owner",product_ref="other",
                                   decision_ref="other-enroll",discovery_ref="discovery")
        with self.assertRaises(ValueError):
            self.store.accept_preview(self.ledger,0,**args,reviewer_ref="reviewer",
                                      preview_sha256=candidate["preview_sha256"])
        self.assertIsNone(self.store.latest())

    def test_invalid_or_stale_review_never_replaces_previous(self):
        self.prepare()
        self.save()
        refresh(self.store,self.ledger,self.view)
        path=self.view/"marketing.json"
        before=path.read_bytes()
        bad=copy.deepcopy(self.attribution);bad["rows"].pop()
        with self.assertRaises(ValueError):self.save(1,attribution=bad)
        with self.assertRaises(ValueError):self.save(0)
        self.assertEqual(self.store.latest()["revision"],1)
        self.ledger.enroll_product(3,actor_ref="owner",product_ref="other",
                                   decision_ref="other-enroll",discovery_ref="discovery")
        with self.assertRaises(ValueError):refresh(self.store,self.ledger,self.view)
        self.assertEqual(path.read_bytes(),before)

    def test_new_review_requires_explicit_current_revision(self):
        self.prepare()
        self.save()
        p=dict(self.policy(),min_paid_orders=3)
        self.assertEqual(self.save(1,policy=p)["revision"],2)
        self.assertEqual(self.store.latest()["config"]["policy"],p)
        self.assertEqual(refresh(self.store,self.ledger,self.view)["review_revision"],2)

    def test_empty_and_wrong_scope_and_permissions(self):
        self.prepare()
        with self.assertRaises(ValueError):refresh(self.store,self.ledger,self.view)
        with self.assertRaises(ValueError):ReviewStore(self.path,archive_ref="wrong",experiment_ref="exp-1")
        self.path.chmod(0o644)
        with self.assertRaises(ValueError):ReviewStore(self.path,archive_ref="marketing",experiment_ref="exp-1")

    def test_store_requires_private_parent_directory(self):
        self.prepare()
        self.root.chmod(0o750)
        with self.assertRaisesRegex(ValueError,"directory must be private"):
            ReviewStore(self.path,archive_ref="marketing",experiment_ref="exp-1")
        self.path.unlink()
        with self.assertRaisesRegex(ValueError,"directory must be private"):
            ReviewStore.initialize(self.path,archive_ref="marketing",experiment_ref="exp-1")
        self.assertFalse(self.path.exists())

    def test_failed_initialization_removes_only_its_partial_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            root.chmod(0o700)
            path=root/"reviews.sqlite"
            with patch.object(marketing_review_store,"SCHEMA",{"invalid":"NOT SQL"}):
                with self.assertRaises(sqlite3.OperationalError):
                    ReviewStore.initialize(path,archive_ref="marketing",experiment_ref="exp-1")
            self.assertFalse(path.exists())

    def test_archive_rejects_mutation_and_mount_leak(self):
        self.prepare()
        self.save()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.db.execute("UPDATE reviews SET payload='{}'")
        with self.assertRaises(ValueError):refresh(self.store,self.ledger,self.root)


class MarketingFixtureProducerPublicationTests(unittest.TestCase):
    """Exercise the existing fixture producer through the private review path."""
    settle=fixture.MarketingEvaluationTests.settle
    policy=fixture.MarketingEvaluationTests.policy

    def setUp(self):
        self.produced=collect(meta_config(),FixtureTransport(meta_pages()))
        # Build the real temporary ICO/MKT ledger against the exact producer
        # object, not a separately hand-authored metrics batch.
        from unittest.mock import patch
        with patch.object(reconciliation,"metrics_batch",return_value=self.produced["batch"]):
            fixture.MarketingEvaluationTests.setUp(self)
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.view=self.root/"view"
        self.view.mkdir(mode=0o700)
        self.path=self.root/"reviews.sqlite"
        self.store=ReviewStore.initialize(self.path,archive_ref="marketing",experiment_ref="exp-1")
        self.addCleanup(self.store.close)

    def test_fixture_producer_to_persistent_review_to_private_projection(self):
        attribution=self.settle()
        result=self.store.accept(self.ledger,0,metrics_batch=self.produced["batch"],
            attribution=attribution,policy=self.policy(),reviewer_ref="fixture-reviewer")
        self.assertEqual(result["status"],"reviewed")
        self.assertEqual(self.store.latest()["config"]["metrics_batch"],self.produced["batch"])

        published=refresh(self.store,self.ledger,self.view)
        self.assertEqual(published["status"],"published")
        self.assertEqual(published["review_revision"],1)
        data=json.loads((self.view/"marketing.json").read_bytes())
        self.assertEqual(data["totals"]["ad_spend_minor"],600000)
        self.assertFalse(data["spend_authorized"])
        self.assertFalse(data["execution_authorized"])
        self.assertNotIn("12345",json.dumps(data))
        self.assertNotIn('"100"',json.dumps(data))
        self.assertNotIn(self.path.resolve(),(self.view/"marketing.json").resolve().parents)
