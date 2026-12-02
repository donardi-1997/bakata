import json
from pathlib import Path
import unittest

from bci_metrics import load_runs, summarize

BASELINE = Path(__file__).resolve().parents[1] / "docs/ci/bci-baseline-2026-12-02.json"


def run(**overrides):
    return {
        "id": 1, "name": "test", "status": "completed", "conclusion": "success",
        "created_at": "2026-12-02T10:00:00Z", "updated_at": "2026-12-02T10:01:00Z",
        **overrides,
    }


class MetricsTest(unittest.TestCase):
    def test_observed_baseline(self):
        payload = json.loads(BASELINE.read_text(encoding="utf-8"))
        pr = summarize(load_runs(payload, "rc2-pr-1e46ca5"))
        self.assertEqual(pr["runs"], 11)
        self.assertEqual(pr["outcomes"], {"success": 11})
        self.assertEqual(pr["elapsed_seconds_sum"], 1390)
        main = summarize(load_runs(payload, "main-last-15"))
        self.assertEqual(main["outcomes"], {"failure": 11, "success": 4})

    def test_rest_and_array(self):
        rows = [run()]
        self.assertEqual(load_runs({"workflow_runs": rows}, None), rows)
        self.assertEqual(load_runs(rows, None), rows)

    def test_non_completed_excluded(self):
        result = summarize([run(), run(id=2, status="in_progress", conclusion=None)])
        self.assertEqual(result["elapsed_seconds_sum"], 60)
        self.assertEqual(result["outcomes"], {"not_completed": 1, "success": 1})

    def test_empty(self):
        self.assertIsNone(summarize([])["elapsed_seconds_median"])

    def test_duplicate_rejected(self):
        with self.assertRaises(ValueError):
            summarize([run(), run()])

    def test_invalid_timestamps_rejected(self):
        for stamp in ("2026-12-02T09:59:00Z", "2026-12-02T10:01:00", "invalid"):
            with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                summarize([run(updated_at=stamp)])

    def test_invalid_completed_conclusion(self):
        with self.assertRaises(ValueError):
            summarize([run(conclusion=None)])

    def test_outcome_and_timezone(self):
        result = summarize([run(conclusion="cancelled", updated_at="2026-12-02T05:01:00-05:00")])
        self.assertEqual(result["elapsed_seconds_sum"], 60)
        self.assertEqual(result["outcomes"], {"cancelled": 1})


if __name__ == "__main__":
    unittest.main()
