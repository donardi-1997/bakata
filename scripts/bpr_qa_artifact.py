#!/usr/bin/env python3
"""Immutable first-party WordPress code artifact. No install or remote access."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import zipfile

from bpr_qa_rehearsal import COMMIT, SHA256, _git_blob

PREFIXES = (
    "wp-content/themes/bakata/",
    "wp-content/plugins/bakata-core/",
    "wp-content/plugins/bakata-agent-dashboard/",
)
REQUIRED = frozenset((
    PREFIXES[0] + "style.css",
    PREFIXES[1] + "bakata-core.php",
    PREFIXES[2] + "bakata-agent-dashboard.php",
))
MANIFEST = "BAKATA_RELEASE_MANIFEST.json"
SCHEMA = "bakata-first-party-code-v1"
MAX_FILES = 512
MAX_FILE = 2 * 1024 * 1024
MAX_TOTAL = 16 * 1024 * 1024
MAX_ARCHIVE = MAX_TOTAL + 1024 * 1024
MAX_MANIFEST = 256 * 1024
PATH = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*\Z")
# A release is application code/assets only, not host configuration or dumps.
EXTENSIONS = frozenset((".php", ".css", ".js", ".mjs", ".json", ".svg", ".png",
                        ".jpg", ".jpeg", ".webp", ".ico", ".woff", ".woff2",
                        ".txt", ".md", ".pot", ".po", ".mo", ".html"))


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
            + "\n").encode("ascii")


def allowed(name: str) -> bool:
    if not isinstance(name, str) or len(name) > 240 or not PATH.fullmatch(name):
        return False
    if not any(name.startswith(prefix) for prefix in PREFIXES):
        return False
    parts = name.split("/")
    if any(part.startswith(".") or part.lower() in {
            "secrets", "uploads", "backups", "node_modules", "wp-config.php",
            "credentials.json", "secrets.json", "config.local.json"
            } for part in parts):
        return False
    return Path(name).suffix.lower() in EXTENSIONS


def _check_paths(names):
    if not REQUIRED.issubset(names) or not 1 <= len(names) <= MAX_FILES:
        raise ValueError("invalid-release-file-set")
    if any(not allowed(name) for name in names):
        raise ValueError("invalid-release-path")
    folded = set()
    for name in names:
        key = name.lower()
        if key in folded:
            raise ValueError("case-collision")
        folded.add(key)
    for key in folded:
        parts = key.split("/")
        if any("/".join(parts[:i]) in folded for i in range(1, len(parts))):
            raise ValueError("file-directory-collision")


def _entries(root: Path, commit: str) -> dict[str, bytes]:
    if not COMMIT.fullmatch(commit):
        raise ValueError("invalid-source-commit")
    if root.is_symlink() or not root.is_dir():
        raise ValueError("invalid-source-root")
    resolved = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--verify", commit + "^{commit}"],
        capture_output=True, check=True, timeout=15).stdout.strip()
    if resolved != commit.encode("ascii"):
        raise ValueError("source-commit-mismatch")
    listing = subprocess.run(
        ["git", "-C", str(root), "ls-tree", "-r", "-z", "-l", commit, "--",
         *(prefix.rstrip("/") for prefix in PREFIXES)],
        capture_output=True, check=True, timeout=15).stdout
    if len(listing) > MAX_MANIFEST * 2:
        raise ValueError("tree-too-large")
    rows = {}
    total = 0
    for record in listing.split(b"\0"):
        if not record:
            continue
        meta, raw_name = record.split(b"\t", 1)
        mode, kind, _, size = meta.split()
        name = raw_name.decode("ascii")
        if name in rows or mode not in (b"100644", b"100755") or kind != b"blob":
            raise ValueError("non-regular-source-member")
        length = int(size)
        total += length
        if not 0 <= length <= MAX_FILE or total > MAX_TOTAL:
            raise ValueError("source-size-limit")
        rows[name] = length
    _check_paths(rows)
    files = {}
    for name, length in sorted(rows.items()):
        content = _git_blob(root, commit, name)
        if len(content) != length:
            raise ValueError("source-size-mismatch")
        files[name] = content
    return files


def _manifest(commit, files):
    return {"schema": SCHEMA, "source_commit": commit,
            "scope": "first-party-wordpress-code-only",
            "files": [{"path": name, "bytes": len(content), "sha256": digest(content)}
                      for name, content in sorted(files.items())]}


def build(root: Path, output: Path, commit: str) -> dict:
    files = _entries(root, commit)
    manifest = _manifest(commit, files)
    manifest_bytes = canonical(manifest)
    if len(manifest_bytes) > MAX_MANIFEST:
        raise ValueError("manifest-too-large")
    if output.exists() or output.is_symlink() or output.parent.is_symlink():
        raise ValueError("unsafe-output")
    # ZIP_STORED avoids compressor-version dependent bytes.
    descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                         | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(descriptor, "wb") as raw:
            with zipfile.ZipFile(raw, "w", compression=zipfile.ZIP_STORED) as archive:
                for name, content in sorted({**files, MANIFEST: manifest_bytes}.items()):
                    info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
                    info.create_system = 3
                    info.external_attr = (stat.S_IFREG | 0o444) << 16
                    archive.writestr(info, content)
            raw.flush()
            os.fsync(raw.fileno())
        artifact_sha = digest(output.read_bytes())
        result = inspect(output, artifact_sha, commit)
        output.chmod(0o400)
        return result
    except BaseException:
        output.unlink(missing_ok=True)
        raise


def read_verified(path: Path, expected_sha: str, commit: str) -> tuple[dict, dict[str, bytes]]:
    if not SHA256.fullmatch(expected_sha) or not COMMIT.fullmatch(commit):
        raise ValueError("invalid-release-identity")
    if path.is_symlink() or not path.is_file():
        raise ValueError("unsafe-artifact")
    with path.open("rb") as stream:
        raw = stream.read(MAX_ARCHIVE + 1)
    if len(raw) > MAX_ARCHIVE or digest(raw) != expected_sha:
        raise ValueError("artifact-digest-or-size-mismatch")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        infos = archive.infolist()
        if len(infos) > MAX_FILES + 1:
            raise ValueError("archive-too-many-members")
        names = [info.filename for info in infos]
        if len(names) != len(set(names)) or MANIFEST not in names:
            raise ValueError("invalid-archive-members")
        _check_paths(set(names) - {MANIFEST})
        total = 0
        contents = {}
        for info in infos:
            limit = MAX_MANIFEST if info.filename == MANIFEST else MAX_FILE
            if (info.is_dir() or info.orig_filename != info.filename
                    or info.create_system != 3
                    or info.external_attr >> 16 != stat.S_IFREG | 0o444
                    or info.compress_type != zipfile.ZIP_STORED
                    or info.flag_bits & 1
                    or not 0 <= info.file_size <= limit):
                raise ValueError("unsafe-archive-member")
            total += info.file_size
            if total > MAX_TOTAL + MAX_MANIFEST:
                raise ValueError("archive-content-limit")
            contents[info.filename] = archive.read(info)
        manifest_bytes = contents.pop(MANIFEST)
        if sum(map(len, contents.values())) > MAX_TOTAL:
            raise ValueError("archive-content-limit")
        if manifest_bytes != canonical(_manifest(commit, contents)):
            raise ValueError("manifest-content-or-commit-mismatch")
    report = {"schema": SCHEMA, "source_commit": commit, "artifact_sha256": expected_sha,
            "manifest_sha256": digest(manifest_bytes), "files": len(contents),
            "content_bytes": sum(map(len, contents.values())),
            "scope": "first-party-wordpress-code-only",
            "deployment_authorized": False, "deployment_performed": False}
    return report, contents


def inspect(path: Path, expected_sha: str, commit: str) -> dict:
    return read_verified(path, expected_sha, commit)[0]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    package = commands.add_parser("package")
    package.add_argument("--repository-root", type=Path, default=Path.cwd())
    package.add_argument("--output", type=Path, required=True)
    package.add_argument("--commit", required=True)
    verify = commands.add_parser("verify")
    verify.add_argument("--artifact", type=Path, required=True)
    verify.add_argument("--sha256", required=True)
    verify.add_argument("--commit", required=True)
    args = parser.parse_args(argv)
    try:
        result = (build(args.repository_root, args.output, args.commit)
                  if args.command == "package"
                  else inspect(args.artifact, args.sha256, args.commit))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError,
            zipfile.BadZipFile):
        print('{"status":"blocked","reason":"release-artifact-validation-failed"}')
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
