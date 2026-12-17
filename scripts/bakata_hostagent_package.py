#!/usr/bin/env python3
"""Reproducible, inert packaging for the Host Agent (offline tool).

Builds a deterministic ZIP containing exactly the ``infra/host-agent``
tree of an exact, clean git commit, plus an in-package manifest and an
external manifest carrying the package digest. Supports offline
verification, an inert DESTDIR-staged install (never writes outside the
given destdir, never runs daemon-reload/enable/start, never touches
/etc/systemd/system) and a guarded rollback of such staged installs.

This tool embeds no signer binary and no secrets: the real Roles
Anywhere signer, PKI and credentials are provisioned separately (see
docs/host-agent-signer-accreditation.md). Activation on a real host is
a separate, explicitly authorized operation and is NOT performed here.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
import zlib
from datetime import datetime, timezone

SCHEMA = "bakata-host-agent-package-manifest-v1"
EXTERNAL_SCHEMA = "bakata-host-agent-package-external-manifest-v1"
INSTALL_RECEIPT_SCHEMA = "bakata-host-agent-package-install-v1"
ROLLBACK_RECORD_SCHEMA = "bakata-host-agent-package-rollback-v1"
SCOPE = "infra-host-agent-tree-only"
MANIFEST_NAME = "BAKATA_HOST_AGENT_MANIFEST.json"
INSTALL_RECEIPT_NAME = ".bakata-host-agent-install.json"
LINK_NAME = "bakata-host-agent-current"
ROLLBACK_DIR_NAME = ".bakata-host-agent-rollbacks"
PREFIX = "infra/host-agent/"
REQUIRED_FILES = (
    "infra/host-agent/host_agent_sdk.py",
    "infra/host-agent/host_agent_clock.py",
)
COMMIT = re.compile(r"\A[0-9a-f]{40}\Z")
SHA256 = re.compile(r"\A[0-9a-f]{64}\Z")
TARGET_NAME = re.compile(r"\Abakata-host-agent-[0-9a-f]{12}-[0-9a-f]{12}\Z")
FIXED_DATE_TIME = (1980, 1, 1, 0, 0, 0)
BUILD_META = {
    "compression": "stored",
    "create_system": 3,
    "order": "sorted-paths",
    "zip_date_time": "1980-01-01T00:00:00Z",
}
GIT_MODES = {b"100644": "0644", b"100755": "0755"}
MODES = {"0644": 0o644, "0755": 0o755}
MAX_FILES = 512
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 32 * 1024 * 1024
MAX_ARCHIVE_BYTES = 40 * 1024 * 1024
MAX_MANIFEST_BYTES = 1024 * 1024
FORBIDDEN_BASENAMES = frozenset({
    ".env", "signal.json", "consumed-signal.json", "poller-signal.json",
    "id_rsa", "id_ed25519",
})
WINDOWS_INVALID_CHARS = frozenset('<>:"/\\|?*')
WINDOWS_RESERVED_STEMS = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)}
)


class PackageError(ValueError):
    """Sanitized fail-closed packaging error (constant slug messages)."""


def _canonical(value) -> bytes:
    return (
        json.dumps(value, ensure_ascii=True, sort_keys=True,
                   separators=(",", ":"))
        + "\n"
    ).encode("ascii")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise PackageError("manifest-duplicate-key")
        result[key] = value
    return result


def _parse_json(raw: bytes, error: str):
    try:
        return json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique_pairs
        )
    except PackageError:
        raise
    except (UnicodeError, json.JSONDecodeError, TypeError):
        raise PackageError(error) from None


def _component_safe(part) -> bool:
    """A single POSIX path component that is also safe on Windows."""
    if not isinstance(part, str) or not part or part in {".", ".."}:
        return False
    if part[-1] in {" ", "."}:
        return False
    if any(
        char in WINDOWS_INVALID_CHARS or ord(char) < 0x20 or ord(char) == 0x7F
        for char in part
    ):
        return False
    stem = part.split(".", 1)[0].upper().rstrip(" .")
    return stem not in WINDOWS_RESERVED_STEMS


def _path_allowed(name) -> bool:
    if (
        not isinstance(name, str)
        or not name
        or "\\" in name
        or name.startswith("/")
        or name != name.strip()
        or not name.startswith(PREFIX)
    ):
        return False
    parts = name.split("/")
    if any(not _component_safe(part) for part in parts):
        return False
    if any(part in {"__pycache__", ".git"} for part in parts):
        return False
    base = parts[-1]
    if base.startswith(".env") or base.lower() in FORBIDDEN_BASENAMES:
        return False
    if len(parts) >= 3 and parts[2] == "systemd":
        return len(parts) == 4 and (
            base.endswith(".service") or base.endswith(".path")
        )
    return PurePosixPath(name).suffix.lower() in {".py", ".md"}


def _safe_join(base: Path, name: str, *, create_parents: bool) -> Path:
    """Join ``name`` under ``base`` after containment checks.

    Rejects escapes (``..``, drive/colon components, backslashes,
    symlinked ancestors) before creating any directory or opening the
    destination. The destination may not exist yet: containment is
    proven against the resolved deepest existing ancestor.
    """
    base_resolved = base.resolve()
    parts = PurePosixPath(name).parts
    if not parts or any(not _component_safe(part) for part in parts):
        raise PackageError("path-escapes-staging")
    current = base_resolved
    for part in parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise PackageError("path-escapes-staging")
        if current.exists():
            if not current.is_dir():
                raise PackageError("path-escapes-staging")
        elif create_parents:
            current.mkdir()
            if current.is_symlink():
                raise PackageError("path-escapes-staging")
    destination = current / parts[-1]
    if destination.is_symlink():
        raise PackageError("path-escapes-staging")
    ancestor = current
    while not ancestor.exists():
        ancestor = ancestor.parent
    resolved_ancestor = ancestor.resolve()
    if (
        resolved_ancestor != base_resolved
        and base_resolved not in resolved_ancestor.parents
    ):
        raise PackageError("path-escapes-staging")
    resolved_destination = resolved_ancestor.joinpath(
        *destination.relative_to(ancestor).parts
    )
    if (
        resolved_destination == base_resolved
        or base_resolved not in resolved_destination.parents
    ):
        raise PackageError("path-escapes-staging")
    return destination


def _git(root: Path, *args, timeout: int = 60):
    try:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            check=False,
            capture_output=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        raise PackageError("git-unavailable") from None


def _git_text(root: Path, *args) -> str:
    result = _git(root, *args)
    if result.returncode != 0:
        raise PackageError("git-command-failed")
    try:
        return result.stdout.decode("ascii").strip()
    except UnicodeError:
        raise PackageError("git-command-failed") from None


def _head_commit(root: Path) -> str:
    value = _git_text(root, "rev-parse", "--verify", "HEAD^{commit}")
    if not COMMIT.fullmatch(value):
        raise PackageError("source-head-invalid")
    return value


def _source_tree(root: Path, commit: str) -> str:
    value = _git_text(root, "rev-parse", "--verify", f"{commit}^{{tree}}")
    if not COMMIT.fullmatch(value):
        raise PackageError("source-tree-unavailable")
    return value


def _require_clean(root: Path) -> None:
    result = _git(root, "status", "--porcelain=v1", "--untracked-files=all")
    if result.returncode != 0:
        raise PackageError("git-command-failed")
    if result.stdout.strip():
        raise PackageError("source-tree-dirty")


def _collect(root: Path, commit: str) -> dict:
    """Return {path: (mode_str, bytes)} from the commit tree blobs."""
    result = _git(
        root, "ls-tree", "-r", "-z", "-l", commit, "--", "infra/host-agent"
    )
    if result.returncode != 0:
        raise PackageError("source-commit-not-found")
    files = {}
    folded = set()
    total = 0
    for record in result.stdout.split(b"\0"):
        if not record:
            continue
        meta, raw_name = record.split(b"\t", 1)
        parts = meta.split()
        if len(parts) != 4:
            raise PackageError("source-member-invalid")
        git_mode, kind, object_id, raw_size = parts
        if kind != b"blob" or git_mode not in GIT_MODES or raw_size == b"-":
            raise PackageError("source-member-invalid")
        try:
            name = raw_name.decode("utf-8")
            size = int(raw_size)
            oid = object_id.decode("ascii")
        except (UnicodeError, ValueError):
            raise PackageError("source-member-invalid") from None
        if not COMMIT.fullmatch(oid) or not _path_allowed(name):
            raise PackageError("source-path-not-allowed")
        if name in files or name.lower() in folded:
            raise PackageError("source-path-collision")
        folded.add(name.lower())
        blob = _git(root, "cat-file", "blob", oid)
        if blob.returncode != 0 or len(blob.stdout) != size:
            raise PackageError("source-blob-mismatch")
        if size > MAX_FILE_BYTES:
            raise PackageError("source-size-limit")
        total += size
        if total > MAX_TOTAL_BYTES or len(files) >= MAX_FILES:
            raise PackageError("source-size-limit")
        files[name] = (GIT_MODES[git_mode], blob.stdout)
    if not files:
        raise PackageError("source-empty")
    for required in REQUIRED_FILES:
        if required not in files:
            raise PackageError("source-required-file-missing")
    units = [
        name for name in files
        if name.startswith(PREFIX + "systemd/")
    ]
    if not units:
        raise PackageError("source-units-missing")
    return files


def _manifest_rows(files: dict) -> list:
    return [
        {
            "path": name,
            "bytes": len(content),
            "sha256": _digest(content),
            "mode": mode,
        }
        for name, (mode, content) in sorted(files.items())
    ]


def _internal_manifest(commit: str, tree, files: dict) -> dict:
    return {
        "schema": SCHEMA,
        "scope": SCOPE,
        "source_commit": commit,
        "source_tree": tree,
        "build": dict(BUILD_META),
        "files": _manifest_rows(files),
    }


def _validate_internal_manifest(manifest) -> list:
    if not isinstance(manifest, dict) or set(manifest) != {
        "schema", "scope", "source_commit", "source_tree", "build", "files",
    }:
        raise PackageError("manifest-schema-invalid")
    if manifest["schema"] != SCHEMA or manifest["scope"] != SCOPE:
        raise PackageError("manifest-schema-invalid")
    if (
        not isinstance(manifest["source_commit"], str)
        or not COMMIT.fullmatch(manifest["source_commit"])
    ):
        raise PackageError("manifest-source-commit-invalid")
    tree = manifest["source_tree"]
    if not isinstance(tree, str) or not COMMIT.fullmatch(tree):
        raise PackageError("manifest-source-tree-invalid")
    if manifest["build"] != BUILD_META:
        raise PackageError("manifest-build-invalid")
    rows = manifest["files"]
    if (
        not isinstance(rows, list)
        or not rows
        or len(rows) > MAX_FILES
    ):
        raise PackageError("manifest-files-invalid")
    paths = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {
            "path", "bytes", "sha256", "mode",
        }:
            raise PackageError("manifest-files-invalid")
        if not _path_allowed(row["path"]):
            raise PackageError("manifest-path-not-allowed")
        if type(row["bytes"]) is not int or not 0 <= row["bytes"] <= MAX_FILE_BYTES:
            raise PackageError("manifest-files-invalid")
        if not isinstance(row["sha256"], str) or not SHA256.fullmatch(row["sha256"]):
            raise PackageError("manifest-files-invalid")
        if not isinstance(row["mode"], str) or row["mode"] not in MODES:
            raise PackageError("manifest-files-invalid")
        paths.append(row["path"])
    if paths != sorted(paths) or len(paths) != len(set(paths)):
        raise PackageError("manifest-files-invalid")
    for required in REQUIRED_FILES:
        if required not in paths:
            raise PackageError("manifest-required-file-missing")
    if not any(p.startswith(PREFIX + "systemd/") for p in paths):
        raise PackageError("manifest-units-missing")
    return rows


def _validate_external_manifest(
    manifest, *, internal, internal_bytes: bytes, package_sha256: str
) -> None:
    if not isinstance(manifest, dict) or set(manifest) != {
        "schema", "scope", "source_commit", "source_tree", "build",
        "files", "artifact",
    }:
        raise PackageError("external-manifest-schema-invalid")
    if manifest["schema"] != EXTERNAL_SCHEMA:
        raise PackageError("external-manifest-schema-invalid")
    for key in ("scope", "source_commit", "source_tree", "build", "files"):
        if manifest[key] != internal[key]:
            raise PackageError("external-manifest-mismatch")
    artifact = manifest["artifact"]
    if not isinstance(artifact, dict) or set(artifact) != {
        "name", "sha256", "manifest_sha256", "file_count",
    }:
        raise PackageError("external-manifest-schema-invalid")
    name = artifact["name"]
    if (
        not isinstance(name, str)
        or not _component_safe(name)
        or name != PurePosixPath(name).name
        or "/" in name
        or "\\" in name
    ):
        raise PackageError("external-manifest-schema-invalid")
    if (
        not isinstance(artifact["sha256"], str)
        or not SHA256.fullmatch(artifact["sha256"])
        or artifact["sha256"] != package_sha256
    ):
        raise PackageError("package-digest-mismatch")
    if (
        not isinstance(artifact["manifest_sha256"], str)
        or artifact["manifest_sha256"] != _digest(internal_bytes)
    ):
        raise PackageError("external-manifest-mismatch")
    if (
        type(artifact["file_count"]) is not int
        or artifact["file_count"] != len(internal["files"])
    ):
        raise PackageError("external-manifest-mismatch")


def _read_bundle(raw: bytes):
    """Verify zip bytes against the in-package manifest.

    Returns (report, contents, manifest_bytes, internal_manifest).
    """
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_ARCHIVE_BYTES:
        raise PackageError("archive-size-invalid")
    package_sha256 = _digest(raw)
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if archive.comment != b"":
                raise PackageError("archive-comment-invalid")
            infos = archive.infolist()
            if len(infos) > MAX_FILES + 1 or not infos:
                raise PackageError("archive-members-invalid")
            names = [info.filename for info in infos]
            if len(names) != len(set(names)) or names != sorted(names):
                raise PackageError("archive-members-invalid")
            if names.count(MANIFEST_NAME) != 1:
                raise PackageError("archive-manifest-missing")
            entries = {}
            total = 0
            for info in infos:
                name = info.filename
                # Exactly the header the builder writes: no archive or
                # per-entry comment, no extra field, canonical flags
                # (UTF-8 bit only for non-ASCII names).
                expected_flags = 0x00 if name.isascii() else 0x800
                if (
                    info.is_dir()
                    or info.orig_filename != name
                    or info.create_system != 3
                    or info.create_version != 20
                    or info.extract_version != 20
                    or info.flag_bits != expected_flags
                    or info.extra != b""
                    or info.comment != b""
                    or tuple(info.date_time) != FIXED_DATE_TIME
                    or info.compress_type != zipfile.ZIP_STORED
                    or "\\" in name
                ):
                    raise PackageError("archive-member-unsafe")
                perm = info.external_attr >> 16
                if not stat.S_ISREG(perm):
                    raise PackageError("archive-member-unsafe")
                mode_value = stat.S_IMODE(perm)
                if mode_value not in MODES.values():
                    raise PackageError("archive-member-unsafe")
                if name == MANIFEST_NAME and mode_value != 0o644:
                    raise PackageError("manifest-mode-mismatch")
                limit = (
                    MAX_MANIFEST_BYTES
                    if name == MANIFEST_NAME
                    else MAX_FILE_BYTES
                )
                if not 0 <= info.file_size <= limit:
                    raise PackageError("archive-member-unsafe")
                total += info.file_size
                if total > MAX_TOTAL_BYTES + MAX_MANIFEST_BYTES:
                    raise PackageError("archive-content-limit")
                mode_str = "0644" if mode_value == 0o644 else "0755"
                entries[name] = (mode_str, archive.read(info))
    except PackageError:
        raise
    except (OSError, EOFError, NotImplementedError, RuntimeError,
            zipfile.BadZipFile, zlib.error):
        raise PackageError("archive-invalid") from None
    _mode, manifest_bytes = entries.pop(MANIFEST_NAME)
    manifest = _parse_json(manifest_bytes, "manifest-json-invalid")
    if _canonical(manifest) != manifest_bytes:
        raise PackageError("manifest-not-canonical")
    rows = _validate_internal_manifest(manifest)
    expected = {row["path"]: row for row in rows}
    if set(entries) != set(expected):
        raise PackageError("manifest-file-set-mismatch")
    contents = {}
    for path, row in expected.items():
        mode_str, content = entries[path]
        if mode_str != row["mode"]:
            raise PackageError("manifest-mode-mismatch")
        if len(content) != row["bytes"] or _digest(content) != row["sha256"]:
            raise PackageError("manifest-content-mismatch")
        contents[path] = content
    report = {
        "schema": SCHEMA,
        "scope": manifest["scope"],
        "source_commit": manifest["source_commit"],
        "source_tree": manifest["source_tree"],
        "package_sha256": package_sha256,
        "manifest_sha256": _digest(manifest_bytes),
        "file_count": len(rows),
        "content_bytes": sum(len(v) for v in contents.values()),
        "activated": False,
        "deployment_authorized": False,
        "deployment_performed": False,
    }
    return report, contents, manifest_bytes, manifest


def _read_file_bounded(path: Path, limit: int, error: str) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise PackageError(error)
    try:
        with path.open("rb") as stream:
            raw = stream.read(limit + 1)
    except OSError:
        raise PackageError(error) from None
    if len(raw) > limit:
        raise PackageError(error)
    return raw


def _check_output_path(repository_root: Path, path: Path) -> Path:
    if not _component_safe(path.name):
        raise PackageError("unsafe-output")
    if path.is_symlink() or path.exists():
        raise PackageError("unsafe-output")
    parent = path.parent
    if parent.is_symlink() or not parent.is_dir():
        raise PackageError("unsafe-output")
    resolved_root = repository_root.resolve()
    resolved = path.resolve()
    if resolved == resolved_root or resolved_root in resolved.parents:
        raise PackageError("unsafe-output-inside-repository")
    return path


def _write_exclusive(path: Path, content: bytes, mode: int = 0o600) -> None:
    descriptor = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        mode,
    )
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


def _fsync_dir(path: Path) -> None:
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def build_package(
    repository_root: Path,
    output: Path,
    source_commit: str,
    manifest_output: Path | None = None,
) -> dict:
    repository_root = Path(repository_root)
    output = Path(output)
    if manifest_output is None:
        manifest_output = Path(str(output) + ".manifest.json")
    else:
        manifest_output = Path(manifest_output)
    if not isinstance(source_commit, str) or not COMMIT.fullmatch(source_commit):
        raise PackageError("source-commit-invalid")
    if repository_root.is_symlink() or not repository_root.is_dir():
        raise PackageError("unsafe-repository-root")
    if _head_commit(repository_root) != source_commit:
        raise PackageError("source-commit-mismatch")
    _require_clean(repository_root)
    tree = _source_tree(repository_root, source_commit)
    files = _collect(repository_root, source_commit)
    _check_output_path(repository_root, output)
    _check_output_path(repository_root, manifest_output)
    internal = _internal_manifest(source_commit, tree, files)
    manifest_bytes = _canonical(internal)
    entries = dict(files)
    entries[MANIFEST_NAME] = ("0644", manifest_bytes)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.comment = b""
        for name in sorted(entries):
            mode_str, content = entries[name]
            info = zipfile.ZipInfo(name, FIXED_DATE_TIME)
            info.create_system = 3
            info.create_version = 20
            info.extract_version = 20
            info.flag_bits = 0
            info.volume = 0
            info.internal_attr = 0
            info.extra = b""
            info.comment = b""
            info.compress_type = zipfile.ZIP_STORED
            info.external_attr = (stat.S_IFREG | MODES[mode_str]) << 16
            archive.writestr(info, content)
    package_bytes = buffer.getvalue()
    # Self-verify the exact bytes before anything reaches disk.
    _read_bundle(package_bytes)
    package_sha256 = _digest(package_bytes)
    external = {
        "schema": EXTERNAL_SCHEMA,
        "scope": internal["scope"],
        "source_commit": source_commit,
        "source_tree": tree,
        "build": dict(BUILD_META),
        "files": internal["files"],
        "artifact": {
            "name": output.name,
            "sha256": package_sha256,
            "manifest_sha256": _digest(manifest_bytes),
            "file_count": len(files),
        },
    }
    external_bytes = _canonical(external)
    _write_exclusive(output, package_bytes)
    try:
        _write_exclusive(manifest_output, external_bytes)
    except BaseException:
        output.unlink(missing_ok=True)
        raise
    return {
        "decision": "built",
        "schema": SCHEMA,
        "scope": SCOPE,
        "source_commit": source_commit,
        "source_tree": tree,
        "package_sha256": package_sha256,
        "manifest_sha256": _digest(manifest_bytes),
        "external_manifest_sha256": _digest(external_bytes),
        "file_count": len(files),
        "artifact_name": output.name,
        "activated": False,
        "deployment_authorized": False,
        "deployment_performed": False,
    }


def _verified(
    artifact: Path,
    manifest_path: Path | None = None,
    expected_package_sha256: str | None = None,
    expected_source_commit: str | None = None,
):
    artifact = Path(artifact)
    raw = _read_file_bounded(artifact, MAX_ARCHIVE_BYTES, "unsafe-artifact")
    actual_sha = _digest(raw)
    if expected_package_sha256 is not None:
        if (
            not isinstance(expected_package_sha256, str)
            or not SHA256.fullmatch(expected_package_sha256)
        ):
            raise PackageError("package-digest-invalid")
        if actual_sha != expected_package_sha256:
            raise PackageError("package-digest-mismatch")
    report, contents, manifest_bytes, internal = _read_bundle(raw)
    if expected_source_commit is not None:
        if (
            not isinstance(expected_source_commit, str)
            or not COMMIT.fullmatch(expected_source_commit)
        ):
            raise PackageError("source-commit-invalid")
        if report["source_commit"] != expected_source_commit:
            raise PackageError("source-commit-mismatch")
    if manifest_path is not None:
        external_raw = _read_file_bounded(
            Path(manifest_path), MAX_MANIFEST_BYTES,
            "unsafe-external-manifest",
        )
        external = _parse_json(
            external_raw, "external-manifest-json-invalid"
        )
        if _canonical(external) != external_raw:
            raise PackageError("external-manifest-not-canonical")
        _validate_external_manifest(
            external,
            internal=internal,
            internal_bytes=manifest_bytes,
            package_sha256=actual_sha,
        )
    return report, contents, manifest_bytes, internal


def verify_package(
    artifact: Path,
    manifest_path: Path | None = None,
    *,
    expected_package_sha256: str | None = None,
    expected_source_commit: str | None = None,
) -> dict:
    report, _contents, _mb, _internal = _verified(
        artifact, manifest_path, expected_package_sha256,
        expected_source_commit,
    )
    return {"decision": "verified", **report}


def _verify_units(unit_paths) -> dict:
    names = [path.name for path in unit_paths]
    executable = shutil.which("systemd-analyze")
    if executable is None:
        return {
            "status": "skipped",
            "reason": "systemd-analyze-not-available-on-this-platform",
            "units": names,
        }
    try:
        result = subprocess.run(
            [executable, "verify", *(str(p) for p in unit_paths)],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        raise PackageError("systemd-analyze-verify-failed") from None
    if result.returncode != 0:
        raise PackageError("systemd-analyze-verify-failed")
    return {"status": "passed", "units": names, "returncode": 0}


def _extract(staging: Path, contents: dict, rows: list,
             manifest_bytes: bytes, receipt: dict) -> list:
    modes = {row["path"]: row["mode"] for row in rows}
    staging_resolved = staging.resolve()
    written_dirs = {staging_resolved}
    unit_paths = []
    ordered = sorted(contents.items())
    ordered.append((MANIFEST_NAME, manifest_bytes))
    for name, content in ordered:
        # Containment is proven (and parents created) before opening
        # the destination; an escaping name aborts without writing.
        destination = _safe_join(staging, name, create_parents=True)
        cursor = destination.parent
        while True:
            written_dirs.add(cursor)
            if cursor == staging_resolved or cursor.parent == cursor:
                break
            cursor = cursor.parent
        _write_exclusive(destination, content, 0o644)
        mode_str = modes.get(name, "0644")
        try:
            destination.chmod(MODES[mode_str])
        except OSError:
            pass
        if name.startswith(PREFIX + "systemd/"):
            unit_paths.append(destination)
    receipt_path = _safe_join(
        staging, INSTALL_RECEIPT_NAME, create_parents=False
    )
    _write_exclusive(receipt_path, _canonical(receipt))
    try:
        receipt_path.chmod(0o600)
    except OSError:
        pass
    for directory in sorted(written_dirs, key=lambda p: len(str(p)), reverse=True):
        _fsync_dir(directory)
    return sorted(unit_paths)


def _create_current_link(opt_dir: Path, target: Path) -> None:
    link = opt_dir / LINK_NAME
    if link.exists() and not link.is_symlink():
        raise PackageError("activate-link-failed")
    if link.is_symlink():
        try:
            current = os.readlink(link)
        except OSError:
            raise PackageError("activate-link-failed") from None
        pointed = Path(current)
        if not pointed.is_absolute():
            pointed = opt_dir / pointed
        if pointed.resolve() == target.resolve():
            return
    temporary = opt_dir / f".{LINK_NAME}.tmp-{os.getpid()}"
    counter = 0
    while temporary.is_symlink() or temporary.exists():
        counter += 1
        temporary = opt_dir / f".{LINK_NAME}.tmp-{os.getpid()}-{counter}"
    try:
        os.symlink(str(target), str(temporary), target_is_directory=True)
        try:
            os.replace(str(temporary), str(link))
        except OSError:
            if link.is_symlink():
                link.unlink()
                os.symlink(str(target), str(link), target_is_directory=True)
            else:
                raise
    except OSError:
        try:
            if temporary.is_symlink():
                temporary.unlink()
        except OSError:
            pass
        raise PackageError("activate-link-failed") from None


def install_package(
    artifact: Path,
    manifest_path: Path | None,
    destdir: Path,
    *,
    verify_units: bool = False,
    activate_link: bool = False,
) -> dict:
    destdir = Path(destdir)
    report, contents, manifest_bytes, _internal = _verified(
        Path(artifact),
        Path(manifest_path) if manifest_path is not None else None,
    )
    if destdir.is_symlink():
        raise PackageError("unsafe-destdir")
    if destdir.exists() and not destdir.is_dir():
        raise PackageError("unsafe-destdir")
    try:
        destdir.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise PackageError("unsafe-destdir") from None
    destdir = destdir.resolve()
    opt_dir = destdir / "opt"
    if opt_dir.is_symlink() or (opt_dir.exists() and not opt_dir.is_dir()):
        raise PackageError("unsafe-destdir")
    try:
        opt_dir.mkdir(exist_ok=True)
    except OSError:
        raise PackageError("unsafe-destdir") from None
    target_name = (
        f"bakata-host-agent-{report['source_commit'][:12]}"
        f"-{report['package_sha256'][:12]}"
    )
    if not TARGET_NAME.fullmatch(target_name):
        raise PackageError("install-target-invalid")
    target = opt_dir / target_name
    link = opt_dir / LINK_NAME
    if target.is_symlink() or target.exists():
        raise PackageError("install-target-exists")
    if activate_link and link.exists() and not link.is_symlink():
        raise PackageError("activate-link-failed")
    receipt_record = {
        "schema": INSTALL_RECEIPT_SCHEMA,
        "source_commit": report["source_commit"],
        "package_sha256": report["package_sha256"],
        "manifest_sha256": report["manifest_sha256"],
        "file_count": report["file_count"],
        "target_name": target_name,
    }
    staging = None
    installed = False
    systemd_result = {
        "status": "not-requested",
        "units": [],
    }
    try:
        try:
            staging = Path(
                tempfile.mkdtemp(prefix=".bakata-host-agent-install-", dir=opt_dir)
            )
            unit_paths = _extract(
                staging, contents, _internal["files"], manifest_bytes,
                receipt_record,
            )
            if verify_units:
                systemd_result = _verify_units(unit_paths)
            if target.is_symlink() or target.exists():
                raise PackageError("install-target-exists")
            os.rename(str(staging), str(target))
            staging = None
            installed = True
            try:
                target.chmod(0o755)
            except OSError:
                pass
            _fsync_dir(opt_dir)
            if activate_link:
                _create_current_link(opt_dir, target)
        except PackageError:
            if installed and activate_link:
                shutil.rmtree(target, ignore_errors=True)
                installed = False
            raise
        except OSError:
            if installed and activate_link:
                shutil.rmtree(target, ignore_errors=True)
                installed = False
            raise PackageError("install-failed") from None
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
    link_created = False
    if activate_link:
        link_created = link.is_symlink() and (
            link.resolve() == target.resolve()
        )
    return {
        "decision": "installed-inert",
        "source_commit": report["source_commit"],
        "source_tree": report["source_tree"],
        "package_sha256": report["package_sha256"],
        "manifest_sha256": report["manifest_sha256"],
        "file_count": report["file_count"],
        "target_name": target_name,
        "target": str(target),
        "link_created": link_created,
        "systemd_analyze": systemd_result,
        "activated": False,
        "daemon_reload_executed": False,
        "deployment_authorized": False,
        "deployment_performed": False,
    }


def _parse_installed_receipt(raw: bytes) -> dict:
    receipt = _parse_json(raw, "rollback-receipt-invalid")
    if not isinstance(receipt, dict) or set(receipt) != {
        "schema", "source_commit", "package_sha256", "manifest_sha256",
        "file_count", "target_name",
    }:
        raise PackageError("rollback-receipt-invalid")
    if receipt["schema"] != INSTALL_RECEIPT_SCHEMA:
        raise PackageError("rollback-receipt-invalid")
    if (
        not isinstance(receipt["source_commit"], str)
        or not COMMIT.fullmatch(receipt["source_commit"])
    ):
        raise PackageError("rollback-receipt-invalid")
    if (
        not isinstance(receipt["package_sha256"], str)
        or not SHA256.fullmatch(receipt["package_sha256"])
    ):
        raise PackageError("rollback-receipt-invalid")
    if (
        not isinstance(receipt["manifest_sha256"], str)
        or not SHA256.fullmatch(receipt["manifest_sha256"])
    ):
        raise PackageError("rollback-receipt-invalid")
    if type(receipt["file_count"]) is not int or receipt["file_count"] < 1:
        raise PackageError("rollback-receipt-invalid")
    if not isinstance(receipt["target_name"], str):
        raise PackageError("rollback-receipt-invalid")
    return receipt


def _write_rollback_record(records_dir: Path, target_name: str, record: dict) -> Path:
    """Write one exclusive, unique rollback record; never overwrite."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    payload = _canonical(record)
    for counter in range(1000):
        candidate = records_dir / (
            f"{target_name}.{stamp}-{os.getpid()}-{counter}.json"
        )
        try:
            _write_exclusive(candidate, payload)
        except FileExistsError:
            continue
        except OSError:
            raise PackageError("rollback-record-failed") from None
        return candidate
    raise PackageError("rollback-record-failed")


def rollback_install(destdir: Path, target) -> dict:
    destdir = Path(destdir)
    if destdir.is_symlink() or not destdir.is_dir():
        raise PackageError("unsafe-destdir")
    destdir = destdir.resolve()
    opt_dir = destdir / "opt"
    if opt_dir.is_symlink() or not opt_dir.is_dir():
        raise PackageError("unsafe-destdir")
    target = Path(target)
    if target.is_symlink() or not target.is_dir():
        raise PackageError("rollback-target-invalid")
    resolved_target = target.resolve()
    if resolved_target.parent != opt_dir.resolve():
        raise PackageError("rollback-target-outside-destdir")
    if not TARGET_NAME.fullmatch(resolved_target.name):
        raise PackageError("rollback-target-invalid")
    manifest_path = resolved_target / MANIFEST_NAME
    receipt_path = resolved_target / INSTALL_RECEIPT_NAME
    manifest_bytes = _read_file_bounded(
        manifest_path, MAX_MANIFEST_BYTES, "rollback-manifest-missing"
    )
    receipt_bytes = _read_file_bounded(
        receipt_path, MAX_MANIFEST_BYTES, "rollback-receipt-missing"
    )
    manifest = _parse_json(manifest_bytes, "manifest-json-invalid")
    if _canonical(manifest) != manifest_bytes:
        raise PackageError("manifest-not-canonical")
    rows = _validate_internal_manifest(manifest)
    receipt = _parse_installed_receipt(receipt_bytes)
    if _canonical(receipt) != receipt_bytes:
        raise PackageError("rollback-receipt-invalid")
    expected_name = (
        f"bakata-host-agent-{manifest['source_commit'][:12]}"
        f"-{receipt['package_sha256'][:12]}"
    )
    if (
        receipt["source_commit"] != manifest["source_commit"]
        or receipt["manifest_sha256"] != _digest(manifest_bytes)
        or receipt["file_count"] != len(rows)
        or receipt["target_name"] != expected_name
        or expected_name != resolved_target.name
    ):
        raise PackageError("rollback-manifest-mismatch")
    expected_files = {row["path"]: row for row in rows}
    expected_files[MANIFEST_NAME] = None
    expected_files[INSTALL_RECEIPT_NAME] = None
    actual_files = set()
    actual_dirs = set()
    for current, dirnames, filenames in os.walk(resolved_target):
        for dirname in dirnames:
            entry = Path(current) / dirname
            if entry.is_symlink():
                raise PackageError("rollback-tree-unsafe")
            actual_dirs.add(
                entry.relative_to(resolved_target).as_posix()
            )
        for filename in filenames:
            entry = Path(current) / filename
            if entry.is_symlink() or not entry.is_file():
                raise PackageError("rollback-tree-unsafe")
            actual_files.add(
                entry.relative_to(resolved_target).as_posix()
            )
    expected_dirs = set()
    for path in expected_files:
        parent = PurePosixPath(path).parent
        while str(parent) not in (".", ""):
            expected_dirs.add(str(parent))
            parent = parent.parent
    if actual_files != set(expected_files) or actual_dirs != expected_dirs:
        raise PackageError("rollback-manifest-mismatch")
    for path, row in expected_files.items():
        if row is None:
            continue
        destination = _safe_join(
            resolved_target, path, create_parents=False
        )
        data = _read_file_bounded(
            destination,
            MAX_FILE_BYTES,
            "rollback-content-mismatch",
        )
        if len(data) != row["bytes"] or _digest(data) != row["sha256"]:
            raise PackageError("rollback-content-mismatch")
        if os.name == "posix":
            mode_value = stat.S_IMODE(destination.stat().st_mode)
            if mode_value != MODES[row["mode"]]:
                raise PackageError("rollback-content-mismatch")
    records_dir = opt_dir / ROLLBACK_DIR_NAME
    if records_dir.is_symlink() or (
        records_dir.exists() and not records_dir.is_dir()
    ):
        raise PackageError("unsafe-destdir")
    try:
        records_dir.mkdir(exist_ok=True)
    except OSError:
        raise PackageError("rollback-record-failed") from None
    record = {
        "schema": ROLLBACK_RECORD_SCHEMA,
        "target_name": resolved_target.name,
        "source_commit": manifest["source_commit"],
        "package_sha256": receipt["package_sha256"],
        "manifest_sha256": receipt["manifest_sha256"],
        "file_count": len(rows),
        "removed_at": datetime.now(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
    }
    record_path = _write_rollback_record(
        records_dir, resolved_target.name, record
    )
    link = opt_dir / LINK_NAME
    link_removed = False
    if link.is_symlink():
        pointed = Path(os.readlink(link))
        if not pointed.is_absolute():
            pointed = opt_dir / pointed
        if pointed.resolve() == resolved_target:
            link.unlink()
            link_removed = True
    shutil.rmtree(resolved_target)
    if resolved_target.exists() or resolved_target.is_symlink():
        raise PackageError("rollback-failed")
    _fsync_dir(opt_dir)
    return {
        "decision": "rolled-back",
        "source_commit": manifest["source_commit"],
        "package_sha256": receipt["package_sha256"],
        "file_count": len(rows),
        "target_name": resolved_target.name,
        "link_removed": link_removed,
        "record": str(record_path),
        "activated": False,
        "daemon_reload_executed": False,
        "deployment_authorized": False,
        "deployment_performed": False,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    build_parser = commands.add_parser(
        "build", aliases=["package"],
        help="build a deterministic Host Agent package from a clean commit",
    )
    build_parser.add_argument("--repository-root", type=Path, default=Path.cwd())
    build_parser.add_argument("--source-commit", required=True)
    build_parser.add_argument("--output", type=Path, required=True)
    build_parser.add_argument("--manifest-output", type=Path, default=None)

    verify_parser = commands.add_parser(
        "verify", help="verify a package against its manifests"
    )
    verify_parser.add_argument("--artifact", type=Path, required=True)
    verify_parser.add_argument("--manifest", type=Path, default=None)
    verify_parser.add_argument("--sha256", default=None)
    verify_parser.add_argument("--source-commit", default=None)

    install_parser = commands.add_parser(
        "install", help="install inertly under DESTDIR/opt (never activates)"
    )
    install_parser.add_argument("--artifact", type=Path, required=True)
    install_parser.add_argument("--manifest", type=Path, default=None)
    install_parser.add_argument("--destdir", type=Path, required=True)
    install_parser.add_argument("--verify-units", action="store_true")
    install_parser.add_argument("--activate-link", action="store_true")

    rollback_parser = commands.add_parser(
        "rollback", help="remove a previously installed inert package"
    )
    rollback_parser.add_argument("--destdir", type=Path, required=True)
    rollback_parser.add_argument("--target", type=Path, required=True)

    args = parser.parse_args(argv)
    try:
        if args.command in {"build", "package"}:
            result = build_package(
                args.repository_root, args.output, args.source_commit,
                args.manifest_output,
            )
        elif args.command == "verify":
            result = verify_package(
                args.artifact, args.manifest,
                expected_package_sha256=args.sha256,
                expected_source_commit=args.source_commit,
            )
        elif args.command == "install":
            result = install_package(
                args.artifact, args.manifest, args.destdir,
                verify_units=args.verify_units,
                activate_link=args.activate_link,
            )
        else:
            result = rollback_install(args.destdir, args.target)
    except PackageError as exc:
        print(_canonical({"decision": "blocked", "reason": str(exc)}).decode("ascii"), end="")
        return 2
    except (OSError, RuntimeError, TypeError, KeyError, AttributeError,
            UnicodeError, subprocess.SubprocessError,
            zipfile.BadZipFile):
        print('{"decision":"blocked","reason":"host-agent-package-failed"}\n', end="")
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
