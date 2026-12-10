#!/usr/bin/env python3
"""Read-only boot readmission preflight for the effective production host.

Observes host identity, admitted runtime, WordPress mount, database volume,
Docker engine identity, boot units, permanent stop intents and policy state.
It never installs, enables or starts anything.
"""
import argparse
import json
import os
import subprocess

from intelligence import production_host, reader_admission
from intelligence.boot_preflight import (BASE, BOOT_ROOT, ENGINE, POLICY, SCHEMA,
                                         UNITS, evaluate)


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


def unit_state(name, run=command):
    text = run("/usr/bin/systemctl", "show", name, "-p", "LoadState",
               "-p", "ActiveState", "-p", "UnitFileState")
    values = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    return {"load": values.get("LoadState"), "active": values.get("ActiveState"),
            "enabled": values.get("UnitFileState")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", action="store_true", help="Print the output schema name")
    args = parser.parse_args()
    if args.schema:
        print(SCHEMA)
        return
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
