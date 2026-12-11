"""Read-only decision regressions; no actual host resources."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import bakata_c1_swap_journal as j
import bakata_c1_stopped_recovery as recovery
from bakata_c1_descriptor import PreparedStore
from bakata_c1_release_callbacks import ReleaseCallbacks
import bakata_prod_release_executor as outer
from test_bci_c1_swap_executor import Backend
from test_bci_c1_swap_journal import record, ident, outer_receipt


@unittest.skipUnless(os.name == "posix", "POSIX custody")
class StoppedRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.row = record()
        self.ledger = j.Journal(self.root/"transaction.json")
        PreparedStore(self.ledger).save(self.row)
        self.marker = self.root/"marker"
        self.marker.write_bytes(outer.c1_marker_bytes(self.row["transaction"]))
        self.marker.chmod(0o600)
        self.receipt = self.root/"outer.json"
        self.current = self.root/"current"
        self.backend = Backend(self.row)
        self.backend.prepare_recovery = Mock()
        self.callback = ReleaseCallbacks(self.row, self.ledger, self.backend)
        self.releases = self.root/"releases"
        self.releases.mkdir()
        for name in (self.row["old_release"], self.row["new_release"]):
            (self.releases/name).mkdir()
        p = patch.object(j.up, "RELEASES", self.releases)
        p.start()
        self.addCleanup(p.stop)
        self.backend.outer = outer_receipt(self.row)
        self.backend.outer.update(previous=str(self.releases/self.row["old_release"]),
                                  target=str(self.releases/self.row["new_release"]))
        self.current.symlink_to(self.releases/self.row["new_release"])
        outer.write_journal(self.receipt, self.backend.outer)

    def run_recovery(self):
        with patch.object(recovery, "verify_release"), patch.object(recovery, "recover") as recover:
            recover.return_value = {"state": "succeeded" if self.backend.outer["state"] == "succeeded" else "rolled-back"}
            with patch.object(recovery, "require_boot_clear"):
                result = recovery.recover_pending(
                    ledger=self.ledger, outer_path=self.receipt, marker=self.marker,
                    current=self.current, lock_factory=lambda: outer.operations_lock(self.root/"lock"),
                    backend_factory=lambda row: self.backend, smoke=lambda: None)
            recover.assert_called_once()
            return result

    def test_no_inner_journal_starts_original_only(self):
        self.run_recovery()
        self.backend.prepare_recovery.assert_called_once_with(self.row, self.row["database_id"], ident(2))

    def test_recorded_rollback_starts_db_only(self):
        self.callback.apply(self.releases/self.row["new_release"])
        self.run_recovery()
        self.backend.prepare_recovery.assert_called_once_with(self.ledger.read(), self.row["database_id"], None)

    def test_durable_outer_commit_starts_new_canonical_only(self):
        self.callback.apply(self.releases/self.row["new_release"])
        self.backend.outer["state"] = "succeeded"
        outer.write_journal(self.receipt, self.backend.outer)
        self.run_recovery()
        self.backend.prepare_recovery.assert_called_once_with(self.ledger.read(), self.row["database_id"], ident(9))

    def test_unknown_candidate_never_starts_anything(self):
        self.backend.slots["next"] = ident(99)
        with self.assertRaisesRegex(ValueError, "recovery-ambiguous"):
            self.run_recovery()
        self.backend.prepare_recovery.assert_not_called()

    def test_wrong_marker_never_starts_anything(self):
        self.marker.write_bytes(outer.c1_marker_bytes(ident(99)))
        with self.assertRaisesRegex(ValueError, "marker-transaction-drift"):
            self.run_recovery()
        self.backend.prepare_recovery.assert_not_called()

    def test_empty_legacy_marker_never_starts_c1(self):
        self.marker.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "marker-transaction-drift"):
            self.run_recovery()
        self.backend.prepare_recovery.assert_not_called()

    def test_unbound_receipt_never_starts_anything(self):
        outer.write_journal(self.receipt, {"schema":outer.RECEIPT_SCHEMA,"state":"succeeded"})
        with self.assertRaisesRegex(ValueError, "transaction-unbound"):
            self.run_recovery()
        self.backend.prepare_recovery.assert_not_called()


if __name__ == "__main__":
    unittest.main()
