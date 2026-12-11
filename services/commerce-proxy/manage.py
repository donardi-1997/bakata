"""Idempotent namespace-scoped lifecycle. Never changes AWS or host firewall.

Expects a pre-provisioned secret directory and immutable local image ID/digest.
Does not configure WordPress HTTP integration: that is a separately gated step.
"""
import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import time

HERE = Path(__file__).resolve().parent
PROJECT = "bakata-commerce-proxy"


def docker(*args):
    return subprocess.check_output(["docker", *args], timeout=90).decode()


def inspect(kind, name):
    return json.loads(docker(kind, "inspect", name))[0]


def validate_wp(name):
    wp = inspect("container", name)
    if not wp["State"]["Running"]:
        raise ValueError("WordPress is not running")
    for network in wp["NetworkSettings"]["Networks"]:
        if not inspect("network", network)["Internal"]:
            raise ValueError("WordPress has a non-internal network: refuse installation")
    return wp


def wait_gateway_ready(gateway, timeout=90):
    """Require a running, healthy gateway with an installed guard before attachment."""
    if not gateway:
        raise RuntimeError("gateway container missing")
    deadline = time.monotonic() + timeout
    while True:
        state = inspect("container", gateway)["State"]
        if not state.get("Running") or state.get("Restarting"):
            raise RuntimeError("gateway not running")
        if state.get("Health", {}).get("Status") == "healthy":
            docker("exec", gateway, "nft", "list", "table", "inet", "commerce")
            # Docker health is periodic; check freshness again immediately.
            docker("exec", gateway, "/usr/bin/python3", "/opt/commerce/gateway.py", "--health")
            return
        if time.monotonic() >= deadline:
            raise RuntimeError("gateway readiness timeout; WordPress not attached")
        time.sleep(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install", "uninstall", "status"])
    parser.add_argument("--wordpress", required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--secrets", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--approved-sha", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", args.approved_sha):
        parser.error("approved SHA must identify the reviewed commit")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=HERE).decode().strip()
    if args.approved_sha != head:
        raise ValueError("reviewed SHA differs from checkout")
    if not re.fullmatch(r"(sha256:[0-9a-f]{64}|[a-zA-Z0-9./_-]+@sha256:[0-9a-f]{64})", args.image):
        raise ValueError("immutable image required")
    os.environ["COMMERCE_IMAGE"] = args.image
    os.environ["COMMERCE_SECRETS_DIR"] = str(args.secrets.resolve())
    compose = ["compose", "-f", str(HERE / "compose.yaml"), "-p", PROJECT]
    if args.action == "status":
        print(docker(*compose, "ps", "--format", "json"))
        return
    args.evidence.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.action == "uninstall":
        # Cut egress BEFORE removing client path. No DB/config/ruleset restore.
        docker(*compose, "stop")
        wp = inspect("container", args.wordpress)
        if "bakata-commerce-app" in wp["NetworkSettings"]["Networks"]:
            docker("network", "disconnect", "bakata-commerce-app", args.wordpress)
        docker(*compose, "down")
        print(json.dumps({"state": "removed", "http_integration_requires_separate_rollback": True}))
        return
    wp = validate_wp(args.wordpress)
    for name in ["proxy.pem", "proxy.key", "proxy-users"]:
        path = args.secrets / name
        if not path.is_file():
            raise ValueError("missing secret file: " + name)
        if os.name != "nt" and path.stat().st_mode & 0o007:
            raise ValueError("secret accessible to other users: " + name)
    # Refuse overlapping networks except this project's existing app network.
    for network in docker("network", "ls", "-q").split():
        value = inspect("network", network)
        if value["Name"] == "bakata-commerce-app":
            if value.get("Labels", {}).get("com.docker.compose.project") != PROJECT:
                raise ValueError("app network not owned by commerce project")
            continue
        for config in value.get("IPAM", {}).get("Config") or []:
            if config.get("Subnet") and ipaddress.ip_network(config["Subnet"]).version == 4 and ipaddress.ip_network(config["Subnet"]).overlaps(
                    ipaddress.ip_network("172.30.246.0/28")):
                raise ValueError("commercial subnet overlaps existing network")
    receipt = args.evidence / "before.json"
    if not receipt.exists():
        receipt.write_text(json.dumps({
            "wordpress_id": wp["Id"],
            "network_names": sorted(wp["NetworkSettings"]["Networks"]),
            "approved_sha": head, "image": args.image,
            "config_sha256": hashlib.sha256((HERE / "compose.yaml").read_bytes()).hexdigest(),
        }, indent=2))
        os.chmod(receipt, 0o600)
    docker(*compose, "up", "-d", "--no-build", "--pull", "never")
    # Do not connect WordPress until the guarded gateway has been inspected.
    gateway = docker(*compose, "ps", "-q", "gateway").strip()
    wait_gateway_ready(gateway)
    # Re-read WP topology after waiting; don't attach a replaced/reconfigured client.
    current = validate_wp(args.wordpress)
    if current["Id"] != wp["Id"]:
        raise RuntimeError("WordPress identity changed during gateway startup")
    if "bakata-commerce-app" not in current["NetworkSettings"]["Networks"]:
        docker("network", "connect", "--ip", "172.30.246.3",
               "bakata-commerce-app", args.wordpress)
    print(json.dumps({"state": "installed_network_only", "gateway": gateway,
                      "wordpress_internal_only": True, "http_enabled": False}))


if __name__ == "__main__":
    main()
