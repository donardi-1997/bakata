"""Host Agent ``verifier-attestation`` one-shot signer (and shared signer core).

One-shot program, no daemon and no listening port. One OS user and one
Ed25519 key per service; the key is read ONLY from the service's own custody
directory (``docs/verifier-observer-oneshot-design.md``). The verifier
recomputes the facts of an install receipt and its closeout evidence and signs
a ``verifier-attestation`` act only when the requester's claimed results equal
the recomputed ones; otherwise it fails closed with a precise reason.

This module also holds the small core shared with ``host_agent_observer``
(custody, signer loading, replay state, closed JSON output). The act format,
registry and verification stay in ``host_agent_ed25519`` (unchanged).

Guarantees: ``execution_authorized`` is always ``false``; output is one
closed JSON object; no network and no filesystem write outside the service
custody directory (state file and lock only).
"""
import argparse
import base64
import contextlib
import hashlib
import json
import os
import posixpath
import re
import stat
import sys
import time
from dataclasses import dataclass

import host_agent_catalog as catalog
import host_agent_ed25519 as ed
import host_agent_envelope as envelope
import host_agent_receipt as receipt_module

try:  # fail closed when the crypto library is missing
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
except ImportError:  # pragma: no cover - exercised only without dependency
    Ed25519PrivateKey = None

SERVICE = "verifier"
PURPOSE = "verifier-attestation"
REQUEST_SCHEMA = "bakata-host-agent-verifier-request-v1"
EVIDENCE_SCHEMA = "bakata-host-agent-closeout-evidence-v1"
ROSTER_SCHEMA = "bakata-host-agent-identity-roster-v1"
CUSTODY_SCHEMA = "bakata-host-agent-signer-custody-v1"
STATE_SCHEMA = "bakata-host-agent-signer-state-v1"
RESULT_FIELDS = frozenset(("schema", "ok", "reason", "detail",
                           "execution_authorized", "attestation"))
CHECKS = ("correlation-bound", "interval-bound", "operation-bound",
          "receipt-bound", "receipt-succeeded", "release-bound")

KEY_FILE = "signing.key"
MARKER_FILE = "custody.json"
STATE_FILE = "state.json"
STATE_TMP = "state.json.tmp"
LOCK_FILE = "state.lock"
CUSTODY_FILES = frozenset((KEY_FILE, MARKER_FILE, STATE_FILE, STATE_TMP, LOCK_FILE))

MAX_INPUT = 16384
MAX_STATE = 262144
MAX_SEEN = 2048
MAX_DETAIL = 16
FUTURE_SKEW = 5

HEX64 = re.compile(r"\A[a-f0-9]{64}\Z")
TOKEN = re.compile(r"\A[A-Za-z0-9._-]{1,64}\Z")
DETAIL = re.compile(r"\A[A-Za-z0-9._:-]{1,64}\Z")


class Rejected(Exception):
    """Fail-closed refusal; ``reason`` is a stable code, ``detail`` tokens."""

    def __init__(self, reason, detail=()):
        super().__init__(reason)
        self.reason = reason
        self.detail = tuple(detail)


# -- small validators ------------------------------------------------------

def hex64(value, reason):
    if type(value) is not str or HEX64.fullmatch(value) is None:
        raise Rejected(reason)
    return value


def token(value, reason):
    if type(value) is not str or TOKEN.fullmatch(value) is None:
        raise Rejected(reason)
    return value


def epoch(value, reason):
    if type(value) is not int or not 0 <= value <= envelope.MAX_INT:
        raise Rejected(reason)
    return value


def dump(value):
    """Canonical JSON without the 8 KiB act cap (custody state, results)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def closed_object(raw, fields, schema, name):
    """Strict canonical JSON object with an exact field set and schema."""
    try:
        row = envelope.json_object(raw)
    except envelope.Invalid:
        raise Rejected(name + "-invalid") from None
    if set(row) != fields or row.get("schema") != schema:
        raise Rejected(name + "-invalid")
    if dump(row) != raw:
        raise Rejected(name + "-noncanonical")
    return row


# -- filesystem boundary ---------------------------------------------------

@dataclass(frozen=True)
class Stat:
    kind: str  # "dir", "file", "link" or "other"
    uid: int
    mode: int
    nlink: int = 1


class PosixFs:
    """The only real filesystem access; refuses to run off POSIX.

    Custody reads use ``O_NOFOLLOW`` and re-check ownership on the opened
    descriptor; custody writes are limited to ``CUSTODY_FILES`` inside the
    already-validated custody directory.
    """

    def __init__(self):
        if (os.name != "posix" or not hasattr(os, "geteuid")
                or not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY")):
            raise Rejected("custody-unsupported-platform")

    def euid(self):
        return os.geteuid()

    def realpath(self, path):
        return os.path.realpath(path)

    def stat(self, directory, name=None):
        path = directory if name is None else posixpath.join(directory, name)
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return None
        except OSError:
            raise Rejected("custody-unreadable") from None
        if stat.S_ISLNK(info.st_mode):
            kind = "link"
        elif stat.S_ISDIR(info.st_mode):
            kind = "dir"
        elif stat.S_ISREG(info.st_mode):
            kind = "file"
        else:
            kind = "other"
        return Stat(kind, info.st_uid, stat.S_IMODE(info.st_mode), info.st_nlink)

    def _read(self, path, limit, *, owner):
        flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(path, flags)
        except OSError:
            raise Rejected("input-unreadable") from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or (
                    owner and info.st_uid != os.geteuid()):
                raise Rejected("input-unreadable")
            if info.st_size > limit:
                raise Rejected("input-too-large")
            raw = b""
            while len(raw) <= limit:
                chunk = os.read(fd, limit + 1 - len(raw))
                if not chunk:
                    break
                raw += chunk
        finally:
            os.close(fd)
        if len(raw) > limit:
            raise Rejected("input-too-large")
        return raw

    def read_input(self, path, limit):
        if type(path) is not str or not path or "\x00" in path:
            raise Rejected("input-unreadable")
        return self._read(path, limit, owner=False)

    def read_custody(self, directory, name, limit):
        if name not in CUSTODY_FILES:
            raise Rejected("custody-file-unknown")
        return self._read(posixpath.join(directory, name), limit, owner=True)

    def acquire_lock(self, directory):
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        try:
            os.close(os.open(posixpath.join(directory, LOCK_FILE), flags, 0o600))
        except FileExistsError:
            raise Rejected("custody-busy") from None
        except OSError:
            raise Rejected("custody-unwritable") from None

    def release_lock(self, directory):
        with contextlib.suppress(OSError):
            os.unlink(posixpath.join(directory, LOCK_FILE))

    def replace_state(self, directory, raw):
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
        try:
            dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fd = os.open(STATE_TMP, flags, 0o600, dir_fd=dfd)
                try:
                    view = memoryview(raw)
                    while view:
                        view = view[os.write(fd, view):]
                    os.fsync(fd)
                finally:
                    os.close(fd)
                os.rename(STATE_TMP, STATE_FILE, src_dir_fd=dfd, dst_dir_fd=dfd)
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            raise Rejected("custody-unwritable") from None


# -- custody ---------------------------------------------------------------

def _custody_path(path):
    if (type(path) is not str or not 1 < len(path) <= 1024
            or not path.startswith("/") or path.endswith("/") or "\\" in path
            or any(ord(c) < 32 or ord(c) == 127 for c in path)
            or any(part in ("", ".", "..") for part in path[1:].split("/"))):
        raise Rejected("custody-path-invalid")
    return path


@dataclass
class State:
    sequence: int
    seen: list


class Custody:
    """The one directory a service may read its key from and write state to.

    ``open`` validates the directory BEFORE any file inside is read: owned by
    the service's own (non-root) uid, mode ``0700``, no symlink indirection and
    a marker naming this very service. A directory of another service/user
    therefore fails closed without a single read of its content.
    """

    def __init__(self, fs, directory, service):
        self.fs = fs
        self.directory = _custody_path(directory)
        self.service = service
        self.euid = None

    def open(self):
        fs = self.fs
        self.euid = fs.euid()
        if self.euid == 0:
            raise Rejected("custody-root-forbidden")
        info = fs.stat(self.directory)
        if info is None:
            raise Rejected("custody-missing")
        if info.kind != "dir" or fs.realpath(self.directory) != self.directory:
            raise Rejected("custody-path-indirect")
        if info.uid != self.euid:
            raise Rejected("custody-not-owned")
        if info.mode != 0o700:
            raise Rejected("custody-unsafe-mode")
        marker = closed_object(self._read(MARKER_FILE, 512),
                               frozenset(("schema", "service")),
                               CUSTODY_SCHEMA, "custody-marker")
        if marker["service"] != self.service:
            raise Rejected("custody-service-mismatch")
        return self

    def _check_file(self, name, modes):
        info = self.fs.stat(self.directory, name)
        if info is None:
            return None
        if (info.kind != "file" or info.uid != self.euid or info.nlink != 1
                or info.mode not in modes):
            raise Rejected("custody-file-unsafe", (name,))
        return info

    def _read(self, name, limit):
        if self._check_file(name, (0o400, 0o600)) is None:
            raise Rejected("custody-file-missing", (name,))
        return self.fs.read_custody(self.directory, name, limit)

    def read_key(self):
        raw = self._read(KEY_FILE, 128)
        if raw.endswith(b"\n"):
            raw = raw[:-1]
        try:
            return ed._b64d(raw.decode("ascii"), size=32, name="signing-key")
        except (ed.Invalid, UnicodeError):
            raise Rejected("signing-key-invalid") from None

    @contextlib.contextmanager
    def locked(self):
        self.fs.acquire_lock(self.directory)
        try:
            yield
        finally:
            self.fs.release_lock(self.directory)

    def load_state(self, key_sha256):
        if self._check_file(STATE_FILE, (0o600,)) is None:
            return State(0, [])
        raw = self.fs.read_custody(self.directory, STATE_FILE, MAX_STATE)
        row = closed_object(raw, frozenset((
            "schema", "service", "key_sha256", "sequence", "seen")),
            STATE_SCHEMA, "custody-state")
        if row["service"] != self.service or row["key_sha256"] != key_sha256:
            raise Rejected("custody-state-mismatch")
        seen = row["seen"]
        if (type(row["sequence"]) is not int or row["sequence"] < 0
                or type(seen) is not list or len(seen) > MAX_SEEN
                or len(set(seen)) != len(seen)
                or any(type(item) is not str or HEX64.fullmatch(item) is None
                       for item in seen)):
            raise Rejected("custody-state-invalid")
        return State(row["sequence"], list(seen))

    def commit(self, key_sha256, state):
        self.fs.replace_state(self.directory, dump({
            "schema": STATE_SCHEMA, "service": self.service,
            "key_sha256": key_sha256, "sequence": state.sequence,
            "seen": state.seen}))


# -- signer ----------------------------------------------------------------

@dataclass
class Signer:
    private: object
    entry: object
    public_sha256: str


def load_signer(custody, *, purpose, pin_sha256, registry_raw, now):
    """Load the service key from its own custody and bind it to its pin.

    The public key must hash to the pinned SHA-256 and be registered for
    exactly this service's purpose, valid and not revoked at ``now``.
    """
    if Ed25519PrivateKey is None:
        raise Rejected("crypto-unavailable")
    hex64(pin_sha256, "pin-invalid")
    seed = custody.read_key()
    private = Ed25519PrivateKey.from_private_bytes(seed)
    public = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    public_sha = sha256(public)
    if public_sha != pin_sha256:
        raise Rejected("pinned-key-mismatch")
    try:
        registry = ed.Registry.from_document(registry_raw)
    except ed.Invalid as exc:
        raise Rejected("registry-invalid", (str(exc),)) from None
    if registry.updated_at > now + FUTURE_SKEW:
        raise Rejected("registry-from-future")
    matches = [e for e in registry.keys.values() if e.public_key == b64(public)]
    if not matches:
        raise Rejected("key-not-registered")
    if len(matches) != 1 or matches[0].purpose != purpose:
        raise Rejected("key-purpose-mismatch")
    reason = matches[0].reason(now)
    if reason is not None:
        raise Rejected(reason)
    return Signer(private, matches[0], public_sha)


def seen_key(*parts):
    return sha256(dump(list(parts)))


def sign_once(custody, signer, *, registry_raw, now, payload, replay_key):
    """Replay check, sign, self-verify and commit state BEFORE emitting.

    Committing first means a crash after the commit loses the output but can
    never yield two attestations for the same facts.
    """
    with custody.locked():
        state = custody.load_state(signer.public_sha256)
        if replay_key in state.seen:
            raise Rejected("replay")
        if len(state.seen) >= MAX_SEEN:
            raise Rejected("custody-state-full")
        sequence = state.sequence + 1
        row = {"schema": ed.ACT_SCHEMA, "purpose": signer.entry.purpose,
               "key_id": signer.entry.key_id, "alg": "ed25519",
               "signed_at": now, "sequence": sequence, "payload": payload}
        row["signature_ed25519"] = b64(signer.private.sign(ed.signing_message(row)))
        raw = ed.canonical(row)
        try:
            ed.verify_act(raw, registry_raw,
                          watermark={signer.entry.key_id: sequence - 1},
                          now=now, live=True)
        except ed.Invalid as exc:
            raise Rejected("self-verification-failed", (str(exc),)) from None
        state.sequence = sequence
        state.seen.append(replay_key)
        custody.commit(signer.public_sha256, state)
    return json.loads(raw)


# -- receipt / evidence facts (pure) -----------------------------------------

def parse_receipt(raw):
    """Canonical, closed ``release.install`` receipt; returns ``(row, sha)``."""
    try:
        row = envelope.json_object(raw)
        canonical = envelope.canonical(row)
        receipt_module.validate(row)
    except ValueError:  # envelope.Invalid is a ValueError
        raise Rejected("receipt-invalid") from None
    if canonical != raw:
        raise Rejected("receipt-noncanonical")
    if row["type"] != catalog.RELEASE_INSTALL:
        raise Rejected("receipt-not-install")
    return row, sha256(raw)


def parse_evidence(raw):
    row = closed_object(raw, frozenset((
        "schema", "correlation_id", "operation_id", "receipt_sha256",
        "release_name", "release_digest", "collected_at")),
        EVIDENCE_SCHEMA, "evidence")
    token(row["correlation_id"], "evidence-invalid")
    for name in ("operation_id", "receipt_sha256", "release_digest"):
        hex64(row[name], "evidence-invalid")
    if type(row["release_name"]) is not str or not row["release_name"]:
        raise Rejected("evidence-invalid")
    epoch(row["collected_at"], "evidence-invalid")
    return row, sha256(raw)


def parse_roster(raw):
    row = closed_object(raw, frozenset((
        "schema", "owner_identity", "verifier_identity", "host_identity")),
        ROSTER_SCHEMA, "roster")
    for name in ("owner_identity", "verifier_identity", "host_identity"):
        token(row[name], "roster-invalid")
    return row


def stamp_epoch(value):
    return int(envelope._stamp(value).timestamp())


def window(receipt_row):
    return (stamp_epoch(receipt_row["started_at"]),
            stamp_epoch(receipt_row["completed_at"]))


# -- verifier --------------------------------------------------------------

def parse_request(raw):
    row = closed_object(raw, frozenset((
        "schema", "correlation_id", "receipt_sha256", "evidence_sha256",
        "interval_start", "interval_end", "results")),
        REQUEST_SCHEMA, "request")
    token(row["correlation_id"], "request-invalid")
    hex64(row["receipt_sha256"], "request-invalid")
    hex64(row["evidence_sha256"], "request-invalid")
    epoch(row["interval_start"], "request-invalid")
    epoch(row["interval_end"], "request-invalid")
    if row["interval_end"] < row["interval_start"]:
        raise Rejected("request-invalid")
    results = row["results"]
    if type(results) is not dict or set(results) != set(CHECKS):
        raise Rejected("results-names-invalid")
    if any(value not in ("PASS", "FAIL") for value in results.values()):
        raise Rejected("results-values-invalid")
    return row


def recompute(receipt_row, receipt_sha, evidence, claim):
    """Independent recomputation of every result from receipt + evidence."""
    succeeded = receipt_row["state"] == "succeeded"
    observation = receipt_row["observation"] if succeeded else None
    started, completed = window(receipt_row)
    facts = {
        "receipt-succeeded": succeeded,
        "operation-bound": evidence["operation_id"] == receipt_row["operation_id"],
        "receipt-bound": evidence["receipt_sha256"] == receipt_sha,
        "release-bound": (succeeded
                          and evidence["release_name"] == receipt_row["release_name"]
                          and evidence["release_digest"] == receipt_row["release_digest"]),
        "correlation-bound": (observation is not None
                              and evidence["correlation_id"] == claim["correlation_id"]
                              == observation["correlation_id"]),
        "interval-bound": (claim["interval_start"], claim["interval_end"])
        == (started, completed),
    }
    return {name: "PASS" if facts[name] else "FAIL" for name in CHECKS}


def attest(*, fs, custody_dir, registry_raw, pin_sha256, identity, roster_raw,
           receipt_raw, evidence_raw, request_raw, now):
    epoch(now, "clock-invalid")
    token(identity, "identity-invalid")
    custody = Custody(fs, custody_dir, SERVICE).open()
    signer = load_signer(custody, purpose=PURPOSE, pin_sha256=pin_sha256,
                         registry_raw=registry_raw, now=now)
    roster = parse_roster(roster_raw)
    if identity != roster["verifier_identity"]:
        raise Rejected("roster-identity-mismatch")
    if identity in (roster["owner_identity"], roster["host_identity"]):
        raise Rejected("verifier-not-independent")
    receipt_row, receipt_sha = parse_receipt(receipt_raw)
    evidence, evidence_sha = parse_evidence(evidence_raw)
    claim = parse_request(request_raw)
    if claim["receipt_sha256"] != receipt_sha:
        raise Rejected("receipt-sha256-mismatch")
    if claim["evidence_sha256"] != evidence_sha:
        raise Rejected("evidence-sha256-mismatch")
    if now < window(receipt_row)[1]:
        raise Rejected("clock-before-receipt")
    computed = recompute(receipt_row, receipt_sha, evidence, claim)
    differing = [name for name in CHECKS if claim["results"][name] != computed[name]]
    if differing:
        raise Rejected("results-mismatch", differing)
    payload = {"correlation_id": claim["correlation_id"],
               "evidence_sha256": evidence_sha,
               "interval_start": claim["interval_start"],
               "interval_end": claim["interval_end"],
               "results": computed, "verifier_identity": identity,
               "execution_authorized": False}
    return sign_once(custody, signer, registry_raw=registry_raw, now=now,
                     payload=payload,
                     replay_key=seen_key(PURPOSE, claim["correlation_id"],
                                         receipt_sha, evidence_sha))


# -- closed output + CLI ---------------------------------------------------

def respond(service, work):
    """Run ``work`` and render the one closed result object."""
    result = {"schema": "bakata-host-agent-%s-result-v1" % service, "ok": False,
              "reason": None, "detail": [], "execution_authorized": False,
              "attestation": None}
    try:
        result["attestation"] = work()
        result["ok"] = True
    except Rejected as exc:
        result["reason"] = exc.reason
        result["detail"] = sorted(
            {item for item in exc.detail
             if type(item) is str and DETAIL.fullmatch(item)})[:MAX_DETAIL]
    except Exception:  # never leak internals or secrets
        result["reason"] = "internal-error"
    assert set(result) == RESULT_FIELDS
    return result


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Rejected("invalid-arguments")


def cli(service, attest_fn, identity_flag, argv, *, fs=None, clock=None, out=None):
    out = sys.stdout if out is None else out

    def work():
        parser = _Parser(prog="host_agent_" + service, add_help=False)
        for flag in ("custody", "registry", "pin-sha256", identity_flag,
                     "roster", "receipt", "evidence", "request"):
            parser.add_argument("--" + flag, required=True)
        args = parser.parse_args(argv)
        now = int((clock or time.time)())
        real = fs if fs is not None else PosixFs()
        return attest_fn(
            fs=real, custody_dir=args.custody, now=now,
            registry_raw=real.read_input(args.registry, MAX_INPUT),
            pin_sha256=args.pin_sha256,
            identity=getattr(args, identity_flag.replace("-", "_")),
            roster_raw=real.read_input(args.roster, MAX_INPUT),
            receipt_raw=real.read_input(args.receipt, MAX_INPUT),
            evidence_raw=real.read_input(args.evidence, MAX_INPUT),
            request_raw=real.read_input(args.request, MAX_INPUT))

    result = respond(service, work)
    out.write(dump(result).decode("ascii") + "\n")
    return 0 if result["ok"] else 2


def main(argv=None, **kwargs):
    return cli(SERVICE, attest, "verifier-identity",
               sys.argv[1:] if argv is None else argv, **kwargs)


if __name__ == "__main__":
    raise SystemExit(main())
