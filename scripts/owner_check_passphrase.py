#!/usr/bin/env python3
"""Check the owner custody passphrase locally. Signs nothing, writes nothing.

Decrypts the owner-authorization key in memory, confirms it matches the
published public key and (optionally) the Host owner registry, then discards
it. The passphrase is prompted on the console and never printed or stored.
"""
import argparse
import base64
import getpass
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
for _folder in ("scripts", "infra/host-agent"):
    sys.path.insert(0, str(ROOT / _folder))

import host_agent_ed25519 as ed  # noqa: E402
import offline_key_ceremony as key_ceremony  # noqa: E402

PURPOSE = "owner-authorization"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--custody", type=Path, required=True)
    parser.add_argument("--public", type=Path, required=True)
    parser.add_argument("--registry", type=Path)
    args = parser.parse_args(argv)
    published = key_ceremony.load_published(args.public)
    passphrase = getpass.getpass("owner custody passphrase: ")
    try:
        private = key_ceremony.open_custody(args.custody, PURPOSE, passphrase,
                                            published)
    except key_ceremony.CeremonyError as exc:
        print("FAIL: the custody did not open (%s)" % exc)
        return 1
    from cryptography.hazmat.primitives import serialization
    raw = private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    public = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    print("OK: passphrase opens the owner-authorization key.")
    if args.registry is not None:
        registry = ed.Registry.from_document(args.registry.read_bytes())
        found = [entry.key_id for entry in registry.keys.values()
                 if entry.purpose == PURPOSE and entry.public_key == public]
        if len(found) != 1:
            print("FAIL: the key is not registered as owner-authorization "
                  "in the given registry")
            return 1
        print("OK: key registered in the Host registry as %s" % found[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
