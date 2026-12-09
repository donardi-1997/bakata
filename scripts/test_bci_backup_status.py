import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

import backup_status

NOW = dt.datetime(2026, 12, 9, 18, tzinfo=dt.timezone.utc)


def write(root, name, rows):
    raw = "".join(json.dumps(row) + "\n" for row in rows).encode()
    path = Path(root) / name
    path.write_bytes(raw)
    path.chmod(0o600)
    return raw


class BackupStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.pin = {"bytes": 911, "sha256": "a" * 64, "version": "V1"}
        pin_raw = json.dumps(self.pin).encode()
        (self.root / backup_status.PIN).write_bytes(pin_raw)
        (self.root / backup_status.PIN).chmod(0o600)
        self.pin_hash = hashlib.sha256(pin_raw).hexdigest()
        self.rows = [{"prefix": "rehearsals/backup-20261209T130701Z/attempt-01/",
                      "state": "started"}]
        for name in (*backup_status.FILES, backup_status.FINAL):
            entry = self.pin if name == backup_status.FINAL else {
                "bytes": 100, "sha256": "b" * 64, "version": "v1"}
            self.rows.extend([{"state": "inflight", "name": name, "sha256": entry["sha256"]},
                              {"state": "stored", "name": name, **entry}])
        self.rows.extend([{"state": "complete", "name": backup_status.FINAL, **self.pin},
                          {"state": "pin-persisted", "pin_sha256": self.pin_hash}])
        write(self.root, backup_status.PUBLICATION, self.rows)
        self.restore = [
            {"state": "started", "backup_receipt_sha256": "b" * 64, "remote_receipt": self.pin},
            {"state": "complete", "status": "isolated-database-and-files-restored",
             "network": "none", "deployment_authorized": False, "external_binds_verified": False,
             "restored_table_count": 72, "restored_file_count": 10100}]
        write(self.root, backup_status.RESTORE, self.restore)

    def tearDown(self):
        self.temp.cleanup()

    def test_verified_point_is_aggregate_only(self):
        result = backup_status.status(self.root, NOW)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["backup_id"], "backup-20261209T130701Z")
        self.assertTrue(result["restore_verified"])
        self.assertEqual(result["objects"], 4)
        self.assertEqual(result["bytes"], 400)
        self.assertEqual(result["last_success_utc"], "2026-12-09T13:07:01+00:00")
        self.assertEqual(result["pin_sha256"], self.pin_hash)
        self.assertNotIn("version", result)
        self.assertNotIn("mmz", json.dumps(result))

    def test_missing_or_tampered_pin_blocks(self):
        (self.root / backup_status.PIN).unlink()
        self.assertEqual(backup_status.status(self.root, NOW)["error_code"], "invalid-evidence")
        (self.root / backup_status.PIN).write_bytes(b'{"bytes":911,"sha256":"' + b"a" * 64 + b'","version":"V1"}')
        (self.root / backup_status.PIN).chmod(0o600)
        self.assertEqual(backup_status.status(self.root, NOW)["error_code"], "incomplete-publication")

    def test_uncertain_restore_and_stale_point(self):
        write(self.root, backup_status.RESTORE, [{"state": "started"}])
        self.assertEqual(backup_status.status(self.root, NOW)["error_code"], "restore-uncertain")
        write(self.root, backup_status.RESTORE, self.restore)
        self.assertEqual(backup_status.status(self.root, NOW + dt.timedelta(hours=48))["error_code"],
                         "stale-backup")

    def test_partial_publication_rejected(self):
        write(self.root, backup_status.PUBLICATION, self.rows[:3] + self.rows[-2:])
        self.assertNotEqual(backup_status.status(self.root, NOW)["status"], "ok")

    def test_unbound_restore_rejected(self):
        write(self.root, backup_status.RESTORE, [{"state": "started"}, {"state": "complete"}])
        self.assertEqual(backup_status.status(self.root, NOW)["error_code"], "restore-uncertain")

    def test_wrong_restore_pin_rejected(self):
        self.restore[0]["remote_receipt"] = {**self.pin, "version": "other"}
        write(self.root, backup_status.RESTORE, self.restore)
        self.assertEqual(backup_status.status(self.root, NOW)["error_code"], "restore-uncertain")

    def test_duplicate_json_key_rejected(self):
        path = self.root / backup_status.PIN
        path.write_text('{"version":"other",' + json.dumps(self.pin)[1:], encoding="utf-8")
        self.assertEqual(backup_status.status(self.root, NOW)["error_code"], "invalid-evidence")

    def test_future_capture_rejected(self):
        self.assertNotEqual(backup_status.status(self.root, NOW - dt.timedelta(days=1))["status"], "ok")

    def test_completion_must_match_pin(self):
        self.rows[-2]["version"] = "other"
        write(self.root, backup_status.PUBLICATION, self.rows)
        self.assertEqual(backup_status.status(self.root, NOW)["error_code"], "invalid-evidence")

    def test_touch_does_not_refresh_capture(self):
        os.utime(self.root / backup_status.PIN, None)
        self.assertEqual(backup_status.status(self.root, NOW + dt.timedelta(days=2))["error_code"],
                         "stale-backup")

    def test_publication_is_atomic_and_rejects_symlink(self):
        output = self.root / "status.json"
        backup_status.publish(backup_status.status(self.root, NOW), output)
        self.assertEqual(json.loads(output.read_text())["schema"], backup_status.SCHEMA)
        self.assertFalse((self.root / "status.json.tmp").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX symlink custody")
    def test_output_symlink_rejected(self):
        output = self.root / "status.json"
        backup_status.publish(backup_status.status(self.root, NOW), output)
        link = self.root / "link.json"
        os.symlink(output, link)
        with self.assertRaises(ValueError):
            backup_status.publish({"schema": "x"}, link)


if __name__ == "__main__":
    unittest.main()
