# BIF-13B — Cartera hipotética y concentración de riesgo

BIF-13A pasó cinco workflows en 72d8485. BIF-13B CI pendiente.
Reutiliza experiment_portfolio.Policy/candidate/report y bif_budget.view;
no crea un motor de ranking ni una base nueva. Candidatos de BIF-10A
recalculados desde terminal vigente, clasificación fixture explícita ligada
al digest del preview. No inventar score, proveedor ni categoría. Score
faltante bloquea; score de fixture jamás es score observado.

Presupuesto efectivo = mínimo entre saldo hipotético del ledger, política
de cartera y límites del preview. Bloquea nuevos lotes ante incidentes.
Límites acumulados por producto incluyen gasto/pérdida consumidos y reservados,
usando la identidad estable de BIF-12A. IC-06 aplica ranking determinista,
límite de cantidad, proveedor/categoría y pérdida por proveedor en el lote.
No afirma límites históricos por proveedor/categoría: no hay mapeo verificado.
No se crea reserva; BIF-13A sigue validando límites globales de modo atómico.
Los caps por producto y concentración son gates de propuesta, no constraints
persistidos en la reserva. Una selección no equivale a autorización o ejecución.
Debe revalidarse antes de cualquier decisión; no permitir paso directo a ads.

Cinco pruebas de integración: score desconocido, selección read-only,
límites de producto y proveedor, presupuesto/digest/replay, ausencia de
configuración. No workflows adicionales ni cambios AWS.
Pendiente BIF-14 piloto integral sintético; los productores observados,
mapeos, identidad y autorización real continúan bloqueados.
