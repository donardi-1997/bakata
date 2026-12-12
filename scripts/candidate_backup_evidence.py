#!/usr/bin/env python3
"""Offline validation of local backup/restore evidence; not an upload gate."""
import hashlib
import json
import re
from pathlib import Path

import bakata_candidate_identity as identity
import bakata_candidate_restore_contract as contract

FILES = ("database.sql.gz", "wordpress.tar.gz")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
NAME = re.compile(r"backup-[0-9]{8}T[0-9]{6}Z\Z")


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def read_receipt(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 16384:
        raise ValueError("invalid receipt file")
    # Duplicate keys would make evidence dependent on the JSON parser.
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate receipt key")
            result[key] = value
        return result
    return json.loads(path.read_bytes(), object_pairs_hook=pairs)


def verify(directory, receipt_name=contract.ORIGIN_RECEIPT):
    directory = Path(directory)
    if not NAME.fullmatch(directory.name) or directory.is_symlink() or not directory.is_dir():
        raise ValueError("invalid backup directory")
    receipt_path = directory / "receipt.json"
    receipt = read_receipt(receipt_path)
    expected = {"schema", "candidate", "isolated", "production_activated",
                "source_commit", "runtime_digest", "files"}
    if not isinstance(receipt, dict) or set(receipt) != expected:
        raise ValueError("invalid backup receipt")
    if (receipt["schema"] != "bakata-candidate-backup-v1"
            or receipt["candidate"] not in identity.BY_CANDIDATE
            or receipt["isolated"] is not True
            or receipt["production_activated"] is not False
            or not isinstance(receipt["source_commit"], str)
            or re.fullmatch(r"[0-9a-f]{40}", receipt["source_commit"]) is None
            or not isinstance(receipt["runtime_digest"], str)
            or SHA256.fullmatch(receipt["runtime_digest"]) is None
            or not isinstance(receipt["files"], dict)
            or set(receipt["files"]) != set(FILES)):
        raise ValueError("backup receipt mismatch")
    for filename in FILES:
        path = directory / filename
        expected_hash = receipt["files"][filename]
        if (not isinstance(expected_hash, str) or not SHA256.fullmatch(expected_hash)
                or path.is_symlink() or not path.is_file() or digest(path) != expected_hash):
            raise ValueError("backup bytes mismatch")
    restore_path = directory / receipt_name
    restore = read_receipt(restore_path)
    legacy_keys = {"schema", "status", "candidate", "backup_receipt_sha256",
                   "restored_file_count", "restored_table_count", "network",
                   "production_activated", "deployment_authorized"}
    explicit_keys = {"schema", "status", "source_candidate", "restore_candidate",
                     "restore_hostname", "backup_receipt_sha256",
                     "restored_file_count", "restored_table_count", "network",
                     "production_activated", "deployment_authorized"}
    if not isinstance(restore, dict):
        raise ValueError("invalid restore receipt")
    if restore.get("schema") == contract.RESTORE_SCHEMA_V1:
        if set(restore) != legacy_keys:
            raise ValueError("invalid restore receipt")
    elif restore.get("schema") == contract.RESTORE_SCHEMA_V2:
        if set(restore) != explicit_keys:
            raise ValueError("invalid restore receipt")
    else:
        raise ValueError("invalid restore receipt")
    # The restore source is the backup producer and the receipt name fixes
    # the only host allowed to have written it: no old/new PASS mixing.
    source, running = contract.receipt_binding(receipt["candidate"], receipt_name, restore)
    if (restore["status"] != "verified-disposable-restore"
            or restore["backup_receipt_sha256"] != digest(receipt_path)
            or type(restore["restored_file_count"]) is not int
            or restore["restored_file_count"] < 100
            or type(restore["restored_table_count"]) is not int
            or restore["restored_table_count"] < 72
            or restore["network"] != "none"
            or restore["production_activated"] is not False
            or restore["deployment_authorized"] is not False):
        raise ValueError("restore receipt mismatch")
    return {"status": "local-evidence-consistent",
            "restore_receipt": receipt_name,
            "source_candidate": source.candidate,
            "restore_candidate": running.candidate,
            "backup_receipt_sha256": digest(receipt_path),
            "restore_receipt_sha256": digest(restore_path),
            "remote_restore_verified": False, "publication_authorized": False}


if __name__ == "__main__":
    import sys
    try:
        if len(sys.argv) not in (2, 3):
            raise ValueError("expected a backup directory and optional receipt name")
        name = sys.argv[2] if len(sys.argv) == 3 else contract.ORIGIN_RECEIPT
        print(json.dumps(verify(sys.argv[1], name), sort_keys=True))
    except (OSError, ValueError, TypeError):
        print(json.dumps({"status": "blocked", "publication_authorized": False}))
        sys.exit(2)
