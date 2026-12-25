# Home: de «Próximamente» a tienda abierta

Este documento no abre la tienda. Reúne lo que falta para que la dueña decida cuándo. Retirar el «Próximamente» es una decisión comercial (`docs/bakata-launch-todo.md`, Fase 4: «Retirar Coming soon con autorización comercial») y producción figura como NO-GO en `docs/bpr-production-readiness.md` y `docs/mvp-rc-checklist.md`.

## 1. Qué mantiene hoy el «Próximamente» (a confirmar en producción)

No se consultó producción desde este trabajo. Hay dos mecanismos posibles; el primer paso es saber cuál está activo:

| Mecanismo | Cómo reconocerlo | Dónde se controla |
| --- | --- | --- |
| Prelaunch estático de nginx | Título «Bakatá \| Próximamente»; cualquier ruta distinta de `/` responde 503 | `infra/nginx/prelaunch/index.html`, `infra/nginx/bakata-prod-prelaunch.conf` |
| «Coming soon» de WooCommerce | Página mínima con el título del sitio y «Próximamente.»; el admin sigue accesible | opción `woocommerce_coming_soon` (WooCommerce → Ajustes → Visibilidad del sitio) |

`docs/mvp-admin-access.md` indica que producción conserva el prelaunch estático para visitantes y WordPress en loopback; la captura recibida (título «Bakata Store» + «Próximamente.») se parece más al segundo mecanismo. Es una hipótesis, no un hecho.

**Vitrina (autorizada por la dueña el 2026-12-25).** `infra/nginx/showcase.sh abrir` muestra home, tienda y páginas sin permitir comprar: carrito, pago y cuentas llevan a la tienda, las subidas siguen privadas y el sitio no se indexa. El guard de administración sigue puesto porque Dropify registra acciones AJAX anónimas, incluida la importación. `showcase.sh cerrar` vuelve al «Próximamente». No usar `bakata-prod.conf` tal como está: no limita el login ni protege esas acciones. Vender exige otro paso: Store API, páginas legales, pagos, envíos y fotos con licencia.

## 2. Contenido que el home necesita antes de abrir

- [ ] Comparar las escenas de los tres slides con el producto real y, si no coinciden, reemplazar los `hero-*.webp` con `scripts/prepare-home-hero-image.py` (ver `docs/homepage-hero.md`).
- [ ] Productos reales: ya importados como borrador desde Dropify el 2026-12-23: Fuente de agua para mascotas (ID 41, Dropi 702729), Regadera portátil recargable (ID 45, Dropi 2084730, SKU `vlz`) y Cojín para asiento con calefacción (ID 50, Dropi 2073361, SKU `electro`). Faltan: precio, stock y costo (hoy sin precio y con stock 0), imágenes propias con licencia (no usar las del proveedor, la fuente trae la marca NPET), y publicar con autorización explícita (AGENTS.md). Al publicar, dejar «Visibilidad en el catálogo» en «Tienda y resultados de búsqueda» o «Solo tienda»: un producto oculto no sale en el home y su slide enlaza a la tienda. Observaciones de los borradores: el SKU de la fuente es una frase («FUENTE DE AGUA PARA MASCOTAS») y conviene uno corto y único; los títulos llevan mayúsculas de título y falta la tilde en «Portatil»; las categorías quedaron en Hogar/Moda y la fuente no está en Mascotas. Los slugs de los slides del home salen de los títulos al publicar (ver `docs/homepage-hero.md`).
- [ ] Revisar los textos de los slides contra el producto real: salen de la ficha de Dropi y de `contenido-meta-3-productos.md`: no afirman ruido, duración de batería, agua caliente ni beneficios de salud, que están pendientes de medir con el producto físico. La fuente no trae enchufe de pared (adaptador de 5 V o power bank) y eso se dice en el slide.
- [ ] Categorías con descripción corta (se muestra bajo el nombre) y tres colecciones/etiquetas si se quiere la sección «Ideas para vivir mejor».
- [ ] Los productos de muestra del preview local (`_bakata_demo`) no existen en producción ni deben migrarse.

## 3. Tienda lista para vender (según los docs del repo)

- [ ] Pagos configurados y probados sin operación real no autorizada.
- [ ] Envíos y primera venta: `docs/bakata-shipping-first-sale.md`.
- [ ] Páginas legales y políticas enlazadas desde el footer (envíos, cambios, privacidad, términos).
- [ ] Medición y consentimientos verificados (`docs/bakata-launch-todo.md`, Fase 4).
- [ ] WhatsApp: pendiente la verificación del negocio en Meta; sin ella el envío real queda bloqueado (`docs/bcs-meta-sandbox.md` §10).

## 4. Calidad y despliegue

- [ ] Full CI verde sobre el SHA a desplegar (incluye los asserts del home actualizados en este cambio).
- [ ] Despliegue solo por `.github/workflows/ops-deploy.yml` (SHA de main con Full CI, artefacto/digest BPR, frase de autorización, entorno protegido `production`).
- [ ] Verificar en el servidor que `assets/fonts/*.woff2` existen (están en `.gitignore`; sin ellas el sitio usa fuentes del sistema y CI falla la comprobación de fuentes).
- [ ] **Cron del servidor:** el 2026-12-23 se definió `DISABLE_WP_CRON = true` en el `wp-config.php` del contenedor de producción (`bakata-cutover-wp`, línea 133, volumen `bakata-cutover-wp-data-v1`) porque Dropify rechazaba la importación con D13 (contención de borradores: sin webhooks activos, cron desactivado y ejecutor asíncrono de Action Scheduler apagado por `C1SchedulerContainment`). Las tareas de WooCommerce y de WordPress las ejecutan temporizadores del host (`infra/prod4gb/bakata-action-scheduler.timer` y `bakata-wp-cron.timer`): antes de abrir, comprobar que los dos están instalados y activos. Respaldo previo del archivo en el servidor: `/root/wp-config.php.bak-20261223` (permisos 600, contiene secretos: borrar cuando ya no haga falta). Deshacer: `sed -i '/DISABLE_WP_CRON/d'` sobre ese `wp-config.php`.
- [ ] Tras retirar el «Próximamente»: revisar el home en 320/390/768/1440 px, con teclado y con `prefers-reduced-motion`.

## 5. Cómo retirarlo (cuando haya autorización)

1. Si es el prelaunch de nginx: cambiar la configuración de nginx de producción por la de la tienda abierta, mediante el flujo de despliegue anterior.
2. Si es WooCommerce Coming soon: WooCommerce → Ajustes → Visibilidad del sitio → «Live», o `wp option update woocommerce_coming_soon no`.
3. Comprobar el home público, el carrito y el checkout con una compra de prueba autorizada.
