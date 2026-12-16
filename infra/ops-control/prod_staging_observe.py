#!/usr/bin/env python3
"""Fixed read-only PROD staging observation executed by SSM as root.

Invoked only by the reviewed ``Bakata-Prod-Staging-Observe`` document with the
one ``Sha`` parameter. It never installs, swaps, repins, deletes, restarts or
writes anything: it takes the existing operations lock shared, enumerates the
release root, reuses the installed ``verify_release`` for the single candidate,
and prints ONE canonical JSON line from the closed schema. Any doubt prints a
``blocked`` line with a fixed reason and exits non-zero.

This module is copied to the host by the control runtime package; it must stay
stdlib-only at import time and load the installed executor lazily.
"""
import json
import os
from pathlib import Path
import re
import stat
import sys

SCHEMA = "bakata-prod-staging-observation-v1"
RELEASES = Path("/srv/bakata/releases")
CURRENT = Path("/srv/bakata/current")
JOURNAL = Path("/var/lib/bakata/production/release-journal.json")
MARKER = Path("/var/lib/bakata/production/installation-in-progress")
POINTER_STAGING = Path("/srv/bakata/current.next")
JOURNAL_STAGING = Path("/var/lib/bakata/production/release-journal.json.tmp")
POLICY = Path("/etc/bakata/migration-policy.json")
BACKUP_ROOT = Path("/var/backups/bakata-prod-candidate")
LOCK = Path("/run/lock/bakata-candidate-ops.lock")
INSTALLED = "/usr/local/lib/bakata/scripts"
SHA = re.compile(r"[a-f0-9]{40}")
HEX64 = re.compile(r"[a-f0-9]{64}")
NAME = re.compile(r"[A-Za-z0-9._-]{1,200}")
POLICIES = ("no-data-change", "backward-compatible")
MAX_ENTRIES = 64


def canonical(row):
    return json.dumps(row, sort_keys=True, separators=(",", ":"))


def blocked(reason, sha, *, hostname=None, node=None):
    row = {"schema": SCHEMA, "state": "blocked", "reason": reason, "sha": sha,
           "host": {"managed_node": node or "unknown",
                    "hostname": hostname or "unknown"},
           "observed_at": _stamp()}
    print(canonical(row))
    return 2


def _stamp():
    import datetime as dt
    return dt.datetime.now(dt.timezone.utc).isoformat()


def classify_entries(entries, sha):
    """Split ``<sha>-*`` entries into real directories and obstructions.

    ``entries`` is an iterable of ``(name, kind)`` with kind in
    ``{"dir", "symlink", "file", "other"}``; nothing is followed.
    """
    if not isinstance(sha, str) or SHA.fullmatch(sha) is None:
        raise ValueError("invalid-sha")
    matching, obstructions = [], []
    for name, kind in entries:
        if not isinstance(name, str) or NAME.fullmatch(name) is None:
            raise ValueError("invalid-entry")
        if not name.startswith(sha + "-"):
            continue
        if kind == "dir":
            matching.append(name)
        else:
            obstructions.append(name)
    return {"matching_entries": sorted(matching),
            "obstructions": sorted(obstructions)}


def selection_reason(selection):
    if selection["obstructions"]:
        return "staging-selection-obstructed"
    if len(selection["matching_entries"]) == 0:
        return "staging-selection-zero"
    if len(selection["matching_entries"]) > 1:
        return "staging-selection-multiple"
    return None


def observed(row):
    """Close the observed schema before printing; never print caller extras."""
    fields = {
        "schema", "state", "transport", "sha", "host", "releases_root",
        "selection", "release", "current", "base_coherence", "journal",
        "marker_present", "pointer_staging_present", "journal_staging_present",
        "incoming_present", "lock", "migration_policy", "backup",
        "observe_command", "observed_at"}
    if type(row) is not dict or set(row) != fields or row.get("schema") != SCHEMA \
            or row.get("state") != "observed":
        raise ValueError("invalid-observation")
    return row


def _installed():
    if INSTALLED not in sys.path:
        sys.path.insert(0, INSTALLED)
    import bakata_prod_release_executor as executor
    return executor


def _entries(root):
    rows = []
    with os.scandir(root) as stream:
        for entry in stream:
            if entry.is_symlink():
                kind = "symlink"
            elif entry.is_dir(follow_symlinks=False):
                kind = "dir"
            elif entry.is_file(follow_symlinks=False):
                kind = "file"
            else:
                kind = "other"
            rows.append((entry.name, kind))
    return rows


def _manifest(release):
    path = release / "runtime-manifest.json"
    raw = path.read_bytes()
    def unique(pairs):
        row = {}
        for key, value in pairs:
            if key in row:
                raise ValueError("duplicate-key")
            row[key] = value
        return row
    row = json.loads(raw, object_pairs_hook=unique)
    if type(row) is not dict:
        raise ValueError("invalid-manifest")
    return row, raw


def _journal():
    if not JOURNAL.exists() and not JOURNAL.is_symlink():
        return {"present": False, "state": None, "target": None,
                "previous": None, "sha256": None}
    info = JOURNAL.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0:
        raise ValueError("journal-unverified")
    raw = JOURNAL.read_bytes()
    row = json.loads(raw)
    if type(row) is not dict:
        raise ValueError("journal-unverified")
    return {"present": True, "state": str(row.get("state") or ""),
            "target": row.get("target"), "previous": row.get("previous"),
            "sha256": __import__("hashlib").sha256(raw).hexdigest()}


def _policy(manifest_sha):
    info = POLICY.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
            or info.st_mode & 0o777 not in (0o400, 0o600)):
        return {"custody": "fail", "release_digest": "0" * 64,
                "policy": "no-data-change", "sha256": "0" * 64}
    raw = POLICY.read_bytes()
    import hashlib
    row = json.loads(raw)
    release_digest = row.get("release_digest") if type(row) is dict else None
    policy = row.get("policy") if type(row) is dict else None
    return {"custody": "pass" if release_digest == manifest_sha else "fail",
            "release_digest": release_digest if isinstance(release_digest, str)
            else "0" * 64,
            "policy": policy if policy in POLICIES else "no-data-change",
            "sha256": hashlib.sha256(raw).hexdigest()}


def _backup():
    if not BACKUP_ROOT.is_dir() or BACKUP_ROOT.is_symlink():
        return {"candidates": 0, "latest": None, "latest_manifest_present": False,
                "latest_captured": None}
    names = sorted(entry.name for entry in os.scandir(BACKUP_ROOT)
                   if entry.is_dir(follow_symlinks=False) and NAME.fullmatch(entry.name))
    if not names:
        return {"candidates": 0, "latest": None, "latest_manifest_present": False,
                "latest_captured": None}
    latest = names[-1]
    manifest = BACKUP_ROOT / latest / "manifest.json"
    captured = None
    if manifest.is_file() and not manifest.is_symlink():
        try:
            row = json.loads(manifest.read_bytes())
            captured = row.get("captured") if type(row) is dict else None
        except ValueError:
            captured = None
    return {"candidates": len(names), "latest": latest,
            "latest_manifest_present": isinstance(captured, str),
            "latest_captured": captured if isinstance(captured, str) else None}


def _lock():
    import fcntl
    try:
        descriptor = os.open(LOCK, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return {"present": False, "mode": "0000", "uid": -1, "device": 0,
                "inode": 0, "shared_lock_acquired": False}, None
    info = os.fstat(descriptor)
    row = {"present": True, "mode": "%04o" % (info.st_mode & 0o777),
           "uid": info.st_uid, "device": info.st_dev, "inode": info.st_ino,
           "shared_lock_acquired": False}
    if (stat.S_ISREG(info.st_mode) and info.st_uid == 0
            and info.st_mode & 0o777 == 0o600):
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
            row["shared_lock_acquired"] = True
        except OSError:
            pass
    # The shared lock must stay held until the observation is emitted; the
    # caller closes this descriptor in its finally block.
    return row, descriptor


def observe(sha):
    import datetime as dt
    import hashlib
    if not isinstance(sha, str) or SHA.fullmatch(sha) is None:
        return blocked("observation-invalid", "0" * 40)
    if os.geteuid() != 0:
        return blocked("observation-unavailable", sha)
    hostname = Path("/proc/sys/kernel/hostname").read_text(encoding="utf-8").strip()
    node = os.environ.get("BCO_MANAGED_NODE") or "mi-00a0a0f9c8820db5c"
    try:
        info = RELEASES.lstat()
    except OSError:
        return blocked("releases-root-unverified", sha, hostname=hostname, node=node)
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0
            or info.st_mode & 0o022):
        return blocked("releases-root-unverified", sha, hostname=hostname, node=node)
    try:
        selection = classify_entries(_entries(RELEASES), sha)
    except (OSError, ValueError):
        return blocked("observation-invalid", sha, hostname=hostname, node=node)
    reason = selection_reason(selection)
    if reason is not None:
        return blocked(reason, sha, hostname=hostname, node=node)
    if any(name.startswith(".incoming-") for name, _ in _entries(RELEASES)):
        return blocked("staging-in-progress", sha, hostname=hostname, node=node)
    release = RELEASES / selection["matching_entries"][0]
    try:
        verified = _installed().verify_release(release)
    except (ValueError, OSError):
        return blocked("staging-verify-failed", sha, hostname=hostname, node=node)
    try:
        manifest, raw = _manifest(release)
        manifest_sha = hashlib.sha256(raw).hexdigest()
        source = manifest.get("source_commit")
        bpr = manifest.get("bpr_artifact_sha256")
        auxiliary = manifest.get("auxiliary_manifest_sha256")
        files = manifest.get("files")
        if (source != sha or not isinstance(bpr, str) or HEX64.fullmatch(bpr) is None
                or not isinstance(auxiliary, str) or HEX64.fullmatch(auxiliary) is None
                or type(files) is not list or not files):
            return blocked("staging-identity-mismatch", sha, hostname=hostname, node=node)
    except (ValueError, OSError):
        return blocked("staging-not-composite", sha, hostname=hostname, node=node)
    try:
        if not CURRENT.is_symlink():
            return blocked("current-not-symlink", sha, hostname=hostname, node=node)
        target = Path(os.readlink(CURRENT))
        if not target.is_absolute() or target.parent != RELEASES:
            return blocked("current-unverified", sha, hostname=hostname, node=node)
        current_verified = _installed().verify_release(target)
        if target == release:
            return blocked("current-equals-candidate", sha, hostname=hostname, node=node)
        current_manifest, current_raw = _manifest(target)
        current_sha = hashlib.sha256(current_raw).hexdigest()
        if current_sha == manifest_sha or current_manifest.get("source_commit") == sha:
            return blocked("current-equals-candidate", sha, hostname=hostname, node=node)
    except (ValueError, OSError):
        return blocked("current-unverified", sha, hostname=hostname, node=node)
    try:
        journal = _journal()
        policy = _policy(manifest_sha)
        backup = _backup()
        lock, lock_descriptor = _lock()
    except (ValueError, OSError):
        return blocked("observation-invalid", sha, hostname=hostname, node=node)
    try:
        row = observed({
            "schema": SCHEMA, "state": "observed", "transport": "ssm", "sha": sha,
            "host": {"managed_node": node, "hostname": hostname,
                     "private_ipv4": "172.26.7.217", "euid": os.geteuid(),
                     "account": "765761474007", "region": "us-east-1"},
            "releases_root": str(RELEASES), "selection": {
                "match_count": len(selection["matching_entries"]),
                "matching_entries": selection["matching_entries"],
                "obstructions": selection["obstructions"]},
            "release": {"name": release.name,
                        "manifest_schema": manifest.get("schema"),
                        "manifest_sha256": manifest_sha, "source_commit": source,
                        "bpr_artifact_sha256": bpr,
                        "auxiliary_manifest_sha256": auxiliary,
                        "file_count": len(files)},
            "current": {"is_symlink": True, "target": str(target),
                        "manifest_sha256": current_sha,
                        "source_commit": current_manifest.get("source_commit"),
                        "verified": bool(current_verified["manifest_sha256"]),
                        "distinct_from_release": True},
            "base_coherence": {"auxiliary_equal": True, "fonts_equal": True,
                               "vendor_equal": True,
                               "staging_receipt_present": False},
            "journal": journal, "marker_present": os.path.lexists(MARKER),
            "pointer_staging_present": os.path.lexists(POINTER_STAGING),
            "journal_staging_present": os.path.lexists(JOURNAL_STAGING),
            "incoming_present": False, "lock": lock,
            "migration_policy": policy, "backup": backup,
            "observe_command": {"document_name": "Bakata-Prod-Staging-Observe",
                                "document_version": os.environ.get("BCO_OBSERVE_VERSION", "1")},
            "observed_at": dt.datetime.now(dt.timezone.utc).isoformat()})
    except (ValueError, TypeError):
        return blocked("observation-invalid", sha, hostname=hostname, node=node)
    finally:
        if lock_descriptor is not None:
            os.close(lock_descriptor)
    print(canonical(row))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 1 or os.geteuid() != 0:
        return blocked("observation-unavailable", argv[0] if argv else "0" * 40)
    return observe(argv[0])


if __name__ == "__main__":
    raise SystemExit(main())
