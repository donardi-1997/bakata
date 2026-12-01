import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from datetime import timedelta

from intelligence.profitability_publish import NAME, publish_dossier
import test_linked_review  # Module import avoids re-collecting the base suite here.


class ProfitabilityPublicationTests(test_linked_review.LinkedReviewTests):
    # Reuse the linked-review fixture without re-running its assertions here.
    test_exact_economics_and_read_only = None
    test_stale_and_unknown = None
    test_superseded_even_if_price_unchanged = None
    test_changed_cost_and_evaluation_digest = None
    test_corrupted_evaluation = None

    def directory(self, parent):
        path = Path(parent) / "view"
        path.mkdir(mode=0o750)
        return path

    def publish(self, directory, now=None, link="link-1"):
        return publish_dossier(self.db, self.commercial_db, link, directory, now=now or self.now)

    def test_atomic_publish_is_private_minimized_and_idempotent(self):
        with tempfile.TemporaryDirectory() as parent:
            directory = self.directory(parent)
            self.assertEqual(self.publish(directory), {"status": "published", "link_id": "link-1"})
            target = directory / NAME
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)
            data = json.loads(target.read_bytes())
            self.assertEqual(data["schema"], "bakata-linked-profitability-v1")
            self.assertEqual(data["evaluation"]["contribution_minor"], 1472000)
            self.assertFalse(data["approval_granted"])
            self.assertFalse(data["woo_mutation"])
            self.assertNotIn("url", json.dumps(data))
            self.assertEqual(self.publish(directory), {"status": "unchanged", "link_id": "link-1"})
            self.assertEqual(sorted(p.name for p in directory.iterdir()), [".publish.lock", NAME])
        for db in (self.db, self.commercial_db):
            self.assertEqual(db.execute("PRAGMA query_only").fetchone()[0], 1)
            self.assertFalse(db.in_transaction)

    def test_later_run_refreshes_and_earlier_instant_is_rejected(self):
        with tempfile.TemporaryDirectory() as parent:
            directory = self.directory(parent)
            later = self.now + timedelta(minutes=10)
            self.assertEqual(self.publish(directory, later)["status"], "published")
            before = (directory / NAME).read_bytes()
            with self.assertRaisesRegex(ValueError, "roll back evaluation"):
                self.publish(directory, self.now)
            self.assertEqual((directory / NAME).read_bytes(), before)

    def test_invalid_evidence_preserves_last_good_projection(self):
        with tempfile.TemporaryDirectory() as parent:
            directory = self.directory(parent)
            self.publish(directory)
            before = (directory / NAME).read_bytes()
            with self.assertRaisesRegex(ValueError, "Stale"):
                self.publish(directory, self.now + timedelta(days=1))
            with self.assertRaisesRegex(ValueError, "Unknown score link"):
                self.publish(directory, link="missing")
            self.assertEqual((directory / NAME).read_bytes(), before)
            self.assertEqual(sorted(p.name for p in directory.iterdir()), [".publish.lock", NAME])

    def test_store_scope_change_is_rejected(self):
        with tempfile.TemporaryDirectory() as parent:
            directory = self.directory(parent)
            target = directory / NAME
            self.publish(directory)
            data = json.loads(target.read_bytes())
            data["catalog"]["store_id"] = "8"
            target.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "store scope"):
                self.publish(directory)

    def test_symlink_and_hardlinked_previous_projection_fail_closed(self):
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
            with self.assertRaisesRegex(ValueError, "Unsafe profitability projection"):
                self.publish(directory)

    def test_group_writable_directory_and_relative_path_rejected(self):
        with tempfile.TemporaryDirectory() as parent:
            directory = self.directory(parent)
            directory.chmod(0o770)
            with self.assertRaisesRegex(ValueError, "Unsafe profitability publication directory"):
                self.publish(directory)
        with self.assertRaisesRegex(ValueError, "Absolute"):
            self.publish(Path("relative"))


if __name__ == "__main__":
    unittest.main()
