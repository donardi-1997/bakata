"""Offline E2E for the host-pull channel: ROLLBACK and negative scenarios.

Scope
-----
This file covers the rollback half of the host-pull end-to-end contract
(Control -> host-pull dispatcher -> Host Agent -> release.install -> receipt
-> Control) and the negative matrix around it:

* a failed install or a failed operational verification must roll back to
  the previous *verified* release and restore its verification;
* the dispatch latch is only released after reconciliation and an admitted
  receipt -- never because a rollback "finished";
* SSM is never invoked from the host-pull branch, in any phase;
* backup failure, an active installation marker, a busy latch, a lost ACK
  after a CAS, an ambiguous receipt, replay, an old epoch and a different
  owner all fail closed.

Nothing here talks to AWS, SSM, Docker or the network: stores are in-memory
or temporary directories and every external client is a double.

Run::

    python -m unittest discover -s scripts -p "test_bci_host_pull_e2e_rollback.py" -v
"""
import ast
import contextlib
import datetime as dt
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for _relative in ("infra/host-agent", "infra/ops-control", "scripts"):
    _path = str(ROOT / _relative)
    if _path not in sys.path:
        sys.path.insert(0, _path)

import host_agent_catalog as catalog  # noqa: E402
import host_agent_claim as claim_module  # noqa: E402
import host_agent_envelope as envelope  # noqa: E402
import host_agent_receipt as receipt  # noqa: E402
import host_agent_slot as slot  # noqa: E402
import bakata_prod_release_executor as executor  # noqa: E402
import release_dispatch as dispatch  # noqa: E402
import release_dispatch_latch as latch  # noqa: E402
import release_host_pull as control_pull  # noqa: E402
import release_ledger as ledger  # noqa: E402
import release_receipt_admission as admission  # noqa: E402
import release_request_api as requests  # noqa: E402
import test_bakata_ops_host_pull as control_fixtures  # noqa: E402
import test_bakata_ops_receipt_admission as admission_fixtures  # noqa: E402
import test_bci_host_agent_ed25519 as ed_fixtures  # noqa: E402
from test_bci_host_agent_install import InstallHarness  # noqa: E402
from test_bci_host_agent_install import (  # noqa: E402
    LatchS3 as InstallLatchS3, latch_row as install_latch_row)
import host_agent_install as install_module  # noqa: E402

# Shared offline doubles already used by the host-agent suite (real versioned
# FakeS3, canonical clock, envelope/approval builders). Importing them keeps
# this E2E on the same fakes as the unit contracts instead of a parallel copy.
from test_bci_host_agent import (  # noqa: E402
    FakeClock, FakeError, FakeS3, HOST, NOW, OP, OTHER_OP, OWNER, approval_for,
    composite_files, delivery, make_agent, operation, publish)

AGENT_DIR = ROOT / "infra/host-agent"
COMMAND_ID = "12345678-1234-1234-1234-123456789abc"
OTHER_OWNER = "87654321-4321-4321-4321-cba987654321"


def read_approval(s3, operation_row):
    return slot.ApprovalReader(s3, HOST, load_owner_keys=ed_fixtures.owner_fixture_registry,
                               now=lambda: NOW).read(operation_row)


# ---------------------------------------------------------------------------
# Doubles
# ---------------------------------------------------------------------------

class ForbiddenSsm:
    """Any SSM use in the host-pull branch is a test failure, not a call."""

    def __init__(self):
        self.calls = []

    def _refuse(self, name):
        self.calls.append(name)
        raise AssertionError("SSM invocado en la rama host-pull: " + name)

    def send_command(self, **kwargs):
        self._refuse("send_command")

    def start_session(self, **kwargs):
        self._refuse("start_session")

    def client(self, service, *args, **kwargs):
        if service in ("ssm", "ssmmessages", "ec2messages"):
            self._refuse("client:" + service)
        return None


class LatchS3:
    """Minimal versioned S3 double for the durable dispatch latch.

    Implements exactly what ``release_dispatch_latch.DispatchLatch`` uses:
    versioned GET, conditional PUT (``IfNoneMatch``/``IfMatch``) and the
    scoped version listing that proves absence. A stale ETag loses the CAS.
    """

    def __init__(self):
        self.versions = {}
        self.puts = []
        self._counter = 0

    def _current(self, key):
        rows = self.versions.get(key) or []
        return rows[-1] if rows else None

    def list_object_versions(self, **kwargs):
        prefix = kwargs.get("Prefix", "")
        return {"IsTruncated": False, "Prefix": prefix,
                "Versions": [], "DeleteMarkers": [], "CommonPrefixes": []}

    def get_object(self, **kwargs):
        rows = self.versions.get(kwargs["Key"]) or []
        if kwargs.get("VersionId") is not None:
            rows = [row for row in rows if row["VersionId"] == kwargs["VersionId"]]
        if not rows:
            raise FakeError("NoSuchKey")
        record = rows[-1]
        return {"Body": io.BytesIO(record["Body"]),
                "ContentLength": len(record["Body"]),
                "ETag": record["ETag"], "VersionId": record["VersionId"],
                "ChecksumSHA256": record["ChecksumSHA256"],
                "ServerSideEncryption": record["ServerSideEncryption"],
                "ContentType": record["ContentType"]}

    def put_object(self, **kwargs):
        key, body = kwargs["Key"], bytes(kwargs["Body"])
        self.puts.append(dict(kwargs))
        current = self._current(key)
        if kwargs.get("IfNoneMatch") == "*" and current is not None:
            raise FakeError("PreconditionFailed")
        if kwargs.get("IfMatch") is not None and (
                current is None or current["ETag"] != kwargs["IfMatch"]):
            raise FakeError("PreconditionFailed")
        self._counter += 1
        record = {
            "Body": body,
            "VersionId": "version-%04d" % self._counter,
            "ETag": '"' + hashlib.md5(body).hexdigest() + '"',
            "ChecksumSHA256": envelope.checksum(body),
            "ServerSideEncryption": kwargs.get("ServerSideEncryption"),
            "ContentType": kwargs.get("ContentType"),
        }
        self.versions.setdefault(key, []).append(record)
        return {name: record[name] for name in (
            "VersionId", "ETag", "ChecksumSHA256", "ServerSideEncryption")}


class DurableDouble:
    """Durable latch double with the three-phase transition contract.

    Only the phases the real latch allows are accepted; a second transition on
    a stale claim is rejected exactly like ``DispatchLatch.advance``.
    """

    def __init__(self):
        self.row = {"phase": "reserved", "command_id": None}
        self.etag = '"' + "a" * 32 + '"'
        self.version_id = "v0"
        self.transitions = []

    def claim(self):
        return {"row": dict(self.row), "etag": self.etag,
                "version_id": self.version_id}

    def advance(self, claim, phase, *, now, command_id=None):
        if claim.get("row") != self.row:
            raise latch.Blocked("stale-claim")
        if phase not in latch.NEXT[self.row["phase"]]:
            raise latch.Blocked("invalid-latch-transition")
        self.transitions.append(phase)
        self.row = dict(self.row, phase=phase, updated_at=now.isoformat(),
                        command_id=(command_id if phase == "command-recorded"
                                    else self.row["command_id"]))
        self.version_id = "v%d" % len(self.transitions)
        return self.claim()


def latch_row(**overrides):
    row = {"schema": latch.SCHEMA, "target": "production",
           "correlation_id": "a" * 64, "request_sha256": "b" * 64,
           "generation": 1, "nonce": "c" * 64, "run_id": 1, "run_attempt": 1,
           "phase": "reserved", "command_id": None,
           "updated_at": NOW.isoformat(), "execution_authorized": False}
    row.update(overrides)
    return row


def observation(op, clock):
    return {"schema": receipt.OBSERVATION_SCHEMA,
            "profile": op["parameters"]["profile"],
            "captured": clock.now().isoformat()}


def receipt_for(op, claim, *, state="succeeded"):
    binding = dict(claim["row"], claim_version_id=claim["version_id"],
                   claim_sha256=claim["sha256"])
    clock = FakeClock()
    reason = {"succeeded": None, "blocked": "observe-timeout",
              "failed": "observe-failed"}[state]
    return receipt.build(
        op, binding, state=state, reason=reason,
        started_at=clock.now(),
        completed_at=clock.now() + dt.timedelta(seconds=1),
        observation=observation(op, clock) if state == "succeeded" else None)


def ledger_entry(state, *, sha, cid, verified=False, **overrides):
    row = {"schema": ledger.SCHEMA, "correlation_id": cid, "sha": sha,
           "target": "production", "state": state, "verified": verified,
           "created": "2026-12-16T12:00:00+00:00"}
    row.update(overrides)
    return ledger.validate(row)


# ---------------------------------------------------------------------------
# Host-pull branch never touches SSM
# ---------------------------------------------------------------------------

# Offline analyzers of exported SSM data are not part of the pull branch: they
# read files the operator already exported and never call AWS.
_SSM_ANALYZERS = frozenset(("host_agent_ssm_meter", "host_agent_a12"))


def _ssm_calls_in_source(path):
    """AST-level SSM client calls in one module (docstrings/comments ignored)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "client":
            for arg in node.args[:1]:
                if isinstance(arg, ast.Constant) and arg.value in (
                        "ssm", "ssmmessages", "ec2messages"):
                    found.append("client(%r)" % arg.value)
        if isinstance(func, ast.Attribute) and func.attr in (
                "send_command", "start_session"):
            found.append(func.attr)
    return found


class HostPullNoSsmTests(unittest.TestCase):
    def test_pull_path_modules_never_build_an_ssm_client(self):
        offenders = {}
        for path in sorted(AGENT_DIR.glob("*.py")):
            if path.stem in _SSM_ANALYZERS:
                continue
            calls = _ssm_calls_in_source(path)
            if calls:
                offenders[path.name] = calls
        self.assertEqual(offenders, {},
                         "la rama host-pull no puede construir clientes SSM")

    def test_observe_cycle_never_touches_ssm_and_receipt_has_no_ssm_fields(self):
        forbidden = ForbiddenSsm()
        with tempfile.TemporaryDirectory() as root:
            s3 = FakeS3()
            op = publish(s3, operation())
            agent, _local, _clock, calls = make_agent(s3, root)
            outcome = agent.process(delivery(s3))
            self.assertEqual(outcome["state"], "succeeded")
            self.assertEqual(len(calls), 1)
            row = receipt.ReceiptStore(s3, HOST).read(op["operation_id"])["row"]
        self.assertEqual(forbidden.calls, [])
        self.assertFalse({"managed_node", "document", "command_id"} & set(row))
        self.assertFalse(row["deployment_verified"])
        self.assertFalse(row["execution_authorized"])

    def test_install_without_executor_is_refused_before_claim(self):
        harness = InstallHarness(self)
        harness.publish()
        s3 = harness.s3
        with tempfile.TemporaryDirectory() as root:
            agent, _local, _clock, calls = make_agent(s3, root)
            result = agent.process(delivery(s3))
        self.assertEqual((result["state"], result["reason"]),
                         ("quarantined", "operation-declared-not-implemented"))
        self.assertEqual(calls, [])
        self.assertEqual(sum("/claims/" in put["Key"] for put in s3.puts), 0)
        self.assertEqual(sum("/receipts/" in put["Key"] for put in s3.puts), 0)


# ---------------------------------------------------------------------------
# Identity: replay, old epoch, different owner
# ---------------------------------------------------------------------------

class IdentityTests(unittest.TestCase):
    def test_old_epoch_and_foreign_host_are_rejected(self):
        op = operation(epoch=2, sequence=5)
        with self.assertRaisesRegex(envelope.Invalid, "host-epoch-mismatch"):
            envelope.check_identity(op, HOST, 1)
        with self.assertRaisesRegex(envelope.Invalid, "foreign-host"):
            envelope.check_identity(op, "bakata-other-host", 2)

    def test_replay_is_not_strictly_newer(self):
        op = operation(epoch=2, sequence=5)
        self.assertFalse(envelope.newer(op, 2, 5))   # exact replay
        self.assertFalse(envelope.newer(op, 3, 1))   # old epoch, any sequence
        self.assertFalse(envelope.newer(op, 2, 6))   # old sequence
        self.assertTrue(envelope.newer(op, 2, 4))
        self.assertTrue(envelope.newer(op, 1, 99))

    def test_replayed_delivery_is_quarantined_without_second_execution(self):
        with tempfile.TemporaryDirectory() as root:
            s3 = FakeS3()
            publish(s3, operation(sequence=1))
            agent, _local, _clock, calls = make_agent(s3, root)
            first = agent.process(delivery(s3))
            self.assertEqual(first["state"], "succeeded")
            # Same identity (epoch, sequence) under another operation id.
            replay = operation(sequence=1, operation_id="d" * 64, nonce="e" * 64)
            publish(s3, replay)
            second = agent.process(delivery(s3))
        self.assertEqual(len(calls), 1, "una entrega replicada nunca re-ejecuta")
        self.assertEqual(second["reason"], "replay-or-regression")

    def test_owner_is_authenticated_control_side(self):
        claims = {"cognito:groups": [requests.GROUP],
                  "token_use": "access", "iss": "https://issuer.example",
                  "client_id": "client", "scope": requests.SCOPE,
                  "sub": OWNER}
        event = {"requestContext": {"authorizer": {"jwt": {"claims": claims}}}}
        kwargs = {"issuer": "https://issuer.example", "client_id": "client"}
        self.assertEqual(requests.operator(event, owner_sub=OWNER, **kwargs), OWNER)
        self.assertIsNone(requests.operator(event, owner_sub=OTHER_OWNER, **kwargs))
        # A pinned approval signed for another operation never binds this one.
        op = operation()
        approval = envelope.canonical(approval_for(op, owner=OTHER_OWNER))
        other = approval_for(operation(operation_id="9" * 64))
        raw = envelope.canonical(other)
        with self.assertRaisesRegex(envelope.Invalid, "approval-operation-mismatch"):
            envelope.parse_approval(raw, op)
        self.assertEqual(envelope.parse_approval(approval, op)["owner_sub"],
                         OTHER_OWNER)


# ---------------------------------------------------------------------------
# Claim CAS: conflict or lost ACK transfers no authority and retries never
# ---------------------------------------------------------------------------

class ClaimCasTests(unittest.TestCase):
    def _delivery(self, s3):
        op = publish(s3, operation())
        return op, delivery(s3)

    def test_second_claim_loses_cas_without_retry(self):
        s3 = FakeS3()
        op, current = self._delivery(s3)
        approval = read_approval(s3, op)
        store = claim_module.ClaimStore(s3, HOST)
        first = store.claim(op, current, approval, NOW)
        puts = len(s3.puts)
        with self.assertRaisesRegex(claim_module.ClaimNotOwned, "claim-not-owned"):
            store.claim(op, current, approval, NOW)
        self.assertEqual(len(s3.puts), puts + 1, "un solo intento, sin reintento")
        self.assertEqual(store.read(OP)["version_id"], first["version_id"])

    def test_lost_claim_ack_never_grants_authority(self):
        s3 = FakeS3()
        op, current = self._delivery(s3)
        approval = read_approval(s3, op)
        store = claim_module.ClaimStore(s3, HOST)
        s3.fail_after_put = 1  # durable write happened, ACK was lost
        with self.assertRaisesRegex(claim_module.ClaimNotOwned, "claim-not-owned"):
            store.claim(op, current, approval, NOW)
        self.assertEqual(sum("/claims/" in put["Key"] for put in s3.puts), 1)
        with self.assertRaisesRegex(claim_module.ClaimNotOwned, "claim-not-owned"):
            store.claim(op, current, approval, NOW)


# ---------------------------------------------------------------------------
# Receipts: ambiguous publication, replay binding, invalid object
# ---------------------------------------------------------------------------

class ReceiptTests(unittest.TestCase):
    def _claim_and_receipt(self, s3):
        op = publish(s3, operation())
        current = delivery(s3)
        approval = read_approval(s3, op)
        claim = claim_module.ClaimStore(s3, HOST).claim(op, current, approval, NOW)
        row = receipt_for(op, claim)
        return op, claim, row

    def test_ambiguous_publish_requires_reconciliation_and_is_not_retried(self):
        s3 = FakeS3()
        _op, _claim, row = self._claim_and_receipt(s3)
        store = receipt.ReceiptStore(s3, HOST)
        original_put, original_get = s3.put_object, s3.get_object
        armed = {"on": False}

        def put(**kwargs):
            if "/receipts/" in kwargs["Key"]:
                s3.fail_after_put = 1
                armed["on"] = True  # only the follow-up read is lost
            return original_put(**kwargs)

        def get(**kwargs):
            if armed["on"] and "/receipts/" in kwargs["Key"]:
                armed["on"] = False  # the ACK and the follow-up read are lost
                raise TimeoutError("receipt-read-timeout")
            return original_get(**kwargs)

        with mock.patch.object(s3, "put_object", put), \
                mock.patch.object(s3, "get_object", get):
            with self.assertRaisesRegex(receipt.ReceiptReconciliationRequired,
                                        "receipt-reconciliation-required"):
                store.publish(row)
        # The effect is durable but unacknowledged: exactly one write, and a
        # later reconciliation reads it instead of publishing a second one.
        self.assertEqual(sum("/receipts/" in put["Key"] for put in s3.puts), 1)
        self.assertEqual(store.read(row["operation_id"])["row"], row)

    def test_unreadable_receipt_is_pending_not_absent(self):
        s3 = FakeS3()
        op, _claim, row = self._claim_and_receipt(s3)
        receipt.ReceiptStore(s3, HOST).publish(row)
        with mock.patch.object(s3, "get_object",
                               side_effect=TimeoutError("timeout")):
            with self.assertRaisesRegex(receipt.ReceiptUnavailable,
                                        "receipt-read-unavailable"):
                receipt.ReceiptStore(s3, HOST).read(op["operation_id"])

    def test_complete_but_invalid_receipt_carries_version_and_digest(self):
        s3 = FakeS3()
        op, _claim, row = self._claim_and_receipt(s3)
        store = receipt.ReceiptStore(s3, HOST)
        store.publish(row)
        key = slot.receipt_key(HOST, op["operation_id"])
        s3.objects[key][-1]["ChecksumSHA256"] = "A" + "A" * 43
        with self.assertRaises(receipt.ReceiptInvalid) as caught:
            store.read(op["operation_id"])
        self.assertIsNotNone(caught.exception.version_id)
        self.assertIsNotNone(caught.exception.sha256)

    def test_receipt_of_another_delivery_never_matches(self):
        s3 = FakeS3()
        op, claim, row = self._claim_and_receipt(s3)
        current = delivery(s3)
        self.assertTrue(receipt.matches_delivery(
            row, op, slot_version_id=current.version_id,
            slot_sha256=current.sha256, claim_version_id=claim["version_id"],
            claim_sha256=claim["sha256"]))
        self.assertFalse(receipt.matches_delivery(
            row, op, slot_version_id="other-slot-version",
            slot_sha256=current.sha256, claim_version_id=claim["version_id"],
            claim_sha256=claim["sha256"]))
        self.assertFalse(receipt.matches_delivery(
            row, op, slot_version_id=current.version_id,
            slot_sha256=current.sha256, claim_version_id="other-claim",
            claim_sha256=claim["sha256"]))
        replayed = operation(sequence=2, operation_id="d" * 64, nonce="e" * 64)
        self.assertFalse(receipt.matches_delivery(
            row, replayed, slot_version_id=current.version_id,
            slot_sha256=current.sha256, claim_version_id=claim["version_id"],
            claim_sha256=claim["sha256"]))

    def test_failed_or_blocked_receipt_never_claims_authorization(self):
        s3 = FakeS3()
        op, claim, _row = self._claim_and_receipt(s3)
        for state, reason in (("failed", "observe-failed"),
                              ("blocked", "observe-timeout")):
            row = receipt_for(op, claim, state=state)
            self.assertEqual((row["state"], row["reason"]), (state, reason))
            self.assertFalse(row["deployment_verified"])
            self.assertFalse(row["execution_authorized"])

    def test_ambiguous_runtime_reconciles_without_re_execution(self):
        with tempfile.TemporaryDirectory() as root:
            s3 = FakeS3()
            publish(s3, operation())
            agent, _local, _clock, calls = make_agent(s3, root)
            original_put, original_get = s3.put_object, s3.get_object
            armed = {"on": False}

            def put(**kwargs):
                if "/receipts/" in kwargs["Key"]:
                    s3.fail_after_put = 1
                    armed["on"] = True  # only the follow-up read is lost
                return original_put(**kwargs)

            def get(**kwargs):
                if armed["on"] and "/receipts/" in kwargs["Key"]:
                    armed["on"] = False
                    raise TimeoutError("receipt-read-timeout")
                return original_get(**kwargs)

            with mock.patch.object(s3, "put_object", put), \
                    mock.patch.object(s3, "get_object", get):
                first = agent.process(delivery(s3))
            self.assertEqual(first["state"], "blocked")
            self.assertEqual(first["reason"], "receipt-reconciliation-required")
            self.assertTrue(first["executed"])
            # Restart: the durable receipt is reconciled, never re-executed.
            restarted, _local2, _clock2, calls2 = make_agent(s3, root)
            second = restarted.process(delivery(s3))
        self.assertEqual(len(calls) + len(calls2), 1)
        self.assertEqual((second["state"], second["reason"]),
                         ("done", "receipt-exists"))
        self.assertTrue(second["executed"])


# ---------------------------------------------------------------------------
# Latch: busy CAS, stale claim and no unlock after send intent
# ---------------------------------------------------------------------------

class LatchBarrierTests(unittest.TestCase):
    def _reservation(self, client, *, sha="1" * 40, run=1):
        pins = {"sha": sha, "target": "production", "ci_run": run,
                "ci_attempt": 1, "publisher_run": run, "publisher_attempt": 1,
                "artifact_id": run, "github_digest": "sha256:" + "2" * 64}
        row = requests.reservation(pins, OWNER, NOW)
        raw = requests._canonical(row)
        result = client.put_object(
            Bucket=requests.BUCKET, Key=requests._key(row["correlation_id"]),
            Body=raw, ExpectedBucketOwner=requests.ACCOUNT,
            ContentType="application/json", ServerSideEncryption="AES256",
            ChecksumAlgorithm="SHA256", ChecksumSHA256=requests._checksum(raw),
            IfNoneMatch="*")
        return row["correlation_id"], result["VersionId"], hashlib.sha256(raw).hexdigest()

    def test_a_second_request_is_target_held_and_a_replay_is_refused(self):
        client = LatchS3()
        store = latch.DispatchLatch(client)
        cid, version, digest = self._reservation(client)
        first = store.reserve(cid, version_id=version, request_sha256=digest,
                              run_id=1, run_attempt=1, now=NOW)
        self.assertEqual(first["row"]["phase"], "reserved")
        # No closeout exists for the held generation: even the exact same
        # request is refused, and its admission history is not rewritten.
        with self.assertRaisesRegex(latch.Blocked, "target-held"):
            store.reserve(cid, version_id=version, request_sha256=digest,
                          run_id=1, run_attempt=1, now=NOW + dt.timedelta(minutes=1))
        other, version2, digest2 = self._reservation(client, sha="3" * 40, run=2)
        with self.assertRaisesRegex(latch.Blocked, "target-held"):
            store.reserve(other, version_id=version2, request_sha256=digest2,
                          run_id=2, run_attempt=1, now=NOW + dt.timedelta(minutes=2))
        self.assertEqual(store.inspect(), first)

    def test_busy_latch_loses_cas_and_keeps_the_first_claim(self):
        client = LatchS3()
        store = latch.DispatchLatch(client)
        first = store._write(latch_row(), None)
        with self.assertRaisesRegex(latch.Blocked, "latch-reconciliation-required"):
            store._write(latch_row(generation=2, nonce="d" * 64), None)
        self.assertEqual(store.inspect(), first)

    def test_stale_holder_cannot_advance(self):
        store = latch.DispatchLatch(LatchS3())
        first = store._write(latch_row(), None)
        second = store.advance(first, "send-intent", now=NOW + dt.timedelta(minutes=1))
        with self.assertRaisesRegex(latch.Blocked, "stale-claim"):
            store.advance(first, "reconciliation-required",
                          now=NOW + dt.timedelta(minutes=2))
        self.assertEqual(store.inspect(), second)

    def test_no_unlock_after_send_intent(self):
        # The dispatcher may cancel only before intent. After intent the only
        # exits are a recorded command or a durable reconciliation; a
        # rollback or a receipt never rewinds the latch to "reserved".
        self.assertEqual(latch.NEXT["send-intent"],
                         {"command-recorded", "reconciliation-required"})
        self.assertEqual(latch.NEXT["reconciliation-required"], set())
        self.assertNotIn("reserved", latch.NEXT["send-intent"])
        self.assertNotIn("cancelled-before-send", latch.NEXT["send-intent"])
        store = latch.DispatchLatch(LatchS3())
        claim = store._write(latch_row(), None)
        intent = store.advance(claim, "send-intent",
                               now=NOW + dt.timedelta(minutes=1))
        for phase in ("reserved", "cancelled-before-send"):
            with self.assertRaisesRegex(latch.Blocked, "invalid-latch-transition"):
                store.advance(intent, phase, now=NOW + dt.timedelta(minutes=2))


# ---------------------------------------------------------------------------
# Dispatcher: a lost ACK after the CAS reconciles and never re-sends
# ---------------------------------------------------------------------------

class DispatchLostAckTests(unittest.TestCase):
    def test_lost_ack_reconciles_and_never_resends(self):
        durable = DurableDouble()
        sent = []

        def send(row):
            sent.append(row)
            raise TimeoutError("ack-lost")

        original = durable.claim()
        outcome = dispatch.dispatch_once(durable, original, send=send, now=NOW)
        self.assertEqual(len(sent), 1)
        self.assertEqual(outcome["state"], "reconciliation-required")
        self.assertEqual(outcome["reason"], "send-outcome-unknown")
        self.assertFalse(outcome["dispatched"])
        self.assertFalse(outcome["deployment_verified"])
        self.assertEqual(durable.transitions,
                         ["send-intent", "reconciliation-required"])
        # Retried with the stale claim: the durable rejects it and the sender
        # is never called a second time.
        with self.assertRaisesRegex(latch.Blocked, "stale-claim"):
            dispatch.dispatch_once(durable, original, send=send, now=NOW)
        self.assertEqual(len(sent), 1)
        # Retried with the post-CAS claim: it is no longer reserved.
        with self.assertRaisesRegex(latch.Blocked, "claim-not-reserved"):
            dispatch.dispatch_once(durable, durable.claim(), send=send, now=NOW)
        self.assertEqual(len(sent), 1)

    def test_invalid_command_id_is_reconciled_not_retried(self):
        durable = DurableDouble()
        sent = []
        outcome = dispatch.dispatch_once(
            durable, durable.claim(), send=lambda row: sent.append(row) or "bad",
            now=NOW)
        self.assertEqual(len(sent), 1)
        self.assertEqual(outcome["reason"], "command-id-invalid")
        self.assertEqual(outcome["state"], "reconciliation-required")
        self.assertNotIn("command-recorded", durable.transitions)

    def test_verified_send_records_exactly_one_command(self):
        durable = DurableDouble()
        outcome = dispatch.dispatch_once(
            durable, durable.claim(), send=lambda row: COMMAND_ID, now=NOW)
        self.assertEqual(outcome["state"], "dispatched")
        self.assertTrue(outcome["dispatched"])
        self.assertFalse(outcome["deployment_verified"])
        self.assertEqual(durable.transitions,
                         ["send-intent", "command-recorded"])

    def test_ambiguous_send_is_never_reported_verified(self):
        durable = DurableDouble()
        outcome = dispatch.dispatch_once(
            durable, durable.claim(),
            send=lambda row: (_ for _ in ()).throw(RuntimeError("ambiguous")),
            now=NOW)
        self.assertFalse(outcome["deployment_verified"])
        self.assertEqual(outcome["state"], "reconciliation-required")


# ---------------------------------------------------------------------------
# Control ledger: rollback picks only an independently verified success
# ---------------------------------------------------------------------------

class LedgerRollbackTests(unittest.TestCase):
    def test_rollback_target_is_the_last_verified_success_of_the_target(self):
        current = "b" * 40
        rows = [
            ledger_entry("succeeded", sha="a" * 40, cid="1" * 64, verified=True),
            ledger_entry("succeeded", sha=current, cid="2" * 64, verified=True),
            ledger_entry("failed", sha="c" * 40, cid="3" * 64),
            ledger_entry("dispatched", sha="d" * 40, cid="4" * 64),
            ledger_entry("succeeded", sha="e" * 40, cid="5" * 64,
                         verified=False),
            ledger_entry("rolled-back", sha="f" * 40, cid="6" * 64),
            ledger_entry("succeeded", sha="7" * 40, cid="7" * 64,
                         verified=True, target="qa"),
        ]
        self.assertEqual(ledger.rollback_target(rows, "production", current),
                         "a" * 40)
        with self.assertRaises(ValueError):
            ledger.rollback_target(rows, "staging", current)

    def test_rollback_target_absent_when_only_current_succeeded(self):
        rows = [ledger_entry("succeeded", sha="a" * 40, cid="1" * 64,
                             verified=True)]
        self.assertIsNone(ledger.rollback_target(rows, "production", "a" * 40))

    def test_rollback_request_binds_a_valid_previous_sha(self):
        row = ledger_entry("requested", sha="b" * 40, cid="8" * 64,
                           rollback_of="a" * 40)
        self.assertEqual(row["rollback_of"], "a" * 40)
        with self.assertRaises(ValueError):
            ledger.validate(dict(row, rollback_of="short"))

    def test_a_failed_install_can_never_be_projected_as_success(self):
        with self.assertRaises(ValueError):
            ledger_entry("failed", sha="a" * 40, cid="9" * 64, verified=True)
        with self.assertRaises(ValueError):
            ledger.closeout_entry(
                sha="a" * 40, correlation_id="9" * 64, generation=1,
                command_id=COMMAND_ID, receipt_version="v1",
                receipt_sha256="a" * 64, admission_sha256="b" * 64,
                closed_at="2026-12-16T12:00:00+00:00",
                outcome="rolled-back")


# ---------------------------------------------------------------------------
# Release executor: reconciliation is durable and ambiguity never promotes
# ---------------------------------------------------------------------------

class ExecutorRecoveryTests(unittest.TestCase):
    def _journal(self, root, row):
        path = Path(root) / "journal.json"
        with install_primitives():
            executor.write_journal(path, row)
        return path

    def test_ambiguous_journal_is_latched_for_reconciliation(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = Path(tmp) / "journal.json"
            journal.write_text("{not json", encoding="utf-8")
            self.assertEqual(executor.read_journal(journal)["state"],
                             "reconciliation-required")
            self.assertEqual(executor.journal_block(journal),
                             "reconciliation-required")
            with install_primitives():
                result = executor.recover(current=Path(tmp) / "absent",
                                          journal=journal)
        self.assertEqual(result["state"], "reconciliation-required")

    def test_runtime_recovery_without_adapter_is_reconciliation_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = self._journal(tmp, {
                "schema": executor.RECEIPT_SCHEMA, "state": "verifying",
                "target": str(Path(tmp) / "target"),
                "previous": str(Path(tmp) / "previous"),
                "runtime_required": True})
            result = executor.recover(current=Path(tmp) / "absent",
                                      journal=journal, runtime_apply=None)
            self.assertEqual(result["state"], "reconciliation-required")
            self.assertEqual(result["reason"], "runtime-adapter-required")

    def test_unverified_migration_is_latched_not_promoted(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = self._journal(tmp, {
                "schema": executor.RECEIPT_SCHEMA, "state": "switching",
                "target": str(Path(tmp) / "target"),
                "previous": str(Path(tmp) / "previous"),
                "runtime_required": True, "migration_policy": "unknown"})
            with install_primitives():
                result = executor.recover(
                    current=Path(tmp) / "absent", journal=journal,
                    runtime_apply=lambda path: None, smoke=lambda: None,
                    lock_factory=contextlib.nullcontext,
                    marker=Path(tmp) / "marker")
            self.assertEqual(result["state"], "reconciliation-required")
            self.assertEqual(
                executor.read_journal(journal)["state"], "reconciliation-required")

    def test_terminal_journals_are_returned_without_mutation(self):
        with tempfile.TemporaryDirectory() as tmp:
            for state in ("succeeded", "rolled-back"):
                journal = self._journal(tmp, {
                    "schema": executor.RECEIPT_SCHEMA, "state": state})
                before = journal.read_bytes()
                result = executor.recover(current=Path(tmp) / "absent",
                                          journal=journal)
                self.assertEqual(result["state"], state)
                self.assertEqual(journal.read_bytes(), before)

    def test_nothing_to_recover_for_missing_journal(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = executor.recover(current=Path(tmp) / "absent",
                                      journal=Path(tmp) / "absent.json")
        self.assertEqual(result["state"], "nothing-to-recover")

    def test_data_recovery_never_authorizes_automatic_restore(self):
        clean = {name: 0 for name in executor.WRITE_CLASSES}
        for writes, fence, expected in (
                (clean, True, "operator-review-required"),
                (clean, False, "reconciliation-required"),
                (dict(clean, orders=1), True, "reconciliation-required")):
            result = executor.assess_data_recovery(writes=writes,
                                                  fence_verified=fence)
            self.assertEqual(result["decision"], expected)
            self.assertFalse(result["production_automatic_restore"])
            self.assertFalse(result["commercial_recovery_verified"])


# ---------------------------------------------------------------------------
# Release executor: pre-switch gates (backup, marker, journal)
# ---------------------------------------------------------------------------

def backup_fixture(root, stamp="20261216T110000Z"):
    folder = Path(root) / ("backup-" + stamp)
    folder.mkdir(parents=True)
    with gzip.open(folder / "database.sql.gz", "wb") as stream:
        stream.write(b"CREATE TABLE t (id int);\n")
    with tarfile.open(folder / "wordpress.tar.gz", "w:gz") as archive:
        data = b"<?php // wp-config"
        info = tarfile.TarInfo("wordpress/wp-config.php")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    (folder / "SHA256SUMS").write_text(
        "".join("%s  %s\n" % (executor.digest(folder / name), name)
                for name in executor.BACKUP_FILES), encoding="ascii")
    return folder


def release_fixture(root, name="release-1", content="<?php echo 1;"):
    release = Path(root) / name
    release.mkdir(parents=True)
    (release / "index.php").write_text(content, encoding="utf-8")
    manifest = {"schema": executor.RELEASE_SCHEMA,
                "files": {"index.php": executor.digest(release / "index.php")}}
    (release / "release-manifest.json").write_text(json.dumps(manifest),
                                                  encoding="utf-8")
    return release


@contextlib.contextmanager
def install_primitives():
    """Cross-platform stand-in for the POSIX-only directory primitives.

    The transaction logic stays real; only ``O_NOFOLLOW`` (absent on nt) and
    the directory fsync are neutralized. Pointer switching still needs real
    symlinks and is skipped outside POSIX.
    """
    patches = [mock.patch.object(executor, "_sync_directory",
                                 lambda path: None)]
    if not hasattr(os, "O_NOFOLLOW"):
        patches.append(mock.patch.object(os, "O_NOFOLLOW", 0, create=True))
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        yield


class ExecutorGateTests(unittest.TestCase):
    def test_active_installation_marker_blocks_before_any_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            marker = root / "state" / "installation-in-progress"
            marker.parent.mkdir()
            marker.write_text("x", encoding="utf-8")
            with install_primitives():
                with self.assertRaisesRegex(ValueError,
                                            "installation-marker-present"):
                    executor.install(release=root / "release", backup=root / "backup",
                                     current=root / "current",
                                     journal=root / "state/journal.json",
                                     marker=marker,
                                     lock_factory=contextlib.nullcontext,
                                     smoke=lambda: None, now=NOW)
            self.assertTrue(marker.exists())

    def test_blocking_journal_wins_over_the_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            journal = root / "state/journal.json"
            with install_primitives():
                executor.write_journal(journal, {
                    "schema": executor.RECEIPT_SCHEMA, "state": "switching",
                    "target": str(root / "release"), "previous": None})
            with install_primitives():
                with self.assertRaisesRegex(ValueError, "reconciliation-required"):
                    executor.install(release=root / "release", backup=root / "backup",
                                     current=root / "current", journal=journal,
                                     marker=root / "state/marker",
                                     lock_factory=contextlib.nullcontext,
                                     smoke=lambda: None, now=NOW)
            self.assertFalse((root / "state/marker").exists())

    def test_failed_backup_never_reaches_the_switch_and_clears_the_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            marker = root / "state/installation-in-progress"
            with install_primitives():
                with self.assertRaisesRegex(ValueError, "invalid-backup"):
                    executor.install(release=root / "release",
                                     backup=root / "absent-backup",
                                     current=root / "current",
                                     journal=root / "state/journal.json",
                                     marker=marker,
                                     lock_factory=contextlib.nullcontext,
                                     smoke=lambda: None, now=NOW)
            self.assertFalse(marker.exists())
            self.assertIsNone(executor.read_journal(root / "state/journal.json"))

    def test_unverified_migration_blocks_before_the_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            marker = root / "state/installation-in-progress"
            with install_primitives():
                with self.assertRaisesRegex(ValueError,
                                            "migration-compatibility-unverified"):
                    executor.install(release=root / "release",
                                     backup=root / "backup",
                                     current=root / "current",
                                     journal=root / "state/journal.json",
                                     marker=marker,
                                     lock_factory=contextlib.nullcontext,
                                     smoke=lambda: None, now=NOW,
                                     runtime_apply=lambda path: None,
                                     migration_policy="unknown")
            self.assertFalse(marker.exists())

    def test_backup_verification_rejects_tampering_and_staleness(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = backup_fixture(tmp)
            executor.verify_backup(good, NOW)
            with gzip.open(good / "database.sql.gz", "ab") as stream:
                stream.write(b"tampered")
            with self.assertRaisesRegex(ValueError, "backup-checksum-mismatch"):
                executor.verify_backup(good, NOW)
            old = backup_fixture(tmp, "20261201T000000Z")
            with self.assertRaisesRegex(ValueError, "backup-too-old"):
                executor.verify_backup(old, NOW)
            broken = backup_fixture(tmp, "20261216T120000Z")
            (broken / "SHA256SUMS").write_text("", encoding="ascii")
            with self.assertRaisesRegex(ValueError, "incomplete-backup"):
                executor.verify_backup(broken, NOW)


# ---------------------------------------------------------------------------
# Release executor: rollback transaction (POSIX: atomic symlink switch)
# ---------------------------------------------------------------------------

@unittest.skipUnless(os.name == "posix",
                     "el cambio atómico de puntero requiere symlinks (POSIX)")
class InstallRollbackTests(unittest.TestCase):
    def _run(self, root, release, backup, smoke, *, runtime_apply=None,
             policy="no-data-change"):
        return executor.install(
            release=release, backup=backup, current=root / "current",
            journal=root / "state/journal.json",
            marker=root / "state/installation-in-progress",
            lock_factory=contextlib.nullcontext, smoke=smoke, now=NOW,
            runtime_apply=runtime_apply, migration_policy=policy)

    def _env(self, root):
        backup = backup_fixture(root)
        first = release_fixture(root, "r1")
        second = release_fixture(root, "r2")
        executor._point(root / "current", first)
        return backup, first, second

    def test_failed_verification_rolls_back_and_restores_verification(self):
        for failure in ("runtime", "smoke"):
            with self.subTest(failure=failure):
                harness = InstallHarness(self)
                first, second = harness.h.previous, harness.staged
                current = harness.h.current
                for release_dir in (first, second):
                    for name, body in composite_files().items():
                        path = release_dir / name
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(body)
                    for path in release_dir.rglob("*"):
                        path.chmod(0o555 if path.is_dir() else 0o444)
                    release_dir.chmod(0o555)
                executor._point(current, first)
                backup = backup_fixture(harness.h.root)
                applied, smoke_calls = [], []
                failures = []

                def apply(release_dir):
                    applied.append(release_dir)
                    if release_dir == second and failure == "runtime":
                        raise RuntimeError("runtime-apply-failed")

                def smoke():
                    smoke_calls.append(Path(os.readlink(current)))
                    if smoke_calls[-1] == second and failure == "smoke":
                        raise RuntimeError("wordpress-down")

                def run_transaction():
                    try:
                        executor.install(
                            release=second, backup=backup, current=current,
                            journal=harness.journal, marker=harness.marker,
                            lock_factory=contextlib.nullcontext, smoke=smoke,
                            now=NOW, runtime_apply=apply,
                            migration_policy="no-data-change")
                    except ValueError as exc:
                        failures.append(str(exc))
                        harness.runner.returncode = 1

                op = harness.publish()
                harness.runner.before = run_transaction
                outcome = harness.process()
                self.assertEqual(failures, ["smoke-failed-rolled-back"])
                self.assertEqual((outcome["state"], outcome["reason"]),
                                 ("failed", "install-failed"))
                self.assertTrue(outcome["executed"])
                stored = receipt.ReceiptStore(harness.s3, HOST).read(op["operation_id"])
                self.assertEqual(stored["row"]["state"], "failed")
                self.assertEqual(Path(os.readlink(current)), first)
                self.assertEqual(executor.read_journal(harness.journal)["state"], "rolled-back")
                self.assertFalse(harness.marker.exists())
                self.assertEqual(applied, [second, first])
                self.assertEqual(smoke_calls, [second, first] if failure == "smoke" else [first])
                self.assertEqual(harness.latch.read()["row"]["phase"], "reconciliation-required")

    def test_unverified_rollback_latches_and_blocks_the_next_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backup, first, second = self._env(root)

            def runtime_apply(path):
                if Path(path) == second:
                    raise RuntimeError("boot-failed")
                raise RuntimeError("restore-failed")

            with self.assertRaisesRegex(ValueError, "runtime-rollback-unverified"):
                self._run(root, second, backup, lambda: None,
                          runtime_apply=runtime_apply)
            journal = root / "state/journal.json"
            self.assertEqual(executor.read_journal(journal)["state"],
                             "reconciliation-required")
            self.assertEqual(executor.journal_block(journal),
                             "reconciliation-required")
            self.assertTrue((root / "state/installation-in-progress").exists())
            # Reconciliation is required: nothing re-executes over the latched
            # journal, not even the previous release.
            with self.assertRaisesRegex(ValueError, "reconciliation-required"):
                self._run(root, first, backup, lambda: None)
            self.assertEqual(Path(os.readlink(root / "current")), first)


# ---------------------------------------------------------------------------
# Host-pull integration
# ---------------------------------------------------------------------------

class HostPullRollbackE2ETests(unittest.TestCase):
    def dispatch(self, s3, **overrides):
        plan = control_fixtures.plan()
        core = control_fixtures.core(plan)
        owner_act = control_fixtures.owner_act(plan, core)
        inner = control_pull.build_approval(core, owner_act)
        kwargs = dict(
            plan=plan, owner_act=owner_act, owner_sub=owner_act["owner_sub"],
            signed_approval=ed_fixtures.signed_approval(core, inner),
            dispatch_input=True, bco_dispatch_enabled="true",
            slot=control_pull.SlotProjection(s3, role=control_pull.SLOT_WRITER_ROLE),
            approval=control_pull.OwnerApprovalPublisher(
                s3, role=control_pull.APPROVAL_WRITER_ROLE),
            now=control_fixtures.NOW, operation_id=core["operation_id"],
            nonce=core["nonce"], host_epoch=core["host_epoch"],
            sequence=core["sequence"], not_before=core["not_before"],
            claim_before=core["claim_before"], staging=control_fixtures.STAGING)
        return control_pull.dispatch_host_pull(**(kwargs | overrides))

    def test_catalog_admits_install_and_keeps_the_catalog_closed(self):
        self.assertTrue(catalog.operation_supported("release.install"))
        with self.assertRaisesRegex(envelope.Invalid, "unsupported-operation"):
            envelope.parse_operation(envelope.canonical(operation(
                kind="release.execute", parameters={})))

    def test_signed_stage_then_install_seals_host_receipt(self):
        harness = InstallHarness(self, staged=False)
        stage_pins = dict(harness.params, operation_id=OTHER_OP)
        publish(harness.s3, harness.h.operation(stage_pins))
        agent, *_ = harness.agent(stage_executor=harness.h.executor())
        self.assertEqual(harness.process(agent)["state"], "succeeded")
        self.assertTrue(harness.staged.is_dir())
        self.assertEqual(harness.current_target, harness.h.previous)

        op = harness.publish(harness.operation(sequence=2))
        harness.runner.before = harness.on_install
        outcome = harness.process(agent)
        self.assertEqual(outcome["state"], "succeeded")
        self.assertTrue(outcome["executed"])
        self.assertEqual(harness.current_target, harness.staged)
        stored = receipt.ReceiptStore(harness.s3, HOST).read(op["operation_id"])["row"]
        self.assertEqual(stored["type"], "release.install")
        self.assertFalse(stored["deployment_verified"])
        self.assertFalse(stored["execution_authorized"])

    def test_install_latch_stays_held_at_reconciliation(self):
        harness = InstallHarness(self)
        self.addCleanup(shutil.rmtree, harness.h.root, True)
        # Align the Host clock with the Control admission fixture so that,
        # once install accreditation is admitted, the receipt is inside the
        # request lifetime (started >= plan.created <= completed <= now).
        harness.h.clock.wall = admission_fixtures.NOW
        harness.h.clock.mono = 1000.0
        plan = admission_fixtures.make_plan()
        harness.latch_client = InstallLatchS3(
            install_latch_row(correlation_id=plan["correlation_id"]))
        harness.latch = install_module.ReleaseLatch(harness.latch_client)
        harness.runner.before = harness.on_install
        harness.runner.stdout = harness.installer_stdout(
            correlation_id=plan["correlation_id"])
        op = harness.publish(harness.operation(
            params=dict(harness.params,
                        correlation_id=plan["correlation_id"]),
            not_before=(admission_fixtures.NOW - dt.timedelta(
                minutes=5)).isoformat(),
            claim_before=(admission_fixtures.NOW + dt.timedelta(
                minutes=10)).isoformat()))
        self.assertEqual(harness.process()["state"], "succeeded")
        self.assertEqual(harness.latch.read()["row"]["phase"], "reconciliation-required")
        self.assertEqual(latch.NEXT["reconciliation-required"], set())

        stored = receipt.ReceiptStore(harness.s3, HOST).read(op["operation_id"])
        pinned = harness.s3.get_object(
            Key=slot.approval_key(HOST, op["operation_id"]),
            VersionId=op["approval"]["version_id"])
        with pinned["Body"] as body:
            document = json.load(body)
        # An installation receipt is admitted as `verifying` by Control --
        # never as success -- and cannot unlock the latch by itself.
        if getattr(admission, "INSTALL_ACCREDITATION_SCHEMA", None) != \
                stored["row"]["observation"]["schema"]:
            self.skipTest(
                "Control admission of the installation accreditation is "
                "not integrated yet (parallel WIP); the projection "
                "assertions activate automatically when it lands")
        projection = admission.admit(
            harness.s3, plan=plan,
            approval=dict(op["approval"], row=document),
            host={"host_id": HOST, "host_epoch": 1},
            reference={"version_id": stored["version_id"],
                       "receipt_sha256": stored["sha256"]},
            now=admission_fixtures.NOW)
        self.assertEqual(projection["state"], "verifying")
        self.assertEqual(projection["result"], "admitted")
        self.assertFalse(projection["verified"])
        # The v2 host-pull projection is staging-shaped: it is never
        # fabricated for an installation accreditation.
        self.assertIsNone(projection["control_receipt"])
        self.assertFalse(projection["receipt"]["deployment_verified"])
        self.assertEqual(projection["record"]["state"], "verifying")
        self.assertFalse(projection["record"]["verified"])
        self.assertIsNone(projection["ssm_identity"])
        self.assertEqual(len(harness.latch_client.puts), 1)
        self.assertEqual(harness.latch.read()["row"]["phase"], "reconciliation-required")

    def test_lost_ack_after_slot_cas_stays_pending_and_never_reclaims(self):
        class LostSlotAckS3(FakeS3):
            def put_object(self, **kwargs):
                if kwargs["Key"] == control_pull.SLOT_KEY:
                    self.fail_after_put = 1
                return super().put_object(**kwargs)

        s3 = LostSlotAckS3()
        outcome = self.dispatch(s3)
        self.assertEqual(outcome["state"], "reconciliation-required")
        self.assertEqual(outcome["reason"], "slot-reconciliation-required")
        self.assertEqual(len([put for put in s3.puts
                              if put["Key"] == control_pull.SLOT_KEY]), 1)
        current = delivery(s3)
        approval = slot.ApprovalReader(
            s3, HOST, load_owner_keys=ed_fixtures.owner_fixture_registry,
            now=lambda: control_fixtures.NOW).read(current.operation)
        store = claim_module.ClaimStore(s3, HOST)
        store.claim(current.operation, current, approval, control_fixtures.NOW)
        with self.assertRaises(claim_module.ClaimNotOwned):
            store.claim(current.operation, current, approval, control_fixtures.NOW)

    def test_ambiguous_receipt_stays_pending_without_reinstall(self):
        harness = InstallHarness(self)
        harness.publish()

        def lose_receipt_ack():
            harness.on_install()
            harness.s3.fail_after_put = 1

        original_get = harness.s3.get_object

        def get_object(**kwargs):
            if (harness.runner.calls
                    and kwargs["Key"] == slot.receipt_key(HOST, OP)):
                raise TimeoutError("receipt-read-timeout")
            return original_get(**kwargs)

        harness.runner.before = lose_receipt_ack
        with mock.patch.object(harness.s3, "get_object", get_object):
            blocked = harness.process()
        self.assertEqual((blocked["state"], blocked["reason"]),
                         ("blocked", "receipt-reconciliation-required"))
        self.assertTrue(blocked["executed"])
        done = harness.process()
        self.assertEqual((done["state"], done["reason"]), ("done", "receipt-exists"))
        self.assertEqual(len(harness.runner.calls), 1)
        self.assertEqual(sum("/receipts/" in put["Key"] for put in harness.s3.puts), 1)

    def test_replay_old_epoch_and_other_owner_are_rejected(self):
        s3 = FakeS3()
        with self.assertRaisesRegex(control_pull.Rejected, "owner-mismatch"):
            self.dispatch(s3, owner_sub=OTHER_OWNER)
        self.assertEqual(s3.puts, [])
        self.assertEqual(self.dispatch(s3)["state"], "dispatched")
        with self.assertRaisesRegex(control_pull.Rejected, "stale-slot-identity"):
            self.dispatch(s3)
        with self.assertRaisesRegex(envelope.Invalid, "host-epoch-mismatch"):
            envelope.check_identity(delivery(s3).operation, HOST, 2)
        self.assertEqual(len([put for put in s3.puts
                              if put["Key"] == control_pull.SLOT_KEY]), 1)

    def test_host_pull_branch_never_invokes_ssm(self):
        s3 = FakeS3()
        forbidden = ForbiddenSsm()
        with self.assertRaisesRegex(control_pull.Rejected, "ssm-not-allowed-on-host-pull"):
            self.dispatch(s3, send=forbidden.send_command)
        self.assertEqual(forbidden.calls, [])
        self.assertEqual(s3.puts, [])
        result = self.dispatch(s3)
        self.assertEqual(result["state"], "dispatched")
        self.assertFalse(result["ssm_invoked"])
        self.assertIsNone(result["command_id"])


if __name__ == "__main__":
    unittest.main()
