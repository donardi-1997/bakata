#!/usr/bin/env python3
"""Resolve only the reviewed, isolated WordPress instance for the local proxy.

The resolver is a root oneshot, not a Docker API for the network-facing
process. It never reads container environments or credential files.
"""
import hashlib
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
from collections import namedtuple
import stat
import subprocess
import re
import tempfile

HOST = "ip-172-26-7-217"
# Observed runtime identity on the 4GB production host (2026-12-15).
# Reviewed pin of the historical auxiliary-fonts manifest. The release
# builder takes it as an explicit input; host tools verify against it.
AUXILIARY_MANIFEST_SHA256 = "5e626be625991b35e6092e53788282e06eebc9420e23dacdabba13ebbd03c48b"
# The historical recovery candidate these host tools were reviewed against.
RECOVERY_CANDIDATE = ("ee6bccce3425ece18f3a9e4f3415e0e05377e47c",
                      "e7361c65693ba9567e7e0c6c729d8b52b81f3fa0d5c584c540369be74067b5af")

WP = "bakata-cutover-wp"
DB = "bakata-cutover-db"
# Fixed primary-network address kept for the entry proxy across recreations.
WP_ADDRESS = "172.19.0.3"
WP_VOLUME = "bakata-cutover-wp-data-v1"
DB_VOLUME = "bakata-cutover-db-data-v1"
NETWORK = "bakata-cutover-net-v1"
SUBNET = ipaddress.ip_network("172.19.0.0/16")
WP_IMAGE = "wordpress@sha256:5514072bf6fadd563e98959724880fbc0afb99455a8644e878d373aabf7706d5"
DB_IMAGE = "mariadb@sha256:3142de550b6cd60c30636e2b260eb2f923fe10a5675e88dc86a8ea09eacda8c5"
# Observed container metadata. The effective 127.0.0.1:8080 listener belongs
# to bakata-wp-proxy.service (docker port is empty), so this binding is never
# recreated by the adapter.
WP_PORTS = {"80/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8080"}]}
DB_PORTS = {}
# Reviewed, opt-in C1 commerce-client profile. WordPress keeps the primary
# network for the entry proxy and may additionally join this internal network
# with this exact address and this one read-only PKI mount. It is never
# enabled implicitly: the default single-network runtime remains valid.
Commerce = namedtuple("Commerce", "network address subnet mount_source mount_target")
COMMERCE_NETWORK = "bakata-commerce-app"
COMMERCE_ADDRESS = "172.30.246.3"
COMMERCE_SUBNET = ipaddress.ip_network("172.30.246.0/28")
COMMERCE_MOUNT_SOURCE = "/etc/bakata-commerce/pki/client"
COMMERCE_MOUNT_TARGET = "/run/bakata-commerce-client"
COMMERCE = Commerce(COMMERCE_NETWORK, COMMERCE_ADDRESS, COMMERCE_SUBNET,
                    COMMERCE_MOUNT_SOURCE, COMMERCE_MOUNT_TARGET)
RELEASES = Path("/srv/bakata/releases")
CURRENT = Path("/srv/bakata/current")
MANIFEST = "runtime-manifest.json"
MAX_MANIFEST = 16 * 1024 * 1024
RELEASE_NAME = re.compile(r"[0-9a-f]{40}-[0-9a-f]{64}")
NETWORK_ID = re.compile(r"[0-9a-f]{64}")
CODE_MOUNTS = ("wp-content/themes/bakata", "wp-content/plugins/bakata-core")
OPTIONAL_MOUNTS = ("wp-content/plugins/woocommerce-mercadopago",)
STATE = Path("/run/bakata-wordpress-upstream")
# The cutover runtime has no purpose label; Docker renders it as JSON null.
PURPOSE = None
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


def require_network_id(value, reason):
    """Docker network IDs are canonical: exactly 64 lowercase hex chars."""
    require(isinstance(value, str) and NETWORK_ID.fullmatch(value), reason)


def require_network_profile(networks, profile=COMMERCE, primary=NETWORK,
                            connected=True, live=True):
    """Validate one container's endpoint set; return whether commerce is attached.

    The default profile is exactly the primary network. The reviewed opt-in
    profile is exactly primary plus the internal commerce network at its fixed
    address. Anything else, including a third network, fails closed.

    ``live`` is False only for a stopped container: Docker keeps the saved
    endpoint configuration but clears its live address. An empty address is
    then accepted; the exact address is enforced again after start.
    """
    require(isinstance(networks, dict), "unexpected-network-profile")
    require(set(networks) <= {primary, profile.network}, "unexpected-network-profile")
    if connected:
        require(primary in networks, "unexpected-network-profile")
    if profile.network in networks:
        address = networks[profile.network].get("IPAddress")
        if live:
            require(address == profile.address, "unexpected-commerce-address")
        else:
            require(address in ("", None, profile.address),
                    "unexpected-commerce-address")
        return True
    return False


def require_commerce_network(net, profile=COMMERCE):
    require(net.get("Name") == profile.network and net.get("Internal") is True
            and net.get("Driver") == "bridge", "unexpected-commerce-network")
    config = (net.get("IPAM") or {}).get("Config") or []
    require(len(config) == 1 and config[0].get("Subnet") == str(profile.subnet),
            "unexpected-commerce-subnet")


def require_commerce_endpoint(net, container_id, binding, profile=COMMERCE,
                              live=True):
    endpoint = (net.get("Containers") or {}).get(container_id)
    require(isinstance(binding, dict), "unexpected-commerce-endpoint")
    require_network_id(net.get("Id"), "unexpected-commerce-endpoint")
    require_network_id(binding.get("NetworkID"), "unexpected-commerce-endpoint")
    require(binding.get("NetworkID") == net.get("Id"),
            "unexpected-commerce-endpoint")
    if endpoint is not None and endpoint.get("IPv4Address"):
        require(ipaddress.ip_interface(endpoint["IPv4Address"]).ip
                == ipaddress.ip_address(profile.address),
                "unexpected-commerce-endpoint")
    elif live:
        require(False, "unexpected-commerce-endpoint")


def require_commerce_mount(row, profile=COMMERCE):
    require(row.get("Type") == "bind" and row.get("RW") is False
            and row.get("Source") == profile.mount_source,
            "unexpected-commerce-mount")


def require_primary_endpoint(net, container_id, container_name, binding):
    """Reconcile one primary endpoint between network object and container."""
    require(isinstance(binding, dict), "unexpected-endpoint")
    require_network_id(net.get("Id"), "unexpected-endpoint")
    require_network_id(binding.get("NetworkID"), "unexpected-endpoint")
    require(binding.get("NetworkID") == net.get("Id"), "unexpected-endpoint")
    try:
        ip = ipaddress.ip_address(binding["IPAddress"])
        endpoint = (net.get("Containers") or {}).get(container_id)
        endpoint_ip = ipaddress.ip_interface(endpoint["IPv4Address"]).ip
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError("unexpected-endpoint") from None
    require(ip.version == 4 and ip in SUBNET
            and ip not in (SUBNET.network_address, SUBNET.broadcast_address)
            and endpoint is not None and endpoint.get("Name") == container_name
            and endpoint_ip == ip, "unexpected-endpoint")
    return ip


def require_primary_network(net, endpoints):
    """Validate the internal primary network object and its exact members.

    ``endpoints`` maps each allowed container ID to ``(name, binding)`` where
    name has no leading slash. The object itself must be the internal bridge
    on the exact subnet, hold exactly those members, and reconcile every
    endpoint name/address/NetworkID with the container binding.
    """
    require(isinstance(net, dict) and net.get("Name") == NETWORK
            and net.get("Internal") is True and net.get("Driver") == "bridge",
            "unexpected-network")
    require_network_id(net.get("Id"), "unexpected-network")
    config = ((net.get("IPAM") or {}).get("Config") or [])
    require(len(config) == 1 and config[0].get("Subnet") == str(SUBNET),
            "unexpected-subnet")
    containers = net.get("Containers") or {}
    require(set(containers) == set(endpoints), "unexpected-network-members")
    addresses = [require_primary_endpoint(net, container_id, name, binding)
                 for container_id, (name, binding) in endpoints.items()]
    require(len(set(addresses)) == len(addresses), "duplicate-ip")
    return addresses


def resolve_release(current=CURRENT, releases=RELEASES, owner=0):
    """Resolve the sole release pointer and bind its exact manifest identity.

    Read-only and fail closed; no container state or credentials are consulted.
    """
    current, releases = Path(current), Path(releases)
    require(current.is_symlink(), "unexpected-release-pointer")
    target = Path(os.readlink(current))
    require(target.is_absolute() and not target.is_symlink() and target.is_dir(),
            "unexpected-release-target")
    require(target.parent == releases.resolve() and RELEASE_NAME.fullmatch(target.name),
            "unexpected-release-custody")
    pointer, release, parent = current.lstat(), target.lstat(), releases.lstat()
    # A symlink's own mode is meaningless (0777); its owner and the writable
    # custody directory are the controls. The target itself must be root-owned.
    require(pointer.st_uid == owner and release.st_uid == owner and parent.st_uid == owner
            and not parent.st_mode & 0o022, "untrusted-release-custody")
    path = target / MANIFEST
    require(path.is_file() and not path.is_symlink(), "missing-runtime-manifest")
    raw = path.read_bytes()
    require(0 < len(raw) <= MAX_MANIFEST, "invalid-runtime-manifest")
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "duplicate-runtime-manifest-key")
            result[key] = value
        return result
    manifest = json.loads(raw, object_pairs_hook=unique)
    commit, identity = target.name.split("-")
    require(type(manifest) is dict and manifest.get("schema") == "bakata-composite-runtime-v1"
            and manifest.get("source_commit") == commit
            and hashlib.sha256(raw).hexdigest() == identity,
            "runtime-manifest-identity-mismatch")
    return target


def resolve(net, wp, db, release, commerce=None):
    """Pure validator: inventory is not an authorization or live attestation."""
    release = PurePosixPath(str(release))
    require(release.is_absolute() and RELEASE_NAME.fullmatch(release.name),
            "invalid-release-identity")
    require(wp["id"] != db["id"], "unexpected-network-members")

    def primary_binding(row):
        return (row.get("networks") or {}).get(NETWORK) or {}

    addresses = require_primary_network(net, {
        wp["id"]: (WP, primary_binding(wp)),
        db["id"]: (DB, primary_binding(db)),
    })
    for row, name, image, volume, dest, ports in (
            (wp, WP, WP_IMAGE, WP_VOLUME, "/var/www/html", WP_PORTS),
            (db, DB, DB_IMAGE, DB_VOLUME, "/var/lib/mysql", DB_PORTS)):
        # The live container may still carry legacy PortBindings metadata while
        # the host proxy owns 8080; the adapter recreates it without publishing.
        require(row["name"] == "/" + name and row["image"] == image
                and row["purpose"] == PURPOSE and row["running"] is True
                and row["network"] == NETWORK and row["ports"] in (ports, {}, None),
                "unexpected-container")
        attached = require_network_profile(row["networks"])
        if name == WP:
            require((commerce is not None) == attached,
                    "missing-commerce-network" if attached else "unexpected-commerce-network")
            if attached:
                require_commerce_network(commerce)
                require_commerce_endpoint(commerce, row["id"], row["networks"][COMMERCE.network])
        else:
            require(not attached, "unexpected-container")
        mounts = {m["Destination"]: m for m in row["mounts"]}
        require(len(mounts) == len(row["mounts"]), "duplicate-mount")
        expected = {dest}
        if name == WP:
            for relative in CODE_MOUNTS:
                path = dest + "/" + relative
                expected.add(path)
                m = mounts[path]
                require(m["Type"] == "bind" and m["Source"] == str(release / relative)
                        and m["RW"] is False, "immutable-mount-drift")
            for relative in OPTIONAL_MOUNTS:
                path = dest + "/" + relative
                if path in mounts:
                    expected.add(path)
                    m = mounts[path]
                    require(m["Type"] == "bind" and m["Source"] == str(release / relative)
                            and m["RW"] is False, "immutable-mount-drift")
            require((COMMERCE.mount_target in mounts) == attached,
                    "unexpected-commerce-mount")
            if attached:
                expected.add(COMMERCE.mount_target)
                require_commerce_mount(mounts[COMMERCE.mount_target])
        require(set(mounts) == expected and mounts[dest]["Type"] == "volume"
                and mounts[dest]["Name"] == volume, "volume-drift")
    return str(addresses[0]) + ":80"


def inspect():
    release = resolve_release()
    raw = subprocess.check_output(
        ["/usr/bin/docker", "network", "inspect", NETWORK], timeout=10)
    nets = json.loads(raw)
    require(len(nets) == 1, "ambiguous-network")
    rows = []
    for name in (WP, DB):
        rows.append(json.loads(subprocess.check_output(
            ["/usr/bin/docker", "inspect", "--type=container", "--format", FORMAT, name],
            timeout=10)))
    commerce = None
    if COMMERCE.network in (rows[0].get("networks") or {}):
        raw = subprocess.check_output(
            ["/usr/bin/docker", "network", "inspect", COMMERCE.network], timeout=10)
        attached = json.loads(raw)
        require(len(attached) == 1, "ambiguous-commerce-network")
        commerce = attached[0]
    return resolve(nets[0], *rows, release, commerce)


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
