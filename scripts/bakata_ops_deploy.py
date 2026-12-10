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
import re
from pathlib import Path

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
    "qa": {"workflow": "qa-deploy.yml", "document": "BQI-QA-Deploy",
           "activation": "paused", "reason": "qa-paused-until-owner-alignment"},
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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--authorization", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    request = build(json.loads(args.plan.read_text(encoding="utf-8")), args.authorization)
    args.output.write_text(json.dumps(request, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"state": request["state"], "target": request["target"],
                      "correlation_id": request["correlation_id"],
                      "reason": request["reason"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
