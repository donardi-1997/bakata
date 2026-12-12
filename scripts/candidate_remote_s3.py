#!/usr/bin/env python3
"""Reviewed building blocks for version-pinned S3 recovery; no automatic execution.

Callers must provide already-authorized, separately scoped boto3 clients.
No credentials, role assumption, IAM changes, network calls, or PROD changes
occur merely by importing this module. This is not deployment authorization.
"""
import base64
import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path

import bakata_candidate_identity as candidate_identity
import bakata_candidate_restore_contract as restore_contract

BUCKET = "bakata-prod-candidate-backups-765761474007-us-east-1"
ACCOUNT = "765761474007"
PREFIX = "rehearsals/backup-20261209T130701Z/attempt-01/"
FILES = ("database.sql.gz", "wordpress.tar.gz", "receipt.json", "restore-drill-receipt.json")
FINAL = "remote-receipt.json"
MAX_OBJECT = 100 * 1024 * 1024
MAX_RECEIPT = 65536
HASH = re.compile(r"^[0-9a-f]{64}$")
BACKUP_RECEIPT_SHA = "4d111ba66acce8f23c7a1fc8d2589ee9e1fce473e280e0153f03d7df6e878a84"
LOCAL_RESTORE_SHA = "bad793fcbed98cbee4a3455f20b84804b1a9b0d57c573089ae903fc2bdc1b836"
PIN_NAME = "remote-publication-attempt-01.pin.json"


class UncertainPublication(RuntimeError):
    """An operation may have succeeded; reconcile manually, never retry blindly."""


class ExclusiveJournal:
    """Append-only durable metadata journal; refuse reuse after any interruption."""
    def __init__(self, directory, name="remote-publication-attempt-01.jsonl"):
        directory = Path(directory)
        if not re.fullmatch(r"remote-(?:publication|restore)-attempt-[0-9]{2}\.jsonl", name):
            raise ValueError("invalid journal name")
        if (directory.is_symlink() or not directory.is_dir()
                or directory.stat().st_uid != 0 or stat.S_IMODE(directory.stat().st_mode) != 0o700):
            raise ValueError("unsafe journal directory")
        fd = os.open(directory / name,
                     os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        self.file = os.fdopen(fd, "wb")
        dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)

    def __call__(self, state, fields):
        data = canonical({"state": state, **fields})
        self.file.write(data)
        self.file.flush()
        os.fsync(self.file.fileno())

    def close(self):
        self.file.close()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def backup_name(prefix):
    """The receipt identity is derived only from the validated prefix."""
    match = re.fullmatch(r"rehearsals/(backup-[0-9]{8}T[0-9]{6}Z)/attempt-[0-9]{2}/", prefix)
    if match is None:
        raise ValueError("invalid backup prefix")
    return match.group(1)


def checksum(data):
    return base64.b64encode(hashlib.sha256(data).digest()).decode("ascii")


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def parse_json(data):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result
    if not isinstance(data, bytes) or len(data) > MAX_RECEIPT:
        raise ValueError("invalid receipt")
    return json.loads(data, object_pairs_hook=pairs)


def identity(sts, role):
    """Check real caller; never accept arbitrary AWS account or role."""
    if role not in ("BakataCandidateBackupPublisher", "BakataCandidateBackupRestore"):
        raise ValueError("invalid role")
    if (sts.meta.config.region_name != "us-east-1"
            or sts.meta.endpoint_url != "https://sts.us-east-1.amazonaws.com"
            or sts._endpoint.http_session._verify is not True):
        raise ValueError("unsafe STS endpoint")
    found = sts.get_caller_identity()
    prefix = f"arn:aws:sts::{ACCOUNT}:assumed-role/{role}/"
    if (found.get("Account") != ACCOUNT or not isinstance(found.get("Arn"), str)
            or not found["Arn"].startswith(prefix) or len(found["Arn"]) <= len(prefix)):
        raise PermissionError("unexpected AWS caller")


def sdk_contract(client):
    """Require bounded one-attempt behavior and the conditional PUT model."""
    cfg = client.meta.config
    if (cfg.region_name != "us-east-1" or cfg.retries.get("total_max_attempts") != 1
            or client.meta.endpoint_url not in ("https://s3.amazonaws.com", "https://s3.us-east-1.amazonaws.com")
            or client._endpoint.http_session._verify is not True):
        raise ValueError("unsafe SDK configuration")
    op = client.meta.service_model.operation_model("PutObject")
    if not {"IfNoneMatch", "ChecksumSHA256"} <= set(op.input_shape.members):
        raise ValueError("SDK lacks conditional checksum support")


def client_pair(client, sts):
    """The STS caller and S3 signer must use the same credential provider."""
    s3_credentials = client._request_signer._credentials
    sts_credentials = sts._request_signer._credentials
    if s3_credentials is None or s3_credentials is not sts_credentials:
        raise PermissionError("STS and S3 credentials do not share a session")


def version(value):
    return isinstance(value, str) and value not in ("", "null") and len(value) <= 1024


def check_pin(pin):
    if (not isinstance(pin, dict) or set(pin) != {"version", "sha256", "bytes"}
            or not version(pin["version"]) or not isinstance(pin["sha256"], str)
            or not HASH.fullmatch(pin["sha256"]) or type(pin["bytes"]) is not int
            or not 0 < pin["bytes"] <= MAX_RECEIPT):
        raise ValueError("invalid remote receipt pin")


def require_candidate_host():
    # Publication/remote restore stays on the reviewed origin in this block;
    # destination support is not enabled implicitly.
    if (os.geteuid() != 0
            or Path("/proc/sys/kernel/hostname").read_text().strip() != candidate_identity.ORIGIN.hostname):
        raise ValueError("wrong host")


def persist_pin(directory, pin, name=PIN_NAME):
    """Persist a new local pin; its hash must be retained independently."""
    if not re.fullmatch(r"remote-publication-attempt-[0-9]{2}\.pin\.json", name):
        raise ValueError("invalid pin name")
    directory = Path(directory)
    check_pin(pin)
    if (directory.is_symlink() or not directory.is_dir() or directory.stat().st_uid != 0
            or stat.S_IMODE(directory.stat().st_mode) != 0o700):
        raise ValueError("unsafe pin directory")
    data = canonical(pin)
    fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())
    dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)
    return sha(data)


def read_pin(directory, expected_pin_sha, name=PIN_NAME):
    """Read a root-only pin against a separately obtained trusted SHA-256."""
    if not re.fullmatch(r"remote-publication-attempt-[0-9]{2}\.pin\.json", name):
        raise ValueError("invalid pin name")
    directory = Path(directory)
    if not isinstance(expected_pin_sha, str) or not HASH.fullmatch(expected_pin_sha):
        raise ValueError("independent pin hash required")
    if (directory.is_symlink() or not directory.is_dir() or directory.stat().st_uid != 0
            or stat.S_IMODE(directory.stat().st_mode) != 0o700):
        raise ValueError("unsafe pin directory")
    fd = os.open(directory / name, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= MAX_RECEIPT):
            raise ValueError("unsafe pin file")
        data = source.read(MAX_RECEIPT + 1)
    if len(data) != info.st_size or sha(data) != expected_pin_sha:
        raise ValueError("pin hash mismatch")
    pin = parse_json(data)
    check_pin(pin)
    return pin


def validate_local(files):
    if not isinstance(files, dict) or set(files) != set(FILES):
        raise ValueError("invalid file set")
    if any(not isinstance(x, bytes) or not 0 < len(x) <= MAX_OBJECT for x in files.values()):
        raise ValueError("invalid backup file")
    backup = parse_json(files["receipt.json"])
    restore = parse_json(files["restore-drill-receipt.json"])
    if (not isinstance(backup, dict) or backup.get("schema") != "bakata-candidate-backup-v1"
            or backup.get("candidate") not in candidate_identity.BY_CANDIDATE
            or backup.get("isolated") is not True
            or backup.get("production_activated") is not False
            or backup.get("files") != {n: sha(files[n]) for n in FILES[:2]}
            or not isinstance(backup.get("source_commit"), str)
            or not re.fullmatch(r"[0-9a-f]{40}", backup["source_commit"])
            or not isinstance(backup.get("runtime_digest"), str)
            or not HASH.fullmatch(backup["runtime_digest"])):
        raise ValueError("backup receipt mismatch")
    legacy_keys = {"schema", "status", "candidate", "backup_receipt_sha256",
                   "restored_file_count", "restored_table_count", "network",
                   "production_activated", "deployment_authorized"}
    explicit_keys = {"schema", "status", "source_candidate", "restore_candidate",
                     "restore_hostname", "backup_receipt_sha256",
                     "restored_file_count", "restored_table_count", "network",
                     "production_activated", "deployment_authorized"}
    if not isinstance(restore, dict):
        raise ValueError("local restore receipt mismatch")
    if restore.get("schema") == restore_contract.RESTORE_SCHEMA_V1:
        if set(restore) != legacy_keys:
            raise ValueError("local restore receipt mismatch")
    elif restore.get("schema") == restore_contract.RESTORE_SCHEMA_V2:
        if set(restore) != explicit_keys:
            raise ValueError("local restore receipt mismatch")
    else:
        raise ValueError("local restore receipt mismatch")
    # Publication runs from the backup producer; the historical receipt name
    # is origin-only and the source must match the backup receipt exactly.
    restore_contract.receipt_binding(backup["candidate"], restore_contract.ORIGIN_RECEIPT, restore)
    if (restore.get("status") != "verified-disposable-restore"
            or restore.get("network") != "none"
            or restore.get("production_activated") is not False
            or restore.get("deployment_authorized") is not False
            or restore.get("backup_receipt_sha256") != sha(files["receipt.json"])
            or type(restore.get("restored_file_count")) is not int or restore["restored_file_count"] < 100
            or type(restore.get("restored_table_count")) is not int or restore["restored_table_count"] < 72):
        raise ValueError("local restore receipt mismatch")
    return backup["source_commit"], backup["runtime_digest"]


def put(client, name, data, prefix=PREFIX):
    if (name not in (*FILES, FINAL) or not isinstance(prefix, str)
            or not re.fullmatch(r"rehearsals/backup-[0-9]{8}T[0-9]{6}Z/attempt-[0-9]{2}/", prefix)
            or not isinstance(data, bytes) or not 0 < len(data) <= MAX_OBJECT):
        raise ValueError("invalid publication object")
    try:
        response = client.put_object(Bucket=BUCKET, Key=prefix + name, Body=data,
                                     ExpectedBucketOwner=ACCOUNT, IfNoneMatch="*",
                                     ServerSideEncryption="AES256", ChecksumSHA256=checksum(data))
    except Exception as exc:
        raise UncertainPublication("PUT may have succeeded; reconcile exact key and version") from exc
    if (not version(response.get("VersionId")) or response.get("ChecksumSHA256") != checksum(data)
            or response.get("ServerSideEncryption") != "AES256"):
        raise UncertainPublication("PUT response incomplete; reconcile exact key and version")
    return {"version": response["VersionId"], "sha256": sha(data), "bytes": len(data)}


def publish(client, sts, files, journal, prefix=PREFIX):
    """Publish once; journal must durably record each transition, never auto-resume."""
    client_pair(client, sts)
    identity(sts, "BakataCandidateBackupPublisher")
    sdk_contract(client)
    commit, runtime = validate_local(files)
    source = parse_json(files["receipt.json"])["candidate"]
    journal("started", {"prefix": prefix})
    objects = {}
    for name in FILES:
        journal("inflight", {"name": name, "sha256": sha(files[name])})
        objects[name] = put(client, name, files[name], prefix)
        journal("stored", {"name": name, **objects[name]})
    receipt = canonical({"schema": "bakata-remote-backup-v1", "candidate": source,
                         "backup": backup_name(prefix), "objects": objects,
                         "source_commit": commit, "runtime_digest": runtime,
                         "restore_verified": False})
    journal("inflight", {"name": FINAL, "sha256": sha(receipt)})
    result = put(client, FINAL, receipt, prefix)
    journal("stored", {"name": FINAL, **result})
    journal("complete", {"name": FINAL, **result})
    return result


def publish_from_local(client, sts, *, backup_dir=None, workspace=None, prefix=None,
                       expected_backup_receipt=None, expected_local_restore=None,
                       pin_name=None, journal_name="remote-publication-attempt-01.jsonl"):
    """Publish one explicitly identified local point; never resume a journal."""
    import fcntl
    from bakata_candidate_backup import ROOT, LOCK

    require_candidate_host()
    base = Path(backup_dir) if backup_dir is not None else ROOT / "backup-20261209T130701Z"
    workspace = Path(workspace) if workspace is not None else ROOT
    # Module constants are resolved at call time so reviewed test pins remain
    # effective; explicit fresh-point values are still mandatory by identity.
    prefix = prefix if prefix is not None else (
        PREFIX if base == ROOT / "backup-20261209T130701Z" else f"rehearsals/{base.name}/attempt-01/")
    expected_backup_receipt = expected_backup_receipt or BACKUP_RECEIPT_SHA
    expected_local_restore = expected_local_restore or LOCAL_RESTORE_SHA
    pin_name = pin_name or PIN_NAME
    if (base.parent != ROOT or not re.fullmatch(r"backup-[0-9]{8}T[0-9]{6}Z", base.name)
            or workspace not in (ROOT, base)
            or not re.fullmatch(r"rehearsals/" + base.name + r"/attempt-[0-9]{2}/", prefix)
            or not isinstance(expected_backup_receipt, str)
            or not HASH.fullmatch(expected_backup_receipt)
            or not isinstance(expected_local_restore, str)
            or not HASH.fullmatch(expected_local_restore)):
        raise ValueError("invalid backup point identity")
    for directory in (workspace, base):
        if (directory.is_symlink() or not directory.is_dir() or directory.stat().st_uid != 0
                or stat.S_IMODE(directory.stat().st_mode) != 0o700):
            raise ValueError("unsafe backup directory")
    marker = Path("/var/lib/bakata/production/installation-in-progress")
    if marker.exists() or marker.is_symlink():
        raise ValueError("installation unreconciled")
    descriptor = os.open(LOCK, os.O_RDWR | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "r+b") as lock:
        info = os.fstat(lock.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError("unsafe lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if marker.exists() or marker.is_symlink():
            raise ValueError("installation unreconciled")
        files = {}
        for name in FILES:
            fd = os.open(base / name, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as source:
                info = os.fstat(source.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                        or stat.S_IMODE(info.st_mode) & 0o077 or not 0 < info.st_size <= MAX_OBJECT):
                    raise ValueError("unsafe backup file")
                data = source.read(MAX_OBJECT + 1)
                after = os.fstat(source.fileno())
                if (len(data) != info.st_size or after.st_size != info.st_size
                        or after.st_mtime_ns != info.st_mtime_ns):
                    raise ValueError("backup file changed")
                files[name] = data
        if sha(files["receipt.json"]) != expected_backup_receipt:
            raise ValueError("unexpected backup receipt")
        if sha(files["restore-drill-receipt.json"]) != expected_local_restore:
            raise ValueError("unexpected local restore receipt")
        validate_local(files)
        client_pair(client, sts)
        identity(sts, "BakataCandidateBackupPublisher")
        sdk_contract(client)
        if (workspace / pin_name).exists() or (workspace / pin_name).is_symlink():
            raise ValueError("pin already exists")
        journal = ExclusiveJournal(workspace, journal_name)
        try:
            pin = publish(client, sts, files, journal, prefix)
            pin_hash = persist_pin(workspace, pin, pin_name)
            journal("pin-persisted", {"pin_sha256": pin_hash})
            return {"pin_sha256": pin_hash, "receipt": pin, "prefix": prefix,
                    "backup_name": base.name, "pin_name": pin_name}
        finally:
            journal.close()


def download(client, name, entry, prefix=PREFIX):
    if (name not in (*FILES, FINAL) or not isinstance(entry, dict)
            or set(entry) != {"version", "sha256", "bytes"}
            or not isinstance(prefix, str)
            or not re.fullmatch(r"rehearsals/backup-[0-9]{8}T[0-9]{6}Z/attempt-[0-9]{2}/", prefix)
            or not version(entry["version"]) or not isinstance(entry["sha256"], str)
            or not HASH.fullmatch(entry["sha256"]) or type(entry["bytes"]) is not int
            or not 0 < entry["bytes"] <= MAX_OBJECT):
        raise ValueError("invalid pinned object")
    response = client.get_object(Bucket=BUCKET, Key=prefix + name, VersionId=entry["version"],
                                 ExpectedBucketOwner=ACCOUNT, ChecksumMode="ENABLED")
    body = response["Body"]
    try:
        data = body.read(entry["bytes"] + 1)
    finally:
        body.close()
    if (len(data) != entry["bytes"] or response.get("ContentLength") != len(data)
            or response.get("VersionId") != entry["version"]
            or response.get("ServerSideEncryption") != "AES256"
            or response.get("ChecksumSHA256") != checksum(data) or sha(data) != entry["sha256"]):
        raise ValueError("remote object mismatch")
    return data


def fetch_verified(client, sts, pin, prefix=PREFIX):
    """Download only pinned versions; returned bytes are confidential."""
    client_pair(client, sts)
    identity(sts, "BakataCandidateBackupRestore")
    sdk_contract(client)
    check_pin(pin)
    receipt = parse_json(download(client, FINAL, pin, prefix))
    if (not isinstance(receipt, dict) or set(receipt) !=
            {"schema", "candidate", "backup", "objects", "source_commit", "runtime_digest", "restore_verified"}
            or receipt["schema"] != "bakata-remote-backup-v1"
            or receipt["candidate"] not in candidate_identity.BY_CANDIDATE
            or receipt["backup"] != backup_name(prefix) or receipt["restore_verified"] is not False
            or not isinstance(receipt["objects"], dict) or set(receipt["objects"]) != set(FILES)):
        raise ValueError("remote receipt mismatch")
    files = {name: download(client, name, receipt["objects"][name], prefix) for name in FILES}
    commit, runtime = validate_local(files)
    if (commit, runtime) != (receipt["source_commit"], receipt["runtime_digest"]):
        raise ValueError("runtime binding mismatch")
    return files


def reconcile_version(client, sts, name, pin):
    """Inspect an independently identified version, never retry or publish."""
    client_pair(client, sts)
    identity(sts, "BakataCandidateBackupRestore")
    sdk_contract(client)
    data = download(client, name, pin)
    return {"name": name, "version": pin["version"], "sha256": sha(data),
            "bytes": len(data), "publication_resumed": False}


def restore_isolated(files, remote_pin, *, expected_backup_receipt=None,
                     expected_local_restore=None, workspace=None,
                     journal_name="remote-restore-attempt-01.jsonl"):
    """Restore already-verified bytes in disposable resources on the reviewed host."""
    import fcntl
    import shutil
    import bakata_candidate_backup_restore_drill as drill
    from bakata_candidate_backup import LOCK, ROOT

    workspace = Path(workspace) if workspace is not None else ROOT
    expected_backup_receipt = expected_backup_receipt or BACKUP_RECEIPT_SHA
    expected_local_restore = expected_local_restore or LOCAL_RESTORE_SHA
    validate_local(files)
    check_pin(remote_pin)
    if (not isinstance(expected_backup_receipt, str) or not HASH.fullmatch(expected_backup_receipt)
            or not isinstance(expected_local_restore, str) or not HASH.fullmatch(expected_local_restore)
            or sha(files["receipt.json"]) != expected_backup_receipt
            or sha(files["restore-drill-receipt.json"]) != expected_local_restore):
        raise ValueError("unexpected local backup evidence")
    require_candidate_host()
    if (workspace.is_symlink() or not workspace.is_dir() or workspace.stat().st_uid != 0
            or stat.S_IMODE(workspace.stat().st_mode) != 0o700
            or shutil.disk_usage(workspace).free < 2 * 1024**3):
        raise ValueError("unsafe restore workspace")
    descriptor = os.open(LOCK, os.O_RDWR | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "r+b") as lock:
        info = os.fstat(lock.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError("unsafe lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        marker = Path("/var/lib/bakata/production/installation-in-progress")
        if marker.exists() or marker.is_symlink():
            raise ValueError("installation unreconciled")
        journal = ExclusiveJournal(workspace, journal_name)
        try:
            journal("started", {"backup_receipt_sha256": sha(files["receipt.json"]),
                                "remote_receipt": remote_pin})
            with tempfile.TemporaryDirectory(prefix=".remote-restore-", dir=workspace) as temporary:
                stage = Path(temporary)
                for name in FILES[:2]:
                    fd = os.open(stage / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                    with os.fdopen(fd, "wb") as output:
                        output.write(files[name])
                        output.flush()
                        os.fsync(output.fileno())
                file_count = drill.restore_files(stage / FILES[1], stage)
                table_count = drill.restore_database(stage / FILES[0])
            result = {"status": "isolated-database-and-files-restored", "network": "none",
                      "restored_file_count": file_count, "restored_table_count": table_count,
                      "external_binds_verified": False, "deployment_authorized": False}
            journal("complete", result)
            return result
        finally:
            journal.close()


def restore_from_s3(client, sts, pin_directory, expected_pin_sha, *, pin_name=None,
                    prefix=None, workspace=None, journal_name="remote-restore-attempt-01.jsonl",
                    expected_backup_receipt=None, expected_local_restore=None):
    """Require an independently supplied pin hash; restore only isolated resources."""
    pin_name = pin_name or PIN_NAME
    prefix = prefix if prefix is not None else PREFIX
    pin = read_pin(pin_directory, expected_pin_sha, pin_name)
    return restore_isolated(fetch_verified(client, sts, pin, prefix), pin,
                            expected_backup_receipt=expected_backup_receipt,
                            expected_local_restore=expected_local_restore,
                            workspace=workspace, journal_name=journal_name)
