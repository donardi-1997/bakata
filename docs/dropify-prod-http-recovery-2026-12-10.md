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

La revisión independiente señaló, y se verificó en el núcleo de WordPress fijado
(`WP_Http::block_request()`), que `http_request_host_is_external` **no**
interviene en el bloqueo: se usa en `wp_http_validate_url()` para protección
SSRF. El fallback propuesto fue retirado.

`WP_Http::block_request()` solo consulta `WP_HTTP_BLOCK_EXTERNAL` y
`WP_ACCESSIBLE_HOSTS` (lista separada por comas, host exacto o wildcard). La
corrección es una configuración centralizada definida **antes** de la constante:
`WP_ACCESSIBLE_HOSTS='api.dropi.co,api.mercadopago.com'` (más otros hosts
comerciales autorizados si aplica), manteniendo `WP_HTTP_BLOCK_EXTERNAL=true`.

`ProviderHttpAccess` conserva el guard `pre_http_request` y el alta condicional
de la constante, y endurece las peticiones al proveedor: `sslverify=true`,
`redirection=0` y métodos acotados (GET/HEAD/POST/PUT/PATCH/DELETE). El test
unitario cubre guard, TLS, redirects, métodos y filtros registrados.

Regresión real con WordPress en sandbox (`scripts/wp-http-block-probe.sh`,
escenario `http-block`) ejecutando `WP_Http::block_request()`:

| Allowlist | dropi categories | dropi products | MP payments | example.invalid |
|---|---|---|---|---|
| `api.mercadopago.com` | bloqueado | bloqueado | permitido | bloqueado |
| `api.dropi.co,api.mercadopago.com` | permitido | permitido | permitido | bloqueado |
| `api.dropi.co` | permitido | permitido | bloqueado | bloqueado |

La primera fila reproduce el error original; la segunda lo resuelve sin
desbloquear nada más. PASS 15.2 s (`WP_HTTP_BLOCK_PROBE_OK`).

## Plan de intervención productiva (requiere autorización específica)

1. Integrar el PR solo con Full CI verde en el SHA exacto.
2. A3 verifica en el host, en solo lectura, el build desplegado y las
   constantes efectivas (`WP_HTTP_BLOCK_EXTERNAL`, `WP_ACCESSIBLE_HOSTS`).
3. A3 aplica la configuración centralizada en la ventana autorizada y A1
   confirma el procedimiento de despliegue y la identidad de la release.
4. Verificación visual en Chrome: categorías cargadas y catálogo con productos,
   precio y stock. El incidente no se cierra solo porque desaparezca el aviso.

## Límites

No se importaron productos, no se generaron pedidos, no se modificó TEST y no se
consultó al proveedor fuera de la lectura ya autorizada. El claim compartido
`window-0004` del bus no se tocó. El diagnóstico del host y el despliegue quedan
pendientes de coordinación con A3/A1.
