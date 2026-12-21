"""Closed pull-operation envelope for the Bakata Host Agent.

Every piece of control from the host-agent slot is parsed here under one
strict contract: canonical UTF-8 JSON, at most 8 KiB, no duplicate keys, no
extra fields and no caller-chosen path, bucket, host, command or executable.
The S3 key, the host identity and the observe catalog come from local code and
the provisioned registry, never from the payload
(``sol-host-agent-design.md`` §2).

This module is pure: no AWS client, no filesystem and no execution.
"""
import base64
import datetime as dt
import hashlib
import json
import re

import host_agent_catalog as catalog

SCHEMA = "bakata-host-agent-operation-v1"
SLOT_SCHEMA = "bakata-host-agent-slot-v1"
APPROVAL_SCHEMA = "bakata-host-agent-approval-v1"
MAX_BYTES = 8192
MAX_INT = 10**16 - 1
MAX_WINDOW = dt.timedelta(minutes=15)
MAX_CLOCK_SKEW = dt.timedelta(seconds=5)

HEX64 = re.compile(r"[a-f0-9]{64}")
SHA40 = re.compile(r"[a-f0-9]{40}")
HOST_ID = re.compile(r"[a-z0-9][a-z0-9-]{2,63}")
# Cognito subject form, same shape release_request_api.SUB accepts.
SUB = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

FIELDS = frozenset((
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
SLOT_STATES = frozenset(("idle", "suspended"))


class Invalid(ValueError):
    """Sanitized, fail-closed rejection; never carries payload text."""


def _matches(value, regex):
    return isinstance(value, str) and regex.fullmatch(value) is not None


def positive(value, name):
    if type(value) is not int or not 0 < value <= MAX_INT:
        raise Invalid("invalid-" + name)
    return value


def opaque_version(value):
    """S3 VersionId: opaque, 1-1024 printable ASCII, never ``null`` or a path."""
    if (not isinstance(value, str) or not 0 < len(value) <= 1024
            or value == "null" or any(not 33 <= ord(c) <= 126 for c in value)):
        raise Invalid("invalid-version-id")
    return value


def _stamp(value, name="time"):
    if not isinstance(value, str):
        raise Invalid("invalid-" + name)
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        raise Invalid("invalid-" + name) from None
    if parsed.tzinfo is None:
        raise Invalid("invalid-" + name)
    try:
        # UTC normalization is inside the guard too: a boundary
        # stamp with an offset can overflow the calendar when
        # shifted to UTC (e.g. 9999-12-31T23:59:59-14:00), and
        # that OverflowError must surface as Invalid, never escape
        # callers that only translate Invalid (StateInvalid upstream).
        parsed = parsed.astimezone(dt.timezone.utc)
        rendered = parsed.isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        raise Invalid("invalid-" + name) from None
    if rendered != value:
        raise Invalid("noncanonical-" + name)
    return parsed


def _unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise Invalid("duplicate-key")
        value[key] = item
    return value


def json_object(raw):
    """Strict JSON object from bytes: UTF-8 only, no duplicate keys."""
    if type(raw) is not bytes:
        raise Invalid("invalid-json")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (UnicodeError, ValueError, RecursionError):
        raise Invalid("invalid-json") from None
    if type(value) is not dict:
        raise Invalid("invalid-json")
    return value


def canonical(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    if len(raw) > MAX_BYTES:
        raise Invalid("oversized-control")
    return raw


def checksum(raw):
    return base64.b64encode(hashlib.sha256(raw).digest()).decode("ascii")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _bounded(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_BYTES:
        raise Invalid("invalid-control-size")
    return raw


def parameters(kind, value):
    """Only the exact parameter bag of the catalog entry is admitted."""
    if type(value) is not dict:
        raise Invalid("invalid-parameters")
    if kind == catalog.OBSERVE:
        if set(value) != {"profile"} or not isinstance(value.get("profile"), str):
            raise Invalid("invalid-parameters")
        if not catalog.profile_known(value["profile"]):
            raise Invalid("unsupported-observe-profile")
    elif kind in (catalog.RELEASE_STAGE, catalog.RELEASE_INSTALL):
        # release.install consumes the same closed pin bag: it never adds a
        # path, command, executable or URL of its own.
        _release_parameters(value, kind)
    elif value:
        # Declared operations admit no parameters yet; the runtime STOPs.
        raise Invalid("invalid-parameters")
    return value


def _release_parameters(value, kind=catalog.RELEASE_STAGE):
    """Closed Sol §3 bag for release.stage/install: pins only, no path."""
    expected = (catalog.RELEASE_INSTALL_PARAMETERS
                if kind == catalog.RELEASE_INSTALL
                else catalog.RELEASE_STAGE_PARAMETERS)
    if set(value) != expected:
        raise Invalid("invalid-parameters")
    if not _matches(value.get("sha"), SHA40):
        raise Invalid("invalid-sha")
    for name in ("ci_run_id", "ci_run_attempt", "bpr_run_id", "bpr_run_attempt",
                 "bpr_artifact_id", "composite_bytes"):
        positive(value.get(name), name.replace("_", "-"))
    for name in ("bpr_artifact_digest", "composite_digest", "manifest_digest",
                 "migration_policy_digest", "executor_package_digest",
                 "correlation_id", "operation_id"):
        if not _matches(value.get(name), HEX64):
            raise Invalid("invalid-" + name.replace("_", "-"))
    opaque_version(value.get("composite_version"))


def parse_operation(raw):
    """Parse one operation envelope and prove it is canonical and closed."""
    _bounded(raw)
    row = json_object(raw)
    if set(row) != FIELDS or row.get("schema") != SCHEMA:
        raise Invalid("invalid-operation-fields")
    for key in ("operation_id", "nonce"):
        if not _matches(row[key], HEX64):
            raise Invalid("invalid-" + key)
    if not _matches(row.get("host_id"), HOST_ID):
        raise Invalid("invalid-host-id")
    positive(row.get("host_epoch"), "host-epoch")
    positive(row.get("sequence"), "sequence")
    kind = row.get("type")
    if not isinstance(kind, str) or not catalog.operation_known(kind):
        raise Invalid("unsupported-operation")
    params = parameters(kind, row.get("parameters"))
    if kind in (catalog.RELEASE_STAGE, catalog.RELEASE_INSTALL) \
            and params["operation_id"] != row["operation_id"]:
        raise Invalid("operation-id-mismatch")
    expected = hashlib.sha256(canonical(params)).hexdigest()
    if row.get("parameters_sha256") != expected:
        raise Invalid("parameters-hash-mismatch")
    start = _stamp(row.get("not_before"), "not-before")
    end = _stamp(row.get("claim_before"), "claim-before")
    if not start < end or end - start > MAX_WINDOW:
        raise Invalid("invalid-operation-window")
    approval = row.get("approval")
    if type(approval) is not dict or set(approval) != APPROVAL_REF_FIELDS:
        raise Invalid("invalid-approval-reference")
    opaque_version(approval["version_id"])
    if not _matches(approval["sha256"], HEX64):
        raise Invalid("invalid-approval-reference")
    if canonical(row) != raw:
        raise Invalid("noncanonical-operation")
    return row


def parse_slot_state(raw):
    """Idle/suspended slot document; the ready case is an operation envelope."""
    _bounded(raw)
    row = json_object(raw)
    if set(row) != SLOT_FIELDS or row.get("schema") != SLOT_SCHEMA:
        raise Invalid("invalid-slot-fields")
    if row.get("state") not in SLOT_STATES:
        raise Invalid("invalid-slot-state")
    if not _matches(row.get("host_id"), HOST_ID):
        raise Invalid("invalid-host-id")
    positive(row.get("host_epoch"), "host-epoch")
    positive(row.get("sequence"), "sequence")
    _stamp(row.get("updated_at"), "updated-at")
    if canonical(row) != raw:
        raise Invalid("noncanonical-slot")
    return row


def parse_approval(raw, operation):
    """Pinned owner approval: same operation pins, no extra field."""
    _bounded(raw)
    row = json_object(raw)
    if set(row) != APPROVAL_FIELDS or row.get("schema") != APPROVAL_SCHEMA:
        raise Invalid("invalid-approval-fields")
    if not _matches(row.get("owner_sub"), SUB):
        raise Invalid("invalid-approval-owner")
    for key in ("operation_id", "type", "parameters_sha256", "host_id",
                "host_epoch", "sequence", "not_before", "claim_before"):
        if row.get(key) != operation.get(key):
            raise Invalid("approval-operation-mismatch")
    _stamp(row.get("approved_at"), "approved-at")
    if canonical(row) != raw:
        raise Invalid("noncanonical-approval")
    return row


def check_identity(operation, host_id, epoch):
    """The slot must name this provisioned host and its current epoch."""
    if operation.get("host_id") != host_id:
        raise Invalid("foreign-host")
    if operation.get("host_epoch") != epoch:
        raise Invalid("host-epoch-mismatch")


def newer(operation, epoch, sequence):
    """Strictly newer than the persisted high-water mark, lexicographically."""
    return (operation["host_epoch"], operation["sequence"]) > (epoch, sequence)


def valid_at(operation, now, skew=dt.timedelta(0)):
    """Window admission; skew is only applied by an explicit caller policy."""
    if not isinstance(now, dt.datetime) or now.tzinfo is None:
        raise Invalid("invalid-clock")
    now = now.astimezone(dt.timezone.utc)
    if now + skew < _stamp(operation["not_before"], "not-before"):
        raise Invalid("operation-not-yet-valid")
    if now - skew > _stamp(operation["claim_before"], "claim-before"):
        raise Invalid("operation-expired")
    return True
