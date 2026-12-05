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
        self.assertEqual(load_runs({"runs": rows}, None), rows)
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

    def test_job_queue_runner_minutes_percentiles_and_caches(self):
        result = summarize([run(
            run_started_at="2026-12-02T10:00:10Z",
            jobs=[{
                "name": "browser_catalog", "status": "completed", "conclusion": "success",
                "started_at": "2026-12-02T10:00:20Z", "completed_at": "2026-12-02T10:01:50Z",
                "steps": [
                    {"name": "Record npm cache hit", "conclusion": "success"},
                    {"name": "Record npm cache miss", "conclusion": "skipped"},
                    {"name": "Record Playwright browser cache miss", "conclusion": "success"},
                    {"name": "Record Playwright browser cache hit", "conclusion": "skipped"},
                    {"name": "Record BuildKit fixture cache hit", "conclusion": "success"},
                ],
            }],
        )])
        self.assertEqual(result["queue_seconds_p50"], 10)
        self.assertEqual(result["runner_seconds_sum"], 90)
        self.assertEqual(result["runner_minutes_sum"], 1.5)
        self.assertEqual(result["billable_runner_minutes_estimate"], 2)
        self.assertEqual(result["jobs"][0]["duration_seconds_p50"], 90)
        self.assertEqual(result["cache"]["npm"], {"hits": 1, "misses": 0})
        self.assertEqual(result["cache"]["playwright browser"], {"hits": 0, "misses": 1})
        self.assertEqual(result["cache"]["buildkit fixture"], {"hits": 1, "misses": 0})

    def test_flaky_retry_rate_requires_failed_then_successful_attempt(self):
        result = summarize([run(
            attempts=[
                {"attempt": 1, "jobs": [{
                    "name": "browser_admin", "status": "completed", "conclusion": "failure",
                    "started_at": "2026-12-02T10:00:05Z", "completed_at": "2026-12-02T10:00:35Z",
                    "steps": [],
                }]},
                {"attempt": 2, "jobs": [{
                    "name": "browser_admin", "status": "completed", "conclusion": "success",
                    "started_at": "2026-12-02T10:01:05Z", "completed_at": "2026-12-02T10:01:35Z",
                    "steps": [],
                }]},
            ],
        )])
        self.assertEqual(result["retries"], 1)
        self.assertEqual(result["flaky_jobs"], 1)
        self.assertEqual(result["flaky_rate"], 1.0)
        self.assertEqual(result["runner_seconds_sum"], 60)

    def test_no_retry_means_flakiness_is_unmeasured(self):
        result = summarize([run()])
        self.assertIsNone(result["flaky_rate"])
        self.assertIsNone(result["runner_minutes_sum"])
        self.assertIsNone(result["billable_runner_minutes_estimate"])

    def test_skipped_then_successful_job_is_not_flaky(self):
        result = summarize([run(attempts=[
            {"attempt": 1, "jobs": [{
                "name": "browser_catalog", "status": "completed", "conclusion": "skipped",
            }]},
            {"attempt": 2, "jobs": [{
                "name": "browser_catalog", "status": "completed", "conclusion": "success",
            }]},
        ])])
        self.assertEqual(result["retries"], 1)
        self.assertEqual(result["flaky_jobs"], 0)
        self.assertEqual(result["flaky_rate"], 0.0)

    def test_invalid_job_timing_rejected(self):
        with self.assertRaises(ValueError):
            summarize([run(jobs=[{
                "name": "checks", "status": "completed", "conclusion": "success",
                "started_at": "2026-12-02T10:02:00Z", "completed_at": "2026-12-02T10:01:00Z",
            }])])


if __name__ == "__main__":
    unittest.main()
