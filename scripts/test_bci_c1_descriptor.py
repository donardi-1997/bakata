import json
import os
from pathlib import Path
import tempfile
import unittest

import bakata_c1_swap_journal as j
from bakata_c1_descriptor import PreparedStore, require_boot_clear
from bakata_c1_release_callbacks import ReleaseCallbacks
from test_bci_c1_swap_executor import Backend
from test_bci_c1_swap_journal import record, ident, outer_receipt


@unittest.skipUnless(os.name == "posix", "POSIX custody")
class DescriptorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ledger = j.Journal(self.root/"transaction.json")
        self.store = PreparedStore(self.ledger)
        self.row = record()
        self.outer = self.root/"outer.json"
        self.marker = self.root/"marker"

    def receipt(self, value):
        self.outer.write_text(json.dumps(value))
        self.outer.chmod(0o600)

    def gate(self, current=None):
        return require_boot_clear(ledger=self.ledger, outer_path=self.outer,
                                  marker=self.marker, policy_present=True,
                                  current=current)

    def test_prepared_reopen_and_no_overwrite(self):
        self.assertEqual(self.store.save(self.row), self.row)
        self.assertEqual(PreparedStore(self.ledger).read(self.row["transaction"]), self.row)
        self.assertEqual(self.store.save(self.row), self.row)
        with self.assertRaisesRegex(ValueError, "descriptor-conflict"):
            self.store.save(dict(self.row, base_ip="172.20.0.5"))
        with self.assertRaises(ValueError):
            self.store.read("../foreign")
        with self.assertRaises(ValueError):
            self.store.read(ident(99))

    def test_descriptor_custody(self):
        self.store.save(self.row)
        path = self.store.descriptor(self.row["transaction"]).path
        path.chmod(0o644)
        with self.assertRaises(ValueError):
            self.store.read(self.row["transaction"])
        path.unlink()
        path.symlink_to("/etc/passwd")
        with self.assertRaises(ValueError):
            self.store.read(self.row["transaction"])

    def test_boot_blocks_marker_inner_and_outer(self):
        self.assertEqual(self.gate(), "clear")
        self.marker.touch()
        with self.assertRaisesRegex(ValueError, "installation-pending"):
            self.gate()
        self.marker.unlink()
        self.ledger.begin(self.row)
        with self.assertRaisesRegex(ValueError, "inner-transaction-pending"):
            self.gate()
        self.ledger.path.unlink()
        self.receipt(outer_receipt(self.row))
        with self.assertRaisesRegex(ValueError, "outer-transaction-pending"):
            self.gate()

    def test_terminal_receipt_without_evidence_refused(self):
        self.store.save(self.row)
        self.receipt(outer_receipt(self.row, "succeeded"))
        with self.assertRaisesRegex(ValueError, "terminal-evidence"):
            self.gate(j.up.RELEASES/self.row["new_release"])

    def test_completed_release_boot_gate_and_drift(self):
        self.store.save(self.row)
        backend = Backend(self.row)
        callback = ReleaseCallbacks(self.row, self.ledger, backend)
        callback.apply(j.up.RELEASES/self.row["new_release"])
        backend.outer = outer_receipt(self.row, "succeeded")
        callback.finalize(backend.outer)
        self.receipt(backend.outer)
        self.assertEqual(self.gate(j.up.RELEASES/self.row["new_release"]), "clear")
        with self.assertRaisesRegex(ValueError, "terminal-release-drift"):
            self.gate(j.up.RELEASES/self.row["old_release"])
        self.receipt(dict(backend.outer, migration_policy="backward-compatible"))
        with self.assertRaisesRegex(ValueError, "terminal-evidence"):
            self.gate(j.up.RELEASES/self.row["new_release"])

    def test_unsafe_receipt_refused(self):
        self.receipt(outer_receipt(self.row, "rolled-back"))
        self.outer.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "receipt-unsafe"):
            self.gate()


if __name__ == "__main__":
    unittest.main()
