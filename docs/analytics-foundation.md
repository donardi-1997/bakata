# BAA-01 — Bakatá Advanced Analytics

## Architecture
Provider-neutral PHP 8.3 contracts inside Bakatá Core. This milestone is inert: no browser JavaScript, external requests, database writes, tracking identifiers stored in browsers, analytics SDK, public ingestion endpoint or order changes. Loading the classes does not enable tracking.

The contract covers 15 normalized events: page_view, view_item_list, view_item, search, add_to_cart, remove_from_cart, begin_checkout, add_shipping_info, whatsapp_click, order_placed, purchase, refund, order_confirmed, order_delivered and order_rejected. Storefront and authoritative commerce events have separate sources. Source enum is not authentication; later adapters must enforce trust boundaries.

## Privacy and integrity
- Exact attribute allowlist per event, typed integer counts and amounts (COP minor units: 100 minor units = 1 COP), bounded fields, opaque random 128-bit hex references. No raw URLs, referrers, search strings, names, email, telephone, address, order numbers or payment data.
- Trusted components must generate opaque event and transaction references. Validation cannot prove that a reference does not encode personal data.
- Fingerprint is deterministic for unchanged event ID, timestamp and attributes. It is a building block, not durable deduplication. Persist stable event IDs and atomically enforce uniqueness before exporting; reject conflicting retries.
- Preview is disabled, excluded and consent unknown by default; only explicit synthetic opt-in yields a simulated fingerprint. No consent is persisted or collected.
- Later implement purpose-specific analytics/advertising consent, revocation and administrator/test exclusions. Account, order-received and payment pages must not be recorded by replay tools; checkout excluded from replay. Review URL capture and vendor masking before activation. Never expose identifiers or sensitive query strings in tags.
- Order placement is separate from purchase (verified payment or collection under the approved accounting mapping). Delivery is separate from collection. Do not count an uncollected COD order as collected revenue. Refunds and repeated fulfillment transitions require stable distinct event IDs and reconciliation against WooCommerce/Dropi.
- Internal normalized events are not directly valid GA4 payloads. Map items, currency, value and transaction IDs in later provider adapters; configure GA4/Meta conversion definitions intentionally.

## Aviso de consentimiento

Tarjeta fija abajo (celular) o abajo a la derecha (≥ 768 px; a la izquierda tapaba el texto y los botones del hero), nunca pantalla completa. Marcado en `Runtime::render()`; estilos en `assets/css/consent-notice.css` (cabecera) y comportamiento en `assets/js/consent-notice.js` (pie), encolados por `Runtime::assets()`. Sin JavaScript el aviso queda oculto (`hidden`) y no se mide nada, que es el valor por defecto.

Texto (dueña): «¿Nos ayudas a mejorar Bakatá?» · «Somos una tienda colombiana que está empezando. Si aceptas, podemos medir cómo se usa la tienda para saber qué te sirve y qué mejorar. Si prefieres que no, la tienda funciona igual.» · botones «Sí, acepto» y «No, gracias» (misma clase, tamaño, peso y nivel; nombres accesibles «Sí, acepto. Aceptar la medición…» / «No, gracias. Rechazar la medición…») · «Elegir qué compartir» (opción discreta) · «Cómo cuidamos tus datos» (enlace a `get_privacy_policy_url()`; si no hay página, no se muestra enlace) · después de elegir, «Preferencias de privacidad» en el pie del tema.

No cambia: cookie `bakata_consent` (JSON con `analytics`, `advertising`, `clarity`, `path=/`, 1 año, `SameSite=Lax`), `data-config`, `data-bakata-consent` (`all`, `none`, `configure`, `save`), `data-bakata-choice` y la recarga tras elegir. Nada viene premarcado.

Que no estorbe: al abrirse, `html.bakata-consent-open` reserva al final de la página la altura de la tarjeta (`--bakata-consent-h`, `padding-bottom` y `scroll-padding-bottom`), así que nada de arriba se mueve; el botón fijo «Proceder al pago» del carrito de WooCommerce en pantallas pequeñas se sube sobre la tarjeta. Escape cierra solo lo que la visitante abrió (las opciones, o el aviso reabierto) y nunca elige; no hay trampa de foco y el aviso queda después del contenido en el orden de tabulación. Movimiento reducido: sin animación.

Pruebas: `php scripts/test-analytics-consent-notice.php`, `python -m unittest scripts/test_bci_consent_notice.py` y la prueba de navegador `qa/consent-notice.mjs` en un sandbox local (modos `shots`, `check`, `keyboard`, `cookies`, `axe`, `hero`; ver el encabezado del archivo).

## Roadmap
| Block | Scope |
|---|---|
| BAA-01 | Event contracts, offline preview, fixtures |
| BAA-02 | Consent, privacy, exclusion and revocation |
| BAA-03 | GA4 and GTM adapters with opt-in activation |
| BAA-04 | Clarity restricted to permitted pages |
| BAA-05 | Meta Pixel and CAPI with cross-channel deduplication |
| BAA-06 | WooCommerce HPOS events and verified conversion reconciliation |
| BAA-07 | Campaign attribution and sanitized UTM dimensions |
| BAA-08 | Scheduled analytics API retrieval, no manual JSON imports |
| BAA-09 | Internal funnel and behavior dashboards |
| BAA-10 | Automated commercial recommendations with evidence |
| BAA-11 | Security, browser QA, consent verification and activation gates |

Offline test: `php scripts/test-analytics-foundation.php`. No credentials, AWS or production deployment required. Real analytics activation requires provider configuration, privacy review, validated consent and explicit authorization.
