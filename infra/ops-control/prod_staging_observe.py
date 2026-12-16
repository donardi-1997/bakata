#!/usr/bin/env python3
"""Fixed read-only PROD staging observation executed by SSM as root.

Invoked only by the reviewed ``Bakata-Prod-Staging-Observe`` document with the
one ``Sha`` parameter. It never installs, swaps, repins, deletes, restarts or
writes anything: it takes the existing operations lock shared before reading
anything, enumerates the release root, reuses the installed ``verify_release``
for the single candidate, and prints ONE canonical JSON line from the closed
schema. Any doubt prints a ``blocked`` line with a fixed reason and exits
non-zero.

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
HOSTNAME = Path("/proc/sys/kernel/hostname")
ROUTE = Path("/proc/net/route")
SSM_REGISTRATION = Path("/var/lib/amazon/ssm/registration")
INSTALLED = "/usr/local/lib/bakata/scripts"
SHA = re.compile(r"[a-f0-9]{40}")
HEX64 = re.compile(r"[a-f0-9]{64}")
NAME = re.compile(r"[A-Za-z0-9._-]{1,200}")
IFACE = re.compile(r"[A-Za-z0-9._:-]{1,15}")
NODE = re.compile(r"mi-[0-9a-f]{17}")
POLICIES = ("no-data-change", "backward-compatible")
POLICY_SCHEMA = "bakata-migration-policy-v1"
BACKUP_STAMP = re.compile(r"backup-([0-9]{8}T[0-9]{6}Z)")
MAX_ENTRIES = 64
MAX_POLICY_BYTES = 65536
MAX_SUMS_BYTES = 65536
MAX_SUMS_ENTRIES = 32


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


def _owner():
    return getattr(os, "geteuid", lambda: 0)()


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
        "selection", "release", "current", "journal",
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
    if not stat.S_ISREG(info.st_mode) or info.st_uid != _owner():
        raise ValueError("journal-unverified")
    raw = JOURNAL.read_bytes()
    row = json.loads(raw)
    if type(row) is not dict:
        raise ValueError("journal-unverified")
    return {"present": True, "state": str(row.get("state") or ""),
            "target": row.get("target"), "previous": row.get("previous"),
            "sha256": __import__("hashlib").sha256(raw).hexdigest()}


def _policy(manifest_sha):
    """Same custody contract as the installed ``release_executor``.

    Root-owned, single-link, 0400/0600 policy beside a root-owned
    non-group/world-writable directory, opened without following a symlink and
    re-checked by inode/device/size after open. Any doubt is a ``fail`` row.
    """
    fail = {"custody": "fail", "release_digest": "0" * 64,
            "policy": "no-data-change", "sha256": "0" * 64}
    import hashlib
    try:
        info = POLICY.lstat()
        if POLICY.is_symlink():
            return fail
        parent = POLICY.parent
        if parent.is_symlink() or not parent.is_dir():
            return fail
        owner = _owner()
        if os.name == "posix":
            parent_info = parent.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner
                    or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)
                    or parent_info.st_uid != owner or parent_info.st_mode & 0o022):
                return fail
        elif not stat.S_ISREG(info.st_mode):
            return fail
        descriptor = os.open(POLICY, os.O_RDONLY
                             | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as stream:
            current = os.fstat(stream.fileno())
            if (current.st_ino, current.st_dev, current.st_size) != (
                    info.st_ino, info.st_dev, info.st_size):
                return fail
            raw = stream.read(MAX_POLICY_BYTES + 1)
    except OSError:
        return fail
    if len(raw) > MAX_POLICY_BYTES:
        return fail
    try:
        row = json.loads(raw)
    except (ValueError, TypeError):
        return fail
    if type(row) is not dict or row.get("schema") != POLICY_SCHEMA:
        return fail
    release_digest, policy = row.get("release_digest"), row.get("policy")
    evidence = row.get("evidence")
    if (not isinstance(release_digest, str)
            or HEX64.fullmatch(release_digest) is None
            or policy not in POLICIES
            or not isinstance(evidence, str) or not evidence.strip()):
        return fail
    return {"custody": "pass" if release_digest == manifest_sha else "fail",
            "release_digest": release_digest, "policy": policy,
            "sha256": hashlib.sha256(raw).hexdigest()}


def _backup_stamp(name):
    """Capture time from the directory name, exactly like the executor."""
    import datetime as dt
    match = BACKUP_STAMP.fullmatch(name)
    if match is None:
        return None
    try:
        return dt.datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(
            tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def _backup_sums(folder):
    """Validate the real backup layout: ``SHA256SUMS`` plus matching bytes.

    Real candidate backups carry ``SHA256SUMS`` and ``receipt.json`` (there is
    no ``manifest.json``); the capture time comes from the directory name.
    Bounded entry count; every referenced member is read once, streaming.
    """
    import hashlib
    manifest = folder / "SHA256SUMS"
    info = manifest.lstat()
    if (not stat.S_ISREG(info.st_mode) or manifest.is_symlink()
            or info.st_uid != _owner() or info.st_size > MAX_SUMS_BYTES):
        raise ValueError("invalid-backup-manifest")
    rows = {}
    for line in manifest.read_text(encoding="ascii").splitlines():
        match = re.fullmatch(r"([a-f0-9]{64})  ([A-Za-z0-9][A-Za-z0-9._-]{0,199})",
                             line)
        if match is None or match.group(2) in rows:
            raise ValueError("invalid-backup-manifest")
        rows[match.group(2)] = match.group(1)
    if not rows or len(rows) > MAX_SUMS_ENTRIES:
        raise ValueError("invalid-backup-manifest")
    receipt = folder / "receipt.json"
    receipt_info = receipt.lstat()
    if (not stat.S_ISREG(receipt_info.st_mode) or receipt.is_symlink()
            or receipt_info.st_uid != _owner()):
        raise ValueError("invalid-backup-receipt")
    for name, expected in rows.items():
        member = folder / name
        member_info = member.lstat()
        if (not stat.S_ISREG(member_info.st_mode) or member.is_symlink()
                or member_info.st_uid != _owner() or member_info.st_size <= 0):
            raise ValueError("invalid-backup-member")
        digest = hashlib.sha256()
        with member.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != expected:
            raise ValueError("backup-checksum-mismatch")
    return rows


def _backup():
    empty = {"candidates": 0, "latest": None, "latest_manifest_present": False,
             "latest_captured": None}
    try:
        if not BACKUP_ROOT.is_dir() or BACKUP_ROOT.is_symlink():
            return empty
        names = sorted(entry.name for entry in os.scandir(BACKUP_ROOT)
                       if entry.is_dir(follow_symlinks=False)
                       and NAME.fullmatch(entry.name))
    except OSError:
        return empty
    if not names:
        return empty
    latest = names[-1]
    captured = _backup_stamp(latest)
    present = False
    if captured is not None:
        try:
            _backup_sums(BACKUP_ROOT / latest)
        except (OSError, ValueError):
            present = False
        else:
            present = True
    return {"candidates": len(names), "latest": latest,
            "latest_manifest_present": present,
            "latest_captured": captured.isoformat() if captured is not None else None}


def _lock():
    import fcntl
    absent = {"present": False, "mode": "0000", "uid": -1, "device": 0,
              "inode": 0, "shared_lock_acquired": False}
    try:
        descriptor = os.open(LOCK, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return absent, None
    try:
        info = os.fstat(descriptor)
    except OSError:
        os.close(descriptor)
        return absent, None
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
    # Held by the caller until after the observation is printed.
    return row, descriptor


def _default_interface(route_text):
    """Primary interface: the up default route with the lowest metric."""
    best = None
    for line in route_text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 8:
            continue
        try:
            destination, flags = int(fields[1], 16), int(fields[3], 16)
            metric = int(fields[6])
        except ValueError:
            continue
        if IFACE.fullmatch(fields[0]) is None:
            continue
        if destination == 0 and flags & 0x1:  # RTF_UP
            if best is None or metric < best[0]:
                best = (metric, fields[0])
    if best is None:
        raise ValueError("default-route-unavailable")
    return best[1]


def _primary_ipv4():
    """Real address of the default-route interface; never the expected pin."""
    import fcntl
    import socket
    import struct
    interface = _default_interface(ROUTE.read_text(encoding="ascii"))
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        request = struct.pack("256s", interface.encode("ascii"))
        reply = fcntl.ioctl(probe.fileno(), 0x8915, request)  # SIOCGIFADDR
        return socket.inet_ntoa(reply[20:24])
    finally:
        probe.close()


def _managed_node(path=SSM_REGISTRATION):
    """Identity registered by the SSM agent itself; no environment fallback."""
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or path.is_symlink()
            or info.st_uid != _owner() or not 0 < info.st_size <= 65536):
        raise ValueError("agent-registration-unverified")
    try:
        row = json.loads(path.read_bytes())
    except ValueError:
        raise ValueError("agent-registration-unverified") from None
    node = row.get("ManagedInstanceID") if type(row) is dict else None
    if not isinstance(node, str) or NODE.fullmatch(node) is None:
        raise ValueError("agent-registration-unverified")
    return node


def observe(sha):
    import datetime as dt
    import hashlib
    if not isinstance(sha, str) or SHA.fullmatch(sha) is None:
        return blocked("observation-invalid", "0" * 40)
    if os.geteuid() != 0:
        return blocked("observation-unavailable", sha)
    # Static host identity is read before the lock only so that a blocked row
    # can name the real host. Every release/journal/policy/backup read below
    # happens while the shared operations lock is held.
    hostname = node = private_ipv4 = None
    try:
        hostname = HOSTNAME.read_text(encoding="utf-8").strip()
    except OSError:
        pass
    try:
        node = _managed_node()
    except (OSError, ValueError):
        pass
    try:
        private_ipv4 = _primary_ipv4()
    except (OSError, ValueError):
        pass
    if hostname is None or node is None or private_ipv4 is None:
        return blocked("observation-unavailable", sha,
                       hostname=hostname, node=node)
    lock, lock_descriptor = _lock()
    try:
        if lock["present"] and not lock["shared_lock_acquired"]:
            return blocked("operations-lock-busy", sha,
                           hostname=hostname, node=node)
        if not lock["present"] or lock["mode"] != "0600" or lock["uid"] != 0:
            return blocked("operations-lock-unverified", sha,
                           hostname=hostname, node=node)
        try:
            info = RELEASES.lstat()
        except OSError:
            return blocked("releases-root-unverified", sha,
                           hostname=hostname, node=node)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o022):
            return blocked("releases-root-unverified", sha,
                           hostname=hostname, node=node)
        try:
            selection = classify_entries(_entries(RELEASES), sha)
        except (OSError, ValueError):
            return blocked("observation-invalid", sha,
                           hostname=hostname, node=node)
        reason = selection_reason(selection)
        if reason is not None:
            return blocked(reason, sha, hostname=hostname, node=node)
        if any(name.startswith(".incoming-") for name, _ in _entries(RELEASES)):
            return blocked("staging-in-progress", sha,
                           hostname=hostname, node=node)
        release = RELEASES / selection["matching_entries"][0]
        try:
            verified = _installed().verify_release(release)
        except (ValueError, OSError):
            return blocked("staging-verify-failed", sha,
                           hostname=hostname, node=node)
        try:
            manifest, raw = _manifest(release)
            manifest_sha = hashlib.sha256(raw).hexdigest()
            source = manifest.get("source_commit")
            bpr = manifest.get("bpr_artifact_sha256")
            auxiliary = manifest.get("auxiliary_manifest_sha256")
            files = manifest.get("files")
            if (source != sha or not isinstance(bpr, str)
                    or HEX64.fullmatch(bpr) is None
                    or not isinstance(auxiliary, str)
                    or HEX64.fullmatch(auxiliary) is None
                    or type(files) is not list or not files):
                return blocked("staging-identity-mismatch", sha,
                               hostname=hostname, node=node)
        except (ValueError, OSError):
            return blocked("staging-not-composite", sha,
                           hostname=hostname, node=node)
        try:
            if not CURRENT.is_symlink():
                return blocked("current-not-symlink", sha,
                               hostname=hostname, node=node)
            target = Path(os.readlink(CURRENT))
            if not target.is_absolute() or target.parent != RELEASES:
                return blocked("current-unverified", sha,
                               hostname=hostname, node=node)
            current_verified = _installed().verify_release(target)
            if target == release:
                return blocked("current-equals-candidate", sha,
                               hostname=hostname, node=node)
            current_manifest, current_raw = _manifest(target)
            current_sha = hashlib.sha256(current_raw).hexdigest()
            if current_sha == manifest_sha or \
                    current_manifest.get("source_commit") == sha:
                return blocked("current-equals-candidate", sha,
                               hostname=hostname, node=node)
        except (ValueError, OSError):
            return blocked("current-unverified", sha,
                           hostname=hostname, node=node)
        try:
            journal = _journal()
            policy = _policy(manifest_sha)
            backup = _backup()
        except (ValueError, OSError):
            return blocked("observation-invalid", sha,
                           hostname=hostname, node=node)
        try:
            row = observed({
                "schema": SCHEMA, "state": "observed", "transport": "ssm",
                "sha": sha,
                "host": {"managed_node": node, "hostname": hostname,
                         "private_ipv4": private_ipv4, "euid": os.geteuid(),
                         "account": "765761474007", "region": "us-east-1"},
                "releases_root": str(RELEASES), "selection": {
                    "match_count": len(selection["matching_entries"]),
                    "matching_entries": selection["matching_entries"],
                    "obstructions": selection["obstructions"]},
                "release": {"name": release.name,
                            "manifest_schema": manifest.get("schema"),
                            "manifest_sha256": manifest_sha,
                            "source_commit": source,
                            "bpr_artifact_sha256": bpr,
                            "auxiliary_manifest_sha256": auxiliary,
                            "file_count": len(files)},
                "current": {"is_symlink": True, "target": str(target),
                            "manifest_sha256": current_sha,
                            "source_commit": current_manifest.get("source_commit"),
                            "verified": bool(current_verified["manifest_sha256"]),
                            "distinct_from_release": True},
                "journal": journal, "marker_present": os.path.lexists(MARKER),
                "pointer_staging_present": os.path.lexists(POINTER_STAGING),
                "journal_staging_present": os.path.lexists(JOURNAL_STAGING),
                "incoming_present": False, "lock": lock,
                "migration_policy": policy, "backup": backup,
                "observe_command": {"document_name": "Bakata-Prod-Staging-Observe",
                                    "document_version": os.environ.get(
                                        "BCO_OBSERVE_VERSION", "1")},
                "observed_at": dt.datetime.now(dt.timezone.utc).isoformat()})
        except (ValueError, TypeError):
            return blocked("observation-invalid", sha,
                           hostname=hostname, node=node)
        print(canonical(row))
        return 0
    finally:
        if lock_descriptor is not None:
            os.close(lock_descriptor)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 1 or os.geteuid() != 0:
        return blocked("observation-unavailable", argv[0] if argv else "0" * 40)
    return observe(argv[0])


if __name__ == "__main__":
    raise SystemExit(main())
