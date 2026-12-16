import unittest

from intelligence.portfolio_robustness import classify


def scenario(**overrides):
    value = {
        "status": "computed",
        "E_CM_ship_cop": 1000,
        "CAC_max_cop": 5000,
        "r_star_bps": 8000,
        "refusal_bps": 5000,
        "planned_cac_cop": 1000,
    }
    value.update(overrides)
    return value


def make_row(number=1, layer=1, missing_codes=None, conservative=None,
             base=None, favorable=None):
    return {
        "identity": f"{number:064x}",
        "pareto_layer": layer,
        "missing_codes": [] if missing_codes is None else missing_codes,
        "scenarios": {
            "conservative": scenario() if conservative is None else conservative,
            "base": scenario() if base is None else base,
            "favorable": scenario() if favorable is None else favorable,
        },
    }


def classify_one(row):
    return classify([row])["rows"][0]


class PortfolioRobustnessTests(unittest.TestCase):
    def test_global_shape_and_never_authorizes_commercial_action(self):
        result = classify([make_row()])
        self.assertEqual(
            set(result),
            {"schema", "rows", "counts", "by_layer",
             "scenarios_are_hypotheses", "commercial_authorized"})
        self.assertEqual(result["schema"], "bakata-portfolio-robustness-v1")
        self.assertIs(result["scenarios_are_hypotheses"], True)
        self.assertIs(result["commercial_authorized"], False)
        self.assertEqual(result["counts"], {"A": 1, "B": 0, "C": 0, "D": 0})
        self.assertEqual(
            result["by_layer"], {1: {"A": 1, "B": 0, "C": 0, "D": 0}})

    def test_empty_portfolio(self):
        result = classify([])
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["counts"], {"A": 0, "B": 0, "C": 0, "D": 0})
        self.assertEqual(result["by_layer"], {})
        self.assertIs(result["commercial_authorized"], False)

    def test_a_requires_conservative_and_base(self):
        row = classify_one(make_row())
        self.assertEqual(row["classification"], "A")
        self.assertEqual(row["category"], "priority_review")
        self.assertFalse(row["triples"]["conservative"]["cac_max_nonpositive"])
        self.assertFalse(row["triples"]["base"]["r_star_negative"])
        weak_variants = [
            {"conservative": scenario(E_CM_ship_cop=-1)},
            {"base": scenario(E_CM_ship_cop=-1)},
            {"conservative": scenario(CAC_max_cop=999)},
            {"base": scenario(CAC_max_cop=999)},
            {"conservative": scenario(r_star_bps=4999)},
            {"base": scenario(r_star_bps=4999)},
            {"conservative": scenario(E_CM_ship_cop=0)},
            {"base": scenario(E_CM_ship_cop=0)},
        ]
        for overrides in weak_variants:
            with self.subTest(overrides=overrides):
                result = classify_one(make_row(**overrides))
                self.assertEqual(result["classification"], "B")
                self.assertEqual(result["category"], "border_review")

    def test_a_ignores_favorable_gate_but_not_its_presence(self):
        weak_favorable = scenario(
            E_CM_ship_cop=-5000, CAC_max_cop=-1, r_star_bps=-1)
        row = classify_one(make_row(favorable=weak_favorable))
        self.assertEqual(row["classification"], "A")

    def test_exact_tie_in_cac_max_is_b_not_a(self):
        row = classify_one(make_row(
            conservative=scenario(CAC_max_cop=1000, planned_cac_cop=1000)))
        self.assertEqual(row["classification"], "B")
        self.assertIn("conservative-cac-headroom-zero", row["reasons"])
        self.assertEqual(row["triples"]["conservative"]["cac_headroom_cop"], 0)

    def test_exact_tie_in_r_star_is_b_not_a(self):
        row = classify_one(make_row(
            base=scenario(r_star_bps=5000, refusal_bps=5000)))
        self.assertEqual(row["classification"], "B")
        self.assertIn("base-refusal-headroom-zero", row["reasons"])
        self.assertEqual(
            row["triples"]["base"]["refusal_headroom_bps"], 0)

    def test_sign_change_between_scenarios_is_b(self):
        row = classify_one(make_row(
            favorable=scenario(E_CM_ship_cop=9000),
            conservative=scenario(E_CM_ship_cop=-9000)))
        self.assertEqual(row["classification"], "B")

    def test_not_computed_scenario_is_c_even_with_numbers(self):
        for name in ("conservative", "base", "favorable"):
            with self.subTest(name=name):
                row = classify_one(make_row(**{
                    name: scenario(status="insufficient_cost_data")}))
                self.assertEqual(row["classification"], "C")
                self.assertEqual(row["category"], "pending_data")
                self.assertIn(f"scenario-not-computed:{name}", row["reasons"])

    def test_none_value_in_any_scenario_is_c(self):
        row = classify_one(make_row(favorable=scenario(E_CM_ship_cop=None)))
        self.assertEqual(row["classification"], "C")

    def test_missing_codes_is_c_even_with_strong_numbers(self):
        row = classify_one(make_row(missing_codes=["supplier-cost"]))
        self.assertEqual(row["classification"], "C")
        self.assertEqual(row["category"], "pending_data")
        self.assertIn("missing-codes-present", row["reasons"])
        self.assertIn("conservative-contribution-positive", row["reasons"])

    def test_zero_contribution_in_all_three_is_d(self):
        zero = scenario(E_CM_ship_cop=0, CAC_max_cop=0, r_star_bps=0)
        row = classify_one(make_row(
            conservative=dict(zero), base=dict(zero), favorable=dict(zero)))
        self.assertEqual(row["classification"], "D")
        self.assertEqual(row["category"], "economic_discard")
        self.assertIn("conservative-contribution-zero", row["reasons"])
        self.assertIn("base-contribution-zero", row["reasons"])

    def test_zero_in_conservative_and_base_only_is_b_not_d(self):
        row = classify_one(make_row(
            conservative=scenario(E_CM_ship_cop=0),
            base=scenario(E_CM_ship_cop=0),
            favorable=scenario(E_CM_ship_cop=1000)))
        self.assertEqual(row["classification"], "B")

    def test_negative_contribution_in_all_three_is_b_not_d(self):
        negative = scenario(E_CM_ship_cop=-1000)
        row = classify_one(make_row(
            conservative=dict(negative), base=dict(negative),
            favorable=dict(negative)))
        self.assertEqual(row["classification"], "B")
        self.assertEqual(row["category"], "border_review")
        self.assertIn("conservative-contribution-negative", row["reasons"])
        self.assertIn("base-contribution-negative", row["reasons"])

    def test_missing_codes_take_precedence_over_d(self):
        zero = scenario(E_CM_ship_cop=0)
        row = classify_one(make_row(
            missing_codes=["missing-cost"],
            conservative=dict(zero), base=dict(zero), favorable=dict(zero)))
        self.assertEqual(row["classification"], "C")

    def test_none_values_are_unknown_never_negative(self):
        row = classify_one(make_row(conservative=scenario(
            E_CM_ship_cop=None, CAC_max_cop=None, r_star_bps=None)))
        self.assertEqual(row["classification"], "C")
        self.assertIn("conservative-contribution-unknown", row["reasons"])
        self.assertIn("conservative-cac-headroom-unknown", row["reasons"])
        self.assertIn("conservative-refusal-headroom-unknown", row["reasons"])
        self.assertFalse(any(
            reason.startswith("conservative-") and reason.endswith("negative")
            for reason in row["reasons"]))
        self.assertNotIn(
            "conservative-cac-max-nonpositive", row["reasons"])
        self.assertNotIn("conservative-r-star-negative", row["reasons"])
        triple = row["triples"]["conservative"]
        self.assertIsNone(triple["cac_headroom_cop"])
        self.assertIsNone(triple["refusal_headroom_bps"])
        self.assertFalse(triple["cac_max_nonpositive"])
        self.assertFalse(triple["r_star_negative"])

    def test_flags_nonpositive_and_negative_rate(self):
        row = classify_one(make_row(
            conservative=scenario(CAC_max_cop=0, planned_cac_cop=0),
            base=scenario(r_star_bps=-100, refusal_bps=0)))
        self.assertEqual(row["classification"], "B")
        self.assertTrue(row["triples"]["conservative"]["cac_max_nonpositive"])
        self.assertTrue(row["triples"]["base"]["r_star_negative"])
        self.assertIn("conservative-cac-max-nonpositive", row["reasons"])
        self.assertIn("base-r-star-negative", row["reasons"])
        self.assertFalse(row["triples"]["base"]["cac_max_nonpositive"])
        self.assertFalse(row["triples"]["conservative"]["r_star_negative"])

    def test_triples_shape_and_headrooms(self):
        row = classify_one(make_row(
            conservative=scenario(
                E_CM_ship_cop=2000, CAC_max_cop=7000, r_star_bps=9000,
                refusal_bps=5000, planned_cac_cop=1000),
            favorable=scenario(
                E_CM_ship_cop=3000, CAC_max_cop=8000, r_star_bps=9500)))
        detailed_keys = {
            "E_CM_ship_cop", "CAC_max_cop", "r_star_bps", "refusal_bps",
            "planned_cac_cop", "cac_headroom_cop", "refusal_headroom_bps",
            "cac_max_nonpositive", "r_star_negative"}
        self.assertEqual(set(row["triples"]["conservative"]), detailed_keys)
        self.assertEqual(set(row["triples"]["base"]), detailed_keys)
        self.assertEqual(
            set(row["triples"]["favorable"]),
            {"E_CM_ship_cop", "CAC_max_cop", "r_star_bps"})
        self.assertEqual(
            row["triples"]["conservative"]["cac_headroom_cop"], 6000)
        self.assertEqual(
            row["triples"]["conservative"]["refusal_headroom_bps"], 4000)
        self.assertEqual(
            row["triples"]["favorable"],
            {"E_CM_ship_cop": 3000, "CAC_max_cop": 8000, "r_star_bps": 9500})
        self.assertEqual(row["reasons"], sorted(set(row["reasons"])))
        self.assertEqual(
            set(row),
            {"identity", "pareto_layer", "classification", "category",
             "reasons", "triples"})

    def test_deterministic_order_counts_and_by_layer(self):
        row_a = make_row(number=1, layer=1)
        row_b = make_row(
            number=2, layer=1,
            conservative=scenario(E_CM_ship_cop=-1))
        row_c = make_row(number=3, layer=2, missing_codes=["x"])
        zero = scenario(E_CM_ship_cop=0)
        row_d = make_row(
            number=4, layer=2, conservative=dict(zero), base=dict(zero),
            favorable=dict(zero))
        rows = [row_d, row_c, row_b, row_a]
        result = classify(rows)
        self.assertEqual(
            [item["identity"] for item in result["rows"]],
            [f"{number:064x}" for number in (1, 2, 3, 4)])
        self.assertEqual(
            [item["classification"] for item in result["rows"]],
            ["A", "B", "C", "D"])
        self.assertEqual(result["counts"], {"A": 1, "B": 1, "C": 1, "D": 1})
        self.assertEqual(result["by_layer"], {
            1: {"A": 1, "B": 1, "C": 0, "D": 0},
            2: {"A": 0, "B": 0, "C": 1, "D": 1},
        })
        self.assertIs(result["commercial_authorized"], False)
        self.assertEqual(classify(rows), result)
        self.assertEqual(
            [item["identity"] for item in rows],
            [f"{number:064x}" for number in (4, 3, 2, 1)])

    def test_bool_is_not_an_int(self):
        variants = [
            make_row(layer=True),
            make_row(conservative=scenario(E_CM_ship_cop=True)),
            make_row(base=scenario(CAC_max_cop=False)),
            make_row(conservative=scenario(r_star_bps=True)),
            make_row(base=scenario(refusal_bps=False)),
            make_row(favorable=scenario(planned_cac_cop=True)),
        ]
        for variant in variants:
            with self.subTest(variant=variant):
                with self.assertRaises(ValueError):
                    classify([variant])

    def test_duplicate_identity_rejected(self):
        with self.assertRaises(ValueError):
            classify([make_row(number=7), make_row(number=7, layer=2)])

    def test_layer_zero_rejected(self):
        with self.assertRaises(ValueError):
            classify([make_row(layer=0)])
        with self.assertRaises(ValueError):
            classify([make_row(layer=-3)])

    def test_more_than_10000_rows_rejected(self):
        rows = [make_row(number=index) for index in range(10001)]
        with self.assertRaises(ValueError):
            classify(rows)

    def test_exactly_10000_rows_accepted(self):
        rows = [make_row(number=index) for index in range(10000)]
        result = classify(rows)
        self.assertEqual(result["counts"]["A"], 10000)
        self.assertIs(result["commercial_authorized"], False)

    def test_invalid_identity_rejected(self):
        for identity in ("a" * 63, "a" * 65, "g" * 64, "A" * 64, "", 1, None):
            row = make_row()
            row["identity"] = identity
            with self.subTest(identity=identity):
                with self.assertRaises(ValueError):
                    classify([row])

    def test_exact_key_sets_enforced(self):
        extra = make_row()
        extra["unexpected"] = 1
        missing = make_row()
        del missing["pareto_layer"]
        bad_scenarios = make_row()
        del bad_scenarios["scenarios"]["base"]
        bad_scenario = make_row()
        bad_scenario["scenarios"]["base"]["extra"] = 1
        missing_scenario_field = make_row()
        del missing_scenario_field["scenarios"]["base"]["planned_cac_cop"]
        for variant in (extra, missing, bad_scenarios, bad_scenario,
                        missing_scenario_field):
            with self.subTest(variant=variant):
                with self.assertRaises(ValueError):
                    classify([variant])

    def test_invalid_missing_codes_rejected(self):
        variants = [
            ["dup", "dup"],
            [""],
            ["x" * 65],
            [1],
            "not-a-list",
            [f"code-{index}" for index in range(21)],
        ]
        for missing_codes in variants:
            with self.subTest(missing_codes=missing_codes):
                with self.assertRaises(ValueError):
                    classify([make_row(missing_codes=missing_codes)])

    def test_invalid_status_and_bounds_rejected(self):
        variants = [
            scenario(status="pending"),
            scenario(E_CM_ship_cop=10**13 + 1),
            scenario(E_CM_ship_cop=-10**13 - 1),
            scenario(CAC_max_cop=10**13 + 1),
            scenario(r_star_bps=10**6 + 1),
            scenario(r_star_bps=-10**6 - 1),
            scenario(refusal_bps=10001),
            scenario(refusal_bps=-1),
            scenario(planned_cac_cop=-1),
            scenario(planned_cac_cop=10**13 + 1),
            scenario(E_CM_ship_cop=1.0),
            scenario(refusal_bps=None),
        ]
        for variant in variants:
            with self.subTest(variant=variant):
                with self.assertRaises(ValueError):
                    classify([make_row(base=variant)])

    def test_boundary_values_accepted(self):
        strong_boundary = scenario(
            E_CM_ship_cop=10**13, CAC_max_cop=10**13, r_star_bps=10**6,
            refusal_bps=10000, planned_cac_cop=0)
        row = classify_one(make_row(
            conservative=dict(strong_boundary),
            base=scenario(
                E_CM_ship_cop=1, CAC_max_cop=1, r_star_bps=1,
                refusal_bps=0, planned_cac_cop=0)))
        self.assertEqual(row["classification"], "A")
        negative_boundary = classify_one(make_row(base=scenario(
            E_CM_ship_cop=-10**13, CAC_max_cop=-10**13, r_star_bps=-10**6)))
        self.assertEqual(negative_boundary["classification"], "B")
        self.assertTrue(
            negative_boundary["triples"]["base"]["cac_max_nonpositive"])
        self.assertTrue(
            negative_boundary["triples"]["base"]["r_star_negative"])

    def test_rows_must_be_a_list(self):
        for value in (None, {}, "rows", 1, (make_row(),)):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    classify(value)


if __name__ == "__main__":
    unittest.main()
