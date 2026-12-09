"""Reader admission bound to host and composite runtime identities.

No container name or ID is part of the contract. A commercial deployment
or rollback changes the composite runtime identity and therefore requires a
new admission; the previous one is archived, never overwritten.
"""
import hashlib
import json
from pathlib import Path
import re
import time

from . import composite_runtime, production_host

RECORD = Path("/etc/bakata/research/reader-admission.json")
ARCHIVE = "reader-admission.previous.json"
INSTALL_RECEIPT = Path("/var/lib/bakata-research/census-install-transaction/installed.json")
RELEASE_ROOT = Path("/srv/bakata/releases")
SCHEMA = "bakata-reader-admission-v2"
STATE = "READER_ADMISSION_APPROVED"
FIELDS = ("schema", "state", "host_sha256", "composite_runtime",
          "reader_release_sha", "reader_package_sha256", "approval_ref",
          "full_ci", "approved_at", "valid_until")
RUNTIME_FIELDS = ("manifest", "sha256", "source_commit")
REF = re.compile(r"[A-Za-z0-9._-]{1,100}")
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
MAX_VALIDITY = 30*86400


def _trusted(path, mode=0o600, max_bytes=8192):
    path = Path(path)
    try:
        info = path.lstat()
    except OSError as error:
        raise ValueError("Untrusted reader admission") from error
    if (path.is_symlink() or path.resolve() != path or not path.is_file()
            or info.st_uid != 0 or info.st_gid != 0 or info.st_nlink != 1
            or info.st_mode & 0o777 != mode or not 0 < info.st_size <= max_bytes):
        raise ValueError("Untrusted reader admission")
    return path


def _valid(value):
    if not isinstance(value, dict) or set(value) != set(FIELDS):
        raise ValueError("Unexpected reader admission")
    if value.get("schema") != SCHEMA or value.get("state") != STATE:
        raise ValueError("Unexpected reader admission")
    if not isinstance(value["host_sha256"], str) or DIGEST.fullmatch(value["host_sha256"]) is None:
        raise ValueError("Invalid host binding")
    runtime = value["composite_runtime"]
    if not isinstance(runtime, dict) or set(runtime) != set(RUNTIME_FIELDS):
        raise ValueError("Invalid composite runtime binding")
    if (not isinstance(runtime["manifest"], str) or not runtime["manifest"].startswith("/")
            or any(part in ("", ".", "..") for part in runtime["manifest"].split("/")[1:])
            or not isinstance(runtime["sha256"], str) or DIGEST.fullmatch(runtime["sha256"]) is None
            or not isinstance(runtime["source_commit"], str) or SHA.fullmatch(runtime["source_commit"]) is None):
        raise ValueError("Invalid composite runtime binding")
    if (not isinstance(value["reader_release_sha"], str) or SHA.fullmatch(value["reader_release_sha"]) is None
            or not isinstance(value["reader_package_sha256"], str)
            or DIGEST.fullmatch(value["reader_package_sha256"]) is None
            or not isinstance(value["approval_ref"], str) or REF.fullmatch(value["approval_ref"]) is None
            or type(value["full_ci"]) is not int or value["full_ci"] <= 0
            or type(value["approved_at"]) is not int or value["approved_at"] <= 0
            or type(value["valid_until"]) is not int
            or not value["approved_at"] < value["valid_until"] <= value["approved_at"]+MAX_VALIDITY):
        raise ValueError("Invalid reader admission")
    return value


def read(path=RECORD):
    raw = _trusted(path).read_bytes()
    value = json.loads(raw)
    if production_host.canonical(value) != raw:
        raise ValueError("Non-canonical reader admission")
    return _valid(value)


def host_digest(record):
    return hashlib.sha256(production_host.canonical(record)).hexdigest()


def _receipt(path):
    raw = _trusted(path, max_bytes=1024*1024).read_bytes()
    value = json.loads(raw)
    if (not isinstance(value, dict) or value.get("schema") != "bakata-census-install-v1"
            or value.get("state") != "CENSUS_INACTIVE_INSTALL_PASS"
            or not isinstance(value.get("commit"), str) or SHA.fullmatch(value["commit"]) is None
            or not isinstance(value.get("package_sha256"), str)
            or DIGEST.fullmatch(value["package_sha256"]) is None):
        raise ValueError("Unexpected census installation receipt")
    return value


def _check(record, *, now, host_path, receipt_path, release_root):
    record = _valid(record)
    now = int(time.time()) if now is None else now
    if type(now) is not int or not record["approved_at"] <= now < record["valid_until"]:
        raise ValueError("Reader admission expired")
    if host_digest(production_host.read(host_path)) != record["host_sha256"]:
        raise ValueError("Reader admission host drift")
    runtime = record["composite_runtime"]
    manifest_path = Path(runtime["manifest"])
    if not manifest_path.is_absolute() or not manifest_path.is_relative_to(release_root):
        raise ValueError("Composite runtime outside the release root")
    manifest = composite_runtime.verify(manifest_path, runtime["sha256"])
    if manifest["source_commit"] != runtime["source_commit"]:
        raise ValueError("Composite runtime source drift")
    receipt = _receipt(receipt_path)
    if (receipt["commit"] != record["reader_release_sha"]
            or receipt["package_sha256"] != record["reader_package_sha256"]):
        raise ValueError("Reader release or package drift")
    return record


def verify(path=RECORD, *, now=None, host_path=production_host.RECORD,
           receipt_path=INSTALL_RECEIPT, release_root=RELEASE_ROOT):
    """Exact host, runtime and reader release; any drift fails closed."""
    return _check(read(path), now=now, host_path=host_path,
                  receipt_path=receipt_path, release_root=release_root)


def install(record, *, now=None, path=RECORD, replace=False, host_path=production_host.RECORD,
            receipt_path=INSTALL_RECEIPT, release_root=RELEASE_ROOT):
    """Validate against live identities, then publish idempotently."""
    value = _valid(record)
    _check(value, now=now, host_path=host_path, receipt_path=receipt_path,
           release_root=release_root)
    return production_host.store(value, path=path, replace=replace,
                                 archive_name=ARCHIVE, reader=read)
