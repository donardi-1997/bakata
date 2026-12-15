"""Recovery regressions; no Docker, production paths or network access."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import bakata_prod_runtime_adapter as adapter


OLD = "a" * 40 + "-" + "b" * 64
NEW = "c" * 40 + "-" + "d" * 64
IP = "172.20.0.4"


def swap(runtime, release=OLD, ip=IP, commerce=None):
    return {"schema": adapter.STATE_SCHEMA, "container": runtime.container,
            "release": release, "ip": ip, "commerce": commerce}


def consumer(runtime, name, release, address=None, commerce=None):
    mounts = [{"Destination": adapter.MOUNT_ROOT, "Type": "volume",
               "Name": runtime.volume, "RW": True}]
    mounts.extend({"Destination": adapter.MOUNT_ROOT + "/" + relative,
                   "Type": "bind", "Source": str(release / relative), "RW": False}
                  for relative in adapter.CODE_MOUNTS)
    networks = {} if address is None else {runtime.network: {"IPAddress": address}}
    if commerce is not None:
        networks[runtime.commerce.network] = {"IPAddress": commerce}
        mounts.append({"Destination": runtime.commerce.mount_target, "Type": "bind",
                       "Source": runtime.commerce.mount_source, "RW": False})
    return {
        "Id": name + "-identity", "Name": "/" + name, "Mounts": mounts,
        "Config": {"Image": runtime.image,
                   "Labels": {"bakata.purpose": adapter.upstream.PURPOSE},
                   "Env": ["WORDPRESS_DB_HOST=fixture", "WORDPRESS_DB_NAME=fixture",
                           "WORDPRESS_DB_USER=fixture", "WORDPRESS_DB_PASSWORD=fixture"]},
        "HostConfig": {"NetworkMode": runtime.network, "PortBindings": {},
                       "Privileged": False, "AutoRemove": False,
                       "ReadonlyRootfs": False, "RestartPolicy": {"Name": "no"}},
        "State": {"Running": False},
        "NetworkSettings": {"Networks": networks},
    }


class ReservedAddressModel(adapter.RuntimeAdapter):
    """Keep an endpoint reserved even on stop, until its owner is removed."""

    def __init__(self):
        super().__init__(releases=Path("/fixture/releases"))
        self.nodes, self.events = {}, []
        self.record = swap(self)
        self.old, self.new = self.releases / OLD, self.releases / NEW

    def inspect(self, name):
        return self.nodes.get(name)

    def _read_state(self):
        return self.record

    def _clear_state(self):
        self.events.append(("clear-state",))
        self.record = None

    def stop(self, name, timeout=20):
        self.events.append(("stop", name))
        self.nodes[name]["State"]["Running"] = False

    def remove(self, name):
        self.events.append(("remove", name))
        self.nodes.pop(name, None)

    def rename(self, old, new):
        self.events.append(("rename", old, new))
        self.nodes[new] = self.nodes.pop(old)
        self.nodes[new]["Name"] = "/" + new

    def start(self, name):
        self.events.append(("start", name))
        self.nodes[name]["State"]["Running"] = True

    def run(self, *args, **kwargs):
        if args[:2] != ("network", "connect"):
            raise AssertionError("Unexpected external command")
        _, _, flag, address, network, name = args
        assert flag == "--ip"
        for other, row in self.nodes.items():
            endpoint = row["NetworkSettings"]["Networks"].get(network, {})
            if other != name and endpoint.get("IPAddress") == address:
                raise adapter.RuntimeAdapterError("modeled-address-already-reserved")
        self.events.append(("connect", name, address))
        self.nodes[name]["NetworkSettings"]["Networks"][network] = {"IPAddress": address}
        return b""

    def verify(self, name, release, without_commerce_mount=False):
        self._validate(self.nodes[name], release,
                       without_commerce_mount=without_commerce_mount)
        assert self.nodes[name]["State"]["Running"]
        self.events.append(("verify", name, str(release)))
        return self.nodes[name]["Id"]


@unittest.skipUnless(os.name == "posix", "production absolute mount paths require POSIX")
class RecoveryAddressTests(unittest.TestCase):
    def assert_restored(self, runtime):
        self.assertEqual(runtime.release_of(runtime.nodes[runtime.container]),
                         runtime.old)
        self.assertEqual(runtime.nodes[runtime.container]["NetworkSettings"]
                         ["Networks"][runtime.network]["IPAddress"], IP)
        self.assertNotIn(runtime.next, runtime.nodes)
        removed = runtime.events.index(("remove", runtime.next))
        connected = runtime.events.index(("connect", runtime.container, IP))
        self.assertLess(removed, connected)
        self.assertIn(("verify", runtime.container, str(runtime.old)), runtime.events)

    def test_restore_releases_new_canonical_address_before_reconnect(self):
        runtime = ReservedAddressModel()
        runtime.nodes[runtime.container] = consumer(runtime, runtime.container, runtime.new, IP)
        runtime.nodes[runtime.previous] = consumer(runtime, runtime.previous, runtime.old)
        runtime._restore(runtime.old, IP)
        self.assert_restored(runtime)
        # The caller, not _restore, owns journal completion.
        self.assertIsNotNone(runtime.record)

    def test_restore_reconnects_journaled_commerce_endpoint_and_mount(self):
        runtime = ReservedAddressModel()
        commerce = runtime.commerce.address
        runtime.record = swap(runtime, commerce=commerce)
        runtime.nodes[runtime.container] = consumer(runtime, runtime.container, runtime.old)
        runtime.nodes[runtime.container]["Mounts"].append(
            {"Destination": runtime.commerce.mount_target, "Type": "bind",
             "Source": runtime.commerce.mount_source, "RW": False})
        runtime._restore(runtime.old, IP, commerce)
        connects = [event for event in runtime.events if event[0] == "connect"]
        self.assertEqual(connects, [("connect", runtime.container, IP),
                                    ("connect", runtime.container, commerce)])
        self.assertIn(runtime.commerce.mount_target,
                      {row["Destination"]
                       for row in runtime.nodes[runtime.container]["Mounts"]})

    def test_saved_endpoint_without_live_address_is_not_reconnected(self):
        runtime = ReservedAddressModel()
        commerce = runtime.commerce.address
        runtime.nodes[runtime.container] = consumer(
            runtime, runtime.container, runtime.old, IP, commerce)
        endpoint = runtime.nodes[runtime.container]["NetworkSettings"] \
            ["Networks"][runtime.commerce.network]
        endpoint["IPAddress"] = ""
        runtime._ensure_endpoints(runtime.container, IP, commerce)
        self.assertFalse([event for event in runtime.events if event[0] == "connect"])
        endpoint["IPAddress"] = "172.30.246.9"
        with self.assertRaisesRegex(adapter.RuntimeAdapterError,
                                    "restored-commerce-address-mismatch"):
            runtime._ensure_endpoints(runtime.container, IP, commerce)

    def test_reconcile_reconnects_journaled_commerce_endpoint(self):
        runtime = ReservedAddressModel()
        commerce = runtime.commerce.address
        runtime.record = swap(runtime, commerce=commerce)
        runtime.nodes[runtime.container] = consumer(runtime, runtime.container, runtime.old)
        runtime.nodes[runtime.container]["Mounts"].append(
            {"Destination": runtime.commerce.mount_target, "Type": "bind",
             "Source": runtime.commerce.mount_source, "RW": False})
        runtime.reconcile(runtime.old)
        connects = [event for event in runtime.events if event[0] == "connect"]
        self.assertEqual(connects, [("connect", runtime.container, IP),
                                    ("connect", runtime.container, commerce)])
        self.assertIsNone(runtime.record)

    def test_reconcile_disconnected_old_canonical_with_reserved_staging(self):
        for renamed in (False, True):
            with self.subTest(previous_needs_rename=renamed):
                runtime = ReservedAddressModel()
                old_name = runtime.previous if renamed else runtime.container
                runtime.nodes[old_name] = consumer(runtime, old_name, runtime.old)
                runtime.nodes[runtime.next] = consumer(runtime, runtime.next, runtime.new, IP)
                runtime.reconcile(runtime.old)
                self.assert_restored(runtime)
                self.assertIsNone(runtime.record)
                self.assertGreater(runtime.events.index(("clear-state",)),
                                   runtime.events.index(
                                       ("verify", runtime.container, str(runtime.old))))

    def test_disconnected_canonical_without_state_preserves_staging(self):
        runtime = ReservedAddressModel()
        runtime.record = None
        runtime.nodes[runtime.container] = consumer(runtime, runtime.container, runtime.old)
        runtime.nodes[runtime.next] = consumer(runtime, runtime.next, runtime.new, IP)
        with self.assertRaisesRegex(adapter.RuntimeAdapterError,
                                    "ambiguous-disconnected-runtime"):
            runtime.reconcile(runtime.old)
        self.assertIn(runtime.next, runtime.nodes)
        self.assertEqual(runtime.events, [])

    def test_address_mismatch_never_starts_or_verifies(self):
        for operation in ("restore", "reconcile"):
            with self.subTest(operation=operation):
                runtime = ReservedAddressModel()
                runtime.nodes[runtime.container] = consumer(
                    runtime, runtime.container, runtime.old, "172.20.0.9")
                with self.assertRaisesRegex(adapter.RuntimeAdapterError,
                                            "restored-address-mismatch"):
                    if operation == "restore":
                        runtime._restore(runtime.old, IP)
                    else:
                        runtime.reconcile(runtime.old)
                self.assertFalse(any(event[0] in ("start", "verify", "connect")
                                     for event in runtime.events))
                self.assertIsNotNone(runtime.record)

    def test_reconcile_rejects_foreign_staging_without_deleting_it(self):
        runtime = ReservedAddressModel()
        runtime.nodes[runtime.container] = consumer(runtime, runtime.container, runtime.old)
        foreign = consumer(runtime, runtime.next, runtime.new, IP)
        foreign["Config"]["Labels"]["bakata.purpose"] = "foreign"
        runtime.nodes[runtime.next] = foreign
        with self.assertRaisesRegex(adapter.RuntimeAdapterError,
                                    "unexpected-container-purpose"):
            runtime.reconcile(runtime.old)
        self.assertIn(runtime.next, runtime.nodes)
        self.assertEqual(runtime.events, [])

    def assert_foreign_staging_preserved(self, runtime, operation):
        foreign = consumer(runtime, runtime.next, runtime.new, IP)
        foreign["Config"]["Labels"]["bakata.purpose"] = "foreign"
        runtime.nodes[runtime.next] = foreign
        identities = {name: row["Id"] for name, row in runtime.nodes.items()}
        with self.assertRaisesRegex(adapter.RuntimeAdapterError,
                                    "unexpected-container-purpose"):
            operation()
        self.assertIs(runtime.nodes[runtime.next], foreign)
        self.assertEqual({name: row["Id"] for name, row in runtime.nodes.items()},
                         identities)
        self.assertFalse(any(event[0] in ("remove", "rename", "connect", "start",
                                         "verify", "clear-state")
                             for event in runtime.events))
        self.assertIsNotNone(runtime.record)

    def test_restore_without_previous_preserves_foreign_staging(self):
        runtime = ReservedAddressModel()
        runtime.nodes[runtime.container] = consumer(runtime, runtime.container, runtime.old)
        self.assert_foreign_staging_preserved(
            runtime, lambda: runtime._restore(runtime.old, IP))
        self.assertEqual(runtime.events, [])

    def test_restore_with_previous_preserves_foreign_staging(self):
        runtime = ReservedAddressModel()
        runtime.nodes[runtime.container] = consumer(runtime, runtime.container, runtime.new)
        runtime.nodes[runtime.previous] = consumer(runtime, runtime.previous, runtime.old)
        self.assert_foreign_staging_preserved(
            runtime, lambda: runtime._restore(runtime.old, IP))

    def test_reconcile_different_canonical_preserves_foreign_staging(self):
        runtime = ReservedAddressModel()
        runtime.nodes[runtime.container] = consumer(runtime, runtime.container, runtime.new)
        runtime.nodes[runtime.previous] = consumer(runtime, runtime.previous, runtime.old)
        self.assert_foreign_staging_preserved(
            runtime, lambda: runtime.reconcile(runtime.old))

    def test_restore_validates_previous_and_canonical_before_stop(self):
        for foreign_name in ("previous", "container"):
            with self.subTest(foreign=foreign_name):
                runtime = ReservedAddressModel()
                runtime.nodes[runtime.container] = consumer(
                    runtime, runtime.container, runtime.new, IP)
                runtime.nodes[runtime.previous] = consumer(
                    runtime, runtime.previous, runtime.old)
                foreign = runtime.nodes[getattr(runtime, foreign_name)]
                foreign["Config"]["Labels"]["bakata.purpose"] = "foreign"
                with self.assertRaisesRegex(adapter.RuntimeAdapterError,
                                            "unexpected-container-purpose"):
                    runtime._restore(runtime.old, IP)
                self.assertEqual(runtime.events, [])
                self.assertIsNotNone(runtime.record)

    def test_reconcile_different_foreign_canonical_is_not_stopped(self):
        runtime = ReservedAddressModel()
        runtime.nodes[runtime.container] = consumer(runtime, runtime.container, runtime.new, IP)
        runtime.nodes[runtime.previous] = consumer(runtime, runtime.previous, runtime.old)
        runtime.nodes[runtime.container]["Config"]["Labels"]["bakata.purpose"] = "foreign"
        with self.assertRaisesRegex(adapter.RuntimeAdapterError,
                                    "unexpected-container-purpose"):
            runtime.reconcile(runtime.old)
        self.assertEqual(runtime.events, [])
        self.assertIsNotNone(runtime.record)

    def test_clean_next_delegates_to_validated_cleanup(self):
        runtime = ReservedAddressModel()
        foreign = consumer(runtime, runtime.next, runtime.new, IP)
        foreign["Config"]["Labels"]["bakata.purpose"] = "foreign"
        runtime.nodes[runtime.next] = foreign
        with self.assertRaisesRegex(adapter.RuntimeAdapterError,
                                    "unexpected-container-purpose"):
            runtime._clean_next(runtime.old)
        self.assertIs(runtime.nodes[runtime.next], foreign)
        self.assertEqual(runtime.events, [])

    def test_reconcile_without_state_rejects_foreign_canonical_before_mutation(self):
        runtime = ReservedAddressModel()
        runtime.record = None
        runtime.nodes[runtime.container] = consumer(runtime, runtime.container, runtime.new, IP)
        runtime.nodes[runtime.previous] = consumer(runtime, runtime.previous, runtime.old)
        runtime.nodes[runtime.container]["Config"]["Labels"]["bakata.purpose"] = "foreign"
        identities = {name: row["Id"] for name, row in runtime.nodes.items()}
        with self.assertRaisesRegex(adapter.RuntimeAdapterError,
                                    "unexpected-container-purpose"):
            runtime.reconcile(runtime.old)
        self.assertEqual(runtime.events, [])
        self.assertEqual({name: row["Id"] for name, row in runtime.nodes.items()},
                         identities)
        self.assertIsNone(runtime.record)

    def test_restore_without_previous_rejects_foreign_canonical_before_connect(self):
        runtime = ReservedAddressModel()
        foreign = consumer(runtime, runtime.container, runtime.old)
        foreign["Config"]["Labels"]["bakata.purpose"] = "foreign"
        runtime.nodes[runtime.container] = foreign
        with self.assertRaisesRegex(adapter.RuntimeAdapterError,
                                    "unexpected-container-purpose"):
            runtime._restore(runtime.old, IP)
        self.assertEqual(runtime.events, [])
        self.assertIs(runtime.nodes[runtime.container], foreign)
        self.assertEqual(foreign["NetworkSettings"]["Networks"], {})
        self.assertFalse(foreign["State"]["Running"])
        self.assertIsNotNone(runtime.record)


@unittest.skipUnless(os.name == "posix", "POSIX custody and directory fsync")
class DurableStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.durable, self.legacy = root / "durable", root / "legacy"
        self.durable.mkdir(mode=0o700)
        self.legacy.mkdir(mode=0o700)
        self.enterContext(patch.object(adapter, "STATE", self.durable))
        self.enterContext(patch.object(adapter, "LEGACY_STATE", self.legacy))
        # Explicit state is intentional: Python binds the constructor default
        # before constants are patched. Equality still selects migration.
        self.runtime = adapter.RuntimeAdapter(state=self.durable)
        self.value = swap(self.runtime)

    def write_file(self, directory, value):
        path = directory / "swap.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        path.chmod(0o600)
        return path

    def test_default_is_persistent_not_legacy_run(self):
        default = adapter.RuntimeAdapter.__init__.__kwdefaults__["state"]
        self.assertEqual(default, Path("/var/lib/bakata-prod-runtime-adapter"))

    def test_v1_journal_reads_as_the_default_profile(self):
        legacy = self.write_file(self.legacy, {
            "schema": adapter.LEGACY_STATE_SCHEMA, "container": self.runtime.container,
            "release": self.value["release"], "ip": self.value["ip"]})
        self.assertEqual(self.runtime._read_state(), self.value)
        self.assertFalse(legacy.exists())
        self.assertEqual(json.loads((self.durable / "swap.json").read_text()),
                         self.value)

    def test_legacy_migrates_and_survives_new_instance_without_legacy(self):
        legacy = self.write_file(self.legacy, self.value)
        self.assertEqual(self.runtime._read_state(), self.value)
        self.assertFalse(legacy.exists())
        durable = self.durable / "swap.json"
        self.assertEqual(durable.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.durable.stat().st_mode & 0o777, 0o700)
        self.legacy.rmdir()  # Model loss of /run, without any reboot.
        fresh = adapter.RuntimeAdapter(state=self.durable)
        self.assertEqual(fresh._read_state(), self.value)

    def test_matching_legacy_and_durable_remove_only_legacy(self):
        self.runtime._write_state(self.value)
        durable = self.durable / "swap.json"
        original = durable.read_bytes()
        legacy = self.write_file(self.legacy, self.value)
        self.assertEqual(self.runtime._read_state(), self.value)
        self.assertEqual(durable.read_bytes(), original)
        self.assertFalse(legacy.exists())

    def test_conflicting_states_preserve_both(self):
        self.runtime._write_state(self.value)
        legacy = self.write_file(self.legacy, swap(self.runtime, ip="172.20.0.8"))
        paths = (self.durable / "swap.json", legacy)
        originals = [path.read_bytes() for path in paths]
        with self.assertRaisesRegex(adapter.RuntimeAdapterError, "conflicting-swap-state"):
            self.runtime._read_state()
        self.assertEqual([path.read_bytes() for path in paths], originals)

    def test_invalid_legacy_blocks_even_with_valid_durable(self):
        for durable_present in (False, True):
            for invalid in ("schema", "mode", "json", "symlink"):
                with self.subTest(durable=durable_present, invalid=invalid):
                    if durable_present:
                        self.runtime._write_state(self.value)
                    legacy = self.legacy / "swap.json"
                    bad = dict(self.value, schema="unknown")
                    self.write_file(self.legacy, bad if invalid == "schema" else self.value)
                    if invalid == "mode":
                        legacy.chmod(0o644)
                    elif invalid == "json":
                        legacy.write_text("{", encoding="utf-8")
                    elif invalid == "symlink":
                        legacy.unlink()
                        legacy.symlink_to(self.legacy / "missing")
                    with self.assertRaises((adapter.RuntimeAdapterError, ValueError)):
                        self.runtime._read_state()
                    self.assertTrue(legacy.exists() or legacy.is_symlink())
                    self.assertEqual((self.durable / "swap.json").exists(), durable_present)
                    if durable_present:
                        self.assertEqual(self.runtime._read_state_file(
                            self.durable / "swap.json"), self.value)
                    legacy.unlink()

    def test_invalid_durable_does_not_fall_back_to_valid_legacy(self):
        durable = self.write_file(self.durable, dict(self.value, ip="invalid"))
        legacy = self.write_file(self.legacy, self.value)
        with self.assertRaisesRegex(adapter.RuntimeAdapterError, "invalid-swap-state"):
            self.runtime._read_state()
        self.assertTrue(durable.exists())
        self.assertTrue(legacy.exists())

    def test_failed_durable_write_preserves_legacy(self):
        legacy = self.write_file(self.legacy, self.value)
        with patch.object(self.runtime, "_write_state", side_effect=OSError("modeled-fsync")):
            with self.assertRaises(OSError):
                self.runtime._read_state()
        self.assertEqual(json.loads(legacy.read_text()), self.value)


class RecoveryDeadlineTests(unittest.TestCase):
    def test_deadline_expires_between_loop_and_call_without_negative_timeout(self):
        runtime = adapter.RuntimeAdapter()
        runtime.php = Mock()
        with patch.object(adapter.time, "monotonic", side_effect=[0.0, 0.99, 1.01]), \
                patch.object(adapter.time, "sleep") as sleep:
            with self.assertRaisesRegex(adapter.RuntimeAdapterError, "web-deadline:attempts=0"):
                runtime._retry_php("fixture", "code", {"200"}, "web", budget=1)
        runtime.php.assert_not_called()
        sleep.assert_not_called()

    def test_database_lost_connection_is_retried(self):
        runtime = adapter.RuntimeAdapter()
        runtime.php = Mock(side_effect=["err2006", "ok"])
        with patch.object(adapter.time, "sleep") as sleep:
            self.assertEqual(runtime._retry_php("fixture", "code", {"ok"}, "database"), "ok")
        self.assertEqual(runtime.php.call_count, 2)
        sleep.assert_called_once_with(0.25)
        for call in runtime.php.call_args_list:
            self.assertGreater(call.kwargs["timeout"], 0)
            self.assertLessEqual(call.kwargs["timeout"], 5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
