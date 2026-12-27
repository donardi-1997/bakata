# Salida de Mercado Pago (Checkout Pro) — medición, 2026-12-26

Evidencia fechada de `odd/tasks/shop-egress.md` T1 (S1). No es un documento vivo: no se reescribe, y no está en el índice `docs/README.md` (lo decide quien integra).
Alcance: plugin `woocommerce-mercadopago` **8.11.0** (ZIP de wordpress.org, SHA-256 `07e8eadb…e3989`, el mismo de `docs/mercado-pago-checkout-pro-sandbox-2026-12-10.md`), solo la pasarela `woo-mercado-pago-basic`, WordPress 7.1.5, WooCommerce 11.3.1, PHP 8.3.37, COP/CO, modo producción con credenciales falsas.

## 1. Respuesta corta

1. **Un solo host del servidor: `api.mercadopago.com:443`.** Ningún otro host del lado servidor para el comprador (ni `api.mercadolibre.com`; no apareció ni en el código ni en la medición).
2. **Cliente: API HTTP de WordPress** (`wp_remote_request`/`wp_remote_post` → `WpOrg\Requests`, transporte curl). Sin `curl_init`, `fsockopen` ni sockets en el plugin ni en `vendor/`. Un filtro `pre_http_request` como `CatalogProxy` **sí puede** llevarlo todo.
3. **El comprador anónimo hoy está bloqueado por completo**: `CatalogProxy::request()` exige `current_user_can('manage_woocommerce')` (`CatalogProxy.php:142`). Preferencia, aviso y consulta del pago son anónimos; todos reciben `commerce_proxy_denied`.
4. **Quitada esa puerta, las rutas de S1 ya están en `allowed()`**: crear preferencia, `/v1/payments/{id}`, `/merchant_orders/{id}`. Falta solo `GET /v1/asgard/notification/{P|M}-{n}` (aviso tipo «Core»; no apareció en el camino medido de Checkout Pro) y `GET /ppcore/prod/payment-methods/v1/payment-methods` (no impide pagar, ver §5).
5. **El pago se rompe si falla la creación de la preferencia** (mensaje genérico de rechazo, pedido queda `pending`). Una **respuesta lenta** deja la petición del comprador colgada ~37 s.

## 2. Cómo se midió

- Sandbox desechable de `scripts/dev_sandbox.py` (`init/up/bootstrap control`), plugin descargado dentro del contenedor y comprobado por hash.
- Red: WordPress y MariaDB movidos a una red Docker `--internal` (sin salida). Un contenedor `node:24-alpine` con los alias DNS de los hosts de MP simulaba las respuestas (HTTP :80) y escuchaba TCP :443 para registrar cualquier socket crudo. Resultado: **0 conexiones crudas a :443**; 59 peticiones al stub, todas `Host: api.mercadopago.com`.
- Sonda (mu-plugin desechable): registra cada llamada de la API HTTP de WP (URL, método, cabeceras con `Authorization` ocultada, tamaño del cuerpo, `blocking`, `timeout`, contexto anónimo/admin/cron, llamador) y degrada a `http://` solo hacia el stub, a través del mismo transporte curl (`http_api_curl`).
- Comprador anónimo real por Store API (Blocks): `GET /cart` → `POST /cart/add-item` → `POST /checkout` (`payment_method=woo-mercado-pago-basic`); avisos como `GET/POST /wc-api/WC_WooMercadoPago_Basic_Gateway/…`; páginas, retorno y admin por HTTP.
- Modos de fallo del stub: HTTP 500, conexión cerrada, respuesta a 45 s; y «denegado» (WP_Error inmediato, lo que haría el filtro).
- Limpieza: contenedores, red y volúmenes del sandbox eliminados (`dev_sandbox.py down control --volumes`).

**Desviación (declarada):** instalé la sonda antes de aislar la red. Entre 23:34:45 y 23:35:09 UTC, el plugin (activación y cargas de página) intentó **6 peticiones** que la sonda había degradado a `http://api.mercadopago.com:80` hacia el host **real**: 2× `GET /ppcore/beta/payment-methods/v1/payment-methods`, 3× `POST /ppcore/prod/monitor/v1/event/datadog/…` (telemetría, cuerpo ≈ 312 B) y 1× `POST /v1/eplatforms/core/identification/seller-configuration/start-integration` (140 B). Sin `Authorization` (aún no había credenciales falsas) ni datos de clientes; todas terminaron en `cURL error 28` (conexión agotada a 10 s) o no bloqueante, **sin respuesta**; no puedo afirmar que ningún paquete llegara. Desde 23:35:15 la red estaba aislada y no hubo más. El registro está en el contenedor ya eliminado.

## 3. Flujos medidos

Todas con `User-Agent: platform:v1-whitelabel,type:mp_sdk`, HTTP/1.1, `Connection: close`, TLS verificado (`sslverify=true`), `redirection=0`, `blocking=true`, `timeout=30` salvo que se diga otra cosa. Llamador: `src/Api/Http/WordPressHttpClient.php:58`.

### 3.1 Comprador anónimo: crear preferencia y redirigir (S1)

| Qué | Método y ruta | Cabeceras que envía | Cuerpo | Cuándo |
| --- | --- | --- | --- | --- |
| Crear preferencia | `POST /v1/asgard/preferences` (sin query) | `Authorization: Bearer <token>`, `x-platform-id`, `x-product-id`, `Content-Type: application/json` (+`x-integrator-id` si está configurado, `CoreRequestContext.php:35-48`) | JSON, **4 264 B** con 1 ítem; **9 786 B** con 11 ítems (≈ 550 B por ítem con descripción de 270 caracteres). El tope de `CatalogProxy` (64 KiB) se alcanza hacia ~110 ítems | Una vez por intento de pago: `BasicGateway.php:440` → `AbstractPreferenceTransaction.php:55` → `PreferencesClient.php:13,44`. Respuesta usada: `init_point` (producción) o `sandbox_init_point` (modo prueba, `BasicGateway.php:445`) |
| Redirección | — (el servidor solo devuelve la URL) | — | — | Store API responde `payment_result.redirect_url = init_point` (`https://www.mercadopago.com.co/checkout/v1/redirect?pref_id=…`); el **navegador** viaja a esa URL |

- Sin `Idempotency-Key`: repetir el pago crea otra preferencia.
- El cuerpo lleva `notification_url = <sitio>/wc-api/WC_WooMercadoPago_Basic_Gateway/?source_news=ipn` (`AbstractTransaction.php:234-255`; se omite si el sitio contiene `localhost`, por eso medí con `bakata.test`), `back_urls` al sitio, `auto_return=approved` y los datos de facturación del comprador.
- Con la sola ruta `POST /v1/asgard/preferences` permitida (todo lo demás denegado, cachés vacías) el pago completó con redirección. Medido.
- Modo `method=modal` (no es el predeterminado, **no medido**): `process_payment` devuelve la URL `order-pay`; la preferencia se crea al cargar esa página (`BasicGateway.php:620-632`, misma ruta) y en cada recarga.

### 3.2 Regreso del comprador a la tienda

`GET /checkout/order-received/{id}/?key=…&collection_id=…&payment_id=…&status=…` (y `/cart/?cancel_order=true&…` si cancela): páginas normales de WooCommerce; el plugin **no hace nada con esos parámetros** ni llama a MP. Solo puede disparar, si la caché está vacía, `GET /v1/asgard/payment-methods` (miniaturas; §3.5). El pedido **no** cambia con el regreso: lo cambia el aviso.

### 3.3 Aviso de pago (IPN/webhook) → consulta del pago (S1)

Entrada anónima y sin firma (el plugin no verifica firma: `AbstractGateway.php:654-666`); siempre vuelve a consultar a MP. El enrutador es `NotificationFactory.php:25-51`.

| Aviso entrante | Consulta saliente | Cabeceras | Notas |
| --- | --- | --- | --- |
| `…/wc-api/WC_WooMercadoPago_Basic_Gateway/?source_news=ipn&topic=merchant_order&id=N` (GET o POST) — **el que anuncia Checkout Pro** | `GET /merchant_orders/{N}`, luego `GET /v1/payments/{id}` por cada pago de la orden (medido 2 veces con 1 pago: `IpnNotification.php:76, 282`) | solo `Authorization: Bearer` | Sin query en las rutas salientes. Medido: pedido pasó a `processing` con `date_paid` |
| `…?source_news=webhooks&type=payment&data.id=N` | `GET /v1/payments/{N}` (`WebhookNotification.php:78`) | solo `Authorization` | Basic no lo anuncia (`NotificationType.php:21` → `ipn`); existe por configuración manual en MP |
| cuerpo JSON `{"notification_id":"P-N"}` o `"P-N"` sin `source_news` coincidente («Core») | `GET /v1/asgard/notification/{P-N\|M-N}` (`NotificationsClient.php:41-42`) | `Authorization`, `x-platform-id`, `x-product-id` | Solo si llega ese formato. `topic=payment` con `source_news=ipn` cae aquí y responde 400 «Invalid notification id» **sin** salida |

- La ruta `/v1/asgard/notification/…` también se usa en acciones de administración sobre pedidos (`OrderStatus.php:1244`, junto con `/v1/payments/{id}` y `/v1/payments/{id}/refunds`), no en la compra.
- Opcional, **desactivado por defecto**: cron `mercadopago_sync_pending_status_order_action` (`_mp_cron_sync_mode = no`, `Store.php:32,223`) → `GET /v1/payments/{id}` por pedido pendiente con pago; mismo cliente y cabeceras.

### 3.4 Panel de administración (requiere `manage_woocommerce`)

| Pantalla | Llamadas | Cabeceras |
| --- | --- | --- |
| `admin.php?page=mercadopago-settings` | `GET /plugins-credentials-wrapper/credentials?public_key=<APP_USR-…>`, `GET /users/me`, `GET /plugins-credentials-wrapper/credentials`, `GET /applications/{client_id}` (`Seller.php:742-758, 792, 811, 837`) | la primera sin cabeceras; las demás `Authorization: Bearer` |
| `wc-settings&section=woo-mercado-pago-basic` | `GET /plugins-credentials-wrapper/credentials?public_key=…` | ninguna |
| Guardar ajustes, activar/actualizar el plugin (**no medido**, por lectura) | `POST /v1/eplatforms/core/identification/seller-configuration/start-integration` (140 B, una vez, medido en la activación) y `PUT …/update-integration` con `x-cpp-token` (`FunnelClient.php:9-41`, `WoocommerceMercadoPago.php:380-397`) | `Content-Type`; `x-cpp-token` |

Con el plugin activo, el cron de WordPress **no** hizo otra llamada a MP aparte de la de activación (los eventos programados medidos eran de WP, WooCommerce y Bakatá).

### 3.5 Cargas de página ordinarias (anónimas)

| Llamada | Cuándo | Caché | Cabeceras |
| --- | --- | --- | --- |
| `GET /ppcore/prod/payment-methods/v1/payment-methods` | primera petición que arma los medios de pago (portada, carrito, Store API, `wc-api`) | `set_transient` 60 s (`Cache.php:32`) | `x-platform-id`, `x-product-id`, **`Authorization: <public key>` sin «Bearer»** (`Seller.php:886-909`) |
| `GET /v1/asgard/payment-methods` | portada, tienda, carrito, regreso (miniaturas) | 3 600 s (`Seller.php:1018-1035`) | `Authorization: Bearer`, `X-Platform-Id`, `X-Product-Id` |
| `GET /sites/MCO/payment_methods` | ficha de producto | 60 s (`Seller.php:953`) | `X-Product-Id` |
| `POST /ppcore/prod/monitor/v1/event/datadog/{big\|smb}/{evento}` | solo tras un error de MP (`Requester::sendApiErrorMetric`, `Datadog.php:57`) | no | `Content-Type`; `blocking=false`, `timeout=3` |

Con las cachés llenas y respuestas 200, las páginas **no** llaman a MP. Con la ruta fallando **no se cachea** (se cachea solo una respuesta): cada petición repite la llamada y envía además una métrica Datadog.
No se midió `currency_conversion` (apagado por defecto; llamaría a `GET /ppcore/{prod|beta}/payment-methods/v1/exchange?currency.id=COP`, `ExchangeClient.php:28`; con COP/MCO no aplica).

## 4. Qué pasa si falla o tarda

| Situación | Preferencia (compra) | Aviso (IPN/webhook) | Carga de página |
| --- | --- | --- | --- |
| WP_Error inmediato (lo que da `CatalogProxy` al denegar) | Checkout `400`, `result=fail`, mensaje «Your payment was declined because something went wrong…», sin redirección; pedido creado `pending`; el sitio sigue sirviendo | **HTTP 500** (excepción `TransportException` sin capturar en IPN/webhook → pantalla de error crítico de WP; ruta «Core» responde 500 con JSON). MP reintenta | Sigue sirviendo (0.3–0.7 s); repite 1–2 llamadas + métricas por petición mientras la caché esté vacía |
| HTTP 500 de MP | Igual que arriba | — (no medido) | `ppcore/payment-methods` 500 → no impide pagar |
| Conexión cerrada | Igual: `cURL error 52` | — | — |
| MP lento (45 s) | **36.8 s** de petición: 30.02 s de la preferencia (`timeout=30`, `cURL error 28`) + 2 métricas «no bloqueantes» que igual esperaron 3.09 s cada una; luego el mismo rechazo | — | — |
| Solo `POST /v1/asgard/preferences` permitido | Éxito | — | Las demás (medios de pago, métricas) fallan sin efecto visible |

Nota: bajo `CatalogProxy` el tiempo máximo pasa a `CURLOPT_CONNECTTIMEOUT 5` / `CURLOPT_TIMEOUT 20` (`CatalogProxy.php:447-448`), ignorando los 30 s del plugin.

## 5. Otros hosts y qué es solo del navegador

**Servidor:** nada más que `api.mercadopago.com` para MP (el plugin además fija ese host: `WordPressHttpClient.php:11`, `Datadog.php:14`). Ruido ajeno a MP visto en admin: `api.wordpress.org` (actualizaciones) y el bucle local `wp-cron.php`/`admin-ajax.php` (no salen).

**Solo navegador (no necesitan salida del servidor):**

| Recurso | Cuándo |
| --- | --- |
| `https://sdk.mercadopago.com/js/v2` (`Url.php:58`) | carrito y checkout (script `wc_mercadopago_sdk`) |
| `https://http2.mlstatic.com/storage/v1/plugins/melidata/woocommerce.min.js` (`Scripts.php:24`) | checkout |
| `https://http2.mlstatic.com/storage/v1/mercadopago/woocommerce/scripts/cho-pro-fast-payments/v1/cho-pro-fast-payments.bundle.min.js` (`Scripts.php:79`) | checkout clásico/order-pay |
| imágenes `http2.mlstatic.com` (miniaturas que devuelve la API) | filas de medios de pago |
| `https://www.mercadopago.com.co/checkout/v1/redirect?pref_id=…` | redirección del comprador (la URL la da la preferencia) |
| Retorno a `back_urls` y el aviso de MP a `notification_url` | MP → tienda; es entrada, no salida |

Las llamadas que hace el SDK desde el navegador (p. ej. métricas, huella del dispositivo) van del navegador a MP; no se midieron.

## 6. Comparación con `CatalogProxy` (`wp-content/plugins/bakata-core/src/Commerce/CatalogProxy.php`)

Resultado de ejecutar `CatalogProxy::allowed()` sobre todas las URLs medidas, y de `request()` como anónimo (`commerce_proxy_denied` en ambos casos probados):

| Llamada medida | `allowed()` | Quién la hace |
| --- | --- | --- |
| `POST /v1/asgard/preferences` | **Sí** (línea 91) | comprador anónimo |
| `GET /merchant_orders/{id}` | **Sí** (96) | aviso anónimo |
| `GET /v1/payments/{id}` | **Sí** (95) | aviso anónimo |
| `GET /v1/asgard/payment-methods` | Sí (86) | cualquier visita |
| `GET /sites/MCO/payment_methods` | Sí (85) | visita a ficha |
| `GET /users/me`, `/applications/{id}`, `/plugins-credentials-wrapper/credentials[?public_key=…]` | Sí (79, 87, 106-108) | admin |
| `GET /v1/asgard/notification/{P-N\|M-N}` | **No** | aviso «Core» (opcional, ver §3.3) |
| `GET /ppcore/prod/payment-methods/v1/payment-methods` | **No** | visitas (caché 60 s) |
| `POST /ppcore/prod/monitor/v1/event/datadog/…` | No | telemetría tras error |
| `POST …/start-integration`, `PUT …/update-integration` | No | activación/ajustes (`x-cpp-token` tampoco está en la lista de cabeceras) |

Lo que **bloquea hoy al comprador anónimo**, en el orden de `request()`:

1. **Puerta de capacidad** `current_user_can('manage_woocommerce')` (`CatalogProxy.php:142`): preferencia y aviso son anónimos → denegado. Es el único bloqueo que impide S1 con las rutas ya permitidas. Medido: el `POST` de preferencia y el `GET /v1/payments` anónimos devuelven `commerce_proxy_denied`.
2. Rutas: S1 no necesita más que las ya permitidas; el aviso «Core» pide `/v1/asgard/notification/…` solo si llega ese formato.
3. Cabeceras (`MERCADO_PAGO_HEADERS`, línea 27): `accept, authorization, content-type, x-platform-id, x-product-id, x-integrator-id`. Las de la preferencia, el aviso y la consulta de pago (con o sin `x-integrator-id`) **pasan** (medido con `requestHeaders()` por reflexión). Fallan solo `x-cpp-token` (funnel) y, por ruta, la telemetría.
4. Cuerpo: tope 64 KiB (línea 14); la preferencia mide ~4–10 KB (§3.1). Respuesta: tope 512 KiB (15); las respuestas de preferencia/pago son mucho menores.
5. Cliente: `CatalogProxy` es un filtro `pre_http_request` a prioridad máxima y el plugin usa solo `wp_remote_request` → lo intercepta. Devuelve `headers`, `body`, `response`, `cookies`, `filename`: el plugin solo lee código, cuerpo y cabeceras (acepta arreglo). No se probó el túnel real contra el servicio `bakata-commerce-proxy` (no existe en el sandbox); el proxy de `services/commerce-proxy/squid.conf:16-17` solo filtra **host** (`CONNECT` a `api.mercadopago.com:443`), así que ruta y método los decide únicamente `allowed()`.
6. Efectos de denegar lo demás: ver §4 (la telemetría denegada es inocua; la ruta `ppcore/payment-methods` denegada no impide pagar, pero se reintenta en cada petición porque no se cachea el fallo).

Qué haría falta para S1, **a decidir por la dueña/diseño (T3)**: una excepción de capacidad solo para las tres rutas del comprador/aviso (`POST /v1/asgard/preferences`, `GET /v1/payments/{id}`, `GET /merchant_orders/{id}`) y no para el resto; decidir si se admite `GET /v1/asgard/notification/…`. Los avisos no deben fallar con 500: hoy un error de transporte produce pantalla de error en IPN/webhook (§4).

## 7. No medido / límites

- Checkout clásico (`wc-ajax=checkout`): comparte `process_payment` (`AbstractGateway.php:558`), pero solo medí Store API/Blocks.
- Modo `modal`, `currency_conversion`, guardado de ajustes y el cron de sincronización: por lectura de código.
- Forma real de las respuestas de MP: el stub devuelve lo mínimo que el plugin necesita (no es la respuesta real). Que MP exija o ignore cada cabecera no se verificó.
- Webhook real de MP: no hay callback público en el sandbox (ver `docs/mercado-pago-checkout-pro-sandbox-2026-12-10.md`); probé los avisos como peticiones locales.
- El stub devolvió `/applications/1` 404 en admin (efecto sin consecuencia para la medición).

## 8. Seguimiento T4a (2026-12-26): puerta del comprador

`CatalogProxy::request()` deja pasar sin la capacidad solo `POST /v1/asgard/preferences`, `GET /v1/payments/{id}`, `GET /merchant_orders/{id}`, `GET /v1/asgard/payment-methods` y `GET /sites/{SITE}/payment_methods` (`buyerFlowAllowed()`); el resto sigue exigiéndola. Contrato sin red: `scripts/test_bci_commerce_buyer.py`. Sandbox desechable en red `--internal` (aislada antes de instalar nada; `fsockopen` a 1.1.1.1 → «Network is unreachable», DNS sin resolver), plugin real 8.11.0 (SHA-256 comprobado) y `CatalogProxy` real; solo se sustituyó la última pata de libcurl (TLS/CONNECT no probados ahí). Con el código anterior: pago anónimo → HTTP 400 `failure`, 0 llamadas al origen. Con el cambio: redirección a `init_point`; el aviso `merchant_order` consulta `/merchant_orders/{id}` y `/v1/payments/{id}` y el pedido pasa a `processing` con fecha de pago; las demás rutas (usuarios, credenciales, aplicaciones, búsquedas, Dropi, reembolsos, `ppcore`, consulta con query, `http://`, host con punto final) devuelven denegado a un anónimo y no llegan al origen. Fallos del comprador: 500 y conexión cerrada ≈ 0.5 s, respuesta lenta 20.1 s (tope del proxy), siempre HTTP 400 `payment_status=failure`, pedido `pending`, sin fatal. El aviso con error de transporte sí termina en HTTP 500 del plugin (§4; MP reintenta); con respuesta HTTP 500 de MP, 422.
