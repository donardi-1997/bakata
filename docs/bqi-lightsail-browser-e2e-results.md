# BQI Lightsail live browser acceptance — partial observations

**Target:** `https://qa.bakata.store` only.  
**Runtime candidate:** `6f4768d`; live browser inspection on 2026-12-03.  
**Status:** partial; this is not the Playwright suite result and is not a release approval.

## Verified live observations

| Case | Status | Evidence and limit |
|---|---|---|
| BQA-01 transport / isolation | **PASS (HTTP checks)** | Unauthenticated Node `fetch` with redirects disabled: `http://qa.bakata.store/` returned `301` to `https://qa.bakata.store/`; unauthenticated HTTPS GETs to `/`, `/shop/`, `/cart/`, `/checkout/`, `/my-account/`, `/wp-admin/`, `/wp-login.php`, `/wp-json/`, and `/wp-json/wc/store/v1/cart` each returned `401`. Node accepted the HTTPS certificate using default TLS verification. Authenticated browser homepage returned `200`, `X-Robots-Tag: noindex, nofollow, noarchive`, HTML `noindex, nofollow`, and the banner “QA — datos sintéticos, sin pagos ni pedidos reales.” |
| BQA-02 responsive / keyboard | **PASS (Browser home-only), Playwright suite pending** | Browser emulation requested 320/375/768/1024/1440 px; measured `innerWidth` was 320/376/768/1024/1441 respectively (1 px drift at 375 and 1440 in this Browser tool). Home measured horizontal overflow `0` at every sample; mobile menu was visible at 320/375/768 and opened/closed with Enter. Header search/actions remained visible. Sixteen successive desktop Tab presses reached skip link, logo, Spanish primary navigation, search, account/cart links, product cards and add buttons; `:focus-visible` was true at each sampled stop. Playwright will repeat exact viewport checks and cover shop/product/cart/checkout. |
| BQA-03 catalog / search | **PASS (read-only interactions), category data absent** | `/shop/` returned `200` with three products. Store API GET `products?search=QA-SYN-` returned only `QA-SYN-001..003` (IDs 10–12), all COP and in stock. Search `[QA]` returned all three; an unmatched search showed “No products were found matching your selection.” Price filter `70000–80000 COP` returned only the $79,900 Bottle; `500000–600000 COP` showed the empty-results message. No product-category links exist; home showed “Todavía no hay categorías disponibles” and an empty featured-products section. |
| BQA-04 product detail | **PASS (read-only data)** | Product pages for `QA-SYN-001`, `QA-SYN-002`, `QA-SYN-003` returned `200`; displayed prices were COP $59,900 / $79,900 / $99,900, each reported “10 in stock.” Store API confirmed `currency_code=COP`, stock true and zero assigned product images for each. The storefront uses WooCommerce’s `woocommerce-placeholder.webp` (`alt="Awaiting product image"`); all three are `Uncategorized`. These are content-quality findings, not a payment or stock failure. |
| BQA-05 cart writes | **BLOCKED / not attempted in Browser** | Authenticated Browser GET of Store API cart returned `200`, currency `COP`, and one pre-existing synthetic `QA-SYN-002` item, quantity 1. This was the operator browser’s existing session, not a fresh Playwright context; it was left unchanged. No add/update/remove/reload/duplicate action was performed manually, so no live `403` has yet been established. |
| BQA-06 checkout | **PARTIAL / payment blocked** | Checkout GET returned `200`, guest checkout text, Colombia selected, and required email, first name, last name, address, city and department fields. It displayed “There are no payment methods available.” No checkout form was submitted. |
| BQA-07 customer account | **PARTIAL / actions blocked** | Account and lost-password GETs returned `200` and showed login/reset forms. No login, user creation, password reset or email was submitted. |
| BQA-08 WordPress admin / Intelligence | **BLOCKED** | GET `/wp-admin/` redirected to the WordPress login page. The available Browser session only proved the HTTP Basic Auth storefront gate; no operator-provided WordPress QA admin session was used. Intelligence was not accessed and no options were changed. |
| BQA-09 accessibility / runtime | **PARTIAL** | Browser console error capture after a homepage reload returned zero entries. The desktop overflow result was 0. Axe and the required viewport/performance measurements remain pending the Playwright run. A read-only Browser network capture contained 88 entries, 41 response records and 47 entries without response records; it showed no HTTP status ≥400, but this incomplete capture is inconclusive for asset failures and is not treated as a pass. |
| BQA-10 consolidated release decision | **BLOCKED** | Final BQA report depends on the Playwright run, cart status, viewport/axe evidence, and operator-only WordPress admin review. No deployment or runtime change is authorized by these results. |

The anonymous HTTP probe and Browser inspections were performed against the QA host only. No order, payment, email, account, admin option or cart mutation was submitted. Browser network diagnostics redact Authorization and cookie values; no HAR or trace was saved. The browser’s pre-existing cart was intentionally not modified.

## Playwright runner and private credential gate

`npm ci` and `npx playwright install chromium` completed under `qa/` on the local workstation. The locked Playwright version is `1.65.1`; Chromium was installed locally, not on Lightsail. `qa/cart-write-guard.test.mjs` passes offline. The live runner was **not** run because `BAKATA_QA_HTTP_PASSWORD` is not present in this execution environment. Do not send it in chat. The operator can run `.\qa\run-lightsail-smoke.ps1` in a local interactive PowerShell window and enter the password at the hidden prompt. It launches `node qa/lightsail-smoke.mjs`, clears its environment variables on exit, and prints only the sanitized report directory and summary.

The runner blocks cross-origin requests and all non-cart writes. Its cart allowlist covers only:

- native multipart add-to-cart for product IDs 10–12 with quantity exactly 1 and the corresponding synthetic product path;
- Store API `POST` add-item for IDs 10–12, quantity 1; update/remove only for an ephemeral cart key observed in that fresh test context and bounded quantities 1–3.

Checkout, orders, payment/provider APIs, admin/AJAX/cron/XML-RPC, unrelated products, cart-changing GETs, other methods, other sessions’ keys and foreign origins are denied by local routing and regression-tested offline. A server `403` on the specifically allowed Store API operation must remain a finding; it is not bypassed.

## P0–P3 findings and recommendations

- **P1 — Checkout cannot complete (expected until payment gate):** no payment methods are available. Keep checkout disabled. Before any sandbox test, the owner must approve a provider, product and test account. Existing `docs/payments-colombia.md` identifies Mercado Pago WooCommerce **8.11.0** as a candidate only: provider metadata says WooCommerce tested through 11.0.1, while this store runs 11.3.1. Its Checkout Pro sandbox notification behavior differs from Custom Checkout. Required isolated acceptance: authorized test credentials only, Checkout Blocks + HPOS compatibility, success/decline/pending/expiry/cancel, signed and duplicate/replayed webhook negatives, authenticated status query/reconciliation, full/partial refund semantics, fees/settlement reconciliation, and proof of zero live orders/charges. No token or provider was configured here.
- **P2 — Synthetic catalog presentation:** all three products have no assigned images and use the generic placeholder; all are `Uncategorized`, no categories are present and the home featured section is empty. Search and COP price filters did function. Decide whether placeholders/no categories are acceptable QA fixtures or whether synthetic local assets/categories should be prepared before visual sign-off.
- **P2 — Localization:** catalog, product detail, account and checkout controls contain English copy (e.g. “Shop”, “Add to cart”, “Place Order”) while the home/navigation and customer context are Spanish. Confirm the intended QA language and translate/reconfigure only through a separately reviewed change.
- **P1 — Store API cart guard (not yet reproduced):** only if the protected Playwright run records a `403` on the exact synthetic cart endpoint, propose a narrow QA-only exception: POST only to Store API cart `add-item`, `update-item`, and `remove-item`; require a valid same-session WooCommerce Store API nonce and same-origin request; allow only the three explicit synthetic products and that session’s cart keys; bound quantity; deny checkout/order/payment/provider/admin actions, all other products, missing/invalid nonce, foreign origin, and non-POST methods. Add positive and negative regression tests and review the MU-plugin patch separately. Do not disable the guard or add a broad `/wp-json/wc/*` exemption.

## Lightsail installer follow-up — separate SSM/deployment review

No runtime files were changed by this browser-test PR. Before a separately approved Lightsail correction/redeploy:

1. Verify ownership, mode and traversal/readability of the read-only bind mounts (`mu-plugins`, theme, Core) as the actual WordPress UID/GID 33; keep them read-only, avoid recursive or broad `chmod`, and adjust only the exact source paths if tests prove they are inaccessible.
2. Verify the generated/effective `wp-config.php` after bootstrap has `WP_DEBUG=false`, `WP_DEBUG_DISPLAY=false`, and `WP_DEBUG_LOG=false` (or an explicitly protected, non-public log policy if Security approves one). Add fail-closed installer assertions and an offline regression test; check that no public debug log is exposed.
3. Re-run installer validation and BQA Browser acceptance only after an operator-approved SSM change and an explicit QA redeploy. No AWS/SSM command is part of this PR.

## PR gates

PR #151 contains test/docs only. The remaining gates are the private Basic Auth password for the Playwright runner, optional operator-entered WordPress QA admin session for BQA-08, review of the reported product content/localization, owner authorization for any Mercado Pago sandbox account, and a separate SSM approval for mount/debug changes.
