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
import getpass
import hashlib
import json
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


def prove(document, *, operation, registry_raw, now, install_pins=None):
    """Both consumers must accept the document before it is released."""
    hp._approval_document(document, operation, install_pins=install_pins)
    owner_approval.verify(
        envelope.canonical(document), operation,
        destination=destination_for(operation),
        load_keys=lambda: registry_raw, now=lambda: now)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--custody", type=Path, required=True,
                        help="custody root holding owner-authorization/")
    parser.add_argument("--public", type=Path, required=True,
                        help="directory with public-keys.json")
    parser.add_argument("--registry", type=Path, required=True,
                        help="the Host owner-keys.json this approval targets")
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    request = json.loads(args.request.read_text(encoding="utf-8"))
    if type(request) is not dict or not {"operation", "approval"} <= set(request) \
            or set(request) - {"operation", "approval", "install_pins"}:
        raise Refused("invalid-request")
    registry_raw = args.registry.read_bytes()
    published = key_ceremony.load_published(args.public)
    passphrase = getpass.getpass("owner custody passphrase: ")
    private = key_ceremony.open_custody(
        args.custody, CUSTODY_PURPOSE, passphrase, published)
    key_id = resolve_key_id(private, registry_raw)
    document = build_signed_approval(
        operation=request["operation"], approval=request["approval"],
        private=private, key_id=key_id,
        install_pins=request.get("install_pins"))
    import datetime as dt
    prove(document, operation=request["operation"], registry_raw=registry_raw,
          now=dt.datetime.fromtimestamp(
              document["owner_act"]["signed_at"], dt.timezone.utc),
          install_pins=request.get("install_pins"))
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(envelope.canonical(document).decode("utf-8") + "\n")
    print("signed %s %s: key_id=%s approval_sha256=%s" % (
        request["operation"]["type"], request["operation"]["operation_id"],
        key_id, hashlib.sha256(envelope.canonical(
            document["approval"])).hexdigest()))


if __name__ == "__main__":
    main()
