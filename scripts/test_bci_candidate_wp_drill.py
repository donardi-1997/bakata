#!/usr/bin/env python3
"""BCI static safety contract for the candidate-only functional drill."""
import unittest

import bakata_candidate_wp_drill as drill
import bakata_candidate_runtime_layer as runtime


class CandidateWpDrillTests(unittest.TestCase):
    def test_exact_immutable_mounts(self):
        mounts = drill.mount_args()
        self.assertEqual(len(mounts), 4)
        self.assertEqual(mounts[::2], ["--mount"] * 2)
        self.assertTrue(all(entry.endswith(",readonly") for entry in mounts[1::2]))
        self.assertEqual(len(set(mounts[1::2])), 2)
        self.assertTrue(all(str(drill.RELEASE) in item for item in mounts[1::2]))
        self.assertNotIn(str(drill.ASSETS), " ".join(mounts))
        self.assertNotIn("current", " ".join(mounts))
        self.assertNotIn("/home/ubuntu", " ".join(mounts))

    def test_isolated_resources_are_distinct_from_old_drill(self):
        self.assertNotEqual(drill.DB, "bakata-restore-drill-20261208")
        self.assertNotEqual(drill.DB_VOLUME, "bakata-restore-drill-data-20261208")
        self.assertEqual(drill.COMMIT, "ee6bccce3425ece18f3a9e4f3415e0e05377e47c")
        self.assertEqual(len(drill.FONTS), 3)
        privileges = set(drill.CLONE_DB_PRIVILEGES.split(", "))
        self.assertEqual(privileges, {"SELECT", "INSERT", "UPDATE", "DELETE",
                                      "CREATE", "ALTER", "INDEX"})
        self.assertNotIn("DROP", privileges)
        self.assertNotIn("GRANT OPTION", privileges)

    def test_composite_manifest_binds_both_digests_and_sorted_bytes(self):
        manifest = runtime.manifest_for({"z.php": b"z", "a.php": b"a"})
        self.assertEqual(manifest["bpr_artifact_sha256"], drill.ARTIFACT)
        self.assertEqual(manifest["auxiliary_manifest_sha256"], drill.AUX)
        self.assertEqual([item["path"] for item in manifest["files"]], ["a.php", "z.php"])
        self.assertEqual([item["bytes"] for item in manifest["files"]], [1, 1])
        self.assertEqual(runtime.COMMIT, drill.COMMIT)


if __name__ == "__main__":
    unittest.main()
