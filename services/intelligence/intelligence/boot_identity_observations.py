"""Append-only observations re-anchoring the boot install receipt (B5).

The install receipt (``accepted.json``) is immutable evidence: the daemon
and commerce identities it binds are never edited here. After an approved
daemon restart or commercial swap, a new observation (new ``InvocationID``,
``MainPID``, container IDs or ``StartedAt``) is appended explicitly to a
hash-chained journal anchored to the receipt digest. Production
verification resolves the effective identity through the chain, so a
legitimate swap is reviewable and any drift without a chained observation
still fails closed.

Boundary: the chain detects tampering with recorded entries and binds
each observation to the original receipt. A hostile actor with root on
the host, who can append a correctly chained entry, is outside this
boundary: root already controls the firewall, systemd units and this
journal's directory.
"""
import hashlib
import json
from pathlib import Path
import os
import re
import stat

from . import production_host

ROOT = Path("/var/lib/bakata-research/boot-install")
JOURNAL = ROOT/"identity-observations.jsonl"
SCHEMA = "bakata-boot-identity-observation-v1"
FIELDS = ("schema", "seq", "prev_sha256", "receipt_sha256", "kind",
          "observed_at", "approval_ref", "full_ci", "observed", "entry_sha256")
DOCKER_FIELDS = ("MainPID", "InvocationID", "ActiveState")
COMMERCE_FIELDS = ("mode", "release", "wp", "db")
CONTAINER_FIELDS = ("id", "name", "started_at")
KINDS = ("daemon", "commerce")
REF = re.compile(r"[A-Za-z0-9._-]{1,100}")
DIGEST = re.compile(r"[0-9a-f]{64}")
INVOCATION = re.compile(r"[0-9a-f]{32}")
CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
MAX_JOURNAL = 1024*1024


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def receipt_digest(receipt):
    """Digest over the canonical receipt content; the chain anchor."""
    if not isinstance(receipt, dict):
        raise ValueError("Unexpected boot receipt identity")
    return hashlib.sha256(production_host.canonical(receipt)).hexdigest()


def _entry_digest(entry):
    body = {key: value for key, value in entry.items() if key != "entry_sha256"}
    return hashlib.sha256(production_host.canonical(body)).hexdigest()


def _valid_docker(value):
    if not isinstance(value, dict) or set(value) != set(DOCKER_FIELDS):
        raise ValueError("Invalid daemon identity observation")
    if (not isinstance(value["MainPID"], str) or not value["MainPID"].isdigit()
            or int(value["MainPID"]) <= 0
            or not isinstance(value["InvocationID"], str)
            or INVOCATION.fullmatch(value["InvocationID"]) is None
            or value["ActiveState"] != "active"):
        raise ValueError("Invalid daemon identity observation")
    return value


def _valid_container(value):
    if not isinstance(value, dict) or set(value) != set(CONTAINER_FIELDS):
        raise ValueError("Invalid commerce identity observation")
    if (not isinstance(value["id"], str) or CONTAINER_ID.fullmatch(value["id"]) is None
            or not isinstance(value["name"], str) or not value["name"].startswith("/")
            or len(value["name"]) < 2 or any(ch.isspace() for ch in value["name"])
            or not isinstance(value["started_at"], str) or not value["started_at"]):
        raise ValueError("Invalid commerce identity observation")
    return value


def _valid_commerce(value):
    if not isinstance(value, dict) or set(value) != set(COMMERCE_FIELDS):
        raise ValueError("Invalid commerce identity observation")
    if (value["mode"] != "composite"
            or not isinstance(value["release"], str) or not value["release"]
            or "/" in value["release"] or value["release"] in (".", "..")):
        raise ValueError("Invalid commerce identity observation")
    _valid_container(value["wp"])
    _valid_container(value["db"])
    if value["wp"]["id"] == value["db"]["id"]:
        raise ValueError("Invalid commerce identity observation")
    return value


def _valid_observed(kind, value):
    if kind == "daemon":
        return _valid_docker(value)
    if kind == "commerce":
        return _valid_commerce(value)
    raise ValueError("Unknown identity observation kind")


def _valid_approval(approval_ref, full_ci):
    if (not isinstance(approval_ref, str) or REF.fullmatch(approval_ref) is None
            or type(full_ci) is not int or full_ci <= 0):
        raise ValueError("Invalid identity observation approval")


def _trusted_journal(path):
    path = Path(path)
    try:
        info = path.lstat()
    except OSError as error:
        raise ValueError("Untrusted identity observation journal") from error
    if (path.is_symlink() or path.resolve() != path or not path.is_file()
            or info.st_uid != 0 or info.st_gid != 0 or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
            or not 0 < info.st_size <= MAX_JOURNAL):
        raise ValueError("Untrusted identity observation journal")
    return path


def _check_chain(entries, anchor):
    prev_digest = anchor
    previous_at = 0
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict) or set(entry) != set(FIELDS):
            raise ValueError("Identity observation chain broken")
        if (entry["schema"] != SCHEMA or type(entry["seq"]) is not int
                or entry["seq"] != index
                or entry["prev_sha256"] != prev_digest
                or entry["receipt_sha256"] != anchor
                or not isinstance(entry["prev_sha256"], str)
                or DIGEST.fullmatch(entry["prev_sha256"]) is None
                or not isinstance(entry["receipt_sha256"], str)
                or DIGEST.fullmatch(entry["receipt_sha256"]) is None
                or not isinstance(entry["entry_sha256"], str)
                or DIGEST.fullmatch(entry["entry_sha256"]) is None):
            raise ValueError("Identity observation chain broken")
        _valid_approval(entry["approval_ref"], entry["full_ci"])
        if (type(entry["observed_at"]) is not int or entry["observed_at"] <= 0
                or entry["observed_at"] < previous_at):
            raise ValueError("Identity observation chain broken")
        _valid_observed(entry["kind"], entry["observed"])
        if _entry_digest(entry) != entry["entry_sha256"]:
            raise ValueError("Identity observation chain broken")
        prev_digest = entry["entry_sha256"]
        previous_at = entry["observed_at"]
    return entries


def read_entries(journal_path=JOURNAL, *, receipt_sha256):
    """Validated chain anchored to ``receipt_sha256``; absent journal is empty."""
    path = Path(journal_path)
    try:
        path.lstat()
    except FileNotFoundError:
        return []
    raw = _trusted_journal(path).read_bytes()
    entries = []
    for line in raw.splitlines():
        entry = json.loads(line, object_pairs_hook=_unique)
        if production_host.canonical(entry) != line:
            raise ValueError("Identity observation chain broken")
        entries.append(entry)
    return _check_chain(entries, receipt_sha256)


def resolve(receipt, *, journal_path=JOURNAL):
    """Effective (daemon, commerce) identity re-anchored through the chain.

    Without observations the receipt identity is effective unchanged.
    """
    if (not isinstance(receipt, dict) or "docker" not in receipt
            or "commerce" not in receipt):
        raise ValueError("Unexpected boot receipt identity")
    docker, commerce = receipt["docker"], receipt["commerce"]
    for entry in read_entries(journal_path, receipt_sha256=receipt_digest(receipt)):
        if entry["kind"] == "daemon":
            docker = entry["observed"]
        else:
            commerce = entry["observed"]
    return docker, commerce


def record(receipt, *, kind, observed, observed_at, approval_ref, full_ci,
           journal_path=JOURNAL, now=None):
    """Append one explicit observation; never modifies any receipt."""
    _valid_observed(kind, observed)
    _valid_approval(approval_ref, full_ci)
    if type(observed_at) is not int or observed_at <= 0:
        raise ValueError("Invalid identity observation time")
    if now is not None and (type(now) is not int or observed_at > now):
        raise ValueError("Identity observation from the future")
    anchor = receipt_digest(receipt)
    path = Path(journal_path)
    parent = path.parent
    info = parent.lstat()
    if parent.is_symlink() or parent.resolve() != parent or not parent.is_dir():
        raise ValueError("Untrusted identity observation directory")
    entries = read_entries(path, receipt_sha256=anchor)
    if entries and observed_at < entries[-1]["observed_at"]:
        raise ValueError("Identity observation time regresses")
    entry = {"schema": SCHEMA, "seq": len(entries) + 1,
             "prev_sha256": entries[-1]["entry_sha256"] if entries else anchor,
             "receipt_sha256": anchor, "kind": kind,
             "observed_at": observed_at, "approval_ref": approval_ref,
             "full_ci": full_ci, "observed": observed}
    entry["entry_sha256"] = _entry_digest(entry)
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
            raise ValueError("Untrusted identity observation journal")
        os.fchmod(fd, 0o600)
        os.write(fd, production_host.canonical(entry) + b"\n")
        os.fsync(fd)
    finally:
        os.close(fd)
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    checked = read_entries(path, receipt_sha256=anchor)
    if checked[-1] != entry:
        raise ValueError("Identity observation readback mismatch")
    return entry
