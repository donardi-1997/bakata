# BAO-05 — seguimiento diario (contrato offline)

El reporte consolidado debe distinguir cambios de código, PR/CI, tareas
bloqueadas, entregables, decisiones y fuentes incompletas. Esta implementación
acepta únicamente snapshots ya obtenidos; no consulta GitHub, Drive ni una
sesión ChatGPT. La conexión programada y el reporte diario existente no se han
verificado desde este entorno. No instalar una segunda automatización.

Entrada por fuente: `{status: ok|missing|failed, items: [...]}`. Los elementos
usan IDs estables, `revision` y campos públicos/saneados. Se deduplica por
`(source,id)`; el mismo ID con contenido distinto se marca como conflicto para
revisión, no se aplica last-write-wins. Un snapshot anterior permite reportar
altas, cambios y retiros. `as_of` se proporciona explícitamente para que el
resultado sea reproducible.

Ejecución offline con fixtures sintéticos:

```sh
python scripts/bao_daily_report.py
```

La salida es un resumen de evidencia disponible, no prueba que una fuente
programada se haya ejecutado ni que tareas de ChatGPT se hayan realizado.
