"""Native Docker backend for C1 release transactions.

No entrypoint. The caller must hold the shared operations lock and establish
the reviewed host, application-access fence, and activation authority.
All inventory and mutation failures are sanitized; Docker environment values
are never emitted. No external provider request is made.
"""
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import tempfile

import bakata_c1_swap_journal as j
from bakata_c1_descriptor import read_outer
from bakata_c1_runtime_profile import CommerceRuntime
from bakata_c1_swap_executor import DockerIdentity
import bakata_prod_boot as boot
import bakata_prod_upstream as up
from bakata_prod_release_executor import verify_release

PREVIOUS = up.WP + "-c1-previous"
NEXT = up.WP + "-c1-next"
DB_VOLUME = "bakata-recovery-db-data-v3-20261208"


class NativeBackend:
    def __init__(self, *, current=up.CURRENT, outer_path=Path("/var/lib/bakata/production/release-journal.json")):
        self.current, self.outer_path = Path(current), Path(outer_path)
        self.identity = DockerIdentity(self.run, self.inspect, self.profile)
        self.captured = None

    def _docker(self, *args, timeout=45):
        return subprocess.run(["/usr/bin/docker", *args], capture_output=True,
                              timeout=timeout, env={"PATH": "/usr/bin:/bin", "LANG": "C",
                                                    "HOME": "/root"})

    def run(self, *args, timeout=45):
        process = self._docker(*args, timeout=timeout)
        j.require(process.returncode == 0, "c1-native-docker-operation-failed")
        return process.stdout

    def one(self, kind, name, *, absent=False):
        process = self._docker(kind, "inspect", name)
        if process.returncode:
            if absent and (b"No such container" in process.stderr or b"No such object" in process.stderr):
                return None
            raise ValueError("c1-native-inspect-failed")
        rows = json.loads(process.stdout)
        j.require(type(rows) is list and len(rows) == 1 and type(rows[0]) is dict,
                  "c1-native-inspect-ambiguous")
        return rows[0]

    def inspect(self, identity):
        return self.one("container", identity, absent=True)

    def runtime(self, record):
        return CommerceRuntime(record, releases=up.RELEASES, current=self.current)

    def profile(self, info, record, role):
        identity = record["candidate_id"] if role == "candidate" else record["old_policy"]["wordpress_id"]
        j.require(info["Id"] == identity, "c1-native-wordpress-id-drift")
        release = up.RELEASES / record["new_release" if role == "candidate" else "old_release"]
        self.runtime(record)._validate(info, release)
        j.require(info["Image"] == self.one("image", up.WP_IMAGE)["Id"], "c1-native-wordpress-image-drift")
        for name, nid in ((up.NETWORK, record["base_network_id"]),
                          (up.C1_APP, record["old_policy"]["app_network_id"])):
            j.require(self.one("network", name)["Id"] == nid, "c1-native-network-id-drift")

    def database(self, record, base):
        db = self.one("container", up.DB)
        host, config = db["HostConfig"], db["Config"]
        j.require(db["Id"] == record["database_id"] and db["Name"] == "/" + up.DB
                  and db["Image"] == self.one("image", up.DB_IMAGE)["Id"]
                  and config["Image"] == up.DB_IMAGE
                  and (config.get("Labels") or {}).get("bakata.purpose") == up.PURPOSE
                  and host["NetworkMode"] == up.NETWORK and host.get("PortBindings") in ({}, None)
                  and host.get("Privileged") is False and not host.get("CapAdd")
                  and not host.get("Devices") and not host.get("DeviceRequests")
                  and not host.get("PidMode") and not (host.get("IpcMode") or "").startswith("host")
                  and not host.get("PublishAllPorts") and host.get("AutoRemove") is False
                  and (host.get("RestartPolicy") or {}).get("Name") == "no",
                  "c1-native-database-profile-drift")
        mounts = db["Mounts"]
        j.require(len(mounts) == 1 and mounts[0]["Type"] == "volume"
                  and mounts[0]["Name"] == DB_VOLUME and mounts[0]["Destination"] == "/var/lib/mysql"
                  and mounts[0]["RW"] is True, "c1-native-database-volume-drift")
        nets = db["NetworkSettings"]["Networks"] or {}
        j.require(set(nets) == {up.NETWORK}, "c1-native-database-network-drift")
        binding = nets[up.NETWORK]
        j.require(binding.get("NetworkID") == base["Id"] and not binding.get("GlobalIPv6Address")
                  and type(db["State"]["Running"]) is bool, "c1-native-database-endpoint-drift")
        if db["State"]["Running"]:
            live = (base.get("Containers") or {}).get(db["Id"], {})
            j.require(live.get("Name") == up.DB and bool(live.get("IPv4Address"))
                      and ipaddress.ip_interface(live["IPv4Address"]).ip == ipaddress.ip_address(binding["IPAddress"])
                      and ipaddress.ip_address(binding["IPAddress"]) in up.SUBNET,
                      "c1-native-database-live-drift")
        return db

    def inventory(self, record):
        j.validate(record)
        policy = up.read_commerce_policy()
        original = record["old_policy"]
        candidate = record["candidate_id"]
        j.require(policy == original or (candidate is not None and policy == dict(original, wordpress_id=candidate)),
                  "c1-native-policy-drift")
        base, app, out = (self.one("network", name) for name in (up.NETWORK, up.C1_APP, up.C1_OUT))
        j.require(base["Id"] == record["base_network_id"] and base["Name"] == up.NETWORK
                  and base["Internal"] is True and base["Driver"] == "bridge"
                  and base.get("EnableIPv6") is False
                  and len(base["IPAM"]["Config"]) == 1
                  and base["IPAM"]["Config"][0]["Subnet"] == str(up.SUBNET),
                  "c1-native-base-network-drift")
        j.require(app["Id"] == original["app_network_id"] and out["Id"] == original["outbound_network_id"],
                  "c1-native-commerce-network-drift")
        gateway = self.one("container", original["gateway_id"])
        allowed = {original["wordpress_id"]} | ({candidate} if candidate else set())
        up.validate_commerce_gateway((policy, app, gateway, out), allowed)
        db = self.database(record, base)
        j.require(set(base.get("Containers") or {}) <= allowed | {db["Id"]},
                  "c1-native-foreign-base-endpoint")
        slots = {}
        for slot, name in (("canonical", up.WP), ("previous", PREVIOUS), ("next", NEXT)):
            info = self.inspect(name)
            slots[slot] = info["Id"] if info else None
            if info is None:
                continue
            j.require(info["Name"] == "/" + name and info["Id"] in allowed,
                      "c1-native-unknown-slot")
            role = "original" if info["Id"] == original["wordpress_id"] else "candidate"
            self.profile(info, record, role)
            if info["State"]["Running"]:
                for network, address in ((base,record["base_ip"]),(app,"172.30.246.3")):
                    live = (network.get("Containers") or {}).get(info["Id"], {})
                    j.require(live.get("Name") == name and bool(live.get("IPv4Address"))
                              and ipaddress.ip_interface(live["IPv4Address"]).ip == ipaddress.ip_address(address),
                              "c1-native-wordpress-live-drift")
        j.require(set(base.get("Containers") or {}) <= set(slots.values()) | {db["Id"]}
                  and set(app.get("Containers") or {}) <= set(slots.values()) | {gateway["Id"]},
                  "c1-native-untracked-endpoint")
        release = up.resolve_release(self.current, up.RELEASES)
        return dict(slots=slots, policy=policy, pointer_release=release.name,
                    outer=read_outer(self.outer_path), database_id=db["Id"], gateway_id=gateway["Id"],
                    base_network_id=base["Id"], app_network_id=app["Id"], outbound_network_id=out["Id"])

    def verify(self, record, role):
        identity = record["candidate_id"] if role == "candidate" else record["old_policy"]["wordpress_id"]
        release = up.RELEASES / record["new_release" if role == "candidate" else "old_release"]
        verify_release(release)
        info = self.identity.checked(identity, record, role)
        self.runtime(record).verify_runtime(identity, release)
        context = up.commerce_context()
        rows = [json.loads(self.run("inspect", "--type=container", "--format", boot.FORMAT, name))
                for name in (up.WP, up.DB)]
        net = self.one("network", up.NETWORK)
        j.require(boot.validate_pinned(net, *rows, release, commerce=context) == (True, True),
                  "c1-native-runtime-not-ready")
        endpoint = up.resolve(net, *rows, release, commerce=context)
        j.require(endpoint == record["base_ip"] + ":80", "c1-native-upstream-drift")
        return info

    def verify_original(self, record):
        self.captured = self.verify(record, "original")

    def verify_candidate(self, record):
        self.verify(record, "candidate")

    def prepare_recovery(self, record, database_id, start_wordpress_id):
        """Recover stopped infrastructure only after complete pinned inventory.

        The caller holds the shared lock and must have fenced external traffic.
        Start the database first, then only the selected canonical WordPress.
        A rollback with a recorded swap starts no WordPress here.
        """
        data = self.inventory(record)
        plan = j.recovery_plan(record, **data)
        j.require(plan["state"] != "reconciliation-required"
                  and database_id == record["database_id"] == data["database_id"],
                  "c1-native-recovery-plan-drift")
        base = self.one("network", up.NETWORK)
        db = self.database(record, base)
        j.require(db["State"]["Running"] is False, "c1-native-recovery-db-not-stopped")
        for identity in data["slots"].values():
            if identity is not None:
                info = self.one("container", identity)
                j.require(info["Id"] == identity and info["State"]["Running"] is False,
                          "c1-native-recovery-wordpress-not-stopped")
        if start_wordpress_id is not None:
            j.require(data["slots"]["canonical"] == start_wordpress_id
                      and data["policy"]["wordpress_id"] == start_wordpress_id,
                      "c1-native-recovery-selected-id-drift")
            role = "original" if start_wordpress_id == record["old_policy"]["wordpress_id"] else "candidate"
            info = self.identity.checked(start_wordpress_id, record, role)
            j.require(set(info["NetworkSettings"]["Networks"] or {}) == {up.NETWORK, up.C1_APP},
                      "c1-native-recovery-endpoints-missing")
        attempted = []
        try:
            attempted.append(database_id)
            self.run("start", database_id)
            def db_ready():
                self.database(record, self.one("network", up.NETWORK))
                self.run("exec", database_id, "healthcheck.sh", "--connect", "--innodb_initialized", timeout=8)
                return True
            boot.retry(db_ready)
            if start_wordpress_id is not None:
                attempted.append(start_wordpress_id)
                self.start(start_wordpress_id, record)
                def wp_ready():
                    self.identity.checked(start_wordpress_id, record, role)
                    return self.run("exec", start_wordpress_id, "php", "-r",
                                    'if(!@fsockopen("127.0.0.1",80))exit(1);',
                                    timeout=8) == b""
                boot.retry(wp_ready)
        except Exception:
            # Only exact identities that were verified stopped and attempted
            # by this invocation may be stopped here. Never remove anything.
            for identity in reversed(attempted):
                try:
                    if identity == database_id:
                        verified = self.database(record, self.one("network", up.NETWORK))
                        if verified["State"]["Running"]:
                            self.run("stop", "--time", "30", identity, timeout=45)
                    else:
                        self.identity.stop(identity, record, role)
                except Exception:
                    raise ValueError("c1-native-recovery-start-cleanup-unverified") from None
            raise

    def detach_and_park(self, identity, record):
        self.identity.stop(identity, record, "original")
        self.identity.disconnect(identity, record, "original", up.C1_APP, record["old_policy"]["app_network_id"])
        self.identity.disconnect(identity, record, "original", up.NETWORK, record["base_network_id"])
        self.identity.rename(identity, record, "original", PREVIOUS)

    def create_candidate(self, record):
        j.require(self.captured is not None, "c1-native-template-missing")
        try:
            candidate = self.runtime(record).create_candidate(self.captured, up.RELEASES / record["new_release"])
        finally:
            self.captured = None
        self.profile(self.one("container",candidate), dict(record, phase="candidate-recorded",candidate_id=candidate), "candidate")
        info = self.one("container",candidate)
        j.require(info["Name"] == "/" + NEXT and not info["State"]["Running"]
                  and set(info["NetworkSettings"]["Networks"] or {}) == {up.NETWORK},
                  "c1-native-candidate-not-stopped")
        return candidate

    def attach_and_promote(self, identity, record):
        self.identity.connect(identity, record, "candidate", up.C1_APP,
                              record["old_policy"]["app_network_id"], "172.30.246.3")
        self.identity.rename(identity, record, "candidate", up.WP)

    def replace_policy(self, previous, policy, record):
        old = record["old_policy"]
        new = dict(old, wordpress_id=record["candidate_id"])
        j.require(up.read_commerce_policy() == previous and policy in (old,new)
                  and previous in (old,new), "c1-native-policy-cas-failed")
        if previous == policy:
            return
        fd, name = tempfile.mkstemp(prefix=".c1-policy-",dir=up.C1_POLICY.parent)
        temp = Path(name)
        try:
            with os.fdopen(fd,"w") as stream:
                os.fchmod(stream.fileno(),0o600)
                json.dump(policy,stream,sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            j.require(up.read_commerce_policy() == previous, "c1-native-policy-cas-failed")
            os.replace(temp,up.C1_POLICY)
            directory = os.open(up.C1_POLICY.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temp.unlink(missing_ok=True)
        j.require(up.read_commerce_policy() == policy, "c1-native-policy-write-unverified")

    def start(self, identity, record):
        role = "original" if identity == record["old_policy"]["wordpress_id"] else "candidate"
        info = self.identity.checked(identity,record,role)
        j.require(info["Name"] == "/" + up.WP and set(info["NetworkSettings"]["Networks"] or {}) == {up.NETWORK,up.C1_APP}
                  and up.read_commerce_policy()["wordpress_id"] == identity, "c1-native-start-profile-drift")
        self.identity.start(identity,record,role)

    def remove_candidate(self, identity, record):
        self.identity.stop(identity, record, "candidate")
        self.identity.remove_stopped(identity, record, "candidate")

    def restore_original(self, identity, record):
        self.identity.rename(identity, record, "original", up.WP)
        self.identity.connect(identity, record, "original", up.NETWORK, record["base_network_id"], record["base_ip"])
        self.identity.connect(identity, record, "original", up.C1_APP, record["old_policy"]["app_network_id"], "172.30.246.3")

    def retire_previous(self, identity, record):
        j.require(record["phase"] == "committed", "c1-native-retire-before-commit")
        self.identity.remove_stopped(identity, record, "original")
