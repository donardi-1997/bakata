import unittest

from intelligence import learning_readiness as readiness


def months(count, start_year=2025):
    out = []
    year, month = start_year, 1
    for _ in range(count):
        out.append(f"{year}-{month:02d}")
        month += 1
        if month == 13:
            month = 1
            year += 1
    return out


class LearningReadinessTests(unittest.TestCase):
    def test_twelve_matured_months_with_conventions_are_ready(self):
        report = readiness.assess(months(12), conventions_ref="abcxyz-v1")
        self.assertTrue(report["ready"])
        self.assertEqual(report["matured_months"], 12)
        self.assertEqual(report["required_months"], 12)
        self.assertEqual(report["first_month"], "2025-01")
        self.assertEqual(report["last_month"], "2025-12")
        self.assertEqual(report["blockers"], [])
        self.assertFalse(report["bandits_allowed"])

    def test_eleven_months_block_on_count(self):
        report = readiness.assess(months(11), conventions_ref="abcxyz-v1")
        self.assertFalse(report["ready"])
        self.assertEqual(report["blockers"], ["insufficient-matured-months"])

    def test_missing_conventions_block(self):
        report = readiness.assess(months(12))
        self.assertFalse(report["ready"])
        self.assertEqual(report["blockers"], ["conventions-not-registered"])

    def test_both_blockers_are_reported(self):
        report = readiness.assess([], conventions_ref=None)
        self.assertEqual(report["blockers"], ["insufficient-matured-months", "conventions-not-registered"])
        self.assertIsNone(report["first_month"])

    def test_duplicates_do_not_inflate_coverage_and_order_is_normalized(self):
        report = readiness.assess(list(reversed(months(12))) + months(12), conventions_ref="abcxyz-v1")
        self.assertTrue(report["ready"])
        self.assertEqual(report["matured_months"], 12)
        self.assertEqual(report["first_month"], "2025-01")

    def test_invalid_month_keys_are_rejected(self):
        for bad in ("2025-13", "2025-1", "202501", "", 202501, None):
            with self.assertRaises(ValueError):
                readiness.assess([bad], conventions_ref="abcxyz-v1")

    def test_non_iterable_input_is_rejected(self):
        with self.assertRaises(ValueError):
            readiness.assess("2025-01", conventions_ref="abcxyz-v1")
        with self.assertRaises(ValueError):
            readiness.assess(None, conventions_ref="abcxyz-v1")

    def test_conventions_reference_policy(self):
        for bad in ("", "has space", "https://example.com", "a" * 129):
            with self.assertRaises(ValueError):
                readiness.assess(months(12), conventions_ref=bad)

    def test_missing_months_are_never_treated_as_zero_sales(self):
        # A gap does not count as a bucket: 11 present + 1 gap stays blocked.
        gapped = months(11) + ["2026-05"]
        report = readiness.assess([m for m in gapped if m != "2025-06"], conventions_ref="abcxyz-v1")
        self.assertFalse(report["ready"])
        self.assertEqual(report["matured_months"], 11)


if __name__ == "__main__":
    unittest.main()
