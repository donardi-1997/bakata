"""Synthetic local evidence checks; no AWS or Docker access."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from candidate_backup_evidence import verify


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name) / "backup-20261209T130701Z"
        self.base.mkdir()
        files = {}
        for name in ("database.sql.gz", "wordpress.tar.gz"):
            data = ("fixture-" + name).encode()
            (self.base / name).write_bytes(data)
            files[name] = hashlib.sha256(data).hexdigest()
        self.receipt = {"schema": "bakata-candidate-backup-v1", "candidate": "bakata-prod-2gb",
                        "isolated": True, "production_activated": False,
                        "source_commit": "a" * 40, "runtime_digest": "b" * 64, "files": files}
        self.write_backup()
        self.restore = {"schema": "bakata-candidate-backup-restore-v1",
                        "status": "verified-disposable-restore", "candidate": "bakata-prod-2gb",
                        "backup_receipt_sha256": self.receipt_hash(), "restored_file_count": 100,
                        "restored_table_count": 72, "network": "none",
                        "production_activated": False, "deployment_authorized": False}
        self.write_restore()

    def write_backup(self):
        (self.base / "receipt.json").write_text(json.dumps(self.receipt), encoding="utf-8")

    def receipt_hash(self):
        return hashlib.sha256((self.base / "receipt.json").read_bytes()).hexdigest()

    def write_restore(self):
        (self.base / "restore-drill-receipt.json").write_text(json.dumps(self.restore), encoding="utf-8")

    def test_valid_is_only_local(self):
        result = verify(self.base)
        self.assertEqual(result["status"], "local-evidence-consistent")
        self.assertFalse(result["remote_restore_verified"])
        self.assertFalse(result["publication_authorized"])

    def test_tampering_fails(self):
        (self.base / "database.sql.gz").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            verify(self.base)

    def test_missing_restore_fails(self):
        (self.base / "restore-drill-receipt.json").unlink()
        with self.assertRaises(ValueError):
            verify(self.base)

    def test_stale_restore_and_boolean_counts_fail(self):
        self.receipt["runtime_digest"] = "c" * 64
        self.write_backup()
        with self.assertRaises(ValueError):
            verify(self.base)
        self.restore["backup_receipt_sha256"] = self.receipt_hash()
        self.restore["restored_file_count"] = True
        self.write_restore()
        with self.assertRaises(ValueError):
            verify(self.base)

    def destination_receipt(self):
        return self.base / "restore-drill-receipt.destination.json"

    def test_explicit_restore_receipt_accepts_origin_on_destination(self):
        self.restore = {"schema": "bakata-candidate-backup-restore-v2",
                        "status": "verified-disposable-restore",
                        "source_candidate": "bakata-prod-2gb",
                        "restore_candidate": "bakata-prod-4gb",
                        "restore_hostname": "ip-172-26-7-217",
                        "backup_receipt_sha256": self.receipt_hash(),
                        "restored_file_count": 100, "restored_table_count": 72,
                        "network": "none", "production_activated": False,
                        "deployment_authorized": False}
        self.destination_receipt().write_text(json.dumps(self.restore), encoding="utf-8")
        result = verify(self.base, self.destination_receipt().name)
        self.assertEqual(result["status"], "local-evidence-consistent")
        self.assertEqual(result["restore_receipt"], "restore-drill-receipt.destination.json")
        self.assertEqual((result["source_candidate"], result["restore_candidate"]),
                         ("bakata-prod-2gb", "bakata-prod-4gb"))
        for broken in (dict(self.restore, restore_hostname="ip-172-26-0-229"),
                       dict(self.restore, restore_candidate="bakata-prod-2gb"),
                       dict(self.restore, source_candidate="bakata-prod-4gb"),
                       dict(self.restore, source_candidate="bakata-prod-4gb",
                            restore_candidate="bakata-prod-2gb",
                            restore_hostname="ip-172-26-0-229")):
            self.destination_receipt().write_text(json.dumps(broken), encoding="utf-8")
            with self.assertRaises(ValueError):
                verify(self.base, self.destination_receipt().name)

    def test_old_pass_is_never_accepted_as_new_destination_pass(self):
        # A destination v2 receipt under the historical origin name is rejected.
        self.restore = {"schema": "bakata-candidate-backup-restore-v2",
                        "status": "verified-disposable-restore",
                        "source_candidate": "bakata-prod-2gb",
                        "restore_candidate": "bakata-prod-4gb",
                        "restore_hostname": "ip-172-26-7-217",
                        "backup_receipt_sha256": self.receipt_hash(),
                        "restored_file_count": 100, "restored_table_count": 72,
                        "network": "none", "production_activated": False,
                        "deployment_authorized": False}
        self.write_restore()
        with self.assertRaises(ValueError):
            verify(self.base)
        with self.assertRaises(ValueError):
            verify(self.base, self.destination_receipt().name)

    def test_legacy_restore_receipt_is_origin_only(self):
        self.restore["candidate"] = "bakata-prod-4gb"
        self.write_restore()
        with self.assertRaises(ValueError):
            verify(self.base)

    def test_extra_and_duplicate_keys_fail(self):
        self.restore["deployment_authorized"] = True
        self.write_restore()
        with self.assertRaises(ValueError):
            verify(self.base)
        (self.base / "receipt.json").write_text('{"schema":1,"schema":2}', encoding="utf-8")
        with self.assertRaises(ValueError):
            verify(self.base)


if __name__ == "__main__":
    unittest.main()
