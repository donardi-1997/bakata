# Recuperación del acceso HTTP de Dropify (incidencia P0)

Fecha: 2026-12-10. Estado: diagnóstico cerrado; corrección preparada, **pendiente de despliegue autorizado**.
No se contactó al proveedor y no se modificó PROD.

## Síntoma

En `bakata.store/wp-admin/admin.php?page=dropi-products`, Dropify muestra
«User has blocked requests through HTTP to the URL:
https://api.dropi.co/integrations/categories/» y la tabla de productos está vacía.

## Evidencia read-only en PROD

- `WP_HTTP_BLOCK_EXTERNAL=true`; `WP_ACCESSIBLE_HOSTS` **no definido**; `DISABLE_WP_CRON=true`;
  entorno `staging`; `home=https://bakata.store`.
- Filtros `pre_http_request`: ninguno. `http_request_args`: ninguno.
  `http_request_host_is_external`: solo el callback core `allowed_http_request_hosts`.
- MU-plugins presentes: únicamente `bakata-mvp-admin-guard.php` (guarda de admin, sin política HTTP).
- Sin restricción de egress a nivel de host: nftables solo tiene tablas estándar `ip/ip6 nat/filter`.
- El plugin comercial `wc-dropi-integration` usa HTTP nativo de WordPress:
  `wp_remote_get/post/request` en `clasess/models/ProductsModel.php`, `clasess/Dropi.php`,
  `clasess/models/OrdersModel.php`; endpoints `https://api.dropi.co/integrations/`
  (`clasess/Constants.php:41-42`).
- Datos: `wp_dropi_tokens=1`; no se encontraron tablas de productos Dropify; 0 posts de producto.
  La tabla vacía es coherente con la API bloqueada y la ausencia de sincronización.
- El **lector aislado de Intelligence no usa WP HTTP**: tiene proxy, identidad y secreto propios.
  Este bloqueo no lo causa el aislamiento del lector.

## Causa

El endurecimiento de WordPress bloquea todas las peticiones externas y no hay allowlist.
Dropify, que es un plugin comercial nativo, queda bloqueado antes de llegar al transporte.

## Corrección de mínimo privilegio

MU-plugin independiente `infra/research-worker/mu-plugins/bakata-provider-http.php`:

- Define `WP_ACCESSIBLE_HOSTS='api.dropi.co'` solo si no existe. Ningún otro host se abre.
- Guard `pre_http_request` (prioridad 1): para ese host solo permite HTTPS bajo `/integrations/`
  y solo si la llamada se origina en el conector comercial (frame del backtrace en
  `/plugins/wc-dropi-integration/`, que el usuario no puede falsificar).
- Cualquier otro caller, host, esquema o ruta recibe `WP_Error`; el bloqueo global se mantiene.
- No depende del release de Intelligence: los MU-plugins viven en el volumen de WordPress.
  Esto evita bloquear Dropify comercial por una dependencia exclusiva de Intelligence.

## Despliegue (A3)

1. Copiar el archivo a `/var/www/html/wp-content/mu-plugins/` como `root:root` 0644.
2. Verificar sin contactar al proveedor: `WP_ACCESSIBLE_HOSTS` definido y un único filtro
   `pre_http_request` a prioridad 1.
3. En una ventana de acceso autorizada, comprobar en Dropify que cargan las categorías y que
   la tabla de productos se puebla.
4. Rollback: eliminar el archivo; el siguiente request deja de tener la allowlist.

## Criterios de aceptación

- Categorías visibles y productos listados en Dropify dentro de la ventana autorizada.
- Ningún otro host externo accesible; sin cambios en la red ni en el aislamiento del lector.
- Sin publicación automática de productos ni gastos.

## Pruebas

`php scripts/test-provider-http-mu-plugin.php`: allowlist exacta, guard único a prioridad 1,
caller no autorizado denegado, otros hosts intactos, respuesta previa preservada y HTTP plano
denegado.
