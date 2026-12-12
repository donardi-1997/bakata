import datetime as dt
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/ops-control"))
sys.path.insert(0, str(ROOT / "scripts"))
import backup_receipts as receipts  # noqa: E402
import bakata_candidate_identity as identity  # noqa: E402

NOW = dt.datetime(2026, 12, 9, 20, 0, tzinfo=dt.timezone.utc)


def remote():
    return {"backup": "backup-20261209T130701Z", "candidate": "bakata-prod-2gb",
            "objects": {name: {"bytes": 100, "sha256": "a" * 64, "version": "v1"}
                        for name in receipts.REQUIRED_OBJECTS},
            "restore_verified": True, "runtime_digest": "b" * 64,
            "schema": "bakata-remote-backup-v1", "source_commit": "c" * 40}


def drill():
    return {"backup_receipt_sha256": "d" * 64, "candidate": "bakata-prod-2gb",
            "deployment_authorized": False, "network": "none", "production_activated": False,
            "restored_file_count": 10100, "restored_table_count": 72,
            "schema": "bakata-candidate-backup-restore-v1", "status": "verified-disposable-restore"}


def drill_v2():
    return {"backup_receipt_sha256": "d" * 64, "deployment_authorized": False,
            "network": "none", "production_activated": False,
            "restore_candidate": "bakata-prod-4gb", "restore_hostname": "ip-172-26-7-217",
            "restored_file_count": 10100, "restored_table_count": 72,
            "schema": "bakata-candidate-backup-restore-v2",
            "source_candidate": "bakata-prod-2gb", "status": "verified-disposable-restore"}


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

    def test_explicit_restore_receipt_binds_both_pinned_identities(self):
        d = receipts.restore_receipt(drill_v2())
        self.assertEqual((d["state"], d["tables"], d["files"]), ("verified-disposable", 72, 10100))
        for broken in (dict(drill_v2(), restore_hostname="ip-172-26-0-229"),
                       dict(drill_v2(), restore_candidate="bakata-prod-2gb"),
                       dict(drill_v2(), source_candidate="bakata-prod-4gb",
                            restore_candidate="bakata-prod-2gb",
                            restore_hostname="ip-172-26-0-229"),
                       dict(drill_v2(), source_candidate="other"),
                       dict(drill_v2(), restore_hostname="ip-172-26-9-9")):
            self.assertEqual(receipts.restore_receipt(broken)["state"], "unknown")

    def test_legacy_restore_receipt_is_origin_only(self):
        self.assertEqual(receipts.restore_receipt(drill())["state"], "verified-disposable")
        self.assertEqual(
            receipts.restore_receipt(dict(drill(), candidate="bakata-prod-4gb"))["state"], "unknown")

    def test_pinned_hosts_match_shared_identity(self):
        self.assertEqual(receipts.CANDIDATES, frozenset(identity.BY_CANDIDATE))
        for name, row in identity.BY_CANDIDATE.items():
            self.assertEqual(receipts.HOSTS[name], row.hostname)

    def test_no_payload_is_accepted_or_returned(self):
        value = dict(remote(), objects=dict(remote()["objects"], **{"database.sql.gz": {
            "bytes": 10, "sha256": "a" * 64, "version": "v", "body": "CREATE TABLE secret"}}))
        result = receipts.remote_receipt(value, NOW)
        self.assertNotIn("body", str(result))
        self.assertNotIn("objects", str(result))


if __name__ == "__main__":
    unittest.main()
