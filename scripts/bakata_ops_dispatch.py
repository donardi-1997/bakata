#!/usr/bin/env python3
"""One-shot PROD dispatch from a prepared, non-authorizing plan.

Runs only inside the protected production job after the OIDC broker has
assumed the reviewed deploy role. From that broker it assumes exactly three
narrow identities:

- intake: write the immutable request reservation;
- dispatcher: reserve and advance the durable dispatch latch;
- execution: send the fixed SSM document once.

No retries. Any ambiguous write or send leaves the latch latched for
reconciliation. A command id is not proof that a deployment succeeded.
"""
import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/ops-control"))

import bakata_ops_deploy as deploy  # noqa: E402
import bakata_ops_preflight as staging  # noqa: E402
import bakata_ops_ssm as ssm  # noqa: E402
import bakata_candidate_runtime_layer as runtime_layer  # noqa: E402
import release_dispatch  # noqa: E402
import release_dispatch_latch as latch  # noqa: E402
import release_request_api as requests  # noqa: E402

ACCOUNT = requests.ACCOUNT
INTAKE_ROLE = f"arn:aws:iam::{ACCOUNT}:role/BakataControlReleaseRequestIntake"
DISPATCHER_ROLE = f"arn:aws:iam::{ACCOUNT}:role/BakataControlProductionDispatcher"
EXECUTION_ROLE = f"arn:aws:iam::{ACCOUNT}:role/BakataReleaseProductionExecution"
STAGING_OBSERVE_ROLE = f"arn:aws:iam::{ACCOUNT}:role/BakataReleaseProductionStagingObserve"
OBSERVER_FOLLOW_ROLE = f"arn:aws:iam::{ACCOUNT}:role/BakataReleaseProductionObserverFollow"
# v2 adds the live preflight digest and the bounded command observation.
# v1 receipts remain readable by the operator follow/closeout path.
SCHEMAS = ("bakata-control-dispatch-receipt-v1",
           "bakata-control-dispatch-receipt-v2")
SCHEMA = SCHEMAS[-1]
PAYLOAD_FIELDS = ("DocumentName", "DocumentVersion", "DocumentHash", "DocumentHashType",
                  "InstanceIds", "Parameters", "TimeoutSeconds", "MaxConcurrency", "MaxErrors")


class Blocked(RuntimeError):
    """Fail closed; never retry or infer ownership from an uncertain write."""


def load_plan(path):
    """Accept only a prepared plan that still denies deployment."""
    try:
        plan = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        raise Blocked("invalid-plan") from None
    if type(plan) is not dict or plan.get("schema") != deploy.PLAN_SCHEMA:
        raise Blocked("invalid-plan")
    if (plan.get("target") != "production" or plan.get("component") != "store"
            or plan.get("decision") != "NO-GO"
            or plan.get("deployment_authorized") is not False
            or plan.get("deployment_performed") is not False):
        raise Blocked("plan-not-preparation-only")
    sha = plan.get("candidate_sha")
    ci = plan.get("ci")
    binding = plan.get("preparation_binding")
    receipt = plan.get("artifact_receipt")
    pin = plan.get("selected_artifact_pin")
    if (not isinstance(sha, str) or not deploy.SHA.fullmatch(sha)
            or type(ci) is not dict or ci.get("source_commit") != sha):
        raise Blocked("plan-ci-mismatch")
    if (type(binding) is not dict or binding.get("schema") != deploy.BINDING_SCHEMA
            or binding.get("source_commit") != sha or binding.get("target") != "production"):
        raise Blocked("plan-binding-mismatch")
    if (binding.get("ci_run_id") != ci.get("run_id")
            or binding.get("ci_run_attempt") != ci.get("run_attempt")
            or binding.get("target_ref_sha256") != deploy.target_digest("production")):
        raise Blocked("plan-binding-mismatch")
    core = {key: value for key, value in binding.items() if key != "binding_sha256"}
    if binding.get("binding_sha256") != deploy.digest(core):
        raise Blocked("plan-binding-digest-mismatch")
    if (type(pin) is not dict
            or pin.get("github_artifact_id") != binding.get("github_artifact_id")
            or pin.get("github_artifact_sha256") != "sha256:" + str(binding.get("github_artifact_sha256"))):
        raise Blocked("plan-artifact-pin-mismatch")
    if (type(receipt) is not dict or receipt.get("deployment_authorized") is not False
            or receipt.get("deployment_performed") is not False):
        raise Blocked("plan-receipt-not-preparation-only")
    return plan


def pins(plan):
    binding, ci = plan["preparation_binding"], plan["ci"]
    return {"sha": plan["candidate_sha"], "target": "production",
            "ci_run": ci["run_id"], "ci_attempt": ci["run_attempt"],
            "publisher_run": binding["publisher_run_id"],
            "publisher_attempt": binding["publisher_run_attempt"],
            "artifact_id": binding["github_artifact_id"],
            "github_digest": "sha256:" + binding["github_artifact_sha256"]}


def prepare_request(plan, authorization, run_id, run_attempt):
    """Reuse the reviewed deploy contract for the exact SSM payload."""
    if not all(requests._positive(value) for value in (run_id, run_attempt)):
        raise Blocked("invalid-run")
    request = deploy.build(plan, authorization)
    rehearsal = deploy.rehearsal(plan, request, root=ROOT,
                                 run_id=run_id, run_attempt=run_attempt)
    return request, rehearsal["ssm_payload"]


def reservation(plan, owner_sub, now):
    row = requests.reservation(pins(plan), owner_sub, now)
    raw = requests._canonical(row)
    return row, raw, hashlib.sha256(raw).hexdigest()


def _error_tag(exc):
    """Sanitized error code/type for diagnostics; never the error message."""
    response = getattr(exc, "response", None)
    code = None
    if type(response) is dict and type(response.get("Error")) is dict:
        code = response["Error"].get("Code")
    tag = str(code or type(exc).__name__)
    cleaned = "".join(ch for ch in tag if ch.isalnum() or ch in "-_")[:40]
    return cleaned or "unknown"


def publish_intake(client, row, raw):
    """Conditional create only. An existing object requires reconciliation."""
    checksum = requests._checksum(raw)
    try:
        result = client.put_object(
            Bucket=requests.BUCKET, Key=requests._key(row["correlation_id"]), Body=raw,
            ExpectedBucketOwner=ACCOUNT, ContentType="application/json",
            ServerSideEncryption="AES256", ChecksumAlgorithm="SHA256",
            ChecksumSHA256=checksum, IfNoneMatch="*")
    except Exception as exc:
        raise Blocked("intake-write-reconciliation-required:" + _error_tag(exc)) from None
    version = result.get("VersionId") if type(result) is dict else None
    if (not isinstance(version, str) or not version or version == "null"
            or result.get("ChecksumSHA256") != checksum
            or result.get("ServerSideEncryption") != "AES256"):
        raise Blocked("intake-write-unverified")
    return version


def _latch_summary(claim):
    if type(claim) is not dict or type(claim.get("row")) is not dict:
        return None
    row = claim["row"]
    return {"generation": row.get("generation"), "phase": row.get("phase"),
            "command_id": row.get("command_id"), "etag": claim.get("etag"),
            "version_id": claim.get("version_id")}


def _latch_after(outcome):
    """The latch pin after a dispatch: never an inferred ownership claim."""
    pin = outcome.get("latch") if type(outcome) is dict else None
    if type(pin) is not dict or not pin:
        return None
    return {key: pin.get(key) for key in
            ("generation", "phase", "command_id", "etag", "version_id")}


def _command(followed):
    """Map one bounded follow result to a non-authorizing command summary.

    ``follow`` returns the sanitized ``bakata_ops_ssm.follow`` row. Identity
    fields come from SSM and are checked by the existing classify contract;
    this never retries, never resends and never claims a deployment.
    """
    if type(followed) is not dict:
        return {"state": "blocked", "deployment_verified": False,
                "reason": "follow-unavailable"}
    observation = {
        "CommandId": followed.get("command_id"),
        "InstanceId": followed.get("instance_id"),
        "DocumentName": followed.get("document"),
        "DocumentVersion": followed.get("document_version"),
        "PluginName": followed.get("plugin_name"),
        "Status": followed.get("status"),
        "ResponseCode": followed.get("response_code")}
    classified = deploy.classify_ssm_invocation(
        observation, command_id=followed.get("command_id"))
    state = {"running": "in-progress", "verifying": "success",
             "reconciliation-required": "failed"}[classified["state"]]
    row = {"state": state, "deployment_verified": False,
           "status": followed.get("status"),
           "response_code": followed.get("response_code")}
    # A blocked follow is never progress: a Pending invocation would otherwise
    # classify as running and make the run green. Identity mismatch keeps its
    # own reason instead of being flattened into a generic block.
    if followed.get("identity_mismatch") is True:
        row.update(state="blocked", identity_mismatch=True,
                   reason="identity-mismatch")
    elif followed.get("state") == "blocked" or followed.get("error") is not None:
        row.update(state="blocked", reason="follow-blocked")
    elif followed.get("state") == "failed":
        row.update(state="failed", reason="follow-failed")
    elif followed.get("state") == "timeout":
        row["reason"] = "follow-timeout"
    return row


def exit_code(receipt):
    """Zero only for a dispatched command that is not known to have failed."""
    if type(receipt) is not dict or receipt.get("state") != "dispatched":
        return 2
    command = receipt.get("command")
    state = command.get("state") if type(command) is dict else None
    return 0 if state in ("success", "in-progress") else 2


def execute(plan, *, authorization, owner_sub, run_id, run_attempt,
            intake, durable, send, now, preflight=None, follow=None,
            on_command_failure="record-only"):
    """Preflight, then intake -> reserve -> intent -> one send -> bounded follow.

    The live staging preflight is mandatory and runs before any write. A
    successful dispatch is never a deployment: the receipt keeps
    ``deployment_verified`` false and the exit code is red on a failed,
    blocked or unobserved command.

    ``on_command_failure`` is an owner decision and defaults to
    ``record-only`` (STOP: no automatic latch transition). ``reconcile``
    performs at most one CAS ``command-recorded -> reconciliation-required``
    after a terminal failure and never retries it.
    """
    if on_command_failure not in ("record-only", "reconcile"):
        raise Blocked("invalid-command-failure-mode")
    request, payload = prepare_request(plan, authorization, run_id, run_attempt)
    if preflight is None:
        raise Blocked("preflight-required")
    checked = preflight()
    staging.validate_result(checked, plan=plan)
    row, raw, request_sha256 = reservation(plan, owner_sub, now)
    if row["correlation_id"] != request.get("correlation_id"):
        raise Blocked("correlation-mismatch")
    version = publish_intake(intake, row, raw)
    claim = durable.reserve(row["correlation_id"], version_id=version,
                           request_sha256=request_sha256, run_id=run_id,
                           run_attempt=run_attempt, now=now, preflight=checked)
    outcome = release_dispatch.dispatch_once(
        durable, claim, send=lambda _row: send(payload), now=now)
    command, latch_after = None, _latch_after(outcome)
    if outcome["dispatched"]:
        followed = follow(outcome["command_id"]) if follow is not None else None
        command = _command(followed)
        if command["state"] == "failed" and on_command_failure == "reconcile":
            reconcilable = outcome.get("latch_claim")
            if type(reconcilable) is not dict:
                command["reason"] = "latch-transition-unverified"
            else:
                try:
                    reconciled = durable.advance(reconcilable,
                                                 "reconciliation-required", now=now)
                except Exception:
                    # One attempt only; a lost CAS response is reconciled by
                    # reading, never by retrying it.
                    command["reason"] = "latch-transition-unverified"
                else:
                    latch_after = _latch_summary(reconciled)
    return {"schema": SCHEMA, "state": outcome["state"],
            "command_id": outcome.get("command_id"),
            "dispatched": outcome["dispatched"],
            "deployment_verified": False,
            "sha": plan["candidate_sha"], "target": "production",
            "correlation_id": row["correlation_id"],
            "intake_version": version, "intake_sha256": request_sha256,
            "latch": outcome.get("latch"),
            "preflight_sha256": checked["preflight_sha256"],
            "command": command, "latch_after": latch_after,
            "document": payload.get("DocumentName"),
            "document_version": payload.get("DocumentVersion"),
            "created": now.astimezone(dt.timezone.utc).isoformat()}


def _assume(sts, role, session):
    credentials = sts.assume_role(RoleArn=role, RoleSessionName=session,
                                 DurationSeconds=900)["Credentials"]
    return credentials


def ssm_client(session):
    """Execution SSM client pinned to exactly one transport attempt.

    A lost response must stay ambiguous (the latch reconciles it); the
    transport must never silently retry the send. ``total_max_attempts`` is
    the only option that expresses total attempts in Botocore; ``max_attempts``
    counts retries and is not sufficient. The pin applies only to this SSM
    client, never to the STS/S3 clients built alongside it.
    """
    from botocore.config import Config
    return session.client("ssm", config=Config(
        retries={"total_max_attempts": 1, "mode": "standard"}))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--authorization", required=True)
    parser.add_argument("--owner-sub", required=True)
    parser.add_argument("--run-id", type=int, required=True)
    parser.add_argument("--run-attempt", type=int, required=True)
    # The reviewed historical-fonts auxiliary manifest pin; the release
    # builder takes the same value as an input.
    parser.add_argument("--auxiliary-manifest-sha256",
                        default="5e626be625991b35e6092e53788282e06eebc9420e23dacdabba13ebbd03c48b",
                        help="sha256 of the pinned auxiliary manifest")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        import boto3
        plan = load_plan(args.plan)
        if not requests._matches(args.owner_sub, requests.SUB):
            raise Blocked("invalid-owner")
        if not all(requests._positive(value) for value in (args.run_id, args.run_attempt)):
            raise Blocked("invalid-run")
        base = boto3.Session()
        sts = base.client("sts")
        def session(role, name):
            c = _assume(sts, role, name)
            return boto3.Session(aws_access_key_id=c["AccessKeyId"],
                                 aws_secret_access_key=c["SecretAccessKey"],
                                 aws_session_token=c["SessionToken"])
        intake = session(INTAKE_ROLE, "bco-intake").client("s3")
        dispatcher = session(DISPATCHER_ROLE, "bco-latch").client("s3")
        execution = ssm_client(session(EXECUTION_ROLE, "bco-send"))
        # F4 split: staging observe (send) and follow (read invocation)
        # are distinct assumed roles; the follow role holds no SendCommand.
        observer = ssm_client(session(STAGING_OBSERVE_ROLE, "bco-observe-staging"))
        follow_observer = ssm_client(session(OBSERVER_FOLLOW_ROLE, "bco-observe-follow"))
        def send(payload):
            response = execution.send_command(**{key: payload[key] for key in PAYLOAD_FIELDS
                                                 if key in payload})
            command = response.get("Command") if type(response) is dict else None
            return command.get("CommandId") if type(command) is dict else None
        binding = staging.validate_offline_binding(plan=plan)
        def run_preflight():
            return staging.preflight(
                observer, plan=plan, binding=binding,
                auxiliary_manifest_sha256=args.auxiliary_manifest_sha256,
                now=dt.datetime.now(dt.timezone.utc))
        def run_follow(command_id):
            return ssm.follow(follow_observer, command_id, target="production",
                              timeout_seconds=180, interval_seconds=5)
        receipt = execute(plan, authorization=args.authorization, owner_sub=args.owner_sub,
                          run_id=args.run_id, run_attempt=args.run_attempt,
                          intake=intake, durable=latch.DispatchLatch(dispatcher),
                          send=send, now=dt.datetime.now(dt.timezone.utc),
                          preflight=run_preflight, follow=run_follow)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(receipt, stream, sort_keys=True, indent=2)
            stream.write("\n")
        print(json.dumps({key: receipt[key] for key in
                          ("state", "dispatched", "command_id", "correlation_id")},
                         sort_keys=True))
        return exit_code(receipt)
    except (Blocked, ValueError, KeyError, TypeError, OSError) as exc:
        print(json.dumps({"state": "blocked", "reason": str(exc)[:80]}, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
