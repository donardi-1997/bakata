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
| Base irreconstruible | `bakata-control-dispatch-recovery-baseline-decision-v1`: decisión cerrada del verificador con campos históricos ausentes y disposición de cada fuente revisada, ligada a `L15` por versión/ETag/digest. Nunca se reescribe una admisión v1, nunca se agrega un preflight retrospectivo y nunca se ofrece el snapshot actual como base histórica. `evaluate` y `_require_baseline` de la PNE no cambian. |
| Evidencia actual | `bakata-control-dispatch-recovery-current-evidence-v1` + `evaluate_current_state`: terminalidad SSM del comando de `L15`, identidad/quiescencia del host, Gen14 real (`current`, journal `succeeded` coherente, montajes/runtime efectivos), releases/staging sin restos de Gen15, policy/lock/marcadores/lease, backup/restore/timers, ausencia **versionada** de recibo y cierre, último éxito Gen14, cercado completo y `t_corte` posterior al drenaje. Todo PASS conjunto es necesario; cualquier FAIL/INCIERTO bloquea aunque el propietario acepte el riesgo histórico. |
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
| Host y operaciones locales | Agente SSM, Host Agent, wrapper/CLI, BPR, systemd/timers/colas, SSH/consola y mantenimiento privilegiado, stage/install/rollback/restore, backups y todo escritor de política o datos del ámbito | Barrera durable separada de journal/lease/`flock`, cerrada por defecto tras boot si no verifica el epoch; custodia de policy y del registro por release (no relajar la policy global para «hacer pasar» una instalación) | Barrera viva cargada antes de habilitar entradas, cada vía cerrada/suspendida y drenada incluidos hijos, procesos desacoplados, reentregas, colas y sesiones con acceso; `flock` sigue siendo obligatorio pero no persiste tras reboot ni arbitra APIs remotas |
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
