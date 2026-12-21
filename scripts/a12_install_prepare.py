#!/usr/bin/env python3
"""Assemble a closed release.install bundle for the sandbox, offline.

Set BAKATA_HOST_AGENT_SANDBOX_TARGET to the sandbox target document. The
preparation-only plan retains its existing "production" wire label; it does
not choose the destination. Supply the exact signer request, its signed
approval, the corresponding public owner registry, and reviewed Control
inputs (plan, owner act, staging pins and latch snapshot).

--grant supplies {"sandbox_grant": {"payload": ..., "owner": ..., "verifier": ...}}
for the sandbox first install. Legacy Gen16 and rollback references can still
be assembled offline, but the sandbox dispatcher will not accept them.
The dispatcher verifies the grant, anchor and live latch. This tool neither
issues a grant nor checks Host custody, live validity or staged state.
Signature verification uses the supplied public registry at approved_at.

For ``--resume``, supply the current ``send-intent`` latch snapshot and the
original sandbox grant and signed approval. The dispatcher verifies the
snapshot against live storage; offline assembly is not a resume authorization.

The new --output file receives one JSON line. Stdout prints that same line
followed by the standard base64 of the file bytes for workflow pull_bundle.
There is no signing, publishing or dispatch here.
"""
import argparse
import base64
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True

# The entry and signer resolve the configured target on import. Load them in
# the guarded CLI path so a bad sandbox selection is a normal refusal.
OPERATION_FIELDS = ("operation_id", "nonce", "host_epoch", "sequence",
                    "not_before", "claim_before")


class Refused(ValueError):
    """The supplied inputs cannot produce a bundle."""


def _document(envelope, path, *, missing=None):
    try:
        if path is not None:
            return envelope.json_object(path.read_bytes())
    except FileNotFoundError:
        if missing is None:
            raise
    raise Refused(missing)


def _check_grant(entry, bundle, grant, operation, *, resume=False):
    # Never let the separate grant input override data from any other input.
    if set(grant) - entry.INSTALL_GRANT_FIELDS:
        raise Refused("invalid-bundle")
    bundle.update(grant)
    if resume and "sandbox_grant" not in bundle:
        raise Refused("resume-requires-sandbox-install")
    if not entry.install_bundle_shape(bundle, for_dispatch=False):
        raise Refused("rollback-grant-required" if set(grant) == {"rollback"}
                      and not grant["rollback"] else "invalid-bundle")
    if "sandbox_grant" in bundle:
        from release_sandbox_grant import build_payload
        payload = bundle["sandbox_grant"]["payload"]
        version = entry.hp._opaque(payload.get("intake_version_id"))
        expected = build_payload(target=entry.hp.TARGET, operation=operation,
                                 latch=bundle["latch"], intake_version_id=version, resume=resume)
        if entry.requests._canonical(payload) != entry.requests._canonical(expected):
            raise Refused("sandbox-grant-binding-mismatch")
    elif "case_pin" in bundle:
        entry.recovery_coordinator.validate_case(bundle["case_pin"])
    else:
        ref = bundle["rollback"]
        try:
            entry.hp._opaque(ref["intake_version_id"])
        except entry.hp.Rejected:
            raise Refused("rollback-grant-required") from None
        if not entry.pull_closeout._hex(ref["predecessor_correlation_id"]):
            raise Refused("rollback-grant-required")


def _run(args):
    try:
        import bakata_ops_pull_entry as entry
        hp = entry.hp
        selected = hp.resolve_target()
    except ValueError:
        raise Refused("sandbox-target-required") from None
    if not selected.sandbox or selected != hp.TARGET:
        raise Refused("sandbox-target-required")

    import owner_sign_host_approval as signer
    envelope = signer.envelope
    grant = _document(envelope, args.grant, missing="grant-required")
    signed = _document(envelope, args.signed, missing="signed-approval-required")
    request = _document(envelope, args.request)
    if set(request) != {"operation", "approval", "install_pins"}:
        raise Refused("invalid-install-request")
    operation = hp.validate_operation(request["operation"])
    if operation["type"] != hp.RELEASE_INSTALL or operation["approval"] is not None:
        raise Refused("invalid-install-request")
    approval = hp.validate_approval(request["approval"], operation)
    plan = _document(envelope, args.plan)
    staging = _document(envelope, args.staging)
    parameters = hp.stage_parameters(plan, operation_id=operation["operation_id"],
                                     staging=staging, kind=hp.RELEASE_INSTALL)
    if parameters != operation["parameters"]:
        raise Refused("plan-pin-mismatch")

    act = _document(envelope, args.owner_act)
    hp.validate_owner_act(act, plan=plan, operation=operation,
                          owner_sub=approval["owner_sub"])
    if hp.build_approval(operation, act) != approval:
        raise Refused("approval-request-mismatch")
    latch = _document(envelope, args.latch)
    pins = hp._install_reservation(latch, request["install_pins"], parameters["correlation_id"],
                                   resume=args.resume)
    bundle = {
        "owner_act": act, "signed_approval": signed, "staging": staging,
        "install_pins": pins, "latch": latch,
        **{name: operation[name] for name in OPERATION_FIELDS},
    }
    _check_grant(entry, bundle, grant, operation, resume=args.resume)
    if hp._approval_document(signed, operation, install_pins=pins) != approval:
        raise Refused("signed-approval-binding-mismatch")
    approved_at = envelope._stamp(approval["approved_at"])
    signer.check_window(operation, approval, approved_at)
    signer.prove(signed, operation=operation, registry_raw=args.registry.read_bytes(),
                 now=approved_at)

    text = json.dumps(bundle, sort_keys=True, separators=(",", ":"), allow_nan=False)
    raw = (text + "\n").encode("ascii")
    with args.output.open("xb") as stream:
        stream.write(raw)
    print(text)
    print(base64.b64encode(raw).decode("ascii"))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    for name, help_text in (
        ("plan", "exact preparation-only plan JSON"),
        ("request", "exact install signer request JSON, including install_pins"),
        ("registry", "public owner-keys.json used to verify the signature"),
        ("owner-act", "reviewed Control owner act bound to the plan and operation"),
        ("staging", "reviewed staging pins JSON"),
        ("latch", "reviewed latch claim JSON (reserved, or current send-intent with --resume)"),
        ("output", "new file for the closed JSON bundle"),
    ):
        parser.add_argument("--" + name, type=Path, required=True, help=help_text)
    parser.add_argument("--signed", type=Path, help="required external owner-signed approval JSON")
    parser.add_argument("--grant", type=Path, help="required sandbox grant or legacy reference JSON")
    parser.add_argument("--resume", action="store_true",
                        help="assemble the same sandbox install from the current send-intent")
    args = parser.parse_args(argv)
    try:
        return _run(args)
    except (ValueError, OSError, RuntimeError) as exc:
        print("refused: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
