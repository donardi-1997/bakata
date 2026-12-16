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
    # Custody defaults stay root-only and on the shared production paths;
    # there is intentionally no flag to downgrade custody_uid. The lock,
    # journal, activation and backup checks default to the shared executor
    # custody (bakata_prod_release_executor) inside StageExecutor.
    stage_executor = stage.StageExecutor(
        client, host.host_id,
        releases_root=Path(args.releases_root),
        current=Path(args.current),
        policy_root=Path(args.policy_root or Path(args.state_dir) / "policy"),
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
        now=now, monotonic=time.monotonic, stage_executor=stage_executor)


def _utcnow():
    return dt.datetime.now(dt.timezone.utc)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", required=True)
    parser.add_argument("--state-dir", default=state.DEFAULT_ROOT)
    parser.add_argument("--status-root", default=str(observe.ObservePaths.status_root))
    parser.add_argument("--backup-evidence", default=None)
    parser.add_argument("--profile")
    parser.add_argument("--releases-root", default=str(stage.RELEASES))
    parser.add_argument("--current", default=str(stage.CURRENT))
    parser.add_argument("--policy-root", default=None)
    parser.add_argument("--executor-package", default=str(stage.EXECUTOR_PACKAGE))
    parser.add_argument("--operations-lock", default=str(stage.OPS_LOCK))
    parser.add_argument("--journal", default=str(stage.JOURNAL))
    parser.add_argument("--activation", default=str(stage.ACTIVATION))
    parser.add_argument("--backups-root", default=str(stage.BACKUPS_ROOT))
    commands = parser.add_subparsers(dest="command", required=True)
    poll = commands.add_parser("poll", help="run bounded poll cycles")
    poll.add_argument("--cycles", type=int, default=1)
    commands.add_parser("run", help="poll until stopped")
    commands.add_parser("status", help="print local high-water without AWS")
    args = parser.parse_args(argv)
    if args.command == "status":
        local = state.LocalState(args.state_dir)
        mark = local.high_water()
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
