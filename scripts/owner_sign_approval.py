#!/usr/bin/env python3
"""Sign one approval row for a Bakatá control act with an offline custody key.

Custody must live outside any git worktree (enforced by the ceremony module).
The private key is decrypted in memory only and is never printed or written.
The emitted row is the ``release_dual_approval`` structure the Control
consumer verifies against pinned keys; ``execution_authorized`` is always
false. The passphrase is prompted, never passed on the command line.
"""
import argparse
import base64
import datetime as dt
import getpass
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/ops-control"))
sys.path.insert(0, str(ROOT / "infra/host-agent"))

import host_agent_ed25519 as ed  # noqa: E402
import offline_key_ceremony as key_ceremony  # noqa: E402
import release_dual_approval as dual  # noqa: E402

ROLE_CUSTODY = {"owner": "owner-authorization",
                "verifier": "verifier-attestation",
                "observer": "observer-attestation"}


def _public_raw(private):
    from cryptography.hazmat.primitives import serialization
    return private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def build_row(*, payload, role, purpose, private, key_id, signer_id, signed_at):
    """Sign the canonical (role, purpose, payload digest) message."""
    digest = dual.payload_sha256(payload)
    message = dual.signing_message(role=role, purpose=purpose,
                                   payload_sha256=digest)
    row = {"schema": dual.SCHEMA, "purpose": purpose, "role": role,
           "signer_id": signer_id, "key_id": key_id,
           "fingerprint": hashlib.sha256(_public_raw(private)).hexdigest(),
           "payload_sha256": digest,
           "signature_b64": base64.b64encode(
               private.sign(message)).decode("ascii"),
           "signed_at": signed_at, "execution_authorized": False}
    dual.validate_approval(row, role=role, purpose=purpose,
                           expected_payload_sha256=digest)
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--custody", type=Path, required=True,
                        help="custody root holding <purpose>/private-key.enc")
    parser.add_argument("--public", type=Path, required=True,
                        help="directory with public-keys.json")
    parser.add_argument("--payload", type=Path, required=True,
                        help="JSON payload the approval covers")
    parser.add_argument("--role", choices=sorted(ROLE_CUSTODY), required=True)
    parser.add_argument("--purpose", required=True,
                        help="act purpose signed by this role")
    parser.add_argument("--signer-id", required=True)
    parser.add_argument("--generation", type=int, default=1)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    payload = json.loads(args.payload.read_text(encoding="utf-8"))
    published = key_ceremony.load_published(args.public)
    custody_purpose = ROLE_CUSTODY[args.role]
    passphrase = getpass.getpass("custody passphrase for %s: " % args.role)
    private = key_ceremony.open_custody(args.custody, custody_purpose,
                                       passphrase, published)
    key_id = ed.key_id_for(
        custody_purpose,
        base64.urlsafe_b64encode(_public_raw(private)).rstrip(b"=")
        .decode("ascii"), args.generation)
    row = build_row(
        payload=payload, role=args.role, purpose=args.purpose, private=private,
        key_id=key_id, signer_id=args.signer_id,
        signed_at=dt.datetime.now(dt.timezone.utc).isoformat())
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(row, stream, sort_keys=True, indent=2)
        stream.write("\n")
    print("signed %s for %s: key_id=%s" % (args.purpose, args.role, key_id))


if __name__ == "__main__":
    main()
