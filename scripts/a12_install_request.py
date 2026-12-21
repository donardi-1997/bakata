#!/usr/bin/env python3
"""Write the unsigned release.install signer request for the sandbox, offline.

Set BAKATA_HOST_AGENT_SANDBOX_TARGET to the sandbox target document. The
output is the closed {operation, approval, install_pins} JSON that
owner_sign_host_approval.py signs and a12_install_prepare.py consumes as
--request.

--identity supplies exactly operation_id, nonce, host_epoch, sequence,
not_before, owner_sub and authorization. --owner-act supplies the reviewed
Control owner act for that identity and plan; claim_before and approved_at
come from it. --install-pins supplies the reviewed latch_generation,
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
    """The supplied inputs cannot produce a signer request."""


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
    act = stage_prepare._closed(read(args.owner_act), hp.OWNER_ACT_FIELDS,
                                "invalid-owner-act")
    parameters = hp.stage_parameters(
        plan, operation_id=identity["operation_id"], staging=read(args.staging),
        kind=hp.RELEASE_INSTALL)
    operation = hp.build_operation(
        hp.RELEASE_INSTALL, parameters, claim_before=act["claim_before"],
        **{name: identity[name] for name in (
            "operation_id", "nonce", "host_epoch", "sequence", "not_before")})
    hp.validate_owner_act(act, plan=plan, operation=operation,
                          owner_sub=identity["owner_sub"])
    if identity["authorization"] != act["authorization"]:
        raise Refused("authorization-mismatch")
    approval = hp.build_approval(operation, act)
    pins = hp._install_reservation(read(args.latch), read(args.install_pins),
                                   parameters["correlation_id"])
    # Preparing before the window opens is fine; after it closes is not.
    approved_at = signer.envelope._stamp(approval["approved_at"])
    signer.check_window(operation, approval, max(now, approved_at))
    raw = signer.envelope.canonical(
        {"operation": operation, "approval": approval, "install_pins": pins}) + b"\n"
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
        ("owner-act", "reviewed Control owner act bound to the plan and identity"),
        ("output", "new file for the unsigned request JSON"),
    ):
        parser.add_argument("--" + name, type=Path, required=True, help=help_text)
    args = parser.parse_args(argv)
    try:
        return _run(args, now or dt.datetime.now(dt.timezone.utc))
    except (ValueError, OSError) as exc:
        print("refused: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
