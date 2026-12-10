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


def container(name="bakata-recovery-wp-v3-20261208", release=RELEASE, mp=True, **changes):
    mounts = [{"Destination": "/var/www/html", "Type": "volume",
               "Name": "bakata-recovery-wp-data-v3-20261208", "RW": True}]
    relatives = ["wp-content/themes/bakata", "wp-content/plugins/bakata-core"]
    if mp:
        relatives.append("wp-content/plugins/woocommerce-mercadopago")
    for relative in relatives:
        mounts.append({"Destination": "/var/www/html/" + relative, "Type": "bind",
                       "Source": str(release / relative), "RW": False})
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
        "NetworkSettings": {"Networks": {upstream.NETWORK: {
            "Aliases": [name, "f" * 12, "db"]}}},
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
        values = iter(["0", "0", "200"])
        adapter_.php = lambda name, code: next(values)
        with patch.object(adapter.time, "sleep", lambda _: None):
            self.assertEqual(adapter_._retry_php("x", "code", {"200"}, "web", attempts=3), "200")

    def test_exhaustion_and_exec_failures_are_explicit(self):
        adapter_ = adapter.RuntimeAdapter()
        adapter_.php = lambda name, code: "0"
        with patch.object(adapter.time, "sleep", lambda _: None):
            with self.assertRaises(adapter.RuntimeAdapterError):
                adapter_._retry_php("x", "code", {"200"}, "web", attempts=3)
        calls = []
        def failing(name, code):
            calls.append(name)
            raise adapter.RuntimeAdapterError("exec-failed")
        adapter_.php = failing
        with patch.object(adapter.time, "sleep", lambda _: None):
            with self.assertRaises(adapter.RuntimeAdapterError):
                adapter_._retry_php("x", "code", {"ok"}, "db", attempts=2)
        self.assertEqual(calls, ["x", "x"])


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


if __name__ == "__main__":
    unittest.main(verbosity=2)
