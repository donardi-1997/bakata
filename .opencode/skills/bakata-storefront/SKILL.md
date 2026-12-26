---
name: bakata-storefront
description: "Trigger: home, hero, theme, CSS, carousel, product page, shop, visual change, image, mobile layout. Change what customers see in the Bakatá theme and prove it in a browser."
---

# Bakatá storefront

## Activation Contract

Use for anything in `wp-content/themes/bakata`. Prices, stock, orders and permissions belong to Bakatá Core, not here.

## Hard Rules

- Do not claim what is not verified: popularity, stock, delivery times, health benefits or battery life.
- No supplier photos and no other company's brand. A published product must not use a picture of `uploads/bakata-dropi/`: visitors cannot see it. AI pictures are atmosphere, not proof of the product.
- Exactly one `h1` on the home. Text contrast 4.5:1, controls 44 × 44 px, everything reachable by keyboard.
- A control that does not apply is removed from the page, not hidden.
- Link only to products a visitor can open (`bakata_is_home_product`).
- Escape every output. Text for customers in Colombian Spanish.

## Decision Gates

| Change | Read |
| --- | --- |
| Hero slides, scenes or autoplay | `docs/homepage-hero.md` |
| Category and product strips | `docs/home-catalog.md` |
| Colors, type and components | `docs/design-system.md` |
| Browser checks | `docs/homepage-qa.md` |
| New hero picture | `scripts/prepare-home-hero-image.py` |

## Execution Steps

1. Preview in a sandbox with the store empty and with products: both are real states.
2. Extend `qa/homepage.mjs` for the rule you add, and see it fail first.
3. Look at screenshots at 320, 768, 1024 and 1440 px, with 200 % text and with reduced motion.
4. Read `docs/production.md`: what is deployed may still be closed to the public.

## Output Contract

Show the screenshots. Say which widths and states you checked, and whether customers can see it yet.

## References

- `docs/production.md`: what is open today.
- `docs/first-three-products.md`: verified facts of the three products.
