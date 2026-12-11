from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch
from test_observed_market import NOW
from test_observed_market_batch import candidate, empty
from intelligence.observed_market_journal import ObservedMarketJournal
from intelligence.market_adapters import MarketListing, SearchResult, search_url


class JournalTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "observed.sqlite"
        self.j = ObservedMarketJournal.initialize(self.path, budget=6)
        self.addCleanup(self.j.close)
        self.rows = [candidate(324), candidate(325)]
        self.sources = ["pepeganga", "easy"]

    def reopen(self):
        other = ObservedMarketJournal(self.path)
        self.addCleanup(other.close)
        return other

    def run_batch(self, searcher, journal=None, rows=None, sources=None):
        return (journal or self.j).run_fixture(
            rows or self.rows, sources or self.sources, now=NOW,
            search_budget=len(rows or self.rows)*len(sources or self.sources), searcher=searcher)

    def test_complete_and_exact_replay(self):
        searcher = Mock(side_effect=empty)
        out = self.run_batch(searcher)
        self.assertEqual(out["state"], "complete")
        self.assertEqual(searcher.call_count, 4)
        self.assertEqual(out["quota"], {"limit":6,"allocated":4,"remaining":2})
        other = self.reopen()
        replay = Mock()
        self.assertEqual(self.run_batch(replay, other), out)
        replay.assert_not_called()
        for slot in out["slots"]:
            self.assertEqual(slot["state"], "ok")
            self.assertEqual(slot["receipt"]["returned"], 0)
            self.assertEqual(len(slot["receipt_sha256"]),64)
            self.assertNotIn("payload", slot["binding"])
        with self.assertRaises(ValueError):
            self.run_batch(replay, other, rows=[self.rows[0]], sources=["easy"])
        with self.assertRaises(ValueError):
            self.run_batch(replay, other, rows=[candidate(326),candidate(327)])
        replay.assert_not_called()

    def test_failure_keeps_prior_receipts_and_full_allocation(self):
        def respond(source, query):
            if source.source == "easy":
                return SearchResult(source.source, query, search_url(source,query),
                                    "blocked","fixture",None,())
            return empty(source,query)
        searcher = Mock(side_effect=respond)
        out = self.run_batch(searcher)
        self.assertEqual(out["state"], "stopped")
        self.assertEqual([s["state"] for s in out["slots"]], ["ok","blocked","not-attempted","not-attempted"])
        self.assertEqual(searcher.call_count,2)
        self.assertEqual(self.reopen().inspect(out["batch_id"]),out)
        self.assertEqual(out["quota"]["allocated"],4)
        self.assertFalse(out["dispatch_authorized"])
        self.assertFalse(out["commercial_authorized"])

    def test_interruption_never_replays_or_admits_new_batch(self):
        searcher = Mock()
        # First callback returns a receipt; second simulates abrupt process interruption.
        def respond(source,query):
            if source.source == "easy":
                raise KeyboardInterrupt()
            return empty(source,query)
        searcher.side_effect = respond
        with self.assertRaises(KeyboardInterrupt):
            self.run_batch(searcher)
        other = self.reopen()
        batch_id, = other.db.execute("SELECT id FROM batches").fetchone()
        result = other.inspect(batch_id)
        self.assertEqual(result["state"], "open-unreconciled")
        self.assertEqual([s["state"] for s in result["slots"]], ["ok","unconfirmed","not-attempted","not-attempted"])
        self.assertEqual(result["quota"]["allocated"],4)
        replay = Mock()
        self.assertEqual(self.run_batch(replay, other),result)
        with self.assertRaises(ValueError):
            self.run_batch(replay,other,rows=[candidate(326)],sources=["easy"])
        replay.assert_not_called()

    def test_failed_persistence_stops_before_next_callback(self):
        searcher = Mock(side_effect=empty)
        with patch.object(self.j, "_finish", side_effect=sqlite3.OperationalError("fixture")):
            with self.assertRaises(sqlite3.OperationalError):
                self.run_batch(searcher)
        self.assertEqual(searcher.call_count,1)
        other = self.reopen()
        batch_id, = other.db.execute("SELECT id FROM batches").fetchone()
        out = other.inspect(batch_id)
        self.assertEqual(out["state"],"open-unreconciled")
        self.assertEqual([s["state"] for s in out["slots"]],["unconfirmed","not-attempted","not-attempted","not-attempted"])

    def test_immutable_and_private(self):
        out = self.run_batch(empty)
        for sql in ("DELETE FROM slots","UPDATE receipts SET payload='{}'",
                    "INSERT OR REPLACE INTO scope VALUES (600)"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.j.db.execute(sql)
        self.path.chmod(0o644)
        with self.assertRaises(ValueError):
            ObservedMarketJournal(self.path)
        self.path.chmod(0o600)
        self.assertEqual(self.reopen().inspect(out["batch_id"]),out)

    def test_nonempty_receipt_and_concurrent_replay(self):
        other = self.reopen()
        replay = Mock()
        def respond(source, query):
            # A second connection cannot execute the same registered batch.
            readback = self.run_batch(replay, other)
            self.assertEqual(readback["state"], "open-unreconciled")
            listing = MarketListing(source.source, "fixture-1", "Termo acero 500 ml",
                                    "https://"+source.host+"/termo/p", None, None, None,
                                    "COP", 3990000, None, True, None)
            return SearchResult(source.source, query, search_url(source,query),
                                "ok", "fixture", "a"*64, (listing,))
        out = self.run_batch(respond)
        self.assertEqual(out["state"],"complete")
        replay.assert_not_called()
        for slot in other.inspect(out["batch_id"])["slots"]:
            matches = slot["receipt"]["matches"]
            self.assertEqual(len(matches),1)
            self.assertEqual(matches[0]["listing"]["price_minor"],3990000)
            self.assertFalse(matches[0]["equivalence_confirmed"])

    def test_explicit_reconciliation_preserves_budget_and_prior_evidence(self):
        def respond(source, query):
            if source.source == "easy":
                raise KeyboardInterrupt()
            return empty(source, query)
        with self.assertRaises(KeyboardInterrupt):
            self.run_batch(respond)
        other = self.reopen()
        batch_id, = other.db.execute("SELECT id FROM batches").fetchone()
        before = other.inspect(batch_id)
        preview = other.reconciliation_preview(batch_id)
        args = dict(expected_sha256=preview["inspected_sha256"], operator_ref="fixture-operator",
                    reason="interrupted", now=NOW+1)
        with self.assertRaises(ValueError):
            other.reconcile_fixture(batch_id, **dict(args, expected_sha256="0"*64))
        with self.assertRaises(ValueError):
            other.reconcile_fixture(batch_id, **dict(args, reason="unknown"))
        with self.assertRaises(ValueError):
            other.reconcile_fixture(batch_id, **dict(args, now=NOW-1))
        self.assertEqual(other.inspect(batch_id), before)
        result = other.reconcile_fixture(batch_id, **args)
        self.assertEqual(result["state"],"stopped")
        self.assertEqual(result["quota"],before["quota"])
        self.assertEqual(result["slots"][0],before["slots"][0])
        self.assertEqual([s["state"] for s in result["slots"]],
                         ["ok","unconfirmed","not-attempted","not-attempted"])
        self.assertIsNone(result["slots"][1]["receipt"])
        self.assertEqual(result["reconciliation"]["inspected_sha256"],preview["inspected_sha256"])
        with self.assertRaises(ValueError):
            other.reconcile_fixture(batch_id, **args)
        replay = Mock()
        self.assertEqual(self.run_batch(replay,other),result)
        with self.assertRaises(ValueError):
            self.run_batch(replay,other,rows=[self.rows[0]],sources=["easy"])
        replay.assert_not_called()
        new = self.run_batch(empty,other,rows=[candidate(326)],sources=["easy"])
        self.assertEqual(new["quota"]["allocated"],5)

    def test_reconcile_cannot_interrupt_active_callback(self):
        other = self.reopen()
        def respond(source, query):
            batch_id, = other.db.execute("SELECT id FROM batches").fetchone()
            preview = other.reconciliation_preview(batch_id)
            with self.assertRaisesRegex(ValueError,"active"):
                other.reconcile_fixture(batch_id, expected_sha256=preview["inspected_sha256"],
                                        operator_ref="fixture-operator",reason="interrupted",now=NOW)
            return empty(source,query)
        out = self.run_batch(respond)
        self.assertEqual(out["state"],"complete")
        self.assertIsNone(out["reconciliation"])

    def test_reconcile_unstarted_batch_fences_later_worker(self):
        with patch.object(self.j,"_execution_guard",side_effect=KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                self.run_batch(empty)
        batch_id, = self.j.db.execute("SELECT id FROM batches").fetchone()
        preview = self.j.reconciliation_preview(batch_id)
        out = self.j.reconcile_fixture(batch_id,expected_sha256=preview["inspected_sha256"],
                                       operator_ref="fixture-operator",reason="abandoned-fixture",now=NOW)
        self.assertEqual([s["state"] for s in out["slots"]],["not-attempted"]*4)
        self.assertEqual(out["quota"]["allocated"],4)
        with self.assertRaises(ValueError):
            self.j._start(batch_id,0,NOW)
