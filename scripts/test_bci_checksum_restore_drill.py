import datetime as dt
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import bakata_checksum_restore_drill as restore


class ChecksumRestoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.name = "backup-20261211T122250Z"
        self.base = self.root / self.name
        self.base.mkdir()
        self.raw = b"independently pinned manifest"
        self.pin = hashlib.sha256(self.raw).hexdigest()
        self.now = dt.datetime(2026, 12, 11, 17, tzinfo=dt.timezone.utc)
        self.evidence = {"captured": "2026-12-11T12:22:50+00:00",
                         "database_sha256": "a"*64, "wordpress_sha256": "b"*64}
        for patcher in (
            patch.object(restore.outer, "BACKUP_ROOT", self.root),
            patch.object(restore, "check_custody"),
            patch.object(restore.host, "read_private", return_value=self.raw),
            patch.object(restore.outer, "verify_backup", return_value=self.evidence),
        ):
            mock = patcher.start()
            self.addCleanup(patcher.stop)

    def test_exact_manifest_and_latest(self):
        self.assertEqual(restore.admit(self.name, self.pin, self.now),
                         (self.base, self.evidence))
        restore.outer.verify_backup.assert_called_once_with(self.base, self.now)

    def test_refuse_wrong_pin_before_backup_processing(self):
        with self.assertRaisesRegex(ValueError, "manifest-pin-mismatch"):
            restore.admit(self.name, "c"*64, self.now)
        restore.outer.verify_backup.assert_not_called()

    def test_refuse_older_backup_even_if_checksums_pass(self):
        (self.root / "backup-20261211T123000Z").mkdir()
        with self.assertRaisesRegex(ValueError, "not-latest"):
            restore.admit(self.name, self.pin, self.now)
        restore.outer.verify_backup.assert_not_called()

    def test_refuse_path_or_missing_pin(self):
        for name, pin in (("../outside", self.pin), (self.name, "")):
            with self.subTest(name=name), self.assertRaises(ValueError):
                restore.admit(name, pin, self.now)
        restore.outer.verify_backup.assert_not_called()

    def test_refuse_untrusted_custody(self):
        restore.check_custody.side_effect = ValueError("backup-file-custody")
        with self.assertRaisesRegex(ValueError, "custody"):
            restore.admit(self.name, self.pin, self.now)
        restore.outer.verify_backup.assert_not_called()

    def test_refuse_failed_archive_integrity(self):
        restore.outer.verify_backup.side_effect = ValueError("backup-checksum-mismatch")
        with self.assertRaisesRegex(ValueError, "checksum-mismatch"):
            restore.admit(self.name, self.pin, self.now)

    def test_receipt_never_created_by_admission(self):
        restore.admit(self.name, self.pin, self.now)
        self.assertFalse((self.base / restore.RECEIPT).exists())


if __name__ == "__main__":
    unittest.main()
