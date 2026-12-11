# Dropify PROD HTTP recovery — runbook de intervención mínima

Fecha: 2026-12-10. Estado: **preparado, sin ejecutar**. No se ha modificado PROD,
TEST, IAM, firewall, egress ni configuración productiva.

## Objetivo y criterio de éxito

Que el operador vea en
`https://bakata.store/wp-admin/admin.php?page=dropi-products`:

- categorías reales cargadas;
- tabla de productos poblada;
- imágenes, precios, stock y filtros funcionales;
- ausencia del bloqueo HTTP original.

No se cierra la incidencia por CI verde ni por desaparición del aviso: se exige
la verificación visual en Chrome y que el funcionamiento no dependa de una
apertura de red accidental.

## Evidencia read-only recogida

| Comprobación | Resultado |
|---|---|
| `wp-config.php` | `define('WP_ACCESSIBLE_HOSTS', 'api.mercadopago.com');` (solo MP) |
| `WP_HTTP_BLOCK_EXTERNAL` | activo en el runtime (auditorías previas; bloqueo confirmado por el error) |
| `ProviderHttpAccess.php` desplegado | **ausente** en `bakata-core` 0.8.0 |
| mu-plugins | solo `bakata-mvp-admin-guard.php`; sin constantes HTTP |
| Contenedor WP | `bakata-recovery-wp-v3-20261208` (WordPress 7.1.5, Dropify 4.7.3) |
| Red del contenedor | `bakata-recovery-internal-v3-20261208`, `Internal=true`, bridge, IP 172.20.0.3, sin gateway |
| Red bridge del host | 172.17.0.0/16, gateway 172.17.0.1 |
| DNS | contenedor → 127.0.0.11 → host 127.0.0.53 |
| Firewall | `DOCKER-USER` ya contiene reglas de un piloto de egress previo |

Conclusión: hay **dos causas independientes**. (1) `WP_ACCESSIBLE_HOSTS` está
definido sin `api.dropi.co`, y una constante ya definida no se puede ampliar
desde el plugin. (2) El contenedor está en una red interna sin salida, incluso
si la constante se corrigiera.

## Alcance

Permitido en la ventana autorizada:

- editar una línea de `wp-config.php` (allowlist), con respaldo y rollback;
- conectar temporalmente el contenedor WP a la red bridge y aplicar reglas
  iptables acotadas a su IP de bridge, o un proxy con allowlist;
- recargar Apache y verificar la página;
- deshacer todo al final de la ventana.

Prohibido: importar productos, crear pedidos, habilitar F/G, modificar TEST,
tocar Coming soon, alterar `window-0004`, ampliar IAM o abrir el firewall a
internet general.

## Autorizaciones específicas requeridas

1. A3/operador: ventana productiva y ejecución de cambios de red/iptables.
2. A3/operador: edición de `wp-config.php` en el volumen de PROD.
3. A1: procedimiento de verificación y comunicación de release.
4. A4: verificación visual en Chrome (pestaña propia `Bakata-A4`).

Sin las cuatro, este runbook no se ejecuta.

## Preflight (solo lectura)

```bash
WP=bakata-recovery-wp-v3-20261208
docker inspect $WP --format '{{.State.Health.Status}} {{.State.Running}}'
docker exec $WP grep -n "WP_ACCESSIBLE_HOSTS\|WP_HTTP_BLOCK_EXTERNAL" /var/www/html/wp-config.php
docker network inspect bakata-recovery-internal-v3-20261208 --format '{{.Internal}}'
iptables -S DOCKER-USER
```

## Ventana: respaldo

```bash
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
WP=bakata-recovery-wp-v3-20261208
mkdir -p /var/backups/bakata/dropify-window-$STAMP
docker cp $WP:/var/www/html/wp-config.php /var/backups/bakata/dropify-window-$STAMP/wp-config.php
sha256sum /var/backups/bakata/dropify-window-$STAMP/wp-config.php
iptables -S DOCKER-USER > /var/backups/bakata/dropify-window-$STAMP/docker-user.rules
docker inspect $WP > /var/backups/bakata/dropify-window-$STAMP/wp-container.json
```

## Cambio 1 — centralizar la allowlist

```bash
docker exec $WP cp -a /var/www/html/wp-config.php /var/www/html/wp-config.php.bak-$STAMP
docker exec $WP sed -i "s|define('WP_ACCESSIBLE_HOSTS', 'api.mercadopago.com');|define('WP_ACCESSIBLE_HOSTS', 'api.dropi.co,api.mercadopago.com');|" /var/www/html/wp-config.php
docker exec $WP grep -n "WP_ACCESSIBLE_HOSTS" /var/www/html/wp-config.php
docker exec $WP php -l /var/www/html/wp-config.php
docker exec $WP apache2ctl graceful
```

Rollback:

```bash
docker exec $WP cp -a /var/www/html/wp-config.php.bak-$STAMP /var/www/html/wp-config.php
docker exec $WP apache2ctl graceful
```

## Cambio 2 — egress comercial restringido

### Opción A (mínima, sin contenedor nuevo)

```bash
WP=bakata-recovery-wp-v3-20261208
TAG=bakata-dropify-window-$STAMP
docker network connect bridge $WP
WP_IP=$(docker inspect $WP --format '{{(index .NetworkSettings.Networks "bridge").IPAddress}}')
PID=$(docker inspect -f '{{.State.Pid}}' $WP)
nsenter -t $PID -n ip route add default via 172.17.0.1

# Resolver IPs al inicio de la ventana (no se guardan como permanentes)
DROPIFY_IPS=$(getent ahostsv4 api.dropi.co | awk '{print $1}' | sort -u)
MP_IPS=$(getent ahostsv4 api.mercadopago.com | awk '{print $1}' | sort -u)

iptables -I DOCKER-USER 1 -s $WP_IP -m comment --comment $TAG -p udp --dport 53 -j ACCEPT
iptables -I DOCKER-USER 1 -s $WP_IP -m comment --comment $TAG -p tcp --dport 53 -j ACCEPT
for ip in $DROPIFY_IPS $MP_IPS; do
  iptables -I DOCKER-USER 1 -s $WP_IP -d $ip -m comment --comment $TAG -p tcp --dport 443 -j ACCEPT
done
iptables -A DOCKER-USER -s $WP_IP -m comment --comment $TAG -j DROP
```

Comprobación de DNS (sin consultar la API):

```bash
docker exec $WP php -r 'var_dump(gethostbyname("api.dropi.co"));'
```

Rollback:

```bash
iptables -S DOCKER-USER | grep -- "$TAG" | sed 's/^-A /-D /' | while read -r rule; do iptables $rule; done
nsenter -t $PID -n ip route del default via 172.17.0.1 || true
docker network disconnect bridge $WP
```

### Opción B (proxy allowlist)

Contenedor proxy dual-homed (red interna + bridge) que solo permita
`CONNECT api.dropi.co:443` y `CONNECT api.mercadopago.com:443`, con
`WP_PROXY_HOST`/`WP_PROXY_PORT` en `wp-config.php`. Evita fijar IPs y mantiene
WP en la red interna, a costa de un contenedor y configuración adicionales.

Recomendación: A para una ventana corta y verificable; B si se repetirá.

## Verificación funcional

1. Recargar en Chrome la pestaña propia `Bakata-A4`:
   `https://bakata.store/wp-admin/admin.php?page=dropi-products`.
2. Confirmar categorías, tabla de productos, imágenes, precio, stock y filtros.
3. Confirmar que no aparece `User has blocked requests through HTTP`.
4. Revisar que el contenedor no tenga salida a otros hosts (contadores iptables).

## Rollback completo

En orden inverso: reglas iptables y ruta bridge → `docker network disconnect`
→ restaurar `wp-config.php` → `apache2ctl graceful` → comprobar que la página
sigue respondiendo y que Coming soon permanece.

## Hotfix de categoría sobre PROD (post #551)

El artefacto de `main` ya contiene el parche en el builder. Para aplicarlo al
plugin desplegado sin reemplazar el ZIP completo:

```bash
CUSTODY=/var/backups/bakata/dropify-hotfix-$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p "$CUSTODY/source" "$CUSTODY/backup"
WP=bakata-recovery-wp-v3-20261208
BASE=/var/www/html/wp-content/plugins/wc-dropi-integration
docker cp $WP:$BASE/clasess/models/ProductsModel.php "$CUSTODY/source/"
docker cp $WP:$BASE/clasess/tables/Product_List.php "$CUSTODY/source/"
python3 scripts/dropify_category_hotfix.py apply --root "$CUSTODY/source" --backup-dir "$CUSTODY/backup"
docker cp "$CUSTODY/source/ProductsModel.php" $WP:$BASE/clasess/models/ProductsModel.php
docker cp "$CUSTODY/source/Product_List.php" $WP:$BASE/clasess/tables/Product_List.php
docker exec $WP php -l $BASE/clasess/models/ProductsModel.php
docker exec $WP php -l $BASE/clasess/tables/Product_List.php
```

Rollback:

```bash
docker cp "$CUSTODY/backup/ProductsModel.php" $WP:$BASE/clasess/models/ProductsModel.php
docker cp "$CUSTODY/backup/Product_List.php" $WP:$BASE/clasess/tables/Product_List.php
```

El backup incluye `hotfix-manifest.json` con hashes antes/después. El script es
idempotente y fail-closed (`test_bci_dropify_category_hotfix.py`, 5 tests).
Validación obligatoria en Chrome tras el hotfix: `category_filter=1247` y
`1248` deben devolver conjuntos de SKU distintos, además de la matriz completa.

## Responsables

| Tarea | Responsable |
|---|---|
| Ventana, cambios de host/red/iptables, wp-config, rollback | A3/operador |
| Procedimiento de release y verificación | A1 |
| Verificación visual en Chrome y regresión del plugin | A4 |
| Evidencia y cierre | A4 con ACK de A3/A1 |

## Resultado de la ventana (2026-12-10)

Validación independiente A4 en Chrome (grupo `Bakata-A4`); evidencia saneada en
`.cache/bakata/dropify-window-20261210T170211/`:

| Punto | Resultado |
|---|---|
| Carga del admin Dropify | PASS (200) |
| Aviso de bloqueo HTTP | PASS (ausente en la ventana; baseline previo lo mostraba) |
| Categorías | PASS (15 opciones reales) |
| Productos reales | PASS (10 filas con SKU/nombre) |
| Imágenes | PASS 10/10 |
| Precio y precio sugerido | PASS |
| Stock | PASS |
| Búsqueda | PASS ("Licuadora" → 10) |
| Filtro de stock | PASS |
| **Filtro de categoría** | **FAIL**: `category_filter=1247` y `1248` devuelven los mismos 10 SKUs; solo cambia la URL |
| Filtro de descripción | GAP: no probado |
| Paginación | PASS (página 2 con SKUs distintos) |
| Acción por producto | Presente ("Importar"); **no ejecutada** por política |
| Persistencia tras recargar | PASS |
| Regresión Woo/MP | PASS (Orders, Products y MP settings sin fatal) |

El código del plugin confirma que el filtro se envía en el POST JSON como
`category=<id>` (`ProductsModel.php:124`) y que esas clases no usan caché. Que
la API devuelva el mismo conjunto sugiere que el proveedor ignora el campo o
espera otro nombre/tipo: requiere contrato del proveedor o soporte del vendor,
no un parche a ciegas.

Hallazgo residual de seguridad: `ProductsModel.php` usa `sslverify => false`
en la llamada al proveedor. Debe revisarse con A2/A5, sin cambiar el plugin de
terceros en esta incidencia.

## Investigación del filtro de categoría (2026-12-10)

Cadena comprobada en el código desplegado:

- `Product_List.php:52` lee `$_GET['category_filter']` y lo pasa a `getProducts()`.
- `ProductsModel.php:124` añade `category = <id>` al POST JSON a
  `/integrations/products/index`.
- No hay caché en `Product_List` ni en `ProductsModel`.
- El upstream `common-repository/wc-dropi-integration` (main) tiene el mismo
  código: no hay corrección publicada.
- La API devolvió el mismo conjunto mixto de categorías con `category=1247` y
  `category=1248`: o ignora el campo, o espera otro nombre/tipo. El contrato
  oficial de la API no está accesible en el repositorio; no se parchea a ciegas.

Corrección mínima y compatible con actualizaciones preparada en
`scripts/dropify_category_filter_patch.py`:

- corrige el typo del valor seleccionado (`category_filters` →
  `category_filter`, solo afecta a la opción mostrada);
- expone `apply_filters('wc_dropi_products_request_data', $data, …)` para que
  Bakatá Core ajuste el payload al campo confirmado por Dropi sin volver a
  editar el vendor;
- el parche es fail-closed por contexto exacto y la segunda aplicación es
  idempotente;
- regresión automatizada `test_bci_dropify_category_filter_patch.py` (6 tests,
  incluida en el batch BCI de Full CI).

El filtro de descripción envía `notNulldescription=true` cuando se selecciona;
falta validarlo en una nueva ventana con Chrome.

## Contrato oficial de Dropi (2026-12-10)

Especificación OpenAPI 3.1 pública, auto-indexada desde el PDF oficial
"Integrations: Core Dropi":
`https://api.swaggerhub.com/apis/sayseller/dropi-integrations-api/1.0.0`.

`ProductsListRequest` define:

- `category`: **array de strings** con IDs de categoría. "Si no se desea filtrar,
  no debe enviarse el parámetro; enviarlo vacío implica una respuesta nula."
- `no_count`: debe enviarse `true` para evitar el conteo y mejorar el tiempo.
- No existe `notNulldescription` ni ningún filtro de descripción en el contrato.

El plugin enviaba `category = <string>`, por eso la API no aplicaba el filtro.
La corrección versionada ahora envía `array((string) $category_filter)`. El
filtro de descripción de la interfaz no tiene soporte documentado en la API: se
clasifica como limitación del vendor y no se puede acreditar como funcional.

## Riesgos residuales

- Las IPs de los proveedores pueden cambiar durante la ventana.
- El build desplegado no incluye `ProviderHttpAccess`; durante la ventana no
  habrá guard de origen (solo el bloqueo global y la allowlist de dos hosts).
  Desplegar #545 después añade el guard.
- Apache/OPcache puede requerir `graceful` para tomar el cambio.
- Si el plugin consulta endpoints fuera de categorías/productos, se observará en
  la verificación y se decidirá si se amplía la allowlist de forma justificada.
