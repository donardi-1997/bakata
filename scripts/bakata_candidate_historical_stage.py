#!/usr/bin/env python3
"""Stage the historical release on the isolated candidate; never activate it."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

SOURCE = "ee6bccce3425ece18f3a9e4f3415e0e05377e47c"
TOOLS_COMMIT = "42716889ece304ba941bed962f0c29741ef2ef17"
ARTIFACT_SHA = "e7361c65693ba9567e7e0c6c729d8b52b81f3fa0d5c584c540369be74067b5af"
TOOL_HASHES = {
    "bpr_qa_artifact.py": "4477dae363f65e8050740375bc5ce109ecfc06fb596c2678d0f43c0e4e8f012a",
    "bpr_qa_rehearsal.py": "34cd8c435722e52b86d28e2cf271fc528946e00e2cf74bf078790d75abe0feda",
    "bakata_release_mounts.py": "0f1d785fa2971ca73f6d4c211ea3bc4671d030d0439c963e2b8a39f9a1a393c7",
}
BASE = Path("/var/lib/bakata/restore-staging")
REPO = BASE / "historical-source-ee6bccce"
TOOLS = BASE / "historical-tools-42716889"
STAGE = BASE / "bakata-release-stage-ee6bccce"
RELEASES = Path("/srv/bakata/releases")


def run(*args, timeout=300):
    return subprocess.run(args, check=True, capture_output=True, timeout=timeout).stdout


def main():
    result = {"schema": "bakata-candidate-historical-stage-v1", "commit": SOURCE,
              "artifact_sha256": ARTIFACT_SHA, "activated": False}
    try:
        if (os.geteuid() != 0
                or Path("/proc/sys/kernel/hostname").read_text().strip() != "ip-172-26-0-229"
                or not BASE.is_dir() or BASE.is_symlink()
                or not RELEASES.is_dir() or RELEASES.is_symlink()):
            raise ValueError("candidate-or-staging-preflight")
        if any(p.is_symlink() for p in (REPO, TOOLS, STAGE)) or STAGE.exists():
            raise ValueError("unsafe-existing-staging")
        if REPO.exists():
            if (not REPO.is_dir() or (REPO.stat().st_mode & 0o777) != 0o700
                    or run("git", "-C", str(REPO), "remote", "get-url", "origin").strip()
                    != b"https://github.com/donardi-1997/bakata.git"):
                raise ValueError("source-recovery-mismatch")
        else:
            REPO.mkdir(mode=0o700)
            run("git", "-C", str(REPO), "init", "-q")
            run("git", "-C", str(REPO), "remote", "add", "origin",
                "https://github.com/donardi-1997/bakata.git")
            run("git", "-C", str(REPO), "fetch", "-q", "--depth=1", "origin", SOURCE, timeout=600)
            run("git", "-C", str(REPO), "fetch", "-q", "--depth=1", "origin", TOOLS_COMMIT, timeout=600)
        for commit in (SOURCE, TOOLS_COMMIT):
            if run("git", "-C", str(REPO), "rev-parse", commit + "^{commit}").strip() != commit.encode():
                raise ValueError("git-object-identity-drift")
        if TOOLS.exists():
            if not TOOLS.is_dir() or list(TOOLS.iterdir()) or (TOOLS.stat().st_mode & 0o777) != 0o700:
                raise ValueError("tool-recovery-mismatch")
        else:
            TOOLS.mkdir(mode=0o700)
        for name, expected in TOOL_HASHES.items():
            content = run("git", "-C", str(REPO), "show", TOOLS_COMMIT + ":scripts/" + name)
            if hashlib.sha256(content).hexdigest() != expected:
                raise ValueError("release-tool-digest-drift")
            (TOOLS / name).write_bytes(content)
        sys.path.insert(0, str(TOOLS))
        from bpr_qa_artifact import build, inspect  # noqa: PLC0415
        from bakata_release_mounts import stage, _verify_tree  # noqa: PLC0415

        artifact = BASE / ("bpr-" + SOURCE + ".zip")
        report = build(REPO, artifact, SOURCE)
        if report["artifact_sha256"] != ARTIFACT_SHA:
            raise ValueError("historical-artifact-digest-drift")
        STAGE.mkdir(mode=0o700)
        staged = stage(STAGE, artifact, ARTIFACT_SHA, SOURCE)
        relative = SOURCE + "-" + ARTIFACT_SHA
        target = RELEASES / relative
        if target.exists() or target.is_symlink():
            raise ValueError("release-already-exists")
        from bpr_qa_artifact import read_verified, canonical  # noqa: PLC0415
        _, files = read_verified(artifact, ARTIFACT_SHA, SOURCE)
        payload = dict(files, **{"stage-receipt.json": canonical(staged)})
        _verify_tree(STAGE / relative, payload)
        (STAGE / relative).rename(target)
        fd = os.open(RELEASES, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        _verify_tree(target, payload)
        result.update(status="prepared", release_dir=str(target),
                      file_count=report["files"], verified_after_publish=True)
        return 0
    except Exception as exc:
        result.update(status="blocked", error_class=type(exc).__name__)
        return 2
    finally:
        print(json.dumps(result, sort_keys=True), flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
