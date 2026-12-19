# Evidencia de lo instalado y estado de BC-1…BC-8 (instalado ≠ activado)

Estado: **registro de evidencia y conciliación. No autoriza ni ejecuta nada.**
No declara C8 acreditado ni ratifica `C8-AMD-1`, DS u OD. Sustituye, en lo que
contradiga, a `docs/c8-blocker-reconciliation.md` (`cfbdf279`), que clasificaba
estos componentes como «sin evidencia de instalación»: esa clasificación se
basaba solo en el repositorio. Esta operación aporta la evidencia de instalación
que el repositorio no contenía.
Fecha: 2026-12-18. Cuenta `765761474007`, región `us-east-1`.

## 0. Resultado

1. **Instalado y verificado en la operación** (§2): trust anchor, roles broker y
   destino, perfil, PKI del broker en el host y addendum `HostAgentInstallLatch`.
2. **Nada de eso está activado**: anchor y perfil siguen `enabled=false`, no hay
   unidades ni servicio del broker, A-12 no se ha ejecutado y C8 no está
   acreditado (§3).
3. **BC-4 resuelto** en `f28c3ca8` (§4); el comportamiento de PROD por defecto no
   cambia.
4. **Hallazgo Q-1**: lo instalado lleva identidad PROD; el sandbox necesita su
   propio conjunto (§5).

## 1. Procedencia y alcance de la evidencia

- Los valores de §2 proceden de los **readbacks de la operación** que el
  operador reporta como instalados y verificados. Esta rama **no tiene acceso a
  AWS** y no los releyó: se registran como evidencia declarada, con el artefacto
  de readback que debe adjuntarse al acta.
- Cada fila se contrastó **offline** con el contrato del repositorio (columna
  «Contrato»); eso comprueba coherencia, no existencia en AWS.

## 2. Componentes instalados (evidencia)

| # | Componente | Valor registrado | Estado | Contrato en el repositorio | Readback a adjuntar |
|---|---|---|---|---|---|
| E-1 | Trust Anchor | `arn:aws:rolesanywhere:us-east-1:765761474007:trust-anchor/9a2adb76-79b6-4acc-9c6b-c2ce7d500645` | `enabled=false` | CS-1B-1: anchor deshabilitado (`5c7fb8dd:docs/block-1b-change-sets.md`) | `rolesanywhere get-trust-anchor` |
| E-2 | Rol broker | `BakataHostAgentBroker` | instalado | `host_agent_credentials.BROKER_EMITTER_ROLE_ARN` | `iam get-role` + inline |
| E-3 | Rol destino poller | `BakataHostAgentPoller`, trust solo broker, 3600 s | instalado | `host_agent_iam.ROLE_MAX_SESSION_SECONDS = 3600` | `iam get-role` |
| E-4 | Rol destino ejecutor | `BakataHostAgentExecutor`, trust solo broker, 3600 s | instalado | ídem | `iam get-role` |
| E-5 | Perfil | `arn:aws:rolesanywhere:us-east-1:765761474007:profile/2d20c3d0-b9e8-40e4-88b2-edaee0ba5049`, 900 s, solo broker | `enabled=false` | `SESSION_SECONDS = 900`; `enabled_proposed` falso (`host_agent_iam._validate_profile`) | `rolesanywhere get-profile` |
| E-6 | PKI del broker en el host | `/etc/bakata/host-agent-broker/pki`: dir `0700` root; ficheros `0400`/`0400`/`0600` | instalada | `validate_broker_pki_custody` (`host_agent_credentials.py:458-463`): cert y ancla `0400`/`0600`, clave `0600`; tabla 3i | Listado `stat` + huella |
| E-7 | Hoja del broker | SHA-256 `FC1C842FB6F31688A6F59B096295EEF18C16C8E6A9FB7E4058A515D52B5E827E` | instalada | Coincide con la huella fijada en `5c7fb8dd:docs/cs-1b-3i-host-install.md` | `openssl x509 -fingerprint -sha256` |
| E-8 | Addendum del ejecutor | Inline `HostAgentInstallLatch`: `ReadPullLatch`, `CasPullLatch` | instalado | `3ca691c9:docs/cs-1b-4-latch-addendum.md` §2 | `iam get-role-policy` |

Coherencias verificadas offline: ARNs de anchor y perfil en formato
`rolesanywhere:us-east-1:765761474007:(trust-anchor|profile)/<uuid>` (admitido
por `_BROKER_TRUST_ANCHOR_ARN_RE`/`_BROKER_PROFILE_ARN_RE`); duración de perfil
900 s ≤ 3600 s del rol; modos de PKI dentro de los admitidos.

## 3. Instalado ≠ activado

| Componente | Instalado | Activado | Observación |
|---|---|---|---|
| Trust anchor | Sí | **No** (`enabled=false`) | Sin anchor habilitado no se emite ninguna sesión |
| Perfil | Sí | **No** (`enabled=false`) | Ídem |
| Roles broker/poller/ejecutor | Sí | **No** | No hay camino de asunción mientras anchor y perfil estén deshabilitados |
| PKI del broker en el host | Sí | **No** | Nadie la usa: no hay servicio |
| Addendum `HostAgentInstallLatch` | Sí | **No** | Política latente, sin sesión que la ejerza |
| Unidades systemd y servicio del broker | **No** | **No** | AE-1 pendiente |
| Helper, `broker.json`, `base-signer.json` | **No** | **No** | AE-1 |
| Ventana A-12 | n/a | **No acreditada** | Sin ejecución ni acta |
| C8 | n/a | **No acreditado** | Suplente no designado, `C8-AMD-1` sin ratificar |

Por tanto la identidad real del broker **no se ha ejercido**: AE-S no se ha
ejecutado y no existe evidencia de TTL, peer-negativos ni sesiones.

## 4. BC-4 (host/cuenta/bucket fijados en código): resuelto

Commit `f28c3ca8`.

| Elemento | Detalle |
|---|---|
| Nuevo | `infra/host-agent/host_agent_target.py`: fuente única del objetivo |
| Modificados | `host_agent_slot.py:24-30`, `host_agent_iam.py:29-40`, `host_agent_bucket_guards.py`, `host_agent_credentials.py`, `host_agent_sts_broker.py:117-118` |
| Defecto | PROD, **idéntico** a los literales anteriores (prueba que los compara módulo a módulo) |
| Selección sandbox | Solo con `BAKATA_HOST_AGENT_SANDBOX_TARGET` → ruta absoluta a un JSON de esquema exacto `bakata-host-agent-sandbox-target-v1` (`account`, `bucket`, `host_id`, `role_suffix`; opcionales `broker_role_name`, `broker_cn`, `broker_profile`, §4.1) |
| Restricciones | Bucket y host deben empezar por `bakata-sbx-`; el sufijo de roles es obligatorio (`Sbx…`); nunca el bucket ni el host de PROD; región fija `us-east-1`; ficheros regulares ≤ 4096 B; claves duplicadas rechazadas |
| Fallo | Cerrado: una selección inválida impide importar los módulos; nunca cae a PROD |
| Propuestas | `render_text` deriva el sandbox desde las propuestas revisadas de PROD; para PROD es identidad |
| Pruebas | `scripts/test_bci_host_agent_target.py`: 10 OK. Cubren default, aislamiento, validación de propuestas renderizadas (identidad, guards, broker) y que ningún fichero de `infra/` fije la variable |
| Regresión | `iam` 37, `bucket_guards` 22, `session_policy` 23, `sts_broker` 97, `host_agent` 193, `a12` 9, `pollsignal` 82, `install` 47, `ed25519` 67, `signal_gate` 9, `package` 69, `host_pull` 62, `e2e_integral` 25: todas OK; `scripts/bci.py fast` pasa |

Límite: las propuestas JSON siguen siendo de PROD; el sandbox las obtiene por
renderizado y debe registrar el digest del render en el acto L2-a.

### 4.1 Identidad del broker derivada del objetivo (rama `fix/broker-cn-from-target`)

Defecto: `host_agent_sts_broker.BROKER_CN` y `BROKER_PROFILE_NAME` (y el nombre
de perfil de `host_agent_credentials`) se componían con el literal
`bakata-host-agent-broker-<host_id>`. Un broker sandbox aprovisionado con otros
nombres no podía validarse: el CN del certificado, el perfil de Roles Anywhere y
el rol son identidades distintas del patrón derivado.

| Elemento | Antes | Ahora |
|---|---|---|
| `BROKER_CN` | literal `"bakata-host-agent-broker-" + HOST_ID` | `host_agent_target.TARGET.broker_cn()` |
| `BROKER_PROFILE_NAME` (broker y credenciales) | igual al CN, literal | `host_agent_target.TARGET.broker_profile()` |
| Rol del broker | `BakataHostAgentBroker` + sufijo | igual, salvo `broker_role_name` declarado |
| PROD | `bakata-host-agent-broker-bakata-prod-4gb` (CN y perfil), `BakataHostAgentBroker` | **idéntico** (prueba de igualdad y comparación con la propuesta revisada) |

Sin literales de sandbox en código productivo: la derivación sale del objetivo;
los nombres del sandbox solo viven en el fichero de selección host-local. Campos
opcionales del fichero `bakata-host-agent-sandbox-target-v1`: `broker_role_name`,
`broker_cn`, `broker_profile`. Cada uno, si está, debe empezar por `bakata-sbx-`
(minúsculas, dígitos y guiones), de modo que no puede nombrar un rol, certificado
o perfil de PROD; un fichero sin ellos conserva la derivación anterior
(`…BrokerSbxC8`, `bakata-host-agent-broker-<host_id>`). `render_text` renderiza el
perfil y el CN por separado (el perfil solo donde es `"name"`).

**Configuración host-local reconciliada** (fichero ya existente en el sandbox,
fuera de Git; este cambio **no crea ni modifica IAM**, se limita a leer el rol
existente por su ARN):

```json
{"schema": "bakata-host-agent-sandbox-target-v1", "account": "765761474007",
 "bucket": "bakata-sbx-c8-sandbox", "host_id": "bakata-sbx-c8-sandbox",
 "role_suffix": "SbxC8", "broker_role_name": "bakata-sbx-c8-broker",
 "broker_cn": "bakata-sbx-c8-broker", "broker_profile": "bakata-sbx-c8-broker"}
```

Con ello `BROKER_ROLE_ARN = arn:aws:iam::765761474007:role/bakata-sbx-c8-broker`,
CN y perfil `bakata-sbx-c8-broker`, y los roles poller/ejecutor siguen siendo
`…SbxC8` derivados. Los valores reales del CN del certificado y del perfil los
declara el operador; no se han verificado contra AWS ni contra el host. Las
pruebas (`test_bci_host_agent_target.py`, `test_bci_host_agent_sts_broker.py`)
fijan que con esa selección `validate_broker_proposal` acepta la propuesta
renderizada y rechaza la que conserve el CN o el perfil derivados.
La selección solo se aplica con `BAKATA_HOST_AGENT_SANDBOX_TARGET` en un drop-in
sandbox; ninguna unidad se activa ni se modifica.

## 5. Hallazgo Q-1: identidad PROD frente a identidad sandbox

Lo instalado (E-2…E-7) usa nombres y CN de PROD
(`bakata-host-agent-broker-bakata-prod-4gb`). El sandbox parametrizado usa
`bakata-sbx-c8-sandbox` y roles `…SbxC8`. Se concluye:

1. El conjunto instalado **no se reutiliza** para el sandbox sin que este asuma
   identidad PROD (no se propone).
2. El procedimiento 3i fija como destino el host `ip-172-26-7-217` (nodo
   histórico `mi-00a0a0f9c8820db5c`). **A confirmar por el operador** si E-6/E-7
   están en ese host o en el sandbox `3.89.147.155`.
3. El sandbox necesita su propio conjunto, deshabilitado, mediante el acto
   `ACT-IAM-PROV` del expediente.

## 6. Conciliación BC-1…BC-8 contra `14be6b07` y las ramas

Reutilizar antes de desarrollar. Veredictos: EXISTE-reutilizable,
EXISTE-parcial, NO-EXISTE, RESUELTO u OBSOLETO. Barrido por `git grep` sobre
ramas locales y `origin/*`; la cobertura no es exhaustiva en las ramas
`feat/control-*` ni `chatgpt/*`.

| BC | Veredicto | Evidencia | Reutilizar | Falta |
|---|---|---|---|---|
| BC-1 Adaptador de despacho/closeout y workflow | EXISTE-parcial | Closeout completo en HEAD: `scripts/bakata_ops_closeout.py:348` (`main_pull`→`execute_pull`→`pull.close`, `release_pull_closeout.py:593`). Despacho solo librería: `dispatch_host_pull` (`release_host_pull.py:1270`), `SlotProjection` (`:889`), `OwnerApprovalPublisher` (`:1070`); sin CLI ni workflow en ninguna rama | Closeout tal cual; plantilla de job `dispatch-production` (`.github/workflows/ops-deploy.yml:146`, hoy camino SSM) | Entrypoint de despacho, job de workflow, `pinned_keys`; asume `CLOSEOUT_ROLE` ambiental (ver BC-3) |
| BC-2 `recover()` en el Host y limpieza de `reconciliation-required` | NO-EXISTE | Ninguna rama lo integra en `infra/host-agent`; `host_agent_stage.py:91` solo lee el journal; `recover()` está en `scripts/bakata_prod_release_executor.py:344` | `recover()` para `switching`/`verifying` | Llamada desde el Host y la limpieza (hoy procedimiento manual con acta, closeout §4.3). **Desarrollo nuevo** |
| BC-3 Confianza del rol Closeout | EXISTE-parcial | `bakata-control-pull-session-broker.proposed.json` solo cubre el Dispatcher; `bakata-prod-closeout.proposed.json` mantiene `trust_policy: null` (`scripts/test_bakata_ops_release_ledger.py:622,806` lo exige nulo) | Patrón de sesiones etiquetadas de `docs/bakata-gen15-recovery-iam.md:22-30` | Trust del Closeout, emisión de su sesión, handler de la Lambda, cambio de `main_pull`, y actualizar esas pruebas |
| BC-5 Creación inicial del ledger | **RESUELTO** | `6f4e8432` (en HEAD) añade `CreateLedger` (`If-None-Match: *`, sin `If-Match`) y `WriteLedger` (`If-Match` exacto) a `bakata-prod-closeout.proposed.json:93,109`; `storage-template.json` solo deniega `If-None-Match` distinto de `*`; `append_ledger` usa `IfNoneMatch="*"` o `IfMatch` | Todo | Aplicar el delta en AWS tras inventario autorizado de la clave (sin versiones ni delete markers). Solo verificado offline |
| BC-6 `transport` estructural en el latch | NO-EXISTE | Latch sigue en v1 (`release_dispatch_latch.py:51`); la reserva sí lleva `transport == "host-pull"` (`release_host_pull.py:751,809,1226`) | n/a | Decisión de diseño: tocar `SCHEMA`, `LATCH_FIELDS` y validadores. No bloquea A-12 si la exclusión de SSM sigue siendo control operativo |
| BC-7 Rol `observer` pinneado | EXISTE-parcial (contradictorio) | Ceremonia endurecida (`de7c05a0`, `5879dd34`): `PURPOSES = owner-authorization, verifier-attestation, host-identity`, sin `observer`. El consumidor exige `pinned_keys["observer"]` con propósito `pull-closeout-evidence-observer` (`release_pull_closeout.py:558-570`) | `3ee6da0d` solo como referencia (superada) | Decidir: ¿observador = clave independiente o `host-identity`? Mapear `public-keys.json` a `pinned_keys` (no verificado). **Decisión del propietario + desarrollo** |
| BC-8 Integración de ramas | EXISTE-reutilizable | Pila lineal `3ee6da0d`⊂`de7c05a0`⊂`5879dd34`⊂`a9d43140`⊂`5c7fb8dd`; `3ca691c9` independiente sobre `14be6b07`. `git merge-tree` sin conflictos con HEAD para las seis | Merge de `5c7fb8dd` (16 commits) y después `3ca691c9` | Full CI del SHA exacto; confirmar que `test_offline_*` entran en CI (no hay referencia hallada) |
| BC-4 Host/cuenta/bucket en código | **RESUELTO** | `f28c3ca8` (§4) | Todo | Acto L2 para crear el conjunto sandbox |

Correcciones a `docs/c8-blocker-reconciliation.md` (`cfbdf279`):
BC-5 deja de ser «no concluyente» y pasa a **resuelto en código**;
BC-4 pasa a **resuelto**; los componentes E-1…E-8 pasan de «sin evidencia de
instalación» a **instalados** (no activados); BC-7 no es «no verificado» sino
**contradictorio** (la ceremonia endurecida no emite `observer`).
`docs/host-pull-closeout-and-recovery.md` §7.7 queda obsoleto respecto de
`6f4e8432`.

### 6.1 Qué queda de código tras reutilizar

| Prioridad | Pieza | Tipo |
|---|---|---|
| 1 | BC-2: `recover()` en el Host y limpieza | Desarrollo nuevo |
| 2 | BC-1: entrypoint y workflow de despacho | Adaptación de lo existente |
| 3 | BC-3: trust y sesión del Closeout | Adaptación de diseño existente |
| 4 | BC-7: observador independiente | Decisión + adaptación |
| 5 | BC-6: `transport` en el latch | Decisión de diseño (opcional) |
| — | BC-8: integrar las ramas | Merge sin conflictos + Full CI |

Ninguna de estas piezas es necesaria para `ACT-SBX-UNITS`, `ACT-IAM-PROV` ni
`ACT-IDENTITY-SMOKE`; sí lo son BC-1…BC-3 y BC-7 para A-12 de extremo a extremo
(despacho, rollback y closeout).

## 7. Adenda 2026-12-19: estado real de las unidades (el §3 no se modifica)

El §3 («Unidades systemd y servicio del broker: Instalado **No**, Activado
**No**; AE-1 pendiente») refleja el estado a 2026-12-18 y se conserva como
registro. Lectura de solo lectura del sandbox el 2026-12-19T11:38Z:

- Las **7 unidades** están **instaladas** desde 2026-12-18T22:33:11Z, con SHA-256
  idéntico al del árbol del paquete (7 de 7), más el drop-in
  `sts-broker.service.d/10-sandbox-target.conf`.
- **Activas desde 2026-12-19:** `sts-broker.socket` 02:14:09Z,
  `sts-broker.service` 02:14:10Z, `poller@sandbox.service` 02:14:12Z.
  `signal@sandbox.path`, `executor@`, `stage@` e `install@` (`static`) siguen
  `inactive`. Ninguna unidad está `enabled`.
- Las filas «Trust anchor / Perfil … **No** activado» del §3 describen el
  conjunto **PROD** (E-1, E-5). Lectura de solo lectura de AWS el 2026-12-19
  (`rolesanywhere list-trust-anchors/list-profiles`, evidencia en
  `l4-evidence\iv5-20261219T1137Z\ra-*.json`): el conjunto PROD
  (`bakata-host-agent-broker` `9a2adb76-…`, perfil
  `bakata-host-agent-broker-bakata-prod-4gb`) sigue **`enabled=false`**; el
  conjunto **sandbox** (`bakata-sbx-c8-broker`: ancla `ae246e60-…`, perfil, 900 s)
  está **`enabled=true`** desde el retry del 2026-12-19
  (`docs/a12-3-closure-act.md`: sesión STS real de 900 s para
  `bakata-sbx-c8-poller`) y **no se ha revertido**.
- Sigue cierto: A-12 no se ha ejecutado y C8 no está acreditado.

Conciliación completa: `docs/a12-4-readiness-and-t0.md` §4.