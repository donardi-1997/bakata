# Producción: hechos comprobados

Última comprobación: **2026-12-25**. Si otro documento contradice esta página, vale esta. Al comprobar algo nuevo, actualizar la fila y su fecha; no copiar estos datos en otros documentos: enlazar aquí.

Cómo se supo: **servidor** = salida de un comando que corrió la dueña; **público** = pedido HTTP desde afuera; **admin** = WordPress con sesión de administradora; **GitHub** = registro de una ejecución.

## Servidor

| Dato | Valor | Cómo se supo |
| --- | --- | --- |
| Instancia | `bakata-prod-4gb`, host `ip-172-26-7-217`, IP pública `98.86.5.107` | servidor |
| Nombres viejos | `bakata-dev-2gb` tuvo antes esa IP. No es producción aunque muchos documentos lo digan | servidor |
| QA alojado | **no existe**; probar en un sandbox local o en CI | `docs/bakata-release-target-registry.md` (2026-12-15) |
| Contenedores | `bakata-cutover-wp`, `bakata-cutover-db`, `bakata-commerce-proxy-gateway-1` | servidor |
| Redes de WordPress | principal `bakata-cutover-net-v1` (172.19.0.3) e interna `bakata-commerce-app` (172.30.246.3). Son dos a propósito | servidor |
| Entrada local | `bakata-wp-proxy.service`: `127.0.0.1:8080` → WordPress por la red principal | servidor |
| nginx | dos archivos en `/etc/nginx/sites-enabled/`: `bakata-prod-mvp-admin.conf` (puerto 80, acceso directo) y `bakata-prod-mvp-admin-https.conf` (HTTPS, archivo común). El `bakata-prod-mvp-admin.conf` del repositorio junta los dos y **no** es el instalado | servidor |
| Release activo | `/srv/bakata/current` → `/srv/bakata/releases/<sha>-<digest>`. `deploy.py check` dice cuál fue el último despliegue verificado; el enlace real solo se ve en el servidor | GitHub |
| Tareas programadas | `DISABLE_WP_CRON=true` y sin temporizador instalado: **no corre WP-Cron**. Unidad lista, sin instalar: `infra/prod4gb/bakata-wp-cron.timer` | servidor (2026-12-23) |

Los agentes **no entran al servidor**. La dueña corre cada paso desde PowerShell y pega la salida.

## Qué está abierto

La tienda está en **vitrina** desde el 2026-12-25: se ve, no se compra.

| Parte | Estado |
| --- | --- |
| Home, tienda, buscador, páginas | públicos, solo lectura, `noindex` |
| Carrito, pago y cuentas | redirigen a la tienda |
| REST, AJAX, admin | solo administradores, por el guard `bakata-mvp-admin-guard.php`. Dropify registra acciones AJAX anónimas, incluida la importación: **no quitar el guard sin reemplazarlo** |
| Fotos subidas en WordPress | públicas siempre, sin tocar nada más: jpg, png, gif, webp y avif. Vale también para productos en borrador |
| Fotos importadas de Dropi (`uploads/bakata-dropi/`) | cerradas al público, sin licencia; el admin las muestra por `bakata-private-dropi-media.php` |
| Otros archivos subidos (PDF, SVG, CSV) | cerrados |
| Productos | 3 borradores sin precio, stock 0 |
| WhatsApp | instalado, envío real apagado |

Abrir o cerrar: `infra/nginx/showcase.sh abrir|cerrar`. No usar `infra/nginx/bakata-prod.conf` tal como está: no limita el login ni protege esas acciones.

## Trampas ya pagadas

- `/` puede dar 200 con WordPress caído. Juzgar por `/wp-login.php`.
- El repositorio puede no coincidir con lo instalado. Antes de escribir un script para el servidor, pedir una lectura del archivo real y ensayar con esa copia.
- En una línea para PowerShell 5.1, no poner comillas dobles dentro del comando remoto: se pierden.
- En el servidor buscar configuración con `nginx -T`, no por carpeta: hay accesos directos.
- El ejecutor `owner-pc` está apagado salvo durante un despliegue, y necesita el `bash` de Git, no el de WSL.

## Cómo se cambia

- Desplegar o volver atrás: skill `.opencode/skills/bakata-prod-deploy`.
- Respaldo diario y salud: `infra/prod4gb/README.md`. Ese respaldo no sirve para desplegar: el despliegue pide uno propio de menos de 24 h.
- Contrato del flujo y del ejecutor: [ssh-deploy-procedure.md](ssh-deploy-procedure.md).
- Lo que falta para vender: [home-go-live-checklist.md](home-go-live-checklist.md) y [first-three-products.md](first-three-products.md).
