#!/usr/bin/env python3
"""Correct the isolated candidate's CA certificate validity without replacing keys.

One-off migration: only the candidate, known initial CA fingerprint, no AWS or
systemd changes. The original issuance receipt is retained as historical evidence.
"""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile

AUTHORITY = Path("/etc/bakata/credential-broker/pki/authority")
LEAF = AUTHORITY.parent / "client.crt"
STAGING = Path("/var/lib/bakata/restore-staging/rehearsal-20261208")
INITIAL = STAGING / "credential-pki-provision-receipt.json"
RECEIPT = STAGING / "credential-pki-validity-correction-receipt.json"
OLD_FINGERPRINT = "93859e9a72209646e58002e7155b4be9aa56b2bb6479e7701c9f35ea70b811d1"
CONFIG = """[req]
distinguished_name=ca_dn
x509_extensions=dropi_ca
prompt=no
[ca_dn]
CN=bakata-prod-dropi-credential-ca
[dropi_ca]
basicConstraints=critical,CA:TRUE,pathlen:0
keyUsage=critical,keyCertSign,cRLSign
subjectKeyIdentifier=hash
"""


def openssl(*args):
    proc = subprocess.run(["openssl", *map(str, args)], capture_output=True, timeout=30)
    if proc.returncode:
        raise RuntimeError("certificate-validation-failed")
    return proc.stdout.decode("ascii").strip()


def expiry(path):
    return dt.datetime.strptime(openssl("x509", "-in", path, "-noout", "-enddate")
                                .removeprefix("notAfter="), "%b %d %H:%M:%S %Y %Z"
                                ).replace(tzinfo=dt.timezone.utc)


def fingerprint(path):
    return openssl("x509", "-in", path, "-noout", "-fingerprint", "-sha256"
                   ).split("=", 1)[1].replace(":", "").lower()


def main():
    result = {"candidate": "bakata-prod-2gb", "aws_trust_changed": False,
              "service_started": False, "private_key_replaced": False}
    try:
        if os.geteuid() or Path("/proc/sys/kernel/hostname").read_text().strip() != "ip-172-26-0-229":
            raise ValueError("wrong-host")
        cert, key = AUTHORITY / "ca.crt", AUTHORITY / "ca.key"
        paths = (AUTHORITY, cert, key, LEAF, INITIAL)
        if (RECEIPT.exists() or RECEIPT.is_symlink()
                or any(p.is_symlink() or not p.exists() for p in paths)
                or stat.S_IMODE(AUTHORITY.stat().st_mode) != 0o700
                or key.stat().st_uid != 0
                or stat.S_IMODE(key.stat().st_mode) != 0o400
                or fingerprint(cert) != OLD_FINGERPRINT):
            raise ValueError("unexpected-existing-pki")
        initial = json.loads(INITIAL.read_text())
        if (initial.get("ca_fingerprint_sha256") != OLD_FINGERPRINT
                or initial.get("status") != "private-pki-prepared"
                or stat.S_IMODE(INITIAL.stat().st_mode) != 0o600):
            raise ValueError("initial-receipt-mismatch")
        before = hashlib.sha256(key.read_bytes()).hexdigest()
        os.umask(0o077)
        with tempfile.TemporaryDirectory(prefix=".validity-", dir=AUTHORITY) as temp:
            config, staged = Path(temp) / "ca.conf", Path(temp) / "ca.crt"
            config.write_text(CONFIG, encoding="ascii")
            openssl("req", "-x509", "-new", "-sha256", "-days", "365",
                    "-key", key, "-config", config, "-out", staged)
            if (openssl("x509", "-in", staged, "-noout", "-subject")
                    != openssl("x509", "-in", cert, "-noout", "-subject")):
                raise ValueError("ca-identity-changed")
            openssl("verify", "-partial_chain", "-purpose", "sslclient",
                    "-CAfile", staged, LEAF)
            days = (expiry(staged) - dt.datetime.now(dt.timezone.utc)).total_seconds() / 86400
            leaf_days = (expiry(LEAF) - dt.datetime.now(dt.timezone.utc)).total_seconds() / 86400
            if not 364.99 < days <= 365 or not 0 < leaf_days <= 90:
                raise ValueError("unexpected-validity")
            if hashlib.sha256(key.read_bytes()).hexdigest() != before:
                raise ValueError("private-key-changed")
            # Keep the old *public* CA certificate as recovery evidence.
            backup = AUTHORITY / "ca.crt.pre-365-day"
            fd = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as output:
                output.write(cert.read_bytes())
                output.flush()
                os.fsync(output.fileno())
            os.chown(staged, 0, 0)
            os.chmod(staged, 0o444)
            os.replace(staged, cert)
            directory = os.open(AUTHORITY, os.O_DIRECTORY | os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        openssl("verify", "-partial_chain", "-purpose", "sslclient",
                "-CAfile", cert, LEAF)
        result.update(status="ca-365-leaf-90", ca_fingerprint_sha256=fingerprint(cert),
                      ca_valid_days=365, client_valid_days=90,
                      ca_key_sha256_unchanged=hashlib.sha256(key.read_bytes()).hexdigest() == before,
                      initial_receipt_sha256=hashlib.sha256(INITIAL.read_bytes()).hexdigest())
        fd = os.open(RECEIPT, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as output:
            output.write(json.dumps(result, sort_keys=True) + "\n")
            output.flush()
            os.fsync(output.fileno())
        directory = os.open(STAGING, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        result["receipt_sha256"] = hashlib.sha256(RECEIPT.read_bytes()).hexdigest()
    except Exception as exc:
        result.update(status="blocked", error_class=type(exc).__name__)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "ca-365-leaf-90" else 2


if __name__ == "__main__":
    raise SystemExit(main())
