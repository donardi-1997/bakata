# Aceptación E2E de Mercado Pago en QA — 2026-12-04

> **Estado más reciente — 2026-12-04 19:40 UTC:** prevalecen los Addenda 3 y 4. #17
> fue conciliado por el flujo nativo y luego reembolsado por el flujo nativo de
> WooCommerce/Mercado Pago; la devolución total quedó confirmada por API y el
> inventario sintético se restituyó una sola vez. El timer QA sigue operativo,
> pero no hubo pedido elegible que pruebe recuperación. #18 existe y permanece
> pendiente sin payment ID: el usuario autenticó una cuenta sandbox, pero el
> ID de test user visible no coincide con el comprador objetivo `3898725542`;
> no se pagó. Addenda 1/2 y el baseline visual son evidencia histórica.

## Addendum 3: reembolso total, Checkout Blocks y estado de cierre parcial

### Evidencia nueva ejecutada en QA

- Antes del reembolso de #17 se volvió a comprobar la identidad del token
  efectivo: `/users/me` respondió HTTP 200 con seller `3898725550` y etiqueta
  `test_user`; el plugin indicó `isTestUser()=true`. La API del pago respondió
  HTTP 200 y correlacionó payment ID, collector, referencia `WCQA-17`, estado
  `approved/accredited`, importe `239700 COP` y moneda del pedido. No se usó
  `live_mode` para clasificar el entorno.
- Antes de mutar se validó por WooCommerce CRUD/HPOS que #17 seguía `processing`,
  era del gateway `woo-mercado-pago-basic`, no tenía reembolsos previos y
  contenía únicamente tres líneas sintéticas (`QA-SYN-001/002/003`), sin envío
  ni tarifas. El dump QA previo al reembolso pasó `gzip -t`, quedó con modo
  `0600` y SHA-256
  `904e1d1b7d5b961643ac0be9d92253e3e50b9f158d2a36ffe7f51ffa38058133`.
  También se respaldaron los dos MU-plugins y el estado de las unidades cron.
- Se ejecutó el reembolso total de `239700 COP` mediante `wc_create_refund()`
  con `refund_payment=true` y `restock_items=true`; WooCommerce llamó al
  `process_refund()` del gateway oficial. No se editó el estado del pedido ni
  se llamó manualmente al endpoint de reembolsos. Se creó el reembolso Woo
  `#19`; el pedido quedó `refunded`, con una sola devolución local.
- Mercado Pago devolvió HTTP 200 para el payment ID y estado `refunded`, con
  exactamente un reembolso de `239700 COP`. WooCommerce indicó
  `refunded_payment=true`; el total reembolsado coincidió con el total del
  pedido. Cada SKU sintético pasó de stock 9 a 10 una sola vez. Dos llamadas
  posteriores a `syncOrderStatus()` nativo conservaron estado `refunded`,
  una sola devolución, un único marcador de reembolso y el mismo stock.
  **Reembolso total e idempotencia al repetir reconciliación: PASS.**
- Se confirmó el estado actual por CRUD: #17 `refunded`, `239700 COP`, una
  devolución; #18 `pending`, `59900 COP`, `woo-mercado-pago-basic`, un SKU
  sintético, sin payment ID ni reembolsos. La preferencia #18 ya existente
  respondió antes HTTP 200 con `WCQA-18`, collector `3898725550`, app
  `6096362535288103`, importe/moneda esperados y una sola línea sintética.
- Checkout Blocks envió `POST /wp-json/wc/store/v1/checkout` y recibió HTTP 200;
  esto creó el pedido #18. Una petición posterior a
  `POST /wp-json/wc/store/v1/batch` recibió HTTP 403 `REST writes disabled in
  QA` al intentar limpiar el carrito. El 403 no fue la respuesta del checkout:
  no se repitió Place Order ni se amplió el guard para permitir lotes genéricos.
- El navegador siguió la preferencia #18 al Checkout sandbox. En la sesión
  anterior el menú mostraba una cuenta personal y no se pagó. Tras el aviso de
  que el login se completó, el menú actualizado mostró una identidad
  `test_user` con un identificador visible distinto al esperado; la pantalla
  no expone el ID oficial para corroborar `3898725542`. No se
  seleccionó un medio ni se pulsó «Pagar». Una consulta local de solo lectura
  confirmó QA `staging`, sitio `https://qa.bakata.store`, #18 `pending`,
  `59900 COP`, gateway Basic y payment ID vacío. Se mantiene sin pago hasta que
  la sesión muestre la cuenta de prueba objetivo.
- `_mp_cron_sync_mode=5minutes`; el timer systemd está `enabled/active`. La
  última ejecución observada a las `18:26:48 UTC` terminó `Result=success`,
  `ExecMainStatus=0`. Tras recrear únicamente el contenedor WordPress durante
  una rotación de credencial DB QA, se comprobó conexión SQL (`SELECT 1`),
  `staging`, URL `https://qa.bakata.store`, guard sandbox activo y vendedor
  `test_user`; el timer continuó activo. #18 no tiene payment ID y no entra en
  la consulta de recuperación del plugin. **Scheduler operativo; recuperación
  de un pago pendiente real sigue sin probarse.**
- Para contener una exposición accidental de una variable DB en una salida
  técnica, se rotó exclusivamente la contraseña de DB de QA. Antes se respaldó
  el dump (gzip íntegro, `0600`, SHA-256
  `4cfc9a447d5f4ccd373310c6607d5308bce8d362f819a6656b8ab3dc4c2d05f8`) y el
  archivo de entorno root-only (`0600`); el valor no se versionó ni se registró.
  Se recreó solo el contenedor WordPress, verificando conectividad y que el
  sitio siguiera en QA. No se cambió producción, DNS, instancia ni recursos AWS.

### Notificaciones, QA Guard y límites

- Se verificaron hashes del código instalado 8.11.0 para `BasicGateway`,
  `WebhookNotification`, `IpnNotification`, `PaymentReconciliation`,
  `OrderStatus` y `Helpers/Cron`; los seis coinciden con el ZIP oficial
  inspeccionado. `BasicGateway` registra
  `?wc-api=WC_WooMercadoPago_Basic_Gateway`; si no se establece un dominio
  personalizado, `AbstractTransaction` genera la URL directa de WooCommerce
  con `source_news=ipn`.
  `NotificationFactory` selecciona Webhook por `type=payment` +
  `source_news=webhooks`, IPN por `topic=merchant_order` + `source_news=ipn`,
  y Core en el resto. El URL efectivo guardado en la preferencia #18 es el relay
  externo, no esa URL directa; no hay evidencia de a qué handler ni cómo
  reenvía.
- El código de `WebhookNotification` toma `data_id`, consulta
  `/v1/payments/{id}` con el access token del vendedor y procesa la respuesta
  autenticada; no verifica `x-signature`. `IpnNotification` procesa
  `merchant_order` consultándolo con el token del vendedor. La ruta Core acepta
  una notificación `P-{id}` o `M-{id}` y consulta
  `/v1/asgard/notification/{notification_id}` con `Authorization: Bearer` y
  headers de contexto; la fuente del paquete tampoco valida una firma entrante.
  Esa consulta autenticada trae el objeto canónico, pero no autentica quién
  pudo invocar el endpoint de la tienda.
- La [documentación oficial IPN de Mercado Pago](https://www.mercadopago.com.co/developers/es/docs/woocommerce/additional-content/your-integrations/notifications/ipn)
  indica que IPN está en desuso, que aunque incluye `x-Signature` no permite
  validar con clave secreta y recomienda migrar a Webhooks. La documentación
  también describe `notification_url` por preferencia y exige responder 200/201
  para confirmar recepción. La dirección `melisystems.com` de esta preferencia
  no aparece identificada por el código del plugin ni por esa documentación.
- El `notification_url` persistido por la API sigue siendo
  `https://eplatforms-core-notification.melisystems.com/v1/notification/merchant-order`,
  distinto del endpoint Woo que construye el paquete. DNS público devuelve
  direcciones RFC1918 `10.53.x.x`; desde el host QA, una petición HEAD al host
  agotó el timeout. El GET de la app `6096362535288103` expuso `callback_url`
  `www.mercadopago.com` y `notifications_topics` vacío; no explica el URL de
  notificación de la preferencia. La [documentación oficial de Mercado Libre
  publica otros servicios bajo `melisystems.com`](https://global-selling.mercadolibre.com/devsite/en_us/specific-regulations/dispatch-information),
  pero no atribuye este servicio concreto ni describe forwarding, firma o
  autenticación. Atribución y entrega del relay: **no verificadas**.
- No se recibió un callback real en QA ni se validó una firma entrante. El
  handler IPN no valida firma; el handler Webhook consultado tampoco mostró
  verificación de `x-signature`. Basic Auth continúa activo: el endpoint Woo
  respondió HTTP 401 sin credenciales. No se añadió excepción Nginx ni se
  deshabilitó la autenticación.
- `WP_DEBUG_LOG` continúa deshabilitado y el modo debug/telemetría del plugin
  sigue apagado; no se habilitaron logs sin una política de redacción probada.
  **Notificaciones autenticadas y logging sanitizado: BLOCKED.**
- El MU-plugin activo de QA y el archivo de candidato tienen el mismo contenido
  (14,499 bytes); sin embargo, la fuente de `qa-guard.php` del worktree PR sigue
  siendo la versión antigua de 32 líneas. El guard activo limita el lote a una
  única eliminación de carrito con estructura, nonce y sesión comprobados, y
  permite Checkout Blocks solo bajo la condición sandbox. Su contenido runtime
  no se copió a Git porque incluye un verificador derivado de la credencial y
  requiere revisión/rediseño antes de versionarlo. El lote fallido no se
  reprodujo ni se debilitó la validación: el POST de checkout sí fue 200.
- El candidato reproducible del PR fija el ZIP oficial Mercado Pago
  8.11.0 (`07e8eadb…e3989`), exige el mismo SHA en la aprobación out-of-band,
  valida versión/paths y lo instala solo en un volumen QA nuevo. El ZIP no se
  versiona y no se aprovisionan credenciales; el guard del bootstrap continúa
  con pasarela y egreso deshabilitados. La descarga oficial local pasó la
  verificación (907 entradas); las pruebas de artefacto positivas/negativas
  pasan. GitHub Actions `offline` pasó en el commit `791f89b` (run
  `47403299538`); valida sin checkout ni llamadas AWS. No se ejecutó bootstrap
  sobre la QA activa.
- El dump de las 18:20 UTC es un snapshot pre-reembolso para recuperación de
  incidentes; restaurarlo después de la devolución confirmada dejaría WooCommerce
  y Mercado Pago desincronizados, por lo que no debe usarse para deshacer el
  reembolso. El dump de las 18:36 UTC preserva el estado posterior al reembolso
  antes de la rotación DB. En el backup root-only se reemplazó la copia de
  `store.env` por la configuración vigente, para que un rollback no reactive la
  contraseña invalidada. El respaldo del guard conserva los archivos activos
  exactos. No se aplicó rollback porque API y CRUD confirmaron los cambios.

### Matriz de aceptación vigente

| Objetivo | Resultado | Evidencia/límite |
|---|---|---|
| Identidad de credencial efectiva | **PASS** | API `/users/me` HTTP 200; seller `3898725550`, `test_user`; preflight antes del reembolso. |
| Conciliar #17 | **PASS — histórico del pago** | `syncOrderStatus()` nativo hizo `pending→processing` tras pago aprobado; después el estado se actualizó nativamente a `refunded`. |
| Reembolso total | **PASS** | Woo reembolso #19; API `refunded`, una devolución por `239700 COP`. |
| Idempotencia de reembolso/stock | **PASS — caso único** | Dos sincronizaciones nativas adicionales no duplicaron reembolso ni reposición; stock quedó 10. |
| Checkout Blocks / creación #18 | **PARTIAL** | Checkout POST 200 y pedido/preferencia correlacionados; batch de limpieza posterior recibió 403. |
| Compra sandbox nueva | **BLOCKED** | Login visible como otra identidad `test_user`, distinta del buyer objetivo `3898725542`; no se pulsó pagar. |
| Timer y cron del plugin | **PASS — sin pedido elegible** | Timer enabled/active, worker exit 0, modo plugin 5 min; no se probó conciliación automática de pago pendiente. |
| Notificación, firma y relay | **BLOCKED** | Código y contrato IPN/Core inspeccionados; sin callback real, firma entrante, autenticación del relay ni forwarding acreditados; Basic Auth intacto. |
| Logs sanitizados | **BLOCKED** | Debug/telemetría apagados; sin filtro de redacción probado. |
| Reembolso parcial | **BLOCKED** | #17 se reembolsó por completo; no queda saldo para un caso parcial. |
| Rechazado/cancelado y pago pendiente real | **BLOCKED** | No se creó una transacción nueva; #18 carece de payment ID. |
| Regresión E2E completa | **BLOCKED** | Falta finalizar pago #18 con comprador de pruebas y ejecutar la matriz de estados. |
| Reproducibilidad/rollback/PR | **PARTIAL** | Commits `fa8aa9e`–`791f89b` en PR #156 fijan plugin oficial 8.11.0; CI offline pasa y añade cron runner/timer. Guard fuente aún no coincide con runtime y el bootstrap candidato no se ejecutó sobre QA activa. |

**Dictamen vigente: NO-GO para aceptación completa.** Quedan probados el pago
aprobado y reconciliado de #17, el reembolso total por flujo nativo, su
idempotencia y el scheduler vacío. No declarar PASS de pagos nuevos, callbacks,
recuperación pendiente real ni regresión.

## Addendum 4: preflight de sesión y trazado de notificación

- Evidencia de navegador, `mp-qa-18-payment`: host
  `sandbox.mercadopago.com.co`; el menú de cuenta identifica un `test_user`,
  pero el identificador visible no coincide con el esperado y la pantalla no
  expone el ID oficial para corroborar `3898725542`. No se registró el correo
  de la cuenta ni se pulsó «Pagar». No se ha creado payment ID.
- Consulta read-only desde el contenedor QA:
  `{"environment":"staging","site":"https://qa.bakata.store","id":18,"status":"pending","gateway":"woo-mercado-pago-basic","total":59900,"currency":"COP","payment_ids":"","refunds":0}`.
  El acceso API de pagos desde esa ejecución no funcionó, por lo que no se usa
  como evidencia de Mercado Pago; la evidencia de estado es solo Woo CRUD.
- En el ZIP oficial 8.11.0, `BasicGateway` registra el endpoint WC API y el
  callback de `AbstractGateway` elige IPN, Webhook o Core con los parámetros de
  la petición. `CoreNotification` lee un ID del cuerpo y lo resuelve por API
  autenticada; `WebhookNotification` resuelve el payment por API autenticada.
  `AbstractNotification` escribe el arreglo de datos recibido al logger de
  archivo (`Received data content`) sin redacción visible, así que dejar el
  debug apagado sigue siendo necesario hasta demostrar sanitización. El Core API `/v1/asgard/` del
  plugin no debe confundirse con el host relay `melisystems.com`.
- `Hooks/Order::syncPendingStatusOrders()` solo selecciona pedidos pendientes
  que tienen payment ID, salvo contrato distinto Smart Pix. La preferencia sin
  pago de #18 no es elegible: el timer activo por sí solo no prueba recuperación
  automática.
- No se cambió la configuración del relay, Nginx, Basic Auth, Guard ni gateway;
  no hubo pago, callback sintético ni webhook falsificado.

## Addendum 2: consulta API y conciliación nativa de #17

> Snapshot de 17:53 UTC; su estado del pedido y sus conclusiones cron/reembolso
> fueron posteriormente superados por este Addendum 3.

### Evidencia ejecutada en QA

- Desde `bakata-lightsail-qa-wordpress-1`, las consultas HTTPS autenticadas con
  el token efectivo del plugin devolvieron HTTP 200 para `/users/me`,
  `/v1/payments/193319956196` y
  `/merchant_orders/search?preference_id=…`. No se imprimió ni guardó el token.
- `/users/me` confirmó seller `3898725550` y la etiqueta `test_user`. El
  plugin selecciona su modo Production, pero ese selector no fue utilizado para
  clasificar el entorno: la identidad del token API fue la evidencia sandbox.
- El pago `193319956196` respondió `approved/accredited`, collector
  `3898725550`, referencia `WCQA-17`, importe `239700 COP` y
  `live_mode=true`. `live_mode` no se tomó como prueba de producción. El campo
  `application_id` de esa respuesta estaba vacío; no se afirma que ese campo
  haya validado la app.
- La búsqueda por la preferencia persistida del pedido encontró exactamente un
  merchant order: `closed`, `order_status=paid`, misma referencia y vendedor,
  con el pago aprobado por 239700 COP. El reembolso informado por API era cero.
- Antes del procesamiento, WooCommerce CRUD confirmó #17 `pending`, gateway
  `woo-mercado-pago-basic`, total `239700.00 COP` y el mismo payment ID en
  metadata. Sus líneas eran solo SKUs sintéticos `QA-SYN-001/002/003`, cada uno
  con inventario administrado y stock 10.
- Tras guardar un dump previo de la base QA (gzip íntegro, modo `0600`,
  SHA-256 `ecc9593bf6d9ffcbcfba4e982a0eaf97d54b17fd30db514be7cec6f6d5910047`),
  se llamó una vez a
  `$mercadopago->hooks->order->syncOrderStatus($order)`. No se escribió el
  estado directamente. El pedido quedó `processing`, con fecha de pago y
  `_order_stock_reduced=true`; los tres stocks bajaron exactamente de 10 a 9.
- Una segunda llamada al mismo método nativo mantuvo estado, fecha de pago,
  bandera de stock, cantidad de reembolsos (0) e inventario sin cambios.
  **Idempotencia de repetición de esta aprobación: PASS.** La comprobación
  posterior se hizo por CRUD WooCommerce/HPOS.
- El API Core de Mercado Pago devolvió HTTP 200 para
  `/v1/asgard/notification/M-46708855234`, con `notification_id` coincidente,
  referencia `WCQA-17` y un único `payments_details` que vincula
  `193319956196` en estado `approved`. El ID de notificación `P-193319956196`
  devolvió HTTP 404. Esto demuestra que el registro Core del merchant order se
  puede consultar con el token del seller; **no demuestra que el webhook haya
  llegado al sitio ni que el relay haya validado/reenviado el evento**.
- Un primer GET sin fijar `redirection=0` produjo el `WP_Error` exacto
  `qa_offline: Outbound HTTP is disabled in QA`. Repetir con
  `redirection=0`, `sslverify=true` y timeout 20 devolvió HTTP 200. El cliente
  oficial 8.11.0 inspeccionado fija `redirection=0` y mantiene validación TLS;
  el QA Guard ya permitía esa combinación hacia `api.mercadopago.com`. No se
  debilitó el guard ni se amplió el egreso.
- Se habilitó `_mp_cron_sync_mode=5minutes` por la API de configuración del
  plugin, solo después de revalidar `staging`, host QA, el guard sandbox,
  vendedor `test_user` y ausencia de pedidos elegibles pendientes. Se instaló
  `bakata-lightsail-qa-wp-cron.timer` (runner root en host; PHP como
  `www-data` en el contenedor QA; chequeo de environment y site URL). La
  ejecución systemd devolvió `Result=success`, `ExecMainStatus=0`; el timer
  quedó activo cada 5 min y su primera ejecución periódica observada fue
  `17:50:40 UTC`. A las `17:51:06 UTC`, el hook del plugin tenía recurrencia
  300 s, próxima ejecución `17:52:23 UTC` y no estaba vencido: el runner
  procesó/rescheduló el evento. En ese instante había cero pedidos elegibles
  para sincronización. **Scheduler operativo: PASS; recuperación de un pago
  pendiente real aún no probada.**

### Notificaciones y recuperación: estado real

- `BasicGateway` registra el endpoint WooCommerce `?wc-api=WC_WooMercadoPago_Basic_Gateway`.
  El plugin construye la URL desde su dominio personalizado o desde
  `api_request_url()` y agrega `source_news`. `NotificationFactory` deriva
  Webhook (`type=payment`, `source_news=webhooks`), IPN (`topic=merchant_order`,
  `source_news=ipn`) o Core; Core toma un ID del cuerpo y vuelve a consultar
  Mercado Pago con la credencial del vendedor. `IpnNotification` consulta el
  merchant order y sus pagos; `WebhookNotification` consulta el pago.
- En la respuesta API del pago/preferencia/merchant order se observó como
  `notification_url` `https://eplatforms-core-notification.melisystems.com/v1/notification/merchant-order`.
  La opción de dominio personalizado del plugin está vacía y su generador
  local devuelve el host/path `qa.bakata.store/wc-api/...`. Esta diferencia
  deja sin demostrar el forwarding entre ese URL remoto y el endpoint Woo.
  La URL efectiva sí se verificó en respuestas autenticadas de la API; no se
  encontró documentación pública oficial que atribuya el dominio ni evidencia
  de entrega, firma o autenticación del relay. No se declara verificado como
  intermediario oficial.
- El handler IPN no valida firma. La documentación oficial dice que IPN está
  en retirada y que la firma IPN no puede validarse con la clave secreta;
  Webhooks usan firma `x-signature`. No se abrió una excepción a Basic Auth,
  no se envió una notificación sintética y no se cambió autenticación.
- Una petición `HEAD` anónima al endpoint Woo exacto respondió HTTP 401;
  Basic Auth sigue protegiendo la tienda. Como la URL efectiva apunta al relay
  externo y su contrato no está verificado, no se añadió una excepción Nginx.
- La recuperación automática sigue **FAIL/BLOCKED**: `_mp_cron_sync_mode=no`,
  `DISABLE_WP_CRON=true`, el hook
  `mercadopago_sync_pending_status_order_action` no está programado y no hay
  timer/cron externo. El escaneo de pedidos elegibles encontró cero pendientes
  actualmente. `wp-cron.php` de WordPress permite ejecución directa pese a
  `DISABLE_WP_CRON`, pero aún no se instaló ni probó un runner.

### Matriz actual

| Objetivo | Resultado | Evidencia/límite |
|---|---|---|
| Identidad sandbox de credencial efectiva | **PASS** | `/users/me` HTTP 200; seller `3898725550`, etiqueta `test_user`; no se imprimió el token. |
| Conciliar #17 | **PASS** | API correlacionada y `syncOrderStatus()` nativo; #17 `processing` con fecha de pago. |
| Inventario e idempotencia de repetición | **PASS — caso único** | Solo SKUs sintéticos; 10→9 una vez; segunda sincronización sin cambios. |
| Inspección de notificaciones/rutas | **PASS — código/API; entrega BLOCKED** | IPN/Webhook/Core identificados; GET Core `M-…` HTTP 200; URL remota confirmada por API, atribución y forwarding sin probar. |
| Autenticación real de notificaciones | **BLOCKED** | Sin evento sandbox recibido ni validación de firma; Basic Auth sigue activo. |
| Scheduler de recuperación | **PASS — sin pago elegible** | Plugin 5 min + systemd timer activo; worker corrió/rescheduló; no había un pago pendiente que reconciliar. |
| Recuperación de pago pendiente real | **BLOCKED** | No se ha probado una compra nueva con callback ausente y recuperación por el worker. |
| Compras nuevas y estados aprobado/rechazado/pendiente/cancelado | **BLOCKED** | No se completó un checkout sandbox nuevo ni se recibieron callbacks reales. |
| Reembolso total/parcial y deduplicación | **BLOCKED** | Ningún reembolso ejecutado; API del pago #17 reportó `amount_refunded=0`. |
| Regresión E2E/Checkout Blocks | **BLOCKED** | No hubo corrida nueva de navegador ni checkout completo. |
| Despliegue reproducible/rollback | **PARTIAL** | Systemd cron source e instalación bootstrap añadidos al worktree PR; archivos instalados/verificados en QA con rollback por deshabilitar/eliminar unidades nuevas. Falta ejecutar CI/commit/PR y despliegue reproducible end-to-end. |

**Dictamen: NO-GO para aceptación completa.** #17 está conciliado de forma
nativa y la repetición de esa aprobación fue idempotente, pero no hay todavía
prueba de callback real, scheduler automático, compra nueva ni reembolso.
Mantener Basic Auth y los bloqueos de correo/despacho hasta probar un receptor
autenticado exacto. No tratar el respaldo SQL previo como respaldo de archivos.

## Addendum: gateway activo, inspección nativa y aceptación pendiente

### Estado de QA reportado/observado

- El panel QA mostró Mercado Pago **8.11.0 activo**, WooCommerce **11.3.1** y
  WordPress **7.1.5**. Esto sustituye la observación antigua “plugin ausente”;
  esa sección y sus capturas quedan como baseline histórico, no como estado
  actual.
- En los ajustes de Mercado Pago se observó **Sale Mode: Production** marcado y
  **Test Mode** sin marcar; se veían configuraciones de credenciales de ambos
  tipos (`APP_USR-` y `TEST-`), sin leer ni registrar sus valores. El contexto
  operativo recibido afirma que la credencial de producción seleccionada
  pertenece al vendedor de prueba verificado por API. No pude volver a consultar
  la identidad asociada a la credencial efectivamente seleccionada. El prefijo
  del token, el ajuste “Production” y `live_mode=true`, por sí solos, no
  acreditan ni descartan sandbox.
- La lista de pedidos mostraba el **#17 pendiente de pago** por **239.700**; la
  moneda y la metadata de correlación no se releyeron en esta continuación. El
  contexto operativo recibido atribuye al pedido `WCQA-17` el pago
  `193319956196`, reportado por API como `approved/accredited`, merchant order
  cerrado y `live_mode=true`. No se volvió a consultar esa API ni se procesó
  el pedido.
- No marqué el pedido como pagado, no llamé a la API con credenciales, no
  reconcilié ni reembolsé, no envié una notificación y no modifiqué QA. El
  navegador desconectado y la falta de una consulta autenticada reproducible del
  token seleccionado impiden verificar ahora que cualquier operación sea
  sandbox. No se tocaron producción, `bakata-dev-2gb`, DNS ni AWS.

### Hallazgos estáticos del paquete oficial 8.11.0

Se inspeccionó, sin instalar ni ejecutar, el ZIP oficial ya verificado con
SHA-256
`07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989`.

1. **Ruta nativa.** `BasicGateway` registra `WC_WooMercadoPago_Basic_Gateway`
   como endpoint WooCommerce (`?wc-api=...`), no como REST administrativa.
   `AbstractTransaction::getNotificationUrl()` usa ese endpoint con
   `source_news=ipn`, salvo que exista un dominio de notificación personalizado.
   `NotificationType` clasifica explícitamente Checkout Pro Basic como `ipn`.
   El retorno del navegador no es una confirmación de pago.
2. **Procesamiento.** `IpnNotification` consulta
   `/merchant_orders/{id}` y luego los pagos asociados; `WebhookNotification`
   consulta `/v1/payments/{id}`. Ambas usan la credencial que el modo del plugin
   selecciona. `AbstractNotification` resuelve `external_reference` hacia el
   pedido WooCommerce y entrega el estado a `OrderStatus`. La conciliación
   previa a cancelar un impago también busca pagos por preferencia y comprueba
   correlación de `external_reference`; esto no es una reconciliación general
   de todos los pedidos en segundo plano.
3. **Relay sin atribución verificada.** El URL de notificación reportado para
   preferencia, pago y merchant order es
   `https://eplatforms-core-notification.melisystems.com/v1/notification/merchant-order`.
   No aparece en el URL nativo construido por el plugin ni se encontró
   documentación pública oficial de Mercado Pago que atribuya ese host o
   describa su validación/firma/forwarding. No afirmo que sea un intermediario
   oficial. Falta evidencia del panel de la aplicación y del contrato del
   receptor para demostrar quién recibe, autentica y entrega el evento.
4. **Firma y autenticación.** En los handlers estáticos de Webhook/IPN no se
   encontró verificación de `x-signature`. El handler obtiene la entidad desde
   la API de Mercado Pago con el token configurado, lo cual autentica esa
   consulta saliente; no verifica por sí mismo el origen del HTTP entrante. La
   documentación oficial de Mercado Pago para notificaciones de preferencias
   describe `x-signature` y su validación HMAC; la documentación de IPN indica
   que IPN no puede validarse con la clave secreta y recomienda migrar a
   Webhooks. Antes de eximir de Basic Auth la ruta concreta se debe demostrar
   dónde y cómo se valida la firma (en el relay o receptor) o escoger el flujo
   oficial de Webhooks compatible. No se abrió la REST administrativa ni se
   cambió Basic Auth.
5. **Recuperación.** `_mp_cron_sync_mode` tiene fallback `no`.
   `selectSyncPendingStatusOrdersCron()` registra el hook
   `mercadopago_sync_pending_status_order_action` mediante
   `wp_schedule_event`; `syncPendingStatusOrders()` busca pedidos `pending` con
   metadata de modo/Blocks y un ID de pago. Como WP-Cron está deshabilitado en
   QA y no se observaron acciones MP en Action Scheduler, no hay prueba de que
   esta recuperación esté corriendo. Un pedido sin ID de pago guardado puede
   quedar fuera de ese lote; la conciliación por preferencias está vinculada al
   filtro de cancelación de impagos y no sustituye ese worker. No se configuró
   un cron de sistema.
6. **Logs.** El transporte `File` convierte en JSON el contexto entregado por
   las notificaciones; el transporte `Remote` también envía el mensaje/contexto
   a la API de telemetría de Mercado Pago cuando `debug=yes`. No se encontró
   redacción en esas rutas. `AbstractNotification` registra el contenido
   recibido. Por ello no activé debug ni envío remoto: primero se necesita una
   estrategia de logging sanitizado y una retención/limpieza aprobada.
7. **Idempotencia y dinero.** `PaymentReconciliation` valida identificador,
   estado conocido y referencia externa en pagos correlacionados; persiste
   metadatos antes de aplicar una aprobación. `OrderStatus` contiene flujos de
   reembolso/deduplicación. La inspección estática no prueba efectos de
   inventario, duplicados, importes/moneda de este pedido, ni que un reembolso
   se procese exactamente una vez; se requieren casos sandbox observables.

### Contraste con documentación oficial

- [Checkout Pro Preferences — notificaciones de pagos](https://www.mercadopago.com.co/developers/en/docs/checkout-pro-preferences/payment-notifications):
  firma `x-signature` para Webhooks; la URL por preferencia prevalece sobre la
  configuración central; los pagos creados con credenciales de prueba no envían
  notificaciones de pago ordinarias, y la página recomienda usar la simulación
  desde “Your integrations” para probar recepción.
- [IPN](https://www.mercadopago.com.co/developers/en/docs/your-integrations/notifications/ipn):
  Mercado Pago indica que IPN será discontinuado y que su firma recibida no
  puede validarse con la clave secreta.
- [Checkout Pro Orders — notificaciones](https://www.mercadopago.com.co/developers/en/docs/checkout-pro-orders/notifications):
  notificaciones firmadas, simulación y panel de monitoreo; corresponde al flujo
  Orders y no demuestra que el plugin Basic/IPN desplegado use ese protocolo.

### Matriz actualizada de aceptación

| Objetivo | Resultado | Evidencia/límite |
|---|---|---|
| Inspeccionar plugin y registro de endpoints | **PASS — análisis estático** | Ruta Woo API, elección IPN/Webhook, consultas API y cron identificados en el ZIP 8.11.0 verificado; no se ejecutó el paquete. |
| Identificar el intermediario del URL notificado | **BLOCKED** | Host `melisystems.com` reportado, sin atribución oficial ni evidencia de firma/forwarding. |
| Conciliar pedido #17 | **BLOCKED** | Woo lo mostró pendiente; pago aprobado viene del contexto reportado, no hubo consulta autenticada repetida ni ejecución nativa. |
| Recibir y autenticar notificaciones | **BLOCKED** | Sin Browser conectado, no hay evidencia de entrega; handler no verifica `x-signature`; el relay no está auditado. Basic Auth permanece sin cambios. |
| Recuperación automática | **FAIL — operativamente no demostrada** | WP-Cron deshabilitado; modo cron del plugin por defecto `no`; no se vio trabajo MP en Action Scheduler. No se habilitó cron. |
| Reintentos e idempotencia de pagos/reembolsos | **BLOCKED** | Hay defensas parciales en código; no se ejecutaron entregas repetidas, concurrencia, retorno tardío ni efectos HPOS/inventario. |
| Aprobado, rechazado, pendiente y cancelado | **BLOCKED** | No se crearon transacciones sandbox nuevas ni se disparó simulación oficial. |
| Reembolso total/parcial | **BLOCKED** | No se efectuó solicitud de reembolso ni se verificó notificación/dedupe. |
| Regresión Checkout Blocks/HPOS/E2E | **BLOCKED** | No hay corrida nueva con gateway habilitado; smoke local anterior mantenía gateways apagados. |
| Despliegue reproducible, rollback y AWS | **NOT RUN** | No se cambió runtime, Nginx, conectividad, QA Guard, despliegue ni recursos AWS. |
| PHP/Compose | **BLOCKED** | PHP no está en PATH y Docker Engine no está disponible; `scripts/test-payment-preview.php` no se pudo ejecutar. |

**Dictamen actualizado: NO-GO / sandbox E2E incompleto.** El paso que desbloquea
las operaciones no es enviar secretos por chat: se necesita acceso Browser QA
conectado o una evidencia sanitizada del API/panel que confirme la identidad de
la credencial activa y del vendedor; además, documentar la autenticación del
relay (o un receptor Webhook oficial verificable) y una vía de scheduler que
funcione con WP-Cron deshabilitado. Cuando vuelvan a estar disponibles, se puede
continuar con consulta autenticada, conciliación nativa y pruebas sandbox con
respaldo ya validado, sin marcar pedidos manualmente ni duplicar el reembolso.

## Dictamen histórico (antes de la activación)

**NO-GO / aceptación comercial bloqueada.** Se verificó el entorno QA y su
configuración visible mediante Browser, pero Mercado Pago no está instalado y no
hay un proveedor de pago configurado. No se completó ningún checkout, pedido,
pago ni llamada a proveedor. Este documento registra el bloqueo; no acredita un
E2E de sandbox.

## Alcance y entorno observado (baseline histórico)

- Destino autorizado: `https://qa.bakata.store` (solo QA).
- Browser: Chrome conectado; la sesión QA abrió WordPress Admin.
- La lista de plugins muestra WooCommerce **11.3.1**, WordPress **7.1.5**,
  Bakatá Core 0.8.0, Akismet 5.7.2 y Hello Dolly 1.7.2. Mercado Pago no figura
  entre los plugins instalados.
- WooCommerce → Ajustes → Pagos muestra la ubicación comercial Colombia y el
  encabezado “Payment providers”, sin proveedores listados. No hay una opción
  Mercado Pago ni un modo de pruebas que se pueda verificar.
- La lectura de `/wp-admin/plugin-install.php` respondió:
  “Sorry, you are not allowed to access this page.” No se intentó eludir ese
  control ni instalar archivos por otra vía.
- No se interactuó con la tienda de producción. No se modificaron opciones,
  credenciales, carrito, inventario, pedidos o estado del despliegue.
- El SHA que corre actualmente en QA no se pudo confirmar desde la interfaz
  observada.

### Evidencia Browser sanitizada

- [Plugins instalados](evidence/mercado-pago-qa-2026-12-04/plugins.png)
- [Pagos configurados en WooCommerce](evidence/mercado-pago-qa-2026-12-04/payment-settings.png)
- [Acceso denegado al instalador](evidence/mercado-pago-qa-2026-12-04/installer-denied.png)

Las capturas excluyen credenciales, tokens, datos de clientes y valores de
formularios.

## Revisión del paquete y las puertas BQI

La página oficial del directorio WordPress observada en Browser anuncia
**Mercado Pago payments for WooCommerce 8.11.0**, con WordPress 6.3+ y “tested
up to” 7.1.5. El paquete oficial previamente auditado y documentado en
[`payments-colombia.md`](payments-colombia.md) declara WooCommerce probado hasta
**11.0.1**; QA usa **11.3.1**. La declaración de HPOS y Blocks del plugin no
equivale a una prueba de esta combinación.

[`bqi-qa-infrastructure.md`](bqi-qa-infrastructure.md) requiere revisar versión
oficial compatible, instrucciones de sandbox, identidades de comprador y
vendedor, y firma/comportamiento de webhooks antes de instalar. También indica
que los cambios de archivos están restringidos y que la ruta de webhooks está
denegada por defecto. La sesión actual no tiene permiso para acceder al
instalador; por tanto, no instalé ni activé el plugin.

## Matriz de escenarios (baseline histórico)

| Escenario | Resultado | Evidencia / límite |
|---|---|---|
| Acceso Browser al QA y a WordPress Admin | **PASS** | Sesión QA activa; título y dominio identifican el entorno QA. |
| Confirmar plugins instalados | **PASS** | Lista visible: cuatro plugins; Mercado Pago ausente. No se inspeccionaron los dos plugins Must-Use. |
| Confirmar método de pago disponible | **FAIL — prerrequisito** | Ajustes de pagos no muestra proveedor alguno. |
| Instalar plugin desde la sesión actual | **BLOCKED** | WordPress rechaza el acceso al instalador. No se intentó otra vía. |
| Modo de pruebas del gateway | **BLOCKED** | No existe gateway Mercado Pago que permita verificarlo. |
| Navegación cliente, producto, carrito y checkout | **BLOCKED / no ejecutado** | Se detuvo antes de modificar el carrito o iniciar checkout al no existir gateway. |
| COP, descuentos, impuestos y envío en checkout | **BLOCKED / no ejecutado** | Requiere checkout QA utilizable con método de pago autorizado. |
| Aprobado, rechazado, pendiente, cancelado, abandono y reintento | **BLOCKED / no ejecutado** | No hubo sandbox/gateway; no se simularon pagos como si fueran reales. |
| Duplicados, recarga posterior al pago y estados de pedido | **BLOCKED / no ejecutado** | No se creó ningún pedido. |
| Escritorio/móvil y checkout clásico/Blocks | **BLOCKED / no ejecutado** | Sin gateway; no hay aceptación funcional de estos flujos. |
| Webhooks: firma, repetición, orden, idempotencia y conciliación | **BLOCKED / no ejecutado** | No hay integración instalada; BQI documenta la ruta de webhooks denegada por defecto. |
| HPOS, inventario, notificaciones y privacidad de logs | **BLOCKED / no ejecutado** | Sin transacción ni integración no se ejercitaron estos efectos. |
| Pago real o tráfico a producción | **NOT RUN** | Prohibido; no hubo acceso ni interacción con producción. |

## Pruebas locales y automatización

- El repositorio contiene `PaymentPreview`, un contrato **en memoria**, no un
  adaptador de Mercado Pago, no persiste recibos y no valida firmas ni muta
  pedidos. Su prueba es `scripts/test-payment-preview.php`.
- Esta prueba **no se pudo ejecutar** en esta sesión: `php` no está en PATH y el
  daemon Docker no está disponible (`docker` no pudo conectar con
  `dockerDesktopLinuxEngine`). El CI documenta la ejecución aislada con imagen
  PHP fijada; no se descargó ninguna imagen.
- `qa/package.json` fija Playwright 1.65.1 y los módulos locales existen, pero
  no se ejecutó Playwright contra el checkout: no hay gateway y no se debe
  presentar la cobertura de storefront como aceptación de pagos.
- El historial de `payments-colombia.md` contiene resultados previos de
  simulación; no se cuentan como pruebas ejecutadas en este informe.

## Resultado y siguiente paso seguro

No se encontró un defecto corregible en una integración de Mercado Pago: la
integración falta. La corrección no debe consistir en saltarse el permiso del
instalador o las restricciones BQI. Antes de reanudar se requiere que el
responsable de QA:

1. Autorice y habilite por el proceso BQI una instalación revisada en QA, luego
   de resolver/documentar la compatibilidad del plugin con WooCommerce 11.3.1.
2. Configure las credenciales **de prueba** en el mecanismo secreto aprobado,
   sin enviarlas por chat ni registrarlas; confirme que las identidades de
   vendedor y comprador son cuentas de prueba distintas.
3. Autorice por separado la ruta de notificación necesaria para el sandbox y
   defina cómo validar firma, duplicados y reconciliación.

Hasta que estas puertas estén cerradas, la decisión permanece **NO-GO para
Mercado Pago en QA**. No se creó un pedido, transacción ni despliegue. Este
informe y sus capturas se adjuntan como evidencia al PR #151 existente; no se
fusiona ni despliega.
