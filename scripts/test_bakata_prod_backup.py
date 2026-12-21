import datetime as dt
import gzip
import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    import bakata_prod_backup as backup_module
except ImportError:  # fcntl: POSIX only
    backup_module = None


@unittest.skipIf(backup_module is None, "POSIX only (fcntl)")
class ProductionBackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "backups"
        self.lock = self.base / "ops.lock"
        self.marker = self.base / "installation-in-progress"
        self.volume = self.base / "volume"
        self.volume.mkdir()
        (self.volume / "wp-config.php").write_text("<?php\n")
        self.lock.write_bytes(b"")
        os.chmod(self.lock, 0o600)
        self.now = dt.datetime(2026, 12, 21, 21, 0, tzinfo=dt.timezone.utc)
        self.calls = []
        self.running = True
        self.stop_error = None
        self.start_error = None

    def fake_run(self, *argv, timeout=60, stdout=None):
        self.calls.append(argv)
        if self.stop_error is not None and argv[1] == "stop":
            raise self.stop_error
        if self.start_error is not None and argv[1] == "start":
            raise self.start_error
        result = mock.Mock()
        result.stdout = (b"true" if argv[1] == "inspect" else b"")
        result.returncode = 0
        return result

    def fake_dump(self, target):
        with gzip.open(target, "wb") as stream:
            stream.write(b"-- dump\nCREATE TABLE `wp_posts` (id int);\n")

    def fake_archive(self, target, volume_data):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            archive.add(volume_data / "wp-config.php", arcname="./wp-config.php")
        Path(target).write_bytes(buffer.getvalue())

    def run_backup(self, dump=None):
        with mock.patch.object(backup_module, "run", self.fake_run), \
             mock.patch.object(backup_module, "dump_database", dump or self.fake_dump), \
             mock.patch.object(backup_module, "archive_wordpress", self.fake_archive), \
             mock.patch.object(backup_module.os, "geteuid", return_value=0, create=True):
            return backup_module.backup(now=self.now, root=self.root, lock=self.lock,
                                        marker=self.marker, volume_data=self.volume)

    def test_creates_a_recovery_point_the_executor_accepts(self):
        result = self.run_backup()
        folder = self.root / "backup-20261221T210000Z"
        self.assertEqual(result["status"], "backup-created")
        self.assertEqual(result["backup_name"], folder.name)
        rows = dict(line.split("  ")[::-1] for line in
                    (folder / "SHA256SUMS").read_text().splitlines())
        self.assertEqual(set(rows), {"database.sql.gz", "wordpress.tar.gz"})
        for name, digest in rows.items():
            self.assertEqual(hashlib.sha256((folder / name).read_bytes()).hexdigest(), digest)
        # The executor itself decides that this is a recovery point.
        import bakata_prod_release_executor as executor
        verified = executor.verify_backup(folder, now=self.now)
        self.assertEqual(verified["captured"], "2026-12-21T21:00:00+00:00")
        self.assertIn(("docker", "stop", "--time", "30", "bakata-cutover-wp"), self.calls)
        self.assertIn(("docker", "start", "bakata-cutover-wp"), self.calls)
        receipt = (folder / "receipt.json").read_text()
        self.assertIn('"wordpress_stopped_seconds":', receipt)

    def test_wordpress_is_restarted_when_the_dump_fails(self):
        def failing(target):
            raise backup_module.BackupError("database-dump-failed")
        with self.assertRaisesRegex(backup_module.BackupError, "database-dump-failed"):
            self.run_backup(dump=failing)
        self.assertIn(("docker", "start", "bakata-cutover-wp"), self.calls)
        self.assertFalse((self.root / "backup-20261221T210000Z").exists())

    def test_a_failed_restart_is_never_reported_as_created(self):
        self.start_error = backup_module.BackupError("step-failed: docker")
        with self.assertRaisesRegex(backup_module.BackupError, "wordpress-restart-failed"):
            self.run_backup()
        self.assertFalse((self.root / "backup-20261221T210000Z").exists())

    def test_a_timed_out_stop_still_attempts_the_restart(self):
        self.stop_error = subprocess.TimeoutExpired("docker", 45)
        self.run_backup()
        self.assertIn(("docker", "start", "bakata-cutover-wp"), self.calls)

    def test_a_stopped_container_is_left_stopped(self):
        self.running = False
        with mock.patch.object(backup_module, "container_running", return_value=False):
            self.run_backup()
        self.assertNotIn(("docker", "stop", "--time", "30", "bakata-cutover-wp"), self.calls)
        self.assertNotIn(("docker", "start", "bakata-cutover-wp"), self.calls)

    def test_an_unreconciled_installation_is_refused_before_docker(self):
        self.marker.write_text("{}")
        with self.assertRaisesRegex(backup_module.BackupError, "installation-unreconciled"):
            self.run_backup()
        self.assertEqual(self.calls, [])

    def test_a_held_lock_is_refused(self):
        import fcntl
        with self.lock.open("a+b") as held:
            fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(backup_module.BackupError, "operations-lock-busy"):
                self.run_backup()
        self.assertEqual(self.calls, [])

    def test_an_existing_backup_name_is_never_overwritten(self):
        self.root.mkdir(mode=0o700)
        (self.root / "backup-20261221T210000Z").mkdir()
        with self.assertRaisesRegex(backup_module.BackupError, "backup-already-exists"):
            self.run_backup()


if __name__ == "__main__":
    unittest.main()
