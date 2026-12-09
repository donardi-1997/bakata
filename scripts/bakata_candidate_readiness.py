#!/usr/bin/env python3
"""Read-only candidate inventory, never an installation or approval gate.

This tool deliberately reports BLOCKED until a separate reviewed installer
and operator-authorized cutover exist. It does not read credentials, customer
data, order tables, TLS keys, or backup contents.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import bakata_candidate_wp_drill as wp

UNITS = ("nginx", "bakata-credential-broker.socket",
         "bakata-credential-pki-renew.timer", "bakata-backup.timer",
         "bakata-control-host.timer", "bakata-catalog-census.timer")
RECEIPT = Path("/var/lib/bakata/production/activation-receipt.json")
CERT = Path("/etc/letsencrypt/live/bakata.store/fullchain.pem")


def docker(name):
    p = subprocess.run(["docker", "inspect", name], capture_output=True, timeout=10)
    if p.returncode:
        return None
    rows = json.loads(p.stdout)
    return rows[0] if isinstance(rows, list) and len(rows) == 1 else None


def unit(name):
    p = subprocess.run(
        ["systemctl", "show", name, "--property=LoadState,ActiveState,UnitFileState",
         "--no-pager"], capture_output=True, text=True, timeout=10)
    if p.returncode:
        return {"loaded": False, "active": False, "enabled": False}
    observed = dict(line.split("=", 1) for line in p.stdout.splitlines() if "=" in line)
    return {"loaded": observed.get("LoadState") == "loaded",
            "active": observed.get("ActiveState") == "active",
            "enabled": observed.get("UnitFileState") == "enabled"}


def isolated(info, network):
    return bool(info and info.get("State", {}).get("Running")
                and info.get("HostConfig", {}).get("NetworkMode") == network
                and info["HostConfig"].get("PortBindings") == {}
                and info.get("Config", {}).get("Labels", {}).get("bakata.purpose")
                == "isolated-wp-recovery")


def evaluate(checks):
    """A rehearsal must never be interpreted as an authorized activation."""
    required = ("wp_isolated", "db_isolated", "internal_network",
                "immutable_mounts", "candidate_receipt_present",
                "tls_chain_present", "nginx_active", "broker_socket_active",
                "backup_timer_active", "control_host_timer_active")
    return {"schema": "bakata-candidate-readiness-v1",
            "candidate": "bakata-prod-2gb",
            "checks": {key: checks.get(key) is True for key in required},
            "status": "blocked",
            "deployment_authorized": False,
            "production_activated": False,
            "cutover_approved": False}


def main():
    if (os.geteuid() or Path("/proc/sys/kernel/hostname").read_text().strip()
            != "ip-172-26-0-229"):
        print(json.dumps({"schema": "bakata-candidate-readiness-v1",
                          "status": "blocked", "reason": "wrong-candidate"}))
        return 2
    n = subprocess.run(["docker", "network", "inspect", wp.NETWORK],
                       capture_output=True, timeout=10)
    network = (json.loads(n.stdout)[0] if n.returncode == 0 else {})
    mounts = False
    try:
        mounts = wp.check_mounts() == 2
    except (KeyError, ValueError, RuntimeError):
        pass
    services = {name: unit(name) for name in UNITS}
    checks = {
        "wp_isolated": isolated(docker(wp.WP), wp.NETWORK),
        "db_isolated": isolated(docker(wp.DB), wp.NETWORK),
        "internal_network": network.get("Internal") is True,
        "immutable_mounts": mounts,
        "candidate_receipt_present": RECEIPT.is_file(),
        "tls_chain_present": CERT.is_file(),
        "nginx_active": services["nginx"]["active"],
        "broker_socket_active": services["bakata-credential-broker.socket"]["active"],
        "backup_timer_active": services["bakata-backup.timer"]["active"],
        "control_host_timer_active": services["bakata-control-host.timer"]["active"],
    }
    result = evaluate(checks)
    result["commercial_automation_inactive"] = (
        not services["bakata-catalog-census.timer"]["active"])
    print(json.dumps(result, sort_keys=True))
    return 2  # A read-only inventory cannot issue an installation receipt.


if __name__ == "__main__":
    sys.exit(main())
