# Bakatá Intelligence — plan del piloto de investigación etapa 3

Estado: **borrador para ratificación del operador**. No activa consultas externas,
no contrata servicios, no publica productos y no modifica WooCommerce. Reutiliza
`bakata-stage3-market-evidence-v1`, los adaptadores offline y la cola persistida
de etapa 2; no crea un segundo motor.

Insumos: `docs/intelligence-stage3-market-validation-design.md` (§§1–6, incluida
3bis), `Stage3MarketEvidenceContract`, `Stage3EvidenceWorksheet`,
`evidence_connector.py`, `trends_rss_adapter.py`, `mercadolibre_api_adapter.py`,
`docs/intelligence-international-ad-signal.md` y la metodología §4/§6/§9/§10.

Marcas: **(C)** dato del contrato/código/documentación citada. **(P)** parámetro
operativo propuesto: no es medición, tarifa ni disponibilidad verificada; el
operador lo ratifica o cambia antes de la corrida. Toda cuota o disponibilidad se
revalida contra la documentación oficial antes de implementar.

## 1. Alcance y orden

- **Universo:** cola persistida de etapa 2 sobre los 372 `apto` con BOS y capas
  Pareto. El piloto consume `summarize/listQueue/getResult` tal cual: no
  recalcula score, BOS ni capa.
- **Orden:** primero la capa Pareto 1. Su tamaño es
  `N1 = countsByLayer["1"]` del resultado Stage 2 vigente (mismo
  `population_sha256` y `stage2_config_sha256`), **nunca una constante**. El 74
  acreditado en Gen13 es solo expectativa de contexto.
- **Después:** capas 2–13 de la cola (2..N en el contrato), sin exclusión. La
  prioridad solo ordena horas de revisión (metodología §6 y §10 prohíben cuotas
  arbitrarias).
- **Sin cuotas:** ningún producto sale de la cola por no ser capa 1. El tamaño
  de lote es capacidad operativa declarada, no una cuota de selección.
- **Hoja de trabajo:** `wp bakata-stage3 worksheet --layer=1` para la primera
  fase y sin filtro para cobertura completa; `queue_filter` registra el filtro.
  `--out` fuera del web root y nunca sobre enlaces.
- **Cierre de fase:** cobertura completa o lista explícita de pendientes por
  causa (`blocked`, `unavailable`, evidencia insuficiente). Nunca abandono
  silencioso ni conversión a cero.

## 2. Mecanismos por fuente y automatización permitida hoy

Clases: **A** automatizable hoy con vía autorizada · **G** requiere
aprobación/cuenta · **H** intervención humana registrada · **X** restringido.

| Fuente | Clase | Mecanismo hoy | Puede aportar | No puede aportar |
|---|---|---|---|---|
| Google Trends RSS | **A** | Feed público oficial; captura en Host Agent + normalización offline | Términos en tendencia por geo, cubo de tráfico, `pubDate`, captura UTC y hash | Interés de un término que no está en tendencia, volumen absoluto, ventas, estacionalidad probada |
| Google Trends Explore | **H** | CSV manual | Índice relativo 0–100 por solicitud | Volumen absoluto, ventas; baja reproducibilidad |
| Meta Ads Library web (CO) | **H** | Captura humana | Anunciantes/creativos activos, inicio, landing | Gasto, impresiones, CAC, conversiones, historial inactivo |
| Meta Ads Library API | **G/X** | No usar para CO comercial | Solo políticos/tema mundial y comerciales UE/RU | Anuncios comerciales solo-CO |
| TikTok Creative Center | **H** | Captura humana | Top Ads/Products por sector y región (ranking opaco) | Conversión COD, margen, demanda propia |
| TikTok Discovery API | **G** | Bloqueada hasta cuenta de anunciante con permiso | Top 200 hashtags, 1/7/30/120 días, 10 QPS | Demanda o ventas por producto |
| Mercado Libre CO API | **G** | Bloqueada hasta app+OAuth; `capture_allowed=false` | Listados, precio/moneda, vendedor, categoría, permalink, cantidades referenciales | Stock real, ventas, conversión, estadísticas derivadas sin autorización |
| Mercado Libre web | **H** | Observación manual | Listados, precios, multiplicidad de vendedores | Ventas, conversión, cobertura total |
| Catálogo propio | Interno | Automático local | Estructura del catálogo observado | Demanda o competencia externas |
| Revisión del operador | **H** | Juicio documentado | Diferenciación, riesgo, equivalencia | No es medición ni autentica la fuente |

Brechas a resolver antes de capturar:
1. El manifiesto no tiene `kind` para Trends RSS ni API de Mercado Libre:
   etiquetarlos como UI/manual sería procedencia falsa. Extender el contrato o
   mantenerlos en el registro privado sin manifiesto.
2. Semántica de `automated_queries` para una captura RSS automática.
3. Falta la declaración del conector `google_trends`/`official_public_feed`/
   `authorized` con `authorization_ref` antes de la primera captura.

## 3. Presupuesto y límites

**Gasto de terceros: cero.** Sin suscripciones, APIs de pago, revendedores ni
cuentas nuevas. Sin cron en PROD: captura pull-based en Host Agent local y
evaluación offline.

| Fuente | Llamadas por corrida | TTL | Reintentos | Artefacto |
|---|---|---|---|---|
| Trends RSS | 1 GET por geo (piloto CO) **(P)** | 3600 s **(C)** | 1 reintento y `unavailable` **(P)** | XML ≤256 KiB **(C)**; ≤10 ítems |
| Trends Explore manual | 0 | 7 días **(P)**; contrato admite ≤30 **(C)** | n/a | CSV privado + `raw_sha256` |
| Meta Ads Library | 0 (humano) | 7 días **(C)** | n/a | Captura + URL por producto y fecha |
| TikTok Creative Center | 0 | 7 días **(P)** | n/a | Captura privada + hash |
| TikTok Discovery | 0 hasta cuenta; ≤1 por hashtag/rango **(P)** | 24 h **(P)** | Máx. 3 **(P)** | JSON normalizado |
| Mercado Libre API | 0 sin OAuth; 1 GET `/sites/MCO/search` por producto, `limit=100`, 1 página **(P)** | 86400 s **(C)**; listas 6 h | Jitter, máx. 3, respetar `Retry-After` **(P)** | ≤100 resultados |
| Mercado Libre web | 0 | 24 h | n/a | Captura privada + hash |
| Revisión del operador | 0 | Fecha del manifiesto | n/a | Notas ≤2000 **(C)** |

Fórmula de llamadas automáticas: `≤1` (Trends RSS CO) `+ K` (una por producto
solo si Mercado Libre API está autorizada), con `K` = capacidad de revisión
declarada **(P)**, no una cuota que descarte productos.

Topes: manifiesto ≤20 fuentes, ≤20 refs por dimensión, notas ≤2000 **(C)**;
hoja ≤10 000 entradas **(C)**; artefactos en Git: 0; Trends ≤256 KiB **(C)**.

Backoff 429: respetar `Retry-After`; si no, exponencial con jitter, máx. 3
**(P)**; agotado → fuente `unavailable` y fin. **Nunca 429 → muestra vacía,
cero demanda o cero competencia.**

## 4. Procedencia, caché, dedup y actualización incremental

Manifiesto: `schema`, `manifest_id`, `stage2_binding`, `captured_on`,
`operator_ref`, `sources[]`, `dimensions{}`, `automated_queries`,
`commercial_authorized`, `dispatch_authorized`, `publication_authorized`, todos
los flags `false`. `manifest_id` es determinista y **no es firma**. `captured_on`
no futuro; `source.captured_on` ≤ `captured_on`; ventanas ≤ captura y ordenadas.

Fuente: `kind`, `source_ref`, `raw_sha256`, `captured_on`, `query_ref`, `geo`,
`window_start`, `window_end`; `source_ref`/`query_ref` son tokens (nunca rutas);
`source_ref` único entre todos los `kind`.

Dimensión: `status` (`not_started|insufficient_evidence|reviewed|blocked`),
`finding`, `evidence_refs[]`, `notes`; `reviewed` exige ≥1 referencia del mismo
manifiesto; `not_started` solo `unknown` y sin referencias.

Claves naturales: Trends RSS
`sha256(source|geo|title|pubDate|approx_traffic)`; Explore
`sha256(source|geo|terms|window|granularity)` (nunca por valores: Trends
reescala); Discovery `sha256(source|geo|hashtag_id|date_range|fecha)`; Meta
manual `library_id` o `page_id+creative_hash`; Mercado Libre `item_id+seller_id`;
catálogo propio identidad interna.

Caché por `natural_key` + `payload_hash`: mismo payload idempotente; payload
distinto supersede. Append-only con `supersedes_observation_id`; la vista
vigente es la más reciente dentro del TTL. Vencido → `stale_flag`; no
disponible/vacío/ausente → `not_observed` o `unavailable`. **Nunca cero.**

## 5. Criterios de aceptación

Definiciones: **producto revisado** = manifiesto validado con ≥1 dimensión
`reviewed` (evidencia comercial, no solo un artefacto) **y** `relevance.match`
en `exact|probable` con revisor y fecha; `unreviewed`/`unrelated` no cuenta
aunque el manifiesto valide. **Parcial** = artefacto válido con dimensiones
`insufficient_evidence`/`blocked`; **fallido** = captura rechazada, manifiesto
que afirma evidencia y no valida, o sin artefacto válido al cierre.

| ID | Criterio | Verificación |
|---|---|---|
| AC1 | Cobertura capa 1 **con evidencia relevante**: cada una de `N1` identidades con ≥1 manifiesto validado, ≥1 dimensión `reviewed` y `relevance.match` en `exact|probable` revisada | Hoja `--layer=1` contra el mismo SHA Stage 2; `unreviewed`/`unrelated` se listan como faltantes; 74 no se codifica |
| AC2 | Cero consultas no autorizadas: toda captura con declaración `authorized` y `capture_allowed`; sin scraping/endpoints internos/pytrends | Bitácora con `authorization_ref`; no autorizadas = 0 |
| AC3 | Cero PII en Git: solo tokens, fechas y hashes | Revisión del diff; 0 hallazgos |
| AC4 | 100 % de manifiestos afirmados pasa `validate(asOf=corrida)`; digest reproducible; flags false; sin fechas futuras | Revalidación local; `rejected` = 0 para evidencia afirmada |
| AC5 | Igualdad de conteos con la cola: `entry_count+unrankable_skipped` = filas; `priority.pareto_1_first` = `countsByLayer["1"]`; suma de bandas = `entry_count`; con filtro, `entry_count` = `countsByLayer["1"]` | Mismo SHA Stage 2 para hoja y contadores |
| AC6 | Capas 2–13 incluidas: ninguna excluida, sin cuotas | Conteo por capa suma la cola rankeable |
| AC7 | Cero gasto de terceros | Sin cuentas nuevas de pago |

Resultado: **cumplido** = AC1–AC7; **parcial** = AC2–AC7 con
`0 < cobertura < N1` y huecos explícitos; **fallido** = consulta no autorizada,
incidente PII, 0 manifiestos válidos o desajuste de conteos.

## 6. Fuera de alcance

Scraping de Meta/TikTok/Mercado Libre/Trends Explore; Meta `ads_archive` para CO
comercial; TikTok Research/Commercial Content API; endpoints internos;
pytrends; servicios de pago o revendedores; publicación de productos, campañas,
gasto, envío a proveedores, cambios de precio o mutaciones WooCommerce;
convertir evidencia en probabilidad de venta, margen confirmado o autorización
comercial (siempre `commercial_authorized=false`); instalar dependencias, cron o
deploy en PROD.

## 7. Autorizaciones requeridas del operador

1. Alcance y `N1` desde el SHA Stage 2 vigente.
2. Trends RSS: declaración `authorized` con `authorization_ref` y captura en Host Agent.
3. Brechas de contrato: `kind` para RSS/API y semántica de `automated_queries`, o registro privado sin manifiesto.
4. Mercado Libre: solicitar app+OAuth o quedarse en web manual.
5. TikTok: solicitar cuenta de anunciante o solo Creative Center manual.
6. Parámetros: capacidad de revisión, TTL no documentados, backoff y tope del almacén privado.
7. Ratificar AC1–AC7 y las definiciones cumplido/parcial/fallido.

## 8. Referencias

`docs/intelligence-stage3-market-validation-design.md` · `Stage3MarketEvidenceContract.php` ·
`Stage3EvidenceWorksheet.php` · `evidence_connector.py` · `trends_rss_adapter.py` ·
`mercadolibre_api_adapter.py` · `docs/intelligence-international-ad-signal.md` ·
`INTELLIGENCE-PRODUCT-SELECTION-METHODOLOGY.md`.
