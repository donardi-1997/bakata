#!/usr/bin/env python3
"""Read-only QA deployment preflight. Never installs or authorizes a release."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import zipfile

from bpr_qa_artifact import inspect, PREFIXES
from bpr_qa_rehearsal import (
    QA_CANDIDATE, QA_CONTAINER, RehearsalError, _assert_qa_host,
    _check_basic_auth_challenge, _run, COMMIT,
)

DB_CONTAINER = "bakata-lightsail-qa-db-1"
APP_ROOT = "/var/www/html"
MU_SOURCE = "infra/bqi-lightsail/mu-plugins"
MAX_STATUS_BYTES = 65536
MAX_STATUS_ENTRIES = 256


def classify_status(raw: bytes) -> dict:
    # Porcelain v1 -z preserves spaces/newlines and represents renames with
    # two paths. Do not return filenames or diff content from the host.
    if len(raw) > MAX_STATUS_BYTES or (raw and not raw.endswith(b"\0")):
        raise ValueError("invalid-status")
    records = raw.split(b"\0")[:-1]
    result = {"first_party": 0, "qa_overlay": 0, "other": 0}
    count = 0
    i = 0
    while i < len(records):
        row = records[i]
        i += 1
        if len(row) < 4 or row[2:3] != b" ":
            raise ValueError("invalid-status-record")
        code = row[:2]
        if any(c not in b" MADRCUT?!" for c in code):
            raise ValueError("invalid-status-code")
        paths = [row[3:]]
        if b"R" in code or b"C" in code:
            if i >= len(records):
                raise ValueError("missing-rename-source")
            paths.append(records[i])
            i += 1
        if any(not p or p.startswith(b"/") or b".." in p.split(b"/") for p in paths):
            raise ValueError("unsafe-status-path")
        count += 1
        if count > MAX_STATUS_ENTRIES:
            raise ValueError("too-many-status-entries")
        if any(p.startswith(tuple(x.encode() for x in PREFIXES)) for p in paths):
            result["first_party"] += 1
        elif any(p.startswith(b"infra/bqi-lightsail/") or
                 p.startswith(b"scripts/bqi-lightsail-") for p in paths):
            result["qa_overlay"] += 1
        else:
            result["other"] += 1
    return {"dirty_entries": count, "categories": result,
            "status_sha256": hashlib.sha256(raw).hexdigest()}


def _mount_index(mounts):
    if not isinstance(mounts, list) or len(mounts) > 32:
        raise ValueError("invalid-mounts")
    index = {}
    for item in mounts:
        if not isinstance(item, dict):
            raise ValueError("invalid-mount")
        destination = item.get("Destination")
        if not isinstance(destination, str) or destination in index:
            raise ValueError("invalid-mount-destination")
        index[destination] = item
    return index


def inspect_layout(wp_mounts, db_mounts):
    wp = _mount_index(wp_mounts)
    db = _mount_index(db_mounts)
    expected = {
        APP_ROOT + "/" + p.rstrip("/"): str(QA_CANDIDATE / p.rstrip("/"))
        for p in PREFIXES
    }
    expected[APP_ROOT + "/wp-content/mu-plugins"] = str(QA_CANDIDATE / MU_SOURCE)
    checks = {}
    for dest, source in expected.items():
        mount = wp.get(dest, {})
        checks[dest.removeprefix(APP_ROOT + "/")] = (
            mount.get("Type") == "bind" and mount.get("Source") == source
            and mount.get("RW") is False)
    volumes = (
        wp.get(APP_ROOT, {}).get("Type") == "volume"
        and wp.get(APP_ROOT, {}).get("RW") is True
        and db.get("/var/lib/mysql", {}).get("Type") == "volume"
        and db.get("/var/lib/mysql", {}).get("RW") is True
        and bool(wp.get(APP_ROOT, {}).get("Name"))
        and bool(db.get("/var/lib/mysql", {}).get("Name"))
        and wp[APP_ROOT]["Name"] != db["/var/lib/mysql"]["Name"]
    )
    unexpected = bool(set(wp) - set(expected) - {APP_ROOT} or
                      set(db) - {"/var/lib/mysql"})
    return {"readonly_binds": checks, "independent_named_volumes": volumes,
            "unexpected_mounts": unexpected}


def decision(status, layout, challenge, artifact):
    blockers = []
    if status["dirty_entries"]:
        blockers.append("candidate-local-changes-require-versioned-preservation")
    if not all(layout["readonly_binds"].values()):
        blockers.append("first-party-or-mu-bind-layout-incomplete")
    if not layout["independent_named_volumes"] or layout["unexpected_mounts"]:
        blockers.append("mount-layout-review-required")
    if challenge != {"status": 401, "basic_auth_challenge": True}:
        blockers.append("qa-basic-auth-not-verified")
    # Even perfect metadata is not proof of an operational backup, compatible
    # runtime, or a reviewed release adapter. No option bypasses this block.
    blockers.extend(("active-backup-and-rollback-not-attested",
                     "qa-install-adapter-not-enabled"))
    return {"schema": "bakata-qa-install-preflight-v1", "decision": "blocked",
            "blockers": blockers, "candidate_status": status,
            "layout": layout, "qa_https": challenge,
            "artifact": artifact, "deployment_authorized": False,
            "deployment_performed": False}


def _status():
    result = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(QA_CANDIDATE),
         "-c", "core.fsmonitor=false", "status", "--porcelain=v1", "-z",
         "--untracked-files=all", "--ignore-submodules=none"],
        check=True, capture_output=True, timeout=20)
    return classify_status(result.stdout)


def _mounts(container):
    return json.loads(_run(["docker", "inspect", "--format",
                            "{{json .Mounts}}", container]))


def run(artifact_path, sha, commit):
    _assert_qa_host()
    artifact = inspect(artifact_path, sha, commit)
    if _run(["docker", "inspect", "--format", "{{.State.Running}}",
             DB_CONTAINER]) != "true":
        raise RehearsalError("qa-db-not-running")
    head = _run(["git", "-C", str(QA_CANDIDATE), "rev-parse", "--verify", "HEAD"])
    if not COMMIT.fullmatch(head):
        raise RehearsalError("invalid-candidate-head")
    status = _status()
    layout = inspect_layout(_mounts(QA_CONTAINER), _mounts(DB_CONTAINER))
    challenge = _check_basic_auth_challenge()
    if (status != _status() or
            head != _run(["git", "-C", str(QA_CANDIDATE), "rev-parse", "HEAD"]) or
            layout != inspect_layout(_mounts(QA_CONTAINER), _mounts(DB_CONTAINER))):
        raise RehearsalError("qa-metadata-changed-during-preflight")
    return {**decision(status, layout, challenge, artifact), "candidate_head": head}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args(argv)
    try:
        report = run(args.artifact, args.sha256, args.commit)
    except (OSError, ValueError, TypeError, RuntimeError,
            subprocess.SubprocessError, zipfile.BadZipFile):
        report = {"schema": "bakata-qa-install-preflight-v1", "decision": "blocked",
                  "blockers": ["preflight-verification-failed"],
                  "deployment_authorized": False, "deployment_performed": False}
    print(json.dumps(report, sort_keys=True))
    # This build cannot approve an install.
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
