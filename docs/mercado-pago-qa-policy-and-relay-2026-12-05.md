# Política QA Mercado Pago y aceptación comercial — 2026-12-05

> Addendum del candidate de inbox/worker firmado: ver
> [`mercado-pago-qa-webhook-inbox-2026-12-05.md`](mercado-pago-qa-webhook-inbox-2026-12-05.md).
> Ese código permanece sin desplegar; los hallazgos siguientes reflejan la
> inspección histórica y no significan aceptación E2E del candidate.

**Dictamen: NO-GO / aceptación E2E bloqueada.** Este seguimiento aislado partió
del head `894e91ad3e3190a7f395e38770a1edd75e3af152` de PR #166, fusionado en
`f74608fb621e8c32e558737b72931b4bd387b79a` el 2026-12-05. La rama integra
`origin/main` hasta `57310a34ad6a159584b066abe3c8c732da0cdd2f`, incluidos #170
y #171. #171 añadió el parser estricto de notificaciones y el gate compartido
de recuperación, sin endpoint ni relay. #169 sigue abierto e independiente. No
activa QA ni inicia pagos/reembolsos; OC-1 revisa el PR de seguimiento.

## Hallazgo REST

La causa exacta de `REST writes disabled in QA` es el `rest_pre_dispatch` del
MU plugin `qa-guard.php`: todas las escrituras REST empiezan denegadas y
devuelven `qa_rest_write_disabled`/403 salvo métodos y rutas explícitamente
allowlisted. Checkout Blocks encapsula `POST
/wc/store/v1/cart/update-customer` en un `POST /wc/store/v1/batch`; por ello el
control ve la ruta batch exterior, valida el cuerpo/nonce y habilita esa única
operación interna solo cuando se cumplen todos los gates. En el estado por
defecto de Compose, `BQI_QA_MP_SANDBOX_APPROVED=0`; también se exige modo de
prueba, token de la opción de pruebas, marca `test_user`, app y sitio exactos,
y el ID de política. Si falta alguno, 403 es el resultado intencional, no un
fallo que deba eludirse.

## Política versionada propuesta

`bqi-mp-sandbox-v1` queda aplicada en código y Compose, siempre fail-closed:

- Solo `staging`, `https://qa.bakata.store`, app `6096362535288103` y gateway
  `woo-mercado-pago-basic`.
- Aprobación explícita `BQI_QA_MP_SANDBOX_APPROVED=1` y coincidencia exacta de
  `BQI_QA_MP_SANDBOX_POLICY_ID=bqi-mp-sandbox-v1`. El default Compose es `0`;
  el servicio CLI de bootstrap no recibe estos valores.
- WooCommerce debe tener `test_user`, `checkbox_checkout_test_mode=yes` y un
  token válido de `_mp_access_token_test`, distinto del token de
  `_mp_access_token_prod`. Mercado Pago documenta tokens de prueba con prefijo
  `APP_USR` también; por eso no se infiere el entorno a partir del prefijo. La
  combinación de opción seleccionada, modo, app, `test_user` y aprobación
  explícita es obligatoria.
- Solo SKUs `QA-SYN-001`, `QA-SYN-002`, `QA-SYN-003`; cantidades enteras de 1 a
  3 por línea; moneda COP; total mayor que cero y no superior a 300.000 COP.
  Se valida el carrito antes del checkout y el pedido Store API después de su
  creación.
- El egress del WordPress QA permite solo el host HTTPS exacto
  `api.mercadopago.com`, `redirection=0`, TLS verificado, un único bearer igual
  al token de pruebas seleccionado y estas operaciones revisadas del plugin
  8.11.0 / recuperación por preferencia:
  `GET /users/me`, `POST /v1/asgard/preferences`,
  `GET /merchant_orders/{id}`,
  `GET /merchant_orders/search?preference_id={id}` y `GET /v1/payments/{id}`.
  Reembolsos por API, creación directa de pagos, otros métodos, paths/query,
  hosts, credenciales, redirects o TLS no verificado se deniegan. El reembolso
  histórico se realizó por el flujo nativo de WooCommerce, no por este egress.
- Se conserva el bloqueo de email real, los demás bloqueos REST, Basic Auth,
  Nginx y redes QA. La política no se ha desplegado ni habilita una excepción
  para callback/relay.

## Callback / relay: diseño y límite

La documentación oficial de Mercado Pago describe `x-signature` como HMAC-SHA256
de `id:<data.id>;request-id:<x-request-id>;ts:<ts>;`, con ventana temporal.
`MercadoPagoWebhookSignature::verify()` y `MercadoPagoWebhookReceipt` con
`ReceiptLedger` validan el envelope y deduplican receipt IDs. #171 añadió
`receivePaymentQuery()` como parser puro del query crudo para `POST` con
`data.id` numérico y `type=payment`; rechaza alias, duplicados, campos extra,
codificación ambigua e IPN antes de reclamar el receipt. `type` no está firmado.
Esto sigue siendo solo una primitiva offline: no es ruta WordPress ni relay,
no autentica el relay, no consulta el pago canónico, no confirma pedido ni
reenvía al gateway.

Un relay futuro solo se podrá proponer tras acreditar propiedad y configuración
del host receptor, secreto de webhook de sandbox, verificación exacta de
firma/ventana, consulta canónica `GET /v1/payments/{id}` con token de prueba,
correlación de vendedor, `external_reference`, preferencia, importe y moneda,
deduplicación durable y contrato exacto de forwarding/reintentos. El endpoint
Woo nativo observado es `?wc-api=WC_WooMercadoPago_Basic_Gateway`; el plugin
inspeccionado consulta la API autenticada, pero no se encontró validación de
`x-signature` en los archivos revisados. El Nginx QA mantiene Basic Auth global
y las rutas webhook denegadas; el callback anónimo observado recibió 401. No se
ha probado la identidad, firma o autenticación del relay, por lo que no se abre
una excepción, no se altera Nginx y el E2E del callback sigue **BLOCKED**.

## Matriz PASS / FAIL / BLOCKED

La evidencia comercial indicada abajo es histórica y está vinculada a sus
Addenda y heads; no es una nueva corrida de esta rama.

| Escenario / control | Resultado | Evidencia y límite |
|---|---|---|
| Producto sintético, carrito Blocks y eliminación secuencial/reintento | **PASS histórico, caso acotado** | Addenda 11–12: `QA-SYN-*`; lote nativo 207, repetición obsoleta 403 y carrito vacío; no prueba concurrencia real. |
| Pago aprobado y recuperación sin payment ID | **PASS histórico — #18** | Pago `193362899780`, `59900 COP`, `WCQA-18`; recuperación por preferencia y repetición del timer sin doble reducción de stock. No repetir. |
| Pago rechazado | **PASS histórico — #23** | `rejected/cc_rejected_max_attempts`, `WCQA-23`; Woo cancelado, sin fecha pagada ni reducción de stock. |
| Pendiente / contingencia | **PASS histórico — #24; no pagado** | `in_process/pending_contingency`; Woo `on-hold`, sin fecha pagada; stock reservado una vez. |
| Cancelado antes de pagar | **PASS histórico — #22** | Cancelado, cero merchant orders, sin payment ID ni reducción de stock. |
| Reembolso parcial | **PASS histórico — #18** | Reembolso nativo Woo de 1.000 COP, reflejado en API; no se repitió la devolución. |
| Reembolso total | **PASS histórico — #17** | 239.700 COP por flujo nativo; API y Woo `refunded`, una devolución y sin reposición duplicada. |
| Repetición de notificación/callback en QA real | **BLOCKED** | No hay callback autenticado ni relay verificado; históricos de repetición del reconciliador no equivalen a replay de webhook. |
| Contratos offline de firma/query MP | **PASS offline** | `test-bpr-mercadopago-signature.php` prueba manifest, HMAC, ventana, query raw estricto y replay de receipt; no acredita webhook real ni forwarding. |
| Reconciliación offline de estados, duplicados y reembolsos | **PASS offline** | `test-payment-preview.php`: 33 checks en modelo sintético en memoria; explícitamente no muta pedidos Woo ni inventario. |
| Conciliación HPOS/pedido/payment ID/referencia/inventario en sandbox nuevo | **BLOCKED en esta rama** | Requiere checkout sandbox autorizado y callback/recovery verificables. Mantener pruebas históricas como históricas. |
| Callback/relay con Basic Auth conservado | **BLOCKED** | Identidad/autenticación, forwarding y reintentos del relay no verificados. |
| E2E comercial global | **BLOCKED / NO-GO** | Falta completar el callback/relay y validar todos los controles en el runtime QA autorizado; no afirmar PASS. |

`FAIL` se reserva para una aserción reproducible que contradiga el contrato; no
se marca FAIL un escenario que no se ejecutó. Un pago pendiente no es aprobado,
y un reembolso parcial no se repite para obtener más evidencia.

## Procedimiento reproducible

1. Confirmar que #166, #170 y #171 están fusionados y que la rama conserva el
   `main` actual; revisar el head/checks y coordinar con OC-1. #169 es distinto;
   no inferir aprobación o despliegue del estado de ningún PR.
2. Ejecutar las suites offline en contenedores sin red (ajustar la ruta montada
   según el shell; el checkout se monta de solo lectura):

   ```sh
   docker run --rm --network none -v "$PWD:/workspace:ro" -w /workspace php:8.3-cli php -l infra/bqi-lightsail/mu-plugins/qa-guard.php
   docker run --rm --network none -v "$PWD:/workspace:ro" -w /workspace php:8.3-cli php -l wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookSignature.php
   docker run --rm --network none -v "$PWD:/workspace:ro" -w /workspace php:8.3-cli php -l wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookReceipt.php
   docker run --rm --network none -v "$PWD:/workspace:ro" -w /workspace php:8.3-cli php scripts/bqi-lightsail-cart-guard-test.php
   docker run --rm --network none -v "$PWD:/workspace:ro" -w /workspace php:8.3-cli php scripts/test-bpr-mercadopago-signature.php
   docker run --rm --network none -v "$PWD:/workspace:ro" -w /workspace php:8.3-cli php scripts/test-payment-preview.php
   docker run --rm --network none -v "$PWD:/workspace:ro" -w /workspace php:8.3-cli php scripts/test-mp-preference-recovery.php
   ```

3. Validar YAML/Compose resuelto, el manifest y mutaciones negativas con el
   workflow `bqi-lightsail-validation.yml`; su resultado es **offline / NO-GO**,
   no un permiso para recrear servicios.
4. Para una futura corrida sandbox, exigir autorización explícita de OC-1 y del
   dueño del runtime, buyer test verificado en UI, credenciales de prueba
   seleccionadas, backup y aprobación exacta del source hash. Mantener Basic
   Auth y QA Guard. Utilizar exclusivamente los SKU de política y no repetir
   #17–#24. Antes y después de cada escenario, leer por WooCommerce CRUD/HPOS:
   estado, `date_paid`, payment ID, referencia, moneda, total, reembolsos,
   `_order_stock_reduced` y stock. Comparar con lectura autenticada de Mercado
   Pago; nunca escribir status/payment ID manualmente. Registrar datos
   sintéticos y evidencia redactada.
5. Ejecutar aprobado/rechazado/pendiente/cancelado/duplicado/reembolso parcial/
   total una sola vez por caso autorizado. Si no hay callback autenticado,
   verificar su ausencia como **BLOCKED** y no abrir Basic Auth ni afirmar
   conciliación E2E. Solo OC-1 decide la integración y fusión.
