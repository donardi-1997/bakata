import copy
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import bakata_prod_runtime_adapter as base
import bakata_prod_upstream as up
import bakata_c1_swap_journal as ledger
from bakata_c1_runtime_profile import CommerceRuntime
from test_bci_runtime_adapter import container, SECRET
from test_bci_c1_swap_journal import record, ident


def profile(row, release, candidate=False, running=True):
    name = up.WP
    value = container(name, release=release)
    value["Id"] = row["candidate_id"] if candidate else row["old_policy"]["wordpress_id"]
    value["State"] = {"Running": running}
    if candidate:
        value["Config"]["Labels"]["bakata.c1.transaction"] = row["transaction"]
    value["Mounts"].append({"Destination": up.C1_CLIENT_TARGET, "Type": "bind",
                            "Source": up.C1_CLIENT_SOURCE, "RW": False})
    value["NetworkSettings"]["Networks"][up.NETWORK].update(
        NetworkID=row["base_network_id"], IPAddress=row["base_ip"],
        IPAMConfig={"IPv4Address": row["base_ip"]})
    value["NetworkSettings"]["Networks"][up.C1_APP] = {
        "NetworkID": row["old_policy"]["app_network_id"],
        "IPAddress": "172.30.246.3", "IPAMConfig": {"IPv4Address": "172.30.246.3"}}
    return value


class RuntimeProfileTests(unittest.TestCase):
    def test_original_and_candidate_reuse_immutable_profile(self):
        row = ledger.advance(record(), "candidate-recorded", ident(9))
        runtime = CommerceRuntime(row)
        for candidate in (False, True):
            release = runtime.releases / row["new_release" if candidate else "old_release"]
            value = profile(row, release, candidate)
            runtime._validate(value, release)
            with self.assertRaises(base.RuntimeAdapterError):
                base.RuntimeAdapter()._validate(value, release)

    def test_rejects_foreign_id_mount_network_label_and_ip(self):
        row = ledger.advance(record(), "candidate-recorded", ident(9))
        runtime = CommerceRuntime(row)
        release = runtime.releases / row["new_release"]
        for change in (lambda v: v.update(Id=ident(99)),
                       lambda v: v["Mounts"][-1].update(RW=True),
                       lambda v: v["NetworkSettings"]["Networks"].update(foreign={}),
                       lambda v: v["Config"]["Labels"].update({"bakata.c1.transaction": ident(99)}),
                       lambda v: v["NetworkSettings"]["Networks"][up.C1_APP].update(IPAddress="172.30.246.4")):
            value = profile(row, release, True)
            change(value)
            with self.assertRaises(base.RuntimeAdapterError):
                runtime._validate(value, release)

    def test_original_dynamic_base_address_refused_before_swap(self):
        row = record()
        runtime = CommerceRuntime(row)
        release = runtime.releases / row["old_release"]
        value = profile(row, release)
        value["NetworkSettings"]["Networks"][up.NETWORK]["IPAMConfig"] = None
        with self.assertRaisesRegex(base.RuntimeAdapterError, "static-address-drift"):
            runtime._validate(value, release)

    def test_stopped_deferred_endpoint_is_never_accepted_running(self):
        row = ledger.advance(record(), "candidate-recorded", ident(9))
        runtime = CommerceRuntime(row)
        release = runtime.releases / row["new_release"]
        value = profile(row, release, True, running=False)
        value["NetworkSettings"]["Networks"][up.C1_APP]["NetworkID"] = ""
        runtime._validate(value, release)
        value["State"]["Running"] = True
        with self.assertRaises(base.RuntimeAdapterError):
            runtime._validate(value, release)

    @unittest.skipUnless(hasattr(os, "memfd_create"), "Linux anonymous environment custody")
    def test_anonymous_descriptor_passed_only_to_docker_create(self):
        runtime = CommerceRuntime(record())
        config = {"Env": ["WORDPRESS_DB_PASSWORD="+SECRET]}
        with runtime._environment_file(config) as path:
            fd = int(path.name)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with patch("bakata_c1_runtime_profile.subprocess.run", return_value=Mock(returncode=0, stdout=b"id")) as run:
                runtime.run("create", "--env-file", str(path))
                self.assertEqual(run.call_args.kwargs["pass_fds"], (fd,))
                with self.assertRaises(base.RuntimeAdapterError):
                    runtime.run("inspect", "foreign")
        self.assertFalse(path.exists())
        self.assertIsNone(runtime._env_fd)

    def test_no_release_apply_and_native_verification_delegation(self):
        row = ledger.advance(record(), "candidate-recorded", ident(9))
        runtime = CommerceRuntime(row)
        release = runtime.releases / row["new_release"]
        with self.assertRaises(base.RuntimeAdapterError):
            runtime.apply(release)
        runtime.run = Mock(return_value=b"")
        with patch.object(base.RuntimeAdapter, "verify", return_value=ident(9)) as verify:
            self.assertEqual(runtime.verify_runtime(ident(9), release), ident(9))
            verify.assert_called_once_with(ident(9), release)
        self.assertIn("--user", runtime.run.call_args.args)

    @unittest.skipUnless(hasattr(os, "memfd_create"), "Linux anonymous environment custody")
    def test_create_preserves_template_and_adds_only_pinned_mount_and_label(self):
        row = record()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runtime = CommerceRuntime(row, releases=root, state=root/"state")
            old, new = root/row["old_release"], root/row["new_release"]
            for path in (old, new):
                for relative in base.CODE_MOUNTS:
                    (path/relative).mkdir(parents=True)
            value = profile(row, old)
            observed = []
            def run(*args, **kwargs):
                self.assertNotIn(SECRET, " ".join(args))
                envfile = Path(args[args.index("--env-file")+1])
                self.assertEqual(envfile.stat().st_mode & 0o777, 0o600)
                self.assertIn(SECRET, envfile.read_text())
                observed.append(args)
                return (ident(9)+"\n").encode()
            runtime.run = run
            self.assertEqual(runtime.create_candidate(value, new), ident(9))
            args = observed[0]
            self.assertIn("bakata.c1.transaction="+row["transaction"], args)
            self.assertIn("type=bind,source="+up.C1_CLIENT_SOURCE+",target="+up.C1_CLIENT_TARGET+",readonly", args)
            self.assertIn(row["base_ip"], args)
            self.assertFalse(runtime.state.exists())
            value["Config"]["Env"].append("BROKEN=a\nb")
            with self.assertRaisesRegex(base.RuntimeAdapterError, "environment-format"):
                runtime.create_candidate(value, new)


if __name__ == "__main__":
    unittest.main()
