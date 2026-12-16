import copy
import hashlib
import json
import unittest
from datetime import datetime, timezone
from unittest import mock

from intelligence import commercial_experiment as ce
from intelligence import commercial_experiment_preregistration as prereg

TODAY = "2026-12-16"
REGISTERED = "2026-12-16"
STARTS = "2026-12-20"
ENDS = "2026-12-30"


def epoch(iso_day):
    return int(datetime.fromisoformat(iso_day).replace(tzinfo=timezone.utc).timestamp())


# All values below are synthetic placeholders, not Bakatá results or real hashes.
def plan(**changes):
    data = {"schema": ce.SCHEMA, "experiment_ref": "exp-synthetic-1",
            "product_ref": "dropify-1-96",
            "hypothesis": "El producto mantiene margen positivo (sintetico)",
            "success_metric": "margin_bps", "success_threshold": 2500,
            "max_orders": 100, "max_spend_minor": 500000,
            "max_loss_minor": 200000, "max_days": 14, "min_samples": 5,
            "started_at": epoch("2026-12-22"), "rollback_ref": "rollback-1",
            "evidence_ref": "plan-review-1", "reversible": True}
    data.update(changes)
    return data


def binding(**changes):
    data = {"identity": "a" * 64, "prequal_evaluation_id": "b" * 64,
            "population_sha256": "c" * 64, "stage2_config_sha256": "d" * 64,
            "pareto_layer": 1}
    data.update(changes)
    return data


def window(**changes):
    data = {"starts_on": STARTS, "ends_on": ENDS}
    data.update(changes)
    return data


def budget(**changes):
    data = {"policy_ref": "policy-synthetic-1",
            "requested_direct_spend_minor": 400000,
            "requested_loss_minor": 150000}
    data.update(changes)
    return data


def stopping(**changes):
    data = {"stop-loss": "stop", "stop-spend": "stop", "stop-window": "stop",
            "insufficient-data": "review", "review": "review",
            "success": "review", "continue": "continue"}
    data.update(changes)
    return data


def document(**changes):
    data = {"schema": prereg.SCHEMA, "mode": prereg.MODE,
            "pre_registration_ref": "prereg-synthetic-1",
            "registered_on": REGISTERED, "operator_ref": "operator-synthetic-1",
            "stage2_binding": binding(), "plan": plan(), "window": window(),
            "budget": budget(), "expected_metrics": ["cpa_minor", "margin_bps"],
            "stopping": stopping(),
            "required_evidence": ["bakata-commercial-outcome-v1",
                                  "bakata-sales-orders-v1"],
            "evidence_authenticated": False, "spend_authorized": False,
            "execution_authorized": False, "publication_authorized": False,
            "commercial_authorized": False}
    data.update(changes)
    return data


def canonical_digest(result):
    body = {key: value for key, value in result.items() if key != prereg.DIGEST_FIELD}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True, allow_nan=False).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


class CommercialExperimentPreregistrationTests(unittest.TestCase):
    def test_valid_document_normalizes_and_returns_digest(self):
        result = prereg.report(document(), today=TODAY)
        self.assertEqual(set(result), set(prereg.DOCUMENT_FIELDS) | {prereg.DIGEST_FIELD})
        self.assertEqual(result["schema"], prereg.SCHEMA)
        self.assertEqual(result["mode"], "offline-preregistration")
        self.assertEqual(result["registered_on"], REGISTERED)
        self.assertEqual(result["expected_metrics"], ["margin_bps", "cpa_minor"])
        self.assertEqual(result["required_evidence"],
                         ["bakata-sales-orders-v1", "bakata-commercial-outcome-v1"])
        self.assertEqual(tuple(result["stopping"]), prereg.STOP_RULES)
        self.assertEqual(result["plan"], plan())
        for flag in prereg.AUTHORIZATION_FIELDS:
            self.assertIs(result[flag], False)
        self.assertRegex(result[prereg.DIGEST_FIELD], r"^[0-9a-f]{64}$")

    def test_p01_exact_shape_schema_mode_and_size(self):
        with self.assertRaises(ValueError):
            prereg.report(document(extra="x"), today=TODAY)
        missing = document()
        del missing["budget"]
        with self.assertRaises(ValueError):
            prereg.report(missing, today=TODAY)
        with self.assertRaises(ValueError):
            prereg.report(document(schema="bakata-other-v1"), today=TODAY)
        with self.assertRaises(ValueError):
            prereg.report(document(mode="live"), today=TODAY)
        with self.assertRaises(ValueError):
            prereg.report([], today=TODAY)
        with mock.patch.object(prereg, "MAX_DOCUMENT_BYTES", 10):
            with self.assertRaises(ValueError):
                prereg.report(document(), today=TODAY)

    def test_p02_strict_integers_reject_bools(self):
        for value in (True, False, "1", 1.0, None, -1, 0):
            with self.subTest(layer=value), self.assertRaises(ValueError):
                prereg.report(document(stage2_binding=binding(pareto_layer=value)),
                              today=TODAY)
        for key in ("requested_direct_spend_minor", "requested_loss_minor"):
            for value in (True, False, "10", 10.0, None):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    prereg.report(document(budget=budget(**{key: value})), today=TODAY)

    def test_p03_opaque_references(self):
        for value in ("", "bad ref", "colon:ref", "x" * 129, 7, None, True):
            with self.subTest(field="pre_registration_ref", value=value):
                with self.assertRaises(ValueError):
                    prereg.report(document(pre_registration_ref=value), today=TODAY)
            with self.subTest(field="operator_ref", value=value):
                with self.assertRaises(ValueError):
                    prereg.report(document(operator_ref=value), today=TODAY)
            with self.subTest(field="policy_ref", value=value):
                with self.assertRaises(ValueError):
                    prereg.report(document(budget=budget(policy_ref=value)), today=TODAY)

    def test_p04_stage2_binding(self):
        for key in prereg.BINDING_FIELDS:
            missing = binding()
            del missing[key]
            with self.subTest(missing=key), self.assertRaises(ValueError):
                prereg.report(document(stage2_binding=missing), today=TODAY)
        with self.assertRaises(ValueError):
            prereg.report(document(stage2_binding=binding(extra="x")), today=TODAY)
        for key in ("identity", "prequal_evaluation_id", "population_sha256",
                    "stage2_config_sha256"):
            for value in ("A" * 64, "a" * 63, "a" * 65, "g" * 64, 7, None):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    prereg.report(document(stage2_binding=binding(**{key: value})),
                                  today=TODAY)
        for value in (0, -1, True, "1", 1.0, None):
            with self.subTest(layer=value), self.assertRaises(ValueError):
                prereg.report(document(stage2_binding=binding(pareto_layer=value)),
                              today=TODAY)

    def test_p05_plan_contract_is_reused(self):
        for bad in ({"reversible": False}, {"success_metric": "gmroi"},
                    {"max_days": 31}, {"started_at": 0}, {"hypothesis": ""},
                    {"hypothesis": "bad\x01text"}, {"min_samples": 101},
                    {"success_threshold": 10001}, {"extra": 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                prereg.report(document(plan=plan(**bad)), today=TODAY)
        with self.assertRaises(ValueError):
            prereg.report(document(plan=[]), today=TODAY)

    def test_p06_window_and_chronology(self):
        rejected = (
            document(window=window(starts_on="2026-02-30")),
            document(window=window(starts_on="2026-1-01")),
            document(window=window(starts_on="20261220")),
            document(window=window(ends_on=STARTS)),
            document(window=window(starts_on=ENDS, ends_on=STARTS)),
            document(window=window(ends_on="2027-03-21")),
            document(window={"starts_on": STARTS}),
            document(window=window(extra="x")),
            document(registered_on="2026-12-17"),
            document(plan=plan(started_at=epoch("2026-12-19"))),
            document(plan=plan(started_at=epoch(ENDS))),
        )
        for value in rejected:
            with self.subTest(value=value["window"]), self.assertRaises(ValueError):
                prereg.report(value, today=TODAY)
        for today in (STARTS, ENDS, "2027-01-01", 20261216):
            with self.subTest(today=today), self.assertRaises(ValueError):
                prereg.report(document(), today=today)
        # Accepted boundaries: exactly 90 days, plan starts at the opening
        # instant, and the last second before the exclusive end.
        prereg.report(document(window=window(ends_on="2027-03-20")), today=TODAY)
        prereg.report(document(plan=plan(started_at=epoch(STARTS))), today=TODAY)
        prereg.report(document(plan=plan(started_at=epoch(ENDS) - 1)), today=TODAY)
        prereg.report(document(registered_on="2026-12-15"), today=TODAY)

    def test_p07_budget(self):
        for value in (-1, prereg.MAX_MINOR + 1, True, "10", 10.0, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                prereg.report(document(budget=budget(requested_direct_spend_minor=value)),
                              today=TODAY)
        with self.assertRaises(ValueError):
            prereg.report(document(budget=budget(requested_direct_spend_minor=500001)),
                          today=TODAY)
        with self.assertRaises(ValueError):
            prereg.report(document(budget=budget(requested_loss_minor=200001)),
                          today=TODAY)
        with self.assertRaises(ValueError):
            prereg.report(document(budget=budget(extra="x")), today=TODAY)
        # Matches the plan caps exactly; zeros are also allowed.
        prereg.report(document(budget=budget(requested_direct_spend_minor=500000,
                                             requested_loss_minor=200000)), today=TODAY)
        prereg.report(document(budget=budget(requested_direct_spend_minor=0,
                                             requested_loss_minor=0)), today=TODAY)

    def test_p08_expected_metrics(self):
        for value in ([], ["gmroi"], ["margin_bps", "margin_bps"], ["cpa_minor"],
                      "margin_bps", [1], None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                prereg.report(document(expected_metrics=value), today=TODAY)
        result = prereg.report(document(expected_metrics=list(reversed(ce.METRICS))),
                               today=TODAY)
        self.assertEqual(result["expected_metrics"], list(ce.METRICS))

    def test_p09_stopping_rules(self):
        missing = stopping()
        del missing["review"]
        for value in (missing, stopping(extra="stop"), stopping(hold="stop"),
                      stopping(**{"stop-loss": "review"}),
                      stopping(**{"stop-spend": "continue"}),
                      stopping(**{"stop-window": "review"}),
                      stopping(success="continue"), stopping(success="stop"),
                      stopping(**{"continue": "review"}),
                      stopping(**{"insufficient-data": "continue"}),
                      stopping(review="continue")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                prereg.report(document(stopping=value), today=TODAY)
        # Review and insufficient-data may escalate to stop.
        prereg.report(document(stopping=stopping(
            **{"insufficient-data": "stop", "review": "stop"})), today=TODAY)

    def test_p10_required_evidence(self):
        for value in ([], ["bakata-sales-orders-v1"],
                      ["bakata-commercial-outcome-v1"], ["unknown-v1"],
                      ["bakata-sales-orders-v1", "bakata-sales-orders-v1"],
                      ["bakata-sales-orders-v1", "bakata-commercial-outcome-v1",
                       "marketing-attribution-v1"],
                      ["bakata-sales-orders-v1", "bakata-commercial-outcome-v1",
                       "marketing-metrics-v1"],
                      "bakata-sales-orders-v1", [1], None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                prereg.report(document(required_evidence=value), today=TODAY)
        paired = ["bakata-sales-orders-v1", "bakata-commercial-outcome-v1",
                  "marketing-attribution-v1", "marketing-metrics-v1"]
        result = prereg.report(document(required_evidence=list(reversed(paired))),
                               today=TODAY)
        self.assertEqual(result["required_evidence"], paired)

    def test_p11_authorization_flags_are_exactly_false(self):
        for flag in prereg.AUTHORIZATION_FIELDS:
            for value in (True, 1, 0, None, "false"):
                with self.subTest(flag=flag, value=value), self.assertRaises(ValueError):
                    prereg.report(document(**{flag: value}), today=TODAY)

    def test_p12_denylist_and_urls(self):
        for key in sorted(prereg.DENIED_KEYS):
            doc = document()
            doc["budget"][key] = "synthetic"
            with self.subTest(key=key), self.assertRaises(ValueError):
                prereg.report(doc, today=TODAY)
        with self.assertRaises(ValueError):
            prereg.report(document(customer="synthetic"), today=TODAY)
        with self.assertRaises(ValueError):
            prereg.report(document(stage2_binding=binding(Account="synthetic")),
                          today=TODAY)
        for text in ("visita http://example.invalid",
                     "HTTPS://example.invalid/path",
                     "margen https://example.invalid"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                prereg.report(document(plan=plan(hypothesis=text)), today=TODAY)
        # Plain words that merely start with "http" are not URLs.
        prereg.report(document(plan=plan(hypothesis="http sin esquema")), today=TODAY)

    def test_p13_digest_is_deterministic_and_canonical(self):
        first = prereg.report(document(), today=TODAY)
        second = prereg.report(document(), today=TODAY)
        self.assertEqual(first, second)
        shuffled = document()
        shuffled = dict(reversed(list(shuffled.items())))
        for key in ("stage2_binding", "plan", "window", "budget", "stopping"):
            shuffled[key] = dict(reversed(list(shuffled[key].items())))
        third = prereg.report(shuffled, today=TODAY)
        self.assertEqual(first[prereg.DIGEST_FIELD], third[prereg.DIGEST_FIELD])
        self.assertEqual(first[prereg.DIGEST_FIELD], canonical_digest(first))
        unicode_result = prereg.report(document(plan=plan(hypothesis="margen á")),
                                       today=TODAY)
        self.assertEqual(unicode_result[prereg.DIGEST_FIELD], canonical_digest(unicode_result))
        changed = prereg.report(document(operator_ref="operator-synthetic-2"), today=TODAY)
        self.assertNotEqual(first[prereg.DIGEST_FIELD], changed[prereg.DIGEST_FIELD])

    def test_report_does_not_mutate_input(self):
        original = document()
        snapshot = copy.deepcopy(original)
        prereg.report(original, today=TODAY)
        self.assertEqual(original, snapshot)

    def test_today_is_keyword_only(self):
        with self.assertRaises(TypeError):
            prereg.report(document(), TODAY)


if __name__ == "__main__":
    unittest.main()
