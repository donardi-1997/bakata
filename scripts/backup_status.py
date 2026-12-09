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
import tempfile

from candidate_remote_s3 import FILES, FINAL, parse_json, check_pin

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
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or not 0 < info.st_size <= MAX_FILE):
            raise ValueError("untrusted evidence")
        if os.name == "posix" and (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077):
            raise ValueError("untrusted evidence owner")
        raw = stream.read(MAX_FILE + 1)
        after = os.fstat(stream.fileno())
        if (len(raw) != info.st_size or after.st_size != info.st_size
                or after.st_mtime_ns != info.st_mtime_ns):
            raise ValueError("evidence changed")
    return raw, dt.datetime.fromtimestamp(info.st_mtime, dt.timezone.utc)


def _rows(raw):
    rows = []
    for line in raw.decode("utf-8").splitlines():
        value = parse_json(line.encode("utf-8"))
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
        pin_raw, _ = _read_evidence(root / PIN)
        pin = parse_json(pin_raw)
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
        expected_states = ["started"]
        for name in (*FILES, FINAL):
            expected_states.extend(["inflight", "stored"])
        expected_states.extend(["complete", "pin-persisted"])
        if [row["state"] for row in rows] != expected_states:
            result["error_code"] = "incomplete-publication"
            return result
        stored = {}
        for row in rows:
            if row.get("state") == "stored" and isinstance(row.get("name"), str):
                if (not isinstance(row.get("sha256"), str) or not HASH.fullmatch(row["sha256"])
                        or type(row.get("bytes")) is not int or row["bytes"] <= 0):
                    result["error_code"] = "invalid-journal-object"
                    return result
                check_pin({key: row.get(key) for key in ("version", "sha256", "bytes")})
                if row["name"] in stored:
                    raise ValueError("duplicate stored object")
                stored[row["name"]] = {key: row[key] for key in ("version", "sha256", "bytes")}
        if set(stored) != set((*FILES, FINAL)) or stored[FINAL] != pin:
            raise ValueError("incomplete object set or receipt mismatch")
        for index, name in enumerate((*FILES, FINAL)):
            inflight, saved = rows[1 + index * 2:3 + index * 2]
            if (inflight.get("name") != name or saved.get("name") != name
                    or inflight.get("sha256") != stored[name]["sha256"]):
                raise ValueError("publication order mismatch")
        if rows[-2] != {"state": "complete", "name": FINAL, **pin}:
            raise ValueError("completion receipt mismatch")
        started = next((row for row in rows if row.get("state") == "started"), {})
        prefix = started.get("prefix")
        if not isinstance(prefix, str):
            result["error_code"] = "missing-backup-id"
            return result
        match = re.fullmatch(r"rehearsals/(backup-[0-9]{8}T[0-9]{6}Z)/attempt-[0-9]{2}/", prefix)
        if not match:
            result["error_code"] = "invalid-backup-id"
            return result
        published = dt.datetime.strptime(match.group(1), "backup-%Y%m%dT%H%M%SZ").replace(
            tzinfo=dt.timezone.utc)
        # The ID is capture time, not publication time or a mutable filesystem mtime.
        if published > now:
            raise ValueError("future backup capture")
        payloads = {name: stored[name] for name in FILES}
        restore_path = root / RESTORE
        restore_verified = False
        if restore_path.exists() or restore_path.is_symlink():
            restore_rows = _rows(_read_evidence(restore_path)[0])
            if (len(restore_rows) == 2
                    and restore_rows[0] == {
                        "state": "started",
                        "backup_receipt_sha256": stored["receipt.json"]["sha256"],
                        "remote_receipt": pin}
                    and restore_rows[1].get("state") == "complete"
                    and restore_rows[1].get("status") == "isolated-database-and-files-restored"
                    and restore_rows[1].get("network") == "none"
                    and restore_rows[1].get("deployment_authorized") is False
                    and restore_rows[1].get("external_binds_verified") is False
                    and type(restore_rows[1].get("restored_table_count")) is int
                    and restore_rows[1]["restored_table_count"] >= 72
                    and type(restore_rows[1].get("restored_file_count")) is int
                    and restore_rows[1]["restored_file_count"] >= 100):
                restore_verified = True
            else:
                result["error_code"] = "restore-uncertain"
                return result
        age = (now - published).total_seconds() / 3600
        result.update(backup_id=match.group(1), last_success_utc=published.replace(microsecond=0).isoformat(),
                      age_hours=round(age, 2), pin_sha256=pin_hash,
                      remote_receipt_sha256=pin["sha256"], restore_verified=restore_verified,
                       objects=len(payloads), bytes=sum(item["bytes"] for item in payloads.values()))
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
    descriptor, staging = tempfile.mkstemp(prefix="." + output.name + ".", dir=directory)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(staging, output)
    finally:
        if os.path.exists(staging):
            os.unlink(staging)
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
