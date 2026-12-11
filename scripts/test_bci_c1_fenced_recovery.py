"""Recovery decisions under an existing transaction-bound access latch."""
import contextlib
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import bakata_c1_fenced_release as mod
from bakata_c1_terminal_archive import digest
from test_bci_c1_swap_journal import record, ident


class FencedRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.r = record()
        self.releases = self.root/"releases"
        self.releases.mkdir()
        for name in (self.r["old_release"], self.r["new_release"]):
            (self.releases/name).mkdir()
        self.backend = Mock()
        self.backend.current = self.root/"current"
        self.backend.current.symlink_to(self.releases/self.r["new_release"])
        self.backend.outer_path = self.root/"outer"
        self.activation = self.root/"active"
        self.activation.touch()
        self.marker = self.root/"marker"
        self.receipt = {"state":"succeeded","c1_transaction":self.r["transaction"]}
        self.final = dict(self.r,phase="committed",candidate_id=ident(9))
        self.evidence = {"record":self.final,"wordpress_id":ident(9),
                         "outer_sha256":digest(self.receipt)}
        self.callbacks = Mock()
        self.callbacks.archive.read.return_value = self.evidence
        self.callbacks._record.return_value = None
        self.backend.inventory.return_value = {
            "outer":self.receipt,"pointer_release":self.r["new_release"],
            "slots":{"canonical":ident(9),"previous":None,"next":None},
            "policy":dict(self.r["old_policy"],wordpress_id=ident(9))}
        self.fence = Mock()
        self.fence.bound.return_value = True
        self.fence.reopen.side_effect = lambda tx,validate_terminal: validate_terminal()
        self.containment = Mock()
        self.smoke = Mock()

    def invoke(self,cold=False,defer_reopen=False):
        with contextlib.ExitStack() as stack:
            for target, kwargs in (
                ("j.up.RELEASES",{"new":self.releases}),
                ("j.outer_decision",{"return_value":"commit"}),
                ("j.recovery_plan",{"return_value":{"state":"verify-committed"}}),
                ("PreparedStore",{}),
                ("ReleaseCallbacks",{"return_value":self.callbacks}),
                ("read_outer",{"return_value":self.receipt}),
                ("require_boot_clear",{}),
                ("outer.verify_release",{}),
                ("outer.require_c1_marker",{}),
                ("recover_pending",{"return_value":{"state":"succeeded"}}),
                ("outer.recover",{"return_value":{"state":"succeeded"}})):
                obj=stack.enter_context(patch("bakata_c1_fenced_release."+target,**kwargs))
                if target=="PreparedStore":
                    obj.return_value.read.return_value=self.r
                if target=="recover_pending":
                    self.cold_recover=obj
                if target=="outer.recover":
                    self.warm_recover=obj
            return mod.fenced_recover(ledger=Mock(),backend=self.backend,
                marker=self.marker,activation=self.activation,lock_factory=contextlib.nullcontext,
                verify_containment=self.containment,smoke=self.smoke,cold=cold,
                fence_factory=lambda ledger:self.fence,defer_reopen=defer_reopen)

    def test_deferred_cold_recovery_leaves_latch_closed(self):
        result=self.invoke(cold=True,defer_reopen=True)
        self.assertEqual(result["access"],"closed")
        self.fence.reopen.assert_not_called()
        self.callbacks._archived.assert_called_once()
        self.fence.close.assert_not_called()
        self.fence.verify_closed.assert_called()

    def test_archived_live_reopens_without_replay(self):
        self.assertEqual(self.invoke()["state"],"succeeded")
        self.backend.prepare_recovery.assert_not_called()
        self.cold_recover.assert_not_called()
        self.warm_recover.assert_not_called()
        self.callbacks._archived.assert_called_once()
        self.fence.reopen.assert_called_once()

    def test_archived_cold_starts_only_archived_identity(self):
        self.invoke(cold=True)
        self.backend.prepare_recovery.assert_called_once_with(
            self.final,self.r["database_id"],ident(9))
        self.cold_recover.assert_not_called()

    def test_pending_cold_delegates_to_existing_recovery(self):
        self.marker.touch()
        self.invoke(cold=True)
        self.cold_recover.assert_called_once()
        self.fence.reopen.assert_called_once()

    def test_pending_live_delegates_to_existing_recovery(self):
        self.marker.touch()
        self.invoke()
        self.warm_recover.assert_called_once()
        self.fence.reopen.assert_called_once()

    def test_no_receipt_never_reopens(self):
        self.receipt=None
        with self.assertRaisesRegex(ValueError,"receipt-unbound"):
            self.invoke()
        self.fence.close.assert_not_called()
        self.fence.reopen.assert_not_called()

    def test_wrong_latch_never_reopens(self):
        self.fence.bound.return_value=False
        with self.assertRaisesRegex(ValueError,"latch-missing"):
            self.invoke()
        self.fence.close.assert_not_called()

    def test_drifted_archive_stays_closed(self):
        self.evidence["outer_sha256"]="f"*64
        with self.assertRaisesRegex(ValueError,"archive-drift"):
            self.invoke()
        self.fence.reopen.assert_not_called()

    def test_containment_failure_keeps_latch(self):
        self.containment.side_effect=ValueError("writer-unverified")
        with self.assertRaisesRegex(ValueError,"writer-unverified"):
            self.invoke()
        self.fence.close.assert_called_once()
        self.fence.reopen.assert_not_called()

    def test_defer_requires_cold(self):
        with self.assertRaisesRegex(ValueError,"defer-requires-cold"):
            self.invoke(cold=False,defer_reopen=True)
        self.fence.close.assert_not_called()
        self.fence.reopen.assert_not_called()

    def test_cold_boot_refuses_nonquiescent_dependents_before_startup(self):
        self.fence.verify_closed.side_effect=ValueError("dependent-unit-busy")
        with self.assertRaisesRegex(ValueError,"dependent-unit-busy"):
            self.invoke(cold=True,defer_reopen=True)
        self.fence.close.assert_not_called()
        self.backend.prepare_recovery.assert_not_called()
        self.fence.reopen.assert_not_called()


if __name__=="__main__":
    unittest.main()
