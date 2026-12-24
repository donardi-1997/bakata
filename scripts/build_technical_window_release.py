#!/usr/bin/env python3
"""Build the technical-window composite release with the fixed runtime builders.

Inputs are externally supplied, hash-pinned artifacts. No install, pointer,
container, credential or provider operation. Output is a digest receipt linking
the source commit, BPR, auxiliary assets, vendor artifacts and host package.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

import bakata_candidate_runtime_layer as layer
from bakata_release_mounts import _verify_tree, _write
from bpr_qa_artifact import read_verified

AUX = "5e626be625991b35e6092e53788282e06eebc9420e23dacdabba13ebbd03c48b"
FONTS = {
    "inter-italic.woff2": "e564f652916db6c139570fefb9524a77c4d48f30c92928de9db19b6b5c7a262a",
    "inter.woff2": "693b77d4f32ee9b8bfc995589b5fad5e99adf2832738661f5402f9978429a8e3",
    "plus-jakarta-sans.woff2": "49c62cf1fb70f225ea113361f0134a48858c3a7d0175173aa3e38a0c6c8539d2",
}
VENDOR = {
    "official-8.11.0": "07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989",
    "outage-candidate-8.11.0": "789cb8aa1ae8f83c331f965585aee4ce084e7485b02afdc3b6a7ce7fa5deddf0",
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_release(root, files, raw_manifest):
    payload = {**files, "runtime-manifest.json": raw_manifest}
    if root.exists() or root.is_symlink():
        _verify_tree(root, payload)
        return
    incoming = Path(tempfile.mkdtemp(prefix=".incoming-", dir=root.parent))
    try:
        for name, data in sorted(payload.items()):
            _write(incoming / name, data)
        directories = [path for path in incoming.rglob("*") if path.is_dir()]
        for path in sorted(directories, key=lambda value: len(value.parts), reverse=True) + [incoming]:
            path.chmod(0o555)
            layer.sync(path)
        _verify_tree(incoming, payload)
        incoming.rename(root)
        incoming = None
        layer.sync(root.parent)
        _verify_tree(root, payload)
    finally:
        if incoming is not None and incoming.exists():
            for folder, _, _ in os.walk(incoming):
                Path(folder).chmod(0o700)
            import shutil
            shutil.rmtree(incoming)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bpr-zip", type=Path, required=True)
    parser.add_argument("--bpr-sha", required=True)
    parser.add_argument("--source-commit", required=True,
                        help="BPR source commit; independent from host package provenance")
    parser.add_argument("--fonts-dir", type=Path, required=True)
    parser.add_argument("--mp-official", type=Path, required=True)
    parser.add_argument("--mp-candidate", type=Path, required=True)
    parser.add_argument("--stage-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    # The package manifest is the single source of the pinned source commit.
    package = Path(__file__).resolve().parents[1] / "infra/ops-control/control-runtime-package-v1.json"
    package_raw = package.read_bytes()
    package_data = json.loads(package_raw)
    source = args.source_commit
    if not isinstance(source, str) or len(source) != 40 or any(c not in "0123456789abcdef" for c in source):
        raise SystemExit("invalid release source commit")

    stage = args.stage_root
    info = stage.lstat()
    if (stage.is_symlink() or not stage.is_dir() or info.st_uid != os.geteuid()
            or (info.st_mode & 0o777) != 0o700
            or not stage.name.startswith("bakata-release-stage-")):
        raise SystemExit("unsafe stage root")

    report, files = read_verified(args.bpr_zip, args.bpr_sha, source)
    expanded = dict(files)
    for name, expected in FONTS.items():
        font_path = args.fonts_dir / name
        data = font_path.read_bytes()
        if digest(data) != expected:
            raise SystemExit("font digest mismatch")
        relative = "wp-content/themes/bakata/assets/fonts/" + name
        if relative in expanded:
            raise SystemExit("BPR/auxiliary path conflict")
        expanded[relative] = data

    manifest = layer.manifest_for(expanded, source_commit=source,
                                  bpr_sha256=args.bpr_sha, auxiliary_sha256=AUX)
    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    identity = digest(raw)
    base = stage / (source + "-" + identity)
    write_release(base, expanded, raw)

    roots = {"official-8.11.0": args.mp_official, "outage-candidate-8.11.0": args.mp_candidate}
    releases = {}
    for variant, archive in roots.items():
        result = layer.stage_mp_layer(stage, base, identity, archive, variant)
        releases[variant] = {
            "vendor_artifact_sha256": VENDOR[variant],
            "runtime_sha256": result["manifest_sha256"],
            "release_name": Path(result["release_dir"]).name,
            "files": result["files"],
        }

    package = Path(__file__).resolve().parents[1] / "infra/ops-control/control-runtime-package-v1.json"
    output = {
        "schema": "bakata-technical-window-release-digests-v1",
        "source_commit": source,
        "bpr_artifact_sha256": args.bpr_sha,
        "auxiliary_manifest_sha256": AUX,
        "font_file_sha256": FONTS,
        "base_runtime_sha256": identity,
        "base_file_count": len(expanded),
        "control_package_manifest_sha256": digest(package_raw),
        "control_package_source_commit": package_data["source_commit"],
        "composite_manifest_schema": "bakata-composite-runtime-v1",
        "releases": releases,
    }
    raw_output = json.dumps(output, sort_keys=True, indent=2).encode() + b"\n"
    descriptor = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(raw_output)
    print(json.dumps({"official_runtime_sha256": releases["official-8.11.0"]["runtime_sha256"],
                      "candidate_runtime_sha256": releases["outage-candidate-8.11.0"]["runtime_sha256"],
                      "base_runtime_sha256": identity,
                      "output_sha256": digest(raw_output)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
