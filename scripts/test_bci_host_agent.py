"""Offline contract and runtime tests for the pull-based Host Agent MVP.

No AWS, no network, no real host. Fake S3 (versioned, conditional), injected
local lock and directory-fsync doubles; POSIX-only behaviour is skipped on
Windows with an explicit reason.
"""
import base64
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/host-agent"))

import bakata_ops_ssm as ssm  # noqa: E402
import bakata_ops_targets as targets  # noqa: E402
import host_agent_catalog as catalog  # noqa: E402
import host_agent_claim as claim  # noqa: E402
import host_agent_envelope as envelope  # noqa: E402
import host_agent_identity as identity  # noqa: E402
import host_agent_observe as observe  # noqa: E402
import host_agent_receipt as receipt  # noqa: E402
import host_agent_runtime as runtime  # noqa: E402
import host_agent_slot as slot  # noqa: E402
import host_agent_state as state  # noqa: E402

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


def make_state(root, locks=None, fsync=None):
    return state.LocalState(
        root, lock_factory=(locks.factory if locks else lambda path: NullHandle()),
        fsync_dir=fsync or (lambda path: None))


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


def publish(s3, op, approval=None):
    row = approval or approval_for(op)
    raw = envelope.canonical(row)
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


def make_agent(s3, root, *, locks=None, fsync=None, observe_fn=None, clock=None):
    clock = clock or FakeClock()
    calls = []
    local = make_state(root, locks, fsync)

    def default_observe(op):
        calls.append(op)
        return stub_observation(op, clock)

    agent = runtime.Agent(
        identity.HostIdentity(HOST, 1),
        slot.SlotReader(s3, HOST), slot.ApprovalReader(s3, HOST),
        claim.ClaimStore(s3, HOST), local, receipt.ReceiptStore(s3, HOST),
        observe_fn or default_observe, now=clock.now, monotonic=clock.monotonic)
    return agent, local, clock, calls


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


class SlotTests(unittest.TestCase):
    def test_constants_match_target_registry(self):
        self.assertEqual(slot.ACCOUNT, targets.ACCOUNT)
        self.assertEqual(slot.REGION, targets.REGION)
        self.assertEqual(slot.BUCKET, targets.CONTROL_BUCKET)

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
        s3 = FakeS3()
        publish(s3, operation())
        s3.objects[slot.slot_key(HOST)][-1]["ServerSideEncryption"] = None
        with self.assertRaises(slot.SlotInvalid):
            delivery(s3)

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

    def test_no_list_or_role_assumption_on_the_pull_path(self):
        for name in ("host_agent_slot.py", "host_agent_claim.py",
                     "host_agent_runtime.py", "host_agent_observe.py",
                     "host_agent_receipt.py", "host_agent_state.py",
                     "host_agent_envelope.py", "host_agent_identity.py"):
            text = (AGENT_DIR / name).read_text(encoding="utf-8")
            for forbidden in ("list_objects", "list_object_versions",
                              "assume_role", "send_command", "ssm_client"):
                self.assertNotIn(forbidden, text, name)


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

    def test_high_water_is_monotonic(self):
        self.assertIsNone(self.local.high_water())
        self.local.advance_high_water(1, 3)
        self.assertEqual(self.local.high_water(), (1, 3))
        for epoch, sequence in ((1, 3), (1, 2), (0, 9)):
            with self.assertRaises(state.StateInvalid):
                self.local.advance_high_water(epoch, sequence)
        self.local.advance_high_water(2, 1)
        self.assertEqual(self.local.high_water(), (2, 1))

    def test_quarantine_dedupes_by_version_hash(self):
        self.assertTrue(self.local.quarantine("replay-or-regression",
                                              version_id="v1", sha256="d" * 64))
        self.assertFalse(self.local.quarantine("replay-or-regression",
                                              version_id="v1", sha256="d" * 64))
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
        # Replay of the same delivery: no second execution.
        self.assertEqual(agent.process(row)["state"], "quarantined")
        self.assertEqual(len(calls), 1)

    def test_restart_never_executes_twice(self):
        publish(self.s3, operation())
        row = delivery(self.s3)
        first, _, _, calls = make_agent(self.s3, self.root)
        self.assertEqual(first.process(row)["state"], "succeeded")
        restarted, local, _, more_calls = make_agent(self.s3, self.root)
        self.assertEqual(restarted.process(row)["state"], "quarantined")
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
        publish(self.s3, operation(sequence=1))
        old = delivery(self.s3)
        publish(self.s3, operation(sequence=2, operation_id="d" * 64))
        agent, _, _, calls = make_agent(self.s3, self.root)
        self.assertEqual(agent.process(old)["state"], "quarantined")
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
                                         sha256=results[0]["sha256"]))

    def test_out_of_catalog_and_declared_contracts_never_run(self):
        for op in (operation(kind="release.install", parameters={}),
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
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "entry-already-consumed")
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


if __name__ == "__main__":
    unittest.main()
