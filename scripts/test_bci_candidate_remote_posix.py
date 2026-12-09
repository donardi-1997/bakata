"""POSIX root-only synthetic wrapper tests; never contact AWS or Docker."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import candidate_remote_s3 as remote
from test_bci_candidate_remote_s3 import fixture, S3, STS


@unittest.skipUnless(os.name == "posix" and os.geteuid() == 0, "root POSIX fixture required")
class WrapperTests(unittest.TestCase):
    def setUp(self):
        import bakata_candidate_backup as backup
        self.tmp = tempfile.TemporaryDirectory(prefix="bakata-remote-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.root.chmod(0o700)
        base = self.root / "backup-20261209T130701Z"
        base.mkdir(mode=0o700)
        self.files = fixture()
        for name, data in self.files.items():
            target = base / name
            target.write_bytes(data)
            target.chmod(0o600)
        self.lock = self.root / "ops.lock"
        self.lock.write_bytes(b"")
        self.lock.chmod(0o600)
        for obj, attr, val in (
            (backup, "ROOT", self.root), (backup, "LOCK", self.lock),
            (remote, "BACKUP_RECEIPT_SHA", remote.sha(self.files["receipt.json"])),
            (remote, "LOCAL_RESTORE_SHA", remote.sha(self.files["restore-drill-receipt.json"])),
            (remote, "require_candidate_host", lambda: None),
        ):
            p = patch.object(obj, attr, val)
            p.start()
            self.addCleanup(p.stop)
        self.client = S3()
        self.publisher = STS("BakataCandidateBackupPublisher")
        self.reader = STS("BakataCandidateBackupRestore")

    def test_wrappers_pin_lock_restore_and_no_replay(self):
        import bakata_candidate_backup_restore_drill as drill
        from unittest.mock import Mock
        result = remote.publish_from_local(self.client, self.publisher)
        pin_hash = result["pin_sha256"]
        self.assertEqual(remote.read_pin(self.root, pin_hash), result["receipt"])
        self.assertEqual((self.root / remote.PIN_NAME).stat().st_mode & 0o777, 0o600)
        with self.assertRaises((FileExistsError, ValueError)):
            remote.publish_from_local(self.client, self.publisher)
        with self.assertRaises(ValueError):
            remote.read_pin(self.root, "0" * 64)
        restore_files = Mock(return_value=100)
        restore_db = Mock(return_value=72)
        with patch.object(drill, "restore_files", restore_files), patch.object(drill, "restore_database", restore_db):
            restored = remote.restore_from_s3(self.client, self.reader, self.root, pin_hash)
            self.assertEqual(restored["restored_table_count"], 72)
            self.assertFalse(restored["external_binds_verified"])
            self.assertFalse(restored["deployment_authorized"])
            restore_files.assert_called_once()
            restore_db.assert_called_once()
            with self.assertRaises(FileExistsError):
                remote.restore_from_s3(self.client, self.reader, self.root, pin_hash)
        self.assertEqual(list(self.root.glob(".remote-restore-*")), [])

    def test_busy_lock_and_symlink_are_denied_before_publication(self):
        import fcntl
        with self.lock.open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                remote.publish_from_local(self.client, self.publisher)
        self.assertEqual(self.client.calls, [])
        target = self.root / "backup-20261209T130701Z" / "wordpress.tar.gz"
        target.unlink()
        target.symlink_to(self.root / "outside")
        with self.assertRaises(OSError):
            remote.publish_from_local(self.client, self.publisher)
        self.assertEqual(self.client.calls, [])

    def test_interrupted_publication_keeps_journal_and_never_retries(self):
        self.client.fail_name = remote.FILES[1]
        with self.assertRaises(remote.UncertainPublication):
            remote.publish_from_local(self.client, self.publisher)
        journal = self.root / "remote-publication-attempt-01.jsonl"
        self.assertTrue(journal.is_file())
        self.assertIn('"state":"inflight"', journal.read_text())
        self.assertFalse((self.root / remote.PIN_NAME).exists())
        with self.assertRaises(FileExistsError):
            remote.publish_from_local(self.client, self.publisher)
        self.assertEqual(len(self.client.calls), 2)

    def test_pin_requires_independent_hash_and_rejects_tampering(self):
        result = remote.publish_from_local(self.client, self.publisher)
        path = self.root / remote.PIN_NAME
        path.write_bytes(b'{"version":"fixture","sha256":"' + b"a" * 64 + b'","bytes":1}')
        with self.assertRaisesRegex(ValueError, "pin hash mismatch"):
            remote.read_pin(self.root, result["pin_sha256"])
        path.unlink()
        path.symlink_to(self.lock)
        with self.assertRaises(OSError):
            remote.read_pin(self.root, result["pin_sha256"])


if __name__ == "__main__":
    unittest.main()
