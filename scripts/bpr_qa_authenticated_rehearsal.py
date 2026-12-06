#!/usr/bin/env python3
"""Rehearse an authenticated BPR handoff on local disposable Docker only.

This is deliberately not a QA-host adapter. It obtains the exact verified
handoff ZIP through the read-only GitHub API verifier, then passes those bytes
to the isolated local WordPress/MariaDB rehearsal without rebuilding the
candidate release from a checkout.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import zipfile

from bpr_provenance import GitHubApi, ProvenanceError
from bpr_qa_consumer import REPOSITORY, fetch_verified_handoff
from bpr_qa_docker_rehearsal import RehearsalError, rehearse
from bpr_qa_docker_switch import SwitchError


def rehearse_verified_handoff(
    *,
    repository: str,
    repository_root: Path,
    handoff_run_id: int,
    handoff_run_attempt: int,
    previous_commit: str,
    woocommerce_archive: Path,
    api: GitHubApi,
    confirm_local_disposable: bool,
) -> dict:
    """Verify a handoff and rehearse its exact release bytes locally."""
    if confirm_local_disposable is not True:
        raise RehearsalError("explicit-local-disposable-confirmation-required")

    receipt, files, handoff = fetch_verified_handoff(
        repository=repository,
        handoff_run_id=handoff_run_id,
        handoff_run_attempt=handoff_run_attempt,
        api=api,
        repository_root=repository_root,
    )
    candidate_bytes = files["bakata-release.zip"]
    artifact_sha256 = receipt["artifact_sha256"]
    if hashlib.sha256(candidate_bytes).hexdigest() != artifact_sha256:
        raise ProvenanceError("qa-release-digest-mismatch")

    result = rehearse(
        repository_root,
        previous_commit,
        receipt["source_commit"],
        woocommerce_archive,
        candidate_artifact_bytes=candidate_bytes,
        candidate_artifact_sha256=artifact_sha256,
    )
    if result.get("candidate_artifact_sha256") != artifact_sha256:
        raise RehearsalError("rehearsal-candidate-artifact-identity-mismatch")
    result["candidate_artifact_source"] = "authenticated-github-handoff"
    result["verified_handoff"] = {
        **handoff,
        "source_commit": receipt["source_commit"],
        "artifact_sha256": artifact_sha256,
        "manifest_sha256": receipt["manifest_sha256"],
    }
    result["deployment_authorized"] = False
    result["deployment_performed"] = False
    result["active_qa_accessed"] = False
    result["production_accessed"] = False
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository-root", type=Path, default=Path.cwd())
    parser.add_argument("--repository", default=REPOSITORY)
    parser.add_argument("--handoff-run-id", type=int, required=True)
    parser.add_argument("--handoff-run-attempt", type=int, required=True)
    parser.add_argument("--previous-commit", required=True)
    parser.add_argument("--woocommerce-archive", type=Path, required=True)
    parser.add_argument("--api-url", default="https://api.github.com")
    parser.add_argument(
        "--confirm-local-disposable",
        action="store_true",
        help="acknowledge uniquely labelled local Docker fixtures; never QA",
    )
    args = parser.parse_args(argv)
    if not args.confirm_local_disposable:
        print(
            '{"status":"blocked",'
            '"reason":"explicit-local-disposable-confirmation-required",'
            '"deployment_authorized":false,"deployment_performed":false}'
        )
        return 2
    try:
        api = GitHubApi(
            args.repository,
            os.environ.get("GITHUB_TOKEN"),
            args.api_url,
        )
        result = rehearse_verified_handoff(
            repository=args.repository,
            repository_root=args.repository_root,
            handoff_run_id=args.handoff_run_id,
            handoff_run_attempt=args.handoff_run_attempt,
            previous_commit=args.previous_commit,
            woocommerce_archive=args.woocommerce_archive,
            api=api,
            confirm_local_disposable=args.confirm_local_disposable,
        )
    except (
        OSError,
        ProvenanceError,
        RehearsalError,
        SwitchError,
        ValueError,
        RuntimeError,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
    ):
        print(
            '{"status":"blocked",'
            '"reason":"authenticated-local-rehearsal-failed",'
            '"deployment_authorized":false,"deployment_performed":false}'
        )
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
