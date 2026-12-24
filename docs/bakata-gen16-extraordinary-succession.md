# Bakatá PROD — Sucesión extraordinaria Gen15 → Gen16 (offline)

Estado: **implementación offline, sin ejecución**. Este documento no
autoriza ningún cambio en AWS, IAM, SSM, el host ni el latch real, y no
cambia ningún Deny de S3. La decisión del propietario (2026-12-16) aprueba
la enmienda de garantías con `failed-insufficient-evidence`,
`historical_no_effect=not-established`, `execution_authorized=false` y
`extraordinary-successor-reservation`; aprueba en principio el CAS que
cambia la versión corriente del latch conservando Gen15 por `VersionId`,
pero **no autoriza todavía la ejecución material del CAS**. También
autoriza consultas SSM de solo lectura para recuperar evidencia, sin
`SendCommand` ni sesiones nuevas. El diseño de referencia es
`sol-extraordinary-succession-design.md` (Sol), con los diseños de latch y
Host Agent ya consolidados.

Riesgo residual aceptado: pudo haber un cambio transitorio o un efecto
histórico no observado. Solo se afirma `FAILED` del intento autenticado y
que, bajo cercado continuo, ninguna operación anterior conserva capacidad
de efecto. No se afirma «no hubo swap/rollback», «no se modificaron
datos» ni «Gen14 permaneció intacta durante todo el intervalo».

## 1. Contratos implementados (offline)

| Pieza | Contrato |
|---|---|
| Tercer desenlace | `bakata-control-dispatch-closeout-failed-insufficient-evidence-v1`, `outcome=failed-insufficient-evidence`, `attempt_status=FAILED`, `evidence_status=INSUFFICIENT`, `historical_no_effect=not-established`, `execution_authorized=false`, en la **misma ranura** `dispatch-closeout/<CID15>.json` con `If-None-Match: *`. Sin campos de recibo/éxito ni intervalo histórico probado. Nunca entra al ledger de éxitos (`succeeded-verified` sigue siendo el único proyector). Lectores nuevos discriminan por esquema; un lector que solo conoce éxito v1 rechaza el tercer esquema por esquema. Gen15 conserva bytes, fase `command-recorded`, `VersionId`, admisión consumida e historial. |
| Base irreconstruible | `bakata-control-dispatch-recovery-baseline-decision-v2` (**canónico para decisiones nuevas**; el validador v1 queda solo legible): schema cerrado con pines `L15` (versión/ETag/digest), `send_command_at` AWS-side, `historical_fields_missing`, una entrada por cada una de las 5 fuentes obligatorias de `BASELINE_SOURCES` con `{source,outcome,evidence_key,version_id,sha256,identity,captured_at,interval_start,interval_end,coverage,discard_reason}`, `source_inventory_sha256`, `verifier {subject,key_id,fingerprint,signed_at,signature_b64}` firmado Ed25519 contra clave fijada fuera del expediente, `owner_decision {subject,decision,decided_at,c15_ref}` (en `verify_current_state` ambos pines de `c15_ref` deben ser `null`, porque C15 aún no existe en ese instante; si una llamada directa al latch trajera pines no nulos, el latch exige la clave exacta del closeout y el SHA-256 del resultado canónico coincidente antes de escribir, sin cotejar `version_id` antes del PUT, pues S3 lo asigna al escribir) y `execution_authorized=false`. Toda entrada es **no-PASS**; un `captured_at` posterior al envío solo vale con la etiqueta explícita `coverage=posterior-non-baseline` (inventario, nunca base); `created_at` jamás sustituye a un `captured_at` ausente. `verify_current_state` exige además, por fuente, el blob fijado leído por versión/digest y parseado, y verifica la firma del verificador. Nunca se reescribe una admisión v1, nunca se agrega un preflight retrospectivo y nunca se ofrece el snapshot actual como base histórica. `evaluate` y `_require_baseline` de la PNE no cambian. Ejemplo sintético de solo forma: `infra/ops-control/examples/baseline-decision-v2-synthetic.json`, SHA-256 `05ff1f68547024cc4919df3f4ab3067c73849a64047451e62dcc60713b76ff55` (firma cero de relleno; no es evidencia). |
| Observación de observador firmada | `bakata-control-observer-observation-v1` (`release_observer_evidence.py`): `{session_arn,request_id,captured_at,raw_sha256,payload,subject,key_id,fingerprint,signature_b64}` con verificación Ed25519 inyectable contra claves fijadas fuera del expediente (`pinned_keys["observer"]`). La firma cubre el sobre canónico completo (incluido `subject` y todo el `payload`); una observación genérica puede llevar cualquier forma de payload, pero una que respalde una fila fence v2 debe llevar `closed_by` y `policy_fingerprint` dentro del payload firmado (contrato `FENCE_PAYLOAD_FIELDS`). Sin firma válida o con `raw_sha256` divergente, la evidencia bloquea; no hay booleano libre que la sustituya. |
| Cercado v2, reloj y COI | La fila de fence canónica (`bakata-control-recovery-fence-v2`) exige `closed_by`, `session_arn`, `policy_fingerprint` y `evidence_sha256` validado contra el sobre de observación firmado anterior (misma sesión, dominio y epoch, `subject == closed_by` de la fila, y `closed_by`/`policy_fingerprint` del payload firmado idénticos a los de la fila; su ausencia en un payload genérico bloquea con `evidence-invalid`, sin `KeyError`); las filas booleanas v1 ya no se aceptan al cercar. La autorización del claim v2 exige la firma Ed25519 del propietario sobre el payload del claim (autorización + pin exacto de `L15`) **antes de cualquier escritura**, un ancla de reloj AWS-side (`clock_anchor_*`: fuente, request id, digest, instante) y el registro COI (`requester_id,custodian_ids,implementer_ids,reviewer_ids`); un verificador coincidente con cualquiera de esos sujetos — o con el propietario — es rechazado. El reloj del coordinador nunca retrocede por debajo del ancla ni del último evento. |
| Evidencia actual | `bakata-control-dispatch-recovery-current-evidence-v2` + `evaluate_current_state`: terminalidad SSM del comando de `L15`, identidad/quiescencia del host, Gen14 real (`current`, journal `succeeded` coherente, montajes/runtime efectivos), releases/staging sin restos de Gen15, policy/lock/marcadores/lease, backup/restore/timers, ausencia **versionada** de recibo y cierre, último éxito Gen14, cercado completo y `t_corte` posterior al drenaje. El resumen de cercado ya no son cuatro booleanos: son las filas fence v2 (`closed_by/session_arn/policy_fingerprint/evidence_sha256` por dominio) y el coordinador las coteja campo a campo con las filas durables del evento de cercado. Los instantes se reconcilian como **tres hechos separados** en `time_anchors` — `latch_updated_at` (timestamp escrito por el runner en la fila del latch, no un instante AWS verificado), `send_command_at` (aceptación AWS-side) y `latch_s3_last_modified_at` (LastModified S3) — y ninguno de ellos es por sí solo el corte formal: `t_corte` debe seguir al drenaje y cubrir las tres anclas. Todo PASS conjunto es necesario; cualquier FAIL/INCIERTO bloquea aunque el propietario acepte el riesgo histórico. |
| Manifiestos | `...-extraordinary-manifest-v1` (`kind=cut|revalidation`) en `recovery/<CID15>/manifests/<digest>.json`, direccionados por contenido y fijados por versión/digest. No se recicla el `manifest.json` de la PNE. La reserva exige manifiesto de revalidación posterior al staging separado de Gen16. |
| Concesión | `extraordinary-successor-reservation`, objeto único create-only `recovery/<CID15>/extraordinary-reservation.json`, distinto del `recovery_pin` de la PNE y sin TTL: el vencimiento de la ventana solo impide usarla, nunca libera el recurso. Liga `L15` exacto, `C15` por versión/digest, decisión de base, manifiestos de corte y revalidación, epoch/desafío, ventana, transporte único y el plan completo de Gen16 (run/attempt, CID, nonce, intake por versión/hash, pines CI/BPR/artefacto, preflight). |
| `reserve()` tercera regla | Solo para esa `L15` (generación 15, `command-recorded`, comando conocido): fallo terminal + base irreconstruible decidida + reconciliación actual completa + doble aprobación Ed25519 del mismo payload. Exige preflight (admisión v2 create-only de CID16), evento de intento que consume la concesión **antes** de la única escritura, y CAS `If-Match` con el ETag exacto de `L15` (sin `If-None-Match`, sin comodín, sin refrescar un ETag obsoleto, sin reutilizar el intento fallido). Generación resultante exactamente 16, `phase=reserved`, `command_id=null`, `execution_authorized=false`, nonce/CID/run/attempt/artefacto nuevos y distintos. |
| Cadena del coordinador | `...-claimed → ...-fenced → extraordinary-evidence-verified → released-after-insufficient-evidence → extraordinary-reservation-committed → extraordinary-reserve-attempted → extraordinary-reserved`. El cierre C15 solo no concede nada; el único grant es el evento de reserva; el evento de intento lo consume antes del CAS. Un ACK perdido tras el CAS solo permite confirmar (reconciliar) esa fila reservada, nunca reejecutar el CAS. |
| Nonce del sucesor | Emitido en el lado del dispatcher **antes** de la doble firma: `prepare_extraordinary_reservation` lo genera con CSPRNG (`secrets.token_hex(32)`), lo registra como blob *mint* direccionado por contenido en el expediente y devuelve la reserva ya validada para firmar. Los aprobadores firman ese nonce dentro del payload, pero no lo eligen: `grant` y `require_extraordinary_successor` rechazan cualquier nonce sin su blob *mint* coincidente, aunque ambas firmas sean válidas, y rechazan reutilizar el nonce del predecesor. `reserve()` usa el nonce firmado de la reserva comprometida (no lo reemite en el CAS, porque eso invalidaría ambas firmas; desviación deliberada frente a la vía ordinaria, donde el nonce sí se emite en el CAS). |
| Desafío fresco de cercado | El evento `recovery-fenced` registra un desafío CSPRNG por caso como blob de evidencia referenciado por el evento (`bakata-control-recovery-fence-challenge-v1`). La evidencia actual extraordinaria y las entradas del manifiesto de corte deben llevar exactamente ese desafío; el desafío heredado igual al `correlation_id` (predecible) se rechaza en esta vía. |
| Propietario firmante | En cierre y en reserva se exige `owner.signer_id == authorization.owner_id` de la autorización del *claim*: el coordinador lo comprueba antes de cualquier PUT de cierre, el latch recibe `expected_owner_id` en `closeout_failed_insufficient_evidence` y `_verify_reserve_approvals` lo cruza en la concesión y en la re-verificación previa al CAS. Una clave de propietario fijada pero ajena a la autorización del caso bloquea aunque su firma sea válida. |
| Idempotencia de `verify_current_state` | Reejecutar con las mismas entradas devuelve el resultado idempotente; cualquier diferencia frente a los blobs fijados (decisión de base, evidencia/decisión actual o manifiesto de corte reconstruido) bloquea con `recovery-invalid:evidence-invalid` en lugar de ignorar las entradas. |
| IAM del dispatcher | `bakata-prod-dispatcher.proposed.json` concede además `s3:GetObjectVersion` sobre `dispatch-closeout/recovery/*` (lecturas fijadas del expediente) y `dispatch-history/*` (admisiones fijadas), y `ProveCloseoutAbsence` con `s3:ListBucketVersions`, `s3:max-keys=1` y prefijo `dispatch-closeout/*.json` (`StringLike`, porque el CID es dinámico). Sin cambios a ningún Deny. |

Sucesión y entrega posterior siguen siendo actos separados: reservar
Gen16 no autoriza su envío. La emisión requiere otra autorización, otro
gate del coordinador sobre `L16` confirmada y un solo transporte.

## 2. Doble aprobación Ed25519 (coordinación con A1)

Implementada en `infra/ops-control/release_dual_approval.py` como
**verificación inyectable**: el código productivo no genera claves, no
firma y no contiene material de claves. Sin `cryptography`, sin pin o con
cualquier discrepancia, falla cerrado. Las pruebas usan claves sintéticas
generadas en proceso (solo en tests).

Contrato propuesto para coordinación con A1 — queda como **gap abierto**
su confirmación de custodia y canal de revocación antes de cualquier
ventana:

- Propósitos distintos por acto y por rol, todos firmando el mismo
  payload canónico del acto (digest SHA-256 del JSON canónico):
  - Cierre C15: `extraordinary-gen15-closeout-owner` /
    `extraordinary-gen15-closeout-verifier`. El payload firmado es la
    fila C15 sin los campos `*_signature_b64` (sí incluye identidades,
    `key_id` y fingerprints de ambos firmantes).
  - Reserva Gen16: `extraordinary-gen15-reserve-gen16-owner` /
    `extraordinary-gen15-reserve-gen16-verifier` sobre el payload base
    `extraordinary-gen15-reserve-gen16` (la fila de reserva completa).
  - Mensaje firmado: JSON canónico
    `{domain:"bakata-extraordinary-successor-v1", payload_sha256, purpose, role}`.
- Registro de aprobación cerrado (`bakata-control-extraordinary-approval-v1`):
  `purpose, role, signer_id, key_id, fingerprint, payload_sha256,
  signature_b64, signed_at, execution_authorized=false`. Un campo
  `attestation` hex opaco, una firma de 64 hex, un rol/propósito cruzado,
  una sola firma, o dos firmas de la misma persona o de la misma clave
  (mismo `signer_id` o mismo fingerprint) se rechazan.
- Claves públicas fijadas **fuera** del expediente, del runner y del
  host, suministradas por el adaptador: 
  `{"owner": {key_id: entry}, "verifier": {key_id: entry}}` con
  `entry = {public_key_b64 (32 bytes raw), fingerprint = SHA-256(raw),
  revoked, valid_from, valid_until}`.
- Rotación: se agrega un `key_id` nuevo (solape permitido mientras ambas
  entradas estén vigentes y no revocadas); las aprobaciones nuevas deben
  usar una entrada viva. Revocación: fail-closed — una entrada revocada
  se rechaza siempre, incluso para aprobaciones firmadas antes de revocar,
  y un CAS posterior a la revocación exige aprobaciones frescas. La
  vigencia se comprueba en `signed_at` y en el momento de verificar.
- Nonce del sucesor: lo emite el dispatcher con CSPRNG en
  `prepare_extraordinary_reservation` antes de recoger firmas y queda
  ligado al payload firmado; la concesión exige el blob *mint*
  coincidente en el expediente (§1). El adaptador productivo debe usar
  ese paso y no aceptar un nonce propuesto por los aprobadores.
- A1 debe confirmar: nomenclatura de `key_id`, custodia de las claves privadas,
  canal de publicación de revocaciones al adaptador que fija los pins, y
  solape de rotación. Nada de eso existe aún en provisionamiento real.

## 3. Inventario de cercado (documento; NO ejecutado)

Un único ámbito de exclusión PROD compartido por recuperación ordinaria,
ruta extraordinaria, dispatcher, pull, cierre y custodios, serializado
por el coordinador. Sin TTL ni toma automática: un relevo de coordinador
exige revocación y drenaje de la autoridad anterior, epoch mayor,
evidencias nuevas y acto auditado. Este inventario no se ejecutó; cada
fila exige evidencia futura de exclusión efectiva antes del corte.

| Dominio | Emisores/sesiones a detener | Permisos/políticas afectados (inventario) | Evidencia de exclusión efectiva exigida |
|---|---|---|---|
| Emisores y sesiones de Control | Todas las vías de `SendCommand` a PROD: permiso directo histórico de `BakataReleaseProductionDeploy`, emisor `BakataReleaseProductionExecution`, humanos/break-glass, automatizaciones/asociaciones (State Manager) y rutas delegadas; sesiones SSM incluida reanudación; rutas administrativas capaces de producir efectos; sesiones STS/PKI y roles encadenados con autoridad de envío, proyección pull, publicación, latch o cierre | Trusts y session policies de dispatcher/emisor/intake/cierre/publicador; perímetro que imponga el scope a toda sesión (sin `AssumeRole` directo ni sesión sin límite). Los Deny de `storage-template.json` no se cambian en este PR | Quién cerró qué, política efectiva y huella, inventario de sesiones/identidades/operaciones, alcance y propagación de la revocación, drenaje de actos aceptados antes/durante el corte, correlación con auditoría de aceptación hasta cerrar la propagación. Cancelar un run/comando, cambiar un trust, desactivar un flag o esperar vencimiento **no** acredita drenaje |
| Pull | Grants de efecto nuevos y pendientes; workers que ya leyeron `ready`, perdieron un ACK o no tienen recibo; procesos y trabajos locales | Escritor del slot pull y de claims; sesión de ejecución del host; epoch/secuencia del slot | Slot suspendido por CAS con epoch/secuencia nuevos (o ausencia acreditada de escritores/receptores/entregas si el canal nunca estuvo habilitado: la falta de slot observable no basta), grants/claims verificados, autoridad del epoch anterior invalidada y drenaje real |
| Host y operaciones locales | Agente SSM, Host Agent, wrapper/CLI, BPR, systemd/timers/colas, SSH/consola y mantenimiento privilegiado, stage/install/rollback/restore, backups y todo escritor de política o datos del ámbito | Barrera durable separada de journal/lease/`flock`, cerrada por defecto tras boot si no verifica el epoch; custodia de policy y del registro por release (no relajar la policy global para «hacer pasar» una instalación) | Barrera viva cargada antes de habilitar entradas, cada vía cerrada/suspendida y drenada incluidos hijos, procesos desacoplados, reentregas, colas y sesiones con acceso; `flock` sigue siendo obligatorio pero no persiste tras reboot ni arbitra APIs remotas. **Dependencia vigente:** hasta provisionar Roles Anywhere/PKI con identidad propia del host, toda observación/eliminación en el host sigue dependiendo de la sesión SSM (agente SSM + rol del host vía SSM); el observador del host por canal SSM tiene identidad de rol separada del ejecutor, pero **no es independiente del transporte/sesión SSM** y no debe afirmarse esa independencia mientras dure esa dependencia |
| Publicador, closeout y otros escritores | Ejecutor y publicador fuera del lock (`publish_release_receipt.py` suelta `LOCK_SH` antes del PUT del recibo), procesos/colas/subidas ya iniciadas y sesiones viejas; escritor ordinario de closeout/ledger y caminos `advance`/`reserve` fuera del caso hasta el relevo | Sesión estrecha de `BakataControlProductionCloseout` solo para claim/evidencia/eventos/C15 exactos (sin ledger, latch/history, recibos, SSM ni IAM); restricción efectiva de identidad que deniegue permanentemente publicar `receipts/<CID15>.json` al publicador, incluidas sus sesiones válidas (no se retira al autorizar Gen16) | Drenaje de procesos y fases posteriores al lock, comprobantes de denegación para el recibo antiguo, y reconciliación de cualquier acto ya iniciado como posible ejecución |

Cambios administrativos necesarios **antes** de cualquier ventana
(none ejecutado aquí): fijar los pines reales de `L15` desde fuentes
autenticadas (ETag literal, SHA-256 de bytes, CID/nonce completos, hash
de solicitud, pines intake/admisión, procedencia CI/BPR y
documento/paquete); aprovisionar el store de claves Ed25519 fijado fuera
del expediente y confirmar el contrato con A1; sesión de observador de
solo lectura para SSM/S3 (consultas por canal aislado con allowlist de
consulta exacta, sin `SendCommand` ni sesiones nuevas; originales
restringidos fuera de Git y del portal); ensayo aislado de cercado y de
pérdida de ACK en cada frontera; elección y acreditación de **un** solo
transporte para Gen16; staging separado de Gen16 solo tras C15 y con su
propia autorización, terminado y drenado antes de reservar.

Impacto en la tienda durante la sucesión: solo objetos create-only
nuevos en el bucket de Control (claim/eventos/blobs del stream existente,
manifiestos `manifests/<digest>.json`, `extraordinary-reservation.json`,
C15 en la ranura de cierre, admisión v2 de CID16) y, como máximo, una
nueva versión del latch (generación 16) en el CAS. Sin borrados, sin
tombstones nuevos, sin cambios al ledger, sin cambios a los Deny, sin
tocar Gen14 ni publicar productos/pedidos. L15 sigue legible byte a byte
por su `VersionId`.

Si la ventana falla: mantener las barreras cerradas (el tiempo nunca
abre nada), registrar STOP si hay canal, y reconciliar cada ranura por
versión/digest — un ACK perdido nunca transfiere autoridad. La admisión
de CID16 ya creada queda consumida aunque se pierda el CAS; una
concesión consumida por el evento de intento no se reutiliza; una `L16`
ambigua queda retenida para reconciliación, sin reset a Gen15 ni salto a
Gen17 por esta vía. Solo una nueva decisión dual completa, con
revalidación y reconciliación del staging anterior, podría presentar un
plan distinto con identidad nueva. Si un acto ya iniciado aparece, se
drena y se reconcilia como posible ejecución.

## 4. Precondiciones del expediente final (antes de cualquier escritura real)

1. Pines reales y vigentes de `L15`/`C15` obtenidos de fuentes
   autenticadas y cotejados (lectura corriente vs. lectura por
   `VersionId`); alcance único `production` / cuenta `765761474007` /
   `us-east-1` / `bakata-prod-4gb` / nodo histórico
   `mi-00a0a0f9c8820db5c`; fase `command-recorded` con comando conocido.
2. Matriz firmada de fuentes históricas (§1 de Sol): por fuente,
   versión/digest, origen, intervalo, cobertura comprobada y razón de
   descarte; decisión `baseline=irreconstructible` del propietario ligada
   a `L15` y al expediente. Si queda una fuente razonable por recuperar,
   si hay contradicción material, indicio positivo de efecto de Gen15 u
   otro comando incompatible: STOP y vía PNE ordinaria.
3. Cercado efectivo de §3 acreditado en el mismo epoch, con `t_corte`
   definido **después** del cierre y drenaje de Control y host.
4. Reconciliación actual completa (§3 de Sol) con PASS en terminalidad,
   identidad/quiescencia, Gen14/journal/montajes/runtime, cero restos de
   Gen15, policy/lock/marcadores/lease, backup/restore/datos del ámbito,
   ausencia versionada de recibo y cierre (listado por clave completa,
   `MaxKeys=1`, sin truncamiento ni tombstones) y ledger con Gen14 como
   último éxito. Repetida antes de C15, antes del CAS y antes de emitir.
5. Doble aprobación Ed25519 de C15 (payload fijado) y, después del
   staging separado de Gen16, doble aprobación de la **misma** reserva
   concreta, con claves fijadas fuera del expediente y propósitos
   separados. En ambos actos, `owner.signer_id` debe ser exactamente el
   `authorization.owner_id` del *claim*, y el nonce de la reserva debe
   ser el emitido por el dispatcher (`prepare_extraordinary_reservation`)
   antes de firmar (§1). La evidencia actual y el manifiesto de corte
   deben llevar el desafío fresco registrado por el cercado. Sin staging
   atribuible y drenado, e intake de Gen16 create-only fijado por
   versión/hash, no hay reserva.
6. CAS: un solo intento HTTP por escritura condicional
   (`total_max_attempts=1`), evento de intento que consume la concesión
   tras la admisión v2 y antes del PUT, `If-Match` del ETag exacto de
   `L15`. Respuesta con `VersionId`/ETag nuevos y checksum verificados;
   Gen15 releído byte a byte por su versión original.

## 5. Gaps declarados

- Ningún pin real de `L15`, ninguna evidencia viva, ningún cercado real y
  ningún staging de Gen16 existen en este PR: todo es contrato offline
  con fixtures sintéticas.
- Las claves Ed25519 de propietario/verificador no están aprovisionadas
  ni custodiadas; el contrato de rotación/revocación con A1 (§2) está
  documentado pero no confirmado ni ejercitado en entorno autorizado.
- La barrera durable del host, el cercado IAM efectivo y la ausencia de
  escritores alternos deben acreditarse en ensayo aislado autorizado;
  un fake o `SimulatePrincipalPolicy` no acredita el corte.
- El transporte de Gen16 (SSM de emergencia vs. pull) no está elegido ni
  acreditado; el contrato lo fija como campo único de la reserva.
- Full CI del SHA exacto y revisión independiente de pines, carreras e
  IAM efectivo siguen siendo obligatorios antes de integrar/desplegar.
  La autorización de despliegue de Gen16 es un acto separado posterior a
  la reserva.
- **Supersesión del claim (riesgo DoS aceptado en este incremento):** la
  ranura `claim.json` es create-only e inmutable; un segundo claim —incluso
  con epoch mayor y firma válida— bloquea con conflicto y no sustituye al
  primero (hay test negativo). Un primer claim firmado erróneo puede, por
  tanto, inmovilizar el CID hasta intervención del propietario fuera de
  esta vía; la reasignación de epoch existente opera en la fase de
  cercado (revocación + drenaje), no resucita un claim distinto. Se acepta
  ese riesgo de denegación acotado a un único CID ya retenido.
- **Protección de GitHub (precondición, no cambiada aquí):** que el
  entorno `production` exija required reviewers y prevent self-review
  para el job protegido que puede brokerar roles no está verificado en
  este repositorio (la propuesta `bakata-release-identity` registra hoy
  `prevent_self_review=false`). Habilitarlo y verificarlo en los ajustes
  de GitHub es precondición del propietario/A1 antes de cualquier ventana.
- **Broker/allowlist del observador SSM:** pendiente. IAM no acota
  `GetCommandInvocation` por comando (ver §6); sin broker con allowlist
  de la consulta exacta, el riesgo `Resource: "*"` queda abierto aunque
  la propuesta por defecto sea solo-lectura.
- Los diseños citados en §7/Anexo **no están versionados en este
  repositorio**: viven fuera de Git y solo se fijan por digest en el
  anexo; el propietario debe archivarlos en un lugar durable.

## 6. Hardening operativo Gen16 (incremento offline F1–F18)

Sin push/PR, sin AWS/SSM/PROD/latch, sin IAM real ni claves reales, sin
cambios a ningún Deny y sin borrar historia. Todo es contrato offline con
tests negativos por hallazgo (`scripts/test_bakata_ops_gen16_hardening.py`
más las suites existentes actualizadas).

| Hallazgos | Cierre offline |
|---|---|
| F1/F14/F16 — baseline firmable | Schema v2 cerrado de §1: pines `L15`, 5 fuentes obligatorias con blob fijado por `evidence_key/version_id/sha256`, `source_inventory_sha256`, verificador firmado (clave fijada fuera del expediente) y decisión del propietario desligada de la ejecución. `verify_current_state` exige una entrada no-PASS por fuente con blob parseado. Ejemplo sintético fijado por SHA-256 (§1) y anexo de diseños (abajo). |
| F2 — evidencia firmada | `bakata-control-observer-observation-v1` con verificación inyectable; la fila fence v2 exige `closed_by/session_arn/policy_fingerprint/evidence_sha256` contra el sobre, con cotejo de `subject == closed_by` y de `closed_by`/`policy_fingerprint` firmados en el payload contra la fila. Tests negativos: evidencia fabricada sin firma válida, `closed_by` manipulado con sobre válido, `policy_fingerprint` manipulado y payload genérico sin esos campos bloquean el cercado con `evidence-invalid` y el estado sigue `recovery-claimed`. |
| F3/F10 — separación efectiva | El verificador deja de compartir el rol escritor: propuesta de rol separado solo-lectura `BakataControlGen15VerifierObserver` (propuesto, no creado); su identidad no concede escritura alguna y la permissions boundary deniega además las acciones de escritura enumeradas (no una denegación absoluta de toda escritura imaginable); su política de identidad ya es solo-lectura **sin** session policy (la sesión solo estrecha por caso, no sostiene la denegación). Trusts con `aws:MultiFactorAuthPresent=true` en adaptador/verificador/sucesión. La protección de GitHub (required reviewers / prevent self-review) queda documentada como precondición en §5, no cambiada. |
| F4 — observador SSM | ARN corregido a `arn:aws:ssm:us-east-1:765761474007:document/Bakata-Prod-Staging-Observe` (el anterior omitía la cuenta y no debe provisionarse). Propuestas separadas: `BakataReleaseProductionObserverFollow` (solo `GetCommandInvocation`, **concedida por defecto**) y `BakataReleaseProductionStagingObserve` (solo `SendCommand` al documento/nodo fijados, `granted_by_default=false`); trust desde el job protegido del dispatcher, distinto de ambos emisores, con condiciones de región y de broker por workflow-ref. El dispatch asume los dos roles por separado y el binding v2 fija ambos. Riesgo abierto y declarado: `GetCommandInvocation` no admite scope por recurso en IAM (`Resource: "*"` acotado por región) y el broker/allowlist de la consulta exacta sigue pendiente. |
| F5 — lectura fijada del latch | `s3:GetObjectVersion` sobre `dispatch-latch.json` con `Null s3:VersionId=false` en las sesiones de adaptador y verificador; `DispatchLatch.inspect_version/current_matches_version` y el coordinador cotejan lectura corriente vs. lectura por `VersionId` (fila, ETag y versión idénticos) antes de aceptar el pin. |
| F6/F8/F17/F18 — claim, COI, reloj | Firma Ed25519 del propietario sobre el payload del claim verificada **antes de escribir** (verificador inyectable, `key_id`/huella fijados fuera); sin firma, el claim no llega a almacenamiento. Supersesión: bloqueada en este incremento (riesgo DoS aceptado en §5, con test). COI registrado en la autorización v2 y rechazo del verificador coincidente con requester/custodio/implementador/revisor en `verify`, `verify_current_state`, cierre y reserva. Ancla temporal AWS-side independiente en la autorización y en `time_anchors` (§1): se rechaza un `now` anterior a la última evidencia AWS-side. |
| F7 — CLI | `scripts/bakata_ops_recovery.py` gana `verify-current-state`, `prepare-extraordinary-reservation`, `require-extraordinary-successor` y `close-insufficient-evidence` con clientes inyectados; sin adaptador autenticado (ni claves fijadas donde aplican) sale con código 2 antes de asumir nada. `claim`/`fence` de la CLI exigen firma, ancla, COI y campos fence v2. |
| F9 — ausencia exacta | Las propuestas de ausencia versionada exigen `Null` para delimiter/key-marker/version-id-marker/start-after = `"true"` y `NumericEquals s3:max-keys="1"`; el validador rechaza `max-keys=0/2`, delimiter/markers presentes y guardas ausentes. |
| F11/F15 — host y lenguaje de corte | El host sigue dependiendo de la sesión SSM hasta Roles Anywhere/PKI (§3): ninguna afirmación de independencia del transporte SSM. El lenguaje de corte queda corregido: el `updated_at` del runner no es un instante AWS verificado y no es el corte formal; las tres anclas se reconcilian por separado (§1). |
| F12 — evidencia del propietario | `scripts/gen16-owner-evidence.ps1`: script revisable de **solo lectura** (perfil dedicado obligatorio y distinto de `default`, códigos de salida nativos comprobados, `--no-paginate` salvo el lookup paginado de CloudTrail para los dos eventos fijos, metadatos + cuerpo, separación `restricted/`/`shared/`, `SHA256SUMS.txt` + manifiesto; `sts get-caller-identity` sin `--account`, `s3api get-object`/`list-object-versions` con `--expected-bucket-owner` —y `--max-keys 1` en listados—, SSM con `Key=InstanceIds,Values=…`, validados por allowlist por operación en test). No se ejecutó en este incremento; ningún verbo mutante de AWS aparece en el fichero. |

Gaps reales que quedan fuera de este incremento (precondiciones del
propietario/A1, no inventadas aquí): identidades humanas y claves
Ed25519 reales con custodia fuera del expediente; IAM efectivo
provisionado y validado en entorno autorizado (los roles nuevos son
propuestas no creadas); protección de GitHub `production`; broker/
allowlist del observador SSM; supersesión de claim (§5).

## Anexo A — diseños citados fijados por digest

Los siguientes diseños **no están versionados en este repositorio** ni
existen en este árbol de trabajo; se citan por su ruta externa y se fijan
por SHA-256 del contenido observado al preparar este incremento para que
cualquier deriva sea detectable. No se ha movido ningún fichero.

| Diseño (ruta externa) | SHA-256 |
|---|---|
| `%TEMP%/opencode/gen15-recovery-design/sol-extraordinary-succession-design.md` | `7274033f3c587ae4a8ea5d2653b3e2dda2b9667f52107fa7659d5d6da3d6c711` |
| `%TEMP%/opencode/gen15-recovery-design/sol-latch-recovery-design.md` | `d148d8b2b3511bd55243c274afa3de117a70b2b226a735f4494d3e53a63140a7` |
| `%TEMP%/opencode/gen15-recovery-design/subq-test-plan.md` | `e4933a00dd4eb2f2505e27712a7b4f6996e8b7e75e7b326ca7c465bf5b56b342` |

Ejemplo sintético baseline v2 (solo forma, sin evidencia real):
`infra/ops-control/examples/baseline-decision-v2-synthetic.json`,
SHA-256 `05ff1f68547024cc4919df3f4ab3067c73849a64047451e62dcc60713b76ff55`.
