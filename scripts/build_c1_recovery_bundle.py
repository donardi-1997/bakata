#!/usr/bin/env python3
"""Build a deterministic, independently reviewed recovery bundle. Offline only."""
import argparse
import ast
import io
import importlib.util
import json
from pathlib import Path
import subprocess
import zipfile

import build_c1_host_package as package

ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = ROOT / "infra/c1-package-guard/recovery_bootstrap.py"
spec = importlib.util.spec_from_file_location("c1_recovery_bundle_contract", BOOTSTRAP)
contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contract)


def local_imports(raw):
    for node in ast.walk(ast.parse(raw)):
        names = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                 else [node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
        for name in names:
            if name.startswith(("bakata_", "bpr_", "build_c1_", "intelligence")):
                yield name


def build(repository, source):
    contract.require(contract.hex_digest(source, 40), "recovery-exact-source-required")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repository), *args], timeout=15)

    contract.require(git("rev-parse", source + "^{commit}").decode().strip() == source,
                     "recovery-source-not-commit")

    def blob(path, modes=("100644",)):
        row = git("ls-tree", source, "--", path).decode().strip().split("\t")
        contract.require(len(row) == 2 and row[1] == path, "recovery-source-not-regular:" + path)
        parts = row[0].split()
        contract.require(len(parts) == 3 and parts[0] in modes and parts[1] == "blob",
                         "recovery-source-not-regular:" + path)
        raw = git("show", source + ":" + path)
        contract.require(0 < len(raw) <= contract.MAX_FILE, "recovery-source-size")
        return parts[0], raw

    _, bootstrap = blob(contract.BOOTSTRAP_SOURCE)
    # The tool and reviewed source must agree on the contract being built.
    contract.require(bootstrap == BOOTSTRAP.read_bytes(), "recovery-bootstrap-checkout-drift")
    rows, members = {}, {}
    for name, path in sorted(contract.SOURCES.items()):
        _, raw = blob(path)
        contract.require(set(local_imports(raw)) <= set(contract.SOURCES),
                         "recovery-unbundled-dependency:" + name)
        rows[name] = {"source": path, "sha256": contract.sha(raw), "bytes": len(raw)}
        members[contract.member(name)] = raw
    frozen = {}
    for path in sorted(set(package.sources()) | contract.GUARD_SOURCES):
        mode, raw = blob(path, ("100644", "100755") if path in package.sources() else ("100644",))
        frozen[path] = {"mode": mode, "sha256": contract.sha(raw), "bytes": len(raw)}
        members["source/" + path] = raw
    manifest = {"schema": contract.SCHEMA, "source_commit": source,
                "bootstrap_sha256": contract.sha(bootstrap), "modules": rows, "source_files": frozen}
    members["manifest.json"] = contract.encoded(manifest)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, raw in sorted(members.items()):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, raw)
    raw = output.getvalue()
    contract.validate_bundle(raw, source=source, digest=contract.sha(raw),
                             bootstrap_digest=manifest["bootstrap_sha256"])
    return raw, manifest


def verify(repository, source, raw):
    expected, manifest = build(repository, source)
    contract.require(raw == expected, "recovery-bundle-exact-source-mismatch")
    return {"source_commit": source, "bundle_sha256": contract.sha(raw),
            "bootstrap_sha256": manifest["bootstrap_sha256"],
            "modules": len(manifest["modules"]), "frozen_sources": len(manifest["source_files"]), "bytes": len(raw),
            "installation_authorized": False, "activation_authorized": False,
            "deployment_authorized": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, default=ROOT)
    parser.add_argument("--source", required=True)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--archive", type=Path)
    modes.add_argument("--verify-archive", type=Path)
    args = parser.parse_args()
    if args.archive:
        raw, _ = build(args.repository, args.source)
        receipt = verify(args.repository, args.source, raw)
        with args.archive.open("xb") as stream:
            stream.write(raw)
    else:
        with args.verify_archive.open("rb") as stream:
            raw = stream.read(contract.MAX_BUNDLE + 1)
        receipt = verify(args.repository, args.source, raw)
    print(json.dumps(receipt, sort_keys=True))


if __name__ == "__main__":
    main()
