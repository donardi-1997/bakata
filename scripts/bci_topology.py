"""Resolve a reviewed Foundation topology from exact-source workflow evidence.

Preparation only: callers must separately authenticate GitHub, establish
main ancestry, and verify the newest run and attempt. This module neither
authorizes a release nor admits a new topology to production verifiers.
"""
import base64
import binascii
from dataclasses import dataclass
import hashlib
import json
import re

WORKFLOW = ".github/workflows/ci.yml"
MANIFEST = "docs/ci/required-step-manifest.json"
V1 = "foundation-six-v1"
V2 = "foundation-eight-v2"
SIX = ("offline_contracts", "backup_restore", "store_runtime",
       "browser_admin", "browser_catalog", "browser_commerce")
EIGHT = ("offline_contracts", "backup_restore", "intelligence_runtime",
         "store_runtime", "browser_admin", "browser_catalog",
         "browser_commerce", "browser_product_account")
LANES = {V1: SIX, V2: EIGHT}
MAX_WORKFLOW_BYTES = 256 * 1024
MAX_MANIFEST_BYTES = 32 * 1024
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
JOB = re.compile(r"  ([A-Za-z0-9_-]+):[ \t]*")
PROPERTY = re.compile(r"    ([A-Za-z0-9_-]+):(?:[ \t]*(.*))?")


@dataclass(frozen=True)
class Topology:
    source_commit: str
    workflow_sha256: str
    version: str
    lanes: tuple[str, ...]

    @property
    def required_jobs(self):
        return frozenset(self.lanes) | {"checks"}

    @property
    def optional_jobs(self):
        return frozenset("serial_" + name for name in self.lanes) | {"serial_control_gate"}


def _source_sha(source):
    if not isinstance(source, str) or not SHA.fullmatch(source):
        raise ValueError("ci-source-sha-invalid")
    return source


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("ci-manifest-duplicate-key")
        result[key] = value
    return result


def _contents(fetch_json, path, source, limit):
    # fetch_json is the trusted caller's fixed-repository authenticated GET.
    # The ref is always the exact immutable source SHA, never main or a tag.
    row = fetch_json(f"contents/{path}?ref={source}")
    if (type(row) is not dict or row.get("type") != "file"
            or row.get("path") != path or row.get("encoding") != "base64"
            or type(row.get("size")) is not int or not 0 < row["size"] <= limit
            or not isinstance(row.get("sha"), str) or not SHA.fullmatch(row["sha"])
            or not isinstance(row.get("content"), str)
            or len(row["content"]) > 2 * limit):
        raise ValueError("ci-source-content-invalid")
    try:
        raw = base64.b64decode(row["content"].replace("\n", ""), validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("ci-source-content-invalid") from None
    # Git blob identity detects corrupt or inconsistent content metadata;
    # it is not a substitute for the caller's authenticated commit lookup.
    blob = hashlib.sha1(f"blob {len(raw)}\0".encode("ascii") + raw,
                       usedforsecurity=False).hexdigest()
    if len(raw) != row["size"] or blob != row["sha"]:
        raise ValueError("ci-source-content-mismatch")
    return raw


def _job_properties(workflow):
    """Accept the repository's narrow reviewed block layout, not arbitrary YAML.

    Reject ambiguous job/property definitions rather than attempting to infer
    a contract from YAML aliases, inline mappings or execution result names.
    Full workflow/actionlint and required-step validation remain separate.
    """
    if "\t" in workflow or "\r" in workflow or "\0" in workflow:
        raise ValueError("ci-workflow-layout-unsupported")
    lines = workflow.splitlines()
    if lines.count("jobs:") != 1:
        raise ValueError("ci-workflow-layout-unsupported")
    jobs = {}
    current = None
    for line in lines[lines.index("jobs:") + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith(" "):
            raise ValueError("ci-workflow-layout-unsupported")
        indentation = len(line) - len(line.lstrip(" "))
        if indentation == 2:
            match = JOB.fullmatch(line)
            if match is None or match[1] in jobs:
                raise ValueError("ci-workflow-job-invalid")
            current = {}
            jobs[match[1]] = current
        elif indentation == 4:
            match = PROPERTY.fullmatch(line)
            if current is None or match is None or match[1] in current:
                raise ValueError("ci-workflow-job-invalid")
            current[match[1]] = match[2] or ""
        elif indentation < 6 or current is None:
            raise ValueError("ci-workflow-layout-unsupported")
    return jobs


def _needs(properties, expected):
    value = properties.get("needs")
    if not isinstance(value, str) or not re.fullmatch(r"\[[A-Za-z0-9_, -]+\]", value):
        raise ValueError("ci-gate-needs-invalid")
    names = [name.strip() for name in value[1:-1].split(",")]
    if len(names) != len(set(names)) or set(names) != set(expected):
        raise ValueError("ci-gate-needs-invalid")


def inspect_source(source, workflow_bytes, manifest_bytes):
    """Inspect exact source bytes. Input is data, never executed or imported."""
    _source_sha(source)
    if (type(workflow_bytes) is not bytes or not 0 < len(workflow_bytes) <= MAX_WORKFLOW_BYTES
            or type(manifest_bytes) is not bytes or not 0 < len(manifest_bytes) <= MAX_MANIFEST_BYTES):
        raise ValueError("ci-source-content-invalid")
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"), object_pairs_hook=_unique)
        workflow = workflow_bytes.decode("utf-8")
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("ci-source-content-invalid") from None
    if type(manifest) is not dict or type(manifest.get("version")) is not int or manifest["version"] != 1:
        raise ValueError("ci-manifest-unsupported")
    digest = manifest.get("ci_workflow_sha256")
    actual = hashlib.sha256(workflow_bytes).hexdigest()
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest) or digest != actual:
        raise ValueError("ci-workflow-digest-mismatch")
    # Legacy manifests without a marker can only select the six-lane layout.
    # V2 requires an explicit reviewed marker and the entire eight-lane graph.
    version = manifest.get("ci_topology", V1)
    if not isinstance(version, str) or version not in LANES:
        raise ValueError("ci-topology-unsupported")
    result = Topology(source, actual, version, LANES[version])
    jobs = _job_properties(workflow)
    if set(jobs) != result.required_jobs | result.optional_jobs:
        raise ValueError("ci-workflow-job-topology-mismatch")
    _needs(jobs["checks"], result.lanes)
    if jobs["checks"].get("if") != "\x24{{ always() }}":
        raise ValueError("ci-gate-condition-invalid")
    _needs(jobs["serial_control_gate"], ("serial_" + name for name in result.lanes))
    for index, name in enumerate(result.lanes):
        if any(key in jobs[name] for key in ("needs", "if", "continue-on-error", "strategy", "name")):
            raise ValueError("ci-parallel-job-conditional")
        previous = "checks" if index == 0 else "serial_" + result.lanes[index - 1]
        _needs(jobs["serial_" + name], (previous,))
    return result


def resolve_source(fetch_json, source):
    """Resolve both tracked files using the same full SHA via the trusted API."""
    _source_sha(source)
    workflow = _contents(fetch_json, WORKFLOW, source, MAX_WORKFLOW_BYTES)
    manifest = _contents(fetch_json, MANIFEST, source, MAX_MANIFEST_BYTES)
    return inspect_source(source, workflow, manifest)
