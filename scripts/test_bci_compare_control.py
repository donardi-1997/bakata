import unittest

from bci_compare_control import (
    PARALLEL_LANES, SERIAL_LANES, compare,
)


SHA = "a" * 40


def job(name, start, end, steps=None):
    return {
        "name": name,
        "status": "completed",
        "conclusion": "success",
        "started_at": start,
        "completed_at": end,
        "steps": steps or [],
    }


def sample():
    rows = []
    for name in PARALLEL_LANES:
        steps = (
            [{"name": "Record BuildKit fixture cache hit", "conclusion": "success"}]
            if name == "store_runtime" else []
        )
        rows.append(job(name, "2026-12-05T10:00:00Z", "2026-12-05T10:01:00Z", steps))
    rows.append(job("checks", "2026-12-05T10:01:00Z", "2026-12-05T10:01:10Z"))
    for index, name in enumerate(SERIAL_LANES):
        start_minute = 11 * 60 + index
        end_minute = start_minute + 1
        start = f"2026-12-05T{start_minute // 60:02}:{start_minute % 60:02}:00Z"
        end = f"2026-12-05T{end_minute // 60:02}:{end_minute % 60:02}:00Z"
        steps = (
            [{"name": "Record BuildKit fixture cache miss", "conclusion": "success"}]
            if name == "serial_store_runtime" else []
        )
        rows.append(job(name, start, end, steps))
    rows.append(job("serial_control_gate", "2026-12-05T11:08:00Z", "2026-12-05T11:08:05Z"))
    return {
        "runs": [{
            "id": 42,
            "name": "Foundation checks",
            "head_sha": SHA,
            "status": "completed",
            "conclusion": "success",
            "created_at": "2026-12-05T09:59:00Z",
            "run_started_at": "2026-12-05T10:00:00Z",
            "updated_at": "2026-12-05T11:08:05Z",
            "run_attempt": 1,
            "attempts": [{"attempt": 1, "jobs": rows}],
        }]
    }


class CompareControlTest(unittest.TestCase):
    def test_reports_same_sha_parallel_and_serial_phases(self):
        report = compare(sample())
        self.assertEqual(report["head_sha"], SHA)
        self.assertEqual(report["parallel"]["elapsed_seconds"], 70)
        self.assertEqual(report["serial"]["elapsed_seconds"], 485)
        self.assertEqual(report["parallel"]["runner_seconds"], 480)
        self.assertEqual(report["serial"]["runner_seconds"], 480)
        self.assertEqual(report["parallel"]["cache"]["buildkit fixture"]["hits"], 1)
        self.assertEqual(report["serial"]["cache"]["buildkit fixture"]["misses"], 1)
        self.assertIsNone(report["flaky_rate"])

    def test_rejects_incomplete_or_unsuccessful_run(self):
        payload = sample()
        payload["runs"][0]["attempts"][0]["jobs"].pop()
        with self.assertRaisesRegex(ValueError, "exactly both eight-lane phases"):
            compare(payload)

        payload = sample()
        payload["runs"][0]["attempts"][0]["jobs"][-1]["conclusion"] = "failure"
        with self.assertRaisesRegex(ValueError, "must succeed"):
            compare(payload)

    def test_rejects_retries_and_overlapping_serial_jobs(self):
        payload = sample()
        payload["runs"][0]["attempts"].append({"attempt": 2, "jobs": []})
        with self.assertRaisesRegex(ValueError, "cannot estimate reliability after retries"):
            compare(payload)

        payload = sample()
        payload["runs"][0]["attempts"][0]["jobs"][len(PARALLEL_LANES)+2]["started_at"] = "2026-12-05T11:00:30Z"
        with self.assertRaisesRegex(ValueError, "dependency overlapped"):
            compare(payload)


if __name__ == "__main__":
    unittest.main()
