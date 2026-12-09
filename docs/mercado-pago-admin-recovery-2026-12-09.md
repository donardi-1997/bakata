# Incidencia Mercado Pago admin en PROD (2026-12-09)

Estado: causa raíz reproducida y correcciones preparadas. **NO aplicado a PROD**:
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

1. **Fatal**: llamada HTTP sin protección en el plugin oficial, disparada por
   la restricción de salida de Bakatá. No es corrupción del plugin.
2. **JS `innerHTML` nulo**: `mp-admin-settings.min.js` accede siempre a
   `#mp-pagination`, `#selectAllCheckbox` y `#downloadSelected`, que solo se
   renderizan si el modal de soporte tiene logs. El `Downloader` no puede leer
   `wp-content/uploads/wc-logs` porque está `root:root 0700` y Apache corre
   como `www-data`; la lista queda vacía y los elementos no existen.
3. **MIME `mixins.scss`**: WooCommerce incluye fuentes SCSS que importan
   `mixins`; el navegador las solicita como CSS y recibe HTML. Es un aviso
   cosmético, no la causa del fatal ni del panel vacío.
4. **Credenciales mixtas**: existen `_mp_public_key_prod`/`_mp_access_token_prod`
   (prefijo APP_USR) y `_mp_public_key_test`/`_mp_access_token_test` (prefijo
   TEST), sin imprimir valores. Los tres gateways de Mercado Pago están
   apagados y no hay métodos de pago disponibles. La cuenta aparece vinculada
   con datos que no cargan por el fallo HTTP anterior.

## Comparación con la distribución oficial

ZIP oficial `woocommerce-mercadopago.8.11.0.zip` SHA-256
`07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989`.
Los SHA-256 instalados coinciden exactamente con el ZIP oficial:
`woocommerce-mercadopago.php 8c547176…`, `settings.php 7af2d3f8…`,
`mp-admin-settings.min.js b00803de…`. No hay personalización de Bakatá en el
plugin; Bakatá Core añade su webhook/conciliador propio en
`src/Payments/MercadoPagoWebhookRuntime.php`.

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
  desbloqueo global.
- Infraestructura (ventana): `chown -R www-data:www-data
  wp-content/uploads/wc-logs` y `chmod 700` (conserva archivos).

## Ventana única propuesta (requiere aprobación)

1. **Respaldo**: copia root 0600 de `wp-config.php` y del árbol `wc-logs`;
   registrar propietario/modo previos y SHA-256.
2. **Preflight**: lock compartido libre, marcador de instalación ausente,
   salud WP/DB/Nginx, pin/journal de backup presentes.
3. **Aplicar**: edición exacta de `wp-config.php` (una línea) + `chown/chmod`;
   `php -l wp-config.php`.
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
