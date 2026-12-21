#!/usr/bin/env python3
"""Offline Ed25519 key ceremony: four independent identities, split custody.

Run this YOURSELF on an offline machine. Every passphrase is read with
getpass and never echoed, logged or written in clear. Only public artifacts
are printed/written unencrypted (public keys, fingerprints, SHA256SUMS).
Each private key exists only inside its own encrypted file.

Usage:
  python scripts/offline_key_ceremony.py --out ROOT
  python scripts/offline_key_ceremony.py --out ROOT \
      --custody-dir owner-authorization=D:\\bakata-owner-custody \
      --forbid-owner-under C:\\path\\to\\sandbox
  python scripts/offline_key_ceremony.py --out ROOT --verify-restore \
      [--only PURPOSE ...] [--custody-dir PURPOSE=DIR ...]

Purposes follow docs/host-agent-ed25519-contract.md and the Host registry
(infra/host-agent/host_agent_ed25519.py, PURPOSES):

* owner-authorization: the owner authorizes the exact operation.
* verifier-attestation: an independent verifier attests evidence.
* host-identity: the host identity that produced the observation.
* observer-attestation: the independent observer of the closeout.

Custody layout (one file, one passphrase and one directory PER identity):

  ROOT/public-keys.json, ROOT/SHA256SUMS      public bundle, shareable
  <custody-dir>/private-key.enc               exactly ONE private key

Default custody directories are ROOT/custody/<purpose>; move each one to its
holder (the owner's goes to a separate disk outside any sandbox) or set it
directly with --custody-dir. A service receives only its own directory plus
the public bundle. The four passphrases must all differ, the four keys are
independent random keys (never derived from or reused for another purpose)
and every file is created with O_EXCL: an existing ceremony, including the
legacy three-key ``private-keys.enc`` evidence, is never overwritten.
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

PURPOSES = ("owner-authorization", "verifier-attestation", "host-identity",
            "observer-attestation")
OWNER = "owner-authorization"
SCHEMA_ENC = "bakata-offline-key-custody-v2"
SCHEMA_PUB = "bakata-public-keys-v2"
KDF_NAME = "pbkdf2-sha256"
ITERATIONS = 600_000
MIN_ITERATIONS = 100_000
MAX_ITERATIONS = 2_000_000
MIN_PASSPHRASE = 12
KEY_ID_GENERATION = 1
CUSTODY_FILE = "private-key.enc"
LEGACY_CUSTODY_FILE = "private-keys.enc"
CUSTODY_SUBDIR = "custody"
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


def _reject_git_worktree(path):
    resolved = Path(path).resolve()
    for directory in (resolved, *resolved.parents):
        if (directory / ".git").exists():
            raise CeremonyError(
                "refusing %s inside a git worktree (%s); custody "
                "artifacts must stay outside version control"
                % (path, directory))


def _check_passphrase(passphrase, purpose=None):
    label = "" if purpose is None else " for " + purpose
    if type(passphrase) is not str:
        raise CeremonyError("passphrase%s must be text" % label)
    if len(passphrase) < MIN_PASSPHRASE:
        raise CeremonyError(
            "passphrase%s too short (min %d characters)"
            % (label, MIN_PASSPHRASE))
    compact = "".join(passphrase.split())
    if not compact:
        raise CeremonyError("passphrase%s must not be only whitespace" % label)
    if len(set(compact)) < 4:
        raise CeremonyError("passphrase%s is too repetitive" % label)


def _check_distinct(passphrases):
    """One passphrase per identity: sharing one defeats split custody."""
    seen = {}
    for purpose in PURPOSES:
        digest = hashlib.sha256(passphrases[purpose].encode("utf-8")).digest()
        if digest in seen:
            raise CeremonyError(
                "passphrases for %s and %s must differ: custody is "
                "per identity" % (seen[digest], purpose))
        seen[digest] = purpose


# -- layout -----------------------------------------------------------------

def _is_within(child, parent):
    return child == parent or parent in child.parents


def custody_layout(out, custody_dirs=None):
    """Return purpose -> custody directory, validated for independence."""
    out = Path(out)
    custody_dirs = dict(custody_dirs or {})
    for purpose in custody_dirs:
        if purpose not in PURPOSES:
            raise CeremonyError("unknown purpose in --custody-dir: %s"
                                % purpose)
    layout = {}
    for purpose in PURPOSES:
        layout[purpose] = Path(custody_dirs.get(
            purpose, out / CUSTODY_SUBDIR / purpose))
    resolved = {purpose: path.resolve() for purpose, path in layout.items()}
    for first in PURPOSES:
        for second in PURPOSES:
            if first < second and (
                    _is_within(resolved[first], resolved[second])
                    or _is_within(resolved[second], resolved[first])):
                raise CeremonyError(
                    "custody directories for %s and %s must be separate "
                    "and not nested" % (first, second))
    return layout


def _check_owner_outside(layout, forbidden):
    owner = layout[OWNER].resolve()
    for root in forbidden or ():
        if _is_within(owner, Path(root).resolve()):
            raise CeremonyError(
                "owner custody must stay outside the sandbox (%s)" % root)


class _Created:
    """Track what this run created so a failure leaves nothing behind."""

    def __init__(self):
        self.files = []
        self.directories = []

    def directory(self, path):
        path = Path(path)
        missing = []
        for candidate in (path, *path.parents):
            if candidate.exists():
                break
            missing.append(candidate)
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.directories.extend(reversed(missing))

    def file(self, path, raw, mode):
        _write_new(path, raw, mode)
        self.files.append(path)

    def rollback(self):
        for path in reversed(self.files):
            try:
                path.unlink()
            except OSError:
                pass
        for path in reversed(self.directories):
            try:
                path.rmdir()
            except OSError:
                pass


def _write_new(path, raw, mode):
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags, mode)
    except FileExistsError:
        raise CeremonyError("refusing to overwrite existing "
                            + Path(path).name) from None
    except OSError:
        raise CeremonyError("cannot write " + Path(path).name) from None
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        try:
            Path(path).unlink()
        except OSError:
            pass
        raise CeremonyError("cannot write " + Path(path).name) from None


def _refuse_existing(layout, out):
    for directory in {Path(out), *layout.values()}:
        for name in (CUSTODY_FILE, LEGACY_CUSTODY_FILE):
            if (directory / name).exists():
                raise CeremonyError(
                    "refusing to overwrite existing " + name)
    for name in (PUBLIC_FILE, SUMS_FILE):
        if (Path(out) / name).exists():
            raise CeremonyError("refusing to overwrite existing " + name)


# -- ceremony ---------------------------------------------------------------

def _prompt_passphrases():
    passphrases = {}
    for purpose in PURPOSES:
        first = getpass.getpass(
            "Custody passphrase for %s (min %d chars, not echoed): "
            % (purpose, MIN_PASSPHRASE))
        _check_passphrase(first, purpose)
        if getpass.getpass("Repeat passphrase for %s: " % purpose) != first:
            raise CeremonyError("passphrases for %s do not match" % purpose)
        passphrases[purpose] = first
    return passphrases


def _seal(purpose, private_raw, public_raw, passphrase):
    material = {"purpose": purpose, "private_raw_b64": _b64(private_raw),
                "public_raw_b64": _b64(public_raw)}
    salt = secrets.token_bytes(16)
    token = Fernet(_derive(passphrase, salt)).encrypt(
        json.dumps(material, sort_keys=True).encode())
    payload = {"schema": SCHEMA_ENC, "purpose": purpose,
               "kdf": {"name": KDF_NAME, "iterations": ITERATIONS,
                       "salt_b64": _b64(salt)},
               "token": token.decode("ascii")}
    return json.dumps(payload, sort_keys=True, indent=2).encode() + b"\n"


def ceremony(out, passphrases=None, custody_dirs=None, forbid_owner_under=()):
    """Generate four independent keys with one custody file per identity."""
    out = Path(out)
    layout = custody_layout(out, custody_dirs)
    for path in (out, *layout.values()):
        _reject_git_worktree(path)
    _check_owner_outside(layout, forbid_owner_under)
    if passphrases is None:
        passphrases = _prompt_passphrases()
    if type(passphrases) is not dict or set(passphrases) != set(PURPOSES):
        raise CeremonyError("one passphrase per identity is required")
    for purpose in PURPOSES:
        _check_passphrase(passphrases[purpose], purpose)
    _check_distinct(passphrases)
    _refuse_existing(layout, out)

    sealed, entries, publics = {}, [], set()
    for purpose in PURPOSES:
        private = Ed25519PrivateKey.generate()
        public_raw = private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        private_raw = private.private_bytes(
            serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
            serialization.NoEncryption())
        if public_raw in publics:  # astronomically unlikely; fail closed
            raise CeremonyError("generated key collision")
        publics.add(public_raw)
        sealed[purpose] = _seal(purpose, private_raw, public_raw,
                                passphrases[purpose])
        entries.append(_public_entry(purpose, public_raw))
        del private, private_raw
    del passphrases

    public = {"schema": SCHEMA_PUB, "keys": entries}
    public_raw_doc = json.dumps(public, sort_keys=True, indent=2).encode() \
        + b"\n"
    sums = (hashlib.sha256(public_raw_doc).hexdigest() + "  " + PUBLIC_FILE
            + "\n").encode("ascii")

    created = _Created()
    try:
        for purpose in PURPOSES:
            created.directory(layout[purpose])
            created.file(layout[purpose] / CUSTODY_FILE, sealed[purpose],
                         0o600)
        created.directory(out)
        created.file(out / PUBLIC_FILE, public_raw_doc, 0o644)
        created.file(out / SUMS_FILE, sums, 0o644)
    except BaseException:
        created.rollback()
        raise
    print(PUBLIC_FILE + " written. Fingerprints:")
    for entry in entries:
        print("  %-22s %s" % (entry["purpose"], entry["fingerprint_sha256"]))
    for purpose in PURPOSES:
        print("  custody %-22s %s" % (purpose, layout[purpose]))
    print("Each %s holds ONE key: give every holder only their own "
          "directory and keep two separate copies." % CUSTODY_FILE)
    return {"custody": layout, "public": out / PUBLIC_FILE}


# -- restore ----------------------------------------------------------------

def _read_json(path, name):
    try:
        raw = Path(path).read_bytes()
    except OSError:
        _restore_fail("cannot read " + name)
    try:
        value = json.loads(raw)
    except (UnicodeError, ValueError):
        _restore_fail("invalid JSON in " + name)
    return raw, value


def _verify_sums(out, public_raw):
    try:
        text = (Path(out) / SUMS_FILE).read_text(encoding="ascii")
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
        if raw in published.values():
            _restore_fail("public key reused under another purpose: "
                          + purpose)
        published[purpose] = raw
    if set(published) != set(PURPOSES):
        _restore_fail("missing purposes in " + PUBLIC_FILE)
    return published


def load_published(public_dir):
    """Verified purpose -> raw public key from the public bundle."""
    public_dir = Path(public_dir)
    public_raw, public = _read_json(public_dir / PUBLIC_FILE, PUBLIC_FILE)
    _verify_sums(public_dir, public_raw)
    return _published_public_keys(public)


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


def open_custody(custody_dir, purpose, passphrase, published):
    """Decrypt ONE identity and bind it to its published public key.

    Returns the private key. The file label, the encrypted purpose and the
    published key must all agree, so a custody file moved to another
    identity's slot (substitution) or relabelled never opens.
    """
    if purpose not in PURPOSES:
        _restore_fail("unknown purpose")
    custody_dir = Path(custody_dir)
    if (custody_dir / LEGACY_CUSTODY_FILE).exists() and not (
            custody_dir / CUSTODY_FILE).exists():
        _restore_fail("legacy three-key custody is evidence only; run a "
                      "new four-identity ceremony")
    _, payload = _read_json(custody_dir / CUSTODY_FILE, CUSTODY_FILE)
    if (type(payload) is not dict
            or set(payload) != {"schema", "purpose", "kdf", "token"}):
        _restore_fail("invalid custody file")
    if payload.get("schema") != SCHEMA_ENC:
        _restore_fail("invalid custody schema")
    if payload.get("purpose") != purpose:
        _restore_fail("custody file does not belong to " + purpose)
    iterations, salt = _kdf_parameters(payload.get("kdf"))
    token = payload.get("token")
    if type(token) is not str or not token:
        _restore_fail("invalid custody token")
    try:
        token_bytes = token.encode("ascii")
    except UnicodeError:
        _restore_fail("invalid custody token")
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
    if (type(material) is not dict
            or set(material) != {"purpose", "private_raw_b64",
                                 "public_raw_b64"}):
        _restore_fail("invalid custody entry for " + purpose)
    if material["purpose"] != purpose:
        _restore_fail("custody file does not belong to " + purpose)
    private_raw = _unb64(material["private_raw_b64"], "private key")
    stored_public = _unb64(material["public_raw_b64"], "public key")
    if len(private_raw) != 32 or len(stored_public) != 32:
        _restore_fail("invalid key length for " + purpose)
    try:
        private = Ed25519PrivateKey.from_private_bytes(private_raw)
        derived = private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    except ValueError:
        _restore_fail("invalid private key for " + purpose)
    if derived != stored_public:
        _restore_fail(
            "custody public key does not match private key for " + purpose)
    if derived != published[purpose]:
        _restore_fail("fingerprint mismatch for " + purpose)
    return private


def _verify_restore(out, passphrases, custody_dirs, only):
    published = load_published(out)
    layout = custody_layout(out, custody_dirs)
    selected = tuple(PURPOSES if not only else only)
    for purpose in selected:
        if purpose not in PURPOSES:
            _restore_fail("unknown purpose")
    for purpose in selected:
        passphrase = None if passphrases is None else passphrases.get(purpose)
        if passphrase is None:
            passphrase = getpass.getpass(
                "Custody passphrase for %s: " % purpose)
        open_custody(layout[purpose], purpose, passphrase, published)
    return selected


def verify_restore(out, passphrases=None, custody_dirs=None, only=None):
    """Verify each selected identity with ITS OWN passphrase."""
    out = Path(out)
    layout = custody_layout(out, custody_dirs)
    for path in (out, *layout.values()):
        _reject_git_worktree(path)
    try:
        selected = _verify_restore(out, passphrases, custody_dirs, only)
    except CeremonyError:
        raise
    except Exception as error:  # never leak custody material in a traceback
        _restore_fail("unexpected %s" % type(error).__name__)
    print("RESTORE OK: %d identity(ies) match their public fingerprints: %s"
          % (len(selected), ", ".join(selected)))


def _parse_custody_dirs(values):
    parsed = {}
    for value in values or ():
        purpose, separator, directory = value.partition("=")
        if not separator or not directory:
            raise CeremonyError("--custody-dir expects PURPOSE=DIR")
        if purpose in parsed:
            raise CeremonyError("duplicate --custody-dir for " + purpose)
        parsed[purpose] = directory
    return parsed


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--out", required=True,
                        help="public bundle directory (and default custody "
                        "root)")
    parser.add_argument("--verify-restore", action="store_true")
    parser.add_argument("--custody-dir", action="append", default=[],
                        metavar="PURPOSE=DIR")
    parser.add_argument("--only", action="append", choices=PURPOSES,
                        help="verify only these identities")
    parser.add_argument("--forbid-owner-under", action="append", default=[],
                        metavar="DIR",
                        help="refuse owner custody inside this sandbox root")
    args = parser.parse_args(argv)
    try:
        custody_dirs = _parse_custody_dirs(args.custody_dir)
        if args.verify_restore:
            verify_restore(Path(args.out), custody_dirs=custody_dirs,
                           only=args.only)
        else:
            ceremony(Path(args.out), custody_dirs=custody_dirs,
                     forbid_owner_under=args.forbid_owner_under)
    except CeremonyError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
