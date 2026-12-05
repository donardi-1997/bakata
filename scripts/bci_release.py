#!/usr/bin/env python3
"""Offline promotion evidence contract. Never grants deployment authority."""
from datetime import datetime, timedelta, timezone
import json
import re
from pathlib import Path
import sys

REPO = "donardi-1997/bakata"
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
MAX_AGE = timedelta(hours=24)
REQUIRED = ("ci", "qa", "backup", "approval")
MAX_BYTES = 65536


def time_value(value):
    if not isinstance(value, str):
        raise ValueError("invalid timestamp")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.utcoffset() is None:
        raise ValueError("timestamp must include timezone")
    return dt.astimezone(timezone.utc)


def validate(record, now):
    """Validate shape/consistency only; inputs are NOT authenticated."""
    if not isinstance(record, dict) or set(record) != {
        "repository", "candidate_sha", "current_production_sha", "target", "evidence"
    }:
        raise ValueError("invalid record shape")
    if record["repository"] != REPO or record["target"] != "production":
        raise ValueError("unexpected repository or target")
    candidate, previous = record["candidate_sha"], record["current_production_sha"]
    if any(not isinstance(s, str) or not SHA.fullmatch(s) for s in (candidate, previous)):
        raise ValueError("invalid SHA")
    if candidate == previous:
        raise ValueError("candidate already deployed")
    evidence = record["evidence"]
    if not isinstance(evidence, dict) or set(evidence) != set(REQUIRED):
        raise ValueError("missing or unexpected evidence")
    if now.utcoffset() is None:
        raise ValueError("invalid reference clock")
    stamps = {}
    ids = set()
    for kind in REQUIRED:
        row = evidence[kind]
        if not isinstance(row, dict) or set(row) != {"id", "sha", "status", "at", "environment", "digest"}:
            raise ValueError("invalid evidence shape")
        eid = row["id"]
        if not isinstance(eid, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", eid) or eid in ids:
            raise ValueError("invalid or duplicate evidence ID")
        ids.add(eid)
        if row["sha"] != (previous if kind == "backup" else candidate):
            raise ValueError("evidence SHA mismatch")
        if row["status"] != "success":
            raise ValueError("evidence not successful")
        if row["environment"] != {"ci":"ci","qa":"qa","backup":"production","approval":"production"}[kind]:
            raise ValueError("evidence environment mismatch")
        if not isinstance(row["digest"], str) or not DIGEST.fullmatch(row["digest"]):
            raise ValueError("invalid evidence digest")
        stamp = time_value(row["at"])
        if stamp > now or now - stamp > MAX_AGE:
            raise ValueError("stale or future evidence")
        stamps[kind] = stamp
    if stamps["ci"] > stamps["qa"] or stamps["qa"] > stamps["approval"] or stamps["backup"] > stamps["approval"]:
        raise ValueError("evidence ordering invalid")
    return {"candidate_sha": candidate, "rollback_reference": previous,
            "evidence_shape": "valid", "decision": "NO-GO",
            "reason": "offline evidence is unauthenticated; no deployment authority"}


def main():
    if len(sys.argv) != 2:
        print("usage: bci_release.py evidence.json", file=sys.stderr)
        return 2
    try:
        with Path(sys.argv[1]).open("rb") as source:
            raw = source.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("evidence too large")
        result = validate(json.loads(raw), datetime.now(timezone.utc))
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        print("BCI release rejected: " + str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    # A structurally valid proposal is still NO-GO. Never usable as a deploy gate.
    return 3


if __name__ == "__main__":
    sys.exit(main())
