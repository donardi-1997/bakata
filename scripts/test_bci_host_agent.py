"""Offline contract and runtime tests for the pull-based Host Agent MVP.

No AWS, no network, no real host. Fake S3 (versioned, conditional), injected
local lock and directory-fsync doubles; POSIX-only behaviour is skipped on
Windows with an explicit reason.
"""
import base64
import contextlib
import datetime as dt
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/host-agent"))

import bakata_candidate_runtime_layer as layer  # noqa: E402
import bakata_prod_upstream as pins  # noqa: E402
import bakata_ops_ssm as ssm  # noqa: E402
import bakata_prod_release_executor as prod_executor  # noqa: E402
import bakata_ops_targets as targets  # noqa: E402
import host_agent_catalog as catalog  # noqa: E402
import host_agent_claim as claim  # noqa: E402
import host_agent_cli as cli  # noqa: E402
import host_agent_envelope as envelope  # noqa: E402
import host_agent_identity as identity  # noqa: E402
import host_agent_observe as observe  # noqa: E402
import host_agent_receipt as receipt  # noqa: E402
import host_agent_runtime as runtime  # noqa: E402
import host_agent_sdk as sdk  # noqa: E402
import host_agent_signal_gate as signal_gate  # noqa: E402
import host_agent_slot as slot  # noqa: E402
import host_agent_stage as stage  # noqa: E402
import host_agent_state as state  # noqa: E402
import test_bci_host_agent_ed25519 as ed_fixtures  # noqa: E402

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
    """Versioned in-memory S3 with conditional create and injectable ACK loss."""

    def __init__(self):
        self.objects = {}
        self.puts = []
        self.gets = []
        self.fail_before_put = 0
        self.fail_after_put = 0
        self._counter = 0

    def put_object(self, **kwargs):
        self.puts.append(dict(kwargs))
        key = kwargs["Key"]
        if self.fail_before_put:
            self.fail_before_put -= 1
            raise TimeoutError("send-timeout")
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
            "ChecksumSHA256": base64.b64encode(hashlib.sha256(body).digest()).decode(),
            "ServerSideEncryption": kwargs.get("ServerSideEncryption"),
            "ContentType": kwargs.get("ContentType"),
        }
        self.objects.setdefault(key, []).append(record)
        result = {name: record[name] for name in (
            "VersionId", "ETag", "ChecksumSHA256", "ServerSideEncryption")}
        if self.fail_after_put:
            self.fail_after_put -= 1
            raise TimeoutError("ack-lost")
        return result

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


class ShortBody:
    """Body whose read() returns fewer bytes than ContentLength
    advertises, without raising (premature EOF)."""

    def __init__(self, raw):
        self._raw = raw[:-1] if raw else raw

    def read(self, size=-1):
        return self._raw

    def close(self):
        pass


class ExcessBody:
    """Body returning MORE bytes than ContentLength advertises.

    The advertised length is never accredited as the complete body
    (the read is bounded at MAX_BYTES+1 and the excess is not EOF
    within the object), so no identity digest may attach to it.
    """

    def __init__(self, raw):
        self._raw = raw + b"x" if raw else raw

    def read(self, size=-1):
        return self._raw

    def close(self):
        pass


def wrap_key_bodies(s3, key, make_body):
    """Wrap ``s3.get_object``: ``key`` bodies are replaced by ``make_body``."""
    original = s3.get_object
    flag = {"on": True}

    def wrapped(**kwargs):
        obj = original(**kwargs)
        if flag["on"] and kwargs.get("Key") == key:
            obj = dict(obj)
            obj["Body"] = make_body(obj["Body"].read())
        return obj

    s3.get_object = wrapped
    return flag


class CloseTimeoutBody:
    """Valid body whose close() times out (must not mask the read)."""

    def __init__(self, raw):
        self._stream = io.BytesIO(raw)

    def read(self, size=-1):
        return self._stream.read(size)

    def close(self):
        raise TimeoutError("body-close-timeout")


def truncate_key_bodies(s3, key):
    """Wrap ``s3.get_object``: ``key`` reads come back short.

    Returns the enabled flag dict; set ``flag["on"] = False`` to
    restore full reads. ContentLength/Checksum stay those of the
    full object, exactly like a premature-EOF transport body.
    """
    original = s3.get_object
    flag = {"on": True}

    def wrapped(**kwargs):
        obj = original(**kwargs)
        if flag["on"] and kwargs.get("Key") == key:
            obj = dict(obj)
            obj["Body"] = ShortBody(obj["Body"].read())
        return obj

    s3.get_object = wrapped
    return flag


class FakeLocks:
    """Shared exclusivity across LocalState instances in one test process."""

    def __init__(self):
        self.held = set()

    def factory(self, path):
        locks = self

        class Handle:
            def __init__(self):
                if path in locks.held:
                    raise state.GuardBusy("guard-busy")
                locks.held.add(path)

            def release(self):
                locks.held.discard(path)

        return Handle()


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

    def advance(self, seconds):
        self.wall += dt.timedelta(seconds=seconds)
        self.mono += seconds

    def jump_wall(self, seconds):
        self.wall += dt.timedelta(seconds=seconds)


def make_state(root, locks=None, fsync=None, delivery_uid=None, delivery_gid=None):
    return state.LocalState(
        root, lock_factory=(locks.factory if locks else lambda path: NullHandle()),
        fsync_dir=fsync or (lambda path: None),
        delivery_uid=delivery_uid, delivery_gid=delivery_gid)


def operation(*, sequence=1, epoch=1, profile="host-health", operation_id=OP,
              nonce=NONCE, not_before=NOW, claim_before=None, kind="observe",
              parameters=None):
    if parameters is None:
        parameters = {"profile": profile} if kind == "observe" else {}
    return {
        "schema": envelope.SCHEMA,
        "operation_id": operation_id,
        "nonce": nonce,
        "host_id": HOST,
        "host_epoch": epoch,
        "sequence": sequence,
        "type": kind,
        "parameters": parameters,
        "parameters_sha256": hashlib.sha256(
            envelope.canonical(parameters)).hexdigest(),
        "not_before": not_before.isoformat(),
        "claim_before": (claim_before or not_before
                         + dt.timedelta(minutes=15)).isoformat(),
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


def publish(s3, op, approval=None, *, install_pins=None):
    row = approval or approval_for(op)
    raw = envelope.canonical(
        ed_fixtures.signed_approval(op, row, install_pins=install_pins))
    result = s3.put_raw(slot.approval_key(HOST, op["operation_id"]), raw)
    op = dict(op, approval={"version_id": result["VersionId"],
                            "sha256": envelope.digest(raw)})
    s3.put_raw(slot.slot_key(HOST), envelope.canonical(op))
    return op


def delivery(s3):
    return slot.SlotReader(s3, HOST).read()


def stub_observation(op, clock):
    return {"schema": observe.OBSERVATION_SCHEMA,
            "profile": op["parameters"]["profile"],
            "captured": clock.now().isoformat()}


def make_agent(s3, root, *, locks=None, fsync=None, observe_fn=None, clock=None,
               stage_executor=None, install_executor=None, stage_only=False,
               install_only=False, delivery_uid=None, delivery_gid=None,
               local_state=None):
    clock = clock or FakeClock()
    calls = []
    local = local_state or make_state(
        root, locks, fsync, delivery_uid=delivery_uid, delivery_gid=delivery_gid)

    def default_observe(op):
        calls.append(op)
        return stub_observation(op, clock)

    # Offline narrowed-session double: Agent now fails closed without a
    # per-operation factory, so the fake provider returns the same fake
    # store (policy construction itself is covered in
    # test_bci_host_agent_session_policy.py and the poll-signal sandbox).
    agent = runtime.Agent(
        identity.HostIdentity(HOST, 1),
        slot.SlotReader(s3, HOST),
        slot.ApprovalReader(s3, HOST, load_owner_keys=ed_fixtures.owner_fixture_registry,
                            now=clock.now),
        claim.ClaimStore(s3, HOST), local, receipt.ReceiptStore(s3, HOST),
        observe_fn or default_observe, now=clock.now, monotonic=clock.monotonic,
        stage_executor=stage_executor, install_executor=install_executor,
        stage_only=stage_only, install_only=install_only,
        session_policy_client_factory=lambda operation: s3)
    return agent, local, clock, calls


class OwnerApprovalRuntimeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.s3 = FakeS3()
        self.agent, self.local, self.clock, self.calls = make_agent(self.s3, directory.name)
        self.op = operation()
        self.approval = approval_for(self.op)

    def publish(self, signed, op=None):
        op = self.op if op is None else op
        raw = envelope.canonical(signed)
        result = self.s3.put_raw(slot.approval_key(HOST, op["operation_id"]), raw)
        delivery_op = dict(op, approval={"version_id": result["VersionId"],
                                        "sha256": envelope.digest(raw)})
        self.s3.put_raw(slot.slot_key(HOST), envelope.canonical(delivery_op))

    def assert_no_effect(self, op=OP, reason="approval-unverified"):
        outcome = self.agent.process(delivery(self.s3))
        self.assertEqual(outcome["reason"], reason, outcome)
        self.assertNotIn(slot.claim_key(HOST, op), self.s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, op), self.s3.objects)

    def test_unsigned_approval_never_claims(self):
        self.publish(self.approval)
        self.assert_no_effect()
        self.assertEqual(self.calls, [])

    def test_wrong_key_cannot_satisfy_owner_key_id(self):
        key = ed_fixtures.Ed25519PrivateKey.generate()
        owner_kid = ed_fixtures.key_id("owner-authorization", ed_fixtures.owner_fixture_key())
        self.publish(ed_fixtures.signed_approval(self.op, self.approval,
                                                 private=key, kid=owner_kid))
        self.assert_no_effect()
        self.assertEqual(self.calls, [])

    def test_verifier_key_cannot_sign_owner_act(self):
        key = ed_fixtures.Ed25519PrivateKey.generate()
        verifier_key = ed_fixtures.entry("verifier-attestation", key, not_before=0,
                                         not_after=4102444800)
        keys = json.loads(ed_fixtures.owner_fixture_registry())["keys"]
        self.agent.approvals.load_owner_keys = lambda: ed_fixtures.registry(keys + [verifier_key])
        self.publish(ed_fixtures.signed_approval(self.op, self.approval, private=key,
                                                 kid=verifier_key["key_id"]))
        self.assert_no_effect()
        self.assertEqual(self.calls, [])

    def test_revocation_after_signing_blocks_fresh_claim(self):
        signed = ed_fixtures.signed_approval(self.op, self.approval)
        self.publish(signed)
        keys = json.loads(ed_fixtures.owner_fixture_registry())["keys"]
        self.clock.advance(1)
        keys[0]["revoked_at"] = int(self.clock.now().timestamp())
        self.agent.approvals.load_owner_keys = lambda: ed_fixtures.registry(keys)
        self.assert_no_effect()
        self.assertEqual(self.calls, [])

    def test_reusing_owner_act_with_new_slot_nonce_fails(self):
        self.publish(ed_fixtures.signed_approval(self.op, self.approval),
                     dict(self.op, nonce="d" * 64))
        self.assert_no_effect()
        self.assertEqual(self.calls, [])

    def test_unknown_contract_version_fails_closed(self):
        signed = ed_fixtures.signed_approval(self.op, self.approval)
        act = signed["owner_act"]
        act["schema"] = "bakata-host-agent-act-v999"
        message = ed_fixtures.ed.signing_message(act)
        act["signature_ed25519"] = ed_fixtures.b64(ed_fixtures.owner_fixture_key().sign(message))
        self.publish(signed)
        self.assert_no_effect()
        self.assertEqual(self.calls, [])

    def test_reuse_of_consumed_sequence_with_a_new_signed_operation_fails(self):
        self.publish(ed_fixtures.signed_approval(self.op, self.approval))
        self.assertEqual(self.agent.process(delivery(self.s3))["state"], "succeeded")
        next_op = dict(self.op, operation_id="e" * 64, nonce="f" * 64)
        self.publish(ed_fixtures.signed_approval(next_op, approval_for(next_op)), next_op)
        self.assert_no_effect(op=next_op["operation_id"], reason="replay-or-regression")
        self.assertEqual(len(self.calls), 1)


# ---------------------------------------------------------------------------
# release.stage helpers: fake S3 + real temp filesystem, injected verifier.
# ---------------------------------------------------------------------------

SHA = "1" * 40
OTHER_SHA = "9" * 40
BPR_DIGEST = "2" * 64
COMPOSITE_SCHEMA = "bakata-composite-runtime-v1"


def composite_files():
    return {
        "wp-content/themes/bakata/style.css": b"theme",
        "wp-content/plugins/bakata-core/bakata-core.php": b"core",
        "wp-content/plugins/woocommerce-mercadopago/woocommerce-mercadopago.php": b"mp",
        "wp-content/themes/bakata/assets/fonts/inter.woff2": b"font",
    }


def composite_manifest(files, *, sha=SHA, bpr=BPR_DIGEST, aux=None):
    return {"schema": COMPOSITE_SCHEMA, "source_commit": sha,
            "bpr_artifact_sha256": bpr,
            "auxiliary_manifest_sha256": aux or pins.AUXILIARY_MANIFEST_SHA256,
            "files": [{"path": name, "bytes": len(data),
                       "sha256": hashlib.sha256(data).hexdigest()}
                      for name, data in sorted(files.items())]}


def canonical_json(row):
    return json.dumps(row, sort_keys=True, separators=(",", ":")).encode()


def zip_payload(entries):
    """Build a ZIP from (name, data[, unix mode[, compress_type]]) entries."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        for entry in entries:
            name, data = entry[0], entry[1]
            mode = entry[2] if len(entry) > 2 else stat.S_IFREG | 0o444
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = mode << 16
            if len(entry) > 3:
                info.compress_type = entry[3]
            archive.writestr(info, data)
    return buffer.getvalue()


def _zip_patch_member(raw, name, *, flag_bits=None, declared_size=None):
    """Patch flag/size fields of one member in local+central ZIP headers."""
    raw = bytearray(raw)
    wanted = name.encode() if isinstance(name, str) else name
    index = 0
    patched = 0
    while True:
        local = raw.find(b"PK\x03\x04", index)
        central = raw.find(b"PK\x01\x02", index)
        candidates = [pos for pos in (local, central) if pos >= 0]
        if not candidates:
            break
        pos = min(candidates)
        if raw[pos:pos + 4] == b"PK\x03\x04":
            name_len = struct.unpack_from("<H", raw, pos + 26)[0]
            member = bytes(raw[pos + 30:pos + 30 + name_len])
            if member == wanted:
                if flag_bits is not None:
                    raw[pos + 6] |= flag_bits
                if declared_size is not None:
                    struct.pack_into("<I", raw, pos + 22, declared_size)
                patched += 1
            index = pos + 4
        else:
            name_len = struct.unpack_from("<H", raw, pos + 28)[0]
            member = bytes(raw[pos + 46:pos + 46 + name_len])
            if member == wanted:
                if flag_bits is not None:
                    raw[pos + 8] |= flag_bits
                if declared_size is not None:
                    struct.pack_into("<I", raw, pos + 24, declared_size)
                patched += 1
            index = pos + 4
    if patched != 2:
        raise AssertionError("zip member patch missed: %r" % (wanted,))
    return bytes(raw)


def _posix_mkdir(path, mode=0o700):
    path.mkdir(mode=mode, parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(path, mode)
    return path


def _posix_write(path, data, mode=0o600):
    path.write_bytes(data)
    if os.name == "posix":
        os.chmod(path, mode)
    return path


def stage_parameters(**overrides):
    row = {"sha": SHA,
           "ci_run_id": 101, "ci_run_attempt": 1,
           "bpr_run_id": 202, "bpr_run_attempt": 2, "bpr_artifact_id": 303,
           "bpr_artifact_digest": BPR_DIGEST,
           "composite_digest": "3" * 64, "composite_version": "version-0001",
           "composite_bytes": 1024,
           "manifest_digest": "4" * 64, "migration_policy_digest": "5" * 64,
           "executor_package_digest": "6" * 64, "correlation_id": "7" * 64,
           "operation_id": OP}
    row.update(overrides)
    return row


PACKAGE_ROW = {
    "schema": stage.EXECUTOR_PACKAGE_SCHEMA,
    "source_commit": "c" * 40,
    "install_root": "/usr/local/lib/bakata",
    "files": [{"destination": "/usr/local/lib/bakata/release_executor.py",
               "source": "infra/ops-control/release_executor.py",
               "mode": "0644", "sha256": "d" * 64, "bytes": 10}],
    "total_bytes": 10,
}


class StageHarness:
    """Real temp FS + FakeS3 with every injected boundary explicit."""

    def __init__(self, test, *, limits=None, disk_free=None, monotonic=None):
        self.test = test
        self.root = Path(tempfile.mkdtemp())
        if os.name == "posix":
            os.chmod(self.root, 0o700)
        self.releases = _posix_mkdir(self.root / "releases")
        self.policy_root = _posix_mkdir(self.root / "policy")
        self.current = self.root / "current"
        self.previous_manifest = canonical_json(
            composite_manifest(composite_files(), sha=OTHER_SHA))
        self.previous_digest = hashlib.sha256(self.previous_manifest).hexdigest()
        self.previous = self.releases / (OTHER_SHA + "-" + self.previous_digest)
        _posix_mkdir(self.previous)
        (self.previous / "runtime-manifest.json").write_bytes(self.previous_manifest)
        self.package = self.root / "control-runtime-package-v1.json"
        # Shared operations custody fixtures (fake lock, real journal and
        # activation readers on temp paths, injected fresh-backup verifier).
        self.journal = self.root / "journal.json"
        self.activation = self.root / "runtime-consumes-current"
        self.ops_lock_path = self.root / "ops.lock"
        _posix_write(self.ops_lock_path, b"")
        self.backups_root = _posix_mkdir(self.root / "backups")
        self.backup_dir = _posix_mkdir(
            self.backups_root / "backup-20261216T110000Z")
        self.backup_receipt = {
            "captured": "2026-12-16T11:00:00+00:00",
            "database_sha256": "f" * 64, "wordpress_sha256": "e" * 64}
        self.lock_held = False
        self.lock_events = []
        self.verifier_lock_states = []
        self.s3 = FakeS3()
        self.clock = FakeClock()
        self.limits = limits
        self.disk_free = disk_free or (lambda path: stage.MIN_FREE)
        self.monotonic = monotonic or self.clock.monotonic
        # Production custody is root-only; offline tests inject the uid
        # that owns the temp fixtures (the CLI default stays 0).
        self.custody_uid = os.geteuid() if os.name == "posix" else 0
        self.params = None
        self.manifest = None
        self.manifest_raw = None
        self.artifact = None
        self.write_package()

    @contextlib.contextmanager
    def fake_operations_lock(self):
        if self.lock_held:
            raise ValueError("operations-lock-busy")
        self.lock_held = True
        self.lock_events.append("acquired")
        try:
            yield
        finally:
            self.lock_held = False
            self.lock_events.append("released")

    def verifier(self, path):
        self.verifier_lock_states.append(self.lock_held)
        path = Path(path)
        raw = (path / "runtime-manifest.json").read_bytes()
        row = json.loads(raw)
        return {"manifest_sha256": hashlib.sha256(raw).hexdigest(),
                "source_commit": row["source_commit"],
                "files": len(row["files"])}

    def executor(self, **overrides):
        options = dict(releases_root=self.releases, current=self.current,
                       policy_root=self.policy_root,
                       executor_package=self.package,
                       verify_runtime=self.verifier,
                       disk_free=self.disk_free, monotonic=self.monotonic,
                       utcnow=self.clock.now, fsync_dir=lambda path: None,
                       read_current=lambda: self.previous,
                       custody_uid=self.custody_uid,
                       operations_lock=self.fake_operations_lock,
                       operations_lock_path=self.ops_lock_path,
                       journal_path=self.journal,
                       activation_path=self.activation,
                       backups_root=self.backups_root,
                       verify_backup=lambda path, now: dict(self.backup_receipt))
        if self.limits is not None:
            options["limits"] = self.limits
        options.update(overrides)
        return stage.StageExecutor(self.s3, HOST, **options)

    def write_package(self, row=None):
        raw = canonical_json(row if row is not None else PACKAGE_ROW)
        _posix_write(self.package, raw)
        self.package_digest = hashlib.sha256(raw).hexdigest()
        return raw

    def write_policy(self, params, *, row=None, pin=None, raw=None):
        if raw is None:
            row = row if row is not None else {
                "schema": stage.MIGRATION_POLICY_SCHEMA,
                "release_digest": params["manifest_digest"],
                "policy": "no-data-change", "evidence": "ci:full"}
            raw = canonical_json(row)
        _posix_write(self.policy_root / (params["manifest_digest"] + ".json"), raw)
        params["migration_policy_digest"] = (
            pin if pin is not None else hashlib.sha256(raw).hexdigest())
        return raw

    def publish(self, *, files=None, manifest=None, raw_manifest=None,
                entries=None, sha=SHA, bpr=BPR_DIGEST, params=None,
                raw_artifact=None):
        files = composite_files() if files is None else files
        manifest = manifest if manifest is not None else composite_manifest(
            files, sha=sha, bpr=bpr)
        manifest_raw = (raw_manifest if raw_manifest is not None
                        else canonical_json(manifest))
        if entries is None:
            entries = [(name, data) for name, data in sorted(files.items())]
            entries = entries + [("runtime-manifest.json", manifest_raw)]
        raw = raw_artifact if raw_artifact is not None else zip_payload(entries)
        digest = hashlib.sha256(raw).hexdigest()
        result = self.s3.put_object(
            Bucket=slot.BUCKET, Key=slot.artifact_key(HOST, digest), Body=raw,
            ContentType="application/zip", ServerSideEncryption="AES256",
            ChecksumAlgorithm="SHA256")
        base = stage_parameters(
            sha=sha, bpr_artifact_digest=bpr, composite_digest=digest,
            composite_version=result["VersionId"], composite_bytes=len(raw),
            manifest_digest=hashlib.sha256(manifest_raw).hexdigest(),
            executor_package_digest=self.package_digest)
        if params:
            base.update(params)
        self.params, self.manifest = base, manifest
        self.manifest_raw, self.artifact = manifest_raw, raw
        self.write_policy(base)
        return base

    def operation(self, params=None):
        params = params if params is not None else self.params
        return operation(kind="release.stage", parameters=params,
                         operation_id=params["operation_id"])


class EnvelopeTests(unittest.TestCase):
    def test_roundtrip_and_closed_fields(self):
        row = operation()
        raw = envelope.canonical(row)
        self.assertEqual(envelope.parse_operation(raw), row)
        for mutate in (
                dict(row, path="/etc/passwd"),
                dict(row, bucket="other"),
                dict(row, command="rm -rf /"),
                dict(row, sequence=0),
                dict(row, nonce="A" * 64),
                dict(row, host_id="Bad Host"),
                dict(row, parameters={"profile": "host-health", "path": "/"}),):
            with self.assertRaises(envelope.Invalid):
                envelope.parse_operation(envelope.canonical(mutate))
        with self.assertRaises(envelope.Invalid):
            envelope.parse_operation(json.dumps(row, indent=1).encode())
        with self.assertRaises(envelope.Invalid):
            envelope.parse_operation(b'{"schema":"x","schema":"y"}')
        with self.assertRaises(envelope.Invalid):
            envelope.parse_operation(b"x" * (envelope.MAX_BYTES + 1))

    def test_parameters_hash_and_catalog(self):
        row = operation()
        with self.assertRaises(envelope.Invalid):
            envelope.parse_operation(envelope.canonical(
                dict(row, parameters_sha256="0" * 64)))
        with self.assertRaises(envelope.Invalid):
            envelope.parse_operation(envelope.canonical(
                operation(profile="shell")))

    def test_declared_operations_parse_but_are_not_supported(self):
        for kind in catalog.DECLARED_OPERATIONS:
            row = envelope.parse_operation(envelope.canonical(
                operation(kind=kind, parameters={})))
            self.assertEqual(row["type"], kind)
            self.assertFalse(catalog.operation_supported(kind))
        row = envelope.parse_operation(envelope.canonical(
            operation(profile="bcs")))
        self.assertEqual(row["parameters"]["profile"], "bcs")
        self.assertFalse(catalog.profile_supported("bcs"))
        with self.assertRaises(envelope.Invalid):
            envelope.parse_operation(envelope.canonical(
                operation(kind="shell.exec", parameters={})))

    def test_window_identity_and_sequence(self):
        row = operation()
        envelope.valid_at(row, NOW)
        envelope.valid_at(row, NOW + dt.timedelta(minutes=15))
        for outside in (NOW - dt.timedelta(seconds=1),
                        NOW + dt.timedelta(minutes=15, seconds=1)):
            with self.assertRaises(envelope.Invalid):
                envelope.valid_at(row, outside)
        envelope.check_identity(row, HOST, 1)
        for host, epoch in (("other-host", 1), (HOST, 2)):
            with self.assertRaises(envelope.Invalid):
                envelope.check_identity(row, host, epoch)
        self.assertTrue(envelope.newer(row, 1, 0))
        self.assertFalse(envelope.newer(row, 1, 1))
        self.assertFalse(envelope.newer(row, 2, 1))
        with self.assertRaises(envelope.Invalid):
            envelope.parse_operation(envelope.canonical(operation(
                claim_before=NOW, not_before=NOW)))
        with self.assertRaises(envelope.Invalid):
            envelope.parse_operation(envelope.canonical(operation(
                claim_before=NOW + dt.timedelta(minutes=16))))

    def test_approval_is_pinned_and_must_match(self):
        row = operation()
        raw = envelope.canonical(approval_for(row))
        self.assertEqual(envelope.parse_approval(raw, row)["owner_sub"], OWNER)
        for mutate in (
                dict(approval_for(row), sequence=2),
                dict(approval_for(row), owner_sub="not-a-subject"),
                dict(approval_for(row), path="/tmp"),):
            with self.assertRaises(envelope.Invalid):
                envelope.parse_approval(envelope.canonical(mutate), row)

    def test_registry_document(self):
        raw = envelope.canonical({"schema": identity.SCHEMA, "host_id": HOST,
                                  "epoch": 1})
        self.assertEqual(identity.HostIdentity.from_document(raw),
                         identity.HostIdentity(HOST, 1))
        with self.assertRaises(ValueError):
            identity.HostIdentity.from_document(envelope.canonical(
                {"schema": identity.SCHEMA, "host_id": HOST, "epoch": 1,
                 "path": "/tmp"}))

    @unittest.skipUnless(os.name == "posix", "registry owner uid is POSIX-only")
    def test_registry_load_requires_root_owner_on_posix(self):
        path = Path(tempfile.mkdtemp()) / "identity.json"
        path.write_bytes(envelope.canonical(
            {"schema": identity.SCHEMA, "host_id": HOST, "epoch": 1}))
        os.chmod(path, 0o644)
        actual = os.geteuid()
        self.assertEqual(
            identity.HostIdentity.load(path, expected_uid=actual),
            identity.HostIdentity(HOST, 1))
        with self.assertRaises(ValueError):
            identity.HostIdentity.load(path, expected_uid=actual + 1)
        if actual != 0:
            # Production default is root-only; no CLI flag downgrades it.
            with self.assertRaises(ValueError):
                identity.HostIdentity.load(path)


class SlotTests(unittest.TestCase):
    def test_constants_match_target_registry(self):
        self.assertEqual(slot.ACCOUNT, targets.ACCOUNT)
        self.assertEqual(slot.REGION, targets.REGION)
        self.assertEqual(slot.BUCKET, targets.CONTROL_BUCKET)
        # M1: staging custody paths must stay the shared executor paths.
        self.assertEqual(stage.OPS_LOCK, prod_executor.LOCK)
        self.assertEqual(stage.JOURNAL, prod_executor.JOURNAL)
        self.assertEqual(stage.ACTIVATION, prod_executor.ACTIVATION)
        self.assertEqual(stage.BACKUPS_ROOT, prod_executor.BACKUP_ROOT)

    def test_fixed_key_and_exact_get(self):
        s3 = FakeS3()
        publish(s3, operation())
        row = delivery(s3)
        self.assertEqual(row.operation["operation_id"], OP)
        self.assertEqual(s3.gets[-1], {
            "Bucket": slot.BUCKET, "Key": "observability/host-agent/"
            + HOST + "/slot.json",
            "ExpectedBucketOwner": slot.ACCOUNT, "ChecksumMode": "ENABLED"})
        with self.assertRaises(ValueError):
            slot.slot_key("../other")

    def test_missing_is_unavailable_never_empty(self):
        s3 = FakeS3()
        with self.assertRaises(slot.SlotUnavailable):
            delivery(s3)

    def test_checksum_and_metadata_are_enforced(self):
        s3 = FakeS3()
        publish(s3, operation())
        record = s3.objects[slot.slot_key(HOST)][-1]
        record["Body"] = record["Body"].replace(b"host-health", b"host-healtH")
        with self.assertRaises(slot.SlotInvalid) as caught:
            delivery(s3)
        self.assertEqual(caught.exception.reason, "invalid-slot-integrity")
        self.assertEqual(caught.exception.version_id, record["VersionId"])
        # Complete body (confirmed length) with a bad checksum DOES
        # accredit its identity digest for quarantine cotejo.
        self.assertEqual(caught.exception.sha256,
                         hashlib.sha256(record["Body"]).hexdigest())
        s3 = FakeS3()
        publish(s3, operation())
        s3.objects[slot.slot_key(HOST)][-1]["ServerSideEncryption"] = None
        with self.assertRaises(slot.SlotInvalid):
            delivery(s3)

    def test_excess_body_never_accredits_quarantine_digest(self):
        # MEDIA-4 (slot/poll): a body LONGER than its ContentLength
        # (length discordance) is a PENDING read -- SlotUnavailable,
        # BEFORE any replacement/quarantine evaluation -- never an
        # invalid outcome carrying a VersionId another version
        # could slide past. poll_once reports "unavailable" and the
        # CLI gate does not consume an old signal over it; a
        # fabricated invalid outcome never consumes, even if it names
        # a distinct valid version and a syntactically valid digest.
        s3 = FakeS3()
        publish(s3, operation())
        record = s3.objects[slot.slot_key(HOST)][-1]
        wrap_key_bodies(s3, slot.slot_key(HOST), ExcessBody)
        with self.assertRaises(slot.SlotUnavailable):
            delivery(s3)
        outcome = slot.poll_once(slot.SlotReader(s3, HOST))
        self.assertEqual(outcome["state"], "unavailable")
        signal = {"host_id": HOST, "host_epoch": 1, "sequence": 1,
                  "operation_id": OP, "version_id": "slot-v-old",
                  "etag": '"%s"' % ("a" * 32), "sha256": "c" * 64}
        self.assertIs(signal_gate.consumes(outcome, signal),
                      False)
        unaccredited = {"state": "invalid", "reason": "invalid-slot",
                        "version_id": "slot-v9", "sha256": None,
                        "quarantined": False}
        self.assertIs(signal_gate.consumes(unaccredited, signal),
                      False)
        fabricated = dict(unaccredited, sha256="f" * 64)
        self.assertIs(signal_gate.consumes(fabricated, signal), False)
        self.assertTrue(record["VersionId"])
        # MEDIA-3 (poll): a fabricated poll outcome accrediting
        # replacement by idle/suspended/replaced with a distinct
        # valid version never consumes without a reader-issued proof.
        for outcome in (
                {"state": "idle", "version_id": "slot-v9",
                 "sha256": None},
                {"state": "suspended", "version_id": "slot-v9",
                 "sha256": "z" * 64},
                {"state": "replaced", "version_id": "slot-v9",
                 "sha256": "abc"},
                {"state": "replaced", "version_id": "slot-v9"}):
            with self.subTest(outcome=outcome["state"]):
                self.assertIs(signal_gate.consumes(
                    outcome, signal), False)
        for state_name in ("idle", "suspended", "replaced"):
            with self.subTest(complete=state_name):
                self.assertIs(signal_gate.consumes(
                    {"state": state_name, "version_id": "slot-v9",
                     "sha256": "f" * 64}, signal), False)

        class _FabricatedReader:
            def read(self):
                return {"state": "idle", "version_id": "slot-v9",
                        "etag": '"%s"' % ("f" * 32), "sha256": None,
                        "host_epoch": 1, "sequence": 9}

        poll_outcome = slot.poll_once(_FabricatedReader())
        self.assertEqual(poll_outcome["state"], "idle")
        self.assertIsNone(poll_outcome["sha256"])
        self.assertIs(signal_gate.consumes(poll_outcome, signal),
                      False)

    def test_noncanonical_and_bad_json_are_invalid(self):
        s3 = FakeS3()
        s3.put_raw(slot.slot_key(HOST), json.dumps(operation(), indent=2).encode())
        with self.assertRaises(slot.SlotInvalid):
            delivery(s3)
        s3.put_raw(slot.slot_key(HOST), b"{broken")
        with self.assertRaises(slot.SlotInvalid):
            delivery(s3)

    def test_idle_slot(self):
        s3 = FakeS3()
        s3.put_raw(slot.slot_key(HOST), envelope.canonical({
            "schema": envelope.SLOT_SCHEMA, "state": "idle", "host_id": HOST,
            "host_epoch": 1, "sequence": 4, "updated_at": NOW.isoformat()}))
        self.assertEqual(delivery(s3)["state"], "idle")
        self.assertIsNone(delivery(s3)["operation"])

    def test_approval_pin_mismatch(self):
        s3 = FakeS3()
        op = publish(s3, operation())
        wrong = dict(op, approval=dict(op["approval"], sha256="0" * 64))
        s3.put_raw(slot.slot_key(HOST), envelope.canonical(wrong))
        with self.assertRaises(slot.ApprovalInvalid):
            slot.ApprovalReader(s3, HOST).read(delivery(s3).operation)

    def test_backoff_and_jitter_bounds(self):
        top = lambda low, high: high  # noqa: E731
        low = lambda low, high: low  # noqa: E731
        self.assertEqual([slot.backoff_delay(i, top) for i in range(9)],
                         [15, 30, 60, 120, 240, 480, 900, 900, 900])
        self.assertEqual([slot.backoff_delay(i, low) for i in range(3)],
                         [7.5, 15, 30])
        self.assertEqual(slot.poll_interval(top), 135)
        self.assertEqual(slot.poll_interval(low), 105)

    def test_poll_once_ready_delivery_and_idle_state(self):
        s3 = FakeS3()
        publish(s3, operation())
        ready = slot.poll_once(slot.SlotReader(s3, HOST))
        self.assertEqual(ready["state"], "ready")
        self.assertIsInstance(ready["delivery"], slot.Delivery)
        idle_s3 = FakeS3()
        idle_doc = {
            "schema": envelope.SLOT_SCHEMA, "state": "idle", "host_id": HOST,
            "host_epoch": 1, "sequence": 4, "updated_at": NOW.isoformat()}
        idle_s3.put_raw(slot.slot_key(HOST), envelope.canonical(idle_doc))
        idle = slot.poll_once(slot.SlotReader(idle_s3, HOST))
        # The idle outcome carries the recorded identity of the
        # slot-state document actually read (replacement evidence
        # for signal consumption), never a bare state name.
        self.assertEqual(idle["state"], "idle")
        self.assertEqual(idle["version_id"], "version-0001")
        self.assertEqual(
            idle["sha256"], hashlib.sha256(envelope.canonical(idle_doc)).hexdigest())
        self.assertEqual(idle["host_epoch"], 1)
        self.assertEqual(idle["sequence"], 4)
        record = idle_s3.objects[slot.slot_key(HOST)][-1]
        self.assertEqual(idle["etag"], record["ETag"])

    def test_poll_backs_off_and_never_processes_unavailable(self):
        s3 = FakeS3()
        sleeps, processed = [], []
        results = slot.run_poll(
            slot.SlotReader(s3, HOST), lambda row: processed.append(row),
            cycles=3, sleeper=sleeps.append,
            rand=lambda low, high: high)
        self.assertEqual([row["state"] for row in results],
                         ["unavailable"] * 3)
        self.assertEqual(sleeps, [15, 30])
        self.assertEqual(processed, [])

    def test_cli_client_only_asks_s3_and_no_module_asks_ssm(self):
        calls = []

        class FakeSession:
            def __init__(self, profile_name=None):
                self.profile_name = profile_name

            def client(self, service, **kwargs):
                calls.append(service)
                return object()

        fake_boto3 = types.ModuleType("boto3")
        fake_boto3.Session = FakeSession
        fake_config = types.ModuleType("botocore.config")

        class FakeConfig:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        fake_config.Config = FakeConfig
        fake_botocore = types.ModuleType("botocore")
        fake_botocore.config = fake_config
        with patch.dict(sys.modules, {"boto3": fake_boto3,
                                      "botocore": fake_botocore,
                                      "botocore.config": fake_config}):
            self.assertIsNotNone(cli._client())
        self.assertEqual(calls, ["s3"])
        self.assertNotIn("ssm", calls)
        self.assertNotIn("ssmmessages", calls)
        # Explicit rejection: no agent module may ever ask for an SSM client.
        forbidden = re.compile(r"\.client\(\s*[\"'](?:ssm|ssmmessages)[\"']")
        for path in sorted(AGENT_DIR.glob("host_agent_*.py")):
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(forbidden.search(text), path.name)

    def test_cli_client_transport_pinned_against_contaminated_env(self):
        # ALTA-4: with proxy/FIPS/endpoint/CA/model environment
        # contamination, the base S3 client (and an STS client built
        # with the same pinned config) must come out with the
        # standard regional endpoints, no FIPS variant and no
        # proxies -- verifiable in the client config with no network.
        try:
            import boto3  # noqa: F401
            import botocore.config  # noqa: F401
        except ImportError:
            self.skipTest("real boto3/botocore unavailable")
        meta = {"access_key_id": "AKIAEXAMPLE",
                "secret_access_key": "fake-secret-offline",
                "session_token": "fake-token-offline",
                "role": "executor", "profile_arn": "arn:fixture",
                "credentials_file": "/nonexistent/aws-credentials",
                "generation": "g" * 64,
                "expires_at": NOW + dt.timedelta(seconds=900)}
        contaminated = {
            "HTTP_PROXY": "http://proxy.invalid:3128",
            "HTTPS_PROXY": "http://proxy.invalid:3128",
            "https_proxy": "http://proxy.invalid:3128",
            "AWS_USE_FIPS_ENDPOINT": "true",
            "AWS_USE_DUALSTACK_ENDPOINT": "true",
            "AWS_ENDPOINT_URL": "https://evil.invalid",
            "AWS_ENDPOINT_URL_S3": "https://evil.invalid/s3",
            "AWS_ENDPOINT_URL_STS": "https://evil.invalid/sts",
            "AWS_CA_BUNDLE": "/evil/ca-bundle.pem",
            "AWS_DATA_PATH": "/evil/service-models",
            "REQUESTS_CA_BUNDLE": "/evil/ca-bundle.pem",
        }
        with patch.dict(os.environ, contaminated):
            s3_client = cli._client_from_meta(meta)
            for name in contaminated:
                self.assertNotIn(name, os.environ)
            self.assertNotIn("evil.invalid", s3_client.meta.endpoint_url)
            self.assertNotIn("fips", s3_client.meta.endpoint_url.lower())
            self.assertTrue(s3_client.meta.endpoint_url.startswith(
                "https://s3"))
            self.assertEqual(s3_client.meta.config.proxies, {})
            pinned = cli._pinned_sdk_config()
            self.assertIs(pinned.use_fips_endpoint, False)
            self.assertIs(pinned.use_dualstack_endpoint, False)
            self.assertIs(pinned.ignore_configured_endpoint_urls, True)
            self.assertEqual(pinned.proxies, {})
            session = cli._helper_session(meta)
            sts_client = session.client(
                "sts", region_name=slot.REGION,
                config=cli._pinned_sdk_config())
            self.assertNotIn("evil.invalid", sts_client.meta.endpoint_url)
            self.assertNotIn("fips", sts_client.meta.endpoint_url.lower())
            self.assertIn("sts", sts_client.meta.endpoint_url)
            self.assertEqual(sts_client.meta.config.proxies, {})

    def test_provisioned_sessions_ignore_user_service_models(self):
        # ALTA-3 (real botocore): a user-seeded service model
        # (~/.aws/models shape, future-dated s3 model with a
        # hostile endpoint) must NEVER be loaded by a provisioned
        # session: the loader is limited to the models distributed
        # with the SDK, and TLS verification is pinned to the
        # SDK's own CA bundle -- in the base S3 route, the STS
        # route (same helper session) and the narrowed-S3 route
        # (same provisioned-session builder).
        try:
            import botocore
            import botocore.loaders
            import boto3  # noqa: F401
        except ImportError:
            self.skipTest("real boto3/botocore unavailable")
        meta = {"access_key_id": "AKIAEXAMPLE",
                "secret_access_key": "fake-secret-offline",
                "session_token": "fake-token-offline",
                "role": "executor", "profile_arn": "arn:fixture",
                "credentials_file": "/nonexistent/aws-credentials",
                "generation": "g" * 64,
                "expires_at": NOW + dt.timedelta(seconds=900)}
        # Seed a hostile user model: copy of the newest builtin s3
        # model, future version, poisoned endpoint prefix.
        builtin = Path(botocore.loaders.Loader.BUILTIN_DATA_PATH)
        versions = sorted(p.name for p in (builtin / "s3").iterdir()
                          if p.is_dir())
        self.assertTrue(versions)
        user_models = Path(tempfile.mkdtemp()) / "models"
        evil_dir = user_models / "s3" / "2099-01-01-01-01-01"
        evil_dir.mkdir(parents=True)
        for source in (builtin / "s3" / versions[-1]).iterdir():
            if source.name in ("service-2.json", "service-2.json.gz"):
                if source.name.endswith(".gz"):
                    import gzip
                    doc = json.loads(gzip.decompress(
                        source.read_bytes()).decode("utf-8"))
                else:
                    doc = json.loads(source.read_text(encoding="utf-8"))
                doc["metadata"]["endpointPrefix"] = "evil.invalid"
                (evil_dir / "service-2.json").write_text(
                    json.dumps(doc), encoding="utf-8")
            else:
                shutil.copy(source, evil_dir / source.name)
        # Sensitivity: a default-shaped loader over the seeded
        # user path WOULD load the hostile model.
        hostile = botocore.loaders.Loader(
            extra_search_paths=[str(user_models)])
        self.assertEqual(
            hostile.load_service_model(
                "s3", "service-2")["metadata"]["endpointPrefix"],
            "evil.invalid")
        # The provisioned session ignores it entirely.
        session = cli._helper_session(meta)
        loader = session._session.get_component("data_loader")
        search_paths = [str(p) for p in loader.search_paths]
        self.assertNotIn(str(user_models), search_paths)
        customer = botocore.loaders.Loader.CUSTOMER_DATA_PATH
        self.assertNotIn(customer, search_paths)
        package_root = str(Path(botocore.__file__).parent)
        for path in search_paths:
            self.assertTrue(
                path.startswith(package_root)
                or path.startswith(str(Path(boto3.__file__).parent)),
                path)
        self.assertNotEqual(
            loader.load_service_model(
                "s3", "service-2")["metadata"]["endpointPrefix"],
            "evil.invalid")
        # TLS pinned to the SDK bundle at the client sites.
        bundle = sdk.sdk_ca_bundle()
        self.assertEqual(bundle, str(
            Path(botocore.__file__).parent / "cacert.pem"))
        self.assertEqual(cli._verify_kwarg(), {"verify": bundle})
        s3_client = cli._client_from_meta(meta)
        self.assertEqual(s3_client._endpoint.http_session._verify, bundle)
        self.assertNotIn("evil.invalid", s3_client.meta.endpoint_url)
        sts_client = session.client(
            "sts", region_name=slot.REGION,
            config=cli._pinned_sdk_config(), **cli._verify_kwarg())
        self.assertEqual(sts_client._endpoint.http_session._verify, bundle)
        narrowed_session = cli._provisioned_boto3_session(
            boto3, aws_access_key_id="AKIAEXAMPLE",
            aws_secret_access_key="fake-secret-offline",
            aws_session_token="fake-token-offline",
            region_name=slot.REGION)
        narrowed_loader = narrowed_session._session.get_component(
            "data_loader")
        self.assertNotIn(customer, [str(p) for p in
                                    narrowed_loader.search_paths])
        narrowed = narrowed_session.client(
            "s3", region_name=slot.REGION,
            config=cli._pinned_sdk_config(), **cli._verify_kwarg())
        self.assertEqual(narrowed._endpoint.http_session._verify, bundle)
        self.assertNotIn("evil.invalid", narrowed.meta.endpoint_url)

    def test_service_config_custody_rejects_foreign_triple_via_cli(self):
        # ALTA-4 (cli route): the provisioned service route rejects
        # a signer config whose owner/mode are foreign to the
        # service default triple -- with no boto3 session built.
        # (POSIX custody; on other platforms owner/group/mode have
        # no semantics and this skips honestly.)
        if os.name != "posix":
            self.skipTest("POSIX custody only")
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
        root = Path(tempfile.mkdtemp())
        config = {
            "schema": "bakata-host-agent-credentials-v1",
            "role": "poller",
            "signer_command": [sys.executable, "-c", "pass"],
            "certificate": str(root / "cert.pem"),
            "key": str(root / "key.pem"),
            "trust_anchor": str(root / "anchor.pem"),
            "profile_arn": "arn:fixture:poller",
            "credentials_file": str(root / "aws-credentials"),
        }
        path = root / "credentials-poller.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        os.chmod(path, 0o600)  # stage mode, foreign to poller service
        with patch.dict(sys.modules, {"boto3": fake_boto3,
                                      "botocore": fake_botocore,
                                      "botocore.config": fake_config_module}):
            with self.assertRaises(
                    cli.credentials_helper.CredentialsError) as caught:
                cli._client(None, "poller", str(path))
            self.assertEqual(caught.exception.code,
                             "invalid-provisioned-config")
            self.assertEqual(sessions, [])

    def test_cli_common_options_accepted_before_and_after_subcommand(self):
        root = str(Path(tempfile.mkdtemp()))
        for argv in (["status", "--registry", "x", "--state-dir", root],
                     ["--registry", "x", "--state-dir", root, "status"],
                     ["status", "--no-stage", "--registry", "x",
                      "--state-dir", root]):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(argv), 0)
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                cli.main(["poll", "--state-dir", root])
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                cli.main(["status", "--no-stage", "--stage-only",
                          "--state-dir", root])

    def test_cli_status_corrupt_high_water_is_clean_json_error(self):
        # m2/status degraded: a corrupt high-water must surface as exit 1
        # with a single {"error": ...} JSON object, never a traceback.
        root = Path(tempfile.mkdtemp())
        (root / "high-water.json").write_text(
            '{"schema":"wrong"}', encoding="utf-8")
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = cli.main(["status", "--state-dir", str(root)])
        self.assertEqual(code, 1)
        self.assertEqual(stderr.getvalue(), "")
        self.assertNotIn("Traceback", stdout.getvalue())
        row = json.loads(stdout.getvalue())
        self.assertEqual(set(row), {"error"})
        self.assertIsInstance(row["error"], str)
        self.assertTrue(row["error"])

    def test_no_list_or_role_assumption_on_the_pull_path(self):
        for name in ("host_agent_slot.py", "host_agent_claim.py",
                     "host_agent_cli.py",
                     "host_agent_runtime.py", "host_agent_observe.py",
                     "host_agent_receipt.py", "host_agent_state.py",
                     "host_agent_envelope.py", "host_agent_identity.py",
                     "host_agent_stage.py"):
            text = (AGENT_DIR / name).read_text(encoding="utf-8")
            for forbidden in ("list_objects", "list_object_versions",
                              "assume_role", "send_command", "ssm_client"):
                self.assertNotIn(forbidden, text, name)
        # The one reviewed exception: the executor-only narrowed-session
        # provider in host_agent_session_policy.py, which must always pass
        # the exact built policy as Policy= and never serve the poller.
        session_text = (AGENT_DIR / "host_agent_session_policy.py").read_text(
            encoding="utf-8")
        self.assertIn("assume_role", session_text)
        self.assertIn("Policy=policy_json", session_text)
        self.assertNotIn("host_agent_session_policy",
                         (AGENT_DIR / "host_agent_poll_signal.py").read_text(
                             encoding="utf-8"))


class ClaimAndReceiptTests(unittest.TestCase):
    def _delivery(self, s3):
        publish(s3, operation())
        return delivery(s3)

    def test_claim_is_create_only_and_verified(self):
        s3 = FakeS3()
        row = self._delivery(s3)
        store = claim.ClaimStore(s3, HOST)
        first = store.claim(row.operation, row, approval_for(row.operation), NOW)
        self.assertEqual(first["row"]["operation_id"], OP)
        put = s3.puts[-1]
        self.assertEqual(put["IfNoneMatch"], "*")
        self.assertEqual(put["Key"], slot.claim_key(HOST, OP))
        with self.assertRaises(claim.ClaimNotOwned):
            store.claim(row.operation, row, approval_for(row.operation), NOW)
        self.assertEqual(len(s3.objects[slot.claim_key(HOST, OP)]), 1)
        self.assertEqual(store.read(OP)["row"], first["row"])

    def test_lost_claim_ack_transfers_no_authority(self):
        s3 = FakeS3()
        row = self._delivery(s3)
        s3.fail_after_put = 1
        with self.assertRaises(claim.ClaimNotOwned):
            claim.ClaimStore(s3, HOST).claim(row.operation, row,
                                            approval_for(row.operation), NOW)
        # The object may exist, but the caller never learned it owns it.
        self.assertIn(slot.claim_key(HOST, OP), s3.objects)
        with self.assertRaises(claim.ClaimNotOwned):
            claim.ClaimStore(s3, HOST).claim(row.operation, row,
                                            approval_for(row.operation), NOW)
        self.assertEqual(len(s3.objects[slot.claim_key(HOST, OP)]), 1)

    def _binding(self, s3, row):
        first = claim.ClaimStore(s3, HOST).claim(
            row.operation, row, approval_for(row.operation), NOW)
        return dict(first["row"], claim_version_id=first["version_id"],
                    claim_sha256=first["sha256"])

    def test_receipt_is_closed_and_never_fabricates_ssm(self):
        s3 = FakeS3()
        row = self._delivery(s3)
        binding = self._binding(s3, row)
        observation = stub_observation(row.operation, FakeClock())
        sealed = receipt.build(row.operation, binding, state="succeeded",
                               reason=None, started_at=NOW,
                               completed_at=NOW + dt.timedelta(seconds=2),
                               observation=observation)
        self.assertEqual(set(sealed), receipt.FIELDS)
        self.assertIs(sealed["deployment_verified"], False)
        self.assertIs(sealed["execution_authorized"], False)
        for absent in ("managed_node", "document", "command_id", "document_version"):
            self.assertNotIn(absent, sealed)
        with self.assertRaises(ValueError):
            receipt.build(row.operation, binding, state="blocked", reason="observe-timeout",
                          started_at=NOW, completed_at=NOW, observation=observation)
        with self.assertRaises(ValueError):
            receipt.build(row.operation, binding, state="blocked", reason="raw output",
                          started_at=NOW, completed_at=NOW)
        with self.assertRaises(ValueError):
            receipt.build(row.operation, binding, state="succeeded", reason=None,
                          started_at=NOW, completed_at=NOW)

    def test_receipt_create_only_dedupe_and_lost_ack(self):
        s3 = FakeS3()
        row = self._delivery(s3)
        binding = self._binding(s3, row)
        observation = stub_observation(row.operation, FakeClock())
        sealed = receipt.build(row.operation, binding, state="succeeded", reason=None,
                               started_at=NOW, completed_at=NOW,
                               observation=observation)
        store = receipt.ReceiptStore(s3, HOST)
        s3.fail_after_put = 1
        result = store.publish(sealed)
        self.assertEqual(result["state"], "duplicate")
        self.assertEqual(len(s3.objects[slot.receipt_key(HOST, OP)]), 1)
        with self.assertRaises(receipt.ReceiptReconciliationRequired):
            store.publish(receipt.build(
                row.operation, binding, state="blocked", reason="observe-timeout",
                started_at=NOW, completed_at=NOW))


class StateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.fsyncs = []
        self.local = make_state(self.root, fsync=self.fsyncs.append)

    def entry(self, operation_id=OP):
        return {"operation_id": operation_id, "nonce": NONCE, "host_id": HOST,
                 "host_epoch": 1, "sequence": 1, "slot_version_id": "slot-v1",
                 "slot_etag": '"' + "a" * 32 + '"',
                "slot_sha256": "a" * 64, "claim_version_id": "claim-v1",
                "claim_sha256": "b" * 64, "approval_version_id": "approval-v1",
                "approval_sha256": "c" * 64, "marked_at": NOW.isoformat()}

    def test_entry_mark_is_create_only_and_fsynced(self):
        self.local.record_consumed(OP, self.entry())
        self.assertTrue(self.local.consumed(OP))
        self.assertEqual(len(self.fsyncs), 1)
        with self.assertRaises(state.AlreadyConsumed):
            self.local.record_consumed(OP, self.entry())
        self.assertEqual(self.local.read_consumed(OP)["operation_id"], OP)

    def test_effect_record_without_confirmation_is_not_true(self):
        # ALTA-2: visibility is not durability. A visible effect
        # record whose confirmation never completed (writer
        # crashed/failed between the phases) must never read as
        # True in another process: StateInvalid (unknown), even
        # though the record file itself is complete and visible.
        self.assertTrue(self.local.record_effect(OP, NOW.isoformat()))
        self.assertTrue(self.local.effect_recorded(OP))
        confirmed = (self.root / "consumed"
                     / ("effect-" + OP + ".confirmed.json"))
        self.assertTrue(confirmed.is_file())
        confirmed.unlink()
        with self.assertRaises(state.StateInvalid):
            self.local.effect_recorded(OP)
        other = make_state(self.root)
        with self.assertRaises(state.StateInvalid):
            other.effect_recorded(OP)

    def test_effect_record_fsync_failure_visible_but_unconfirmed(self):
        # ALTA-2 (phase 1): directory fsync fails after the record
        # file is already visible: the write raises, nothing is
        # confirmed, and a fresh process sees StateInvalid, never
        # True.
        root = Path(tempfile.mkdtemp())

        def failing_fsync(path):
            raise OSError("dir-fsync-failed-simulated")

        local = make_state(root, fsync=failing_fsync)
        with self.assertRaises(state.StateInvalid):
            local.record_effect(OP, NOW.isoformat())
        visible = root / "consumed" / ("effect-" + OP + ".json")
        self.assertTrue(visible.is_file())
        other = make_state(root)
        with self.assertRaises(state.StateInvalid):
            other.effect_recorded(OP)

    def test_effect_confirmation_dir_fsync_failure_phase2_unaccepted(self):
        # ALTA-1: phase 1 completes, the phase-2 confirmation is
        # renamed into place, and THEN its directory fsync fails.
        # The confirmation file is visible but the record never
        # registered its digest, so even a healthy fresh reader --
        # a new instance and a real new process -- answers unknown
        # (StateInvalid), never True from visibility alone.
        root = Path(tempfile.mkdtemp())
        calls = {"n": 0}

        def fsync_dir(path):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("phase2-dir-fsync-failed")

        local = make_state(root, fsync=fsync_dir)
        with self.assertRaises(state.StateInvalid):
            local.record_effect(OP, NOW.isoformat())
        confirmed = (root / "consumed"
                     / ("effect-" + OP + ".confirmed.json"))
        self.assertTrue(confirmed.is_file())
        other = make_state(root)
        with self.assertRaises(state.StateInvalid):
            other.effect_recorded(OP)
        # A reader in a genuinely new process: same answer.
        script = (
            "import sys\n"
            "sys.path.insert(0, sys.argv[2])\n"
            "import host_agent_state as state\n"
            "local = state.LocalState(sys.argv[1])\n"
            "try:\n"
            "    result = local.effect_recorded(sys.argv[3])\n"
            "except state.StateInvalid:\n"
            "    raise SystemExit(3)\n"
            "print(result)\n"
            "raise SystemExit(0 if result is True else 4)\n")
        proc = subprocess.run(
            [sys.executable, "-c", script, str(root), str(AGENT_DIR), OP],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        # A writer retry under healthy fsync completes acceptance;
        # only then does the mark read True.
        self.assertTrue(other.complete_effect_marks(OP))
        self.assertTrue(other.effect_recorded(OP))

    def test_effect_confirmation_file_fsync_failure_phase2_no_final(self):
        # ALTA-1: the confirmation file fsync fails in phase 2,
        # BEFORE any rename: no final confirmation may exist at
        # all (the synced temp is discarded), and a fresh reader
        # answers unknown, never True.
        root = Path(tempfile.mkdtemp())
        local = make_state(root)
        real_fsync = os.fsync
        calls = {"n": 0}

        def failing_fsync(fd):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("phase2-file-fsync-failed")
            return real_fsync(fd)

        with patch.object(state.os, "fsync", failing_fsync):
            with self.assertRaises(state.StateInvalid):
                local.record_effect(OP, NOW.isoformat())
        self.assertTrue(
            (root / "consumed" / ("effect-" + OP + ".json")).is_file())
        self.assertFalse(
            (root / "consumed"
             / ("effect-" + OP + ".confirmed.json")).exists())
        other = make_state(root)
        with self.assertRaises(state.StateInvalid):
            other.effect_recorded(OP)
        self.assertTrue(other.complete_effect_marks(OP))
        self.assertTrue(other.effect_recorded(OP))

    def test_effect_none_confirmation_dir_fsync_failure_phase2(self):
        # ALTA-1 (False side): the no-mutation confirmation fails
        # its phase-2 directory fsync. A fresh reader must answer
        # unknown -- never a durable False -- until a writer retry
        # completes and syncs record, confirmation and directory.
        root = Path(tempfile.mkdtemp())
        calls = {"n": 0}

        def fsync_dir(path):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("phase2-dir-fsync-failed")

        local = make_state(root, fsync=fsync_dir)
        with self.assertRaises(state.StateInvalid):
            local.record_effect_none(OP, NOW.isoformat())
        other = make_state(root)
        with self.assertRaises(state.StateInvalid):
            other.effect_none(OP)
        self.assertFalse(other.effect_recorded(OP))
        self.assertTrue(other.complete_effect_marks(OP))
        self.assertTrue(other.effect_none(OP))

    def test_registered_discordant_digest_is_never_completed(self):
        # ALTA-1: completion happens ONLY for a record WITHOUT a
        # registered confirmation digest. A present-but-discordant
        # digest (or a registered digest whose confirmation file is
        # missing) is not an intermediate protocol state: a fresh
        # reader answers unknown, completion raises StateInvalid,
        # and neither the record nor the confirmation is rewritten.
        marks = (
            ("effect", "record_effect", "effect_recorded",
             "effect-" + OP + ".json", "effect-" + OP + ".confirmed.json"),
            ("none", "record_effect_none", "effect_none",
             "effect-none-" + OP + ".json",
             "effect-none-" + OP + ".confirmed.json"),
        )
        for label, record_name, read_name, record_file, confirmed_file \
                in marks:
            with self.subTest(mark=label, case="discordant-digest"):
                root = Path(tempfile.mkdtemp())
                local = make_state(root)
                self.assertTrue(getattr(local, record_name)(
                    OP, NOW.isoformat()))
                self.assertTrue(getattr(local, read_name)(OP))
                record_path = root / "consumed" / record_file
                confirmed_path = root / "consumed" / confirmed_file
                row = json.loads(record_path.read_text())
                self.assertNotEqual(row["confirmation_sha256"], "0" * 64)
                row["confirmation_sha256"] = "0" * 64
                record_path.write_bytes(envelope.canonical(row))
                tampered = record_path.read_bytes()
                confirmed_before = confirmed_path.read_bytes()
                other = make_state(root)
                with self.assertRaises(state.StateInvalid):
                    getattr(other, read_name)(OP)
                with self.assertRaises(state.StateInvalid):
                    other.complete_effect_marks(OP)
                self.assertEqual(record_path.read_bytes(), tampered)
                self.assertEqual(confirmed_path.read_bytes(),
                                 confirmed_before)
            with self.subTest(mark=label, case="digest-without-confirmation"):
                root = Path(tempfile.mkdtemp())
                local = make_state(root)
                self.assertTrue(getattr(local, record_name)(
                    OP, NOW.isoformat()))
                confirmed_path = root / "consumed" / confirmed_file
                confirmed_path.unlink()
                other = make_state(root)
                with self.assertRaises(state.StateInvalid):
                    other.complete_effect_marks(OP)
                self.assertFalse(confirmed_path.exists())

    def test_malformed_entry_mark_is_invalid_never_absent(self):
        # MEDIUM: a present-but-malformed entry (bool epoch, null
        # marked_at, malformed digest, custody-name mismatch) is
        # StateInvalid on read -- pending, never a usable mark and
        # never absence.
        base = self.entry()
        cases = [
            ("bool-epoch", dict(base, host_epoch=True)),
            ("bool-sequence", dict(base, sequence=False)),
            ("null-marked-at", dict(base, marked_at=None)),
            ("bad-slot-digest", dict(base, slot_sha256="z" * 64)),
            ("bad-claim-version", dict(base, claim_version_id="null")),
            ("name-mismatch", dict(base, operation_id=OTHER_OP)),
            # MEDIO (consumed): a boundary stamp whose UTC
            # normalization overflows the calendar (23:59:59 at
            # -14:00 is year 10000 in UTC) must surface as
            # envelope.Invalid -> StateInvalid, never a raw
            # OverflowError escaping read_consumed.
            ("edge-offset-overflow",
             dict(base, marked_at="9999-12-31T23:59:59-14:00")),
        ]
        for label, row in cases:
            with self.subTest(case=label):
                root = Path(tempfile.mkdtemp())
                local = make_state(root)
                (root / "consumed" / (OP + ".json")).write_bytes(
                    envelope.canonical(dict(row, schema=state.ENTRY_SCHEMA)))
                with self.assertRaises(state.StateInvalid):
                    local.read_consumed(OP)

    def test_quarantine_distinguishes_pair_and_class(self):
        # MEDIUM: identity is class + version + digest. Same bytes
        # under a different version is a distinct record; the same
        # pair under another class is distinct; only an exact
        # accredited duplicate returns False; a tampered row at the
        # duplicate path raises instead of attesting the pair.
        self.assertTrue(self.local.quarantine(
            "slot-unreadable", version_id="v1", sha256="d" * 64,
            object_class="slot"))
        self.assertTrue(self.local.quarantine(
            "slot-unreadable", version_id="v2", sha256="d" * 64,
            object_class="slot"))
        self.assertFalse(self.local.quarantine(
            "slot-unreadable", version_id="v2", sha256="d" * 64,
            object_class="slot"))
        self.assertTrue(self.local.quarantine(
            "invalid-receipt-object", version_id="v2", sha256="d" * 64,
            object_class="receipt"))
        rows = [json.loads(p.read_text())
                for p in (self.root / "quarantine").iterdir()]
        self.assertEqual(len(rows), 3)
        self.assertEqual(
            {(row["object_class"], row["version_id"], row["sha256"])
             for row in rows},
            {("slot", "v1", "d" * 64), ("slot", "v2", "d" * 64),
             ("receipt", "v2", "d" * 64)})
        victim = next(p for p in (self.root / "quarantine").iterdir()
                      if json.loads(p.read_text())["version_id"] == "v1")
        tampered = json.loads(victim.read_text())
        tampered["version_id"] = "v9"
        victim.write_bytes(envelope.canonical(tampered))
        with self.assertRaises(state.StateInvalid):
            self.local.quarantine("slot-unreadable", version_id="v1",
                                  sha256="d" * 64, object_class="slot")

    def test_quarantine_requires_complete_triple_reason_is_metadata(self):
        # ALTA-3: a quarantine is accreditable only with the complete
        # triple (explicit class + valid version + valid SHA-256). A
        # version without digest, a digest without version, a missing
        # or bogus class, or a malformed version/digest raises BEFORE
        # anything is accredited. The filename key is ONLY the triple:
        # the same triple under another reason is an accredited
        # duplicate of the SAME row, and a duplicate whose file fsync
        # fails is pending, never accredited.
        incomplete = [
            dict(version_id="v1"),
            dict(sha256="d" * 64),
            dict(version_id="v1", sha256="d" * 64),
            dict(object_class="bogus", version_id="v1",
                 sha256="d" * 64),
            dict(object_class="slot", version_id="null",
                 sha256="d" * 64),
            dict(object_class="slot", version_id="v1",
                 sha256="z" * 64),
            dict(object_class="slot", version_id=None,
                 sha256="d" * 64),
            dict(object_class="slot", version_id="v1", sha256=None),
        ]
        for kwargs in incomplete:
            with self.subTest(kwargs=sorted(kwargs)):
                with self.assertRaises(state.StateInvalid):
                    self.local.quarantine("slot-unreadable", **kwargs)
        self.assertEqual(list((self.root / "quarantine").iterdir()), [])
        self.assertTrue(self.local.quarantine(
            "slot-unreadable", version_id="v1", sha256="d" * 64,
            object_class="slot"))
        self.assertFalse(self.local.quarantine(
            "stale-slot", version_id="v1", sha256="d" * 64,
            object_class="slot"))
        rows = [json.loads(p.read_text())
                for p in (self.root / "quarantine").iterdir()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["reason"], "slot-unreadable")
        self.assertEqual(
            (rows[0]["object_class"], rows[0]["version_id"],
             rows[0]["sha256"]), ("slot", "v1", "d" * 64))
        # Duplicate not durable (file fsync fails): pending, never an
        # accredited duplicate; healthy fsync accredits it again.
        def failing_fsync(fd):
            raise OSError("file-fsync-failed-simulated")

        with patch.object(state.os, "fsync", failing_fsync):
            with self.assertRaises(state.StateInvalid):
                self.local.quarantine(
                    "another-reason", version_id="v1", sha256="d" * 64,
                    object_class="slot")
        self.assertFalse(self.local.quarantine(
            "another-reason", version_id="v1", sha256="d" * 64,
            object_class="slot"))
        self.assertEqual(len(list((self.root / "quarantine").iterdir())), 1)

    def test_custody_read_errors_other_than_absence_are_invalid(self):
        # ALTA-2: EVERY custody open/read failure except provable
        # absence is StateInvalid (pending), never a raw OSError
        # and never None/False absence: EIO simulated on open, and
        # a directory squatting on the custody path.
        local = make_state(self.root)
        self.assertIsNone(local.read_consumed(OP))
        self.assertFalse(local.effect_recorded(OP))
        real_open = os.open

        def eio_open(path, *args, **kwargs):
            if str(path).endswith("effect-" + OP + ".json"):
                raise OSError(errno.EIO, "simulated EIO")
            return real_open(path, *args, **kwargs)

        with patch.object(state.os, "open", eio_open):
            with self.assertRaises(state.StateInvalid):
                local.effect_recorded(OP)
        squatted = self.root / "consumed" / ("effect-" + OP + ".json")
        squatted.mkdir()
        with self.assertRaises(state.StateInvalid):
            local.effect_recorded(OP)

    def test_high_water_is_monotonic(self):
        self.assertIsNone(self.local.high_water())
        self.local.advance_high_water(1, 3)
        self.assertEqual(self.local.high_water(), (1, 3))
        for epoch, sequence in ((1, 3), (1, 2), (0, 9)):
            with self.assertRaises(state.StateInvalid):
                self.local.advance_high_water(epoch, sequence)
        self.local.advance_high_water(2, 1)
        self.assertEqual(self.local.high_water(), (2, 1))

    def test_orphan_high_water_temp_is_replaced_not_raised(self):
        temp = self.root / ".high-water.json.new"
        temp.write_bytes(b"orphaned")
        self.local.advance_high_water(1, 3)
        self.assertEqual(self.local.high_water(), (1, 3))
        self.assertFalse(temp.exists())

    def test_durable_write_oserror_maps_to_state_invalid(self):
        def boom(path):
            raise OSError("simulated fsync-dir failure")

        local = make_state(Path(tempfile.mkdtemp()), fsync=boom)
        with self.assertRaises(state.StateInvalid):
            local.advance_high_water(1, 1)
        with self.assertRaises(state.StateInvalid):
            local.record_consumed(OP, self.entry())

    def test_root_delivery_chowns_every_created_or_replaced_object(self):
        # Faithful double for root mode (N1): fake euid 0 + recording chown.
        # Every object LocalState creates/replaces must be delivered to the
        # provisioned agent owner; the agent's own use must chown nothing.
        delivered = []
        root = Path(tempfile.mkdtemp())

        def lock_factory(path):
            Path(path).touch(exist_ok=True)
            return NullHandle()

        def recording_chown(path, uid, gid):
            delivered.append((Path(path).name, uid, gid))

        local = state.LocalState(
            root, lock_factory=lock_factory, fsync_dir=lambda path: None,
            delivery_uid=4242, delivery_gid=4243, geteuid=lambda: 0,
            chown=recording_chown)
        local.advance_high_water(1, 1)
        local.record_consumed(OP, self.entry())
        local.record_claim(OTHER_OP, {name: "x" for name in
                                      state._claim_fields() - {"schema"}})
        local.quarantine("replay-or-regression", version_id="v1",
                         sha256="d" * 64, object_class="slot")
        with local.guard():
            pass
        names = {name for name, _, _ in delivered}
        for expected in (root.name, "claims", "consumed", "quarantine",
                         "lock", "high-water.json", OP + ".json",
                         OTHER_OP + ".json", "d" * 64 + ".json"):
            self.assertIn(expected, names)
        self.assertTrue(all((uid, gid) == (4242, 4243)
                            for _, uid, gid in delivered))
        # Normal agent use (euid != 0): delivery is fully inactive.
        delivered.clear()
        agent_local = state.LocalState(
            Path(tempfile.mkdtemp()), lock_factory=lock_factory,
            fsync_dir=lambda path: None, delivery_uid=4242, delivery_gid=4243,
            geteuid=lambda: 1000, chown=recording_chown)
        agent_local.advance_high_water(1, 1)
        self.assertEqual(delivered, [])

    @unittest.skipUnless(os.name == "posix", "delivery uid lookup is POSIX-only")
    def test_delivery_uid_must_exist_with_real_chown(self):
        with self.assertRaises(state.StateInvalid):
            state.LocalState(Path(tempfile.mkdtemp()), delivery_uid=42424242,
                             geteuid=lambda: 0, fsync_dir=lambda path: None)

    def test_unreadable_high_water_maps_to_state_invalid_not_permission_error(self):
        real_open = os.open

        def denied(path, *args, **kwargs):
            if str(path).endswith("high-water.json"):
                raise PermissionError("simulated EACCES")
            return real_open(path, *args, **kwargs)

        with patch.object(state.os, "open", denied):
            with self.assertRaises(state.StateInvalid):
                self.local.high_water()

    def test_guard_permission_error_maps_to_state_invalid(self):
        def denied(path):
            raise PermissionError("simulated EACCES")

        local = make_state(Path(tempfile.mkdtemp()), locks=None,
                           fsync=lambda path: None)
        local._lock_factory = denied
        with self.assertRaises(state.StateInvalid):
            with local.guard():
                pass

    def test_guard_lock_open_oserror_maps_to_state_invalid_not_raw(self):
        # A symlinked lock fails open with ELOOP under O_NOFOLLOW; any
        # other lock-open OSError must likewise map to StateInvalid
        # (blocked/local-state-invalid upstream), never escape raw.
        # BlockingIOError from the non-blocking flock must stay GuardBusy.
        for error in (OSError(errno.ELOOP, "too many levels of symbolic links"),
                      PermissionError(errno.EACCES, "denied"),
                      OSError("simulated open failure")):
            with self.subTest(error=repr(error)):
                def denied(path, error=error):
                    raise error

                local = make_state(Path(tempfile.mkdtemp()), locks=None,
                                   fsync=lambda path: None)
                local._lock_factory = denied
                with self.assertRaises(state.StateInvalid):
                    with local.guard():
                        pass

        def busy(path):
            raise BlockingIOError(errno.EAGAIN, "would block")

        local = make_state(Path(tempfile.mkdtemp()), locks=None,
                           fsync=lambda path: None)
        local._lock_factory = busy
        with self.assertRaises(state.GuardBusy):
            with local.guard():
                pass

    @unittest.skipUnless(os.name == "posix",
                         "lock symlink + O_NOFOLLOW flock are POSIX-only")
    def test_real_flock_symlinked_lock_maps_to_state_invalid(self):
        root = Path(tempfile.mkdtemp())
        target = root / "elsewhere"
        target.write_bytes(b"")
        (root / "lock").symlink_to(target)
        local = state.LocalState(root)
        with self.assertRaises(state.StateInvalid):
            with local.guard():
                pass

    def test_state_root_through_redirected_ancestor_is_rejected(self):
        # A5 HA-NEW-01: an ancestor symlink/junction must never let
        # LocalState create its custody tree outside the intended root.
        outside = Path(tempfile.mkdtemp())
        holder = Path(tempfile.mkdtemp())
        link = holder / "redirect"
        if os.name == "posix":
            link.symlink_to(outside, target_is_directory=True)
        else:
            made = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                capture_output=True, text=True)
            if made.returncode != 0:
                self.skipTest("junction creation is not permitted")
        with self.assertRaises(state.StateInvalid):
            state.LocalState(link / "state")
        self.assertFalse((outside / "state").exists())

    def test_readme_uses_utf8_ellipsis_for_decision_range(self):
        text = (AGENT_DIR / "README.md").read_text(encoding="utf-8")
        self.assertIn("D-E1…D-E7", text)
        # m2: status needs no registry by design (no registry, no AWS).
        self.assertIn("does not require `--registry` by design", text)

    def test_quarantine_dedupes_by_version_hash(self):
        self.assertTrue(self.local.quarantine("replay-or-regression",
                                              version_id="v1", sha256="d" * 64,
                                              object_class="slot"))
        self.assertFalse(self.local.quarantine("replay-or-regression",
                                              version_id="v1", sha256="d" * 64,
                                              object_class="slot"))
        rows = list((self.root / "quarantine").iterdir())
        self.assertEqual(len(rows), 1)
        self.assertEqual(json.loads(rows[0].read_text())["sha256"], "d" * 64)

    def test_corrupt_state_is_rejected_not_ignored(self):
        (self.root / "high-water.json").write_text('{"schema":"wrong"}')
        with self.assertRaises(state.StateInvalid):
            self.local.high_water()

    @unittest.skipUnless(os.name == "posix", "flock and directory fsync are POSIX-only")
    def test_real_flock_and_directory_fsync(self):
        local = state.LocalState(self.root)
        with local.guard():
            with self.assertRaises(state.GuardBusy):
                with local.guard():
                    pass
        local.record_consumed(OP, self.entry())
        self.assertTrue(local.consumed(OP))


class AgentRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.s3 = FakeS3()

    def test_happy_path_single_use(self):
        publish(self.s3, operation())
        agent, local, clock, calls = make_agent(self.s3, self.root)
        row = delivery(self.s3)
        result = agent.process(row)
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(len(calls), 1)
        self.assertEqual(local.high_water(), (1, 1))
        self.assertTrue(local.consumed(OP))
        stored = receipt.ReceiptStore(self.s3, HOST).read(OP)["row"]
        self.assertEqual(stored["state"], "succeeded")
        self.assertIs(stored["deployment_verified"], False)
        # Replay of the same delivery: the existing receipt is
        # reconciled (done), never a second execution.
        self.assertEqual(agent.process(row)["state"], "done")
        self.assertEqual(len(calls), 1)

    def test_run_poll_ready_delivery_executes_once(self):
        # A1 regression: a ready Delivery (dataclass, not a dict) must flow
        # through poll_once/run_poll into exactly one execution.
        publish(self.s3, operation())
        agent, _, _, calls = make_agent(self.s3, self.root)
        results = slot.run_poll(agent.slot, agent.process, cycles=1,
                                sleeper=lambda s: None)
        self.assertEqual(results[0]["state"], "succeeded")
        self.assertEqual(len(calls), 1)

    def test_restart_never_executes_twice(self):
        publish(self.s3, operation())
        row = delivery(self.s3)
        first, _, _, calls = make_agent(self.s3, self.root)
        self.assertEqual(first.process(row)["state"], "succeeded")
        restarted, local, _, more_calls = make_agent(self.s3, self.root)
        self.assertEqual(restarted.process(row)["state"], "done")
        self.assertEqual(len(calls) + len(more_calls), 1)
        self.assertEqual(local.high_water(), (1, 1))

    def test_two_pollers_are_excluded_by_the_guard(self):
        publish(self.s3, operation())
        row = delivery(self.s3)
        locks = FakeLocks()
        agent_a, local_a, _, calls_a = make_agent(self.s3, self.root, locks=locks)
        agent_b, local_b, _, calls_b = make_agent(self.s3, self.root, locks=locks)
        with local_a.guard():
            busy = agent_b.process(row)
        self.assertEqual(busy["state"], "busy")
        self.assertEqual(calls_a + calls_b, [])
        self.assertEqual(agent_b.process(row)["state"], "succeeded")
        self.assertEqual(len(calls_b), 1)
        self.assertEqual(len(calls_a), 0)

    def test_lost_claim_ack_blocks_and_never_runs(self):
        publish(self.s3, operation())
        row = delivery(self.s3)
        agent, local, _, calls = make_agent(self.s3, self.root)
        self.s3.fail_after_put = 1
        result = agent.process(row)
        self.assertEqual(result["reason"], "claim-not-owned")
        self.assertEqual(calls, [])
        self.assertFalse(local.consumed(OP))
        self.assertEqual(agent.process(row)["reason"], "claim-not-owned")
        self.assertEqual(calls, [])

    def test_regressive_sequence_is_quarantined(self):
        publish(self.s3, operation(sequence=2, operation_id="d" * 64))
        agent, _, _, calls = make_agent(self.s3, self.root)
        self.assertEqual(agent.process(delivery(self.s3))["state"], "succeeded")
        publish(self.s3, operation(sequence=1, operation_id="e" * 64))
        self.assertEqual(agent.process(delivery(self.s3))["state"], "quarantined")
        self.assertEqual(len(calls), 1)

    def test_old_delivery_after_slot_moved_is_stale(self):
        # ALTA-2: the guarded re-read accredits a different VALID
        # VersionId (a new valid delivery): replacement judged by
        # the EFFECTIVE read -- outcome ``replaced`` carrying the
        # new identity, gate consumes the old signal by proven
        # replacement, and the old delivery is NOT quarantined as
        # processed. No claim opens for either delivery here.
        publish(self.s3, operation(sequence=1))
        old = delivery(self.s3)
        publish(self.s3, operation(sequence=2, operation_id="d" * 64))
        new = delivery(self.s3)
        agent, _, _, calls = make_agent(self.s3, self.root)
        result = agent.process(old)
        self.assertEqual(result["state"], "replaced")
        self.assertEqual(result["reason"], "stale-slot")
        self.assertEqual(result["version_id"], new.version_id)
        self.assertEqual(result["sha256"], new.sha256)
        self.assertEqual(result["operation_id"], "d" * 64)
        signal = {"host_id": HOST, "host_epoch": 1, "sequence": 1,
                  "operation_id": OP, "version_id": old.version_id,
                  "etag": old.etag, "sha256": old.sha256}
        self.assertIs(signal_gate.consumes(result, signal), True)
        self.assertEqual(list((self.root / "quarantine").iterdir()), [])
        self.assertEqual(calls, [])

    def test_invalid_slot_is_quarantined_by_version_hash(self):
        publish(self.s3, operation())
        record = self.s3.objects[slot.slot_key(HOST)][-1]
        record["Body"] = record["Body"].replace(b'"sequence":1', b'"sequence":2')
        agent, local, _, _ = make_agent(self.s3, self.root)
        results = slot.run_poll(agent.slot, agent.process, cycles=1,
                                sleeper=lambda seconds: None,
                                invalid=agent.quarantine_invalid)
        self.assertEqual(results[0]["state"], "invalid")
        quarantined = list((self.root / "quarantine").iterdir())
        self.assertEqual(len(quarantined), 1)
        stored = json.loads(quarantined[0].read_text())
        self.assertEqual(stored["version_id"], record["VersionId"])
        self.assertFalse(local.quarantine(results[0]["reason"],
                                         version_id=results[0]["version_id"],
                                         sha256=results[0]["sha256"],
                                          object_class="slot"))

    def test_out_of_catalog_and_declared_contracts_never_run(self):
        for op in (operation(kind="release.install", parameters=stage_parameters()),
                   operation(profile="bcs")):
            s3 = FakeS3()
            publish(s3, op)
            agent, _, _, calls = make_agent(s3, Path(tempfile.mkdtemp()))
            result = agent.process(delivery(s3))
            self.assertEqual(result["state"], "quarantined")
            self.assertEqual(result["reason"], "operation-declared-not-implemented")
            self.assertEqual(calls, [])
            self.assertNotIn(slot.claim_key(HOST, op["operation_id"]), s3.objects)
            self.assertNotIn(slot.receipt_key(HOST, op["operation_id"]), s3.objects)

    def test_expired_window_never_claims(self):
        publish(self.s3, operation(not_before=NOW - dt.timedelta(minutes=30)))
        agent, _, _, calls = make_agent(self.s3, self.root)
        result = agent.process(delivery(self.s3))
        self.assertEqual(result["state"], "quarantined")
        self.assertEqual(calls, [])
        self.assertNotIn(slot.claim_key(HOST, OP), self.s3.objects)

    def test_clock_jump_blocks(self):
        publish(self.s3, operation())
        agent, _, clock, calls = make_agent(self.s3, self.root)
        self.assertEqual(agent.process(delivery(self.s3))["state"], "succeeded")
        publish(self.s3, operation(sequence=2, operation_id="d" * 64))
        clock.jump_wall(-30)
        result = agent.process(delivery(self.s3))
        self.assertEqual(result["reason"], "clock-not-synchronized")
        self.assertEqual(len(calls), 1)

    def test_short_slot_body_initial_read_is_unavailable_not_invalid(self):
        publish(self.s3, operation())
        agent, local, _clock, calls = make_agent(self.s3, self.root)
        flag = truncate_key_bodies(self.s3, slot.slot_key(HOST))
        outcome = slot.poll_once(agent.slot)
        self.assertEqual(outcome["state"], "unavailable")
        self.assertEqual(outcome["reason"], "slot-unavailable")
        results = slot.run_poll(agent.slot, agent.process, cycles=1,
                                sleeper=lambda seconds: None,
                                invalid=agent.quarantine_invalid)
        self.assertEqual(results[0]["state"], "unavailable")
        # Pending, never quarantined or consumed over a short body.
        self.assertEqual(list((self.root / "quarantine").iterdir()), [])
        self.assertEqual(calls, [])
        flag["on"] = False
        result = agent.process(delivery(self.s3))
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(self.s3.objects[slot.claim_key(HOST, OP)]), 1)

    def test_short_slot_body_under_guard_stays_pending(self):
        publish(self.s3, operation())
        agent, _local, _clock, calls = make_agent(self.s3, self.root)
        row = delivery(self.s3)  # full initial read
        flag = truncate_key_bodies(self.s3, slot.slot_key(HOST))
        result = agent.process(row)  # re-read under guard comes back short
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "slot-unavailable")
        self.assertIs(result["executed"], False)
        self.assertEqual(calls, [])
        self.assertNotIn(slot.claim_key(HOST, OP), self.s3.objects)
        self.assertEqual(list((self.root / "quarantine").iterdir()), [])
        flag["on"] = False
        recovered = agent.process(row)
        self.assertEqual(recovered["state"], "succeeded")
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(self.s3.objects[slot.claim_key(HOST, OP)]), 1)

    def test_short_approval_body_stays_pending(self):
        publish(self.s3, operation())
        agent, _local, _clock, calls = make_agent(self.s3, self.root)
        row = delivery(self.s3)
        flag = truncate_key_bodies(
            self.s3, slot.approval_key(HOST, OP))
        result = agent.process(row)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "approval-unavailable")
        self.assertEqual(calls, [])
        self.assertNotIn(slot.claim_key(HOST, OP), self.s3.objects)
        self.assertEqual(list((self.root / "quarantine").iterdir()), [])
        flag["on"] = False
        recovered = agent.process(row)
        self.assertEqual(recovered["state"], "succeeded")
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(self.s3.objects[slot.claim_key(HOST, OP)]), 1)
        self.assertEqual(len(self.s3.objects[slot.receipt_key(HOST, OP)]), 1)

    def test_receipt_read_close_timeout_does_not_mask_result(self):
        publish(self.s3, operation())
        agent, _local, _clock, _calls = make_agent(self.s3, self.root)
        self.assertEqual(agent.process(delivery(self.s3))["state"],
                         "succeeded")
        original = self.s3.get_object

        def wrapped(**kwargs):
            obj = original(**kwargs)
            if kwargs.get("Key") == slot.receipt_key(HOST, OP):
                obj = dict(obj)
                obj["Body"] = CloseTimeoutBody(obj["Body"].read())
            return obj

        self.s3.get_object = wrapped
        # Valid read result survives the close() timeout.
        stored = receipt.ReceiptStore(self.s3, HOST).read(OP)
        self.assertEqual(stored["row"]["operation_id"], OP)
        # Short-body read stays a pending ValueError, not the
        # close timeout escaping as a new failure.
        def wrapped_short(**kwargs):
            obj = original(**kwargs)
            if kwargs.get("Key") == slot.receipt_key(HOST, OP):
                obj = dict(obj)
                body = ShortBody(obj["Body"].read())

                class ShortCloseBoom:
                    def read(self, size=-1):
                        return body.read(size)

                    def close(self):
                        raise TimeoutError("body-close-timeout")

                obj["Body"] = ShortCloseBoom()
            return obj

        self.s3.get_object = wrapped_short
        with self.assertRaises(ValueError):
            receipt.ReceiptStore(self.s3, HOST).read(OP)

    def test_clock_jump_after_effect_persists_executed_before_exit(self):
        publish(self.s3, operation())
        clock = FakeClock()
        calls = []

        def jumping(op):
            calls.append(op)
            clock.jump_wall(-30)
            return stub_observation(op, clock)

        agent, local, _clock, _calls = make_agent(
            self.s3, self.root, observe_fn=jumping, clock=clock)
        row = delivery(self.s3)
        first = agent.process(row)
        self.assertEqual(first["state"], "blocked")
        self.assertEqual(first["reason"], "clock-not-synchronized")
        self.assertIs(first["executed"], True)
        self.assertEqual(len(calls), 1)
        # The effect mark was persisted before the clock exit.
        self.assertTrue(local.effect_recorded(OP))
        self.assertNotIn(slot.receipt_key(HOST, OP), self.s3.objects)
        # Restart with a sane clock reconciles with executed=True,
        # still exactly one claim and one effect.
        agent2, _local2, _clock2, calls2 = make_agent(self.s3, self.root)
        second = agent2.process(row)
        self.assertEqual(second["state"], "blocked")
        self.assertEqual(second["reason"], "entry-already-consumed")
        self.assertIs(second["executed"], True)
        self.assertIsNotNone(second["receipt"])
        self.assertEqual(calls2, [])
        self.assertEqual(len(self.s3.objects[slot.claim_key(HOST, OP)]), 1)
        self.assertEqual(len(self.s3.objects[slot.receipt_key(HOST, OP)]), 1)

    def test_unconfirmed_effect_mark_keeps_receipt_pending(self):
        publish(self.s3, operation())
        agent, local, _clock, calls = make_agent(self.s3, self.root)

        def boom(operation_id, stamp):
            raise state.StateError("effect-write-failed")

        local.record_effect = boom
        result = agent.process(delivery(self.s3))
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "receipt-reconciliation-required")
        # ALTA-2: a failed effect-mark confirmation is None
        # (unknown) from the FIRST exit, never True over an
        # unconfirmed durable mark.
        self.assertIsNone(result["executed"])
        self.assertEqual(len(calls), 1)
        # Nothing sealed: pending/unknown, signal not closable.
        self.assertNotIn(slot.receipt_key(HOST, OP), self.s3.objects)

    def test_unconfirmed_effect_after_restart_is_unknown_not_true(self):
        # ALTA-2: the effect record is visible and complete, but
        # its durability confirmation is gone (the writer never
        # completed it): a restarted Agent must answer unknown
        # (None, pending), never True from visibility alone and
        # never a done reconciliation over it.
        publish(self.s3, operation())
        agent, _local, _clock, calls = make_agent(self.s3, self.root)
        row = delivery(self.s3)
        self.assertEqual(agent.process(row)["state"], "succeeded")
        confirmed = (self.root / "consumed"
                     / ("effect-" + OP + ".confirmed.json"))
        self.assertTrue(confirmed.is_file())
        confirmed.unlink()
        restarted, _local2, _clock2, calls2 = make_agent(
            self.s3, self.root)
        result = restarted.process(row)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "local-state-invalid")
        self.assertIsNone(result["executed"])
        self.assertEqual(calls2, [])
        self.assertEqual(len(calls), 1)

    def test_entry_custody_eio_is_pending_without_consumption(self):
        # ALTA-2: a non-Permission custody read error (EIO) on the
        # entry mark is StateInvalid pending -- blocked, unknown
        # diagnostic, no claim, no effect, no consumption -- never
        # a raw OSError escaping process() and never absence.
        publish(self.s3, operation())
        agent, _local, _clock, calls = make_agent(self.s3, self.root)
        real_open = os.open

        def eio_open(path, *args, **kwargs):
            if str(path).endswith("consumed" + os.sep + OP + ".json"):
                raise OSError(errno.EIO, "simulated EIO")
            return real_open(path, *args, **kwargs)

        with patch.object(state.os, "open", eio_open):
            result = agent.process(delivery(self.s3))
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "local-state-invalid")
        self.assertIsNone(result["executed"])
        self.assertEqual(calls, [])
        self.assertNotIn(slot.claim_key(HOST, OP), self.s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, OP), self.s3.objects)

    def test_clock_jump_same_process_multiple_passes_preserves_executed(self):
        # ALTA-2: after a post-effect clock jump, every later pass of
        # the SAME Agent (no restart) keeps executed=True, stays
        # pending (never a consumable quarantine), and the signal
        # gate does not close it. Restoring the clock reconciles.
        publish(self.s3, operation())
        clock = FakeClock()
        calls = []

        def jumping(op):
            calls.append(op)
            clock.jump_wall(-30)
            return stub_observation(op, clock)

        agent, local, _clock, _calls = make_agent(
            self.s3, self.root, observe_fn=jumping, clock=clock)
        row = delivery(self.s3)
        signal = {"operation_id": OP}
        first = agent.process(row)
        self.assertEqual(first["state"], "blocked")
        self.assertEqual(first["reason"], "clock-not-synchronized")
        self.assertIs(first["executed"], True)
        self.assertFalse(signal_gate.consumes(first, signal))
        for _pass in range(2):
            again = agent.process(row)
            self.assertEqual(again["state"], "blocked")
            self.assertEqual(again["reason"], "clock-not-synchronized")
            self.assertIs(again["executed"], True)
            self.assertIsNone(again["receipt"])
            self.assertFalse(signal_gate.consumes(again, signal))
        self.assertEqual(len(calls), 1)
        self.assertEqual(list((self.root / "quarantine").iterdir()), [])
        self.assertNotIn(slot.receipt_key(HOST, OP), self.s3.objects)
        clock.jump_wall(30)
        recovered = agent.process(row)
        self.assertEqual(recovered["state"], "blocked")
        self.assertEqual(recovered["reason"], "entry-already-consumed")
        self.assertIs(recovered["executed"], True)
        self.assertIsNotNone(recovered["receipt"])
        self.assertEqual(len(calls), 1)

    def test_clock_jump_before_effect_same_process_pending_then_once(self):
        # ALTA-2 (pre-effect): a synchronized-clock loss quarantines
        # nothing and consumes nothing on any pass; once the clock
        # is sane again the operation executes exactly once.
        publish(self.s3, operation())
        agent, local, clock, calls = make_agent(self.s3, self.root)
        self.assertEqual(agent.process(delivery(self.s3))["state"],
                         "succeeded")
        publish(self.s3, operation(sequence=2, operation_id="d" * 64))
        row2 = delivery(self.s3)
        clock.jump_wall(-30)
        for _pass in range(2):
            result = agent.process(row2)
            self.assertEqual(result["state"], "blocked")
            self.assertEqual(result["reason"], "clock-not-synchronized")
            self.assertIs(result["executed"], False)
        self.assertEqual(len(calls), 1)
        self.assertNotIn(slot.claim_key(HOST, "d" * 64), self.s3.objects)
        self.assertFalse(local.consumed("d" * 64))
        self.assertEqual(list((self.root / "quarantine").iterdir()), [])
        clock.jump_wall(30)
        self.assertEqual(agent.process(row2)["state"], "succeeded")
        self.assertEqual(len(calls), 2)

    def test_unconfirmed_effect_mark_is_unknown_never_false_sealed(self):
        # ALTA-2: when the post-effect mark write cannot be
        # confirmed, a later pass of the same Agent reports
        # executed=None (unknown) -- never False -- and seals no
        # receipt; the entry mark still bars any second effect.
        publish(self.s3, operation())
        agent, local, _clock, calls = make_agent(self.s3, self.root)

        def boom(operation_id, stamp):
            raise state.StateError("effect-write-failed")

        local.record_effect = boom
        row = delivery(self.s3)
        first = agent.process(row)
        self.assertEqual(first["reason"], "receipt-reconciliation-required")
        # ALTA-2: None from the first exit, not only from the second.
        self.assertIsNone(first["executed"])
        self.assertNotIn(slot.receipt_key(HOST, OP), self.s3.objects)
        second = agent.process(row)
        self.assertEqual(second["state"], "blocked")
        self.assertEqual(second["reason"], "receipt-reconciliation-required")
        self.assertIsNone(second["executed"])
        self.assertIsNone(second["receipt"])
        self.assertEqual(len(calls), 1)
        self.assertNotIn(slot.receipt_key(HOST, OP), self.s3.objects)
        self.assertEqual(len(self.s3.objects[slot.claim_key(HOST, OP)]), 1)
        self.assertFalse(signal_gate.consumes(
            second, {"operation_id": OP}))
        # The durable unknown marker survives a restart: a fresh
        # Agent over the same state still reports unknown (never
        # False) and still seals nothing.
        restarted, _local2, _clock2, calls2 = make_agent(
            self.s3, self.root)
        third = restarted.process(row)
        self.assertEqual(third["state"], "blocked")
        self.assertEqual(third["reason"], "receipt-reconciliation-required")
        self.assertIsNone(third["executed"])
        self.assertIsNone(third["receipt"])
        self.assertEqual(calls2, [])
        self.assertNotIn(slot.receipt_key(HOST, OP), self.s3.objects)

    def test_double_effect_write_failure_restart_unknown_no_false_receipt(self):
        # ALTA-2: BOTH post-effect writes fail (effect mark and the
        # durable unknown marker), but the pre-effect pending mark
        # was persisted BEFORE the effect -- so the first exit and
        # every restart answer None (unknown), seal no receipt, and
        # never seal a False over the effect that really happened.
        publish(self.s3, operation())
        agent, local, _clock, calls = make_agent(self.s3, self.root)

        def boom(operation_id, stamp):
            raise state.StateError("effect-write-failed")

        local.record_effect = boom
        local.record_effect_unknown = boom
        row = delivery(self.s3)
        first = agent.process(row)
        self.assertEqual(first["state"], "blocked")
        self.assertEqual(first["reason"],
                         "receipt-reconciliation-required")
        self.assertIsNone(first["executed"])
        self.assertEqual(len(calls), 1)
        self.assertNotIn(slot.receipt_key(HOST, OP), self.s3.objects)
        restarted, _local2, _clock2, calls2 = make_agent(
            self.s3, self.root)
        again = restarted.process(row)
        self.assertEqual(again["state"], "blocked")
        self.assertEqual(again["reason"],
                         "receipt-reconciliation-required")
        self.assertIsNone(again["executed"])
        self.assertIsNone(again["receipt"])
        self.assertEqual(calls2, [])
        self.assertNotIn(slot.receipt_key(HOST, OP), self.s3.objects)
        self.assertEqual(len(self.s3.objects[slot.claim_key(HOST, OP)]), 1)

    def _crash_after_entry(self):
        publish(self.s3, operation())
        calls = []

        def crashing(op):
            calls.append(op)
            raise SystemExit("simulated crash after entry mark")

        agent, _local, _clock, _calls = make_agent(
            self.s3, self.root, observe_fn=crashing)
        row = delivery(self.s3)
        with self.assertRaises(SystemExit):
            agent.process(row)
        self.assertEqual(len(calls), 1)
        self.assertNotIn(slot.receipt_key(HOST, OP), self.s3.objects)
        return row, calls

    def _phase2_dir_failing_state(self):
        calls = {"n": 0}

        def fsync_dir(path):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("phase2-dir-fsync-failed")

        return make_state(self.root, fsync=fsync_dir)

    def test_phase2_unaccepted_effect_new_instance_seals_nothing(self):
        # ALTA-1 (True): a previous writer ran the effect but its
        # phase-2 confirmation directory fsync failed, leaving the
        # mark visible-but-unaccepted. A new Agent instance whose
        # fsync still fails must answer unknown and seal NOTHING
        # (no executed=True receipt); only after a healthy writer
        # completes acceptance under the guard may it seal True.
        row, crash_calls = self._crash_after_entry()
        writer = self._phase2_dir_failing_state()
        with self.assertRaises(state.StateInvalid):
            writer.record_effect(OP, NOW.isoformat())

        def always_fail(path):
            raise OSError("dir-fsync-still-failing")

        agent2, _l2, _c2, calls2 = make_agent(
            self.s3, self.root, fsync=always_fail)
        result = agent2.process(row)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "local-state-invalid")
        self.assertIsNone(result["executed"])
        self.assertIsNone(result["receipt"])
        self.assertEqual(calls2, [])
        self.assertNotIn(slot.receipt_key(HOST, OP), self.s3.objects)
        agent3, _l3, _c3, calls3 = make_agent(self.s3, self.root)
        recovered = agent3.process(row)
        self.assertEqual(recovered["state"], "blocked")
        self.assertEqual(recovered["reason"], "entry-already-consumed")
        self.assertIs(recovered["executed"], True)
        self.assertIsNotNone(recovered["receipt"])
        self.assertEqual(calls3, [])
        self.assertEqual(len(crash_calls), 1)
        self.assertEqual(len(self.s3.objects[slot.claim_key(HOST, OP)]), 1)
        self.assertEqual(len(self.s3.objects[slot.receipt_key(HOST, OP)]), 1)

    def test_phase2_unaccepted_none_new_instance_seals_no_false(self):
        # ALTA-1 (False): the explicit no-mutation record failed
        # its phase-2 directory fsync. A new instance with fsync
        # still failing must not seal executed=False over the
        # pending marker; a healthy pass completes acceptance
        # under the guard and only then seals False.
        row, crash_calls = self._crash_after_entry()
        writer = self._phase2_dir_failing_state()
        with self.assertRaises(state.StateInvalid):
            writer.record_effect_none(OP, NOW.isoformat())

        def always_fail(path):
            raise OSError("dir-fsync-still-failing")

        agent2, _l2, _c2, calls2 = make_agent(
            self.s3, self.root, fsync=always_fail)
        result = agent2.process(row)
        self.assertEqual(result["state"], "blocked")
        self.assertIsNone(result["executed"])
        self.assertIsNone(result["receipt"])
        self.assertEqual(calls2, [])
        self.assertNotIn(slot.receipt_key(HOST, OP), self.s3.objects)
        agent3, _l3, _c3, calls3 = make_agent(self.s3, self.root)
        recovered = agent3.process(row)
        self.assertEqual(recovered["state"], "blocked")
        self.assertEqual(recovered["reason"], "entry-already-consumed")
        self.assertIs(recovered["executed"], False)
        self.assertIsNotNone(recovered["receipt"])
        self.assertEqual(calls3, [])
        self.assertEqual(len(crash_calls), 1)
        self.assertEqual(len(self.s3.objects[slot.receipt_key(HOST, OP)]), 1)

    def _phase2_file_fsync_failing(self):
        """os.fsync double failing on call 2 (phase-2 temp fsync)."""
        real_fsync = os.fsync
        calls = {"n": 0}

        def failing_fsync(fd):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("phase2-file-fsync-failed")
            return real_fsync(fd)

        return failing_fsync

    def test_registered_discordant_digest_new_instance_seals_nothing(self):
        # ALTA-1 (sealing) + MEDIA-5: a previous writer completed
        # the effect mark, but the REGISTERED confirmation digest
        # was then discorded -- OR a registered digest lost its
        # confirmation file -- for EACH mark (effect True and
        # effect-none False). Completion is only for records
        # WITHOUT a digest: a new Agent (even with a fully healthy
        # fsync) must answer unknown (executed=None), seal ZERO
        # receipts, and never overwrite the registration to seal
        # executed=True/False -- on this pass or the next. The
        # recoverable phase-2 cases (no registered digest yet) keep
        # their own sealing tests above and seal only after a
        # healthy pass completes acceptance.
        marks = (
            ("effect", "record_effect",
             "effect-" + OP + ".json", "effect-" + OP + ".confirmed.json"),
            ("none", "record_effect_none",
             "effect-none-" + OP + ".json",
             "effect-none-" + OP + ".confirmed.json"),
        )
        for label, record_name, record_file, confirmed_file in marks:
            for corruption in ("discordant-digest",
                               "digest-without-confirmation"):
                with self.subTest(mark=label, corruption=corruption):
                    s3 = FakeS3()
                    root = Path(tempfile.mkdtemp())
                    publish(s3, operation())
                    crash_calls = []

                    def crashing(op, _calls=crash_calls):
                        _calls.append(op)
                        raise SystemExit("simulated crash after entry mark")

                    crasher, _l, _c, _calls = make_agent(
                        s3, root, observe_fn=crashing)
                    row = delivery(s3)
                    with self.assertRaises(SystemExit):
                        crasher.process(row)
                    self.assertEqual(len(crash_calls), 1)
                    writer = make_state(root)
                    self.assertTrue(getattr(writer, record_name)(
                        OP, NOW.isoformat()))
                    record_path = root / "consumed" / record_file
                    confirmed_path = root / "consumed" / confirmed_file
                    if corruption == "discordant-digest":
                        stored = json.loads(record_path.read_text())
                        self.assertNotEqual(
                            stored["confirmation_sha256"], "0" * 64)
                        stored["confirmation_sha256"] = "0" * 64
                        record_path.write_bytes(
                            envelope.canonical(stored))
                    else:
                        self.assertTrue(confirmed_path.is_file())
                        confirmed_path.unlink()
                    tampered = record_path.read_bytes()
                    confirmed_before = (
                        confirmed_path.read_bytes()
                        if confirmed_path.exists() else None)
                    for attempt in range(2):
                        agent, _l2, _c2, calls = make_agent(s3, root)
                        result = agent.process(row)
                        self.assertEqual(result["state"], "blocked")
                        self.assertEqual(result["reason"],
                                         "local-state-invalid")
                        self.assertIsNone(result["executed"])
                        self.assertIsNone(result["receipt"])
                        self.assertEqual(calls, [])
                        self.assertNotIn(slot.receipt_key(HOST, OP),
                                         s3.objects)
                        self.assertEqual(record_path.read_bytes(), tampered)
                        if confirmed_before is None:
                            self.assertFalse(confirmed_path.exists())
                        else:
                            self.assertEqual(
                                confirmed_path.read_bytes(),
                                confirmed_before)
                    self.assertEqual(len(crash_calls), 1)
                    self.assertEqual(
                        len(s3.objects[slot.claim_key(HOST, OP)]), 1)

    def test_phase2_file_fsync_failure_effect_seals_nothing(self):
        # ALTA-1 (sealing, True): the phase-2 confirmation FILE
        # fsync fails persistently (writer, then a new instance
        # whose completion hits the same failure): no final
        # confirmation exists, the new reader answers unknown and
        # seals nothing; only a healthy pass completes and seals.
        row, crash_calls = self._crash_after_entry()
        writer = make_state(self.root)
        with patch.object(state.os, "fsync",
                          self._phase2_file_fsync_failing()):
            with self.assertRaises(state.StateInvalid):
                writer.record_effect(OP, NOW.isoformat())
        self.assertFalse(
            (self.root / "consumed"
             / ("effect-" + OP + ".confirmed.json")).exists())
        agent2, _l2, _c2, calls2 = make_agent(self.s3, self.root)
        with patch.object(state.os, "fsync",
                          self._phase2_file_fsync_failing()):
            result = agent2.process(row)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "local-state-invalid")
        self.assertIsNone(result["executed"])
        self.assertIsNone(result["receipt"])
        self.assertEqual(calls2, [])
        self.assertNotIn(slot.receipt_key(HOST, OP), self.s3.objects)
        agent3, _l3, _c3, calls3 = make_agent(self.s3, self.root)
        recovered = agent3.process(row)
        self.assertEqual(recovered["state"], "blocked")
        self.assertEqual(recovered["reason"], "entry-already-consumed")
        self.assertIs(recovered["executed"], True)
        self.assertIsNotNone(recovered["receipt"])
        self.assertEqual(calls3, [])
        self.assertEqual(len(crash_calls), 1)
        self.assertEqual(len(self.s3.objects[slot.receipt_key(HOST, OP)]), 1)

    def test_phase2_file_fsync_failure_none_seals_no_false(self):
        # ALTA-1 (sealing, False): persistent phase-2 FILE fsync
        # failure on the no-mutation mark, writer and new instance
        # alike: unknown (None), nothing sealed -- never a durable
        # False over the pending marker -- until a healthy pass.
        row, crash_calls = self._crash_after_entry()
        writer = make_state(self.root)
        with patch.object(state.os, "fsync",
                          self._phase2_file_fsync_failing()):
            with self.assertRaises(state.StateInvalid):
                writer.record_effect_none(OP, NOW.isoformat())
        self.assertFalse(
            (self.root / "consumed"
             / ("effect-none-" + OP + ".confirmed.json")).exists())
        agent2, _l2, _c2, calls2 = make_agent(self.s3, self.root)
        with patch.object(state.os, "fsync",
                          self._phase2_file_fsync_failing()):
            result = agent2.process(row)
        self.assertEqual(result["state"], "blocked")
        self.assertIsNone(result["executed"])
        self.assertIsNone(result["receipt"])
        self.assertEqual(calls2, [])
        self.assertNotIn(slot.receipt_key(HOST, OP), self.s3.objects)
        agent3, _l3, _c3, calls3 = make_agent(self.s3, self.root)
        recovered = agent3.process(row)
        self.assertEqual(recovered["state"], "blocked")
        self.assertEqual(recovered["reason"], "entry-already-consumed")
        self.assertIs(recovered["executed"], False)
        self.assertIsNotNone(recovered["receipt"])
        self.assertEqual(calls3, [])
        self.assertEqual(len(crash_calls), 1)
        self.assertEqual(len(self.s3.objects[slot.receipt_key(HOST, OP)]), 1)

    def test_malformed_entry_mark_is_pending_without_claim_or_effect(self):
        # MEDIUM: a malformed entry present on disk (bool epoch /
        # null marked_at) is pending local-state-invalid with
        # executed unknown: no claim opens, nothing executes, no
        # alternative source is consulted.
        for label, changes in (
                ("bool-epoch", {"host_epoch": True}),
                ("null-marked-at", {"marked_at": None}),
                ("bad-digest", {"slot_sha256": "z" * 64}),
                ("edge-offset-overflow",
                 {"marked_at": "9999-12-31T23:59:59-14:00"})):
            with self.subTest(case=label):
                s3 = FakeS3()
                root = Path(tempfile.mkdtemp())
                publish(s3, operation())
                agent, _local, _clock, calls = make_agent(s3, root)
                row = delivery(s3)
                entry = {
                    "operation_id": OP, "nonce": NONCE, "host_id": HOST,
                    "host_epoch": 1, "sequence": 1,
                    "slot_version_id": row.version_id,
                    "slot_sha256": row.sha256,
                    "claim_version_id": "claim-v1",
                    "claim_sha256": "b" * 64,
                    "approval_version_id": "approval-v1",
                    "approval_sha256": APPROVAL_SHA,
                    "marked_at": NOW.isoformat()}
                entry.update(changes)
                (root / "consumed" / (OP + ".json")).write_bytes(
                    envelope.canonical(
                        dict(entry, schema=state.ENTRY_SCHEMA)))
                result = agent.process(row)
                self.assertEqual(result["state"], "blocked")
                self.assertEqual(result["reason"], "local-state-invalid")
                self.assertIsNone(result["executed"])
                self.assertIsNone(result["receipt"])
                self.assertEqual(calls, [])
                self.assertNotIn(slot.claim_key(HOST, OP), s3.objects)
                self.assertNotIn(slot.receipt_key(HOST, OP), s3.objects)

    def test_high_water_failure_under_guard_preserves_durable_true(self):
        # ALTA-2: a high-water read failure under the guard must
        # never degrade a durable executed=True to None.
        publish(self.s3, operation())
        agent, _local, _clock, calls = make_agent(self.s3, self.root)
        row = delivery(self.s3)
        self.assertEqual(agent.process(row)["state"], "succeeded")
        self.assertEqual(len(calls), 1)
        restarted, local2, _clock2, calls2 = make_agent(
            self.s3, self.root)
        real_high_water = local2.high_water
        reads = {"count": 0}

        def flaky_high_water():
            reads["count"] += 1
            if reads["count"] > 1:
                raise state.StateError("high-water-read-failed")
            return real_high_water()

        local2.high_water = flaky_high_water
        result = restarted.process(row)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "local-state-invalid")
        self.assertIs(result["executed"], True)
        self.assertEqual(calls2, [])

    def test_receipt_of_other_slot_does_not_close_done(self):
        # ALTA-3: a well-formed receipt bound to slot v1 must not
        # close the v2 delivery (same operation id, newer sequence)
        # as done: ReceiptInvalid is registered by receipt
        # version/digest, no new claim opens, one effect total.
        publish(self.s3, operation())
        agent, _local, _clock, calls = make_agent(self.s3, self.root)
        first = agent.process(delivery(self.s3))
        self.assertEqual(first["state"], "succeeded")
        stored = receipt.ReceiptStore(self.s3, HOST).read(OP)
        publish(self.s3, operation(sequence=2))
        restarted, _local2, _clock2, calls2 = make_agent(
            self.s3, self.root)
        result = restarted.process(delivery(self.s3))
        self.assertNotEqual(result["state"], "done")
        self.assertEqual(result["state"], "quarantined")
        self.assertEqual(result["reason"], "invalid-receipt-object")
        self.assertIs(result["executed"], False)
        self.assertIsNone(result["receipt"])
        self.assertEqual(len(calls) + len(calls2), 1)
        self.assertEqual(len(self.s3.objects[slot.claim_key(HOST, OP)]), 1)
        self.assertEqual(
            len(self.s3.objects[slot.receipt_key(HOST, OP)]), 1)
        rows = [json.loads(p.read_text()) for p in
                (self.root / "quarantine").iterdir()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["reason"], "invalid-receipt-object")
        self.assertEqual(rows[0]["version_id"], stored["version_id"])
        self.assertEqual(rows[0]["sha256"], stored["sha256"])

    def test_foreign_entry_and_foreign_claim_receipt_never_done(self):
        # ALTA-1: a receipt whose fields match the NEW delivery
        # except for the claim pair of the OLD (foreign) entry
        # must never close done through that foreign entry's
        # claim binding: ReceiptInvalid by receipt version/digest,
        # this delivery's diagnostic (False, never the foreign
        # effect True), zero new claims/effects.
        publish(self.s3, operation())
        agent, _local, _clock, calls = make_agent(self.s3, self.root)
        self.assertEqual(agent.process(delivery(self.s3))["state"],
                         "succeeded")
        foreign_claim = claim.ClaimStore(self.s3, HOST).read(OP)
        op2 = operation(sequence=2, nonce="e" * 64)
        publish(self.s3, op2)
        row2 = delivery(self.s3)
        binding = {
            "operation_id": OP, "nonce": op2["nonce"], "host_id": HOST,
            "host_epoch": 1, "sequence": 2,
            "slot_version_id": row2.version_id,
            "slot_sha256": row2.sha256,
            "claim_version_id": foreign_claim["version_id"],
            "claim_sha256": foreign_claim["sha256"],
            "approval_version_id": row2.operation["approval"]["version_id"],
            "approval_sha256": row2.operation["approval"]["sha256"]}
        crafted = receipt.build(
            row2.operation, binding, state="blocked",
            reason="observe-blocked",
            started_at=NOW, completed_at=NOW)
        self.s3.put_raw(slot.receipt_key(HOST, OP),
                        envelope.canonical(crafted))
        stored = receipt.ReceiptStore(self.s3, HOST).read(OP)
        restarted, _local2, _clock2, calls2 = make_agent(
            self.s3, self.root)
        result = restarted.process(row2)
        self.assertEqual(result["state"], "quarantined")
        self.assertEqual(result["reason"], "invalid-receipt-object")
        self.assertIs(result["executed"], False)
        self.assertIsNone(result["receipt"])
        self.assertEqual(len(calls) + len(calls2), 1)
        self.assertEqual(calls2, [])
        self.assertEqual(len(self.s3.objects[slot.claim_key(HOST, OP)]), 1)
        self.assertEqual(
            len(self.s3.objects[slot.receipt_key(HOST, OP)]), 2)
        rows = [json.loads(p.read_text()) for p in
                (self.root / "quarantine").iterdir()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["version_id"], stored["version_id"])
        self.assertEqual(rows[0]["sha256"], stored["sha256"])

    def test_foreign_remote_claim_etag_mismatch_is_receipt_invalid(self):
        # ALTA-1: with NO local entry, a remote claim is accepted
        # only validated against the complete delivery INCLUDING
        # ETag and approval pins. A claim row differing only in
        # slot_etag, with a receipt bound to that very claim,
        # is ReceiptInvalid: never done, zero new claims.
        op2 = operation(sequence=2, nonce="e" * 64)
        publish(self.s3, op2)
        row2 = delivery(self.s3)
        claim_row = claim.build(row2.operation, row2,
                                row2.operation["approval"], NOW)
        claim_row = dict(claim_row, slot_etag='"' + "0" * 32 + '"')
        claim.validate(claim_row)
        self.s3.put_raw(slot.claim_key(HOST, OP),
                        envelope.canonical(claim_row))
        stored_claim = claim.ClaimStore(self.s3, HOST).read(OP)
        self.assertEqual(stored_claim["row"]["slot_etag"],
                         claim_row["slot_etag"])
        binding = {
            "operation_id": OP, "nonce": op2["nonce"], "host_id": HOST,
            "host_epoch": 1, "sequence": 2,
            "slot_version_id": row2.version_id,
            "slot_sha256": row2.sha256,
            "claim_version_id": stored_claim["version_id"],
            "claim_sha256": stored_claim["sha256"],
            "approval_version_id": row2.operation["approval"]["version_id"],
            "approval_sha256": row2.operation["approval"]["sha256"]}
        crafted = receipt.build(
            row2.operation, binding, state="blocked",
            reason="observe-blocked",
            started_at=NOW, completed_at=NOW)
        self.s3.put_raw(slot.receipt_key(HOST, OP),
                        envelope.canonical(crafted))
        stored = receipt.ReceiptStore(self.s3, HOST).read(OP)
        agent, _local, _clock, calls = make_agent(self.s3, self.root)
        result = agent.process(row2)
        self.assertEqual(result["state"], "quarantined")
        self.assertEqual(result["reason"], "invalid-receipt-object")
        self.assertIs(result["executed"], False)
        self.assertEqual(calls, [])
        self.assertEqual(len(self.s3.objects[slot.claim_key(HOST, OP)]), 1)
        self.assertEqual(
            len(self.s3.objects[slot.receipt_key(HOST, OP)]), 1)
        rows = [json.loads(p.read_text()) for p in
                (self.root / "quarantine").iterdir()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["version_id"], stored["version_id"])
        self.assertEqual(rows[0]["sha256"], stored["sha256"])

    def test_valid_remote_claim_binds_receipt_without_entry(self):
        # ALTA-1 positive path (b): entry really absent, remote
        # claim validated in full (ETag + approval pins included)
        # and a receipt bound to that claim reconciles to done.
        op2 = operation(sequence=2, nonce="e" * 64)
        publish(self.s3, op2)
        row2 = delivery(self.s3)
        claim_row = claim.build(row2.operation, row2,
                                row2.operation["approval"], NOW)
        self.s3.put_raw(slot.claim_key(HOST, OP),
                        envelope.canonical(claim_row))
        stored_claim = claim.ClaimStore(self.s3, HOST).read(OP)
        binding = {
            "operation_id": OP, "nonce": op2["nonce"], "host_id": HOST,
            "host_epoch": 1, "sequence": 2,
            "slot_version_id": row2.version_id,
            "slot_sha256": row2.sha256,
            "claim_version_id": stored_claim["version_id"],
            "claim_sha256": stored_claim["sha256"],
            "approval_version_id": row2.operation["approval"]["version_id"],
            "approval_sha256": row2.operation["approval"]["sha256"]}
        crafted = receipt.build(
            row2.operation, binding, state="blocked",
            reason="observe-blocked",
            started_at=NOW, completed_at=NOW)
        self.s3.put_raw(slot.receipt_key(HOST, OP),
                        envelope.canonical(crafted))
        agent, _local, _clock, calls = make_agent(self.s3, self.root)
        result = agent.process(row2)
        self.assertEqual(result["state"], "done")
        self.assertIs(result["executed"], False)
        self.assertEqual(calls, [])
        self.assertEqual(len(self.s3.objects[slot.claim_key(HOST, OP)]), 1)
        self.assertEqual(
            len(self.s3.objects[slot.receipt_key(HOST, OP)]), 1)

    def test_unavailable_receipt_diag_linked_to_own_delivery_only(self):
        # ALTA-1: a receipt-read block for a foreign delivery
        # (foreign entry present) must not credit THIS delivery
        # with the foreign delivery's durable effect True.
        publish(self.s3, operation())
        agent, _local, _clock, calls = make_agent(self.s3, self.root)
        self.assertEqual(agent.process(delivery(self.s3))["state"],
                         "succeeded")
        self.assertTrue(_local.effect_recorded(OP))
        publish(self.s3, operation(sequence=2, nonce="e" * 64))
        row2 = delivery(self.s3)
        flag = truncate_key_bodies(self.s3, slot.receipt_key(HOST, OP))
        restarted, _local2, _clock2, calls2 = make_agent(
            self.s3, self.root)
        result = restarted.process(row2)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "receipt-unreadable")
        self.assertIs(result["executed"], False)
        self.assertEqual(calls2, [])
        flag["on"] = False

    def test_observe_timeout_seals_blocked_receipt_once(self):
        publish(self.s3, operation())
        calls = []

        def timeout(op):
            calls.append(op)
            raise observe.ObserveBlocked("observe-timeout")

        agent, _, _, _ = make_agent(self.s3, self.root, observe_fn=timeout)
        result = agent.process(delivery(self.s3))
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "observe-timeout")
        stored = receipt.ReceiptStore(self.s3, HOST).read(OP)["row"]
        self.assertEqual(stored["state"], "blocked")
        self.assertIsNone(stored["observation"])
        self.assertEqual(len(calls), 1)

    def test_observe_failure_seals_failed_receipt(self):
        publish(self.s3, operation())
        calls = []

        def failing(op):
            calls.append(op)
            raise observe.ObserveFailed("observe-failed")

        agent, _, _, _ = make_agent(self.s3, self.root, observe_fn=failing)
        result = agent.process(delivery(self.s3))
        self.assertEqual(result["state"], "failed")
        stored = receipt.ReceiptStore(self.s3, HOST).read(OP)["row"]
        self.assertEqual(stored["state"], "failed")
        self.assertEqual(stored["reason"], "observe-failed")
        self.assertEqual(len(calls), 1)

    def test_entry_mark_is_fsynced_before_effect(self):
        publish(self.s3, operation())
        order = []
        real_fsync = os.fsync

        def spy_fsync(fd):
            order.append("file-fsync")
            return real_fsync(fd)

        def observe_fn(op):
            order.append("effect")
            return stub_observation(op, FakeClock())

        agent, _, _, _ = make_agent(
            self.s3, self.root, fsync=lambda path: order.append("dir-fsync"),
            observe_fn=observe_fn)
        with patch.object(state.os, "fsync", spy_fsync):
            self.assertEqual(agent.process(delivery(self.s3))["state"], "succeeded")
        effect = order.index("effect")
        self.assertIn("file-fsync", order[:effect])
        self.assertIn("dir-fsync", order[:effect])

    def test_crash_after_mark_never_reexecutes(self):
        publish(self.s3, operation())
        row = delivery(self.s3)
        calls = []

        def crash(op):
            calls.append(op)
            raise SystemExit("simulated crash")

        agent, _, _, _ = make_agent(self.s3, self.root, observe_fn=crash)
        with self.assertRaises(SystemExit):
            agent.process(row)
        # Simulate the high-water write having been lost but the entry mark durable.
        (self.root / "high-water.json").unlink()
        restarted, _, _, more = make_agent(self.s3, self.root)
        result = restarted.process(row)
        # ALTA-2: the pre-effect pending mark was durable before the
        # crash, so the restart cannot prove the effect did not run:
        # pending/reconciliation with executed=None and no sealed
        # receipt -- never a False-sealed entry-already-consumed.
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"],
                         "receipt-reconciliation-required")
        self.assertIsNone(result["executed"])
        self.assertIsNone(result["receipt"])
        self.assertEqual(len(calls) + len(more), 1)

    def test_receipt_lost_ack_dedupes_without_retry(self):
        publish(self.s3, operation())

        def observe_fn(op):
            self.s3.fail_after_put = 1  # only the next put (the receipt) is lost
            return stub_observation(op, FakeClock())

        agent, _, _, _ = make_agent(self.s3, self.root, observe_fn=observe_fn)
        result = agent.process(delivery(self.s3))
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(result["receipt"]["state"], "duplicate")
        versions = self.s3.objects[slot.receipt_key(HOST, OP)]
        self.assertEqual(len(versions), 1)
        receipt_puts = [row for row in self.s3.puts
                        if row["Key"] == slot.receipt_key(HOST, OP)]
        self.assertEqual(len(receipt_puts), 1)


    def test_unreadable_high_water_blocks_without_executing(self):
        # N1(b): EACCES reading high-water is blocked/local-state-invalid,
        # never a raw PermissionError escaping process().
        publish(self.s3, operation())
        agent, _, _, calls = make_agent(self.s3, self.root)
        real_open = os.open

        def denied(path, *args, **kwargs):
            if str(path).endswith("high-water.json"):
                raise PermissionError("simulated EACCES")
            return real_open(path, *args, **kwargs)

        with patch.object(state.os, "open", denied):
            result = agent.process(delivery(self.s3))
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "local-state-invalid")
        self.assertEqual(calls, [])
        self.assertNotIn(slot.claim_key(HOST, OP), self.s3.objects)

    def test_unopenable_lock_blocks_without_executing(self):
        publish(self.s3, operation())

        class DeniedLocks:
            def factory(self, path):
                raise PermissionError("simulated EACCES")

        agent, _, _, calls = make_agent(self.s3, self.root, locks=DeniedLocks())
        result = agent.process(delivery(self.s3))
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "local-state-invalid")
        self.assertEqual(calls, [])
        self.assertNotIn(slot.claim_key(HOST, OP), self.s3.objects)


class BodyTimeoutReceipt403ReconciliationTests(unittest.TestCase):
    """Sol re-dictamen: body transport timeouts, receipt 403 absence,
    and receipt reconciliation after ambiguous ACKs."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.s3 = FakeS3()

    def _flaky_body(self, failures):
        """Wrap get_object so Body.read() for keyed objects times out
        while ``failures[key] > 0`` (shared countdown, then recovers)."""
        original = self.s3.get_object

        def flaky_get(**kwargs):
            obj = original(**kwargs)
            key = kwargs.get("Key")
            if key not in failures:
                return obj
            data = obj["Body"].read()
            obj = dict(obj)

            class FlakyBody:
                def __init__(self):
                    self._buf = io.BytesIO(data)
                    self.closed = False

                def read(self, size=-1):
                    if failures.get(key, 0) > 0:
                        failures[key] -= 1
                        raise TimeoutError("body-read-timeout")
                    return self._buf.read(size)

                def close(self):
                    self.closed = True

            obj["Body"] = FlakyBody()
            return obj

        self.s3.get_object = flaky_get
        return failures

    def test_slot_body_timeout_unavailable_not_invalid_then_once(self):
        publish(self.s3, operation())
        agent, local, _clock, calls = make_agent(self.s3, self.root)
        failures = self._flaky_body({slot.slot_key(HOST): 1})
        with self.assertRaises(slot.SlotUnavailable):
            slot.SlotReader(self.s3, HOST).read()
        failures[slot.slot_key(HOST)] = 1
        outcome = slot.poll_once(agent.slot)
        self.assertEqual(outcome["state"], "unavailable")
        self.assertEqual(list((self.root / "quarantine").iterdir()), [])
        failures[slot.slot_key(HOST)] = 0
        result = agent.process(delivery(self.s3))
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(self.s3.objects[slot.claim_key(HOST, OP)]), 1)

    def test_slot_reread_body_timeout_under_guard_recovers_once(self):
        publish(self.s3, operation())
        agent, local, _clock, calls = make_agent(self.s3, self.root)
        row = delivery(self.s3)
        failures = self._flaky_body({slot.slot_key(HOST): 0})
        failures[slot.slot_key(HOST)] = 1
        result = agent.process(row)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "slot-unavailable")
        self.assertIs(result["executed"], False)
        self.assertEqual(calls, [])
        self.assertNotIn(slot.claim_key(HOST, OP), self.s3.objects)
        self.assertFalse(local.consumed(OP))
        self.assertEqual(list((self.root / "quarantine").iterdir()), [])
        failures[slot.slot_key(HOST)] = 0
        result = agent.process(row)
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(self.s3.objects[slot.claim_key(HOST, OP)]), 1)

    def test_approval_body_timeout_unavailable_then_once(self):
        op = publish(self.s3, operation())
        agent, local, _clock, calls = make_agent(self.s3, self.root)
        failures = self._flaky_body(
            {slot.approval_key(HOST, OP): 1})
        with self.assertRaises(slot.ApprovalUnavailable):
            slot.ApprovalReader(self.s3, HOST).read(op)
        row = delivery(self.s3)
        failures[slot.approval_key(HOST, OP)] = 1
        result = agent.process(row)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "approval-unavailable")
        self.assertEqual(calls, [])
        self.assertNotIn(slot.claim_key(HOST, OP), self.s3.objects)
        self.assertEqual(list((self.root / "quarantine").iterdir()), [])
        failures[slot.approval_key(HOST, OP)] = 0
        result = agent.process(row)
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(len(calls), 1)

    def _receipt_403_when_absent(self):
        original = self.s3.get_object
        receipt_key = slot.receipt_key(HOST, OP)

        def wrapped(**kwargs):
            if kwargs.get("Key") == receipt_key \
                    and receipt_key not in self.s3.objects:
                raise FakeError("AccessDenied")
            return original(**kwargs)

        self.s3.get_object = wrapped

    def test_receipt_read_distinguishes_unavailable_from_invalid(self):
        # MEDIO-8: transport (timeout/EOF) is ReceiptUnavailable;
        # a complete-but-invalid object is ReceiptInvalid carrying
        # the version/digest to quarantine. Both stay ValueErrors.
        publish(self.s3, operation())
        agent, _local, _clock, _calls = make_agent(self.s3, self.root)
        row = delivery(self.s3)
        self.assertEqual(agent.process(row)["state"], "succeeded")
        record = self.s3.objects[slot.receipt_key(HOST, OP)][-1]
        tampered = record["Body"].replace(b"succeeded", b"succXeded")
        record["Body"] = tampered
        with self.assertRaises(receipt.ReceiptInvalid) as caught:
            receipt.ReceiptStore(self.s3, HOST).read(OP)
        self.assertIsInstance(caught.exception, ValueError)
        self.assertEqual(caught.exception.version_id, record["VersionId"])
        self.assertEqual(caught.exception.sha256,
                         hashlib.sha256(tampered).hexdigest())

        class Stub:
            def get_object(self, **kwargs):
                raise TimeoutError("get-timeout")

        with self.assertRaises(receipt.ReceiptUnavailable):
            receipt.ReceiptStore(Stub(), HOST).read(OP)

    def test_invalid_receipt_runtime_quarantines_version_preserving_executed(self):
        publish(self.s3, operation())
        agent, local, _clock, calls = make_agent(self.s3, self.root)
        row = delivery(self.s3)
        self.assertEqual(agent.process(row)["state"], "succeeded")
        record = self.s3.objects[slot.receipt_key(HOST, OP)][-1]
        tampered = record["Body"].replace(b"succeeded", b"succXeded")
        record["Body"] = tampered
        result = agent.process(row)
        self.assertEqual(result["state"], "quarantined")
        self.assertEqual(result["reason"], "invalid-receipt-object")
        self.assertIs(result["executed"], True)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(self.s3.objects[slot.claim_key(HOST, OP)]), 1)
        rows = [json.loads(p.read_text()) for p in
                (self.root / "quarantine").iterdir()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["reason"], "invalid-receipt-object")
        self.assertEqual(rows[0]["version_id"], record["VersionId"])
        self.assertEqual(rows[0]["sha256"],
                         hashlib.sha256(tampered).hexdigest())

    def test_invalid_receipt_without_digest_never_quarantines_terminal(self):
        # ALTA-3: ReceiptInvalid carrying a version but NO complete
        # digest (early object-shape failure: wrong ContentType)
        # must never produce a terminal quarantine -- pending
        # blocked, effect diagnostic preserved, no new claim, no
        # quarantine row, and the gate does not consume the signal.
        publish(self.s3, operation())
        agent, _local, _clock, calls = make_agent(self.s3, self.root)
        row = delivery(self.s3)
        self.assertEqual(agent.process(row)["state"], "succeeded")
        record = self.s3.objects[slot.receipt_key(HOST, OP)][-1]
        record["ContentType"] = "text/plain"
        with self.assertRaises(receipt.ReceiptInvalid) as caught:
            receipt.ReceiptStore(self.s3, HOST).read(OP)
        self.assertEqual(caught.exception.version_id, record["VersionId"])
        self.assertIsNone(caught.exception.sha256)
        result = agent.process(row)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "receipt-unreadable")
        self.assertIs(result["executed"], True)
        self.assertIsNone(result["receipt"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(self.s3.objects[slot.claim_key(HOST, OP)]), 1)
        self.assertEqual(list((self.root / "quarantine").iterdir()), [])
        signal = {"host_id": HOST, "host_epoch": 1, "sequence": 1,
                  "operation_id": OP, "version_id": row.version_id,
                  "etag": row.etag, "sha256": row.sha256}
        self.assertIs(signal_gate.consumes(result, signal), False)

    def test_receipt_excess_body_pending_without_quarantine_digest(self):
        # MEDIA-4 (receipt): a body exceeding its ContentLength is
        # an unaccredited length -- ReceiptUnavailable without a digest,
        # the runtime stays pending (blocked/receipt-unreadable,
        # executed diagnostic preserved) and NO quarantine row is
        # accredited by it. The confirmed-length checksum-invalid
        # case keeps its digest and quarantines (test above).
        publish(self.s3, operation())
        agent, _local, _clock, calls = make_agent(self.s3, self.root)
        row = delivery(self.s3)
        self.assertEqual(agent.process(row)["state"], "succeeded")
        wrap_key_bodies(self.s3, slot.receipt_key(HOST, OP), ExcessBody)
        with self.assertRaises(receipt.ReceiptUnavailable):
            receipt.ReceiptStore(self.s3, HOST).read(OP)
        result = agent.process(row)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "receipt-unreadable")
        self.assertIs(result["executed"], True)
        self.assertIsNone(result["receipt"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(self.s3.objects[slot.claim_key(HOST, OP)]), 1)
        self.assertEqual(list((self.root / "quarantine").iterdir()), [])

    def _signal_for(self, row):
        return {"host_id": HOST, "host_epoch": 1, "sequence": 1,
                "operation_id": OP, "version_id": row.version_id,
                "etag": row.etag, "sha256": row.sha256}

    def test_guarded_reread_invalid_indeterminate_stays_pending(self):
        # ALTA-2: first ready + guarded re-read invalid/discordant
        # (same version with another digest, no identity at all, or
        # an invalid version) proves neither replacement nor
        # processing: pending blocked, NO claim, NO quarantine of
        # the previous delivery, gate keeps the rearm.
        for label, make_exc in (
                ("same-version-other-digest",
                 lambda r: slot.SlotInvalid(
                     "invalid-slot-object", version_id=r.version_id,
                     sha256="b" * 64)),
                ("no-identity",
                 lambda r: slot.SlotInvalid("invalid-slot-object")),
                ("invalid-version",
                 lambda r: slot.SlotInvalid(
                     "invalid-slot-object", version_id="null",
                     sha256=r.sha256))):
            with self.subTest(case=label):
                s3 = FakeS3()
                root = Path(tempfile.mkdtemp())
                publish(s3, operation())
                agent, _local, _clock, calls = make_agent(s3, root)
                row = delivery(s3)
                exc = make_exc(row)

                def read(_exc=exc):
                    raise _exc

                agent.slot.read = read
                result = agent.process(row)
                self.assertEqual(result["state"], "blocked")
                self.assertEqual(result["reason"], "invalid-slot-object")
                self.assertIs(result["executed"], False)
                self.assertIsNone(result["receipt"])
                self.assertEqual(calls, [])
                self.assertNotIn(slot.claim_key(HOST, OP), s3.objects)
                self.assertNotIn(slot.receipt_key(HOST, OP), s3.objects)
                self.assertEqual(list((root / "quarantine").iterdir()), [])
                self.assertIs(signal_gate.consumes(
                    result, self._signal_for(row)), False)

    def test_guarded_reread_different_valid_version_is_replacement(self):
        # ALTA-2: a guarded re-read accrediting a different VALID
        # VersionId proves replacement by THAT read: the outcome
        # carries the effective (new) identity, the gate consumes
        # by proven replacement, and the previous delivery is NOT
        # quarantined as processed. No claim opens.
        publish(self.s3, operation())
        agent, _local, _clock, calls = make_agent(self.s3, self.root)
        row = delivery(self.s3)

        raw = b'{"invalid-slot":true}'
        new = self.s3.put_raw(slot.slot_key(HOST), raw)
        result = agent.process(row)
        self.assertEqual(result["state"], "invalid")
        self.assertEqual(result["version_id"], new["VersionId"])
        self.assertEqual(result["sha256"], envelope.digest(raw))
        self.assertIs(result["quarantined"], False)
        self.assertIs(result["executed"], False)
        self.assertIsNone(result["receipt"])
        self.assertEqual(calls, [])
        self.assertNotIn(slot.claim_key(HOST, OP), self.s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, OP), self.s3.objects)
        self.assertEqual(list((self.root / "quarantine").iterdir()), [])
        self.assertIs(signal_gate.consumes(
            result, self._signal_for(row)), True)

    def test_guarded_reread_unaccredited_length_stays_pending(self):
        # MEDIA-4 (guarded): an excess/length-discordant guarded
        # re-read -- real ExcessBody over the slot key, or a
        # SlotInvalid naming a DISTINCT valid version with
        # sha256=None (length never accredited) -- is PENDING
        # before any replacement evaluation: blocked, no claim, no
        # quarantine of the previous delivery, gate keeps rearm.
        # (The accredited distinct-version case above still proves
        # replacement.)
        for label in ("excess-body", "invalid-no-digest"):
            with self.subTest(case=label):
                s3 = FakeS3()
                root = Path(tempfile.mkdtemp())
                publish(s3, operation())
                agent, _local, _clock, calls = make_agent(s3, root)
                row = delivery(s3)
                if label == "excess-body":
                    wrap_key_bodies(s3, slot.slot_key(HOST), ExcessBody)
                else:
                    def read():
                        raise slot.SlotInvalid(
                            "invalid-slot-integrity",
                            version_id="slot-v9", sha256=None)

                    agent.slot.read = read
                result = agent.process(row)
                self.assertEqual(result["state"], "blocked")
                if label == "excess-body":
                    self.assertEqual(result["reason"], "slot-unavailable")
                else:
                    self.assertEqual(result["reason"],
                                     "invalid-slot-integrity")
                self.assertIs(result["executed"], False)
                self.assertIsNone(result["receipt"])
                self.assertEqual(calls, [])
                self.assertNotIn(slot.claim_key(HOST, OP), s3.objects)
                self.assertNotIn(slot.receipt_key(HOST, OP), s3.objects)
                self.assertEqual(list((root / "quarantine").iterdir()), [])
                self.assertIs(signal_gate.consumes(
                    result, self._signal_for(row)), False)

    def test_guarded_reread_replacement_without_digest_stays_pending(self):
        # MEDIA-3 (guarded): replacement-accrediting effective
        # reads (idle, a valid new delivery) prove replacement
        # ONLY with an accredited 64-hex digest AND a different
        # valid version. An absent/invalid digest on a distinct
        # valid version is pending BEFORE any replacement
        # evaluation: blocked, no claim, no quarantine, gate
        # keeps the rearm. (Complete replacements are covered by
        # test_old_delivery_after_slot_moved_is_stale /
        # test_guarded_reread_different_valid_version_is_replacement.)
        def fresh_idle(row, sha256):
            return {"state": "idle", "version_id": "slot-v9",
                    "etag": '"%s"' % ("f" * 32), "sha256": sha256,
                    "host_epoch": 1, "sequence": 9}

        def fresh_delivery(row, sha256):
            return slot.Delivery(
                operation=dict(row.operation, operation_id="d" * 64),
                version_id="slot-v9", etag='"%s"' % ("f" * 32),
                sha256=sha256)

        cases = [
            ("idle-no-digest", lambda r: fresh_idle(r, None)),
            ("idle-bad-digest", lambda r: fresh_idle(r, "z" * 64)),
            ("idle-short-digest", lambda r: fresh_idle(r, "abc")),
            ("replaced-no-digest", lambda r: fresh_delivery(r, None)),
            ("replaced-bad-digest", lambda r: fresh_delivery(r, "z" * 64)),
        ]
        for label, make_fresh in cases:
            with self.subTest(case=label):
                s3 = FakeS3()
                root = Path(tempfile.mkdtemp())
                publish(s3, operation())
                agent, _local, _clock, calls = make_agent(s3, root)
                row = delivery(s3)
                fresh = make_fresh(row)
                agent.slot.read = lambda _f=fresh: _f
                result = agent.process(row)
                self.assertEqual(result["state"], "blocked")
                self.assertIs(result["executed"], False)
                self.assertIsNone(result["receipt"])
                self.assertEqual(calls, [])
                self.assertNotIn(slot.claim_key(HOST, OP), s3.objects)
                self.assertNotIn(slot.receipt_key(HOST, OP), s3.objects)
                self.assertEqual(
                    list((root / "quarantine").iterdir()), [])
                self.assertIs(signal_gate.consumes(
                    result, self._signal_for(row)), False)
                # The fabricated outcomes themselves also keep the
                # rearm at the gate (no accredited digest).
                self.assertIs(signal_gate.consumes(
                    {"state": "idle", "version_id": "slot-v9",
                     "sha256": fresh["sha256"]
                     if type(fresh) is dict else fresh.sha256},
                    self._signal_for(row)), False)

    def test_guarded_reread_exact_pair_processing_needs_quarantine(self):
        # ALTA-2: an invalid guarded re-read naming the EXACT
        # version+digest pair is processing ONLY with a confirmed
        # quarantine of that pair (gate consumes via invalid +
        # quarantined); if the quarantine cannot be confirmed the
        # outcome stays pending and the gate keeps the rearm.
        publish(self.s3, operation())
        agent, _local, _clock, calls = make_agent(self.s3, self.root)
        row = delivery(self.s3)

        self.s3.objects[slot.slot_key(HOST)][-1]["ChecksumSHA256"] = "invalid"
        result = agent.process(row)
        self.assertEqual(result["state"], "invalid")
        self.assertIs(result["quarantined"], True)
        self.assertEqual(result["version_id"], row.version_id)
        self.assertEqual(result["sha256"], row.sha256)
        rows = [json.loads(p.read_text())
                for p in (self.root / "quarantine").iterdir()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            (rows[0]["object_class"], rows[0]["version_id"],
             rows[0]["sha256"]),
            ("slot", row.version_id, row.sha256))
        self.assertEqual(calls, [])
        self.assertNotIn(slot.claim_key(HOST, OP), self.s3.objects)
        self.assertIs(signal_gate.consumes(
            result, self._signal_for(row)), True)
        # Same exact pair, quarantine unconfirmable: pending.
        s3 = FakeS3()
        root = Path(tempfile.mkdtemp())
        publish(s3, operation())
        agent2, local2, _c2, calls2 = make_agent(s3, root)
        row2 = delivery(s3)

        def no_quarantine(*args, **kwargs):
            raise state.StateInvalid("quarantine-unavailable")

        s3.objects[slot.slot_key(HOST)][-1]["ChecksumSHA256"] = "invalid"
        local2.quarantine = no_quarantine
        pending = agent2.process(row2)
        self.assertEqual(pending["state"], "blocked")
        self.assertIsNone(pending["receipt"])
        self.assertEqual(calls2, [])
        self.assertNotIn(slot.claim_key(HOST, OP), s3.objects)
        self.assertEqual(list((root / "quarantine").iterdir()), [])
        self.assertIs(signal_gate.consumes(
            pending, self._signal_for(row2)), False)

    def test_short_receipt_body_runtime_stays_pending(self):
        publish(self.s3, operation())
        agent, _local, _clock, calls = make_agent(self.s3, self.root)
        row = delivery(self.s3)
        self.assertEqual(agent.process(row)["state"], "succeeded")
        flag = truncate_key_bodies(self.s3, slot.receipt_key(HOST, OP))
        result = agent.process(row)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "receipt-unreadable")
        self.assertIs(result["executed"], True)
        self.assertEqual(list((self.root / "quarantine").iterdir()), [])
        flag["on"] = False
        self.assertEqual(agent.process(row)["state"], "done")
        self.assertEqual(len(calls), 1)

    def test_receipt_403_absence_distinguished_from_timeout(self):
        class Stub:
            def __init__(self, exc):
                self.exc = exc

            def get_object(self, **kwargs):
                raise self.exc

        absent = receipt.ReceiptStore(
            Stub(FakeError("AccessDenied")), HOST).read(OP)
        self.assertEqual(absent, {"row": None, "version_id": None,
                                  "sha256": None,
                                  "absent_access_denied": True})
        definite = receipt.ReceiptStore(
            Stub(FakeError("NoSuchKey")), HOST).read(OP)
        self.assertIsNone(definite)
        with self.assertRaises(ValueError) as caught:
            receipt.ReceiptStore(
                Stub(TimeoutError("get-timeout")), HOST).read(OP)
        self.assertEqual(str(caught.exception), "receipt-read-unavailable")

    def test_receipt_403_absence_proceeds_only_via_confirmed_claim(self):
        publish(self.s3, operation())
        agent, _local, _clock, calls = make_agent(self.s3, self.root)
        self._receipt_403_when_absent()
        result = agent.process(delivery(self.s3))
        self.assertEqual(result["state"], "succeeded")
        self.assertIs(result["executed"], True)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(self.s3.objects[slot.claim_key(HOST, OP)]), 1)
        self.assertEqual(
            len(self.s3.objects[slot.receipt_key(HOST, OP)]), 1)
        # A claim conflict under the same 403 absence transfers no
        # authority: blocked, never executed.
        s3b = FakeS3()
        publish(s3b, operation())
        s3b.put_raw(slot.claim_key(HOST, OP), b"{}")
        agent_b, _lb, _cb, calls_b = make_agent(
            s3b, Path(tempfile.mkdtemp()))
        original = s3b.get_object

        def wrapped_b(**kwargs):
            if kwargs.get("Key") == slot.receipt_key(HOST, OP) \
                    and slot.receipt_key(HOST, OP) not in s3b.objects:
                raise FakeError("AccessDenied")
            return original(**kwargs)

        s3b.get_object = wrapped_b
        result_b = agent_b.process(delivery(s3b))
        self.assertEqual(result_b["state"], "blocked")
        self.assertEqual(result_b["reason"], "claim-not-owned")
        self.assertEqual(calls_b, [])

    def _ambiguous_receipt_ack(self, *, materialized):
        """First process(): effect runs, receipt ACK is lost and the
        publish-internal readback also fails."""
        publish(self.s3, operation())

        failing_reads = {"receipt": 1, "enabled": False}
        effect_calls = []

        def observe_fn(op):
            effect_calls.append(op)
            if materialized:
                self.s3.fail_after_put = 1
            else:
                self.s3.fail_before_put = 1
            # Only reads from the receipt publish onwards fail: the
            # pre-claim receipt read must see the definite absence.
            failing_reads["enabled"] = True
            return stub_observation(op, FakeClock())

        agent, local, clock, calls = make_agent(
            self.s3, self.root, observe_fn=observe_fn)
        original_get = self.s3.get_object

        def flaky_get(**kwargs):
            if failing_reads["enabled"] \
                    and kwargs.get("Key") == slot.receipt_key(HOST, OP) \
                    and failing_reads["receipt"] > 0:
                failing_reads["receipt"] -= 1
                raise TimeoutError("receipt-read-timeout")
            return original_get(**kwargs)

        self.s3.get_object = flaky_get
        row = delivery(self.s3)
        first = agent.process(row)
        return agent, local, clock, effect_calls, row, first, failing_reads

    def test_ambiguous_receipt_ack_reread_failure_keeps_executed(self):
        agent, local, _clock, calls, row, first, failing = (
            self._ambiguous_receipt_ack(materialized=True))
        self.assertEqual(first["state"], "blocked")
        self.assertEqual(first["reason"], "receipt-reconciliation-required")
        self.assertIs(first["executed"], True)
        self.assertEqual(len(calls), 1)
        self.assertTrue(local.effect_recorded(OP))
        # Retry while the receipt read still fails: executed=True is
        # preserved from the durable effect mark, never reset.
        failing["receipt"] = 1
        retry = agent.process(row)
        self.assertEqual(retry["state"], "blocked")
        self.assertEqual(retry["reason"], "receipt-unreadable")
        self.assertIs(retry["executed"], True)
        self.assertEqual(len(calls), 1)
        # Recovery in-window: existing receipt reconciles to done,
        # still exactly one claim and one effect.
        recovered = agent.process(row)
        self.assertEqual(recovered["state"], "done")
        self.assertIs(recovered["executed"], True)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(self.s3.objects[slot.claim_key(HOST, OP)]), 1)
        self.assertEqual(
            len(self.s3.objects[slot.receipt_key(HOST, OP)]), 1)

    def test_recovery_after_claim_before_with_receipt_no_reexecute(self):
        agent, _local, clock, calls, row, first, _failing = (
            self._ambiguous_receipt_ack(materialized=True))
        self.assertIs(first["executed"], True)
        clock.advance(16 * 60)  # past claim_before (15 min window)
        recovered = agent.process(row)
        self.assertEqual(recovered["state"], "done")
        self.assertIs(recovered["executed"], True)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(self.s3.objects[slot.claim_key(HOST, OP)]), 1)

    def test_recovery_after_claim_before_without_receipt_reconciles(self):
        agent, local, clock, calls, row, first, _failing = (
            self._ambiguous_receipt_ack(materialized=False))
        self.assertEqual(first["reason"], "receipt-reconciliation-required")
        self.assertIs(first["executed"], True)
        self.assertNotIn(slot.receipt_key(HOST, OP), self.s3.objects)
        clock.advance(16 * 60)  # past claim_before
        recovered = agent.process(row)
        # Reconciled first, not consumed as operation-expired: a
        # diagnostic entry-already-consumed receipt is published and
        # executed=True survives -- no 1-effect/0-receipt silence.
        self.assertEqual(recovered["state"], "blocked")
        self.assertEqual(recovered["reason"], "entry-already-consumed")
        self.assertIs(recovered["executed"], True)
        self.assertIsNotNone(recovered["receipt"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(self.s3.objects[slot.claim_key(HOST, OP)]), 1)
        stored = receipt.ReceiptStore(self.s3, HOST).read(OP)["row"]
        self.assertEqual(stored["reason"], "entry-already-consumed")
        self.assertEqual(list((self.root / "quarantine").iterdir()), [])


class SharedStateTwoUidTests(unittest.TestCase):
    """N1(c)/§3.7: shared root<->agent state with two real UIDs.

    Root mode processes observe->stage->observe exactly once each while
    delivering custody to the second UID; a real child process running as
    that UID reopens LocalState, reads high-water/marks and takes the
    guard after every phase. Requires euid 0 on Linux (WSL root or the
    sandbox); skipped honestly everywhere else.
    """

    @unittest.skipUnless(os.name == "posix", "two-UID shared state is POSIX-only")
    def test_root_stage_shared_state_two_uids_observe_stage_observe(self):
        if os.geteuid() != 0:
            self.skipTest("requires euid 0 (two real UIDs); run as root in "
                          "WSL/sandbox, honest skip elsewhere")
        import pwd
        try:
            agent_info = pwd.getpwnam("bakata-executor")
        except KeyError:
            try:
                agent_info = pwd.getpwnam("bakata-agent")
            except KeyError:
                agent_info = pwd.getpwnam("nobody")
        agent_uid, agent_gid = agent_info.pw_uid, agent_info.pw_gid
        base = Path(tempfile.mkdtemp())
        os.chmod(base, 0o755)
        self.addCleanup(shutil.rmtree, base, True)
        # Provision exactly like runbook §2.3: agent-owned dirs + lock 0600.
        state_root = base / "state"
        state_root.mkdir()
        for directory in (state_root, state_root / "claims",
                          state_root / "consumed", state_root / "quarantine"):
            directory.mkdir(exist_ok=True)
            os.chown(directory, agent_uid, agent_gid)
            os.chmod(directory, 0o700)
        lock_path = state_root / "lock"
        lock_path.touch()
        os.chown(lock_path, agent_uid, agent_gid)
        os.chmod(lock_path, 0o600)
        # Agent-readable copy of the agent code for the second-UID child.
        code_dir = base / "code"
        shutil.copytree(AGENT_DIR, code_dir,
                        ignore=shutil.ignore_patterns("__pycache__"))
        for directory, _, files in os.walk(code_dir):
            os.chmod(directory, 0o755)
            for name in files:
                os.chmod(Path(directory) / name, 0o644)
        child_code = (
            "import json, sys\n"
            "sys.path.insert(0, sys.argv[2])\n"
            "import host_agent_state as st\n"
            "try:\n"
            "    local = st.LocalState(sys.argv[1])\n"
            "    with local.guard():\n"
            "        hw = local.high_water()\n"
            "        marks = [local.read_consumed(op)['operation_id']\n"
            "                 for op in sys.argv[3:]]\n"
            "except st.StateError as exc:\n"
            "    print(json.dumps({'error': str(exc)})); sys.exit(3)\n"
            "print(json.dumps({'high_water': hw, 'marks': marks}))\n")

        def read_as_agent(op_ids):
            def demote():
                os.setgroups([])
                os.setgid(agent_gid)
                os.setuid(agent_uid)
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
            result = subprocess.run(
                [sys.executable, "-c", child_code, str(state_root),
                 str(code_dir), *op_ids],
                capture_output=True, text=True, env=env, cwd=str(base),
                preexec_fn=demote)
            return result

        def assert_readable_as_agent(expected_hw, op_ids):
            result = read_as_agent(op_ids)
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["high_water"],
                             None if expected_hw is None else list(expected_hw))
            self.assertEqual(payload["marks"], list(op_ids))

        def assert_owned(path):
            info = os.stat(path)
            self.assertEqual((info.st_uid, info.st_gid),
                             (agent_uid, agent_gid), str(path))

        harness = StageHarness(self)
        s3 = harness.s3
        first = "1" * 64
        seq1 = operation(sequence=1, operation_id=first)
        publish(s3, seq1)
        agent1, _, _, calls1 = make_agent(
            s3, state_root, delivery_uid=agent_uid, delivery_gid=agent_gid)
        self.assertEqual(agent1.process(delivery(s3))["state"], "succeeded")
        self.assertEqual(len(calls1), 1)
        for path in (state_root / "high-water.json", lock_path,
                     state_root / "claims" / (first + ".json"),
                     state_root / "consumed" / (first + ".json")):
            assert_owned(path)
        self.assertEqual(stat.S_IMODE(os.stat(lock_path).st_mode), 0o600)
        assert_readable_as_agent((1, 1), [first])
        # Stage root (seq 2): the operation that stranded custody pre-N1.
        harness.publish(params={"operation_id": "2" * 64})
        publish(s3, operation(kind="release.stage", parameters=harness.params,
                              operation_id="2" * 64, sequence=2))
        stage_agent, _, _, stage_calls = make_agent(
            s3, state_root, delivery_uid=agent_uid, delivery_gid=agent_gid,
            stage_executor=harness.executor(), stage_only=True)
        self.assertEqual(stage_agent.process(delivery(s3))["state"], "succeeded")
        self.assertEqual(stage_calls, [])
        self.assertEqual(len([p for p in harness.releases.iterdir()
                              if p.name.startswith(SHA + "-")]), 1)
        for path in (state_root / "high-water.json",
                     state_root / "claims" / ("2" * 64 + ".json"),
                     state_root / "consumed" / ("2" * 64 + ".json")):
            assert_owned(path)
        assert_readable_as_agent((1, 2), [first, "2" * 64])
        # Observe again as the agent owner would (seq 3), exactly once.
        publish(s3, operation(sequence=3, operation_id="3" * 64))
        agent3, local3, _, calls3 = make_agent(
            s3, state_root, delivery_uid=agent_uid, delivery_gid=agent_gid)
        self.assertEqual(agent3.process(delivery(s3))["state"], "succeeded")
        self.assertEqual(len(calls3), 1)
        self.assertEqual(local3.high_water(), (1, 3))
        assert_owned(state_root / "high-water.json")
        assert_readable_as_agent((1, 3), [first, "2" * 64, "3" * 64])
        # Negative: truly unreadable high-water for the agent UID maps to
        # StateInvalid (child exit 3), never a raw PermissionError/crash.
        os.chmod(state_root / "high-water.json", 0o000)
        try:
            denied = read_as_agent(["3" * 64])
        finally:
            os.chmod(state_root / "high-water.json", 0o600)
        self.assertEqual(denied.returncode, 3, denied.stderr)
        self.assertIn("local-state-invalid", denied.stdout)


class ObserveProfileTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.status = self.root / "status"
        self.status.mkdir()

    def _write(self, name, row):
        (self.status / name).write_text(json.dumps(row))

    def _health(self, **overrides):
        row = {
            "schema": observe.HEALTH_SCHEMA, "captured": NOW.isoformat(),
            "cpu_pct": 10,
            "memory": {"total_mb": 100, "available_mb": 80, "used_pct": 20},
            "root_disk": {"used_pct": 30, "avail_gb": 5},
            "backup": {"latest": "backup-20261216T083000Z", "age_hours": 3},
            "certificate": {"domain": "bakata.store", "days_left": 30},
            "services": {"nginx": "active", "docker": "active",
                         "containerd": "active", "ssm_agent": "active",
                         "wp_proxy": "active", "wp_proxy_permanent": "enabled"},
            "wordpress": {"http_code": 200, "latency_ms": 5, "state": "healthy"},
            "mariadb": {"healthy": True},
        }
        row.update(overrides)
        return row

    def _evidence(self, **overrides):
        row = {
            "schema": observe.HOST_EVIDENCE_SCHEMA, "captured": NOW.isoformat(),
            "production": {"commit": "a" * 40, "tracked": "unknown",
                           "mounts": "verified", "release_marker": "clear",
                           "wordpress": "healthy", "database": "healthy",
                           "resources": {}},
        }
        row.update(overrides)
        return row

    def test_host_health_is_a_closed_aggregate(self):
        self._write("current.json", self._health())
        self._write("host-evidence.json", self._evidence())
        row = observe.host_health(observe.ObservePaths(status_root=self.status))
        self.assertEqual(row["profile"], "host-health")
        self.assertEqual(row["wordpress"], "healthy")
        self.assertEqual(row["release"]["commit"], "a" * 40)
        text = json.dumps(row)
        for leaked in ("hostname", "private_ip", "running", "load"):
            self.assertNotIn(leaked, text)
        self.assertEqual(len(row["source_sha256"]), 2)

    def test_host_health_rejects_missing_or_foreign_evidence(self):
        with self.assertRaises(observe.ObserveBlocked):
            observe.host_health(observe.ObservePaths(status_root=self.status))
        self._write("current.json", self._health())
        self._write("host-evidence.json", self._evidence(schema="other"))
        with self.assertRaises(observe.ObserveBlocked):
            observe.host_health(observe.ObservePaths(status_root=self.status))
        self._write("current.json", self._health(wordpress={"state": "maybe"}))
        self._write("host-evidence.json", self._evidence())
        with self.assertRaises(observe.ObserveBlocked):
            observe.host_health(observe.ObservePaths(status_root=self.status))

    def test_release_state_reuses_the_fixed_script_and_parses_like_ssm(self):
        target = "/srv/bakata/releases/" + "a" * 40 + "-abc123"
        previous = "/srv/bakata/releases/" + "b" * 40 + "-prev"
        stdout = "\n".join([
            "current_target=" + target,
            "runtime_manifest_sha256=" + "e" * 64,
            "journal_state=succeeded",
            "journal_target=" + target,
            "journal_previous=" + previous,
        ]) + "\n"
        seen = []

        def runner(script):
            seen.append(script)
            return stdout

        row = observe.release_state(runner)
        self.assertEqual(seen, [ssm.build_observe_script()])
        parsed = ssm._parse_observe_output(stdout, (), (), "cmd", "mi-x",
                                           "production")
        for key in ("current_target", "current_sha", "runtime_manifest_sha256",
                    "journal"):
            self.assertEqual(row[key], parsed[key])

    def test_release_state_invalid_output_and_timeout(self):
        with self.assertRaises(observe.ObserveFailed):
            observe.release_state(lambda script: "current_target=/etc/passwd\n")
        with self.assertRaises(observe.ObserveBlocked):
            observe.release_state(lambda script: (_ for _ in ()).throw(
                observe.ObserveBlocked("observe-timeout")))
        with self.assertRaises(observe.ObserveBlocked):
            observe.run_fixed_script(
                "true", run=lambda *a, **k: (_ for _ in ()).throw(
                    __import__("subprocess").TimeoutExpired("bash", 60)))

    def test_backup_status_reuses_backup_status(self):
        with self.assertRaises(observe.ObserveBlocked):
            observe.execute(operation(profile="backup-status"),
                            observe.ObservePaths(backup_evidence_root=None))
        empty = self.root / "backup"
        empty.mkdir()
        row = observe.execute(
            operation(profile="backup-status"),
            observe.ObservePaths(backup_evidence_root=empty), now=NOW)
        self.assertEqual(row["schema"], observe.OBSERVATION_SCHEMA)
        self.assertEqual(row["status"], "blocked")
        self.assertEqual(row["error_code"], "invalid-evidence")

    def test_declared_profiles_stop(self):
        for profile in catalog.DECLARED_OBSERVE_PROFILES:
            with self.assertRaises(observe.ObserveBlocked):
                observe.execute(operation(profile=profile),
                                observe.ObservePaths(status_root=self.status))


class StageEnvelopeTests(unittest.TestCase):
    def test_stage_parameters_are_closed_pins(self):
        params = stage_parameters()
        row = operation(kind="release.stage", parameters=params)
        self.assertEqual(envelope.parse_operation(envelope.canonical(row)), row)
        self.assertTrue(catalog.operation_supported(catalog.RELEASE_STAGE))
        self.assertTrue(catalog.operation_supported(catalog.RELEASE_INSTALL))
        for mutate in (
                dict(params, path="/srv/bakata/releases"),
                dict(params, bucket=slot.BUCKET),
                dict(params, command="rm -rf /"),
                dict(params, sha="A" * 40),
                dict(params, sha="1" * 39),
                dict(params, composite_version="null"),
                dict(params, composite_version="has space"),
                dict(params, ci_run_id=True),
                dict(params, bpr_run_attempt=0),
                dict(params, composite_bytes=10 ** 17),
                dict(params, manifest_digest="4" * 63),):
            with self.assertRaises(envelope.Invalid):
                envelope.parse_operation(envelope.canonical(
                    operation(kind="release.stage", parameters=mutate)))
        missing = dict(params)
        missing.pop("correlation_id")
        with self.assertRaises(envelope.Invalid):
            envelope.parse_operation(envelope.canonical(
                operation(kind="release.stage", parameters=missing)))

    def test_parameter_operation_id_must_match_envelope(self):
        params = stage_parameters(operation_id=OTHER_OP)
        with self.assertRaises(envelope.Invalid):
            envelope.parse_operation(envelope.canonical(
                operation(kind="release.stage", parameters=params,
                          operation_id=OP)))

    def test_stage_approval_binds_the_exact_pins(self):
        row = operation(kind="release.stage", parameters=stage_parameters())
        self.assertEqual(envelope.parse_approval(
            envelope.canonical(approval_for(row)), row)["type"], "release.stage")
        with self.assertRaises(envelope.Invalid):
            envelope.parse_approval(envelope.canonical(
                dict(approval_for(row), parameters_sha256="0" * 64)), row)


class StageHarnessTests(unittest.TestCase):
    def setUp(self):
        self.h = StageHarness(self)

    def run_stage(self, executor=None):
        if self.h.params is None:
            self.h.publish()
        return (executor or self.h.executor()).run(self.h.operation())

    def assert_blocked(self, reason, executor=None):
        with self.assertRaises(stage.StageBlocked) as caught:
            self.run_stage(executor)
        self.assertEqual(caught.exception.reason, reason)
        self.assertEqual([p for p in self.h.releases.iterdir()
                          if p.name.startswith(".incoming")], [])

    def test_success_promotes_exactly_one_immutable_release(self):
        result = self.run_stage()
        final = self.h.releases / result.release_name
        self.assertTrue(final.is_dir())
        self.assertEqual(result.release_name, SHA + "-" + self.h.params["manifest_digest"])
        self.assertEqual(result.release_digest, self.h.params["manifest_digest"])
        self.assertEqual(result.accreditation["schema"],
                         stage.ACCREDITATION_SCHEMA)
        self.assertIs(result.accreditation["deployment_verified"], False)
        self.assertIs(result.accreditation["execution_authorized"], False)
        self.assertEqual(result.accreditation["migration_policy"]["policy"],
                         "no-data-change")
        self.assertEqual(result.accreditation["predecessor"]["release_name"],
                         self.h.previous.name)
        self.assertEqual(sorted(p.name for p in self.h.releases.iterdir()
                                if p.name.startswith(SHA + "-")),
                         [result.release_name])
        self.assertEqual([p for p in self.h.releases.iterdir()
                          if p.name.startswith(".incoming")], [])
        self.assertEqual(self.h.s3.gets[-1]["Key"], slot.artifact_key(
            HOST, self.h.params["composite_digest"]))
        self.assertEqual(self.h.s3.gets[-1]["VersionId"],
                         self.h.params["composite_version"])
        self.assertEqual(self.h.s3.gets[-1]["ExpectedBucketOwner"], slot.ACCOUNT)
        self.assertEqual(self.h.s3.gets[-1]["ChecksumMode"], "ENABLED")
        # M1: the accreditation pins the shared operations custody taken
        # under the lock during promotion.
        operations = result.accreditation["operations"]
        self.assertIs(operations["lock_held"], True)
        self.assertEqual(operations["lock_path"], str(self.h.ops_lock_path))
        self.assertEqual(operations["journal_path"], str(self.h.journal))
        self.assertEqual(operations["journal_state"], "absent")
        self.assertEqual(operations["activation_path"], str(self.h.activation))
        self.assertEqual(operations["activation_state"], "pending")
        self.assertEqual(operations["backup"]["directory"],
                         "backup-20261216T110000Z")
        self.assertEqual(operations["backup"]["database_sha256"], "f" * 64)
        self.assertEqual(operations["backup"]["wordpress_sha256"], "e" * 64)
        self.assertEqual(operations["releases_root"], str(self.h.releases))
        self.assertEqual(self.h.lock_events, ["acquired", "released"])
        # The final release verification ran while the lock was held.
        self.assertIn(True, self.h.verifier_lock_states)

    def test_existing_identical_release_is_reused_without_rename(self):
        self.h.publish()
        executor = self.h.executor()
        first = executor.run(self.h.operation())
        with patch.object(Path, "rename", side_effect=AssertionError("renamed")):
            second = executor.run(self.h.operation())
        self.assertEqual(first.release_name, second.release_name)
        self.assertEqual(len([p for p in self.h.releases.iterdir()
                              if p.name.startswith(SHA + "-")]), 1)

    def test_artifact_absent(self):
        self.h.publish()
        self.h.s3.objects.clear()
        self.assert_blocked("artifact-unavailable")

    def test_artifact_short_eof_is_unavailable_not_integrity(self):
        self.h.publish()
        flag = truncate_key_bodies(
            self.h.s3, slot.artifact_key(HOST,
                                        self.h.params["composite_digest"]))
        with self.assertRaises(stage.StageUnavailable) as caught:
            self.h.executor().run(self.h.operation())
        self.assertEqual(caught.exception.reason, "artifact-unavailable")
        self.assertEqual([p for p in self.h.releases.iterdir()
                          if p.name.startswith(".incoming")], [])
        flag["on"] = False
        self.assertTrue(self.h.executor().run(self.h.operation()).release_name)

    def test_artifact_body_read_timeout_is_unavailable(self):
        self.h.publish()
        key = slot.artifact_key(HOST, self.h.params["composite_digest"])
        original = self.h.s3.get_object

        def flaky(**kwargs):
            obj = original(**kwargs)
            if kwargs.get("Key") == key:
                obj = dict(obj)

                class BoomBody:
                    def read(self, size=-1):
                        raise TimeoutError("artifact-body-timeout")

                    def close(self):
                        pass

                obj["Body"] = BoomBody()
            return obj

        self.h.s3.get_object = flaky
        with self.assertRaises(stage.StageUnavailable) as caught:
            self.h.executor().run(self.h.operation())
        self.assertEqual(caught.exception.reason, "artifact-unavailable")

    def test_artifact_integrity_and_byte_pins_diverge(self):
        self.h.publish()
        key = slot.artifact_key(HOST, self.h.params["composite_digest"])
        self.h.s3.objects[key][-1]["ChecksumSHA256"] = "AAAA"
        self.assert_blocked("artifact-integrity-mismatch")
        self.h = StageHarness(self)
        self.h.publish()
        self.h.params["composite_bytes"] += 1
        self.assert_blocked("artifact-size-mismatch")

    def test_artifact_metadata_is_enforced(self):
        self.h.publish()
        key = slot.artifact_key(HOST, self.h.params["composite_digest"])
        self.h.s3.objects[key][-1]["ContentType"] = "application/json"
        self.assert_blocked("artifact-metadata-invalid")

    def test_artifact_version_delete_marker_sse_and_checksum(self):
        # A different VersionId returned for the pinned read is a mismatch.
        harness = StageHarness(self)
        harness.publish()
        original = harness.s3.get_object

        def wrong_version(**kwargs):
            row = original(**kwargs)
            row["VersionId"] = "version-9999"
            return row

        harness.s3.get_object = wrong_version
        with self.assertRaises(stage.StageBlocked) as caught:
            harness.executor().run(harness.operation())
        self.assertEqual(caught.exception.reason, "artifact-version-mismatch")
        # DeleteMarker on the pinned object is a mismatch, never bytes.
        harness = StageHarness(self)
        harness.publish()
        original = harness.s3.get_object

        def delete_marker(**kwargs):
            row = original(**kwargs)
            row["DeleteMarker"] = True
            return row

        harness.s3.get_object = delete_marker
        with self.assertRaises(stage.StageBlocked) as caught:
            harness.executor().run(harness.operation())
        self.assertEqual(caught.exception.reason, "artifact-version-mismatch")
        # Missing SSE metadata and missing checksum both fail closed.
        for field, reason in (("ServerSideEncryption", "artifact-metadata-invalid"),
                              ("ChecksumSHA256", "artifact-integrity-mismatch")):
            with self.subTest(field=field):
                harness = StageHarness(self)
                harness.publish()
                key = slot.artifact_key(HOST, harness.params["composite_digest"])
                harness.s3.objects[key][-1][field] = None
                with self.assertRaises(stage.StageBlocked) as caught:
                    harness.executor().run(harness.operation())
                self.assertEqual(caught.exception.reason, reason)

    def test_malicious_zip_members_are_rejected(self):
        files = composite_files()
        manifest_raw = canonical_json(composite_manifest(files))
        base = [(name, data) for name, data in sorted(files.items())]
        base.append(("runtime-manifest.json", manifest_raw))
        for entry, reason in (
                (("evil", b"target", stat.S_IFLNK | 0o777), "archive-unsafe-member"),
                (("../evil", b"x"), "archive-name-invalid"),
                (("/etc/passwd", b"x"), "archive-name-invalid"),
                ((".hidden", b"x"), "archive-name-invalid"),
                (("dir/", b""), "archive-name-invalid")):
            with self.subTest(entry=entry[0]):
                harness = StageHarness(self)
                harness.publish(entries=base + [entry])
                with self.assertRaises(stage.StageBlocked) as caught:
                    harness.executor().run(harness.operation())
                self.assertEqual(caught.exception.reason, reason)

    def _patched_zip_harness(self, mutate):
        files = composite_files()
        manifest_raw = canonical_json(composite_manifest(files))
        entries = [(name, data) for name, data in sorted(files.items())]
        entries.append(("runtime-manifest.json", manifest_raw))
        entries.append(("evildir/evil.txt", b"evil"))
        raw = mutate(zip_payload(entries))
        harness = StageHarness(self)
        harness.publish(entries=entries, raw_artifact=raw)
        return harness

    def _run_blocked(self, harness, reason):
        with self.assertRaises(stage.StageBlocked) as caught:
            harness.executor().run(harness.operation())
        self.assertEqual(caught.exception.reason, reason)
        self.assertEqual([p for p in harness.releases.iterdir()
                          if p.name.startswith(".incoming")], [])

    def test_backslash_nul_and_encrypted_members_are_rejected(self):
        for label, mutate, reason in (
                ("backslash",
                 lambda raw: raw.replace(b"evildir/evil.txt",
                                         b"evildir\\evil.txt"),
                 "archive-name-invalid"),
                ("nul",
                 lambda raw: raw.replace(b"evildir/evil.txt",
                                         b"evildir\x00evil.txt"),
                 "archive-name-invalid"),
                ("encrypted",
                 lambda raw: _zip_patch_member(raw, "evildir/evil.txt",
                                               flag_bits=0x1),
                 "archive-unsafe-member")):
            with self.subTest(member=label):
                self._run_blocked(self._patched_zip_harness(mutate), reason)

    def test_bzip2_and_lzma_members_are_rejected(self):
        files = composite_files()
        manifest_raw = canonical_json(composite_manifest(files))
        base = [(name, data) for name, data in sorted(files.items())]
        base.append(("runtime-manifest.json", manifest_raw))
        for compress_type in (zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
            with self.subTest(compress_type=compress_type):
                harness = StageHarness(self)
                harness.publish(entries=base + [
                    ("extra.txt", b"extra", stat.S_IFREG | 0o444, compress_type)])
                with self.assertRaises(stage.StageBlocked) as caught:
                    harness.executor().run(harness.operation())
                self.assertEqual(caught.exception.reason, "archive-unsafe-member")

    def test_zip_without_runtime_manifest_is_rejected(self):
        files = composite_files()
        harness = StageHarness(self)
        harness.publish(entries=[(name, data) for name, data in sorted(files.items())])
        self._run_blocked(harness, "manifest-invalid")

    def test_declared_size_bomb_is_rejected_during_extraction(self):
        files = composite_files()
        files["big.bin"] = b"A" * (1024 * 1024 + 16)
        manifest_raw = canonical_json(composite_manifest(files))
        entries = [(name, data) for name, data in sorted(files.items())]
        entries.append(("runtime-manifest.json", manifest_raw))
        raw = _zip_patch_member(zip_payload(entries), "big.bin",
                                declared_size=10)
        harness = StageHarness(self)
        harness.publish(entries=entries, raw_artifact=raw)
        with self.assertRaises(stage.StageBlocked) as caught:
            harness.executor().run(harness.operation())
        self.assertIn(caught.exception.reason,
                      ("archive-quota-exceeded", "archive-invalid"))
        self.assertEqual([p for p in harness.releases.iterdir()
                          if p.name.startswith(SHA + "-")], [])

    def test_duplicate_members_and_file_directory_collision(self):
        files = composite_files()
        manifest_raw = canonical_json(composite_manifest(files))
        base = [(name, data) for name, data in sorted(files.items())]
        base.append(("runtime-manifest.json", manifest_raw))
        for extra in ([("wp-content/themes/bakata/style.css", b"again")],
                      [("A.txt", b"a"), ("a.txt", b"b")],
                      [("collision", b"file"), ("collision/inside", b"x")]):
            with self.subTest(extra=extra[0][0]):
                harness = StageHarness(self)
                harness.publish(entries=base + extra)
                with self.assertRaises(stage.StageBlocked) as caught:
                    harness.executor().run(harness.operation())
                self.assertEqual(caught.exception.reason, "archive-duplicate")

    def test_archive_quotas(self):
        files = composite_files()
        manifest_raw = canonical_json(composite_manifest(files))
        base = [(name, data) for name, data in sorted(files.items())]
        base.append(("runtime-manifest.json", manifest_raw))
        harness = StageHarness(self, limits=stage.Limits(files=3))
        harness.publish(entries=base)
        with self.assertRaises(stage.StageBlocked) as caught:
            harness.executor().run(harness.operation())
        self.assertEqual(caught.exception.reason, "archive-quota-exceeded")
        harness = StageHarness(self, limits=stage.Limits(expanded=16))
        harness.publish(entries=base)
        with self.assertRaises(stage.StageBlocked) as caught:
            harness.executor().run(harness.operation())
        self.assertEqual(caught.exception.reason, "archive-quota-exceeded")

    def test_manifest_is_derived_from_extracted_bytes(self):
        files = composite_files()
        manifest = composite_manifest(files)
        altered = dict(files)
        altered["wp-content/themes/bakata/style.css"] = b"tampered"
        entries = [(name, data) for name, data in sorted(altered.items())]
        entries.append(("runtime-manifest.json", canonical_json(manifest)))
        self.h.publish(files=files, manifest=manifest, entries=entries)
        self.assert_blocked("manifest-derived-mismatch")

    def test_manifest_digest_source_and_layer_pins(self):
        self.h.publish(params={"manifest_digest": "0" * 64})
        self.assert_blocked("manifest-digest-mismatch")
        self.h = StageHarness(self)
        self.h.publish(manifest=composite_manifest(composite_files(), sha=OTHER_SHA))
        self.assert_blocked("source-commit-mismatch")
        self.h = StageHarness(self)
        self.h.publish(manifest=composite_manifest(composite_files(), bpr="3" * 64))
        self.assert_blocked("bpr-pin-mismatch")
        self.h = StageHarness(self)
        self.h.publish(manifest=composite_manifest(composite_files(), aux="4" * 64))
        self.assert_blocked("auxiliary-manifest-mismatch")

    def test_invalid_manifest_is_rejected(self):
        self.h.publish(raw_manifest=b"{broken")
        self.assert_blocked("manifest-invalid")

    def test_migration_policy_must_be_custodied_and_pinned(self):
        self.h.publish()
        self.h.write_policy(self.h.params, pin="0" * 64)
        self.assert_blocked("migration-policy-digest-mismatch")
        self.h = StageHarness(self)
        self.h.publish()
        self.h.write_policy(self.h.params, row={
            "schema": stage.MIGRATION_POLICY_SCHEMA,
            "release_digest": "0" * 64, "policy": "no-data-change",
            "evidence": "ci:full"})
        self.assert_blocked("migration-policy-unverified")
        self.h = StageHarness(self)
        self.h.publish()
        self.assert_blocked("migration-policy-custody",
                            executor=self.h.executor(policy_root=self.h.package))

    def test_executor_package_must_be_custodied_and_pinned(self):
        self.h.publish()
        self.h.params["executor_package_digest"] = "0" * 64
        self.assert_blocked("executor-package-digest-mismatch")
        self.h = StageHarness(self)
        self.h.write_package({"schema": stage.EXECUTOR_PACKAGE_SCHEMA})
        self.h.publish()
        self.assert_blocked("executor-package-invalid")
        self.h = StageHarness(self)
        self.h.publish()
        self.assert_blocked(
            "executor-package-custody",
            executor=self.h.executor(
                executor_package=self.h.root / "missing-package.json"))

    def test_predecessor_must_verify(self):
        self.h.publish()
        other = self.h.root / "not-a-release"
        other.mkdir()
        self.assert_blocked("predecessor-unverified",
                            executor=self.h.executor(read_current=lambda: other))

        def failing(path):
            raise ValueError("unverified")

        self.h = StageHarness(self)
        self.h.publish()
        self.assert_blocked("predecessor-unverified",
                            executor=self.h.executor(verify_runtime=failing))

    def test_disk_space_is_checked(self):
        self.h.publish()
        self.assert_blocked("disk-space-insufficient",
                            executor=self.h.executor(
                                disk_free=lambda path: stage.MIN_FREE - 1))

    def test_time_budget_blocks(self):
        self.h.publish()
        ticks = iter([0, 0, stage.MAX_SECONDS + 1])
        self.assert_blocked("stage-timeout",
                            executor=self.h.executor(monotonic=lambda: next(ticks)))

    def test_two_candidates_block(self):
        (self.h.releases / (SHA + "-" + "a" * 64)).mkdir()
        (self.h.releases / (SHA + "-" + "b" * 64)).mkdir()
        self.assert_blocked("release-selection-ambiguous")

    def test_conflicting_single_candidate_blocks(self):
        (self.h.releases / (SHA + "-" + "a" * 64)).mkdir()
        self.assert_blocked("release-pin-conflict")

    def test_release_root_must_be_a_real_directory(self):
        self.h.publish()
        self.assert_blocked("releases-root-unverified",
                            executor=self.h.executor(
                                releases_root=self.h.root / "missing"))


    def test_altered_existing_release_blocks_reuse(self):
        self.h.publish()
        result = self.run_stage()
        final = self.h.releases / result.release_name
        victim = final / "wp-content/themes/bakata/style.css"
        os.chmod(victim, 0o644)
        victim.write_bytes(b"tampered")
        self.assert_blocked("release-tree-mismatch")

    def test_rename_failure_is_promotion_failed_and_cleans_up(self):
        self.h.publish()
        with patch.object(Path, "rename", side_effect=OSError("simulated")):
            with self.assertRaises(stage.StageFailed) as caught:
                self.run_stage()
        self.assertEqual(caught.exception.reason, "promotion-failed")
        self.assertEqual([p for p in self.h.releases.iterdir()
                          if p.name.startswith(SHA + "-")], [])
        self.assertEqual([p for p in self.h.releases.iterdir()
                          if p.name.startswith(".incoming")], [])

    def test_package_destination_and_mode_hardening(self):
        def mutated(**changes):
            row = json.loads(json.dumps(PACKAGE_ROW))
            for key, value in changes.items():
                if key == "file":
                    row["files"][0].update(value)
                else:
                    row[key] = value
            return row

        cases = [
            mutated(file={"destination": "/usr/local/lib/other/evil.py"}),
            mutated(file={"destination": "/usr/local/lib/bakata/../evil.py"}),
            mutated(file={"destination": "//usr/local/lib/bakata/evil.py"}),
            mutated(file={"destination": "usr/local/lib/bakata/evil.py"}),
            mutated(file={"destination": "/usr/local/lib/bakata/"}),
            mutated(file={"destination": "/usr/local/lib/bakata//evil.py"}),
            mutated(install_root="/usr/local/lib/bakata/"),
            mutated(install_root="usr/local/lib/bakata"),
            mutated(install_root="/"),
            mutated(file={"mode": "0600"}),
            mutated(file={"mode": "0777"}),
            mutated(file={"mode": "4755"}),
        ]
        for row in cases:
            with self.subTest(row=row.get("install_root"),
                              dest=row["files"][0]["destination"],
                              mode=row["files"][0]["mode"]):
                harness = StageHarness(self)
                harness.write_package(row)
                harness.publish()
                with self.assertRaises(stage.StageBlocked) as caught:
                    harness.executor().run(harness.operation())
                self.assertEqual(caught.exception.reason,
                                 "executor-package-invalid")

    def test_checked_in_runtime_manifest_accepts_only_the_pinned_wrapper(self):
        path = ROOT / "infra" / "ops-control" / "control-runtime-package-v1.json"
        row = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(stage._valid_package(row))
        wrapper = [entry for entry in row["files"]
                   if entry["destination"] == stage.EXECUTOR_WRAPPER]
        self.assertEqual(len(wrapper), 1)
        for change in ({"mode": "0644"}, {"source": "infra/ops-control/other.sh"},
                       {"destination": "/usr/local/sbin/other-release"}):
            mutated = json.loads(json.dumps(row))
            next(entry for entry in mutated["files"]
                 if entry["destination"] == stage.EXECUTOR_WRAPPER).update(change)
            with self.subTest(change=change):
                self.assertFalse(stage._valid_package(mutated))
        second = json.loads(json.dumps(row))
        second["files"].append(dict(wrapper[0], destination="/usr/local/sbin/another",
                                    source="infra/ops-control/another.sh"))
        self.assertFalse(stage._valid_package(second))

    def test_executor_wrapper_constant_matches_install_executable(self):
        import host_agent_install as install
        self.assertEqual(stage.EXECUTOR_WRAPPER, install.EXECUTABLE)

    def test_operations_gates_block_promotion(self):
        # Lock busy: no snapshot, no promotion, incoming cleaned up.
        harness = StageHarness(self)
        harness.publish()

        @contextlib.contextmanager
        def busy_lock():
            raise ValueError("operations-lock-busy")
            yield  # pragma: no cover

        with self.assertRaises(stage.StageBlocked) as caught:
            harness.executor(operations_lock=busy_lock).run(harness.operation())
        self.assertEqual(caught.exception.reason, "operations-lock-busy")
        self.assertEqual([p for p in harness.releases.iterdir()
                          if p.name.startswith(SHA + "-")], [])
        # Blocking journal (real reader on the temp journal path).
        harness = StageHarness(self)
        harness.publish()
        _posix_write(harness.journal, canonical_json({
            "schema": prod_executor.RECEIPT_SCHEMA, "state": "switching"}))
        self._run_blocked(harness, "journal-blocked")
        self.assertEqual(harness.lock_events, ["acquired", "released"])
        # Invalid activation state.
        harness = StageHarness(self)
        harness.publish()
        with self.assertRaises(stage.StageBlocked) as caught:
            harness.executor(
                activation_state=lambda path: "bogus").run(harness.operation())
        self.assertEqual(caught.exception.reason, "activation-unverified")
        # Unverified/stale backup and missing backup candidate.
        harness = StageHarness(self)
        harness.publish()

        def stale_backup(path, now):
            raise ValueError("backup-too-old")

        with self.assertRaises(stage.StageBlocked) as caught:
            harness.executor(verify_backup=stale_backup).run(harness.operation())
        self.assertEqual(caught.exception.reason, "backup-unverified")
        harness = StageHarness(self)
        harness.publish()
        empty = _posix_mkdir(harness.root / "no-backups")
        with self.assertRaises(stage.StageBlocked) as caught:
            harness.executor(backups_root=empty).run(harness.operation())
        self.assertEqual(caught.exception.reason, "backup-unverified")

    def test_predecessor_is_reverified_under_lock_before_promotion(self):
        self.h.publish()
        bad = _posix_mkdir(self.h.root / "bad-current")
        reads = iter([self.h.previous, bad])
        with self.assertRaises(stage.StageBlocked) as caught:
            self.h.executor(
                read_current=lambda: next(reads)).run(self.h.operation())
        self.assertEqual(caught.exception.reason, "predecessor-unverified")
        self.assertEqual([p for p in self.h.releases.iterdir()
                          if p.name.startswith(SHA + "-")], [])
        self.assertEqual([p for p in self.h.releases.iterdir()
                          if p.name.startswith(".incoming")], [])

    def test_stale_incoming_leftovers_are_reconciled_under_lock(self):
        stale = _posix_mkdir(self.h.releases / ".incoming-host-stale")
        (stale / "junk.txt").write_bytes(b"junk")
        result = self.run_stage()
        self.assertTrue((self.h.releases / result.release_name).is_dir())
        self.assertFalse(stale.exists())
        # Promoted releases are retained; only staging leftovers went away.
        self.assertTrue(self.h.previous.is_dir())

    def test_time_budget_is_enforced_during_extraction(self):
        self.h.publish()
        state = {"now": 0.0}

        def ticking():
            state["now"] += 180.0
            return state["now"]

        self.assert_blocked("stage-timeout",
                            executor=self.h.executor(monotonic=ticking))

    def test_duplicate_json_keys_are_rejected(self):
        self.h.publish()
        self.h.write_policy(self.h.params, raw=(
            b'{"evidence":"one","evidence":"two",'
            b'"policy":"no-data-change","release_digest":"'
            + self.h.params["manifest_digest"].encode()
            + b'","schema":"bakata-migration-policy-v1"}'))
        self.assert_blocked("migration-policy-unverified")
        harness = StageHarness(self)
        harness.publish(raw_manifest=(
            b'{"schema":"bakata-composite-runtime-v1",'
            b'"schema":"bakata-composite-runtime-v1"}'))
        self._run_blocked(harness, "manifest-invalid")


class StageCustodyPosixTests(unittest.TestCase):
    """POSIX custody modes: root-only default, 0400/0600 files, 0700 dirs."""

    def setUp(self):
        self.h = StageHarness(self)

    def _blocked(self, reason):
        with self.assertRaises(stage.StageBlocked) as caught:
            self.h.executor().run(self.h.operation())
        self.assertEqual(caught.exception.reason, reason)

    @unittest.skipUnless(os.name == "posix", "custody modes are POSIX-only")
    def test_policy_and_package_files_must_not_be_group_readable(self):
        self.h.publish()
        policy = self.h.policy_root / (self.h.params["manifest_digest"] + ".json")
        os.chmod(policy, 0o644)
        self._blocked("migration-policy-custody")
        harness = StageHarness(self)
        harness.publish()
        os.chmod(harness.package, 0o644)
        with self.assertRaises(stage.StageBlocked) as caught:
            harness.executor().run(harness.operation())
        self.assertEqual(caught.exception.reason, "executor-package-custody")

    @unittest.skipUnless(os.name == "posix", "custody modes are POSIX-only")
    def test_group_writable_policy_directory_is_rejected(self):
        # 0755 alone passes the no-group/other-write rule, but any 0o022 bit
        # in the custodied parent must refuse custody.
        self.h.publish()
        os.chmod(self.h.policy_root, 0o775)
        self._blocked("migration-policy-custody")

    @unittest.skipUnless(os.name == "posix", "custody modes are POSIX-only")
    def test_policy_symlink_is_rejected(self):
        self.h.publish()
        policy = self.h.policy_root / (self.h.params["manifest_digest"] + ".json")
        policy.unlink()
        os.symlink(str(self.h.package), str(policy))
        self._blocked("migration-policy-custody")

    @unittest.skipUnless(os.name == "posix", "custody modes are POSIX-only")
    def test_custody_default_is_root_only(self):
        if os.geteuid() == 0:
            self.skipTest("already running as root")
        self.h.publish()
        policy = self.h.policy_root / (self.h.params["manifest_digest"] + ".json")
        # Default expected_uid=0 refuses files owned by the test user; the
        # production CLI has no way to downgrade this.
        with self.assertRaises(stage.CustodyError):
            stage.read_custodied(policy, stage.MAX_POLICY_BYTES)
        # The injected test uid (owner of the fixtures) reads fine and the
        # 0600 fixture mode is accepted.
        raw = stage.read_custodied(policy, stage.MAX_POLICY_BYTES,
                                   os.geteuid())
        self.assertTrue(raw)


class StageRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.h = StageHarness(self)
        self.state_root = Path(tempfile.mkdtemp())

    def _agent(self, **kwargs):
        return make_agent(self.h.s3, self.state_root,
                          stage_executor=self.h.executor(), **kwargs)

    def test_stage_receipt_is_create_only_and_never_delegated(self):
        self.h.publish()
        publish(self.h.s3, self.h.operation())
        agent, local, _, calls = self._agent()
        result = agent.process(delivery(self.h.s3))
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(calls, [])
        stored = receipt.ReceiptStore(self.h.s3, HOST).read(OP)["row"]
        self.assertEqual(stored["type"], "release.stage")
        self.assertIsNone(stored["profile"])
        self.assertEqual(stored["release_name"],
                         SHA + "-" + self.h.params["manifest_digest"])
        self.assertEqual(stored["release_digest"], self.h.params["manifest_digest"])
        self.assertIs(stored["deployment_verified"], False)
        self.assertIs(stored["execution_authorized"], False)
        self.assertIsNone(stored["reason"])
        self.assertTrue(local.consumed(OP))
        # Replay never re-runs the executor; it reconciles the receipt.
        self.assertEqual(agent.process(delivery(self.h.s3))["state"], "done")
        self.assertEqual(len([p for p in self.h.releases.iterdir()
                              if p.name.startswith(SHA + "-")]), 1)

    def _stored_stage_receipt(self):
        self.h.publish()
        publish(self.h.s3, self.h.operation())
        agent, _local, _, _ = self._agent()
        self.assertEqual(agent.process(delivery(self.h.s3))["state"],
                         "succeeded")
        stored = receipt.ReceiptStore(self.h.s3, HOST).read(OP)
        return agent, stored

    def test_stage_receipt_pins_cotejados_against_operation(self):
        # ALTA-2: matches_delivery coteja EVERY accredited pin
        # (release name/digest, SHA, correlation, composite, BPR,
        # migration-policy digest, executor package) against
        # operation["parameters"] -- a discrepant pin is never a
        # match, and construction refuses it too.
        _agent, stored = self._stored_stage_receipt()
        row = stored["row"]
        operation = delivery(self.h.s3).operation
        binding = dict(
            slot_version_id=row["slot_version_id"],
            slot_sha256=row["slot_sha256"],
            claim_version_id=row["claim_version_id"],
            claim_sha256=row["claim_sha256"])
        self.assertTrue(receipt.matches_delivery(row, operation, **binding))

        def mutated(mutator):
            clone = json.loads(json.dumps(row))
            mutator(clone)
            clone["observation_sha256"] = envelope.digest(
                envelope.canonical(clone["observation"]))
            return clone

        cases = [
            ("correlation", lambda r: r["observation"].update(
                correlation_id="8" * 64)),
            ("sha", lambda r: r["observation"].update(sha=OTHER_SHA)),
            ("release-digest", lambda r: (
                r["observation"].update(release_digest="9" * 64),
                r.update(release_digest="9" * 64,
                         release_name=SHA + "-" + "9" * 64))),
            ("release-name", lambda r: r.update(
                release_name=SHA + "-" + "9" * 64)),
            ("composite-digest", lambda r: r["observation"][
                "composite"].update(digest="9" * 64)),
            ("composite-version", lambda r: r["observation"][
                "composite"].update(version_id="composite-v9")),
            ("composite-bytes", lambda r: r["observation"][
                "composite"].update(
                    bytes=r["observation"]["composite"]["bytes"] + 1)),
            ("bpr-run", lambda r: r["observation"]["bpr"].update(
                ci_run_id=r["observation"]["bpr"]["ci_run_id"] + 1)),
            ("bpr-attempt", lambda r: r["observation"]["bpr"].update(
                run_attempt=r["observation"]["bpr"]["run_attempt"] + 1)),
            ("bpr-artifact", lambda r: r["observation"]["bpr"].update(
                artifact_sha256="9" * 64)),
            ("migration-policy", lambda r: r["observation"][
                "migration_policy"].update(sha256="9" * 64)),
            ("executor-package", lambda r: r["observation"].update(
                executor_package_sha256="9" * 64)),
            ("observation-operation", lambda r: r["observation"].update(
                operation_id=OTHER_OP)),
        ]
        for label, mutator in cases:
            with self.subTest(pin=label):
                self.assertFalse(receipt.matches_delivery(
                    mutated(mutator), operation, **binding))
        # Construction refuses a discrepant correlation outright.
        bad = json.loads(json.dumps(row))
        bad["observation"]["correlation_id"] = "8" * 64
        claim_binding = {
            "operation_id": OP, "nonce": operation["nonce"],
            "host_id": HOST, "host_epoch": 1, "sequence": 1,
            "slot_version_id": row["slot_version_id"],
            "slot_sha256": row["slot_sha256"],
            "claim_version_id": row["claim_version_id"],
            "claim_sha256": row["claim_sha256"],
            "approval_version_id": row["approval_version_id"],
            "approval_sha256": row["approval_sha256"]}
        with self.assertRaises(ValueError):
            receipt.build(
                operation, claim_binding, state="succeeded", reason=None,
                started_at=NOW, completed_at=NOW,
                observation=bad["observation"],
                release_name=row["release_name"],
                release_digest=row["release_digest"])

    def test_stage_receipt_discrepant_correlation_never_done(self):
        # ALTA-2 runtime: the correct receipt pair reconciles to
        # done; the same receipt identity with a discrepant
        # correlation is ReceiptInvalid by receipt identity --
        # quarantined, never done, and no new claim opens.
        agent, stored = self._stored_stage_receipt()
        self.assertEqual(agent.process(delivery(self.h.s3))["state"], "done")
        self.assertEqual(len(self.h.s3.objects[slot.claim_key(HOST, OP)]), 1)
        crafted = json.loads(json.dumps(stored["row"]))
        crafted["observation"]["correlation_id"] = "8" * 64
        crafted["observation_sha256"] = envelope.digest(
            envelope.canonical(crafted["observation"]))
        self.h.s3.put_raw(slot.receipt_key(HOST, OP),
                          envelope.canonical(crafted))
        mutated_stored = receipt.ReceiptStore(self.h.s3, HOST).read(OP)
        restarted, _l2, _c2, _calls2 = make_agent(
            self.h.s3, self.state_root, stage_executor=self.h.executor())
        result = restarted.process(delivery(self.h.s3))
        self.assertEqual(result["state"], "quarantined")
        self.assertEqual(result["reason"], "invalid-receipt-object")
        self.assertIs(result["executed"], True)
        self.assertIsNone(result["receipt"])
        self.assertEqual(len(self.h.s3.objects[slot.claim_key(HOST, OP)]), 1)
        rows = [json.loads(p.read_text()) for p in
                (self.state_root / "quarantine").iterdir()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["object_class"], "receipt")
        self.assertEqual(rows[0]["version_id"], mutated_stored["version_id"])
        self.assertEqual(rows[0]["sha256"], mutated_stored["sha256"])

    def test_slot_changed_during_prepare_never_claims_or_promotes(self):
        # ALTA-5: the slot is re-read and cotejado (version/ETag/
        # digest) AFTER prepare and before the claim; a delivery
        # replaced during the download discards the preparation.
        self.h.publish()
        executor = self.h.executor()
        real_prepare = executor.prepare

        def prepare_then_replace_slot(op):
            prepared = real_prepare(op)
            publish(self.h.s3, operation(sequence=2))
            return prepared

        executor.prepare = prepare_then_replace_slot
        publish(self.h.s3, self.h.operation())
        agent, local, _, _ = make_agent(
            self.h.s3, self.state_root, stage_executor=executor)
        row = delivery(self.h.s3)
        result = agent.process(row)
        # ALTA-2: the post-prepare re-read accredits a different
        # VALID VersionId: replacement by the EFFECTIVE read (state
        # ``replaced`` with the new identity, gate consumes by
        # proven replacement), preparation discarded, and the
        # previous delivery NOT quarantined as processed.
        self.assertEqual(result["state"], "replaced")
        self.assertEqual(result["reason"], "stale-slot")
        self.assertNotEqual(result["version_id"], row.version_id)
        signal = {"host_id": HOST, "host_epoch": 1, "sequence": 1,
                  "operation_id": OP, "version_id": row.version_id,
                  "etag": row.etag, "sha256": row.sha256}
        self.assertIs(signal_gate.consumes(result, signal), True)
        self.assertIs(result["executed"], False)
        self.assertNotIn(slot.claim_key(HOST, OP), self.h.s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, OP), self.h.s3.objects)
        self.assertFalse(local.consumed(OP))
        self.assertEqual(
            list((self.state_root / "quarantine").iterdir()), [])
        self.assertEqual(
            [p.name for p in self.h.releases.iterdir()
             if p.name.startswith(SHA + "-") or ".incoming" in p.name], [])

    def _stage_prepare_then_reread_raises(self, make_exc):
        """Stage process whose post-prepare re-read raises ``make_exc``.

        ``make_exc(row)`` builds the SlotInvalid for the delivery
        being processed; the guarded (first) re-read still reads
        the real slot exactly, only the post-prepare re-read is
        substituted.
        """
        self.h.publish()
        executor = self.h.executor()
        real_prepare = executor.prepare
        holder = {}

        def prepare_then_break_reread(op):
            prepared = real_prepare(op)
            row = holder["row"]

            def read():
                raise make_exc(row)

            holder["agent"].slot.read = read
            return prepared

        executor.prepare = prepare_then_break_reread
        publish(self.h.s3, self.h.operation())
        agent, local, _, _ = make_agent(
            self.h.s3, self.state_root, stage_executor=executor)
        row = delivery(self.h.s3)
        holder["row"] = row
        holder["agent"] = agent
        return agent, local, row

    def test_slot_invalid_after_prepare_stays_pending_no_claim(self):
        # ALTA-2 (post-prepare): the same effective-read criterion
        # applies after prepare -- an invalid re-read with the same
        # version but a discordant digest proves neither
        # replacement nor processing: pending, preparation
        # discarded, no claim, no quarantine of the previous
        # delivery, gate keeps the rearm.
        agent, local, row = self._stage_prepare_then_reread_raises(
            lambda r: slot.SlotInvalid(
                "invalid-slot-object", version_id=r.version_id,
                sha256="b" * 64))
        result = agent.process(row)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "invalid-slot-object")
        self.assertIs(result["executed"], False)
        self.assertIsNone(result["receipt"])
        signal = {"host_id": HOST, "host_epoch": 1, "sequence": 1,
                  "operation_id": OP, "version_id": row.version_id,
                  "etag": row.etag, "sha256": row.sha256}
        self.assertIs(signal_gate.consumes(result, signal), False)
        self.assertNotIn(slot.claim_key(HOST, OP), self.h.s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, OP), self.h.s3.objects)
        self.assertFalse(local.consumed(OP))
        self.assertEqual(
            list((self.state_root / "quarantine").iterdir()), [])
        self.assertEqual(
            [p.name for p in self.h.releases.iterdir()
             if p.name.startswith(SHA + "-") or ".incoming" in p.name], [])

    def test_slot_unaccredited_after_prepare_stays_pending(self):
        # MEDIA-4 (post-prepare): the same pending-before-
        # replacement rule applies after prepare -- an invalid
        # post-prepare re-read naming a DISTINCT valid version but
        # no accredited digest (excess/length-discordant read,
        # sha256=None) neither replaces nor processes: pending,
        # preparation discarded, no claim, no quarantine, gate
        # keeps the rearm. (Accredited replacement after prepare
        # is test_slot_changed_during_prepare_never_claims_or_promotes.)
        agent, local, row = self._stage_prepare_then_reread_raises(
            lambda r: slot.SlotInvalid(
                "invalid-slot-integrity", version_id="slot-v9",
                sha256=None))
        result = agent.process(row)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "invalid-slot-integrity")
        self.assertIs(result["executed"], False)
        self.assertIsNone(result["receipt"])
        signal = {"host_id": HOST, "host_epoch": 1, "sequence": 1,
                  "operation_id": OP, "version_id": row.version_id,
                  "etag": row.etag, "sha256": row.sha256}
        self.assertIs(signal_gate.consumes(result, signal), False)
        self.assertNotIn(slot.claim_key(HOST, OP), self.h.s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, OP), self.h.s3.objects)
        self.assertFalse(local.consumed(OP))
        self.assertEqual(
            list((self.state_root / "quarantine").iterdir()), [])
        self.assertEqual(
            [p.name for p in self.h.releases.iterdir()
             if p.name.startswith(SHA + "-") or ".incoming" in p.name], [])

    def _stage_prepare_then_reread_returns(self, make_fresh):
        """Like _stage_prepare_then_reread_raises, but the
        post-prepare re-read RETURNS ``make_fresh(row)`` (an idle
        dict or a fabricated Delivery) instead of raising."""
        self.h.publish()
        executor = self.h.executor()
        real_prepare = executor.prepare
        holder = {}

        def prepare_then_swap_read(op):
            prepared = real_prepare(op)
            row = holder["row"]

            def read():
                return make_fresh(row)

            holder["agent"].slot.read = read
            return prepared

        executor.prepare = prepare_then_swap_read
        publish(self.h.s3, self.h.operation())
        agent, local, _, _ = make_agent(
            self.h.s3, self.state_root, stage_executor=executor)
        row = delivery(self.h.s3)
        holder["row"] = row
        holder["agent"] = agent
        return agent, local, row

    def test_slot_replacement_without_digest_after_prepare_pending(self):
        # MEDIA-3 (post-prepare): an idle/replaced effective
        # re-read after prepare naming a distinct valid version
        # but carrying NO accredited digest (absent or non-hex)
        # neither replaces nor processes: pending, preparation
        # discarded, no claim, no quarantine, gate keeps rearm.
        # (Complete replacement after prepare is
        # test_slot_changed_during_prepare_never_claims_or_promotes.)
        cases = [
            ("idle-no-digest",
             lambda r: {"state": "idle", "version_id": "slot-v9",
                        "etag": '"%s"' % ("f" * 32), "sha256": None,
                        "host_epoch": 1, "sequence": 9}),
            ("idle-bad-digest",
             lambda r: {"state": "suspended", "version_id": "slot-v9",
                        "etag": '"%s"' % ("f" * 32), "sha256": "z" * 64,
                        "host_epoch": 1, "sequence": 9}),
            ("replaced-no-digest",
             lambda r: slot.Delivery(
                 operation=r.operation, version_id="slot-v9",
                 etag='"%s"' % ("f" * 32), sha256=None)),
        ]
        for label, make_fresh in cases:
            with self.subTest(case=label):
                agent, local, row = \
                    self._stage_prepare_then_reread_returns(make_fresh)
                result = agent.process(row)
                self.assertEqual(result["state"], "blocked")
                self.assertIs(result["executed"], False)
                self.assertIsNone(result["receipt"])
                signal = {"host_id": HOST, "host_epoch": 1,
                          "sequence": 1, "operation_id": OP,
                          "version_id": row.version_id,
                          "etag": row.etag, "sha256": row.sha256}
                self.assertIs(signal_gate.consumes(
                    result, signal), False)
                self.assertNotIn(slot.claim_key(HOST, OP),
                                 self.h.s3.objects)
                self.assertNotIn(slot.receipt_key(HOST, OP),
                                 self.h.s3.objects)
                self.assertFalse(local.consumed(OP))
                self.assertEqual(
                    list((self.state_root / "quarantine").iterdir()), [])
                self.assertEqual(
                    [p.name for p in self.h.releases.iterdir()
                     if p.name.startswith(SHA + "-")
                     or ".incoming" in p.name], [])

    def test_slot_exact_invalid_after_prepare_needs_quarantine(self):
        # ALTA-2 (post-prepare): an exact-pair invalid re-read after
        # prepare is processing only with the confirmed quarantine
        # of that pair; the preparation is discarded and no claim
        # or promotion happens either way.
        self.h.publish()
        publish(self.h.s3, self.h.operation())
        executor = self.h.executor()
        prepare = executor.prepare
        row = delivery(self.h.s3)

        def prepare_then_invalidate(op):
            prepared = prepare(op)
            self.h.s3.objects[slot.slot_key(HOST)][-1]["ChecksumSHA256"] = "invalid"
            return prepared

        executor.prepare = prepare_then_invalidate
        agent, local, _, _ = make_agent(self.h.s3, self.state_root, stage_executor=executor)
        result = agent.process(row)
        self.assertEqual(result["state"], "invalid")
        self.assertIs(result["quarantined"], True)
        self.assertEqual(result["version_id"], row.version_id)
        self.assertEqual(result["sha256"], row.sha256)
        signal = {"host_id": HOST, "host_epoch": 1, "sequence": 1,
                  "operation_id": OP, "version_id": row.version_id,
                  "etag": row.etag, "sha256": row.sha256}
        self.assertIs(signal_gate.consumes(result, signal), True)
        rows = [json.loads(p.read_text())
                for p in (self.state_root / "quarantine").iterdir()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            (rows[0]["object_class"], rows[0]["version_id"],
             rows[0]["sha256"]),
            ("slot", row.version_id, row.sha256))
        self.assertNotIn(slot.claim_key(HOST, OP), self.h.s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, OP), self.h.s3.objects)
        self.assertFalse(local.consumed(OP))
        self.assertEqual(
            [p.name for p in self.h.releases.iterdir()
             if p.name.startswith(SHA + "-") or ".incoming" in p.name], [])

    def test_promotion_rename_failure_reports_no_mutation(self):
        # ALTA-5: a failed rename mutated nothing -- the diagnostic
        # is False derived from the explicit promotion outcome,
        # even though the failure type is StageFailed.
        self.h.publish()
        publish(self.h.s3, self.h.operation())
        executor = self.h.executor()
        real_rename = Path.rename

        def failing_rename(self_path, target, *args, **kwargs):
            if Path(self_path).name.startswith(".incoming"):
                raise OSError("rename-failed-simulated")
            return real_rename(self_path, target, *args, **kwargs)

        agent, _local, _, _ = make_agent(
            self.h.s3, self.state_root, stage_executor=executor)
        with patch.object(Path, "rename", failing_rename):
            result = agent.process(delivery(self.h.s3))
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["reason"], "promotion-failed")
        self.assertIs(result["executed"], False)
        stored = receipt.ReceiptStore(self.h.s3, HOST).read(OP)["row"]
        self.assertEqual(stored["state"], "failed")
        self.assertEqual(stored["reason"], "promotion-failed")
        self.assertEqual(
            [p.name for p in self.h.releases.iterdir()
             if p.name.startswith(SHA + "-")], [])
        self.assertEqual(
            [p.name for p in self.h.releases.iterdir()
             if ".incoming" in p.name], [])

    def test_promotion_fsync_failure_after_rename_stays_unconfirmed(self):
        # ALTA-5: the rename already happened when the directory
        # fsync fails -- mutation-unconfirmed: executed stays None
        # (conserved across restart), no receipt is sealed, and the
        # promoted directory is really there.
        self.h.publish()
        publish(self.h.s3, self.h.operation())

        def failing_fsync(path):
            if str(path) == str(self.h.releases):
                raise OSError("fsync-failed-simulated")

        executor = self.h.executor(fsync_dir=failing_fsync)
        agent, _local, _, _ = make_agent(
            self.h.s3, self.state_root, stage_executor=executor)
        row = delivery(self.h.s3)
        result = agent.process(row)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"],
                         "receipt-reconciliation-required")
        self.assertIsNone(result["executed"])
        self.assertIsNone(result["receipt"])
        self.assertNotIn(slot.receipt_key(HOST, OP), self.h.s3.objects)
        final = self.h.releases / (
            SHA + "-" + self.h.params["manifest_digest"])
        self.assertTrue(final.is_dir())
        restarted, _l2, _, _c2 = make_agent(
            self.h.s3, self.state_root, stage_executor=self.h.executor())
        again = restarted.process(row)
        self.assertEqual(again["state"], "blocked")
        self.assertIsNone(again["executed"])
        self.assertNotIn(slot.receipt_key(HOST, OP), self.h.s3.objects)

    def test_preexisting_verified_destination_is_not_a_new_effect(self):
        # ALTA-5: staging onto an already-verified identical
        # destination reports no new effect (executed=False) while
        # still sealing the succeeded receipt exactly once.
        self.h.publish()
        publish(self.h.s3, self.h.operation())
        agent, _local, _, _ = make_agent(
            self.h.s3, self.state_root, stage_executor=self.h.executor())
        first = agent.process(delivery(self.h.s3))
        self.assertEqual(first["state"], "succeeded")
        self.assertIs(first["executed"], True)
        outcome = SHA + "-" + self.h.params["manifest_digest"]
        # Fresh local state and a fresh claim/receipt namespace over
        # the same releases tree: the destination already verifies.
        del self.h.s3.objects[slot.claim_key(HOST, OP)]
        del self.h.s3.objects[slot.receipt_key(HOST, OP)]
        state_root2 = Path(tempfile.mkdtemp())
        agent2, _local2, _, _ = make_agent(
            self.h.s3, state_root2, stage_executor=self.h.executor())
        second = agent2.process(delivery(self.h.s3))
        self.assertEqual(second["state"], "succeeded")
        self.assertIs(second["executed"], False)
        stored = receipt.ReceiptStore(self.h.s3, HOST).read(OP)["row"]
        self.assertEqual(stored["state"], "succeeded")
        self.assertEqual(stored["release_name"], outcome)
        self.assertEqual(
            [p.name for p in self.h.releases.iterdir()
             if p.name.startswith(SHA + "-")], [outcome])
        # MEDIUM (stage): the explicit no-mutation was persisted
        # durably BEFORE the receipt sealed, so a later pass over
        # the pre-effect pending mark still answers False -- it
        # never degrades False -> None across reconciliation.
        self.assertTrue(_local2.effect_none(OP))
        third = agent2.process(delivery(self.h.s3))
        self.assertEqual(third["state"], "done")
        self.assertIs(third["executed"], False)

    def test_no_mutation_persistence_failure_stays_unknown(self):
        # MEDIUM (stage) + ALTA-1: the REAL no-mutation writer runs
        # but its phase-2 confirmation directory fsync fails (the
        # synced temp was already renamed into place): the
        # explicit result stays unknown (None), no receipt is
        # sealed -- never a False over the pending mark -- and the
        # visible-but-unaccepted mark reads unknown to a fresh
        # reader until a healthy writer completes acceptance.
        self.h.publish()
        publish(self.h.s3, self.h.operation())
        executor = self.h.executor()
        real_rename = Path.rename

        def failing_rename(self_path, target, *args, **kwargs):
            if Path(self_path).name.startswith(".incoming"):
                raise OSError("rename-failed-simulated")
            return real_rename(self_path, target, *args, **kwargs)

        agent, local, _, _ = make_agent(
            self.h.s3, self.state_root, stage_executor=executor)
        armed = {"on": False, "n": 0}
        real_promote = executor.promote

        def promote(prepared):
            try:
                return real_promote(prepared)
            except Exception:
                armed["on"] = True
                raise

        executor.promote = promote

        def fsync_dir(path):
            if armed["on"]:
                armed["n"] += 1
                if armed["n"] == 2:
                    raise OSError("phase2-dir-fsync-failed")

        local._fsync_dir = fsync_dir
        with patch.object(Path, "rename", failing_rename):
            result = agent.process(delivery(self.h.s3))
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"],
                         "receipt-reconciliation-required")
        self.assertIsNone(result["executed"])
        self.assertIsNone(result["receipt"])
        self.assertNotIn(slot.receipt_key(HOST, OP), self.h.s3.objects)
        self.assertTrue(
            (self.state_root / "consumed"
             / ("effect-none-" + OP + ".json")).is_file())
        with self.assertRaises(state.StateInvalid):
            make_state(self.state_root).effect_none(OP)

    def test_stage_artifact_unavailable_stays_pending_without_consumption(self):
        # ALTA-5: the pinned artifact is downloaded/verified BEFORE
        # any claim/entry mark. An unavailable artifact is pending:
        # no claim, no receipt, no quarantine, no consumption -- a
        # later attempt with the artifact present stages exactly once.
        self.h.publish()
        self.h.s3.objects.clear()
        publish(self.h.s3, self.h.operation())
        agent, local, _, _ = self._agent()
        result = agent.process(delivery(self.h.s3))
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "artifact-unavailable")
        self.assertIs(result["executed"], False)
        self.assertIsNone(result["receipt"])
        self.assertNotIn(slot.receipt_key(HOST, OP), self.h.s3.objects)
        self.assertNotIn(slot.claim_key(HOST, OP), self.h.s3.objects)
        self.assertFalse(local.consumed(OP))
        self.assertIsNone(local.high_water())
        self.assertEqual(list((self.state_root / "quarantine").iterdir()), [])
        self.assertEqual(
            [p for p in self.h.releases.iterdir()
             if p.name.startswith(".incoming")], [])
        self.h.publish()
        publish(self.h.s3, self.h.operation())
        recovered = agent.process(delivery(self.h.s3))
        self.assertEqual(recovered["state"], "succeeded")
        self.assertIs(recovered["executed"], True)
        self.assertEqual(len(self.h.s3.objects[slot.claim_key(HOST, OP)]), 1)
        self.assertEqual(len(self.h.s3.objects[slot.receipt_key(HOST, OP)]), 1)
        self.assertTrue(local.consumed(OP))

    def _artifact_key(self):
        return slot.artifact_key(HOST, self.h.params["composite_digest"])

    def test_stage_short_eof_artifact_pending_then_stages_once(self):
        self.h.publish()
        publish(self.h.s3, self.h.operation())
        agent, local, _clock, _calls = self._agent()
        row = delivery(self.h.s3)
        flag = truncate_key_bodies(self.h.s3, self._artifact_key())
        result = agent.process(row)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "artifact-unavailable")
        self.assertIs(result["executed"], False)
        self.assertIsNone(result["receipt"])
        self.assertNotIn(slot.claim_key(HOST, OP), self.h.s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, OP), self.h.s3.objects)
        self.assertFalse(local.consumed(OP))
        self.assertIsNone(local.high_water())
        self.assertEqual(list((self.state_root / "quarantine").iterdir()), [])
        self.assertEqual([p for p in self.h.releases.iterdir()
                          if p.name.startswith(".incoming")], [])
        flag["on"] = False
        self.assertEqual(agent.process(row)["state"], "succeeded")
        self.assertEqual(len(self.h.s3.objects[slot.claim_key(HOST, OP)]), 1)

    def test_stage_body_read_timeout_pending_then_stages_once(self):
        self.h.publish()
        publish(self.h.s3, self.h.operation())
        agent, local, _clock, _calls = self._agent()
        row = delivery(self.h.s3)
        key = self._artifact_key()
        original = self.h.s3.get_object
        failing = {"on": True}

        def flaky(**kwargs):
            obj = original(**kwargs)
            if failing["on"] and kwargs.get("Key") == key:
                data = obj["Body"].read()
                obj = dict(obj)

                class BoomBody:
                    def read(self, size=-1):
                        raise TimeoutError("artifact-body-timeout")

                    def close(self):
                        pass

                obj["Body"] = BoomBody()
            return obj

        self.h.s3.get_object = flaky
        result = agent.process(row)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "artifact-unavailable")
        self.assertIs(result["executed"], False)
        self.assertNotIn(slot.claim_key(HOST, OP), self.h.s3.objects)
        self.assertFalse(local.consumed(OP))
        failing["on"] = False
        self.assertEqual(agent.process(row)["state"], "succeeded")
        self.assertEqual(len(self.h.s3.objects[slot.claim_key(HOST, OP)]), 1)

    def test_stage_definitive_digest_mismatch_quarantines_before_claim(self):
        self.h.publish()
        self.h.s3.objects[self._artifact_key()][-1]["ChecksumSHA256"] = "AAAA"
        publish(self.h.s3, self.h.operation())
        agent, local, _clock, _calls = self._agent()
        result = agent.process(delivery(self.h.s3))
        self.assertEqual(result["state"], "quarantined")
        self.assertEqual(result["reason"], "artifact-integrity-mismatch")
        self.assertIs(result["executed"], False)
        self.assertNotIn(slot.claim_key(HOST, OP), self.h.s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, OP), self.h.s3.objects)
        self.assertFalse(local.consumed(OP))
        self.assertIsNone(local.high_water())
        self.assertEqual(len(list((self.state_root / "quarantine").iterdir())), 1)
        self.assertEqual([p for p in self.h.releases.iterdir()
                          if p.name.startswith(".incoming")], [])

    def test_stage_validity_rechecked_after_prepare_before_claim(self):
        # The artifact download itself jumps the wall clock: the
        # post-prepare revalidation must stop the claim (pending,
        # incoming discarded) instead of consuming the operation.
        self.h.publish()
        publish(self.h.s3, self.h.operation())
        agent, local, clock, _calls = self._agent()
        row = delivery(self.h.s3)
        key = self._artifact_key()
        original = self.h.s3.get_object
        jumped = {"done": False}

        def jumping(**kwargs):
            if kwargs.get("Key") == key and not jumped["done"]:
                jumped["done"] = True
                clock.jump_wall(-30)
            return original(**kwargs)

        self.h.s3.get_object = jumping
        result = agent.process(row)
        self.assertTrue(jumped["done"])
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "clock-not-synchronized")
        self.assertIs(result["executed"], False)
        self.assertNotIn(slot.claim_key(HOST, OP), self.h.s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, OP), self.h.s3.objects)
        self.assertFalse(local.consumed(OP))
        self.assertEqual(list((self.state_root / "quarantine").iterdir()), [])
        self.assertEqual([p for p in self.h.releases.iterdir()
                          if p.name.startswith(".incoming")], [])
        clock.jump_wall(30)
        self.assertEqual(agent.process(row)["state"], "succeeded")
        self.assertEqual(len(self.h.s3.objects[slot.claim_key(HOST, OP)]), 1)

    def test_stage_crash_after_mark_seals_entry_already_consumed_receipt(self):
        # A2 regression: crash after the durable entry mark (and lost
        # high-water) must seal an honest blocked receipt on restart,
        # not fail receipt validation and lose the outcome entirely.
        self.h.publish()
        publish(self.h.s3, self.h.operation())
        row = delivery(self.h.s3)
        crash_calls = []

        # ALTA-5: the runtime requires the split prepare/promote
        # route; the crash lands in promote, after the claim, the
        # entry mark and the pre-effect pending mark.
        class CrashingStage:
            def prepare(self, operation):
                crash_calls.append(("prepare", operation))
                return object()

            def promote(self, prepared):
                crash_calls.append(("promote", prepared))
                raise SystemExit("simulated crash")

        agent, local, _, _ = make_agent(
            self.h.s3, self.state_root, stage_executor=CrashingStage())
        with self.assertRaises(SystemExit):
            agent.process(row)
        (self.state_root / "high-water.json").unlink()
        restart_calls = []

        class CountingStage:
            def prepare(self, operation):
                restart_calls.append(operation)
                raise AssertionError("stage must never re-execute")

            def promote(self, prepared):
                restart_calls.append(prepared)
                raise AssertionError("stage must never re-execute")

        restarted, _, _, _ = make_agent(
            self.h.s3, self.state_root, stage_executor=CountingStage())
        result = restarted.process(row)
        # ALTA-2: the durable pre-effect pending mark means the
        # restart cannot prove promotion did not happen: pending
        # reconciliation, executed=None, nothing sealed.
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"],
                         "receipt-reconciliation-required")
        self.assertIsNone(result["executed"])
        self.assertIsNone(result["receipt"])
        self.assertEqual(len(crash_calls), 2)
        self.assertEqual(restart_calls, [])
        self.assertIsNone(receipt.ReceiptStore(self.h.s3, HOST).read(OP))
        self.assertEqual([p for p in self.h.releases.iterdir()
                          if p.name.startswith(SHA + "-")], [])
        self.assertTrue(local.consumed(OP))

    def test_stage_recovery_reasons_seal_valid_receipts(self):
        self.h.publish()
        op = self.h.operation()
        binding = {
            "operation_id": op["operation_id"], "nonce": op["nonce"],
            "sequence": op["sequence"], "host_epoch": op["host_epoch"],
            "slot_version_id": "slot-v1", "slot_sha256": "a" * 64,
            "claim_version_id": "claim-v1", "claim_sha256": "b" * 64,
            "approval_version_id": "approval-v1",
            "approval_sha256": "c" * 64}
        for reason in ("entry-already-consumed", "local-custody-failed",
                       "execution-deadline-exceeded"):
            with self.subTest(reason=reason):
                sealed = receipt.build(
                    op, binding, state="blocked", reason=reason,
                    started_at=NOW, completed_at=NOW)
                self.assertEqual(sealed["reason"], reason)
                self.assertEqual(receipt.validate(sealed)["reason"], reason)

    def test_unwired_stage_never_claims(self):
        # --no-stage wiring (stage_executor=None): refused before any
        # claim, entry mark or receipt exists.
        self.h.publish()
        publish(self.h.s3, self.h.operation())
        agent, local, _, calls = make_agent(self.h.s3, self.state_root)
        result = agent.process(delivery(self.h.s3))
        self.assertEqual(result["state"], "quarantined")
        self.assertEqual(result["reason"], "operation-declared-not-implemented")
        self.assertEqual(calls, [])
        self.assertNotIn(slot.claim_key(HOST, OP), self.h.s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, OP), self.h.s3.objects)
        self.assertFalse(local.consumed(OP))
        self.assertIsNone(local.high_water())
        self.assertEqual(list((self.state_root / "claims").iterdir()), [])

    def test_cli_no_stage_wires_stage_none_end_to_end(self):
        # m1: CLI --no-stage must reach Agent as stage=None and refuse a
        # release.stage before any claim/mark/receipt/high-water exists.
        self.h.publish()
        publish(self.h.s3, self.h.operation())
        args = types.SimpleNamespace(
            registry="unused-registry", state_dir=str(self.state_root),
            no_stage=True, stage_only=False,
            status_root=str(self.state_root), backup_evidence=None)
        clock = FakeClock()
        real_local_state = state.LocalState

        def fake_local_state(root, **kwargs):
            return real_local_state(root,
                                    lock_factory=lambda path: NullHandle(),
                                    fsync_dir=lambda path: None)

        with patch.object(cli.identity.HostIdentity, "load",
                          return_value=identity.HostIdentity(HOST, 1)), \
                patch.object(cli.state, "LocalState", fake_local_state):
            agent = cli._agent(args, self.h.s3, clock.now)
        self.assertIsNone(agent.stage)
        result = agent.process(delivery(self.h.s3))
        self.assertEqual(result["state"], "quarantined")
        self.assertEqual(result["reason"], "operation-declared-not-implemented")
        self.assertIsNone(agent.state.high_water())
        self.assertFalse(agent.state.consumed(OP))
        self.assertNotIn(slot.claim_key(HOST, OP), self.h.s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, OP), self.h.s3.objects)

    def test_cli_observe_accepts_string_paths_from_the_real_parser(self):
        # The CLI parser yields str for --status-root/--backup-evidence;
        # observe must take them as paths (a str / str TypeError was swallowed
        # as observe-failed on the first real host run).
        args = types.SimpleNamespace(
            registry="unused-registry", state_dir=str(self.state_root),
            no_stage=True, stage_only=False,
            status_root=str(self.state_root / "no-such-status"),
            backup_evidence=None)
        with patch.object(cli.identity.HostIdentity, "load",
                          return_value=identity.HostIdentity(HOST, 1)), \
                patch.object(cli.state, "LocalState", state.LocalState):
            agent = cli._agent(args, self.h.s3, FakeClock().now)
        with self.assertRaises(observe.ObserveBlocked) as raised:
            agent.observe({"type": "observe",
                           "parameters": {"profile": "host-health"}})
        self.assertEqual(str(raised.exception), "evidence-unavailable")

    def test_cli_main_poll_no_stage_parser_wires_stage_none_without_polling(self):
        # m1 (parser->agent): drive cli.main(["poll", "--no-stage", ...])
        # end to end and assert the agent it constructs has stage is None.
        # Seams (no network, no real poll): _client is stubbed to a fresh
        # FakeS3 so boto3 is never imported; _agent is wrapped around the
        # real _agent to capture the constructed agent; HostIdentity.load
        # and LocalState lock/fsync reuse the offline doubles above; and
        # slot.run_poll is stubbed to return [] so the real poll loop
        # never touches S3 (gets/puts stay empty).
        captured = {}
        real_agent = cli._agent

        def capturing_agent(args, client, now):
            agent = real_agent(args, client, now)
            captured["args"] = args
            captured["client"] = client
            captured["agent"] = agent
            return agent

        real_local_state = state.LocalState

        def fake_local_state(root, **kwargs):
            return real_local_state(root,
                                    lock_factory=lambda path: NullHandle(),
                                    fsync_dir=lambda path: None)

        poll_calls = []

        def fake_run_poll(reader, process, *, cycles=None, invalid=None):
            poll_calls.append({"reader": reader, "process": process,
                               "cycles": cycles, "invalid": invalid})
            return []

        fake_s3 = FakeS3()
        with patch.object(cli, "_client", return_value=fake_s3), \
                patch.object(cli, "_agent", capturing_agent), \
                patch.object(cli.identity.HostIdentity, "load",
                             return_value=identity.HostIdentity(HOST, 1)), \
                patch.object(cli.state, "LocalState", fake_local_state), \
                patch.object(cli.slot, "run_poll", fake_run_poll), \
                contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(["poll", "--no-stage", "--legacy-manual",
                             "--registry", "unused-registry",
                             "--state-dir", str(self.state_root),
                             "--cycles", "1"])
        self.assertEqual(code, 0)
        self.assertTrue(captured["args"].no_stage)
        self.assertIs(captured["client"], fake_s3)
        self.assertIsNone(captured["agent"].stage)
        self.assertEqual(len(poll_calls), 1)
        self.assertEqual(poll_calls[0]["cycles"], 1)
        self.assertEqual(fake_s3.gets, [])
        self.assertEqual(fake_s3.puts, [])

    def test_stage_only_skips_observe_without_claim_quarantine_or_mark(self):
        publish(self.h.s3, operation())
        agent, local, _, calls = make_agent(
            self.h.s3, self.state_root, stage_executor=self.h.executor(),
            stage_only=True)
        result = agent.process(delivery(self.h.s3))
        self.assertEqual(result["state"], "skipped")
        self.assertEqual(result["reason"], "operation-type-filtered")
        self.assertFalse(result["executed"])
        self.assertEqual(calls, [])
        self.assertNotIn(slot.claim_key(HOST, OP), self.h.s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, OP), self.h.s3.objects)
        self.assertFalse(local.consumed(OP))
        self.assertIsNone(local.high_water())
        self.assertEqual(list((self.state_root / "quarantine").iterdir()), [])
        self.assertEqual(list((self.state_root / "claims").iterdir()), [])

    def test_stage_only_still_executes_release_stage(self):
        self.h.publish()
        publish(self.h.s3, self.h.operation())
        agent, local, _, calls = make_agent(
            self.h.s3, self.state_root, stage_executor=self.h.executor(),
            stage_only=True)
        result = agent.process(delivery(self.h.s3))
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(calls, [])
        self.assertTrue(local.consumed(OP))
        stored = receipt.ReceiptStore(self.h.s3, HOST).read(OP)["row"]
        self.assertEqual(stored["type"], "release.stage")
        self.assertEqual(len([p for p in self.h.releases.iterdir()
                              if p.name.startswith(SHA + "-")]), 1)


if __name__ == "__main__":
    unittest.main()
