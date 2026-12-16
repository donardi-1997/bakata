# Bakatá Intelligence — etapa 3: validación de mercado basada en evidencia

Estado: diseño y contrato offline preparados. No activa consultas externas,
scraping, conectores de red, servicios contratados, publicación de productos,
gasto publicitario ni mutaciones WooCommerce.

## 1. Alcance y relación con las etapas acreditadas

Nota de nomenclatura: el roadmap de la metodología numera la rentabilidad como
fase 3 y los snapshots externos manuales como fase 4. Esta directiva del
operador agrupa ambas bajo «etapa 3: inteligencia de mercado y validación
externa de oportunidades»; el esquema se mantiene `bakata-stage3-market-evidence-v1`
por esa instrucción, sin reclamar que sustituye la numeración del roadmap.

La etapa 1 ya clasifica el catálogo observado con `prequal-1.1.0`. La etapa 2
ya produce BOS (O/C/R), capas Pareto y la cola persistida para los 372 aptos.
Etapa 3 no reemplaza ninguno de esos motores y no convierte una señal de
mercado en una utilidad, una probabilidad de venta o una autorización.

La cola de investigación es incluyente:

* **Primero:** capa Pareto 1 (74 productos), por prioridad operativa.
* **Después:** capas Pareto 2..N, que siguen siendo candidatos y no se
  excluyen por no pertenecer a la primera capa.
* La prioridad solo ordena horas de revisión; no cambia BOS, no altera la
  capa y no crea un corte arbitrario.

El contrato puro `Stage3MarketEvidenceContract` devuelve `pareto_1_first` o
`remaining_candidate` y siempre `excluded=false`. Reutiliza el resultado de
Stage 2 mediante `stage2_binding`; no recalcula el score ni Pareto.

## 2. Preguntas que sí y que no responde

| Dimensión | Método reproducible en v1 | Puede observar | No puede afirmar |
|---|---|---|---|
| Demanda | Google Trends web UI, consulta manual, geo y ventana congeladas; CSV/archivo bruto privado con SHA-256 | Índice relativo y dirección dentro de esa solicitud | Volumen absoluto, ventas, conversión o demanda de Bakatá |
| Tendencias | Comparar snapshots del mismo término, geo y ventana con fecha explícita | Cambio relativo entre snapshots comparables | Causalidad, estacionalidad probada o ventas |
| Competencia | Mercado Libre CO y revisión manual de listados equivalentes; URL/precio/vendedor declarados | Contexto visible de listados y multiplicidad observada | Ventas, cuota, conversión o cobertura total |
| Saturación publicitaria | Meta Ads Library CO y TikTok Creative Center, consulta manual | Anunciantes/creativos visibles y fecha mostrada | Gasto, impresiones, CAC, conversiones o ausencia de anuncios |
| Diferenciación | Checklist manual de atributos, uso, variante, tamaño, garantía, entrega y contenido; se ancla a catálogo y evidencia | Diferencias concretas revisadas | Ventaja competitiva, elasticidad o protección legal |
| Estacionalidad | Snapshots de Trends con ventanas comparables y calendario declarado | Patrón relativo observado si existe evidencia suficiente | Pronóstico, causalidad o demanda futura |
| Riesgo de producto | Reutilizar flags de Stage 1, restricciones conocidas, revisión de categoría/logística y notas del operador | Riesgos/pendientes documentados | Seguridad, legalidad o ausencia de riesgo sin revisión especializada |

Una muestra vacía, parcial, bloqueada o no disponible se conserva como
estado explícito; nunca se transforma en cero, baja saturación o ausencia de
competencia. Las fechas de anuncios no prueban ventas ni continuidad de
entrega. La metodología base es
`INTELLIGENCE-PRODUCT-SELECTION-METHODOLOGY.md`, §4, §9 y §10.

## 3. Fuentes autorizadas y conectores

El catálogo de fuentes de `Stage3MarketEvidenceContract::sourceCatalog()` es
deliberadamente pequeño:

* `google_trends_ui` — captura manual de la interfaz pública;
* `meta_ads_library` — búsqueda manual en la biblioteca pública;
* `tiktok_creative_center` — captura manual de la interfaz pública;
* `mercado_libre_web` — observación manual de listados;
* `stored_catalog` — snapshot interno ya almacenado;
* `operator_review` — revisión manual con referencia privada.

Los conectores son **preparadores de solicitud y validadores de artefacto**,
no clientes HTTP:

1. el operador define términos, filtros, geo, ventana y referencia;
2. obtiene manualmente el archivo/captura conforme a los permisos de la
   fuente;
3. conserva el artefacto fuera de Git y calcula `raw_sha256`;
4. registra la referencia, fecha y límites en el manifiesto;
5. el evaluador local valida el manifiesto y produce solo flags de evidencia.

Quedan fuera del contrato: pytrends/no oficiales, scraping, Meta API para
anuncios comerciales CO, Mercado Libre API sin autorización, endpoints
ocultos, credenciales, cron y consultas en el momento del scoring. La
implementación existente `VisibleTrendRadar` prepara el paquete manual de
Meta/TikTok/competencia internacional sin red; `ObservedMarketEvidence`
conserva referencias manuales de listados; `MarketSnapshot` valida
proyecciones locales existentes. No se crea un segundo motor para ninguna de
esas funciones.

## 4. Contrato de manifiesto

Cada candidato se liga a un resultado Stage 2 exacto:

```json
{
  "schema": "bakata-stage3-market-evidence-v1",
  "manifest_id": "<sha256 de identificación del manifiesto>",
  "stage2_binding": {
    "identity": "<identity sha256>",
    "prequal_evaluation_id": "<sha256>",
    "population_sha256": "<sha256>",
    "stage2_config_sha256": "<sha256>",
    "pareto_layer": 1
  },
  "captured_on": "YYYY-MM-DD",
  "operator_ref": "operator-ref",
  "sources": [
    {
      "kind": "google_trends_ui",
      "source_ref": "private-artifact-ref",
      "raw_sha256": "<sha256 del CSV/captura>",
      "captured_on": "YYYY-MM-DD",
      "query_ref": "query-definition-ref",
      "geo": "CO",
      "window_start": "YYYY-MM-DD",
      "window_end": "YYYY-MM-DD"
    }
  ],
  "dimensions": {
    "demand": {
      "status": "reviewed",
      "finding": "rising",
      "evidence_refs": ["private-artifact-ref"],
      "notes": "Descripción del hallazgo, no una métrica inventada."
    },
    "trends": {"status": "not_started", "finding": "unknown", "evidence_refs": [], "notes": ""},
    "competition": {"status": "not_started", "finding": "unknown", "evidence_refs": [], "notes": ""},
    "ad_saturation": {"status": "not_started", "finding": "unknown", "evidence_refs": [], "notes": ""},
    "differentiation": {"status": "not_started", "finding": "unknown", "evidence_refs": [], "notes": ""},
    "seasonality": {"status": "not_started", "finding": "unknown", "evidence_refs": [], "notes": ""},
    "product_risk": {"status": "not_started", "finding": "unknown", "evidence_refs": [], "notes": ""}
  },
  "automated_queries": false,
  "commercial_authorized": false,
  "dispatch_authorized": false,
  "publication_authorized": false
}
```

Reglas mínimas:

* hashes, identidad, fechas y binding exactos; no se acepta una fecha futura;
* toda fuente externa exige `query_ref`; toda fuente exige artefacto y hash;
* una dimensión `reviewed` debe citar al menos una fuente del mismo
  manifiesto; `not_started` solo admite `unknown` y ninguna referencia;
* `automated_queries`, publicación, despacho y autorización comercial deben
  ser `false`;
* el contrato no contiene números de demanda, competencia o saturación. Si
  una fuente entrega valores, se conservan en el artefacto privado y el
  manifiesto solo referencia el archivo exacto;
* el digest del manifiesto es reproducible después de validarlo; no es una
  firma ni autentica al operador o a la fuente.

### Hoja de trabajo para la cola real

`Stage3EvidenceWorksheet` (CLI de solo lectura, sin red) exporta la cola
persistida de etapa 2 como hoja de trabajo:

```sh
wp bakata-stage3 worksheet --layer=1 --operator=<ref> \
    --captured-on=YYYY-MM-DD --out=/ruta/privada/hoja.json --user=<administrador>
```

Cada entrada lleva el `stage2_binding` exacto (identidad, evaluación de
etapa 1, hashes de población y configuración, capa), su banda de prioridad y
las siete dimensiones en `not_started`/`unknown`. La hoja no inventa fuentes
ni hallazgos: el operador las completa con capturas manuales y
`manifestFromEntry()` ensambla el manifiesto validado (con
`suggestManifestId()` determinista) solo cuando hay al menos una fuente o una
dimensión revisada. Sin filtro se incluyen las capas 2–13 (la prioridad solo
ordena); si se usa `--layer`, el filtro queda registrado en `queue_filter` de
la hoja y las filas sin capa Pareto se omiten y se cuentan en
`unrankable_skipped`. `--out` se rechaza dentro del web root y sobre enlaces;
se escribe por archivo temporal privado + rename. Sin `--out`, el JSON va por
stdout y el resumen por stderr.

## 5. Selección, experimentación y aprendizaje

### Selección explicable

La selección v1 es una intersección auditable de:

1. Stage 1 `apto`;
2. Stage 2 con BOS/Pareto persistidos;
3. unit economics calculables o bloqueo explícito por costes;
4. manifiestos de mercado disponibles y sus flags por dimensión;
5. autorización humana separada.

No se mezclan O/C/R en un número opaco, no se rellenan faltantes con 50,
no se imputa demanda y no se presenta una captura como una medición de
ventas. La interfaz debe mostrar identidad, hashes, fuente, fecha, estado y
limitaciones junto al producto.

### Experimentación futura

Antes de cualquier prueba se requiere un presupuesto, una ventana, un
criterio de parada y autorización separada. La prueba debe ser reversible,
manual y no publicar automáticamente: borrador/landing revisada, canal
permitido, seguimiento de pedidos y gasto real, sin activar proveedores ni
órdenes desde este contrato. Los controles, exposición, coste, rechazos,
devoluciones y motivos de abandono deben quedar vinculados al mismo
`identity` y a un `experiment_ref`.

Ningún resultado Stage 3 autoriza por sí solo publicidad, compra, publicación
o envío a proveedor. Esa decisión sigue siendo del operador y de los gates
de comercio existentes.

### Aprendizaje

Tras ventas maduras, reemplazar gradualmente los priors por registros propios
de `r`, `q`, CAC, flete, conversión y repetición. No activar ABC/XYZ ni
bandits antes del requisito de la metodología (mínimo 12 buckets mensuales
maduros). Cada re-evaluación debe conservar snapshot, ventana, versión de
configuración y razones de cambio; los candidatos no observados no se
convierten en descartados permanentes.

## 6. Integración y criterios de aceptación

* **A3:** consume `summarize/listQueue/getResult` de Stage 2 tal cual. La UI
  futura puede filtrar `pareto_layer=1`, mostrar la banda de prioridad y
  navegar a cada manifiesto; no cambia el contrato Stage 2.
* **A2:** integra exclusivamente mediante builder, Full CI del SHA final,
  freeze y release autorizado. No hay deploy directo, activación de
  conectores ni cambios de topología.
* **Costes Stage 2:** el formulario estructurado usa
  `CommercialCostDeclaration`; el motor existente sigue validando rangos y
  calculando unit economics. La procedencia se almacena aparte y no altera
  `stage2_config_sha256`.
* **Aceptación offline:** un manifiesto válido conserva todas las dimensiones,
  rechaza fuentes no autorizadas/fechas futuras/consultas automatizadas y
  produce digest estable; un manifiesto incompleto queda en estado explícito,
  nunca en una métrica falsa.

La etapa 3 queda preparada para revisión de A3 y release de A2, pero no se
declara acreditada ni poblada con resultados reales hasta que el operador
aporte artefactos manuales autorizados y sus hashes.
