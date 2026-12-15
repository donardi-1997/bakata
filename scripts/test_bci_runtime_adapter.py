import json
import os
from pathlib import Path, PurePosixPath
import tempfile
import unittest
from unittest.mock import patch

import bakata_prod_runtime_adapter as adapter
import bakata_prod_upstream as upstream

RELEASE = PurePosixPath("/srv/bakata/releases/" + "a" * 40 + "-" + "b" * 64)
SECRET = "TOP-SECRET-ENV-VALUE"


def container(name=upstream.WP, release=RELEASE, mp=True, commerce=False, **changes):
    mounts = [{"Destination": "/var/www/html", "Type": "volume",
               "Name": upstream.WP_VOLUME, "RW": True}]
    relatives = ["wp-content/themes/bakata", "wp-content/plugins/bakata-core"]
    if mp:
        relatives.append("wp-content/plugins/woocommerce-mercadopago")
    for relative in relatives:
        mounts.append({"Destination": "/var/www/html/" + relative, "Type": "bind",
                       "Source": str(release / relative), "RW": False})
    networks = {upstream.NETWORK: {"Aliases": [name, "f" * 12, "db"]}}
    if commerce:
        networks[upstream.COMMERCE.network] = {
            "IPAddress": upstream.COMMERCE.address, "Aliases": [name]}
        mounts.append({"Destination": upstream.COMMERCE.mount_target, "Type": "bind",
                       "Source": upstream.COMMERCE.mount_source, "RW": False})
    value = {
        "Id": "f" * 64, "Name": "/" + name,
        "Config": {"Image": upstream.WP_IMAGE,
                   "Env": ["WORDPRESS_DB_HOST=db:3306", "WORDPRESS_DB_NAME=fixture",
                           "WORDPRESS_DB_USER=fixture", "WORDPRESS_DB_PASSWORD=" + SECRET],
                   "Labels": {"bakata.purpose": upstream.PURPOSE},
                   "User": "", "WorkingDir": "", "Healthcheck": None,
                   "Entrypoint": ["docker-entrypoint.sh"], "Cmd": ["apache2-foreground"]},
        "HostConfig": {"NetworkMode": upstream.NETWORK, "PortBindings": {},
                       "Privileged": False, "CapAdd": None, "Devices": [],
                       "AutoRemove": False, "RestartPolicy": {"Name": "no"},
                       "ReadonlyRootfs": False, "Memory": 671088640, "NanoCpus": 1000000000},
        "Mounts": mounts,
        "NetworkSettings": {"Networks": networks},
    }
    for key, target in changes.items():
        section, field = key.split("__", 1)
        value[section][field] = target
    return value


class AdapterValidationTests(unittest.TestCase):
    def setUp(self):
        self.adapter = adapter.RuntimeAdapter()

    def test_exact_profile_and_effective_release(self):
        config, host = self.adapter._validate(container(), RELEASE)
        self.assertEqual(host["PortBindings"], {})
        self.assertEqual(self.adapter.release_of(container()), RELEASE)
        self.assertEqual(len(config["Env"]), 4)

    def test_absent_purpose_label_matches_reviewed_empty_value(self):
        for labels in ({}, None):
            row = container()
            row["Config"]["Labels"] = labels
            self.adapter._validate(row, RELEASE)

    def test_observed_proxy_binding_is_validated_but_never_recreated(self):
        row = container()
        row["HostConfig"]["PortBindings"] = upstream.WP_PORTS
        self.adapter._validate(row, RELEASE)
        self.assertNotIn('"--publish"', Path(adapter.__file__).read_text())

    def test_reviewed_commerce_profile_is_opt_in_and_exact(self):
        self.adapter._validate(container(), RELEASE)
        self.adapter._validate(container(commerce=True), RELEASE)
        mutations = {
            "third-network": lambda row: row["NetworkSettings"]["Networks"].update(
                {"other": {}}),
            "wrong-address": lambda row: row["NetworkSettings"]["Networks"][
                upstream.COMMERCE.network].update(IPAddress="172.30.246.4"),
            "mount-source": lambda row: row["Mounts"][-1].update(Source="/etc/other"),
            "mount-rw": lambda row: row["Mounts"][-1].update(RW=True),
            "mount-type": lambda row: row["Mounts"][-1].update(Type="volume"),
            "mount-missing": lambda row: row["Mounts"].pop(),
            "mount-target": lambda row: row["Mounts"][-1].update(
                Destination="/run/other"),
        }
        for label, mutation in mutations.items():
            with self.subTest(profile=label):
                row = container(commerce=True)
                mutation(row)
                with self.assertRaises(adapter.RuntimeAdapterError):
                    self.adapter._validate(row, RELEASE)
        row = container()
        row["Mounts"].append({"Destination": upstream.COMMERCE.mount_target,
                              "Type": "bind", "Source": upstream.COMMERCE.mount_source,
                              "RW": False})
        with self.assertRaises(adapter.RuntimeAdapterError):
            self.adapter._validate(row, RELEASE)

    def test_disconnected_swap_state_is_only_relaxed_during_recovery(self):
        row = container(commerce=True)
        del row["NetworkSettings"]["Networks"][upstream.NETWORK]
        with self.assertRaises(adapter.RuntimeAdapterError):
            self.adapter._validate(row, RELEASE)
        self.adapter._validate(row, RELEASE, connected=False)
        row = container(commerce=True)
        del row["NetworkSettings"]["Networks"][upstream.COMMERCE.network]
        with self.assertRaises(adapter.RuntimeAdapterError):
            self.adapter._validate(row, RELEASE)
        self.adapter._validate(row, RELEASE, connected=False)
        row = container(commerce=True)
        row["NetworkSettings"]["Networks"]["other"] = {}
        with self.assertRaises(adapter.RuntimeAdapterError):
            self.adapter._validate(row, RELEASE, connected=False)
        # A stopped container keeps the saved endpoint but loses its address.
        row = container(commerce=True)
        row["NetworkSettings"]["Networks"][upstream.COMMERCE.network]["IPAddress"] = ""
        self.adapter._validate(row, RELEASE, connected=False)
        with self.assertRaises(adapter.RuntimeAdapterError):
            self.adapter._validate(row, RELEASE)
        row["NetworkSettings"]["Networks"][upstream.COMMERCE.network]["IPAddress"] = \
            "172.30.246.4"
        with self.assertRaises(adapter.RuntimeAdapterError):
            self.adapter._validate(row, RELEASE, connected=False)

    def test_rejects_identity_mount_and_privilege_drift(self):
        mutations = {
            "Config__Image": "wordpress:latest",
            "HostConfig__PortBindings": {"80/tcp": [{"HostIp": "0.0.0.0", "HostPort": "80"}]},
            "HostConfig__Privileged": True,
            "HostConfig__NetworkMode": "bridge",
            "Config__Labels": {"bakata.purpose": "other"},
        }
        for key, value in mutations.items():
            with self.subTest(change=key):
                with self.assertRaises(adapter.RuntimeAdapterError):
                    self.adapter._validate(container(**{key: value}), RELEASE)
        for change in (lambda row: row["Mounts"][1].update(RW=True),
                       lambda row: row["Mounts"][1].update(Source=str(RELEASE.parent / ("c" * 40 + "-" + "d" * 64) / "wp-content/themes/bakata")),
                       lambda row: row["Mounts"].append({"Destination": "/etc", "Type": "bind",
                                                         "Source": "/etc", "RW": False}),
                       lambda row: row["Config"].update(Env=[])):
            row = container()
            change(row)
            with self.assertRaises(adapter.RuntimeAdapterError):
                self.adapter._validate(row, RELEASE)

    def test_tree_digest_uses_only_mounted_inventory(self):
        manifest = {"files": [
            {"path": "wp-content/plugins/bakata-core/a.php", "sha256": "1" * 64, "bytes": 1},
            {"path": "wp-content/themes/bakata/style.css", "sha256": "2" * 64, "bytes": 2},
            {"path": "wp-content/plugins/woocommerce-mercadopago/x.php", "sha256": "3" * 64, "bytes": 3},
            {"path": "wp-content/plugins/other/y.php", "sha256": "4" * 64, "bytes": 4},
        ]}
        value = self.adapter.expected_tree(manifest)
        self.assertEqual(value, adapter.RuntimeAdapter.tree_digest([
            ("wp-content/plugins/bakata-core/a.php", "1" * 64, 1),
            ("wp-content/plugins/woocommerce-mercadopago/x.php", "3" * 64, 3),
            ("wp-content/themes/bakata/style.css", "2" * 64, 2),
        ]))
        with self.assertRaises(adapter.RuntimeAdapterError):
            self.adapter.expected_tree({"files": []})


class AdapterReadinessTests(unittest.TestCase):
    def test_retries_bounded_until_ready(self):
        adapter_ = adapter.RuntimeAdapter()
        for accepted, results in [({"200"}, ["0", "503", "200"]),
                                  ({"ok"}, ["err2002", "ok"])]:
            values = iter(results)
            adapter_.php = lambda name, code, **kw: next(values)
            with patch.object(adapter.time, "sleep") as sleep:
                self.assertIn(adapter_._retry_php("x", "code", accepted, "probe"), accepted)
                self.assertEqual(sleep.call_args_list[0].args, (0.25,))

    def test_exhaustion_and_exec_failures_are_explicit(self):
        adapter_ = adapter.RuntimeAdapter()
        clock = [0.0]
        timeouts = []
        def unavailable(name, code, *, timeout):
            timeouts.append(timeout)
            clock[0] += timeout
            raise adapter.subprocess.TimeoutExpired("sanitized", timeout)
        adapter_.php = unavailable
        with patch.object(adapter.time, "monotonic", lambda: clock[0]), \
                patch.object(adapter.time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay)):
            with self.assertRaisesRegex(adapter.RuntimeAdapterError, "web-deadline"):
                adapter_._retry_php("x", "code", {"200"}, "web", budget=6)
        self.assertEqual(clock[0], 6)
        self.assertTrue(all(0 < value <= 5 for value in timeouts))
        calls = []
        def failing(name, code, **kw):
            calls.append(name)
            raise adapter.RuntimeAdapterError("exec-failed")
        adapter_.php = failing
        with patch.object(adapter.time, "sleep") as sleep:
            with self.assertRaisesRegex(adapter.RuntimeAdapterError, "exec-failed"):
                adapter_._retry_php("x", "code", {"ok"}, "db")
            sleep.assert_not_called()
        self.assertEqual(calls, ["x"])

    def test_permanent_http_and_database_errors_fail_immediately(self):
        for value in ("403", "404", "err1045", "err1049", "bad"):
            adapter_ = adapter.RuntimeAdapter()
            adapter_.php = lambda *args, **kw: value
            with patch.object(adapter.time, "sleep") as sleep:
                with self.assertRaisesRegex(adapter.RuntimeAdapterError, "permanent"):
                    adapter_._retry_php("x", "code", {"ok"}, "probe")
                sleep.assert_not_called()

    def test_backoff_is_capped_and_late_success_is_not_go(self):
        clock, delays = [0.0], []
        def sleep(delay):
            delays.append(delay)
            clock[0] += delay
        adapter_ = adapter.RuntimeAdapter()
        adapter_.php = lambda *args, **kw: "503"
        with patch.object(adapter.time, "monotonic", lambda: clock[0]), \
                patch.object(adapter.time, "sleep", sleep):
            with self.assertRaisesRegex(adapter.RuntimeAdapterError, "deadline"):
                adapter_._retry_php("x", "code", {"200"}, "web", budget=7)
        self.assertEqual(clock[0], 7)
        self.assertEqual(delays[:4], [0.25, 0.5, 1.0, 2])
        self.assertTrue(all(delay <= 2 for delay in delays))
        def late(*args, **kw):
            clock[0] += 2
            return "200"
        adapter_.php = late
        with patch.object(adapter.time, "monotonic", lambda: clock[0]):
            with self.assertRaisesRegex(adapter.RuntimeAdapterError, "deadline"):
                adapter_._retry_php("x", "code", {"200"}, "web", budget=1)


@unittest.skipUnless(os.name == "posix", "0600 env custody requires POSIX")
class AdapterCreateTests(unittest.TestCase):
    def test_env_is_private_transient_and_never_in_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            release = root / "releases" / ("a" * 40 + "-" + "b" * 64)
            for relative in adapter.CODE_MOUNTS:
                (release / relative).mkdir(parents=True)
            state = root / "state"
            state.mkdir(mode=0o700)
            adapter_ = adapter.RuntimeAdapter(releases=root / "releases", state=state)
            calls, observed = [], []
            def run(*args, input=None, timeout=120):
                calls.append(args)
                if args[0] == "create":
                    envfile = Path(args[args.index("--env-file") + 1])
                    observed.append((envfile.exists(),
                                     oct(envfile.stat().st_mode & 0o777),
                                     envfile.read_text()))
                return b""
            adapter_.run = run
            adapter_.create("next", container(), release)
            self.assertEqual(observed[0][0:2], (True, "0o600"))
            self.assertIn(SECRET, observed[0][2])
            self.assertFalse(any(SECRET in " ".join(call) for call in calls))
            self.assertEqual(list(state.iterdir()), [])
            aliases = [call[call.index("--network-alias") + 1]
                       for call in calls if "--network-alias" in call]
            self.assertEqual(aliases, ["db"])
            mounts = [call[index + 1] for call in calls
                      for index, value in enumerate(call[:-1]) if value == "--mount"]
            self.assertEqual(len(mounts), 4)
            self.assertTrue(all("target=/var/www/html" in item for item in mounts))
            self.assertEqual(sum(",readonly" in item for item in mounts), 3)

    def test_commerce_endpoints_and_mount_are_reproduced(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            release = root / "releases" / ("a" * 40 + "-" + "b" * 64)
            for relative in adapter.CODE_MOUNTS:
                (release / relative).mkdir(parents=True)
            state = root / "state"
            state.mkdir(mode=0o700)
            adapter_ = adapter.RuntimeAdapter(releases=root / "releases", state=state)
            network = {"Name": adapter.COMMERCE.network, "Internal": True,
                       "Driver": "bridge",
                       "IPAM": {"Config": [{"Subnet": str(adapter.COMMERCE.subnet)}]}}
            calls = []
            def run(*args, input=None, timeout=120):
                calls.append(args)
                if args[:2] == ("network", "inspect"):
                    return json.dumps([network]).encode()
                return b""
            adapter_.run = run
            adapter_.create("next", container(commerce=True), release,
                            address="172.19.0.3")
            create = next(call for call in calls if call[0] == "create")
            self.assertEqual(create[create.index("--network") + 1], upstream.NETWORK)
            self.assertEqual(create[create.index("--ip") + 1], "172.19.0.3")
            mounts = [call[index + 1] for call in calls
                      for index, value in enumerate(call[:-1]) if value == "--mount"]
            self.assertIn("type=bind,source=" + adapter.COMMERCE.mount_source
                          + ",target=" + adapter.COMMERCE.mount_target + ",readonly",
                          mounts)
            self.assertEqual([call for call in calls if call[:2] == ("network", "connect")],
                             [("network", "connect", "--ip", adapter.COMMERCE.address,
                               adapter.COMMERCE.network, "next")])
            self.assertFalse(any("--publish" in call for call in calls))

    def test_unreviewed_commerce_network_is_rejected_before_create(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            release = root / "releases" / ("a" * 40 + "-" + "b" * 64)
            for relative in adapter.CODE_MOUNTS:
                (release / relative).mkdir(parents=True)
            state = root / "state"
            state.mkdir(mode=0o700)
            adapter_ = adapter.RuntimeAdapter(releases=root / "releases", state=state)
            network = {"Name": adapter.COMMERCE.network, "Internal": False,
                       "Driver": "bridge",
                       "IPAM": {"Config": [{"Subnet": str(adapter.COMMERCE.subnet)}]}}
            calls = []
            def run(*args, input=None, timeout=120):
                calls.append(args)
                if args[:2] == ("network", "inspect"):
                    return json.dumps([network]).encode()
                return b""
            adapter_.run = run
            with self.assertRaisesRegex(adapter.RuntimeAdapterError,
                                        "unexpected-commerce-network"):
                adapter_.create("next", container(commerce=True), release)
            self.assertFalse(any(call[0] == "create" for call in calls))


if __name__ == "__main__":
    unittest.main(verbosity=2)
