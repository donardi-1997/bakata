#!/usr/bin/env python3
"""Synthetic-only remote backup protocol rehearsal. No AWS or filesystem IO.

These classes cannot be pointed at an S3 client. A real publisher, its IAM
and a real isolated restore require separate review and authorization.
"""
import base64
import hashlib
import json
import re

BUCKET = "fixture-only-invalid"
PREFIX = "fixtures/backup-synthetic-01/"
FILES = ("database.sql.gz", "wordpress.tar.gz", "receipt.json", "restore-drill-receipt.json")
FINAL = "remote-receipt.json"
PUBLISHER = "fixture-publisher"
RESTORER = "fixture-restorer"
SHA = re.compile(r"^[0-9a-f]{64}$")
VERSION = re.compile(r"^fixture-version-[1-9][0-9]*$")
MAX_BYTES = 65536


def digest(data):
    return hashlib.sha256(data).hexdigest()


def checksum(data):
    return base64.b64encode(hashlib.sha256(data).digest()).decode("ascii")


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def decode(data):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result
    if not isinstance(data, bytes) or len(data) > MAX_BYTES:
        raise ValueError("invalid fixture data")
    return json.loads(data, object_pairs_hook=pairs)


class FixtureStore:
    """In-memory emulator with synthetic, separately scoped identities."""
    def __init__(self):
        self.objects = {}
        self.restorable = set()
        self.attempts = []
        self.fail_after_put = None
        self.bad_checksum_for = None

    def authorize_versions(self, entries):
        # Simulates an operator granting only the recorded object versions.
        for key, version in entries:
            if key not in {PREFIX + n for n in (*FILES, FINAL)} or not VERSION.fullmatch(version):
                raise ValueError("invalid fixture grant")
            self.restorable.add((key, version))

    def put(self, identity, bucket, key, body, *, if_none_match, encryption, sha256):
        self.attempts.append(("put", key))
        if (identity != PUBLISHER or bucket != BUCKET
                or key not in {PREFIX + n for n in (*FILES, FINAL)}
                or if_none_match != "*" or encryption != "AES256"
                or not isinstance(body, bytes) or not 0 < len(body) <= MAX_BYTES
                or sha256 != checksum(body)):
            raise PermissionError("fixture put denied")
        if key in self.objects:
            raise FileExistsError("conditional write rejected")
        version = "fixture-version-" + str(len(self.objects) + 1)
        self.objects[key] = (version, body)
        if self.fail_after_put == key:
            raise TimeoutError("fixture outcome uncertain; reconcile, never retry automatically")
        return {"VersionId": version,
                "ChecksumSHA256": "mismatch" if self.bad_checksum_for == key else checksum(body)}

    def get_version(self, identity, bucket, key, version):
        self.attempts.append(("get", key))
        if identity != RESTORER or bucket != BUCKET or (key, version) not in self.restorable:
            raise PermissionError("fixture version read denied")
        stored_version, body = self.objects[key]
        if stored_version != version:
            raise ValueError("fixture version mismatch")
        return {"VersionId": version, "ChecksumSHA256": checksum(body), "Body": body}


def require_store(store):
    if type(store) is not FixtureStore:
        raise TypeError("only the in-memory fixture store is allowed")


def validate_local(files):
    if not isinstance(files, dict) or set(files) != set(FILES):
        raise ValueError("fixture file set mismatch")
    if any(not isinstance(data, bytes) or not 0 < len(data) <= MAX_BYTES for data in files.values()):
        raise ValueError("invalid fixture file")
    backup = decode(files["receipt.json"])
    restore = decode(files["restore-drill-receipt.json"])
    if (not isinstance(backup, dict) or set(backup) != {"schema", "synthetic", "files"}
            or backup["schema"] != "fixture-backup-v1" or backup["synthetic"] is not True
            or backup["files"] != {n: digest(files[n]) for n in FILES[:2]}):
        raise ValueError("invalid synthetic backup receipt")
    if (not isinstance(restore, dict) or set(restore) != {"schema", "status", "backup_receipt_sha256", "network"}
            or restore["schema"] != "fixture-restore-v1" or restore["status"] != "synthetic-local-restore"
            or restore["network"] != "none" or restore["backup_receipt_sha256"] != digest(files["receipt.json"])):
        raise ValueError("invalid synthetic restore receipt")


def publish(store, identity, bucket, files):
    require_store(store)
    if identity != PUBLISHER or bucket != BUCKET:
        raise PermissionError("fixture publisher required")
    validate_local(files)
    inventory = {}
    for name in FILES:
        data = files[name]
        response = store.put(identity, bucket, PREFIX + name, data, if_none_match="*",
                             encryption="AES256", sha256=checksum(data))
        version = response.get("VersionId")
        if not isinstance(version, str) or not VERSION.fullmatch(version) or response.get("ChecksumSHA256") != checksum(data):
            raise ValueError("unverified fixture put; reconcile")
        inventory[name] = {"version": version, "sha256": digest(data), "bytes": len(data)}
    receipt = canonical({"schema": "fixture-remote-receipt-v1", "synthetic": True, "objects": inventory})
    response = store.put(identity, bucket, PREFIX + FINAL, receipt, if_none_match="*",
                         encryption="AES256", sha256=checksum(receipt))
    version = response.get("VersionId")
    if not isinstance(version, str) or not VERSION.fullmatch(version) or response.get("ChecksumSHA256") != checksum(receipt):
        raise ValueError("unverified fixture receipt; reconcile")
    # External, independently retained pin; possession is not proof of restore.
    return {"receipt_version": version, "receipt_sha256": digest(receipt)}


def verify_download(store, identity, bucket, pin):
    require_store(store)
    if (identity != RESTORER or bucket != BUCKET or not isinstance(pin, dict)
            or set(pin) != {"receipt_version", "receipt_sha256"}
            or not isinstance(pin["receipt_version"], str) or not VERSION.fullmatch(pin["receipt_version"])
            or not isinstance(pin["receipt_sha256"], str) or not SHA.fullmatch(pin["receipt_sha256"])):
        raise ValueError("invalid fixture receipt pin")

    def read(name, version, expected_hash, expected_size=None):
        response = store.get_version(identity, bucket, PREFIX + name, version)
        data = response.get("Body")
        if (not isinstance(data, bytes) or not 0 < len(data) <= MAX_BYTES
                or response.get("VersionId") != version or response.get("ChecksumSHA256") != checksum(data)
                or digest(data) != expected_hash or (expected_size is not None and len(data) != expected_size)):
            raise ValueError("fixture bytes mismatch")
        return data

    receipt = decode(read(FINAL, pin["receipt_version"], pin["receipt_sha256"]))
    if (not isinstance(receipt, dict) or set(receipt) != {"schema", "synthetic", "objects"}
            or receipt["schema"] != "fixture-remote-receipt-v1" or receipt["synthetic"] is not True
            or not isinstance(receipt["objects"], dict) or set(receipt["objects"]) != set(FILES)):
        raise ValueError("invalid fixture remote receipt")
    files = {}
    for name in FILES:
        entry = receipt["objects"][name]
        if (not isinstance(entry, dict) or set(entry) != {"version", "sha256", "bytes"}
                or not isinstance(entry["version"], str) or not VERSION.fullmatch(entry["version"])
                or not isinstance(entry["sha256"], str) or not SHA.fullmatch(entry["sha256"])
                or type(entry["bytes"]) is not int or not 0 < entry["bytes"] <= MAX_BYTES):
            raise ValueError("invalid fixture inventory")
        files[name] = read(name, entry["version"], entry["sha256"], entry["bytes"])
    validate_local(files)
    return {"status": "synthetic-versioned-bytes-verified",
            "database_restore_verified": False, "remote_application_backup_verified": False,
            "deployment_authorized": False}
