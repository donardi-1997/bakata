#!/usr/bin/env python3
"""Sale price of a dropshipping product from its supplier cost. Output in Spanish, for the owner.

    python precio.py 29499
    python precio.py 29499 --returns 25 --ads 15000 --check-cod 93900 --check-prepaid 80900

Delivered orders pay for everything: their own product and shipping, the shipping of the returned ones and the
advertising of all. A returned product goes back to the supplier, so its cost is not lost.
"""
import argparse
import math


def cop(value):
    return ("-" if value < 0 else "") + "$" + f"{abs(round(value)):,}".replace(",", ".")


def nice(value):
    """Next price ending in 900."""
    return math.ceil((value - 900) / 1000) * 1000 + 900


class Model:
    def __init__(self, cost, shipping=20000, returns=30, return_cost=None, ads=20000, profit=20, platform=0,
                 mp_rate=3.29, mp_fixed=800, vat=19):
        if not (cost > 0 and min(shipping, ads, platform, return_cost or 0) >= 0 and 0 <= returns < 100 and 0 <= profit < 100):
            raise ValueError("revisar los datos: costo mayor que cero y porcentajes entre 0 y 99")
        self.cost, self.shipping, self.ads, self.profit = cost, shipping + platform, ads, profit / 100
        self.lost = returns / 100
        self.return_cost = shipping if return_cost is None else return_cost
        self.rate, self.fixed = mp_rate / 100 * (1 + vat / 100), mp_fixed * (1 + vat / 100)
        if self.profit + self.rate >= 1:
            raise ValueError("la ganancia y la comision suman 100 % o mas")

    def cod_cost(self):
        """Cost per delivered order: itself, its share of the returned ones and of the advertising."""
        kept = 1 - self.lost
        return {"producto": self.cost, "envio": self.shipping, "devoluciones": self.lost / kept * self.return_cost,
                "pauta": self.ads / kept}

    def prepaid_cost(self, price):
        return {"producto": self.cost, "envio": self.shipping, "pauta": self.ads,
                "comision": self.rate * price + self.fixed}

    def cod_price(self):
        return nice(sum(self.cod_cost().values()) / (1 - self.profit))

    def prepaid_price(self):
        return nice((self.cost + self.shipping + self.ads + self.fixed) / (1 - self.profit - self.rate))

    def gain(self, price, cod):
        left = price - sum((self.cod_cost() if cod else self.prepaid_cost(price)).values())
        return left, left / price * 100


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("cost", type=float, help="supplier cost in COP, without dots")
    p.add_argument("--shipping", type=float, default=20000, help="shipping of a delivered order (20000)")
    p.add_argument("--returns", type=float, default=30, help="percent of orders not delivered (30)")
    p.add_argument("--return-cost", type=float, help="paid for each returned order (same as shipping)")
    p.add_argument("--ads", type=float, default=20000, help="advertising per order received (20000)")
    p.add_argument("--platform", type=float, default=0, help="Dropi fee per delivered order, if any (0)")
    p.add_argument("--profit", type=float, default=20, help="percent of the sale price (20)")
    p.add_argument("--check-cod", type=float, help="what a given cash-on-delivery price leaves")
    p.add_argument("--check-prepaid", type=float, help="what a given prepaid price leaves")
    a = p.parse_args()
    if any(price is not None and price <= 0 for price in (a.check_cod, a.check_prepaid)):
        p.error("el precio a revisar tiene que ser mayor que cero")
    data = dict(cost=a.cost, shipping=a.shipping, return_cost=a.return_cost, ads=a.ads, profit=a.profit, platform=a.platform)
    try:
        m = Model(returns=a.returns, **data)
    except ValueError as error:
        p.error(str(error))
    cod, pre = m.cod_price(), m.prepaid_price()
    print(f"Costo {cop(a.cost)} | envio {cop(a.shipping)} | devoluciones {a.returns:g} % | pauta {cop(a.ads)} por pedido | ganancia {a.profit:g} %")
    print(f"\nPRECIO CONTRA ENTREGA  {cop(cod)}\nPRECIO ANTICIPADO      {cop(pre)}\n\nPor cada pedido entregado:")
    for name, price, parts, is_cod in (("contra entrega", cod, m.cod_cost(), True), ("anticipado", pre, m.prepaid_cost(pre), False)):
        left, percent = m.gain(price, is_cod)
        print(f"  {name}: " + " + ".join(f"{k} {cop(v)}" for k, v in parts.items()) + f" -> quedan {cop(left)} ({percent:.1f} %)")
    print("\nContra entrega segun devoluciones:")
    for returns in (20, 25, 30, 35):
        print(f"  {returns} %: {cop(Model(returns=returns, **data).cod_price())}")
    for label, price, is_cod in (("contra entrega", a.check_cod, True), ("anticipado", a.check_prepaid, False)):
        if price is not None:
            left, percent = m.gain(price, is_cod)
            print(f"\nVender a {cop(price)} {label}: quedan {cop(left)} por pedido entregado ({percent:.1f} %)")


if __name__ == "__main__":
    main()
