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
import contextlib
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
import threading
import time
import zipfile
import zlib
from datetime import datetime, timezone

SCHEMA = "bakata-host-agent-package-manifest-v1"
EXTERNAL_SCHEMA = "bakata-host-agent-package-external-manifest-v1"
INSTALL_RECEIPT_SCHEMA = "bakata-host-agent-package-install-v1"
ROLLBACK_RECORD_SCHEMA = "bakata-host-agent-package-rollback-v1"
ROLLBACK_POINTER_SCHEMA = "bakata-host-agent-package-rollback-pointer-v1"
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
BROKER_REFERENCE_FILES = frozenset({
    PREFIX + "bakata-host-agent-broker.proposed.json",
    PREFIX + "broker-base-signer.template.json",
})
WINDOWS_INVALID_CHARS = frozenset('<>:"/\\|?*')
WINDOWS_RESERVED_STEMS = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", "CLOCK$"}
    | {
        f"{prefix}{number}"
        for prefix in ("COM", "LPT")
        for number in [*range(1, 10), "¹", "²", "³"]
    }
)
SYSTEMD_TEMPLATE_SUFFIXES = (
    ".service", ".socket", ".path", ".timer", ".target",
    ".mount", ".automount", ".swap", ".slice", ".scope",
)
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
FILE_ATTRIBUTE_DIRECTORY = 0x10
_DIR_OPEN_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
)
_INSTALL_THREAD_LOCK = threading.Lock()
_ROLLBACK_THREAD_LOCK = threading.Lock()
INSTALL_LOCK_NAME = ".bakata-host-agent-install.lock"
ROLLBACK_LOCK_NAME = ".lock"
ROLLBACK_POINTER_SUFFIX = ".rollback-latest"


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
    except (UnicodeError, json.JSONDecodeError, TypeError, RecursionError):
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
        return (
            len(parts) == 4
            and not base.startswith(".")
            and base.endswith(SYSTEMD_TEMPLATE_SUFFIXES)
        )
    return (name in BROKER_REFERENCE_FILES
            or PurePosixPath(name).suffix.lower() in {".py", ".md"})


def _is_reparse_stat(st) -> bool:
    """True for symlinks and (on Windows) any reparse point/junction."""
    if stat.S_ISLNK(st.st_mode):
        return True
    if os.name == "nt":
        if getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
            return True
        if getattr(st, "st_reparse_tag", 0):
            return True
    return False


def _lstat_or_none(path, *, dir_fd=None):
    try:
        if dir_fd is not None and os.name == "posix":
            return os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
        return os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        return None


def _stat_direct(opt_fd, path: Path, name: str):
    if os.name == "posix" and opt_fd is not None:
        try:
            return os.stat(name, dir_fd=opt_fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
    return _lstat_or_none(path)


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    class _WIN_FILETIME(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", wintypes.DWORD),
            ("dwHighDateTime", wintypes.DWORD),
        ]

    class _WIN_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", _WIN_FILETIME),
            ("ftLastAccessTime", _WIN_FILETIME),
            ("ftLastWriteTime", _WIN_FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _CREATE_FILE = _KERNEL32.CreateFileW
    _CREATE_FILE.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
    ]
    _CREATE_FILE.restype = ctypes.c_void_p
    _CLOSE_HANDLE = _KERNEL32.CloseHandle
    _CLOSE_HANDLE.argtypes = [ctypes.c_void_p]
    _CLOSE_HANDLE.restype = wintypes.BOOL
    _GET_FILE_INFORMATION = _KERNEL32.GetFileInformationByHandle
    _GET_FILE_INFORMATION.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(_WIN_FILE_INFORMATION),
    ]
    _GET_FILE_INFORMATION.restype = wintypes.BOOL

    def _windows_directory_identity(path: Path, *, error: str):
        """Open a directory handle without following reparse points."""
        handle = _CREATE_FILE(
            str(path),
            0x0001 | 0x0080,  # FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES
            0x00000007,       # FILE_SHARE_READ | WRITE | DELETE
            None,
            3,                # OPEN_EXISTING
            0x02000000 | 0x00200000,  # BACKUP_SEMANTICS | OPEN_REPARSE_POINT
            None,
        )
        invalid = ctypes.c_void_p(-1).value
        if not handle or handle == invalid:
            raise PackageError(error)
        try:
            info = _WIN_FILE_INFORMATION()
            if not _GET_FILE_INFORMATION(handle, ctypes.byref(info)):
                raise PackageError(error)
            attributes = int(info.dwFileAttributes)
            if (
                attributes & FILE_ATTRIBUTE_REPARSE_POINT
                or not attributes & FILE_ATTRIBUTE_DIRECTORY
            ):
                raise PackageError(error)
            identity = (
                int(info.dwVolumeSerialNumber),
                (int(info.nFileIndexHigh) << 32) | int(info.nFileIndexLow),
            )
            return identity
        finally:
            _CLOSE_HANDLE(handle)
else:
    def _windows_directory_identity(path: Path, *, error: str):
        raise PackageError(error)


def _validate_windows_chain(path: Path, *, error: str) -> None:
    absolute = Path(os.path.abspath(str(path)))
    parts = absolute.parts
    if not parts:
        raise PackageError(error)
    current = Path(parts[0])
    for part in [None, *parts[1:]]:
        if part is not None:
            current = current / part
        st = _lstat_or_none(current)
        if st is None or _is_reparse_stat(st) or not stat.S_ISDIR(st.st_mode):
            raise PackageError(error)


def _ensure_dir_windows(path: Path, *, create: bool, error: str) -> Path:
    absolute = Path(os.path.abspath(str(path)))
    parts = absolute.parts
    if not parts:
        raise PackageError(error)
    current = Path(parts[0])
    root_st = _lstat_or_none(current)
    if (
        root_st is None
        or _is_reparse_stat(root_st)
        or not stat.S_ISDIR(root_st.st_mode)
    ):
        raise PackageError(error)
    for part in parts[1:]:
        current = current / part
        st = _lstat_or_none(current)
        if st is None:
            if not create:
                raise PackageError(error)
            _validate_windows_chain(current.parent, error=error)
            try:
                os.mkdir(current, 0o755)
            except FileExistsError:
                pass
            except OSError:
                raise PackageError(error) from None
            st = _lstat_or_none(current)
        if st is None or _is_reparse_stat(st) or not stat.S_ISDIR(st.st_mode):
            raise PackageError(error)
        _validate_windows_chain(current, error=error)
    return current


def _walk_dir_chain_posix(path: Path, *, create: bool,
                          require_owner_mode: bool, error: str):
    """Open ``path`` component by component with O_NOFOLLOW|O_DIRECTORY."""
    absolute = Path(os.path.abspath(str(path)))
    parts = absolute.parts
    if not parts:
        raise PackageError(error)
    fd = None
    try:
        fd = os.open("/", _DIR_OPEN_FLAGS)
        root_st = os.fstat(fd)
        if not stat.S_ISDIR(root_st.st_mode):
            raise PackageError(error)
        for index, part in enumerate(parts[1:]):
            is_last = index == len(parts) - 2
            child = None
            created = False
            try:
                try:
                    child = os.open(part, _DIR_OPEN_FLAGS, dir_fd=fd)
                except FileNotFoundError:
                    if not create:
                        raise PackageError(error) from None
                    try:
                        os.mkdir(part, 0o755, dir_fd=fd)
                        created = True
                    except FileExistsError:
                        created = False
                    except OSError:
                        raise PackageError(error) from None
                    try:
                        child = os.open(part, _DIR_OPEN_FLAGS, dir_fd=fd)
                    except OSError:
                        raise PackageError(error) from None
                except OSError:
                    raise PackageError(error) from None
                child_st = os.fstat(child)
                if not stat.S_ISDIR(child_st.st_mode):
                    raise PackageError(error)
                if created:
                    try:
                        os.fchmod(child, 0o755)
                    except OSError:
                        raise PackageError(error) from None
                    child_st = os.fstat(child)
                    if not stat.S_ISDIR(child_st.st_mode):
                        raise PackageError(error)
                if is_last and require_owner_mode:
                    if (
                        child_st.st_uid != os.geteuid()
                        or stat.S_IMODE(child_st.st_mode) & 0o022
                    ):
                        raise PackageError(error)
                os.close(fd)
                fd = child
                child = None
            finally:
                if child is not None:
                    os.close(child)
        final_st = os.fstat(fd)
        if parts == ("/",) and require_owner_mode:
            if (
                final_st.st_uid != os.geteuid()
                or stat.S_IMODE(final_st.st_mode) & 0o022
            ):
                raise PackageError(error)
        result_fd = fd
        fd = None
        return result_fd, final_st
    except PackageError:
        raise
    except OSError:
        raise PackageError(error) from None
    finally:
        if fd is not None:
            os.close(fd)


def _open_safe_directory(path: Path, *, create: bool,
                         require_owner_mode: bool, error: str):
    """Validate (and optionally create) a real directory chain safely.

    Returns ``(fd_or_None, stat_result)``. POSIX uses descriptor walking
    with O_NOFOLLOW/O_DIRECTORY; Windows checks every component's lstat
    attributes for reparse points and validates resolved containment.
    """
    if os.name == "posix":
        return _walk_dir_chain_posix(
            path, create=create, require_owner_mode=require_owner_mode,
            error=error,
        )
    created = _ensure_dir_windows(path, create=create, error=error)
    st = _lstat_or_none(created)
    if st is None or _is_reparse_stat(st) or not stat.S_ISDIR(st.st_mode):
        raise PackageError(error)
    return None, st


def _safe_join_posix(base: Path, parts, *, create_parents: bool) -> Path:
    base_abs = Path(os.path.abspath(str(base)))
    base_fd, _base_st = _walk_dir_chain_posix(
        base_abs, create=False, require_owner_mode=False,
        error="path-escapes-staging",
    )
    fd = base_fd
    try:
        for part in parts[:-1]:
            child = None
            try:
                try:
                    child = os.open(part, _DIR_OPEN_FLAGS, dir_fd=fd)
                except FileNotFoundError:
                    if not create_parents:
                        return base_abs.joinpath(*parts)
                    try:
                        os.mkdir(part, 0o755, dir_fd=fd)
                    except FileExistsError:
                        pass
                    except OSError:
                        raise PackageError("path-escapes-staging") from None
                    try:
                        child = os.open(part, _DIR_OPEN_FLAGS, dir_fd=fd)
                    except OSError:
                        raise PackageError("path-escapes-staging") from None
                    child_st = os.fstat(child)
                    if not stat.S_ISDIR(child_st.st_mode):
                        raise PackageError("path-escapes-staging")
                    try:
                        os.fchmod(child, 0o755)
                    except OSError:
                        raise PackageError("path-escapes-staging") from None
                    child_st = os.fstat(child)
                    if not stat.S_ISDIR(child_st.st_mode):
                        raise PackageError("path-escapes-staging")
                except OSError:
                    raise PackageError("path-escapes-staging") from None
                else:
                    child_st = os.fstat(child)
                    if not stat.S_ISDIR(child_st.st_mode):
                        raise PackageError("path-escapes-staging")
                os.close(fd)
                fd = child
                child = None
            finally:
                if child is not None:
                    os.close(child)
        final_st = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
        if _is_reparse_stat(final_st):
            raise PackageError("path-escapes-staging")
    except PackageError:
        raise
    except FileNotFoundError:
        pass
    except OSError:
        raise PackageError("path-escapes-staging") from None
    finally:
        os.close(fd)
    return base_abs.joinpath(*parts)


def _safe_join_windows(base: Path, parts, *, create_parents: bool) -> Path:
    base_abs = Path(os.path.abspath(str(base)))
    _ensure_dir_windows(base_abs, create=False, error="path-escapes-staging")
    base_resolved = base_abs.resolve()
    current = base_abs
    for part in parts[:-1]:
        current = current / part
        st = _lstat_or_none(current)
        if st is not None:
            if _is_reparse_stat(st) or not stat.S_ISDIR(st.st_mode):
                raise PackageError("path-escapes-staging")
            resolved = current.resolve()
            if (
                resolved != base_resolved
                and base_resolved not in resolved.parents
            ):
                raise PackageError("path-escapes-staging")
            continue
        if not create_parents:
            return base_abs.joinpath(*parts)
        _validate_windows_chain(current.parent, error="path-escapes-staging")
        parent_resolved = current.parent.resolve()
        if (
            parent_resolved != base_resolved
            and base_resolved not in parent_resolved.parents
        ):
            raise PackageError("path-escapes-staging")
        try:
            os.mkdir(current, 0o755)
        except FileExistsError:
            pass
        except OSError:
            raise PackageError("path-escapes-staging") from None
        st = _lstat_or_none(current)
        if st is None or _is_reparse_stat(st) or not stat.S_ISDIR(st.st_mode):
            raise PackageError("path-escapes-staging")
        resolved = current.resolve()
        if (
            resolved != base_resolved
            and base_resolved not in resolved.parents
        ):
            raise PackageError("path-escapes-staging")
    destination = current / parts[-1]
    st = _lstat_or_none(destination)
    if st is not None and _is_reparse_stat(st):
        raise PackageError("path-escapes-staging")
    return destination


def _safe_join(base: Path, name: str, *, create_parents: bool) -> Path:
    """Join ``name`` under ``base`` after containment checks.

    Rejects escapes (``..``, drive/colon components, backslashes,
    symlinked ancestors, NTFS junctions/reparse points) before creating
    any directory or opening the destination. Existing components are
    opened/traversed with O_NOFOLLOW|O_DIRECTORY on POSIX; missing
    ancestors are created one at a time and re-verified after each mkdir.
    """
    parts = PurePosixPath(name).parts
    if not parts or any(not _component_safe(part) for part in parts):
        raise PackageError("path-escapes-staging")
    if os.name == "posix":
        return _safe_join_posix(base, parts, create_parents=create_parents)
    return _safe_join_windows(base, parts, create_parents=create_parents)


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
        if size > MAX_FILE_BYTES:
            raise PackageError("source-size-limit")
        next_total = total + size
        if next_total > MAX_TOTAL_BYTES or len(files) >= MAX_FILES:
            raise PackageError("source-size-limit")
        blob = _git(root, "cat-file", "blob", oid)
        if blob.returncode != 0 or len(blob.stdout) != size:
            raise PackageError("source-blob-mismatch")
        total = next_total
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
    path = Path(path)
    st = _lstat_or_none(path)
    if (
        st is None
        or _is_reparse_stat(st)
        or not stat.S_ISREG(st.st_mode)
        or st.st_size > limit
    ):
        raise PackageError(error)
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_BINARY", 0)
    )
    descriptor = None
    try:
        descriptor = os.open(str(path), flags)
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_size > limit
            or _is_reparse_stat(opened)
        ):
            raise PackageError(error)
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = None
            raw = stream.read(limit + 1)
    except PackageError:
        raise
    except OSError:
        raise PackageError(error) from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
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
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_BINARY", 0)
    )
    descriptor = os.open(path, flags, mode)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, mode)
        with os.fdopen(descriptor, "wb") as stream:
            descriptor = -1
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _fsync_dir(path: Path, *, dir_fd=None) -> None:
    try:
        if dir_fd is not None and os.name == "posix":
            os.fsync(dir_fd)
            return
        flags = (
            os.O_RDONLY
            | getattr(os, "O_DIRECTORY", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        descriptor = os.open(path, flags)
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
        mode_str = modes.get(name, "0644")
        _write_exclusive(destination, content, MODES[mode_str])
        if name.startswith(PREFIX + "systemd/"):
            unit_paths.append(destination)
    receipt_path = _safe_join(
        staging, INSTALL_RECEIPT_NAME, create_parents=False
    )
    _write_exclusive(receipt_path, _canonical(receipt), 0o600)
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


def _acquire_os_lock(descriptor: int) -> None:
    if os.name == "posix":
        import fcntl
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        return
    import msvcrt
    while True:
        try:
            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            return
        except OSError:
            time.sleep(0.05)


def _release_os_lock(descriptor: int) -> None:
    if os.name == "posix":
        import fcntl
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        return
    import msvcrt
    os.lseek(descriptor, 0, os.SEEK_SET)
    msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)


@contextlib.contextmanager
def _directory_lock(thread_lock, directory: Path, *, dir_fd,
                    lock_name: str, error: str):
    thread_lock.acquire()
    descriptor = None
    locked = False
    try:
        if os.name == "posix" and dir_fd is not None:
            descriptor = os.open(
                lock_name,
                os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_CLOEXEC", 0),
                0o600,
                dir_fd=dir_fd,
            )
        else:
            lock_path = directory / lock_name
            st = _lstat_or_none(lock_path)
            if st is not None and (
                _is_reparse_stat(st) or not stat.S_ISREG(st.st_mode)
            ):
                raise PackageError(error)
            descriptor = os.open(
                str(lock_path),
                os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0),
                0o600,
            )
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise PackageError(error)
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, 0o600)
        if os.name == "nt":
            if os.fstat(descriptor).st_size == 0:
                try:
                    os.write(descriptor, b"\0")
                except OSError:
                    pass
            os.lseek(descriptor, 0, os.SEEK_SET)
        _acquire_os_lock(descriptor)
        locked = True
        yield descriptor
    except PackageError:
        raise
    except OSError:
        raise PackageError(error) from None
    finally:
        if descriptor is not None:
            if locked:
                try:
                    _release_os_lock(descriptor)
                except OSError:
                    pass
            os.close(descriptor)
        thread_lock.release()


def _prepare_staging(staging: Path, opt_fd, opt_dir: Path):
    if os.name == "posix":
        try:
            if opt_fd is not None:
                descriptor = os.open(
                    staging.name, _DIR_OPEN_FLAGS, dir_fd=opt_fd
                )
            else:
                descriptor = os.open(str(staging), _DIR_OPEN_FLAGS)
        except OSError:
            raise PackageError("install-failed") from None
        try:
            st = os.fstat(descriptor)
            if not stat.S_ISDIR(st.st_mode):
                raise PackageError("install-failed")
            try:
                os.fchmod(descriptor, 0o700)
            except OSError:
                raise PackageError("install-failed") from None
            st = os.fstat(descriptor)
            if (
                not stat.S_ISDIR(st.st_mode)
                or stat.S_IMODE(st.st_mode) != 0o700
            ):
                raise PackageError("install-failed")
            return (st.st_dev, st.st_ino)
        finally:
            os.close(descriptor)
    _validate_windows_chain(staging, error="install-failed")
    return _windows_directory_identity(staging, error="install-failed")


def _finalize_target_directory(target: Path, *, opt_fd, target_name: str,
                               expected_identity) -> None:
    if os.name == "posix":
        flags = (
            os.O_RDONLY
            | getattr(os, "O_DIRECTORY", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        try:
            if opt_fd is not None:
                descriptor = os.open(target_name, flags, dir_fd=opt_fd)
            else:
                descriptor = os.open(str(target), flags)
        except OSError:
            raise PackageError("install-failed") from None
        try:
            st = os.fstat(descriptor)
            if (
                not stat.S_ISDIR(st.st_mode)
                or (st.st_dev, st.st_ino) != expected_identity
            ):
                raise PackageError("install-failed")
            try:
                os.fchmod(descriptor, 0o755)
            except OSError:
                raise PackageError("install-failed") from None
            st = os.fstat(descriptor)
            if (
                not stat.S_ISDIR(st.st_mode)
                or (st.st_dev, st.st_ino) != expected_identity
                or stat.S_IMODE(st.st_mode) != 0o755
            ):
                raise PackageError("install-failed")
        finally:
            os.close(descriptor)
        return
    actual = _windows_directory_identity(target, error="install-failed")
    if actual != expected_identity:
        raise PackageError("install-failed")


def _list_directory(directory: Path, dir_fd):
    if os.name == "posix" and dir_fd is not None:
        return os.listdir(dir_fd)
    return os.listdir(directory)


def _cleanup_orphan_staging(opt_dir: Path, opt_fd) -> None:
    prefix = ".bakata-host-agent-install-"
    try:
        names = sorted(_list_directory(opt_dir, opt_fd))
    except OSError:
        raise PackageError("install-failed") from None
    for name in names:
        if not name.startswith(prefix):
            continue
        entry = opt_dir / name
        st = _stat_direct(opt_fd, entry, name)
        if st is None:
            continue
        if _is_reparse_stat(st) or not stat.S_ISDIR(st.st_mode):
            raise PackageError("unsafe-destdir")
        for current, dirnames, filenames in os.walk(entry):
            for dirname in dirnames:
                child = Path(current) / dirname
                child_st = _lstat_or_none(child)
                if (
                    child_st is None
                    or _is_reparse_stat(child_st)
                    or not stat.S_ISDIR(child_st.st_mode)
                ):
                    raise PackageError("unsafe-destdir")
            for filename in filenames:
                child = Path(current) / filename
                child_st = _lstat_or_none(child)
                if (
                    child_st is None
                    or _is_reparse_stat(child_st)
                    or not stat.S_ISREG(child_st.st_mode)
                ):
                    raise PackageError("unsafe-destdir")
        try:
            shutil.rmtree(entry)
        except OSError:
            raise PackageError("install-failed") from None


def _discard_staging(staging: Path, opt_fd) -> None:
    st = _stat_direct(opt_fd, staging, staging.name)
    if st is None or _is_reparse_stat(st) or not stat.S_ISDIR(st.st_mode):
        return
    shutil.rmtree(staging, ignore_errors=True)


def _cleanup_own_target(target: Path, *, opt_fd, target_name: str,
                        expected_identity) -> None:
    st = _stat_direct(opt_fd, target, target_name)
    if st is None or _is_reparse_stat(st) or not stat.S_ISDIR(st.st_mode):
        return
    if os.name == "posix":
        if (st.st_dev, st.st_ino) != expected_identity:
            return
    else:
        try:
            if _windows_directory_identity(target, error="install-failed") != expected_identity:
                return
        except PackageError:
            return
    shutil.rmtree(target, ignore_errors=True)


def _remove_current_link(opt_dir: Path, target: Path, *, opt_fd=None) -> bool:
    link = opt_dir / LINK_NAME
    st = _stat_direct(opt_fd, link, LINK_NAME)
    if st is None or not stat.S_ISLNK(st.st_mode):
        return False
    try:
        current = os.readlink(link)
    except OSError:
        raise PackageError("rollback-failed") from None
    pointed = Path(current)
    if not pointed.is_absolute():
        pointed = opt_dir / pointed
    if (
        os.path.normcase(os.path.normpath(os.path.abspath(str(pointed))))
        != os.path.normcase(os.path.normpath(os.path.abspath(str(target))))
    ):
        return False
    try:
        link.unlink()
    except OSError:
        raise PackageError("rollback-failed") from None
    return True


def install_package(
    artifact: Path,
    manifest_path: Path | None,
    destdir: Path,
    *,
    verify_units: bool = False,
    activate_link: bool = False,
    expected_package_sha256: str | None = None,
) -> dict:
    destdir = Path(destdir)
    report, contents, manifest_bytes, _internal = _verified(
        Path(artifact),
        Path(manifest_path) if manifest_path is not None else None,
        expected_package_sha256=expected_package_sha256,
    )
    destdir_fd, _dest_st = _open_safe_directory(
        destdir, create=True, require_owner_mode=True, error="unsafe-destdir"
    )
    if destdir_fd is not None:
        os.close(destdir_fd)
    destdir = Path(os.path.abspath(str(destdir)))
    opt_dir = destdir / "opt"
    opt_fd, _opt_st = _open_safe_directory(
        opt_dir, create=True, require_owner_mode=True, error="unsafe-destdir"
    )
    try:
        target_name = (
            f"bakata-host-agent-{report['source_commit'][:12]}"
            f"-{report['package_sha256'][:12]}"
        )
        if not TARGET_NAME.fullmatch(target_name):
            raise PackageError("install-target-invalid")
        target = opt_dir / target_name
        link = opt_dir / LINK_NAME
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
        expected_identity = None
        systemd_result = {
            "status": "not-requested",
            "units": [],
        }
        with _directory_lock(
            _INSTALL_THREAD_LOCK, opt_dir, dir_fd=opt_fd,
            lock_name=INSTALL_LOCK_NAME, error="install-failed",
        ):
            _cleanup_orphan_staging(opt_dir, opt_fd)
            if _stat_direct(opt_fd, target, target_name) is not None:
                raise PackageError("install-target-exists")
            if activate_link:
                link_st = _stat_direct(opt_fd, link, LINK_NAME)
                if link_st is not None and not stat.S_ISLNK(link_st.st_mode):
                    raise PackageError("activate-link-failed")
            try:
                try:
                    staging = Path(
                        tempfile.mkdtemp(
                            prefix=".bakata-host-agent-install-", dir=opt_dir
                        )
                    )
                    expected_identity = _prepare_staging(
                        staging, opt_fd, opt_dir
                    )
                    unit_paths = _extract(
                        staging, contents, _internal["files"], manifest_bytes,
                        receipt_record,
                    )
                    if verify_units:
                        systemd_result = _verify_units(unit_paths)
                    if _stat_direct(opt_fd, target, target_name) is not None:
                        raise PackageError("install-target-exists")
                    os.rename(str(staging), str(target))
                    staging = None
                    installed = True
                    _finalize_target_directory(
                        target, opt_fd=opt_fd, target_name=target_name,
                        expected_identity=expected_identity,
                    )
                    _fsync_dir(opt_dir, dir_fd=opt_fd)
                    if activate_link:
                        _create_current_link(opt_dir, target)
                except PackageError:
                    if installed and expected_identity is not None:
                        _cleanup_own_target(
                            target, opt_fd=opt_fd, target_name=target_name,
                            expected_identity=expected_identity,
                        )
                        installed = False
                    raise
                except OSError:
                    if installed and expected_identity is not None:
                        _cleanup_own_target(
                            target, opt_fd=opt_fd, target_name=target_name,
                            expected_identity=expected_identity,
                        )
                        installed = False
                    raise PackageError("install-failed") from None
            finally:
                if staging is not None:
                    _discard_staging(staging, opt_fd)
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
    finally:
        if opt_fd is not None:
            os.close(opt_fd)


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


def _utc_record_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_rollback_record(record) -> None:
    if not isinstance(record, dict) or set(record) != {
        "schema", "state", "target_name", "source_commit", "package_sha256",
        "manifest_sha256", "file_count", "started_at", "completed_at",
        "link_removed", "target_dev", "target_ino",
    }:
        raise PackageError("rollback-record-invalid")
    if record["schema"] != ROLLBACK_RECORD_SCHEMA:
        raise PackageError("rollback-record-invalid")
    if record["state"] not in {"started", "completed"}:
        raise PackageError("rollback-record-invalid")
    if (
        not isinstance(record["target_name"], str)
        or not TARGET_NAME.fullmatch(record["target_name"])
    ):
        raise PackageError("rollback-record-invalid")
    if (
        not isinstance(record["source_commit"], str)
        or not COMMIT.fullmatch(record["source_commit"])
    ):
        raise PackageError("rollback-record-invalid")
    if (
        not isinstance(record["package_sha256"], str)
        or not SHA256.fullmatch(record["package_sha256"])
        or not isinstance(record["manifest_sha256"], str)
        or not SHA256.fullmatch(record["manifest_sha256"])
    ):
        raise PackageError("rollback-record-invalid")
    if type(record["file_count"]) is not int or record["file_count"] < 1:
        raise PackageError("rollback-record-invalid")
    if not isinstance(record["started_at"], str):
        raise PackageError("rollback-record-invalid")
    if record["state"] == "started":
        if record["completed_at"] is not None:
            raise PackageError("rollback-record-invalid")
    elif not isinstance(record["completed_at"], str):
        raise PackageError("rollback-record-invalid")
    if not isinstance(record["link_removed"], bool):
        raise PackageError("rollback-record-invalid")
    if (
        type(record["target_dev"]) is not int
        or type(record["target_ino"]) is not int
    ):
        raise PackageError("rollback-record-invalid")


def _read_rollback_records(records_dir: Path, records_fd=None) -> list:
    try:
        names = sorted(_list_directory(records_dir, records_fd))
    except OSError:
        raise PackageError("rollback-record-failed") from None
    records = []
    for name in names:
        if not name.endswith(".json"):
            continue
        path = records_dir / name
        raw = _read_file_bounded(
            path, MAX_MANIFEST_BYTES, "rollback-record-invalid"
        )
        record = _parse_json(raw, "rollback-record-invalid")
        if _canonical(record) != raw:
            raise PackageError("rollback-record-invalid")
        _validate_rollback_record(record)
        records.append((path, record))
    return records


def _rollback_pointer_name(target_name: str) -> str:
    return f".{target_name}{ROLLBACK_POINTER_SUFFIX}"


def _read_rollback_pointer(records_dir: Path, target_name: str):
    """Return the durable pointer's record filename, or ``None``."""
    pointer_path = records_dir / _rollback_pointer_name(target_name)
    if _lstat_or_none(pointer_path) is None:
        return None
    raw = _read_file_bounded(
        pointer_path, MAX_MANIFEST_BYTES, "rollback-record-invalid"
    )
    pointer = _parse_json(raw, "rollback-record-invalid")
    if _canonical(pointer) != raw:
        raise PackageError("rollback-record-invalid")
    if (
        not isinstance(pointer, dict)
        or set(pointer) != {"schema", "target_name", "record"}
        or pointer["schema"] != ROLLBACK_POINTER_SCHEMA
        or pointer["target_name"] != target_name
        or not isinstance(pointer["record"], str)
        or not pointer["record"].startswith(target_name + ".")
        or not pointer["record"].endswith(".json")
        or not _component_safe(pointer["record"])
    ):
        raise PackageError("rollback-record-invalid")
    return pointer["record"]


def _write_rollback_pointer(
    records_dir: Path, target_name: str, record_name: str
) -> None:
    """Atomically point ``target_name`` at its current rollback record.

    The pointer is written before the target is deleted and survives
    reinstalls, so an idempotent retry never has to guess among historical
    completed records by filename.
    """
    if (
        not isinstance(record_name, str)
        or not record_name.startswith(target_name + ".")
        or not record_name.endswith(".json")
        or not _component_safe(record_name)
    ):
        raise PackageError("rollback-record-failed")
    pointer = {
        "schema": ROLLBACK_POINTER_SCHEMA,
        "target_name": target_name,
        "record": record_name,
    }
    payload = _canonical(pointer)
    pointer_path = records_dir / _rollback_pointer_name(target_name)
    existing = _lstat_or_none(pointer_path)
    if existing is not None and (
        _is_reparse_stat(existing) or not stat.S_ISREG(existing.st_mode)
    ):
        raise PackageError("rollback-record-failed")
    temp_path = None
    for counter in range(1000):
        candidate = records_dir / (
            f".{pointer_path.name}.tmp-{os.getpid()}-"
            f"{threading.get_ident()}-{counter}"
        )
        try:
            _write_exclusive(candidate, payload, 0o600)
            temp_path = candidate
            break
        except FileExistsError:
            continue
        except OSError:
            try:
                candidate.unlink(missing_ok=True)
            except OSError:
                pass
            raise PackageError("rollback-record-failed") from None
    if temp_path is None:
        raise PackageError("rollback-record-failed")
    try:
        os.replace(str(temp_path), str(pointer_path))
    except OSError:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise PackageError("rollback-record-failed") from None
    _fsync_dir(records_dir)


def _select_completed_rollback(
    records_dir: Path, target_name: str, completed_entries
):
    """Select the current completed record from the durable pointer.

    Multiple completed histories can accumulate for the same target name
    across reinstalls. Their filenames embed a seconds-resolution stamp
    plus PID/counter, so lexicographic order is not operation order.
    """
    record_name = _read_rollback_pointer(records_dir, target_name)
    if record_name is None:
        if len(completed_entries) == 1:
            return completed_entries[0]
        raise PackageError("rollback-record-invalid")
    for path, record in completed_entries:
        if path.name == record_name:
            return path, record
    raise PackageError("rollback-record-invalid")


def _write_rollback_record(records_dir: Path, target_name: str, record: dict) -> Path:
    """Write one exclusive, complete, unique rollback record atomically."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    _validate_rollback_record(record)
    payload = _canonical(record)
    for counter in range(1000):
        candidate = records_dir / (
            f"{target_name}.{stamp}-{os.getpid()}-{counter}.json"
        )
        temp_path = records_dir / (
            f".{target_name}.{stamp}-{os.getpid()}-{counter}."
            f"tmp-{threading.get_ident()}"
        )
        try:
            try:
                _write_exclusive(temp_path, payload, 0o600)
            except FileExistsError:
                continue
            except OSError:
                raise PackageError("rollback-record-failed") from None
            try:
                os.link(str(temp_path), str(candidate))
            except FileExistsError:
                continue
            except OSError:
                raise PackageError("rollback-record-failed") from None
            finally:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            _fsync_dir(records_dir)
            return candidate
        except PackageError:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    raise PackageError("rollback-record-failed")


def _replace_rollback_record(record_path: Path, record: dict) -> None:
    """Atomically advance an existing durable record without deleting it."""
    _validate_rollback_record(record)
    payload = _canonical(record)
    records_dir = record_path.parent
    temp_path = None
    for counter in range(1000):
        candidate = records_dir / (
            f".{record_path.name}.tmp-{os.getpid()}-"
            f"{threading.get_ident()}-{counter}"
        )
        try:
            _write_exclusive(candidate, payload, 0o600)
            temp_path = candidate
            break
        except FileExistsError:
            continue
        except OSError:
            raise PackageError("rollback-record-failed") from None
    if temp_path is None:
        raise PackageError("rollback-record-failed")
    try:
        os.replace(str(temp_path), str(record_path))
    except OSError:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise PackageError("rollback-record-failed") from None
    _fsync_dir(records_dir)


def _validate_rollback_target(resolved_target: Path, target_stat) -> dict:
    if (
        target_stat is None
        or _is_reparse_stat(target_stat)
        or not stat.S_ISDIR(target_stat.st_mode)
    ):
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
            st = _lstat_or_none(entry)
            if (
                st is None
                or _is_reparse_stat(st)
                or not stat.S_ISDIR(st.st_mode)
            ):
                raise PackageError("rollback-tree-unsafe")
            actual_dirs.add(
                entry.relative_to(resolved_target).as_posix()
            )
        for filename in filenames:
            entry = Path(current) / filename
            st = _lstat_or_none(entry)
            if (
                st is None
                or _is_reparse_stat(st)
                or not stat.S_ISREG(st.st_mode)
            ):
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
            st = _lstat_or_none(destination)
            if st is None or _is_reparse_stat(st):
                raise PackageError("rollback-content-mismatch")
            mode_value = stat.S_IMODE(st.st_mode)
            if mode_value != MODES[row["mode"]]:
                raise PackageError("rollback-content-mismatch")
    return {
        "source_commit": manifest["source_commit"],
        "package_sha256": receipt["package_sha256"],
        "manifest_sha256": receipt["manifest_sha256"],
        "file_count": len(rows),
    }


def _rollback_result(record: dict, record_path: Path, *, reconciled: bool) -> dict:
    return {
        "decision": "rolled-back",
        "source_commit": record["source_commit"],
        "package_sha256": record["package_sha256"],
        "file_count": record["file_count"],
        "target_name": record["target_name"],
        "link_removed": bool(record["link_removed"]),
        "record": str(record_path),
        "reconciled": bool(reconciled),
        "activated": False,
        "daemon_reload_executed": False,
        "deployment_authorized": False,
        "deployment_performed": False,
    }


def rollback_install(destdir: Path, target) -> dict:
    destdir = Path(destdir)
    destdir_fd, _dest_st = _open_safe_directory(
        destdir, create=False, require_owner_mode=True, error="unsafe-destdir"
    )
    if destdir_fd is not None:
        os.close(destdir_fd)
    destdir = Path(os.path.abspath(str(destdir)))
    opt_dir = destdir / "opt"
    opt_fd, _opt_st = _open_safe_directory(
        opt_dir, create=False, require_owner_mode=True, error="unsafe-destdir"
    )
    try:
        target = Path(target)
        target_abs = Path(os.path.abspath(str(target)))
        if target_abs.parent != opt_dir:
            raise PackageError("rollback-target-outside-destdir")
        target_name = target_abs.name
        if not TARGET_NAME.fullmatch(target_name):
            raise PackageError("rollback-target-invalid")
        resolved_target = opt_dir / target_name
        target_stat = _stat_direct(opt_fd, resolved_target, target_name)
        if target_stat is not None and (
            _is_reparse_stat(target_stat)
            or not stat.S_ISDIR(target_stat.st_mode)
        ):
            raise PackageError("rollback-target-invalid")
        records_dir = opt_dir / ROLLBACK_DIR_NAME
        records_stat = _stat_direct(opt_fd, records_dir, ROLLBACK_DIR_NAME)
        if records_stat is not None and (
            _is_reparse_stat(records_stat)
            or not stat.S_ISDIR(records_stat.st_mode)
        ):
            raise PackageError("unsafe-destdir")
        existing_records = []
        if records_stat is not None:
            existing_records = _read_rollback_records(records_dir)
        started_existing = [
            (path, record) for path, record in existing_records
            if record["target_name"] == target_name
            and record["state"] == "started"
        ]
        if len(started_existing) > 1:
            raise PackageError("rollback-record-invalid")
        completed_existing = [
            (path, record) for path, record in existing_records
            if record["target_name"] == target_name
            and record["state"] == "completed"
        ]
        manifest_info = None
        if not started_existing:
            if target_stat is None:
                if not completed_existing:
                    raise PackageError("rollback-target-invalid")
            else:
                manifest_info = _validate_rollback_target(
                    resolved_target, target_stat
                )
        records_fd, _records_stat = _open_safe_directory(
            records_dir, create=True, require_owner_mode=True,
            error="unsafe-destdir",
        )
        try:
            with _directory_lock(
                _ROLLBACK_THREAD_LOCK, records_dir, dir_fd=records_fd,
                lock_name=ROLLBACK_LOCK_NAME, error="rollback-record-failed",
            ):
                records = _read_rollback_records(records_dir, records_fd)
                started_entries = [
                    (path, record) for path, record in records
                    if record["target_name"] == target_name
                    and record["state"] == "started"
                ]
                if len(started_entries) > 1:
                    raise PackageError("rollback-record-invalid")
                target_stat_now = _stat_direct(
                    opt_fd, resolved_target, target_name
                )
                if target_stat_now is not None and (
                    _is_reparse_stat(target_stat_now)
                    or not stat.S_ISDIR(target_stat_now.st_mode)
                ):
                    raise PackageError("rollback-target-invalid")
                if started_entries:
                    record_path, record = started_entries[0]
                    if target_stat_now is not None:
                        expected_id = (
                            int(record["target_dev"]),
                            int(record["target_ino"]),
                        )
                        if (
                            int(target_stat_now.st_dev),
                            int(target_stat_now.st_ino),
                        ) != expected_id:
                            raise PackageError("rollback-target-invalid")
                    _write_rollback_pointer(
                        records_dir, target_name, record_path.name
                    )
                    if target_stat_now is not None:
                        try:
                            shutil.rmtree(resolved_target)
                        except OSError:
                            raise PackageError("rollback-failed") from None
                        if _stat_direct(
                            opt_fd, resolved_target, target_name
                        ) is not None:
                            raise PackageError("rollback-failed")
                    link_removed = bool(record["link_removed"])
                    if _remove_current_link(
                        opt_dir, resolved_target, opt_fd=opt_fd
                    ):
                        link_removed = True
                    completed = dict(record)
                    completed["state"] = "completed"
                    completed["completed_at"] = _utc_record_stamp()
                    completed["link_removed"] = link_removed
                    _replace_rollback_record(record_path, completed)
                    _fsync_dir(opt_dir, dir_fd=opt_fd)
                    return _rollback_result(
                        completed, record_path, reconciled=True
                    )
                if target_stat_now is None:
                    completed_entries = [
                        (path, record) for path, record in records
                        if record["target_name"] == target_name
                        and record["state"] == "completed"
                    ]
                    if target_stat is not None:
                        expected_id = (
                            int(target_stat.st_dev),
                            int(target_stat.st_ino),
                        )
                        matching = [
                            (path, record)
                            for path, record in completed_entries
                            if (
                                int(record["target_dev"]),
                                int(record["target_ino"]),
                            ) == expected_id
                        ]
                        if len(matching) != 1:
                            raise PackageError("rollback-record-invalid")
                        record_path, record = matching[0]
                        return _rollback_result(
                            record, record_path, reconciled=True
                        )
                    if not completed_entries:
                        raise PackageError("rollback-target-invalid")
                    record_path, record = _select_completed_rollback(
                        records_dir, target_name, completed_entries
                    )
                    return _rollback_result(
                        record, record_path, reconciled=True
                    )
                if manifest_info is None:
                    manifest_info = _validate_rollback_target(
                        resolved_target, target_stat_now
                    )
                if target_stat is None or (
                    int(target_stat.st_dev), int(target_stat.st_ino)
                ) != (
                    int(target_stat_now.st_dev),
                    int(target_stat_now.st_ino),
                ):
                    raise PackageError("rollback-target-invalid")
                record_started = {
                    "schema": ROLLBACK_RECORD_SCHEMA,
                    "state": "started",
                    "target_name": target_name,
                    "source_commit": manifest_info["source_commit"],
                    "package_sha256": manifest_info["package_sha256"],
                    "manifest_sha256": manifest_info["manifest_sha256"],
                    "file_count": manifest_info["file_count"],
                    "started_at": _utc_record_stamp(),
                    "completed_at": None,
                    "link_removed": False,
                    "target_dev": int(target_stat_now.st_dev),
                    "target_ino": int(target_stat_now.st_ino),
                }
                record_path = _write_rollback_record(
                    records_dir, target_name, record_started
                )
                _write_rollback_pointer(
                    records_dir, target_name, record_path.name
                )
                _fsync_dir(records_dir)
                try:
                    shutil.rmtree(resolved_target)
                except OSError:
                    raise PackageError("rollback-failed") from None
                if _stat_direct(
                    opt_fd, resolved_target, target_name
                ) is not None:
                    raise PackageError("rollback-failed")
                link_removed = _remove_current_link(
                    opt_dir, resolved_target, opt_fd=opt_fd
                )
                record_completed = dict(record_started)
                record_completed["state"] = "completed"
                record_completed["completed_at"] = _utc_record_stamp()
                record_completed["link_removed"] = bool(link_removed)
                _replace_rollback_record(record_path, record_completed)
                _fsync_dir(opt_dir, dir_fd=opt_fd)
                return _rollback_result(
                    record_completed, record_path, reconciled=False
                )
        finally:
            if records_fd is not None:
                os.close(records_fd)
    finally:
        if opt_fd is not None:
            os.close(opt_fd)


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
    install_parser.add_argument("--sha256", default=None)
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
                expected_package_sha256=args.sha256,
            )
        else:
            result = rollback_install(args.destdir, args.target)
    except PackageError as exc:
        print(_canonical({"decision": "blocked", "reason": str(exc)}).decode("ascii"), end="")
        return 2
    except (OSError, RuntimeError, TypeError, KeyError, AttributeError,
            UnicodeError, RecursionError, subprocess.SubprocessError,
            zipfile.BadZipFile):
        print('{"decision":"blocked","reason":"host-agent-package-failed"}\n', end="")
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
