#!/usr/bin/env python3
"""Stage a verified code release and a separate pinned QA overlay in a sandbox.

No Docker, AWS, active checkout, database, or production operations. This
library is a staging primitive and cannot authorize live installation.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile

from bpr_qa_artifact import canonical, read_verified
from bpr_qa_overlay import ROWS, REFERENCE_COMMIT, match
from bpr_qa_rehearsal import _git_blob, exercise_release_pointer

OVERLAY_CORE = "wp-content/plugins/bakata-core/src/Payments/PreferenceRecovery.php"
MAX_BYTES = 2 * 1024 * 1024


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _root(root):
    root = Path(root).absolute()
    if root.resolve(strict=True) != root or not root.is_dir():
        raise ValueError("unsafe-staging-root")
    info = root.stat()
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("staging-root-not-private")
    # The caller may only use a dedicated temporary scratch directory, not an
    # application root. The function has no CLI or active-service adapter.
    if not root.name.startswith("bakata-stage-") or any(root.iterdir()):
        raise ValueError("staging-root-not-empty-scratch")
    return root


def _write(root, files):
    root.mkdir(mode=0o700)
    for relative, content in sorted(files.items()):
        path = root.joinpath(*relative.split("/"))
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        path.chmod(0o400)


def _verify(root, files):
    if root.is_symlink() or not root.is_dir():
        raise ValueError("staged-root-invalid")
    observed = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("staged-symlink")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError("staged-not-regular")
        relative = path.relative_to(root).as_posix()
        if relative not in files or path.stat().st_size != len(files[relative]):
            raise ValueError("staged-file-set-or-size")
        observed[relative] = _hash(path.read_bytes())
    expected = {name: _hash(data) for name, data in files.items()}
    if observed != expected:
        raise ValueError("staged-file-digest-mismatch")


def stage(root, artifact, digest, commit, reference_repo):
    """Create separate code/overlay trees with a digest-bound local receipt."""
    root = _root(root)
    report, code = read_verified(artifact, digest, commit)
    overlays = {}
    for row in ROWS:
        data = _git_blob(reference_repo, REFERENCE_COMMIT, row[0])
        match(data, row, allow_normalization=False)
        overlays[row[0]] = data
    # Never silently replace a newer upstream implementation with an old QA
    # overlay. This conflict needs an explicit reconciliation.
    overlap = set(code) & set(overlays)
    if any(code[name] != overlays[name] for name in overlap):
        raise ValueError("qa-overlay-conflicts-with-release")
    if OVERLAY_CORE not in overlays:
        raise ValueError("required-qa-overlay-missing")
    receipt = {
        "schema": "bakata-qa-staging-v1",
        "source_commit": commit,
        "base_artifact_sha256": digest,
        "base_manifest_sha256": report["manifest_sha256"],
        "overlay_reference_commit": REFERENCE_COMMIT,
        "overlay_sha256": _hash(canonical([
            {"path": path, "sha256": _hash(data)}
            for path, data in sorted(overlays.items())
        ])),
        "base_files": len(code), "overlay_files": len(overlays),
        "code_and_overlay_separate": True,
        "deployment_authorized": False, "deployment_performed": False,
    }
    temp = Path(tempfile.mkdtemp(prefix=".staging-", dir=root))
    try:
        _write(temp / "code", code)
        _write(temp / "qa-overlay", overlays)
        _verify(temp / "code", code)
        _verify(temp / "qa-overlay", overlays)
        # Verify real extracted file bytes both during failure rollback and
        # during the successful pointer rehearsal. No live mounts are used.
        def smoke():
            _verify(temp / "code", code)
            _verify(temp / "qa-overlay", overlays)
        receipt["sandbox_transaction"] = exercise_release_pointer(
            temp / "transaction", "bpr-qa-" + digest[:12], digest, smoke)
        receipt["rollback_scope"] = "sandbox-pointer-only"
        receipt["active_service_rollback_proven"] = False
        manifest = canonical(receipt)
        with (temp / "receipt.json").open("xb") as stream:
            stream.write(manifest)
            stream.flush()
            os.fsync(stream.fileno())
        (temp / "receipt.json").chmod(0o400)
        final = root / "verified"
        if final.exists() or final.is_symlink():
            raise ValueError("staging-destination-exists")
        temp.rename(final)
        return receipt
    finally:
        if temp.exists():
            shutil.rmtree(temp)
