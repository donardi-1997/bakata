"""BCO-12m: durable release ledger for Bakata Control.

Append-only JSON lines with a closed state machine. The ledger is the
persistent history and audit trail of deploy requests; it never contains
tokens, credentials or free text. The reviewed deploy adapter is its only
writer (fixed S3 key below); the browser can never write it.
"""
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
    if set(entry) - set(REQUIRED) - {"run_id", "run_attempt", "artifact_id", "rollback_of", "note"}:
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
