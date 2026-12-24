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
import release_dual_approval as dual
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
# Extraordinary events add the typed reservation pin and, once the successor
# admission exists, its pin. v1/v2 bytes are unchanged and remain readable.
EVENT_SCHEMA_V3 = "bakata-control-dispatch-recovery-event-v3"
EVENT_FIELDS_V3 = EVENT_FIELDS_V2 | frozenset((
    "reservation_sha256", "admission_version_id", "admission_sha256"))
GRANTS = {
    "recovery-claimed": "none",
    "recovery-fenced": "none",
    "recovery-evidence-verified": "none",
    "released-after-verified-no-effect": "successor-reservation",
    "recovery-blocked": "none",
    # Extraordinary Gen15 -> Gen16 succession. The insufficient-evidence
    # closeout alone grants nothing; only the typed reservation event grants
    # the single successor CAS, and the attempt event consumes it.
    "extraordinary-evidence-verified": "none",
    "released-after-insufficient-evidence": "none",
    "extraordinary-reservation-committed": "extraordinary-successor-reservation",
    "extraordinary-reserve-attempted": "none",
    "extraordinary-reserved": "none",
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
    "released-after-verified-no-effect", "recovery-blocked",
    "extraordinary-evidence-verified", "released-after-insufficient-evidence",
    "extraordinary-reservation-committed", "extraordinary-reserve-attempted",
    "extraordinary-reserved"))
EXTRAORDINARY_STATES = frozenset((
    "extraordinary-evidence-verified", "released-after-insufficient-evidence",
    "extraordinary-reservation-committed", "extraordinary-reserve-attempted",
    "extraordinary-reserved"))
TRANSITIONS = {
    "recovery-claimed": frozenset(("recovery-fenced", "recovery-blocked")),
    "recovery-fenced": frozenset((
        "recovery-evidence-verified", "extraordinary-evidence-verified",
        "recovery-blocked")),
    "recovery-evidence-verified": frozenset((
        "released-after-verified-no-effect", "recovery-blocked")),
    # A blocked case may resume only with a full new verification, a new
    # challenge and a new approval; it can never jump straight to a release.
    "recovery-blocked": frozenset(("recovery-fenced",)),
    "released-after-verified-no-effect": frozenset(("recovery-blocked",)),
    "extraordinary-evidence-verified": frozenset((
        "released-after-insufficient-evidence", "recovery-blocked")),
    "released-after-insufficient-evidence": frozenset((
        "extraordinary-reservation-committed", "recovery-blocked")),
    "extraordinary-reservation-committed": frozenset((
        "extraordinary-reserve-attempted", "recovery-blocked")),
    "extraordinary-reserve-attempted": frozenset((
        "extraordinary-reserved", "recovery-blocked")),
    "extraordinary-reserved": frozenset(("recovery-blocked",)),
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


def extra_manifest_key(correlation_id, sha256):
    """Content-addressed extraordinary manifest; never the PNE manifest."""
    if not requests._matches(sha256, requests.CID):
        raise ValueError("invalid-manifest-digest")
    return prefix(correlation_id) + "manifests/" + sha256 + ".json"


def extraordinary_reservation_key(correlation_id):
    return prefix(correlation_id) + "extraordinary-reservation.json"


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
    if len(parts) == 2 and parts[0] == "manifests" and parts[1].endswith(".json"):
        if extra_manifest_key(correlation_id, parts[1][:-5]) == key:
            return key
    if key == extraordinary_reservation_key(correlation_id):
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


def build_extraordinary_event(*, claim, previous, state, reason, detail,
                              evidence, now, epoch, manifest_sha256=None,
                              approval_sha256=None, closeout_sha256=None,
                              reservation_sha256=None,
                              admission_version_id=None, admission_sha256=None):
    """Explicit v3 event for the extraordinary chain (see validate_event)."""
    if type(epoch) is not int or not 0 < epoch < 10**16:
        raise ValueError("invalid-epoch")
    if state not in EXTRAORDINARY_STATES:
        raise ValueError("invalid-state")
    base = build_event(claim=claim, previous=previous, state=state,
                       reason=reason, detail=detail, evidence=evidence, now=now)
    return validate_event(dict(
        base, schema=EVENT_SCHEMA_V3, epoch=epoch, grant=GRANTS[state],
        manifest_sha256=manifest_sha256, approval_sha256=approval_sha256,
        closeout_sha256=closeout_sha256,
        reservation_sha256=reservation_sha256,
        admission_version_id=admission_version_id,
        admission_sha256=admission_sha256))


def validate_event(row):
    if (type(row) is not dict
            or row.get("schema") not in (EVENT_SCHEMA, EVENT_SCHEMA_V2,
                                         EVENT_SCHEMA_V3)
            or set(row) != (EVENT_FIELDS if row.get("schema") == EVENT_SCHEMA
                            else EVENT_FIELDS_V2
                            if row.get("schema") == EVENT_SCHEMA_V2
                            else EVENT_FIELDS_V3)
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
    if row["schema"] in (EVENT_SCHEMA_V2, EVENT_SCHEMA_V3):
        if (type(row.get("epoch")) is not int or not 0 < row["epoch"] < 10**16
                or row.get("grant") != GRANTS[row["state"]]):
            raise ValueError("invalid-event")
        for key in ("manifest_sha256", "approval_sha256", "closeout_sha256",
                    "reservation_sha256", "admission_sha256"):
            if key in row and row.get(key) is not None \
                    and not requests._matches(row[key], requests.CID):
                raise ValueError("invalid-event")
        manifest = row.get("manifest_sha256")
        approval = row.get("approval_sha256")
        closeout = row.get("closeout_sha256")
        if row["schema"] == EVENT_SCHEMA_V3:
            reservation = row.get("reservation_sha256")
            admission_sha = row.get("admission_sha256")
            admission_version = row.get("admission_version_id")
            if admission_version is not None:
                latch._version(admission_version)
            if (admission_version is None) != (admission_sha is None):
                raise ValueError("invalid-event")
            state = row["state"]
            if state == "extraordinary-evidence-verified":
                if (manifest is None or approval is not None
                        or closeout is not None or reservation is not None
                        or admission_sha is not None):
                    raise ValueError("invalid-event")
            elif state == "released-after-insufficient-evidence":
                if (manifest is None or approval is None or closeout is None
                        or reservation is not None or admission_sha is not None):
                    raise ValueError("invalid-event")
            elif state == "extraordinary-reservation-committed":
                if (manifest is None or approval is None or closeout is None
                        or reservation is None or admission_sha is not None):
                    raise ValueError("invalid-event")
            elif state in ("extraordinary-reserve-attempted",
                           "extraordinary-reserved"):
                if (manifest is None or approval is None or closeout is None
                        or reservation is None or admission_sha is None):
                    raise ValueError("invalid-event")
            elif state == "recovery-blocked":
                if any(value is not None for value in (
                        manifest, approval, closeout, reservation,
                        admission_sha)):
                    raise ValueError("invalid-event")
            else:
                raise ValueError("invalid-event")
        elif row["state"] == "recovery-evidence-verified":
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


# --- extraordinary manifests ----------------------------------------------
# Content-addressed typed manifests (cut / revalidation). They never reuse
# the PNE ``manifest.json`` slot: the filename is the manifest digest.

EXTRA_MANIFEST_SCHEMA = "bakata-control-dispatch-recovery-extraordinary-manifest-v1"
EXTRA_MANIFEST_FIELDS = frozenset((
    "schema", "correlation_id", "epoch", "kind", "entries", "created_at",
    "execution_authorized"))
EXTRA_MANIFEST_KINDS = frozenset(("cut", "revalidation"))

# Sources a cut manifest must carry as PASS (current state, Sol §3) and as
# non-PASS baseline dispositions (§1). A revalidation manifest must carry
# STAGING_DELTA_SOURCES as PASS after the separately authorized staging.
CURRENT_SOURCES = frozenset((
    "ssm-terminal-current", "host-identity-current", "host-current-gen14",
    "journal-current", "releases-staging-current", "policy-lock-markers",
    "backup-restore-current", "receipt-absence-versioned",
    "closeout-absence-versioned", "ledger-current"))
BASELINE_SOURCES = frozenset((
    "historical-admission", "historical-preflight", "historical-run-files",
    "historical-host-baseline", "historical-backup-catalog"))
STAGING_DELTA_SOURCES = frozenset((
    "staging-delta", "current-state", "receipt-absence-versioned",
    "closeout-absence-versioned", "ledger-current"))


def _validate_extra_entries(cid, entries):
    if type(entries) is not list or not 0 < len(entries) <= MAX_MANIFEST_ENTRIES:
        raise ValueError("invalid-manifest")
    keys = [entry.get("key") if type(entry) is dict else None for entry in entries]
    if keys != sorted(keys) or len(set(keys)) != len(keys):
        raise ValueError("invalid-manifest")
    for entry in entries:
        if type(entry) is not dict or set(entry) != ENTRY_FIELDS:
            raise ValueError("invalid-manifest-entry")
        if (not isinstance(entry.get("key"), str)
                or entry["key"] != evidence_key(cid, entry.get("sha256"))):
            raise ValueError("invalid-manifest-entry")
        latch._version(entry.get("version_id"))
        if (type(entry.get("size")) is not int
                or not 0 < entry.get("size", 0) <= MAX_BYTES
                or not requests._matches(entry.get("source"), SOURCE)
                or not requests._matches(entry.get("identity"), IDENTITY)
                or not requests._matches(entry.get("challenge"), CHALLENGE)
                or entry.get("evaluation") not in EVALUATIONS
                or _time(entry.get("captured_at")) != entry.get("captured_at")):
            raise ValueError("invalid-manifest-entry")
    return entries


def build_extraordinary_manifest(correlation_id, *, epoch, kind, entries, now):
    cid = _cid(correlation_id)
    if type(epoch) is not int or not 0 < epoch < 10**16:
        raise ValueError("invalid-epoch")
    if kind not in EXTRA_MANIFEST_KINDS:
        raise ValueError("invalid-manifest-kind")
    if type(entries) not in (list, tuple) or not 0 < len(entries) <= MAX_MANIFEST_ENTRIES:
        raise ValueError("invalid-manifest")
    rows = []
    for entry in entries:
        if type(entry) is not dict or set(entry) != ENTRY_FIELDS:
            raise ValueError("invalid-manifest-entry")
        rows.append({key: entry[key] for key in sorted(ENTRY_FIELDS)})
    rows.sort(key=lambda item: item["key"])
    return validate_extraordinary_manifest({
        "schema": EXTRA_MANIFEST_SCHEMA, "correlation_id": cid, "epoch": epoch,
        "kind": kind, "entries": rows, "created_at": _time(now),
        "execution_authorized": False})


def validate_extraordinary_manifest(row):
    if (type(row) is not dict or set(row) != EXTRA_MANIFEST_FIELDS
            or row.get("schema") != EXTRA_MANIFEST_SCHEMA
            or row.get("kind") not in EXTRA_MANIFEST_KINDS
            or row.get("execution_authorized") is not False
            or not requests._matches(row.get("correlation_id"), requests.CID)
            or type(row.get("epoch")) is not int
            or not 0 < row.get("epoch", 0) < 10**16):
        raise ValueError("invalid-manifest")
    if _time(row.get("created_at")) != row.get("created_at"):
        raise ValueError("invalid-manifest")
    _validate_extra_entries(row["correlation_id"], row["entries"])
    return row


# --- baseline-irreconstructible decision ----------------------------------
# The extraordinary path never presents a current snapshot as a historical
# baseline and never rewrites a v1 admission. The verifier's inventory says
# which historical fields are missing and why each source was discarded;
# the owner accepts that closed decision by signing the C15 closeout.

BASELINE_DECISION_SCHEMA = "bakata-control-dispatch-recovery-baseline-decision-v1"
BASELINE_DECISION_FIELDS = frozenset((
    "schema", "correlation_id", "generation", "latch_version_id", "latch_etag",
    "latch_sha256", "decision", "historical_fields_missing",
    "reviewed_sources", "verifier_id", "created_at", "execution_authorized"))
HISTORICAL_FIELDS = frozenset((
    "baseline-current-target", "baseline-journal", "baseline-policy",
    "baseline-staging", "baseline-host-identity", "baseline-backup"))
BASELINE_OUTCOMES = frozenset((
    "missing", "purged", "never-captured", "incomplete", "inconsistent"))
REVIEWED_SOURCE_FIELDS = frozenset(("source", "outcome"))


def validate_baseline_decision(row):
    if (type(row) is not dict or set(row) != BASELINE_DECISION_FIELDS
            or row.get("schema") != BASELINE_DECISION_SCHEMA
            or row.get("decision") != "irreconstructible"
            or row.get("execution_authorized") is not False
            or not requests._matches(row.get("correlation_id"), requests.CID)
            or not requests._positive(row.get("generation"))
            or row.get("generation") != 15
            or not requests._matches(row.get("latch_etag"), latch.ETAG)
            or not requests._matches(row.get("latch_sha256"), requests.CID)
            or not requests._matches(row.get("verifier_id"), requests.SUB)):
        raise ValueError("baseline-decision-invalid")
    latch._version(row.get("latch_version_id"))
    missing = row.get("historical_fields_missing")
    if (type(missing) is not list or not missing
            or missing != sorted(set(missing))
            or not set(missing) <= HISTORICAL_FIELDS):
        raise ValueError("baseline-decision-invalid")
    reviewed = row.get("reviewed_sources")
    if (type(reviewed) is not list or not reviewed
            or len(reviewed) > 16):
        raise ValueError("baseline-decision-invalid")
    sources = []
    for entry in reviewed:
        if (type(entry) is not dict or set(entry) != REVIEWED_SOURCE_FIELDS
                or entry.get("source") not in BASELINE_SOURCES
                or entry.get("outcome") not in BASELINE_OUTCOMES):
            raise ValueError("baseline-decision-invalid")
        sources.append(entry["source"])
    if sorted(set(sources)) != sources or set(sources) != BASELINE_SOURCES:
        raise ValueError("baseline-decision-invalid")
    if _time(row.get("created_at")) != row.get("created_at"):
        raise ValueError("baseline-decision-invalid")
    return row


def build_baseline_decision(*, claim, historical_fields_missing,
                            reviewed_sources, verifier_id, now):
    if type(claim) is not dict or set(claim) != {"row", "etag", "version_id"}:
        raise ValueError("invalid-claim")
    row = latch._validate(claim["row"])
    return validate_baseline_decision({
        "schema": BASELINE_DECISION_SCHEMA,
        "correlation_id": row["correlation_id"],
        "generation": row["generation"],
        "latch_version_id": latch._version(claim["version_id"]),
        "latch_etag": claim["etag"],
        "latch_sha256": _sha(_raw(row)),
        "decision": "irreconstructible",
        "historical_fields_missing": sorted(set(historical_fields_missing)),
        "reviewed_sources": [
            {key: entry[key] for key in sorted(REVIEWED_SOURCE_FIELDS)}
            for entry in sorted(reviewed_sources, key=lambda item: item["source"])],
        "verifier_id": verifier_id, "created_at": _time(now),
        "execution_authorized": False})


# --- baseline decision v2 (signable, pinned per-source inventory) ---------
# Canonical schema for new extraordinary decisions. The v1 validator above
# stays readable for legacy blobs, but the extraordinary path (coordinator
# verify_current_state and the insufficient-evidence closeout) requires v2:
# every mandatory historical source carries a pinned dossier evidence blob
# (key/version/digest), its own capture instant and reviewed interval, an
# explicit coverage label and a discard reason. ``created_at`` of the
# decision never substitutes a missing ``captured_at``. A capture later than
# the AWS-side SendCommand instant is admissible only under the explicit
# ``posterior-non-baseline`` coverage label, and every entry remains
# non-PASS: a posterior capture is inventory, never a historical baseline.

BASELINE_DECISION_SCHEMA_V2 = (
    "bakata-control-dispatch-recovery-baseline-decision-v2")
BASELINE_DECISION_FIELDS_V2 = frozenset((
    "schema", "correlation_id", "generation", "latch_version_id", "latch_etag",
    "latch_sha256", "decision", "historical_fields_missing", "source_entries",
    "source_inventory_sha256", "send_command_at", "verifier", "owner_decision",
    "created_at", "execution_authorized"))
BASELINE_SOURCE_ENTRY_FIELDS_V2 = frozenset((
    "source", "outcome", "evidence_key", "version_id", "sha256", "identity",
    "captured_at", "interval_start", "interval_end", "coverage",
    "discard_reason"))
BASELINE_COVERAGES = frozenset((
    "complete", "partial", "none", "posterior-non-baseline"))
BASELINE_VERIFIER_FIELDS = frozenset((
    "subject", "key_id", "fingerprint", "signed_at", "signature_b64"))
BASELINE_OWNER_DECISION_FIELDS = frozenset((
    "subject", "decision", "decided_at", "c15_ref"))
BASELINE_C15_REF_FIELDS = frozenset(("key", "version_id", "sha256"))
BASELINE_VERIFIER_PURPOSE = "extraordinary-gen15-baseline-verifier"


def _baseline_time(value):
    try:
        text = _time(value)
        stamp = dt.datetime.fromisoformat(text)
    except (ValueError, TypeError, OverflowError):
        raise ValueError("baseline-decision-invalid") from None
    if text != value:
        raise ValueError("baseline-decision-invalid")
    return stamp


def baseline_source_inventory_sha256(source_entries):
    return _sha(_raw(source_entries))


def baseline_verifier_payload_sha256(row):
    """Digest the verifier signs: the decision with its signature blanked."""
    if type(row) is not dict or type(row.get("verifier")) is not dict:
        raise ValueError("baseline-decision-invalid")
    unsigned = dict(row)
    unsigned["verifier"] = dict(row["verifier"], signature_b64="")
    return _sha(_raw(unsigned))


def validate_baseline_decision_v2(row):
    if (type(row) is not dict or set(row) != BASELINE_DECISION_FIELDS_V2
            or row.get("schema") != BASELINE_DECISION_SCHEMA_V2
            or row.get("decision") != "irreconstructible"
            or row.get("execution_authorized") is not False
            or not requests._matches(row.get("correlation_id"), requests.CID)
            or not requests._positive(row.get("generation"))
            or row.get("generation") != 15
            or not requests._matches(row.get("latch_etag"), latch.ETAG)
            or not requests._matches(row.get("latch_sha256"), requests.CID)):
        raise ValueError("baseline-decision-invalid")
    latch._version(row.get("latch_version_id"))
    send_at = _baseline_time(row.get("send_command_at"))
    if _baseline_time(row.get("created_at")) < send_at:
        # A review decision cannot precede the send it inventories, and its
        # own created_at is never a substitute for an entry captured_at.
        raise ValueError("baseline-decision-invalid")
    missing = row.get("historical_fields_missing")
    if (type(missing) is not list or not missing
            or missing != sorted(set(missing))
            or not set(missing) <= HISTORICAL_FIELDS):
        raise ValueError("baseline-decision-invalid")
    entries = row.get("source_entries")
    if type(entries) is not list or len(entries) != len(BASELINE_SOURCES):
        raise ValueError("baseline-decision-invalid")
    cid = row["correlation_id"]
    sources = []
    for entry in entries:
        if (type(entry) is not dict
                or set(entry) != BASELINE_SOURCE_ENTRY_FIELDS_V2
                or entry.get("source") not in BASELINE_SOURCES
                or entry.get("outcome") not in BASELINE_OUTCOMES
                or not requests._matches(entry.get("sha256"), requests.CID)
                or not requests._matches(entry.get("identity"), requests.SUB)
                or entry.get("coverage") not in BASELINE_COVERAGES
                or not requests._matches(entry.get("discard_reason"), REASON)):
            raise ValueError("baseline-decision-invalid")
        if entry["evidence_key"] != evidence_key(cid, entry["sha256"]):
            raise ValueError("baseline-decision-invalid")
        latch._version(entry.get("version_id"))
        captured = _baseline_time(entry.get("captured_at"))
        start = _baseline_time(entry.get("interval_start"))
        end = _baseline_time(entry.get("interval_end"))
        if end < start:
            raise ValueError("baseline-decision-invalid")
        if entry["coverage"] == "posterior-non-baseline":
            # Explicit posterior label: inventory captured after the send.
            # It stays non-PASS by the outcome check above.
            if captured < send_at:
                raise ValueError("baseline-decision-invalid")
        elif captured > send_at or end > send_at:
            raise ValueError("baseline-decision-invalid")
        sources.append(entry["source"])
    if sorted(sources) != sources or set(sources) != BASELINE_SOURCES:
        raise ValueError("baseline-decision-invalid")
    if row.get("source_inventory_sha256") != baseline_source_inventory_sha256(entries):
        raise ValueError("baseline-decision-invalid")
    verifier = row.get("verifier")
    if (type(verifier) is not dict or set(verifier) != BASELINE_VERIFIER_FIELDS
            or not requests._matches(verifier.get("subject"), requests.SUB)
            or not requests._matches(verifier.get("key_id"), dual.KEY_ID)
            or not requests._matches(verifier.get("fingerprint"), requests.CID)
            or not isinstance(verifier.get("signature_b64"), str)
            or _baseline_time(verifier.get("signed_at")) < send_at
            or _baseline_time(verifier.get("signed_at"))
            > _baseline_time(row.get("created_at"))):
        raise ValueError("baseline-decision-invalid")
    try:
        signature = base64.b64decode(verifier["signature_b64"], validate=True)
    except (ValueError, TypeError):
        raise ValueError("baseline-decision-invalid") from None
    if (len(signature) != 64
            or base64.b64encode(signature).decode() != verifier["signature_b64"]):
        raise ValueError("baseline-decision-invalid")
    owner = row.get("owner_decision")
    if (type(owner) is not dict or set(owner) != BASELINE_OWNER_DECISION_FIELDS
            or not requests._matches(owner.get("subject"), requests.SUB)
            or owner.get("decision") != "irreconstructible"
            or owner.get("subject") == verifier["subject"]
            or _baseline_time(owner.get("decided_at")) < send_at
            or _baseline_time(owner.get("decided_at"))
            > _baseline_time(row.get("created_at"))):
        raise ValueError("baseline-decision-invalid")
    ref = owner.get("c15_ref")
    expected_key = latch.CLOSEOUT_PREFIX + cid + ".json"
    if (type(ref) is not dict or set(ref) != BASELINE_C15_REF_FIELDS
            or ref.get("key") != expected_key):
        raise ValueError("baseline-decision-invalid")
    if (ref.get("version_id") is None) != (ref.get("sha256") is None):
        # Before C15 exists the ref names its future create-only slot with
        # both pins null; once pinned, both must be present and valid.
        raise ValueError("baseline-decision-invalid")
    if ref.get("sha256") is not None:
        latch._version(ref["version_id"])
        if not requests._matches(ref["sha256"], requests.CID):
            raise ValueError("baseline-decision-invalid")
    return row


def build_baseline_decision_v2(*, claim, historical_fields_missing,
                               source_entries, verifier, owner_decision,
                               send_command_at, now):
    if type(claim) is not dict or set(claim) != {"row", "etag", "version_id"}:
        raise ValueError("invalid-claim")
    row = latch._validate(claim["row"])
    entries = []
    for entry in source_entries or []:
        if type(entry) is not dict or set(entry) != BASELINE_SOURCE_ENTRY_FIELDS_V2:
            raise ValueError("baseline-decision-invalid")
        entries.append({key: entry[key]
                        for key in sorted(BASELINE_SOURCE_ENTRY_FIELDS_V2)})
    entries.sort(key=lambda item: item["source"])
    return validate_baseline_decision_v2({
        "schema": BASELINE_DECISION_SCHEMA_V2,
        "correlation_id": row["correlation_id"],
        "generation": row["generation"],
        "latch_version_id": latch._version(claim["version_id"]),
        "latch_etag": claim["etag"],
        "latch_sha256": _sha(_raw(row)),
        "decision": "irreconstructible",
        "historical_fields_missing": sorted(set(historical_fields_missing)),
        "source_entries": entries,
        "source_inventory_sha256": baseline_source_inventory_sha256(entries),
        "send_command_at": _time(send_command_at),
        "verifier": verifier, "owner_decision": owner_decision,
        "created_at": _time(now), "execution_authorized": False})


def verify_baseline_decision_signature(row, *, pinned_keys, verifier=None,
                                       now=None):
    """Verify the verifier Ed25519 signature pinned outside the dossier."""
    row = validate_baseline_decision_v2(row)
    signed = row["verifier"]
    synthetic = {
        "schema": dual.SCHEMA, "purpose": BASELINE_VERIFIER_PURPOSE,
        "role": "verifier", "signer_id": signed["subject"],
        "key_id": signed["key_id"], "fingerprint": signed["fingerprint"],
        "payload_sha256": baseline_verifier_payload_sha256(row),
        "signature_b64": signed["signature_b64"],
        "signed_at": signed["signed_at"], "execution_authorized": False}
    return dual.verify_one(
        synthetic, role="verifier", purpose=BASELINE_VERIFIER_PURPOSE,
        expected_payload_sha256=synthetic["payload_sha256"],
        pinned_keys=pinned_keys, verifier=verifier, now=now)


# --- current-state evidence (extraordinary, never a baseline) -------------
# Proves only that the state *now*, after fencing and drain at ``t_corte``,
# is admissible and that no earlier operation can still produce an effect.
# It deliberately has no baseline fields: a current snapshot presented as a
# historical baseline fails the closed schema.

CURRENT_EVIDENCE_SCHEMA = "bakata-control-dispatch-recovery-current-evidence-v2"
CURRENT_EVIDENCE_SCHEMA_V1 = "bakata-control-dispatch-recovery-current-evidence-v1"
CURRENT_SSM_FIELDS = frozenset((
    "readable", "status", "response_code", "command_id", "instance_id",
    "document", "document_version", "plugin"))
CURRENT_HOST_FIELDS = frozenset((
    "state", "identity_pinned", "boot_id_sha256", "current_target",
    "expected_current_target", "current_verified", "journal_state",
    "journal_target", "expected_journal_state", "expected_journal_target",
    "journal_verified", "staging_target_count", "staging_verified",
    "policy_sha256", "expected_policy_sha256", "lock_verified",
    "markers_absent", "lease_clear", "backup_verified", "restore_pending",
    "timers_clear", "mounts_verified", "runtime_verified"))
CURRENT_FENCE_FIELDS = frozenset((
    "control_closed", "control_drained", "host_closed", "host_drained"))
# v2 fence summary: the durable fence rows themselves (closed_by, session,
# policy fingerprint, pinned evidence digest), never free booleans. Fields
# may be null in an unproven summary; evaluate_current_state blocks it.
CURRENT_FENCE_DOMAIN_FIELDS = frozenset((
    "closed_by", "session_arn", "policy_fingerprint", "evidence_sha256"))
CURRENT_FENCE_FIELDS_V2 = frozenset(("control", "host"))
# Time anchors are reconciled as separate instants, never collapsed into
# one cut: the latch row's runner-written ``updated_at``, the AWS-side
# SendCommand acceptance instant (CloudTrail/SSM), and the S3 object's
# LastModified. Any of them may be null only in a blocked summary.
CURRENT_TIME_ANCHOR_FIELDS = frozenset((
    "latch_updated_at", "send_command_at", "latch_s3_last_modified_at"))
CURRENT_ABSENCE_FIELDS = frozenset(("present", "proven"))
CURRENT_EVIDENCE_FIELDS = frozenset((
    "schema", "latch", "ssm", "host", "fence", "receipt_absence",
    "closeout_absence", "ledger", "t_corte", "challenge", "time_anchors"))
CURRENT_DECISION_SCHEMA = "bakata-control-dispatch-recovery-current-decision-v1"
CURRENT_DECISION_FIELDS = frozenset((
    "schema", "decision", "reason", "detail", "evidence_sha256",
    "execution_authorized"))
CURRENT_REASONS = {
    "current-state-verified": frozenset((None,)),
    "recovery-active": frozenset((
        "pending", "in-progress", "delayed", "cancelling")),
    "recovery-unavailable": frozenset((
        "ssm-read-failed", "host-timeout", "host-unreadable",
        "receipt-read-failed", "closeout-read-failed", "ledger-read-failed")),
    "recovery-uncertain": frozenset((
        "ssm-terminal-uncertain", "current-changed", "journal-transaction",
        "mounts-mismatch", "runtime-mismatch", "host-identity-mismatch",
        "release-present", "release-partial", "release-ambiguous",
        "policy-changed", "lock-or-marker-unclear", "lease-not-clear",
        "backup-unverified", "restore-pending", "timers-active",
        "fence-incomplete")),
    "recovery-conflict": frozenset((
        "ssm-success", "ssm-identity-mismatch", "receipt-present",
        "closeout-present", "ledger-success")),
    "recovery-stale": frozenset((
        "latch-etag-changed", "generation-not-current", "clock-regressed")),
    "recovery-invalid": frozenset(("evidence-invalid", "record-invalid")),
}


def _validate_current_evidence(evidence):
    _closed(evidence, CURRENT_EVIDENCE_FIELDS, "evidence-invalid")
    if evidence.get("schema") != CURRENT_EVIDENCE_SCHEMA:
        raise ValueError("evidence-invalid")
    latch_row = _closed(evidence["latch"], LATCH_FIELDS, "evidence-invalid")
    if (not requests._positive(latch_row["generation"])
            or latch_row["phase"] not in latch.NEXT
            or not requests._matches(latch_row["correlation_id"], requests.CID)
            or not requests._matches(latch_row["command_id"], latch.COMMAND)
            or not all(type(latch_row[k]) is bool for k in
                       ("etag_pinned", "generation_current", "clock_regressed"))):
        raise ValueError("evidence-invalid")
    ssm = _closed(evidence["ssm"], CURRENT_SSM_FIELDS, "evidence-invalid")
    if (type(ssm["readable"]) is not bool or ssm["status"] not in SSM_STATUS
            or (ssm["response_code"] is not None
                and type(ssm["response_code"]) is not int)
            or not requests._matches(ssm["command_id"], latch.COMMAND)
            or not requests._matches(ssm["instance_id"], SSM_INSTANCE)
            or not requests._matches(ssm["document"], SSM_DOCUMENT)
            or not isinstance(ssm["document_version"], str)
            or not isinstance(ssm["plugin"], str)):
        raise ValueError("evidence-invalid")
    host = _closed(evidence["host"], CURRENT_HOST_FIELDS, "evidence-invalid")
    bool_fields = ("identity_pinned", "current_verified", "journal_verified",
                   "staging_verified", "lock_verified", "markers_absent",
                   "lease_clear", "backup_verified", "restore_pending",
                   "timers_clear", "mounts_verified", "runtime_verified")
    if (host["state"] not in ("observed", "timeout", "unreadable", "unobserved")
            or not all(type(host[k]) is bool for k in bool_fields)
            or not requests._matches(host["boot_id_sha256"], requests.CID)
            or not _check_string(host["current_target"], "evidence-invalid", 300)
            or not _check_string(host["expected_current_target"],
                                 "evidence-invalid", 300)
            or host["journal_state"] not in JOURNAL_STATE
            or host["expected_journal_state"] not in JOURNAL_STATE
            or type(host["staging_target_count"]) is not int
            or host["staging_target_count"] < 0):
        raise ValueError("evidence-invalid")
    for key in ("journal_target", "expected_journal_target"):
        if host[key] is not None and not _check_string(
                host[key], "evidence-invalid", 300):
            raise ValueError("evidence-invalid")
    for key in ("policy_sha256", "expected_policy_sha256"):
        if host[key] is not None and not requests._matches(host[key], requests.CID):
            raise ValueError("evidence-invalid")
    fence = _closed(evidence["fence"], CURRENT_FENCE_FIELDS_V2,
                    "evidence-invalid")
    for domain in ("control", "host"):
        row = _closed(fence[domain], CURRENT_FENCE_DOMAIN_FIELDS,
                      "evidence-invalid")
        if (row["closed_by"] is not None
                and not requests._matches(row["closed_by"], requests.SUB)):
            raise ValueError("evidence-invalid")
        if (row["session_arn"] is not None
                and not isinstance(row["session_arn"], str)):
            raise ValueError("evidence-invalid")
        for key in ("policy_fingerprint", "evidence_sha256"):
            if (row[key] is not None
                    and not requests._matches(row[key], requests.CID)):
                raise ValueError("evidence-invalid")
    anchors = _closed(evidence["time_anchors"], CURRENT_TIME_ANCHOR_FIELDS,
                      "evidence-invalid")
    for key in CURRENT_TIME_ANCHOR_FIELDS:
        if anchors[key] is not None and _time(anchors[key]) != anchors[key]:
            raise ValueError("evidence-invalid")
    for key in ("receipt_absence", "closeout_absence"):
        absence = _closed(evidence[key], CURRENT_ABSENCE_FIELDS,
                          "evidence-invalid")
        if (type(absence["present"]) is not bool
                or type(absence["proven"]) is not bool):
            raise ValueError("evidence-invalid")
    if evidence["ledger"] not in ("gen14-last-success-verified",
                                  "gen15-success-present", "unreadable"):
        raise ValueError("evidence-invalid")
    if _time(evidence.get("t_corte")) != evidence.get("t_corte"):
        raise ValueError("evidence-invalid")
    if not requests._matches(evidence.get("challenge"), requests.CID):
        raise ValueError("evidence-invalid")
    return evidence


def validate_current_decision(row):
    if (type(row) is not dict or set(row) != CURRENT_DECISION_FIELDS
            or row.get("schema") != CURRENT_DECISION_SCHEMA
            or row.get("execution_authorized") is not False
            or row.get("decision") not in ("current-state-verified", "block")
            or not requests._matches(row.get("evidence_sha256"), requests.CID)
            or row.get("reason") not in CURRENT_REASONS
            or row.get("detail") not in CURRENT_REASONS.get(row.get("reason"), ())):
        raise ValueError("record-invalid")
    if row["decision"] == "current-state-verified":
        if row["reason"] != "current-state-verified" or row["detail"] is not None:
            raise ValueError("record-invalid")
    elif row["reason"] == "current-state-verified":
        raise ValueError("record-invalid")
    return row


def _current_decision(decision, reason, detail, evidence_sha256):
    return validate_current_decision({
        "schema": CURRENT_DECISION_SCHEMA, "decision": decision,
        "reason": reason, "detail": detail, "evidence_sha256": evidence_sha256,
        "execution_authorized": False})


def evaluate_current_state(evidence):
    """Pure fail-closed current-state decision; never a no-effect proof."""
    try:
        row = _validate_current_evidence(evidence)
        digest = _sha(_raw(row))
    except (ValueError, TypeError, KeyError, RecursionError):
        return _current_decision("block", "recovery-invalid",
                                 "evidence-invalid", "0" * 64)
    latch_row, ssm, host = row["latch"], row["ssm"], row["host"]
    if latch_row["clock_regressed"]:
        return _current_decision("block", "recovery-stale", "clock-regressed", digest)
    if not latch_row["etag_pinned"]:
        return _current_decision("block", "recovery-stale", "latch-etag-changed", digest)
    if not latch_row["generation_current"]:
        return _current_decision("block", "recovery-stale",
                                 "generation-not-current", digest)
    if latch_row["phase"] != "command-recorded":
        return _current_decision("block", "recovery-stale",
                                 "generation-not-current", digest)
    if not ssm["readable"] or ssm["status"] == "unknown":
        return _current_decision("block", "recovery-unavailable",
                                 "ssm-read-failed", digest)
    if ssm["status"] in SSM_ACTIVE:
        return _current_decision("block", "recovery-active",
                                 SSM_ACTIVE[ssm["status"]], digest)
    if ssm["status"] == "success" or ssm["response_code"] == 0:
        return _current_decision("block", "recovery-conflict", "ssm-success", digest)
    if (ssm["command_id"] != latch_row["command_id"]
            or ssm["instance_id"] != ledger.PROD_NODE
            or ssm["document"] != ledger.PROD_DOCUMENT
            or ssm["document_version"] != "2"
            or ssm["plugin"] != "installProdRelease"):
        return _current_decision("block", "recovery-conflict",
                                 "ssm-identity-mismatch", digest)
    if ssm["status"] not in ("failed", "timedout", "cancelled"):
        return _current_decision("block", "recovery-unavailable",
                                 "ssm-read-failed", digest)
    if ssm["status"] != "failed" or ssm["response_code"] != 2:
        return _current_decision("block", "recovery-uncertain",
                                 "ssm-terminal-uncertain", digest)
    if host["state"] == "timeout":
        return _current_decision("block", "recovery-unavailable", "host-timeout", digest)
    if host["state"] != "observed":
        return _current_decision("block", "recovery-unavailable",
                                 "host-unreadable", digest)
    if not host["identity_pinned"]:
        return _current_decision("block", "recovery-uncertain",
                                 "host-identity-mismatch", digest)
    if not host["mounts_verified"]:
        return _current_decision("block", "recovery-uncertain",
                                 "mounts-mismatch", digest)
    if not host["runtime_verified"]:
        return _current_decision("block", "recovery-uncertain",
                                 "runtime-mismatch", digest)
    if host["staging_target_count"] == 1 and host["staging_verified"]:
        return _current_decision("block", "recovery-uncertain",
                                 "release-present", digest)
    if host["staging_target_count"] == 1:
        return _current_decision("block", "recovery-uncertain",
                                 "release-partial", digest)
    if host["staging_target_count"] > 1:
        return _current_decision("block", "recovery-uncertain",
                                 "release-ambiguous", digest)
    if (host["current_target"] != host["expected_current_target"]
            or not host["current_verified"]):
        return _current_decision("block", "recovery-uncertain",
                                 "current-changed", digest)
    if (host["journal_state"] in JOURNAL_BLOCKING
            or host["expected_journal_state"] in JOURNAL_BLOCKING
            or host["journal_state"] != "succeeded"
            or (host["journal_state"], host["journal_target"])
            != (host["expected_journal_state"], host["expected_journal_target"])
            or not host["journal_verified"]):
        return _current_decision("block", "recovery-uncertain",
                                 "journal-transaction", digest)
    if (host["policy_sha256"] is None or host["expected_policy_sha256"] is None
            or host["policy_sha256"] != host["expected_policy_sha256"]):
        return _current_decision("block", "recovery-uncertain",
                                 "policy-changed", digest)
    if not host["lock_verified"] or not host["markers_absent"]:
        return _current_decision("block", "recovery-uncertain",
                                 "lock-or-marker-unclear", digest)
    if not host["lease_clear"]:
        return _current_decision("block", "recovery-uncertain",
                                 "lease-not-clear", digest)
    if not host["backup_verified"]:
        return _current_decision("block", "recovery-uncertain",
                                 "backup-unverified", digest)
    if host["restore_pending"]:
        return _current_decision("block", "recovery-uncertain",
                                 "restore-pending", digest)
    if not host["timers_clear"]:
        return _current_decision("block", "recovery-uncertain",
                                 "timers-active", digest)
    anchors = row["time_anchors"]
    if (any(anchors[key] is None for key in CURRENT_TIME_ANCHOR_FIELDS)
            or dt.datetime.fromisoformat(row["t_corte"])
            < max(dt.datetime.fromisoformat(anchors[key])
                  for key in CURRENT_TIME_ANCHOR_FIELDS)):
        # The three instants stay separate facts; none of them is the cut.
        # A cut earlier than any anchor cannot cover that source.
        return _current_decision("block", "recovery-stale",
                                 "clock-regressed", digest)
    fence = row["fence"]
    if any(fence[domain][key] is None
           or fence[domain][key] == "0" * 64
           for domain in ("control", "host")
           for key in CURRENT_FENCE_DOMAIN_FIELDS):
        return _current_decision("block", "recovery-uncertain",
                                 "fence-incomplete", digest)
    if row["receipt_absence"]["present"]:
        return _current_decision("block", "recovery-conflict",
                                 "receipt-present", digest)
    if not row["receipt_absence"]["proven"]:
        return _current_decision("block", "recovery-unavailable",
                                 "receipt-read-failed", digest)
    if row["closeout_absence"]["present"]:
        return _current_decision("block", "recovery-conflict",
                                 "closeout-present", digest)
    if not row["closeout_absence"]["proven"]:
        return _current_decision("block", "recovery-unavailable",
                                 "closeout-read-failed", digest)
    if row["ledger"] == "gen15-success-present":
        return _current_decision("block", "recovery-conflict",
                                 "ledger-success", digest)
    if row["ledger"] != "gen14-last-success-verified":
        return _current_decision("block", "recovery-unavailable",
                                 "ledger-read-failed", digest)
    return _current_decision("current-state-verified",
                             "current-state-verified", None, digest)


# --- extraordinary successor reservation ----------------------------------
# One typed, create-only grant bound to one concrete Gen16 plan. It is a
# different object and a different pin from the PNE ``recovery_pin`` and it
# has no TTL: an expired window only prevents use, it never frees anything.

RESERVATION_SCHEMA = "bakata-control-dispatch-recovery-extraordinary-reservation-v1"
RESERVATION_PURPOSE = "extraordinary-gen15-reserve-gen16"
RESERVATION_FIELDS = frozenset((
    "schema", "purpose", "account", "region", "target", "host_name",
    "host_node", "predecessor_generation", "predecessor_correlation_id",
    "predecessor_command_id", "predecessor_latch_version_id",
    "predecessor_latch_etag", "predecessor_latch_sha256",
    "closeout_version_id", "closeout_sha256", "baseline_decision_sha256",
    "cut_manifest_sha256", "current_evidence_sha256",
    "current_decision_sha256", "revalidation_manifest_sha256",
    "exclusion_epoch", "challenge", "window_start", "window_end",
    "successor_correlation_id", "successor_run_id", "successor_run_attempt",
    "successor_nonce", "successor_artifact_id", "predecessor_artifact_id",
    "intake_version_id", "intake_request_sha256", "preflight_sha256",
    "transport", "alerts", "execution_authorized"))
RESERVATION_TRANSPORTS = frozenset(("ssm", "host-pull"))
PROD_HOST_NAME = "bakata-prod-4gb"


def validate_reservation(row):
    if (type(row) is not dict or set(row) != RESERVATION_FIELDS
            or row.get("schema") != RESERVATION_SCHEMA
            or row.get("purpose") != RESERVATION_PURPOSE
            or row.get("account") != requests.ACCOUNT
            or row.get("region") != "us-east-1"
            or row.get("target") != "production"
            or row.get("host_name") != PROD_HOST_NAME
            or row.get("host_node") != ledger.PROD_NODE
            or row.get("predecessor_generation") != 15
            or row.get("successor_run_attempt") != 1
            or row.get("execution_authorized") is not False
            or row.get("alerts") != "none"
            or row.get("transport") not in RESERVATION_TRANSPORTS
            or not requests._positive(row.get("successor_run_id"))
            or not requests._positive(row.get("exclusion_epoch"))
            or not requests._positive(row.get("successor_artifact_id"))
            or not requests._positive(row.get("predecessor_artifact_id"))
            or row.get("successor_artifact_id")
            == row.get("predecessor_artifact_id")
            or row.get("successor_correlation_id")
            == row.get("predecessor_correlation_id")
            or not requests._matches(row.get("predecessor_command_id"),
                                     latch.COMMAND)
            or not requests._matches(row.get("predecessor_latch_etag"),
                                     latch.ETAG)
            or not all(requests._matches(row.get(key), requests.CID) for key in (
                "predecessor_correlation_id", "predecessor_latch_sha256",
                "closeout_sha256", "baseline_decision_sha256",
                "cut_manifest_sha256", "current_evidence_sha256",
                "current_decision_sha256", "revalidation_manifest_sha256",
                "challenge", "successor_correlation_id", "successor_nonce",
                "intake_request_sha256", "preflight_sha256"))):
        raise ValueError("reservation-invalid")
    latch._version(row.get("predecessor_latch_version_id"))
    latch._version(row.get("closeout_version_id"))
    latch._version(row.get("intake_version_id"))
    start = _time(row.get("window_start"))
    end = _time(row.get("window_end"))
    if start != row.get("window_start") or end != row.get("window_end") \
            or dt.datetime.fromisoformat(start) > dt.datetime.fromisoformat(end):
        raise ValueError("reservation-invalid")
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

    def put_extraordinary_manifest(self, manifest):
        """Create-only content-addressed manifest (cut or revalidation)."""
        row = validate_extraordinary_manifest(manifest)
        raw = _raw(row)
        key = extra_manifest_key(row["correlation_id"], _sha(raw))
        try:
            written = self._create(key, raw)
        except _SlotTaken:
            current = self._current(key)
            if current["raw"] == raw:
                written = current
            else:
                raise Blocked("recovery-manifest-conflict") from None
        return {"key": key, "version_id": written["version_id"],
                "sha256": _sha(raw), "raw": raw}

    def read_extraordinary_manifest(self, correlation_id, *, version_id, sha256):
        cid = _cid(correlation_id)
        key = extra_manifest_key(cid, sha256)
        pinned = self.read_pinned(key, version_id=version_id, sha256=sha256)
        row = validate_extraordinary_manifest(requests._json(pinned["raw"]))
        if (_raw(row) != pinned["raw"]
                or _sha(pinned["raw"]) != sha256
                or row["correlation_id"] != cid):
            raise Blocked("recovery-manifest-unverified")
        return row, pinned

    def put_extraordinary_reservation(self, reservation):
        """The single create-only extraordinary reservation slot."""
        row = validate_reservation(reservation)
        key = extraordinary_reservation_key(row["predecessor_correlation_id"])
        raw = _raw(row)
        try:
            written = self._create(key, raw)
        except _SlotTaken:
            current = self._current(key)
            if current["raw"] == raw:
                written = current
            else:
                raise Blocked("recovery-reservation-conflict") from None
        return {"key": key, "version_id": written["version_id"],
                "sha256": _sha(raw), "raw": raw}

    def read_extraordinary_reservation(self, correlation_id, *, version_id,
                                       sha256):
        cid = _cid(correlation_id)
        key = extraordinary_reservation_key(cid)
        pinned = self.read_pinned(key, version_id=version_id, sha256=sha256)
        row = validate_reservation(requests._json(pinned["raw"]))
        if (_raw(row) != pinned["raw"]
                or _sha(pinned["raw"]) != sha256
                or row["predecessor_correlation_id"] != cid):
            raise Blocked("recovery-reservation-unverified")
        return row, pinned
