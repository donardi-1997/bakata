#!/usr/bin/env python3
"""Read-only boot readmission preflight for the effective production host.

Observes host identity, admitted runtime, WordPress mount, database volume,
Docker engine identity, boot units, permanent stop intents and policy state.
It never installs, enables or starts anything.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess

from intelligence import production_host, reader_admission
from intelligence.wordpress_runtime import select_wordpress_container

BASE = Path("/var/lib/bakata-research")
BOOT_ROOT = Path("/opt/bakata/research-boot")
ENGINE = Path("/var/lib/docker/engine-id")
POLICY = Path("/etc/bakata/research/catalog-census-policy.json")
UNITS = ("bakata-guarded-boot-stop.service", "bakata-live-egress-stop.service",
         "bakata-guarded-boot-recovery.service")
STOPS = ("live-egress", "live-egress-pages-4-13", "live-egress-pages-5-13")
SCHEMA = "bakata-boot-readmission-preflight-v1"


def command(*args):
    return subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=20).decode().strip()


def docker_inventory(run=command):
    identifiers = [line for line in
                   run("/usr/bin/docker", "ps", "--quiet", "--no-trunc").splitlines() if line]
    if not identifiers or len(set(identifiers)) != len(identifiers):
        raise ValueError("Ambiguous running container inventory")
    return {ident: json.loads(run("/usr/bin/docker", "inspect", "--format",
                                 "{{json .Mounts}}", ident))
            for ident in identifiers}


def database_container(mounts):
    """Exactly one running container owns a writable MariaDB data volume."""
    if not isinstance(mounts, dict):
        raise ValueError("Container inventory required")
    matches = []
    for ident, items in mounts.items():
        if not isinstance(ident, str) or not isinstance(items, list):
            raise ValueError("Invalid container inventory")
        for mount in items:
            if (isinstance(mount, dict) and mount.get("Type") == "volume"
                    and mount.get("Destination") == "/var/lib/mysql"
                    and mount.get("RW") is True):
                matches.append(ident)
                break
    if len(matches) != 1:
        raise ValueError("Exactly one MariaDB data-volume container required")
    return matches[0]


def unit_state(name, run=command):
    text = run("/usr/bin/systemctl", "show", name, "-p", "LoadState",
               "-p", "ActiveState", "-p", "UnitFileState")
    values = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    return {"load": values.get("LoadState"), "active": values.get("ActiveState"),
            "enabled": values.get("UnitFileState")}


def evaluate(*, hostname, admission, engine, mounts, units, base, boot_root, policy):
    """Pure assessment of observed state; no mutation and no authorization."""
    blocked = []
    if not isinstance(engine, str) or re.fullmatch(r"[0-9a-f-]{36}", engine) is None:
        blocked.append("engine-identity-invalid")
    release = Path(admission["composite_runtime"]["manifest"]).parent
    try:
        wordpress = select_wordpress_container(mounts, release)
    except ValueError:
        wordpress = None
        blocked.append("wordpress-discovery-not-unique")
    try:
        database = database_container(mounts)
    except ValueError:
        database = None
        blocked.append("database-discovery-not-unique")
    if not Path(boot_root).is_dir():
        blocked.append("boot-runtime-missing")
    for name in UNITS:
        state = units.get(name) or {}
        if state.get("load") != "loaded":
            blocked.append("boot-unit-missing:"+name)
        elif state.get("active") != "inactive":
            blocked.append("boot-unit-active:"+name)
    for name in STOPS:
        if not (Path(base)/name/"current.json").is_file():
            blocked.append("permanent-stop-missing:"+name)
    if not isinstance(policy, dict):
        blocked.append("policy-missing")
    elif policy.get("approved") is not False:
        blocked.append("policy-already-approved")
    egress_installed = (units.get("bakata-live-egress-stop.service") or {}).get("load") == "loaded"
    return {"schema": SCHEMA, "host": hostname,
            "runtime": admission["composite_runtime"]["sha256"],
            "wordpress": wordpress, "database": database, "engine": engine,
            "units": units, "blocked": blocked, "ready": blocked == [],
            "legacy_preflight_compatible": not egress_installed,
            "installation_authorized": False, "activation": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("Root required for private state reads")
    admission = reader_admission.read()
    policy = json.loads(POLICY.read_text()) if POLICY.is_file() else None
    result = evaluate(hostname=production_host.verify()["hostname"],
                      admission=admission, engine=ENGINE.read_text().strip(),
                      mounts=docker_inventory(),
                      units={name: unit_state(name) for name in UNITS},
                      base=BASE, boot_root=BOOT_ROOT, policy=policy)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
