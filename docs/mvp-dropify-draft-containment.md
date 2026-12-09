# Dropify: candidato experimental para borradores

Variante **opt-in, exclusiva para sandbox**, construida desde el ZIP público
4.7.3 fijado con `--commercial-draft`. No cambia el constructor por defecto,
`--catalog-only` del lector, ni `--zero-based-offset`; las tres variantes
no pueden combinarse. No instalar en PROD ni introducir tokens reales.

En esta variante:

- Rechaza `SYNC`, un producto seleccionado o una variación preexistente
  **antes de llamar al proveedor o escribir**. No es una autorización para
  otros modos ni prueba de idempotencia.
- No copia el token a metadatos de productos, incluidas las tres rutas
  históricas de migración observadas. Tampoco guarda el objeto opaco entero
  devuelto por el proveedor. No borra metadatos históricos y **el token sigue
  existiendo en la tabla/configuración del plugin**; no se afirma cifrado,
  rotación ni eliminación de toda exposición.
- Inhabilita la descarga de imágenes dentro del importador, incluso cuando
  se solicitan; no reemplaza por una allowlist de dominios. Los borradores
  resultantes no tienen fotos. La anotación remota de importación mediante
  PUT también queda deshabilitada. El despacho permanece bloqueado por los
  controles previos. No son funciones comerciales completas.
- El producto padre se crea como borrador. La selección de variaciones
  existentes queda prohibida, pero las nuevas variaciones aún requieren
  una prueba de visibilidad y revisión: no se declara invisible la tienda.
  Sin `_dropi_product`, flujos históricos de sincronización o despacho no
  son compatibles y deben permanecer apagados.

`scripts/test-dropify-commercial-draft.py` comprueba variantes excluyentes,
archivos cambiados exactos, ausencia de escrituras `_dropi_token` y lint PHP.
El workflow `dropify-catalog-validation.yml` crea un ZIP distinto y ejecuta
en WordPress/WooCommerce desechables y red Docker interna
`test-dropify-commercial-draft-wordpress.php`: respuesta sintética al GET de
producto, rechazo de SYNC y variación existente antes de HTTP, producto
padre borrador, ausencia del token en metadatos, imágenes y mutación remota.
Ni el fixture ni su resultado prueban autenticación, alcance o términos de
Dropi, comportamiento de proveedor real, idempotencia o seguridad completa.

La prueba real, instalación reversible y conectividad comercial siguen
condicionadas a backup/restore, revisión de seguridad, gate Full CI,
coordinación del operador y sandbox autorizado. Nunca habilitar pedidos ni
publicación por haber pasado la prueba sintética.
