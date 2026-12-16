#!/usr/bin/env python3
"""Host Agent entry point: unprivileged poll, fixed observe, create-only receipt.

No role assumption, no ListBucket and no SSM client live on this path. The
credentials come from the host identity configured by the operator; the
poller and the executor can be run as separate units with separate sessions.
"""
import argparse
import datetime as dt
import json
from pathlib import Path
import sys
import time

import host_agent_claim as claim
import host_agent_identity as identity
import host_agent_observe as observe
import host_agent_receipt as receipt
import host_agent_runtime as runtime
import host_agent_slot as slot
import host_agent_stage as stage
import host_agent_state as state


def _client(profile=None):
    import boto3
    from botocore.config import Config
    session = boto3.Session(profile_name=profile) if profile else boto3.Session()
    return session.client(
        "s3", region_name=slot.REGION,
        config=Config(connect_timeout=5, read_timeout=10,
                      retries={"total_max_attempts": 1}))


def _agent(args, client, now):
    host = identity.HostIdentity.load(args.registry)
    local = state.LocalState(args.state_dir)
    # Shared state root<->agent: in root mode LocalState delivers every
    # file it creates/replaces to the owner fixed by provisioning on the
    # state directory itself (runbook §2.3, bakata-agent), so staging can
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
        stage_only=getattr(args, "stage_only", False))


def _utcnow():
    return dt.datetime.now(dt.timezone.utc)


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
    status = commands.add_parser(
        "status",
        help="print local high-water without AWS (no --registry required)")
    _add_common(status, suppress=True)
    args = parser.parse_args(argv)
    if getattr(args, "no_stage", False) and getattr(args, "stage_only", False):
        parser.error("--no-stage and --stage-only are mutually exclusive")
    if args.command in ("poll", "run") and not args.registry:
        parser.error("the following arguments are required: --registry")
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
    client = _client(args.profile)
    agent = _agent(args, client, _utcnow)
    reader = agent.slot
    if args.command == "poll":
        results = slot.run_poll(reader, agent.process, cycles=max(1, args.cycles),
                                invalid=agent.quarantine_invalid)
        for row in results:
            print(json.dumps(row, sort_keys=True))
        return 0

    def report(delivery):
        row = agent.process(delivery)
        print(json.dumps(row, sort_keys=True), flush=True)
        return row

    slot.run_poll(reader, report, cycles=None, invalid=agent.quarantine_invalid)
    return 0


if __name__ == "__main__":
    sys.exit(main())
