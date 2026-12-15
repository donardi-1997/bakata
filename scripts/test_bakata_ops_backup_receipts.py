import datetime as dt
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/ops-control"))
import backup_receipts as receipts  # noqa: E402

NOW = dt.datetime(2026, 12, 9, 20, 0, tzinfo=dt.timezone.utc)


def remote():
    return {"backup": "backup-20261209T130701Z", "candidate": "bakata-prod-4gb",
            "objects": {name: {"bytes": 100, "sha256": "a" * 64, "version": "v1"}
                        for name in receipts.REQUIRED_OBJECTS},
            "restore_verified": True, "runtime_digest": "b" * 64,
            "schema": "bakata-remote-backup-v1", "source_commit": "c" * 40}


def drill():
    return {"backup_receipt_sha256": "d" * 64, "candidate": "bakata-prod-4gb",
            "deployment_authorized": False, "network": "none", "production_activated": False,
            "restored_file_count": 10100, "restored_table_count": 72,
            "schema": "bakata-candidate-backup-restore-v1", "status": "verified-disposable-restore"}


class BackupReceiptTests(unittest.TestCase):
    def test_valid_receipts_keep_four_independent_facts(self):
        r = receipts.remote_receipt(remote(), NOW)
        self.assertEqual((r["available"], r["integrity"], r["freshness"]), ("listed", "verified", "fresh"))
        self.assertEqual(r["source_commit"], "c" * 40)
        self.assertFalse(r["restore_verified"])  # producer flag never promoted
        d = receipts.restore_receipt(drill())
        self.assertEqual((d["state"], d["tables"], d["files"]), ("verified-disposable", 72, 10100))
        view = receipts.combine(r, d)
        self.assertEqual((view["integrity"], view["restore"]), ("verified", "verified-disposable"))

    def test_integrity_requires_complete_receipts(self):
        for broken in (dict(remote(), schema="other"), dict(remote(), candidate="other"),
                       dict(remote(), objects={}),
                       dict(remote(), objects=dict(remote()["objects"], **{"database.sql.gz": {"bytes": 0, "sha256": "a" * 64, "version": "v"}})),
                       dict(remote(), objects=dict(remote()["objects"], **{"wordpress.tar.gz": {"bytes": 1, "sha256": "short", "version": "v"}}))):
            self.assertEqual(receipts.remote_receipt(broken, NOW)["integrity"], "unknown")

    def test_freshness_is_separate_from_integrity(self):
        self.assertEqual(receipts.remote_receipt(remote(), NOW + dt.timedelta(hours=30))["freshness"], "stale")
        self.assertEqual(receipts.remote_receipt(remote(), NOW)["integrity"], "verified")
        self.assertEqual(receipts.remote_receipt(dict(remote(), backup="unnamed"), NOW)["freshness"], "unknown")
        self.assertEqual(receipts.remote_receipt(remote(), "not-a-time")["freshness"], "unknown")

    def test_restore_drill_is_strict_and_disposable_only(self):
        for broken in (dict(drill(), schema="other"), dict(drill(), candidate="other"),
                       dict(drill(), network="bridge"), dict(drill(), production_activated=True),
                       dict(drill(), deployment_authorized=True), dict(drill(), restored_table_count=0),
                       dict(drill(), status="restored-in-production")):
            self.assertEqual(receipts.restore_receipt(broken)["state"], "unknown")

    def test_prod4gb_shape_without_drill_is_listed_and_fresh_but_integrity_unknown(self):
        # Fixture mirrors the augmented receipt built by the prod4gb producer
        # (on-host, legacy fields kept) and push-backup-offhost.ps1 (upload-time
        # builder): contract schema/candidate/backup/objects, no drill entry.
        value = {
            "backup": "backup-20261209T130701Z", "candidate": "bakata-prod-4gb",
            "containers": "bakata-cutover-wp=abc bakata-cutover-db=def",
            "created": "20261209T130701Z", "db_client": "mariadb 11.4",
            "db_tables_in_dump": 72, "host": "ip-172-26-7-217",
            "objects": {
                "database.sql.gz": {"bytes": 976393, "sha256": "a" * 64, "version": "db-v1"},
                "receipt.json": {"bytes": 436, "sha256": "b" * 64, "version": "rc-v1"},
                "wordpress.tar.gz": {"bytes": 54648102, "sha256": "c" * 64, "version": "wp-v1"},
            },
            "offhost": "uploaded", "producer_schema": "bakata-prod4gb-backup-v1",
            "schema": "bakata-remote-backup-v1", "source_commit": "d" * 40,
            "wp": "wp_version = 7.1.5", "wp_files_in_tar": 11852,
        }
        r = receipts.remote_receipt(value, NOW)
        self.assertEqual(r["available"], "listed")
        self.assertEqual(r["freshness"], "fresh")  # from the backup field, not created
        self.assertEqual(r["captured"], "2026-12-09T13:07:01+00:00")
        self.assertEqual(r["source_commit"], "d" * 40)
        # No restore-drill-receipt.json entry: integrity honestly unknown.
        self.assertEqual(r["integrity"], "unknown")
        self.assertFalse(r["restore_verified"])
        # Adding a well-formed drill entry (real drill run) verifies integrity.
        with_drill = dict(value, objects=dict(value["objects"], **{
            "restore-drill-receipt.json": {"bytes": 355, "sha256": "e" * 64, "version": "dr-v1"}}))
        self.assertEqual(receipts.remote_receipt(with_drill, NOW)["integrity"], "verified")

    def test_prod4gb_producer_and_offhost_builder_carry_the_contract(self):
        producer = (ROOT / "infra/prod4gb/bakata-prod-backup").read_text(encoding="utf-8")
        offhost = (ROOT / "infra/prod4gb/push-backup-offhost.ps1").read_text(encoding="utf-8")
        for text in (producer, offhost):
            self.assertIn('"bakata-remote-backup-v1"', text)
            self.assertIn('"bakata-prod-4gb"', text)
            self.assertIn("restore-drill-receipt.json", text)
            self.assertNotIn("restore-drill.json", text.replace("restore-drill-receipt.json", ""))
            self.assertIn('"source_commit"', text)
        self.assertIn('"backup":"backup-%s"', producer)
        self.assertIn('"producer_schema":"bakata-prod4gb-backup-v1"', producer)
        self.assertIn(r'\"version\":\"null\"', producer)  # pre-upload marker on-host
        self.assertIn("--checksum-algorithm SHA256", offhost)
        self.assertIn("--expected-bucket-owner", offhost)

    def test_no_payload_is_accepted_or_returned(self):
        value = dict(remote(), objects=dict(remote()["objects"], **{"database.sql.gz": {
            "bytes": 10, "sha256": "a" * 64, "version": "v", "body": "CREATE TABLE secret"}}))
        result = receipts.remote_receipt(value, NOW)
        self.assertNotIn("body", str(result))
        self.assertNotIn("objects", str(result))


if __name__ == "__main__":
    unittest.main()
