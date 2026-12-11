#!/usr/bin/env python3
"""Refresh host-only custody; never rebuild or re-pin the WordPress release."""
import hashlib
import json
from pathlib import Path
import subprocess


def refresh(root):
    root = Path(root)
    source = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root).decode().strip()
    path = root / "infra/ops-control/control-runtime-package-v1.json"
    manifest = json.loads(path.read_bytes())
    wrapper = {"source": "infra/ops-control/bakata-prod-release.sh",
               "destination": "/usr/local/sbin/bakata-prod-release", "mode": "0755"}
    if (root / wrapper["source"]).is_file():
        existing = [row for row in manifest["files"] if row["destination"] == wrapper["destination"]]
        if existing and (len(existing) != 1 or existing[0]["source"] != wrapper["source"]):
            raise ValueError("ambiguous-wrapper-source")
        if not existing:
            manifest["files"].append(wrapper)
    for row in manifest["files"]:
        row["mode"] = "0755" if row["source"] == wrapper["source"] else "0644"
        content = (root / row["source"]).read_bytes()
        committed = subprocess.check_output(["git", "show", source + ":" + row["source"]], cwd=root)
        if content != committed:
            raise ValueError("uncommitted-package-source")
        row.update(bytes=len(content), sha256=hashlib.sha256(content).hexdigest())
    manifest["source_commit"] = source
    manifest["total_bytes"] = sum(row["bytes"] for row in manifest["files"])
    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    path.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    receipt_path = root / "infra/ops-control/technical-window-release-digests-v1.json"
    receipt = json.loads(receipt_path.read_bytes())
    receipt["control_package_manifest_sha256"] = digest
    receipt["control_package_source_commit"] = source
    receipt_raw = (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode()
    receipt_path.write_bytes(receipt_raw)
    print(json.dumps({"source_commit": source, "manifest_sha256": digest,
                      "receipt_sha256": hashlib.sha256(receipt_raw).hexdigest(),
                      "files": len(manifest["files"]), "bytes": manifest["total_bytes"]},
                     sort_keys=True))


if __name__ == "__main__":
    refresh(Path(__file__).resolve().parents[1])
