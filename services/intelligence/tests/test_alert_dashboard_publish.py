import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from intelligence.alert_dashboard_publish import NAME, publish_page
from intelligence.alert_ledger import AlertLedger
from intelligence.dropify_bridge import BridgeArchive


class AlertDashboardPublicationTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 26, 20, tzinfo=timezone.utc)
        self.db = sqlite3.connect(":memory:")
        self.ldb = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.addCleanup(self.ldb.close)
        bridge = BridgeArchive(self.db)
        ledger = AlertLedger(self.ldb, "fixture-dashboard", 500)
        row = {"external_id": "96", "sku": "025216", "title": "Fixture", "type": "simple",
               "base_price": "7000.25", "suggested_price": "17000", "simple_stock": 412,
               "categories": ["Cocina"], "warehouse": "Fixture"}
        for hours, item in ((2, row), (1, dict(row, base_price="6300.22", simple_stock=0))):
            raw = json.dumps({"schema": "bakata-dropify-bridge-v1",
                "captured_at": (self.now - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "store_id": "7", "page": 1, "page_size": 10, "offset": 0, "possible_next": False,
                "rows": [item], "approval_ref": "fixture-" + str(hours),
                "query_sha256": hashlib.sha256(b"").hexdigest()}).encode()
            bridge.ingest(raw, "fixture", self.now)
        self.assertEqual(ledger.collect(self.db, store="7", now=self.now)["inserted"], 2)

    def directory(self, parent):
        path = Path(parent) / "view"
        path.mkdir(mode=0o750)
        return path

    def publish(self, directory, now=None, **scope):
        args = {"archive_ref": "fixture-dashboard", "threshold": 500, "store": "7"} | scope
        return publish_page(self.ldb, directory, now=now or self.now, **args)

    def test_atomic_publish_is_private_bounded_and_idempotent(self):
        with tempfile.TemporaryDirectory() as parent:
            directory = self.directory(parent)
            self.assertEqual(self.publish(directory), {"status": "published", "rows": 2, "complete": True})
            target = directory / NAME
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)
            data = json.loads(target.read_bytes())
            self.assertEqual(data["schema"], "bakata-alert-dashboard-v1")
            self.assertEqual(data["counts"], {"open": 2, "acknowledged": 0, "resolved": 0})
            self.assertIsNone(data["next_after"])
            self.assertFalse(data["delivery_enabled"])
            self.assertFalse(data["woo_mutation"])
            self.assertEqual(self.publish(directory)["status"], "unchanged")
            self.assertEqual(sorted(p.name for p in directory.iterdir()), [".publish.lock", NAME])
        self.assertEqual(self.ldb.execute("PRAGMA query_only").fetchone()[0], 1)

    def test_later_refresh_and_rollback_rejected(self):
        with tempfile.TemporaryDirectory() as parent:
            directory = self.directory(parent)
            self.assertEqual(self.publish(directory, self.now + timedelta(minutes=5))["status"], "published")
            before = (directory / NAME).read_bytes()
            with self.assertRaisesRegex(ValueError, "roll back export"):
                self.publish(directory, self.now)
            self.assertEqual((directory / NAME).read_bytes(), before)

    def test_scope_change_and_unknown_ledger_preserve_last_view(self):
        with tempfile.TemporaryDirectory() as parent:
            directory = self.directory(parent)
            self.publish(directory)
            before = (directory / NAME).read_bytes()
            with self.assertRaises(ValueError):
                self.publish(directory, archive_ref="other-archive")
            with self.assertRaises(ValueError):
                self.publish(directory, threshold=600)
            self.assertEqual((directory / NAME).read_bytes(), before)
            self.assertEqual(sorted(p.name for p in directory.iterdir()), [".publish.lock", NAME])
            previous = json.loads(before)
            previous["store_id"] = "8"
            (directory / NAME).write_text(json.dumps(previous), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "ledger scope"):
                self.publish(directory)

    def test_symlink_hardlink_and_unsafe_directory_fail_closed(self):
        with tempfile.TemporaryDirectory() as parent:
            directory = self.directory(parent)
            target = directory / NAME
            outside = Path(parent) / "outside.json"
            outside.write_text("not a projection", encoding="ascii")
            target.symlink_to(outside)
            with self.assertRaises(OSError):
                self.publish(directory)
            target.unlink()
            self.publish(directory)
            hardlink = Path(parent) / "hardlink.json"
            os.link(target, hardlink)
            with self.assertRaisesRegex(ValueError, "Unsafe alert projection"):
                self.publish(directory)
            hardlink.unlink()
            directory.chmod(0o770)
            with self.assertRaisesRegex(ValueError, "Unsafe alert publication directory"):
                self.publish(directory)
        with self.assertRaisesRegex(ValueError, "Absolute"):
            self.publish(Path("relative"))


if __name__ == "__main__":
    unittest.main()
