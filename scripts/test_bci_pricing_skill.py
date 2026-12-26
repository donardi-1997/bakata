import importlib.util
from pathlib import Path
import subprocess
import sys
import unittest

SOURCE = Path(__file__).resolve().parents[1] / ".opencode/skills/bakata-pricing/assets/precio.py"
SPEC = importlib.util.spec_from_file_location("precio", SOURCE)
precio = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(precio)


class PricingTests(unittest.TestCase):
    def test_one_hundred_orders_leave_the_promised_profit(self):
        """Counted order by order, without the formula of the model."""
        for returns in (0, 20, 30, 50):
            with self.subTest(returns):
                price = precio.Model(29499, returns=returns).cod_price()
                delivered = 100 - returns
                left = delivered * (price - 29499 - 20000) - returns * 20000 - 100 * 20000
                self.assertGreaterEqual(left, 0.20 * delivered * price)
                cheaper = price - 1000
                self.assertLess(delivered * (cheaper - 49499) - returns * 20000 - 2000000, 0.20 * delivered * cheaper)

    def test_prepaid_pays_the_fee_with_its_tax(self):
        price = precio.Model(29499).prepaid_price()
        fee = (price * 0.0329 + 800) * 1.19
        self.assertGreaterEqual(price - 69499 - fee, 0.20 * price)
        self.assertLess(price - 1000 - 69499 - ((price - 1000) * 0.0329 + 800) * 1.19, 0.20 * (price - 1000))

    def test_owner_example_and_documented_prices(self):
        for cost, cod, prepaid in ((29499, 108900, 92900), (30000, 109900, 93900), (48000, 131900, 117900)):
            model = precio.Model(cost)
            self.assertEqual((model.cod_price(), model.prepaid_price()), (cod, prepaid), cost)

    def test_only_the_cost_is_needed_and_wrong_data_is_refused(self):
        done = subprocess.run([sys.executable, str(SOURCE), "29499"], capture_output=True)
        self.assertEqual(done.returncode, 0)
        self.assertIn(b"$108.900", done.stdout)
        for wrong in (["0"], ["-5"], ["29499", "--returns", "100"], ["29499", "--profit", "97"], ["29499", "--ads", "-1"],
                      ["29499", "--check-cod", "0"], ["29499", "--check-prepaid", "0"]):
            self.assertEqual(subprocess.run([sys.executable, str(SOURCE), *wrong], capture_output=True).returncode, 2, wrong)


if __name__ == "__main__":
    unittest.main()
