"""Offline integration tests for the first guarded release handoff."""
import contextlib
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock,patch

import bakata_c1_bridge_release as m
from test_bci_c1_swap_journal import record,ident


class ReviewedBridgeTests(unittest.TestCase):
    def setUp(self):
        self.prepared=record()
        self.ledger=Mock()
        self.ledger.read.return_value=None
        self.backend=Mock()
        self.fence=Mock()
        self.archive=Mock()
        self.archive.read.return_value=None
        self.review=({"backup":{"name":"fixture"}},{"review":"fixture"},ident(90))
        with patch.object(m,"PreparedStore") as store, patch.object(m,"TerminalArchive",return_value=self.archive),patch.object(m.evidence,"read_review",return_value=self.review):
            store.return_value.read.return_value=self.prepared
            self.session=m.ReviewedBridge(prepared=self.prepared,ledger=self.ledger,
                    backend=self.backend,fence=self.fence)

    def test_static_follows_current_record_and_exact_policy(self):
        current=dict(self.prepared,phase="verified",candidate_id=ident(9))
        self.ledger.read.return_value=current
        with patch.object(m,"require_runtime_unit_ready"),patch.object(m.evidence,"verify_static",return_value=self.review) as check:
            self.session.static()
            check.assert_called_once_with(current,self.backend)
            check.return_value=({}, {}, ident(91))
            with self.assertRaisesRegex(ValueError,"policy-drift"):
                self.session.static()

    def test_archive_binds_terminal_receipt_and_record(self):
        current=dict(self.prepared,phase="committed",candidate_id=ident(9))
        receipt={"c1_transaction":self.prepared["transaction"],"state":"succeeded"}
        self.archive.read.return_value={"record":current,"outer_sha256":m.digest(receipt)}
        with patch.object(m,"read_outer",return_value=receipt) as read:
            self.assertEqual(self.session.record(),current)
            read.return_value=dict(receipt,state="rolled-back")
            with self.assertRaisesRegex(ValueError,"archive-drift"):
                self.session.record()

    def test_foreign_live_record_rejected_before_probe(self):
        with patch.object(self.session,"static"),patch.object(m.evidence,"collect") as probe:
            foreign=dict(self.prepared,phase="verified",candidate_id=ident(9))
            with self.assertRaisesRegex(ValueError,"live-record-drift"):
                self.session.live(foreign)
            probe.assert_not_called()

    def test_live_rechecks_static_and_record_after_probe(self):
        with patch.object(self.session,"static") as static,patch.object(m.evidence,"collect",return_value={"state":"observed"}) as probe:
            self.assertEqual(self.session.live(self.prepared),{"state":"observed"})
            self.assertEqual(static.call_count,2)
            probe.assert_called_once_with(self.prepared,self.backend)
            probe.side_effect=lambda *args:self.ledger.read.configure_mock(return_value=dict(self.prepared,phase="verified",candidate_id=ident(9)))
            with self.assertRaisesRegex(ValueError,"live-record-drift"):
                self.session.live(self.prepared)


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.row=record()
        self.tx=self.row["transaction"]
        self.sha=self.row["new_release"].split("-",1)[0]
        self.session=Mock()
        self.session.prepared=self.row
        self.session.record.return_value=self.row
        self.session.archive.read.return_value=None
        self.session.review=({"backup":{"name":"fixture","manifest_sha256":ident(91),
                         "receipt_sha256":ident(92)}},{},ident(90))
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        previous=root/self.row["old_release"]
        previous.mkdir()
        self.session.backend.current=root/"current"
        self.session.backend.current.symlink_to(previous,target_is_directory=True)
        self.migration=Mock(return_value="no-data-change")
        self.smoke=Mock()
        self.receipt={"state":"switching","c1_transaction":self.tx,
                      "migration_policy":"no-data-change"}
        self.stack=contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        def mock(name,**kwargs):
            return self.stack.enter_context(patch("bakata_c1_bridge_release."+name,**kwargs))
        mock("_host_lock",side_effect=contextlib.nullcontext)
        mock("_session",return_value=self.session)
        mock("require_boot_clear")
        self.intent = {"migration_policy": "no-data-change", "review_sha256": ident(90)}
        self.binding = mock("intent_binding", return_value=self.intent)
        self.boundary = mock("verify_fresh_boundary")
        self.handoff = mock("maintenance.handoff", side_effect=lambda **kw: kw["verify_ready"]())
        self.store = mock("maintenance.HandoffStore")
        self.store.return_value.read.return_value = self.intent
        self.backup=mock("backup.verify",return_value=Path("/synthetic/backup"))
        self.install=mock("fenced_install",return_value={"state":"succeeded"})
        self.read=mock("read_outer",return_value=self.receipt)
        self.recover=mock("fenced_recover",return_value={"state":"rolled-back","access":"open"})

    def execute(self,sha=None):
        return m.execute_enrolled(sha=sha or self.sha,transaction=self.tx,
                                 migration_policy=self.migration,smoke=self.smoke)

    def recovery(self):
        return m.recover_enrolled(transaction=self.tx,migration_policy=self.migration,smoke=self.smoke)

    def test_first_release_requires_restored_backup_and_fixed_verifiers(self):
        result=self.execute()
        self.assertFalse(result["commercial_recovery_verified"])
        self.assertTrue(self.backup.call_args.kwargs["fresh"])
        self.handoff.assert_called_once()
        self.assertEqual(self.handoff.call_args.kwargs["row"], self.intent)
        self.assertGreaterEqual(self.session.live.call_count, 2)
        kwargs=self.install.call_args.kwargs
        self.assertTrue(kwargs["preclosed"])
        self.assertEqual(kwargs["verify_live"],self.session.live)
        self.assertEqual(kwargs["prepared"],self.row)
        kwargs["verify_containment"]()
        self.migration.return_value="backward-compatible"
        with self.assertRaisesRegex(ValueError,"migration-drift"):
            kwargs["verify_containment"]()

    def test_wrong_sha_or_stale_backup_never_installs(self):
        with self.assertRaisesRegex(ValueError,"sha-drift"):
            self.execute("f"*40)
        self.backup.side_effect=ValueError("backup stale")
        with self.assertRaisesRegex(ValueError,"backup stale"):
            self.execute()
        self.install.assert_not_called()
        self.handoff.assert_not_called()

    def test_changed_reviewed_migration_never_clears_maintenance(self):
        self.migration.return_value = "backward-compatible"
        with self.assertRaisesRegex(ValueError, "migration-drift"):
            self.execute()
        self.handoff.assert_not_called()
        self.install.assert_not_called()

    def test_warm_recovery_keeps_original_review_without_fresh_backup(self):
        self.assertEqual(self.recovery()["state"],"rolled-back")
        kwargs=self.recover.call_args.kwargs
        self.assertFalse(kwargs["cold"])
        self.assertEqual(kwargs["verify_live"],self.session.live)
        self.backup.assert_not_called()

    def test_unbound_recovery_refused(self):
        self.read.return_value=None
        with self.assertRaisesRegex(ValueError,"recovery-unbound"):
            self.recovery()
        self.recover.assert_not_called()


if __name__=="__main__":
    unittest.main()
