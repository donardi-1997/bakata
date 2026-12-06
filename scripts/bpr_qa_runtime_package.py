#!/usr/bin/env python3
"""Assemble a verified code artifact with pinned disposable runtime components.

This is a filesystem-only staging primitive. It does not invoke Docker, touch a
live checkout, connect to QA, or authorize deployment.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
import stat

from bpr_qa_artifact import read_verified
from bpr_qa_docker_switch import tree_digest

BASE_PATHS = ("plugins/woocommerce/", "mu-plugins/")
RELEASE_PATHS = (
    "themes/bakata/",
    "plugins/bakata-core/",
    "plugins/bakata-agent-dashboard/",
)
MARKERS = {"previous": b"previous\n", "candidate": b"candidate\n"}
SHA256 = re.compile(r"\A[0-9a-f]{64}\Z")
BASE_COMPONENT = re.compile(r"[A-Za-z0-9_.@,-]+\Z")
WINDOWS_DEVICE = re.compile(r"(?i)(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?\Z")
MAX_BASE_FILES = 30_000
MAX_BASE_FILE_BYTES = 64 * 1024 * 1024
MAX_BASE_BYTES = 400 * 1024 * 1024


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def _base_inventory(
    root: Path, expected_sha256: str
) -> list[tuple[Path, str, str]]:
    _require(
        isinstance(expected_sha256, str) and SHA256.fullmatch(expected_sha256),
        "base-tree-digest-invalid",
    )
    _require(
        root.is_absolute()
        and not root.is_symlink()
        and root.resolve(strict=True) == root
        and root.is_dir(),
        "base-tree-root-invalid",
    )
    rows: list[tuple[Path, str, str]] = []
    total = 0
    found = {prefix: False for prefix in BASE_PATHS}
    for path in sorted(root.rglob("*")):
        _require(not path.is_symlink(), "base-tree-symlink")
        if path.is_dir():
            continue
        _require(path.is_file(), "base-tree-nonregular")
        relative = path.relative_to(root).as_posix()
        try:
            relative.encode("ascii")
        except UnicodeEncodeError:
            raise ValueError("base-tree-path-invalid") from None
        parts = relative.split("/")
        _require(
            all(
                BASE_COMPONENT.fullmatch(part)
                and not part.startswith(".")
                and not part.endswith((".", " "))
                and not WINDOWS_DEVICE.fullmatch(part)
                and part.lower()
                not in {
                    "secrets",
                    "uploads",
                    "backups",
                    "node_modules",
                    "wp-config.php",
                }
                for part in parts
            ),
            "base-tree-path-invalid",
        )
        matched = next((prefix for prefix in BASE_PATHS if relative.startswith(prefix)), None)
        _require(matched is not None, "base-tree-path-out-of-scope")
        size = path.stat().st_size
        total += size
        _require(
            0 < size <= MAX_BASE_FILE_BYTES
            and len(rows) < MAX_BASE_FILES
            and total <= MAX_BASE_BYTES,
            "base-tree-size-limit",
        )
        found[matched] = True
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        rows.append((path, relative, digest.hexdigest()))
    _require(all(found.values()), "base-runtime-component-missing")
    _require(tree_digest(root) == expected_sha256, "base-tree-digest-mismatch")
    return rows


def _mkdir_parent(root: Path, relative: str) -> Path:
    path = root.joinpath(*relative.split("/"))
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def _copy_base_file(source: Path, destination: Path, expected_sha256: str) -> None:
    before = source.lstat()
    _require(stat.S_ISREG(before.st_mode) and not source.is_symlink(), "base-tree-drift")
    digest = hashlib.sha256()
    written = 0
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(destination, flags, 0o400)
    try:
        with source.open("rb") as src, os.fdopen(descriptor, "wb") as dst:
            descriptor = -1
            while block := src.read(1024 * 1024):
                written += len(block)
                _require(written <= MAX_BASE_FILE_BYTES, "base-tree-size-limit")
                digest.update(block)
                dst.write(block)
            dst.flush()
            os.fsync(dst.fileno())
        after = source.lstat()
        _require(
            stat.S_ISREG(after.st_mode)
            and not source.is_symlink()
            and (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
            == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
            and written == before.st_size
            and digest.hexdigest() == expected_sha256,
            "base-tree-drift",
        )
        destination.chmod(0o444)
    except BaseException:
        if descriptor >= 0:
            os.close(descriptor)
        destination.unlink(missing_ok=True)
        raise


def _write_release_file(root: Path, relative: str, content: bytes) -> None:
    destination = _mkdir_parent(root, relative)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(destination, flags, 0o400)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        destination.chmod(0o444)
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def _remove_owned_tree(root: Path) -> None:
    if not root.exists() or root.is_symlink():
        return
    directories = [path for path in root.rglob("*") if path.is_dir() and not path.is_symlink()]
    for directory in sorted(directories, key=lambda path: len(path.parts), reverse=True):
        directory.chmod(0o700)
    root.chmod(0o700)
    for path in root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            path.chmod(0o600)
    shutil.rmtree(root)


def stage_verified_release_tree(
    base_runtime: Path,
    output: Path,
    artifact: Path,
    artifact_sha256: str,
    source_commit: str,
    *,
    expected_base_tree_sha256: str,
    fixture_marker: str,
) -> dict:
    """Build one immutable runtime tree from a verified artifact and base inputs.

    ``base_runtime`` may contain only pinned WooCommerce and QA mu-plugin bytes.
    First-party theme/Core/dashboard paths are replaced wholesale by the exact
    members of the verified BPR ZIP. ``fixture_marker`` is synthetic metadata
    required by the disposable switch contract and is not part of the artifact.
    """
    _require(fixture_marker in MARKERS, "fixture-marker-invalid")
    output = Path(output)
    parent = output.parent
    _require(
        output.is_absolute()
        and parent.is_absolute()
        and parent.resolve(strict=True) == parent
        and parent.is_dir()
        and not parent.is_symlink()
        and not output.exists()
        and not output.is_symlink(),
        "runtime-output-invalid",
    )
    base_runtime = Path(base_runtime)
    base_rows = _base_inventory(base_runtime, expected_base_tree_sha256)
    artifact_report, code_files = read_verified(artifact, artifact_sha256, source_commit)

    release_files: dict[str, bytes] = {}
    for archive_path, content in code_files.items():
        prefix = "wp-content/"
        _require(archive_path.startswith(prefix), "release-member-out-of-scope")
        relative = archive_path[len(prefix):]
        _require(
            any(relative.startswith(prefix) for prefix in RELEASE_PATHS),
            "release-member-out-of-scope",
        )
        release_files[relative] = content
    _require(
        all(any(name.startswith(prefix) for name in release_files) for prefix in RELEASE_PATHS),
        "release-component-missing",
    )
    marker_path = "themes/bakata/cd-switch-fixture.txt"
    _require(marker_path not in release_files, "release-reserves-fixture-marker")

    # mkdir is the no-replace reservation: a concurrent caller or preexisting
    # destination fails rather than allowing rename() to replace an empty dir.
    output.mkdir(mode=0o700)
    completed = False
    try:
        for source, relative, file_sha256 in base_rows:
            _copy_base_file(
                source,
                _mkdir_parent(output, relative),
                file_sha256,
            )
        for relative, content in sorted(release_files.items()):
            _write_release_file(output, relative, content)
        _write_release_file(
            output,
            marker_path,
            MARKERS[fixture_marker],
        )

        candidate_sha256 = tree_digest(output)
        _require(
            tree_digest(base_runtime) == expected_base_tree_sha256,
            "base-tree-drift",
        )
        for directory in sorted(
            (path for path in output.rglob("*") if path.is_dir()),
            key=lambda path: len(path.parts),
            reverse=True,
        ):
            directory.chmod(0o555)
        output.chmod(0o555)
        completed = True
        return {
            "schema": "bakata-qa-disposable-runtime-v1",
            "source_commit": source_commit,
            "artifact_sha256": artifact_sha256,
            "manifest_sha256": artifact_report["manifest_sha256"],
            "base_components_tree_sha256": expected_base_tree_sha256,
            "runtime_tree_sha256": candidate_sha256,
            "runtime_files": len(base_rows) + len(release_files) + 1,
            "fixture_marker": fixture_marker,
            "deployment_authorized": False,
            "deployment_performed": False,
        }
    finally:
        if not completed:
            _remove_owned_tree(output)
