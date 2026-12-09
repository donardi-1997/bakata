#!/usr/bin/env python3
"""Validate and rehearse the bakata-composite-runtime-v1 contract.

Static mode cross-checks the contract against the Control deploy binding.
Rehearsal mode verifies a sandbox filesystem layout (pointer custody, release
manifest digests, shared lock, absent install marker, backup root) without
touching a live runtime. It never reads credentials or starts containers.
"""
import argparse
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys

from bakata_prod_release_executor import verify_release

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "infra/ops-control/bakata-composite-runtime-v1.json"
BINDING = ROOT / "infra/ops-control/prod-deploy-adapter-binding.json"
SCHEMA = "bakata-composite-runtime-contract-v1"
SAFE_NAME = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")
IMAGE = re.compile(r"^sha256:[0-9a-f]{64}$")
KEYS = {"schema", "version", "status", "account", "region", "managed_node", "release",
        "identity", "startup", "coordination", "rollback", "compatibility"}


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key: " + key)
        result[key] = value
    return result


def _absolute(value, label):
    if not isinstance(value, str) or not value.startswith("/") or ".." in PurePosixPath(value).parts:
        raise ValueError("unsafe absolute path: " + label)
    return value


def load_contract(path=CONTRACT):
    data = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique)
    if type(data) is not dict or set(data) != KEYS or data["schema"] != SCHEMA or data["version"] != 1:
        raise ValueError("invalid composite runtime contract")
    if data["status"] != "proposed" or not re.fullmatch(r"[0-9]{12}", data["account"]) \
            or not re.fullmatch(r"[a-z]{2}-[a-z]+-[0-9]", data["region"]) \
            or not re.fullmatch(r"mi-[0-9a-f]{17}", data["managed_node"]):
        raise ValueError("invalid contract identity")
    release = data["release"]
    if type(release) is not dict or set(release) != {
            "root", "current", "pointer", "pointer_owner", "manifest", "manifest_schema", "immutable"}:
        raise ValueError("invalid release contract")
    _absolute(release["root"], "release.root")
    _absolute(release["current"], "release.current")
    if not PurePosixPath(release["current"]).is_relative_to(PurePosixPath(release["root"]).parent):
        raise ValueError("pointer outside release custody")
    if (release["pointer"] != "absolute-symlink" or release["pointer_owner"] != "root"
            or not SAFE_NAME.fullmatch(release["manifest"]) or release["immutable"] is not True
            or release["manifest"] != "runtime-manifest.json"
            or release["manifest_schema"] != "bakata-composite-runtime-v1"):
        raise ValueError("invalid release custody")
    identity = data["identity"]
    if type(identity) is not dict or set(identity) != {"containers", "network", "volumes"}:
        raise ValueError("invalid identity contract")
    names = []
    for role, container in identity["containers"].items():
        if type(container) is not dict or not {"name", "image"} <= set(container) \
                or not SAFE_NAME.fullmatch(container["name"]) or not IMAGE.fullmatch(container["image"]):
            raise ValueError("invalid container identity: " + role)
        names.append(container["name"])
    network = identity["network"]
    if type(network) is not dict or set(network) != {"name", "internal", "driver"} \
            or not SAFE_NAME.fullmatch(network["name"]) or network["internal"] is not True:
        raise ValueError("invalid network identity")
    for volume in identity["volumes"].values():
        if not isinstance(volume, str) or not SAFE_NAME.fullmatch(volume):
            raise ValueError("invalid volume identity")
    names += [network["name"], *identity["volumes"].values()]
    if len(names) != len(set(names)):
        raise ValueError("duplicate runtime identity")
    startup = data["startup"]
    if type(startup) is not dict or startup.get("order", [])[:2] != ["database", "wordpress"] \
            or not {"database-ready", "wordpress-http", "wordpress-db"} <= set(startup.get("checks", [])):
        raise ValueError("invalid startup order or checks")
    coordination = data["coordination"]
    if type(coordination) is not dict or set(coordination) != {
            "lock", "installation_marker", "journal", "backup_root"}:
        raise ValueError("invalid coordination contract")
    for key, value in coordination.items():
        _absolute(value, "coordination." + key)
    rollback = data["rollback"]
    if type(rollback) is not dict or not rollback or not all(value is True for value in rollback.values()):
        raise ValueError("rollback gates must remain enabled")
    compatibility = data["compatibility"]
    if type(compatibility) is not dict or not compatibility \
            or any(not isinstance(value, str) or not value for value in compatibility.values()):
        raise ValueError("invalid compatibility contract")
    return data


def validate_static(contract, binding):
    binding = json.loads(Path(binding).read_text(encoding="utf-8"))
    for key in ("account", "region"):
        if binding.get(key) != contract[key]:
            raise ValueError("binding mismatch: " + key)
    if binding.get("managed_node") != contract["managed_node"]:
        raise ValueError("binding mismatch: managed_node")
    coordination = binding.get("coordination", {})
    expected = {"lock": coordination.get("shared_lock"),
                "installation_marker": coordination.get("installation_marker"),
                "journal": coordination.get("journal"),
                "backup_root": coordination.get("backup_root")}
    if expected != contract["coordination"]:
        raise ValueError("binding mismatch: coordination paths")
    return {"schema": contract["schema"], "account": contract["account"],
            "containers": len(contract["identity"]["containers"]),
            "checks": len(contract["startup"]["checks"]), "binding": "consistent"}


def _sandbox_path(root, absolute):
    return Path(root).joinpath(*PurePosixPath(absolute).parts[1:])


def rehearse(root, contract, binding=None):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("invalid rehearsal root")
    if binding is not None:
        validate_static(contract, binding)
    release = contract["release"]
    releases = _sandbox_path(root, release["root"])
    current = _sandbox_path(root, release["current"])
    if not releases.is_dir() or current.is_symlink() is False or not current.is_symlink():
        raise ValueError("current pointer missing")
    target = Path(os.readlink(current))
    if not target.is_absolute():
        raise ValueError("relative release pointer")
    if not target.is_relative_to(releases.resolve()) or target.is_symlink() or not target.is_dir():
        raise ValueError("release pointer escapes custody")
    if os.name == "posix" and (current.lstat().st_uid != os.geteuid()
                              or stat.S_IMODE(releases.stat().st_mode) & 0o022):
        raise ValueError("release custody is not root controlled")
    verified = verify_release(target)
    coordination = contract["coordination"]
    lock = _sandbox_path(root, coordination["lock"])
    marker = _sandbox_path(root, coordination["installation_marker"])
    journal = _sandbox_path(root, coordination["journal"])
    backup = _sandbox_path(root, coordination["backup_root"])
    if lock.is_symlink() or not lock.is_file():
        raise ValueError("shared lock missing")
    if os.name == "posix":
        info = lock.lstat()
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError("unsafe shared lock")
    if marker.exists() or marker.is_symlink():
        raise ValueError("installation in progress")
    if not journal.parent.is_dir() or not backup.is_dir():
        raise ValueError("coordination directories missing")
    return {"schema": contract["schema"], "release": target.name,
            "manifest_files": verified["files"], "pointer_custody": "verified",
            "installation_marker": "absent", "rehearsed": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contract", type=Path, default=CONTRACT)
    parser.add_argument("--binding", type=Path, default=BINDING)
    parser.add_argument("--root", type=Path)
    args = parser.parse_args()
    contract = load_contract(args.contract)
    if args.root is None:
        print(json.dumps(validate_static(contract, args.binding), sort_keys=True))
    else:
        print(json.dumps(rehearse(args.root, contract, args.binding), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
