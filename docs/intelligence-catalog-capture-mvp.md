# Captura de productos - MVP, telemetría y reutilización AWS

Fecha: 2026-12-09. Objetivo del operador: recorrer el catálogo completo; referencia
visual informada de 9.999 productos, no total certificado. La base restaurada
conserva 130 identidades y 220 observaciones (SSM 930fc04e-5f55-4e96-838d-9715abc303db,
lectura agregada: 130 digests latest correctos, stock desconocido y más de 24h
en todos). Los tres directorios de evidencia del censo anterior están ausentes
en PROD. No reconstruir checkpoint ni conceder presupuesto a partir del conteo
WordPress. Verificar recuperación de recibos antes de adoptar un historial.

## Estado de la infraestructura existente

La fundación `bakata-research-foundation` existe en `us-east-1`. S3 y DynamoDB
son persistentes; ECS está activo con cero tareas/servicios y ninguna task
definition activa. Lambda coordinator `State=Active` pero
`ReservedConcurrentExecutions=0` y plantilla `index.handler` placeholder
deshabilitada. El ledger describe cuatro items (conteo aproximado de
DescribeTable); el bucket tiene cuatro objetos bajo `fixture-research`.
Los repositorios originales contienen imágenes fixture (coordinator, MariaDB,
worker); los repositorios live nuevos no tienen imágenes. El perfil y anchor
del lector están deshabilitados; el grupo watchdog no tiene schedules.
Esto no equivale a infraestructura live admitida ni a autorización.

Reutilizar cluster, ledger y bucket de evidencia preservando el prefijo
`fixture-research`. Estudiar los adaptadores `research_pair_dynamo_ledger` y
worker/proxy AWS existentes. Antes de ejecución real, revisar contrato de red,
identidad, imágenes y costos, y publicar artefactos por el pipeline autorizado
con digest y evidencia del SHA.

## Contrato de telemetría de captura

El coordinador del host es la autoridad del checkpoint. Intelligence no
reconstruye progreso desde WordPress ni desde la referencia 9.999.

- Esquema: `bakata-catalog-capture-status-v1`, opción de WordPress
  `bakata_catalog_capture_status_v1` (`autoload=false`), máximo 32 KiB.
- El publicador fijo `infra/research-worker/catalog-census-publication.php`
  acepta el modo `status`; valida el payload con
  `VisibleCatalogPanel::decodeStatus()`, lo guarda y exige lectura de vuelta.
  No acepta HTML, secretos, rutas, comandos ni identidades de proveedor.
- El coordinador lo emite con
  `catalog_census_runtime --publish-status` (lee `snapshot()` y publica por el
  mismo canal docker-exec ya usado para las páginas). Requiere que el runtime
  instalado y el publicador sean el mismo SHA revisado.
- La UI solo muestra el payload validado. Si falta, está vencido o es inválido,
  muestra «Sin telemetría publicada»; nunca inventa valores.

Campos agregados (`capture`): `discovered`, `captured_pages`,
`captured_observations`, `new`, `updated`, `unchanged`, `pending_reference`,
`failed_windows`, `uncertain_windows`, `duplicates`, `repeated_observations`,
`stock_unknown`, `speed_products_per_hour`, `last_checkpoint_at`, `eta_seconds`, `eta_basis`,
`next_page`, `state`, `reference_total`, `coverage_verified`,
`provider_total_verified`, `global_snapshot`. Los tres últimos son siempre
`false`: la referencia no certifica cobertura ni total del proveedor.

Definiciones:

- Descubiertos: identidades únicas del recorrido contiguo auditado.
- Capturados: observaciones presentes en el archivo puente, ya publicadas en
  WordPress y verificadas por hash de página.
- Actualizados: identidades cuya observación difiere de la anterior.
- Pendientes: `max(referencia - descubiertos, 0)`; es una brecha respecto a la
  referencia del operador, no un saldo del proveedor.
- Velocidad y ETA: derivadas de la cronología real del archivo (`MIN(at)` a
  `MAX(at)`); la ETA se etiqueta `reference` o `goal` y solo aparece cuando la
  tasa es medible. No es una promesa.
- Duplicados: conflictos de identidad rechazados por el checkpoint. Las
  reobservaciones históricas se informan aparte (`repeated_observations`).

## Controles del operador

En «Captura de productos»: Iniciar captura completa, Pausar, Reanudar, Cancelar
de forma segura, Actualizar estado y Actualizar catálogo. Todos los POST exigen
capacidad `manage_options`, nonce, método POST y lock SQL; no hay botones
decorativos.

- Iniciar registra una solicitud `catalog-<32 hex>` con caducidad de siete días.
- Pausar impide nuevas ventanas; no interrumpe una ventana ya reservada.
- Reanudar solo retira la pausa local; no reinicia presupuesto ni checkpoint.
- Cancelar registra la cancelación y bloquea nuevas ventanas (`censusRequest()`
  devuelve null). No termina una ventana reservada ni borra evidencia.
- Otra ronda tras cancelar o consumir la solicitud exige conciliación del
  operador y una política root nueva.

La ejecución continúa en el host aunque el navegador se cierre: el timer del
sistema y el checkpoint durable son los responsables, no la sesión web.

## Flujo de captura y límites

- Descubrimiento por páginas del conector autorizado; tamaño máximo de página
  10 en el contrato actual, con IDs crecientes y sin solapamiento entre
  ventanas. Una página parcial/vacía es un fin observado, no prueba de
  cobertura.
- Deduplicación por `(tienda, ID)` con historial por instante; nunca se fusionan
  productos ni se descarta una observación.
- Checkpoint SQLite privado con ventanas adoptadas, presupuesto cargado antes
  de activar, pausa durable, recuperación de ventana incierta sin reintento.
- Concurrencia: lock local exclusivo, una ventana a la vez, pausa mínima de
  10 s entre páginas.
- Reintentos y backoff: no hay reintento automático de una página incierta ni
  de errores 429/5xx del proveedor; la reconciliación es explícita y conserva
  el cargo. El backoff es la cadencia de la política (300 s inicial, 6-24 h en
  mantenimiento) y el bloqueo por reclamo activo, no una tormenta de reintentos.
  Un fallo de publicación o de cierre deja la ventana bloqueada para revisión.
- Captura incremental en modo mantenimiento con una política separada; no se
  activa como continuación implícita de la fase inicial.
- Errores: ventanas fallidas e inciertas quedan contadas; la evidencia vive en
  el directorio privado del coordinador y el catálogo registrado.
- Cobertura: solo se declara el estado observado. No hay snapshot global ni
  total certificado del proveedor.

## Dependencias y separación

El plugin comercial Dropify y su conectividad con Dropi son responsabilidad del
agente comercial. Este PR no modifica el plugin comercial, sus credenciales, la
red de PROD ni permisos IAM. El lector de Intelligence consume únicamente las
páginas proyectadas por el conector endurecido ya revisado.

Una captura real del catálogo completo requiere: conectividad comercial
autorizada, identidad del controlador y ventana de lector admitidas, política
root aprobada y runtime instalado. Sin esas dependencias se validan los
contratos offline y con fixtures; no se declara captura real ni cobertura.

## Validación

- Python (WSL/Linux): `test_dropify_*`, `test_catalog_census_*`,
  `test_catalog_census_host_runtime`.
- PHP: `php -l` de archivos cambiados y
  `php scripts/test-visible-catalog-panel.php`.
- Navegador CI: `qa/intelligence-admin.mjs` sobre la instalación desechable,
  con fixture de estado y controles; no consulta AWS ni al proveedor.
- BCI Fast durante el desarrollo y BCI Full para el SHA definitivo antes de
  integrar o desplegar.
- Pendiente de autorización real: piloto de captura, pausa, reanudación y
  recuperación contra Dropi, y censo completo.

## Brechas conocidas (no presentadas como completas)

- Ronda de actualización tras un recorrido terminal: el checkpoint actual
  representa un recorrido contiguo. Una segunda ronda exige auditoría por
  ronda y una identidad de ledger nueva sin predecesor; se diseñará en un PR
  separado para no debilitar la deduplicación entre ventanas.
- Inventario de categorías: las categorías se capturan por producto; no hay un
  censo independiente de categorías sin un endpoint autorizado adicional.
- Reintentos del proveedor: deliberadamente ausentes ante incertidumbre; la
  recuperación es explícita y conserva el cargo.
- Piloto real y censo completo: bloqueados por la conectividad comercial
  (agente 3) y por la autorización de ventana/identidad del lector.
- La telemetría publicada solo se actualiza cuando el runtime instalado puede
  ejecutar el publicador fijo; si no, la UI muestra desconocido.

