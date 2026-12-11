import os
from pathlib import Path
import tempfile
import unittest

import bakata_c1_swap_journal as j
from bakata_c1_release_callbacks import ReleaseCallbacks
from test_bci_c1_swap_executor import Backend, Interrupted
from test_bci_c1_swap_journal import record, ident, outer_receipt


@unittest.skipUnless(os.name == "posix", "private archive custody")
class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.row = record()
        self.ledger = j.Journal(Path(temp.name)/"transaction.json")
        self.backend = Backend(self.row)

    def callback(self, checkpoint=None):
        return ReleaseCallbacks(self.row, self.ledger, self.backend, checkpoint)

    def stage(self):
        callback = self.callback()
        callback.apply(j.up.RELEASES/self.row["new_release"])
        self.backend.outer = outer_receipt(self.row, "succeeded")
        return callback

    def test_terminal_commit_archives_and_repeat_does_not_retire_again(self):
        callback = self.stage()
        self.assertEqual(callback.finalize(self.backend.outer)["state"], "committed")
        self.assertIsNone(self.ledger.read())
        evidence = callback.archive.read()
        self.assertEqual(evidence["record"]["phase"], "committed")
        self.assertEqual(callback.archive.path.stat().st_mode & 0o777, 0o600)
        callback.preflight()
        self.assertEqual(callback.finalize(self.backend.outer)["wordpress_id"], ident(9))
        self.assertEqual(self.backend.events.count("retire-previous"), 1)

    def test_interrupt_after_archive_then_resume(self):
        self.stage()
        def kill(phase):
            if phase == "archive-sealed":
                raise Interrupted()
        with self.assertRaises(Interrupted):
            self.callback(kill).finalize(self.backend.outer)
        self.assertIsNotNone(self.ledger.read())
        self.assertIsNotNone(self.callback().archive.read())
        self.callback().preflight()
        self.assertEqual(self.callback().finalize(self.backend.outer)["state"], "committed")
        self.assertIsNone(self.ledger.read())
        self.assertEqual(self.backend.events.count("retire-previous"), 1)

    def test_rollback_without_inner_journal_is_archived(self):
        self.backend.pointer = self.row["old_release"]
        self.backend.outer = outer_receipt(self.row, "rolled-back")
        callback = self.callback()
        self.assertEqual(callback.finalize(self.backend.outer)["state"], "rolled-back")
        self.assertIsNone(callback.archive.read()["record"])
        self.assertEqual(callback.finalize(self.backend.outer)["wordpress_id"], ident(2))

    def test_archive_tampering_and_receipt_drift_refused(self):
        callback = self.stage()
        callback.finalize(self.backend.outer)
        changed = dict(self.backend.outer, migration_policy="backward-compatible")
        self.backend.outer = changed
        with self.assertRaisesRegex(ValueError, "receipt-drift"):
            callback.finalize(changed)
        callback.archive.path.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "unsafe-c1-terminal-archive"):
            callback.archive.read()


if __name__ == "__main__":
    unittest.main()
