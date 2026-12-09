"""Named COP cost components mapped onto the shared unit-economics engine.

Explicit names for contraentrega, payment commission, shipping, returns and
advertising; the arithmetic stays in :class:`scoring.UnitEconomics`. Unknown
supplier cost or shipping remains unknown, never zero.
"""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from .scoring import MAX_MINOR, UnitEconomics


def _amount(value, name, *, optional=False):
    if value is None and optional:
        return None
    if type(value) is not int or not 0 <= value <= MAX_MINOR:
        raise ValueError("Invalid " + name)
    return value


@dataclass(frozen=True, slots=True)
class CopCostModel:
    supplier_cost_minor: int | None = None
    shipping_minor: int | None = None
    cod_fee_minor: int = 0
    payment_fee_bps: int = 0
    fixed_fee_minor: int = 0
    return_reserve_minor: int = 0
    other_cost_minor: int = 0
    advertising_minor: int = 0

    def __post_init__(self):
        _amount(self.supplier_cost_minor, "supplier cost", optional=True)
        _amount(self.shipping_minor, "shipping", optional=True)
        for name in ("cod_fee_minor", "fixed_fee_minor", "return_reserve_minor",
                     "other_cost_minor", "advertising_minor"):
            _amount(getattr(self, name), name)
        if type(self.payment_fee_bps) is not int or not 0 <= self.payment_fee_bps <= 10000:
            raise ValueError("Invalid payment commission")

    def economics(self, sale_price_minor, *, key, evidence_ref, reviewed_at):
        """Unit economics with COD and fixed fees combined and commission as bps."""
        if type(sale_price_minor) is not int or not 0 < sale_price_minor <= MAX_MINOR:
            raise ValueError("Positive sale price required")
        if not isinstance(reviewed_at, datetime):
            raise ValueError("Reviewed timestamp required")
        return UnitEconomics(key, evidence_ref, reviewed_at, "COP", sale_price_minor,
                             self.supplier_cost_minor, self.shipping_minor,
                             self.cod_fee_minor+self.fixed_fee_minor,
                             self.return_reserve_minor, self.other_cost_minor,
                             self.payment_fee_bps)

    def loaded_contribution_minor(self, sale_price_minor, *, key, evidence_ref, reviewed_at):
        return self.economics(sale_price_minor, key=key, evidence_ref=evidence_ref,
                              reviewed_at=reviewed_at).loaded_contribution_minor(
                                  self.advertising_minor)

    def loaded_margin_pct(self, sale_price_minor, *, key, evidence_ref,
                          reviewed_at) -> Decimal | None:
        return self.economics(sale_price_minor, key=key, evidence_ref=evidence_ref,
                              reviewed_at=reviewed_at).loaded_margin_pct(
                                  self.advertising_minor)

    def as_policy_inputs(self, sale_price_minor):
        """Flat reviewed inputs for recommendation_policy; unknown stays unknown."""
        if type(sale_price_minor) is not int or not 0 < sale_price_minor <= MAX_MINOR:
            raise ValueError("Positive sale price required")
        return {"sale_price_minor": sale_price_minor,
                "supplier_cost_minor": self.supplier_cost_minor,
                "shipping_minor": self.shipping_minor,
                "fixed_fee_minor": self.cod_fee_minor+self.fixed_fee_minor,
                "return_reserve_minor": self.return_reserve_minor,
                "other_cost_minor": self.other_cost_minor,
                "variable_deduction_bps": self.payment_fee_bps,
                "ad_cost_minor": self.advertising_minor}
