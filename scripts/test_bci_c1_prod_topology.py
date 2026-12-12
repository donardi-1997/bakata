"""Pure topology contracts. No production paths are written; no Docker calls."""
import contextlib
import tempfile
from pathlib import Path, PurePosixPath
import unittest
from unittest.mock import patch, Mock

import bakata_prod_upstream as up
import bakata_prod_boot as boot
import bakata_prod_runtime_adapter as adapter
import bakata_prod_release_executor as executor

REL = PurePosixPath("/srv/bakata/releases/" + "a"*40 + "-" + "b"*64)
W, D, G, N, C, O = ("1"*64, "2"*64, "3"*64, "4"*64, "5"*64, "7"*64)


def bind(source, target):
    return {"Type": "bind", "Source": str(source), "Destination": target, "RW": False}


def endpoint(net, address, static=False, running=True):
    return {"NetworkID": net, "IPAddress": address if running else "",
            "IPAMConfig": {"IPv4Address": address} if static else None,
            "GlobalIPv6Address": ""}


def fixture(active=False, running=True, gateway_running=True):
    def row(ident, name, image, volume, dest, address):
        mounts = [{"Type": "volume", "Destination": dest, "Name": volume, "RW": True}]
        if name == up.WP:
            mounts.extend(bind(REL / relative, dest + "/" + relative) for relative in up.CODE_MOUNTS)
        return {"id": ident, "name": "/" + name, "image": image, "purpose": up.PURPOSE,
                "network": up.NETWORK, "ports": {}, "running": running, "restart": "no",
                "networks": {up.NETWORK: endpoint(N, address, running=running)}, "mounts": mounts}
    wp = row(W, up.WP, up.WP_IMAGE, "bakata-recovery-wp-data-v3-20261208", "/var/www/html", "172.20.0.3")
    db = row(D, up.DB, up.DB_IMAGE, "bakata-recovery-db-data-v3-20261208", "/var/lib/mysql", "172.20.0.2")
    net = {"Id": N, "Name": up.NETWORK, "Driver": "bridge", "Internal": True,
           "IPAM": {"Config": [{"Subnet": str(up.SUBNET)}]},
           "Containers": {W: {"Name": up.WP, "IPv4Address": "172.20.0.3/16"},
                          D: {"Name": up.DB, "IPv4Address": "172.20.0.2/16"}} if running else {}}
    if not active:
        return net, wp, db, None
    wp["networks"][up.C1_APP] = endpoint(C, "172.30.246.3", True, running)
    wp["mounts"].append(bind(up.C1_CLIENT_SOURCE, up.C1_CLIENT_TARGET))
    policy = {"schema": "bakata-c1-wordpress-topology-v1", "wordpress_id": W,
              "gateway_id": G, "gateway_image": "sha256:" + "6"*64, "app_network_id": C,
              "outbound_network_id": O}
    app = {"Id": C, "Name": up.C1_APP, "Driver": "bridge", "Internal": True,
           "EnableIPv6": False, "Labels": {"com.docker.compose.project": up.C1_PROJECT},
           "IPAM": {"Config": [{"Subnet": up.C1_SUBNET}]}, "Containers": {}}
    if running:
        app["Containers"][W] = {"IPv4Address": "172.30.246.3/28"}
    if gateway_running:
        app["Containers"][G] = {"IPv4Address": "172.30.246.2/28"}
    gw = {"Id": G, "Image": policy["gateway_image"],
          "Config": {"Labels": {"com.docker.compose.project": up.C1_PROJECT,
                                "com.docker.compose.service": "gateway"}},
          "HostConfig": {"Privileged": False, "ReadonlyRootfs": True, "PortBindings": {},
                         "RestartPolicy": {"Name": "no"}, "CapDrop": ["ALL"],
                         "SecurityOpt": ["no-new-privileges:true"],
                         "CapAdd": ["NET_ADMIN","NET_BIND_SERVICE","SETUID","SETGID","CHOWN","DAC_OVERRIDE","KILL"]},
          "Mounts": [bind("/etc/bakata-commerce/pki/proxy", "/run/commerce-secrets")],
          "State": {"Running": gateway_running},
          "NetworkSettings": {"Networks": {up.C1_APP: endpoint(C,"172.30.246.2",True,gateway_running),
                                         up.C1_OUT: endpoint(O, "172.31.0.2", running=gateway_running)}}}
    outbound = {"Id": O, "Name": up.C1_OUT, "Driver": "bridge", "Internal": False,
                "EnableIPv6": False, "Labels": {"com.docker.compose.project": up.C1_PROJECT},
                "Containers": {G: {"IPv4Address": "172.31.0.2/16"}} if gateway_running else {}}
    return net, wp, db, (policy, app, gw, outbound)


class TopologyContracts(unittest.TestCase):
    def assert_both(self, data):
        net, wp, db, c1 = data
        self.assertEqual(up.resolve(net, wp, db, REL, commerce=c1), "172.20.0.3:80")
        self.assertEqual(boot.validate_pinned(net, wp, db, REL, commerce=c1), (True, True))

    def deny_both(self, data):
        net, wp, db, c1 = data
        with self.assertRaises((ValueError, KeyError)):
            up.resolve(net, wp, db, REL, commerce=c1)
        with self.assertRaises((ValueError, KeyError)):
            boot.validate_pinned(net, wp, db, REL, commerce=c1)

    def test_baseline_and_explicit_c1(self):
        self.assert_both(fixture())
        self.assert_both(fixture(active=True))

    def test_unapproved_second_network_rejected(self):
        net, wp, db, _ = fixture(active=True)
        self.deny_both((net, wp, db, None))

    def test_boot_allows_stopped_gateway_without_disabling_store(self):
        self.assert_both(fixture(active=True, gateway_running=False))
        net, wp, db, c1 = fixture(active=True, running=False, gateway_running=False)
        self.assertEqual(boot.validate_pinned(net, wp, db, REL, commerce=c1), (False, False))

    def test_foreign_endpoint_rejected(self):
        data = fixture(active=True)
        data[3][1]["Containers"]["f"*64] = {"IPv4Address": "172.30.246.4/28"}
        self.deny_both(data)

    def test_noninternal_network_rejected(self):
        data = fixture(active=True)
        data[3][1]["Internal"] = False
        self.deny_both(data)

    def test_wrong_gateway_image_rejected(self):
        data = fixture(active=True)
        data[3][2]["Image"] = "sha256:" + "f"*64
        self.deny_both(data)

    def test_gateway_privilege_drift_rejected(self):
        data = fixture(active=True)
        data[3][2]["HostConfig"]["Privileged"] = True
        self.deny_both(data)

    def test_wrong_client_mount_rejected(self):
        for key, value in (("RW", True), ("Source", "/tmp/foreign")):
            with self.subTest(key=key):
                data = fixture(active=True)
                data[1]["mounts"][-1][key] = value
                self.deny_both(data)

    def test_database_still_single_network(self):
        data = fixture(active=True)
        data[2]["networks"][up.C1_APP] = {}
        self.deny_both(data)

    def test_wrong_static_address_rejected(self):
        data = fixture(active=True)
        data[1]["networks"][up.C1_APP]["IPAMConfig"]["IPv4Address"] = "172.30.246.4"
        self.deny_both(data)

    def test_preflight_refuses_before_any_release_mutation(self):
        runtime = adapter.RuntimeAdapter()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            marker, journal, current = (root / x for x in ("marker", "journal", "current"))
            events = []
            @contextlib.contextmanager
            def lock():
                events.append("locked")
                yield
            def check():
                self.assertEqual(events, ["locked"])
                runtime.release_preflight()
            with patch.object(up, "commerce_policy_present", return_value=True), \
                 patch.object(executor, "_point") as point, patch.object(executor, "write_journal") as write:
                with self.assertRaisesRegex(ValueError, "commerce-runtime-swap-not-supported"):
                    executor.install(release=REL, backup=root, current=current,
                                     journal=journal, marker=marker, lock_factory=lock,
                                     smoke=Mock(), runtime_apply=runtime.apply,
                                     runtime_preflight=check, migration_policy="no-data-change")
                point.assert_not_called()
                write.assert_not_called()
                self.assertFalse(marker.exists())

    def test_outbound_foreign_endpoint_rejected(self):
        data = fixture(active=True)
        data[3][3]["Containers"][W] = {"IPv4Address": "172.31.0.4/16"}
        self.deny_both(data)

    def test_outbound_network_identity_rejected(self):
        data = fixture(active=True)
        data[3][3]["Id"] = "e"*64
        self.deny_both(data)

    def test_gateway_secret_mount_and_security_options(self):
        for key in ("mount", "security"):
            with self.subTest(key=key):
                data = fixture(active=True)
                if key == "mount":
                    data[3][2]["Mounts"][0]["RW"] = True
                else:
                    data[3][2]["HostConfig"]["SecurityOpt"] = []
                self.deny_both(data)

    def test_adapter_blocks_before_reconcile_or_release_read(self):
        runtime = adapter.RuntimeAdapter()
        with patch.object(up, "commerce_policy_present", return_value=True), \
             patch.object(runtime, "reconcile") as reconcile, patch.object(runtime, "release") as release:
            with self.assertRaisesRegex(adapter.RuntimeAdapterError, "commerce-runtime-swap-not-supported"):
                runtime.apply(REL)
            reconcile.assert_not_called()
            release.assert_not_called()


if __name__ == "__main__":
    unittest.main()
