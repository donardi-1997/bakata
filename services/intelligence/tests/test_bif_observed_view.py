from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest

from intelligence.bif_observed_view import publish, project, valid
from intelligence.dropify_bridge import BridgeArchive
from intelligence.storage import encode
import test_research_live_pilot as fixtures


class ObservedViewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root/"bridge.sqlite"
        self.fixture = fixtures.LivePilotTests(methodName="test_partial_stop_archive_and_no_replay")
        self.fixture.now = 1795748400
        with closing(sqlite3.connect(self.path)) as db:
            archive = BridgeArchive(db)
            for page in (1, 2):
                self.fixture.now += 10
                raw = self.fixture.raw({"run": "pilot-ci", "store": "1", "page": page}, count=10)
                archive.ingest(raw, "ci",
                    datetime.fromtimestamp(self.fixture.now, timezone.utc))
        self.now = self.fixture.now + 10
        self.directory = self.root/"view"
        self.directory.mkdir(mode=0o700)

    def test_projection_is_explainable_and_bounded(self):
        view = project(self.path, "1", now=self.now, limit=20)
        self.assertEqual(view["schema"], "bakata-bif-observed-view-v1")
        self.assertEqual(view["mode"], "observed-bridge")
        self.assertEqual(view["evaluated"], 20)
        self.assertEqual(sum(view["counts"].values()), 20)
        self.assertTrue(view["ranking_truncated"])
        self.assertEqual([row["position"] for row in view["ranking"]], list(range(1, 11)))
        self.assertTrue(all("category-missing" in row["reasons"] for row in view["ranking"]))
        self.assertFalse(view["coverage_verified"])
        self.assertFalse(view["commercial_authorized"])
        self.assertEqual(view["provider_queries"], 0)

    def test_publish_is_atomic_monotonic_and_private(self):
        view = project(self.path, "1", now=self.now, limit=20)
        self.assertEqual(publish(view, self.directory, now=self.now)["status"], "published")
        target = self.directory/"observed-funnel.json"
        self.assertEqual(target.read_bytes(), encode(view).encode())
        self.assertEqual(target.stat().st_mode & 0o777, 0o640)
        publish(view, self.directory, now=self.now)
        with self.assertRaisesRegex(ValueError, "roll back"):
            publish(dict(view, as_of=self.now-1), self.directory, now=self.now)
        with self.assertRaisesRegex(ValueError, "roll back"):
            publish(dict(view, input_digest="f"*64), self.directory, now=self.now)

    def test_valid_rejects_authorization_or_unknown_fields(self):
        view = project(self.path, "1", now=self.now, limit=20)
        for bad in (dict(view, commercial_authorized=True), dict(view, extra=1),
                    dict(view, provider_queries=1), dict(view, coverage_verified=True)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                valid(bad)


if __name__ == "__main__":
    unittest.main()
