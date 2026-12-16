import datetime as dt
import hashlib
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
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

    def test_document_identity_is_returned_only_when_well_formed(self):
        clock = FakeClock()
        fake = FakeSSM()
        row = invocation(CMD, "Success")
        row["Command"].update(DocumentName="Bakata-Prod-Deploy",
                              DocumentVersion="2", PluginName="installProdRelease")
        fake.add(CMD, row)
        result = ssm.follow(fake, CMD, timeout_seconds=30, interval_seconds=5,
                            sleeper=clock.sleep, monotonic=clock.monotonic)
        self.assertEqual((result["document"], result["document_version"],
                          result["plugin_name"]),
                         ("Bakata-Prod-Deploy", "2", "installProdRelease"))
        for key, field in (("DocumentName", "document"),
                           ("DocumentVersion", "document_version"),
                           ("PluginName", "plugin_name")):
            with self.subTest(key=key):
                clock = FakeClock()
                fake = FakeSSM()
                row = invocation(CMD, "Success")
                row["Command"][key] = "x" * 65
                fake.add(CMD, row)
                result = ssm.follow(fake, CMD, timeout_seconds=30,
                                    interval_seconds=5, sleeper=clock.sleep,
                                    monotonic=clock.monotonic)
                self.assertIsNone(result[field])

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
        self.assertTrue(result["identity_mismatch"])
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
    def test_ssm_client_is_pinned_to_one_attempt(self):
        session = Mock()
        session.client.return_value = "ssm-client"
        self.assertEqual(ssm.ssm_client(session), "ssm-client")
        args, kwargs = session.client.call_args
        self.assertEqual(args, ("ssm",))
        self.assertEqual(kwargs["retries"] if "retries" in kwargs else
                         kwargs["config"].retries,
                         {"total_max_attempts": 1, "mode": "standard"})
        session.client.assert_called_once()

    def test_dispatch_ssm_client_is_pinned_to_one_attempt(self):
        session = Mock()
        session.client.return_value = "ssm-client"
        self.assertEqual(dispatch.ssm_client(session), "ssm-client")
        args, kwargs = session.client.call_args
        self.assertEqual(args, ("ssm",))
        self.assertEqual(kwargs["config"].retries,
                         {"total_max_attempts": 1, "mode": "standard"})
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


BPR_RUN, BPR_ATTEMPT, ARTIFACT_ID = 7, 1, 9
ART_DIGEST = "sha256:" + "b" * 64
ZIP_SHA = "c" * 64
STAGED = RUNTIME
RELEASE = SHA + "-" + STAGED


def bpr_candidate(**overrides):
    row = {"bpr_run": BPR_RUN, "bpr_attempt": BPR_ATTEMPT,
           "artifact_id": ARTIFACT_ID, "artifact_digest": ART_DIGEST,
           "zip_sha256": ZIP_SHA, "source_commit": SHA,
           "artifact_name": f"bpr-release-{SHA}-{BPR_RUN}-{BPR_ATTEMPT}"}
    row.update(overrides)
    return row


def bpr_fields():
    return {"bpr_run": BPR_RUN, "bpr_attempt": BPR_ATTEMPT,
            "publisher_run": BPR_RUN, "publisher_attempt": BPR_ATTEMPT,
            "artifact_id": ARTIFACT_ID, "artifact_digest": ART_DIGEST,
            "github_digest": ART_DIGEST, "zip_sha256": ZIP_SHA}


def chain_row(phase="bpr-intent", **overrides):
    row = {"schema": deploy.FOLLOW_JOURNAL_SCHEMA, "phase": phase,
           "resumable": True, "blocked_reason": None, "sha": SHA,
           "correlation_id": None, "command_id": None, "ci_run": None,
           "ci_attempt": None, "publisher_run": None, "publisher_attempt": None,
           "artifact_id": None, "github_digest": None, "run_id": None,
           "run_attempt": None, "receipt_version": None,
           "receipt_sha256": None, "runtime_digest": None, "bpr_run": None,
           "bpr_attempt": None, "artifact_digest": None, "zip_sha256": None,
           "release_name": None, "staged_runtime_digest": None,
           "created_at": NOW.isoformat(), "updated_at": NOW.isoformat(),
           "deployment_verified": False}
    row.update(overrides)
    return row


class FakeBPR:
    def __init__(self, journal_path=None):
        self.journal_path = journal_path
        self.dispatch_calls = 0
        self.observe_calls = []
        self.observe_result = None
        self.dispatch_phases = []
        self.candidate = None

    def dispatch(self, *, sha):
        self.dispatch_calls += 1
        if self.journal_path is not None and Path(self.journal_path).exists():
            self.dispatch_phases.append(json.loads(
                Path(self.journal_path).read_text(encoding="utf-8"))["phase"])
        return self.candidate if self.candidate is not None else bpr_candidate()

    def observe(self, *, sha, bpr_run, bpr_attempt):
        self.observe_calls.append((sha, bpr_run, bpr_attempt))
        return self.observe_result


class FakeStaging:
    def __init__(self, journal_path=None):
        self.journal_path = journal_path
        self.calls = 0
        self.observe_calls = 0
        self.observe_result = None
        self.phases = []

    def stage(self, *, sha, zip_sha256, artifact_digest, artifact_id):
        self.calls += 1
        if self.journal_path is not None and Path(self.journal_path).exists():
            self.phases.append(json.loads(
                Path(self.journal_path).read_text(encoding="utf-8"))["phase"])
        return {"release_name": RELEASE, "runtime_sha256": STAGED,
                "bpr_artifact_sha256": ZIP_SHA}

    def observe(self, **kwargs):
        self.observe_calls += 1
        return self.observe_result


class FakeVerify:
    def __init__(self, digest=STAGED):
        self.calls = 0
        self.digest = digest

    def __call__(self, **kwargs):
        self.calls += 1
        return {"manifest_sha256": self.digest, "source_commit": SHA}


class FakePolicy:
    def __init__(self, value=None, repin_works=True):
        self.value = value
        self.repin_works = repin_works
        self.reads = 0
        self.repins = []

    def read(self):
        self.reads += 1
        return self.value

    def repin(self, *, staged_runtime_digest, release_name):
        self.repins.append((staged_runtime_digest, release_name))
        if self.repin_works:
            self.value = staged_runtime_digest


class ChainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.journal = Path(self.tmp.name) / "chain-journal.json"
        self.bpr = FakeBPR(self.journal)
        self.staging = FakeStaging(self.journal)
        self.verify = FakeVerify()
        self.policy = FakePolicy()

    def tearDown(self):
        self.tmp.cleanup()

    def run_chain(self, **extra):
        kwargs = dict(sha=SHA, journal_path=self.journal, execute_chain=True,
                      bpr_dispatch=self.bpr.dispatch,
                      bpr_observe=self.bpr.observe,
                      staging=self.staging.stage,
                      staging_observe=self.staging.observe,
                      staging_verify=self.verify,
                      policy_read=self.policy.read,
                      policy_repin=self.policy.repin, now_fn=lambda: NOW)
        kwargs.update(extra)
        return deploy.run_cd_chain(**kwargs)

    def test_dry_run_prints_plan_without_effects_or_journal(self):
        result = self.run_chain(execute_chain=False)
        self.assertEqual(result["state"], "dry-run")
        self.assertEqual(result["phase"], "bpr-intent")
        self.assertFalse(self.journal.exists())
        self.assertEqual(self.bpr.dispatch_calls, 0)
        self.assertEqual(self.bpr.observe_calls, [])
        self.assertEqual(self.staging.calls, 0)
        self.assertEqual(self.verify.calls, 0)
        self.assertEqual(self.policy.repins, [])
        plan = result["plan"]
        self.assertEqual(plan["bpr_dispatch_command"][:3],
                         ["gh", "workflow", "run"])
        self.assertIn("source_commit=" + SHA, plan["bpr_dispatch_command"])
        self.assertIn("ops-deploy.yml", " ".join(result["dispatch_command"]))

    def test_full_chain_to_ready_to_dispatch(self):
        result = self.run_chain()
        self.assertEqual(result["state"], "ready-to-dispatch")
        self.assertEqual(result["phase"], "ready-to-dispatch")
        self.assertEqual(self.bpr.dispatch_calls, 1)
        self.assertEqual(self.bpr.dispatch_phases, ["bpr-intent"])
        self.assertEqual(self.staging.calls, 1)
        self.assertEqual(self.staging.phases, ["staging-intent"])
        self.assertGreaterEqual(self.verify.calls, 1)
        self.assertEqual(self.policy.repins, [(STAGED, RELEASE)])
        command = result["dispatch_command"]
        joined = " ".join(command)
        self.assertIn("ops-deploy.yml", joined)
        self.assertIn(f"publisher_run={BPR_RUN}", joined)
        self.assertIn(f"publisher_attempt={BPR_ATTEMPT}", joined)
        self.assertIn(f"expected_artifact_id={ARTIFACT_ID}", joined)
        self.assertIn(f"expected_github_digest={ART_DIGEST}", joined)
        self.assertIn("dispatch=false", joined)
        self.assertNotIn("AUTORIZO DESPLEGAR", joined)
        text = self.journal.read_text(encoding="utf-8")
        row = json.loads(text)
        self.assertEqual(set(row), set(deploy.FOLLOW_JOURNAL_FIELDS))
        self.assertEqual(row["phase"], "ready-to-dispatch")
        self.assertEqual(row["bpr_run"], BPR_RUN)
        self.assertEqual(row["artifact_digest"], ART_DIGEST)
        self.assertEqual(row["zip_sha256"], ZIP_SHA)
        self.assertEqual(row["release_name"], RELEASE)
        self.assertEqual(row["staged_runtime_digest"], STAGED)
        self.assertNotIn("AUTORIZO", text)
        self.assertNotIn("owner_sub", text)

    def test_crash_after_bpr_intent_adopts_run_without_redispatch(self):
        deploy.write_follow_journal(self.journal, chain_row(
            bpr_run=BPR_RUN, bpr_attempt=BPR_ATTEMPT))
        self.bpr.observe_result = bpr_candidate()
        result = self.run_chain()
        self.assertEqual(result["state"], "ready-to-dispatch")
        self.assertEqual(self.bpr.dispatch_calls, 0)
        self.assertEqual(self.bpr.observe_calls, [(SHA, BPR_RUN, BPR_ATTEMPT)])
        self.assertEqual(self.staging.calls, 1)

    def test_bpr_observe_zero_or_multiple_blocks_without_dispatch(self):
        deploy.write_follow_journal(self.journal, chain_row(
            bpr_run=BPR_RUN, bpr_attempt=BPR_ATTEMPT))
        self.bpr.observe_result = []
        absent = self.run_chain()
        self.assertEqual(absent["state"], "blocked")
        self.assertEqual(absent["reason"], "resume-observation-absent")
        self.assertEqual(self.bpr.dispatch_calls, 0)
        deploy.write_follow_journal(self.journal, chain_row(
            bpr_run=BPR_RUN, bpr_attempt=BPR_ATTEMPT))
        self.bpr.observe_result = [bpr_candidate(),
                                   bpr_candidate(artifact_id=10)]
        ambiguous = self.run_chain()
        self.assertEqual(ambiguous["state"], "blocked")
        self.assertEqual(ambiguous["reason"], "bpr-observation-ambiguous")
        self.assertEqual(self.bpr.dispatch_calls, 0)
        self.assertEqual(self.staging.calls, 0)

    def test_crash_after_staging_intent_completes_only_repin(self):
        deploy.write_follow_journal(self.journal, chain_row(
            phase="staging-intent", **bpr_fields()))
        self.staging.observe_result = {"release_name": RELEASE,
                                       "staged_runtime_digest": STAGED}
        self.policy.value = "0" * 64
        result = self.run_chain()
        self.assertEqual(result["state"], "ready-to-dispatch")
        self.assertEqual(self.bpr.dispatch_calls, 0)
        self.assertEqual(self.bpr.observe_calls, [])
        self.assertEqual(self.staging.calls, 0)
        self.assertGreaterEqual(self.verify.calls, 1)
        self.assertEqual(self.policy.repins, [(STAGED, RELEASE)])

    def test_artifact_digest_divergence_blocks_before_staging(self):
        result = self.run_chain(expected_zip_sha256="f" * 64)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "artifact-digest-divergence")
        self.assertEqual(self.staging.calls, 0)
        row = json.loads(self.journal.read_text(encoding="utf-8"))
        self.assertEqual(row["phase"], "blocked")
        self.assertIsNone(row["zip_sha256"])

    def test_policy_readback_divergence_blocks(self):
        self.policy = FakePolicy(value="1" * 64, repin_works=False)
        result = self.run_chain()
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "staging-policy-divergence")
        self.assertEqual(self.staging.calls, 1)
        row = json.loads(self.journal.read_text(encoding="utf-8"))
        self.assertEqual(row["phase"], "blocked")
        self.assertEqual(row["staged_runtime_digest"], STAGED)

    def test_repeated_resume_at_ready_dedupes_effects(self):
        first = self.run_chain()
        self.assertEqual(first["state"], "ready-to-dispatch")
        snapshot = (self.bpr.dispatch_calls, len(self.bpr.observe_calls),
                    self.staging.calls, self.staging.observe_calls,
                    self.verify.calls, self.policy.reads,
                    list(self.policy.repins),
                    self.journal.read_text(encoding="utf-8"))
        for _ in range(2):
            again = self.run_chain()
            self.assertEqual(again["state"], "ready-to-dispatch")
            self.assertEqual(again["dispatch_command"],
                             first["dispatch_command"])
        current = (self.bpr.dispatch_calls, len(self.bpr.observe_calls),
                   self.staging.calls, self.staging.observe_calls,
                   self.verify.calls, self.policy.reads,
                   list(self.policy.repins),
                   self.journal.read_text(encoding="utf-8"))
        self.assertEqual(current, snapshot)

    def test_journal_extra_field_rejected(self):
        row = chain_row()
        row["extra"] = "x"
        self.journal.write_text(json.dumps(row), encoding="utf-8")
        result = self.run_chain()
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "journal-invalid")
        self.assertEqual(self.bpr.dispatch_calls, 0)
        with self.assertRaises(ValueError):
            deploy.validate_follow_journal(row)

    def test_cli_chain_dry_run_and_execute_requires_staging_inputs(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = deploy.main(["--chain", "--source", SHA,
                                "--journal", str(self.journal)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["state"], "dry-run")
        self.assertFalse(self.journal.exists())
        out = io.StringIO()
        with redirect_stdout(out):
            code = deploy.main(["--chain", "--execute-chain", "--source", SHA,
                                "--journal", str(self.journal)])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out.getvalue())["reason"],
                         "staging-inputs-required")
        self.assertFalse(self.journal.exists())

    def test_gh_bpr_observe_parsing_with_fake_runner(self):
        download = Path(self.tmp.name) / "bpr-download"
        inner = b"inner-zip-bytes"
        inner_sha = hashlib.sha256(inner).hexdigest()
        runs = [{"databaseId": BPR_RUN, "attempt": BPR_ATTEMPT,
                 "displayTitle": "BPR release artifact " + SHA,
                 "status": "completed", "conclusion": "success"}]
        artifacts = {"artifacts": [{
            "id": ARTIFACT_ID, "digest": ART_DIGEST, "expired": False,
            "size_in_bytes": 12345, "workflow_run": {"id": BPR_RUN},
            "name": f"bpr-release-{SHA}-{BPR_RUN}-{BPR_ATTEMPT}"}]}

        def runner(argv, capture_output=True, text=True, timeout=120,
                   check=False):
            class Done:
                returncode = 0
                stdout = ""
            done = Done()
            if "download" in argv:
                download.mkdir(parents=True, exist_ok=True)
                (download / "bakata-release.zip").write_bytes(inner)
                (download / "provenance.json").write_text(json.dumps({
                    "source_commit": SHA,
                    "builder": {"run_id": BPR_RUN,
                                "run_attempt": BPR_ATTEMPT},
                    "artifact": {"sha256": inner_sha}}), encoding="utf-8")
            elif "api" in argv:
                done.stdout = json.dumps(artifacts)
            else:
                done.stdout = json.dumps(runs)
            return done

        result = deploy._gh_bpr_observe(sha=SHA, runner=runner,
                                        download_dir=download)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["zip_sha256"], inner_sha)
        self.assertEqual(result[0]["artifact_id"], ARTIFACT_ID)
        self.assertEqual(result[0]["artifact_digest"], ART_DIGEST)

    def test_legacy_pr2_journal_fills_chain_fields_null(self):
        legacy = {key: value for key, value in chain_row(
            phase="following", correlation_id="a" * 64, command_id=CMD,
            ci_run=5, ci_attempt=1, publisher_run=BPR_RUN,
            publisher_attempt=BPR_ATTEMPT, artifact_id=ARTIFACT_ID,
            github_digest=ART_DIGEST).items()
            if key not in deploy._CHAIN_JOURNAL_FIELDS}
        clean = deploy.validate_follow_journal(legacy)
        self.assertEqual(set(clean), set(deploy.FOLLOW_JOURNAL_FIELDS))
        for key in deploy._CHAIN_JOURNAL_FIELDS:
            self.assertIsNone(clean[key])

    def test_chain_refuses_journal_already_in_follow(self):
        deploy.write_follow_journal(self.journal, chain_row(
            phase="following", correlation_id="a" * 64, command_id=CMD,
            ci_run=5, ci_attempt=1, publisher_run=BPR_RUN,
            publisher_attempt=BPR_ATTEMPT, artifact_id=ARTIFACT_ID,
            github_digest=ART_DIGEST))
        before = self.journal.read_text(encoding="utf-8")
        result = self.run_chain()
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "follow-already-started")
        self.assertEqual(self.bpr.dispatch_calls, 0)
        self.assertEqual(self.journal.read_text(encoding="utf-8"), before)

    def test_follow_continues_from_ready_chain_journal(self):
        ready = self.run_chain()
        self.assertEqual(ready["state"], "ready-to-dispatch")
        fake = FakeSSM()
        fake.add(CMD, invocation(CMD, "InProgress"),
                 invocation(CMD, "Success", stdout=executor_stdout(STAGED),
                            stderr=publisher_stderr()))
        fake.add(OBSERVE_CMD,
                 invocation(OBSERVE_CMD, "Success",
                            stdout=observe_stdout(STAGED)))
        closeout = FakeCloseout(self.journal)
        clock = FakeClock()
        result = deploy.follow_and_closeout(
            pins=pins(), dispatch_receipt=dispatch_receipt(),
            journal_path=self.journal, ssm_client=fake,
            closeout_execute=closeout, timeout_seconds=30,
            interval_seconds=5, sleeper=clock.sleep,
            monotonic=clock.monotonic, now_fn=lambda: NOW,
            plugin_files=[PLUGIN],
            grep_checks=[(PLUGIN, "BAKATA_CORE_READY")])
        self.assertEqual(result["state"], "closed")
        self.assertEqual(len(closeout.calls), 1)
        self.assertEqual(result["release_name"], RELEASE)
        self.assertEqual(result["staged_runtime_digest"], STAGED)
        self.assertEqual(result["zip_sha256"], ZIP_SHA)
        row = json.loads(self.journal.read_text(encoding="utf-8"))
        self.assertEqual(row["phase"], "closed")
        self.assertEqual(row["release_name"], RELEASE)
        self.assertEqual(row["staged_runtime_digest"], STAGED)
        self.assertEqual(len(fake.sends), 1)

    def test_identity_mismatch_never_rewrites_follow_journals(self):
        follow_fields = dict(correlation_id="a" * 64, command_id=CMD, ci_run=5,
                             ci_attempt=1, **bpr_fields())
        cases = []
        for phase in ("following", "attesting", "closeout-intent"):
            cases.append(chain_row(phase=phase, **follow_fields))
        cases.append(chain_row(
            phase="closed", receipt_version="receipt-v9",
            receipt_sha256=RECEIPT_SHA, runtime_digest=STAGED, **follow_fields))
        cases.append(chain_row(
            phase="blocked", blocked_reason="follow-timeout", **follow_fields))
        for row in cases:
            deploy.write_follow_journal(self.journal, row)
            before = self.journal.read_text(encoding="utf-8")
            result = self.run_chain(sha=OTHER)
            self.assertEqual(result["state"], "blocked")
            self.assertEqual(result["reason"], "identity-mismatch")
            self.assertEqual(result["phase"], row["phase"])
            self.assertEqual(self.journal.read_text(encoding="utf-8"), before)
            self.assertEqual(self.bpr.dispatch_calls, 0)

    def test_resume_from_blocked_persists_staging_intent_first(self):
        deploy.write_follow_journal(self.journal, chain_row(
            phase="blocked", blocked_reason="staging-unavailable",
            **bpr_fields()))
        result = self.run_chain()
        self.assertEqual(result["state"], "ready-to-dispatch")
        self.assertEqual(self.staging.phases, ["staging-intent"])

    def test_verify_divergence_blocks(self):
        self.verify = FakeVerify(digest="0" * 64)
        result = self.run_chain()
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "staging-verify-divergence")
        self.assertEqual(self.policy.repins, [])

    def test_staging_zip_divergence_blocks(self):
        self.staging.stage = lambda **kwargs: {
            "release_name": RELEASE, "runtime_sha256": STAGED,
            "bpr_artifact_sha256": "f" * 64}
        result = self.run_chain()
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "artifact-digest-divergence")

    def test_policy_already_repinned_skips_second_repin(self):
        deploy.write_follow_journal(self.journal, chain_row(
            phase="staging-result", release_name=RELEASE,
            staged_runtime_digest=STAGED, **bpr_fields()))
        self.staging.observe_result = {"release_name": RELEASE,
                                       "staged_runtime_digest": STAGED}
        self.policy.value = STAGED
        result = self.run_chain()
        self.assertEqual(result["state"], "ready-to-dispatch")
        self.assertEqual(self.staging.calls, 0)
        self.assertEqual(self.policy.repins, [])

    def test_adoption_by_source_search_without_saved_run(self):
        deploy.write_follow_journal(self.journal, chain_row())
        self.bpr.observe_result = bpr_candidate()
        result = self.run_chain()
        self.assertEqual(result["state"], "ready-to-dispatch")
        self.assertEqual(self.bpr.dispatch_calls, 0)
        self.assertEqual(self.bpr.observe_calls, [(SHA, None, None)])

    def test_policy_file_malformed_blocks_without_overwrite(self):
        policy_path = Path(self.tmp.name) / "policy.json"
        policy_path.write_text("{not json", encoding="utf-8")
        before = policy_path.read_bytes()
        result = self.run_chain(
            policy_read=lambda: deploy._policy_file_read(policy_path),
            policy_repin=lambda **kwargs: self.policy.repin(**kwargs))
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "staging-policy-invalid")
        self.assertEqual(policy_path.read_bytes(), before)
        self.assertIsNone(deploy._policy_file_read(
            Path(self.tmp.name) / "absent-policy.json"))
        self.assertEqual(deploy._policy_file_read(policy_path),
                         "__policy_invalid__")

    def test_execute_chain_requires_download_dir_and_rejects_collisions(self):
        base_args = ["--chain", "--execute-chain", "--source", SHA,
                     "--journal", str(self.journal),
                     "--previous", str(Path(self.tmp.name) / "prev"),
                     "--previous-digest", "a" * 64,
                     "--artifact-zip", str(Path(self.tmp.name) / "a.zip"),
                     "--stage-root", str(Path(self.tmp.name) / "stage")]
        out = io.StringIO()
        with redirect_stdout(out):
            code = deploy.main(base_args)
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out.getvalue())["reason"],
                         "staging-inputs-required")
        self.assertFalse(self.journal.exists())
        out = io.StringIO()
        with redirect_stdout(out):
            code = deploy.main(base_args + [
                "--bpr-download-dir", str(Path(self.tmp.name) / "dl"),
                "--policy-file", str(self.journal)])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out.getvalue())["reason"],
                         "output-collides-state")
        self.assertFalse(self.journal.exists())


if __name__ == "__main__":
    unittest.main()
