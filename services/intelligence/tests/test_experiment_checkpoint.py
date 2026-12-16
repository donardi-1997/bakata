import unittest

from intelligence import commercial_experiment
from intelligence import experiment_checkpoint as checkpoint


def decision(name, reasons=("no-stop-condition",)):
    return {
        "schema": commercial_experiment.DECISION_SCHEMA,
        "experiment_ref": "exp-001",
        "as_of": 1797000000,
        "decision": name,
        "reasons": list(reasons),
        "metrics": {"orders": 3},
        "rollback_ref": "rollback-1" if name.startswith("stop") else None,
        "auto_action": False,
        "commercial_authorized": False,
    }


class ExperimentCheckpointTests(unittest.TestCase):
    def test_success_only_closes_at_the_final_checkpoint(self):
        for kind in ("safety", "interim"):
            labeled = checkpoint.label(decision("success", ("success-metric-reached",)), checkpoint_kind=kind)
            self.assertEqual(labeled["label"], "favorable-interim")
            self.assertFalse(labeled["closes"])
        final = checkpoint.label(decision("success", ("success-metric-reached",)), checkpoint_kind="final")
        self.assertEqual(final["label"], "success-review")
        self.assertTrue(final["closes"])

    def test_stops_always_close(self):
        for name, expected in (("stop-loss", "stopped-loss"), ("stop-spend", "stopped-spend"), ("stop-window", "stopped-window")):
            for kind in checkpoint.CHECKPOINT_KINDS:
                labeled = checkpoint.label(decision(name), checkpoint_kind=kind)
                self.assertEqual(labeled["label"], expected)
                self.assertTrue(labeled["closes"])

    def test_non_terminal_decisions_do_not_close(self):
        for name in ("insufficient-data", "review", "continue"):
            labeled = checkpoint.label(decision(name), checkpoint_kind="interim")
            self.assertEqual(labeled["label"], name)
            self.assertFalse(labeled["closes"])

    def test_final_success_requires_matured_reconciled_evidence(self):
        success = decision("success", ("success-metric-reached",))
        self.assertEqual(
            checkpoint.disposition(success, checkpoint_kind="final", matured=True, reconciled=True),
            "success-review")
        self.assertEqual(
            checkpoint.disposition(success, checkpoint_kind="final", matured=False, reconciled=True),
            "inconclusive")
        self.assertEqual(
            checkpoint.disposition(success, checkpoint_kind="final", matured=True, reconciled=False),
            "inconclusive")
        self.assertEqual(
            checkpoint.disposition(success, checkpoint_kind="interim", matured=True, reconciled=True),
            "inconclusive")

    def test_invalid_evidence_wins_over_any_reading(self):
        self.assertEqual(
            checkpoint.disposition(decision("stop-loss"), checkpoint_kind="interim",
                                   matured=False, reconciled=False, evidence_valid=False),
            "invalid-evidence")

    def test_operator_closure_is_never_success(self):
        self.assertEqual(
            checkpoint.disposition(decision("success", ("success-metric-reached",)),
                                   checkpoint_kind="final", matured=True, reconciled=True,
                                   operator_closed=True),
            "stopped-operator")

    def test_stop_disposition_is_preserved(self):
        self.assertEqual(
            checkpoint.disposition(decision("stop-window"), checkpoint_kind="final",
                                   matured=True, reconciled=True),
            "stopped-window")

    def test_decisions_that_authorize_commerce_are_rejected(self):
        for field in ("auto_action", "commercial_authorized"):
            bad = decision("continue")
            bad[field] = True
            with self.assertRaises(ValueError):
                checkpoint.label(bad, checkpoint_kind="interim")
        bad = decision("continue")
        bad["decision"] = "launch"
        with self.assertRaises(ValueError):
            checkpoint.label(bad, checkpoint_kind="interim")
        bad = decision("continue")
        bad["reasons"] = []
        with self.assertRaises(ValueError):
            checkpoint.label(bad, checkpoint_kind="interim")
        with self.assertRaises(ValueError):
            checkpoint.label(decision("continue"), checkpoint_kind="unknown")

    def test_explicit_booleans_are_required(self):
        for bad in (1, "true", None):
            with self.assertRaises(ValueError):
                checkpoint.disposition(decision("success"), checkpoint_kind="final",
                                       matured=bad, reconciled=True)


if __name__ == "__main__":
    unittest.main()
