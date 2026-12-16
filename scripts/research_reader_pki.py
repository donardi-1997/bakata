#!/usr/bin/env python3
"""Offline issuer and custody for the Intelligence reader PKI (design D4/A6.2
alternative (ii), piece 1). No AWS, no provider calls, no services.

Safety invariants:
- The CA private never exists in clear outside a brief in-memory unseal in this
  process; vault copies are AES-256-GCM envelopes wrapped for the custodian RSA
  recipient (OAEP SHA-256/MGF1-SHA-256). Keys/passwords never travel in argv,
  env, stdout or logs; receipts carry public fingerprints/serials only.
- Serials are reserved in the locked inventory BEFORE signing; a cut consumes
  the serial and must be reconciled or revoked before reissuing.
- X.509 contract is exact (see module constants); verification rejects the
  controller/commerce CAs, fixtures, wrong pins, wrong CN/curve/KU/EKU,
  expired or <30-days-useful leaves, and mismatched key pairs (public SPKI only).
"""
import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import stat
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.x509 import ReasonFlags
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_temp_guard

try:
    import fcntl
except ImportError:  # Windows test host
    fcntl = None

SCHEMA = "bakata-reader-pki-envelope-v1"
ENVELOPE_SCHEMA = SCHEMA
INVENTORY_SCHEMA = "bakata-reader-pki-inventory-v1"
ENV = "prod"
LEAF_CN = "bakata-prod-dropi-catalog-reader"
CA_CN_RE = re.compile(r"^bakata-prod-dropi-reader-ca-\d{8}-g\d{2}$")
# CAs that must never be accepted as the reader issuer (design sections 1, 3).
DENY_CN = {
    "bakata-intelligence-catalog-census-controller-ca",
    "bakata-intelligence-catalog-census-controller",
    "bakata-prod-dropi-reader-ca-20261207",  # retired (i) CA, uncertainty STOP
}
MIN_RSA_BITS = 3072
SKEW = timedelta(seconds=120)
MIN_LEAF_USEFUL = timedelta(days=30)
MAX_ENVELOPE = 1024 * 1024
MAX_FILE = 1024 * 1024
APPROVAL_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
OP_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
PIN_RE = re.compile(r"^[0-9a-fA-F]{64}$")
STATES = ("reserved", "issued", "installed", "retired", "revoked", "abandoned")
# Canonical host destination (runtime: research_reader_identity.py PKI parent).
READER_DEST = Path("/etc/bakata/research/reader-identity")
INIT_JOURNAL_SCHEMA = "bakata-reader-pki-init-journal-v1"
INIT_STEPS = ("ca-generated", "envelope-sealed", "envelope-published",
              "envelope-copy2-sealed", "crl-published", "ca-published",
              "inventory-published", "receipt-published")
# REC-4 expiry watchdog thresholds (Sol integral 07609B50..., section 6
# "Vigilancia y coste" and section 7 REC-4 row): leaf D-30/D-14/D-7/D-1,
# CA D-120/D-90/D-30, CRL by nextUpdate D-30/D-14/D-7, plus expired. These
# constants are the single source for both check-expiry surfaces (vault
# here, host in research_reader_pki_install.py).
REC4_CA_ALERT_DAYS = (120, 90, 30)
REC4_LEAF_ALERT_DAYS = (30, 14, 7, 1)
REC4_CRL_ALERT_DAYS = (30, 14, 7)
EXPIRY_ALERT_THRESHOLDS_DAYS = {"ca": REC4_CA_ALERT_DAYS,
                                "leaf": REC4_LEAF_ALERT_DAYS,
                                "crl": REC4_CRL_ALERT_DAYS}
# Most-urgent-first rank per bucket; "none" identities are always reported
# in `identities` but never alert (unless a legacy warn_days widens).
EXPIRY_BUCKET_RANK = {"expired": 0, "D-1": 1, "D-7": 2, "D-14": 3,
                      "D-30": 4, "D-90": 5, "D-120": 6, "none": 7}
EXPIRY_KIND_ORDER = {"ca": 0, "leaf": 1, "crl": 2}
# Actionable for the CLI exit code (REC-4): bucket at or below D-30, or
# expired. D-90/D-120-only CA alerts stay exit 0 (documented semantics:
# 0 = completed check, nothing actionable; 1 = completed check with an
# actionable alert, JSON still printed; 2 = the check itself rejected).
EXPIRY_ACTIONABLE_BUCKETS = frozenset(
    b for b, rank in EXPIRY_BUCKET_RANK.items() if rank <= 4)
# REC-2 (Sol integral 07609B50... section 6 "Delta minimo de CRL para
# operar de verdad" / "Frontera de concurrencia", section 7 REC-2 row):
# one durable monotonic CRL-publication journal (outbox) in the vault and
# one resumable refresh intent. The journal lives beside the inventory as
# crl-journal.json: seq is contiguous from 1, crl_number == seq (exactly
# one publication per number, starting at init CRL #1), each entry hash-
# chains to its predecessor, and every entry binds the DER SHA-256 of the
# CRL it published. Re-publishing an old number (different DER/op under
# an existing number), skipping a number, or refreshing without an
# accredited entry for the current number are all rejected.
CRL_JOURNAL_SCHEMA = "bakata-reader-pki-crl-journal-v1"
CRL_JOURNAL_NAME = "crl-journal.json"
CRL_JOURNAL_KINDS = ("init", "revoke", "refresh")
_CRL_GENESIS_PREV_HASH = "0" * 64
CRL_REFRESH_JOURNAL_SCHEMA = "bakata-reader-pki-crl-refresh-journal-v1"
CRL_REFRESH_JOURNAL_NAME = "crl-refresh-journal.json"
CRL_REFRESH_RECEIPT_NAME = "receipt-refresh-crl.json"


def require(ok, message="Rejected"):
    if not ok:
        raise ValueError(message)


def utcnow():
    return datetime.now(timezone.utc)


def trunc(dt):
    return dt.astimezone(timezone.utc).replace(microsecond=0)


def validity(cert):
    if hasattr(cert, "not_valid_before_utc"):
        return cert.not_valid_before_utc, cert.not_valid_after_utc
    return (cert.not_valid_before.replace(tzinfo=timezone.utc),
            cert.not_valid_after.replace(tzinfo=timezone.utc))


def crl_validity(crl):
    if hasattr(crl, "next_update_utc"):
        return crl.last_update_utc, crl.next_update_utc
    return (crl.last_update.replace(tzinfo=timezone.utc),
            crl.next_update.replace(tzinfo=timezone.utc))


def _aware_utc(dt):
    """Normalize a datetime to aware UTC; naive values read as UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso_z(dt):
    """Public UTC timestamp with a trailing Z (None stays None)."""
    if dt is None:
        return None
    return trunc(_aware_utc(dt)).isoformat().replace("+00:00", "Z")


def parse_now_arg(value):
    """argparse type for the read-only --now option (tests/agenda).

    Accepts an ISO-8601 timestamp with an explicit offset (``Z`` or
    ``+HH:MM``); a naive value is rejected rather than guessed, so an
    injected clock can never silently shift the report.
    """
    try:
        parsed = datetime.fromisoformat(
            value[:-1] + "+00:00" if value.endswith("Z") else value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("--now must be ISO-8601: %r" % value)
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError(
            "--now must include a UTC offset (e.g. ...Z or +00:00)")
    return trunc(parsed)


def crl_number_of(crl):
    try:
        return int(crl.extensions.get_extension_for_class(
            x509.CRLNumber).value.crl_number)
    except x509.ExtensionNotFound:
        return None


def crl_next_update(crl):
    """CRL nextUpdate as aware UTC, or None when the CRL carries none."""
    try:
        _, nxt = crl_validity(crl)
    except Exception:
        return None
    return _aware_utc(nxt) if nxt is not None else None


def ca_generation_from_cn(cn):
    """Vault generation encoded in the public CA CN suffix (``-gNN``)."""
    match = re.search(r"-g(\d{2})$", cn or "")
    return int(match.group(1)) if match else None


def expiry_alert_bucket(kind, expires_at, now):
    """REC-4 bucket for one identity: (bucket, expired, delta|None).

    The most urgent (smallest) crossed threshold wins; an expiry at or
    before ``now`` -- or no expiry at all (a CRL without a future
    nextUpdate) -- is ``expired``.
    """
    require(kind in EXPIRY_ALERT_THRESHOLDS_DAYS, "Unknown expiry kind")
    now = trunc(_aware_utc(now))
    if expires_at is None:
        return "expired", True, None
    delta = _aware_utc(expires_at) - now
    if delta <= timedelta(0):
        return "expired", True, delta
    for days in sorted(EXPIRY_ALERT_THRESHOLDS_DAYS[kind]):
        if delta <= timedelta(days=days):
            return "D-%d" % days, False, delta
    return "none", False, delta


def expiry_identity(kind, *, generation, serial, ca_fingerprint,
                    expires_at, now, crl_number=None, extra=None):
    """One public identity report row (REC-4); no secret/payload fields."""
    bucket, expired, delta = expiry_alert_bucket(kind, expires_at, now)
    row = {"identity_kind": kind,
           "generation": int(generation) if generation is not None else None,
           "serial": serial,
           "ca_fingerprint": ca_fingerprint,
           "expires_at_utc": iso_z(expires_at),
           "days_remaining": delta.days if delta is not None else None,
           "alert_bucket": bucket, "expired": expired}
    if kind == "crl":
        row["crl_number"] = (int(crl_number)
                             if crl_number is not None else None)
        row["next_update_utc"] = iso_z(expires_at)
    if extra:
        row.update(extra)
    return row


def _expiry_sort_key(row):
    days = row["days_remaining"]
    return (days if days is not None else -10 ** 9,
            EXPIRY_BUCKET_RANK[row["alert_bucket"]],
            EXPIRY_KIND_ORDER[row["identity_kind"]],
            row["serial"] or "",
            row["generation"] if row["generation"] is not None else -1,
            row.get("crl_number") or 0)


def finalize_expiry_identities(identities, now, warn_days=30):
    """Dedupe identities, derive sorted alerts, recommend the exit code.

    Dedupe key is (identity_kind, generation, serial): the most urgent
    row wins, so a repeated serial never alerts twice. The output order
    is stable and most-urgent first (days_remaining, then bucket rank,
    then kind, then serial). An alert is emitted for every REC-4 bucket
    != "none"; the legacy ``warn_days`` window is kept as a widening
    union so pre-REC-4 callers passing a larger window still alert --
    a legacy-only alert carries bucket "none" and does not by itself
    make the exit actionable. Returns (identities, alerts, recommended),
    where recommended is 1 exactly when some deduped identity sits in
    an actionable bucket (expired or at/below D-30).
    """
    require(int(warn_days) >= 0, "warn_days must be >= 0")
    now = trunc(_aware_utc(now))
    best = {}
    for row in identities:
        key = (row["identity_kind"], row["generation"], row["serial"])
        if key not in best or _expiry_sort_key(row) < _expiry_sort_key(
                best[key]):
            best[key] = row
    deduped = sorted(best.values(), key=_expiry_sort_key)
    alerts = []
    for row in deduped:
        if row["expires_at_utc"] is None:
            legacy = True
        else:
            end = _aware_utc(datetime.fromisoformat(
                row["expires_at_utc"].replace("Z", "+00:00")))
            # Exact pre-REC-4 comparison against the report clock.
            legacy = end - now <= timedelta(days=int(warn_days))
        if row["alert_bucket"] == "none" and not legacy:
            continue
        alert = dict(row)
        alert["subject"] = row["identity_kind"]
        alert["not_after"] = row["expires_at_utc"]
        if row["identity_kind"] == "ca":
            alert["ca_sha256"] = row["ca_fingerprint"]
        alerts.append(alert)
    recommended = 1 if any(
        row["alert_bucket"] in EXPIRY_ACTIONABLE_BUCKETS
        for row in deduped) else 0
    return deduped, alerts, recommended


def name(cn):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def der(cert):
    return cert.public_bytes(serialization.Encoding.DER)


def pem(cert):
    return cert.public_bytes(serialization.Encoding.PEM)


def fingerprint(cert):
    return cert.fingerprint(hashes.SHA256()).hex()


def spki_der(pub):
    return pub.public_bytes(serialization.Encoding.DER,
                            serialization.PublicFormat.SubjectPublicKeyInfo)


def spki_sha256(pub):
    return hashlib.sha256(spki_der(pub)).hexdigest()


def key_pem(key):
    return key.private_bytes(serialization.Encoding.PEM,
                             serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


def syncdir(path):
    if os.name != "posix":
        return
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                 | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def fsync_file(path):
    if os.name != "posix":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def refuse_symlink(path):
    if os.path.lexists(path):
        require(not Path(path).is_symlink() and not _is_link(path),
                "Symlink in material path")


def _is_link(path):
    try:
        return stat.S_ISLNK(os.lstat(path).st_mode)
    except OSError:
        return False


def check_parents_private(path):
    """Every existing ancestor within the trust boundary must be private.

    Walks the whole existing ancestor chain from ``path`` upwards: each
    checked ancestor must be a real (non-symlink) directory and, on POSIX,
    carry no group/other write bits. The walk stops *before* the system
    temp root when the path lives below it (disposable/fixture vaults
    legitimately sit under a sticky world-writable ``/tmp``, which is the
    boundary of the guarantee there); otherwise it runs to the anchor.
    It does not assert ancestors above that boundary, and it does not
    check owners: the complete host-side chain (owners included) remains
    ``assert_host_preconditions`` in the host installer.
    """
    p = Path(path).absolute()
    stop_at = set()
    for cand in (Path(os.path.abspath(tempfile.gettempdir())),
                 Path(tempfile.gettempdir()).resolve(strict=False)):
        stop_at.add(cand)
    boundary = None
    for cand in list(stop_at):
        for probe in (p, p.resolve(strict=False)):
            try:
                probe.relative_to(cand)
                boundary = cand
                break
            except ValueError:
                continue
        if boundary is not None:
            break
    for anc in [p, *p.parents]:
        if boundary is not None and anc in stop_at:
            break
        if os.path.lexists(anc):
            refuse_symlink(anc)
            st = os.lstat(anc)
            require(stat.S_ISDIR(st.st_mode), "Material ancestor is not a directory")
            if os.name == "posix":
                require(not st.st_mode & 0o022, "Material ancestor group/other writable")
        if anc.parent == anc:
            break


def ensure_private_dir(path, mode=0o700):
    path = Path(path)
    refuse_symlink(path)
    if not path.exists():
        path.mkdir(mode=mode)
        if os.name == "posix":
            os.chmod(path, mode)
        syncdir(path.parent)
    if os.name == "posix":
        require(stat.S_IMODE(os.lstat(path).st_mode) == mode, "Vault directory mode")
    return path


def write_atomic(path, raw, mode=0o600):
    """fsync + atomic rename; no-replace guard done by caller under lock."""
    path = Path(path)
    refuse_symlink(path)
    tmp = path.with_name(path.name + ".tmp-" + secrets.token_hex(8))
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as s:
            s.write(raw)
            s.flush()
            os.fsync(s.fileno())
        if os.name == "posix":
            os.chmod(tmp, mode)
        os.replace(tmp, path)
        syncdir(path.parent)
    finally:
        try:
            safe_temp_guard.safe_unlink_regular_file(
                tmp, expected_parent=path.parent,
                name_prefix=path.name + ".tmp-")
        except (safe_temp_guard.UnsafeCleanupPath, OSError):
            pass


def write_new(path, raw, mode=0o400):
    path = Path(path)
    refuse_symlink(path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "wb") as s:
        s.write(raw)
        s.flush()
        os.fsync(s.fileno())
        if os.name == "posix":
            os.chmod(path, mode)
    syncdir(path.parent)


def read_bounded(path, limit=MAX_FILE):
    path = Path(path)
    refuse_symlink(path)
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as s:
        st = os.fstat(s.fileno())
        require(stat.S_ISREG(st.st_mode) and st.st_size <= limit, "Bad material file")
        require(st.st_nlink == 1, "Material file nlink != 1")
        if os.name == "posix":
            euid = os.geteuid() if hasattr(os, "geteuid") else os.getuid()
            require(st.st_uid == euid, "Material file owner mismatch")
        raw = s.read(limit + 1)
        require(len(raw) <= limit, "Oversized material file")
        return raw


@contextmanager
def vault_lock(vault):
    vault = Path(vault)
    ensure_private_dir(vault)
    check_parents_private(vault)
    lockpath = vault / ".lock"
    lock_flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(lockpath, lock_flags, 0o600)
    if os.name == "posix":
        os.chmod(lockpath, 0o600)
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        elif os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        yield
    finally:
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
            elif os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, 0)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(fd)


# ----------------------------- inventory -----------------------------

def inventory_path(vault):
    return Path(vault) / "inventory.json"


def ledger_sha256(inv):
    """Canonical digest of the whole ledger (inventory document)."""
    raw = json.dumps(inv, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def add_ledger_fields(receipt, inv):
    """SubQ-B1: every issuer receipt binds crl_number + ledger digest."""
    receipt["crl_number"] = int(inv["crl_number"])
    receipt["ledger_sha256"] = ledger_sha256(inv)
    return receipt


def require_ledger_floor(inv, expected_crl_number=None,
                         expected_ledger_sha256=None):
    if expected_crl_number is not None:
        require(int(inv["crl_number"]) >= int(expected_crl_number),
                "Ledger CRL number below pinned floor")
    if expected_ledger_sha256 is not None:
        require(PIN_RE.match(str(expected_ledger_sha256))
                and ledger_sha256(inv) == str(expected_ledger_sha256).lower(),
                "Ledger digest mismatch with pinned ledger_sha256")


def _parse_inventory(vault):
    """Schema/fields check only; no inventory/CRL joint-consistency check.

    ``load_inventory`` adds the joint check for every ordinary op. The
    revoke resume path (canonical CRL delta) parses raw here so it can
    distinguish a pending CRL publication from a rollback explicitly,
    instead of failing opaquely inside the shared loader.
    """
    p = inventory_path(vault)
    if not os.path.lexists(p):
        return None
    inv = json.loads(read_bounded(p).decode())
    require(inv.get("schema") == INVENTORY_SCHEMA, "Inventory schema")
    require(set(inv) == {"schema", "environment", "generation", "ca_sha256",
                         "crl_number", "entries", "init_op_id"}, "Inventory fields")
    return inv


def _vault_crl_info(vault, ca):
    """Read and signature-check the vault CRL: (raw PEM, number, DER SHA-256)."""
    p = Path(vault) / "crl.pem"
    require(os.path.lexists(p), "Vault CRL missing (canonical CRL required)")
    raw = read_bounded(p)
    crl = x509.load_pem_x509_crl(raw)
    aki = crl.extensions.get_extension_for_class(
        x509.AuthorityKeyIdentifier).value.key_identifier
    ski = ca.extensions.get_extension_for_class(
        x509.SubjectKeyIdentifier).value.digest
    require(aki is not None and aki == ski, "CRL AKI != CA SKI")
    ca.public_key().verify(crl.signature, crl.tbs_certlist_bytes,
                           ec.ECDSA(crl.signature_hash_algorithm))
    number = crl.extensions.get_extension_for_class(
        x509.CRLNumber).value.crl_number
    der_sha = hashlib.sha256(
        crl.public_bytes(serialization.Encoding.DER)).hexdigest()
    return raw, int(number), der_sha


def _refresh_intent_completed(inv, intent, journal_doc, vault_crl_number,
                              vault_crl_der_sha):
    """True when a recorded refresh intent is fully published (SubQ-B1).

    The journal must accredit the intent's own ``to_number`` as a
    ``refresh`` under the intent's ``op_id`` and DER hash, the inventory
    must have reached at least that number, and the journal's LAST entry
    must coincide with the current inventory and vault CRL (number and
    DER hash). ``>=`` (not equality) is deliberate: a later publication
    (e.g. a revoke) legitimately advances the number past a completed
    refresh, which then stays inert history. A rollback of the
    inventory+CRL pair to (or below) the intent number fails the
    last-entry check -- or the ``>=`` check below it -- so the intent
    never swallows a regression, and an intent whose number was never
    journalized stays pending.
    """
    if journal_doc is None or vault_crl_number is None \
            or vault_crl_der_sha is None:
        return False
    if int(inv["crl_number"]) < int(intent["to_number"]):
        return False
    entries = journal_doc["entries"]
    if not entries:
        return False
    last = entries[-1]
    if int(last["crl_number"]) != int(inv["crl_number"]) \
            or int(last["crl_number"]) != int(vault_crl_number) \
            or last["crl_sha256"] != vault_crl_der_sha:
        return False
    return any(int(e["crl_number"]) == int(intent["to_number"])
               and e["kind"] == "refresh"
               and e["op_id"] == intent["op_id"]
               and e["crl_sha256"] == intent["crl_sha256"]
               for e in entries)


def load_inventory(vault):
    inv = _parse_inventory(vault)
    if inv is None:
        return None
    # SubQ-B1: a joint inventory+CRL rollback must be detected. When a CRL
    # file is present its CRLNumber must equal the inventory's exactly
    # (equality, validated under the inventoried CA pin) -- never merely
    # present. This is the single mechanism every mutating op passes
    # through (vault_lock -> load_inventory), so a stale CRL can never be
    # re-signed under a lower number.
    crl_path = Path(vault) / "crl.pem"
    vault_crl_number = None
    vault_crl_der_sha = None
    if os.path.lexists(crl_path):
        ca = load_ca(vault)
        require(fingerprint(ca) == inv["ca_sha256"],
                "Inventory/CA mismatch loading ledger")
        crl = x509.load_pem_x509_crl(read_bounded(crl_path))
        # Signature + AKI + number equality here; the validity window is
        # enforced by the verifying ops, so an expired CRL remains
        # diagnosable by check-expiry instead of masking the ledger load.
        aki = crl.extensions.get_extension_for_class(
            x509.AuthorityKeyIdentifier).value.key_identifier
        ski = ca.extensions.get_extension_for_class(
            x509.SubjectKeyIdentifier).value.digest
        require(aki is not None and aki == ski, "CRL AKI != CA SKI")
        ca.public_key().verify(crl.signature, crl.tbs_certlist_bytes,
                               ec.ECDSA(crl.signature_hash_algorithm))
        number = crl.extensions.get_extension_for_class(
            x509.CRLNumber).value.crl_number
        require(number == int(inv["crl_number"]),
                "Inventory/CRL number mismatch (rollback suspected): "
                "ledger=%s crl=%s" % (inv["crl_number"], number))
        vault_crl_number = int(number)
        vault_crl_der_sha = hashlib.sha256(
            crl.public_bytes(serialization.Encoding.DER)).hexdigest()
    # REC-2: a present CRL journal must chain-validate against this
    # ledger's generation/CA. Absence is tolerated here (legacy vaults and
    # the init-ca window before its journal step); the CRL-publishing ops
    # enforce last-entry accreditation before advancing any number.
    journal_doc = load_crl_journal(vault, inv=inv)
    # REC-2: a recorded refresh intent that is not fully completed
    # (journal accrediting its number/DER, inventory at or past it, and
    # the journal tail binding the current inventory+vault CRL; see
    # _refresh_intent_completed) is a pending publication: ordinary ops
    # fail closed until the recorded op_id resumes it. A completed
    # intent is inert history, even after a later publication (such as
    # a revoke) advances the number beyond it; the intent file is
    # deliberately retained, not renamed away, so the recorded op_id
    # resume stays idempotent and no cut can strand the vault without
    # its only intent evidence. The next fresh refresh overwrites it.
    intent = _load_refresh_journal(vault)
    if intent is not None:
        completed = _refresh_intent_completed(
            inv, intent, journal_doc, vault_crl_number, vault_crl_der_sha)
        require(completed,
                "Pending CRL refresh publication (op %s): ordinary ops "
                "fail closed; resume refresh-crl with the recorded op_id"
                % intent["op_id"])
    return inv


def save_inventory(vault, inv):
    write_atomic(inventory_path(vault),
                 json.dumps(inv, sort_keys=True, indent=1).encode() + b"\n", 0o600)


def new_inventory(ca_cert, generation):
    return {"schema": INVENTORY_SCHEMA, "environment": ENV,
            "generation": int(generation), "ca_sha256": fingerprint(ca_cert),
            "crl_number": 1, "entries": [], "init_op_id": None}


# ----------------------- REC-2 CRL publication journal -----------------------

def crl_journal_path(vault):
    return Path(vault) / CRL_JOURNAL_NAME


def crl_refresh_journal_path(vault):
    return Path(vault) / CRL_REFRESH_JOURNAL_NAME


def _crl_journal_entry_hash(entry):
    doc = {k: v for k, v in entry.items() if k != "entry_hash"}
    raw = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def _parse_journal_ts(value):
    require(isinstance(value, str) and value, "CRL journal timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(parsed.tzinfo is not None, "CRL journal timestamp must carry UTC")
    return trunc(parsed.astimezone(timezone.utc))


def _validate_crl_journal_doc(doc, inv=None):
    """Internal chain check: contiguous seq/number from 1 + hash chain.

    Equality with the *current* inventory CRL number is deliberately NOT
    enforced here: a rolled-back inventory+CRL pair stays internally
    loadable (the pinned floor/digest reject it at the ops, SubQ-B1) and
    a pending revoke/refresh legitimately lags the inventory by one
    number. The CRL-publishing ops enforce last-entry accreditation.
    """
    require(isinstance(doc, dict), "CRL journal shape")
    require(set(doc) == {"schema", "generation", "ca_sha256", "entries"},
            "CRL journal fields")
    require(doc["schema"] == CRL_JOURNAL_SCHEMA, "CRL journal schema")
    require(type(doc["generation"]) is int
            and 0 <= doc["generation"] <= 99, "CRL journal generation")
    require(isinstance(doc["ca_sha256"], str)
            and PIN_RE.match(doc["ca_sha256"])
            and doc["ca_sha256"] == doc["ca_sha256"].lower(),
            "CRL journal CA pin")
    if inv is not None:
        require(int(doc["generation"]) == int(inv["generation"])
                and doc["ca_sha256"] == inv["ca_sha256"],
                "CRL journal does not belong to this inventory/CA")
    entries = doc["entries"]
    require(isinstance(entries, list) and entries, "CRL journal entries")
    prev_hash = _CRL_GENESIS_PREV_HASH
    for idx, entry in enumerate(entries, 1):
        require(isinstance(entry, dict)
                and set(entry) == {"seq", "crl_number", "kind", "op_id",
                                   "crl_sha256", "prev_hash", "published_at",
                                   "entry_hash"},
                "CRL journal entry fields")
        require(type(entry["seq"]) is int and entry["seq"] == idx
                and type(entry["crl_number"]) is int
                and entry["crl_number"] == idx,
                "CRL journal sequence/number gap or re-publication suspected")
        require(entry["kind"] in CRL_JOURNAL_KINDS, "CRL journal entry kind")
        require(OP_RE.match(entry["op_id"] or ""), "CRL journal entry op_id")
        for field in ("crl_sha256", "prev_hash", "entry_hash"):
            value = entry[field]
            require(isinstance(value, str) and PIN_RE.match(value)
                    and value == value.lower(),
                    "CRL journal entry hash field %s" % field)
        require(entry["prev_hash"] == prev_hash,
                "CRL journal hash chain broken")
        require(entry["entry_hash"] == _crl_journal_entry_hash(entry),
                "CRL journal entry hash mismatch")
        _parse_journal_ts(entry["published_at"])
        prev_hash = entry["entry_hash"]
    return doc


def load_crl_journal(vault, inv=None):
    """Load and chain-validate crl-journal.json; None when absent (legacy)."""
    p = crl_journal_path(vault)
    if not os.path.lexists(p):
        return None
    doc = json.loads(read_bounded(p).decode())
    return _validate_crl_journal_doc(doc, inv=inv)


def _write_crl_journal(vault, doc):
    write_atomic(crl_journal_path(vault),
                 json.dumps(doc, sort_keys=True, indent=1).encode() + b"\n",
                 0o600)


def _genesis_crl_journal(vault, inv, vault_crl_raw, vault_crl_der_sha):
    """Accredit a legacy vault's CRL #1 (the only accreditable legacy state).

    The entry is derived solely from objects already signature-checked by
    the caller (inventory + vault CRL #1 under the pinned CA). A legacy
    vault already past #1 without a journal cannot accredit its skipped
    intermediate publications and is rejected fail-closed instead of
    inventing a history.
    """
    require(OP_RE.match(inv.get("init_op_id") or ""),
            "CRL journal genesis needs the inventory init_op_id")
    crl_obj = x509.load_pem_x509_crl(vault_crl_raw)
    last_update, _nxt = crl_validity(crl_obj)
    entry = {"seq": 1, "crl_number": 1, "kind": "init",
             "op_id": inv["init_op_id"], "crl_sha256": vault_crl_der_sha,
             "prev_hash": _CRL_GENESIS_PREV_HASH,
             "published_at": iso_z(last_update)}
    entry["entry_hash"] = _crl_journal_entry_hash(entry)
    doc = {"schema": CRL_JOURNAL_SCHEMA, "generation": int(inv["generation"]),
           "ca_sha256": inv["ca_sha256"], "entries": [entry]}
    _write_crl_journal(vault, _validate_crl_journal_doc(doc, inv=inv))
    return doc


def _ensure_crl_journal_genesis(vault, inv, vault_crl_raw, vault_crl_number,
                                vault_crl_der_sha):
    doc = load_crl_journal(vault, inv=inv)
    if doc is not None:
        return doc
    require(int(vault_crl_number) == 1 and int(inv["crl_number"]) == 1,
            "CRL journal missing: previous CRL publication not accredited")
    return _genesis_crl_journal(vault, inv, vault_crl_raw,
                                vault_crl_der_sha)


def _require_crl_journal_accredited(vault, inv, vault_crl_raw,
                                    vault_crl_number, vault_crl_der_sha):
    """Previous-number accreditation gate for every number advance."""
    doc = _ensure_crl_journal_genesis(vault, inv, vault_crl_raw,
                                      vault_crl_number, vault_crl_der_sha)
    last = doc["entries"][-1]
    require(int(last["crl_number"]) == int(inv["crl_number"])
            and int(last["crl_number"]) == int(vault_crl_number),
            "CRL journal last publication != inventory/vault CRL number "
            "(unaccredited previous publication or rollback suspected)")
    require(last["crl_sha256"] == vault_crl_der_sha,
            "CRL journal last DER hash != vault CRL DER hash")
    return doc


def _append_crl_journal(vault, inv, kind, op_id, crl_number, crl_der_sha,
                        published_at):
    """Append one monotonic publication entry; idempotent on exact replay.

    Caller must hold the vault lock and must already have published the
    CRL object for ``crl_number``. Re-appending the same number with a
    different kind/op/DER is an explicit re-publication rejection; a gap
    (number != next seq) is rejected before anything is written.
    """
    require(kind in CRL_JOURNAL_KINDS, "CRL journal kind")
    require(OP_RE.match(op_id or ""), "CRL journal op_id")
    require(PIN_RE.match(crl_der_sha or ""), "CRL journal DER hash")
    crl_der_sha = str(crl_der_sha).lower()
    crl_number = int(crl_number)
    doc = load_crl_journal(vault, inv=inv)
    if doc is None:
        doc = {"schema": CRL_JOURNAL_SCHEMA,
               "generation": int(inv["generation"]),
               "ca_sha256": inv["ca_sha256"], "entries": []}
    entries = doc["entries"]
    for existing in entries:
        if int(existing["crl_number"]) == crl_number:
            require(existing["kind"] == kind
                    and existing["op_id"] == op_id
                    and existing["crl_sha256"] == crl_der_sha,
                    "CRL journal re-publication of number %s with a "
                    "different kind/op/DER suspected" % crl_number)
            return doc
    require(crl_number == len(entries) + 1,
            "CRL journal gap: cannot publish number %s after %s entries"
            % (crl_number, len(entries)))
    entry = {"seq": crl_number, "crl_number": crl_number, "kind": kind,
             "op_id": op_id, "crl_sha256": crl_der_sha,
             "prev_hash": entries[-1]["entry_hash"] if entries
             else _CRL_GENESIS_PREV_HASH,
             "published_at": iso_z(published_at)}
    entry["entry_hash"] = _crl_journal_entry_hash(entry)
    entries.append(entry)
    _write_crl_journal(vault, _validate_crl_journal_doc(doc, inv=inv))
    return doc


def _revoked_map_from_crl(crl_obj):
    got = {}
    for rc in crl_obj:
        when = getattr(rc, "revocation_date_utc", None) or rc.revocation_date
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        got[int(rc.serial_number)] = (
            rc.extensions.get_extension_for_class(
                x509.CRLReason).value.reason, trunc(when))
    return got


def _revoked_map_from_ledger(inv):
    want = {}
    for e in inv["entries"]:
        if e.get("state") != "revoked":
            continue
        require(e.get("revocation_date"),
                "Revoked ledger entry without revocation_date")
        when = datetime.fromisoformat(e["revocation_date"])
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        want[int(e["serial"], 16)] = (
            ReasonFlags.key_compromise
            if e.get("reason") == "key_compromise"
            else ReasonFlags.superseded, trunc(when))
    return want


def _require_crl_matches_ledger(crl_obj, inv):
    require(_revoked_map_from_crl(crl_obj) == _revoked_map_from_ledger(inv),
            "CRL revoked set differs from the ledger revoked set")


def _load_refresh_journal(vault):
    """Load the single refresh intent (public CRL PEM + binding fields)."""
    p = crl_refresh_journal_path(vault)
    if not os.path.lexists(p):
        return None
    doc = json.loads(read_bounded(p).decode())
    require(isinstance(doc, dict)
            and set(doc) == {"schema", "op_id", "approval_ref", "generation",
                             "ca_sha256", "from_number", "to_number",
                             "crl_pem", "crl_sha256",
                             "pre_refresh_ledger_sha256", "refresh_at_utc"},
            "Refresh journal fields")
    require(doc["schema"] == CRL_REFRESH_JOURNAL_SCHEMA, "Refresh journal schema")
    require(OP_RE.match(doc["op_id"] or ""), "Refresh journal op_id")
    require(APPROVAL_RE.match(doc["approval_ref"] or ""),
            "Refresh journal approval_ref")
    require(type(doc["generation"]) is int, "Refresh journal generation")
    require(PIN_RE.match(str(doc["ca_sha256"]))
            and PIN_RE.match(str(doc["crl_sha256"]))
            and PIN_RE.match(str(doc["pre_refresh_ledger_sha256"])),
            "Refresh journal pin/hash fields")
    require(type(doc["from_number"]) is int and doc["from_number"] >= 1
            and type(doc["to_number"]) is int
            and doc["to_number"] == doc["from_number"] + 1,
            "Refresh journal numbers must be adjacent")
    crl_obj = x509.load_pem_x509_crl(str(doc["crl_pem"]).encode())
    require(crl_number_of(crl_obj) == doc["to_number"],
            "Refresh journal CRL number mismatch")
    der_sha = hashlib.sha256(
        crl_obj.public_bytes(serialization.Encoding.DER)).hexdigest()
    require(der_sha == str(doc["crl_sha256"]).lower(),
            "Refresh journal DER hash mismatch")
    _parse_journal_ts(doc["refresh_at_utc"])
    return doc


def _save_refresh_journal(vault, doc):
    write_atomic(crl_refresh_journal_path(vault),
                 json.dumps(doc, sort_keys=True).encode() + b"\n", 0o600)


def find_entry(inv, serial_hex):
    for e in inv["entries"]:
        if e["serial"] == serial_hex:
            return e
    return None


def serial_hex(serial):
    return format(serial, "x")


def random_unique_serial(inv):
    while True:
        s = secrets.randbits(159)
        if s > 0 and find_entry(inv, serial_hex(s)) is None:
            return s


def transition(inv, entry, state, now):
    require(state in STATES, "Bad ledger state")
    entry["state"] = state
    entry["updated_at"] = trunc(now).isoformat()


# ----------------------------- X.509 core -----------------------------

def is_p256(pub):
    return isinstance(pub, ec.EllipticCurvePublicKey) and isinstance(
        pub.curve, ec.SECP256R1)


def subject_cn(cert):
    attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    require(len(attrs) == 1, "Subject must carry exactly one CN")
    return attrs[0].value


def require_pin(pin):
    """B4: a CA pin is mandatory everywhere verification is requested."""
    require(pin is not None and PIN_RE.match(str(pin)),
            "expected_ca_pin required (64-hex SHA-256 DER pin)")
    return str(pin).lower()


def validate_issuer(ca_cert, pin, now=None):
    """Exact CA contract; pin is mandatory. Returns public receipt fields.

    Internal construction self-checks pass pin=fingerprint(cert) explicitly;
    that equality is tautological there by design. Every public entry point
    (issue/rotate, revoke, verify, host install/verify) requires the caller
    to supply the independently pinned CA fingerprint and rejects any other.
    """
    now = trunc(now or utcnow())
    cn = subject_cn(ca_cert)
    require(CA_CN_RE.match(cn), "CA CN not the reader CA pattern")
    require(cn not in DENY_CN, "Denied CA CN")
    require(ca_cert.subject == ca_cert.issuer, "CA must be self-signed (subject==issuer)")
    require(is_p256(ca_cert.public_key()), "CA key must be ECDSA P-256")
    require(ca_cert.signature_hash_algorithm.__class__ is hashes.SHA256,
            "CA signature must be SHA-256")
    bc = ca_cert.extensions.get_extension_for_class(x509.BasicConstraints)
    ku = ca_cert.extensions.get_extension_for_class(x509.KeyUsage)
    require(bc.critical and bc.value.ca and bc.value.path_length == 0, "CA BasicConstraints")
    require(ku.critical and ku.value.key_cert_sign and ku.value.crl_sign
            and not ku.value.digital_signature and not ku.value.key_encipherment
            and not ku.value.data_encipherment and not ku.value.key_agreement
            and not ku.value.content_commitment, "CA KeyUsage")
    ca_cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier)
    ca_cert.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier)
    try:
        ca_cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        raise ValueError("CA must not carry SAN")
    except x509.ExtensionNotFound:
        pass
    start, end = validity(ca_cert)
    require(end - start <= timedelta(days=365) and end > start, "CA validity window")
    require_pin(pin)
    require(fingerprint(ca_cert) == str(pin).lower(), "CA pin mismatch")
    # Self-signature.
    ca_cert.public_key().verify(ca_cert.signature, ca_cert.tbs_certificate_bytes,
                                ec.ECDSA(ca_cert.signature_hash_algorithm))
    return {"ca_sha256": fingerprint(ca_cert), "ca_subject": cn,
            "ca_not_before": start.isoformat(), "ca_not_after": end.isoformat()}


def validate_leaf(leaf, ca_cert, now=None, crl=None, pin=None,
                  expected_crl_number=None, require_crl=False):
    """Exact leaf contract under a pinned CA.

    CRL semantics (B4): when a CRL is supplied (or require_crl is set),
    expected_crl_number is mandatory and is a monotonic floor: the CRL read
    must carry CRLNumber >= expected_crl_number. A floor (not equality) is
    used at verify time because a newer CRL may legitimately have been
    published after the pin was taken; install paths additionally require
    exact equality with the number bound in the issuance receipt.
    """
    require_pin(pin)
    now = trunc(now or utcnow())
    info = validate_issuer(ca_cert, pin=pin, now=now)
    require(subject_cn(leaf) == LEAF_CN, "Leaf CN")
    require(leaf.issuer == ca_cert.subject, "Leaf issuer != CA subject")
    require(is_p256(leaf.public_key()), "Leaf key must be ECDSA P-256")
    require(leaf.signature_hash_algorithm.__class__ is hashes.SHA256,
            "Leaf signature must be SHA-256")
    bc = leaf.extensions.get_extension_for_class(x509.BasicConstraints)
    ku = leaf.extensions.get_extension_for_class(x509.KeyUsage)
    eku = leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage)
    require(bc.critical and not bc.value.ca, "Leaf BasicConstraints")
    require(ku.critical and ku.value.digital_signature
            and not ku.value.key_cert_sign and not ku.value.crl_sign
            and not ku.value.key_encipherment and not ku.value.data_encipherment
            and not ku.value.key_agreement, "Leaf KeyUsage")
    require(eku.critical and list(eku.value) == [ExtendedKeyUsageOID.CLIENT_AUTH],
            "Leaf EKU must be clientAuth only")
    leaf.extensions.get_extension_for_class(x509.SubjectKeyIdentifier)
    leaf.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier)
    try:
        leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        raise ValueError("Leaf must not carry SAN")
    except x509.ExtensionNotFound:
        pass
    ca_cert.public_key().verify(leaf.signature, leaf.tbs_certificate_bytes,
                                ec.ECDSA(leaf.signature_hash_algorithm))
    start, end = validity(leaf)
    ca_start, ca_end = validity(ca_cert)
    require(start <= now < end, "Leaf not currently valid")
    require(ca_start <= start and end <= ca_end - timedelta(hours=24),
            "Leaf escapes CA validity minus 24h")
    require(end - now >= MIN_LEAF_USEFUL, "Leaf has <30 useful days")
    require(0 < leaf.serial_number < (1 << 159), "Leaf serial range")
    revoked = False
    crl_number = None
    require(not require_crl or crl is not None,
            "CRL required for verification (expected_crl_number pinned)")
    if crl is not None:
        # A supplied CRL always demands its pinned floor (adjustment 4):
        # without it a rolled-back CRL could validate a leaf silently.
        require(expected_crl_number is not None
                and int(expected_crl_number) >= 1,
                "expected_crl_number required when a CRL is supplied")
        crl_number = validate_crl(crl, ca_cert, pin=pin, now=now,
                                  expected_crl_number=expected_crl_number)
        revoked = crl.get_revoked_certificate_by_serial_number(
            leaf.serial_number) is not None
        require(not revoked, "Leaf is revoked in CRL")
    info.update({"leaf_sha256": fingerprint(leaf), "leaf_subject": LEAF_CN,
                 "leaf_serial": serial_hex(leaf.serial_number),
                 "leaf_spki_sha256": spki_sha256(leaf.public_key()),
                 "leaf_not_before": start.isoformat(),
                 "leaf_not_after": end.isoformat(),
                 "crl_number": crl_number, "revoked": revoked,
                 "chain_ok": True})
    return info


def validate_crl(crl, ca_cert, pin, now=None, expected_crl_number=None):
    """CRL contract under the pinned CA; expected number is a >= floor."""
    require_pin(pin)
    now = trunc(now or utcnow())
    info = validate_issuer(ca_cert, pin=pin, now=now)
    # ``issuer`` on current cryptography, ``issuer_name`` on older ones.
    issuer_name = getattr(crl, "issuer", None)
    if issuer_name is None:
        issuer_name = getattr(crl, "issuer_name", None)
    if issuer_name is not None:
        require(issuer_name == ca_cert.subject, "CRL issuer != CA subject")
    # AKI/SKI binding is version-independent and always checked.
    aki = crl.extensions.get_extension_for_class(
        x509.AuthorityKeyIdentifier).value.key_identifier
    ski = ca_cert.extensions.get_extension_for_class(
        x509.SubjectKeyIdentifier).value.digest
    require(aki is not None and aki == ski, "CRL AKI != CA SKI")
    ca_cert.public_key().verify(crl.signature, crl.tbs_certlist_bytes,
                                ec.ECDSA(crl.signature_hash_algorithm))
    crl.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier)
    number = crl.extensions.get_extension_for_class(x509.CRLNumber).value.crl_number
    require(expected_crl_number is None or int(expected_crl_number) >= 1,
            "Expected CRL number absent")
    if expected_crl_number is not None:
        require(number >= int(expected_crl_number),
                "CRL number below pinned floor")
    this_update, next_update = crl_validity(crl)
    require(this_update <= now < next_update, "CRL not currently valid")
    require(next_update <= this_update + timedelta(days=120), "CRL window >120d")
    return number


def _ca_extensions(builder, pub):
    return (builder
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True,
                                         False, False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(pub), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(pub),
                           critical=False))


def make_ca(now=None, generation=1):
    now = trunc(now or utcnow())
    start = now - SKEW
    cn = "bakata-prod-dropi-reader-ca-%s-g%02d" % (now.strftime("%Y%m%d"), int(generation))
    require(0 <= int(generation) <= 99, "Generation range")
    key = ec.generate_private_key(ec.SECP256R1())
    builder = (x509.CertificateBuilder().subject_name(name(cn)).issuer_name(name(cn))
               .public_key(key.public_key()).serial_number(x509.random_serial_number())
               .not_valid_before(start)
               .not_valid_after(start + timedelta(days=365)))
    cert = _ca_extensions(builder, key.public_key()).sign(key, hashes.SHA256())
    # Construction self-check only (tautological pin); public ops pin before use.
    validate_issuer(cert, pin=fingerprint(cert), now=start + SKEW)
    return key, cert


def validate_csr(csr):
    require(csr.is_signature_valid, "CSR signature invalid")
    require(subject_cn(csr) == LEAF_CN, "CSR CN")
    require(is_p256(csr.public_key()), "CSR key must be ECDSA P-256")
    try:
        csr.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        raise ValueError("CSR SAN not accepted (leaf carries none)")
    except x509.ExtensionNotFound:
        pass
    return {"csr_sha256": hashlib.sha256(csr.public_bytes(
        serialization.Encoding.DER)).hexdigest(),
        "leaf_spki_sha256": spki_sha256(csr.public_key())}


def issue_leaf(ca_key, ca_cert, csr, serial, now=None, validity_days=90):
    """Sign a leaf from a validated CSR; never copies CSR extensions."""
    require(is_p256(ca_key.public_key()), "CA key must be P-256")
    require(spki_der(ca_key.public_key()) == spki_der(ca_cert.public_key()), "CA pair")
    validate_csr(csr)
    now = trunc(now or utcnow())
    ca_start, ca_end = validity(ca_cert)
    require(ca_start <= now < ca_end, "CA not valid now")
    start = max(ca_start, now - SKEW)
    end = min(start + timedelta(days=int(validity_days)), ca_end - timedelta(hours=24))
    require(end - start >= MIN_LEAF_USEFUL, "Leaf would have <30 useful days")
    require(end - now >= MIN_LEAF_USEFUL, "Leaf would have <30 useful days from now")
    require(0 < int(serial) < (1 << 159), "Serial must fit 159 bits")
    builder = (x509.CertificateBuilder().subject_name(name(LEAF_CN))
               .issuer_name(ca_cert.subject).public_key(csr.public_key())
               .serial_number(int(serial)).not_valid_before(start).not_valid_after(end)
               .add_extension(x509.BasicConstraints(ca=False, path_length=None),
                              critical=True)
               .add_extension(x509.KeyUsage(True, False, False, False, False, False,
                                            False, False, False), critical=True)
               .add_extension(x509.ExtendedKeyUsage(
                   [ExtendedKeyUsageOID.CLIENT_AUTH]), critical=True)
               .add_extension(x509.SubjectKeyIdentifier.from_public_key(
                   csr.public_key()), critical=False)
               .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(
                   ca_key.public_key()), critical=False))
    return builder.sign(ca_key, hashes.SHA256())


def make_crl(ca_key, ca_cert, revoked_entries, crl_number, now=None):
    now = trunc(now or utcnow())
    require(spki_der(ca_key.public_key()) == spki_der(ca_cert.public_key()), "CA pair")
    require(int(crl_number) >= 1, "CRL number must advance from 0")
    _, ca_end = validity(ca_cert)
    last = now - SKEW
    builder = (x509.CertificateRevocationListBuilder()
               .issuer_name(ca_cert.subject)
               .last_update(last)
               .next_update(min(last + timedelta(days=120), ca_end))
               .add_extension(x509.CRLNumber(int(crl_number)), critical=False)
               .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(
                   ca_key.public_key()), critical=False))
    for e in revoked_entries:
        reason = (ReasonFlags.key_compromise if e.get("reason") == "key_compromise"
                  else ReasonFlags.superseded)
        rb = (x509.RevokedCertificateBuilder()
              .serial_number(int(e["serial"], 16))
              .revocation_date(datetime.fromisoformat(e["revocation_date"]))
              .add_extension(x509.CRLReason(reason), critical=False))
        builder = builder.add_revoked_certificate(rb.build())
    return builder.sign(ca_key, hashes.SHA256())


# ----------------------------- envelope -----------------------------

def aad_bytes(version, purpose, environment, generation, op_id,
              ca_sha256, recipient_spki_sha256):
    doc = {"schema": ENVELOPE_SCHEMA, "version": int(version), "purpose": purpose,
           "environment": environment, "generation": int(generation),
           "op_id": op_id, "ca_sha256": ca_sha256,
           "recipient_spki_sha256": recipient_spki_sha256}
    return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()


def seal_vault(plaintext, recipient_pub, *, purpose, environment, generation,
               op_id, ca_sha256, version=1):
    require(isinstance(recipient_pub, rsa.RSAPublicKey),
            "Recipient must be an RSA public key")
    require(recipient_pub.key_size >= MIN_RSA_BITS, "Recipient RSA below 3072 bits")
    pin = spki_sha256(recipient_pub)
    aad = aad_bytes(version, purpose, environment, generation, op_id,
                    ca_sha256, pin)
    dek = os.urandom(32)
    nonce = os.urandom(12)
    ciphertext = AESGCM(dek).encrypt(nonce, plaintext, aad)
    wrapped = recipient_pub.encrypt(
        dek, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),
                          algorithm=hashes.SHA256(), label=None))
    env = {"schema": ENVELOPE_SCHEMA, "version": int(version), "purpose": purpose,
           "environment": environment, "generation": int(generation),
           "op_id": op_id, "ca_sha256": ca_sha256, "recipient_spki_sha256": pin,
           "nonce": base64.b64encode(nonce).decode(),
           "wrapped_dek": base64.b64encode(wrapped).decode(),
           "ciphertext": base64.b64encode(ciphertext).decode()}
    return env


def open_vault(envelope, recipient_priv, *, purpose=None, environment=None,
               generation=None, op_id=None, ca_sha256=None, recipient_pin=None):
    """Authenticate (GCM tag) before any plaintext is parsed/returned."""
    require(envelope.get("schema") == ENVELOPE_SCHEMA, "Envelope schema")
    require(envelope.get("recipient_spki_sha256") and
            PIN_RE.match(str(envelope["recipient_spki_sha256"])), "Envelope pin")
    pin = spki_sha256(recipient_priv.public_key())
    require(pin == envelope["recipient_spki_sha256"], "Recipient pin mismatch")
    if recipient_pin is not None:
        require(recipient_pin.lower() == pin, "Expected recipient pin mismatch")
    for field, want in (("purpose", purpose), ("environment", environment),
                        ("generation", generation), ("op_id", op_id),
                        ("ca_sha256", ca_sha256)):
        if want is not None:
            require(envelope.get(field) == want, "Envelope AAD field mismatch")
    aad = aad_bytes(envelope["version"], envelope["purpose"],
                    envelope["environment"], envelope["generation"],
                    envelope["op_id"], envelope["ca_sha256"],
                    envelope["recipient_spki_sha256"])
    try:
        dek = recipient_priv.decrypt(
            base64.b64decode(envelope["wrapped_dek"], validate=True),
            padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),
                         algorithm=hashes.SHA256(), label=None))
        nonce = base64.b64decode(envelope["nonce"], validate=True)
        ct = base64.b64decode(envelope["ciphertext"], validate=True)
        return AESGCM(dek).decrypt(nonce, ct, aad)  # tag verified here
    except InvalidTag:
        raise ValueError("Envelope authentication failed")
    except ValueError:
        raise ValueError("Envelope authentication failed")


def read_envelope(path):
    raw = read_bounded(path, MAX_ENVELOPE)
    env = json.loads(raw.decode())
    require(set(env) == {"schema", "version", "purpose", "environment",
                         "generation", "op_id", "ca_sha256",
                         "recipient_spki_sha256", "nonce", "wrapped_dek",
                         "ciphertext"}, "Envelope fields")
    return env


def seal_vault_file(path, plaintext, recipient_pub, **kw):
    env = seal_vault(plaintext, recipient_pub, **kw)
    write_new(path, json.dumps(env, sort_keys=True).encode() + b"\n", 0o600)
    return env


# ----------------------------- vault ops -----------------------------

def load_recipient_pub(path, expected_pin=None):
    pub = serialization.load_pem_public_key(read_bounded(path))
    require(isinstance(pub, rsa.RSAPublicKey),
            "Recipient must be an RSA public key")
    require(pub.key_size >= MIN_RSA_BITS,
            "Recipient RSA below 3072 bits")
    if expected_pin is not None:
        require(PIN_RE.match(expected_pin) and spki_sha256(pub) == expected_pin.lower(),
                "Recipient pin mismatch")
    return pub


def _interactive_passphrase():
    """TTY prompt for an encrypted recipient key; never argv/env/stdout."""
    import getpass
    return getpass.getpass("Recipient private key passphrase: ")


def load_recipient_priv(path, expected_pin=None, password_provider=None):
    """Load the custodian RSA key, unencrypted or interactively unlocked.

    An unencrypted key (the format declares no encryption) loads with no
    password and the provider is never called. An encrypted PKCS#8 key
    requires ``password_provider`` -- a reviewed callable returning the
    passphrase from a secure interactive prompt (CLI: getpass). Passwords
    are never accepted via argv, environment or stdout, and an encrypted
    key without a provider is an explicit rejection, not a silent retry.
    """
    raw = read_bounded(path)
    encrypted = b"BEGIN ENCRYPTED" in raw[:4096]

    def _load_with_provider():
        require(password_provider is not None,
                "Recipient private key is encrypted; interactive unlock "
                "required (passwords are never accepted via argv/env)")
        pw = password_provider()
        require(pw, "Empty recipient passphrase")
        if isinstance(pw, str):
            pw = pw.encode()
        buf = bytearray(pw)
        try:
            return serialization.load_pem_private_key(raw, password=bytes(buf))
        finally:
            for i in range(len(buf)):
                buf[i] = 0
            del buf

    if encrypted:
        key = _load_with_provider()
    else:
        try:
            key = serialization.load_pem_private_key(raw, password=None)
        except TypeError:
            # Format declares encryption through the parser instead of the
            # PEM header; treat it exactly like the encrypted branch.
            key = _load_with_provider()
    require(isinstance(key, rsa.RSAPrivateKey),
            "Recipient must be an RSA private key")
    if expected_pin is not None:
        require(PIN_RE.match(expected_pin)
                and spki_sha256(key.public_key()) == expected_pin.lower(),
                "Recipient pin mismatch")
    return key


def load_ca(vault):
    p = Path(vault) / "ca.pem"
    require(os.path.lexists(p), "Vault CA missing")
    return x509.load_pem_x509_certificate(read_bounded(p))


def public_receipt(**kw):
    out = {"schema": "bakata-reader-pki-receipt-v1", "environment": ENV,
           "activation": False, "aws_calls": 0, "provider_calls": 0}
    out.update(kw)
    return out


def init_journal_path(vault):
    return Path(vault) / "init-ca-journal.json"


def load_init_journal(vault):
    p = init_journal_path(vault)
    if not os.path.lexists(p):
        return None
    doc = json.loads(read_bounded(p).decode())
    require(doc.get("schema") == INIT_JOURNAL_SCHEMA, "Init journal schema")
    require(set(doc) == {"schema", "op_id", "approval_ref", "generation",
                         "recipient_spki_sha256", "ca_sha256", "ca_pem",
                         "envelope", "crl_pem", "crl_number",
                         "copy2_requested", "completed"}, "Init journal fields")
    return doc


def _save_init_journal(vault, doc):
    write_atomic(init_journal_path(vault),
                 json.dumps(doc, sort_keys=True).encode() + b"\n", 0o600)


def _init_step_done(doc, step):
    return step in doc.get("completed", {})


def _init_mark(doc, step, now):
    require(step in INIT_STEPS, "Init step")
    doc["completed"][step] = trunc(now).isoformat() if now else utcnow().isoformat()


def _init_incompatible(step, detail):
    raise ValueError(
        "init-ca incompatible partial state at step %s: %s (no regeneration; "
        "reconcile the vault explicitly)" % (step, detail))


def _init_ensure_file(path, raw, step, mode=0o400):
    """Write raw exclusively, or validate an existing file on resume.

    An existing artifact must not only be bytes-equal to what the journal
    step published: on POSIX it must also be a regular non-symlink file
    with exactly the mode that step creates it with and the effective
    owner's uid (adjustment 10). Anything else is an incompatible partial
    state at that step, never silently adopted.
    """
    if os.path.lexists(path):
        refuse_symlink(path)
        if os.name == "posix":
            st = os.lstat(path)
            require(stat.S_ISREG(st.st_mode),
                    "artifact is not a regular file at step " + step)
            require(stat.S_IMODE(st.st_mode) == mode,
                    "artifact mode mismatch at step " + step)
            euid = os.geteuid() if hasattr(os, "geteuid") else os.getuid()
            require(st.st_uid == euid,
                    "artifact owner mismatch at step " + step)
        require(read_bounded(Path(path)) == raw,
                "artifact does not match init journal at step " + step)
        return False
    write_new(Path(path), raw, mode)
    return True


def op_init_ca(vault, recipient_pub_path, recipient_pin, generation, op_id,
               approval_ref, copy2=None, now=None, fault=lambda phase: None):
    """Resumable CA bootstrap (B3), journalled per op_id with fsynced steps.

    The generation commit point is a single atomic journal write carrying
    only public/encrypted payloads: the CA public PEM, the sealed envelope
    (ciphertext) and CRL #1 PEM. The CA private key exists in clear only in
    memory of the first run before that write; it is never persisted in
    clear and never needed again. Re-running with the same op_id resumes
    the first unpublished step from the journal payloads, reusing the same
    CA. Any artifact contradicting the journal (or a partial vault with no
    journal) is an explicit incompatible-state error naming the exact step;
    a second CA is never generated for the same op_id.
    """
    now = trunc(now or utcnow())
    require(APPROVAL_RE.match(approval_ref or ""), "approval_ref")
    require(OP_RE.match(op_id or ""), "op_id")
    require(PIN_RE.match(recipient_pin or ""), "recipient_pin")
    generation = int(generation)
    vault = Path(vault)
    ensure_private_dir(vault)
    with vault_lock(vault):
        pub = load_recipient_pub(Path(recipient_pub_path), recipient_pin)
        doc = load_init_journal(vault)
        inv_existing = load_inventory(vault)
        if doc is None:
            if inv_existing is not None:
                if inv_existing.get("init_op_id") == op_id and os.path.lexists(
                        vault / "receipt-init-ca.json"):
                    receipt = json.loads(read_bounded(
                        vault / "receipt-init-ca.json").decode())
                    require(receipt.get("op_id") == op_id
                            and receipt.get("ca_sha256")
                            == inv_existing["ca_sha256"],
                            "Existing init receipt mismatch")
                    return receipt  # idempotent: legacy complete vault
                _init_incompatible(
                    "inventory-published",
                    "inventory exists without an init journal")
            for artifact, step in (("ca-envelope.json", "envelope-published"),
                                   ("ca.pem", "ca-published"),
                                   ("crl.pem", "crl-published")):
                if os.path.lexists(vault / artifact):
                    _init_incompatible(step, artifact + " exists without an "
                                       "init journal")
            key, cert = make_ca(now=now, generation=generation)
            env = seal_vault(key_pem(key), pub, purpose="reader-ca",
                             environment=ENV, generation=generation,
                             op_id=op_id, ca_sha256=fingerprint(cert))
            # Initial empty CRL is number 1; revoke advances it monotonically.
            # It is public, so it is sealed into the journal payload while
            # the key is still in memory; resume never needs the key again.
            crl = make_crl(key, cert, [], 1, now=now)
            del key
            doc = {"schema": INIT_JOURNAL_SCHEMA, "op_id": op_id,
                   "approval_ref": approval_ref, "generation": generation,
                   "recipient_spki_sha256": spki_sha256(pub),
                   "ca_sha256": fingerprint(cert),
                   "ca_pem": pem(cert).decode(),
                   "envelope": env, "crl_pem": pem_crl(crl).decode(),
                   "crl_number": 1,
                   "copy2_requested": copy2 is not None, "completed": {}}
            _init_mark(doc, "ca-generated", now)
            _init_mark(doc, "envelope-sealed", now)
            _save_init_journal(vault, doc)
            fault("ca-generated")
            fault("envelope-sealed")
        else:
            require(doc["op_id"] == op_id,
                    "init-ca journal belongs to a different op_id at step "
                    "ca-generated (no regeneration)")
            require(doc["approval_ref"] == approval_ref,
                    "init-ca approval_ref mismatch on resume at step "
                    "ca-generated")
            require(int(doc["generation"]) == generation,
                    "init-ca generation mismatch on resume at step "
                    "ca-generated")
            require(doc["recipient_spki_sha256"] == recipient_pin.lower(),
                    "init-ca recipient pin mismatch on resume at step "
                    "ca-generated")
            require(bool(doc["copy2_requested"]) == (copy2 is not None),
                    "init-ca copy2 mismatch on resume at step "
                    "envelope-copy2-sealed")
            cert = x509.load_pem_x509_certificate(doc["ca_pem"].encode())
            require(fingerprint(cert) == doc["ca_sha256"],
                    "Init journal CA fingerprint mismatch at step ca-generated")
            env = doc["envelope"]
            require(env.get("ca_sha256") == doc["ca_sha256"]
                    and env.get("op_id") == op_id
                    and env.get("generation") == generation,
                    "Init journal envelope mismatch at step envelope-sealed")
        cert = x509.load_pem_x509_certificate(doc["ca_pem"].encode())
        env_bytes = json.dumps(doc["envelope"], sort_keys=True).encode() + b"\n"
        # envelope-published
        _init_ensure_file(vault / "ca-envelope.json", env_bytes,
                          "envelope-published", 0o600)
        if not _init_step_done(doc, "envelope-published"):
            _init_mark(doc, "envelope-published", now)
            _save_init_journal(vault, doc)
        fault("envelope-published")
        # envelope-copy2-sealed
        if doc["copy2_requested"]:
            _init_ensure_file(Path(copy2), env_bytes,
                              "envelope-copy2-sealed", 0o600)
            if not _init_step_done(doc, "envelope-copy2-sealed"):
                _init_mark(doc, "envelope-copy2-sealed", now)
                _save_init_journal(vault, doc)
            fault("envelope-copy2-sealed")
        else:
            if not _init_step_done(doc, "envelope-copy2-sealed"):
                _init_mark(doc, "envelope-copy2-sealed", now)
                _save_init_journal(vault, doc)
        # crl-published
        crl_raw = doc["crl_pem"].encode()
        crl_obj = x509.load_pem_x509_crl(crl_raw)
        require(validate_crl(crl_obj, cert, pin=doc["ca_sha256"], now=now,
                             expected_crl_number=1) == 1,
                "Init CRL mismatch at step crl-published")
        _init_ensure_file(vault / "crl.pem", crl_raw, "crl-published", 0o400)
        if not _init_step_done(doc, "crl-published"):
            _init_mark(doc, "crl-published", now)
            _save_init_journal(vault, doc)
        fault("crl-published")
        # ca-published
        _init_ensure_file(vault / "ca.pem", doc["ca_pem"].encode(),
                          "ca-published", 0o400)
        if not _init_step_done(doc, "ca-published"):
            _init_mark(doc, "ca-published", now)
            _save_init_journal(vault, doc)
        fault("ca-published")
        # inventory-published
        inv = load_inventory(vault)
        if inv is None:
            inv = new_inventory(cert, generation)
            inv["init_op_id"] = op_id
            save_inventory(vault, inv)
            _init_mark(doc, "inventory-published", now)
            _save_init_journal(vault, doc)
        else:
            require(inv.get("ca_sha256") == doc["ca_sha256"]
                    and inv.get("init_op_id") == op_id
                    and int(inv.get("generation", -1)) == generation,
                    "Inventory mismatch at step inventory-published")
            if not _init_step_done(doc, "inventory-published"):
                _init_mark(doc, "inventory-published", now)
                _save_init_journal(vault, doc)
        fault("inventory-published")
        # REC-2: accredit CRL #1 in the monotonic CRL journal before the
        # receipt; idempotent on resume (same op/DER re-append is a no-op).
        init_crl_obj = x509.load_pem_x509_crl(doc["crl_pem"].encode())
        _append_crl_journal(
            vault, inv, "init", op_id, 1,
            hashlib.sha256(init_crl_obj.public_bytes(
                serialization.Encoding.DER)).hexdigest(), now)
        fault("crl-journal-published")
        # receipt-published (public data only; safe to re-derive on resume)
        receipt = public_receipt(
            state="READER_CA_INITIALIZED", op_id=op_id,
            approval_ref=approval_ref, generation=generation,
            **validate_issuer(cert, pin=doc["ca_sha256"], now=now),
            recipient_spki_sha256=spki_sha256(pub),
            envelope_copies=2 if doc["copy2_requested"] else 1)
        add_ledger_fields(receipt, inv)
        write_atomic(vault / "receipt-init-ca.json",
                     json.dumps(receipt, sort_keys=True).encode() + b"\n", 0o600)
        _init_mark(doc, "receipt-published", now)
        _save_init_journal(vault, doc)
        fault("receipt-published")
        return receipt



def _unseal_ca(vault, ca_cert, decrypt_key_path, recipient_pin,
               password_provider=None):
    env_path = Path(vault) / "ca-envelope.json"
    require(os.path.lexists(env_path), "CA envelope missing")
    env = read_envelope(env_path)
    # Raw parse: every caller gates inventory/CRL joint consistency (or,
    # for revoke resume, the explicit pending-publication checks) before
    # unsealing; the pending state must remain unsealable by resume only.
    inv = _parse_inventory(vault)
    require(env["ca_sha256"] == fingerprint(ca_cert), "Envelope CA mismatch")
    require(inv is not None and env["op_id"] == inv.get("init_op_id"),
            "Envelope init op mismatch")
    require(env["generation"] == inv["generation"], "Envelope generation mismatch")
    priv = load_recipient_priv(Path(decrypt_key_path), recipient_pin,
                               password_provider=password_provider)
    plain = open_vault(env, priv, purpose="reader-ca", environment=ENV,
                       generation=inv["generation"], op_id=inv["init_op_id"],
                       ca_sha256=fingerprint(ca_cert),
                       recipient_pin=recipient_pin)
    # Best-effort wipe of our plaintext copy (bytearray) after parsing;
    # the parsed key object itself holds immutable ints and cannot be
    # wiped through the cryptography API -- callers drop it (del) promptly.
    buf = bytearray(plain)
    try:
        key = serialization.load_pem_private_key(bytes(buf), password=None)
    finally:
        for i in range(len(buf)):
            buf[i] = 0
        del buf, plain
    return key, env


def op_issue(vault, csr_path, out_dir, decrypt_key_path, recipient_pin, op_id,
             approval_ref, now=None, mode="issue", fault=lambda phase: None,
             *, expected_ca_pin, expected_crl_number,
             expected_ledger_sha256=None, password_provider=None):
    """Issue/rotate under a mandatory independent CA pin (B4) and CRL floor.

    The serial is reserved and fsynced in the locked inventory BEFORE
    signing. A cut after reservation strands a `reserved` entry that must
    be abandoned (never-signed attestation) or revoked (signature may have
    exited) before any reissue; serials are never reused (B2).

    ``expected_crl_number`` is MANDATORY (no default): a vault that has
    been initialized always carries a CRL numbered >= 1, so issuing
    without an operator-pinned floor would let a consistently rolled-back
    vault (inventory+CRL pair restored to #1 after #2 was known) silently
    re-sign under the lower number (SubQ-B1 residual, adjustment 1). The
    floor is a >= bound on the inventoried CRL number checked before any
    reservation or signature; an optional ``expected_ledger_sha256``
    additionally pins the exact ledger digest. The issued receipt binds
    the exact bundle CRL number and ledger digest.
    """
    now = trunc(now or utcnow())
    require_pin(expected_ca_pin)
    require(expected_crl_number is not None
            and int(expected_crl_number) >= 1,
            "expected_crl_number required (CRL floor)")
    require(APPROVAL_RE.match(approval_ref or ""), "approval_ref")
    require(OP_RE.match(op_id or ""), "op_id")
    vault, out_dir = Path(vault), Path(out_dir)
    ca = load_ca(vault)
    require(fingerprint(ca) == str(expected_ca_pin).lower(),
            "CA pin mismatch (expected_ca_pin)")
    csr = x509.load_pem_x509_csr(read_bounded(Path(csr_path)))
    csr_info = validate_csr(csr)
    ensure_private_dir(out_dir)
    with vault_lock(vault):
        inv = load_inventory(vault)
        require(inv and inv["ca_sha256"] == fingerprint(ca), "Inventory/CA mismatch")
        require(inv["ca_sha256"] == str(expected_ca_pin).lower(),
                "CA pin mismatch with inventory")
        require_ledger_floor(
            inv, expected_crl_number=expected_crl_number,
            expected_ledger_sha256=expected_ledger_sha256)
        # No silent overwrite (hardening): the bundle directory must be
        # empty before reserving/signing, so a retry cannot clobber a
        # previously issued bundle under a new serial.
        require(not list(out_dir.iterdir()),
                "Issue output directory not empty")
        validate_issuer(ca, pin=expected_ca_pin, now=now)
        key, env = _unseal_ca(vault, ca, decrypt_key_path, recipient_pin,
                              password_provider=password_provider)
        require(spki_der(key.public_key()) == spki_der(ca.public_key()), "CA pair")
        serial = random_unique_serial(inv)
        entry = {"op_id": op_id, "serial": serial_hex(serial),
                 "state": "reserved", "approval_ref": approval_ref,
                 "mode": mode, "csr_sha256": csr_info["csr_sha256"],
                 "leaf_spki_sha256": csr_info["leaf_spki_sha256"],
                 "created_at": now.isoformat(), "updated_at": now.isoformat()}
        inv["entries"].append(entry)
        save_inventory(vault, inv)  # reservation durable BEFORE signing
        fault("serial-reserved")
        leaf = issue_leaf(key, ca, csr, serial, now=now)
        info = validate_leaf(leaf, ca, now=now, pin=expected_ca_pin)
        entry.update({"leaf_sha256": info["leaf_sha256"],
                      "not_before": info["leaf_not_before"],
                      "not_after": info["leaf_not_after"]})
        fault("leaf-signed")
        transition(inv, entry, "issued", now)
        save_inventory(vault, inv)
        fault("issued-recorded")
        # Canonical CRL (delta minimo): reuse the vault's official current
        # CRL object verbatim -- same DER, same number -- instead of
        # re-signing a second CRL under the same number. One DER object
        # per (CA, number); its digest is bound into the issue receipt.
        vault_crl_raw, vault_crl_number, vault_crl_der_sha = _vault_crl_info(
            vault, ca)
        require(vault_crl_number == int(inv["crl_number"]),
                "Vault CRL number != inventory CRL number at issue")
        crl = x509.load_pem_x509_crl(vault_crl_raw)
        # Bind the exact CRL number into the leaf info/receipt (B4) and
        # re-validate the leaf against that CRL under the pin.
        info = validate_leaf(leaf, ca, now=now, crl=crl, pin=expected_ca_pin,
                             expected_crl_number=max(1, inv["crl_number"]))
        for fname, raw, m in (("ca.pem", pem(ca), 0o400),
                              ("leaf.pem", pem(leaf), 0o400),
                              ("crl.pem", vault_crl_raw, 0o400)):
            write_atomic(out_dir / fname, raw, m)
        receipt = public_receipt(state="READER_LEAF_ISSUED", op_id=op_id,
                                 approval_ref=approval_ref, mode=mode,
                                 generation=inv["generation"], **info)
        add_ledger_fields(receipt, inv)
        receipt["crl_sha256"] = vault_crl_der_sha
        write_atomic(out_dir / "receipt.json",
                     json.dumps(receipt, sort_keys=True).encode() + b"\n", 0o600)
        del key
        return receipt


def pem_crl(crl):
    return crl.public_bytes(serialization.Encoding.PEM)


def _entry_age_seconds(entry, now):
    try:
        created = datetime.fromisoformat(entry["created_at"])
    except Exception:
        return None
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return max(0, int((now - created).total_seconds()))


def list_reservations(vault, now=None, state=None):
    """List ledger entries by state/age (B2 reconciliation surface)."""
    now = trunc(now or utcnow())
    require(state is None or state in STATES, "Bad ledger state filter")
    inv = load_inventory(Path(vault))
    require(inv, "Vault not initialized")
    rows = []
    for e in inv["entries"]:
        if state is not None and e["state"] != state:
            continue
        rows.append({"serial": e["serial"], "state": e["state"],
                     "op_id": e.get("op_id"),
                     "approval_ref": e.get("approval_ref"),
                     "mode": e.get("mode"),
                     "created_at": e.get("created_at"),
                     "updated_at": e.get("updated_at"),
                     "age_seconds": _entry_age_seconds(e, now),
                     "leaf_sha256": e.get("leaf_sha256"),
                     "reason": e.get("reason") or e.get("abandon_reason")})
    rows.sort(key=lambda r: (r.get("created_at") or "", r["serial"]))
    return add_ledger_fields(
        public_receipt(state="READER_RESERVATIONS_LISTED",
                       ca_sha256=inv["ca_sha256"],
                       generation=inv["generation"], count=len(rows),
                       reservations=rows), inv)


def serial_is_burned(inv, serial_hex_text):
    """Any recorded serial (incl. abandoned/revoked) is never reused."""
    return find_entry(inv, str(serial_hex_text).lower()) is not None


def abandon_reserved_serial(vault, serial_hex_text, reason,
                            signer_attestation, approval_ref, op_id, now=None,
                            *, expected_ca_pin):
    """Abandon a stranded reservation (B2a); never reuses the serial.

    Only a `reserved` entry with no recorded leaf signature in the ledger
    may be abandoned, and only under the caller's explicit attestation
    signer_attestation="never_signed" (the signing process provably died
    before a leaf could be recorded/published: reservations are fsynced
    before signing and leaf_sha256 is only persisted with the issued
    transition, bundle files only after it). If a signature may have
    exited, abandonment is refused: revoke the reserved serial first
    (op_revoke with signature_may_have_exited), which puts it on the CRL
    under a fresh serial lineage. On any doubt: abandon is prohibited.
    The motive, attestation, approval and op are persisted on the entry.
    """
    now = trunc(now or utcnow())
    require_pin(expected_ca_pin)
    require(APPROVAL_RE.match(approval_ref or ""), "approval_ref")
    require(OP_RE.match(op_id or ""), "op_id")
    reason = (reason or "").strip()
    require(1 <= len(reason) <= 200
            and all(ord(c) >= 0x20 and ord(c) != 0x7f for c in reason),
            "abandon reason (motive) required, sanitized")
    require(signer_attestation in ("never_signed",
                                   "signature_may_have_exited"),
            "signer_attestation required")
    vault = Path(vault)
    ca = load_ca(vault)
    require(fingerprint(ca) == str(expected_ca_pin).lower(),
            "CA pin mismatch (expected_ca_pin)")
    with vault_lock(vault):
        inv = load_inventory(vault)
        require(inv and inv["ca_sha256"] == str(expected_ca_pin).lower(),
                "Inventory/CA pin mismatch")
        entry = find_entry(inv, str(serial_hex_text).lower())
        require(entry is not None, "Serial not in inventory")
        require(entry["state"] == "reserved",
                "Only a reserved serial can be abandoned (state=%s); "
                "issued/installed must be revoked or retired"
                % entry["state"])
        require(not entry.get("leaf_sha256"),
                "Ledger records a signature for this serial; abandon "
                "prohibited, revoke it instead")
        require(signer_attestation == "never_signed",
                "Signature may have exited: revoke the reserved serial "
                "with signature_may_have_exited before abandon/reissue; "
                "abandon with never_signed attestation is refused on doubt")
        entry["abandon_reason"] = reason
        entry["abandon_attestation"] = signer_attestation
        entry["abandoned_at"] = now.isoformat()
        entry["abandon_op_id"] = op_id
        entry["abandon_approval_ref"] = approval_ref
        entry["serial_reusable"] = False
        transition(inv, entry, "abandoned", now)
        save_inventory(vault, inv)
        return add_ledger_fields(
            public_receipt(state="READER_SERIAL_ABANDONED",
                           serial=entry["serial"], reason=reason,
                           signer_attestation=signer_attestation,
                           op_id=op_id, approval_ref=approval_ref,
                           ca_sha256=inv["ca_sha256"],
                           serial_reusable=False), inv)


def op_revoke(vault, serial_text, reason_field, decrypt_key_path, recipient_pin,
              op_id, approval_ref, out_crl=None, now=None,
              *, expected_ca_pin, expected_crl_number,
              expected_ledger_sha256=None,
              signature_may_have_exited=False, fault=lambda phase: None,
              password_provider=None):
    """Revoke under pin + CRL floor (SubQ-B1): the new CRL number is
    always > the pinned floor and > the inventoried/file number, so a
    rolled-back ledger can never re-sign a lower CRL.

    Recoverable publication (canonical CRL delta): the inventory
    transition (revoked entry, recorded revocation date, advanced CRL
    number, pre-revoke ledger digest) is fsynced FIRST; the new CRL is
    then generated from that recorded date, so exactly one DER object
    exists per (CA, number): a resume that finds a CRL already at the
    new number validates its revoked set against the ledger and reuses
    that object verbatim (ECDSA signatures are randomized, so it is
    never regenerated). A cut between inventory, vault CRL, out CRL and
    receipt leaves an explicit pending state: ordinary ops keep failing
    closed on the number mismatch, while re-running this same revoke
    (same serial/reason; pinned ledger digest must equal the recorded
    pre-revoke digest) resumes publication idempotently. Any other
    mismatch -- different serial/reason, non-adjacent numbers, or a
    different DER already at the new number -- is rejected explicitly.
    """
    now = trunc(now or utcnow())
    require_pin(expected_ca_pin)
    require(expected_crl_number is not None
            and int(expected_crl_number) >= 1,
            "expected_crl_number required (CRL floor)")
    require(APPROVAL_RE.match(approval_ref or ""), "approval_ref")
    require(OP_RE.match(op_id or ""), "op_id")
    require(reason_field in ("key_compromise", "superseded"), "revoke reason")
    serial = int(serial_text, 16) if re.fullmatch(r"[0-9a-fA-F]+", serial_text) \
        else int(serial_text)
    vault = Path(vault)
    ca = load_ca(vault)
    require(fingerprint(ca) == str(expected_ca_pin).lower(),
            "CA pin mismatch (expected_ca_pin)")
    with vault_lock(vault):
        inv = _parse_inventory(vault)
        require(inv and inv["ca_sha256"] == fingerprint(ca), "Inventory/CA mismatch")
        require(inv["ca_sha256"] == str(expected_ca_pin).lower(),
                "CA pin mismatch with inventory")
        validate_issuer(ca, pin=expected_ca_pin, now=now)
        entry = find_entry(inv, serial_hex(serial))
        require(entry is not None, "Serial not in inventory")
        _vault_raw, vault_crl_number, vault_crl_der_sha = _vault_crl_info(vault, ca)
        resume = entry["state"] == "revoked"
        if resume:
            # Pending-publication resume: bind to the recorded first
            # attempt, never to a silently different revocation.
            require(int(inv["crl_number"]) >= int(expected_crl_number),
                    "Ledger CRL number below pinned floor")
            require(entry.get("reason") == reason_field
                    and entry.get("revocation_date"),
                    "Revoke resume mismatch (serial/reason/date); "
                    "refusing ambiguous revocation resume")
            if entry.get("revoke_op_id") is not None:
                require(entry["revoke_op_id"] == op_id
                        and entry.get("revoke_approval_ref") == approval_ref,
                        "Revoke resume op/approval mismatch with the "
                        "recorded first attempt")
            require(int(inv["crl_number"]) in (vault_crl_number,
                                                vault_crl_number + 1),
                    "Inventory/CRL number mismatch (rollback suspected): "
                    "ledger=%s crl=%s; refusing revoke resume"
                    % (inv["crl_number"], vault_crl_number))
            if expected_ledger_sha256 is not None:
                require(PIN_RE.match(str(expected_ledger_sha256))
                        and entry.get("pre_revoke_ledger_sha256")
                        == str(expected_ledger_sha256).lower(),
                        "Revoke resume ledger digest mismatch with "
                        "recorded pre-revoke ledger")
            revocation_dt = datetime.fromisoformat(entry["revocation_date"])
            if revocation_dt.tzinfo is None:
                revocation_dt = revocation_dt.replace(tzinfo=timezone.utc)
            revocation_dt = trunc(revocation_dt)
        else:
            require_ledger_floor(inv, expected_crl_number=expected_crl_number,
                                 expected_ledger_sha256=expected_ledger_sha256)
            require(int(inv["crl_number"]) == vault_crl_number,
                    "Inventory/CRL number mismatch (rollback suspected): "
                    "ledger=%s crl=%s" % (inv["crl_number"], vault_crl_number))
            # REC-2: the previous number must be accredited in the CRL
            # journal before this op advances it (legacy #1 genesis is
            # derived from the signature-checked vault CRL).
            _require_crl_journal_accredited(
                vault, inv, _vault_raw, vault_crl_number, vault_crl_der_sha)
            if entry["state"] == "reserved":
                # B2: a reserved serial whose signature may have exited is
                # revoked (CRL) -- never abandoned-as-never-signed, never reused.
                require(signature_may_have_exited,
                        "Reserved serial: set signature_may_have_exited to "
                        "revoke it, or abandon it with a never_signed "
                        "attestation; refusing ambiguous revocation")
            else:
                require(entry["state"] in ("issued", "installed"),
                        "Serial not revocable")
            revocation_dt = now
        key, _env = _unseal_ca(vault, ca, decrypt_key_path, recipient_pin,
                               password_provider=password_provider)
        try:
            if not resume:
                # Durable intent first: record the exact pre-revoke ledger
                # digest so a later resume can be pinned to this attempt.
                entry["pre_revoke_ledger_sha256"] = ledger_sha256(inv)
                entry["revoke_op_id"] = op_id
                entry["revoke_approval_ref"] = approval_ref
                entry["reason"] = reason_field
                entry["revocation_date"] = revocation_dt.isoformat()
                transition(inv, entry, "revoked", revocation_dt)
                inv["crl_number"] = int(inv["crl_number"]) + 1
                save_inventory(vault, inv)
                fault("revoke-inventory-published")
            revoked = [e for e in inv["entries"] if e["state"] == "revoked"]
            if resume and vault_crl_number == int(inv["crl_number"]):
                # ECDSA signatures are randomized: a CRL already published
                # at this number is the canonical object. Validate its
                # revoked set against the ledger and reuse it verbatim
                # instead of regenerating a second DER for the number.
                existing = x509.load_pem_x509_crl(_vault_raw)
                require(validate_crl(existing, ca, pin=expected_ca_pin,
                                     now=now,
                                     expected_crl_number=inv["crl_number"])
                        == int(inv["crl_number"]),
                        "Existing CRL at this number is invalid")
                want = {}
                for e in revoked:
                    want[int(e["serial"], 16)] = (
                        ReasonFlags.key_compromise
                        if e.get("reason") == "key_compromise"
                        else ReasonFlags.superseded,
                        trunc(datetime.fromisoformat(e["revocation_date"])))
                got = {}
                for rc in existing:
                    when = getattr(rc, "revocation_date_utc", None) \
                        or rc.revocation_date
                    if when.tzinfo is None:
                        when = when.replace(tzinfo=timezone.utc)
                    got[rc.serial_number] = (
                        rc.extensions.get_extension_for_class(
                            x509.CRLReason).value.reason, trunc(when))
                require(got == want,
                        "Existing CRL revoked set differs from the "
                        "ledger; refusing to replace it")
                crl_raw = _vault_raw
                crl_der_sha = vault_crl_der_sha
            else:
                crl = make_crl(key, ca, revoked, inv["crl_number"],
                               now=revocation_dt)
                crl_raw = pem_crl(crl)
                crl_der_sha = hashlib.sha256(
                    crl.public_bytes(serialization.Encoding.DER)).hexdigest()
                require(validate_crl(crl, ca, pin=expected_ca_pin, now=now,
                                     expected_crl_number=inv["crl_number"])
                        == int(inv["crl_number"]),
                        "Generated revoke CRL number mismatch")
            write_atomic(vault / "crl.pem", crl_raw, 0o400)
            fault("revoke-crl-published")
            if out_crl is not None:
                write_atomic(Path(out_crl), crl_raw, 0o400)
                fault("revoke-out-crl-published")
            # REC-2: accredit this publication in the monotonic CRL
            # journal (idempotent on resume; published_at is the recorded
            # revocation instant, fixed by the first attempt).
            _append_crl_journal(vault, inv, "revoke", op_id,
                                int(inv["crl_number"]), crl_der_sha,
                                revocation_dt)
            fault("revoke-crl-journal-published")
            receipt = public_receipt(state="READER_LEAF_REVOKED", op_id=op_id,
                                     approval_ref=approval_ref,
                                     serial=serial_hex(serial), reason=reason_field,
                                     crl_number=inv["crl_number"],
                                     crl_sha256=crl_der_sha,
                                     ca_sha256=fingerprint(ca))
            add_ledger_fields(receipt, inv)
            write_atomic(vault / "receipt-revoke.json",
                         json.dumps(receipt, sort_keys=True).encode() + b"\n", 0o600)
            fault("revoke-receipt-published")
            return receipt
        finally:
            del key


def op_refresh_crl(vault, decrypt_key_path, recipient_pin, op_id, approval_ref,
                   out_crl=None, now=None, *, expected_ca_pin,
                   expected_crl_number, expected_ledger_sha256=None,
                   fault=lambda phase: None, password_provider=None):
    """REC-2: advance the CRL number without revoking any leaf.

    Under the vault lock, publishes exactly the next CRL number carrying
    a revoked set identical to the ledger's current one (hence identical
    to the CRL it replaces): refreshing never revokes a healthy leaf and
    never rotates leaves. Resumable like ``op_revoke``: the refresh intent
    (public CRL PEM for the new number, DER hash, from/to numbers and the
    pre-refresh ledger digest) is fsynced BEFORE the inventory advances,
    so a cut between intent, inventory, vault CRL, journal and receipt
    leaves ordinary ops failing closed on the inventory/CRL mismatch
    while re-running with the same ``op_id``/``approval_ref`` completes
    publication of that same DER object -- never a second DER for the
    same number (ECDSA signatures are randomized, so a published object
    is always reused verbatim). A fresh refresh refuses to advance unless
    the CRL journal accredits the current number (last entry number and
    DER hash match inventory and vault CRL); a completed refresh op_id
    recorded in the journal can never advance the number again. Once
    the journal accredits a refresh intent, that intent is inert
    history even if a later publication advances the number beyond it
    (see ``_refresh_intent_completed``); it is retained, not removed,
    so its recorded resume stays idempotent.
    """
    now = trunc(now or utcnow())
    require_pin(expected_ca_pin)
    require(expected_crl_number is not None
            and int(expected_crl_number) >= 1,
            "expected_crl_number required (CRL floor)")
    require(APPROVAL_RE.match(approval_ref or ""), "approval_ref")
    require(OP_RE.match(op_id or ""), "op_id")
    vault = Path(vault)
    ca = load_ca(vault)
    require(fingerprint(ca) == str(expected_ca_pin).lower(),
            "CA pin mismatch (expected_ca_pin)")
    with vault_lock(vault):
        inv = _parse_inventory(vault)
        require(inv and inv["ca_sha256"] == fingerprint(ca),
                "Inventory/CA mismatch")
        require(inv["ca_sha256"] == str(expected_ca_pin).lower(),
                "CA pin mismatch with inventory")
        validate_issuer(ca, pin=expected_ca_pin, now=now)
        vault_raw, vault_number, vault_sha = _vault_crl_info(vault, ca)
        intent = _load_refresh_journal(vault)
        resume = False
        if intent is not None:
            require(int(intent["generation"]) == int(inv["generation"])
                    and intent["ca_sha256"] == inv["ca_sha256"],
                    "Refresh journal does not belong to this vault/CA")
            if intent["op_id"] == op_id:
                require(intent["approval_ref"] == approval_ref,
                        "Refresh resume approval mismatch with the "
                        "recorded first attempt")
                resume = True
            else:
                # A different op may only start once the recorded refresh
                # is fully completed, by the same criterion load_inventory
                # uses (_refresh_intent_completed): the journal accredits
                # the intent's number, the inventory is at or past it, and
                # the journal tail binds the current inventory+vault CRL.
                # A later publication (e.g. a revoke) advancing the number
                # past the intent therefore does not resurrect it as
                # pending; an incomplete intent blocks every other op.
                journal_doc = load_crl_journal(vault, inv=inv)
                completed = _refresh_intent_completed(
                    inv, intent, journal_doc, vault_number, vault_sha)
                require(completed,
                        "Pending CRL refresh belongs to a different op_id; "
                        "resume it with its recorded op_id")
        if not resume:
            require_ledger_floor(inv, expected_crl_number=expected_crl_number,
                                 expected_ledger_sha256=expected_ledger_sha256)
            require(int(inv["crl_number"]) == int(vault_number),
                    "Inventory/CRL number mismatch (rollback suspected): "
                    "ledger=%s crl=%s" % (inv["crl_number"], vault_number))
            journal_doc = _require_crl_journal_accredited(
                vault, inv, vault_raw, vault_number, vault_sha)
            require(not any(e["op_id"] == op_id
                            for e in journal_doc["entries"]),
                    "Refresh op_id already completed a CRL publication; "
                    "refusing to advance the number again under it")
            current_obj = x509.load_pem_x509_crl(vault_raw)
            _require_crl_matches_ledger(current_obj, inv)
            key, _env = _unseal_ca(vault, ca, decrypt_key_path,
                                   recipient_pin,
                                   password_provider=password_provider)
            try:
                to_number = int(inv["crl_number"]) + 1
                revoked = [e for e in inv["entries"]
                           if e["state"] == "revoked"]
                crl_obj = make_crl(key, ca, revoked, to_number, now=now)
                crl_raw_new = pem_crl(crl_obj)
                der_sha = hashlib.sha256(
                    crl_obj.public_bytes(
                        serialization.Encoding.DER)).hexdigest()
                require(validate_crl(crl_obj, ca, pin=expected_ca_pin,
                                     now=now, expected_crl_number=to_number)
                        == to_number, "Generated refresh CRL number mismatch")
                _require_crl_matches_ledger(crl_obj, inv)
            finally:
                del key
            intent = {"schema": CRL_REFRESH_JOURNAL_SCHEMA, "op_id": op_id,
                      "approval_ref": approval_ref,
                      "generation": int(inv["generation"]),
                      "ca_sha256": inv["ca_sha256"],
                      "from_number": int(inv["crl_number"]),
                      "to_number": to_number,
                      "crl_pem": crl_raw_new.decode(),
                      "crl_sha256": der_sha,
                      "pre_refresh_ledger_sha256": ledger_sha256(inv),
                      "refresh_at_utc": iso_z(now)}
            _save_refresh_journal(vault, intent)
            fault("refresh-journal-published")
            inv["crl_number"] = to_number
            save_inventory(vault, inv)
            fault("refresh-inventory-published")
        else:
            require(int(inv["crl_number"]) >= int(expected_crl_number),
                    "Ledger CRL number below pinned floor")
            if expected_ledger_sha256 is not None:
                require(PIN_RE.match(str(expected_ledger_sha256))
                        and intent["pre_refresh_ledger_sha256"]
                        == str(expected_ledger_sha256).lower(),
                        "Refresh resume ledger digest mismatch with "
                        "recorded pre-refresh ledger")
            intent_obj = x509.load_pem_x509_crl(
                intent["crl_pem"].encode())
            require(validate_crl(intent_obj, ca, pin=expected_ca_pin,
                                 now=now,
                                 expected_crl_number=int(intent["to_number"]))
                    == int(intent["to_number"]),
                    "Recorded refresh CRL is invalid on resume")
            _require_crl_matches_ledger(intent_obj, inv)
            # Accredit the from-number in the journal (genesis only when
            # the vault CRL still is #1 and no journal exists yet).
            journal_doc = load_crl_journal(vault, inv=inv)
            if journal_doc is None:
                require(int(vault_number) == 1
                        and int(intent["from_number"]) == 1,
                        "CRL journal missing: previous CRL publication "
                        "not accredited")
                journal_doc = _genesis_crl_journal(
                    vault, inv, vault_raw, vault_sha)
            by_number = {int(e["crl_number"]): e
                         for e in journal_doc["entries"]}
            require(int(intent["from_number"]) in by_number,
                    "CRL journal does not accredit the from-number")
            if int(intent["to_number"]) in by_number:
                recorded = by_number[int(intent["to_number"])]
                require(recorded["kind"] == "refresh"
                        and recorded["op_id"] == op_id
                        and recorded["crl_sha256"] == intent["crl_sha256"],
                        "CRL journal already holds a different publication "
                        "for the refresh number")
            require(max(by_number) <= int(intent["to_number"]),
                    "CRL journal runs ahead of the refresh intent")
            if int(inv["crl_number"]) == int(intent["from_number"]):
                inv["crl_number"] = int(intent["to_number"])
                save_inventory(vault, inv)
                fault("refresh-inventory-published")
            else:
                require(int(inv["crl_number"]) == int(intent["to_number"]),
                        "Inventory/CRL number mismatch on refresh resume: "
                        "ledger=%s intent=%s"
                        % (inv["crl_number"], intent["to_number"]))
        # Common completion: publish the intent DER verbatim, append the
        # journal entry idempotently, then the deterministic receipt.
        to_number = int(intent["to_number"])
        intent_raw = intent["crl_pem"].encode()
        current_raw = read_bounded(vault / "crl.pem")
        current_obj = x509.load_pem_x509_crl(current_raw)
        current_number = crl_number_of(current_obj)
        if int(current_number) == to_number:
            require(current_raw == intent_raw,
                    "Vault CRL at the refresh number is a different DER "
                    "object; refusing to replace it")
        else:
            require(int(current_number) == int(intent["from_number"]),
                    "Vault CRL number mismatch on refresh publication")
            write_atomic(vault / "crl.pem", intent_raw, 0o400)
            fault("refresh-crl-published")
        if out_crl is not None:
            write_atomic(Path(out_crl), intent_raw, 0o400)
            fault("refresh-out-crl-published")
        _append_crl_journal(vault, inv, "refresh", op_id, to_number,
                            intent["crl_sha256"],
                            _parse_journal_ts(intent["refresh_at_utc"]))
        fault("refresh-crl-journal-published")
        final_obj = x509.load_pem_x509_crl(intent_raw)
        _last, nxt = crl_validity(final_obj)
        receipt = public_receipt(
            state="READER_CRL_REFRESHED", op_id=op_id,
            approval_ref=approval_ref, generation=int(inv["generation"]),
            ca_fingerprint=str(expected_ca_pin).lower(),
            ca_sha256=str(expected_ca_pin).lower(),
            previous_crl_number=int(intent["from_number"]),
            crl_number=to_number, crl_sha256=intent["crl_sha256"],
            next_update_utc=iso_z(nxt),
            revoked_serials_count=len(_revoked_map_from_ledger(inv)))
        add_ledger_fields(receipt, inv)
        write_atomic(vault / CRL_REFRESH_RECEIPT_NAME,
                     json.dumps(receipt, sort_keys=True).encode() + b"\n",
                     0o600)
        fault("refresh-receipt-published")
        return receipt


def _load_install_receipt(install_receipt):
    """Accept a receipt dict or a path to its JSON (host installer output)."""
    if isinstance(install_receipt, (str, Path)) and os.path.lexists(
            install_receipt):
        doc = json.loads(read_bounded(Path(install_receipt)).decode())
    else:
        doc = install_receipt
    require(isinstance(doc, dict), "Install receipt required")
    # Canonical in-tree leaf receipt, or the publish_generation return value.
    if doc.get("schema") == "bakata-reader-pki-leaf-receipt-v1":
        out = dict(doc)
    elif doc.get("state") == "READER_GENERATION_PUBLISHED":
        out = {"schema": "bakata-reader-pki-leaf-receipt-v1",
               "op_id": doc.get("op_id"), "dest": doc.get("dest"),
               "leaf_sha256": doc.get("leaf_sha256"),
               "leaf_serial": doc.get("leaf_serial"),
               "leaf_spki_sha256": doc.get("leaf_spki_sha256"),
               "ca_sha256": doc.get("ca_sha256"),
               "crl_number": doc.get("crl_number")}
        nested = doc.get("install_receipt")
        if isinstance(nested, dict):
            out.update({k: nested.get(k, v) for k, v in out.items()
                        if nested.get(k) is not None})
    else:
        out = dict(doc)
    return out


def mark_installed(vault, install_receipt, now=None, *,
                   expected_ca_pin, expected_dest=None,
                   expected_install_op_id=None):
    """Ledger transition issued->installed from the host install receipt (B2b).

    install_receipt is the public installer receipt (in-tree
    leaf-receipt.json or the publish_generation output): leaf fingerprint,
    serial, SPKI fingerprint, CA pin, CRL number, destination and op_id.
    All must match the ledger entry and the pinned CA/destination.
    Idempotent when the entry is already installed with the identical
    receipt (dest+op+leaf fingerprint); a differing receipt is a conflict.
    The pre-B2 positional form (op_id, serial) is refused: without the
    receipt there is nothing trustworthy to validate.
    """
    now = trunc(now or utcnow())
    require_pin(expected_ca_pin)
    receipt = _load_install_receipt(install_receipt)
    require(receipt.get("schema") == "bakata-reader-pki-leaf-receipt-v1",
            "Install receipt schema required")
    require(OP_RE.match(receipt.get("op_id") or ""), "Install receipt op_id")
    if expected_install_op_id is not None:
        require(OP_RE.match(expected_install_op_id)
                and receipt["op_id"] == expected_install_op_id,
                "Install receipt op_id mismatch with expected op_id")
    require(receipt.get("leaf_sha256") and PIN_RE.match(
        str(receipt["leaf_sha256"])), "Install receipt leaf_sha256")
    require(receipt.get("leaf_serial"), "Install receipt leaf_serial")
    require(receipt.get("dest"), "Install receipt dest required")
    require(receipt.get("ca_sha256") == str(expected_ca_pin).lower(),
            "Install receipt CA pin mismatch")
    want_dest = str(expected_dest) if expected_dest is not None else str(
        READER_DEST)
    require(str(receipt["dest"]) == want_dest,
            "Install receipt dest mismatch with expected destination")
    vault = Path(vault)
    with vault_lock(vault):
        inv = load_inventory(vault)
        require(inv and inv["ca_sha256"] == str(expected_ca_pin).lower(),
                "Inventory/CA pin mismatch")
        entry = find_entry(inv, str(receipt["leaf_serial"]).lower())
        require(entry is not None, "Install receipt serial not in inventory")
        require(entry.get("leaf_sha256") == str(
            receipt["leaf_sha256"]).lower(),
            "Install receipt leaf fingerprint mismatch with issued entry")
        if receipt.get("leaf_spki_sha256") and entry.get(
                "leaf_spki_sha256"):
            require(entry["leaf_spki_sha256"]
                    == str(receipt["leaf_spki_sha256"]).lower(),
                    "Install receipt SPKI mismatch")
        stored = {"dest": entry.get("installed_dest"),
                  "op_id": entry.get("install_op_id"),
                  "leaf_sha256": entry.get("leaf_sha256")}
        incoming = {"dest": str(receipt["dest"]),
                    "op_id": receipt["op_id"],
                    "leaf_sha256": str(receipt["leaf_sha256"]).lower()}
        if entry["state"] == "installed":
            require(stored == incoming,
                    "Already installed with a different receipt (conflict)")
            return add_ledger_fields(public_receipt(
                state="READER_LEAF_ALREADY_INSTALLED", op_id=receipt["op_id"],
                serial=entry["serial"], dest=incoming["dest"],
                leaf_sha256=incoming["leaf_sha256"], idempotent=True), inv)
        require(entry["state"] == "issued",
                "Installed transition requires issued state (state=%s)"
                % entry["state"])
        entry["installed_dest"] = incoming["dest"]
        entry["install_op_id"] = incoming["op_id"]
        entry["install_leaf_sha256"] = incoming["leaf_sha256"]
        entry["install_crl_number"] = receipt.get("crl_number")
        entry["installed_at"] = now.isoformat()
        transition(inv, entry, "installed", now)
        save_inventory(vault, inv)
        return add_ledger_fields(public_receipt(
            state="READER_LEAF_MARKED_INSTALLED",
            op_id=receipt["op_id"], serial=entry["serial"],
            dest=incoming["dest"],
            leaf_sha256=incoming["leaf_sha256"], idempotent=False), inv)


op_mark_installed = mark_installed


def op_restore_check(vault, envelope_path, decrypt_key_path, recipient_pin,
                     now=None, *, expected_ca_pin, expected_crl_number,
                     expected_ledger_sha256=None, crl_path=None,
                     password_provider=None):
    """Restore probe bound to pin, generation, init op, CA and CRL floor.

    SubQ-B1/B4 + hardening: the envelope must belong to this generation
    and init operation (generation/op/CA in the AAD), the CA pin and CRL
    floor are mandatory, and an optional pinned ledger digest binds the
    exact inventory. A capsule from another generation/operation or a
    rolled-back ledger is rejected before any key material is used.
    """
    require_pin(expected_ca_pin)
    require(expected_crl_number is not None
            and int(expected_crl_number) >= 1,
            "expected_crl_number required (CRL floor)")
    now = trunc(now or utcnow())
    vault = Path(vault)
    ca = load_ca(vault)
    require(fingerprint(ca) == str(expected_ca_pin).lower(),
            "CA pin mismatch (expected_ca_pin)")
    inv = load_inventory(vault)
    require(inv and inv["ca_sha256"] == str(expected_ca_pin).lower(),
            "Inventory/CA pin mismatch")
    require_ledger_floor(inv, expected_crl_number=expected_crl_number,
                         expected_ledger_sha256=expected_ledger_sha256)
    env = read_envelope(Path(envelope_path))
    require(env.get("generation") == inv["generation"]
            and env.get("op_id") == inv.get("init_op_id")
            and env.get("ca_sha256") == inv["ca_sha256"],
            "Envelope generation/op/CA mismatch with ledger")
    priv = load_recipient_priv(Path(decrypt_key_path), recipient_pin,
                               password_provider=password_provider)
    plain = open_vault(env, priv, purpose="reader-ca", environment=ENV,
                       generation=inv["generation"],
                       op_id=inv["init_op_id"],
                       ca_sha256=inv["ca_sha256"],
                       recipient_pin=recipient_pin)
    try:
        key = serialization.load_pem_private_key(plain, password=None)
    finally:
        buf = bytearray(plain)
        for i in range(len(buf)):
            buf[i] = 0
        del buf, plain
    require(spki_der(key.public_key()) == spki_der(ca.public_key()),
            "Restored key does not match CA")
    validate_issuer(ca, pin=expected_ca_pin, now=now)
    # CORTE-2: the CRL is part of the restore evidence, not an assumption.
    # The vault CRL must be the canonical object for the inventoried
    # number, and a separately supplied CRL copy must correspond to it
    # DER-for-DER (restoring from copy 2 does not prove a stray CRL file).
    vault_crl_raw, vault_crl_number, vault_crl_der_sha = _vault_crl_info(vault, ca)
    require(vault_crl_number == int(inv["crl_number"]),
            "Vault CRL number mismatch on restore-check")
    require(validate_crl(x509.load_pem_x509_crl(vault_crl_raw), ca,
                         pin=expected_ca_pin, now=now,
                         expected_crl_number=int(inv["crl_number"]))
            == int(inv["crl_number"]), "Vault CRL invalid on restore-check")
    if crl_path is not None:
        separate = x509.load_pem_x509_crl(read_bounded(Path(crl_path)))
        separate_number = validate_crl(
            separate, ca, pin=expected_ca_pin, now=now,
            expected_crl_number=int(inv["crl_number"]))
        separate_der_sha = hashlib.sha256(
            separate.public_bytes(serialization.Encoding.DER)).hexdigest()
        require(separate_number == int(inv["crl_number"])
                and separate_der_sha == vault_crl_der_sha,
                "Separate CRL does not correspond to the vault CRL")
    receipt = public_receipt(state="READER_VAULT_RESTORE_OK",
                             ca_sha256=fingerprint(ca),
                             recipient_spki_sha256=spki_sha256(priv.public_key()),
                             generation=inv["generation"],
                             envelope_op_id=env["op_id"],
                             crl_sha256=vault_crl_der_sha)
    return add_ledger_fields(receipt, inv)


def op_verify(vault=None, ca_pem=None, leaf_pem=None, key_pem_path=None,
              crl_pem=None, now=None, *, pin, expected_crl_number,
              expected_ledger_sha256=None):
    """Pinned verification (B4): pin and CRL floor are both mandatory.

    CRL semantics: the expected number is a monotonic floor -- the CRL read
    (or, for a vault-only check, the inventory CRL number) must be >= the
    pinned floor. Verifying a leaf without a CRL is refused outright.

    Honest output fields (adjustment 5): ``crl_number`` is reported only
    when a CRL was actually read (leaf/CRL paths) or from the vault
    inventory actually loaded; ``ledger_sha256`` is reported only for a
    vault ledger actually loaded. A bare ``--ca`` verify without a CRL
    therefore omits both fields instead of echoing the pinned floor or a
    synthesized digest as if they had been read.
    """
    require_pin(pin)
    require(expected_crl_number is not None
            and int(expected_crl_number) >= 1,
            "expected_crl_number required (CRL floor)")
    now = trunc(now or utcnow())
    inv = None
    if vault is not None:
        ca = load_ca(Path(vault))
        inv = load_inventory(Path(vault))
        require(inv and inv["ca_sha256"] == str(pin).lower(),
                "Vault CA pin mismatch")
        require(int(inv["crl_number"]) >= int(expected_crl_number),
                "Inventory CRL number below pinned floor")
        require_ledger_floor(inv, expected_ledger_sha256=(
            expected_ledger_sha256))
    else:
        require(expected_ledger_sha256 is None,
                "Pinned ledger digest requires a vault ledger")
        ca = x509.load_pem_x509_certificate(read_bounded(Path(ca_pem)))
    info = validate_issuer(ca, pin=pin, now=now)
    if leaf_pem is not None:
        require(crl_pem is not None,
                "CRL required to verify a leaf (expected_crl_number pinned)")
        leaf = x509.load_pem_x509_certificate(read_bounded(Path(leaf_pem)))
        crl = x509.load_pem_x509_crl(read_bounded(Path(crl_pem)))
        info = validate_leaf(leaf, ca, now=now, crl=crl, pin=pin,
                             expected_crl_number=expected_crl_number,
                             require_crl=True)
    elif crl_pem is not None:
        crl = x509.load_pem_x509_crl(read_bounded(Path(crl_pem)))
        info["crl_number"] = validate_crl(
            crl, ca, pin=pin, now=now,
            expected_crl_number=expected_crl_number)
    if key_pem_path is not None:
        require(leaf_pem is not None, "Pair check needs leaf")
        key = serialization.load_pem_private_key(
            read_bounded(Path(key_pem_path)), password=None)
        require(spki_der(key.public_key()) == spki_der(leaf.public_key()),
                "Key pair mismatch")
        info["pair_ok"] = True
    out = public_receipt(state="READER_PKI_VERIFY_OK", **info)
    if inv is not None:
        # Real ledger fields, read from the loaded inventory.
        add_ledger_fields(out, inv)
    # No vault: never synthesize crl_number/ledger_sha256. A crl_number
    # already present in `out` came from an actually-read CRL (leaf or
    # CRL-only path above); a CA-only check carries neither field.
    return out


def op_plan(vault, now=None):
    now = trunc(now or utcnow())
    vault = Path(vault)
    doc = load_init_journal(vault) if os.path.lexists(
        init_journal_path(vault)) else None
    init_phase = None
    if doc:
        done = [s for s in INIT_STEPS if s in doc.get("completed", {})]
        init_phase = done[-1] if done else "ca-generated"
    if not os.path.lexists(inventory_path(vault)):
        out = public_receipt(state="READER_VAULT_PLAN", vault_initialized=False,
                             next_action="init-ca")
        if doc:
            out.update({"init_op_id": doc["op_id"], "init_phase": init_phase,
                        "init_complete": init_phase == "receipt-published",
                        "next_action": ("verify" if init_phase
                                        == "receipt-published" else "init-ca")})
        return out
    inv = load_inventory(vault)
    ca = load_ca(vault)
    info = validate_issuer(ca, pin=inv["ca_sha256"], now=now)
    live = [e for e in inv["entries"] if e["state"] in ("issued", "installed")]
    by_state = {}
    for e in inv["entries"]:
        by_state[e["state"]] = by_state.get(e["state"], 0) + 1
    return add_ledger_fields(
        public_receipt(state="READER_VAULT_PLAN", vault_initialized=True,
                       generation=inv["generation"],
                       entries=len(inv["entries"]), live_leaves=len(live),
                       reservations_by_state=by_state,
                       init_phase=init_phase,
                       **info), inv)


def op_check_expiry(vault, now=None, warn_days=30):
    """Read-only REC-4 expiry report over sealed public metadata.

    Reads only the inventory and the public CA/CRL certificates: it
    never unseals the CA envelope and never opens a private key, so the
    daily local agenda needs no unlock and no network. The CRL row is
    always present (with crl_number/next_update_utc), even when no CRL
    alert fires; a CRL without a future nextUpdate (or a missing CRL
    file, whose ledger number is still in the inventory) reports as
    expired instead of masking the check. All pre-REC-4 fields keep
    their names/meaning; ``identities``/``alert_exit_recommended``/
    ``checked_at_utc``/CRL summary fields are additive. CLI exit
    semantics for this command: 0 = completed, nothing actionable;
    1 = completed with an actionable alert (bucket expired or at/below
    D-30; the JSON report is still printed); 2 = rejected. ``warn_days``
    is a legacy widening window on top of the REC-4 constants (see
    ``finalize_expiry_identities``).
    """
    now = trunc(now or utcnow())
    vault = Path(vault)
    inv = load_inventory(vault)
    require(inv, "Vault not initialized")
    ca = load_ca(vault)
    _, ca_end = validity(ca)
    ca_fp = fingerprint(ca)
    generation = inv["generation"]
    identities = [expiry_identity(
        "ca", generation=generation, serial=None,
        ca_fingerprint=ca_fp, expires_at=ca_end, now=now)]
    for e in inv["entries"]:
        if e["state"] in ("issued", "installed") and e.get("not_after"):
            end = datetime.fromisoformat(
                str(e["not_after"]).replace("Z", "+00:00"))
            identities.append(expiry_identity(
                "leaf", generation=generation, serial=e.get("serial"),
                ca_fingerprint=ca_fp, expires_at=_aware_utc(end), now=now,
                extra={"op_id": e.get("op_id")}))
    crl_number = int(inv["crl_number"])
    crl_next = None
    crl_path = vault / "crl.pem"
    if os.path.lexists(crl_path):
        crl = x509.load_pem_x509_crl(read_bounded(crl_path))
        number = crl_number_of(crl)
        if number is not None:
            crl_number = number
        crl_next = crl_next_update(crl)
    identities.append(expiry_identity(
        "crl", generation=generation, serial=None,
        ca_fingerprint=ca_fp, expires_at=crl_next, now=now,
        crl_number=crl_number))
    identities, alerts, recommended = finalize_expiry_identities(
        identities, now, warn_days=warn_days)
    return add_ledger_fields(
        public_receipt(state="READER_EXPIRY_CHECK", alerts=alerts,
                       alert_count=len(alerts),
                       alert_exit_recommended=recommended,
                       identities=identities,
                       checked_at_utc=iso_z(now),
                       ca_sha256=ca_fp,
                       ca_days_remaining=(ca_end - now).days,
                       crl_next_update_utc=iso_z(crl_next),
                       crl_days_remaining=(
                           (crl_next - now).days
                           if crl_next is not None else None)), inv)


def op_station_preflight(vault=None, now=None):
    """Read-only offline-station preflight (CORTE-2); writes nothing.

    Reports the interpreter, ``cryptography`` and OpenSSL provenance the
    operator must accredit before disconnecting the station, plus UTC
    clock awareness and (when a vault is named) its private-directory
    mode. It opens no vault, unlocks no key and makes no network call;
    wheel/ABI correspondence for the live host is still accreditated by
    the pinned CI/provisioning lock, not by this probe.
    """
    import importlib.metadata
    import platform
    import shutil
    import subprocess
    import sys
    now = trunc(now or utcnow())
    try:
        crypto_version = importlib.metadata.version("cryptography")
    except importlib.metadata.PackageNotFoundError:
        crypto_version = None
    openssl_path = shutil.which("openssl")
    openssl_version = None
    if openssl_path:
        try:
            result = subprocess.run([openssl_path, "version"],
                                    capture_output=True, text=True, timeout=5)
            openssl_version = result.stdout.strip() or None
        except (OSError, subprocess.SubprocessError):
            openssl_version = None
    vault_private = None
    if vault is not None:
        vault_private = False
        if os.path.isdir(vault) and not os.path.islink(vault):
            vault_private = True
            if os.name == "posix":
                vault_private = stat.S_IMODE(os.lstat(vault).st_mode) == 0o700
    ok = bool(sys.version_info >= (3, 11) and crypto_version
              and openssl_path and openssl_version
              and vault_private is not False)
    return public_receipt(
        state="READER_STATION_PREFLIGHT", ok=ok,
        python_version=platform.python_version(),
        python_implementation=platform.python_implementation(),
        platform=platform.platform(), filesystem=os.name,
        cryptography_version=crypto_version,
        openssl_path=openssl_path, openssl_version=openssl_version,
        utc_now=now.isoformat(), vault=str(vault) if vault else None,
        vault_private_0700=vault_private)


def crl_receipt(crl, ca, pin):
    return {"crl_number": validate_crl(crl, ca, pin=pin)}


# ----------------------------- CLI -----------------------------

def build_parser():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp, mutating=False):
        sp.add_argument("--approval-ref", required=mutating)
        sp.add_argument("--op-id")

    sp = sub.add_parser("plan"); sp.add_argument("--vault", type=Path, required=True); common(sp)
    sp = sub.add_parser("verify")
    sp.add_argument("--vault", type=Path); sp.add_argument("--ca", type=Path)
    sp.add_argument("--leaf", type=Path); sp.add_argument("--key", type=Path)
    sp.add_argument("--crl", type=Path)
    sp.add_argument("--pin", "--expected-ca-pin", dest="pin", required=True)
    sp.add_argument("--expected-crl-number", type=int, required=True)
    sp.add_argument("--expected-ledger-sha256"); common(sp)
    sp = sub.add_parser("check-expiry")
    sp.add_argument("--vault", type=Path, required=True)
    sp.add_argument("--warn-days", type=int, default=30)
    sp.add_argument("--now", type=parse_now_arg, default=None,
                    help="read-only injected clock (ISO-8601 with offset, "
                         "e.g. 2027-01-01T00:00:00Z); default is real UTC "
                         "now. Actionable alerts exit 1, clean checks 0")
    common(sp)
    sp = sub.add_parser("init-ca")
    sp.add_argument("--vault", type=Path, required=True)
    sp.add_argument("--recipient", type=Path, required=True)
    sp.add_argument("--recipient-pin", required=True)
    sp.add_argument("--generation", type=int, default=1)
    sp.add_argument("--copy2", type=Path); common(sp, True); sp.set_defaults(op_required=True)
    for cmd in ("issue", "rotate"):
        sp = sub.add_parser(cmd)
        sp.add_argument("--vault", type=Path, required=True)
        sp.add_argument("--csr", type=Path, required=True)
        sp.add_argument("--out", type=Path, required=True)
        sp.add_argument("--decrypt-key", type=Path, required=True)
        sp.add_argument("--recipient-pin", required=True)
        sp.add_argument("--expected-ca-pin", required=True)
        sp.add_argument("--expected-crl-number", type=int, required=True,
                        help="mandatory CRL floor pinned by the operator "
                             "(the vault CRL is >=1 after init-ca; issuing "
                             "without this floor is refused)")
        sp.add_argument("--expected-ledger-sha256"); common(sp, True)
    sp = sub.add_parser("revoke")
    sp.add_argument("--vault", type=Path, required=True)
    sp.add_argument("--serial", required=True)
    sp.add_argument("--reason", default="superseded",
                    choices=("key_compromise", "superseded"))
    sp.add_argument("--decrypt-key", type=Path, required=True)
    sp.add_argument("--recipient-pin", required=True)
    sp.add_argument("--expected-ca-pin", required=True)
    sp.add_argument("--expected-crl-number", type=int, required=True)
    sp.add_argument("--expected-ledger-sha256")
    sp.add_argument("--signature-may-have-exited", action="store_true")
    sp.add_argument("--out-crl", type=Path); common(sp, True)
    sp = sub.add_parser("refresh-crl")
    sp.add_argument("--vault", type=Path, required=True)
    sp.add_argument("--decrypt-key", type=Path, required=True)
    sp.add_argument("--recipient-pin", required=True)
    sp.add_argument("--expected-ca-pin", required=True)
    sp.add_argument("--expected-crl-number", type=int, required=True,
                    help="mandatory CRL floor pinned by the operator "
                         "(no greater than the current inventoried CRL "
                         "number; refresh publishes exactly that number+1)")
    sp.add_argument("--expected-ledger-sha256")
    sp.add_argument("--out-crl", type=Path); common(sp, True)
    sp = sub.add_parser("list-reservations")
    sp.add_argument("--vault", type=Path, required=True)
    sp.add_argument("--state", choices=STATES); common(sp)
    sp = sub.add_parser("abandon-reserved")
    sp.add_argument("--vault", type=Path, required=True)
    sp.add_argument("--serial", required=True)
    sp.add_argument("--reason", required=True)
    sp.add_argument("--signer-attestation", required=True,
                    choices=("never_signed", "signature_may_have_exited"))
    sp.add_argument("--expected-ca-pin", required=True); common(sp, True)
    sp = sub.add_parser("mark-installed")
    sp.add_argument("--vault", type=Path, required=True)
    sp.add_argument("--install-receipt", type=Path, required=True)
    sp.add_argument("--expected-ca-pin", required=True)
    sp.add_argument("--expected-dest", default=str(READER_DEST)); common(sp, True)
    sp = sub.add_parser("restore-check")
    sp.add_argument("--vault", type=Path, required=True)
    sp.add_argument("--envelope", type=Path, required=True)
    sp.add_argument("--decrypt-key", type=Path, required=True)
    sp.add_argument("--recipient-pin", required=True)
    sp.add_argument("--expected-ca-pin", required=True)
    sp.add_argument("--expected-crl-number", type=int, required=True)
    sp.add_argument("--expected-ledger-sha256")
    sp.add_argument("--crl", type=Path,
                    help="separate CRL copy to correspond against the vault CRL"); common(sp)
    sp = sub.add_parser("station-preflight")
    sp.add_argument("--vault", type=Path); common(sp)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "plan":
            out = op_plan(args.vault)
        elif args.cmd == "verify":
            require(args.vault or args.ca, "--vault or --ca required")
            require(bool(args.vault) != bool(args.ca), "Give exactly one of --vault/--ca")
            out = op_verify(vault=args.vault, ca_pem=args.ca, leaf_pem=args.leaf,
                            key_pem_path=args.key, crl_pem=args.crl, pin=args.pin,
                            expected_crl_number=args.expected_crl_number,
                            expected_ledger_sha256=args.expected_ledger_sha256)
        elif args.cmd == "check-expiry":
            out = op_check_expiry(args.vault, now=args.now,
                                  warn_days=args.warn_days)
        elif args.cmd == "init-ca":
            require(args.op_id, "--op-id required")
            out = op_init_ca(args.vault, args.recipient, args.recipient_pin,
                             args.generation, args.op_id, args.approval_ref,
                             copy2=args.copy2)
        elif args.cmd in ("issue", "rotate"):
            require(args.op_id, "--op-id required")
            out = op_issue(args.vault, args.csr, args.out, args.decrypt_key,
                           args.recipient_pin, args.op_id, args.approval_ref,
                           mode=args.cmd,
                           expected_ca_pin=args.expected_ca_pin,
                           expected_crl_number=args.expected_crl_number,
                           expected_ledger_sha256=args.expected_ledger_sha256,
                           password_provider=_interactive_passphrase)
        elif args.cmd == "revoke":
            require(args.op_id, "--op-id required")
            out = op_revoke(args.vault, args.serial, args.reason, args.decrypt_key,
                            args.recipient_pin, args.op_id, args.approval_ref,
                            out_crl=args.out_crl,
                            expected_ca_pin=args.expected_ca_pin,
                            expected_crl_number=args.expected_crl_number,
                            expected_ledger_sha256=args.expected_ledger_sha256,
                            signature_may_have_exited=(
                                args.signature_may_have_exited),
                            password_provider=_interactive_passphrase)
        elif args.cmd == "refresh-crl":
            require(args.op_id, "--op-id required")
            out = op_refresh_crl(args.vault, args.decrypt_key,
                                 args.recipient_pin, args.op_id,
                                 args.approval_ref, out_crl=args.out_crl,
                                 expected_ca_pin=args.expected_ca_pin,
                                 expected_crl_number=args.expected_crl_number,
                                 expected_ledger_sha256=args.expected_ledger_sha256,
                                 password_provider=_interactive_passphrase)
        elif args.cmd == "list-reservations":
            out = list_reservations(args.vault, state=args.state)
        elif args.cmd == "abandon-reserved":
            require(args.op_id, "--op-id required")
            out = abandon_reserved_serial(
                args.vault, args.serial, args.reason, args.signer_attestation,
                args.approval_ref, args.op_id,
                expected_ca_pin=args.expected_ca_pin)
        elif args.cmd == "mark-installed":
            require(args.op_id, "--op-id required (must match install receipt)")
            out = mark_installed(
                args.vault, args.install_receipt,
                expected_ca_pin=args.expected_ca_pin,
                expected_dest=args.expected_dest,
                expected_install_op_id=args.op_id)
        elif args.cmd == "restore-check":
            out = op_restore_check(
                args.vault, args.envelope, args.decrypt_key,
                args.recipient_pin,
                expected_ca_pin=args.expected_ca_pin,
                expected_crl_number=args.expected_crl_number,
                expected_ledger_sha256=args.expected_ledger_sha256,
                crl_path=args.crl,
                password_provider=_interactive_passphrase)
        elif args.cmd == "station-preflight":
            out = op_station_preflight(args.vault)
        else:  # pragma: no cover
            raise ValueError("unknown command")
    except ValueError as e:
        print(json.dumps({"state": "READER_PKI_REJECTED", "error": str(e)},
                         sort_keys=True))
        return 2
    except OSError:
        print(json.dumps({"state": "READER_PKI_REJECTED",
                          "error": "operation failed (os error)"},
                         sort_keys=True))
        return 2
    print(json.dumps(out, sort_keys=True))
    if args.cmd == "station-preflight" and not out.get("ok"):
        return 2
    if args.cmd == "check-expiry" and out.get("alert_exit_recommended"):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
