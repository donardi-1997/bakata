import base64
import hashlib
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/ops-control"))
import publish_bab_aggregate as pub

NOW = 1_800_000_000


def aggregate():
    return {"schema": "bakata-bab-aggregate-v1", "generated_at": NOW - 60, "source_digest": "a" * 64,
            "agents": [{"id": "A1", "registered": True, "active_session": True,
                        "responsibility": "Control", "goal": "g", "task": "t", "blockers": 0,
                        "pending_messages": 1, "checkpoint": "cp",
                        "last_activity": "2026-12-10T10:00:00Z"}],
            "counts": {"registered": 1, "active": 1, "blockers": 0, "pending_messages": 1}}


class PublishTests(unittest.TestCase):
    def test_render_is_validated_and_bounded(self):
        view = json.loads(pub.render(aggregate(), NOW))
        self.assertEqual(view["counts"]["active"], 1)
        for broken in ({}, dict(aggregate(), schema="other"),
                       dict(aggregate(), agents=[{"id": "A9"}])):
            with self.assertRaises(ValueError):
                pub.render(broken, NOW)

    def test_publish_is_conditional_and_readback_verified(self):
        raw = pub.render(aggregate(), NOW)
        checksum = base64.b64encode(hashlib.sha256(raw).digest()).decode()
        calls = []

        def read(*cmd):
            calls.append(cmd)
            if cmd[1] == "get-bucket-versioning":
                return {"Status": "Enabled"}
            if cmd[1] == "get-public-access-block":
                return {"PublicAccessBlockConfiguration": {k: True for k in (
                    "BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets")}}
            if cmd[1] == "list-objects-v2":
                return {"Contents": [{"Key": pub.KEY, "ETag": "etag"}]}
            if cmd[1] == "put-object":
                return {"VersionId": "v1"}
            if cmd[1] == "head-object":
                return {"VersionId": "v1", "ChecksumSHA256": checksum}
            raise AssertionError(cmd)

        self.assertEqual(pub.publish(read, raw), "v1")
        put = [c for c in calls if c[1] == "put-object"][0]
        self.assertIn("--if-match", put)
        self.assertNotIn("--if-none-match", put)
        with self.assertRaises(ValueError):
            pub.publish(read, raw, key="observability/other.json")

    def test_bad_bus_path_is_rejected(self):
        for bad in ("/abs/bab.py", "", None):
            with self.assertRaises(ValueError):
                pub.from_bus(bad)


if __name__ == "__main__":
    unittest.main()

class BusCommandTests(unittest.TestCase):
    def test_from_bus_uses_the_real_command_without_extra_flags(self):
        import subprocess
        from unittest import mock
        document = aggregate()
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout=json.dumps(document).encode())
        with mock.patch.object(pub.subprocess, "run", return_value=completed) as run:
            self.assertEqual(pub.from_bus(), document)
        self.assertEqual(run.call_args.args[0], ["python", "scripts/bab.py", "aggregate"])

    def test_from_bus_rejects_failure_and_invalid_output(self):
        import subprocess
        from unittest import mock
        for returncode, stdout in ((1, b""), (0, b"not-json"), (0, b""), (0, b"x" * (pub.MAX_BYTES + 1))):
            completed = subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout)
            with mock.patch.object(pub.subprocess, "run", return_value=completed):
                with self.assertRaises(ValueError):
                    pub.from_bus()
