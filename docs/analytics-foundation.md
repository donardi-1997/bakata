# BAA-01 — Bakatá Advanced Analytics

## Architecture
Provider-neutral PHP 8.3 contracts inside Bakatá Core. This milestone is inert (the only browser code is the Meta Pixel described in the section "Meta Pixel en el navegador" below, which loads only with a pixel ID, advertising consent and no exclusion): no other browser JavaScript, external requests, database writes, tracking identifiers stored in browsers, analytics SDK, public ingestion endpoint or order changes. Loading the classes does not enable tracking.

The contract covers 15 normalized events: page_view, view_item_list, view_item, search, add_to_cart, remove_from_cart, begin_checkout, add_shipping_info, whatsapp_click, order_placed, purchase, refund, order_confirmed, order_delivered and order_rejected. Storefront and authoritative commerce events have separate sources. Source enum is not authentication; later adapters must enforce trust boundaries.

## Privacy and integrity
- Exact attribute allowlist per event, typed integer counts and amounts (COP minor units: 100 minor units = 1 COP), bounded fields, opaque random 128-bit hex references. No raw URLs, referrers, search strings, names, email, telephone, address, order numbers or payment data.
- Trusted components must generate opaque event and transaction references. Validation cannot prove that a reference does not encode personal data.
- Fingerprint is deterministic for unchanged event ID, timestamp and attributes. It is a building block, not durable deduplication. Persist stable event IDs and atomically enforce uniqueness before exporting; reject conflicting retries.
- Preview is disabled, excluded and consent unknown by default; only explicit synthetic opt-in yields a simulated fingerprint. No consent is persisted or collected.
- Later implement purpose-specific analytics/advertising consent, revocation and administrator/test exclusions. Account, order-received and payment pages must not be recorded by replay tools; checkout excluded from replay. Review URL capture and vendor masking before activation. Never expose identifiers or sensitive query strings in tags.
- Order placement is separate from purchase (verified payment or collection under the approved accounting mapping). Delivery is separate from collection. Do not count an uncollected COD order as collected revenue. Refunds and repeated fulfillment transitions require stable distinct event IDs and reconciliation against WooCommerce/Dropi.
- Internal normalized events are not directly valid GA4 payloads. Map items, currency, value and transaction IDs in later provider adapters; configure GA4/Meta conversion definitions intentionally.

## Meta Pixel en el navegador

Solo navegador: el servidor no tiene internet, así que no hay API de Conversiones. Se activa con el ID del píxel en el panel (`meta_pixel_id`), el consentimiento de **publicidad** del aviso existente y sin exclusiones (administradores, pruebas). Sin ID no se carga nada ni se emite nada, ni siquiera el marco ni el `meta referrer`.

| Evento | Dónde | Parámetros |
|---|---|---|
| PageView | páginas abiertas (inicio, tienda, producto) | – |
| ViewContent | página de producto | `content_ids`, `content_type=product`, `value`, `currency=COP` |
| AddToCart | producto (formulario que recarga la página, o API Store de los bloques) | ídem |
| InitiateCheckout | `/checkout/` limpio, con carrito | ídem + `num_items` |
| Purchase | página del pedido, una vez por pedido, con `eventID` | ídem + `num_items` |

**Por qué un marco.** `fbevents` envía por su cuenta `document.location` y `document.referrer`, y la página del pedido (`/checkout/order-received/<id>/?key=…`) lleva el número y la clave del pedido; el regreso fallido va a `/cart/` con datos del pedido. Por eso el píxel **no se carga nunca** en carrito, checkout, cuenta ni pedido, ni en ninguna dirección con `key`, `order_id`, `cancel_order`, `payment_id`, etc. (`MetaPixel::kind`). InitiateCheckout y Purchase salen de un `<iframe sandbox="allow-scripts" referrerpolicy="no-referrer">` oculto cuya dirección es `/?bakata_meta_frame=1` (la responde WordPress en `template_redirect`; no hay ruta nueva en nginx). El marco no tiene `allow-same-origin`: su origen es opaco, no puede leer la dirección de la página que lo contiene (`top`/`parent.location` falla), no lleva Referer y no lee cookies. Recibe por `postMessage`, solo de su padre, ID de producto, valor, moneda, cantidad y `eventID`; ningún dato del pedido está en el HTML que ve el marco.

**Otras garantías.** `fbq('set','autoConfig',false,ID)` antes de `init`: sin coincidencia avanzada automática ni eventos automáticos de botones/formularios. Las páginas sensibles emiten `<meta name="referrer" content="strict-origin">` (con o sin consentimiento) y el píxel de las páginas abiertas reemplaza un referrer del mismo sitio por el origen. Purchase: solo si el pedido (clave válida) está en `processing`/`completed`, o `on-hold` con pago contra entrega, tiene menos de 24 h y no tiene la marca `_bakata_meta_purchase_sent`, que se escribe al emitirlo; recargar o volver atrás no lo repite (además el puente guarda el `eventID` en `localStorage`, y Meta deduplica por `eventID`).

**Qué no se mide.**
- Quien no acepta publicidad (o la retira) y no lo cambia en la propia página del pedido ni la recarga antes de 24 h.
- Compradores de Mercado Pago que no vuelven a la tienda tras pagar, o vuelven antes de que el webhook pase el pedido a `processing` y no recargan: no hay compra en el navegador. Sin API de Conversiones no se recupera.
- Pedidos pagados contra entrega que se marcan después, bloqueadores de anuncios, navegadores que bloquean el marco o `postMessage`.
- Con el marco bloqueado o caído mientras se pinta la página del pedido (bloqueador, red): la marca del servidor ya se escribió y la compra se pierde aunque después funcione. Medido en `blockedframe`; no se reenvía (evita duplicados).
- Lo que sigue sin probarse hasta conectar el píxel real: el plugin de cookies de Meta (`signals/plugins/cookie.js`) y la configuración real del píxel (`signals/config/<ID>`). No se descargan; en las pruebas la configuración es un stub mínimo. Por eso no se vio que el `fbevents` real escriba `_fbp`/`_fbc` ni que los lea del marco.

**Atribución (`_fbp`, `_fbc`).** El marco tiene origen opaco: `document.cookie` y `localStorage` lanzan `SecurityError`. El puente (en la página, con consentimiento de publicidad) lee solo `_fbp` y `_fbc` —los identificadores propios de Meta que el píxel escribió en las páginas abiertas—, los valida con expresiones regulares estrictas y los pasa por `postMessage`; el marco los valida otra vez y los pone en un «jar» de cookies **en memoria** (`Object.defineProperty(document,'cookie',…)`, antes de cargar `fbevents`), de modo que el script los lee y los envía como `fbp`/`fbc`. No se persiste nada, no hay datos del pedido ni personales, y la dirección del marco sigue limpia. Probado con un `fbevents` simulado que lee y envía esas cookies como documenta Meta (RED: `fbp`/`fbc` ausentes en InitiateCheckout/Purchase; GREEN: presentes e iguales a las de la página). Con el `fbevents` real no se pudo probar porque ese comportamiento vive en el plugin de cookies. Alternativas descartadas: marco del mismo origen (el script real comparte cookies, pero depender de que un script de terceros no lea `top.location` no es verificable hacia adelante) y `fbclid` en la dirección del marco (depende del mismo plugin).

**`fbevents` real en el marco (v2.9.451, 27-dic-2026, copia descargada una vez y no versionada).** Servido por interceptación con `signals/config/<ID>` respondido por un stub: carga y envía sin fallar en el origen opaco. Desde el marco envía `GET https://www.facebook.com/tr/` con `dl=<sitio>/?bakata_meta_frame=1`, `rl=` vacío, `if=true`, `cd[content_ids]`, `cd[content_type]=product`, `cd[value]`, `cd[currency]=COP`, `cd[num_items]`, `eid`, sin `ud[…]`, sin eventos automáticos, sin cabecera Referer. Lee `document.referrer`; en su código solo usa `window.top` para comparar identidad (`top !== window`, parámetro `if`), nunca `parent`/`top.location`; en el marco no intentó leer cookies ni almacenamiento con esa configuración.

**Consentimiento tardío.** Si el comprador responde el aviso en la propia página del pedido, el aviso recarga la página con consentimiento y Purchase sale entonces, una vez (`late`): la marca del servidor solo se escribe cuando se emite el evento, no antes.

Pruebas: `php scripts/test-analytics-meta-pixel.php`, `python -m unittest scripts/test_bci_meta_pixel.py` y la prueba de navegador `qa/meta-pixel.mjs` en un sandbox local (`scripts/dev_sandbox.py`), con `connect.facebook.net` y `facebook.com` respondidos por Playwright; con `BAKATA_META_REAL_FBEVENTS=<copia descargada de fbevents.js>` usa el script real (la configuración sigue siendo un stub). Para probar cookies con dominio, el sandbox se sirve como `shop.test` (resuelto a 127.0.0.1 por el navegador de la prueba).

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
