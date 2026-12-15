"""BCO-12: fixed-route deploy request validation for Bakata Control.

This module never deploys. It consumes the authenticated preparation plan
(``bakata-control-release-plan-v1``) produced by scripts/bakata_ops_release.py,
requires the exact main SHA, strict Full CI and a pinned BPR artifact binding,
and emits an immutable request for the reviewed workflow adapter.

The per-target adapter below is the closed allowlist. Until a target's host
identity, SSM document and ledger are provisioned and reviewed, the request is
BLOCKED; no workflow or document name can be supplied by a caller.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
from pathlib import Path

from bakata_ops_release_identity import validate_execution
from bakata_ops_targets import DESTINATIONS, ACCOUNT, REGION
from bakata_ops_direct_release import digest, target_digest

SHA = re.compile(r"[a-f0-9]{40}")
SCHEMA = "bakata-control-deploy-request-v1"
PLAN_SCHEMA = "bakata-control-release-plan-v1"
BINDING_SCHEMA = "bakata-bco-preparation-binding-v1"
TARGETS = ("production", "qa")
AUTHORIZATION = {"production": "AUTORIZO DESPLEGAR EN PRODUCCION",
                 "qa": "AUTORIZO DESPLEGAR EN PRUEBAS"}
STATES = ("requested", "blocked", "queued", "running", "verifying", "succeeded", "failed", "rolled-back")

# Fixed adapter inventory. None means the reviewed route does not exist yet.
ADAPTERS = {
    "production": {"workflow": "ops-deploy.yml", "document": "Bakata-Prod-Deploy",
                   "activation": "blocked", "reason": "operator-approval-required"},
    "qa": {"workflow": None, "document": None,
           "activation": "not-provisioned", "reason": "target-not-provisioned"},
}


def _positive(value):
    return type(value) is int and value > 0


def _binding(plan, source, target):
    ci = plan.get("ci")
    binding = plan.get("preparation_binding")
    if type(ci) is not dict or ci.get("source_commit") != source:
        raise ValueError("ci-binding-required")
    if type(binding) is not dict or binding.get("schema") != BINDING_SCHEMA:
        raise ValueError("preparation-binding-required")
    if binding.get("source_commit") != source or binding.get("target") != target:
        raise ValueError("preparation-binding-mismatch")
    if binding.get("ci_run_id") != ci.get("run_id") or binding.get("ci_run_attempt") != ci.get("run_attempt"):
        raise ValueError("preparation-binding-ci-mismatch")
    for key in ("publisher_run_id", "publisher_run_attempt", "github_artifact_id"):
        if not _positive(binding.get(key)):
            raise ValueError("preparation-binding-incomplete")
    if (not isinstance(binding.get("github_artifact_sha256"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", binding["github_artifact_sha256"])
            or not isinstance(binding.get("receipt_sha256"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", binding["receipt_sha256"])
            or not isinstance(binding.get("binding_sha256"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", binding["binding_sha256"])):
        raise ValueError("preparation-binding-incomplete")
    return ci, binding


def correlation_id(source, target, ci_run, ci_attempt, artifact_id):
    canonical = json.dumps({"sha": source, "target": target, "ci_run": ci_run,
                            "ci_attempt": ci_attempt, "artifact_id": artifact_id},
                           sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def build(plan, authorization, now=None):
    """Validate a preparation plan and return an immutable deploy request."""
    if type(plan) is not dict or plan.get("schema") != PLAN_SCHEMA:
        raise ValueError("invalid-preparation-plan")
    target = plan.get("target")
    source = plan.get("candidate_sha")
    if target not in TARGETS or not isinstance(source, str) or not SHA.fullmatch(source):
        raise ValueError("invalid-preparation-plan")
    if plan.get("deployment_authorized") is not False or plan.get("deployment_performed") is not False:
        raise ValueError("preparation-plan-not-authorizing")
    ci, binding = _binding(plan, source, target)
    if authorization != AUTHORIZATION[target]:
        raise ValueError("authorization-required")
    adapter = ADAPTERS[target]
    blocked = adapter["activation"] != "active" or not adapter.get("document")
    stamp = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    request = {
        "schema": SCHEMA,
        "state": "blocked" if blocked else "requested",
        "sha": source, "target": target,
        "ci_run": ci["run_id"], "ci_attempt": ci["run_attempt"],
        "publisher_run": binding["publisher_run_id"],
        "publisher_attempt": binding["publisher_run_attempt"],
        "artifact_id": binding["github_artifact_id"],
        "artifact_sha256": binding["github_artifact_sha256"],
        "receipt_sha256": binding["receipt_sha256"],
        "binding_sha256": binding["binding_sha256"],
        "correlation_id": correlation_id(source, target, ci["run_id"], ci["run_attempt"],
                                         binding["github_artifact_id"]),
        "created": stamp.isoformat(),
        "adapter": {"workflow": adapter["workflow"], "document": adapter["document"],
                    "activation": adapter["activation"]},
        "reason": adapter["reason"] if blocked else None,
        "immutable": True,
        "deployment_authorized": False,
    }
    return request


def idempotency_key(request):
    if type(request) is not dict or request.get("schema") != SCHEMA:
        raise ValueError("invalid-deploy-request")
    return request["correlation_id"]


def already_released(ledger, request):
    """Only a succeeded, independently verified entry of the same request blocks a repeat."""
    key = idempotency_key(request)
    for row in ledger or []:
        if (type(row) is dict and row.get("correlation_id") == key
                and row.get("state") == "succeeded" and row.get("verified") is True):
            return True
    return False


def rollback_target(ledger, target, current_sha):
    """Most recent succeeded and verified release for the same target."""
    if target not in TARGETS:
        raise ValueError("unsupported-release-target")
    for row in ledger or []:
        if (type(row) is dict and row.get("target") == target and row.get("state") == "succeeded"
                and row.get("verified") is True and isinstance(row.get("sha"), str)
                and SHA.fullmatch(row["sha"]) and row["sha"] != current_sha):
            return row["sha"]
    return None


def transition(request, state):
    allowed = {"requested": ("queued",), "blocked": ("requested",),
               "queued": ("running", "failed"), "running": ("verifying", "failed"),
               "verifying": ("succeeded", "failed"), "succeeded": ("rolled-back",),
               "failed": ("rolled-back",), "rolled-back": ()}
    if type(request) is not dict or request.get("schema") != SCHEMA or state not in STATES:
        raise ValueError("invalid-transition")
    if state not in allowed.get(request.get("state"), ()):
        raise ValueError("invalid-transition")
    return dict(request, state=state)


SSM_REHEARSAL_SCHEMA = "bakata-bco-ssm-rehearsal-v1"
COMMAND_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def rehearsal(plan, request, *, root, run_id=None, run_attempt=None):
    """Build a fixed SSM payload from the authenticated preparation output.

    Offline only. The result is diagnostic data, not an execution permit.
    Never copy parameters or target information from an operator's raw input.
    The v2 document requires every parameter; the dispatch path must supply
    the workflow run id/attempt, the prepare diagnostic may omit only those.
    """
    if (run_id is None) != (run_attempt is None) or (
            run_id is not None and not (_positive(run_id) and _positive(run_attempt))):
        raise ValueError("rehearsal-run-required")
    identity = validate_execution(root)
    if (type(plan) is not dict or type(request) is not dict
            or plan.get("target") != "production" or plan.get("component") != "store"
            or plan.get("decision") != "NO-GO"
            or request.get("state") != "blocked"
            or request.get("deployment_authorized") is not False):
        raise ValueError("production-rehearsal-only")
    binding = plan.get("preparation_binding")
    receipt = plan.get("artifact_receipt")
    if type(binding) is not dict or type(receipt) is not dict:
        raise ValueError("rehearsal-binding-required")
    core = {key: val for key, val in binding.items() if key != "binding_sha256"}
    if (binding.get("binding_sha256") != digest(core)
            or binding.get("target_ref_sha256") != target_digest("production")
            or binding.get("receipt_sha256") != digest(receipt)
            or binding.get("deployment_authorized") is not False):
        raise ValueError("rehearsal-binding-drift")
    if (receipt.get("deployment_authorized") is not False
            or receipt.get("deployment_performed") is not False
            or any(type(receipt.get(key)) is not type(binding.get(other))
                   or receipt.get(key) != binding.get(other)
                   for key, other in (("source_commit", "source_commit"),
                                      ("ci_run_id", "ci_run_id"),
                                      ("ci_run_attempt", "ci_run_attempt"),
                                      ("github_artifact_id", "github_artifact_id")))):
        raise ValueError("rehearsal-receipt-drift")
    pin = plan.get("selected_artifact_pin")
    if (type(pin) is not dict or type(pin.get("github_artifact_id")) is not int
            or pin.get("github_artifact_id") != binding.get("github_artifact_id")
            or pin.get("github_artifact_sha256") != "sha256:" + str(receipt.get("github_artifact_sha256"))
            or receipt.get("github_artifact_sha256") != binding.get("github_artifact_sha256")):
        raise ValueError("rehearsal-artifact-drift")
    checks = plan.get("checks")
    if type(checks) is not list or not all(type(row) is dict for row in checks):
        raise ValueError("rehearsal-checks-required")
    for name in ("main-ancestry", "exact-main-foundation", "immutable-artifact-and-provenance"):
        matched = [row for row in checks if row.get("name") == name]
        if len(matched) != 1 or matched[0].get("state") != "verified":
            raise ValueError("rehearsal-checks-required")
    try:
        stamp = dt.datetime.fromisoformat(request["created"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("invalid-rehearsal-request") from None
    if stamp.tzinfo is None:
        raise ValueError("invalid-rehearsal-request")
    rebuilt = build(plan, AUTHORIZATION["production"], now=stamp)
    if request != rebuilt or not all(_positive(request.get(k)) for k in
            ("ci_run", "ci_attempt", "publisher_run", "publisher_attempt", "artifact_id")):
        raise ValueError("rehearsal-request-drift")
    if not re.fullmatch(r"[a-f0-9]{64}", str(request.get("artifact_sha256", ""))):
        raise ValueError("rehearsal-artifact-digest-required")
    node = DESTINATIONS["production"].managed_instance
    doc = identity["document"]
    parameters = {"Sha": [request["sha"]],
                  "CorrelationId": [request["correlation_id"]],
                  "CiRun": [str(request["ci_run"])],
                  "CiAttempt": [str(request["ci_attempt"])],
                  "ArtifactId": [str(request["artifact_id"])],
                  "GithubDigest": ["sha256:" + request["artifact_sha256"]]}
    if run_id is not None:
        parameters.update(RunId=[str(run_id)], RunAttempt=[str(run_attempt)])
    # Delivery timeout is not the document's execution timeout (1800s).
    payload = {"DocumentName": doc["name"], "DocumentVersion": doc["version"],
               "DocumentHash": doc["hash"], "DocumentHashType": doc["hash_type"],
               "InstanceIds": [node], "Parameters": parameters, "TimeoutSeconds": 120,
               "MaxConcurrency": "1", "MaxErrors": "0"}
    return {"schema": SSM_REHEARSAL_SCHEMA, "mode": "offline-rehearsal",
            "state": "blocked", "target": "production", "account": ACCOUNT,
            "region": REGION, "sha": request["sha"],
            "correlation_id": request["correlation_id"],
            "request_sha256": digest(request), "ssm_payload": payload,
            "oidc_verified": False, "live_preflight_verified": False,
            "deployment_authorized": False, "deployment_performed": False}


def classify_ssm_invocation(observation, *, command_id):
    """Pure observation mapping, never polling or authenticating AWS.

    An accepted exact command ID must come from a durable trusted dispatch
    record. Missing, ambiguous or unrecognized status requires reconciliation.
    """
    node = DESTINATIONS["production"].managed_instance
    if (not isinstance(command_id, str) or not COMMAND_ID.fullmatch(command_id)
            or type(observation) is not dict
            or observation.get("CommandId") != command_id
            or observation.get("InstanceId") != node
            or observation.get("DocumentName") != ADAPTERS["production"]["document"]
            or observation.get("DocumentVersion") != "2"
            or observation.get("PluginName") != "installProdRelease"):
        return {"state": "reconciliation-required", "deployment_verified": False}
    status = observation.get("Status")
    code = observation.get("ResponseCode")
    if status in ("Pending", "InProgress", "Delayed", "Cancelling"):
        state = "running"
    elif status == "Success" and type(code) is int and code == 0:
        state = "verifying"
    else:
        # A failed, timed-out or cancelled command may have changed the host.
        state = "reconciliation-required"
    return {"state": state, "deployment_verified": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--authorization", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ssm-rehearsal-output", type=Path)
    args = parser.parse_args(argv)
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    request = build(plan, args.authorization)
    if args.ssm_rehearsal_output is not None:
        if args.ssm_rehearsal_output.resolve() in (args.output.resolve(), args.plan.resolve()):
            raise ValueError("rehearsal-output-conflict")
        run_text, attempt_text = os.environ.get("GITHUB_RUN_ID", ""), os.environ.get("GITHUB_RUN_ATTEMPT", "")
        run_id = int(run_text) if run_text.isdigit() else None
        run_attempt = int(attempt_text) if attempt_text.isdigit() else None
        row = rehearsal(plan, request, root=Path(__file__).resolve().parents[1],
                        run_id=run_id, run_attempt=run_attempt)
        with args.ssm_rehearsal_output.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(row, sort_keys=True, indent=2) + "\n")
    args.output.write_text(json.dumps(request, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"state": request["state"], "target": request["target"],
                      "correlation_id": request["correlation_id"],
                      "reason": request["reason"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
