"""Offline guard against Dev backup and commercial automation regressions."""
import ast
import json
from pathlib import Path
import unittest
import tempfile
import bakata_candidate_backup as backup
import subprocess
from unittest.mock import patch
import bakata_candidate_backup_restore_drill as restore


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

    def test_backup_identity_uses_current_verified_mounts(self):
        with tempfile.TemporaryDirectory() as tmp:
            commit, digest = "a" * 40, "b" * 64
            release = Path(tmp) / (commit + "-" + digest)
            release.mkdir()
            relatives = (*backup.upstream.CODE_MOUNTS, *backup.upstream.OPTIONAL_MOUNTS)
            mounts = []
            for relative in relatives:
                (release / relative).mkdir(parents=True)
                mounts.append({"Type": "bind", "Source": str(release / relative),
                               "Destination": "/var/www/html/" + relative, "RW": False})
            verified = {"source_commit": commit, "manifest_sha256": digest}
            self.assertEqual(backup.mounted_identity(mounts, release, verified), (commit, digest))
            with self.assertRaisesRegex(ValueError, "backup-runtime-identity-mismatch"):
                backup.mounted_identity(mounts, release, dict(verified, source_commit="c" * 40))
            for invalid in (mounts[:-1], [dict(mounts[0], RW=True), *mounts[1:]],
                            [dict(mounts[0], Source="/other"), *mounts[1:]]):
                with self.assertRaisesRegex(ValueError, "backup-runtime-mount-mismatch"):
                    backup.mounted_identity(invalid, release, verified)
            with self.assertRaisesRegex(ValueError, "backup-duplicate-mount"):
                backup.mounted_identity(mounts + [mounts[0]], release, verified)

    def test_backup_producer_has_no_historical_identity_and_emits_executor_checksums(self):
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("candidate.COMMIT", source)
        self.assertNotIn("candidate.RUNTIME", source)
        self.assertIn('stage / "SHA256SUMS"', source)
        self.assertIn("verify_runtime_release(release)", source)
        self.assertIn("inspect() != (volume, identity)", source)

    def test_restore_uses_disposable_networkless_database_and_rejects_links(self):
        source = RESTORE.read_text(encoding="utf-8")
        ast.parse(source)
        self.assertIn('"--network", "none"', source)
        self.assertIn('"--event-scheduler=DISABLED"', source)
        self.assertIn("candidate.MYSQL_IMAGE", source)
        self.assertIn("member.isfile() or member.isdir()", source)
        self.assertIn("sha(path)", source)
        self.assertIn("disposable-restore-cleanup-failed", source)
        self.assertIn('"deployment_authorized": False', source)
        self.assertIn("contract.receipt_path", source)
        self.assertIn("contract.require_new_receipt", source)
        self.assertIn("contract.lock_metadata", source)
        self.assertIn("contract.backup_root_metadata", source)

    def test_restore_waits_for_final_authenticated_database(self):
        with patch.object(restore.subprocess, "run") as run:
            for code, output, expected in ((1, b"", False), (0, b"", False),
                                           (0, b"ON\n", False), (0, b"OFF\n", False),
                                           (0, b"DISABLED\n", True)):
                run.return_value = subprocess.CompletedProcess([], code, output)
                self.assertEqual(restore.restore_database_ready("disposable-fixture"), expected)
                argv = run.call_args.args[0]
                self.assertEqual(argv[:5], ["docker", "exec", "disposable-fixture", "sh", "-ec"])
                self.assertIn('test "$(cat /proc/1/comm)" = mariadbd', argv[5])
                self.assertIn("healthcheck.sh --connect --innodb_initialized", argv[5])
                self.assertIn('SELECT @@event_scheduler', argv[5])
                self.assertEqual(run.call_args.kwargs["stderr"], subprocess.DEVNULL)
            run.side_effect = subprocess.TimeoutExpired([], 8)
            self.assertFalse(restore.restore_database_ready("disposable-fixture"))

    def test_lock_created_at_boot_with_root_only_mode(self):
        root = SCRIPT.resolve().parents[1]
        cfg = (root / "infra/systemd/bakata-prod-ops.tmpfiles.conf").read_text()
        self.assertIn("f /run/lock/bakata-candidate-ops.lock 0600 root root - -", cfg)
        self.assertNotIn("F /run/lock/", cfg)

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
        backup = binding["application_backup"]
        self.assertEqual(backup["prefix"], "rehearsals/backup-20261209T130701Z/attempt-01/")
        self.assertTrue(backup["restore_verified"])
        self.assertEqual(backup["restore_network"], "none")
        self.assertTrue(backup["temporary_permissions_revoked"])
        self.assertFalse(backup["recurring_automation_enabled"])
        self.assertFalse(backup["external_binds_verified"])
        self.assertFalse(backup["commercial_activation_authorized"])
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
                    "commercial_activation_authorized"):
            self.assertFalse(binding[key])
        self.assertTrue(binding["remote_application_backup_verified"])


if __name__ == "__main__":
    unittest.main()
