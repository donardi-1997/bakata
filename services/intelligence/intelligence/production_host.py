"""Reviewed production host identity; no hardcoded hostname.

The expected identity is a root-only admission record written by an
approved administrative procedure. A missing, incomplete or unreadable
record fails closed: there is no fallback to a historical hostname.
"""
import ipaddress
import json
import os
from pathlib import Path
import re
import tempfile

RECORD = Path("/etc/bakata/research/production-host.json")
ARCHIVE = "production-host.previous.json"
SCHEMA = "bakata-production-host-v1"
ADMISSION_SCHEMA = "bakata-production-host-admission-v1"
APPROVED = "PRODUCTION_HOST_APPROVED"
MAX_BYTES = 4096
FIELDS = ("schema", "hostname", "private_ipv4", "instance_id", "managed_node",
          "account", "region", "approval_ref", "approved_at")
ADMISSION_FIELDS = ("schema", "state", "hostname", "private_ipv4", "instance_id",
                    "managed_node", "account", "region", "approval_ref",
                    "source_sha", "full_ci", "valid_until")
HOSTNAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
INSTANCE = re.compile(r"i-[0-9a-f]{8,17}")
NODE = re.compile(r"mi-[0-9a-f]{17}")
REF = re.compile(r"[A-Za-z0-9._-]{1,100}")
SHA = re.compile(r"[0-9a-f]{40}")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _record_file(path, mode=0o600):
    path = Path(path)
    try:
        info = path.lstat()
    except OSError as error:
        raise ValueError("Untrusted production host record") from error
    if (path.is_symlink() or path.resolve() != path or not path.is_file()
            or info.st_uid != 0 or info.st_gid != 0 or info.st_nlink != 1
            or info.st_mode & 0o777 != mode or not 0 < info.st_size <= MAX_BYTES):
        raise ValueError("Untrusted production host record")
    return path


def _identity(data):
    if not isinstance(data, dict) or set(data) != set(FIELDS) or data.get("schema") != SCHEMA:
        raise ValueError("Unexpected production host record")
    if not isinstance(data["hostname"], str) or HOSTNAME.fullmatch(data["hostname"]) is None:
        raise ValueError("Invalid production hostname")
    address = ipaddress.IPv4Address(data["private_ipv4"])
    if (not address.is_private or address.is_loopback or address.is_link_local
            or address.is_multicast or address.is_unspecified):
        raise ValueError("Invalid production private address")
    if (not isinstance(data["instance_id"], str) or INSTANCE.fullmatch(data["instance_id"]) is None
            or not isinstance(data["managed_node"], str) or NODE.fullmatch(data["managed_node"]) is None
            or not isinstance(data["account"], str) or re.fullmatch(r"[0-9]{12}", data["account"]) is None
            or not isinstance(data["region"], str) or re.fullmatch(r"[a-z]{2}-[a-z]+-[0-9]", data["region"]) is None
            or not isinstance(data["approval_ref"], str) or REF.fullmatch(data["approval_ref"]) is None
            or type(data["approved_at"]) is not int or data["approved_at"] <= 0):
        raise ValueError("Invalid production host identity")
    return data


def read(path=RECORD):
    raw = _record_file(path).read_bytes()
    value = json.loads(raw)
    if canonical(value) != raw:
        raise ValueError("Non-canonical production host record")
    return _identity(value)


def read_approval(path):
    """Operator admission; its exact host is checked against the observed one."""
    return json.loads(_record_file(path).read_bytes())


def hostname(path=RECORD):
    return read(path)["hostname"]


def verify(path=RECORD, *, hostname=None):
    """Fail closed unless the record names the observed host exactly."""
    data = read(path)
    observed = os.uname().nodename if hostname is None else hostname
    if data["hostname"] != observed:
        raise ValueError("Production host identity mismatch")
    return data


def approve(approval, *, now, observed_hostname=None, observed_addresses=()):
    """Validate an operator admission; returns the durable identity record."""
    if (not isinstance(approval, dict) or set(approval) != set(ADMISSION_FIELDS)
            or approval.get("schema") != ADMISSION_SCHEMA or approval.get("state") != APPROVED):
        raise ValueError("Unexpected production host admission")
    if (not isinstance(approval["approval_ref"], str) or REF.fullmatch(approval["approval_ref"]) is None
            or not isinstance(approval["source_sha"], str) or SHA.fullmatch(approval["source_sha"]) is None
            or type(approval["full_ci"]) is not int or approval["full_ci"] <= 0
            or type(approval["valid_until"]) is not int
            or not now < approval["valid_until"] <= now + 86400):
        raise ValueError("Expired or incomplete production host admission")
    record = {"schema": SCHEMA, "hostname": approval["hostname"],
              "private_ipv4": approval["private_ipv4"],
              "instance_id": approval["instance_id"], "managed_node": approval["managed_node"],
              "account": approval["account"], "region": approval["region"],
              "approval_ref": approval["approval_ref"], "approved_at": int(now)}
    _identity(record)
    observed = os.uname().nodename if observed_hostname is None else observed_hostname
    if record["hostname"] != observed:
        raise ValueError("Admission does not name the observed host")
    if observed_addresses and record["private_ipv4"] not in observed_addresses:
        raise ValueError("Admission does not name an observed address")
    return record


def store(record, *, path=RECORD, replace=False, archive_name=ARCHIVE, reader=None):
    """Idempotent publication; migration archives the previous record once."""
    reader = read if reader is None else reader
    path = Path(path)
    parent = path.parent
    info = parent.lstat()
    if (parent.is_symlink() or parent.resolve() != parent or not parent.is_dir()
            or info.st_uid != 0 or info.st_mode & 0o077):
        raise ValueError("Private root-only admission directory required")
    if os.path.lexists(path):
        current = reader(path)
        if current == record:
            return {"state": "unchanged", "approval_ref": record["approval_ref"]}
        if not replace:
            raise ValueError("Existing admission differs; explicit migration required")
        archive = path.with_name(archive_name)
        if os.path.lexists(archive):
            raise ValueError("Previous admission already archived; review before migration")
        os.rename(path, archive)
    fd, temporary = tempfile.mkstemp(dir=parent, prefix=".production-host-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(canonical(record))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.lexists(temporary):
            os.unlink(temporary)
    if reader(path) != record:
        raise ValueError("Admission readback mismatch")
    return {"state": "installed", "approval_ref": record["approval_ref"]}


def install(approval, *, now, path=RECORD, replace=False, observed_hostname=None,
            observed_addresses=()):
    record = approve(approval, now=now, observed_hostname=observed_hostname,
                     observed_addresses=observed_addresses)
    return store(record, path=path, replace=replace)
