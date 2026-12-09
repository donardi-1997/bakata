"""Read-only admission of the catalog census artifact, never extract or install."""
import hashlib
import io
import json
import re
import stat
import subprocess
import zipfile
import zlib

from bpr_provenance import (REPOSITORY, CI_WORKFLOW, COMMIT, ProvenanceError,
                            validate_ci_run, _validate_run_identity, _positive_int,
                            _unique_pairs, is_main_ancestor)

MAX_INNER = 8 * 1024 * 1024
MAX_RECEIPT = 4096
MAX_OUTER = MAX_INNER + 65536
REPO_ID = 1472601840
SHA256 = re.compile(r"[0-9a-f]{64}")


def verify_package(raw, source, digest):
    # Trusted verifier must be present on reviewed main. Never import code
    # from the artifact. Until #289 merges, fail closed.
    try:
        from research_census_release_package import verify
    except ImportError:
        raise ProvenanceError("census-package-verifier-not-on-main") from None
    try:
        return verify(raw, source, digest)
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError,
            zipfile.BadZipFile, RuntimeError, zlib.error):
        raise ProvenanceError("census-package-content-invalid") from None


def bundle(raw, source, digest):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_OUTER:
        raise ProvenanceError("census-bundle-size-invalid")
    if digest != "sha256:" + hashlib.sha256(raw).hexdigest():
        raise ProvenanceError("census-bundle-digest-mismatch")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            infos = z.infolist()
            names = [i.filename for i in infos]
            if len(names) != 2 or set(names) != {"bakata-census.zip", "receipt.json"}:
                raise ProvenanceError("census-bundle-members-invalid")
            for i in infos:
                mode = i.external_attr >> 16
                limit = MAX_INNER if i.filename == "bakata-census.zip" else MAX_RECEIPT
                if (i.is_dir() or i.orig_filename != i.filename or i.flag_bits & 1
                        or not 0 < i.file_size <= limit
                        or (stat.S_IFMT(mode) not in (0, stat.S_IFREG))):
                    raise ProvenanceError("census-bundle-member-unsafe")
            inner = z.read("bakata-census.zip")
            receipt = json.loads(z.read("receipt.json"), object_pairs_hook=_unique_pairs)
    except ProvenanceError:
        raise
    except (ValueError, OSError, EOFError, zipfile.BadZipFile, RuntimeError,
            NotImplementedError, zlib.error):
        raise ProvenanceError("census-bundle-invalid") from None
    sha = hashlib.sha256(inner).hexdigest()
    if (not isinstance(receipt, dict)
            or set(receipt) != {"state", "commit", "sha256", "files", "bytes", "activation"}
            or receipt["state"] != "CENSUS_RELEASE_PACKAGE_VERIFIED"
            or receipt["commit"] != source or receipt["sha256"] != sha
            or not _positive_int(receipt["files"]) or type(receipt["bytes"]) is not int
            or receipt["bytes"] != len(inner) or receipt["activation"] is not False):
        raise ProvenanceError("census-receipt-mismatch")
    manifest = verify_package(inner, source, sha)
    if len(manifest["files"]) != receipt["files"]:
        raise ProvenanceError("census-manifest-count-mismatch")
    return receipt


def receive_census(root, source, api, ci, run_id, attempt):
    if not isinstance(source, str) or not COMMIT.fullmatch(source):
        raise ProvenanceError("census-source-invalid")
    if not _positive_int(run_id) or not _positive_int(attempt):
        raise ProvenanceError("census-run-reference-invalid")
    if (run_id, attempt) != (ci["run_id"], ci["run_attempt"]):
        raise ProvenanceError("census-run-must-be-exact-latest-main-ci")
    run = api.json(f"actions/runs/{run_id}")
    _validate_run_identity(run, workflow=CI_WORKFLOW, run_id=run_id, run_attempt=attempt)
    if run["head_sha"] != source or not is_main_ancestor(root, source):
        raise ProvenanceError("census-main-source-mismatch")
    name = f"census-release-offline_contracts-{run_id}-{attempt}"
    items = api.pages(f"actions/runs/{run_id}/artifacts", "artifacts")
    matches = [i for i in items if isinstance(i, dict) and i.get("name") == name]
    if len(matches) != 1:
        raise ProvenanceError("census-artifact-not-unique")
    item = matches[0]
    binding = item.get("workflow_run")
    digest = item.get("digest")
    if (item.get("expired") is not False or not _positive_int(item.get("id"))
            or type(item.get("size_in_bytes")) is not int
            or not 0 < item["size_in_bytes"] <= MAX_OUTER
            or not isinstance(digest, str) or not digest.startswith("sha256:")
            or not SHA256.fullmatch(digest[7:])
            or not isinstance(binding, dict) or binding.get("id") != run_id
            or binding.get("repository_id") != REPO_ID
            or binding.get("head_repository_id") != REPO_ID
            or binding.get("head_branch") != "main"
            or binding.get("head_sha") != source):
        raise ProvenanceError("census-artifact-binding-invalid")
    raw = api.download(f"actions/artifacts/{item['id']}/zip")
    if len(raw) != item["size_in_bytes"]:
        raise ProvenanceError("census-artifact-size-mismatch")
    receipt = bundle(raw, source, digest)
    latest = validate_ci_run(api.pages(f"actions/runs?head_sha={source}", "workflow_runs"),
                            lambda rid, att: api.pages(
                                f"actions/runs/{rid}/attempts/{att}/jobs", "jobs"), source,
                            fetch_source=api.json)
    if latest != ci:
        raise ProvenanceError("census-ci-changed-during-verification")
    return {"schema":"bakata-bco-census-admission-v1","decision":"verified",
            "repository":REPOSITORY,"source_commit":source,
            "ci_run_id":run_id,"ci_run_attempt":attempt,
            "github_artifact_id":item["id"],"github_artifact_name":name,
            "github_artifact_sha256":digest[7:],"artifact_sha256":receipt["sha256"],
            "file_count":receipt["files"],"activation":False,
            "deployment_authorized":False,"deployment_performed":False}
