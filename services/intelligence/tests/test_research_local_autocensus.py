from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from intelligence.research_local_autocensus import initialize, status, tick
from intelligence.research_local_history import LocalHistory
from intelligence.research_local_schedule import MIN_INTERVAL
from intelligence.research_local_window_worker import worker
from test_research_local_census import NOW


class AutoCensusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.now = NOW
        self.calls = 0
        initialize(self.root, name="fixture-refresh", first_due=NOW, interval=MIN_INTERVAL,
                   runs=2, until=NOW+2*MIN_INTERVAL, now=NOW)

    def pause(self, seconds):
        self.now += seconds

    def invoke(self, request, *, timeout):
        self.calls += 1
        return worker(request, now=self.now)

    def tick(self):
        return tick(self.root, clock=lambda: self.now, sleep=self.pause)

    def test_two_scheduled_rounds_without_manual_input(self):
        with patch("intelligence.research_local_window_worker.invoke", side_effect=self.invoke):
            self.now -= 1
            self.assertEqual(self.tick()["worker_calls"], 0)
            self.now = NOW
            a = self.tick()
            self.assertEqual((a["state"], a["worker_calls"], a["import"]["new"]), ("ready", 3, 23))
            self.assertEqual(self.tick()["worker_calls"], 0)
            self.now = NOW + MIN_INTERVAL
            b = self.tick()
            self.assertEqual((b["state"], b["worker_calls"], b["import"]["unchanged"]), ("complete", 3, 23))
            self.assertEqual(self.tick()["worker_calls"], 0)
            self.assertEqual(self.calls, 6)
        self.assertEqual(status(self.root)["capture_state"], "idle")
        with closing(LocalHistory(self.root/"schedule"/"history.sqlite")) as history:
            self.assertEqual(len(history.history("1")), 2)
        self.assertFalse(a["live_authorized"])
        self.assertEqual(b["provider_queries"], 0)

    def test_uncertain_page_blocks_future_tick(self):
        with patch("intelligence.research_local_window_worker.invoke", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                self.tick()
        self.now += MIN_INTERVAL
        with patch("intelligence.research_local_window_worker.invoke", side_effect=AssertionError("No retry")):
            with self.assertRaisesRegex(ValueError, "requires review"):
                self.tick()
        self.assertEqual(status(self.root)["capture_state"], "bound")

    def test_import_uncertain_blocks_future_tick(self):
        with patch("intelligence.research_local_window_worker.invoke", side_effect=self.invoke), patch.object(
                LocalHistory, "_apply_round", side_effect=RuntimeError("interrupted import")):
            with self.assertRaises(RuntimeError):
                self.tick()
        self.assertEqual(status(self.root)["schedule_state"], "claimed")
        with patch("intelligence.research_local_window_worker.invoke", side_effect=AssertionError("No retry")):
            with self.assertRaisesRegex(ValueError, "requires review"):
                self.tick()

    def test_late_slot_never_catches_up(self):
        self.now += 250
        with patch("intelligence.research_local_window_worker.invoke", side_effect=AssertionError("No capture")):
            self.assertEqual(self.tick()["state"], "expired")
        self.assertEqual(status(self.root)["capture_state"], "idle")


if __name__ == "__main__":
    unittest.main()
