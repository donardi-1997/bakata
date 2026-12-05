import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from bpr_qa_backup_gate import blockers, main, sha


class BackupGateTests(unittest.TestCase):
    def setUp(self):
        self.state = dict(wp_running=False, db_healthy=True, timer="inactive",
                          service="inactive", other_volume_writers=0, network_db_only=True,
                          db_connections=0, event_scheduler="OFF", non_innodb=0)

    def test_quiesced(self):
        self.assertEqual(blockers(self.state), [])

    def test_each_writer_and_integrity_gate(self):
        changes = dict(wp_running=True, db_healthy=False, timer="active",
                       service="activating", other_volume_writers=1,
                       network_db_only=False, db_connections=1, event_scheduler="ON",
                       non_innodb=1)
        for key, value in changes.items():
            with self.subTest(key=key):
                self.assertEqual(len(blockers({**self.state, key: value})), 1)

    def test_missing_and_wrong_types_fail(self):
        self.assertEqual(len(blockers({})), 9)
        self.assertIn("database-client-not-drained", blockers({**self.state, "db_connections": False}))
        self.assertIn("wordpress-writer-not-stopped", blockers({**self.state, "wp_running": 0}))

    def test_capture_without_explicit_approval_never_touches_host(self):
        with patch("bpr_qa_backup_gate.guard_host") as host:
            self.assertEqual(main(["--capture"]), 2)
            host.assert_not_called()

    def test_unsupported_platform_fails_closed_before_host_access(self):
        with patch("bpr_qa_backup_gate.fcntl", None), \
                patch("bpr_qa_backup_gate.guard_host") as host:
            self.assertEqual(main([]), 2)
            host.assert_not_called()

    def test_sha_works_without_python_311_file_digest(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "sample"
            path.write_bytes(b"bakata")
            self.assertEqual(
                sha(path),
                "5a11204af2a92eb98e0752ad446a55eedaf8f1b68cc1760f5445dbee144b9eca",
            )


if __name__ == "__main__":
    unittest.main()
