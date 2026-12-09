"""Offline guard against Dev backup and commercial automation regressions."""
import ast
import json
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

    def test_remote_storage_binding_is_candidate_only_and_non_authorizing(self):
        root = SCRIPT.resolve().parents[1]
        binding = json.loads((root / "infra/ops-control/candidate-backup-storage.json").read_text(encoding="utf-8"))
        self.assertEqual(binding["schema"], "bakata-candidate-backup-storage-v1")
        self.assertEqual(binding["candidate"], "bakata-prod-2gb")
        self.assertEqual(binding["bucket"], "bakata-prod-candidate-backups-765761474007-us-east-1")
        self.assertEqual(binding["account"], "765761474007")
        self.assertEqual(binding["region"], "us-east-1")
        self.assertEqual(binding["versioning"], "Enabled")
        self.assertEqual(binding["encryption"], "AES256")
        self.assertEqual(binding["ownership"], "BucketOwnerEnforced")
        self.assertEqual(binding["public_access_block"],
                         dict(BlockPublicAcls=True, IgnorePublicAcls=True,
                              BlockPublicPolicy=True, RestrictPublicBuckets=True))
        self.assertTrue(binding["tls_required"])
        self.assertEqual(binding["abort_incomplete_multipart_days"], 7)
        self.assertIsNone(binding["completed_object_expiration_days"])
        self.assertEqual(binding["data_prefix"], "rehearsals/")
        self.assertEqual(binding["synthetic_storage_test"]["key"], "validation/storage-contract-v1.json")
        self.assertNotEqual(binding["synthetic_storage_test"]["version_id"], "null")
        self.assertTrue(binding["publisher_role_provisioned"])
        self.assertTrue(binding["restore_role_provisioned"])
        self.assertTrue(binding["enforce_conditional_write"])
        self.assertTrue(binding["enforce_explicit_aes256"])
        self.assertFalse(binding["multipart_supported"])
        self.assertEqual(binding["source_managed_node"], "mi-071156ed6317fad48")
        self.assertEqual(binding["publisher"]["action"], "s3:PutObject")
        self.assertEqual(binding["publisher"]["key"], "validation/publisher-contract-v1.json")
        self.assertEqual(binding["publisher"]["if_none_match"], "*")
        self.assertEqual(binding["publisher"]["encryption"], "AES256")
        self.assertEqual(binding["restore"]["action"], "s3:GetObjectVersion")
        self.assertEqual(binding["restore"]["key"], binding["synthetic_storage_test"]["key"])
        self.assertEqual(binding["restore"]["version_id"], binding["synthetic_storage_test"]["version_id"])
        self.assertRegex(binding["restore"]["expires_utc"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        for role in ("publisher", "restore"):
            self.assertFalse(binding[role]["application_scope_enabled"])
        for key in ("role_identity_test_verified", "candidate_sdk_conditional_put_supported",
                    "remote_application_backup_verified", "commercial_activation_authorized"):
            self.assertFalse(binding[key])


if __name__ == "__main__":
    unittest.main()
