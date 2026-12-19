#!/usr/bin/env python3
"""Offline owner-registry signing for the Host Agent Ed25519 trust set.

Run this YOURSELF on the offline machine that holds the OWNER custody. The
owner passphrase is asked exactly once with getpass and is never echoed,
printed, logged or written anywhere. This tool never generates keys and
never opens the verifier, host-identity or observer custody: it decrypts
only the owner-authorization custody (one file, one passphrase), takes the
four PUBLIC keys from the ceremony public bundle and uses the owner private
key to sign the registry anchor. The registry covers the four purposes
(owner-authorization, verifier-attestation, host-identity,
observer-attestation).

Usage:
  python scripts/offline_registry_sign.py --owner-custody DIR --public DIR \
      --out DIR
  python scripts/offline_registry_sign.py --owner-custody DIR --public DIR \
      --out DIR --previous DIR [--revoke PURPOSE] [--revoke-at EPOCH] \
      [--retire-superseded]

Artifacts written to --out (all public, no private material):
  owner-keys.json        registry with the exact Host contract schema
                         (infra/host-agent/host_agent_ed25519.py)
  anchor.json            head anchor signed by owner-authorization
  updated_at_floor.json  anti-rollback floor for owner-trust.json
  SHA256SUMS             digests of the three files above

--previous points at an earlier output directory to renew: key entries are
carried over byte-for-byte (validity and revocations are never rewritten),
updated_at and the anchor chain advance, and the succession rule rejects
removed/changed keys or a lifted revocation. The result is verified offline
with the real runtime functions (Registry.from_document, verify_anchor with
the previous anchor link, updated_at_floor) before anything is written.

Retiring a superseded key set (rotation to NEW custody keys):
  * Succession never removes entries, so after rotating a purpose the old key
    stays in the registry. Without revocation it remains active (for example 7
    active keys after succeeding a three-key set with four new keys).
  * --revoke PURPOSE revokes only the entries carried from --previous for that
    purpose, except the key currently in custody; successors added by the same
    run are never revoked. It fails if there is nothing to retire.
  * --retire-superseded does that for every purpose that received a new key in
    this run (the usual way to retire the whole old set at once). Revocation
    takes effect at --revoke-at (default: now + one hour grace) and is never
    liftable (succession rule), while updated_at and the floor only advance, so
    anti-rollback is unchanged: the old registry stays refused by the floor.
  * The head anchor is signed by the owner key in custody, so rotate the owner
    first or in the same run; an owner custody key that is itself revoked or
    expired is refused.
Renewals are verified as a single anchor link (previous -> new head), not as a
chain from genesis, so any number of consecutive renewals works.

No AWS, network, host, BAB or real custody is touched by this increment.
"""
import argparse
import base64
import getpass
import hashlib
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
for _folder in (ROOT / "scripts", ROOT / "infra" / "host-agent"):
    if str(_folder) not in sys.path:
        sys.path.insert(0, str(_folder))

import host_agent_ed25519 as ed  # noqa: E402
import host_agent_envelope as envelope  # noqa: E402
import offline_key_ceremony as key_ceremony  # noqa: E402

REGISTRY_FILE = "owner-keys.json"
ANCHOR_FILE = "anchor.json"
FLOOR_FILE = "updated_at_floor.json"
SUMS_FILE = "SHA256SUMS"
FLOOR_SCHEMA = "bakata-host-agent-updated-at-floor-v1"
FLOOR_FIELDS = frozenset(("schema", "updated_at_floor"))
CLOCK_SKEW = 300
DEFAULT_VALID_DAYS = 7
MAX_VALID_DAYS = 365
REVOKE_GRACE = 3600
PURPOSES = key_ceremony.PURPOSES


class RegistrySignError(RuntimeError):
    """Controlled, operator-safe failure; never carries private material."""


def _fail(message):
    raise RegistrySignError(message)


# -- custody (per-identity format, owner key only) ---------------------------

def _reject_git_worktree(directory):
    resolved = Path(directory).resolve()
    for parent in (resolved, *resolved.parents):
        if (parent / ".git").exists():
            _fail("refusing custody inside a git worktree (%s); keep custody "
                  "outside version control" % parent)


def _read_bytes(path, name):
    try:
        return Path(path).read_bytes()
    except OSError:
        _fail("cannot read " + name)


def _load_identities(owner_custody_dir, public_dir, passphrase):
    """Return (owner private key, purpose -> public raw for all four).

    Only the owner-authorization custody is decrypted: the other three
    identities contribute their verified PUBLIC keys from the public bundle
    and their private custody is never read by this tool. The custody format
    is owned by scripts/offline_key_ceremony.py.
    """
    owner_custody_dir = Path(owner_custody_dir)
    public_dir = Path(public_dir)
    _reject_git_worktree(owner_custody_dir)
    _reject_git_worktree(public_dir)
    if type(passphrase) is not str or not passphrase:
        _fail("CUSTODY FAILED: empty passphrase")
    try:
        published = key_ceremony.load_published(public_dir)
        owner = key_ceremony.open_custody(
            owner_custody_dir, key_ceremony.OWNER, passphrase, published)
    except key_ceremony.CeremonyError as error:
        raise RegistrySignError(
            str(error).replace("RESTORE FAILED", "CUSTODY FAILED", 1)) \
            from None
    return owner, published

# -- floor document ---------------------------------------------------------

def _bounded(raw, name):
    if type(raw) is not bytes or not 0 < len(raw) <= envelope.MAX_BYTES:
        _fail("invalid " + name)
    return raw


def parse_floor(raw):
    """Closed floor document; the runtime receives only the integer."""
    row = envelope.json_object(_bounded(raw, FLOOR_FILE))
    if set(row) != FLOOR_FIELDS or row.get("schema") != FLOOR_SCHEMA:
        _fail("invalid floor document")
    value = row["updated_at_floor"]
    if type(value) is not int or not 0 <= value <= ed.MAX_INT:
        _fail("invalid updated_at_floor")
    if envelope.canonical(row) != raw:
        _fail("noncanonical floor document")
    return value


def floor_document(updated_at_floor):
    return envelope.canonical({"schema": FLOOR_SCHEMA,
                               "updated_at_floor": updated_at_floor})


# -- registry succession ----------------------------------------------------

def check_registry_succession(previous_raw, new_raw):
    """Run the runtime succession rule, or the same closed rule locally.

    ``check_registry_succession`` is the runtime owner on newer Host Agent
    builds; while this base does not expose it, the identical rule is
    applied through the runtime's own Registry parser.
    """
    runtime = getattr(ed, "check_registry_succession", None)
    if runtime is not None:
        return runtime(previous_raw, new_raw)
    previous = ed.Registry.from_document(previous_raw)
    new = ed.Registry.from_document(new_raw)
    if new.updated_at <= previous.updated_at:
        raise ed.Invalid("registry-not-newer")
    for key_id, old in previous.keys.items():
        current = new.keys.get(key_id)
        if current is None:
            raise ed.Invalid("registry-key-removed")
        if (current.purpose, current.public_key, current.not_before,
                current.not_after) != (old.purpose, old.public_key,
                                       old.not_before, old.not_after):
            raise ed.Invalid("registry-key-changed")
        if (old.revoked_at is not None
                and current.revoked_at != old.revoked_at):
            raise ed.Invalid("registry-revocation-lifted")
    return new


def _entry_dict(key):
    return {"key_id": key.key_id, "purpose": key.purpose,
            "public_key": key.public_key, "not_before": key.not_before,
            "not_after": key.not_after, "revoked_at": key.revoked_at}


def _generation(key_id):
    return int(key_id.rsplit("-", 2)[1])


def _public_b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _plan_entries(previous, material, *, not_before, not_after,
                  revoke, revoke_at, retire_superseded=False):
    """Carry previous entries unchanged, add custody keys, apply revocations.

    Revocation only ever targets entries CARRIED from ``previous`` whose public
    key is not the custody key being rotated to: the successor keys added by
    this very run (and the key now in custody) are never revoked.
    ``retire_superseded`` additionally revokes, for every purpose that received
    a new key in this run, all previously active entries of that purpose.
    """
    entries = []
    if previous is not None:
        entries = [_entry_dict(key) for key in previous.keys.values()]
    carried = {entry["key_id"] for entry in entries}
    seen = {entry["public_key"] for entry in entries}
    added = set()
    for purpose in PURPOSES:
        public_key = _public_b64(material[purpose])
        if public_key in seen:
            continue
        generation = 1 + max(
            (_generation(entry["key_id"]) for entry in entries
             if entry["purpose"] == purpose), default=0)
        if generation > 999999:
            _fail("key generation exhausted for " + purpose)
        entries.append({
            "key_id": ed.key_id_for(purpose, public_key, generation),
            "purpose": purpose,
            "public_key": public_key,
            "not_before": not_before,
            "not_after": not_after,
            "revoked_at": None,
        })
        seen.add(public_key)
        added.add(purpose)

    def old_active(purpose):
        current = _public_b64(material[purpose])
        return [entry for entry in entries
                if entry["key_id"] in carried
                and entry["purpose"] == purpose
                and entry["revoked_at"] is None
                and entry["public_key"] != current]

    for purpose in revoke:
        targets = old_active(purpose)
        if not targets:
            _fail("cannot revoke %s: no previous active entry besides the "
                  "key in custody" % purpose)
        for entry in targets:
            entry["revoked_at"] = revoke_at
    if retire_superseded:
        for purpose in PURPOSES:
            if purpose in added:
                for entry in old_active(purpose):
                    entry["revoked_at"] = revoke_at
    return entries


# -- anchor -----------------------------------------------------------------

def _sign_anchor(owner_private, owner_key_id, registry_raw, *,
                 ledger_seq, previous_anchor_raw, anchored_at):
    """Sign the head anchor; both digests bind this exact registry.

    The runtime requires ``keys_sha256 == sha256(registry_document)`` and
    the host ledger entry is the registry itself, so ``entry_sha256`` is
    the same digest rather than an invented value.
    """
    keys_sha256 = hashlib.sha256(registry_raw).hexdigest()
    row = {
        "schema": ed.ANCHOR_SCHEMA,
        "ledger_seq": ledger_seq,
        "entry_sha256": keys_sha256,
        "keys_sha256": keys_sha256,
        "anchored_at": anchored_at,
        "prev_anchor_sha256": (
            hashlib.sha256(previous_anchor_raw).hexdigest()
            if previous_anchor_raw is not None else ed.GENESIS),
        "key_id": owner_key_id,
        "alg": "ed25519",
    }
    signature = owner_private.sign(ed.anchor_signing_message(row))
    row["signature_ed25519"] = base64.urlsafe_b64encode(
        signature).rstrip(b"=").decode("ascii")
    return envelope.canonical(row)


def validate_artifacts(registry_raw, anchor_raw, floor_raw, *,
                       previous_anchor_raw=None, previous_registry_raw=None,
                       now, max_age=DEFAULT_VALID_DAYS * 86400):
    """Verify the signed set with the real runtime, offline.

    A renewal is checked as ONE link: the new head anchor against the current
    registry and the exact previous anchor (hash, ledger and time monotonicity).
    The previous anchor may itself have a non-genesis predecessor from earlier
    renewals, so the whole chain from genesis is NOT re-verified here (that
    needs every historical anchor and is the runtime ledger's job); passing
    ``[previous, new]`` to ``verify_anchor_chain`` would wrongly demand a
    genesis ``previous`` and fail from the third renewal on.
    The previous anchor is itself verified (closed schema, owner signature and
    registry digest) against ``previous_registry_raw``, which is therefore
    required with it, so a tampered or mismatched ``--previous`` is refused.
    """
    registry = ed.Registry.from_document(registry_raw)
    floor = parse_floor(floor_raw)
    if previous_anchor_raw is not None:
        if previous_registry_raw is None:
            _fail("previous registry is required to verify the previous anchor")
        previous_anchor = envelope.json_object(_bounded(
            previous_anchor_raw, ANCHOR_FILE))
        anchored_at = previous_anchor.get("anchored_at")
        if type(anchored_at) is not int:
            raise ed.Invalid("invalid-anchored-at")
        try:
            # Everything but the genesis link, which an earlier renewal's
            # anchor legitimately does not have (its own predecessor is not
            # available here).
            ed.verify_anchor(previous_anchor_raw, previous_registry_raw,
                             max_age=ed.MAX_INT, now=anchored_at)
        except ed.Invalid as error:
            if str(error) != "anchor-chain-missing":
                raise
    ed.verify_anchor(anchor_raw, registry_raw,
                     previous_raw=previous_anchor_raw,
                     updated_at_floor=floor, max_age=max_age, now=now)
    return registry


# -- writing ----------------------------------------------------------------

def _write_new(path, raw, mode=0o644):
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags, mode)
    except FileExistsError:
        _fail("refusing to overwrite existing " + path.name)
    except OSError:
        _fail("cannot write " + path.name)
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
        _fail("cannot write " + path.name)


def _sums(artifacts):
    lines = []
    for name in sorted(artifacts):
        lines.append(hashlib.sha256(artifacts[name]).hexdigest() + "  " + name)
    return ("\n".join(lines) + "\n").encode("ascii")


# -- build ------------------------------------------------------------------

def build(custody_dir, out_dir, *, public_dir, passphrase, now=None,
          valid_days=DEFAULT_VALID_DAYS, previous_dir=None, revoke=(),
          revoke_at=None, retire_superseded=False):
    """Sign and verify one registry set; writes only after full validation.

    ``custody_dir`` is the OWNER identity's custody only; ``public_dir`` is
    the ceremony public bundle with the four public keys.
    """
    try:
        return _build(custody_dir, out_dir, public_dir=public_dir,
                      passphrase=passphrase, now=now,
                      valid_days=valid_days, previous_dir=previous_dir,
                      revoke=revoke, revoke_at=revoke_at,
                      retire_superseded=retire_superseded)
    except RegistrySignError:
        raise
    except ed.Invalid as error:
        raise RegistrySignError("VALIDATION FAILED: %s" % error) from None
    except envelope.Invalid as error:
        raise RegistrySignError("VALIDATION FAILED: %s" % error) from None
    except key_ceremony.CeremonyError as error:
        raise RegistrySignError(str(error)) from None
    except OSError:
        raise RegistrySignError(
            "FILESYSTEM FAILED: cannot read or write offline artifacts") \
            from None
    except Exception as error:  # never leak custody material in a traceback
        raise RegistrySignError(
            "UNEXPECTED FAILED: %s" % type(error).__name__) from None


def _build(custody_dir, out_dir, *, public_dir, passphrase, now, valid_days,
           previous_dir, revoke, revoke_at, retire_superseded=False):
    custody_dir = Path(custody_dir)
    out_dir = Path(out_dir)
    if custody_dir.resolve() == out_dir.resolve():
        _fail("--out must differ from --owner-custody: public artifacts "
              "never share the custody directory")
    if public_dir is None:
        _fail("--public is required")
    if Path(public_dir).resolve() == out_dir.resolve():
        _fail("--out must differ from --public: signed artifacts are a "
              "new directory")
    now = int(time.time()) if now is None else int(now)
    if not 0 <= now <= ed.MAX_INT:
        _fail("invalid --now")
    if type(valid_days) is not int or not 1 <= valid_days <= MAX_VALID_DAYS:
        _fail("invalid --valid-days")
    for purpose in revoke:
        if purpose not in PURPOSES:
            _fail("unknown revoke purpose")
    if revoke_at is None:
        revoke_at = now + REVOKE_GRACE
    revoke_at = int(revoke_at)
    if not 0 <= revoke_at <= ed.MAX_INT:
        _fail("invalid --revoke-at")

    owner_private, material = _load_identities(
        custody_dir, public_dir, passphrase)

    previous = previous_raw = previous_anchor_raw = None
    previous_floor = 0
    if previous_dir is not None:
        previous_dir = Path(previous_dir)
        previous_raw = _read_bytes(previous_dir / REGISTRY_FILE, REGISTRY_FILE)
        previous = ed.Registry.from_document(previous_raw)
        if (previous_dir / FLOOR_FILE).exists():
            previous_floor = parse_floor(
                _read_bytes(previous_dir / FLOOR_FILE, FLOOR_FILE))
        if (previous_dir / ANCHOR_FILE).exists():
            previous_anchor_raw = _read_bytes(
                previous_dir / ANCHOR_FILE, ANCHOR_FILE)

    not_before = max(0, now - CLOCK_SKEW)
    not_after = now + valid_days * 86400
    entries = _plan_entries(previous, material, not_before=not_before,
                            not_after=not_after, revoke=revoke,
                            revoke_at=revoke_at,
                            retire_superseded=retire_superseded)
    registry_raw = envelope.canonical({"schema": ed.REGISTRY_SCHEMA,
                                       "updated_at": now, "keys": entries})
    registry = ed.Registry.from_document(registry_raw)
    if previous is not None:
        try:
            check_registry_succession(previous_raw, registry_raw)
        except ed.Invalid as error:
            raise RegistrySignError(
                "SUCCESSION FAILED: %s" % error) from None

    floor = max(now, previous_floor)
    floor_raw = floor_document(floor)

    owner_public = _public_b64(material["owner-authorization"])
    owner = [key for key in registry.keys.values()
             if key.purpose == "owner-authorization"
             and key.public_key == owner_public]
    if len(owner) != 1:
        _fail("owner-authorization key is not registered exactly once")
    reason = owner[0].reason(now)
    if reason is not None:
        _fail("OWNER KEY UNAVAILABLE: %s; rotate keys with a new ceremony"
              % reason)

    ledger_seq = 1
    if previous_anchor_raw is not None:
        previous_anchor = envelope.json_object(previous_anchor_raw)
        seq = previous_anchor.get("ledger_seq")
        if type(seq) is not int or not 0 <= seq < ed.MAX_INT:
            _fail("invalid previous anchor ledger_seq")
        ledger_seq = seq + 1
    anchor_raw = _sign_anchor(
        owner_private, owner[0].key_id,
        registry_raw, ledger_seq=ledger_seq,
        previous_anchor_raw=previous_anchor_raw, anchored_at=now)

    validate_artifacts(registry_raw, anchor_raw, floor_raw,
                       previous_anchor_raw=previous_anchor_raw,
                       previous_registry_raw=previous_raw, now=now,
                       max_age=max(valid_days * 86400, CLOCK_SKEW))

    artifacts = {REGISTRY_FILE: registry_raw, ANCHOR_FILE: anchor_raw,
                 FLOOR_FILE: floor_raw}
    sums_raw = _sums(artifacts)
    del owner_private, material

    out_dir.mkdir(parents=True, exist_ok=True)
    for name in (REGISTRY_FILE, ANCHOR_FILE, FLOOR_FILE, SUMS_FILE):
        if (out_dir / name).exists():
            _fail("refusing to overwrite existing " + name)
    for name in (REGISTRY_FILE, ANCHOR_FILE, FLOOR_FILE):
        _write_new(out_dir / name, artifacts[name])
    _write_new(out_dir / SUMS_FILE, sums_raw)
    print("%s, %s, %s and %s written to %s"
          % (REGISTRY_FILE, ANCHOR_FILE, FLOOR_FILE, SUMS_FILE, out_dir))
    for key in registry.keys.values():
        print("  %-20s %s%s" % (key.purpose, key.key_id,
                               "" if key.revoked_at is None
                               else " revoked_at=%d" % key.revoked_at))
    return {"registry": registry_raw, "anchor": anchor_raw,
            "floor": floor_raw, "sums": sums_raw, "ledger_seq": ledger_seq}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner-custody", required=True,
                        help="directory with the owner-authorization "
                        "private-key.enc only")
    parser.add_argument("--public", required=True,
                        help="ceremony public bundle (public-keys.json)")
    parser.add_argument("--out", required=True)
    parser.add_argument("--previous")
    parser.add_argument("--revoke", action="append", default=[],
                        choices=PURPOSES)
    parser.add_argument("--revoke-at", type=int)
    parser.add_argument("--retire-superseded", action="store_true")
    parser.add_argument("--valid-days", type=int,
                        default=DEFAULT_VALID_DAYS)
    parser.add_argument("--now", type=int)
    args = parser.parse_args(argv)
    try:
        passphrase = getpass.getpass(
            "Owner custody passphrase (not echoed): ")
        build(args.owner_custody, args.out, public_dir=args.public,
              passphrase=passphrase, now=args.now,
              valid_days=args.valid_days, previous_dir=args.previous,
              revoke=tuple(args.revoke), revoke_at=args.revoke_at,
              retire_superseded=args.retire_superseded)
    except RegistrySignError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
