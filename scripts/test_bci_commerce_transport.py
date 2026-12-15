"""Run the commerce adapter's network-free PHP contracts from BCI discovery."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
PHP = shutil.which("php")


@unittest.skipUnless(PHP, "PHP CLI unavailable")
class CommerceTransportTests(unittest.TestCase):
    def run_contract(self, name, expected):
        result = subprocess.run(
            [PHP, "-n", str(ROOT / "services" / "commerce-proxy" / name)],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), expected)

    def test_catalog_policy(self):
        self.run_contract("test_policy.php", {
            "status": "PASS", "policy_cases": 14, "prior_decision_cases": 5,
        })

    def test_transport_configuration_faults(self):
        result = subprocess.run(
            [PHP, "-n", str(ROOT / "services" / "commerce-proxy" / "test_transport_failure.php")],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["status"], "PASS")
        self.assertEqual(payload["fault_cases"], 4)
        self.assertIs(payload["network"], False)
        cap_cases = {case["case"]: case for case in payload["response_cap_cases"]}
        self.assertEqual(
            list(cap_cases),
            [
                "categories_under_512k",
                "categories_exact_512k",
                "categories_512k_plus1",
                "categories_over_512k",
                "categories_limit_arg_injected",
                "products_v2_over_512k",
                "products_index_18mib",
                "products_index_exact_32mib",
                "products_index_over_32mib",
                "products_index_gzip_40mib",
                "denied_get_products_index",
                "denied_post_index_query",
                "header_overflow_products_index",
            ],
        )

        def counters(name):
            case = cap_cases[name]
            return case["calls"], case["offered"], case["accepted"], case["returned_body_bytes"]

        # Exact byte edges (M1-M3, M5, M6, M9): caps pin at 524288 and
        # 33554432, counting decompressed bytes before the append.
        self.assertEqual(counters("categories_under_512k"), (4, 262144, 262144, 262144))
        self.assertEqual(counters("categories_exact_512k"), (8, 524288, 524288, 524288))
        self.assertEqual(counters("categories_512k_plus1"), (9, 524289, 524288, 0))
        self.assertEqual(counters("categories_over_512k"), (9, 589824, 524288, 0))
        self.assertEqual(counters("categories_limit_arg_injected"), (9, 589824, 524288, 0))
        self.assertEqual(counters("products_v2_over_512k"), (9, 589824, 524288, 0))
        self.assertEqual(counters("products_index_18mib"), (288, 18874368, 18874368, 18874368))
        self.assertEqual(counters("products_index_exact_32mib"), (512, 33554432, 33554432, 33554432))
        self.assertEqual(counters("products_index_over_32mib"), (513, 33554433, 33554432, 0))

        # Gzip (M4, M5, M6, M12): aborts on decompressed bytes after
        # reading only a few KiB of network; size_download is network.
        gzip = cap_cases["products_index_gzip_40mib"]
        self.assertEqual(gzip["result"], "commerce_proxy_transport")
        self.assertEqual(gzip["returned_body_bytes"], 0)
        self.assertGreater(gzip["network"], 0)
        self.assertLess(gzip["network"], 1048576)
        self.assertLess(gzip["network"], gzip["fixture_bytes"])
        self.assertLessEqual(gzip["accepted"], 33554432)
        self.assertLess(33554432, gzip["offered"])
        self.assertLessEqual(gzip["offered"] - gzip["accepted"], 65536)
        log_fields = dict(
            token.split("=", 1) for token in gzip["log"].split() if "=" in token
        )
        self.assertEqual(int(float(log_fields["size_download"])), gzip["network"])
        self.assertEqual(int(log_fields["body_bytes"]), gzip["accepted"])
        self.assertNotEqual(log_fields["size_download"], log_fields["body_bytes"])

        # Denials never open transport; header overflow is not body overflow.
        for name in ("denied_get_products_index", "denied_post_index_query"):
            denied = cap_cases[name]
            self.assertEqual(denied["result"], "commerce_proxy_denied")
            self.assertEqual(denied["calls"], 0)
            self.assertEqual(denied["inits"], 0)
            self.assertEqual(denied["execs"], 0)
            self.assertEqual(denied["log"], "")
        header = cap_cases["header_overflow_products_index"]
        self.assertEqual(header["result"], "commerce_proxy_transport")
        self.assertEqual(header["returned_body_bytes"], 0)
        self.assertEqual(header["log"], "")

        # Memory is reported per isolated process as delta peak false
        # (logical) and true (segments; ~68 MiB at the 32 MiB cap).
        for case in cap_cases.values():
            memory = case["memory"]
            self.assertIsInstance(memory["delta_peak_false"], int)
            self.assertIsInstance(memory["delta_peak_true"], int)
            self.assertGreater(memory["peak_after_false"], 0)
            self.assertGreater(memory["peak_after_true"], 0)
            self.assertTrue(
                case["memory_limit_bytes"] == -1 or case["memory_limit_bytes"] >= 134217728,
                case["memory_limit_ini"],
            )
        for name in ("products_index_exact_32mib", "products_index_over_32mib", "products_index_gzip_40mib"):
            memory = cap_cases[name]["memory"]
            self.assertLessEqual(memory["delta_peak_false"], 33554432 + 4194304)
            self.assertLessEqual(memory["delta_peak_true"], 83886080)
            self.assertGreater(memory["delta_peak_true"], 33554432)


if __name__ == "__main__":
    unittest.main()
