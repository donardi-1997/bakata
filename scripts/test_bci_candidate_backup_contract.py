"""Offline guard against Dev backup and commercial automation regressions."""
import ast
from pathlib import Path
import unittest


SCRIPT = Path(__file__).with_name("bakata_candidate_backup.py")
RESTORE = Path(__file__).with_name("bakata_candidate_backup_restore_drill.py")


class CandidateBackupContractTests(unittest.TestCase):
    def test_isolated_named_volumes_no_dev_bucket_and_restore_unverified(self):
        tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
        functions = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
        self.assertTrue({"inspect", "dump_database", "backup"} <= functions)
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("candidate.WP_VOLUME", source)
        self.assertIn("candidate.NETWORK", source)
        self.assertIn("fcntl.flock", source)
        self.assertIn("os.O_NOFOLLOW", source)
        self.assertIn('"restore_verified": False', source)
        self.assertNotIn("bakata-backup-dev", source)
        self.assertNotIn("upload-backup", source)
        self.assertNotIn("boto3", source)

    def test_restore_uses_disposable_networkless_database_and_rejects_links(self):
        source = RESTORE.read_text(encoding="utf-8")
        ast.parse(source)
        self.assertIn('"--network", "none"', source)
        self.assertIn("candidate.MYSQL_IMAGE", source)
        self.assertIn("member.isfile() or member.isdir()", source)
        self.assertIn("sha(path)", source)
        self.assertIn("disposable-restore-cleanup-failed", source)
        self.assertIn('"deployment_authorized": False', source)


if __name__ == "__main__":
    unittest.main()
