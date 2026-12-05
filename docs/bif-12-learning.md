# BIF-12A — Aprendizaje prospectivo sintético

BIF-11B.2 pasó cinco workflows en 20dcf26. BIF-12A: CI pendiente.

Reutiliza ExperimentLedger e experiment_learning.report (IC-05), no crea un
motor de métricas nuevo. Archivo dedicado fixture-bif-learning-*, no usar
archivo ICO real. Identidades fixture-bif-<sha256> separadas de BIF y Woo.
Máximo 32 experimentos por archivo, 30 pedidos simulados por experimento.

freeze: requiere revisión fixture vigente, digest exacto, cabeza y revision
esperadas (CAS), reconstruye campaña de la propuesta, congela línea base
prospectiva antes de inicio, una por evento de revisión. Bloquea revocación
concurrente mientras registra, no es transacción distribuida ni autorización.
Las referencias actor son fixture y no autenticadas. Reloj de ledger confiable.

reconcile: requiere baseline SHA, revision, evidencia fixture, resultados
terminales mutuamente exclusivos, madurez y costos explícitos. Reutiliza
controles del ledger de no duplicar, no retrofechar ni cambiar línea base.
Resultados sintéticos, no acepta batch Woo o afirmaciones de fuente observada.

learning: verifica alcance, head y fecha del archivo antes/después, incluye
todos los experimentos del producto, no trunca silenciosamente. Devuelve
contrato distinto bakata-bif-learning-v1, simulated_outcome/summary, métricas
observadas null. Descomposición de error de contribución por volumen, mix
logístico, costos, publicidad y fijos del motor existente. No hay resumen
hasta mínimo dos y todos conciliados. No actualiza scoring, política,
presupuesto ni autoriza experimentos. El fixture puede revelar errores de
modelo, no validar pronóstico ni inferir demanda real.

Cuatro pruebas de integración offline: madurez, conciliación, cohortes,
replay, evidencia inválida, scopes, revisión revocada o alterada.
No se activa scheduler, proveedor, Woo, AWS ni endpoints. Pendiente BIF-12B:
frontera de conciliación observada con ICO/BAA/MKT autorizados.
