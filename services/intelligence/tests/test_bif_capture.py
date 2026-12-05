import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from intelligence.bif_capture import prepare_fixture
from intelligence.research_local_census import LocalCensus
from intelligence.research_local_receipts import LocalReceipts
from test_research_local_census import raw, NOW


class BifCaptureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "receipts.sqlite"
        self.r = LocalReceipts.initialize(self.path)
        self.addCleanup(self.r.close)
        self.c = LocalCensus(self.r, "fixture-bif")

    def window(self, *, count=3, ceiling=2):
        self.c.initialize(max_page=ceiling)
        p = self.c.start_window(last=1, until=NOW+600, now=NOW,
                                operator="ci", source_ref="fixture-bif")
        attempt = self.c.reserve(1, now=NOW)["attempt"]
        self.c.persist(1, attempt, raw(p, 1, NOW, count=count), now=NOW)
        self.c.close_window(now=NOW)

    def test_terminal_and_replay(self):
        self.window()
        batch = prepare_fixture(self.c, now=NOW)
        self.assertEqual(batch, prepare_fixture(self.c, now=NOW))
        self.assertEqual(len(batch.rows), 3)
        self.assertEqual(batch.state, "terminal-page-observed")
        self.assertEqual(batch.summary()["mode"], "synthetic")
        self.assertFalse(batch.summary()["coverage_verified"])
        self.assertFalse(batch.summary()["commercial_authorized"])
        self.assertEqual(batch.summary()["provider_queries"], 0)
        self.assertEqual(len(batch.digest), 64)
        self.assertEqual(len(batch.rows[0].page_sha256), 64)
        self.assertEqual(batch.rows[0].captured_at, NOW)
        original = batch.rows[0].fields()
        copy = batch.rows[0].fields()
        copy["title"] = "changed"
        self.assertEqual(batch.rows[0].fields(), original)

    def test_page_ceiling_partial(self):
        self.window(count=10, ceiling=1)
        batch = prepare_fixture(self.c, now=NOW)
        self.assertEqual(batch.state, "page-ceiling-reached")
        self.assertEqual(len(batch.rows), 10)
        self.assertFalse(batch.coverage_verified)

    def test_empty_terminal(self):
        self.window(count=0)
        self.assertEqual(prepare_fixture(self.c, now=NOW).rows, ())

    def test_open_and_uncertain_blocked(self):
        self.c.initialize(max_page=2)
        with self.assertRaises(ValueError):
            prepare_fixture(self.c, now=NOW)
        self.c.start_window(last=1, until=NOW+600, now=NOW,
                            operator="ci", source_ref="fixture-bif")
        self.c.reserve(1, now=NOW)
        with self.assertRaises(ValueError):
            prepare_fixture(self.c, now=NOW)

    def test_corrupted_evidence_blocked(self):
        self.window()
        with patch.object(self.r, "_read_evidence", side_effect=ValueError("corrupt")):
            with self.assertRaises(ValueError):
                prepare_fixture(self.c, now=NOW)

    def test_bound_rejects_without_truncating(self):
        self.window()
        # Exercise the handoff's bound independently of the upstream census limit.
        with patch("intelligence.bif_capture.MAX_PILOT_ROWS", 2):
            with self.assertRaisesRegex(ValueError, "exceeds"):
                prepare_fixture(self.c, now=NOW)
        self.assertEqual(len(prepare_fixture(self.c, now=NOW).rows), 3)


if __name__ == "__main__":
    unittest.main()
