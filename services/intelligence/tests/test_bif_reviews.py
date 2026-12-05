from contextlib import closing
from dataclasses import replace
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import unittest

from intelligence.bif_catalog import Candidate
from intelligence.bif_filter import FilterPolicy
from intelligence.bif_market import FixtureListing, FixtureSearch
from intelligence.bif_economics import FixtureCosts
from intelligence.bif_orchestrator import _allocate, research_plan
from intelligence.bif_ledger import FunnelLedger
from intelligence.bif_experiments import ExperimentAssumption, SimulationBudget
from intelligence.campaign_economics import CampaignPlan, OutcomeMix
from intelligence.bif_reviews import FixtureReviewLedger, ZERO
from test_research_local_census import NOW


class BifReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.funnel = FunnelLedger.initialize(root/"runs.sqlite")
        self.addCleanup(self.funnel.close)
        self.path = root/"reviews.sqlite"
        self.reviews = FixtureReviewLedger.initialize(self.path)
        self.addCleanup(self.reviews.close)
        digest = hashlib.sha256(b"fixture").hexdigest()
        self.ident = "synthetic:dropify:7:1"
        row = Candidate(self.ident, "1", "Botella acero 500 ml", "", "simple",
                        ("Hogar",), "", None, None, 10, NOW, NOW, "fixture-a",
                        digest, digest, ("currency-unverified", "acquisition-cost-unknown"))
        plan = _allocate(now=NOW, policy=FilterPolicy(), page_size=1, max_pages=1,
                         history_head=("fixture-a", digest, NOW), pages=((row,),), truncated=False)
        searches = (FixtureSearch(self.ident, "ok", (
            FixtureListing("fixture:a", row.title, "COP", 100000, True),)),)
        market, = research_plan(plan, searches)
        costs = (FixtureCosts(self.ident, market["report_digest"], "fixture-cost", NOW,
                              40000, 10000, 0, 5000, 0, 1000),)
        self.run = self.funnel.register(plan, searches, costs, now=NOW)
        lease = self.funnel.claim(self.run, now=NOW)
        self.funnel.step(lease, now=NOW)
        self.funnel.step(lease, now=NOW)
        self.assumptions = (ExperimentAssumption(self.ident, "fixture-campaign",
            self.funnel.result(self.run)["report_digest"], 10000, 20000,
            CampaignPlan(10, 5000, 0, 500000, 1000),
            OutcomeMix(9000, 700, 300), OutcomeMix(7000, 2000, 1000)),)
        self.budget = SimulationBudget(100000, 500000)

    def preview(self, **changes):
        args = dict(budget=self.budget, now=NOW)
        args.update(changes)
        return self.reviews.preview(self.funnel, self.run, self.ident, self.assumptions, **args)

    def record(self, preview=None, **changes):
        p = preview or self.preview()
        args = dict(budget=self.budget, now=NOW, event_id="fixture-event-1",
                    action="accept-for-fixture-review", actor_ref="fixture-reviewer",
                    reason_ref="fixture-ticket", expected_preview=p["preview_digest"],
                    expected_previous=p["previous_sha256"])
        args.update(changes)
        return self.reviews.record(self.funnel, self.run, self.ident, self.assumptions, **args)

    def status(self, **changes):
        args = dict(budget=self.budget, now=NOW)
        args.update(changes)
        return self.reviews.status(self.funnel, self.run, self.ident, self.assumptions, **args)

    def test_review_and_reopen(self):
        self.assertEqual(self.preview()["previous_sha256"], ZERO)
        self.assertEqual(self.status()["state"], "undecided")
        event = self.record()
        self.assertFalse(event["actor_authenticated"])
        self.assertFalse(event["commercial_authorized"])
        self.assertTrue(self.status()["fixture_review_current"])
        with closing(FixtureReviewLedger(self.path)) as reopened:
            self.assertEqual(reopened.history(self.ident), [event])
        self.assertFalse(self.status()["execution_authorized"])

    def test_cas_conflict_and_duplicate_event(self):
        p = self.preview()
        self.record(p)
        with self.assertRaisesRegex(ValueError, "head changed"):
            self.record(p, event_id="fixture-other")
        with self.assertRaisesRegex(ValueError, "already used"):
            self.record()
        self.assertEqual(len(self.reviews.history(self.ident)), 1)

    def test_changed_budget_and_stale(self):
        p = self.preview()
        with self.assertRaisesRegex(ValueError, "Proposal changed"):
            self.record(p, budget=SimulationBudget(0, 0))
        self.record(p)
        self.assertEqual(self.status(budget=SimulationBudget(0, 0))["state"],
                         "requires-revalidation")
        self.assertEqual(self.status(now=NOW+86401)["state"], "requires-revalidation")
        self.assertFalse(self.status(now=NOW-1)["fixture_review_current"])

    def test_revoke_after_expiry(self):
        first = self.record()
        event = self.reviews.revoke(self.ident, event_id="fixture-revoke",
                                   actor_ref="fixture-reviewer", reason_ref="fixture-withdraw",
                                   expected_previous=first["sha256"], now=NOW+86401)
        self.assertEqual(event["previous_sha256"], first["sha256"])
        self.assertEqual(self.status(now=NOW+86401)["state"], "revoke")
        self.assertFalse(self.status(now=NOW+86401)["fixture_review_current"])

    def test_reject_and_defer(self):
        first = self.record()
        second = self.record(event_id="fixture-reject", action="reject", now=NOW+1)
        self.assertEqual(second["previous_sha256"], first["sha256"])
        self.assertFalse(self.status(now=NOW+1)["fixture_review_current"])
        self.record(event_id="fixture-defer", action="defer", now=NOW+2)
        self.assertEqual(self.status(now=NOW+2)["state"], "defer")

    def test_no_approval_or_live_actor(self):
        for changes in (dict(action="approve-for-draft-review"),
                        dict(actor_ref="real-user")):
            with self.assertRaises(ValueError):
                self.record(**changes)
        p = self.preview(budget=SimulationBudget(0, 0))
        self.assertFalse(p["fixture_review_possible"])
        with self.assertRaisesRegex(ValueError, "not review-ready"):
            self.record(p, budget=SimulationBudget(0, 0))
        self.assertEqual(self.reviews.history(self.ident), [])

    def test_append_only(self):
        self.record()
        for sql in ("UPDATE reviews SET payload='{}'", "DELETE FROM reviews",
                    "INSERT OR REPLACE INTO reviews SELECT * FROM reviews"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.reviews.db.execute(sql)
        self.assertEqual(len(self.reviews.history(self.ident)), 1)


if __name__ == "__main__":
    unittest.main()
