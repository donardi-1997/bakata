# BIF-13A — Presupuesto hipotético acumulado y riesgos

BIF-12B pasó los cinco workflows en e7d32d6. BIF-13A CI pendiente.
Reutiliza ExperimentLedger + experiment_budget.replay_budget en el archivo
privado fixture-bif-learning-*; no abrir archivo comercial. No crea otro
ledger ni modifica reglas del motor existente.

configure define presupuesto hipotético directo y pérdida máxima como
primer evento inmutable. reserve exige revisión vigente y revision exacta;
registro de baseline y reserva son un solo append CAS, con ambos límites
aplicados dentro de la transacción. settle conserva resultados completos
aun si exceden reserva o límite, libera remanente y registra gasto/pérdida.
No reponer capital con beneficios. Pendientes no expiran automáticamente.
Incidentes congelan nuevas reservas, no bloquean conciliación.

view es minimizado, con saldos hipotéticos, desglose por producto,
reservas y breaches. No presenta liquidez real, gasto real ni autorización.
No aplica todavía límites independientes por producto/proveedor/categoría:
desglose informativo solamente. BIF-12A conserva archivo no presupuestado
para revisión offline; reserve exige presupuesto, no es un gate de ejecución.
No se mezclan ventas observadas ni se activan campañas, AWS o scheduler.

Seis pruebas: configuración, exactitud/concurrencia, cap de pérdida,
conciliación no revolving, sobrecostos y retención de pendientes.
Pendiente BIF-13B límites por producto y cartera, y control externo
real antes de ejecución. BIF-14 piloto integral sintético.
