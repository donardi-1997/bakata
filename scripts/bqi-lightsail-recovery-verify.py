#!/usr/bin/env python3
"""Validate a local recovery package; no credentials, cloud operations, or restore."""
import argparse
import hashlib
import json
import pathlib
import re

REQUIRED = {"database.sql.gz", "wordpress-volume.tar.gz", "runtime.tar.gz", "qa-host-config.tar.gz"}
def require(condition, message):
    if not condition:
        raise ValueError(message)

def verify(root):
    require(root.is_dir() and not root.is_symlink(), "real recovery directory")
    manifest = root / "manifest.json"
    require(manifest.is_file() and not manifest.is_symlink(), "manifest")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    require(data["schema"] == "bakata-qa-recovery-v1", "schema")
    require(data["target"] == "bakata-qa-2gb" and data["environment"] == "staging", "QA target")
    require(re.fullmatch(r"[0-9a-f]{40}", data["base_runtime"]) is not None, "base commit")
    require(re.fullmatch(r"[0-9a-f]{40}", data["guard_blob"]) is not None, "guard blob")
    artifacts = data["artifacts"]
    require(set(artifacts) == REQUIRED, "complete artifact set")
    for name, expected in artifacts.items():
        path = root / name
        require(path.is_file() and not path.is_symlink(), "regular artifact")
        require(type(expected["bytes"]) is int and expected["bytes"] > 0 and path.stat().st_size == expected["bytes"], "artifact size")
        require(re.fullmatch(r"[0-9a-f]{64}", expected["sha256"]) is not None, "digest format")
        with path.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        require(digest == expected["sha256"], "artifact integrity")
    return "INTEGRITY_PASS_ONLY"

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=pathlib.Path)
    print(verify(parser.parse_args().directory))
