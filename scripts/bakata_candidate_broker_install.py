#!/usr/bin/env python3
"""Install a broker runtime on the candidate without enabling any socket or timer.

No AWS calls, no credential or PKI reads, and no commerce operation. An
interrupted installation leaves a blocked state for operator reconciliation.
"""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

STAGING = Path("/var/lib/bakata/restore-staging/rehearsal-20261208")
SOURCE = STAGING / "inactive-broker-pki-source-v1"
TARGET = Path("/opt/bakata/credential-broker")
UNIT_DIRECTORY = Path("/etc/systemd/system")
RECEIPT = STAGING / "broker-inert-install-receipt.json"
FILES = {
    "scripts/research_dropi_credential_broker.py":
        "edec47aad638091aaa4ea10e52efecd46edaf60e688ad5a91f121bc079e53977",
    "infra/research-worker/systemd/bakata-credential-broker.service":
        "10d41c2c17dfdf33ded5fa4b3a5b0b8c102d213bf991678be85fc943c16afa84",
    "infra/research-worker/systemd/bakata-credential-broker.socket":
        "d7988e491b1e0dc072cc806db67e117a5e6d796b328a61c409271aba530e658e",
}
UNITS = ("bakata-credential-broker.service", "bakata-credential-broker.socket")


def checked(*args):
    p = subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=45)
    if p.returncode:
        raise RuntimeError("runtime-install-step-failed")


def require_absent(path):
    if path.exists() or path.is_symlink():
        raise ValueError("target-already-present")


def main():
    result = {"candidate": "bakata-prod-2gb", "socket_started": False,
              "service_started": False, "aws_config_installed": False,
              "commercial_activated": False}
    try:
        if os.geteuid() or Path("/proc/sys/kernel/hostname").read_text().strip() != "ip-172-26-0-229":
            raise ValueError("wrong-host")
        # Post-run verification must also establish this; never invent it.
        # A previous partial install has an explicit reconciliation receipt.
        require_absent(TARGET)
        require_absent(RECEIPT)
        for name in UNITS:
            require_absent(UNIT_DIRECTORY / name)
            if subprocess.run(["systemctl", "is-active", "--quiet", name]).returncode == 0:
                raise ValueError("unit-already-active")
        for forbidden in ("aws-config", "account.env", "no-static-credentials"):
            require_absent(Path("/etc/bakata/credential-broker") / forbidden)
        for name, expected in FILES.items():
            path = SOURCE / name
            if path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                raise ValueError("source-mismatch")
        cert = Path("/etc/bakata/credential-broker/pki/client.crt")
        if not cert.is_file() or cert.is_symlink():
            raise ValueError("missing-client-certificate")
        checked("openssl", "verify", "-partial_chain", "-purpose", "sslclient",
                "-CAfile", "/etc/bakata/credential-broker/pki/authority/ca.crt", str(cert))
        os.umask(0o077)
        if (TARGET.parent.is_symlink()
                or (TARGET.parent.exists()
                    and (not TARGET.parent.is_dir()
                         or TARGET.parent.stat().st_uid != 0
                         or stat.S_IMODE(TARGET.parent.stat().st_mode) & 0o022))):
            raise ValueError("runtime-parent-missing-or-unsafe")
        if not TARGET.parent.exists():
            opt = TARGET.parent.parent
            if opt.is_symlink() or not opt.is_dir() or opt.stat().st_uid != 0:
                raise ValueError("opt-parent-unsafe")
            TARGET.parent.mkdir(mode=0o755)
            os.chmod(TARGET.parent, 0o755)
        if not TARGET.parent.is_dir():
            raise ValueError("runtime-parent-invalid")
        temporary = tempfile.mkdtemp(prefix=".broker-", dir=TARGET.parent)
        stage = Path(temporary)
        installed = False
        try:
            checked("python3", "-m", "venv", "--without-pip", "--system-site-packages",
                    str(stage / "venv"))
            os.chmod(stage, 0o755)
            for directory in (p for p in (stage / "venv").rglob("*") if p.is_dir()):
                os.chmod(directory, 0o755)
            os.chmod(stage / "venv", 0o755)
            os.chmod(stage / "venv/pyvenv.cfg", 0o644)
            checked("runuser", "-u", "bakata-credential-broker", "--",
                    str(stage / "venv/bin/python"), "-c", "import boto3,botocore")
            program = stage / "research_dropi_credential_broker.py"
            program.write_bytes((SOURCE / "scripts/research_dropi_credential_broker.py").read_bytes())
            os.chmod(program, 0o444)
            compile(program.read_bytes(), str(program), "exec")
            os.replace(stage, TARGET)
            installed = True
        finally:
            # Once atomically moved, the runtime is not a temporary directory.
            if not installed:
                import shutil
                shutil.rmtree(stage, ignore_errors=True)
        for name in UNITS:
            source = SOURCE / "infra/research-worker/systemd" / name
            fd = os.open(UNIT_DIRECTORY / name,
                         os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
            with os.fdopen(fd, "wb") as stream:
                stream.write(source.read_bytes())
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(UNIT_DIRECTORY / name, 0o644)
        checked("systemctl", "daemon-reload")
        checked("systemd-analyze", "verify", *(str(UNIT_DIRECTORY / n) for n in UNITS))
        for name in UNITS:
            if subprocess.run(["systemctl", "is-active", "--quiet", name]).returncode == 0:
                raise ValueError("unit-unexpectedly-active")
            if subprocess.run(["systemctl", "is-enabled", "--quiet", name]).returncode == 0:
                raise ValueError("unit-unexpectedly-enabled")
        result.update(status="runtime-inert", runtime_sha256=FILES[
            "scripts/research_dropi_credential_broker.py"], units=list(UNITS))
        fd = os.open(RECEIPT, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(json.dumps(result, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        d = os.open(STAGING, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(d)
        finally:
            os.close(d)
        result["receipt_sha256"] = hashlib.sha256(RECEIPT.read_bytes()).hexdigest()
    except Exception as exc:
        result.update(status="blocked", error_class=type(exc).__name__)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "runtime-inert" else 2


if __name__ == "__main__":
    sys.exit(main())
