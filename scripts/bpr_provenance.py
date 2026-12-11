#!/usr/bin/env python3
"""Run-bound BPR artifact provenance and automatic GitHub handoff verifier.

This module trusts GitHub's authenticated Actions API and immutable run
artifacts. It does not issue OIDC tokens, attest cryptographically, or deploy.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zipfile
import zlib

from bci_topology import resolve_source
from bpr_qa_artifact import build as build_release_artifact
from bpr_qa_artifact import inspect as inspect_release_artifact

REPOSITORY = "donardi-1997/bakata"
CI_WORKFLOW = ".github/workflows/ci.yml"
PUBLISH_WORKFLOW = ".github/workflows/bpr-release-artifact.yml"
HANDOFF_WORKFLOW = ".github/workflows/bpr-release-handoff.yml"
REQUIRED_CI_JOBS = frozenset({
    "offline_contracts",
    "backup_restore",
    "store_runtime",
    "browser_admin",
    "browser_catalog",
    "browser_commerce",
    "checks",
})

# The currently reviewed six-lane topology. Serial controls are optional
# diagnostics, not substitutes for required parallel jobs. New topologies
# must be explicitly bound to the source commit before admission.
CI_TOPOLOGY = "foundation-six-v1"
OPTIONAL_CI_JOBS = frozenset(
    "serial_" + name for name in REQUIRED_CI_JOBS if name != "checks"
) | {"serial_control_gate"}

PROVENANCE_SCHEMA = "bakata-bpr-run-bound-provenance-v1"
RECEIPT_SCHEMA = "bakata-bpr-handoff-verification-v1"
SHA256 = re.compile(r"\A[0-9a-f]{64}\Z")
COMMIT = re.compile(r"\A[0-9a-f]{40}\Z")
ARTIFACT_NAME = re.compile(
    r"\Abpr-release-([0-9a-f]{40})-([1-9][0-9]*)-([1-9][0-9]*)\Z"
)
MAX_API_BYTES = 8 * 1024 * 1024
MAX_BUNDLE_BYTES = 64 * 1024 * 1024
MAX_RELEASE_BYTES = 20 * 1024 * 1024
MAX_PROVENANCE_BYTES = 64 * 1024


class ProvenanceError(ValueError):
    """Sanitized fail-closed provenance error."""


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ProvenanceError("duplicate-json-key")
        result[key] = value
    return result


def _json_bytes(value) -> bytes:
    return (
        json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        + "\n"
    ).encode("ascii")


def _workflow_path(value) -> str | None:
    if not isinstance(value, str):
        return None
    return value.split("@", 1)[0]


def _positive_int(value) -> bool:
    return type(value) is int and value > 0


def _validate_repo(value: str) -> str:
    if value != REPOSITORY:
        raise ProvenanceError("repository-mismatch")
    return value


class _HttpsRedirectHandler(HTTPRedirectHandler):
    """Keep API credentials on the API origin, never on artifact storage."""

    def redirect_request(self, request, fp, code, msg, headers, new_url):
        if urlparse(new_url).scheme.lower() != "https":
            return None
        redirected = super().redirect_request(
            request, fp, code, msg, headers, new_url
        )
        if redirected is None:
            return None
        if urlparse(request.full_url).netloc != urlparse(new_url).netloc:
            for header in list(redirected.headers):
                if header.lower() == "authorization":
                    redirected.headers.pop(header, None)
            for header in list(redirected.unredirected_hdrs):
                if header.lower() == "authorization":
                    redirected.unredirected_hdrs.pop(header, None)
        return redirected


def _validate_run_identity(run, *, workflow, run_id=None, run_attempt=None):
    if not isinstance(run, dict):
        raise ProvenanceError("workflow-run-invalid")
    repository = run.get("repository")
    if (
        _workflow_path(run.get("path")) != workflow
        or run.get("head_branch") != "main"
        or run.get("status") != "completed"
        or run.get("conclusion") != "success"
        or not _positive_int(run.get("id"))
        or not _positive_int(run.get("run_attempt"))
        or not isinstance(run.get("head_sha"), str)
        or not COMMIT.fullmatch(run["head_sha"])
        or (run_id is not None and run["id"] != run_id)
        or (run_attempt is not None and run["run_attempt"] != run_attempt)
    ):
        raise ProvenanceError("workflow-run-not-authoritative-success")
    if (
        not isinstance(repository, dict)
        or repository.get("full_name") != REPOSITORY
    ):
        raise ProvenanceError("workflow-run-repository-mismatch")
    if workflow == PUBLISH_WORKFLOW and run.get("event") != "workflow_dispatch":
        raise ProvenanceError("publisher-event-invalid")
    if workflow == CI_WORKFLOW and run.get("event") not in {"push", "workflow_dispatch"}:
        raise ProvenanceError("ci-run-event-invalid")
    if workflow == HANDOFF_WORKFLOW and run.get("event") != "workflow_run":
        raise ProvenanceError("handoff-event-invalid")
    return run


def validate_ci_run(runs, jobs_by_run, source_commit: str, *, fetch_source) -> dict:
    """Select newest main CI run for this exact SHA and require every gate."""
    if not COMMIT.fullmatch(source_commit) or not isinstance(runs, list):
        raise ProvenanceError("ci-run-query-invalid")
    candidates = [
        row for row in runs
        if isinstance(row, dict)
        and row.get("head_sha") == source_commit
        and row.get("head_branch") == "main"
        and _workflow_path(row.get("path")) == CI_WORKFLOW
        and row.get("event") in {"push", "workflow_dispatch"}
    ]
    if not candidates:
        raise ProvenanceError("required-ci-run-not-found")
    if any(
        not _positive_int(row.get("run_number"))
        or not _positive_int(row.get("run_attempt"))
        or not _positive_int(row.get("id"))
        for row in candidates
    ):
        raise ProvenanceError("ci-run-query-invalid")
    latest = max(
        candidates,
        key=lambda row: (row["run_number"], row["run_attempt"]),
    )
    _validate_run_identity(latest, workflow=CI_WORKFLOW)
    try:
        topology = resolve_source(fetch_source, source_commit)
    except ValueError:
        raise ProvenanceError("ci-source-topology-unverified") from None
    jobs = jobs_by_run(latest["id"], latest["run_attempt"])
    if not isinstance(jobs, list):
        raise ProvenanceError("ci-jobs-query-invalid")
    by_name = {}
    for job in jobs:
        if not isinstance(job, dict) or not isinstance(job.get("name"), str):
            raise ProvenanceError("ci-jobs-query-invalid")
        name = job["name"]
        if name not in topology.required_jobs and name not in topology.optional_jobs:
            raise ProvenanceError("ci-job-topology-unsupported")
        if name in by_name:
            raise ProvenanceError("required-ci-job-not-successful")
        by_name[name] = [job]
    for required in topology.required_jobs:
        rows = by_name.get(required, [])
        if len(rows) != 1 or rows[0].get("status") != "completed" or rows[0].get(
            "conclusion"
        ) != "success":
            raise ProvenanceError("required-ci-job-not-successful")
    return {
        "workflow": CI_WORKFLOW,
        "run_id": latest["id"],
        "run_attempt": latest["run_attempt"],
        "source_commit": source_commit,
    }


def is_main_ancestor(repository_root: Path, commit: str) -> bool:
    if not COMMIT.fullmatch(commit):
        return False
    try:
        result = subprocess.run(
            [
                "git", "-C", str(repository_root), "merge-base", "--is-ancestor",
                commit, "origin/main",
            ],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def checkout_head(repository_root: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(repository_root), "rev-parse", "--verify", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            encoding="ascii",
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    value = result.stdout.strip()
    return value if COMMIT.fullmatch(value) else None


class GitHubApi:
    """Small authenticated read-only GitHub API client with bounded responses."""

    def __init__(self, repository: str, token: str, api_url: str):
        _validate_repo(repository)
        if not isinstance(token, str) or not token:
            raise ProvenanceError("github-api-token-missing")
        try:
            parsed_api_url = urlparse(api_url)
            api_port = parsed_api_url.port
        except (TypeError, ValueError):
            raise ProvenanceError("github-api-url-invalid") from None
        if (
            parsed_api_url.scheme.lower() != "https"
            or parsed_api_url.hostname != "api.github.com"
            or api_port not in (None, 443)
            or parsed_api_url.username is not None
            or parsed_api_url.password is not None
            or parsed_api_url.path not in ("", "/")
            or parsed_api_url.query
            or parsed_api_url.fragment
        ):
            raise ProvenanceError("github-api-url-invalid")
        self.repository = repository
        self.token = token
        self.api_url = api_url.rstrip("/") + "/"
        self.base = f"repos/{quote(repository, safe='/')}/"
        self.opener = build_opener(_HttpsRedirectHandler())

    def _read(self, endpoint: str, *, limit: int):
        url = urljoin(self.api_url, self.base + endpoint.lstrip("/"))
        request = Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": "Bearer " + self.token,
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "bakata-bpr-handoff",
            },
        )
        try:
            with self.opener.open(request, timeout=30) as response:
                data = response.read(limit + 1)
        except (HTTPError, URLError, OSError):
            raise ProvenanceError("github-api-request-failed") from None
        if len(data) > limit:
            raise ProvenanceError("github-api-response-too-large")
        return data

    def json(self, endpoint: str):
        try:
            return json.loads(
                self._read(endpoint, limit=MAX_API_BYTES).decode("utf-8"),
                object_pairs_hook=_unique_pairs,
            )
        except ProvenanceError:
            raise
        except (UnicodeError, json.JSONDecodeError, TypeError):
            raise ProvenanceError("github-api-response-invalid") from None

    def pages(self, endpoint: str, key: str):
        rows = []
        for page in range(1, 11):
            separator = "&" if "?" in endpoint else "?"
            payload = self.json(
                f"{endpoint}{separator}per_page=100&page={page}"
            )
            batch = payload.get(key) if isinstance(payload, dict) else None
            if not isinstance(batch, list):
                raise ProvenanceError("github-api-list-invalid")
            rows.extend(batch)
            if len(batch) < 100:
                return rows
        raise ProvenanceError("github-api-pagination-limit")

    def download(self, endpoint: str) -> bytes:
        data = self._read(endpoint, limit=MAX_BUNDLE_BYTES)
        if not data:
            raise ProvenanceError("github-artifact-download-empty")
        return data


def _validate_provenance(provenance):
    if not isinstance(provenance, dict) or set(provenance) != {
        "schema", "repository", "builder", "ci", "source_commit", "artifact",
    }:
        raise ProvenanceError("provenance-schema-invalid")
    builder = provenance["builder"]
    ci = provenance["ci"]
    artifact = provenance["artifact"]
    if (
        provenance.get("schema") != PROVENANCE_SCHEMA
        or provenance.get("repository") != REPOSITORY
        or not isinstance(provenance.get("source_commit"), str)
        or not COMMIT.fullmatch(provenance["source_commit"])
        or not isinstance(builder, dict)
        or set(builder) != {"workflow", "run_id", "run_attempt", "commit"}
        or builder.get("workflow") != PUBLISH_WORKFLOW
        or not _positive_int(builder.get("run_id"))
        or not _positive_int(builder.get("run_attempt"))
        or not isinstance(builder.get("commit"), str)
        or not COMMIT.fullmatch(builder["commit"])
        or not isinstance(ci, dict)
        or set(ci) != {"workflow", "run_id", "run_attempt", "source_commit"}
        or ci.get("workflow") != CI_WORKFLOW
        or not _positive_int(ci.get("run_id"))
        or not _positive_int(ci.get("run_attempt"))
        or ci.get("source_commit") != provenance["source_commit"]
        or not isinstance(artifact, dict)
        or set(artifact) != {
            "name", "sha256", "manifest_sha256", "file_count", "scope",
        }
        or artifact.get("name") != "bakata-release.zip"
        or not isinstance(artifact.get("sha256"), str)
        or not SHA256.fullmatch(artifact["sha256"])
        or not isinstance(artifact.get("manifest_sha256"), str)
        or not SHA256.fullmatch(artifact["manifest_sha256"])
        or type(artifact.get("file_count")) is not int
        or artifact["file_count"] < 1
        or artifact.get("scope") != "first-party-wordpress-code-only"
    ):
        raise ProvenanceError("provenance-claims-invalid")
    return provenance


def _read_handoff_bundle(raw: bytes) -> dict[str, bytes]:
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BUNDLE_BYTES:
        raise ProvenanceError("github-artifact-size-invalid")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            infos = archive.infolist()
            names = [item.filename for item in infos]
            if (
                len(infos) != 2
                or len(names) != len(set(names))
                or set(names) != {"bakata-release.zip", "provenance.json"}
            ):
                raise ProvenanceError("github-artifact-members-invalid")
            result = {}
            total = 0
            for info in infos:
                path = PurePosixPath(info.filename)
                mode = info.external_attr >> 16
                limit = (
                    MAX_RELEASE_BYTES
                    if info.filename == "bakata-release.zip"
                    else MAX_PROVENANCE_BYTES
                )
                if (
                    info.is_dir()
                    or path.is_absolute()
                    or "\\" in info.filename
                    or info.orig_filename != info.filename
                    or any(part in {"", ".", ".."} for part in path.parts)
                    or (mode and not stat.S_ISREG(mode))
                    or info.flag_bits & 1
                    or info.file_size < 1
                    or info.file_size > limit
                ):
                    raise ProvenanceError("github-artifact-member-unsafe")
                total += info.file_size
                if total > MAX_RELEASE_BYTES + MAX_PROVENANCE_BYTES:
                    raise ProvenanceError("github-artifact-content-too-large")
                result[info.filename] = archive.read(info)
            return result
    except ProvenanceError:
        raise
    except (
        OSError,
        EOFError,
        NotImplementedError,
        RuntimeError,
        zipfile.BadZipFile,
        zlib.error,
    ):
        raise ProvenanceError("github-artifact-archive-invalid") from None


def _validate_release_run(run, artifacts, *, run_id, run_attempt):
    _validate_run_identity(
        run, workflow=PUBLISH_WORKFLOW, run_id=run_id, run_attempt=run_attempt
    )
    if not isinstance(artifacts, list):
        raise ProvenanceError("github-artifact-list-invalid")
    candidates = []
    for artifact in artifacts:
        if not isinstance(artifact, dict):
            raise ProvenanceError("github-artifact-list-invalid")
        match = ARTIFACT_NAME.fullmatch(artifact.get("name", ""))
        if match and int(match.group(2)) == run_id and int(match.group(3)) == run_attempt:
            candidates.append((artifact, match.group(1)))
    if len(candidates) != 1:
        raise ProvenanceError("github-artifact-not-unique")
    artifact, source_commit = candidates[0]
    if (
        artifact.get("expired") is not False
        or not _positive_int(artifact.get("id"))
        or type(artifact.get("size_in_bytes")) is not int
        or not 0 < artifact["size_in_bytes"] <= MAX_BUNDLE_BYTES
    ):
        raise ProvenanceError("github-artifact-unavailable")
    workflow_run = artifact.get("workflow_run")
    if (
        not isinstance(workflow_run, dict)
        or workflow_run.get("id") != run_id
    ):
        raise ProvenanceError("github-artifact-run-mismatch")
    return artifact, source_commit


def verify_bundle(
    raw: bytes,
    *,
    repository: str,
    builder_run: dict,
    remote_artifact: dict,
    run_id: int,
    run_attempt: int,
    ci_runs: list,
    jobs_by_run,
    source_is_main_ancestor: bool,
    fetch_source,
) -> tuple[dict, dict[str, bytes]]:
    """Verify the run-bound artifact and its exact source CI evidence."""
    _validate_repo(repository)
    remote_artifacts, _source_from_name = _validate_release_run(
        builder_run, [remote_artifact], run_id=run_id, run_attempt=run_attempt
    )
    if not source_is_main_ancestor:
        raise ProvenanceError("source-commit-not-on-main")
    bundle = _read_handoff_bundle(raw)
    try:
        provenance = json.loads(
            bundle["provenance.json"].decode("utf-8"),
            object_pairs_hook=_unique_pairs,
        )
    except (UnicodeError, json.JSONDecodeError, TypeError):
        raise ProvenanceError("provenance-json-invalid") from None
    _validate_provenance(provenance)
    builder = provenance["builder"]
    if (
        provenance["repository"] != repository
        or builder["run_id"] != run_id
        or builder["run_attempt"] != run_attempt
        or builder["commit"] != builder_run.get("head_sha")
        or provenance["source_commit"] != _source_from_name
        or remote_artifacts["name"]
        != f"bpr-release-{provenance['source_commit']}-{run_id}-{run_attempt}"
    ):
        raise ProvenanceError("provenance-run-binding-mismatch")

    ci = validate_ci_run(
        ci_runs, jobs_by_run, provenance["source_commit"], fetch_source=fetch_source
    )
    if (
        ci["run_id"] != provenance["ci"]["run_id"]
        or ci["run_attempt"] != provenance["ci"]["run_attempt"]
    ):
        raise ProvenanceError("provenance-ci-run-mismatch")

    release_bytes = bundle["bakata-release.zip"]
    artifact_sha = hashlib.sha256(release_bytes).hexdigest()
    if artifact_sha != provenance["artifact"]["sha256"]:
        raise ProvenanceError("release-artifact-digest-mismatch")
    outer_artifact_sha = hashlib.sha256(raw).hexdigest()
    remote_digest = remote_artifacts.get("digest")
    if remote_digest is not None and remote_digest not in {
        outer_artifact_sha,
        "sha256:" + outer_artifact_sha,
    }:
        raise ProvenanceError("github-artifact-digest-mismatch")
    with tempfile.TemporaryDirectory(prefix="bpr-verify-") as temporary:
        path = Path(temporary) / "bakata-release.zip"
        path.write_bytes(release_bytes)
        try:
            release_report = inspect_release_artifact(
                path, artifact_sha, provenance["source_commit"]
            )
        except (
            OSError,
            ValueError,
            EOFError,
            NotImplementedError,
            RuntimeError,
            zipfile.BadZipFile,
            zlib.error,
        ):
            raise ProvenanceError("release-artifact-content-invalid") from None
    if (
        release_report["manifest_sha256"]
        != provenance["artifact"]["manifest_sha256"]
        or release_report["files"] != provenance["artifact"]["file_count"]
        or release_report["scope"] != provenance["artifact"]["scope"]
    ):
        raise ProvenanceError("release-manifest-binding-mismatch")
    receipt = {
        "schema": RECEIPT_SCHEMA,
        "decision": "verified",
        "repository": repository,
        "source_commit": provenance["source_commit"],
        "artifact_sha256": artifact_sha,
        "manifest_sha256": release_report["manifest_sha256"],
        "file_count": release_report["files"],
        "builder_run_id": run_id,
        "builder_run_attempt": run_attempt,
        "builder_commit": builder_run["head_sha"],
        "ci_run_id": ci["run_id"],
        "ci_run_attempt": ci["run_attempt"],
        "github_artifact_id": remote_artifacts["id"],
        "github_artifact_name": remote_artifacts["name"],
        "github_artifact_sha256": outer_artifact_sha,
        "deployment_authorized": False,
        "deployment_performed": False,
    }
    return receipt, bundle


def _write_exclusive(path: Path, content: bytes, mode=0o600):
    descriptor = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        mode,
    )
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


def _empty_output_dir(path: Path):
    if path.is_symlink() or not path.is_dir() or any(path.iterdir()):
        raise ProvenanceError("unsafe-output-directory")


def publish(
    *,
    repository_root: Path,
    repository: str,
    source_commit: str,
    builder_run_id: int,
    builder_run_attempt: int,
    builder_commit: str,
    api: GitHubApi,
    output_dir: Path,
) -> dict:
    _validate_repo(repository)
    if (
        not COMMIT.fullmatch(source_commit)
        or not COMMIT.fullmatch(builder_commit)
        or checkout_head(repository_root) != builder_commit
        or not _positive_int(builder_run_id)
        or not _positive_int(builder_run_attempt)
        or not is_main_ancestor(repository_root, source_commit)
    ):
        raise ProvenanceError("source-or-builder-identity-invalid")
    _empty_output_dir(output_dir)
    runs = api.pages(
        f"actions/runs?head_sha={quote(source_commit, safe='')}", "workflow_runs"
    )
    ci = validate_ci_run(
        runs,
        lambda run_id, attempt: api.pages(
            f"actions/runs/{run_id}/attempts/{attempt}/jobs", "jobs"
        ),
        source_commit, fetch_source=api.json,
    )
    artifact_path = output_dir / "bakata-release.zip"
    release_report = build_release_artifact(
        repository_root, artifact_path, source_commit
    )
    artifact_name = (
        f"bpr-release-{source_commit}-{builder_run_id}-{builder_run_attempt}"
    )
    provenance = {
        "schema": PROVENANCE_SCHEMA,
        "repository": repository,
        "builder": {
            "workflow": PUBLISH_WORKFLOW,
            "run_id": builder_run_id,
            "run_attempt": builder_run_attempt,
            "commit": builder_commit,
        },
        "ci": ci,
        "source_commit": source_commit,
        "artifact": {
            "name": "bakata-release.zip",
            "sha256": release_report["artifact_sha256"],
            "manifest_sha256": release_report["manifest_sha256"],
            "file_count": release_report["files"],
            "scope": release_report["scope"],
        },
    }
    _write_exclusive(output_dir / "provenance.json", _json_bytes(provenance))
    return {
        "decision": "published",
        "artifact_name": artifact_name,
        "source_commit": source_commit,
        "artifact_sha256": release_report["artifact_sha256"],
        "manifest_sha256": release_report["manifest_sha256"],
        "ci_run_id": ci["run_id"],
        "ci_run_attempt": ci["run_attempt"],
        "builder_run_id": builder_run_id,
        "builder_run_attempt": builder_run_attempt,
        "deployment_authorized": False,
        "deployment_performed": False,
    }


def verify_from_api(
    *,
    repository: str,
    run_id: int,
    run_attempt: int,
    verifier_run_id: int,
    verifier_run_attempt: int,
    verifier_commit: str,
    api: GitHubApi,
    output_dir: Path,
    repository_root: Path,
) -> dict:
    _validate_repo(repository)
    if (
        not _positive_int(run_id)
        or not _positive_int(run_attempt)
        or not _positive_int(verifier_run_id)
        or not _positive_int(verifier_run_attempt)
        or not COMMIT.fullmatch(verifier_commit)
        or checkout_head(repository_root) != verifier_commit
        or not is_main_ancestor(repository_root, verifier_commit)
    ):
        raise ProvenanceError("workflow-run-reference-invalid")
    _empty_output_dir(output_dir)
    run = api.json(f"actions/runs/{run_id}")
    _validate_run_identity(
        run, workflow=PUBLISH_WORKFLOW, run_id=run_id, run_attempt=run_attempt
    )
    if not is_main_ancestor(repository_root, run["head_sha"]):
        raise ProvenanceError("publisher-commit-not-on-main")
    jobs = api.pages(
        f"actions/runs/{run_id}/attempts/{run_attempt}/jobs", "jobs"
    )
    build_jobs = [job for job in jobs if isinstance(job, dict) and job.get("name") == "publish"]
    if (
        len(build_jobs) != 1
        or build_jobs[0].get("status") != "completed"
        or build_jobs[0].get("conclusion") != "success"
    ):
        raise ProvenanceError("publisher-job-not-successful")
    artifacts = api.pages(f"actions/runs/{run_id}/artifacts", "artifacts")
    candidates = []
    for item in artifacts:
        if not isinstance(item, dict):
            raise ProvenanceError("github-artifact-list-invalid")
        name_match = ARTIFACT_NAME.fullmatch(item.get("name", ""))
        if name_match and int(name_match.group(2)) == run_id and int(
            name_match.group(3)
        ) == run_attempt:
            candidates.append(item)
    if len(candidates) != 1:
        raise ProvenanceError("github-artifact-not-unique")
    artifact = candidates[0]
    _validate_release_run(
        run, [artifact], run_id=run_id, run_attempt=run_attempt
    )
    raw = api.download(f"actions/artifacts/{artifact['id']}/zip")
    if len(raw) != artifact["size_in_bytes"]:
        raise ProvenanceError("github-artifact-size-mismatch")
    # Provenance supplies the SHA, but lineage is independently checked against
    # the current main ref in the trusted verifier checkout.
    bundle = _read_handoff_bundle(raw)
    try:
        provenance = json.loads(
            bundle["provenance.json"].decode("utf-8"),
            object_pairs_hook=_unique_pairs,
        )
    except (UnicodeError, json.JSONDecodeError, TypeError):
        raise ProvenanceError("provenance-json-invalid") from None
    _validate_provenance(provenance)
    source_commit = provenance["source_commit"]
    source_is_main = is_main_ancestor(repository_root, source_commit)
    ci_runs = api.pages(
        f"actions/runs?head_sha={quote(source_commit, safe='')}", "workflow_runs"
    )
    # Fetch jobs lazily only after the CI selector identifies its latest run.
    receipt, verified_bundle = verify_bundle(
        raw,
        repository=repository,
        builder_run=run,
        remote_artifact=artifact,
        run_id=run_id,
        run_attempt=run_attempt,
        ci_runs=ci_runs,
        jobs_by_run=lambda selected_id, attempt: api.pages(
            f"actions/runs/{selected_id}/attempts/{attempt}/jobs",
            "jobs"
        ),
        source_is_main_ancestor=source_is_main,
        fetch_source=api.json,
    )
    receipt["verifier"] = {
        "workflow": HANDOFF_WORKFLOW,
        "run_id": verifier_run_id,
        "run_attempt": verifier_run_attempt,
        "commit": verifier_commit,
    }
    _write_exclusive(
        output_dir / "bakata-release.zip", verified_bundle["bakata-release.zip"], 0o400
    )
    _write_exclusive(
        output_dir / "provenance.json", verified_bundle["provenance.json"]
    )
    _write_exclusive(output_dir / "verification-receipt.json", _json_bytes(receipt))
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    publish_parser = commands.add_parser("publish")
    publish_parser.add_argument("--repository-root", type=Path, default=Path.cwd())
    publish_parser.add_argument("--repository", required=True)
    publish_parser.add_argument("--source-commit", required=True)
    publish_parser.add_argument("--builder-run-id", type=int, required=True)
    publish_parser.add_argument("--builder-run-attempt", type=int, required=True)
    publish_parser.add_argument("--builder-commit", required=True)
    publish_parser.add_argument("--api-url", required=True)
    publish_parser.add_argument("--output-dir", type=Path, required=True)
    verify_parser = commands.add_parser("verify")
    verify_parser.add_argument("--repository-root", type=Path, default=Path.cwd())
    verify_parser.add_argument("--repository", required=True)
    verify_parser.add_argument("--run-id", type=int, required=True)
    verify_parser.add_argument("--run-attempt", type=int, required=True)
    verify_parser.add_argument("--verifier-run-id", type=int, required=True)
    verify_parser.add_argument("--verifier-run-attempt", type=int, required=True)
    verify_parser.add_argument("--verifier-commit", required=True)
    verify_parser.add_argument("--api-url", required=True)
    verify_parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN")
    try:
        api = GitHubApi(args.repository, token, args.api_url)
        if args.command == "publish":
            result = publish(
                repository_root=args.repository_root,
                repository=args.repository,
                source_commit=args.source_commit,
                builder_run_id=args.builder_run_id,
                builder_run_attempt=args.builder_run_attempt,
                builder_commit=args.builder_commit,
                api=api,
                output_dir=args.output_dir,
            )
        else:
            result = verify_from_api(
                repository=args.repository,
                run_id=args.run_id,
                run_attempt=args.run_attempt,
                verifier_run_id=args.verifier_run_id,
                verifier_run_attempt=args.verifier_run_attempt,
                verifier_commit=args.verifier_commit,
                api=api,
                output_dir=args.output_dir,
                repository_root=args.repository_root,
            )
    except (
        OSError, ProvenanceError, RuntimeError, subprocess.SubprocessError,
        zipfile.BadZipFile,
    ):
        print('{"decision":"blocked","reason":"bpr-provenance-or-handoff-failed"}')
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
