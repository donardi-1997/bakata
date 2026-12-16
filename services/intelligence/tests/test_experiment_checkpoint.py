import unittest

from intelligence import commercial_experiment as ce
from intelligence import experiment_checkpoint as checkpoint

STARTED = 1797000000
NOW = STARTED + 3600


def plan(**overrides):
    data = {
        "schema": ce.SCHEMA,
        "experiment_ref": "exp-001",
        "product_ref": "product-1",
        "hypothesis": "La contribución retenida supera el umbral declarado.",
        "success_metric": "retention_bps",
        "success_threshold": 5000,
        "max_orders": 40,
        "max_spend_minor": 500000,
        "max_loss_minor": 200000,
        "max_days": 30,
        "min_samples": 5,
        "started_at": STARTED,
        "rollback_ref": "rollback-1",
        "evidence_ref": "review-1",
        "reversible": True,
    }
    data.update(overrides)
    return data


def outcome(**overrides):
    data = {
        "schema": ce.OUTCOME_SCHEMA,
        "experiment_ref": "exp-001",
        "as_of": NOW,
        "orders": 10,
        "retained": 8,
        "revenue_minor": 500000,
        "spend_minor": 60000,
        "contribution_minor": 40000,
        "cpa_minor": 6000,
        "reconciled": True,
    }
    data.update(overrides)
    return data


def decided(**overrides):
    return ce.decide(plan(), outcome(**overrides), None, now=NOW)


class ExperimentCheckpointTests(unittest.TestCase):
    def test_real_success_only_closes_at_the_final_checkpoint(self):
        success = decided()
        self.assertEqual(success["decision"], "success")
        for kind in ("safety", "interim"):
            labeled = checkpoint.label(success, checkpoint_kind=kind)
            self.assertEqual(labeled["label"], "favorable-interim")
            self.assertFalse(labeled["closes"])
        final = checkpoint.label(success, checkpoint_kind="final")
        self.assertEqual(final["label"], "success-review")
        self.assertTrue(final["closes"])

    def test_real_stops_always_close(self):
        cases = {
            "stop-loss": decided(contribution_minor=-200000),
            "stop-spend": decided(spend_minor=500001),
            "stop-window": ce.decide(plan(), outcome(), None, now=STARTED + 31 * 86400),
        }
        for expected, real in cases.items():
            self.assertEqual(real["decision"], expected)
            for kind in checkpoint.CHECKPOINT_KINDS:
                labeled = checkpoint.label(real, checkpoint_kind=kind)
                self.assertEqual(labeled["label"], "stopped-" + expected.removeprefix("stop-"))
                self.assertTrue(labeled["closes"])

    def test_real_non_terminal_decisions_do_not_close(self):
        low = decided(orders=3, retained=2)
        self.assertEqual(low["decision"], "insufficient-data")
        self.assertFalse(checkpoint.label(low, checkpoint_kind="interim")["closes"])
        keep = decided(retained=3)
        self.assertEqual(keep["decision"], "continue")
        self.assertFalse(checkpoint.label(keep, checkpoint_kind="interim")["closes"])

    def test_final_success_requires_matured_reconciled_evidence(self):
        success = decided()
        self.assertEqual(
            checkpoint.disposition(success, checkpoint_kind="final", matured=True, reconciled=True,
                                   evidence_valid=True),
            "success-review")
        self.assertEqual(
            checkpoint.disposition(success, checkpoint_kind="final", matured=False, reconciled=True,
                                   evidence_valid=True),
            "inconclusive")
        self.assertEqual(
            checkpoint.disposition(success, checkpoint_kind="interim", matured=True, reconciled=True,
                                   evidence_valid=True),
            "inconclusive")

    def test_invalid_evidence_wins_over_any_reading(self):
        self.assertEqual(
            checkpoint.disposition(decided(contribution_minor=-200000), checkpoint_kind="interim",
                                   matured=False, reconciled=False, evidence_valid=False),
            "invalid-evidence")

    def test_operator_closure_is_never_success(self):
        self.assertEqual(
            checkpoint.disposition(decided(), checkpoint_kind="final", matured=True,
                                   reconciled=True, evidence_valid=True, operator_closed=True),
            "stopped-operator")

    def test_forged_decisions_are_rejected(self):
        real = decided()
        forged = [
            {key: real[key] for key in ("schema", "decision", "reasons")},
            {**real, "extra": 1},
            {**real, "spend_authorized": True},
            {**real, "auto_action": True},
            {**real, "commercial_authorized": True},
            {**real, "reasons": ["loss-cap-exceeded", "whatever"]},
            {**real, "reasons": []},
            {**real, "experiment_ref": "exp 001"},
            {**real, "metrics": {}},
            {**real, "metrics": {**real["metrics"], "orders": True}},
        ]
        for value in forged:
            with self.assertRaises(ValueError):
                checkpoint.label(value, checkpoint_kind="final")

    def test_incoherent_decision_reasons_are_rejected(self):
        real = decided(contribution_minor=-200000)
        self.assertEqual(real["decision"], "stop-loss")
        incoherent = {**real, "decision": "success"}
        with self.assertRaises(ValueError):
            checkpoint.label(incoherent, checkpoint_kind="final")
        keep = decided(retained=3)
        self.assertEqual(keep["decision"], "continue")
        with self.assertRaises(ValueError):
            checkpoint.label({**keep, "reasons": ["no-stop-condition", "window-exceeded"]},
                             checkpoint_kind="interim")
        success = decided()
        with self.assertRaises(ValueError):
            checkpoint.label({**success, "reasons": ["success-metric-reached", "no-stop-condition"]},
                             checkpoint_kind="final")

    def test_stop_requires_rollback_reference(self):
        real = decided(contribution_minor=-200000)
        self.assertIsNotNone(real["rollback_ref"])
        with self.assertRaises(ValueError):
            checkpoint.label({**real, "rollback_ref": None}, checkpoint_kind="final")
        with self.assertRaises(ValueError):
            checkpoint.label({**decided(), "rollback_ref": "rollback-1"}, checkpoint_kind="final")

    def test_explicit_booleans_are_required(self):
        success = decided()
        for bad in (1, "true", None):
            with self.assertRaises(ValueError):
                checkpoint.disposition(success, checkpoint_kind="final", matured=bad,
                                       reconciled=True, evidence_valid=True)
        with self.assertRaises(ValueError):
            checkpoint.disposition(success, checkpoint_kind="final", matured=True,
                                   reconciled=True, evidence_valid=True, operator_closed=1)
        with self.assertRaises(ValueError):
            checkpoint.label(success, checkpoint_kind="unknown")


if __name__ == "__main__":
    unittest.main()
