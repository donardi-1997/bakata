# BIF-09A — Embudo de inteligencia administrativo (solo sintético)

BIF-08A y BIF-09A están integrados en `main`; la aceptación conjunta BIF/BBA
requiere ambos paquetes (`PYTHONPATH=services/bba:services/intelligence`).
Menú Bakatá Intelligence → Embudo de inteligencia; capability manage_options.
Sin endpoints, formularios de carga, escrituras comerciales o acceso PHP a SQLite.
Muestra contadores de filtrado, cobertura parcial, shortlist, escenarios económicos,
orden de investigación, stock y fecha observados, referencias SHA-256 del censo,
página, investigación de mercado y costos, motivos de selección/calidad/bloqueo,
y fechas distintas de observación/publicación. La prioridad es un orden operativo
por stock reportado, recencia e ID; no es ranking comercial ni puntuación de
demanda/margen. El score comercial permanece ausente para evidencia sintética.
Los precios y resultados son hipotéticos; no confundir CPA equilibrio con objetivo
publicitario. Los hashes identifican proyecciones locales, no autentican fuente ni revisor.

Productor explícito, ejecutado por operador local autorizado, no por WordPress:

    PYTHONPATH=services/intelligence python3 -m intelligence.bif_view --ledger /var/lib/bakata-funnel/private/runs.sqlite --run-id ID --directory /var/lib/bakata-funnel/view

Inicializar directorios privados y vista 2750 con grupo www-data revisado; el
productor debe ser propietario, el grupo solo lee. Nunca montar private ni
colocar ledger en view. El overlay compose.funnel.yaml añade únicamente montaje
read-only fuera del webroot y flag opt-in. No se ha instalado ni desplegado.
Publicación atómica con flock, fsync y límites; bloquea retroceso y cambio de
run en el mismo as_of. Caduca a 15 min y el snapshot a 24h; no rejuvenecer
as_of. No scheduler ni fallback de carga manual. Para rollback retirar overlay
en ventana aprobada y conservar ledger. Se asume filesystem/clock confiable,
no autentica datos ni revisores.

Pruebas: proyección/publicación Python, contrato Python/PHP con mutaciones
negativas y suite conjunta del adaptador BBA. Pendiente prueba navegador del menú
y denegación real en QA, integración operativa y programación autorizada. No
habilita datos reales.
