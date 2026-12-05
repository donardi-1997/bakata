# BIF-12B — Frontera de conciliación ICO/MKT, sin atribución observada

BIF-12A pasó cinco workflows en a554f2d. BIF-12B CI pendiente.
Proyección read-only sobre ExperimentLedger + marketing_reconciliation.report
+ experiment_learning.review. Archivo fixture-bif-reconciliation-* exclusivo;
no abrir archivo observado con este adaptador. No se une automáticamente
al archivo de aprendizaje BIF-12A (contratos de atribución diferentes).
Se revalida cabeza esperada, cohorte madura, manifest/metrics/sales/attribution
SHA, evidencia revisada, moneda COP, ventana UTC y suma de resultados
terminales. El neto del motor de aprendizaje debe ser exactamente igual
al neto conciliado por MKT. Head/fecha antes y después deben coincidir.

Expone agregados sintéticos sin referencias de órdenes, SKU ni recibos
individuales. Distingue paid, organic, ambiguous y unattributed. CPA
paid placed y paid retained usan todo gasto publicitario del experimento
y denominadores explícitos; denominador cero => null, no gasto perdido.
Ratio paid retained revenue/spend descriptivo, no prueba causal.
No usa conversiones declaradas por Meta/GA4 como cobros. BAA no verificada,
métricas observadas null, no cambia score/política ni muta ledger/Woo.
Los actores y fuentes siguen sin autenticación independiente.

Cuatro pruebas con el fixture existente de conciliación: tres resultados
terminales, cobertura incompleta/conflictos, cero pedidos con gasto,
archivo fuera de alcance. No workflows adicionales. Pendiente aceptar
productor observado autorizado, identidad de revisión y BAA/ICO/MKT
en ambiente real, y vínculo de manifest prospectivo con baseline BIF.
No se activan campañas, red, scheduler, AWS ni despliegue.
