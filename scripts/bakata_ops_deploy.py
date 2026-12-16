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
DISPATCH_RECEIPT_SCHEMA = "bakata-control-dispatch-receipt-v1"
PROD_RECEIPT_SCHEMA = "bakata-control-prod-receipt-v1"
FOLLOW_JOURNAL_FIELDS = frozenset((
    "schema", "phase", "resumable", "blocked_reason", "sha", "correlation_id",
    "command_id", "ci_run", "ci_attempt", "publisher_run", "publisher_attempt",
    "artifact_id", "github_digest", "run_id", "run_attempt", "receipt_version",
    "receipt_sha256", "runtime_digest", "created_at", "updated_at",
    "deployment_verified"))
FOLLOW_PHASES = ("following", "attesting", "closeout-intent", "closed", "blocked")
_HEX64 = re.compile(r"[a-f0-9]{64}")
_GITHUB_DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
_BLOCKED_TAG = re.compile(r"[a-z0-9-]{1,64}")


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


def _valid_version(value):
    return (isinstance(value, str) and 0 < len(value) <= 1024 and value != "null"
            and all(33 <= ord(ch) <= 126 for ch in value))


def validate_follow_journal(row):
    """Closed journal shape: operational ids and phases only."""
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
    if (not isinstance(row.get("sha"), str) or not SHA.fullmatch(row["sha"])
            or not isinstance(row.get("correlation_id"), str)
            or not _HEX64.fullmatch(row["correlation_id"])
            or not isinstance(row.get("command_id"), str)
            or not COMMAND_ID.fullmatch(row["command_id"])):
        raise ValueError("journal-invalid")
    if not all(_positive(row.get(k)) for k in
               ("ci_run", "ci_attempt", "publisher_run", "publisher_attempt", "artifact_id")):
        raise ValueError("journal-invalid")
    if not isinstance(row.get("github_digest"), str) \
            or not _GITHUB_DIGEST.fullmatch(row["github_digest"]):
        raise ValueError("journal-invalid")
    if ((row.get("run_id") is None) != (row.get("run_attempt") is None)
            or (row.get("run_id") is not None
                and not (_positive(row.get("run_id")) and _positive(row.get("run_attempt"))))):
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
                    follow_result=None, closeout_result=None):
    follow_result = follow_result if type(follow_result) is dict else {}
    summary = {"schema": FOLLOW_SCHEMA, "state": state, "phase": phase,
               "resumable": resumable, "reason": reason, "sha": sha,
               "correlation_id": correlation_id, "command_id": command_id,
               "receipt_version": receipt_version,
               "receipt_sha256": receipt_sha256,
               "runtime_digest": runtime_digest,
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
    # A half-known pin pair may be completed from the follow output.
    correlation = correlation_id(clean_pins["sha"], "production",
                                 clean_pins["ci_run"], clean_pins["ci_attempt"],
                                 clean_pins["artifact_id"])
    if (type(dispatch_receipt) is not dict
            or dispatch_receipt.get("schema") != DISPATCH_RECEIPT_SCHEMA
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
            follow_result=follow_result, closeout_result=closeout_result)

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
    if existing is not None:
        if (existing["sha"] != clean_pins["sha"]
                or existing["correlation_id"] != correlation
                or existing["command_id"] != command_id):
            return block(existing, "identity-mismatch", False)
        if ((existing.get("receipt_version") and receipt_version
                and existing["receipt_version"] != receipt_version)
                or (existing.get("receipt_sha256") and receipt_sha256
                    and existing["receipt_sha256"] != receipt_sha256)):
            return block(existing, "receipt-pin-mismatch", False)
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
                "created_at": stamp, "updated_at": stamp,
                "deployment_verified": False}
        write_follow_journal(journal, base)

    if existing is not None:
        if existing["phase"] == "closed":
            return summary("closed", "closed", False, None, base)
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
    args = parser.parse_args(argv)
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
        parser.error("--journal/--dispatch-receipt require --follow-closeout")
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
