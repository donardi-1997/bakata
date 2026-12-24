#!/usr/bin/env python3
"""Rebuild pinned external WordPress binds in a disposable private directory.

Sources must already be independently retained. No AWS, Docker, activation,
or change to the live release is performed by this module.
"""
import hashlib
import os
from pathlib import Path
import shutil
import stat
import tempfile

import bakata_candidate_runtime_layer as runtime
import bakata_prod_upstream as pins
from bakata_release_mounts import _verify_tree
from bpr_qa_artifact import canonical, read_verified

EXPECTED_RUNTIME = "80a3c10a5b5dcb4a9a83b55a69d8d766e05e41496e70a923a7ee9e1d92ab73bc"


def recover(root, artifact, assets):
    root = Path(root).absolute()
    assets = Path(assets).absolute()
    if (os.name != "posix" or root.resolve(strict=True) != root or not root.is_dir()
            or root.stat().st_uid != os.geteuid() or stat.S_IMODE(root.stat().st_mode) != 0o700
            or not root.name.startswith("bakata-remote-bind-")):
        raise ValueError("unsafe bind recovery root")
    if assets.is_symlink() or assets.resolve(strict=True) != assets or not assets.is_dir():
        raise ValueError("unsafe assets source")
    artifact = Path(artifact).absolute()
    if artifact.is_symlink() or artifact.resolve(strict=True) != artifact:
        raise ValueError("unsafe artifact path")
    _, files = read_verified(artifact, pins.RECOVERY_CANDIDATE[1],
                             pins.RECOVERY_CANDIDATE[0])
    manifest_path = assets / "auxiliary-manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file() or manifest_path.stat().st_size > 262144:
        raise ValueError("unsafe auxiliary manifest")
    if hashlib.sha256(manifest_path.read_bytes()).hexdigest() != pins.AUXILIARY_MANIFEST_SHA256:
        raise ValueError("auxiliary manifest mismatch")
    files = dict(files)
    for name, expected in runtime.FONTS.items():
        source = assets / name
        if source.is_symlink() or not source.is_file() or source.stat().st_size > 2097152:
            raise ValueError("unsafe font")
        raw = source.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("font mismatch")
        target = "wp-content/themes/bakata/assets/fonts/" + name
        if target in files:
            raise ValueError("duplicate font")
        files[target] = raw
    raw_manifest = canonical(runtime.manifest_for(
        files, source_commit=pins.RECOVERY_CANDIDATE[0],
        bpr_sha256=pins.RECOVERY_CANDIDATE[1],
        auxiliary_sha256=pins.AUXILIARY_MANIFEST_SHA256))
    if hashlib.sha256(raw_manifest).hexdigest() != EXPECTED_RUNTIME:
        raise ValueError("runtime digest mismatch")
    payload = dict(files, **{"runtime-manifest.json": raw_manifest})
    final = root / ("recovered-" + EXPECTED_RUNTIME)
    if final.exists() or final.is_symlink():
        raise ValueError("recovery destination already exists")
    temporary = Path(tempfile.mkdtemp(prefix=".bind-recovery-", dir=root))
    try:
        for name, raw in sorted(payload.items()):
            path = temporary / name
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444)
            with os.fdopen(fd, "wb") as output:
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
        dirs = [p for p in temporary.rglob("*") if p.is_dir()]
        for path in sorted(dirs, key=lambda p: len(p.parts), reverse=True) + [temporary]:
            path.chmod(0o555)
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        _verify_tree(temporary, payload)
        temporary.rename(final)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        _verify_tree(final, payload)
        return {"runtime_sha256": EXPECTED_RUNTIME, "file_count": len(files),
                "destination": str(final), "activated": False, "deployment_authorized": False}
    finally:
        if temporary.exists():
            for folder, _, _ in os.walk(temporary):
                Path(folder).chmod(0o700)
            shutil.rmtree(temporary)
