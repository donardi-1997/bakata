"""Control-side host-pull projection for the production dispatcher (offline).

The pull protocol replaces only the transport that carries an approved
release to the host: the host agent reads the slot, claims, executes and
seals a receipt. This module is the Control-side *writer* contract for that
transport:

- :class:`SlotProjection` projects one dispatcher decision into the fixed
  host-agent slot key with an exact S3 conditional write (``If-Match`` on the
  last verified ETag, or ``If-None-Match: *`` for first creation). It writes
  the ``ready`` operation or the ``idle``/``suspended`` slot state and always
  requires a strictly newer ``(host_epoch, sequence)`` than the document it
  replaces. There is no unconditional write path.
- :class:`OwnerApprovalPublisher` publishes the authenticated owner's
  approval as a create-only object from a dedicated worker identity. It never
  overwrites. The read-only portal does not import this module and does not
  hold that identity: approval publication belongs to a separate worker.
- :func:`dispatch_host_pull` is the workflow adapter. It is doubly opt-in
  (the ``dispatch`` input is exactly ``True`` *and* the
  ``BCO_DISPATCH_ENABLED`` repository variable is exactly ``"true"``),
  serializes per target and has no SSM client, no ``send_command`` and no
  command id: an SSM sender passed to it is rejected.

No AWS SDK, credentials or network access live here. Clients are injected by
the workflow adapter and tests use in-memory fakes. Nothing here activates
the production adapter or authorizes a deployment.

The Host Agent wire schemas are mirrored locally on purpose: Control must not
import the host runtime. ``scripts/test_bakata_ops_host_pull.py`` pins every
mirrored constant against ``infra/host-agent`` so a drift fails a test.
"""
import datetime as dt
import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass

import release_center as center
import release_dispatch_latch as dispatch_latch
import release_recovery_coordinator as recovery_coordinator
import release_request_api as requests


# --- target selection (closed mirror of infra/host-agent/host_agent_target) --
#
# Control must not import the host runtime, so this is a closed local mirror of
# ``host_agent_target``: same environment variable, same JSON schema, same
# validation and the same production defaults. ``scripts/test_bakata_ops_host_pull.py``
# imports the real host module and pins every shared value against it, so a
# drift fails a test. The only extension is the pair of Control writer role
# names: the host selection file does not need them, and a sandbox without them
# fails closed instead of borrowing a production identity.

TARGET_ENV = "BAKATA_HOST_AGENT_SANDBOX_TARGET"
TARGET_SCHEMA = "bakata-host-agent-sandbox-target-v1"
TARGET_REQUIRED_FIELDS = frozenset(
    ("schema", "account", "bucket", "host_id", "role_suffix"))
TARGET_HOST_OPTIONAL_FIELDS = frozenset(
    ("broker_role_name", "broker_cn", "broker_profile", "poller_role_name",
     "executor_role_name", "closeout_role_name"))
TARGET_CONTROL_OPTIONAL_FIELDS = frozenset(
    ("slot_writer_role_name", "approval_publisher_role_name"))
TARGET_FIELDS = (TARGET_REQUIRED_FIELDS | TARGET_HOST_OPTIONAL_FIELDS
                 | TARGET_CONTROL_OPTIONAL_FIELDS)
TARGET_MAX_BYTES = 4096
TARGET_NAME = re.compile(r"bakata-sbx-[a-z0-9][a-z0-9-]{1,48}[a-z0-9]")
TARGET_ACCOUNT = re.compile(r"[0-9]{12}")
TARGET_SUFFIX = re.compile(r"Sbx[A-Za-z0-9]{1,24}")

PROD_ACCOUNT = "765761474007"
PROD_REGION = "us-east-1"
PROD_BUCKET = "bakata-control-storage-packagebucket-e2v3ayi3y7c3"
PROD_HOST_ID = "bakata-prod-4gb"
PROD_SLOT_WRITER_ROLE_NAME = "BakataControlProductionDispatcher"
PROD_APPROVAL_PUBLISHER_ROLE_NAME = "BakataControlHostPullApproval"


class TargetError(ValueError):
    """The sandbox selection is malformed or unsafe; never fall back to PROD."""


@dataclass(frozen=True)
class Target:
    mode: str
    account: str
    region: str
    bucket: str
    host_id: str
    role_suffix: str = ""
    slot_writer_role_name: str = PROD_SLOT_WRITER_ROLE_NAME
    approval_publisher_role_name: str = PROD_APPROVAL_PUBLISHER_ROLE_NAME

    @property
    def sandbox(self):
        return self.mode == "sandbox"

    def role_arn(self, name):
        return "arn:aws:iam::" + self.account + ":role/" + name


PROD_TARGET = Target("prod", PROD_ACCOUNT, PROD_REGION, PROD_BUCKET, PROD_HOST_ID,
                     "", PROD_SLOT_WRITER_ROLE_NAME,
                     PROD_APPROVAL_PUBLISHER_ROLE_NAME)


def _target_pairs(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise TargetError("duplicate-key")
        row[key] = value
    return row


def _target_file(path):
    if not isinstance(path, str) or not os.path.isabs(path):
        raise TargetError("path-not-absolute")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(
        os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        raise TargetError("file-unavailable") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > TARGET_MAX_BYTES:
            raise TargetError("file-invalid")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            raw = handle.read(TARGET_MAX_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > TARGET_MAX_BYTES:
        raise TargetError("file-invalid")
    return raw


def parse_sandbox_target(raw):
    """Validate one selection document and return the sandbox ``Target``."""
    try:
        row = json.loads(raw.decode("utf-8"), object_pairs_hook=_target_pairs)
    except (UnicodeDecodeError, ValueError):
        raise TargetError("json-invalid") from None
    if (type(row) is not dict or not TARGET_REQUIRED_FIELDS <= set(row) <= TARGET_FIELDS
            or row["schema"] != TARGET_SCHEMA):
        raise TargetError("schema-invalid")
    for name in set(row):
        if type(row[name]) is not str:
            raise TargetError("field-invalid")
    for name in (TARGET_HOST_OPTIONAL_FIELDS | TARGET_CONTROL_OPTIONAL_FIELDS) & set(row):
        if TARGET_NAME.fullmatch(row[name]) is None:
            raise TargetError("field-invalid")
    if (TARGET_ACCOUNT.fullmatch(row["account"]) is None
            or TARGET_NAME.fullmatch(row["bucket"]) is None
            or TARGET_NAME.fullmatch(row["host_id"]) is None
            or TARGET_SUFFIX.fullmatch(row["role_suffix"]) is None):
        raise TargetError("field-invalid")
    if row["bucket"] == PROD_BUCKET or row["host_id"] == PROD_HOST_ID:
        raise TargetError("collides-with-prod")
    slot = row.get("slot_writer_role_name")
    approval = row.get("approval_publisher_role_name")
    # No IAM is created here: without both declared writer identities the
    # sandbox cannot write the slot and must fail closed.
    if slot is None or approval is None:
        raise TargetError("control-role-required")
    if slot == approval:
        raise TargetError("control-role-conflict")
    return Target("sandbox", row["account"], PROD_REGION, row["bucket"],
                  row["host_id"], row["role_suffix"], slot, approval)


def resolve_target(environ=None):
    """The production target unless the sandbox variable is explicitly set."""
    env = os.environ if environ is None else environ
    selected = env.get(TARGET_ENV)
    if selected is None:
        return PROD_TARGET
    if selected == "":
        raise TargetError("selection-empty")
    return parse_sandbox_target(_target_file(selected))


TARGET = resolve_target()
ACCOUNT = TARGET.account
REGION = TARGET.region
BUCKET = TARGET.bucket
HOST_ID = TARGET.host_id
PREFIX = "observability/host-agent/" + HOST_ID + "/"
SLOT_KEY = PREFIX + "slot.json"

PLAN_SCHEMA = "bakata-control-release-plan-v1"
BINDING_SCHEMA = "bakata-bco-preparation-binding-v1"

# Host Agent wire contracts (mirrored; pinned by tests).
OPERATION_SCHEMA = "bakata-host-agent-operation-v1"
SLOT_SCHEMA = "bakata-host-agent-slot-v1"
APPROVAL_SCHEMA = "bakata-host-agent-approval-v1"
SIGNED_APPROVAL_SCHEMA = "bakata-host-agent-signed-approval-v1"
SIGNED_APPROVAL_FIELDS = frozenset(("schema", "approval", "owner_act"))
SIGNATURE_FIELDS = frozenset(("schema", "purpose", "key_id", "alg",
                              "signed_at", "sequence", "payload",
                              "signature_ed25519"))
INSTALL_APPROVAL_FIELDS = frozenset(("latch_generation", "latch_nonce",
                                     "reserve_pins"))
OWNER_KEY_ID = re.compile(r"owner-authorization-[0-9]{1,6}-[a-f0-9]{12}")
ED25519_SIGNATURE = re.compile(r"[A-Za-z0-9_-]{86}")
MAX_BYTES = 8192
MAX_WINDOW = dt.timedelta(minutes=15)
ETAG = re.compile(r'"[0-9a-f]{32}"')

SLOT_STATES = ("ready", "idle", "suspended")
# ``ready`` is an operation envelope; these two are the slot-state document.
HOST_STATES = ("idle", "suspended")

OBSERVE = "observe"
RELEASE_STAGE = "release.stage"
RELEASE_INSTALL = "release.install"
IMPLEMENTED_OPERATIONS = (RELEASE_STAGE, RELEASE_INSTALL)
DECLARED_OPERATIONS = ("backup.capture", "backup.publish")
OBSERVE_PROFILES = ("backup-status", "host-health", "release-state",
                    "bcs", "scheduler-counts")
RELEASE_STAGE_PARAMETERS = frozenset((
    "sha",
    "ci_run_id", "ci_run_attempt",
    "bpr_run_id", "bpr_run_attempt", "bpr_artifact_id", "bpr_artifact_digest",
    "composite_digest", "composite_version", "composite_bytes",
    "manifest_digest", "migration_policy_digest", "executor_package_digest",
    "correlation_id", "operation_id"))
CANDIDATE_PARAMETERS = RELEASE_STAGE_PARAMETERS - {"operation_id"}

OPERATION_FIELDS = frozenset((
    "schema", "operation_id", "nonce", "host_id", "host_epoch", "sequence",
    "type", "parameters", "parameters_sha256", "not_before", "claim_before",
    "approval"))
APPROVAL_REF_FIELDS = frozenset(("version_id", "sha256"))
APPROVAL_FIELDS = frozenset((
    "schema", "operation_id", "type", "parameters_sha256", "host_id",
    "host_epoch", "sequence", "owner_sub", "not_before", "claim_before",
    "approved_at"))
SLOT_FIELDS = frozenset((
    "schema", "state", "host_id", "host_epoch", "sequence", "updated_at"))

# Control-side owner act: the exact approval record the authenticated owner
# surface produces before the worker turns it into the host approval object.
OWNER_ACT_SCHEMA = "bakata-control-host-pull-owner-approval-v1"
OWNER_ACT_FIELDS = frozenset((
    "schema", "owner_sub", "plan_sha256", "sha", "artifact_id",
    "artifact_sha256", "host_id", "host_epoch", "sequence", "operation_id",
    "not_before", "claim_before", "approved_at", "authorization"))

RECEIPT_SCHEMA = "bakata-control-host-pull-dispatch-receipt-v1"
HOST_RECEIPT_SCHEMA = "bakata-host-agent-receipt-v1"
STAGING_FIELDS = frozenset((
    "composite_digest", "composite_version", "composite_bytes",
    "manifest_digest", "migration_policy_digest", "executor_package_digest"))
CLAIM_FIELDS = frozenset(("state", "row", "etag", "version_id", "sha256"))
PIN_FIELDS = frozenset(("version_id", "sha256"))
# Identity a Host receipt repeats for one projected delivery. It is read from
# the host receipt, never fabricated into it.
DELIVERY_FIELDS = (
    "operation_id", "nonce", "host_id", "host_epoch", "sequence",
    "slot_version_id", "slot_sha256", "approval_version_id",
    "approval_sha256")

# Control pin name -> Host release.stage parameter name. This is the single
# explicit adapter for the divergences in
# docs/host-pull-e2e-contract-matrix.md: no silent rename anywhere else.
CONTROL_TO_HOST = {
    "ci_run": "ci_run_id",
    "ci_attempt": "ci_run_attempt",
    "publisher_run": "bpr_run_id",
    "publisher_attempt": "bpr_run_attempt",
    "artifact_id": "bpr_artifact_id",
    "github_digest": "bpr_artifact_digest",
    "runtime_digest": "manifest_digest",
}
HOST_TO_CONTROL = {value: key for key, value in CONTROL_TO_HOST.items()}

DISPATCH_TRANSPORT = "host-pull"
DISPATCH_VARIABLE = "BCO_DISPATCH_ENABLED"
CONCURRENCY_PREFIX = "host-pull-"
# IAM admits only the purpose-tagged dispatcher session to write the slot.
# Approvals are published by a separate role. Both names come from the target:
# production keeps its exact ARNs, and a sandbox declares its own
# ``bakata-sbx-*`` roles in the selection file (no IAM is created here).
SLOT_WRITER_ROLE = TARGET.role_arn(TARGET.slot_writer_role_name)
APPROVAL_WRITER_ROLE = TARGET.role_arn(TARGET.approval_publisher_role_name)


class Blocked(RuntimeError):
    """Uncertain write/read: never retry automatically, never claim ownership."""


class Rejected(ValueError):
    """Contract violation; fail closed before any write."""


# --- shared primitives -----------------------------------------------------

def _matches(value, regex):
    return requests._matches(value, regex)


def _positive(value):
    return requests._positive(value)


def _digest(value):
    raw = value if type(value) is bytes else requests._canonical(value)
    return hashlib.sha256(raw).hexdigest()


def _opaque(value):
    """S3 VersionId: opaque, 1-1024 printable ASCII, never ``null``."""
    if (not isinstance(value, str) or not 0 < len(value) <= 1024
            or value == "null"
            or any(not 33 <= ord(c) <= 126 for c in value)):
        raise Rejected("invalid-version-id")
    return value


def _stored_version(value):
    try:
        return _opaque(value)
    except Rejected:
        raise Blocked("version-unverified") from None


def _time(value):
    """Canonical UTC ISO text from a datetime or an ISO-8601 string."""
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            raise Rejected("invalid-time")
        return value.astimezone(dt.timezone.utc).isoformat()
    if not isinstance(value, str):
        raise Rejected("invalid-time")
    try:
        stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        raise Rejected("invalid-time") from None
    if stamp.tzinfo is None:
        raise Rejected("invalid-time")
    try:
        return stamp.astimezone(dt.timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError):
        raise Rejected("invalid-time") from None


def _stored_time(value):
    """Stored rows must already be canonical, exactly like the host parser."""
    if _time(value) != value:
        raise Rejected("noncanonical-time")
    return value


def _pin(value):
    if type(value) is not dict or set(value) != PIN_FIELDS:
        raise Rejected("invalid-approval-reference")
    _opaque(value.get("version_id"))
    if not _matches(value.get("sha256"), requests.CID):
        raise Rejected("invalid-approval-reference")
    return value


# --- plan binding ----------------------------------------------------------

def plan_pins(plan):
    """Validate the prepared plan and return its exact release pins.

    The plan must still be preparation-only (NO-GO, nothing authorized or
    performed) and every derived pin must agree across plan, binding and
    receipt. No pin is ever substituted from a newer observation.
    """
    if (type(plan) is not dict or plan.get("schema") != PLAN_SCHEMA
            or plan.get("target") != "production"
            or plan.get("component") != "store"
            or plan.get("decision") != "NO-GO"
            or plan.get("deployment_authorized") is not False
            or plan.get("deployment_performed") is not False):
        raise Rejected("invalid-plan")
    sha = plan.get("candidate_sha")
    if not _matches(sha, center.SHA):
        raise Rejected("invalid-plan")
    ci = plan.get("ci")
    if (type(ci) is not dict or ci.get("source_commit") != sha
            or not _positive(ci.get("run_id"))
            or not _positive(ci.get("run_attempt"))):
        raise Rejected("plan-ci-mismatch")
    binding = plan.get("preparation_binding")
    receipt = plan.get("artifact_receipt")
    pin = plan.get("selected_artifact_pin")
    if (type(binding) is not dict or binding.get("schema") != BINDING_SCHEMA
            or binding.get("source_commit") != sha
            or binding.get("target") != "production"
            or binding.get("ci_run_id") != ci["run_id"]
            or binding.get("ci_run_attempt") != ci["run_attempt"]
            or binding.get("deployment_authorized") is not False
            or not all(_positive(binding.get(key)) for key in
                       ("publisher_run_id", "publisher_run_attempt",
                        "github_artifact_id"))
            or not all(_matches(binding.get(key), requests.CID) for key in
                       ("github_artifact_sha256", "receipt_sha256",
                        "binding_sha256"))):
        raise Rejected("plan-binding-mismatch")
    core = {key: value for key, value in binding.items()
            if key != "binding_sha256"}
    if binding["binding_sha256"] != _digest(core):
        raise Rejected("plan-binding-digest-mismatch")
    if (type(pin) is not dict
            or pin.get("github_artifact_id") != binding["github_artifact_id"]
            or pin.get("github_artifact_sha256")
            != "sha256:" + binding["github_artifact_sha256"]):
        raise Rejected("plan-artifact-pin-mismatch")
    if (type(receipt) is not dict
            or receipt.get("deployment_authorized") is not False
            or receipt.get("deployment_performed") is not False
            or receipt.get("source_commit") != sha
            or receipt.get("ci_run_id") != ci["run_id"]
            or receipt.get("ci_run_attempt") != ci["run_attempt"]
            or receipt.get("github_artifact_id")
            != binding["github_artifact_id"]
            or receipt.get("github_artifact_sha256")
            != binding["github_artifact_sha256"]):
        raise Rejected("plan-receipt-mismatch")
    if binding["receipt_sha256"] != _digest(receipt):
        raise Rejected("plan-receipt-mismatch")
    return sha, ci, binding, pin, receipt


def plan_correlation_id(plan):
    """Same correlation contract as the reviewed deploy request."""
    sha, ci, binding, _pin, _receipt = plan_pins(plan)
    return center.correlation_id(sha, "production", ci["run_id"],
                                 ci["run_attempt"], binding["github_artifact_id"])


# --- explicit Control <-> Host pin names -----------------------------------

def control_to_host(pins):
    """Map Control pin names to Host ``release.stage`` parameter names.

    The digest prefix is dropped here and only here:
    ``github_digest`` (``sha256:<64hex>``) -> ``bpr_artifact_digest`` (64 hex).
    Every other pair is a name-only mapping. Nothing is renamed silently.
    """
    if type(pins) is not dict or set(pins) != set(CONTROL_TO_HOST):
        raise Rejected("invalid-control-pins")
    for name in ("ci_run", "ci_attempt", "publisher_run",
                 "publisher_attempt", "artifact_id"):
        if not _positive(pins.get(name)):
            raise Rejected("invalid-control-pins")
    if not _matches(pins.get("github_digest"), center.GITHUB_DIGEST):
        raise Rejected("invalid-github-digest")
    if not _matches(pins.get("runtime_digest"), requests.CID):
        raise Rejected("invalid-runtime-digest")
    host = {CONTROL_TO_HOST[name]: value for name, value in pins.items()}
    host["bpr_artifact_digest"] = pins["github_digest"].split(":", 1)[1]
    _parameter_pins(host)
    return host


def host_to_control(parameters):
    """Inverse of :func:`control_to_host`; one adapter, both directions."""
    if type(parameters) is not dict or set(parameters) != set(HOST_TO_CONTROL):
        raise Rejected("invalid-host-pins")
    _parameter_pins(parameters)
    if not _matches(parameters.get("bpr_artifact_digest"), requests.CID):
        raise Rejected("invalid-bpr-artifact-digest")
    control = {HOST_TO_CONTROL[name]: value
               for name, value in parameters.items()}
    control["github_digest"] = "sha256:" + parameters["bpr_artifact_digest"]
    if not _matches(control.get("runtime_digest"), requests.CID):
        raise Rejected("invalid-runtime-digest")
    return control


def _parameter_pins(row):
    for name in ("ci_run_id", "ci_run_attempt", "bpr_run_id",
                 "bpr_run_attempt", "bpr_artifact_id"):
        if not _positive(row.get(name)):
            raise Rejected("invalid-host-pins")
    if not _matches(row.get("manifest_digest"), requests.CID):
        raise Rejected("invalid-manifest-digest")
    return row


# --- operation envelope ----------------------------------------------------

def _parameters(kind, value):
    """Only the exact parameter bag of the catalog entry is admitted."""
    if type(value) is not dict:
        raise Rejected("invalid-parameters")
    if kind == OBSERVE:
        if (set(value) != {"profile"}
                or value.get("profile") not in OBSERVE_PROFILES):
            raise Rejected("invalid-parameters")
    elif kind in (RELEASE_STAGE, RELEASE_INSTALL):
        if set(value) != RELEASE_STAGE_PARAMETERS:
            raise Rejected("invalid-parameters")
        if not _matches(value.get("sha"), center.SHA):
            raise Rejected("invalid-sha")
        for name in ("ci_run_id", "ci_run_attempt", "bpr_run_id",
                     "bpr_run_attempt", "bpr_artifact_id", "composite_bytes"):
            if not _positive(value.get(name)):
                raise Rejected("invalid-" + name.replace("_", "-"))
        for name in ("bpr_artifact_digest", "composite_digest",
                     "manifest_digest", "migration_policy_digest",
                     "executor_package_digest", "correlation_id",
                     "operation_id"):
            if not _matches(value.get(name), requests.CID):
                raise Rejected("invalid-" + name.replace("_", "-"))
        try:
            _opaque(value.get("composite_version"))
        except Rejected:
            raise Rejected("invalid-composite-version") from None
    elif kind in DECLARED_OPERATIONS:
        if value:
            raise Rejected("invalid-parameters")
    else:
        raise Rejected("unsupported-operation")
    return value


def stage_parameters(plan, *, operation_id, staging, kind=RELEASE_STAGE):
    """Closed ``release.stage``/``release.install`` bag for the exact plan.

    Both host-pull operations share the same closed parameter bag: SHA, CI
    run/attempt, BPR run/attempt, artifact id/digest and correlation id come
    only from the validated plan. The composite/manifest/policy/executor pins
    are supplied by the staging authority and are never invented here.
    """
    sha, ci, binding, _pin, _receipt = plan_pins(plan)
    if not _matches(operation_id, requests.CID):
        raise Rejected("invalid-operation-id")
    if type(staging) is not dict or set(staging) != STAGING_FIELDS:
        raise Rejected("invalid-staging-pins")
    host = control_to_host({
        "ci_run": ci["run_id"], "ci_attempt": ci["run_attempt"],
        "publisher_run": binding["publisher_run_id"],
        "publisher_attempt": binding["publisher_run_attempt"],
        "artifact_id": binding["github_artifact_id"],
        "github_digest": "sha256:" + binding["github_artifact_sha256"],
        "runtime_digest": staging["manifest_digest"]})
    parameters = {
        "sha": sha,
        **host,
        "composite_digest": staging["composite_digest"],
        "composite_version": staging["composite_version"],
        "composite_bytes": staging["composite_bytes"],
        "migration_policy_digest": staging["migration_policy_digest"],
        "executor_package_digest": staging["executor_package_digest"],
        "correlation_id": plan_correlation_id(plan),
        "operation_id": operation_id,
    }
    return _parameters(kind, parameters)


def validate_operation(row):
    """Closed operation envelope, ready or not, exactly as the host parses it."""
    if (type(row) is not dict or set(row) != OPERATION_FIELDS
            or row.get("schema") != OPERATION_SCHEMA):
        raise Rejected("invalid-operation")
    for key in ("operation_id", "nonce"):
        if not _matches(row.get(key), requests.CID):
            raise Rejected("invalid-" + key)
    if row.get("host_id") != HOST_ID:
        raise Rejected("invalid-host-id")
    if not _positive(row.get("host_epoch")) or not _positive(row.get("sequence")):
        raise Rejected("invalid-identity")
    kind = row.get("type")
    if not isinstance(kind, str):
        raise Rejected("unsupported-operation")
    parameters = _parameters(kind, row.get("parameters"))
    if kind in (RELEASE_STAGE, RELEASE_INSTALL) and parameters.get("operation_id") \
            != row["operation_id"]:
        raise Rejected("operation-id-mismatch")
    if row.get("parameters_sha256") != _digest(parameters):
        raise Rejected("parameters-hash-mismatch")
    start = _stored_time(row.get("not_before"))
    end = _stored_time(row.get("claim_before"))
    if (not dt.datetime.fromisoformat(start)
            < dt.datetime.fromisoformat(end)
            or dt.datetime.fromisoformat(end) - dt.datetime.fromisoformat(start)
            > MAX_WINDOW):
        raise Rejected("invalid-operation-window")
    if row.get("approval") is not None:
        _pin(row.get("approval"))
    return row


def build_operation(kind, parameters, *, operation_id, nonce, host_epoch,
                    sequence, not_before, claim_before, approval=None):
    """Canonical operation envelope; approval is pinned only when published."""
    if not _matches(operation_id, requests.CID):
        raise Rejected("invalid-operation-id")
    if not _matches(nonce, requests.CID):
        raise Rejected("invalid-nonce")
    if not _positive(host_epoch) or not _positive(sequence):
        raise Rejected("invalid-identity")
    row = {
        "schema": OPERATION_SCHEMA,
        "operation_id": operation_id,
        "nonce": nonce,
        "host_id": HOST_ID,
        "host_epoch": host_epoch,
        "sequence": sequence,
        "type": kind,
        "parameters": _parameters(kind, parameters),
        "parameters_sha256": _digest(parameters),
        "not_before": _time(not_before),
        "claim_before": _time(claim_before),
        "approval": approval,
    }
    return validate_operation(row)


def observe_parameters(profile):
    """The whole observe bag: one catalog profile and nothing else."""
    return _parameters(OBSERVE, {"profile": profile})


def build_observe_operation(profile, *, operation_id, nonce, host_epoch,
                            sequence, not_before, claim_before, approval=None):
    """Read-only observe envelope; it carries no plan, staging or command."""
    return build_operation(
        OBSERVE, observe_parameters(profile), operation_id=operation_id,
        nonce=nonce, host_epoch=host_epoch, sequence=sequence,
        not_before=not_before, claim_before=claim_before, approval=approval)


# --- idle / suspended slot state ------------------------------------------

def validate_slot_state(row):
    if (type(row) is not dict or set(row) != SLOT_FIELDS
            or row.get("schema") != SLOT_SCHEMA
            or row.get("state") not in HOST_STATES
            or row.get("host_id") != HOST_ID):
        raise Rejected("invalid-slot-state")
    if not _positive(row.get("host_epoch")) or not _positive(row.get("sequence")):
        raise Rejected("invalid-identity")
    _stored_time(row.get("updated_at"))
    return row


def build_slot_state(state, *, host_epoch, sequence, now):
    """``idle``/``suspended`` document; ``ready`` is always an operation."""
    if state not in HOST_STATES:
        raise Rejected("invalid-slot-state")
    if not _positive(host_epoch) or not _positive(sequence):
        raise Rejected("invalid-identity")
    return validate_slot_state({
        "schema": SLOT_SCHEMA, "state": state, "host_id": HOST_ID,
        "host_epoch": host_epoch, "sequence": sequence,
        "updated_at": _time(now)})


def _identity(row):
    if type(row) is not dict:
        raise Rejected("invalid-slot-document")
    return row.get("host_epoch"), row.get("sequence")


def _newer(document, previous):
    """Strict lexicographic order, the host's own high-water rule."""
    new, old = _identity(document), _identity(previous)
    if (not _positive(new[0]) or not _positive(new[1])
            or not _positive(old[0]) or not _positive(old[1])):
        raise Rejected("invalid-identity")
    return new > old


# --- owner approval --------------------------------------------------------

def approval_key(operation_id):
    if not _matches(operation_id, requests.CID):
        raise Rejected("invalid-operation-id")
    return PREFIX + "approvals/" + operation_id + ".json"


def _owner_act_shape(act):
    if (type(act) is not dict or set(act) != OWNER_ACT_FIELDS
            or act.get("schema") != OWNER_ACT_SCHEMA):
        raise Rejected("invalid-owner-act")
    if (not _matches(act.get("owner_sub"), requests.SUB)
            or not _matches(act.get("plan_sha256"), requests.CID)
            or not _matches(act.get("artifact_sha256"), requests.CID)
            or not _matches(act.get("sha"), center.SHA)
            or act.get("host_id") != HOST_ID
            or not _positive(act.get("artifact_id"))
            or not _positive(act.get("host_epoch"))
            or not _positive(act.get("sequence"))
            or not _matches(act.get("operation_id"), requests.CID)):
        raise Rejected("invalid-owner-act")
    if act.get("authorization") != center.PROD_AUTHORIZATION:
        raise Rejected("authorization-required")
    start = _stored_time(act.get("not_before"))
    end = _stored_time(act.get("claim_before"))
    approved = _stored_time(act.get("approved_at"))
    if not (dt.datetime.fromisoformat(start)
            <= dt.datetime.fromisoformat(approved)
            <= dt.datetime.fromisoformat(end)):
        raise Rejected("approval-outside-window")
    return act


def build_owner_act(plan, operation, *, owner_sub, approved_at,
                    authorization):
    """Owner act bound to the exact plan, operation identity and window.

    ``owner_sub`` must come from an authenticated owner surface (Cognito
    access token). This module cannot verify a JWT; it enforces that only the
    configured exact owner is accepted and that the act cannot be replayed
    onto another plan, SHA, artifact, host, epoch or sequence.
    """
    operation = validate_operation(operation)
    if operation.get("approval") is not None:
        raise Rejected("operation-already-approved")
    sha, _ci, binding, _pin, _receipt = plan_pins(plan)
    if not _matches(owner_sub, requests.SUB):
        raise Rejected("invalid-owner")
    act = {
        "schema": OWNER_ACT_SCHEMA,
        "owner_sub": owner_sub,
        "plan_sha256": _digest(plan),
        "sha": sha,
        "artifact_id": binding["github_artifact_id"],
        "artifact_sha256": binding["github_artifact_sha256"],
        "host_id": operation["host_id"],
        "host_epoch": operation["host_epoch"],
        "sequence": operation["sequence"],
        "operation_id": operation["operation_id"],
        "not_before": operation["not_before"],
        "claim_before": operation["claim_before"],
        "approved_at": _time(approved_at),
        "authorization": authorization,
    }
    return _owner_act_shape(act)


def validate_owner_act(act, *, plan, operation, owner_sub):
    """Only the exact configured owner and the exact plan/operation pass."""
    act = _owner_act_shape(act)
    operation = validate_operation(operation)
    sha, _ci, binding, _pin, _receipt = plan_pins(plan)
    if not _matches(owner_sub, requests.SUB) or act["owner_sub"] != owner_sub:
        raise Rejected("owner-mismatch")
    if act["plan_sha256"] != _digest(plan):
        raise Rejected("owner-act-plan-mismatch")
    if act["sha"] != sha:
        raise Rejected("owner-act-sha-mismatch")
    if (act["artifact_id"] != binding["github_artifact_id"]
            or act["artifact_sha256"]
            != binding["github_artifact_sha256"]):
        raise Rejected("owner-act-artifact-mismatch")
    for key in ("host_id", "host_epoch", "sequence", "operation_id",
                "not_before", "claim_before"):
        if act[key] != operation[key]:
            raise Rejected("owner-act-operation-mismatch")
    if operation["type"] in (RELEASE_STAGE, RELEASE_INSTALL):
        parameters = operation["parameters"]
        if (parameters["sha"] != act["sha"]
                or parameters["bpr_artifact_id"] != act["artifact_id"]):
            raise Rejected("owner-act-operation-mismatch")
    return act


def validate_approval(row, operation=None):
    """Closed host approval object; optionally crossed with its operation."""
    if (type(row) is not dict or set(row) != APPROVAL_FIELDS
            or row.get("schema") != APPROVAL_SCHEMA):
        raise Rejected("invalid-approval")
    if not _matches(row.get("owner_sub"), requests.SUB):
        raise Rejected("invalid-approval-owner")
    if (not _matches(row.get("operation_id"), requests.CID)
            or not isinstance(row.get("type"), str)
            or not _matches(row.get("parameters_sha256"), requests.CID)
            or row.get("host_id") != HOST_ID
            or not _positive(row.get("host_epoch"))
            or not _positive(row.get("sequence"))):
        raise Rejected("invalid-approval")
    start = _stored_time(row.get("not_before"))
    end = _stored_time(row.get("claim_before"))
    approved = _stored_time(row.get("approved_at"))
    if not (dt.datetime.fromisoformat(start)
            <= dt.datetime.fromisoformat(approved)
            <= dt.datetime.fromisoformat(end)):
        raise Rejected("approval-outside-window")
    if operation is not None:
        operation = validate_operation(operation)
        for key in ("operation_id", "type", "parameters_sha256", "host_id",
                    "host_epoch", "sequence", "not_before", "claim_before"):
            if row.get(key) != operation.get(key):
                raise Rejected("approval-operation-mismatch")
    return row


def build_approval(operation, act):
    """The host approval object for one exact operation and owner act."""
    operation = validate_operation(operation)
    act = _owner_act_shape(act)
    for key in ("host_id", "host_epoch", "sequence", "operation_id",
                "not_before", "claim_before"):
        if act[key] != operation[key]:
            raise Rejected("owner-act-operation-mismatch")
    if operation["type"] in (RELEASE_STAGE, RELEASE_INSTALL):
        parameters = operation["parameters"]
        if (parameters["sha"] != act["sha"]
                or parameters["bpr_artifact_id"] != act["artifact_id"]):
            raise Rejected("owner-act-operation-mismatch")
    row = {
        "schema": APPROVAL_SCHEMA,
        "operation_id": operation["operation_id"],
        "type": operation["type"],
        "parameters_sha256": operation["parameters_sha256"],
        "host_id": operation["host_id"],
        "host_epoch": operation["host_epoch"],
        "sequence": operation["sequence"],
        "owner_sub": act["owner_sub"],
        "not_before": operation["not_before"],
        "claim_before": operation["claim_before"],
        "approved_at": act["approved_at"],
    }
    return validate_approval(row, operation)


def install_approval_pins(pins):
    if pins is None:
        raise Rejected("install-approval-pins-required")
    if (type(pins) is not dict or set(pins) != INSTALL_APPROVAL_FIELDS
            or not _positive(pins["latch_generation"])
            or not _matches(pins["latch_nonce"], requests.CID)):
        raise Rejected("invalid-install-approval-pins")
    reserve = pins["reserve_pins"]
    if (type(reserve) is not list or len(reserve) != 1
            or not _matches(reserve[0], requests.CID)):
        raise Rejected("invalid-install-approval-pins")
    return pins


def _install_reservation(latch, pins, correlation_id, *, resume=False):
    """The signed install pins must be exactly the latch reservation.

    The Host re-reads the latch under its lock and refuses an approval whose
    ``install`` pins are not ``{generation, nonce, [request_sha256]}`` of the
    row it consumes, for this exact correlation. Control validates the same
    triple before projecting the operation, so a stale or foreign reservation
    never reaches the slot.
    """
    pins = install_approval_pins(pins)
    if (type(latch) is not dict
            or set(latch) != {"row", "etag", "version_id"}):
        raise Rejected("install-latch-required")
    row = latch["row"]
    if (type(row) is not dict
            or type(row.get("generation")) is not int
            or row["generation"] <= 0
            or not _matches(row.get("nonce"), requests.CID)
            or not _matches(row.get("request_sha256"), requests.CID)
            or not _matches(row.get("correlation_id"), requests.CID)):
        raise Rejected("invalid-install-latch")
    if row["correlation_id"] != correlation_id:
        raise Rejected("install-latch-correlation-mismatch")
    if pins != {"latch_generation": row["generation"],
                "latch_nonce": row["nonce"],
                "reserve_pins": [row["request_sha256"]]}:
        raise Rejected("install-latch-pin-mismatch")
    if (row.get("phase") != ("send-intent" if resume else "reserved") or "command_id" not in row
            or row["command_id"] is not None
            or not _matches(latch["etag"], ETAG)):
        raise Rejected("install-latch-not-admissible")
    _opaque(latch["version_id"])
    return pins


def _verify_intake(store, *, row, version_id, operation):
    intake = store.read_reservation(
        row["correlation_id"], version_id=version_id,
        request_sha256=row["request_sha256"])
    parameters = operation["parameters"]
    if (intake["sha"] != parameters["sha"]
            or intake["github_digest"] != "sha256:" + parameters["bpr_artifact_digest"]
            or any(intake[control] != parameters[host]
                   for control, host in CONTROL_TO_HOST.items()
                   if control not in ("github_digest", "runtime_digest"))):
        raise Rejected("pull-reservation-intake-mismatch")


def _sandbox_latch(writer, supplied, *, resume):
    if (not isinstance(writer, dispatch_latch.DispatchLatch)
            or (writer.bucket, writer.owner) != (TARGET.bucket, TARGET.account)
            or writer.bucket == PROD_BUCKET):
        raise Rejected("sandbox-storage-target-mismatch")
    try:
        current = (writer.current_matches_version(supplied["version_id"])
                   if resume else writer.inspect())
    except dispatch_latch.Blocked:
        raise Rejected("pull-reservation-latch-mismatch") from None
    if current != supplied:
        raise Rejected("pull-reservation-latch-mismatch")
    return current


def _verify_sandbox_install(grant, signed, *, operation, latch, writer, stamp,
                            trust, head_sha256, resume):
    from host_agent_owner_approval import verify as verify_host_approval
    from release_sandbox_grant import Blocked as SandboxGrantBlocked, verify

    try:
        intake_version = _opaque(grant["payload"]["intake_version_id"])
        _verify_intake(writer, row=latch["row"],
                       version_id=intake_version, operation=operation)
    except Rejected:
        raise
    except (dispatch_latch.Blocked, ValueError, KeyError, TypeError):
        raise Rejected("sandbox-grant-binding-mismatch") from None
    if head_sha256 is not None and (
            not _matches(head_sha256, requests.CID)
            or type(trust) not in (tuple, list) or len(trust) != 3
            or type(trust[1]) is not bytes or _digest(trust[1]) != head_sha256):
        raise Rejected("sandbox-anchor-head-mismatch")
    try:
        evidence = verify(grant, target=TARGET, operation=operation, latch=latch,
                          intake_version_id=intake_version, trust=trust, now=_time(stamp),
                          resume=resume, latch_store=writer)
    except SandboxGrantBlocked as exc:
        raise Rejected(str(exc)) from None
    try:
        verify_host_approval(
            requests._canonical(signed), operation,
            destination="s3://" + BUCKET + "/" + approval_key(operation["operation_id"]),
            load_keys=lambda: trust[0], now=lambda: stamp)
    except (ValueError, RuntimeError, TypeError):
        raise Rejected("sandbox-host-approval-unverified") from None
    return evidence


def _require_pull_grant(coordinator, case_pin, *, latch, operation, now,
                        rollback_grant=None):
    """Reopen the durable, dual-signed Gen16 grant and bind it to the current L16.

    Latch v1 has no transport. A reserved row or an owner-signed install
    approval alone does not authorize Control to advance it on the pull lane.
    A rollback instead reopens the independently pinned predecessor release.
    """
    if rollback_grant is not None:
        if coordinator is not None or case_pin is not None:
            raise Rejected("pull-reservation-proof-ambiguous")
        _require_rollback_grant(rollback_grant, latch=latch, operation=operation)
        return
    if not isinstance(coordinator, recovery_coordinator.RecoveryCoordinator):
        raise Rejected("pull-reservation-proof-required")
    try:
        case = coordinator._case_after(case_pin)
        if case["state"] != "extraordinary-reserved":
            raise Rejected("pull-reservation-not-confirmed")
        event = case["events"][-1]
        reservation, _ = coordinator._slot_reservation(
            case, expected_sha256=event["reservation_sha256"])
        if reservation["transport"] != DISPATCH_TRANSPORT:
            raise Rejected("pull-reservation-transport-mismatch")
        coordinator._require_reservation_binds(reservation, case, case["closeout"])
        coordinator._require_clock(case, now)
        start = dt.datetime.fromisoformat(reservation["window_start"])
        end = dt.datetime.fromisoformat(reservation["window_end"])
        if not start <= dt.datetime.fromisoformat(now) <= end:
            raise Rejected("pull-reservation-window-not-current")
        owner, verifier = coordinator._read_approval_pair(event)
        coordinator._verify_reserve_approvals(owner, verifier, reservation, now,
                                              case=case)
        row = latch["row"]
        if (row["generation"] != reservation["predecessor_generation"] + 1
                or row["correlation_id"] != reservation["successor_correlation_id"]
                or row["nonce"] != reservation["successor_nonce"]
                or row["run_id"] != reservation["successor_run_id"]
                or row["run_attempt"] != reservation["successor_run_attempt"]
                or row["request_sha256"] != reservation["intake_request_sha256"]
                or operation["parameters"]["bpr_artifact_id"]
                != reservation["successor_artifact_id"]
                or coordinator.store.inspect() != latch):
            raise Rejected("pull-reservation-latch-mismatch")
        admission = coordinator.store.read_history(
            row["correlation_id"], version_id=event["admission_version_id"],
            sha256=event["admission_sha256"])
        if (admission["schema"] != dispatch_latch.HISTORY_SCHEMA_V2
                or admission["claim"] != row
                or admission["request_version"] != reservation["intake_version_id"]
                or admission["preflight"]["preflight_sha256"]
                != reservation["preflight_sha256"]):
            raise Rejected("pull-reservation-admission-mismatch")
        dispatch_latch._validate_preflight(
            admission["preflight"], sha=operation["parameters"]["sha"])
        _verify_intake(coordinator.store, row=row,
                       version_id=reservation["intake_version_id"], operation=operation)
    except Rejected:
        raise
    except (dispatch_latch.Blocked, ValueError, TypeError, KeyError):
        raise Rejected("pull-reservation-proof-unverified") from None


def _require_rollback_grant(grant, *, latch, operation):
    if type(grant) is not dict or set(grant) != {
            "store", "predecessor_correlation_id", "intake_version_id"}:
        raise Rejected("pull-rollback-proof-invalid")
    _opaque(grant["intake_version_id"])
    try:
        # The closeout reader imports this projection module. Load it only
        # for this lane; a checkout without the consumer cannot use rollback.
        from release_pull_closeout import Blocked as RollbackBlocked
        from release_pull_closeout import verify_rollback_grant
    except ImportError:
        raise Rejected("pull-rollback-proof-unavailable") from None
    store = grant["store"]
    try:
        verified = verify_rollback_grant(
            store, predecessor_correlation_id=grant["predecessor_correlation_id"],
            claim=latch)
        if verified["transport"] != DISPATCH_TRANSPORT:
            raise Rejected("pull-reservation-transport-mismatch")
        if store.inspect() != latch:
            raise Rejected("pull-reservation-latch-mismatch")
        _verify_intake(store, row=latch["row"],
                       version_id=grant["intake_version_id"], operation=operation)
    except (RollbackBlocked, dispatch_latch.Blocked):
        raise Rejected("pull-rollback-proof-unverified") from None


def _approval_document(document, operation=None, *, install_pins=None):
    """Validate the signed projection; the Host verifies it with its registry.

    Only the signed wrapper is admitted: an unsigned approval document is a
    historical object that can never be read or verified on this path.
    """
    if type(document) is not dict:
        raise Rejected("invalid-approval")
    if document.get("schema") == APPROVAL_SCHEMA:
        raise Rejected("signed-approval-required")
    if (document.get("schema") != SIGNED_APPROVAL_SCHEMA
            or set(document) != SIGNED_APPROVAL_FIELDS):
        raise Rejected("invalid-signed-approval")
    inner = validate_approval(document["approval"], operation)
    act = document["owner_act"]
    signed_at = int(dt.datetime.fromisoformat(inner["approved_at"]).timestamp())
    if (type(act) is not dict or set(act) != SIGNATURE_FIELDS
            or act["schema"] != "bakata-host-agent-act-v1"
            or act["purpose"] != "owner-authorization" or act["alg"] != "ed25519"
            or type(act["signed_at"]) is not int or act["signed_at"] != signed_at
            or type(act["sequence"]) is not int or act["sequence"] != inner["sequence"]
            or not _matches(act["key_id"], OWNER_KEY_ID)
            or not _matches(act["signature_ed25519"], ED25519_SIGNATURE)
            or type(act["payload"]) is not dict):
        raise Rejected("invalid-signed-approval")
    payload = act["payload"]
    nonce = payload.get("nonce") if operation is None else operation["nonce"]
    if not _matches(nonce, requests.CID):
        raise Rejected("signed-approval-binding-mismatch")
    expected = {name: inner[name] for name in (
        "operation_id", "type", "parameters_sha256", "host_id",
        "host_epoch", "sequence")}
    expected.update(
        nonce=nonce,
        not_before=int(dt.datetime.fromisoformat(inner["not_before"]).timestamp()),
        claim_before=int(dt.datetime.fromisoformat(inner["claim_before"]).timestamp()),
        destination="s3://" + BUCKET + "/" + approval_key(inner["operation_id"]),
        approval_sha256=_digest(inner))
    if inner["type"] == RELEASE_INSTALL:
        # A standalone read can validate the payload's shape. With an
        # operation, the expected pins must come from the latch reservation.
        if operation is None and install_pins is None:
            install_pins = payload.get("install")
        expected["install"] = install_approval_pins(install_pins)
    elif install_pins is not None:
        raise Rejected("unexpected-install-approval-pins")
    if requests._canonical(payload) != requests._canonical(expected):
        raise Rejected("signed-approval-binding-mismatch")
    return inner


# --- slot projection -------------------------------------------------------

def _validate_document(row):
    if type(row) is not dict:
        raise Rejected("invalid-slot-document")
    if row.get("schema") == OPERATION_SCHEMA:
        return validate_operation(row)
    if row.get("schema") == SLOT_SCHEMA:
        return validate_slot_state(row)
    raise Rejected("invalid-slot-document")


def slot_summary(claim):
    if type(claim) is not dict or set(claim) != CLAIM_FIELDS:
        raise Rejected("invalid-slot-claim")
    return {"state": claim["state"], "version_id": claim["version_id"],
            "etag": claim["etag"], "sha256": claim["sha256"]}


class SlotProjection:
    """CAS writer for the one fixed slot key.

    ``previous`` is the exact claim returned by :meth:`read` (or ``None`` for
    a proven-absent slot). A write is always conditional: ``If-Match`` on the
    previous ETag, or ``If-None-Match: *`` on first creation. A lost CAS or a
    lost response raises :class:`Blocked`; it is never retried and never
    treated as ownership.
    """

    ROLE = SLOT_WRITER_ROLE

    def __init__(self, client, *, role):
        if role != self.ROLE:
            raise Rejected("worker-identity-mismatch")
        if client is None:
            raise Rejected("invalid-client")
        self.client = client

    def _prove_absence(self):
        # The slot writer has no ListBucket permission. S3 may return 403
        # instead of NoSuchKey; only the narrowly scoped version listing can
        # distinguish a never-created slot from an unreadable predecessor.
        try:
            result = self.client.list_object_versions(
                Bucket=BUCKET, Prefix=SLOT_KEY, MaxKeys=1,
                ExpectedBucketOwner=ACCOUNT)
            if (result.get("Prefix") != SLOT_KEY
                    or result.get("IsTruncated") is not False
                    or result.get("NextKeyMarker") or result.get("NextVersionIdMarker")
                    or any(type(result.get(key, [])) is not list or result.get(key)
                           for key in ("Versions", "DeleteMarkers", "CommonPrefixes"))):
                raise ValueError("slot-absence-unverified")
        except Exception:
            raise Blocked("slot-read-unverified") from None

    def read(self):
        """Current verified slot or absence; a denied read is never enough."""
        body = None
        try:
            obj = self.client.get_object(
                Bucket=BUCKET, Key=SLOT_KEY, ExpectedBucketOwner=ACCOUNT,
                ChecksumMode="ENABLED")
            body = obj.get("Body")
            size = obj.get("ContentLength")
            version = _stored_version(obj.get("VersionId"))
            etag = obj.get("ETag")
            if (type(size) is not int or not 0 < size <= MAX_BYTES
                    or obj.get("ContentType") != "application/json"
                    or obj.get("ServerSideEncryption") != "AES256"
                    or obj.get("DeleteMarker") is True
                    or not _matches(etag, ETAG)):
                raise Blocked("slot-invalid")
            raw = body.read(MAX_BYTES + 1) if body is not None else None
            if (type(raw) is not bytes or len(raw) != size
                    or obj.get("ChecksumSHA256") != requests._checksum(raw)):
                raise Blocked("slot-invalid")
            row = requests._json(raw)
            if requests._canonical(row) != raw:
                raise Blocked("slot-invalid")
            try:
                if row.get("schema") == SLOT_SCHEMA:
                    row = validate_slot_state(row)
                    state = row["state"]
                else:
                    row = validate_operation(row)
                    state = "ready"
            except Rejected:
                raise Blocked("slot-invalid") from None
            return {"state": state, "row": row, "etag": etag,
                    "version_id": version, "sha256": _digest(raw)}
        except Blocked:
            raise
        except Exception as exc:
            if body is None:
                code = requests._error_code(exc)
                if code == "NoSuchKey":
                    return None
                if code == "AccessDenied":
                    return self._prove_absence()
            raise Blocked("slot-read-unverified") from None
        finally:
            if body is not None:
                body.close()

    def _put(self, row, *, previous):
        raw = requests._canonical(row)
        checksum = requests._checksum(raw)
        condition = ({"IfNoneMatch": "*"} if previous is None
                     else {"IfMatch": previous["etag"]})
        try:
            obj = self.client.put_object(
                Bucket=BUCKET, Key=SLOT_KEY, Body=raw,
                ExpectedBucketOwner=ACCOUNT, ContentType="application/json",
                ServerSideEncryption="AES256", ChecksumAlgorithm="SHA256",
                ChecksumSHA256=checksum, **condition)
        except Exception:
            raise Blocked("slot-reconciliation-required") from None
        try:
            version = _stored_version(obj.get("VersionId"))
        except Blocked:
            raise Blocked("slot-write-unverified") from None
        etag = obj.get("ETag")
        if (obj.get("ChecksumSHA256") != checksum
                or obj.get("ServerSideEncryption") != "AES256"
                or not _matches(etag, ETAG)
                or (previous is not None
                    and (etag == previous["etag"]
                         or version == previous["version_id"]))):
            raise Blocked("slot-write-unverified")
        return {"state": row.get("state", "ready"), "row": row, "etag": etag,
                "version_id": version, "sha256": _digest(raw)}

    def write(self, document, *, previous):
        """One conditional write of a closed document over ``previous``."""
        document = _validate_document(document)
        if document.get("schema") == OPERATION_SCHEMA \
                and document.get("approval") is None:
            raise Rejected("approval-reference-required")
        if previous is not None:
            if type(previous) is not dict or set(previous) != CLAIM_FIELDS:
                raise Rejected("invalid-slot-claim")
            _validate_document(previous["row"])
            if not _newer(document, previous["row"]):
                raise Rejected("stale-slot-identity")
        return self._put(document, previous=previous)

    def write_state(self, state, *, previous, host_epoch, sequence, now):
        return self.write(build_slot_state(state, host_epoch=host_epoch,
                                           sequence=sequence, now=now),
                          previous=previous)

    def write_ready(self, operation, *, previous):
        operation = validate_operation(operation)
        if operation.get("approval") is None:
            raise Rejected("approval-reference-required")
        return self.write(operation, previous=previous)


def delivery_binding(claim):
    """Persisted identity of one projected delivery, for matching a receipt.

    Latch v1 has no ``operation_id``, ``host_epoch`` or ``sequence``. The
    projection persists them in the slot under its own CAS; this row is the
    exact identity a Host receipt must repeat. It is read from the projection,
    never invented in the Host receipt.
    """
    if type(claim) is not dict or set(claim) != CLAIM_FIELDS:
        raise Rejected("invalid-slot-claim")
    row = claim["row"]
    if type(row) is not dict or row.get("schema") != OPERATION_SCHEMA:
        raise Rejected("slot-not-ready")
    _pin(row.get("approval"))
    return {"operation_id": row["operation_id"], "nonce": row["nonce"],
            "host_id": row["host_id"], "host_epoch": row["host_epoch"],
            "sequence": row["sequence"],
            "slot_version_id": claim["version_id"],
            "slot_sha256": claim["sha256"],
            "approval_version_id": row["approval"]["version_id"],
            "approval_sha256": row["approval"]["sha256"]}


def matches_host_receipt(binding, receipt):
    """Consume (never define) a Host receipt: does it belong to this delivery?

    Only the delivery identity is compared. The Host receipt is not a Control
    receipt and no Control receipt schema is produced here.
    """
    if type(binding) is not dict or set(binding) != set(DELIVERY_FIELDS):
        raise Rejected("invalid-delivery-binding")
    if (type(receipt) is not dict
            or receipt.get("schema") != HOST_RECEIPT_SCHEMA
            or receipt.get("deployment_verified") is not False
            or receipt.get("execution_authorized") is not False):
        raise Rejected("invalid-host-receipt")
    return all(receipt.get(field) == binding[field]
               for field in DELIVERY_FIELDS)


# --- owner approval publication ------------------------------------------

class OwnerApprovalPublisher:
    """Create-only approval writer for the dedicated approval worker.

    It is never the portal: the read-only portal has no PutObject identity
    and does not import this module. A conflicting existing object is a
    reconciliation conflict, never an overwrite; an identical one is
    idempotent and returns its exact pin.
    """

    ROLE = APPROVAL_WRITER_ROLE

    def __init__(self, client, *, role):
        if role != self.ROLE:
            raise Rejected("worker-identity-mismatch")
        if client is None:
            raise Rejected("invalid-client")
        self.client = client

    def read(self, operation_id, *, version_id=None, sha256=None):
        key = approval_key(operation_id)
        body = None
        try:
            request = {"Bucket": BUCKET, "Key": key,
                       "ExpectedBucketOwner": ACCOUNT, "ChecksumMode": "ENABLED"}
            if version_id is not None:
                try:
                    request["VersionId"] = _opaque(version_id)
                except Rejected:
                    raise Blocked("approval-version-unverified") from None
            obj = self.client.get_object(**request)
            body = obj.get("Body")
            size = obj.get("ContentLength")
            version = _stored_version(obj.get("VersionId"))
            if (version_id is not None and version != version_id):
                raise Blocked("approval-version-mismatch")
            etag = obj.get("ETag")
            if (type(size) is not int or not 0 < size <= MAX_BYTES
                    or obj.get("ContentType") != "application/json"
                    or obj.get("ServerSideEncryption") != "AES256"
                    or obj.get("DeleteMarker") is True
                    or not _matches(etag, ETAG)):
                raise Blocked("approval-invalid")
            raw = body.read(MAX_BYTES + 1) if body is not None else None
            if (type(raw) is not bytes or len(raw) != size
                    or obj.get("ChecksumSHA256") != requests._checksum(raw)):
                raise Blocked("approval-invalid")
            try:
                row = requests._json(raw)
                _approval_document(row)
            except Rejected:
                raise Blocked("approval-invalid") from None
            if requests._canonical(row) != raw:
                raise Blocked("approval-invalid")
            observed = _digest(raw)
            if sha256 is not None and observed != sha256:
                raise Blocked("approval-digest-mismatch")
            return {"row": row, "etag": etag, "version_id": version,
                    "sha256": observed}
        except Blocked:
            raise
        except Exception as exc:
            if version_id is None and body is None:
                code = requests._error_code(exc)
                if code == "NoSuchKey" and not TARGET.sandbox:
                    return None
                if (code in ("NoSuchKey", "AccessDenied")
                        and TARGET.sandbox and BUCKET != PROD_BUCKET):
                    # Use the approval client's own narrowly scoped listing;
                    # neither a denied GET nor a 404 (possibly a tombstone)
                    # proves absence on its own.
                    proof = dispatch_latch.DispatchLatch(self.client, bucket=BUCKET, owner=ACCOUNT)
                    try:
                        return proof._prove_key_absence(key, "approval-read-unverified")
                    except dispatch_latch.Blocked:
                        pass
            raise Blocked("approval-read-unverified") from None
        finally:
            if body is not None:
                body.close()

    def _existing(self, operation_id, approval):
        existing = self.read(operation_id)
        if existing is None:
            raise Blocked("approval-reconciliation-required")
        if requests._canonical(existing["row"]) \
                != requests._canonical(approval):
            raise Blocked("approval-conflict")
        return {"version_id": existing["version_id"],
                "sha256": existing["sha256"]}

    def publish(self, approval, *, operation_id):
        """One create-only PUT of a signed document; pin the entire wrapper."""
        if type(approval) is not dict or approval.get("schema") != SIGNED_APPROVAL_SCHEMA:
            raise Rejected("signed-approval-required")
        inner = _approval_document(approval)
        if inner["operation_id"] != operation_id:
            raise Rejected("approval-operation-mismatch")
        key = approval_key(operation_id)
        raw = requests._canonical(approval)
        if len(raw) > MAX_BYTES:
            raise Rejected("invalid-signed-approval")
        checksum = requests._checksum(raw)
        try:
            obj = self.client.put_object(
                Bucket=BUCKET, Key=key, Body=raw,
                ExpectedBucketOwner=ACCOUNT, ContentType="application/json",
                ServerSideEncryption="AES256", ChecksumAlgorithm="SHA256",
                ChecksumSHA256=checksum, IfNoneMatch="*")
        except Exception as exc:
            if requests._error_code(exc) == "PreconditionFailed":
                return self._existing(operation_id, approval)
            raise Blocked("approval-reconciliation-required") from None
        try:
            version = _stored_version(obj.get("VersionId"))
        except Blocked:
            raise Blocked("approval-write-unverified") from None
        if (obj.get("ChecksumSHA256") != checksum
                or obj.get("ServerSideEncryption") != "AES256"):
            raise Blocked("approval-write-unverified")
        return {"version_id": version, "sha256": _digest(raw)}

    def verify(self, pin, *, operation_id, operation=None, install_pins=None):
        """Re-read the exact pinned approval and cross it with the operation."""
        if type(pin) is not dict or set(pin) != PIN_FIELDS:
            raise Rejected("invalid-approval-pin")
        existing = self.read(operation_id, version_id=pin["version_id"],
                             sha256=pin["sha256"])
        if existing is None:
            raise Blocked("approval-missing")
        if (existing["version_id"] != pin["version_id"]
                or existing["sha256"] != pin["sha256"]):
            raise Blocked("approval-pin-mismatch")
        if operation is not None or install_pins is not None:
            try:
                _approval_document(existing["row"], operation,
                                   install_pins=install_pins)
            except Rejected:
                raise Blocked("approval-operation-mismatch") from None
        return existing


# --- workflow adapter ------------------------------------------------------

def concurrency_group(target="production"):
    """One serialized lane per target; a second request waits, never forks."""
    if target == "production":
        return CONCURRENCY_PREFIX + "production"
    if target == "sandbox" and TARGET.sandbox:
        return CONCURRENCY_PREFIX + TARGET.host_id
    raise Rejected("unsupported-target")


def _concurrency(target, state):
    return {"group": concurrency_group(target), "cancel-in-progress": False,
            "state": state}


def _receipt(state, *, now, plan=None, operation=None, approval=None,
             slot=None, concurrency=None, delivery=None, reason=None,
             target="production"):
    sha = plan.get("candidate_sha") if type(plan) is dict else None
    correlation = None
    if _matches(sha, center.SHA):
        try:
            correlation = plan_correlation_id(plan)
        except Rejected:
            correlation = None
    return {
        "schema": RECEIPT_SCHEMA,
        "state": state,
        "transport": DISPATCH_TRANSPORT,
        "target": target,
        "sha": sha,
        "correlation_id": correlation,
        "operation_id": (operation.get("operation_id")
                         if type(operation) is dict else None),
        "host_id": HOST_ID,
        "host_epoch": (operation.get("host_epoch")
                       if type(operation) is dict else None),
        "sequence": (operation.get("sequence")
                     if type(operation) is dict else None),
        "approval": approval,
        "slot": slot,
        "delivery": delivery,
        "concurrency": concurrency,
        "command_id": None,
        "ssm_invoked": False,
        "deployment_verified": False,
        "execution_authorized": False,
        "reason": reason,
        "created": _time(now),
    }


def install_binding(previous, operation):
    """True only when the slot holds the exact staged candidate for install.

    The validated stage and install envelopes bind all the same candidate
    pins. Their operation IDs must differ: approvals, claims and receipts
    are create-only and keyed by operation ID.
    """
    if previous is None or previous["state"] != "ready":
        return False
    prior = previous["row"]
    return (type(prior) is dict
            and prior.get("type") == RELEASE_STAGE
            and prior.get("approval") is not None
            and operation.get("type") == RELEASE_INSTALL
            and prior.get("host_id") == operation["host_id"]
            and prior["operation_id"] != operation["operation_id"]
            and all(prior["parameters"][name] == operation["parameters"][name]
                    for name in CANDIDATE_PARAMETERS))


def _dispatch_sandbox_install(*, plan, core, signed, inner, stamp, grant, trust,
                              head_sha256, supplied_latch, install_pins, writer,
                              slot, approval, resume):
    from host_agent_slot import claim_key

    operation_id = core["operation_id"]
    cid = core["parameters"]["correlation_id"]
    _install_reservation(supplied_latch, install_pins, cid, resume=resume)
    current = _sandbox_latch(writer, supplied_latch, resume=resume)
    if _approval_document(signed, core, install_pins=install_pins) != inner:
        raise Rejected("signed-approval-binding-mismatch")

    def receipt(state, *, reason=None, pin=None, delivery=None, intent=None):
        result = _receipt(
            state, now=stamp, plan=plan,
            operation=delivery["row"] if delivery else core, approval=pin,
            slot=slot_summary(delivery) if delivery else None,
            delivery=delivery_binding(delivery) if delivery else None,
            reason=reason, target="sandbox",
            concurrency=_concurrency("production", "acquired"))
        result["latch_version_id"] = current["version_id"]
        if intent is not None:
            result["install_intent_version_id"] = intent["version_id"]
        return result

    intent = writer.read_sandbox_pull_intent(cid)
    if resume and intent is None:
        return receipt("reconciliation-required", reason="sandbox-install-intent-missing")
    frozen = intent["row"] if intent is not None else None
    if frozen is not None:
        if any(requests._canonical(frozen[name]) != requests._canonical(supplied)
               for name, supplied in (("grant", grant), ("signed_approval", signed))):
            raise Rejected("sandbox-install-intent-conflict")
        if dt.datetime.fromisoformat(frozen["advance_at"]) > stamp:
            raise Rejected("sandbox-install-intent-clock-regressed")
        if resume:
            writer.verify_sandbox_pull_successor(current, frozen)

    evidence = _verify_sandbox_install(
        grant, signed, operation=core, latch=current, writer=writer, stamp=stamp,
        trust=trust, head_sha256=head_sha256, resume=resume)
    key = claim_key(TARGET.host_id, operation_id)
    writer.prove_sandbox_install_unclaimed(key)
    previous = slot.read()
    stage_matches = install_binding(previous, core)
    is_install = (previous is not None and previous["state"] == "ready"
                  and previous["row"]["type"] == RELEASE_INSTALL)
    if not resume and not stage_matches:
        return _receipt("blocked", now=stamp, reason="install-requires-staged-candidate",
                        concurrency=_concurrency("production", "not-acquired"))
    if stage_matches:
        if not _newer(core, previous["row"]):
            raise Rejected("stale-slot-identity")
        candidate = {
            "schema": dispatch_latch.PULL_INTENT_SCHEMA,
            "reserved": (frozen["reserved"] if resume else
                         {name: current[name] for name in ("version_id", "etag")}),
            "stage": {name: previous[name] for name in ("version_id", "sha256")},
            "advance_at": frozen["advance_at"] if intent is not None else _time(stamp),
            "grant": grant, "signed_approval": signed,
        }
        if intent is not None and requests._canonical(frozen) != requests._canonical(candidate):
            raise Rejected("sandbox-install-stage-mismatch")
    elif not is_install:
        raise Rejected("sandbox-install-stage-mismatch")

    # Observe the current approval before any PUT. The ready row must point to
    # this exact version, not merely to identical approval bytes.
    existing = approval.read(operation_id)
    pin = None
    if existing is not None:
        if requests._canonical(existing["row"]) != requests._canonical(signed):
            raise Rejected("approval-conflict")
        pin = {name: existing[name] for name in ("version_id", "sha256")}
    if is_install and (pin is None or previous["row"] != dict(core, approval=pin)):
        raise Rejected("sandbox-install-ready-mismatch")
    if is_install:
        try:
            # The prior object's immutable VersionId is the exact delivery
            # whose bytes were checked and digested before freezing intent.
            dispatch_latch.require_current_version_pair(
                slot.client, bucket=BUCKET, owner=ACCOUNT, key=SLOT_KEY,
                current=previous, prior=frozen["stage"])
        except Exception:
            raise Rejected("sandbox-install-stage-mismatch") from None

    try:
        if not resume:
            if slot.read() != previous:
                raise Rejected("sandbox-install-stage-mismatch")
            writer.prove_sandbox_install_unclaimed(key)
            if intent is None:
                intent = writer.create_sandbox_pull_intent(cid, candidate)
            try:
                current = writer.advance(current, "send-intent",
                                         now=dt.datetime.fromisoformat(intent["row"]["advance_at"]))
            except dispatch_latch.Blocked:
                raise Blocked("pull-intent-unverified") from None
            writer.verify_sandbox_pull_successor(current, intent["row"])
        # Bracket publication with current-latch and claim checks. A Host
        # claim precedes the local CID burn and latch promotion.
        _sandbox_latch(writer, current, resume=resume)
        writer.prove_sandbox_install_unclaimed(key)
        if pin is None:
            pin = approval.publish(signed, operation_id=operation_id)
        approval.verify(pin, operation_id=operation_id, operation=core,
                        install_pins=install_pins)
        if is_install:
            if slot.read() != previous:
                raise Blocked("pull-slot-after-intent-unverified")
            delivery = previous
        else:
            _sandbox_latch(writer, current, resume=resume)
            writer.prove_sandbox_install_unclaimed(key)
            if slot.read() != previous:
                raise Blocked("pull-slot-after-intent-unverified")
            delivery = slot.write_ready(dict(core, approval=pin), previous=previous)
    except (Blocked, dispatch_latch.Blocked) as exc:
        reason = str(exc)
        if reason not in ("pull-intent-unverified", "sandbox-install-intent-write-unverified",
                          "sandbox-install-latch-lineage-unverified",
                          "sandbox-install-already-claimed", "sandbox-install-claim-unverified"):
            reason = "pull-slot-after-intent-unverified"
        result = receipt("reconciliation-required", reason=reason, pin=pin, intent=intent)
    else:
        result = receipt("dispatched", pin=pin, delivery=delivery, intent=intent)
    return dict(result, sandbox_grant=evidence)


def sandbox_install_mode(resume, operation_type):
    if type(resume) is not bool or (resume and (
            not TARGET.sandbox or TARGET.bucket == PROD_BUCKET
            or operation_type != RELEASE_INSTALL)):
        raise Rejected("resume-requires-sandbox-install")


def dispatch_host_pull(*, plan, owner_act, owner_sub, dispatch_input,
                       bco_dispatch_enabled, slot, approval, now,
                       operation_id, nonce, host_epoch, sequence,
                       not_before, claim_before, staging,
                       active_targets=(), send=None, signed_approval=None,
                       operation_type=RELEASE_STAGE, install_pins=None,
                       latch=None, coordinator=None, case_pin=None,
                       intent_writer=None, rollback_grant=None, sandbox_grant=None,
                        sandbox_trust=None, resume=False, sandbox_head_sha256=None):
    """Publish the owner approval, then project the ready operation.

    Double opt-in is mandatory and negative by default: ``dispatch_input``
    must be the boolean ``True`` and ``bco_dispatch_enabled`` the exact
    string ``"true"``. ``send`` exists only to be rejected: the host-pull
    branch can never invoke SSM. A lost CAS returns a
    ``reconciliation-required`` receipt and is never retried here.
    The external owner signs the exact projected approval; the worker only
    checks its binding and publishes it. In the sandbox first-install lane,
    Control also verifies the Host signature before durably freezing intent.
    Install requires explicit pins from the verified latch reservation:
    its ``generation``, ``nonce`` and single ``request_sha256`` digest, plus
    the latch claim (``DispatchLatch.inspect()``) they must equal and whose
    correlation is this release request. Control verifies the durable
    extraordinary host-pull grant, or the dual-signed rollback release of the
    predecessor, before the dedicated writer CASes the current reservation to
    send-intent. The Host requires that phase. If the slot write is then
    unverified, retain intent. Only sandbox install may explicitly resume
    publication from a verified send-intent for that exact frozen attempt.
    """
    sandbox_install_mode(resume, operation_type)
    if send is not None:
        raise Rejected("ssm-not-allowed-on-host-pull")
    if sandbox_grant is not None and (not TARGET.sandbox or operation_type != RELEASE_INSTALL):
        raise Rejected("invalid-bundle")
    if sandbox_head_sha256 is not None and (
            not TARGET.sandbox or operation_type != RELEASE_INSTALL):
        raise Rejected("sandbox-grant-trust-not-applicable")
    if not isinstance(slot, SlotProjection) \
            or not isinstance(approval, OwnerApprovalPublisher):
        raise Rejected("invalid-worker")
    if dispatch_input is not True or bco_dispatch_enabled != "true":
        return _receipt("blocked", now=now, reason="dispatch-disabled",
                        concurrency={"group": concurrency_group(),
                                     "cancel-in-progress": False,
                                     "state": "not-acquired"})
    if "production" in {str(target) for target in (active_targets or ())}:
        return _receipt("blocked", now=now, reason="concurrency-busy",
                        concurrency=_concurrency("production", "busy"))
    parameters = stage_parameters(plan, operation_id=operation_id,
                                  staging=staging, kind=operation_type)
    core = build_operation(
        operation_type, parameters, operation_id=operation_id, nonce=nonce,
        host_epoch=host_epoch, sequence=sequence, not_before=not_before,
        claim_before=claim_before)
    stamp = dt.datetime.fromisoformat(_time(now))
    if not (dt.datetime.fromisoformat(core["not_before"]) <= stamp
            <= dt.datetime.fromisoformat(core["claim_before"])):
        raise Rejected("operation-window-not-current")
    validate_owner_act(owner_act, plan=plan, operation=core,
                       owner_sub=owner_sub)
    inner = build_approval(core, owner_act)
    if (type(signed_approval) is not dict
            or signed_approval.get("schema") != SIGNED_APPROVAL_SCHEMA):
        raise Rejected("signed-approval-required")
    if operation_type == RELEASE_INSTALL and TARGET.sandbox:
        if sandbox_grant is None:
            raise Rejected("pull-reservation-proof-required")
        if any(item is not None for item in (coordinator, case_pin, rollback_grant)):
            raise Rejected("pull-reservation-proof-ambiguous")
        return _dispatch_sandbox_install(
            plan=plan, core=core, signed=signed_approval, inner=inner, stamp=stamp,
            grant=sandbox_grant, trust=sandbox_trust, head_sha256=sandbox_head_sha256,
            supplied_latch=latch, install_pins=install_pins, writer=intent_writer,
            slot=slot, approval=approval, resume=resume)
    if operation_type == RELEASE_INSTALL:
        previous = slot.read()
        # Keep the precondition receipt stable: install needs both the
        # matching stage and the independent pins for its latch reservation.
        if not install_binding(previous, core) or install_pins is None:
            return _receipt(
                "blocked", now=now, reason="install-requires-staged-candidate",
                concurrency=_concurrency("production", "not-acquired"))
        if not _newer(core, previous["row"]):
            raise Rejected("stale-slot-identity")
    if _approval_document(signed_approval, core, install_pins=install_pins) != inner:
        raise Rejected("signed-approval-binding-mismatch")
    if operation_type == RELEASE_INSTALL and not TARGET.sandbox:
        _install_reservation(latch, install_pins, parameters["correlation_id"])
        _require_pull_grant(coordinator, case_pin, latch=latch, operation=core,
                            now=_time(stamp), rollback_grant=rollback_grant)
        if not isinstance(intent_writer, dispatch_latch.DispatchLatch):
            raise Rejected("pull-intent-writer-required")
        if (intent_writer.bucket, intent_writer.owner) != (PROD_BUCKET, PROD_ACCOUNT):
            raise Rejected("pull-intent-writer-target-mismatch")
    if operation_type != RELEASE_INSTALL:
        previous = slot.read()
    pin = None
    ready = None
    intent_written = False
    try:
        pin = approval.publish(signed_approval, operation_id=operation_id)
        approval.verify(pin, operation_id=operation_id, operation=core,
                        install_pins=install_pins)
        ready = build_operation(
            operation_type, parameters, operation_id=operation_id, nonce=nonce,
            host_epoch=host_epoch, sequence=sequence, not_before=not_before,
            claim_before=claim_before, approval=pin)
        if operation_type == RELEASE_INSTALL:
            try:
                intent_writer.advance(latch, "send-intent", now=stamp)
            except dispatch_latch.Blocked:
                raise Blocked("pull-intent-unverified") from None
            intent_written = True
        claim = slot.write_ready(ready, previous=previous)
    except Blocked as exc:
        result = _receipt("reconciliation-required", now=now, plan=plan,
                          operation=ready if ready is not None else core, approval=pin,
                          concurrency=_concurrency("production", "acquired"),
                          reason="pull-slot-after-intent-unverified" if intent_written
                          else str(exc))
    else:
        result = _receipt("dispatched", now=now, plan=plan, operation=ready,
                          approval=pin, slot=slot_summary(claim),
                          delivery=delivery_binding(claim),
                          concurrency=_concurrency("production", "acquired"))
    return result


def dispatch_host_observe(*, profile, slot, approval, now, operation_id, nonce,
                          host_epoch, sequence, not_before, claim_before,
                          signed_approval, dispatch_input, bco_dispatch_enabled,
                          active_targets=(), send=None, resume=False):
    """Project one read-only ``observe`` operation onto the pull slot.

    There is no plan, no staging, no latch and no SSM sender: the parameter
    bag is exactly ``{"profile": ...}`` and the only writes are the owner
    approval and the conditional slot CAS. ``send`` exists only to be
    rejected, exactly like :func:`dispatch_host_pull`.
    """
    sandbox_install_mode(resume, "observe")
    if send is not None:
        raise Rejected("ssm-not-allowed-on-host-pull")
    if not isinstance(slot, SlotProjection) \
            or not isinstance(approval, OwnerApprovalPublisher):
        raise Rejected("invalid-worker")
    target = "sandbox" if TARGET.sandbox else "production"
    if dispatch_input is not True or bco_dispatch_enabled != "true":
        return _receipt("blocked", now=now, reason="dispatch-disabled",
                        target=target,
                        concurrency={"group": concurrency_group(target),
                                     "cancel-in-progress": False,
                                     "state": "not-acquired"})
    if target in {str(item) for item in (active_targets or ())}:
        return _receipt("blocked", now=now, reason="concurrency-busy",
                        target=target,
                        concurrency=_concurrency(target, "busy"))
    core = build_observe_operation(
        profile, operation_id=operation_id, nonce=nonce,
        host_epoch=host_epoch, sequence=sequence, not_before=not_before,
        claim_before=claim_before)
    stamp = dt.datetime.fromisoformat(_time(now))
    if not (dt.datetime.fromisoformat(core["not_before"]) <= stamp
            <= dt.datetime.fromisoformat(core["claim_before"])):
        raise Rejected("operation-window-not-current")
    if (type(signed_approval) is not dict
            or signed_approval.get("schema") != SIGNED_APPROVAL_SCHEMA):
        raise Rejected("signed-approval-required")
    _approval_document(signed_approval, core)
    previous = slot.read()
    pin = None
    ready = None
    try:
        pin = approval.publish(signed_approval, operation_id=operation_id)
        approval.verify(pin, operation_id=operation_id, operation=core)
        ready = build_observe_operation(
            profile, operation_id=operation_id, nonce=nonce,
            host_epoch=host_epoch, sequence=sequence, not_before=not_before,
            claim_before=claim_before, approval=pin)
        claim = slot.write_ready(ready, previous=previous)
    except Blocked as exc:
        return _receipt("reconciliation-required", now=now, target=target,
                        operation=ready if ready is not None else core,
                        approval=pin,
                        concurrency=_concurrency(target, "acquired"),
                        reason=str(exc))
    return _receipt("dispatched", now=now, target=target, operation=ready,
                    approval=pin, slot=slot_summary(claim),
                    delivery=delivery_binding(claim),
                    concurrency=_concurrency(target, "acquired"))
