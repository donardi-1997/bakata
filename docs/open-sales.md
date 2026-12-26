# Apertura del carrito y del pago

**No habilitado en producción.** No uses el modo de venta hasta verificar el flujo completo en la réplica y confirmar los ajustes de WooCommerce. El modo vitrina no recibe pedidos.

## Rutas de compra

Cada par de ruta y método salió del recorrido de un invitado en un navegador real contra la réplica (ver «Ensayo en réplica»). El navegador no lee el carrito ni el borrador por la Store API: los trae la propia página. nginx solo deja pasar `POST` a esa API, así que ningún `GET` de la Store API está abierto.

| Solicitud de la Store API | Uso |
| --- | --- |
| `POST /wc/store/v1/cart/update-item` | Cambiar la cantidad |
| `POST /wc/store/v1/batch` | Enviar cambios agrupados; se valida cada solicitud interna |
| `POST /wc/store/v1/checkout` | Confirmar el pedido |
| `PUT /wc/store/v1/checkout` | Actualizar el borrador y recalcular tras un intento fallido; el navegador lo envía como `POST` con `X-HTTP-Method-Override: PUT` y `?__experimental_calc_totals=true` |

Dentro de un lote solo caben `POST` a `/wc/store/v1/cart/remove-item`, `/wc/store/v1/cart/update-customer`, `/wc/store/v1/cart/extensions` y `/wc/store/v1/cart/select-shipping-rate`, sin consulta. Las rutas de pago de un pedido existente no forman parte de esta apertura. Las acciones AJAX anónimas de Dropify no se habilitan. Quedan cerrados, por tanto, los cupones (`apply-coupon`) y cualquier otra ruta no listada.

Páginas: `/cart/` (GET; POST sin consulta para agregar desde un listado; GET de retorno de un pago fallido), `/checkout/` (GET sin consulta), `/checkout/order-received/<id>/` y `/product/<slug>/` (GET y POST del formulario). El retorno de un pago fallido llega a `/cart/?cancel_order=true&order=…&order_id=…&redirect&_wpnonce=…`; WooCommerce 11.2 o posterior responde con una redirección a la misma dirección sin esos nombres, con solo los que agrega Mercado Pago (`/cart/?collection_id=…&status=…`), y también se admite.

Aviso de pago de Mercado Pago: `GET` y `POST` a `/?wc-api=WC_WooMercadoPago_Basic_Gateway` y a `/wc-api/WC_WooMercadoPago_Basic_Gateway/` (la dirección que el complemento 8.11 envía como `notification_url`), solo con los nombres `source_news`, `topic`, `type`, `id`, `data_id` y `data.id`.

## Ensayo en réplica

Réplica local y aislada (sandbox de `scripts/dev_sandbox.py` con WordPress 6.x, WooCommerce 11.3.1, Core, tema y Mercado Pago 8.11.0; nginx 1.27 en contenedor propio con los archivos de este repositorio delante). Qué se ejerció y qué quedó sin probar:

- Compra de invitado en Chromium con `qa/open-sales.mjs`: agregar desde el listado y desde la ficha, ver y editar el carrito (más, menos, escribir cantidad, quitar), pago contra entrega hasta la página de pedido recibido, Mercado Pago hasta la redirección al pago, y retorno al carrito tras un pago fallido. Ninguna solicitud de ese recorrido fue rechazada por el guard.
- Todo lo demás cerrado: administración y acceso como en vitrina, otras rutas REST, lotes con una entrada no permitida, `wc-ajax` y `wc-api` ajenos, cuenta, fotos privadas, `wp-cron.php`, `xmlrpc.php`, acciones anónimas de Dropify (simuladas con un plugin de prueba) y variantes de ruta, mayúsculas, codificación y método.
- `showcase.sh vender|abrir|cerrar`: todas las transiciones, configuración ya puesta, sintaxis rota, recarga fallida (una y dos veces), comprobación posterior fallida y guard ausente o anterior. Cada fallo regresa al estado anterior y `abrir` desde ventas regresa a «Próximamente», nunca a ventas.
- Un pago aprobado por menos del total deja el pedido en espera y uno completo lo pasa a procesando, con el aviso de Mercado Pago entrando por nginx.
- Sin ensayar: TLS (los archivos de la réplica solo difieren en las directivas TLS y se sirven por HTTP), Apache real en `127.0.0.1:8080` (se sustituyó por un proxy que pasa todo sin cambios), el servidor de producción y cualquier llamada real a Mercado Pago (respuestas locales simuladas y llamadas externas bloqueadas). Con el Apache real, revisar que su registro de accesos no guarde la clave del pedido de `/checkout/order-received/<id>/?key=…`; nginx no la registra en el vhost público.

## Antes de vender

- Ensayar el recorrido completo como invitado, con el mismo guard y configuración nginx, y comprobar que el cierre regresa a vitrina o a preapertura según la operación elegida.
- Confirmar zona y tarifa de envío, stock, traducción, compra sin cuenta y correos de confirmación.
- Comprobar importe, moneda y estado del pedido con Mercado Pago en modo de prueba. Los pagos sin importe verificable o inferiores al total deben quedar en espera.
- Revisar el aviso de Mercado Pago, el retorno a la tienda y los temporizadores; no abrir el pago solo porque el complemento figure activo.
