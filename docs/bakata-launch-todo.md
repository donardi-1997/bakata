# Bakatá — TO-DO para primera venta

Fecha: 2026-12-11. Objetivo: primera venta rentable, cobrada, conciliada y entregada. Alcance: preparación comercial, no autorización de publicar, cobrar o enviar pedidos automáticamente. Complementa docs/blv-launch-pilot.md; no reemplaza sus criterios de aceptación.

## Fase 1 — WooCommerce funcional (7/9)
- [x] Conexión permanente con Dropi.
- [x] Consulta del catálogo.
- [x] Importación de productos simples.
- [x] Descarga automática de imágenes (producto 21: cuatro originales y miniaturas).
- [x] Reimportación tras eliminación (implementación y 19 pruebas; ciclo automático real aún por confirmar).
- [x] Asignación de categorías (producto 21 en Hogar).
- [ ] P0: visualización de imágenes desde navegador autenticado.
- [x] Prueba real de importación de producto variable (producto 26: 11/11 variantes).
- [ ] Vista previa y biblioteca multimedia funcionales.

## Fase 2 — Preparación comercial (0/6)
- [ ] Seleccionar tres productos iniciales.
- [ ] Validar costos y existencias con proveedor.
- [ ] Calcular precio y margen neto de contribución con transporte, comisiones, publicidad y devoluciones.
- [ ] Configurar zonas y tarifas reales de envío.
- [ ] Preparar descripciones y creatividades verificadas.
- [ ] Confirmar vendedor, facturación aplicable, garantías, devoluciones, privacidad y soporte.

## Fase 3 — Flujo de compra (0/6)
- [ ] Validar carrito y checkout en entorno de prueba.
- [ ] Configurar Mercado Pago y validar primero en sandbox.
- [ ] Verificar notificación autenticada, correlación, repetición y conciliación.
- [ ] Validar despacho con Dropi (manual inicialmente si procede).
- [ ] Comprobar actualización de inventario y evitar sobreventa.
- [ ] Prueba integral de compra, incluyendo cancelación y recuperación; ninguna operación real sin autorización.

## Fase 4 — Lanzamiento (0/6)
- [ ] Publicar solo productos aprobados.
- [ ] Retirar Coming soon con autorización comercial.
- [ ] Verificar medición y consentimientos.
- [ ] Preparar anuncios.
- [ ] Activar primera campaña con presupuesto y límite de pérdida aprobados.
- [ ] Conciliar y despachar primera venta.

## Inicio y evidencias del 11 de diciembre
P0 en curso: las imágenes son legibles por Apache y por el vhost de loopback, pero el vhost público prelaunch devuelve 503. Propuesta 07b8455781480dde45123e42021e132535e54e69 conserva autorización WordPress y alcance exacto de imágenes. La instalación anterior se revirtió tras un fallo de staging y la siguiente fue rechazada por los controles de la herramienta. No instalada. No repetir la operación bloqueada ni retirar guardas de seguridad. Antes de aceptar cualquier cambio al límite de exposición, revisar la política y realizar despliegue mediante procedimiento autorizado, con pruebas positivas autenticadas y negativas anónimas, preservando prelaunch y rollback. Foundation 48795019518: test_public_routes_and_native_auth_contract falla por prohibición explícita de uploads; no eliminar esa prueba para conseguir verde. BQI 48795019555: repositorio de paquetes de Microsoft devuelve 403 durante instalación de navegador. Panel y validación de catálogo pasaron. PR 574 sigue abierto; no merge automático.

P1 iniciado en paralelo: SSM de solo lectura 96e47e56-e6a0-4c0f-a361-6296650379a8 SUCCESS. Producto 21, SKU HM-03, fuente 99, borrador oculto, costo observado COP 28000, sugerido 38000, stock de detalle vacío, precio activo vacío, stock local cero, cuatro imágenes, categoría 17 Hogar. Diferencia bruta COP 10000 (26.32% sobre venta), antes de transporte/comisiones/publicidad/devoluciones/impuestos. No aprobar SKU para anuncios sin validar margen y existencias. Moneda COP, ningún gateway activo, cero zonas de envío configuradas, coming_soon=yes, guest_checkout=no, tienda HTTP 200. No se mutó PROD durante esta auditoría.

Próximos pasos: resolver el acceso multimedia con la revisión y aceptación requerida; en paralelo seleccionar candidatos y recopilar costos de despacho reales antes de fijar precios. No añadir arquitectura o agentes innecesarios. Mantener autenticación, aislamiento, secretos, no publicación/pagos/pedidos hasta aceptación correspondiente.

Progreso de tareas: 7/27, no porcentaje de preparación ni probabilidad de éxito comercial. Las verificaciones pendientes se conservan explícitamente.

## Avance posterior — stock
Se inspeccionó el código instalado del cálculo de stock (SSM f634ae9a-62e6-4bd3-99f0-85b8735f0808, SUCCESS): los simples pueden traer existencias por bodega en warehouse_product y las variantes en warehouse_product_variation. El importador anterior solo leía stock directo. Se añadió normalización conservadora y metadato de procedencia, con fixtures offline. Pendiente validar CI y respuesta real; no se activa inventario local ni se modifica el producto 21 con datos antiguos. P0 sigue bloqueado; no se cambian las restricciones ni su prueba de CI.

## Aceptación real — producto variable, 11 diciembre
SSM a689931b-a774-4300-bf5a-39ab213bcea5 SUCCESS. Fuente Dropi 314656, producto 26, SKU 1mascotascama. Importación real con 11 variantes, 11 SKU distintos, identidades de proveedor conservadas, atributo local Opción con valores originales de color y tamaño, una imagen JPEG registrada y legible en disco, borrador oculto no comprable y variantes privadas con precio vacío y stock local cero. Stock observado: 3 variantes con 27 unidades en conjunto (gris oscuro pequeña 8, gris claro pequeña 6, beige pequeña 13), 4 agotadas, 4 desconocidas. Costo base observado COP 35000, sugerido COP 70000; costo individual por variante no verificado. Margen bruto indicativo COP 35000 antes de gastos. Dropi informó Moda; se corrigió únicamente categoría local a Mascotas ID 19 (SSM 70ee5ff1-553f-47a2-847e-48295875f103 SUCCESS), preservando el dato original. No se publicaron productos ni activaron ventas o sincronización. Nginx sigue bloqueando visualización exterior de imágenes. La prueba real de importación variable y lectura de stock queda aprobada, no la disponibilidad comercial. Siguiente: cerrar visualización y comprobar costos de transporte y variantes antes de aprobar el SKU.

## P0 — pruebas adicionales de autorización multimedia
Se añade una prueba aislada con archivos y usuarios ficticios para comprobar no solo el nombre del JPEG, sino permisos, identidad del producto, registro del adjunto, miniaturas, archivos inválidos y GET/HEAD. No altera el candidato de Nginx, su guard ni las pruebas de frontera existentes. Pendiente revisión/aprobación y despliegue autorizado; no se relaja el bloqueo del entorno activo. La prueba offline no sustituye el navegador autenticado real.

## Fase 2 — cotización y precios iniciados
Auditoría SSM b95a6eb4-84e9-4b47-880b-24e753c6125e: COP, 0 zonas de envío, 0 gateways habilitados, plugins instalados, sin peso/dimensiones del producto 26 ni costo individual de variante. Ver [validación inicial](bakata-shipping-first-sale.md) con tarifas públicas Checkout, economía unitaria y plantilla de cotización. Falta cotización real sin recaudo y con recaudo si se ofrece; no se configuran precios o envíos con supuestos. No se mutó producción.

## Fase 2 — datos de proveedor en la ficha
Se añade captura de sale_price por variante si existe y una sección de solo lectura en el editor nativo. No se hereda costo del padre ni se inventan medidas/fletes. Pendiente verificar el dato de costo individual en respuesta real y cotización Dropi. No se activa venta, no se modifica Nginx. Ver [observaciones comerciales](dropify-commercial-observations.md).

## Actualización de observaciones sin reimportar
La acción normal Guardar borrador, dentro de una sesión autorizada y con el recibo de origen correcto, solicita un único detalle del proveedor. Construye una instantánea privada de precio y stock del padre y variantes, verificando IDs, SKU, opciones y estado local. No cambia precios ni cantidades de venta, categorías, descripción o imágenes existentes. Si falta una variante o cambia la identidad no se sustituye la observación previa; la fecha visible permite comprobar el éxito. No es sincronización periódica ni inventario comercial. Pendiente prueba real desde navegador. No se modifica Nginx.

## Aceptación real — actualización de observaciones al guardar borrador
11 diciembre, 14:43:30 UTC: consulta autenticada iniciada por el operador desde Guardar borrador. SSM de verificación cf0d4fdc-3e18-448b-8a69-fb6740f107de SUCCESS: snapshot privado producto 26 con 12 filas (padre y 11 variantes), fecha nueva frente a 14:26:24 UTC, cada variante con sale_price informado 35000 COP y suggested_price 70000 COP. Inventario observado: 27 unidades en 3 variantes (beige pequeña 13, gris oscuro pequeña 8, gris claro pequeña 6), 4 variantes con cero y 4 desconocidas. Producto sigue borrador oculto no comprable, stock local cero, precio activo vacío, 11 hijos e imagen 38. Evidencia real de actualización bajo demanda aprobada; no equivale a sincronización periódica ni inventario vendible. No se habilitaron ventas. Antes de publicar revisar descripción importada y sustituir referencias de contacto del proveedor por las de Bakatá. Visualización de imágenes continúa pendiente; no se modificó Nginx. Progreso del checklist principal permanece 7/27.

## Sincronización periódica — límite y avance
Intervalo propuesto 30 minutos, no activo. CatalogProxy::request exige current_user_can('manage_woocommerce') y preserva denegaciones anteriores; una tarea sin sesión no tiene esa autorización. WP-Cron y AS async permanecen deshabilitados; el runner de AS existente es candidato default-deny y no debe ejecutar la cola comercial sin aceptación. No simular identidad de administrador, extraer credenciales ni ampliar el acceso del proxy para eludir este límite. Antes de activar un proceso periódico, revisar y aprobar un contrato explícito de identidad de servicio, alcance de lectura, límites, auditoría y recuperación. Se añade indicador informativo de antigüedad por fila (>=30 min, reciente, desconocida o fecha futura inválida) al editor existente, sin llamadas remotas, cron ni cambios de stock/precio. La observación reciente no garantiza disponibilidad. P0 multimedia sigue bloqueado.

## Piloto de sincronización — preparación offline
Revisadas identidades y temporizadores existentes: C1 requiere sesión administrativa e Intelligence tiene alcance separado. Se propone piloto exclusivo de detalle para #21 y #26, 30 min, 2 lecturas/ciclo y 96/24 h, con decisión offline y pruebas. Ver [piloto](dropify-refresh-pilot.md). Pendiente autorización de servicio y runner con ledger durable; no hay timer activo ni cambios de producción.

## Bloqueo real de sincronización — 11 diciembre
El cron nativo de Dropify de cuatro horas está desactivado por un retorno inmediato; su ruta histórica depende de metadatos nativos de productos publicados que no usamos. Se confirma en SSM 16a1acff-2643-4b60-b109-b5a610eb5d6f, solo lectura. No sirve habilitarlo. Dropi documenta tokens de integración pero no se verificó alcance exclusivamente lector ni autorización/tasa del piloto. Ver [investigación y decisión](dropify-refresh-pilot.md). Pendiente confirmación del proveedor/operador; no más componentes auxiliares hasta resolverlo. Continuar con actualización manual, P0 multimedia y cotizaciones. No se cambió PROD; progreso 7/27.

## Repriorización del operador — catálogo para investigación
Fase 1: [captura masiva autenticada desde WordPress](dropify-session-catalog.md), objetivo 10.000 productos únicos, no importación masiva WooCommerce. Fase 2: cron sin sesión, diferido. Reutilizar VisibleCatalogPanel y proxy existente. Paginación y exposición de respuestas crudas requieren corrección previa a escala; total 9.999 no confirmado. No se activa captura masiva ni se modifican permisos/producción por este documento. Checklist comercial sigue vigente.
