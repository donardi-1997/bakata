# Candidato de inbox firmado Mercado Pago — QA, 2026-12-05

**Estado: NO-GO para E2E; candidate no desplegado.** Esta implementación amplía
la aceptación documentada en
[`mercado-pago-qa-policy-and-relay-2026-12-05.md`](mercado-pago-qa-policy-and-relay-2026-12-05.md).
El código quedó integrado en `main` mediante PR #172 y su consolidación #181;
esa integración no prueba despliegue ni configuración activa en QA.
La configuración oficial, los datos que debe aportar el propietario y la matriz
operativa están en
[`mercado-pago-qa-operational-runbook-2026-12-05.md`](mercado-pago-qa-operational-runbook-2026-12-05.md).
No cambia el runtime QA, no habilita pagos, no instala tablas y no registra una
ruta mientras falte la aprobación webhook independiente. La autenticación Basic
global se conserva; solo se propone una excepción Nginx exacta para esta ruta,
que sigue pendiente de autorización del dueño de QA y revisión de OC-1.

## Contrato de entrada

- Ruta WordPress: `POST /wp-json/bakata/v1/mercadopago/payment`.
- Ruta Nginx candidate exacta: `/wp-json/bakata/v1/mercadopago/payment`.
  Si y solo si se instala esa configuración, Basic Auth se desactiva en esta
  ubicación exacta; el resto del `server` continúa protegido. No hay wildcard,
  no cambia `auth_basic` global y se conservan rate/connection limits.
- QA Guard admite únicamente `POST` a `/bakata/v1/mercadopago/payment` y solo
  mientras coincidan staging, URL, app, credenciales de prueba y política
  `bqi-mp-sandbox-v1`, más `BQI_QA_MP_WEBHOOK_APPROVED=1`,
  `BQI_QA_MP_WEBHOOK_POLICY_ID=bqi-mp-webhook-v1` y un secreto externo de al
  menos 32 bytes. El compose por defecto no entrega esas aprobaciones.
- `MercadoPagoWebhookRuntime` no registra la ruta ni cron de procesamiento si
  falla cualquiera de esos gates. La aprobación del checkout, por sí sola, no
  habilita notificaciones.
- La entrada limita el body a 16 KiB, exige el selector `type=payment`, valida
  `data.id` del query crudo con la firma HMAC `x-signature` y coteja el mismo ID
  con el body. Rechaza IPN (`source_news=ipn`), campos/query ambiguos, firma
  inválida y repetición fuera de ventana. No confía en estado del navegador.
- Un `200` significa exclusivamente “evento autenticado guardado en la inbox”;
  no significa que el pago se haya conciliado ni que el pedido esté pagado.

La entrega real debe apuntar a esta URL por la configuración oficial de
Webhooks de pagos o por el `notification_url` de la preferencia de checkout.
Como la URL de preferencia puede prevalecer sobre la configuración de la app,
el dueño debe confirmar el destino configurado y la entrega del simulador
oficial. Los pagos de prueba no necesariamente generan notificaciones ordinarias.
No se cambiará la preferencia ni se usará el simulador hasta la autorización
operativa. El relay externo no se usa ni se presume confiable.

## Procesamiento y correlación

1. La recepción valida firma y query con `MercadoPagoWebhookReceipt`, coteja el
   ID del JSON y guarda una fila InnoDB en `wp_bakata_mp_work_v1`. Se almacena
   el ID numérico del pago, hashes SHA-256 para dedupe/correlación, estado,
   intentos, lease y un código de fallo saneado; no se guarda body, firma,
   secreto, request ID crudo ni datos del comprador.
2. La clave idempotente se deriva del scope QA y `x-request-id`. El fingerprint
   también incluye `data.id`; el mismo request ID con otro pago se bloquea como
   conflicto. La clave primaria y el `INSERT ... ON DUPLICATE KEY` permiten
   deduplicar concurrentemente.
3. Un worker con lease y lote máximo 5 consulta solo recursos de lectura
   (`GET /users/me` y `GET /v1/payments/{id}`) mediante la allowlist existente
   del QA Guard. Comprueba que el vendedor sea test user y enlaza el pago con
   el ID, `collector_id`, `application_id`, `live_mode=false`, referencia
   `WCQA-{order_id}`, gateway Checkout Pro, preferencia persistida, SKUs
   sintéticos autorizados, COP e importe del pedido HPOS.
4. Tras estas validaciones, el adapter llama al método público
   `WebhookNotification::handleSuccessfulRequestInternal($payment, $order)` de
   Mercado Pago WooCommerce 8.11.0 para los cambios de estado, notas, metadata y
   stock. No escribe SQL de pedidos ni llama al endpoint público unsigned del
   plugin. Una subclase captura `setResponse()` para impedir que `wp_send_json()`
   interrumpa WP-Cron.
5. El snapshot de pago firmado no contiene por sí solo `refunds_notifying` ni
   `payments_details`, datos que el handler 8.11.0 necesita para crear objetos
   de reembolso WooCommerce. Por eso este adapter **no crea ni simula
   reembolsos**: acepta el callback solo cuando el ledger/refund status de Woo ya
   coincide exactamente con el total canónico de Mercado Pago; un reembolso nuevo
   o desalineado queda `blocked` para el flujo nativo autorizado de Woo. Para
   probar reembolso, la acción debe originarse en el flujo Woo sandbox y
   comprobarse separadamente; el callback no sustituye esa operación.
6. El worker verifica después el payment ID, el resultado pagado cuando
   corresponde y el importe reembolsado. Errores transitorios reintentan a los
   30, 120, 600 y 1.800 segundos (5 intentos totales); errores de correlación
   quedan `blocked` y el agotamiento queda `dead` para revisión manual.
   Un polling cron cada cinco minutos recupera trabajos sin depender del
   navegador. La aprobación revocada deja los recibos durables, pero vuelve
   inerte al worker.

La API native utilizada se comprobó contra el ZIP oficial 8.11.0 descargado
desde WordPress.org, fijado por
[`bqi-lightsail-mp-artifact.py`](../scripts/bqi-lightsail-mp-artifact.py).
El gate de integridad ahora comprueba además las firmas de los métodos
`handleSuccessfulRequestInternal()` y `setResponse()` de los que depende este
adapter. Esa auditoría de artefacto no prueba el comportamiento en un pedido QA.

### Preparación manual, solo bajo autorización

La tabla no se crea en activación ni durante una petición pública. Con el
candidate revisado y **solo en `staging` / `qa.bakata.store`**, un operador
autorizado puede preparar el esquema mediante:

```sh
wp bakata-mp-webhook-install
```

El comando valida ambiente y host, crea/verifica la tabla InnoDB y no modifica
ninguna bandera de runtime. No ejecutarlo como parte de esta revisión ni en
otro sitio. El secreto HMAC y ambos indicadores de aprobación se suministran
fuera de Git, bajo control del dueño de QA. Para rollback operativo, revocar
primero `BQI_QA_MP_WEBHOOK_APPROVED`, retirar secreto/policy ID, y si la
ubicación Nginx exacta llegó a desplegarse, restaurar la versión previa de ese
archivo, validar `nginx -t` y recargar por el procedimiento QA autorizado. Nunca
quitar Basic Auth del `server` global.

## Pruebas y evidencia

Los contratos offline del candidate cubren firma incorrecta, query/IPN
rechazado, query/body desalineados, dedupe, pagos pending/in_process/approved/
rejected/cancelled, reembolso parcial/total, chargeback y backoff/exhaustión.
El test de MariaDB añade dedupe entre instancias, conflicto de identidad, lease
concurrente, intentos y estados durables. Ninguno contacta Mercado Pago ni
prueba un pedido WooCommerce real.

| Caso | Evidencia disponible | Estado de aceptación nueva |
|---|---|---|
| Firma válida / inválida, query e IPN | Tests offline HMAC/parser y receiver | **PASS offline** |
| Evento duplicado / misma clave con pago distinto | Test de inbox en memoria y test MariaDB aislado incluido en CI (`offline_contracts`/`store_runtime`) | **PASS offline + CI**; callback real de QA **BLOCKED** |
| Aprobado, rechazado, pendiente, cancelado | Históricos #18, #23, #24, #22; tests offline de worker | **PASS histórico/offline**, no callback E2E |
| Reembolso parcial / total | Históricos #18/#17; contratos de ledger sintéticos. Nuevo reembolso requiere el flujo nativo Woo sandbox, no el callback | **PASS histórico/offline**; E2E nuevo **BLOCKED** |
| Stock, `date_paid`, metadata HPOS y estado Woo tras handler | Evidencia histórica válida para los casos citados | **BLOCKED** para el nuevo adapter |
| Reenvío del simulador oficial / URL de preferencia | No ejecutado; app Webhooks y autorización pendientes | **BLOCKED** |
| Nginx exacto + QA Guard con secreto real | Candidate de código únicamente; no desplegado | **BLOCKED** |
| Relay no verificado | Ninguno usado | **BLOCKED / fuera del flujo** |
| Aceptación E2E comercial | No se repitieron pagos ni reembolsos | **BLOCKED / NO-GO** |

Las pruebas agregadas incluyen: receiver/worker offline aislado sin red,
contratos durables MariaDB sobre el store desechable de CI, contratos negativos
de QA Guard e integridad/forma del handler nativo. Esas suites pasan en Full CI
para `main` `88e3016` (run `47605640463`) y el head previamente validado de #199
(run `47609782045`). No equivalen a callback configurado, despliegue ni
aceptación E2E del proveedor en QA.

## Secuencia E2E futura y criterio de cierre

1. OC-1 y el dueño de QA revisan el diff, el pin 8.11.0, la allowlist, la
   excepción exacta de Nginx y la configuración oficial de Webhooks.
2. Obtener autorización escrita del entorno, URL de callback, simulador y
   secreto de prueba; no versionar secretos. Preparar tabla por el comando
   limitado al host de QA. Confirmar que los productos y pedido sean sintéticos,
   el gateway sea `woo-mercado-pago-basic`, y que el estado previo de stock/
   pedido se lea por WooCommerce CRUD compatible con HPOS.
3. Solo entonces instalar la excepción Nginx exacta y configurar el callback
   oficial; mantener Basic Auth en cualquier otra ruta. Rechazar rutas
   equivalentes, métodos distintos, firma incorrecta, replay, ID de body/query
   distinto, app/vendedor/ambiente incorrecto, preferencia o referencia ajenas,
   SKU, monto o moneda incorrectos.
4. Usar el simulador y un caso sintético nuevo por estado: aprobado, rechazado,
   pendiente, cancelado, duplicado, reembolso parcial y total. No repetir
   #17–#24. Verificar en cada transición estado Woo, `date_paid`, payment ID,
   referencia, importe/moneda, reembolso, `_order_stock_reduced`, stock y fila
   inbox. Repetir la notificación, no la transacción, para idempotencia.
5. Guardar evidencia sanitizada de request correlacionado por hash, respuesta
   HTTP, fila/estado de inbox y lectura CRUD/API canónica. Declarar E2E PASS
   únicamente si cada estado/transición esperado y los controles negativos
   coinciden; cualquier falta de permiso/configuración permanece BLOCKED.

No se ejecutó ninguna de estas operaciones en esta revisión. Los pagos y
reembolsos históricos se reutilizan sin repetirlos.
