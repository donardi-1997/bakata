#!/usr/bin/env python3
"""Fixed package entrypoint; preserves the deployed wrapper's Python target.

Package layout mirrors repository paths beneath /usr/local/lib/bakata.
No installer and no activation authority.
"""
import hashlib
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "scripts"))

from bakata_prod_release_executor import main  # noqa: E402
from bakata_prod_runtime_adapter import RuntimeAdapter  # noqa: E402

POLICY = Path("/etc/bakata/migration-policy.json")
POLICIES = ("no-data-change", "backward-compatible")


def release_policy(release):
    """Policy must be root-pinned to this exact release digest, never assumed."""
    data = json.loads(POLICY.read_text(encoding="utf-8"))
    digest = hashlib.sha256((Path(release) / "runtime-manifest.json").read_bytes()).hexdigest()
    if (type(data) is not dict or data.get("schema") != "bakata-migration-policy-v1"
            or data.get("release_digest") != digest or data.get("policy") not in POLICIES
            or not isinstance(data.get("evidence"), str) or not data["evidence"].strip()):
        raise ValueError("migration-policy-unverified")
    return data["policy"]


if __name__ == "__main__":
    raise SystemExit(main(runtime_apply=RuntimeAdapter().apply,
                          migration_policy=release_policy))
