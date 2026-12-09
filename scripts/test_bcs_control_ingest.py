#!/usr/bin/env python3
"""Contracts for the BCS Control consumer: schema subset, PII rejection, staleness and CLI."""
import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("bcs_control_ingest", ROOT / "scripts" / "bcs_control_ingest.py")
ingest = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(ingest)


def projection():
    return {
        "schema": "bakata-bcs-control-v1",
        "generated_at": 1700000000,
        "period": {"since": 0, "until": 1700000001},
        "activation": {"live_send": False, "campaigns": False, "order_writes": False, "ai_external": False,
                       "ai_provider": "rules", "kill_switch": False, "meta_configured": False,
                       "webhook_configured": False},
        "health": {"ok": True, "dead_inbox": 0, "failed_outbox": 0, "ambiguous_outbox": 0,
                   "breaker_open": False, "identity_locked": 0},
        "conversations": {"total": 0, "open": 0, "closed": 0, "ai": 0, "human": 0, "paused": 0,
                          "assigned": 0, "handoffs": 0},
        "messages": {"recorded": 0, "inbound": 0, "outbound": 0, "sent": 0, "delivered": 0,
                     "read": 0, "failed": 0, "ambiguous": 0},
        "quality": {"avg_response_seconds": None, "unsupported_inbound": 0,
                    "injection_blocked": 0, "ai_fallbacks": 0},
        "commerce": {"conversions": 0, "revenue_minor": 0, "recovered_revenue_minor": 0,
                     "cost_minor": 0, "contribution_minor": 0, "profitability_minor": None},
        "ai": {"provider": "rules", "budget_micros_usd": 0, "spent_micros_usd": 0},
        "unknown_inputs": ["cogs", "refunds", "payment_fees", "ad_spend"],
        "privacy": {"aggregate_only": True, "contains_pii": False},
    }


class ControlConsumerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads(ingest.DEFAULT_SCHEMA.read_text(encoding="utf-8"))

    def test_valid_projection_passes(self):
        document = projection()
        self.assertEqual(ingest.validate(document, self.schema), [])
        self.assertEqual(ingest.pii_findings(document), [])
        self.assertEqual(ingest.check(document, self.schema), [])

    def test_contract_violations_are_rejected(self):
        cases = []
        missing = projection(); del missing["health"]["ok"]; cases.append(missing)
        wrong = projection(); wrong["messages"]["sent"] = "1"; cases.append(wrong)
        extra = projection(); extra["health"]["phone"] = "x"; cases.append(extra)
        const = projection(); const["privacy"]["aggregate_only"] = False; cases.append(const)
        enum = projection(); enum["activation"]["ai_provider"] = "meta-agent"; cases.append(enum)
        negative = projection(); negative["commerce"]["cost_minor"] = -1; cases.append(negative)
        duplicate = projection(); duplicate["unknown_inputs"] = ["cogs", "cogs"]; cases.append(duplicate)
        for document in cases:
            with self.subTest(document=document):
                self.assertNotEqual(ingest.validate(document, self.schema), [])

    def test_leaked_identities_are_rejected(self):
        for path, value in (
            (("activation", "ai_provider"), "cliente@example.com"),
            (("quality", "avg_response_seconds"), "573001112233"),
            (("activation", "ai_provider"), "CO.abc123"),
        ):
            document = projection()
            document[path[0]][path[1]] = value
            self.assertNotEqual(ingest.pii_findings(document), [], path)
        document = projection()
        document["health"]["contact_name"] = "Ana"
        self.assertNotEqual(ingest.pii_findings(document), [])

    def test_unknown_schema_and_staleness(self):
        document = projection()
        document["schema"] = "bakata-bcs-control-v0"
        self.assertIn("$: unsupported schema", ingest.check(document, self.schema))
        document = projection()
        self.assertEqual(ingest.check(document, self.schema, max_age=10, now=1700000005), [])
        self.assertIn("$: stale projection", ingest.check(document, self.schema, max_age=10, now=1700000100))

    def test_summary_has_no_identities(self):
        document = projection()
        document["activation"]["live_send"] = True
        document["conversations"]["handoffs"] = 2
        summary = ingest.summarize(document)
        self.assertIn("health=ok", summary)
        self.assertIn("handoffs=2", summary)
        self.assertIn("live_send", summary)
        for sensitive in ("573001112233", "CO.", "@", "Ana"):
            self.assertNotIn(sensitive, summary)

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "projection.json"
            path.write_text(json.dumps(projection()), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(ingest.main([str(path)]), 0)
            self.assertIn("BCS health=ok", out.getvalue())
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(ingest.main([str(path), "--max-age", "10", "--now", "1700000100"]), 3)
            path.write_text("{}", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(ingest.main([str(path)]), 2)
            path.write_text("not json", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(ingest.main([str(path)]), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
