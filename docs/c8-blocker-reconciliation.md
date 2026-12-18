# Conciliación de bloqueantes de C8 contra `14be6b07` y los bloques CS-1B

> **Superado en parte por** `docs/c8-installed-evidence-and-bc-status.md`: BC-4 y BC-5 resueltos; E-1…E-8 instalados (no activados).

Estado: **documento de conciliación (solo lectura y pruebas offline). No autoriza
ni ejecuta mutaciones. No acredita C8, no ratifica `C8-AMD-1` ni ninguna DS.**
Fecha de verificación: 2026-12-18. Rama `feat/broker-a12-procedures`
(HEAD de partida `d0da0f78`, que contiene el código de `14be6b07`).
Sin AWS, SSM, BAB ni BBR en esta tarea.

## 0. Resultado en seis líneas

1. De los bloqueantes que `d0da0f78` §6.2 atribuía al código, **uno está
   cerrado** (sucesor de rollback instalable, `6f4e8432`) y **uno parece
   parcialmente obsoleto** (la reserva sí lleva `transport`). **Quedan abiertos
   tres de código** (adaptador productivo, `recover()`, rol de closeout) más uno
   nuevo que descubre esta conciliación (host/bucket fijados en código).
2. El repositorio **no contiene** acta, ARN real, readback ni registro de
   ejecución de ningún bloque CS-1B. Todo lo que hay es **desarrollado y
   validado offline**; **ningún componente consta como instalado ni activado**.
   Si esos bloques se cerraron fuera del repositorio, hay que aportar la
   evidencia (ruta, hash o acta) para reclasificarlos; este documento no los da
   por instalados sin ella.
3. Las ramas de acreditación (`fix/cs-1b-3i-procedure` `5c7fb8dd`,
   `feat/cs1b4-latch-addendum` `3ca691c9`) **no son ancestro** de este HEAD:
   están sin integrar en la línea del candidato.
4. Lo que depende del propietario (decisiones y autorizaciones) es la mayor parte
   de lo restante; el código restante es acotado (§5.1).
5. La instancia Lightsail desechable **no es indispensable hoy**; lo será solo
   para ensayar A-12/C8 (§6). No se crea.
6. Corrección a `d0da0f78`: su §6.2 mezcla hallazgos de un documento anterior a
   `6f4e8432` (§3).

## 1. Método y límites

- Lectura de código y documentos con `git show <sha>:<ruta>` para las ramas no
  integradas, citando rama y SHA.
- Pruebas ejecutadas **aquí** (checkout con el código de `14be6b07`), offline,
  con `PYTHONDONTWRITEBYTECODE=1`; resultados en §2.
- No se ejecutó la prueba `scripts/test_bci_host_agent_latch_addendum.py`: vive
  solo en `3ca691c9` y esta tarea no cambia de rama.
- El Full CI `a3336671`/`14be6b07` (run `50309840182`) se **cita** del dossier;
  no se reverificó con `gh` en esta tarea.
- Numeración CS-1B: el documento `block-1b-change-sets.md` de `5c7fb8dd` define
  CS-1B-1 (anchor deshabilitado), -2 (perfil), -3 (rol broker), -4 (trusts
  destino) y -5 (custodia host). La denominación de la solicitud (1B-2a, 1B-2b,
  3, 3i, 4) no coincide exactamente; se usa la de los documentos del repositorio
  y se anota la equivalencia aproximada en la tabla.

Definiciones:

| Estado | Significa |
|---|---|
| Desarrollado | Existe el código o documento (SHA/fichero) |
| Validado | Pruebas offline pasan; **no** acredita AWS real |
| Instalado | Existe en el destino real, con evidencia (ARN, readback, acta) |
| Activado | Instalado y en uso/autorizando efectos |
| Pendiente | No existe, o no hay evidencia |

## 2. Evidencia de pruebas offline (esta tarea)

Ejecutadas en este checkout (código de `14be6b07`), todas **OK**:

| Suite | Resultado |
|---|---|
| `test_bakata_ops_host_pull` | 62 OK |
| `test_bakata_ops_closeout_pull` | 53 OK |
| `test_bakata_ops_closeout_pull_review` | 25 OK |
| `test_bakata_ops_release_ledger` | 124 OK |
| `test_bakata_ops_receipt_admission` | 61 OK |
| `test_bci_host_pull_e2e` | 25 OK |
| `test_bci_host_pull_e2e_rollback` | 47 OK (2 omitidas) |
| `test_bci_host_pull_e2e_integral` | 25 OK (2 omitidas) |
| `test_bci_host_agent_ed25519` | 67 OK |
| `test_bci_host_agent_release_policy` | 8 OK |
| `test_bci_host_agent_sts_broker` | 97 OK (15 omitidas por plataforma) |
| `test_bci_host_agent_install` | 47 OK |
| `test_bci_host_agent_pollsignal` | 82 OK (11 omitidas) |
| `test_bci_host_agent_session_policy` | 23 OK |
| `test_bci_host_agent_package` | 69 OK (6 omitidas) |
| `test_bci_host_agent` | 193 OK (10 omitidas) |
| `test_bci_host_agent_signal_gate` (vía `discover`) | 9 OK (3 omitidas) |
| `test_bci_host_agent_a12` | 9 OK |
| `test_bci_host_agent_iam` | 37 OK |
| `test_bci_host_agent_bucket_guards` | 22 OK |
| `test_bci_release_recovery_iam` | 40 OK |

Notas: la invocación `-m unittest scripts.test_bci_host_agent_signal_gate`
falla por la ruta de importación del propio módulo (artefacto del lanzador, no
de la prueba); con `discover -s scripts` pasa. Las omisiones son de plataforma
(Windows). Estas pruebas **no sustituyen** el Full CI del SHA exacto.

## 3. Conciliación de los bloqueantes de `d0da0f78` §6.2

| # | Bloqueante reportado | Situación verificada | Estado | Tipo | Evidencia |
|---|---|---|---|---|---|
| 1 | Adaptador productivo de despacho/closeout inexistente | **Sigue abierto.** Los workflows solo listan los ficheros como filtros de rutas de `ops-control-validation.yml`; ninguno despacha ni cierra | Pendiente | Código | `.github/workflows/ops-control-validation.yml:33-44,74-80` |
| 2 | El Host no llama `recover()`; nada limpia `reconciliation-required` | **Sigue abierto.** `recover` solo existe en `scripts/bakata_prod_release_executor.py:344`, no en `infra/host-agent`; el journal define `reconciliation-required` terminal | Pendiente | Código | `infra/host-agent/host_agent_install.py:87-96` |
| 3 | `_require_pull_grant` solo acepta Gen16; el sucesor de rollback no es instalable | **Cerrado en código.** `_require_pull_grant(..., rollback_grant=None)` reabre el predecesor con `verify_rollback_grant`; `6f4e8432` es ancestro de `14be6b07` y posterior (08:47) al documento que lo reportaba (`d2bdfff0`, 08:36) | Validado (offline) | Obsoleto | `infra/ops-control/release_host_pull.py:729-740,792-816`; `test_bci_host_pull_e2e_rollback` 47 OK |
| 4 | Creación inicial del ledger imposible con las guardas | **No concluyente.** `storage-template.json` solo deniega `If-None-Match` distinto de `*` (`DenyInvalidLedgerCreate`), luego la creación con `*` está permitida; las guardas de la rama de cercado a las que alude el closeout no se pudieron contrastar aquí | Pendiente de verificar | Código/AWS | `infra/ops-control/storage-template.json:722-735`; closeout §7.7 |
| 5 | `BakataControlProductionCloseout` confía en SSO CodexAdmin | **Sigue abierto, con matiz.** La propuesta tiene `trust_policy: null` y `activation:false`: la confianza no está definida. Existe además propuesta de broker de sesiones pull (Lambda) también `activation:false` | Desarrollado (propuesta) | Código + autorización | `infra/iam/bakata-prod-closeout.proposed.json:4-9`; `infra/iam/bakata-control-pull-session-broker.proposed.json` |
| 6 | Delta IAM de closeout | Existe el delta verificado mecánicamente; **no aplicado** | Desarrollado | Autorización/AWS | `docs/host-pull-closeout-iam-delta.json` (cita `d2bdfff0`) |
| 7 | La reserva no lleva `transport` | **Parcialmente obsoleto.** La reserva del coordinador sí se exige `transport == "host-pull"`. El latch v1 sigue sin `transport` (lo dice el docstring), así que la exclusión de SSM **en el latch** no es estructural | Validado (reserva) / Pendiente (latch) | Código | `release_host_pull.py:751,809,1226` |
| 8 | Broker: dictamen detenido; D-1, D-4, D-9, D-11, D-13, D-15, D-17, D-18 pendientes | Sin cambio en el repositorio; los `proposed.json` siguen citando «interim design … pending» | Pendiente | Propietario | `5c7fb8dd:infra/host-agent/bakata-host-agent-broker.proposed.json:10` |
| 9 | PKI, helper, perfiles y claves no aprovisionados | La ceremonia offline y la firma del registro están **desarrolladas** (`3ee6da0d`, `de7c05a0`, `5879dd34`); el procedimiento 3i fija huella y CN del leaf. **No hay acta de instalación** | Desarrollado/Validado; Instalado = sin evidencia | AWS + propietario | `5c7fb8dd:docs/cs-1b-3i-host-install.md` |
| 10 | Sandbox no designado | Sin cambio | Pendiente | Propietario | `d0da0f78` §5 |
| 11 | Entorno GitHub `production` (reviewers/self-review) | No verificable sin `gh`; el expediente lo da «ausente» y BCO-08e «capturado» (inconsistente) | Pendiente de verificar | Propietario/GitHub | expediente línea 258 |
| 12 | A-0…A-12, Full CI exacto, revisión independiente, piloto 7 días | Ninguno ejecutado | Pendiente | Propietario + AWS | runbook §3.6 |
| 13 | C8 sin acreditar; OD sin respuesta; RT-8 | Se mantiene. Las OD-1…OD-8 están confirmadas **como estructura**, no resueltas | Pendiente | Propietario | `d0da0f78` §2 |
| 14 | Observador de evidencia (`observer`) pinneado en la ceremonia | No verificado en esta tarea | Pendiente de verificar | Código/propietario | closeout §7.6 |
| N1 | **Nuevo:** host, cuenta y bucket están fijados en código | `HOST_ID="bakata-prod-4gb"` (`host_agent_iam.py:33`), `ACCOUNT`, `REGION`, `BUCKET` (`host_agent_slot.py:24-27`); la identidad valida contra esas constantes (`host_agent_iam.py:266-270`). No hay anulación por entorno | Pendiente | Código | ver §5.1 |

## 4. Componentes: estado y responsable

La columna «Instalado» exige evidencia en destino real; **ninguna fila la tiene
en el repositorio**.

| Componente | Desarrollado | Validado | Instalado | Activado | Evidencia | Depende de |
|---|---|---|---|---|---|---|
| Full CI `a3336671` / `14be6b07` | Sí | Sí (citado) | n/a | n/a | `a3336671` y `14be6b07` son ancestros de HEAD; run `50309840182` según dossier, sin reverificar | Desarrollo (repetir para el SHA final) |
| CS-1B-1 Trust Anchor | Sí (propuesta) | Sí (JSON válido) | **Sin evidencia** | No | `5c7fb8dd:docs/block-1b-change-sets.md`; «Ningún ARN real de anchor/perfil se conoce todavía» | AWS + propietario |
| CS-1B-2a rol broker | Sí (propuesta) | Sí (97 OK) | **Sin evidencia** | No | `bakata-host-agent-broker.proposed.json` (`activation:false`) | AWS + propietario |
| CS-1B-2b roles destino | Sí (`a9d43140`, `docs/cs-1b-2b-role-contracts.md`) | Sí (offline) | **Sin evidencia** | No | «Preparación offline… no autoriza ni ejecuta mutaciones» | AWS + propietario |
| CS-1B-2 perfil | Sí (propuesta) | Sí (offline) | **Sin evidencia** | No | `block-1b-change-sets.md` | AWS + propietario |
| CS-1B-3 PKI (ceremonia, registro firmado) | Sí (`3ee6da0d`, `de7c05a0`, `5879dd34`) | Sí (Ed25519 67 OK) | **Sin evidencia** | No | `scripts/offline_key_ceremony.py`, `offline_registry_sign.py` | Propietario (custodia offline) |
| CS-1B-3i PKI en host | Sí (`6f8453e1`…`5c7fb8dd`) | Parcial (procedimiento) | **Sin evidencia** (sin acta) | No | `cs-1b-3i-host-install.md` y `cs-1b-3i-run.ps1`; CERO SSM | Propietario + host |
| CS-1B-4 addendum latch | Sí (`3ca691c9`) | No ejecutado aquí | **Sin evidencia** | No | `docs/cs-1b-4-latch-addendum.md`, `infra/iam/*latch-addendum*.proposed.json` | AWS + propietario |
| Admisión v2 de recibos | Sí (`5f4ef5f7`, `e5e5fbcf`, `b1435a21`) | Sí (61 OK) | Sin evidencia de despliegue | No | `test_bakata_ops_receipt_admission` | Desarrollo/AWS |
| Dispatch host-pull y latch | Sí (`d6cebf1d`, `1627279e`) | Sí (62 OK) | **No** | No | `release_host_pull.py`, `release_dispatch_latch.py` | Desarrollo (adaptador) |
| Closeout pull y rollback | Sí (`c88f5267`, `d2bdfff0`, `6f4e8432`) | Sí (53 + 25 + 47 OK) | **No** | No | `release_pull_closeout.py`, `bakata_ops_closeout.py` | Desarrollo + AWS |
| Rol de closeout | Propuesta con `trust_policy: null` | n/a | No | No | `bakata-prod-closeout.proposed.json` | Desarrollo + propietario |
| E2E | Sí (offline: `979d595a`, `2a76fece`) | Sí (25 + 47 + 25 OK) | n/a | n/a | suites `test_bci_host_pull_e2e*` | Solo cubre offline; el E2E real depende de AWS y propietario |
| Recuperación (`recover()` en Host) | No | n/a | No | No | grep sin resultados en `infra/host-agent` | Desarrollo |

Equivalencia con la numeración de la solicitud (aproximada): «rol broker» =
CS-1B-3 del documento; «roles destino» = CS-1B-2b / CS-1B-4 del documento;
«perfil» = CS-1B-2; «Trust Anchor» = CS-1B-1; «PKI instalada» = CS-1B-5 y 3i;
«addendum latch» = rama `feat/cs1b4-latch-addendum`.

## 5. Bloqueantes reales restantes

### 5.1 De código (desarrollo)

| ID | Pieza | Nota |
|---|---|---|
| BC-1 | Adaptador productivo de despacho/closeout conectado a un workflow | `PullDispatchLatch` y `bakata_ops_closeout.py pull` no están cableados |
| BC-2 | `recover()` en el Host y herramienta que limpie `reconciliation-required` | Hoy solo hay procedimiento manual con acta |
| BC-3 | Definir la confianza del rol de closeout (sustituir CodexAdmin por broker) | `trust_policy: null` |
| BC-4 | Parametrizar host/cuenta/bucket para un sandbox con aislamiento propio | Sin esto, un sandbox AWS reutilizaría el host, bucket e identidad de PROD o exigiría editar constantes; es un riesgo de aislamiento (RT-1/RT-5) |
| BC-5 | Confirmar la creación inicial del ledger contra las guardas reales | Resultado actual no concluyente |
| BC-6 | `transport` estructural en el latch (si se quiere cerrar la exclusión de SSM por diseño) | Decisión de diseño; hoy es control operativo en el latch |
| BC-7 | Pinnear el rol `observer` en la ceremonia | No verificado |
| BC-8 | Integrar `5c7fb8dd` y `3ca691c9` en una línea con Full CI del SHA exacto | Hoy no están en el HEAD |

### 5.2 De autorización o decisión (propietario / acciones AWS)

| ID | Pieza | Responsable |
|---|---|---|
| BA-1 | Responder OD-1…OD-8 (hoy solo confirmadas como estructura) | Propietario |
| BA-2 | Ratificar o no `C8-AMD-1` y DS-1…DS-7 | Propietario |
| BA-3 | Dictamen del broker y decisiones D-1, D-4, D-9, D-11, D-13, D-15, D-17, D-18 | Propietario |
| BA-4 | Designar sandbox y su aislamiento AWS | Propietario |
| BA-5 | Aplicar el delta IAM/guardas/storage de closeout | Propietario autoriza; AWS ejecuta |
| BA-6 | Crear/habilitar anchor, perfil y roles (CS-1B) **o aportar evidencia de que ya existen** | Propietario autoriza; AWS ejecuta |
| BA-7 | Instalar PKI en host (3i) **o aportar el acta** | Propietario |
| BA-8 | Entorno GitHub `production` con reviewers y prevent-self-review | Propietario/GitHub |
| BA-9 | A-0…A-12, revisión independiente, piloto de 7 días y Full CI del SHA exacto | Propietario + desarrollo |
| BA-10 | Evaluar RT-8 y aceptar riesgos residuales | Propietario |

La separación importa: **ninguno de BA-1…BA-10 se resuelve con código**, y
ninguno de BC-1…BC-8 requiere autorización AWS para desarrollarse y probarse
offline.

## 6. Instancia Lightsail desechable

**Conclusión: no es indispensable ahora y no se crea.** Será indispensable solo
para los ensayos A-12/C8 que `d0da0f78` §5.4 identifica: regla de firewall `/32`,
bloqueo y restauración (RC-4, RC-5), agente SSM registrado y snapshot. Para AE-1
(unidades instaladas e inertes) basta un clon desechable de WSL Ubuntu-24.04
(sin root/chrony verificados).

### 6.1 Por qué no ahora

1. Los ensayos exigen primero BC-4 (parametrización) y BC-1…BC-3; sin ellos la
   instancia no tendría qué ensayar de forma aislada.
2. Sin BA-1/BA-4 no hay sandbox designado ni aislamiento AWS definido.
3. El riesgo de ensayar RC-5 (bloqueo deliberado) en PROD es inaceptable; por eso
   la instancia será necesaria **más adelante**, no hoy.

### 6.2 Coste estimado (**estimación no verificada**)

Precios de lista leídos hoy en la página pública de Lightsail (sin impuestos;
unidades de snapshot a confirmar):

| Concepto | Dato público | Estimación |
|---|---|---|
| Plan Linux 4 GB / 2 vCPU / 80 GB | USD 24/mes | ≈ USD 0,033/h si se factura por hora (base 720 h; **no verificado**) |
| Plan Linux 2 GB / 60 GB | USD 12/mes | ≈ USD 0,017/h |
| Snapshot (instancia/disco) | «USD 0,05» en la página (unidad GB-mes **a confirmar**) | 80 GB ≈ USD 4/mes si se conserva |
| Transferencia incluida | 4 TB en el plan de 4 GB | Sin coste previsto |

Duración prevista (**estimación, no derivada del repositorio**): una sesión de
ensayo de 4-6 h por ventana, con 2-3 sesiones; instancia destruida al cierre de
cada sesión, snapshot conservado solo si el propietario lo pide.
Coste orientativo: **< USD 5** de cómputo para todo el ensayo, más snapshot si se
conserva. No incluye bucket/roles de sandbox (coste esperado despreciable, sin
cifra). La cifra de C7 (matriz línea 36) no se interpreta: su separador decimal
es ambiguo.

### 6.3 Condiciones antes de crearla

1. BC-4 resuelto y aislamiento AWS elegido (BA-4).
2. Autorización escrita del propietario con coste y duración aceptados.
3. Nombre, región, etiquetas, destrucción obligatoria y comprobación de que no
   hay recursos residuales.
4. Ninguna credencial ni identidad de PROD en la instancia.

## 7. Qué NO hace este documento

- No declara C8 acreditado ni ratifica `C8-AMD-1`, DS ni OD.
- No marca como instalado o activado ningún componente sin evidencia.
- No crea la instancia Lightsail ni ningún recurso, ni usa AWS/SSM/BAB/BBR.
- No sustituye el Full CI del SHA exacto ni la revisión independiente.
- No simula un suplente humano.

## 8. Fuentes

`docs/c8-final-single-owner-proposal.md` (§5, §6.2), `docs/host-pull-closeout-and-recovery.md`
(§3, §7), `docs/host-agent-pull-dependency-matrix.md`; ramas
`fix/cs-1b-3i-procedure` (`5c7fb8dd`) y `feat/cs1b4-latch-addendum` (`3ca691c9`);
código en `infra/ops-control/` e `infra/host-agent/`; pruebas de §2.
