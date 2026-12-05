from copy import deepcopy
from pathlib import Path
import unittest
from bth_guard import validate
from bth_report import report, PHASES

ROOT = Path("/fixture")
PROJECT = "bth-123-1-a"


def fixture():
    return {"name": PROJECT,
            "services": {n: {"image":"fixture@sha256:"+"a"*64, "networks":{"default":None}}
                         for n in ("db","wordpress","cli")},
            "volumes": {n: {"name":PROJECT+"_"+n} for n in ("db_data","wp_data")},
            "networks":{"default":{"name":PROJECT+"_default","internal":True}}}


class BTHTest(unittest.TestCase):
    def test_scope(self):
        validate(fixture(), PROJECT, ROOT, True)

    def test_reject_shared_volume_or_network(self):
        for section, name, field, value in (
            ("volumes","db_data","name","bakata_db_data"),
            ("volumes","wp_data","external",True),
            ("networks","default","internal",False),
            ("networks","default","name","bakata_default"),
        ):
            row = fixture()
            row[section][name][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate(row, PROJECT, ROOT, True)

    def test_reject_privilege_image_mount_port(self):
        for field, value in (("privileged",True),("image","wordpress:latest"),
            ("volumes",[{"type":"bind","source":"/var/run/docker.sock","read_only":True}]),
            ("ports",[{"host_ip":"0.0.0.0","published":"18081","target":80}])):
            row = fixture()
            row["services"]["wordpress"][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate(row, PROJECT, ROOT, True)

    def test_clone_rejects_even_loopback_publication(self):
        row = fixture()
        row["services"]["wordpress"]["ports"] = [{"host_ip":"127.0.0.1","published":"18081","target":80}]
        with self.assertRaises(ValueError):
            validate(row, PROJECT, ROOT, True)

    def test_reject_production_project(self):
        with self.assertRaises(ValueError):
            validate(fixture(), "bakata", ROOT, True)

    def test_complete_report(self):
        result = report("\n".join(p+"\t2\tsuccess" for p in PHASES))
        self.assertTrue(result["complete"])
        self.assertEqual(result["sum_phase_seconds"], 18)

    def test_partial_and_invalid_report(self):
        self.assertFalse(report("snapshot\t4\tfailure")["complete"])
        for text in ("snapshot\t-2\tsuccess", "snapshot\t1\tok", "snapshot\t1\tsuccess\nsnapshot\t2\tsuccess", "unknown\t1\tsuccess"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                report(text)


if __name__ == "__main__":
    unittest.main()
