# Producción: hechos comprobados

Última comprobación: **2026-12-27** (cada fila con fecha propia vale desde esa fecha). Si otro documento contradice esta página, vale esta. Al comprobar algo nuevo, actualizar la fila y su fecha; no copiar estos datos en otros documentos: enlazar aquí.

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
| nginx | dos archivos en `/etc/nginx/sites-enabled/`: `bakata-prod-mvp-admin.conf` (puerto 80, acceso directo) y `bakata-prod-mvp-admin-https.conf` (HTTPS, archivo común). El `bakata-prod-mvp-admin.conf` del repositorio junta los dos y **no** es el instalado. El HTTPS contiene la señal `bakata-sales` (modo ventas de la guarda) | servidor (2026-12-27) |
| Release activo | `/srv/bakata/current` → `/srv/bakata/releases/<sha>-<digest>`. `deploy.py check` dice cuál fue el último despliegue verificado; el enlace real solo se ve en el servidor | GitHub |
| Tareas programadas | `DISABLE_WP_CRON=true`; las corren temporizadores del host. `bakata-action-scheduler.timer` (WooCommerce) y `bakata-wp-cron.timer`, instalado el 2026-12-27 con `infra/prod4gb/install-wp-cron-timer.sh`: cada minuto ejecuta los eventos vencidos, **menos** la cola de Action Scheduler, las actualizaciones automáticas y `update_stock_event` de Dropify (no habilitar) | servidor (2026-12-27) |
| Guarda MVP | el archivo `bakata-mvp-admin-guard.php` en la carpeta `mu-plugins` del volumen de WordPress, sha256 `2cea20aa05a1cab051dc472b2f1b658a44b401fbe20c426416cdb2e2e7321169` (con la excepción del webhook). Instalada el 2026-12-27 con `infra/prod4gb/install-webhook-guard.sh`; copia de la anterior (`61990a53…`) en `/var/lib/bakata/status/guard.pre-webhook-20261227T112631Z.php` | servidor (2026-12-27) |

Los agentes **no entran al servidor**. La dueña corre cada paso desde PowerShell y pega la salida.

## Qué está abierto

La tienda se declaró en **vitrina** el 2026-12-25. La dueña confirmó el 2026-12-27 que **ya está en ventas**: la tabla de abajo refleja esa comprobación y lo que siga diciendo «vitrina» en otros documentos está viejo.

| Parte | Estado |
| --- | --- |
| Home, tienda, buscador, páginas | públicos, con `noindex` en la etiqueta meta y en la cabecera `X-Robots-Tag` (comprobado 2026-12-27) |
| Páginas legales | publicadas (la dueña, 2026-12-27) y respondiendo 200 desde afuera: Contacto, Envíos, Términos y condiciones, Tratamiento de datos personales (`/privacy-policy/`) y Cambios, garantía y devoluciones (`/refund_returns/`). No se revisó su contenido |
| Carrito, pago y cuentas | **modo ventas, confirmado por la dueña (2026-12-27).** 2026-12-25 redirigían a la tienda. 2026-12-27 (público): `/cart/` 200, `/checkout/` 302 → `/cart/` con el carrito vacío, `/my-account/` 302 → `/shop/`; la Store API pública da 403 desde nginx; el nginx HTTPS lleva la señal de ventas y la guarda responde `bakata_sales_route_closed` (su modo ventas) |
| REST, AJAX, admin | solo administradores, por el guard `bakata-mvp-admin-guard.php`, **salvo el webhook de WhatsApp**: `GET` y `POST` exactos a `/wp-json/bakata-bcc/v1/webhook`, que valida solo el verify token y la firma (otro método, otra ruta, subruta o mayúsculas siguen cerrados; la barra final la normaliza WordPress y llega a la misma ruta). Dropify registra acciones AJAX anónimas, incluida la importación: **no quitar el guard sin reemplazarlo** |
| Fotos subidas en WordPress | públicas siempre, sin tocar nada más: jpg, png, gif, webp y avif. Vale también para productos en borrador |
| Fotos importadas de Dropi (`uploads/bakata-dropi/`) | cerradas al público, sin licencia; el admin las muestra por `bakata-private-dropi-media.php` |
| Otros archivos subidos (PDF, SVG, CSV) | cerrados |
| Productos | 3 borradores sin precio, stock 0 |
| WhatsApp | instalado; envío real y `auto_reply` apagados. Las 4 constantes `BAKATA_BCC_*` están en `wp-config.php`. El webhook `https://bakata.store/wp-json/bakata-bcc/v1/webhook` está registrado en Meta con el campo `messages` suscrito. La app de Meta está **sin publicar**: Meta solo entrega webhooks de prueba del panel, no mensajes reales, hasta publicarla (la verificación del negocio seguía en revisión). 2026-12-27: la muestra firmada de Meta creó una conversación con borrador y sin envío; esa conversación ficticia («test user name») sigue en la bandeja. **No probado:** un mensaje real desde un teléfono |

Abrir o cerrar: `infra/nginx/showcase.sh abrir|cerrar`. No usar `infra/nginx/bakata-prod.conf` tal como está: no limita el login ni protege esas acciones.

## Trampas ya pagadas

- Con WP-Cron desactivado, todo lo que corre por un hook programado (el worker de WhatsApp, la retención, la proyección) solo anda con `bakata-wp-cron.timer` activo. El contador «Mensajes recibidos sin procesar» del panel cuenta solo los fallidos: un evento **pendiente** que nadie procesa marca 0.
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
