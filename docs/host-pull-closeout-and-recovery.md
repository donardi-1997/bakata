# Host-pull: cierre terminal, rollback y recuperación independiente

Estado: **candidato offline, NO-GO para ejecución.** Nada de lo descrito está
aplicado: ni roles, ni políticas, ni objetos en S3, ni cambios en el host. Este
documento fija el contrato del consumidor Control de cierre pull, la IAM exacta
que necesita, la liberación de un rollback pull y el procedimiento de
recuperación previo a enmascarar SSM. Código:
`infra/ops-control/release_pull_closeout.py`, `scripts/bakata_ops_closeout.py pull`,
`release_ledger.pull_closeout_entry`. Pruebas:
`scripts/test_bakata_ops_closeout_pull.py`.

Hechos vivos tomados del runbook de ventana `docs/accreditation-window-plan.md`
(commit `65bdb16c`, inventario 2026-12-18; solo lectura): L15 sigue
`command-recorded`, el comando SSM figura terminal `Failed/2`, no existen
versiones de recibo ni de closeout de CID15, no existen los roles Host Agent ni
anchor/perfil Roles Anywhere, y el entorno `production` de GitHub no exige
revisión independiente. Eso condiciona los bloques descritos en §6.

## 1. Consumidor de cierre `bakata-control-pull-dispatch-closeout-v1`

Una sola clave por generación, create-only:
`observability/releases/production/dispatch-closeout/<cid>.json`. Tres schemas
pueden ocuparla y nunca coexisten: el cierre SSM, el pull de este documento y
la liberación de rollback (§4). El lector SSM existente
(`DispatchLatch.read_closeout`) rechaza los dos schemas pull; solo
`PullDispatchLatch` los reconoce.

`release_pull_closeout.close(client, plan, approval, host, receipt_reference,
reservation_pin, evidence, now)` crea el cierre `succeeded-verified` solo si, en
este orden y sin lecturas de «lo más reciente» para ningún pin:

1. el plan es la solicitud inmutable de preparación y la reserva admitida
   (`requests/<cid>.json` por `VersionId` + `request_sha256`) coincide con el
   plan en todos los pines CI/BPR;
2. el recibo del Host, leído por versión y digest, se admite con
   `release_receipt_admission.admit` (vinculado al slot exacto, a la aprobación
   y a la época) y es un `release.install` en estado `succeeded`;
3. la aprobación y el claim durable se releen por versión: el claim repite
   operación, nonce, host, época, secuencia, slot, aprobación y
   `parameters_sha256`;
4. los pines de instalación firmados por el propietario (generación, nonce y
   único `request_sha256`) son exactamente la fila del latch;
5. el latch **predecesor** (`send-intent`) y **sucesor**
   (`reconciliation-required`, `command_id: null`) se leen por `VersionId`, con
   ETag igual al de la acreditación, misma generación, nonce, ejecución y
   reserva, y el latch **corriente** sigue siendo ese sucesor;
6. el sucesor no es posterior a `completed_at` del recibo;
7. existe evidencia independiente (`validate_evidence`: runtime esperado =
   observado, todas las comprobaciones en `pass`, digests de backup/restore no
   nulos, ventana de la solicitud y **observación estrictamente posterior a
   `completed_at` del install**: una observación anterior describe la release
   previa) y está **atestada por un observador pinneado** (`evidence_attestation`,
   rol `observer` de `release_dual_approval`, propósito
   `pull-closeout-evidence-observer`, firma Ed25519 sobre
   `{correlation_id, operation_id, receipt_sha256, evidence_sha256}`). El
   observador no puede ser quien autorizó el install (`owner_sub`), su clave
   está pinneada fuera del dossier y fuera del bundle (`--pinned-keys`), y la
   firma debe ser posterior al install y a la observación y no futura. La
   evidencia no se persiste en el cierre (campos cerrados por el contrato); su
   digest queda en la fila de ledger (`evidence_sha256`). Su ausencia o fallo
   impide el cierre;
8. se escribe una vez con `If-None-Match: *`, AES256 y checksum; una respuesta
   perdida o un conflicto bloquean sin reintento, y una relectura idempotente
   devuelve el registro existente sin segunda escritura.

Campos: `schema, transport (host-pull), correlation_id, generation,
operation_id, latch_version_id, latch_etag, latch_sha256, receipt_version,
receipt_sha256, outcome (succeeded-verified), closed_at, execution_authorized
(false)`. No existen `command_id`, `managed_node`, `document` ni
`document_version`; ninguna ruta del módulo los lee ni los fabrica. Un fallo o
evidencia insuficiente deja la generación en `reconciliation-required`.

`scripts/bakata_ops_closeout.py pull --bundle <json> --pinned-keys <json>
--output <json>` asume únicamente `BakataControlProductionCloseout`, ejecuta
`close()` y, solo después de que el cierre exista, añade la fila
`succeeded/verified` al ledger con `operation_id`, `transport: host-pull`,
`evidence_sha256` y **sin** `command_id` (`release_ledger.pull_closeout_entry`;
las filas SSM y pull no pueden mezclarse). Las claves pinneadas no viajan en el
bundle. Un fallo del ledger tras el cierre bloquea, y la reejecución
**también después de que el cierre haya liberado la generación siguiente**
reverifica todos los pines (incluida la versión exacta del latch sucesor) sin
exigir que ese latch siga siendo el corriente —un cierre ya existente no puede
re-crearse, solo proyectarse— y completa el ledger. Un cierre nuevo sí exige
que el latch corriente sea el sucesor.

### Liberación de la generación

La sucesión ordinaria ya exige un cierre del predecesor
(`DispatchLatch.reserve`). `PullDispatchLatch` lo satisface sin sintetizar
identidad SSM: `read_closeout` revalida el registro y relee la versión exacta
del latch sucesor que fija; `reserve` además exige que esa versión/ETag/digest
sea la fila corriente y rechaza combinarlo con los carriles de recuperación o
sucesión extraordinaria de SSM. Las validaciones de pines y el CAS usan **un
único snapshot** del latch (`reserve` fija la lectura que valida; si el latch
cambia después, el `If-Match` del CAS falla en lugar de liberar contra otra
fila). Para una liberación de rollback, el **consumidor** verifica las dos
firmas Ed25519 contra claves pinneadas fuera del dossier
(`PullDispatchLatch(client, pinned_keys=…)`): no confía en quien publicó el
objeto, y sin pines nunca se confía en una liberación. **El adaptador
autenticado debe instanciar `PullDispatchLatch` con esas claves en lugar de
`DispatchLatch`** para el despachador de sucesión; con el lector estándar, un
cierre pull deja la cola retenida (fail-closed). No se modificó
`release_dispatch_latch.py`.

## 2. IAM exacta necesaria (propuesta; no aplicar sin GO de bloque 5)

La propuesta vigente `infra/iam/bakata-prod-closeout.proposed.json` solo cubre
el camino SSM: latch corriente (`GetObject`), cierres, recibos SSM por versión,
listado de cierres con `max-keys=1`, creación de cierre y ledger. Faltan estas
llamadas reales del módulo (todas con `s3:ResourceAccount=765761474007`; no se
usa una condición `s3:VersionId`, que ataría la política a un solo objeto). La
forma legible por máquina está en `docs/host-pull-closeout-iam-delta.json`, y
`scripts/test_bakata_ops_closeout_pull_review.py::IamCoverageTests` registra
cada llamada S3 de `close()`, `release_rollback()` (con recibo y con recibo
ausente) y del ledger, exige que quede cubierta por la propuesta vigente más ese
delta, y fija que la propuesta vigente **por sí sola no basta** (faltan
`GetObjectVersion` sobre latch, `requests/*` y objetos del Host, y el listado de
recibos del Host). La tabla siguiente es la explicación humana:

| Llamada | Acción | Recurso | Rol |
|---|---|---|---|
| `inspect_version` (latch predecesor/sucesor) | `s3:GetObjectVersion` | `…/production/dispatch-latch.json` | Closeout, Dispatcher |
| `read_reservation` | `s3:GetObjectVersion` | `…/production/requests/*.json` | Closeout, Dispatcher |
| slot, aprobación, claim y recibo Host por versión | `s3:GetObjectVersion` | `…/observability/host-agent/bakata-prod-4gb/{slot.json,approvals/*.json,claims/*.json,receipts/*.json}` | Closeout |
| ausencia de recibo (solo rollback `absent`) | `s3:ListBucketVersions`, `s3:prefix` = `…/receipts/*`, `s3:max-keys` = `2`, `s3:delimiter` ausente | bucket | Closeout |
| `read_closeout` por reserve | `s3:GetObject` en `…/dispatch-closeout/*.json`; `s3:ListBucketVersions` con prefijo `…/dispatch-closeout/*`, `max-keys=1` | bucket/objeto | Dispatcher |
| creación del cierre/liberación | `s3:PutObject` con `if-none-match: *` y AES256 en `…/dispatch-closeout/*.json` | ya presente en `CreateCloseout` | Closeout |
| ledger | lectura y escritura de `…/releases/ledger.jsonl` | ya presente | Closeout |

Statements adicionales para el rol Closeout (el dispatcher añade los dos
primeros y el de `dispatch-closeout`):

```json
[
  {"Sid": "ReadPullLatchVersions", "Effect": "Allow",
   "Action": "s3:GetObjectVersion",
   "Resource": "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/releases/production/dispatch-latch.json",
   "Condition": {"StringEquals": {"s3:ResourceAccount": "765761474007"}}},
  {"Sid": "ReadAdmittedReservation", "Effect": "Allow",
   "Action": "s3:GetObjectVersion",
   "Resource": "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/releases/production/requests/*.json",
   "Condition": {"StringEquals": {"s3:ResourceAccount": "765761474007"}}},
  {"Sid": "ReadPullHostObjectsByVersion", "Effect": "Allow",
   "Action": "s3:GetObjectVersion",
   "Resource": [
     "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/host-agent/bakata-prod-4gb/slot.json",
     "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/host-agent/bakata-prod-4gb/approvals/*.json",
     "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/host-agent/bakata-prod-4gb/claims/*.json",
     "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/host-agent/bakata-prod-4gb/receipts/*.json"],
   "Condition": {"StringEquals": {"s3:ResourceAccount": "765761474007"}}},
  {"Sid": "ProveHostReceiptAbsence", "Effect": "Allow",
   "Action": "s3:ListBucketVersions",
   "Resource": "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3",
   "Condition": {
     "StringEquals": {"s3:ResourceAccount": "765761474007"},
     "StringLike": {"s3:prefix": "observability/host-agent/bakata-prod-4gb/receipts/*"},
     "NumericEquals": {"s3:max-keys": "2"},
     "Null": {"s3:delimiter": "true"}}}
]
```

Exigencias de verificación del bloque 5: probar con sesión efectiva que cada
llamada funciona y que no hay `PutObject`/`DeleteObject` fuera de
`dispatch-closeout/*` y ledger; que el closeout no puede escribir
`dispatch-latch.json`, `dispatch-history/*`, recibos ni slot; y que las guardas
del bucket para `dispatch-closeout/*` admiten los dos schemas nuevos (las
guardas actuales validan la forma de la solicitud S3, no el JSON). Un Allow en
una session policy no crea un Allow de identidad (runbook, bloque 5).

## 3. Límites conocidos del consumidor

- La reserva canónica (`bakata-control-request-reservation-v1`) es un esquema
  cerrado **sin campo `transport`**; el README exige registrar `host-pull` en
  ella, pero el esquema vigente no lo permite. Control verifica lo que sí es
  comprobable (aprobación firmada con pines de latch, slot de Host, claim,
  recibo del Host y `command_id: null` en ambos latch), pero no puede demostrar
  por la reserva que ningún cliente envió un comando SSM. Hasta añadir un pin de
  transporte a la reserva (cambio en `release_request_api.py`, fuera de este
  alcance) esa exclusión sigue siendo un control operativo: SSM de
  `SendCommand` cerrado y evidencia de ausencia de invocaciones.
- El cierre no persiste la evidencia independiente; su digest y la atestación
  del observador se verifican al cerrar y el digest queda en la fila de ledger
  (`evidence_sha256`) y en el acta del operador.
- `release_dispatch_latch.py`, `release_host_pull.py` y las plantillas IAM no se
  modificaron.

## 4. Rollback pull: liberación y recuperación

### 4.1 Problema

Tras `release.install`, el Host deja el latch en `reconciliation-required` con
`command_id: null` y no existe sucesor. Si el recibo es `failed`/`blocked`, no
llegó nunca o el despliegue quedó degradado, el cierre `succeeded-verified` es
imposible y la cola quedaba retenida sin ruta para reservar el rollback. El Host
no llama `recover()` (fuera de este alcance) y `recover()` no sirve para todos
los casos: devuelve el journal `succeeded`/`rolled-back` sin tocarlo y deja
`reconciliation-required` como está.

### 4.2 Esquema `bakata-control-pull-dispatch-rollback-release-v1`

Misma clave create-only que el cierre; `outcome: rollback-released`. Campos:
`schema, transport, correlation_id, generation, operation_id, latch_version_id,
latch_etag, latch_sha256, receipt_state, receipt_version, receipt_sha256,
rollback_reason, host_recovery_sha256, successor_correlation_id,
successor_request_sha256, outcome, owner_approval, verifier_approval, closed_at,
execution_authorized (false)`.

| `receipt_state` | `rollback_reason` | Qué prueba Control |
|---|---|---|
| `failed` | `install-failed` | recibo fijado por versión/digest en estado `failed` |
| `blocked` | `install-blocked` | ídem `blocked` (con latch ya en `reconciliation-required`) |
| `succeeded` | `post-install-degraded` | recibo `succeeded` fijado; el cierre verificado es inalcanzable y los humanos atestiguan la degradación |
| `absent` | `receipt-absent` | listado versionado completo de la clave del recibo: 0 versiones, 0 marcadores |

`release_rollback` exige además: el latch corriente es exactamente la versión
`reconciliation-required` fijada (sin `command_id`), de la reserva y los pines
firmados de la instalación; la evidencia de recuperación del Host
(`bakata-control-pull-host-recovery-evidence-v1`: marcador `absent`, journal
`clean`/`rolled-back`/`succeeded`, release actual, observador) coincide por
digest con la firmada; y **dos** aprobaciones Ed25519 de personas distintas, con
claves fijadas fuera del dossier (`release_dual_approval`, propósitos
`pull-rollback-release-owner`/`-verifier`), firman el digest del registro sin
aprobaciones, con `signed_at` posterior al registro y no futuro. El registro fija
**la única** solicitud sucesora (`successor_correlation_id` +
`successor_request_sha256`) que puede reservar; `PullDispatchLatch.reserve`
rechaza cualquier otra con `target-held`. La liberación no ejecuta nada: la
reserva del rollback es un latch `reserved` y el despliegue sigue exigiendo su
propio install firmado, claim y recibo.

**Quien consume la liberación vuelve a verificar las firmas** (§1, «Liberación de
la generación»): ni `PullDispatchLatch.reserve` ni
`release_pull_closeout.verify_rollback_grant` confían en que `release_rollback()`
haya sido la que escribió el objeto. `verify_rollback_grant(store,
predecessor_correlation_id=…, claim=…)` es la prueba de autorización/transporte
que necesita un install pull ordinario tras un rollback: el latch `reserved`
debe ser exactamente la solicitud sucesora firmada, una generación posterior, sin
comando SSM. `release_host_pull._require_pull_grant` ya acepta este grant como
alternativa al Gen16 (`rollback_grant`, `_require_rollback_grant`; exclusivos:
coordinador/caso Gen16 y grant de rollback a la vez se rechazan con
`pull-reservation-proof-ambiguous`), de modo que el sucesor firmado de un
rollback puede instalarse por el camino pull ordinario.

Un cierre `succeeded-verified` ya presente bloquea la liberación
(`closeout-conflict`): un despliegue verificado y cerrado se revierte con una
generación ordinaria nueva, no con este camino.

### 4.3 Procedimiento humano (el Host no se recupera solo)

0. Congelar: cola PROD detenida, slot `suspended` por CAS, SSM de emisión
   cerrado, ningún segundo install. Conservar recibo, claim, journal y marcador
   como evidencia antes de tocar nada.
1. Clasificar con el canal independiente (§5) y Control:
   - recibo `succeeded` y evidencia independiente PASS → **cierre** (§1);
   - cualquier otro caso → continuar.
2. Si el latch sigue en `send-intent` (el Host se bloqueó antes del CAS): Control
   avanza a `reconciliation-required` con `DispatchLatch.advance` (transición
   legal, `command_id` nulo); no hay otra salida desde `send-intent`.
3. Recuperar el Host por el canal independiente, con dos personas presentes:
   - leer `/var/lib/bakata/production/release-journal.json` y
     `/var/lib/bakata/production/installation-in-progress` (rutas del binding);
   - journal `switching`/`verifying`: ejecutar
     `bakata_prod_release_executor.recover(...)` por el adaptador de rescate;
     debe terminar `rolled-back` (alcance `pointer-only` o `runtime-only`;
     ninguno verifica el estado comercial);
   - journal `reconciliation-required`: **ninguna herramienta lo limpia**
     (`recover()` lo reescribe igual). Procedimiento manual con acta: verificar
     `readlink -e /srv/bakata/current`, montajes y runtime contra el release
     previo, restaurar el puntero si procede, y solo entonces un administrador
     con GO específico reescribe el journal a `rolled-back` con
     `write_journal` y borra el marcador. Si no se puede probar el estado:
     detenerse; la generación sigue retenida (STOP);
   - journal `succeeded` con despliegue degradado: no hay nada que recuperar en
     el journal; el rollback es la operación siguiente.
4. Redactar el objeto de evidencia de recuperación, calcular su digest y que
   ambos firmantes revisen el mismo bytes; construir el registro con
   `build_rollback_release` y firmar su digest (dos personas, dos claves).
5. `release_rollback(...)` con las fijaciones independientes; verificar en S3
   que existe un único objeto y versión.
6. Reservar la solicitud sucesora fijada (`PullDispatchLatch.reserve`), preparar
   el install del release anterior con aprobación firmada de propietario y
   continuar por los gates normales. No reutilizar el CID, nonce ni operación
   del intento fallido.
7. Verificar el rollback con evidencia independiente y cerrarlo como cualquier
   generación (§1). Restaurar datos solo con autorización adicional.

La parte local del paso 3 tiene ahora herramienta en el Host:
`host_agent_cli.py rollback-release --registry … --correlation-id …
--operation-id … --observer …` (`host_agent_rollback.py`). Bajo el lock de
operaciones compartido completa el journal `switching`/`verifying` con
`recover()`, ejecuta el procedimiento manual de `reconciliation-required`
(solo si target/previous son releases verificadas del releases root y el
puntero apunta exactamente a una de ellas; mueve el puntero a la previa y
reescribe el journal terminal) o atestigua un journal terminal
`succeeded`/`rolled-back`, y emite exactamente la fila
`bakata-control-pull-host-recovery-evidence-v1` (`marcador absent`, release
actual, observador) que Control valida y firma en la liberación. Nunca invoca
el instalador, no lee ni consume CID y no toca el latch; cualquier ambigüedad
se rechaza sin más mutaciones y deja el journal bloqueando.

STOP: cualquier ambigüedad de journal/puntero, firma ausente o de la misma
persona, ACK perdido (releer, no reintentar), clave revocada, recibo inesperado
al afirmar `absent`.

## 5. Recuperación independiente antes de enmascarar SSM (P1-9)

SSM PROD no se detiene ni se enmascara hasta que este procedimiento esté
acreditado y firmado. No hay canal acreditado hoy: el inventario del 2026-12-18
no prueba SSH, consola ni custodia de claves, y el nodo solo es alcanzable por
SSM.

| Elemento | Requisito |
|---|---|
| Titular | Persona con nombre y un suplente, designados por escrito por el propietario; no el firmante del acto A-12 final ni el implementador del cambio. Sin titular y suplente vigentes no hay GO. |
| RTO | Decisión del propietario por escrito antes del ensayo. Propuesta de partida (no vinculante hasta ratificarla): acceso de gestión al host ≤ 30 min desde la alerta y vuelta a SSM o rollback verificado ≤ 60 min. |
| Canal | Al menos uno independiente de SSM, de Roles Anywhere y del Host Agent: SSH con clave en custodia offline o el SSH por navegador de la consola Lightsail con identidad IAM que no dependa de `BakataProdSSMRole`. Se registra qué identidad lo usa, cómo se obtiene la credencial y cómo se revoca. Verificar la IP/puerto/regla del firewall de Lightsail sin abrir más de lo aprobado. |
| Ensayo | (1) Sandbox: con SSM enmascarado, ejecutar por el canal independiente `recover()`, un install y un rollback de dos releases exactas y el `unmask`, midiendo tiempos. (2) PROD, solo lectura y sin cambios: autenticar por el canal independiente, `systemctl is-active/is-enabled` de la unidad SSM, `readlink -e /srv/bakata/current`, lectura del journal, y registrar tiempo hasta acceso. Repetir si cambia titular, clave o regla. |
| Evidencia | Acta firmada por titular y propietario con: fecha/UTC, identidad usada, huella de la clave, tiempos medidos frente al RTO, comandos ejecutados y salidas saneadas, resultado PASS/FAIL, y revocación/rotación de la credencial de ensayo. |
| Contingencia | `systemctl unmask`/`start` de la unidad SSM resuelta, por el canal independiente, con GO de contingencia; la autoridad `SendCommand` permanece cerrada. |
| Gate | Un RTO incumplido, un canal que dependa de SSM, un titular sin suplente o un ensayo sin acta es STOP del bloque 11 (enmascarado). |

Este procedimiento no se ejecuta aquí: define qué acreditar antes de pedir el
GO.

## 6. Efecto sobre el runbook de ventana (`65bdb16c`)

- Bloque 2 (Ed25519 y ancla): el runtime ya impone ancla, floor, digest y
  watermark en el reclamo fresco; ver `docs/host-agent-ed25519-custody.md`. Falta
  la ceremonia real y la custodia.
- Bloque 5 (IAM Control): añadir §2 de este documento al diff del rol Closeout
  y del Dispatcher; `BakataControlProductionCloseout` hoy confía directamente en
  el SSO CodexAdmin: sustituir esa vía por el broker antes de usar el cierre
  pull.
- Bloque 10 (cierre): el paso 3 ya tiene interfaz (`bakata_ops_closeout.py
  pull`), pendiente de revisión, del cambio de IAM y de que el adaptador use
  `PullDispatchLatch`. El rollback tras un journal `succeeded` es la operación
  de §4.
- Bloque 11: condicionado por §5.

## 7. Hallazgos abiertos

1. La reserva no lleva `transport` (§3).
2. El Host tiene `reconcile-install` para `switching`/`verifying` y, desde
   `host_agent_rollback.py`, `rollback-release` para el procedimiento de
   `reconciliation-required` y la evidencia de recuperación (§4.3); falta su
   acreditación viva y el adaptador de runtime del install.
3. El adaptador productivo de despacho/closeout no existe: `PullDispatchLatch`
   y `bakata_ops_closeout.py pull` no están conectados a ningún workflow.
4. IAM, bucket guards y plantilla de storage necesitan el delta de §2 (otro
   alcance); está verificado mecánicamente contra las llamadas reales del
   consumidor (`docs/host-pull-closeout-iam-delta.json`).
5. `release_host_pull._require_pull_grant` solo acepta el grant extraordinario
   Gen16: el sucesor de un rollback queda reservado pero no instalable hasta
   aceptar `verify_rollback_grant` (§4.2).
6. La ceremonia de claves debe pinnear un observador de evidencia (rol
   `observer`) distinto del propietario y del verificador del install, además de
   las claves de propietario y verificador del rollback.
7. Una creación inicial del ledger no es posible con las guardas de bucket
   propuestas por la rama de cercado (exigen `If-Match` y prohíben
   `If-None-Match`), mientras `append_ledger` crea con `If-None-Match: *` si no
   existe: el ledger debe existir antes del primer cierre (otro alcance).
