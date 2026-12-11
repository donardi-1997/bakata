#!/usr/bin/env python3
"""Stage immutable WordPress code and render a concrete Compose mount override.

Offline staging primitive only. No Docker, Git checkout mutation, live pointer,
deployment authority, or server entrypoint.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import stat
import tempfile

from bpr_qa_artifact import canonical, read_verified, digest

# Preserve the exact two existing production base-compose mounts. The
# dashboard plugin is packaged but this contract does not activate it.
MOUNTS = (
    "wp-content/themes/bakata",
    "wp-content/plugins/bakata-core",
)


def composite_mount_override(release):
    """Reviewed composite sources for WordPress AND CLI; no Docker invocation.

    A legacy base missing a pinned MP tree is NOT an exact rollback target.
    """
    from bakata_candidate_runtime_layer import verify_runtime_release, MP_PATH
    import json
    release = Path(release)
    verify_runtime_release(release)
    names = {entry["path"] for entry in json.loads(
        (release / "runtime-manifest.json").read_bytes())["files"]}
    required = ("wp-content/themes/bakata/style.css",
                "wp-content/plugins/bakata-core/bakata-core.php",
                MP_PATH + "woocommerce-mercadopago.php")
    if not all(name in names for name in required):
        raise ValueError("complete-core-theme-vendor-baseline-required")
    mounts = [{"type": "bind", "source": str(release / relative),
               "target": "/var/www/html/" + relative, "read_only": True,
               "bind": {"create_host_path": False}}
              for relative in (*MOUNTS, MP_PATH.rstrip("/"))]
    return {"services": {service: {"volumes": [dict(item, bind=dict(item["bind"])) for item in mounts]}
                         for service in ("wordpress", "cli")}}


def _root(path):
    root = Path(path).absolute()
    if (os.name != "posix" or root.resolve(strict=True) != root or not root.is_dir()
            or not root.name.startswith("bakata-release-stage-")
            or root.stat().st_uid != os.geteuid()
            or stat.S_IMODE(root.stat().st_mode) != 0o700):
        raise ValueError("unsafe-release-staging-root")
    return root


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fchmod(stream.fileno(), 0o444)
        os.fsync(stream.fileno())


def _verify_tree(root, files):
    expected_dirs = {Path(".")}
    for name in files:
        expected_dirs.update(Path(name).parents)
    dirs = set()
    seen = set()
    for path in (root, *root.rglob("*")):
        info = path.lstat()
        rel = path.relative_to(root)
        if info.st_uid != os.geteuid():
            raise ValueError("release-owner-drift")
        if stat.S_ISDIR(info.st_mode):
            if stat.S_IMODE(info.st_mode) != 0o555:
                raise ValueError("release-directory-mode-drift")
            dirs.add(rel)
        elif stat.S_ISREG(info.st_mode):
            name = rel.as_posix()
            if (info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o444
                    or name not in files or info.st_size != len(files[name])
                    or path.read_bytes() != files[name]):
                raise ValueError("release-file-drift")
            seen.add(name)
        else:
            raise ValueError("release-non-regular-member")
    if seen != set(files) or dirs != expected_dirs:
        raise ValueError("release-tree-drift")


def _unseal(path):
    # Cleanup only the stage created by this invocation, not an existing release.
    for folder, _, _ in os.walk(path):
        Path(folder).chmod(0o700)


def stage(root, artifact, expected_sha, commit):
    """Materialize verified bytes under a private scratch root; no activation.

    Files/directories become non-writable and code is verified on reuse.
    Root ownership/host security and runtime mount verification are separate
    requirements. The scratch parent is deliberately not traversable by WP.
    """
    root = _root(root)
    report, files = read_verified(Path(artifact), expected_sha, commit)
    release_id = commit + "-" + expected_sha
    final = root / release_id
    receipt = {
        "schema": "bakata-immutable-release-stage-v1",
        "release_id": release_id,
        "source_commit": commit,
        "artifact_sha256": expected_sha,
        "manifest_sha256": report["manifest_sha256"],
        "file_count": report["files"],
        "scope": report["scope"],
        "deployment_authorized": False,
        "deployment_performed": False,
    }
    payload = dict(files, **{"stage-receipt.json": canonical(receipt)})
    if final.exists() or final.is_symlink():
        _verify_tree(final, payload)
        return receipt
    temp = Path(tempfile.mkdtemp(prefix=".incoming-", dir=root))
    try:
        for name, raw in sorted(payload.items()):
            _write(temp / name, raw)
        dirs = [p for p in temp.rglob("*") if p.is_dir()]
        for path in sorted(dirs, key=lambda p: len(p.parts), reverse=True) + [temp]:
            path.chmod(0o555)
            _sync_dir(path)
        _verify_tree(temp, payload)
        # Same filesystem; a nonempty existing release cannot be replaced.
        temp.rename(final)
        _sync_dir(root)
        _verify_tree(final, payload)
        return receipt
    finally:
        if temp.exists():
            _unseal(temp)
            shutil.rmtree(temp)


def mount_override(root, artifact, expected_sha, commit):
    """Verify the materialized tree again and return a JSON Compose fragment.

    Concrete digest paths, not symlinks or a mutable 'current' directory.
    Must only be used with a reviewed base/overlay combination. A future
    authorized adapter must recreate both applicable runtime containers,
    inspect effective mounts and verify bytes before recording activation.
    """
    root = _root(root)
    report, files = read_verified(Path(artifact), expected_sha, commit)
    release_id = commit + "-" + expected_sha
    final = root / release_id
    receipt = {
        "schema": "bakata-immutable-release-stage-v1",
        "release_id": release_id,
        "source_commit": commit,
        "artifact_sha256": expected_sha,
        "manifest_sha256": report["manifest_sha256"],
        "file_count": report["files"],
        "scope": report["scope"],
        "deployment_authorized": False,
        "deployment_performed": False,
    }
    _verify_tree(final, dict(files, **{"stage-receipt.json": canonical(receipt)}))
    mounts = [{"type": "bind", "source": str(final / relative),
               "target": "/var/www/html/" + relative, "read_only": True,
               "bind": {"create_host_path": False}} for relative in MOUNTS]
    return {"services": {service: {"volumes": [dict(m, bind=dict(m["bind"])) for m in mounts]}
                         for service in ("wordpress", "cli")}}
