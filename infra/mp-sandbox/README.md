# Mercado Pago Checkout Pro sandbox (local)

Entorno Docker aislado para vincular una cuenta **sandbox** de Mercado Pago con
el plugin oficial de WooCommerce y validar Checkout Pro en `localhost`. No es
QA, TEST ni PROD y no se despliega en ningún host.

## Handoff

Continúa el borrador de A5 `handoff/a6-mp-sandbox-draft` (commit `d2e7131`,
`infra/mp-sandbox/`), preservado en el historial de esta rama. A6 lo endureció:
verificación SHA-256 de los ZIP oficiales, guard de egress/correo/modo prueba,
productos sintéticos, HPOS verificado, orquestador reproducible y contratos
automatizados. El borrador original no se había ejecutado; este sandbox sí.

## Requisitos

- Docker Desktop en Linux containers.
- ZIP oficial de WooCommerce `11.3.1` y del plugin
  `woocommerce-mercadopago` `8.11.0`. El script verifica estos SHA-256:
  - MP: `07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989`
  - Woo: `1502600c738840f7f9ebfa2f11e1aaff087221a5fc5a2006c51be2d874ae2a09`

## Arranque

Desde la raíz del worktree:

```powershell
python scripts/mp_sandbox.py up `
  --mp-zip C:\ruta\mercadopago-woocommerce-8.11.0.zip `
  --woo-zip C:\ruta\woocommerce.11.3.1.zip
```

El comando genera `infra/mp-sandbox/.env` (ignorado por Git, modo 0600),
copia los ZIP verificados a `fixtures/` (ignorado), levanta MariaDB + WordPress y
aprovisiona WP 7.1.5, WooCommerce 11.3.1, Mercado Pago 8.11.0 oficial y HPOS.

## URLs

| Destino | URL |
|---|---|
| Tienda | `http://localhost:8091/` |
| Catálogo | `http://localhost:8091/shop/` |
| Admin | `http://localhost:8091/wp-admin/` |
| Ajustes Mercado Pago | `http://localhost:8091/wp-admin/admin.php?page=mercadopago-settings` |
| Checkout Blocks | `http://localhost:8091/checkout/` |
| Checkout clásico | `http://localhost:8091/checkout-clasico/` |

Usuario admin: el valor `WP_ADMIN_USER` de `.env` (por defecto `bakata_mp`).
La contraseña está en `WP_ADMIN_PASSWORD` dentro de
`infra/mp-sandbox/.env`; no se imprime en consola ni se envía por BAB.

## Vinculación nativa (la hace el operador)

Usa el mecanismo nativo del plugin; no se pegan Access Token ni Public Key.

1. Abrir `http://localhost:8091/wp-admin/` e iniciar sesión con el usuario local.
2. Ir a **WooCommerce → Mercado Pago**.
3. En la tarjeta de vinculación, elegir **Colombia** y pulsar
   **Vincular mi cuenta** (el botón `mp-integration-auth-login`).
4. En la pestaña de Mercado Pago, iniciar sesión con la cuenta **vendedor de
   prueba** (el operador la teclea; el agente nunca la recibe).
5. Autorizar la integración. Mercado Pago redirige al callback local
   `?wc-api=WC_WooMercadoPago_Integration_Webhook&integration_id=...`; el plugin
   intercambia el `integration_id` por credenciales de producción y prueba.
6. Volver a los ajustes. El sandbox fuerza **modo prueba**; aun así comprobar que
   la pantalla muestra la cuenta vinculada y el modo Test.
7. Verificar la identidad efectiva del vendedor:

```powershell
python scripts/mp_sandbox.py verify-seller
```

El comando consulta `/users/me` con el token de prueba y muestra solo `id`,
`site_id`, `tags`, `test_user` y si coincide con
`BAKATA_MP_EXPECTED_SELLER_ID`. El checkout permanece deshabilitado hasta
obtener una respuesta HTTP 200 de un vendedor de prueba colombiano (`MCO`,
`test_user`, ID válido y coincidencia con el ID esperado si está configurado).
La prueba local dura 15 minutos, se invalida al cambiar token, aplicación o ID
esperado, y se elimina al iniciar otra vinculación o repetir la verificación.
Ejecuta `verify-seller` nuevamente antes de pagar o conciliar si caducó.
No imprime tokens.

## Verificación de un pago sandbox

La URL de retorno **no** es prueba de pago. Tras completar un checkout, comparar
el pago canónico de Mercado Pago contra el pedido WooCommerce/HPOS:

```powershell
python scripts/mp_sandbox.py verify-order <order_id> --sync
```

`--sync` invoca primero el método nativo `syncOrderStatus()` del plugin. El
verificador exige vendedor `test_user`, sitio `MCO`, app vinculada, un único
payment ID, `live_mode=false`, referencia `WCQA-{order_id}`, preferencia, COP,
importe, total reembolsado, estado Woo permitido, `date_paid` y stock reducido.
Imprime solo IDs, importes, estados y códigos de fallo; nunca token, datos del
comprador ni payload completo. La lógica de comparación se prueba sin red con:

```powershell
python scripts/mp_sandbox.py verify-order --self-test
```

## Crear la aplicación en Mercado Pago

La vinculación nativa crea la integración de WooCommerce en la cuenta del
vendedor. No hace falta crear una aplicación a mano ni copiar credenciales. Si
el panel de Mercado Pago pide elegir un país, usar Colombia (`MCO`). Para
webhooks reales hace falta una URL pública HTTPS; `localhost` no es alcanzable
desde Mercado Pago, así que en este sandbox la entrega real de webhooks queda
fuera de alcance y se valida con contratos firmados offline.

## HTTPS / callback

- Sondeo de compatibilidad 2026-12-10: la API de onboarding de Mercado Pago
  aceptó el callback HTTP sobre `localhost` y respondió `status=200` con
  `integration_id` y `onboarding_url` (la URL no se imprimió ni se guardó). La
  creación de la integración local es compatible; si la redirección final del
  navegador falla, aplicar las opciones siguientes.
- El callback nativo es `WC()->api_request_url('WC_WooMercadoPago_Integration_Webhook')`,
  que en este sandbox es HTTP sobre `localhost`. Si Mercado Pago rechaza ese
  callback (por exigir HTTPS o un host público), la pantalla vuelve con
  `onboarding_error=true`.
- Opción A, si exige HTTPS pero acepta localhost: servir el sandbox con TLS
  local. Requiere un certificado de confianza local y no se implementa sin
  aprobación.
- Opción B, si exige URL pública: un túnel HTTPS temporal **solo con
  autorización explícita del operador**. No se contrata ni se expone nada por
  defecto.
- Opción C, alternativa no preferida: cargar credenciales de prueba manualmente
  en la pantalla avanzada del plugin desde el gestor de custodia del operador.
  `mp-sandbox-intake.py` de A3 puede validar la custodia local sin imprimir
  valores, pero este sandbox no las solicita ni las lee.

## Controles de seguridad del sandbox

- WordPress publica solo en `127.0.0.1`; MariaDB no publica puertos y vive en
  una red interna. El único servicio con salida es WordPress.
- `WP_HTTP_BLOCK_EXTERNAL=true` con `WP_ACCESSIBLE_HOSTS=api.mercadopago.com`.
- MU-plugin `mp-sandbox-guard.php`: solo permite el host exacto de la API, HTTPS,
  TLS verificado, sin redirects y métodos/rutas acotados; bloquea correo; fuerza
  modo prueba y debug apagado; solo habilita Checkout Pro si el vendedor es
  `test_user`, el token de prueba existe y no es idéntico al de producción.
- Solo SKUs `QA-SYN-001..003`, cantidades 1–3, COP y total ≤ 300.000.
- Reembolsos por API deshabilitados por defecto (`BAKATA_MP_SANDBOX_REFUNDS=0`).
- Ningún gateway distinto de Checkout Pro está activo y no se envían correos.

## Operación

```powershell
python scripts/mp_sandbox.py status
python scripts/mp_sandbox.py logs --tail 200
python scripts/mp_sandbox.py down            # conserva volúmenes
python scripts/mp_sandbox.py down --volumes  # destruye datos locales
```

Al terminar, revocar la integración sandbox desde el panel de Mercado Pago si el
operador ya no la necesita, y destruir los volúmenes locales. Las credenciales
obtenidas por la vinculación quedan en la base local del sandbox, nunca en Git,
BAB, logs o conversaciones.

## Límites

Un `200` de retorno del navegador **no** prueba un pago. La evidencia de pago es
la lectura canónica de Mercado Pago (payment, estado, importe, moneda,
referencia, vendedor) contrastada con el pedido WooCommerce por CRUD/HPOS
(estado, `date_paid`, payment ID, reembolsos, `_order_stock_reduced`, stock).
