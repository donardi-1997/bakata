#!/usr/bin/env python3
"""BCI static safety contract for the candidate-only functional drill."""
import unittest

import bakata_candidate_wp_drill as drill


class CandidateWpDrillTests(unittest.TestCase):
    def test_exact_immutable_mounts(self):
        mounts = drill.mount_args()
        self.assertEqual(len(mounts), 10)
        self.assertEqual(mounts[::2], ["--mount"] * 5)
        self.assertTrue(all(entry.endswith(",readonly") for entry in mounts[1::2]))
        self.assertEqual(len(set(mounts[1::2])), 5)
        self.assertTrue(all(str(drill.RELEASE) in item for item in mounts[1:5:2]))
        self.assertTrue(all(str(drill.ASSETS) in item for item in mounts[5::2]))
        self.assertNotIn("current", " ".join(mounts))
        self.assertNotIn("/home/ubuntu", " ".join(mounts))

    def test_isolated_resources_are_distinct_from_old_drill(self):
        self.assertNotEqual(drill.DB, "bakata-restore-drill-20261208")
        self.assertNotEqual(drill.DB_VOLUME, "bakata-restore-drill-data-20261208")
        self.assertEqual(drill.COMMIT, "ee6bccce3425ece18f3a9e4f3415e0e05377e47c")
        self.assertEqual(len(drill.FONTS), 3)


if __name__ == "__main__":
    unittest.main()
