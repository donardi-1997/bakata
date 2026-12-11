"""C1 gateway-only installer. Never attach or modify WordPress.

Plan is read-only. Install requires an explicitly reviewed SHA and preloaded image.
Rollback stops only this installation and retains private PKI/evidence.
"""
import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import manage
from provision_pki import provision

HERE = Path(__file__).resolve().parent
CHECKOUT = Path("/opt/bakata/commerce-proxy/services/commerce-proxy")
STATE = Path("/etc/bakata-commerce")
UNIT = Path("/etc/systemd/system/bakata-commerce-proxy.service")
SERVICE = UNIT.name
PROJECT = "bakata-commerce-proxy"
NETWORKS = {"bakata-commerce-app", "bakata-commerce-outbound"}
SUBNET = ipaddress.ip_network("172.30.246.0/28")


def cmd(*args, check=True, timeout=120):
    # Use host defaults, not inherited Docker/Compose overrides.
    environment = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "LANG": "C.UTF-8"}
    return subprocess.run(list(map(str, args)), capture_output=True, text=True,
                          check=check, timeout=timeout, env=environment)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def private_write(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())


def checked_checkout(sha):
    if HERE != CHECKOUT or not re.fullmatch(r"[a-f0-9]{40}", sha):
        raise ValueError("fixed checkout path and exact reviewed SHA required")
    for directory in (HERE, *HERE.parents):
        info = directory.stat()
        if directory.is_symlink() or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("checkout must be under root-owned non-writable paths")
    if cmd("git", "-C", HERE, "rev-parse", "HEAD").stdout.strip() != sha:
        raise ValueError("reviewed SHA mismatch")
    if cmd("git", "-C", HERE, "status", "--porcelain", "--untracked-files=all").stdout:
        raise ValueError("checkout not clean")


def local_image(image):
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise ValueError("preloaded immutable image ID required")
    info = manage.inspect("image", image)
    if info["Id"] != image:
        raise ValueError("image identity mismatch")
    if info.get("Os") != "linux" or info.get("Architecture") != "amd64":
        raise ValueError("image platform mismatch")
    return info["Id"]


def network_info():
    return [manage.inspect("network", name) for name in manage.docker("network", "ls", "-q").split()]


def preflight(sha, image, wordpress):
    checked_checkout(sha)
    local_image(image)
    wp = manage.validate_wp(wordpress)
    if STATE.exists() or STATE.is_symlink() or UNIT.exists() or UNIT.is_symlink():
        raise ValueError("existing C1 custody or unit; refuse overwrite")
    unit_state = cmd("systemctl", "show", SERVICE, "-p", "LoadState", "--value", check=False)
    if unit_state.stdout.strip() != "not-found":
        raise ValueError("existing systemd service; refuse overwrite")
    if manage.docker("ps", "-aq", "--filter", f"label=com.docker.compose.project={PROJECT}").strip():
        raise ValueError("existing commercial containers")
    for net in network_info():
        if net["Name"] in NETWORKS:
            raise ValueError("existing commercial network")
        for cfg in net.get("IPAM", {}).get("Config") or []:
            if cfg.get("Subnet"):
                subnet = ipaddress.ip_network(cfg["Subnet"])
                if subnet.version == 4 and subnet.overlaps(SUBNET):
                    raise ValueError("commercial network overlap")
    wp_gid = int(manage.docker("exec", wordpress, "id", "-g", "www-data").strip())
    if wp_gid <= 0:
        raise ValueError("invalid PHP group")
    return {"state": "PLAN_ONLY", "sha": sha, "image": image, "wordpress_id": wp["Id"],
            "wordpress_networks": sorted(wp["NetworkSettings"]["Networks"]),
            "wp_gid": wp_gid, "activation": False, "wordpress_modified": False}


def compose(*args):
    return cmd("docker", "compose", "--env-file", STATE / "service.env", "-p", PROJECT,
               "-f", HERE / "compose.yaml", *args)


def read_journal():
    if STATE.is_symlink() or not STATE.is_dir():
        raise ValueError("missing installation custody")
    st = STATE.stat()
    if st.st_uid != 0 or st.st_mode & 0o077:
        raise ValueError("unsafe installation custody")
    path = STATE / "installation.json"
    if path.is_symlink() or path.stat().st_uid != 0 or path.stat().st_mode & 0o077:
        raise ValueError("unsafe installation journal")
    return json.loads(path.read_text())


def owned_resources():
    # Never remove an app network with an unrelated attached endpoint.
    containers = set(manage.docker("ps", "-aq", "--no-trunc", "--filter",
                                   f"label=com.docker.compose.project={PROJECT}").split())
    for name in containers:
        info = manage.inspect("container", name)
        if info["Config"]["Labels"].get("com.docker.compose.service") != "gateway":
            raise ValueError("unexpected commercial project container")
    for net in network_info():
        if net["Name"] in NETWORKS:
            if (net.get("Labels") or {}).get("com.docker.compose.project") != PROJECT:
                raise ValueError("network not owned by C1 project")
            if set((net.get("Containers") or {}).keys()) - containers:
                raise ValueError("external client attachment; manual gated rollback required")


def rollback():
    journal = read_journal()
    checked_checkout(journal["sha"])
    if digest(HERE / "compose.yaml") != journal["compose_sha256"]:
        raise ValueError("compose bytes changed")
    if (STATE / "service.env").exists():
        if (STATE / "service.env").is_symlink() or digest(STATE / "service.env") != journal["env_sha256"]:
            raise ValueError("environment bytes changed")
    if UNIT.exists() or UNIT.is_symlink():
        if UNIT.is_symlink() or digest(UNIT) != journal["unit_sha256"]:
            raise ValueError("unit bytes changed")
    owned_resources()
    if UNIT.exists():
        cmd("systemctl", "disable", "--now", SERVICE)
    if (STATE / "service.env").exists():
        compose("down")
    owned_resources()
    if manage.docker("ps", "-aq", "--filter", f"label=com.docker.compose.project={PROJECT}").strip():
        raise RuntimeError("gateway removal incomplete")
    if any(net["Name"] in NETWORKS for net in network_info()):
        raise RuntimeError("commercial network removal incomplete")
    if UNIT.exists():
        UNIT.unlink()
    cmd("systemctl", "daemon-reload")
    receipt = {"state": "ROLLED_BACK", "activation": False, "wordpress_modified": False,
               "private_custody_retained": True, "sha": journal["sha"]}
    if not (STATE / "rollback.json").exists():
        private_write(STATE / "rollback.json", json.dumps(receipt) + "\n")
    return receipt


def install(sha, image, wordpress, ca_days, leaf_days):
    plan = preflight(sha, image, wordpress)
    proxy_gid = int(manage.docker("run", "--rm", "--network", "none", "--entrypoint", "/usr/bin/id",
                                  image, "-g", "proxy").strip())
    if proxy_gid <= 0 or proxy_gid == plan["wp_gid"]:
        raise ValueError("invalid or shared service group")
    # Journal is created before writing systemd files or starting Docker.
    env = f"COMMERCE_IMAGE={image}\nCOMMERCE_SECRETS_DIR={STATE / 'pki' / 'proxy'}\n"
    unit = HERE / SERVICE
    journal = dict(plan, state="INSTALLING", proxy_gid=proxy_gid,
                   compose_sha256=digest(HERE / "compose.yaml"),
                   env_sha256=hashlib.sha256(env.encode()).hexdigest(), unit_sha256=digest(unit))
    STATE.mkdir(mode=0o700, exist_ok=False)
    private_write(STATE / "installation.json", json.dumps(journal) + "\n")
    try:
        provision(STATE / "pki", proxy_gid, plan["wp_gid"], ca_days, leaf_days)
        private_write(STATE / "service.env", env)
        compose("config", "--quiet")
        # Refuse to replace a file even if one appeared after preflight.
        private_write(UNIT, unit.read_text())
        cmd("systemd-analyze", "verify", UNIT)
        cmd("systemctl", "daemon-reload")
        cmd("systemctl", "enable", "--now", SERVICE)
        # systemd owns foreground Compose; no second compose up invocation.
        import time
        deadline = time.monotonic() + 90
        gateway = ""
        while time.monotonic() < deadline:
            gateway = compose("ps", "-q", "gateway").stdout.strip()
            if gateway:
                break
            time.sleep(1)
        manage.wait_gateway_ready(gateway)
        # Client remains disconnected. Never write wp-config or credentials into WP.
        wp = manage.validate_wp(wordpress)
        if wp["Id"] != plan["wordpress_id"] or sorted(wp["NetworkSettings"]["Networks"]) != plan["wordpress_networks"]:
            raise RuntimeError("WordPress topology changed during staging")
        owned_resources()
        receipt = dict(plan, state="GATEWAY_INSTALLED_HTTP_DISABLED", gateway_id=gateway,
                       ca_days=ca_days, leaf_days=leaf_days, activation=False)
        private_write(STATE / "installed.json", json.dumps(receipt) + "\n")
        return receipt
    except BaseException:
        # Failed install stays fail-closed; custody retained for inspection.
        try:
            rollback()
        except BaseException:
            raise RuntimeError("automatic rollback incomplete; inspect private journal") from None
        raise


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["plan", "install", "rollback"])
    p.add_argument("--sha")
    p.add_argument("--image")
    p.add_argument("--wordpress")
    p.add_argument("--ca-days", type=int)
    p.add_argument("--leaf-days", type=int)
    args = p.parse_args()
    if sys.platform != "linux" or os.geteuid() != 0:
        p.error("Linux root required")
    import fcntl
    if args.action != "rollback" and not all([args.sha, args.image, args.wordpress]):
        p.error("exact SHA, immutable image and WordPress container required")
    if args.action == "install" and not (args.ca_days and args.leaf_days and 1 <= args.leaf_days < args.ca_days <= 3650):
        p.error("explicit approved CA and leaf validity required")
    try:
        # Serializes installer invocations; the lock is not an authorization token.
        # Refuse symlink locks and insecure pre-existing lock files.
        fd = os.open("/run/lock/bakata-commerce-c1.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a") as lock:
            info = os.fstat(lock.fileno())
            if info.st_uid != 0 or info.st_mode & 0o077:
                raise ValueError("unsafe installation lock")
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # manage.docker uses subprocess directly; sanitize its inherited context too.
            os.environ.clear()
            os.environ.update({"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "LANG": "C.UTF-8"})
            if args.action == "plan":
                result = preflight(args.sha, args.image, args.wordpress)
            elif args.action == "install":
                result = install(args.sha, args.image, args.wordpress, args.ca_days, args.leaf_days)
            else:
                result = rollback()
            print(json.dumps(result))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        # No command stdout/stderr, config or secret contents in operator output.
        raise SystemExit("C1 installer failed: " + type(exc).__name__) from None


if __name__ == "__main__":
    main()
