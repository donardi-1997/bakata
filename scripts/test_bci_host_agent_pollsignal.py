"""Offline tests: poll-signal mode, own credential helper, SSM-free sandbox.

No AWS, no network, no real host, no ``/root/.aws`` access. S3 is a fake
in-memory store, the credential signer is a fake script/runner driven by a
provisioned temp config, and directory fsync uses injected doubles. The
two-UID variant only runs on POSIX root (WSL/sandbox); elsewhere it skips
honestly and never claims a POSIX pass.
"""
import base64
import configparser
import contextlib
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/host-agent"))

import host_agent_credentials as creds  # noqa: E402
import host_agent_cli as cli  # noqa: E402
import host_agent_envelope as envelope  # noqa: E402
import host_agent_identity as identity  # noqa: E402
import host_agent_observe as observe  # noqa: E402
import host_agent_poll_signal as poll_signal  # noqa: E402
import host_agent_receipt as receipt  # noqa: E402
import host_agent_runtime as runtime  # noqa: E402
import host_agent_session_policy as session_policy  # noqa: E402
import host_agent_slot as slot  # noqa: E402
import host_agent_ssm_meter as meter  # noqa: E402
import host_agent_state as state  # noqa: E402
import host_agent_claim as claim  # noqa: E402

NOW = dt.datetime(2026, 12, 16, 12, 0, tzinfo=dt.timezone.utc)
HOST = "bakata-prod-4gb"
OWNER = "12345678-1234-1234-1234-123456789abc"
OP = "a" * 64
OTHER_OP = "d" * 64
NONCE = "b" * 64
APPROVAL_SHA = "c" * 64
AGENT_DIR = ROOT / "infra/host-agent"


class FakeError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.puts = []
        self.gets = []
        self._counter = 0

    def put_object(self, **kwargs):
        self.puts.append(dict(kwargs))
        key = kwargs["Key"]
        if kwargs.get("IfNoneMatch") == "*" and key in self.objects:
            raise FakeError("PreconditionFailed")
        body = kwargs["Body"]
        if isinstance(body, str):
            body = body.encode()
        body = bytes(body)
        self._counter += 1
        record = {
            "Body": body, "VersionId": "version-%04d" % self._counter,
            "ETag": '"' + hashlib.md5(body).hexdigest() + '"',
            "ChecksumSHA256": base64.b64encode(
                hashlib.sha256(body).digest()).decode(),
            "ServerSideEncryption": kwargs.get("ServerSideEncryption"),
            "ContentType": kwargs.get("ContentType"),
        }
        self.objects.setdefault(key, []).append(record)
        return {name: record[name] for name in (
            "VersionId", "ETag", "ChecksumSHA256", "ServerSideEncryption")}

    def get_object(self, **kwargs):
        self.gets.append(dict(kwargs))
        versions = self.objects.get(kwargs["Key"], [])
        if kwargs.get("VersionId") is not None:
            versions = [row for row in versions
                        if row["VersionId"] == kwargs["VersionId"]]
        if not versions:
            raise FakeError("NoSuchKey")
        record = versions[-1]
        return {
            "Body": io.BytesIO(record["Body"]),
            "ContentLength": len(record["Body"]),
            "VersionId": record["VersionId"], "ETag": record["ETag"],
            "ChecksumSHA256": record["ChecksumSHA256"],
            "ServerSideEncryption": record["ServerSideEncryption"],
            "ContentType": record["ContentType"],
        }

    def put_raw(self, key, body, **extra):
        return self.put_object(
            Bucket=slot.BUCKET, Key=key, Body=body,
            ContentType="application/json", ServerSideEncryption="AES256",
            ChecksumAlgorithm="SHA256", **extra)


class NullHandle:
    def release(self):
        pass


class FakeClock:
    def __init__(self, start=NOW):
        self.wall = start
        self.mono = 1000.0

    def now(self):
        return self.wall

    def monotonic(self):
        return self.mono


def make_local(root):
    return state.LocalState(
        root, lock_factory=lambda path: NullHandle(),
        fsync_dir=lambda path: None)


def operation(*, sequence=1, operation_id=OP):
    params = {"profile": "host-health"}
    return {
        "schema": envelope.SCHEMA,
        "operation_id": operation_id,
        "nonce": NONCE,
        "host_id": HOST,
        "host_epoch": 1,
        "sequence": sequence,
        "type": "observe",
        "parameters": params,
        "parameters_sha256": hashlib.sha256(
            envelope.canonical(params)).hexdigest(),
        "not_before": NOW.isoformat(),
        "claim_before": (NOW + dt.timedelta(minutes=15)).isoformat(),
        "approval": {"version_id": "approval-v1", "sha256": APPROVAL_SHA},
    }


def approval_for(op, owner=OWNER):
    return {
        "schema": envelope.APPROVAL_SCHEMA,
        "operation_id": op["operation_id"],
        "type": op["type"],
        "parameters_sha256": op["parameters_sha256"],
        "host_id": op["host_id"],
        "host_epoch": op["host_epoch"],
        "sequence": op["sequence"],
        "owner_sub": owner,
        "not_before": op["not_before"],
        "claim_before": op["claim_before"],
        "approved_at": op["not_before"],
    }


def publish(s3, op, approval=None):
    row = approval or approval_for(op)
    raw = envelope.canonical(row)
    result = s3.put_raw(slot.approval_key(HOST, op["operation_id"]), raw)
    op = dict(op, approval={"version_id": result["VersionId"],
                            "sha256": envelope.digest(raw)})
    s3.put_raw(slot.slot_key(HOST), envelope.canonical(op))
    return op


def publish_idle(s3, sequence=4, state_name="idle"):
    return s3.put_raw(slot.slot_key(HOST), envelope.canonical({
        "schema": envelope.SLOT_SCHEMA, "state": state_name,
        "host_id": HOST, "host_epoch": 1, "sequence": sequence,
        "updated_at": NOW.isoformat()}))


def make_signaler(s3, root):
    local = make_local(root)
    signaler = poll_signal.PollSignaler(
        slot.SlotReader(s3, HOST), local, now=lambda: NOW)
    return signaler, local


def simulate_path_unit(root, seen, invoke, *, force=False):
    """Mirror systemd PathChanged semantics for one watched signal file.

    ``seen`` carries the last delivered signal bytes, like systemd's
    inotify watch: an absent or unchanged file does not start the unit;
    a changed (or, with ``force``, spuriously re-fired) file invokes the
    executor exactly as ``Unit=`` would. The executor-side consumed
    gate under test lives in ``host_agent_cli`` -- this helper only
    models when systemd starts the unit, never what it decides.
    """
    path = Path(root) / "signal.json"
    if not path.exists():
        return {"invoked": False, "reason": "no-signal", "code": None,
                "rows": []}
    raw = path.read_bytes()
    if not force and raw == seen.get("raw"):
        return {"invoked": False, "reason": "unchanged", "code": None,
                "rows": []}
    seen["raw"] = raw
    code, rows = invoke()
    return {"invoked": True, "reason": "changed-or-forced",
            "code": code, "rows": rows}


FAKE_SIGNER = (
    "import datetime as dt, json, sys\n"
    "role = sys.argv[1] if len(sys.argv) > 1 else 'poller'\n"
    "count_path = sys.argv[2] if len(sys.argv) > 2 else ''\n"
    "if count_path:\n"
    "    open(count_path, 'a', encoding='utf-8').write(role + '\\n')\n"
    "exp = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=900)\n"
    "print(json.dumps({'AccessKeyId': 'AKIAFAKE-' + role.upper(),\n"
    " 'SecretAccessKey': 'fake-secret-offline-value',\n"
    " 'SessionToken': 'fake-token-offline', 'Expiration': exp.isoformat()}))\n"
)


def write_credentials_config(root, role):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    signer = root / ("fake-signer-%s.py" % role)
    signer.write_text(FAKE_SIGNER, encoding="utf-8")
    for name in ("cert.pem", "key.pem", "anchor.pem"):
        (root / name).write_text("offline-fixture\n", encoding="utf-8")
    cred_file = root / ("aws-credentials-%s" % role)
    config = {
        "schema": creds.SCHEMA,
        "role": role,
        "signer_command": [sys.executable, str(signer)],
        "signer_args": ["{role}", str(root / ("signer-count-%s.txt" % role))],
        "certificate": str(root / "cert.pem"),
        "key": str(root / "key.pem"),
        "trust_anchor": str(root / "anchor.pem"),
        "profile_arn": ("arn:aws:rolesanywhere:us-east-1:765761474007:"
                        "profile/bakata-host-agent-%s-fixture" % role),
        "credentials_file": str(cred_file),
        "ttl_seconds": 900,
        "refresh_margin_seconds": 120,
        "region": "us-east-1",
    }
    path = root / ("credentials-%s.json" % role)
    path.write_text(json.dumps(config, sort_keys=True), encoding="utf-8")
    return path, config


def signer_count(root, role):
    path = Path(root) / ("signer-count-%s.txt" % role)
    if not path.exists():
        return 0
    return len([line for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()])


class PollSignalTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.s3 = FakeS3()
        self.signaler, self.local = make_signaler(self.s3, self.root)

    def test_ready_new_signals_exactly_once_without_s3_writes(self):
        publish(self.s3, operation())
        baseline_puts = len(self.s3.puts)
        first = self.signaler.signal_once()
        self.assertEqual(first["state"], "ready")
        self.assertIs(first["signaled"], True)
        self.assertEqual(first["operation_id"], OP)
        self.assertEqual(first["sequence"], 1)
        self.assertEqual(first["host_epoch"], 1)
        self.assertTrue(first["version_id"])
        self.assertEqual(first["etag"].startswith('"'), True)
        self.assertEqual(len(self.s3.puts), baseline_puts)
        self.assertEqual([g["Key"] for g in self.s3.gets],
                         [slot.slot_key(HOST)])
        signal = json.loads((self.root / "signal.json").read_text())
        self.assertEqual(set(signal), {
            "schema", "host_id", "host_epoch", "sequence", "operation_id",
            "version_id", "etag", "sha256", "signaled_at"})
        self.assertEqual(signal["operation_id"], OP)
        self.assertNotIn("parameters", signal)
        custody = self.local.poller_signal()
        self.assertEqual(custody["state"], "ready")
        self.assertEqual(custody["signaled_version_id"], first["version_id"])
        self.assertEqual(custody["signaled_operation_id"], OP)
        # Same seq/version: no re-signal, signal file untouched.
        before = (self.root / "signal.json").read_bytes()
        second = self.signaler.signal_once()
        self.assertEqual(second["state"], "ready")
        self.assertIs(second["signaled"], False)
        self.assertEqual((self.root / "signal.json").read_bytes(), before)
        self.assertEqual(len(self.s3.puts), baseline_puts)

    def test_new_version_signals_again(self):
        publish(self.s3, operation())
        self.assertIs(self.signaler.signal_once()["signaled"], True)
        publish(self.s3, operation(sequence=2, operation_id=OTHER_OP))
        out = self.signaler.signal_once()
        self.assertIs(out["signaled"], True)
        self.assertEqual(out["operation_id"], OTHER_OP)
        signal = self.local.local_signal()
        self.assertEqual(signal["operation_id"], OTHER_OP)
        self.assertEqual(signal["sequence"], 2)

    def test_idle_and_suspended_update_last_seen_without_signal(self):
        for state_name in ("idle", "suspended"):
            with self.subTest(state=state_name):
                root = Path(tempfile.mkdtemp())
                s3 = FakeS3()
                signaler, local = make_signaler(s3, root)
                publish_idle(s3, sequence=4, state_name=state_name)
                baseline_puts = len(s3.puts)
                out = signaler.signal_once()
                self.assertEqual(out["state"], state_name)
                self.assertIs(out["signaled"], False)
                self.assertEqual(out["sequence"], 4)
                self.assertFalse((root / "signal.json").exists())
                custody = local.poller_signal()
                self.assertEqual(custody["state"], state_name)
                self.assertEqual(custody["sequence"], 4)
                self.assertEqual(custody["version_id"], out["version_id"])
                self.assertEqual(len(s3.puts), baseline_puts)

    def test_invalid_slot_blocks_locally_without_writes_or_signal(self):
        publish(self.s3, operation())
        record = self.s3.objects[slot.slot_key(HOST)][-1]
        record["Body"] = record["Body"].replace(b"host-health", b"host-healtH")
        baseline_puts = len(self.s3.puts)
        out = self.signaler.signal_once()
        self.assertEqual(out["state"], "blocked")
        self.assertEqual(out["reason"], "invalid-slot-integrity")
        self.assertIs(out["signaled"], False)
        self.assertEqual(len(self.s3.puts), baseline_puts)
        self.assertFalse((self.root / "signal.json").exists())
        self.assertNotIn(slot.claim_key(HOST, OP), self.s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, OP), self.s3.objects)
        custody = self.local.poller_signal()
        self.assertEqual(custody["state"], "blocked")
        self.assertEqual(custody["reason"], "invalid-slot-integrity")
        self.assertEqual(custody["version_id"], record["VersionId"])

    def test_unavailable_blocks_and_preserves_signaled_identity(self):
        out = self.signaler.signal_once()
        self.assertEqual(out["state"], "blocked")
        self.assertEqual(out["reason"], "slot-unavailable")
        self.assertFalse((self.root / "signal.json").exists())
        publish(self.s3, operation())
        self.assertIs(self.signaler.signal_once()["signaled"], True)
        baseline_puts = len(self.s3.puts)
        self.s3.objects.pop(slot.slot_key(HOST))
        out = self.signaler.signal_once()
        self.assertEqual(out["state"], "blocked")
        self.assertIs(out["signaled"], False)
        self.assertEqual(len(self.s3.puts), baseline_puts)
        custody = self.local.poller_signal()
        self.assertEqual(custody["signaled_operation_id"], OP)
        self.assertEqual(custody["reason"], "slot-unavailable")

    def test_poller_never_processes_claims_or_receipts(self):
        # Behavioral proof: the poller holds only a slot reader; after a
        # ready signal there is no claim, receipt or execution anywhere.
        publish(self.s3, operation())
        baseline_puts = len(self.s3.puts)
        out = self.signaler.signal_once()
        self.assertIs(out["signaled"], True)
        self.assertEqual(len(self.s3.puts), baseline_puts)
        self.assertNotIn(slot.claim_key(HOST, OP), self.s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, OP), self.s3.objects)
        self.assertFalse(self.local.consumed(OP))
        self.assertIsNone(self.local.high_water())
        text = (AGENT_DIR / "host_agent_poll_signal.py").read_text(
            encoding="utf-8")
        for forbidden_import in ("host_agent_runtime", "host_agent_claim",
                                 "host_agent_receipt", "host_agent_stage"):
            self.assertNotIn(forbidden_import, text)

    def test_corrupt_poller_state_blocks_before_any_read(self):
        (self.root / "claims").mkdir(exist_ok=True)
        (self.root / "poller-signal.json").write_text('{"schema":"wrong"}')
        publish(self.s3, operation())
        baseline_gets = len(self.s3.gets)
        out = self.signaler.signal_once()
        self.assertEqual(out["state"], "blocked")
        self.assertEqual(out["reason"], "local-state-invalid")
        self.assertEqual(len(self.s3.gets), baseline_gets)
        self.assertFalse((self.root / "signal.json").exists())

    def test_run_poll_signal_backoff_interval_and_cycles(self):
        sleeps = []
        results = poll_signal.run_poll_signal(
            self.signaler, cycles=3, sleeper=sleeps.append,
            rand=lambda low, high: high)
        self.assertEqual([row["state"] for row in results], ["blocked"] * 3)
        self.assertEqual([row["reason"] for row in results],
                         ["slot-unavailable"] * 3)
        self.assertEqual(sleeps, [15, 30])
        publish(self.s3, operation())
        sleeps.clear()
        results = poll_signal.run_poll_signal(
            self.signaler, cycles=2, interval=7, sleeper=sleeps.append,
            rand=lambda low, high: high)
        self.assertEqual([row["signaled"] for row in results], [True, False])
        self.assertEqual(sleeps, [7])

    def test_before_cycle_failure_blocks_without_slot_read(self):
        publish(self.s3, operation())
        baseline_gets = len(self.s3.gets)

        def boom():
            raise creds.CredentialsError("signer-failed")

        results = poll_signal.run_poll_signal(
            self.signaler, cycles=1, before_cycle=boom,
            sleeper=lambda s: None)
        self.assertEqual(results[0]["state"], "blocked")
        self.assertEqual(results[0]["reason"], "credentials-unavailable")
        self.assertEqual(len(self.s3.gets), baseline_gets)
        self.assertFalse((self.root / "signal.json").exists())

    def test_cli_poll_signal_never_builds_agent(self):
        publish(self.s3, operation())
        root = Path(tempfile.mkdtemp())
        stdout = io.StringIO()
        env = {k: v for k, v in os.environ.items()
               if k != cli.CREDENTIALS_CONFIG_ENV}
        load = classmethod(
            lambda cls, path, **kw: identity.HostIdentity(HOST, 1))
        with patch.dict(os.environ, env, clear=True), \
                patch.object(cli, "_client", return_value=self.s3), \
                patch.object(cli, "_agent",
                             side_effect=AssertionError("agent built")), \
                patch.object(identity.HostIdentity, "load", load), \
                patch.object(state, "_fsync_dir", lambda path: None), \
                contextlib.redirect_stdout(stdout):
            code = cli.main(["poll-signal", "--no-stage", "--cycles", "2",
                             "--interval", "0.01", "--registry", "x",
                             "--state-dir", str(root)])
        self.assertEqual(code, 0)
        rows = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual([row["signaled"] for row in rows], [True, False])
        signal = (root / "signal.json").read_text()
        self.assertIn(OP, signal)

    def test_cli_poll_signal_requires_registry_and_rejects_stage_only(self):
        root = str(Path(tempfile.mkdtemp()))
        for argv in (["poll-signal", "--state-dir", root],
                     ["poll-signal", "--stage-only", "--registry", "x",
                      "--state-dir", root],
                     ["poll-signal", "--cycles", "0", "--registry", "x",
                      "--state-dir", root]):
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit, msg=str(argv)):
                    cli.main(argv)


class SignalPathTriggerTests(unittest.TestCase):
    """Offline .path trigger: exact watch, exactly-once, anti-loop, no signal."""

    def _unit_value(self, text, key):
        for line in text.splitlines():
            if line.startswith(key + "="):
                return line.split("=", 1)[1].strip()
        self.fail("missing %s= in path unit" % key)

    def _service_state_dir(self, name):
        text = (AGENT_DIR / "systemd" / name).read_text(encoding="utf-8")
        for line in text.splitlines():
            if line.startswith("ExecStart="):
                return line.split("--state-dir ", 1)[1].split()[0]
        self.fail("no --state-dir in " + name)

    def _run_executor_poll(self, root, s3, clock, executions, builds,
                           narrowed_policies=None):
        real_agent = cli._agent

        def narrowed_client(operation):
            # Fake narrowed-session provider (same seam the session-
            # narrowing tests use): builds/records the exact policy for
            # the operation read from the slot, then returns the same
            # fake store. The production default factory (boto3 STS)
            # must never run offline; without injection the runtime
            # correctly blocks session-policy-unavailable.
            policy = session_policy.build_session_policy(
                operation, host_id=HOST)
            if narrowed_policies is not None:
                narrowed_policies.append(policy)
            return s3

        def capturing_agent(args, client, now):
            agent = real_agent(
                args, client, now,
                session_policy_client_factory=narrowed_client)

            def counting(op):
                executions.append(op["operation_id"])
                return {"schema": observe.OBSERVATION_SCHEMA,
                        "profile": op["parameters"]["profile"],
                        "captured": clock.now().isoformat()}

            agent.observe = counting
            return agent

        def counting_client(profile=None):
            builds.append(1)
            return s3

        real_local_state = state.LocalState

        def fake_local_state(path, **kwargs):
            return real_local_state(
                path, lock_factory=lambda p: NullHandle(),
                fsync_dir=lambda p: None)

        load = classmethod(
            lambda cls, path, **kw: identity.HostIdentity(HOST, 1))
        env = {k: v for k, v in os.environ.items()
               if k != cli.CREDENTIALS_CONFIG_ENV}
        stdout = io.StringIO()
        with patch.dict(os.environ, env, clear=True), \
                patch.object(cli, "_client", counting_client), \
                patch.object(cli, "_agent", capturing_agent), \
                patch.object(cli, "_utcnow", clock.now), \
                patch.object(identity.HostIdentity, "load", load), \
                patch.object(cli.state, "LocalState", fake_local_state), \
                contextlib.redirect_stdout(stdout):
            code = cli.main(["poll", "--no-stage", "--cycles", "1",
                             "--registry", "unused-registry",
                             "--state-dir", str(root)])
        rows = [json.loads(line) for line in stdout.getvalue().splitlines()
                if line.strip()]
        return code, rows

    def test_path_unit_watches_exactly_the_poller_signal_file(self):
        text = (AGENT_DIR / "systemd" / "bakata-host-agent-signal@.path"
                ).read_text(encoding="utf-8")
        watched = self._unit_value(text, "PathChanged")
        poller_dir = self._service_state_dir(
            "bakata-host-agent-poller@.service")
        executor_dir = self._service_state_dir(
            "bakata-host-agent-executor@.service")
        self.assertEqual(poller_dir, executor_dir)
        self.assertEqual(watched, poller_dir + "/signal.json")
        self.assertEqual(self._unit_value(text, "Unit"),
                         "bakata-host-agent-executor@%i.service")
        # BAJO-1: systemd 255 ignores AccuracySec in [Path], so the
        # directive must be absent; the poller alone marks the
        # 120 +/- 15 s cadence (slot.poll_interval), not the .path.
        self.assertNotIn("AccuracySec=120s", text)
        self.assertFalse(any(
            line.startswith("AccuracySec=") for line in text.splitlines()))
        self.assertIn("No `AccuracySec` directive", text)
        self.assertIn("120 s +/- 15 s", text)
        self.assertEqual(slot.POLL_SECONDS, 120)
        self.assertEqual(slot.POLL_JITTER, 15)
        self.assertEqual(slot.poll_interval(lambda low, high: low), 105)
        self.assertEqual(slot.poll_interval(lambda low, high: high), 135)
        self.assertIn("WantedBy=multi-user.target", text)
        # The PollSignaler really writes that exact relative file.
        root = Path(tempfile.mkdtemp())
        s3 = FakeS3()
        publish(s3, operation())
        signaler, _local = make_signaler(s3, root)
        self.assertIs(signaler.signal_once()["signaled"], True)
        self.assertTrue((root / "signal.json").is_file())
        self.assertEqual(
            watched.rsplit("/", 1)[1], (root / "signal.json").name)

    def test_new_signal_fires_executor_once_and_refire_never_reexecutes(self):
        root = Path(tempfile.mkdtemp())
        s3 = FakeS3()
        publish(s3, operation())
        signaler, local = make_signaler(s3, root)
        self.assertIs(signaler.signal_once()["signaled"], True)
        signal = local.local_signal()
        clock = FakeClock()
        executions = []
        builds = []
        narrowed_policies = []
        seen = {}

        def invoke():
            return self._run_executor_poll(root, s3, clock, executions,
                                           builds, narrowed_policies)

        first = simulate_path_unit(root, seen, invoke)
        self.assertTrue(first["invoked"])
        self.assertEqual(first["code"], 0)
        self.assertEqual(first["rows"][0]["state"], "succeeded")
        self.assertEqual(executions, [OP])
        self.assertEqual(len(builds), 1)
        # Exactly one narrowed session, for this operation only.
        self.assertEqual(len(narrowed_policies), 1)
        flat = json.dumps(narrowed_policies[0])
        self.assertNotIn(OTHER_OP, flat)
        self.assertIn(slot.claim_key(HOST, OP), flat)
        self.assertIn(slot.receipt_key(HOST, OP), flat)
        for row in narrowed_policies[0]["Statement"]:
            for resource in row["Resource"]:
                self.assertNotIn("*", resource)
        self.assertEqual(len(s3.objects[slot.claim_key(HOST, OP)]), 1)
        self.assertEqual(len(s3.objects[slot.receipt_key(HOST, OP)]), 1)
        self.assertEqual(make_local(root).high_water(), (1, 1))
        # Durable consumption mark names the exact signal identity, and
        # recording it did not touch signal.json (no PathChanged loop).
        signal_bytes = (root / "signal.json").read_bytes()
        reopened = make_local(root)
        self.assertTrue(reopened.signal_consumed(signal))
        mark = reopened.consumed_signal()
        self.assertEqual(mark["operation_id"], OP)
        self.assertEqual(mark["version_id"], signal["version_id"])
        self.assertEqual(mark["etag"], signal["etag"])
        self.assertEqual(mark["sha256"], signal["sha256"])
        self.assertEqual(mark["host_epoch"], signal["host_epoch"])
        self.assertEqual(mark["sequence"], signal["sequence"])
        self.assertEqual((root / "signal.json").read_bytes(), signal_bytes)

        # Unchanged signal: systemd does not even start the unit again.
        again = simulate_path_unit(root, seen, invoke)
        self.assertFalse(again["invoked"])
        self.assertEqual(executions, [OP])

        # Spurious re-fire with the same signal: the executor unit is
        # started, but its gate no-ops before any client/session/Agent.
        forced = simulate_path_unit(root, seen, invoke, force=True)
        self.assertTrue(forced["invoked"])
        self.assertEqual(forced["code"], 0)
        self.assertEqual(forced["rows"], [{
            "state": "skipped", "reason": "signal-already-consumed",
            "operation_id": OP, "executed": False}])
        self.assertEqual(executions, [OP])
        self.assertEqual(len(builds), 1)
        # Gate fired before any session: no second narrowed client.
        self.assertEqual(len(narrowed_policies), 1)
        self.assertEqual(len(s3.objects[slot.claim_key(HOST, OP)]), 1)
        self.assertEqual(len(s3.objects[slot.receipt_key(HOST, OP)]), 1)

        # A genuinely new ready identity signals and fires again, once.
        publish(s3, operation(sequence=2, operation_id=OTHER_OP))
        self.assertIs(signaler.signal_once()["signaled"], True)
        third = simulate_path_unit(root, seen, invoke)
        self.assertTrue(third["invoked"])
        self.assertEqual(third["rows"][0]["state"], "succeeded")
        self.assertEqual(executions, [OP, OTHER_OP])
        self.assertEqual(len(builds), 2)
        self.assertEqual(len(narrowed_policies), 2)
        flat_other = json.dumps(narrowed_policies[1])
        self.assertNotIn(OP, flat_other)
        self.assertIn(slot.claim_key(HOST, OTHER_OP), flat_other)
        self.assertIn(slot.receipt_key(HOST, OTHER_OP), flat_other)
        self.assertEqual(
            make_local(root).consumed_signal()["operation_id"], OTHER_OP)

    def test_without_signal_no_executor_invocation(self):
        root = Path(tempfile.mkdtemp())
        s3 = FakeS3()
        publish(s3, operation())  # ready in S3, but poller never signaled
        self.assertFalse((root / "signal.json").exists())
        executions = []
        builds = []
        clock = FakeClock()

        def invoke():
            return self._run_executor_poll(root, s3, clock, executions,
                                           builds)

        fired = simulate_path_unit(root, {}, invoke)
        self.assertEqual(fired, {"invoked": False, "reason": "no-signal",
                                 "code": None, "rows": []})
        self.assertEqual(executions, [])
        self.assertEqual(builds, [])
        self.assertNotIn(slot.claim_key(HOST, OP), s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, OP), s3.objects)

    def test_signal_outcome_consumes_only_definitive_outcomes(self):
        signal = {"operation_id": OP}
        cases = [
            ({"state": "succeeded", "operation_id": OP, "receipt": {},
              "executed": True}, True),
            ({"state": "blocked", "operation_id": OP, "receipt": {},
              "executed": False}, True),  # receipt-bearing blocked
            ({"state": "done", "operation_id": OP, "receipt": None}, True),
            ({"state": "quarantined", "operation_id": OP,
              "receipt": None}, True),
            ({"state": "idle"}, True),  # signaled delivery gone
            ({"state": "suspended"}, True),
            ({"state": "unavailable", "reason": "slot-unavailable"}, False),
            ({"state": "invalid", "reason": "x"}, False),
            # BAJO-2: poll-level invalid successfully quarantined
            # (propagated quarantined=True) consumes like idle; a
            # failed quarantine leaves the signal for a later retry.
            ({"state": "invalid", "reason": "x",
              "quarantined": True}, True),
            ({"state": "invalid", "reason": "x",
              "quarantined": False}, False),
            ({"state": "busy", "operation_id": OP, "receipt": None}, False),
            ({"state": "blocked", "operation_id": OP, "receipt": None,
              "reason": "claim-not-owned"}, False),
            ({"state": "blocked", "operation_id": OP, "receipt": None,
              "reason": "local-state-invalid"}, False),
            ({"state": "skipped", "operation_id": OP, "receipt": None}, False),
            # Definitive but for a different operation: not this signal.
            ({"state": "succeeded", "operation_id": OTHER_OP,
              "receipt": {}}, False),
        ]
        for result, expected in cases:
            with self.subTest(result=result):
                self.assertIs(cli._signal_outcome_consumes(result, signal),
                              expected)

    def test_poll_level_invalid_quarantined_consumes_signal(self):
        # BAJO-2: a poll-level invalid slot (no operation_id) whose
        # quarantine_invalid succeeds propagates quarantined=True and
        # consumes the signal like idle; a re-fire then no-ops before
        # any new S3 client, and nothing executes or is claimed.
        root = Path(tempfile.mkdtemp())
        s3 = FakeS3()
        publish(s3, operation())
        signaler, local = make_signaler(s3, root)
        self.assertIs(signaler.signal_once()["signaled"], True)
        signal = local.local_signal()
        record = s3.objects[slot.slot_key(HOST)][-1]
        record["Body"] = record["Body"].replace(
            b"host-health", b"host-healtH")
        clock = FakeClock()
        executions = []
        builds = []
        narrowed_policies = []
        code, rows = self._run_executor_poll(
            root, s3, clock, executions, builds, narrowed_policies)
        self.assertEqual(code, 0)
        self.assertEqual(rows[0]["state"], "invalid")
        self.assertIs(rows[0]["quarantined"], True)
        self.assertEqual(executions, [])
        self.assertEqual(len(builds), 1)
        # No valid operation was read, so no narrowed session is asked.
        self.assertEqual(narrowed_policies, [])
        self.assertEqual(len(list((root / "quarantine").iterdir())), 1)
        self.assertNotIn(slot.claim_key(HOST, OP), s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, OP), s3.objects)
        self.assertTrue(make_local(root).signal_consumed(signal))
        # Same signal re-fired: pre-session no-op, no new client build.
        code, rows = self._run_executor_poll(
            root, s3, clock, executions, builds, narrowed_policies)
        self.assertEqual(code, 0)
        self.assertEqual(rows, [{
            "state": "skipped", "reason": "signal-already-consumed",
            "operation_id": OP, "executed": False}])
        self.assertEqual(executions, [])
        self.assertEqual(len(builds), 1)
        self.assertEqual(narrowed_policies, [])

    def test_corrupt_consumed_mark_without_signal_fails_closed(self):
        # BAJO-3: with no signal file, a corrupt consumed-signal mark
        # is still read at the poll gate and fails closed before any
        # S3 client; once the corrupt mark is gone, the legitimate
        # manual poll (no signal, no mark) works exactly as before.
        root = Path(tempfile.mkdtemp())
        s3 = FakeS3()
        publish(s3, operation())
        make_local(root)
        self.assertFalse((root / "signal.json").exists())
        (root / "consumed-signal.json").write_text('{"schema":"wrong"}')
        clock = FakeClock()
        executions = []
        builds = []
        narrowed_policies = []
        code, rows = self._run_executor_poll(
            root, s3, clock, executions, builds, narrowed_policies)
        self.assertEqual(code, 1)
        self.assertEqual(len(rows), 1)
        self.assertIn("error", rows[0])
        self.assertEqual(builds, [])
        self.assertEqual(narrowed_policies, [])
        self.assertEqual(executions, [])
        self.assertNotIn(slot.claim_key(HOST, OP), s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, OP), s3.objects)
        # Legitimate manual contract preserved: no signal, no mark.
        (root / "consumed-signal.json").unlink()
        code, rows = self._run_executor_poll(
            root, s3, clock, executions, builds, narrowed_policies)
        self.assertEqual(code, 0)
        self.assertEqual(rows[0]["state"], "succeeded")
        self.assertEqual(executions, [OP])
        self.assertEqual(len(builds), 1)
        self.assertEqual(len(narrowed_policies), 1)
        self.assertIn(slot.claim_key(HOST, OP),
                      json.dumps(narrowed_policies[0]))
        self.assertIsNone(make_local(root).consumed_signal())

    def test_consumed_signal_mark_fsynced_durable_and_strict(self):
        root = Path(tempfile.mkdtemp())
        s3 = FakeS3()
        publish(s3, operation())
        signaler, _local = make_signaler(s3, root)
        self.assertIs(signaler.signal_once()["signaled"], True)
        fsynced = []
        local = state.LocalState(
            root, lock_factory=lambda p: NullHandle(),
            fsync_dir=lambda p: fsynced.append(p))
        signal = local.local_signal()
        self.assertFalse(local.signal_consumed(signal))
        before = (root / "signal.json").read_bytes()
        local.mark_signal_consumed(signal, NOW.isoformat())
        self.assertIn(str(root), [str(p) for p in fsynced])
        self.assertEqual((root / "signal.json").read_bytes(), before)
        reopened = state.LocalState(
            root, lock_factory=lambda p: NullHandle(),
            fsync_dir=lambda p: None)
        self.assertTrue(reopened.signal_consumed(signal))
        self.assertEqual(set(reopened.consumed_signal()), {
            "schema", "host_id", "host_epoch", "sequence", "operation_id",
            "version_id", "etag", "sha256", "consumed_at"})
        other = dict(signal, operation_id=OTHER_OP)
        self.assertFalse(reopened.signal_consumed(other))
        # Corrupt mark fails closed, never reads as unconsumed-by-default.
        bad_root = Path(tempfile.mkdtemp())
        make_local(bad_root)
        (bad_root / "consumed-signal.json").write_text('{"schema":"wrong"}')
        bad = make_local(bad_root)
        with self.assertRaises(state.StateError):
            bad.consumed_signal()


class CredentialsHelperTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.config_path, self.config = write_credentials_config(
            self.root, "poller")
        self.cred_file = Path(self.config["credentials_file"])

    def test_ensure_with_fake_signer_script_writes_0600_and_metadata_only(self):
        meta = creds.ensure(self.config_path)
        self.assertEqual(set(meta), {"role", "access_key_id", "expires_at",
                                     "credentials_file", "profile_arn"})
        self.assertEqual(meta["role"], "poller")
        self.assertEqual(meta["access_key_id"], "AKIAFAKE-POLLER")
        blob = json.dumps(meta)
        self.assertNotIn("fake-secret-offline-value", blob)
        self.assertNotIn("fake-token-offline", blob)
        if os.name == "posix":
            self.assertEqual(os.stat(self.cred_file).st_mode & 0o777, 0o600)
        sidecar = json.loads(
            (self.cred_file.with_name(self.cred_file.name + ".metadata.json")
             ).read_text())
        self.assertNotIn("fake-secret", json.dumps(sidecar))
        self.assertNotIn("fake-token", json.dumps(sidecar))
        parsed = configparser.ConfigParser()
        parsed.read(self.cred_file, encoding="utf-8")
        self.assertEqual(parsed["default"]["aws_secret_access_key"],
                         "fake-secret-offline-value")
        self.assertEqual(signer_count(self.root, "poller"), 1)
        # Fresh within the margin: no second signer invocation.
        again = creds.ensure(self.config_path)
        self.assertEqual(again["expires_at"], meta["expires_at"])
        self.assertEqual(signer_count(self.root, "poller"), 1)

    def test_refresh_with_margin_using_runner(self):
        calls = []

        def runner(argv, timeout):
            calls.append(argv)
            row = {"AccessKeyId": "AKIA%d" % len(calls),
                   "SecretAccessKey": "s3cr3t-%d" % len(calls),
                   "SessionToken": "tok-%d" % len(calls),
                   "Expiration": (runner.now
                                  + dt.timedelta(seconds=900)).isoformat()}
            return 0, json.dumps(row).encode(), b""

        runner.now = NOW
        meta = creds.ensure(self.config, runner=runner, now=NOW)
        self.assertEqual(meta["access_key_id"], "AKIA1")
        # 779 s later: 121 s remain (> margin) -> cached.
        runner.now = NOW + dt.timedelta(seconds=779)
        meta = creds.ensure(self.config, runner=runner, now=runner.now)
        self.assertEqual(meta["access_key_id"], "AKIA1")
        self.assertEqual(len(calls), 1)
        # 781 s later: 119 s remain (<= margin) -> refresh.
        runner.now = NOW + dt.timedelta(seconds=781)
        meta = creds.ensure(self.config, runner=runner, now=runner.now)
        self.assertEqual(meta["access_key_id"], "AKIA2")
        self.assertEqual(len(calls), 2)
        # A different provisioned profile must not reuse the cached file.
        moved = dict(self.config, profile_arn=self.config["profile_arn"] + "-v2")
        meta = creds.ensure(moved, runner=runner, now=runner.now)
        self.assertEqual(meta["access_key_id"], "AKIA3")
        self.assertEqual(len(calls), 3)
        for argv in calls:
            self.assertEqual(argv[2], "poller")
            self.assertNotIn("{role}", argv[2])

    def test_signer_down_deletes_expired_managed_credentials(self):
        self.cred_file.write_text("[default]\naws_access_key_id = OLD\n")
        meta_path = self.cred_file.with_name(
            self.cred_file.name + ".metadata.json")
        meta_path.write_text(json.dumps({
            "schema": creds.META_SCHEMA, "role": "poller",
            "access_key_id": "OLD",
            "expires_at": (NOW - dt.timedelta(seconds=1)).isoformat(),
            "profile_arn": self.config["profile_arn"]}))
        sessions = []

        class ExplodingSession:
            def __init__(self, *a, **kw):
                sessions.append(1)
                raise AssertionError("boto3 session constructed by helper")

        fake_boto3 = types.ModuleType("boto3")
        fake_boto3.Session = ExplodingSession

        def runner(argv, timeout):
            return 3, b"", b"signer down"

        with patch.dict(sys.modules, {"boto3": fake_boto3}):
            with self.assertRaises(creds.CredentialsError) as caught:
                creds.ensure(self.config, runner=runner, now=NOW)
        self.assertEqual(caught.exception.code, "signer-failed")
        self.assertFalse(self.cred_file.exists())
        self.assertFalse(meta_path.exists())
        self.assertEqual(sessions, [])

    def test_missing_signer_invalid_and_expired_outputs_fail_closed(self):
        missing = dict(self.config,
                       signer_command=[str(self.root / "no-signer-here")])
        with self.assertRaises(creds.CredentialsError) as caught:
            creds.ensure(missing, now=NOW,
                         runner=lambda a, t: (0, b"{}", b""))
        self.assertEqual(caught.exception.code, "signer-unavailable")

        def bad_json(argv, timeout):
            return 0, b"not-json", b""

        with self.assertRaises(creds.CredentialsError) as caught:
            creds.ensure(self.config, runner=bad_json, now=NOW)
        self.assertEqual(caught.exception.code, "signer-output-invalid")

        def expired(argv, timeout):
            row = {"AccessKeyId": "AKIAX", "SecretAccessKey": "s",
                   "SessionToken": "t",
                   "Expiration": (NOW - dt.timedelta(seconds=5)).isoformat()}
            return 0, json.dumps(row).encode(), b""

        with self.assertRaises(creds.CredentialsError) as caught:
            creds.ensure(self.config, runner=expired, now=NOW)
        self.assertEqual(caught.exception.code, "signer-output-expired")

        def too_long(argv, timeout):
            row = {"AccessKeyId": "AKIAX", "SecretAccessKey": "s",
                   "SessionToken": "t",
                   "Expiration": (NOW + dt.timedelta(hours=2)).isoformat()}
            return 0, json.dumps(row).encode(), b""

        with self.assertRaises(creds.CredentialsError) as caught:
            creds.ensure(self.config, runner=too_long, now=NOW)
        self.assertEqual(caught.exception.code, "signer-output-invalid")
        self.assertFalse(self.cred_file.exists())

    def test_config_validation_rejects_payload_style_inputs(self):
        for mutate in (
                dict(self.config, signer_command=["relative/signer"]),
                dict(self.config, signer_args=["{bucket}"]),
                dict(self.config, ttl_seconds=3600),
                dict(self.config, unexpected="x"),
                dict(self.config, credentials_file="relative/creds")):
            with self.assertRaises(creds.CredentialsError) as caught:
                creds.ensure(mutate, now=NOW)
            self.assertEqual(caught.exception.code,
                             "invalid-provisioned-config")
        with self.assertRaises(creds.CredentialsError):
            creds.ensure(self.config, role="executor", now=NOW)

    def test_helper_cli_prints_only_metadata(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = creds.main(["ensure", "--config", str(self.config_path)])
        self.assertEqual(code, 0)
        row = json.loads(stdout.getvalue())
        self.assertEqual(row["access_key_id"], "AKIAFAKE-POLLER")
        self.assertNotIn("fake-secret", stdout.getvalue())
        self.assertNotIn("fake-token", stdout.getvalue())
        # A separate credentials_file: the fresh file above would otherwise
        # be served from the sidecar cache without invoking this signer.
        failing = dict(self.config,
                       signer_command=[sys.executable, "-c", "raise SystemExit(4)"],
                       signer_args=[],
                       credentials_file=str(self.root / "aws-credentials-bad"))
        path = Path(tempfile.mkdtemp()) / "bad.json"
        path.write_text(json.dumps(failing))
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = creds.main(["ensure", "--config", str(path)])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(stdout.getvalue()),
                         {"error": "signer-failed"})

    def test_signer_expiry_limit_is_exactly_the_provisioned_ttl(self):
        # B-2 option (a): no slack beyond ttl_seconds (900) is accepted.
        # The fake signer fixtures expire at exactly +900 s, so they need
        # no change under this stricter limit.
        def runner(expiry):
            def run(argv, timeout):
                row = {"AccessKeyId": "AKIAX", "SecretAccessKey": "s",
                       "SessionToken": "t",
                       "Expiration": expiry.isoformat()}
                return 0, json.dumps(row).encode(), b""
            return run

        with self.assertRaises(creds.CredentialsError) as caught:
            creds.ensure(self.config,
                         runner=runner(NOW + dt.timedelta(seconds=901)),
                         now=NOW)
        self.assertEqual(caught.exception.code, "signer-output-invalid")
        self.assertFalse(self.cred_file.exists())
        meta = creds.ensure(self.config,
                            runner=runner(NOW + dt.timedelta(seconds=900)),
                            now=NOW)
        self.assertEqual(meta["expires_at"],
                         (NOW + dt.timedelta(seconds=900)).isoformat())

    def test_cli_provisioned_credentials_neutralize_contaminated_env(self):
        # M-1: a contaminated process environment must not be able to
        # redirect boto3 away from the helper-maintained file. The
        # client is built only after _provisioned_credentials removes
        # every environment/container/web-identity credential source,
        # drops AWS_PROFILE and disables IMDS.
        contaminants = {
            "AWS_ACCESS_KEY_ID": "AKIA-ENV-CONTAMINANT",
            "AWS_SECRET_ACCESS_KEY": "env-contaminant-secret",
            "AWS_SESSION_TOKEN": "env-contaminant-token",
            "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI":
                "/v2/credentials/env-contaminant",
            "AWS_CONTAINER_CREDENTIALS_FULL_URI":
                "http://169.254.170.2/env-contaminant",
            "AWS_WEB_IDENTITY_TOKEN_FILE": "/tmp/env-contaminant-token",
            "AWS_PROFILE": "contaminant-profile",
            "AWS_SHARED_CREDENTIALS_FILE": str(self.root / "missing-creds"),
            "AWS_EC2_METADATA_DISABLED": "false",
        }
        services = []
        snapshots = []
        watched = tuple(contaminants) + cli._ENV_CREDENTIALS_TO_REMOVE

        class RecordingSession:
            def __init__(self, *args, **kwargs):
                snapshots.append(
                    {name: os.environ[name] for name in watched
                     if name in os.environ})

            def client(self, service, **kwargs):
                services.append(service)
                return FakeS3()

        fake_boto3 = types.ModuleType("boto3")
        fake_boto3.Session = RecordingSession
        fake_config_module = types.ModuleType("botocore.config")

        class FakeConfig:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        fake_config_module.Config = FakeConfig
        fake_botocore = types.ModuleType("botocore")
        fake_botocore.config = fake_config_module
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("AWS_")}
        env.update(contaminants)
        env[cli.CREDENTIALS_CONFIG_ENV] = str(self.config_path)
        with patch.dict(sys.modules, {"boto3": fake_boto3,
                                      "botocore": fake_botocore,
                                      "botocore.config": fake_config_module}), \
                patch.dict(os.environ, env, clear=True):
            cli._client()
            self.assertEqual(set(services), {"s3"})
            self.assertEqual(len(snapshots), 1)
            snapshot = snapshots[0]
            self.assertEqual(snapshot["AWS_SHARED_CREDENTIALS_FILE"],
                             self.config["credentials_file"])
            self.assertEqual(snapshot["AWS_EC2_METADATA_DISABLED"], "true")
            for name in cli._ENV_CREDENTIALS_TO_REMOVE:
                self.assertNotIn(name, snapshot)
                self.assertNotIn(name, os.environ)
            for value in contaminants.values():
                self.assertNotIn(value, snapshot.values())
            self.assertEqual(os.environ["AWS_SHARED_CREDENTIALS_FILE"],
                             self.config["credentials_file"])
            self.assertEqual(os.environ["AWS_EC2_METADATA_DISABLED"], "true")
        self.assertEqual(signer_count(self.root, "poller"), 1)

    def test_official_signing_helper_argv_shape(self):
        # Provisioning contract for the real AWS signing helper (runbook
        # §2.5 / docs/host-agent-signer-accreditation.md §1): the helper
        # takes ARNs, not bundle paths. There is no {role_arn} or
        # {trust_anchor_arn} placeholder, and {trust_anchor} expands to
        # the local anchor *file path*, so --trust-anchor-arn and
        # --role-arn must be literal ARNs in the per-role config while
        # {certificate}/{key}/{profile_arn}/{ttl_seconds} expand.
        anchor_arn = ("arn:aws:rolesanywhere:us-east-1:765761474007:"
                      "trust-anchor/00000000-0000-4000-8000-000000000000")
        role_arn = "arn:aws:iam::765761474007:role/BakataHostAgentPoller"
        calls = []

        def runner(argv, timeout):
            calls.append(list(argv))
            row = {"AccessKeyId": "AKIAX", "SecretAccessKey": "s",
                   "SessionToken": "t",
                   "Expiration": (NOW + dt.timedelta(seconds=900)).isoformat()}
            return 0, json.dumps(row).encode(), b""

        config = dict(
            self.config,
            signer_command=[sys.executable],
            signer_args=[
                "credential-process",
                "--certificate", "{certificate}",
                "--private-key", "{key}",
                "--region", "us-east-1",
                "--trust-anchor-arn", anchor_arn,
                "--profile-arn", "{profile_arn}",
                "--role-arn", role_arn,
                "--session-duration", "{ttl_seconds}",
            ],
            credentials_file=str(self.root / "aws-credentials-official"))
        creds.ensure(config, runner=runner, now=NOW)
        self.assertEqual(len(calls), 1)
        argv = calls[0]
        self.assertEqual(argv[1:], [
            "credential-process",
            "--certificate", self.config["certificate"],
            "--private-key", self.config["key"],
            "--region", "us-east-1",
            "--trust-anchor-arn", anchor_arn,
            "--profile-arn", self.config["profile_arn"],
            "--role-arn", role_arn,
            "--session-duration", "900",
        ])
        self.assertNotIn("--role-session-name", argv)
        self.assertFalse(any("{" in item or "}" in item for item in argv))
        # The trap this pins: {trust_anchor} is a path, never the ARN the
        # official helper expects after --trust-anchor-arn.
        self.assertTrue(Path(self.config["trust_anchor"]).is_absolute())
        self.assertNotEqual(argv[argv.index("--trust-anchor-arn") + 1],
                            self.config["trust_anchor"])
        for placeholder in ("{role_arn}", "{trust_anchor_arn}"):
            bad = dict(config, signer_args=[placeholder],
                       credentials_file=str(self.root / "aws-credentials-x"))
            with self.assertRaises(creds.CredentialsError) as caught:
                creds.ensure(bad, runner=runner, now=NOW)
            self.assertEqual(caught.exception.code,
                             "invalid-provisioned-config")
        self.assertEqual(len(calls), 1)

    def test_helper_module_never_imports_aws_sdks(self):
        text = (AGENT_DIR / "host_agent_credentials.py").read_text(
            encoding="utf-8")
        self.assertNotIn("import boto3", text)
        self.assertNotIn("botocore", text)
        self.assertNotIn("/root/.aws", text.replace(
            "``/root/.aws`` credentials", "").replace(
            "or ``/root/.aws`` anything", ""))


class SandboxSsmDisabledTests(unittest.TestCase):
    def test_full_flow_with_ssm_disabled_and_only_helper_credentials(self):
        base = Path(tempfile.mkdtemp())
        state_root = base / "state"
        poller_cfg_path, poller_cfg = write_credentials_config(
            base / "poller", "poller")
        executor_cfg_path, executor_cfg = write_credentials_config(
            base / "executor", "executor")
        s3 = FakeS3()
        publish(s3, operation())
        baseline_puts = len(s3.puts)

        session_services = []
        session_cred_files = []

        class RecordingSession:
            def __init__(self, profile_name=None):
                self.profile_name = profile_name
                session_cred_files.append(
                    os.environ.get("AWS_SHARED_CREDENTIALS_FILE"))

            def client(self, service, **kwargs):
                session_services.append(service)
                if service in ("ssm", "ssmmessages"):
                    raise AssertionError("SSM client requested: " + service)
                self.assert_s3 = service
                return s3

        fake_boto3 = types.ModuleType("boto3")
        fake_boto3.Session = RecordingSession
        fake_config = types.ModuleType("botocore.config")

        class FakeConfig:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        fake_config.Config = FakeConfig
        fake_botocore = types.ModuleType("botocore")
        fake_botocore.config = fake_config
        missing_default = base / "nonexistent-shared-credentials"
        clock = FakeClock()
        executions = []

        def counting_observe(op):
            executions.append(op["operation_id"])
            return {"schema": observe.OBSERVATION_SCHEMA,
                    "profile": op["parameters"]["profile"],
                    "captured": clock.now().isoformat()}

        env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
        env["AWS_SHARED_CREDENTIALS_FILE"] = str(missing_default)
        env[cli.CREDENTIALS_CONFIG_ENV] = str(poller_cfg_path)
        with patch.dict(sys.modules, {"boto3": fake_boto3,
                                      "botocore": fake_botocore,
                                      "botocore.config": fake_config}), \
                patch.dict(os.environ, env, clear=True):
            # --- poller half: helper credentials -> s3 client -> signal ---
            poller_client = cli._client()
            self.assertEqual(session_cred_files[-1],
                             poller_cfg["credentials_file"])
            self.assertNotEqual(session_cred_files[-1], str(missing_default))
            poller_local = make_local(state_root)
            signaler = poll_signal.PollSignaler(
                slot.SlotReader(poller_client, HOST), poller_local,
                now=clock.now)
            out = signaler.signal_once()
            self.assertEqual(out["state"], "ready")
            self.assertIs(out["signaled"], True)
            self.assertEqual(len(s3.puts), baseline_puts)
            self.assertEqual(executions, [])
            self.assertNotIn(slot.claim_key(HOST, OP), s3.objects)
            self.assertNotIn(slot.receipt_key(HOST, OP), s3.objects)
            signal = poller_local.local_signal()
            self.assertEqual(signal["operation_id"], OP)
            self.assertEqual(signal["version_id"], out["version_id"])
            self.assertEqual({g["Key"] for g in s3.gets},
                             {slot.slot_key(HOST)})

            # --- executor half: own helper credentials, own session ---
            os.environ[cli.CREDENTIALS_CONFIG_ENV] = str(executor_cfg_path)
            executor_client = cli._client()
            self.assertEqual(session_cred_files[-1],
                             executor_cfg["credentials_file"])
            executor_local = make_local(state_root)
            # Fake narrowed-session provider: records the exact policy
            # requested for the operation read from the slot, then returns
            # the same fake store (no AWS). Agent must ask exactly once.
            narrowed_policies = []

            def narrowed_client(operation):
                narrowed_policies.append(session_policy.build_session_policy(
                    operation, host_id=HOST))
                return executor_client

            agent = runtime.Agent(
                identity.HostIdentity(HOST, 1),
                slot.SlotReader(executor_client, HOST),
                slot.ApprovalReader(executor_client, HOST),
                claim.ClaimStore(executor_client, HOST),
                executor_local,
                receipt.ReceiptStore(executor_client, HOST),
                counting_observe, now=clock.now, monotonic=clock.monotonic,
                session_policy_client_factory=narrowed_client)
            delivery_row = agent.slot.read()
            result = agent.process(delivery_row)
            self.assertEqual(result["state"], "succeeded")
            self.assertEqual(executions, [OP])
            self.assertEqual(len(narrowed_policies), 1)
            expected_policy = session_policy.build_session_policy(
                delivery_row.operation, host_id=HOST)
            self.assertEqual(narrowed_policies[0], expected_policy)
            flat = json.dumps(narrowed_policies[0])
            self.assertNotIn(OTHER_OP, flat)
            self.assertIn(slot.claim_key(HOST, OP), flat)
            self.assertIn(slot.receipt_key(HOST, OP), flat)
            for row in narrowed_policies[0]["Statement"]:
                for resource in row["Resource"]:
                    self.assertNotIn("*", resource)
            self.assertIn(slot.claim_key(HOST, OP), s3.objects)
            self.assertIn(slot.receipt_key(HOST, OP), s3.objects)

            # --- second pass, unchanged slot: no re-signal, no re-run ---
            again = signaler.signal_once()
            self.assertEqual(again["state"], "ready")
            self.assertIs(again["signaled"], False)
            replay = agent.process(delivery_row)
            self.assertEqual(replay["state"], "quarantined")
            self.assertEqual(executions, [OP])
            self.assertEqual(len(narrowed_policies), 1)
            self.assertEqual(len(s3.objects[slot.claim_key(HOST, OP)]), 1)
            self.assertEqual(len(s3.objects[slot.receipt_key(HOST, OP)]), 1)

        self.assertEqual(set(session_services), {"s3"})
        self.assertNotIn("ssm", session_services)
        self.assertNotIn("ssmmessages", session_services)
        self.assertEqual(session_services.count("ssm"), 0)
        self.assertFalse(missing_default.exists())
        self.assertEqual(signer_count(base / "poller", "poller"), 1)
        self.assertEqual(signer_count(base / "executor", "executor"), 1)

    @unittest.skipUnless(os.name == "posix",
                         "two-UID shared-state variant is POSIX-only; "
                         "existing SharedStateTwoUidTests skips honestly "
                         "on Windows")
    def test_two_uid_variant_when_posix_root_available(self):
        if os.geteuid() != 0:
            self.skipTest(
                "requires WSL/root euid 0; existing two-UID test "
                "test_bci_host_agent.SharedStateTwoUidTests is the variant")
        import test_bci_host_agent as existing
        case = existing.SharedStateTwoUidTests(
            "test_root_stage_shared_state_two_uids_observe_stage_observe")
        case.debug()


class SsmMeterTests(unittest.TestCase):
    AS_OF = "2026-12-16T12:00:00+00:00"

    def _events(self):
        def at(days_ago, name="SendCommand", source="ssm.amazonaws.com"):
            when = NOW - dt.timedelta(days=days_ago)
            return {"eventTime": when.isoformat(), "eventSource": source,
                    "eventName": name}
        return {"Records": [
            at(1), at(2), at(6), at(10), at(29), at(31),
            at(1, name="StartSession"),
            at(1, source="ec2.amazonaws.com"),
        ]}

    def test_windows_baseline_and_cost_delta(self):
        costs = [
            {"date": (NOW - dt.timedelta(days=1)).isoformat(),
             "service": "Amazon Simple Systems Manager", "cost_usd": "1.5"},
            {"date": (NOW - dt.timedelta(days=20)).isoformat(),
             "service": "ssm.amazonaws.com", "cost_amount": "2.25"},
            {"date": (NOW - dt.timedelta(days=40)).isoformat(),
             "service": "Amazon Simple Systems Manager", "cost_usd": "100"},
            {"date": (NOW - dt.timedelta(days=1)).isoformat(),
             "service": "Amazon EC2", "cost_usd": "50"},
        ]
        report = meter.usage_report(self._events(), as_of=self.AS_OF,
                                    costs_document=costs)
        self.assertEqual(report["windows"]["7"]["send_command"], 3)
        self.assertEqual(report["windows"]["7"]["ssm_events"], 4)
        self.assertEqual(report["windows"]["7"]["start_session"], 1)
        self.assertEqual(report["windows"]["7"]["ssm_cost_usd"], "1.5")
        self.assertEqual(report["windows"]["30"]["send_command"], 5)
        self.assertEqual(report["windows"]["30"]["ssm_events"], 6)
        self.assertEqual(report["windows"]["30"]["ssm_cost_usd"], "3.75")
        self.assertEqual(report["baseline"]["send_command_30d"], 8006)
        self.assertEqual(report["baseline"]["cost_usd_30d"], "16.214")
        self.assertEqual(report["delta_30d"],
                         {"send_command": -8001, "cost_usd": "-12.464"})

    def test_window_boundaries_end_inclusive_start_exclusive(self):
        def ev(when):
            return {"eventTime": when.isoformat(),
                    "eventSource": "ssm.amazonaws.com",
                    "eventName": "SendCommand"}
        events = [ev(NOW), ev(NOW - dt.timedelta(days=7)),
                  ev(NOW - dt.timedelta(days=30))]
        report = meter.usage_report(events, as_of=self.AS_OF)
        self.assertEqual(report["windows"]["7"]["send_command"], 1)
        self.assertEqual(report["windows"]["30"]["send_command"], 2)

    def test_meter_cli_offline(self):
        path = Path(tempfile.mkdtemp()) / "events.json"
        path.write_text(json.dumps(self._events()))
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = meter.main(["--events", str(path), "--as-of", self.AS_OF])
        self.assertEqual(code, 0)
        report = json.loads(stdout.getvalue())
        self.assertEqual(report["windows"]["30"]["send_command"], 5)
        text = (AGENT_DIR / "host_agent_ssm_meter.py").read_text(
            encoding="utf-8")
        self.assertNotIn("import boto3", text)
        self.assertNotIn(".client(", text)


if __name__ == "__main__":
    unittest.main()
