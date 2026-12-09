import unittest
import contextlib
import io
import json
from unittest.mock import patch

import commercial_go_readonly as probe


class GoReadOnlyTests(unittest.TestCase):
    def test_source_inspection_does_not_execute_code(self):
        result = probe.inspect_source(
            "raise RuntimeError('must not run')\n"
            "def install(*, runtime_apply=None, migration_policy='unknown'): pass\n"
            "def journal_block(path): pass\n")
        self.assertTrue(result["features"]["journal_block"])
        self.assertIn("runtime_apply", result["transaction_arguments"]["install"])

    def test_host_mismatch_stops_before_subprocess(self):
        with patch.object(probe, "require_host", side_effect=ValueError("wrong host")):
            with patch.object(probe.subprocess, "check_output") as command:
                with self.assertRaises(ValueError):
                    probe.collect()
                command.assert_not_called()

    def test_sql_only_uses_aggregate_business_allowlist_not_orders_or_secrets(self):
        sql = probe.SQL.lower()
        self.assertIn("set session transaction read only", sql)
        self.assertTrue(sql.strip().endswith("rollback;"))
        for forbidden in ("wp_wc_orders", "wp_postmeta", "shop_order", "access_token",
                          "public_key", "user_email", "wp_users", "update ", "delete ", "insert "):
            self.assertNotIn(forbidden, sql)

    def test_failure_does_not_print_raw_exception(self):
        output = io.StringIO()
        with patch.object(probe, "collect", side_effect=ValueError("synthetic-private-canary")):
            with contextlib.redirect_stdout(output):
                self.assertEqual(probe.main(), 1)
        self.assertEqual(json.loads(output.getvalue())["status"], "blocked")
        self.assertNotIn("synthetic-private-canary", output.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
