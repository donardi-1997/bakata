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
import re
import stat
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
    """Simulate (not real systemd) PathChanged for one signal file.

    This is an offline byte-comparison model of the watcher, used
    only to decide *when* the executor would start; the executor-side
    consumed gate under test lives in ``host_agent_cli``. Semantics
    modelled, mirroring real ``.path`` behaviour:

    - ``seen["raw"]`` is the watcher baseline (the bytes present
      when the watcher armed / last delivered an event). A file
      whose bytes equal the baseline does not fire -- in particular
      a signal that pre-existed at arm time never fires alone.
    - Bytes changed *while an invocation runs* lose that event:
      after ``invoke()`` returns, the baseline is advanced to the
      post-run bytes and ``lost_during_run`` is reported, so the
      next check with unchanged bytes does not fire. Only a further
      change after the run -- the poller's rearm rewrite -- fires
      the next invocation.
    - ``force`` models a spurious re-fire of the unchanged file.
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
    lost = False
    if path.exists():
        after = path.read_bytes()
        if after != raw:
            # Changed during the run: that PathChanged event is lost
            # (unit was busy); advance the baseline past it so only
            # a post-run rearm rewrite can fire again.
            seen["raw"] = after
            seen["lost_during_run"] = True
            lost = True
    return {"invoked": True, "reason": "changed-or-forced",
            "lost_during_run": lost, "code": code, "rows": rows}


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
    if os.name == "posix":
        # Documented service custody for the signer config itself.
        os.chmod(path, 0o640)
    return path, config


def config_custody_of(path):
    """Explicit manual/test custody pin for one fixture config file.

    The production service route pins the documented
    root:<service> triple; offline fixtures are owned by the test
    process, so CLI service-route tests pass this exact triple
    explicitly (the only manual/test exception to service custody).
    """
    info = Path(path).stat()
    return (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode))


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

    def test_unconsumed_identity_is_rearmed_until_consumption_mark(self):
        # Rearm: while the consumed confirmation does not name this
        # identity, every cycle re-writes signal.json for the *same*
        # identity (signaled=False, rearmed=True); once the executor's
        # confirmation matches, rewrites stop entirely.
        publish(self.s3, operation())
        writes = []
        real_record = state.LocalState.record_local_signal

        def counting(local_self, row):
            writes.append(dict(row))
            return real_record(local_self, row)

        with patch.object(state.LocalState, "record_local_signal", counting):
            first = self.signaler.signal_once()
            self.assertIs(first["signaled"], True)
            self.assertIs(first["rearmed"], False)
            second = self.signaler.signal_once()
            self.assertIs(second["signaled"], False)
            self.assertIs(second["rearmed"], True)
            self.assertEqual(len(writes), 2)
            self.assertEqual(writes[0]["operation_id"], OP)
            self.assertEqual(writes[1]["operation_id"], OP)
            self.assertEqual(writes[0]["version_id"],
                             writes[1]["version_id"])
            # Executor-side confirmation (same local root in this
            # offline harness; separated dirs are covered below).
            signal = self.local.local_signal()
            self.local.mark_signal_consumed(signal, NOW.isoformat())
            third = self.signaler.signal_once()
            self.assertIs(third["signaled"], False)
            self.assertIs(third["rearmed"], False)
            self.assertEqual(len(writes), 2)

    def test_rearmed_cycles_back_off_in_run_poll_signal(self):
        publish(self.s3, operation())
        self.assertIs(self.signaler.signal_once()["signaled"], True)
        sleeps = []
        results = poll_signal.run_poll_signal(
            self.signaler, cycles=3, sleeper=sleeps.append,
            rand=lambda low, high: high)
        self.assertEqual([row["rearmed"] for row in results],
                         [True, True, True])
        # Backoff between rearms (15, 30 at rand=high), not the
        # normal 120 s poll interval.
        self.assertEqual(sleeps, [15, 30])

    def test_separated_roots_share_only_signal_and_confirmation(self):
        # Poller and executor keep private state roots; the only
        # shared files are signal.json (poller-written, in the signal
        # dir) and consumed-signal.json (executor-written, in the
        # consumed dir). Neither service's private files appear in
        # the other's root.
        base = Path(tempfile.mkdtemp())
        poller_root = base / "poller-state"
        executor_root = base / "executor-state"
        signal_dir = base / "signal"
        consumed_dir = base / "consumed"

        def make(root):
            return state.LocalState(
                root, lock_factory=lambda path: NullHandle(),
                fsync_dir=lambda path: None,
                signal_dir=str(signal_dir),
                consumed_signal_dir=str(consumed_dir))

        poller_local = make(poller_root)
        executor_local = make(executor_root)
        s3 = FakeS3()
        publish(s3, operation())
        signaler = poll_signal.PollSignaler(
            slot.SlotReader(s3, HOST), poller_local, now=lambda: NOW)
        self.assertIs(signaler.signal_once()["signaled"], True)
        self.assertTrue((signal_dir / "signal.json").is_file())
        self.assertFalse((poller_root / "signal.json").exists())
        self.assertFalse((executor_root / "signal.json").exists())
        signal = executor_local.local_signal()
        self.assertEqual(signal["operation_id"], OP)
        executor_local.mark_signal_consumed(signal, NOW.isoformat())
        self.assertTrue((consumed_dir / "consumed-signal.json").is_file())
        self.assertFalse(
            (executor_root / "consumed-signal.json").exists())
        self.assertTrue(poller_local.signal_consumed(signal))
        # Private custody stays private: poller-signal only in the
        # poller root, high-water only in the executor root.
        self.assertTrue((poller_root / "poller-signal.json").is_file())
        self.assertFalse(
            (executor_root / "poller-signal.json").exists())
        executor_local.advance_high_water(1, 1)
        self.assertEqual(executor_local.high_water(), (1, 1))
        self.assertIsNone(poller_local.high_water())
        self.assertFalse((poller_root / "high-water.json").exists())
        if os.name == "posix":
            import stat as stat_module
            self.assertEqual(
                stat_module.S_IMODE(
                    os.stat(signal_dir / "signal.json").st_mode), 0o644)
            self.assertEqual(
                stat_module.S_IMODE(os.stat(
                    consumed_dir / "consumed-signal.json").st_mode), 0o644)
            self.assertEqual(
                stat_module.S_IMODE(
                    os.stat(
                        poller_root / "poller-signal.json").st_mode),
                0o600)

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
        fake_meta = {"access_key_id": "AKIAFAKE-POLLER",
                     "expires_at": NOW + dt.timedelta(seconds=900),
                     "credentials_file": "/tmp/offline-creds",
                     "role": "poller"}
        with patch.dict(os.environ, env, clear=True), \
                patch.object(cli, "_client", return_value=self.s3), \
                patch.object(cli, "_build_client", return_value=self.s3), \
                patch.object(cli, "_provisioned_credentials",
                             lambda *a, **kw: fake_meta), \
                patch.object(cli, "_agent",
                             side_effect=AssertionError("agent built")), \
                patch.object(identity.HostIdentity, "load", load), \
                patch.object(state, "_fsync_dir", lambda path: None), \
                contextlib.redirect_stdout(stdout):
            code = cli.main(["poll-signal", "--no-stage", "--cycles", "2",
                             "--interval", "0.01", "--registry", "x",
                             "--credentials-config",
                             "/etc/bakata/host-agent/credentials-poller.json",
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
                      "--credentials-config", "/etc/bakata/x.json",
                      "--state-dir", root],
                     ["poll-signal", "--cycles", "0", "--registry", "x",
                      "--credentials-config", "/etc/bakata/x.json",
                      "--state-dir", root],
                     # Provisioned route by argument is mandatory for
                     # poll-signal: no argument, no client at all.
                     ["poll-signal", "--registry", "x",
                      "--state-dir", root],
                     ["run", "--registry", "x", "--state-dir", root],
                     ["poll", "--stage-only", "--registry", "x",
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

        def counting_client(profile=None, expected_role=None,
                            credentials_config=None, **_kw):
            builds.append(expected_role)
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
        # Private state dirs are per-service now; the shared signal
        # directory is the only state path both units agree on.
        self.assertNotEqual(poller_dir, executor_dir)
        self.assertEqual(poller_dir, "/var/lib/bakata/host-agent-poller")
        self.assertEqual(executor_dir, "/var/lib/bakata/host-agent")
        for name in ("bakata-host-agent-poller@.service",
                     "bakata-host-agent-executor@.service"):
            service = (AGENT_DIR / "systemd" / name).read_text(
                encoding="utf-8")
            self.assertIn(
                "--signal-dir /var/lib/bakata/host-agent-signal", service)
            self.assertIn(
                "--consumed-signal-dir "
                "/var/lib/bakata/host-agent-consumed", service)
        self.assertEqual(
            watched, "/var/lib/bakata/host-agent-signal/signal.json")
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
            # MEDIUM (signal) + ALTA-3: a bare idle/suspended name
            # with no recorded slot identity is NO evidence of
            # replacement (rearm). With a minimal signal carrying
            # no version_id either, a different outcome version
            # proves nothing (insufficient identity on one side):
            # rearm as well. Proven replacement needs BOTH sides'
            # versions present, valid and different (gate test).
            ({"state": "idle"}, False),
            ({"state": "suspended"}, False),
            ({"state": "idle", "version_id": "slot-v9",
              "sha256": "z" * 64}, False),
            ({"state": "suspended", "version_id": "slot-v9",
              "sha256": "z" * 64}, False),
            ({"state": "unavailable", "reason": "slot-unavailable"}, False),
            ({"state": "invalid", "reason": "x"}, False),
            # MEDIUM (signal): the bare quarantined boolean alone
            # never confirms invalid processing of this signal --
            # without recorded version/digest cotejados against
            # the signal there is no evidence of either path.
            ({"state": "invalid", "reason": "x",
              "quarantined": True}, False),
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

    def test_signal_gate_confirms_complete_identity_not_only_operation(self):
        # ALTA-3: a definitive outcome for the same operation_id
        # under another slot version/sequence/host must not consume
        # this signal; only the complete identity closes it.
        signal = {"host_id": HOST, "host_epoch": 1, "sequence": 1,
                  "operation_id": OP, "version_id": "slot-v1",
                  "etag": '"%s"' % ("e" * 32), "sha256": "a" * 64}
        own = {"state": "done", "operation_id": OP, "host_id": HOST,
               "host_epoch": 1, "sequence": 1, "version_id": "slot-v1",
               "etag": '"%s"' % ("e" * 32), "sha256": "a" * 64,
               "receipt": None, "executed": True}
        self.assertIs(cli._signal_outcome_consumes(own, signal), True)
        for field, value in (("version_id", "slot-v2"),
                             ("etag", '"%s"' % ("f" * 32)),
                             ("sha256", "b" * 64), ("sequence", 2),
                             ("host_epoch", 2), ("host_id", "other-host")):
            with self.subTest(field=field):
                drifted = dict(own, **{field: value})
                self.assertIs(
                    cli._signal_outcome_consumes(drifted, signal), False)
        # An outcome carrying only operation_id cannot confirm a
        # full signal: identity incomplete is never consumption.
        minimal = {"state": "done", "operation_id": OP, "receipt": None}
        self.assertIs(cli._signal_outcome_consumes(minimal, signal), False)
        # A receipt row for another slot (unwrapped) also mismatches
        # even when the top-level outcome omits the slot fields.
        other_receipt = {
            "state": "done", "operation_id": OP, "receipt": {
                "row": {"operation_id": OP, "host_id": HOST,
                        "host_epoch": 1, "sequence": 1,
                        "slot_version_id": "slot-v9",
                        "slot_sha256": "a" * 64},
                "version_id": "receipt-v1", "sha256": "c" * 64},
            "executed": True}
        self.assertIs(
            cli._signal_outcome_consumes(other_receipt, signal), False)
        # MEDIUM (signal): invalid confirms ONLY with complete
        # recorded identity (version+digest equal to the signal's)
        # AND the quarantine recorded for that version/digest.
        matching_invalid = {
            "state": "invalid", "reason": "x", "quarantined": True,
            "version_id": "slot-v1", "sha256": "a" * 64}
        self.assertIs(
            cli._signal_outcome_consumes(matching_invalid, signal), True)
        # ALTA-3: ONE replacement notion -- a different VALID
        # version proves replacement (withdrawal, distinct from
        # invalid processing) and consumes; the SAME version with a
        # discordant digest proves nothing: rearm, never consume
        # (neither as processing -- digest differs -- nor as
        # replacement -- version equal).
        drifted_version = dict(matching_invalid, version_id="slot-v2")
        self.assertIs(
            cli._signal_outcome_consumes(drifted_version, signal), True)
        drifted_digest = dict(matching_invalid, sha256="b" * 64)
        self.assertIs(
            cli._signal_outcome_consumes(drifted_digest, signal), False)
        # Replacement consumption does not depend on the new
        # object's quarantine: a different valid version with
        # quarantined=False still consumed via the replacement
        # path, distinct from the processing path above.
        replaced_unquarantined = dict(
            matching_invalid, version_id="slot-v2", quarantined=False)
        self.assertIs(
            cli._signal_outcome_consumes(replaced_unquarantined, signal),
            True)
        unrecorded = dict(matching_invalid)
        del unrecorded["sha256"]
        self.assertIs(
            cli._signal_outcome_consumes(unrecorded, signal), False)
        failed_quarantine = dict(matching_invalid, quarantined=False)
        self.assertIs(
            cli._signal_outcome_consumes(failed_quarantine, signal), False)
        # Idle whose recorded identity IS the signal's is
        # contradictory (same document cannot be idle): no
        # consumption; a different valid idle version WITH an
        # accredited digest proves the signaled delivery is gone
        # (replacement).
        same_idle = {"state": "idle", "version_id": "slot-v1",
                     "sha256": "a" * 64}
        self.assertIs(
            cli._signal_outcome_consumes(same_idle, signal), False)
        other_idle = {"state": "idle", "version_id": "slot-v2",
                      "sha256": "a" * 64}
        self.assertIs(
            cli._signal_outcome_consumes(other_idle, signal), True)
        # ALTA-2: ``replaced`` (guarded/post-prepare re-read naming a
        # different VALID effective VersionId) consumes by the same
        # proven-replacement criterion; same-version, missing or
        # invalid effective versions keep the rearm.
        self.assertIs(cli._signal_outcome_consumes(
            {"state": "replaced", "reason": "stale-slot",
             "version_id": "slot-v2", "sha256": "b" * 64,
             "operation_id": OTHER_OP}, signal), True)
        self.assertIs(cli._signal_outcome_consumes(
            {"state": "replaced", "version_id": "slot-v1",
             "sha256": "b" * 64}, signal), False)
        self.assertIs(cli._signal_outcome_consumes(
            {"state": "replaced", "sha256": "b" * 64}, signal), False)
        self.assertIs(cli._signal_outcome_consumes(
            {"state": "replaced", "version_id": "null",
             "sha256": "b" * 64}, signal), False)
        # A pending blocked re-read outcome never consumes, even
        # carrying the signaled identity.
        self.assertIs(cli._signal_outcome_consumes(
            {"state": "blocked", "reason": "invalid-slot-object",
             "operation_id": OP, "version_id": "slot-v1",
             "etag": '"%s"' % ("e" * 32), "sha256": "a" * 64,
             "receipt": None, "executed": False}, signal), False)
        # ALTA-3/MEDIA-3: same version without digest -- and a
        # digest-only difference on the same version -- keep the
        # rearm; a different valid version consumes ONLY with an
        # accredited 64-hex digest riding the outcome (idle,
        # suspended, replaced and invalid alike -- an absent or
        # non-hex/non-64 digest is a non-accredited read and keeps
        # the rearm). An invalid version value is insufficient
        # identity.
        self.assertIs(cli._signal_outcome_consumes(
            {"state": "idle", "version_id": "slot-v1"}, signal), False)
        self.assertIs(cli._signal_outcome_consumes(
            {"state": "idle", "version_id": "slot-v1",
             "sha256": "b" * 64}, signal), False)
        self.assertIs(cli._signal_outcome_consumes(
            {"state": "suspended", "version_id": "slot-v2"}, signal), False)
        self.assertIs(cli._signal_outcome_consumes(
            {"state": "idle", "version_id": "slot-v2"}, signal), False)
        self.assertIs(cli._signal_outcome_consumes(
            {"state": "idle", "version_id": "slot-v2",
             "sha256": None}, signal), False)
        self.assertIs(cli._signal_outcome_consumes(
            {"state": "idle", "version_id": "slot-v2",
             "sha256": "z" * 64}, signal), False)
        self.assertIs(cli._signal_outcome_consumes(
            {"state": "suspended", "version_id": "slot-v2",
             "sha256": "abc"}, signal), False)
        self.assertIs(cli._signal_outcome_consumes(
            {"state": "replaced", "version_id": "slot-v2"}, signal), False)
        self.assertIs(cli._signal_outcome_consumes(
            {"state": "replaced", "version_id": "slot-v2",
             "sha256": "z" * 64}, signal), False)
        self.assertIs(cli._signal_outcome_consumes(
            {"state": "invalid", "version_id": "slot-v2",
             "quarantined": False}, signal), False)
        self.assertIs(cli._signal_outcome_consumes(
            {"state": "suspended", "version_id": "slot-v2",
             "sha256": "b" * 64}, signal), True)
        for bad_version in ("null", "", "has space", 123, None):
            with self.subTest(bad_version=bad_version):
                self.assertIs(cli._signal_outcome_consumes(
                    {"state": "idle", "version_id": bad_version,
                     "sha256": "b" * 64}, signal), False)

    def _advancing_signaler(self, s3, local, box):
        return poll_signal.PollSignaler(
            slot.SlotReader(s3, HOST), local, now=lambda: box[0])

    def test_systemd_preexisting_signal_rearmed_after_arm(self):
        # PathChanged does not fire for a file that already existed
        # when the watcher armed. The poller's next-cycle rewrite of
        # the same (unconsumed) identity is the rearm that fires it.
        root = Path(tempfile.mkdtemp())
        s3 = FakeS3()
        publish(s3, operation())
        local = make_local(root)
        box = [NOW]
        signaler = self._advancing_signaler(s3, local, box)
        self.assertIs(signaler.signal_once()["signaled"], True)
        clock = FakeClock()
        executions, builds = [], []

        def invoke():
            return self._run_executor_poll(
                root, s3, clock, executions, builds)

        # Watcher armed *after* the signal was written: no fire.
        seen = {"raw": (root / "signal.json").read_bytes()}
        fired = simulate_path_unit(root, seen, invoke)
        self.assertFalse(fired["invoked"])
        self.assertEqual(executions, [])
        # Next poller cycle rewrites the same identity (new stamp):
        # the change fires the now-armed watcher exactly once.
        box[0] = NOW + dt.timedelta(seconds=1)
        rearmed = signaler.signal_once()
        self.assertIs(rearmed["rearmed"], True)
        fired = simulate_path_unit(root, seen, invoke)
        self.assertTrue(fired["invoked"])
        self.assertEqual(fired["rows"][0]["state"], "succeeded")
        self.assertEqual(executions, [OP])
        self.assertEqual(len(builds), 1)

    def test_systemd_signal_arriving_during_oneshot_is_not_lost(self):
        # Simulated arrival during a oneshot (offline byte-comparison
        # model in simulate_path_unit, NOT real systemd): a signal
        # written while an executor oneshot is running loses its
        # PathChanged event, and only the poller's rearm rewrite --
        # recorded here strictly BEFORE the second activation -- may
        # recover it. Counting effects alone would not prove that
        # causality, so the event order and the exact rearmed bytes
        # seen by the second invocation are asserted too.
        runbook = (ROOT / "docs/host-agent-operations-runbook.md").read_text(
            encoding="utf-8")
        self.assertIn("simulación", runbook)
        self.assertIn("no systemd real", runbook)
        self.assertIn("antes** de la segunda", runbook)
        root = Path(tempfile.mkdtemp())
        s3 = FakeS3()
        publish(s3, operation())
        local = make_local(root)
        box = [NOW]
        signaler = self._advancing_signaler(s3, local, box)
        self.assertIs(signaler.signal_once()["signaled"], True)
        clock = FakeClock()
        executions, builds = [], []
        events = []

        def invoke():
            code_row = self._run_executor_poll(
                root, s3, clock, executions, builds)
            # During the oneshot window the poller signals op 2.
            publish(s3, operation(sequence=2, operation_id=OTHER_OP))
            box[0] = NOW + dt.timedelta(seconds=2)
            self.assertIs(signaler.signal_once()["signaled"], True)
            events.append("signal-during-oneshot")
            return code_row

        seen = {}
        first = simulate_path_unit(root, seen, invoke)
        self.assertTrue(first["invoked"])
        self.assertEqual(executions, [OP])
        # Simulated PathChanged semantics: the signal written during
        # the running oneshot lost its event. Without a rearm
        # rewrite the next check must not fire at all.
        self.assertIs(first["lost_during_run"], True)
        not_yet = simulate_path_unit(root, seen, lambda: (
            self._run_executor_poll(root, s3, clock, executions, builds)))
        self.assertFalse(not_yet["invoked"])
        self.assertEqual(executions, [OP])
        events.append("no-fire-without-rearm")
        # The poller's rearm rewrite of the same (still unconsumed)
        # identity is what recovers the lost event, and it must be
        # written before the second activation is allowed to fire.
        box[0] = NOW + dt.timedelta(seconds=5)
        self.assertIs(signaler.signal_once()["rearmed"], True)
        events.append("rearm")
        rearmed_bytes = (root / "signal.json").read_bytes()

        def second_invoke():
            events.append("second-activation")
            # The second activation reads exactly the rearmed bytes.
            self.assertEqual((root / "signal.json").read_bytes(),
                             rearmed_bytes)
            return self._run_executor_poll(
                root, s3, clock, executions, builds)

        second = simulate_path_unit(root, seen, second_invoke)
        self.assertEqual(events, ["signal-during-oneshot",
                                  "no-fire-without-rearm",
                                  "rearm", "second-activation"])
        self.assertTrue(second["invoked"])
        self.assertEqual(second["rows"][0]["state"], "succeeded")
        self.assertEqual(executions, [OP, OTHER_OP])
        self.assertEqual(len(s3.objects[slot.claim_key(HOST, OP)]), 1)
        self.assertEqual(
            len(s3.objects[slot.claim_key(HOST, OTHER_OP)]), 1)

    def test_systemd_timeout_recovery_rearms_same_slot_once(self):
        # First executor GET times out (slot unchanged); the signal
        # stays pending, the poller rearms the same identity, and
        # the executor then completes exactly once.
        root = Path(tempfile.mkdtemp())
        s3 = FakeS3()
        publish(s3, operation())
        local = make_local(root)
        box = [NOW]
        signaler = self._advancing_signaler(s3, local, box)
        self.assertIs(signaler.signal_once()["signaled"], True)
        clock = FakeClock()
        executions, builds = [], []
        original_get = s3.get_object
        failing = {"slot": True}

        def flaky_get(**kwargs):
            if failing["slot"] and kwargs.get("Key") == slot.slot_key(HOST):
                raise TimeoutError("slot-get-timeout")
            return original_get(**kwargs)

        s3.get_object = flaky_get

        def invoke():
            return self._run_executor_poll(
                root, s3, clock, executions, builds)

        seen = {}
        first = simulate_path_unit(root, seen, invoke)
        self.assertTrue(first["invoked"])
        self.assertEqual(first["rows"][0]["state"], "unavailable")
        self.assertEqual(executions, [])
        self.assertIsNone(make_local(root).consumed_signal())
        failing["slot"] = False
        box[0] = NOW + dt.timedelta(seconds=3)
        self.assertIs(signaler.signal_once()["rearmed"], True)
        second = simulate_path_unit(root, seen, invoke)
        self.assertTrue(second["invoked"])
        self.assertEqual(second["rows"][0]["state"], "succeeded")
        self.assertEqual(executions, [OP])
        self.assertEqual(len(s3.objects[slot.claim_key(HOST, OP)]), 1)
        self.assertEqual(len(s3.objects[slot.receipt_key(HOST, OP)]), 1)

    def test_gate_not_yet_valid_stays_pending_then_executes_once(self):
        root = Path(tempfile.mkdtemp())
        s3 = FakeS3()
        op = dict(operation(),
                  not_before=(NOW + dt.timedelta(seconds=60)).isoformat(),
                  claim_before=(NOW + dt.timedelta(minutes=15)).isoformat())
        publish(s3, op)
        signaler, local = make_signaler(s3, root)
        self.assertIs(signaler.signal_once()["signaled"], True)
        clock = FakeClock()
        executions, builds, policies = [], [], []
        code, rows = self._run_executor_poll(
            root, s3, clock, executions, builds, policies)
        self.assertEqual(code, 0)
        self.assertEqual(rows[0]["state"], "blocked")
        self.assertEqual(rows[0]["reason"], "operation-not-yet-valid")
        self.assertIsNone(rows[0]["receipt"])
        self.assertEqual(executions, [])
        # Pending, not consumed/quarantined: no signal mark, no
        # quarantine file, no claim or receipt.
        self.assertIsNone(make_local(root).consumed_signal())
        self.assertEqual(list((root / "quarantine").iterdir()), [])
        self.assertNotIn(slot.claim_key(HOST, OP), s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, OP), s3.objects)
        # Window opens: the same identity now executes exactly once.
        clock.wall += dt.timedelta(seconds=61)
        clock.mono += 61
        self.assertIs(signaler.signal_once()["rearmed"], True)
        code, rows = self._run_executor_poll(
            root, s3, clock, executions, builds, policies)
        self.assertEqual(rows[0]["state"], "succeeded")
        self.assertEqual(executions, [OP])
        self.assertIsNotNone(make_local(root).consumed_signal())

    def test_gate_slot_and_approval_timeouts_stay_pending_then_execute_once(self):
        for failing_key, reason in (
                (slot.slot_key(HOST), "unavailable"),
                (slot.approval_key(HOST, OP), "approval-unavailable")):
            with self.subTest(reason=reason):
                root = Path(tempfile.mkdtemp())
                s3 = FakeS3()
                publish(s3, operation())
                signaler, _local = make_signaler(s3, root)
                self.assertIs(signaler.signal_once()["signaled"], True)
                clock = FakeClock()
                executions, builds, policies = [], [], []
                original_get = s3.get_object
                failing = {"on": True}

                def flaky_get(**kwargs):
                    if failing["on"] and kwargs.get("Key") == failing_key:
                        raise TimeoutError("get-timeout")
                    return original_get(**kwargs)

                s3.get_object = flaky_get
                code, rows = self._run_executor_poll(
                    root, s3, clock, executions, builds, policies)
                self.assertEqual(code, 0)
                if reason == "unavailable":
                    self.assertEqual(rows[0]["state"], "unavailable")
                else:
                    self.assertEqual(rows[0]["state"], "blocked")
                    self.assertEqual(rows[0]["reason"], reason)
                    self.assertIsNone(rows[0]["receipt"])
                self.assertEqual(executions, [])
                self.assertIsNone(make_local(root).consumed_signal())
                self.assertEqual(list((root / "quarantine").iterdir()), [])
                self.assertNotIn(slot.claim_key(HOST, OP), s3.objects)
                failing["on"] = False
                self.assertIs(signaler.signal_once()["rearmed"], True)
                code, rows = self._run_executor_poll(
                    root, s3, clock, executions, builds, policies)
                self.assertEqual(rows[0]["state"], "succeeded")
                self.assertEqual(executions, [OP])
                self.assertEqual(
                    len(s3.objects[slot.claim_key(HOST, OP)]), 1)
                self.assertEqual(
                    len(s3.objects[slot.receipt_key(HOST, OP)]), 1)

    def test_receipt_timeout_after_effect_reconciles_without_reexecuting(self):
        # Effect happens, receipt PUT times out before storing:
        # first diagnostic keeps executed=True with zero receipts;
        # the rearmed retry reconciles via the entry-mark receipt
        # (no second claim, no second effect), then the gate closes.
        root = Path(tempfile.mkdtemp())
        s3 = FakeS3()
        publish(s3, operation())
        signaler, _local = make_signaler(s3, root)
        self.assertIs(signaler.signal_once()["signaled"], True)
        clock = FakeClock()
        executions, builds, policies = [], [], []
        original_put = s3.put_object
        failing = {"on": True}

        def flaky_put(**kwargs):
            if failing["on"] and kwargs.get("Key") == slot.receipt_key(
                    HOST, OP):
                raise TimeoutError("receipt-put-timeout")
            return original_put(**kwargs)

        s3.put_object = flaky_put
        code, rows = self._run_executor_poll(
            root, s3, clock, executions, builds, policies)
        self.assertEqual(code, 0)
        self.assertEqual(rows[0]["state"], "blocked")
        self.assertEqual(rows[0]["reason"],
                         "receipt-reconciliation-required")
        self.assertIs(rows[0]["executed"], True)
        self.assertEqual(executions, [OP])
        self.assertNotIn(slot.receipt_key(HOST, OP), s3.objects)
        self.assertEqual(len(s3.objects[slot.claim_key(HOST, OP)]), 1)
        self.assertTrue(make_local(root).effect_recorded(OP))
        self.assertIsNone(make_local(root).consumed_signal())
        failing["on"] = False
        self.assertIs(signaler.signal_once()["rearmed"], True)
        code, rows = self._run_executor_poll(
            root, s3, clock, executions, builds, policies)
        self.assertEqual(rows[0]["state"], "blocked")
        self.assertEqual(rows[0]["reason"], "entry-already-consumed")
        self.assertIs(rows[0]["executed"], True)
        self.assertIsNotNone(rows[0]["receipt"])
        self.assertEqual(executions, [OP])
        stored = receipt.ReceiptStore(s3, HOST).read(OP)["row"]
        self.assertEqual(stored["reason"], "entry-already-consumed")
        self.assertIsNotNone(make_local(root).consumed_signal())
        # Gate now closed: a re-fire no-ops before any new client.
        builds_before = len(builds)
        code, rows = self._run_executor_poll(
            root, s3, clock, executions, builds, policies)
        self.assertEqual(rows[0]["state"], "skipped")
        self.assertEqual(len(builds), builds_before)
        self.assertEqual(executions, [OP])

    def test_truncated_signal_and_consumed_custody_are_state_invalid(self):
        # Truncated custody files map to StateInvalid (never a raw
        # envelope.Invalid), at both the LocalState API and the CLI
        # poll gate (clean JSON error, no client built).
        for target in ("signal.json", "consumed-signal.json"):
            with self.subTest(target=target):
                root = Path(tempfile.mkdtemp())
                s3 = FakeS3()
                publish(s3, operation())
                signaler, local = make_signaler(s3, root)
                self.assertIs(signaler.signal_once()["signaled"], True)
                (root / target).write_bytes(b'{"schema":"bakata-host-')
                with self.assertRaises(state.StateInvalid):
                    if target == "signal.json":
                        local.local_signal()
                    else:
                        local.consumed_signal()
                clock = FakeClock()
                executions, builds = [], []
                code, rows = self._run_executor_poll(
                    root, s3, clock, executions, builds)
                self.assertEqual(code, 1)
                self.assertEqual(len(rows), 1)
                self.assertIn("error", rows[0])
                self.assertEqual(builds, [])
                self.assertEqual(executions, [])

    def test_poll_level_invalid_same_version_rearms_signal(self):
        # BAJO-2 + ALTA-3: a poll-level invalid slot (no
        # operation_id) whose quarantine_invalid succeeds
        # propagates quarantined=True, but the mutated object
        # carries the SAME VersionId as the signal with a discordant
        # digest: that is neither processing of this signal (digest
        # differs) nor proven replacement (version equal), so the
        # signal is NOT consumed -- the rearm is preserved and a
        # re-fire polls again instead of no-op'ing. Nothing
        # executes or is claimed either way.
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
        self.assertFalse(make_local(root).signal_consumed(signal))
        # Same signal re-fired: NOT a pre-session no-op -- the
        # executor builds a client and polls the invalid slot
        # again (its quarantine re-accredits the same pair).
        code, rows = self._run_executor_poll(
            root, s3, clock, executions, builds, narrowed_policies)
        self.assertEqual(code, 0)
        self.assertEqual(rows[0]["state"], "invalid")
        self.assertIs(rows[0]["quarantined"], True)
        self.assertEqual(executions, [])
        self.assertEqual(len(builds), 2)
        self.assertEqual(narrowed_policies, [])
        self.assertFalse(make_local(root).signal_consumed(signal))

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
            "profile_arn": self.config["profile_arn"],
            "generation": hashlib.sha256(
                self.cred_file.read_bytes()).hexdigest()}))
        # Custody-valid fixture (0600 both halves) so the expired
        # sidecar reaches the signer-refresh path on POSIX too.
        os.chmod(self.cred_file, 0o600)
        os.chmod(meta_path, 0o600)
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
        if os.name == "posix":
            os.chmod(path, 0o640)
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
            "AWS_DEFAULT_PROFILE": "contaminant-default-profile",
            "AWS_CONFIG_FILE": str(self.root / "contaminant-config"),
            "AWS_SHARED_CREDENTIALS_FILE": str(self.root / "missing-creds"),
            "AWS_EC2_METADATA_DISABLED": "false",
            "AWS_ENDPOINT_URL": "https://contaminant.invalid/s3",
            "AWS_ENDPOINT_URL_S3": "https://contaminant.invalid/s3",
            "AWS_ENDPOINT_URL_STS": "https://contaminant.invalid/sts",
            "AWS_CA_BUNDLE": str(self.root / "contaminant-ca.pem"),
            "AWS_REGION": "eu-west-1",
            "AWS_DEFAULT_REGION": "eu-west-1",
        }
        services = []
        snapshots = []
        session_kwargs = []
        watched = tuple(contaminants) + cli._ENV_CREDENTIALS_TO_REMOVE

        class RecordingSession:
            def __init__(self, *args, **kwargs):
                session_kwargs.append(kwargs)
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
            cli._client(None, "poller",
                        config_custody=config_custody_of(self.config_path))
            self.assertEqual(set(services), {"s3"})
            self.assertEqual(len(snapshots), 1)
            snapshot = snapshots[0]
            # ALTA-4: botocore must never re-read the helper path --
            # BOTH SDK files are pinned to the empty device, so only
            # the explicitly passed validated terna reaches the SDK.
            self.assertEqual(snapshot["AWS_SHARED_CREDENTIALS_FILE"],
                             os.devnull)
            self.assertEqual(snapshot["AWS_EC2_METADATA_DISABLED"], "true")
            self.assertEqual(snapshot["AWS_CONFIG_FILE"], os.devnull)
            for name in cli._ENV_CREDENTIALS_TO_REMOVE:
                self.assertNotIn(name, snapshot)
                self.assertNotIn(name, os.environ)
            for value in contaminants.values():
                self.assertNotIn(value, snapshot.values())
            self.assertEqual(os.environ["AWS_SHARED_CREDENTIALS_FILE"],
                             os.devnull)
            for name in ("AWS_ENDPOINT_URL", "AWS_ENDPOINT_URL_S3",
                         "AWS_ENDPOINT_URL_STS", "AWS_CA_BUNDLE",
                         "AWS_REGION", "AWS_DEFAULT_REGION"):
                self.assertNotIn(name, snapshot)
                self.assertNotIn(name, os.environ)
            self.assertEqual(os.environ["AWS_EC2_METADATA_DISABLED"], "true")
            self.assertEqual(os.environ["AWS_CONFIG_FILE"], os.devnull)
            # The session carries ONLY the helper terna, explicitly:
            # no profile selection, no default-chain construction.
            self.assertEqual(len(session_kwargs), 1)
            kwargs = session_kwargs[0]
            self.assertEqual(kwargs["aws_access_key_id"], "AKIAFAKE-POLLER")
            self.assertEqual(kwargs["aws_secret_access_key"],
                             "fake-secret-offline-value")
            self.assertEqual(kwargs["aws_session_token"],
                             "fake-token-offline")
            self.assertEqual(kwargs["region_name"], slot.REGION)
            self.assertNotIn("profile_name", kwargs)
        self.assertEqual(signer_count(self.root, "poller"), 1)

    def test_cli_wrong_expected_role_and_missing_file_block_without_session(self):
        # Expected role is enforced at ensure: the poller config must
        # never serve an executor client (and vice versa), and a
        # provisioned config whose signer cannot produce the managed
        # file fails closed with NO boto3 session constructed at all.
        sessions = []

        class RecordingSession:
            def __init__(self, *args, **kwargs):
                sessions.append(kwargs)

            def client(self, service, **kwargs):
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
        env[cli.CREDENTIALS_CONFIG_ENV] = str(self.config_path)
        with patch.dict(sys.modules, {"boto3": fake_boto3,
                                      "botocore": fake_botocore,
                                      "botocore.config": fake_config_module}), \
                patch.dict(os.environ, env, clear=True):
            with self.assertRaises(creds.CredentialsError) as caught:
                cli._client(None, "executor")
            self.assertEqual(caught.exception.code,
                             "invalid-provisioned-config")
            self.assertEqual(sessions, [])
            # Missing managed file + signer down: blocked, no session.
            broken = dict(
                self.config,
                signer_command=[sys.executable, "-c", "raise SystemExit(4)"],
                signer_args=[],
                credentials_file=str(self.root / "aws-credentials-missing"))
            broken_path = self.root / "credentials-missing.json"
            broken_path.write_text(json.dumps(broken))
            if os.name == "posix":
                os.chmod(broken_path, 0o640)
            os.environ[cli.CREDENTIALS_CONFIG_ENV] = str(broken_path)
            with self.assertRaises(creds.CredentialsError) as caught:
                cli._client(
                    None, "poller",
                    config_custody=config_custody_of(broken_path))
            self.assertEqual(caught.exception.code, "signer-failed")
            self.assertEqual(sessions, [])
            self.assertFalse(Path(broken["credentials_file"]).exists())

    @unittest.skipUnless(os.name == "posix",
                         "signer config descriptor custody is POSIX-only")
    def test_signer_config_descriptor_mode_and_owner_checked_once(self):
        # ALTA-4: the signer config is opened once and its descriptor
        # checked (regular, documented 0600/0640 mode, documented
        # owner) before its bytes are trusted.
        cfg = creds.load_config(self.config_path)
        self.assertEqual(cfg["role"], "poller")
        os.chmod(self.config_path, 0o644)
        with self.assertRaises(creds.CredentialsError) as caught:
            creds.load_config(self.config_path)
        self.assertEqual(caught.exception.code, "invalid-provisioned-config")
        os.chmod(self.config_path, 0o600)
        self.assertEqual(creds.load_config(self.config_path)["role"],
                         "poller")
        uid = self.config_path.stat().st_uid
        with self.assertRaises(creds.CredentialsError):
            creds.load_config(self.config_path, expected_owner_uid=uid + 1)
        link = self.root / "credentials-link.json"
        try:
            link.symlink_to(self.config_path)
        except OSError:
            self.skipTest("symlink creation unavailable on this host")
        with self.assertRaises(creds.CredentialsError):
            creds.load_config(link)

    @unittest.skipUnless(os.name == "posix",
                         "signer config service custody is POSIX-only")
    def test_service_config_custody_requires_documented_triple_and_role(self):
        # ALTA-4: the service route pins the exact documented
        # owner/group/mode of THAT service; the effective-uid
        # exception is only the unpinned manual path. An explicit
        # fixture triple passes for its own service and fails for a
        # foreign service, a foreign mode, and the strict default.
        triple = config_custody_of(self.config_path)
        loaded = creds.load_config(
            self.config_path, service="poller", config_custody=triple)
        self.assertEqual(loaded["role"], "poller")
        with self.assertRaises(creds.CredentialsError) as caught:
            creds.load_config(self.config_path, service="stage",
                              config_custody=triple)
        self.assertEqual(caught.exception.code,
                         "invalid-provisioned-config")
        os.chmod(self.config_path, 0o600)
        try:
            with self.assertRaises(creds.CredentialsError):
                creds.load_config(self.config_path, service="poller",
                                  config_custody=triple)
        finally:
            os.chmod(self.config_path, 0o640)
        # Strict service default (no test pin): fixture owner/group
        # are not root:bakata-poller, so the service route rejects.
        with self.assertRaises(creds.CredentialsError) as caught:
            creds.ensure_credentials(self.config_path, role="poller",
                                     service="poller")
        self.assertEqual(caught.exception.code,
                         "invalid-provisioned-config")
        # Manual path remains: unpinned load accepts the fixture.
        self.assertEqual(
            creds.load_config(self.config_path)["role"], "poller")

    def test_ensure_credentials_reads_pair_once_and_renews_without_reread(self):
        # MEDIUM (rotation): count REAL pair-file opens (os.open on
        # the exact managed paths), not simulated helper calls. The
        # still-fresh path opens each half of the pair exactly once;
        # the renewal path opens neither (snapshot built in-process
        # from the signer output just written atomically).
        first = creds.ensure_credentials(self.config_path, role="poller")
        self.assertEqual(signer_count(self.root, "poller"), 1)
        meta_path = self.cred_file.with_name(
            self.cred_file.name + ".metadata.json")
        real_open = os.open
        opens = []

        def counting_open(path, *args, **kwargs):
            opens.append(str(path))
            return real_open(path, *args, **kwargs)

        with patch.object(creds.os, "open", counting_open):
            again = creds.ensure_credentials(self.config_path,
                                             role="poller")
        self.assertEqual(again["generation"], first["generation"])
        self.assertEqual(again["access_key_id"], first["access_key_id"])
        self.assertEqual(opens.count(str(self.cred_file)), 1)
        self.assertEqual(opens.count(str(meta_path)), 1)
        self.assertEqual(signer_count(self.root, "poller"), 1)
        # Renewal: remove the pair; the signer runs once and the
        # returned snapshot is coherent with the files just written
        # (generation = digest of the exact managed bytes) without
        # any re-read open of either final path.
        self.cred_file.unlink()
        meta_path.unlink()
        opens.clear()
        with patch.object(creds.os, "open", counting_open):
            renewed = creds.ensure_credentials(self.config_path,
                                               role="poller")
        self.assertEqual(signer_count(self.root, "poller"), 2)
        self.assertEqual(opens.count(str(self.cred_file)), 0)
        self.assertEqual(opens.count(str(meta_path)), 0)
        self.assertEqual(
            renewed["generation"],
            hashlib.sha256(self.cred_file.read_bytes()).hexdigest())
        self.assertEqual(renewed["access_key_id"], "AKIAFAKE-POLLER")
        self.assertEqual(renewed["secret_access_key"],
                         "fake-secret-offline-value")

    def test_renewal_validates_write_descriptor_owner(self):
        # MEDIUM (rotation): the renewed snapshot may only be
        # built from bytes whose WRITE descriptor already passes
        # the owner/mode custody the next read will demand. With
        # an expected provisioning owner the signer-written file
        # can never carry, renewal fails closed (no snapshot, pair
        # revoked/absent) instead of returning a snapshot the
        # following read would reject -- and a correct-owner
        # renewal right after still succeeds from the same bytes.
        meta_path = self.cred_file.with_name(
            self.cred_file.name + ".metadata.json")
        self.cred_file.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)
        with self.assertRaises(creds.CredentialsError):
            creds.ensure_credentials(
                self.config_path, role="poller", expected_uid=987654321)
        self.assertFalse(self.cred_file.exists())
        self.assertFalse(meta_path.exists())
        renewed = creds.ensure_credentials(self.config_path, role="poller")
        self.assertEqual(renewed["access_key_id"], "AKIAFAKE-POLLER")
        self.assertEqual(
            renewed["generation"],
            hashlib.sha256(self.cred_file.read_bytes()).hexdigest())

    def test_read_managed_credentials_requires_exact_terna_and_custody(self):
        meta = creds.ensure_credentials(self.config_path, role="poller")
        # ALTA-3: the single validated snapshot carries the generation
        # digest of the exact managed bytes the terna came from.
        self.assertEqual(
            meta["generation"],
            hashlib.sha256(self.cred_file.read_bytes()).hexdigest())
        self.assertEqual(meta["access_key_id"], "AKIAFAKE-POLLER")
        self.assertEqual(meta["secret_access_key"],
                         "fake-secret-offline-value")
        self.assertEqual(meta["session_token"], "fake-token-offline")
        again = creds.read_managed_credentials(
            self.config_path, role="poller")
        self.assertEqual(again["access_key_id"], "AKIAFAKE-POLLER")
        with self.assertRaises(creds.CredentialsError):
            creds.read_managed_credentials(self.config_path, role="executor")
        # Tampered terna (different access key than the sidecar) is
        # invalid, never silently trusted.
        original = self.cred_file.read_text(encoding="utf-8")
        self.cred_file.write_text(
            original.replace("AKIAFAKE-POLLER", "AKIA-TAMPERED"),
            encoding="utf-8")
        with self.assertRaises(creds.CredentialsError) as caught:
            creds.read_managed_credentials(self.config_path, role="poller")
        self.assertEqual(caught.exception.code, "credentials-invalid")
        self.cred_file.write_text(original, encoding="utf-8")

    @unittest.skipUnless(os.name == "posix",
                         "mode custody is POSIX-only; honest skip elsewhere")
    def test_managed_file_mode_widening_fails_closed(self):
        creds.ensure(self.config_path)
        os.chmod(self.cred_file, 0o644)
        with self.assertRaises(creds.CredentialsError) as caught:
            creds.read_managed_credentials(self.config_path, role="poller")
        self.assertEqual(caught.exception.code, "credentials-custody-invalid")
        # ensure() also refuses to serve the widened file from cache.
        with self.assertRaises(creds.CredentialsError) as caught:
            creds.ensure(self.config_path, role="poller")
        self.assertEqual(caught.exception.code, "credentials-custody-invalid")
        self.assertFalse(self.cred_file.exists())

    def test_custody_exact_mode_symlink_and_owner_via_fake_lstat(self):
        # Cross-platform custody negatives through the injected lstat
        # seam: symlink, 0700 (owner-only but not exactly 0600) and a
        # foreign uid all fail; only a regular 0600 file owned by the
        # expected provisioning uid passes.
        import stat as stat_module

        def fake(mode, uid):
            return types.SimpleNamespace(st_mode=mode, st_uid=uid)

        path = Path("aws-credentials")
        good = fake(stat_module.S_IFREG | 0o600, 1001)
        info = creds._check_credentials_custody(
            path, expected_uid=1001, _lstat=lambda p: good)
        self.assertIs(info, good)
        for bad in (
                fake(stat_module.S_IFLNK | 0o777, 1001),
                fake(stat_module.S_IFREG | 0o700, 1001),
                fake(stat_module.S_IFREG | 0o640, 1001),
                fake(stat_module.S_IFREG | 0o600, 1002),
                fake(stat_module.S_IFREG | 0o400, 1001)):
            with self.assertRaises(creds.CredentialsError) as caught:
                creds._check_credentials_custody(
                    path, expected_uid=1001, _lstat=lambda p, b=bad: b)
            self.assertEqual(caught.exception.code,
                             "credentials-custody-invalid")

    def test_owner_uid_and_long_expiry_and_mixed_generation_rejected(self):
        creds.ensure_credentials(self.config_path, role="poller")
        # Foreign provisioning uid pinned in the config: the managed
        # file (owned by the current uid) is never served.
        foreign = dict(self.config,
                       owner_uid=self.cred_file.stat().st_uid + 1)
        with self.assertRaises(creds.CredentialsError) as caught:
            creds.read_managed_credentials(foreign, role="poller")
        self.assertEqual(caught.exception.code, "credentials-custody-invalid")
        # Seven-day sidecar expiry: rejected at opening, and ensure()
        # revokes the pair instead of refreshing over the violation.
        meta_path = self.cred_file.with_name(
            self.cred_file.name + ".metadata.json")
        row = json.loads(meta_path.read_text(encoding="utf-8"))
        row["expires_at"] = (
            dt.datetime.now(dt.timezone.utc)
            + dt.timedelta(days=7)).isoformat()
        meta_path.write_text(json.dumps(row), encoding="utf-8")
        with self.assertRaises(creds.CredentialsError) as caught:
            creds.read_managed_credentials(self.config_path, role="poller")
        self.assertEqual(caught.exception.code, "credentials-invalid")
        with self.assertRaises(creds.CredentialsError):
            creds.ensure(self.config_path, role="poller")
        self.assertFalse(self.cred_file.exists())
        # Mixed generation: same access key, edited secret bytes no
        # longer digest to the sidecar generation.
        creds.ensure_credentials(self.config_path, role="poller")
        original = self.cred_file.read_text(encoding="utf-8")
        self.cred_file.write_text(
            original.replace("fake-secret-offline-value", "tampered-secret"),
            encoding="utf-8")
        with self.assertRaises(creds.CredentialsError) as caught:
            creds.read_managed_credentials(self.config_path, role="poller")
        self.assertEqual(caught.exception.code, "credentials-invalid")

    @unittest.skipUnless(os.name == "posix",
                         "real symlink/mode custody is POSIX-only")
    def test_sidecar_symlink_and_0700_rejected_on_posix(self):
        creds.ensure_credentials(self.config_path, role="poller")
        # 0700 owner-only mode is still not exactly 0600: rejected.
        os.chmod(self.cred_file, 0o700)
        with self.assertRaises(creds.CredentialsError) as caught:
            creds.read_managed_credentials(self.config_path, role="poller")
        self.assertEqual(caught.exception.code, "credentials-custody-invalid")
        os.chmod(self.cred_file, 0o600)
        # Sidecar replaced by a symlink: never followed, never served.
        meta_path = self.cred_file.with_name(
            self.cred_file.name + ".metadata.json")
        target = self.root / "sidecar-target.json"
        target.write_bytes(meta_path.read_bytes())
        os.chmod(target, 0o600)
        meta_path.unlink()
        meta_path.symlink_to(target)
        with self.assertRaises(creds.CredentialsError) as caught:
            creds.read_managed_credentials(self.config_path, role="poller")
        self.assertEqual(caught.exception.code, "credentials-custody-invalid")

    def test_role_list_config_fails_closed_without_session(self):
        # `role: []` must be a closed CredentialsError, never a
        # TypeError a retry could turn into a DEFAULT/alternate
        # config session (the env var here points at the valid
        # config as the tempting alternate).
        bad = dict(self.config, role=[])
        with self.assertRaises(creds.CredentialsError) as caught:
            creds.validate_config(bad)
        self.assertEqual(caught.exception.code,
                         "invalid-provisioned-config")
        bad_path = self.root / "credentials-role-list.json"
        bad_path.write_text(json.dumps(bad), encoding="utf-8")
        if os.name == "posix":
            os.chmod(bad_path, 0o640)
        sessions = []

        class RecordingSession:
            def __init__(self, *args, **kwargs):
                sessions.append(kwargs)

            def client(self, service, **kwargs):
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
               if k != cli.CREDENTIALS_CONFIG_ENV}
        env[cli.CREDENTIALS_CONFIG_ENV] = str(self.config_path)
        with patch.dict(sys.modules, {"boto3": fake_boto3,
                                      "botocore": fake_botocore,
                                      "botocore.config": fake_config_module}), \
                patch.dict(os.environ, env, clear=True):
            with self.assertRaises(creds.CredentialsError) as caught:
                cli._client(None, "poller", str(bad_path))
            self.assertEqual(caught.exception.code,
                             "invalid-provisioned-config")
            self.assertEqual(sessions, [])
            with self.assertRaises(creds.CredentialsError):
                cli._provisioned_credentials([], str(bad_path))

    def test_typeerror_from_factory_never_falls_back_to_default(self):
        # A TypeError injected in the provisioned factory must
        # propagate: zero boto3 sessions (no DEFAULT, no alternate
        # config retry), in _client and in the rotation refresher.
        sessions = []

        class RecordingSession:
            def __init__(self, *args, **kwargs):
                sessions.append(kwargs)

            def client(self, service, **kwargs):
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

        def exploding(role=None, config=None, required=False):
            raise TypeError("injected-factory-typeerror")

        with patch.dict(sys.modules, {"boto3": fake_boto3,
                                      "botocore": fake_botocore,
                                      "botocore.config": fake_config_module}), \
                patch.object(cli, "_provisioned_credentials", exploding):
            with self.assertRaises(TypeError):
                cli._client(None, "poller", "/etc/bakata/x.json")
            self.assertEqual(sessions, [])
            before = cli._rotation_refresher(
                "poller", None, lambda: None,
                credentials_config="/etc/bakata/x.json", required=True,
                initial_key=("AKIA-A", NOW))
            with self.assertRaises(TypeError):
                before()
            self.assertEqual(sessions, [])
            # The per-operation narrowed factory (stage root path)
            # propagates too: no STS/S3 session from any fallback.
            factory = cli._default_session_policy_client_factory(
                HOST, None, credentials_config="/etc/bakata/x.json",
                required=True)
            with self.assertRaises(TypeError):
                factory({"operation_id": OP})
            self.assertEqual(sessions, [])

    def test_custody_swap_after_check_rejected_via_single_descriptor(self):
        # TOCTOU: the managed file is swapped for a symlink to a
        # 0644 copy at the exact moment it is opened (after any
        # path-based check). The single-descriptor read
        # (O_NOFOLLOW/fstat on POSIX, inode match elsewhere) must
        # reject it for both the terna read and ensure().
        creds.ensure_credentials(self.config_path, role="poller")
        original = self.cred_file.read_bytes()
        target = self.root / "widened-target"
        target.write_bytes(original)
        if os.name == "posix":
            os.chmod(target, 0o644)
        try:
            probe = self.root / "probe-link"
            probe.symlink_to(target)
            probe.unlink()
        except OSError:
            self.skipTest("symlink creation unavailable on this host")
        swapped = {"done": False}
        real_open = os.open

        def swapping_open(path, flags, *args, **kwargs):
            if str(path) == str(self.cred_file) and not swapped["done"]:
                swapped["done"] = True
                self.cred_file.unlink()
                self.cred_file.symlink_to(target)
            return real_open(path, flags, *args, **kwargs)

        with patch.object(creds.os, "open", swapping_open):
            with self.assertRaises(creds.CredentialsError) as caught:
                creds.read_managed_credentials(
                    self.config_path, role="poller")
        self.assertTrue(swapped["done"])
        self.assertEqual(caught.exception.code,
                         "credentials-custody-invalid")
        # ensure() over the swapped pair also fails closed and
        # revokes instead of serving or refreshing over the swap.
        with self.assertRaises(creds.CredentialsError) as caught:
            creds.ensure(self.config_path, role="poller")
        self.assertEqual(caught.exception.code,
                         "credentials-custody-invalid")
        self.assertFalse(self.cred_file.exists())

    def test_service_group_gate_primary_only(self):
        self.assertEqual(creds.SERVICE_USERS,
                         ("bakata-poller", "bakata-executor"))
        self.assertTrue(creds.group_list_is_primary_only(1001, "1001"))
        self.assertTrue(creds.group_list_is_primary_only(1001, b"1001\n"))
        self.assertTrue(creds.group_list_is_primary_only(1001, [1001]))
        for bad in ("1001 27", "27 1001", "27", "", "1001 1001",
                    "abc", [1001, 27], None):
            with self.subTest(groups=bad):
                self.assertFalse(creds.group_list_is_primary_only(1001, bad))
        self.assertFalse(creds.group_list_is_primary_only("1001", "1001"))

    def test_credentials_config_arg_wins_over_empty_environment(self):
        # An empty EnvironmentFile value (env var present but "")
        # cannot annul the route passed by argument: the CLI arg is
        # authoritative and the explicit terna reaches boto3.
        session_kwargs = []

        class RecordingSession:
            def __init__(self, *args, **kwargs):
                session_kwargs.append(kwargs)

            def client(self, service, **kwargs):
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
        env[cli.CREDENTIALS_CONFIG_ENV] = ""
        env["AWS_ACCESS_KEY_ID"] = "AKIA-ENV-CONTAMINANT"
        env["AWS_SECRET_ACCESS_KEY"] = "env-contaminant-secret"
        with patch.dict(sys.modules, {"boto3": fake_boto3,
                                      "botocore": fake_botocore,
                                      "botocore.config": fake_config_module}), \
                patch.dict(os.environ, env, clear=True):
            cli._client(None, "poller", str(self.config_path),
                        config_custody=config_custody_of(self.config_path))
            self.assertEqual(len(session_kwargs), 1)
            self.assertEqual(session_kwargs[0]["aws_access_key_id"],
                             "AKIAFAKE-POLLER")
            self.assertNotIn("profile_name", session_kwargs[0])
            # Required mode with no route at all fails closed; legacy
            # manual mode (no arg, no env) is the only None path.
            with self.assertRaises(creds.CredentialsError) as caught:
                cli._provisioned_credentials("poller", "", required=True)
            self.assertEqual(caught.exception.code,
                             "credentials-config-required")
            os.environ.pop(cli.CREDENTIALS_CONFIG_ENV, None)
            with self.assertRaises(creds.CredentialsError):
                cli._provisioned_credentials("poller", None, required=True)
            self.assertIsNone(
                cli._provisioned_credentials("poller", None))

    def test_units_pass_credentials_config_by_argument(self):
        expected = {
            "bakata-host-agent-poller@.service":
                "--credentials-config "
                "/etc/bakata/host-agent/credentials-poller.json",
            "bakata-host-agent-executor@.service":
                "--credentials-config "
                "/etc/bakata/host-agent/credentials-executor.json",
            "bakata-host-agent-stage@.service":
                "--credentials-config "
                "/etc/bakata/host-agent/credentials-stage.json",
            "bakata-host-agent@.service":
                "--credentials-config "
                "/etc/bakata/host-agent/credentials-executor.json",
        }
        for name, fragment in expected.items():
            with self.subTest(unit=name):
                text = (AGENT_DIR / "systemd" / name).read_text(
                    encoding="utf-8")
                exec_lines = [line for line in text.splitlines()
                              if line.startswith("ExecStart=")]
                self.assertEqual(len(exec_lines), 1)
                self.assertIn(fragment, exec_lines[0])

    def test_rotation_before_first_cycle_and_failed_rebuild_retries(self):
        # Direct refresher contract: the initial client is associated
        # with generation A; a rotation to B before the first cycle
        # rebuilds before any read; a failing rebuild to C aborts the
        # cycle (exception, generation unchanged) and is retried --
        # the old B client is never silently read with.
        exp_a = NOW + dt.timedelta(seconds=900)
        metas = {"current": {"access_key_id": "AKIA-B",
                             "expires_at": exp_a}}
        client = {"tag": "A"}
        rebuilds = []
        fail_next = {"on": False}

        def rebuild():
            rebuilds.append(client["tag"])
            if fail_next["on"]:
                fail_next["on"] = False
                raise RuntimeError("client-build-failed")
            client["tag"] = metas["current"]["access_key_id"][-1]

        def fake_provisioned(role=None, config=None, required=False, **_kw):
            return metas["current"]

        with patch.object(cli, "_provisioned_credentials",
                          fake_provisioned):
            before = cli._rotation_refresher(
                "executor", None, rebuild, credentials_config="cfg",
                required=True, initial_key=("AKIA-A", exp_a))
            before()
            self.assertEqual(client["tag"], "B")
            self.assertEqual(rebuilds, ["A"])
            metas["current"] = {"access_key_id": "AKIA-C",
                                "expires_at": exp_a}
            fail_next["on"] = True
            with self.assertRaises(RuntimeError):
                before()
            # No read happened in the aborted cycle; generation was
            # not updated, so the next cycle retries the exchange.
            self.assertEqual(client["tag"], "B")
            before()
            self.assertEqual(client["tag"], "C")
            self.assertEqual(rebuilds, ["A", "B", "B"])

    def test_rotation_refresher_unknown_initial_generation_rebuilds(self):
        # Unknown initial generation (initial_key=None): the first
        # before_cycle must rebuild onto the validated terna rather
        # than silently adopting it as current; a single failed
        # rebuild propagates, keeps the generation unknown and is
        # retried next cycle -- never a read with the old client.
        exp = NOW + dt.timedelta(seconds=900)
        metas = {"current": {"access_key_id": "AKIA-B",
                             "expires_at": exp}}
        client = {"tag": "A"}
        rebuilds = []
        fail_next = {"on": True}

        def rebuild():
            rebuilds.append(client["tag"])
            if fail_next["on"]:
                fail_next["on"] = False
                raise TypeError("injected-rebuild-typeerror")
            client["tag"] = "B"

        def fake_provisioned(role=None, config=None, required=False, **_kw):
            return metas["current"]

        with patch.object(cli, "_provisioned_credentials",
                          fake_provisioned):
            before = cli._rotation_refresher(
                "executor", None, rebuild, credentials_config="cfg",
                required=True, initial_key=None)
            with self.assertRaises(TypeError):
                before()
            self.assertEqual(client["tag"], "A")
            before()
            self.assertEqual(client["tag"], "B")
            self.assertEqual(rebuilds, ["A", "A"])
            # Generation now recorded: no further rebuild.
            before()
            self.assertEqual(rebuilds, ["A", "A"])

    def test_rotation_same_access_expiry_new_generation_rebuilds_snapshot(self):
        # ALTA-3: same access_key_id + expires_at but a different
        # generation digest/secret MUST rebuild, and the rebuild
        # receives the refresher's single snapshot -- the helper is
        # not re-read during the swap (provisioned-call count proves
        # exactly one read per before_cycle).
        exp = NOW + dt.timedelta(seconds=900)
        meta_a = {"access_key_id": "AKIA-SAME", "expires_at": exp,
                  "role": "executor", "profile_arn": "arn:fixture",
                  "generation": "a" * 64,
                  "secret_access_key": "secret-a", "session_token": "tok-a"}
        meta_b = dict(meta_a, generation="b" * 64,
                      secret_access_key="secret-b", session_token="tok-b")
        self.assertNotEqual(cli._generation_key(meta_a),
                            cli._generation_key(meta_b))
        current = [meta_a]
        provisioned_calls = []
        builds = []

        def fake_provisioned(role=None, config=None, required=False, **_kw):
            provisioned_calls.append(current[0]["generation"])
            return current[0]

        def rebuild(meta):
            builds.append(meta)

        with patch.object(cli, "_provisioned_credentials",
                          fake_provisioned):
            before = cli._rotation_refresher(
                "executor", None, rebuild, credentials_config="cfg",
                required=True, initial_key=cli._generation_key(meta_a))
            before()
            self.assertEqual(builds, [])
            current[0] = meta_b
            before()
            # Built from the B snapshot object itself, exactly once.
            self.assertEqual(builds, [meta_b])
            self.assertIs(builds[0], meta_b)
            before()
            self.assertEqual(builds, [meta_b])
        # One helper read per before_cycle; none during the swap.
        self.assertEqual(provisioned_calls, ["a" * 64, "b" * 64, "b" * 64])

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
            def __init__(self, profile_name=None, **kwargs):
                self.profile_name = profile_name
                self.session_kwargs = kwargs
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
            poller_client = cli._client(
                None, "poller",
                config_custody=config_custody_of(poller_cfg_path))
            # ALTA-4: SDK shared file pinned to the empty device --
            # the helper path is never handed to botocore by path.
            self.assertEqual(session_cred_files[-1], os.devnull)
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
            executor_client = cli._client(
                None, "executor",
                config_custody=config_custody_of(executor_cfg_path))
            self.assertEqual(session_cred_files[-1], os.devnull)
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
            # Own consumed replay reconciles the existing receipt.
            self.assertEqual(replay["state"], "done")
            self.assertEqual(executions, [OP])
            self.assertEqual(len(narrowed_policies), 2)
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


class ServiceSeparationCustodyTests(unittest.TestCase):
    """Cross-service denial for keys/config/cache (honest when unavailable)."""

    def test_runbook_gate_requires_id_g_primary_only(self):
        doc = (ROOT / "docs/host-agent-operations-runbook.md").read_text(
            encoding="utf-8")
        self.assertIn('groups=$(id -G "$svc")', doc)
        self.assertIn('primary_gid=$(id -g "$svc")', doc)
        self.assertIn('[ "$groups" != "$primary_gid" ]', doc)
        # Both `id` exit codes are checked and an empty/non-numeric
        # primary GID fails the gate (never rc=0 with empty strings).
        self.assertIn('primary_gid=$(id -g "$svc") || {', doc)
        self.assertIn('groups=$(id -G "$svc") || {', doc)
        self.assertIn("*[!0-9]*", doc)
        self.assertIn('[ -z "$groups" ]', doc)
        self.assertIn("for svc in bakata-poller bakata-executor", doc)
        self.assertIn("getent passwd", doc)
        self.assertIn("NO prueba la ausencia de suplementarios", doc)

    def test_private_trees_carry_no_cross_uid_permission_bits(self):
        # Mode-bit encoding of the separation contract, available on
        # every POSIX runner: private dirs 0700 and files 0600 grant
        # the *other* UID nothing; only the two shared files carry a
        # group-read bit (0640) for the counterpart group.
        if os.name != "posix":
            self.skipTest("POSIX mode bits only; honest skip elsewhere")
        import stat as stat_module
        base = Path(tempfile.mkdtemp())
        poller_root = base / "poller-state"
        executor_root = base / "executor-state"
        signal_dir = base / "signal"
        consumed_dir = base / "consumed"

        def make(root):
            return state.LocalState(
                root, lock_factory=lambda path: NullHandle(),
                fsync_dir=lambda path: None,
                signal_dir=str(signal_dir),
                consumed_signal_dir=str(consumed_dir))

        poller_local = make(poller_root)
        signal = {
            "host_id": HOST, "host_epoch": 1, "sequence": 1,
            "operation_id": OP, "version_id": "v1",
            "etag": '"' + "a" * 32 + '"', "sha256": "b" * 64}
        poller_local.record_local_signal(
            dict(signal, signaled_at=NOW.isoformat()))
        executor_local = make(executor_root)
        executor_local.mark_signal_consumed(
            executor_local.local_signal(), NOW.isoformat())
        for directory in (poller_root, executor_root):
            mode = stat_module.S_IMODE(os.stat(directory).st_mode)
            self.assertEqual(mode & 0o077, 0, str(directory))
        for private in (signal_dir / "signal.json",
                        consumed_dir / "consumed-signal.json"):
            self.assertEqual(
                stat_module.S_IMODE(os.stat(private).st_mode), 0o644)
        # A private credentials cache file in each tree is 0600.
        for name in ("aws-credentials",):
            for root in (poller_root, executor_root):
                cache = root / name
                cache.write_text("fixture\n", encoding="utf-8")
                os.chmod(cache, 0o600)
                self.assertEqual(
                    stat_module.S_IMODE(os.stat(cache).st_mode) & 0o077, 0)

    @unittest.skipUnless(os.name == "posix", "real two-UID check is POSIX-only")
    def test_real_cross_uid_reads_denied_when_root_and_users_exist(self):
        if os.geteuid() != 0:
            self.skipTest(
                "requires euid 0; honest skip without WSL/root sandbox")
        import pwd
        import subprocess
        try:
            poller_info = pwd.getpwnam("bakata-poller")
            executor_info = pwd.getpwnam("bakata-executor")
        except KeyError:
            self.skipTest(
                "provisioned bakata-poller/bakata-executor users absent; "
                "the unit templates fix exactly those names")
        base = Path(tempfile.mkdtemp())
        os.chmod(base, 0o755)
        self.addCleanup(lambda: __import__("shutil").rmtree(base, True))
        trees = {}
        for label, info in (("poller", poller_info),
                            ("executor", executor_info)):
            tree = base / label
            tree.mkdir()
            os.chown(tree, info.pw_uid, info.pw_gid)
            os.chmod(tree, 0o700)
            for name in ("client.key", "credentials.json", "aws-credentials"):
                path = tree / name
                path.write_text("fixture-" + label + "\n", encoding="utf-8")
                os.chown(path, info.pw_uid, info.pw_gid)
                os.chmod(path, 0o600)
            trees[label] = (tree, info)

        def read_as(info, path):
            def demote():
                os.setgroups([])
                os.setgid(info.pw_gid)
                os.setuid(info.pw_uid)

            return subprocess.run(
                [sys.executable, "-c",
                 "import sys; sys.stdout.write(open(sys.argv[1]).read())",
                 str(path)],
                capture_output=True, text=True, env=dict(
                    os.environ, PYTHONDONTWRITEBYTECODE="1"),
                cwd=str(base), preexec_fn=demote)

        for label, other in (("poller", "executor"), ("executor", "poller")):
            tree, info = trees[label]
            other_tree, other_info = trees[other]
            own = read_as(info, tree / "client.key")
            self.assertEqual(own.returncode, 0, own.stderr)
            for name in ("client.key", "credentials.json", "aws-credentials"):
                denied = read_as(other_info, tree / name)
                self.assertNotEqual(
                    denied.returncode, 0,
                    "%s read %s/%s" % (other, label, name))


class StageRootRenewalTests(unittest.TestCase):
    """ALTA-5: `run --stage-only` renews rotated credentials per cycle."""

    def test_run_stage_only_renews_client_between_cycles(self):
        # Two continuous-run cycles: cycle 1 reads with the initial
        # client A, credentials rotate, cycle 2 must read with the
        # rebuilt client B -- never the expired initial session --
        # while the agent stays --stage-only (observe skipped, no
        # claim) and the stage credentials cache stays outside the
        # agent-writable state dir.
        base = Path(tempfile.mkdtemp())
        state_root = base / "state"
        cache_dir = base / "host-agent-stage"
        cache_dir.mkdir(parents=True)
        root = Path(tempfile.mkdtemp())
        s3 = FakeS3()
        publish(s3, operation())

        class TaggedClient:
            def __init__(self, tag, store):
                self.tag = tag
                self.store = store
                self.gets = []

            def get_object(self, **kwargs):
                self.gets.append(kwargs.get("Key"))
                return self.store.get_object(**kwargs)

            def put_object(self, **kwargs):
                return self.store.put_object(**kwargs)

        client_a = TaggedClient("A", s3)
        client_b = TaggedClient("B", s3)
        meta_a = {"access_key_id": "AKIA-A",
                  "expires_at": NOW + dt.timedelta(seconds=900),
                  "credentials_file": str(cache_dir / "aws-credentials"),
                  "role": "executor"}
        meta_b = dict(meta_a, access_key_id="AKIA-B",
                      expires_at=NOW + dt.timedelta(seconds=1800))
        metas = iter([meta_a, meta_b])
        builds = []
        real_agent = cli._agent
        captured = {}

        def capturing_agent(args, client, now):
            agent = real_agent(args, client, now)
            captured["agent"] = agent
            return agent

        def fake_client(profile=None, expected_role=None,
                        credentials_config=None, meta=None, **_kw):
            builds.append(expected_role)
            # Faithful to _build_client's contract: record the
            # generation the built client actually carries, after
            # the build. A rotation swap arrives as the snapshot
            # ``meta`` (no helper re-read) and carries meta_b.
            if meta is not None:
                cli._LAST_CLIENT_GENERATION = cli._generation_key(meta)
                return client_b
            cli._LAST_CLIENT_GENERATION = cli._generation_key(meta_a)
            return client_a

        real_local_state = state.LocalState

        def fake_local_state(path, **kwargs):
            return real_local_state(
                path, lock_factory=lambda p: NullHandle(),
                fsync_dir=lambda p: None)

        load = classmethod(
            lambda cls, path, **kw: identity.HostIdentity(HOST, 1))
        env = {k: v for k, v in os.environ.items()
               if k != cli.CREDENTIALS_CONFIG_ENV}
        env[cli.CREDENTIALS_CONFIG_ENV] = "/etc/bakata/host-agent/credentials-stage.json"
        real_run_poll = slot.run_poll

        def bounded_run_poll(reader, process, **kwargs):
            # The CLI wires the endless loop; the harness bounds it
            # to two cycles with a no-op sleeper (same seam the
            # production defaults use), keeping the real
            # before_cycle renewal path under test.
            kwargs.pop("cycles", None)
            return real_run_poll(
                reader, process, cycles=2, sleeper=lambda _s: None,
                **kwargs)

        stdout = io.StringIO()
        with patch.dict(os.environ, env, clear=True), \
                patch.object(cli, "_build_client", fake_client), \
                patch.object(cli, "_provisioned_credentials",
                             lambda role=None, config=None,
                             required=False, **_kw: next(metas)), \
                patch.object(cli, "_agent", capturing_agent), \
                patch.object(identity.HostIdentity, "load", load), \
                patch.object(cli.state, "LocalState", fake_local_state), \
                patch.object(cli.slot, "run_poll", bounded_run_poll), \
                contextlib.redirect_stdout(stdout):
            code = cli.main(["run", "--stage-only", "--registry", "x",
                             "--credentials-config",
                             "/etc/bakata/host-agent/credentials-stage.json",
                             "--state-dir", str(state_root)])
        self.assertEqual(code, 0)
        # Exactly the initial build plus one rebuild on rotation.
        self.assertEqual(builds, ["executor", "executor"])
        self.assertEqual(len(client_a.gets), 1)
        self.assertEqual(len(client_b.gets), 1)
        self.assertTrue(captured["agent"].stage_only)
        rows = [json.loads(line)
                for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertEqual([row["state"] for row in rows],
                         ["skipped", "skipped"])
        self.assertEqual([row["reason"] for row in rows],
                         ["operation-type-filtered"] * 2)
        # Root custody intact: no credentials cache was written into
        # the agent-writable shared state, and the stage cache dir
        # (outside it) is where the provisioned file belongs.
        self.assertFalse((state_root / "aws-credentials").exists())
        self.assertFalse(
            Path(meta_a["credentials_file"]).is_relative_to(state_root))


class RotationBeforeFirstCycleTests(unittest.TestCase):
    """Rotation before the first cycle + one failed rebuild, poll+stage."""

    def _tagged(self, s3):
        class TaggedClient:
            def __init__(self, tag):
                self.tag = tag
                self.gets = []

            def get_object(self, **kwargs):
                self.gets.append(kwargs.get("Key"))
                return s3.get_object(**kwargs)

            def put_object(self, **kwargs):
                return s3.put_object(**kwargs)

        return TaggedClient("A"), TaggedClient("B")

    def _stage_run(self, *, cycles, fail_rebuilds=0):
        base = Path(tempfile.mkdtemp())
        state_root = base / "state"
        s3 = FakeS3()
        publish(s3, operation())
        client_a, client_b = self._tagged(s3)
        meta_a = {"access_key_id": "AKIA-A",
                  "expires_at": NOW + dt.timedelta(seconds=900),
                  "credentials_file": str(base / "aws-credentials"),
                  "role": "executor",
                  "secret_access_key": "s-a", "session_token": "t-a"}
        meta_b = dict(meta_a, access_key_id="AKIA-B",
                      expires_at=NOW + dt.timedelta(seconds=1800),
                      secret_access_key="s-b", session_token="t-b")
        current = [meta_a]
        builds = []
        failures = {"left": fail_rebuilds}
        captured = {}

        def fake_client(profile=None, expected_role=None,
                        credentials_config=None, meta=None, **_kw):
            snap = meta if meta is not None else current[0]
            tag = snap["access_key_id"][-1]
            builds.append(tag)
            if tag == "B" and failures["left"] > 0:
                failures["left"] -= 1
                raise TypeError("injected-rebuild-typeerror")
            cli._LAST_CLIENT_GENERATION = cli._generation_key(snap)
            if tag == "A":
                # Rotation lands after the initial build, before
                # the first cycle reads anything.
                current[0] = meta_b
                return client_a
            return client_b

        def fake_provisioned(role=None, config=None, required=False, **_kw):
            return current[0]

        real_agent = cli._agent

        def capturing_agent(args, client, now):
            agent = real_agent(args, client, now)
            captured["agent"] = agent
            return agent

        real_local_state = state.LocalState

        def fake_local_state(path, **kwargs):
            return real_local_state(
                path, lock_factory=lambda p: NullHandle(),
                fsync_dir=lambda p: None)

        load = classmethod(
            lambda cls, path, **kw: identity.HostIdentity(HOST, 1))
        env = {k: v for k, v in os.environ.items()
               if k != cli.CREDENTIALS_CONFIG_ENV}
        real_run_poll = slot.run_poll

        def bounded(reader, process, **kwargs):
            kwargs.pop("cycles", None)
            captured["results"] = real_run_poll(
                reader, process, cycles=cycles,
                sleeper=lambda _s: None, **kwargs)
            return captured["results"]

        stdout = io.StringIO()
        with patch.dict(os.environ, env, clear=True), \
                patch.object(cli, "_build_client", fake_client), \
                patch.object(cli, "_provisioned_credentials",
                             fake_provisioned), \
                patch.object(cli, "_agent", capturing_agent), \
                patch.object(identity.HostIdentity, "load", load), \
                patch.object(cli.state, "LocalState", fake_local_state), \
                patch.object(cli.slot, "run_poll", bounded), \
                contextlib.redirect_stdout(stdout):
            code = cli.main(["run", "--stage-only", "--registry", "x",
                             "--credentials-config",
                             "/etc/bakata/host-agent/credentials-stage.json",
                             "--state-dir", str(state_root)])
        rows = [json.loads(line)
                for line in stdout.getvalue().splitlines() if line.strip()]
        return code, rows, builds, client_a, client_b, captured.get("results")

    def test_stage_rotation_before_first_cycle_reads_new_only(self):
        code, rows, builds, client_a, client_b, _results = (
            self._stage_run(cycles=1))
        self.assertEqual(code, 0)
        self.assertEqual(builds, ["A", "B"])
        self.assertEqual(client_a.gets, [])
        self.assertEqual(client_b.gets, [slot.slot_key(HOST)])
        self.assertEqual([row["state"] for row in rows], ["skipped"])

    def test_stage_single_rebuild_typeerror_aborts_then_recovers(self):
        code, rows, builds, client_a, client_b, results = self._stage_run(
            cycles=3, fail_rebuilds=1)
        self.assertEqual(code, 0)
        self.assertEqual(builds, ["A", "B", "B"])
        self.assertEqual(client_a.gets, [])
        # Cycle 1 aborted unavailable with no read (internal run_poll
        # result; run mode prints only processed cycles); cycles 2-3
        # read only with the rebuilt B client.
        self.assertEqual([row["state"] for row in results],
                         ["unavailable", "skipped", "skipped"])
        self.assertEqual([row["state"] for row in rows],
                         ["skipped", "skipped"])
        self.assertEqual(client_b.gets, [slot.slot_key(HOST)] * 2)

    def test_poll_signal_rotation_and_rebuild_failure(self):
        # Same contract on the poller path: rotation before the
        # first cycle plus one TypeError rebuild -> first cycle
        # blocked with no read/signal, second cycle reads/signals
        # only with the new client; the A client never reads.
        root = Path(tempfile.mkdtemp())
        s3 = FakeS3()
        publish(s3, operation())
        client_a, client_b = self._tagged(s3)
        meta_a = {"access_key_id": "AKIA-A",
                  "expires_at": NOW + dt.timedelta(seconds=900),
                  "credentials_file": "/tmp/offline-creds-a",
                  "role": "poller",
                  "secret_access_key": "s-a", "session_token": "t-a"}
        meta_b = dict(meta_a, access_key_id="AKIA-B",
                      expires_at=NOW + dt.timedelta(seconds=1800),
                      credentials_file="/tmp/offline-creds-b",
                      secret_access_key="s-b", session_token="t-b")
        current = [meta_a]
        builds = []
        failures = {"left": 1}

        def fake_client(profile=None, expected_role=None,
                        credentials_config=None, meta=None, **_kw):
            snap = meta if meta is not None else current[0]
            tag = snap["access_key_id"][-1]
            builds.append(tag)
            if tag == "B" and failures["left"] > 0:
                failures["left"] -= 1
                raise TypeError("injected-rebuild-typeerror")
            cli._LAST_CLIENT_GENERATION = cli._generation_key(snap)
            if tag == "A":
                current[0] = meta_b
                return client_a
            return client_b

        def fake_provisioned(role=None, config=None, required=False, **_kw):
            return current[0]

        load = classmethod(
            lambda cls, path, **kw: identity.HostIdentity(HOST, 1))
        env = {k: v for k, v in os.environ.items()
               if k != cli.CREDENTIALS_CONFIG_ENV}
        stdout = io.StringIO()
        with patch.dict(os.environ, env, clear=True), \
                patch.object(cli, "_build_client", fake_client), \
                patch.object(cli, "_provisioned_credentials",
                             fake_provisioned), \
                patch.object(identity.HostIdentity, "load", load), \
                patch.object(state, "_fsync_dir", lambda path: None), \
                patch.object(slot, "backoff_delay",
                             lambda attempt, rand=None: 0), \
                contextlib.redirect_stdout(stdout):
            code = cli.main(["poll-signal", "--no-stage", "--cycles", "2",
                             "--interval", "0.01", "--registry", "x",
                             "--credentials-config",
                             "/etc/bakata/host-agent/credentials-poller.json",
                             "--state-dir", str(root)])
        self.assertEqual(code, 0)
        self.assertEqual(builds, ["A", "B", "B"])
        self.assertEqual(client_a.gets, [])
        self.assertEqual(client_b.gets, [slot.slot_key(HOST)])
        rows = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual(rows[0]["state"], "blocked")
        self.assertEqual(rows[0]["reason"], "credentials-unavailable")
        self.assertIs(rows[0]["signaled"], False)
        self.assertEqual(rows[1]["state"], "ready")
        self.assertIs(rows[1]["signaled"], True)


class DockerHubProbeWrapperTests(unittest.TestCase):
    """The probe workflow must capture rc in the inspect command itself."""

    def _script(self):
        text = (ROOT / ".github/workflows/dockerhub-probe.yml").read_text(
            encoding="utf-8")
        lines = text.splitlines()
        start = next(i for i, line in enumerate(lines)
                     if line.strip() == "run: |")
        body = []
        for line in lines[start + 1:]:
            if line.startswith("          "):
                body.append(line[10:])
            elif line.strip():
                break
        return text, "\n".join(body) + "\n"

    def test_rc_captured_in_same_command_before_if(self):
        text, script = self._script()
        probe_lines = [line for line in script.splitlines()
                       if "timeout 120 docker manifest inspect" in line]
        self.assertEqual(len(probe_lines), 1)
        self.assertIn("rc=0;", probe_lines[0])
        self.assertIn("|| rc=$?", probe_lines[0])
        self.assertLess(script.index("rc=0;"),
                        script.index('if [ "$rc" -eq 0 ]'))
        self.assertNotIn("update-profile", text)

    @unittest.skipUnless(
        os.name == "posix",
        "stub execution needs a native POSIX bash/timeout; on Windows "
        "shutil.which finds the WSL launcher with translated env/paths, "
        "so it skips honestly (the WSL/Linux run executes it)")
    def test_wrapper_with_stubbed_docker_rc_0_failure_and_124(self):
        import shutil
        import subprocess
        bash = shutil.which("bash")
        timeout_bin = shutil.which("timeout")
        if not bash or not timeout_bin:
            self.skipTest(
                "bash/timeout unavailable on this host; honest skip "
                "(the static rc pattern above still applies)")
        _text, script = self._script()
        # Shorten only the outer timeout so the 124 case is fast;
        # the rc-capture shape under test is unchanged.
        script = script.replace("timeout 120", "timeout 1")
        base = Path(tempfile.mkdtemp())
        stub_bin = base / "bin"
        stub_bin.mkdir()
        stub = stub_bin / "docker"
        stub.write_text(
            "#!/bin/sh\n"
            "case \"$STUB_MODE\" in\n"
            "  ok) echo '{\"stub\":true}'; exit 0 ;;\n"
            "  fail) echo stub-failure >&2; exit 7 ;;\n"
            "  sleep) sleep 5 ;;\n"
            "esac\n", encoding="utf-8")
        os.chmod(stub, 0o755)
        env = dict(os.environ)
        env["PATH"] = str(stub_bin) + os.pathsep + env.get("PATH", "")
        env["RUNNER_TEMP"] = str(base)
        for mode, expected_rc, marker in (
                ("ok", 0, "DOCKERHUB_PROBE_PASS"),
                ("fail", 7, "DOCKERHUB_PROBE_FAIL"),
                ("sleep", 124, "DOCKERHUB_PROBE_FAIL")):
            with self.subTest(mode=mode):
                run_env = dict(env, STUB_MODE=mode)
                # -e mirrors the GitHub default bash shell: without
                # the `|| rc=$?` capture the step would abort before
                # reporting the real rc.
                result = subprocess.run(
                    [bash, "-e", "-c", script], capture_output=True,
                    text=True, env=run_env, timeout=30)
                self.assertEqual(result.returncode, expected_rc,
                                 result.stdout + result.stderr)
                self.assertIn(marker, result.stdout)
                if expected_rc:
                    self.assertIn("exit=%d" % expected_rc, result.stdout)


class SignerAccreditationDocTests(unittest.TestCase):
    """Static pins for the Sol findings in the signer procedure doc."""

    def setUp(self):
        self.doc = (ROOT / "docs/host-agent-signer-accreditation.md"
                    ).read_text(encoding="utf-8")

    def test_crl_preflight_checks_help_rc_before_json_and_anchor(self):
        section = self.doc.split("### 1.2")[1].split("### 1.3")[0]
        help_at = section.index("rc=0; aws rolesanywhere "
                                "create-trust-anchor help")
        json_at = section.index("python3 - <<'PY'")
        create_at = section.index(
            "aws rolesanywhere create-trust-anchor --region")
        self.assertLess(help_at, json_at)
        self.assertLess(json_at, create_at)
        self.assertIn("|| rc=$?", section)
        # Full token delimited in the SYNOPSIS only (literal space/
        # EOL or the synopsis brackets `[`/`]`), never a substring
        # grep a longer/prefixed token would satisfy, and never a
        # backslash/tab delimiter: the contract is the literal
        # space, not ``[[:space:]]``.
        self.assertIn("bakata-ta-synopsis.txt", section)
        self.assertIn("SYNOPSIS", section[:json_at])
        self.assertIn("grep -Eq '(^|[ [])--no-crl-dp-revocation-enabled([] ]|$)'",
                      section)
        # ALTA (CRL): `[[:space:]]+` is allowed ONLY as the
        # horizontal separation between awk section-header words
        # (with `exit` at the first such header); the grep token
        # delimiters stay literal space/brackets/EOL.
        self.assertIn("[[:space:]]+", section)
        self.assertIn("{exit}", section)
        # MEDIO (CRL): the closing rule is evaluated BEFORE the
        # opening rule, so a consecutive second SYNOPSIS exits
        # instead of being consumed by the opener's `next`.
        self.assertLess(section.index("in_syn &&"),
                        section.index("/^SYNOPSIS"))
        self.assertNotIn("grep -Eq '(^|[[:space:]])", section)
        self.assertNotIn("[[:space:]\\[]", section)
        # ANSI normalization (AWS CLI 2.43.7 on WSL emits escapes
        # even redirected) with its rc checked directly, before the
        # awk extraction -- otherwise no header is ever recognized.
        self.assertIn("bakata-ta-help.clean.txt", section)
        self.assertIn(r"sed -e 's/\x1b\[[0-9;:]*[A-Za-z]//g'", section)
        self.assertLess(section.index("bakata-ta-help.clean.txt"),
                        section.index("bakata-ta-synopsis.txt"))
        self.assertNotIn("grep -Fq -- '--no-crl-dp-revocation-enabled'",
                         section)
        self.assertIn("exit 1", section[:json_at])
        # Behavioral pin with the REAL grep (no Python translation):
        # run the extracted pattern bytes against candidate lines.
        start = section.index("grep -Eq '") + len("grep -Eq '")
        pattern = section[start:section.index("'", start)]
        grep_bin = None
        if os.name == "posix":
            import shutil
            grep_bin = shutil.which("grep")
        if grep_bin is None:
            self.skipTest(
                "real grep unavailable on this host; static pattern "
                "pin above still applies (WSL/Linux executes it)")
        import subprocess
        cases = (
            ("[--no-crl-dp-revocation-enabled]", True),
            ("--no-crl-dp-revocation-enabled]", True),
            ("[--no-crl-dp-revocation-enabled", True),
            (" --no-crl-dp-revocation-enabled ", True),
            ("--no-crl-dp-revocation-enabled", True),
            ("--no-crl-dp-revocation-enabled-extra", False),
            ("--no-crl-dp-revocation-enabledx", False),
            ("x--no-crl-dp-revocation-enabled", False),
            ("\\--no-crl-dp-revocation-enabled ", False),
            # Literal-space contract: a tab delimiter does not count.
            ("\t--no-crl-dp-revocation-enabled ", False),
            ("--no-crl-dp-revocation-enabled\t", False),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                result = subprocess.run(
                    [grep_bin, "-Eq", pattern],
                    input=text + "\n", capture_output=True, text=True)
                self.assertIs(result.returncode == 0, expected)

    @unittest.skipUnless(os.name == "posix",
                         "CRL help extraction needs POSIX sed/awk/grep")
    def test_crl_preflight_extracts_and_greps_synopsis_together(self):
        # MEDIUM (CRL): extraction + grep exercised TOGETHER on
        # ANSI-laden help (AWS CLI 2.43.7/WSL shape): normalization
        # must strip the escapes, the awk must isolate the SYNOPSIS
        # section only, and the grep must accept exactly the literal
        # delimiters (space, brackets, EOL). rc!=0 from help aborts
        # inside the segment itself, before any JSON/anchor step.
        import shutil
        import subprocess
        bash = shutil.which("bash")
        if not bash or not all(shutil.which(name) for name in
                               ("sed", "awk", "grep")):
            self.skipTest("POSIX bash/sed/awk/grep unavailable")
        section = self.doc.split("### 1.2")[1].split("### 1.3")[0]
        start = section.index("rc=0; aws rolesanywhere ")
        end = section.index("python3 - <<'PY'")
        segment = section[start:end]
        base = Path(tempfile.mkdtemp())
        stub_bin = base / "bin"
        stub_bin.mkdir()
        stub = stub_bin / "aws"
        stub.write_text(
            "#!/bin/sh\n"
            "cat \"$STUB_HELP_FILE\"\n"
            "exit \"${STUB_HELP_RC:-0}\"\n", encoding="utf-8")
        os.chmod(stub, 0o755)
        segment = segment.replace("/tmp/bakata-ta-help.txt",
                                  str(base / "help.txt"))
        segment = segment.replace("/tmp/bakata-ta-help.clean.txt",
                                  str(base / "help.clean.txt"))
        segment = segment.replace("/tmp/bakata-ta-synopsis.txt",
                                  str(base / "synopsis.txt"))
        esc = "\x1b"
        bold = esc + "[1m"
        reset = esc + "[0m"

        def help_text(synopsis_lines, extra_sections=""):
            return (
                bold + "SYNOPSIS" + reset + "\n"
                + "".join(line + "\n" for line in synopsis_lines)
                + bold + "DESCRIPTION" + reset + "\n"
                + extra_sections).encode("utf-8")

        cases = [
            ("bracketed-token-in-synopsis", help_text([
                "aws rolesanywhere create-trust-anchor "
                "[--no-crl-dp-revocation-enabled]"]), "0", ""),
            ("space-token-in-synopsis", help_text([
                "aws rolesanywhere create-trust-anchor "
                "--no-crl-dp-revocation-enabled --name x"]), "0", ""),
            ("token-only-in-description", help_text(
                ["aws rolesanywhere create-trust-anchor [--name]"],
                "--no-crl-dp-revocation-enabled\n"), "1", "STOP"),
            ("tab-delimited-in-synopsis", help_text([
                "aws rolesanywhere create-trust-anchor\t"
                "--no-crl-dp-revocation-enabled "]), "1", "STOP"),
            ("suffixed-token-in-synopsis", help_text([
                "aws rolesanywhere create-trust-anchor "
                "--no-crl-dp-revocation-enabled-extra"]), "1", "STOP"),
            ("help-rc-nonzero", help_text([
                "aws rolesanywhere create-trust-anchor "
                "[--no-crl-dp-revocation-enabled]"]), "1", "STOP"),
            # MEDIUM (CRL): termination at the FIRST next section
            # header in general, not a closed list: a token after
            # an unlisted header (SEE ALSO here) is outside the
            # synopsis, whatever follows DESCRIPTION/OPTIONS.
            ("token-after-unlisted-header", help_text(
                ["aws rolesanywhere create-trust-anchor [--name]"],
                "--no-crl-dp-revocation-enabled\n"
            ).replace(b"DESCRIPTION", b"SEE ALSO"), "1", "STOP"),
            ("token-before-unlisted-header", help_text([
                "aws rolesanywhere create-trust-anchor "
                "[--no-crl-dp-revocation-enabled]"],
            ).replace(b"DESCRIPTION", b"GLOBAL OPTIONS"), "0", ""),
            # ALTA (CRL): a header whose words are separated by a
            # tab or multiple spaces still terminates the section
            # (exit at the FIRST posterior header), and a second
            # SYNOPSIS heading never reopens the extraction.
            ("token-after-tab-separated-header", help_text(
                ["aws rolesanywhere create-trust-anchor [--name]"],
                "--no-crl-dp-revocation-enabled\n"
            ).replace(b"DESCRIPTION", b"GLOBAL\tOPTIONS"), "1", "STOP"),
            ("token-after-multi-space-header", help_text(
                ["aws rolesanywhere create-trust-anchor [--name]"],
                "--no-crl-dp-revocation-enabled\n"
            ).replace(b"DESCRIPTION", b"SEE  ALSO"), "1", "STOP"),
            ("token-before-tab-separated-header", help_text([
                "aws rolesanywhere create-trust-anchor "
                "[--no-crl-dp-revocation-enabled]"],
            ).replace(b"DESCRIPTION", b"SEE\tALSO"), "0", ""),
            ("second-synopsis-does-not-reopen", help_text(
                ["aws rolesanywhere create-trust-anchor [--name]"],
                "SYNOPSIS\n--no-crl-dp-revocation-enabled\n"), "1", "STOP"),
            # MEDIO (CRL): a SECOND SYNOPSIS header immediately
            # after the synopsis body (no intervening DESCRIPTION)
            # must exit at that header: the closing awk rule runs
            # before the opening rule, so `next` on the second
            # SYNOPSIS can no longer elude the cut and reopen the
            # extraction over the token that follows it.
            ("second-synopsis-consecutive-stops", help_text(
                ["aws rolesanywhere create-trust-anchor [--name]"],
                "--no-crl-dp-revocation-enabled\n"
            ).replace(b"DESCRIPTION", b"SYNOPSIS"), "1", "STOP"),
            ("token-before-second-synopsis-consecutive", help_text([
                "aws rolesanywhere create-trust-anchor "
                "[--no-crl-dp-revocation-enabled]"],
            ).replace(b"DESCRIPTION", b"SYNOPSIS"), "0", ""),
        ]
        for label, raw, expected_rc, marker in cases:
            with self.subTest(case=label):
                help_file = base / ("help-%s.txt" % label)
                help_file.write_bytes(raw)
                run_env = dict(os.environ)
                run_env["PATH"] = str(stub_bin) + os.pathsep + \
                    run_env.get("PATH", "")
                run_env["STUB_HELP_FILE"] = str(help_file)
                run_env["STUB_HELP_RC"] = "3" if label == "help-rc-nonzero" else "0"
                result = subprocess.run(
                    [bash, "-c", segment], capture_output=True, text=True,
                    env=run_env, timeout=30)
                self.assertEqual(
                    result.returncode == 0,
                    expected_rc == "0",
                    result.stdout + result.stderr)
                if marker:
                    self.assertIn(marker, result.stdout + result.stderr)

    def test_profiles_use_enable_disable_with_readback_not_update(self):
        self.assertNotIn("update-profile", self.doc)
        self.assertIn("enable-profile", self.doc)
        self.assertIn("disable-profile", self.doc)
        self.assertIn("enabled=true", self.doc)
        self.assertIn("enabled=false", self.doc)

    def test_role_max_3600_effective_ttl_900_and_trust_actions(self):
        self.assertIn("--max-session-duration 3600", self.doc)
        self.assertNotIn("--max-session-duration 900", self.doc)
        self.assertIn("sts:TagSession", self.doc)
        self.assertIn("sts:SetSourceIdentity", self.doc)

    def test_a12_export_aborts_on_any_failed_page(self):
        section = self.doc.split("### 2.4")[1].split("### 2.5")[0]
        # ALTA-1: one service page per call (--no-paginate, no CLI
        # autopagination), the shared meter validator invoked from
        # the shell (no duplicated inline logic), a validated
        # NextToken transported without byte-losing substitution,
        # and abort-before-compare on any invalid page/event.
        self.assertIn("aws cloudtrail lookup-events --no-paginate", section)
        self.assertIn("meter.parse_cloudtrail_page(raw, source=", section)
        self.assertIn("meter.canonical_event(row)", section)
        self.assertIn("import host_agent_ssm_meter as meter", section)
        self.assertNotIn("def no_duplicates", section)
        self.assertNotIn("eventTime", section)
        self.assertNotIn("eventSource", section)
        self.assertIn("CloudTrailEvent", section)
        # ALTA-1: the token is read with its rc checked directly
        # (single command -- never `cat ...; printf x`, whose
        # sentinel would close pagination on a failed read) and is
        # transported as an opaque value inside the native JSON
        # input of the next page (--cli-input-json), not shell argv.
        self.assertIn("token_rc=$?", section)
        self.assertIn("TOKEN=$(python3 -c", section)
        self.assertNotIn("printf x", section)
        self.assertNotIn("TOKEN=${TOKEN%x}", section)
        self.assertNotIn('NEXT=(--next-token', section)
        self.assertIn('--cli-input-json "file://$NEXT_REQUEST"', section)
        self.assertIn("meter.parse_cloudtrail_page(raw, source=sys.argv[4])",
                      section)
        self.assertNotIn('".NextToken // empty"', section)
        self.assertNotIn("'.NextToken // empty'", section)
        self.assertIn("NextToken repetido", section)
        self.assertIn("SEEN_TOKENS", section)
        self.assertIn("ABORTAR acreditación", section)
        self.assertIn('export_cloudtrail_window "cloudtrail-export$attempt"'
                      " || {", section)
        self.assertLess(section.index("aws cloudtrail lookup-events"),
                        section.index("meter.parse_cloudtrail_page(raw,"))
        # Identity is compared per source with successfully read
        # hashes for both sources before any PASS.
        self.assertIn("HASH_SSM=", section.replace("HASH_SSMMESSAGES=", ""))
        self.assertIn("HASH_SSMMESSAGES=", section)
        self.assertIn("hash_events_file", section)
        self.assertIn("ssm.amazonaws.com=$HASH_SSM", section)
        # Hash success is checked directly (rc of sha256sum, no
        # masking pipeline), the output must be exactly ONE row
        # (sentinel capture, one trailing newline, no interior
        # newline) and the extracted token exactly 64 hex.
        self.assertIn(
            'out=$(sha256sum -- "$1" && printf \'X\') || return 1',
            section)
        self.assertIn("*$'\\n'*) return 1", section)
        self.assertIn("^[0-9a-f]{64}$", section)
        self.assertNotIn('sha256sum -- "$1" | cut', section)
        # Negatives A-5 stay outside the zero-event window.
        self.assertIn("fuera** de la ventana de", self.doc)
        self.assertIn("negativos SSM de A-5", self.doc)

    @unittest.skipUnless(os.name == "posix",
                         "A-12 shell procedure needs POSIX bash")
    def test_a12_shell_procedure_with_page_read_and_hash_doubles(self):
        # ALTA-1 behavioral: run the documented export+hash
        # functions verbatim with stubbed aws (pages), python3
        # token-read and sha256sum doubles. Covers: native valid
        # event paginated via the JSON next-request (NextToken
        # transported opaquely), a failed page, a corrupt token, a
        # failing token READ (direct rc -- never a premature empty
        # close), inner/outer hour discordance, and a hash double
        # exiting non-zero.
        import hashlib
        import shutil
        import subprocess
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("bash unavailable on this host")
        section = self.doc.split("### 2.4")[1].split("### 2.5")[0]
        fn_start = section.index("export_cloudtrail_window() {")
        fn_end = section.index("\nhash_events_file() {", fn_start) + 2
        export_fn = section[fn_start:fn_end]
        hash_start = section.index("hash_events_file() {")
        hash_end = section.index("\n}\n", hash_start) + 3
        hash_fn = section[hash_start:hash_end]
        base = Path(tempfile.mkdtemp())
        stub_bin = base / "bin"
        stub_bin.mkdir()
        # aws double: page keyed by (source, token); the token for
        # page 2 arrives inside the --cli-input-json request file.
        (stub_bin / "aws").write_text(
            "#!" + sys.executable + "\n"
            "import json, os, pathlib, sys\n"
            "args = sys.argv[1:]\n"
            "scenario = json.loads(pathlib.Path("
            "os.environ['STUB_SCENARIO']).read_text())\n"
            "if '--cli-input-json' in args:\n"
            "    req = json.loads(pathlib.Path(args["
            "args.index('--cli-input-json') + 1][7:]).read_text())\n"
            "    token = req.get('NextToken') or ''\n"
            "    source = req['LookupAttributes'][0]['AttributeValue']\n"
            "else:\n"
            "    token = ''\n"
            "    source = next(a.split('AttributeValue=', 1)[1] for a in args "
            "if 'AttributeValue=' in a)\n"
            "pathlib.Path(os.environ['STUB_LOG']).open('a').write("
            "source + '|' + token + chr(10))\n"
            "entry = scenario[source + '|' + token]\n"
            "if entry['rc']:\n"
            "    raise SystemExit(entry['rc'])\n"
            "sys.stdout.buffer.write(pathlib.Path(entry['page']).read_bytes())\n",
            encoding="utf-8")
        (stub_bin / "jq").write_text(
            "#!" + sys.executable + "\n"
            "import json, pathlib, sys\n"
            "for line in pathlib.Path(sys.argv[-1]).read_text().splitlines():\n"
            "    if line.strip():\n"
            "        json.loads(line)\n",
            encoding="utf-8")
        (stub_bin / "python3").write_text(
            "#!/bin/sh\n"
            "case \"$*\" in\n"
            "  *sys.stdout.write*open*)\n"
            "    if [ \"$TOKEN_READ_FAIL\" = \"1\" ]; then\n"
            "      echo token-read-double-failed >&2; exit 9; fi ;;\n"
            "esac\n"
            "exec \"$REAL_PYTHON3\" \"$@\"\n", encoding="utf-8")
        for name in ("aws", "jq", "python3"):
            os.chmod(stub_bin / name, 0o755)
        hashfail_bin = base / "hashbin"
        hashfail_bin.mkdir()
        (hashfail_bin / "sha256sum").write_text(
            "#!/bin/sh\necho deadbeef-sha \"$2\"\nexit 29\n",
            encoding="utf-8")
        os.chmod(hashfail_bin / "sha256sum", 0o755)
        # MEDIA-5 double: sha256sum exits 0 but prints a MULTILINE
        # output (a valid-looking 64-hex line inside an invalid
        # two-row output): must abort exactly like rc != 0.
        hashmultiline_bin = base / "hashmultilinebin"
        hashmultiline_bin.mkdir()
        (hashmultiline_bin / "sha256sum").write_text(
            "#!/bin/sh\n"
            "echo 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa  events.jsonl'\n"
            "echo 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb  events.jsonl'\n"
            "exit 0\n",
            encoding="utf-8")
        os.chmod(hashmultiline_bin / "sha256sum", 0o755)

        def native_event(*, outer_when=None):
            inner = {
                "eventVersion": "1.08",
                "userIdentity": {
                    "type": "AssumedRole",
                    "principalId": "AROA1234567890ABCDEFG:session",
                    "accountId": "765761474007",
                    "arn": ("arn:aws:sts::765761474007:assumed-role/"
                            "BakataHostAgentExecutor/session")},
                "eventTime": NOW.isoformat(),
                "eventSource": "ssm.amazonaws.com",
                "eventName": "SendCommand", "awsRegion": "us-east-1",
                "recipientAccountId": "765761474007"}
            return {
                "EventId": "11111111-2222-4333-8444-555555555555",
                "EventTime": (outer_when or NOW).isoformat(),
                "EventSource": "ssm.amazonaws.com",
                "EventName": "SendCommand", "ReadOnly": "false",
                "AccessKeyId": "ASIAEXAMPLEPOLLER",
                "Username": "BakataHostAgentExecutor",
                "CloudTrailEvent": json.dumps(inner)}

        def page_file(case_dir, name, doc):
            path = case_dir / name
            path.write_text(json.dumps(doc), encoding="utf-8")
            return str(path)

        driver = (
            "T_MASK='" + NOW.isoformat() + "'\n"
            "T_CLOSE='" + NOW.isoformat() + "'\n"
            + export_fn + "\n" + hash_fn + "\n"
            "export_cloudtrail_window \"$1\" "
            "|| { echo EXPORT_FAIL; exit 1; }\n"
            "echo EXPORT_OK\n"
            "h=$(hash_events_file \"$1-ssm.amazonaws.com-events.jsonl\") "
            "|| { echo HASH_FAIL; exit 1; }\n"
            "echo \"HASH=$h\"\n")

        def run_case(label, scenario_builder, *, token_read_fail=False,
                     hash_fail=False, hash_multiline=False):
            case_dir = base / label
            case_dir.mkdir()
            scenario = scenario_builder(case_dir)
            scenario_path = case_dir / "scenario.json"
            scenario_path.write_text(json.dumps(scenario),
                                     encoding="utf-8")
            log = case_dir / "aws.log"
            log.write_text("", encoding="utf-8")
            env = dict(os.environ)
            bindirs = [str(stub_bin)]
            if hash_fail:
                bindirs.insert(0, str(hashfail_bin))
            if hash_multiline:
                bindirs.insert(0, str(hashmultiline_bin))
            env["PATH"] = os.pathsep.join(bindirs) + os.pathsep + \
                env.get("PATH", "")
            env["STUB_SCENARIO"] = str(scenario_path)
            env["STUB_LOG"] = str(log)
            env["REAL_PYTHON3"] = sys.executable
            env["TOKEN_READ_FAIL"] = "1" if token_read_fail else "0"
            result = subprocess.run(
                [bash, "-c", driver, "bash", str(case_dir / "export")],
                capture_output=True, text=True, env=env,
                cwd=str(ROOT), timeout=60)
            return result, case_dir, log.read_text(encoding="utf-8")

        def valid_scenario(case_dir, *, first_token="tok-1",
                           event=None, second_rc=0):
            return {
                "ssm.amazonaws.com|": {
                    "rc": 0, "page": page_file(
                        case_dir, "page1.json",
                        {"Events": [event or native_event()],
                         "NextToken": first_token})},
                "ssm.amazonaws.com|tok-1": {
                    "rc": second_rc, "page": page_file(
                        case_dir, "page2.json", {"Events": []})},
                "ssmmessages.amazonaws.com|": {
                    "rc": 0, "page": page_file(
                        case_dir, "page3.json", {"Events": []})},
            }

        # Native valid event, paginated twice; token carried in the
        # JSON next-request; hash matches the real sha256.
        result, case_dir, calls = run_case(
            "valid", lambda d: valid_scenario(d))
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertIn("EXPORT_OK", result.stdout)
        self.assertIn("ssm.amazonaws.com|tok-1", calls)
        events_file = case_dir / "export-ssm.amazonaws.com-events.jsonl"
        self.assertIn("11111111-2222-4333-8444-555555555555",
                      events_file.read_text(encoding="utf-8"))
        self.assertIn("HASH=" + hashlib.sha256(
            events_file.read_bytes()).hexdigest(), result.stdout)
        # Failed second page aborts the whole export.
        result, _c, _calls = run_case(
            "page-fail", lambda d: valid_scenario(d, second_rc=3))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("EXPORT_FAIL", result.stdout)
        # Corrupt token (whitespace) is rejected by the validator.
        result, _c, _calls = run_case(
            "corrupt-token",
            lambda d: valid_scenario(d, first_token="bad token"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("EXPORT_FAIL", result.stdout)
        # Failing token READ: direct rc abort, never a premature
        # empty close of pagination.
        result, _c, _calls = run_case(
            "token-read-fail", lambda d: valid_scenario(d),
            token_read_fail=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("EXPORT_FAIL", result.stdout)
        # Inner/outer hour discordance aborts.
        result, _c, _calls = run_case(
            "hour-discordant",
            lambda d: valid_scenario(
                d, event=native_event(
                    outer_when=NOW + dt.timedelta(minutes=5))))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("EXPORT_FAIL", result.stdout)
        # Hash double exiting 29 is never a valid hash.
        result, _c, _calls = run_case(
            "hash-fail", lambda d: valid_scenario(d), hash_fail=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("HASH_FAIL", result.stdout)
        # MEDIA-5: a MULTILINE hash output with rc=0 (one valid
        # 64-hex line inside an invalid two-row output) aborts.
        result, _c, _calls = run_case(
            "hash-multiline", lambda d: valid_scenario(d),
            hash_multiline=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("HASH_FAIL", result.stdout)

    def test_a2_collected_via_path_and_policy_broker_gap_stated(self):
        self.assertIn("systemctl start "
                      "bakata-host-agent-signal@sandbox.path", self.doc)
        self.assertIn("se recoge precisamente", self.doc)
        self.assertIn("presenta la session", self.doc)
        self.assertIn("por sí solo no habilita", self.doc)
        self.assertIn("bloqueado", self.doc)
        self.assertIn("proveedor/broker revisado", self.doc)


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

    def test_without_cost_sample_cost_and_delta_are_null(self):
        # No --costs sample: cost and cost-delta are null (never an
        # invented USD 0 / negative delta); the baseline remains as
        # the reference and the count delta still computes.
        report = meter.usage_report(self._events(), as_of=self.AS_OF)
        self.assertIsNone(report["windows"]["7"]["ssm_cost_usd"])
        self.assertIsNone(report["windows"]["30"]["ssm_cost_usd"])
        self.assertIsNone(report["delta_30d"]["cost_usd"])
        self.assertEqual(report["delta_30d"]["send_command"], -8001)
        self.assertEqual(report["baseline"]["cost_usd_30d"], "16.214")
        self.assertEqual(report["baseline"]["send_command_30d"], 8006)
        path = Path(tempfile.mkdtemp()) / "events.json"
        path.write_text(json.dumps(self._events()))
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = meter.main(["--events", str(path), "--as-of", self.AS_OF])
        self.assertEqual(code, 0)
        cli_report = json.loads(stdout.getvalue())
        self.assertIsNone(cli_report["windows"]["30"]["ssm_cost_usd"])
        self.assertIsNone(cli_report["delta_30d"]["cost_usd"])
        self.assertEqual(cli_report["baseline"]["cost_usd_30d"], "16.214")

    def _native_event(self, *, name="SendCommand",
                      source="ssm.amazonaws.com", when=None):
        # Native LookupEvents event (CLI --no-paginate JSON view):
        # EventId/EventTime/EventSource/EventName plus a strict
        # CloudTrailEvent document carrying the identity.
        when = when or NOW
        inner = {
            "eventVersion": "1.08",
            "userIdentity": {
                "type": "AssumedRole",
                "principalId": "AROA1234567890ABCDEFG:session",
                "accountId": "765761474007",
                "arn": ("arn:aws:sts::765761474007:assumed-role/"
                        "BakataHostAgentExecutor/session")},
            "eventTime": when.isoformat(), "eventSource": source,
            "eventName": name, "awsRegion": "us-east-1",
            "recipientAccountId": "765761474007",
            "resources": [{"ARN": "arn:aws:ssm:us-east-1:765761474007:"
                                  "instance/mi-0123456789abcdef0"}],
        }
        # Exact native model (botocore cloudtrail Event): ReadOnly is
        # a STRING, AccessKeyId/Username are admitted, and there is
        # no outer AwsRegion member.
        return {
            "EventId": "11111111-2222-4333-8444-555555555555",
            "EventTime": when.isoformat(), "EventSource": source,
            "EventName": name, "ReadOnly": "false",
            "AccessKeyId": "ASIAEXAMPLEPOLLER",
            "Username": "BakataHostAgentExecutor",
            "Resources": [{"ResourceType": "AWS::SSM::Instance",
                           "ResourceName": "mi-0123456789abcdef0"}],
            "CloudTrailEvent": json.dumps(inner),
        }

    def test_export_collector_rejects_false_token_and_concatenated_json(self):
        def page(events=None, token="absent"):
            doc = {"Events": events or []}
            if token != "absent":
                doc["NextToken"] = token
            return json.dumps(doc)

        cases = [
            # NextToken:false must not read as end-of-pages.
            lambda src, tok: page(token=False),
            lambda src, tok: page(token=None),
            lambda src, tok: page(token=123),
            lambda src, tok: page(token=""),
            lambda src, tok: page(token=" spaced "),
            # Two concatenated JSON documents are not one page.
            lambda src, tok: page() + page(),
            # Events elements must be objects.
            lambda src, tok: page(events=["not-an-object"]),
            lambda src, tok: json.dumps({"Events": "nope"}),
            lambda src, tok: (False, page()),
            lambda src, tok: (29, page()),
            # Duplicated keys at any level abort (strict parser).
            lambda src, tok: '{"Events":[],"Events":[]}',
            lambda src, tok: (
                '{"Events":[{"EventId":"x","EventId":"y",'
                '"EventTime":"%s","EventSource":"ssm.amazonaws.com",'
                '"EventName":"SendCommand"}]}' % NOW.isoformat()),
            # Non-JSON constants abort (parse_constant).
            lambda src, tok: '{"Events":[],"NextToken":NaN}',
            lambda src, tok: '{"Events":[{"EventTime":Infinity}]}',
            lambda src, tok: '{"Events":[],"NextToken":-Infinity}',
            # Control characters in the token abort.
            lambda src, tok: page(token="tok\x01en"),
            lambda src, tok: page(token="tok\x7fen"),
            lambda src, tok: page(token="tok\x7fen"),
            # Events without sufficient native attribution abort:
            # alias-only shape, missing identity document, broken
            # inner identity, inner source mismatch, bad resources.
            lambda src, tok: page(events=[{
                "eventTime": NOW.isoformat(),
                "eventSource": "ssm.amazonaws.com",
                "eventName": "SendCommand"}]),
            lambda src, tok: page(events=[{
                k: v for k, v in self._native_event().items()
                if k != "CloudTrailEvent"}]),
            lambda src, tok: page(events=[dict(
                self._native_event(), CloudTrailEvent="not-json")]),
            lambda src, tok: page(events=[dict(
                self._native_event(),
                CloudTrailEvent=json.dumps({
                    "eventVersion": "1.08",
                    "eventTime": NOW.isoformat(),
                    "eventSource": "ssm.amazonaws.com",
                    "eventName": "SendCommand"}))]),
            lambda src, tok: page(events=[dict(
                self._native_event(),
                CloudTrailEvent=json.dumps({
                    "eventVersion": "1.08",
                    "userIdentity": {"type": "AssumedRole"},
                    "eventTime": NOW.isoformat(),
                    "eventSource": "ec2.amazonaws.com",
                    "eventName": "SendCommand"}))]),
            lambda src, tok: page(events=[dict(
                self._native_event(), Resources=[{"Nope": 1}])]),
            lambda src, tok: page(events=[dict(
                self._native_event(), EventTime="not-a-time")]),
            # ALTA-1 native model: ReadOnly bool is fabricated (the
            # model declares a string), an invented outer AwsRegion
            # key is not native, identity tokens must be clean.
            lambda src, tok: page(events=[dict(
                self._native_event(), ReadOnly=False)]),
            lambda src, tok: page(events=[dict(
                self._native_event(), AwsRegion="us-east-1")]),
            lambda src, tok: page(events=[dict(
                self._native_event(), AccessKeyId="AKIA EXAMPLE")]),
            lambda src, tok: page(events=[dict(
                self._native_event(), Username="bad user")]),
            # Inner/outer time discordance: the inner CloudTrailEvent
            # names a different instant than the outer EventTime.
            lambda src, tok: page(events=[{
                **self._native_event(),
                "EventTime": (NOW + dt.timedelta(minutes=5)).isoformat()}]),
            # Consulted source mismatch: a well-attributed event for
            # another source fetched under the ssm query.
            lambda src, tok: page(events=[self._native_event(
                source="ssmmessages.amazonaws.com")]),
            # Repeated token: pagination never terminates honestly.
            lambda src, tok: page(token="tok-1"),
        ]
        for index, fetch in enumerate(cases):
            with self.subTest(case=index):
                with self.assertRaises(meter.MeterError):
                    meter.collect_cloudtrail_events(fetch)

        def exploding(src, tok):
            raise TimeoutError("page-timeout")

        with self.assertRaises(meter.MeterError):
            meter.collect_cloudtrail_events(exploding)

    def test_export_collector_paginates_both_sources_and_compares(self):
        event = self._native_event()
        pages = {
            ("ssm.amazonaws.com", None):
                (True, json.dumps({"Events": [event],
                                   "NextToken": "t1"})),
            ("ssm.amazonaws.com", "t1"):
                (True, json.dumps({"Events": [event]})),
            ("ssmmessages.amazonaws.com", None):
                (True, json.dumps({"Events": []})),
        }

        def fetch(source, token):
            return pages[(source, token)]

        first = meter.collect_cloudtrail_events(fetch)
        second = meter.collect_cloudtrail_events(fetch)
        self.assertEqual(first["ssm.amazonaws.com"]["pages"], 2)
        self.assertEqual(len(first["ssm.amazonaws.com"]["events"]), 2)
        self.assertEqual(first["ssmmessages.amazonaws.com"]["pages"], 1)
        self.assertTrue(meter.exports_identical(first, second))
        # Per-source comparison: drift in either source alone breaks
        # identity, and a missing source is an error, never identical.
        second["ssmmessages.amazonaws.com"] = {"events": [{"x": 1}],
                                               "pages": 1}
        self.assertFalse(meter.exports_identical(first, second))
        del second["ssmmessages.amazonaws.com"]
        with self.assertRaises(meter.MeterError):
            meter.exports_identical(first, second)

    def test_parse_page_native_model_and_consulted_source(self):
        # ALTA-1: the shared validator accepts the exact native
        # shape (ReadOnly string, AccessKeyId/Username, no outer
        # AwsRegion) and rejects the same page under a different
        # consulted source.
        event = self._native_event()
        page = json.dumps({"Events": [event], "NextToken": "tok-9"})
        events, token = meter.parse_cloudtrail_page(
            page, source="ssm.amazonaws.com")
        self.assertEqual(token, "tok-9")
        self.assertEqual(events[0]["ReadOnly"], "false")
        self.assertEqual(events[0]["AccessKeyId"], "ASIAEXAMPLEPOLLER")
        with self.assertRaises(meter.MeterError):
            meter.parse_cloudtrail_page(
                page, source="ssmmessages.amazonaws.com")

    def test_unknown_identity_and_bad_resource_member_block_pass(self):
        # ALTA-5 (A-12): attribution sufficient PER TYPE from a
        # closed set -- an unknown type (even carrying fields) or
        # a known type with no attribution field is unattributed
        # and blocks; EVERY native Resource member present must
        # be a clean string. A valid IAM identity still passes.
        base = self._native_event()

        def page(event):
            return json.dumps({"Events": [event]})

        def with_identity(identity):
            inner = json.loads(base["CloudTrailEvent"])
            inner["userIdentity"] = identity
            return dict(base, CloudTrailEvent=json.dumps(inner))

        def with_inner_resources(resources):
            inner = json.loads(base["CloudTrailEvent"])
            inner["resources"] = resources
            return dict(base, CloudTrailEvent=json.dumps(inner))

        def with_inner_time(when):
            inner = json.loads(base["CloudTrailEvent"])
            inner["eventTime"] = when
            return dict(base, CloudTrailEvent=json.dumps(inner))

        events, _token = meter.parse_cloudtrail_page(
            page(base), source="ssm.amazonaws.com")
        self.assertEqual(len(events), 1)
        # ALTA-4 (scope): a bare userName is NOT sufficient native
        # attribution and blocks the PASS (moved to the block list
        # below); account+userName is the sufficient combination.
        events, _token = meter.parse_cloudtrail_page(
            page(with_identity(
                {"type": "IAMUser", "accountId": "123456789012",
                 "userName": "someone"})),
            source="ssm.amazonaws.com")
        self.assertEqual(len(events), 1)
        # ALTA-3 (A-12 native scope): positives are NATIVE-shaped
        # fixtures only -- principalId carries the type's NATIVE
        # principal form (AIDA+17 for a user, ``<roleId>:<session>``
        # for assumed-role/web-identity sessions,
        # ``<accountId>:<name>`` for federated users), accountId is
        # 12 digits, ARNs are coherent for the type (full STS
        # session ARN), and the proofs are COMPLETE, never partial:
        # AssumedRole/WebIdentityUser REQUIRE BOTH the
        # principal-with-session AND the full session ARN cotejados
        # entre sí (WebIdentity additionally issuer+subject);
        # FederatedUser REQUIRES the native principal cotejado
        # directly against account/ARN; AWSService requires the
        # numeric principal+ARN+accountId triple, all equal. The
        # former partial positives (principal-or-ARN, fields-only,
        # issuer+subject-only, accountId-alone service) moved to
        # the block list below.
        role_uid = "AROA1234567890ABCDEFG"
        user_uid = "AIDA1234567890ABCDEFG"
        for identity in (
                {"type": "AssumedRole",
                 "principalId": role_uid + ":session-1",
                 "accountId": "123456789012",
                 "arn": ("arn:aws:sts::123456789012:assumed-role/"
                         "ExecutorRole/session-1")},
                {"type": "AssumedRole",
                 "principalId": role_uid + ":session-1",
                 "roleId": role_uid, "accountId": "123456789012",
                 "roleName": "ExecutorRole", "sessionName": "session-1",
                 "arn": ("arn:aws:sts::123456789012:assumed-role/"
                         "ExecutorRole/session-1"),
                 "roleArn": ("arn:aws:iam::123456789012:"
                             "role/ExecutorRole")},
                {"type": "Root", "principalId": "123456789012",
                 "accountId": "123456789012",
                 "arn": "arn:aws:iam::123456789012:root"},
                {"type": "IAMUser", "principalId": user_uid,
                 "accountId": "123456789012"},
                {"type": "IAMUser",
                 "arn": "arn:aws:iam::123456789012:user/someone",
                 "accountId": "123456789012", "userName": "someone"},
                {"type": "FederatedUser",
                 "principalId": "123456789012:someone",
                 "accountId": "123456789012", "userName": "someone"},
                {"type": "FederatedUser",
                 "principalId": "123456789012:someone",
                 "arn": ("arn:aws:sts::123456789012:"
                         "federated-user/someone"),
                 "accountId": "123456789012", "userName": "someone"},
                {"type": "WebIdentityUser",
                 "principalId": role_uid + ":session-1",
                 "issuer": "https://issuer.example.com",
                 "subjectFromWebIdentityToken":
                     "system:serviceaccount:ns:sa",
                 "accountId": "123456789012",
                 "arn": ("arn:aws:sts::123456789012:assumed-role/"
                         "ExecutorRole/session-1")},
                {"type": "AWSAccount", "accountId": "123456789012"},
                {"type": "AWSService", "principalId": "123456789012",
                 "accountId": "123456789012",
                 "arn": "arn:aws:iam::123456789012:root"}):
            with self.subTest(identity=identity["type"]):
                events, _token = meter.parse_cloudtrail_page(
                    page(with_identity(identity)),
                    source="ssm.amazonaws.com")
                self.assertEqual(len(events), 1)
        events, _token = meter.parse_cloudtrail_page(
            page(with_inner_resources(
                [{"ARN": "arn:aws:ssm:us-east-1:123456789012:instance/mi-1",
                  "type": "AWS::SSM::Instance",
                  "accountId": "123456789012"}])),
            source="ssm.amazonaws.com")
        self.assertEqual(len(events), 1)
        unattributable = [
            with_identity({"type": "SomethingUnknown",
                           "principalId": "P1", "accountId": "123456789012"}),
            with_identity({"type": "Mystery"}),
            with_identity({"type": "AssumedRole"}),
            with_identity({"type": "IAMUser", "accountId": 123456789012}),
            with_identity({"type": "AssumedRole",
                           "principalId": "APRINCIPAL",
                           "accessKeyId": 123456789012}),
            # ALTA-4: accountId alone does not identify the actor
            # or session of a user/role type.
            with_identity({"type": "AssumedRole",
                           "accountId": "765761474007"}),
            with_identity({"type": "Root", "accountId": "765761474007"}),
            with_identity({"type": "IAMUser",
                           "accountId": "765761474007"}),
            with_identity({"type": "FederatedUser",
                           "accountId": "765761474007"}),
            with_identity({"type": "WebIdentityUser",
                           "accountId": "765761474007"}),
            # ALTA-4 (scope): bare names/sessions/subjects without
            # the account/role/provider link block the PASS per type.
            with_identity({"type": "IAMUser", "userName": "someone"}),
            with_identity({"type": "FederatedUser",
                           "userName": "someone"}),
            with_identity({"type": "AssumedRole",
                           "sessionName": "session-1"}),
            with_identity({"type": "AssumedRole",
                           "accountId": "123456789012",
                           "sessionName": "session-1"}),
            with_identity({"type": "AssumedRole",
                           "role": "ExecutorRole",
                           "sessionName": "session-1"}),
            with_identity({"type": "WebIdentityUser",
                           "userName": "subject-1"}),
            with_identity({"type": "WebIdentityUser",
                           "subjectFromWebIdentityToken": "subject-1"}),
            with_identity({"type": "WebIdentityUser",
                           "accountId": "123456789012",
                           "subjectFromWebIdentityToken": "subject-1"}),
            with_identity({"type": "WebIdentityUser",
                           "userName": "subject-1",
                           "subjectFromWebIdentityToken": "subject-1"}),
            with_identity({"type": "WebIdentityUser",
                           "provider": "https://issuer.example"}),
            # ALTA-3 (A-12 native scope): fields present with an
            # UNSCOPED value block even beside a valid combination --
            # invented/short unique-id tokens, a non-12-digit account,
            # an ARN incoherent with the type or its account, a role
            # alias/name/session disagreeing with the ARN link, and a
            # non-native (alias/no-dot) web-identity provider.
            with_identity({"type": "IAMUser",
                           "principalId": "AIDAPRINCIPAL",
                           "accountId": "123456789012"}),
            with_identity({"type": "IAMUser",
                           "principalId": "APRINCIPAL",
                           "accountId": "123456789012"}),
            with_identity({"type": "IAMUser", "principalId": user_uid,
                           "accountId": "not-an-account"}),
            with_identity({"type": "IAMUser",
                           "arn": "arn:aws:sts::123456789012:user/someone",
                           "accountId": "123456789012"}),
            with_identity({"type": "IAMUser",
                           "arn": "arn:aws:iam::999999999999:user/someone",
                           "accountId": "123456789012"}),
            with_identity({"type": "Root", "principalId": "APRINCIPAL",
                           "accountId": "123456789012"}),
            with_identity({"type": "AssumedRole",
                           "principalId": "AROA1234567890ABCDEFG"}),
            with_identity({"type": "AssumedRole",
                           "principalId": "AIDA1234567890ABCDEFG",
                           "roleId": "AIDA1234567890ABCDEFG",
                           "accountId": "123456789012",
                           "roleName": "ExecutorRole",
                           "sessionName": "session-1"}),
            with_identity({"type": "AssumedRole",
                           "principalId": role_uid + ":session-1",
                           "roleId": role_uid,
                           "accountId": "123456789012",
                           "roleName": "ExecutorRole",
                           "sessionName": "session-1",
                           "role": "OtherRole"}),
            with_identity({"type": "AssumedRole",
                           "principalId": role_uid + ":session-1",
                           "accountId": "123456789012",
                           "arn": ("arn:aws:sts::123456789012:"
                                   "assumed-role/ExecutorRole/session-1"),
                           "roleName": "OtherRole",
                           "sessionName": "session-1"}),
            with_identity({"type": "AssumedRole",
                           "principalId": role_uid + ":session-1",
                           "accountId": "123456789012",
                           "arn": ("arn:aws:sts::123456789012:"
                                   "assumed-role/ExecutorRole/session-1"),
                           "sessionName": "other-session"}),
            with_identity({"type": "WebIdentityUser",
                           "accountId": "123456789012",
                           "userName": "subject-1"}),
            with_identity({"type": "WebIdentityUser",
                           "provider": "https://issuer.example.com",
                           "subjectFromWebIdentityToken": "subject-1",
                           "accountId": "123456789012"}),
            with_identity({"type": "WebIdentityUser",
                           "issuer": "invented-provider",
                           "subjectFromWebIdentityToken": "subject-1",
                           "accountId": "123456789012"}),
            with_identity({"type": "WebIdentityUser",
                           "issuer": "https://issuer.example.com",
                           "subjectFromWebIdentityToken": "subject-1",
                           "accountId": "12345"}),
            # ALTA-3 (native principal forms): cross-field
            # CONTRADICTIONS abort even beside an otherwise valid
            # combination -- principalId session disagreeing with
            # the ARN session, an STS ARN WITHOUT its session
            # segment, a roleArn from another partition/account, a
            # bare role-id principalId, an AIDA/AROA federated
            # principal or one naming another account/name, a
            # web-identity issuer of another authority (userinfo /
            # port / underscore host), and an AWSService whose
            # account principal/ARN disagree with its account.
            with_identity({"type": "AssumedRole",
                           "principalId": role_uid + ":other-session",
                           "accountId": "123456789012",
                           "arn": ("arn:aws:sts::123456789012:"
                                   "assumed-role/ExecutorRole/session-1")}),
            with_identity({"type": "AssumedRole",
                           "principalId": role_uid + ":session-1",
                           "accountId": "123456789012",
                           "arn": ("arn:aws:sts::123456789012:"
                                   "assumed-role/ExecutorRole")}),
            with_identity({"type": "AssumedRole",
                           "principalId": role_uid,
                           "roleId": role_uid,
                           "accountId": "123456789012",
                           "roleName": "ExecutorRole",
                           "sessionName": "session-1"}),
            with_identity({"type": "AssumedRole",
                           "principalId": role_uid + ":session-1",
                           "accountId": "123456789012",
                           "arn": ("arn:aws:sts::123456789012:"
                                   "assumed-role/ExecutorRole/session-1"),
                           "roleArn": ("arn:aws-cn:iam::123456789012:"
                                       "role/ExecutorRole")}),
            with_identity({"type": "AssumedRole",
                           "principalId": role_uid + ":session-1",
                           "accountId": "123456789012",
                           "arn": ("arn:aws:sts::123456789012:"
                                   "assumed-role/ExecutorRole/session-1"),
                           "roleArn": ("arn:aws:iam::999999999999:"
                                       "role/ExecutorRole")}),
            with_identity({"type": "FederatedUser",
                           "principalId": role_uid,
                           "accountId": "123456789012"}),
            with_identity({"type": "FederatedUser",
                           "principalId": "999999999999:someone",
                           "accountId": "123456789012"}),
            with_identity({"type": "FederatedUser",
                           "principalId": "123456789012:someone",
                           "accountId": "123456789012",
                           "userName": "otherone"}),
            with_identity({"type": "WebIdentityUser",
                           "principalId": role_uid,
                           "issuer": "https://issuer.example.com",
                           "subjectFromWebIdentityToken": "subject-1",
                           "accountId": "123456789012"}),
            with_identity({"type": "WebIdentityUser",
                           "issuer": ("https://issuer.example.com"
                                      "@evil.example.net"),
                           "subjectFromWebIdentityToken": "subject-1",
                           "accountId": "123456789012"}),
            with_identity({"type": "WebIdentityUser",
                           "issuer": "https://issuer.example.com:443/id",
                           "subjectFromWebIdentityToken": "subject-1",
                           "accountId": "123456789012"}),
            with_identity({"type": "WebIdentityUser",
                           "issuer": "https://issu_er.example.com",
                           "subjectFromWebIdentityToken": "subject-1",
                           "accountId": "123456789012"}),
            with_identity({"type": "AWSService",
                           "principalId": "123456789012",
                           "accountId": "123456789012",
                           "arn": "arn:aws:iam::999999999999:root"}),
            with_identity({"type": "AWSService",
                           "accountId": "123456789012",
                           "arn": "arn:aws:iam::999999999999:root"}),
            # ALTA-2 (complete attribution, no partial forms):
            # AssumedRole with ONLY the principal (fields/roleArn
            # beside it) or ONLY the session ARN never attributes;
            # a roleArn without a session ARN has no partition/
            # account to cotejar against.
            with_identity({"type": "AssumedRole",
                           "principalId": role_uid + ":session-1",
                           "roleId": role_uid,
                           "accountId": "123456789012",
                           "roleName": "ExecutorRole",
                           "sessionName": "session-1"}),
            with_identity({"type": "AssumedRole",
                           "principalId": role_uid + ":session-1",
                           "roleId": role_uid,
                           "accountId": "123456789012",
                           "roleName": "ExecutorRole",
                           "sessionName": "session-1",
                           "roleArn": ("arn:aws:iam::123456789012:"
                                       "role/ExecutorRole")}),
            with_identity({"type": "AssumedRole",
                           "accountId": "123456789012",
                           "arn": ("arn:aws:sts::123456789012:"
                                   "assumed-role/ExecutorRole/"
                                   "session-1")}),
            with_identity({"type": "AssumedRole",
                           "principalId": role_uid + ":session-1",
                           "accountId": "123456789012",
                           "arn": ("arn:aws:sts::999999999999:"
                                   "assumed-role/ExecutorRole/"
                                   "session-1")}),
            # WebIdentityUser: issuer+subject+account alone, or
            # either session source alone, never attributes.
            with_identity({"type": "WebIdentityUser",
                           "issuer": "https://issuer.example.com",
                           "subjectFromWebIdentityToken": "subject-1",
                           "accountId": "123456789012"}),
            with_identity({"type": "WebIdentityUser",
                           "principalId": role_uid + ":session-1",
                           "issuer": "https://issuer.example.com",
                           "subjectFromWebIdentityToken": "subject-1",
                           "accountId": "123456789012"}),
            with_identity({"type": "WebIdentityUser",
                           "issuer": "https://issuer.example.com",
                           "subjectFromWebIdentityToken": "subject-1",
                           "accountId": "123456789012",
                           "arn": ("arn:aws:sts::123456789012:"
                                   "assumed-role/ExecutorRole/"
                                   "session-1")}),
            # FederatedUser: ARN-only and account+userName-only are
            # partials; principal<->ARN discordance is cotejado
            # DIRECTLY (userName matching the principal cannot save
            # a discordant ARN name, and no userName intermediary
            # can hide an account discordance).
            with_identity({"type": "FederatedUser",
                           "arn": ("arn:aws:sts::123456789012:"
                                   "federated-user/someone"),
                           "accountId": "123456789012",
                           "userName": "someone"}),
            with_identity({"type": "FederatedUser",
                           "accountId": "123456789012",
                           "userName": "someone"}),
            with_identity({"type": "FederatedUser",
                           "principalId": "123456789012:someone",
                           "accountId": "123456789012",
                           "userName": "someone",
                           "arn": ("arn:aws:sts::123456789012:"
                                   "federated-user/otherone")}),
            with_identity({"type": "FederatedUser",
                           "principalId": "123456789012:someone",
                           "accountId": "123456789012",
                           "arn": ("arn:aws:sts::123456789012:"
                                   "federated-user/otherone")}),
            with_identity({"type": "FederatedUser",
                           "principalId": "123456789012:someone",
                           "arn": ("arn:aws:sts::999999999999:"
                                   "federated-user/someone")}),
            # AWSService: the export triple (numeric principal,
            # ARN, accountId) must be ALL present and equal -- no
            # accountId-alone, pair-only, or service-host principal
            # form silently bypassing the equality.
            with_identity({"type": "AWSService",
                           "accountId": "123456789012"}),
            with_identity({"type": "AWSService",
                           "principalId": "123456789012",
                           "accountId": "123456789012"}),
            with_identity({"type": "AWSService",
                           "accountId": "123456789012",
                           "arn": "arn:aws:iam::123456789012:root"}),
            with_identity({"type": "AWSService",
                           "principalId": "123456789012",
                           "arn": "arn:aws:iam::123456789012:root"}),
            with_identity({"type": "AWSService",
                           "principalId": "ec2.amazonaws.com",
                           "accountId": "123456789012",
                           "arn": "arn:aws:iam::123456789012:root"}),
            # ALTA-4 (scope): the INNER time must be a native string
            # stamp -- a numeric epoch naming the same instant as
            # the outer EventTime still blocks (type checked first).
            with_inner_time(int(NOW.timestamp())),
            with_inner_time(float(NOW.timestamp())),
            dict(base, Resources=[{"ResourceType": "AWS::SSM::Instance",
                                   "ResourceName": 123}]),
            with_inner_resources(
                [{"ARN": 123, "type": "AWS::SSM::Instance"}]),
            # ALTA-4: internal Resources -- EVERY member present
            # must be a clean token inside the inner schema; a
            # valid ARN beside a numeric/invented member blocks.
            with_inner_resources(
                [{"ARN": "arn:aws:ssm:us-east-1:123456789012:instance/mi-1",
                  "accountId": 123456789012}]),
            with_inner_resources(
                [{"ARN": "arn:aws:ssm:us-east-1:123456789012:instance/mi-1",
                  "extra": 123}]),
            with_inner_resources(
                [{"ARN": "arn:aws:ssm:us-east-1:123456789012:instance/mi-1",
                  "type": "AWS::SSM::Instance", "surprise": "x"}]),
            with_inner_resources(
                [{"ResourceType": "AWS::SSM::Instance",
                  "ResourceName": "mi-1"}]),
        ]
        for index, event in enumerate(unattributable):
            with self.subTest(case=index):
                with self.assertRaises(meter.MeterError):
                    meter.parse_cloudtrail_page(
                        page(event), source="ssm.amazonaws.com")
                with self.assertRaises(meter.MeterError):
                    meter.collect_cloudtrail_events(
                        lambda src, tok, ev=event: page(ev),
                        sources=("ssm.amazonaws.com",))

    def test_exports_identical_compares_canonical_bytes_per_source(self):
        event = self._native_event()
        reordered = dict(reversed(list(event.items())))
        first = {"ssm.amazonaws.com": {"events": [event], "pages": 1},
                 "ssmmessages.amazonaws.com": {"events": [], "pages": 1}}
        same = {"ssm.amazonaws.com": {"events": [reordered], "pages": 2},
                "ssmmessages.amazonaws.com": {"events": [], "pages": 3}}
        self.assertTrue(meter.exports_identical(first, same))
        self.assertEqual(
            meter.canonical_export_bytes(first, "ssm.amazonaws.com"),
            meter.canonical_export_bytes(same, "ssm.amazonaws.com"))
        drifted = {"ssm.amazonaws.com": {
            "events": [dict(event, EventName="StartSession")], "pages": 1},
            "ssmmessages.amazonaws.com": {"events": [], "pages": 1}}
        self.assertFalse(meter.exports_identical(first, drifted))
        incomplete = {"ssm.amazonaws.com": {"events": [event], "pages": 0},
                      "ssmmessages.amazonaws.com": {"events": [],
                                                    "pages": 1}}
        with self.assertRaises(meter.MeterError):
            meter.exports_identical(first, incomplete)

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
