"""Offline durable maintenance interruption and handoff tests."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import bakata_c1_bridge_maintenance as m
import bakata_c1_swap_journal as j
from bakata_c1_descriptor import PreparedStore, require_boot_clear, select_boot_route
from bakata_prod_release_executor import c1_marker_bytes
from test_bci_c1_swap_journal import record, ident


@unittest.skipUnless(os.name=="posix","POSIX custody")
class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.ledger=j.Journal(self.root/"transaction.json")
        self.journal=m.MaintenanceJournal(self.ledger)
        self.prepared=record()
        self.tx=self.prepared["transaction"]
        self.review=ident(90)
        self.fence=Mock()
        self.fence.path=self.root/"access-fence"
        self.fence.close.side_effect=self.close
        self.fence.verify_closed.side_effect=self.closed
        self.events=[]
        self.is_running=True
        self.installed=False
        self.verify=Mock()
        self.running=Mock(side_effect=lambda:self.is_running)
        self.stop=Mock(side_effect=self.stop_original)
        self.enroll=Mock(side_effect=self.enroll_files)
        self.start=Mock(side_effect=self.start_original)
        self.static=Mock(side_effect=lambda:self.assertTrue(self.installed))
        self.live=Mock(side_effect=self.observe)

    def close(self,tx):
        self.assertEqual(self.journal.read()["phase"],"prepared")
        self.assertEqual(PreparedStore(self.ledger).read(tx),self.prepared)
        self.events.append("close")
        self.fence.path.write_bytes(c1_marker_bytes(tx))
        self.fence.path.chmod(0o600)

    def closed(self,tx):
        if not self.fence.path.exists() or self.fence.path.read_bytes()!=c1_marker_bytes(tx):
            raise ValueError("fence-drift")

    def stop_original(self):
        self.closed(self.tx)
        self.assertEqual(self.journal.read()["phase"],"fenced")
        self.is_running=False
        self.events.append("stop")

    def enroll_files(self):
        self.closed(self.tx)
        self.assertFalse(self.is_running)
        self.assertEqual(self.journal.read()["phase"],"stopped")
        self.installed=True
        self.events.append("enroll")

    def start_original(self):
        self.closed(self.tx)
        self.assertTrue(self.installed)
        self.assertEqual(self.journal.read()["phase"],"enrolled")
        self.is_running=True
        self.events.append("start")

    def observe(self):
        self.closed(self.tx)
        self.assertTrue(self.is_running and self.installed)
        self.events.append("live")

    def invoke(self):
        return m.prepare(prepared=self.prepared,ledger=self.ledger,fence=self.fence,
            review_sha256=self.review,prior_outer=None,migration_policy="no-data-change",
            verify=self.verify,running=self.running,stop=self.stop,enroll=self.enroll,
            verify_enrolled=self.static,start=self.start,verify_live=self.live)

    def gate(self):
        return require_boot_clear(ledger=self.ledger,outer_path=self.root/"outer.json",
            marker=self.root/"marker",policy_present=True)

    def test_order_and_ready_is_idempotent(self):
        row=self.invoke()
        self.assertEqual(row["phase"],"ready")
        self.assertEqual(self.events,["close","stop","enroll","start","live","live"])
        self.assertEqual(self.invoke(),row)
        self.stop.assert_called_once()
        self.enroll.assert_called_once()
        self.start.assert_called_once()
        self.fence.reopen.assert_not_called()

    def test_crash_after_stop_resumes_without_second_stop(self):
        def interruption():
            self.stop_original()
            raise RuntimeError("interrupted")
        self.stop.side_effect=interruption
        with self.assertRaises(RuntimeError):self.invoke()
        self.assertEqual(self.journal.read()["phase"],"fenced")
        self.stop.side_effect=self.stop_original
        self.assertEqual(self.invoke()["phase"],"ready")
        self.stop.assert_called_once()

    def test_crash_after_enrollment_rechecks_stopped_and_resumes(self):
        def interruption():
            self.enroll_files()
            raise RuntimeError("interrupted")
        self.enroll.side_effect=interruption
        with self.assertRaises(RuntimeError):self.invoke()
        self.assertEqual(self.journal.read()["phase"],"stopped")
        self.start.assert_not_called()
        self.enroll.side_effect=self.enroll_files
        self.assertEqual(self.invoke()["phase"],"ready")
        self.assertEqual(self.enroll.call_count,2)

    def test_crash_after_start_requires_live_evidence_not_replay(self):
        def interruption():
            self.start_original()
            raise RuntimeError("interrupted")
        self.start.side_effect=interruption
        with self.assertRaises(RuntimeError):self.invoke()
        self.assertEqual(self.journal.read()["phase"],"enrolled")
        self.live.side_effect=ValueError("guard unverified")
        with self.assertRaisesRegex(ValueError,"guard unverified"):self.invoke()
        self.assertEqual(self.journal.read()["phase"],"enrolled")
        self.live.side_effect=self.observe
        self.assertEqual(self.invoke()["phase"],"ready")
        self.start.assert_called_once()

    def test_review_drift_refused_before_resume(self):
        self.stop.side_effect=RuntimeError("interrupted")
        with self.assertRaises(RuntimeError):self.invoke()
        self.review=ident(91)
        with self.assertRaisesRegex(ValueError,"review-drift"):self.invoke()
        self.enroll.assert_not_called()

    def test_missing_latch_never_resumes_mutation(self):
        self.stop.side_effect=RuntimeError("interrupted")
        with self.assertRaises(RuntimeError):self.invoke()
        self.fence.path.unlink()
        with self.assertRaisesRegex(ValueError,"fence-drift"):self.invoke()
        self.enroll.assert_not_called()

    def test_pre_fence_record_blocks_normal_boot_and_release(self):
        self.fence.close.side_effect=RuntimeError("interrupted")
        with self.assertRaises(RuntimeError):self.invoke()
        self.assertEqual(self.journal.read()["phase"],"prepared")
        self.assertFalse(self.fence.path.exists())
        with self.assertRaisesRegex(ValueError,"maintenance-pending"):self.gate()
        with self.assertRaisesRegex(ValueError,"maintenance-pending"):
            select_boot_route(ledger=self.ledger,outer_path=self.root/"outer.json",
                marker=self.root/"marker",policy_present=True)

    def test_handoff_clears_only_ready_journal_and_retains_latch(self):
        row=self.invoke()
        self.assertEqual(m.handoff(row=row,ledger=self.ledger,fence=self.fence,
                                  verify_ready=self.live),self.prepared)
        self.assertIsNone(self.journal.read())
        self.closed(self.tx)
        self.assertEqual(PreparedStore(self.ledger).read(self.tx),self.prepared)
        self.fence.reopen.assert_not_called()
        with self.assertRaisesRegex(ValueError,"release-unbound"):
            select_boot_route(ledger=self.ledger,outer_path=self.root/"outer.json",
                marker=self.root/"marker",policy_present=True)

    def test_failed_handoff_retains_ready_journal(self):
        row=self.invoke()
        with self.assertRaisesRegex(ValueError,"unverified"):
            m.handoff(row=row,ledger=self.ledger,fence=self.fence,
                       verify_ready=Mock(side_effect=ValueError("unverified")))
        self.assertEqual(self.journal.read(),row)
        self.closed(self.tx)

    def test_unsafe_journal_blocks_boot_and_read(self):
        self.journal.path.symlink_to(self.root/"missing")
        with self.assertRaises(ValueError):self.journal.read()
        with self.assertRaisesRegex(ValueError,"maintenance-pending"):self.gate()


if __name__=="__main__":
    unittest.main()
