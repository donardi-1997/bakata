#!/usr/bin/env python3
"""Compose a new immutable BPR+auxiliary runtime without changing either source."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import zipfile
from pathlib import PurePosixPath

HOST = "ip-172-26-7-217"
FONTS = {
    "inter-italic.woff2": "e564f652916db6c139570fefb9524a77c4d48f30c92928de9db19b6b5c7a262a",
    "inter.woff2": "693b77d4f32ee9b8bfc995589b5fad5e99adf2832738661f5402f9978429a8e3",
    "plus-jakarta-sans.woff2": "49c62cf1fb70f225ea113361f0134a48858c3a7d0175173aa3e38a0c6c8539d2",
}
ROOT = Path("/srv/bakata/releases")
MP_ARTIFACTS = {
    "official-8.11.0": "07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989",
    "outage-candidate-8.11.0": "789cb8aa1ae8f83c331f965585aee4ce084e7485b02afdc3b6a7ce7fa5deddf0",
}
MP_PATH = "wp-content/plugins/woocommerce-mercadopago/"


def stage_mp_layer(root, base, expected_base_sha, archive, variant):
    """Offline scratch staging only; same manifest grammar, no activation.

    Stage official and candidate from the SAME independently pinned base to
    make a full vendor rollback possible. Never replace an installed plugin.
    """
    from bakata_release_mounts import _root, _write, _verify_tree, _unseal
    root = _root(root)
    base = Path(base)
    verified = verify_runtime_release(base)
    if verified["manifest_sha256"] != expected_base_sha:
        raise ValueError("base-runtime-pin-mismatch")
    expected_vendor = MP_ARTIFACTS.get(variant)
    if expected_vendor is None:
        raise ValueError("unreviewed-vendor-variant")
    descriptor = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 32 * 1024 * 1024:
            raise ValueError("unsafe-vendor-archive")
        raw_archive = stream.read(32 * 1024 * 1024 + 1)
        if len(raw_archive) != info.st_size:
            raise ValueError("vendor-archive-changed")
    if hashlib.sha256(raw_archive).hexdigest() != expected_vendor:
        raise ValueError("vendor-artifact-pin-mismatch")
    manifest = json.loads((base / "runtime-manifest.json").read_bytes())
    files = {entry["path"]: (base / entry["path"]).read_bytes() for entry in manifest["files"]}
    if any(name.startswith(MP_PATH) for name in files):
        raise ValueError("vendor-already-present-in-base")
    seen = set()
    total = sum(len(raw) for raw in files.values())
    with zipfile.ZipFile(io.BytesIO(raw_archive)) as package:
        if len(package.infolist()) > 10000:
            raise ValueError("vendor-inventory-too-large")
        for entry in package.infolist():
            name = entry.filename
            parts = PurePosixPath(name).parts
            if (name in seen or not name.startswith("woocommerce-mercadopago/")
                    or "\\" in name or "\x00" in name or ".." in parts
                    or any(part in ("", ".", "..") for part in name.rstrip("/").split("/"))
                    or stat.S_IFMT(entry.external_attr >> 16) == stat.S_IFLNK):
                raise ValueError("unsafe-vendor-member")
            seen.add(name)
            if entry.is_dir():
                continue
            if not 0 <= entry.file_size <= 16 * 1024 * 1024:
                raise ValueError("vendor-member-too-large")
            total += entry.file_size
            if total > 256 * 1024 * 1024:
                raise ValueError("composite-runtime-too-large")
            files["wp-content/plugins/" + name] = package.read(entry)
    if MP_PATH + "woocommerce-mercadopago.php" not in files:
        raise ValueError("vendor-bootstrap-missing")
    manifest["files"] = [{"path": name, "bytes": len(raw),
                          "sha256": hashlib.sha256(raw).hexdigest()}
                         for name, raw in sorted(files.items())]
    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    identity = hashlib.sha256(raw).hexdigest()
    final = root / (manifest["source_commit"] + "-" + identity)
    payload = {**files, "runtime-manifest.json": raw}
    incoming = None
    try:
        if final.exists() or final.is_symlink():
            _verify_tree(final, payload)
        else:
            incoming = Path(tempfile.mkdtemp(prefix=".incoming-vendor-", dir=root))
            for name, data in sorted(payload.items()):
                _write(incoming / name, data)
            directories = [path for path in incoming.rglob("*") if path.is_dir()]
            for directory in sorted(directories, key=lambda path: len(path.parts), reverse=True) + [incoming]:
                directory.chmod(0o555)
                sync(directory)
            _verify_tree(incoming, payload)
            incoming.rename(final)
            incoming = None
            sync(root)
        result = verify_runtime_release(final)
        return {**result, "release_dir": str(final), "vendor_artifact_sha256": expected_vendor,
                "base_runtime_sha256": expected_base_sha, "deployment_authorized": False}
    finally:
        if incoming is not None and incoming.exists():
            _unseal(incoming)
            shutil.rmtree(incoming)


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


def manifest_for(files, *, source_commit, bpr_sha256, auxiliary_sha256):
    return {"schema": "bakata-composite-runtime-v1", "source_commit": source_commit,
            "bpr_artifact_sha256": bpr_sha256, "auxiliary_manifest_sha256": auxiliary_sha256,
            "files": [{"path": path, "sha256": hashlib.sha256(data).hexdigest(),
                       "bytes": len(data)} for path, data in sorted(files.items())]}


def build(*, source_commit, bpr_artifact, bpr_sha256, auxiliary_dir, auxiliary_sha256,
          release_root=ROOT, staging_tools, expected_hostname=HOST, verifier=None,
          require_root=True):
    """Compose one immutable BPR+auxiliary runtime from explicit inputs.

    Every input is verified: the artifact against its SHA and commit, the base
    release against the artifact tree, the auxiliary manifest and fonts against
    their pins. The result is written atomically and verified after publish.
    """
    from bakata_release_mounts import _verify_tree
    release_root = Path(release_root)
    auxiliary_dir = Path(auxiliary_dir)
    result = {"source_commit": source_commit, "bpr_artifact_sha256": bpr_sha256,
              "auxiliary_manifest_sha256": auxiliary_sha256, "activated": False}
    incoming = None
    try:
        hostname = (Path("/proc/sys/kernel/hostname").read_text().strip()
                    if require_root else expected_hostname)
        if ((require_root and os.geteuid()) or hostname != expected_hostname
                or not release_root.is_dir() or release_root.is_symlink()):
            raise ValueError("candidate-or-root-mismatch")
        base = release_root / (source_commit + "-" + bpr_sha256)
        if verifier is None:
            sys.path.insert(0, str(staging_tools))
            from bpr_qa_artifact import canonical, read_verified
        else:
            canonical, read_verified = verifier
        report, files = read_verified(Path(bpr_artifact), bpr_sha256, source_commit)
        original_receipt = {
            "schema": "bakata-immutable-release-stage-v1",
            "release_id": source_commit + "-" + bpr_sha256,
            "source_commit": source_commit, "artifact_sha256": bpr_sha256,
            "manifest_sha256": report["manifest_sha256"], "file_count": report["files"],
            "scope": report["scope"], "deployment_authorized": False,
            "deployment_performed": False,
        }
        _verify_tree(base, dict(files, **{"stage-receipt.json": canonical(original_receipt)}))
        manifest_bytes = (auxiliary_dir / "auxiliary-manifest.json").read_bytes()
        if hashlib.sha256(manifest_bytes).hexdigest() != auxiliary_sha256:
            raise ValueError("auxiliary-manifest-drift")
        expanded = dict(files)
        for name, expected in FONTS.items():
            path = auxiliary_dir / name
            if path.is_symlink() or stat.S_IMODE(path.stat().st_mode) != 0o444:
                raise ValueError("unsafe-auxiliary-source")
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError("auxiliary-byte-drift")
            relative = "wp-content/themes/bakata/assets/fonts/" + name
            if relative in expanded:
                raise ValueError("bpr-auxiliary-path-conflict")
            expanded[relative] = data
        manifest = manifest_for(expanded, source_commit=source_commit,
                                bpr_sha256=bpr_sha256,
                                auxiliary_sha256=auxiliary_sha256)
        raw = canonical(manifest)
        identity = hashlib.sha256(raw).hexdigest()
        target = release_root / (source_commit + "-" + identity)
        payload = dict(expanded, **{"runtime-manifest.json": raw})
        if target.exists() or target.is_symlink():
            _verify_tree(target, payload)
            result.update(status="prepared", release_dir=str(target), runtime_sha256=identity,
                          verified_after_publish=True, file_count=len(expanded))
            return result
        incoming = Path(tempfile.mkdtemp(prefix=".incoming-runtime-", dir=release_root))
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
        sync(release_root)
        _verify_tree(target, payload)
        result.update(status="prepared", release_dir=str(target), runtime_sha256=identity,
                      verified_after_publish=True, file_count=len(expanded))
        return result
    except Exception as exc:
        result.update(status="blocked", error_class=type(exc).__name__)
        return result
    finally:
        if incoming is not None and incoming.exists():
            for folder, _, _ in os.walk(incoming):
                Path(folder).chmod(0o700)
            shutil.rmtree(incoming)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--bpr-artifact", type=Path, required=True)
    parser.add_argument("--bpr-sha256", required=True)
    parser.add_argument("--auxiliary-dir", type=Path, required=True)
    parser.add_argument("--auxiliary-sha256", required=True)
    parser.add_argument("--release-root", type=Path, default=ROOT)
    parser.add_argument("--staging-tools", type=Path, required=True,
                        help="directory holding the bpr_qa_artifact and release-mount modules")
    parser.add_argument("--expected-hostname", default=HOST)
    parser.add_argument("--no-root-required", action="store_true",
                        help="offline assembly in a scratch tree only")
    args = parser.parse_args(argv)
    result = build(source_commit=args.source_commit, bpr_artifact=args.bpr_artifact,
                   bpr_sha256=args.bpr_sha256, auxiliary_dir=args.auxiliary_dir,
                   auxiliary_sha256=args.auxiliary_sha256, release_root=args.release_root,
                   staging_tools=args.staging_tools,
                   expected_hostname=args.expected_hostname,
                   require_root=not args.no_root_required)
    print(json.dumps(result, sort_keys=True), flush=True)
    return 0 if result["status"] == "prepared" else 2


if __name__ == "__main__":
    raise SystemExit(main())
