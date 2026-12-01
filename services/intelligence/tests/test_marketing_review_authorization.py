import hashlib
import hmac
import unittest
from unittest.mock import patch

import test_marketing_review_store as fixture
from intelligence.experiment_ledger import canonical
from intelligence.marketing_review_authorization import ReviewAuthorization, DOMAIN


class MarketingReviewAuthorizationTests(unittest.TestCase):
    settle = fixture.MarketingReviewStoreTests.settle
    policy = fixture.MarketingReviewStoreTests.policy
    prepare = fixture.MarketingReviewStoreTests.prepare

    def setUp(self):
        fixture.MarketingReviewStoreTests.setUp(self)
        self.prepare()
        self.args = dict(metrics_batch=self.metrics, attribution=self.attribution,
                         policy=self.policy())
        self.key = b"k" * 32  # Fixture only.
        self.auth = ReviewAuthorization(audience="fixture-service", issuer_ref="fixture-issuer",
            key=self.key, allowed_scopes=[("reviewer","marketing","exp-1")])
        self.grant = dict(version="marketing-review-grant-v1", audience="fixture-service",
            issuer_ref="fixture-issuer", reviewer_ref="reviewer", archive_ref="marketing",
            experiment_ref="exp-1", review_revision=0, decision="accept", issued_at=1000,
            expires_at=1060, preview_sha256=self.store.preview(self.ledger, **self.args)["preview_sha256"])
        clock = patch("intelligence.marketing_review_authorization.time.time", return_value=1020)
        clock.start()
        self.addCleanup(clock.stop)

    def sign(self, grant):
        return hmac.new(self.key, DOMAIN + canonical(grant).encode("ascii"),
                        hashlib.sha256).hexdigest()

    def accept(self, grant=None, signature=None, auth=None, args=None):
        grant = self.grant if grant is None else grant
        return (auth or self.auth).accept(self.store, self.ledger, grant=grant,
            signature=self.sign(grant) if signature is None else signature,
            **(self.args if args is None else args))

    def test_valid_grant_binds_reviewer_and_cannot_append_twice(self):
        self.assertIsNone(self.store.latest())
        self.assertEqual(self.accept()["revision"], 1)
        self.assertEqual(self.store.latest()["reviewer_ref"], "reviewer")
        with self.assertRaisesRegex(ValueError, "Stale review revision"):
            self.accept()
        self.assertEqual(self.store.latest()["revision"], 1)

    def test_tampered_signature_and_claims(self):
        signature = self.sign(self.grant)
        for change in (dict(reviewer_ref="other"), dict(preview_sha256="a"*64),
                       dict(review_revision=1), dict(expires_at=1070)):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "signature"):
                self.accept(dict(self.grant, **change), signature)
        with self.assertRaises(ValueError):
            self.accept(signature="a"*64)
        self.assertIsNone(self.store.latest())

    def test_signed_but_unauthorized_scope_and_decision(self):
        for change in (dict(reviewer_ref="other"), dict(experiment_ref="other"),
                       dict(archive_ref="other"), dict(audience="other"),
                       dict(issuer_ref="other"), dict(decision="reject")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.accept(dict(self.grant, **change))
        denied = ReviewAuthorization(audience="fixture-service", issuer_ref="fixture-issuer",
                                     key=self.key, allowed_scopes=[])
        with self.assertRaisesRegex(ValueError, "scope denied"):
            self.accept(auth=denied)
        self.assertIsNone(self.store.latest())

    def test_time_bounds_types_and_extra_claims(self):
        for change in (dict(issued_at=1021), dict(expires_at=1020), dict(expires_at=1121),
                       dict(issued_at=True), dict(review_revision=False), dict(extra="claim")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.accept(dict(self.grant, **change))
        self.assertIsNone(self.store.latest())

    def test_valid_signature_cannot_approve_changed_evidence(self):
        args = dict(self.args, policy=dict(self.policy(), min_paid_orders=3))
        with self.assertRaisesRegex(ValueError, "Review preview changed"):
            self.accept(args=args)
        self.assertIsNone(self.store.latest())
        self.assertEqual(list(self.view.iterdir()), [])

    def test_key_configuration_and_rotation(self):
        for key in (b"", b"k"*31, "k"*32):
            with self.subTest(key=type(key)), self.assertRaises(ValueError):
                ReviewAuthorization(audience="fixture-service", issuer_ref="fixture-issuer",
                    key=key, allowed_scopes=[])
        rotated = ReviewAuthorization(audience="fixture-service", issuer_ref="fixture-issuer",
            key=b"r"*32, allowed_scopes=[("reviewer","marketing","exp-1")])
        with self.assertRaisesRegex(ValueError, "signature"):
            self.accept(auth=rotated)
        self.assertIsNone(self.store.latest())
