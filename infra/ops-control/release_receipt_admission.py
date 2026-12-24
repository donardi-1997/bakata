"""Authenticated Host Agent receipt admission for Bakata Control.

Control-side counterpart of ``infra/host-agent/host_agent_receipt.py``. The
caller injects an S3 client (never a browser, never the Host Agent itself),
the immutable release plan, the pinned owner approval, the provisioned host
identity, an independently pinned receipt object reference and, optionally,
independent runtime/backup/restore evidence. This module:

- reads at most the exact pinned receipt version (no listing, no mutable
  latest pointer, no fallback) and re-validates the closed canonical schema;
- binds host identity, approval pins, correlation id, candidate SHA, Full CI
  and BPR/artifact pins and the host latch epoch/sequence to the plan and
  approval, and binds the receipt to the exact operation Control projected in
  the slot (operation id, nonce, host identity, slot version/digest, approval
  pin, release digest and, for install, the signed latch generation);
- reconciles ambiguous publications fail-closed (present with uncertain ACK,
  several versions, absent object): never an optimistic success;
- rejects downgrade, replay, foreign host, unpinned SHA, stale epoch,
  unknown schema and duplicate receipts against an append-only history;
- promotes ``succeeded/verified`` only with independent evidence (observed
  runtime plus backup/restore). A receipt that merely says "ok" -- or claims
  ``deployment_verified``/``execution_authorized`` -- never promotes;
- returns a sanitized projection (state, result, error, receipt reference)
  in the ``release_center`` state vocabulary for the read-only portal, plus
  the admission record a trusted backend may append.

It never writes (no PutObject), never dispatches and never calls AWS outside
the injected client. Authenticity in this contract is object-level: pinned
VersionId + raw SHA-256 + S3 checksum/SSE + closed canonical schema + the
pinned owner approval digest. The Host Agent receipt carries no
cryptographic signature, so it is never treated as self-authenticating.
"""
import datetime as dt
import hashlib
import json
import re

import release_center as center
import release_host_pull as host_pull
import release_ledger as ledger
import release_receipt as receipt_contract
import release_receipt_transport as transport

MAX_BYTES = transport.MAX_BYTES

RECEIPT_SCHEMA = "bakata-host-agent-receipt-v1"
ACCREDITATION_SCHEMA = "bakata-host-agent-staging-accreditation-v1"
INSTALL_ACCREDITATION_SCHEMA = "bakata-host-agent-installation-accreditation-v1"
INSTALLER_SCHEMA = "bakata-prod-release-cli-v1"
APPROVAL_SCHEMA = "bakata-host-agent-approval-v1"
SIGNED_APPROVAL_SCHEMA = "bakata-host-agent-signed-approval-v1"
PROJECTION_SCHEMA = "bakata-control-receipt-projection-v1"
RECORD_SCHEMA = "bakata-control-receipt-admission-record-v1"
EVIDENCE_SCHEMA = "bakata-control-receipt-independent-evidence-v1"

RELEASE_STAGE = "release.stage"
RELEASE_INSTALL = "release.install"
HOST_PULL_OPERATIONS = (RELEASE_STAGE, RELEASE_INSTALL)
RECEIPT_STATES = ("succeeded", "blocked", "failed")

SHA = re.compile(r"[a-f0-9]{40}")
HEX64 = re.compile(r"[a-f0-9]{64}")
HOST_ID = re.compile(r"[a-z0-9][a-z0-9-]{2,63}")
SUB = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
GITHUB_DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
RELEASE_NAME = re.compile(r"[0-9a-f]{40}-[0-9a-f]{64}")
REASON = re.compile(r"[a-z0-9-]{1,40}")
JOURNAL_STATE = re.compile(r"[a-z0-9-]{1,64}")
BACKUP_ID = re.compile(r"backup-[0-9]{8}T[0-9]{6}Z")
ETAG = re.compile(r'"[0-9a-f]{32}"')
ZERO = "0" * 64
MAX_INT = 10 ** 16 - 1
MAX_COMPOSITE = 64 * 1024 * 1024
MAX_EXPANDED = 256 * 1024 * 1024
MAX_FILES = 4096
POLICIES = ("no-data-change", "backward-compatible")
BLOCKING_JOURNAL_STATES = ("switching", "verifying", "reconciliation-required")
# Latch phases a release.install may consume and the only successor it writes
# (mirrors host_agent_install.LATCH_ADMISSIBLE/LATCH_SUCCESSOR).
INSTALL_LATCH_ADMISSIBLE = frozenset(("send-intent",))
INSTALL_LATCH_SUCCESSOR = "reconciliation-required"

# Exact producer schemas, duplicated on purpose (Control must not import the
# Host Agent package). scripts/test_bakata_ops_receipt_admission.py compares
# every set with the producer module.
RECEIPT_FIELDS = frozenset((
    "schema", "operation_id", "nonce", "host_id", "host_epoch", "sequence",
    "type", "profile", "state", "reason", "slot_version_id", "slot_sha256",
    "claim_version_id", "claim_sha256", "approval_version_id",
    "approval_sha256", "started_at", "completed_at", "observation",
    "observation_sha256", "release_name", "release_digest",
    "deployment_verified", "execution_authorized"))
ACCREDITATION_FIELDS = frozenset((
    "schema", "operation_id", "correlation_id", "sha", "release_name",
    "release_digest", "composite", "bpr", "migration_policy",
    "executor_package_sha256", "predecessor", "file_count", "content_bytes",
    "staged_at", "deployment_verified", "execution_authorized", "operations"))
# release.install consumes a staged release: the producer accredits the
# consumed release, the successor latch and the installer, not the prepared
# artifact. These sets mirror host_agent_install.validate_accreditation.
INSTALL_ACCREDITATION_FIELDS = frozenset((
    "schema", "operation_id", "correlation_id", "sha", "release_name",
    "release_digest", "predecessor", "backup", "operations", "latch",
    "installer", "installed_at", "deployment_verified",
    "execution_authorized"))
INSTALL_OPERATIONS_FIELDS = frozenset((
    "lock_path", "lock_held", "journal_path", "journal_state",
    "activation_path", "activation_state", "releases_root",
    "installation_marker"))
INSTALL_LATCH_FIELDS = frozenset((
    "generation", "phase_before", "phase_after", "version_id_before",
    "etag_before", "version_id_after", "etag_after"))
INSTALL_INSTALLER_FIELDS = frozenset((
    "schema", "state", "verified", "returncode"))
APPROVAL_FIELDS = frozenset((
    "schema", "operation_id", "type", "parameters_sha256", "host_id",
    "host_epoch", "sequence", "owner_sub", "not_before", "claim_before",
    "approved_at"))
OPERATIONS_FIELDS = frozenset((
    "lock_path", "lock_held", "journal_path", "journal_state",
    "activation_path", "activation_state", "backup", "releases_root"))
BACKUP_FIELDS = frozenset((
    "directory", "captured", "database_sha256", "wordpress_sha256"))
PLAN_FIELDS = frozenset((
    "schema", "state", "sha", "target", "ci_run", "ci_attempt", "artifact_id",
    "publisher_run", "publisher_attempt", "github_digest", "correlation_id",
    "created", "immutable", "deployment_authorized"))
REFERENCE_FIELDS = frozenset(("version_id", "receipt_sha256"))
HOST_FIELDS = frozenset(("host_id", "host_epoch"))
APPROVAL_OBJECT_FIELDS = frozenset(("row", "version_id", "sha256"))
EVIDENCE_FIELDS = frozenset((
    "schema", "sha", "correlation_id", "release_digest",
    "runtime_expected_sha256", "runtime_observed_sha256",
    "backup_receipt_sha256", "restore_receipt_sha256", "checks", "observed_at"))
RECORD_FIELDS = frozenset((
    "schema", "correlation_id", "sha", "operation_id", "host_id", "host_epoch",
    "sequence", "receipt_version_id", "receipt_sha256", "receipt_state",
    "release_name", "release_digest", "plan_sha256", "evidence_sha256",
    "state", "verified", "reason", "admitted_at"))

# Portal projection results. ``state`` is always a release_center.STATES value.
RESULTS = ("pending", "reconciliation-required", "admitted", "promoted",
           "receipt-blocked", "receipt-failed")
# SSM identity (command_id, managed_node, document, document_version) can only
# come from a verified Control dispatch record. The Host Agent receipt never
# carries it, so the host-pull projection always reports it as absent instead
# of fabricating it.
SSM_IDENTITY_SOURCE = "control-dispatch-record-only"


class AdmissionError(ValueError):
    """Sanitized fail-closed outcome; never carries payload text."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class ReceiptRejected(AdmissionError):
    """Definitive contract violation: retrying the same input cannot help."""


class ReceiptUnavailable(AdmissionError):
    """Object state could not be proven: reconcile, never infer success."""


def _matches(value, regex):
    return isinstance(value, str) and regex.fullmatch(value) is not None


def _hex(value):
    return _matches(value, HEX64) and value != ZERO


def _version(value):
    if (not isinstance(value, str) or not 0 < len(value) <= 1024
            or value == "null" or any(not 33 <= ord(c) <= 126 for c in value)):
        raise ReceiptRejected("invalid-receipt-version")
    return value


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate-key")
        value[key] = item
    return value


def _json(raw):
    return json.loads(raw, object_pairs_hook=_unique)


def _parse_time(value, name="time"):
    if not isinstance(value, str):
        raise ReceiptRejected("invalid-" + name)
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        raise ReceiptRejected("invalid-" + name) from None
    if parsed.tzinfo is None:
        raise ReceiptRejected("invalid-" + name)
    try:
        return parsed.astimezone(dt.timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        raise ReceiptRejected("invalid-" + name) from None


def _canonical_time(value, name="time"):
    """Parse and require the exact UTC ISO spelling the producer emits."""
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            raise ReceiptRejected("invalid-" + name)
        value = value.astimezone(dt.timezone.utc).isoformat()
    parsed = _parse_time(value, name)
    if parsed.isoformat() != value:
        raise ReceiptRejected("noncanonical-" + name)
    return parsed


def _clock(now):
    if now is None:
        return dt.datetime.now(dt.timezone.utc)
    if isinstance(now, dt.datetime):
        if now.tzinfo is None:
            raise ReceiptRejected("invalid-clock")
        return now.astimezone(dt.timezone.utc)
    return _parse_time(now, "clock")


# -- closed schema validation -------------------------------------------------

def validate_plan(plan):
    """Accept only the immutable, non-authorizing release request."""
    if type(plan) is not dict or set(plan) != PLAN_FIELDS:
        raise ReceiptRejected("invalid-plan")
    if plan.get("schema") != center.SCHEMA:
        raise ReceiptRejected("invalid-plan")
    if plan.get("target") != "production":
        raise ReceiptRejected("unsupported-target")
    if plan.get("immutable") is not True:
        raise ReceiptRejected("plan-not-immutable")
    if plan.get("deployment_authorized") is not False:
        raise ReceiptRejected("plan-not-preparation-only")
    if plan.get("state") not in center.STATES:
        raise ReceiptRejected("invalid-plan")
    if not _matches(plan.get("sha"), SHA):
        raise ReceiptRejected("invalid-plan")
    for key in ("ci_run", "ci_attempt", "artifact_id",
                "publisher_run", "publisher_attempt"):
        if type(plan.get(key)) is not int or not 0 < plan[key] <= MAX_INT:
            raise ReceiptRejected("invalid-plan")
    if not _matches(plan.get("github_digest"), GITHUB_DIGEST):
        raise ReceiptRejected("invalid-plan")
    try:
        correlation = center.correlation_id(
            plan["sha"], "production", plan["ci_run"], plan["ci_attempt"],
            plan["artifact_id"])
    except Exception:
        raise ReceiptRejected("invalid-plan") from None
    if plan.get("correlation_id") != correlation:
        raise ReceiptRejected("invalid-plan-correlation")
    _canonical_time(plan.get("created"), "plan-created")
    return plan


def validate_approval(approval):
    """Owner approval object: pinned version plus its canonical digest.

    For signed approvals the receipt repeats the digest of the entire
    document, while the operation identity lives in the inner approval.
    The input pin is independently trusted; signature verification belongs
    to the Host before claim. Historical unsigned pins still match their row.
    """
    if type(approval) is not dict or set(approval) != APPROVAL_OBJECT_FIELDS:
        raise ReceiptRejected("invalid-approval")
    document = approval.get("row")
    row = document
    if type(document) is dict and document.get("schema") == SIGNED_APPROVAL_SCHEMA:
        if (set(document) != {"schema", "approval", "owner_act"}
                or type(document["owner_act"]) is not dict
                or document["owner_act"].get("purpose") != "owner-authorization"):
            raise ReceiptRejected("invalid-approval")
        row = document["approval"]
    if (type(row) is not dict or set(row) != APPROVAL_FIELDS
            or row.get("schema") != APPROVAL_SCHEMA):
        raise ReceiptRejected("invalid-approval")
    if row.get("type") not in HOST_PULL_OPERATIONS:
        raise ReceiptRejected("unsupported-operation")
    if (not _matches(row.get("operation_id"), HEX64)
            or not _matches(row.get("parameters_sha256"), HEX64)
            or not _matches(row.get("host_id"), HOST_ID)
            or not _matches(row.get("owner_sub"), SUB)):
        raise ReceiptRejected("invalid-approval")
    if type(row.get("host_epoch")) is not int or not 0 < row["host_epoch"] <= MAX_INT \
            or type(row.get("sequence")) is not int or not 0 < row["sequence"] <= MAX_INT:
        raise ReceiptRejected("invalid-approval")
    not_before = _canonical_time(row.get("not_before"), "not-before")
    claim_before = _canonical_time(row.get("claim_before"), "claim-before")
    _canonical_time(row.get("approved_at"), "approved-at")
    if not not_before < claim_before:
        raise ReceiptRejected("invalid-approval")
    version = _version(approval.get("version_id"))
    digest = approval.get("sha256")
    if not _matches(digest, HEX64):
        raise ReceiptRejected("invalid-approval")
    if _digest(_canonical(document)) != digest:
        raise ReceiptRejected("approval-digest-mismatch")
    return row, version, digest


def _host(host):
    if type(host) is not dict or set(host) != HOST_FIELDS:
        raise ReceiptRejected("invalid-host-identity")
    if not _matches(host.get("host_id"), HOST_ID):
        raise ReceiptRejected("invalid-host-identity")
    if type(host.get("host_epoch")) is not int or not 0 < host["host_epoch"] <= MAX_INT:
        raise ReceiptRejected("invalid-host-identity")
    return host["host_id"], host["host_epoch"]


def _reference(reference):
    if type(reference) is not dict or set(reference) != REFERENCE_FIELDS:
        raise ReceiptRejected("invalid-receipt-reference")
    version = _version(reference.get("version_id"))
    digest = reference.get("receipt_sha256")
    if not _matches(digest, HEX64):
        raise ReceiptRejected("invalid-receipt-reference")
    return version, digest


def _validate_accreditation(row):
    """Closed staging accreditation (producer-owned shape, re-checked here)."""
    if (type(row) is not dict or set(row) != ACCREDITATION_FIELDS
            or row.get("schema") != ACCREDITATION_SCHEMA):
        raise ReceiptRejected("invalid-observation")
    for key in ("operation_id", "correlation_id", "release_digest",
                "executor_package_sha256"):
        if not _hex(row.get(key)):
            raise ReceiptRejected("invalid-observation")
    if not _matches(row.get("sha"), SHA):
        raise ReceiptRejected("invalid-observation")
    name = row.get("release_name")
    if (not isinstance(name, str) or not RELEASE_NAME.fullmatch(name)
            or name != row["sha"] + "-" + row["release_digest"]):
        raise ReceiptRejected("invalid-observation")
    composite = row.get("composite")
    if (type(composite) is not dict
            or set(composite) != {"digest", "version_id", "bytes"}
            or not _hex(composite.get("digest"))
            or type(composite.get("bytes")) is not int
            or not 0 < composite["bytes"] <= MAX_COMPOSITE):
        raise ReceiptRejected("invalid-observation")
    _version(composite.get("version_id"))
    bpr = row.get("bpr")
    if (type(bpr) is not dict
            or set(bpr) != {"ci_run_id", "ci_run_attempt", "run_id",
                            "run_attempt", "artifact_id", "artifact_sha256"}
            or not _hex(bpr.get("artifact_sha256"))):
        raise ReceiptRejected("invalid-observation")
    for key in ("ci_run_id", "ci_run_attempt", "run_id", "run_attempt",
                "artifact_id"):
        if type(bpr.get(key)) is not int or not 0 < bpr[key] <= MAX_INT:
            raise ReceiptRejected("invalid-observation")
    policy = row.get("migration_policy")
    if (type(policy) is not dict or set(policy) != {"sha256", "policy"}
            or not _hex(policy.get("sha256"))
            or policy.get("policy") not in POLICIES):
        raise ReceiptRejected("invalid-observation")
    predecessor = row.get("predecessor")
    if (type(predecessor) is not dict
            or set(predecessor) != {"release_name", "runtime_sha256"}
            or not isinstance(predecessor.get("release_name"), str)
            or not RELEASE_NAME.fullmatch(predecessor["release_name"])
            or not _hex(predecessor.get("runtime_sha256"))
            or not predecessor["release_name"].endswith(
                "-" + predecessor["runtime_sha256"])):
        raise ReceiptRejected("invalid-observation")
    if (type(row.get("file_count")) is not int
            or not 0 < row["file_count"] <= MAX_FILES
            or type(row.get("content_bytes")) is not int
            or not 0 <= row["content_bytes"] <= MAX_EXPANDED):
        raise ReceiptRejected("invalid-observation")
    _canonical_time(row.get("staged_at"), "staged-at")
    if (row.get("deployment_verified") is not False
            or row.get("execution_authorized") is not False):
        raise ReceiptRejected("observation-declares-success")
    operations = row.get("operations")
    if (type(operations) is not dict or set(operations) != OPERATIONS_FIELDS
            or operations.get("lock_held") is not True):
        raise ReceiptRejected("invalid-observation")
    for key in ("lock_path", "journal_path", "activation_path", "releases_root"):
        value = operations.get(key)
        if (not isinstance(value, str) or not 0 < len(value) <= 1024
                or "\x00" in value):
            raise ReceiptRejected("invalid-observation")
    if (not isinstance(operations.get("journal_state"), str)
            or not JOURNAL_STATE.fullmatch(operations["journal_state"])
            or operations["journal_state"] in BLOCKING_JOURNAL_STATES
            or operations.get("activation_state") not in ("active", "pending")):
        raise ReceiptRejected("invalid-observation")
    backup = operations.get("backup")
    if (type(backup) is not dict or set(backup) != BACKUP_FIELDS
            or not isinstance(backup.get("directory"), str)
            or not BACKUP_ID.fullmatch(backup["directory"])
            or not _hex(backup.get("database_sha256"))
            or not _hex(backup.get("wordpress_sha256"))):
        raise ReceiptRejected("invalid-observation")
    _canonical_time(backup.get("captured"), "backup-captured")
    return row


def _validate_install_accreditation(row):
    """Closed installation accreditation (producer-owned shape, re-checked).

    Mirrors ``host_agent_install.validate_accreditation``: the consumed release
    (name/digest), its predecessor runtime, the verified backup, the successor
    latch and the installer outcome. It deliberately does not reuse the staging
    shape: there is no composite/BPR/migration/executor pin here, and the
    predecessor is the consumed runtime (the producer does not require the
    staging suffix relation).
    """
    if (type(row) is not dict or set(row) != INSTALL_ACCREDITATION_FIELDS
            or row.get("schema") != INSTALL_ACCREDITATION_SCHEMA):
        raise ReceiptRejected("invalid-observation")
    for key in ("operation_id", "correlation_id", "release_digest"):
        if not _hex(row.get(key)):
            raise ReceiptRejected("invalid-observation")
    if not _matches(row.get("sha"), SHA):
        raise ReceiptRejected("invalid-observation")
    name = row.get("release_name")
    if (not isinstance(name, str) or not RELEASE_NAME.fullmatch(name)
            or name != row["sha"] + "-" + row["release_digest"]):
        raise ReceiptRejected("invalid-observation")
    predecessor = row.get("predecessor")
    if (type(predecessor) is not dict
            or set(predecessor) != {"release_name", "runtime_sha256"}
            or not isinstance(predecessor.get("release_name"), str)
            or not RELEASE_NAME.fullmatch(predecessor["release_name"])
            or not _hex(predecessor.get("runtime_sha256"))):
        raise ReceiptRejected("invalid-observation")
    backup = row.get("backup")
    if (type(backup) is not dict or set(backup) != BACKUP_FIELDS
            or not isinstance(backup.get("directory"), str)
            or not BACKUP_ID.fullmatch(backup["directory"])
            or not _hex(backup.get("database_sha256"))
            or not _hex(backup.get("wordpress_sha256"))):
        raise ReceiptRejected("invalid-observation")
    _canonical_time(backup.get("captured"), "backup-captured")
    operations = row.get("operations")
    if (type(operations) is not dict
            or set(operations) != INSTALL_OPERATIONS_FIELDS
            or operations.get("lock_held") is not True
            or operations.get("installation_marker") != "absent"
            or operations.get("journal_state") != "succeeded"
            or operations.get("activation_state") not in ("active", "pending")):
        raise ReceiptRejected("invalid-observation")
    for key in ("lock_path", "journal_path", "activation_path",
                "releases_root"):
        value = operations.get(key)
        if (not isinstance(value, str) or not 0 < len(value) <= 1024
                or "\x00" in value):
            raise ReceiptRejected("invalid-observation")
    latch = row.get("latch")
    if (type(latch) is not dict or set(latch) != INSTALL_LATCH_FIELDS
            or type(latch.get("generation")) is not int
            or latch["generation"] <= 0
            or latch.get("phase_before") not in INSTALL_LATCH_ADMISSIBLE
            or latch.get("phase_after") != INSTALL_LATCH_SUCCESSOR
            or not _matches(latch.get("etag_before"), ETAG)
            or not _matches(latch.get("etag_after"), ETAG)
            or latch["etag_before"] == latch["etag_after"]):
        raise ReceiptRejected("invalid-observation")
    for key in ("version_id_before", "version_id_after"):
        _version(latch.get(key))
    if latch["version_id_before"] == latch["version_id_after"]:
        raise ReceiptRejected("invalid-observation")
    installer = row.get("installer")
    if (type(installer) is not dict
            or set(installer) != INSTALL_INSTALLER_FIELDS
            or installer.get("schema") != INSTALLER_SCHEMA
            or installer.get("state") != "succeeded"
            or installer.get("verified") is not True
            or type(installer.get("returncode")) is not int
            or installer["returncode"] != 0):
        raise ReceiptRejected("invalid-observation")
    _canonical_time(row.get("installed_at"), "installed-at")
    if (row.get("deployment_verified") is not False
            or row.get("execution_authorized") is not False):
        raise ReceiptRejected("observation-declares-success")
    return row


def _validate_observation(operation, row):
    """Dispatch by receipt operation; the two schemas never interchange."""
    if operation == RELEASE_INSTALL:
        return _validate_install_accreditation(row)
    return _validate_accreditation(row)


def validate_receipt(row):
    """Closed Host Agent receipt, re-validated independently of the producer."""
    if type(row) is not dict:
        raise ReceiptRejected("invalid-receipt")
    if row.get("schema") != RECEIPT_SCHEMA:
        if isinstance(row.get("schema"), str):
            raise ReceiptRejected("unsupported-receipt-schema")
        raise ReceiptRejected("invalid-receipt")
    if set(row) != RECEIPT_FIELDS:
        raise ReceiptRejected("invalid-receipt")
    if (row.get("deployment_verified") is not False
            or row.get("execution_authorized") is not False):
        # A receipt is never authority: it cannot declare its own success.
        raise ReceiptRejected("receipt-declares-success")
    for key in ("operation_id", "nonce", "slot_sha256", "claim_sha256",
                "approval_sha256"):
        if not _matches(row.get(key), HEX64):
            raise ReceiptRejected("invalid-receipt")
    if not _matches(row.get("host_id"), HOST_ID):
        raise ReceiptRejected("invalid-receipt")
    for key in ("host_epoch", "sequence"):
        if type(row.get(key)) is not int or not 0 < row[key] <= MAX_INT:
            raise ReceiptRejected("invalid-receipt")
    for key in ("slot_version_id", "claim_version_id", "approval_version_id"):
        _version(row.get(key))
    if row.get("state") not in RECEIPT_STATES:
        raise ReceiptRejected("invalid-receipt")
    if row.get("type") not in HOST_PULL_OPERATIONS:
        raise ReceiptRejected("unsupported-operation")
    if row.get("profile") is not None:
        raise ReceiptRejected("invalid-receipt")
    reason = row.get("reason")
    if row["state"] == "succeeded":
        if reason is not None:
            raise ReceiptRejected("invalid-receipt")
    elif not isinstance(reason, str) or not REASON.fullmatch(reason):
        # Exact reason enums are producer-owned; Control only bounds the code
        # and never reads it as success.
        raise ReceiptRejected("invalid-receipt")
    started = _canonical_time(row.get("started_at"), "started-at")
    completed = _canonical_time(row.get("completed_at"), "completed-at")
    if started > completed:
        raise ReceiptRejected("invalid-receipt")
    if row["state"] == "succeeded":
        observation = row.get("observation")
        _validate_observation(row["type"], observation)
        if (observation["operation_id"] != row["operation_id"]
                or observation["release_name"] != row["release_name"]
                or observation["release_digest"] != row["release_digest"]):
            raise ReceiptRejected("invalid-observation")
        raw = _canonical(observation)
        if len(raw) > MAX_BYTES or _digest(raw) != row.get("observation_sha256"):
            raise ReceiptRejected("invalid-observation")
        if (not isinstance(row.get("release_name"), str)
                or not RELEASE_NAME.fullmatch(row["release_name"])
                or not _hex(row.get("release_digest"))
                or not row["release_name"].endswith("-" + row["release_digest"])):
            raise ReceiptRejected("invalid-receipt")
    elif (row.get("observation") is not None
          or row.get("observation_sha256") is not None
          or row.get("release_name") is not None
          or row.get("release_digest") is not None):
        raise ReceiptRejected("invalid-observation")
    return row


# -- binding to plan and approval --------------------------------------------

# The single Host -> Control pin adapter (contract matrix rows 2-7 and 11).
# Every divergent name is mapped here and nowhere else:
#   ci_run_id -> ci_run, ci_run_attempt -> ci_attempt,
#   run_id -> publisher_run, run_attempt -> publisher_attempt,
#   artifact_id -> artifact_id (same name), artifact_sha256 -> github_digest
#   (bare 64 hex -> sha256:<64hex>), release_digest -> runtime_digest.
HOST_PINS = (
    ("ci_run", ("bpr", "ci_run_id")),
    ("ci_attempt", ("bpr", "ci_run_attempt")),
    ("publisher_run", ("bpr", "run_id")),
    ("publisher_attempt", ("bpr", "run_attempt")),
    ("artifact_id", ("bpr", "artifact_id")),
    ("github_digest", ("bpr", "artifact_sha256")),
    ("runtime_digest", ("release_digest",)),
)
PLAN_PINS = ("ci_run", "ci_attempt", "publisher_run", "publisher_attempt",
             "artifact_id", "github_digest")


def host_pins(observation):
    """Map one Host observation to canonical Control pin names, exactly once."""
    if type(observation) is not dict:
        raise ReceiptRejected("invalid-observation")
    mapped = {}
    for name, path in HOST_PINS:
        value = observation
        for key in path:
            value = value.get(key) if type(value) is dict else None
        mapped[name] = value
    try:
        mapped["github_digest"] = receipt_contract.digest_from_host(
            mapped["github_digest"])
    except ValueError:
        raise ReceiptRejected("invalid-observation") from None
    return mapped


def _bind(receipt, plan, approval, approval_version, approval_sha,
          host_id, host_epoch):
    """Every identity and pin must equal the independently supplied context."""
    if receipt["host_id"] != host_id:
        raise ReceiptRejected("foreign-host")
    if receipt["host_epoch"] != host_epoch:
        raise ReceiptRejected("stale-host-epoch" if receipt["host_epoch"] < host_epoch
                              else "unknown-host-epoch")
    if (receipt["operation_id"] != approval["operation_id"]
            or receipt["sequence"] != approval["sequence"]
            or receipt["type"] != approval["type"]):
        raise ReceiptRejected("approval-mismatch")
    if receipt["host_id"] != approval["host_id"]:
        raise ReceiptRejected("approval-mismatch")
    if approval["host_epoch"] != host_epoch:
        raise ReceiptRejected("stale-host-epoch"
                              if approval["host_epoch"] < host_epoch
                              else "approval-mismatch")
    if receipt["host_epoch"] != approval["host_epoch"]:
        raise ReceiptRejected("approval-mismatch")
    if receipt["approval_version_id"] != approval_version:
        raise ReceiptRejected("approval-version-mismatch")
    if receipt["approval_sha256"] != approval_sha:
        raise ReceiptRejected("approval-digest-mismatch")
    if receipt["state"] != "succeeded":
        # No observation exists for a blocked/failed run: nothing to bind to
        # the plan pins, and no control receipt can be projected.
        return None, None
    observation = receipt["observation"]
    if observation["correlation_id"] != plan["correlation_id"]:
        raise ReceiptRejected("correlation-mismatch")
    if observation["sha"] != plan["sha"]:
        raise ReceiptRejected("candidate-sha-mismatch")
    if receipt["type"] == RELEASE_INSTALL:
        # The installation accreditation describes the consumed release, not
        # the prepared artifact: it has no BPR/composite/migration/executor
        # pins to map. Identity is bound by sha/correlation above, the closed
        # schema and the receipt's own release name/digest; the v2 host-pull
        # projection is staging-shaped and is never fabricated for install.
        return observation, None
    pins = host_pins(observation)
    codes = {"ci_run": "ci-pin-mismatch", "ci_attempt": "ci-pin-mismatch",
             "publisher_run": "bpr-pin-mismatch",
             "publisher_attempt": "bpr-pin-mismatch",
             "artifact_id": "artifact-pin-mismatch",
             "github_digest": "artifact-digest-mismatch"}
    for name in PLAN_PINS:
        if pins[name] != plan[name]:
            raise ReceiptRejected(codes[name])
    return observation, pins


# -- binding to the delivery Control wrote -----------------------------------

def _delivery(client, *, host_id, receipt):
    """Prove the receipt repeats the operation Control actually projected.

    The slot is read at the exact version the receipt pins (never the mutable
    latest pointer) and its raw digest must equal the receipt's slot pin. The
    operation identity -- operation id, nonce, host identity/epoch/sequence,
    slot version/digest and approval pin -- is then crossed field by field
    with the receipt. A receipt for another delivery is never admitted, even
    with a valid plan and approval.
    """
    try:
        row = transport.read_host_object(
            client, transport.host_slot_key(host_id),
            receipt["slot_version_id"])
    except ValueError:
        raise ReceiptUnavailable("delivery-slot-unavailable") from None
    if row is None:
        raise ReceiptUnavailable("delivery-slot-absent")
    if row["sha256"] != receipt["slot_sha256"]:
        raise ReceiptRejected("delivery-slot-mismatch")
    try:
        operation = host_pull.validate_operation(_json(row["raw"]))
    except (UnicodeError, ValueError, RecursionError):
        raise ReceiptRejected("invalid-delivery-operation") from None
    if _canonical(operation) != row["raw"]:
        raise ReceiptRejected("invalid-delivery-operation")
    if operation.get("nonce") != receipt["nonce"]:
        raise ReceiptRejected("delivery-nonce-mismatch")
    claim = {"state": "ready", "row": operation, "etag": row.get("etag"),
             "version_id": row["version_id"], "sha256": row["sha256"]}
    try:
        matched = host_pull.matches_host_receipt(
            host_pull.delivery_binding(claim), receipt)
    except ValueError:
        raise ReceiptRejected("invalid-delivery-operation") from None
    if not matched:
        raise ReceiptRejected("delivery-mismatch")
    return operation


def _install_pins(document):
    """Signed install pins; the owner act is the only source Control trusts."""
    if type(document) is not dict or document.get("schema") != SIGNED_APPROVAL_SCHEMA:
        raise ReceiptRejected("signed-approval-required")
    act = document.get("owner_act")
    payload = act.get("payload") if type(act) is dict else None
    pins = payload.get("install") if type(payload) is dict else None
    try:
        return host_pull.install_approval_pins(pins)
    except ValueError:
        raise ReceiptRejected("invalid-install-approval-pins") from None


def control_receipt(receipt, plan, pins, approval, approval_version,
                    approval_sha, host_id, host_epoch, now):
    """Canonical v2 host-pull projection; always ``verifying``, never success.

    SSM identity is deliberately absent: the v2 schema has no command_id,
    managed_node or document field, and none is defaulted here.
    """
    control = receipt_contract.host_pull(
        sha=plan["sha"], correlation_id=plan["correlation_id"],
        ci_run=pins["ci_run"], ci_attempt=pins["ci_attempt"],
        publisher_run=pins["publisher_run"],
        publisher_attempt=pins["publisher_attempt"],
        artifact_id=pins["artifact_id"], github_digest=pins["github_digest"],
        host_id=host_id, host_epoch=host_epoch, sequence=receipt["sequence"],
        approval_version_id=approval_version, approval_sha256=approval_sha,
        operation_id=receipt["operation_id"],
        runtime_digest=pins["runtime_digest"],
        slot_version_id=receipt["slot_version_id"],
        slot_sha256=receipt["slot_sha256"],
        claim_version_id=receipt["claim_version_id"],
        claim_sha256=receipt["claim_sha256"],
        composite_digest=receipt["observation"]["composite"]["digest"],
        composite_version=receipt["observation"]["composite"]["version_id"],
        composite_bytes=receipt["observation"]["composite"]["bytes"],
        migration_policy_digest=receipt["observation"]["migration_policy"]["sha256"],
        executor_package_digest=receipt["observation"]["executor_package_sha256"],
        observed_at=receipt["completed_at"])
    expected = {name: plan[name] for name in PLAN_PINS}
    expected.update({
        "sha": plan["sha"], "correlation_id": plan["correlation_id"],
        "target": "production", "host_id": host_id, "host_epoch": host_epoch,
        "sequence": approval["sequence"],
        "approval_version_id": approval_version,
        "approval_sha256": approval_sha})
    try:
        return ledger.match_host_pull_receipt(
            control, expected, started_at=plan["created"],
            now=now.isoformat() if isinstance(now, dt.datetime) else now)
    except ValueError:
        raise ReceiptRejected("host-pull-projection-mismatch") from None


# -- independent evidence -----------------------------------------------------

def validate_evidence(value, *, plan, receipt, now):
    """Closed independent evidence, never derived from the receipt.

    Runtime expected/observed must agree, all required production checks must
    pass, backup and restore receipts must be real (non-zero) digests, and the
    observation must fall inside the request lifetime and strictly after the
    install completed. Provenance (who observed) is the caller's
    responsibility: this validator only proves binding, shape and order; the
    pull closeout authenticates the observer separately.
    """
    if (type(value) is not dict or set(value) != EVIDENCE_FIELDS
            or value.get("schema") != EVIDENCE_SCHEMA):
        raise ReceiptRejected("invalid-evidence")
    if (value.get("sha") != plan["sha"]
            or value.get("correlation_id") != plan["correlation_id"]
            or value.get("release_digest") != receipt["release_digest"]):
        raise ReceiptRejected("evidence-binding-mismatch")
    for key in ("runtime_expected_sha256", "runtime_observed_sha256",
                "backup_receipt_sha256", "restore_receipt_sha256"):
        if not _hex(value.get(key)):
            raise ReceiptRejected("invalid-evidence")
    if value["runtime_observed_sha256"] != value["runtime_expected_sha256"]:
        raise ReceiptRejected("evidence-runtime-mismatch")
    checks = value.get("checks")
    if (type(checks) is not dict or set(checks) != ledger.PROD_CHECKS
            or any(result != "pass" for result in checks.values())):
        raise ReceiptRejected("evidence-checks-incomplete")
    observed = _canonical_time(value.get("observed_at"), "evidence-time")
    created = _canonical_time(plan["created"], "plan-created")
    if not created <= observed <= now:
        raise ReceiptRejected("evidence-time-outside-request")
    # An observation older than (or simultaneous with) the end of the install
    # describes the previous release, not the deployed one.
    completed = _canonical_time(receipt.get("completed_at"), "completed-at")
    if observed <= completed:
        raise ReceiptRejected("evidence-before-install")
    return value


# -- append-only history ------------------------------------------------------

def _validate_record(row):
    if type(row) is not dict or set(row) != RECORD_FIELDS \
            or row.get("schema") != RECORD_SCHEMA:
        raise ReceiptRejected("invalid-history")
    if (not _matches(row.get("correlation_id"), HEX64)
            or not _matches(row.get("sha"), SHA)
            or not _matches(row.get("operation_id"), HEX64)
            or not _matches(row.get("host_id"), HOST_ID)
            or type(row.get("host_epoch")) is not int or row["host_epoch"] <= 0
            or type(row.get("sequence")) is not int or row["sequence"] <= 0
            or not _matches(row.get("receipt_sha256"), HEX64)
            or not _matches(row.get("plan_sha256"), HEX64)
            or row.get("receipt_state") not in RECEIPT_STATES
            or row.get("state") not in center.STATES
            or type(row.get("verified")) is not bool):
        raise ReceiptRejected("invalid-history")
    try:
        _version(row.get("receipt_version_id"))
    except ReceiptRejected:
        raise ReceiptRejected("invalid-history") from None
    if row["receipt_state"] == "succeeded":
        if (not isinstance(row.get("release_name"), str)
                or not RELEASE_NAME.fullmatch(row["release_name"])
                or not _hex(row.get("release_digest"))
                or row["state"] not in ("verifying", "succeeded")
                or row["verified"] != (row["state"] == "succeeded")):
            raise ReceiptRejected("invalid-history")
        if row["verified"] and row.get("evidence_sha256") is None:
            raise ReceiptRejected("invalid-history")
    else:
        if (row.get("release_name") is not None
                or row.get("release_digest") is not None
                or row["state"] != ("blocked" if row["receipt_state"] == "blocked"
                                    else "failed")
                or row["verified"] is not False):
            raise ReceiptRejected("invalid-history")
    if row.get("evidence_sha256") is not None \
            and not _matches(row["evidence_sha256"], HEX64):
        raise ReceiptRejected("invalid-history")
    if row.get("reason") is not None and not _matches(row["reason"], REASON):
        raise ReceiptRejected("invalid-history")
    _canonical_time(row.get("admitted_at"), "admitted-at")
    return row


def _history(value):
    if value is None:
        return []
    if isinstance(value, str):
        rows = []
        for line in value.splitlines():
            if not line.strip():
                continue
            if len(line) > MAX_BYTES:
                raise ReceiptRejected("invalid-history")
            try:
                rows.append(json.loads(line))
            except ValueError:
                raise ReceiptRejected("invalid-history") from None
        value = rows
    if type(value) not in (list, tuple):
        raise ReceiptRejected("invalid-history")
    return [_validate_record(row) for row in value]


def history_text(records):
    """Canonical append-only history text (the portal never writes it)."""
    rows = [_validate_record(row) for row in records]
    return "".join(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n"
                   for row in rows)


def _history_guard(records, *, receipt, digest, plan, state):
    same = [row for row in records if row["receipt_sha256"] == digest]
    if any(row["operation_id"] == receipt["operation_id"]
           for row in records if row["receipt_sha256"] != digest):
        raise ReceiptRejected("duplicate-receipt")
    upgrade = (bool(same) and same[-1]["state"] == "verifying"
               and state == "succeeded"
               and same[-1]["correlation_id"] == plan["correlation_id"]
               and same[-1]["sha"] == plan["sha"])
    if same and not upgrade:
        raise ReceiptRejected("replayed-receipt")
    succeeded = [row for row in records
                 if row["correlation_id"] == plan["correlation_id"]
                 and row["state"] == "succeeded"]
    if succeeded:
        if state != "succeeded":
            raise ReceiptRejected("downgrade-rejected")
        if any(row["release_digest"] != receipt["release_digest"]
               or row["receipt_sha256"] != digest for row in succeeded):
            raise ReceiptRejected("downgrade-rejected")
    position = (receipt["host_epoch"], receipt["sequence"])
    high = None
    for row in records:
        if row["host_id"] == receipt["host_id"]:
            current = (row["host_epoch"], row["sequence"])
            high = current if high is None or current > high else high
    if high is not None and position <= high and not upgrade:
        if position[0] < high[0]:
            raise ReceiptRejected("stale-host-epoch")
        raise ReceiptRejected("replayed-receipt")


# -- projection --------------------------------------------------------------

def _reference_view(*, operation_id, host_id, version, digest, receipt=None,
                    evidence=None, matched=None):
    checks = evidence["checks"] if evidence is not None else None
    return {
        "transport": ledger.HOST_TRANSPORT,
        "operation_id": operation_id,
        "host_id": host_id,
        "host_epoch": receipt["host_epoch"] if receipt is not None else None,
        "sequence": receipt["sequence"] if receipt is not None else None,
        "sha": (receipt["observation"]["sha"]
                if receipt is not None and receipt["state"] == "succeeded" else None),
        "state": receipt["state"] if receipt is not None else None,
        # The v2 Control receipt never leaves verifying: a Host receipt alone
        # (or a pin coincidence) can never project succeeded.
        "control_receipt_state": matched["state"] if matched is not None else None,
        "deployment_verified": (matched["deployment_verified"]
                                if matched is not None else False),
        # SSM identity is not in the Host receipt and is never invented.
        "ssm_identity": None,
        "observed_at": receipt["completed_at"] if receipt is not None else None,
        "version_suffix": version[-8:],
        "receipt_sha256": digest,
        "checks_passed": (sum(result == "pass" for result in checks.values())
                          if checks is not None else None),
        "checks_total": len(checks) if checks is not None else None,
    }


def _projection(*, state, result, error, reference, verified=False, record=None,
                matched=None):
    if state not in center.STATES or result not in RESULTS:
        raise ReceiptRejected("invalid-projection")
    return {"schema": PROJECTION_SCHEMA, "transport": ledger.HOST_TRANSPORT,
            "state": state, "result": result, "error": error,
            "verified": verified, "receipt": reference,
            "control_receipt": ({"schema": ledger.PROD_RECEIPT_SCHEMA_V2,
                                 "state": matched["state"],
                                 "deployment_verified":
                                     matched["deployment_verified"],
                                 "receipt_sha256": matched["receipt_sha256"]}
                                if matched is not None else None),
            "ssm_identity": None,
            "ssm_identity_source": SSM_IDENTITY_SOURCE,
            "record": record}


def _pending(error, *, operation_id, host_id, version, digest,
             result="pending"):
    return _projection(
        state="verifying", result=result, error=error,
        reference=_reference_view(operation_id=operation_id, host_id=host_id,
                                  version=version, digest=digest))


def _release_state(receipt, promoted):
    if receipt["state"] == "succeeded":
        return "succeeded" if promoted else "verifying"
    return "blocked" if receipt["state"] == "blocked" else "failed"


def _record(*, plan, receipt, version, digest, evidence, state, stamp):
    return {
        "schema": RECORD_SCHEMA,
        "correlation_id": plan["correlation_id"],
        "sha": plan["sha"],
        "operation_id": receipt["operation_id"],
        "host_id": receipt["host_id"],
        "host_epoch": receipt["host_epoch"],
        "sequence": receipt["sequence"],
        "receipt_version_id": version,
        "receipt_sha256": digest,
        "receipt_state": receipt["state"],
        "release_name": receipt["release_name"],
        "release_digest": receipt["release_digest"],
        "plan_sha256": _digest(_canonical(plan)),
        "evidence_sha256": (_digest(_canonical(evidence))
                            if evidence is not None else None),
        "state": state,
        "verified": state == "succeeded",
        "reason": receipt["reason"],
        "admitted_at": stamp.astimezone(dt.timezone.utc).isoformat(),
    }


def admit(client, *, plan, approval, host, reference, evidence=None,
          history=(), now=None):
    """Admit one pinned Host Agent receipt and project it for the portal.

    ``client`` is an injected S3-like reader (offline fake in tests). ``plan``
    is the immutable ``release_center.plan`` request, ``approval`` the pinned
    owner approval object, ``host`` the provisioned identity/epoch,
    ``reference`` the independently trusted receipt VersionId/SHA-256 and
    ``history`` the append-only admission records already stored.

    Returns a projection with ``state`` (release_center vocabulary),
    ``result``, ``error``, ``receipt`` reference and the new ``record`` (or
    None). Raises ReceiptRejected for definitive violations and
    ReceiptUnavailable when object state cannot be proven. Never writes.
    """
    stamp = _clock(now)
    plan = validate_plan(plan)
    approval_row, approval_version, approval_sha = validate_approval(approval)
    host_id, host_epoch = _host(host)
    version, digest = _reference(reference)
    records = _history(history)
    operation_id = approval_row["operation_id"]
    outcome = transport.read_host_receipt(
        client, host_id=host_id, operation_id=operation_id,
        version_id=version, receipt_sha256=digest)
    if outcome["state"] == "absent":
        return _pending("receipt-absent", operation_id=operation_id,
                        host_id=host_id, version=version, digest=digest)
    if outcome["state"] == "unavailable":
        raise ReceiptUnavailable("receipt-read-unavailable")
    if outcome["state"] != "verified":
        raise ReceiptRejected(outcome.get("reason") or "invalid-receipt-object")
    raw = outcome["raw"]
    try:
        row = _json(raw.decode("utf-8"))
    except (UnicodeError, ValueError, RecursionError):
        raise ReceiptRejected("invalid-receipt-object") from None
    receipt = validate_receipt(row)
    if _canonical(receipt) != raw:
        raise ReceiptRejected("invalid-receipt-object")
    _, pins = _bind(receipt, plan, approval_row, approval_version, approval_sha,
                    host_id, host_epoch)
    operation = _delivery(client, host_id=host_id, receipt=receipt)
    install = (_install_pins(approval["row"])
               if receipt["type"] == RELEASE_INSTALL else None)
    if receipt["state"] == "succeeded":
        if receipt["release_digest"] != operation["parameters"].get(
                "manifest_digest"):
            raise ReceiptRejected("release-digest-mismatch")
        if install is not None and install["latch_generation"] != \
                receipt["observation"]["latch"]["generation"]:
            raise ReceiptRejected("latch-generation-mismatch")
    created = _canonical_time(plan["created"], "plan-created")
    started = _canonical_time(receipt["started_at"], "started-at")
    completed = _canonical_time(receipt["completed_at"], "completed-at")
    if started < created or completed > stamp:
        raise ReceiptRejected("receipt-time-outside-request")
    # The v2 host-pull projection is staging-shaped. An install accreditation
    # has no BPR/composite pins, so no control receipt is built for it (never a
    # fabricated one) and its admission never promotes through that missing
    # match: it stays ``verifying`` with ``deployment_verified`` false.
    matched = (control_receipt(receipt, plan, pins, approval_row,
                               approval_version, approval_sha, host_id,
                               host_epoch, stamp)
               if receipt["state"] == "succeeded" and pins is not None
               else None)
    if evidence is not None:
        if receipt["state"] != "succeeded":
            raise ReceiptRejected("unexpected-evidence")
        evidence = validate_evidence(evidence, plan=plan, receipt=receipt,
                                     now=stamp)
    state = _release_state(receipt, evidence is not None and matched is not None)
    _history_guard(records, receipt=receipt, digest=digest, plan=plan,
                   state=state)
    record = _record(plan=plan, receipt=receipt, version=version,
                     digest=digest, evidence=evidence, state=state,
                     stamp=stamp)
    result = ("promoted" if state == "succeeded"
              else "receipt-blocked" if receipt["state"] == "blocked"
              else "receipt-failed" if receipt["state"] == "failed"
              else "admitted")
    return _projection(
        state=state, result=result,
        error=None if receipt["state"] == "succeeded" else receipt["reason"],
        reference=_reference_view(
            operation_id=operation_id, host_id=host_id, version=version,
            digest=digest, receipt=receipt, evidence=evidence, matched=matched),
        verified=record["verified"], record=record, matched=matched)


def reconcile(client, *, plan, approval, host, reference, history=(),
              now=None):
    """Fail-closed resolution of an ambiguous receipt publication.

    Same validation as admit, but the object is reconciled through the scoped
    version listing: two versions (overwrite or retried conditional write), a
    deleted pin, a truncated listing or any transport error can never become
    success. Even a fully verified object stays ``verifying`` here: an
    uncertain write ACK is not proof of ownership, so promotion requires a
    later confirmed admission. Never writes.
    """
    _clock(now)
    validate_plan(plan)
    approval_row, _, _ = validate_approval(approval)
    host_id, _ = _host(host)
    version, digest = _reference(reference)
    _history(history)
    operation_id = approval_row["operation_id"]
    outcome = transport.reconcile_host_receipt(
        client, host_id=host_id, operation_id=operation_id,
        version_id=version, receipt_sha256=digest)
    if outcome["state"] == "absent":
        return _pending("receipt-absent", operation_id=operation_id,
                        host_id=host_id, version=version, digest=digest)
    if outcome["state"] != "verified":
        return _pending(outcome.get("reason") or "receipt-reconciliation-required",
                        operation_id=operation_id, host_id=host_id,
                        version=version, digest=digest,
                        result="reconciliation-required")
    return _pending("receipt-ack-unconfirmed", operation_id=operation_id,
                    host_id=host_id, version=version, digest=digest,
                    result="reconciliation-required")
