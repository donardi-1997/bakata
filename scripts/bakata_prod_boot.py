#!/usr/bin/env python3
"""Ordered startup of the exact recovered PROD containers, not a deployer."""
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import time

import bakata_prod_upstream as upstream

FORMAT = upstream.FORMAT[:-1] + ',"restart":{{json .HostConfig.RestartPolicy.Name}}}'
DOCKER = "/usr/bin/docker"


def command(*args, timeout=30):
    return subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=timeout)


def validate_pinned(net, wp, db, release, commerce=None):
    release = PurePosixPath(str(release))
    upstream.require(net["Name"] == upstream.NETWORK and net["Internal"] is True
                     and net["Driver"] == "bridge"
                     and len(net["IPAM"]["Config"]) == 1
                     and net["IPAM"]["Config"][0]["Subnet"] == str(upstream.SUBNET),
                     "boot-network-drift")
    upstream.require(wp["id"] != db["id"]
                     and set(net.get("Containers") or {}) <= {wp["id"], db["id"]},
                     "boot-network-members-drift")
    for row, name, image, dest, vol in (
        (wp, upstream.WP, upstream.WP_IMAGE, "/var/www/html", upstream.WP_VOLUME),
        (db, upstream.DB, upstream.DB_IMAGE, "/var/lib/mysql", upstream.DB_VOLUME),
    ):
        upstream.require(row["name"] == "/" + name
                         and row["image"] == image and row["purpose"] == upstream.PURPOSE
                         and row["network"] == upstream.NETWORK
                         and row["ports"] in ((upstream.WP_PORTS if name == upstream.WP else upstream.DB_PORTS), {}, None)
                         and row["restart"] in ("no", "unless-stopped")
                         and type(row["running"]) is bool, "boot-container-drift")
        attached = upstream.require_network_profile(row["networks"],
                                                    live=row["running"])
        if name == upstream.WP:
            upstream.require((commerce is not None) == attached,
                             "boot-commerce-network-missing" if attached
                             else "boot-commerce-network-drift")
            if attached:
                upstream.require_commerce_network(commerce)
                upstream.require_commerce_endpoint(
                    commerce, row["id"], row["networks"][upstream.COMMERCE.network],
                    live=row["running"])
        else:
            upstream.require(not attached, "boot-container-drift")
        mounts = {m["Destination"]: m for m in row["mounts"]}
        expected = {dest}
        upstream.require(len(mounts) == len(row["mounts"]), "boot-mount-duplicate")
        if name == upstream.WP:
            for relative in upstream.CODE_MOUNTS:
                path = dest + "/" + relative
                expected.add(path)
                m = mounts[path]
                upstream.require(m["Type"] == "bind"
                                 and m["Source"] == str(release / relative)
                                 and m["RW"] is False, "boot-bind-drift")
            for relative in upstream.OPTIONAL_MOUNTS:
                path = dest + "/" + relative
                if path in mounts:
                    expected.add(path)
                    m = mounts[path]
                    upstream.require(m["Type"] == "bind"
                                     and m["Source"] == str(release / relative)
                                     and m["RW"] is False, "boot-bind-drift")
            commerce_mount = upstream.COMMERCE.mount_target in mounts
            if row["running"]:
                upstream.require(commerce_mount == attached, "boot-commerce-mount-drift")
            else:
                # A stopped endpoint may be gone from the live inspect while
                # the saved mount remains; it is still validated exactly.
                upstream.require(not attached or commerce_mount,
                                 "boot-commerce-mount-drift")
            if commerce_mount:
                expected.add(upstream.COMMERCE.mount_target)
                upstream.require_commerce_mount(mounts[upstream.COMMERCE.mount_target])
        upstream.require(set(mounts) == expected and mounts[dest]["Type"] == "volume"
                         and mounts[dest]["Name"] == vol and mounts[dest]["RW"] is True,
                         "boot-volume-drift")
    return wp["running"], db["running"]


def inventory(release=None):
    resolved = upstream.resolve_release()
    if release is not None and resolved != Path(release):
        raise ValueError("boot-release-changed")
    nets = json.loads(command(DOCKER, "network", "inspect", upstream.NETWORK))
    upstream.require(len(nets) == 1, "boot-network-ambiguous")
    rows = [json.loads(command(DOCKER, "inspect", "--type=container",
                                "--format", FORMAT, name)) for name in (upstream.WP, upstream.DB)]
    commerce = None
    if upstream.COMMERCE.network in (rows[0].get("networks") or {}):
        attached = json.loads(command(DOCKER, "network", "inspect",
                                      upstream.COMMERCE.network))
        upstream.require(len(attached) == 1, "boot-commerce-network-ambiguous")
        commerce = attached[0]
    return validate_pinned(nets[0], *rows, resolved, commerce)


def retry(check, seconds=60):
    deadline = time.monotonic() + seconds
    while True:
        try:
            if check():
                return
        except (subprocess.SubprocessError, OSError, ValueError, KeyError):
            pass
        if time.monotonic() >= deadline:
            raise RuntimeError("boot-readiness-timeout")
        time.sleep(2)


def database_ready():
    command(DOCKER, "exec", upstream.DB, "healthcheck.sh", "--connect", "--innodb_initialized",
            timeout=8)
    return True


def wordpress_ready():
    endpoint = upstream.inspect()
    code = command("/usr/bin/curl", "--noproxy", "*", "--max-time", "8",
                   "--silent", "--show-error", "--output", "/dev/null",
                   "--write-out", "%{http_code}", "--header", "Host: bakata.store",
                   "--header", "X-Forwarded-Proto: https", "http://" + endpoint + "/",
                   timeout=10)
    return code == b"200"


def start():
    release = upstream.resolve_release()
    wp_running, db_running = inventory(release)
    started = []
    try:
        if not db_running:
            command(DOCKER, "start", upstream.DB, timeout=45)
            started.append(upstream.DB)
        retry(database_ready)
        if not wp_running:
            command(DOCKER, "start", upstream.WP, timeout=45)
            started.append(upstream.WP)
        retry(wordpress_ready)
        upstream.require(inventory(release) == (True, True), "boot-final-drift")
    except Exception:
        for ident in reversed(started):
            try:
                command(DOCKER, "stop", "--time", "20", ident, timeout=35)
            except subprocess.SubprocessError:
                print("boot-rollback-incomplete", file=sys.stderr)
        raise


def stop():
    wp_running, db_running = inventory()
    if wp_running:
        command(DOCKER, "stop", "--time", "20", upstream.WP, timeout=35)
    if db_running:
        command(DOCKER, "stop", "--time", "30", upstream.DB, timeout=45)


def main():
    upstream.require(os.geteuid() == 0 and
                     Path("/proc/sys/kernel/hostname").read_text().strip() == upstream.HOST,
                     "wrong-host")
    upstream.require(len(sys.argv) == 2 and sys.argv[1] in ("start", "stop"), "wrong-operation")
    (start if sys.argv[1] == "start" else stop)()
    print("production-runtime-" + sys.argv[1] + "-pass")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("production-runtime-blocked", file=sys.stderr)
        raise SystemExit(2)
