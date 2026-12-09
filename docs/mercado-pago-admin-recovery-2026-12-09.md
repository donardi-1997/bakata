# Incidencia Mercado Pago admin en PROD (2026-12-09)

Estado: fallo reproducido; shim DOM preparado, pero **indisponibilidad del
proveedor no resuelta**. **NO aplicado a PROD**:
la ventana de cambios requiere aprobación del operador. No se desvinculó la
cuenta, no se tocaron credenciales y no se cobró nada.

## Error fatal exacto

Stack real desde los logs del contenedor WP de PROD (SSM, solo lectura):

```
PHP Fatal error: Uncaught MercadoPago\Woocommerce\Api\Http\TransportException:
Unable to connect to Mercado Pago API.
  WordPressHttpClient.php:60
  Requester.php:43            -> Seller.php:810 isExpiredPublicKey('APP_USR-...')
  AbstractGateway.php:1318    -> getCredentialExpiredNotice()
  AbstractGateway.php:203     -> formFieldsHeaderSection()
  AbstractGateway.php:182     -> formFields()
  BasicGateway.php:66         -> init_form_fields()
  class-wc-payment-gateways.php:112 -> AbstractBlock.php:168 setGateway()
  AbstractBlock.php:51        -> init hook
```

`Seller::isExpiredPublicKey()` hace un GET a
`https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=...`
sin capturar `TransportException`. Con `WP_HTTP_BLOCK_EXTERNAL=true`, WordPress
devuelve `WP_Error` y el plugin lanza la excepción no capturada → HTTP 500.

## Causas identificadas

1. **Fatal**: llamada HTTP sin protección en el plugin oficial. El bloqueo
   HTTP lo reproduce, pero también puede ocurrir con timeout, DNS o TLS aunque
   el host esté permitido. La allowlist no es una corrección de contingencia.
2. **JS `innerHTML` nulo**: `mp-admin-settings.min.js` accede siempre a
   `#mp-pagination`, `#selectAllCheckbox` y `#downloadSelected`, que solo se
   renderizan si el modal de soporte tiene logs. El `Downloader` no puede leer
   `wp-content/uploads/wc-logs` porque está `root:root 0700` y Apache corre
   como `www-data`; la lista queda vacía y los elementos no existen.
3. **MIME `mixins.scss`**: el aviso observado no demuestra su causa ni que sea
   cosmético. Falta correlacionar iniciador, URL y respuesta saneada.
4. **Credenciales mixtas**: existen `_mp_public_key_prod`/`_mp_access_token_prod`
   (prefijo APP_USR) y `_mp_public_key_test`/`_mp_access_token_test` (prefijo
   TEST), sin imprimir valores. Los tres gateways de Mercado Pago están
   apagados y no hay métodos de pago disponibles. La cuenta aparece vinculada
   con datos que no cargan por el fallo HTTP anterior.

## Comparación con la distribución oficial

ZIP oficial `woocommerce-mercadopago.8.11.0.zip` SHA-256
`07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989`.
Solo se compararon tres archivos instalados con el ZIP oficial:
`woocommerce-mercadopago.php 8c547176…`, `settings.php 7af2d3f8…`,
`mp-admin-settings.min.js b00803de…`. Esto **no certifica el árbol completo**.
Bakatá Core incluye `src/Payments/MercadoPagoWebhookRuntime.php`, limitado por
sus gates a QA, aplicación fija y usuario sandbox; no es evidencia de un
webhook de producción habilitado ni probado.

## Reproducción en sandbox aislado

Sandbox Docker propio `bakata-mp-a3` (WP 7.1.5, Woo 11.3.1, MP 8.11.0 oficial,
puerto local, datos sintéticos, sin credenciales reales):

- Con `WP_HTTP_BLOCK_EXTERNAL=true` y `WP_ACCESSIBLE_HOSTS` vacío:
  se reprodujo el mismo `TransportException` y la misma pila
  (`isExpiredPublicKey → AbstractGateway → BasicGateway → AbstractBlock`),
  y el aviso de permisos de `wc-logs`.
- Tras `chown -R www-data:www-data wc-logs` + `chmod 700` y
  `WP_ACCESSIBLE_HOSTS='api.mercadopago.com'` (manteniendo el bloqueo global):
  - No hay `TransportException` ni fatal en el log.
  - La pantalla del gateway carga (HTTP 200) sin `pageerror`.
  - La guarda de `bakata-core` elimina el `innerHTML` nulo incluso si el modal
    no tiene logs.
  - Las claves sintéticas producen 401/400 de la API: comportamiento esperado
    de credenciales inválidas, no un fallo del panel.

## Corrección

- Código (este PR): `Bakata\Core\Payments\MercadoPagoAdminGuard` imprime, solo
  en pantallas de Mercado Pago y con `manage_options`, un shim local que crea
  los tres elementos si faltan. No lee credenciales, no hace red y no cambia
  datos de Mercado Pago. Prueba: `scripts/test-bakata-mp-admin-guard.php`.
- Configuración (ventana): añadir `define('WP_ACCESSIBLE_HOSTS',
  'api.mercadopago.com');` a `wp-config.php`, manteniendo
  `WP_HTTP_BLOCK_EXTERNAL=true`. Es una allowlist de un host, no un
   desbloqueo global. Permite también métodos mutadores al mismo host y no
   restringe rutas. No basta para garantizar sandbox: requiere barrera de
   salida independiente por método/ruta, identidad test verificada y ausencia
   de credenciales live en el entorno de prueba. Una red Docker interna puede
   impedir la conexión aunque WordPress permita el host.
- Infraestructura (ventana): `chown -R www-data:www-data
  wp-content/uploads/wc-logs` y `chmod 700` (conserva archivos).

## Ventana única propuesta (requiere aprobación)

1. **Respaldo**: copia root 0600 de `wp-config.php` y del árbol `wc-logs`;
   registrar propietario/modo previos y SHA-256.
2. **Preflight**: lock compartido libre, marcador de instalación ausente,
   salud WP/DB/Nginx, pin/journal de backup presentes.
3. **Aplicar**: solo con aprobación y comandos revisados por Control. No asumir
   que una línea resuelve constantes duplicadas, conectividad o excepciones.
   Para logs: verificar ruta canónica, ausencia de symlinks, uid/gid efectivos y
   permisos de cada directorio padre; preservar archivos y custodia. No ejecutar
   `chown -R` genérico sin inventario. `php -l wp-config.php`.
4. **Smoke** [GO]: `wp_remote_get` a la API de credenciales devuelve respuesta
   HTTP (no `WP_Error`); las pantallas `mercadopago-settings` y
   `wc-settings&section=woo-mercado-pago-basic` cargan sin fatal ni
   `pageerror`; ningún gateway se habilita; sin correos ni pedidos.
5. **NO-GO**: cualquier fatal nuevo, `WP_Error` persistente, cambio de
   credenciales o necesidad de desactivar `WP_HTTP_BLOCK_EXTERNAL`.
6. **Rollback**: restaurar `wp-config.php` desde la copia, verificar
   `php -l` y recargar; el `chown` puede revertirse a los valores registrados;
   el guard de código se revierte con la release anterior del runtime.

La habilitación de Checkout Pro, tarjetas, efectivo y PSE requiere además
credenciales sandbox válidas y prueba de pago aprobada/rechazada; no se
activa ningún gateway en esta ventana.

## Auditoría independiente y regresiones persistentes

- `php scripts/test-mp-upstream-outage.php /ruta/woocommerce-mercadopago`:
  usa clases del ZIP extraído con transporte offline; demuestra que el adaptador
  lanza ante `WP_Error` y que `Seller::isExpiredPublicKey()` propaga la excepción.
  No realiza red ni certifica pagos. No se parchea el proveedor.
- `php scripts/test-bakata-mp-admin-guard.php`: selección exacta de pantalla,
  capability y script local.
- `node qa/mp-admin-guard.test.mjs`: Chromium sin tráfico permitido, modal vacío,
  ausencia del modal, idempotencia, preservación de nodos y controles inertes.
  No sustituye navegación real del admin ni sandbox MP.

**NO-GO pendiente:** corrección upstream o adaptador de extensión revisado que
capture la indisponibilidad sin fingir credenciales válidas, autorización ni
respuesta exitosa de pago. No interceptar globalmente `WP_Error` para fabricar
HTTP 200/401. Debe probarse el arranque completo Woo/Blocks y admin con caída
del proveedor antes de habilitar comercio. El shim DOM no puede corregir un
fatal anterior al render.

Candidato posterior preparado, todavía no instalado:
`mercado-pago-provider-outage-candidate-2026-12-09.md`. Corrige la ruta PHP
en una copia exacta generada del ZIP y prueba Woo/Blocks/admin reales en
sandbox con fallos inyectados. No equivale a parche desplegado ni pago sandbox
real validado.
