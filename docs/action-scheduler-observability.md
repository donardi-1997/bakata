# Action Scheduler observability — contrato `bakata-action-scheduler-v1`

Estado: helper implementado y alineado con el consumidor/esquema publicados por
A1 en `main`. Semántica restante pendiente de ACK en #474 (A1) y #475 (A3).
Solo lectura: no activa, ejecuta, cancela ni modifica Action Scheduler.

## Implementación

- Lógica pura: `wp-content/plugins/bakata-core/src/Observability/ActionScheduler.php`
  (`ActionSchedulerSnapshot`, `ActionSchedulerReader`).
- Entrada CLI fija: `wp-content/plugins/bakata-core/bin/action-scheduler-observability.php`
  (sin argumentos, solo CLI, STDIN máximo 64 KiB).
- Esquema autoritativo del consumidor:
  `services/contracts/action-scheduler/control-aggregate-v1.schema.json`
  (`$id: bakata-action-scheduler-v1`), consumido por
  `infra/ops-control/action_scheduler.py`.
- Pruebas: `scripts/test-bcc-action-scheduler.php` (productor) y
  `scripts/test_bcs_action_scheduler_contract.py` (contrato productor →
  consumidor).

## Documento de salida

```json
{
  "schema": "bakata-action-scheduler-v1",
  "generated_at": 1700000000,
  "total": 6,
  "pending": 2,
  "past_due": 1,
  "failed": 1,
  "runner": "active",
  "policy_hold": 0,
  "policy_hold_exact": true,
  "last_execution": 1699995600,
  "captured": 1700000000
}
```

| Campo | Tipo | Semántica |
|---|---|---|
| `schema` | string | Constante `bakata-action-scheduler-v1` |
| `generated_at` | int | Epoch UTC de la observación |
| `total` | int \| null | **Todas** las filas observadas en la tabla de acciones (semántica publicada por A1); acota los demás conteos |
| `pending` | int \| null | Acciones `status=pending` |
| `past_due` | int \| null | `pending` con `scheduled_date_gmt <= generated_at`; nunca mayor que `pending` |
| `failed` | int \| null | Acciones `status=failed`; nunca mayor que `total` |
| `runner` | enum | `active`, `disabled`, `unknown` |
| `policy_hold` | int \| null | Hooks retenidos por política en un estado fresco del runner (desconocidos + en revisión); cota inferior documentada, nunca mayor que `total` |
| `policy_hold_exact` | bool | `false` si `policy_hold` es cota inferior (siempre que se derive de hooks); `true` solo para el cero exacto de una decisión fresca sin hold (#493) |
| `last_execution` | int \| null | Epoch UTC de `MAX(last_attempt_gmt)`; `null` si no hay intento |
| `captured` | int | Igual a `generated_at` |

**Desconocido ≠ cero:** si la tabla no existe, hay error de consulta o se excede
el timeout, los conteos son `null` y el proceso sale con código `3`. El
consumidor de A1 mapea el documento inválido a `UNKNOWN` y Control muestra
«Sin verificar», nunca `0`.

## Runner y `policy_hold`

Fuente: documento `bakata-scheduler-status-v1` producido por
`scripts/bakata_scheduler_runner.py` (agregados; sin hooks, IDs ni PII).
Puede recibirse por STDIN de dos formas:

```json
{"schema":"bakata-scheduler-status-v1","decision":"policy-hold","unknown_hooks":2,"review_required_hooks":1}
```
o envuelto con la antigüedad confiable del archivo:
```json
{"status":{...},"observed_at":1700000000}
```

Reglas:
- Sin `generated_at`/`observed_at` entero → `runner=unknown`, `policy_hold=null`.
- Evidencia con más de 15 minutos, futura más de 5 minutos, esquema o decisión
  desconocidos → `runner=unknown`, `policy_hold=null`.
- `policy-hold` fresco → `runner=active` y `policy_hold = unknown_hooks + review_required_hooks`
  (si es 0, `null`: no se inventa un hold), con `policy_hold_exact=false`.
- `maintenance`, `maintenance-ran`, `skipped-lock-busy` → `runner=active`, `policy_hold=0`,
  `policy_hold_exact=true` (cero exacto).
- `error` → `runner=active`, `policy_hold=null` (no se afirma hold).
- `disabled` **nunca** se emite: no hay evidencia de systemd desde el contenedor.
- Un hold **no es éxito comercial**: es contención deliberada.

## Transporte (reutiliza SSM; sin endpoint público)

Implementado en el colector SSM existente: `infra/ops-control/collect_bcs.py`,
función `read_scheduler` (pruebas: `scripts/test_bcs_action_scheduler_transport.py`).
Comando fijo:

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
if test -r /var/lib/bakata/production/scheduler-status.json; then
  exec docker exec -i "$wp" php /var/www/html/wp-content/plugins/bakata-core/bin/action-scheduler-observability.php < /var/lib/bakata/production/scheduler-status.json
fi
exec docker exec -i "$wp" php /var/www/html/wp-content/plugins/bakata-core/bin/action-scheduler-observability.php < /dev/null
```

- Mismo descubrimiento por `bakata.release` del runtime compuesto; sin etiquetas
  históricas ni nombres físicos, y coincidencia única o fallo.
- Sin IAM, roles, credenciales ni listeners nuevos.
- Sin acceso a logs de Action Scheduler, hooks ni argumentos.
- Si el archivo de estado no es legible, se usa STDIN vacío: la lectura de la
  base continúa y `runner` queda `unknown`.
- La salida se valida con el consumidor de Control; un documento `UNKNOWN` se
  rechaza como `scheduler-aggregate-invalid` en lugar de mostrarse como cero.

## Límites y timeout

- Consultas `SELECT` agregadas con hint `MAX_EXECUTION_TIME` y deadline propio
  (8 s por defecto, 1-30 s).
- STDIN máximo 64 KiB.
- Solo agregados: sin `LIMIT` necesario.

## Estados del proceso

| Código | Significado |
|---:|---|
| 0 | Documento emitido (conteos pueden ser `null`) |
| 3 | Base de datos no disponible |
| 64 | Uso incorrecto (no CLI, argumentos, STDIN sobredimensionado) |
| 69 | `wp-load.php` ausente |

## Coordinación

- **A1 (#474):** aceptado `total` = todas las filas observadas. Pendiente:
  si `policy_hold` debe ser número exacto de acciones (hoy cota de hooks),
  cómo representar `disabled`, y si el esquema admitirá `null` explícito en
  lugar de mapear el documento completo a `UNKNOWN`.
- **A3 (#475):** confirmar estados reales de AS en WooCommerce, si `failed`
  histórico sigue contando y la definición de vencido.

## Evidencia

`test-bcc-action-scheduler.php` cubre cola vacía, vencimientos, fallos,
última ejecución, indisponibilidad (tabla ausente → `null` + salida 3), datos
inválidos, runner ausente/obsoleto/futuro/desconocido, hold fresco, `disabled`
nunca inventado y ausencia de hooks/argumentos en la salida.
`test_bcs_action_scheduler_contract.py` demuestra que el documento del helper
satisface el esquema publicado y es aceptado por el consumidor de Control,
incluyendo rechazo de datos desconocidos o con PII.
