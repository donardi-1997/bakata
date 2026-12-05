# BIF-05A — Investigación de mercado sintética

Estado: candidato offline; no habilita fuentes reales. Conserva BIF-02B/03B pendientes.
BIF-04A permanece compatible con el PR BBA #158.

`bif_market.research(filter_result, page, searches)` enlaza la página completa por
el digest de BIF-04A y verifica decisiones y referencias de evidencia. Consume
tuplas de objetos `FixtureSearch` / `FixtureListing` en memoria; no exige exportar
ni cargar JSON. Hasta 20 candidatos de la página y 10 anuncios por candidato.
Identidades de anuncios con prefijo fixture:, sin URLs ni acceso de red.

Reutiliza `market_matching.match` y `market_economics.quantiles`. Sin GTIN de
candidato ni revisión humana, no hay equivalencia confirmada. Los precios
exploratorios solo usan coincidencias probables, COP explícito, precio positivo
y disponibilidad explícitamente true. No son precios competitivos confirmados,
ni costo de adquisición, demanda, margen, CPA o recomendación comercial.
Missing, empty, blocked y error se conservan por separado. Cero llamadas a
proveedores, publicaciones o escrituras en el archivo comercial real.

Cada resultado enlaza digest de censo, página y fixture; el reporte incluye
digest de filtro y reporte. No es una firma de autenticidad. Cobertura global
no verificada; todas las observaciones son sintéticas. El límite es por página,
no un presupuesto global (BIF-07). BIF-05B requiere una revisión independiente
de fuentes, egress, presupuestos, recibos, y de integración con market_store /
CommercialStore en un espacio aislado. BIF-06 debe conservar costos desconocidos.

Validación: cinco tests de contrato en test_bif_market.py, incluidos resultados
probables/rechazados, precios desconocidos, fallos, digest, alcance y entradas
inválidas. Ejecutar desde raíz:

    PYTHONPATH=services/intelligence python3 -m unittest discover -s services/intelligence/tests -p 'test_bif*.py' -v

CI pendiente para el nuevo commit. No autorizar despliegue ni merge automático.
