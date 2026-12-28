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
| Purchase | página del pedido, con `eventID` estable (mejor esfuerzo, ver abajo) | ídem + `num_items` |

**Por qué un marco para todos los eventos.** `fbevents` envía por su cuenta `document.location` (con parámetros y fragmento) y `document.referrer`. Las direcciones de la tienda llevan la clave y el número del pedido, texto de búsqueda y cualquier valor que un enlace de campaña o un visitante haya puesto, incluso bajo nombres «reconocidos» (`utm_*`, `ref`): ninguna expresión regular distingue un dato de contacto de una etiqueta de campaña. Por eso `fbevents` **no se carga nunca en un documento de la tienda**. Todos los eventos (PageView, ViewContent, AddToCart, InitiateCheckout, Purchase) salen de un `<iframe sandbox="allow-scripts" referrerpolicy="no-referrer">` oculto cuya dirección es `/?bakata_meta_frame=1` (la responde WordPress en `template_redirect`; no hay ruta nueva en nginx). Meta recibe `dl=<sitio>/?bakata_meta_frame=1`, `rl` vacío, nunca la dirección de la página, su referrer ni su fragmento.

El marco responde con `Content-Security-Policy: frame-ancestors 'self'` y `X-Frame-Options: SAMEORIGIN` (otra página no puede incrustarlo) y su script se niega a correr si `location.ancestorOrigins` (donde existe) trae un origen ajeno. No tiene `allow-same-origin`: su origen es opaco, no puede leer la página que lo contiene (`top`/`parent.location` falla), no lleva Referer y no lee cookies. La página (el puente, `meta-pixel-bridge.js`) le envía por `postMessage` solo formas explícitas: nombre del evento, `content_ids`, `content_type`, `value`, `currency`, `num_items` y `eventID`; el marco las valida otra vez, evento por evento, y descarta todo lo demás. Ni la dirección, ni el referrer, ni la consulta, ni el fragmento, ni identificadores o datos del pedido ni de contacto viajan en los mensajes. El puente de la página no hace ninguna petición para Meta.

**Otras garantías.** `fbq('set','autoConfig',false,ID)` antes de `init`: sin coincidencia avanzada automática ni eventos automáticos de botones/formularios. Las páginas sensibles emiten `<meta name="referrer" content="strict-origin">`. Se mantiene la regla de silencio: sin ID, sin consentimiento de publicidad o con exclusión no se emite nada (ni marco ni puente); en carrito, checkout (con consulta), cuenta, pedido-pagar y en direcciones con parámetros fuera de la lista corta (`utm_*`, `fbclid`, `gclid`, `ref`, `page`, `paged`, `orderby`, `order=asc|desc`, `product_cat`, `min_price`, `max_price`, `filter_*`, `add-to-cart`) o con `@` en un valor, como la búsqueda (`s`), tampoco (`MetaPixel::kind`; GA4/GTM/Clarity siguen con la regla por ruta). Purchase solo si el pedido (clave válida) está en `processing`/`completed`, o `on-hold` con pago contra entrega, y tiene menos de 24 h.

**Compra: mejor esfuerzo, sin garantía de una sola vez.** No hay endpoint de confirmación ni marca en el servidor. El `eventID` es estable y opaco (HMAC del pedido). El puente guarda el `eventID` en `localStorage` (`bakata_meta_sent`) solo cuando el marco avisa de que `fbevents` cargó y tomó el evento; si el marco o el script están bloqueados no se guarda nada y recargar vuelve a enviarlo (`blockedframe`). Límites: la marca es del navegador, no cruza navegadores (otro navegador con el enlace del pedido, dentro de 24 h, reenvía el mismo `eventID`, `paid-again`), dos pestañas abiertas a la vez pueden enviarlo ambas antes de que se escriba, y tras guardarla una falla de red posterior pierde la compra. Ni la supresión local de duplicados ni el `eventID` estable prueban que Meta recibió ni deduplicó el Purchase: solo se comprobará con la prueba de recibo del dueño con el píxel real.

**Qué no se mide.**
- Quien no acepta publicidad (o la retira) y no lo cambia en la propia página del pedido ni la recarga antes de 24 h (`late`: si responde en esa página, el aviso recarga y Purchase sale entonces).
- Compradores de Mercado Pago que no vuelven a la tienda tras pagar, o vuelven antes de que el webhook pase el pedido a `processing` y no recargan. Sin API de Conversiones no se recupera.
- Bloqueadores de anuncios o navegadores que bloquean el marco, `fbevents` o `postMessage`.
- Tarjetas de producto cuyo formulario envía a `/cart/` (sin marco): no hay AddToCart.

**Atribución (`_fbp`, `_fbc`): lo que se pierde.** La tienda ya no ejecuta `fbevents`, así que nadie escribe `_fbp`/`_fbc` como cookies de la tienda, y `fbclid` ya no viaja en `dl`. El puente solo reenvía `_fbp`/`_fbc` si ya existen como cookies de primera parte y pasan expresiones regulares estrictas (un escape mal formado cuenta como ausente); el marco las pone en un «jar» de cookies en memoria antes de cargar `fbevents`. No se reenvían `fbclid` ni valores de campaña crudos. Probado con un `fbevents` simulado que lee esas cookies como documenta Meta; con el real no se probó (esa conducta vive en el plugin de cookies de Meta, `signals/plugins/cookie.js`, que no se descarga). Es decir: la atribución de clic desde el anuncio hasta la compra queda sin probar y probablemente degradada (solo IP, agente de usuario y las cookies propias de Meta) hasta que haya un diseño aparte (p. ej. una cookie propia de campaña) o API de Conversiones.

**`fbevents` real en el marco (v2.9.451, 27-dic-2026, copia descargada una vez y no versionada).** Servido por interceptación con `signals/config/<ID>` respondido por un stub: carga y envía sin fallar en el origen opaco. Todos los eventos salen de `dl=<sitio>/?bakata_meta_frame=1`, `rl=` vacío, `if=true`, con `cd[…]`, `eid` (conversiones), sin `ud[…]`, sin eventos automáticos y sin cabecera Referer. Lee `document.referrer`; en su código solo usa `window.top` para comparar identidad (`top !== window`, parámetro `if`), nunca `parent`/`top.location`.

Pruebas: `php scripts/test-analytics-meta-pixel.php`, `python -m unittest scripts/test_bci_meta_pixel.py` y la prueba de navegador `qa/meta-pixel.mjs` en un sandbox local (`scripts/dev_sandbox.py`), con `connect.facebook.net` y `facebook.com` respondidos por Playwright; con `BAKATA_META_REAL_FBEVENTS=<copia descargada de fbevents.js>` usa el script real (la configuración sigue siendo un stub). Para probar cookies con dominio, el sandbox se sirve como `shop.test` (resuelto a 127.0.0.1 por el navegador de la prueba).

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
