# Intelligence — mapa de dependencias y decisiones de consolidación

Corte: 2026-12-07, main `128058ec66c129e1466fd2577ff1e6c33b246ad1`. Complementa la guía maestra propuesta en #273, sin modificar su candidato en validación. Inventario dirigido de bootstrap, rutas, consumidores, publicación y pruebas; no es un grafo exhaustivo de todos los imports de Python ni una verificación de mounts activos en producción. #271 se conserva como incremento de calidad del expediente. No se retiran rutas, tablas, archivos, endpoints ni permisos en esta entrega.

## Rutas y consumidores comprobados en código

| Ruta de WordPress | Componentes que deben preservarse | Decisión |
| --- | --- | --- |
| bakata-intelligence | AdminPanel, AdminCharts, PreviewSnapshot, DropifyDiagnostics; POST preview/clear; transient por usuario | Inicio comercial; laboratorio separado (#273), conservar fallback. |
| bakata-visible-catalog | VisibleCatalogPanel, AJAX bakata_visible_catalog_save, historial local, summary/observedOverview/observedLatest/observedSearch; FunnelPanel, ObservedMarketEvidence, ObservedResearchRequest y Control son consumidores | Catálogo observado, no reemplazar con snapshot archivado. |
| bakata-funnel | FunnelPanel, VisibleCatalogPanel, ObservedMarketEvidence, ObservedResearchRequest/Attempt, FunnelPublishedView | Expediente y colas; aislar el flujo sintético publicado, no borrar su lector. |
| bakata-catalog-review | CatalogReviewPanel/Snapshot/PublishedView, ProfitabilityPanel/Snapshot/PublishedView; POST catalog_review_load/clear y profitability_load/clear | Vista de captura archivada y expediente económico vinculado: mantener hasta integrar costos reales. ProfitabilityPanel no es ruta independiente. |
| bakata-market | MarketPanel/Snapshot/PublishedView; market_run/report/publish y scripts/market-weekly.ps1 | Mercado y comparables; conservar productor y límites. |
| bakata-alert-dashboard | AlertDashboardPanel/Snapshot/PublishedView; POST load/clear y alert_dashboard_publish | Alertas comerciales históricas; futura subvista de Mercado, no eliminar ledger. |
| bakata-commercial-center | CommercialCenterPanel/Snapshot/Ingest; POST load/clear; REST bakata/v1/commercial-center; commercial_center_delivery | Propuesta y decisión; distinta del presupuesto operativo. |
| bakata-operational-center | OperationalCenterPanel/Snapshot/PublishedView; POST load/clear; operational_publish | Operación, presupuesto y ciclo; integrar vista en Experimentos manteniendo autoridad de ledger. |
| bakata-marketing-center | MarketingCenterPanel/Snapshot/MarketingPublishedView, marketing_publish | Campañas y creatividades revisadas. |
| bakata-marketing-portfolio | MarketingPortfolioPanel/Snapshot/View, marketing_portfolio_publish | Selección de cartera; subvista futura de Experimentos. |
| bakata-analytics | Analytics AdminPanel/Runtime, consentimiento, Woo/HPOS, retención | Rendimiento; conservar guardas de privacidad y atribución. |
| bakata-dropi-connection | DropiCredentialPanel, admin_post_bakata_dropi_credential | Configuración técnica; mantener fuera de trabajo comercial principal. |

El bootstrap bakata-core.php carga y registra explícitamente estos componentes (ProfitabilityPanel registra acciones, no un submenu propio). AdminPanel::PAGES controla el CSS; AdminCharts::navigation conserva los slugs. El administrador principal también enlaza BCC y BBA cuando están disponibles. Preservar los guards de cada módulo; agrupar vistas no concede acceso adicional. No renombrar slugs ni POST en una migración visual.

## Ocho lectores de publicación y un transporte independiente

| Lector | Flag opt-in | Ruta fija | Límite de edad (segundos) |
| --- | --- | --- | ---: |
| CatalogReviewPublishedView | BAKATA_CATALOG_REVIEW_AUTO | /run/bakata-catalog-review-view/catalog-review.json | 900 |
| ProfitabilityPublishedView | BAKATA_PROFITABILITY_AUTO | /run/bakata-profitability-view/profitability.json | 900 |
| AlertDashboardPublishedView | BAKATA_ALERT_DASHBOARD_AUTO | /run/bakata-alert-dashboard-view/alert-dashboard.json | 900 |
| MarketPublishedView | BAKATA_MARKET_AUTO | /run/bakata-market-view/market.json | 691200 |
| OperationalPublishedView | BAKATA_OPERATIONAL_AUTO | /run/bakata-operational-view/operational.json | 900 |
| MarketingPublishedView | BAKATA_MARKETING_AUTO | /run/bakata-marketing-view/marketing.json | 900 |
| MarketingPortfolioView | BAKATA_MARKETING_PORTFOLIO_AUTO | /run/bakata-marketing-portfolio/portfolio.json | 900 |
| FunnelPublishedView | BAKATA_FUNNEL_AUTO | /run/bakata-funnel-view/funnel.json | 900 |

Las rutas/flags/MAX_AGE proceden de las clases PHP, no de una inspección de configuración activa. Los ocho rechazan symlinks en la ruta final; sus decodificadores, tamaños, contratos, timestamps y estados no deben presumirse idénticos. FunnelPublishedView consume una proyección BIF sintética (bif_view), no el expediente observado. Market tiene edad máxima de ocho días: una política de publicación no prueba vigencia de cada precio/stock comparable. Revisar frescura por evidencia, no imponer una única edad global.

CommercialCenterIngest es una vía distinta: firma HMAC, ventana de 300 segundos, REST autenticado, opción bakata_commercial_center_snapshot_v1; CommercialCenterPanel además contempla transient manual. No sustituir esto por montaje de archivos ni habilitar endpoint sin revisar el productor y su autenticación. Los modos automáticos de catálogo, rentabilidad, alertas y operaciones protegen sus acciones manuales de conflictos; no retirar esos gates. No leer secretos, habilitar flags ni cambiar permisos durante inventario.

## Dependencias de pruebas comprobadas

- scripts/test-admin-charts.php y qa/intelligence-admin.mjs: navegación, escape, permisos, uploads/clear, rutas y vistas móviles.
- scripts/test-visible-catalog-persistence-ci.php: identidad, historial, filtros y evidencia observada; #271 extiende la calidad de referencias.
- scripts/test-catalog-review.php, test-catalog-review-published-view.php, test-profitability-panel.php y test-profitability-published-view.php: captura archivada y vínculo de rentabilidad.
- scripts/test-alert-dashboard.php, test-alert-dashboard-published-view.php, test-market-panel.php: alertas y mercado.
- scripts/test-commercial-center.php y test-commercial-center-ingest.php: ingestión/decisiones; test-operational-center.php y test-operational-published-view.php: operación.
- scripts/test-marketing-center.php, test-marketing-portfolio.php, intelligence-publications-fixtures-ci.sh: proyecciones de marketing.
- scripts/test-bif-view.php y fixtures bif: publicación sintética. Mantener casos y evidencias de laboratorio.
- Full CI .github/workflows/ci.yml y dropify-visible-panel.yml; verificar alcance exacto y gates de AGENTS.md antes de integrar.

## Orden de consolidación

1. #273 agrupa la navegación y oculta por defecto el laboratorio; conservar todas las rutas.
2. Unificar el catálogo de rutas UI (AdminPanel::PAGES, navegación y home) en un registro interno comprobable; mismo conjunto de slugs, sin nueva ruta REST ni cambios de acceso. Hacer después de validar #273 para no crear conflicto.
3. Auditar las ocho implementaciones de lectura y sus tests: extraer solo primitiva común demostrada equivalente, conservar decodificación/contrato, flags, frescura y fail-closed por dominio. No migrar de almacenamiento ni sustituir transporte HMAC.
4. Conectar expediente observado al motor canónico de mercado y economía, usando contrato de procedencia y revisiones; el expediente archivado queda disponible hasta paridad y aceptación.
5. Integrar vistas de Experimentos y Rendimiento; conservar un ledger de presupuesto/decisión y separar medición de campañas de autoridad financiera.
6. Retirar cargas manuales o rutas legacy solo con inventario de consumidores completo, evidencia de datos históricos accesibles, reemplazo activo, pruebas de permisos, equivalencia, rollback y aprobación del retiro.

## Decisión de limpieza

Por ahora, **ningún panel es candidato confirmado a eliminación física**. Se han identificado consumidores y contratos activos en código para todos los grupos. El trabajo seguro es consolidación de presentación y primitivas compartidas, no borrar motores. Pendiente: grafo de imports/CLI/cron/mounts/workflows por módulo Python y auditoría de uso runtime; no afirmar que un módulo sin referencias estáticas esté muerto. Conservar seguridad del lector, recibos, watchdogs, recuperación, controles de gasto y pruebas. El objetivo de la limpieza es reducir duplicidades sin impedir el primer producto real.

Fuentes de código: wp-content/plugins/bakata-core/bakata-core.php, src/Intelligence bajo ese plugin, services/intelligence/intelligence y scripts indicados. Reconciliar con guía maestra y BIF as-built; documentos históricos no acreditan operación ni autorización. Sin ejecución comercial, consultas de proveedores ni cambios de producción.
