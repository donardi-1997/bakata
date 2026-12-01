import json
import os
import unittest

import test_marketing_review_store as fixture
from intelligence.marketing_portfolio_publish import publish, NAME


class MarketingPortfolioPublishTests(unittest.TestCase):
    setUp = fixture.MarketingReviewStoreTests.setUp
    settle = fixture.MarketingReviewStoreTests.settle
    policy = fixture.MarketingReviewStoreTests.policy
    prepare = fixture.MarketingReviewStoreTests.prepare
    save = fixture.MarketingReviewStoreTests.save

    def test_publish_and_refresh(self):
        self.prepare()
        self.save()
        path = self.view / NAME
        self.assertEqual(publish(self.ledger,[self.store],self.view)["status"],"published")
        before = path.read_bytes()
        self.assertEqual(json.loads(before)["experiment_count"],1)
        self.assertEqual(path.stat().st_mode & 0o777,0o640)
        self.assertNotIn(self.keys[0],before.decode())
        publish(self.ledger,[self.store],self.view)
        self.assertEqual(path.read_bytes(),before)

    def test_invalid_prior_preserved(self):
        self.prepare()
        self.save()
        path = self.view / NAME
        path.write_text("{}")
        path.chmod(0o640)
        with self.assertRaises((ValueError,KeyError)):
            publish(self.ledger,[self.store],self.view)
        self.assertEqual(path.read_text(),"{}")

    def test_linked_output_denied(self):
        self.prepare()
        self.save()
        path = self.view / NAME
        target = self.root / "target"
        target.write_text("preserve")
        path.symlink_to(target)
        with self.assertRaises(OSError):
            publish(self.ledger,[self.store],self.view)
        self.assertEqual(target.read_text(),"preserve")

    def test_stale_evidence_keeps_last_view(self):
        self.prepare()
        self.save()
        publish(self.ledger,[self.store],self.view)
        path = self.view / NAME
        before = path.read_bytes()
        self.ledger.enroll_product(3,actor_ref="owner",product_ref="other",
                                  decision_ref="other-enroll",discovery_ref="discovery")
        with self.assertRaises(ValueError):
            publish(self.ledger,[self.store],self.view)
        self.assertEqual(path.read_bytes(),before)

    def test_source_directory_denied(self):
        self.prepare()
        self.save()
        with self.assertRaises(ValueError):
            publish(self.ledger,[self.store],self.root)
        self.assertFalse((self.root / NAME).exists())
