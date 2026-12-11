# Observaciones comerciales de Dropi en WooCommerce

La ficha del producto importado muestra datos de la última observación, en modo solo lectura: importe proveedor, sugerido, stock, origen del stock y fecha. Las variantes aparecen con su SKU y atributos. Solo usuarios con manage_woocommerce y edit_post pueden verla, y requiere recibo de importación correcto. No registra endpoint, botón ni consulta remota. No cambia precio activo o inventario.

El importador conserva sale_price individual cuando el detalle de la variante lo trae explícitamente; no supone que el importe del padre es el costo de todas las variantes. El código original inspeccionado (SSM e206725d-3166-4f3b-9590-abf0dc5812e9) solo usa suggested_price y vacía peso; no acredita que sale_price esté presente ni que represente el costo final. Se muestra como precio proveedor informado, no costo definitivo. Los datos ausentes siguen sin dato. No se infieren medidas ni unidades de embalaje. No se reescriben productos antiguos: los datos faltantes requieren observación real autorizada o cotización.

P0 multimedia sigue bloqueado; este cambio no altera Nginx ni la política de acceso, y no expone datos comerciales públicamente.
