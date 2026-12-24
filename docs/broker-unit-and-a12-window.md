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
| `/etc/bakata/host-agent` | root:root 0755 (el código abre cada directorio con `O_RDONLY\|O_DIRECTORY`; con 0751 el executor no puede cargar owner-keys; los ficheros conservan 0440/0640 por grupo) |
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

### 1.10 Pasos de instalación con criterio PASS/FAIL

La instalación (bloque **AE-1**, §4) es **inerte**: instala ficheros y
verifica; no habilita anchor/perfil ni arranca nada. El arranque de §1.6 es
otro límite (AE-2). Cada paso registra hora UTC, usuario y salida saneada;
un FAIL detiene el procedimiento (§1.12) y no se continúa «para ver».

| Paso | Acción | PASS | FAIL |
|---|---|---|---|
| I-0 | Confirmar P-1…P-10 y que el host es el sandbox autorizado (`host_id`, SHA, ventana UTC) | Registro de acto firmado; `git rev-parse HEAD`/manifiesto = SHA autorizado; `identity.json` = `host_id` del acto | Cualquier prerrequisito ausente, host o SHA distintos, ventana vencida |
| I-1 | Estado inicial: ninguna unit `bakata-host-agent-*` presente o activa; `/var/lib/bakata/host-agent*` sin high-water; copia con hash de lo preexistente | `systemctl list-unit-files 'bakata-host-agent*'` vacío (o solo lo registrado y reversible); inventario con hashes guardado | Unit activa o estado local no previsto; sin copia de lo que se va a reemplazar |
| I-2 | Directorios, `broker.json`, `base-signer.json`, PKI y marcador `provisioned` (§1.4) | `stat` = modos/propietarios de §1.7; `broker.json` 0600 root exacto; sin ternas ni claves en Git; ARNs sustituidos = readbacks aprobados | Modo/propietario distinto, plantilla con `${…}` sin sustituir, clave privada fuera del host o en el diff |
| I-3 | Instalar las 7 units (§1.5) con `install -m 0644 -o root -g root` | Cada fichero con hash = árbol de paquete verificado; `bakata-host-agent@.service` ausente de `/etc/systemd/system` | Hash distinto, unit combinada instalada, fichero con otro modo |
| I-4 | `systemd-analyze verify` unit a unit y luego global | Salida vacía y rc 0 para las 7 units | Cualquier aviso o rc ≠ 0; verificación omitida |
| I-5 | `systemctl daemon-reload` y `systemctl cat` (§1.8) | `cat` coincide byte a byte con el fichero instalado; ninguna unit `enabled`/`active` | Diferencia, unit habilitada o arrancada |
| I-6 | `systemd-analyze security` (§1.8) como evidencia, no como umbral | Exposición registrada por unit y comparada con la propuesta; sin regresión respecto al candidato | Cambio de endurecimiento no justificado respecto al fichero revisado |
| I-7 | Permisos efectivos (§1.7): `namei -l`, `stat`, los seis `test ! -r/-w` | Todos los negativos pasan; directorios y ficheros exactos | Cualquier lectura/escritura cruzada posible |
| I-8 | `host_agent_cli.py status` offline y `provisioned` presente | `status` sin red ni credenciales; `--legacy-manual` rechazado (`provisioned_host_detected`) | `status` toca red/SSO/IMDS; `--legacy-manual` aceptado con el marcador |
| I-9 | Ensayo de reversión (§1.9) sobre la instalación y reinstalación | Estado final = I-1 salvo `/var/lib/bakata/host-agent*` intacto; reinstalación reproduce los hashes de I-3 | Reversión parcial, estado local borrado, hash distinto tras reinstalar |
| I-10 | Cierre del bloque: bundle y firma de persona distinta de quien instaló | Tabla I-0…I-9 firmada con hashes y UTC | Bundle incompleto o firmado por quien ejecutó |

Resultado final del bloque: **«unidades instaladas e inertes en ⟨sandbox⟩ con
⟨SHA⟩»**. Nada más. No es «broker acreditado», ni A-2, ni A-12.

### 1.11 Pruebas a ejecutar

Fuera del host, sin red, en el checkout del SHA exacto (el ejecutor del
bloque, no este documento, las lanza):

```bash
python scripts/bci.py fast
python -m unittest discover -s scripts -p "test_bci_host_agent*.py" -v
python scripts/bakata_hostagent_package.py verify --artifact "$ARTIFACT" \
  --manifest "$MANIFEST" --sha256 "$MANIFEST_SHA256" --source-commit "$SHA"   # runbook §2.8
```

Todas deben terminar en verde; un `skip` honesto (p. ej. los tests de broker que
exigen `posix` o euid 0) se registra como «no ejecutado», no como PASS. Full CI
del SHA exacto (`python scripts/bci.py full`) es obligatorio antes de P-1.

Pruebas **en el host** (límite AE-1, solo lectura y verificación):

| Prueba | Qué demuestra | Qué no demuestra |
|---|---|---|
| `systemd-analyze verify` y `cat` | Sintaxis, dependencias y bytes de las units | Comportamiento en ejecución |
| `systemd-analyze security` | Superficie systemd declarada | Aislamiento efectivo de la sesión STS |
| Negativos de permiso (§1.7) | Separación de usuarios y custodia por ficheros | Autorización por `SO_PEERCRED` del broker |
| `status` offline y rechazo de `--legacy-manual` | Modo aprovisionado y ausencia de red | Identidad STS real |
| Ensayo de reversión (I-9) | Que se puede retirar sin perder evidencia | Recuperación en un incidente |

Pruebas que **no** pertenecen a AE-1 y se recogen después: peer-negativos del
broker con arnés revisado y emisión de sesión real (AE-S, smoke de identidad);
A-2 vivo y SSM==0 (AE-2); install/rollback/closeout reales (AE-3…AE-5).

### 1.12 Criterios STOP de la instalación

Parar, no avanzar al paso siguiente, conservar la evidencia y registrar el
motivo si ocurre cualquiera de estos:

1. Falta cualquier prerrequisito P-1…P-10, o el SHA/host/ventana no coincide con
   el acto firmado.
2. Full CI del SHA exacto no verde o paquete no reproducible/sin `--sha256`
   cotejado por canal confiable.
3. `systemd-analyze verify` con aviso o rc ≠ 0; unit instalada ≠ árbol de paquete.
4. Instalación de `bakata-host-agent@.service` o habilitación/arranque de
   cualquier unit durante AE-1.
5. Modo o propietario distinto en `broker.json`, claves, `credentials-*.json`,
   directorios de estado o señal; cualquier negativo de lectura/escritura que
   pase como permitido.
6. Cualquier uso de SSO/SSM/IMDS, credencial de operador o red AWS durante AE-1.
7. Clave privada, terna, secreto o identificador de cliente en Git o en el diff.
8. Estado local (`/var/lib/bakata/host-agent*`) no vacío de forma inesperada, o
   intención de borrarlo.
9. Reversión no ensayable o que pierde evidencia/high-water.
10. Ejecutor y firmante del bundle son la misma persona.

### 1.13 Límites de la instalación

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
- Qué falta para levantar el STOP y cerrar C8 (suplente nombrado o excepción
  ratificada, ensayo con SSM enmascarado, acta, evidencia):
  `docs/c8-accreditation-plan.md`. Una «excepción» solo existe si el propietario
  la ratifica por escrito como enmienda del gate de §5; hoy **no existe**.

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

### 2.4.A Cronograma UTC (observe → deploy real → verificación → rollback → closeout)

`T0` es la hora UTC de apertura fijada en el acto. Los desplazamientos son
**presupuestos propuestos** (salvo los marcados «fijo», que vienen de los
runbooks) y deben ratificarse con el acto; si una fase excede su presupuesto, es
STOP, no se prolonga en silencio. Cada marca se escribe en el fichero de marcas
al asignarla (`date -u +%Y-%m-%dT%H:%M:%SZ`) y se copia al expediente.

| Marca | UTC | Acción | Evidencia | Continuar solo si |
|---|---|---|---|---|
| `T_PRE` | antes de `T0` | Comprobar titular **y suplente** vigentes por escrito, RTO ratificado, canal independiente autenticado, dos personas presentes, alcance CloudTrail aprobado | Acto firmado; prueba de canal (sin tocar SSM) | **Suplente nombrado.** Suplente pendiente = **STOP**: no se abre la ventana ni se enmascara |
| `T_OPEN` | `T0` | Paso 1 de §2.4: reloj, SHA, hashes, estado de SSM, listado `.aws` | `chronyc tracking` ≤5 s; hashes = acto | A12-7 y SHA exacto |
| `T_MASK` | ≤ `T0`+33 min (espera previa 1920 s; mínimo 1860 s) | Parar y enmascarar SSM; retirar credenciales; tests `! -r` | `is-active`=inactive, `is-enabled`=masked; negativos en verde | A12-1/A12-2; **desde aquí corre el reloj de A12-6** |
| `T_ARM` | ≤ `T_MASK`+120 s | `.path` activa (`active (waiting)`) **antes** del poller | `systemctl is-active` | Orden `.path` → poller |
| `T_POLL` | ≤ `T_ARM`+30 s | Arrancar poller; guardar journal | Ciclos `signaled`/`idle` | Poller activo antes del `sleep` |
| `T_FLOW` | ≥ `T_MASK`+**901 s fijo** y ≥2 ciclos; referencia `T_MASK`+1171 s (≈19,5 min) | Publicar `observe/host-health` aprobada (VersionId+SHA-256) | Slot, aprobación, `T_FLOW - T_MASK > 900 s` | A12-3 |
| `T_OBS` | ≤ `T_FLOW`+15 min (ready→claim ≤**180 s fijo**) | Ejecución por `.path`; 1 claim, 1 recibo `succeeded`, `deployment_verified=false` | Claim/recibo, journal | A12-4/A12-5; sin arranque manual |
| `T_SECOND` | ≤ `T_OBS`+5 min | Re-disparo con la misma señal: `skipped/signal-already-consumed` | Journal; conteos sin cambio | Sin segunda ejecución |
| `T_STAGE` | opcional, ≤ `T_SECOND`+30 min | `observe(n) → stage(n+1) → observe(n+2)` solo si §3.7 cerrado | Conteos 1/1/1; `current` intacto | A12-8; si no, «FAIL por gate» |
| `T_INSTALL0` | ≥ `T_OBS`; ≤ `T_STAGE`+15 min | Entregar `release.install` exacto con aprobación Ed25519 y arrancar `install@` **una vez** | Aprobación, latch `reconciliation-required` con `command_id: null` | Un solo arranque de `install@` |
| `T_VERIFY` | ≤ `T_INSTALL0`+30 min | Verificación independiente: journal `succeeded`, `readlink -e /srv/bakata/current`, montajes, runtime, salud, backup/restore, sin cambio comercial | Salidas saneadas + digest | E-INSTALL PASS; si no, ir a `T_RTO0` |
| `T_RTO0` | tras `T_VERIFY` (o al fallar un paso anterior) | Inicio del reloj de **RTO 60 min**; confirmación de que el canal independiente alcanza el host | Hora de inicio y de acceso | Acceso por canal independiente (propuesta ≤30 min) |
| `T_ROLLBACK` | ≤ `T_RTO0`+**60 min (RTO)** | Liberación de rollback (`rollback-release-v1`, dos firmas distintas) y sucesor con el release previo; verificar puntero, montajes y salud; terminal `rolled-back` | Objeto de liberación, evidencia de recuperación con digest coincidente, ambas firmas | E-ROLLBACK PASS dentro de RTO; sin reset de latch ni reintento del instalador |
| `T_CLOSEOUT` | ≤ `T_ROLLBACK`+30 min | Crear una vez `dispatch-closeout/<CID>.json` (AES256, `If-None-Match: *`) del sucesor verificado y proyectar al ledger con `evidence_sha256`; la generación del deploy queda liberada por la liberación de rollback | Closeout, fila de ledger sin `command_id` | E-CLOSEOUT PASS; un cierre existente no se recrea |
| `T_CLOSE` | ≤ `T0`+3 h (presupuesto total) | Parar `.path`, poller, ejecutor, stage e install; persistir la marca **antes** de reponer SSM | Marca persistida; `is-active`=inactive de todas | A12-1 vigente hasta aquí |
| `T_RESTORE` | > `T_CLOSE` | `unmask`/`start` de SSM, reposición de credenciales, revocación de las gestionadas | `is-active` SSM | Nunca antes de `T_CLOSE`; eventos SSM de `T_RESTORE` quedan fuera de la ventana |
| `T_COUNT` | ≥ `T_CLOSE`+15 min (latencia de CloudTrail; propuesta) | `host_agent_a12.py` con SHA revisado; dos exportaciones consecutivas separadas 300 s, hasta cinco | JSON §2.5 con `verdict=PASS`, `stable=true` | 0 atribuibles y 0 sin clasificar en `ssm` y `ssmmessages` |
| `T_ACTA` | ≥ `T_COUNT` | Tabla §2.6 firmada por persona distinta de quien ejecutó | Acta | Cualquier FAIL/INCIERTO = no acreditado |

Reglas del cronograma:

- **Un solo `T_MASK` y un solo `T_CLOSE`** por ventana; el intervalo contado es
  `[T_MASK, T_CLOSE]` y no se retoca después.
- Si se agota el RTO, o falla cualquier paso entre `T_INSTALL0` y `T_CLOSEOUT`,
  se aplica §2.7 y se restaura SSM por el canal independiente: la ventana
  queda **no acreditada**, no se «completa» con otro intento sin diagnóstico.
- Si el propietario prefiere cerrar el deploy como `succeeded-verified` antes de
  ensayar el rollback, el rollback pasa a ser una operación posterior con CID
  propio (closeout doc §4.3, caso `succeeded` degradado) y requiere su propio
  bloque AE-4 y AE-5; no se reutiliza CID, nonce ni operación (§4 de este
  documento).
- Mientras el suplente esté pendiente, `T_PRE` falla y ningún paso posterior
  puede iniciarse. Esto no se salta con «solo observe».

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

Fichero de marcas (estructura **ilustrativa**, no un esquema versionado en el
repositorio; valores simulados). El orden y las diferencias son criterios, no
el formato:

```json
{
  "act_id": "⟨ID del acto⟩", "sha": "⟨SHA exacto⟩", "host_id": "⟨sandbox⟩",
  "marks": {
    "T_OPEN": "2026-⟨MM-DD⟩T⟨hh:mm:ss⟩Z", "T_MASK": "…", "T_ARM": "…",
    "T_POLL": "…", "T_FLOW": "…", "T_OBS": "…", "T_INSTALL0": "…",
    "T_VERIFY": "…", "T_RTO0": "…", "T_ROLLBACK": "…", "T_CLOSEOUT": "…",
    "T_CLOSE": "…", "T_RESTORE": "…", "T_COUNT": "…"
  },
  "derived": {
    "flow_minus_mask_s": 1171, "rto_elapsed_s": 0,
    "ready_to_claim_s": 0, "poller_cycles_before_flow": 2
  },
  "operator": "⟨ejecutor⟩", "signer": "⟨persona distinta⟩",
  "titular": "Ardi", "suplente": "⟨PENDIENTE — vacío = STOP⟩"
}
```

Reglas: `flow_minus_mask_s > 900`; `rto_elapsed_s ≤ 3600`;
`ready_to_claim_s ≤ 180`; `poller_cycles_before_flow ≥ 2`; `suplente` no vacío y
distinto de `signer` y del implementador; `T_CLOSE < T_RESTORE`.

Evidencia adicional del bundle (runbook §3.5 + signer §2):

- fichero de marcas `T_OPEN`, `T_MASK`, `T_FLOW`, `T_CLOSE` (persistido) con el
  resto de marcas del cronograma §2.4.A;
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

For sandbox A12-6, `a12_window_run.py` retries the read-only host probe
once on SSH exit 255 or timeout, recording the attempt in
`sample-retries.jsonl`. Other probe failures and a failed retry still
invalidate evidence. Coverage limits, boundary checks, and the collector
verdict remain unchanged.

The sandbox runner requires explicit `inactive` status for every managed
unit at close and a matching credential checksum before certifying SSM
restoration. It attempts restoration before writing the closure evidence.
`T_RESTORE` anchors the first restore attempt for CloudTrail;
`T_RESTORE_VERIFIED` records the healthy response and starts the minimum
post-restore dwell.

The runner's default pre-mask lead is 1920 s (minimum 1860 s), longer than
the agent's 30-min periodic credential-refresh cycle measured on 2026-12-20
(obs14). A restart with cached role credentials emits no
`RequestManagedInstanceRoleToken`; the pre window `[T_OPEN, T_MASK)` must
therefore cross one periodic refresh, matching the existing 1920 s
post-restore dwell. This moves `T_MASK` to about `T0`+32 min without changing
the collector or M-1 restart semantics.

The same run preflights the owner-anchor deadline and the SSO session expiry
(blocking only on an expiring registration or a token that cannot refresh;
falling back to the CLI credential expiry for non-SSO profiles), keeps a 10 s
quiet margin before `T_MASK` (the collector rejects any agent log later than
`T_MASK`; obs14's margin was 3.1 s), retries one transport failure for the
idempotent arm/poll starts, and waits up to 2400 s for trail delivery because
the next 30-min refresh can fall after `T_COUNT`. A restore that leaves SSM
healthy but cannot re-prove the credential checksum is reported
`RESTORE_UNVERIFIED` instead of retrying mutating restores.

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

### 4.1 Tabla consolidada por límite de ejecución

Cada fila es **un límite de ejecución propio**: tiene su acto, su alcance
cerrado, su evidencia y su reversión. Una autorización cubre **solo** su fila;
el PASS de una fila es precondición de la siguiente, nunca sustituto de su
autorización. IDs de acto (`ACT-…`) son nombres de trabajo a fijar por el
propietario.

| Bloque | Límite | Alcance exacto (y qué excluye) | Evidencia de cierre | Reversión | Autorización que lo cubre |
|---|---|---|---|---|---|
| **AE-0** *(vigente hoy)* | Lectura y documentación | Inventario de solo lectura (SSO `bakata`) y preparación documental. Excluye STS/PKI, firmas reales, cambios AWS/GitHub/host, S3, despacho, instalación, SSM | Este documento; capturas de solo lectura | No aplica | Instrucción actual del operador; **no concede GO operativo** |
| **AE-P** *(prerrequisito, otro acto)* | Aprovisionamiento AWS/PKI del sandbox | CA/hoja del broker, anchor y perfil **deshabilitados**, tres roles y trusts, Deny/guards de bucket, helper oficial por hash, configs por servicio. Excluye habilitar anchor/perfil y tocar el host | Readback IAM/ARN/huella; diff revisado | Retirar roles/trusts/perfiles; Deny temporal; epoch ↑ | `ACT-AWS-PROV` (grupo B del expediente; bloques 3–7) |
| **AE-1** | **Instalar unidades** (inerte) | En el sandbox: directorios, `broker.json`, `base-signer.json`, PKI, marcador `provisioned` y las 7 units; `daemon-reload`; `verify`. **Sin** habilitar anchor/perfil, **sin** arrancar nada, sin AWS/SSM, sin PROD | Tabla I-0…I-10 (§1.10), hashes, `verify`, permisos | §1.9: parar/retirar units con copia hash; el estado local **no** se borra; reinstalación reproducible | `ACT-INSTALL-UNITS`; requiere AE-P con readback y P-1…P-10 |
| **AE-S** *(smoke previo a la ventana)* | Identidad STS real | Habilitar anchor/perfil, arrancar socket/broker y emitir sesiones de prueba con peer-negativos revisados (Signer §1 / `signer` §1.7). Excluye `.path`/poller/ejecutor, SSM y cualquier operación | Readback de identidad/TTL ≤900 s; negativos del broker con arnés revisado | `disable-profile`, `disable-trust-anchor`, parar socket/broker | `ACT-IDENTITY-SMOKE` (grupo C) |
| **AE-2** | **Observe A-12** (sandbox) | Dentro de la ventana y **después** de AE-6a: arrancar `.path` y poller, publicar **una** `observe/host-health` aprobada, ejecutor por `.path`, segunda pasada, (stage solo con §3.7 cerrado), CloudTrail `[T_MASK,T_CLOSE]`. Excluye install/rollback/closeout | Marcas, `signal`/`consumed`, slot/aprobación/claim/recibo con VersionId, journal, JSON CloudTrail (A12-1…A12-8) | Parar `.path`, poller y ejecutor; el estado local y la evidencia se conservan | `ACT-A12-OBSERVE` (grupo D, tramo observe) |
| **AE-3** | **Deploy real** (sandbox) | Entregar **un** `release.install` exacto con aprobación Ed25519 (CID, nonce, operación, release) y arrancar `install@` **una vez**; verificación independiente. Excluye PROD, cambios comerciales, restauración de datos | Recibo `succeeded`, journal, `current` = release exacto, montajes/salud/backup-restore (E-INSTALL) | **No** hay deshacer: rollback (AE-4); latch en `reconciliation-required` sin reset | `ACT-A12-DEPLOY`; requiere PASS de AE-2 (observe) como precondición |
| **AE-4** | **Rollback** | Liberación `rollback-release-v1` con **dos firmas de personas distintas**, evidencia de recuperación con digest coincidente y sucesor con el release previo; por el canal independiente, dentro del RTO de 60 min. Excluye reset de latch, reintento del instalador, restaurar datos | Objeto de liberación, evidencia `host-recovery-evidence-v1`, terminal `rolled-back` (E-ROLLBACK), tiempos | Si el rollback falla: STOP, SSM por canal independiente; sin reintento ciego | `ACT-A12-ROLLBACK`. Las firmas se emiten **sobre la evidencia** y no pueden pre-firmarse |
| **AE-5** | **Closeout pull** | **Un** `dispatch-closeout/<CID>.json` (AES256, `If-None-Match: *`) del sucesor verificado y fila de ledger con `evidence_sha256`; observador pinneado distinto del propietario. Excluye reescribir cierres y `command_id` en ledger | Objeto de cierre, fila de ledger (E-CLOSEOUT) | El cierre es terminal: un conflicto no se sobrescribe; se registra y se escala | `ACT-A12-CLOSEOUT`; depende del delta IAM de cierre pull (`docs/host-pull-closeout-and-recovery.md` §2) |
| **AE-6a** | **Enmascarar SSM — sandbox** | Parar/enmascarar `amazon-ssm-agent` **solo en el sandbox** entre `T_MASK` y `T_CLOSE`; retirar credenciales selladas. Excluye PROD, negativos A-5 dentro de la ventana | `inactive`+`masked`, `! -r`, marcas | `unmask`+`start`, reponer credenciales, revocar gestionadas (§2.9) | `ACT-A12-MASK-SBX`; **STOP si el suplente está pendiente** (C8; §2.2) |
| **AE-6b** *(posterior, separado)* | **Enmascarar SSM — PROD** | Acto final del plan §11, después del deploy/closeout PROD. **No** autorizado por AE-6a ni por A-12 de sandbox | Acta PROD, C8 cerrado, A-12 PASS, piloto de 7 días | `unmask`+`start` por el canal independiente con GO de contingencia | `ACT-A12-MASK-PROD` (grupo F); requiere C8 con acta |
| **AE-C8** | Ensayo de recuperación | Designar titular/suplente, ratificar RTO, custodia del canal, ensayo sandbox y lectura PROD, acta (ver `docs/c8-accreditation-plan.md`) | Acta firmada, tiempos, revocación de la credencial de ensayo | Revocar/rotar la credencial de ensayo; retirar regla de firewall | `ACT-C8` (grupo E); es prerrequisito de AE-6a y AE-6b |
| **AE-G** | Decisiones permanentes | Ratificar D-1…D-18 (broker) y D-E1…D-E7 (Ed25519/custodia) antes del bloque que las use | Registro con ID y versión | Reemplazar la decisión con nueva versión | Registro de decisión; el silencio no aprueba |

Correspondencia con los grupos anteriores: A→AE-0, B→AE-P+AE-1, C→AE-S,
D→AE-6a+AE-2+AE-3+AE-4+AE-5, E→AE-C8, F→AE-6b (+deploy PROD), G→AE-G.
Se separó el grupo D porque mezclaba cinco límites con efectos y reversiones
distintos.

### 4.2 Orden de ejecución y dependencias

```
AE-0 ─ AE-G ─ AE-P ─ AE-1 ─ AE-S ─ AE-C8 ┐
                                          ├─ T_PRE ─ AE-6a ─ AE-2 ─ AE-3 ─ AE-4 ─ AE-5 ─ T_CLOSE ─ T_RESTORE ─ T_COUNT ─ T_ACTA
                (suplente nombrado) ──────┘
```

- AE-1 puede ejecutarse días antes de la ventana y es independiente de ella.
- AE-C8 y la designación del suplente deben estar **cerrados antes de `T_PRE`**
  (si el suplente está pendiente, AE-6a, AE-2…AE-5 no se pueden iniciar).
- Dentro de la ventana el orden es AE-6a → AE-2 → AE-3 → AE-4 → AE-5, con las
  marcas de §2.4.A.

### 4.3 Cómo minimizar intervenciones manuales sin mezclar límites

1. **Un registro de acto por fila**, firmado en una sola sesión de aprobación
   (paquete de ventana): AE-6a, AE-2, AE-3, AE-4 y AE-5, cada uno con su SHA, CID,
   operación, intervalo UTC y reversión. Se firman juntos, **no** se fusionan:
   cada sección se evalúa y puede revocarse por separado.
2. **Entre bloques no se pide una nueva autorización: se exige evidencia.** La
   transición AE-2→AE-3→AE-4→AE-5 es un *checkpoint* mecánico (PASS de la fila
   anterior, marca persistida, reloj RTO). Si el checkpoint no es PASS, el
   siguiente bloque **no está armado** y no se ejecuta.
3. **Lo que no puede pre-firmarse** (intervención humana inevitable): las
   dos firmas del rollback sobre la evidencia real (AE-4); el cierre por persona
   distinta (`T_ACTA`); el GO de contingencia si hay que reponer SSM fuera de
   plan; la verificación independiente del observador.
4. **Lo que nunca se agrupa**: instalar unidades (AE-1) con activar identidad
   (AE-S); sandbox (AE-6a) con PROD (AE-6b); un deploy real con un cierre
   por «el mismo GO»; C8 con A-12. Una autorización general («hacer todo A-12»)
   **no es válida**.
5. **Aprobaciones Ed25519 por operación** (observe, install, rollback) son
   artefactos criptográficos distintos de la autorización de bloque: se firman en
   su ceremonia y no la sustituyen.
6. **Caducidad:** cada acto vence al final de su intervalo UTC; un reintento
   requiere un acto nuevo con nuevo CID/nonce.

### 4.4 Alcance de este documento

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
| `docs/c8-accreditation-plan.md` | Este cambio (plan de acreditación de C8; NO-GO vigente) |

Límites: no se ejecutó nada (sin AWS/SSM/Docker/red, sin BAB/BBR). No se
verificó en vivo ninguna unidad, permiso ni identidad. Los valores `⟨…⟩` son
insumos a fijar en el acto de autorización correspondiente. Las cifras de
titular (Ardi), RTO (60 min) y suplente pendiente proceden de la preparación del
operador y deben quedar ratificadas por escrito antes de cualquier GO.
