#!/usr/bin/env python3
"""Workflow entrypoint for the host-pull dispatch (stage, install and observe).

Thin adapter over ``release_host_pull``: it loads the authenticated
preparation plan (``release.stage`` or ``release.install``) or the observe
bundle, builds the S3 workers (slot writer, owner-approval publisher and the
latch/recovery context), calls the matching dispatcher once and writes its
receipt. It carries no SSM client, no ``send`` callable and no command id; the
dispatchers reject any sender.

``--operation install`` (with ``--plan`` and ``--bundle``) dispatches the
closed install bundle: the stage fields plus the verified latch reservation
pins, the latch claim and exactly one grant proof (a recovery ``case_pin`` or
a rollback release in PROD; ``sandbox_grant`` with a public registry and
anchor in the sandbox). The dispatcher, not this entry, re-validates the pins
against the latch, requires the exact staged candidate and verifies the
durable grant before the intent writer advances the reservation. ``stage`` is
the default, so an invocation without ``--operation`` is unchanged.

``--resume`` is sandbox install only. Supply a bundle with the exact current
``send-intent`` latch snapshot; the same signed grant and approval must match
the recorded intent. Resume never advances the latch. If the current anchor
digest is independently pinned, pass it as ``--anchor-head-sha256``.

``--observe-profile`` selects the read-only observe operation whose whole
parameter bag is ``{"profile": ...}``. It needs no plan and no staging; the
target (production by default, or the explicitly selected sandbox) supplies
the account, bucket, host id and writer role names.

``--operation sandbox-reserve`` takes the intake pins as ``--bundle`` and
requires ``--owner-sub``, ``--run-id``, ``--run-attempt`` and both opt-ins.
It refuses PROD, creates the intake and reserves a never-used sandbox latch;
it emits the exact intake version and latch claim for the offline grant.

Both opt-ins are decided by the dispatcher (``--dispatch`` must be exactly
``true`` and ``--dispatch-enabled`` the exact repository variable ``true``).
Without them no AWS session is created: the workers receive an offline client
that fails closed if it is ever touched.

A lost CAS or lost write response is never retried: the receipt state is
``reconciliation-required`` and the exit code is 3 so the workflow cannot
mistake it for a dispatch or a plain block.
"""
import argparse
from collections import namedtuple
import datetime as dt
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/ops-control"))

import release_dispatch_latch as dispatch_latch  # noqa: E402
import release_host_pull as hp  # noqa: E402
import release_pull_closeout as pull_closeout  # noqa: E402
import release_recovery as recovery  # noqa: E402
import release_recovery_coordinator as recovery_coordinator  # noqa: E402
import release_request_api as requests  # noqa: E402

BUNDLE_FIELDS = frozenset((
    "owner_act", "signed_approval", "staging", "operation_id", "nonce",
    "host_epoch", "sequence", "not_before", "claim_before"))
# Observe has no plan, staging or install pins: the profile is the whole bag.
OBSERVE_BUNDLE_FIELDS = frozenset((
    "signed_approval", "operation_id", "nonce", "host_epoch", "sequence",
    "not_before", "claim_before"))
# Install keeps the stage fields and adds only the latch/grant context. The
# bundle is closed: exactly one allowed grant proof must be present.
INSTALL_PINS_FIELDS = frozenset(("latch_generation", "latch_nonce",
                                "reserve_pins"))
INSTALL_LATCH_FIELDS = frozenset(("row", "etag", "version_id"))
INSTALL_CASE_PIN_FIELDS = frozenset(("correlation_id", "claim_version_id",
                                    "claim_sha256"))
INSTALL_ROLLBACK_FIELDS = frozenset(("predecessor_correlation_id",
                                    "intake_version_id"))
INSTALL_GRANT_FIELDS = frozenset(("case_pin", "rollback", "sandbox_grant"))
INSTALL_BUNDLE_FIELDS = (BUNDLE_FIELDS
                        | frozenset(("install_pins", "latch"))
                        | INSTALL_GRANT_FIELDS)
EXIT_DISPATCHED = 0
EXIT_BLOCKED = 2
EXIT_RECONCILE = 3
SUMMARY_FIELDS = ("state", "reason", "correlation_id", "operation_id",
                  "host_epoch", "sequence")
SESSION_TAG = "bakata:purpose"
SLOT_PURPOSE = "release-pull-slot-writer"
GRANT_READER_PURPOSE = "release-pull-grant-reader"
INTENT_PURPOSE = "release-pull-intent"
SLOT_BLOCK = "host_pull_slot_writer"
GRANT_READER_BLOCK = "host_pull_grant_reader"
INTENT_BLOCK = "host_pull_intent"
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


def install_bundle_shape(bundle, *, for_dispatch=True):
    """True only for the closed install bundle with exactly one grant proof."""
    if type(bundle) is not dict:
        return False
    keys = set(bundle)
    grants = keys & INSTALL_GRANT_FIELDS
    allowed = {"case_pin", "rollback"}
    if hp.TARGET.sandbox:
        allowed = {"sandbox_grant"} if for_dispatch else allowed | {"sandbox_grant"}
    if (len(grants) != 1 or not grants <= allowed
            or keys - grants != INSTALL_BUNDLE_FIELDS - INSTALL_GRANT_FIELDS):
        return False
    if (type(bundle["install_pins"]) is not dict
            or set(bundle["install_pins"]) != INSTALL_PINS_FIELDS
            or type(bundle["latch"]) is not dict
            or set(bundle["latch"]) != INSTALL_LATCH_FIELDS):
        return False
    if "case_pin" in bundle:
        grant, fields = bundle["case_pin"], INSTALL_CASE_PIN_FIELDS
    elif "sandbox_grant" in bundle:
        from release_sandbox_grant import grant_shape
        return grant_shape(bundle["sandbox_grant"])
    else:
        grant, fields = bundle["rollback"], INSTALL_ROLLBACK_FIELDS
    return type(grant) is dict and set(grant) == fields


def load_install_bundle(path, *, for_dispatch=False):
    bundle = load_json(path)
    if not install_bundle_shape(bundle, for_dispatch=for_dispatch):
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


def execute_install(*, plan, bundle, owner_sub, dispatch_input,
                    bco_dispatch_enabled, slot, approval, latch_writer,
                    coordinator, rollback_store, now, active_targets=(),
                    send=None, sandbox_trust=None, resume=False,
                    sandbox_head_sha256=None):
    """One ``release.install`` dispatcher call; the receipt is authoritative.

    The install bundle is re-checked here so a direct caller cannot bypass the
    loader. The dispatcher owns the latch reservation, staged-candidate and
    grant checks; this adapter only chooses the grant proof the bundle names.
    """
    hp.sandbox_install_mode(resume, hp.RELEASE_INSTALL)
    if send is not None:
        raise hp.Rejected("ssm-not-allowed-on-host-pull")
    if not install_bundle_shape(bundle):
        raise Blocked("invalid-bundle")
    if "sandbox_grant" in bundle:
        coordinator_arg = case_pin = rollback_grant = None
    elif "rollback" in bundle:
        # A rollback grant replaces the extraordinary case proof; the
        # dispatcher rejects a bundle that supplies both.
        coordinator_arg = None
        case_pin = None
        rollback = bundle["rollback"]
        rollback_grant = {
            "store": rollback_store,
            "predecessor_correlation_id": rollback["predecessor_correlation_id"],
            "intake_version_id": rollback["intake_version_id"]}
    else:
        coordinator_arg = coordinator
        case_pin = bundle["case_pin"]
        rollback_grant = None
    options = {"resume": True} if resume else {}
    if sandbox_head_sha256 is not None:
        options["sandbox_head_sha256"] = sandbox_head_sha256
    receipt = hp.dispatch_host_pull(
        plan=plan, owner_act=bundle["owner_act"], owner_sub=owner_sub,
        dispatch_input=dispatch_input, bco_dispatch_enabled=bco_dispatch_enabled,
        slot=slot, approval=approval, now=now,
        operation_id=bundle["operation_id"], nonce=bundle["nonce"],
        host_epoch=bundle["host_epoch"], sequence=bundle["sequence"],
        not_before=bundle["not_before"], claim_before=bundle["claim_before"],
        staging=bundle["staging"], active_targets=active_targets,
        signed_approval=bundle["signed_approval"],
        operation_type=hp.RELEASE_INSTALL,
        install_pins=bundle["install_pins"], latch=bundle["latch"],
        coordinator=coordinator_arg, case_pin=case_pin,
        intent_writer=latch_writer, rollback_grant=rollback_grant,
        sandbox_grant=bundle.get("sandbox_grant"), sandbox_trust=sandbox_trust, **options)
    if (receipt.get("schema") != hp.RECEIPT_SCHEMA
            or receipt.get("transport") != hp.DISPATCH_TRANSPORT
            or receipt.get("ssm_invoked") is not False
            or receipt.get("command_id") is not None
            or receipt.get("deployment_verified") is not False
            or receipt.get("execution_authorized") is not False):
        raise Blocked("invalid-dispatch-receipt")
    return receipt


def execute_sandbox_reserve(*, pins, owner_sub, run_id, run_attempt, storage,
                            latch, now):
    """Use the normal create-only intake and first-generation latch admission."""
    if not hp.TARGET.sandbox or hp.BUCKET == requests.BUCKET:
        raise Blocked("sandbox-target-required")
    chosen = hp.BUCKET, hp.ACCOUNT
    if (not isinstance(storage, requests.S3Requests)
            or not isinstance(latch, dispatch_latch.DispatchLatch)
            or (storage.bucket, storage.owner) != chosen
            or (latch.bucket, latch.owner) != chosen):
        raise Blocked("sandbox-storage-target-mismatch")
    if (type(pins) is not dict or set(pins) != set(requests.PINS)
            or not requests._matches(owner_sub, requests.SUB)):
        raise Blocked("invalid-sandbox-intake")
    if not all(requests._positive(value) for value in (run_id, run_attempt)):
        raise Blocked("invalid-run")
    row = requests.reservation(pins, owner_sub, now)
    if latch.inspect() is not None:
        raise Blocked("target-held")
    version = storage.create_sandbox_intake(row)
    cid = row["correlation_id"]
    claim = latch.reserve(cid, version_id=version, request_sha256=hp._digest(row),
                          run_id=run_id, run_attempt=run_attempt, now=now)
    return {"state": "reserved", "correlation_id": cid,
            "intake_version_id": version, "latch": claim}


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


_InstallContext = namedtuple("_InstallContext", "latch coordinator rollback_store")


class Workers:
    """Slot/approval workers plus the install-only purpose context.

    Stage and observe never touch the install context, so they keep exactly
    their two sessions. The install context is built on first access from the
    reviewed grant-reader and intent sessions.
    """

    def __init__(self, *, slot, approval, context):
        self.slot = slot
        self.approval = approval
        self._build_context = context
        self._context = None

    def _install_context(self):
        if self._context is None:
            self._context = self._build_context()
        return self._context

    @property
    def latch(self):
        return self._install_context().latch

    @property
    def coordinator(self):
        return self._install_context().coordinator

    @property
    def rollback_store(self):
        return self._install_context().rollback_store


def build_workers(session_factory, *, enabled):
    """S3 workers and install context; offline when not opted in.

    The slot and approval workers keep their sessions. The install context
    (latch reads, recovery coordinator store/dossier, rollback store and the
    intent writer) is built lazily from the reviewed grant-reader and intent
    purpose sessions, so stage and observe still assume only their two roles.
    Offline every object shares the placeholder client, so any AWS touch
    without both opt-ins fails closed.
    """
    if not enabled:
        offline = _OfflineClient()
        return Workers(
            slot=hp.SlotProjection(offline, role=hp.SLOT_WRITER_ROLE),
            approval=hp.OwnerApprovalPublisher(offline,
                                               role=hp.APPROVAL_WRITER_ROLE),
            context=lambda: _offline_install_context(offline))
    tags, policy = slot_session_scope()
    slot_client = session_factory(hp.SLOT_WRITER_ROLE, "bco-pull-slot",
                                  tags=tags, policy=policy).client("s3")
    approval_client = session_factory(hp.APPROVAL_WRITER_ROLE, "bco-pull-approval",
                                      tags=(), policy=None).client("s3")
    return Workers(
        slot=hp.SlotProjection(slot_client, role=hp.SLOT_WRITER_ROLE),
        approval=hp.OwnerApprovalPublisher(approval_client,
                                           role=hp.APPROVAL_WRITER_ROLE),
        context=lambda: _live_install_context(session_factory))


def _offline_install_context(offline):
    latch = dispatch_latch.DispatchLatch(offline, bucket=hp.BUCKET, owner=hp.ACCOUNT)
    if hp.TARGET.sandbox:
        return _InstallContext(latch=latch, coordinator=None, rollback_store=None)
    return _InstallContext(
        latch=latch,
        coordinator=recovery_coordinator.RecoveryCoordinator(
            store=latch, dossier=recovery.RecoveryDossier(offline)),
        rollback_store=pull_closeout.PullDispatchLatch(offline))


def _live_install_context(session_factory):
    if hp.TARGET.sandbox:
        client = _purpose_client(session_factory, INTENT_BLOCK, "bco-pull-intent")
        return _InstallContext(
            latch=dispatch_latch.DispatchLatch(client, bucket=hp.BUCKET, owner=hp.ACCOUNT),
            coordinator=None, rollback_store=None)
    reader_client = _purpose_client(session_factory, GRANT_READER_BLOCK,
                                    "bco-pull-grant-reader")
    intent_client = _purpose_client(session_factory, INTENT_BLOCK,
                                    "bco-pull-intent")
    return _InstallContext(
        latch=dispatch_latch.DispatchLatch(intent_client),
        coordinator=recovery_coordinator.RecoveryCoordinator(
            store=dispatch_latch.DispatchLatch(reader_client),
            dossier=recovery.RecoveryDossier(reader_client)),
        rollback_store=pull_closeout.PullDispatchLatch(reader_client))


def _purpose_client(session_factory, block, name):
    tags, policy = purpose_session_scope(block)
    return session_factory(hp.SLOT_WRITER_ROLE, name, tags=tags,
                           policy=policy).client("s3")


def purpose_session_scope(block, target=None):
    """Session tags/policy for one reviewed purpose block under ``target``.

    The reviewed production session policy is written for the production
    bucket and host, so it is never applied to a sandbox: there the declared
    role's own policy is the only authority. No IAM is created or widened.
    """
    chosen = hp.TARGET if target is None else target
    if chosen.sandbox:
        return (), None
    return _purpose_block(block)


def _purpose_block(name):
    """Reviewed session tags and policy for ``name``; fail closed if absent."""
    document = load_json(ROOT / SESSION_POLICY_DOCUMENT)
    try:
        block = document[name]
        purpose = block["session_tags"][SESSION_TAG]
        policy = block["session_policy"]
    except (KeyError, TypeError):
        raise Blocked("session-policy-missing") from None
    if not isinstance(purpose, str) or type(policy) is not dict:
        raise Blocked("session-policy-missing")
    return ((SESSION_TAG, purpose),), policy


def _slot_session_policy():
    return _purpose_block(SLOT_BLOCK)[1]


def boto3_session_factory(*, sandbox_install=False):
    """Assume one worker role per session; S3/STS only, never SSM."""
    import boto3
    sts = boto3.Session().client("sts")

    class SingleAttemptSandboxSession:
        def __init__(self, session):
            self.session = session

        def client(self, service):
            from botocore.config import Config
            return self.session.client(service, region_name=hp.TARGET.region,
                                       config=Config(retries={"total_max_attempts": 1}))

    def factory(role, name, *, tags, policy):
        request = {"RoleArn": role, "RoleSessionName": name,
                   "DurationSeconds": 900}
        if tags:
            request["Tags"] = [{"Key": key, "Value": value} for key, value in tags]
        if policy is not None:
            request["Policy"] = json.dumps(policy, sort_keys=True,
                                           separators=(",", ":"))
        credentials = sts.assume_role(**request)["Credentials"]
        session = boto3.Session(aws_access_key_id=credentials["AccessKeyId"],
                                aws_secret_access_key=credentials["SecretAccessKey"],
                                aws_session_token=credentials["SessionToken"])
        if hp.TARGET.sandbox and (sandbox_install or name == "bco-pull-intent"):
            return SingleAttemptSandboxSession(session)
        return session
    return factory


def _parse(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path,
                        help="release.stage/install plan; required unless --observe-profile")
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--operation", choices=("stage", "install", "sandbox-reserve"),
                        default="stage",
                        help="stage (default), install, or sandbox-only intake/reserve")
    parser.add_argument("--resume", action="store_true",
                        help="resume publication from the current sandbox install send-intent")
    parser.add_argument("--run-id", type=int, help="run ID for sandbox-reserve")
    parser.add_argument("--run-attempt", type=int, help="run attempt for sandbox-reserve")
    parser.add_argument("--registry", type=Path, help="public registry for sandbox grant")
    parser.add_argument("--anchor", type=Path, help="current signed sandbox registry anchor")
    parser.add_argument("--previous-anchor", type=Path,
                        help="previous anchor (required for a non-genesis anchor)")
    parser.add_argument("--anchor-head-sha256",
                        help="independently pinned SHA-256 of the current sandbox anchor")
    parser.add_argument("--owner-sub",
                        help="authenticated owner subject; required for stage/install")
    parser.add_argument("--observe-profile", choices=hp.OBSERVE_PROFILES,
                        help="project one read-only observe operation")
    parser.add_argument("--dispatch", required=True,
                        help="the dispatch input; only the exact text 'true' opts in")
    parser.add_argument("--dispatch-enabled", required=True,
                        help="BCO_DISPATCH_ENABLED; only the exact text 'true' opts in")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.operation == "sandbox-reserve":
        if (args.owner_sub is None or args.run_id is None or args.run_attempt is None
                or args.plan is not None):
            parser.error("sandbox-reserve needs --owner-sub, --run-id and --run-attempt, not --plan")
    elif args.observe_profile is None and (args.plan is None or args.owner_sub is None):
        parser.error("--plan and --owner-sub are required without --observe-profile")
    if args.observe_profile is not None and args.operation != "stage":
        parser.error("--operation cannot be combined with --observe-profile")
    return args


def main(argv=None, *, session_factory=None, clock=None):
    args = _parse(sys.argv[1:] if argv is None else list(argv))
    kind = hp.RELEASE_INSTALL if args.operation == "install" else args.operation
    try:
        hp.sandbox_install_mode(args.resume, kind)
    except hp.Rejected as exc:
        print(json.dumps({"state": "blocked", "reason": str(exc)}, sort_keys=True))
        return EXIT_BLOCKED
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
        trust = None
        if args.observe_profile is not None:
            plan, bundle = None, load_observe_bundle(args.bundle)
        elif args.operation == "install":
            plan, bundle = load_json(args.plan), load_install_bundle(args.bundle, for_dispatch=True)
        elif args.operation == "sandbox-reserve":
            if not hp.TARGET.sandbox:
                raise Blocked("sandbox-target-required")
            plan, bundle = None, load_json(args.bundle)
        else:
            plan, bundle = load_json(args.plan), load_bundle(args.bundle)
        if args.operation == "install" and "sandbox_grant" in bundle:
            if args.registry is None or args.anchor is None:
                raise Blocked("sandbox-grant-trust-required")
            # Only the new grant verifier imports these existing validators.
            sys.path.append(str(ROOT / "infra/host-agent"))
            trust = (args.registry.read_bytes(), args.anchor.read_bytes(),
                     args.previous_anchor.read_bytes() if args.previous_anchor else None)
        elif any(path is not None for path in (args.registry, args.anchor, args.previous_anchor,
                                                args.anchor_head_sha256)):
            raise Blocked("sandbox-grant-trust-not-applicable")
        dispatch_input = args.dispatch == "true"
        enabled = args.dispatch_enabled
        opted_in = dispatch_input and enabled == "true"
        if args.operation == "sandbox-reserve" and not opted_in:
            raise Blocked("dispatch-disabled")
        sandbox_install = hp.TARGET.sandbox and args.operation == "install"
        if opted_in and session_factory is None:
            session_factory = (boto3_session_factory(sandbox_install=True) if sandbox_install
                               else boto3_session_factory())
        now = clock() if clock is not None else dt.datetime.now(dt.timezone.utc)
        if args.operation != "sandbox-reserve":
            workers = build_workers(session_factory, enabled=opted_in)
        if args.operation == "sandbox-reserve":
            client = _purpose_client(session_factory, INTENT_BLOCK, "bco-pull-intent")
            receipt = execute_sandbox_reserve(
                pins=bundle, owner_sub=args.owner_sub, run_id=args.run_id,
                run_attempt=args.run_attempt, now=now,
                storage=requests.S3Requests(client, bucket=hp.BUCKET, owner=hp.ACCOUNT),
                latch=dispatch_latch.DispatchLatch(client, bucket=hp.BUCKET, owner=hp.ACCOUNT))
        elif args.observe_profile is not None:
            receipt = execute_observe(
                profile=args.observe_profile, bundle=bundle,
                dispatch_input=dispatch_input, bco_dispatch_enabled=enabled,
                slot=workers.slot, approval=workers.approval, now=now)
        elif args.operation == "install":
            options = {"resume": True} if args.resume else {}
            if args.anchor_head_sha256 is not None:
                options["sandbox_head_sha256"] = args.anchor_head_sha256
            receipt = execute_install(
                plan=plan, bundle=bundle, owner_sub=args.owner_sub,
                dispatch_input=dispatch_input, bco_dispatch_enabled=enabled,
                slot=workers.slot, approval=workers.approval,
                latch_writer=workers.latch, coordinator=workers.coordinator,
                rollback_store=workers.rollback_store, now=now, sandbox_trust=trust, **options)
        else:
            receipt = execute(plan=plan, bundle=bundle, owner_sub=args.owner_sub,
                              dispatch_input=dispatch_input,
                              bco_dispatch_enabled=enabled, slot=workers.slot,
                              approval=workers.approval, now=now)
        json.dump(receipt, stream, sort_keys=True, indent=2)
        stream.write("\n")
        print(json.dumps({key: receipt.get(key) for key in SUMMARY_FIELDS},
                         sort_keys=True))
        return EXIT_DISPATCHED if args.operation == "sandbox-reserve" else exit_code(receipt)
    except (Blocked, hp.Blocked, dispatch_latch.Blocked, recovery.Blocked,
            ValueError, KeyError, TypeError, OSError) as exc:
        failure = {"state": "blocked", "reason": str(exc)[:80]}
        json.dump(failure, stream, sort_keys=True)
        stream.write("\n")
        print(json.dumps(failure, sort_keys=True))
        return EXIT_BLOCKED


if __name__ == "__main__":
    raise SystemExit(main())
