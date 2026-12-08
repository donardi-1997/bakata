# Bakatá Intelligence — consolidación y MVP comercial

Fecha: 2026-12-07 (Colombia). Base auditada: `eb1b383d0a0244733ec794ae16cb605331478f8e`.
Esta guía ordena INT, BIF, BBA, IC, ICO, MKT, BAA y BCC existentes; no reemplaza sus contratos, guardas ni autorizaciones. Objetivo: **un producto observado real recorre todo el ciclo, desde descubrimiento hasta evaluación financiera y una prueba comercial autorizada**, antes de aumentar volumen. Usar PR pequeños, Full CI del SHA exacto y aceptación operativa separada; merge no es despliegue ni autorización.

## Situación de partida

Inventario estático: 39 archivos PHP Intelligence (12 paneles), 169 módulos Python (62 research_*, 17 bif_*), 142 archivos de pruebas Python. Tamaño no equivale a madurez. #269 integrado separa Control/Intelligence; #271 es candidato independiente de calidad de referencias, no duplicarlo.
Lectura AWS 2026-12-07 21:35:55Z: 80 identidades locales, 90 observaciones, última 13:34:51.972Z; checkout productivo reportado ee6bccce, anterior a main. BBA QA: últimas 10 ejecuciones exitosas, cuatro alarmas OK, schedule diario deshabilitado. Identidad y watchdog del lector creados, no prueba de nueva activación autorizada. Rehearsal comercial anterior: 29 por investigar, 51 retenidos, 40 vencidos y 23 sin stock (motivos solapados). Son snapshots históricos, no cobertura certificada ni cifras actuales garantizadas.

## Autoridades y fronteras

| Objeto | Sistema existente / autoridad propuesta | Regla |
| --- | --- | --- |
| Observaciones visibles | MariaDB VisibleCatalogPanel; recibos de captura aislada Dropify/BridgeArchive/LocalHistory para su procedencia | No fusionar almacenes a ciegas ni interpretar precio mostrado como costo. |
| Identidad | Índice BIF / enlaces explícitos CommercialStore | source/store/external_id/variant_scope; variante desconocida no implica equivalencia. Preservar ID histórico. |
| Referencias y solicitudes manuales | ObservedMarketEvidence, ObservedResearchRequest, ObservedResearchAttempt | Identidad + timestamp + digest; no aprobación implícita. |
| Mercado y equivalencia | market_store, market_matching, CommercialStore, linked_review | Reusar revisión explícita; no otro motor PHP. |
| Economía y decisión | scoring.UnitEconomics, campaign_economics, competitive_pricing, commercial_action | Insumos revisados; score nulo con faltantes. |
| Ejecuciones BIF | FunnelLedger, bif_orchestrator | Fixture actual; productor y contrato observados requieren aceptación. |
| Presupuesto/experimento | ExperimentLedger, experiment_budget, experiment_portfolio | Un saldo autoritativo; reserva/liquidación y aprobación separadas. |
| Pedidos/recaudos | WooCommerce CRUD/HPOS y conciliación de pagos/logística | No SQL directo a pedidos; COD generado no equivale a cobrado. |
| Medición | MKT/BAA consentida y conciliada | Minimizar datos personales; atribución no es causalidad. |
| IA | BBA, reportes/checkpoints S3/DynamoDB | QA sintético-only; no activar por aceptar un esquema. |
| Presentación | WordPress Intelligence | Expediente único lógico; referencias a registros existentes. |
| Supervisión | Control | Salud, FinOps, KPIs agregados futuros por contrato versionado de Intelligence. Sin lógica comercial duplicada. |

Autoridades propuestas, no migración ejecutada. No otro almacén, scoring, ledger, servicio o conector sin brecha demostrada. Handoff observado requiere procedencia, identidad, digest verificado de bytes, vigencia, continuidad/cobertura explícitas y autorización; SHA declarado no autentica. No montar SQLite privado en WordPress público. Política de triage observada (stock positivo) y sintética (mínimo cinco por defecto) tienen alcances distintos: versionar y probar paridad donde corresponda, no cambiar umbrales en consolidación.

## Entregas verticales

| Orden | Reutiliza | Salida verificable |
| --- | --- | --- |
| 1. Consolidación P0 | BIUX, BIF-01, INT-07, #269 | Mapa de rutas/datos, inicio orientado a tareas, laboratorio separado; inventario de dependencias antes de retirar rutas. |
| 2. Catálogo operativo P0 | INT-15/18, lector aislado, BIF-02/03 | Captura real autorizada con recibo íntegro, identidad y actualización dirigida; replay idempotente. |
| 3. Investigación P0 | BIF-04/05, market_run/matching, #271, BBA | Expediente real con comparables, equivalencia revisada y señales de demanda con procedencia. |
| 4. Economía P0 | BIF-06, INT-06, IC-01/03 | Costos adquisición/envío/comisiones/impuestos aplicables, pérdidas logísticas, CPA y escenario base/estrés. |
| 5. Primer experimento P0 | BIF-10/11/13, ICO, ApprovedDraftSandbox, MKT | Propuesta, aprobación auténtica, borrador Woo, campaña medible, reserva y stop-loss. |
| 6. Aprendizaje P1 | BIF-12, ICO, IC-05, BAA/MKT | Cohorte madura conciliada: pedidos, entregas, recaudos, devoluciones, gasto y contribución; detener/mejorar/escalar. |
| 7. Automatización P2 | BBA, scheduler, ledger | Invocación por etapa, reutilización por digest/política, presupuesto, proyección ejecutiva. |

Gates: catálogo exige identidad/red/watchdog/stop/recuperación y autorización exacta del run; recurrente solo tras aceptación. Mercado requiere términos y alcance de fuentes. BBA observado exige productor, contrato, permisos y piloto acotado aprobados. Economía usa COP minor units explícitos, sin score artificial. Experimento exige readiness de tienda/pagos/logística/privacidad y autorización independiente de publicación/gasto. Aprendizaje congela baseline prospectiva. Automatización mide costo/calidad y conserva recuperación. No relajar controles para cumplir una fecha.

## Interfaz y retiro de duplicidades

Resumen, Catálogo, Embudo, Mercado, Rentabilidad, Experimentos, Rendimiento; configuración y laboratorio aparte. Agrupar las rutas existentes de revisión, alertas, centros comercial/operativo, marketing/portafolio; primera iteración preserva slugs, permisos y POST. El expediente existente (bakata-funnel con bk_research) será el eje de proveedor/variante, observaciones, comparables, costos, decisiones, experimentos y resultados. No afirmar que todas las integraciones existen.

| Candidato | Acción | Condición de retiro |
| --- | --- | --- |
| Cargas manuales JSON | Conservar fallback/laboratorio | Productor privado versionado, readback, rollback y compatibilidad. |
| Paneles solapados | Agrupar primero | Inventario de slugs, permisos, consumidores, pruebas y enlaces; preservar historial. |
| Reglas PHP/Python | Compartir políticas/contratos | Paridad y diferencias de alcance documentadas. |
| research_* y scripts | Conservar seguridad/recuperación | Revisar uso real, dependencias, lifecycle y pruebas de reemplazo. |
| Control | Mantener inventario/links | Consumir indicadores agregados de Intelligence con schema, timestamp, scope y frescura. |

Antes de eliminar, registrar referencias estáticas/dinámicas (CLI, hooks, workflows, manuales, infraestructura), datos y consumidores, equivalencia y reversión. No borrar ramas/evidencia. No presentar fixtures como operaciones.

## Indicadores mínimos

Catálogo: identidades locales/vigentes y cobertura desconocida si no certificada. Investigación: pendientes, intentos, evidencia revisada, tiempo/costo por candidato; completado no implica equivalente. Economía: contribución pre/post publicidad, CPA por pedido generado y CAC por venta retenida, pérdida, moneda/costos completos. Experimentos: presupuesto autorizado/reservado/liquidado, pérdida, madurez. Rendimiento: pedidos generados/entregados/cobrados/rechazados/devueltos, ingresos realizados, ROAS realizado y contribución; denominadores explícitos. Agentes: tokens/latencia/costo conciliado; filtros y cálculos deterministas, no invocar doce roles por SKU sin demostrar valor. Cero distinto de desconocido.

## Referencias

- [BIF as-built](bif-mvp-readiness.md), [integración BIF](bif-01-integration-audit.md), [ledger](bif-07b-ledger.md).
- [CommercialStore](intelligence-storage.md), [BridgeArchive](intelligence-dropify-catalog-bridge.md), [mercado](market-intelligence.md), [centro comercial](commercial-center.md).
- [BBA](bba-architecture.md), [contrato observado offline](bba-observed-contract-offline-2026-12-06.md), [watchdog](intelligence-reader-watchdog-deployment.md).
- [Economía](bif-06-economics.md), [experimentos](bif-10-experiments.md), [aprendizaje](bif-12-learning.md), [presupuesto](bif-13-budget.md), [marketing](marketing-intelligence-roadmap.md), [BAA](baa-progress.md).
- [UI](intelligence-admin-visuals.md), [readiness lector](intelligence-research-production-readiness.md), [roadmap](roadmap.md).

Los cortes históricos no son permisos vigentes. Esta guía no sustituye AGENTS.md ni el Full CI requerido, no activa recursos, consulta fuentes ni modifica producción.
