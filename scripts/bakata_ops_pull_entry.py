#!/usr/bin/env python3
"""Workflow entrypoint for the host-pull dispatch (stage and observe).

Thin adapter over ``release_host_pull``: it loads the authenticated
preparation plan (``release.stage``) or the observe bundle, builds the two S3
workers (slot writer and owner-approval publisher), calls the matching
dispatcher once and writes its receipt. It carries no SSM client, no ``send``
callable and no command id; both dispatchers reject any sender.

``--observe-profile`` selects the read-only observe operation whose whole
parameter bag is ``{"profile": ...}``. It needs no plan and no staging; the
target (production by default, or the explicitly selected sandbox) supplies
the account, bucket, host id and writer role names.

Both opt-ins are decided by the dispatcher (``--dispatch`` must be exactly
``true`` and ``--dispatch-enabled`` the exact repository variable ``true``).
Without them no AWS session is created: the workers receive an offline client
that fails closed if it is ever touched.

A lost CAS or lost write response is never retried: the receipt state is
``reconciliation-required`` and the exit code is 3 so the workflow cannot
mistake it for a dispatch or a plain block. ``release.install`` needs the
latch/grant context and stays out of this entry.
"""
import argparse
import datetime as dt
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/ops-control"))

import release_host_pull as hp  # noqa: E402

BUNDLE_FIELDS = frozenset((
    "owner_act", "signed_approval", "staging", "operation_id", "nonce",
    "host_epoch", "sequence", "not_before", "claim_before"))
# Observe has no plan, staging or install pins: the profile is the whole bag.
OBSERVE_BUNDLE_FIELDS = frozenset((
    "signed_approval", "operation_id", "nonce", "host_epoch", "sequence",
    "not_before", "claim_before"))
EXIT_DISPATCHED = 0
EXIT_BLOCKED = 2
EXIT_RECONCILE = 3
SUMMARY_FIELDS = ("state", "reason", "correlation_id", "operation_id",
                  "host_epoch", "sequence")
SESSION_TAG = "bakata:purpose"
SLOT_PURPOSE = "release-pull-slot-writer"
SESSION_POLICY_DOCUMENT = "infra/iam/bakata-prod-dispatcher.proposed.json"


class Blocked(RuntimeError):
    """Fail closed before any write."""


class _OfflineClient:
    """Placeholder client: any AWS use without both opt-ins is a hard block."""

    def __getattr__(self, name):
        raise Blocked("aws-not-opted-in")


def load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except ValueError:
        raise Blocked("invalid-json") from None


def load_bundle(path):
    bundle = load_json(path)
    if type(bundle) is not dict or set(bundle) != BUNDLE_FIELDS:
        raise Blocked("invalid-bundle")
    return bundle


def load_observe_bundle(path):
    bundle = load_json(path)
    if type(bundle) is not dict or set(bundle) != OBSERVE_BUNDLE_FIELDS:
        raise Blocked("invalid-bundle")
    return bundle


def execute(*, plan, bundle, owner_sub, dispatch_input, bco_dispatch_enabled,
            slot, approval, now, active_targets=(), send=None):
    """One dispatcher call for ``release.stage``; the receipt is authoritative."""
    if send is not None:
        raise hp.Rejected("ssm-not-allowed-on-host-pull")
    if type(bundle) is not dict or set(bundle) != BUNDLE_FIELDS:
        raise Blocked("invalid-bundle")
    receipt = hp.dispatch_host_pull(
        plan=plan, owner_act=bundle["owner_act"], owner_sub=owner_sub,
        dispatch_input=dispatch_input, bco_dispatch_enabled=bco_dispatch_enabled,
        slot=slot, approval=approval, now=now,
        operation_id=bundle["operation_id"], nonce=bundle["nonce"],
        host_epoch=bundle["host_epoch"], sequence=bundle["sequence"],
        not_before=bundle["not_before"], claim_before=bundle["claim_before"],
        staging=bundle["staging"], active_targets=active_targets,
        signed_approval=bundle["signed_approval"],
        operation_type=hp.RELEASE_STAGE)
    if (receipt.get("schema") != hp.RECEIPT_SCHEMA
            or receipt.get("transport") != hp.DISPATCH_TRANSPORT
            or receipt.get("ssm_invoked") is not False
            or receipt.get("command_id") is not None
            or receipt.get("deployment_verified") is not False
            or receipt.get("execution_authorized") is not False):
        raise Blocked("invalid-dispatch-receipt")
    return receipt


def execute_observe(*, profile, bundle, dispatch_input, bco_dispatch_enabled,
                    slot, approval, now, active_targets=(), send=None):
    """One dispatcher call for ``observe``; there is no SSM surface."""
    if send is not None:
        raise hp.Rejected("ssm-not-allowed-on-host-pull")
    if type(bundle) is not dict or set(bundle) != OBSERVE_BUNDLE_FIELDS:
        raise Blocked("invalid-bundle")
    receipt = hp.dispatch_host_observe(
        profile=profile, slot=slot, approval=approval, now=now,
        operation_id=bundle["operation_id"], nonce=bundle["nonce"],
        host_epoch=bundle["host_epoch"], sequence=bundle["sequence"],
        not_before=bundle["not_before"], claim_before=bundle["claim_before"],
        signed_approval=bundle["signed_approval"],
        dispatch_input=dispatch_input, bco_dispatch_enabled=bco_dispatch_enabled,
        active_targets=active_targets)
    if (receipt.get("schema") != hp.RECEIPT_SCHEMA
            or receipt.get("transport") != hp.DISPATCH_TRANSPORT
            or receipt.get("ssm_invoked") is not False
            or receipt.get("command_id") is not None
            or receipt.get("deployment_verified") is not False
            or receipt.get("execution_authorized") is not False):
        raise Blocked("invalid-dispatch-receipt")
    return receipt


def exit_code(receipt):
    state = receipt.get("state")
    if state == "dispatched":
        return EXIT_DISPATCHED
    if state == "reconciliation-required":
        return EXIT_RECONCILE
    return EXIT_BLOCKED


def slot_session_scope(target=None):
    """Session tags/policy for the slot writer under ``target``.

    The reviewed production session policy is written for the production
    bucket and host, so it is never applied to a sandbox: there the declared
    role's own policy is the only authority. No IAM is created or widened here.
    """
    chosen = hp.TARGET if target is None else target
    if chosen.sandbox:
        return (), None
    return ((SESSION_TAG, SLOT_PURPOSE),), _slot_session_policy()


def build_workers(session_factory, *, enabled):
    """Slot writer and approval publisher; offline when not opted in."""
    if not enabled:
        offline = _OfflineClient()
        return (hp.SlotProjection(offline, role=hp.SLOT_WRITER_ROLE),
                hp.OwnerApprovalPublisher(offline, role=hp.APPROVAL_WRITER_ROLE))
    tags, policy = slot_session_scope()
    slot_client = session_factory(hp.SLOT_WRITER_ROLE, "bco-pull-slot",
                                  tags=tags, policy=policy).client("s3")
    approval_client = session_factory(hp.APPROVAL_WRITER_ROLE, "bco-pull-approval",
                                      tags=(), policy=None).client("s3")
    return (hp.SlotProjection(slot_client, role=hp.SLOT_WRITER_ROLE),
            hp.OwnerApprovalPublisher(approval_client, role=hp.APPROVAL_WRITER_ROLE))


def _slot_session_policy():
    document = load_json(ROOT / SESSION_POLICY_DOCUMENT)
    try:
        return document["host_pull_slot_writer"]["session_policy"]
    except (KeyError, TypeError):
        raise Blocked("session-policy-missing") from None


def boto3_session_factory():
    """Assume one worker role per session; S3/STS only, never SSM."""
    import boto3
    sts = boto3.Session().client("sts")

    def factory(role, name, *, tags, policy):
        request = {"RoleArn": role, "RoleSessionName": name,
                   "DurationSeconds": 900}
        if tags:
            request["Tags"] = [{"Key": key, "Value": value} for key, value in tags]
        if policy is not None:
            request["Policy"] = json.dumps(policy, sort_keys=True,
                                           separators=(",", ":"))
        credentials = sts.assume_role(**request)["Credentials"]
        return boto3.Session(aws_access_key_id=credentials["AccessKeyId"],
                             aws_secret_access_key=credentials["SecretAccessKey"],
                             aws_session_token=credentials["SessionToken"])
    return factory


def _parse(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path,
                        help="release.stage plan; required unless --observe-profile")
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--owner-sub",
                        help="authenticated owner subject; required for stage")
    parser.add_argument("--observe-profile", choices=hp.OBSERVE_PROFILES,
                        help="project one read-only observe operation")
    parser.add_argument("--dispatch", required=True,
                        help="the dispatch input; only the exact text 'true' opts in")
    parser.add_argument("--dispatch-enabled", required=True,
                        help="BCO_DISPATCH_ENABLED; only the exact text 'true' opts in")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.observe_profile is None and (args.plan is None or args.owner_sub is None):
        parser.error("--plan and --owner-sub are required without --observe-profile")
    return args


def main(argv=None, *, session_factory=None, clock=None):
    args = _parse(sys.argv[1:] if argv is None else list(argv))
    # Create-only output is claimed before any AWS call: a pre-existing file
    # must never be discovered after the slot was already written.
    try:
        stream = args.output.open("x", encoding="utf-8")
    except OSError as exc:
        print(json.dumps({"state": "blocked", "reason": str(exc)[:80]},
                         sort_keys=True))
        return EXIT_BLOCKED
    with stream:
        return _run(args, stream, session_factory, clock)


def _run(args, stream, session_factory, clock):
    try:
        if args.observe_profile is not None:
            plan, bundle = None, load_observe_bundle(args.bundle)
        else:
            plan, bundle = load_json(args.plan), load_bundle(args.bundle)
        dispatch_input = args.dispatch == "true"
        enabled = args.dispatch_enabled
        opted_in = dispatch_input and enabled == "true"
        if opted_in and session_factory is None:
            session_factory = boto3_session_factory()
        workers = build_workers(session_factory, enabled=opted_in)
        now = clock() if clock is not None else dt.datetime.now(dt.timezone.utc)
        if args.observe_profile is not None:
            receipt = execute_observe(
                profile=args.observe_profile, bundle=bundle,
                dispatch_input=dispatch_input, bco_dispatch_enabled=enabled,
                slot=workers[0], approval=workers[1], now=now)
        else:
            receipt = execute(plan=plan, bundle=bundle, owner_sub=args.owner_sub,
                              dispatch_input=dispatch_input,
                              bco_dispatch_enabled=enabled, slot=workers[0],
                              approval=workers[1], now=now)
        json.dump(receipt, stream, sort_keys=True, indent=2)
        stream.write("\n")
        print(json.dumps({key: receipt.get(key) for key in SUMMARY_FIELDS},
                         sort_keys=True))
        return exit_code(receipt)
    except (Blocked, hp.Blocked, ValueError, KeyError, TypeError, OSError) as exc:
        failure = {"state": "blocked", "reason": str(exc)[:80]}
        json.dump(failure, stream, sort_keys=True)
        stream.write("\n")
        print(json.dumps(failure, sort_keys=True))
        return EXIT_BLOCKED


if __name__ == "__main__":
    raise SystemExit(main())
