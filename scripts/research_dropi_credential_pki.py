#!/usr/bin/env python3
"""Provision a private Dropi broker CA and renew its client certificate.

The CA key is created once under a root-only authority directory. The broker
user can read only the client key and certificate. Routine renewal reuses the
verified CSR/key and atomically replaces the leaf certificate before expiry.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

try:
    import grp
except ImportError:  # Windows can run the offline fixtures without Unix groups.
    grp = None


ROOT = Path("/etc/bakata/credential-broker")
CA_SUBJECT = "CN=bakata-prod-dropi-credential-ca"
CLIENT_SUBJECT = "CN=bakata-prod-dropi-credential-broker"
CA_VALID_DAYS = 3650
CLIENT_VALID_DAYS = 90
RENEW_BEFORE = dt.timedelta(days=30)
CA_ROTATION_WARNING = dt.timedelta(days=365)
BROKER_GROUP = "bakata-credential-broker"
LEAF_EXTENSIONS = """\
[dropi_client]
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=clientAuth
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid,issuer
"""
CA_CONFIG = f"""\
[req]
distinguished_name=ca_dn
x509_extensions=dropi_ca
prompt=no

[ca_dn]
CN={CA_SUBJECT.removeprefix("CN=")}

[dropi_ca]
basicConstraints=critical,CA:TRUE,pathlen:0
keyUsage=critical,keyCertSign,cRLSign
subjectKeyIdentifier=hash
"""


class PkiError(Exception):
    """Safe, non-sensitive operational error."""


def openssl(*args: str, input_data: bytes | None = None) -> bytes:
    try:
        result = subprocess.run(
            ["openssl", *args],
            input=input_data,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except OSError:
        raise PkiError("OpenSSL unavailable") from None
    if result.returncode != 0:
        raise PkiError("Certificate operation failed")
    return result.stdout


def require_regular(path: Path, *, private: bool = False) -> os.stat_result:
    try:
        info = path.lstat()
    except OSError:
        raise PkiError("Required PKI file unavailable") from None
    if not stat.S_ISREG(info.st_mode) or path.is_symlink():
        raise PkiError("Unexpected PKI file type")
    if (
        private
        and root_permissions_available()
        and stat.S_IMODE(info.st_mode) & 0o007
    ):
        raise PkiError("Private key permissions are too broad")
    return info


def root_permissions_available() -> bool:
    """Whether this platform reports Unix group/other mode bits faithfully."""
    return os.name != "nt"


def parse_not_after(certificate: Path) -> dt.datetime:
    raw = openssl("x509", "-in", str(certificate), "-noout", "-enddate")
    try:
        value = raw.decode("ascii").strip().removeprefix("notAfter=")
        return dt.datetime.strptime(value, "%b %d %H:%M:%S %Y %Z").replace(
            tzinfo=dt.timezone.utc
        )
    except (UnicodeError, ValueError):
        raise PkiError("Certificate validity is unreadable") from None


def public_key_from_private(key: Path) -> bytes:
    require_regular(key, private=True)
    return openssl(
        "pkey", "-in", str(key), "-pubout", "-outform", "DER"
    )


def public_key_from_csr(csr: Path) -> bytes:
    require_regular(csr)
    pem = openssl("req", "-in", str(csr), "-pubkey", "-noout")
    return openssl("pkey", "-pubin", "-outform", "DER", input_data=pem)


def validate_client_request(pki: Path, *, root_install: bool) -> None:
    key = pki / "client.key"
    csr = pki / "client.csr"
    key_info = require_regular(key, private=True)
    require_regular(csr)
    if root_install:
        try:
            broker_gid = grp.getgrnam(BROKER_GROUP).gr_gid if grp is not None else None
        except KeyError:
            broker_gid = None
        if (
            key_info.st_uid != 0
            or broker_gid is None
            or key_info.st_gid != broker_gid
            or stat.S_IMODE(key_info.st_mode) != 0o440
        ):
            raise PkiError("Client key must be root-owned and broker-readable only")
    if public_key_from_private(key) != public_key_from_csr(csr):
        raise PkiError("Client CSR and private key do not match")
    subject = openssl(
        "req", "-in", str(csr), "-noout", "-subject", "-nameopt", "RFC2253"
    ).decode("ascii", errors="strict").strip()
    if subject != f"subject={CLIENT_SUBJECT}":
        raise PkiError("Client CSR subject is not the dedicated broker identity")


def set_private_file(path: Path, mode: int, *, group: str | None = None) -> None:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        if group is None:
            gid = 0
        else:
            try:
                if grp is None:
                    raise KeyError(group)
                gid = grp.getgrnam(group).gr_gid
            except KeyError:
                raise PkiError("Broker group is unavailable") from None
        os.chown(path, 0, gid)
    os.chmod(path, mode)


def validate_authority(
    authority: Path, *, root_install: bool
) -> tuple[Path, Path]:
    key = authority / "ca.key"
    certificate = authority / "ca.crt"
    authority_info = authority.lstat() if authority.exists() else None
    if (
        authority_info is None
        or not stat.S_ISDIR(authority_info.st_mode)
        or authority.is_symlink()
    ):
        raise PkiError("Root-only authority directory unavailable")
    key_info = require_regular(key, private=True)
    require_regular(certificate)
    if root_install and (
        authority_info.st_uid != 0
        or authority_info.st_gid != 0
        or key_info.st_uid != 0
        or key_info.st_gid != 0
    ):
        raise PkiError("CA private key must be root-owned")
    if (root_install or root_permissions_available()) and (
        stat.S_IMODE(authority_info.st_mode) != 0o700
        or stat.S_IMODE(key_info.st_mode) != 0o400
    ):
        raise PkiError("CA private key permissions are too broad")

    details = openssl(
        "x509", "-in", str(certificate), "-noout", "-subject", "-issuer",
        "-nameopt", "RFC2253", "-text",
    ).decode("utf-8", errors="strict")
    if (
        f"subject={CA_SUBJECT}" not in details
        or f"issuer={CA_SUBJECT}" not in details
        or "CA:TRUE" not in details
        or "pathlen:0" not in details
        or "Certificate Sign" not in details
        or "CRL Sign" not in details
    ):
        raise PkiError("CA certificate constraints are invalid")

    # Compare DER public keys without ever displaying either key.
    ca_public_pem = openssl("x509", "-in", str(certificate), "-pubkey", "-noout")
    ca_public_der = openssl("pkey", "-pubin", "-outform", "DER", input_data=ca_public_pem)
    if public_key_from_private(key) != ca_public_der:
        raise PkiError("CA certificate and private key do not match")
    openssl(
        "verify", "-partial_chain", "-CAfile", str(certificate),
        str(certificate),
    )
    expires = parse_not_after(certificate)
    now = dt.datetime.now(dt.timezone.utc)
    if expires <= now:
        raise PkiError("CA certificate is expired")
    if expires <= now + CA_ROTATION_WARNING:
        print("CA_CERTIFICATE_EXPIRY_WARNING", file=sys.stderr)
    return key, certificate


def fsync_directory(path: Path) -> None:
    if os.name == "nt":
        # Directory descriptors and fsync are unavailable in Windows fixtures;
        # production bootstrap/renewal is restricted to the Linux host.
        return
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def create_authority(pki: Path, *, root_install: bool) -> None:
    authority = pki / "authority"
    if authority.exists() or authority.is_symlink():
        raise PkiError("Refusing to replace an existing CA")
    if any(pki.glob(".authority-*")):
        raise PkiError("An incomplete CA staging directory needs review")

    stage = Path(tempfile.mkdtemp(prefix=".authority-", dir=pki))
    os.chmod(stage, 0o700)
    try:
        key = stage / "ca.key"
        certificate = stage / "ca.crt"
        config_fd, config_name = tempfile.mkstemp(
            prefix=".ca-config-", suffix=".conf", dir=stage
        )
        config_file = Path(config_name)
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(config_fd, 0o600)
            else:
                os.chmod(config_file, 0o600)
            with os.fdopen(config_fd, "w", encoding="ascii") as output:
                output.write(CA_CONFIG)
                output.flush()
                os.fsync(output.fileno())
            openssl(
                "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072",
                "-out", str(key),
            )
            openssl(
                "req", "-x509", "-new", "-sha256", "-days", str(CA_VALID_DAYS),
                "-key", str(key), "-config", str(config_file),
                "-extensions", "dropi_ca", "-subj", f"/{CA_SUBJECT}",
                "-out", str(certificate),
            )
        finally:
            try:
                config_file.unlink()
            except FileNotFoundError:
                pass
        set_private_file(key, 0o400)
        set_private_file(certificate, 0o444)
        if root_install:
            os.chown(stage, 0, 0)
        validate_authority(stage, root_install=root_install)
        os.rename(stage, authority)
        fsync_directory(pki)
    except Exception:
        # Keep an incomplete stage for explicit review; never guess that it is
        # safe to delete a possibly useful CA key after a crash or partial run.
        raise


def validate_leaf(
    certificate: Path,
    pki: Path,
    ca_certificate: Path,
    *,
    check_expiry: bool,
) -> None:
    require_regular(certificate)
    details = openssl(
        "x509", "-in", str(certificate), "-noout", "-subject", "-issuer",
        "-nameopt", "RFC2253", "-text",
    ).decode("utf-8", errors="strict")
    if (
        f"subject={CLIENT_SUBJECT}" not in details
        or f"issuer={CA_SUBJECT}" not in details
        or "CA:FALSE" not in details
        or "Digital Signature" not in details
        or "TLS Web Client Authentication" not in details
    ):
        raise PkiError("Client certificate constraints are invalid")
    openssl(
        "verify", "-partial_chain", "-purpose", "sslclient",
        "-CAfile", str(ca_certificate), str(certificate),
    )
    certificate_public = openssl(
        "x509", "-in", str(certificate), "-pubkey", "-noout"
    )
    certificate_public_der = openssl(
        "pkey", "-pubin", "-outform", "DER", input_data=certificate_public
    )
    if public_key_from_private(pki / "client.key") != certificate_public_der:
        raise PkiError("Client certificate and private key do not match")
    if check_expiry and parse_not_after(certificate) <= dt.datetime.now(dt.timezone.utc):
        raise PkiError("Client certificate is expired")


def issue_leaf(pki: Path, authority: Path, *, root_install: bool) -> None:
    key, ca_certificate = validate_authority(authority, root_install=root_install)
    validate_client_request(pki, root_install=root_install)
    remaining_ca_days = int(
        (parse_not_after(ca_certificate) - dt.datetime.now(dt.timezone.utc)).total_seconds()
        // 86400
    ) - 1
    leaf_days = min(CLIENT_VALID_DAYS, remaining_ca_days)
    if leaf_days < 1:
        raise PkiError("CA needs rotation before another client certificate can be issued")
    temporary_fd, temporary_name = tempfile.mkstemp(
        prefix=".client-certificate-", suffix=".pem", dir=pki
    )
    os.close(temporary_fd)
    temporary_certificate = Path(temporary_name)
    extension_fd, extension_name = tempfile.mkstemp(
        prefix=".client-extensions-", suffix=".conf", dir=pki
    )
    extension_file = Path(extension_name)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(extension_fd, 0o600)
        else:
            os.chmod(extension_file, 0o600)
        with os.fdopen(extension_fd, "w", encoding="ascii") as output:
            output.write(LEAF_EXTENSIONS)
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temporary_certificate, 0o600)
        serial = authority / "ca.srl"
        openssl(
            "x509", "-req", "-sha256", "-days", str(leaf_days),
            "-in", str(pki / "client.csr"), "-CA", str(ca_certificate),
            "-CAkey", str(key), "-CAserial", str(serial), "-CAcreateserial",
            "-extfile", str(extension_file), "-extensions", "dropi_client",
            "-out", str(temporary_certificate),
        )
        validate_leaf(
            temporary_certificate, pki, ca_certificate, check_expiry=True
        )
        set_private_file(
            temporary_certificate, 0o440,
            group=BROKER_GROUP if root_install else None,
        )
        published = pki / "client.crt"
        if published.is_symlink():
            raise PkiError("Refusing to replace a certificate symlink")
        if os.name != "nt":
            with temporary_certificate.open("rb") as stream:
                os.fsync(stream.fileno())
        elif published.exists():
            # Windows fixtures cannot atomically replace a read-only file.
            os.chmod(published, 0o600)
        os.replace(temporary_certificate, published)
        fsync_directory(pki)
    finally:
        try:
            if os.name == "nt" and temporary_certificate.exists():
                os.chmod(temporary_certificate, 0o600)
            temporary_certificate.unlink()
        except FileNotFoundError:
            pass
        try:
            extension_file.unlink()
        except FileNotFoundError:
            pass


def paths(root: Path, *, root_install: bool) -> tuple[Path, Path]:
    if root.is_symlink() or not root.is_dir():
        raise PkiError("Credential broker root is unavailable")
    pki = root / "pki"
    if pki.is_symlink() or not pki.is_dir():
        raise PkiError("Credential broker PKI directory is unavailable")
    root_info = root.stat()
    pki_info = pki.stat()
    if root_install and (root_info.st_uid != 0 or pki_info.st_uid != 0):
        raise PkiError("Production PKI directories must be root-owned")
    if root_install and (
        stat.S_IMODE(root_info.st_mode) & 0o022
        or stat.S_IMODE(pki_info.st_mode) & 0o027
    ):
        raise PkiError("PKI directory is accessible to other users")
    return pki, pki / "authority"


def run(command: str, root: Path, *, root_install: bool, force: bool) -> None:
    pki, authority = paths(root, root_install=root_install)
    if command == "bootstrap":
        validate_client_request(pki, root_install=root_install)
        create_authority(pki, root_install=root_install)
        issue_leaf(pki, authority, root_install=root_install)
        print("PRIVATE_CA_CREATED; CLIENT_CERTIFICATE_ISSUED")
        return

    _, ca_certificate = validate_authority(authority, root_install=root_install)
    validate_client_request(pki, root_install=root_install)
    certificate = pki / "client.crt"
    if certificate.exists() or certificate.is_symlink():
        require_regular(certificate)
        if not force:
            remaining = parse_not_after(certificate) - dt.datetime.now(dt.timezone.utc)
            if remaining > RENEW_BEFORE:
                validate_leaf(certificate, pki, ca_certificate, check_expiry=True)
                print("CLIENT_CERTIFICATE_CURRENT")
                return
    issue_leaf(pki, authority, root_install=root_install)
    print("CLIENT_CERTIFICATE_RENEWED")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("bootstrap", "renew"))
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    root_install = args.root.absolute() == ROOT
    if root_install and (not hasattr(os, "geteuid") or os.geteuid() != 0):
        print("PKI operation requires root", file=sys.stderr)
        return 77
    os.umask(0o077)
    try:
        if args.command == "bootstrap" and args.force:
            raise PkiError("Force is not valid for initial provisioning")
        run(args.command, args.root, root_install=root_install, force=args.force)
    except (PkiError, OSError, UnicodeError, ValueError):
        print("Dropi broker PKI operation blocked; inspect the host securely.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
