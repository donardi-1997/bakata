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
- `showcase.sh vender|abrir|cerrar`: el `showcase.sh` real, sin cambios (copia idéntica byte a byte), en un contenedor nginx 1.27 propio con las tres configuraciones del repositorio sin directivas TLS (la misma transformación que `test_lab_copy_differs_only_in_tls_lines`), delante del WordPress real de la réplica con el guard real `bakata-mvp-admin-guard.php` y `curl` apuntado por un envoltorio a HTTP. Se ejerció cada transición con y sin un fallo de comprobación posterior (se inyecta justo después de la recarga: `/shop/` responde 500 hasta la siguiente recarga, la de la restauración). Con ventas instaladas, `vender` otra vez con la comprobación fallida termina en `NO ALCANZO`, sale con código 1 y deja ventas puesta (la portada y `/cart/` siguen respondiendo 200); desde cerrado y desde vitrina, `vender` fallido regresa a cerrado y a vitrina; `abrir` fallido desde ventas regresa a cerrado, nunca a ventas; `cerrar` termina siempre en cerrado y no se reabre aunque haya un fallo armado. Configuración ya puesta, `vender` y `abrir` sin fallo (todas las comprobaciones de ventas pasan con el guard real) también se ejercieron.
- Cantidad pagada, con WooCommerce 11.3.1 y Mercado Pago 8.11.0 reales, aviso `GET /?wc-api=WC_WooMercadoPago_Basic_Gateway&source_news=webhooks&type=payment&data_id=<id>` contra Apache real y la API de Mercado Pago sustituida por un `pre_http_request` local (cualquier otra salida a internet se bloquea y se cuenta): pago de 90.000 sobre 100.000, avisado dos veces → el pedido queda en espera, sin fecha de pago guardada y sin `woocommerce_payment_complete`; el segundo pago de 10.000 lo pasa a procesando (una sola señal de pago completo); pago completo → procesando; pedido ya en procesando con un aviso repetido o con otro pago → sigue en procesando con su fecha; Procesando puesto a mano por un administrador sobre un pedido incompleto se conserva (sin fecha de pago) también después de repetir el aviso; monto ilegible → en espera. Sin el Core el mismo escenario pasa a procesando con fecha de pago (el fallo es real). Un intento repetido de completar (`payment_complete()` y `update_status('processing')`) sobre un pedido en procesando con monto registrado inferior dejaba el pedido en espera y sin fecha con la versión anterior (`bf5fcf91`); ahora lo deja en procesando con su fecha (`filterValid` solo marca el pedido cuando su estado actual está en la lista admitida).
- `qa/open-sales.mjs` no tiene destino por defecto: sale con código 2 y sin abrir navegador si falta `OPEN_SALES_URL` o si el host no es de loopback ni `OPEN_SALES_MAP` lo envía solo a loopback; vuelve a comprobarlo antes de confirmar el pedido y rechaza toda solicitud fuera del origen de la réplica. Lo cubren `scripts/test_bci_open_sales.py` (`QaScriptTests`).
- Sin ensayar en la última ronda: la recarga fallida y la señal de corte de `showcase.sh` (solo las cubre la prueba estática y la ronda anterior), el aviso de pago pasando por nginx y la compra en navegador con el `qa/open-sales.mjs` nuevo (las otras partes de esa compra son de la ronda anterior); la réplica de nginx usa solo el archivo del puerto 80 recortado a su zona `bakata_mvp_login` y sus dos `server`. Sin ensayar: TLS (los archivos de la réplica solo difieren en las directivas TLS y se sirven por HTTP), Apache real en `127.0.0.1:8080` (se sustituyó por un proxy que pasa todo sin cambios), el servidor de producción y cualquier llamada real a Mercado Pago (respuestas locales simuladas y llamadas externas bloqueadas). Con el Apache real, revisar que su registro de accesos no guarde la clave del pedido de `/checkout/order-received/<id>/?key=…`; nginx no la registra en el vhost público.

## Antes de vender

- Ensayar el recorrido completo como invitado, con el mismo guard y configuración nginx, y comprobar que el cierre regresa a vitrina o a preapertura según la operación elegida.
- Confirmar zona y tarifa de envío, stock, traducción, compra sin cuenta y correos de confirmación.
- Comprobar importe, moneda y estado del pedido con Mercado Pago en modo de prueba. Los pagos sin importe verificable o inferiores al total deben quedar en espera.
- Revisar el aviso de Mercado Pago, el retorno a la tienda y los temporizadores; no abrir el pago solo porque el complemento figure activo.
