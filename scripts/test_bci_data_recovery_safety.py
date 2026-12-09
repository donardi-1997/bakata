import unittest

from bakata_prod_release_executor import WRITE_CLASSES, assess_data_recovery


class RecoverySafetyTests(unittest.TestCase):
    def test_unknown_history_never_means_zero(self):
        for writes in (None, {}, {"orders": 0},
                       {name: None for name in WRITE_CLASSES},
                       {name: False for name in WRITE_CLASSES}):
            result = assess_data_recovery(writes=writes, fence_verified=True)
            self.assertEqual(result["decision"], "reconciliation-required")
            self.assertFalse(result["production_automatic_restore"])

    def test_every_write_class_blocks_snapshot_restore(self):
        for name in WRITE_CLASSES:
            with self.subTest(writer=name):
                writes = dict.fromkeys(WRITE_CLASSES, 0)
                writes[name] = 1
                result = assess_data_recovery(writes=writes, fence_verified=True)
                self.assertEqual(result["reason"], "post-backup-writes-require-reconciliation")
                self.assertFalse(result["commercial_recovery_verified"])

    def test_empty_fenced_interval_still_requires_operator(self):
        result = assess_data_recovery(writes=dict.fromkeys(WRITE_CLASSES, 0), fence_verified=True)
        self.assertEqual(result["decision"], "operator-review-required")
        self.assertFalse(result["production_automatic_restore"])

    def test_unverified_fence_blocks_even_when_counts_zero(self):
        self.assertEqual(
            assess_data_recovery(writes=dict.fromkeys(WRITE_CLASSES, 0))["decision"],
            "reconciliation-required")


if __name__ == "__main__":
    unittest.main(verbosity=2)
