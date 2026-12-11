from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, Inexact, ROUND_DOWN, ROUND_UP, localcontext
import unittest

from intelligence.models import Observation
from intelligence.scoring import (WEIGHTS, REVIEW_CRITERIA, RUBRIC_VERSION, UnitEconomics,
                                  CriterionReview, ScreeningStatus, evaluate, rank_review_ready)


class ScoringTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 1, 2, tzinfo=timezone.utc)
        self.row = Observation("fixture-a", "001", "Fixture", "https://a.invalid/item",
                               self.now-timedelta(hours=1), "COP", 2500000)
        self.econ = UnitEconomics(self.row.key, "cost-review", self.now, "COP",
                                  5700000, 2500000, 1200000, 100000, 200000, 0, 400)
        self.reviews = tuple(CriterionReview(self.row.key, name, 75, "evidence-"+name,
                                            self.now, "Synthetic review at rubric level 75")
                             for name in REVIEW_CRITERIA)

    def score(self, economics=None, reviews=None, row=None, **kwargs):
        opts = dict(as_of=self.now, max_age=timedelta(days=1))
        opts.update(kwargs)
        return evaluate(row or self.row, economics if economics is not None else self.econ,
                        self.reviews if reviews is None else reviews, **opts)

    def test_weights_and_exact_contribution(self):
        self.assertEqual(sum(WEIGHTS.values()), 100)
        self.assertEqual(self.econ.contribution_minor, 1472000)
        result = self.score()
        self.assertEqual(result.total, Decimal("77.77"))
        self.assertEqual(result.status, ScreeningStatus.REVIEW_READY)
        self.assertEqual(result.coverage_pct,100)
        self.assertEqual(result.rubric_version,RUBRIC_VERSION)
        self.assertEqual(len(result.components),7)

    def test_loaded_margin_includes_advertising(self):
        self.assertEqual(self.econ.loaded_contribution_minor(0), 1472000)
        self.assertEqual(self.econ.loaded_contribution_minor(500000), 972000)
        self.assertEqual(self.econ.loaded_margin_pct(500000),
                         Decimal("17.05263157894736842105263158"))
        for bad in (-1, True, 10**30):
            with self.assertRaises(ValueError):
                self.econ.loaded_contribution_minor(bad)
        self.assertIsNone(replace(self.econ, shipping_minor=None).loaded_contribution_minor(1))

    def test_missing_evidence_is_not_zero(self):
        result = self.score(reviews=self.reviews[:-1])
        self.assertEqual(result.coverage_pct,95)
        self.assertIsNone(result.total)
        self.assertEqual(result.status,ScreeningStatus.INCOMPLETE)
        self.assertIsNone(result.components[-1].score)
        self.assertIsNone(result.components[-1].points)

    def test_missing_cost_and_explicit_zero(self):
        result = self.score(economics=replace(self.econ, shipping_minor=None))
        self.assertEqual(result.coverage_pct,75)
        self.assertIsNone(result.total)
        self.assertIsNone(result.contribution_minor)
        self.assertEqual(result.components[0].reason,"unknown-costs")
        self.assertIsNotNone(self.score(economics=replace(self.econ,shipping_minor=0)).total)
        self.assertIsNone(evaluate(self.row,None,self.reviews,as_of=self.now,max_age=timedelta(days=1)).total)

    def test_nonpositive_contribution_blocks_even_complete(self):
        result = self.score(economics=replace(self.econ,sale_price_minor=1000000))
        self.assertEqual(result.status,ScreeningStatus.BLOCKED)
        self.assertIn("nonpositive-contribution",result.blockers)
        self.assertEqual(result.components[0].score,0)
        self.assertEqual(rank_review_ready((result,)),())

    def test_critical_reviews_block(self):
        for name in ("supplier_reliability","return_risk"):
            reviews=tuple(replace(r,score=0) if r.criterion==name else r for r in self.reviews)
            result=self.score(reviews=reviews)
            self.assertEqual(result.status,ScreeningStatus.BLOCKED)
            self.assertIn("critical-review:"+name,result.blockers)

    def test_stale_observation_and_review(self):
        result=self.score(as_of=self.now+timedelta(days=2))
        self.assertEqual(result.status,ScreeningStatus.BLOCKED)
        self.assertIsNone(result.total)
        self.assertIn("stale-observation",result.blockers)
        self.assertEqual(result.coverage_pct,0)

    def test_wrong_identity_currency_duplicate_and_future(self):
        with self.assertRaises(ValueError):
            self.score(economics=replace(self.econ,currency="USD"))
        with self.assertRaises(ValueError):
            self.score(reviews=(self.reviews[0],self.reviews[0]))
        with self.assertRaises(ValueError):
            self.score(reviews=(replace(self.reviews[0],observation_key=("x","y","z")),))
        with self.assertRaises(ValueError):
            self.score(reviews=(replace(self.reviews[0],reviewed_at=self.now+timedelta(seconds=1)),))
        with self.assertRaises(ValueError):
            self.score(reviews=(replace(self.reviews[0],reviewed_at=self.row.observed_at-timedelta(seconds=1)),))

    def test_validation_and_no_manual_profitability(self):
        for changes in ({"score":True},{"score":51},{"criterion":"profitability"},
                        {"rubric_version":"other"},{"rationale":""}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                replace(self.reviews[0],**changes)
        for changes in ({"sale_price_minor":0},{"supplier_cost_minor":-1},
                        {"variable_deduction_bps":10001},{"shipping_minor":True}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                replace(self.econ,**changes)

    def test_cap_and_aggregate_rounding(self):
        econ=replace(self.econ,sale_price_minor=101,supplier_cost_minor=0,shipping_minor=0,
                     fixed_fee_minor=0,return_reserve_minor=0,other_cost_minor=0,
                     variable_deduction_bps=1)
        self.assertEqual(econ.contribution_minor,100)
        self.assertEqual(self.score(economics=econ).components[0].score,100)

    def test_deterministic_rank_excludes_incomplete(self):
        complete=self.score()
        row=replace(self.row,external_id="002")
        econ=replace(self.econ,observation_key=row.key)
        reviews=tuple(replace(r,observation_key=row.key,score=100) for r in self.reviews)
        higher=self.score(row=row,economics=econ,reviews=reviews)
        missing=replace(higher,observation_key=("fixture-a","003",row.key[2]),
                        status=ScreeningStatus.INCOMPLETE,total=None)
        self.assertEqual(rank_review_ready((complete,missing,higher)),(higher,complete))
        with self.assertRaises(ValueError):
            rank_review_ready((complete,complete))
        with self.assertRaises(ValueError):
            rank_review_ready((complete,replace(higher,as_of=self.now+timedelta(seconds=1))))
        with self.assertRaises(ValueError):
            rank_review_ready((complete,replace(higher,max_age=timedelta(days=2))))

    def test_decimal_context_isolation_and_limits(self):
        cases = (
            self.econ,
            replace(self.econ, sale_price_minor=3, supplier_cost_minor=2,
                    shipping_minor=0, fixed_fee_minor=0, return_reserve_minor=0,
                    other_cost_minor=0, variable_deduction_bps=0),
            replace(self.econ, sale_price_minor=1, supplier_cost_minor=10**12,
                    shipping_minor=10**12, fixed_fee_minor=10**12,
                    return_reserve_minor=10**12, other_cost_minor=10**12,
                    variable_deduction_bps=10000),
            replace(self.econ, sale_price_minor=10**12, supplier_cost_minor=0,
                    shipping_minor=0, fixed_fee_minor=0, return_reserve_minor=0,
                    other_cost_minor=0, variable_deduction_bps=0),
            replace(self.econ, shipping_minor=None),
        )
        baseline = [(econ.margin_pct, self.score(economics=econ)) for econ in cases]
        for rounding in (ROUND_DOWN, ROUND_UP):
            with self.subTest(rounding=rounding), localcontext() as context:
                context.prec = 2
                context.rounding = rounding
                context.Emin = -2
                context.Emax = 2
                for signal in context.traps:
                    context.traps[signal] = True
                context.clear_flags()
                context.flags[Inexact] = True
                before = context.copy()
                self.assertEqual([(econ.margin_pct, self.score(economics=econ))
                                  for econ in cases], baseline)
                self.assertEqual(context.prec, before.prec)
                self.assertEqual(context.rounding, before.rounding)
                self.assertEqual((context.Emin, context.Emax), (before.Emin, before.Emax))
                self.assertEqual(context.traps, before.traps)
                self.assertEqual(context.flags, before.flags)

    def test_ranking_does_not_round_or_trap_on_negation(self):
        result = self.score()
        lower = replace(result, observation_key=("a", "001", "x"), total=Decimal("77.71"))
        higher = replace(result, observation_key=("z", "002", "x"), total=Decimal("77.79"))
        with localcontext() as context:
            context.prec = 2
            context.traps[Inexact] = True
            self.assertEqual(rank_review_ready((lower, higher)), (higher, lower))

    def test_half_up_and_profitability_thresholds_ignore_caller_context(self):
        def economics(sale, contribution):
            return replace(self.econ, sale_price_minor=sale,
                           supplier_cost_minor=sale - contribution, shipping_minor=0,
                           fixed_fee_minor=0, return_reserve_minor=0, other_cost_minor=0,
                           variable_deduction_bps=0)

        # The six manual criteria contribute 56.25 points. At a sale price
        # of 500000, contributions 29, 30 and 31 yield profitability points
        # immediately below, exactly at, and immediately above 0.005.
        totals = ((29, "56.25"), (30, "56.26"), (31, "56.26"))
        # At a price of 1000, each unit is 0.1 percentage points of margin.
        boundaries = ((-1, "0", ScreeningStatus.BLOCKED),
                      (0, "0", ScreeningStatus.BLOCKED),
                      (1, "0.3333333333333333333333333333", ScreeningStatus.REVIEW_READY),
                      (299, "99.66666666666666666666666667", ScreeningStatus.REVIEW_READY),
                      (300, "100", ScreeningStatus.REVIEW_READY),
                      (301, "100", ScreeningStatus.REVIEW_READY))
        for rounding in (ROUND_DOWN, ROUND_UP):
            with self.subTest(rounding=rounding), localcontext() as context:
                context.prec = 2
                context.rounding = rounding
                for signal in context.traps:
                    context.traps[signal] = True
                for contribution, expected in totals:
                    with self.subTest(contribution=contribution):
                        self.assertEqual(self.score(economics=economics(500000, contribution)).total,
                                         Decimal(expected))
                for contribution, expected, status in boundaries:
                    with self.subTest(contribution=contribution):
                        result = self.score(economics=economics(1000, contribution))
                        self.assertEqual(result.status, status)
                        self.assertEqual(result.components[0].score, Decimal(expected))
