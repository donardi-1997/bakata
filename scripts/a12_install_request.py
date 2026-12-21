#!/usr/bin/env python3
"""Write the unsigned release.install owner act or signer request, offline.

Set BAKATA_HOST_AGENT_SANDBOX_TARGET to the sandbox target document.

With --emit-owner-act the output is the Control owner act for the identity and
plan. Its window is not_before plus the A-12 window, and approved_at is
not_before. It records the supplied authorization; it is not a signature.

With --owner-act the output is the closed {operation, approval, install_pins} JSON that
owner_sign_host_approval.py signs and a12_install_prepare.py consumes as
--request.

--identity supplies exactly operation_id, nonce, host_epoch, sequence,
not_before, owner_sub and authorization. --owner-act supplies the reviewed
owner act for that identity and plan; claim_before and approved_at come from
it. --install-pins supplies the reviewed latch_generation,
latch_nonce and reserve_pins, which must equal the reserved --latch snapshot
({row, etag, version_id}) for the plan's correlation_id.

The window may be not yet open, but must not have expired. The new --output
file receives one canonical JSON line. There is no signing, AWS access or
dispatch here. The latch snapshot is not checked against live storage.
"""
import argparse
import datetime as dt
from pathlib import Path
import sys

sys.dont_write_bytecode = True

import a12_stage_prepare as stage_prepare

IDENTITY_FIELDS = {"operation_id", "nonce", "host_epoch", "sequence",
                   "not_before", "owner_sub", "authorization"}


class Refused(ValueError):
    """The supplied inputs cannot produce the requested document."""


def _operation(hp, plan, staging, identity, claim_before):
    """The one operation build shared by both modes."""
    parameters = hp.stage_parameters(
        plan, operation_id=identity["operation_id"], staging=staging,
        kind=hp.RELEASE_INSTALL)
    return hp.build_operation(
        hp.RELEASE_INSTALL, parameters, claim_before=claim_before,
        **{name: identity[name] for name in (
            "operation_id", "nonce", "host_epoch", "sequence", "not_before")})


def _run(args, now):
    hp = stage_prepare._sandbox_control()
    # The signer resolves the configured target on import, so load it after
    # the sandbox guard. Only its window check is used.
    import owner_sign_host_approval as signer

    if args.output.exists() or args.output.is_symlink():
        raise Refused("output-exists")
    read = stage_prepare._document
    plan = read(args.plan)
    identity = stage_prepare._closed(read(args.identity), IDENTITY_FIELDS,
                                     "invalid-operation-identity")
    staging = read(args.staging)
    if args.emit_owner_act:
        # Same window and approval-time convention as the other A-12 requests.
        from a12_observe_prepare import WINDOW
        start = dt.datetime.fromisoformat(hp._time(identity["not_before"]))
        operation = _operation(hp, plan, staging, identity, start + WINDOW)
        act = hp.build_owner_act(
            plan, operation, owner_sub=identity["owner_sub"], approved_at=start,
            authorization=identity["authorization"])
    else:
        act = stage_prepare._closed(read(args.owner_act), hp.OWNER_ACT_FIELDS,
                                    "invalid-owner-act")
        operation = _operation(hp, plan, staging, identity, act["claim_before"])
        hp.validate_owner_act(act, plan=plan, operation=operation,
                              owner_sub=identity["owner_sub"])
        if identity["authorization"] != act["authorization"]:
            raise Refused("authorization-mismatch")
    approval = hp.build_approval(operation, act)
    pins = hp._install_reservation(read(args.latch), read(args.install_pins),
                                   operation["parameters"]["correlation_id"])
    # Preparing before the window opens is fine; after it closes is not.
    approved_at = signer.envelope._stamp(approval["approved_at"])
    signer.check_window(operation, approval, max(now, approved_at))
    result = act if args.emit_owner_act else {
        "operation": operation, "approval": approval, "install_pins": pins}
    raw = signer.envelope.canonical(result) + b"\n"
    stage_prepare._write(args.output, raw)
    return 0


def main(argv=None, *, now=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    for name, help_text in (
        ("plan", "exact preparation-only plan JSON"),
        ("staging", "reviewed staging pins JSON"),
        ("latch", "reviewed reserved latch claim JSON"),
        ("identity", "exact operation identity JSON"),
        ("install-pins", "reviewed install approval pins JSON"),
        ("output", "new file for the owner act or unsigned request JSON"),
    ):
        parser.add_argument("--" + name, type=Path, required=True, help=help_text)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--owner-act", type=Path,
                      help="write the signer request from this owner act")
    mode.add_argument("--emit-owner-act", action="store_true",
                      help="write the owner act instead")
    args = parser.parse_args(argv)
    try:
        return _run(args, now or dt.datetime.now(dt.timezone.utc))
    except (ValueError, OSError) as exc:
        print("refused: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
