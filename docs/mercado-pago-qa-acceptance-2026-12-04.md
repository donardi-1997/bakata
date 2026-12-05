# Aceptación E2E de Mercado Pago en QA — 2026-12-04

> **Estado autoritativo — 2026-12-05 02:33 UTC:** prevalecen la matriz vigente
> y los Addenda 6–12; los Addenda 1–5 son snapshots históricos. #17 fue
> reembolsado totalmente y #18 recibió un pago aprobado recuperado
> automáticamente por preferencia aunque empezó sin payment ID; repetir el
> timer no duplicó inventario. #18 también tiene un reembolso parcial de
> `1000 COP`, confirmado por API sin reposición de stock. Las pruebas nuevas
> verificaron #22 cancelado sin merchant order/pago, #23 rechazado
> (`cc_rejected_max_attempts`) y #24 `in_process/pending_contingency`, sin fecha
> de pago. El API confirma el vendedor `test_user`, la app y el ID esperado del
> comprador; Checkout Pro mostró el entorno `Test`. WordPress permanece en la
> red de egreso QA con prioridad 1; DB/CLI siguen privadas, el bloqueo de
> metadata y Basic Auth están activos. La eliminación nativa de carrito recibió
> HTTP 207; un reintento obsoleto fue rechazado con 403 y el carrito quedó vacío
> tras recarga. La concurrencia real no quedó demostrada porque los clics
> simultáneos no generaron tráfico capturable. Callback/relay, invalidación
> independiente de la contraseña DB anterior y bootstrap/restauración siguen
> bloqueados. **NO-GO** para E2E
> completo.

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

- Evidencia posterior del comprador: el usuario confirmó mediante una captura
  que la cuenta de pruebas corresponde al User ID `3898725542`. Esto corrige la
  lectura preliminar del menú, cuyo handle visible no era el ID oficial. La
  consulta API pública autenticada del ID devolvió HTTP 200 y el mismo ID
  (`site_id=MCO`, cuenta activa); no devolvió la etiqueta `test_user`. La
  pantalla sandbox muestra el selector “Test”. No se transcribieron correo,
  contraseña, código de verificación ni otros secretos de la captura.
- La preferencia de #18 seguía pendiente y sin payment ID en WooCommerce al
  momento de este snapshot. Su finalización sandbox y el estado posterior del
  pedido se registran en el Addendum 5.
- Consulta read-only desde el contenedor QA:
  `{"environment":"staging","site":"https://qa.bakata.store","id":18,"status":"pending","gateway":"woo-mercado-pago-basic","total":59900,"currency":"COP","payment_ids":"","refunds":0}`.
  El acceso API falló antes de reconectar la red externa autorizada de QA
  (`cURL error 6`, DNS); ese resultado fue corregido y revalidado después según
  el Addendum 5.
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
- Este snapshot precede la restauración de `bakata-qa-egress` y el pago sandbox
  real descritos en el Addendum 5. No hubo callback sintético ni webhook
  falsificado.

## Addendum 5: egreso QA, compra sandbox #18, recuperación y Checkout Blocks

### Red y preflight

- Antes del cambio, `bakata-qa-egress` ya existía como bridge externo,
  `internal=false`, sin contenedores; WordPress solo estaba en
  `bakata-lightsail-qa_qa_private` (`internal=true`). Se creó respaldo
  root-only de Compose e inspecciones en
  `/var/backups/bakata-qa/mp-egress-20261204T200555Z` (directorio modo `0700`).
- Se reconectó únicamente WordPress a la red existente con `gw_priority=1`.
  Inspección Docker mostró la dirección de gateway `172.18.0.1`; MariaDB siguió
  solo en `qa_private`. WordPress resolvió `api.mercadopago.com`, mientras la
  resolución desde MariaDB falló. No se creó una red ni un recurso AWS.
- El API autenticado `/users/me` devolvió HTTP 200: seller `3898725550`,
  etiqueta `test_user`. El ID de aplicación extraído localmente del token
  efectivo, sin imprimirlo, coincide con `6096362535288103`; el plugin oficial
  documenta ese segmento del token como `application_id`. La respuesta de la
  preferencia omite `application_id`, por lo que no se atribuye ese campo a la
  preferencia.
- El API autenticado `/users/3898725542` devolvió HTTP 200 y el mismo ID; no
  devolvió etiqueta `test_user`. La confirmación de comprador de prueba se basa
  en la captura confirmada por el usuario y en la sesión Checkout “Test”; no se
  guardó ni reprodujo ningún secreto de la captura.
- La política activa del QA Guard pasó comprobaciones: API Mercado Pago
  accesible con `redirection=0`, `sslverify=true`; `api.dropi.co` y otro host
  externo devuelven `qa_offline`; `wp_mail()` devuelve `false`; el único
  gateway disponible es `woo-mercado-pago-basic`. Basic Auth permaneció activo:
  HTTPS anónimo respondió 401, validación TLS `0`.
- Se validó con `docker compose config` el Compose exacto del worktree y su
  topología: WordPress en `qa_private` + `bakata-qa-egress` con prioridad de
  gateway 1; DB y CLI solo en `qa_private`. Después se creó y eliminó un
  proyecto Compose desechable con la imagen WordPress fijada, ambas redes
  externas existentes, IP privada libre, `/var/www/html` en tmpfs, sin volumen
  persistente ni puerto publicado. El contenedor resolvió el host MP; cURL
  obtuvo TLS verify `0`, sin seguir redirects, y HTTP 403 anónimo esperado; el
  socket TCP a metadata quedó bloqueado. El `down` retiró el probe. El servicio
  WordPress/DB activo no se recreó; el bootstrap full candidato no se ejecutó.
- El primer probe previo a instalar el filtro había alcanzado el socket
  `169.254.169.254:80`; solo abrió/cerró TCP, sin petición HTTP ni lectura de
  datos. Antes de mitigarlo se respaldaron reglas, inspecciones y red bajo
  `/var/backups/bakata-qa/mp-egress-guard-20261204T2044Z` (root-only). El
  guard ahora está instalado/enabled/active como oneshot systemd
  `bakata-qa-metadata-egress-guard.service`, `PartOf=docker.service`; reglas
  idempotentes `DOCKER-USER` limitadas a `br-f961e8c5c66b` descartan
  `169.254.0.0/16` de/a solo el bridge de salida QA. WordPress conserva API
  MP: `/users/me` autenticado devolvió HTTP 200 tras el filtro; la DB sigue
  solo en la red interna. No se reinició Docker ni los servicios activos.
- El instalador, unidad y prueba offline del filtro están en este worktree. El
  servicio se instaló manualmente con backup y su verificación de repetición no
  duplicó reglas. El bootstrap del repositorio mantiene checks cerrados y
  requiere aprobación exacta + host candidato vacío; no se usó para alterar la
  QA activa. Rollback disponible: retirar solo las dos reglas exactas, parar y
  deshabilitar esa unidad; no vaciar tablas de Docker/firewall.

### Pago real de sandbox

- Se recuperó la `sandbox_init_point` de la preferencia persistida de #18, sin
  crear otra orden ni volver a enviar Place Order. En la pantalla final se
  observaron “Test”, producto `[QA] Organizador sintético`, `59.900 COP` y Visa
  oficial de prueba terminada en `6260`. Se pulsó **Pagar una sola vez**.
- Mercado Pago mostró “Tu pago ya se acreditó”, operación `193362899780`.
  API `/v1/payments/193362899780` devolvió HTTP 200, `approved/accredited`,
  collector correcto, referencia `WCQA-18`, `59900 COP`, reembolsado `0`.
  `live_mode` no se usó para clasificar el entorno. Merchant order API devolvió
  un resultado `closed/paid` con la misma preferencia, vendedor, referencia e
  importe, y un solo pago aprobado `193362899780`.
- La redirección de retorno automática hacia `qa.bakata.store` fue bloqueada
  por la allowlist de la pestaña Browser (no por QA/Nginx). El preflight Woo
  CRUD posterior confirmó #18 `pending`, sin payment ID ni fecha de pago,
  stock sintético 10 y cero reembolsos. Por tanto, el callback/retorno no
  concilió Woo automáticamente.

### Recuperación automática incorporada

- El código 8.11.0 confirma que
  `syncPendingStatusOrders()` no selecciona un pedido sin
  `_Mercado_Pago_Payment_IDs`; el nativo `PaymentReconciliation` sí soporta
  búsquedas de preferencia antes de cancelar, pero no dispone de una tarea
  periódica general para un retorno ausente.
- Se añadió al Bakatá Core un worker QA de cinco minutos y un adaptador MU
  limitado a `staging` + `https://qa.bakata.store`. Solo toma pedidos pendientes
  del gateway, con productos `QA-SYN-*`, sin payment ID y preferencia
  persistida. Revalida seller `test_user` y app esperada, una sola merchant
  order/pago aprobado, seller, referencia, preferencia, monto, moneda y cero
  reembolso. Usa TLS verificado/redirecciones desactivadas, reintentos acotados
  y lock por pedido; únicamente escribe el ID vía Woo CRUD y delega estado,
  fecha e inventario a `syncOrderStatus()` oficial. No asigna estados a mano,
  no envía correo ni llama Dropi.
- La validación pura de correlación pasó un positivo y diez mutaciones negativas
  (seller, referencia, importe, moneda, estado, reembolso, app/preferencia,
  duplicado, monto merchant). Ambos archivos pasaron PHP lint. Tras backup
  root-only `/var/backups/bakata-qa/mp-pref-recovery-20261204T2038Z`, se
  instalaron solamente esos dos archivos nuevos; no se reinició WordPress ni se
  tocó directamente la base. El hook quedó registrado y su evento vencido fue
  ejecutado por el timer, no manualmente.
- A las `20:41:54 UTC`, `bakata-lightsail-qa-wp-cron.service` terminó
  `Result=success`, `ExecMainStatus=0`. WooCommerce CRUD verificó #18
  `pending→processing`, payment ID `193362899780`, fecha de pago
  `2026-12-04 15:41:56 -05:00` (`20:41:56 UTC`), `_order_stock_reduced=true`,
  SKU `QA-SYN-001` stock `10→9`, reembolsos `0`, y un intento de recuperación.
  El API seguía `approved`, `59900 COP`, `WCQA-18`, `amount_refunded=0`. La
  latencia desde `date_approved=20:22:32 UTC` fue **19 min 24 s**. No se llamó
  manualmente a `syncOrderStatus()` ni se escribió directamente el estado.
- El campo CRUD `transaction_id` de Woo sigue vacío aunque la metadata nativa
  `_Mercado_Pago_Payment_IDs` contiene el ID y el pedido quedó pagado; se deja
  como riesgo de presentación a revisar, no como prueba de fallo de la
  conciliación por estado/inventario.
- En una ejecución posterior del timer, el servicio terminó otra vez
  `Result=success`. El pedido siguió `processing`, con el mismo payment ID y
  fecha, `_order_stock_reduced=true`, un solo intento del worker, stock 9 y cero
  reembolsos. No se repitió la mutación ni se invocó el reconciliador a mano.

### Limpieza del carrito Blocks y reintentos

- En la sesión Browser autenticada se añadió al carrito solo el producto
  sintético `QA-SYN-003`; después de eliminarlo con el botón nativo, el carrito
  quedó vacío. En una repetición con `QA-SYN-001`, el Checkout Blocks real envió
  `POST /wp-json/wc/store/v1/batch?_locale=site` y recibió HTTP `207
  Multi-Status`; el navegador mostró el carrito vacío. No se capturaron bodies,
  nonce ni cookies en la evidencia.
- Se interceptó temporalmente la operación exacta solo en esa página QA para
  emitir dos solicitudes concurrentes idénticas y un reintento secuencial.
  Estados HTTP: `207, 403, 403`; la primera eliminación terminó, las
  duplicadas/reintento se rechazaron al no existir ya el artículo y el carrito
  permaneció vacío. La prueba no creó pedidos ni redujo/restituyó stock. Woo
  CRUD posterior mantuvo `QA-SYN-001` en 9 para el pago #18 y los otros SKU en
  su inventario previo.
- El runtime activo admite únicamente el batch observado de un solo
  `POST /wc/store/v1/cart/remove-item`; exige JSON estricto sin claves
  duplicadas, nonce Store API válido, sesión Woo activa, artículo presente y
  pertenencia a IDs QA sintéticos, y deja correr las validaciones nativas del
  endpoint interior. Otros writes continúan denegados. La eliminación positiva,
  rechazo concurrente y reintento son **PASS en runtime QA**; el código
  runtime `qa-guard.php`/`00-qa-cart-remove-batch.php` sigue modificado/no
  versionado en el candidato remoto y difiere del guard del PR. No se copió ni
  se sobrescribió para no interferir con ese trabajo pendiente de revisión.

### Notificaciones nativas y relay

- En Mercado Pago WooCommerce 8.11.0, `BasicGateway` registra el handler nativo
  `?wc-api=WC_WooMercadoPago_Basic_Gateway`. Para `type=payment`, el handler
  obtiene el pago consultando `/v1/payments/{id}` con el bearer del vendedor y
  usa el `external_reference` devuelto por esa API para localizar el pedido.
  Esto no implementa verificación de firma entrante; tampoco se considera
  suficiente para abrir públicamente el endpoint sin revisar el handler y sus
  límites de abuso/logging.
- La ruta exacta del handler respondió HTTP `401` anónimo con TLS verificado
  (`ssl_verify_result=0`), consistente con Basic Auth activo. No se envió una
  notificación sintética ni se desactivó Basic Auth. Por tanto, un callback
  real a esta URL no puede atravesar la autenticación actual.
- La preferencia de #18 incluye como `notification_url`
  `https://eplatforms-core-notification.melisystems.com/v1/notification/merchant-order`.
  No hay contrato verificable de identidad del relay, autenticación, firma,
  redelivery ni forwarding al endpoint Woo; no se contactó ese host ni se le
  enviaron datos. **BLOCKED** hasta confirmación y evidencia del propietario/
  proveedor.

### Credencial DB e higiene de artefactos

- La credencial DB vigente autentica a MariaDB (`SELECT 1`). El escáner comparó
  los secretos de entorno efectivos, sin mostrarlos, contra logs de WP/DB,
  journal systemd y archivos del candidato: cero coincidencias. Los backups
  con configuración/inspecciones que contienen secretos continúan root-only,
  archivos `0600`, directorios `0700`; nada se añadió al repo.
- No se halló una copia **pre-rotación** de `store.env` para probar el password
  anterior. La única copia dentro de
  `db-credential-rotation-20261204T183608Z` tiene mtime posterior al archivo
  actual y contiene la misma credencial actual, por lo que no es una evidencia
  válida de invalidación previa. La credencial actual funciona; la
  invalidación del valor anterior no puede revalidarse de forma independiente
  y queda **BLOCKED** (no se recuperó ni imprimió el valor anterior).

### Matriz de aceptación vigente (actualizada 2026-12-05 01:40 UTC)

| Objetivo | Estado a este snapshot (01:40 UTC) | Evidencia/límite |
|---|---|---|
| Egreso solo WordPress + DB privada y metadata bloqueada | **PASS** | Compose con red externa existente; solo WP con prioridad 1, MariaDB/CLI solo `qa_private`; DNS/TLS/API MP HTTPS 200 con `sslverify=true`, `redirection=0`; metadata bloqueada tras deploy y rollback. |
| Compose, despliegue y rollback controlados | **PASS — wrapper versionado + rollback live** | Addendum 10: preflight, respaldo automático root-only, recreación solo WP, rollback real con gate `0`; redes, DB y volúmenes preservados; redeploy final con gate `1`. Bootstrap y restauración de datos siguen pendientes. |
| Seller/app/buyer preflight | **PASS API; buyer Browser BLOCKED** | Seller `/users/me` test_user, app configurada y `/users/{buyer}` ID coinciden; perfil MP abierto en Browser muestra otra identidad test-user y no acredita el ID comprador esperado. |
| Pago nuevo sandbox #18 | **PASS — API aprobada** | `193362899780`, `approved/accredited`, `59900 COP`, `WCQA-18`, merchant order cerrado. |
| Recuperación automática por preferencia sin payment ID | **PASS — ejecución + repetición** | Timer hizo `pending→processing`; estado/fecha/stock por reconciliación oficial; segundo timer no duplicó la mutación. Latencia 19m24s. |
| QA Guard/permiso explícito | **PASS — runtime + contratos** | El proceso final tiene flag `1`; rollback live lo dejó en `0` y el redeploy restauró `1`. Contratos offline cubren ausente/`0`/`1` y denegación en modo producción con `1`. |
| Checkout Blocks: update-customer y limpieza | **PASS — regresión nativa básica** | Batch de cliente: HTTP outer 207 con operación interna 200; `cart/remove-item` desde la interfaz: outer 207 y carrito vacío persistente tras reload. No se llamó a Store API directamente, ni se pulsó Place Order. Idempotencia concurrente completa no revalidada en esta sesión. |
| Callback/relay autenticado | **BLOCKED** | Ruta nativa registrada; solicitud anónima al endpoint Woo 401 por Basic Auth. No se verificó firma/autenticación de un callback real ni el contrato del relay. |
| Reembolso parcial sandbox #18 | **PASS — un caso** | Woo #21 y API reembolso `3599984513`, `1000 COP`, aprobado; pedido `processing`, stock 9, sin reposición. Solo una mutación; no se verificó aún repetición por timer. |
| Rechazo/pendiente/cancelación | **BLOCKED — identidad buyer Browser** | No se inició checkout de pago ni se pulsó Pagar porque la cuenta MP activa no se pudo verificar como buyer test ID esperado. |
| Credencial DB anterior invalidada | **BLOCKED** | Credencial actual autentica y no aparece en logs/árbol candidato; no hay artefacto pre-rotación válido para probar la contraseña anterior. |
| E2E completo/aceptación comercial | **BLOCKED / NO-GO** | Pago #18/recuperación son históricos; regresión básica Blocks pasó pero faltan concurrencia/idempotencia tras rollout, escenarios rechazo/pendiente/cancelación, callback/relay autenticados y ensayo bootstrap/restauración. No fusionar. |

## Addendum 6: reembolso parcial sandbox de #18

- Preflight de solo lectura inmediatamente antes de la mutación confirmó
  `/users/me` HTTP 200 como seller `3898725550` con etiqueta `test_user`; el
  pago `193362899780` seguía `approved`, referencia `WCQA-18`, `59900 COP` y
  reembolsado `0`; #18 estaba `processing`, con fecha de pago, cero reembolsos,
  `_order_stock_reduced=true`, stock `QA-SYN-001=9` y soporte `refunds` del
  gateway oficial.
- La llamada a `wc_create_refund()` desde PHP CLI (sin sesión admin autenticada)
  devolvió un error genérico; no se determinó una causa más específica. Una
  lectura REST de Woo confirmó cero reembolsos; el POST REST
  administrativo con `api_refund=true`/`api_restock=false` quedó bloqueado por
  el QA Guard (`qa_rest_write_disabled`). Ninguna ruta REST/CLI se reintentó ni
  se usó para eludir el guard.
- Con `qa-admin`, se usó el formulario de reembolso nativo de WooCommerce sobre
  #18, con importe `1000 COP`, motivo sintético y la casilla **Restock refunded
  items** desmarcada. Tras el diálogo explícito de confirmación, el botón nativo
  **Refund via Mercado Pago - Checkout Pro** invocó el gateway oficial 8.11.0;
  no se llamó directamente a un endpoint de reembolso ni se cambió el estado
  del pedido. Se registró una sola devolución Woo `#21`.
- La lectura autenticada posterior de la API respondió HTTP 200 con el pago
  todavía `approved`, `transaction_amount_refunded=1000` y un reembolso
  `3599984513` de `1000 COP`, estado `approved`. WooCommerce CRUD/HPOS confirmó
  un único reembolso local por `1000 COP`, `refunded_payment=true`; #18
  permaneció `processing`, la fecha de pago no cambió, el marcador de stock
  siguió activo y el inventario permaneció en 9 (sin reposición). **Reembolso
  parcial sandbox y no-restock: PASS.**
- El worker periódico no se ejecutó manualmente para esta prueba; el último
  trigger observado del timer fue `22:01:45 UTC`, anterior a la devolución. No
  se afirma una comprobación post-reembolso por timer ni idempotencia del evento
  de devolución más allá de la única mutación confirmada en API y Woo.

## Addendum 7: intento de regresión de estados Checkout Blocks bloqueado

- Se reabrió el producto sintético `[QA] Lámpara sintética` (SKU
  `QA-SYN-003`, inventario 10). El botón nativo **Add to cart** envió un POST
  del formulario HTML del producto y recibió HTTP 302; tras la redirección, la
  interfaz confirmó que el artículo estaba en el carrito. No era una operación
  `POST /wc/store/v1/cart`, por lo que la captura anterior filtrada a Store API
  no podía observarla.
- Se avanzó por la interfaz normal al Checkout Blocks y se rellenaron solo
  datos sintéticos. Antes de pulsar **Place Order**, el checkout mostró
  `REST writes disabled in QA` al actualizar los datos. No se creó un pedido ni
  preferencia nuevos, no se abrió Mercado Pago y no se introdujeron datos de
  pago. No se llamó directamente a Store API ni se eludió el guard.
- El carrito se vació después con el botón nativo de quitar artículo. Woo CRUD
  posterior no mostró ningún pedido nuevo: los pedidos recientes continuaron
  siendo #18 `processing`, #17 `refunded`, #16 `pending` y #15/#14
  `cancelled`; el stock de `QA-SYN-003` seguía en 10. No se exponen datos de
  contacto del formulario sintético.
- La creación de un checkout de prueba para estados rechazado/pendiente/
  cancelado queda **BLOCKED** hasta revisar y versionar con el propietario la
  regla de escritura del QA Guard. La ejecución por el formulario nativo
  `Add to cart` no requiere Store API; no se cambiará el checkout ni el guard
  remoto de forma unilateral.

## Addendum 8: egress persistente y diagnóstico Store API — 2026-12-04 22:58 UTC

- La inspección de solo lectura encontró que el contenedor WP activo tenía
  conectada manualmente la red externa `bakata-qa-egress`, pero el Compose en
  `/opt/bakata-qa/candidate` no la declaraba. El Compose del PR sí tenía el
  cambio correcto; se sincronizó solo ese archivo en el candidato runtime, sin
  tocar los demás cambios locales del host.
- Antes de recrear se adquirió `/run/lock/bakata-lightsail-qa.lock` y se creó
  respaldo root-only en
  `/var/backups/bakata-qa/compose-egress-recreate-20261204T225830Z`
  (directorio `0700`, archivos `0600`), con el Compose previo e inspecciones
  sanitizadas. No se hizo dump de DB: el servicio DB no se recreó ni se modificó.
- `docker compose --profile bootstrap config` validó la definición: WP solo
  agrega la red externa ya existente con `gw_priority=1`; DB y CLI permanecen
  en `qa_private`. Después se recreó únicamente WP. Su volumen persistente se
  mantuvo, la DB conservó su ID, la red conservó su ID y quedó conectada solo a
  WP. El Compose runtime tiene SHA-256
  `a5b7af7f9bdd315c5019c0518870f89818902e00dd8da19388020dde7a8adc18`, igual al
  archivo versionado tras normalizar finales de línea.
- Luego de la recreación, la API HTTP de WordPress consultó
  `https://api.mercadopago.com/users/me` con redirection desactivado y
  verificación TLS activa: HTTP 200, seller `3898725550`, `site_id=MCO`,
  etiqueta `test_user`; el ID de aplicación configurado coincidió con
  `6096362535288103`. No se imprimió ni guardó la credencial. Metadata siguió
  inaccesible por TCP; el servicio guard estuvo activo y la portada QA siguió
  respondiendo 401 anónimo (Basic Auth). El timer de WP-Cron permaneció activo.
- Los fallos anteriores de preflight ejercitaron el rollback automático:
  restauraron el Compose anterior y preservaron el attach manual, sin tocar DB.
  No se reejecutaron pagos aprobados ni se pulsó Place Order.
- Una captura de red al rellenar solo datos sintéticos confirmó la causa
  concreta del bloqueo: `POST /wp-json/wc/store/v1/batch` devolvió 403; el
  cuerpo observado contenía una única operación `POST
  /wc/store/v1/cart/update-customer`. No se intentó permitir el batch ni cambiar
  el QA Guard en este paso; queda pendiente una excepción mínima que preserve
  las validaciones nativas de WooCommerce y pruebas negativas correspondientes.
- **Resultado:** egress persistente/recreación de WordPress **PASS**.
  Checkout States **BLOCKED** hasta versionar y probar el guard. La aceptación
  E2E sigue **NO-GO**.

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
| Reintentos e idempotencia de pagos/reembolsos | **BLOCKED** | La idempotencia histórica #17 y el worker #18 se revalidan en Addendum 5; sigue pendiente la matriz de eventos de pago/reembolso y callbacks. |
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

## Addendum 9: QA Guard explícito y recreación de WordPress — 2026-12-04 23:53 UTC

- El commit `8b6eeec` versiona el guard observado en el candidato y una bandera
  de consentimiento específica del runtime: `BQI_QA_MP_SANDBOX_APPROVED`.
  Compose la inyecta solo al servicio WordPress y su valor predeterminado es
  `0`; el CLI de bootstrap no la recibe. El guard requiere además entorno
  `staging`, `siteurl` QA exacto, marcador de vendedor de prueba, app esperada
  y la credencial seleccionada no vacía. No se versiona token ni hash de
  credencial. `/etc/bakata-qa/store.env` no fue modificado con esta bandera.
- Contratos offline ejecutados en PHP 8.2: variable ausente (**542 PASS**),
  valor `0` (**542 PASS**) y valor `1` (**548 PASS**). Con `1`, los contratos
  fijan `production` y verifican que se nieguen pasarela, pedido sintético y
  batch; no se tocó ni se desplegó en producción. Compose pasó 17 mutaciones
  negativas, incluidas bandera activa en WordPress/CLI y ambiente no-staging.
  GitHub Actions `offline` pasó para `8b6eeec` (run `47448164834`).
- Se adquirió `/run/lock/bakata-lightsail-qa.lock`; el primer intento tuvo un
  falso negativo de la comprobación posterior porque el API representa el
  marcador `test_user` en `tags[]`, no en un booleano raíz. El wrapper revirtió
  automáticamente los archivos y recreó solo WordPress. Se corrigió el
  verificador para aceptar el marcador observado, sin guardar/imprimir el
  cuerpo de API, y el siguiente intento pasó. El rollback inicial dejó DB,
  volumen y redes sin cambios.
- El respaldo root-only final es
  `/var/backups/bakata-qa/mp-qa-guard-rollout-20261204T235352Z609735318`
  (directorio `0700`, archivos `0600`), con Compose, guard, helper y evidencia
  sanitizada anterior/posterior. Se desplegaron los archivos del commit exacto
  y se recreó únicamente WordPress con `BQI_QA_MP_SANDBOX_APPROVED=1` explícito
  en el comando Compose. La verificación cambió el ID de WP; MariaDB conservó
  su ID y no se consultó ni modificó la base directamente. El volumen nombrado
  `bakata-lightsail-qa_wp_data` y los IDs de ambas redes permanecieron iguales.
  Los SHA-256 Linux del runtime coinciden con Compose (`2f765cb8…346cf36`),
  QA Guard (`6246905a…f5ff30a`) y helper (`03ac91c0…37e8765`) archivados desde
  el commit.
- **Permiso después de recrear WP — PASS:** el proceso WordPress tuvo la
  bandera `1`, `bqi_qa_mp_sandbox_enabled()` devolvió true en `staging` y el
  filtro expuso únicamente `woo-mercado-pago-basic`. En el mismo contenedor se
  ejecutó un probe separado con la variable removida: el gate fue false, no
  hubo pasarelas y `POST /wc/store/v1/batch` se rechazó con 403. El runtime
  conserva `1` en el contenedor actual; una recreación Compose futura sin el
  override explícito vuelve al default `0` (fail-closed). No se pulsó Place
  Order ni se creó un pedido durante este rollout.
- Tras la recreación, `/users/me` por HTTPS desde la API HTTP de WordPress
  respondió 200: seller `3898725550`, `site_id=MCO`, marcador `test_user`
  reconocido y app configurada coincidente; `sslverify=true`,
  `redirection=0`. TCP a metadata siguió bloqueado, Basic Auth anónimo siguió
  en 401, MariaDB quedó solo en `qa_private` y el timer existente continuó
  activo.
- **Alcance:** quedan por repetir en navegador el checkout Blocks y su limpieza
  nativa concurrente/idempotente después de este despliegue; no se iniciaron
  checkout ni escenarios rechazado/pendiente/cancelado en este Addendum. El
  callback/relay sin autenticación probada, invalidación verificable de la
  contraseña DB anterior, bootstrap limpio y restauración de datos siguen
  **BLOCKED**. El resultado no constituye aceptación E2E.

## Addendum 10: wrapper Compose versionado, rollback y egress persistente — 2026-12-05 01:17 UTC

- Se versionó `scripts/bqi-lightsail-compose.sh`, su manifiesto de hashes
  `infra/bqi-lightsail/runtime-manifest.json` y los contratos offline. El
  wrapper centraliza todas las llamadas Compose con `env -i`; suministra
  `QA_FIXTURES_DIR=/opt/bakata-qa/fixtures` y aprobación explícita por
  invocación, nunca desde `store.env` ni exports heredados. `deploy` crea un
  respaldo root-only automáticamente; `rollback BACKUP_DIR` reutiliza el
  preflight de variables/rutas, perfiles, permisos, hashes, configuración y
  red. No modifica ni recrea DB o el perfil `bootstrap`.
- El preflight valida claves requeridas de `store.env` (sin mostrar valores,
  modo `0600`), rutas canónicas root-owned, fixtures, backups, hashes SHA-256
  normalizados a LF, Compose con flag `0` y `1`, servicios default
  (`db`,`wordpress`) y perfil `bootstrap` (`cli`,`db`,`wordpress`). El
  validador fija egress externo ya existente solo para WP con
  `gw_priority: 1`, DB/CLI solo `qa_private`, volúmenes/bind mounts esperados y
  cero puertos publicados. También verifica Basic Auth, metadata, imágenes y
  topología runtime antes del deploy.
- El primer preflight encontró la ruta Docker del subnet QA como solapamiento.
  No modificó contenedores ni datos. Se corrigió para admitir solo la ruta
  exacta `172.29.240.0/24` asociada al bridge de la red privada inspeccionada;
  cualquier ruta/bridge adicional se rechaza. El preflight final pasó en QA
  con Compose `2.40.3`.
- Respaldos de puesta en sitio de herramientas:
  `/var/backups/bakata-qa/bqi-compose-wrapper-stage-20261205T011224Z` conserva
  el validador anterior y
  `/var/backups/bakata-qa/bqi-compose-wrapper-upgrade-20261205T011438Z`
  conserva wrapper/manifiesto previos. Ambos son root-only. No se sobrescribió
  código local no relacionado del candidato.
- El deploy final por el wrapper se guardó en
  `/var/backups/bakata-qa/bqi-compose-deploy-20261205T011644Z-eSzdhk`
  (directorio `0700`; archivos de configuración/runtime `0600`). Solo cambió
  el ID de WordPress. MariaDB conservó ID, salud, volumen y red privada; los
  volúmenes y IDs de redes no cambiaron; `bakata-qa-egress` no se duplicó y
  quedó adjunta solo a WP con prioridad 1. El rollback real usó
  `/var/backups/bakata-qa/bqi-compose-deploy-20261205T011506Z-IHOQvx` y pasó
  con gate `0`; preservó DB, redes y volúmenes. El redeploy final reinyectó
  `1` explícitamente. `store.env` sigue sin la bandera.
- Tras el deploy final, `/users/me` respondió HTTP 200 desde `wp_remote_get`
  sobre HTTPS con `redirection=0`, `sslverify=true`: seller esperado,
  `site_id=MCO` y `test_user` coincidieron; la aplicación configurada y el ID
  devuelto por la API para el buyer esperado coincidieron. No se guardó ni se
  imprimió token o cuerpo personal. Esta API no demuestra la identidad de la
  sesión de navegador.
- Postflight: WordPress `running`, MariaDB `healthy` y privada, metadata TCP
  bloqueado, portada anónima HTTP 401, timer cron y
  `bakata-qa-metadata-egress-guard.service` activos. PHP lint de ambos MU
  plugins pasó; timer `Result=success`, `ExecMainStatus=0`. GitHub Actions
  `offline` pasó para `f3f358c` (run `47459630065`) y `ee112dd`
  (run `47459998930`).
- No se hizo compra nueva ni se pulsó Place Order; el pago #18 y su
  recuperación automática por preferencia son evidencia histórica y no se
  repitieron. La regresión del batch nativo Blocks y la identidad de la sesión
  buyer siguen **BLOCKED** hasta autenticación manual en Browser con Basic
  Auth; no compartir credenciales por chat. Rechazo/pendiente/cancelación,
  callback/firma/relay, invalidación independiente de la contraseña DB
  anterior y bootstrap/restauración de datos siguen **BLOCKED**. No se declara
  E2E PASS.

## Addendum 11: regresión Blocks y revisión de notificaciones/seguridad — 2026-12-05 01:40 UTC

- Tras autenticación Basic Auth manual, la sesión Browser de QA mostró
  `qa-admin`. Se añadió una unidad de `QA-SYN-003` por el formulario nativo del
  producto y se abrió Checkout Blocks; Mercado Pago era el método seleccionado.
  Se actualizó únicamente el email del fixture a un dominio `.invalid`, sin
  pulsar Place Order. `POST /wp-json/wc/store/v1/batch?_locale=site` devolvió
  HTTP `207`; la única operación interior `cart/update-customer` respondió
  HTTP `200`, sin error Store API. No se ejecutó el endpoint de checkout.
- La limpieza se hizo luego con el botón nativo `Remove` del carrito. La
  solicitud batch devolvió HTTP `207`; la interfaz mostró carrito vacío y
  permaneció vacío tras recarga. WooCommerce HPOS Admin seguía mostrando #18
  como pedido más reciente (`processing`); no apareció pedido nuevo. No se
  modificó el guard/runtime ni se llamó Store API directamente.
- Dos clics simultáneos desde dos pestañas quedaron **inconclusos**: ambas
  pestañas conservaron visualmente el artículo y la captura no registró una
  solicitud de eliminación. No se cuentan como prueba de concurrencia. La
  eliminación posterior, con un solo clic nativo y captura completa, sí
  terminó correctamente. Por tanto, la operación básica Blocks pasó en vivo;
  concurrencia e idempotencia de reintentos post-deploy permanecen
  **BLOCKED/PENDING**. No se pulsó Place Order, Pagar ni hubo pago, pedido,
  reembolso o cambio de stock asociado a esta regresión.
- El perfil Mercado Pago abierto en Browser continuó mostrando una identidad
  `test_user` distinta de la que el preflight API identifica como buyer
  esperado; la pantalla no proporcionó ID oficial que permita correlacionar la
  sesión. El preflight de API anterior (seller/app/buyer esperado) no prueba la
  identidad de esa sesión. No se inició flujo de pago; rechazo/pendiente/
  cancelación esperan que Browser autentique el buyer test ID previsto. No
  compartir credenciales por chat.
- Revisión de notificaciones: se conserva Basic Auth; la ruta callback nativa
  ya observada anónimamente devuelve HTTP 401. No se envió callback de prueba,
  no se desactivó Basic Auth, no se abrió un receptor y no se contactó al relay
  `eplatforms-core-notification.melisystems.com`. Firma/autenticación real,
  reentrega y contrato del relay siguen **BLOCKED**; continuar por recuperación
  API/timer.
- Postflight de solo lectura: WP seguía `running`; el timer
  `bakata-lightsail-qa-wp-cron.timer` y
  `bakata-qa-metadata-egress-guard.service` estaban activos; la última unidad
  cron terminó `Result=success`, `ExecMainStatus=0` a `01:38:27 UTC`. El scan
  limitado de logs no encontró evidencia de callback/relay; apareció un warning
  PHP por definición duplicada de `WP_DEBUG` al visitar ajustes de MP. No se
  cambió Compose ni se recreó WP solo para suprimir ese warning. Ningún log o
  captura con credenciales se añadió al repo.
- **Resultado:** update-customer y limpieza básica Checkout Blocks **PASS**;
  prueba post-deploy de concurrencia/reintento, pagos de rechazo/pendiente/
  cancelación, callback/relay autenticados y validación independiente del
  password DB anterior **BLOCKED/PENDING**. CI pendiente de repetir para el
  commit documental; PR #156 permanece draft y no se declara aceptación E2E.

## Addendum 12: estados de pago y reintento nativo de carrito — 2026-12-05 02:33 UTC

### Preflight y respaldo

- El worktree de PR #156 estaba limpio en `8a6962e`. El preflight remoto
  `scripts/bqi-lightsail-compose.sh preflight` terminó `PASS` sin desplegar;
  su SHA normalizado de Compose (`e37b23e9…b13826742`) coincide con el archivo
  versionado en ese HEAD. La salida `approval=0` corresponde al preflight y no
  alteró el consentimiento del contenedor en ejecución.
- La inspección actual confirmó WordPress `running` en `qa_private` y en la red
  externa existente `bakata-qa-egress`, `gw-priority=1`; esa red tiene un solo
  miembro, WordPress. MariaDB está únicamente en `qa_private`, y no resuelve el
  host del proveedor. El servicio guard de metadata está activo y una conexión
  TCP desde WordPress a `169.254.169.254:80` quedó bloqueada.
- Antes de la repetición de limpieza se generó el respaldo root-only
  `/var/backups/bakata-qa/mp-checkout-states-20261205T022751Z/database.sql.gz`;
  directorio `0700`, archivo `0600`, `gzip -t` correcto y SHA-256
  `3caa0b6bb22b2338e649d4488abf4e32658fb212e14998a70fe86d6f0a4a96fb`.
- Desde `wp_remote_get` dentro de WordPress, con `redirection=0` y
  `sslverify=true`, `/users/me` respondió HTTP 200 con seller `3898725550` y
  `test_user=true`; app configurada `6096362535288103`. `/users/3898725542`
  respondió HTTP 200 y devolvió ese ID (`site_id=MCO`). La sesión de Checkout
  mostró “Test”; no se guardaron credenciales, datos personales, número
  completo de tarjeta, nonce ni cookies.
- El timer continúa activo. La última ejecución observada fue
  `02:30:27 UTC`, `Result=success`, `ExecMainStatus=0`; la siguiente quedó
  programada para `02:35:27 UTC`. Esta ejecución de timer no se toma como prueba
  de aprobación ni se atribuye a ella el cambio de estado de #24 descrito abajo.

### Pago rechazado, pendiente y cancelación

- **#22 — cancelación antes de pagar:** WooCommerce CRUD/HPOS confirmó
  `cancelled`, `99900 COP`, sin payment ID, fecha pagada, reembolso ni reducción
  de stock. La búsqueda autenticada de merchant orders por su preferencia
  respondió HTTP 200 y cero resultados. No se envió ni repitió ningún pago.
- **#23 — rechazo:** el flujo Checkout Pro mostró la tarjeta oficial Visa
  débito de prueba terminada en `1904` y el rechazo del proveedor. La API
  autenticada de pagos respondió HTTP 200: `rejected /
  cc_rejected_max_attempts`, payment `192322701183`, referencia `WCQA-23`,
  collector correcto, `99900 COP`, reembolso `0`. La merchant order
  `46729089992` quedó `opened/payment_required` con ese único pago rechazado.
  WooCommerce dejó #23 `cancelled`, sin payment ID/fecha pagada, sin
  reembolsos y sin bajar stock. **Rechazo verificado: PASS.**
- **#24 — contingencia pendiente:** en Checkout Pro la sesión mostró “Test” y
  la tarjeta oficial Mastercard de prueba terminada en `3564`; se pulsó **Pagar
  una sola vez**. La página informó que el pago estaba en proceso. API HTTP 200:
  payment `193447854514`, `in_process/pending_contingency`, referencia
  `WCQA-24`, collector correcto, `99900 COP`, `amount_refunded=0`, sin
  `date_approved`. La merchant order `46729276640` quedó
  `opened/payment_in_process`, con ese único pago.
- En la lectura anterior a volver del proveedor, #24 seguía `pending`, sin
  payment ID, fecha pagada ni stock reducido. Tras el retorno nativo, HPOS
  conservó el ID `193447854514`; en la lectura posterior quedó `on-hold`, aún
  sin fecha pagada y sin reembolsos. WooCommerce redujo el stock de
  `QA-SYN-003` de 10 a 9 una vez al reservar el pedido en espera. La API sigue
  `in_process`; no se declaró ni marcó el pedido como pagado. No se repitió
  Pagar, no se invocó `syncOrderStatus()` manualmente y no se escribió estado
  directamente.

### Concurrencia, idempotencia y reintento de Checkout Blocks

- Se añadió `[QA] Lámpara sintética` (`QA-SYN-003`) una sola vez por el
  formulario nativo y se confirmó que ambas pestañas mostraban el mismo artículo.
  En dos intentos acotados se hicieron clics simultáneos en **Remove**, pero no
  se capturó ningún POST batch y ambas vistas conservaron el artículo. Por
  tanto, esos clics no prueban concurrencia y no se declaran PASS.
- Como control secuencial, un único clic nativo produjo
  `POST /wp-json/wc/store/v1/batch` HTTP `207` y la pestaña mostró carrito
  vacío. Un reintento nativo desde la vista obsoleta produjo HTTP `403` con el
  mensaje de validación de sesión/artículo del QA Guard. Tras recargar
  completamente, WooCommerce mostró `Your cart is empty`; el duplicado no dejó
  el artículo en el carrito del servidor. Esto demuestra rechazo *fail-closed*
  del reintento, no serialización concurrente. No se llamó directamente a Store
  API ni se almacenaron bodies, nonces o cookies.
- Una segunda limpieza secuencial, después del segundo intento concurrente sin
  tráfico, también produjo un único HTTP `207` y carrito vacío. No se creó
  pedido ni se cambió inventario en ninguna limpieza.
- El pedido #24 es el único que mantiene `QA-SYN-003` reservado (stock 9,
  `_order_stock_reduced=true`); #22 y #23 mantienen ese marcador falso. La
  limpieza del carrito no creó pedidos ni cambió el stock. **Concurrencia y
  serialización: BLOCKED; eliminación secuencial y seguridad del reintento:
  PASS para este caso.**

### Matriz vigente (2026-12-05 02:33 UTC)

| Objetivo | Resultado | Evidencia/límite |
|---|---|---|
| Egress persistente y aislamiento | **PASS** | Preflight de Compose; un único attach de WP a egress con prioridad 1; DB privada, DNS aislado, TLS/API autenticados y metadata bloqueada. Deploy/rollback controlados anteriores: Addendum 10. |
| Seller, app y buyer API | **PASS API** | `/users/me` test seller, app esperada y `/users/{buyer}` HTTP 200; Checkout mostró Test. No se inspeccionó un ID de cuenta en pantalla durante la transacción. |
| Recuperación automática de pago aprobado sin payment ID | **PASS — #18 histórico** | Timer recuperó #18 por preferencia, `pending→processing`, latencia 19m24s; repetición no duplicó fecha ni stock. No se repitió la aprobación. |
| Pago rechazado | **PASS — #23** | API `rejected/cc_rejected_max_attempts`, referencia e importe coincidentes; sin reembolso ni stock reducido. |
| Cancelación antes de pagar | **PASS — #22** | Pedido cancelado, cero merchant orders y ningún payment ID. |
| Pago pendiente | **PASS — #24, sin aprobación** | API `in_process/pending_contingency`; HPOS `on-hold`, sin fecha pagada, una reserva de inventario. |
| Reembolso parcial | **PASS — #18 histórico y revalidado en API** | Pago sigue aprobado/`partially_refunded`, `1000 COP` reembolsados; no se repitió la devolución. |
| Checkout Blocks: limpieza secuencial/reintento | **PASS — caso acotado** | UI nativa: eliminación outer 207; duplicate obsoleto 403; recarga confirma carrito vacío y no hay mutación doble. |
| Checkout Blocks: concurrencia real | **BLOCKED** | Dos clics simultáneos en dos pestañas no generaron tráfico batch capturable; la serialización simultánea no se afirma. |
| Timer systemd | **PASS — servicio operativo** | Ejecución 02:30:27 UTC exit 0; no atribuye la transición de #24 al timer. La recuperación aprobada demostrada corresponde a #18. |
| Callback, firma y relay | **BLOCKED** | Basic Auth sigue activo; entrega/firma/autenticación del relay no demostradas. |
| Password DB anterior invalidado independientemente | **BLOCKED** | No existe artefacto pre-rotación verificable; no se recuperó ni imprimió el secreto anterior. |
| Bootstrap limpio y restauración de datos | **BLOCKED** | Preflight y rollback de Compose no equivalen a ensayo de primera instalación/restauración. |
| Logs sanitizados | **BLOCKED** | Debug/telemetría siguen apagados; la política de redacción no se ha probado. |
| E2E completo | **BLOCKED / NO-GO** | Faltan callback/relay autenticados, bootstrap/restauración y el cierre independiente de seguridad de credenciales. No fusionar. |

**Dictamen:** se verificaron los estados API de rechazo, contingencia pendiente
y cancelación sin pago; la recuperación automática aprobada #18 y el reembolso
parcial se mantienen como evidencia histórica. La eliminación secuencial y su
reintento son seguros, pero la prueba de concurrencia no generó solicitudes
observables y sigue bloqueada. El checkout de #24 no está aprobado. Se conserva
Basic Auth y el PR #156 permanece draft; no declarar E2E completo ni fusionar.

## Addendum 13: endurecimiento de política y diseño offline del relay — 2026-12-05

- El seguimiento aislado `qa/mp-policy-hardening-2026-12-05` partió del head de
  PR #166, fusionado en `f74608fb`; integra `origin/main` `42eafb28` (incluido
  #170) y conserva sus endurecimientos posteriores. El draft #171 aborda una
  frontera de notificaciones distinta y requiere coordinación de OC-1. No
  modifica el runtime ni repite operaciones de pago/reembolso.
- Se documentó en
  `docs/mercado-pago-qa-policy-and-relay-2026-12-05.md` la causa exacta del
  403 REST, la política `bqi-mp-sandbox-v1`, la matriz histórica PASS /
  BLOCKED y el procedimiento reproducible offline/sandbox autorizado.
- El guard ahora requiere modo de pruebas explícito y el token de la opción
  `_mp_access_token_test`, ligado a la app/sitio/test-user y distinto del token
  de producción. Mercado Pago también usa prefijo `APP_USR` en credenciales de
  prueba, así que el prefijo no se considera una prueba del entorno. El egress
  limita método, ruta, query, host, bearer, TLS y redirects a las operaciones
  Checkout Pro revisadas.
- Se reutilizó el verificador puro de firma oficial HMAC y el ledger de receipt
  existentes con sus pruebas offline. No existe endpoint de relay, forwarding
  ni callback habilitado: Basic Auth y
  los bloqueos Nginx siguen intactos. Identidad y autenticación del relay,
  consulta canónica, reintentos y replay durable siguen **BLOCKED**.
- No se ejecutaron pagos, reembolsos, solicitudes al proveedor, despliegues ni
  cambios en la instancia QA. Los resultados históricos de #17–#24 conservan
  el alcance y los límites descritos arriba; no constituyen E2E de esta rama.
- Estado general: **NO-GO / E2E BLOCKED** hasta completar suites offline,
  revisión de OC-1 y autorización independiente para las verificaciones que
  requieren runtime/callback.
