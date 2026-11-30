"""Exact-version AWS package reader and mTLS client for the synthetic worker.

The worker has a distinct secret binding from the proxy. This module never
accepts proxy-role descriptors and never returns package bytes to its caller.
"""
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
import re
import ssl
from pathlib import Path
import time

from .research_mtls_package import MAX_RAW, descriptor, materialize
from .research_secret_stages import has_exact_current_stage


_ARN = re.compile(
    r"arn:aws:secretsmanager:us-east-1:([0-9]{12}):secret:"
    r"bakata/research/fixture/(fixture-[a-z0-9-]{1,40})/worker-[A-Za-z0-9]{6}$"
)
_VERSION = re.compile(r"[A-Za-z0-9-]{32,64}$")


def secrets_manager_client():
    """Create one regional SDK client with a single bounded API attempt."""
    import boto3
    from botocore.config import Config

    return boto3.client(
        "secretsmanager",
        region_name="us-east-1",
        config=Config(
            connect_timeout=3,
            read_timeout=5,
            retries={"total_max_attempts": 1, "mode": "standard"},
        ),
    )


@dataclass(frozen=True, slots=True)
class WorkerPackageBinding:
    arn: str
    version: str
    account: str
    package: dict

    def __post_init__(self):
        match = _ARN.fullmatch(self.arn) if isinstance(self.arn, str) else None
        if (
            match is None
            or match.group(1) != self.account
            or not isinstance(self.version, str)
            or _VERSION.fullmatch(self.version) is None
        ):
            raise ValueError("Invalid pinned worker package binding")
        if (
            not isinstance(self.package, dict)
            or self.package.get("role") != "worker"
            or self.package.get("run") != match.group(2)
        ):
            raise ValueError("Invalid worker package scope")


def read_and_materialize(client, binding, root, *, clock):
    """Read exactly one current, pinned worker package and materialize it."""
    if not isinstance(binding, WorkerPackageBinding):
        raise ValueError("Explicit worker package binding required")
    try:
        package = descriptor(binding.package, now=int(clock()))
        response = client.get_secret_value(
            SecretId=binding.arn,
            VersionId=binding.version,
            VersionStage="AWSCURRENT",
        )
        if not isinstance(response, dict):
            raise ValueError()
        raw = response.get("SecretString")
        if (
            response.get("ARN") != binding.arn
            or response.get("VersionId") != binding.version
            or not has_exact_current_stage(response)
            or "SecretBinary" in response
            or not isinstance(raw, str)
            or not 0 < len(raw.encode("utf-8")) <= MAX_RAW
        ):
            raise ValueError()
        return materialize(raw.encode("utf-8"), package, root, clock=clock)
    except Exception:
        raise ValueError("Pinned worker package unavailable; stop without retry") from None


def client_context(root, package, *, now):
    """Build strict worker TLS context from its private, verified package."""
    checked = descriptor(package, now=now)
    if checked["role"] != "worker":
        raise ValueError("Worker package required")
    root = Path(root)
    peer_file = root / "bundle" / "peer.txt"
    peer = peer_file.read_text(encoding="ascii").strip()
    if peer != checked["peer"]:
        raise ValueError("Worker proxy hostname mismatch")
    context = ssl.create_default_context(
        ssl.Purpose.SERVER_AUTH, cafile=str(root / "bundle" / "ca.pem")
    )
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_cert_chain(
        certfile=str(root / "bundle" / "leaf.pem"),
        keyfile=str(root / "bundle" / "leaf.key"),
    )
    return context, peer


def verify_proxy_pin(tls_socket, expected_sha256):
    """Require the exact proxy leaf certificate pin after strict TLS validation."""
    if not isinstance(expected_sha256, str) or not re.fullmatch(
        r"[0-9a-f]{64}", expected_sha256
    ):
        raise ValueError("Invalid proxy certificate pin")
    certificate = tls_socket.getpeercert(binary_form=True)
    actual = hashlib.sha256(certificate or b"").hexdigest()
    if not hmac.compare_digest(actual, expected_sha256):
        raise ValueError("Proxy certificate pin mismatch")
    return True


async def open_proxy_connection(host, port, root, package, *, clock=time.time):
    """Open verified mTLS to the descriptor-bound proxy, then enforce its DER pin."""
    import asyncio

    checked = descriptor(package, now=int(clock()))
    if checked["role"] != "worker" or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid worker proxy target")
    context, expected_host = client_context(root, checked, now=int(clock()))
    if host != expected_host:
        raise ValueError("Worker proxy hostname mismatch")
    reader, writer = await asyncio.open_connection(
        host, port, ssl=context, server_hostname=expected_host
    )
    try:
        tls_socket = writer.get_extra_info("ssl_object")
        if tls_socket is None:
            raise ValueError("TLS connection required")
        verify_proxy_pin(tls_socket, checked["leaf_sha256"])
        return reader, writer
    except Exception:
        writer.close()
        await writer.wait_closed()
        raise


def run_from_environment():
    """Materialize the task-bound worker package before starting coordination."""
    from .research_worker import main as worker_main

    if os.environ.get("BAKATA_WORKER_PACKAGE_ENABLED") != "true":
        worker_main()
        return
    try:
        account = os.environ["BAKATA_WORKER_PACKAGE_ACCOUNT"]
        arn = os.environ["BAKATA_WORKER_PACKAGE_ARN"]
        version = os.environ["BAKATA_WORKER_PACKAGE_VERSION"]
        package = json.loads(os.environ["BAKATA_WORKER_PACKAGE_DESCRIPTOR"])
        root = Path(os.environ["BAKATA_WORKER_PACKAGE_ROOT"])
        run = os.environ["BAKATA_RESEARCH_RUN"]
        until = int(os.environ["BAKATA_RESEARCH_UNTIL"])
        binding = WorkerPackageBinding(arn, version, account, package)
        if package.get("run") != run or package.get("until") != until:
            raise ValueError()
        read_and_materialize(
            secrets_manager_client(), binding, root, clock=time.time
        )
        client_context(root, package, now=int(time.time()))
        bundle = root / "bundle"
        os.environ.update({
            "BAKATA_WORKER_MTLS_ENABLED": "1",
            "BAKATA_WORKER_CERT_FILE": str(bundle / "leaf.pem"),
            "BAKATA_WORKER_KEY_FILE": str(bundle / "leaf.key"),
            "BAKATA_WORKER_CA_FILE": str(bundle / "ca.pem"),
            "BAKATA_WORKER_PROXY_HOST": package["peer"],
            "BAKATA_WORKER_PROXY_PIN": package["leaf_sha256"],
        })
    except Exception:
        raise SystemExit("Pinned worker bootstrap blocked; no retry") from None
    worker_main()


if __name__ == "__main__":
    run_from_environment()
