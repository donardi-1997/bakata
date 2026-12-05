from copy import deepcopy
import os
from unittest.mock import patch

from intelligence.bif_ci_review import persist_fixture_intent
from test_bif_reviews import BifReviewTests
from test_research_local_census import NOW


class BifCiIntentTests(BifReviewTests):
    def envelope(self):
        p = self.preview()
        c = dict(schema="bakata-bif-ci-challenge-v1", nonce="a"*64,
                 run_id=self.run, candidate_id=self.ident,
                 preview_digest=p["preview_digest"], previous_sha256=p["previous_sha256"],
                 wordpress_user_id=7)
        i = dict(schema="bakata-bif-ci-identity-intent-v1", mode="synthetic",
                 wordpress_user_id=7, candidate_id=self.ident, action="accept-for-fixture-review",
                 preview_digest=p["preview_digest"], wordpress_principal_checked=True,
                 human_verified=False, decision_persisted=False, commercial_authorized=False,
                 spend_authorized=False, execution_authorized=False, woo_mutation=False)
        return c, dict(schema="bakata-bif-ci-receipt-v1", challenge=deepcopy(c), intent=i)

    def persist(self, challenge, receipt):
        return persist_fixture_intent(self.reviews, self.funnel, self.run, self.assumptions,
                                      budget=self.budget, challenge=challenge, receipt=receipt, now=NOW)

    def test_ci_receipt_replay(self):
        c, r = self.envelope()
        with patch.dict(os.environ, {"BAKATA_CI_FIXTURES":"1"}):
            event = self.persist(c, r)
            self.assertEqual(event["actor_ref"], "fixture-wp-7")
            self.assertFalse(event["actor_authenticated"])
            with self.assertRaises(ValueError):
                self.persist(c, r)
        self.assertEqual(len(self.reviews.history(self.ident)), 1)

    def test_receipt_mutations(self):
        with patch.dict(os.environ, {"BAKATA_CI_FIXTURES":"1"}):
            for key, value in (("wordpress_user_id",8), ("human_verified",True),
                               ("commercial_authorized",True), ("action","approve-for-draft-review"),
                               ("preview_digest","0"*64)):
                c, r = self.envelope()
                r["intent"][key] = value
                with self.assertRaises(ValueError):
                    self.persist(c, r)
            c, r = self.envelope()
            r["challenge"]["nonce"] = "b"*64
            with self.assertRaises(ValueError):
                self.persist(c, r)
        self.assertEqual(self.reviews.history(self.ident), [])

    def test_not_available_outside_ci(self):
        c, r = self.envelope()
        with patch.dict(os.environ, {"BAKATA_CI_FIXTURES":"0"}):
            with self.assertRaises(ValueError):
                self.persist(c, r)
