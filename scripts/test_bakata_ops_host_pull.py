"""Offline tests for the Control-side host-pull projection.

The dispatch tests replay checked-in identity, session and bucket policies
before each in-memory S3 operation. The Host Agent parsers verify that the
resulting objects are consumable by the host.
"""
import ast
import datetime as dt
import hashlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for folder in ("infra/ops-control", "scripts", "infra/host-agent"):
    sys.path.insert(0, str(ROOT / folder))

import bakata_ops_deploy as deploy  # noqa: E402
import bakata_ops_closeout as closeout  # noqa: E402
import host_agent_bucket_guards as host_guards  # noqa: E402
import host_agent_catalog  # noqa: E402
import host_agent_envelope  # noqa: E402
import host_agent_install  # noqa: E402
import host_agent_receipt  # noqa: E402
import host_agent_slot  # noqa: E402
import host_agent_target as host_target  # noqa: E402
import release_center as center  # noqa: E402
import release_dispatch  # noqa: E402
import release_dispatch_latch  # noqa: E402
import release_host_pull as hp  # noqa: E402
import release_ledger as ledger  # noqa: E402
import release_recovery  # noqa: E402
import release_recovery_coordinator  # noqa: E402
import release_recovery_iam as recovery_iam  # noqa: E402
import release_request_api as api  # noqa: E402
import test_bci_host_agent_ed25519 as ed_fixtures  # noqa: E402
import test_bci_host_agent_release_policy as effective  # noqa: E402
import test_bakata_ops_extraordinary_succession as extraordinary  # noqa: E402

SHA = "a" * 40
OTHER_SHA = "b" * 40
SUB = "12345678-1234-1234-1234-123456789abc"
OTHER_SUB = "87654321-4321-4321-4321-cba987654321"
OP = "d" * 64
NONCE = "e" * 64
INSTALL_OP = "f" * 64
INSTALL_NONCE = "0" * 64
COMMAND = "12345678-1234-1234-1234-123456789abc"
START = dt.datetime(2026, 12, 17, 12, 0, tzinfo=dt.timezone.utc)
NOW = START + dt.timedelta(minutes=1)
END = START + dt.timedelta(minutes=10)
STAGING = {"composite_digest": "1" * 64, "composite_version": "release-version-1",
            "composite_bytes": 4096, "manifest_digest": "2" * 64,
            "migration_policy_digest": "3" * 64,
            "executor_package_digest": "4" * 64}
INSTALL_PINS = {"latch_generation": 3, "latch_nonce": "5" * 64,
                "reserve_pins": ["6" * 64]}
LATCH = {"row": {"generation": INSTALL_PINS["latch_generation"],
                 "nonce": INSTALL_PINS["latch_nonce"],
                 "request_sha256": INSTALL_PINS["reserve_pins"][0],
                 "phase": "reserved", "command_id": None,
                 "correlation_id": center.correlation_id(
                     SHA, "production", 5, 2, 11)},
         "etag": '"' + "a" * 32 + '"', "version_id": "latch-version-1"}


def digest(value):
    raw = value if isinstance(value, bytes) else json.dumps(
        value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def receipt(sha=SHA, *, ci_run=5, ci_attempt=2, artifact_id=11, artifact_digest="c" * 64):
    return {"source_commit": sha, "ci_run_id": ci_run, "ci_run_attempt": ci_attempt,
            "github_artifact_id": artifact_id, "github_artifact_sha256": artifact_digest,
            "deployment_authorized": False, "deployment_performed": False}


def plan(sha=SHA, *, ci_run=5, ci_attempt=2, publisher_run=7, publisher_attempt=1,
         artifact_id=11, artifact_digest="c" * 64, **overrides):
    artifact = receipt(sha, ci_run=ci_run, ci_attempt=ci_attempt,
                       artifact_id=artifact_id, artifact_digest=artifact_digest)
    binding = {"schema": deploy.BINDING_SCHEMA, "source_commit": sha,
               "target": "production", "target_ref_sha256": "f" * 64,
               "ci_run_id": ci_run, "ci_run_attempt": ci_attempt,
               "publisher_run_id": publisher_run, "publisher_run_attempt": publisher_attempt,
               "github_artifact_id": artifact_id,
               "github_artifact_sha256": artifact["github_artifact_sha256"],
               "receipt_sha256": digest(artifact),
               "deployment_authorized": False}
    row = {"schema": deploy.PLAN_SCHEMA, "candidate_sha": sha,
           "target": "production", "component": "store", "decision": "NO-GO",
           "ci": {"run_id": ci_run, "run_attempt": ci_attempt, "source_commit": sha},
           "preparation_binding": dict(binding,
                                       binding_sha256=digest(binding)),
           "artifact_receipt": artifact,
           "selected_artifact_pin": {
               "github_artifact_id": artifact_id,
               "github_artifact_sha256":
                   "sha256:" + artifact["github_artifact_sha256"]},
           "deployment_authorized": False, "deployment_performed": False}
    row.update(overrides)
    return row


def core(plan_row=None, *, kind=hp.RELEASE_STAGE, staging=STAGING, **overrides):
    plan_row = plan_row or plan()
    kwargs = {"operation_id": OP, "nonce": NONCE, "host_epoch": 1,
               "sequence": 1, "not_before": START, "claim_before": END}
    kwargs.update(overrides)
    parameters = hp.stage_parameters(
        plan_row, operation_id=kwargs["operation_id"], staging=staging, kind=kind)
    return hp.build_operation(kind, parameters, **kwargs)


def owner_act(plan_row=None, operation=None, owner=SUB, approved_at=NOW,
              **overrides):
    row = hp.build_owner_act(plan_row or plan(), operation or core(plan_row),
                             owner_sub=owner, approved_at=approved_at,
                             authorization=center.PROD_AUTHORIZATION)
    row.update(overrides)
    return row


def approval(operation=None, owner=SUB, approved_at=NOW):
    operation = operation or core()
    return hp.build_approval(operation, owner_act(operation=operation,
                                                  owner=owner,
                                                  approved_at=approved_at))


def observe_operation(profile="host-health", **overrides):
    kwargs = {"operation_id": "1" * 64, "nonce": "2" * 64, "host_epoch": 1,
              "sequence": 1, "not_before": START, "claim_before": END}
    kwargs.update(overrides)
    return hp.build_operation(hp.OBSERVE, {"profile": profile}, **kwargs)


def observe_approval(operation=None, owner=SUB, approved_at=NOW):
    operation = operation or observe_operation()
    row = {"schema": hp.APPROVAL_SCHEMA,
           "operation_id": operation["operation_id"],
           "type": operation["type"],
           "parameters_sha256": operation["parameters_sha256"],
           "host_id": operation["host_id"],
           "host_epoch": operation["host_epoch"],
           "sequence": operation["sequence"],
           "owner_sub": owner,
           "not_before": operation["not_before"],
           "claim_before": operation["claim_before"],
           "approved_at": hp._time(approved_at)}
    return hp.validate_approval(row, operation)


class _Missing(Exception):
    response = {"Error": {"Code": "NoSuchKey"}}


class _Conflict(Exception):
    response = {"Error": {"Code": "PreconditionFailed"}}


class FakeS3:
    """Versioned object store with exact CAS and injectable faults."""

    def __init__(self):
        self.versions = {}
        self.puts = []
        self.version = 0
        self.lose_next = False
        self.before_put = None

    def seed(self, key, raw):
        self.version += 1
        obj = {"raw": raw, "ETag": '"' + hashlib.md5(raw).hexdigest() + '"',
               "VersionId": "v%d" % self.version, "ContentLength": len(raw),
               "ContentType": "application/json",
               "ServerSideEncryption": "AES256",
               "ChecksumSHA256": api._checksum(raw)}
        self.versions.setdefault(key, []).append(obj)
        return obj

    def current(self, key):
        rows = self.versions.get(key, [])
        return rows[-1] if rows else None

    def get_object(self, **kw):
        rows = self.versions.get(kw["Key"], [])
        if "VersionId" in kw:
            rows = [row for row in rows if row["VersionId"] == kw["VersionId"]]
        obj = rows[-1] if rows else None
        if obj is None or obj.get("DeleteMarker") is True:
            raise _Missing()
        return dict(obj, Body=io.BytesIO(obj["raw"]))

    def put_object(self, **kw):
        if self.before_put is not None:
            self.before_put(self, kw)
        self.puts.append(dict(kw))
        key = kw["Key"]
        old = self.current(key)
        if old is None:
            if kw.get("IfNoneMatch") != "*":
                raise _Conflict()
        elif kw.get("IfMatch") != old["ETag"]:
            raise _Conflict()
        raw = kw["Body"]
        self.version += 1
        obj = {"raw": raw, "ETag": '"' + hashlib.md5(raw).hexdigest() + '"',
               "VersionId": "v%d" % self.version, "ContentLength": len(raw),
               "ContentType": "application/json",
               "ServerSideEncryption": "AES256",
               "ChecksumSHA256": kw.get("ChecksumSHA256")}
        self.versions.setdefault(key, []).append(obj)
        if self.lose_next:
            self.lose_next = False
            raise TimeoutError("lost response")
        return {key: obj[key] for key in
                ("ETag", "VersionId", "ChecksumSHA256", "ServerSideEncryption")}


class HostContractParityTests(unittest.TestCase):
    """The mirrored Control constants must match the Host Agent exactly."""

    def test_fixed_keys_and_wire_schemas(self):
        self.assertEqual(hp.PREFIX, host_agent_slot.PREFIX + hp.HOST_ID + "/")
        self.assertEqual(hp.SLOT_KEY, host_agent_slot.slot_key(hp.HOST_ID))
        self.assertEqual(hp.approval_key(OP),
                         host_agent_slot.approval_key(hp.HOST_ID, OP))
        self.assertEqual(hp.OPERATION_SCHEMA, host_agent_envelope.SCHEMA)
        self.assertEqual(hp.SLOT_SCHEMA, host_agent_envelope.SLOT_SCHEMA)
        self.assertEqual(hp.APPROVAL_SCHEMA, host_agent_envelope.APPROVAL_SCHEMA)
        self.assertEqual(hp.MAX_BYTES, host_agent_envelope.MAX_BYTES)
        self.assertEqual(hp.MAX_BYTES, api.MAX_BYTES)
        self.assertEqual(hp.OPERATION_FIELDS, host_agent_envelope.FIELDS)
        self.assertEqual(hp.APPROVAL_REF_FIELDS,
                         host_agent_envelope.APPROVAL_REF_FIELDS)
        self.assertEqual(hp.APPROVAL_FIELDS, host_agent_envelope.APPROVAL_FIELDS)
        self.assertEqual(hp.SLOT_FIELDS, host_agent_envelope.SLOT_FIELDS)
        self.assertEqual(set(hp.HOST_STATES),
                         set(host_agent_envelope.SLOT_STATES))
        self.assertEqual(hp.RELEASE_STAGE_PARAMETERS,
                         host_agent_catalog.RELEASE_STAGE_PARAMETERS)
        self.assertEqual(set(hp.IMPLEMENTED_OPERATIONS),
                         set(host_agent_catalog.IMPLEMENTED_OPERATIONS))
        self.assertEqual(set(hp.DECLARED_OPERATIONS),
                         set(host_agent_catalog.DECLARED_OPERATIONS))
        self.assertEqual(set(hp.OBSERVE_PROFILES),
                         set(host_agent_catalog.IMPLEMENTED_OBSERVE_PROFILES)
                         | set(host_agent_catalog.DECLARED_OBSERVE_PROFILES))

    def test_plan_and_worker_identity_constants(self):
        self.assertEqual(hp.PLAN_SCHEMA, deploy.PLAN_SCHEMA)
        self.assertEqual(hp.BINDING_SCHEMA, deploy.BINDING_SCHEMA)
        self.assertEqual(hp.HOST_RECEIPT_SCHEMA, host_agent_receipt.SCHEMA)
        self.assertLessEqual(set(hp.DELIVERY_FIELDS),
                             set(host_agent_receipt.FIELDS))
        self.assertEqual(hp.SLOT_WRITER_ROLE, host_guards.DISPATCHER_ROLE_ARN)
        self.assertEqual(hp.SLOT_WRITER_ROLE, recovery_iam.DISPATCHER_ROLE)
        self.assertNotEqual(hp.SLOT_WRITER_ROLE, hp.APPROVAL_WRITER_ROLE)

    def test_host_agent_consumes_the_projected_documents(self):
        core_operation = core()
        approval_row = approval(operation=core_operation)
        pin = {"version_id": "approval-v1", "sha256": digest(approval_row)}
        ready = hp.build_operation(
            hp.RELEASE_STAGE, core_operation["parameters"],
            operation_id=OP, nonce=NONCE, host_epoch=1, sequence=1,
            not_before=START, claim_before=END, approval=pin)
        parsed = host_agent_envelope.parse_operation(api._canonical(ready))
        self.assertEqual(parsed, ready)
        self.assertEqual(host_agent_envelope.parse_approval(
            api._canonical(approval_row), parsed), approval_row)
        for state in hp.HOST_STATES:
            row = hp.build_slot_state(state, host_epoch=3, sequence=9, now=NOW)
            self.assertEqual(host_agent_envelope.parse_slot_state(
                api._canonical(row)), row)


SANDBOX_TARGET = {
    "schema": "bakata-host-agent-sandbox-target-v1",
    "account": "765761474007",
    "bucket": "bakata-sbx-c8-sandbox",
    "host_id": "bakata-sbx-c8-sandbox",
    "role_suffix": "SbxC8",
}
SANDBOX_CONTROL = {
    "slot_writer_role_name": "bakata-sbx-c8-slot-writer",
    "approval_publisher_role_name": "bakata-sbx-c8-approval-publisher",
}


class SandboxTargetTests(unittest.TestCase):
    """Control's closed target mirror, pinned against the real Host Agent one."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def selection(self, row=None, name="target.json"):
        path = self.dir / name
        path.write_text(json.dumps(SANDBOX_TARGET if row is None else row))
        return str(path)

    def test_prod_defaults_are_byte_identical_to_the_host_target(self):
        host = host_target.resolve({})
        self.assertEqual((hp.ACCOUNT, hp.REGION, hp.BUCKET, hp.HOST_ID),
                         (host.account, host.region, host.bucket, host.host_id))
        self.assertEqual(hp.ACCOUNT, "765761474007")
        self.assertEqual(hp.REGION, "us-east-1")
        self.assertEqual(hp.BUCKET,
                         "bakata-control-storage-packagebucket-e2v3ayi3y7c3")
        self.assertEqual(hp.HOST_ID, "bakata-prod-4gb")
        self.assertEqual(hp.PREFIX, "observability/host-agent/bakata-prod-4gb/")
        self.assertEqual(hp.SLOT_KEY, hp.PREFIX + "slot.json")
        self.assertEqual(
            hp.SLOT_WRITER_ROLE,
            "arn:aws:iam::765761474007:role/BakataControlProductionDispatcher")
        self.assertEqual(
            hp.APPROVAL_WRITER_ROLE,
            "arn:aws:iam::765761474007:role/BakataControlHostPullApproval")
        self.assertIs(hp.resolve_target({}), hp.PROD_TARGET)
        self.assertFalse(hp.resolve_target({}).sandbox)

    def test_sandbox_selection_agrees_with_the_host_on_shared_identity(self):
        # The host schema is closed and does not know the Control writer roles;
        # the host-local file and Control's copy share every identity field.
        host = host_target.resolve(
            {hp.TARGET_ENV: self.selection(SANDBOX_TARGET, "host.json")})
        control = hp.resolve_target(
            {hp.TARGET_ENV: self.selection(
                dict(SANDBOX_TARGET, **SANDBOX_CONTROL))})
        self.assertTrue(control.sandbox)
        self.assertEqual((control.account, control.region, control.bucket,
                          control.host_id, control.role_suffix),
                         (host.account, host.region, host.bucket, host.host_id,
                          host.role_suffix))
        for name in (control.slot_writer_role_name,
                     control.approval_publisher_role_name):
            self.assertRegex(name, r"^bakata-sbx-")
        self.assertEqual(
            control.role_arn(control.slot_writer_role_name),
            "arn:aws:iam::765761474007:role/bakata-sbx-c8-slot-writer")
        self.assertNotEqual(control.role_arn(control.slot_writer_role_name),
                            hp.SLOT_WRITER_ROLE)

    def test_sandbox_selection_rejects_prod_names(self):
        for field, value in (("bucket", hp.PROD_BUCKET),
                             ("host_id", hp.PROD_HOST_ID),
                             ("bucket", "bakata-control"),
                             ("host_id", "prod-host")):
            with self.subTest(field=field, value=value):
                with self.assertRaisesRegex(
                        hp.TargetError, "field-invalid|collides-with-prod"):
                    hp.resolve_target({hp.TARGET_ENV: self.selection(
                        dict(SANDBOX_TARGET, **SANDBOX_CONTROL,
                             **{field: value}))})

    def test_sandbox_without_control_roles_fails_closed(self):
        for missing in ("slot_writer_role_name", "approval_publisher_role_name"):
            row = dict(SANDBOX_TARGET, **SANDBOX_CONTROL)
            row.pop(missing)
            with self.subTest(missing=missing):
                with self.assertRaisesRegex(hp.TargetError,
                                            "control-role-required"):
                    hp.resolve_target({hp.TARGET_ENV: self.selection(row)})
        # The host-only C8 file never borrows the production writer identity.
        with self.assertRaisesRegex(hp.TargetError, "control-role-required"):
            hp.resolve_target({hp.TARGET_ENV: self.selection(SANDBOX_TARGET)})

    def test_control_roles_must_be_sandbox_names_and_distinct(self):
        for row in (
                dict(SANDBOX_CONTROL,
                     slot_writer_role_name="BakataControlProductionDispatcher"),
                dict(SANDBOX_CONTROL,
                     approval_publisher_role_name="bakata-sbx-Prod"),
                dict(SANDBOX_CONTROL,
                     slot_writer_role_name="bakata-sbx-c8-same",
                     approval_publisher_role_name="bakata-sbx-c8-same")):
            with self.subTest(row=row):
                with self.assertRaises(hp.TargetError):
                    hp.resolve_target({hp.TARGET_ENV: self.selection(
                        dict(SANDBOX_TARGET, **row))})

    def test_selection_is_absolute_and_never_empty(self):
        with self.assertRaisesRegex(hp.TargetError, "selection-empty"):
            hp.resolve_target({hp.TARGET_ENV: ""})
        with self.assertRaisesRegex(hp.TargetError, "path-not-absolute"):
            hp.resolve_target({hp.TARGET_ENV: "target.json"})
        with self.assertRaisesRegex(hp.TargetError, "file-unavailable"):
            hp.resolve_target({hp.TARGET_ENV: str(self.dir / "absent.json")})


class ObserveProjectionTests(unittest.TestCase):
    """The observe bag is one profile; the lane writes approval plus slot."""

    def setUp(self):
        self.client = FakeS3()
        self.slot = hp.SlotProjection(self.client, role=hp.SLOT_WRITER_ROLE)
        self.publisher = hp.OwnerApprovalPublisher(
            self.client, role=hp.APPROVAL_WRITER_ROLE)
        self.operation = observe_operation()
        self.document = ed_fixtures.signed_approval(
            self.operation, observe_approval(self.operation))

    def dispatch(self, **overrides):
        kwargs = {"profile": "host-health", "slot": self.slot,
                  "approval": self.publisher, "now": NOW,
                  "operation_id": self.operation["operation_id"],
                  "nonce": self.operation["nonce"], "host_epoch": 1,
                  "sequence": 1, "not_before": START, "claim_before": END,
                  "signed_approval": self.document, "dispatch_input": True,
                  "bco_dispatch_enabled": "true"}
        kwargs.update(overrides)
        return hp.dispatch_host_observe(**kwargs)

    def test_observe_bag_is_exactly_the_profile(self):
        self.assertEqual(self.operation["parameters"], {"profile": "host-health"})
        self.assertEqual(hp.validate_operation(self.operation), self.operation)
        for profile in hp.OBSERVE_PROFILES:
            self.assertEqual(hp.observe_parameters(profile), {"profile": profile})
        for bad in ({}, {"profile": "unknown"},
                    {"profile": "host-health", "sha": SHA}, {"profile": True}):
            with self.assertRaises(hp.Rejected):
                hp._parameters(hp.OBSERVE, bad)

    def test_dispatch_projects_the_observe_slot_without_ssm(self):
        receipt = self.dispatch()
        self.assertEqual(receipt["state"], "dispatched")
        self.assertEqual(receipt["target"], "production")
        self.assertEqual([put["Key"] for put in self.client.puts],
                         [hp.approval_key(self.operation["operation_id"]),
                          hp.SLOT_KEY])
        ready = self.slot.read()
        self.assertEqual(ready["state"], "ready")
        self.assertEqual(ready["row"]["type"], hp.OBSERVE)
        self.assertEqual(ready["row"]["parameters"], {"profile": "host-health"})
        self.assertEqual(receipt["delivery"]["operation_id"],
                         self.operation["operation_id"])
        self.assertIsNone(receipt["command_id"])
        self.assertFalse(receipt["ssm_invoked"])
        with self.assertRaisesRegex(hp.Rejected, "ssm-not-allowed-on-host-pull"):
            self.dispatch(send=lambda payload: COMMAND)

    def test_observe_dispatch_is_negative_by_default(self):
        for overrides in ({"dispatch_input": False},
                          {"bco_dispatch_enabled": "false"},
                          {"bco_dispatch_enabled": True}):
            receipt = self.dispatch(**overrides)
            self.assertEqual(receipt["state"], "blocked")
            self.assertEqual(receipt["reason"], "dispatch-disabled")
        self.assertEqual(self.client.puts, [])

    def test_observe_requires_a_signed_approval_bound_to_it(self):
        with self.assertRaisesRegex(hp.Rejected, "signed-approval-required"):
            self.dispatch(signed_approval=None)
        other = observe_operation(profile="release-state")
        with self.assertRaises(hp.Rejected):
            self.dispatch(signed_approval=ed_fixtures.signed_approval(
                other, observe_approval(other)))
        self.assertEqual(self.client.puts, [])


class SlotProjectionTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeS3()
        self.slot = hp.SlotProjection(self.client, role=hp.SLOT_WRITER_ROLE)

    def test_first_write_is_create_only_and_next_is_if_match(self):
        self.assertIsNone(self.slot.read())
        first = self.slot.write_state("idle", previous=None, host_epoch=1,
                                      sequence=1, now=NOW)
        self.assertEqual(self.client.puts[0]["IfNoneMatch"], "*")
        self.assertNotIn("IfMatch", self.client.puts[0])
        self.slot.write_state("idle", previous=first, host_epoch=1, sequence=2,
                              now=NOW)
        self.assertEqual(self.client.puts[1]["IfMatch"], first["etag"])
        self.assertNotIn("IfNoneMatch", self.client.puts[1])
        self.assertEqual(self.slot.read()["row"]["sequence"], 2)

    def test_every_write_is_conditional(self):
        claim = self.slot.write_state("idle", previous=None, host_epoch=1,
                                      sequence=1, now=NOW)
        self.slot.write_state("suspended", previous=claim, host_epoch=2,
                              sequence=1, now=NOW)
        for put in self.client.puts:
            self.assertFalse("IfMatch" in put and "IfNoneMatch" in put)
            self.assertTrue("IfMatch" in put or "IfNoneMatch" in put)

    def test_old_epoch_is_rejected_without_a_write(self):
        claim = self.slot.write_state("idle", previous=None, host_epoch=2,
                                      sequence=5, now=NOW)
        with self.assertRaisesRegex(hp.Rejected, "stale-slot-identity"):
            self.slot.write_state("idle", previous=claim, host_epoch=1,
                                  sequence=9, now=NOW)
        self.assertEqual(len(self.client.puts), 1)

    def test_repeated_sequence_is_rejected_without_a_write(self):
        claim = self.slot.write_state("idle", previous=None, host_epoch=2,
                                      sequence=5, now=NOW)
        with self.assertRaisesRegex(hp.Rejected, "stale-slot-identity"):
            self.slot.write_state("idle", previous=claim, host_epoch=2,
                                  sequence=5, now=NOW)
        self.assertEqual(len(self.client.puts), 1)

    def test_lost_cas_blocks_without_retry(self):
        stale = self.slot.write_state("idle", previous=None, host_epoch=1,
                                      sequence=1, now=NOW)
        self.slot.write_state("idle", previous=stale, host_epoch=1,
                              sequence=2, now=NOW)
        with self.assertRaisesRegex(hp.Blocked,
                                    "slot-reconciliation-required"):
            self.slot.write_state("idle", previous=stale, host_epoch=1,
                                  sequence=2, now=NOW)
        # Two successful writes plus exactly one failed CAS attempt: no retry.
        self.assertEqual(len(self.client.puts), 3)

    def test_lost_write_response_is_never_claimed(self):
        self.client.lose_next = True
        with self.assertRaisesRegex(hp.Blocked,
                                    "slot-reconciliation-required"):
            self.slot.write_state("idle", previous=None, host_epoch=1,
                                  sequence=1, now=NOW)
        # The object is durable, but the caller cannot infer that it owns it.
        self.assertIsNotNone(self.client.current(hp.SLOT_KEY))

    def test_untrusted_read_blocks(self):
        row = hp.build_slot_state("idle", host_epoch=1, sequence=1, now=NOW)
        obj = self.client.seed(hp.SLOT_KEY, api._canonical(row))
        obj["ChecksumSHA256"] = "invalid"
        with self.assertRaisesRegex(hp.Blocked, "slot-invalid"):
            self.slot.read()

    def test_wrong_worker_identity_is_rejected(self):
        for role in (None, hp.APPROVAL_WRITER_ROLE,
                     "arn:aws:iam::765761474007:role/Other"):
            with self.assertRaisesRegex(hp.Rejected,
                                        "worker-identity-mismatch"):
                hp.SlotProjection(self.client, role=role)

    def test_ready_requires_a_published_approval(self):
        with self.assertRaisesRegex(hp.Rejected,
                                    "approval-reference-required"):
            self.slot.write_ready(core(), previous=None)
        self.assertEqual(self.client.puts, [])

    def test_projection_states(self):
        self.assertEqual(set(hp.SLOT_STATES),
                         {"ready", "idle", "suspended"})
        self.assertLess(set(hp.HOST_STATES), set(hp.SLOT_STATES))
        for state in ("ready", "running", None):
            with self.assertRaises(hp.Rejected):
                hp.build_slot_state(state, host_epoch=1, sequence=1, now=NOW)

    def test_ready_projection_pins_the_approval(self):
        operation = core()
        pin = {"version_id": "approval-v1", "sha256": digest(approval())}
        ready = hp.build_operation(
            hp.RELEASE_STAGE, operation["parameters"],
            operation_id=OP, nonce=NONCE, host_epoch=1, sequence=1,
            not_before=START, claim_before=END, approval=pin)
        claim = self.slot.write_ready(ready, previous=None)
        self.assertEqual(claim["state"], "ready")
        self.assertEqual(self.slot.read()["row"]["approval"], pin)


class PinNameAdapterTests(unittest.TestCase):
    """One explicit adapter for every Control/Host naming divergence."""

    CONTROL = {"ci_run": 5, "ci_attempt": 2, "publisher_run": 7,
               "publisher_attempt": 1, "artifact_id": 11,
               "github_digest": "sha256:" + "c" * 64,
               "runtime_digest": "2" * 64}
    HOST = {"ci_run_id": 5, "ci_run_attempt": 2, "bpr_run_id": 7,
            "bpr_run_attempt": 1, "bpr_artifact_id": 11,
            "bpr_artifact_digest": "c" * 64, "manifest_digest": "2" * 64}

    def test_the_one_adapter_lists_every_divergence(self):
        self.assertEqual(hp.CONTROL_TO_HOST, {
            "ci_run": "ci_run_id", "ci_attempt": "ci_run_attempt",
            "publisher_run": "bpr_run_id",
            "publisher_attempt": "bpr_run_attempt",
            "artifact_id": "bpr_artifact_id",
            "github_digest": "bpr_artifact_digest",
            "runtime_digest": "manifest_digest"})
        self.assertEqual(hp.HOST_TO_CONTROL,
                         {value: key for key, value in
                          hp.CONTROL_TO_HOST.items()})

    def test_round_trip_in_both_directions(self):
        self.assertEqual(hp.control_to_host(self.CONTROL), self.HOST)
        self.assertEqual(hp.host_to_control(self.HOST), self.CONTROL)
        self.assertEqual(
            hp.host_to_control(hp.control_to_host(self.CONTROL)),
            self.CONTROL)
        self.assertEqual(
            hp.control_to_host(hp.host_to_control(self.HOST)), self.HOST)

    def test_no_silent_rename_and_no_prefix_leak(self):
        for bad in (dict(self.CONTROL, github_digest="c" * 64),
                    dict(self.CONTROL, ci_run=True),
                    {"ci_run": 5}):
            with self.assertRaises(hp.Rejected):
                hp.control_to_host(bad)
        for bad in (dict(self.HOST, bpr_artifact_digest="sha256:" + "c" * 64),
                    dict(self.HOST, extra=1),
                    {"ci_run_id": 5}):
            with self.assertRaises(hp.Rejected):
                hp.host_to_control(bad)

    def test_stage_parameters_use_the_adapter(self):
        parameters = hp.stage_parameters(plan(), operation_id=OP,
                                         staging=STAGING)
        self.assertEqual(parameters["ci_run_id"], 5)
        self.assertEqual(parameters["ci_run_attempt"], 2)
        self.assertEqual(parameters["bpr_run_id"], 7)
        self.assertEqual(parameters["bpr_run_attempt"], 1)
        self.assertEqual(parameters["bpr_artifact_id"], 11)
        self.assertEqual(parameters["bpr_artifact_digest"], "c" * 64)
        self.assertEqual(parameters["manifest_digest"], STAGING["manifest_digest"])


class DeliveryBindingTests(unittest.TestCase):
    """operation_id/host_epoch/sequence live in the projection, not latch v1."""

    def setUp(self):
        self.client = FakeS3()
        self.slot = hp.SlotProjection(self.client, role=hp.SLOT_WRITER_ROLE)
        operation = core()
        pin = {"version_id": "approval-v1", "sha256": digest(approval())}
        ready = hp.build_operation(
            hp.RELEASE_STAGE, operation["parameters"], operation_id=OP,
            nonce=NONCE, host_epoch=4, sequence=2, not_before=START,
            claim_before=END, approval=pin)
        self.claim = self.slot.write_ready(ready, previous=None)

    def test_binding_persists_the_identity_the_latch_lacks(self):
        binding = hp.delivery_binding(self.claim)
        self.assertEqual(set(binding), set(hp.DELIVERY_FIELDS))
        self.assertEqual(binding["operation_id"], OP)
        self.assertEqual(binding["host_epoch"], 4)
        self.assertEqual(binding["sequence"], 2)
        self.assertEqual(binding["slot_version_id"],
                         self.claim["version_id"])
        self.assertEqual(binding["slot_sha256"], self.claim["sha256"])
        self.assertEqual(binding["approval_version_id"], "approval-v1")

    def test_host_receipt_must_repeat_the_exact_delivery(self):
        binding = hp.delivery_binding(self.claim)
        receipt = dict(binding, schema=hp.HOST_RECEIPT_SCHEMA,
                       deployment_verified=False, execution_authorized=False)
        self.assertTrue(hp.matches_host_receipt(binding, receipt))
        for field in ("operation_id", "nonce", "host_epoch", "sequence",
                      "slot_version_id", "slot_sha256", "approval_sha256"):
            self.assertFalse(hp.matches_host_receipt(
                binding, dict(receipt, **{field: "other"})))
        with self.assertRaises(hp.Rejected):
            hp.matches_host_receipt(binding,
                                    dict(receipt, deployment_verified=True))
        with self.assertRaises(hp.Rejected):
            hp.matches_host_receipt(
                binding, dict(receipt,
                              schema="bakata-control-prod-receipt-v1"))

    def test_idle_slot_has_no_delivery_binding(self):
        self.slot.write_state("idle", previous=self.claim, host_epoch=4,
                              sequence=3, now=NOW)
        with self.assertRaisesRegex(hp.Rejected, "slot-not-ready"):
            hp.delivery_binding(self.slot.read())


class OwnerApprovalTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeS3()
        self.publisher = hp.OwnerApprovalPublisher(
            self.client, role=hp.APPROVAL_WRITER_ROLE)
        self.operation = core()
        self.act = owner_act(operation=self.operation)
        self.inner = hp.build_approval(self.operation, self.act)
        self.document = ed_fixtures.signed_approval(self.operation, self.inner)

    def test_missing_approval_uses_only_a_sandbox_unpinned_absence_proof(self):
        class Denied(Exception):
            response = {"Error": {"Code": "AccessDenied"}}

        class ReadsOnly(FakeS3):
            def get_object(self, **request):
                self.reads.append(request)
                raise read_error()

            def list_object_versions(self, **request):
                self.listings.append(request)
                if listing is None:
                    raise Denied()
                return dict({"Prefix": key, "IsTruncated": False}, **listing)

        sandbox = hp.Target(
            "sandbox", "765761474007", "us-east-1", "bakata-sbx-c8-storage",
            "bakata-sbx-c8-sandbox", "SbxC8", "bakata-sbx-c8-slot-writer",
            "bakata-sbx-c8-approval")
        class Tombstoned(Exception):
            response = {
                "Error": {"Code": "NoSuchKey"},
                "ResponseMetadata": {
                    "HTTPHeaders": {"x-amz-delete-marker": "true"},
                },
            }

        cases = (
            ("sandbox-404-empty", sandbox, None, _Missing, {}, True, True),
            ("sandbox-404-unproven", sandbox, None, _Missing, None, True, False),
            ("sandbox-404-tombstone", sandbox, None, Tombstoned,
             {"DeleteMarkers": [{"VersionId": "marker"}]}, True, False),
            ("empty-listing", sandbox, None, Denied, {}, True, True),
            ("denied-listing", sandbox, None, Denied, None, True, False),
            ("delete-marker", sandbox, None, Denied, {"DeleteMarkers": [{}]}, True, False),
            ("old-version", sandbox, None, Denied, {"Versions": [{}]}, True, False),
            ("wrong-prefix", sandbox, None, Denied, {"Prefix": "wrong"}, True, False),
            ("truncated", sandbox, None, Denied, {"IsTruncated": True}, True, False),
            ("next-marker", sandbox, None, Denied, {"NextKeyMarker": "next"}, True, False),
            ("common-prefix", sandbox, None, Denied, {"CommonPrefixes": [{}]}, True, False),
            ("malformed", sandbox, None, Denied, {"Versions": None}, True, False),
            ("pinned-denial", sandbox, "v1", Denied, {}, False, False),
            ("pinned-missing", sandbox, "v1", _Missing, {}, False, False),
            ("prod-denial", hp.PROD_TARGET, None, Denied, {}, False, False),
            ("prod-missing", hp.PROD_TARGET, None, _Missing, {}, False, True),
        )
        for label, target, version, read_error, listing, lists, absent in cases:
            role = target.role_arn(target.approval_publisher_role_name)
            with (self.subTest(label=label),
                  patch.object(hp.OwnerApprovalPublisher, "ROLE", role),
                  patch.multiple(hp, TARGET=target, BUCKET=target.bucket, ACCOUNT=target.account,
                                 PREFIX="observability/host-agent/" + target.host_id + "/")):
                key = hp.approval_key(OP)
                client = ReadsOnly()
                client.reads, client.listings = [], []
                publisher = hp.OwnerApprovalPublisher(client, role=role)
                if absent:
                    self.assertIsNone(publisher.read(OP, version_id=version))
                else:
                    with self.assertRaisesRegex(hp.Blocked, "^approval-read-unverified$"):
                        publisher.read(OP, version_id=version)
                get = {"Bucket": target.bucket, "Key": key,
                       "ExpectedBucketOwner": target.account, "ChecksumMode": "ENABLED"}
                if version is not None:
                    get["VersionId"] = version
                self.assertEqual(client.reads, [get])
                self.assertEqual(client.listings, [
                    {"Bucket": target.bucket, "Prefix": key, "MaxKeys": 1,
                     "ExpectedBucketOwner": target.account}
                ] if lists else [])
                self.assertEqual((client.puts, client.version, client.versions), ([], 0, {}))

    def test_only_the_exact_owner_is_accepted(self):
        with self.assertRaisesRegex(hp.Rejected, "owner-mismatch"):
            hp.validate_owner_act(self.act, plan=plan(),
                                  operation=self.operation,
                                  owner_sub=OTHER_SUB)
        for owner in (None, "owner", SUB.upper()):
            with self.assertRaises(hp.Rejected):
                hp.validate_owner_act(dict(self.act, owner_sub=owner),
                                      plan=plan(),
                                      operation=self.operation,
                                      owner_sub=SUB)

    def test_approval_is_bound_to_the_plan(self):
        with self.assertRaisesRegex(hp.Rejected,
                                    "owner-act-plan-mismatch"):
            hp.validate_owner_act(self.act, plan=plan(sha=OTHER_SHA),
                                  operation=self.operation, owner_sub=SUB)

    def test_approval_is_bound_to_sha_and_artifact(self):
        tampered = dict(self.act, artifact_id=self.act["artifact_id"] + 1)
        with self.assertRaisesRegex(hp.Rejected,
                                    "owner-act-artifact-mismatch"):
            hp.validate_owner_act(tampered, plan=plan(),
                                  operation=self.operation, owner_sub=SUB)
        moved_sha = dict(self.act, sha=OTHER_SHA)
        with self.assertRaisesRegex(hp.Rejected, "owner-act-sha-mismatch"):
            hp.validate_owner_act(moved_sha, plan=plan(),
                                  operation=self.operation, owner_sub=SUB)
        other = core()
        parameters = dict(other["parameters"], sha=OTHER_SHA)
        moved = hp.build_operation(
            hp.RELEASE_STAGE, parameters, operation_id=OP, nonce=NONCE,
            host_epoch=1, sequence=1, not_before=START, claim_before=END)
        with self.assertRaisesRegex(hp.Rejected,
                                    "owner-act-operation-mismatch"):
            hp.validate_owner_act(self.act, plan=plan(), operation=moved,
                                  owner_sub=SUB)

    def test_approval_cannot_move_to_another_epoch_or_sequence(self):
        with self.assertRaisesRegex(hp.Rejected,
                                    "owner-act-operation-mismatch"):
            hp.validate_owner_act(self.act, plan=plan(),
                                  operation=core(sequence=2), owner_sub=SUB)

    def test_owner_act_requires_the_exact_authorization(self):
        for authorization in (None, "deploy", deploy.AUTHORIZATION["qa"]):
            with self.assertRaisesRegex(hp.Rejected,
                                        "authorization-required"):
                hp.build_owner_act(plan(), core(), owner_sub=SUB,
                                   approved_at=NOW,
                                   authorization=authorization)

    def test_approval_outside_the_operation_window_is_rejected(self):
        for approved_at in (START - dt.timedelta(seconds=1),
                            END + dt.timedelta(seconds=1)):
            with self.assertRaisesRegex(hp.Rejected,
                                        "approval-outside-window"):
                hp.build_owner_act(plan(), core(), owner_sub=SUB,
                                   approved_at=approved_at,
                                   authorization=center.PROD_AUTHORIZATION)

    def test_publish_is_create_only(self):
        pin = self.publisher.publish(self.document, operation_id=OP)
        self.assertEqual(self.publisher.publish(self.document,
                                                operation_id=OP), pin)
        self.assertEqual(len(self.client.puts), 2)
        for put in self.client.puts:
            self.assertEqual(put["IfNoneMatch"], "*")
            self.assertNotIn("IfMatch", put)
        self.assertEqual(pin["sha256"], digest(self.document))

    def test_conflicting_approval_is_never_overwritten(self):
        self.publisher.publish(self.document, operation_id=OP)
        other = ed_fixtures.signed_approval(
            self.operation, approval(operation=self.operation,
                                     approved_at=NOW + dt.timedelta(seconds=30)))
        self.assertNotEqual(other, self.document)
        with self.assertRaisesRegex(hp.Blocked, "approval-conflict"):
            self.publisher.publish(other, operation_id=OP)
        self.assertEqual(self.client.current(
            hp.approval_key(OP))["raw"], api._canonical(self.document))

    def test_lost_approval_response_blocks(self):
        self.client.lose_next = True
        with self.assertRaisesRegex(hp.Blocked,
                                    "approval-reconciliation-required"):
            self.publisher.publish(self.document, operation_id=OP)

    def test_unsigned_approval_is_never_read_or_published(self):
        raw = api._canonical(self.inner)
        existing = self.client.seed(hp.approval_key(OP), raw)
        pin = {"version_id": existing["VersionId"], "sha256": digest(raw)}
        with self.assertRaisesRegex(hp.Blocked, "approval-invalid"):
            self.publisher.verify(
                pin, operation_id=OP, operation=self.operation)
        with self.assertRaisesRegex(hp.Rejected, "signed-approval-required"):
            self.publisher.publish(self.inner, operation_id=OP)
        self.assertEqual(self.client.puts, [])

    def test_verify_pins_exact_version_and_digest(self):
        pin = self.publisher.publish(self.document, operation_id=OP)
        self.publisher.verify(pin, operation_id=OP,
                              operation=self.operation)
        with self.assertRaisesRegex(hp.Blocked,
                                    "approval-digest-mismatch"):
            self.publisher.verify({"version_id": pin["version_id"],
                                   "sha256": "0" * 64},
                                  operation_id=OP)

    def test_wrong_worker_identity_is_rejected(self):
        with self.assertRaisesRegex(hp.Rejected,
                                    "worker-identity-mismatch"):
            hp.OwnerApprovalPublisher(self.client,
                                      role=hp.SLOT_WRITER_ROLE)


class HostPullDispatchTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeS3()
        dispatcher = effective.DISPATCHER["inline_policy"]
        slot = effective.SLOT_WRITER
        self.slot = hp.SlotProjection(
            effective.PolicyS3(self.client, hp.SLOT_WRITER_ROLE, dispatcher,
                               slot["inline_policy"], slot["identity_fence_policy"],
                               tags=slot["session_tags"], session=slot["session_policy"]),
            role=hp.SLOT_WRITER_ROLE)
        self.approval = hp.OwnerApprovalPublisher(
            effective.PolicyS3(self.client, hp.APPROVAL_WRITER_ROLE,
                               effective.APPROVAL["inline_policy"]),
            role=hp.APPROVAL_WRITER_ROLE)

    def dispatch(self, **overrides):
        kwargs = {"plan": plan(), "owner_act": owner_act(), "owner_sub": SUB,
                  "dispatch_input": True, "bco_dispatch_enabled": "true",
                  "slot": self.slot, "approval": self.approval, "now": NOW,
                  "operation_id": OP, "nonce": NONCE, "host_epoch": 1,
                  "sequence": 1, "not_before": START, "claim_before": END,
                  "staging": STAGING, "latch": LATCH,
                  "signed_approval": ed_fixtures.signed_approval(core(), approval())}
        kwargs.update(overrides)
        return hp.dispatch_host_pull(**kwargs)

    def dispatch_install(self, *, plan_row=None, staging=STAGING,
                         signed_pins=INSTALL_PINS, **overrides):
        plan_row = plan_row or plan()
        operation = core(plan_row, kind=hp.RELEASE_INSTALL, staging=staging,
                         operation_id=INSTALL_OP, nonce=INSTALL_NONCE, sequence=2)
        act = owner_act(plan_row, operation)
        kwargs = {key: operation[key] for key in
                  ("operation_id", "nonce", "host_epoch", "sequence",
                   "not_before", "claim_before")}
        kwargs.update(
            plan=plan_row, owner_act=act, staging=staging,
            operation_type=hp.RELEASE_INSTALL,
            signed_approval=ed_fixtures.signed_approval(
                operation, hp.build_approval(operation, act), install_pins=signed_pins))
        kwargs.update(overrides)
        return self.dispatch(**kwargs)

    def test_dispatch_is_negative_by_default(self):
        for overrides in ({"dispatch_input": False},
                          {"dispatch_input": None},
                          {"bco_dispatch_enabled": "false"},
                          {"bco_dispatch_enabled": True},
                          {"bco_dispatch_enabled": "True"}):
            receipt_row = self.dispatch(**overrides)
            self.assertEqual(receipt_row["state"], "blocked")
            self.assertEqual(receipt_row["reason"], "dispatch-disabled")
            self.assertFalse(receipt_row["deployment_verified"])
            self.assertFalse(receipt_row["ssm_invoked"])
        self.assertEqual(self.client.puts, [])

    def test_ssm_sender_is_rejected_on_the_host_pull_branch(self):
        with self.assertRaisesRegex(hp.Rejected,
                                    "ssm-not-allowed-on-host-pull"):
            self.dispatch(send=lambda payload: COMMAND)
        self.assertEqual(self.client.puts, [])

    def test_resume_is_rejected_before_worker_validation_outside_sandbox_install(self):
        before = self.client.version
        calls = (lambda: self.dispatch(resume=True, slot=None),
                 lambda: self.dispatch_install(resume=True, slot=None),
                 lambda: hp.dispatch_host_observe(
                     resume=True, slot=None, approval=None, profile="host-health", now=NOW,
                     operation_id=OP, nonce=NONCE, host_epoch=1, sequence=1,
                     not_before=START, claim_before=END, signed_approval=None,
                     dispatch_input=True, bco_dispatch_enabled="true"))
        for call in calls:
            with self.assertRaisesRegex(hp.Rejected, "^resume-requires-sandbox-install$"):
                call()
        self.assertEqual((self.client.puts, self.client.version), ([], before))

    def test_dispatch_publishes_approval_then_ready_slot(self):
        receipt_row = self.dispatch()
        self.assertEqual(receipt_row["state"], "dispatched")
        self.assertEqual(receipt_row["transport"], "host-pull")
        self.assertIsNone(receipt_row["command_id"])
        self.assertFalse(receipt_row["ssm_invoked"])
        self.assertFalse(receipt_row["deployment_verified"])
        self.assertFalse(receipt_row["execution_authorized"])
        self.assertEqual([put["Key"] for put in self.client.puts],
                         [hp.approval_key(OP), hp.SLOT_KEY])
        self.assertEqual(self.client.puts[1]["IfNoneMatch"], "*")
        ready = self.slot.read()
        self.assertEqual(ready["state"], "ready")
        self.assertEqual(ready["row"]["approval"], receipt_row["approval"])
        verified = host_agent_slot.ApprovalReader(
            self.client, hp.HOST_ID, load_owner_keys=ed_fixtures.owner_fixture_registry,
            now=lambda: NOW).read(ready["row"])
        self.assertEqual(verified, approval())
        self.assertEqual(ready["row"]["parameters"]["sha"], SHA)
        self.assertEqual(ready["row"]["parameters"]["bpr_artifact_id"], 11)
        self.assertEqual(ready["row"]["parameters"]["correlation_id"],
                         center.correlation_id(SHA, "production", 5, 2, 11))
        self.assertEqual(receipt_row["delivery"]["operation_id"], OP)
        self.assertEqual(receipt_row["delivery"]["host_epoch"], 1)
        self.assertEqual(receipt_row["delivery"]["sequence"], 1)
        self.assertEqual(receipt_row["delivery"]["slot_version_id"],
                         receipt_row["slot"]["version_id"])

    def test_concurrency_is_per_target(self):
        blocked = self.dispatch(active_targets={"production"})
        self.assertEqual(blocked["state"], "blocked")
        self.assertEqual(blocked["reason"], "concurrency-busy")
        self.assertEqual(blocked["concurrency"]["group"],
                         "host-pull-production")
        self.assertEqual(self.client.puts, [])
        self.assertEqual(self.dispatch(active_targets={"qa"})["state"],
                         "dispatched")

    def test_repeated_sequence_is_rejected_after_a_dispatch(self):
        self.dispatch()
        with self.assertRaisesRegex(hp.Rejected, "stale-slot-identity"):
            self.dispatch()

    def test_owner_mismatch_is_rejected_without_a_write(self):
        with self.assertRaisesRegex(hp.Rejected, "owner-mismatch"):
            self.dispatch(owner_sub=OTHER_SUB)
        with self.assertRaisesRegex(hp.Rejected, "owner-mismatch"):
            self.dispatch(owner_act=owner_act(owner=OTHER_SUB))
        self.assertEqual(self.client.puts, [])

    def test_missing_signature_or_signature_for_another_nonce_does_not_publish(self):
        with self.assertRaisesRegex(hp.Rejected, "signed-approval-required"):
            self.dispatch(signed_approval=None)
        with self.assertRaisesRegex(hp.Rejected, "signed-approval-binding-mismatch"):
            self.dispatch(nonce="0" * 64)
        self.assertEqual(self.client.puts, [])

    def test_wrong_owner_key_in_projected_approval_is_rejected_by_host(self):
        signed = ed_fixtures.signed_approval(
            core(), approval(), private=ed_fixtures.Ed25519PrivateKey.generate())
        ready = self.dispatch(signed_approval=signed)
        self.assertEqual(ready["state"], "dispatched")
        reader = host_agent_slot.ApprovalReader(
            self.client, hp.HOST_ID, load_owner_keys=ed_fixtures.owner_fixture_registry,
            now=lambda: NOW)
        with self.assertRaisesRegex(host_agent_slot.ApprovalInvalid, "approval-invalid"):
            reader.read(self.slot.read()["row"])

    def test_approval_for_another_plan_is_rejected(self):
        with self.assertRaisesRegex(hp.Rejected,
                                    "owner-act-plan-mismatch"):
            self.dispatch(owner_act=owner_act(plan_row=plan(sha=OTHER_SHA)))
        self.assertEqual(self.client.puts, [])

    def test_lost_slot_cas_returns_reconciliation_without_retry(self):
        def compete(fake, put):
            if put["Key"] == hp.SLOT_KEY and not fake.versions.get(
                    hp.SLOT_KEY):
                fake.seed(hp.SLOT_KEY, api._canonical(hp.build_slot_state(
                    "suspended", host_epoch=1, sequence=1, now=NOW)))
        self.client.before_put = compete
        receipt_row = self.dispatch()
        self.assertEqual(receipt_row["state"], "reconciliation-required")
        self.assertIn("slot-reconciliation-required",
                      receipt_row["reason"])
        self.assertIsNotNone(receipt_row["approval"])
        self.assertEqual(len([put for put in self.client.puts
                              if put["Key"] == hp.SLOT_KEY]), 1)

    def test_install_operation_is_explicitly_admitted(self):
        parameters = hp.stage_parameters(
            plan(), operation_id=OP, staging=STAGING, kind=hp.RELEASE_INSTALL)
        operation = hp.build_operation(
            hp.RELEASE_INSTALL, parameters, operation_id=OP, nonce=NONCE,
            host_epoch=1, sequence=1, not_before=START, claim_before=END)
        self.assertEqual(hp.validate_operation(operation)["type"],
                         hp.RELEASE_INSTALL)
        foreign = dict(operation, type="release.execute")
        with self.assertRaisesRegex(hp.Rejected, "unsupported-operation"):
            hp.validate_operation(foreign)

    def test_install_binding_requires_the_exact_staged_candidate(self):
        self.dispatch()
        prior = self.slot.read()
        install = core(kind=hp.RELEASE_INSTALL, operation_id=INSTALL_OP, sequence=2)
        self.assertNotEqual(prior["row"]["parameters_sha256"],
                            install["parameters_sha256"])
        self.assertTrue(hp.install_binding(prior, install))
        self.assertFalse(hp.install_binding(
            prior, core(kind=hp.RELEASE_INSTALL, sequence=2)))
        self.assertFalse(hp.install_binding(
            dict(prior, row=dict(prior["row"], type=hp.RELEASE_INSTALL)), install))
        self.assertFalse(hp.install_binding(
            dict(prior, row=dict(prior["row"], host_id="other-host")), install))

    def test_install_is_blocked_without_a_ready_stage(self):
        for state in (None, "idle", "suspended"):
            with self.subTest(state=state):
                previous = self.slot.read()
                if state is not None:
                    self.slot.write_state(state, previous=previous, host_epoch=1,
                                          sequence=len(self.client.puts) + 1, now=NOW)
                before = list(self.client.puts)
                receipt_row = self.dispatch_install(install_pins=INSTALL_PINS)
                self.assertEqual(receipt_row["state"], "blocked")
                self.assertEqual(receipt_row["reason"],
                                 "install-requires-staged-candidate")
                self.assertEqual(self.client.puts, before)

    def test_install_is_blocked_for_another_candidate(self):
        self.dispatch()
        before = list(self.client.puts)
        for overrides in (
                {"plan_row": plan(sha=OTHER_SHA)},
                {"staging": dict(STAGING, composite_digest="8" * 64)},
                {"staging": dict(STAGING, composite_version="release-version-2")},
                {"staging": dict(STAGING, manifest_digest="8" * 64)},
                {"staging": dict(STAGING, migration_policy_digest="8" * 64)},
                {"staging": dict(STAGING, executor_package_digest="8" * 64)}):
            with self.subTest(overrides=overrides):
                receipt_row = self.dispatch_install(install_pins=INSTALL_PINS,
                                                     **overrides)
                self.assertEqual(receipt_row["state"], "blocked")
                self.assertEqual(receipt_row["reason"],
                                 "install-requires-staged-candidate")
                self.assertEqual(self.client.puts, before)

    def test_install_requires_the_exact_signed_latch_pins(self):
        self.dispatch()
        before = list(self.client.puts)
        receipt_row = self.dispatch_install()
        self.assertEqual(receipt_row["state"], "blocked")
        self.assertEqual(receipt_row["reason"], "install-requires-staged-candidate")
        for signed_pins in (None, dict(INSTALL_PINS, latch_generation=True),
                            dict(INSTALL_PINS, latch_nonce="7" * 64),
                            dict(INSTALL_PINS, reserve_pins=["7" * 64])):
            with self.subTest(signed_pins=signed_pins):
                with self.assertRaisesRegex(hp.Rejected, "signed-approval-binding-mismatch"):
                    self.dispatch_install(signed_pins=signed_pins,
                                          install_pins=INSTALL_PINS)
        with self.assertRaisesRegex(hp.Rejected, "invalid-install-approval-pins"):
            self.dispatch_install(install_pins=dict(INSTALL_PINS, reserve_pins=[]))
        self.assertEqual(self.client.puts, before)

    def test_first_ledger_write_is_create_only_then_the_next_uses_cas(self):
        role = effective.CLOSEOUT["role_arn"]
        client = effective.PolicyS3(self.client, role, effective.CLOSEOUT["inline_policy"])
        plan_row = plan()
        payload = {"sha": plan_row["candidate_sha"],
                   "correlation_id": hp.plan_correlation_id(plan_row),
                   "generation": 16, "command_id": COMMAND,
                   "receipt_version": "receipt-v1", "receipt_sha256": "b" * 64,
                   "admission_sha256": "c" * 64, "closed_at": NOW}
        closeout.append_ledger(client, ledger.closeout_entry(**payload))
        self.assertEqual(self.client.puts[-1]["IfNoneMatch"], "*")
        self.assertNotIn("IfMatch", self.client.puts[-1])
        with self.assertRaises(_Conflict):
            client.put_object(**self.client.puts[-1])
        old_etag = self.client.current(closeout.LEDGER_KEY)["ETag"]
        next_payload = dict(payload, correlation_id="7" * 64, generation=17,
                            admission_sha256="d" * 64)
        closeout.append_ledger(client, ledger.closeout_entry(**next_payload))
        self.assertEqual(self.client.puts[-1]["IfMatch"], old_etag)
        self.assertNotIn("IfNoneMatch", self.client.puts[-1])

    def test_install_pins_must_equal_the_real_latch_reservation(self):
        self.dispatch()
        before = list(self.client.puts)
        for latch in (
                None,
                {"row": LATCH["row"]},
                dict(LATCH, row=dict(LATCH["row"], generation=4)),
                dict(LATCH, row=dict(LATCH["row"], nonce="7" * 64)),
                dict(LATCH, row=dict(LATCH["row"], request_sha256="7" * 64))):
            with self.subTest(latch=latch):
                with self.assertRaisesRegex(hp.Rejected, "install-latch"):
                    self.dispatch_install(install_pins=INSTALL_PINS,
                                          latch=latch)
        with self.assertRaisesRegex(hp.Rejected,
                                    "install-latch-correlation-mismatch"):
            self.dispatch_install(
                install_pins=INSTALL_PINS,
                latch=dict(LATCH, row=dict(LATCH["row"],
                                          correlation_id="7" * 64)))
        self.assertEqual(self.client.puts, before)

    def test_stage_never_accepts_install_pins(self):
        signed = ed_fixtures.signed_approval(
            core(), approval(), install_pins=INSTALL_PINS)
        with self.assertRaisesRegex(hp.Rejected, "signed-approval-binding-mismatch"):
            self.dispatch(signed_approval=signed)
        with self.assertRaisesRegex(hp.Rejected, "unexpected-install-approval-pins"):
            self.dispatch(install_pins=INSTALL_PINS)
        self.assertEqual(self.client.puts, [])

    def test_install_cannot_infer_transport_from_a_latch_and_install_approval(self):
        self.dispatch()
        before = list(self.client.puts)
        with self.assertRaisesRegex(hp.Rejected, "pull-reservation-proof-required"):
            self.dispatch_install(install_pins=INSTALL_PINS)
        self.assertEqual(self.client.puts, before)


class AuthorizedPullEffectTests(extraordinary.ExtraordinaryHarness):
    """Use the real dual-signed dossier and IAM-scoped clients for pull effect."""

    def _deliver(self, transport):
        now = extraordinary.NOW
        pin, _, _, closed = self.full_closed_case()
        self._revalidation = self.revalidation_manifest()
        row, intake, intake_pins = self.reservation(closed)
        row = self.coord.prepare_extraordinary_reservation(
            pin, reservation=dict(row, transport=transport), now=now)
        self.grant(pin, closed, row=row)
        dispatcher = effective.DISPATCHER["inline_policy"]
        role = effective.DISPATCHER["role_arn"]
        epoch = effective.PULL_EPOCH
        if transport == "host-pull":
            session = effective.render_policy(epoch["dispatcher_succession_session_policy_template"],
                                              predecessor_cid=pin["correlation_id"],
                                              successor_cid=intake["correlation_id"],
                                              verified_predecessor_latch_etag=self.old["etag"])
            readback = effective.render_policy(epoch["dispatcher_succession_readback_policy_template"],
                                               successor_cid=intake["correlation_id"])
            self.assertLessEqual(len(json.dumps(session, separators=(",", ":"))), 2048)
            reservation_fence = effective.render_policy(
                epoch["bucket_reservation_fence_statements_template"],
                verified_predecessor_latch_etag=self.old["etag"])
            self.dispatcher = release_dispatch_latch.DispatchLatch(effective.PolicyS3(
                self.client, role, dispatcher, readback, session=session,
                tags={"bakata:purpose": "release-pull-succession"}, bucket_extra=reservation_fence))
        delivered = self.deliver(pin, (intake, intake_pins))
        if transport == "host-pull":
            before = self.put_count()
            self.assertEqual(self.deliver(pin, (intake, intake_pins)), delivered)
            self.assertEqual(self.put_count(), before)
        claim = self.dispatcher.inspect()
        self.plan_row = plan(
            intake["sha"], ci_run=intake["ci_run"], ci_attempt=intake["ci_attempt"],
            publisher_run=intake["publisher_run"], publisher_attempt=intake["publisher_attempt"],
            artifact_id=intake["artifact_id"], artifact_digest=intake["github_digest"][7:])
        bucket_extra = (epoch["bucket_dispatcher_fence_statement"],)
        reader_policy = effective.render_policy(
            epoch["dispatcher_grant_reader_policy_template"],
            predecessor_cid=pin["correlation_id"], successor_cid=intake["correlation_id"])
        reader = effective.PolicyS3(
            self.client, role, dispatcher, reader_policy,
            tags={"bakata:purpose": "release-pull-grant-reader"}, session=reader_policy,
            bucket_extra=bucket_extra, hide_missing=True)
        session = effective.render_policy(epoch["dispatcher_intent_session_policy_template"],
                                          verified_reserved_latch_etag=claim["etag"])
        intent = effective.PolicyS3(
            self.client, role, dispatcher, session=session,
            tags={"bakata:purpose": "release-pull-intent"}, bucket_extra=bucket_extra)
        self.pull_coord = release_recovery_coordinator.RecoveryCoordinator(
            store=release_dispatch_latch.DispatchLatch(reader),
            dossier=release_recovery.RecoveryDossier(reader), pinned_keys=self.pinned)
        self.intent_writer = release_dispatch_latch.DispatchLatch(intent)
        self.slot = hp.SlotProjection(
            effective.PolicyS3(self.client, role, dispatcher, effective.SLOT_WRITER["inline_policy"],
                               effective.SLOT_WRITER["identity_fence_policy"],
                               tags=effective.SLOT_WRITER["session_tags"],
                               session=effective.SLOT_WRITER["session_policy"],
                               bucket_extra=bucket_extra, hide_missing=True), role=role)
        self.approval = hp.OwnerApprovalPublisher(
            effective.PolicyS3(self.client, hp.APPROVAL_WRITER_ROLE,
                               effective.APPROVAL["inline_policy"]),
            role=hp.APPROVAL_WRITER_ROLE)
        self.case_pin, self.pending = pin, claim
        self.install_pins = {"latch_generation": claim["row"]["generation"],
                             "latch_nonce": claim["row"]["nonce"],
                             "reserve_pins": [claim["row"]["request_sha256"]]}
        self.ssm_dispatcher = release_dispatch_latch.DispatchLatch(effective.PolicyS3(
            self.client, role, dispatcher, bucket_extra=bucket_extra))

    def _dispatch(self, kind, *, install_pins=None):
        now = extraordinary.NOW
        sequence = 1 if kind == hp.RELEASE_STAGE else 2
        operation = core(self.plan_row, kind=kind, sequence=sequence,
                         operation_id=OP if sequence == 1 else INSTALL_OP,
                         nonce=NONCE if sequence == 1 else INSTALL_NONCE,
                         not_before=now - dt.timedelta(minutes=1),
                         claim_before=now + dt.timedelta(minutes=5))
        act = owner_act(self.plan_row, operation, approved_at=now)
        signed = ed_fixtures.signed_approval(
            operation, hp.build_approval(operation, act), install_pins=install_pins)
        return hp.dispatch_host_pull(
            plan=self.plan_row, owner_act=act, owner_sub=SUB, dispatch_input=True,
            bco_dispatch_enabled="true", slot=self.slot, approval=self.approval,
            now=now, operation_id=operation["operation_id"], nonce=operation["nonce"],
            host_epoch=operation["host_epoch"], sequence=sequence,
            not_before=operation["not_before"], claim_before=operation["claim_before"],
            staging=STAGING, signed_approval=signed, operation_type=kind,
            install_pins=install_pins, latch=self.pending, coordinator=self.pull_coord,
            case_pin=self.case_pin, intent_writer=self.intent_writer)

    def test_pull_reservation_blocks_legacy_ssm_cas_and_reaches_host_install(self):
        self._deliver("host-pull")
        sent = []
        with self.assertRaisesRegex(release_dispatch_latch.Blocked, "reconciliation-required"):
            release_dispatch.dispatch_once(self.ssm_dispatcher, self.pending,
                                           send=sent.append, now=extraordinary.NOW)
        self.assertEqual(sent, [])
        stage = self._dispatch(hp.RELEASE_STAGE)
        install = self._dispatch(hp.RELEASE_INSTALL, install_pins=self.install_pins)
        self.assertEqual(install["state"], "dispatched")
        self.assertEqual(install["delivery"]["operation_id"], INSTALL_OP)
        self.assertEqual([put["Key"] for put in self.client.puts[-5:]],
                         [hp.approval_key(OP), hp.SLOT_KEY, hp.approval_key(INSTALL_OP),
                          release_dispatch_latch.KEY, hp.SLOT_KEY])
        self.assertEqual(self.client.puts[-1]["IfMatch"], stage["slot"]["etag"])
        self.assertEqual(self.client.puts[-2]["IfMatch"], self.pending["etag"])
        intent = self.store.inspect()
        self.assertEqual(intent["row"]["phase"], "send-intent")
        self.assertIsNone(intent["row"]["command_id"])

        operation = self.slot.read()["row"]
        executor = effective.BROKER["destination_roles"]["executor"]
        identity = effective.broker.iam.load_proposal()
        role = executor["role_arn"]
        session, _ = effective.broker.derive_install_policy(operation, identity)
        tags = {row["Key"]: row["Value"] for row in effective.broker._tags(
            "stage", "operation", hp.RELEASE_INSTALL, INSTALL_OP)}
        host = effective.PolicyS3(
            self.client, role, identity["roles"]["executor"]["inline_policy"],
            executor["install_latch_inline_policy"], tags=tags, session=session)
        verified = host_agent_slot.ApprovalReader(
            host, hp.HOST_ID, load_owner_keys=ed_fixtures.owner_fixture_registry,
            now=lambda: extraordinary.NOW).read(operation)
        self.assertEqual(verified["install"], self.install_pins)
        host_latch = host_agent_install.ReleaseLatch(host)
        self.assertEqual(host_latch.read(), intent)
        successor = host_latch.advance_successor(intent, now=extraordinary.NOW)
        self.assertEqual(successor["row"]["phase"], "reconciliation-required")

    def test_ssm_reservation_cannot_be_consumed_on_pull_lane(self):
        self._deliver("ssm")
        self._dispatch(hp.RELEASE_STAGE)
        before = list(self.client.puts)
        with self.assertRaisesRegex(hp.Rejected, "pull-reservation-transport-mismatch"):
            self._dispatch(hp.RELEASE_INSTALL, install_pins=self.install_pins)
        self.assertEqual(self.client.puts, before)
        self.assertEqual(self.store.inspect(), self.pending)

    def test_lost_intent_ack_does_not_project_or_retry(self):
        self._deliver("host-pull")
        stage = self._dispatch(hp.RELEASE_STAGE)
        self.client.lose_next = ("put_object", self.client.counts["put_object"] + 2)
        result = self._dispatch(hp.RELEASE_INSTALL, install_pins=self.install_pins)
        self.assertEqual(result["state"], "reconciliation-required")
        self.assertEqual(result["reason"], "pull-intent-unverified")
        self.assertEqual(self.slot.read()["version_id"], stage["slot"]["version_id"])
        self.assertEqual(self.store.inspect()["row"]["phase"], "send-intent")
        before = list(self.client.puts)
        with self.assertRaisesRegex(hp.Rejected, "pull-reservation-latch-mismatch"):
            self._dispatch(hp.RELEASE_INSTALL, install_pins=self.install_pins)
        self.assertEqual(self.client.puts, before)

    def test_lost_slot_ack_retains_intent_for_exact_fenced_recovery(self):
        self._deliver("host-pull")
        self._dispatch(hp.RELEASE_STAGE)
        self.client.lose_next = ("put_object", self.client.counts["put_object"] + 3)
        result = self._dispatch(hp.RELEASE_INSTALL, install_pins=self.install_pins)
        self.assertEqual(result["state"], "reconciliation-required")
        self.assertEqual(result["reason"], "pull-slot-after-intent-unverified")
        self.assertEqual(self.slot.read()["row"]["operation_id"], INSTALL_OP)
        intent = self.store.inspect()
        self.assertEqual(intent["row"]["phase"], "send-intent")
        self.slot.write_state("suspended", previous=self.slot.read(),
                              host_epoch=1, sequence=3, now=extraordinary.NOW)
        recovery = effective.PULL_EPOCH["orphaned_intent_recovery"]
        guards = effective.render_policy(recovery["bucket_statements_template"],
                                         verified_intent_latch_etag=intent["etag"])
        scoped = effective.render_policy(recovery["session_policy_template"],
                                         verified_intent_latch_etag=intent["etag"])
        role = effective.DISPATCHER["role_arn"]
        identity = effective.DISPATCHER["inline_policy"]
        normal = release_dispatch_latch.DispatchLatch(effective.PolicyS3(
            self.client, role, identity, bucket_extra=guards,
            tags={"bakata:purpose": "release-pull-intent"}))
        with self.assertRaisesRegex(release_dispatch_latch.Blocked, "reconciliation-required"):
            normal.advance(intent, "reconciliation-required", now=extraordinary.NOW)
        writer = release_dispatch_latch.DispatchLatch(effective.PolicyS3(
            self.client, role, identity, session=scoped, bucket_extra=guards,
            tags={"bakata:purpose": "release-pull-intent-recovery"}))
        cleared = writer.advance(intent, "reconciliation-required", now=extraordinary.NOW)
        self.assertEqual(cleared["row"]["phase"], "reconciliation-required")
        self.assertEqual(cleared["row"]["generation"], intent["row"]["generation"])
        self.assertIsNone(cleared["row"]["command_id"])
        with self.assertRaisesRegex(release_dispatch_latch.Blocked, "stale-claim"):
            writer.advance(intent, "reconciliation-required", now=extraordinary.NOW)


@unittest.skipUnless(importlib.util.find_spec("release_pull_closeout"),
                     "pull closeout consumer is delivered by the closeout branch")
class CloseoutIntegrationTests(unittest.TestCase):
    def test_closeout_reads_and_bootstraps_through_its_effective_policy(self):
        from test_bakata_ops_closeout_pull import LedgerProjectionTests

        case = LedgerProjectionTests()
        case.setUp()
        client = effective.PolicyS3(case.s.fake, effective.CLOSEOUT["role_arn"],
                                    effective.CLOSEOUT["inline_policy"], hide_missing=True)
        self.assertEqual(case.execute(client=client)["state"], "closed")
        self.assertEqual(len(case.ledger_rows()), 1)
        ledger_puts = [put for put in case.s.fake.puts if put["Key"] == ledger.STORAGE_KEY]
        self.assertEqual(len(ledger_puts), 1)
        self.assertEqual(ledger_puts[0]["IfNoneMatch"], "*")

    def test_verified_rollback_successor_can_install_with_its_own_approval(self):
        from release_pull_closeout import PullDispatchLatch
        from test_bakata_ops_closeout_pull import NOW as case_time, RollbackReleaseTests, Scenario

        case = RollbackReleaseTests()
        case.setUp()
        fixture = Scenario(receipt_state="failed")
        record, recovery, _, pin = case.prepare(fixture)
        case.release(fixture, record, recovery)
        reserved = PullDispatchLatch(fixture.fake, pinned_keys=case.pinned(), now=case_time)
        cid = record["successor_correlation_id"]
        claim = reserved.reserve(cid, run_id=303, run_attempt=1, now=case_time, **pin)
        intake = reserved.read_reservation(cid, **pin)
        plan_row = plan(intake["sha"], ci_run=intake["ci_run"], ci_attempt=intake["ci_attempt"],
                        publisher_run=intake["publisher_run"], publisher_attempt=intake["publisher_attempt"],
                        artifact_id=intake["artifact_id"], artifact_digest=intake["github_digest"][7:])
        role = effective.DISPATCHER["role_arn"]
        dispatcher = effective.DISPATCHER["inline_policy"]
        epoch = effective.PULL_EPOCH
        fence = [epoch["bucket_dispatcher_fence_statement"]]
        readback = effective.render_policy(epoch["dispatcher_succession_readback_policy_template"],
                                           successor_cid=cid)
        read_scope = effective.render_policy(epoch["dispatcher_rollback_grant_policy_template"],
                                             predecessor_cid=fixture.cid, successor_cid=cid)
        reader = effective.PolicyS3(fixture.fake, role, dispatcher, readback,
                                    tags={"bakata:purpose": "release-pull-grant-reader"},
                                    session=read_scope, bucket_extra=fence)
        reader_store = PullDispatchLatch(reader, pinned_keys=case.pinned(), now=case_time)
        intent_scope = effective.render_policy(epoch["dispatcher_intent_session_policy_template"],
                                               verified_reserved_latch_etag=claim["etag"])
        writer = release_dispatch_latch.DispatchLatch(effective.PolicyS3(
            fixture.fake, role, dispatcher, session=intent_scope, bucket_extra=fence,
            tags={"bakata:purpose": "release-pull-intent"}))
        slot_policy = effective.SLOT_WRITER
        slot = hp.SlotProjection(effective.PolicyS3(
            fixture.fake, role, dispatcher, slot_policy["inline_policy"],
            slot_policy["identity_fence_policy"], tags=slot_policy["session_tags"],
            session=slot_policy["session_policy"], bucket_extra=fence), role=role)
        publisher = hp.OwnerApprovalPublisher(effective.PolicyS3(
            fixture.fake, hp.APPROVAL_WRITER_ROLE, effective.APPROVAL["inline_policy"]),
            role=hp.APPROVAL_WRITER_ROLE)
        pins = {"latch_generation": claim["row"]["generation"],
                "latch_nonce": claim["row"]["nonce"],
                "reserve_pins": [claim["row"]["request_sha256"]]}
        proof = {"store": reader_store, "predecessor_correlation_id": fixture.cid,
                 "intake_version_id": pin["version_id"]}
        for kind, sequence, operation_id, nonce in (
                (hp.RELEASE_STAGE, 1, OP, NONCE),
                (hp.RELEASE_INSTALL, 2, INSTALL_OP, INSTALL_NONCE)):
            operation = core(plan_row, kind=kind, operation_id=operation_id, nonce=nonce,
                             host_epoch=fixture.host["host_epoch"] + 1, sequence=sequence,
                             not_before=case_time - dt.timedelta(minutes=1),
                             claim_before=case_time + dt.timedelta(minutes=5))
            act = owner_act(plan_row, operation, approved_at=case_time)
            install_pins = pins if kind == hp.RELEASE_INSTALL else None
            signed = ed_fixtures.signed_approval(
                operation, hp.build_approval(operation, act), install_pins=install_pins)
            args = dict(
                plan=plan_row, owner_act=act, owner_sub=SUB, dispatch_input=True,
                bco_dispatch_enabled="true", slot=slot, approval=publisher, now=case_time,
                staging=STAGING, operation_type=kind, signed_approval=signed, latch=claim,
                install_pins=install_pins, intent_writer=writer,
                **{key: operation[key] for key in
                   ("operation_id", "nonce", "host_epoch", "sequence", "not_before", "claim_before")})
            if install_pins is not None:
                before = list(fixture.fake.puts)
                with self.assertRaisesRegex(hp.Rejected, "pull-rollback-proof-unverified"):
                    hp.dispatch_host_pull(
                        **args, rollback_grant=dict(proof, intake_version_id="missing"))
                self.assertEqual(fixture.fake.puts, before)
                args["rollback_grant"] = proof
            result = hp.dispatch_host_pull(**args)
            self.assertEqual(result["state"], "dispatched", result)
        self.assertEqual(reader_store.inspect()["row"]["phase"], "send-intent")
        self.assertEqual(slot.read()["row"]["operation_id"], INSTALL_OP)


class TransportSeparationTests(unittest.TestCase):
    def test_module_has_no_ssm_surface(self):
        source = (ROOT / "infra/ops-control/release_host_pull.py").read_text(
            encoding="utf-8")
        names = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.add(node.module or "")
            elif isinstance(node, ast.Attribute):
                names.add(node.attr)
            elif isinstance(node, ast.Name):
                names.add(node.id)
        self.assertNotIn("send_command", names)
        for forbidden in ("boto3", "botocore", "ssm"):
            self.assertNotIn(forbidden, {name.split(".")[-1]
                                         for name in names})

    def test_portal_is_read_only_and_does_not_import_the_worker(self):
        source = (ROOT / "infra/ops-control/portal.py").read_text(
            encoding="utf-8")
        self.assertNotIn("release_host_pull", source)
        self.assertNotIn("put_object", source)

    def test_existing_ssm_dispatch_path_still_records_its_command(self):
        class Durable:
            def __init__(self):
                self.phases = []

            def advance(self, claim, phase, *, now, command_id=None):
                self.phases.append(phase)
                row = dict(claim["row"], phase=phase)
                if phase == "command-recorded":
                    row["command_id"] = command_id
                return {"row": row, "etag": '"%s"' % ("a" * 32),
                        "version_id": "v%d" % len(self.phases)}

        claim = {"row": {"phase": "reserved", "command_id": None,
                         "generation": 1},
                 "etag": '"%s"' % ("0" * 32), "version_id": "v0"}
        durable, sent = Durable(), []
        outcome = release_dispatch.dispatch_once(
            durable, claim,
            send=lambda row: (sent.append(row), COMMAND)[1], now=NOW)
        self.assertEqual(outcome["state"], "dispatched")
        self.assertTrue(outcome["dispatched"])
        self.assertEqual(len(sent), 1)
        self.assertEqual(durable.phases, ["send-intent", "command-recorded"])

    def test_release_center_production_adapter_stays_blocked(self):
        self.assertEqual(center.ADAPTERS["production"]["activation"],
                         "blocked")


if __name__ == "__main__":
    unittest.main()
