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
import stat
import subprocess
import re
import tempfile

HOST = "ip-172-26-0-229"
WP = "bakata-recovery-wp-v3-20261208"
DB = "bakata-recovery-db-v3-20261208"
NETWORK = "bakata-recovery-internal-v3-20261208"
SUBNET = ipaddress.ip_network("172.20.0.0/16")
WP_IMAGE = "wordpress@sha256:5514072bf6fadd563e98959724880fbc0afb99455a8644e878d373aabf7706d5"
DB_IMAGE = "mariadb@sha256:3142de550b6cd60c30636e2b260eb2f923fe10a5675e88dc86a8ea09eacda8c5"
RELEASES = Path("/srv/bakata/releases")
CURRENT = Path("/srv/bakata/current")
MANIFEST = "runtime-manifest.json"
MAX_MANIFEST = 16 * 1024 * 1024
RELEASE_NAME = re.compile(r"[0-9a-f]{40}-[0-9a-f]{64}")
CODE_MOUNTS = ("wp-content/themes/bakata", "wp-content/plugins/bakata-core")
OPTIONAL_MOUNTS = ("wp-content/plugins/woocommerce-mercadopago",)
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



# Opt-in topology; absence preserves the original strict recovery profile.
C1_POLICY = Path("/etc/bakata-commerce/wordpress-topology.json")
C1_APP = "bakata-commerce-app"
C1_OUT = "bakata-commerce-outbound"
C1_SUBNET = "172.30.246.0/28"
C1_CLIENT_SOURCE = "/etc/bakata-commerce/pki/client"
C1_CLIENT_TARGET = "/run/bakata-commerce-client"
C1_PROJECT = "bakata-commerce-proxy"
C1_ID = re.compile(r"[0-9a-f]{64}")


def commerce_policy_present():
    return C1_POLICY.exists() or C1_POLICY.is_symlink()


def read_commerce_policy():
    if not commerce_policy_present():
        return None
    # Explicit root-owned policy; never infer permission from a Docker label.
    for parent in C1_POLICY.parents:
        info = parent.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0
                and not info.st_mode & 0o022, "unsafe-commerce-policy-parent")
    info = C1_POLICY.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 4096,
            "unsafe-commerce-policy")
    fd = os.open(C1_POLICY, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        current = os.fstat(stream.fileno())
        require((current.st_ino, current.st_dev, current.st_size)
                == (info.st_ino, info.st_dev, info.st_size), "commerce-policy-changed")
        raw = stream.read(4097)
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "duplicate-commerce-policy-key")
            result[key] = value
        return result
    policy = json.loads(raw, object_pairs_hook=unique)
    require(type(policy) is dict and set(policy) == {
        "schema", "wordpress_id", "gateway_id", "gateway_image", "app_network_id",
        "outbound_network_id"
    } and policy["schema"] == "bakata-c1-wordpress-topology-v1", "invalid-commerce-policy")
    for key in ("wordpress_id", "gateway_id", "app_network_id", "outbound_network_id"):
        require(isinstance(policy[key], str) and C1_ID.fullmatch(policy[key]),
                "invalid-commerce-identity")
    require(isinstance(policy["gateway_image"], str)
            and re.fullmatch(r"sha256:[0-9a-f]{64}", policy["gateway_image"]),
            "invalid-commerce-image")
    require(policy["wordpress_id"] != policy["gateway_id"]
            and policy["app_network_id"] != policy["outbound_network_id"],
            "duplicate-commerce-identity")
    # Validate only metadata, never read credentials in the host resolver.
    source = Path(C1_CLIENT_SOURCE)
    for parent in (source, *source.parents):
        entry = parent.lstat()
        require(stat.S_ISDIR(entry.st_mode) and entry.st_uid == 0
                and not entry.st_mode & 0o022, "unsafe-commerce-client-custody")
    require(stat.S_IMODE(source.stat().st_mode) == 0o750 and source.stat().st_gid == 33,
            "invalid-commerce-client-directory-mode")
    require({p.name for p in source.iterdir()} == {"config.json", "proxy-ca.pem"},
            "unexpected-commerce-client-files")
    for name in ("config.json", "proxy-ca.pem"):
        entry = (source / name).lstat()
        require(stat.S_ISREG(entry.st_mode) and entry.st_uid == 0 and entry.st_gid == 33
                and entry.st_nlink == 1 and stat.S_IMODE(entry.st_mode) == 0o640,
                "unsafe-commerce-client-file")
    return policy


def commerce_context():
    policy = read_commerce_policy()
    if policy is None:
        return None
    def one(*args):
        rows = json.loads(subprocess.check_output(["/usr/bin/docker", *args], timeout=10))
        require(type(rows) is list and len(rows) == 1, "ambiguous-commerce-inventory")
        return rows[0]
    return (policy, one("network", "inspect", C1_APP),
            one("container", "inspect", policy["gateway_id"]),
            one("network", "inspect", C1_OUT))


def expected_networks(name, commerce):
    return {NETWORK, C1_APP} if name == WP and commerce is not None else {NETWORK}


def commerce_mounts(name, mounts, expected, commerce):
    if name == WP and commerce is not None:
        row = mounts.get(C1_CLIENT_TARGET, {})
        require(row.get("Type") == "bind" and row.get("Source") == C1_CLIENT_SOURCE
                and row.get("RW") is False, "unexpected-commerce-client-mount")
        expected.add(C1_CLIENT_TARGET)


def validate_commerce_gateway(commerce, allowed_wordpress_ids):
    """Validate gateway/network custody independently of a parked WP slot."""
    policy, net, gateway, outbound = commerce
    require(net["Id"] == policy["app_network_id"] and net["Name"] == C1_APP
            and net["Internal"] is True and net["Driver"] == "bridge"
            and net.get("EnableIPv6") is False
            and (net.get("Labels") or {}).get("com.docker.compose.project") == C1_PROJECT
            and len(net["IPAM"]["Config"]) == 1
            and net["IPAM"]["Config"][0]["Subnet"] == C1_SUBNET,
            "commerce-network-drift")
    require(outbound["Id"] == policy["outbound_network_id"]
            and outbound["Name"] == C1_OUT and outbound["Internal"] is False
            and outbound["Driver"] == "bridge" and outbound.get("EnableIPv6") is False
            and (outbound.get("Labels") or {}).get("com.docker.compose.project") == C1_PROJECT
            and set(outbound.get("Containers") or {}) <= {policy["gateway_id"]},
            "commerce-outbound-network-drift")
    require(gateway["Id"] == policy["gateway_id"] and gateway["Image"] == policy["gateway_image"],
            "commerce-gateway-identity-drift")
    labels = gateway["Config"].get("Labels") or {}
    host = gateway["HostConfig"]
    require(labels.get("com.docker.compose.project") == C1_PROJECT
            and labels.get("com.docker.compose.service") == "gateway"
            and host.get("Privileged") is False and host.get("ReadonlyRootfs") is True
            and host.get("PortBindings") in (None, {})
            and (host.get("RestartPolicy") or {}).get("Name") == "no"
            and set(host.get("CapDrop") or []) == {"ALL"}
            and {cap.removeprefix("CAP_") for cap in host.get("CapAdd") or []} == {
                "NET_ADMIN", "NET_BIND_SERVICE", "SETUID", "SETGID", "CHOWN", "DAC_OVERRIDE", "KILL"},
            "commerce-gateway-profile-drift")
    require(set(host.get("SecurityOpt") or []) in ({"no-new-privileges:true"}, {"no-new-privileges"}),
            "commerce-gateway-security-drift")
    require(not host.get("Devices") and not host.get("DeviceRequests")
            and not host.get("PidMode") and not (host.get("IpcMode") or "").startswith("host"),
            "commerce-gateway-host-access-drift")
    mounts = gateway.get("Mounts") or []
    require(len(mounts) == 1 and mounts[0].get("Type") == "bind"
            and mounts[0].get("Source") == "/etc/bakata-commerce/pki/proxy"
            and mounts[0].get("Destination") == "/run/commerce-secrets"
            and mounts[0].get("RW") is False, "commerce-gateway-mount-drift")
    gnets = gateway["NetworkSettings"]["Networks"]
    require(set(gnets) == {C1_APP, C1_OUT}, "commerce-gateway-network-drift")
    require(gnets[C1_OUT].get("NetworkID") == outbound["Id"]
            and not gnets[C1_OUT].get("GlobalIPv6Address"), "commerce-outbound-binding-drift")
    if gateway["State"]["Running"]:
        binding = gnets[C1_OUT]
        live = (outbound.get("Containers") or {}).get(gateway["Id"], {})
        require(bool(binding.get("IPAddress")) and bool(live.get("IPv4Address"))
                and ipaddress.ip_interface(live["IPv4Address"]).ip
                == ipaddress.ip_address(binding["IPAddress"]), "commerce-outbound-live-drift")
    endpoints = net.get("Containers") or {}
    require(set(endpoints) <= set(allowed_wordpress_ids) | {gateway["Id"]},
            "foreign-commerce-endpoint")
    validate_commerce_endpoint(gateway["Id"], gnets[C1_APP], gateway["State"]["Running"],
                               "172.30.246.2", net)


def validate_commerce_endpoint(ident, binding, running, address, net):
    endpoints = net.get("Containers") or {}
    require(binding.get("NetworkID") == net["Id"]
            and (binding.get("IPAMConfig") or {}).get("IPv4Address") == address
            and not binding.get("GlobalIPv6Address"), "commerce-endpoint-config-drift")
    if running:
        require(binding.get("IPAddress") == address and ident in endpoints
                and ipaddress.ip_interface(endpoints[ident]["IPv4Address"]).ip
                == ipaddress.ip_address(address), "commerce-endpoint-live-drift")
    else:
        require(binding.get("IPAddress") in ("", None, address),
                "commerce-stopped-endpoint-drift")


def validate_commerce(wp, commerce):
    if commerce is None:
        return
    policy, net, _, _ = commerce
    require(wp["id"] == policy["wordpress_id"], "commerce-wordpress-identity-drift")
    validate_commerce_gateway(commerce, {wp["id"]})
    validate_commerce_endpoint(wp["id"], wp["networks"][C1_APP], wp["running"],
                               "172.30.246.3", net)


def resolve(net, wp, db, release, commerce=None):
    """Pure validator: inventory is not an authorization or live attestation."""
    release = PurePosixPath(str(release))
    require(release.is_absolute() and RELEASE_NAME.fullmatch(release.name),
            "invalid-release-identity")
    require(net["Name"] == NETWORK and net["Internal"] is True
            and net["Driver"] == "bridge", "unexpected-network")
    require(len(net["IPAM"]["Config"]) == 1
            and net["IPAM"]["Config"][0]["Subnet"] == str(SUBNET),
            "unexpected-subnet")
    endpoints = net["Containers"]
    require(wp["id"] != db["id"] and set(endpoints) == {wp["id"], db["id"]},
            "unexpected-network-members")
    validate_commerce(wp, commerce)
    addresses = []
    for row, name, image, volume, dest in (
            (wp, WP, WP_IMAGE, "bakata-recovery-wp-data-v3-20261208", "/var/www/html"),
            (db, DB, DB_IMAGE, "bakata-recovery-db-data-v3-20261208", "/var/lib/mysql")):
        require(row["name"] == "/" + name and row["image"] == image
                and row["purpose"] == PURPOSE and row["running"] is True
                and row["network"] == NETWORK and row["ports"] == {}
                and set(row["networks"]) == expected_networks(name, commerce), "unexpected-container")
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
        commerce_mounts(name, mounts, expected, commerce)
        require(set(mounts) == expected and mounts[dest]["Type"] == "volume"
                and mounts[dest]["Name"] == volume, "volume-drift")
    require(addresses[0] != addresses[1], "duplicate-ip")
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
    return resolve(nets[0], *rows, release, commerce=commerce_context())


def main():
    require(os.geteuid() == 0 and Path("/proc/sys/kernel/hostname").read_text().strip() == HOST,
            "wrong-host")
    from bakata_prod_release_executor import require_package_clear
    require_package_clear()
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
        require_package_clear()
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
