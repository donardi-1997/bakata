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
        write(self.root, backup_status.PUBLICATION, [
            {"prefix": "rehearsals/backup-20261209T130701Z/attempt-01/", "state": "started"},
            {"bytes": 100, "name": "database.sql.gz", "sha256": "b" * 64, "state": "stored", "version": "v1"},
            {"bytes": 911, "name": "remote-receipt.json", "sha256": "a" * 64,
             "state": "complete", "version": "V1"},
            {"pin_sha256": self.pin_hash, "state": "pin-persisted"},
        ])
        write(self.root, backup_status.RESTORE, [{"state": "started"}, {"state": "complete"}])

    def tearDown(self):
        self.temp.cleanup()

    def test_verified_point_is_aggregate_only(self):
        result = backup_status.status(self.root, NOW)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["backup_id"], "backup-20261209T130701Z")
        self.assertTrue(result["restore_verified"])
        self.assertEqual(result["objects"], 1)
        self.assertEqual(result["bytes"], 100)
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
        write(self.root, backup_status.RESTORE, [{"state": "started"}, {"state": "complete"}])
        self.assertEqual(backup_status.status(self.root, NOW + dt.timedelta(hours=48))["error_code"],
                         "stale-backup")

    def test_publication_is_atomic_and_rejects_symlink(self):
        output = self.root / "status.json"
        backup_status.publish(backup_status.status(self.root, NOW), output)
        self.assertEqual(json.loads(output.read_text())["schema"], backup_status.SCHEMA)
        self.assertFalse((self.root / "status.json.tmp").exists())
        link = self.root / "link.json"
        os.symlink(output, link)
        with self.assertRaises(ValueError):
            backup_status.publish({"schema": "x"}, link)


if __name__ == "__main__":
    unittest.main()
