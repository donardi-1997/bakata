#!/usr/bin/env python3
"""Offline synthetic acceptance tests for the BAO-05 daily report."""
import unittest

from bao_daily_report import build_report, synthetic_fixtures


class DailyReportTests(unittest.TestCase):
    def test_synthetic_report_covers_required_sections(self):
        current, previous = synthetic_fixtures()
        report = build_report(current, previous, as_of="2026-12-02T00:00:00Z")
        self.assertEqual(report["changes"]["pr_ci"]["changed"], ["PR-fixture-1"])
        self.assertEqual(report["changes"]["commit"]["added"], ["commit-fixture-1"])
        self.assertEqual(report["changes"]["task"], {"added": [], "changed": [], "removed": []})
        self.assertEqual(report["changes"]["decision"]["added"], ["decision-fixture-1"])
        self.assertEqual(report["missing_sources"], ["deliverable"])
        self.assertEqual(report["failed_sources"], ["task"])
        self.assertEqual(report["changes"]["task"], {"added": [], "changed": [], "removed": []})
        self.assertIn("claim_boundary", report)

    def test_dedup_and_conflicting_duplicates(self):
        record = {"id": "x", "revision": 1, "state": "open"}
        feed = {kind: {"status": "ok", "items": []} for kind in
                ("commit", "pr_ci", "task", "deliverable", "decision")}
        feed["task"]["items"] = [record, dict(record), {**record, "state": "closed"}]
        report = build_report(feed, as_of="2026-12-02T00:00:00Z")
        self.assertEqual(report["items"]["task"], [])
        self.assertEqual(report["conflicts"], [
            {"source": "task", "id": "x", "reason": "divergent_duplicate"}
        ])

    def test_missing_entire_feed_is_not_reported_as_empty_success(self):
        report = build_report({}, as_of="2026-12-02T00:00:00Z")
        self.assertEqual(report["missing_sources"], [
            "commit", "pr_ci", "task", "deliverable", "decision"
        ])
        self.assertEqual(set(report["source_status"].values()), {"missing"})

    def test_bad_record_is_reported_not_silently_discarded(self):
        feed = {kind: {"status": "ok", "items": []} for kind in
                ("commit", "pr_ci", "task", "deliverable", "decision")}
        feed["decision"]["items"] = [{"revision": 1}]
        report = build_report(feed, as_of="2026-12-02T00:00:00Z")
        self.assertEqual(report["conflicts"][0]["reason"], "invalid_record")


if __name__ == "__main__":
    unittest.main(verbosity=2)
