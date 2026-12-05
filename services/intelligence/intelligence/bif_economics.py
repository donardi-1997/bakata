"""BIF-06A: synthetic, evidence-bound economic scenarios, not sale approval."""
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, localcontext
import re

from .bif_market import research, _digest
from .research_receipts import timestamp
from .scoring import MAX_MINOR, UnitEconomics, RUBRIC_VERSION

COST_FIELDS = ("supplier_cost_minor", "shipping_minor", "fixed_fee_minor",
               "return_reserve_minor", "other_cost_minor", "variable_deduction_bps")


@dataclass(frozen=True, slots=True)
class FixtureCosts:
    candidate_id: str
    market_digest: str
    evidence_ref: str
    as_of: int
    supplier_cost_minor: int | None = None
    shipping_minor: int | None = None
    fixed_fee_minor: int | None = None
    return_reserve_minor: int | None = None
    other_cost_minor: int | None = None
    variable_deduction_bps: int | None = None

    def __post_init__(self):
        if type(self.candidate_id) is not str or not re.fullmatch(
                r"synthetic:dropify:7:[1-9][0-9]{0,29}", self.candidate_id):
            raise ValueError("Synthetic candidate identity required")
        if type(self.market_digest) is not str or not re.fullmatch(
                r"[0-9a-f]{64}", self.market_digest):
            raise ValueError("Market report digest required")
        if type(self.evidence_ref) is not str or not re.fullmatch(
                r"fixture-[A-Za-z0-9_-]{1,96}", self.evidence_ref):
            raise ValueError("Synthetic cost evidence required")
        timestamp(self.as_of)
        for key in COST_FIELDS:
            value = getattr(self, key)
            cap = 9999 if key == "variable_deduction_bps" else MAX_MINOR
            if value is not None and (type(value) is not int or not 0 <= value <= cap):
                raise ValueError("Invalid cost: " + key)


def _scenario(row, costs, price, at):
    economics = UnitEconomics(
        ("bif-fixture", row["candidate_id"], row["page_sha256"]),
        costs.evidence_ref, at, "COP", price,
        *(getattr(costs, key) for key in COST_FIELDS))
    contribution = economics.contribution_minor
    with localcontext() as ctx:
        ctx.prec = 28
        from decimal import ROUND_HALF_EVEN
        ctx.rounding = ROUND_HALF_EVEN
        margin = str(economics.margin_pct.quantize(Decimal("0.01")))
        roas = (str((Decimal(price) / contribution).quantize(Decimal("0.01")))
                if contribution > 0 else None)
    return dict(price_minor=price, contribution_minor=contribution,
                margin_pct=margin, max_cpa_minor=max(0, contribution),
                breakeven_roas=roas)


def evaluate_page(filter_result, page, searches, costs=()):
    """Recompute BIF-05 from typed inputs; never trust an imported report.

    Every supplied cost is bound to this exact market digest and time. Unknown
    charges remain unknown, including fees, returns, tax/other and percentage
    deductions. Only synthetic scenario metrics are produced.
    """
    market = research(filter_result, page, searches)
    now = timestamp(market["as_of"])
    at = datetime.fromtimestamp(now, timezone.utc)
    if (type(costs) is not tuple or len(costs) > len(market["results"])
            or any(type(item) is not FixtureCosts for item in costs)):
        raise ValueError("Bounded synthetic cost tuple required")
    by_id = {item.candidate_id: item for item in costs}
    ids = {row["candidate_id"] for row in market["results"]}
    if len(by_id) != len(costs) or set(by_id) - ids:
        raise ValueError("Duplicate or out-of-scope costs")
    for item in costs:
        if item.market_digest != market["report_digest"] or item.as_of != now:
            raise ValueError("Costs belong to a different market snapshot")

    results = []
    for row in market["results"]:
        item = by_id.get(row["candidate_id"])
        missing = [key for key in COST_FIELDS
                   if item is None or getattr(item, key) is None]
        prices = row["exploratory_price_minor"]
        reasons = ["synthetic-evidence", "no-confirmed-equivalence",
                   "commercial-criteria-unreviewed"]
        scenarios = minimum = None
        if missing:
            reasons.append("unknown-costs")
        if prices is None:
            reasons.append("no-exploratory-prices")
        elif prices["max"] > MAX_MINOR:
            reasons.append("price-outside-economics-contract")
        if not missing:
            fixed = sum(getattr(item, key) for key in COST_FIELDS[:-1])
            retained = 10000 - item.variable_deduction_bps
            # ceil(fixed / retained share), exact for the shared engine's
            # ceil(variable charge) rounding; no unbounded search loop.
            candidate = max(1, (fixed * 10000 + retained - 1) // retained)
            if candidate <= MAX_MINOR:
                minimum = candidate
            else:
                reasons.append("break-even-outside-economics-contract")
            if prices is not None and prices["max"] <= MAX_MINOR:
                scenarios = {key: _scenario(row, item, prices[key], at)
                             for key in ("p25", "median", "p75")}
                if scenarios["median"]["contribution_minor"] <= 0:
                    reasons.append("nonpositive-median-contribution")
        results.append(dict(candidate_id=row["candidate_id"],
                            source_digest=row["source_digest"],
                            page_sha256=row["page_sha256"],
                            market_fixture_digest=row["fixture_digest"],
                            cost_digest=_digest(asdict(item)) if item else None,
                            missing_costs=missing, market_status=row["status"],
                            min_viable_price_minor=minimum,
                            scenarios=scenarios, blockers=reasons,
                            score=None, confidence="synthetic-only",
                            eligible_for_test=False, commercial_authorized=False))
    report = dict(schema="bakata-bif-economics-v1", mode="synthetic",
                  as_of=now, market_digest=market["report_digest"],
                  policy_digest=market["policy_digest"], rubric_version=RUBRIC_VERSION,
                  scope="candidate-page", coverage_verified=False,
                  commercial_authorized=False, provider_queries=0, results=results)
    return dict(report, report_digest=_digest(report))
