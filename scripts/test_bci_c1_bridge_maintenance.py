"""Offline durable maintenance interruption and handoff tests."""
import contextlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import bakata_c1_bridge_maintenance as m
import bakata_c1_bridge_release as release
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

    def native_callbacks_fixture(self):
        """Real maintenance journal, mocked native host/Docker evidence."""
        backend = Mock()
        backend.outer_path = self.root / "outer.json"
        backend.current = self.root / "current"
        backend.current.mkdir()
        identity = self.prepared["old_policy"]["wordpress_id"]
        database = self.prepared["database_id"]
        backend.inventory.return_value = {
            "slots": {"canonical": identity, "previous": None, "next": None},
            "pointer_release": self.prepared["old_release"], "policy": self.prepared["old_policy"],
            "database_id": database,
        }
        backend.one.return_value = {"Id": database, "State": {"Running": True, "Restarting": False}}
        def checked(wp, record, role):
            self.assertEqual((wp, record, role), (identity, self.prepared, "original"))
            return {"Id": wp, "Name": "/" + release.up.WP,
                    "State": {"Running": self.is_running, "Restarting": False,
                              "Paused": False, "Dead": False,
                              "Status": "running" if self.is_running else "exited"}}
        def stop(wp, record, role):
            self.assertEqual((wp, record, role), (identity, self.prepared, "original"))
            self.stop_original()
        def start(wp, record):
            self.assertEqual((wp, record), (identity, self.prepared))
            self.start_original()
        backend.identity.checked.side_effect = checked
        backend.identity.stop.side_effect = stop
        backend.start.side_effect = start
        def ready(record):
            self.assertEqual(record, self.prepared)
            self.assertTrue(self.is_running and self.installed)
            backend.captured = "fixture configuration"
        backend.verify_original.side_effect = ready
        ev = release.evidence
        loader, guard = b"fixture loader", b"fixture guard"
        policy = {"backup": {"name": "fixture", "manifest_sha256": ident(80),
                             "receipt_sha256": ident(81)},
                  "loader_sha256": ev.bridge.sha(loader), "existing_mu": {}}
        self.native_review = (policy, {"database": "fixture", "prefix": "wp_"}, self.review)
        def layout(root, row, *, installed=False):
            if installed:
                self.assertTrue(self.installed)
            return {"fixture-loader": {"type": "file"}} if self.installed else {}
        def enroll(root, row, raw_loader, raw_guard):
            self.assertEqual((row, raw_loader, raw_guard), (policy, loader, guard))
            self.enroll_files()
        def live(record, actual):
            self.assertIs(actual, backend)
            self.assertEqual(record, self.prepared)
            self.observe()
            return {"wordpress_id": identity, "transaction": self.tx,
                    "runtime_running": True, "in_progress": 0}
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.native_actions = stack.enter_context(patch.object(ev.live, "active_actions", return_value=0))
        self.native_enroll = stack.enter_context(patch.object(ev.bridge, "enroll_files", side_effect=enroll))
        self.native_backup = stack.enter_context(patch.object(release.backup, "verify"))
        self.native_probe = stack.enter_context(patch.object(ev, "collect", side_effect=live))
        self.native_lock = stack.enter_context(patch.object(release, "_host_lock",
                                                              side_effect=contextlib.nullcontext))
        for obj, name, kwargs in (
            (release, "NativeBackend", {"return_value": backend}),
            (release, "AccessFence", {"return_value": self.fence}),
            (release.outer, "MARKER", {"new": self.root / "marker"}),
            (release.outer, "require_package_clear", {}),
            (release.outer, "activation_state", {"return_value": "active"}),
            (release, "require_boot_clear", {}),
            (release, "require_runtime_unit_ready", {}),
            (ev, "read_review", {"side_effect": lambda record: self.native_review}),
            (ev, "verify_release_pair", {}),
            (ev, "volume_binding", {}),
            (ev, "verify_static", {"side_effect": lambda *a: self.native_review}),
            (ev.host, "verify_host", {}),
            (ev.host, "read_private", {"side_effect": lambda path, **kw: loader if path.name == "loader.php" else guard}),
            (ev.writers, "verify", {}),
            (ev.bridge, "GUARD_SHA", {"new": ev.bridge.sha(guard)}),
            (ev.bridge, "inspect_layout", {"side_effect": layout}),
            (ev.bridge, "stopped_scope", {}),
        ):
            stack.enter_context(patch.object(obj, name, **kwargs))
        self.native_backend = backend
        def invoke():
            with release._host_lock():
                return release._prepare_locked(self.prepared, self.review, lambda path: "no-data-change",
                                               self.ledger, backend, self.fence)
        self.native_invoke = invoke

    def test_native_callbacks_ready_without_reopening_or_release(self):
        self.native_callbacks_fixture()
        result = self.native_invoke()
        self.assertEqual(result["state"], "bridge-maintenance-ready")
        self.assertFalse(result["release_performed"])
        self.assertEqual(result["access"], "closed")
        self.assertEqual(self.events, ["close", "stop", "enroll", "start", "live", "live"])
        self.native_lock.assert_called_once()
        self.native_backup.assert_called_once()
        self.native_enroll.assert_called_once()
        self.native_backend.identity.stop.assert_called_once()
        self.native_backend.start.assert_called_once()
        self.assertIsNone(self.native_backend.captured)
        self.fence.reopen.assert_not_called()
        self.assertEqual(self.native_invoke(), result)
        self.native_backend.start.assert_called_once()

    def test_native_callbacks_resume_after_stop_without_replaying_stop(self):
        self.native_callbacks_fixture()
        stop = self.native_backend.identity.stop.side_effect
        def interrupt(*args):
            stop(*args)
            raise RuntimeError("interrupted")
        self.native_backend.identity.stop.side_effect = interrupt
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            self.native_invoke()
        self.assertEqual(self.journal.read()["phase"], "fenced")
        self.native_backend.identity.stop.side_effect = stop
        self.assertEqual(self.native_invoke()["state"], "bridge-maintenance-ready")
        self.native_backend.identity.stop.assert_called_once()
        self.fence.reopen.assert_not_called()

    def test_native_callbacks_refuse_active_actions_before_stop(self):
        self.native_callbacks_fixture()
        self.native_actions.return_value = 1
        with self.assertRaisesRegex(ValueError, "active-actions"):
            self.native_invoke()
        self.assertEqual(self.journal.read()["phase"], "fenced")
        self.native_backend.identity.stop.assert_not_called()
        self.native_enroll.assert_not_called()
        self.fence.reopen.assert_not_called()

    def test_native_callbacks_refuse_review_and_original_identity_drift(self):
        self.native_callbacks_fixture()
        self.native_backend.inventory.return_value["slots"]["canonical"] = ident(999)
        with self.assertRaisesRegex(ValueError, "original-drift"):
            self.native_invoke()
        self.assertIsNone(self.journal.read())
        self.fence.close.assert_not_called()
        self.native_review = (*self.native_review[:2], ident(91))
        with self.assertRaisesRegex(ValueError, "review-drift"):
            self.native_invoke()
        self.native_backend.identity.stop.assert_not_called()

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
        self.assertEqual(m.HandoffStore(self.ledger, self.tx).read(), row)
        self.assertEqual(m.ready_intent(self.ledger, self.prepared), row)
        self.closed(self.tx)
        self.assertEqual(PreparedStore(self.ledger).read(self.tx),self.prepared)
        self.fence.reopen.assert_not_called()
        with self.assertRaisesRegex(ValueError,"release-unbound"):
            select_boot_route(ledger=self.ledger,outer_path=self.root/"outer.json",
                marker=self.root/"marker",policy_present=True)

    def test_interruption_between_intent_and_clear_is_resumable(self):
        row = self.invoke()
        with patch.object(m.MaintenanceJournal, "clear_ready",
                          side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                m.handoff(row=row, ledger=self.ledger, fence=self.fence, verify_ready=self.live)
        self.assertEqual(self.journal.read(), row)
        self.assertEqual(m.HandoffStore(self.ledger, self.tx).read(), row)
        self.closed(self.tx)
        m.handoff(row=row, ledger=self.ledger, fence=self.fence, verify_ready=self.live)
        self.assertIsNone(self.journal.read())
        # Re-entering after clear proves the original live state again.
        m.handoff(row=row, ledger=self.ledger, fence=self.fence, verify_ready=self.live)
        self.assertEqual(m.HandoffStore(self.ledger, self.tx).read(), row)
        self.enroll.assert_called_once()
        self.fence.reopen.assert_not_called()

    def test_conflicting_intent_never_clears_active_journal(self):
        row = self.invoke()
        store = m.HandoffStore(self.ledger, self.tx)
        store.save(dict(row, review_sha256=ident(91)))
        with self.assertRaisesRegex(ValueError, "intent-missing-or-drifted"):
            m.handoff(row=row, ledger=self.ledger, fence=self.fence, verify_ready=self.live)
        self.assertEqual(self.journal.read(), row)
        self.closed(self.tx)

    def test_saved_handoff_cannot_reenroll_original(self):
        row = self.invoke()
        m.handoff(row=row, ledger=self.ledger, fence=self.fence, verify_ready=self.live)
        self.fence.path.unlink()  # Simulate later terminal access reopening.
        with self.assertRaisesRegex(ValueError, "handoff-already-recorded"):
            self.invoke()
        self.enroll.assert_called_once()
        self.fence.close.assert_called_once()

    def test_release_and_recovery_bind_exact_prior_and_review(self):
        row = self.invoke()
        session = Mock(prepared=self.prepared, ledger=self.ledger,
                       review=({}, {}, self.review))
        self.assertEqual(release.intent_binding(session, None, recovering=False), row)
        with self.assertRaisesRegex(ValueError, "prior-receipt-drift"):
            release.intent_binding(session, {"state": "succeeded"}, recovering=False)
        session.review = ({}, {}, ident(91))
        with self.assertRaisesRegex(ValueError, "review-drift"):
            release.intent_binding(session, None, recovering=False)
        session.review = ({}, {}, self.review)
        receipt = {"state": "switching", "c1_transaction": self.tx,
                   "migration_policy": row["migration_policy"], "runtime_required": True,
                   "target": str(release.up.RELEASES / self.prepared["new_release"]),
                   "previous": str(release.up.RELEASES / self.prepared["old_release"])}
        with self.assertRaisesRegex(ValueError, "recovery-intent-unverified"):
            release.intent_binding(session, receipt, recovering=True)
        m.handoff(row=row, ledger=self.ledger, fence=self.fence, verify_ready=self.live)
        self.assertEqual(release.intent_binding(session, receipt, recovering=True), row)
        for changes in (dict(target="/foreign"), dict(previous="/foreign"),
                        dict(migration_policy="backward-compatible"),
                        dict(runtime_required=False), dict(c1_transaction=ident(99))):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "recovery-binding-drift"):
                release.intent_binding(session, dict(receipt, **changes), recovering=True)

    def test_marker_only_gap_remains_closed_and_unmodified(self):
        row = self.invoke()
        m.handoff(row=row, ledger=self.ledger, fence=self.fence, verify_ready=self.live)
        marker = self.root / "marker"
        marker.write_bytes(c1_marker_bytes(self.tx))
        marker.chmod(0o600)
        session = Mock(prepared=self.prepared, ledger=self.ledger)
        with patch.object(release.outer, "MARKER", marker):
            with self.assertRaisesRegex(ValueError, "marker-without-receipt"):
                release.verify_fresh_boundary(session)
        self.assertEqual(marker.read_bytes(), c1_marker_bytes(self.tx))
        self.assertEqual(m.HandoffStore(self.ledger, self.tx).read(), row)
        self.closed(self.tx)

    def orphan_fixture(self):
        row = self.invoke()
        m.handoff(row=row, ledger=self.ledger, fence=self.fence, verify_ready=self.live)
        marker = self.root / "marker"
        marker.write_bytes(c1_marker_bytes(self.tx))
        marker.chmod(0o600)
        archived = marker.with_name("bridge-pre-receipt-marker-" + self.tx)
        previous = self.root / self.prepared["old_release"]
        previous.mkdir()
        current = self.root / "current"
        current.symlink_to(previous, target_is_directory=True)
        session = Mock(prepared=self.prepared, ledger=self.ledger,
                       review=({}, {}, self.review), fence=self.fence)
        session.backend.current = current
        session.backend.outer_path = self.root / "outer.json"
        session.archive.read.return_value = None
        session.live.side_effect = lambda record: self.observe()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        for obj, name, kwargs in (
            (release, "_host_lock", {"side_effect": contextlib.nullcontext}),
            (release, "_session", {"return_value": session}),
            (release, "marker_custody", {}),
            (release.outer, "MARKER", {"new": marker}),
            (release.up, "RELEASES", {"new": self.root}),
            (release, "ReleaseCallbacks", {}),
            (release, "fenced_install", {}),
            (release, "fenced_recover", {}),
        ):
            stack.enter_context(patch.object(obj, name, **kwargs))
        self.reconcile = lambda: release.reconcile_orphan_marker(
            transaction=self.tx, intent_sha256=release.digest(row),
            migration_policy=lambda path: row["migration_policy"])
        return marker, archived, session

    def test_orphan_marker_archived_without_release_or_reopening(self):
        marker, archived, session = self.orphan_fixture()
        before = marker.stat()
        result = self.reconcile()
        self.assertEqual(result["state"], "pre-receipt-marker-archived")
        self.assertEqual(result["access"], "closed")
        self.assertFalse(result["release_performed"])
        self.assertFalse(result["deployment_authorized"])
        self.assertFalse(marker.exists())
        self.assertEqual(archived.read_bytes(), c1_marker_bytes(self.tx))
        self.assertEqual(archived.stat().st_ino, before.st_ino)
        self.assertFalse(session.backend.outer_path.exists())
        self.assertEqual(self.reconcile(), result)
        release.fenced_install.assert_not_called()
        release.fenced_recover.assert_not_called()
        self.fence.reopen.assert_not_called()
        self.closed(self.tx)

    def test_orphan_marker_interrupted_after_rename_is_resumable(self):
        marker, archived, _ = self.orphan_fixture()
        with patch.object(release.outer, "_sync_directory", side_effect=RuntimeError("power loss")):
            with self.assertRaisesRegex(RuntimeError, "power loss"):
                self.reconcile()
        self.assertFalse(marker.exists())
        self.assertEqual(archived.read_bytes(), c1_marker_bytes(self.tx))
        self.closed(self.tx)
        self.assertEqual(self.reconcile()["state"], "pre-receipt-marker-archived")

    def test_orphan_marker_with_receipt_stage_remains_pending(self):
        marker, archived, session = self.orphan_fixture()
        stage = session.backend.outer_path.with_suffix(".json.tmp")
        stage.write_bytes(b"partial receipt")
        with self.assertRaisesRegex(ValueError, "receipt-stage-present"):
            self.reconcile()
        self.assertEqual(marker.read_bytes(), c1_marker_bytes(self.tx))
        self.assertEqual(stage.read_bytes(), b"partial receipt")
        self.assertFalse(archived.exists())
        self.closed(self.tx)

    def test_orphan_marker_wrong_identity_or_recurrence_refused(self):
        marker, archived, _ = self.orphan_fixture()
        marker.write_bytes(c1_marker_bytes(ident(99)))
        with self.assertRaisesRegex(ValueError, "marker-transaction-drift"):
            self.reconcile()
        self.assertFalse(archived.exists())
        marker.write_bytes(c1_marker_bytes(self.tx))
        self.reconcile()
        marker.write_bytes(c1_marker_bytes(self.tx))
        marker.chmod(0o600)
        with self.assertRaisesRegex(ValueError, "ambiguous-or-missing"):
            self.reconcile()
        self.assertEqual(marker.read_bytes(), archived.read_bytes())
        self.closed(self.tx)

    def test_orphan_marker_runtime_drift_prevents_archival(self):
        marker, archived, session = self.orphan_fixture()
        session.live.side_effect = ValueError("runtime-drift")
        with self.assertRaisesRegex(ValueError, "runtime-drift"):
            self.reconcile()
        self.assertTrue(marker.exists())
        self.assertFalse(archived.exists())
        self.closed(self.tx)

    def test_orphan_marker_changed_pointer_prevents_archival(self):
        marker, archived, session = self.orphan_fixture()
        target = self.root / self.prepared["new_release"]
        target.mkdir()
        session.backend.current.unlink()
        session.backend.current.symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "fresh-boundary-unverified"):
            self.reconcile()
        self.assertTrue(marker.exists())
        self.assertFalse(archived.exists())
        self.closed(self.tx)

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
