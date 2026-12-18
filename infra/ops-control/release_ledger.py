"""BCO-12m: durable release ledger for Bakata Control.

Append-only JSON lines with a closed state machine. The ledger is the
persistent history and audit trail of deploy requests; it never contains
tokens, credentials or free text. The reviewed deploy adapter is its only
writer (fixed S3 key below); the browser can never write it.
"""
import datetime as dt
import hashlib
import json
import re

SCHEMA = "bakata-control-release-ledger-entry-v1"
STORAGE_KEY = "observability/releases/ledger.jsonl"
TARGETS = ("production", "qa")
STATES = ("requested", "validated", "blocked", "dispatched", "running",
          "verifying", "succeeded", "failed", "rolled-back")
TRANSITIONS = {
    "requested": ("validated", "blocked"),
    "validated": ("dispatched", "blocked"),
    "blocked": ("validated",),
    "dispatched": ("running", "failed"),
    "running": ("verifying", "failed"),
    "verifying": ("succeeded", "failed"),
    "succeeded": ("rolled-back",),
    "failed": ("rolled-back",),
    "rolled-back": (),
}
SHA = re.compile(r"[a-f0-9]{40}")
CID = re.compile(r"[a-f0-9]{64}")
NOTE = re.compile(r"[a-z0-9-]{0,40}")
MAX_ENTRIES = 10000
MAX_LINE = 4096
REQUIRED = ("schema", "correlation_id", "sha", "target", "state", "verified", "created")
# Optional succeeded-verified closeout evidence. All-or-nothing: a row that
# carries any of these fields must carry every one, and only a verified
# success may carry them. Legacy rows without them remain valid.
CLOSEOUT_EVIDENCE = ("generation", "command_id", "receipt_version",
                     "receipt_sha256", "admission_sha256", "closed_at", "outcome")
CLOSEOUT_OUTCOME = "succeeded-verified"
# Host-pull closeout evidence: same all-or-nothing rule, but the identity of
# the release is the Host operation, never an SSM ``command_id``. A row cannot
# mix the two shapes.
PULL_CLOSEOUT_EVIDENCE = ("generation", "operation_id", "transport",
                          "receipt_version", "receipt_sha256",
                          "admission_sha256", "evidence_sha256", "closed_at",
                          "outcome")
PULL_TRANSPORT = "host-pull"


def closeout_evidence_keys(entry):
    """The evidence field set a closeout row of this shape must carry."""
    pull = type(entry) is dict and ("operation_id" in entry or "transport" in entry)
    return PULL_CLOSEOUT_EVIDENCE if pull else CLOSEOUT_EVIDENCE


def _positive(value):
    return type(value) is int and value > 0


def validate(entry):
    if type(entry) is not dict or entry.get("schema") != SCHEMA:
        raise ValueError("invalid-entry")
    sha, cid = entry.get("sha"), entry.get("correlation_id")
    if (not isinstance(sha, str) or not SHA.fullmatch(sha)
            or not isinstance(cid, str) or not CID.fullmatch(cid)):
        raise ValueError("invalid-entry")
    if entry.get("target") not in TARGETS or entry.get("state") not in STATES:
        raise ValueError("invalid-entry")
    if type(entry.get("verified")) is not bool or (entry["verified"] and entry["state"] != "succeeded"):
        raise ValueError("invalid-entry")
    if not isinstance(entry.get("created"), str) or not entry["created"]:
        raise ValueError("invalid-entry")
    clean = {key: entry[key] for key in REQUIRED}
    evidence_keys = closeout_evidence_keys(entry)
    if (set(entry) - set(REQUIRED) - set(evidence_keys)
            - {"run_id", "run_attempt", "artifact_id", "rollback_of", "note"}):
        raise ValueError("invalid-entry")
    for key in ("run_id", "run_attempt", "artifact_id"):
        if key in entry:
            if not _positive(entry[key]):
                raise ValueError("invalid-entry")
            clean[key] = entry[key]
    if "rollback_of" in entry:
        if not isinstance(entry["rollback_of"], str) or not SHA.fullmatch(entry["rollback_of"]):
            raise ValueError("invalid-entry")
        clean["rollback_of"] = entry["rollback_of"]
    if "note" in entry:
        if not isinstance(entry["note"], str) or not NOTE.fullmatch(entry["note"]):
            raise ValueError("invalid-entry")
        clean["note"] = entry["note"]
    evidence = [key for key in evidence_keys if key in entry]
    if evidence:
        if set(evidence) != set(evidence_keys):
            raise ValueError("invalid-entry")
        if entry["state"] != "succeeded" or entry["verified"] is not True:
            raise ValueError("invalid-entry")
        version = entry["receipt_version"]
        try:
            canonical_created = _utc_stamp(entry["closed_at"]).isoformat()
        except ValueError:
            raise ValueError("invalid-entry") from None
        if evidence_keys is PULL_CLOSEOUT_EVIDENCE:
            if (entry["transport"] != PULL_TRANSPORT
                    or not _hex(entry["operation_id"], CID)
                    or not _hex(entry["evidence_sha256"], CID)):
                raise ValueError("invalid-entry")
        elif not _hex(entry["command_id"], COMMAND_ID):
            raise ValueError("invalid-entry")
        if (not _positive(entry["generation"])
                or not isinstance(version, str) or not 0 < len(version) <= 1024
                or version == "null"
                or any(not 33 <= ord(char) <= 126 for char in version)
                or not _hex(entry["receipt_sha256"], CID)
                or not _hex(entry["admission_sha256"], CID)
                or entry["outcome"] != CLOSEOUT_OUTCOME
                or canonical_created != entry["closed_at"]):
            raise ValueError("invalid-entry")
        clean.update({key: entry[key] for key in evidence_keys})
    return clean


def parse(text):
    if not isinstance(text, str):
        raise ValueError("invalid-ledger")
    rows = []
    for line in text.splitlines():
        if len(line) > MAX_LINE:
            raise ValueError("line-too-large")
        if not line.strip():
            continue
        try:
            rows.append(validate(json.loads(line)))
        except ValueError:
            raise
        except (TypeError, json.JSONDecodeError):
            raise ValueError("invalid-entry")
    if len(rows) > MAX_ENTRIES:
        raise ValueError("too-many-entries")
    return rows


def serialize(entry):
    return json.dumps(validate(entry), sort_keys=True, separators=(",", ":"))


def append(text, entry):
    """Idempotent append with a closed state machine; returns the new text."""
    entry = validate(entry)
    rows = parse(text) if text else []
    history = [row for row in rows if row["correlation_id"] == entry["correlation_id"]]
    if history:
        last = history[-1]
        if last["sha"] != entry["sha"] or last["target"] != entry["target"]:
            raise ValueError("conflicting-request")
        if last == entry:
            return text
        if last["state"] == entry["state"] or entry["state"] not in TRANSITIONS[last["state"]]:
            raise ValueError("invalid-transition")
    elif entry["state"] != "requested":
        raise ValueError("request-must-start")
    prefix = text if (not text or text.endswith("\n")) else text + "\n"
    return prefix + serialize(entry) + "\n"


def closeout_entry(*, sha, correlation_id, generation, command_id,
                   receipt_version, receipt_sha256, admission_sha256,
                   closed_at, outcome=CLOSEOUT_OUTCOME):
    """Build the single verified-success ledger row for an admitted closeout.

    The caller obtains every value from the latch closeout admission (which
    itself verified the pinned receipt); this builder only closes the
    schema, so partial or unverified evidence can never become a row.
    """
    if isinstance(closed_at, dt.datetime):
        if closed_at.tzinfo is None:
            raise ValueError("invalid-entry")
        closed_at = closed_at.astimezone(dt.timezone.utc).isoformat()
    return validate({
        "schema": SCHEMA, "correlation_id": correlation_id, "sha": sha,
        "target": "production", "state": "succeeded", "verified": True,
        "created": closed_at, "generation": generation,
        "command_id": command_id, "receipt_version": receipt_version,
        "receipt_sha256": receipt_sha256,
        "admission_sha256": admission_sha256, "closed_at": closed_at,
        "outcome": outcome})


def pull_closeout_entry(*, sha, correlation_id, generation, operation_id,
                        receipt_version, receipt_sha256, admission_sha256,
                        evidence_sha256, closed_at, outcome=CLOSEOUT_OUTCOME):
    """Verified-success ledger row for an admitted host-pull closeout.

    No ``command_id`` exists and none is accepted: the identity is the Host
    ``operation_id``. ``admission_sha256`` is the digest of the stored
    create-only pull closeout record, so the row is derived, not asserted;
    ``evidence_sha256`` is the digest of the independently attested evidence the
    closeout required.
    """
    if isinstance(closed_at, dt.datetime):
        if closed_at.tzinfo is None:
            raise ValueError("invalid-entry")
        closed_at = closed_at.astimezone(dt.timezone.utc).isoformat()
    return validate({
        "schema": SCHEMA, "correlation_id": correlation_id, "sha": sha,
        "target": "production", "state": "succeeded", "verified": True,
        "created": closed_at, "generation": generation,
        "operation_id": operation_id, "transport": PULL_TRANSPORT,
        "receipt_version": receipt_version, "receipt_sha256": receipt_sha256,
        "admission_sha256": admission_sha256,
        "evidence_sha256": evidence_sha256, "closed_at": closed_at,
        "outcome": outcome})


def append_closeout(text, entry):
    """Append one verified closeout projection; idempotent, fail closed.

    Dedupe key is (correlation_id, admission_sha256): an identical row is a
    no-op, the same admission under different evidence (or a different
    admission for the same correlation) is a conflict, never a second row.
    Unlike ``append`` this is not a state-machine transition: the latch
    admission already required the command-recorded phase and the exact
    pinned receipt, so the row may be the first stored for its correlation.
    """
    entry = validate(entry)
    if set(closeout_evidence_keys(entry)) - set(entry):
        raise ValueError("closeout-evidence-required")
    rows = parse(text) if text else []
    for row in rows:
        if row["correlation_id"] == entry["correlation_id"]:
            if row["sha"] != entry["sha"] or row["target"] != entry["target"]:
                raise ValueError("conflicting-request")
            if "admission_sha256" in row:
                if row == entry:
                    return text
                raise ValueError("conflicting-closeout")
        elif row.get("admission_sha256") == entry["admission_sha256"]:
            raise ValueError("conflicting-closeout")
    if len(rows) >= MAX_ENTRIES:
        raise ValueError("too-many-entries")
    prefix = text if (not text or text.endswith("\n")) else text + "\n"
    return prefix + serialize(entry) + "\n"


def latest(rows, target):
    if target not in TARGETS:
        raise ValueError("unsupported-release-target")
    found = [row for row in rows or [] if type(row) is dict and row.get("target") == target]
    return found[-1] if found else None


def state(rows, correlation_id):
    found = [row for row in rows or [] if type(row) is dict and row.get("correlation_id") == correlation_id]
    return found[-1]["state"] if found else None


def rollback_target(rows, target, current_sha):
    """Most recent independently verified success for the same target."""
    if target not in TARGETS:
        raise ValueError("unsupported-release-target")
    for row in reversed(list(rows or [])):
        if (type(row) is dict and row.get("target") == target and row.get("state") == "succeeded"
                and row.get("verified") is True and isinstance(row.get("sha"), str)
                and SHA.fullmatch(row["sha"]) and row["sha"] != current_sha):
            return row["sha"]
    return None


def summary(rows):
    counts = dict.fromkeys(STATES, 0)
    for row in rows or []:
        if type(row) is dict and row.get("state") in counts:
            counts[row["state"]] += 1
    targets = {}
    for target in TARGETS:
        last = latest(rows, target)
        targets[target] = None if last is None else {"sha": last["sha"], "state": last["state"],
                                                    "verified": last["verified"]}
    return {"entries": len(rows or []), "counts": counts, "targets": targets}


# BCO production evidence admission. This is a pure contract, not an
# authenticated evidence transport or authority to append a success.
PROD_RECEIPT_SCHEMA = "bakata-control-prod-receipt-v1"
# Must match scripts/bakata_ops_targets.py ("production"); a test enforces it.
PROD_NODE = "mi-00a0a0f9c8820db5c"
PROD_DOCUMENT = "Bakata-Prod-Deploy"
PROD_CHECKS = frozenset(("runtime_inventory", "wordpress", "woocommerce",
                         "mariadb", "bakata_core", "proxy", "security"))
COMMAND_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
PROD_BINDING = frozenset(("sha", "correlation_id", "target", "ci_run",
                          "ci_attempt", "artifact_id", "github_digest",
                          "runtime_digest", "run_id", "run_attempt",
                          "command_id", "managed_node", "document", "document_version"))
PROD_FIELDS = PROD_BINDING | {"schema", "state", "observed_at",
    "backup_receipt_sha256", "restore_receipt_sha256", "previous_runtime_digest",
    "observed_runtime_digest", "checks", "commercial_recovery_verified"}


def _hex(value, regex):
    return isinstance(value, str) and regex.fullmatch(value) is not None


def _utc_stamp(value):
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError("invalid-receipt-time")
    try:
        stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("invalid-receipt-time") from None
    if stamp.tzinfo is None:
        raise ValueError("invalid-receipt-time")
    return stamp.astimezone(dt.timezone.utc)


def match_production_receipt(receipt, expected, *, started_at, now):
    """Check evidence against an independently authenticated request context.

    The caller must obtain expected from the durable request and trusted run,
    command and runtime-manifest records; receipt from a restricted host
    evidence channel. This function does not authenticate either source,
    verify the referenced backup/restore receipts or append to the ledger.
    """
    if (type(receipt) is not dict or set(receipt) != PROD_FIELDS
            or receipt.get("schema") != PROD_RECEIPT_SCHEMA
            or type(expected) is not dict or set(expected) != PROD_BINDING):
        raise ValueError("invalid-production-receipt")
    for key in ("ci_run", "ci_attempt", "artifact_id", "run_id", "run_attempt"):
        if not _positive(receipt[key]) or not _positive(expected[key]):
            raise ValueError("invalid-receipt-reference")
    if any(type(receipt[k]) is not type(expected[k]) or receipt[k] != expected[k]
           for k in PROD_BINDING):
        raise ValueError("receipt-binding-mismatch")
    if (receipt["target"] != "production" or receipt["managed_node"] != PROD_NODE
            or receipt["document"] != PROD_DOCUMENT or receipt["document_version"] not in ("1", "2")
            or not _hex(receipt["sha"], SHA)
            or not _hex(receipt["correlation_id"], CID)
            or not _hex(receipt["command_id"], COMMAND_ID)
            or not _hex(receipt["github_digest"], re.compile(r"sha256:[0-9a-f]{64}"))):
        raise ValueError("invalid-receipt-reference")
    identity = {key: receipt[key] for key in
                ("sha", "target", "ci_run", "ci_attempt", "artifact_id")}
    correlation = hashlib.sha256(json.dumps(identity, sort_keys=True,
                          separators=(",", ":")).encode()).hexdigest()
    if correlation != receipt["correlation_id"]:
        raise ValueError("receipt-correlation-mismatch")
    for key in ("runtime_digest", "observed_runtime_digest",
                "previous_runtime_digest", "backup_receipt_sha256", "restore_receipt_sha256"):
        if not _hex(receipt[key], CID):
            raise ValueError("invalid-receipt-digest")
    if receipt["observed_runtime_digest"] != receipt["runtime_digest"]:
        raise ValueError("receipt-runtime-mismatch")
    if (receipt["state"] != "succeeded"
            or receipt["commercial_recovery_verified"] is not False
            or type(receipt["checks"]) is not dict
            or set(receipt["checks"]) != PROD_CHECKS
            or any(value != "pass" for value in receipt["checks"].values())):
        raise ValueError("receipt-success-unverified")
    started, observed, current = map(_utc_stamp, (started_at, receipt["observed_at"], now))
    if not started <= observed <= current:
        raise ValueError("receipt-time-outside-request")
    # Exact matching only. No claim of provenance or deployment success.
    canonical = json.dumps(receipt, sort_keys=True, separators=(",", ":"))
    return {"contract_matched": True, "deployment_verified": False,
            "receipt_sha256": hashlib.sha256(canonical.encode()).hexdigest(),
            "correlation_id": correlation, "sha": receipt["sha"],
            "target": "production", "state": "verifying"}


# Host-pull production receipt (v2). The Host Agent receipt is not the v1
# Control receipt: it carries no SSM identity and Control must never invent
# one. ``PROD_SSM_FIELDS`` is the exact set only a verified Control dispatch
# record can establish; the v2 receipt excludes it by construction and a test
# enforces the disjointness. Pin names are the canonical Control names after
# the single Host->Control adapter (release_receipt_admission.host_pins).
PROD_RECEIPT_SCHEMA_V2 = "bakata-control-prod-receipt-v2"
HOST_TRANSPORT = "host-pull"
PROD_SSM_FIELDS = frozenset(("command_id", "managed_node", "document",
                            "document_version"))
PROD_BINDING_V2 = frozenset((
    "sha", "correlation_id", "target", "ci_run", "ci_attempt",
    "publisher_run", "publisher_attempt", "artifact_id", "github_digest",
    "host_id", "host_epoch", "sequence", "approval_version_id",
    "approval_sha256"))
PROD_FIELDS_V2 = PROD_BINDING_V2 | frozenset((
    "schema", "state", "transport", "operation_id", "runtime_digest",
    "slot_version_id", "slot_sha256", "claim_version_id", "claim_sha256",
    "composite_digest", "composite_version", "composite_bytes",
    "migration_policy_digest", "executor_package_digest", "observed_at",
    "deployment_verified", "execution_authorized",
    "commercial_recovery_verified"))
HOST_ID = re.compile(r"[a-z0-9][a-z0-9-]{2,63}")
OPAQUE_VERSION = re.compile(r"[\x21-\x7e]{1,1024}")


def _host_version(value):
    if (not isinstance(value, str) or OPAQUE_VERSION.fullmatch(value) is None
            or value == "null"):
        raise ValueError("invalid-receipt-version")
    return value


def match_host_pull_receipt(receipt, expected, *, started_at, now):
    """Bind the v2 host-pull receipt to independently authenticated pins.

    Same discipline as :func:`match_production_receipt`, but for the Host-pull
    transport: no ``command_id``/``managed_node``/``document`` exists in the
    receipt, so none is fabricated or defaulted. Even a perfect match stays
    ``verifying`` with ``deployment_verified=False``; a later admission gate
    with independent runtime/backup/restore evidence is the only path to a
    terminal success.
    """
    if (type(receipt) is not dict or set(receipt) != PROD_FIELDS_V2
            or receipt.get("schema") != PROD_RECEIPT_SCHEMA_V2
            or type(expected) is not dict or set(expected) != PROD_BINDING_V2):
        raise ValueError("invalid-host-pull-receipt")
    for key in ("ci_run", "ci_attempt", "publisher_run", "publisher_attempt",
                "artifact_id", "host_epoch", "sequence", "composite_bytes"):
        value = receipt.get(key)
        if type(value) is not int or not 0 < value < 10**16:
            raise ValueError("invalid-receipt-reference")
    if any(type(receipt[k]) is not type(expected[k]) or receipt[k] != expected[k]
           for k in PROD_BINDING_V2):
        raise ValueError("receipt-binding-mismatch")
    if (receipt["target"] != "production"
            or receipt["transport"] != HOST_TRANSPORT
            or receipt["state"] != "verifying"
            or receipt["deployment_verified"] is not False
            or receipt["execution_authorized"] is not False
            or receipt["commercial_recovery_verified"] is not False):
        raise ValueError("host-pull-receipt-not-verifying")
    if (not _hex(receipt["sha"], SHA)
            or not _hex(receipt["correlation_id"], CID)
            or not _hex(receipt["operation_id"], CID)
            or not _hex(receipt["runtime_digest"], CID)
            or not _hex(receipt["composite_digest"], CID)
            or not _hex(receipt["migration_policy_digest"], CID)
            or not _hex(receipt["executor_package_digest"], CID)
            or not _hex(receipt["approval_sha256"], CID)
            or not _hex(receipt["github_digest"], re.compile(r"sha256:[0-9a-f]{64}"))
            or not _hex(receipt["slot_sha256"], CID)
            or not _hex(receipt["claim_sha256"], CID)
            or not _hex(receipt["host_id"], HOST_ID)):
        raise ValueError("invalid-receipt-reference")
    for key in ("slot_version_id", "claim_version_id", "approval_version_id",
                "composite_version"):
        _host_version(receipt[key])
    identity = {key: receipt[key] for key in
                ("sha", "target", "ci_run", "ci_attempt", "artifact_id")}
    correlation = hashlib.sha256(json.dumps(identity, sort_keys=True,
                              separators=(",", ":")).encode()).hexdigest()
    if correlation != receipt["correlation_id"]:
        raise ValueError("receipt-correlation-mismatch")
    started, observed, current = map(_utc_stamp, (started_at, receipt["observed_at"], now))
    if not started <= observed <= current:
        raise ValueError("receipt-time-outside-request")
    canonical = json.dumps(receipt, sort_keys=True, separators=(",", ":"))
    return {"contract_matched": True, "deployment_verified": False,
            "receipt_sha256": hashlib.sha256(canonical.encode()).hexdigest(),
            "correlation_id": correlation, "sha": receipt["sha"],
            "target": "production", "transport": HOST_TRANSPORT,
            "state": "verifying"}
