import copy
import unittest
from unittest.mock import patch

import test_marketing_review_authorization as fixture
from intelligence.marketing_review_interface import ReviewSession, _render


class MarketingReviewInterfaceTests(unittest.TestCase):
    settle = fixture.MarketingReviewAuthorizationTests.settle
    policy = fixture.MarketingReviewAuthorizationTests.policy
    prepare = fixture.MarketingReviewAuthorizationTests.prepare
    sign = fixture.MarketingReviewAuthorizationTests.sign

    def setUp(self):
        fixture.MarketingReviewAuthorizationTests.setUp(self)
        self.session = ReviewSession(self.store, self.ledger, self.auth, reviewer_ref="reviewer")
        self.addCleanup(self.session.close)

    def stage(self):
        return self.session.stage(**self.args)

    def test_preview_screen_is_minimized_inert_and_read_only(self):
        candidate = self.stage()
        token = candidate["candidate_ref"]
        screen = self.session.render(token)
        self.assertIn("Revisión de marketing Bakatá", screen)
        self.assertIn(candidate["preview_sha256"], screen)
        self.assertNotIn(self.keys[0], screen)
        self.assertNotIn(token, screen)
        self.assertNotIn("<form", screen)
        self.assertNotIn("<script", screen)
        self.assertFalse(candidate["review_authorized"])
        self.assertIsNone(self.store.latest())
        self.assertEqual(list(self.view.iterdir()), [])
        self.assertEqual(_render({"<img>":"<script>"}), "<dl><dt>&lt;img&gt;</dt><dd>&lt;script&gt;</dd></dl>")

    def test_approve_exact_candidate_and_consume_handle(self):
        candidate = self.stage()
        token = candidate["candidate_ref"]
        self.assertEqual(self.session.approve(token, grant=self.grant,
                        signature=self.sign(self.grant))["revision"], 1)
        self.assertEqual(self.store.latest()["reviewer_ref"], "reviewer")
        with self.assertRaises(ValueError):
            self.session.approve(token, grant=self.grant, signature=self.sign(self.grant))
        self.assertEqual(self.store.latest()["revision"], 1)

    def test_inputs_and_view_are_detached(self):
        args = copy.deepcopy(self.args)
        candidate = self.session.stage(**args)
        token = candidate["candidate_ref"]
        candidate["projection"]["spend_authorized"] = True
        args["policy"]["min_paid_orders"] = 3
        self.assertFalse(self.session.view(token)["projection"]["spend_authorized"])
        self.assertEqual(self.session.approve(token, grant=self.grant,
                        signature=self.sign(self.grant))["revision"], 1)

    def test_scope_and_cross_session_handle_denied(self):
        with self.assertRaisesRegex(ValueError, "scope denied"):
            ReviewSession(self.store, self.ledger, self.auth, reviewer_ref="other")
        candidate = self.stage()
        other = ReviewSession(self.store, self.ledger, self.auth, reviewer_ref="reviewer")
        self.addCleanup(other.close)
        other.stage(**self.args)
        with self.assertRaises(ValueError):
            other.view(candidate["candidate_ref"])
        for changed in (dict(reviewer_ref="other"), dict(preview_sha256="a"*64),
                        dict(review_revision=1)):
            grant = dict(self.grant, **changed)
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.session.approve(candidate["candidate_ref"], grant=grant,
                                     signature=self.sign(grant))
        with self.assertRaises(ValueError):
            self.session.approve(candidate["candidate_ref"], grant=self.grant, signature="a"*64)
        self.assertIsNone(self.store.latest())

    def test_replace_discard_expire_and_close(self):
        first = self.stage()["candidate_ref"]
        second = self.stage()["candidate_ref"]
        with self.assertRaises(ValueError):
            self.session.view(first)
        self.assertEqual(self.session.discard(second), {"status":"discarded"})
        with self.assertRaises(ValueError):
            self.session.view(second)
        with patch("intelligence.marketing_review_interface.time.monotonic", return_value=100):
            third = self.stage()["candidate_ref"]
        with patch("intelligence.marketing_review_interface.time.monotonic", return_value=400):
            with self.assertRaisesRegex(ValueError, "expired"):
                self.session.view(third)
        self.session.close()
        with self.assertRaisesRegex(ValueError, "closed"):
            self.stage()
        self.assertIsNone(self.store.latest())

    def test_stale_ledger_rejects_approval(self):
        candidate = self.stage()
        self.ledger.enroll_product(3,actor_ref="owner",product_ref="other",
                                   decision_ref="other-enroll",discovery_ref="discovery")
        with self.assertRaises(ValueError):
            self.session.approve(candidate["candidate_ref"], grant=self.grant,
                                 signature=self.sign(self.grant))
        self.assertIsNone(self.store.latest())
