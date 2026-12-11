"""Offline, read-only evidence contract for the security CI candidate.

Preparation only. This module is deliberately NOT used by release admission.
Callers must separately authenticate the repository, select the newest run,
establish main ancestry, review source and validate artifact provenance.
A successful inspection is not deployment or publication authority.
"""
from dataclasses import dataclass
import hashlib
import json
import re

from bci_topology import (
    EIGHT, MANIFEST, MAX_MANIFEST_BYTES, MAX_WORKFLOW_BYTES, WORKFLOW,
    _contents, _job_properties, _needs, _source_sha, _unique,
)

MARKER = "foundation-eight-security-candidate-v1"
SECURITY_WORKFLOW = ".github/workflows/security-supply-chain.yml"
REPOSITORY = "donardi-1997/bakata"
PREFIX = "Security supply-chain validations / "
SECURITY_LOGICAL = frozenset({
    "inventory", "python", "images", "mariadb-gosu-pilot",
    "python-alpine-compatibility", "consolidated-candidates",
    "mariadb-qa-official-alternative", "wordpress-fpm-alpine-alternative",
    "fpm-store-integration", "derived-wordpress-images",
    "consolidated-derived-candidates", "consolidated-next-candidates",
    "consolidated-release-evidence", "fpm-root-store-restore",
})
MATRIX_JOBS = {"python", "images", "python-alpine-compatibility"}
ALPINE = (
    ("intelligence", "services/intelligence/Dockerfile", "services/intelligence"),
    ("coordinator", "infra/research-aws/coordinator.Dockerfile", "."),
    ("proxy-aws", "infra/research-aws/proxy-aws.Dockerfile", "."),
    ("proxy", "infra/research-aws/proxy.Dockerfile", "."),
    ("live-proxy", "infra/research-aws/live-proxy.Dockerfile", "."),
)
PIN = re.compile(r"[a-z0-9][a-z0-9./_-]*@sha256:[0-9a-f]{64}")


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _digest(raw, expected, maximum):
    require(type(raw) is bytes and 0 < len(raw) <= maximum,
            "security-source-content-invalid")
    observed = hashlib.sha256(raw).hexdigest()
    require(observed == expected, "security-source-digest-mismatch")
    return observed


def _matrix_label(name):
    # Observed GitHub API behavior on run 48795867579: the local
    # generated job name is limited to 100 chars before the caller prefix.
    # Reject all other shapes, rather than prefix/substring matching.
    return name if len(name) <= 100 else name[:97] + "..."


@dataclass(frozen=True)
class CandidateContract:
    source_commit: str
    workflow_sha256: str
    security_workflow_sha256: str
    inventory: tuple[str, ...]

    @property
    def required_jobs(self):
        names = set(SECURITY_LOGICAL - MATRIX_JOBS) | {"security-gate"}
        names.update(f"python ({target})" for target in ("coordinator", "agentcore-pilot"))
        names.update("python-alpine-compatibility (" + ", ".join(row) + ")" for row in ALPINE)
        names.update(f"images (image-{i:02d}, {pin})"
                     for i, pin in enumerate(self.inventory, 1))
        expanded = {PREFIX + _matrix_label(name) for name in names}
        require(len(expanded) == len(names), "security-job-name-collision")
        return frozenset(EIGHT) | {"checks"} | expanded

    @property
    def optional_jobs(self):
        return frozenset("serial_" + name for name in EIGHT) | {"serial_control_gate"}


def inspect_candidate_source(source, workflow, security, manifest):
    _source_sha(source)
    require(type(manifest) is bytes and 0 < len(manifest) <= MAX_MANIFEST_BYTES,
            "security-source-content-invalid")
    try:
        row = json.loads(manifest.decode("utf-8"), object_pairs_hook=_unique)
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("security-source-manifest-invalid") from None
    require(type(row) is dict and type(row.get("version")) is int
            and row["version"] == 1 and row.get("ci_topology") == MARKER,
            "security-source-marker-invalid")
    ci_digest = _digest(workflow, row.get("ci_workflow_sha256"), MAX_WORKFLOW_BYTES)
    security_digest = _digest(security, row.get("security_workflow_sha256"), MAX_WORKFLOW_BYTES)
    pins = row.get("security_inventory")
    require(type(pins) is list and 0 < len(pins) <= 24
            and all(type(pin) is str and PIN.fullmatch(pin) for pin in pins)
            and pins == sorted(set(pins)), "security-source-inventory-invalid")
    result = CandidateContract(source, ci_digest, security_digest, tuple(pins))
    ci = _job_properties(workflow.decode("utf-8"))
    expected = set(EIGHT) | {"checks", "security_validation"} | result.optional_jobs
    require(set(ci) == expected, "security-ci-job-topology-invalid")
    require(ci["security_validation"] == {
        "name": "Security supply-chain validations",
        "uses": "./.github/workflows/security-supply-chain.yml",
        "permissions": "",
    }, "security-ci-call-invalid")
    _needs(ci["checks"], (*EIGHT, "security_validation"))
    require(ci["checks"].get("if") == "${{ always() }}", "security-ci-gate-invalid")
    _needs(ci["serial_control_gate"], ("serial_" + name for name in EIGHT))
    for index, lane in enumerate(EIGHT):
        require(not any(key in ci[lane] for key in ("needs", "if", "continue-on-error", "strategy", "name", "uses")),
                "security-ci-lane-invalid")
        predecessor = "checks" if index == 0 else "serial_" + EIGHT[index - 1]
        _needs(ci["serial_" + lane], (predecessor,))
    sec = _job_properties(security.decode("utf-8"))
    require(set(sec) == SECURITY_LOGICAL | {"security-gate"}, "security-workflow-job-topology-invalid")
    _needs(sec["security-gate"], SECURITY_LOGICAL)
    require(sec["security-gate"].get("if") == "${{ always() && github.event_name != 'schedule' }}"
            and not any(key in sec["security-gate"] for key in ("continue-on-error", "name", "strategy", "uses")),
            "security-workflow-gate-invalid")
    # Force expansion/collision checks even before jobs are fetched.
    require(len(result.required_jobs | result.optional_jobs) <= 100,
            "security-job-inventory-too-large")
    return result


def resolve_candidate_source(fetch_json, source):
    """Read exact-source blobs through an already authenticated repository API."""
    _source_sha(source)
    return inspect_candidate_source(
        source,
        _contents(fetch_json, WORKFLOW, source, MAX_WORKFLOW_BYTES),
        _contents(fetch_json, SECURITY_WORKFLOW, source, MAX_WORKFLOW_BYTES),
        _contents(fetch_json, MANIFEST, source, MAX_MANIFEST_BYTES),
    )


def inspect_completed_attempt(contract, run, payload):
    """Check exact job identities/results; never grant release authority.

    run and payload must come from the authenticated attempt-specific API,
    not logs or untrusted artifacts. Truncated matrix labels are only job
    identifiers; the full image identities come from the reviewed source
    inventory and must also pass the workflow's evidence gate.
    """
    require(type(run) is dict and run.get("head_sha") == contract.source_commit
            and run.get("path") == WORKFLOW and run.get("event") in {"push", "workflow_dispatch", "pull_request"}
            and type(run.get("repository")) is dict
            and run["repository"].get("full_name") == REPOSITORY
            and type(run.get("head_repository")) is dict
            and run["head_repository"].get("full_name") == REPOSITORY
            and type(run.get("id")) is int and run["id"] > 0
            and type(run.get("run_attempt")) is int and run["run_attempt"] > 0
            and run.get("status") == "completed" and run.get("conclusion") == "success",
            "security-run-not-successful")
    jobs = payload.get("jobs") if type(payload) is dict else None
    require(type(jobs) is list and type(payload.get("total_count")) is int
            and payload["total_count"] == len(jobs) and len(jobs) <= 100,
            "security-jobs-incomplete")
    required, optional = contract.required_jobs, contract.optional_jobs
    seen, ids, optional_results = set(), set(), set()
    for job in jobs:
        require(type(job) is dict and type(job.get("name")) is str
                and type(job.get("id")) is int and job["id"] > 0
                and type(job.get("run_id")) is int and job["run_id"] == run["id"]
                and type(job.get("run_attempt")) is int and job["run_attempt"] == run["run_attempt"]
                and job.get("head_sha") == contract.source_commit
                and job.get("status") == "completed",
                "security-job-identity-invalid")
        name = job["name"]
        require(name in required | optional and name not in seen and job["id"] not in ids,
                "security-job-unexpected-or-duplicate")
        seen.add(name)
        ids.add(job["id"])
        if name in required:
            require(job.get("conclusion") == "success", "security-required-job-not-successful")
        else:
            require(job.get("conclusion") in {"skipped", "success"}, "security-serial-job-invalid")
            optional_results.add(job["conclusion"])
    require(seen == required | optional, "security-jobs-incomplete")
    require(len(optional_results) == 1, "security-serial-job-invalid")
    if optional_results == {"success"}:
        require(run["event"] == "workflow_dispatch", "security-serial-job-invalid")
    return {
        "state": "candidate-evidence-complete",
        "release_authorized": False,
        "publication_authorized": False,
        "source_commit": contract.source_commit,
        "run_id": run["id"],
        "run_attempt": run["run_attempt"],
        "workflow_sha256": contract.workflow_sha256,
        "security_workflow_sha256": contract.security_workflow_sha256,
        "required_jobs": len(required),
        "serial_jobs": len(optional),
        "inventory": list(contract.inventory),
    }
