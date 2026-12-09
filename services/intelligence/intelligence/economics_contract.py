"""Shared field names for explicit, reviewed unit-economics inputs."""

COST_FIELDS = (
    "supplier_cost_minor", "shipping_minor", "fixed_fee_minor",
    "return_reserve_minor", "other_cost_minor", "variable_deduction_bps",
)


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
