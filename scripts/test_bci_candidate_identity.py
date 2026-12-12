"""Pure contracts for the two pinned PROD identities; no host or AWS access."""
import unittest

import bakata_candidate_identity as identity


class CandidateIdentityTests(unittest.TestCase):
    def test_exact_rows_are_complete_and_distinct(self):
        self.assertEqual(identity.ORIGIN.candidate, "bakata-prod-2gb")
        self.assertEqual(identity.ORIGIN.hostname, "ip-172-26-0-229")
        self.assertEqual(identity.ORIGIN.managed_node, "mi-071156ed6317fad48")
        self.assertEqual(identity.DESTINATION.candidate, "bakata-prod-4gb")
        self.assertEqual(identity.DESTINATION.hostname, "ip-172-26-7-217")
        self.assertEqual(identity.DESTINATION.managed_node, "mi-00a0a0f9c8820db5c")
        for field in ("candidate", "hostname", "private_ipv4", "managed_node"):
            self.assertNotEqual(getattr(identity.ORIGIN, field), getattr(identity.DESTINATION, field))
        self.assertEqual(set(identity.BY_CANDIDATE), {"bakata-prod-2gb", "bakata-prod-4gb"})
        self.assertEqual(set(identity.BY_HOSTNAME), {"ip-172-26-0-229", "ip-172-26-7-217"})

    def test_lookup_never_accepts_prefix_case_or_history(self):
        for value in ("bakata-prod-2g", "BAKATA-PROD-2GB", "bakata-prod", "", None, 2):
            with self.subTest(candidate=value):
                with self.assertRaises(ValueError):
                    identity.candidate(value)
        for value in ("ip-172-26-0-22", "IP-172-26-0-229", "172.26.0.229", "", None):
            with self.subTest(hostname=value):
                with self.assertRaises(ValueError):
                    identity.host(value)

    def test_restore_pair_allows_same_host_and_origin_to_destination(self):
        self.assertEqual(identity.restore_pair(identity.ORIGIN.hostname, identity.ORIGIN.candidate),
                         (identity.ORIGIN, identity.ORIGIN))
        self.assertEqual(identity.restore_pair(identity.DESTINATION.hostname, identity.DESTINATION.candidate),
                         (identity.DESTINATION, identity.DESTINATION))
        self.assertEqual(identity.restore_pair(identity.DESTINATION.hostname, identity.ORIGIN.candidate),
                         (identity.ORIGIN, identity.DESTINATION))

    def test_restore_pair_rejects_downgrade_and_mixing(self):
        with self.assertRaisesRegex(ValueError, "restore-would-downgrade-identity"):
            identity.restore_pair(identity.ORIGIN.hostname, identity.DESTINATION.candidate)
        with self.assertRaises(ValueError):
            identity.restore_pair("ip-172-26-9-9", identity.ORIGIN.candidate)
        with self.assertRaises(ValueError):
            identity.restore_pair(identity.DESTINATION.hostname, "bakata-prod-2g")

    def test_receipt_pair_requires_the_running_host(self):
        self.assertEqual(
            identity.receipt_pair(identity.ORIGIN.candidate, identity.DESTINATION.candidate,
                                  identity.DESTINATION.hostname),
            (identity.ORIGIN, identity.DESTINATION))
        with self.assertRaisesRegex(ValueError, "restore-receipt-identity-mismatch"):
            identity.receipt_pair(identity.ORIGIN.candidate, identity.ORIGIN.candidate,
                                  identity.DESTINATION.hostname)

    def test_only_origin_legacy_receipts_are_unambiguous(self):
        self.assertIs(identity.legacy_restore(identity.ORIGIN.candidate), identity.ORIGIN)
        with self.assertRaisesRegex(ValueError, "ambiguous-legacy-restore-identity"):
            identity.legacy_restore(identity.DESTINATION.candidate)


if __name__ == "__main__":
    unittest.main()
