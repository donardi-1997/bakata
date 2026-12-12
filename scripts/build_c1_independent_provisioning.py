#!/usr/bin/env python3
"""Offline independent C1 provisioning plan. Never installs into a host."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import zipfile

import build_c1_host_package as package
import build_c1_recovery_bundle as recovery

ROOT = Path(__file__).resolve().parents[1]
contract = recovery.contract
SCHEMA = "bakata-c1-independent-provisioning-v1"
GUARD = "/usr/local/lib/bakata-c1-package-guard"
RECOVERY = "/usr/local/lib/bakata-c1-recovery"
STATE = "/var/lib/bakata-c1-package-barrier"
OPERATIONS = "/run/lock/bakata-candidate-ops.lock"


def destinations():
    result = {
        "infra/c1-package-guard/check.py": GUARD + "/check.py",
        "infra/c1-package-guard/dispatch.py": GUARD + "/dispatch.py",
        contract.BOOTSTRAP_SOURCE: RECOVERY + "/recovery_bootstrap.py",
    }
    for path in contract.GUARD_SOURCES:
        for prefix in ("infra/c1-package-guard/systemd/",
                       "infra/c1-package-guard/dispatcher-systemd/"):
            if path.startswith(prefix):
                result[path] = "/etc/systemd/system/" + path[len(prefix):]
    contract.require(set(result) == contract.GUARD_SOURCES | {contract.BOOTSTRAP_SOURCE}
                     and len(set(result.values())) == len(result), "provisioning-inventory")
    return result


def plan(repository, source):
    bundle, manifest = recovery.build(repository, source)
    payload = {target: (package.read_source_blob(repository, source, name, modes=("100644",)), "0644")
               for name, target in destinations().items()}
    payload[RECOVERY + "/recovery.zip"] = (bundle, "0600")
    contract.require(not set(payload) & {path for path, _ in package.sources().values()},
                     "provisioning-mutable-overlap")
    contract.require(contract.sha(payload[RECOVERY + "/recovery_bootstrap.py"][0]) ==
                     manifest["bootstrap_sha256"], "provisioning-bootstrap-drift")
    # These are required destinations, not commands. No existing directory
    # modes or lock inodes may be replaced by an offline transport builder.
    directories = {GUARD: "0755", RECOVERY: "0700", STATE: "0700",
                   STATE + "/transactions": "0700", "/etc/bakata-commerce": "0700"}
    for target in payload:
        if target.startswith("/etc/systemd/system/"):
            directories[str(Path(target).parent)] = "0755"
    locks = {STATE + "/dispatch.lock": {"mode": "0600", "lifetime": "persistent"},
             STATE + "/lock": {"mode": "0600", "lifetime": "persistent"},
             OPERATIONS: {"mode": "0600", "lifetime": "boot-local"}}
    receipt = {
        "schema": SCHEMA, "source_commit": source,
        "recovery_bundle_sha256": contract.sha(bundle),
        "host_archive_sha256": contract.sha(package.archive_bytes(repository, source)),
        "files": {target: {"sha256": contract.sha(raw), "bytes": len(raw),
                           "mode": mode, "uid": 0, "gid": 0}
                  for target, (raw, mode) in sorted(payload.items())},
        "directories": directories, "locks": locks,
        "reviews_included": False, "systemd_reload_performed": False,
        "installation_authorized": False, "deployment_authorized": False,
        "activation_authorized": False,
    }
    return receipt, payload


def archive_bytes(repository, source):
    receipt, payload = plan(repository, source)
    members = {"manifest.json": (contract.encoded(receipt), "0644")}
    members.update({"payload/" + target.lstrip("/"): value for target, value in payload.items()})
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, (raw, mode) in sorted(members.items()):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (0o100000 | int(mode, 8)) << 16
            archive.writestr(info, raw)
    return stream.getvalue(), receipt


def verify(repository, source, raw):
    expected, receipt = archive_bytes(repository, source)
    contract.require(isinstance(raw, bytes) and raw == expected, "provisioning-archive-drift")
    return {**receipt, "provisioning_archive_sha256": hashlib.sha256(raw).hexdigest(),
            "archive_bytes": len(raw)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, default=ROOT)
    parser.add_argument("--source", required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--archive", type=Path)
    group.add_argument("--verify-archive", type=Path)
    args = parser.parse_args()
    raw, _ = archive_bytes(args.repository, args.source)
    if args.archive:
        with args.archive.open("xb") as stream:
            stream.write(raw)
    else:
        with args.verify_archive.open("rb") as stream:
            raw = stream.read(len(raw) + 1)
    print(json.dumps(verify(args.repository, args.source, raw), sort_keys=True))


if __name__ == "__main__":
    main()
