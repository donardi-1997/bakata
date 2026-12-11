"""Stable identity of a bakata-composite-runtime-v1 release.

The commercial runtime is identified by the SHA-256 of its canonical
manifest, never by container names or IDs. A changed or unreadable
manifest fails closed.
"""
import hashlib
import json
from pathlib import Path
import re

SCHEMA = "bakata-composite-runtime-v1"
FIELDS = ("schema", "source_commit", "bpr_artifact_sha256",
          "auxiliary_manifest_sha256", "files")
FILE_FIELDS = ("path", "sha256", "bytes")
MAX_BYTES = 16*1024*1024
MAX_FILES = 200000
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _trusted(path):
    path = Path(path)
    info = path.lstat()
    if (path.is_symlink() or path.resolve() != path or not path.is_file()
            or info.st_uid != 0 or info.st_gid != 0 or info.st_nlink != 1
            or info.st_mode & 0o777 not in (0o400, 0o444)
            or not 0 < info.st_size <= MAX_BYTES):
        raise ValueError("Untrusted composite runtime manifest")
    for parent in path.parents:
        parent_info = parent.lstat()
        if (parent.resolve() != parent or parent_info.st_uid != 0
                or parent_info.st_mode & 0o022):
            raise ValueError("Untrusted composite runtime ancestor")
    return path


def _valid(value):
    if not isinstance(value, dict) or set(value) != set(FIELDS) or value.get("schema") != SCHEMA:
        raise ValueError("Unexpected composite runtime manifest")
    if (not isinstance(value["source_commit"], str) or SHA.fullmatch(value["source_commit"]) is None
            or not isinstance(value["bpr_artifact_sha256"], str)
            or DIGEST.fullmatch(value["bpr_artifact_sha256"]) is None
            or not isinstance(value["auxiliary_manifest_sha256"], str)
            or DIGEST.fullmatch(value["auxiliary_manifest_sha256"]) is None):
        raise ValueError("Invalid composite runtime identity")
    files = value["files"]
    if not isinstance(files, list) or not 0 < len(files) <= MAX_FILES:
        raise ValueError("Invalid composite runtime file inventory")
    previous = None
    for entry in files:
        if not isinstance(entry, dict) or set(entry) != set(FILE_FIELDS):
            raise ValueError("Invalid composite runtime file entry")
        name = entry["path"]
        if (not isinstance(name, str) or not 0 < len(name) <= 4096 or name.startswith("/")
                or "\\" in name or "\x00" in name
                or any(part in ("", ".", "..") for part in name.split("/"))):
            raise ValueError("Unsafe composite runtime path")
        if previous is not None and name <= previous:
            raise ValueError("Composite runtime paths are not strictly ordered")
        previous = name
        if (not isinstance(entry["sha256"], str) or DIGEST.fullmatch(entry["sha256"]) is None
                or type(entry["bytes"]) is not int or entry["bytes"] < 0):
            raise ValueError("Invalid composite runtime file metadata")
    return value


def read(path):
    raw = _trusted(path).read_bytes()
    return _valid(json.loads(raw))


def digest(path):
    """Identity used by the release directory: SHA-256 of exact bytes."""
    return hashlib.sha256(_trusted(path).read_bytes()).hexdigest()


def identity(manifest):
    """Canonical digest for newly produced manifests, not a file readback."""
    return hashlib.sha256(canonical(_valid(manifest))).hexdigest()


def verify(path, expected):
    """Return the manifest only when its exact byte identity is pinned."""
    if not isinstance(expected, str) or DIGEST.fullmatch(expected) is None:
        raise ValueError("Exact composite runtime digest required")
    if digest(path) != expected:
        raise ValueError("Composite runtime identity drift")
    return read(path)
