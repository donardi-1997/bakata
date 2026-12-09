#!/usr/bin/env python3
"""Resolve only the reviewed, isolated WordPress instance for the local proxy.

The resolver is a root oneshot, not a Docker API for the network-facing
process. It never reads container environments or credential files.
"""
import ipaddress
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile

HOST = "ip-172-26-0-229"
WP = "bakata-recovery-wp-v3-20261208"
DB = "bakata-recovery-db-v3-20261208"
NETWORK = "bakata-recovery-internal-v3-20261208"
SUBNET = ipaddress.ip_network("172.20.0.0/16")
WP_IMAGE = "wordpress@sha256:5514072bf6fadd563e98959724880fbc0afb99455a8644e878d373aabf7706d5"
DB_IMAGE = "mariadb@sha256:3142de550b6cd60c30636e2b260eb2f923fe10a5675e88dc86a8ea09eacda8c5"
RELEASE = "/srv/bakata/releases/ee6bccce3425ece18f3a9e4f3415e0e05377e47c-80a3c10a5b5dcb4a9a83b55a69d8d766e05e41496e70a923a7ee9e1d92ab73bc"
STATE = Path("/run/bakata-wordpress-upstream")
PURPOSE = "isolated-wp-recovery"
FORMAT = ('{"id":{{json .Id}},"name":{{json .Name}},'
          '"image":{{json .Config.Image}},'
          '"purpose":{{json (index .Config.Labels "bakata.purpose")}},'
          '"running":{{json .State.Running}},'
          '"network":{{json .HostConfig.NetworkMode}},'
          '"ports":{{json .HostConfig.PortBindings}},'
          '"networks":{{json .NetworkSettings.Networks}},'
          '"mounts":{{json .Mounts}}}')


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def resolve(net, wp, db):
    """Pure validator: inventory is not an authorization or live attestation."""
    require(net["Name"] == NETWORK and net["Internal"] is True
            and net["Driver"] == "bridge", "unexpected-network")
    require(len(net["IPAM"]["Config"]) == 1
            and net["IPAM"]["Config"][0]["Subnet"] == str(SUBNET),
            "unexpected-subnet")
    endpoints = net["Containers"]
    require(wp["id"] != db["id"] and set(endpoints) == {wp["id"], db["id"]},
            "unexpected-network-members")
    addresses = []
    for row, name, image, volume, dest in (
            (wp, WP, WP_IMAGE, "bakata-recovery-wp-data-v3-20261208", "/var/www/html"),
            (db, DB, DB_IMAGE, "bakata-recovery-db-data-v3-20261208", "/var/lib/mysql")):
        require(row["name"] == "/" + name and row["image"] == image
                and row["purpose"] == PURPOSE and row["running"] is True
                and row["network"] == NETWORK and row["ports"] == {}
                and set(row["networks"]) == {NETWORK}, "unexpected-container")
        binding = row["networks"][NETWORK]
        ip = ipaddress.ip_address(binding["IPAddress"])
        require(ip.version == 4 and ip in SUBNET
                and ip not in (SUBNET.network_address, SUBNET.broadcast_address)
                and binding["NetworkID"] == net["Id"]
                and endpoints[row["id"]]["Name"] == name
                and ipaddress.ip_interface(endpoints[row["id"]]["IPv4Address"]).ip == ip,
                "unexpected-endpoint")
        addresses.append(ip)
        mounts = {m["Destination"]: m for m in row["mounts"]}
        require(len(mounts) == len(row["mounts"]), "duplicate-mount")
        expected = {dest}
        if name == WP:
            for relative in ("wp-content/themes/bakata", "wp-content/plugins/bakata-core"):
                path = dest + "/" + relative
                expected.add(path)
                m = mounts[path]
                require(m["Type"] == "bind" and m["Source"] == RELEASE + "/" + relative
                        and m["RW"] is False, "immutable-mount-drift")
        require(set(mounts) == expected and mounts[dest]["Type"] == "volume"
                and mounts[dest]["Name"] == volume, "volume-drift")
    require(addresses[0] != addresses[1], "duplicate-ip")
    return str(addresses[0]) + ":80"


def inspect():
    raw = subprocess.check_output(
        ["/usr/bin/docker", "network", "inspect", NETWORK], timeout=10)
    nets = json.loads(raw)
    require(len(nets) == 1, "ambiguous-network")
    rows = []
    for name in (WP, DB):
        rows.append(json.loads(subprocess.check_output(
            ["/usr/bin/docker", "inspect", "--type=container", "--format", FORMAT, name],
            timeout=10)))
    return resolve(nets[0], *rows)


def main():
    require(os.geteuid() == 0 and Path("/proc/sys/kernel/hostname").read_text().strip() == HOST,
            "wrong-host")
    state = STATE.lstat()
    require(stat.S_ISDIR(state.st_mode) and state.st_uid == 0
            and not state.st_mode & 0o022, "unsafe-runtime-directory")
    endpoint = inspect()
    fd, temporary = tempfile.mkstemp(prefix=".endpoint-", dir=STATE)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write("BAKATA_UPSTREAM=" + endpoint + "\n")
            stream.flush()
            os.fchmod(stream.fileno(), 0o644)
            os.fsync(stream.fileno())
        os.replace(temporary, STATE / "endpoint.env")
        directory = os.open(STATE, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    print("wordpress-upstream-resolved")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        print("wordpress-upstream-blocked")
        raise SystemExit(2)
