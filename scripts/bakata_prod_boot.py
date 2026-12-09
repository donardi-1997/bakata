#!/usr/bin/env python3
"""Ordered startup of the exact recovered PROD containers, not a deployer."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import bakata_prod_upstream as upstream

WP_ID = "09bda9aecb9d2a6c24a47bd1ecf50a3227f6e094bc2fe1b3b6cc2102a7924fbe"
DB_ID = "626623e443a2d81d4c87b2f96234342ff3f84dc76f37e4fb56ba8367ac231fba"
FORMAT = upstream.FORMAT[:-1] + ',"restart":{{json .HostConfig.RestartPolicy.Name}}}'
DOCKER = "/usr/bin/docker"


def command(*args, timeout=30):
    return subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=timeout)


def validate_pinned(net, wp, db):
    upstream.require(net["Name"] == upstream.NETWORK and net["Internal"] is True
                     and net["Driver"] == "bridge"
                     and len(net["IPAM"]["Config"]) == 1
                     and net["IPAM"]["Config"][0]["Subnet"] == str(upstream.SUBNET),
                     "boot-network-drift")
    upstream.require(set(net.get("Containers") or {}) <= {WP_ID, DB_ID},
                     "boot-network-members-drift")
    for row, ident, name, image, dest, vol in (
        (wp, WP_ID, upstream.WP, upstream.WP_IMAGE, "/var/www/html",
         "bakata-recovery-wp-data-v3-20261208"),
        (db, DB_ID, upstream.DB, upstream.DB_IMAGE, "/var/lib/mysql",
         "bakata-recovery-db-data-v3-20261208"),
    ):
        upstream.require(row["id"] == ident and row["name"] == "/" + name
                         and row["image"] == image and row["purpose"] == upstream.PURPOSE
                         and row["network"] == upstream.NETWORK and row["ports"] == {}
                         and row["restart"] == "no"
                         and set(row["networks"]) == {upstream.NETWORK}
                         and type(row["running"]) is bool, "boot-container-drift")
        mounts = {m["Destination"]: m for m in row["mounts"]}
        expected = {dest}
        upstream.require(len(mounts) == len(row["mounts"]), "boot-mount-duplicate")
        if name == upstream.WP:
            for relative in ("wp-content/themes/bakata", "wp-content/plugins/bakata-core"):
                path = dest + "/" + relative
                expected.add(path)
                m = mounts[path]
                upstream.require(m["Type"] == "bind"
                                 and m["Source"] == upstream.RELEASE + "/" + relative
                                 and m["RW"] is False, "boot-bind-drift")
        upstream.require(set(mounts) == expected and mounts[dest]["Type"] == "volume"
                         and mounts[dest]["Name"] == vol and mounts[dest]["RW"] is True,
                         "boot-volume-drift")
    return wp["running"], db["running"]


def inventory():
    nets = json.loads(command(DOCKER, "network", "inspect", upstream.NETWORK))
    upstream.require(len(nets) == 1, "boot-network-ambiguous")
    rows = [json.loads(command(DOCKER, "inspect", "--type=container",
                                "--format", FORMAT, ident)) for ident in (WP_ID, DB_ID)]
    return validate_pinned(nets[0], *rows)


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
    command(DOCKER, "exec", DB_ID, "healthcheck.sh", "--connect", "--innodb_initialized",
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
    wp_running, db_running = inventory()
    started = []
    try:
        if not db_running:
            command(DOCKER, "start", DB_ID, timeout=45)
            started.append(DB_ID)
        retry(database_ready)
        if not wp_running:
            command(DOCKER, "start", WP_ID, timeout=45)
            started.append(WP_ID)
        retry(wordpress_ready)
        upstream.require(inventory() == (True, True), "boot-final-drift")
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
        command(DOCKER, "stop", "--time", "20", WP_ID, timeout=35)
    if db_running:
        command(DOCKER, "stop", "--time", "30", DB_ID, timeout=45)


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
