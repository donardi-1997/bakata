"""Orchestration ordering and failure boundaries, with injected dependencies."""
import contextlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import bakata_c1_fenced_release as mod
from test_bci_c1_swap_journal import record


class FencedReleaseTests(unittest.TestCase):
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
        self.backend.current.symlink_to(self.releases/self.r["old_release"])
        self.backend.outer_path = self.root/"outer"
        self.activation = self.root/"active"
        self.activation.touch()
        self.marker = self.root/"marker"
        self.fence = Mock()
        self.fence.path = self.root/"fence"
        self.callbacks = Mock()
        self.callbacks.archive.read.return_value = None
        self.events = []
        self.fence.close.side_effect = lambda tx: self.events.append("close")
        self.fence.verify_closed.side_effect = lambda tx: self.events.append("verify-closed")
        self.fence.reopen.side_effect = self.reopen
        self.containment = Mock()
        self.smoke = Mock()
        self.receipt = {"state":"succeeded","c1_transaction":self.r["transaction"]}
        self.error = None
        self.live = None
        self.preclosed = False
        self.durable = self.r
        self.prior = None
        self.callbacks._record.return_value = None

    def reopen(self, tx, *, validate_terminal):
        validate_terminal()
        self.events.append("reopen")

    def install(self, **kw):
        self.events.append("install")
        kw["runtime_preflight"]()
        kw["runtime_apply"](kw["release"])
        kw["smoke"]()
        if self.error and str(self.error) != "smoke-failed-rolled-back":
            raise self.error
        kw["c1_finalize"](self.receipt)
        self.callbacks.archive.read.return_value = {"evidence":True,"record":None}
        if self.error:
            raise self.error
        return {"state":"succeeded"}

    def invoke(self):
        with contextlib.ExitStack() as stack:
            for target, kwargs in (
                ("j.up.RELEASES", {"new":self.releases}),
                ("require_boot_clear", {}),
                ("outer.verify_backup", {}),
                ("outer.verify_release", {}),
                ("PreparedStore", {}),
                ("ReleaseCallbacks", {"return_value":self.callbacks}),
                ("read_outer", {"side_effect": ([self.prior,self.receipt] if self.preclosed else None),
                                "return_value":self.receipt}),
                ("outer.install", {"side_effect":self.install})):
                obj=stack.enter_context(patch("bakata_c1_fenced_release."+target, **kwargs))
                if target=="PreparedStore":
                    self.store=obj.return_value
                    self.store.read.return_value=self.durable
            return mod.fenced_install(
                prepared=self.r, ledger=Mock(), backend=self.backend, backup=self.root/"backup",
                marker=self.marker, activation=self.activation, migration_policy="no-data-change",
                lock_factory=contextlib.nullcontext, verify_containment=self.containment,
                smoke=self.smoke, fence_factory=lambda ledger:self.fence, verify_live=self.live,
                preclosed=self.preclosed)

    def test_close_before_install_and_reopen_after_validation(self):
        self.assertEqual(self.invoke()["state"],"succeeded")
        self.assertEqual(self.events[0:2],["close","install"])
        self.assertEqual(self.events[-1],"reopen")
        self.callbacks._archived.assert_called_once()
        self.assertGreaterEqual(self.events.count("verify-closed"),4)

    def test_ambiguous_failure_stays_closed(self):
        self.error = ValueError("runtime-rollback-unverified")
        with self.assertRaisesRegex(ValueError,"runtime-rollback-unverified"):
            self.invoke()
        self.fence.reopen.assert_not_called()

    def test_verified_rollback_reopens_then_raises_original(self):
        self.error = ValueError("smoke-failed-rolled-back")
        self.receipt["state"] = "rolled-back"
        with self.assertRaisesRegex(ValueError,"smoke-failed-rolled-back"):
            self.invoke()
        self.assertEqual(self.events[-1],"reopen")

    def test_containment_failure_before_fence(self):
        self.containment.side_effect = ValueError("writer-unverified")
        with self.assertRaisesRegex(ValueError,"writer-unverified"):
            self.invoke()
        self.fence.close.assert_not_called()

    def test_stale_terminal_receipt_stays_closed(self):
        self.receipt["c1_transaction"] = "f"*64
        with self.assertRaisesRegex(ValueError,"terminal-evidence-required"):
            self.invoke()
        self.assertNotIn("reopen",self.events)

    def test_live_probe_only_at_running_boundaries(self):
        self.live = Mock(side_effect=lambda row:self.events.append("live"))
        self.assertEqual(self.invoke()["state"],"succeeded")
        self.assertEqual(self.events.count("live"),3)
        self.assertLess(self.events.index("close"),self.events.index("live"))
        self.assertLess(self.events.index("live"),self.events.index("install"))
        self.assertEqual(self.events[-2:],["live","reopen"])

    def test_failed_initial_live_probe_never_mutates(self):
        self.live = Mock(side_effect=ValueError("live-evidence-denied"))
        with self.assertRaisesRegex(ValueError,"live-evidence-denied"):
            self.invoke()
        self.assertNotIn("install",self.events)
        self.fence.reopen.assert_not_called()

    def test_failed_terminal_probe_never_reopens(self):
        self.live = Mock(side_effect=[None,None,ValueError("terminal-live-denied")])
        with self.assertRaisesRegex(ValueError,"terminal-live-denied"):
            self.invoke()
        self.assertNotIn("reopen",self.events)

    def test_preclosed_requires_real_live_verifier(self):
        self.preclosed=True
        with self.assertRaisesRegex(ValueError,"preclosed-live-verifier-required"):
            self.invoke()
        self.fence.reopen.assert_not_called()

    def test_preclosed_durable_descriptor_and_live_gate_before_mutation(self):
        self.preclosed=True
        self.live=Mock(side_effect=lambda row:self.events.append("live"))
        self.assertEqual(self.invoke()["state"],"succeeded")
        self.store.read.assert_called_once_with(self.r["transaction"])
        self.store.save.assert_not_called()
        self.fence.close.assert_not_called()
        self.assertLess(self.events.index("live"),self.events.index("install"))
        self.assertEqual(self.events[-2:],["live","reopen"])

    def test_preclosed_descriptor_mismatch_or_used_transaction_refused(self):
        self.preclosed=True
        self.live=Mock()
        self.durable=dict(self.r,transaction="f"*64)
        with self.assertRaisesRegex(ValueError,"preclosed-descriptor-drift"):
            self.invoke()
        self.durable=self.r
        self.prior=self.receipt
        with self.assertRaisesRegex(ValueError,"preclosed-transaction-already-used"):
            self.invoke()
        self.live.assert_not_called()
        self.fence.reopen.assert_not_called()

    def test_preclosed_fence_drift_never_installs(self):
        self.preclosed=True
        self.live=Mock()
        self.fence.verify_closed.side_effect=ValueError("wrong fence")
        with self.assertRaisesRegex(ValueError,"wrong fence"):
            self.invoke()
        self.assertNotIn("install",self.events)
        self.fence.reopen.assert_not_called()


if __name__=="__main__":
    unittest.main()
