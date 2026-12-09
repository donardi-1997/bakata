import unittest
from patch_mp_admin_outage import patch


class MercadoPagoPatchTests(unittest.TestCase):
    def test_unknown_status_not_treated_as_valid(self):
        result = patch("src/Configs/Seller.php", "        return $response->getStatus() === 401;")
        self.assertIn("$status !== 200 && $status !== 401", result)
        self.assertIn("throw new", result)

    def test_only_diagnostic_exception_is_caught(self):
        result = patch("src/Gateways/AbstractGateway.php",
                       "        if ($this->mercadopago->sellerConfig->isExpiredPublicKey($publicKeyProd)) {")
        self.assertIn("catch (TransportException", result)
        self.assertNotIn("catch (\\Throwable", result)
        self.assertNotIn("set_transient(", result)
        self.assertNotIn("wp_remote_", result)

    def test_unexpected_context_rejected(self):
        with self.assertRaisesRegex(ValueError, "context mismatch"):
            patch("src/Configs/Seller.php", "different")

    def test_other_vendor_files_unchanged(self):
        self.assertEqual(patch("src/Transactions/BasicTransaction.php", "unchanged"), "unchanged")


if __name__ == "__main__":
    unittest.main(verbosity=2)
