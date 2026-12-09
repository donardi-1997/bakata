import unittest

import dev_ci_audit


def job(name, start, end, conclusion="success"):
    return {"name": name, "conclusion": conclusion, "startedAt": start,
            "completedAt": end, "steps": []}


PAYLOAD = {
    "databaseId": 42,
    "workflowName": "Foundation checks",
    "headSha": "a" * 40,
    "conclusion": "success",
    "createdAt": "2026-12-09T10:00:00Z",
    "updatedAt": "2026-12-09T10:05:00Z",
    "jobs": [
        job("fast", "2026-12-09T10:00:10Z", "2026-12-09T10:01:10Z"),
        job("slow", "2026-12-09T10:00:10Z", "2026-12-09T10:03:20Z"),
        job("skipped", None, None, "skipped"),
    ],
}


class DurationTest(unittest.TestCase):
    def test_duration_seconds(self):
        self.assertEqual(dev_ci_audit.duration_seconds("2026-12-09T10:00:00Z",
                                                       "2026-12-09T10:01:30Z"), 90.0)
        self.assertIsNone(dev_ci_audit.duration_seconds(None, "2026-12-09T10:01:30Z"))
        self.assertIsNone(dev_ci_audit.duration_seconds("bad", "worse"))


class ParseRunTest(unittest.TestCase):
    def test_normalizes_jobs_and_wall_time(self):
        run = dev_ci_audit.parse_run(PAYLOAD)
        self.assertEqual(run["id"], 42)
        self.assertEqual(run["wall_seconds"], 300.0)
        self.assertEqual([item["name"] for item in run["jobs"]], ["fast", "slow", "skipped"])
        self.assertIsNone(run["jobs"][2]["seconds"])

    def test_invalid_payload_is_rejected(self):
        with self.assertRaises(ValueError):
            dev_ci_audit.parse_run([])

    def test_critical_path_is_the_longest_job(self):
        path = dev_ci_audit.critical_path(dev_ci_audit.parse_run(PAYLOAD))
        self.assertEqual(path["name"], "slow")
        self.assertEqual(path["seconds"], 190.0)

    def test_compare_reports_per_job_delta(self):
        baseline = dev_ci_audit.parse_run(PAYLOAD)
        faster = dict(PAYLOAD)
        faster["jobs"] = [
            job("fast", "2026-12-09T10:00:10Z", "2026-12-09T10:00:40Z"),
            job("slow", "2026-12-09T10:00:10Z", "2026-12-09T10:04:10Z"),
        ]
        rows = dev_ci_audit.compare(baseline, dev_ci_audit.parse_run(faster))
        by_name = {row["name"]: row for row in rows}
        self.assertEqual(by_name["fast"]["delta"], -30.0)
        self.assertEqual(by_name["slow"]["delta"], 50.0)
        self.assertEqual(rows[0]["name"], "fast")

    def test_render_marks_the_critical_path(self):
        text = dev_ci_audit.render(dev_ci_audit.parse_run(PAYLOAD), steps=True)
        self.assertIn("Critical path: slow (190.0s)", text)
        self.assertIn("Foundation checks #42", text)


if __name__ == "__main__":
    unittest.main()
