#!/usr/bin/env python3
"""Fixed package entrypoint; preserves the deployed wrapper's Python target.

Package layout mirrors repository paths beneath /usr/local/lib/bakata.
No installer and no activation authority.
"""
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "scripts"))

from bakata_prod_release_executor import main  # noqa: E402
from bakata_prod_runtime_adapter import RuntimeAdapter  # noqa: E402

POLICY = Path("/etc/bakata/migration-policy.json")
POLICIES = ("no-data-change", "backward-compatible")


def release_policy(release):
    """Policy must be root-pinned to this exact release digest, never assumed."""
    path = POLICY
    if path.is_symlink():
        raise ValueError("migration-policy-custody")
    parent = path.parent
    info = path.lstat()
    if parent.is_symlink() or not parent.is_dir():
        raise ValueError("migration-policy-custody")
    owner = getattr(os, "geteuid", lambda: 0)()
    if os.name == "posix":
        parent_info = parent.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)
                or parent_info.st_uid != owner or parent_info.st_mode & 0o022):
            raise ValueError("migration-policy-custody")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as stream:
        current = os.fstat(stream.fileno())
        if (current.st_ino, current.st_dev, current.st_size) != (
                info.st_ino, info.st_dev, info.st_size):
            raise ValueError("migration-policy-changed")
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("migration-policy-too-large")
    data = json.loads(raw)
    digest = hashlib.sha256((Path(release) / "runtime-manifest.json").read_bytes()).hexdigest()
    if (type(data) is not dict or data.get("schema") != "bakata-migration-policy-v1"
            or data.get("release_digest") != digest or data.get("policy") not in POLICIES
            or not isinstance(data.get("evidence"), str) or not data["evidence"].strip()):
        raise ValueError("migration-policy-unverified")
    return data["policy"]


def entrypoint(argv=None, *, runtime_apply=None, migration_policy=None, smoke=None):
    """The deployed callable; injection exists only for isolated sandbox proofs."""
    if runtime_apply is not None:
        return main(argv, runtime_apply=runtime_apply,
                    migration_policy=migration_policy or release_policy, smoke=smoke)
    adapter = RuntimeAdapter()

    def preflight():
        # Run under the outer operations lock, before journal/pointer mutation.
        # Keep the observed C1 fences when converging on the packaged import root.
        from bakata_c1_descriptor import require_boot_clear
        require_boot_clear()
        if os.path.lexists("/var/lib/bakata-c1-swap/access-fence"):
            raise ValueError("c1-access-fence-present")
        # The legacy adapter must still refuse an active commerce topology.
        adapter.release_preflight()

    return main(argv, runtime_apply=adapter.apply,
                runtime_preflight=preflight,
                migration_policy=migration_policy or release_policy, smoke=smoke)


if __name__ == "__main__":
    raise SystemExit(entrypoint())
