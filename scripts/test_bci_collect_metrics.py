import unittest

from bci_collect_metrics import normalize_run


class CollectMetricsTest(unittest.TestCase):
    def test_sanitized_run_keeps_only_timing_and_outcomes(self):
        report = normalize_run({
            "id": 123, "name": "Foundation checks", "status": "completed",
            "head_sha": "a" * 40,
            "conclusion": "success", "created_at": "2026-12-05T10:00:00Z",
            "run_started_at": "2026-12-05T10:00:10Z", "updated_at": "2026-12-05T10:02:00Z",
            "run_attempt": 1, "actor": {"login": "private-user"},
            "head_sha": "a" * 40, "token": "never-export",
        }, [{
            "attempt": 1,
            "jobs": [{
                "name": "browser_catalog", "status": "completed", "conclusion": "success",
                "started_at": "2026-12-05T10:00:20Z", "completed_at": "2026-12-05T10:01:50Z",
                "runner_name": "private-runner", "steps": [
                    {"name": "Record npm cache hit", "conclusion": "success", "number": 1},
                    {"name": "hidden detail", "conclusion": "success", "number": 2},
                ],
            }],
        }])
        self.assertEqual(report["id"], 123)
        self.assertEqual(report["head_sha"], "a" * 40)
        self.assertEqual(report["attempts"][0]["jobs"][0]["steps"][0],
                         {"name": "Record npm cache hit", "conclusion": "success"})
        rendered = str(report)
        for secret_field in ("private-user", "private-runner", "never-export"):
            self.assertNotIn(secret_field, rendered)

    def test_invalid_shapes_rejected(self):
        for run, attempts in (
            ([], []), ({"id": 0}, []),
            ({"id": 1, "name": "x", "status": "ok"}, "bad"),
            ({"id": 1, "name": "x", "status": "ok", "head_sha": "abc"}, []),
        ):
            with self.subTest(run=run, attempts=attempts), self.assertRaises(ValueError):
                normalize_run(run, attempts)


if __name__ == "__main__":
    unittest.main()
