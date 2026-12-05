#!/usr/bin/env python3
"""Verify the preserved QA overlay against pinned, reviewed Git bytes.

Read-only evidence; not an installer, not a permission to deploy or merge #156.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess

from bpr_qa_rehearsal import QA_CANDIDATE, _assert_qa_host, _git_blob
from bpr_qa_preflight import _status

REFERENCE_COMMIT = "8e1451baef89ef57f3684b802110f6179dc58176"
CANDIDATE_HEAD = "6f4768dbb7b7136e374341c9caf03c71d11a57f8"
BACKUP = Path("/opt/bakata-qa/backups/cd-overlay-6b814c0198e93efd793e")
BACKUP_MANIFEST_SHA256 = "6b814c0198e93efd793e0d7577463360b3447713535adae38ee71644497ba7a8"
MAX_BYTES = 2 * 1024 * 1024
# path, SHA-256 of Git bytes, Git blob identity, whether CRLF is allowed
ROWS = (
    ("infra/bqi-lightsail/compose.yaml",
     "e37b23e9d103ec425135e3ecf319deba158a43af7dae034f2d51462b13826742", "302c1c98b74a5baf4b408c454a2ac43715700df1", True),
    ("infra/bqi-lightsail/mu-plugins/qa-guard.php",
     "0b8cd424b4a678497990a11f0d00fd83b89c91f63517f3cf3e7652e1e0afa09f", "51e6a6bdffeaf6846a67aaad5127a9d48eac1d4b", False),
    ("scripts/bqi-lightsail-validate.py",
     "1ceb8018f0074cc76d5028d4f58a49ee7fbf7f4a1789cd8b40bfad5b6bf5143e", "9bf7465660f8ed66f6fa1fbbeda4cf0fe560b150", True),
    ("infra/bqi-lightsail/mu-plugins/00-qa-cart-remove-batch.php",
     "3016f4d4eaec0bdfa32c2280dde479d0f0c1793c9336e6f107e410a9d95bb792", "7bfb1554e33befd2178f43c4a0331c68eff10dbb", True),
    ("infra/bqi-lightsail/mu-plugins/mp-preference-recovery.php",
     "2b49891a25481daf371e47367c4e10d118dcd735df621a5aae3451cadea4de1b", "7215badae95e8f4063aab118cd70e540de23151b", False),
    ("infra/bqi-lightsail/runtime-manifest.json",
     "56d7151fcdbc348cd367fd28200737f3630170f193763c55794bfe9e2041e5b8", "f22204a9f6fcac85d9813b74e6622342b5d037a4", False),
    ("scripts/bqi-lightsail-compose.sh",
     "614628d3e8eaaedde23a172f0efea5fbab03901275fadaef809ab463fd47b294", "26b387b6ebd5f869f2f65f756725356ee8cdcb10", False),
    ("wp-content/plugins/bakata-core/src/Payments/PreferenceRecovery.php",
     "005f441ee4924cbebb3801ef34314735aeee951af5c1a13b8462d46d38805d5b", "d1511ae47b68ec2fd319a32cc87d55c73e9ccc7d", False),
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def blob(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()


def checked_bytes(root: Path, relative: str) -> bytes:
    root = root.absolute()
    p = root / relative
    if p.resolve(strict=True) != p or not p.is_relative_to(root):
        raise ValueError("unsafe-overlay-path")
    fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        s = os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_size > MAX_BYTES:
            raise ValueError("invalid-overlay-file")
        data = f.read(MAX_BYTES + 1)
        if len(data) != s.st_size:
            raise ValueError("overlay-size-changed")
        return data


def match(data, row, *, allow_normalization):
    _, expected_sha, expected_blob, crlf_allowed = row
    if sha(data) == expected_sha and blob(data) == expected_blob:
        return "exact"
    if allow_normalization and crlf_allowed:
        normalized = data.replace(b"\r\n", b"\n")
        if sha(normalized) == expected_sha and blob(normalized) == expected_blob:
            return "crlf-only"
    raise ValueError("overlay-content-mismatch")


def verify_reference(repo):
    for row in ROWS:
        match(_git_blob(repo, REFERENCE_COMMIT, row[0]), row, allow_normalization=False)
    return {"reference_commit": REFERENCE_COMMIT, "files": len(ROWS),
            "reference_verified": True, "deployment_authorized": False}


def verify_preserved(candidate, backup, *, manifest_sha=BACKUP_MANIFEST_SHA256, rows=ROWS):
    manifest_raw = checked_bytes(backup, "manifest.json")
    if sha(manifest_raw) != manifest_sha:
        raise ValueError("backup-manifest-mismatch")
    manifest = json.loads(manifest_raw)
    if manifest.get("schema") != "bakata-qa-overlay-backup-v1" or manifest.get("head") != CANDIDATE_HEAD:
        raise ValueError("backup-identity-mismatch")
    entries = manifest["files"]
    index = {r["path"]: r for r in entries}
    if len(index) != len(entries) or set(index) != {row[0] for row in rows}:
        raise ValueError("backup-file-set-mismatch")
    counts = {"exact": 0, "crlf-only": 0}
    for row in rows:
        path = row[0]
        original = checked_bytes(candidate, path)
        copy = checked_bytes(backup, "files/" + path)
        entry = index[path]
        if original != copy or sha(copy) != entry["sha256"] or len(copy) != entry["bytes"]:
            raise ValueError("backup-or-source-drift")
        counts[match(original, row, allow_normalization=True)] += 1
    return counts


def verify_qa():
    _assert_qa_host()
    if BACKUP.is_symlink() or BACKUP.stat().st_uid != 0 or BACKUP.stat().st_mode & 0o077:
        raise ValueError("backup-not-private")
    def head():
        return subprocess.check_output(
            ["git", "--no-optional-locks", "-C", str(QA_CANDIDATE), "rev-parse", "HEAD"],
            text=True, timeout=15).strip()
    before = _status()
    if head() != CANDIDATE_HEAD or before["dirty_entries"] != 9 or before["categories"] != {
            "first_party": 1, "qa_overlay": 7, "other": 1}:
        raise ValueError("candidate-status-review-required")
    counts = verify_preserved(QA_CANDIDATE, BACKUP)
    if head() != CANDIDATE_HEAD or before != _status():
        raise ValueError("candidate-metadata-drift")
    return {"reference_commit": REFERENCE_COMMIT, "candidate_head": CANDIDATE_HEAD,
            "backup_verified": True, "counts": counts,
            "status_sha256": before["status_sha256"],
            "deployment_authorized": False, "deployment_performed": False,
            "blockers": ["reference-not-consolidated-in-main",
                         "full-runtime-backup-and-adapter-not-attested"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    ref = commands.add_parser("verify-reference")
    ref.add_argument("--repository-root", type=Path, required=True)
    commands.add_parser("verify-qa")
    args = parser.parse_args(argv)
    try:
        report = (verify_reference(args.repository_root) if args.command == "verify-reference"
                  else verify_qa())
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
        print('{"status":"blocked","reason":"overlay-verification-failed","deployment_authorized":false}')
        return 2
    print(json.dumps({"status":"verified", **report}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
