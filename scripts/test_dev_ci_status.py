import json
import tempfile
import unittest
from pathlib import Path

import dev_ci_status


RUN = {
    "databaseId": 42,
    "workflowName": "Foundation checks",
    "headBranch": "main",
    "headSha": "a" * 40,
    "status": "completed",
    "conclusion": "success",
    "updatedAt": "2026-12-10T00:00:00Z",
    "url": "https://example.invalid/run/42",
}


class CacheTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.cache = Path(self.temporary.name) / "ci-status.json"
        self.calls = []

    def tearDown(self):
        self.temporary.cleanup()

    def fetcher(self, runs):
        def call(limit=15):
            self.calls.append(limit)
            return runs
        return call

    def test_first_read_fetches_and_second_read_reuses(self):
        first = dev_ci_status.load(self.cache, now=1000, fetcher=self.fetcher([RUN]))
        second = dev_ci_status.load(self.cache, now=1030, fetcher=self.fetcher([RUN]))
        self.assertFalse(first["cached"])
        self.assertTrue(second["cached"])
        self.assertEqual(self.calls, [15])

    def test_expired_snapshot_is_replaced(self):
        dev_ci_status.load(self.cache, ttl=60, now=1000, fetcher=self.fetcher([RUN]))
        newer = dict(RUN, databaseId=43)
        payload = dev_ci_status.load(self.cache, ttl=60, now=1100,
                                     fetcher=self.fetcher([newer]))
        self.assertFalse(payload["cached"])
        self.assertEqual(payload["runs"][0]["databaseId"], 43)
        self.assertEqual(self.calls, [15, 15])

    def test_corrupt_cache_is_ignored(self):
        self.cache.parent.mkdir(parents=True, exist_ok=True)
        self.cache.write_text("{not-json", encoding="utf-8")
        payload = dev_ci_status.load(self.cache, now=1, fetcher=self.fetcher([RUN]))
        self.assertFalse(payload["cached"])
        self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8"))["runs"], [RUN])

    def test_limit_is_forwarded(self):
        dev_ci_status.load(self.cache, now=1, fetcher=self.fetcher([]), limit=7)
        self.assertEqual(self.calls, [7])


class RenderTest(unittest.TestCase):
    def test_summary_shortens_sha_and_keeps_fields(self):
        rows = dev_ci_status.summarize([RUN, "invalid"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["sha"], "a" * 8)
        self.assertEqual(rows[0]["conclusion"], "success")

    def test_render_filters_by_branch(self):
        payload = {"fetched_at": 0, "cached": True, "runs": [RUN]}
        self.assertIn("Foundation checks", dev_ci_status.render(payload))
        self.assertIn("main", dev_ci_status.render(payload, branch="main"))
        self.assertIn("no runs", dev_ci_status.render(payload, branch="other"))


if __name__ == "__main__":
    unittest.main()
