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
import subprocess
import sys
import tempfile
import time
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


# --- Resumable follow -> attestation -> closeout (opt-in, operator-local) ---
# This mode NEVER dispatches: dispatch stays in ops-deploy.yml /
# bakata_ops_dispatch.py. It starts from a known dispatch receipt and
# SSM command id, follows that command, takes ONE independent attestation
# observation via bakata_ops_ssm.observe, and only then calls the existing
# bakata_ops_closeout.execute (latch admission + ledger projection live
# there and are not duplicated here). The operator journal below holds
# only operational ids and phases: never the authorization phrase, never
# owner_sub, credentials or raw logs.
FOLLOW_SCHEMA = "bakata-control-follow-closeout-v1"
FOLLOW_JOURNAL_SCHEMA = "bakata-control-operator-follow-journal-v1"
DISPATCH_RECEIPT_SCHEMAS = ("bakata-control-dispatch-receipt-v1",
                            "bakata-control-dispatch-receipt-v2")
DISPATCH_RECEIPT_SCHEMA = DISPATCH_RECEIPT_SCHEMAS[-1]
PROD_RECEIPT_SCHEMA = "bakata-control-prod-receipt-v1"
FOLLOW_JOURNAL_FIELDS = frozenset((
    "schema", "phase", "resumable", "blocked_reason", "sha", "correlation_id",
    "command_id", "ci_run", "ci_attempt", "publisher_run", "publisher_attempt",
    "artifact_id", "github_digest", "run_id", "run_attempt", "receipt_version",
    "receipt_sha256", "runtime_digest", "created_at", "updated_at",
    "deployment_verified",
    # CD-chain additions: operational ids only, nullable by phase below.
    "bpr_run", "bpr_attempt", "artifact_digest", "zip_sha256",
    "release_name", "staged_runtime_digest"))
_CHAIN_JOURNAL_FIELDS = frozenset((
    "bpr_run", "bpr_attempt", "artifact_digest", "zip_sha256",
    "release_name", "staged_runtime_digest"))
# PR2-era journals (pre-chain fields) stay readable: new fields fill null.
_LEGACY_FOLLOW_JOURNAL_FIELDS = FOLLOW_JOURNAL_FIELDS - _CHAIN_JOURNAL_FIELDS
CHAIN_PHASES = ("bpr-intent", "bpr-result", "staging-intent",
                "staging-result", "ready-to-dispatch")
FOLLOW_PHASES = CHAIN_PHASES + ("following", "attesting", "closeout-intent",
                                "closed", "blocked")
CHAIN_SCHEMA = "bakata-control-cd-chain-v1"
BPR_WORKFLOW = "bpr-release-artifact.yml"
CHAIN_REPO = "donardi-1997/bakata"
_HEX64 = re.compile(r"[a-f0-9]{64}")
_GITHUB_DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
_BLOCKED_TAG = re.compile(r"[a-z0-9-]{1,64}")
_RELEASE_NAME = re.compile(r"[a-f0-9]{40}-[a-f0-9]{64}")
_BPR_ARTIFACT_NAME = re.compile(
    r"bpr-release-([0-9a-f]{40})-([1-9][0-9]*)-([1-9][0-9]*)")


def _ensure_import_paths():
    root = Path(__file__).resolve().parents[1]
    for folder in (root / "scripts", root / "infra" / "ops-control"):
        text = str(folder)
        if text not in sys.path:
            sys.path.insert(0, text)


def _load_ssm_module():
    _ensure_import_paths()
    import bakata_ops_ssm
    return bakata_ops_ssm


def _load_closeout_module():
    _ensure_import_paths()
    import bakata_ops_closeout
    return bakata_ops_closeout


def _load_dispatch_module():
    _ensure_import_paths()
    import bakata_ops_dispatch
    return bakata_ops_dispatch


def _load_bpr_provenance_module():
    _ensure_import_paths()
    import bpr_provenance
    return bpr_provenance


def _load_rollforward_module():
    _ensure_import_paths()
    import bakata_composite_rollforward
    return bakata_composite_rollforward


def _load_runtime_layer_module():
    _ensure_import_paths()
    import bakata_candidate_runtime_layer
    return bakata_candidate_runtime_layer


def _valid_version(value):
    return (isinstance(value, str) and 0 < len(value) <= 1024 and value != "null"
            and all(33 <= ord(ch) <= 126 for ch in value))


def validate_follow_journal(row):
    """Closed journal shape: operational ids and phases only."""
    if type(row) is dict and set(row) == _LEGACY_FOLLOW_JOURNAL_FIELDS:
        row = dict(row)
        row.update({key: None for key in _CHAIN_JOURNAL_FIELDS})
    if type(row) is not dict or set(row) != FOLLOW_JOURNAL_FIELDS:
        raise ValueError("journal-invalid")
    if row.get("schema") != FOLLOW_JOURNAL_SCHEMA or row.get("phase") not in FOLLOW_PHASES:
        raise ValueError("journal-invalid")
    if type(row.get("resumable")) is not bool or row.get("deployment_verified") is not False:
        raise ValueError("journal-invalid")
    reason = row.get("blocked_reason")
    if reason is not None and (not isinstance(reason, str)
                               or not _BLOCKED_TAG.fullmatch(reason)):
        raise ValueError("journal-invalid")
    if not isinstance(row.get("sha"), str) or not SHA.fullmatch(row["sha"]):
        raise ValueError("journal-invalid")
    phase = row["phase"]
    late = phase in ("following", "attesting", "closeout-intent", "closed")
    bpr_done = phase in ("bpr-result", "staging-intent", "staging-result",
                         "ready-to-dispatch")
    staged_done = phase in ("staging-result", "ready-to-dispatch")

    def _pair(first, second, required):
        left, right = row.get(first), row.get(second)
        if required:
            return _positive(left) and _positive(right)
        return ((left is None and right is None)
                or (_positive(left) and _positive(right)))

    def _hex_field(key, required, pattern=_HEX64):
        value = row.get(key)
        if value is None:
            return not required
        return isinstance(value, str) and pattern.fullmatch(value) is not None

    if not _pair("ci_run", "ci_attempt", late) \
            or not _pair("publisher_run", "publisher_attempt", late) \
            or not _pair("bpr_run", "bpr_attempt", bpr_done) \
            or not _pair("run_id", "run_attempt", False):
        raise ValueError("journal-invalid")
    if not _hex_field("correlation_id", late) \
            or not _hex_field("command_id", late, COMMAND_ID) \
            or not _hex_field("github_digest", late, _GITHUB_DIGEST) \
            or not _hex_field("artifact_digest", bpr_done, _GITHUB_DIGEST) \
            or not _hex_field("zip_sha256", bpr_done) \
            or not _hex_field("release_name", staged_done, _RELEASE_NAME) \
            or not _hex_field("staged_runtime_digest", staged_done):
        raise ValueError("journal-invalid")
    if (bpr_done or late) and not _positive(row.get("artifact_id")):
        raise ValueError("journal-invalid")
    if row.get("artifact_id") is not None and not _positive(row["artifact_id"]):
        raise ValueError("journal-invalid")
    # Alias mirrors must agree whenever both sides are present.
    if row.get("publisher_run") is not None and row.get("bpr_run") is not None \
            and row["publisher_run"] != row["bpr_run"]:
        raise ValueError("journal-invalid")
    if row.get("publisher_attempt") is not None and row.get("bpr_attempt") is not None \
            and row["publisher_attempt"] != row["bpr_attempt"]:
        raise ValueError("journal-invalid")
    if row.get("github_digest") is not None and row.get("artifact_digest") is not None \
            and row["github_digest"] != row["artifact_digest"]:
        raise ValueError("journal-invalid")
    if row.get("release_name") is not None and row.get("staged_runtime_digest") is not None \
            and row["release_name"].rsplit("-", 1)[-1] != row["staged_runtime_digest"]:
        raise ValueError("journal-invalid")
    if row.get("release_name") is not None \
            and not row["release_name"].startswith(row["sha"] + "-"):
        raise ValueError("journal-invalid")
    if row.get("receipt_version") is not None and not _valid_version(row["receipt_version"]):
        raise ValueError("journal-invalid")
    for key in ("receipt_sha256", "runtime_digest"):
        if row.get(key) is not None and (not isinstance(row[key], str)
                                         or not _HEX64.fullmatch(row[key])):
            raise ValueError("journal-invalid")
    for key in ("created_at", "updated_at"):
        value = row.get(key)
        if not isinstance(value, str) or not value:
            raise ValueError("journal-invalid")
        try:
            stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("journal-invalid") from None
        if stamp.tzinfo is None:
            raise ValueError("journal-invalid")
    return dict(row)


def write_follow_journal(path, row):
    """Atomic journal write (temp file + os.replace), restrictive mode."""
    clean = validate_follow_journal(row)
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(dest.parent), prefix=".bakata-follow-",
                               suffix=".tmp")
    try:
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(clean, stream, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            try:
                os.fsync(stream.fileno())
            except OSError:
                pass
        os.replace(tmp, dest)
        try:
            dir_fd = os.open(str(dest.parent),
                             os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        os.chmod(dest, 0o600)
    except OSError:
        pass
    return clean


def read_follow_journal(path):
    return validate_follow_journal(
        json.loads(Path(path).read_text(encoding="utf-8")))


def _journal_update(row, stamp, **changes):
    updated = dict(row)
    updated.update(changes)
    updated["updated_at"] = stamp
    return updated


def _follow_pins(pins):
    if type(pins) is not dict:
        raise ValueError("invalid-pins")
    clean = {"sha": pins.get("sha"), "target": pins.get("target"),
             "ci_run": pins.get("ci_run"), "ci_attempt": pins.get("ci_attempt"),
             "publisher_run": pins.get("publisher_run"),
             "publisher_attempt": pins.get("publisher_attempt"),
             "artifact_id": pins.get("artifact_id"),
             "github_digest": pins.get("github_digest")}
    if (clean["target"] != "production"
            or not isinstance(clean["sha"], str) or not SHA.fullmatch(clean["sha"])
            or not all(_positive(clean.get(k)) for k in
                       ("ci_run", "ci_attempt", "publisher_run",
                        "publisher_attempt", "artifact_id"))
            or not isinstance(clean["github_digest"], str)
            or not _GITHUB_DIGEST.fullmatch(clean["github_digest"])):
        raise ValueError("invalid-pins")
    return clean


def _blocked_tag(exc):
    response = getattr(exc, "response", None)
    code = None
    if type(response) is dict and type(response.get("Error")) is dict:
        code = response["Error"].get("Code")
    try:
        controlled = isinstance(exc, _load_ssm_module().Blocked)
    except Exception:
        controlled = False
    tag = str(code or (exc if controlled else type(exc).__name__)).lower()
    cleaned = "-".join(part for part in re.split(r"[^a-z0-9]+", tag) if part)[:64]
    return cleaned.strip("-") or "closeout-error"


def _follow_summary(*, state, phase, resumable, reason, sha, correlation_id,
                    command_id, receipt_version, receipt_sha256, runtime_digest,
                    follow_result=None, closeout_result=None, base=None):
    follow_result = follow_result if type(follow_result) is dict else {}
    base = base if type(base) is dict else {}
    summary = {"schema": FOLLOW_SCHEMA, "state": state, "phase": phase,
               "resumable": resumable, "reason": reason, "sha": sha,
               "correlation_id": correlation_id, "command_id": command_id,
               "receipt_version": receipt_version,
               "receipt_sha256": receipt_sha256,
               "runtime_digest": runtime_digest,
               "bpr_run": base.get("bpr_run"),
               "bpr_attempt": base.get("bpr_attempt"),
               "artifact_digest": base.get("artifact_digest"),
               "zip_sha256": base.get("zip_sha256"),
               "release_name": base.get("release_name"),
               "staged_runtime_digest": base.get("staged_runtime_digest"),
               "stdout": follow_result.get("stdout", "") if isinstance(
                   follow_result.get("stdout", ""), str) else "",
               "stderr": follow_result.get("stderr", "") if isinstance(
                   follow_result.get("stderr", ""), str) else "",
               "deployment_verified": False}
    if type(closeout_result) is dict:
        for key in ("ledger_state", "generation", "admission_sha256"):
            if closeout_result.get(key) is not None:
                summary[key] = closeout_result[key]
    return summary


def _conclusive_reason(candidates, existing, receipt_version, receipt_sha256):
    matching = []
    for cand in candidates or []:
        if type(cand) is not dict:
            continue
        if (cand.get("correlation_id") != existing["correlation_id"]
                or cand.get("command_id") != existing["command_id"]):
            continue
        matching.append(cand)
    if not matching:
        return "resume-observation-absent"
    for key in ("receipt_version", "receipt_sha256", "admission_sha256",
                "generation", "run_id", "run_attempt"):
        values = {cand.get(key) for cand in matching if cand.get(key) not in (None, "")}
        if len(values) > 1:
            return "resume-observation-ambiguous"
    known_version = receipt_version or existing.get("receipt_version")
    if known_version and any(
            cand.get("receipt_version") not in (None, "", known_version)
            for cand in matching):
        return "resume-observation-ambiguous"
    known_sha = receipt_sha256 or existing.get("receipt_sha256")
    if known_sha and any(
            cand.get("receipt_sha256") not in (None, "", known_sha)
            for cand in matching):
        return "resume-observation-ambiguous"
    return None


def _resume_reason(*, existing, reconcile_fn, store, receipt_version, receipt_sha256):
    """Reconstruct by observation before any new act on resume."""
    if reconcile_fn is not None:
        try:
            candidates = list(reconcile_fn())
        except Exception:
            return "resume-observation-unavailable"
        return _conclusive_reason(candidates, existing, receipt_version, receipt_sha256)
    if store is None:
        return "resume-observation-unavailable"
    inspect = getattr(store, "inspect", None)
    if not callable(inspect):
        return "resume-observation-unavailable"
    try:
        claim = inspect()
    except Exception:
        return "resume-observation-unavailable"
    if claim is None:
        return "resume-observation-absent"
    candidates = []
    row = claim.get("row") if type(claim) is dict else None
    if type(row) is dict:
        candidates.append({"correlation_id": row.get("correlation_id"),
                           "command_id": row.get("command_id"),
                           "generation": row.get("generation"),
                           "run_id": row.get("run_id"),
                           "run_attempt": row.get("run_attempt")})
    read_closeout = getattr(store, "read_closeout", None)
    if callable(read_closeout):
        try:
            closed = read_closeout(existing["correlation_id"])
        except Exception:
            return "resume-observation-unavailable"
        if type(closed) is dict:
            candidates.append({
                "correlation_id": closed.get("correlation_id"),
                "command_id": closed.get("command_id"),
                "receipt_version": closed.get("receipt_version"),
                "receipt_sha256": closed.get("receipt_sha256"),
                "admission_sha256": closed.get("admission_sha256"),
                "generation": closed.get("generation")})
    return _conclusive_reason(candidates, existing, receipt_version, receipt_sha256)


def _extract_publication(follow_result):
    """Receipt pins from the publisher line, scanning BOTH channels."""
    closeout = _load_closeout_module()
    rows = []
    for text in (follow_result.get("stderr", ""), follow_result.get("stdout", "")):
        rows.extend(closeout._publication_rows(text))
    pairs = {(row.get("version_id"), row.get("receipt_sha256")) for row in rows}
    if len(pairs) > 1:
        return None, None, None, "receipt-observation-ambiguous"
    correlations = {row.get("correlation_id") for row in rows
                    if row.get("correlation_id")}
    if len(correlations) > 1:
        return None, None, None, "receipt-observation-ambiguous"
    if not rows:
        return None, None, None, None
    last = rows[-1]
    if (not _valid_version(last.get("version_id"))
            or not isinstance(last.get("receipt_sha256"), str)
            or not _HEX64.fullmatch(last["receipt_sha256"])):
        return None, None, None, "receipt-observation-ambiguous"
    return last["version_id"], last["receipt_sha256"], last.get("correlation_id"), None


def _extract_receipt_runtime(stdout):
    values = set()
    for line in str(stdout or "").splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if type(value) is dict and value.get("schema") == PROD_RECEIPT_SCHEMA:
            for key in ("runtime_digest", "observed_runtime_digest"):
                digest = value.get(key)
                if isinstance(digest, str) and _HEX64.fullmatch(digest):
                    values.add(digest)
    if len(values) > 1:
        return "ambiguous"
    return values.pop() if values else None


def follow_and_closeout(*, pins, dispatch_receipt, journal_path,
                        receipt_version=None, receipt_sha256=None,
                        expected_runtime_digest=None, run_id=None,
                        run_attempt=None, started_at=None, ssm_client=None,
                        observer=None, closeout_execute=None, store=None,
                        ledger_client=None, reconcile_fn=None,
                        plugin_files=(), grep_checks=(),
                        staged_runtime_digest=None, release_name=None,
                        zip_sha256=None, bpr_run=None, bpr_attempt=None,
                        artifact_digest=None,
                        timeout_seconds=900, interval_seconds=5,
                        sleeper=None, monotonic=None, now_fn=None):
    """Follow a known dispatch, attest once, then close out exactly once.

    ``observer`` is a zero-argument callable returning an observation
    dict (default: ``bakata_ops_ssm.observe`` over ``ssm_client``).
    ``closeout_execute`` defaults to the existing
    ``bakata_ops_closeout.execute``. ``reconcile_fn`` (resume only)
    returns candidate observation dicts from SSM/S3; zero conclusive
    matches or conflicting matches block without acting. The intent
    phase is persisted before the closeout call and the result after;
    a resume repeats the same pinned call, relying on the latch/ledger
    dedupe inside ``closeout.execute`` when the closeout was admitted
    but the ledger append is still pending.
    """
    now_fn = now_fn or (lambda: dt.datetime.now(dt.timezone.utc))
    sleeper = sleeper or time.sleep
    monotonic = monotonic or time.monotonic
    clean_pins = _follow_pins(pins)
    if expected_runtime_digest is not None and (
            not isinstance(expected_runtime_digest, str)
            or not _HEX64.fullmatch(expected_runtime_digest)):
        raise ValueError("invalid-expected-runtime-digest")
    if (run_id is None) != (run_attempt is None) or (
            run_id is not None and not (_positive(run_id) and _positive(run_attempt))):
        raise ValueError("invalid-run")
    if (receipt_version is not None and not _valid_version(receipt_version)) or (
            receipt_sha256 is not None
            and (not isinstance(receipt_sha256, str)
                 or not _HEX64.fullmatch(receipt_sha256))):
        raise ValueError("invalid-receipt-pins")
    if (bpr_run is None) != (bpr_attempt is None) or (
            bpr_run is not None and not (_positive(bpr_run) and _positive(bpr_attempt))) \
            or (artifact_digest is not None
                and (not isinstance(artifact_digest, str)
                     or not _GITHUB_DIGEST.fullmatch(artifact_digest))) \
            or (zip_sha256 is not None
                and (not isinstance(zip_sha256, str)
                     or not _HEX64.fullmatch(zip_sha256))) \
            or (staged_runtime_digest is not None
                and (not isinstance(staged_runtime_digest, str)
                     or not _HEX64.fullmatch(staged_runtime_digest))) \
            or (release_name is not None
                and (not isinstance(release_name, str)
                     or not _RELEASE_NAME.fullmatch(release_name)
                     or not release_name.startswith(clean_pins["sha"] + "-")
                     or (staged_runtime_digest is not None
                         and release_name.rsplit("-", 1)[-1] != staged_runtime_digest))):
        raise ValueError("invalid-chain-pins")
    if artifact_digest is not None and artifact_digest != clean_pins["github_digest"]:
        raise ValueError("invalid-chain-pins")
    if bpr_run is not None and (bpr_run != clean_pins["publisher_run"]
                                or bpr_attempt != clean_pins["publisher_attempt"]):
        raise ValueError("invalid-chain-pins")
    # A half-known pin pair may be completed from the follow output.
    correlation = correlation_id(clean_pins["sha"], "production",
                                 clean_pins["ci_run"], clean_pins["ci_attempt"],
                                 clean_pins["artifact_id"])
    if (type(dispatch_receipt) is not dict
            or dispatch_receipt.get("schema") not in DISPATCH_RECEIPT_SCHEMAS
            or dispatch_receipt.get("state") != "dispatched"
            or dispatch_receipt.get("deployment_verified") is not False
            or dispatch_receipt.get("sha") != clean_pins["sha"]
            or dispatch_receipt.get("correlation_id") != correlation
            or not isinstance(dispatch_receipt.get("command_id"), str)
            or not COMMAND_ID.fullmatch(dispatch_receipt["command_id"])
            or dispatch_receipt.get("document_version", "2") not in ("1", "2")):
        raise ValueError("invalid-dispatch-receipt")
    command_id = dispatch_receipt["command_id"]
    journal = Path(journal_path)

    def summary(state, phase, resumable, reason, base, follow_result=None,
                closeout_result=None):
        return _follow_summary(
            state=state, phase=phase, resumable=resumable, reason=reason,
            sha=clean_pins["sha"], correlation_id=correlation,
            command_id=command_id,
            receipt_version=base.get("receipt_version") if base else receipt_version,
            receipt_sha256=base.get("receipt_sha256") if base else receipt_sha256,
            runtime_digest=base.get("runtime_digest") if base else None,
            follow_result=follow_result, closeout_result=closeout_result,
            base=base)

    def block(base, reason, resumable, follow_result=None):
        stamp = now_fn().astimezone(dt.timezone.utc).isoformat()
        blocked = _journal_update(base, stamp, phase="blocked",
                                  blocked_reason=reason, resumable=resumable)
        write_follow_journal(journal, blocked)
        return summary("blocked", "blocked", resumable, reason, blocked,
                       follow_result=follow_result)

    existing = None
    if journal.exists():
        try:
            existing = read_follow_journal(journal)
        except (OSError, ValueError, TypeError):
            return summary("blocked", "blocked", False, "journal-invalid", None)
    chain_journal = existing is not None and (
        existing["phase"] in CHAIN_PHASES
        or (existing["phase"] == "blocked" and existing.get("command_id") is None))
    if existing is not None:
        if existing["sha"] != clean_pins["sha"]:
            return block(existing, "identity-mismatch", False)
        if chain_journal:
            # Adopt a pre-dispatch chain journal: every field already present
            # must agree with the pins/receipt; absent follow fields are
            # enriched below in the same write that enters "following".
            conflict = (
                (existing.get("correlation_id") not in (None, correlation))
                or (existing.get("command_id") not in (None, command_id))
                or (existing.get("ci_run") is not None
                    and existing["ci_run"] != clean_pins["ci_run"])
                or (existing.get("ci_attempt") is not None
                    and existing["ci_attempt"] != clean_pins["ci_attempt"])
                or (existing.get("publisher_run") is not None
                    and existing["publisher_run"] != clean_pins["publisher_run"])
                or (existing.get("publisher_attempt") is not None
                    and existing["publisher_attempt"]
                    != clean_pins["publisher_attempt"])
                or (existing.get("bpr_run") is not None
                    and existing["bpr_run"] != clean_pins["publisher_run"])
                or (existing.get("bpr_attempt") is not None
                    and existing["bpr_attempt"]
                    != clean_pins["publisher_attempt"])
                or (existing.get("artifact_id") is not None
                    and existing["artifact_id"] != clean_pins["artifact_id"])
                or (existing.get("github_digest") is not None
                    and existing["github_digest"] != clean_pins["github_digest"])
                or (existing.get("artifact_digest") is not None
                    and existing["artifact_digest"] != clean_pins["github_digest"])
                or (zip_sha256 is not None and existing.get("zip_sha256") not in (None, zip_sha256))
                or (release_name is not None
                    and existing.get("release_name") not in (None, release_name))
                or (staged_runtime_digest is not None
                    and existing.get("staged_runtime_digest") not in (None, staged_runtime_digest)))
            if conflict:
                return block(existing, "identity-mismatch", False)
            known_staged = existing.get("staged_runtime_digest") or staged_runtime_digest
            if known_staged and expected_runtime_digest \
                    and known_staged != expected_runtime_digest:
                return block(existing, "digest-divergence", False)
            base = dict(existing)
            base.update({
                "correlation_id": correlation, "command_id": command_id,
                "ci_run": clean_pins["ci_run"],
                "ci_attempt": clean_pins["ci_attempt"],
                "publisher_run": clean_pins["publisher_run"],
                "publisher_attempt": clean_pins["publisher_attempt"],
                "artifact_id": clean_pins["artifact_id"],
                "github_digest": clean_pins["github_digest"],
                "bpr_run": existing.get("bpr_run") or clean_pins["publisher_run"],
                "bpr_attempt": (existing.get("bpr_attempt")
                                or clean_pins["publisher_attempt"]),
                "artifact_digest": (existing.get("artifact_digest")
                                    or clean_pins["github_digest"]),
                "zip_sha256": existing.get("zip_sha256") or zip_sha256,
                "release_name": existing.get("release_name") or release_name,
                "staged_runtime_digest": (existing.get("staged_runtime_digest")
                                          or staged_runtime_digest)})
        elif (existing["correlation_id"] != correlation
                or existing["command_id"] != command_id):
            return block(existing, "identity-mismatch", False)
        if ((existing.get("receipt_version") and receipt_version
                and existing["receipt_version"] != receipt_version)
                or (existing.get("receipt_sha256") and receipt_sha256
                    and existing["receipt_sha256"] != receipt_sha256)):
            return block(existing, "receipt-pin-mismatch", False)
        if not chain_journal:
            base = existing
        receipt_version = receipt_version or base.get("receipt_version")
        receipt_sha256 = receipt_sha256 or base.get("receipt_sha256")
        run_id = run_id if run_id is not None else base.get("run_id")
        run_attempt = run_attempt if run_attempt is not None else base.get("run_attempt")
    else:
        stamp = now_fn().astimezone(dt.timezone.utc).isoformat()
        base = {"schema": FOLLOW_JOURNAL_SCHEMA, "phase": "following",
                "resumable": True, "blocked_reason": None,
                "sha": clean_pins["sha"], "correlation_id": correlation,
                "command_id": command_id, "ci_run": clean_pins["ci_run"],
                "ci_attempt": clean_pins["ci_attempt"],
                "publisher_run": clean_pins["publisher_run"],
                "publisher_attempt": clean_pins["publisher_attempt"],
                "artifact_id": clean_pins["artifact_id"],
                "github_digest": clean_pins["github_digest"],
                "run_id": run_id, "run_attempt": run_attempt,
                "receipt_version": receipt_version,
                "receipt_sha256": receipt_sha256, "runtime_digest": None,
                "bpr_run": clean_pins["publisher_run"],
                "bpr_attempt": clean_pins["publisher_attempt"],
                "artifact_digest": clean_pins["github_digest"],
                "zip_sha256": zip_sha256, "release_name": release_name,
                "staged_runtime_digest": staged_runtime_digest,
                "created_at": stamp, "updated_at": stamp,
                "deployment_verified": False}
        write_follow_journal(journal, base)

    if existing is not None:
        if existing["phase"] == "closed":
            return summary("closed", "closed", False, None, base)
        if not chain_journal:
            # A chain journal adopted above has had no follow effect yet, so
            # there is nothing to reconcile; late journals keep the strict
            # resume-by-observation gate unchanged.
            reason = _resume_reason(existing=existing, reconcile_fn=reconcile_fn,
                                    store=store, receipt_version=receipt_version,
                                    receipt_sha256=receipt_sha256)
            if reason is not None:
                return block(base, reason, False)
    if base["phase"] != "closeout-intent":
        stamp = now_fn().astimezone(dt.timezone.utc).isoformat()
        base = _journal_update(
            base, stamp, phase="following", blocked_reason=None, resumable=True,
            receipt_version=receipt_version, receipt_sha256=receipt_sha256,
            run_id=run_id, run_attempt=run_attempt)
        write_follow_journal(journal, base)
    else:
        stamp = now_fn().astimezone(dt.timezone.utc).isoformat()
        base = _journal_update(base, stamp, receipt_version=receipt_version,
                               receipt_sha256=receipt_sha256, run_id=run_id,
                               run_attempt=run_attempt)
        write_follow_journal(journal, base)

    ssm = _load_ssm_module()
    try:
        follow_result = ssm.follow(
            ssm_client, command_id, target="production",
            timeout_seconds=timeout_seconds, interval_seconds=interval_seconds,
            sleeper=sleeper, monotonic=monotonic)
    except ValueError:
        return block(base, "follow-invalid-poll", False)
    if follow_result["state"] == "timeout":
        return block(base, "follow-timeout", True, follow_result=follow_result)
    if follow_result["state"] != "succeeded":
        reason = "follow-failed" if follow_result["state"] == "failed" else "follow-blocked"
        return block(base, reason, False, follow_result=follow_result)

    try:
        pub_version, pub_sha, pub_correlation, pub_reason = _extract_publication(
            follow_result)
    except Exception:
        return block(base, "receipt-observation-unavailable", True,
                     follow_result=follow_result)
    if pub_reason is not None:
        return block(base, pub_reason, False, follow_result=follow_result)
    if pub_correlation is not None and pub_correlation != correlation:
        return block(base, "receipt-pin-mismatch", False,
                     follow_result=follow_result)
    if pub_version is not None:
        if ((receipt_version and receipt_version != pub_version)
                or (receipt_sha256 and receipt_sha256 != pub_sha)):
            return block(base, "receipt-pin-mismatch", False,
                         follow_result=follow_result)
        receipt_version = receipt_version or pub_version
        receipt_sha256 = receipt_sha256 or pub_sha
    receipt_runtime = _extract_receipt_runtime(follow_result.get("stdout", ""))
    if receipt_runtime == "ambiguous":
        return block(base, "receipt-observation-ambiguous", False,
                     follow_result=follow_result)

    attested = base.get("runtime_digest")
    if not attested:
        stamp = now_fn().astimezone(dt.timezone.utc).isoformat()
        base = _journal_update(base, stamp, phase="attesting",
                               blocked_reason=None, resumable=True,
                               receipt_version=receipt_version,
                               receipt_sha256=receipt_sha256)
        write_follow_journal(journal, base)
        try:
            if observer is not None:
                observation = observer()
            else:
                observation = ssm.observe(
                    ssm_client, target="production",
                    plugin_files=plugin_files, grep_checks=grep_checks,
                    timeout_seconds=timeout_seconds,
                    interval_seconds=interval_seconds,
                    sleeper=sleeper, monotonic=monotonic)
        except Exception:
            return block(base, "attestation-failed", True,
                         follow_result=follow_result)
        attested = None
        if type(observation) is dict:
            attested = (observation.get("runtime_manifest_sha256")
                        or observation.get("runtime_digest"))
        if not isinstance(attested, str) or not _HEX64.fullmatch(attested):
            return block(base, "attestation-invalid", True,
                         follow_result=follow_result)
        stamp = now_fn().astimezone(dt.timezone.utc).isoformat()
        base = _journal_update(base, stamp, phase="attesting",
                               runtime_digest=attested,
                               receipt_version=receipt_version,
                               receipt_sha256=receipt_sha256)
        write_follow_journal(journal, base)

    expected = {value for value in (expected_runtime_digest, receipt_runtime) if value}
    if len(expected) > 1:
        return block(base, "digest-ambiguous", False,
                     follow_result=follow_result)
    if expected and attested not in expected:
        return block(base, "digest-divergence", False,
                     follow_result=follow_result)
    if not receipt_version or not receipt_sha256:
        return block(base, "receipt-pins-required", True,
                     follow_result=follow_result)

    stamp = now_fn().astimezone(dt.timezone.utc).isoformat()
    base = _journal_update(base, stamp, phase="closeout-intent",
                           blocked_reason=None, resumable=True,
                           receipt_version=receipt_version,
                           receipt_sha256=receipt_sha256,
                           runtime_digest=attested)
    write_follow_journal(journal, base)

    if closeout_execute is not None:
        execute_closeout = closeout_execute
    else:
        try:
            execute_closeout = _load_closeout_module().execute
        except Exception:
            return block(base, "closeout-unavailable", True,
                         follow_result=follow_result)
    try:
        result = execute_closeout(
            store=store, pins=clean_pins, dispatch_receipt=dispatch_receipt,
            receipt_version=receipt_version, receipt_sha256=receipt_sha256,
            runtime_digest=attested,
            started_at=started_at or dispatch_receipt.get("created"),
            now=now_fn(), ledger_client=ledger_client)
    except Exception as exc:
        return block(base, _blocked_tag(exc), True, follow_result=follow_result)
    if type(result) is not dict or result.get("state") != "closed":
        return block(base, "closeout-unverified", True,
                     follow_result=follow_result)
    if ((result.get("receipt_version") and result["receipt_version"] != receipt_version)
            or (result.get("receipt_sha256") and result["receipt_sha256"] != receipt_sha256)):
        return block(base, "closeout-conflict", True, follow_result=follow_result)
    stamp = now_fn().astimezone(dt.timezone.utc).isoformat()
    base = _journal_update(
        base, stamp, phase="closed", blocked_reason=None, resumable=False,
        receipt_version=result.get("receipt_version") or receipt_version,
        receipt_sha256=result.get("receipt_sha256") or receipt_sha256,
        runtime_digest=attested)
    write_follow_journal(journal, base)
    return summary("closed", "closed", False, None, base,
                   follow_result=follow_result, closeout_result=result)


# --- CD chain: BPR -> staging -> ready-to-dispatch (opt-in, operator-local) ---
# Pure orchestration with injected runners; nothing executes by default.
# ``bpr_dispatch(sha=...)`` and ``bpr_observe(sha=..., bpr_run=...,
# bpr_attempt=...)`` return a candidate dict (or None/list from observe):
# {bpr_run/publisher_run, bpr_attempt/publisher_attempt, artifact_id,
#  artifact_digest/github_digest, zip_sha256, source_commit/sha,
#  artifact_name, provenance}. ``staging(sha=..., zip_sha256=...,
# artifact_digest=..., artifact_id=...)`` returns {release_name,
# runtime_sha256/staged_runtime_digest}; ``staging_observe(sha=...,
# release_name=..., staged_runtime_digest=..., zip_sha256=...)`` returns
# such a dict when the staged dir already exists. ``staging_verify``
# returns a verify_runtime_release-shaped dict. ``policy_read()`` returns
# the currently repinned runtime digest (hex or sha256:hex, a dict with a
# runtime-digest key, or None); ``policy_repin(staged_runtime_digest=...,
# release_name=...)`` repins it. Intent phases are persisted BEFORE the
# corresponding effect and results after; resume adopts by observation
# and never re-dispatches a BPR run that already exists. Production
# dispatch stays ops-deploy.yml only: this chain stops at
# ready-to-dispatch and prints (never runs) its exact gh command.


def _first_present(row, keys):
    for key in keys:
        if row.get(key) not in (None, ""):
            return row.get(key)
    return None


def _norm_artifact_digest(value):
    if not isinstance(value, str):
        return None
    hexpart = value[7:] if value.startswith("sha256:") else value
    return "sha256:" + hexpart if _HEX64.fullmatch(hexpart) else None


def _norm_hex64(value):
    if not isinstance(value, str):
        return None
    hexpart = value[7:] if value.startswith("sha256:") else value
    return hexpart if _HEX64.fullmatch(hexpart) else None


def _unique_chain_candidate(raw, kind):
    if raw is None:
        return None, None
    if type(raw) is dict:
        return raw, None
    if isinstance(raw, (list, tuple)):
        if len(raw) == 0:
            return None, None
        if len(raw) == 1 and type(raw[0]) is dict:
            return raw[0], None
    return None, kind + "-observation-ambiguous"


def _clean_bpr_candidate(row, *, sha):
    """Validate one BPR candidate; (clean, reason, complete)."""
    if type(row) is not dict:
        return None, "bpr-result-invalid", False
    source = _first_present(row, ("source_commit", "sha", "commit"))
    if source is not None and source != sha:
        return None, "bpr-source-mismatch", False
    bpr_run = _first_present(row, ("bpr_run", "publisher_run", "builder_run_id",
                                   "run_id", "publisher_run_id"))
    bpr_attempt = _first_present(row, ("bpr_attempt", "publisher_attempt",
                                       "builder_run_attempt", "run_attempt",
                                       "publisher_run_attempt", "attempt"))
    if (bpr_run is None) != (bpr_attempt is None) \
            or (bpr_run is not None
                and not (_positive(bpr_run) and _positive(bpr_attempt))):
        return None, "bpr-result-invalid", False
    artifact_id = _first_present(row, ("artifact_id", "github_artifact_id",
                                       "expected_artifact_id"))
    if artifact_id is not None and not _positive(artifact_id):
        return None, "bpr-result-invalid", False
    digest_raw = _first_present(row, ("artifact_digest", "github_digest",
                                      "expected_github_digest",
                                      "github_artifact_sha256", "digest"))
    artifact_digest = _norm_artifact_digest(digest_raw) if digest_raw else None
    if digest_raw and artifact_digest is None:
        return None, "bpr-result-invalid", False
    zip_raw = _first_present(row, ("zip_sha256", "artifact_sha256",
                                   "release_sha256", "bpr_artifact_sha256"))
    zip_sha256 = _norm_hex64(zip_raw) if zip_raw else None
    if zip_raw and zip_sha256 is None:
        return None, "bpr-result-invalid", False
    name = _first_present(row, ("artifact_name", "github_artifact_name"))
    if name is not None:
        try:
            pattern = _load_bpr_provenance_module().ARTIFACT_NAME
        except Exception:
            pattern = _BPR_ARTIFACT_NAME
        match = pattern.fullmatch(name) if isinstance(name, str) else None
        if match is None or match.group(1) != sha \
                or (bpr_run is not None and int(match.group(2)) != bpr_run) \
                or (bpr_attempt is not None and int(match.group(3)) != bpr_attempt):
            return None, "bpr-artifact-name-invalid", False
    provenance = row.get("provenance")
    if provenance is not None:
        if type(provenance) is not dict:
            return None, "bpr-provenance-invalid", False
        try:
            module = _load_bpr_provenance_module()
        except Exception:
            module = None
        if module is None:
            if provenance.get("source_commit") != sha:
                return None, "bpr-provenance-invalid", False
        else:
            try:
                module._validate_provenance(provenance)
            except Exception:
                return None, "bpr-provenance-invalid", False
            builder = provenance.get("builder") or {}
            artifact = provenance.get("artifact") or {}
            if provenance.get("source_commit") != sha \
                    or (bpr_run is not None and builder.get("run_id") != bpr_run) \
                    or (bpr_attempt is not None
                        and builder.get("run_attempt") != bpr_attempt) \
                    or (zip_sha256 is not None
                        and artifact.get("sha256") != zip_sha256):
                return None, "bpr-provenance-invalid", False
    clean = {"bpr_run": bpr_run, "bpr_attempt": bpr_attempt,
             "artifact_id": artifact_id, "artifact_digest": artifact_digest,
             "zip_sha256": zip_sha256}
    complete = all(value is not None for value in clean.values())
    return clean, None, complete


def _clean_staging_candidate(row, *, sha, zip_sha256=None):
    """Validate one staged candidate; (clean, reason)."""
    if type(row) is not dict:
        return None, "staging-result-invalid"
    source = _first_present(row, ("source_commit", "sha", "commit"))
    if source is not None and source != sha:
        return None, "staging-source-mismatch"
    release_name = _first_present(row, ("release_name", "release", "name"))
    staged_raw = _first_present(row, ("staged_runtime_digest", "runtime_sha256",
                                      "runtime_digest"))
    staged = _norm_hex64(staged_raw) if staged_raw else None
    if staged_raw and staged is None:
        return None, "staging-result-invalid"
    if release_name is not None:
        if not isinstance(release_name, str) \
                or not _RELEASE_NAME.fullmatch(release_name):
            return None, "staging-release-invalid"
        if not release_name.startswith(sha + "-"):
            return None, "staging-source-mismatch"
        if staged is None:
            staged = release_name.rsplit("-", 1)[-1]
        elif release_name.rsplit("-", 1)[-1] != staged:
            return None, "staging-runtime-divergence"
    cand_zip_raw = _first_present(row, ("zip_sha256", "bpr_artifact_sha256",
                                        "artifact_sha256"))
    if cand_zip_raw and zip_sha256:
        if _norm_hex64(cand_zip_raw) != zip_sha256:
            return None, "artifact-digest-divergence"
    path = _first_present(row, ("path", "release_dir"))
    return {"release_name": release_name, "staged_runtime_digest": staged,
            "path": path}, None


def _observed_digest(raw):
    """Normalize a policy/verify observation to hex64 (None when absent)."""
    if raw is None:
        return None, True
    if isinstance(raw, str):
        digest = _norm_hex64(raw)
        return digest, digest is not None
    if type(raw) is dict:
        value = _first_present(raw, ("runtime_sha256", "runtime_digest",
                                     "staged_runtime_digest", "manifest_sha256",
                                     "policy_runtime_digest",
                                     "expected_runtime_digest"))
        if value is None:
            return None, True
        digest = _norm_hex64(value)
        return digest, digest is not None
    return None, False


def _verify_staged(candidate, *, sha, verify_fn):
    """Verify a staged dir via injected/default verify; (reason, resumable)."""
    if verify_fn is not None:
        try:
            raw = verify_fn(release_name=candidate.get("release_name"),
                            staged_runtime_digest=candidate.get(
                                "staged_runtime_digest"), sha=sha)
        except Exception:
            return "staging-verify-unavailable", True
    else:
        path = candidate.get("path")
        if not path:
            return "staging-verify-unavailable", True
        try:
            raw = _load_runtime_layer_module().verify_runtime_release(Path(path))
        except Exception:
            return "staging-verify-unavailable", True
    digest, valid = _observed_digest(raw)
    if not valid or digest is None:
        return "staging-verify-invalid", False
    if digest != candidate.get("staged_runtime_digest"):
        return "staging-verify-divergence", False
    if type(raw) is dict and raw.get("source_commit") not in (None, sha):
        return "staging-verify-divergence", False
    return None, False


def dispatch_handoff_command(*, sha, bpr_run=None, bpr_attempt=None,
                             artifact_id=None, artifact_digest=None):
    """Exact operator command for ops-deploy.yml; printed, never executed."""
    def _value(value, placeholder):
        return str(value) if value is not None else placeholder
    return ["gh", "workflow", "run", ADAPTERS["production"]["workflow"],
            "--repo", CHAIN_REPO, "--ref", "main",
            "-f", "source=" + sha, "-f", "target=production",
            "-f", "publisher_run=" + _value(bpr_run, "<bpr_run>"),
            "-f", "publisher_attempt=" + _value(bpr_attempt, "<bpr_attempt>"),
            "-f", "expected_artifact_id=" + _value(artifact_id, "<artifact_id>"),
            "-f", "expected_github_digest="
            + _value(artifact_digest, "<sha256:...>"),
            "-f", "authorization=<operator-phrase>",
            "-f", "dispatch=false"]


def _chain_summary(*, state, phase, resumable, reason, base, plan=None):
    summary = {"schema": CHAIN_SCHEMA, "state": state, "phase": phase,
               "resumable": resumable, "reason": reason,
               "sha": base.get("sha"),
               "bpr_run": base.get("bpr_run"),
               "bpr_attempt": base.get("bpr_attempt"),
               "artifact_id": base.get("artifact_id"),
               "artifact_digest": base.get("artifact_digest"),
               "zip_sha256": base.get("zip_sha256"),
               "release_name": base.get("release_name"),
               "staged_runtime_digest": base.get("staged_runtime_digest"),
               "deployment_verified": False}
    if state in ("ready-to-dispatch", "dry-run") or phase == "ready-to-dispatch":
        summary["dispatch_command"] = dispatch_handoff_command(
            sha=base.get("sha"), bpr_run=base.get("bpr_run"),
            bpr_attempt=base.get("bpr_attempt"),
            artifact_id=base.get("artifact_id"),
            artifact_digest=base.get("artifact_digest"))
    if plan is not None:
        summary["plan"] = plan
    return summary


def _bpr_fields_complete(row):
    return all(row.get(key) is not None for key in
               ("bpr_run", "bpr_attempt", "artifact_id", "artifact_digest",
                "zip_sha256"))


def run_cd_chain(*, sha, journal_path, execute_chain=False,
                 expected_artifact_digest=None, expected_zip_sha256=None,
                 bpr_dispatch=None, bpr_observe=None,
                 staging=None, staging_observe=None, staging_verify=None,
                 policy_read=None, policy_repin=None, now_fn=None):
    """Chain BPR -> staging -> ready-to-dispatch over the operator journal.

    Default is a dry-run plan (no runner calls, no journal writes).
    With ``execute_chain=True`` the injected runners perform the effects:
    intent is persisted before BPR dispatch and before staging promotion,
    results after verification. On resume, an existing BPR run is adopted
    by observation without re-dispatch, and an already staged dir is
    verified and only the policy repin is completed when missing. Zero or
    multiple ambiguous observations block. The chain always stops at
    ready-to-dispatch; production dispatch remains ops-deploy.yml.
    """
    now_fn = now_fn or (lambda: dt.datetime.now(dt.timezone.utc))
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise ValueError("invalid-source-sha")
    if expected_artifact_digest is not None:
        expected_artifact_digest = _norm_artifact_digest(expected_artifact_digest)
        if expected_artifact_digest is None:
            raise ValueError("invalid-expected-artifact-digest")
    if expected_zip_sha256 is not None:
        expected_zip_sha256 = _norm_hex64(expected_zip_sha256)
        if expected_zip_sha256 is None:
            raise ValueError("invalid-expected-zip-sha256")
    journal = Path(journal_path)
    existing = None
    if journal.exists():
        try:
            existing = read_follow_journal(journal)
        except (OSError, ValueError, TypeError):
            return _chain_summary(
                state="blocked", phase="blocked", resumable=False,
                reason="journal-invalid", base={"sha": sha})
    if existing is not None and existing["sha"] != sha and not execute_chain:
        return _chain_summary(state="blocked", phase=existing["phase"],
                              resumable=False, reason="identity-mismatch",
                              base=existing)
    plan = {"phases": list(CHAIN_PHASES) + ["following", "attesting",
                                            "closeout-intent", "closed"],
            "bpr_dispatch_command": ["gh", "workflow", "run", BPR_WORKFLOW,
                                     "--repo", CHAIN_REPO, "--ref", "main",
                                     "-f", "source_commit=" + sha],
            "staging": "bakata_composite_rollforward.stage_rollforward "
                       "via the injected staging runner",
            "dispatch_handoff_command": dispatch_handoff_command(
                sha=sha,
                bpr_run=existing.get("bpr_run") if existing else None,
                bpr_attempt=existing.get("bpr_attempt") if existing else None,
                artifact_id=existing.get("artifact_id") if existing else None,
                artifact_digest=(existing.get("artifact_digest")
                                 if existing else None))}
    if not execute_chain:
        base = existing if existing is not None else {"sha": sha,
                                                      "bpr_run": None,
                                                      "bpr_attempt": None,
                                                      "artifact_id": None,
                                                      "artifact_digest": None,
                                                      "zip_sha256": None,
                                                      "release_name": None,
                                                      "staged_runtime_digest": None}
        return _chain_summary(state="dry-run",
                              phase=existing["phase"] if existing else "bpr-intent",
                              resumable=True, reason=None, base=base, plan=plan)

    def block(reason, resumable, **changes):
        nonlocal base
        stamp = now_fn().astimezone(dt.timezone.utc).isoformat()
        base = _journal_update(base, stamp, phase="blocked",
                               blocked_reason=reason, resumable=resumable,
                               **changes)
        write_follow_journal(journal, base)
        return _chain_summary(state="blocked", phase="blocked",
                              resumable=resumable, reason=reason, base=base)

    def advance(phase, **changes):
        nonlocal base
        stamp = now_fn().astimezone(dt.timezone.utc).isoformat()
        base = _journal_update(base, stamp, phase=phase, blocked_reason=None,
                               resumable=True, **changes)
        write_follow_journal(journal, base)
        return base

    def diverge_expected(clean):
        if expected_artifact_digest is not None \
                and clean.get("artifact_digest") != expected_artifact_digest:
            return True
        if expected_zip_sha256 is not None \
                and clean.get("zip_sha256") != expected_zip_sha256:
            return True
        return False

    if existing is not None and existing["sha"] != sha:
        if (existing["phase"] in ("following", "attesting", "closeout-intent", "closed")
                or (existing["phase"] == "blocked"
                    and existing.get("command_id") is not None)):
            return _chain_summary(state="blocked", phase=existing["phase"],
                                  resumable=False, reason="identity-mismatch",
                                  base=existing)
        base = existing
        return block("identity-mismatch", False)
    if existing is None:
        stamp = now_fn().astimezone(dt.timezone.utc).isoformat()
        base = {"schema": FOLLOW_JOURNAL_SCHEMA, "phase": "bpr-intent",
                "resumable": True, "blocked_reason": None, "sha": sha,
                "correlation_id": None, "command_id": None,
                "ci_run": None, "ci_attempt": None,
                "publisher_run": None, "publisher_attempt": None,
                "artifact_id": None, "github_digest": None,
                "run_id": None, "run_attempt": None,
                "receipt_version": None, "receipt_sha256": None,
                "runtime_digest": None, "bpr_run": None, "bpr_attempt": None,
                "artifact_digest": None, "zip_sha256": None,
                "release_name": None, "staged_runtime_digest": None,
                "created_at": stamp, "updated_at": stamp,
                "deployment_verified": False}
        write_follow_journal(journal, base)
    else:
        base = existing
    if base["phase"] == "closed":
        return _chain_summary(state="closed", phase="closed", resumable=False,
                              reason=None, base=base)
    if base["phase"] == "ready-to-dispatch":
        if diverge_expected(base):
            return block("artifact-digest-divergence", False)
        return _chain_summary(state="ready-to-dispatch",
                              phase="ready-to-dispatch", resumable=True,
                              reason=None, base=base)
    if base["phase"] in ("following", "attesting", "closeout-intent") \
            or (base["phase"] == "blocked" and base.get("command_id") is not None):
        # Already past dispatch: --follow-closeout owns this journal now;
        # the chain must not downgrade it. Report without rewriting it.
        return _chain_summary(state="blocked", phase=base["phase"],
                              resumable=False, reason="follow-already-started",
                              base=base)
    if _bpr_fields_complete(base) and diverge_expected(base):
        return block("artifact-digest-divergence", False)

    if not _bpr_fields_complete(base):
        if existing is not None:
            if bpr_observe is None:
                return block("resume-observation-unavailable", True)
            try:
                raw = bpr_observe(sha=sha, bpr_run=base.get("bpr_run"),
                                  bpr_attempt=base.get("bpr_attempt"))
            except Exception:
                return block("bpr-observe-unavailable", True)
            candidate, reason = _unique_chain_candidate(raw, "bpr")
            if reason is not None:
                return block(reason, False)
            if candidate is None:
                return block("resume-observation-absent", True)
            clean, reason, complete = _clean_bpr_candidate(candidate, sha=sha)
            if reason is not None:
                return block(reason, False)
            if not complete:
                return block("bpr-result-pending", True,
                             bpr_run=clean["bpr_run"] or base.get("bpr_run"),
                             bpr_attempt=(clean["bpr_attempt"]
                                          or base.get("bpr_attempt")),
                             publisher_run=(clean["bpr_run"]
                                            or base.get("publisher_run")),
                             publisher_attempt=(clean["bpr_attempt"]
                                                or base.get("publisher_attempt")),
                             artifact_id=(clean["artifact_id"]
                                          or base.get("artifact_id")),
                             artifact_digest=(clean["artifact_digest"]
                                              or base.get("artifact_digest")),
                             github_digest=(clean["artifact_digest"]
                                            or base.get("github_digest")),
                             zip_sha256=(clean["zip_sha256"]
                                         or base.get("zip_sha256")))
            if diverge_expected(clean):
                return block("artifact-digest-divergence", False,
                             bpr_run=clean["bpr_run"],
                             bpr_attempt=clean["bpr_attempt"])
            advance("bpr-result", bpr_run=clean["bpr_run"],
                    bpr_attempt=clean["bpr_attempt"],
                    publisher_run=clean["bpr_run"],
                    publisher_attempt=clean["bpr_attempt"],
                    artifact_id=clean["artifact_id"],
                    artifact_digest=clean["artifact_digest"],
                    github_digest=clean["artifact_digest"],
                    zip_sha256=clean["zip_sha256"])
        else:
            if bpr_dispatch is None:
                return block("bpr-dispatch-unavailable", True)
            try:
                raw = bpr_dispatch(sha=sha)
            except Exception as exc:
                return block(_blocked_tag(exc), True)
            candidate, reason = _unique_chain_candidate(raw, "bpr")
            if reason is not None:
                return block(reason, False)
            if candidate is None:
                return block("bpr-result-pending", True)
            clean, reason, complete = _clean_bpr_candidate(candidate, sha=sha)
            if reason is not None:
                return block(reason, False)
            if not complete:
                return block("bpr-result-pending", True,
                             bpr_run=clean["bpr_run"],
                             bpr_attempt=clean["bpr_attempt"],
                             publisher_run=clean["bpr_run"],
                             publisher_attempt=clean["bpr_attempt"],
                             artifact_id=clean["artifact_id"],
                             artifact_digest=clean["artifact_digest"],
                             github_digest=clean["artifact_digest"],
                             zip_sha256=clean["zip_sha256"])
            if diverge_expected(clean):
                return block("artifact-digest-divergence", False,
                             bpr_run=clean["bpr_run"],
                             bpr_attempt=clean["bpr_attempt"])
            advance("bpr-result", bpr_run=clean["bpr_run"],
                    bpr_attempt=clean["bpr_attempt"],
                    publisher_run=clean["bpr_run"],
                    publisher_attempt=clean["bpr_attempt"],
                    artifact_id=clean["artifact_id"],
                    artifact_digest=clean["artifact_digest"],
                    github_digest=clean["artifact_digest"],
                    zip_sha256=clean["zip_sha256"])

    if base["phase"] == "bpr-result":
        advance("staging-intent")
    staged = None
    if staging_observe is not None:
        try:
            raw = staging_observe(
                sha=sha, release_name=base.get("release_name"),
                staged_runtime_digest=base.get("staged_runtime_digest"),
                zip_sha256=base.get("zip_sha256"))
        except Exception:
            return block("staging-observe-unavailable", True)
        candidate, reason = _unique_chain_candidate(raw, "staging")
        if reason is not None:
            return block(reason, False)
        if candidate is not None:
            staged, reason = _clean_staging_candidate(
                candidate, sha=sha, zip_sha256=base.get("zip_sha256"))
            if reason is not None:
                return block(reason, False)
            if staged["release_name"] is None or staged["staged_runtime_digest"] is None:
                return block("staging-observation-incomplete", True)
    if staged is not None:
        if (base.get("release_name") not in (None, staged["release_name"])
                or base.get("staged_runtime_digest") not in (None, staged["staged_runtime_digest"])):
            return block("staging-observation-divergence", False)
        reason, resumable = _verify_staged(staged, sha=sha,
                                           verify_fn=staging_verify)
        if reason is not None:
            return block(reason, resumable)
        if base["phase"] != "staging-result" \
                or base.get("release_name") != staged["release_name"] \
                or base.get("staged_runtime_digest") != staged["staged_runtime_digest"]:
            advance("staging-result", release_name=staged["release_name"],
                    staged_runtime_digest=staged["staged_runtime_digest"])
    else:
        if base.get("release_name") or base.get("staged_runtime_digest"):
            return block("staging-observation-absent", True)
        if staging is None:
            return block("staging-unavailable", True)
        if base["phase"] != "staging-intent":
            advance("staging-intent")
        try:
            raw = staging(sha=sha, zip_sha256=base.get("zip_sha256"),
                          artifact_digest=base.get("artifact_digest"),
                          artifact_id=base.get("artifact_id"))
        except Exception as exc:
            return block(_blocked_tag(exc), True)
        candidate, reason = _unique_chain_candidate(raw, "staging")
        if reason is not None:
            return block(reason, False)
        if candidate is None:
            return block("staging-result-pending", True)
        staged, reason = _clean_staging_candidate(
            candidate, sha=sha, zip_sha256=base.get("zip_sha256"))
        if reason is not None:
            return block(reason, False)
        if staged["release_name"] is None or staged["staged_runtime_digest"] is None:
            return block("staging-result-incomplete", True)
        reason, resumable = _verify_staged(staged, sha=sha,
                                           verify_fn=staging_verify)
        if reason is not None:
            return block(reason, resumable)
        advance("staging-result", release_name=staged["release_name"],
                staged_runtime_digest=staged["staged_runtime_digest"])

    staged_digest = base.get("staged_runtime_digest")
    if policy_read is not None:
        try:
            raw = policy_read()
        except Exception:
            return block("staging-policy-unavailable", True)
        current, valid = _observed_digest(raw)
        if not valid:
            return block("staging-policy-invalid", False)
        if current != staged_digest:
            if policy_repin is None:
                return block("staging-policy-divergence", False)
            try:
                policy_repin(staged_runtime_digest=staged_digest,
                             release_name=base.get("release_name"))
            except Exception as exc:
                return block(_blocked_tag(exc), True)
            try:
                raw = policy_read()
            except Exception:
                return block("staging-policy-unavailable", True)
            current, valid = _observed_digest(raw)
            if not valid:
                return block("staging-policy-invalid", False)
            if current != staged_digest:
                return block("staging-policy-divergence", False)
    advance("ready-to-dispatch")
    return _chain_summary(state="ready-to-dispatch", phase="ready-to-dispatch",
                          resumable=True, reason=None, base=base)


def _gh_run(argv, runner):
    try:
        result = runner(argv, capture_output=True, text=True, timeout=120,
                        check=False)
    except Exception:
        raise ValueError("gh-unavailable") from None
    if getattr(result, "returncode", 1) != 0:
        raise ValueError("gh-command-failed")
    return getattr(result, "stdout", "") or ""


def _gh_json(argv, runner):
    output = _gh_run(argv, runner)
    try:
        return json.loads(output)
    except Exception:
        raise ValueError("gh-output-invalid") from None


def _gh_bpr_dispatch(*, sha, runner=None):
    """Real BPR dispatch (execute-chain only); run id adopted on resume."""
    runner = runner or subprocess.run
    _gh_run(["gh", "workflow", "run", BPR_WORKFLOW, "--repo", CHAIN_REPO,
             "--ref", "main", "-f", "source_commit=" + sha], runner)
    return {"source_commit": sha}


def _gh_bpr_observe(*, sha, bpr_run=None, bpr_attempt=None,
                    download_dir=None, runner=None):
    """Real BPR observation by saved run id or source-encoded run name."""
    runner = runner or subprocess.run
    payload = _gh_json(
        ["gh", "run", "list", "--repo", CHAIN_REPO, "--workflow", BPR_WORKFLOW,
         "--limit", "50",
         "--json", "databaseId,attempt,displayTitle,headSha,status,conclusion,event,headBranch"],
        runner)
    runs = payload if isinstance(payload, list) else []
    matched = []
    for row in runs:
        if type(row) is not dict:
            continue
        if bpr_run is not None:
            if row.get("databaseId") != bpr_run:
                continue
            if bpr_attempt is not None and row.get("attempt") not in (None, bpr_attempt):
                continue
        elif not str(row.get("displayTitle") or "").endswith(sha):
            continue
        matched.append(row)
    candidates, pending = [], []
    for row in matched:
        run_id = row.get("databaseId")
        attempt = row.get("attempt") or bpr_attempt or 1
        if row.get("status") != "completed" or row.get("conclusion") != "success":
            pending.append({"bpr_run": run_id, "bpr_attempt": attempt,
                            "source_commit": sha})
            continue
        payload = _gh_json(
            ["gh", "api", f"repos/{CHAIN_REPO}/actions/runs/{run_id}/artifacts"],
            runner)
        artifacts = payload.get("artifacts") if type(payload) is dict else None
        for artifact in artifacts or []:
            if type(artifact) is not dict:
                continue
            match = _BPR_ARTIFACT_NAME.fullmatch(str(artifact.get("name") or ""))
            if match is None or match.group(1) != sha \
                    or int(match.group(2)) != run_id \
                    or int(match.group(3)) != attempt:
                continue
            size = artifact.get("size_in_bytes")
            workflow_run = artifact.get("workflow_run")
            if artifact.get("expired") is not False \
                    or type(size) is not int or not 0 < size <= 64 * 1024 * 1024 \
                    or not isinstance(workflow_run, dict) \
                    or workflow_run.get("id") != run_id:
                continue
            candidate = {"bpr_run": run_id, "bpr_attempt": attempt,
                         "artifact_id": artifact.get("id"),
                         "artifact_digest": artifact.get("digest"),
                         "source_commit": sha,
                         "artifact_name": artifact.get("name"),
                         "zip_sha256": None}
            if download_dir is not None:
                dest = Path(download_dir)
                dest.mkdir(parents=True, exist_ok=True)
                _gh_run(["gh", "run", "download", str(run_id), "--repo",
                         CHAIN_REPO, "--name", artifact["name"], "--dir",
                         str(dest)], runner)
                zip_path = dest / "bakata-release.zip"
                prov_path = dest / "provenance.json"
                if zip_path.is_file():
                    candidate["zip_sha256"] = hashlib.sha256(
                        zip_path.read_bytes()).hexdigest()
                if prov_path.is_file():
                    try:
                        module = _load_bpr_provenance_module()
                        pairs = getattr(module, "_unique_pairs", None)
                        candidate["provenance"] = json.loads(
                            prov_path.read_text(encoding="utf-8"),
                            object_pairs_hook=pairs)
                    except (OSError, ValueError, TypeError):
                        candidate["provenance"] = None
            candidates.append(candidate)
    if candidates:
        return candidates
    return pending[0] if len(pending) == 1 else pending


def _observed_staged(*, stage_root, release_name):
    """Real staging observation: the named staged dir is present or absent."""
    if not stage_root or not release_name:
        return None
    dest = Path(stage_root) / release_name
    if not dest.is_dir():
        return None
    return {"release_name": release_name,
            "staged_runtime_digest": release_name.rsplit("-", 1)[-1],
            "path": str(dest)}


def _rollforward_staging(*, previous, previous_digest, artifact, stage_root):
    """Real staging runner over bakata_composite_rollforward (existing)."""
    def staging(*, sha, zip_sha256, artifact_digest, artifact_id):
        result = _load_rollforward_module().stage_rollforward(
            previous=previous, previous_digest=previous_digest,
            artifact=artifact, artifact_digest=zip_sha256, commit=sha,
            stage_root=stage_root)
        return {"release_name": result["release_name"],
                "runtime_sha256": result["runtime_sha256"],
                "path": str(Path(stage_root) / result["release_name"])}
    return staging


def _policy_file_read(path):
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError:
        return "__policy_invalid__"
    try:
        row = json.loads(text)
    except (ValueError, TypeError):
        return "__policy_invalid__"
    if type(row) is not dict or set(row) != {"runtime_sha256", "release_name"}:
        return "__policy_invalid__"
    return row.get("runtime_sha256")


def _policy_file_repin(path, *, staged_runtime_digest, release_name):
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(dest.parent), prefix=".bakata-policy-",
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"runtime_sha256": staged_runtime_digest,
                       "release_name": release_name}, stream, sort_keys=True)
            stream.write("\n")
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _run_chain_cli(args):
    """Real wiring for --chain; dry-run by default, effects only with flag."""
    if not args.execute_chain:
        summary = run_cd_chain(
            sha=args.source, journal_path=args.journal, execute_chain=False,
            expected_artifact_digest=args.expected_artifact_digest,
            expected_zip_sha256=args.expected_zip_sha256)
        print(json.dumps(summary, sort_keys=True))
        return 0 if summary["state"] in ("dry-run", "ready-to-dispatch") else 2
    if not all((args.previous, args.previous_digest, args.artifact_zip,
                args.stage_root, args.bpr_download_dir)):
        print(json.dumps({"state": "blocked", "phase": "blocked",
                          "reason": "staging-inputs-required"},
                         sort_keys=True))
        return 2
    try:
        if args.policy_file is not None:
            _reject_output_collision(args.policy_file,
                                     (args.journal, args.artifact_zip))
        _reject_output_collision(args.artifact_zip, (args.journal,))
        if args.output is not None:
            _reject_output_collision(
                args.output, (args.journal, args.policy_file, args.artifact_zip))
    except ValueError:
        print(json.dumps({"state": "blocked", "phase": "blocked",
                          "reason": "output-collides-state"}, sort_keys=True))
        return 2
    policy_read = policy_repin = None
    if args.policy_file is not None:
        policy_read = lambda: _policy_file_read(args.policy_file)  # noqa: E731
        def policy_repin(*, staged_runtime_digest, release_name):
            _policy_file_repin(args.policy_file,
                               staged_runtime_digest=staged_runtime_digest,
                               release_name=release_name)
    summary = run_cd_chain(
        sha=args.source, journal_path=args.journal, execute_chain=True,
        expected_artifact_digest=args.expected_artifact_digest,
        expected_zip_sha256=args.expected_zip_sha256,
        bpr_dispatch=lambda sha: _gh_bpr_dispatch(sha=sha),
        bpr_observe=lambda sha, bpr_run, bpr_attempt: _gh_bpr_observe(
            sha=sha, bpr_run=bpr_run, bpr_attempt=bpr_attempt,
            download_dir=args.bpr_download_dir),
        staging=_rollforward_staging(
            previous=args.previous, previous_digest=args.previous_digest,
            artifact=args.artifact_zip, stage_root=args.stage_root),
        staging_observe=lambda sha, release_name, staged_runtime_digest,
        zip_sha256: _observed_staged(stage_root=args.stage_root,
                                     release_name=release_name),
        policy_read=policy_read, policy_repin=policy_repin)
    if args.output is not None:
        _write_operator_output(args.output, summary)
    print(json.dumps({"state": summary["state"], "phase": summary["phase"],
                      "reason": summary["reason"], "sha": summary["sha"],
                      "bpr_run": summary["bpr_run"],
                      "bpr_attempt": summary["bpr_attempt"],
                      "artifact_id": summary["artifact_id"],
                      "release_name": summary["release_name"],
                      "staged_runtime_digest": summary["staged_runtime_digest"],
                      "dispatch_command": summary.get("dispatch_command")},
                     sort_keys=True))
    return 0 if summary["state"] == "ready-to-dispatch" else 2


def _reject_output_collision(output, protected):
    """Refuse an operator output path that would overwrite resume state."""
    target = Path(output).resolve()
    for other in protected:
        if other is not None and target == Path(other).resolve():
            raise ValueError("output-collides-state")


def _write_operator_output(path, summary):
    """Write the operator summary with restrictive permissions."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(summary, stream, sort_keys=True, indent=2)
        stream.write("\n")


def _run_follow_closeout_cli(args):
    """Real-client wiring for --follow-closeout; never dispatches."""
    import boto3
    dispatch_module = _load_dispatch_module()
    closeout_module = _load_closeout_module()
    ssm = _load_ssm_module()
    _ensure_import_paths()
    import release_dispatch_latch as latch
    plan = dispatch_module.load_plan(args.plan)
    pins = dispatch_module.pins(plan)
    dispatch_receipt = json.loads(
        Path(args.dispatch_receipt).read_text(encoding="utf-8"))
    sts = boto3.Session(region_name=REGION).client("sts")
    credentials = closeout_module._assume(
        sts, closeout_module.CLOSEOUT_ROLE, "bco-closeout")
    s3 = boto3.Session(
        aws_access_key_id=credentials["AccessKeyId"],
        aws_secret_access_key=credentials["SecretAccessKey"],
        aws_session_token=credentials["SessionToken"]).client("s3")
    if args.output is not None:
        _reject_output_collision(
            args.output, (args.journal, args.dispatch_receipt, args.plan))
    grep_checks = []
    for text in args.grep_checks:
        path, sep, literal = str(text).partition("=")
        if not sep:
            raise ValueError("invalid-grep-check")
        grep_checks.append((path, literal))
    summary = follow_and_closeout(
        pins=pins, dispatch_receipt=dispatch_receipt, journal_path=args.journal,
        receipt_version=args.receipt_version, receipt_sha256=args.receipt_sha256,
        expected_runtime_digest=args.expected_runtime_digest,
        run_id=args.run_id, run_attempt=args.run_attempt,
        started_at=args.started_at, ssm_client=ssm.ssm_client(),
        store=latch.DispatchLatch(s3), plugin_files=args.plugin_files,
        grep_checks=grep_checks, timeout_seconds=args.follow_timeout_seconds,
        interval_seconds=args.follow_interval_seconds)
    if args.output is not None:
        _write_operator_output(args.output, summary)
    print(json.dumps({"state": summary["state"], "phase": summary["phase"],
                      "command_id": summary["command_id"],
                      "correlation_id": summary["correlation_id"],
                      "reason": summary["reason"]}, sort_keys=True))
    return 0 if summary["state"] == "closed" else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--authorization")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--ssm-rehearsal-output", type=Path)
    # Opt-in resumable follow -> attestation -> closeout. Default stays
    # the request/rehearsal CLI above; this mode never dispatches.
    parser.add_argument("--follow-closeout", action="store_true")
    parser.add_argument("--journal", type=Path)
    parser.add_argument("--dispatch-receipt", type=Path)
    parser.add_argument("--receipt-version")
    parser.add_argument("--receipt-sha256")
    parser.add_argument("--expected-runtime-digest")
    parser.add_argument("--plugin-file", action="append", default=[],
                        dest="plugin_files")
    parser.add_argument("--grep-check", action="append", default=[],
                        dest="grep_checks", help="repo-relative plugin path=literal")
    parser.add_argument("--follow-timeout-seconds", type=int, default=900)
    parser.add_argument("--follow-interval-seconds", type=int, default=5)
    parser.add_argument("--run-id", type=int)
    parser.add_argument("--run-attempt", type=int)
    parser.add_argument("--started-at")
    # Opt-in CD chain BPR -> staging -> ready-to-dispatch. Dry-run by
    # default; --execute-chain is the only path that runs injected
    # real runners (gh BPR dispatch, rollforward staging). It never
    # dispatches production: that stays ops-deploy.yml, printed only.
    parser.add_argument("--chain", action="store_true")
    parser.add_argument("--execute-chain", action="store_true")
    parser.add_argument("--source", help="candidate SHA for --chain")
    parser.add_argument("--expected-artifact-digest")
    parser.add_argument("--expected-zip-sha256")
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--previous-digest")
    parser.add_argument("--artifact-zip", type=Path)
    parser.add_argument("--stage-root", type=Path)
    parser.add_argument("--policy-file", type=Path)
    parser.add_argument("--bpr-download-dir", type=Path)
    args = parser.parse_args(argv)
    if args.chain and args.follow_closeout:
        parser.error("--chain and --follow-closeout are separate modes")
    if args.execute_chain and not args.chain:
        parser.error("--execute-chain requires --chain")
    if args.chain:
        if args.source is None or args.journal is None:
            parser.error("--chain requires --source and --journal")
        try:
            return _run_chain_cli(args)
        except Exception as exc:
            print(json.dumps({"state": "blocked", "phase": "blocked",
                              "reason": _blocked_tag(exc)[:64]}, sort_keys=True))
            return 2
    if args.follow_closeout:
        if args.plan is None or args.journal is None or args.dispatch_receipt is None:
            parser.error("--follow-closeout requires --plan, --dispatch-receipt "
                         "and --journal")
        try:
            return _run_follow_closeout_cli(args)
        except Exception as exc:
            print(json.dumps({"state": "blocked", "phase": "blocked",
                              "reason": _blocked_tag(exc)[:64]}, sort_keys=True))
            return 2
    if (args.journal is not None or args.dispatch_receipt is not None
            or args.plugin_files or args.grep_checks):
        parser.error("--journal/--dispatch-receipt require --follow-closeout "
                     "or --chain")
    if args.plan is None or args.authorization is None or args.output is None:
        parser.error("--plan, --authorization and --output are required "
                     "outside --follow-closeout")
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
