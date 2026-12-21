#!/usr/bin/env python3
"""Prepare a new immutable composite using the verified previous runtime.

Offline, private scratch staging only. This does not publish into /srv/bakata,
change current, recreate containers, certify migrations or authorize deployment.
The prior manifest digest must come from independently verified evidence.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re

from bakata_candidate_runtime_layer import FONTS, MP_PATH, verify_runtime_release
from bakata_prod_upstream import AUXILIARY_MANIFEST_SHA256 as AUX
from bakata_release_mounts import _root
from bpr_qa_artifact import allowed, canonical, read_verified
from build_technical_window_release import write_release


def digest(data):
    return hashlib.sha256(data).hexdigest()


def stage_rollforward(*, previous, previous_digest, artifact, artifact_digest, commit, stage_root):
    root = _root(stage_root)
    previous = Path(previous)
    if not isinstance(previous_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", previous_digest):
        raise ValueError("invalid-previous-runtime-pin")
    baseline = verify_runtime_release(previous)
    if baseline["manifest_sha256"] != previous_digest:
        raise ValueError("previous-runtime-pin-mismatch")
    raw = (previous / "runtime-manifest.json").read_bytes()
    if digest(raw) != previous_digest:
        raise ValueError("previous-manifest-changed")
    manifest = json.loads(raw)
    if manifest["auxiliary_manifest_sha256"] != AUX:
        raise ValueError("unexpected-auxiliary-manifest")
    if commit == manifest["source_commit"]:
        raise ValueError("same-source-not-a-rollforward")
    _, files = read_verified(Path(artifact), artifact_digest, commit)

    # Replace first-party content completely: removed files must stay removed.
    # Retain only the reviewed auxiliary paths and current pinned vendor tree.
    fonts = {"wp-content/themes/bakata/assets/fonts/" + name: sha
             for name, sha in FONTS.items()}
    inherited = {}
    vendor = []
    for row in manifest["files"]:
        name = row["path"]
        if name not in fonts and not name.startswith(MP_PATH):
            if not allowed(name):
                raise ValueError("unexpected-previous-layer")
            continue
        if name in files:
            raise ValueError("first-party-layer-conflict")
        data = (previous / name).read_bytes()
        if len(data) != row["bytes"] or digest(data) != row["sha256"]:
            raise ValueError("inherited-byte-drift")
        if name in fonts and digest(data) != fonts[name]:
            raise ValueError("auxiliary-byte-drift")
        if name.startswith(MP_PATH):
            vendor.append(row)
        inherited[name] = data

    if not set(fonts).issubset(inherited) or MP_PATH + "woocommerce-mercadopago.php" not in inherited:
        raise ValueError("incomplete-previous-layers")
    combined = {**files, **inherited}
    if sum(map(len, combined.values())) > 256 * 1024 * 1024:
        raise ValueError("composite-runtime-too-large")
    result_manifest = {
        "schema": "bakata-composite-runtime-v1",
        "source_commit": commit,
        "bpr_artifact_sha256": artifact_digest,
        "auxiliary_manifest_sha256": AUX,
        "files": [{"path": name, "bytes": len(data), "sha256": digest(data)}
                  for name, data in sorted(combined.items())],
    }
    result_raw = canonical(result_manifest)
    identity = digest(result_raw)
    final = root / (commit + "-" + identity)
    write_release(final, combined, result_raw)
    verified = verify_runtime_release(final)
    if verified["manifest_sha256"] != identity:
        raise ValueError("staged-runtime-pin-mismatch")
    # A second full verification also catches baseline drift during preparation.
    if verify_runtime_release(previous)["manifest_sha256"] != previous_digest:
        raise ValueError("previous-runtime-changed")
    return {
        "schema": "bakata-composite-rollforward-v1",
        "source_commit": commit,
        "bpr_artifact_sha256": artifact_digest,
        "previous_runtime_sha256": previous_digest,
        "runtime_sha256": identity,
        "release_name": final.name,
        "file_count": len(combined),
        "first_party_file_count": len(files),
        "inherited_font_count": len(fonts),
        "inherited_vendor_file_count": len(vendor),
        "inherited_vendor_inventory_sha256": digest(canonical(vendor)),
        "deployment_authorized": False,
        "deployment_performed": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", type=Path, required=True)
    parser.add_argument("--previous-digest", required=True)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--artifact-digest", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--stage-root", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(stage_rollforward(**vars(args)), sort_keys=True))


if __name__ == "__main__":
    main()
