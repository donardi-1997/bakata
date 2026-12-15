#!/usr/bin/env python3
"""Read-only release preparation. Never deploys, grants authority or calls AWS."""
import argparse
import hashlib
import re
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

from bpr_provenance import (
    COMMIT, REPOSITORY, GitHubApi, ProvenanceError, checkout_head,
    is_main_ancestor, validate_ci_run, verify_bundle, _validate_run_identity,
    _positive_int, PUBLISH_WORKFLOW, MAX_BUNDLE_BYTES,
)

from bakata_ops_census_artifact import receive_census
from bakata_ops_direct_release import route_requirements, digest
from bakata_ops_release_identity import candidate as identity_candidate, validate as validate_identity_proposal
from bakata_ops_targets import DESTINATIONS, UNPROVISIONED, candidate_binding

SCHEMA = "bakata-control-release-plan-v1"
# Logical names are not physical resource identities. These are reviewed
# candidate bindings, not live attestations or permission grants.
TARGETS = {target: d.logical_instance for target, d in DESTINATIONS.items()}
TARGETS.update({target: "bakata-" + target for target in UNPROVISIONED})
TARGET_BINDINGS = {target: candidate_binding(target) for target in DESTINATIONS}
LEGACY_ROLE = "BakataGitHubDeployDevRole"
LEGACY_DOCUMENT = "Bakata-DeployDev"
REQUIRED = (
    "immutable-artifact-and-provenance",
    "verified-target-identity-and-current-release",
    "verified-backup-and-restore",
    "approved-maintenance-window-and-operator",
    "target-scoped-release-adapter",
    "verified-protected-environment-and-job-identity",
    "legacy-deployment-route-reconciled",
    "verified-post-deploy-smoke-and-rollback-plan",
)

def artifact_pin(artifact_id, github_digest):
    if artifact_id is None and github_digest is None:
        return None
    if (type(artifact_id) is not int or not 0 < artifact_id < 10**16
            or not isinstance(github_digest, str)
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", github_digest)):
        raise ValueError("invalid-artifact-pin")
    return {"github_artifact_id": artifact_id, "github_artifact_sha256": github_digest}


def receive_bpr(root, source, api, ci, run_id, attempt, *, pin=None):
    """Authenticate the existing BPR publisher artifact, without extracting it."""
    if not _positive_int(run_id) or not _positive_int(attempt):
        raise ProvenanceError("invalid-publisher-reference")
    run = api.json(f"actions/runs/{run_id}")
    _validate_run_identity(run, workflow=PUBLISH_WORKFLOW, run_id=run_id,
                           run_attempt=attempt)
    if not is_main_ancestor(root, run["head_sha"]):
        raise ProvenanceError("publisher-not-on-main")
    jobs = api.pages(f"actions/runs/{run_id}/attempts/{attempt}/jobs", "jobs")
    publish = [j for j in jobs if isinstance(j, dict) and j.get("name") == "publish"]
    if len(publish) != 1 or publish[0].get("status") != "completed" or publish[0].get("conclusion") != "success":
        raise ProvenanceError("publisher-job-not-successful")
    name = f"bpr-release-{source}-{run_id}-{attempt}"
    items = api.pages(f"actions/runs/{run_id}/artifacts", "artifacts")
    matches = [item for item in items if isinstance(item, dict) and item.get("name") == name]
    if len(matches) != 1:
        raise ProvenanceError("publisher-artifact-not-unique")
    item = matches[0]
    if (item.get("expired") is not False or not _positive_int(item.get("id"))
            or type(item.get("size_in_bytes")) is not int
            or not 0 < item["size_in_bytes"] <= MAX_BUNDLE_BYTES
            or not isinstance(item.get("workflow_run"), dict)
            or item["workflow_run"].get("id") != run_id):
        raise ProvenanceError("publisher-artifact-unavailable")
    if pin is not None:
        if (item["id"] != pin["github_artifact_id"]
                or item.get("digest") != pin["github_artifact_sha256"]):
            raise ProvenanceError("selected-artifact-metadata-drift")
    raw = api.download(f"actions/artifacts/{item['id']}/zip")
    if pin is not None and "sha256:" + hashlib.sha256(raw).hexdigest() != pin["github_artifact_sha256"]:
        raise ProvenanceError("selected-artifact-bytes-drift")
    if len(raw) != item["size_in_bytes"]:
        raise ProvenanceError("publisher-artifact-size-mismatch")
    receipt, _ = verify_bundle(
        raw, repository=REPOSITORY, builder_run=run, remote_artifact=item,
        run_id=run_id, run_attempt=attempt,
        ci_runs=api.pages(f"actions/runs?head_sha={source}", "workflow_runs"),
        jobs_by_run=lambda rid, att: api.pages(
            f"actions/runs/{rid}/attempts/{att}/jobs", "jobs"),
        source_is_main_ancestor=is_main_ancestor(root, source),
        fetch_source=api.json,
    )
    if (receipt["source_commit"] != source
            or receipt["ci_run_id"] != ci["run_id"]
            or receipt["ci_run_attempt"] != ci["run_attempt"]
            or receipt["deployment_authorized"] is not False
            or receipt["deployment_performed"] is not False):
        raise ProvenanceError("artifact-plan-binding-mismatch")
    if pin is not None and (receipt.get("github_artifact_id") != pin["github_artifact_id"]
            or receipt.get("github_artifact_sha256") != pin["github_artifact_sha256"].split(":", 1)[1]):
        raise ProvenanceError("selected-artifact-receipt-drift")
    return receipt


def plan(root, source, target, api, *, now=None, publisher_run=None, publisher_attempt=None,
         component="store", expected_artifact_id=None, expected_github_digest=None):
    if target not in TARGETS or not isinstance(source, str) or not COMMIT.fullmatch(source):
        raise ValueError("invalid-release-request")
    if component not in ("store", "intelligence-census"):
        raise ValueError("invalid-release-component")
    if (publisher_run is None) != (publisher_attempt is None):
        raise ValueError("incomplete-publisher-reference")
    pin = artifact_pin(expected_artifact_id, expected_github_digest)
    if pin is not None and (component != "store" or not _positive_int(publisher_run)
                            or not _positive_int(publisher_attempt)):
        raise ValueError("artifact-pin-requires-store-publisher")
    provisioned = target in DESTINATIONS
    result = {
        "schema": SCHEMA, "repository": REPOSITORY, "candidate_sha": source,
        "target": target, "component": component, "logical_instance": TARGETS[target],
        "direct_store_contract": route_requirements(target) if component == "store" and provisioned else None,
        "candidate_target_binding": (dict(TARGET_BINDINGS[target]) if provisioned else
                                     {"environment": target, "provisioned": False,
                                      "state": "not-provisioned",
                                      "reason": UNPROVISIONED[target]}),
        "target_binding_verified": False,
        "candidate_identity": (identity_candidate(target) if provisioned else
                               {"environment": target, "provisioned": False,
                                "activation": "not-provisioned", "execution_authority": False}),
        "legacy_route": {"role": LEGACY_ROLE, "document": LEGACY_DOCUMENT,
                         "eligible": False, "reason": "retired-dev-route-not-production-adapter"},
        "created_at": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
        "decision": "NO-GO", "ci": None, "checks": [], "artifact_receipt": None,
        "selected_artifact_pin": pin, "preparation_binding": None,
        "deployment_authorized": False, "deployment_performed": False,
    }
    checks = result["checks"]
    if not is_main_ancestor(root, source):
        checks.append({"name":"main-ancestry","state":"blocked","reason":"candidate-not-on-fetched-main"})
    else:
        checks.append({"name":"main-ancestry","state":"verified"})
        try:
            runs = api.pages(f"actions/runs?head_sha={source}", "workflow_runs")
            result["ci"] = validate_ci_run(
                runs,
                lambda run_id, attempt: api.pages(f"actions/runs/{run_id}/attempts/{attempt}/jobs", "jobs"),
                source, fetch_source=api.json,
            )
            checks.append({"name":"exact-main-foundation","state":"verified"})
        except ProvenanceError as exc:
            checks.append({"name":"exact-main-foundation","state":"blocked","reason":str(exc)})
    artifact_check = {"name":"immutable-artifact-and-provenance","state":"pending"}
    if publisher_run is not None:
        if result["ci"] is None:
            artifact_check.update(state="blocked", reason="exact-main-ci-required")
        else:
            try:
                receive = receive_census if component == "intelligence-census" else receive_bpr
                kwargs = {"pin": pin} if pin is not None else {}
                receipt = receive(root, source, api, result["ci"],
                                  publisher_run, publisher_attempt, **kwargs)
                if pin is not None:
                    binding = {
                        "schema": "bakata-bco-preparation-binding-v1",
                        "source_commit": source, "target": target,
                        "target_ref_sha256": result["direct_store_contract"]["target_ref_sha256"],
                        "ci_run_id": result["ci"]["run_id"], "ci_run_attempt": result["ci"]["run_attempt"],
                        "publisher_run_id": publisher_run, "publisher_run_attempt": publisher_attempt,
                        "github_artifact_id": pin["github_artifact_id"],
                        "github_artifact_sha256": pin["github_artifact_sha256"].split(":", 1)[1],
                        "receipt_sha256": digest(receipt),
                        "deployment_authorized": False,
                    }
                    result["preparation_binding"] = dict(binding, binding_sha256=digest(binding))
                result["artifact_receipt"] = receipt
                artifact_check.update(state="verified")
            except ProvenanceError as exc:
                artifact_check.update(state="blocked", reason=str(exc))
    checks.append(artifact_check)
    checks.extend({"name":name,"state":"pending"} for name in REQUIRED
                  if name != artifact_check["name"])
    # Independent destination selection does not activate QA or authorize
    # execution. A missing host is reported as such, never as a paused one.
    if target in UNPROVISIONED:
        checks.append({"name":"target-provisioning","state":"blocked","reason":"target-not-provisioned"})
    elif target == "qa":
        checks.append({"name":"qa-activation-policy","state":"blocked","reason":"qa-paused-until-owner-alignment"})
    else:
        checks.append({"name":"production-release-policy","state":"pending","reason":"requires-reviewed-release-route"})
    return result

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True)
    parser.add_argument("--target", choices=sorted(TARGETS), required=True)
    parser.add_argument("--repository-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--component", choices=("store","intelligence-census"), default="store")
    parser.add_argument("--publisher-run", type=int)
    parser.add_argument("--publisher-attempt", type=int)
    parser.add_argument("--expected-artifact-id", type=int)
    parser.add_argument("--expected-github-digest")
    args = parser.parse_args(argv)
    try:
        if os.environ.get("GITHUB_REPOSITORY") != REPOSITORY or os.environ.get("GITHUB_REF") != "refs/heads/main":
            raise ValueError("unexpected-workflow-context")
        if checkout_head(args.repository_root) != os.environ.get("GITHUB_SHA"):
            raise ValueError("builder-checkout-mismatch")
        validate_identity_proposal(args.repository_root)
        api = GitHubApi(REPOSITORY, os.environ.get("GITHUB_TOKEN",""), "https://api.github.com")
        result = plan(args.repository_root,args.source,args.target,api,
                      publisher_run=args.publisher_run,publisher_attempt=args.publisher_attempt,
                      component=args.component, expected_artifact_id=args.expected_artifact_id,
                      expected_github_digest=args.expected_github_digest)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(result,stream,sort_keys=True,indent=2)
            stream.write("\n")
        print(json.dumps(result,sort_keys=True))
        return 0 if result["ci"] and (args.publisher_run is None or result["artifact_receipt"]) else 2
    except (ValueError, OSError, TypeError) as exc:
        print(f"Release preparation rejected: {exc}", file=sys.stderr)
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
