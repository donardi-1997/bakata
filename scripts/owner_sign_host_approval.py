#!/usr/bin/env python3
"""Sign the Host Agent owner approval (stage, install, observe) offline.

``owner_sign_approval.py`` emits the Control ``release_dual_approval`` row; the
Host Agent consumes a different object: ``bakata-host-agent-signed-approval-v1``
= {approval, owner_act}, where ``owner_act`` is an Ed25519
``bakata-host-agent-act-v1`` act of purpose ``owner-authorization`` whose
payload is derived from the approval, its operation and its slot destination.
This tool builds exactly that object with the existing derivation
(``host_agent_owner_approval.payload_for``) and signing message, then proves
it before writing: the Control projection validator and the Host verifier must
both accept it against the Host owner registry. Nothing is executed or
published here and the private key is only decrypted in memory (passphrase
prompted on the console, never on the command line).

The request file is ``{"operation": <slot operation>, "approval": <host
approval>, "install_pins": <optional, install only>}``. The signer cannot
choose time or sequence: ``signed_at`` is the approval's ``approved_at`` and
the act sequence is the operation's, as both verifiers require.
"""
import argparse
import base64
import datetime as dt
import getpass
import hashlib
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
for _folder in ("scripts", "infra/ops-control", "infra/host-agent"):
    sys.path.insert(0, str(ROOT / _folder))

import host_agent_envelope as envelope  # noqa: E402
import host_agent_ed25519 as ed  # noqa: E402
import host_agent_owner_approval as owner_approval  # noqa: E402
import offline_key_ceremony as key_ceremony  # noqa: E402
import release_host_pull as hp  # noqa: E402

CUSTODY_PURPOSE = owner_approval.PURPOSE
PASSPHRASE_ATTEMPTS = 3
# The one ceremony failure a re-typed passphrase can fix; all others are final.
DECRYPTION_FAILURE = "RESTORE FAILED: wrong passphrase or corrupted custody file"


class Refused(ValueError):
    """The request cannot be signed as stated."""


def _public_raw(private):
    from cryptography.hazmat.primitives import serialization
    return private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def destination_for(operation):
    return "s3://" + hp.BUCKET + "/" + hp.approval_key(operation["operation_id"])


def resolve_key_id(private, registry_raw):
    """The registry key id of this private key; the signer never invents one."""
    public = _b64(_public_raw(private))
    registry = ed.Registry.from_document(registry_raw)
    found = [entry.key_id for entry in registry.keys.values()
             if entry.purpose == CUSTODY_PURPOSE and entry.public_key == public]
    if len(found) != 1:
        raise Refused("owner-key-not-in-host-registry")
    return found[0]


def build_signed_approval(*, operation, approval, private, key_id,
                          install_pins=None):
    """Return the signed approval object for one exact operation.

    Raises ``Refused`` (or the verifiers' own rejection) instead of ever
    returning an object the Control projection or the Host would refuse.
    """
    operation = hp.validate_operation(operation)
    approval = hp.validate_approval(approval, operation)
    is_install = operation["type"] == hp.RELEASE_INSTALL
    if is_install != (install_pins is not None):
        raise Refused("install-pins-required-exactly-for-install")
    if is_install:
        install_pins = hp.install_approval_pins(install_pins)
    payload = owner_approval.payload_for(
        approval, operation, destination_for(operation),
        install_pins=install_pins)
    act = {"schema": ed.ACT_SCHEMA, "purpose": CUSTODY_PURPOSE,
           "key_id": key_id, "alg": "ed25519",
           "signed_at": int(envelope._stamp(
               approval["approved_at"]).timestamp()),
           "sequence": operation["sequence"], "payload": payload}
    act["signature_ed25519"] = _b64(private.sign(ed.signing_message(act)))
    document = json.loads(envelope.canonical(
        {"schema": owner_approval.SCHEMA, "approval": approval,
         "owner_act": act}))
    return document


def trust_loader(trust_path, anchor_path, previous_path=None):
    """Same shape as the Host's custody loader, from files the owner supplies."""
    def load():
        row = owner_approval.parse_trust(Path(trust_path).read_bytes())
        previous = (Path(previous_path).read_bytes()
                    if previous_path else None)
        return dict(row, anchor=Path(anchor_path).read_bytes(),
                    previous_anchor=previous)
    return load


def prove(document, *, operation, registry_raw, now, load_trust=None):
    """Both consumers must accept the document before it is released.

    The pins proven are the ones that were signed, never the raw request.
    ``load_trust`` additionally enforces the Host custody gate (anchor, floor,
    epoch, per-key watermark); without it that gate is NOT checked.
    """
    pins = document["owner_act"]["payload"].get("install")
    hp._approval_document(document, operation, install_pins=pins)
    owner_approval.verify(
        envelope.canonical(document), operation,
        destination=destination_for(operation),
        load_keys=lambda: registry_raw, now=lambda: now,
        load_trust=load_trust)


def check_window(operation, approval, now):
    start = envelope._stamp(operation["not_before"])
    end = envelope._stamp(operation["claim_before"])
    if not start <= now < end:
        raise Refused("operation-window-not-open-now")
    if envelope._stamp(approval["approved_at"]) > now:
        raise Refused("approved-at-in-future")


def unlock_custody(custody_dir, published):
    """Prompt until the owner key decrypts, at most ``PASSPHRASE_ATTEMPTS``."""
    for attempt in range(1, PASSPHRASE_ATTEMPTS + 1):
        try:
            return key_ceremony.open_custody(
                custody_dir, CUSTODY_PURPOSE,
                getpass.getpass("owner custody passphrase: "), published)
        except key_ceremony.CeremonyError as exc:
            if str(exc) != DECRYPTION_FAILURE or attempt == PASSPHRASE_ATTEMPTS:
                raise
        print("could not decrypt the custody file (attempt %d/%d); try again"
              % (attempt, PASSPHRASE_ATTEMPTS), file=sys.stderr)


def summary(operation, approval, install_pins):
    rows = [("target", "%s bucket=%s host_id=%s" % (
                "sandbox" if hp.TARGET.sandbox else "PRODUCTION",
                hp.BUCKET, hp.HOST_ID)),
            ("type", operation["type"]),
            ("operation_id", operation["operation_id"]),
            ("nonce", operation["nonce"]),
            ("host_epoch/sequence", "%s/%s" % (
                operation["host_epoch"], operation["sequence"])),
            ("parameters_sha256", operation["parameters_sha256"]),
            ("window", "%s .. %s" % (operation["not_before"],
                                     operation["claim_before"])),
            ("approved_at", approval["approved_at"]),
            ("destination", destination_for(operation)),
            ("install_pins", json.dumps(install_pins, sort_keys=True)
             if install_pins is not None else "-")]
    return "\n".join("  %-20s %s" % row for row in rows)


def main(argv=None, *, now=None, ask=input):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--custody", type=Path, required=True,
                        help="custody root holding owner-authorization/")
    parser.add_argument("--public", type=Path, required=True,
                        help="directory with public-keys.json")
    parser.add_argument("--registry", type=Path, required=True,
                        help="the Host owner-keys.json this approval targets")
    parser.add_argument("--target", choices=("sandbox", "prod"), required=True,
                        help="must equal the target the environment selects")
    parser.add_argument("--trust", type=Path)
    parser.add_argument("--anchor", type=Path)
    parser.add_argument("--previous-anchor", type=Path)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        return _run(args, now=now, ask=ask)
    except (Refused, ed.Invalid, envelope.Invalid, hp.Rejected,
            key_ceremony.CeremonyError, OSError, ValueError) as exc:
        print("refused: %s" % exc.__class__.__name__ + ": " + str(exc),
              file=sys.stderr)
        return 2


def _run(args, *, now, ask):
    if (args.target == "sandbox") != bool(hp.TARGET.sandbox):
        raise Refused("target-flag-does-not-match-environment")
    if bool(args.trust) != bool(args.anchor):
        raise Refused("trust-and-anchor-go-together")
    if args.output.exists():
        raise Refused("output-exists")
    request = json.loads(args.request.read_text(encoding="utf-8"))
    if type(request) is not dict or not {"operation", "approval"} <= set(request) \
            or set(request) - {"operation", "approval", "install_pins"}:
        raise Refused("invalid-request")
    operation = hp.validate_operation(request["operation"])
    approval = hp.validate_approval(request["approval"], operation)
    pins = request.get("install_pins")
    if (operation["type"] == hp.RELEASE_INSTALL) != (pins is not None):
        raise Refused("install-pins-required-exactly-for-install")
    pins = hp.install_approval_pins(pins) if pins is not None else None
    clock = now or dt.datetime.now(dt.timezone.utc)
    check_window(operation, approval, clock)
    print("You are about to sign this owner authorization:")
    print(summary(operation, approval, pins))
    if args.trust is None:
        print("  WARNING: Host trust floor (anchor/epoch/watermark) NOT checked")
    expected = operation["operation_id"][:12]
    for attempt in range(3):
        if ask("type %s to continue (attempt %d/3): " % (expected, attempt + 1)
               ).strip().lower() == expected:
            break
    else:
        raise Refused("not-confirmed")
    registry_raw = args.registry.read_bytes()
    published = key_ceremony.load_published(args.public)
    private = unlock_custody(args.custody, published)
    key_id = resolve_key_id(private, registry_raw)
    # The prompts can outlast the window: check again at the time of signing.
    check_window(operation, approval,
                 now or dt.datetime.now(dt.timezone.utc))
    document = build_signed_approval(
        operation=operation, approval=approval, private=private,
        key_id=key_id, install_pins=pins)
    loader = (trust_loader(args.trust, args.anchor, args.previous_anchor)
              if args.trust else None)
    prove(document, operation=operation, registry_raw=registry_raw,
          now=clock, load_trust=loader)
    raw = envelope.canonical(document) + b"\n"
    temporary = args.output.with_name(args.output.name + ".partial")
    with temporary.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, args.output)
    print("signed %s %s: key_id=%s approval_sha256=%s signed_payload_sha256=%s" % (
        operation["type"], operation["operation_id"], key_id,
        hashlib.sha256(envelope.canonical(document["approval"])).hexdigest(),
        hashlib.sha256(envelope.canonical(
            document["owner_act"]["payload"])).hexdigest()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
