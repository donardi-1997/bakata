"""Unit economics from observed market prices and reviewed costs.

Nothing is computed from missing inputs: if supplier cost or shipping is
unknown the result says which input is missing. Amounts are COP minor units.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
from statistics import median

from .scoring import UnitEconomics


@dataclass(frozen=True)
class Costs:
    supplier_cost_minor: int | None = None
    shipping_minor: int | None = None
    fixed_fee_minor: int = 0
    return_reserve_minor: int = 0
    variable_fee_bps: int = 0

    def missing(self) -> list[str]:
        return [n for n in ("supplier_cost_minor", "shipping_minor") if getattr(self, n) is None]


def quantiles(prices: list[int]) -> dict | None:
    values = sorted(p for p in prices if isinstance(p, int) and p > 0)
    if not values:
        return None
    def q(fraction):
        index = (len(values) - 1) * fraction
        low, high = int(index), min(int(index) + 1, len(values) - 1)
        return int(round(values[low] + (values[high] - values[low]) * (index - low)))
    return {"n": len(values), "min": values[0], "p25": q(0.25), "median": int(round(median(values))),
            "p75": q(0.75), "max": values[-1]}


SCENARIO_KEY = ("market-scenario", "unbound", "unbound")


def unit_economics(price: int, costs: Costs, key=SCENARIO_KEY) -> UnitEconomics:
    """Delegate to the shared scoring engine so rounding matches Bakatá Core pricing."""
    return UnitEconomics(key, "market-price-scenario", datetime.now(timezone.utc), "COP", price,
                         costs.supplier_cost_minor, costs.shipping_minor, costs.fixed_fee_minor,
                         costs.return_reserve_minor, 0, costs.variable_fee_bps)


def scenario(price: int, costs: Costs, key=SCENARIO_KEY) -> dict:
    economics = unit_economics(price, costs, key)
    contribution = economics.contribution_minor
    return {"price_minor": price, "contribution_minor": contribution,
            "margin_pct": float(round(economics.margin_pct, 2)),
            "max_cpa_minor": max(contribution, 0),
            "breakeven_roas": round(price / contribution, 2) if contribution > 0 else None}


def min_viable_price(costs: Costs) -> int:
    """Lowest price whose shared-engine contribution is not negative (before advertising)."""
    fixed = costs.supplier_cost_minor + costs.shipping_minor + costs.fixed_fee_minor + costs.return_reserve_minor
    price = max(1, math.ceil(fixed / (1 - costs.variable_fee_bps / 10000)))
    while unit_economics(price, costs).contribution_minor < 0:
        price += 1
    while price > 1 and unit_economics(price - 1, costs).contribution_minor >= 0:
        price -= 1
    return price


def evaluate(market_prices: list[int], costs: Costs) -> dict:
    stats = quantiles(market_prices)
    out = {"market": stats, "missing_inputs": costs.missing(), "min_viable_price_minor": None,
           "competitive_price_minor": stats["median"] if stats else None, "scenarios": None}
    if costs.missing():
        return out
    if not 0 <= costs.variable_fee_bps < 10000:
        raise ValueError("Variable fees must be below 100%")
    out["min_viable_price_minor"] = min_viable_price(costs)
    if stats:
        out["scenarios"] = {k: scenario(stats[k], costs) for k in ("p25", "median", "p75")}
    return out


def saturation(listings: int, sellers: int, sources: int) -> str:
    """Qualitative competition level from matched public listings only."""
    if listings == 0:
        return "sin_evidencia"
    if listings >= 8 or sellers >= 5 or sources >= 3:
        return "alta"
    if listings >= 3 or sources >= 2:
        return "media"
    return "baja"
