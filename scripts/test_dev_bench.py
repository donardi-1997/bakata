import subprocess
import sys
import unittest
from unittest import mock

import dev_bench


class MeasureTest(unittest.TestCase):
    def test_measure_records_runs_and_median(self):
        row = dev_bench.measure([sys.executable, "-c", "pass"], repeat=2)
        self.assertEqual(len(row["runs"]), 2)
        self.assertEqual(row["returncodes"], [0, 0])
        self.assertGreaterEqual(row["median"], 0)
        import statistics
        self.assertEqual(row["median"], round(statistics.median(row["runs"]), 3))

    def test_measure_records_failures_without_raising(self):
        row = dev_bench.measure([sys.executable, "-c", "raise SystemExit(7)"])
        self.assertEqual(row["returncodes"], [7])

    def test_measure_timeout_is_reported_by_subprocess(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            dev_bench.measure([sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.2)


class CompareTest(unittest.TestCase):
    def test_compare_reports_absolute_and_relative_delta(self):
        baseline = {"a": {"median": 2.0}, "b": {"median": 1.0}}
        current = {"a": {"median": 1.0}, "b": {"median": 1.5}, "c": {"median": 9.0}}
        rows = dev_bench.compare(baseline, current)
        self.assertEqual([row["name"] for row in rows], ["a", "b"])
        self.assertEqual(rows[0]["delta"], -1.0)
        self.assertEqual(rows[0]["percent"], -50.0)
        self.assertEqual(rows[1]["delta"], 0.5)
        self.assertEqual(rows[1]["percent"], 50.0)

    def test_compare_ignores_missing_or_invalid_medians(self):
        rows = dev_bench.compare({"a": {"median": None}}, {"a": {"median": 1.0}})
        self.assertEqual(rows, [])

    def test_render_table_contains_before_after(self):
        table = dev_bench.render_table([
            {"name": "doctor", "before": 5.0, "after": 4.0, "delta": -1.0, "percent": -20.0},
        ])
        self.assertIn("benchmark", table)
        self.assertIn("doctor", table)
        self.assertIn("-20.0%", table)


class SelectionTest(unittest.TestCase):
    def test_base_benchmarks_are_available_without_a_sandbox(self):
        from pathlib import Path
        import tempfile
        with tempfile.TemporaryDirectory() as temporary:
            benchmarks = dev_bench.available_benchmarks(root=Path(temporary))
        self.assertIn("doctor", benchmarks)
        self.assertIn("dev-tests", benchmarks)
        self.assertNotIn("compose-config", benchmarks)

    def test_unknown_benchmark_is_rejected(self):
        with self.assertRaises(ValueError):
            dev_bench.available_benchmarks(["not-a-benchmark"])


if __name__ == "__main__":
    unittest.main()
