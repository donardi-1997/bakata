import ast
import base64
import datetime as dt
import hashlib
import inspect
import json
import sys
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/ops-control"))

import release_center as center  # noqa: E402
import release_host_pull as host_pull  # noqa: E402
import release_ledger as ledger  # noqa: E402
import release_receipt as receipt_contract  # noqa: E402
import release_receipt_admission as admission  # noqa: E402
import release_receipt_transport as transport  # noqa: E402

SHA = "1" * 40
OTHER_SHA = "9" * 40
MANIFEST = "4" * 64
BPR_DIGEST = "2" * 64
HOST = "bakata-prod-4gb"
OP = "a" * 64
OP2 = "e" * 64
APPROVAL_VERSION = "approval-version-1"
NOW = dt.datetime(2026, 12, 17, 12, 0, tzinfo=dt.timezone.utc)
CREATED = dt.datetime(2026, 12, 17, 10, 0, tzinfo=dt.timezone.utc)
STARTED = "2026-12-17T10:30:00+00:00"
COMPLETED = "2026-12-17T10:40:00+00:00"
OWNER = "12345678-1234-1234-1234-123456789abc"


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def checksum(raw):
    return base64.b64encode(hashlib.sha256(raw).digest()).decode("ascii")


def producer_fields(function):
    """The closed ``fields`` frozenset the Host validator actually enforces."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "fields"
                and isinstance(node.value, ast.Call) and node.value.args):
            return frozenset(ast.literal_eval(node.value.args[0]))
    raise AssertionError("fields assignment not found")


class FakeError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class Body:
    def __init__(self, raw):
        self._raw = raw
        self.closed = False

    def read(self, limit=-1):
        if self.closed:
            raise ValueError("closed")
        if limit is None or limit < 0:
            data, self._raw = self._raw, b""
        else:
            data, self._raw = self._raw[:limit], self._raw[limit:]
        return data

    def close(self):
        self.closed = True


class FakeS3:
    """In-memory versioned store; never network, never a real credential."""

    def __init__(self):
        self.keys = {}
        self.minted = 0
        self.writes = 0
        self.reads = []
        self.get_error = None
        self.list_error = None

    def seed(self, key, raw, *, version=None, content_type="application/json",
             sse="AES256", checksum_field=True, delete_marker=False):
        self.minted += 1
        version = version or "version-%04d" % self.minted
        self.keys.setdefault(key, []).append({
            "VersionId": version, "Body": raw, "ContentType": content_type,
            "ServerSideEncryption": sse,
            "ChecksumSHA256": checksum(raw) if checksum_field else None,
            "DeleteMarker": delete_marker})
        return version

    def get_object(self, Bucket, Key, VersionId=None, ExpectedBucketOwner=None,
                   ChecksumMode=None):
        self.reads.append((Key, VersionId))
        if self.get_error is not None:
            raise self.get_error
        rows = [row for row in self.keys.get(Key, [])
                if row["DeleteMarker"] is False]
        if VersionId is not None:
            rows = [row for row in rows if row["VersionId"] == VersionId]
        else:
            rows = rows[-1:]
        if not rows:
            raise FakeError("NoSuchVersion" if VersionId else "NoSuchKey")
        row = rows[-1]
        return {"Body": Body(row["Body"]), "ContentLength": len(row["Body"]),
                "VersionId": row["VersionId"],
                "ContentType": row["ContentType"],
                "ServerSideEncryption": row["ServerSideEncryption"],
                "ChecksumSHA256": row["ChecksumSHA256"]}

    def list_object_versions(self, Bucket, Prefix, MaxKeys,
                             ExpectedBucketOwner=None):
        if self.list_error is not None:
            raise self.list_error
        versions, markers = [], []
        for key, rows in self.keys.items():
            if key != Prefix:
                continue
            for row in rows:
                entry = {"Key": key, "VersionId": row["VersionId"]}
                (markers if row["DeleteMarker"] else versions).append(entry)
        return {"IsTruncated": False, "Prefix": Prefix,
                "Versions": versions, "DeleteMarkers": markers}

    def put_object(self, **kwargs):
        self.writes += 1
        raise AssertionError("admission must never write")


def make_plan():
    ci = {"verified": True, "run_id": 101, "attempt": 1}
    # Contract matrix row 7: the Control github_digest is the Host bare BPR
    # artifact digest with the sha256: prefix; the adapter normalizes it.
    artifact = {"state": "listed", "artifact_id": 303, "run_id": 202,
                "attempt": 2, "github_digest": "sha256:" + BPR_DIGEST}
    return center.plan(SHA, "production", ci, artifact, now=CREATED)


def approval_row(*, operation_id=OP, host_id=HOST, host_epoch=3, sequence=7,
                 **overrides):
    row = {"schema": "bakata-host-agent-approval-v1",
           "operation_id": operation_id, "type": "release.stage",
           "parameters_sha256": "f" * 64, "host_id": host_id,
           "host_epoch": host_epoch, "sequence": sequence, "owner_sub": OWNER,
           "not_before": "2026-12-17T10:20:00+00:00",
           "claim_before": "2026-12-17T10:35:00+00:00",
           "approved_at": "2026-12-17T10:25:00+00:00"}
    row.update(overrides)
    return row


def approval(*, version=APPROVAL_VERSION, **kwargs):
    row = approval_row(**kwargs)
    return {"row": row, "version_id": version,
            "sha256": digest(canonical(row))}


INSTALL_PINS = {"latch_generation": 5, "latch_nonce": "9" * 64,
                "reserve_pins": ["8" * 64]}


def signed_approval(*, install_pins=INSTALL_PINS, version=APPROVAL_VERSION,
                    **kwargs):
    """Signed owner approval wrapper; install pins live in the owner act."""
    row = approval_row(**kwargs)
    act = {"schema": "bakata-host-agent-act-v1",
           "purpose": "owner-authorization", "alg": "ed25519",
           "key_id": "owner-authorization-1-abcdef012345",
           "signed_at": 0, "sequence": row["sequence"],
           "payload": {"install": install_pins} if install_pins else {},
           "signature_ed25519": "A" * 86}
    document = {"schema": "bakata-host-agent-signed-approval-v1",
                "approval": row, "owner_act": act}
    return {"row": document, "version_id": version,
            "sha256": digest(canonical(document))}


def accreditation(plan_row, *, operation_id=OP, sha=SHA, manifest=MANIFEST,
                  **overrides):
    row = {
        "schema": "bakata-host-agent-staging-accreditation-v1",
        "operation_id": operation_id,
        "correlation_id": plan_row["correlation_id"],
        "sha": sha, "release_name": sha + "-" + manifest,
        "release_digest": manifest,
        "composite": {"digest": "3" * 64, "version_id": "composite-version-1",
                      "bytes": 1024},
        "bpr": {"ci_run_id": plan_row["ci_run"],
                "ci_run_attempt": plan_row["ci_attempt"],
                "run_id": plan_row["publisher_run"],
                "run_attempt": plan_row["publisher_attempt"],
                "artifact_id": plan_row["artifact_id"],
                "artifact_sha256": BPR_DIGEST},
        "migration_policy": {"sha256": "5" * 64, "policy": "no-data-change"},
        "executor_package_sha256": "6" * 64,
        "predecessor": {"release_name": "8" * 40 + "-" + "7" * 64,
                        "runtime_sha256": "7" * 64},
        "file_count": 4, "content_bytes": 100,
        "staged_at": "2026-12-17T10:35:00+00:00",
        "deployment_verified": False, "execution_authorized": False,
        "operations": {
            "lock_path": "/run/lock/bakata-candidate-ops.lock", "lock_held": True,
            "journal_path": "/var/lib/bakata/production/release-journal.json",
            "journal_state": "clean",
            "activation_path": "/etc/bakata/runtime-consumes-current",
            "activation_state": "active",
            "backup": {"directory": "backup-20261217T103000Z",
                       "captured": "2026-12-17T10:30:00+00:00",
                       "database_sha256": "b" * 64,
                       "wordpress_sha256": "c" * 64},
            "releases_root": "/srv/bakata/releases"}}
    row.update(overrides)
    return row


def install_accreditation(plan_row, *, operation_id=OP, sha=SHA,
                          manifest=MANIFEST, **overrides):
    """Valid ``release.install`` accreditation (consumed release + successor)."""
    row = {
        "schema": "bakata-host-agent-installation-accreditation-v1",
        "operation_id": operation_id,
        "correlation_id": plan_row["correlation_id"],
        "sha": sha, "release_name": sha + "-" + manifest,
        "release_digest": manifest,
        "predecessor": {"release_name": "8" * 40 + "-" + "7" * 64,
                        "runtime_sha256": "7" * 64},
        "backup": {"directory": "backup-20261217T103000Z",
                   "captured": "2026-12-17T10:30:00+00:00",
                   "database_sha256": "b" * 64,
                   "wordpress_sha256": "c" * 64},
        "operations": {
            "lock_path": "/run/lock/bakata-candidate-ops.lock",
            "lock_held": True,
            "journal_path": "/var/lib/bakata/production/release-journal.json",
            "journal_state": "succeeded",
            "activation_path": "/etc/bakata/runtime-consumes-current",
            "activation_state": "active",
            "releases_root": "/srv/bakata/releases",
            "installation_marker": "absent"},
        "latch": {"generation": 5,
                  "phase_before": "command-recorded",
                  "phase_after": "reconciliation-required",
                  "version_id_before": "latch-version-1",
                  "etag_before": '"' + "a" * 32 + '"',
                  "version_id_after": "latch-version-2",
                  "etag_after": '"' + "b" * 32 + '"'},
        "installer": {"schema": "bakata-prod-release-cli-v1",
                      "state": "succeeded", "verified": True,
                      "returncode": 0},
        "installed_at": "2026-12-17T10:38:00+00:00",
        "deployment_verified": False, "execution_authorized": False}
    row.update(overrides)
    return row


def make_receipt(plan_row, *, operation_id=OP, host_id=HOST, host_epoch=3,
                 sequence=7, state="succeeded", reason=None,
                 approval_row_value=None, observation=None,
                 operation_type="release.stage", **overrides):
    approval_row_value = approval_row_value or approval_row(
        operation_id=operation_id, host_id=host_id, host_epoch=host_epoch,
        sequence=sequence, type=operation_type)
    approval_sha = digest(canonical(approval_row_value))
    if state == "succeeded":
        obs = observation if observation is not None else accreditation(
            plan_row, operation_id=operation_id)
        row = {"observation": obs,
               "observation_sha256": digest(canonical(obs)),
               "release_name": obs["release_name"],
               "release_digest": obs["release_digest"]}
    else:
        row = {"observation": None, "observation_sha256": None,
               "release_name": None, "release_digest": None}
    row.update({
        "schema": "bakata-host-agent-receipt-v1",
        "operation_id": operation_id, "nonce": "b" * 64, "host_id": host_id,
        "host_epoch": host_epoch, "sequence": sequence,
        "type": operation_type, "profile": None, "state": state,
        "reason": reason, "slot_version_id": "slot-version-1",
        "slot_sha256": "c" * 64, "claim_version_id": "claim-version-1",
        "claim_sha256": "d" * 64,
        "approval_version_id": APPROVAL_VERSION,
        "approval_sha256": approval_sha,
        "started_at": STARTED, "completed_at": COMPLETED,
        "deployment_verified": False, "execution_authorized": False})
    row.update(overrides)
    return row


def evidence(plan_row, **overrides):
    row = {"schema": "bakata-control-receipt-independent-evidence-v1",
           "sha": SHA, "correlation_id": plan_row["correlation_id"],
           "release_digest": MANIFEST,
           "runtime_expected_sha256": "d" * 64,
           "runtime_observed_sha256": "d" * 64,
           "backup_receipt_sha256": "b" * 64,
           "restore_receipt_sha256": "c" * 64,
           "checks": {name: "pass" for name in sorted(ledger.PROD_CHECKS)},
           "observed_at": "2026-12-17T10:50:00+00:00"}
    row.update(overrides)
    return row


def publish(fake, plan_row, row=None, raw=None, *, key=None, delivery=None,
            **seed):
    row = row if row is not None else make_receipt(plan_row)
    if raw is None:
        row = dict(row, **(delivery if delivery is not None
                          else seed_delivery(fake, plan_row, row)))
    raw = raw if raw is not None else canonical(row)
    key = key or transport.host_receipt_key(row["host_id"], row["operation_id"])
    version = fake.seed(key, raw, **seed)
    return {"version_id": version, "receipt_sha256": digest(raw)}, row, raw


SLOT_WINDOW = {"not_before": "2026-12-17T10:25:00+00:00",
               "claim_before": "2026-12-17T10:40:00+00:00"}


def delivery_operation(plan_row, receipt, *, kind=None, **overrides):
    """The exact Control-written slot operation a receipt must repeat."""
    kind = kind or receipt["type"]
    operation_id = overrides.pop("operation_id", receipt["operation_id"])
    parameters = {
        "sha": plan_row["sha"],
        "ci_run_id": plan_row["ci_run"],
        "ci_run_attempt": plan_row["ci_attempt"],
        "bpr_run_id": plan_row["publisher_run"],
        "bpr_run_attempt": plan_row["publisher_attempt"],
        "bpr_artifact_id": plan_row["artifact_id"],
        "bpr_artifact_digest": BPR_DIGEST,
        "composite_digest": "3" * 64,
        "composite_version": "composite-version-1",
        "composite_bytes": 1024,
        "manifest_digest": overrides.pop("manifest_digest", MANIFEST),
        "migration_policy_digest": "5" * 64,
        "executor_package_digest": "6" * 64,
        "correlation_id": plan_row["correlation_id"],
        "operation_id": operation_id,
    }
    parameters.update(overrides.pop("parameters", {}))
    approval_pin = {
        "version_id": overrides.pop("approval_version_id",
                                    receipt["approval_version_id"]),
        "sha256": overrides.pop("approval_sha256",
                                receipt["approval_sha256"])}
    return host_pull.build_operation(
        kind, parameters, operation_id=operation_id,
        nonce=overrides.pop("nonce", receipt["nonce"]),
        host_epoch=overrides.pop("host_epoch", receipt["host_epoch"]),
        sequence=overrides.pop("sequence", receipt["sequence"]),
        not_before=overrides.pop("not_before", SLOT_WINDOW["not_before"]),
        claim_before=overrides.pop("claim_before", SLOT_WINDOW["claim_before"]),
        approval=approval_pin)


def seed_delivery(fake, plan_row, receipt, **overrides):
    """Seed the slot version the receipt pins and return its receipt pins.

    Re-seeding the identical operation reuses its version: a replay must keep
    the exact receipt bytes or the history guard would see a new object.
    """
    operation = delivery_operation(plan_row, receipt, **overrides)
    raw = canonical(operation)
    key = transport.host_slot_key(receipt["host_id"])
    for existing in fake.keys.get(key, []):
        if existing["Body"] == raw and not existing["DeleteMarker"]:
            return {"slot_version_id": existing["VersionId"],
                    "slot_sha256": digest(raw)}
    version = fake.seed(key, raw)
    return {"slot_version_id": version, "slot_sha256": digest(raw)}


def control_pins(plan_row):
    return admission.host_pins(accreditation(plan_row))


def control_receipt_row(plan_row, **overrides):
    pins = control_pins(plan_row)
    row = receipt_contract.host_pull(
        sha=plan_row["sha"], correlation_id=plan_row["correlation_id"],
        ci_run=pins["ci_run"], ci_attempt=pins["ci_attempt"],
        publisher_run=pins["publisher_run"],
        publisher_attempt=pins["publisher_attempt"],
        artifact_id=pins["artifact_id"], github_digest=pins["github_digest"],
        host_id=HOST, host_epoch=3, sequence=7,
        approval_version_id=APPROVAL_VERSION,
        approval_sha256=approval()["sha256"], operation_id=OP,
        runtime_digest=pins["runtime_digest"],
        slot_version_id="slot-version-1", slot_sha256="c" * 64,
        claim_version_id="claim-version-1", claim_sha256="d" * 64,
        composite_digest="3" * 64, composite_version="composite-version-1",
        composite_bytes=1024, migration_policy_digest="5" * 64,
        executor_package_digest="6" * 64, observed_at=COMPLETED)
    row.update(overrides)
    return row


def control_expected(plan_row, **overrides):
    row = {name: plan_row[name] for name in admission.PLAN_PINS}
    row.update({"sha": plan_row["sha"],
                "correlation_id": plan_row["correlation_id"],
                "target": "production", "host_id": HOST, "host_epoch": 3,
                "sequence": 7, "approval_version_id": APPROVAL_VERSION,
                "approval_sha256": approval()["sha256"]})
    row.update(overrides)
    return row


def run_admit(fake, plan_row, *, approval_obj=None, host=None, reference=None,
              evidence_value=None, history=(), now=NOW, row=None, raw=None,
              key=None, **seed):
    approval_obj = approval_obj or approval()
    if reference is None:
        reference, row, raw = publish(fake, plan_row, row, raw, key=key, **seed)
    return admission.admit(
        fake, plan=plan_row, approval=approval_obj,
        host=host or {"host_id": HOST, "host_epoch": 3},
        reference=reference, evidence=evidence_value,
        history=history, now=now)


class TransportTests(unittest.TestCase):
    def test_host_receipt_key_is_fixed_and_closed(self):
        key = transport.host_receipt_key(HOST, OP)
        self.assertEqual(key, "observability/host-agent/bakata-prod-4gb/receipts/"
                              + OP + ".json")
        for host, operation in (("Bad Host", OP), ("-bad", OP), (HOST, "A" * 64),
                                (HOST, "a" * 63), (HOST, None)):
            with self.assertRaises(ValueError):
                transport.host_receipt_key(host, operation)

    def test_read_pinned_version_only(self):
        fake = FakeS3()
        reference, row, raw = publish(fake, make_plan())
        old = fake.seed(transport.host_receipt_key(HOST, OP), b"{}")
        result = transport.read_host_receipt(
            fake, host_id=HOST, operation_id=OP,
            version_id=reference["version_id"],
            receipt_sha256=reference["receipt_sha256"])
        self.assertEqual(result["state"], "verified")
        self.assertEqual(result["raw"], raw)
        # A different (older) version is never substituted, and a latest read
        # is never issued on the pinned path.
        self.assertNotIn((transport.host_receipt_key(HOST, OP), None), fake.reads)
        self.assertNotEqual(old, reference["version_id"])
        mismatch = transport.read_host_receipt(
            fake, host_id=HOST, operation_id=OP,
            version_id=reference["version_id"], receipt_sha256="0" * 64)
        self.assertEqual(mismatch["state"], "invalid")

    def test_read_reports_absent_and_unavailable(self):
        fake = FakeS3()
        self.assertEqual(transport.read_host_receipt(
            fake, host_id=HOST, operation_id=OP, version_id="missing-version",
            receipt_sha256="a" * 64)["state"], "absent")
        fake.get_error = FakeError("AccessDenied")
        self.assertEqual(transport.read_host_receipt(
            fake, host_id=HOST, operation_id=OP, version_id="missing-version",
            receipt_sha256="a" * 64)["state"], "unavailable")

    def test_reconcile_never_guesses(self):
        fake = FakeS3()
        plan_row = make_plan()
        reference, row, raw = publish(fake, plan_row)
        args = dict(host_id=HOST, operation_id=OP,
                    version_id=reference["version_id"],
                    receipt_sha256=reference["receipt_sha256"])
        self.assertEqual(transport.reconcile_host_receipt(fake, **args)["state"],
                         "verified")
        fake.seed(transport.host_receipt_key(HOST, OP), b"{}")
        both = transport.reconcile_host_receipt(fake, **args)
        self.assertEqual(both["state"], "ambiguous")
        self.assertEqual(both["reason"], "receipt-version-ambiguous")
        empty = FakeS3()
        none = transport.reconcile_host_receipt(empty, **args)
        self.assertEqual(none["state"], "absent")
        fake.list_error = FakeError("AccessDenied")
        self.assertEqual(
            transport.reconcile_host_receipt(fake, **args)["state"], "ambiguous")


class ProducerContractTests(unittest.TestCase):
    def test_schemas_and_keys_match_host_agent(self):
        sys.path.insert(0, str(ROOT / "infra/host-agent"))
        try:
            import host_agent_catalog as catalog
            import host_agent_envelope as envelope
            import host_agent_receipt as receipt
            import host_agent_slot as slot
            import host_agent_stage as stage
        finally:
            sys.path.remove(str(ROOT / "infra/host-agent"))
        self.assertEqual(admission.RECEIPT_SCHEMA, receipt.SCHEMA)
        self.assertEqual(admission.RECEIPT_FIELDS, receipt.FIELDS)
        self.assertEqual(admission.ACCREDITATION_SCHEMA, stage.ACCREDITATION_SCHEMA)
        self.assertEqual(admission.APPROVAL_SCHEMA, envelope.APPROVAL_SCHEMA)
        self.assertEqual(admission.APPROVAL_FIELDS, envelope.APPROVAL_FIELDS)
        self.assertEqual(admission.RELEASE_STAGE, catalog.RELEASE_STAGE)
        self.assertEqual(transport.HOST_PREFIX, slot.PREFIX)
        self.assertEqual(transport.host_receipt_key(HOST, OP),
                         slot.receipt_key(HOST, OP))
        self.assertEqual(transport.host_slot_key(HOST), slot.slot_key(HOST))

    def test_install_accreditation_constants_match_host_agent(self):
        """Anti-drift: the mirrored install contract equals its producer."""
        sys.path.insert(0, str(ROOT / "infra/host-agent"))
        try:
            import host_agent_install as install
            import host_agent_slot as slot
        finally:
            sys.path.remove(str(ROOT / "infra/host-agent"))
        self.assertEqual(admission.INSTALL_ACCREDITATION_SCHEMA,
                         install.ACCREDITATION_SCHEMA)
        self.assertEqual(admission.INSTALLER_SCHEMA, install.INSTALLER_SCHEMA)
        self.assertEqual(admission.INSTALL_LATCH_ADMISSIBLE,
                         install.LATCH_ADMISSIBLE)
        self.assertEqual(admission.INSTALL_LATCH_SUCCESSOR,
                         install.LATCH_SUCCESSOR)
        self.assertEqual(admission.ETAG.pattern, slot.ETAG.pattern)
        self.assertEqual(admission.INSTALL_ACCREDITATION_FIELDS,
                         producer_fields(install.validate_accreditation))


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeS3()
        self.plan = make_plan()

    # -- happy paths -----------------------------------------------------
    def test_valid_complete_receipt_promotes(self):
        result = run_admit(self.fake, self.plan,
                           evidence_value=evidence(self.plan))
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(result["result"], "promoted")
        self.assertTrue(result["verified"])
        self.assertIsNone(result["error"])
        self.assertIn(result["state"], center.STATES)
        self.assertEqual(result["record"]["sha"], SHA)
        self.assertEqual(result["record"]["correlation_id"],
                         self.plan["correlation_id"])
        self.assertEqual(result["record"]["state"], "succeeded")
        self.assertEqual(self.fake.writes, 0)

    def test_success_without_independent_evidence_stays_verifying(self):
        result = run_admit(self.fake, self.plan)
        self.assertEqual(result["state"], "verifying")
        self.assertEqual(result["result"], "admitted")
        self.assertFalse(result["verified"])
        self.assertIsNone(result["error"])
        self.assertEqual(result["record"]["state"], "verifying")
        self.assertFalse(result["record"]["verified"])

    def test_verifying_record_upgrades_once_evidence_arrives(self):
        first = run_admit(self.fake, self.plan)
        second = run_admit(self.fake, self.plan, evidence_value=evidence(self.plan),
                           history=[first["record"]])
        self.assertEqual(second["state"], "succeeded")
        self.assertTrue(second["verified"])
        # Nothing is admitted twice: an exact replay is rejected.
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, evidence_value=evidence(self.plan),
                      history=[first["record"], second["record"]])
        self.assertEqual(caught.exception.code, "replayed-receipt")

    # -- forged / malformed ---------------------------------------------
    def test_forged_receipt_that_declares_success_is_rejected(self):
        row = make_receipt(self.plan, deployment_verified=True)
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, row=row)
        self.assertEqual(caught.exception.code, "receipt-declares-success")
        row = make_receipt(self.plan, execution_authorized=True)
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, row=row)
        self.assertEqual(caught.exception.code, "receipt-declares-success")

    def test_forged_observation_digest_is_rejected(self):
        row = make_receipt(self.plan, observation_sha256="0" * 64)
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, row=row)
        self.assertEqual(caught.exception.code, "invalid-observation")

    def test_tampered_object_never_matches_the_pin(self):
        row = make_receipt(self.plan)
        raw = canonical(row)
        reference = {"version_id": "tampered-1", "receipt_sha256": digest(raw)}
        self.fake.seed(transport.host_receipt_key(HOST, OP), raw + b" ",
                       version="tampered-1")
        with self.assertRaises(admission.ReceiptRejected) as caught:
            admission.admit(self.fake, plan=self.plan, approval=approval(),
                            host={"host_id": HOST, "host_epoch": 3},
                            reference=reference, now=NOW)
        self.assertEqual(caught.exception.code, "receipt-object-integrity-mismatch")

    def test_malformed_and_unknown_schema(self):
        row = make_receipt(self.plan, extra="field")
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, row=row)
        self.assertEqual(caught.exception.code, "invalid-receipt")
        row = make_receipt(self.plan, schema="bakata-host-agent-receipt-v9")
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, row=row)
        self.assertEqual(caught.exception.code, "unsupported-receipt-schema")
        row = make_receipt(self.plan, state="succeeded", observation=None,
                           observation_sha256=None)
        with self.assertRaises(admission.ReceiptRejected):
            run_admit(self.fake, self.plan, row=row)

    # -- identity and pins ----------------------------------------------
    def test_foreign_host_is_rejected(self):
        row = make_receipt(self.plan, host_id="other-host")
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, row=row, key=transport.host_receipt_key(
                HOST, OP))
        self.assertEqual(caught.exception.code, "foreign-host")

    def test_candidate_sha_must_be_the_pinned_one(self):
        observation = accreditation(self.plan, sha=OTHER_SHA,
                                    manifest=MANIFEST)
        row = make_receipt(self.plan, observation=observation)
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, row=row)
        self.assertEqual(caught.exception.code, "candidate-sha-mismatch")

    def test_correlation_mismatch(self):
        observation = accreditation(self.plan, correlation_id="f" * 64)
        row = make_receipt(self.plan, observation=observation)
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, row=row)
        self.assertEqual(caught.exception.code, "correlation-mismatch")

    def test_ci_bpr_and_artifact_pins(self):
        cases = (
            ({"bpr": dict(accreditation(self.plan)["bpr"], ci_run_id=999)},
             "ci-pin-mismatch"),
            ({"bpr": dict(accreditation(self.plan)["bpr"], run_id=999)},
             "bpr-pin-mismatch"),
            ({"bpr": dict(accreditation(self.plan)["bpr"], artifact_id=999)},
             "artifact-pin-mismatch"),
            ({"bpr": dict(accreditation(self.plan)["bpr"],
                          artifact_sha256="f" * 64)},
             "artifact-digest-mismatch"),
        )
        for overrides, code in cases:
            observation = accreditation(self.plan, **overrides)
            row = make_receipt(self.plan, observation=observation)
            with self.assertRaises(admission.ReceiptRejected) as caught:
                run_admit(self.fake, self.plan, row=row)
            self.assertEqual(caught.exception.code, code)

    def test_approval_binding(self):
        row = make_receipt(self.plan, approval_version_id="other-approval")
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, row=row)
        self.assertEqual(caught.exception.code, "approval-version-mismatch")
        bad = approval()
        bad["sha256"] = "0" * 64
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, approval_obj=bad)
        self.assertEqual(caught.exception.code, "approval-digest-mismatch")

    def test_old_epoch_is_rejected(self):
        old_approval = approval(host_epoch=3)
        row = make_receipt(self.plan, host_epoch=3,
                           approval_row_value=old_approval["row"])
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, row=row, approval_obj=old_approval,
                      host={"host_id": HOST, "host_epoch": 4})
        self.assertEqual(caught.exception.code, "stale-host-epoch")

    def test_unknown_future_epoch_is_rejected(self):
        row = make_receipt(self.plan, host_epoch=5)
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, row=row)
        self.assertEqual(caught.exception.code, "unknown-host-epoch")

    # -- replay / duplicate / downgrade ---------------------------------
    def test_replay_is_rejected(self):
        first = run_admit(self.fake, self.plan)
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, history=[first["record"]])
        self.assertEqual(caught.exception.code, "replayed-receipt")

    def test_older_sequence_after_newer_is_replay(self):
        newer = run_admit(self.fake, self.plan,
                          row=make_receipt(self.plan, operation_id=OP2,
                                           sequence=8),
                          approval_obj=approval(operation_id=OP2, sequence=8))
        reference, row, raw = publish(
            self.fake, self.plan,
            make_receipt(self.plan, operation_id="b" * 64, sequence=7),
            key=transport.host_receipt_key(HOST, "b" * 64))
        with self.assertRaises(admission.ReceiptRejected) as caught:
            admission.admit(
                self.fake, plan=self.plan,
                approval=approval(operation_id="b" * 64, sequence=7),
                host={"host_id": HOST, "host_epoch": 3}, reference=reference,
                history=[newer["record"]], now=NOW)
        self.assertEqual(caught.exception.code, "replayed-receipt")

    def test_duplicate_receipt_for_one_operation(self):
        first = run_admit(self.fake, self.plan)
        row = make_receipt(self.plan, nonce="f" * 64)
        reference, _, _ = publish(self.fake, self.plan, row)
        with self.assertRaises(admission.ReceiptRejected) as caught:
            admission.admit(self.fake, plan=self.plan, approval=approval(),
                            host={"host_id": HOST, "host_epoch": 3},
                            reference=reference, history=[first["record"]],
                            now=NOW)
        self.assertEqual(caught.exception.code, "duplicate-receipt")

    def test_downgrade_after_success_is_rejected(self):
        promoted = run_admit(self.fake, self.plan,
                             evidence_value=evidence(self.plan))
        failed = make_receipt(self.plan, operation_id=OP2, sequence=8,
                              state="failed", reason="stage-failed")
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, row=failed,
                      approval_obj=approval(operation_id=OP2, sequence=8),
                      history=[promoted["record"]])
        self.assertEqual(caught.exception.code, "downgrade-rejected")

    def test_invalid_history_fails_closed(self):
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, history=[{"schema": "forged"}])
        self.assertEqual(caught.exception.code, "invalid-history")

    def test_persisted_history_text_round_trips_and_replays(self):
        first = run_admit(self.fake, self.plan)
        text = admission.history_text([first["record"]])
        self.assertEqual(text.count("\n"), 1)
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, history=text)
        self.assertEqual(caught.exception.code, "replayed-receipt")
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, history="not-json\n")
        self.assertEqual(caught.exception.code, "invalid-history")

    # -- ambiguous publication ------------------------------------------
    def test_ambiguous_write_with_two_versions_never_succeeds(self):
        reference, row, raw = publish(self.fake, self.plan)
        self.fake.seed(transport.host_receipt_key(HOST, OP), b"{}")
        result = admission.reconcile(
            self.fake, plan=self.plan, approval=approval(),
            host={"host_id": HOST, "host_epoch": 3}, reference=reference, now=NOW)
        self.assertEqual(result["state"], "verifying")
        self.assertEqual(result["result"], "reconciliation-required")
        self.assertEqual(result["error"], "receipt-version-ambiguous")
        self.assertFalse(result["verified"])
        self.assertIsNone(result["record"])

    def test_ambiguous_write_with_no_object_is_pending(self):
        empty = FakeS3()
        reference = {"version_id": "version-0001", "receipt_sha256": "a" * 64}
        result = admission.reconcile(
            empty, plan=self.plan, approval=approval(),
            host={"host_id": HOST, "host_epoch": 3}, reference=reference, now=NOW)
        self.assertEqual(result["state"], "verifying")
        self.assertEqual(result["result"], "pending")
        self.assertEqual(result["error"], "receipt-absent")
        self.assertFalse(result["verified"])

    def test_present_object_with_uncertain_ack_never_promotes(self):
        reference, row, raw = publish(self.fake, self.plan)
        result = admission.reconcile(
            self.fake, plan=self.plan, approval=approval(),
            host={"host_id": HOST, "host_epoch": 3}, reference=reference, now=NOW)
        self.assertEqual(result["state"], "verifying")
        self.assertEqual(result["result"], "reconciliation-required")
        self.assertEqual(result["error"], "receipt-ack-unconfirmed")
        self.assertFalse(result["verified"])
        self.assertIsNone(result["record"])

    def test_absent_receipt_is_pending_not_success(self):
        empty = FakeS3()
        reference = {"version_id": "version-0001", "receipt_sha256": "a" * 64}
        result = admission.admit(
            empty, plan=self.plan, approval=approval(),
            host={"host_id": HOST, "host_epoch": 3}, reference=reference, now=NOW)
        self.assertEqual(result["state"], "verifying")
        self.assertEqual(result["result"], "pending")
        self.assertEqual(result["error"], "receipt-absent")
        self.assertFalse(result["verified"])

    def test_transport_failure_is_unavailable_not_absent(self):
        reference, row, raw = publish(self.fake, self.plan)
        self.fake.get_error = FakeError("AccessDenied")
        with self.assertRaises(admission.ReceiptUnavailable):
            admission.admit(self.fake, plan=self.plan, approval=approval(),
                            host={"host_id": HOST, "host_epoch": 3},
                            reference=reference, now=NOW)

    # -- independent evidence ------------------------------------------
    def test_self_asserted_success_is_not_evidence(self):
        observation = accreditation(self.plan)
        row = make_receipt(self.plan, observation=observation)
        result = run_admit(self.fake, self.plan, row=row)
        self.assertEqual(result["state"], "verifying")
        self.assertFalse(result["verified"])

    def test_evidence_contract(self):
        cases = (
            (evidence(self.plan, runtime_observed_sha256="e" * 64),
             "evidence-runtime-mismatch"),
            (evidence(self.plan, restore_receipt_sha256="0" * 64),
             "invalid-evidence"),
            (evidence(self.plan, release_digest="8" * 64),
             "evidence-binding-mismatch"),
            (evidence(self.plan, sha=OTHER_SHA),
             "evidence-binding-mismatch"),
            (evidence(self.plan, checks={"runtime_inventory": "pass"}),
             "evidence-checks-incomplete"),
            (evidence(self.plan, observed_at="2026-12-17T13:00:00+00:00"),
             "evidence-time-outside-request"),
            (evidence(self.plan, observed_at="2026-12-17T09:00:00+00:00"),
             "evidence-time-outside-request"),
        )
        for value, code in cases:
            with self.assertRaises(admission.ReceiptRejected) as caught:
                run_admit(self.fake, self.plan, evidence_value=value)
            self.assertEqual(caught.exception.code, code)
        failed = make_receipt(self.plan, state="failed", reason="stage-failed")
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, row=failed,
                      evidence_value=evidence(self.plan))
        self.assertEqual(caught.exception.code, "unexpected-evidence")

    # -- plan / time -----------------------------------------------------
    def test_plan_must_be_immutable_and_non_authorizing(self):
        for field, value, code in (
                ("deployment_authorized", True, "plan-not-preparation-only"),
                ("immutable", False, "plan-not-immutable"),
                ("target", "qa", "unsupported-target"),
                ("correlation_id", "f" * 64, "invalid-plan-correlation")):
            plan = dict(self.plan, **{field: value})
            with self.assertRaises(admission.ReceiptRejected) as caught:
                run_admit(self.fake, plan)
            self.assertEqual(caught.exception.code, code)

    def test_receipt_time_outside_request(self):
        row = make_receipt(self.plan, started_at="2026-12-17T09:00:00+00:00")
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, row=row)
        self.assertEqual(caught.exception.code, "receipt-time-outside-request")
        row = make_receipt(self.plan, completed_at="2026-12-17T13:00:00+00:00")
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, row=row)
        self.assertEqual(caught.exception.code, "receipt-time-outside-request")

    def test_blocked_receipt_projects_blocked(self):
        row = make_receipt(self.plan, state="blocked", reason="stage-blocked")
        result = run_admit(self.fake, self.plan, row=row)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["result"], "receipt-blocked")
        self.assertEqual(result["error"], "stage-blocked")
        self.assertFalse(result["verified"])
        self.assertEqual(result["record"]["state"], "blocked")

    # -- delivery binding ------------------------------------------------
    def test_receipt_must_repeat_the_control_delivery(self):
        cases = (
            ({"nonce": "0" * 64}, "delivery-nonce-mismatch"),
            ({"operation_id": "b" * 64}, "delivery-mismatch"),
            ({"manifest_digest": "8" * 64}, "release-digest-mismatch"),
            ({"sequence": 8}, "delivery-mismatch"),
        )
        for overrides, code in cases:
            with self.subTest(overrides=overrides):
                row = make_receipt(self.plan)
                delivery = seed_delivery(self.fake, self.plan, row, **overrides)
                with self.assertRaises(admission.ReceiptRejected) as caught:
                    run_admit(self.fake, self.plan, row=row,
                              delivery=delivery)
                self.assertEqual(caught.exception.code, code)

    def test_slot_version_and_digest_are_the_pinned_ones(self):
        row = make_receipt(self.plan)
        delivery = seed_delivery(self.fake, self.plan, row)
        with self.assertRaises(admission.ReceiptRejected) as caught:
            run_admit(self.fake, self.plan, row=row,
                      delivery=dict(delivery, slot_sha256="c" * 64))
        self.assertEqual(caught.exception.code, "delivery-slot-mismatch")

    def test_missing_slot_version_is_never_success(self):
        with self.assertRaises(admission.ReceiptUnavailable) as caught:
            run_admit(self.fake, self.plan,
                      delivery={"slot_version_id": "missing-version",
                                "slot_sha256": "c" * 64})
        self.assertEqual(caught.exception.code, "delivery-slot-absent")


class HostPullProjectionTests(unittest.TestCase):
    """Contract-matrix rows 2-7, 11, 16-18, 33-37: explicit v2 projection."""

    def setUp(self):
        self.plan = make_plan()

    def match(self, row=None, expected=None):
        return ledger.match_host_pull_receipt(
            row if row is not None else control_receipt_row(self.plan),
            expected if expected is not None else control_expected(self.plan),
            started_at=self.plan["created"], now=NOW.isoformat())

    def test_host_names_are_mapped_in_one_adapter(self):
        pins = control_pins(self.plan)
        self.assertEqual(pins["ci_run"], self.plan["ci_run"])
        self.assertEqual(pins["ci_attempt"], self.plan["ci_attempt"])
        self.assertEqual(pins["publisher_run"], self.plan["publisher_run"])
        self.assertEqual(pins["publisher_attempt"], self.plan["publisher_attempt"])
        self.assertEqual(pins["artifact_id"], self.plan["artifact_id"])
        # Bare Host digest -> sha256: Control form, and back.
        self.assertEqual(pins["github_digest"], self.plan["github_digest"])
        self.assertEqual(receipt_contract.digest_to_host(
            pins["github_digest"]), BPR_DIGEST)
        self.assertEqual(pins["runtime_digest"], MANIFEST)
        with self.assertRaises(ValueError):
            receipt_contract.digest_from_host(self.plan["github_digest"])
        with self.assertRaises(ValueError):
            receipt_contract.digest_to_host(BPR_DIGEST)

    def test_valid_host_receipt_projects_verifying_never_succeeded(self):
        result = self.match()
        self.assertTrue(result["contract_matched"])
        self.assertEqual(result["state"], "verifying")
        self.assertFalse(result["deployment_verified"])
        self.assertEqual(result["transport"], "host-pull")

    def test_v2_never_carries_ssm_identity(self):
        self.assertTrue(ledger.PROD_FIELDS_V2.isdisjoint(ledger.PROD_SSM_FIELDS))
        row = control_receipt_row(self.plan)
        for field in sorted(ledger.PROD_SSM_FIELDS):
            self.assertNotIn(field, row)
            with self.assertRaises(ValueError):
                self.match(dict(row, **{field: "1"}))
            # A Host receipt carrying an SSM field is not the closed schema.
            with self.assertRaises(admission.ReceiptRejected):
                run_admit(FakeS3(), self.plan,
                          row=make_receipt(self.plan, **{field: "1"}))

    def test_v2_rejects_divergent_or_unnormalized_pins(self):
        for expected in (
                control_expected(self.plan, ci_run=self.plan["ci_run"] + 1),
                control_expected(self.plan, host_epoch=4),
                control_expected(self.plan, sequence=8),
                control_expected(self.plan, github_digest="sha256:" + "0" * 64)):
            with self.assertRaises(ValueError):
                self.match(expected=expected)
        with self.assertRaises(ValueError):
            # Bare digest is not a canonical Control pin.
            self.match(dict(control_receipt_row(self.plan),
                            github_digest=BPR_DIGEST))
        with self.assertRaises(ValueError):
            # correlation_id is recomputed, never trusted from the receipt.
            self.match(dict(control_receipt_row(self.plan),
                            correlation_id="f" * 64))

    def test_v2_cannot_declare_success(self):
        for overrides in ({"state": "succeeded"},
                          {"deployment_verified": True},
                          {"execution_authorized": True},
                          {"commercial_recovery_verified": True},
                          {"transport": "ssm"}):
            with self.assertRaises(ValueError):
                self.match(control_receipt_row(self.plan, **overrides))

    def test_v2_time_window_is_closed(self):
        for observed in ("2026-12-17T09:00:00+00:00",
                         "2026-12-17T13:00:00+00:00"):
            with self.assertRaises(ValueError):
                self.match(control_receipt_row(self.plan, observed_at=observed))

    def test_admission_projection_is_explicitly_host_pull(self):
        fake = FakeS3()
        result = run_admit(fake, self.plan)
        self.assertEqual(result["transport"], "host-pull")
        self.assertEqual(result["control_receipt"]["state"], "verifying")
        self.assertFalse(result["control_receipt"]["deployment_verified"])
        self.assertIsNone(result["ssm_identity"])
        self.assertEqual(result["ssm_identity_source"],
                         admission.SSM_IDENTITY_SOURCE)
        self.assertEqual(result["receipt"]["ssm_identity"], None)
        self.assertEqual(result["receipt"]["control_receipt_state"], "verifying")
        promoted = run_admit(fake, self.plan,
                             evidence_value=evidence(self.plan))
        self.assertEqual(promoted["state"], "succeeded")
        # The v2 receipt itself never becomes succeeded by pin coincidence.
        self.assertEqual(promoted["control_receipt"]["state"], "verifying")
        self.assertFalse(promoted["control_receipt"]["deployment_verified"])

    def test_ambiguous_projection_never_builds_a_control_receipt(self):
        fake = FakeS3()
        reference, _, _ = publish(fake, self.plan)
        fake.seed(transport.host_receipt_key(HOST, OP), b"{}")
        result = admission.reconcile(
            fake, plan=self.plan, approval=approval(),
            host={"host_id": HOST, "host_epoch": 3}, reference=reference,
            now=NOW)
        self.assertEqual(result["result"], "reconciliation-required")
        self.assertIsNone(result["control_receipt"])
        self.assertIsNone(result["ssm_identity"])
        self.assertFalse(result["verified"])


class InstallAccreditationTests(unittest.TestCase):
    """release.install: consumed release, successor latch and installer."""

    def setUp(self):
        self.fake = FakeS3()
        self.plan = make_plan()

    def approve(self, **kwargs):
        return signed_approval(type=admission.RELEASE_INSTALL, **kwargs)

    def admit_install(self, *, observation=None, approval_obj=None, host=None,
                      history=(), row=None, key=None, now=NOW):
        approval_obj = approval_obj or self.approve()
        if row is None:
            obs = (observation if observation is not None
                   else install_accreditation(self.plan))
            row = make_receipt(self.plan,
                               operation_type=admission.RELEASE_INSTALL,
                               observation=obs,
                               approval_row_value=approval_obj["row"])
        reference, _, _ = publish(self.fake, self.plan, row, key=key)
        return admission.admit(
            self.fake, plan=self.plan, approval=approval_obj,
            host=host or {"host_id": HOST, "host_epoch": 3},
            reference=reference, history=history, now=now)

    def rejected(self, code="invalid-observation", **kwargs):
        with self.assertRaises(admission.ReceiptRejected) as caught:
            self.admit_install(**kwargs)
        self.assertEqual(caught.exception.code, code)

    def test_valid_install_is_admitted_as_verifying_only(self):
        result = self.admit_install()
        self.assertEqual(result["state"], "verifying")
        self.assertEqual(result["result"], "admitted")
        self.assertFalse(result["verified"])
        self.assertIsNone(result["error"])
        self.assertEqual(result["record"]["state"], "verifying")
        self.assertFalse(result["record"]["verified"])
        self.assertEqual(result["record"]["release_name"], SHA + "-" + MANIFEST)
        # No v2 control receipt is fabricated for install, and the matching
        # receipt alone never projects success.
        self.assertIsNone(result["control_receipt"])
        self.assertIsNone(result["receipt"]["control_receipt_state"])
        self.assertFalse(result["receipt"]["deployment_verified"])
        # Latch retention: admission never writes (no put_object, no unlock).
        self.assertEqual(self.fake.writes, 0)
        self.assertEqual({key for key, _ in self.fake.reads},
                         {transport.host_receipt_key(HOST, OP),
                          transport.host_slot_key(HOST)})

    def test_install_field_set_is_exact(self):
        self.rejected(observation=install_accreditation(self.plan, extra="x"))
        missing = install_accreditation(self.plan)
        missing.pop("installer")
        self.rejected(observation=missing)

    def test_staging_and_install_schemas_never_interchange(self):
        # An install receipt carrying the staging accreditation ...
        self.rejected(row=make_receipt(
            self.plan, operation_type=admission.RELEASE_INSTALL,
            observation=accreditation(self.plan)))
        # ... and a staging receipt carrying the installation accreditation.
        self.rejected(row=make_receipt(
            self.plan, observation=install_accreditation(self.plan)))

    def test_release_name_sha_and_digest_must_agree(self):
        for observation in (
                install_accreditation(self.plan, sha=OTHER_SHA,
                                      release_name=SHA + "-" + MANIFEST),
                install_accreditation(self.plan, release_name="not-a-release"),
                install_accreditation(self.plan, release_digest="5" * 64),
                install_accreditation(self.plan, sha="1" * 39)):
            self.rejected(observation=observation)
        # A coherent but foreign candidate is caught by the plan binding.
        self.rejected(code="candidate-sha-mismatch",
                      observation=install_accreditation(self.plan,
                                                        sha=OTHER_SHA))
        self.rejected(code="correlation-mismatch",
                      observation=install_accreditation(self.plan,
                                                        correlation_id="f" * 64))

    def test_latch_must_be_the_successor_of_an_admissible_phase(self):
        cases = ({"phase_after": "command-recorded"},
                 {"phase_after": None},
                 {"phase_before": "reserved"},
                 {"phase_before": "reconciliation-required"},
                 {"etag_after": '"' + "a" * 32 + '"'},
                 {"etag_before": "a" * 32},
                 {"version_id_after": "latch-version-1"},
                 {"generation": 0},
                 {"generation": True})
        for override in cases:
            latch = dict(install_accreditation(self.plan)["latch"], **override)
            self.rejected(observation=install_accreditation(self.plan,
                                                            latch=latch))

    def test_installer_must_be_the_verified_fixed_installer(self):
        for override in ({"verified": False}, {"state": "failed"},
                         {"returncode": 1}, {"returncode": False},
                         {"schema": "other-installer-v1"}):
            installer = dict(install_accreditation(self.plan)["installer"],
                             **override)
            self.rejected(observation=install_accreditation(
                self.plan, installer=installer))

    def test_operations_describe_the_consumed_state(self):
        for override in ({"installation_marker": "present"},
                         {"lock_held": False},
                         {"journal_state": "switching"},
                         {"activation_state": "inactive"}):
            operations = dict(
                install_accreditation(self.plan)["operations"], **override)
            self.rejected(observation=install_accreditation(
                self.plan, operations=operations))
        operations = install_accreditation(self.plan)["operations"]
        operations.pop("installation_marker")
        self.rejected(observation=install_accreditation(self.plan,
                                                        operations=operations))

    def test_backup_and_installed_at_are_canonical(self):
        backup = dict(install_accreditation(self.plan)["backup"],
                      captured="2026-12-17T10:30:00")
        self.rejected(code="invalid-backup-captured",
                      observation=install_accreditation(self.plan,
                                                        backup=backup))
        self.rejected(code="invalid-installed-at",
                      observation=install_accreditation(
                          self.plan, installed_at="2026-12-17T10:38:00"))

    def test_install_accreditation_cannot_declare_success(self):
        for override in ({"deployment_verified": True},
                         {"execution_authorized": True}):
            with self.assertRaises(admission.ReceiptRejected) as caught:
                self.admit_install(observation=install_accreditation(
                    self.plan, **override))
            self.assertEqual(caught.exception.code,
                             "observation-declares-success")

    def test_foreign_host_is_rejected(self):
        row = make_receipt(self.plan, host_id="other-host",
                           operation_type=admission.RELEASE_INSTALL,
                           observation=install_accreditation(self.plan))
        with self.assertRaises(admission.ReceiptRejected) as caught:
            self.admit_install(row=row,
                               key=transport.host_receipt_key(HOST, OP))
        self.assertEqual(caught.exception.code, "foreign-host")

    def test_install_requires_install_approval(self):
        with self.assertRaises(admission.ReceiptRejected) as caught:
            self.admit_install(approval_obj=approval())
        self.assertEqual(caught.exception.code, "approval-mismatch")

    def test_install_requires_the_signed_owner_pin(self):
        with self.assertRaises(admission.ReceiptRejected) as caught:
            self.admit_install(
                approval_obj=approval(type=admission.RELEASE_INSTALL))
        self.assertEqual(caught.exception.code, "signed-approval-required")

    def test_latch_generation_must_match_the_signed_pin(self):
        row = install_accreditation(self.plan)
        changed = dict(row["latch"], generation=row["latch"]["generation"] + 1)
        with self.assertRaises(admission.ReceiptRejected) as caught:
            self.admit_install(
                observation=install_accreditation(self.plan, latch=changed))
        self.assertEqual(caught.exception.code, "latch-generation-mismatch")

    def test_ambiguous_install_publication_is_fail_closed(self):
        row = make_receipt(self.plan, operation_type=admission.RELEASE_INSTALL,
                           observation=install_accreditation(self.plan))
        reference, _, _ = publish(self.fake, self.plan, row)
        self.fake.seed(transport.host_receipt_key(HOST, OP), b"{}")
        result = admission.reconcile(
            self.fake, plan=self.plan, approval=self.approve(),
            host={"host_id": HOST, "host_epoch": 3}, reference=reference,
            now=NOW)
        self.assertEqual(result["state"], "verifying")
        self.assertEqual(result["result"], "reconciliation-required")
        self.assertEqual(result["error"], "receipt-version-ambiguous")
        self.assertFalse(result["verified"])
        self.assertIsNone(result["record"])
        self.assertIsNone(result["control_receipt"])


if __name__ == "__main__":
    unittest.main()
