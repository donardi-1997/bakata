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

Temporal revalidation: readers (``read_entries``/``resolve``) reject an
entry whose ``observed_at`` is later than the effective ``now`` (the
injected ``now`` in tests, the system clock in production), with zero
skew tolerance. Monotonicity within the chain is also checked, so an
entry accepted under a different injected clock at write time still
fails closed on read until that time is no longer in the future.

Receipt transition runbook: installing a new boot receipt while this
journal still exists fails closed, because every entry is anchored to
the previous receipt digest. Before installing a new receipt, archive
the current journal with :func:`archive_journal_for_receipt` for the
previous receipt (it renames the journal next to a name derived from
that receipt digest, never overwriting, and returns the public
attestation). Only then install the new receipt and start a fresh
journal anchored to it. The boot installer itself does not archive:
this step is explicit operator runbook, in that order.

Future review (not implemented): binding successive admission records
with a ``previous_sha256`` field. The current admission schemas use
exact field sets, so adding a required field would reject existing
admissions; that needs a versioned, retrocompatible schema change and
is deliberately out of scope here.
"""
import hashlib
import json
from pathlib import Path
import os
import re
import stat
import time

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


def _effective_now(now):
    """Injected clock for tests, system clock otherwise; zero skew."""
    if now is None:
        return int(time.time())
    if type(now) is not int or now <= 0:
        raise ValueError("Invalid identity observation time")
    return now


def _check_chain(entries, anchor, now):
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
        if entry["observed_at"] > now:
            raise ValueError("Identity observation from the future")
        _valid_observed(entry["kind"], entry["observed"])
        if _entry_digest(entry) != entry["entry_sha256"]:
            raise ValueError("Identity observation chain broken")
        prev_digest = entry["entry_sha256"]
        previous_at = entry["observed_at"]
    return entries


def read_entries(journal_path=JOURNAL, *, receipt_sha256, now=None):
    """Validated chain anchored to ``receipt_sha256``; absent journal is empty.

    Entries dated after the effective ``now`` are rejected: the chain is
    revalidated temporally on every read, not only at append time.
    """
    effective_now = _effective_now(now)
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
    return _check_chain(entries, receipt_sha256, effective_now)


def resolve(receipt, *, journal_path=JOURNAL, now=None):
    """Effective (daemon, commerce) identity re-anchored through the chain.

    Without observations the receipt identity is effective unchanged.
    """
    if (not isinstance(receipt, dict) or "docker" not in receipt
            or "commerce" not in receipt):
        raise ValueError("Unexpected boot receipt identity")
    docker, commerce = receipt["docker"], receipt["commerce"]
    for entry in read_entries(journal_path,
                              receipt_sha256=receipt_digest(receipt), now=now):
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
    effective_now = _effective_now(now)
    if observed_at > effective_now:
        raise ValueError("Identity observation from the future")
    anchor = receipt_digest(receipt)
    path = Path(journal_path)
    parent = path.parent
    info = parent.lstat()
    if parent.is_symlink() or parent.resolve() != parent or not parent.is_dir():
        raise ValueError("Untrusted identity observation directory")
    entries = read_entries(path, receipt_sha256=anchor, now=effective_now)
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
    checked = read_entries(path, receipt_sha256=anchor, now=effective_now)
    if checked[-1] != entry:
        raise ValueError("Identity observation readback mismatch")
    return entry


def archive_journal_for_receipt(receipt, *, journal_path=JOURNAL, now=None):
    """Archive the journal anchored to ``receipt`` before a new receipt.

    Runbook step, in order, before installing a new boot receipt:
    archive the journal for the previous receipt with this function,
    then install the new receipt, then start a fresh journal with
    :func:`record` anchored to the new receipt. Installing the new
    receipt first does not corrupt anything, but readmission stays
    blocked by design: the old chain fails closed on anchor mismatch
    and nothing here renames it implicitly.

    The current journal is renamed, in place, to
    ``<stem>-<receipt_sha256><suffix>`` next to itself; the exact bytes
    are preserved and still verify against the previous receipt. An
    existing archive is never overwritten: a second archive for the
    same receipt raises and leaves the current journal untouched. A
    missing journal is a no-op and returns ``None``. A journal whose
    chain does not verify against ``receipt`` (or is future-dated) is
    not archived. Returns the public attestation (digests and counts
    only): the operator preserves it alongside the archive and the
    previous receipt.
    """
    anchor = receipt_digest(receipt)
    path = Path(journal_path)
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    parent = path.parent
    if parent.is_symlink() or parent.resolve() != parent or not parent.is_dir():
        raise ValueError("Untrusted identity observation directory")
    entries = read_entries(path, receipt_sha256=anchor, now=now)
    raw = _trusted_journal(path).read_bytes()
    archive = parent/(path.stem + "-" + anchor + path.suffix)
    if os.path.lexists(archive):
        raise ValueError("Identity observation archive already exists")
    os.rename(path, archive)
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return {"receipt_sha256": anchor, "archived_journal": archive.name,
            "entries": len(entries),
            "last_entry_sha256": entries[-1]["entry_sha256"] if entries else None,
            "journal_sha256": hashlib.sha256(raw).hexdigest()}
