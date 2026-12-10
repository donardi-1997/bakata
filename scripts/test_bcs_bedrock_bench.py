#!/usr/bin/env python3
"""Contracts for the offline Bedrock economic benchmark: honesty, ordering and bounds."""
import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("bcs_bedrock_bench", ROOT / "scripts" / "bcs_bedrock_bench.py")
bench = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(bench)


class BedrockBenchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.models = bench.load_models(ROOT / "infra" / "bcs" / "rate-card.json")

    def test_models_are_sorted_by_cost(self):
        rows = bench.estimate(self.models)
        self.assertEqual([row["model"] for row in rows],
                         ["amazon.nova-micro-v1:0", "amazon.nova-lite-v1:0",
                          "anthropic.claude-haiku-5-5", "anthropic.claude-haiku-4-5"])
        self.assertEqual([row["usd_per_calls"] for row in rows], sorted(row["usd_per_calls"] for row in rows))

    def test_cost_matches_published_rates(self):
        rows = {row["model"]: row for row in bench.estimate(self.models)}
        # 900 * 0.06/1M + 160 * 0.24/1M = 0.0000924 USD per call.
        self.assertAlmostEqual(rows["amazon.nova-lite-v1:0"]["usd_per_call"], 0.0000924, places=8)
        self.assertAlmostEqual(rows["amazon.nova-lite-v1:0"]["usd_per_calls"], 0.0924, places=6)

    def test_latency_and_quality_are_never_fabricated(self):
        for row in bench.estimate(self.models):
            self.assertIsNone(row["latency_ms"])
            self.assertEqual(row["quality"], "not-measured")

    def test_workload_is_bounded_and_deterministic(self):
        self.assertEqual(bench.estimate(self.models), bench.estimate(self.models))
        for bad in ({"calls": 0}, {"calls": -1}, {"input_tokens": -1}, {"output_tokens": -1}):
            workload = {"calls": 10, "input_tokens": 10, "output_tokens": 10, **bad}
            with self.assertRaises(ValueError):
                bench.estimate(self.models, **workload)

    def test_live_mode_is_refused(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(bench.main(["--live"]), 2)
        self.assertIn("refused", out.getvalue())

    def test_invalid_rate_card_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rate-card.json"
            for payload in ({"schema": "other"}, {"schema": "bakata-bcs-rate-card-v1", "bedrock": {}},
                            {"schema": "bakata-bcs-rate-card-v1", "bedrock": {"m": {"input_per_mtok": -1, "output_per_mtok": 1}}},
                            {"schema": "bakata-bcs-rate-card-v1", "bedrock": {"m": {"input_per_mtok": "x", "output_per_mtok": 1}}}):
                path.write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaises(ValueError):
                    bench.load_models(path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
