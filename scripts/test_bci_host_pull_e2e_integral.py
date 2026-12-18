#!/usr/bin/env python3
"""Offline INTEGRAL E2E for the Bakata host-pull release channel.

One channel, every real module, no cloud:

    Control dispatcher  -> slot + signed owner approval (S3 CAS fake)
    Host Agent runtime   -> slot/approval read, create-only claim, durable entry
    release.stage        -> real StageExecutor over a temporary filesystem
    release.install      -> real InstallExecutor + real ReleaseLatch CAS
    Host receipt         -> create-only receipt
    Control admission    -> pinned read + v2 projection (always ``verifying``)
    Control latch        -> successor ``reconciliation-required``, never unlocked

Every external boundary is a double: a versioned in-memory S3 with
``If-Match``/``If-None-Match`` semantics (the same fake for Control and Host),
an injected clock, a mocked fixed installer wrapper (never a real process) and
a real ``release_dispatch_latch`` / ``host_agent_install.ReleaseLatch`` pair.
No AWS, SSM, Docker or network is touched; the SSM fake raises on any use and
an AST check proves the modules on the path import no SSM client.

Dependency note: the Control admission of the *installation* accreditation
consumes the same pinned receipt and binds it to the delivery Control wrote in
the slot; the install projection never fabricates the staging-shaped v2
control receipt and never promotes by receipt alone.

Run::

    python scripts/test_bci_host_pull_e2e_integral.py -v
"""
import ast
import base64
import contextlib
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
for _relative in ("scripts", "infra/host-agent", "infra/ops-control"):
    _path = str(ROOT / _relative)
    if _path not in sys.path:
        sys.path.insert(0, _path)

import host_agent_claim as claim_module  # noqa: E402
import host_agent_envelope as envelope  # noqa: E402
import host_agent_install as install  # noqa: E402
import host_agent_receipt as receipt  # noqa: E402
import host_agent_slot as slot  # noqa: E402
import host_agent_state as local_state  # noqa: E402
import release_center as center  # noqa: E402
import release_dispatch_latch as latch  # noqa: E402
import release_host_pull as control_pull  # noqa: E402
import release_receipt_admission as admission  # noqa: E402
import bakata_prod_release_executor as prod_executor  # noqa: E402
import test_bakata_ops_receipt_admission as admission_fixtures  # noqa: E402
import test_bci_host_agent as host_fixtures  # noqa: E402
import test_bci_host_agent_ed25519 as ed_fixtures  # noqa: E402
import test_bci_host_pull_e2e_rollback as rollback_fixtures  # noqa: E402
from test_bci_host_agent import make_agent  # noqa: E402
from test_bci_host_agent_install import InstallHarness  # noqa: E402
from test_bci_host_agent_install import LatchS3 as InstallLatchS3  # noqa: E402
from test_bci_host_agent_install import install_pins, latch_row  # noqa: E402

HOST = host_fixtures.HOST
OWNER = host_fixtures.OWNER
OTHER_OWNER = "87654321-4321-4321-4321-cba987654321"
OP = host_fixtures.OP
OTHER_OP = host_fixtures.OTHER_OP
NONCE = host_fixtures.NONCE
SHA = host_fixtures.SHA
OTHER_SHA = host_fixtures.OTHER_SHA
BPR_DIGEST = host_fixtures.BPR_DIGEST

# Control fixture clock (2026-12-17), shared by the dispatcher window and the
# center plan used for admission.
NOW = dt.datetime(2026, 12, 17, 12, 0, tzinfo=dt.timezone.utc)
CREATED = NOW - dt.timedelta(hours=2)
START = NOW - dt.timedelta(minutes=5)
END = NOW + dt.timedelta(minutes=10)
LATER = NOW + dt.timedelta(minutes=30)


def digest(value):
    raw = value if isinstance(value, bytes) else json.dumps(
        value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


class FakeError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class VersionedS3:
    """Versioned S3 double shared by Control and Host in this E2E.

    Supports exactly what the channel uses: versioned GET, conditional PUT
    (``IfNoneMatch``/``IfMatch``), scoped version listing for reconciliation
    and injectable faults (lost request, lost acknowledgement). A stale ETag
    loses the CAS; no path overwrites unconditionally by accident.
    """

    def __init__(self):
        self.objects = {}
        self.puts = []
        self.gets = []
        self.fail_before_put = 0
        self.fail_after_put = 0
        self.fail_gets = 0
        self.before_put = None
        self._counter = 0

    def _versions(self, key):
        return self.objects.get(key) or []

    def _current(self, key):
        rows = self._versions(key)
        return rows[-1] if rows else None

    def put_object(self, **kwargs):
        self.puts.append(dict(kwargs))
        key = kwargs["Key"]
        if self.before_put is not None:
            self.before_put(self, kwargs)
        if self.fail_before_put:
            self.fail_before_put -= 1
            raise TimeoutError("send-timeout")
        current = self._current(key)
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
        self.objects.setdefault(key, []).append(record)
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
        rows = self._versions(kwargs["Key"])
        if kwargs.get("VersionId") is not None:
            rows = [row for row in rows
                    if row["VersionId"] == kwargs["VersionId"]]
        if not rows:
            raise FakeError("NoSuchKey")
        record = rows[-1]
        return {
            "Body": io.BytesIO(record["Body"]),
            "ContentLength": len(record["Body"]),
            "VersionId": record["VersionId"], "ETag": record["ETag"],
            "ChecksumSHA256": record["ChecksumSHA256"],
            "ServerSideEncryption": record["ServerSideEncryption"],
            "ContentType": record["ContentType"],
        }

    def list_object_versions(self, **kwargs):
        prefix = kwargs.get("Prefix", "")
        versions, markers = [], []
        for key, rows in sorted(self.objects.items()):
            if not key.startswith(prefix):
                continue
            versions.extend({"Key": key, "VersionId": row["VersionId"]}
                            for row in rows)
        return {"IsTruncated": False, "Prefix": prefix,
                "Versions": versions, "DeleteMarkers": markers,
                "CommonPrefixes": []}

    def raw(self, key, version=None):
        rows = self._versions(key)
        if version is not None:
            rows = [row for row in rows if row["VersionId"] == version]
        if not rows:
            raise FakeError("NoSuchKey")
        return rows[-1]["Body"]


class ForbiddenSsm:
    """Any SSM use on the host-pull path is a test failure, not a call."""

    def __init__(self):
        self.calls = []

    def _refuse(self, name):
        self.calls.append(name)
        raise AssertionError("SSM invoked on the host-pull path: " + name)

    def send_command(self, **kwargs):
        self._refuse("send_command")

    def start_session(self, **kwargs):
        self._refuse("start_session")

    def client(self, service, *args, **kwargs):
        if service in ("ssm", "ssmmessages", "ec2messages"):
            self._refuse("client:" + service)
        return None


def staging_from(params):
    return {"composite_digest": params["composite_digest"],
            "composite_version": params["composite_version"],
            "composite_bytes": params["composite_bytes"],
            "manifest_digest": params["manifest_digest"],
            "migration_policy_digest": params["migration_policy_digest"],
            "executor_package_digest": params["executor_package_digest"]}


def deploy_plan(params):
    """Control host-pull plan derived from one exact staged candidate."""
    artifact_receipt = {
        "source_commit": params["sha"],
        "ci_run_id": params["ci_run_id"],
        "ci_run_attempt": params["ci_run_attempt"],
        "github_artifact_id": params["bpr_artifact_id"],
        "github_artifact_sha256": params["bpr_artifact_digest"],
        "deployment_authorized": False, "deployment_performed": False}
    binding = {
        "schema": control_pull.BINDING_SCHEMA, "source_commit": params["sha"],
        "target": "production", "target_ref_sha256": "f" * 64,
        "ci_run_id": params["ci_run_id"],
        "ci_run_attempt": params["ci_run_attempt"],
        "publisher_run_id": params["bpr_run_id"],
        "publisher_run_attempt": params["bpr_run_attempt"],
        "github_artifact_id": params["bpr_artifact_id"],
        "github_artifact_sha256": params["bpr_artifact_digest"],
        "receipt_sha256": digest(artifact_receipt),
        "deployment_authorized": False}
    return {
        "schema": control_pull.PLAN_SCHEMA, "candidate_sha": params["sha"],
        "target": "production", "component": "store", "decision": "NO-GO",
        "ci": {"run_id": params["ci_run_id"],
               "run_attempt": params["ci_run_attempt"],
               "source_commit": params["sha"]},
        "preparation_binding": dict(binding, binding_sha256=digest(binding)),
        "artifact_receipt": artifact_receipt,
        "selected_artifact_pin": {
            "github_artifact_id": params["bpr_artifact_id"],
            "github_artifact_sha256":
                "sha256:" + params["bpr_artifact_digest"]},
        "deployment_authorized": False, "deployment_performed": False}


class ChannelWorld(unittest.TestCase):
    """Shared setup: one S3, one clock, one temp filesystem."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.s3 = VersionedS3()


def stage_world(test):
    """Seed a real staged candidate and return the StageHarness."""
    harness = host_fixtures.StageHarness(test)
    test.addCleanup(shutil.rmtree, harness.root, True)
    shared = test.s3
    harness.s3 = shared
    harness.clock.wall = NOW
    harness.clock.mono = 1000.0
    harness.publish()
    return harness


def dispatch(test, plan, staging, *, operation_type=control_pull.RELEASE_STAGE,
             operation_id=OP, nonce=NONCE, epoch=1, sequence=1,
             signed_approval=None, **overrides):
    """Drive the real Control dispatcher against the shared S3."""
    core = control_pull.build_operation(
        operation_type,
        control_pull.stage_parameters(plan, operation_id=operation_id,
                                      staging=staging, kind=operation_type),
        operation_id=operation_id, nonce=nonce, host_epoch=epoch,
        sequence=sequence, not_before=START, claim_before=END)
    act = control_pull.build_owner_act(
        plan, core, owner_sub=OWNER, approved_at=NOW,
        authorization=center.PROD_AUTHORIZATION)
    inner = control_pull.build_approval(core, act)
    if signed_approval is None:
        signed_approval = ed_fixtures.signed_approval(core, inner)
    kwargs = dict(
        plan=plan, owner_act=act, owner_sub=OWNER,
        signed_approval=signed_approval,
        dispatch_input=True, bco_dispatch_enabled="true",
        slot=control_pull.SlotProjection(
            test.s3, role=control_pull.SLOT_WRITER_ROLE),
        approval=control_pull.OwnerApprovalPublisher(
            test.s3, role=control_pull.APPROVAL_WRITER_ROLE),
        now=NOW, operation_id=operation_id, nonce=nonce, host_epoch=epoch,
        sequence=sequence, not_before=START, claim_before=END,
        staging=staging, operation_type=operation_type)
    kwargs.update(overrides)
    return (control_pull.dispatch_host_pull(**kwargs), core, inner,
            signed_approval)


class StageChannelEndToEndTests(ChannelWorld):
    def test_stage_dispatch_claim_execute_receipt_admission(self):
        harness = stage_world(self)
        plan = deploy_plan(harness.params)
        center_plan = center.plan(
            harness.params["sha"], "production",
            {"verified": True, "run_id": harness.params["ci_run_id"],
             "attempt": harness.params["ci_run_attempt"]},
            {"state": "listed", "artifact_id": harness.params["bpr_artifact_id"],
             "run_id": harness.params["bpr_run_id"],
             "attempt": harness.params["bpr_run_attempt"],
             "github_digest":
                 "sha256:" + harness.params["bpr_artifact_digest"]},
            now=CREATED)
        outcome, _core, _inner, signed = dispatch(
            self, plan, staging_from(harness.params))
        self.assertEqual(outcome["state"], "dispatched", outcome)
        self.assertEqual(outcome["concurrency"]["group"],
                         "host-pull-production")
        self.assertFalse(outcome["ssm_invoked"])
        self.assertIsNone(outcome["command_id"])
        self.assertFalse(outcome["deployment_verified"])
        self.assertFalse(outcome["execution_authorized"])

        delivery = slot.SlotReader(self.s3, HOST).read()
        self.assertEqual(delivery.operation["type"], control_pull.RELEASE_STAGE)
        approval_row = slot.ApprovalReader(
            self.s3, HOST, load_owner_keys=ed_fixtures.owner_fixture_registry,
            now=lambda: NOW).read(delivery.operation)

        agent, _local, _clock, _calls = make_agent(
            self.s3, self.root / "agent", clock=harness.clock,
            stage_executor=harness.executor())
        result = agent.process(delivery)
        self.assertEqual(result["state"], "succeeded", result)
        self.assertTrue(result["executed"])
        stored = receipt.ReceiptStore(self.s3, HOST).read(OP)
        self.assertEqual(stored["row"]["state"], "succeeded")
        self.assertFalse(stored["row"]["deployment_verified"])
        self.assertFalse(stored["row"]["execution_authorized"])
        claimed = claim_module.ClaimStore(self.s3, HOST).read(OP)
        self.assertEqual(claimed["row"]["type"], control_pull.RELEASE_STAGE)
        with self.assertRaises(claim_module.ClaimNotOwned):
            claim_module.ClaimStore(self.s3, HOST).claim(
                delivery.operation, delivery, approval_row, NOW)
        self.assertTrue(receipt.matches_delivery(
            stored["row"], delivery.operation,
            slot_version_id=delivery.version_id,
            slot_sha256=delivery.sha256,
            claim_version_id=claimed["version_id"],
            claim_sha256=claimed["sha256"]))

        projection = admission.admit(
            self.s3, plan=center_plan,
            approval={"row": signed, "version_id":
                      delivery.operation["approval"]["version_id"],
                      "sha256": delivery.operation["approval"]["sha256"]},
            host={"host_id": HOST, "host_epoch": 1},
            reference={"version_id": stored["version_id"],
                       "receipt_sha256": stored["sha256"]},
            now=LATER)
        self.assertEqual(projection["state"], "verifying")
        self.assertEqual(projection["result"], "admitted")
        self.assertFalse(projection["verified"])
        self.assertEqual(projection["control_receipt"]["state"], "verifying")
        self.assertFalse(projection["control_receipt"]["deployment_verified"])
        self.assertIsNone(projection["ssm_identity"])

    def test_lost_slot_ack_is_reconciled_never_retried(self):
        harness = stage_world(self)
        plan = deploy_plan(harness.params)
        armed = {"on": False}

        def lose_slot_ack(fake, put):
            if put["Key"] == control_pull.SLOT_KEY and not armed["on"]:
                armed["on"] = True
                fake.fail_after_put = 1

        self.s3.before_put = lose_slot_ack
        outcome, _core, _inner, _signed = dispatch(
            self, plan, staging_from(harness.params))
        self.assertEqual(outcome["state"], "reconciliation-required")
        self.assertEqual(outcome["reason"], "slot-reconciliation-required")
        # Exactly one slot write: the durable effect is never retried.
        self.assertEqual(len([put for put in self.s3.puts
                              if put["Key"] == control_pull.SLOT_KEY]), 1)
        delivery = slot.SlotReader(self.s3, HOST).read()
        approval_row = slot.ApprovalReader(
            self.s3, HOST, load_owner_keys=ed_fixtures.owner_fixture_registry,
            now=lambda: NOW).read(delivery.operation)
        ClaimStore = claim_module.ClaimStore(self.s3, HOST)
        ClaimStore.claim(delivery.operation, delivery, approval_row, NOW)
        with self.assertRaises(claim_module.ClaimNotOwned):
            ClaimStore.claim(delivery.operation, delivery, approval_row, NOW)

    def test_replay_and_stale_epoch_never_claim_twice(self):
        harness = stage_world(self)
        plan = deploy_plan(harness.params)
        dispatch(self, plan, staging_from(harness.params))
        with self.assertRaisesRegex(control_pull.Rejected,
                                    "stale-slot-identity"):
            dispatch(self, plan, staging_from(harness.params))
        delivery = slot.SlotReader(self.s3, HOST).read()
        with self.assertRaisesRegex(envelope.Invalid, "host-epoch-mismatch"):
            envelope.check_identity(delivery.operation, HOST, 2)

    def test_foreign_host_and_unpinned_sha_are_refused(self):
        harness = stage_world(self)
        plan = deploy_plan(harness.params)
        dispatch(self, plan, staging_from(harness.params))
        delivery = slot.SlotReader(self.s3, HOST).read()
        with self.assertRaisesRegex(envelope.Invalid, "foreign-host"):
            envelope.check_identity(delivery.operation, "bakata-other-host", 1)
        tampered = dict(delivery.operation,
                        parameters=dict(delivery.operation["parameters"],
                                        sha="A" * 40))
        with self.assertRaises(envelope.Invalid):
            envelope.parse_operation(envelope.canonical(tampered))
        unpinned = deploy_plan(harness.params)
        unpinned["candidate_sha"] = OTHER_SHA
        with self.assertRaises(control_pull.Rejected):
            dispatch(self, unpinned, staging_from(harness.params))

    def test_ssm_sender_is_rejected_without_invocation(self):
        harness = stage_world(self)
        plan = deploy_plan(harness.params)
        forbidden = ForbiddenSsm()
        with self.assertRaisesRegex(control_pull.Rejected,
                                    "ssm-not-allowed-on-host-pull"):
            dispatch(self, plan, staging_from(harness.params),
                     send=forbidden.send_command)
        self.assertEqual(forbidden.calls, [])


INSTALL_NOW = admission_fixtures.NOW


class InstallChannelEndToEndTests(ChannelWorld):
    """release.install over the real executor, real latch and fixed wrapper."""

    def setUp(self):
        super().setUp()
        self.harness = InstallHarness(self)
        self.addCleanup(shutil.rmtree, self.harness.h.root, True)
        self.harness.h.clock.wall = INSTALL_NOW
        self.harness.h.clock.mono = 1000.0
        self.cid = self.harness.params["correlation_id"]

    # -- helpers -----------------------------------------------------------

    def window(self, **overrides):
        row = dict(not_before=(INSTALL_NOW - dt.timedelta(minutes=5)).isoformat(),
                   claim_before=(INSTALL_NOW + dt.timedelta(minutes=10)).isoformat())
        row.update(overrides)
        return row

    def publish(self, operation=None, **overrides):
        return self.harness.publish(
            operation or self.harness.operation(**self.window(**overrides)))

    def publish_aligned(self):
        """Publish an install delivery whose pins match the Control plan.

        The Host fixture carries its own correlation id; Control's immutable
        plan derives it from the CI/BPR/artifact pins, so the E2E aligns the
        delivery (and the latch generation it consumes) with that plan.
        """
        plan = admission_fixtures.make_plan()
        self.harness.latch_client = InstallLatchS3(
            latch_row(correlation_id=plan["correlation_id"]))
        self.harness.latch = install.ReleaseLatch(self.harness.latch_client)
        self.cid = plan["correlation_id"]
        params = dict(self.harness.params, correlation_id=self.cid)
        return self.harness.publish(
            self.harness.operation(params=params, **self.window()))

    def run_install(self, agent=None):
        self.harness.runner.before = self.harness.on_install
        self.harness.runner.stdout = self.harness.installer_stdout(
            correlation_id=self.cid)
        return self.harness.process(agent)

    def stored(self, operation_id=OP):
        return receipt.ReceiptStore(self.harness.s3, HOST).read(operation_id)

    def document(self, op):
        pinned = self.harness.s3.get_object(
            Key=slot.approval_key(HOST, op["operation_id"]),
            VersionId=op["approval"]["version_id"])
        with pinned["Body"] as body:
            return json.load(body)

    def admit(self, op, stored, *, now=INSTALL_NOW):
        return admission.admit(
            self.harness.s3, plan=admission_fixtures.make_plan(),
            approval=dict(op["approval"], row=self.document(op)),
            host={"host_id": HOST, "host_epoch": 1},
            reference={"version_id": stored["version_id"],
                       "receipt_sha256": stored["sha256"]}, now=now)

    # -- the integral success path -----------------------------------------

    def test_install_consumes_the_staged_candidate_once(self):
        op = self.publish_aligned()
        outcome = self.run_install()
        self.assertEqual(outcome["state"], "succeeded", outcome)
        self.assertIs(outcome["executed"], True)

        # The fixed wrapper ran exactly once, with only the two pinned
        # arguments and no shell.
        self.assertEqual(len(self.harness.runner.calls), 1)
        argv, timeout = self.harness.runner.calls[0]
        self.assertEqual(argv, (install.EXECUTABLE, SHA, self.cid))
        self.assertGreater(timeout, 0)

        # Latch successor: one exact If-Match CAS over the predecessor ETag,
        # never an unconditional or If-None-Match write.
        puts = self.harness.latch_client.puts
        self.assertEqual(len(puts), 1)
        self.assertEqual(puts[0]["IfMatch"],
                         self.harness.latch_client.records[0]["ETag"])
        self.assertNotIn("IfNoneMatch", puts[0])
        successor = self.harness.latch.read()
        latch._validate(successor["row"])
        self.assertEqual(successor["row"]["phase"],
                         "reconciliation-required")

        # CID consumed exactly once, durably.
        consumed = self.harness.local.read_install_cid(self.cid)
        self.assertEqual(consumed["operation_id"], OP)
        with self.assertRaises(local_state.AlreadyConsumed):
            self.harness.local.record_install_cid(
                self.cid, OTHER_OP, INSTALL_NOW.isoformat())

        # Create-only receipt, closed and never self-authorizing.
        stored = self.stored()
        row = stored["row"]
        self.assertEqual(row["type"], "release.install")
        self.assertFalse(row["deployment_verified"])
        self.assertFalse(row["execution_authorized"])
        install.validate_accreditation(row["observation"])
        self.assertEqual(row["observation"]["installer"]["state"],
                         "succeeded")

        # Control admission projects verifying -- never succeeded -- and
        # the receipt can never unlock the latch.
        projection = self.admit(op, stored)
        self.assertEqual(projection["state"], "verifying")
        self.assertEqual(projection["result"], "admitted")
        self.assertFalse(projection["verified"])
        # The staging-shaped v2 projection is never fabricated for install.
        self.assertIsNone(projection["control_receipt"])
        self.assertFalse(projection["receipt"]["deployment_verified"])
        self.assertEqual(projection["record"]["state"], "verifying")
        self.assertFalse(projection["record"]["verified"])
        self.assertIsNone(projection["ssm_identity"])
        self.assertEqual(latch.NEXT["reconciliation-required"], set())
        with self.assertRaises(install.LatchBusy):
            install.ReleaseLatch(self.harness.latch_client).advance_successor(
                successor, now=INSTALL_NOW + dt.timedelta(minutes=1))
        self.assertEqual(len(self.harness.latch_client.puts), 1)

    # -- negatives ---------------------------------------------------------

    def test_replayed_correlation_never_reinvokes(self):
        self.publish()
        self.assertEqual(self.run_install()["state"], "succeeded")
        params = dict(self.harness.params, operation_id=OTHER_OP)
        self.publish(self.harness.operation(
            params=params, operation_id=OTHER_OP, nonce="e" * 64, sequence=2,
            **self.window()))
        second = self.harness.process()
        self.assertEqual(second["reason"], "correlation-already-consumed")
        self.assertEqual(len(self.harness.runner.calls), 1)
        self.assertNotIn(slot.receipt_key(HOST, OTHER_OP),
                         self.harness.s3.objects)

    def test_repeated_sequence_is_never_reclaimed(self):
        self.publish()
        self.assertEqual(self.run_install()["state"], "succeeded")
        params = dict(self.harness.params, operation_id=OTHER_OP)
        self.publish(self.harness.operation(
            params=params, operation_id=OTHER_OP, nonce="e" * 64, sequence=1,
            **self.window()))
        outcome = self.harness.process()
        self.assertEqual(outcome["reason"], "replay-or-regression")
        self.assertEqual(len(self.harness.runner.calls), 1)
        self.assertNotIn(slot.claim_key(HOST, OTHER_OP),
                         self.harness.s3.objects)

    def test_foreign_host_never_claims_or_invokes(self):
        self.harness.publish(self.harness.operation(
            host_id="bakata-other-host", **self.window()))
        outcome = self.harness.process()
        self.assertEqual((outcome["state"], outcome["reason"]),
                         ("quarantined", "foreign-host"))
        self.assertEqual(self.harness.runner.calls, [])
        self.assertEqual(sum("/claims/" in put["Key"]
                             for put in self.harness.s3.puts), 0)
        self.assertEqual(sum("/receipts/" in put["Key"]
                             for put in self.harness.s3.puts), 0)

    def test_unpinned_sha_is_refused_before_any_claim(self):
        params = dict(self.harness.params, sha=OTHER_SHA)
        self.harness.publish(self.harness.operation(
            params=params, operation_id=params["operation_id"],
            **self.window()))
        outcome = self.harness.process()
        self.assertEqual((outcome["state"], outcome["reason"]),
                         ("quarantined", "release-pin-conflict"))
        self.assertIs(outcome["executed"], False)
        self.assertEqual(self.harness.runner.calls, [])
        self.assertEqual(sum("/claims/" in put["Key"]
                             for put in self.harness.s3.puts), 0)

    def test_lost_latch_cas_never_invokes_and_burns_the_correlation(self):
        self.publish()
        self.harness.latch_client = CompetingLatchS3(latch_row())
        self.harness.latch_client.compete = 1
        self.harness.latch = install.ReleaseLatch(self.harness.latch_client)
        outcome = self.harness.process()
        self.assertEqual(outcome["state"], "blocked")
        self.assertEqual(outcome["reason"], "latch-reconciliation-required")
        self.assertEqual(self.harness.runner.calls, [])
        self.assertEqual(len(self.harness.latch_client.puts), 1)
        self.assertIsNotNone(self.harness.local.read_install_cid(self.cid))

    def test_lost_latch_ack_reconciles_without_reexecution(self):
        self.publish()
        self.harness.latch_client.lose_ack = True
        first = self.harness.process()
        self.assertEqual(first["state"], "blocked")
        self.assertEqual(first["reason"], "latch-reconciliation-required")
        self.assertEqual(self.harness.runner.calls, [])
        self.assertEqual(self.harness.latch.read()["row"]["phase"],
                         "reconciliation-required")
        # Reconciliation, never a second CAS or a second invocation.
        second = self.harness.process()
        self.assertEqual(second["reason"], "receipt-exists")
        self.assertEqual(self.harness.runner.calls, [])
        self.assertEqual(len(self.harness.latch_client.puts), 1)

    def test_receipt_is_create_only(self):
        self.publish()
        self.assertEqual(self.run_install()["state"], "succeeded")
        key = slot.receipt_key(HOST, OP)
        versions = len(self.harness.s3.objects[key])
        stored = self.stored()
        # A different receipt for the same operation is a conflict, never an
        # overwrite (the store's write is If-None-Match: *).
        with self.assertRaises(receipt.ReceiptReconciliationRequired):
            receipt.ReceiptStore(self.harness.s3, HOST).publish(
                dict(stored["row"], completed_at=(
                    INSTALL_NOW + dt.timedelta(seconds=2)).isoformat()))
        self.assertEqual(len(self.harness.s3.objects[key]), versions)

    def test_tampered_receipt_is_never_admitted(self):
        op = self.publish()
        self.assertEqual(self.run_install()["state"], "succeeded")
        stored = self.stored()
        key = slot.receipt_key(HOST, OP)
        record = self.harness.s3.objects[key][-1]
        row = json.loads(record["Body"])
        row["deployment_verified"] = True
        raw = envelope.canonical(row)
        record["Body"] = raw
        record["ChecksumSHA256"] = envelope.checksum(raw)
        with self.assertRaisesRegex(admission.ReceiptRejected,
                                    "receipt-declares-success"):
            self.admit(op, {"version_id": stored["version_id"],
                            "sha256": envelope.digest(raw)})

    def test_staging_accreditation_injected_into_install_never_succeeds(self):
        op = self.publish_aligned()
        self.assertEqual(self.run_install()["state"], "succeeded")
        stored = self.stored()
        key = slot.receipt_key(HOST, OP)
        record = self.harness.s3.objects[key][-1]
        row = json.loads(record["Body"])
        injected = admission_fixtures.accreditation(
            admission_fixtures.make_plan())
        row["observation"] = injected
        row["observation_sha256"] = envelope.digest(envelope.canonical(injected))
        row["release_name"] = injected["release_name"]
        row["release_digest"] = injected["release_digest"]
        raw = envelope.canonical(row)
        record["Body"] = raw
        record["ChecksumSHA256"] = envelope.checksum(raw)
        reference = {"version_id": stored["version_id"],
                     "sha256": envelope.digest(raw)}
        with self.assertRaises(admission.ReceiptRejected):
            self.admit(op, reference)

    def test_installer_failure_is_sealed_failed(self):
        self.publish()
        self.harness.runner.returncode = 1
        outcome = self.harness.process()
        self.assertEqual((outcome["state"], outcome["reason"]),
                         ("failed", "install-failed"))
        self.assertIs(outcome["executed"], True)
        self.assertEqual(len(self.harness.runner.calls), 1)
        stored = self.stored()
        self.assertEqual(stored["row"]["state"], "failed")
        self.assertIsNone(stored["row"]["observation"])
        self.assertEqual(self.harness.latch.read()["row"]["phase"],
                         "reconciliation-required")


class InstallPromoteRecheckTests(ChannelWorld):
    """promote() re-proves the exact snapshot prepare() saw, before the effect.

    Each case mutates the world between the two phases (only the prepare call
    is wrapped) and asserts the install is blocked with the executor's own
    reason, the installer never runs and the latch never advances.
    """

    def setUp(self):
        super().setUp()
        self.harness = InstallHarness(self)
        self.addCleanup(shutil.rmtree, self.harness.h.root, True)
        self.harness.h.clock.wall = INSTALL_NOW
        self.harness.h.clock.mono = 1000.0

    def blocked_after(self, mutate, reason):
        self.harness.publish(self.harness.operation(
            not_before=(INSTALL_NOW - dt.timedelta(minutes=5)).isoformat(),
            claim_before=(INSTALL_NOW + dt.timedelta(minutes=10)).isoformat()))
        original = install.InstallExecutor.prepare

        def prepare(executor, operation, approval=None):
            prepared = original(executor, operation, approval=approval)
            mutate()
            return prepared

        with mock.patch.object(install.InstallExecutor, "prepare", prepare):
            outcome = self.harness.process()
        self.assertEqual((outcome["state"], outcome["reason"]),
                         ("blocked", reason))
        self.assertEqual(self.harness.runner.calls, [])
        self.assertEqual(len(self.harness.latch_client.puts), 0)

    def test_binding_changed_blocks(self):
        def mutate():
            row = json.loads(self.harness.binding_path.read_bytes())
            row["coordination"]["owner"] = "other-owner"
            self.harness.binding_path.write_bytes(envelope.canonical(row))
        self.blocked_after(mutate, "binding-changed")

    def test_operations_changed_blocks(self):
        def mutate():
            self.harness.journal.parent.mkdir(parents=True, exist_ok=True)
            self.harness.journal.write_bytes(envelope.canonical(
                {"schema": install.JOURNAL_SCHEMA, "state": "clean"}))
        self.blocked_after(mutate, "operations-changed")

    def test_predecessor_changed_blocks(self):
        self.blocked_after(
            lambda: setattr(self.harness, "current_target", self.harness.staged),
            "predecessor-changed")

    def test_latch_changed_blocks(self):
        def mutate():
            row = latch_row(generation=4, updated_at=(
                INSTALL_NOW + dt.timedelta(seconds=1)).isoformat())
            self.harness.latch_client.records.append(
                self.harness.latch_client._record(envelope.canonical(row)))
        self.blocked_after(mutate, "latch-changed")


class CompetingLatchS3(InstallLatchS3):
    """Latch whose successor write races one competing valid version."""

    def __init__(self, row=None):
        super().__init__(row)
        self.compete = 0

    def put_object(self, **kwargs):
        if self.compete:
            self.compete -= 1
            self.records.append(self._record(envelope.canonical(
                latch_row(updated_at=(INSTALL_NOW + dt.timedelta(
                    seconds=1)).isoformat()))))
        return super().put_object(**kwargs)


class ControlInstallBindingTests(ChannelWorld):
    """Install projection gates that do not depend on a real latch session."""

    def test_install_without_a_staged_candidate_is_refused(self):
        harness = stage_world(self)
        plan = deploy_plan(harness.params)
        control_pull.SlotProjection(
            self.s3, role=control_pull.SLOT_WRITER_ROLE).write_state(
                "idle", previous=None, host_epoch=1, sequence=1, now=NOW)
        before = len(self.s3.puts)
        outcome, _core, _inner, _signed = dispatch(
            self, plan, staging_from(harness.params),
            operation_type=control_pull.RELEASE_INSTALL, operation_id=OTHER_OP)
        self.assertEqual(outcome["state"], "blocked")
        self.assertEqual(outcome["reason"],
                         "install-requires-staged-candidate")
        self.assertEqual(len(self.s3.puts), before)

    def test_install_for_another_operation_never_binds_the_staged_candidate(self):
        harness = stage_world(self)
        plan = deploy_plan(harness.params)
        dispatch(self, plan, staging_from(harness.params))
        before = len(self.s3.puts)
        outcome, _core, _inner, _signed = dispatch(
            self, plan, staging_from(harness.params),
            operation_type=control_pull.RELEASE_INSTALL, operation_id=OTHER_OP,
            epoch=1, sequence=2)
        self.assertEqual(outcome["state"], "blocked")
        self.assertEqual(outcome["reason"],
                         "install-requires-staged-candidate")
        self.assertEqual(len(self.s3.puts), before)


class NoSsmOnThePathTests(unittest.TestCase):
    """Zero SSM: no import, client, send_command or start_session on the path."""

    PATH_MODULES = (
        "infra/ops-control/release_host_pull.py",
        "infra/ops-control/release_receipt_admission.py",
        "infra/ops-control/release_dispatch_latch.py",
        "infra/ops-control/release_receipt_transport.py",
        "infra/host-agent/host_agent_slot.py",
        "infra/host-agent/host_agent_claim.py",
        "infra/host-agent/host_agent_envelope.py",
        "infra/host-agent/host_agent_receipt.py",
        "infra/host-agent/host_agent_stage.py",
        "infra/host-agent/host_agent_install.py",
        "infra/host-agent/host_agent_runtime.py",
    )

    def test_path_modules_import_no_ssm_surface(self):
        offenders = {}
        for relative in self.PATH_MODULES:
            tree = ast.parse((ROOT / relative).read_text(encoding="utf-8"))
            found = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        name = alias.name
                        if name.split(".")[0] in ("boto3", "botocore") \
                                or "ssm" in name.lower():
                            found.append("import " + name)
                elif isinstance(node, ast.ImportFrom):
                    name = node.module or ""
                    if name.split(".")[0] in ("boto3", "botocore") \
                            or "ssm" in name.lower():
                        found.append("from " + name)
                elif isinstance(node, ast.Call):
                    func = node.func
                    if isinstance(func, ast.Attribute) and func.attr in (
                            "send_command", "start_session"):
                        found.append(func.attr)
                    if isinstance(func, ast.Attribute) and func.attr == "client":
                        for argument in node.args[:1]:
                            if isinstance(argument, ast.Constant) and \
                                    argument.value in (
                                        "ssm", "ssmmessages", "ec2messages"):
                                found.append("client(%r)" % argument.value)
            if found:
                offenders[relative] = found
        self.assertEqual(offenders, {},
                         "host-pull path must never reach SSM: %r" % offenders)


@unittest.skipUnless(os.name == "posix",
                     "el cambio atómico de puntero requiere symlinks (POSIX)")
class InstallRollbackIntegralTests(ChannelWorld):
    """Real executor rollback through the mocked fixed wrapper (POSIX only)."""

    def _new_harness(self):
        harness = InstallHarness(self)
        self.addCleanup(shutil.rmtree, harness.h.root, True)
        return harness

    def test_failed_verification_rolls_back_and_restores_verification(self):
        for failure in ("runtime", "smoke"):
            with self.subTest(failure=failure):
                harness = self._new_harness()
                first, second = harness.h.previous, harness.staged
                current = harness.h.current
                for release_dir in (first, second):
                    for name, body in host_fixtures.composite_files().items():
                        path = release_dir / name
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(body)
                    for path in release_dir.rglob("*"):
                        path.chmod(0o555 if path.is_dir() else 0o444)
                    release_dir.chmod(0o555)
                prod_executor._point(current, first)
                backup = rollback_fixtures.backup_fixture(harness.h.root)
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
                        prod_executor.install(
                            release=second, backup=backup, current=current,
                            journal=harness.journal, marker=harness.marker,
                            lock_factory=contextlib.nullcontext, smoke=smoke,
                            now=host_fixtures.NOW, runtime_apply=apply,
                            migration_policy="no-data-change")
                    except ValueError as exc:
                        failures.append(str(exc))
                        harness.runner.returncode = 1

                harness.publish()
                harness.runner.before = run_transaction
                outcome = harness.process()
                self.assertEqual(failures, ["smoke-failed-rolled-back"])
                self.assertEqual((outcome["state"], outcome["reason"]),
                                 ("failed", "install-failed"))
                self.assertTrue(outcome["executed"])
                stored = receipt.ReceiptStore(
                    harness.s3, HOST).read(harness.params["operation_id"])
                self.assertEqual(stored["row"]["state"], "failed")
                self.assertEqual(Path(os.readlink(current)), first)
                self.assertEqual(
                    prod_executor.read_journal(harness.journal)["state"],
                    "rolled-back")
                self.assertFalse(harness.marker.exists())
                self.assertEqual(applied, [second, first])
                self.assertEqual(smoke_calls,
                                 [second, first] if failure == "smoke" else [first])
                self.assertEqual(harness.latch.read()["row"]["phase"],
                                 "reconciliation-required")

    def test_unverified_rollback_latches_and_blocks_the_next_install(self):
        harness = self._new_harness()
        root = harness.h.root
        backup = rollback_fixtures.backup_fixture(root)
        first = rollback_fixtures.release_fixture(root, "r1")
        second = rollback_fixtures.release_fixture(
            root, "r2", content="<?php echo 2;")
        prod_executor._point(harness.h.current, first)

        def runtime_apply(path):
            if Path(path) == second:
                raise RuntimeError("boot-failed")
            raise RuntimeError("restore-failed")

        def run():
            return prod_executor.install(
                release=second, backup=backup, current=harness.h.current,
                journal=harness.journal, marker=harness.marker,
                lock_factory=contextlib.nullcontext, smoke=lambda: None,
                now=host_fixtures.NOW, runtime_apply=runtime_apply,
                migration_policy="no-data-change")

        with self.assertRaisesRegex(ValueError, "runtime-rollback-unverified"):
            run()
        journal = harness.journal
        self.assertEqual(prod_executor.read_journal(journal)["state"],
                         "reconciliation-required")
        self.assertEqual(prod_executor.journal_block(journal),
                         "reconciliation-required")
        self.assertTrue(harness.marker.exists())
        with self.assertRaisesRegex(ValueError, "reconciliation-required"):
            prod_executor.install(
                release=first, backup=backup, current=harness.h.current,
                journal=journal, marker=harness.marker,
                lock_factory=contextlib.nullcontext, smoke=lambda: None,
                now=host_fixtures.NOW)
        self.assertEqual(Path(os.readlink(harness.h.current)), first)


if __name__ == "__main__":
    unittest.main()

