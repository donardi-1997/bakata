# BIF-209 — Coordinación recurrente del censo (fixture only)

`research_local_autocensus` enlaza los componentes ya existentes:
programador one-shot, registro global de censos, trabajador sintético de
ventanas, recibos, verificación de evidencia e historial. Un tick elegible
reclama un censo, recorre 1–2 y 3–3, importa 23 productos de fixture en la
historia y libera el censo después del commit. Siguiente slot en la cadencia
autorizada. No hay exportación/importación JSON manual.

Ejemplo **exclusivamente sintético**, raíz absoluta privada y nueva (0700):
```sh
now=$(date +%s)
PYTHONPATH=services/intelligence python3 -m intelligence.research_local_autocensus --root /privado/fixture init --name fixture-refresh --first-due "$now" --interval 21600 --runs 2 --until "$((now+43200))"
PYTHONPATH=services/intelligence python3 -m intelligence.research_local_autocensus --root /privado/fixture tick
PYTHONPATH=services/intelligence python3 -m intelligence.research_local_autocensus --root /privado/fixture status
```

Solo el trabajador fijo sintético, store 7, tres páginas por censo, máximo
dos por ventana, espera de 10s entre páginas/ventanas. No adapta los límites
al catálogo comercial ni instala cron/systemd. La autorización de fixture
deriva del schedule acotado; no otorga permisos reales. La captura dispone de
100s lógicos y reserva 120s de importación; no hay garantía de preemption
total, watchdog externo pendiente. Ante claim de censo/importación incierto
bloquea siguientes ticks incluso tras reinicio; no reenvía páginas ni repara
ledgers. El lock local es cooperativo, no una frontera frente al dueño/root;
no mezclar escritores. Si falla después de importar y antes de release,
revisión explícita; no liberar automáticamente. Raíz privada con dos
subdirectorios y sin copia de evidencia. El schedule recibe el censo ligado
al registro y exige terminal observado. Estado de progreso disponible en
status; no certificar cobertura global. No habilita BBA observada, APIs,
credenciales, producción, QA ni proveedor.

Falta para live: autorización de cuenta/proveedor, transporte y runner
aislados, semántica remota, presupuesto de llamadas y política de recurrencia
aprobada. No modificar gates de staging ni usar plugin original.
