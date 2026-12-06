# BIF-01 — Auditoría y contrato de integración del embudo

Fecha: 2026-12-04. Estado: propuesta de integración estática; NO-GO para captura real, timers, despliegue y efectos comerciales. No sustituye los gates INT/IC/ICO/MKT/BAA ni la aceptación BQI. Alcance: conectar motores existentes, no reimplementarlos.

Esta es la auditoría de diseño inicial, no un inventario actualizado de implementación. El estado as-built, la evidencia CI y las decisiones pendientes de autorización al 2026-12-05 se mantienen en [BIF MVP — readiness](bif-mvp-readiness.md). Las tablas y PR-status abajo son el registro histórico de esa revisión; no prueban operación real.

## Evidencia revisada

Lectura de `main` mediante GitHub al 2026-12-04: AGENTS.md,
docs/architecture.md, docs/roadmap.md, docs/market-intelligence.md,
docs/intelligence-json-migration.md, docs/intelligence-catalog-review.md,
docs/operational-publication.md, docs/commercial-center.md,
docs/marketing-review-workflow.md, docs/baa-progress.md, docs/bcc-progress.md,
scripts/market-weekly.ps1, compose.yaml y compose.profitability.yaml; código de
dropify_bridge, market_dropi, market_run, linked_review, jobs,
catalog_review_publish y profitability_publish bajo
services/intelligence/intelligence/. PR #96, #105, #116, #119, #120, #121,
#122, #127 confirmados fusionados. **Actualización 2026-12-05:** PR #151 y #156
se cerraron sin merge. El PR #166 recuperó selectivamente evidencia, código y
pruebas con manifiesto de procedencia, y fue fusionado como código; ver
[`docs/integration-status-2026-12-05.md`](integration-status-2026-12-05.md).
La aceptación comercial/operativa de BQI sigue bloqueada. La auditoría original
no verificó host, cuentas externas, ejecución actual, CI ni capacidad
disponible; esas frases son snapshots históricos.

## Matriz de reutilización

| Frontera | Productor/contrato existente | Consumidor BIF propuesto | Brecha / siguiente bloque |
|---|---|---|---|
| Captura | dropify_bridge.BridgeArchive, bakata-dropify-bridge-v1; páginas de hasta 20 filas, aprobación y SHA de consulta | BIF-02: recepción autorizada y manifiesto de páginas | Cobertura real desconocida; no API Dropi directa autorizada; no ampliar contrato ni eludir guards |
| Identidad | BridgeArchive (store,id,at), CommercialStore, equivalencias revisadas | BIF-03: índice de candidatos y referencias a observaciones | No unir por título/SKU solamente; variantes y moneda no confirmadas |
| Filtro | scoring.evaluate, stock observado de tipo simple, evidencia explícita | BIF-04: reglas deterministas con motivo | Definir políticas versionadas; desconocido no equivale a cero ni a apto |
| Mercado | market_run, market_store, market_matching, market_sources, market_dropi.load | BIF-05: productores acotados y lista dinámica | market_run.load_candidates lee archivo estático; load_costs acepta CSV; no habilitar fuentes nuevas sin revisión |
| Economía | scoring.UnitEconomics, linked_review.get_dossier, market_economics, campaign_economics, competitive_pricing | BIF-06: rentabilidad y límites | Costo de adquisición y envío revisados, fees/impuestos/reservas explícitos; base_price no es costo; diferencias de supuestos se bloquean |
| Portafolio | experiment_portfolio, demand_trends, experiment_learning, commercial_action, commercial_center | BIF-06/07: propuesta semanal limitada | Contratos de revisión y conflictos deben conservarse; comercial center admite hasta 20 productos |
| Orquestación | jobs.JobQueue, scheduler semanal PowerShell | BIF-07: ledger de coordinación separado | JobQueue solo fixture-snapshot y sin red: no relajar schema ni aislamiento; no programar aún |
| Publicación | catalog_review_publish, profitability_publish, commercial_center_delivery, ICO y MKT publishers | BIF-09: vista agregada minimizada y read-only | Catálogo publica una página, rentabilidad un vínculo; no fingir cobertura completa. Modos auto opt-in y gates de frescura |
| Experimentos | WooDraftImporter (interno), IC/ICO, marketing_review_store | BIF-10/11: planes y aprobación explícita | Sin publicación de productos ni campañas; ReviewStore no autentica humano; Meta live NO-GO |
| Aprendizaje | BAA WooTracker/Attribution/SyncJob; BCC agregados; marketing_metrics/reconciliation | BIF-12: resultados conciliados | COD no equivale a purchase, pedidos no equivalen a entregados cobrados, no PII ni pruebas mezcladas |

Referencias operativas: [mercado](market-intelligence.md), [catálogo](intelligence-catalog-review.md), [migración JSON](intelligence-json-migration.md), [centro comercial](commercial-center.md), [ICO](operational-publication.md), [MKT](marketing-review-workflow.md), [BAA](baa-progress.md), [BCC](bcc-progress.md).

## Diseño objetivo (propuesto; no implementado)

BridgeArchive -> índice BIF -> reglas -> market_store/CommercialStore -> economía/portafolio IC -> ledger BIF -> proyección administrativa -> plan de experimento -> revisión humana -> ICO/MKT/BAA -> aprendizaje.

- Python coordina; WordPress presenta vistas y conserva autenticación/CRUD WooCommerce HPOS. No SQL directo a pedidos, shell desde PHP, montaje de SQLite privadas en WP ni Docker socket.
- BIF almacena referencias a evidencias y decisiones, no reemplaza archivos de verdad. Usar objetos Python o transporte privado existente; JSON canónico interno permitido, sin descarga/subida manual en ruta BIF. Fallback legacy permanece hasta aceptación por panel.
- Propuesta de clave de candidato: (source, store_scope, external_id, variant_scope). Variante desconocida explícita; no promover a venta hasta resolver. ID estable no depende de título ni del timestamp. Observación: clave de candidato + instante UTC + digest; conflicto de mismo instante distinto digest requiere revisión. Mantener revisiones previas y fuente exacta.
- Cada ejecución: run_id, policy_version, source_scope, as_of UTC, input_manifest_digest, mode (synthetic/observed), stage, status, coverage, counters, evidence_refs, reason_codes. Estados de trabajo separados del ciclo comercial. No aceptar una referencia como identidad autenticada.
- Candidatos: discovered -> filtered -> shortlisted -> researched -> proposed -> approved_for_test -> testing -> evaluated -> scale_proposed. Alternativas blocked, rejected, watch; decisión versionada y reentrada por evidencia nueva. Aprobar y ejecutar son efectos separados. Sin transición automática desde proposed a approved_for_test. Gate independiente de riesgo, evidencia y autorización; score alto jamás lo anula.
- Estados de evidencia: missing, stale, conflict, partial, observed, synthetic; calidad y vigencia por campo; no imputar dinero o demanda. Guardar timestamps y política; conservar COP minor units exactos según contratos de cada motor, sin float monetario. Revalidar moneda y costo antes de convertir.
- Idempotencia por scope + stage + digest + policy; leases y fencing/CAS; reintentos acotados de lecturas inequívocas; estados ambiguos se concilian, no se repiten efectos. Presupuesto de solicitudes, tiempo, bytes, almacenamiento y concurrencia; kill switch y auditoría sin secretos. Límites operativos de proveedor requieren autorización independiente.
- Separar runner offline sin red, captura autorizada de mínimo privilegio, investigación pública con allowlist/robots y productor de vistas sin red. No usar credenciales de QA checkout ni cambiar QA Guard. Montar solo proyecciones minimizadas fuera del webroot, permisos y caducidad por contrato.
- Mantener la última proyección válida ante error; no refrescar su timestamp artificialmente. Mostrar cobertura parcial y distinguir fecha de observación/publicación. Nunca autorizar una acción por una vista.

## Bloqueos verificables y orden

1. BIF-02: comprobar mecanismo autorizado de captura, scope, ventana, presupuesto, paginación, límites del conector y recibos. El documento de mercado 2026-12-01 reportó 4 de 94 candidatos con ID Dropi y ausencia de capturas reales en esa fecha; no extrapolar al estado de hoy. Si no hay autorización/egress aprobado, solo fixtures. El contrato no incluye GTIN, marca, imagen, descripción, variantes completas ni moneda explícita; no inventarlos.
2. BIF-03: índice a partir del archivo autorizado; dedup, cobertura, reanudación, conflictos y normalización de identidad; sustituir entrada estática mediante adaptador de objetos validado, preservando compatibilidad legacy. No acoplar bases privadas a WP.
3. BIF-04/05: filtrado determinista y shortlist; investigar únicamente fuentes autorizadas con presupuesto. market_dropi limita a <=1 día; no usar stock/costos stale. MercadoLibre excluida de este piloto; bloqueos HTTP no se eluden. Comparables confirmados por reglas existentes, no por similitud de título.
4. BIF-06: costos revisados y shipping; usar linked_review/UnitEconomics. Definir score y confianza aparte, sin sustituir rubric existente sin auditoría. CPA máximo de equilibrio no es CPA objetivo. Si no hay costo, mostrar unknown y bloquear propuesta publicitaria. No convertir cero por ausencia en un costo confirmado.
5. BIF-07/08/09: ledger/orquestador separado, adaptadores y dashboard sin activar timer; no modificar JobQueue fixture-only. Agentes usan referencias y resultados deterministas, sin herramientas comerciales de escritura por defecto.
6. BIF-10..14: pruebas de borrador inerte, aceptación de integraciones,
   conciliación, presupuesto y piloto. #151 BQA-08 y #156 Mercado Pago son
   alcances independientes y se cerraron sin merge; parte de su material
   versionable se recuperó en #166. No habilitar tráfico público, compras ni
   gasto hasta superar los gates respectivos.

## Piloto y aceptación

Meta ilustrativa: 100 IDs únicos capturados, hasta 20 investigados, 3–5 candidatos si evidencia suficiente, publicidad 0 COP durante descubrimiento. No forzar cantidad mínima de ganadores. Objetivo de 1000+ al mes es futuro, sujeto a autorización y capacidad.

| Prueba requerida | Resultado exigido |
|---|---|
| Fixture multipágina, repetida y reiniciada | Identidades y observaciones estables; cero duplicados; cursor reanudable |
| Página incompleta, inconsistente o no autorizada | Cobertura parcial / bloqueo explícito, sin declarar censo completo |
| Stock desconocido, futuro, vencido o variante sin resolver | No elegible para promoción |
| Costo ausente o solo base_price | Margen/CPA desconocidos, no aprobación |
| Evidencia incompatible, GTIN distinto o referencias duplicadas | No unir/promover; conflicto trazable |
| Límites y fallo de proveedor | Detener/reconciliar, no bypass ni red fuera de allowlist |
| Publicación inválida, antigua o scope distinto | Vista previa válida preservada hasta caducar; no fallback obsoleto |
| Ruta offline end-to-end | Captura fixture -> filtros -> mercado fixture -> IC -> proyección, sin JSON manual ni credenciales |
| Separación de modos y roles | Datos sintéticos no contados como reales; admin autorizado, suscriptor denegado; ninguna escritura comercial |
| Piloto observado posterior | Aprobación, recibos, medición de cobertura/latencia/costo y repetición idempotente; sin campañas |

Responsabilidades propuestas: Ingeniería (adaptadores/ledger/tests), propietario comercial (costos, política y aprobación), Seguridad/Infra (captura, egress, permisos, presupuesto y despliegue), operador (revisión de evidencia). Todas las autorizaciones se deben registrar fuera de este documento.

BIF-01 queda como auditoría de diseño para revisión; no afirma integración ejecutada. Cierre: verificar fuentes de la matriz y aceptar arquitectura. BIF-02 comienza offline con las pruebas anteriores aplicables; ningún GO real se deriva de fusionar documentación.
