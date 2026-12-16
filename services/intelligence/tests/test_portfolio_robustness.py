import copy
import unittest

from intelligence import portfolio_robustness as pr

# All rows below are clearly fictitious synthetic fixtures; no real
# identities, costs or products are used.
POLICY = {"min_layer": 1, "require_positive_contribution": True,
          "require_cac_headroom": True, "require_refusal_headroom": True}


def scen(**changes):
    data = {"status": "computed", "E_CM_ship_cop": 10000, "CAC_max_cop": 5000,
            "r_star_bps": 8000, "refusal_bps": 2000, "planned_cac_cop": 3000}
    data.update(changes)
    return data


def prod(identity="a" * 64, layer=1, conservative=None, base=None, favorable=None):
    return {"identity": identity, "pareto_layer": layer,
            "scenarios": {"conservative": conservative if conservative is not None else scen(),
                          "base": base if base is not None else scen(),
                          "favorable": favorable if favorable is not None else scen()}}


class PortfolioRobustnessTests(unittest.TestCase):
    def test_robust_row(self):
        result = pr.classify([prod()], policy=dict(POLICY))
        self.assertEqual(result["schema"], "bakata-portfolio-robustness-v1")
        self.assertEqual(result["policy"], POLICY)
        self.assertTrue(result["scenarios_are_hypotheses"])
        self.assertEqual(len(result["rows"]), 1)
        row = result["rows"][0]
        self.assertEqual(row["identity"], "a" * 64)
        self.assertEqual(row["pareto_layer"], 1)
        self.assertEqual(row["classification"], "robust_favorable")
        self.assertTrue(row["kept"])
        self.assertEqual(row["reasons"], ["conservative-positive-contribution",
                                          "conservative-cac-headroom",
                                          "conservative-refusal-headroom"])
        self.assertEqual(row["conservative"],
                         {"E_CM_ship_cop": 10000, "CAC_max_cop": 5000,
                          "r_star_bps": 8000, "refusal_bps": 2000,
                          "planned_cac_cop": 3000, "cac_headroom_cop": 2000,
                          "refusal_headroom_bps": 6000})
        self.assertEqual(result["counts"], {"robust_favorable": 1, "base_only": 0,
                                            "not_favorable": 0, "insufficient_data": 0})
        self.assertEqual(result["by_layer"], {1: {"robust_favorable": 1}})

    def test_base_only_row(self):
        row = prod(conservative=scen(E_CM_ship_cop=-500))
        result = pr.classify([row], policy=dict(POLICY))
        out = result["rows"][0]
        self.assertEqual(out["classification"], "base_only")
        self.assertFalse(out["kept"])
        self.assertEqual(out["reasons"],
                         ["conservative-negative-contribution",
                          "conservative-cac-headroom",
                          "conservative-refusal-headroom",
                          "base-positive-contribution"])
        self.assertEqual(result["counts"]["base_only"], 1)

    def test_not_favorable_row(self):
        failing = scen(E_CM_ship_cop=0, CAC_max_cop=2999, r_star_bps=2000)
        result = pr.classify([prod(conservative=failing, base=failing)],
                             policy=dict(POLICY))
        out = result["rows"][0]
        self.assertEqual(out["classification"], "not_favorable")
        self.assertFalse(out["kept"])
        self.assertEqual(out["reasons"],
                         ["conservative-negative-contribution",
                          "conservative-cac-exceeded",
                          "conservative-refusal-exceeded",
                          "base-negative-contribution"])
        self.assertEqual(out["conservative"]["cac_headroom_cop"], -1)
        self.assertEqual(out["conservative"]["refusal_headroom_bps"], 0)
        self.assertEqual(result["by_layer"], {1: {"not_favorable": 1}})

    def test_insufficient_data_row(self):
        missing = scen(status="insufficient_cost_data", E_CM_ship_cop=None,
                       CAC_max_cop=None, r_star_bps=None)
        for kwargs in ({"base": missing}, {"favorable": missing},
                       {"conservative": missing}):
            with self.subTest(kwargs=tuple(kwargs)):
                result = pr.classify([prod(**kwargs)], policy=dict(POLICY))
                out = result["rows"][0]
                self.assertEqual(out["classification"], "insufficient_data")
                self.assertEqual(out["reasons"], ["missing_cost_data"])
                self.assertFalse(out["kept"])
                self.assertEqual(result["counts"]["insufficient_data"], 1)
        out = pr.classify([prod(conservative=missing)], policy=dict(POLICY))["rows"][0]
        self.assertIsNone(out["conservative"]["E_CM_ship_cop"])
        self.assertIsNone(out["conservative"]["cac_headroom_cop"])
        self.assertIsNone(out["conservative"]["refusal_headroom_bps"])

    def test_exact_cac_tie_counts_as_headroom(self):
        row = prod(conservative=scen(CAC_max_cop=3000))  # planned_cac_cop == 3000
        result = pr.classify([row], policy=dict(POLICY))
        out = result["rows"][0]
        self.assertEqual(out["classification"], "robust_favorable")
        self.assertTrue(out["kept"])
        self.assertIn("conservative-cac-headroom", out["reasons"])
        self.assertEqual(out["conservative"]["cac_headroom_cop"], 0)

    def test_r_star_equal_to_refusal_has_no_headroom(self):
        row = prod(conservative=scen(r_star_bps=2000))  # refusal_bps == 2000
        result = pr.classify([row], policy=dict(POLICY))
        out = result["rows"][0]
        self.assertEqual(out["classification"], "base_only")
        self.assertFalse(out["kept"])
        self.assertIn("conservative-refusal-exceeded", out["reasons"])
        self.assertEqual(out["conservative"]["refusal_headroom_bps"], 0)

    def test_duplicate_identity_rejected(self):
        rows = [prod(), prod(conservative=scen(E_CM_ship_cop=-1))]
        with self.assertRaises(ValueError):
            pr.classify(rows, policy=dict(POLICY))

    def test_bool_as_int_rejected(self):
        bad_rows = []
        for changes in ({"pareto_layer": True},):
            row = prod()
            row.update(changes)
            bad_rows.append(row)
        for field in ("E_CM_ship_cop", "CAC_max_cop", "r_star_bps",
                      "refusal_bps", "planned_cac_cop"):
            bad_rows.append(prod(conservative=scen(**{field: True})))
        for row in bad_rows:
            with self.subTest(row=row), self.assertRaises(ValueError):
                pr.classify([row], policy=dict(POLICY))
        with self.assertRaises(ValueError):
            pr.classify([prod()], policy={**POLICY, "min_layer": True})

    def test_layer_zero_rejected(self):
        with self.assertRaises(ValueError):
            pr.classify([prod(layer=0)], policy=dict(POLICY))

    def test_more_than_max_rows_rejected(self):
        rows = [prod(identity=f"{i:064x}") for i in range(pr.MAX_ROWS + 1)]
        with self.assertRaises(ValueError):
            pr.classify(rows, policy=dict(POLICY))

    def test_relaxed_policy_rejected(self):
        for field in ("require_positive_contribution", "require_cac_headroom",
                      "require_refusal_headroom"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                pr.classify([prod()], policy={**POLICY, field: False})
        with self.assertRaises(ValueError):
            pr.classify([prod()], policy={**POLICY, "min_layer": 0})

    def test_deterministic_identity_order(self):
        rows = [prod(identity="c" * 64, layer=2),
                prod(identity="a" * 64, layer=1),
                prod(identity="b" * 64, layer=1,
                     conservative=scen(E_CM_ship_cop=-1))]
        forward = pr.classify(copy.deepcopy(rows), policy=dict(POLICY))
        shuffled = pr.classify(copy.deepcopy(list(reversed(rows))), policy=dict(POLICY))
        self.assertEqual(forward, shuffled)
        self.assertEqual([row["identity"] for row in forward["rows"]],
                         ["a" * 64, "b" * 64, "c" * 64])
        self.assertEqual(forward["by_layer"],
                         {1: {"robust_favorable": 1, "base_only": 1},
                          2: {"robust_favorable": 1}})

    def test_invalid_shapes_rejected(self):
        bad_rows = [prod(identity="g" * 64), prod(identity="a" * 63),
                    {**prod(), "extra": 1},
                    {"identity": "a" * 64, "pareto_layer": 1}]
        for row in bad_rows:
            with self.subTest(row=row), self.assertRaises(ValueError):
                pr.classify([row], policy=dict(POLICY))
        with self.assertRaises(ValueError):
            pr.classify([prod()], policy={**POLICY, "extra": True})

    def test_commercial_authorized_is_never_true(self):
        rows = [prod(),
                prod(identity="b" * 64,
                     base=scen(status="insufficient_cost_data",
                               E_CM_ship_cop=None, CAC_max_cop=None, r_star_bps=None))]
        result = pr.classify(rows, policy=dict(POLICY))
        self.assertIs(result["commercial_authorized"], False)
        self.assertIs(result["scenarios_are_hypotheses"], True)


if __name__ == "__main__":
    unittest.main()
