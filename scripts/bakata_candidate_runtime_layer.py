#!/usr/bin/env python3
"""Compose a new immutable BPR+auxiliary runtime without changing either source."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile

COMMIT = "ee6bccce3425ece18f3a9e4f3415e0e05377e47c"
BPR = "e7361c65693ba9567e7e0c6c729d8b52b81f3fa0d5c584c540369be74067b5af"
AUX = "5e626be625991b35e6092e53788282e06eebc9420e23dacdabba13ebbd03c48b"
FONTS = {
    "inter-italic.woff2": "e564f652916db6c139570fefb9524a77c4d48f30c92928de9db19b6b5c7a262a",
    "inter.woff2": "693b77d4f32ee9b8bfc995589b5fad5e99adf2832738661f5402f9978429a8e3",
    "plus-jakarta-sans.woff2": "49c62cf1fb70f225ea113361f0134a48858c3a7d0175173aa3e38a0c6c8539d2",
}
ROOT = Path("/srv/bakata/releases")
STAGING = Path("/var/lib/bakata/restore-staging")
BASE = ROOT / (COMMIT + "-" + BPR)
ASSETS = Path("/srv/bakata/auxiliary") / (COMMIT + "-" + AUX)


def verify_runtime_release(release):
    """Verify the existing composite format, never synthesize a second manifest.

    Reuses Intelligence's manifest grammar and immutable staging's full-tree
    verifier. The source commit and digest must also match the directory name.
    """
    from bakata_release_mounts import _verify_tree
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/intelligence"))
    from intelligence.composite_runtime import _valid, MAX_BYTES

    release = Path(release)
    if not release.is_absolute() or release.resolve() != release or not release.is_dir():
        raise ValueError("unsafe-composite-release")
    path = release / "runtime-manifest.json"
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_BYTES:
        raise ValueError("invalid-runtime-manifest")
    raw = path.read_bytes()
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate runtime manifest key")
            result[key] = value
        return result
    manifest = _valid(json.loads(raw, object_pairs_hook=unique))
    identity = hashlib.sha256(raw).hexdigest()
    if release.name != manifest["source_commit"] + "-" + identity:
        raise ValueError("composite-release-identity-mismatch")
    files = {}
    total = 0
    for entry in manifest["files"]:
        name = entry["path"]
        member = release / name
        if name == "runtime-manifest.json" or member.resolve() != member:
            raise ValueError("unsafe-composite-member")
        info = member.lstat()
        total += entry["bytes"]
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_size != entry["bytes"] or info.st_size > MAX_BYTES
                or total > 256 * 1024 * 1024):
            raise ValueError("composite-member-shape-mismatch")
        data = member.read_bytes()
        if hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise ValueError("composite-member-digest-mismatch")
        files[name] = data
    _verify_tree(release, {**files, "runtime-manifest.json": raw})
    return {"files": len(files), "manifest_sha256": identity,
            "source_commit": manifest["source_commit"],
            "manifest_schema": manifest["schema"]}


def sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def manifest_for(files):
    return {"schema": "bakata-composite-runtime-v1", "source_commit": COMMIT,
            "bpr_artifact_sha256": BPR, "auxiliary_manifest_sha256": AUX,
            "files": [{"path": path, "sha256": hashlib.sha256(data).hexdigest(),
                       "bytes": len(data)} for path, data in sorted(files.items())]}


def main():
    result = {"source_commit": COMMIT, "bpr_artifact_sha256": BPR,
              "auxiliary_manifest_sha256": AUX, "activated": False}
    incoming = None
    try:
        if (os.geteuid() or Path("/proc/sys/kernel/hostname").read_text().strip()
                != "ip-172-26-0-229" or not ROOT.is_dir() or ROOT.is_symlink()):
            raise ValueError("candidate-or-root-mismatch")
        sys.path.insert(0, str(STAGING / "historical-tools-42716889"))
        from bpr_qa_artifact import canonical, read_verified
        from bakata_release_mounts import _verify_tree
        report, files = read_verified(STAGING / ("bpr-" + COMMIT + ".zip"), BPR, COMMIT)
        original_receipt = {
            "schema": "bakata-immutable-release-stage-v1", "release_id": COMMIT + "-" + BPR,
            "source_commit": COMMIT, "artifact_sha256": BPR,
            "manifest_sha256": report["manifest_sha256"], "file_count": report["files"],
            "scope": report["scope"], "deployment_authorized": False,
            "deployment_performed": False,
        }
        _verify_tree(BASE, dict(files, **{"stage-receipt.json": canonical(original_receipt)}))
        manifest_bytes = (ASSETS / "auxiliary-manifest.json").read_bytes()
        if hashlib.sha256(manifest_bytes).hexdigest() != AUX:
            raise ValueError("auxiliary-manifest-drift")
        expanded = dict(files)
        for name, expected in FONTS.items():
            path = ASSETS / name
            if path.is_symlink() or stat.S_IMODE(path.stat().st_mode) != 0o444:
                raise ValueError("unsafe-auxiliary-source")
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError("auxiliary-byte-drift")
            relative = "wp-content/themes/bakata/assets/fonts/" + name
            if relative in expanded:
                raise ValueError("bpr-auxiliary-path-conflict")
            expanded[relative] = data
        manifest = manifest_for(expanded)
        raw = canonical(manifest)
        identity = hashlib.sha256(raw).hexdigest()
        target = ROOT / (COMMIT + "-" + identity)
        payload = dict(expanded, **{"runtime-manifest.json": raw})
        if target.exists() or target.is_symlink():
            _verify_tree(target, payload)
            result.update(status="prepared", release_dir=str(target), runtime_sha256=identity,
                          verified_after_publish=True, file_count=len(expanded))
            return 0
        incoming = Path(tempfile.mkdtemp(prefix=".incoming-runtime-", dir=ROOT))
        for name, data in sorted(payload.items()):
            path = incoming / name
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444)
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        dirs = [p for p in incoming.rglob("*") if p.is_dir()]
        for path in sorted(dirs, key=lambda p: len(p.parts), reverse=True) + [incoming]:
            path.chmod(0o555)
            sync(path)
        _verify_tree(incoming, payload)
        incoming.rename(target)
        incoming = None
        sync(ROOT)
        _verify_tree(target, payload)
        result.update(status="prepared", release_dir=str(target), runtime_sha256=identity,
                      verified_after_publish=True, file_count=len(expanded))
        return 0
    except Exception as exc:
        result.update(status="blocked", error_class=type(exc).__name__)
        return 2
    finally:
        # Never delete a published release or pre-existing path.
        if incoming is not None and incoming.exists():
            for folder, _, _ in os.walk(incoming):
                Path(folder).chmod(0o700)
            shutil.rmtree(incoming)
        print(json.dumps(result, sort_keys=True), flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
