# H-2 — Reconciliación acotada de registros `uncertain` del broker STS

Estado: implementado en la rama `fix/h2-uncertain-recovery` (base `f3dae1b3`).
Sin AWS/SSM/Docker/red; pruebas deterministas con reloj y ledger inyectados.
Seguimiento del hallazgo H-2 de `docs/a12-h1-poller-renewal.md` §4. Full CI no
ejecutado aquí; sigue siendo obligatorio sobre el SHA exacto antes de integrar.

## 1. Problema

Tras un fallo transitorio de STS (429, 5xx, timeout) el broker dejaba el registro
del ledger en `uncertain` y `_check_record_horizon` respondía
`operation-uncertain` a toda solicitud posterior (BROKER-D9/D11: el reloj local
nunca libera una emisión remota sin reconciliar). El poller fallaba cerrado y no
se recuperaba sin intervención manual.

## 2. Decisión (reversible)

El registro durable guarda ahora **evidencia** de lo que ocurrió y, en cada
solicitud sobre un registro `pending`/`uncertain`, el broker decide
(`Broker._reconcile_record`), en este orden:

| Caso | Evidencia durable | Resultado |
|---|---|---|
| **Emitido y publicado** | El par gestionado en disco pasa toda la validación de custodia (expiración no exigida) y su sidecar tiene el `session_name` determinista del registro | El registro pasa a `issued` (`reconcile-adopted-published`), con `generation`/`access_key_id`/`expires_at` leídos del par. **Sin reemitir.** Si el par ya expiró, el flujo normal emite la emisión *siguiente* (`issuance+1`), nunca la misma |
| **No emitido** (**propuesta PENDIENTE de ratificación por Sol MAX**, no un hecho establecido) | STS respondió con una respuesta de error estructurada con estado HTTP presente que es **429** o cuyo código empieza por **`Throttling`** (`Throttling`, `ThrottlingException`) → `emission_evidence = "not-emitted"`. Quedan **fuera** y son ambiguos: 503 `ServiceUnavailable`, `RequestTimeTooSkewed`, `TooManyRequestsException`, `RequestLimitExceeded`, `SlowDown` y cualquier otro 5xx | Tras un backoff acotado el registro pasa a `failed` (`reconcile-released-not-emitted`) y se permite **un único reintento** |
| **Ambiguo** | Timeout, 500/502/503/504, `ServiceUnavailable`, `RequestTimeTooSkewed`, respuesta malformada/inválida, registros anteriores a H-2 sin evidencia, o emisión realizada pero credenciales no publicadas (`emitted-unpublished`: fallo de escritura/barrera/entrega, par revertido) | Sigue `uncertain`; se emite **una** alerta `sts-broker-reconcile-alert` (`action = manual-reconciliation-required`, razón `emission-ambiguous`, `emitted-credentials-unrecoverable`, `reconcile-retries-exhausted` o `evidence-incomplete`) y se aplica el procedimiento manual del §5 |

Reglas transversales:

- **Nunca se reemite una sesión ya emitida.** La adopción precede a cualquier
  liberación; la liberación solo ocurre con rechazo explícito de STS.
- **Un solo reintento por episodio** (`MAX_RECONCILE_RETRIES = 1`,
  `reconcile_retries` persistido en el registro). El reintento que vuelve a
  fallar con rechazo explícito queda bloqueado con alerta. El contador se
  reinicia cuando el episodio termina de forma definitiva (emisión `issued` o
  `failed` por denegación 4xx).
- **Backoff acotado**: `min(30 s · 2^n, 120 s)` (`RECONCILE_BACKOFF_*`), medido
  desde `uncertain_at` persistido (sobrevive reinicios). Con un único reintento
  el retardo efectivo es 30 s; el reloj **solo retrasa** una liberación ya
  justificada por evidencia, nunca la autoriza (coherente con D9/D11).
- **Trazabilidad**: cada transición queda en `transitions` (log acotado a 8
  entradas, sin secretos) y como evento de auditoría `sts-broker-reconcile`
  (`from`, `to`, `reason`, `reconcile_retries`). Si el guardado del ledger falla
  durante una transición, el registro se restaura y no se emite nada.
- Mismo tratamiento para `slot.read` y operaciones (`release.stage/install`):
  una liberación por rechazo explícito no crea una segunda sesión viva, porque
  STS no emitió la primera.
- `pending` abandonado (caída del proceso) solo puede adoptarse si el par
  publicado coincide; sin par, queda bloqueado (ambiguo), como antes.

### Justificación

El principio de no doble emisión exige evidencia, no tiempo. Un par publicado
con el `session_name` del registro prueba que la emisión ocurrió; adoptarla
evita reemitir (esta parte solo usa estado local verificable). Todo lo ambiguo
conserva el bloqueo de D9/D11.

**PENDIENTE de ratificación (Sol MAX, D9/D11):** la propuesta de tratar un
429 / código `Throttling*` como «STS no emitió» se apoya en la semántica
documentada de limitación de AWS (la petición se rechaza antes de ejecutar
`AssumeRole`), pero **no está verificada contra STS real** en este entorno ni
ratificada por MAX; no debe leerse como hecho. Se acotó deliberadamente a 429 y
`Throttling*`: `ServiceUnavailable` (503) y `RequestTimeTooSkewed` no se
aceptan como prueba de no emisión (un 503 puede producirse tras procesar la
petición; la deriva de reloj requiere diagnóstico, no reintento ciego) y se
fijan como ambiguos por prueba. Ampliar la lista exige justificación escrita y
ratificación. Si MAX no ratifica, la liberación se desactiva con
`MAX_RECONCILE_RETRIES = 0` (§3) sin perder la adopción de pares publicados.
El comportamiento usa el ledger/código existente (sin nuevo almacén) y, si se
ratifica, el poller recupera por sí solo la limitación en ≤ 120 s (curva de
credenciales de H-1) sin ampliar el riesgo de doble emisión.

### Límites declarados

- Los fallos 500/502/504 y timeouts siguen requiriendo reconciliación manual:
  sin acceso a CloudTrail/STS no hay evidencia local de no-emisión.
- Emisión realizada pero credenciales perdidas (`emitted-unpublished`) también
  queda manual: no se libera por reloj (D9/D11 sigue «pendiente Sol MAX» para
  una cota remota defendible de ese caso).
- La clasificación «no emitido» (429 / `Throttling*`) es una **propuesta
  PENDIENTE de ratificación por Sol MAX**; hasta entonces no es un hecho.
- Los 503/`ServiceUnavailable` y `RequestTimeTooSkewed` son ambiguos (manuales).

## 3. Reversión

Reversible sin migración de datos: revertir el commit restablece el bloqueo
indefinido previo. Los campos nuevos del registro (`emission_evidence`,
`uncertain_at`, `reconcile_retries`, `transitions`, `alert_reason`) son
opcionales y los registros previos siguen validando. Para desactivar solo la
liberación sin revertir, basta `MAX_RECONCILE_RETRIES = 0` (el caso «no emitido»
queda bloqueado con alerta `reconcile-retries-exhausted`; la adopción de pares
publicados se mantiene).

## 4. Pruebas

`scripts/test_bci_host_agent_sts_broker.py`, clase
`UncertainReconciliationH2Tests` (reloj único `TestClock`, ledger real en
directorio temporal, sin `sleep`/red): rechazo explícito liberado a los 30 s
(bloqueado a 0/10/29 s) con una sola emisión adicional; un único reintento y
alerta al agotarse; reinicio del contador tras éxito o denegación; backoff
acotado (30/60/120/120…) y persistencia tras reinicio; fallo de guardado durante
la liberación (sin STS, registro intacto); ambiguos (500/timeout/respuesta
malformada/ARN incorrecto) bloqueados 50 000 s con una sola alerta; registro
legado sin evidencia bloqueado; emitido-no-publicado sin reemisión; adopción de
par publicado (`pending` y `uncertain`) con 1 sola llamada STS y par intacto;
par adoptado expirado ⇒ emisión siguiente (`issuance+1`); par ajeno/corrupto no
adoptado; matriz estado/código (solo 429 y `Throttling*` ⇒ `not-emitted`; 503
`ServiceUnavailable`, `RequestTimeTooSkewed`, `TooManyRequestsException`, 500,
502, 504 ⇒ ambiguo) y 503 bloqueado 100 000 s con una única alerta; la prueba de
operación se omite como su hermana cuando el escritor falso no-root no puede
satisfacer el uid del servicio; recuperación del poller vía `ensure_slot_credentials` tras 429 (par
viejo intacto, una única llamada de reintento) y bloqueo del poller en fallos
ambiguos; operación `observe` con rechazo explícito: un reintento, replay
idempotente sin tercera sesión. `PollerRenewalH1Tests.
test_renewal_failure_fails_closed_without_reexecution` se actualizó: 429 ahora
recupera; 500/timeout siguen bloqueados.

## 5. Procedimiento manual (caso ambiguo)

Disparador: evento `sts-broker-reconcile-alert` con
`action = manual-reconciliation-required`. Requiere autorización del operador;
el bus de agentes no lo autoriza.

1. Con el `operation_id`/servicio y `session_name` del registro (`replay.json`,
   solo lectura), consultar en CloudTrail (`AssumeRole`, `RoleSessionName`
   igual al `session_name`) si la emisión ocurrió. No registrar secretos.
2. **Emitida y par válido en disco**: no hacer nada; la siguiente solicitud la
   adopta. **Emitida y credenciales perdidas** o **no emitida**: con el broker
   detenido, marcar el registro como `failed` (conservar `issuance`, nunca
   reducirlo ni borrar el registro), poner `reconcile_retries = 1` y anotar la
   decisión en el registro de operaciones; reiniciar el broker.
3. Confirmar la recuperación con una única solicitud y revisar que haya una sola
   emisión nueva (`issuance+1`) en el ledger y la auditoría.

## 6. Criterio de cierre de H-2

(a) Ratificación escrita de Sol MAX (D9/D11) de la clasificación «no emitido»
(429 / `Throttling*`; hoy pendiente) y decisión sobre el
tratamiento de 5xx/timeouts; (b) Full CI verde del SHA exacto; (c) revisión del
procedimiento manual del §5 por el propietario del broker; (d) si se acepta una
cota remota defendible para 5xx/timeouts, ampliar la evidencia y las pruebas
correspondientes (no cubierto aquí).
