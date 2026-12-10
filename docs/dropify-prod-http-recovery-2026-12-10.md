# Dropify HTTP bloqueado en PROD — diagnóstico y corrección (2026-12-10)

Estado: diagnóstico de solo lectura en PROD y corrección en PR. **No se ha
modificado PROD, TEST, IAM, firewall ni egress.** Coming soon se mantiene.

## Observación en vivo (OpenCode Browse, Chrome)

- Pestaña propia A4 (`Bakata-A4`), sin tocar las pestañas de Mercado Pago de A6.
- URL: `https://bakata.store/wp-admin/admin.php?page=dropi-products`
- Sesión de administrador ya existente (`bakata_admin`); no se capturaron
  credenciales ni cuerpos HTTP.
- La página carga (HTTP 200) y muestra:
  - `Dropi: User has blocked requests through HTTP to the URL: https://api.dropi.co/integrations/categories/.`
  - Tabla: `No hay productos disponibles.`
- Plugins visibles: Bakatá Core **0.8.0**, Dropify **4.7.3**, WordPress 7.1.5.

## Causa raíz

La cadena observada y documentada es:

1. El runtime de PROD define `WP_HTTP_BLOCK_EXTERNAL=true` y no define
   `WP_ACCESSIBLE_HOSTS` (auditoría SSM 2026-12-09 registrada en
   `docs/mvp-dropify-commercial-recovery.md` y
   `docs/commercial-funnel-readiness-audit-2026-12-09.md`).
2. `WP_Http::block_request()` rechaza `api.dropi.co` antes de cualquier
   transporte, por eso el error aparece sin petición de red saliente.
3. El catálogo vacío es el mismo bloqueo aplicado a los endpoints de productos.

Inferencia pendiente de confirmar en el host: PROD ejecuta un build anterior a
`87e6d7e` ("Intelligence: scope provider HTTP access to the commercial
connector", integrado en main el 2026-12-10), que añadió
`ProviderHttpAccess::register()`. Bakatá Core 0.8.0 no distingue builds, así que
la versión visible no lo demuestra por sí sola. Alternativa: un mu-plugin define
`WP_ACCESSIBLE_HOSTS` sin incluir `api.dropi.co`; una constante ya definida no se
puede ampliar. A3 debe verificar el build desplegado y las constantes efectivas
en una ventana de solo lectura.

## Por qué no debilita Intelligence

- El lector aislado de Intelligence usa su propio contenedor y configuración
  (`infra/research-worker/live-wp-config.php`: bloqueo global y
  `WP_ACCESSIBLE_HOSTS='api.dropi.co'`), y no usa `WP_Http` de WordPress.
- La corrección mantiene `WP_HTTP_BLOCK_EXTERNAL=true`. Solo exime al conector
  comercial para el host exacto `api.dropi.co`, esquema `https`, rutas bajo
  `/integrations/` y cuando la pila de llamadas está dentro de
  `/plugins/wc-dropi-integration/`.
- Cualquier otro llamante de WordPress, incluido Intelligence, sigue bloqueado.

## Corrección y regresión

`ProviderHttpAccess::register()` añade además el filtro oficial
`http_request_host_is_external` como fallback de mínimo privilegio cuando
`WP_ACCESSIBLE_HOSTS` ya está definido por otro proveedor (por ejemplo Mercado
Pago). Se conserva el guard `pre_http_request`.

`scripts/test-provider-http-access.php` cubre: host exacto, conector permitido,
otro llamante denegado, HTTP plano denegado, ruta fuera de `/integrations/`
denegada, host ajeno intacto y ambos filtros registrados. El test se añadió al
paso de Supplier foundation de `ci.yml` (paralelo y serial), por lo que ya es una
regresión obligatoria de Full CI.

## Plan de intervención productiva (requiere autorización específica)

1. Integrar el PR solo con Full CI verde en el SHA exacto.
2. A3 ejecuta la intervención productiva y verifica en el host el build
   desplegado, `WP_HTTP_BLOCK_EXTERNAL` y `WP_ACCESSIBLE_HOSTS` efectivos.
3. A1 confirma el procedimiento de despliegue y la identidad de la release.
4. Verificación visual en Chrome: las categorías cargan y el catálogo muestra
   productos con precio y stock. El incidente no se cierra solo porque
   desaparezca el aviso.

## Límites

No se importaron productos, no se generaron pedidos, no se modificó TEST y no se
consultó al proveedor fuera de la lectura ya autorizada. El diagnóstico del host
y el despliegue quedan pendientes de coordinación con A3/A1.
