# BIF-03A — Índice sintético de candidatos

Estado: implementación offline; no habilita captura real ni venta.

BIF-03A reutiliza LocalHistory (INT-18) como almacenamiento persistente dedicado al piloto. No crea un segundo historial ni altera el archivo de recibos. intelligence.bif_catalog.ingest_fixture(history, census, now=epoch_utc) prepara el lote BIF-02A, exige el límite de 100 filas y vuelve a verificar el digest al importar mediante LocalHistory.import_census. Si cambia la evidencia, no escribe. La transacción existente conserva identidad, observaciones, cambios de precios/stock y replay idempotente. La misma identidad de censo con evidencia distinta falla; no se permite retroceso cronológico.

candidates(history, now=epoch_utc, limit=100, offset=0) devuelve una tupla de objetos Candidate inmutables, ordenada por ID numérico y paginada. Lee un snapshot SQLite consistente; enlaza cada producto con el evento original y el digest de su censo. Identidad estable synthetic:dropify:7:<external_id>, no SKU, título ni categoría. Los datos de fixture no se mezclan con un futuro archivo observado. Usar una base LocalHistory nueva y exclusiva para BIF, no la del benchmark. El modelo cubre identidad de producto padre únicamente; variantes sin resolver se marcan. No constituye una API autenticada ni un ledger resistente a un administrador privilegiado.

Los precios base/sugerido conservan las cadenas originales sin inferir moneda ni costo de adquisición. No hay conversión monetaria. Stock ausente no es cero. Marcas explícitas: stale-observation (>24h), future-observation, not-in-latest-round, not-observed, variant-unresolved, stock-unknown, stock-reported-zero, base-price-unknown, category-missing, currency-unverified, acquisition-cost-unknown. La ausencia de un lote parcial no equivale a retirada; incluso un terminal no prueba cobertura ni permite borrar un producto. Ningún candidato autoriza comercio.

Pruebas añadidas (8): identidad y reapertura, cambios de precio/stock y equivalencia decimal, ausencia parcial y terminal, desconocidos/antigüedad, digest y conflicto, límite y paginación, incoherencia del evento. Ejecutar desde raíz:
    
    PYTHONPATH=services/intelligence python3 -m unittest discover -s services/intelligence/tests -p 'test_bif*.py' -v

Pruebas versionadas, resultado de ejecución aún no confirmado. BIF-03B pendiente: identidad de tienda/variante observada y adaptación de captura real autorizada. BIF-04 puede usar Candidate para reglas deterministas offline. No hay cambios de WooCommerce, AWS, proveedor, timer ni publicación.
