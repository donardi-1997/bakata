---
name: bakata-pricing
description: "Trigger: calcular precio, cuánto cobrar, a cómo vender, margen, ganancia, costo del producto, pauta, devoluciones, price, margin. Turn the supplier cost of a product into its cash-on-delivery and prepaid prices."
---

# Bakatá pricing

## Activation Contract

Use when the owner gives a product cost and wants its sale price, or asks what a price leaves. The cost alone is enough.

## Hard Rules

- Delivered orders pay for the returned ones, for all the advertising and for the profit. Profit is a percent of the sale price, not of the cost.
- Owner's rule (2026-12-25): 30 % returned, $20.000 of advertising per order, 20 % profit. Change a value only when she gives another.
- Cash on delivery and prepaid have different prices: one pays for returns, the other the Mercado Pago fee.
- Shipping is an estimate until Dropi quotes the product. Say so every time.
- Never publish or change a price in the store without her approval.

## Decision Gates

| Situation | Action |
| --- | --- |
| Only the cost | Run it with the defaults |
| Real shipping, fee or returns known | `--shipping`, `--platform`, `--returns` |
| She already has a price in mind | `--check-cod` or `--check-prepaid` |
| The result is far above the market | Do not hide it: show what lowers it, first returns and advertising, or advise against the product |
| Returned packages cost more than the shipping | `--return-cost` |

## Execution Steps

1. `python .opencode/skills/bakata-pricing/assets/precio.py <cost>`, without dots in the number.
2. Compare with at least three current prices of the same product in Colombia (`bakata-product-research` skill).
3. Give her both prices, what is left per delivered order, and the price if returns go from 20 % to 35 %.
4. After the first 30 orders, repeat it with the real returns, shipping and advertising.

## Output Contract

Both prices, the profit in pesos, which numbers are estimates, how the price compares with the market, and what she has to decide.

## References

- `assets/precio.py`: the calculator; `--help` lists every value.
- `docs/first-three-products.md`: costs and earlier prices of the first products.
- `docs/bakata-shipping-first-sale.md`: source of the Mercado Pago fee.
