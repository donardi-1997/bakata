"""Append-only Gen15 recovery dossier and pure no-effect decision contract.

Offline candidate, not connected to execution. This module owns:

- the create-only dossier under the existing closeout prefix
  (``dispatch-closeout/recovery/<cid>/``): one claim, chained numbered
  events, SHA-256 addressed evidence blobs and one canonical manifest;
- the closed evidence view and the fail-closed ``evaluate`` decision;
- pinned reads and verified create-only writes for those objects.

It deliberately contains no coordinator, IAM adapter, SSM sender, host
observer, retry or automatic claim takeover. A dossier record never
authorizes execution, and no function here deletes or rewrites an object.
"""
import base64
import datetime as dt
import hashlib
import json
import re

import release_dispatch_latch as latch
import release_ledger as ledger
import release_request_api as requests

PREFIX = latch.RECOVERY_PREFIX
MAX_BYTES = 16384
MAX_EVENT_EVIDENCE = 64
MAX_MANIFEST_ENTRIES = 64
REASON = latch.FAILURE_REASON
CHALLENGE = requests.CID

CLAIM_SCHEMA = "bakata-control-dispatch-recovery-claim-v1"
EVENT_SCHEMA = "bakata-control-dispatch-recovery-event-v1"
BLOB_SCHEMA = "bakata-control-dispatch-recovery-evidence-blob-v1"
MANIFEST_SCHEMA = "bakata-control-dispatch-recovery-manifest-v1"
DECISION_SCHEMA = "bakata-control-dispatch-recovery-decision-v1"
EVIDENCE_SCHEMA = "bakata-control-dispatch-recovery-evidence-v1"

CLAIM_FIELDS = frozenset((
    "schema", "correlation_id", "old_generation", "old_phase", "old_command_id",
    "latch_version_id", "latch_etag", "latch_sha256", "exclusion_epoch",
    "reason", "created_at", "execution_authorized"))
EVENT_FIELDS = frozenset((
    "schema", "correlation_id", "ordinal", "previous_ordinal",
    "previous_version_id", "previous_sha256", "state", "reason", "detail",
    "evidence", "created_at", "execution_authorized"))
# The coordinator extends the event with the exclusion epoch and the exact
# operation (if any) granted by the durable decision. v1 events remain valid
# and readable; only the coordinator writes v2.
EVENT_SCHEMA_V2 = "bakata-control-dispatch-recovery-event-v2"
EVENT_FIELDS_V2 = EVENT_FIELDS | frozenset((
    "epoch", "grant", "manifest_sha256", "approval_sha256", "closeout_sha256"))
GRANTS = {
    "recovery-claimed": "none",
    "recovery-fenced": "none",
    "recovery-evidence-verified": "none",
    "released-after-verified-no-effect": "successor-reservation",
    "recovery-blocked": "none",
}
GRANT = frozenset(GRANTS.values())
MAX_EVENTS = 1000
BLOB_FIELDS = frozenset(("schema", "sha256", "length", "content_b64"))
MANIFEST_FIELDS = frozenset((
    "schema", "correlation_id", "epoch", "entries", "created_at",
    "execution_authorized"))
ENTRY_FIELDS = frozenset((
    "key", "version_id", "sha256", "size", "source", "identity",
    "captured_at", "challenge", "evaluation"))
STATES = frozenset((
    "recovery-claimed", "recovery-fenced", "recovery-evidence-verified",
    "released-after-verified-no-effect", "recovery-blocked"))
TRANSITIONS = {
    "recovery-claimed": frozenset(("recovery-fenced", "recovery-blocked")),
    "recovery-fenced": frozenset(("recovery-evidence-verified", "recovery-blocked")),
    "recovery-evidence-verified": frozenset((
        "released-after-verified-no-effect", "recovery-blocked")),
    # A blocked case may resume only with a full new verification, a new
    # challenge and a new approval; it can never jump straight to a release.
    "recovery-blocked": frozenset(("recovery-fenced",)),
    "released-after-verified-no-effect": frozenset(("recovery-blocked",)),
}
EVALUATIONS = frozenset(("pass", "fail", "uncertain"))
SOURCE = latch.FAILURE_REASON
IDENTITY = requests.CID


class Blocked(RuntimeError):
    """Fail closed; never retry a write or infer a lost response."""


class _SlotTaken(Exception):
    pass


def _cid(value):
    if not requests._matches(value, requests.CID):
        raise ValueError("invalid-correlation")
    return value


def prefix(correlation_id):
    return PREFIX + _cid(correlation_id) + "/"


def claim_key(correlation_id):
    return prefix(correlation_id) + "claim.json"


def event_key(correlation_id, ordinal):
    if type(ordinal) is not int or not 0 < ordinal < 10**8:
        raise ValueError("invalid-ordinal")
    return prefix(correlation_id) + "events/%08d.json" % ordinal


def evidence_key(correlation_id, sha256):
    if not requests._matches(sha256, requests.CID):
        raise ValueError("invalid-evidence-digest")
    return prefix(correlation_id) + "evidence/" + sha256 + ".json"


def manifest_key(correlation_id):
    return prefix(correlation_id) + "manifest.json"


def _pinned_key(key):
    """Only this dossier's own claim/event/evidence/manifest keys are readable."""
    if (not isinstance(key, str) or not 0 < len(key) <= 512
            or not key.startswith(PREFIX) or ".." in key.split("/")
            or any(not 33 <= ord(c) <= 126 for c in key)):
        raise ValueError("invalid-recovery-key")
    correlation_id, _, tail = key[len(PREFIX):].partition("/")
    _cid(correlation_id)
    if key in (claim_key(correlation_id), manifest_key(correlation_id)):
        return key
    parts = tail.split("/")
    if len(parts) == 2 and parts[0] == "evidence" and parts[1].endswith(".json"):
        if evidence_key(correlation_id, parts[1][:-5]) == key:
            return key
    if (len(parts) == 2 and parts[0] == "events" and parts[1].endswith(".json")
            and len(parts[1]) == 13 and parts[1][:-5].isdigit()):
        if event_key(correlation_id, int(parts[1][:-5])) == key:
            return key
    raise ValueError("invalid-recovery-key")


def _time(value):
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            raise ValueError("invalid-time")
        return value.astimezone(dt.timezone.utc).isoformat()
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError("invalid-time")
    try:
        stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        raise ValueError("invalid-time") from None
    if stamp.tzinfo is None:
        raise ValueError("invalid-time")
    return stamp.astimezone(dt.timezone.utc).isoformat()


def _raw(row):
    return requests._canonical(row)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


# --- claim -----------------------------------------------------------------

def build_claim(latch_claim, *, exclusion_epoch, reason, now):
    """Pin the exact live latch claim into the first dossier record."""
    if type(latch_claim) is not dict or set(latch_claim) != {"row", "etag", "version_id"}:
        raise ValueError("invalid-claim")
    row = latch._validate(latch_claim["row"])
    if (row["phase"] not in ("command-recorded", "reconciliation-required")
            or not requests._matches(row["command_id"], latch.COMMAND)):
        raise ValueError("invalid-claim-phase")
    version = latch._version(latch_claim["version_id"])
    if not requests._matches(latch_claim["etag"], latch.ETAG):
        raise ValueError("invalid-claim")
    if type(exclusion_epoch) is not int or not 0 < exclusion_epoch < 10**16:
        raise ValueError("invalid-epoch")
    if not requests._matches(reason, REASON):
        raise ValueError("invalid-reason")
    return validate_claim({
        "schema": CLAIM_SCHEMA, "correlation_id": row["correlation_id"],
        "old_generation": row["generation"], "old_phase": row["phase"],
        "old_command_id": row["command_id"], "latch_version_id": version,
        "latch_etag": latch_claim["etag"],
        "latch_sha256": _sha(_raw(row)), "exclusion_epoch": exclusion_epoch,
        "reason": reason, "created_at": _time(now), "execution_authorized": False})


def validate_claim(row):
    if (type(row) is not dict or set(row) != CLAIM_FIELDS
            or row.get("schema") != CLAIM_SCHEMA
            or row.get("execution_authorized") is not False
            or not requests._matches(row.get("correlation_id"), requests.CID)
            or not requests._positive(row.get("old_generation"))
            or row.get("old_phase") not in ("command-recorded",
                                            "reconciliation-required")
            or not requests._matches(row.get("old_command_id"), latch.COMMAND)
            or not requests._matches(row.get("latch_etag"), latch.ETAG)
            or not requests._matches(row.get("latch_sha256"), requests.CID)
            or type(row.get("exclusion_epoch")) is not int
            or not 0 < row.get("exclusion_epoch", 0) < 10**16
            or not requests._matches(row.get("reason"), REASON)):
        raise ValueError("invalid-claim")
    latch._version(row.get("latch_version_id"))
    if _time(row.get("created_at")) != row.get("created_at"):
        raise ValueError("invalid-claim")
    return row


# --- events ----------------------------------------------------------------

def build_event(*, claim, previous, state, reason, detail, evidence, now,
                epoch=None, manifest_sha256=None, approval_sha256=None,
                closeout_sha256=None):
    """Chain the next event to the last confirmed one (or to the claim).

    ``previous`` is the pinned predecessor:
    ``{"ordinal", "version_id", "sha256", "state"}``; for the first event it
    is the written claim with ordinal 0 and state ``None``.

    Supplying any coordinator field writes the v2 event (closed extension);
    omitting all of them keeps the v1 bytes for existing callers.
    """
    claim = validate_claim(claim)
    if type(previous) is not dict or set(previous) != {
            "ordinal", "version_id", "sha256", "state"}:
        raise ValueError("invalid-event-chain")
    if (type(previous["ordinal"]) is not int or previous["ordinal"] < 0
            or not requests._matches(previous["sha256"], requests.CID)):
        raise ValueError("invalid-event-chain")
    previous_version = latch._version(previous["version_id"])
    ordinal = previous["ordinal"] + 1
    if state not in STATES:
        raise ValueError("invalid-state")
    if previous["ordinal"] == 0:
        if state not in ("recovery-claimed", "recovery-blocked"):
            raise ValueError("invalid-state-transition")
    elif previous["state"] not in STATES or state not in TRANSITIONS[previous["state"]]:
        raise ValueError("invalid-state-transition")
    if not requests._matches(reason, REASON):
        raise ValueError("invalid-reason")
    if detail is not None and not requests._matches(detail, REASON):
        raise ValueError("invalid-detail")
    if (type(evidence) not in (list, tuple) or len(evidence) > MAX_EVENT_EVIDENCE
            or not all(requests._matches(item, requests.CID) for item in evidence)
            or len(set(evidence)) != len(evidence)):
        raise ValueError("invalid-evidence")
    return validate_event({
        "schema": EVENT_SCHEMA, "correlation_id": claim["correlation_id"],
        "ordinal": ordinal, "previous_ordinal": previous["ordinal"],
        "previous_version_id": previous_version,
        "previous_sha256": previous["sha256"],
        "state": state, "reason": reason, "detail": detail,
        "evidence": sorted(evidence), "created_at": _time(now),
        "execution_authorized": False})


def build_coordinator_event(*, claim, previous, state, reason, detail, evidence,
                            now, epoch, manifest_sha256=None,
                            approval_sha256=None, closeout_sha256=None):
    """Explicit v2 event carrying the epoch and the granted operation."""
    if type(epoch) is not int or not 0 < epoch < 10**16:
        raise ValueError("invalid-epoch")
    base = build_event(claim=claim, previous=previous, state=state, reason=reason,
                       detail=detail, evidence=evidence, now=now)
    return validate_event(dict(
        base, schema=EVENT_SCHEMA_V2, epoch=epoch, grant=GRANTS[state],
        manifest_sha256=manifest_sha256, approval_sha256=approval_sha256,
        closeout_sha256=closeout_sha256))


def validate_event(row):
    if (type(row) is not dict
            or row.get("schema") not in (EVENT_SCHEMA, EVENT_SCHEMA_V2)
            or set(row) != (EVENT_FIELDS if row.get("schema") == EVENT_SCHEMA
                            else EVENT_FIELDS_V2)
            or row.get("execution_authorized") is not False
            or not requests._matches(row.get("correlation_id"), requests.CID)
            or type(row.get("ordinal")) is not int or not 0 < row.get("ordinal", 0) < 10**8
            or row.get("previous_ordinal") != row.get("ordinal") - 1
            or not requests._matches(row.get("previous_sha256"), requests.CID)
            or row.get("state") not in STATES
            or not requests._matches(row.get("reason"), REASON)
            or (row.get("detail") is not None
                and not requests._matches(row.get("detail"), REASON))
            or type(row.get("evidence")) is not list
            or row.get("evidence") != sorted(set(row.get("evidence") or []))
            or not all(requests._matches(item, requests.CID)
                       for item in row.get("evidence") or [])):
        raise ValueError("invalid-event")
    if row["schema"] == EVENT_SCHEMA_V2:
        if (type(row.get("epoch")) is not int or not 0 < row["epoch"] < 10**16
                or row.get("grant") != GRANTS[row["state"]]):
            raise ValueError("invalid-event")
        for key in ("manifest_sha256", "approval_sha256", "closeout_sha256"):
            if row.get(key) is not None and not requests._matches(row[key], requests.CID):
                raise ValueError("invalid-event")
        manifest = row.get("manifest_sha256")
        approval = row.get("approval_sha256")
        closeout = row.get("closeout_sha256")
        if row["state"] == "recovery-evidence-verified":
            if manifest is None or approval is not None or closeout is not None:
                raise ValueError("invalid-event")
        elif row["state"] == "released-after-verified-no-effect":
            if manifest is None or approval is None or closeout is None:
                raise ValueError("invalid-event")
        elif any(value is not None for value in (manifest, approval, closeout)):
            raise ValueError("invalid-event")
    latch._version(row.get("previous_version_id"))
    if _time(row.get("created_at")) != row.get("created_at"):
        raise ValueError("invalid-event")
    return row


# --- evidence blobs and manifest -------------------------------------------

def build_evidence(content):
    """Address an original by the SHA-256 of its exact canonical envelope.

    The envelope carries the SHA-256 and length of the original bytes, so the
    stored object is itself content-addressed and can be verified by a normal
    pinned read.
    """
    if type(content) is not bytes or not 0 < len(content) <= MAX_BYTES:
        raise ValueError("invalid-evidence-content")
    row = {"schema": BLOB_SCHEMA, "sha256": _sha(content),
           "length": len(content),
           "content_b64": base64.b64encode(content).decode("ascii")}
    raw = _raw(row)
    return {"row": row, "raw": raw, "sha256": _sha(raw),
            "content_sha256": row["sha256"], "size": len(raw)}


def parse_evidence(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_BYTES:
        raise ValueError("invalid-evidence")
    row = requests._json(raw)
    if (type(row) is not dict or set(row) != BLOB_FIELDS
            or row.get("schema") != BLOB_SCHEMA
            or not requests._matches(row.get("sha256"), requests.CID)
            or type(row.get("length")) is not int
            or not 0 < row.get("length", 0) <= MAX_BYTES
            or not isinstance(row.get("content_b64"), str)):
        raise ValueError("invalid-evidence")
    try:
        content = base64.b64decode(row["content_b64"], validate=True)
    except (ValueError, TypeError):
        raise ValueError("invalid-evidence") from None
    if len(content) != row["length"] or _sha(content) != row["sha256"]:
        raise ValueError("invalid-evidence")
    if _raw(row) != raw:
        raise ValueError("invalid-evidence")
    return row


def build_manifest(correlation_id, *, epoch, entries, now):
    cid = _cid(correlation_id)
    if type(epoch) is not int or not 0 < epoch < 10**16:
        raise ValueError("invalid-epoch")
    if type(entries) not in (list, tuple) or not 0 < len(entries) <= MAX_MANIFEST_ENTRIES:
        raise ValueError("invalid-manifest")
    rows = []
    for entry in entries:
        if type(entry) is not dict or set(entry) != ENTRY_FIELDS:
            raise ValueError("invalid-manifest-entry")
        key = entry.get("key")
        if (not isinstance(key, str) or not key.startswith(prefix(cid) + "evidence/")
                or len(key) > 512 or ".." in key.split("/")):
            raise ValueError("invalid-manifest-entry")
        if not requests._matches(entry.get("sha256"), requests.CID):
            raise ValueError("invalid-manifest-entry")
        if key != evidence_key(cid, entry["sha256"]):
            raise ValueError("invalid-manifest-entry")
        latch._version(entry.get("version_id"))
        if (type(entry.get("size")) is not int or not 0 < entry.get("size", 0) <= MAX_BYTES
                or not requests._matches(entry.get("source"), SOURCE)
                or not requests._matches(entry.get("identity"), IDENTITY)
                or not requests._matches(entry.get("challenge"), CHALLENGE)
                or entry.get("evaluation") not in EVALUATIONS):
            raise ValueError("invalid-manifest-entry")
        _time(entry.get("captured_at"))
        rows.append({key: entry[key] for key in sorted(ENTRY_FIELDS)})
    rows.sort(key=lambda item: item["key"])
    if len({item["key"] for item in rows}) != len(rows):
        raise ValueError("invalid-manifest")
    return validate_manifest({
        "schema": MANIFEST_SCHEMA, "correlation_id": cid, "epoch": epoch,
        "entries": rows, "created_at": _time(now), "execution_authorized": False})


def validate_manifest(row):
    if (type(row) is not dict or set(row) != MANIFEST_FIELDS
            or row.get("schema") != MANIFEST_SCHEMA
            or row.get("execution_authorized") is not False
            or not requests._matches(row.get("correlation_id"), requests.CID)
            or type(row.get("epoch")) is not int or not 0 < row.get("epoch", 0) < 10**16
            or type(row.get("entries")) is not list
            or not 0 < len(row.get("entries") or []) <= MAX_MANIFEST_ENTRIES):
        raise ValueError("invalid-manifest")
    if _time(row.get("created_at")) != row.get("created_at"):
        raise ValueError("invalid-manifest")
    keys = [entry.get("key") if type(entry) is dict else None
            for entry in row["entries"]]
    if keys != sorted(keys) or len(set(keys)) != len(keys):
        raise ValueError("invalid-manifest")
    cid = row["correlation_id"]
    for entry in row["entries"]:
        if type(entry) is not dict or set(entry) != ENTRY_FIELDS:
            raise ValueError("invalid-manifest-entry")
        if (not isinstance(entry.get("key"), str)
                or entry["key"] != evidence_key(cid, entry.get("sha256"))):
            raise ValueError("invalid-manifest-entry")
        latch._version(entry.get("version_id"))
        if (type(entry.get("size")) is not int or not 0 < entry.get("size", 0) <= MAX_BYTES
                or not requests._matches(entry.get("source"), SOURCE)
                or not requests._matches(entry.get("identity"), IDENTITY)
                or not requests._matches(entry.get("challenge"), CHALLENGE)
                or entry.get("evaluation") not in EVALUATIONS
                or _time(entry.get("captured_at")) != entry.get("captured_at")):
            raise ValueError("invalid-manifest-entry")
    return row


# --- pure no-effect decision ----------------------------------------------

LATCH_FIELDS = frozenset((
    "generation", "phase", "correlation_id", "command_id", "etag_pinned",
    "generation_current", "clock_regressed"))
SSM_FIELDS = frozenset((
    "readable", "status", "response_code", "command_id", "instance_id",
    "document", "document_version", "plugin", "sha"))
SSM_INSTANCE = re.compile(r"(?:mi-[0-9a-f]{17}|i-(?:[0-9a-f]{8}|[0-9a-f]{17}))")
SSM_DOCUMENT = re.compile(r"[a-zA-Z0-9_.-]{3,128}")
HOST_FIELDS = frozenset((
    "state", "baseline_candidates", "baseline_admission_version_id",
    "baseline_admission_sha256", "baseline_sha", "baseline_node",
    "staging_count", "staging_verified",
    "current_target", "baseline_current_target", "policy_sha256",
    "baseline_policy_sha256", "journal_state", "journal_target",
    "baseline_journal_state", "baseline_journal_target", "receipt_present",
    "closeout_present"))
EVIDENCE_FIELDS = frozenset((
    "schema", "latch", "ssm", "host", "ledger", "receipt_absence_proven",
    "closeout_absence_proven", "authorization"))
SSM_ACTIVE = {"pending": "pending", "in-progress": "in-progress",
              "delayed": "delayed", "cancelling": "cancelling"}
SSM_STATUS = frozenset(tuple(SSM_ACTIVE) + (
    "success", "failed", "timedout", "cancelled", "unknown"))
JOURNAL_STATE = frozenset((
    "absent", "succeeded", "switching", "verifying", "reconciliation-required",
    "rolled-back"))
# A journal in any of these states can never be a baseline and never proves
# absence of a host transaction, even when it equals the baseline byte-wise.
JOURNAL_BLOCKING = frozenset(("switching", "verifying", "reconciliation-required"))
MAX_BASELINES = 16
REASONS = {
    "no-effect-verified": frozenset((None,)),
    "recovery-active": frozenset(SSM_ACTIVE.values()),
    "recovery-unavailable": frozenset((
        "ssm-read-failed", "host-timeout", "host-unreadable", "receipt-read-failed",
        "closeout-read-failed", "ledger-read-failed")),
    "recovery-uncertain": frozenset((
        "baseline-missing", "release-present", "release-partial",
        "release-ambiguous", "current-changed", "policy-changed",
        "journal-transaction", "receipt-present", "ssm-terminal-uncertain")),
    "recovery-conflict": frozenset((
        "ssm-success", "ssm-identity-mismatch", "command-id-mismatch",
        "closeout-present", "ledger-success", "two-baselines", "alert-active")),
    "recovery-stale": frozenset((
        "latch-etag-changed", "generation-not-current", "clock-regressed")),
    "recovery-invalid": frozenset(("evidence-invalid", "record-invalid")),
    "recovery-unauthorized": frozenset((
        "authorization-missing", "authorization-mismatch")),
}
DECISION_FIELDS = frozenset((
    "schema", "decision", "reason", "detail", "evidence_sha256",
    "execution_authorized"))


def _closed(value, fields, name):
    if type(value) is not dict or set(value) != fields:
        raise ValueError(name)
    return value


def _check_string(value, name, maximum=200):
    if not isinstance(value, str) or not 0 < len(value) <= maximum:
        raise ValueError(name)
    return value


def _validate_evidence(evidence):
    _closed(evidence, EVIDENCE_FIELDS, "evidence-invalid")
    if evidence.get("schema") != EVIDENCE_SCHEMA:
        raise ValueError("evidence-invalid")
    row = evidence
    latch_row = _closed(row["latch"], LATCH_FIELDS, "evidence-invalid")
    if (not requests._positive(latch_row["generation"])
            or latch_row["phase"] not in latch.NEXT
            or not requests._matches(latch_row["correlation_id"], requests.CID)
            or not requests._matches(latch_row["command_id"], latch.COMMAND)
            or not all(type(latch_row[k]) is bool for k in
                       ("etag_pinned", "generation_current", "clock_regressed"))):
        raise ValueError("evidence-invalid")
    ssm = _closed(row["ssm"], SSM_FIELDS, "evidence-invalid")
    if (type(ssm["readable"]) is not bool or ssm["status"] not in SSM_STATUS
            or (ssm["response_code"] is not None
                and type(ssm["response_code"]) is not int)
            or not requests._matches(ssm["command_id"], latch.COMMAND)
            or not requests._matches(ssm["instance_id"], SSM_INSTANCE)
            or not requests._matches(ssm["document"], SSM_DOCUMENT)
            or not requests._matches(ssm["sha"], latch.RELEASE_SHA)
            or not isinstance(ssm["document_version"], str)
            or not isinstance(ssm["plugin"], str)):
        raise ValueError("evidence-invalid")
    host = _closed(row["host"], HOST_FIELDS, "evidence-invalid")
    if (host["state"] not in ("observed", "timeout", "unreadable", "unobserved")
            or type(host["baseline_candidates"]) is not list
            or len(host["baseline_candidates"]) > MAX_BASELINES
            or not all(requests._matches(item, requests.CID)
                       for item in host["baseline_candidates"])
            or not requests._matches(host["baseline_admission_sha256"], requests.CID)
            or not requests._matches(host["baseline_sha"], latch.RELEASE_SHA)
            or not _check_string(host["baseline_node"], "evidence-invalid", 64)
            or type(host["staging_count"]) is not int or host["staging_count"] < 0
            or type(host["staging_verified"]) is not bool
            or not _check_string(host["current_target"], "evidence-invalid", 300)
            or not _check_string(host["baseline_current_target"], "evidence-invalid", 300)
            or not _check_string(host["journal_state"], "evidence-invalid", 40)
            or host["journal_state"] not in JOURNAL_STATE
            or not _check_string(host["baseline_journal_state"], "evidence-invalid", 40)
            or host["baseline_journal_state"] not in JOURNAL_STATE
            or host["journal_target"] is not None
            and not _check_string(host["journal_target"], "evidence-invalid", 300)
            or host["baseline_journal_target"] is not None
            and not _check_string(host["baseline_journal_target"], "evidence-invalid", 300)
            or type(host["receipt_present"]) is not bool
            or type(host["closeout_present"]) is not bool):
        raise ValueError("evidence-invalid")
    latch._version(host["baseline_admission_version_id"])
    for key in ("policy_sha256", "baseline_policy_sha256"):
        if host[key] is not None and not requests._matches(host[key], requests.CID):
            raise ValueError("evidence-invalid")
    if row["ledger"] not in ("none", "success", "unreadable"):
        raise ValueError("evidence-invalid")
    if (type(row["receipt_absence_proven"]) is not bool
            or type(row["closeout_absence_proven"]) is not bool
            or row["authorization"] not in ("approved", "missing", "mismatch")):
        raise ValueError("evidence-invalid")
    return row


def _decision(decision, reason, detail, evidence_sha256):
    row = {"schema": DECISION_SCHEMA, "decision": decision, "reason": reason,
           "detail": detail, "evidence_sha256": evidence_sha256,
           "execution_authorized": False}
    return validate_decision(row)


def validate_decision(row):
    if (type(row) is not dict or set(row) != DECISION_FIELDS
            or row.get("schema") != DECISION_SCHEMA
            or row.get("execution_authorized") is not False
            or row.get("decision") not in ("release-verified-no-effect", "block")
            or not requests._matches(row.get("evidence_sha256"), requests.CID)
            or row.get("reason") not in REASONS
            or row.get("detail") not in REASONS.get(row.get("reason"), ())):
        raise ValueError("record-invalid")
    if row["decision"] == "release-verified-no-effect":
        if row["reason"] != "no-effect-verified" or row["detail"] is not None:
            raise ValueError("record-invalid")
    elif row["reason"] == "no-effect-verified":
        raise ValueError("record-invalid")
    return row


def evaluate(evidence):
    """Pure fail-closed decision over already collected, closed evidence.

    This never talks to AWS, never writes and never authorizes execution.
    Missing, malformed or contradictory facts block; no fact is ever chosen
    in preference to another and no elapsed time opens anything.
    """
    try:
        row = _validate_evidence(evidence)
    except (ValueError, TypeError, KeyError, RecursionError):
        return _decision("block", "recovery-invalid", "evidence-invalid", "0" * 64)
    try:
        digest = _sha(_raw(row))
    except (ValueError, TypeError, RecursionError):
        # Oversized or non-serializable evidence is a block, never an exception.
        return _decision("block", "recovery-invalid", "evidence-invalid", "0" * 64)
    latch_row, ssm, host = row["latch"], row["ssm"], row["host"]
    if latch_row["clock_regressed"]:
        return _decision("block", "recovery-stale", "clock-regressed", digest)
    if not latch_row["etag_pinned"]:
        return _decision("block", "recovery-stale", "latch-etag-changed", digest)
    if not latch_row["generation_current"]:
        return _decision("block", "recovery-stale", "generation-not-current", digest)
    if latch_row["phase"] not in ("command-recorded", "reconciliation-required"):
        return _decision("block", "recovery-stale", "generation-not-current", digest)
    if not ssm["readable"] or ssm["status"] == "unknown":
        return _decision("block", "recovery-unavailable", "ssm-read-failed", digest)
    if ssm["status"] in SSM_ACTIVE:
        return _decision("block", "recovery-active", SSM_ACTIVE[ssm["status"]], digest)
    if ssm["status"] == "success" or ssm["response_code"] == 0:
        return _decision("block", "recovery-conflict", "ssm-success", digest)
    if (ssm["command_id"] != latch_row["command_id"]
            or ssm["instance_id"] != ledger.PROD_NODE
            or ssm["document"] != ledger.PROD_DOCUMENT
            or ssm["document_version"] != "2"
            or ssm["plugin"] != "installProdRelease"):
        return _decision("block", "recovery-conflict", "ssm-identity-mismatch", digest)
    if ssm["status"] not in ("failed", "timedout", "cancelled"):
        return _decision("block", "recovery-unavailable", "ssm-read-failed", digest)
    if ssm["status"] != "failed" or ssm["response_code"] != 2:
        return _decision("block", "recovery-uncertain", "ssm-terminal-uncertain", digest)
    if host["state"] == "timeout":
        return _decision("block", "recovery-unavailable", "host-timeout", digest)
    if host["state"] != "observed":
        return _decision("block", "recovery-unavailable", "host-unreadable", digest)
    baselines = set(host["baseline_candidates"])
    if not baselines:
        return _decision("block", "recovery-uncertain", "baseline-missing", digest)
    if len(baselines) > 1:
        return _decision("block", "recovery-conflict", "two-baselines", digest)
    if (host["baseline_node"] != ssm["instance_id"]
            or host["baseline_sha"] != ssm["sha"]):
        # The baseline must be the pre-send admission of this exact release
        # and node, not merely a well-formed digest.
        return _decision("block", "recovery-uncertain", "baseline-missing", digest)
    if host["staging_count"] == 1 and host["staging_verified"]:
        return _decision("block", "recovery-uncertain", "release-present", digest)
    if host["staging_count"] == 1:
        return _decision("block", "recovery-uncertain", "release-partial", digest)
    if host["staging_count"] > 1:
        return _decision("block", "recovery-uncertain", "release-ambiguous", digest)
    if host["current_target"] != host["baseline_current_target"]:
        return _decision("block", "recovery-uncertain", "current-changed", digest)
    if (host["policy_sha256"] is None or host["baseline_policy_sha256"] is None
            or host["policy_sha256"] != host["baseline_policy_sha256"]):
        return _decision("block", "recovery-uncertain", "policy-changed", digest)
    if (host["journal_state"] in JOURNAL_BLOCKING
            or host["baseline_journal_state"] in JOURNAL_BLOCKING):
        return _decision("block", "recovery-uncertain", "journal-transaction", digest)
    if ((host["journal_state"], host["journal_target"])
            != (host["baseline_journal_state"], host["baseline_journal_target"])):
        return _decision("block", "recovery-uncertain", "journal-transaction", digest)
    if host["receipt_present"]:
        return _decision("block", "recovery-uncertain", "receipt-present", digest)
    if host["closeout_present"]:
        return _decision("block", "recovery-conflict", "closeout-present", digest)
    if row["ledger"] == "success":
        return _decision("block", "recovery-conflict", "ledger-success", digest)
    if row["ledger"] != "none":
        return _decision("block", "recovery-unavailable", "ledger-read-failed", digest)
    if not row["receipt_absence_proven"]:
        return _decision("block", "recovery-unavailable", "receipt-read-failed", digest)
    if not row["closeout_absence_proven"]:
        return _decision("block", "recovery-unavailable", "closeout-read-failed", digest)
    if row["authorization"] != "approved":
        return _decision("block", "recovery-unauthorized",
                         "authorization-" + row["authorization"], digest)
    return _decision("release-verified-no-effect", "no-effect-verified", None, digest)


# --- create-only dossier writes -------------------------------------------

def claim_pins(claim):
    raw = _raw(validate_claim(claim))
    return {"sha256": _sha(raw), "raw": raw}


class RecoveryDossier:
    """Verified create-only writes and pinned reads for one dossier.

    The injected client must be the restricted closeout session for this
    exact case. Nothing here lists the bucket, deletes, retries or takes a
    claim automatically; a lost response always blocks the caller.
    """

    def __init__(self, client):
        self.client = client

    def read_pinned(self, key, *, version_id, sha256):
        # _pinned_key subsumes the prefix/length/".." checks and additionally
        # restricts reads to this dossier's own claim/event/evidence/manifest
        # keys for one validated correlation id.
        key = _pinned_key(key)
        version = latch._version(version_id)
        if not requests._matches(sha256, requests.CID):
            raise ValueError("invalid-evidence-digest")
        body = None
        try:
            obj = self.client.get_object(
                Bucket=requests.BUCKET, Key=key, VersionId=version,
                ExpectedBucketOwner=requests.ACCOUNT, ChecksumMode="ENABLED")
            body = obj["Body"]
            size = obj.get("ContentLength")
            if (obj.get("VersionId") != version or obj.get("DeleteMarker") is True
                    or obj.get("ContentType") != "application/json"
                    or obj.get("ServerSideEncryption") != "AES256"
                    or type(size) is not int or not 0 < size <= MAX_BYTES):
                raise ValueError("invalid-object")
            raw = body.read(MAX_BYTES + 1)
            if (type(raw) is not bytes or len(raw) != size
                    or obj.get("ChecksumSHA256") != requests._checksum(raw)
                    or _sha(raw) != sha256):
                raise ValueError("invalid-object")
            return {"raw": raw, "version_id": version, "sha256": sha256}
        except Exception:
            raise Blocked("recovery-pin-unverified") from None
        finally:
            if body is not None:
                body.close()

    def _create(self, key, raw):
        checksum = requests._checksum(raw)
        try:
            written = self.client.put_object(
                Bucket=requests.BUCKET, Key=key, Body=raw,
                ExpectedBucketOwner=requests.ACCOUNT,
                ContentType="application/json", ServerSideEncryption="AES256",
                ChecksumAlgorithm="SHA256", ChecksumSHA256=checksum,
                IfNoneMatch="*")
        except Exception as exc:
            if requests._error_code(exc) == "PreconditionFailed":
                raise _SlotTaken() from None
            raise Blocked("recovery-write-reconciliation-required") from None
        version = latch._version(written.get("VersionId")) if type(written) is dict else None
        if (version is None or written.get("ChecksumSHA256") != checksum
                or written.get("ServerSideEncryption") != "AES256"):
            raise Blocked("recovery-write-reconciliation-required")
        return {"version_id": version, "sha256": _sha(raw), "raw": raw}

    def _read_slot_after_denied(self, key):
        """Prove absence or read the sole version after a bodiless 403.

        Without ``ListBucket``, S3 answers a GET of a missing key with
        ``AccessDenied`` instead of ``NoSuchKey``. The bounded listing below
        (exact-prefix echo, ``MaxKeys=1``, not truncated, no common prefixes,
        no tombstone) is the only absence proof accepted here: an empty
        listing returns ``None``, a single version is read back pinned by
        ``VersionId`` with checksum/size verification, and anything else
        (truncation, tombstone, more than one version, a suffix key) blocks.
        """
        body = None
        try:
            result = self.client.list_object_versions(
                Bucket=requests.BUCKET, Prefix=key, MaxKeys=1,
                ExpectedBucketOwner=requests.ACCOUNT)
            versions = result.get("Versions", []) if type(result) is dict else None
            markers = result.get("DeleteMarkers", []) if type(result) is dict else None
            common = result.get("CommonPrefixes", []) if type(result) is dict else None
            if (type(result) is not dict or result.get("IsTruncated") is not False
                    or result.get("Prefix") != key
                    or type(versions) is not list or type(markers) is not list
                    or type(common) is not list or markers or common
                    or result.get("NextKeyMarker")
                    or result.get("NextVersionIdMarker")):
                raise ValueError("absence-unverified")
            if not versions:
                return None
            if len(versions) != 1:
                raise ValueError("absence-unverified")
            entry = versions[0]
            if (type(entry) is not dict or entry.get("Key") != key
                    or entry.get("DeleteMarker") is True
                    or entry.get("IsDeleteMarker") is True):
                raise ValueError("absence-unverified")
            listed_size = entry.get("Size")
            if listed_size is not None and type(listed_size) is not int:
                raise ValueError("absence-unverified")
            version = latch._version(entry.get("VersionId"))
            obj = self.client.get_object(
                Bucket=requests.BUCKET, Key=key, VersionId=version,
                ExpectedBucketOwner=requests.ACCOUNT, ChecksumMode="ENABLED")
            body = obj["Body"]
            size = obj.get("ContentLength")
            if (obj.get("VersionId") != version or obj.get("DeleteMarker") is True
                    or obj.get("ContentType") != "application/json"
                    or obj.get("ServerSideEncryption") != "AES256"
                    or type(size) is not int or not 0 < size <= MAX_BYTES
                    or (listed_size is not None and listed_size != size)):
                raise ValueError("invalid-object")
            raw = body.read(MAX_BYTES + 1)
            if (type(raw) is not bytes or len(raw) != size
                    or obj.get("ChecksumSHA256") != requests._checksum(raw)):
                raise ValueError("invalid-object")
            return {"version_id": version, "sha256": _sha(raw), "raw": raw}
        except Blocked:
            raise
        except Exception:
            raise Blocked("recovery-slot-unverified") from None
        finally:
            if body is not None:
                body.close()

    def read_slot(self, key):
        """Read the unique current version of an existing create-only slot.

        Resume-only: the content is never authority by itself; the caller
        must verify it against a pinned chain root. ``None`` is returned only
        for an explicit ``NoSuchKey`` or a bounded empty version listing
        after a bodiless ``AccessDenied``; every other failure blocks.
        """
        body = None
        try:
            obj = self.client.get_object(
                Bucket=requests.BUCKET, Key=key,
                ExpectedBucketOwner=requests.ACCOUNT, ChecksumMode="ENABLED")
            body = obj["Body"]
            size = obj.get("ContentLength")
            version = latch._version(obj.get("VersionId"))
            if (obj.get("ContentType") != "application/json"
                    or obj.get("ServerSideEncryption") != "AES256"
                    or obj.get("DeleteMarker") is True
                    or type(size) is not int or not 0 < size <= MAX_BYTES):
                raise ValueError("invalid-object")
            raw = body.read(MAX_BYTES + 1)
            if (type(raw) is not bytes or len(raw) != size
                    or obj.get("ChecksumSHA256") != requests._checksum(raw)):
                raise ValueError("invalid-object")
            return {"version_id": version, "sha256": _sha(raw), "raw": raw}
        except Exception as exc:
            if body is None and requests._error_code(exc) == "NoSuchKey":
                return None
            if body is None and requests._error_code(exc) == "AccessDenied":
                return self._read_slot_after_denied(key)
            raise Blocked("recovery-slot-unverified") from None
        finally:
            if body is not None:
                body.close()

    def _current(self, key):
        """Dedupe-only read of a slot that already existed; never authority."""
        current = self.read_slot(key)
        if current is None:
            raise Blocked("recovery-slot-unverified")
        return current

    def read_evidence(self, correlation_id, sha256):
        """Read a content-addressed evidence envelope by its envelope digest."""
        cid = _cid(correlation_id)
        if not requests._matches(sha256, requests.CID):
            raise ValueError("invalid-evidence-digest")
        slot = self.read_slot(evidence_key(cid, sha256))
        if slot is None or slot["sha256"] != sha256:
            raise Blocked("recovery-evidence-unavailable")
        row = parse_evidence(slot["raw"])
        return {"version_id": slot["version_id"], "sha256": sha256,
                "row": row, "content_sha256": row["sha256"]}

    def create_claim(self, claim):
        row = validate_claim(claim)
        key = claim_key(row["correlation_id"])
        raw = _raw(row)
        try:
            return self._create(key, raw)
        except _SlotTaken:
            current = self._current(key)
            if current["raw"] == raw:
                return current
            raise Blocked("recovery-claim-conflict") from None

    def append_event(self, claim, event, *, claim_version_id):
        claim = validate_claim(claim)
        row = validate_event(event)
        if row["correlation_id"] != claim["correlation_id"]:
            raise ValueError("invalid-event-chain")
        if row["previous_ordinal"] == 0:
            # The first event must pin the exact written claim: the local
            # claim digest and the caller-supplied written version must match
            # the pinned predecessor, and the stored claim bytes read back by
            # version/digest must be exactly this claim -- not merely a digest
            # or version supplied beside it.
            if (claim_pins(claim)["sha256"] != row["previous_sha256"]
                    or latch._version(claim_version_id) != row["previous_version_id"]):
                raise Blocked("recovery-event-chain-unverified")
            try:
                pinned = self.read_pinned(
                    claim_key(claim["correlation_id"]),
                    version_id=row["previous_version_id"],
                    sha256=row["previous_sha256"])
            except Blocked:
                raise Blocked("recovery-event-chain-unverified") from None
            if pinned["raw"] != _raw(claim):
                raise Blocked("recovery-event-chain-unverified")
            previous_state = None
        else:
            pinned = self.read_pinned(
                event_key(claim["correlation_id"], row["previous_ordinal"]),
                version_id=row["previous_version_id"],
                sha256=row["previous_sha256"])
            previous = validate_event(requests._json(pinned["raw"]))
            if previous["ordinal"] != row["previous_ordinal"]:
                raise Blocked("recovery-event-chain-unverified")
            previous_state = previous["state"]
        if row["ordinal"] == 1:
            if row["state"] not in ("recovery-claimed", "recovery-blocked"):
                raise ValueError("invalid-state-transition")
        elif row["state"] not in TRANSITIONS[previous_state]:
            raise ValueError("invalid-state-transition")
        key = event_key(row["correlation_id"], row["ordinal"])
        raw = _raw(row)
        try:
            return self._create(key, raw)
        except _SlotTaken:
            current = self._current(key)
            if current["raw"] == raw:
                return current
            raise Blocked("recovery-event-conflict") from None

    def put_evidence(self, correlation_id, content):
        cid = _cid(correlation_id)
        blob = build_evidence(content)
        key = evidence_key(cid, blob["sha256"])
        try:
            written = self._create(key, blob["raw"])
        except _SlotTaken:
            current = self._current(key)
            if current["raw"] != blob["raw"]:
                raise Blocked("recovery-evidence-conflict") from None
            written = current
        return {"key": key, "version_id": written["version_id"],
                "sha256": blob["sha256"], "size": blob["size"]}

    def put_manifest(self, manifest):
        row = validate_manifest(manifest)
        key = manifest_key(row["correlation_id"])
        raw = _raw(row)
        try:
            return self._create(key, raw)
        except _SlotTaken:
            current = self._current(key)
            if current["raw"] == raw:
                return current
            raise Blocked("recovery-manifest-conflict") from None

    def verify_manifest(self, manifest):
        row = validate_manifest(manifest)
        for entry in row["entries"]:
            pinned = self.read_pinned(entry["key"], version_id=entry["version_id"],
                                      sha256=entry["sha256"])
            if len(pinned["raw"]) != entry["size"]:
                raise Blocked("recovery-manifest-mismatch")
            parse_evidence(pinned["raw"])
        return {"entries": len(row["entries"]), "epoch": row["epoch"],
                "manifest_sha256": _sha(_raw(row))}
