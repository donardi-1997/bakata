"""Reader admission bound to host and composite runtime identities.

No container name or ID is part of the contract. A commercial deployment
or rollback changes the composite runtime identity and therefore requires a
new admission; every superseded admission is archived, never overwritten,
in a versioned history (``reader-admission-history/<seq>-<sha256>.json``)
with the current record as the live pointer. The legacy single
``reader-admission.previous.json`` archive is migrated into that history
on the first replacement after this change.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time

from . import composite_runtime, production_host

RECORD = Path("/etc/bakata/research/reader-admission.json")
ARCHIVE = "reader-admission.previous.json"
HISTORY_DIRNAME = "reader-admission-history"
HISTORY_ENTRY = re.compile(r"([0-9]{6})-([0-9a-f]{64})\.json")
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


def _sync_directory(directory):
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _history_directory(path):
    return Path(path).parent/HISTORY_DIRNAME


def _history_entries(path):
    """Validated (seq, raw, record) history entries; absent directory is empty."""
    directory = _history_directory(path)
    try:
        info = directory.lstat()
    except FileNotFoundError:
        return directory, []
    if (directory.is_symlink() or directory.resolve() != directory
            or not directory.is_dir() or info.st_uid != 0 or info.st_gid != 0
            or info.st_mode & 0o077):
        raise ValueError("Untrusted reader admission history")
    entries = []
    for child in sorted(directory.iterdir()):
        match = HISTORY_ENTRY.fullmatch(child.name)
        if match is None:
            raise ValueError("Untrusted reader admission history")
        raw = _trusted(child).read_bytes()
        if hashlib.sha256(raw).hexdigest() != match.group(2):
            raise ValueError("Reader admission history digest mismatch")
        entries.append((int(match.group(1)), raw, read(child)))
    if [seq for seq, _, _ in entries] != list(range(1, len(entries) + 1)):
        raise ValueError("Reader admission history sequence broken")
    return directory, entries


def read_history(path=RECORD):
    """Every superseded admission, oldest first, each one verifiable.

    A legacy single archive is reported as the sole predecessor until the
    first replacement migrates it into the versioned history. A legacy
    file whose bytes are not already the newest history entry makes the
    archive ambiguous and fails closed.
    """
    _, entries = _history_entries(path)
    records = [record for _, _, record in entries]
    legacy = Path(path).with_name(ARCHIVE)
    if os.path.lexists(legacy):
        legacy_raw = _trusted(legacy).read_bytes()
        if any(hashlib.sha256(raw).hexdigest() == hashlib.sha256(legacy_raw).hexdigest()
               for _, raw, _ in entries):
            pass  # interrupted migration already copied these exact bytes
        elif entries:
            raise ValueError("Ambiguous reader admission archive")
        else:
            records = [read(legacy)]
    return records


def _archive_raw(path, raw):
    directory, entries = _history_entries(path)
    if not entries and not os.path.lexists(directory):
        directory.mkdir(mode=0o700)
        _sync_directory(Path(path).parent)
    seq = len(entries) + 1
    digest = hashlib.sha256(raw).hexdigest()
    target = directory/f"{seq:06d}-{digest}.json"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(target, flags, 0o600)
    except FileExistsError as error:
        raise ValueError("Reader admission revision already archived") from error
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    _sync_directory(directory)
    if _trusted(target).read_bytes() != raw:
        raise ValueError("Reader admission archive readback mismatch")
    return target


def _store(value, *, path=RECORD, replace=False):
    """Idempotent publication; each replacement archives the predecessor."""
    path = Path(path)
    parent = path.parent
    info = parent.lstat()
    if (parent.is_symlink() or parent.resolve() != parent or not parent.is_dir()
            or info.st_uid != 0 or info.st_mode & 0o077):
        raise ValueError("Private root-only admission directory required")
    if os.path.lexists(path):
        current = read(path)
        if current == value:
            return {"state": "unchanged", "approval_ref": value["approval_ref"]}
        if not replace:
            raise ValueError("Existing admission differs; explicit migration required")
        legacy = path.with_name(ARCHIVE)
        if os.path.lexists(legacy):
            legacy_raw = _trusted(legacy).read_bytes()
            _, entries = _history_entries(path)
            already = any(hashlib.sha256(raw).digest() == hashlib.sha256(legacy_raw).digest()
                          for _, raw, _ in entries)
            if not already:
                _archive_raw(path, legacy_raw)
            os.unlink(legacy)
            _sync_directory(parent)
        _archive_raw(path, _trusted(path).read_bytes())
    descriptor, temporary = tempfile.mkstemp(dir=parent, prefix=".reader-admission-")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(production_host.canonical(value))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        _sync_directory(parent)
    finally:
        if os.path.lexists(temporary):
            os.unlink(temporary)
    if read(path) != value:
        raise ValueError("Admission readback mismatch")
    return {"state": "installed", "approval_ref": value["approval_ref"]}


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
    """Exact host, runtime and reader release; any drift fails closed.

    The <=30 day validity is evaluated on the current revision; the
    versioned history must also remain intact and verifiable.
    """
    record = _check(read(path), now=now, host_path=host_path,
                    receipt_path=receipt_path, release_root=release_root)
    read_history(path)
    return record


def install(record, *, now=None, path=RECORD, replace=False, host_path=production_host.RECORD,
            receipt_path=INSTALL_RECEIPT, release_root=RELEASE_ROOT):
    """Validate against live identities, then publish idempotently."""
    value = _valid(record)
    _check(value, now=now, host_path=host_path, receipt_path=receipt_path,
           release_root=release_root)
    return _store(value, path=path, replace=replace)
