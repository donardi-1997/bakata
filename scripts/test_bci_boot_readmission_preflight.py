from pathlib import Path
import tempfile
import unittest

from research_boot_readmission_preflight import (database_container, evaluate,
    SCHEMA, STOPS, UNITS)

RELEASE = Path(tempfile.gettempdir())/"releases"/"3899853-ba9677ab"
ADMISSION = {"composite_runtime": {"manifest": str(RELEASE/"runtime-manifest.json"),
                                   "sha256": "b"*64}}
ENGINE = "28a044cc-239f-43fc-8f80-0a9d7c642faf"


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


class BootPreflightTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.base = self.root/"research"
        self.boot = self.root/"research-boot"
        self.boot.mkdir()
        for name in STOPS:
            (self.base/name).mkdir(parents=True)
            (self.base/name/"current.json").write_text("{}")

    def evaluate(self, **changes):
        options = dict(hostname="ip-172-26-0-229", admission=ADMISSION, engine=ENGINE,
                       mounts=inventory(), units=units(), base=self.base,
                       boot_root=self.boot, policy={"approved": False})
        options.update(changes)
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
