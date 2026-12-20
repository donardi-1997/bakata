"""Offline contract tests against the reviewed A12-6 instrument."""
import datetime as dt
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra" / "host-agent"))
import host_agent_a12 as collector  # noqa: E402

import a12_agent_state as evidence  # noqa: E402


OPEN = dt.datetime(2026, 12, 19, tzinfo=dt.timezone.utc)


def at(seconds):
    return OPEN + dt.timedelta(seconds=seconds)


class FakeEnv:
    def __init__(self, directory):
        self.evidence = Path(directory)
        self.time = 0
        self.fail = False
        self.request = 0

    def now(self):
        return at(self.time)

    def host_bytes(self, script, *, timeout):
        if self.fail:
            raise RuntimeError("must not be written to evidence")
        running = self.time < 660 or self.time >= 1680
        return (f"observed={self.now().isoformat()}\n"
                f"unit_active={'active' if running else 'inactive'}\n"
                f"unit_enabled={'enabled' if running else 'masked'}\n"
                f"processes={int(running)}\nssm_connections={int(running)}\n"
                f"last_log={at(self.time if running else 659).isoformat()}\n"
                f"local_heartbeats={self.time // 300 if running else 2}\n").encode()

    def describe_node(self, node):
        self.request += 1
        ping = self.time if self.time >= 1680 else min(self.time // 300 * 300, 600)
        return {"ResponseMetadata": {"RequestId": f"request-{self.request}",
                                     "HTTPHeaders": {"date": "Sat, 19 Dec 2026 00:00:00 GMT",
                                                     "other": "not for evidence"}},
                "InstanceInformationList": [{"InstanceId": node, "LastPingDateTime": at(ping),
                                             "PingStatus": "ConnectionLost"
                                             if 1560 < self.time < 1680 else "Online",
                                             "Unneeded": "not for evidence"}]}


class AgentStateTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.env = FakeEnv(scratch.name)
        self.sampler = evidence.Sampler(self.env, evidence.NODE)

    def sample(self, seconds):
        self.env.time = seconds
        return self.sampler.sample()

    def test_real_parsers_and_validation_with_distinct_raw_requests(self):
        for sec in range(0, 2581, 60):
            self.assertIsNotNone(self.sample(sec))
        doc = self.sampler.finish(at(0), at(2580))
        query = collector.Query(evidence.ACCOUNT, evidence.REGION, at(660).isoformat(),
                                at(1620).isoformat(), 50)
        scope = collector.Scope.parse(evidence.json_bytes(evidence.build_scope()), query)
        self.assertEqual(dict(scope.exclusions)[evidence.EXCLUDED_NODE],
                         "foreign-node-not-sandbox")
        self.assertEqual(scope.excluded_roles,
                         ("arn:aws:iam::%s:role/BakataProdSSMRole" % evidence.ACCOUNT,))
        instrument = collector.Instrument.parse(evidence.json_bytes(
            evidence.build_instrument(t_open=at(0), t_stop=at(655),
                                      t_restore=at(1680), t_count=at(2580))), query)
        parsed = collector.AgentState.parse(evidence.json_bytes(
            evidence.build_agent_state(evidence.NODE, doc["samples"])), scope)
        result = parsed.validate(query, instrument, {"ping": "Online", "last_ping": at(2580)})
        self.assertEqual(result["samples"], 44)
        for index, sample in enumerate(doc["samples"]):
            for kind in ("host", "service"):
                raw = (self.env.evidence / f"sample-{index:04d}-{kind}.raw").read_bytes()
                self.assertEqual(hashlib.sha256(raw).hexdigest(), sample[kind]["raw_sha256"])
                self.assertNotIn(b"not for evidence", raw)
        self.assertEqual(doc["samples"][0]["service"]["last_ping"],
                         doc["samples"][1]["service"]["last_ping"])

    def test_gap_over_120_seconds_is_rejected(self):
        self.sample(0)
        self.sample(121)
        with self.assertRaisesRegex(ValueError, "sample-gap"):
            self.sampler.finish(at(0), at(121))

    def test_real_validator_rejects_missing_running_pre_mask_samples(self):
        for sec in range(660, 2581, 60):
            self.sample(sec)
        query = collector.Query(evidence.ACCOUNT, evidence.REGION, at(660).isoformat(),
                                at(1620).isoformat(), 50)
        scope = collector.Scope.parse(evidence.json_bytes(evidence.build_scope()), query)
        instrument = collector.Instrument.parse(evidence.json_bytes(evidence.build_instrument(
            t_open=at(600), t_stop=at(655), t_restore=at(1680), t_count=at(2580))), query)
        parsed = collector.AgentState.parse(evidence.json_bytes(
            self.sampler.finish(at(600), at(2580))), scope)
        with self.assertRaisesRegex(collector.meter.MeterError, "agent-state-controls-missing"):
            parsed.validate(query, instrument, {"ping": "Online", "last_ping": at(2580)})

    def test_failed_probe_is_counted_and_finalization_rejects_evidence(self):
        self.assertIsNotNone(self.sample(0))
        self.env.fail = True
        self.assertIsNone(self.sample(60))
        self.env.fail = False
        self.assertIsNotNone(self.sample(120))
        self.assertFalse((self.env.evidence / "sample-0001-service.raw").exists())
        self.assertNotIn("must not", (self.env.evidence / "sample-failures.jsonl").read_text())
        with self.assertRaisesRegex(ValueError, "probe-failures: 1"):
            self.sampler.finish(at(0), at(120))

    def test_host_transport_retry_uses_a_fresh_probe_and_records_attempt(self):
        self.assertIsNotNone(self.sample(0))
        host = self.env.host_bytes
        self.env.time = 30
        with patch.object(self.env, "host_bytes", side_effect=[
                evidence.HostProbeTransport("ssh-exit-255"), host("", timeout=15),
        ]) as probe:
            self.assertIsNotNone(self.sample(30))
            self.assertEqual(probe.call_count, 2)
        self.assertIsNotNone(self.sample(60))
        self.assertEqual(len(self.sampler.finish(at(0), at(60))["samples"]), 3)
        event = json.loads((self.env.evidence / "sample-retries.jsonl").read_bytes())
        self.assertEqual((event["index"], event["reason"]), (1, "ssh-exit-255"))
        self.assertFalse((self.env.evidence / "sample-failures.jsonl").exists())

    def test_two_host_transport_failures_remain_fatal(self):
        self.assertIsNotNone(self.sample(0))
        with patch.object(self.env, "host_bytes", side_effect=[
                evidence.HostProbeTransport("ssh-timeout"),
                evidence.HostProbeTransport("ssh-exit-255"),
        ]) as probe:
            self.assertIsNone(self.sample(60))
            self.assertEqual(probe.call_count, 2)
        self.assertFalse((self.env.evidence / "sample-0001-host.raw").exists())
        failure = json.loads((self.env.evidence / "sample-failures.jsonl").read_bytes())
        self.assertEqual(failure["reason"], "ssh-exit-255")
        with self.assertRaisesRegex(ValueError, "probe-failures: 1"):
            self.sampler.finish(at(0), at(60))


    def test_daemon_waits_on_injected_clock_and_joins(self):
        finished = threading.Event()

        def wait(seconds):
            if self.env.time == 135:
                finished.set()
                return True
            self.env.time += int(seconds)
            return False

        sampler = evidence.Sampler(self.env, evidence.NODE, waiter=wait)
        sampler.sample()
        sampler.start(first_at=OPEN)
        self.addCleanup(sampler.stop)
        self.assertTrue(finished.wait(timeout=2))
        sampler.stop()
        self.assertEqual([row["at"] for row in sampler.finish(OPEN, at(135))["samples"]],
                         [at(sec).isoformat() for sec in (0, 45, 90, 135)])


if __name__ == "__main__":
    unittest.main()
