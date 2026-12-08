# Intelligence — expediente único, primera integración

Corte: 2026-12-07. Incremento sobre #271 (calidad de referencias). No es un nuevo almacén, motor de decisiones ni workflow comercial.

## Identidad y estado

Catálogo en tabla/tarjetas, historial y embudo apuntan al mismo expediente observado por identidad local (SHA-256 de tienda e ID externo), no por SKU ni título. El historial enlaza explícitamente al expediente **actual**. La identidad no certifica variante global. El expediente lee la última observación y conserva su timestamp/digest exactos. No transfiere una solicitud o referencia de una observación anterior a una nueva.

El resumen de seis etapas muestra proveedor/triage, investigación, mercado/equivalencia, evaluación económica, decisión/experimento y rendimiento. Los estados de investigación provienen de los registros existentes, no de nuevas inferencias. Se reutiliza researchPresentation del embudo. El resumen y el detalle de solicitud usan el mismo contexto leído una vez (consulta de solicitud y, si existe, intento; no transacción atómica con la observación). Fallos de lectura dejan estado no disponible, no cero. Los formularios conservan sus revalidaciones y nonces; no se despacha búsqueda ni se aprueba una venta.

Calidad de referencias conserva las reglas #271: registros actuales por observación y digest, URL exacta, discrepancias, histórico separado; no equivalencia confirmada ni precio verificado. Cada etapa enlaza a la sección existente. No porcentaje de avance ni transición de estado automática.

## Brecha siguiente: costos revisados y procedencia

ProfitabilitySnapshot::matches exige la captura archivada exacta: tienda, ID externo, captured_at, SKU, título, tipo simple, stock y precios de ese snapshot. El catálogo observado no aporta por sí solo ese vínculo ni certifica moneda, variante, costo final o logística. Mantener economía como sin evaluación vinculada y resultados como sin resultados vinculados. No buscar una evaluación por similitud de nombre/SKU ni copiar márgenes desde snapshots sintéticos. Próximo contrato: evidencia de costo revisado ligada al digest de observación y variante confirmada, unidad monetaria explícita, procedencia/revisor, fecha de vigencia y revisión; reutilizar el motor económico y validar su salida. Diseñar handoff antes de integrar escrituras o migraciones.

## Gates

Pruebas de persistencia para intento finalizado/reservado/incierto/no enviado, estado desconocido, histórico y supersesión; regresión de navegador para identidad común entre tabla, historial y embudo y enlaces de etapas. Reconciliar con #271 y cambios de navegación (#273/#276) antes de merge y exigir Full CI exacto. No despliegue, consulta externa, ejecución de agentes, presupuesto ni publicación WooCommerce.
