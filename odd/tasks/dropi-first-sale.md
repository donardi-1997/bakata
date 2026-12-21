# Dropi first sale: functional closure

Branch: `odd/ssm-exit-consolidation-20261219` (worktree `%TEMP%\opencode\bakata-ssm-consolidation`).
Test runner: `python -m unittest` / `php <script>`, offline; Linux suites in the CI runner.

## Specs

- **S1 - Import products with images, prices and availability.** User: «Importación de productos con imágenes, precios y disponibilidad.»
- **S2 - Update commercial information.** User: «Actualización de información comercial.»
- **S3 - WooCommerce checkout integration.** User: «Integración con el checkout de WooCommerce.»
- **S4 - Send orders to Dropi with duplicate prevention.** User: «Envío de pedidos a Dropi con prevención de duplicados.»
- **S5 - Order confirmation and status tracking.** User: «Confirmación y seguimiento del estado del pedido.»
- **S6 - Integral validation.** User: «Validación integral del flujo comercial.»
- **S7 - Full CI and deployment preparation.** User: «Full CI al finalizar el bloque y preparación del despliegue.»

## Tasks

- [~] T1 (S1): draft import media wiring plus a fetch budget inside the unit and PHP timeouts.
- [ ] T2 (S2): selected manual refresh of approved products.
- [ ] T3 (S3): one complete sandbox checkout validated with WooCommerce owning payment.
- [ ] T4 (S4): one outbound Dropi order operation with a durable claim and no blind retry.
- [ ] T5 (S5): bound Dropi id and a status lookup for the order.
- [ ] T6 (S6): integral validation of the commercial flow.
- [ ] T7 (S7): Full CI and deployment preparation.

## Log

- L1 (verbatim user request): «Inicia el cierre funcional de Dropi para conseguir la primera venta real de Bakatá. Recupera los diagnósticos y avances anteriores y prioriza: 1. Importación de productos con imágenes, precios y disponibilidad. 2. Actualización de información comercial. 3. Integración con el checkout de WooCommerce. 4. Envío de pedidos a Dropi con prevención de duplicados. 5. Confirmación y seguimiento del estado del pedido. 6. Validación integral del flujo comercial. 7. Full CI al finalizar el bloque y preparación del despliegue. Concentra el trabajo en Dropi hasta acreditar su funcionamiento comercial de extremo a extremo.»
- L2 (2026-12-21): Recovered the prior diagnostics: the T35 audit (not operational end to end; P0 fulfillment contained by design, P1 draft/media wiring, observed handoff, unattended refresh; P2 media failover fixed) and the T37 flow map (five requirements, ordered slices). First defect fixed: the media reader's fetch budget.
- L3 (2026-12-21, owner-authorized production run): the media worker is DEPLOYED and ACTIVE on production (`bakata-dropi-media.socket` active; socket `root:www-data 0660` at the WordPress volume path; reader at `/opt/bakata/dropi-media/media_reader.py` with the 10 s budget). Round trip proven from the container's PHP to the socket and back (reply `0` on the error path, unit started and exited cleanly). Checkout: BLOCKED for an anonymous HTTP checkout - the storefront is in PRELAUNCH mode (`bakata_prelaunch_admin_required`, HTTP 403) and NO payment gateway is available (Mercado Pago plugin 8.11.0 active but `woocommerce_mercadopago_settings` absent; COD/BACS absent). Validated what is possible in the container: a real WooCommerce order (40) was created for a hidden test product (39) with HPOS persistence (`wc_orders` row `wc-processing`, total 1000 COP, payment `cod`), stock reduced 5->4, then cancelled, force-deleted, the product deleted and the temporary COD option removed (restored to absent). To complete a first sale the owner must configure Mercado Pago credentials and open the storefront.
