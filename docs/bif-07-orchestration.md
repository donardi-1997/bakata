# BIF-07A — Coordinación offline de un snapshot local

Estado: candidato sintético, CI pendiente. BIF-06A aprobado en 8779af3 (5 workflows).
No habilita BIF-02B/03B/05B/06B ni sustituye el ledger BIF-07B.

1. ingest_fixture verifica e importa el censo cerrado en LocalHistory (BIF-02/03).
2. bif_orchestrator.plan(history, now=..., policy=..., page_size=100, max_pages=10)
   lee hasta 1.000 candidatos en una sola transacción SQLite, fija as_of, cabecera
   de historia, páginas inmutables y digest. Lee una fila extra para detectar
   truncamiento; no certifica cobertura de proveedor. Suelta la transacción antes
   de investigar. Cambios posteriores no alteran el snapshot en memoria.
3. Aplica BIF-04A por página y top-K global sobre la unión escaneada. El presupuesto
   es el shortlist_limit de FilterPolicy (máximo 20 en toda la ejecución).
   Los no seleccionados pasan a watch, sin aumentar el presupuesto entre páginas.
   Orden operativo stock/fecha/ID, no scoring comercial. Si hay truncamiento,
   la selección no representa todo el índice.
4. research_plan(plan, searches) produce reportes BIF-05A por página; sus digests
   enlazan FixtureCosts explícitos. execute(plan, searches, costs) verifica
   asignación, alcance y digests; ejecuta BIF-06A y devuelve un reporte determinista
   ordenado globalmente con referencias por página, motivos y contadores.
   No JSON manual, callbacks externos, red, publicación, efectos comerciales ni AWS.

La API anterior candidates/screen conserva su contrato de página y transacción.
El plan es un objeto interno, no un token de autorización ni un archivo importable.
El replay es histórico (mismo as_of), no certifica frescura al día de hoy.
Faltantes se conservan: sin equivalencia confirmada, score o elegibilidad real.
Las pruebas recorren un censo validado -> índice -> plan -> mercado -> economía,
presupuesto multipágina, truncamiento, replay, historial nuevo y fallos.
Ejecutar PYTHONPATH=services/intelligence python3 -m unittest discover -s services/intelligence/tests -p 'test_bif*.py' -v

Pendiente BIF-07B: persistir ledger de coordinación con idempotencia, leases/CAS,
reanudación y reconciliación de fallos; no activar timers ni tocar JobQueue.
