# Aceptación E2E de Mercado Pago en QA — 2026-12-04

> **Actualización posterior — 2026-12-04:** el dictamen de abajo conserva la
> captura histórica anterior a la activación del plugin. La última inspección
> administrativa de QA disponible en el contexto de esta sesión ya observó
> Mercado Pago 8.11.0 activo y Checkout Pro habilitado. Esta actualización
> prevalece para el estado posterior. En esta continuación `browser.tabs.list`
> devolvió cero pestañas conectadas; por eso no pude reabrir QA, consultar otra
> vez el pedido ni obtener evidencia gráfica nueva. Los datos de API indicados
> abajo se identifican expresamente como contexto operativo reportado, no como
> una consulta que yo haya repetido.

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
