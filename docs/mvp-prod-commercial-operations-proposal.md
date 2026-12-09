# PROD comercial: preparación y límites operativos

Este documento es propuesta, no autorización para operar. No modificar TEST.
La ejecución de cualquier cambio compartido requiere ventana serializada con
el operador y Full CI exitoso del SHA concreto. No instalar Dropify hasta
probar backup de aplicación y restore remoto aislado.

## Bloqueo remoto: tres cuestiones distintas

1. **Permisos AWS efectivos de los roles, comprobados por lectura IAM:**
   `BakataCandidateBackupPublisher` solo permite `s3:PutObject` en
   `validation/publisher-contract-v1.json` con cuenta fija, condición
   `If-None-Match: *` y SSE `AES256`. `BakataCandidateBackupRestore`
   solo permite `s3:GetObjectVersion` para el objeto y versión sintéticos
   `validation/storage-contract-v1.json` / `pm0oeCaUdVmOCGttjZ5Jmy6.wqBk9OS_`
   y hasta `2026-12-09T03:33:03Z`, plazo ya vencido. Ninguno autoriza
   archivos reales. El bucket existente está versionado y cifra por defecto
   AES256; su política exige TLS y, para `rehearsals/`, PUT condicional
   y AES256 explícito. No se verificó una prueba STS real de esos roles.
2. **Restricción de herramienta:** el contrato previo registra que una
   prueba remota de identidad/lectura sintética fue bloqueada por el control
   de seguridad de la herramienta. No preserva el texto exacto ni identifica
   una denegación AWS; no afirmar `AccessDenied`, causa específica ni que
   un nuevo permiso resolvería el bloqueo. No se repitió ni se intentó una
   vía alternativa. Solicitar al operador diagnóstico de esa restricción y
   habilitación explícita por el mecanismo normal correspondiente.
3. **Operación y autorización:** la misión autoriza preparar recuperación,
   pero el equipo exige serializar cambios compartidos. El operador debe
   reservar ventana, validar identidad exacta, límite de datos, política,
   costes/retención y vía aprobada, y coordinar con Control antes de cambiar
   IAM, S3 o PROD. No tratar permisos administrativos propios como sustituto
   de la identidad dedicada ni como autorización para saltar controles.

### Procedimiento propuesto para operador, todavía NO ejecutable

- Tras #327 y Full CI, verificar recibo/bytes y restore local del backup
  actual. Identificar explícitamente que el backup de WordPress y SQL
  contiene datos sensibles; la release inmutable por bind mount no está en
  el tar y exige conservación y recuperación independiente por digest.
- Con el bloqueo resuelto por el canal oficial, probar primero fixtures
  sintéticos. Revisar SDK compatible con `IfNoneMatch` y checksum: la versión
  histórica boto3/botocore 1.34.46 en host no soportaba esa opción en el
  modelo `PutObject`. No retirar la condición S3 para compatibilidad.
- Política temporal de publicación: trust limitado a identidad exacta de
  PROD, sin claves permanentes, sesión corta; `s3:PutObject` exclusivamente
  para los nombres concretos de un único punto bajo `rehearsals/`, con
  cuenta, TLS, `If-None-Match: *`, SSE AES256 explícitos y SHA-256 verificado
  en petición/respuesta; sin lectura, listado, borrado ni cambios de bucket.
  Fijar el límite de PUT individual antes de subir; sin multipart hasta
  diseñar su protección separadamente. No conceder wildcard general.
- Publicar recibo final solo después de los objetos con sus VersionId no
  nulos y hashes, sin datos personales. Ante resultado incierto, parar y
  reconciliar; no repetir PUT ni sobrescribir automáticamente.
- Identidad distinta y temporal para restore: `s3:GetObjectVersion` solo
  de los objetos y VersionId registrados, con condición de versión por
  recurso y vencimiento; sin escritura, borrado ni listado. Comprobar
  negativas IAM y el acceso efectivo, leer versiones exactas y verificar
  bytes. Restaurar en recursos desechables sin red, sin iniciar WordPress ni
  credenciales históricas; verificar tablas y archivos, limpieza y recibo.
  Retirar permisos temporales y registrar evidencia no sensible.
- Definir con el operador RPO, RTO, retención/coste y qué hacer con resultados
  inciertos antes de recurrencia. Versionado no implica WORM. No activar
  timers hasta restauración remota comprobada.

## Restore local preparado para #327

Backup `backup-20261209T130701Z`, recibo SHA-256
`4d111ba66acce8f23c7a1fc8d2589ee9e1fce473e280e0153f03d7df6e878a84`.
Su restore falló `BrokenPipeError`; la causa no está demostrada.
No usar el recibo de un backup anterior para este punto. El diff #327
espera `mariadbd` PID 1, InnoDB y `SELECT 1` autenticado; no garantiza
que esta hipótesis explique el fallo.

Tras revisión e integración, con ventana y Full CI exacto: verificar identidad,
hashes, espacio, lock sin reemplazar y ausencia de instalación en curso;
comprobar los bytes desplegados de los scripts y dependencias; ejecutar una
sola vez el drill revisado contra ese backup, con DB desechable `network
none`. Confirmar limpieza antes de aceptar el recibo y contrastar su hash
de recibo de backup, conteos y red. Un fallo, timeout, cleanup incierto o
recibo existente obliga a detener y diagnosticar; no repetir en bucle.
No instala tmpfiles ni altera el runtime por este documento.

## Paquete y conectividad comercial

Run de validación [48303488528](https://github.com/donardi-1997/bakata/actions/runs/48303488528),
SHA fuente `3fd21ddde92754e1bac63e2ecb28661f5e9ce927`; ZIP comercial
SHA-256 `13d36e4e004cf612418b4203547ea43cf9a3333f1bd15d54ef05681a0e8342e5`,
árbol `2f4c5df05a2ab10de8fdc021623e9bfba513f7b8b38d82719dc7eeaeb4a157f6`.
CI probó rollback de directorios en fixture y CRUD sintético de borrador,
no instalación real ni importación Dropify. Revalidar procedencia, SHA
exacto, diferencias respecto del árbol activo, efectos de activación y
compatibilidad antes de cualquier instalación.

Inspección estática del ZIP comercial exacto; no constituye lista exhaustiva
de red ni contrato proveedor:

| Flujo | Ruta Colombia observada | Riesgo / decisión |
|---|---|---|
| Categorías | GET `/integrations/categories/` | Lectura autenticada; probar en sandbox autorizado con TLS y timeout acotado. |
| Bodegas | GET `/integrations/warehouses/` | Lectura autenticada; no necesaria sin justificar flujo. |
| Catálogo | POST `/integrations/products/index` | Método POST usado para lectura; confirmar semántica y alcance con proveedor. |
| Producto | GET `/integrations/products/v2/{id}` | Lectura; identificar y limitar ID y tasa. |
| Estado/importación | PUT `/integrations/importlist/importstore/1` | **Mutación en Dropi** al importar; mantener denegado hasta autorización específica y prueba sandbox. No presumir reversibilidad. |
| Imágenes | `api.dropi.co` y `d39ru7awumhhs2.cloudfront.net` | `file_get_contents()` directo; no pasa por `WP_HTTP_BLOCK_EXTERNAL` ni filtros HTTP de WP. Tratar ruta/redirect/DNS/TLS/tamaño y aislamiento de red antes de habilitar. |
| Pedido | POST `/integrations/orders/myorders` | Prohibido en estas pruebas; no enviar pedidos reales. |
| Otro producto | POST `/integrations/products/{id}` | Semántica y callers deben revisarse; denegar por defecto. |

`ProductsModel.php` usa timeouts `100000` en varias rutas y registra la
respuesta de bodegas; no aprobar conectividad antes de acotar tiempo,
redirecciones, datos sensibles y destinos a nivel de transporte. Una mera
allowlist de host permitiría también rutas de mutación; una red Docker
internal es un control distinto y no debe debilitarse sin rediseñar boot,
identidad y salida. El lector aislado de #325 conserva su propia identidad y
red; no reutilizar token ni convertir el plugin comercial en lector masivo.

En ese mismo ZIP, `ProductsModel.php` crea el producto padre en `draft`,
pero la ruta `SYNC` selecciona un producto existente y escribe metadatos
y stock; además guarda `_dropi_token` como metadato de producto y crea
variaciones con estado `publish`. El estado de la variación por sí solo
no demuestra visibilidad pública con padre borrador, pero exige probarla;
tampoco es seguro inferir que todas las importaciones afectan solo
borradores nuevos. Estos hallazgos son bloqueos previos a importación real:
eliminar exposición del token sin romper usos legítimos, impedir SYNC sobre
productos no autorizados y comprobar visibilidad y efectos en sandbox.

## Secuencia reversible propuesta

1. Gates: Full CI del SHA a instalar, backup nuevo y restore local/remoto
   aislado verificables, artefacto y rollback probados, locks y operación
   serializada. Inventariar estado activo, hashes, mounts, cron y opciones
   sin imprimir credenciales; verificar efectos de migración de datos.
2. En sandbox aislado reproducir instalación y activación con el mismo
   runtime e imágenes fijadas y sin tráfico real: importación Dropify real
   mediante respuesta sintética, borrador no publicado, repetición, ausencia
   de órdenes y llamadas no previstas, pruebas negativas de privilegios,
   nonce, redirecciones e imagen. El ensayo de CRUD de #326 no cubre esto.
3. Diseñar transacción con estado durable, lock compartido, árbol activo
   preservado y su hash, staging fuera del directorio servido y renames
   controlados; fallo o interrupción debe cerrar tráfico, preservar evidencia
   y recuperar árbol previo solo si estado conocido. Ensayar puntos de corte
   y restauración de DB si hubo migración; nunca sobrescribir nuevas ventas.
   La rehearsal existente no es instalador transaccional ni rollback de DB.
4. Solo con aprobación de ventana, instalar sin egreso, sin cron ni pedidos,
   verificar salud y reversión. Habilitar rutas individualmente solo tras
   sandbox, revisión de permisos y aceptación; no publicar productos.

## Clasificación inicial de tareas

El inventario histórico de `docs/prod-recovery-two-environments.md` describe
14 acciones, no constituye inventario actual completo de WP-Cron y Action
Scheduler. Antes de recuperación obtener inventario nuevo de hooks, estados,
fechas y conteos sin argumentos ni datos personales; validar identidad.
Clasificar por callback, efecto y dueño: Action Scheduler runner, cachés,
mantenimiento WooCommerce y telemetría requieren revisión; cancelación de
impagos, lotes de pedidos, privacidad, stock, proveedor y cualquier hook
desconocido son potencialmente mutantes y permanecen bloqueados. No ejecutar,
borrar, reprogramar masivamente ni limpiar claims a ciegas. Determinar
caducidad, efectos duplicados, idempotencia y forma de ejecución individual
en sandbox antes de cualquier intervención, con rollback y evidencia.
