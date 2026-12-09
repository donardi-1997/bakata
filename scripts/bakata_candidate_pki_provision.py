#!/usr/bin/env python3
"""Bootstrap a fresh candidate-only broker CA, without AWS or service activation."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess

ROOT = Path("/etc/bakata/credential-broker")
PARENT = ROOT.parent
PKI = ROOT / "pki"
STAGING = Path("/var/lib/bakata/restore-staging/rehearsal-20261208")
SOURCE = STAGING / "inactive-broker-pki-source-v1/scripts/research_dropi_credential_pki.py"
SOURCE_SHA = "552fde9e85080cb19e9984bb635440a0b6cff20efd8e27d93dcd9d11bd7ca69b"
RECEIPT = STAGING / "credential-pki-provision-receipt.json"
NAME = "bakata-credential-broker"


def execute(argv, timeout=60):
    p = subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=timeout)
    if p.returncode:
        raise RuntimeError("step-failed:" + argv[0])


def main():
    result = {"candidate": "bakata-prod-2gb", "aws_trust_changed": False,
              "socket_started": False, "commercial_activated": False}
    try:
        if os.geteuid() or Path("/proc/sys/kernel/hostname").read_text().strip() != "ip-172-26-0-229":
            raise ValueError("wrong-candidate")
        if any(p.exists() or p.is_symlink() for p in
               (ROOT, PKI, PKI / "client.key", PKI / "client.csr",
                PKI / "client.crt", PKI / "authority", RECEIPT)):
            raise ValueError("existing-pki-or-receipt")
        parent_info = PARENT.lstat()
        if (PARENT.is_symlink() or not stat.S_ISDIR(parent_info.st_mode)
                or parent_info.st_uid != 0 or parent_info.st_gid != 0
                or stat.S_IMODE(parent_info.st_mode) != 0o700
                or any(PARENT.iterdir())):
            raise ValueError("private-parent-not-empty-or-unsafe")
        if not SOURCE.is_file() or hashlib.sha256(SOURCE.read_bytes()).hexdigest() != SOURCE_SHA:
            raise ValueError("source-digest-drift")
        if Path("/etc/systemd/system/bakata-credential-broker.socket").exists():
            raise ValueError("broker-socket-already-installed")
        for args in (("getent", "group", NAME), ("getent", "passwd", NAME)):
            if subprocess.run(args, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode == 0:
                raise ValueError("existing-broker-identity")
        execute(["groupadd", "--system", NAME])
        execute(["useradd", "--system", "--no-create-home", "--shell",
                 "/usr/sbin/nologin", "--gid", NAME, NAME])
        group = subprocess.run(["getent", "group", NAME], capture_output=True,
                               check=True, text=True).stdout.strip().split(":")
        user = subprocess.run(["getent", "passwd", NAME], capture_output=True,
                              check=True, text=True).stdout.strip().split(":")
        gid = int(group[2])
        if int(user[2]) == 0 or int(user[3]) != gid:
            raise ValueError("broker-identity-drift")
        os.umask(0o077)
        # The empty parent needs traversal by the dedicated broker UID.
        # 0711 permits traversal, not directory listing; the child and
        # authority retain group-only and root-only access respectively.
        os.chmod(PARENT, 0o711)
        ROOT.mkdir(mode=0o700)
        os.chown(ROOT, 0, gid)
        os.chmod(ROOT, 0o750)
        PKI.mkdir(mode=0o700)
        os.chown(PKI, 0, gid)
        os.chmod(PKI, 0o750)
        key, csr = PKI / "client.key", PKI / "client.csr"
        execute(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt",
                 "rsa_keygen_bits:3072", "-out", str(key)])
        os.chown(key, 0, gid)
        os.chmod(key, 0o440)
        execute(["openssl", "req", "-new", "-sha256", "-key", str(key),
                 "-subj", "/CN=bakata-prod-dropi-credential-broker",
                 "-out", str(csr)])
        os.chown(csr, 0, 0)
        os.chmod(csr, 0o444)
        execute(["python3", str(SOURCE), "bootstrap"])
        ca, cert, public_ca = PKI / "authority/ca.key", PKI / "client.crt", PKI / "authority/ca.crt"
        if not (stat.S_IMODE(ca.stat().st_mode) == 0o400
                and ca.stat().st_uid == ca.stat().st_gid == 0
                and stat.S_IMODE(key.stat().st_mode) == 0o440
                and key.stat().st_gid == gid
                and stat.S_IMODE(cert.stat().st_mode) == 0o440
                and cert.stat().st_gid == gid):
            raise ValueError("pki-ownership-or-mode-drift")
        execute(["openssl", "verify", "-partial_chain", "-purpose", "sslclient",
                 "-CAfile", str(public_ca), str(cert)])
        fingerprint = subprocess.run(
            ["openssl", "x509", "-in", str(public_ca), "-noout", "-fingerprint", "-sha256"],
            capture_output=True, check=True, text=True).stdout.strip().split("=", 1)[1].replace(":", "").lower()
        expiry = subprocess.run(
            ["openssl", "x509", "-in", str(cert), "-noout", "-enddate"],
            capture_output=True, check=True, text=True).stdout.strip().removeprefix("notAfter=")
        result.update(status="private-pki-prepared", ca_fingerprint_sha256=fingerprint,
                      client_expires_utc=expiry, ca_key_root_only=True,
                      client_key_broker_group_only=True, trust_anchor_not_updated=True)
        fd = os.open(RECEIPT, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(json.dumps(result, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        directory = os.open(RECEIPT.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        result["receipt_sha256"] = hashlib.sha256(RECEIPT.read_bytes()).hexdigest()
    except Exception as exc:
        result.update(status="blocked", error_class=type(exc).__name__)
    print(json.dumps(result, sort_keys=True), flush=True)
    return 0 if result["status"] == "private-pki-prepared" else 2


if __name__ == "__main__":
    raise SystemExit(main())
