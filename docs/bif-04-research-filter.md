# BIF-04A — Filtrado determinista para investigación

Estado: implementación offline, sintética, sin autorización comercial. BIF-02B/03B siguen pendientes. No reemplaza scoring.evaluate ni aprueba productos, campañas o ventas.

## Contrato

intelligence.bif_filter.screen(history, now=epoch_utc, policy=FilterPolicy(...), limit=100, offset=0) consume una página consistente del índice BIF-03A y devuelve FilterResult inmutable. Cada decisión incluye ID, estado, reason codes, flags de evidencia y referencias SHA-256 del censo y página. El resultado lleva digest de la política normalizada y de los candidatos evaluados. Es una salida en memoria para BIF-05/07; persistencia de decisiones queda para el orquestador. No hay manipulación manual de JSON.

Política bif-filter-v1 (valores iniciales propuestos, no calibrados): mínimo stock reportado 5, máximo 20 seleccionados por invocación. Se puede reducir ese máximo. Categorías de exclusión y revisión requieren listas explícitas versionadas; por defecto vacías, no implican ausencia de riesgo. Comparación exacta de categoría tras NFKC, casefold y normalización de espacios; no taxonomía legal, ni detección de sinónimos, ni clasificación por título. Etiquetas inválidas bloquean la evaluación en vez de normalizar silenciosamente datos corruptos. Política contradictoria o duplicada se rechaza.

## Orden de decisión

1. blocked: evidencia vencida, futura, no presente en el último censo, no observada o flag desconocido.
2. excluded: coincidencia con exclusión explícita de política.
3. review: variante sin resolver, inventario desconocido, categoría faltante o categoría con revisión requerida.
4. watch: stock reportado inferior al mínimo o presupuesto de investigación agotado.
5. shortlisted: candidato que cumple filtros preliminares y entra en el presupuesto. Orden operativo por stock descendente, fecha de observación descendente e ID numérico ascendente; no scoring comercial.

Costo, moneda y precio base desconocidos conservan sus flags. No impiden investigación exploratoria, pero jamás permiten aprobar venta o gasto publicitario. Los precios reportados no son costos de adquisición. No se infieren demanda, logística, seguridad, restricciones de Meta o cumplimiento regulatorio: requieren evidencia independiente en BIF-05/06 y revisión del propietario. No se obliga a llenar el cupo.

## Alcance y pruebas

Una invocación filtra como máximo 100 candidatos de una página; cobertura_verified siempre false. No sumar varias páginas como si compartieran snapshot o cupo global. BIF-07 deberá fijar snapshot y aplicar presupuesto global antes de operación masiva. Sin llamadas a proveedor, LLM, AWS, publicación o cambios WooCommerce.

Siete tests: calidad/stock, categorías y precedencia, presupuesto y orden, evidencia futura/desconocida, políticas inválidas, página vacía y alcance, duplicados. Ejecutar desde raíz:

    PYTHONPATH=services/intelligence python3 -m unittest discover -s services/intelligence/tests -p 'test_bif*.py' -v

BIF-02A/03A y corrección CI previas: cinco workflows aprobados en cb2836f. BIF-04A tests versionados; verificar nuevo SHA. BIF-05A podrá consumir shortlist y referencias sin archivos manuales, con adaptadores de mercado sintéticos inicialmente.
