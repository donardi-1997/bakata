#!/usr/bin/env python3
"""Offline Ed25519 key ceremony with encrypted software custody.

Run this YOURSELF on an offline machine. The passphrase is read with
getpass and never echoed, logged or written in clear. Only public
artifacts are printed/written unencrypted (public keys, fingerprints,
SHA256SUMS). Private keys exist only inside the encrypted file.

Usage:
  python scripts/offline_key_ceremony.py --out DIR
  python scripts/offline_key_ceremony.py --out DIR --verify-restore

Purposes: owner (authorizes the exact operation), verifier (attests
evidence), observer (signs the post-install closeout observation).
One key per purpose, never reused, never shared between people or
services.
"""
import argparse
import base64
import datetime as dt
import getpass
import hashlib
import json
import os
import secrets
import sys

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives import hashes

PURPOSES = ("owner", "verifier", "observer")
SCHEMA_ENC = "bakata-offline-key-custody-v1"
SCHEMA_PUB = "bakata-public-keys-v1"
ITERATIONS = 600_000


def _b64(raw):
    return base64.b64encode(raw).decode("ascii")


def _derive(passphrase, salt):
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                     iterations=ITERATIONS)
    return base64.urlsafe_b64encode(kdf.derive(passphrase.encode("utf-8")))


def _public_entry(purpose, public_raw):
    fingerprint = hashlib.sha256(public_raw).hexdigest()
    return {"purpose": purpose, "key_id": purpose + "-" + fingerprint[:16],
            "public_key_b64": _b64(public_raw), "fingerprint_sha256": fingerprint,
            "algorithm": "ed25519", "created_at":
            dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def _write_public(out, entries):
    public = {"schema": SCHEMA_PUB, "keys": entries}
    raw = json.dumps(public, sort_keys=True, indent=2).encode() + b"\n"
    (out / "public-keys.json").write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    (out / "SHA256SUMS").write_text(
        digest + "  public-keys.json\n", encoding="ascii")
    print("public-keys.json written. Fingerprints:")
    for entry in entries:
        print("  %-8s %s" % (entry["purpose"], entry["fingerprint_sha256"]))


def ceremony(out):
    out.mkdir(parents=True, exist_ok=True)
    if (out / "private-keys.enc").exists():
        sys.exit("refusing to overwrite existing private-keys.enc")
    passphrase = getpass.getpass("Custody passphrase (min 12 chars, not echoed): ")
    if len(passphrase) < 12:
        sys.exit("passphrase too short")
    if getpass.getpass("Repeat passphrase: ") != passphrase:
        sys.exit("passphrases do not match")
    material, entries = {}, []
    for purpose in PURPOSES:
        private = Ed25519PrivateKey.generate()
        public_raw = private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        private_raw = private.private_bytes(
            serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
            serialization.NoEncryption())
        material[purpose] = {"private_raw_b64": _b64(private_raw),
                             "public_raw_b64": _b64(public_raw)}
        entries.append(_public_entry(purpose, public_raw))
    salt = secrets.token_bytes(16)
    token = Fernet(_derive(passphrase, salt)).encrypt(
        json.dumps(material, sort_keys=True).encode())
    payload = {"schema": SCHEMA_ENC, "kdf": {"name": "pbkdf2-sha256",
               "iterations": ITERATIONS, "salt_b64": _b64(salt)},
               "token": token.decode("ascii")}
    (out / "private-keys.enc").write_bytes(
        json.dumps(payload, sort_keys=True, indent=2).encode() + b"\n")
    del material, passphrase
    _write_public(out, entries)
    print("private-keys.enc written: copy it to TWO separate locations.")


def verify_restore(out):
    payload = json.loads((out / "private-keys.enc").read_bytes())
    if payload.get("schema") != SCHEMA_ENC:
        sys.exit("invalid custody file")
    public = json.loads((out / "public-keys.json").read_bytes())
    passphrase = getpass.getpass("Custody passphrase: ")
    kdf = payload["kdf"]
    clear = Fernet(_derive(passphrase, base64.b64decode(kdf["salt_b64"]))).decrypt(
        payload["token"].encode("ascii"))
    material = json.loads(clear)
    expected = {entry["purpose"]: entry["fingerprint_sha256"]
                for entry in public["keys"]}
    for purpose in PURPOSES:
        raw = base64.b64decode(material[purpose]["public_raw_b64"])
        if hashlib.sha256(raw).hexdigest() != expected[purpose]:
            sys.exit("RESTORE FAILED: fingerprint mismatch for " + purpose)
    print("RESTORE OK: all three public fingerprints match.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True)
    parser.add_argument("--verify-restore", action="store_true")
    args = parser.parse_args()
    out = __import__("pathlib").Path(args.out)
    if args.verify_restore:
        verify_restore(out)
    else:
        ceremony(out)


if __name__ == "__main__":
    main()
