"""Host-only reader identity binding and local verification (piece 3).

The installed reader identity is bound by a canonical trust document
written by the cut-window operator (A2/A3) next to the piece-2 install
tree: ``/etc/bakata/research/reader-identity-trust.json`` (root 0600,
sibling of the destination because the piece-2 tree allowlist is exact).
The binding fixes generation, account/region, the existing reader role,
the NEW trust-anchor/profile ARNs and the new CA DER pin plus CRL floor.
There are no default or fallback anchor/profile IDs: the retired pair
and the retired CA are denied explicitly, and every consumer must pass
the same captured binding until shutdown.

``verify_local`` performs the piece-1/2 X.509 contract locally (pinned
CA chain, CN, KU/EKU, validity, CRL floor/revocation, SPKI pair without
exporting any private-key digest), checks the leaf receipt and the
terminal ``published`` install journal, and fails closed on any
divergence (missing/archived destination, non-terminal journal,
mismatched pair or pin). The CA pin is mandatory: it comes from the
validated binding and, when supplied, must also equal the independently
expected pin. No helper/STS/provider call happens here.

REC-2 external CRL readback (Sol integral 07609B50... section 6 "Delta
minimo de CRL para operar de verdad", section 7 REC-2 row): the runtime
never calls AWS to learn the CRL state. A3 (outside this runtime, with
its own channel) imports each published CRL into AWS and attests the
readback in a root-only file sibling of the trust document,
``/etc/bakata/research/reader-crl-readback.json`` (0600 root, i.e.
``dest.parent / "reader-crl-readback.json"``; schema
``bakata-reader-crl-readback-v1``, exact fields below). ``verify_local``
binds that receipt, in the same pre-session fence as pin/CRL/serial, to
the locally verified CRL: CA fingerprint, generation, CRL number and
CRL DER SHA-256 must all equal the local objects, the CRL issuer must
equal the leaf issuer, ``readback_at_utc`` must not be in the future nor
older than 7 days, and ``next_update_utc`` must equal the local CRL
nextUpdate with at least 24 h of margin from the readback and still lie
in the future. Any divergence rejects before a session can open.

Exact readback schema (required keys, no others unless listed optional):
``schema``, ``ca_fingerprint`` (64-hex CA DER SHA-256), ``generation``
(binding generation), ``crl_number``, ``crl_sha256`` (64-hex SHA-256 of
the CRL DER), ``next_update_utc``, ``readback_at_utc`` (both ISO-8601
with UTC offset). Optional keys: ``crl_id`` (alias ``crlId``),
``anchor_id``, ``profile_id``, ``anchor_arn``, ``profile_arn`` -- each,
when present, must match the captured binding.

``verify_local`` gains ``crl_readback`` (dict fixture, path, or None)
plus ``require_crl_readback`` (default False, retrocompatible for pure
test routes). Real window paths MUST pass
``require_crl_readback=True`` -- with a None receipt that loads the
sibling file above and fails closed when it is missing/invalid: the
call sites in ``catalog_census_runtime.execute``,
``catalog_census_runtime.capture_worker`` (entry and per-page),
``catalog_census_runtime.x509_session`` (reader branch),
``catalog_census_runtime.prepare_window`` and
``research_reader_window._reader_window`` (entry and ``admit``), plus
``probe_identity`` in this module. Pure offline fixtures pass an explicit
``crl_readback`` dict/path instead.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess

ACCOUNT = "765761474007"
REGION = "us-east-1"
ROLE = "BakataIntelligenceDropiCatalogReader"
ROLE_ARN = f"arn:aws:iam::{ACCOUNT}:role/{ROLE}"
HELPER = Path("/opt/bakata/credential-broker/aws_signing_helper")
HELPER_SHA = "3553fdc515e5682541a9ebdd37031ec7f461169aa13ccbb6fbd5b7259644113d"
DEST = Path("/etc/bakata/research/reader-identity")
PKI = DEST / "client"
TRUST_PATH = DEST.parent / "reader-identity-trust.json"
READBACK_PATH = DEST.parent / "reader-crl-readback.json"
JOURNAL_PATH = DEST.parent / "reader-pki-journal.json"
CA_BUNDLE = "/etc/ssl/certs/ca-certificates.crt"
ENV = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "LC_ALL": "C",
       "AWS_EC2_METADATA_DISABLED": "true", "AWS_CONFIG_FILE": "/dev/null",
       "AWS_SHARED_CREDENTIALS_FILE": "/dev/null"}

TRUST_SCHEMA = "bakata-reader-identity-trust-v1"
TRUST_KEYS = {"schema", "generation", "account", "region", "role_arn",
              "anchor_arn", "profile_arn", "ca_sha256", "expected_crl_number"}
LEAF_CN = "bakata-prod-dropi-catalog-reader"
CA_CN_RE = re.compile(r"^bakata-prod-dropi-reader-ca-\d{8}-g\d{2}$")
DENY_CA_CN = {
    "bakata-prod-dropi-reader-ca-20261207",  # retired CA (uncertainty STOP)
    "bakata-intelligence-catalog-census-controller-ca",
    "bakata-intelligence-catalog-census-controller",
}
PROFILE_ARN_RE = re.compile(
    r"^arn:aws:rolesanywhere:us-east-1:765761474007:profile/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
ANCHOR_ARN_RE = re.compile(
    r"^arn:aws:rolesanywhere:us-east-1:765761474007:trust-anchor/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
PIN_RE = re.compile(r"^[0-9a-fA-F]{64}$")
# Retired generation (design alternative (ii)): never accepted again.
RETIRED_ANCHOR_ARN = f"arn:aws:rolesanywhere:{REGION}:{ACCOUNT}:trust-anchor/bab496f6-d084-4b2b-903a-4766c7f692f2"
RETIRED_PROFILE_ARN = f"arn:aws:rolesanywhere:{REGION}:{ACCOUNT}:profile/e4832a27-3259-44e5-a53d-92bd746fa470"
RETIRED_CA_PIN = "5a498627a0991b99575be5f8d67ee23b32a28669c7c8a4bbaf206e42b6cd18a4"
_MAX_FILE = 1024 * 1024
_MAX_TRUST = 16 * 1024
# REC-2 external CRL readback receipt (attested by A3 outside this runtime).
READBACK_SCHEMA = "bakata-reader-crl-readback-v1"
READBACK_NAME = "reader-crl-readback.json"
READBACK_REQUIRED_KEYS = {"schema", "ca_fingerprint", "generation",
                          "crl_number", "crl_sha256", "next_update_utc",
                          "readback_at_utc"}
READBACK_OPTIONAL_KEYS = {"crl_id", "crlId", "anchor_id", "profile_id",
                          "anchor_arn", "profile_arn"}
READBACK_MAX_AGE = timedelta(days=7)
READBACK_NEXT_UPDATE_MARGIN = timedelta(hours=24)
_READBACK_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _posix():
    return os.name == "posix"


def _trusted(path, mode, *, directory=False, uid=0, gid=0):
    try:
        s = path.lstat()
    except OSError:
        raise ValueError("Untrusted reader file") from None
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (path.resolve() != path or not kind(s.st_mode) or s.st_uid != uid or s.st_gid != gid
            or stat.S_IMODE(s.st_mode) != mode or (not directory and s.st_nlink != 1)):
        raise ValueError("Untrusted reader file")


def _unique(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("Duplicate credential key")
        out[k] = v
    return out


def _read_bounded(path, limit=_MAX_FILE):
    raw = Path(path).read_bytes()
    if len(raw) > limit:
        raise ValueError("Reader material oversized")
    return raw


def validate_binding(binding):
    """Strict trust-document contract; the CA pin is mandatory, never optional."""
    if not isinstance(binding, dict) or set(binding) != TRUST_KEYS:
        raise ValueError("Reader identity binding fields mismatch")
    if binding["schema"] != TRUST_SCHEMA:
        raise ValueError("Reader identity binding schema mismatch")
    if type(binding["generation"]) is not int or not 1 <= binding["generation"] <= 99:
        raise ValueError("Reader binding generation invalid")
    if binding["account"] != ACCOUNT or binding["region"] != REGION \
            or binding["role_arn"] != ROLE_ARN:
        raise ValueError("Reader binding account/region/role mismatch")
    pin = binding["ca_sha256"]
    if not isinstance(pin, str) or not PIN_RE.match(pin):
        raise ValueError("Reader CA pin required (64-hex SHA-256 DER pin)")
    pin = pin.lower()
    if pin == RETIRED_CA_PIN:
        raise ValueError("Retired reader CA pin denied")
    if not isinstance(binding["anchor_arn"], str) \
            or not ANCHOR_ARN_RE.match(binding["anchor_arn"]) \
            or binding["anchor_arn"] == RETIRED_ANCHOR_ARN:
        raise ValueError("Reader binding anchor ARN invalid or retired")
    if not isinstance(binding["profile_arn"], str) \
            or not PROFILE_ARN_RE.match(binding["profile_arn"]) \
            or binding["profile_arn"] == RETIRED_PROFILE_ARN:
        raise ValueError("Reader binding profile ARN invalid or retired")
    if type(binding["expected_crl_number"]) is not int \
            or binding["expected_crl_number"] < 1:
        raise ValueError("Reader binding CRL floor required")
    out = dict(binding)
    out["ca_sha256"] = pin
    return out


def binding_digest(binding):
    """Canonical SHA-256 of the validated binding (public values only)."""
    canon = json.dumps(validate_binding(binding), sort_keys=True,
                       separators=(",", ":")).encode()
    return hashlib.sha256(canon).hexdigest()


def arn_id(arn, kind):
    pattern = PROFILE_ARN_RE if kind == "profile" else ANCHOR_ARN_RE
    if not isinstance(arn, str) or not pattern.match(arn):
        raise ValueError("Reader binding ARN invalid")
    return arn.rsplit("/", 1)[1]


def load_binding(*, dest=None, expected_uid=0, expected_gid=0, path=None):
    """Read and validate the on-disk trust document (root 0600 in production)."""
    dest = Path(dest) if dest is not None else DEST
    trust_path = Path(path) if path is not None else dest.parent / "reader-identity-trust.json"
    if _posix():
        _trusted(trust_path, 0o600, uid=expected_uid, gid=expected_gid)
    raw = _read_bounded(trust_path, _MAX_TRUST)
    try:
        doc = json.loads(raw, object_pairs_hook=_unique)
    except Exception:
        raise ValueError("Reader identity binding unreadable") from None
    return validate_binding(doc)


def readback_path(*, dest=None):
    """Sibling-of-trust location of the REC-2 readback receipt."""
    dest = Path(dest) if dest is not None else DEST
    return dest.parent / READBACK_NAME


def load_crl_readback(*, dest=None, expected_uid=0, expected_gid=0, path=None):
    """Read the attested readback document (root 0600 in production).

    Full binding to the local CRL happens in :func:`validate_crl_readback`
    (called by ``verify_local``); this loader enforces only the file
    contract: trusted mode/owner on POSIX, bounded size, no duplicate keys.
    """
    target = Path(path) if path is not None else readback_path(dest=dest)
    if _posix():
        _trusted(target, 0o600, uid=expected_uid, gid=expected_gid)
    raw = _read_bounded(target, _MAX_TRUST)
    try:
        doc = json.loads(raw, object_pairs_hook=_unique)
    except Exception:
        raise ValueError("Reader CRL readback receipt unreadable") from None
    if not isinstance(doc, dict):
        raise ValueError("Reader CRL readback receipt unreadable")
    return doc


def _parse_readback_time(value, field):
    if not isinstance(value, str) or not value:
        raise ValueError("Reader CRL readback %s invalid" % field)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("Reader CRL readback %s invalid" % field) from None
    if parsed.tzinfo is None:
        raise ValueError("Reader CRL readback %s must carry UTC" % field)
    return parsed.astimezone(timezone.utc).replace(microsecond=0)


def _iso_z(value):
    return value.astimezone(timezone.utc).replace(
        microsecond=0).isoformat().replace("+00:00", "Z")


def validate_crl_readback(receipt, *, binding, crl, leaf, now, pin=None):
    """Bind the external AWS readback receipt to the local CRL (REC-2).

    Rejects (all ValueError, before any session can open): wrong
    schema/fields, CA fingerprint or generation differing from the
    binding, CRL number or DER hash differing from the locally verified
    CRL, a CRL issuer differing from the leaf issuer, a future or
    >7-day-old ``readback_at_utc``, a ``next_update_utc`` differing from
    the CRL nextUpdate, already past, or with <24 h margin from the
    readback, and any optional anchor/profile/crl identifier that does
    not match the captured binding.
    """
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    checked = validate_binding(binding)
    pin = pin or checked["ca_sha256"]
    if not isinstance(pin, str) or not PIN_RE.match(pin) \
            or pin.lower() != checked["ca_sha256"]:
        raise ValueError("Reader CRL readback CA mismatch")
    pin = pin.lower()
    if not isinstance(receipt, dict):
        raise ValueError("Reader CRL readback receipt required")
    keys = set(receipt)
    if not READBACK_REQUIRED_KEYS <= keys \
            or not keys <= (READBACK_REQUIRED_KEYS | READBACK_OPTIONAL_KEYS):
        raise ValueError("Reader CRL readback fields mismatch")
    if receipt["schema"] != READBACK_SCHEMA:
        raise ValueError("Reader CRL readback schema mismatch")
    ca_fp = receipt["ca_fingerprint"]
    if not isinstance(ca_fp, str) or not PIN_RE.match(ca_fp) \
            or ca_fp.lower() != pin:
        raise ValueError("Reader CRL readback CA mismatch")
    if type(receipt["generation"]) is not int \
            or receipt["generation"] != checked["generation"]:
        raise ValueError("Reader CRL readback generation mismatch")
    local_number = crl.extensions.get_extension_for_class(
        x509.CRLNumber).value.crl_number
    if type(receipt["crl_number"]) is not int \
            or receipt["crl_number"] != int(local_number):
        raise ValueError("Reader CRL readback number mismatch")
    local_sha = hashlib.sha256(
        crl.public_bytes(serialization.Encoding.DER)).hexdigest()
    crl_sha = receipt["crl_sha256"]
    if not isinstance(crl_sha, str) or not PIN_RE.match(crl_sha) \
            or crl_sha.lower() != local_sha:
        raise ValueError("Reader CRL readback DER hash mismatch")
    # Exact issuer binding: CRL issuer must be the leaf's issuer
    # (``issuer`` on current cryptography, ``issuer_name`` on older ones).
    crl_issuer = getattr(crl, "issuer", None)
    if crl_issuer is None:
        crl_issuer = getattr(crl, "issuer_name", None)
    if crl_issuer is None or crl_issuer != leaf.issuer:
        raise ValueError("Reader CRL readback issuer mismatch")
    crl_id = None
    for field in ("crl_id", "crlId"):
        if field in receipt:
            value = receipt[field]
            if not isinstance(value, str) or not _READBACK_ID_RE.match(value):
                raise ValueError("Reader CRL readback crl_id invalid")
            if crl_id is not None and value != crl_id:
                raise ValueError("Reader CRL readback crl_id mismatch")
            crl_id = value
    if "anchor_id" in receipt \
            and receipt["anchor_id"] != arn_id(checked["anchor_arn"], "anchor"):
        raise ValueError("Reader CRL readback anchor mismatch")
    if "profile_id" in receipt \
            and receipt["profile_id"] != arn_id(checked["profile_arn"], "profile"):
        raise ValueError("Reader CRL readback profile mismatch")
    if "anchor_arn" in receipt and receipt["anchor_arn"] != checked["anchor_arn"]:
        raise ValueError("Reader CRL readback anchor mismatch")
    if "profile_arn" in receipt \
            and receipt["profile_arn"] != checked["profile_arn"]:
        raise ValueError("Reader CRL readback profile mismatch")
    readback_at = _parse_readback_time(receipt["readback_at_utc"],
                                       "readback_at_utc")
    next_update = _parse_readback_time(receipt["next_update_utc"],
                                       "next_update_utc")
    now = now.astimezone(timezone.utc).replace(microsecond=0)
    if readback_at > now:
        raise ValueError("Reader CRL readback time is in the future")
    if now - readback_at > READBACK_MAX_AGE:
        raise ValueError("Reader CRL readback receipt is stale (>7 days)")
    _this, local_next = _crl_validity(crl)
    local_next = local_next.astimezone(timezone.utc).replace(microsecond=0)
    if next_update != local_next:
        raise ValueError("Reader CRL readback nextUpdate mismatch")
    if next_update <= now:
        raise ValueError("Reader CRL readback nextUpdate already expired")
    if next_update - readback_at < READBACK_NEXT_UPDATE_MARGIN:
        raise ValueError(
            "Reader CRL readback nextUpdate margin <24h from readback")
    return {"schema": READBACK_SCHEMA, "ca_fingerprint": pin,
            "generation": checked["generation"],
            "crl_number": int(local_number), "crl_sha256": local_sha,
            "crl_id": crl_id, "next_update_utc": _iso_z(next_update),
            "readback_at_utc": _iso_z(readback_at)}


def _validity(cert):
    if hasattr(cert, "not_valid_before_utc"):
        return cert.not_valid_before_utc, cert.not_valid_after_utc
    return (cert.not_valid_before.replace(tzinfo=timezone.utc),
            cert.not_valid_after.replace(tzinfo=timezone.utc))


def _crl_validity(crl):
    if hasattr(crl, "next_update_utc"):
        return crl.last_update_utc, crl.next_update_utc
    return (crl.last_update.replace(tzinfo=timezone.utc),
            crl.next_update.replace(tzinfo=timezone.utc))


def _cn(name):
    from cryptography.x509.oid import NameOID
    attrs = name.get_attributes_for_oid(NameOID.COMMON_NAME)
    if len(attrs) != 1:
        raise ValueError("Subject must carry exactly one CN")
    return attrs[0].value


def _fingerprint(cert):
    from cryptography.hazmat.primitives import hashes
    return cert.fingerprint(hashes.SHA256()).hex()


def _spki_der(pub):
    from cryptography.hazmat.primitives import serialization
    return pub.public_bytes(serialization.Encoding.DER,
                            serialization.PublicFormat.SubjectPublicKeyInfo)


def _is_p256(pub):
    from cryptography.hazmat.primitives.asymmetric import ec
    return isinstance(pub, ec.EllipticCurvePublicKey) \
        and isinstance(pub.curve, ec.SECP256R1)


def _validate_ca(ca, pin, now):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    cn = _cn(ca.subject)
    if not CA_CN_RE.match(cn) or cn in DENY_CA_CN:
        raise ValueError("Reader CA identity denied")
    if ca.subject != ca.issuer or not _is_p256(ca.public_key()) \
            or ca.signature_hash_algorithm.__class__ is not hashes.SHA256:
        raise ValueError("Reader CA contract mismatch")
    bc = ca.extensions.get_extension_for_class(x509.BasicConstraints)
    ku = ca.extensions.get_extension_for_class(x509.KeyUsage)
    if not (bc.critical and bc.value.ca and bc.value.path_length == 0
            and ku.critical and ku.value.key_cert_sign and ku.value.crl_sign
            and not ku.value.digital_signature and not ku.value.key_encipherment
            and not ku.value.data_encipherment and not ku.value.key_agreement
            and not ku.value.content_commitment):
        raise ValueError("Reader CA extensions mismatch")
    ca.extensions.get_extension_for_class(x509.SubjectKeyIdentifier)
    ca.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier)
    try:
        ca.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        raise ValueError("Reader CA must not carry SAN")
    except x509.ExtensionNotFound:
        pass
    start, end = _validity(ca)
    if not (end - start <= timedelta(days=365) and start <= now < end):
        raise ValueError("Reader CA validity mismatch")
    if _fingerprint(ca) != pin:
        raise ValueError("Reader CA pin mismatch")
    try:
        ca.public_key().verify(ca.signature, ca.tbs_certificate_bytes,
                               ec.ECDSA(ca.signature_hash_algorithm))
    except Exception:
        raise ValueError("Reader CA signature invalid") from None
    return start, end


def _validate_crl(crl, ca, pin, now, floor):
    from cryptography import x509
    from cryptography.hazmat.primitives.asymmetric import ec
    _validate_ca(ca, pin, now)
    _crl_issuer = getattr(crl, "issuer", None)
    if _crl_issuer is None:
        _crl_issuer = getattr(crl, "issuer_name", None)
    if _crl_issuer is not None and _crl_issuer != ca.subject:
        raise ValueError("Reader CRL issuer mismatch")
    aki = crl.extensions.get_extension_for_class(
        x509.AuthorityKeyIdentifier).value.key_identifier
    ski = ca.extensions.get_extension_for_class(
        x509.SubjectKeyIdentifier).value.digest
    if aki is None or aki != ski:
        raise ValueError("Reader CRL AKI mismatch")
    try:
        ca.public_key().verify(crl.signature, crl.tbs_certlist_bytes,
                               ec.ECDSA(crl.signature_hash_algorithm))
    except Exception:
        raise ValueError("Reader CRL signature invalid") from None
    number = crl.extensions.get_extension_for_class(x509.CRLNumber).value.crl_number
    if number < floor:
        raise ValueError("Reader CRL number below pinned floor")
    this_update, next_update = _crl_validity(crl)
    if not (this_update <= now < next_update) \
            or next_update > this_update + timedelta(days=120):
        raise ValueError("Reader CRL validity mismatch")
    return number


def _validate_leaf(leaf, ca, now, ca_end):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID
    if _cn(leaf.subject) != LEAF_CN or leaf.issuer != ca.subject \
            or not _is_p256(leaf.public_key()) \
            or leaf.signature_hash_algorithm.__class__ is not hashes.SHA256:
        raise ValueError("Reader leaf identity mismatch")
    bc = leaf.extensions.get_extension_for_class(x509.BasicConstraints)
    ku = leaf.extensions.get_extension_for_class(x509.KeyUsage)
    eku = leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage)
    if not (bc.critical and not bc.value.ca
            and ku.critical and ku.value.digital_signature
            and not ku.value.key_cert_sign and not ku.value.crl_sign
            and not ku.value.key_encipherment and not ku.value.data_encipherment
            and not ku.value.key_agreement
            and eku.critical and list(eku.value) == [ExtendedKeyUsageOID.CLIENT_AUTH]):
        raise ValueError("Reader leaf extensions mismatch")
    leaf.extensions.get_extension_for_class(x509.SubjectKeyIdentifier)
    leaf.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier)
    try:
        leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        raise ValueError("Reader leaf must not carry SAN")
    except x509.ExtensionNotFound:
        pass
    try:
        ca.public_key().verify(leaf.signature, leaf.tbs_certificate_bytes,
                               ec.ECDSA(leaf.signature_hash_algorithm))
    except Exception:
        raise ValueError("Reader leaf signature invalid") from None
    start, end = _validity(leaf)
    # Must cover the current instant plus a maximum session (900 s) and
    # stay inside the CA minus 24 h (piece-1/2 issuance contract).
    if not (start <= now < end and end - now >= timedelta(seconds=900)
            and start >= _validity(ca)[0] and end <= ca_end - timedelta(hours=24)):
        raise ValueError("Reader leaf validity mismatch")
    if not 0 < leaf.serial_number < (1 << 159):
        raise ValueError("Reader leaf serial invalid")
    return start, end


def _check_ancestors(paths, uid, ancestor_root=None):
    for path in set(paths):
        if ancestor_root is not None:
            try:
                Path(path).relative_to(Path(ancestor_root))
            except ValueError:
                continue  # fixture override: only the owned chain is asserted
        s = path.lstat()
        if (path.resolve() != path or not stat.S_ISDIR(s.st_mode) or s.st_uid != uid
                or s.st_mode & 0o022):
            raise ValueError("Untrusted reader ancestor")


def verify_local(binding=None, *, expected_ca_pin=None, now=None, dest=None,
                 expected_uid=0, expected_gid=0, require_root=True,
                 require_journal=True, helper=None, expected_helper_sha=None,
                 ancestor_root=None, crl_readback=None,
                 require_crl_readback=False):
    """Verify the installed pair against the pinned binding; fail closed.

    Production callers pass only ``binding``/``expected_ca_pin``/``now``.
    The uid/gid/root/journal/helper overrides exist for disposable
    fixtures through the Python API only (installer piece-2 precedent);
    the production defaults are root:root, root euid and the pinned
    helper. On non-POSIX hosts mode/owner assertions are skipped (the
    test host cannot credibly assert them); all cryptographic, receipt
    and journal checks still run.

    REC-2: real window paths pass ``require_crl_readback=True`` (see the
    module docstring for the mandatory call sites); a None receipt then
    loads the sibling ``reader-crl-readback.json`` and any
    missing/mismatched receipt rejects here, before the caller can open
    a session. Pure fixture routes pass an explicit ``crl_readback``
    dict/path, which is always fully validated when supplied.
    """
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    now = now or datetime.now(timezone.utc)
    if now.tzinfo != timezone.utc:
        raise ValueError("Reader verification time must be UTC")
    now = now.astimezone(timezone.utc).replace(microsecond=0)
    dest = Path(dest) if dest is not None else DEST
    client = dest / "client"
    helper_path = Path(helper) if helper is not None else HELPER
    helper_sha = expected_helper_sha or HELPER_SHA
    if binding is None:
        binding = load_binding(dest=dest, expected_uid=expected_uid,
                               expected_gid=expected_gid)
    else:
        binding = validate_binding(binding)
    pin = binding["ca_sha256"]  # mandatory: validated 64-hex above
    if expected_ca_pin is not None:
        if not isinstance(expected_ca_pin, str) or not PIN_RE.match(expected_ca_pin):
            raise ValueError("Reader CA pin required (64-hex SHA-256 DER pin)")
        if expected_ca_pin.lower() != pin:
            raise ValueError("Reader CA pin mismatch")
    if _posix():
        if require_root and hasattr(os, "geteuid") and os.geteuid() != 0:
            raise ValueError("Host-only root reader required")
        _trusted(dest, 0o700, directory=True, uid=expected_uid, gid=expected_gid)
        _trusted(client, 0o700, directory=True, uid=expected_uid, gid=expected_gid)
        for rel in ("ca.pem", "crl.pem", "client/client.pem", "client/client.key",
                    "client/leaf-receipt.json"):
            _trusted(dest / rel, 0o400, uid=expected_uid, gid=expected_gid)
        _trusted(helper_path, 0o755, uid=expected_uid, gid=expected_gid)
        _check_ancestors([*helper_path.parents, *client.parents], expected_uid,
                         ancestor_root=ancestor_root)
        with helper_path.open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != helper_sha:
                raise ValueError("Signing helper checksum mismatch")
    try:
        ca_raw = _read_bounded(dest / "ca.pem")
        leaf_raw = _read_bounded(client / "client.pem")
    except OSError:
        raise ValueError("Installed reader material missing") from None
    if ca_raw.count(b"BEGIN CERTIFICATE") != 1 or leaf_raw.count(b"BEGIN CERTIFICATE") != 1:
        raise ValueError("Reader CA/leaf must each carry exactly one certificate")
    try:
        ca = x509.load_pem_x509_certificate(ca_raw)
        leaf = x509.load_pem_x509_certificate(leaf_raw)
        crl = x509.load_pem_x509_crl(_read_bounded(dest / "crl.pem"))
    except Exception:
        raise ValueError("Installed reader material invalid") from None
    _, ca_end = _validate_ca(ca, pin, now)
    _validate_leaf(leaf, ca, now, ca_end)
    crl_number = _validate_crl(crl, ca, pin, now, binding["expected_crl_number"])
    if crl.get_revoked_certificate_by_serial_number(leaf.serial_number) is not None:
        raise ValueError("Reader leaf revoked in CRL")
    # REC-2 fence: the A3-attested AWS readback must bind to this exact
    # locally verified CRL before any caller may reserve or open a session.
    readback_info = None
    if require_crl_readback or crl_readback is not None:
        if crl_readback is None:
            try:
                receipt_doc = load_crl_readback(
                    dest=dest, expected_uid=expected_uid,
                    expected_gid=expected_gid)
            except (OSError, ValueError):
                raise ValueError(
                    "Reader CRL readback receipt required") from None
        elif isinstance(crl_readback, (str, Path)):
            try:
                receipt_doc = load_crl_readback(
                    expected_uid=expected_uid, expected_gid=expected_gid,
                    path=Path(crl_readback))
            except (OSError, ValueError):
                raise ValueError(
                    "Reader CRL readback receipt required") from None
        elif isinstance(crl_readback, dict):
            receipt_doc = crl_readback
        else:
            raise ValueError("Reader CRL readback receipt required")
        readback_info = validate_crl_readback(
            receipt_doc, binding=binding, pin=pin, crl=crl, leaf=leaf, now=now)
    # In-tree install receipt binds serial/SPKI/pin/CRL/dest (public only).
    try:
        receipt = json.loads(_read_bounded(client / "leaf-receipt.json", _MAX_TRUST),
                             object_pairs_hook=_unique)
    except Exception:
        raise ValueError("Reader install receipt unreadable") from None
    leaf_serial = format(leaf.serial_number, "x")
    if (receipt.get("schema") != "bakata-reader-pki-leaf-receipt-v1"
            or receipt.get("dest") != str(dest)
            or receipt.get("ca_sha256") != pin
            or receipt.get("leaf_sha256") != _fingerprint(leaf)
            or receipt.get("leaf_serial") != leaf_serial
            or receipt.get("crl_number") != crl_number
            or not isinstance(receipt.get("op_id"), str) or not receipt["op_id"]):
        raise ValueError("Reader install receipt mismatch")
    # Pair by public SPKI only; no private-key digest is computed/stored.
    try:
        key = serialization.load_pem_private_key(
            _read_bounded(client / "client.key"), password=None)
        pair_ok = _spki_der(key.public_key()) == _spki_der(leaf.public_key())
    except Exception:
        raise ValueError("Reader key pair mismatch") from None
    if not pair_ok:
        raise ValueError("Reader key pair mismatch")
    # Install journal: present -> must be terminal published and bound to
    # this receipt/tree; absent -> fail closed unless explicitly waived
    # for a disposable fixture.
    journal_path = dest.parent / "reader-pki-journal.json"
    if os.path.lexists(journal_path):
        try:
            journal = json.loads(_read_bounded(journal_path, _MAX_TRUST),
                                 object_pairs_hook=_unique)
        except Exception:
            raise ValueError("Reader install journal unreadable") from None
        if (journal.get("schema") != "bakata-reader-pki-install-journal-v1"
                or journal.get("phase") != "published"
                or journal.get("op_id") != receipt["op_id"]
                or journal.get("ca_sha256") != pin
                or journal.get("leaf_serial") != leaf_serial):
            raise ValueError("Reader install journal not terminal-published")
        files = journal.get("files_sha256")
        if not isinstance(files, dict) or not files:
            raise ValueError("Reader install journal hashes missing")
        for rel, want in files.items():
            if rel == "client/client.key":
                continue  # public hashes only (piece-2 SubQ-B3)
            try:
                got = hashlib.sha256(_read_bounded(dest / rel)).hexdigest()
            except Exception:
                raise ValueError("Reader install journal tree mismatch") from None
            if got != want:
                raise ValueError("Reader install journal tree mismatch")
    elif require_journal:
        raise ValueError("Reader install journal required")
    result = {"pair_ok": True, "chain_ok": True, "ca_sha256": pin,
              "leaf_sha256": _fingerprint(leaf), "leaf_serial": leaf_serial,
              "leaf_spki_sha256": hashlib.sha256(_spki_der(leaf.public_key())).hexdigest(),
              "crl_number": crl_number, "generation": binding["generation"],
              "binding_sha256": binding_digest(binding),
              "anchor_arn": binding["anchor_arn"], "profile_arn": binding["profile_arn"],
              "dest": str(dest)}
    if readback_info is not None:
        result["crl_readback_ok"] = True
        result["crl_sha256"] = readback_info["crl_sha256"]
        result["crl_readback_at_utc"] = readback_info["readback_at_utc"]
        if readback_info.get("crl_id") is not None:
            result["crl_id"] = readback_info["crl_id"]
    return result


def helper_args(binding, *, dest=None, helper=None):
    """Exact helper argv for the captured binding; paths/ARNs only, no secrets."""
    binding = validate_binding(binding)
    dest = Path(dest) if dest is not None else DEST
    helper_path = Path(helper) if helper is not None else HELPER
    return [str(helper_path), "credential-process", "--certificate",
            str(dest / "client/client.pem"), "--private-key",
            str(dest / "client/client.key"), "--region", REGION,
            "--trust-anchor-arn", binding["anchor_arn"],
            "--profile-arn", binding["profile_arn"],
            "--role-arn", ROLE_ARN, "--session-duration", "900"]


def probe_state(binding=None, *, dest=None):
    """Read-only presence/mode/owner state for the runtime; reads no key/cert content."""
    dest = Path(dest) if dest is not None else DEST
    rels = {"trust": dest.parent / "reader-identity-trust.json",
            "crl_readback": dest.parent / READBACK_NAME,
            "journal": dest.parent / "reader-pki-journal.json",
            "ca.pem": dest / "ca.pem", "crl.pem": dest / "crl.pem",
            "client/client.pem": dest / "client/client.pem",
            "client/client.key": dest / "client/client.key",
            "client/leaf-receipt.json": dest / "client/leaf-receipt.json"}
    files = {}
    for rel, path in rels.items():
        try:
            info = path.lstat()
            files[rel] = {"present": True, "mode": oct(stat.S_IMODE(info.st_mode)),
                          "uid": info.st_uid, "gid": info.st_gid,
                          "nlink": info.st_nlink,
                          "is_symlink": stat.S_ISLNK(info.st_mode)}
        except OSError:
            files[rel] = {"present": False}
    try:
        dest_info = dest.lstat()
        dest_present = stat.S_ISDIR(dest_info.st_mode)
    except OSError:
        dest_present = False
    journal_phase = None
    if files["journal"]["present"]:
        try:
            journal_phase = json.loads(_read_bounded(rels["journal"], _MAX_TRUST)).get("phase")
        except Exception:
            journal_phase = "unreadable"
    binding_valid = False
    generation = None
    ca_pin = None
    try:
        checked = validate_binding(binding) if binding is not None else None
        binding_valid = checked is not None
        generation = checked["generation"] if checked else None
        ca_pin = checked["ca_sha256"] if checked else None
    except Exception:
        binding_valid = False
    return {"dest": str(dest), "dest_present": dest_present,
            "dest_is_symlink": (dest.is_symlink() if dest_present else False),
            "files": files, "journal_phase": journal_phase,
            "binding_valid": binding_valid, "generation": generation,
            "ca_sha256": ca_pin, "aws_calls": 0, "provider_calls": 0}


def parse_session(raw, now):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= 32768:
            raise ValueError()
        data = json.loads(raw, object_pairs_hook=_unique)
        if (not isinstance(data, dict) or set(data) != {"Version", "AccessKeyId", "SecretAccessKey", "SessionToken", "Expiration"}
                or type(data["Version"]) is not int or data["Version"] != 1):
            raise ValueError()
        if not re.fullmatch(r"ASIA[A-Z0-9]{16}", data["AccessKeyId"]):
            raise ValueError()
        for name, maximum in (("SecretAccessKey", 128), ("SessionToken", 16384)):
            if not re.fullmatch(r"[!-~]{1," + str(maximum) + r"}", data[name]):
                raise ValueError()
        expiry = datetime.fromisoformat(data["Expiration"].replace("Z", "+00:00"))
        remaining = (expiry - now).total_seconds()
        if not 60 <= remaining <= 900:
            raise ValueError()
        return data
    except Exception:
        raise ValueError("Invalid temporary reader session") from None


def validate_identity(identity):
    if (not isinstance(identity, dict) or identity.get("Account") != ACCOUNT
            or not re.fullmatch(r"arn:aws:sts::" + ACCOUNT + r":assumed-role/" + ROLE + r"/[A-Za-z0-9+=,.@_-]{2,64}", identity.get("Arn", ""))):
        raise ValueError("Dedicated reader STS identity required")


def _sts(data):
    # Explicit session keys only; no default credential chain or refresh.
    # The trusted caller must start a clean host process with no SDK debug.
    import botocore.session
    from botocore.config import Config
    session = botocore.session.Session(session_vars={
        "config_file": (None, None, "/dev/null", None),
        "credentials_file": (None, None, "/dev/null", None),
        "profile": (None, None, None, None)})
    return session.create_client("sts", region_name=REGION,
        endpoint_url="https://sts.us-east-1.amazonaws.com",
        verify=CA_BUNDLE, aws_access_key_id=data["AccessKeyId"],
        aws_secret_access_key=data["SecretAccessKey"], aws_session_token=data["SessionToken"],
        config=Config(connect_timeout=3, read_timeout=5, retries={"total_max_attempts": 1},
                      proxies={}, ignore_configured_endpoint_urls=True))


def probe_identity(*, admit, binding, expected_ca_pin=None,
                   clock=lambda: datetime.now(timezone.utc)):
    """One bounded helper invocation, then STS only; returns sanitized status.

    admit is an internal integration gate, not an authorization boundary by
    itself. No caller/CLI is installed here. Never log subprocess output.
    The captured binding is mandatory: no default/fallback identity.
    """
    try:
        if admit() is not True:
            raise ValueError()
        checked = validate_binding(binding)
        info = verify_local(checked, expected_ca_pin=expected_ca_pin, now=clock(),
                            require_crl_readback=True)
        result = subprocess.run(helper_args(checked), env=ENV, stdin=subprocess.DEVNULL,
             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20, check=True)
        data = parse_session(result.stdout, clock())
        if admit() is not True:
            raise ValueError()
        client = _sts(data)
        try:
            validate_identity(client.get_caller_identity())
        finally:
            client.close()
        return {"state": "reader-authentication-pass", "role": ROLE, "region": REGION,
                "generation": checked["generation"], "ca_sha256": checked["ca_sha256"],
                "leaf_serial": info.get("leaf_serial"),
                "secret_reads": 0, "provider_calls": 0}
    except Exception:
        raise ValueError("Reader authentication blocked or uncertain; no retry") from None
