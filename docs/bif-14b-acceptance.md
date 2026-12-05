# BIF-14B — Consolidación de aceptación y frontera BBA

## Evidencia a 2026-12-05
BIF-14A 520c7a7bc6677c455c89e032b99bb8191c816d42: cinco workflows success.
Foundation 47526607970; history 47526607945; retention 47526607958;
browser QA 47526607906; Dropify 47526607885.
Prueba integral BIF-14A completada en Foundation: 100 IDs sintéticos,
20 investigaciones fixture, cinco propuestas, tres productos, cuatro
reservas, tres conciliaciones, incidente presupuestario y reapertura.
La prueba WP-CLI/ICO-MKT permanece separada. No cobertura real.

BIF #157 se fusionó a `main` el 2026-12-05 16:00:17 UTC
(merge `55c594b04dd49c9a6f3fbc82726e89760517bc65`). BBA #158 se fusionó a
`main` el 2026-12-05 16:56:03 UTC
(merge `f559c6a696da7db1bdd421abd0ef2ef5b6fb9009`). Los historiales de GitHub
confirman ambos estados `MERGED`; la evidencia histórica del runtime Bedrock y
QA sigue limitada a los artefactos BBA citados, no equivale a fuente comercial
autorizada ni activa la programación recurrente.

Foundation checks #47563689640 terminó `success` para `main`
`f74608fb621e8c32e558737b72931b4bd387b79a`. La rama de revisión se actualizó
por fast-forward a ese head, cuyos cambios no tocaron estos archivos. Después
de extender la vista con referencias verificables, el proyecto aislado
`bif-oc5-panel-20261205` ejecutó los 106 tests
`test_bif*.py`, incluido `test_installed_bba_adapter_if_available`: `OK`, sin
skips, con `services/bba` montado de solo lectura. La proyección Python→PHP
también pasó `scripts/test-bif-view.php` (`BIF projection contract OK`) sobre un
fixture sintético; PHP lint pasó en ambos archivos del panel. `compose.yaml` +
`compose.funnel.yaml` validó con variables efímeras sintéticas (sin archivo `.env`).
Esto verifica el contrato offline, no invoca Bedrock ni consulta fuentes; el
Foundation citado corresponde al head de base, antes de este cambio.

## Contrato BIF/BBA
En `main`, BIF verifica salida exacta de `services/bba/bba_runtime/bif_adapter.py`:
del adaptador: esquema, run, filtro, política default cero gasto/pérdida,
orden e identidad de shortlist, referencias, título/stock/flags, score
null y dominios missing. Rechaza autoridad extra, mutaciones, duplicados,
bool en montos. No autenticación del ejecutable ni llamada Bedrock.
Prueba de contrato con doble local y mutaciones, más test con el adaptador real
integrado. Para repetir la aceptación conjunta en Linux:

    docker compose -p bif-oc5-panel-20261205 -f services/intelligence/compose.yaml run --build --rm -T -v ./services/bba:/app/bba:ro -e PYTHONPATH=/app/bba fixture python -m unittest discover -s tests -p 'test_bif*.py' -v

No contar el test unitario standalone que queda `skipped` sin el paquete BBA
montado como aceptación conjunta.

## Criterios pendientes de activación (NO-GO)
| Gate | Evidencia necesaria | Estado |
|---|---|---|
| BIF-02B/03B | Captura autorizada, recibos, scope y cobertura parcial explícita | BLOCKED |
| BIF-05B/06B | Comparables equivalentes revisados, costos/logística COP confirmados | BLOCKED |
| BIF-09 | Aceptación browser BIF específica y montaje QA privado | BLOCKED |
| BIF-11 | Sesión humana, segregación de agentes, autorización independiente | BLOCKED |
| BIF-12 | Conciliación observada ICO/MKT/BAA y vínculo de manifest prospectivo | BLOCKED |
| BIF-13 | Presupuesto real autorizado y caps persistidos por producto/cartera | BLOCKED |
| BIF/BBA | Contrato offline conjunto contra paquetes integrados, sin dispatch | **PASS** (test local 7/7; sin skip) |
| BIF-14 observado | Aprobación explícita, límites, parada y aceptación QA | BLOCKED |

El siguiente paso operativo no es ampliar arquitectura: cerrar los gates
bloqueados en QA con autorización independiente, primero lectura autorizada de
catálogo y reconciliación de costos. Sin credenciales nuevas, sin proveedor real,
sin nuevas invocaciones LLM/AWS, timer, publicación, campaña o gasto. Los PR
#157 y #158 ya están fusionados; este hecho no cambia el NO-GO operativo.
