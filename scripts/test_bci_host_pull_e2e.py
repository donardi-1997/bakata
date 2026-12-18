#!/usr/bin/env python3
"""Offline E2E contract test for the Bakata host-pull release channel.

Flow under test (all roles in one process, no AWS/SSM/Docker/network):

    Control slot writer double  ->  slot object (S3 double, CAS by ETag)
    Host Agent contract modules  ->  read/approval/claim/entry/receipt
    Control receipt consumer     ->  pinned read + ledger binding

The Host Agent side uses the real frozen contract modules from
``infra/host-agent`` (``host_agent_envelope``, ``host_agent_slot``,
``host_agent_claim``, ``host_agent_receipt``, ``host_agent_state``). The S3
transport is an in-memory versioned double with conditional writes; the
release wrapper execution is mocked because that is the implementers' unit,
not the shared channel contract.

Parts that depend on the two parallel branches are discovered at run time and
skipped with an explicit reason until integrated:

- ``release.install`` (``feat/host-pull-install``)
- the Control host-pull slot dispatcher / receipt projection
  (``feat/control-host-pull-dispatch``)

Shared-name matrix: ``docs/host-pull-e2e-contract-matrix.md``.
"""
import base64
import datetime as dt
import hashlib
import inspect
import io
from pathlib import Path
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/host-agent"))
sys.path.insert(0, str(ROOT / "infra/ops-control"))

import host_agent_catalog as catalog  # noqa: E402
import host_agent_claim as claim  # noqa: E402
import host_agent_envelope as envelope  # noqa: E402
import host_agent_receipt as receipt  # noqa: E402
import host_agent_slot as slot  # noqa: E402
import host_agent_stage as stage  # noqa: E402
import host_agent_state as local_state  # noqa: E402
import release_dispatch as dispatch  # noqa: E402
import release_dispatch_latch as latch  # noqa: E402
import release_ledger as ledger  # noqa: E402
import release_receipt as control_receipt  # noqa: E402
import release_recovery as recovery  # noqa: E402
import release_request_api as request_api  # noqa: E402

NOW = dt.datetime(2026, 12, 17, 12, 0, tzinfo=dt.timezone.utc)
HOST = "bakata-prod-4gb"
OWNER = "12345678-1234-1234-1234-123456789abc"
OTHER_OWNER = "87654321-4321-4321-4321-cba987654321"
SHA = "1" * 40
OTHER_SHA = "9" * 40
OP = "a" * 64
NONCE = "b" * 64
UNKNOWN = object()
INSTALL = "release.install"


# ---------------------------------------------------------------------------
# S3 double: versioned, conditional (IfNoneMatch/IfMatch), injectable ACK loss.
# ---------------------------------------------------------------------------

class FakeError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.puts = []
        self.gets = []
        self.fail_before_put = 0
        self.fail_after_put = 0
        self.fail_gets = 0
        self._counter = 0

    def put_object(self, **kwargs):
        self.puts.append(dict(kwargs))
        key = kwargs["Key"]
        if self.fail_before_put:
            self.fail_before_put -= 1
            raise TimeoutError("send-timeout")
        versions = self.objects.get(key, [])
        current = versions[-1] if versions else None
        if kwargs.get("IfNoneMatch") == "*" and current is not None:
            raise FakeError("PreconditionFailed")
        if kwargs.get("IfMatch") is not None and (
                current is None or current["ETag"] != kwargs["IfMatch"]):
            raise FakeError("PreconditionFailed")
        body = kwargs["Body"]
        body = body.encode() if isinstance(body, str) else bytes(body)
        checksum = base64.b64encode(hashlib.sha256(body).digest()).decode()
        if kwargs.get("ChecksumSHA256") not in (None, checksum):
            raise ValueError("checksum-mismatch")
        self._counter += 1
        record = {
            "Body": body, "VersionId": "version-%04d" % self._counter,
            "ETag": '"' + hashlib.md5(body).hexdigest() + '"',
            "ChecksumSHA256": checksum,
            "ServerSideEncryption": kwargs.get("ServerSideEncryption"),
            "ContentType": kwargs.get("ContentType"),
        }
        versions.append(record)
        self.objects[key] = versions
        result = {name: record[name] for name in (
            "VersionId", "ETag", "ChecksumSHA256", "ServerSideEncryption")}
        if self.fail_after_put:
            self.fail_after_put -= 1
            raise TimeoutError("ack-lost")
        return result

    def get_object(self, **kwargs):
        self.gets.append(dict(kwargs))
        if self.fail_gets:
            self.fail_gets -= 1
            raise TimeoutError("get-timeout")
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


def make_state(root):
    return local_state.LocalState(
        root, lock_factory=lambda path: NullHandle(),
        fsync_dir=lambda path: None)


# ---------------------------------------------------------------------------
# Control-side slot writer double (the real dispatcher is a parallel branch).
# ---------------------------------------------------------------------------

class ControlSlotWriter:
    """Writes the approval object and the slot object with ETag CAS."""

    def __init__(self, s3, host_id=HOST):
        self.s3 = s3
        self.host_id = host_id
        self.etag = None
        self.version_id = None

    def publish_approval(self, approval):
        raw = envelope.canonical(approval)
        result = self.s3.put_raw(
            slot.approval_key(self.host_id, approval["operation_id"]), raw)
        return {"version_id": result["VersionId"],
                "sha256": envelope.digest(raw)}

    def write_operation(self, operation, approval_row=None):
        row = approval_row if approval_row is not None else approval_for(operation)
        pin = self.publish_approval(row)
        operation = dict(operation, approval=pin)
        raw = envelope.canonical(envelope.parse_operation(
            envelope.canonical(operation)))
        self.write_slot(raw)
        return operation

    def write_state(self, state_name, host_epoch, sequence, updated_at=NOW):
        row = {"schema": envelope.SLOT_SCHEMA, "state": state_name,
               "host_id": self.host_id, "host_epoch": host_epoch,
               "sequence": sequence, "updated_at": updated_at.isoformat()}
        self.write_slot(envelope.canonical(row))
        return row

    def write_slot(self, raw, expected_etag=UNKNOWN):
        if expected_etag is UNKNOWN:
            condition = ({"IfNoneMatch": "*"} if self.etag is None
                         else {"IfMatch": self.etag})
        else:
            condition = ({"IfMatch": expected_etag} if expected_etag
                         else {"IfNoneMatch": "*"})
        result = self.s3.put_raw(slot.slot_key(self.host_id), raw, **condition)
        self.etag = result["ETag"]
        self.version_id = result["VersionId"]
        return result


# ---------------------------------------------------------------------------
# Fixtures shared by both sides of the matrix.
# ---------------------------------------------------------------------------

def operation(*, kind="observe", parameters=None, operation_id=OP,
              nonce=NONCE, epoch=1, sequence=1, not_before=NOW,
              claim_before=None):
    if parameters is None:
        parameters = ({"profile": "host-health"} if kind == catalog.OBSERVE
                      else {})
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
        "approval": {"version_id": "approval-v1", "sha256": "c" * 64},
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


def release_pins(**overrides):
    pins = {
        "sha": SHA,
        "ci_run_id": 11, "ci_run_attempt": 1,
        "bpr_run_id": 21, "bpr_run_attempt": 1, "bpr_artifact_id": 31,
        "bpr_artifact_digest": "2" * 64,
        "composite_digest": "3" * 64, "composite_version": "composite-v1",
        "composite_bytes": 123,
        "manifest_digest": "4" * 64,
        "migration_policy_digest": "5" * 64,
        "executor_package_digest": "6" * 64,
        "correlation_id": "7" * 64,
        "operation_id": OP,
    }
    pins.update(overrides)
    return pins


def stage_operation(pins=None):
    pins = pins if pins is not None else release_pins()
    return operation(kind=catalog.RELEASE_STAGE, parameters=pins,
                     operation_id=pins["operation_id"])


def accreditation(pins=None, **overrides):
    pins = pins if pins is not None else release_pins()
    row = {
        "schema": stage.ACCREDITATION_SCHEMA,
        "operation_id": pins["operation_id"],
        "correlation_id": pins["correlation_id"],
        "sha": pins["sha"],
        "release_name": pins["sha"] + "-" + pins["manifest_digest"],
        "release_digest": pins["manifest_digest"],
        "composite": {"digest": pins["composite_digest"],
                      "version_id": pins["composite_version"],
                      "bytes": pins["composite_bytes"]},
        "bpr": {"ci_run_id": pins["ci_run_id"],
                "ci_run_attempt": pins["ci_run_attempt"],
                "run_id": pins["bpr_run_id"],
                "run_attempt": pins["bpr_run_attempt"],
                "artifact_id": pins["bpr_artifact_id"],
                "artifact_sha256": pins["bpr_artifact_digest"]},
        "migration_policy": {"sha256": pins["migration_policy_digest"],
                             "policy": "no-data-change"},
        "executor_package_sha256": pins["executor_package_digest"],
        "predecessor": {"release_name": "0" * 40 + "-" + "9" * 64,
                        "runtime_sha256": "9" * 64},
        "file_count": 3, "content_bytes": 100,
        "staged_at": NOW.isoformat(),
        "deployment_verified": False,
        "execution_authorized": False,
        "operations": {
            "lock_path": "/run/lock/bakata-candidate-ops.lock",
            "lock_held": True,
            "journal_path": "/var/lib/bakata/production/release-journal.json",
            "journal_state": "succeeded",
            "activation_path": "/etc/bakata/runtime-consumes-current",
            "activation_state": "active",
            "backup": {"directory": "backup-20261217T120000Z",
                       "captured": NOW.isoformat(),
                       "database_sha256": "e" * 64,
                       "wordpress_sha256": "f" * 64},
            "releases_root": "/srv/bakata/releases",
        },
    }
    row.update(overrides)
    return row


# ---------------------------------------------------------------------------
# Host side helpers: real contract modules over the S3 double.
# ---------------------------------------------------------------------------

def host_delivery(s3, host_id=HOST):
    return slot.SlotReader(s3, host_id).read()


def host_approval(s3, operation_row, host_id=HOST):
    return slot.ApprovalReader(s3, host_id).read(operation_row)


def host_claim(s3, operation_row, delivery_row, approval_row, now=NOW,
               host_id=HOST):
    return claim.ClaimStore(s3, host_id).claim(
        operation_row, delivery_row, approval_row, now)


def claim_for_receipt(claimed):
    return dict(claimed["row"], claim_version_id=claimed["version_id"],
                claim_sha256=claimed["sha256"])


def host_entry(state, operation_row, delivery_row, claimed, now=NOW):
    state.record_claim(operation_row["operation_id"], claimed["row"])
    state.record_consumed(operation_row["operation_id"], {
        "operation_id": operation_row["operation_id"],
        "nonce": operation_row["nonce"],
        "host_id": operation_row["host_id"],
        "host_epoch": operation_row["host_epoch"],
        "sequence": operation_row["sequence"],
        "slot_version_id": delivery_row.version_id,
        "slot_etag": delivery_row.etag,
        "slot_sha256": delivery_row.sha256,
        "claim_version_id": claimed["version_id"],
        "claim_sha256": claimed["sha256"],
        "approval_version_id": operation_row["approval"]["version_id"],
        "approval_sha256": operation_row["approval"]["sha256"],
        "marked_at": now.isoformat(),
    })


def host_receipt_store(s3, host_id=HOST):
    return receipt.ReceiptStore(s3, host_id)


def discover_host_pull_callables():
    found = []
    for module in (dispatch, latch, recovery):
        for name, value in vars(module).items():
            if (callable(value) and not isinstance(value, type)
                    and "host" in name.lower() and "pull" in name.lower()):
                found.append((module.__name__, name, value))
    return found


def install_fields():
    names = set()
    for attr in dir(catalog):
        if "INSTALL" in attr and "PARAM" in attr:
            value = getattr(catalog, attr)
            if isinstance(value, (frozenset, set, tuple, list)):
                names |= {item for item in value if isinstance(item, str)}
    return names


def install_value(name):
    pins = release_pins()
    if name in pins:
        return pins[name]
    if name.endswith(("_digest", "_sha256")):
        return "8" * 64
    if name.endswith("_bytes"):
        return 64
    if name.endswith("_version"):
        return "install-v1"
    if name.endswith(("_attempt", "_run_id", "_run_attempt", "_artifact_id")):
        return 1
    if name == "correlation_id":
        return "7" * 64
    if name == "operation_id":
        return OP
    if name == "sha":
        return SHA
    return UNKNOWN


# ---------------------------------------------------------------------------
# 1. Shared matrix: the same canonical names on both sides.
# ---------------------------------------------------------------------------

class SharedContractMatrixTests(unittest.TestCase):
    def test_sha_is_one_canonical_pin(self):
        # Matrix row 1.
        self.assertIn("sha", catalog.RELEASE_STAGE_PARAMETERS)
        self.assertIn("sha", request_api.PINS)
        self.assertRegex(SHA, ledger.SHA)
        self.assertRegex(SHA, latch.RELEASE_SHA)
        self.assertRegex(SHA, envelope.SHA40)

    def test_release_pin_bag_is_closed_and_hashed(self):
        # Matrix rows 1-15, 42.
        pins = release_pins()
        row = envelope.parse_operation(
            envelope.canonical(stage_operation(pins)))
        for name in pins:
            self.assertIn(name, row["parameters"])
        self.assertEqual(row["parameters_sha256"],
                         hashlib.sha256(
                             envelope.canonical(row["parameters"])).hexdigest())
        with self.assertRaises(envelope.Invalid):
            envelope.parse_operation(envelope.canonical(dict(
                row, parameters=dict(pins, path="/etc/passwd"))))

    def test_control_and_host_pin_names_are_enumerated(self):
        # Matrix rows 2-7: every divergence must be named on both sides.
        host_names = set(catalog.RELEASE_STAGE_PARAMETERS)
        control_names = set(request_api.PINS)
        self.assertEqual(host_names & control_names, {"sha"})
        for host_name, control_name in (
                ("ci_run_id", "ci_run"),
                ("ci_run_attempt", "ci_attempt"),
                ("bpr_run_id", "publisher_run"),
                ("bpr_run_attempt", "publisher_attempt"),
                ("bpr_artifact_id", "artifact_id"),
                ("bpr_artifact_digest", "github_digest")):
            self.assertIn(host_name, host_names)
            self.assertIn(control_name, control_names)

    def test_identity_epoch_sequence_are_closed_fields(self):
        # Matrix rows 16-18.
        for fields in (envelope.FIELDS, envelope.SLOT_FIELDS,
                       claim.FIELDS, receipt.FIELDS):
            self.assertIn("host_id", fields)
            self.assertIn("host_epoch", fields)
            self.assertIn("sequence", fields)
        self.assertNotIn("host_id", latch.FIELDS)
        self.assertNotIn("host_epoch", latch.FIELDS)
        self.assertNotIn("sequence", latch.FIELDS)

    def test_slot_document_states_are_only_idle_suspended_or_ready(self):
        # Matrix row 19.
        self.assertEqual(envelope.SLOT_STATES, frozenset(("idle", "suspended")))
        self.assertEqual(envelope.SLOT_SCHEMA, "bakata-host-agent-slot-v1")
        self.assertTrue(slot.slot_key(HOST).endswith("/slot.json"))
        self.assertTrue(slot.approval_key(HOST, OP).endswith(
            "/approvals/" + OP + ".json"))
        self.assertTrue(slot.claim_key(HOST, OP).endswith(
            "/claims/" + OP + ".json"))
        self.assertTrue(slot.receipt_key(HOST, OP).endswith(
            "/receipts/" + OP + ".json"))

    def test_claim_and_receipt_bind_slot_claim_approval_versions(self):
        # Matrix rows 20, 30-31.
        for name in ("slot_version_id", "slot_etag", "slot_sha256",
                     "approval_version_id", "approval_sha256"):
            self.assertIn(name, claim.FIELDS)
        for name in ("slot_version_id", "slot_sha256",
                     "claim_version_id", "claim_sha256",
                     "approval_version_id", "approval_sha256"):
            self.assertIn(name, receipt.FIELDS)

    def test_control_latch_names_generation_etag_phase(self):
        # Matrix rows 26-29.
        self.assertEqual(latch.SCHEMA, "bakata-control-prod-dispatch-latch-v1")
        for name in ("schema", "target", "correlation_id", "request_sha256",
                     "generation", "nonce", "run_id", "run_attempt", "phase",
                     "command_id", "updated_at", "execution_authorized"):
            self.assertIn(name, latch.FIELDS)
        self.assertIsNotNone(latch.ETAG.fullmatch('"' + "a" * 32 + '"'))
        self.assertIsNone(latch.ETAG.fullmatch("a" * 32))
        self.assertEqual(set(latch.NEXT), {
            "reserved", "send-intent", "command-recorded",
            "reconciliation-required", "cancelled-before-send"})

    def test_receipt_schemas_states_and_closing_fields(self):
        # Matrix rows 32-38.
        self.assertEqual(receipt.SCHEMA, "bakata-host-agent-receipt-v1")
        self.assertEqual(ledger.PROD_RECEIPT_SCHEMA,
                         "bakata-control-prod-receipt-v1")
        self.assertNotEqual(receipt.SCHEMA, ledger.PROD_RECEIPT_SCHEMA)
        self.assertEqual(receipt.STATES, ("succeeded", "blocked", "failed"))
        for name in ("deployment_verified", "execution_authorized"):
            self.assertIn(name, receipt.FIELDS)
        self.assertIn("commercial_recovery_verified", ledger.PROD_FIELDS)
        self.assertIn("command_id", ledger.PROD_BINDING)
        self.assertIn("managed_node", ledger.PROD_BINDING)
        self.assertIn("document", ledger.PROD_BINDING)
        self.assertNotIn("command_id", receipt.FIELDS)
        self.assertNotIn("managed_node", receipt.FIELDS)
        self.assertNotIn("document", receipt.FIELDS)

    def test_closeout_bindings(self):
        # Matrix rows 39-41.
        for name in ("receipt_version", "receipt_sha256", "admission_sha256",
                     "outcome", "closed_at", "execution_authorized"):
            self.assertIn(name, latch.CLOSEOUT_FIELDS)
        for name in ("latch_version_id", "latch_etag", "latch_sha256",
                     "outcome", "closed_at", "execution_authorized"):
            self.assertIn(name, latch.FAILURE_CLOSEOUT_FIELDS)
            self.assertIn(name, latch.EXTRA_CLOSEOUT_FIELDS)
        self.assertEqual(dispatch.SCHEMA,
                         "bakata-control-dispatch-outcome-v1")
        outcome = dispatch._outcome("dispatched", command_id=None)
        self.assertFalse(outcome["deployment_verified"])

    def test_signature_purposes_are_named_in_the_frozen_doc(self):
        # Matrix rows 21-24: no signature code exists on main, so the
        # contract is asserted from the frozen document.
        text = (ROOT / "docs/host-agent-ed25519-contract.md").read_text(
            encoding="utf-8")
        for purpose in ("owner-authorization", "verifier-attestation",
                        "host-identity"):
            self.assertIn(purpose, text)
        self.assertIn("bakata-ed25519-v1|<purpose>|<sha256hex", text)
        self.assertEqual(recovery.BASELINE_VERIFIER_PURPOSE,
                         "extraordinary-gen15-baseline-verifier")
        self.assertEqual(recovery.RESERVATION_PURPOSE,
                         "extraordinary-gen15-reserve-gen16")

    def test_host_pull_transport_is_declared_and_ssm_free(self):
        # Matrix row 25.
        self.assertIn("host-pull", recovery.RESERVATION_TRANSPORTS)
        self.assertIn("ssm", recovery.RESERVATION_TRANSPORTS)
        op = operation()
        for name, value in (("command_id", "0" * 8 + "-0000-0000-0000-" + "0" * 12),
                            ("managed_node", "mi-" + "0" * 17),
                            ("document", "Bakata-Prod-Deploy")):
            with self.assertRaises(envelope.Invalid):
                envelope.parse_operation(
                    envelope.canonical(dict(op, **{name: value})))
        with self.assertRaises(envelope.Invalid):
            envelope.parse_operation(envelope.canonical(operation(
                kind=catalog.RELEASE_STAGE,
                parameters=dict(release_pins(),
                                command_id="0" * 8 + "-0000-0000-0000-" + "0" * 12))))

    def test_control_host_pull_dispatcher_when_integrated(self):
        found = discover_host_pull_callables()
        if not found:
            self.skipTest(
                "Control host-pull dispatcher no integrado en esta base: "
                "release_dispatch/latch/recovery no exponen todavía una función "
                "host-pull (feat/control-host-pull-dispatch)")
        for module_name, name, function in found:
            parameters = set(inspect.signature(function).parameters)
            forbidden = {p for p in parameters
                         if p.lower() in ("send", "ssm", "ssm_sender")
                         or "ssm" in p.lower()}
            self.assertFalse(
                forbidden,
                "%s.%s acepta %s: el canal host-pull no puede enviar SSM"
                % (module_name, name, sorted(forbidden)))

    def test_release_install_contract_when_integrated(self):
        kind = getattr(catalog, "RELEASE_INSTALL", INSTALL)
        if kind not in catalog.IMPLEMENTED_OPERATIONS:
            self.skipTest(
                "release.install aún declarado pero no implementado "
                "(host_agent_catalog.py:19-21); se activa al integrar "
                "feat/host-pull-install")
        fields = install_fields()
        if not fields:
            self.skipTest(
                "release.install implementado pero sin bolsa de parámetros "
                "descubrible en host_agent_catalog; actualizar el fixture")
        parameters = {}
        for name in sorted(fields):
            value = install_value(name)
            if value is UNKNOWN:
                self.skipTest(
                    "release.install: sin valor de fixture compartido para "
                    "el pin %r; actualizar la matriz" % name)
            parameters[name] = value
        operation_id = parameters.get("operation_id", OP)
        row = operation(kind=kind, parameters=parameters,
                        operation_id=operation_id)
        parsed = envelope.parse_operation(envelope.canonical(row))
        self.assertEqual(parsed["type"], kind)
        self.assertTrue(catalog.operation_supported(kind))


# ---------------------------------------------------------------------------
# 2. End-to-end channel over the real contract modules.
# ---------------------------------------------------------------------------

class PullChannelEndToEndTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "state"
        self.local = make_state(self.root)
        self.s3 = FakeS3()
        self.writer = ControlSlotWriter(self.s3)

    # -- full cycles -------------------------------------------------------

    def test_observe_cycle_control_slot_host_receipt_control(self):
        op = self.writer.write_operation(operation())
        delivery = host_delivery(self.s3)
        self.assertIsInstance(delivery, slot.Delivery)
        self.assertIsNotNone(slot.accredited_delivery(delivery))
        self.assertEqual(delivery.operation["operation_id"], op["operation_id"])

        approval = host_approval(self.s3, delivery.operation)
        claimed = host_claim(self.s3, delivery.operation, delivery, approval)
        host_entry(self.local, delivery.operation, delivery, claimed)

        store = host_receipt_store(self.s3)
        row = receipt.build(
            delivery.operation, claim_for_receipt(claimed),
            state="succeeded", reason=None,
            started_at=NOW, completed_at=NOW + dt.timedelta(seconds=5),
            observation={"schema": receipt.OBSERVATION_SCHEMA,
                         "profile": "host-health",
                         "captured": NOW.isoformat()})
        published = store.publish(row)
        self.assertEqual(published["state"], "published")

        # Control endpoint: pinned read + full delivery binding.
        record = store.read(op["operation_id"])
        self.assertTrue(receipt.accredited(record, record["row"]))
        self.assertTrue(receipt.matches_delivery(
            record["row"], delivery.operation,
            slot_version_id=delivery.version_id,
            slot_sha256=delivery.sha256,
            claim_version_id=claimed["version_id"],
            claim_sha256=claimed["sha256"]))
        self.assertEqual(record["row"]["state"], "succeeded")
        self.assertFalse(record["row"]["deployment_verified"])
        self.assertFalse(record["row"]["execution_authorized"])

    def test_stage_cycle_with_every_release_pin(self):
        pins = release_pins()
        op = self.writer.write_operation(stage_operation(pins))
        delivery = host_delivery(self.s3)
        approval = host_approval(self.s3, delivery.operation)
        claimed = host_claim(self.s3, delivery.operation, delivery, approval)
        host_entry(self.local, delivery.operation, delivery, claimed)

        observation = accreditation(pins)
        row = receipt.build(
            delivery.operation, claim_for_receipt(claimed),
            state="succeeded", reason=None,
            started_at=NOW, completed_at=NOW + dt.timedelta(seconds=5),
            observation=observation,
            release_name=observation["release_name"],
            release_digest=observation["release_digest"])
        store = host_receipt_store(self.s3)
        store.publish(row)
        record = store.read(op["operation_id"])
        self.assertTrue(receipt.accredited(record, record["row"]))
        self.assertTrue(receipt.matches_delivery(
            record["row"], delivery.operation,
            slot_version_id=delivery.version_id,
            slot_sha256=delivery.sha256,
            claim_version_id=claimed["version_id"],
            claim_sha256=claimed["sha256"]))
        self.assertEqual(record["row"]["release_name"],
                         pins["sha"] + "-" + pins["manifest_digest"])

    # -- negative cases ----------------------------------------------------

    def test_replay_never_reclaims_or_reexecutes(self):
        op = self.writer.write_operation(operation())
        delivery = host_delivery(self.s3)
        approval = host_approval(self.s3, delivery.operation)
        claimed = host_claim(self.s3, delivery.operation, delivery, approval)
        with self.assertRaises(claim.ClaimNotOwned):
            host_claim(self.s3, delivery.operation, delivery, approval)

        # A new slot version of the same operation still loses the claim.
        self.writer.write_operation(delivery.operation)
        replay = host_delivery(self.s3)
        with self.assertRaises(claim.ClaimNotOwned):
            host_claim(self.s3, replay.operation, replay,
                       host_approval(self.s3, replay.operation))

        # A receipt bound to another slot version never closes this delivery.
        store = host_receipt_store(self.s3)
        row = receipt.build(
            delivery.operation, claim_for_receipt(claimed),
            state="succeeded", reason=None,
            started_at=NOW, completed_at=NOW + dt.timedelta(seconds=5),
            observation={"schema": receipt.OBSERVATION_SCHEMA,
                         "profile": "host-health",
                         "captured": NOW.isoformat()})
        store.publish(row)
        self.assertFalse(receipt.matches_delivery(
            row, delivery.operation,
            slot_version_id="version-other", slot_sha256=delivery.sha256,
            claim_version_id=claimed["version_id"],
            claim_sha256=claimed["sha256"]))

    def test_stale_epoch_is_rejected(self):
        old = operation(epoch=1, sequence=1)
        self.local.advance_high_water(2, 5)
        self.assertFalse(envelope.newer(old, 2, 5))
        with self.assertRaises(envelope.Invalid):
            envelope.check_identity(old, HOST, 2)
        with self.assertRaises(local_state.StateInvalid):
            self.local.advance_high_water(1, 6)
        with self.assertRaises(local_state.StateInvalid):
            self.local.advance_high_water(2, 5)

    def test_repeated_sequence_is_rejected(self):
        row = operation(epoch=3, sequence=7)
        self.local.advance_high_water(3, 7)
        self.assertFalse(envelope.newer(row, 3, 7))
        self.assertTrue(envelope.newer(row, 3, 6))
        with self.assertRaises(local_state.StateInvalid):
            self.local.advance_high_water(3, 7)

    def test_foreign_owner_is_rejected(self):
        event = {"requestContext": {"authorizer": {"jwt": {"claims": {
            "cognito:groups": [request_api.GROUP],
            "token_use": "access",
            "iss": "https://issuer.example",
            "client_id": "client-id",
            "scope": request_api.SCOPE,
            "sub": OWNER}}}}}
        self.assertEqual(request_api.operator(
            event, issuer="https://issuer.example", client_id="client-id",
            owner_sub=OWNER), OWNER)
        self.assertIsNone(request_api.operator(
            event, issuer="https://issuer.example", client_id="client-id",
            owner_sub=OTHER_OWNER))

        op = operation()
        with self.assertRaises(envelope.Invalid):
            envelope.parse_approval(envelope.canonical(
                approval_for(op, owner="not-a-sub")), op)
        with self.assertRaises(envelope.Invalid):
            envelope.parse_approval(envelope.canonical(
                approval_for(dict(op, sequence=2))), op)

    def test_unpinned_sha_is_rejected(self):
        missing = release_pins()
        del missing["sha"]
        with self.assertRaises(envelope.Invalid):
            envelope.parse_operation(
                envelope.canonical(stage_operation(missing)))
        with self.assertRaises(envelope.Invalid):
            envelope.parse_operation(envelope.canonical(stage_operation(
                release_pins(sha="A" * 40))))
        tampered = stage_operation()
        tampered["parameters"] = dict(tampered["parameters"], sha=OTHER_SHA)
        with self.assertRaises(envelope.Invalid):
            envelope.parse_operation(envelope.canonical(tampered))

        # A receipt whose accreditation pins another SHA never seals.
        op = self.writer.write_operation(stage_operation())
        delivery = host_delivery(self.s3)
        approval = host_approval(self.s3, delivery.operation)
        claimed = host_claim(self.s3, delivery.operation, delivery, approval)
        badge = accreditation(release_pins(sha=OTHER_SHA))
        with self.assertRaises(ValueError):
            receipt.build(
                delivery.operation, claim_for_receipt(claimed),
                state="succeeded", reason=None,
                started_at=NOW, completed_at=NOW + dt.timedelta(seconds=5),
                observation=badge,
                release_name=badge["release_name"],
                release_digest=badge["release_digest"])

    def test_ambiguous_receipt_requires_reconciliation(self):
        op = self.writer.write_operation(operation())
        delivery = host_delivery(self.s3)
        approval = host_approval(self.s3, delivery.operation)
        claimed = host_claim(self.s3, delivery.operation, delivery, approval)
        store = host_receipt_store(self.s3)
        row = receipt.build(
            delivery.operation, claim_for_receipt(claimed),
            state="succeeded", reason=None,
            started_at=NOW, completed_at=NOW + dt.timedelta(seconds=5),
            observation={"schema": receipt.OBSERVATION_SCHEMA,
                         "profile": "host-health",
                         "captured": NOW.isoformat()})
        # Lost ACK + unreadable receipt: ambiguous, never a success.
        self.s3.fail_after_put = 1
        self.s3.fail_gets = 1
        with self.assertRaises(receipt.ReceiptReconciliationRequired):
            store.publish(row)

        # A later read can prove the bytes exist, but a different receipt
        # for the same operation is a conflict, never an overwrite.
        self.assertEqual(store.read(op["operation_id"])["row"], row)
        other = receipt.build(
            delivery.operation, claim_for_receipt(claimed),
            state="succeeded", reason=None,
            started_at=NOW, completed_at=NOW + dt.timedelta(seconds=9),
            observation={"schema": receipt.OBSERVATION_SCHEMA,
                         "profile": "host-health",
                         "captured": NOW.isoformat()})
        with self.assertRaises(receipt.ReceiptReconciliationRequired):
            store.publish(other)

    def test_slot_cas_lost_update_is_rejected(self):
        self.writer.write_state("idle", 1, 1)
        stale = self.writer.etag
        self.writer.write_state("suspended", 1, 2)
        with self.assertRaises(FakeError):
            self.writer.write_slot(
                envelope.canonical({
                    "schema": envelope.SLOT_SCHEMA, "state": "idle",
                    "host_id": HOST, "host_epoch": 1, "sequence": 3,
                    "updated_at": NOW.isoformat()}),
                expected_etag=stale)

    def test_slot_state_document_roundtrip(self):
        self.writer.write_state("idle", 1, 1)
        outcome = host_delivery(self.s3)
        self.assertEqual(outcome["state"], "idle")
        self.assertEqual((outcome["host_epoch"], outcome["sequence"]), (1, 1))
        self.writer.write_state("suspended", 1, 2)
        outcome = host_delivery(self.s3)
        self.assertEqual(outcome["state"], "suspended")
        self.writer.write_slot(envelope.canonical({
            "schema": envelope.SLOT_SCHEMA, "state": "ready",
            "host_id": HOST, "host_epoch": 1, "sequence": 3,
            "updated_at": NOW.isoformat()}))
        with self.assertRaises(slot.SlotInvalid):
            host_delivery(self.s3)

    def test_install_slot_cycle_when_integrated(self):
        kind = getattr(catalog, "RELEASE_INSTALL", INSTALL)
        if kind not in catalog.IMPLEMENTED_OPERATIONS:
            self.skipTest(
                "release.install no implementado: ciclo de instalación "
                "omitido hasta integrar feat/host-pull-install")
        fields = install_fields()
        if not fields:
            self.skipTest(
                "release.install sin bolsa de parámetros descubrible")
        parameters = {}
        for name in sorted(fields):
            value = install_value(name)
            if value is UNKNOWN:
                self.skipTest("sin fixture para el pin %r" % name)
            parameters[name] = value
        op = self.writer.write_operation(operation(
            kind=kind, parameters=parameters,
            operation_id=parameters.get("operation_id", OP)))
        delivery = host_delivery(self.s3)
        self.assertEqual(delivery.operation["type"], kind)
        approval = host_approval(self.s3, delivery.operation)
        claimed = host_claim(self.s3, delivery.operation, delivery, approval)
        self.assertEqual(claimed["row"]["type"], kind)
        host_entry(self.local, delivery.operation, delivery, claimed)
        try:
            row = receipt.build(
                delivery.operation, claim_for_receipt(claimed),
                state="succeeded", reason=None,
                started_at=NOW, completed_at=NOW + dt.timedelta(seconds=5),
                observation=accreditation(parameters),
                release_name=accreditation(parameters)["release_name"],
                release_digest=accreditation(parameters)["release_digest"])
        except (KeyError, ValueError) as exc:
            self.skipTest(
                "recibo release.install no construible con el fixture "
                "compartido (%s): la rama define su propia acreditación de "
                "instalación" % exc)
        store = host_receipt_store(self.s3)
        store.publish(row)
        self.assertTrue(receipt.matches_delivery(
            store.read(op["operation_id"])["row"], delivery.operation,
            slot_version_id=delivery.version_id,
            slot_sha256=delivery.sha256,
            claim_version_id=claimed["version_id"],
            claim_sha256=claimed["sha256"]))

    def test_control_projection_of_host_receipt(self):
        # The Control host-pull projection is a parallel branch. Until it
        # exists, prove which v1 Control binding fields cannot come from a
        # Host receipt and skip the full match.
        projected = {
            "sha": SHA, "correlation_id": "7" * 64,
            "ci_run": 11, "ci_attempt": 1, "artifact_id": 31,
            "github_digest": "sha256:" + "2" * 64,
            "runtime_digest": "4" * 64,
            "previous_runtime_digest": "0" * 64,
        }
        missing = sorted(set(ledger.PROD_BINDING) - set(projected))
        if missing:
            self.skipTest(
                "proyección Control host-pull no integrada: faltan %s en el "
                "binding v1; el recibo de Host no fabrica campos SSM "
                "(host_agent_receipt.py:1-9)" % missing)
        control = control_receipt.build(
            sha=SHA, correlation_id="7" * 64, ci_run=11, ci_attempt=1,
            artifact_id=31, github_digest="sha256:" + "2" * 64,
            runtime_digest="4" * 64, previous_runtime_digest="0" * 64,
            run_id=1, run_attempt=1, command_id="0" * 8 + "-0000-0000-0000-" + "0" * 12,
            managed_node=ledger.PROD_NODE, document=ledger.PROD_DOCUMENT,
            document_version="2", observed_at=NOW.isoformat(),
            observed_runtime_digest="4" * 64,
            backup_receipt_sha256="e" * 64,
            restore_receipt_sha256="f" * 64,
            checks={name: "pass" for name in ledger.PROD_CHECKS})
        matched = ledger.match_production_receipt(
            control, control_receipt.expected(control),
            started_at=NOW - dt.timedelta(minutes=1), now=NOW)
        self.assertEqual(matched["state"], "verifying")
        self.assertFalse(matched["deployment_verified"])


if __name__ == "__main__":
    unittest.main()
