# Auditoría de rendimiento y estabilidad 4 GB — Intelligence

Fecha: 2026-12-16 · Base: `origin/main` `5108ea31` y `fix/ui-polish-followups` `14dea86d`
(archivos de código idénticos salvo etiquetas de filtro de #764).
Ejecutada por SubQ Savant 1.4 Free MAX delegado por A3. Solo lectura, sin PROD ni
sandbox. No se tomaron mediciones nuevas: las cifras citadas son las ya
registradas en el repositorio.

## Veredicto

- El camino de publicación privada del portafolio ya está acotado (256 KiB,
  900 s, máximo 10 experimentos) y `PrivatePublicationReader` valida tamaño,
  edad, modo, enlaces y truncamiento antes de decodificar. **Sin hallazgo
  accionable** ahí.
- Los riesgos reales para PROD 4 GB están en la **ruta de lectura del embudo**:
  `summarize()` y `listQueue()` cargan en PHP mucho más de lo que muestran, y
  la evaluación etapa 2 repite una CTE pesada por cada lote de 500.

## Ya resuelto (no repetir)

- Proyección de cola etapa 2 sin `record_payload` (`CommercialStage2Store.php:1418-1424`).
- Upserts por lotes de 100 filas / 512 KiB y poda por lotes de 500.
- Cursores keyset, no offsets, en la cola etapa 2.
- Catálogo observado paginado (20/página, tope 5000 páginas) y tabla limitada a 100 000 observaciones.
- `observedOverview()` memoizado por petición.

## Hallazgos priorizados

### P0 — render del panel (mayor impacto)

1. **`summarize()` carga toda la tabla etapa 2, incluido cada `record_payload`.**
   `CommercialStage2Store.php:1541-1606` selecciona y decodifica todas las filas
   en cada render del embudo (`FunnelPanel.php:336`), aunque la sección esté
   colapsada. Memoria lineal con el número de aptos.
   *Línea de fix:* un agregado SQL sobre valores ya persistidos
   (`COUNT(*)`, `GROUP BY pareto_layer`, `JSON_EXTRACT` de gates/rentabilidad).
   No movería fórmulas económicas. Requiere firma de A4 y actualizar la
   aserción que fija el SELECT actual
   (`scripts/test-commercial-stage2-persistence.php:359`).
   *Evidencia mínima:* igualdad con la salida actual sobre fixtures + benchmark
   sintético de 10k filas con memoria pico y nº de consultas.

2. **`listQueue()` trae todas las filas filtradas y ordena en PHP.**
   `CommercialStage2Store.php:1419-1455` no tiene `LIMIT` SQL; carga columnas de
   todas las filas para paginar 20. *Línea de fix:* lectura en dos fases
   (identidades de la página → columnas completas de esas ≤20); después, con
   firma de A4, columnas e índices para empujar el keyset a SQL.
   *Evidencia:* nº de consultas constante y filas recuperadas ≤ límite,
   repitiendo los fixtures de orden/ cursor existentes.

### P1 — evaluación y estabilidad

3. **`prodLatestChunk()` re-ejecuta `MAX(observed_at) GROUP BY identity` por cada lote de 500.**
   `CommercialStage2Store.php:947,1971-1975`: el coste del pase completo es
   cuadrático en observaciones. *Fix:* materializar las últimas identidades una
   vez por corrida o leer por tramos index-only y unir después. Evidencia: una
   sola ejecución por corrida y mismo resumen/`population_sha256`.

4. **Memoria pico de evaluación O(población)** con varias copias retenidas;
   el runner fija 512 MB tras medir 152 MB a ~10k (`scripts/run-bakata-stage2-eval.php:3-5`).
   *Fix:* normalizar solo identidades apto, hash incremental de
   `population_sha256` y streaming de lotes. Sin tocar la matemática de
   `OpportunityScore`/`CommercialProfitability`.

5. **N+1 y locks por fila en el render del embudo.**
   `FunnelPanel.php:619-678`: por cada identidad se leen evidencias de mercado,
   se toman dos locks nombrados con espera de 3 s, se recalcula el candidato de
   coste y se consulta el store etapa 1 (`SHOW TABLES` repetido).
   *Fix:* una consulta por lote para las 20 identidades, un único ámbito de lock
   (o lectura consistente sin lock), proyección de estado para badges y
   memoización de existencia de tablas por petición. Las escrituras y su
   bloqueo no cambian.

6. **Búsqueda observada repite la CTE de última observación** (conteo + página
   + overview = tres pases) y calcula el join de observación previa aunque el
   orden por defecto no necesite deltas (`VisibleCatalogPanel.php:365-406,279-290`).
   *Fix:* una sentencia con `COUNT(*) OVER ()`, join previo solo para
   `price_change`/`stock_change`, guard de tiempo también en conteo/página y
   caché corta opcional del overview. Archivo compartido con el carril A1:
   coordinar antes de editar.

### P2 — seguimiento menor

7. Tres `GROUP BY` sin índice por render etapa 1 (`FunnelPanel.php:156-194`):
   añadir índices `(rules_version, status/primary_reason/category_key)` o caché
   corta invalidada por evaluación.
8. Listas de opciones de capa/categoría sin tope en HTML (`FunnelPanel.php:200-204,355-359,386-387`):
   limitar a top-N con filtro explícito.
9. Una fila observada malformada aborta toda la sección (`FunnelPanel.php:629`):
   aislar cada fila con su try/catch y usar `?? null`; añadir prueba de registro máximo.
10. Cursor etapa 2 de más de 1024 caracteres se descarta en silencio
    (`FunnelPanel.php:304`): fixture con IDs largos y subir tope o hashear la tupla.
11. `record_payload` duplica gates/rentabilidad/manifest ya almacenados
    (`CommercialStage2Store.php:685-710,1073-1109`): recorte estructural con plan
    de migración y firma de A4, no edición directa.

## Frontera A4

Todas las optimizaciones propuestas son de lectura, agregación, proyección o
caché sobre registros ya producidos por A4. Ninguna recalcula márgenes, comisiones,
BOS ni Pareto en SQL o en la UI. El bucle O(k²) de
`OpportunityScore::paretoLayers()` (`OpportunityScore.php:712-728`) es lógica
comercial de A4: solo debe cambiarse con prueba de equivalencia exacta y
benchmark, fuera de esta auditoría.
