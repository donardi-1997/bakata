import io
import json
import sys
import unittest
from datetime import datetime, timezone
from unittest import mock

from intelligence import commercial_experiment as ce
from intelligence import commercial_experiment_preregistration as preregistration
from intelligence import experiment_authorization as authorization
from intelligence import experiment_checkpoint as checkpoint
from intelligence import experiment_learning_record as learning_record
from intelligence import experiment_observation as observation
from intelligence import experiment_ops as ops

TODAY = "2026-12-16"
OBSERVATION_TODAY = "2026-12-20"
STARTS = "2026-12-20"
ENDS = "2026-12-30"
STARTED = 1797000000
NOW = STARTED + 3600


def epoch(iso_day):
    return int(datetime.fromisoformat(iso_day)
               .replace(tzinfo=timezone.utc).timestamp())


def digest(char):
    return char * 64


# Every fixture below is synthetic: no Bakatá results, customers or hashes.
def experiment_plan():
    return {"schema": ce.SCHEMA, "experiment_ref": "exp-synthetic-1",
            "product_ref": "dropify-1-96",
            "hypothesis": "El producto mantiene margen positivo (sintetico)",
            "success_metric": "margin_bps", "success_threshold": 2500,
            "max_orders": 100, "max_spend_minor": 500000,
            "max_loss_minor": 200000, "max_days": 14, "min_samples": 5,
            "started_at": epoch("2026-12-22"), "rollback_ref": "rollback-1",
            "evidence_ref": "plan-review-1", "reversible": True}


def preregistration_document():
    return {
        "schema": preregistration.SCHEMA, "mode": preregistration.MODE,
        "pre_registration_ref": "prereg-synthetic-1",
        "registered_on": TODAY, "operator_ref": "operator-synthetic-1",
        "stage2_binding": {
            "identity": digest("a"), "prequal_evaluation_id": digest("b"),
            "population_sha256": digest("c"),
            "stage2_config_sha256": digest("d"), "pareto_layer": 1},
        "plan": experiment_plan(),
        "window": {"starts_on": STARTS, "ends_on": ENDS},
        "budget": {"policy_ref": "policy-synthetic-1",
                   "requested_direct_spend_minor": 400000,
                   "requested_loss_minor": 150000},
        "expected_metrics": ["margin_bps", "cpa_minor"],
        "stopping": {"stop-loss": "stop", "stop-spend": "stop",
                     "stop-window": "stop", "insufficient-data": "review",
                     "review": "review", "success": "review",
                     "continue": "continue"},
        "required_evidence": ["bakata-commercial-outcome-v1",
                              "bakata-sales-orders-v1"],
        "evidence_authenticated": False, "spend_authorized": False,
        "execution_authorized": False, "publication_authorized": False,
        "commercial_authorized": False,
    }


def authorization_document():
    return {"schema": authorization.SCHEMA,
            "pre_registration_sha256": digest("a"),
            "authorized_on": TODAY, "operator_ref": "operator-synthetic-1",
            "authorized_direct_spend_minor": 400000,
            "authorized_loss_minor": 150000,
            "channel_ref": "channel-synthetic-1", "expires_on": "2026-12-31",
            "checkpoints": ["2026-12-20", "2026-12-27"],
            "attestation_ref": "attestation-synthetic-1",
            "evidence_authenticated": False, "spend_authorized": False,
            "execution_authorized": False, "commercial_authorized": False}


def observation_document():
    return {
        "schema": observation.SCHEMA, "experiment_ref": "exp-001",
        "stage2_binding": {
            "identity": digest("a"), "prequal_evaluation_id": digest("b"),
            "population_sha256": digest("c"),
            "stage2_config_sha256": digest("d"), "pareto_layer": 1},
        "pre_registration_sha256": digest("e"),
        "baseline_sha256": digest("f"),
        "product_ref": "product-1", "attribution_ref": "attribution-1",
        "authorization_ref": "authorization-1",
        "window": {"starts_on": "2026-12-01", "ends_on": "2026-12-10"},
        "as_of": "2026-12-10", "recorded_on": "2026-12-17",
        "maturity_days": 7, "matured": True, "checkpoint_kind": "final",
        "placed_orders": 10, "retained_orders": 7, "returned_orders": 2,
        "failed_delivery_orders": 1, "retained_revenue_minor": 500000,
        "retained_cost_minor": 300000, "failed_delivery_loss_minor": 50000,
        "return_loss_minor": 40000, "ad_spend_minor": 60000,
        "fixed_test_cost_minor": 10000, "contribution_minor": 40000,
        "spend_total_minor": 70000, "realized_loss_minor": 0,
        "cac_ad_minor": 6000, "cac_total_minor": 7000,
        "cac_retained_minor": 8571, "margin_bps": 800,
        "retention_bps": 7000, "return_bps": 2000, "failed_bps": 1000,
        "evidence_ref": "sales-batch-1", "sales_sha256": digest("1"),
        "reconciled": True, "source_authenticated": False,
        "supersedes_observation_ref": None, "commercial_authorized": False,
        "ic01_outcome": {
            "schema": ce.OUTCOME_SCHEMA, "experiment_ref": "exp-001",
            "as_of": epoch("2026-12-10"), "orders": 10, "retained": 7,
            "revenue_minor": 500000, "spend_minor": 70000,
            "contribution_minor": 40000, "cpa_minor": 6000,
            "reconciled": True},
    }


def learning_record_document():
    return {"schema": learning_record.SCHEMA,
            "experiment_ref": "exp-synthetic-1",
            "pre_registration_sha256": digest("a"),
            "observation_sha256": digest("b"),
            "disposition": "success-review", "decided_on": TODAY,
            "operator_ref": "operator-synthetic-1",
            "reasons": ["success-metric-reached"],
            "note": "Registro sintetico sin datos reales",
            "commercial_authorized": False}


def decision_plan():
    return {"schema": ce.SCHEMA, "experiment_ref": "exp-001",
            "product_ref": "product-1",
            "hypothesis": "La contribucion retenida supera el umbral declarado.",
            "success_metric": "retention_bps", "success_threshold": 5000,
            "max_orders": 40, "max_spend_minor": 500000,
            "max_loss_minor": 200000, "max_days": 30, "min_samples": 5,
            "started_at": STARTED, "rollback_ref": "rollback-1",
            "evidence_ref": "review-1", "reversible": True}


def decision_outcome():
    return {"schema": ce.OUTCOME_SCHEMA, "experiment_ref": "exp-001",
            "as_of": NOW, "orders": 10, "retained": 8,
            "revenue_minor": 500000, "spend_minor": 60000,
            "contribution_minor": 40000, "cpa_minor": 6000,
            "reconciled": True}


def success_decision():
    decision = ce.decide(decision_plan(), decision_outcome(), None, now=NOW)
    assert decision["decision"] == "success"
    return decision


def run_cli(argv, payload):
    if not isinstance(payload, str):
        payload = json.dumps(payload)
    stdin = io.StringIO(payload)
    stdout, stderr = io.StringIO(), io.StringIO()
    with mock.patch("sys.stdin", stdin), \
            mock.patch("sys.stdout", stdout), \
            mock.patch("sys.stderr", stderr):
        code = ops.main(argv)
    return code, stdout.getvalue(), stderr.getvalue()


class ExperimentOpsTests(unittest.TestCase):
    def assert_success(self, argv, document):
        code, out, err = run_cli(argv, document)
        self.assertIs(type(code), int)
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        return json.loads(out)

    def assert_invalid(self, argv, payload, command):
        code, out, err = run_cli(argv, payload)
        self.assertIs(type(code), int)
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertEqual(json.loads(err),
                         {"error": "invalid", "command": command})
        return err

    def test_preregistration_dispatches_to_the_contract(self):
        expected = preregistration.report(preregistration_document(), today=TODAY)
        result = self.assert_success(
            ["preregistration", "--today", TODAY], preregistration_document())
        self.assertEqual(result, expected)

    def test_authorization_dispatches_to_the_contract(self):
        expected = authorization.report(authorization_document(), today=TODAY)
        result = self.assert_success(
            ["authorization", "--today", TODAY], authorization_document())
        self.assertEqual(result, expected)

    def test_observation_dispatches_to_the_contract(self):
        expected = observation.report(observation_document(),
                                      today=OBSERVATION_TODAY)
        result = self.assert_success(
            ["observation", "--today", OBSERVATION_TODAY], observation_document())
        self.assertEqual(result, expected)

    def test_checkpoint_passes_the_kind(self):
        decision = success_decision()
        labels = {}
        for kind in ops.CHECKPOINT_KINDS:
            with self.subTest(kind=kind):
                result = self.assert_success(
                    ["checkpoint", "--today", TODAY, "--kind", kind], decision)
                self.assertEqual(
                    result, checkpoint.label(decision, checkpoint_kind=kind))
                labels[kind] = result["label"]
        self.assertEqual(labels, {"safety": "favorable-interim",
                                  "interim": "favorable-interim",
                                  "final": "success-review"})

    def test_disposition_passes_kind_and_booleans(self):
        decision = success_decision()
        cases = (
            ("final", True, True, True, False, "success-review"),
            ("final", False, True, True, False, "inconclusive"),
            ("interim", True, True, True, False, "inconclusive"),
            ("final", True, True, False, False, "invalid-evidence"),
            ("final", True, True, True, True, "stopped-operator"),
        )
        for kind, matured, reconciled, evidence, operator, expected in cases:
            with self.subTest(kind=kind, matured=matured, reconciled=reconciled,
                              evidence=evidence, operator=operator):
                argv = ["disposition", "--today", TODAY, "--kind", kind,
                        "--matured", str(matured).lower(),
                        "--reconciled", str(reconciled).lower(),
                        "--evidence-valid", str(evidence).lower()]
                if operator:
                    argv += ["--operator-closed", "true"]
                result = self.assert_success(argv, decision)
                self.assertEqual(result, expected)
                self.assertEqual(
                    result,
                    checkpoint.disposition(
                        decision, checkpoint_kind=kind, matured=matured,
                        reconciled=reconciled, evidence_valid=evidence,
                        operator_closed=operator))

    def test_learning_dispatches_to_the_contract(self):
        expected = learning_record.report(learning_record_document(), today=TODAY)
        result = self.assert_success(
            ["learning", "--today", TODAY], learning_record_document())
        self.assertEqual(result, expected)

    def test_profile_dispatches_to_the_contract(self):
        expected = learning_record.to_profile(learning_record_document(),
                                              today=TODAY)
        result = self.assert_success(
            ["profile", "--today", TODAY], learning_record_document())
        self.assertEqual(result, expected)
        self.assertEqual(result["schema"], learning_record.PROFILE_SCHEMA)
        self.assertEqual(result["signals"], [])

    def test_today_is_required_for_every_command(self):
        cases = (
            (["preregistration"], preregistration_document()),
            (["authorization"], authorization_document()),
            (["observation"], observation_document()),
            (["checkpoint", "--kind", "final"], success_decision()),
            (["disposition", "--kind", "final", "--matured", "true",
              "--reconciled", "true", "--evidence-valid", "true"],
             success_decision()),
            (["learning"], learning_record_document()),
            (["profile"], learning_record_document()),
        )
        for argv, document in cases:
            with self.subTest(command=argv[0]):
                self.assert_invalid(argv, document, argv[0])

    def test_today_may_be_given_globally(self):
        result = self.assert_success(
            ["--today", TODAY, "learning"], learning_record_document())
        self.assertEqual(
            result, learning_record.report(learning_record_document(), today=TODAY))

    def test_main_reads_sys_argv_by_default(self):
        stdin = io.StringIO(json.dumps(learning_record_document()))
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv",
                               ["experiment_ops.py", "learning",
                                "--today", TODAY]), \
                mock.patch("sys.stdin", stdin), \
                mock.patch("sys.stdout", stdout), \
                mock.patch("sys.stderr", stderr):
            code = ops.main()
        self.assertEqual(code, 0)
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(json.loads(stdout.getvalue()),
                         learning_record.report(learning_record_document(),
                                                today=TODAY))

    def test_booleans_accept_only_exact_true_or_false(self):
        decision = success_decision()
        base = ["disposition", "--today", TODAY, "--kind", "final",
                "--matured", "true", "--reconciled", "true",
                "--evidence-valid", "true"]
        for flag in ("--matured", "--reconciled", "--evidence-valid",
                     "--operator-closed"):
            for value in ("1", "0", "yes", "no", "TRUE", "True", ""):
                with self.subTest(flag=flag, value=value):
                    self.assert_invalid(base + [flag, value], decision,
                                        "disposition")

    def test_unknown_checkpoint_kind_is_rejected(self):
        self.assert_invalid(
            ["checkpoint", "--today", TODAY, "--kind", "unknown"],
            success_decision(), "checkpoint")

    def test_malformed_json_returns_2_with_json_error(self):
        for payload in ("{not json", "", "[1, 2"):
            with self.subTest(payload=payload):
                err = self.assert_invalid(
                    ["learning", "--today", TODAY], payload, "learning")
                if payload:
                    self.assertNotIn(payload, err)

    def test_oversized_input_is_rejected(self):
        payload = "{" + " " * ops.MAX_INPUT_BYTES
        self.assertGreater(len(payload), ops.MAX_INPUT_BYTES)
        self.assert_invalid(["learning", "--today", TODAY], payload, "learning")

    def test_validation_error_does_not_echo_the_document(self):
        document = preregistration_document()
        document["customer"] = "marker-secret"
        err = self.assert_invalid(
            ["preregistration", "--today", TODAY], document, "preregistration")
        self.assertNotIn("marker-secret", err)
        self.assertNotIn("customer", err)

    def test_invalid_today_is_a_validation_error(self):
        self.assert_invalid(
            ["learning", "--today", "2026-1-01"], learning_record_document(),
            "learning")
        self.assert_invalid(
            ["learning", "--today", "2026-12-15"], learning_record_document(),
            "learning")

    def test_success_output_is_canonical_json(self):
        code, out, err = run_cli(
            ["learning", "--today", TODAY], learning_record_document())
        self.assertEqual((code, err), (0, ""))
        parsed = json.loads(out)
        canonical = json.dumps(parsed, sort_keys=True, separators=(",", ":"),
                               ensure_ascii=True)
        self.assertEqual(out, canonical + "\n")


if __name__ == "__main__":
    unittest.main()
