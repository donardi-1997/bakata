"""Parse production backup receipts into separate operational states.

Read-only and offline: receives JSON documents already fetched by the
collector (which owns S3 access). Never accepts or returns dump content,
WordPress archive content, credentials or object listings.

Four facts stay independent: availability, reported integrity, freshness and
the disposable restore drill. A reported checksum never proves a restore.
"""
import datetime as dt
import re

REMOTE_SCHEMA = "bakata-remote-backup-v1"
DRILL_SCHEMA = "bakata-candidate-backup-restore-v1"
DRILL_SCHEMA_V2 = "bakata-candidate-backup-restore-v2"
# Two reviewed hosts only. Kept local because this directory is not a package;
# scripts/test_bakata_ops_backup_receipts.py cross-checks the shared registry.
CANDIDATE = "bakata-prod-2gb"
DESTINATION = "bakata-prod-4gb"
CANDIDATES = frozenset((CANDIDATE, DESTINATION))
HOSTS = {CANDIDATE: "ip-172-26-0-229", DESTINATION: "ip-172-26-7-217"}
SHA = re.compile(r"[a-f0-9]{40}")
SHA256 = re.compile(r"[a-f0-9]{64}")
REQUIRED_OBJECTS = ("database.sql.gz", "wordpress.tar.gz", "receipt.json", "restore-drill-receipt.json")
MAX_AGE = dt.timedelta(hours=24)
MAX_BYTES = 10 ** 12


def _stamp(value):
    try:
        stamp = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None
    return stamp if stamp.tzinfo is not None else None


def _size(value):
    return type(value) is int and 0 < value <= MAX_BYTES


def remote_receipt(value, now=None):
    """Availability, reported integrity and freshness of the remote copy."""
    unknown = {"available": "unknown", "integrity": "unknown", "freshness": "unknown",
               "captured": None, "source_commit": None, "restore_verified": False}
    if (type(value) is not dict or value.get("schema") != REMOTE_SCHEMA
            or value.get("candidate") not in CANDIDATES):
        return unknown
    objects = value.get("objects")
    if type(objects) is not dict:
        return unknown
    integrity = "verified"
    for name in REQUIRED_OBJECTS:
        row = objects.get(name)
        if (type(row) is not dict or not _size(row.get("bytes"))
                or not isinstance(row.get("sha256"), str) or not SHA256.fullmatch(row["sha256"])
                or not isinstance(row.get("version"), str) or not row["version"]):
            integrity = "unknown"
            break
    captured = None
    match = re.fullmatch(r"backup-([0-9]{8}T[0-9]{6}Z)", str(value.get("backup") or ""))
    if match:
        try:
            captured = dt.datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
        except ValueError:
            captured = None
    freshness = "unknown"
    if captured is not None and isinstance(now, dt.datetime) and now.tzinfo is not None:
        age = now - captured
        freshness = "fresh" if dt.timedelta(0) <= age <= MAX_AGE else "stale"
    commit = value.get("source_commit")
    return {"available": "listed", "integrity": integrity, "freshness": freshness,
            "captured": captured.isoformat() if captured else None,
            "source_commit": commit if isinstance(commit, str) and SHA.fullmatch(commit) else None,
            # The producer's own flag is never promoted to a verified restore.
            "restore_verified": False}


def restore_receipt(value):
    """Outcome of the disposable drill only; never a production restore claim."""
    unknown = {"state": "unknown", "tables": None, "files": None, "network": None}
    if type(value) is not dict:
        return unknown
    schema = value.get("schema")
    if schema == DRILL_SCHEMA:
        # v1 has no restore-host binding and was only produced on the origin.
        if value.get("candidate") != CANDIDATE:
            return unknown
    elif schema == DRILL_SCHEMA_V2:
        source, running = value.get("source_candidate"), value.get("restore_candidate")
        if (source not in CANDIDATES or running not in CANDIDATES
                or value.get("restore_hostname") != HOSTS.get(running)
                or (source == DESTINATION and running == CANDIDATE)):
            return unknown
    else:
        return unknown
    if (value.get("deployment_authorized") is not False
            or value.get("production_activated") is not False or value.get("network") != "none"):
        return unknown
    tables, files = value.get("restored_table_count"), value.get("restored_file_count")
    if (type(tables) is not int or not 0 < tables <= 10000
            or type(files) is not int or not 0 < files <= 10 ** 7):
        return unknown
    return {"state": "verified-disposable" if value.get("status") == "verified-disposable-restore" else "unknown",
            "tables": tables, "files": files, "network": "none"}


def combine(remote, restore):
    """One bounded view; every field keeps its own provenance."""
    return {"availability": remote.get("available", "unknown"),
            "integrity": remote.get("integrity", "unknown"),
            "freshness": remote.get("freshness", "unknown"),
            "restore": restore.get("state", "unknown"),
            "captured": remote.get("captured"),
            "source_commit": remote.get("source_commit"),
            "restore_tables": restore.get("tables"),
            "restore_files": restore.get("files")}
