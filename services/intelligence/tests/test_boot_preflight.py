from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from intelligence import boot_preflight
from intelligence.boot_preflight import (database_container, evaluate,
    SCHEMA, STOPS, UNITS, PERMANENT_STOPS)

RELEASE = Path(tempfile.gettempdir())/"releases"/"3899853-ba9677ab"
ADMISSION = {"composite_runtime": {"manifest": str(RELEASE/"runtime-manifest.json"),
                                   "sha256": "b"*64}}
ENGINE = "28a044cc-239f-43fc-8f80-0a9d7c642faf"
RUNS = {name: "pilot-"+str(index)*16
        for index, (name, _) in enumerate(PERMANENT_STOPS, start=1)}
# Pristine custodied pins, captured before setUp patches the module dict.
PINNED = dict(boot_preflight.EXPECTED_SHA256)


def inventory():
    return {
        "wp": [{"Type": "bind", "Source": str(RELEASE/"wp-content/plugins/bakata-core"),
                "Destination": "/var/www/html/wp-content/plugins/bakata-core", "RW": False}],
        "db": [{"Type": "volume", "Source": "/var/lib/docker/volumes/db/_data",
                "Destination": "/var/lib/mysql", "RW": True}],
    }


def units(installed=UNITS):
    return {name: {"load": "loaded" if name in installed else "not-found",
                   "active": "inactive", "enabled": "static"} for name in UNITS}


def intent_bytes(run):
    return json.dumps({"schema": "bakata-live-stop-intent-v1",
                       "binding": {"run": run}}, sort_keys=True).encode()


@contextmanager
def root_owned(uid_overrides=None):
    """Present root ownership while preserving the fixtures' real modes.

    ``uid_overrides`` maps an absolute path string to a uid presented
    instead of 0, for the non-root-parent custody test.
    """
    original = Path.lstat
    overrides = uid_overrides or {}

    def metadata(path):
        info = original(path)
        return SimpleNamespace(st_mode=info.st_mode,
                               st_uid=overrides.get(str(path), 0), st_gid=0,
                               st_nlink=info.st_nlink, st_size=info.st_size,
                               st_dev=info.st_dev, st_ino=info.st_ino,
                               st_mtime_ns=info.st_mtime_ns)

    with patch.object(Path, "lstat", metadata):
        yield


class BootPreflightTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.base = self.root/"research"
        self.boot = self.root/"research-boot"
        self.boot.mkdir()
        self.intent_paths = {}
        expected = {}
        for name, relative in PERMANENT_STOPS:
            state = self.base/relative
            state.mkdir(parents=True)
            if os.name == "posix":
                # path.parent is the loader's state directory and must
                # carry the _state custody (root:root 0700; ownership is
                # presented by root_owned()). Intermediate components
                # keep their default modes on purpose.
                state.chmod(0o700)
            raw = intent_bytes(RUNS[name])
            self._write_intent(state/"current.json", RUNS[name])
            self.intent_paths[name] = state/"current.json"
            if name in boot_preflight.EXPECTED_SHA256:
                expected[name] = hashlib.sha256(raw).hexdigest()
        patcher = patch.dict(boot_preflight.EXPECTED_SHA256, expected)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _write_intent(self, path, run):
        path = Path(path)
        path.write_bytes(intent_bytes(run))
        if os.name == "posix":
            path.chmod(0o600)

    def evaluate(self, **changes):
        options = dict(hostname="ip-172-26-7-217", admission=ADMISSION, engine=ENGINE,
                       mounts=inventory(), units=units(), base=self.base,
                       boot_root=self.boot, policy={"approved": False})
        options.update(changes)
        uid_overrides = options.pop("uid_overrides", None)
        with root_owned(uid_overrides):
            return evaluate(**options)

    def test_ready_when_observations_complete(self):
        result = self.evaluate()
        self.assertEqual(result["schema"], SCHEMA)
        self.assertEqual(result["blocked"], [])
        self.assertTrue(result["ready"])
        self.assertEqual(result["wordpress"], "wp")
        self.assertEqual(result["database"], "db")
        self.assertFalse(result["installation_authorized"])
        self.assertFalse(result["activation"])

    def test_six_stops_reported_by_exact_table_and_sha(self):
        result = self.evaluate()
        reports = result["stops"]
        self.assertEqual([item["name"] for item in reports],
                         [name for name, _ in PERMANENT_STOPS])
        for item in reports:
            self.assertEqual(item["state"], "present")
            self.assertEqual(item["table"], "bk_stop_"+RUNS[item["name"]][-16:])
            raw = self.intent_paths[item["name"]].read_bytes()
            self.assertEqual(item["intent_sha256"],
                             hashlib.sha256(raw).hexdigest())
            if item["name"] in boot_preflight.EXPECTED_SHA256:
                self.assertEqual(item["expected_sha256"], item["intent_sha256"])
            else:
                self.assertIsNone(item["expected_sha256"])

    def test_custodied_pins_match_source_constants(self):
        from intelligence.research_live_historical_stop import ENTRIES
        pinned = {str(state): digest for state, digest, _, _ in ENTRIES}
        self.assertEqual(
            PINNED["guarded-boot-audit-c8c018e"],
            pinned["/var/lib/bakata-research/guarded-boot-audit-c8c018e/state/stop"])
        self.assertEqual(
            PINNED["guarded-rehearsal-kill-audit"],
            pinned["/var/lib/bakata-research/guarded-rehearsal-kill-audit/stop"])
        from intelligence.catalog_census_runtime import STOCK_STOP_SHA
        self.assertEqual(
            PINNED["live-egress-stock-pilot-069c6f9"],
            STOCK_STOP_SHA)

    def test_missing_invalid_and_duplicate_stops_block_by_name(self):
        self.intent_paths["live-egress-pages-4-13"].unlink()
        result = self.evaluate()
        self.assertIn("permanent-stop-missing:live-egress-pages-4-13",
                      result["blocked"])
        report = next(item for item in result["stops"]
                      if item["name"] == "live-egress-pages-4-13")
        self.assertEqual(report["state"], "missing")
        self.assertIsNone(report["table"])
        self._write_intent(self.intent_paths["live-egress-pages-4-13"],
                           RUNS["live-egress-pages-4-13"])
        self.intent_paths["live-egress"].write_text("{}")
        result = self.evaluate()
        self.assertIn("permanent-stop-intent-invalid:live-egress", result["blocked"])
        self._write_intent(self.intent_paths["live-egress"], RUNS["live-egress"])
        self._write_intent(self.intent_paths["live-egress-pages-5-13"],
                           RUNS["live-egress-pages-4-13"])
        result = self.evaluate()
        self.assertIn("permanent-stop-table-duplicate:bk_stop_"
                      + RUNS["live-egress-pages-4-13"][-16:], result["blocked"])

    def test_symlink_intent_is_blocked_and_never_followed(self):
        link = self.intent_paths["live-egress"]
        target = self.intent_paths["live-egress-pages-5-13"]
        link.unlink()
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("symlink fixtures unavailable on this filesystem")
        result = self.evaluate()
        self.assertIn("permanent-stop-intent-invalid:live-egress",
                      result["blocked"])
        report = next(item for item in result["stops"]
                      if item["name"] == "live-egress")
        self.assertEqual(report["state"], "invalid")
        self.assertIsNone(report["table"])
        self.assertIsNone(report["intent_sha256"])
        target_report = next(item for item in result["stops"]
                             if item["name"] == "live-egress-pages-5-13")
        self.assertEqual(target_report["state"], "present")

    def test_symlink_component_below_base_is_blocked(self):
        state = self.base/"live-egress"
        parked = self.root/"parked-live-egress"
        state.rename(parked)
        try:
            state.symlink_to(parked, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlink fixtures unavailable on this filesystem")
        result = self.evaluate()
        self.assertIn("permanent-stop-intent-invalid:live-egress",
                      result["blocked"])
        report = next(item for item in result["stops"]
                      if item["name"] == "live-egress")
        self.assertEqual(report["state"], "invalid")
        self.assertIsNone(report["table"])
        self.assertIsNone(report["intent_sha256"])

    @unittest.skipUnless(os.name == "posix", "POSIX mode fixture required")
    def test_wrong_mode_intent_is_blocked_until_restored_to_0600(self):
        path = self.intent_paths["live-egress"]
        path.chmod(0o644)
        if stat.S_IMODE(path.lstat().st_mode) != 0o644:
            self.skipTest("filesystem does not honour POSIX modes")
        result = self.evaluate()
        self.assertIn("permanent-stop-intent-invalid:live-egress",
                      result["blocked"])
        self.assertFalse(result["ready"])
        report = next(item for item in result["stops"]
                      if item["name"] == "live-egress")
        self.assertEqual(report["state"], "invalid")
        self.assertIsNone(report["table"])
        self.assertIsNone(report["intent_sha256"])
        path.chmod(0o600)
        result = self.evaluate()
        self.assertNotIn("permanent-stop-intent-invalid:live-egress",
                         result["blocked"])
        self.assertTrue(result["ready"])

    @unittest.skipUnless(os.name == "posix", "POSIX mode fixture required")
    def test_non_private_parent_directory_blocks_until_0700(self):
        # research_live_stop._state demands root:root 0700 on the state
        # directory (path.parent of current.json); a 0755 parent with a
        # perfectly valid intent must block by name here instead of
        # reporting present/ready and failing later in the real loader.
        cases = (("live-egress", self.base/"live-egress"),
                 ("guarded-boot-audit-c8c018e",
                  self.base/"guarded-boot-audit-c8c018e/state/stop"))
        for name, parent in cases:
            with self.subTest(name=name):
                parent.chmod(0o755)
                if stat.S_IMODE(parent.lstat().st_mode) != 0o755:
                    self.skipTest("filesystem does not honour POSIX modes")
                result = self.evaluate()
                self.assertIn("permanent-stop-intent-invalid:"+name,
                              result["blocked"])
                self.assertFalse(result["ready"])
                report = next(item for item in result["stops"]
                              if item["name"] == name)
                self.assertEqual(report["state"], "invalid")
                self.assertIsNone(report["table"])
                self.assertIsNone(report["intent_sha256"])
                parent.chmod(0o700)
                result = self.evaluate()
                self.assertNotIn("permanent-stop-intent-invalid:"+name,
                                 result["blocked"])
                self.assertTrue(result["ready"])

    def test_non_root_parent_directory_blocks(self):
        parent = self.base/"live-egress"
        result = self.evaluate(uid_overrides={str(parent): 1000})
        self.assertIn("permanent-stop-intent-invalid:live-egress",
                      result["blocked"])
        self.assertFalse(result["ready"])
        report = next(item for item in result["stops"]
                      if item["name"] == "live-egress")
        self.assertEqual(report["state"], "invalid")
        self.assertIsNone(report["table"])
        self.assertIsNone(report["intent_sha256"])

    def test_sha_drift_against_custodied_pin_blocks(self):
        with patch.dict(boot_preflight.EXPECTED_SHA256,
                        {"live-egress-stock-pilot-069c6f9": "0"*64}):
            result = self.evaluate()
        self.assertIn("permanent-stop-sha-drift:live-egress-stock-pilot-069c6f9",
                      result["blocked"])
        report = next(item for item in result["stops"]
                      if item["name"] == "live-egress-stock-pilot-069c6f9")
        self.assertEqual(report["state"], "sha-drift")
        self.assertEqual(report["expected_sha256"], "0"*64)

    def test_egress_unit_breaks_legacy_preflight_but_not_readiness(self):
        self.assertFalse(self.evaluate()["legacy_preflight_compatible"])
        absent = self.evaluate(units={name: {"load": "not-found", "active": "inactive",
                                             "enabled": ""} for name in UNITS})
        self.assertTrue(absent["legacy_preflight_compatible"])
        self.assertIn("boot-unit-missing:"+UNITS[0], absent["blocked"])

    def test_blockers_are_explicit(self):
        result = self.evaluate(engine="not-a-uuid", policy={"approved": True},
                               mounts={"wp": inventory()["wp"]})
        self.assertIn("engine-identity-invalid", result["blocked"])
        self.assertIn("policy-already-approved", result["blocked"])
        self.assertIn("database-discovery-not-unique", result["blocked"])
        self.assertFalse(result["ready"])
        active = {**units(), "bakata-live-egress-stop.service":
                  {"load": "loaded", "active": "active", "enabled": "static"}}
        self.assertIn("boot-unit-active:bakata-live-egress-stop.service",
                      self.evaluate(units=active)["blocked"])
        self.assertIn("permanent-stop-missing:live-egress",
                      self.evaluate(base=self.root/"empty")["blocked"])
        self.assertIn("boot-runtime-missing",
                      self.evaluate(boot_root=self.root/"absent")["blocked"])

    def test_database_discovery(self):
        self.assertEqual(database_container(inventory()), "db")
        for mounts in ({}, {"a": inventory()["db"], "b": inventory()["db"]},
                       {"a": [{"Type": "volume", "Destination": "/var/lib/mysql", "RW": False}]},
                       {"a": [{"Type": "bind", "Destination": "/var/lib/mysql", "RW": True}]}):
            with self.subTest(mounts=mounts), self.assertRaises(ValueError):
                database_container(mounts)


if __name__ == "__main__":
    unittest.main()
