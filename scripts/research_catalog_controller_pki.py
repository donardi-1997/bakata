#!/usr/bin/env python3
"""Candidate dedicated controller PKI issuance, no AWS or reader activation.

CLI requires a separate reviewed issuance approval, fixed production host,
root custody and a fresh namespace. Never log keys, CSR or sessions.
Interrupted issuance is retained privately and blocks retries.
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

HOST = "ip-172-26-0-229"
CN = "bakata-intelligence-catalog-census-controller"
CA_CN = CN + "-ca"
BASE = Path("/etc/bakata/research")
STAGING = ".catalog-controller-pki-issuance"
ISSUER = "catalog-controller-ca"
IDENTITY = "catalog-controller-identity"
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


def prepare(base, approval, now, *, fault=lambda phase: None):
    trusted_dir(base, private=True)
    stage, issuer, identity = (base/n for n in (STAGING, ISSUER, IDENTITY))
    require(not any(exists(p) for p in (stage, issuer, identity)), "Existing issuance namespace")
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
    p.add_argument("--approval", type=Path, required=True)
    a = p.parse_args()
    require(os.geteuid() == os.getegid() == 0 and os.uname().nodename == HOST,
            "Exact root production host required")
    require(a.approval.is_absolute(), "Absolute approval required")
    parents(Path("/"), a.approval)
    approval = json.loads(read_exact(a.approval, 0o600, 8192))
    now = datetime.now(timezone.utc)
    require(set(approval) == {"schema", "host", "state", "approval_ref", "source_sha", "full_ci", "valid_until"}
            and approval["schema"] == "bakata-controller-pki-issuance-v1"
            and approval["host"] == HOST and approval["state"] == "PKI_ISSUANCE_APPROVED"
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
