# Clasificación comercial observada — revisión offline (fixtures)

El último bloque de la ruta de desarrollo determinista une el journal de
mercado, la política de escalamiento y los motores unitario/COD ya existentes.
`classify_fixture` toma el snapshot exacto, opcionalmente journal y batch
cerrado, cuota observada, revisión de costos y supuestos COD. Reutiliza los
validadores y recalcula resultados; no acepta scores, totales o flags de
aprobación suministrados como métricas. Todas las entradas presentes se validan
aunque otra condición baste para impedir una clasificación favorable.

| Categoría | Condición |
|---|---|
| Retenido (gate anterior) | La observación no es elegible para investigación; el triage existente de WordPress retiene stock desconocido/cero, fecha futura/caducada o precio desconocido. No se genera snapshot elegible. |
| scenario-blocked | Contribución unitaria no positiva o escenario base/stress bloqueado por supuestos, incluyendo límite de pérdida. No implica inviabilidad universal del producto. |
| requires-research | Mercado ausente, incompleto, con discrepancias, menos de dos fuentes con referencias probables o precio/disponibilidad sin declarar. |
| requires-economic-review | Referencias de ensayo suficientes para revisión, pero falta costo revisado completo o escenario COD. |
| priority-for-human-review | Referencias de ensayo suficientes para revisión, contribución positiva y ambos escenarios preparados dentro de los límites declarados. No autoriza experimento. |

La retención sigue en A0; este clasificador no inventa snapshots de productos
retenidos ni duplica la regla PHP. Snapshots inválidos, caducados, fuera de
vínculo o con supuestos incoherentes se rechazan, no se convierten en evidencia
faltante. En escenarios de prueba adversos se conserva el motivo incluso si
faltan datos de mercado; todas las razones independientes permanecen visibles.
El resultado conserva cinco campos de binding, digest de evaluación de mercado,
digest de revisión de costos y de supuestos, vigencias, contribución, techo
unitario y resultados base/stress del motor existente. No incluye títulos,
URLs ni supuestos completos. Los importes están en minor units COP.
No se compara ni ordena productos: score y ranking son null, y los flags
eligible_for_test, comercial, despacho, gasto y persistencia son false.

Los umbrales de mercado son los de deterministic-first-fixture-v1,
sin calibración comercial. La contribución y los límites de pérdida son
resultados de supuestos, no una verificación de demanda, equivalencia,
costos ni rentabilidad real. El caller debe consultar la observación y
revisión vigentes antes de usar cualquier resultado futuro. No se incorpora
a BBA, al ranking comercial, al expediente productivo ni al worker AgentCore.
La admisión operativa, custodia de claves, transporte autorizado, datos reales,
revisión de equivalencia, demanda y aceptación A0–A6 siguen pendientes.
El cierre de esta ruta no equivale a disponibilidad operativa.

Pruebas de journal desechable y motores reales: falta de evidencia, vacío,
datos desconocidos, falta de COD, prioridad de revisión sin autorización,
contribución negativa, límite de pérdida, binding y vigencia. No llamadas
externas, gastos, cambios de WooCommerce ni AWS.
