# Migración de flujos JSON manuales de inteligencia

Fecha: 2026-11-30. Inventario estático; no habilita publicación ni cambios operativos.

## Estado por interfaz

| Área | Interfaz actual | Reemplazo existente | Pendiente / gate |
|---|---|---|---|
| IC — vista previa general | `AdminPanel.php` acepta un snapshot JSON y lo guarda temporalmente por usuario. | Ninguno identificado para esa ruta genérica. | Identificar productores/ledger que generan el snapshot y definir publicación privada antes de retirar el formulario. |
| IC — catálogo | `CatalogReviewPanel.php` conserva carga manual como fallback y la rechaza con `BAKATA_CATALOG_REVIEW_AUTO=1`. | `catalog_review_publish.py` + `CatalogReviewPublishedView` (proyección local read-only, en `main`). | Falta programación revisada y elegir la página publicada; validar freshness/rollback antes de retirar el fallback. |
| IC — rentabilidad | `ProfitabilityPanel.php` conserva carga manual como fallback y la rechaza con `BAKATA_PROFITABILITY_AUTO=1`. | `profitability_publish.py` revalida con `linked_review` y publica `profitability.json`; `ProfitabilityPublishedView` + `compose.profitability.yaml` (2026-11-30). | Un vínculo por publicación; falta programación revisada y aprobación con identidad verificada. No retirar el fallback sin validación en entorno autorizado. |
| IC/ICO — radar de alertas | `AlertDashboardPanel.php` conserva carga manual como fallback y la rechaza con `BAKATA_ALERT_DASHBOARD_AUTO=1`. | `alert_dashboard_publish.py` publica la primera página del ledger; `AlertDashboardPublishedView` + `compose.alert-dashboard.yaml` (2026-11-30). El panel declara **cobertura parcial** cuando `next_after` no es nulo. | Falta publicar todas las páginas (o totales agregados) y programación revisada; hasta entonces los conteos son de la página. |
| ICO — centro operativo | `OperationalCenterPanel.php` conserva carga manual como fallback y rechaza esa ruta cuando `OperationalPublishedView` está habilitado. | Publicación privada automática en PR #104, con montaje de solo lectura. | Revisar base/despliegue localmente y retirar el fallback solo después de validar activación, freshness y rollback en ambiente autorizado. |
| IC — centro comercial | `CommercialCenterPanel.php` carga una vista JSON temporal. | `commercial_center.py` calcula una proyección validada, pero toma entrada estructurada por stdin; no hay publicación automática enlazada. | Identificar fuentes persistentes y revisores. No montar la base privada en WordPress. |
| MKT — centro de marketing | `MarketingCenterPanel.php` es de solo lectura y no tiene formulario de archivo. | `MarketingReviewStore` + `bakata-marketing-publish.timer` publican desde la última revisión aceptada; el panel lee una proyección privada de solo lectura. | El ReviewStore aún no tiene productor conectado ni interfaz de aprobación autenticada. `reviewer_ref` es una declaración, no identidad. Meta sigue fixture-only y MKT-07 live NO-GO. |

Las rutas anteriores se verificaron con búsqueda estática de `type="file"` y handlers `admin_post_*load` bajo `wp-content/plugins/bakata-core/src/Intelligence`. El hecho de conservar validación, nonce y expiración no autentica el origen ni elimina la operación manual.

## Secuencia de migración priorizada

1. **MKT:** diseñar una interfaz de revisión dentro del servicio confiable, separada de WordPress y de la base privada; autenticar al revisor con identidad ya aprobada, mostrar procedencia/hash/estado y requerir CAS/idempotencia antes de aceptar. No conectar `reviewer_ref` autodeclarado como autenticación.
2. **MKT:** integrar primero productores offline ya disponibles (MKT-06 fixture y atribución revisada) como objetos Python, con pruebas que recorran productor → revisión explícita → ReviewStore → publicación privada → contrato PHP de solo lectura. No añadir transporte Meta real ni datos de clientes.
3. **ICO/IC:** revisar PR #104 y el estado de sus publishers en ramas base actualizadas; elegir un centro con fuente persistida, construir publicación/read-only antes de retirar su fallback. Mantener el montaje privado fuera de WordPress.
4. **IC restante:** para catálogo, rentabilidad y alertas, instrumentar fuente de verdad y cobertura/paginación, luego almacenamiento/revisión, job idempotente, freshness/alerta y contrato de vista. Migrar uno por uno; no quitar el fallback de un panel antes de validar el reemplazo.
5. Actualizar esta matriz, pruebas y roadmap por cada migración; no afirmar eliminación global mientras quede una fila manual activa.

## Gates y límites

- No existe hoy una identidad de revisor autenticada por el ReviewStore ni un servicio local de aprobación con contrato acordado. No implementar un endpoint WordPress que monte `reviews.sqlite`, ni confiar en una referencia declarada como identidad.
- No existe autorización para Meta real ni para consultar Dropi/Dropify; fixtures offline son el único alcance seguro para esos productores.
- Ninguna migración aquí autoriza activar systemd, Compose overlays, credenciales, AWS, campañas ni cambios de producción.
- No se ejecutaron pruebas facturables ni hubo gastos AWS por este inventario.
