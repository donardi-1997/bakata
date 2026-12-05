# BIF-10A — Preparación inerte de experimentos (fixture)

BIF-09A pasó cinco workflows en 49e925e. BIF-10A se integró como código offline
mediante PR #157 (`55c594b`). El merge no habilita fuentes comerciales,
experimentos reales, publicación ni gasto.

prepare(ledger, run_id, assumptions, budget=SimulationBudget(...), now=...)
lee un terminal verificado, con costos fixture exactos del ledger privado y
snapshot <=24h. Hasta cinco simulaciones por corrida y 30 pedidos hipotéticos
por simulación. Identidad, digest del reporte, referencia fixture, pérdidas de
entrega fallida/devolución, volúmenes, CPA, costo fijo, límite de pérdida y mix
base/estrés son explícitos. Usa campaign_economics.report (IC-01). Retained
cost = precio - contribución BIF + ajuste negativo de reserva de devoluciones;
se retira esa reserva para no duplicarla con el resultado devuelto del modelo
IC-01. La pérdida por devolución y por entrega fallida debe representar su
resultado completo, no un porcentaje inferido. No se supone demanda real.

Agrega gasto directo y pérdida máxima hipotéticos, compara con límites
explícitos del lote, sin reservar dinero ni autorizar ejecución. No selecciona
ganadores ni asigna presupuesto automáticamente. Si faltan costos, precio o
supuestos, las métricas permanecen desconocidas. Un borrador descriptivo
solo existe si hay escenario unitario positivo: draft, hidden, stock cero,
precio activo null, precio sugerido separado. El esquema propio NO es el
bakata-approved-draft-plan-v1 ni es consumible por ApprovedDraftSandbox.
No crea productos WooCommerce ni anuncios, no ejecuta llamadas externas.
El hash de preview vincula contenido, no autentica revisor ni autoriza acciones.

Cinco pruebas: escenarios y redondeo, reserva, presupuesto, faltantes, scope,
frescura y gates. Pendiente BIF-10B: validación de borrador en CI aislado con
contrato de decisión existente, sin relajar ApprovedDraftSandbox. BIF-11
requiere autorización humana independiente y persistente; BIF-13 control real
de presupuesto. Nada de esto autoriza pruebas comerciales reales.
