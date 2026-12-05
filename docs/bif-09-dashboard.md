# BIF-09A — Embudo de inteligencia administrativo (solo sintético)

BIF-08A CI aprobado en bcd7d9a. BIF-09A pendiente de CI.
Menú Bakatá Intelligence → Embudo de inteligencia; capability manage_options.
Sin endpoints, formularios de carga, escrituras comerciales o acceso PHP a SQLite.
Muestra contadores de filtrado, cobertura parcial, shortlist, escenarios económicos,
motivos de bloqueo y fechas distintas de observación/publicación. Los precios y
resultados son hipotéticos; no confundir CPA equilibrio con objetivo publicitario.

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

Pruebas: tres Python de proyección/publicación, contrato Python/PHP negativo,
Compose config. Pendiente prueba navegador del menú y denegación real en QA,
integración operativa y programación autorizada. No habilita datos reales.
