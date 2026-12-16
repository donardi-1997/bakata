import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/ops-control"))

import bakata_ops_deploy as deploy  # noqa: E402
import bakata_ops_dispatch as dispatch  # noqa: E402
import bakata_ops_ssm as ssm  # noqa: E402
from bakata_ops_targets import DESTINATIONS  # noqa: E402

SHA = "a" * 40
OTHER = "b" * 40
NODE = DESTINATIONS["production"].managed_instance
CMD = "12345678-1234-1234-1234-123456789abc"
OBSERVE_CMD = "22345678-1234-1234-1234-123456789abc"
PLUGIN = "wp-content/plugins/bakata-core/bakata-core.php"
RUNTIME = "e" * 64
OTHER_RUNTIME = "f" * 64
RECEIPT_SHA = "d" * 64
NOW = dt.datetime(2026, 12, 15, 12, 0, tzinfo=dt.timezone.utc)


class FakeClock:
    def __init__(self):
        self.value = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.value

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.value += seconds


def invocation(command_id, status, code=0, stdout="", stderr="", instance=NODE):
    return {"Command": {"CommandId": command_id, "InstanceId": instance,
                        "Status": status, "ResponseCode": code,
                        "StandardOutputContent": stdout,
                        "StandardErrorContent": stderr}}


class FakeSSM:
    """Scripted SSM fake: each command repeats its last response."""

    def __init__(self):
        self.responses = {}
        self.gets = []
        self.sends = []
        self.observe_command_id = OBSERVE_CMD

    def add(self, command_id, *rows):
        self.responses[command_id] = list(rows)

    def get_command_invocation(self, CommandId, InstanceId):
        self.gets.append((CommandId, InstanceId))
        rows = self.responses[CommandId]
        return rows.pop(0) if len(rows) > 1 else rows[0]

    def send_command(self, **kwargs):
        self.sends.append(kwargs)
        return {"Command": {"CommandId": self.observe_command_id}}


def pins():
    return {"sha": SHA, "target": "production", "ci_run": 5, "ci_attempt": 1,
            "publisher_run": 7, "publisher_attempt": 1, "artifact_id": 9,
            "github_digest": "sha256:" + "b" * 64}


def dispatch_receipt():
    return {"schema": "bakata-control-dispatch-receipt-v1", "state": "dispatched",
            "dispatched": True, "deployment_verified": False, "sha": SHA,
            "target": "production",
            "correlation_id": deploy.correlation_id(SHA, "production", 5, 1, 9),
            "command_id": CMD, "document": "Bakata-Prod-Deploy",
            "document_version": "2", "created": NOW.isoformat()}


def executor_stdout(runtime=RUNTIME):
    row = {"schema": "bakata-control-prod-receipt-v1", "runtime_digest": runtime,
           "observed_runtime_digest": runtime, "command_id": CMD}
    return json.dumps(row, sort_keys=True) + "\nworker-ok\n"


def publisher_stderr():
    row = {"schema": "bakata-control-receipt-publication-v1", "state": "verifying",
           "deployment_verified": False, "version_id": "receipt-v9",
           "receipt_sha256": RECEIPT_SHA,
           "correlation_id": deploy.correlation_id(SHA, "production", 5, 1, 9)}
    return json.dumps(row, sort_keys=True) + "\npublisher-noise\n"


def observe_stdout(runtime=RUNTIME):
    target = "/srv/bakata/releases/" + SHA + "-abc123"
    return "\n".join([
        "current_target=" + target,
        "runtime_manifest_sha256=" + runtime,
        "journal_state=succeeded",
        "journal_target=" + target,
        "journal_previous=/srv/bakata/releases/" + OTHER + "-prev",
        "plugin_0=" + "c" * 64,
        "grep_0=3",
    ]) + "\n"


class FakeCloseout:
    """Counts ledger appends like the existing dedupe: one per admission."""

    def __init__(self, journal_path=None):
        self.journal_path = journal_path
        self.calls = []
        self.journal_phases = []
        self.ledger = []
        self.appends = 0
        self.fail_first_with = None
        self.fail_mode = None

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        if self.journal_path is not None and Path(self.journal_path).exists():
            row = json.loads(Path(self.journal_path).read_text(encoding="utf-8"))
            self.journal_phases.append(row["phase"])
        if self.fail_mode == "ledger-ambiguous" and len(self.calls) == 1:
            self.ledger.append(kwargs["receipt_sha256"])
            self.appends += 1
        if self.fail_first_with is not None and len(self.calls) == 1:
            if isinstance(self.fail_first_with, BaseException):
                raise self.fail_first_with
            raise RuntimeError(self.fail_first_with)
        if kwargs["receipt_sha256"] in self.ledger:
            ledger_state = "deduplicated"
        else:
            self.ledger.append(kwargs["receipt_sha256"])
            self.appends += 1
            ledger_state = "appended"
        return {"schema": "bakata-control-dispatch-closeout-receipt-v1",
                "state": "closed", "deployment_verified": False,
                "correlation_id": kwargs["dispatch_receipt"]["correlation_id"],
                "generation": 1, "command_id": CMD,
                "receipt_version": kwargs["receipt_version"],
                "receipt_sha256": kwargs["receipt_sha256"],
                "admission_sha256": "9" * 64, "ledger_state": ledger_state}


class FollowTests(unittest.TestCase):
    def test_success_preserves_stdout_and_stderr_separately(self):
        fake = FakeSSM()
        fake.add(CMD, invocation(CMD, "InProgress"),
                 invocation(CMD, "Success", stdout="out\n", stderr="err\n"))
        clock = FakeClock()
        result = ssm.follow(fake, CMD, timeout_seconds=30, interval_seconds=5,
                            sleeper=clock.sleep, monotonic=clock.monotonic)
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(result["stdout"], "out\n")
        self.assertEqual(result["stderr"], "err\n")
        self.assertEqual(result["instance_id"], NODE)
        self.assertEqual(result["polls"], 2)
        self.assertEqual(fake.sends, [])

    def test_terminal_and_unknown_and_identity_states(self):
        for status, code, state in (("Failed", 1, "failed"),
                                    ("TimedOut", None, "failed"),
                                    ("Cancelled", None, "failed"),
                                    ("Success", 1, "failed"),
                                    ("Mystery", 0, "blocked")):
            fake = FakeSSM()
            fake.add(CMD, invocation(CMD, status, code=code if code is not None else 0))
            clock = FakeClock()
            result = ssm.follow(fake, CMD, timeout_seconds=10, interval_seconds=5,
                                sleeper=clock.sleep, monotonic=clock.monotonic)
            self.assertEqual(result["state"], state, status)
        fake = FakeSSM()
        fake.add(CMD, invocation(CMD, "Success", stdout="secret-out",
                                 instance="mi-other"))
        clock = FakeClock()
        result = ssm.follow(fake, CMD, timeout_seconds=10, interval_seconds=5,
                            sleeper=clock.sleep, monotonic=clock.monotonic)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["stdout"], "")

    def test_polling_caps_are_enforced(self):
        fake = FakeSSM()
        clock = FakeClock()
        for kwargs in ({"timeout_seconds": 1801}, {"timeout_seconds": 0},
                       {"interval_seconds": 0}, {"interval_seconds": 61}):
            with self.assertRaises(ValueError):
                ssm.follow(fake, CMD, sleeper=clock.sleep,
                           monotonic=clock.monotonic, **kwargs)
        with self.assertRaises(ValueError):
            ssm.follow(fake, "not-a-command", sleeper=clock.sleep,
                       monotonic=clock.monotonic)

    def test_client_exception_blocks_sanitized(self):
        class RaisingSSM:
            def get_command_invocation(self, CommandId, InstanceId):
                raise RuntimeError("secret token=abc123 owner_sub=xyz")

        clock = FakeClock()
        result = ssm.follow(RaisingSSM(), CMD, timeout_seconds=10,
                            interval_seconds=5, sleeper=clock.sleep,
                            monotonic=clock.monotonic)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["stdout"], "")
        self.assertEqual(result["stderr"], "")
        self.assertNotIn("abc123", json.dumps(result))
        self.assertNotIn("xyz", json.dumps(result))


class ObserveTests(unittest.TestCase):
    def test_observe_parses_fixed_output_and_sends_once(self):
        fake = FakeSSM()
        fake.add(OBSERVE_CMD, invocation(OBSERVE_CMD, "Success",
                                         stdout=observe_stdout()))
        clock = FakeClock()
        result = ssm.observe(
            fake, plugin_files=[PLUGIN],
            grep_checks=[(PLUGIN, "BAKATA_CORE_READY")],
            timeout_seconds=30, interval_seconds=5,
            sleeper=clock.sleep, monotonic=clock.monotonic)
        self.assertEqual(result["runtime_manifest_sha256"], RUNTIME)
        self.assertEqual(result["runtime_digest"], RUNTIME)
        self.assertEqual(result["current_sha"], SHA)
        self.assertEqual(result["journal"]["state"], "succeeded")
        self.assertEqual(result["plugin_sha256"], {PLUGIN: "c" * 64})
        self.assertEqual(result["grep_counts"][0]["count"], 3)
        self.assertEqual(len(fake.sends), 1)
        self.assertEqual(fake.sends[0]["DocumentName"], "AWS-RunShellScript")
        self.assertEqual(fake.sends[0]["InstanceIds"], [NODE])
        script = fake.sends[0]["Parameters"]["commands"][0]
        self.assertIn("readlink -f /srv/bakata/current", script)
        self.assertIn("\"$target/runtime-manifest.json\"", script)
        self.assertIn("/var/lib/bakata/production/release-journal.json", script)
        self.assertIn(PLUGIN, script)
        self.assertIn("grep -F -c", script)
        self.assertNotIn("find ", script)
        self.assertNotIn("find\t", script)

    def test_observe_rejects_non_allowlisted_paths_and_literals(self):
        fake = FakeSSM()
        clock = FakeClock()
        for path in ("../etc/passwd", "/srv/bakata/current/x.php",
                     "wp-content/plugins/other/x.php", "wp-content/foo.php",
                     "wp-content/plugins/bakata-core/../secret.php",
                     "wp-content/plugins/bakata-core\\x.php",
                     "wp-content/plugins/bakata-core//x.php",
                     "wp-content/plugins/bakata-core/" + "a" * 250 + ".php"):
            with self.assertRaises(ValueError, msg=path):
                ssm.observe(fake, plugin_files=[path], timeout_seconds=30,
                            interval_seconds=5, sleeper=clock.sleep,
                            monotonic=clock.monotonic)
        with self.assertRaises(ValueError):
            ssm.observe(fake, grep_checks=[(PLUGIN, "ready; rm -rf /")],
                        timeout_seconds=30, interval_seconds=5,
                        sleeper=clock.sleep, monotonic=clock.monotonic)
        self.assertEqual(fake.sends, [])

    def test_observe_duplicate_or_invalid_output_blocks(self):
        clock = FakeClock()
        dup = observe_stdout() + "current_target=/srv/bakata/releases/" + SHA + "-abc123\n"
        fake = FakeSSM()
        fake.add(OBSERVE_CMD, invocation(OBSERVE_CMD, "Success", stdout=dup))
        with self.assertRaisesRegex(ssm.Blocked, "observe-ambiguous-output"):
            ssm.observe(fake, timeout_seconds=30, interval_seconds=5,
                        sleeper=clock.sleep, monotonic=clock.monotonic)
        bad = observe_stdout().replace("runtime_manifest_sha256=" + RUNTIME,
                                       "runtime_manifest_sha256=zz")
        fake = FakeSSM()
        fake.add(OBSERVE_CMD, invocation(OBSERVE_CMD, "Success", stdout=bad))
        with self.assertRaisesRegex(ssm.Blocked, "observe-invalid-target-or-digest"):
            ssm.observe(fake, timeout_seconds=30, interval_seconds=5,
                        sleeper=clock.sleep, monotonic=clock.monotonic)

    def test_observe_incomplete_output_blocks(self):
        fake = FakeSSM()
        fake.add(OBSERVE_CMD, invocation(OBSERVE_CMD, "Success",
                                         stdout="current_target=x\n"))
        clock = FakeClock()
        with self.assertRaisesRegex(ssm.Blocked, "observe-incomplete-output"):
            ssm.observe(fake, timeout_seconds=30, interval_seconds=5,
                        sleeper=clock.sleep, monotonic=clock.monotonic)


class TransportPinTests(unittest.TestCase):
    def test_dispatch_ssm_client_is_pinned_to_one_attempt(self):
        session = Mock()
        session.client.return_value = "ssm-client"
        self.assertEqual(dispatch.ssm_client(session), "ssm-client")
        args, kwargs = session.client.call_args
        self.assertEqual(args, ("ssm",))
        self.assertEqual(kwargs["config"].retries, {"max_attempts": 1})
        session.client.assert_called_once()


class FollowAndCloseoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.journal = Path(self.tmp.name) / "operator-journal.json"
        self.clock = FakeClock()
        self.fake = FakeSSM()

    def tearDown(self):
        self.tmp.cleanup()

    def run_follow(self, closeout, *, timeout=30, reconcile_fn=None, **extra):
        kwargs = dict(
            pins=pins(), dispatch_receipt=dispatch_receipt(),
            journal_path=self.journal, ssm_client=self.fake,
            closeout_execute=closeout, timeout_seconds=timeout,
            interval_seconds=5, sleeper=self.clock.sleep,
            monotonic=self.clock.monotonic, now_fn=lambda: NOW,
            plugin_files=[PLUGIN],
            grep_checks=[(PLUGIN, "BAKATA_CORE_READY")],
            reconcile_fn=reconcile_fn)
        kwargs.update(extra)
        return deploy.follow_and_closeout(**kwargs)

    def queue_success(self, runtime=RUNTIME):
        self.fake.add(CMD, invocation(CMD, "InProgress"),
                      invocation(CMD, "Success", stdout=executor_stdout(runtime),
                                 stderr=publisher_stderr()))
        self.fake.add(OBSERVE_CMD,
                      invocation(OBSERVE_CMD, "Success",
                                 stdout=observe_stdout(runtime)))

    def test_full_success_follow_attest_closeout(self):
        self.queue_success()
        closeout = FakeCloseout(self.journal)
        result = self.run_follow(closeout, run_id=101, run_attempt=1)
        self.assertEqual(result["state"], "closed")
        self.assertEqual(result["stdout"], executor_stdout())
        self.assertEqual(result["stderr"], publisher_stderr())
        self.assertEqual(len(closeout.calls), 1)
        call = closeout.calls[0]
        self.assertEqual(call["runtime_digest"], RUNTIME)
        self.assertEqual(call["receipt_version"], "receipt-v9")
        self.assertEqual(call["receipt_sha256"], RECEIPT_SHA)
        self.assertEqual(call["pins"]["sha"], SHA)
        self.assertEqual(closeout.journal_phases, ["closeout-intent"])
        self.assertEqual(len(self.fake.sends), 1)
        text = self.journal.read_text(encoding="utf-8")
        row = json.loads(text)
        self.assertEqual(set(row), set(deploy.FOLLOW_JOURNAL_FIELDS))
        self.assertEqual(row["phase"], "closed")
        self.assertEqual(row["run_id"], 101)
        self.assertNotIn("AUTORIZO", text)
        self.assertNotIn("owner_sub", text)
        self.assertNotIn("worker-ok", text)
        self.assertNotIn("publisher-noise", text)

    def test_polling_timeout_blocks_resumably_without_closeout(self):
        self.fake.add(CMD, invocation(CMD, "InProgress"))
        closeout = FakeCloseout(self.journal)
        result = self.run_follow(closeout, timeout=10)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "follow-timeout")
        self.assertTrue(result["resumable"])
        self.assertEqual(closeout.calls, [])
        self.assertEqual(self.fake.sends, [])
        row = json.loads(self.journal.read_text(encoding="utf-8"))
        self.assertEqual(row["phase"], "blocked")
        self.assertTrue(row["resumable"])

    def test_digest_divergence_never_calls_closeout(self):
        self.queue_success(runtime=RUNTIME)
        # Attestation disagrees with the executor receipt digest.
        self.fake.add(OBSERVE_CMD,
                      invocation(OBSERVE_CMD, "Success",
                                 stdout=observe_stdout(OTHER_RUNTIME)))
        closeout = FakeCloseout(self.journal)
        result = self.run_follow(closeout)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "digest-divergence")
        self.assertEqual(closeout.calls, [])
        row = json.loads(self.journal.read_text(encoding="utf-8"))
        self.assertEqual(row["runtime_digest"], OTHER_RUNTIME)

    def test_admitted_closeout_with_pending_ledger_dedupes_on_resume(self):
        self.queue_success()
        closeout = FakeCloseout(self.journal)
        closeout.fail_first_with = ssm.Blocked("ledger-reconciliation-required")
        closeout.fail_mode = "ledger-ambiguous"
        first = self.run_follow(closeout)
        self.assertEqual(first["state"], "blocked")
        self.assertEqual(first["reason"], "ledger-reconciliation-required")
        self.assertTrue(first["resumable"])
        self.assertEqual(closeout.appends, 1)
        self.assertEqual(len(self.fake.sends), 1)
        closeout.fail_first_with = None
        match = [{"correlation_id": dispatch_receipt()["correlation_id"],
                  "command_id": CMD, "receipt_sha256": RECEIPT_SHA}]
        second = self.run_follow(closeout, reconcile_fn=lambda: match)
        self.assertEqual(second["state"], "closed")
        self.assertEqual(second["ledger_state"], "deduplicated")
        self.assertEqual(len(closeout.calls), 2)
        self.assertEqual(closeout.calls[0]["runtime_digest"],
                         closeout.calls[1]["runtime_digest"])
        self.assertEqual(closeout.appends, 1)
        self.assertEqual(len(closeout.ledger), 1)
        # The attestation is reused from the journal: no second observe send.
        self.assertEqual(len(self.fake.sends), 1)

    def test_cas_conflict_blocks_resumably_then_resume_closes(self):
        self.queue_success()
        closeout = FakeCloseout(self.journal)
        closeout.fail_first_with = ssm.Blocked("closeout-conflict")
        first = self.run_follow(closeout)
        self.assertEqual(first["state"], "blocked")
        self.assertEqual(first["reason"], "closeout-conflict")
        self.assertTrue(first["resumable"])
        row = json.loads(self.journal.read_text(encoding="utf-8"))
        self.assertEqual(row["phase"], "blocked")
        closeout.fail_first_with = None
        match = [{"correlation_id": dispatch_receipt()["correlation_id"],
                  "command_id": CMD}]
        second = self.run_follow(closeout, reconcile_fn=lambda: match)
        self.assertEqual(second["state"], "closed")

    def test_resume_zero_or_multiple_matches_blocks_without_acting(self):
        self.fake.add(CMD, invocation(CMD, "InProgress"))
        closeout = FakeCloseout(self.journal)
        first = self.run_follow(closeout, timeout=5)
        self.assertEqual(first["reason"], "follow-timeout")
        gets = len(self.fake.gets)
        absent = self.run_follow(closeout, reconcile_fn=lambda: [])
        self.assertEqual(absent["state"], "blocked")
        self.assertEqual(absent["reason"], "resume-observation-absent")
        ambiguous = self.run_follow(closeout, reconcile_fn=lambda: [
            {"correlation_id": dispatch_receipt()["correlation_id"],
             "command_id": CMD, "receipt_sha256": "1" * 64},
            {"correlation_id": dispatch_receipt()["correlation_id"],
             "command_id": CMD, "receipt_sha256": "2" * 64}])
        self.assertEqual(ambiguous["state"], "blocked")
        self.assertEqual(ambiguous["reason"], "resume-observation-ambiguous")
        self.assertEqual(closeout.calls, [])
        self.assertEqual(self.fake.sends, [])
        self.assertEqual(len(self.fake.gets), gets)

    def test_resume_without_observation_source_blocks_without_closeout(self):
        self.fake.add(CMD, invocation(CMD, "InProgress"))
        closeout = FakeCloseout(self.journal)
        first = self.run_follow(closeout, timeout=5)
        self.assertEqual(first["reason"], "follow-timeout")
        row = json.loads(self.journal.read_text(encoding="utf-8"))
        deploy.write_follow_journal(
            self.journal,
            deploy._journal_update(row, NOW.isoformat(), phase="closeout-intent"))
        gets = len(self.fake.gets)
        second = self.run_follow(closeout)
        self.assertEqual(second["state"], "blocked")
        self.assertEqual(second["reason"], "resume-observation-unavailable")
        self.assertEqual(closeout.calls, [])
        self.assertEqual(len(self.fake.gets), gets)

    def test_conclusive_malformed_candidates_block(self):
        existing = {"correlation_id": dispatch_receipt()["correlation_id"],
                    "command_id": CMD}
        self.assertEqual(
            deploy._conclusive_reason([{}], existing, None, None),
            "resume-observation-absent")
        self.assertEqual(
            deploy._conclusive_reason(
                [{"correlation_id": existing["correlation_id"]}],
                existing, None, None),
            "resume-observation-absent")

    def test_blocked_tag_sanitizes_messages_and_type_names(self):
        tag = deploy._blocked_tag(ValueError("secret token=abc123 owner_sub=xyz"))
        self.assertNotIn("abc123", tag)
        self.assertNotIn("xyz", tag)
        self.assertRegex(tag, r"^[a-z0-9]+(-[a-z0-9]+)*$")
        exc = RuntimeError("boom")
        exc.response = {"Error": {"Code": "PreconditionFailed"}}
        self.assertEqual(deploy._blocked_tag(exc), "preconditionfailed")

    def test_journal_extra_field_rejected(self):
        self.fake.add(CMD, invocation(CMD, "InProgress"))
        self.run_follow(FakeCloseout(self.journal), timeout=5)
        row = json.loads(self.journal.read_text(encoding="utf-8"))
        with self.assertRaises(ValueError):
            deploy.validate_follow_journal(dict(row, extra="x"))

    def test_publication_ambiguous_correlation_rejected(self):
        row1 = {"schema": "bakata-control-receipt-publication-v1",
                "version_id": "receipt-v9", "receipt_sha256": RECEIPT_SHA,
                "correlation_id": dispatch_receipt()["correlation_id"]}
        row2 = dict(row1, correlation_id="f" * 64)
        follow_result = {"stderr": json.dumps(row1) + "\n" + json.dumps(row2) + "\n",
                         "stdout": ""}
        version, sha, correlation, reason = deploy._extract_publication(follow_result)
        self.assertEqual((version, sha, correlation), (None, None, None))
        self.assertEqual(reason, "receipt-observation-ambiguous")

    def test_output_collision_rejected_and_private_write(self):
        with self.assertRaises(ValueError):
            deploy._reject_output_collision(self.journal, [self.journal])
        out = Path(self.tmp.name) / "summary.json"
        deploy._write_operator_output(out, {"state": "closed"})
        self.assertEqual(json.loads(out.read_text(encoding="utf-8")),
                         {"state": "closed"})


if __name__ == "__main__":
    unittest.main()
