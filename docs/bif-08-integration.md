# BIF-08A — Handoff de revisión, solo fixtures

BIF-07B aprobado en 2d2b3ee (5 workflows). BIF-08A opera offline; el gate
versionado descrito abajo se valida en el head de PR #174.

El ledger expone completed_plan(run_id) únicamente para ejecuciones terminales,
verificando de nuevo plan, checkpoint y resultado. No devuelve las entradas
crudas de mercado o costos. bif_integration.review_bundle(ledger, run_id, now=...)
produce el esquema propio bakata-bif-integration-v2; no es un export de IC,
ICO, MKT ni BAA. No puede usarse como evidencia autenticada o autorización.

- IC: llama al motor existente commercial_action.classify con operaciones
  desconocidas, sin demanda, historial ni plan de campaña. Política fixture
  de gasto/pérdida cero. Exige hold; no convierte contadores vacíos en ventas
  observadas. Devuelve solo motivos de evidencia faltante.
- BBA: agent_pages entrega pares exactos FilterResult/página del plan congelado,
  omite páginas sin shortlist y mantiene el presupuesto global. `build_agent_inputs`
  llama al adaptador `bba_runtime.bif_adapter.build_run_input` si está instalado;
  no invoca Bedrock. El contrato `bakata-bba-run-v2` incluye por candidato
  `bakata-bif-screening-v1`: rúbrica `int06-v1`, cobertura cero, score nulo,
  componentes sin puntuar, faltantes y elegibilidad falsa. Tanto BIF como BBA
  validan el gate; BBA lo refleja en contexto y resumen determinista `v2`, y la
  versión `v1` de entrada permanece aceptada para otros fixtures. Snapshot mayor
  de 24 horas bloquea el handoff. IDs de corrida por página deterministas.
- ICO: bloqueado sin experimento aprobado. MKT: bloqueado sin campaña aprobada.
  BAA: bloqueado sin resultados observados y conciliados. No se crean registros
  operativos, métricas ni campañas sintéticas en archivos reales.
- BIF-09 puede consumir review_bundle como objeto minimizado, sin acceso PHP a
  SQLite ni JSON manual. La vista debe etiquetar modo sintético y antigüedad.

Las pruebas de contrato cubren terminal/replay, presupuesto BBA, frescura,
vacío, reapertura, adaptador ausente y el gate BIF→BBA v2 con mutaciones. La
aceptación del head actualizado se registra en PR #174. La conexión observada a
IC/ICO/MKT/BAA sigue pendiente; no habilitar scheduler, red, WooCommerce ni
producción.
La publicación actual usa `bakata-bif-view-v2`, con screening y procedencia de
investigación. El consumidor PHP conserva las dos formas exactas históricas de
`v1` (compacta y con procedencia) y acepta `v2` tanto con la procedencia agregada
como en la forma previa de screening. No admite campos adicionales; valida el
screening solo en `v2`. Este gate evita que una puntuación o elegibilidad
inventadas entren por BBA, pero no reconcilia texto de salida de agentes ni
constituye una recomendación comercial.
