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
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding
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
    """Ancestors that exist must be real dirs without group/other write."""
    p = Path(path).absolute()
    for anc in [p, *p.parents]:
        if os.path.lexists(anc):
            refuse_symlink(anc)
            st = os.lstat(anc)
            require(stat.S_ISDIR(st.st_mode), "Material ancestor is not a directory")
            if os.name == "posix":
                require(not st.st_mode & 0o022, "Material ancestor group/other writable")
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
        raw = s.read(limit + 1)
        require(len(raw) <= limit, "Oversized material file")
        return raw


@contextmanager
def vault_lock(vault):
    vault = Path(vault)
    ensure_private_dir(vault)
    lockpath = vault / ".lock"
    fd = os.open(lockpath, os.O_RDWR | os.O_CREAT, 0o600)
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


def load_inventory(vault):
    p = inventory_path(vault)
    if not os.path.lexists(p):
        return None
    inv = json.loads(read_bounded(p).decode())
    require(inv.get("schema") == INVENTORY_SCHEMA, "Inventory schema")
    require(set(inv) == {"schema", "environment", "generation", "ca_sha256",
                         "crl_number", "entries", "init_op_id"}, "Inventory fields")
    return inv


def save_inventory(vault, inv):
    write_atomic(inventory_path(vault),
                 json.dumps(inv, sort_keys=True, indent=1).encode() + b"\n", 0o600)


def new_inventory(ca_cert, generation):
    return {"schema": INVENTORY_SCHEMA, "environment": ENV,
            "generation": int(generation), "ca_sha256": fingerprint(ca_cert),
            "crl_number": 1, "entries": [], "init_op_id": None}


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


def validate_issuer(ca_cert, pin=None, now=None):
    """Exact CA contract; returns public receipt fields."""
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
    if pin is not None:
        require(PIN_RE.match(pin), "CA pin format")
        require(fingerprint(ca_cert) == pin.lower(), "CA pin mismatch")
    # Self-signature.
    ca_cert.public_key().verify(ca_cert.signature, ca_cert.tbs_certificate_bytes,
                                ec.ECDSA(ca_cert.signature_hash_algorithm))
    return {"ca_sha256": fingerprint(ca_cert), "ca_subject": cn,
            "ca_not_before": start.isoformat(), "ca_not_after": end.isoformat()}


def validate_leaf(leaf, ca_cert, now=None, crl=None, pin=None):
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
    if crl is not None:
        crl_number = validate_crl(crl, ca_cert, now=now)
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


def validate_crl(crl, ca_cert, now=None):
    now = trunc(now or utcnow())
    info = validate_issuer(ca_cert, now=now)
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
    validate_issuer(cert, now=start + SKEW)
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
    require(hasattr(pub, "key_size") and pub.key_size >= MIN_RSA_BITS,
            "Recipient RSA below 3072 bits")
    if expected_pin is not None:
        require(PIN_RE.match(expected_pin) and spki_sha256(pub) == expected_pin.lower(),
                "Recipient pin mismatch")
    return pub


def load_recipient_priv(path, expected_pin=None):
    key = serialization.load_pem_private_key(read_bounded(path), password=None)
    require(hasattr(key, "public_key"), "Recipient private key")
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


def op_init_ca(vault, recipient_pub_path, recipient_pin, generation, op_id,
               approval_ref, copy2=None, now=None):
    now = trunc(now or utcnow())
    require(APPROVAL_RE.match(approval_ref or ""), "approval_ref")
    require(OP_RE.match(op_id or ""), "op_id")
    vault = Path(vault)
    ensure_private_dir(vault)
    with vault_lock(vault):
        require(not load_inventory(vault), "Vault already initialized")
        require(not os.path.lexists(vault / "ca.pem"), "Vault CA exists")
        pub = load_recipient_pub(Path(recipient_pub_path), recipient_pin)
        key, cert = make_ca(now=now, generation=generation)
        inv = new_inventory(cert, generation)
        inv["init_op_id"] = op_id
        env = seal_vault_file(
            vault / "ca-envelope.json", key_pem(key), pub,
            purpose="reader-ca", environment=ENV, generation=generation,
            op_id=op_id, ca_sha256=fingerprint(cert))
        if copy2 is not None:
            write_new(Path(copy2), json.dumps(env, sort_keys=True).encode() + b"\n",
                      0o600)
        write_new(vault / "ca.pem", pem(cert), 0o400)
        save_inventory(vault, inv)
        # Initial empty CRL is number 1; revoke advances it monotonically.
        crl = make_crl(key, cert, [], 1, now=now)
        write_atomic(vault / "crl.pem", pem_crl(crl), 0o400)
        receipt = public_receipt(state="READER_CA_INITIALIZED", op_id=op_id,
                                 approval_ref=approval_ref,
                                 generation=int(generation),
                                 **validate_issuer(cert, now=now),
                                 recipient_spki_sha256=spki_sha256(pub),
                                 envelope_copies=2 if copy2 else 1)
        write_atomic(vault / "receipt-init-ca.json",
                     json.dumps(receipt, sort_keys=True).encode() + b"\n", 0o600)
        return receipt


def _unseal_ca(vault, ca_cert, decrypt_key_path, recipient_pin):
    env_path = Path(vault) / "ca-envelope.json"
    require(os.path.lexists(env_path), "CA envelope missing")
    env = read_envelope(env_path)
    inv = load_inventory(vault)
    require(env["ca_sha256"] == fingerprint(ca_cert), "Envelope CA mismatch")
    require(inv is not None and env["op_id"] == inv.get("init_op_id"),
            "Envelope init op mismatch")
    require(env["generation"] == inv["generation"], "Envelope generation mismatch")
    priv = load_recipient_priv(Path(decrypt_key_path), recipient_pin)
    plain = open_vault(env, priv, purpose="reader-ca", environment=ENV,
                       generation=inv["generation"], op_id=inv["init_op_id"],
                       ca_sha256=fingerprint(ca_cert),
                       recipient_pin=recipient_pin)
    key = serialization.load_pem_private_key(plain, password=None)
    del plain
    return key, env


def op_issue(vault, csr_path, out_dir, decrypt_key_path, recipient_pin, op_id,
             approval_ref, now=None, mode="issue"):
    now = trunc(now or utcnow())
    require(APPROVAL_RE.match(approval_ref or ""), "approval_ref")
    require(OP_RE.match(op_id or ""), "op_id")
    vault, out_dir = Path(vault), Path(out_dir)
    ca = load_ca(vault)
    csr = x509.load_pem_x509_csr(read_bounded(Path(csr_path)))
    csr_info = validate_csr(csr)
    ensure_private_dir(out_dir)
    with vault_lock(vault):
        inv = load_inventory(vault)
        require(inv and inv["ca_sha256"] == fingerprint(ca), "Inventory/CA mismatch")
        validate_issuer(ca, pin=inv["ca_sha256"], now=now)
        key, env = _unseal_ca(vault, ca, decrypt_key_path, recipient_pin)
        require(spki_der(key.public_key()) == spki_der(ca.public_key()), "CA pair")
        serial = random_unique_serial(inv)
        entry = {"op_id": op_id, "serial": serial_hex(serial),
                 "state": "reserved", "approval_ref": approval_ref,
                 "mode": mode, "csr_sha256": csr_info["csr_sha256"],
                 "leaf_spki_sha256": csr_info["leaf_spki_sha256"],
                 "created_at": now.isoformat(), "updated_at": now.isoformat()}
        inv["entries"].append(entry)
        save_inventory(vault, inv)  # reservation durable BEFORE signing
        leaf = issue_leaf(key, ca, csr, serial, now=now)
        info = validate_leaf(leaf, ca, now=now)
        entry.update({"leaf_sha256": info["leaf_sha256"],
                      "not_before": info["leaf_not_before"],
                      "not_after": info["leaf_not_after"]})
        transition(inv, entry, "issued", now)
        save_inventory(vault, inv)
        # Refresh CRL copy for the issued bundle (number kept; revoke advances).
        revoked = [e for e in inv["entries"] if e["state"] == "revoked"]
        crl = make_crl(key, ca, revoked, max(1, inv["crl_number"]), now=now)
        for fname, raw, m in (("ca.pem", pem(ca), 0o400),
                              ("leaf.pem", pem(leaf), 0o400),
                              ("crl.pem", pem_crl(crl), 0o400)):
            write_atomic(out_dir / fname, raw, m)
        receipt = public_receipt(state="READER_LEAF_ISSUED", op_id=op_id,
                                 approval_ref=approval_ref, mode=mode,
                                 generation=inv["generation"], **info)
        write_atomic(out_dir / "receipt.json",
                     json.dumps(receipt, sort_keys=True).encode() + b"\n", 0o600)
        del key
        return receipt


def pem_crl(crl):
    return crl.public_bytes(serialization.Encoding.PEM)


def op_revoke(vault, serial_text, reason_field, decrypt_key_path, recipient_pin,
              op_id, approval_ref, out_crl=None, now=None):
    now = trunc(now or utcnow())
    require(APPROVAL_RE.match(approval_ref or ""), "approval_ref")
    require(OP_RE.match(op_id or ""), "op_id")
    require(reason_field in ("key_compromise", "superseded"), "revoke reason")
    serial = int(serial_text, 16) if re.fullmatch(r"[0-9a-fA-F]+", serial_text) \
        else int(serial_text)
    vault = Path(vault)
    ca = load_ca(vault)
    with vault_lock(vault):
        inv = load_inventory(vault)
        require(inv and inv["ca_sha256"] == fingerprint(ca), "Inventory/CA mismatch")
        entry = find_entry(inv, serial_hex(serial))
        require(entry is not None, "Serial not in inventory")
        require(entry["state"] in ("issued", "installed"), "Serial not revocable")
        key, _env = _unseal_ca(vault, ca, decrypt_key_path, recipient_pin)
        entry["reason"] = reason_field
        entry["revocation_date"] = now.isoformat()
        transition(inv, entry, "revoked", now)
        inv["crl_number"] = int(inv["crl_number"]) + 1
        revoked = [e for e in inv["entries"] if e["state"] == "revoked"]
        crl = make_crl(key, ca, revoked, inv["crl_number"], now=now)
        save_inventory(vault, inv)
        write_atomic(vault / "crl.pem", pem_crl(crl), 0o400)
        if out_crl is not None:
            write_atomic(Path(out_crl), pem_crl(crl), 0o400)
        receipt = public_receipt(state="READER_LEAF_REVOKED", op_id=op_id,
                                 approval_ref=approval_ref,
                                 serial=serial_hex(serial), reason=reason_field,
                                 crl_number=inv["crl_number"],
                                 ca_sha256=fingerprint(ca))
        write_atomic(vault / "receipt-revoke.json",
                     json.dumps(receipt, sort_keys=True).encode() + b"\n", 0o600)
        del key
        return receipt


def mark_installed(vault, op_id, serial_hex_text, now=None):
    """Ledger transition used after host publish (no AWS)."""
    vault = Path(vault)
    with vault_lock(vault):
        inv = load_inventory(vault)
        entry = find_entry(inv, serial_hex_text)
        require(entry is not None and entry["state"] == "issued"
                and entry["op_id"] == op_id, "Installed transition mismatch")
        transition(inv, entry, "installed", trunc(now or utcnow()))
        save_inventory(vault, inv)
        return public_receipt(state="READER_LEAF_MARKED_INSTALLED", op_id=op_id,
                              serial=serial_hex_text)


def op_restore_check(vault, envelope_path, decrypt_key_path, recipient_pin, now=None):
    now = trunc(now or utcnow())
    vault = Path(vault)
    ca = load_ca(vault)
    inv = load_inventory(vault)
    require(inv and inv["ca_sha256"] == fingerprint(ca), "Inventory/CA mismatch")
    env = read_envelope(Path(envelope_path))
    priv = load_recipient_priv(Path(decrypt_key_path), recipient_pin)
    plain = open_vault(env, priv, purpose="reader-ca", environment=ENV,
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
    validate_issuer(ca, pin=inv["ca_sha256"], now=now)
    return public_receipt(state="READER_VAULT_RESTORE_OK",
                          ca_sha256=fingerprint(ca),
                          recipient_spki_sha256=spki_sha256(priv.public_key()),
                          generation=inv["generation"],
                          crl_number=inv["crl_number"],
                          envelope_op_id=env["op_id"])


def op_verify(vault=None, ca_pem=None, leaf_pem=None, key_pem_path=None,
              crl_pem=None, pin=None, now=None):
    now = trunc(now or utcnow())
    if vault is not None:
        ca = load_ca(Path(vault))
        inv = load_inventory(Path(vault))
        if pin is None and inv:
            pin = inv["ca_sha256"]
    else:
        ca = x509.load_pem_x509_certificate(read_bounded(Path(ca_pem)))
    info = validate_issuer(ca, pin=pin, now=now)
    if leaf_pem is not None:
        leaf = x509.load_pem_x509_certificate(read_bounded(Path(leaf_pem)))
        crl = None
        if crl_pem is not None:
            crl = x509.load_pem_x509_crl(read_bounded(Path(crl_pem)))
        info = validate_leaf(leaf, ca, now=now, crl=crl, pin=pin)
    if key_pem_path is not None:
        require(leaf_pem is not None, "Pair check needs leaf")
        key = serialization.load_pem_private_key(
            read_bounded(Path(key_pem_path)), password=None)
        require(spki_der(key.public_key()) == spki_der(leaf.public_key()),
                "Key pair mismatch")
        info["pair_ok"] = True
    out = public_receipt(state="READER_PKI_VERIFY_OK", **info)
    return out


def op_plan(vault, now=None):
    now = trunc(now or utcnow())
    vault = Path(vault)
    if not os.path.lexists(inventory_path(vault)):
        return public_receipt(state="READER_VAULT_PLAN", vault_initialized=False,
                              next_action="init-ca")
    inv = load_inventory(vault)
    ca = load_ca(vault)
    info = validate_issuer(ca, pin=inv["ca_sha256"], now=now)
    live = [e for e in inv["entries"] if e["state"] in ("issued", "installed")]
    return public_receipt(state="READER_VAULT_PLAN", vault_initialized=True,
                          generation=inv["generation"],
                          crl_number=inv["crl_number"],
                          entries=len(inv["entries"]), live_leaves=len(live),
                          **info)


def op_check_expiry(vault, now=None, warn_days=30):
    now = trunc(now or utcnow())
    vault = Path(vault)
    inv = load_inventory(vault)
    require(inv, "Vault not initialized")
    ca = load_ca(vault)
    _, ca_end = validity(ca)
    alerts = []
    if ca_end - now <= timedelta(days=int(warn_days)):
        alerts.append({"subject": "ca", "ca_sha256": fingerprint(ca),
                       "not_after": ca_end.isoformat(),
                       "days_remaining": (ca_end - now).days})
    for e in inv["entries"]:
        if e["state"] in ("issued", "installed") and e.get("not_after"):
            end = datetime.fromisoformat(e["not_after"])
            if end - now <= timedelta(days=int(warn_days)):
                alerts.append({"subject": "leaf", "serial": e["serial"],
                               "op_id": e["op_id"], "not_after": e["not_after"],
                               "days_remaining": (end - now).days})
    return public_receipt(state="READER_EXPIRY_CHECK", alerts=alerts,
                          alert_count=len(alerts),
                          ca_sha256=fingerprint(ca),
                          ca_days_remaining=(ca_end - now).days)


def crl_receipt(crl, ca):
    return {"crl_number": validate_crl(crl, ca)}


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
    sp.add_argument("--crl", type=Path); sp.add_argument("--pin"); common(sp)
    sp = sub.add_parser("check-expiry")
    sp.add_argument("--vault", type=Path, required=True)
    sp.add_argument("--warn-days", type=int, default=30); common(sp)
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
        sp.add_argument("--recipient-pin", required=True); common(sp, True)
    sp = sub.add_parser("revoke")
    sp.add_argument("--vault", type=Path, required=True)
    sp.add_argument("--serial", required=True)
    sp.add_argument("--reason", default="superseded",
                    choices=("key_compromise", "superseded"))
    sp.add_argument("--decrypt-key", type=Path, required=True)
    sp.add_argument("--recipient-pin", required=True)
    sp.add_argument("--out-crl", type=Path); common(sp, True)
    sp = sub.add_parser("restore-check")
    sp.add_argument("--vault", type=Path, required=True)
    sp.add_argument("--envelope", type=Path, required=True)
    sp.add_argument("--decrypt-key", type=Path, required=True)
    sp.add_argument("--recipient-pin", required=True); common(sp)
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
                            key_pem_path=args.key, crl_pem=args.crl, pin=args.pin)
        elif args.cmd == "check-expiry":
            out = op_check_expiry(args.vault, warn_days=args.warn_days)
        elif args.cmd == "init-ca":
            require(args.op_id, "--op-id required")
            out = op_init_ca(args.vault, args.recipient, args.recipient_pin,
                             args.generation, args.op_id, args.approval_ref,
                             copy2=args.copy2)
        elif args.cmd in ("issue", "rotate"):
            require(args.op_id, "--op-id required")
            out = op_issue(args.vault, args.csr, args.out, args.decrypt_key,
                           args.recipient_pin, args.op_id, args.approval_ref,
                           mode=args.cmd)
        elif args.cmd == "revoke":
            require(args.op_id, "--op-id required")
            out = op_revoke(args.vault, args.serial, args.reason, args.decrypt_key,
                            args.recipient_pin, args.op_id, args.approval_ref,
                            out_crl=args.out_crl)
        elif args.cmd == "restore-check":
            out = op_restore_check(args.vault, args.envelope, args.decrypt_key,
                                   args.recipient_pin)
        else:  # pragma: no cover
            raise ValueError("unknown command")
    except ValueError as e:
        print(json.dumps({"state": "READER_PKI_REJECTED", "error": str(e)},
                         sort_keys=True))
        return 2
    print(json.dumps(out, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
