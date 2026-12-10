# Action Scheduler observability — contrato `bakata-action-scheduler-v1`

Estado: helper implementado en `bakata-core`; semántica propuesta a A1/A3
pendiente de ACK. Solo lectura: no activa, ejecuta, cancela ni modifica Action
Scheduler.

## Implementación

- Lógica pura: `wp-content/plugins/bakata-core/src/Observability/ActionScheduler.php`
  (`ActionSchedulerSnapshot`, `ActionSchedulerReader`).
- Entrada CLI fija: `wp-content/plugins/bakata-core/bin/action-scheduler-observability.php`
  (sin argumentos, solo CLI, límite de STDIN 64 KiB).
- Pruebas: `scripts/test-bcc-action-scheduler.php`.

## Documento de salida

```json
{
  "schema": "bakata-action-scheduler-v1",
  "total": 0,
  "pending": 0,
  "past_due": 0,
  "failed": 0,
  "runner": "unknown",
  "policy_hold": null,
  "last_execution": null,
  "captured": 1700000000
}
```

| Campo | Tipo | Semántica |
|---|---|---|
| `schema` | string | Constante `bakata-action-scheduler-v1` |
| `total` | int \| null | **Propuesta:** `pending + in-progress + failed` (estados no terminales). `past_due` es subconjunto de `pending` y no se suma. Un componente desconocido hace `total=null`. |
| `pending` | int \| null | Acciones `status=pending` |
| `past_due` | int \| null | `pending` con `scheduled_date_gmt <= captured` (UTC) |
| `failed` | int \| null | Acciones `status=failed` |
| `runner` | enum | `active`, `policy_hold`, `error`, `stale`, `unknown` |
| `policy_hold` | bool \| null | `true` solo con decisión fresca `policy-hold`; `false` con otra decisión fresca conocida; `null` si no hay evidencia |
| `last_execution` | string \| null | `MAX(last_attempt_gmt)` en ISO-8601 UTC; `null` si no hay intento |
| `captured` | int | Epoch UTC de la observación |

**Desconocido ≠ cero:** si la tabla no existe, hay error de consulta o se excede
el timeout, los conteos son `null` y el proceso sale con código `3`. Nunca se
publican ceros ficticios.

## Runner y `policy_hold`

Fuente: documento `bakata-scheduler-status-v1` producido por
`scripts/bakata_scheduler_runner.py` (agregados; sin hooks, IDs ni PII).
Puede recibirse por STDIN de dos formas:

```json
{"schema":"bakata-scheduler-status-v1","decision":"policy-hold","generated_at":1700000000}
```
o envuelto con la antigüedad confiable del archivo:
```json
{"status":{"schema":"bakata-scheduler-status-v1","decision":"policy-hold"},"observed_at":1700000000}
```

Reglas:
- Sin `generated_at`/`observed_at` entero → `runner=unknown`, `policy_hold=null`
  (no se puede probar frescura; no se inventa).
- Evidencia con más de 10 minutos, futura más de 5 minutos o esquema/decisión
  desconocidos → `runner=stale` o `unknown`, `policy_hold=null`.
- `policy-hold` fresco → `policy_hold=true`; `error` → `null`; `maintenance`,
  `maintenance-ran` o `skipped-lock-busy` → `false`.
- Un hold **no es éxito comercial**: es contención deliberada.

## Transporte (reutiliza SSM; sin endpoint público)

Comando fijo propuesto para el colector existente:

```sh
set -eu
wp=
for container in $(docker ps -q --filter label=bakata.release); do
  if docker inspect --format '{{range .Mounts}}{{.Destination}} {{end}}' "$container" | grep -qw /var/www/html; then
    test -z "$wp" || exit 3
    wp=$container
  fi
done
test -n "$wp"
exec docker exec -i "$wp" php /var/www/html/wp-content/plugins/bakata-core/bin/action-scheduler-observability.php \
  < /var/lib/bakata/production/scheduler-status.json
```

- Mismo descubrimiento por `bakata.release` del runtime compuesto; sin etiquetas
  históricas ni nombres físicos.
- Sin IAM, roles, credenciales ni listeners nuevos.
- Sin acceso a logs de Action Scheduler, hooks ni argumentos.
- Si el archivo de estado no existe, el comando debe omitir la redirección
  (STDIN vacío) para no fallar la lectura de la base.

## Límites y timeout

- Consultas `SELECT` agregadas con hint `MAX_EXECUTION_TIME` y deadline propio
  (8 s por defecto, 1-30 s).
- STDIN máximo 64 KiB.
- Sin `LIMIT` necesario: son agregados.

## Estados del proceso

| Código | Significado |
|---:|---|
| 0 | Documento emitido (conteos pueden ser `null`) |
| 3 | Base de datos no disponible |
| 64 | Uso incorrecto (no CLI, argumentos, STDIN sobredimensionado) |
| 69 | `wp-load.php` ausente |

## Coordinación pendiente

- **A1:** confirmar `total`, mapeo `policy_hold`, tolerancia de frescura y el
  comando SSM propuesto; decidir si el runner debe publicar `generated_at`.
- **A3:** confirmar los estados reales de Action Scheduler en WooCommerce
  (`pending`, `in-progress`, `failed`, `canceled`, `complete`), si `failed`
  histórico debe seguir contando y si `past_due` debe usar
  `scheduled_date_gmt`.

## Evidencia offline

`test-bcc-action-scheduler.php` cubre cola vacía, vencimientos, fallos, última
ejecución, indisponibilidad (tabla ausente → `null` + salida 3), datos
inválidos, runner ausente/obsoleto/futuro/desconocido, hold fresco y ausencia de
hooks/argumentos en la salida.
