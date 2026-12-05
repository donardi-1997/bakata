# BIF-14B — Consolidación de aceptación y frontera BBA

## Evidencia a 2026-12-05

**Actualización de integración:** PR #157 (BIF) y #158 (BBA) están fusionados
como código en `main`. Esta aceptación conserva el corte de evidencia que sigue;
el merge no convierte fixtures en cobertura comercial, ni equivale a aceptación
conjunta de runtime o autorización operativa. El inventario vigente está en
[`docs/integration-status-2026-12-05.md`](integration-status-2026-12-05.md).
BIF-14A 520c7a7bc6677c455c89e032b99bb8191c816d42: cinco workflows success.
Foundation 47526607970; history 47526607945; retention 47526607958;
browser QA 47526607906; Dropify 47526607885.
Prueba integral BIF-14A completada en Foundation: 100 IDs sintéticos,
20 investigaciones fixture, cinco propuestas, tres productos, cuatro
reservas, tres conciliaciones, incidente presupuestario y reapertura.
La prueba WP-CLI/ICO-MKT permanece separada. No cobertura real.

BBA #158 head cc9886f30e97f9d006d9a085dfacf0e46f5624a9, Foundation
47524496865 success. Base chatgpt/bif-01-integration-audit. El PR reporta
12/12 aceptación Bedrock, 9/12 smoke programado; son evidencias reportadas
por ese PR, no reejecutadas aquí. No inferir aceptación conjunta del head
BIF actual. No se modifica la rama de OpenCode.

## Contrato BIF/BBA
Revisado bif_adapter.py del head BBA anterior. BIF verifica salida exacta
del adaptador: esquema, run, filtro, política default cero gasto/pérdida,
orden e identidad de shortlist, referencias, título/stock/flags, score
null y dominios missing. Rechaza autoridad extra, mutaciones, duplicados,
bool en montos. No autenticación del ejecutable ni llamada Bedrock.
Prueba de contrato con doble local y mutaciones; prueba adicional con
adaptador real cuando está instalado. En BIF standalone se omite esta
última explícitamente. Para validación conjunta, actualizar la rama BBA
desde la base revisada con el propietario de esa rama y ejecutar:

    PYTHONPATH=services/intelligence:services/bba python3 -m unittest discover -s services/intelligence/tests -p test_bif_integration.py -v
    PYTHONPATH=services/intelligence:services/bba python3 -m unittest discover -s services/bba/tests -v

No considerar skipped como PASS conjunto. Esta nota registra el estado de aquel
commit; usar las ejecuciones de los SHA integrados para determinar la cobertura
actual.

## Criterios pendientes de activación (NO-GO)
| Gate | Evidencia necesaria | Estado |
|---|---|---|
| BIF-02B/03B | Captura autorizada, recibos, scope y cobertura parcial explícita | BLOCKED |
| BIF-05B/06B | Comparables equivalentes revisados, costos/logística COP confirmados | BLOCKED |
| BIF-09 | Aceptación browser BIF específica y montaje QA privado | BLOCKED |
| BIF-11 | Sesión humana, segregación de agentes, autorización independiente | BLOCKED |
| BIF-12 | Conciliación observada ICO/MKT/BAA y vínculo de manifest prospectivo | BLOCKED |
| BIF-13 | Presupuesto real autorizado y caps persistidos por producto/cartera | BLOCKED |
| BIF/BBA | Suite conjunta contra ambos heads, sin dispatch | PENDING |
| BIF-14 observado | Aprobación explícita, límites, parada y aceptación QA | BLOCKED |

El siguiente paso operativo no es añadir arquitectura: cerrar estos gates
en QA, primero lectura autorizada de catálogo y reconciliación de costos.
Sin credenciales nuevas, sin proveedor real, sin invocaciones LLM, AWS,
timer, publicación, campaña o gasto en este bloque. PR #157 fue fusionado como
código; la activación continúa bloqueada.
