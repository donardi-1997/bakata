import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import unittest
from datetime import datetime, timezone

from intelligence.catalog_review_publish import NAME, publish_page
from intelligence.dropify_bridge import BridgeArchive


class CatalogReviewPublicationTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.archive = BridgeArchive(self.db)
        self.now = datetime(2026, 11, 26, 20, tzinfo=timezone.utc)

    def ingest(self, captured_at, external_id):
        row = {
            "external_id": external_id,
            "sku": "025216",
            "title": "Fixture catalog item",
            "type": "simple",
            "base_price": "7000.25",
            "suggested_price": None,
            "simple_stock": 0,
            "categories": ["Fixture"],
            "warehouse": "Synthetic",
        }
        raw = json.dumps({
            "schema": "bakata-dropify-bridge-v1",
            "captured_at": captured_at,
            "store_id": "7",
            "page": 1,
            "page_size": 10,
            "offset": 0,
            "possible_next": False,
            "approval_ref": "fixture-approval",
            "query_sha256": hashlib.sha256(b"").hexdigest(),
            "rows": [row],
        }).encode()
        return self.archive.ingest(raw, "fixture-operator", self.now)["sha256"]

    def directory(self, parent):
        path = Path(parent) / "view"
        path.mkdir(mode=0o750)
        return path

    def test_atomic_publish_is_minimized_private_and_idempotent(self):
        sha = self.ingest("2026-11-26T19:00:00Z", "96")
        with tempfile.TemporaryDirectory() as parent:
            directory = self.directory(parent)
            result = publish_page(self.db, sha, directory)
            target = directory / NAME
            self.assertEqual(result, {"status": "published", "source_page_sha256": sha})
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)
            data = json.loads(target.read_bytes())
            self.assertEqual(data["source_page_sha256"], sha)
            self.assertEqual(data["snapshot"]["rows"][0]["external_id"], "96")
            self.assertNotIn("token", data)
            self.assertEqual(
                publish_page(self.db, sha, directory),
                {"status": "unchanged", "source_page_sha256": sha},
            )
        self.assertEqual(self.db.execute("PRAGMA query_only").fetchone()[0], 1)
        self.assertFalse(self.db.in_transaction)

    def test_older_capture_is_rejected_without_replacing_last_view(self):
        older = self.ingest("2026-11-26T18:00:00Z", "96")
        newer = self.ingest("2026-11-26T19:00:00Z", "97")
        with tempfile.TemporaryDirectory() as parent:
            directory = self.directory(parent)
            publish_page(self.db, newer, directory)
            target = directory / NAME
            before = target.read_bytes()
            with self.assertRaisesRegex(ValueError, "roll back"):
                publish_page(self.db, older, directory)
            self.assertEqual(target.read_bytes(), before)

    def test_symlink_and_hardlinked_previous_projection_fail_closed(self):
        sha = self.ingest("2026-11-26T19:00:00Z", "96")
        with tempfile.TemporaryDirectory() as parent:
            directory = self.directory(parent)
            target = directory / NAME
            outside = Path(parent) / "outside.json"
            outside.write_text("not a projection", encoding="ascii")
            target.symlink_to(outside)
            with self.assertRaises(OSError):
                publish_page(self.db, sha, directory)
            target.unlink()

            publish_page(self.db, sha, directory)
            hardlink = Path(parent) / "hardlink.json"
            os.link(target, hardlink)
            with self.assertRaisesRegex(ValueError, "Unsafe catalog projection"):
                publish_page(self.db, sha, directory)
            hardlink.unlink()

    def test_group_or_world_writable_publication_directory_rejected(self):
        sha = self.ingest("2026-11-26T19:00:00Z", "96")
        with tempfile.TemporaryDirectory() as parent:
            directory = self.directory(parent)
            directory.chmod(0o777)
            with self.assertRaisesRegex(ValueError, "Unsafe catalog publication directory"):
                publish_page(self.db, sha, directory)


if __name__ == "__main__":
    unittest.main()
