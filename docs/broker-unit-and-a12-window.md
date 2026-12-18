# Unidad del broker, ventana A-12 y cierre de C8

**Estado al 2026-12-18: preparación documental; NO-GO para ejecución.**
Este documento no instala nada, no enciende nada, no enmascara SSM y no
acredita nada. Consolida el procedimiento reproducible de tres piezas que se
confunden con frecuencia y **no son intercambiables**:

| Pieza | Qué es | Qué la cierra |
|---|---|---|
| **Unidad del broker** | Instalación/verificación systemd del broker STS host-local, poller, ejecutor, disparo `.path`, stage e install en un sandbox autorizado | `systemd-analyze verify` + arranque + permisos/negativos efectivos en ese sandbox |
| **Ventana A-12** | Ensayo cronometrado con SSM parado y enmascarado, sin credenciales SSM/SSO alcanzables: flujo pull real, deploy real, rollback y closeout, con **cero** eventos SSM en CloudTrail en `[T_MASK, T_CLOSE]` | Informe A-12 firmado por persona distinta de quien ejecutó, con las exportaciones y la tabla PASS/FAIL |
| **Cierre de C8** | Acreditación del canal de recuperación/emergencia independiente de SSM | Ensayo de rescate con **acta firmada** por titular y propietario; sin él no se enmascara SSM |

**Regla de oro:** nada se declara acreditado por código offline, por
`systemd-analyze verify`, por un test verde, por un inventario de solo lectura ni
por el PASS de otra pieza. Solo el ensayo autorizado, con evidencia y acta
firmada por una persona distinta de quien instaló/ejecutó, acredita
(`docs/host-agent-operations-runbook.md` §3.6;
`docs/host-agent-signer-accreditation.md` §2.5). A-12 PASS **no** equivale a
canal pull acreditado: hacen falta A-0…A-12, Full CI del SHA exacto, revisión
independiente y piloto de 7 días (runbook §3.6).

Fuentes y hashes de este documento: §5.

---

## 1. Instalación de unidades del Host Agent

### 1.1 Alcance

Solo un **sandbox Linux desechable** con cuenta, host, bucket, artefacto,
versiones y ventana propios (runbook §2.0; plan de ventana §7). La instalación
inerte en PROD es un acto separado; **no** se autoriza aquí. La unit combinada
`bakata-host-agent@.service` **no se instala**: el plan de ventana fija el
conjunto dividido (poller + ejecutor + `.path` + stage + install + broker).

### 1.2 Prerrequisitos (todos obligatorios antes de instalar)

| # | Prerrequisito | Evidencia |
|---|---|---|
| P-1 | Autorización escrita del propietario: sandbox concreto, SHA exacto, ventana UTC, rollback y planned-effect. Un GO de sandbox no se traslada a PROD | Registro de acto (§4) |
| P-2 | Full CI verde del SHA exacto y paquete construido solo desde ese SHA (runbook §2.0/§2.2) | Run/commit y digest |
| P-3 | Paquete Host Agent reproducible verificado e instalado **inerte** (`scripts/bakata_hostagent_package.py build/verify/install --verify-units`, runbook §2.8) | Manifiesto externo + `--sha256` cotejado por canal confiable |
| P-4 | Usuarios `bakata-poller`/`bakata-executor` sin grupos suplementarios y directorios de §2.3 del runbook aprovisionados | Bucle `id -G` PASS; `stat`/`test -r`/`-w` |
| P-5 | `identity.json` root-owned (§2.4 del runbook) | `host_agent_cli.py status` offline |
| P-6 | Configs de credenciales por servicio `bakata-host-agent-broker-client-v1` (§2.5) y config del broker con descriptor base (§1.4) | `ensure`/validación local; sin ternas en Git |
| P-7 | IAM: roles `BakataHostAgentBroker/Poller/Executor`, anchor y perfil Roles Anywhere, Deny de bucket | Readback firmado (plan §4–6); perfil/anchor **deshabilitados** hasta la fase autorizada |
| P-8 | Reloj sincronizado (offset ≤5 s) y canal de recuperación independiente comprobado antes de tocar SSM | A-3; §2.8 |
| P-9 | Slot inicial `idle`/`suspended` y estado local vacío (high-water ausente) | Lectura fijada por versión |
| P-10 | Revisión independiente del SHA integrado y del diff de IAM/bucket | Dictamen |

### 1.3 Inventario de unidades

Todas son plantillas `%i` (el `%i` elige un fichero de entorno opcional, **no**
una identidad de host: `host_id`/epoch salen solo del registro root-owned).

| Unidad | Usuario | Arranque | Función | Rutas clave |
|---|---|---|---|---|
| `bakata-host-agent-sts-broker.socket` | root | `sockets.target` | Socket `AF_UNIX` `/run/bakata-host-agent-sts-broker/sts.sock`, modo 0666, directorio 0755 | `RemoveOnStop=yes`, `Backlog=8` |
| `bakata-host-agent-sts-broker.service` | root | socket / manual | Único tenedor de la sesión base Roles Anywhere; valida `SO_PEERCRED`; un `AssumeRole` con `Policy` exacta y 900 s; escribe pares 0600 | `/etc/bakata/host-agent-broker/broker.json`; estado `/var/lib/bakata/host-agent-broker` |
| `bakata-host-agent-poller@.service` | `bakata-poller` | `multi-user.target` | `poll-signal --no-stage`: lee solo el slot exacto y escribe `signal.json` | estado `/var/lib/bakata/host-agent-poller`; señal `/var/lib/bakata/host-agent-signal` |
| `bakata-host-agent-executor@.service` | `bakata-executor` | `.path` o manual | `poll --cycles 1 --no-stage`, `oneshot`; relee y revalida el slot; nunca stage | estado `/var/lib/bakata/host-agent`; consume `/var/lib/bakata/host-agent-consumed` |
| `bakata-host-agent-signal@.path` | root (systemd) | `multi-user.target` | `PathChanged` sobre `signal.json` → ejecutor. Sin shell, sin payload, sin `AccuracySec` | — |
| `bakata-host-agent-stage@.service` | root | manual (continuo) | `run --stage-only`: solo `release.stage`; custodia root, lock compartido, `releases` escribible | `/etc/bakata/host-agent/policy`; `/var/lib/bakata/host-agent-stage` |
| `bakata-host-agent-install@.service` | root | manual, `oneshot` | `poll --cycles 1 --install-only`; consume CID y CAS del latch antes del instalador fijo | binding `/opt/.../ops-control/prod-deploy-adapter-binding.json` |

Ninguna unit escribe sobre el estado de otra. Comparten solo `signal.json`
(escribe el poller; lee el ejecutor) y `consumed-signal.json` (escribe el
ejecutor; lee el poller). Stage root comparte con el ejecutor únicamente el
directorio de estado del ejecutor y su caché root es privada.

### 1.4 Configuración mínima del broker

`host_agent_sts_broker.py --config /etc/bakata/host-agent-broker/broker.json`
exige un documento JSON cerrado `bakata-host-agent-sts-broker-config-v1` con
exactamente:

`schema, host_id, socket_path, state_dir, identity_registry, proposal_path,
broker_proposal_path, base_signer_config, services, rate_limit`.

Reglas que el validador impone (no inventar valores; fijarlos en el acto):

- `host_id` = el del registro (`bakata-prod-4gb`).
- `services` = exactamente `poller`, `executor`, `stage`, cada uno con
  `{uid, gid, slot_file, operation_file}`.
  - `stage`: `uid=gid=0`. Poller/executor: enteros positivos y UID/GID únicos.
  - `poller.operation_file = null`; su `slot_file` se llama `aws-credentials`.
  - Executor y stage: `slot_file` se llama `aws-credentials-slot` y
    `operation_file` `aws-credentials-operation`, en el mismo directorio.
  - Cada `slot_file` está en un directorio distinto.
- `rate_limit` = `{requests_per_minute, sts_per_minute}`, enteros 1…1000.
- `broker.json` se carga con `expected_uid=0` y modo **exacto 0600**.
- `base_signer_config`: copia de `broker-base-signer.template.json` fuera de
  Git, `root:root 0600`, sustituyendo **solo** los dos ARN
  (`${HostAgentBrokerTrustAnchorArn}`, `${HostAgentBrokerProfileArn}`) por los
  readbacks aprobados. La plantilla falla antes de tocar PKI/helper.
- El marcador `/etc/bakata/host-agent-broker/provisioned` (root-owned,
  `0600` propuesto, no legible/escribible por los servicios) activa el modo
  aprovisionado del CLI:
  con él presente, `--legacy-manual` queda prohibido (`host_agent_cli.py`
  `provisioned_host_detected`). Crearlo es parte del mismo cambio revisado.

```bash
install -d -m 0700 -o root -g root /etc/bakata/host-agent-broker
install -d -m 0700 -o root -g root /etc/bakata/host-agent-broker/pki
install -d -m 0700 -o root -g root /var/lib/bakata/host-agent-broker
install -m 0600 -o root -g root "$D/broker.json" /etc/bakata/host-agent-broker/broker.json
install -m 0600 -o root -g root "$D/base-signer.json" /etc/bakata/host-agent-broker/base-signer.json
: > "$D/provisioned"
install -m 0600 -o root -g root "$D/provisioned" /etc/bakata/host-agent-broker/provisioned
```

La PKI del broker (`broker-client.pem`, `broker-client.key`,
`broker-ca.pem`) va bajo custodia root: hoja/CA públicas `0644`, clave
`0600`, en el directorio `0700` (plan §3). La clave privada nunca sale del host.

### 1.5 Instalación exacta de las unidades

Desde el árbol de paquete verificado (rutas exactas del plan §7):

```bash
UNIT_TREE=/opt/bakata-host-agent/infra/host-agent/systemd
for unit in sts-broker.socket sts-broker.service poller@.service \
            executor@.service signal@.path stage@.service install@.service; do
  install -m 0644 -o root -g root \
    "$UNIT_TREE/bakata-host-agent-$unit" /etc/systemd/system/
  systemd-analyze verify "/etc/systemd/system/bakata-host-agent-$unit" || exit 1
done
systemctl daemon-reload
```

No instalar `bakata-host-agent@.service` (combinada). No habilitar `install@`
por path ni timer: es un `oneshot` manual para una entrega pull admitida.

### 1.6 Arranque de la fase autorizada (sandbox)

Solo con P-1…P-10 en PASS y el anchor/perfil habilitados **dentro** de la fase autorizada:

```bash
# Fase de sandbox autorizada; nunca PROD en este procedimiento.
aws rolesanywhere enable-trust-anchor --region us-east-1 --trust-anchor-id "$ANCHOR_ID"
aws rolesanywhere enable-profile      --region us-east-1 --profile-id "$PROFILE_ID"
systemctl start bakata-host-agent-sts-broker.socket
systemctl start "bakata-host-agent-signal@$I.path"     # .path ANTES del poller
systemctl start "bakata-host-agent-poller@$I.service"
# stage@/install@/executor@ solo por entrega autorizada o dentro de A-12.
```

Orden exigible: `.path` armada **antes** del poller (PathChanged solo reporta
cambios posteriores al armado; el rearme del poller cubre el resto, pero el
orden correcto es obligatorio). No arrancar el ejecutor a mano si se quiere
recoger A-2 en vivo por `.path`.

### 1.7 Permisos y custodia

| Ruta | Modo/uid esperado |
|---|---|
| `/etc/systemd/system/bakata-host-agent-*` | root:root 0644 |
| `/opt/bakata-host-agent` | root:root 0755 (enlace/directorio inmutable) |
| `/etc/bakata/host-agent` | root:root 0751 (solo travesía) |
| `/etc/bakata/host-agent/policy` | root:root 0700; ficheros root 0400/0600 |
| `/etc/bakata/host-agent-broker` | root:root 0700 (propuesta de custodia a ratificar); `broker.json` 0600 exacto |
| `/run/bakata-host-agent-sts-broker` / `sts.sock` | root:root 0755 / 0666 (solo `connect()`; autorización por `SO_PEERCRED` en código) |
| `/var/lib/bakata/host-agent-broker` | root:root, escrito solo por el broker |
| `/var/lib/bakata/host-agent-poller` | bakata-poller 0700 |
| `/var/lib/bakata/host-agent` (+ `claims`, `consumed`, `quarantine`, `lock`) | bakata-executor 0700; `lock` 0600 preexistente |
| `/var/lib/bakata/host-agent-stage` | root:root 0700 |
| `/var/lib/bakata/host-agent-signal` / `-consumed` | bakata-poller:root 0751 / bakata-executor:root 0751 |
| `/srv/bakata/releases` / `/var/backups/bakata-prod-candidate` / `/var/lib/bakata/production` | root 0755 / root 0750 / root 0755 |
| `/run/lock/bakata-candidate-ops.lock` | root:root 0600, fichero regular **preexistente** |
| `credentials-poller.json` / `-executor.json` / `-stage.json` | root:bakata-poller 0640 / root:bakata-executor 0640 / root:root 0600 |
| `identity.json` / `<instancia>.env` | root:root 0644 / root:root 0600 (ilegible para ambos servicios) |

```bash
namei -l /run/bakata-host-agent-sts-broker/sts.sock
stat -c '%n %U %G %a' /etc/bakata/host-agent-broker /etc/bakata/host-agent-broker/broker.json \
  /run/bakata-host-agent-sts-broker /run/bakata-host-agent-sts-broker/sts.sock \
  /var/lib/bakata/host-agent-broker /var/lib/bakata/host-agent \
  /var/lib/bakata/host-agent-poller /var/lib/bakata/host-agent-stage
sudo -u bakata-poller   test ! -r /etc/bakata/host-agent/credentials-executor.json
sudo -u bakata-executor test ! -r /etc/bakata/host-agent/credentials-poller.json
sudo -u bakata-executor test ! -w /var/lib/bakata/host-agent-signal
sudo -u bakata-poller   test ! -w /var/lib/bakata/host-agent-consumed
sudo -u bakata-poller   test ! -w /var/lib/bakata/host-agent
sudo -u bakata-executor test ! -w /var/lib/bakata/host-agent-poller
```

El socket 0666 solo permite `connect()`; un `connect()` correcto **no** prueba
autorización. Los negativos de peer (UID/GID no listados, servicio cruzado,
petición de operación no permitida) exigen un arnés de solicitudes revisado;
los dobles offline están en `scripts/test_bci_host_agent_sts_broker.py` y no
sustituyen la prueba viva.

### 1.8 Verificación

```bash
systemd-analyze verify /etc/systemd/system/bakata-host-agent-*.{service,socket,path}
systemd-analyze security bakata-host-agent-sts-broker.service \
  "bakata-host-agent-poller@$I.service" "bakata-host-agent-executor@$I.service" \
  "bakata-host-agent-stage@$I.service" "bakata-host-agent-install@$I.service"
systemctl cat bakata-host-agent-sts-broker.socket bakata-host-agent-sts-broker.service \
  "bakata-host-agent-poller@$I.service" "bakata-host-agent-executor@$I.service" \
  "bakata-host-agent-signal@$I.path" "bakata-host-agent-stage@$I.service" \
  "bakata-host-agent-install@$I.service"
systemctl is-active bakata-host-agent-sts-broker.socket          # active
systemctl is-active "bakata-host-agent-signal@$I.path"          # active; status: active (waiting)
systemctl is-active "bakata-host-agent-poller@$I.service"       # active
journalctl -u bakata-host-agent-sts-broker.service -u bakata-host-agent-sts-broker.socket \
  -u "bakata-host-agent-poller@$I.service" --since "$T_START" --no-pager
python3 /opt/bakata-host-agent/infra/host-agent/host_agent_cli.py status \
  --state-dir /var/lib/bakata/host-agent
```

PASS: todas las units verifican; el socket y el poller activos; `.path`
`active (waiting)`; sin errores de custodia en journal; lecturas cruzadas
denegadas; `status` offline sin red. FAIL: verificación omitida o con aviso,
servicio que no arranca, custodia distinta, cualquier fallback a SSO/SSM/IMDS o
credencial de operador.

### 1.9 Reversión (ensayada antes de acreditar)

```bash
systemctl stop "bakata-host-agent-signal@$I.path"       # primero el watcher
systemctl stop "bakata-host-agent-poller@$I.service"
systemctl stop "bakata-host-agent-stage@$I.service" \
               "bakata-host-agent-install@$I.service" \
               "bakata-host-agent-executor@$I.service"
systemctl stop bakata-host-agent-sts-broker.service bakata-host-agent-sts-broker.socket
systemctl disable "bakata-host-agent-poller@$I.service" "bakata-host-agent-executor@$I.service" \
  "bakata-host-agent-signal@$I.path" "bakata-host-agent-stage@$I.service" \
  "bakata-host-agent-install@$I.service" \
  bakata-host-agent-sts-broker.socket bakata-host-agent-sts-broker.service
# revocar credenciales gestionadas del host, cada una como su usuario (signer §2.6)
runuser -u bakata-poller -- /usr/bin/python3 \
  /opt/bakata-host-agent/infra/host-agent/host_agent_credentials.py revoke \
  --config /etc/bakata/host-agent/credentials-poller.json
runuser -u bakata-executor -- /usr/bin/python3 \
  /opt/bakata-host-agent/infra/host-agent/host_agent_credentials.py revoke \
  --config /etc/bakata/host-agent/credentials-executor.json
# repuntar /opt/bakata-host-agent al paquete anterior verificado (o retirar el enlace)
# y daemon-reload; retirar units instaladas conservando copia con hash
# AWS, solo con autorización: disable-profile, disable-trust-anchor, Deny temporal,
# subir epoch antes de reinstalar, CRL si hay sospecha
```

**Nunca** borrar `/var/lib/bakata/host-agent*`: high-water, marcas, claims,
cuarentena, journal y custodia son evidencia y barrera anti-replay (runbook
§2.7). Rollback ≠ reenvío: una operación marcada se reconcilia por
observación, no se re-ejecuta.

### 1.10 Límites de la instalación

Una instalación correcta **no** prueba la imposición efectiva de la `Policy`
por Roles Anywhere/STS, ni A-2, ni A-5, ni A-12, ni el cierre de C8. Solo
demuestra que las units cargan, con qué usuario, capacidades y rutas.

---

## 2. Ventana A-12

### 2.1 Objetivo

En una ventana de sandbox autorizada, con `amazon-ssm-agent` **parado y
enmascarado** y sin credenciales SSM/SSO alcanzables por los servicios:

1. completar la trayectoria real `poll-signal → .path → ejecutor` (observe);
2. **ensayo adicional del plan de ventana §7**: un deploy real
   (`release.install`) de un release exacto, su rollback verificado y su
   closeout (o liberación de rollback si el install falla), con dos releases
   exactas;
3. esperar **más de 900 s** desde `T_MASK` y al menos 2 ciclos de poller;
4. demostrar con CloudTrail que hay **cero eventos SSM** atribuibles en
   `[T_MASK, T_CLOSE]` para `ssm.amazonaws.com` y `ssmmessages.amazonaws.com`.

El objetivo es que el canal pull sostenga el ciclo completo **sin SSM**,
incluida la recuperación, no solo un `observe` aislado.

Precisión de alcance: la tabla A12-1…A12-8 de
`docs/host-agent-signer-accreditation.md` §2.5 cubre el flujo observe (y stage
si §3.7 está cerrado). El deploy/rollback/closeout es el ensayo extra del plan
de ventana §7 y se registra como filas propias (E-INSTALL/E-ROLLBACK/E-CLOSEOUT,
§2.6). En PROD, el A-12 *final* (plan §11) es el último acto de enmascarado,
posterior al deploy/closeout, y **no retrofecha** el enmascarado al deploy.

### 2.2 Titularidad, RTO y limitación vigente

- **Titular:** Ardi (designación del operador para esta preparación).
- **RTO de la ventana:** **60 min** para volver a SSM o a rollback verificado.
  Debe ratificarlo por escrito el propietario antes del ensayo;
  `docs/host-pull-closeout-and-recovery.md` §5 propone como partida acceso de
  gestión ≤30 min desde la alerta y vuelta a SSM/rollback verificado ≤60 min
  (no vinculante hasta ratificación).
- **Suplente: PENDIENTE.** Es una **limitación blocking**, no un detalle:
  §5 exige titular **y** suplente designados por escrito, y establece que un
  titular sin suplente es **STOP** del bloque de enmascarado. Mientras no haya
  suplente vigente, A-12 con SSM enmascarado es **NO-GO**.
- §5 exige además que titular y suplente **no** sean el firmante del acto A-12
  final ni el implementador del cambio. El acta debe registrar esa separación;
  si Ardi firmase también el acto final, el diseño de la ventana incumpliría
  §5 y deberá rehacerse.

### 2.3 Prerrequisitos y gates

| Gate | Criterio |
|---|---|
| A-0 | IAM + bucket: readback de roles/trusts/perfiles/Deny y negativos en sandbox |
| A-1 | Paquete verificado por SHA-256 del SHA exacto; estado local vacío; high-water ausente |
| A-2 offline | `poll-signal`, `.path` y gate de consumo en PASS offline; el PASS **vivo** se recoge **durante** A-12 |
| A-3 | Reloj offset ≤5 s, sin saltos |
| Signer §1 | Identidad/TTL de ambos roles y PKI reales en PASS |
| Broker | Unidad instalada y verificada (§1), `Policy` impuesta por el broker revisado; sin proveedor el ejecutor bloquea `session-policy-unavailable` |
| Stage §3.7 | Cerrado para probar stage; si no, stage es FAIL por gate y no se evalúa |
| Recuperación (C8) | Canal independiente ensayado y con acta, o A-12 queda NO-GO para enmascarar |
| A-5 | Negativos SSM **fuera** de la ventana (antes de `T_MASK` o después de `T_CLOSE`), nunca dentro |
| Ventana | Autorización con SHA, host, bucket, nodo, intervalo UTC, rollback y criterios de rescate |

### 2.4 Orden de pasos

Cada paso registra hora UTC. Una sola sesión shell para §2.4.1–§2.4.9 (las
marcas son variables de esa sesión) y cada marca se persiste en el expediente
al asignarla.

0. **Preclasificar y firmar antes de abrir:** nodo del sandbox, nodos ajenos
   excluibles con ticket, identidades asumidas esperadas (seriales), operación
   de observación, `sequence` y VersionId iniciales de slot/claims/receipts;
   alcance/exclusiones de CloudTrail aprobados; canal independiente
   autenticado y dos personas presentes.
1. **Apertura** (`T_OPEN`): `chronyc tracking`, `git rev-parse HEAD`, hashes de
   `host_agent_cli.py` y units instaladas, estado de SSM, listado de `.aws` de
   los tres usuarios.
2. **Parada y enmascarado** (`T_MASK`): `systemctl stop amazon-ssm-agent`;
   `systemctl mask amazon-ssm-agent`; `is-active` = inactive, `is-enabled` =
   masked; retirada sellada de credenciales/SSO de cada usuario (0600
   root:root) y tests `! -r` explícitos para ambos servicios; cualquier uso de
   `/root/.aws` o token SSO es FAIL inmediato.
3. **Espera**: `.path` armada **antes** del poller; poller arrancado **antes**
   del `sleep` de >900 s (901 s + 2×135 s de holgura, `sleep 1171` como
   referencia); journal del poller guardado; ≥2 ciclos con `signaled`.
4. **`T_FLOW` y flujo observe**: solo después de `T_FLOW` publicar
   `observe/host-health` aprobada (aprobación fijada por VersionId+SHA-256);
   el ejecutor lo activa la `.path` (sin arranque manual); 1 ejecución,
   1 versión de claim, 1 versión de recibo `succeeded`,
   `deployment_verified=false`, `execution_authorized=false`,
   `claimed_at - not_before ≤180 s`.
5. **Segunda pasada**: re-disparo con la misma señal → gate
   `skipped/signal-already-consumed` antes de construir sesión; sin segunda
   ejecución ni versiones nuevas.
6. **Stage** (solo si §3.7 cerrado): `observe(n) → stage(n+1) → observe(n+2)`,
   conteos 1/1/1, `current` intacto, sin switch/CID/latch; si §3.7 no está
   cerrado, «stage: FAIL por gate, no evaluado».
7. **Deploy real** (plan §7/§10): entregar `release.install` exacto con
   aprobación Ed25519; `systemctl start "bakata-host-agent-install@$I.service"`
   **una vez**; recoger journal, `readlink -e /srv/bakata/current`, montajes,
   runtime, salud, backup/restore y ausencia de cambio comercial; el latch pasa
   a `reconciliation-required` con `command_id: null` antes del efecto.
8. **Rollback**: si el deploy no es verificable o se ensaya el rollback, usar
   la operación de rollback autorizada y fijada (plan §10; liberación
   `bakata-control-pull-dispatch-rollback-release-v1` de
   `docs/host-pull-closeout-and-recovery.md` §4 con dos firmas de personas
   distintas). Verificar puntero, montajes, salud y terminal `rolled-back`; no
   resetear el latch ni reintentar el instalador.
9. **Closeout**: si el install fue `succeeded` y la evidencia independiente
   es PASS, crear una vez `dispatch-closeout/<CID>.json` con el schema pull,
   AES256 e `If-None-Match: *`, y proyectar al ledger `succeeded-verified` con
   `evidence_sha256` (nunca `command_id`). Si no, registrar la liberación de
   rollback. Un cierre ya existente no se recrea.
10. **Cierre** (`T_CLOSE`): parar `.path`, poller y ejecutor (y stage/install
    si siguen) y persistir la marca.
11. **Conteo CloudTrail** (§2.5) sobre `[T_MASK, T_CLOSE]` con
    `host_agent_a12.py` del SHA revisado, dos exportaciones consecutivas
    completas e idénticas por fuente (300 s entre consultas, hasta cinco),
    `NextToken` agotado, cero atribuibles y cero sin clasificar.
12. **Restauración del sandbox**: `unmask`/`start` de SSM, reposición de
    credenciales, revocación de credenciales gestionadas; el estado local no
    se borra.
13. **Acta**: tabla §2.6 firmada por persona distinta de quien ejecutó.

### 2.5 Evidencia JSON esperada

Todo va al expediente privado fuera de Git; en evidencia compartida solo
resultados saneados. El fichero de alcance (`bakata-a12-scope-v1`, privado y
aprobado antes de abrir):

```json
{
  "schema": "bakata-a12-scope-v1",
  "sandbox_node": "mi-⟨nodo-del-sandbox⟩",
  "agent_roles": [
    "arn:aws:iam::765761474007:role/BakataHostAgentPoller",
    "arn:aws:iam::765761474007:role/BakataHostAgentExecutor"
  ],
  "excluded_nodes": {"mi-⟨nodo-ajeno⟩": "⟨ticket/registro de exclusión⟩"}
}
```

Salida de `host_agent_a12.py` (estructura real del colector; valores simulados):

```json
{
  "verdict": "PASS",
  "stable": true,
  "context": {
    "query": {"account": "765761474007", "region": "us-east-1",
              "start": "⟨T_MASK⟩", "end": "⟨T_CLOSE⟩", "page_size": 50},
    "caller": {"account": "765761474007", "arn": "⟨sesión consultante⟩",
               "user_id": "⟨user id⟩"},
    "scope": {"schema": "bakata-a12-scope-v1", "sandbox_node": "mi-⟨…⟩",
              "agent_roles": ["⟨…⟩"], "excluded_nodes": {"⟨…⟩": "⟨…⟩"}}
  },
  "exports": [
    {"ordinal": 1,
     "sources": {
       "ssm.amazonaws.com": {
         "fingerprint": "⟨64 hex⟩", "counts": {"attributable": 0, "excluded": 0, "unresolved": 0},
         "terminated": true, "chain_sha256": ["⟨…⟩"], "page_sha256": ["⟨…⟩"],
         "events": [], "classifications": []},
       "ssmmessages.amazonaws.com": {"⟨…igual⟩": "…"}
     }},
    {"ordinal": 2, "sources": {"⟨…idénticos al ordinal 1⟩": "…"}}
  ]
}
```

En FAIL la salida puede ser `{"verdict": "FAIL", "reason":
"unverified-export-provenance" | "export-aborted"}`. Un JSON archivado fuera
del colector no autoriza un PASS formal: el comparador revalida ambas fuentes
en el mismo proceso.

Evidencia adicional del bundle (runbook §3.5 + signer §2):

- fichero de marcas `T_OPEN`, `T_MASK`, `T_FLOW`, `T_CLOSE` (persistido);
- `signal.json` y `consumed-signal.json` (identificadores/hashes, sin
  parámetros);
- slot, aprobación, claim y recibo con VersionId + SHA-256 + ETag y tiempos;
- journal saneado del poller/ejecutor/stage/install (sin tokens ni payloads);
- para el deploy: journal del instalador, `current` antes/después, montajes,
  runtime, salud, backup/restore y recibo `release.install`;
- closeout JSON (§1 y §4 del closeout doc) y fila de ledger con
  `evidence_sha256`, sin `command_id`;
- si hubo rollback: objeto de liberación de rollback + evidencia
  `bakata-control-pull-host-recovery-evidence-v1` con digest coincidente y dos
  aprobaciones Ed25519 de personas distintas;
- readback IAM/bucket, hashes de units y `systemd-analyze verify`, resultado
  del rollback ensayado y tabla §2.6 firmada.

### 2.6 PASS/FAIL

Tabla A-12 del signer doc §2.5 (obligatoria):

| # | Criterio | PASS | FAIL |
|---|---|---|---|
| A12-1 | SSM parado y enmascarado | `inactive`+`masked` en apertura, flujo y cierre | cualquier reactivación o intento de arranque |
| A12-2 | Sin credenciales SSM/SSO | tests `! -r` en verde; solo credenciales del helper con TTL ≤900 s | dependencia de `/root/.aws`, SSO, IMDS o entorno del operador |
| A12-3 | Espera cumplida | `.path` y poller antes del `sleep`, ≥2 ciclos en journal, publicación tras `T_FLOW`, `T_FLOW - T_MASK > 900 s` | arranque tras la espera, <2 ciclos, publicación/flujo antes de 900 s |
| A12-4 | Poller→señal→`.path` (A-2 vivo) | 1 señal nueva por versión `ready` (`rearmed` solo rearma la misma), 0 escrituras S3 del poller, ejecutor activado por `.path` sin arranque manual | re-señal de versión nueva, claim/recibo del poller o ejecutor arrancado a mano |
| A12-5 | Ejecutor observe | 1 ejecución, 1 claim, 1 recibo, estado cerrado correcto, ready→claim ≤180 s | desviación o segunda ejecución |
| A12-6 | SSM == 0 en ventana | 0 atribuibles, ambas fuentes con `NextToken` agotado, páginas válidas, dos exportaciones consecutivas idénticas | ≥1 evento del sandbox/agente, página fallida o incompleta, exportación abortada o no estabilizada, negativos A-5 dentro |
| A12-7 | Reloj | offset ≤5 s, sin saltos | skew >5 s |
| A12-8 | Stage (si §3.7 cerrado) | secuencia §2.3.5, conteos 1/1/1, `current` intacto | bloqueo por ownership/ejecución extra; si no cerrado, FAIL por gate |

Filas adicionales del ensayo de deploy (plan §7; no sustituyen A12-1…8):

| # | Criterio | PASS | FAIL |
|---|---|---|---|
| E-INSTALL | Deploy real con SSM enmascarado | 1 claim/1 recibo `succeeded` de `release.install`, journal `succeeded` y `current` apuntando al release exacto, salud y backup/restore verificados, latch en `reconciliation-required` con `command_id: null` | segunda ejecución, journal/puntero ambiguo, salud degradada, recibo ausente o inesperado |
| E-ROLLBACK | Rollback verificado | puntero/montajes/salud vuelven al release previo verificado; terminal `rolled-back`; dos firmas independientes; sin reset de latch | ambigüedad de journal/puntero, firma ausente o de la misma persona, ACK perdido reintentado |
| E-CLOSEOUT | Cierre terminal | closeout pull único `succeeded-verified` (o liberación de rollback con motivo), pines exactos, observador pinneado distinto del propietario, ledger con `evidence_sha256` | conflicto de cierre presente, evidencia insuficiente, pin de «lo más reciente», observación anterior al install |

Cualquier FAIL o INCIERTO = **no acreditado**: se extiende la ventana, no se
baja el umbral.

### 2.7 Criterios STOP

Parar la ventana, conservar evidencia y no declarar acreditación si:

1. Dependencia de SSM, SSO, `/root/.aws`, IMDS o entorno del operador, o canal
   independiente inoperable.
2. Reinicio/intento de arranque de `amazon-ssm-agent` dentro de la ventana.
3. Cualquier evento SSM atribuible, página fallida o parcial, `NextToken` no
   agotado, exportación abortada o no estabilizada tras cinco intentos.
4. Negativos SSM de A-5 ejecutados dentro de `[T_MASK, T_CLOSE]`.
5. `.path`/poller arrancados tarde, <2 ciclos, publicación antes de `T_FLOW`
   o flujo antes de 900 s.
6. Arranque manual del ejecutor para «hacer pasar» A-2 vivo.
7. Segunda ejecución, claim/recibo duplicado o distinto, o
   `ready→claim >180 s`.
8. Skew de reloj >5 s o salto.
9. Ambigüedad de journal/puntero, CAS 409/412 sin confirmación por lectura,
   ACK perdido, recibo inesperado al afirmar ausencia, o clave revocada.
10. Backup/restore no verificado, salud degradada, o cambio comercial no
    descartado.
11. RTO incumplido, titular sin suplente, o ensayo de recuperación sin acta.
12. Verificación systemd omitida, helper/binding divergente o SHA distinto.

### 2.8 Recuperación independiente (prerrequisito de C8, no del broker)

Procedimiento de `docs/host-pull-closeout-and-recovery.md` §5, resumido:

- **Titular y suplente** designados por escrito por el propietario; no el
  firmante del acto A-12 final ni el implementador. **Hoy: titular Ardi;
  suplente pendiente ⇒ STOP.**
- **RTO** ratificado por escrito (60 min en esta preparación; propuesta §5:
  acceso ≤30 min, vuelta a SSM/rollback verificado ≤60 min).
- **Canal** independiente de SSM, Roles Anywhere y Host Agent: SSH con clave en
  custodia offline o SSH por navegador de la consola Lightsail con identidad IAM
  que no dependa de `BakataProdSSMRole`; registrar identidad, obtención de
  credencial, revocación y regla IP/puerto del firewall.
- **Ensayo:** (1) sandbox con SSM enmascarado: `recover()`, install y rollback
  de dos releases exactas y `unmask`, midiendo tiempos; (2) PROD solo lectura:
  autenticar por el canal independiente, `systemctl is-active/is-enabled` de la
  unit SSM, `readlink -e /srv/bakata/current`, lectura de journal y tiempo hasta
  acceso. Repetir si cambian titular, clave o regla.
- **Evidencia:** acta firmada por titular y propietario con fecha UTC,
  identidad, huella de clave, tiempos frente al RTO, comandos y salidas
  saneadas, PASS/FAIL y revocación/rotación de la credencial de ensayo.
- **Contingencia:** `unmask`/`start` de la unit SSM por el canal independiente
  con GO de contingencia; la autoridad `SendCommand` sigue cerrada.
- **Gate:** RTO incumplido, canal dependiente de SSM, titular sin suplente o
  ensayo sin acta = STOP del enmascarado.

Inventario 2026-12-18: **no hay canal acreditado hoy**; el nodo solo es
alcanzable por SSM y no está probada custodia SSH/consola/claves. Por eso
enmascarar SSM en PROD es NO-GO hasta cerrar el ensayo de C8.

### 2.9 Restauración de la ventana

En orden inverso (signer §2.6): parar `.path`, poller y ejecutor; revocar
credenciales gestionadas como cada usuario; reponer credenciales selladas;
`systemctl unmask amazon-ssm-agent; systemctl start amazon-ssm-agent`; si A-12
falló por identidad/signer, deshabilitar ambos perfiles antes de reactivar SSM
en el sandbox. **El estado local no se borra.** Un FAIL no se convierte en PASS
repitiendo sin diagnóstico.

### 2.10 Acta y declaración

El informe A-12 se firma por persona distinta de quien ejecutó (runbook §3.5;
signer §2.6) y contiene la tabla §2.6 con PASS/FAIL/INCIERTO y fuente. Solo
entonces puede declararse «A-12 PASS para ⟨alcance⟩». La acreditación es **por
alcance**: observe ≠ stage ≠ install ≠ PROD. El A-12 de sandbox no acredita
PROD; el A-12 final de PROD no retrofecha el deploy.

---

## 3. Separación explícita: broker ≠ A-12 ≠ C8

```
Unidad del broker ──(habilita el canal)──▶ Ventana A-12 ──(mide SSM==0)──▶ ¿?
        │                                      │
        │ no acredita                          │ no cierra
        ▼                                      ▼
   nada por sí sola                        Cierre de C8
   (solo verify+permisos)            (rescate independiente con acta)
```

- **Unidad del broker**: artefacto de ingeniería. Su PASS es técnico
  (`verify`, arranque, permisos, negativos). No emite juicio de acreditación.
- **Ventana A-12**: medición viva de que el canal pull funciona con SSM
  enmascarado y de que no hay eventos SSM en la ventana. Su PASS es condición
  necesaria, **no suficiente**, para la acreditación pull (faltan A-0…A-11,
  Full CI, revisión y piloto de 7 días).
- **Cierre de C8** (`docs/host-agent-pull-dependency-matrix.md`, fila C8):
  acredita el canal de recuperación/emergencia independiente. Es
  **prerrequisito** para enmascarar SSM en PROD; su cierre exige su propio
  ensayo y acta. A-12 no lo cierra; C8 no acredita A-12; la unidad del broker no
  acredita ninguno de los dos.
- **Nada es transitivo.** Un PASS no se hereda a la pieza siguiente, y ninguna
  se declara acreditada hasta el ensayo con acta.

---

## 4. Autorizaciones delimitadas necesarias (agrupadas)

Cada bloque futuro exige un registro escrito con: ID de acto, sujeto que
autoriza y quién ejecuta, verificador, cuenta/región/host y entorno, SHA y
digest del diff/insumo exacto, CID/operación/epoch si aplica, intervalo UTC y
rollback autorizado. Un GO de sandbox no se traslada a PROD.

| Grupo | Qué autoriza | Qué NO autoriza | Evidencia de cierre |
|---|---|---|---|
| **A. Lectura y documentación** *(vigente hoy)* | Inventario de solo lectura con SSO `bakata` activo y preparación documental | Emitir sesiones STS/PKI, firmar actos reales, cambiar AWS/GitHub/host, escribir S3, despachar, instalar, restaurar, parar/enmascarar SSM | Este documento y capturas de solo lectura |
| **B. Aprovisionamiento del sandbox** (bloques 3–7) | CA/hoja del broker, anchor **deshabilitado**, perfil deshabilitado, tres roles y trusts, Deny/guards de bucket, helper oficial fijado por hash, configs por servicio, `broker.json`, descriptor base, marcador `provisioned`, instalación de las 7 units en el sandbox | Habilitar anchor/perfil o arrancar servicios; tocar PROD | Readback IAM/ARN/huella; `systemd-analyze verify`; diff revisado |
| **C. Activación en sandbox** | `enable-trust-anchor`, `enable-profile`, arranque de socket/broker/`.path`/poller y, en su caso, stage/install/executor por entrega autorizada | PROD; `install@` por path/timer | Journal, `systemctl is-active`, permisos efectivos |
| **D. Ejecución de A-12** | Parar/enmascarar SSM en el sandbox, retirar credenciales, publicar operaciones exactas, ejecutar deploy/rollback/closeout del ensayo, exportar CloudTrail y restaurar | Enmascarar SSM en PROD; usar negativos SSM dentro de la ventana; declarar PASS sin acta | Marcas UTC, exportaciones JSON, tabla §2.6 firmada |
| **E. Ensayo de recuperación (C8)** | Designar titular/suplente, ratificar RTO, custodiar clave del canal independiente, ensayar rescate en sandbox y lectura en PROD, firmar acta | Cerrar C8 sin acta; saltarse el suplente | Acta firmada, tiempos medidos, revocación de la credencial |
| **F. Efectos PROD** *(posterior, separado)* | Deploy/rollback/closeout reales en PROD (plan §10) y, al final, enmascarado de SSM PROD (plan §11) | Reutilizar el GO de sandbox | Acta PROD y evidencias §2.5/§11 |
| **G. Decisiones permanentes** | Ratificar D-1…D-18 (broker) y D-E1…D-E7 (Ed25519/custodia) antes del bloque que las use | Darlas por aprobadas por silencio | Registro de decisión con ID y versión |

**No autorizado por este documento:** nada. Es preparación documental; no
concede GO operativo. Las aprobaciones del propietario y los registros de
GitHub siguen siendo obligatorios.

---

## 5. Fuentes y límites documentales

| Fuente | Commit/estado |
|---|---|
| `infra/host-agent/systemd/{sts-broker.socket,sts-broker.service,poller@,executor@,signal@.path,stage@,install@,host-agent@}` | 14be6b07; todas «PROPOSED/NOT installed» |
| `infra/host-agent/README.md`, `host_agent_sts_broker.py`, `host_agent_cli.py`, `broker-base-signer.template.json` | 14be6b07 |
| `docs/host-agent-operations-runbook.md` | 14be6b07 |
| `docs/host-pull-closeout-and-recovery.md` | 14be6b07 |
| `docs/host-agent-signer-accreditation.md` §2 | 14be6b07 |
| `docs/accreditation-window-plan.md` | **No existe en 14be6b07.** Leído de `e4bc9184` (`ops/accreditation-preparation`), que fija el candidato 14be6b07; su inventario vivo es de 2026-12-18 |
| `docs/host-agent-pull-dependency-matrix.md` | 14be6b07 |

Límites: no se ejecutó nada (sin AWS/SSM/Docker/red, sin BAB/BBR). No se
verificó en vivo ninguna unidad, permiso ni identidad. Los valores `⟨…⟩` son
insumos a fijar en el acto de autorización correspondiente. Las cifras de
titular (Ardi), RTO (60 min) y suplente pendiente proceden de la preparación del
operador y deben quedar ratificadas por escrito antes de cualquier GO.
