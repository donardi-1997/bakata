#!/usr/bin/env python3
"""Candidate dedicated controller PKI issuance, no AWS or reader activation.

CLI requires a separate reviewed issuance approval, fixed production host,
root custody and a fresh namespace. Never log keys, CSR or sessions.
Interrupted issuance is retained privately and blocks retries; the
supervised recovery is inspect_partial + explicit quarantine_partial
(CORTE-4), never silent reissue over partial state.
"""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from research_boot_release_package import syncdir
from research_census_install_transaction import rename_new, trusted_dir, parents, read_exact

CN = "bakata-intelligence-catalog-census-controller"
CA_CN = CN + "-ca"
BASE = Path("/etc/bakata/research")
STAGING = ".catalog-controller-pki-issuance"
ISSUER = "catalog-controller-ca"
IDENTITY = "catalog-controller-identity"
QUARANTINE_PREFIX = ".quarantine-"
QUARANTINE_SCHEMA = "bakata-controller-pki-quarantine-v1"
OP_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
APPROVAL_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
HELPER = Path("/opt/bakata/credential-broker/aws_signing_helper")
HELPER_SHA = "3553fdc515e5682541a9ebdd37031ec7f461169aa13ccbb6fbd5b7259644113d"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def exists(path):
    return os.path.lexists(path)


def write_new(path, raw, mode=0o400):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        os.fchmod(stream.fileno(), mode)
        stream.flush()
        os.fsync(stream.fileno())
    syncdir(path.parent)


def private_dir(path):
    path.mkdir(mode=0o700)
    syncdir(path.parent)


def name(cn):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def key_bytes(key):
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


def public_bytes(key):
    return key.public_bytes(serialization.Encoding.DER,
                            serialization.PublicFormat.SubjectPublicKeyInfo)


def validity(cert):
    # Support the reviewed host's cryptography version as well as CI.
    if hasattr(cert, "not_valid_before_utc"):
        return cert.not_valid_before_utc, cert.not_valid_after_utc
    return (cert.not_valid_before.replace(tzinfo=timezone.utc),
            cert.not_valid_after.replace(tzinfo=timezone.utc))


def fingerprint(cert):
    return cert.fingerprint(hashes.SHA256()).hex()


def issue_material(now):
    start = now.astimezone(timezone.utc).replace(microsecond=0)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    client_key = ec.generate_private_key(ec.SECP256R1())
    ca = (x509.CertificateBuilder().subject_name(name(CA_CN)).issuer_name(name(CA_CN))
          .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(start).not_valid_after(start + timedelta(days=365))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
          .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
          .sign(ca_key, hashes.SHA256()))
    client = (x509.CertificateBuilder().subject_name(name(CN)).issuer_name(ca.subject)
              .public_key(client_key.public_key()).serial_number(x509.random_serial_number())
              .not_valid_before(start).not_valid_after(start + timedelta(days=90))
              .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
              .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), critical=True)
              .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=True)
              .add_extension(x509.SubjectKeyIdentifier.from_public_key(client_key.public_key()), critical=False)
              .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
              .sign(ca_key, hashes.SHA256()))
    return ca_key, ca, client_key, client


def verify_material(ca_key, ca, client_key, client):
    require(ca.subject == ca.issuer == name(CA_CN) and client.subject == name(CN)
            and client.issuer == ca.subject, "Subject or issuer mismatch")
    require(public_bytes(ca_key.public_key()) == public_bytes(ca.public_key())
            and public_bytes(client_key.public_key()) == public_bytes(client.public_key())
            and public_bytes(ca.public_key()) != public_bytes(client.public_key()), "Key mismatch")
    ca.public_key().verify(ca.signature, ca.tbs_certificate_bytes, ec.ECDSA(ca.signature_hash_algorithm))
    ca.public_key().verify(client.signature, client.tbs_certificate_bytes, ec.ECDSA(client.signature_hash_algorithm))
    cb = ca.extensions.get_extension_for_class(x509.BasicConstraints)
    lb = client.extensions.get_extension_for_class(x509.BasicConstraints)
    cu = ca.extensions.get_extension_for_class(x509.KeyUsage)
    lu = client.extensions.get_extension_for_class(x509.KeyUsage)
    eku = client.extensions.get_extension_for_class(x509.ExtendedKeyUsage)
    require(cb.critical and cb.value.ca and cb.value.path_length == 0
            and lb.critical and not lb.value.ca and cu.critical and cu.value.key_cert_sign
            and cu.value.crl_sign and not cu.value.digital_signature
            and lu.critical and lu.value.digital_signature and not lu.value.key_cert_sign
            and not lu.value.crl_sign and eku.critical
            and list(eku.value) == [ExtendedKeyUsageOID.CLIENT_AUTH], "X509 constraints mismatch")
    ca_start, ca_end = validity(ca)
    leaf_start, leaf_end = validity(client)
    require(ca_end - ca_start == timedelta(days=365)
            and leaf_end - leaf_start == timedelta(days=90)
            and ca_start <= leaf_start < leaf_end <= ca_end, "Invalid validity")
    return {"ca_sha256": fingerprint(ca), "client_sha256": fingerprint(client),
            "ca_subject": CA_CN, "client_subject": CN,
            "ca_not_before": ca_start.isoformat(), "ca_not_after": ca_end.isoformat(),
            "client_not_before": leaf_start.isoformat(), "client_not_after": leaf_end.isoformat()}


def verify_on_disk(issuer, identity):
    trusted_dir(issuer, private=True)
    trusted_dir(identity, private=True)
    trusted_dir(identity/"client", private=True)
    ca_key = serialization.load_pem_private_key(read_exact(issuer/"ca.key", 0o400), password=None)
    ca = x509.load_pem_x509_certificate(read_exact(issuer/"ca.pem", 0o400))
    key = serialization.load_pem_private_key(read_exact(identity/"client/client.key", 0o400), password=None)
    cert = x509.load_pem_x509_certificate(read_exact(identity/"client/client.pem", 0o400))
    return verify_material(ca_key, ca, key, cert)


def inspect_partial(base):
    """Read-only diagnosis of the issuance namespace (CORTE-4).

    Never writes, renames or deletes. Returns the exact step reached
    (``namespace-empty`` / ``reserved`` / ``staged`` / ``issuer-published``
    / ``client-published-no-receipt`` / ``complete`` /
    ``partial-divergent`` / ``base-untrusted``), which namespace elements
    are present, and whether the staged/installed material verifies.
    Verification failures are reported in ``errors``, not raised, so a
    damaged partial namespace stays diagnosable by a supervisor.
    """
    base = Path(base)
    diag = {"base": str(base), "state": "namespace-empty", "present": {},
            "stage_verified": False, "installed_verified": False,
            "receipt_present": False, "evidence": None, "errors": []}
    try:
        trusted_dir(base, private=True)
    except Exception as exc:
        diag["state"] = "base-untrusted"
        diag["errors"].append(str(exc))
        return diag
    stage, issuer, identity = (base/n for n in (STAGING, ISSUER, IDENTITY))
    present = {"staging": exists(stage), "staging_issuer": exists(stage/ISSUER),
               "staging_identity": exists(stage/IDENTITY),
               "issuer": exists(issuer), "identity": exists(identity),
               "receipt": exists(stage/"receipt.json")}
    diag["present"] = present
    diag["receipt_present"] = present["receipt"]

    def _try_verify(iss, ident):
        try:
            return verify_on_disk(iss, ident)
        except Exception as exc:
            diag["errors"].append(str(exc))
            return None

    if present["staging_issuer"] and present["staging_identity"]:
        evidence = _try_verify(stage/ISSUER, stage/IDENTITY)
        diag["stage_verified"] = evidence is not None
        if evidence is not None:
            diag["evidence"] = evidence
    if present["issuer"] and present["identity"]:
        evidence = _try_verify(issuer, identity)
        diag["installed_verified"] = evidence is not None
        if evidence is not None:
            diag["evidence"] = evidence
    if not any(present.values()):
        diag["state"] = "namespace-empty"
    elif present["issuer"] and present["identity"] and diag["installed_verified"] \
            and present["receipt"]:
        diag["state"] = "complete"
    elif present["issuer"] and present["identity"]:
        diag["state"] = "client-published-no-receipt"
    elif present["issuer"]:
        diag["state"] = "issuer-published"
    elif present["staging"] and present["staging_issuer"] \
            and present["staging_identity"]:
        diag["state"] = "staged" if diag["stage_verified"] else "partial-divergent"
    elif present["staging"]:
        diag["state"] = "reserved"
    else:
        diag["state"] = "partial-divergent"
    return diag


def quarantine_partial(base, op_id, approval_ref, now=None):
    """Explicit supervised quarantine of a partial namespace (CORTE-4).

    Renames each present namespace element (staging, issuer, identity)
    to ``.quarantine-<op_id>-<name>`` beside the base and writes a
    public-evidence receipt; nothing is deleted and no key bytes are
    logged. Only a partial (non-empty, non-complete) namespace may be
    quarantined: an empty namespace has nothing to move and a complete
    one requires supervised retirement, never quarantine-as-reissue.
    A fresh ``prepare`` is allowed only afterwards.
    """
    require(OP_RE.match(op_id or ""), "quarantine op_id")
    require(APPROVAL_RE.match(approval_ref or ""), "quarantine approval_ref")
    base = Path(base)
    diag = inspect_partial(base)
    require(diag["state"] not in ("namespace-empty", "complete",
                                  "base-untrusted"),
            "Quarantine refused for namespace state %s" % diag["state"])
    trusted_dir(base, private=True)
    moved = []
    for name in (STAGING, ISSUER, IDENTITY):
        src = base/name
        if not exists(src):
            continue
        dst = base/(QUARANTINE_PREFIX + op_id + "-" + name)
        require(not exists(dst), "Quarantine destination exists: %s" % dst)
        rename_new(src, dst)
        syncdir(base)
        moved.append({"from": name, "to": dst.name})
    require(moved, "Nothing to quarantine")
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc) \
        .replace(microsecond=0).isoformat()
    receipt = {"schema": QUARANTINE_SCHEMA,
               "state": "CENSUS_CONTROLLER_PKI_PARTIAL_QUARANTINED",
               "op_id": op_id, "approval_ref": approval_ref,
               "quarantined_at": stamp,
               "diagnosis_state": diag["state"],
               "diagnosis_present": diag["present"],
               "stage_verified": diag["stage_verified"],
               "installed_verified": diag["installed_verified"],
               "evidence": diag["evidence"],
               "errors": diag["errors"], "moved": moved,
               "activation": False, "provider_calls": 0,
               "aws_resources_created": False}
    write_new(base/(QUARANTINE_PREFIX + op_id + "-receipt.json"),
              json.dumps(receipt, sort_keys=True).encode()+b"\n", 0o600)
    return receipt


def prepare(base, approval, now, *, fault=lambda phase: None):
    # CORTE-4: the research root is private-exact 0700 for issuance.
    trusted_dir(base, private=True)
    stage, issuer, identity = (base/n for n in (STAGING, ISSUER, IDENTITY))
    if any(exists(p) for p in (stage, issuer, identity)):
        diag = inspect_partial(base)
        raise ValueError(
            "Existing issuance namespace (state=%s); inspect it and "
            "quarantine explicitly (quarantine_partial) before a fresh "
            "prepare; refusing silent reissue over partial state"
            % diag["state"])
    # mkdir is an exclusive, persistent reservation; do not retry or delete
    # uncertain material. Separate final paths, both root-only.
    private_dir(stage)
    write_new(stage/"approval.json", json.dumps(approval, sort_keys=True).encode()+b"\n", 0o600)
    fault("reserved")
    private_dir(stage/ISSUER)
    private_dir(stage/IDENTITY)
    private_dir(stage/IDENTITY/"client")
    ca_key, ca, key, cert = issue_material(now)
    evidence = verify_material(ca_key, ca, key, cert)
    for path, raw in ((stage/ISSUER/"ca.key", key_bytes(ca_key)),
                      (stage/ISSUER/"ca.pem", ca.public_bytes(serialization.Encoding.PEM)),
                      (stage/IDENTITY/"client/client.key", key_bytes(key)),
                      (stage/IDENTITY/"client/client.pem", cert.public_bytes(serialization.Encoding.PEM))):
        write_new(path, raw)
    require(verify_on_disk(stage/ISSUER, stage/IDENTITY) == evidence, "Staging mismatch")
    fault("staged")
    rename_new(stage/ISSUER, issuer)
    syncdir(stage)
    syncdir(base)
    fault("issuer-published")
    rename_new(stage/IDENTITY, identity)
    syncdir(stage)
    syncdir(base)
    fault("client-published")
    require(verify_on_disk(issuer, identity) == evidence, "Installed material mismatch")
    receipt = {"state": "CENSUS_CONTROLLER_PKI_LOCAL_PASS", **evidence,
               "approval_ref": approval["approval_ref"], "activation": False,
               "provider_calls": 0, "aws_resources_created": False}
    write_new(stage/"receipt.json", json.dumps(receipt, sort_keys=True).encode()+b"\n", 0o600)
    return receipt


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--approval", type=Path)
    p.add_argument("--inspect", action="store_true",
                   help="read-only partial-namespace diagnosis (CORTE-4)")
    p.add_argument("--quarantine", metavar="OP_ID",
                   help="supervised quarantine of a partial namespace")
    p.add_argument("--quarantine-approval-ref")
    a = p.parse_args()
    require(os.geteuid() == os.getegid() == 0,
            "Exact root production host required")
    if a.inspect:
        diag = inspect_partial(BASE)
        print(json.dumps(diag, sort_keys=True))
        return 0 if diag["state"] in ("namespace-empty", "complete") else 2
    if a.quarantine:
        require(a.quarantine_approval_ref,
                "--quarantine-approval-ref required for quarantine")
        result = quarantine_partial(BASE, a.quarantine,
                                    a.quarantine_approval_ref)
        print(json.dumps(result, sort_keys=True))
        return 0
    require(a.approval, "--approval required unless --inspect/--quarantine")
    require(a.approval.is_absolute(), "Absolute approval required")
    parents(Path("/"), a.approval)
    approval = json.loads(read_exact(a.approval, 0o600, 8192))
    now = datetime.now(timezone.utc)
    require(set(approval) == {"schema", "host", "state", "approval_ref", "source_sha", "full_ci", "valid_until"}
            and approval["schema"] == "bakata-controller-pki-issuance-v1"
            and approval["host"] == os.uname().nodename and approval["state"] == "PKI_ISSUANCE_APPROVED"
            and isinstance(approval["approval_ref"], str)
            and re.fullmatch("[A-Za-z0-9._-]{1,100}", approval["approval_ref"])
            and isinstance(approval["source_sha"], str)
            and re.fullmatch("[0-9a-f]{40}", approval["source_sha"])
            and type(approval["full_ci"]) is int and approval["full_ci"] > 0
            and type(approval["valid_until"]) is int
            and now.timestamp() < approval["valid_until"] <= now.timestamp()+86400,
            "Invalid issuance approval")
    # Bind the command to the reviewed, root-controlled checkout. The
    # transfer channel independently verifies all files and Git objects.
    checkout = Path.cwd()
    parents(Path("/"), checkout/"placeholder")
    require(Path(__file__).resolve() == checkout/"scripts/research_catalog_controller_pki.py",
            "Run from reviewed checkout root")
    git_env = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent",
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
               "GIT_OPTIONAL_LOCKS": "0"}
    def git(*args):
        return subprocess.check_output(["/usr/bin/git", *args], cwd=checkout,
                                       env=git_env, text=True, timeout=15).strip()
    require(git("rev-parse", "HEAD") == approval["source_sha"]
            and git("rev-parse", "--show-toplevel") == str(checkout)
            and not git("status", "--porcelain", "--untracked-files=all"),
            "Reviewed source mismatch")
    # External trusted administrative preflight must establish disabled
    # reader/profile, no active windows and exact CI. No AWS calls here.
    parents(Path("/"), BASE/"placeholder")
    require(not exists(BASE/"catalog-census-controller.json"), "Controller configured")
    policy = json.loads(read_exact(BASE/"catalog-census-policy.json", 0o600, 8192))
    require(policy["approved"] is False and policy["approval_ref"] is None
            and policy["valid_until"] is None, "Reader policy already authorized")
    parents(Path("/"), HELPER)
    require(hashlib.sha256(read_exact(HELPER, 0o755, 64*1024*1024)).hexdigest() == HELPER_SHA,
            "Signing helper mismatch")
    for unit in ("bakata-catalog-census.service", "bakata-catalog-census.timer"):
        r = subprocess.run(["/usr/bin/systemctl", "show", unit,
                            "--property=LoadState,ActiveState,UnitFileState"],
                           capture_output=True, text=True, timeout=10, check=True)
        v = dict(line.split("=", 1) for line in r.stdout.splitlines())
        require(v["LoadState"] == "loaded" and v["ActiveState"] == "inactive"
                and v["UnitFileState"] == ("static" if unit.endswith(".service") else "disabled"),
                "Reader unit not inactive")
    result = prepare(BASE, approval, now)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
