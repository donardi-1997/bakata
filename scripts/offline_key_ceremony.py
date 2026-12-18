#!/usr/bin/env python3
"""Offline Ed25519 key ceremony with encrypted software custody.

Run this YOURSELF on an offline machine. The passphrase is read with
getpass and never echoed, logged or written in clear. Only public
artifacts are printed/written unencrypted (public keys, fingerprints,
SHA256SUMS). Private keys exist only inside the encrypted file.

Usage:
  python scripts/offline_key_ceremony.py --out DIR
  python scripts/offline_key_ceremony.py --out DIR --verify-restore

Purposes follow docs/host-agent-ed25519-contract.md and the Host registry
(infra/host-agent/host_agent_ed25519.py, PURPOSES):

* owner-authorization: the owner authorizes the exact operation.
* verifier-attestation: an independent verifier attests evidence.
* host-identity: the host identity that produced the observation.

Service mapping: the observer service that signs the post-install closeout
observation uses the host-identity key; there is no separate "observer"
purpose. One key per purpose, never reused, never shared between people or
services.
"""
import argparse
import base64
import datetime as dt
import getpass
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

PURPOSES = ("owner-authorization", "verifier-attestation", "host-identity")
SCHEMA_ENC = "bakata-offline-key-custody-v1"
SCHEMA_PUB = "bakata-public-keys-v1"
KDF_NAME = "pbkdf2-sha256"
ITERATIONS = 600_000
MIN_ITERATIONS = 100_000
MAX_ITERATIONS = 2_000_000
MIN_PASSPHRASE = 12
KEY_ID_GENERATION = 1
CUSTODY_FILE = "private-keys.enc"
PUBLIC_FILE = "public-keys.json"
SUMS_FILE = "SHA256SUMS"


class CeremonyError(RuntimeError):
    """Controlled, operator-safe failure; never carries private material."""


def _restore_fail(message):
    raise CeremonyError("RESTORE FAILED: " + message)


def _b64(raw):
    return base64.b64encode(raw).decode("ascii")


def _unb64(value, name):
    if type(value) is not str or not value:
        _restore_fail("invalid " + name)
    try:
        return base64.b64decode(value, validate=True)
    except (TypeError, ValueError):
        _restore_fail("invalid " + name)


def _derive(passphrase, salt, iterations=ITERATIONS):
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                     iterations=iterations)
    return base64.urlsafe_b64encode(kdf.derive(passphrase.encode("utf-8")))


def _public_entry(purpose, public_raw):
    fingerprint = hashlib.sha256(public_raw).hexdigest()
    return {"purpose": purpose,
            "key_id": "%s-%d-%s" % (purpose, KEY_ID_GENERATION,
                                    fingerprint[:12]),
            "public_key_b64": _b64(public_raw),
            "fingerprint_sha256": fingerprint,
            "algorithm": "ed25519", "created_at":
            dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def _write_public(out, entries):
    public = {"schema": SCHEMA_PUB, "keys": entries}
    raw = json.dumps(public, sort_keys=True, indent=2).encode() + b"\n"
    (out / PUBLIC_FILE).write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    (out / SUMS_FILE).write_text(
        digest + "  " + PUBLIC_FILE + "\n", encoding="ascii")
    print(PUBLIC_FILE + " written. Fingerprints:")
    for entry in entries:
        print("  %-20s %s" % (entry["purpose"], entry["fingerprint_sha256"]))


def _reject_git_worktree(out):
    resolved = out.resolve()
    for directory in (resolved, *resolved.parents):
        if (directory / ".git").exists():
            raise CeremonyError(
                "refusing --out inside a git worktree (%s); custody "
                "artifacts must stay outside version control" % directory)


def _check_passphrase(passphrase):
    if type(passphrase) is not str:
        raise CeremonyError("passphrase must be text")
    if len(passphrase) < MIN_PASSPHRASE:
        raise CeremonyError(
            "passphrase too short (min %d characters)" % MIN_PASSPHRASE)
    compact = "".join(passphrase.split())
    if not compact:
        raise CeremonyError("passphrase must not be only whitespace")
    if len(set(compact)) < 4:
        raise CeremonyError("passphrase is too repetitive")


def _write_custody(path, raw):
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags, 0o600)
    except FileExistsError:
        raise CeremonyError(
            "refusing to overwrite existing " + CUSTODY_FILE) from None
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        try:
            path.unlink()
        except OSError:
            pass
        raise CeremonyError("cannot write " + CUSTODY_FILE) from None


def ceremony(out, passphrase=None):
    out = Path(out)
    _reject_git_worktree(out)
    out.mkdir(parents=True, exist_ok=True)
    if (out / CUSTODY_FILE).exists():
        raise CeremonyError("refusing to overwrite existing " + CUSTODY_FILE)
    if passphrase is None:
        passphrase = getpass.getpass(
            "Custody passphrase (min %d chars, not echoed): " % MIN_PASSPHRASE)
        _check_passphrase(passphrase)
        if getpass.getpass("Repeat passphrase: ") != passphrase:
            raise CeremonyError("passphrases do not match")
    else:
        _check_passphrase(passphrase)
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
    payload = {"schema": SCHEMA_ENC,
               "kdf": {"name": KDF_NAME, "iterations": ITERATIONS,
                       "salt_b64": _b64(salt)},
               "token": token.decode("ascii")}
    raw = json.dumps(payload, sort_keys=True, indent=2).encode() + b"\n"
    del material, passphrase
    _write_custody(out / CUSTODY_FILE, raw)
    _write_public(out, entries)
    print(CUSTODY_FILE + " written: copy it to TWO separate locations.")


def _read_json(path, name):
    try:
        raw = path.read_bytes()
    except OSError:
        _restore_fail("cannot read " + name)
    try:
        value = json.loads(raw)
    except (UnicodeError, ValueError):
        _restore_fail("invalid JSON in " + name)
    return raw, value


def _verify_sums(out, public_raw):
    try:
        text = (out / SUMS_FILE).read_text(encoding="ascii")
    except (OSError, UnicodeError):
        _restore_fail("cannot read " + SUMS_FILE)
    expected = hashlib.sha256(public_raw).hexdigest()
    found = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split()
        if (len(parts) != 2 or len(parts[0]) != 64
                or any(char not in "0123456789abcdef" for char in parts[0])):
            _restore_fail("malformed " + SUMS_FILE)
        found[parts[1].lstrip("*")] = parts[0]
    if found.get(PUBLIC_FILE) != expected:
        _restore_fail(PUBLIC_FILE + " digest mismatch")


def _published_public_keys(public):
    if (type(public) is not dict or set(public) != {"schema", "keys"}
            or public.get("schema") != SCHEMA_PUB):
        _restore_fail("invalid " + PUBLIC_FILE)
    entries = public["keys"]
    if type(entries) is not list or not entries:
        _restore_fail("invalid entries in " + PUBLIC_FILE)
    published = {}
    for entry in entries:
        if type(entry) is not dict:
            _restore_fail("invalid entry in " + PUBLIC_FILE)
        purpose = entry.get("purpose")
        if purpose not in PURPOSES:
            _restore_fail("unknown purpose in " + PUBLIC_FILE)
        if purpose in published:
            _restore_fail("duplicate purpose " + purpose)
        raw = _unb64(entry.get("public_key_b64"), "public key")
        if len(raw) != 32:
            _restore_fail("invalid public key length for " + purpose)
        if hashlib.sha256(raw).hexdigest() != entry.get("fingerprint_sha256"):
            _restore_fail("public key does not match fingerprint for " + purpose)
        published[purpose] = raw
    if set(published) != set(PURPOSES):
        _restore_fail("missing purposes in " + PUBLIC_FILE)
    return published


def _kdf_parameters(kdf):
    if type(kdf) is not dict or set(kdf) != {"name", "iterations", "salt_b64"}:
        _restore_fail("invalid kdf parameters")
    if kdf.get("name") != KDF_NAME:
        _restore_fail("unsupported kdf")
    iterations = kdf.get("iterations")
    if (type(iterations) is not int
            or not MIN_ITERATIONS <= iterations <= MAX_ITERATIONS):
        _restore_fail("kdf iterations outside %d..%d"
                      % (MIN_ITERATIONS, MAX_ITERATIONS))
    salt = _unb64(kdf.get("salt_b64"), "kdf salt")
    if not 16 <= len(salt) <= 64:
        _restore_fail("invalid kdf salt")
    return iterations, salt


def _verify_restore(out, passphrase):
    public_raw, public = _read_json(out / PUBLIC_FILE, PUBLIC_FILE)
    _verify_sums(out, public_raw)
    published = _published_public_keys(public)

    _, payload = _read_json(out / CUSTODY_FILE, CUSTODY_FILE)
    if (type(payload) is not dict
            or set(payload) != {"schema", "kdf", "token"}):
        _restore_fail("invalid custody file")
    if payload.get("schema") != SCHEMA_ENC:
        _restore_fail("invalid custody schema")
    iterations, salt = _kdf_parameters(payload.get("kdf"))
    token = payload.get("token")
    if type(token) is not str or not token:
        _restore_fail("invalid custody token")
    try:
        token_bytes = token.encode("ascii")
    except UnicodeError:
        _restore_fail("invalid custody token")
    if passphrase is None:
        passphrase = getpass.getpass("Custody passphrase: ")
    if type(passphrase) is not str or not passphrase:
        _restore_fail("empty passphrase")
    try:
        clear = Fernet(_derive(passphrase, salt, iterations)).decrypt(
            token_bytes)
    except InvalidToken:
        _restore_fail("wrong passphrase or corrupted custody file")
    try:
        material = json.loads(clear)
    except (UnicodeError, ValueError):
        _restore_fail("invalid custody payload")
    if type(material) is not dict or set(material) != set(PURPOSES):
        _restore_fail("custody purposes do not match the contract")
    for purpose in PURPOSES:
        item = material[purpose]
        if (type(item) is not dict
                or set(item) != {"private_raw_b64", "public_raw_b64"}):
            _restore_fail("invalid custody entry for " + purpose)
        private_raw = _unb64(item["private_raw_b64"], "private key")
        stored_public = _unb64(item["public_raw_b64"], "public key")
        if len(private_raw) != 32 or len(stored_public) != 32:
            _restore_fail("invalid key length for " + purpose)
        try:
            derived = Ed25519PrivateKey.from_private_bytes(
                private_raw).public_key().public_bytes(
                    serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        except ValueError:
            _restore_fail("invalid private key for " + purpose)
        if derived != stored_public:
            _restore_fail(
                "custody public key does not match private key for " + purpose)
        if derived != published[purpose]:
            _restore_fail("fingerprint mismatch for " + purpose)


def verify_restore(out, passphrase=None):
    out = Path(out)
    _reject_git_worktree(out)
    try:
        _verify_restore(out, passphrase)
    except CeremonyError:
        raise
    except Exception as error:  # never leak custody material in a traceback
        _restore_fail("unexpected %s" % type(error).__name__)
    print("RESTORE OK: all three public fingerprints match.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True)
    parser.add_argument("--verify-restore", action="store_true")
    args = parser.parse_args(argv)
    out = Path(args.out)
    try:
        if args.verify_restore:
            verify_restore(out)
        else:
            ceremony(out)
    except CeremonyError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
