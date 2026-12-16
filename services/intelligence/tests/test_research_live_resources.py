import unittest
from unittest.mock import patch
from intelligence.research_live_resources import (
    STANDARD, COMPACT_LAB, COMPACT_CENSUS_2GB, ResourceProfile, memory_args,
    parse_available_mib, require_capacity,
)


class CapacityTests(unittest.TestCase):
    def test_budget(self):
        self.assertEqual(STANDARD.required(), 1984)
        self.assertEqual(COMPACT_LAB.required(), 1024)
        self.assertEqual(STANDARD.required(("database", "proxy")), 1024)
        self.assertEqual(memory_args(COMPACT_LAB, "worker"),
                         ["--memory", "320m", "--memory-swap", "320m"])

    def test_census_2gb_reserve_and_caps(self):
        self.assertEqual(COMPACT_CENSUS_2GB.required(), 896)
        self.assertEqual(COMPACT_CENSUS_2GB.required(("database", "proxy")), 448)
        self.assertEqual(COMPACT_LAB.required(), 1024)
        for role in ("database", "worker", "proxy"):
            self.assertEqual(memory_args(COMPACT_CENSUS_2GB, role),
                             memory_args(COMPACT_LAB, role))
        for available, active, expected in ((895, (), False), (896, (), True),
                                             (447, ("database", "proxy"), False),
                                             (448, ("database", "proxy"), True)):
            with self.subTest(available=available, active=active):
                with patch("intelligence.research_live_resources.Path.read_text",
                           return_value=f"MemAvailable: {available * 1024} kB\nSwapFree: 9999999 kB\n"):
                    if expected:
                        self.assertEqual(require_capacity(COMPACT_CENSUS_2GB, active=active), available)
                    else:
                        with self.assertRaises(ValueError):
                            require_capacity(COMPACT_CENSUS_2GB, active=active)

    def test_parse_available(self):
        self.assertEqual(parse_available_mib("MemTotal: 2048000 kB\nMemAvailable: 1122304 kB\nSwapFree: 2000000 kB\n"), 1096)
        for data in ("MemFree: 10000 kB", "MemAvailable: 5 MB",
                     "MemAvailable: 2 kB\nMemAvailable: 3 kB\n"):
            with self.assertRaises(ValueError):
                parse_available_mib(data)

    def test_deny_insufficient_capacity_before_work(self):
        with patch("intelligence.research_live_resources.Path.read_text",
                   return_value="MemAvailable: 1122304 kB\nSwapFree: 4000000 kB\n"):
            with self.assertRaises(ValueError):
                require_capacity(STANDARD)
            self.assertEqual(require_capacity(COMPACT_LAB), 1096)

    def test_unreviewed_profile_and_roles(self):
        with self.assertRaises(ValueError):
            memory_args(ResourceProfile(1, 1, 1, 0), "worker")
        with self.assertRaises(ValueError):
            STANDARD.required(("worker",))
        with self.assertRaises(ValueError):
            memory_args(STANDARD, "host")


if __name__ == "__main__":
    unittest.main()
