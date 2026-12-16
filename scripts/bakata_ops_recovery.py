#!/usr/bin/env python3
"""Operator adapter for the Gen15 recovery coordinator (offline candidate).

Runs the serialized recovery transitions with two short, separate sessions:

- ``BakataControlProductionCloseout`` for the dossier, the latch read and the
  one create-only closeout slot;
- ``BakataControlProductionDispatcher`` only for the successor reservation
  CAS (``reserve``), never for a send and never for a latch rewrite.

The IAM roles/policies and the real owner authentication provider are
external adapters prepared by another lane: this script assumes the reviewed
role names but creates nothing, and it validates only closed evidence rows.
It never sends an SSM command, never retries a write and never deletes or
overwrites history. A blocked or lost response prints a fixed reason and
exits non-zero.
"""
import argparse
import datetime as dt
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/ops-control"))

import release_dispatch_latch as latch  # noqa: E402
import release_recovery as recovery  # noqa: E402
import release_recovery_coordinator as coordinator  # noqa: E402
import release_request_api as requests  # noqa: E402

ACCOUNT = requests.ACCOUNT
CLOSEOUT_ROLE = f"arn:aws:iam::{ACCOUNT}:role/BakataControlProductionCloseout"
DISPATCHER_ROLE = f"arn:aws:iam::{ACCOUNT}:role/BakataControlProductionDispatcher"
SCHEMA = "bakata-control-recovery-cli-v1"


class Blocked(RuntimeError):
    pass


def _load(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        raise Blocked("invalid-input-file") from None


def _case(values):
    return coordinator.case_pin(
        correlation_id=values["correlation_id"],
        claim_version_id=values["claim_version_id"],
        claim_sha256=values["claim_sha256"])


def _store(client):
    return latch.DispatchLatch(client)


def _dossier(client):
    return recovery.RecoveryDossier(client)


def _coordinator(client):
    return coordinator.RecoveryCoordinator(store=_store(client),
                                           dossier=_dossier(client))


def _output(path, row):
    if path is not None:
        with Path(path).open("x", encoding="utf-8") as stream:
            json.dump(row, stream, sort_keys=True, indent=2)
            stream.write("\n")


def _status(client, args):
    """Read-only convenience: open the case from its current claim slot."""
    dossier = _dossier(client)
    key = recovery.claim_key(args.correlation_id)
    slot = dossier.read_slot(key)
    if slot is None:
        raise Blocked("recovery-claim-missing")
    pin = coordinator.case_pin(
        correlation_id=args.correlation_id,
        claim_version_id=slot["version_id"], claim_sha256=slot["sha256"])
    coord = _coordinator(client)
    state = coord.open_case(pin)
    return dict(state, pin=pin)


def _claim(client, args):
    store = _store(client)
    current = store.inspect()
    if current is None:
        raise Blocked("latch-absent")
    authorization = coordinator.build_authorization(
        owner_id=args.owner_id, owner_attestation=args.owner_attestation,
        epoch=args.epoch, now=args.now)
    pin = _coordinator(client).claim(
        current, exclusion_epoch=args.epoch, reason=args.reason,
        authorization=authorization, now=args.now)
    return {"state": "recovery-claimed", "pin": pin}


def _fence(client, args):
    reassignment = _load(args.reassignment) if args.reassignment else None
    result = _coordinator(client).fence(
        _case(_load(args.case)),
        command={"command_id": args.command_id, "status": args.command_status},
        control=coordinator.build_fence(
            domain="control", epoch=args.epoch,
            evidence_sha256=args.control_evidence, now=args.now),
        host=coordinator.build_fence(
            domain="host", epoch=args.epoch,
            evidence_sha256=args.host_evidence, now=args.now),
        now=args.now, reassignment=reassignment)
    return dict(result, state="recovery-fenced")


def _verify(client, args):
    evidence = _load(args.evidence)
    entries = _load(args.entries)
    if type(entries) is not list:
        raise Blocked("invalid-input-file")
    result = _coordinator(client).verify(
        _case(_load(args.case)), evidence=evidence,
        expected_ssm={"document": args.document,
                      "document_version": args.document_version,
                      "plugin": args.plugin},
        verifier={"id": args.verifier_id,
                  "attestation": args.verifier_attestation,
                  "epoch": args.epoch},
        entries=entries, now=args.now)
    return dict(result, state="recovery-evidence-verified")


def _release(client, args):
    result = _coordinator(client).release(
        _case(_load(args.case)), approval=_load(args.approval),
        revalidation=_load(args.revalidation),
        decision=_load(args.decision), evidence=_load(args.evidence),
        interval_start=args.interval_start, interval_end=args.interval_end,
        failure_reason=args.failure_reason, now=args.now)
    return dict(result, state="released-after-verified-no-effect")


def _successor(dispatcher_client, closeout_client, args):
    reservation = _load(args.reservation)
    result = _coordinator(closeout_client).deliver_successor(
        _case(_load(args.case)), dispatcher=_store(dispatcher_client),
        correlation_id=reservation["correlation_id"],
        version_id=reservation["version_id"],
        request_sha256=reservation["request_sha256"], run_id=args.run_id,
        run_attempt=args.run_attempt, now=args.now)
    return dict(result, schema=SCHEMA)


def _block(client, args):
    result = _coordinator(client).block(
        _case(_load(args.case)), reason=args.reason, detail=args.detail,
        evidence=args.evidence or [], now=args.now)
    return dict(result, state="recovery-blocked")


def run(args, *, closeout_client, dispatcher_client=None, now=None):
    """Dispatch one subcommand with already-assumed, case-limited clients."""
    args.now = now or dt.datetime.now(dt.timezone.utc)
    if args.command == "status":
        return _status(closeout_client, args)
    if args.command == "claim":
        return _claim(closeout_client, args)
    if args.command == "fence":
        return _fence(closeout_client, args)
    if args.command == "verify":
        return _verify(closeout_client, args)
    if args.command == "release":
        return _release(closeout_client, args)
    if args.command == "block":
        return _block(closeout_client, args)
    if args.command == "successor":
        if dispatcher_client is None:
            raise Blocked("dispatcher-session-required")
        return _successor(dispatcher_client, closeout_client, args)
    raise Blocked("unknown-command")


def _assume(sts, role, session):
    credentials = sts.assume_role(RoleArn=role, RoleSessionName=session,
                                  DurationSeconds=900)["Credentials"]
    return credentials


def _session(credentials):
    import boto3
    return boto3.Session(
        aws_access_key_id=credentials["AccessKeyId"],
        aws_secret_access_key=credentials["SecretAccessKey"],
        aws_session_token=credentials["SessionToken"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="read-only case state")
    status.add_argument("--correlation-id", required=True)

    claim = sub.add_parser("claim", help="retained -> recovery-claimed")
    claim.add_argument("--epoch", type=int, required=True)
    claim.add_argument("--reason", default="owner-requested")
    claim.add_argument("--owner-id", required=True)
    claim.add_argument("--owner-attestation", required=True)

    fence = sub.add_parser("fence", help="recovery-claimed -> recovery-fenced")
    fence.add_argument("--case", required=True)
    fence.add_argument("--command-id", required=True)
    fence.add_argument("--command-status", required=True)
    fence.add_argument("--control-evidence", required=True)
    fence.add_argument("--host-evidence", required=True)
    fence.add_argument("--epoch", type=int, required=True)
    fence.add_argument("--reassignment")

    verify = sub.add_parser("verify", help="fenced -> evidence-verified")
    verify.add_argument("--case", required=True)
    verify.add_argument("--evidence", required=True)
    verify.add_argument("--entries", required=True)
    verify.add_argument("--document", default="Bakata-Prod-Deploy")
    verify.add_argument("--document-version", required=True)
    verify.add_argument("--plugin", required=True)
    verify.add_argument("--verifier-id", required=True)
    verify.add_argument("--verifier-attestation", required=True)
    verify.add_argument("--epoch", type=int, required=True)

    release = sub.add_parser("release", help="evidence-verified -> released")
    release.add_argument("--case", required=True)
    release.add_argument("--approval", required=True)
    release.add_argument("--revalidation", required=True)
    release.add_argument("--decision", required=True)
    release.add_argument("--evidence", required=True)
    release.add_argument("--interval-start", required=True)
    release.add_argument("--interval-end", required=True)
    release.add_argument("--failure-reason", required=True)

    successor = sub.add_parser("successor", help="released -> reserved(g+1)")
    successor.add_argument("--case", required=True)
    successor.add_argument("--reservation", required=True)
    successor.add_argument("--run-id", type=int, required=True)
    successor.add_argument("--run-attempt", type=int, required=True)

    block = sub.add_parser("block", help="record a blocked decision")
    block.add_argument("--case", required=True)
    block.add_argument("--reason", required=True)
    block.add_argument("--detail")
    block.add_argument("--evidence", action="append")

    for command in (status, claim, fence, verify, release, successor, block):
        command.add_argument("--output", type=Path)

    args = parser.parse_args(argv)
    try:
        import boto3
        sts = boto3.Session().client("sts")
        closeout = _session(_assume(sts, CLOSEOUT_ROLE, "bco-recovery")).client("s3")
        dispatcher = None
        if args.command == "successor":
            dispatcher = _session(
                _assume(sts, DISPATCHER_ROLE, "bco-successor")).client("s3")
        summary = run(args, closeout_client=closeout,
                      dispatcher_client=dispatcher)
        _output(args.output, summary)
        print(json.dumps({key: summary[key] for key in
                          ("state", "grant", "epoch", "ordinal")
                          if key in summary}, sort_keys=True))
        return 0
    except (Blocked, latch.Blocked, recovery.Blocked,
            coordinator.RecoveryBlocked, ValueError, KeyError, TypeError,
            OSError) as exc:
        print(json.dumps({"state": "blocked", "reason": str(exc)[:80]},
                         sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
