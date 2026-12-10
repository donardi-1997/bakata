import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest import mock

import bab
import bab_collector


class UploadCommandTest(unittest.TestCase):
    def test_builds_aws_copy(self):
        self.assertEqual(
            bab_collector.upload_command("out.json", "s3://bucket/key/out.json"),
            ["aws", "s3", "cp", "out.json", "s3://bucket/key/out.json"],
        )

    def test_rejects_non_s3_destinations(self):
        for bad in ("", "https://example.invalid", "s3://", None):
            with self.subTest(bad), self.assertRaises(ValueError):
                bab_collector.upload_command("out.json", bad)


class CollectorTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.bus = self.base / "bus"
        bab.init_bus(self.bus)
        self.output = self.base / "control-bab.json"

    def tearDown(self):
        self.temporary.cleanup()

    def test_local_aggregate_is_written(self):
        code = bab_collector.main(["--root", str(self.bus), "--output", str(self.output)])
        self.assertEqual(code, 0)
        payload = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(payload["schema"], "bakata-bab-aggregate-v1")
        self.assertEqual(len(payload["agents"]), 5)
        self.assertNotIn("upload", payload)

    def test_s3_upload_is_dry_run_by_default(self):
        with mock.patch.object(bab_collector.subprocess, "run") as run:
            code = bab_collector.main(["--root", str(self.bus), "--output", str(self.output),
                                       "--s3-uri", "s3://bucket/key.json"])
        self.assertEqual(code, 0)
        run.assert_not_called()

    def test_apply_runs_the_exact_upload_command(self):
        with mock.patch.object(bab_collector.subprocess, "run",
                               return_value=SimpleNamespace(returncode=0)) as run:
            code = bab_collector.main(["--root", str(self.bus), "--output", str(self.output),
                                       "--s3-uri", "s3://bucket/key.json", "--apply"])
        self.assertEqual(code, 0)
        run.assert_called_once_with(["aws", "s3", "cp", str(self.output), "s3://bucket/key.json"])

    def test_failed_upload_propagates_the_exit_code(self):
        with mock.patch.object(bab_collector.subprocess, "run",
                               return_value=SimpleNamespace(returncode=7)):
            code = bab_collector.main(["--root", str(self.bus), "--output", str(self.output),
                                       "--s3-uri", "s3://bucket/key.json", "--apply"])
        self.assertEqual(code, 7)

    def test_invalid_s3_uri_fails_before_any_upload(self):
        with mock.patch.object(bab_collector.subprocess, "run") as run:
            code = bab_collector.main(["--root", str(self.bus), "--output", str(self.output),
                                       "--s3-uri", "https://example.invalid"])
        self.assertEqual(code, 2)
        run.assert_not_called()

    def test_active_sessions_file_is_forwarded(self):
        active = self.base / "active.json"
        active.write_text(json.dumps({"A1": {"session_id": "ses_x", "active": True}}),
                          encoding="utf-8")
        code = bab_collector.main(["--root", str(self.bus), "--output", str(self.output),
                                   "--active-sessions", str(active)])
        self.assertEqual(code, 0)
        payload = json.loads(self.output.read_text(encoding="utf-8"))
        row = next(item for item in payload["agents"] if item["id"] == "A1")
        self.assertTrue(row["active_session"])
        other = next(item for item in payload["agents"] if item["id"] == "A2")
        self.assertEqual(other["active_session"], "unknown")


if __name__ == "__main__":
    unittest.main()
