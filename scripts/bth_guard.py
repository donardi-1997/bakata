#!/usr/bin/env python3
"""Validate resolved Compose scope before touching synthetic store containers."""
import json
from pathlib import Path
import re
import sys

PREFIX = re.compile(r"bth-[0-9]+-[0-9]+-(src|a|b)")
DIGEST = re.compile(r"[\w./:-]+@sha256:[0-9a-f]{64}")


def validate(config, project, root, clone):
    if not PREFIX.fullmatch(project) or config.get("name") != project:
        raise ValueError("unexpected project")
    services = config["services"]
    if set(services) != {"db", "wordpress", "cli"}:
        raise ValueError("unexpected services")
    for name, service in services.items():
        if not DIGEST.fullmatch(service["image"]):
            raise ValueError("image not digest pinned")
        if any(service.get(key) for key in ("privileged", "network_mode", "pid", "ipc", "devices", "container_name", "build")):
            raise ValueError("unsafe service settings")
        if set(service.get("networks", {})) != {"default"}:
            raise ValueError("unexpected network")
        for volume in service.get("volumes", []):
            if volume["type"] == "bind":
                expected = {str(root / "wp-content/themes/bakata"), str(root / "wp-content/plugins/bakata-core")}
                if volume["source"] not in expected or volume.get("read_only") is not True:
                    raise ValueError("unexpected bind mount")
            elif volume["type"] != "volume" or volume["source"] not in {"db_data", "wp_data"}:
                raise ValueError("unexpected volume")
        if clone and service.get("ports"):
            raise ValueError("clone must not publish Docker ports")
        for port in service.get("ports", []):
            if name != "wordpress" or port.get("host_ip") != "127.0.0.1" or str(port.get("published")) not in {"18081", "18082"} or port.get("target") != 80:
                raise ValueError("non-pilot port")
    if set(config["volumes"]) != {"db_data", "wp_data"}:
        raise ValueError("unexpected volume set")
    for name, volume in config["volumes"].items():
        if volume.get("external") or volume.get("name") != project + "_" + name:
            raise ValueError("volume not isolated")
    networks = config["networks"]
    if set(networks) != {"default"} or networks["default"].get("external") or networks["default"].get("name") != project + "_default":
        raise ValueError("network not isolated")
    if clone and networks["default"].get("internal") is not True:
        raise ValueError("clone requires internal network")


def main():
    try:
        if len(sys.argv) != 4 or sys.argv[3] not in ("source", "clone"):
            raise ValueError("usage: bth_guard.py PROJECT ROOT source|clone")
        validate(json.load(sys.stdin), sys.argv[1], Path(sys.argv[2]).resolve(), sys.argv[3] == "clone")
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        print("BTH compose rejected: " + str(exc), file=sys.stderr)
        return 1
    print("BTH disposable Compose scope verified")
    return 0


if __name__ == "__main__":
    sys.exit(main())
