from pathlib import Path
import unittest

import candidate_remote_s3 as remote


class ExplicitPointTests(unittest.TestCase):
    def test_receipt_identity_is_derived_from_exact_prefix(self):
        first = remote.backup_name("rehearsals/backup-20261210T003122Z/attempt-01/")
        second = remote.backup_name("rehearsals/backup-20261209T130701Z/attempt-01/")
        self.assertEqual((first, second), ("backup-20261210T003122Z", "backup-20261209T130701Z"))
        self.assertNotEqual(first, second)
        for prefix in ("rehearsals/backup-20261210T003122Z/", "rehearsals/other/attempt-01/", ""):
            with self.subTest(prefix=prefix):
                with self.assertRaises(ValueError):
                    remote.backup_name(prefix)

    def test_prefix_and_pin_names_are_bounded(self):
        for prefix in ("rehearsals/../attempt-01/", "rehearsals/backup-20261209T130701Z/",
                       "other/backup-20261209T130701Z/attempt-01/", 1):
            with self.subTest(prefix=prefix):
                with self.assertRaises(ValueError):
                    remote.put(None, "receipt.json", b"{}", prefix)
        for name in ("pin.json", "../pin.json", "remote-publication-attempt-1.pin.json"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    remote.persist_pin(None, {}, name)
        for name in ("remote-journal.jsonl", "remote-publication-attempt-1.jsonl"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    remote.ExclusiveJournal(Path("."), name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
