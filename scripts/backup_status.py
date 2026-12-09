#!/usr/bin/env python3
"""Aggregate backup status for Control Bakatá; read-only over fixed evidence.

Emits only hashes, counts and state. It never reads or prints backup contents,
VersionIds or credentials, and it never publishes, restores or deletes.
Run on the candidate host after a verified publication and restore.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

PIN = "remote-publication-attempt-01.pin.json"
PUBLICATION = "remote-publication-attempt-01.jsonl"
RESTORE = "remote-restore-attempt-01.jsonl"
MAX_FILE = 65536
HASH = re.compile(r"^[0-9a-f]{64}$")
SCHEMA = "bakata-backup-status-v1"


def _read_evidence(path):
    path = Path(path)
    if path.is_symlink():
        raise ValueError("symlink evidence")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_FILE:
            raise ValueError("untrusted evidence")
        if os.name == "posix" and (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077):
            raise ValueError("untrusted evidence owner")
        raw = stream.read(MAX_FILE + 1)
        if len(raw) != info.st_size:
            raise ValueError("evidence changed")
    return raw, dt.datetime.fromtimestamp(info.st_mtime, dt.timezone.utc)


def _rows(raw):
    rows = []
    for line in raw.decode("utf-8").splitlines():
        value = json.loads(line)
        if type(value) is not dict or not isinstance(value.get("state"), str):
            raise ValueError("invalid journal row")
        rows.append(value)
    if not rows:
        raise ValueError("empty journal")
    return rows


def status(root, now=None, max_age_hours=26):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("invalid evidence root")
    now = now or dt.datetime.now(dt.timezone.utc)
    result = {"schema": SCHEMA, "generated_at": now.replace(microsecond=0).isoformat(),
              "status": "blocked", "error_code": None, "backup_id": None,
              "last_success_utc": None, "age_hours": None, "pin_sha256": None,
              "remote_receipt_sha256": None, "restore_verified": False,
              "objects": 0, "bytes": 0, "synthetic": False}
    try:
        pin_raw, published = _read_evidence(root / PIN)
        pin = json.loads(pin_raw)
        if (type(pin) is not dict or set(pin) != {"version", "sha256", "bytes"}
                or not isinstance(pin["version"], str) or pin["version"] in ("", "null")
                or not isinstance(pin["sha256"], str) or not HASH.fullmatch(pin["sha256"])
                or type(pin["bytes"]) is not int or not 0 < pin["bytes"] <= MAX_FILE):
            result["error_code"] = "invalid-pin"
            return result
        rows = _rows(_read_evidence(root / PUBLICATION)[0])
        pin_hash = hashlib.sha256(pin_raw).hexdigest()
        if rows[-1].get("state") != "pin-persisted" or rows[-1].get("pin_sha256") != pin_hash:
            result["error_code"] = "incomplete-publication"
            return result
        if not any(row.get("state") == "complete" for row in rows):
            result["error_code"] = "incomplete-publication"
            return result
        stored = {}
        for row in rows:
            if row.get("state") == "stored" and isinstance(row.get("name"), str):
                if (not isinstance(row.get("sha256"), str) or not HASH.fullmatch(row["sha256"])
                        or type(row.get("bytes")) is not int or row["bytes"] <= 0):
                    result["error_code"] = "invalid-journal-object"
                    return result
                stored[row["name"]] = row["bytes"]
        started = next((row for row in rows if row.get("state") == "started"), {})
        prefix = started.get("prefix")
        if not isinstance(prefix, str):
            result["error_code"] = "missing-backup-id"
            return result
        match = re.fullmatch(r"rehearsals/(backup-[0-9]{8}T[0-9]{6}Z)/attempt-[0-9]{2}/", prefix)
        if not match:
            result["error_code"] = "invalid-backup-id"
            return result
        restore_path = root / RESTORE
        restore_verified = False
        if restore_path.exists() or restore_path.is_symlink():
            restore_rows = _rows(_read_evidence(restore_path)[0])
            if restore_rows[-1].get("state") == "complete":
                restore_verified = True
            elif restore_rows[-1].get("state") == "started":
                result.update(backup_id=match.group(1), pin_sha256=pin_hash,
                              remote_receipt_sha256=pin["sha256"], objects=len(stored),
                              bytes=sum(stored.values()))
                result["error_code"] = "restore-uncertain"
                return result
        age = (now - published).total_seconds() / 3600
        result.update(backup_id=match.group(1), last_success_utc=published.replace(microsecond=0).isoformat(),
                      age_hours=round(age, 2), pin_sha256=pin_hash,
                      remote_receipt_sha256=pin["sha256"], restore_verified=restore_verified,
                      objects=len(stored), bytes=sum(stored.values()))
        if not restore_verified:
            result["error_code"] = "restore-not-verified"
        elif age > max_age_hours:
            result["error_code"] = "stale-backup"
        else:
            result["status"] = "ok"
        return result
    except (OSError, ValueError, UnicodeError, json.JSONDecodeError):
        result["error_code"] = result["error_code"] or "invalid-evidence"
        return result


def publish(document, output):
    output = Path(output)
    directory = output.parent
    if output.is_symlink() or directory.is_symlink() or not directory.is_dir():
        raise ValueError("unsafe output")
    raw = (json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n").encode()
    staging = output.with_name(output.name + ".tmp")
    descriptor = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.write(descriptor, raw)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    os.replace(staging, output)
    if os.name == "posix":
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-age-hours", type=int, default=26)
    parser.add_argument("--now", type=dt.datetime.fromisoformat)
    args = parser.parse_args()
    if not 1 <= args.max_age_hours <= 24 * 365:
        parser.error("max age out of range")
    now = args.now
    if now is not None and now.tzinfo is None:
        parser.error("--now must include an offset")
    document = status(args.root, now, args.max_age_hours)
    publish(document, args.output)
    print(json.dumps(document, sort_keys=True))
    return 0 if document["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
