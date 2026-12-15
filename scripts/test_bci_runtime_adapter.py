import base64
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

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


class CommerceClientAdapterTests(unittest.TestCase):
    def test_content_check_runs_as_web_user_and_stays_generic(self):
        runtime = adapter.RuntimeAdapter()
        runtime.php = Mock(return_value="ok")
        self.assertIsNone(runtime._commerce_client("wp"))
        call = runtime.php.call_args
        self.assertEqual(call.kwargs["user"], adapter.RuntimeAdapter.WEB_USER)
        self.assertIn(json.dumps(runtime.commerce.mount_target), call.args[1])
        self.assertIn(json.dumps(runtime.COMMERCE_PROXY), call.args[1])
        for result in ("invalid", "wordpress:leaked-value"):
            with self.subTest(result=result):
                runtime.php = Mock(return_value=result)
                with self.assertRaisesRegex(adapter.RuntimeAdapterError,
                                            "^commerce-client-invalid$") as caught:
                    runtime._commerce_client("wp")
                self.assertNotIn("leaked-value", str(caught.exception))
        runtime.php = Mock(side_effect=adapter.RuntimeAdapterError("docker-operation-failed"))
        with self.assertRaisesRegex(adapter.RuntimeAdapterError, "^commerce-client-invalid$"):
            runtime._commerce_client("wp")

    def test_verify_requires_content_only_when_commerce_is_attached(self):
        manifest = {"files": [{"path": "wp-content/themes/bakata/style.css",
                               "sha256": "2" * 64, "bytes": 2}]}
        runtime = adapter.RuntimeAdapter()
        runtime._validate = Mock()
        runtime._commerce_network = Mock()
        runtime._commerce_client = Mock()
        runtime.manifest = Mock(return_value=(b"", manifest))
        runtime.php = Mock(return_value=runtime.expected_tree(manifest))
        runtime._retry_php = Mock()
        runtime.inspect = Mock(return_value={**container(),
                                             "State": {"Running": True}})
        runtime.verify("wp", RELEASE)
        runtime._commerce_client.assert_not_called()
        runtime.inspect = Mock(return_value={**container(commerce=True),
                                             "State": {"Running": True}})
        runtime.verify("wp", RELEASE)
        runtime._commerce_client.assert_called_once_with("wp")


@unittest.skipUnless(shutil.which("php"), "PHP CLI unavailable")
class CommerceClientPhpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.pem = self.root / "ca.pem"
        self.pem.write_text("-----BEGIN CERTIFICATE-----\n"
                            + base64.b64encode(b"fixture").decode()
                            + "\n-----END CERTIFICATE-----\n")
        (self.root / "proxy-ca.pem").write_text(self.pem.read_text())
        self.config = {"proxy": adapter.RuntimeAdapter.COMMERCE_PROXY,
                       "credential": "wordpress:synthetic-only",
                       "proxy_ca": str(self.root / "proxy-ca.pem"),
                       "provider_ca": str(self.pem)}
        self.write()

    def write(self, **changes):
        (self.root / "config.json").write_text(
            json.dumps({**self.config, **changes}))

    def result(self):
        code = adapter.RuntimeAdapter.COMMERCE_CLIENT % (
            json.dumps(str(self.root)),
            json.dumps(adapter.RuntimeAdapter.COMMERCE_PROXY))
        process = subprocess.run([shutil.which("php"), "-n", "-r", code],
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual(process.returncode, 0, process.stderr)
        return process.stdout

    def test_valid_client_material(self):
        self.assertEqual(self.result(), "ok")

    def test_config_must_be_a_json_object(self):
        for raw in ("{", "[]", '"text"', "null"):
            with self.subTest(raw=raw):
                (self.root / "config.json").write_text(raw)
                self.assertEqual(self.result(), "invalid")

    def test_proxy_must_be_the_reviewed_exact_value(self):
        for value in ("https://bakata-commerce-proxy:8444", "http://bakata-commerce-proxy:8443",
                      "https://evil.invalid:8443", None):
            with self.subTest(proxy=value):
                self.write(proxy=value)
                self.assertEqual(self.result(), "invalid")

    def test_credential_prefix_and_nonempty_value(self):
        for value in ("", "wordpress:", "admin:synthetic", "wordpress:bad\nvalue", 7):
            with self.subTest(credential=value):
                self.write(credential=value)
                self.assertEqual(self.result(), "invalid")

    def test_ca_paths_must_be_readable_valid_pem(self):
        for key in ("proxy_ca", "provider_ca"):
            with self.subTest(path=key):
                self.write(**{key: str(self.root / "missing.pem")})
                self.assertEqual(self.result(), "invalid")
                bad = self.root / ("bad-" + key + ".pem")
                bad.write_text("not a certificate")
                self.write(**{key: str(bad)})
                self.assertEqual(self.result(), "invalid")
                bad.write_text("-----BEGIN CERTIFICATE-----\n!!!!\n"
                               "-----END CERTIFICATE-----\n")
                self.write(**{key: str(bad)})
                self.assertEqual(self.result(), "invalid")
                self.write(**{key: str(self.root)})
                self.assertEqual(self.result(), "invalid")
        (self.root / "proxy-ca.pem").unlink()
        self.assertEqual(self.result(), "invalid")


class AdoptModel(adapter.RuntimeAdapter):
    """In-memory Docker model for the one-time commerce adoption."""

    def __init__(self, root, *, mounted=False, commerce_members=()):
        self.release_path = Path(root) / "releases" / RELEASE.name
        for relative in adapter.CODE_MOUNTS:
            (self.release_path / relative).mkdir(parents=True, exist_ok=True)
        (Path(root) / "state").mkdir(mode=0o700, exist_ok=True)
        super().__init__(releases=Path(root) / "releases", current=Path(root) / "current",
                         state=Path(root) / "state", database=upstream.DB)
        self.nodes, self.events, self.record = {}, [], None
        self.fail_verify = set()
        self.commerce_network = {
            "Name": self.commerce.network, "Internal": True, "Driver": "bridge",
            "Id": "commerce-id",
            "IPAM": {"Config": [{"Subnet": str(self.commerce.subnet)}]},
            "Containers": {self.container + "-id": {
                "Name": self.container,
                "IPv4Address": self.commerce.address + "/28"}}}
        for member in commerce_members:
            self.commerce_network["Containers"][member + "-id"] = {
                "Name": member, "IPv4Address": "172.30.246.4/28"}
        row = container(release=self.release_path, commerce=True)
        row["Id"] = self.container + "-id"
        row["State"] = {"Running": True}
        row["NetworkSettings"]["Networks"] = {
            self.network: {"IPAddress": self.primary_address,
                           "Aliases": [self.container]},
            self.commerce.network: {"IPAddress": self.commerce.address,
                                    "Aliases": [self.container]}}
        if not mounted:
            row["Mounts"] = [mount for mount in row["Mounts"]
                             if mount["Destination"] != self.commerce.mount_target]
        self.nodes[self.container] = row

    def release(self):
        return self.release_path

    def inspect(self, name):
        return self.nodes.get(name)

    def _read_state(self):
        return self.record

    def _write_state(self, value):
        self.events.append(("write-state", value["commerce"]))
        self.record = value

    def _clear_state(self):
        self.events.append(("clear-state",))
        self.record = None

    def run(self, *args, input=None, timeout=120):
        self.events.append(args)
        if args[:2] == ("network", "inspect"):
            return json.dumps([self.commerce_network]).encode()
        if args[:2] == ("network", "disconnect"):
            _, _, network, name = args
            self.nodes[name]["NetworkSettings"]["Networks"].pop(network, None)
            return b""
        if args[:2] == ("network", "connect"):
            _, _, flag, address, network, name = args
            self.assert_flag(flag)
            self.nodes[name]["NetworkSettings"]["Networks"][network] = {
                "IPAddress": address}
            return b""
        raise AssertionError("unexpected docker call: " + " ".join(args[:2]))

    @staticmethod
    def assert_flag(value):
        if value != "--ip":
            raise AssertionError("unexpected network flag")

    def stop(self, name, timeout=20):
        self.events.append(("stop", name))
        self.nodes[name]["State"]["Running"] = False

    def start(self, name):
        self.events.append(("start", name))
        self.nodes[name]["State"]["Running"] = True

    def rename(self, old, new):
        self.events.append(("rename", old, new))
        self.nodes[new] = self.nodes.pop(old)
        self.nodes[new]["Name"] = "/" + new

    def remove(self, name):
        if name in self.nodes:
            self.events.append(("remove", name))
            self.nodes.pop(name)

    def create(self, name, template, release, address=None, adopt=False):
        self.events.append(("create", name, adopt, address))
        row = json.loads(json.dumps(template))
        row["Id"] = name + "-id"
        row["Name"] = "/" + name
        row["State"] = {"Running": False}
        if adopt:
            row["Mounts"].append({"Destination": self.commerce.mount_target,
                                  "Type": "bind",
                                  "Source": self.commerce.mount_source, "RW": False})
        row["NetworkSettings"]["Networks"] = {
            self.network: {"IPAddress": address, "Aliases": [name]},
            self.commerce.network: {"IPAddress": self.commerce.address,
                                    "Aliases": [name]}}
        self.nodes[name] = row

    def verify(self, name, release, without_commerce_mount=False):
        self.events.append(("verify", name, without_commerce_mount))
        row = self.nodes[name]
        self._validate(row, Path(release),
                       without_commerce_mount=without_commerce_mount)
        if name in self.fail_verify:
            raise adapter.RuntimeAdapterError("injected-verify-failure")
        return row["Id"]


@unittest.skipUnless(os.name == "posix", "production absolute mount paths require POSIX")
class AdoptCommerceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_adopt_moves_mounted_container_and_keeps_previous(self):
        model = AdoptModel(self.root)
        old_id = model.nodes[model.container]["Id"]
        identity = model.adopt_commerce()
        live = model.nodes[model.container]
        self.assertNotEqual(identity, old_id)
        self.assertEqual(live["Id"], identity)
        self.assertTrue(live["State"]["Running"])
        self.assertEqual(live["NetworkSettings"]["Networks"][model.network]["IPAddress"],
                         model.primary_address)
        self.assertEqual(live["NetworkSettings"]["Networks"][
            model.commerce.network]["IPAddress"], model.commerce.address)
        self.assertIn(model.commerce.mount_target,
                      {row["Destination"] for row in live["Mounts"]})
        previous = model.nodes[model.previous]
        self.assertEqual(previous["Id"], old_id)
        self.assertEqual(previous["NetworkSettings"]["Networks"], {})
        self.assertNotIn(("remove", model.previous), model.events)
        self.assertIsNone(model.record)
        self.assertLess(model.events.index(("write-state", model.commerce.address)),
                        model.events.index(("stop", model.container)))
        self.assertIn(("create", model.next, True, model.primary_address), model.events)
        self.assertIn(("verify", model.next, False), model.events)
        self.assertIn(("verify", model.container, False), model.events)

    def test_adopt_is_idempotent_noop_when_mount_present(self):
        model = AdoptModel(self.root, mounted=True)
        identity = model.nodes[model.container]["Id"]
        self.assertEqual(model.adopt_commerce(), identity)
        self.assertEqual(model.events, [])
        self.assertEqual(model.adopt_commerce(), identity)

    def test_adopt_rejects_unreviewed_deviations_without_mutating(self):
        def wrong_mount(model, change):
            mounts = model.nodes[model.container]["Mounts"]
            mount = next((row for row in mounts
                          if row["Destination"] == model.commerce.mount_target), None)
            if mount is None:
                mount = {"Destination": model.commerce.mount_target, "Type": "bind",
                         "Source": model.commerce.mount_source, "RW": False}
                mounts.append(mount)
            mount.update(change)
        mutations = {
            "extra-network": lambda m: m.nodes[m.container]["NetworkSettings"][
                "Networks"].update({"other": {}}),
            "wrong-primary-address": lambda m: m.nodes[m.container]["NetworkSettings"][
                "Networks"][m.network].update(IPAddress="172.19.0.9"),
            "wrong-commerce-address": lambda m: m.nodes[m.container]["NetworkSettings"][
                "Networks"][m.commerce.network].update(IPAddress="172.30.246.4"),
            "wrong-mount-source": lambda m: wrong_mount(m, {"Source": "/etc/other"}),
            "wrong-mount-rw": lambda m: wrong_mount(m, {"RW": True}),
            "commerce-not-internal": lambda m: m.commerce_network.update(Internal=False),
            "journal-present": lambda m: setattr(m, "record", {
                "schema": adapter.STATE_SCHEMA, "container": m.container,
                "release": RELEASE.name, "ip": m.primary_address,
                "commerce": m.commerce.address}),
            "staging-present": lambda m: m.nodes.update(
                {m.next: dict(m.nodes[m.container])}),
        }
        for label, mutation in mutations.items():
            with self.subTest(deviation=label):
                model = AdoptModel(self.root)
                mutation(model)
                with self.assertRaises(adapter.RuntimeAdapterError):
                    model.adopt_commerce()
                self.assertFalse([event for event in model.events
                                  if event[0] in ("stop", "create", "rename", "remove")])
                self.assertIn(model.container, model.nodes)
                self.assertTrue(model.nodes[model.container]["State"]["Running"])

    def test_adopt_rejects_database_on_commerce(self):
        model = AdoptModel(self.root, commerce_members=[upstream.DB])
        with self.assertRaisesRegex(adapter.RuntimeAdapterError,
                                    "adopt-database-on-commerce"):
            model.adopt_commerce()

    def test_adopt_rolls_back_after_verify_failure(self):
        model = AdoptModel(self.root)
        old_id = model.nodes[model.container]["Id"]
        model.fail_verify.add(model.next)
        with self.assertRaisesRegex(adapter.RuntimeAdapterError,
                                    "runtime-adopt-failed-rolled-back"):
            model.adopt_commerce()
        restored = model.nodes[model.container]
        self.assertEqual(restored["Id"], old_id)
        self.assertTrue(restored["State"]["Running"])
        self.assertEqual(restored["NetworkSettings"]["Networks"][model.network][
            "IPAddress"], model.primary_address)
        self.assertEqual(restored["NetworkSettings"]["Networks"][
            model.commerce.network]["IPAddress"], model.commerce.address)
        self.assertNotIn(model.commerce.mount_target,
                         {row["Destination"] for row in restored["Mounts"]})
        self.assertNotIn(model.next, model.nodes)
        self.assertIsNone(model.record)


if __name__ == "__main__":
    unittest.main(verbosity=2)
