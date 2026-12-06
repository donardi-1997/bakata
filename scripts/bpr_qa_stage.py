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

from bpr_qa_artifact import canonical, read_verified, COMMIT, SHA256
from bpr_qa_overlay import ROWS, REFERENCE_COMMIT, match
from bpr_qa_rehearsal import _git_blob, exercise_release_pointer

OVERLAY_CORE = "wp-content/plugins/bakata-core/src/Payments/PreferenceRecovery.php"
MAX_BYTES = 2 * 1024 * 1024
MANIFEST_PATH = "infra/bqi-lightsail/runtime-manifest.json"
PINNED_PATHS = {
    "compose": "infra/bqi-lightsail/compose.yaml",
    "qa_guard": "infra/bqi-lightsail/mu-plugins/qa-guard.php",
    "cart_batch_helper": "infra/bqi-lightsail/mu-plugins/00-qa-cart-remove-batch.php",
    "compose_wrapper": "scripts/bqi-lightsail-compose.sh",
    "validator": "scripts/bqi-lightsail-validate.py",
}
ROLLBACK_KEYS = frozenset(("compose", "qa_guard", "cart_batch_helper"))
# Exact Compose version pinned by the current QA runtime manifest as the
# pre-upgrade rollback candidate; arbitrary older Compose bytes are not valid.
PREVIOUS_COMPOSE_ROLLBACK_SHA256 = (
    "0abaa4e2ace6b6316ed4a8633a37bfb496e87730bec77b89b664e42d27202476"
)
CONSOLIDATED_PATHS = frozenset((*PINNED_PATHS.values(), MANIFEST_PATH,
    "infra/bqi-lightsail/mu-plugins/mp-preference-recovery.php", OVERLAY_CORE))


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


def _historical_overlay(reference_repo):
    overlays = {}
    for row in ROWS:
        data = _git_blob(reference_repo, REFERENCE_COMMIT, row[0])
        match(data, row, allow_normalization=False)
        overlays[row[0]] = data
    return overlays


def consolidated_overlay(reference_repo, commit):
    """Read the consolidated QA overlay from the exact code commit.

    Manifest pins are integrity checks, not approval or active-host evidence.
    Historic #156 bytes remain independently verifiable.
    """
    if not isinstance(commit, str) or not COMMIT.fullmatch(commit):
        raise ValueError("invalid-consolidated-overlay-commit")
    overlays = {name: _git_blob(reference_repo, commit, name)
                for name in sorted(CONSOLIDATED_PATHS)}
    if any(not 0 < len(data) <= MAX_BYTES for data in overlays.values()):
        raise ValueError("consolidated-overlay-size")

    def unique_pairs(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ValueError("duplicate-overlay-manifest-key")
            out[key] = value
        return out

    manifest = json.loads(overlays[MANIFEST_PATH], object_pairs_hook=unique_pairs)
    if not isinstance(manifest, dict) or type(manifest.get("schema")) is not int or manifest["schema"] != 1:
        raise ValueError("invalid-overlay-manifest-schema")
    source = manifest.get("source_sha256")
    rollback = manifest.get("rollback_sha256")
    if (not isinstance(source, dict) or set(source) != set(PINNED_PATHS)
            or not isinstance(rollback, dict) or set(rollback) != ROLLBACK_KEYS):
        raise ValueError("invalid-overlay-manifest-pins")
    for key, path in PINNED_PATHS.items():
        actual = _hash(overlays[path].replace(b"\r\n", b"\n"))
        expected = source[key]
        if not isinstance(expected, str) or not SHA256.fullmatch(expected) or actual != expected:
            raise ValueError("consolidated-overlay-source-hash-mismatch")
        if key in ROLLBACK_KEYS:
            rollback_hash = rollback[key]
            if not isinstance(rollback_hash, str) or not SHA256.fullmatch(rollback_hash):
                raise ValueError("invalid-overlay-rollback-hash")
            # Compose may intentionally pin this exact previous version so
            # the QA lifecycle can restore a pre-upgrade backup. Reject every
            # other divergent digest; the QA guard and cart helper remain
            # same-source-only.
            allowed = ({expected, PREVIOUS_COMPOSE_ROLLBACK_SHA256}
                       if key == "compose" else {expected})
            if rollback_hash not in allowed:
                raise ValueError("consolidated-overlay-rollback-hash-mismatch")
    return overlays


def stage(root, artifact, digest, commit, reference_repo):
    """Preserve the historical #156 overlay rehearsal contract."""
    return _stage(root, artifact, digest, commit, reference_repo, consolidated=False)


def stage_consolidated(root, artifact, digest, commit, reference_repo):
    """Stage current consolidated code and QA-only overlay; never install."""
    return _stage(root, artifact, digest, commit, reference_repo, consolidated=True)


def _stage(root, artifact, digest, commit, reference_repo, *, consolidated):
    root = _root(root)
    report, code = read_verified(artifact, digest, commit)
    overlays = (consolidated_overlay(reference_repo, commit) if consolidated
                else _historical_overlay(reference_repo))
    if consolidated and code.get(OVERLAY_CORE) != overlays.get(OVERLAY_CORE):
        raise ValueError("consolidated-core-overlay-missing-or-different")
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
        "overlay_reference_commit": commit if consolidated else REFERENCE_COMMIT,
        "overlay_source": "consolidated-same-commit" if consolidated else "historical-pinned-reference",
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
