# BIF-06B — preparación económica ligada a observación local

Incremento offline de Intelligence. Reutiliza observed_market.validate para validar el snapshot de solicitud local, identidad compatible con PHP, digest de bytes, vigencia de 24 horas, stock positivo y alcance sin autorización. Reutiliza scoring.UnitEconomics y economics_contract.COST_FIELDS; no cambia BIF-06A sintético ni sus guardas.

## Contrato

prepare(snapshot, review, now=epoch) exige schema bakata-observed-cost-review-v1, identidad, observed_at y observation_digest iguales al snapshot, currency COP (100 minor units por peso), variant_ref, variant_evidence_ref, reviewer_ref y review_ref explícitos. reviewed_at no anterior a la observación ni futuro, valid_until exclusivo y máximo 24 horas después de revisión. Todos los siete inputs son explícitos: sale_price_minor y los seis COST_FIELDS. Cada input contiene value y evidence_ref; null requiere evidencia null, cero explícito requiere referencia. Bps 0..10000; dinero acotado por el motor existente. No se usa precio mostrado ni sugerido del proveedor como costo o venta aprobada.

Salida: preparación de escenario unitario, contribución, margen y techo unitario prepublicidad positivo (no CAC esperado de campañas contraentrega). Si falta cualquier input no hay métricas. Si contribución no positiva, no hay techo positivo. Score null, elegibilidad y autorizaciones falsas. La referencia y digest de revisión son trazabilidad, no firma ni identidad autenticada; no prueban autenticidad de costos, variante, equivalencia, demanda, último snapshot ni pronóstico. El llamador futuro debe obtener el snapshot del propietario, verificar revisión, autenticación, evidencia de moneda/variante y vigencia antes de publicar; no aceptar un JSON del usuario como hecho confirmado.

## Gates siguientes

No se implementa todavía registro persistente de revisión, revocación, publicación a WordPress, deduplicación de revisiones ni integración con experimentos. El expediente permanece sin evaluación vinculada hasta verificar el productor y consumir un contrato privado. Para resultados por pedido generado (fallidos y devoluciones, CPA, pérdida y stress), utilizar campaign_economics con supuestos separados; no reinterpretar contribución unitaria como utilidad esperada. El flujo no ejecuta red, Bedrock, WooCommerce, pagos ni gasto. Pruebas en test_observed_market.py: uso de motor, costos faltantes/ceros, negativo, deducción 100%, referencias inválidas, timestamp, identidad, digest, supersesión y expiración. Full CI exacto requerido antes de integrar.
