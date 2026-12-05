from dataclasses import replace
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from intelligence.bif_catalog import Candidate
from intelligence.bif_filter import FilterPolicy
from intelligence.bif_market import FixtureListing, FixtureSearch
from intelligence.bif_economics import FixtureCosts
from intelligence.bif_orchestrator import _allocate, research_plan, execute
from intelligence.bif_ledger import FunnelLedger, MAX_ATTEMPTS
from test_research_local_census import NOW


class FunnelLedgerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "funnel.sqlite"
        self.ledger = FunnelLedger.initialize(self.path)
        self.addCleanup(self.ledger.close)
        digest = hashlib.sha256(b"fixture").hexdigest()
        row = Candidate("synthetic:dropify:7:1", "1", "Botella acero 500 ml",
                        "", "simple", ("Hogar",), "", None, None, 10,
                        NOW, NOW, "fixture-a", digest, digest,
                        ("currency-unverified", "acquisition-cost-unknown"))
        self.plan = _allocate(now=NOW, policy=FilterPolicy(), page_size=1,
                              max_pages=1, history_head=("fixture-a", digest, NOW),
                              pages=((row,),), truncated=False)
        self.searches = (FixtureSearch(row.candidate_id, "ok", (
            FixtureListing("fixture:a", row.title, "COP", 100000, True),)),)
        market = research_plan(self.plan, self.searches)[0]
        self.costs = (FixtureCosts(row.candidate_id, market["report_digest"],
                                  "fixture-cost", NOW, 40000, 10000, 0, 5000, 0, 1000),)
        self.run = self.ledger.register(self.plan, self.searches, self.costs, now=NOW)

    def reopen(self):
        other = FunnelLedger(self.path)
        self.addCleanup(other.close)
        return other

    def test_idempotence_completion_and_reopen(self):
        self.assertEqual(self.run, self.ledger.register(self.plan, self.searches,
                                                       self.costs, now=NOW+1))
        lease = self.ledger.claim(self.run, now=NOW)
        self.assertEqual(self.ledger.step(lease, now=NOW), "researched")
        self.assertIsNone(self.ledger.result(self.run))
        other = self.reopen()
        self.assertEqual(other.step(lease, now=NOW+1), "completed")
        self.assertEqual(other.result(self.run), execute(self.plan, self.searches, self.costs))
        self.assertIsNone(self.ledger.claim(self.run, now=NOW+2))
        self.assertEqual(self.ledger.status(self.run)["attempts"], 1)
        self.assertFalse(self.ledger.result(self.run)["commercial_authorized"])

    def test_expiration_fencing_and_resume(self):
        old = self.ledger.claim(self.run, now=NOW, lease_seconds=10)
        self.ledger.step(old, now=NOW)
        checkpoint = self.ledger.status(self.run)["checkpoint"]
        other = self.reopen()
        self.assertIsNone(other.claim(self.run, now=NOW+9))
        new = other.claim(self.run, now=NOW+10)
        self.assertEqual(new.generation, old.generation+1)
        self.assertEqual(other.status(self.run)["checkpoint"], checkpoint)
        with self.assertRaises(ValueError):
            self.ledger.step(old, now=NOW+10)
        self.assertEqual(other.step(new, now=NOW+11), "completed")

    def test_bounded_retry_and_expired_last_attempt(self):
        for i in range(MAX_ATTEMPTS):
            lease = self.ledger.claim(self.run, now=NOW+i, lease_seconds=1)
            self.assertEqual(lease.generation, i+1)
        self.assertIsNone(self.ledger.claim(self.run, now=NOW+MAX_ATTEMPTS))
        self.assertEqual(self.ledger.status(self.run)["state"], "exhausted")
        self.assertIsNone(self.ledger.result(self.run))

    def test_explicit_failure_keeps_checkpoint(self):
        lease = self.ledger.claim(self.run, now=NOW)
        self.ledger.step(lease, now=NOW)
        self.assertEqual(self.ledger.fail(lease, now=NOW+1), "queued")
        new = self.ledger.claim(self.run, now=NOW+2)
        self.assertEqual(self.ledger.step(new, now=NOW+2), "completed")

    def test_invalid_scope_and_time(self):
        with self.assertRaises(ValueError):
            self.ledger.register(self.plan, self.searches,
                                 (replace(self.costs[0], market_digest="0"*64),), now=NOW)
        with self.assertRaises(ValueError):
            self.ledger.claim(self.run, now=NOW-1)
        with self.assertRaises(ValueError):
            self.ledger.claim(self.run, now=NOW, lease_seconds=True)
        lease = self.ledger.claim(self.run, now=NOW)
        with self.assertRaises(ValueError):
            self.ledger.step(replace(lease, token="wrong"), now=NOW)

    def test_immutable_inputs_and_terminal(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.ledger.db.execute("UPDATE runs SET payload='{}'")
        lease = self.ledger.claim(self.run, now=NOW)
        self.ledger.step(lease, now=NOW)
        self.ledger.step(lease, now=NOW)
        with self.assertRaises(sqlite3.IntegrityError):
            self.ledger.db.execute("UPDATE runs SET report='{}'")

    def test_checkpoint_tamper_and_rollback(self):
        lease = self.ledger.claim(self.run, now=NOW)
        self.ledger.step(lease, now=NOW)
        self.ledger.db.execute("UPDATE runs SET checkpoint='wrong'")
        with self.assertRaisesRegex(ValueError, "checkpoint mismatch"):
            self.ledger.step(lease, now=NOW)
        self.assertIsNone(self.ledger.result(self.run))
        self.assertFalse(self.ledger.db.in_transaction)

    def test_storage_capacity_and_permissions(self):
        with patch("intelligence.bif_ledger.MAX_RUNS", 1):
            self.assertEqual(self.run, self.ledger.register(self.plan, self.searches,
                                                           self.costs, now=NOW))
            with self.assertRaises(ValueError):
                self.ledger.register(self.plan, now=NOW)
        self.path.chmod(0o644)
        try:
            with self.assertRaises(ValueError):
                self.reopen()
        finally:
            self.path.chmod(0o600)


if __name__ == "__main__":
    unittest.main()
