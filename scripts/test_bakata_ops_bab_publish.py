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
        self.assertEqual(view["schema"], "bakata-bab-aggregate-v1")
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
            if cmd[1] == "get-object":
                # AWS CLI v2 takes the outfile as a positional last argument;
                # --outfile is an unknown option (rc252) in the real CLI.
                # Existing object is older than the new aggregate, so the
                # monotonic guard in publish() allows the conditional put.
                existing = json.dumps(dict(aggregate(), generated_at=NOW - 3600)).encode()
                Path(cmd[-1]).write_bytes(existing)
                return {}
            if cmd[1] == "put-object":
                return {"VersionId": "v1"}
            if cmd[1] == "head-object":
                return {"VersionId": "v1", "ChecksumSHA256": checksum}
            raise AssertionError(cmd)

        self.assertEqual(pub.publish(read, raw), "v1")
        get_object = [c for c in calls if c[1] == "get-object"][0]
        self.assertNotIn("--outfile", get_object)
        self.assertTrue(get_object[-1].endswith("existing.json"))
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

class RealBusIntegrationTests(unittest.TestCase):
    def test_publish_then_validate_readback(self):
        import datetime as dt
        import bab_aggregate
        document = {"schema": "bakata-bab-aggregate-v1",
                    "agents": [{"id": "A1", "registered": True, "active_session": "unknown",
                                "responsibility": "Control", "goal": "g", "task": None, "blockers": 0,
                                "pending_messages": 1, "checkpoint": None, "session_id": None,
                                "last_activity": "2026-12-10T14:40:44Z"}],
                    "meta": {"counts": {"agents": 1, "blockers": 0, "cycles": 0, "invalid_messages": 0,
                                        "open_dependencies": 0, "pending_messages": 1, "registered": 1, "stale": 0},
                             "errors": [], "generated_at": "2026-12-10T16:54:22Z",
                             "protocol_version": 1, "source_digest": "sha256:" + "b" * 64}}
        now = dt.datetime.fromisoformat("2026-12-10T17:00:00+00:00")
        raw = pub.render(document, now)
        readback = bab_aggregate.aggregate(json.loads(raw), now)
        self.assertEqual(readback["state"], "fresh")
        self.assertEqual(readback["sessions"], {"active": 0, "unknown": 1})