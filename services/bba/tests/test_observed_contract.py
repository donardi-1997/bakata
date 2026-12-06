"""Offline contract regression tests; no AWS clients or provider calls."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import unittest

from bba_runtime.contracts import normalize_input
from bba_runtime.observed_contract import (
    validate_observed_page, validate_pinned_page,
)

FIXTURE = Path(__file__).resolve().parents[2] / "contracts" / "fixtures" / "bif-observed-page-v1.json"
NOW = datetime(2026, 12, 5, 23, tzinfo=timezone.utc)


def page():
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert fixture["fixture_metadata"]["fixture_only"] is True
    assert fixture["fixture_metadata"]["not_commercial_evidence"] is True
    return fixture["artifact"]


class ObservedContractTests(unittest.TestCase):
    def test_offline_shape_is_not_runtime_or_commercial_approval(self):
        raw = page()
        result = validate_observed_page(raw, now=NOW)
        self.assertEqual(result["status"], "shape-validated-only")
        self.assertEqual(result["row_count"], 1)
        for name in ("coverage_verified", "source_evidence_verified",
                     "commercial_authorized", "execution_enabled"):
            self.assertIs(result[name], False)
        self.assertNotIn("candidates", result)
        self.assertNotIn("mode", result)
        self.assertNotIn("economics", result)
        self.assertEqual(raw["rows"][0]["base_price_reported"], "1000.00")
        self.assertIsNone(raw["rows"][0]["price_currency"])
        with self.assertRaises(ValueError):
            normalize_input(raw)
        with self.assertRaises(ValueError):
            normalize_input(result)

    def test_page_and_row_mutations_fail_closed(self):
        cases = [
            (("commercial_authorized",), True),
            (("coverage_verified",), True),
            (("provider_queries",), 1),
            (("provider_total_verified",), True),
            (("global_snapshot",), True),
            (("captured_at",), "2026-12-03T22:00:00Z"),
            (("captured_at",), "2026-12-06T22:00:00Z"),
            (("offset",), 1),
            (("next_offset",), 1),
            (("batch_digest",), "not-a-hash"),
            (("rows", 0, "candidate_id"), "observed:other:wrong:identity"),
            (("rows", 0, "price_currency"), "COP"),
            (("rows", 0, "stock_reported"), -1),
            (("rows", 0, "source_digest"), "bad"),
            (("rows", 0, "screening", "score_bps"), 9000),
            (("rows", 0, "screening", "eligible_for_test"), True),
            (("rows", 0, "screening", "commercial_authorized"), True),
        ]
        for path, value in cases:
            with self.subTest(path=path):
                raw = page()
                target = raw
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = value
                with self.assertRaises(ValueError):
                    validate_observed_page(raw, now=NOW)

    def test_duplicate_and_missing_rows_rejected(self):
        raw = page()
        raw["rows"].append(deepcopy(raw["rows"][0]))
        raw["row_count"] = 2
        with self.assertRaisesRegex(ValueError, "duplicate-observed-candidate-id"):
            validate_observed_page(raw, now=NOW)
        raw = page()
        del raw["rows"][0]["receipt_ref"]
        with self.assertRaisesRegex(ValueError, "invalid-observed-row"):
            validate_observed_page(raw, now=NOW)

    def test_pin_matches_only_supplied_bytes_and_metadata(self):
        payload = json.dumps(page()).encode("utf-8")
        options = dict(expected_version_id="fixture-v1",
                       returned_version_id="fixture-v1",
                       expected_sha256=hashlib.sha256(payload).hexdigest(), now=NOW)
        result = validate_pinned_page(payload, **options)
        self.assertTrue(result["pins_match"])
        self.assertFalse(result["source_evidence_verified"])
        self.assertFalse(result["execution_enabled"])
        for key, value in (("returned_version_id", "fixture-v2"),
                           ("expected_version_id", "null"),
                           ("expected_sha256", "0" * 64)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_pinned_page(payload, **{**options, key: value})
        with self.assertRaisesRegex(ValueError, "input-sha256-mismatch"):
            validate_pinned_page(payload + b" ", **options)
        duplicate = b'{"schema":"one","schema":"two"}'
        with self.assertRaisesRegex(ValueError, "duplicate-input-key"):
            validate_pinned_page(duplicate, **{
                **options, "expected_sha256": hashlib.sha256(duplicate).hexdigest()
            })


if __name__ == "__main__":
    unittest.main()
