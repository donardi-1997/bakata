import copy
import hashlib
import json
import unittest
from unittest import mock

from intelligence import commercial_experiment as ce
from intelligence import experiment_checkpoint as checkpoint
from intelligence import experiment_learning_record as learning_record

TODAY = "2026-12-16"
NOW = 1796830000
EXPECTED_REASONS = ["success-metric-reached"]
LOSS_REASONS = ["loss-cap-exceeded", "learning-loss-breach"]


# All values below are synthetic placeholders, not Bakata results or real hashes.
def record(**changes):
    data = {"schema": learning_record.SCHEMA,
            "experiment_ref": "exp-sintetico-1",
            "pre_registration_sha256": "a" * 64,
            "observation_sha256": "b" * 64,
            "disposition": "success-review",
            "decided_on": TODAY,
            "operator_ref": "operator-sintetico-1",
            "reasons": list(EXPECTED_REASONS),
            "note": "Registro sintetico sin datos reales",
            "commercial_authorized": False}
    data.update(changes)
    return data


def canonical_digest(result):
    body = {key: value for key, value in result.items()
            if key != learning_record.DIGEST_FIELD}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True, allow_nan=False).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def plan(**changes):
    data = {"schema": ce.SCHEMA, "experiment_ref": "exp-sintetico-1",
            "product_ref": "dropi-1-96",
            "hypothesis": "El producto mantiene margen positivo",
            "success_metric": "margin_bps", "success_threshold": 2500,
            "max_orders": 100, "max_spend_minor": 500000,
            "max_loss_minor": 200000, "max_days": 14, "min_samples": 5,
            "started_at": NOW - 86400, "rollback_ref": "rollback-1",
            "evidence_ref": "plan-review-1", "reversible": True}
    data.update(changes)
    return data


def outcome(**changes):
    data = {"schema": ce.OUTCOME_SCHEMA, "experiment_ref": "exp-sintetico-1",
            "as_of": NOW - 60, "orders": 10, "retained": 7,
            "revenue_minor": 1000000, "spend_minor": 100000,
            "contribution_minor": 300000, "cpa_minor": 10000,
            "reconciled": True}
    data.update(changes)
    return data


class ExperimentLearningRecordTests(unittest.TestCase):
    def test_valid_record_normalizes_reasons_and_adds_digest(self):
        result = learning_record.report(record(), today=TODAY)
        self.assertEqual(set(result),
                         set(learning_record.RECORD_FIELDS) | {learning_record.DIGEST_FIELD})
        self.assertEqual(result["schema"], "bakata-experiment-learning-record-v1")
        self.assertEqual(result["reasons"], EXPECTED_REASONS)
        self.assertEqual(result["decided_on"], TODAY)
        self.assertIn(result["disposition"], checkpoint.DISPOSITIONS)
        self.assertIs(result["commercial_authorized"], False)
        self.assertRegex(result[learning_record.DIGEST_FIELD], r"^[0-9a-f]{64}$")
        self.assertEqual(result[learning_record.DIGEST_FIELD], canonical_digest(result))

    def test_digest_is_deterministic_and_canonical(self):
        first = learning_record.report(record(), today=TODAY)
        second = learning_record.report(record(), today=TODAY)
        self.assertEqual(first, second)
        shuffled = dict(reversed(list(record().items())))
        self.assertEqual(learning_record.report(shuffled, today=TODAY),
                         first)
        reordered = record(reasons=list(reversed(EXPECTED_REASONS)))
        self.assertEqual(learning_record.report(reordered, today=TODAY), first)
        unicode_result = learning_record.report(
            record(note="margen sintetico á"), today=TODAY)
        self.assertEqual(unicode_result[learning_record.DIGEST_FIELD],
                         canonical_digest(unicode_result))
        changed = learning_record.report(
            record(operator_ref="operator-sintetico-2"), today=TODAY)
        self.assertNotEqual(first[learning_record.DIGEST_FIELD],
                            changed[learning_record.DIGEST_FIELD])

    def test_exact_profile_is_consumable_by_decide(self):
        expected = {"schema": "bakata-learning-profile-v1",
                    "signals": [],
                    "auto_policy_change": False,
                    "weights_changed": False,
                    "commercial_authorized": False}
        from_raw = learning_record.to_profile(record(), today=TODAY)
        self.assertEqual(from_raw, expected)
        reported = learning_record.report(record(), today=TODAY)
        self.assertEqual(learning_record.to_profile(reported, today=TODAY), expected)
        for flag in ("auto_policy_change", "weights_changed", "commercial_authorized"):
            self.assertIs(from_raw[flag], False)
        # commercial_experiment._learning()/decide() accepts this exact shape.
        decision = ce.decide(plan(), outcome(), from_raw, now=NOW)
        self.assertEqual(decision["decision"], "success")
        self.assertIs(decision["commercial_authorized"], False)

    def test_safety_signals_reach_decide_not_just_the_shape(self):
        # A closed loss experiment must feed decide() with the INPUT vocabulary
        # it understands, so the next experiment can actually stop.
        loss_record = record(disposition="stopped-loss", reasons=LOSS_REASONS)
        profile = learning_record.to_profile(loss_record, today=TODAY)
        self.assertEqual(profile["signals"], ["loss-cap-breached"])
        decision = ce.decide(plan(), outcome(), profile, now=NOW)
        self.assertEqual(decision["decision"], "stop-loss")
        self.assertIn("learning-loss-breach", decision["reasons"])

    def test_incoherent_disposition_and_reasons_rejected(self):
        for changes in (
            {"disposition": "success-review", "reasons": ["loss-cap-exceeded"]},
            {"disposition": "stopped-loss", "reasons": ["success-metric-reached"]},
            {"disposition": "stopped-spend", "reasons": ["window-exceeded"]},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                learning_record.report(record(**changes), today=TODAY)

    def test_to_profile_rechecks_digest_and_validates_record(self):
        tampered = learning_record.report(record(), today=TODAY)
        tampered["note"] = "nota alterada"
        with self.assertRaises(ValueError):
            learning_record.to_profile(tampered, today=TODAY)
        with self.assertRaises(ValueError):
            learning_record.to_profile(record(disposition="bogus"), today=TODAY)
        with self.assertRaises(ValueError):
            learning_record.to_profile(record(decided_on="2026-12-17"),
                                       today=TODAY)

    def test_unknown_disposition_rejected(self):
        for value in ("launched", "success", "", None, 7, ["success-review"]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                learning_record.report(record(disposition=value), today=TODAY)

    def test_reason_outside_vocabulary_rejected(self):
        for value in (["launch-now"], ["Success-Metric-Reached"], [7],
                      ["success-metric-reached", "bogus"], [],
                      "success-metric-reached", ("loss-cap-exceeded",), None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                learning_record.report(record(reasons=value), today=TODAY)

    def test_duplicate_reasons_rejected(self):
        with self.assertRaises(ValueError):
            learning_record.report(
                record(reasons=["loss-cap-exceeded", "loss-cap-exceeded"]),
                today=TODAY)

    def test_future_or_invalid_decided_on_rejected(self):
        for value in ("2026-12-17", "2027-01-01"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                learning_record.report(record(decided_on=value), today=TODAY)
        for value in ("2026-02-30", "2026-1-01", "20261216", 20261216, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                learning_record.report(record(decided_on=value), today=TODAY)
        with self.assertRaises(ValueError):
            learning_record.report(record(), today="16-12-2026")
        # Boundary: deciding exactly on `today` (or earlier) is accepted.
        learning_record.report(record(decided_on="2026-12-15"), today=TODAY)

    def test_commercial_authorized_must_be_exactly_false(self):
        for value in (True, 1, 0, None, "false"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                learning_record.report(record(commercial_authorized=value),
                                       today=TODAY)

    def test_url_injected_rejected(self):
        for text in ("visita http://example.invalid/x",
                     "HTTPS://example.invalid/path",
                     "margen en https://example.invalid"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                learning_record.report(record(note=text), today=TODAY)
        with self.assertRaises(ValueError):
            learning_record.report(
                record(experiment_ref="https://example.invalid"), today=TODAY)

    def test_unknown_missing_keys_and_wrong_schema_rejected(self):
        with self.assertRaises(ValueError):
            learning_record.report(record(extra="x"), today=TODAY)
        for key in learning_record.RECORD_FIELDS:
            missing = record()
            del missing[key]
            with self.subTest(missing=key), self.assertRaises(ValueError):
                learning_record.report(missing, today=TODAY)
        with self.assertRaises(ValueError):
            learning_record.report(record(schema="bakata-other-v1"), today=TODAY)
        for value in ([], None, "record"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                learning_record.report(value, today=TODAY)

    def test_denylisted_keys_rejected_at_any_depth(self):
        for key in sorted(learning_record.DENIED_KEYS):
            doc = record()
            doc["note"] = {key: "sintetico"}
            with self.subTest(key=key), self.assertRaises(ValueError):
                learning_record.report(doc, today=TODAY)
        with self.assertRaises(ValueError):
            learning_record.report(record(Account="sintetico"), today=TODAY)

    def test_note_with_control_characters_rejected(self):
        for value in ("bad\x01note", "bad\nnote", "bad\tnote", "bad\x7f",
                      "bad\u202enote", "bad\u200bnote",
                      "contacto juan@example.com", "ver www.example.com",
                      "tel 3001234567", "tel 300 123 4567", "cc 1020 4567 89",
                      "ftp://example.invalid", "x" * 1001, 7, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                learning_record.report(record(note=value), today=TODAY)
        # Empty and maximal notes are accepted.
        self.assertEqual(learning_record.report(record(note=""), today=TODAY)["note"], "")
        self.assertEqual(
            len(learning_record.report(record(note="x" * 1000), today=TODAY)["note"]),
            1000)

    def test_hashes_and_opaque_refs_validated(self):
        for key in ("pre_registration_sha256", "observation_sha256"):
            for value in ("A" * 64, "a" * 63, "a" * 65, "g" * 64, 7, None):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    learning_record.report(record(**{key: value}), today=TODAY)
        for key in ("experiment_ref", "operator_ref"):
            for value in ("", "bad ref", "x" * 129, 7, None):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    learning_record.report(record(**{key: value}), today=TODAY)
        # The experiment reference follows the plan/outcome policy (colon ok).
        self.assertEqual(
            learning_record.report(record(experiment_ref="exp:1"), today=TODAY)["experiment_ref"],
            "exp:1")
        with self.assertRaises(ValueError):
            learning_record.report(record(operator_ref="colon:ref"), today=TODAY)

    def test_document_size_limit(self):
        with mock.patch.object(learning_record, "MAX_DOCUMENT_BYTES", 10):
            with self.assertRaises(ValueError):
                learning_record.report(record(), today=TODAY)

    def test_report_does_not_mutate_input(self):
        original = record()
        snapshot = copy.deepcopy(original)
        result = learning_record.report(original, today=TODAY)
        self.assertEqual(original, snapshot)
        self.assertIsNot(result["reasons"], original["reasons"])
        result["reasons"].append("no-stop-condition")
        self.assertEqual(original, snapshot)

    def test_to_profile_does_not_mutate_input(self):
        reported = learning_record.report(record(), today=TODAY)
        snapshot = copy.deepcopy(reported)
        learning_record.to_profile(reported, today=TODAY)
        self.assertEqual(reported, snapshot)

    def test_today_is_keyword_only(self):
        with self.assertRaises(TypeError):
            learning_record.report(record(), TODAY)
        with self.assertRaises(TypeError):
            learning_record.to_profile(record())

    def test_reason_mirror_matches_decide_vocabulary(self):
        # Both mirrors must equal the reasons decide() can emit; a new reason
        # in the engine would otherwise pass unnoticed.
        emitted = set()
        scenarios = [
            (plan(), outcome(), None, NOW),
            (plan(), outcome(contribution_minor=-200000), None, NOW),
            (plan(), outcome(spend_minor=500001), None, NOW),
            (plan(), outcome(orders=3, retained=2), None, NOW),
            (plan(), outcome(retained=2), None, NOW),
            (plan(), outcome(), {"schema": "bakata-learning-profile-v1",
                                 "signals": ["advertising-overrun"],
                                 "auto_policy_change": False,
                                 "weights_changed": False,
                                 "commercial_authorized": False}, NOW),
            (plan(), outcome(), None, NOW + 31 * 86400),
        ]
        for plan_value, outcome_value, profile, now in scenarios:
            emitted.update(ce.decide(plan_value, outcome_value, profile, now=now)["reasons"])
        self.assertEqual(set(checkpoint.REASONS), set(learning_record.REASONS))
        self.assertLessEqual(emitted, set(learning_record.REASONS))


if __name__ == "__main__":
    unittest.main()
