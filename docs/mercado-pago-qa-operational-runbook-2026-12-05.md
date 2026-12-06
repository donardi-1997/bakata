# Preparación operativa de Mercado Pago en QA — 2026-12-05

**Estado: preparación; NO-GO para operación.** Este runbook no configura la
aplicación, no habilita el gateway, no instala el inbox, no despliega Nginx y no
crea pagos ni reembolsos. Requiere aprobación expresa del dueño de QA y revisión
de OC-1. Nunca se modifican producción, DNS ni credenciales productivas.

## Estado técnico y límites comprobados

- PR #172 (`09e0044`) y la consolidación #181 (`9772c8d`) están integrados como
  código en `main` `88e3016`. Esto no demuestra despliegue ni aceptación en QA.
  El CI aislado incluye los contratos MariaDB del inbox; ejecutar el callback en
  QA sigue requiriendo aceptación separada del dueño de QA y OC-1.
- El candidate fija Mercado Pago WooCommerce 8.11.0 por SHA-256
  `07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989`.
  La inspección de fuente confirmó que su handler recibe un `WC_Order`, usa
  métodos CRUD (`get_meta`, `update_status`, `save`) y mapea `approved` a
  `processing`, `in_process` a `on-hold`, `rejected` a `failed`, `cancelled` a
  `cancelled` y `refunded` a `refunded`. El candidate obtiene pedidos con
  `wc_get_order()` y no usa SQL para pedidos; el SQL de la cola se limita a su
  propia tabla.
- La prueba aislada anterior activó 8.11.0 con HPOS y WooCommerce 11.3.1, pero
  dejó gateways y credenciales apagados: no ejercitó Checkout Blocks de Mercado
  Pago ni el handler contra un pedido HPOS real. El paquete declara WooCommerce
  probado hasta 11.0.1, inferior al 11.3.1 de Bakatá. Por tanto, la compatibilidad
  del adapter con HPOS está **diseñada/inspeccionada, no aceptada en runtime**.
  Antes de E2E se debe leer en QA las versiones reales y confirmar HPOS mediante
  APIs oficiales; no se infiere del test MariaDB de la inbox.
- El simulador oficial prueba la entrega del evento y su `Data ID`; no reemplaza
  un pago de prueba ni demuestra por sí solo el estado, conciliación o stock.
  Usar solo IDs de pagos sandbox nuevos creados para esta corrida; nunca los
  pagos/reembolsos históricos #17–#24 ni IDs inventados.
- Mercado Pago da prioridad al `notification_url` enviado en una preferencia
  sobre la URL configurada a nivel de aplicación. El plugin 8.11.0 genera una
  URL por preferencia; la preferencia histórica #18 apuntaba a un relay externo
  no verificado. Si una preferencia nueva no apunta exactamente al callback
  revisado, **detenerse**: no confiar en el relay ni asumir que basta con
  configurar Webhooks en la aplicación.
- La allowlist QA actual bloquea reembolsos salientes. El `RefundHandler` de
  8.11.0 usa `POST /ppcore/prod/transaction/v1/payments/{payment_id}/refund`,
  ruta no permitida.
  Además, el callback candidate no crea objetos de reembolso Woo: solo concilia
  un ledger Woo que ya coincide con el snapshot canónico. Las pruebas de
  reembolso nuevas requieren una política de egress sandbox estrecha, default
  OFF, código/tests revisados por OC-1 y autorización separada del dueño de QA.

## Aprobaciones e insumos que debe proporcionar el propietario

No enviar tokens, contraseñas, secretos HMAC ni datos de comprador en GitHub,
este PR, chat, logs o capturas. El propietario/operador los configura en los
secret stores y cuentas autorizadas; aquí entrega solo confirmaciones redactadas.

| Responsable | Aprobación o preparación exacta |
|---|---|
| **OC-1** | Revisar el código integrado de #172/#181 y aprobar por separado el diseño del callback, la correlación del `notification_url` por preferencia, el uso del handler 8.11.0/HPOS y cualquier futura excepción mínima de reembolsos. Los checks verdes no son autorización de despliegue. |
| **Dueño de QA** | Autorizar por escrito, para `https://qa.bakata.store` y una ventana/fecha de expiración concreta: activar checkout sandbox `bqi-mp-sandbox-v1`, instalar la tabla del inbox, desplegar exclusivamente la ubicación Nginx exacta descrita abajo y ejecutar escenarios sintéticos. Confirmar backup/rollback y operador responsable. |
| **Dueño de la aplicación Mercado Pago** | Acceso de administrador a la aplicación fijada `6096362535288103`; confirmar que corresponde al vendedor test de QA, configurar la URL de prueba/evento de pago y guardar la firma secreta en el secreto externo de QA. Confirmar que la URL productiva de la aplicación no se cambió. |
| **Dueño de credenciales** | En WooCommerce QA configurar, sin revelar valores, la Public Key de prueba `_mp_public_key_test`, Access Token de prueba `_mp_access_token_test`, app ID `_mp_client_id` igual al fijado y `checkbox_checkout_test_mode=yes`; verificar `_test_user_v1=1` y que el Access Token test no sea igual al token productivo. Confirmar su procedencia desde las credenciales oficiales de prueba y que `/users/me` responde como `test_user`. No inferir ambiente por prefijo `APP_USR`. No sobrescribir ni compartir credenciales productivas; si el plugin pide modificarlas, detenerse. |
| **Dueño de cuentas de prueba** | Proveer/configurar un vendedor de prueba colombiano asociado a la app y un comprador de prueba colombiano distinto. Un operador humano valida el login del comprador y usa tarjetas/datos ficticios oficiales. No entregar contraseñas al agente. |
| **Dueño de catálogo QA** | Confirmar que los SKU permitidos existen, son sintéticos, gestionan inventario Woo y no disparan envío/despacho ni comunicaciones reales. Proporcionar baseline de stock por SKU mediante CRUD. |
| **Dueño de QA + OC-1** | Antes de pagar, autorizar y verificar la URL efectiva `notification_url` de una preferencia recién creada. Debe ser exactamente el callback aprobado y no un relay. Si el plugin agrega `wc-api` u otros parámetros/ruta incompatibles, detenerse y acordar con OC-1 el cambio mínimo; no se ha validado una configuración de 8.11.0 que resuelva esta prioridad. |
| **Dueño de QA + OC-1** | Para reembolsos, revisar y autorizar por separado la política candidate default-OFF descrita abajo: ruta nativa 8.11.0, bearer de prueba, IDs nuevos expresamente permitidos, importe máximo y expiración. Definir el importe de las corridas y aprobar la regla de reposición. La autorización no se infiere de aprobar checkout/webhook. |

### Valores exactos del candidate (no activar hasta las aprobaciones)

- Checkout: `BQI_QA_MP_SANDBOX_APPROVED=1` y
  `BQI_QA_MP_SANDBOX_POLICY_ID=bqi-mp-sandbox-v1`.
- Webhook independiente: `BQI_QA_MP_WEBHOOK_APPROVED=1`,
  `BQI_QA_MP_WEBHOOK_POLICY_ID=bqi-mp-webhook-v1` y
  `BQI_QA_MP_WEBHOOK_SECRET` guardado fuera de Git (32–4096 bytes). El secreto
  se conserva en el `store.env` QA root-only; el flag de aprobación no se persiste:
  solo el operador autorizado puede usar `bqi-lightsail-compose.sh deploy
  --enable-webhook` tras los gates anteriores. Sin esa opción, preflight/deploy
  y rollback mantienen el callback apagado.
- Reembolsos separados y **default-OFF**: `BQI_QA_MP_REFUND_APPROVED=0`,
  `BQI_QA_MP_REFUND_POLICY_ID=bqi-mp-refund-v1`,
  `BQI_QA_MP_REFUND_PAYMENT_IDS=` (vacío),
  `BQI_QA_MP_REFUND_MAX_AMOUNT=0` y
  `BQI_QA_MP_REFUND_EXPIRES_AT=0`. Solo con aprobación independiente se
  configuran `APPROVED=1`, hasta dos payment IDs sandbox nuevos separados por
  coma, un máximo entero de 1–300.000 COP y expiración Unix futura de no más de
  cuatro horas. Se limita a HTTPS `api.mercadopago.com`, POST al path nativo
  exacto `/ppcore/prod/transaction/v1/payments/{id}/refund`, ID allowlisted,
  bearer que coincide con `_mp_access_token_test`, TLS verificado, sin query ni
  redirects, JSON nativo con monto COP entero y máximo autorizado, `origin`
  `painel_woocommerce`, razón fija `BQI QA sandbox refund test` si se usa, los
  cinco headers nativos esperados y clave de idempotencia de 64 hex (el plugin
  fijado genera SHA-256). Reserva atómicamente un intento por payment ID en
  `wp_options` usando solo un digest del request; acepta replay idéntico con la
  misma clave, pero bloquea un segundo refund distinto para ese ID. La reserva
  no expira ni se borra automáticamente: si hay timeout/error, conciliar el
  estado canónico antes de pedir a OC-1/dueño una nueva autorización; no borrar
  la marca para reintentar. La política no permite otra ruta/método/header/cuerpo
  ni reemplaza la validación del refund por WooCommerce. El owner debe verificar
  la procedencia sandbox del token; esta política no puede demostrarla por su
  prefijo. No activar ni introducir IDs hasta revisión de OC-1 y autorización
  del dueño.
- WooCommerce QA: ambiente `staging`, URL `https://qa.bakata.store`, app
  `6096362535288103`, gateway `woo-mercado-pago-basic`, moneda COP, solo SKUs
  `QA-SYN-001`, `QA-SYN-002`, `QA-SYN-003`, cantidades 1–3 y total máximo COP
  300.000.
- Ruta de callback: `POST
  https://qa.bakata.store/wp-json/bakata/v1/mercadopago/payment`. El archivo
  Nginx candidato desactiva Basic Auth **solo** para esa ubicación exacta; no
  desplegarlo sin autorización. Basic Auth continúa activo en todo lo demás.
- La tabla se instala solo después de aprobar/desplegar el candidate en QA,
  mediante `wp bakata-mp-webhook-install`; el comando no activa los gates.

### Decisión propuesta de reposición de inventario

- Rechazo/fallo o cancelación antes de fulfillment: usar solo la transición
  nativa del pedido y verificar si Woo ya liberó el stock reservado
  (`_order_stock_reduced` y cantidad por CRUD). Reponer únicamente el delta
  realmente descontado, una vez; no editar cantidades directamente ni volver a
  procesar un ajuste cuando llegue una notificación duplicada.
- Reembolso parcial/total: el callback no crea el refund Woo ni repone stock.
  Iniciar el reembolso desde el flujo nativo Woo y marcar **Restock refunded
  items** solo para unidades concretas que estén efectivamente disponibles
  para reventa. El dinero devuelto no implica por sí solo que se devuelva el
  producto o que deba subir inventario.
- Un pedido enviado/en fulfillment/en tránsito/entregado no se repone por el
  evento de refund; esperar cancelación logística y, si corresponde, recepción
  e inspección física. Si el operador no puede confirmar estado logístico,
  mantener sin reposición y escalar al dueño.
- Para los SKUs sintéticos QA, el dueño de catálogo confirma antes que no habrá
  despacho real. Aun así, elegir reposición nativa solo una vez por la cantidad
  sintética acordada y comprobar el baseline posterior mediante CRUD. Un replay
  de webhook no vuelve a crear el objeto refund ni altera el stock.

## Configuración oficial de Webhooks y simulador

El dueño de la aplicación realiza estos pasos con una sesión de administrador:

1. Abrir **Mercado Pago Developers → Tus integraciones → aplicación
   `6096362535288103` → Webhooks → Configurar notificaciones**.
2. En **URL modo pruebas**, registrar exactamente
   `https://qa.bakata.store/wp-json/bakata/v1/mercadopago/payment`. No sustituir
   la URL productiva ni activar allí el callback QA.
3. Seleccionar solo el evento **Pagos (`payment`)** para el alcance Checkout Pro
   del MVP. No seleccionar IPN, `merchant_order`, suscripciones ni eventos no
   requeridos.
4. Guardar. Copiar/revelar la firma secreta y depositarla por el canal aprobado
   en `BQI_QA_MP_WEBHOOK_SECRET`. No incluirla en ticket, commit, terminal,
   captura ni variable visible de CI. Confirmar su rotación/revocación al cerrar
   la ventana operativa.
5. Antes de iniciar pagos, comprobar en la preferencia de prueba que el
   `notification_url` efectivo es la URL exacta aprobada. La configuración de
   aplicación no vence un override enviado por el plugin en la preferencia. No
   seguir si aparece `eplatforms-core-notification.melisystems.com`, una URL no
   atribuida, `?wc-api=...` incompatible con la ruta REST o cualquier destino
   distinto.
6. Solo después de instalar y habilitar el callback con autorización, realizar
   un nuevo pago sandbox aprobado, obtener su `payment_id` por lectura canónica
   y abrir **Webhooks → Simular**. Elegir la URL de prueba, evento `payment` y
   poner ese ID nuevo en **Data ID**. Si el panel permite volver a simular o
   reenviar el mismo evento, hacerlo para comprobar que no se duplica el efecto
   comercial; no volver a pagar. Si no lo permite, marcar el duplicado real como
   BLOCKED y conservar como evidencia solo el contrato offline de replay.
7. Guardar evidencia redactada del resultado del panel, timestamp, HTTP status y
   correlación por hash. Mercado Pago espera HTTP 200/201 en hasta 22 segundos;
   en este adapter, HTTP 200 significa únicamente que la inbox durable aceptó
   el evento. Esperar y verificar por separado el resultado del worker y la
   lectura canónica del pago. Una simulación de un ID inexistente se encolaría y
   quedaría bloqueada; no usarla como prueba.

La pantalla de simulación valida entrega, no crea el pago ni fuerza el estado
canónico. Para aprobado/rechazado/pendiente se usan las compras de prueba
documentadas por Mercado Pago; para cancelado se abandona/cancela el checkout
antes del pago. Un simulador exitoso sin conciliación del worker **no** pasa E2E.

## Secuencia E2E — una sola corrida nueva y sintética

### Preflight sin efectos comerciales

1. OC-1 revisa el commit integrado y autoriza el plan; el dueño de QA autoriza
   ventana, host, backup, despliegue, esquema y operaciones sandbox. Verificar
   por separado el SHA que realmente esté desplegado en QA; no inferirlo de la
   fusión de PR #172/#181.
2. En QA, leer por APIs/CRUD: `staging`, host, WordPress, WooCommerce, PHP,
   estado HPOS, plugin exacto 8.11.0 y gateway. No habilitar producción. Si
   hay versiones inesperadas, HPOS desactivado, handler/API distinta o el plugin
   no está instalado/activo, parar y documentar.
3. Confirmar gates default-OFF antes de la ventana, credenciales de test por
   `/users/me`, vendedor `test_user`, app exacta, comprador distinto y
   configuración de Webhooks. Confirmar egress y URL efectiva de preferencia;
   el relay externo queda fuera.
4. Tomar baseline de stock de cada SKU autorizado y confirmar que no hay nuevos
   pedidos sandbox de esta corrida. No leer/escribir pedidos con SQL: usar
   `wc_get_order()`, CRUD de producto y/o REST autenticado de WooCommerce.
5. Acordar con el dueño si el reembolso repone inventario. Registrar esa regla
   antes de seleccionar “Restock refunded items”; ningún pedido se despacha.

### Matriz y criterios objetivos

Crear pedidos nuevos, cada uno bajo la política y límites anteriores. Nunca
reutilizar #17–#24. Registrar IDs de pedido/preferencia/pago sin PII.

| Caso | Acción autorizada | PASS objetivo |
|---|---|---|
| Checkout Blocks | Agregar un SKU sintético al carrito, cambiar datos requeridos y crear pedido con `woo-mercado-pago-basic`. | Checkout funciona con HPOS; gateway de prueba visible; `WCQA-{order_id}`, COP, SKU/cantidad y total concuerdan; no se admiten métodos/URLs de producción ni otros SKUs. |
| Aprobado | Pagar una vez con comprador/tarjeta de prueba oficial. | API canónica: app/vendedor test correctos, `live_mode=false`, `approved`, referencia/preferencia/importe/COP iguales. Woo: payment ID correcto, `processing` (o estado nativo documentado para el producto), `date_paid` presente, stock reducido exactamente una vez y `_order_stock_reduced` consistente. |
| Rechazado | Un checkout nuevo con caso oficial de rechazo. | Pago canónico `rejected`; Woo `failed` con handler 8.11.0; sin `date_paid`, sin importe pagado y stock final sin consumo neto. |
| Pendiente | Un checkout nuevo que produzca `in_process`/`pending_contingency` por método/escenario oficial. | Woo `on-hold`, sin `date_paid`, sin afirmar pagado; reserva de stock como máximo una vez (la evidencia histórica #24 reservó una vez). Verificar transición posterior/release si el caso termina cancelado. |
| Cancelado | Iniciar otro checkout y cancelarlo/abandonarlo antes de pagar. | No hay pago aprobado; pedido cancelado, sin `date_paid` ni consumo neto de stock. Si Mercado Pago creó un recurso `cancelled`, correlacionarlo; no inventar payment ID. |
| Notificación duplicada | Si el panel oficial ofrece simulación/reenvío repetible, usar el mismo `Data ID` de un pago nuevo ya procesado; no volver a pagar. | HTTP aceptado, reconciliación al mismo pedido/payment ID; ningún cambio duplicado de estado/fecha/nota comercial ni segunda reducción/reposición de stock. El replay idéntico con el mismo `x-request-id` también debe continuar pasando el contrato offline/MariaDB. Si el panel no permite repetir, este caso real queda BLOCKED, no se fabrica una firma. |
| Conciliación | Esperar worker y comparar lectura API canónica contra Woo CRUD/HPOS e inbox. | `collector_id`, `application_id`, `live_mode`, `external_reference`, preferencia, payment ID, estado, moneda, total y total reembolsado coinciden; recibo termina `done`; estados no aprobados nunca se tratan como pagados. |
| Reembolso parcial | Solo tras aprobar/implementar la allowlist de reembolso separada, emitir un reembolso nativo Woo sobre un pago nuevo aprobado, por importe inferior al total. | La petición la inicia WooCommerce 8.11.0; API canónica y `get_total_refunded()` de Woo coinciden exactamente; pedido no queda `refunded` total; la notificación no crea un segundo objeto local; stock varía solo según la regla de reposición acordada. |
| Reembolso total | En otro pago nuevo aprobado, reembolso nativo Woo del saldo restante/total autorizado. | API/Woo reflejan el total exacto y estado final `refunded`; una sola devolución y reposición de inventario exactamente según la regla acordada; callback repetido no duplica objeto ni stock. |

La consulta del pedido se hace mediante Woo CRUD (`wc_get_order`, `get_status`,
`get_date_paid`, `get_transaction_id`, `get_meta`, `get_total_refunded`,
`get_items`) y los productos mediante CRUD (`wc_get_product`,
`get_stock_quantity`). Comparar snapshots antes/después; redactar email,
dirección, nombres, tokens y request/response completos. El ID interno del inbox
se presenta como hash/correlación, no con firma, secreto ni cabeceras completas.

### Negativos de seguridad y rollback

- Con cualquiera de los gates apagado, la ruta no se registra. Solo `POST` a la
  ubicación exacta; firma inválida 401, query/IPN/cuerpo inválido 400, conflicto
  de identidad 409 y fallos temporales 503. Comprobarlo sin desactivar Basic
  Auth en otras rutas.
- Después de la ventana, retirar primero la aprobación webhook y su secreto,
  después la aprobación sandbox; restaurar la ubicación Nginx previa por el
  procedimiento autorizado, validar configuración y conservar Basic Auth
  global. No borrar evidencia ni repetir pagos para corregir el reporte.
- PASS de checkout, de simulador o de CI no autoriza primera venta. La primera
  venta requiere aprobación comercial/financiera distinta, cambio de entorno
  revisado y checklist de producción independiente.

## Preflight reanudado — evidencia de solo lectura (2026-12-05)

- `aws sts get-caller-identity` confirmó la cuenta `765761474007` bajo un rol
  `AWSReservedSSO_CodexAdmin`, coincidente con la cuenta AWS registrada en la
  documentación del proyecto. Las consultas Lightsail se limitaron a
  `us-east-1`; no se hicieron cambios AWS.
- Lightsail informa `bakata-qa-2gb` en estado `running`, etiquetado
  `Environment=qa` y `Purpose=isolated-testing`. Existe el snapshot
  `bakata-qa-recovery-20261203-1445z`, estado `available`, de ese host y con
  etiqueta `Purpose=owner-approved-recovery`. Esto demuestra que AWS conserva
  el snapshot, **no** que la tienda pueda restaurarse desde él. No se lanzó un
  clon ni se importó una copia; el restore drill y la recuperación verificada
  siguen pendientes y son un gate de operación.
- GET HTTPS anónimo, sin seguir redirecciones, devolvió `401` para `/`,
  `/wp-json/` y `/wp-json/bakata/v1/mercadopago/payment`. Esto confirma que
  Basic Auth global continúa activo. No se hizo POST, no se autenticó el
  callback y esa respuesta no prueba que la ruta esté instalada ni operativa.
- La inspección estática del candidate muestra una sola directiva
  `auth_basic off` en la ubicación Nginx exacta
  `= /wp-json/bakata/v1/mercadopago/payment`; los demás paths conservan la
  autenticación global. `qa-guard.php` requiere las aprobaciones separadas de
  sandbox y webhook, IDs de política, secreto HMAC externo y credencial de test
  distinta de producción. El egreso de reembolsos permanece denegado por
  defecto y exige además el gate/política/IDs/monto/expiry propios. **Son
  propiedades del candidate, no estado desplegado en QA.**
- Verificación offline nueva: `scripts/test-bqi-contracts.py` pasó los contratos
  de aislamiento/least-exposure y mutaciones negativas. El contrato
  `scripts/test-mp-webhook-runtime.php` pasó en el contenedor PHP fijado, con
  `--network none`. Las tres pruebas del verificador del ZIP pasaron en Python
  3.12 aislado; el artefacto devolvió `INTEGRITY_ONLY`,
  `installation_authorized=false`, SHA fijado
  `07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989` y
  `wc_tested_up_to=11.0.1`. El Python 3.10 local no soporta
  `hashlib.file_digest`; no se modificó código por esa limitación del entorno.
- Se preparó en el candidate una allowlist de refund independiente y
  default-OFF; Compose resuelto la valida con aprobación `0`, IDs vacíos, monto
  `0` y expiración `0`, excluida del CLI/bootstrap. El MU-plugin y su prueba
  offline pasaron PHP lint y **671 contratos**: ruta/ID/header/body/importe
  estrictos, TLS/no redirect, expiración máxima de cuatro horas, reserva
  atómica por ID, replay idéntico con clave nativa y bloqueo de segundo refund
  distinto. Esta es evidencia offline, no autorización ni ejecución sandbox.
- Aún no hay confirmación registrada de OC-1/OC-4 de ventana, despliegue o
  restore drill. Tampoco se inspeccionaron secretos, opciones de Woo ni se
  contactó Mercado Pago. No existe una preferencia nueva cuyo
  `notification_url` efectivo verificar. Por lo tanto no se habilita checkout,
  no se instala inbox/Nginx ni se ejecuta simulador, pago o reembolso.

## Resultado hasta recibir intervención

| Gate | Estado |
|---|---|
| Código candidate, firma, worker/inbox, CI MariaDB y controles offline | **PASS técnico/offline** |
| Compatibilidad certificada 8.11.0 con Woo 11.3.1 / Checkout Blocks / HPOS de QA | **BLOCKED runtime** |
| Webhooks oficiales en app de prueba, secreto y simulador | **BLOCKED: configuración del propietario** |
| `notification_url` exacto por preferencia, sin relay | **BLOCKED: inspección/configuración y decisión OC-1** |
| Checkout y estados nuevos en QA | **BLOCKED: gates/credenciales/autorización** |
| Reembolsos nuevos desde el gateway nativo | **BLOCKED runtime: policy default-OFF preparada y probada offline; falta revisión OC-1, autorización del dueño y payment IDs nuevos** |
| Primera venta | **NO-GO; requiere aceptación y autorización de producción separadas** |

### Referencias oficiales

- [Mercado Pago — Webhooks (Checkout Pro)](https://www.mercadopago.com.co/developers/es/docs/checkout-pro-orders/resources/notifications/webhooks): URL de prueba/producción, evento `payment`, firma `x-signature`, simulación, prioridad de URL por preferencia y respuesta HTTP.
- [Mercado Pago — Probar pagos en WooCommerce](https://www.mercadopago.com.co/developers/es/docs/woocommerce/integration-test): vendedor/comprador de prueba distintos y Checkout Pro.
- [Mercado Pago — Cuentas de prueba](https://www.mercadopago.com.co/developers/es/docs/checkout-pro-preferences/test-accounts): asociación de cuentas y credenciales.
- [Mercado Pago — Tarjetas de prueba WooCommerce](https://www.mercadopago.com.co/developers/es/docs/woocommerce/additional-content/your-integrations/test/cards).
- [Mercado Pago — Reembolsos WooCommerce](https://www.mercadopago.com.co/developers/es/docs/woocommerce/manage-orders/refunds).
