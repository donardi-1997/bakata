#!/usr/bin/env python3
"""Operator adapter for the Gen15 recovery coordinator (offline candidate).

Runs the serialized recovery transitions with two injected, case-scoped sessions:

- ``BakataControlProductionCloseout`` for the dossier, the latch read and the
  one create-only closeout slot;
- ``BakataControlProductionDispatcher`` only for the successor reservation
  CAS (``reserve``), never for a send and never for a latch rewrite.

The IAM session broker and owner authentication provider are external adapters.
Without them the standalone CLI stops before acquiring credentials.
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


def _coordinator(client, pinned_keys=None, approval_verifier=None):
    return coordinator.RecoveryCoordinator(
        store=_store(client), dossier=_dossier(client),
        approval_verifier=approval_verifier, pinned_keys=pinned_keys)


def _output(path, row):
    if path is not None:
        with Path(path).open("x", encoding="utf-8") as stream:
            json.dump(row, stream, sort_keys=True, indent=2)
            stream.write("\n")


def _status(client, args, pinned_keys=None, approval_verifier=None):
    """Read-only convenience: open the case from its current claim slot."""
    dossier = _dossier(client)
    key = recovery.claim_key(args.correlation_id)
    slot = dossier.read_slot(key)
    if slot is None:
        raise Blocked("recovery-claim-missing")
    pin = coordinator.case_pin(
        correlation_id=args.correlation_id,
        claim_version_id=slot["version_id"], claim_sha256=slot["sha256"])
    coord = _coordinator(client, pinned_keys, approval_verifier)
    state = coord.open_case(pin)
    return dict(state, pin=pin)


def _claim(client, args, pinned_keys=None, approval_verifier=None):
    # F6/F17/F18: a bare --owner-id is never authority. The CLI requires the
    # owner's Ed25519 signature fields, an AWS-side clock anchor and the
    # COI registry; the coordinator verifies the signature against keys
    # pinned outside the dossier before any write.
    if not getattr(args, "owner_signature_b64", None):
        raise Blocked("owner-signature-required")
    store = _store(client)
    current = store.inspect()
    if current is None:
        raise Blocked("latch-absent")
    authorization = coordinator.build_authorization(
        owner_id=args.owner_id, epoch=args.epoch, now=args.now,
        clock_anchor_source=args.clock_anchor_source,
        clock_anchor_request_id=args.clock_anchor_request_id,
        clock_anchor_digest=args.clock_anchor_digest,
        clock_anchor_observed_at=args.clock_anchor_observed_at,
        coi=(args.coi if type(getattr(args, "coi", None)) is dict
             else _load(args.coi)),
        key_id=args.owner_key_id, fingerprint=args.owner_fingerprint,
        signature_b64=args.owner_signature_b64,
        signed_at=args.owner_signed_at)
    pin = _coordinator(client, pinned_keys, approval_verifier).claim(
        current, exclusion_epoch=args.epoch, reason=args.reason,
        authorization=authorization, now=args.now)
    return {"state": "recovery-claimed", "pin": pin}


def _fence(client, args, pinned_keys=None, approval_verifier=None):
    reassignment = _load(args.reassignment) if args.reassignment else None
    result = _coordinator(client, pinned_keys, approval_verifier).fence(
        _case(_load(args.case)),
        command={"command_id": args.command_id, "status": args.command_status},
        control=coordinator.build_fence(
            domain="control", epoch=args.epoch,
            closed_by=args.control_closed_by,
            session_arn=args.control_session_arn,
            policy_fingerprint=args.control_policy_fingerprint,
            evidence_sha256=args.control_evidence, now=args.now),
        host=coordinator.build_fence(
            domain="host", epoch=args.epoch,
            closed_by=args.host_closed_by,
            session_arn=args.host_session_arn,
            policy_fingerprint=args.host_policy_fingerprint,
            evidence_sha256=args.host_evidence, now=args.now),
        now=args.now, reassignment=reassignment)
    return dict(result, state="recovery-fenced")


def _verify(client, args, pinned_keys=None, approval_verifier=None):
    evidence = _load(args.evidence)
    entries = _load(args.entries)
    if type(entries) is not list:
        raise Blocked("invalid-input-file")
    result = _coordinator(client, pinned_keys, approval_verifier).verify(
        _case(_load(args.case)), evidence=evidence,
        expected_ssm={"document": args.document,
                      "document_version": args.document_version,
                      "plugin": args.plugin},
        verifier={"id": args.verifier_id,
                  "attestation": args.verifier_attestation,
                  "epoch": args.epoch},
        entries=entries, now=args.now)
    return dict(result, state="recovery-evidence-verified")


def _release(client, args, pinned_keys=None, approval_verifier=None):
    result = _coordinator(client, pinned_keys, approval_verifier).release(
        _case(_load(args.case)), approval=_load(args.approval),
        revalidation=_load(args.revalidation),
        decision=_load(args.decision), evidence=_load(args.evidence),
        interval_start=args.interval_start, interval_end=args.interval_end,
        failure_reason=args.failure_reason, now=args.now)
    return dict(result, state="released-after-verified-no-effect")


def _successor(dispatcher_client, closeout_client, args, *, alert, preflight,
               pinned_keys=None, approval_verifier=None):
    reservation = _load(args.reservation)
    result = _coordinator(closeout_client, pinned_keys,
                          approval_verifier).deliver_successor(
        _case(_load(args.case)), dispatcher=_store(dispatcher_client),
        correlation_id=reservation["correlation_id"],
        version_id=reservation["version_id"],
        request_sha256=reservation["request_sha256"], run_id=args.run_id,
        run_attempt=args.run_attempt, now=args.now, alert=alert, preflight=preflight)
    return dict(result, schema=SCHEMA)


def _block(client, args, pinned_keys=None, approval_verifier=None):
    result = _coordinator(client, pinned_keys, approval_verifier).block(
        _case(_load(args.case)), reason=args.reason, detail=args.detail,
        evidence=args.evidence or [], now=args.now)
    return dict(result, state="recovery-blocked")


def _verify_current_state(client, args, pinned_keys=None, approval_verifier=None):
    entries = _load(args.entries)
    if type(entries) is not list:
        raise Blocked("invalid-input-file")
    result = _coordinator(client, pinned_keys, approval_verifier).verify_current_state(
        _case(_load(args.case)), baseline_decision=_load(args.baseline_decision),
        current_evidence=_load(args.current_evidence), entries=entries,
        verifier_id=args.verifier_id, now=args.now)
    return dict(result, state="extraordinary-evidence-verified")


def _prepare_extraordinary(client, args, pinned_keys=None, approval_verifier=None):
    result = _coordinator(client, pinned_keys, approval_verifier).prepare_extraordinary_reservation(
        _case(_load(args.case)), reservation=_load(args.reservation),
        now=args.now)
    return dict(result, state="extraordinary-reservation-prepared")


def _require_extraordinary(client, args, pinned_keys=None, approval_verifier=None):
    result = _coordinator(client, pinned_keys, approval_verifier).require_extraordinary_successor(
        _case(_load(args.case)), predecessor=_load(args.predecessor),
        closeout=_load(args.closeout),
        reservation_pin=_load(args.reservation_pin),
        successor_correlation_id=args.successor_correlation_id,
        run_id=args.run_id, run_attempt=args.run_attempt,
        intake_version_id=args.intake_version_id,
        intake_request_sha256=args.intake_request_sha256,
        preflight=_load(args.preflight), now=args.now)
    return dict(result, state="extraordinary-successor-required")


def _close_insufficient(client, args, pinned_keys=None, approval_verifier=None):
    result = _coordinator(client, pinned_keys, approval_verifier).close_insufficient_evidence(
        _case(_load(args.case)), owner_approval=_load(args.owner_approval),
        verifier_approval=_load(args.verifier_approval),
        failure_reason=args.failure_reason, now=args.now)
    return dict(result, state="released-after-insufficient-evidence")


def run(args, *, closeout_client, dispatcher_client=None, alert=None, preflight=None, now=None,
        pinned_keys=None, approval_verifier=None):
    """Dispatch one subcommand with already-assumed, case-limited clients."""
    if closeout_client is None:
        raise Blocked("authenticated-recovery-adapter-required")
    args.now = now or dt.datetime.now(dt.timezone.utc)
    if args.command == "status":
        return _status(closeout_client, args, pinned_keys, approval_verifier)
    if args.command == "claim":
        return _claim(closeout_client, args, pinned_keys, approval_verifier)
    if args.command == "fence":
        return _fence(closeout_client, args, pinned_keys, approval_verifier)
    if args.command == "verify":
        return _verify(closeout_client, args, pinned_keys, approval_verifier)
    if args.command == "release":
        return _release(closeout_client, args, pinned_keys, approval_verifier)
    if args.command == "block":
        return _block(closeout_client, args, pinned_keys, approval_verifier)
    if args.command == "verify-current-state":
        return _verify_current_state(closeout_client, args, pinned_keys, approval_verifier)
    if args.command == "prepare-extraordinary-reservation":
        return _prepare_extraordinary(closeout_client, args, pinned_keys, approval_verifier)
    if args.command == "require-extraordinary-successor":
        return _require_extraordinary(closeout_client, args, pinned_keys, approval_verifier)
    if args.command == "close-insufficient-evidence":
        return _close_insufficient(closeout_client, args, pinned_keys, approval_verifier)
    if args.command == "successor":
        if dispatcher_client is None:
            raise Blocked("dispatcher-session-required")
        if alert is None:
            raise Blocked("alert-state-required")
        if preflight is None:
            raise Blocked("preflight-required")
        return _successor(dispatcher_client, closeout_client, args, alert=alert, preflight=preflight,
                          pinned_keys=pinned_keys, approval_verifier=approval_verifier)
    raise Blocked("unknown-command")


def main(argv=None, *, closeout_client=None, dispatcher_client=None, alert=None, preflight=None,
         pinned_keys=None, approval_verifier=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="read-only case state")
    status.add_argument("--correlation-id", required=True)

    claim = sub.add_parser("claim", help="retained -> recovery-claimed")
    claim.add_argument("--epoch", type=int, required=True)
    claim.add_argument("--reason", default="owner-requested")
    claim.add_argument("--owner-id", required=True)
    claim.add_argument("--owner-key-id", required=True)
    claim.add_argument("--owner-fingerprint", required=True)
    claim.add_argument("--owner-signature-b64", required=True)
    claim.add_argument("--owner-signed-at", required=True)
    claim.add_argument("--clock-anchor-source", required=True)
    claim.add_argument("--clock-anchor-request-id", required=True)
    claim.add_argument("--clock-anchor-digest", required=True)
    claim.add_argument("--clock-anchor-observed-at", required=True)
    claim.add_argument("--coi", required=True,
                       help="JSON file: requester/custodian/implementer/reviewer ids")

    fence = sub.add_parser("fence", help="recovery-claimed -> recovery-fenced")
    fence.add_argument("--case", required=True)
    fence.add_argument("--command-id", required=True)
    fence.add_argument("--command-status", required=True)
    fence.add_argument("--control-evidence", required=True)
    fence.add_argument("--control-closed-by", required=True)
    fence.add_argument("--control-session-arn", required=True)
    fence.add_argument("--control-policy-fingerprint", required=True)
    fence.add_argument("--host-evidence", required=True)
    fence.add_argument("--host-closed-by", required=True)
    fence.add_argument("--host-session-arn", required=True)
    fence.add_argument("--host-policy-fingerprint", required=True)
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

    verify_current = sub.add_parser(
        "verify-current-state", help="fenced -> extraordinary-evidence-verified")
    verify_current.add_argument("--case", required=True)
    verify_current.add_argument("--baseline-decision", required=True)
    verify_current.add_argument("--current-evidence", required=True)
    verify_current.add_argument("--entries", required=True)
    verify_current.add_argument("--verifier-id", required=True)

    prepare = sub.add_parser(
        "prepare-extraordinary-reservation",
        help="mint successor nonce dispatcher-side before dual signing")
    prepare.add_argument("--case", required=True)
    prepare.add_argument("--reservation", required=True)

    require = sub.add_parser(
        "require-extraordinary-successor",
        help="re-verify the committed extraordinary reservation (read-only)")
    require.add_argument("--case", required=True)
    require.add_argument("--predecessor", required=True)
    require.add_argument("--closeout", required=True)
    require.add_argument("--reservation-pin", required=True)
    require.add_argument("--successor-correlation-id", required=True)
    require.add_argument("--run-id", type=int, required=True)
    require.add_argument("--run-attempt", type=int, required=True)
    require.add_argument("--intake-version-id", required=True)
    require.add_argument("--intake-request-sha256", required=True)
    require.add_argument("--preflight", required=True)

    close_insufficient = sub.add_parser(
        "close-insufficient-evidence",
        help="extraordinary-evidence-verified -> released-after-insufficient-evidence")
    close_insufficient.add_argument("--case", required=True)
    close_insufficient.add_argument("--owner-approval", required=True)
    close_insufficient.add_argument("--verifier-approval", required=True)
    close_insufficient.add_argument("--failure-reason", required=True)

    for command in (status, claim, fence, verify, release, successor, block,
                    verify_current, prepare, require, close_insufficient):
        command.add_argument("--output", type=Path)

    args = parser.parse_args(argv)
    try:
        summary = run(args, closeout_client=closeout_client,
                      dispatcher_client=dispatcher_client, alert=alert,
                      preflight=preflight, pinned_keys=pinned_keys,
                      approval_verifier=approval_verifier)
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
