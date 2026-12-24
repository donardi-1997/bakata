#!/usr/bin/env python3
"""Prepare the A12 observe flow for the sandbox pull path (no AWS, no keys).

Subcommands (all offline except ``idle``):

``request``  write the unsigned ``{operation, approval}`` file that
             ``owner_sign_host_approval.py`` signs. The approval time is the
             window start, so the owner can sign at any moment inside the
             15-minute window; the signer refuses outside it.
``bundle``   wrap the signed approval into the observe bundle that
             ``bakata_ops_pull_entry.py --observe-profile`` consumes.
``idle``     publish the initial ``idle`` slot document (CAS, create-only if
             the slot is absent) with the slot-writer role; opt-in only.

The environment must select the sandbox target
(``BAKATA_HOST_AGENT_SANDBOX_TARGET``); this module refuses to prepare
anything for PRODUCTION. ``owner_sub`` is a stable identifier derived from the
owner's registered public key (the sandbox has no Cognito); it is not a
secret and no claim of an external identity provider is made.
"""
import argparse
import base64
import datetime as dt
import hashlib
import json
from pathlib import Path
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
for _folder in ("scripts", "infra/ops-control", "infra/host-agent"):
    sys.path.insert(0, str(ROOT / _folder))

import host_agent_ed25519 as ed  # noqa: E402
import release_host_pull as hp  # noqa: E402

WINDOW = dt.timedelta(minutes=14, seconds=30)


class Refused(ValueError):
    """Preparation refused; nothing was written."""


def require_sandbox():
    if not hp.TARGET.sandbox:
        raise Refused("sandbox-target-required")


def derive_owner_sub(registry_raw):
    """Stable UUID from the one registered owner-authorization public key."""
    registry = ed.Registry.from_document(registry_raw)
    keys = sorted(entry.public_key for entry in registry.keys.values()
                  if entry.purpose == "owner-authorization")
    if not keys:
        raise Refused("owner-key-not-in-registry")
    return str(uuid.uuid5(uuid.NAMESPACE_URL,
                          "bakata-sandbox-owner:" + keys[-1]))


def build_request(*, profile, operation_id, nonce, host_epoch, sequence,
                  not_before, owner_sub):
    require_sandbox()
    claim_before = not_before + WINDOW
    operation = hp.build_observe_operation(
        profile, operation_id=operation_id, nonce=nonce,
        host_epoch=host_epoch, sequence=sequence, not_before=not_before,
        claim_before=claim_before)
    approval = hp.validate_approval({
        "schema": hp.APPROVAL_SCHEMA,
        "operation_id": operation["operation_id"],
        "type": operation["type"],
        "parameters_sha256": operation["parameters_sha256"],
        "host_id": operation["host_id"],
        "host_epoch": operation["host_epoch"],
        "sequence": operation["sequence"], "owner_sub": owner_sub,
        "not_before": operation["not_before"],
        "claim_before": operation["claim_before"],
        "approved_at": operation["not_before"]}, operation)
    return {"operation": operation, "approval": approval}


def build_bundle(signed, operation):
    """Closed observe bundle; the signed approval must be for this operation."""
    hp._approval_document(signed, operation)
    return {"signed_approval": signed,
            **{name: operation[name] for name in (
                "operation_id", "nonce", "host_epoch", "sequence",
                "not_before", "claim_before")}}


def _stamp(text):
    value = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise Refused("naive-time")
    return value.astimezone(dt.timezone.utc)


def _write(path, document):
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(document, stream, sort_keys=True, indent=2)
        stream.write("\n")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    req = sub.add_parser("request")
    req.add_argument("--registry", type=Path, required=True)
    req.add_argument("--not-before", required=True, help="UTC ISO window start")
    req.add_argument("--sequence", type=int, required=True)
    req.add_argument("--host-epoch", type=int, default=1)
    req.add_argument("--profile", default="host-health")
    req.add_argument("--output", type=Path, required=True)
    bun = sub.add_parser("bundle")
    bun.add_argument("--request", type=Path, required=True)
    bun.add_argument("--signed", type=Path, required=True)
    bun.add_argument("--output", type=Path, required=True)
    idle = sub.add_parser("idle")
    idle.add_argument("--sequence", type=int, required=True)
    idle.add_argument("--host-epoch", type=int, default=1)
    idle.add_argument("--confirm", required=True,
                      help="must equal the sandbox bucket name")
    args = parser.parse_args(argv)
    try:
        return _dispatch(args)
    except (Refused, hp.Rejected, hp.Blocked, ValueError, OSError) as exc:
        print("refused: %s: %s" % (exc.__class__.__name__, exc), file=sys.stderr)
        return 2


def _dispatch(args):
    require_sandbox()
    if args.command == "request":
        registry_raw = args.registry.read_bytes()
        seed = hashlib.sha256(
            ("a12-observe|%s|%s" % (args.not_before, args.sequence)).encode())
        request = build_request(
            profile=args.profile, operation_id=seed.hexdigest(),
            nonce=hashlib.sha256(seed.digest()).hexdigest(),
            host_epoch=args.host_epoch, sequence=args.sequence,
            not_before=_stamp(args.not_before),
            owner_sub=derive_owner_sub(registry_raw))
        _write(args.output, request)
        print("request %s window %s .. %s" % (
            request["operation"]["operation_id"],
            request["operation"]["not_before"],
            request["operation"]["claim_before"]))
        return 0
    if args.command == "bundle":
        request = json.loads(args.request.read_text(encoding="utf-8"))
        signed = json.loads(args.signed.read_text(encoding="utf-8"))
        _write(args.output, build_bundle(signed, request["operation"]))
        return 0
    if args.confirm != hp.BUCKET:
        raise Refused("confirm-must-equal-sandbox-bucket")
    import bakata_ops_pull_entry as entry
    workers = entry.build_workers(entry.boto3_session_factory(), enabled=True)
    now = dt.datetime.now(dt.timezone.utc)
    previous = workers.slot.read()
    row = previous["row"] if previous else None
    if (row and row.get("schema") == hp.SLOT_SCHEMA and row["state"] == "idle"
            and row["sequence"] == args.sequence
            and row["host_epoch"] == args.host_epoch):
        print(json.dumps(hp.slot_summary(previous), sort_keys=True))
        print("already idle at this identity; nothing written", file=sys.stderr)
        return 0
    claim = workers.slot.write_state(
        "idle", previous=previous, host_epoch=args.host_epoch,
        sequence=args.sequence, now=now)
    print(json.dumps(hp.slot_summary(claim), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
