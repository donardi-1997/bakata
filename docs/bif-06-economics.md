# BIF-06A — Escenarios económicos sintéticos

Estado: implementación offline, CI por verificar. BIF-05A aprobado (5 workflows,
commit 1a802c3). BIF-02B/03B/05B siguen pendientes.

`bif_economics.evaluate_page(filter_result, page, searches, costs=())` reconstruye
el resultado BIF-05A en memoria y enlaza costos FixtureCosts al ID, digest de
mercado y as_of exactos. No ingiere reportes externos ni usa base_price de Dropi.
Hasta 20 candidatos. Los seis campos de costo deben estar explícitos: adquisición,
envío, comisión fija, reserva de devoluciones, otros costos (incluidos impuestos
aplicables según el supuesto) y deducciones variables en bps. Cero explícito
es distinto de ausencia. Todo en COP minor units (100 por peso).

Usa scoring.UnitEconomics para contribución y margen; CPA de equilibrio es
contribución positiva, ROAS de equilibrio es precio/contribución. No son
objetivos publicitarios. Precio mínimo por redondeo exacto de la deducción
variable: max(1, ceil(costos_fijos * 10000 / (10000 - bps))). Deducción
debe ser menor a 100%; límites del motor se respetan. P25/mediana/P75 son
escenarios exploratorios, no comparables confirmados. Margen y ROAS se
representan como strings decimales a dos posiciones. Si falta un costo,
no hay margen, CPA ni precio mínimo. Sin mercado puede existir precio mínimo
hipotético, pero no escenarios. Si margen mediano no positivo se añade bloqueo.

El score total queda null, sin asignar valores por similitud ni por faltantes:
la rúbrica int06-v1 requiere evidencia de demanda, confiabilidad del proveedor,
logística, publicidad, diferenciación y riesgo de devolución. No se construye
una Observation comercial ficticia para satisfacer dicha rúbrica. Todos los
resultados siguen no elegibles para test; BIF-06B debe enlazar evidencias
revisadas, resolver moneda/costos y equivalencias, y reutilizar scoring.evaluate
y portafolio bajo autorización independiente. Sin gasto, red o cambios WooCommerce.
El digest de salida sirve para trazabilidad, no autentica al operador.

Siete tests de contrato (costos completos/faltantes, margen negativo, redondeo,
snapshot, límites, ausencia de mercado y precio fuera de contrato).
Ejecutar: PYTHONPATH=services/intelligence python3 -m unittest discover -s services/intelligence/tests -p 'test_bif*.py' -v

BIF-07 podrá coordinar estas etapas como objetos sin JSON manual, fijando un
snapshot y presupuesto global antes de la operación multipágina.
