# BIF-08A — Handoff de revisión, solo fixtures

BIF-07B aprobado en 2d2b3ee (5 workflows). BIF-08A código offline; CI pendiente.

El ledger expone completed_plan(run_id) únicamente para ejecuciones terminales,
verificando de nuevo plan, checkpoint y resultado. No devuelve las entradas
crudas de mercado o costos. bif_integration.review_bundle(ledger, run_id, now=...)
produce el esquema propio bakata-bif-integration-v1; no es un export de IC,
ICO, MKT ni BAA. No puede usarse como evidencia autenticada o autorización.

- IC: llama al motor existente commercial_action.classify con operaciones
  desconocidas, sin demanda, historial ni plan de campaña. Política fixture
  de gasto/pérdida cero. Exige hold; no convierte contadores vacíos en ventas
  observadas. Devuelve solo motivos de evidencia faltante.
- BBA: agent_pages entrega pares exactos FilterResult/página del plan congelado,
  omite páginas sin shortlist y mantiene el presupuesto global. build_agent_inputs
  llama al adaptador existente bba_runtime.bif_adapter.build_run_input si está
  instalado; no invoca Bedrock. PR #158 ya fue integrado como código; la
  aceptación documentada en ese PR permanece limitada al alcance observado y
  no cambia este contrato. Snapshot mayor de
  24 horas bloquea el handoff BBA. IDs de corrida por página deterministas.
- ICO: bloqueado sin experimento aprobado. MKT: bloqueado sin campaña aprobada.
  BAA: bloqueado sin resultados observados y conciliados. No se crean registros
  operativos, métricas ni campañas sintéticas en archivos reales.
- BIF-09 puede consumir review_bundle como objeto minimizado, sin acceso PHP a
  SQLite ni JSON manual. La vista debe etiquetar modo sintético y antigüedad.

Cinco pruebas de contrato: terminal/replay, presupuesto BBA, frescura,
vacío, reapertura y adaptador ausente. CI pendiente. La conexión efectiva al
runtime BBA y los productores observados IC/ICO/MKT/BAA quedan para BIF-08B y
aceptación conjunta; no habilitar scheduler, red, WooCommerce ni producción.
