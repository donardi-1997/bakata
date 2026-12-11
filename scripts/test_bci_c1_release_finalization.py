"""Exercise real release executor ordering with fixture runtime callbacks."""
import os
from pathlib import Path
import tempfile
import unittest

import bakata_prod_release_executor as ex
from test_bakata_prod_release_executor import backup_fixture, release_fixture, NOW
from test_bci_c1_swap_journal import ident


class Interrupted(BaseException):
    pass


@unittest.skipUnless(os.name == "posix", "POSIX release lock and pointer")
class ReleaseFinalization(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.old = release_fixture(self.root/"releases", "old")
        self.new = release_fixture(self.root/"releases", "new")
        self.backup = backup_fixture(self.root/"backups")
        self.current, self.journal, self.marker, self.lock = (
            self.root/name for name in ("current", "journal", "marker", "lock"))
        ex._point(self.current, self.old)
        self.calls = []
        self.fail_smoke = False
        self.fail_finalize = False
        self.kill_apply = False
        self.kill_finalize = False

    def apply(self, release):
        self.calls.append(("apply", release))
        if self.kill_apply:
            raise Interrupted()

    def smoke(self):
        self.calls.append(("smoke", self.current.resolve()))
        if self.fail_smoke and self.current.resolve() == self.new:
            raise ValueError("injected-smoke-failure")

    def finalize(self, row):
        self.calls.append(("finalize", row["state"]))
        self.assertEqual(ex.read_journal(self.journal), row)
        self.assertTrue(self.marker.exists())
        self.assertEqual(self.marker.read_bytes(), ex.c1_marker_bytes(row["c1_transaction"]))
        with self.assertRaisesRegex(ValueError, "operations-lock-busy"):
            with ex.operations_lock(self.lock):
                self.fail("finalization must hold outer lock")
        if self.kill_finalize:
            raise Interrupted()
        if self.fail_finalize:
            raise RuntimeError("injected-finalization-failure")
        return {"state": "committed" if row["state"] == "succeeded" else "rolled-back",
                "transaction": row["c1_transaction"]}

    def common(self):
        return dict(current=self.current, journal=self.journal, marker=self.marker,
                    lock_factory=lambda: ex.operations_lock(self.lock),
                    smoke=self.smoke, runtime_apply=self.apply, runtime_preflight=lambda: None,
                    c1_finalize=self.finalize)

    def install(self, **kwargs):
        args = dict(self.common(), release=self.new, backup=self.backup, now=NOW,
                    migration_policy="no-data-change", c1_transaction=ident(1))
        args.update(kwargs)
        return ex.install(**args)

    def test_success_finalizes_under_lock_after_outer_commit(self):
        self.assertEqual(self.install()["state"], "succeeded")
        self.assertEqual(self.calls, [("apply", self.new), ("smoke", self.new), ("finalize", "succeeded")])
        self.assertFalse(self.marker.exists())

    def test_rollback_finalizes_after_verified_original(self):
        self.fail_smoke = True
        with self.assertRaisesRegex(ValueError, "smoke-failed-rolled-back"):
            self.install()
        self.assertEqual(self.calls[-3:], [("apply", self.old), ("smoke", self.old), ("finalize", "rolled-back")])
        self.assertFalse(self.marker.exists())

    def test_terminal_failure_retains_marker_and_receipt_then_retries(self):
        self.fail_finalize = True
        with self.assertRaisesRegex(ValueError, "c1-finalization-required"):
            self.install()
        self.assertTrue(self.marker.exists())
        self.assertEqual(ex.read_journal(self.journal)["state"], "succeeded")
        self.assertEqual(self.current.resolve(), self.new)
        self.fail_finalize = False
        self.assertEqual(ex.recover(**self.common())["state"], "succeeded")
        self.assertFalse(self.marker.exists())
        self.assertNotIn(("apply", self.old), self.calls)

    def test_interrupted_apply_recovers_before_removing_marker(self):
        self.kill_apply = True
        with self.assertRaises(Interrupted):
            self.install()
        self.assertTrue(self.marker.exists())
        self.kill_apply = False
        self.assertEqual(ex.recover(**self.common())["state"], "rolled-back")
        self.assertEqual(self.current.resolve(), self.old)
        self.assertEqual(self.calls[-1], ("finalize", "rolled-back"))
        self.assertFalse(self.marker.exists())

    def test_interrupt_after_outer_success_never_rolls_back(self):
        self.kill_finalize = True
        with self.assertRaises(Interrupted):
            self.install()
        self.assertTrue(self.marker.exists())
        self.assertEqual(ex.read_journal(self.journal)["state"], "succeeded")
        self.kill_finalize = False
        self.assertEqual(ex.recover(**self.common())["state"], "succeeded")
        self.assertEqual(self.current.resolve(), self.new)
        self.assertFalse(self.marker.exists())

    def test_mismatched_marker_refuses_before_recovery(self):
        self.kill_apply = True
        with self.assertRaises(Interrupted):
            self.install()
        self.marker.write_bytes(ex.c1_marker_bytes(ident(99)))
        self.kill_apply = False
        before = list(self.calls)
        with self.assertRaisesRegex(ValueError, "marker-transaction-drift"):
            ex.recover(**self.common())
        self.assertEqual(self.calls, before)
        self.assertEqual(self.current.resolve(), self.new)
        self.assertTrue(self.marker.exists())

    def test_missing_finalizer_refuses_before_mutations(self):
        with self.assertRaisesRegex(ValueError, "invalid-c1-release-transaction"):
            self.install(c1_finalize=None)
        self.assertFalse(self.marker.exists())
        self.kill_apply = True
        with self.assertRaises(Interrupted):
            self.install()
        args = self.common()
        args["c1_finalize"] = None
        with self.assertRaisesRegex(ValueError, "c1-recovery-finalizer-required"):
            ex.recover(**args)
        self.assertTrue(self.marker.exists())
        self.assertEqual(self.current.resolve(), self.new)


if __name__ == "__main__":
    unittest.main()
