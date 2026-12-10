# Checkout Pro Mercado Pago — sandbox local y evidencia, 2026-12-10

**Estado: sandbox operativo; vinculación sandbox pendiente del operador.**
No se modificó PROD ni TEST, no se desvinculó ninguna cuenta y no se ejecutó
ningún cobro. Este documento no declara aceptación comercial: registra lo
observado y lo que sigue bloqueado.

## Entorno Docker aislado entregado

- Archivo: `infra/mp-sandbox/compose.yaml` (proyecto propio
  `bakata-mp-sandbox`, volúmenes y red propios).
- URL local exacta: **`http://localhost:8091`** (solo `127.0.0.1`).
- Admin: `http://localhost:8091/wp-admin/` con usuario `bakata_mp`. La
  contraseña está en `infra/mp-sandbox/.env`, ignorado por Git; no se
  imprime ni se comparte.
- Servicios: WordPress `wordpress@sha256:5514072…` (puerto local), MariaDB
  `mariadb@sha256:3142de5…` en red interna sin puertos, y WP-CLI efímero para
  aprovisionamiento.
- Runtime observado: WordPress `7.1.5`, WooCommerce `11.3.1`, PHP `8.3.37`,
  HPOS activo (`OrdersTableDataStore`), moneda COP, país CO, HPOS con
  `woocommerce_custom_orders_table_enabled=yes`.
- Catálogo sintético: `QA-SYN-001`, `QA-SYN-002`, `QA-SYN-003`, virtuales,
  stock 10, precios 59.900 / 89.900 / 29.900 COP.
- Checkout Blocks: `/checkout/`; checkout clásico: `/checkout-clasico/`.

## Plugin oficial

- `woocommerce-mercadopago` **8.11.0**, instalado desde el ZIP oficial con
  SHA-256 `07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989`.
- WooCommerce `11.3.1`, SHA-256
  `1502600c738840f7f9ebfa2f11e1aaff087221a5fc5a2006c51be2d874ae2a09`.
- `scripts/mp_sandbox.py` rechaza cualquier ZIP con otro hash antes de copiarlo
  a `fixtures/`.

## Vinculación nativa

La vinculación la realiza el operador en su navegador desde
`http://localhost:8091/wp-admin/admin.php?page=mercadopago-settings` con el
botón nativo **Vincular mi cuenta**. El plugin crea la integración y obtiene las
credenciales; **no se solicitan Access Token ni Public Key manuales**.

Sondeo de compatibilidad del callback (2026-12-10, ejecutado dentro del
contenedor WordPress con el plugin oficial): `getIntegrationLoginUrl('MCO')`
devolvió HTTP `200` con las claves `integration_id`, `onboarding_url` e `id`.
El callback HTTP sobre `localhost` fue aceptado al crear la integración; no se
imprimió la URL, no se vinculó ninguna cuenta y no se leyó ninguna credencial.
Si el retorno final del navegador falla, el README documenta las alternativas
(TLS local, túnel autorizado o credenciales manuales custodiadas).

Pasos exactos: ver `infra/mp-sandbox/README.md`. Al volver del panel de
Mercado Pago, verificar la identidad efectiva con:

```powershell
python scripts/mp_sandbox.py verify-seller
```

La verificación consulta `/users/me` con el token de prueba y solo publica
`id`, `site_id`, `tags`, `test_user` y la coincidencia con
`BAKATA_MP_EXPECTED_SELLER_ID`. Si el vendedor no es `test_user`, el checkout
queda deshabilitado.

## Estado sin credenciales (evidencia)

Salida de `wp mp-sandbox-status` antes de vincular:

```json
{"host_is_local":true,"ready":false,"test_mode":true,"test_user":false,"has_test_token":false,"token_collision":false,"production_credentials_present":false,"application_id":"","site_id":"","collector_id":"","gateway_enabled":true,"debug_mode":"no"}
```

- **No hay credenciales productivas**: `production_credentials_present=false`,
  `application_id` y `collector_id` vacíos, token de prueba ausente.
- Modo prueba forzado por el MU-plugin (`test_mode=true`), debug apagado.
- Solo Checkout Pro habilitado como gateway; el resto se desactiva en el
  aprovisionamiento.
- Conectividad desde el contenedor WordPress: `api.mercadopago.com` respondió
  HTTP 403 anónimo, TLS verificado (`ssl_verify_result=0`), sin redirects.

## Controles y límites

`mp-sandbox-guard.php` bloquea todo HTTP saliente salvo el host exacto
`api.mercadopago.com` con TLS verificado, sin redirects y métodos/rutas
acotados; bloquea correo; fuerza modo prueba y debug apagado; exige
`test_user` + token de prueba + ausencia de colisión con el token productivo
para habilitar pagos; restringe SKUs, cantidades, moneda y total; y deja los
reembolsos por API deshabilitados por defecto.

El callback nativo en este sandbox es HTTP sobre `localhost`. Si Mercado Pago
exige HTTPS o un host público, la vinculación devolverá
`onboarding_error=true`. Alternativas (TLS local, túnel autorizado o
credenciales manuales custodiadas) están documentadas en el README; **no se
contrató ningún túnel ni se expuso ningún servicio**.

## Pruebas ejecutadas

| Suite | Resultado |
|---|---|
| `php scripts/test-mp-webhook-runtime.php` (incluye nuevos casos fuera de orden) | PASS: intake firmado, duplicado, ocho estados, reintentos acotados y evento viejo que no retrocede |
| `php scripts/test-bpr-mercadopago-signature.php` | PASS: HMAC, expiración, replay, aislamiento de scope |
| `php scripts/test-mp-preference-recovery.php` | PASS: correlación, deduplicación y revocación |
| `php scripts/test-bakata-mp-admin-guard.php` | PASS: 14 contratos de pantalla/capability/sin red |
| Inbox MariaDB en sandbox (`test-mp-webhook-queue-ci.php`) | PASS: 29 comprobaciones de cola, dedupe, lease, reintento y privacidad |
| `python scripts/bci.py fast` | PASS: 45 pass, 5 skip, 0 fail |
| `python -m unittest test_bci_mp_sandbox -v` | PASS: 8 contratos del sandbox |
| `python scripts/mp_sandbox.py verify-order --self-test` | PASS: 23 casos de comparación pago canónico ↔ pedido Woo/HPOS (vendedor, app, `live_mode`, referencia, preferencia, moneda, importe, reembolso, estado Woo, `date_paid`, stock, catálogo e identidad de pago) |

El contrato de reconciliación con el runtime real del plugin
(`test-mp-webhook-reconciler-runtime.php`) sigue siendo una suite de Full CI:
exige el plugin inactivo y un bootstrap aislado, condiciones distintas a este
sandbox con el plugin activo. No se declara ejecutada aquí.

## Coordinación

- **A3**: handoff reutilizado desde `Bakata-PROD-Custody/2026-12-10`
  (`preparation-dossier`, `commercial-validation-matrix`, `checkout-proof`).
  `mp-sandbox-intake.py` se revisó: valida custodia local de un archivo de
  credenciales sin imprimir valores; no se usa porque la vinculación nativa es
  la vía primaria.
- **A5**: se recibió su handoff `handoff/a6-mp-sandbox-draft` (`d2e7131`,
  `infra/mp-sandbox/`) y se preservó en el historial de esta rama; A6 lo
  endureció y ejecutó. Para el issue #516 se comparte el contrato de estados y
  claves de idempotencia; CS solo lee, nunca escribe pedidos ni pagos.
- **A4 / PR #519**: BAB configurable con A6 sigue abierto; no se envían
  mensajes A6 por el bus hasta su integración. #516 se coordina por GitHub.

## Pendiente para cerrar el goal

1. El operador completa la vinculación sandbox y confirma `test_user`.
2. Primer pago sandbox aprobado, verificado por API canónica + Woo CRUD/HPOS
   (estado, `date_paid`, payment ID, stock, reembolsos), sin tomar la URL de
   retorno como prueba.
3. Casos rechazado, pendiente y cancelado; reembolso parcial/total solo si se
   autoriza la política de reembolsos.
4. Webhook real: bloqueado en localhost por falta de callback público; se
   mantienen los contratos firmados offline y la inbox durable.
5. Evidencia sanitizada final y handoff a A3 para aceptación comercial.
