"""Shared field names for explicit, reviewed unit-economics inputs."""
from decimal import Context, Decimal, ROUND_HALF_EVEN, localcontext

_CONTEXT = Context(prec=28, rounding=ROUND_HALF_EVEN)

COST_FIELDS = (
    "supplier_cost_minor", "shipping_minor", "fixed_fee_minor",
    "return_reserve_minor", "other_cost_minor", "variable_deduction_bps",
)


def scenario_metrics(economics, price):
    """Shared exact scenario values; callers choose their published formatting."""
    contribution = economics.contribution_minor
    if contribution is None:
        roas = None
    elif contribution > 0:
        with localcontext(_CONTEXT):
            roas = Decimal(price)/Decimal(contribution)
    else:
        roas = None
    return {"price_minor": price, "contribution_minor": contribution,
            "margin_pct": economics.margin_pct,
            "max_cpa_minor": max(contribution, 0) if contribution is not None else None,
            "breakeven_roas": roas}


def break_even_price(fixed_minor, variable_deduction_bps):
    """Lowest sale price whose contribution is non-negative.

    Exact for the shared engine's ``ceil(price * bps / 10000)`` rounding:
    an integer ``price - fixed`` that is at least ``price * bps / 10000`` is
    also at least its ceiling, and one unit less is strictly below it.
    Returns None when the variable deduction leaves no retained share.
    """
    if type(fixed_minor) is not int or fixed_minor < 0:
        raise ValueError("Invalid fixed cost")
    if type(variable_deduction_bps) is not int or not 0 <= variable_deduction_bps <= 10000:
        raise ValueError("Invalid variable deductions")
    retained = 10000 - variable_deduction_bps
    if retained == 0:
        return None
    return max(1, (fixed_minor*10000 + retained - 1)//retained)
