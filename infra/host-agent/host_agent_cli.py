#!/usr/bin/env python3
"""Host Agent entry point: unprivileged poll, fixed observe, create-only receipt.

No role assumption, no ListBucket and no SSM client live on this path. The
credentials come from the host identity configured by the operator; the
poller and the executor can be run as separate units with separate sessions.

``poll-signal`` is the poller half of the split: it reads only the slot with
the poller session and writes a local signal. It never builds an executor
Agent, so no claim, receipt, approval/artifact read or execution can happen
in the poller process. The systemd ``.path`` unit watching that signal
starts the executor unit; its ``poll`` gate then checks the durable
consumed-signal mark before any S3 client or session is built (already
consumed = closed ``skipped`` no-op, never a re-execution), and records
the mark only after a definitive poll outcome. The signal payload itself
is never authority: a consuming poll still re-reads and re-validates the
slot and the pinned approval from S3 under the executor session. On the
executor path (``poll``/``run``) the base client serves only the exact
slot reads; after an operation is read from the slot, the runtime asks
the configured session-policy client factory for a client narrowed to
that operation (``host_agent_session_policy``) and uses it for every
approval/claim/receipt/artifact access. The default factory lazily
builds that session through an STS provider; if the provider in the real
environment cannot impose the policy (the live Roles Anywhere/STS
trust/broker is still an accreditation gate), the factory fails and the
runtime blocks the delivery without claiming or executing -- it never
falls back to the wider base client for executor access. When the unit
provisions ``BAKATA_HOST_AGENT_CREDENTIALS_CONFIG`` (an absolute,
operator-fixed credentials config; see ``host_agent_credentials.py``), the
provisioned
signer helper is ensured before any S3 client is built, with the
caller's expected role enforced (``poller`` for ``poll-signal``,
``executor`` for ``poll``/``run``/stage), and the validated terna read
back from the helper-maintained 0600 file is passed *explicitly* to
every boto3 ``Session`` (base S3 and STS) -- never the default chain.
``AWS_DEFAULT_PROFILE``/``AWS_PROFILE`` and the environment/container/
web-identity credential sources are neutralized and
``AWS_CONFIG_FILE`` is pinned to the empty device file; IMDS stays
disabled. A missing or custody-invalid managed file is an error with
no fallback. Without that variable the legacy operator session
behaviour is unchanged (the accredited units always set it). In
``run`` the base slot client is renewed between cycles when the
provisioned credentials rotate, exactly as ``poll-signal`` already
did. Poller and executor keep private state/config/credential
directories per UID; only ``signal.json`` (executor-readable) and
``consumed-signal.json`` (poller-readable) are shared, in their own
provisioned directories (``--signal-dir``/``--consumed-signal-dir``).
"""
import argparse
import datetime as dt
import json
import math
import os
from pathlib import Path
import sys
import time

import host_agent_claim as claim
import host_agent_credentials as credentials_helper
import host_agent_identity as identity
import host_agent_observe as observe
import host_agent_poll_signal as poll_signal
import host_agent_receipt as receipt
import host_agent_runtime as runtime
import host_agent_session_policy as session_policy
import host_agent_slot as slot
import host_agent_stage as stage
import host_agent_state as state

CREDENTIALS_CONFIG_ENV = "BAKATA_HOST_AGENT_CREDENTIALS_CONFIG"

# Environment credential sources that must never win over the
# helper-maintained shared credentials file (M-1): boto3's default chain
# consults explicit environment credentials, container credential
# endpoints and web-identity token files before the shared file, and a
# selected profile can redirect it elsewhere, so all of them are removed
# centrally here -- the only place that points the session at the helper
# file -- before any boto3 session is built. IMDS is disabled outright:
# with no file, profile or endpoint left, the helper file is the sole
# credential source and there is no fallback.
_ENV_CREDENTIALS_TO_REMOVE = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
    "AWS_CONTAINER_CREDENTIALS_FULL_URI",
    "AWS_WEB_IDENTITY_TOKEN_FILE",
    "AWS_PROFILE",
    "AWS_DEFAULT_PROFILE",
)


def _neutralize_aws_env(credentials_file=None):
    """Strip every ambient AWS credential source from this process.

    Profile selection (both spellings), explicit keys, container and
    web-identity endpoints all go; ``AWS_CONFIG_FILE`` is pinned to
    the empty device file so no ambient config can redirect a
    session, and IMDS stays disabled. The shared-credentials pointer
    is defence in depth only: sessions are built with the helper
    terna passed explicitly (see ``_helper_session``).
    """
    for name in _ENV_CREDENTIALS_TO_REMOVE:
        os.environ.pop(name, None)
    os.environ["AWS_CONFIG_FILE"] = os.devnull
    os.environ["AWS_EC2_METADATA_DISABLED"] = "true"
    if credentials_file is not None:
        os.environ["AWS_SHARED_CREDENTIALS_FILE"] = credentials_file


def _provisioned_credentials(expected_role=None):
    """Ensure the helper for ``expected_role``; return its terna or None.

    The expected role is enforced against the provisioned config
    (``poller`` for the signaler, ``executor`` for executor/stage)
    before the signer runs, and the returned terna is read back from
    the managed 0600 file with full custody validation. Any failure
    raises ``CredentialsError``: there is no fallback session.
    """
    config_path = os.environ.get(CREDENTIALS_CONFIG_ENV)
    if not config_path:
        return None
    _neutralize_aws_env()
    meta = credentials_helper.ensure_credentials(
        config_path, role=expected_role)
    _neutralize_aws_env(meta["credentials_file"])
    return meta


def _helper_session(meta, profile=None):
    """A boto3 Session from the helper terna, never the default chain."""
    import boto3
    if meta is not None:
        return boto3.Session(
            aws_access_key_id=meta["access_key_id"],
            aws_secret_access_key=meta["secret_access_key"],
            aws_session_token=meta["session_token"],
            region_name=slot.REGION)
    if profile:
        return boto3.Session(profile_name=profile)
    return boto3.Session()


def _client(profile=None, expected_role=None):
    from botocore.config import Config
    meta = _provisioned_credentials(expected_role)
    session = _helper_session(meta, profile)
    return session.client(
        "s3", region_name=slot.REGION,
        config=Config(connect_timeout=5, read_timeout=10,
                      retries={"total_max_attempts": 1}))


def _rotation_refresher(expected_role, profile, rebuild):
    """Before-cycle hook: rebuild the base client when credentials rotate.

    Used by both ``poll-signal`` and the continuous ``run`` loop.
    The first call only records the current (access key, expiry);
    a later change rebuilds via ``rebuild()`` so no cycle after a
    rotation reuses the expired initial session. A missing
    provisioned config (legacy mode) is a no-op.
    """
    seen = {"key": None}

    def before_cycle():
        meta = _provisioned_credentials(expected_role)
        if meta is None:
            return
        key = (meta["access_key_id"], meta["expires_at"])
        if seen["key"] is None:
            seen["key"] = key
            return
        if key != seen["key"]:
            seen["key"] = key
            rebuild()

    return before_cycle


def _default_session_policy_client_factory(host_id, profile=None,
                                           expected_role="executor"):
    """Lazy boto3-backed factory for the per-operation narrowed session.

    Nothing here runs until the runtime asks for a narrowed client for a
    concrete operation read from the slot. The provisioned-credentials
    helper is re-ensured (expected role ``executor``) exactly as for the
    base client, and the STS client is built from a session carrying
    the helper terna explicitly -- never the default chain. The
    factory then asks STS to impose the exact policy JSON (``Policy``
    parameter, recorded by test fakes). That is where this CLI's part
    ends: the Roles Anywhere signer alone does not enable the
    subsequent ``sts:AssumeRole`` either to happen or to carry that
    policy; effective enforcement needs a reviewed STS/broker provider
    that chains the signer session into the narrowed AssumeRole. That
    live provider remains an accreditation gate (runbook A-2/A-5,
    signer doc §2), never a silent fallback to the base client.
    """
    def factory(operation):
        import boto3
        from botocore.config import Config
        meta = _provisioned_credentials(expected_role)
        base_session = _helper_session(meta, profile)
        config = Config(connect_timeout=5, read_timeout=10,
                        retries={"total_max_attempts": 1})

        def sts_client_factory():
            return base_session.client(
                "sts", region_name=slot.REGION, config=config)

        def s3_client_factory(credentials):
            session = boto3.Session(
                aws_access_key_id=credentials["AccessKeyId"],
                aws_secret_access_key=credentials["SecretAccessKey"],
                aws_session_token=credentials["SessionToken"],
                region_name=slot.REGION)
            return session.client(
                "s3", region_name=slot.REGION, config=config)

        return session_policy.narrowed_s3_client(
            operation, host_id=host_id,
            sts_client_factory=sts_client_factory,
            s3_client_factory=s3_client_factory)

    return factory


def _agent(args, client, now, *, session_policy_client_factory=None):
    host = identity.HostIdentity.load(args.registry)
    if session_policy_client_factory is None:
        session_policy_client_factory = (
            _default_session_policy_client_factory(
                host.host_id, getattr(args, "profile", None)))
    local = state.LocalState(
        args.state_dir,
        signal_dir=getattr(args, "signal_dir", None),
        consumed_signal_dir=getattr(args, "consumed_signal_dir", None))
    # Shared state root<->executor: in root mode LocalState delivers every
    # file it creates/replaces to the owner fixed by provisioning on the
    # state directory itself (runbook §2.3, bakata-executor), so staging can
    # never strand root-owned 0600 custody. There is intentionally no CLI
    # flag for that delivery owner either.
    # Custody defaults stay root-only and on the shared production paths;
    # there is intentionally no flag to downgrade custody_uid. The lock,
    # journal, activation and backup checks default to the shared executor
    # custody (bakata_prod_release_executor) inside StageExecutor.
    # --no-stage (unprivileged poller/executor units) wires no stage
    # executor at all: release.stage is refused before any claim. The
    # privileged staging unit uses --stage-only instead (see Agent).
    if getattr(args, "no_stage", False):
        stage_executor = None
    else:
        stage_executor = stage.StageExecutor(
            client, host.host_id,
            releases_root=Path(args.releases_root),
            current=Path(args.current),
            policy_root=Path(args.policy_root or stage.DEFAULT_POLICY_ROOT),
            executor_package=Path(args.executor_package),
            operations_lock_path=Path(args.operations_lock),
            journal_path=Path(args.journal),
            activation_path=Path(args.activation),
            backups_root=Path(args.backups_root),
            monotonic=time.monotonic, utcnow=now)
    return runtime.Agent(
        host, slot.SlotReader(client, host.host_id),
        slot.ApprovalReader(client, host.host_id),
        claim.ClaimStore(client, host.host_id),
        local, receipt.ReceiptStore(client, host.host_id),
        lambda operation: observe.execute(
            operation, observe.ObservePaths(status_root=args.status_root,
                                            backup_evidence_root=args.backup_evidence),
            now=now()),
        now=now, monotonic=time.monotonic, stage_executor=stage_executor,
        stage_only=getattr(args, "stage_only", False),
        session_policy_client_factory=session_policy_client_factory)


def _utcnow():
    return dt.datetime.now(dt.timezone.utc)


def _run_poll_signal(args):
    """Signal-only mode: slot reader + local state, never an Agent.

    The S3 client is built once through ``_client`` (which ensures the
    provisioned credentials helper when configured). Before each cycle
    the helper is re-ensured; when the rotated credentials differ, the
    reader's client is rebuilt so a long-running poller never keeps
    using an expired 900 s session. No approval, claim, receipt or stage
    object is constructed on this path.
    """
    host = identity.HostIdentity.load(args.registry)
    local = state.LocalState(
        args.state_dir,
        signal_dir=getattr(args, "signal_dir", None),
        consumed_signal_dir=getattr(args, "consumed_signal_dir", None))
    reader = slot.SlotReader(
        _client(args.profile, "poller"), host.host_id)
    signaler = poll_signal.PollSignaler(reader, local, now=_utcnow)
    before_cycle = _rotation_refresher(
        "poller", args.profile,
        lambda: setattr(reader, "client",
                        _client(args.profile, "poller")))

    poll_signal.run_poll_signal(
        signaler, cycles=args.cycles, interval=args.interval,
        before_cycle=before_cycle if os.environ.get(CREDENTIALS_CONFIG_ENV) else None,
        emit=lambda row: print(json.dumps(row, sort_keys=True), flush=True))
    return 0


def _signal_outcome_consumes(result, signal):
    """True when one poll outcome definitively consumes ``signal``.

    Definitive means the outcome can never need this wake-up again: the
    slot is now idle/suspended (the signaled delivery is gone), a
    poll-level invalid slot was successfully quarantined by
    version/hash (``invalid`` with ``quarantined`` propagated from
    ``quarantine_invalid``; that outcome carries no ``operation_id``,
    so it consumes like ``idle``), or the signaled operation reached
    a terminal record -- a published receipt
    (``succeeded``/``failed``/receipt-bearing ``blocked``), an already
    existing receipt (``done``), or a durable quarantine by version/hash
    (``quarantined``). Transient outcomes (``unavailable``, ``busy``,
    claim/local-state/receipt-read blocks without a receipt, ``skipped``
    for another unit's type) leave the signal unconsumed so a later
    start may retry; the Agent high-water/claim/entry invariants still
    guarantee at-most-once execution either way. Recoverable waits and
    transport failures -- ``operation-not-yet-valid``, slot/approval/
    receipt re-read timeouts, ambiguous claim/receipt publishes -- are
    ``blocked`` *without* a receipt by construction in the runtime, so
    they too leave the exact identity pending here (never quarantined
    into consumption); a receipt-bearing reconciliation outcome
    (``done``/``entry-already-consumed`` receipt) is what closes it.
    """
    if not isinstance(result, dict):
        return False
    if result.get("state") in ("idle", "suspended"):
        return True
    if result.get("state") == "invalid":
        return result.get("quarantined") is True
    if result.get("operation_id") != signal["operation_id"]:
        return False
    return (result.get("state") in ("succeeded", "failed", "done",
                                     "quarantined")
            or result.get("receipt") is not None)


def _add_common(parser, *, suppress=False):
    """Shared options, accepted before or after the subcommand.

    The systemd units place them after ``poll``/``run``; operators may put
    them before. The subcommand copies use SUPPRESS defaults so a value
    given in either position wins and the other position stays untouched.
    """
    def default(value):
        return argparse.SUPPRESS if suppress else value

    # Not argparse-required: the value may legitimately appear after the
    # subcommand (as the systemd units pass it), which the main parser's
    # required check cannot see. main() enforces it for poll/run instead.
    parser.add_argument("--registry", default=default(None))
    parser.add_argument("--state-dir", default=default(state.DEFAULT_ROOT))
    parser.add_argument("--signal-dir", default=default(None),
                        help="shared signal directory (poller writes, "
                             "executor reads); default: inside state dir")
    parser.add_argument("--consumed-signal-dir", default=default(None),
                        help="shared consumed-confirmation directory "
                             "(executor writes, poller reads); "
                             "default: inside state dir")
    parser.add_argument("--status-root",
                        default=default(str(observe.ObservePaths.status_root)))
    parser.add_argument("--backup-evidence", default=default(None))
    parser.add_argument("--profile", default=default(None))
    parser.add_argument("--releases-root", default=default(str(stage.RELEASES)))
    parser.add_argument("--current", default=default(str(stage.CURRENT)))
    parser.add_argument("--policy-root", default=default(None))
    parser.add_argument("--executor-package",
                        default=default(str(stage.EXECUTOR_PACKAGE)))
    parser.add_argument("--operations-lock", default=default(str(stage.OPS_LOCK)))
    parser.add_argument("--journal", default=default(str(stage.JOURNAL)))
    parser.add_argument("--activation", default=default(str(stage.ACTIVATION)))
    parser.add_argument("--backups-root",
                        default=default(str(stage.BACKUPS_ROOT)))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--no-stage", action="store_true",
                      default=default(False),
                      help="wire no stage executor (unprivileged units)")
    mode.add_argument("--stage-only", action="store_true",
                      default=default(False),
                      help="execute only release.stage; skip other types "
                           "without claiming or quarantining them")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    _add_common(parser)
    commands = parser.add_subparsers(dest="command", required=True)
    poll = commands.add_parser("poll", help="run bounded poll cycles")
    _add_common(poll, suppress=True)
    poll.add_argument("--cycles", type=int, default=1)
    run = commands.add_parser("run", help="poll until stopped")
    _add_common(run, suppress=True)
    poll_signal_parser = commands.add_parser(
        "poll-signal",
        help="signal-only poller: read the slot, signal locally, never process")
    _add_common(poll_signal_parser, suppress=True)
    poll_signal_parser.add_argument(
        "--cycles", type=int, default=None,
        help="bounded cycles (default: until stopped, like run)")
    poll_signal_parser.add_argument(
        "--interval", type=float, default=None,
        help="seconds between successful cycles (default: 120 +/- 15)")
    status = commands.add_parser(
        "status",
        help="print local high-water without AWS (no --registry required)")
    _add_common(status, suppress=True)
    args = parser.parse_args(argv)
    if getattr(args, "no_stage", False) and getattr(args, "stage_only", False):
        parser.error("--no-stage and --stage-only are mutually exclusive")
    if args.command in ("poll", "run", "poll-signal") and not args.registry:
        parser.error("the following arguments are required: --registry")
    if args.command == "poll-signal":
        if getattr(args, "stage_only", False):
            parser.error("poll-signal cannot be combined with --stage-only")
        if args.cycles is not None and args.cycles < 1:
            parser.error("--cycles must be a positive integer")
        if args.interval is not None and not (
                math.isfinite(args.interval) and args.interval > 0):
            parser.error("--interval must be positive")
    if args.command == "status":
        # By design status needs no --registry (main() only enforces it
        # for poll/run): it reads only local high-water, uses neither the
        # registry nor AWS. Unreadable custody is a clean error, not a
        # traceback.
        try:
            local = state.LocalState(args.state_dir)
            mark = local.high_water()
        except state.StateError as exc:
            print(json.dumps(
                {"error": str(exc) or "local-state-invalid"}, sort_keys=True))
            return 1
        print(json.dumps({"high_water": None if mark is None else {
            "host_epoch": mark[0], "sequence": mark[1]}}, sort_keys=True))
        return 0
    if args.command == "poll-signal":
        try:
            return _run_poll_signal(args)
        except credentials_helper.CredentialsError as exc:
            print(json.dumps({"error": exc.code}, sort_keys=True))
            return 1
    # Executor path-trigger gate (``poll`` only; ``run`` -- the combined
    # and root stage units -- is never signal-gated). Before any client,
    # session or Agent is built: a signal already named by the durable
    # consumed-signal mark is a closed no-op, and unreadable signal
    # custody fails closed. The consumed mark is read unconditionally
    # (BAJO-3), before the no-signal short-circuit below, so a corrupt
    # mark fails closed without touching S3 even when no signal file
    # exists; with no signal and no mark that read returns None and
    # the pre-existing manual ``poll`` contract (operator start in a
    # sandbox with no poller) is unchanged. The automatic ``.path``
    # unit never starts this unit without a signal change, so that
    # fall-through is manual-only.
    gate_local = None
    signal_snapshot = None
    if args.command == "poll":
        try:
            gate_local = state.LocalState(
                args.state_dir,
                signal_dir=getattr(args, "signal_dir", None),
                consumed_signal_dir=getattr(
                    args, "consumed_signal_dir", None))
            gate_local.consumed_signal()
            signal_snapshot = gate_local.local_signal()
            if signal_snapshot is not None and gate_local.signal_consumed(
                    signal_snapshot):
                print(json.dumps(
                    {"state": "skipped",
                     "reason": "signal-already-consumed",
                     "operation_id": signal_snapshot["operation_id"],
                     "executed": False}, sort_keys=True))
                return 0
        except state.StateError as exc:
            print(json.dumps(
                {"error": str(exc) or "local-state-invalid"}, sort_keys=True))
            return 1
    try:
        client = _client(args.profile, "executor")
    except credentials_helper.CredentialsError as exc:
        print(json.dumps({"error": exc.code}, sort_keys=True))
        return 1
    agent = _agent(args, client, _utcnow)
    reader = agent.slot
    if args.command == "poll":
        results = slot.run_poll(reader, agent.process, cycles=max(1, args.cycles),
                                invalid=agent.quarantine_invalid)
        for row in results:
            print(json.dumps(row, sort_keys=True))
        # Record consumption of the signal snapshot taken at the gate,
        # only on a definitive outcome (see _signal_outcome_consumes).
        # ``signal.json`` is deliberately left untouched: deleting or
        # replacing it would itself fire PathChanged and loop the
        # ``.path`` unit, while the PollSignaler rewrites it only while
        # this exact identity stays current and unconsumed (the rearm)
        # and this mark makes a re-fire a no-op. Recoverable outcomes
        # write no mark: the identity stays pending and the poller's
        # next rearm re-triggers this unit.
        if signal_snapshot is not None and gate_local is not None and any(
                _signal_outcome_consumes(row, signal_snapshot)
                for row in results):
            try:
                gate_local.mark_signal_consumed(
                    signal_snapshot, _utcnow().isoformat())
            except state.StateError:
                print(json.dumps(
                    {"error": "signal-consumption-record-failed"},
                    sort_keys=True))
                return 1
        return 0

    def report(delivery):
        row = agent.process(delivery)
        print(json.dumps(row, sort_keys=True), flush=True)
        return row

    # Continuous ``run`` (combined agent and the root stage unit):
    # renew the provisioned credentials before every cycle and swap
    # the base slot client when they rotate, so a long-running unit
    # never keeps reading with the expired initial 900 s session.
    # The narrowed per-operation factory re-ensures on every delivery
    # as well. ``--stage-only`` stays stage-only throughout.
    before_cycle = _rotation_refresher(
        "executor", args.profile,
        lambda: setattr(reader, "client",
                        _client(args.profile, "executor")))
    slot.run_poll(reader, report, cycles=None,
                  invalid=agent.quarantine_invalid,
                  before_cycle=before_cycle
                  if os.environ.get(CREDENTIALS_CONFIG_ENV) else None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
