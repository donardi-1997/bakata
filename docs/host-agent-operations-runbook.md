# Host Agent — operación: identidad propia, instalación y acreditación

Estado: **propuesta offline**. Este runbook no autoriza crear roles,
certificados, unidades ni tocar PROD. Toda instalación/activación exige
autorización explícita del propietario, SHA exacto con Full CI verde y
ventana; aquí solo se deja el procedimiento reproducible y medible.

Artefactos:

| Pieza | Ruta |
|---|---|
| Propuesta IAM propia (poller/ejecutor) | `infra/iam/bakata-host-agent-identity.proposed.json` |
| Validador offline de esa propuesta | `infra/host-agent/host_agent_iam.py` |
| Session policy del ejecutor por operación (implementada offline) | `infra/host-agent/host_agent_session_policy.py` |
| Modo signal-only del poller (implementado offline) | `infra/host-agent/host_agent_poll_signal.py` + subcomando `poll-signal` en `host_agent_cli.py` |
| Helper de credenciales propio (implementado offline, signer fake en tests) | `infra/host-agent/host_agent_credentials.py` |
| Arnés offline de conteo SSM 7/30 d | `infra/host-agent/host_agent_ssm_meter.py` |
| Units propuestas (no instaladas) | `infra/host-agent/systemd/bakata-host-agent-poller@.service`, `bakata-host-agent-executor@.service`, `bakata-host-agent-signal@.path` (disparo automático offline del ejecutor, ver §2.6/§4), `bakata-host-agent@.service` (combinada), `bakata-host-agent-stage@.service` (stage root) |
| Contrato Ed25519 (sin claves) | `docs/host-agent-ed25519-contract.md` |

## 1. Identidad IAM propia (resumen)

Dos roles separados, un solo host (`bakata-prod-4gb`), un solo prefijo
(`observability/host-agent/bakata-prod-4gb/`), cuenta `765761474007`,
región `us-east-1`, bucket de Control existente.

| Rol | Sesión | Permiso máximo (identidad) | Sesión estrechada |
|---|---|---|---|
| `BakataHostAgentPoller` | continua, 900 s, renovable | `s3:GetObject` **solo** `slot.json` exacto | igual (1 sentencia) |
| `BakataHostAgentExecutor` | a demanda por operación, 900 s máximo | `GetObject` slot/claims/receipts del prefijo; `GetObjectVersion` approvals/artifacts; `PutObject` create-only (`If-None-Match: *`, AES256) claims/receipts | sesión estrechada a **una** `operation_id` exacta — slot exacto, approvals/artifacts solo por claves fijadas, claim/recibo exactos create-only (`host_agent_session_policy.build_session_policy`; implementado offline, imposición viva pendiente) |

Confianza: **solo** Roles Anywhere con trust anchor propio del Host Agent;
CN por rol (`bakata-host-agent-poller-bakata-prod-4gb` /
`bakata-host-agent-executor-bakata-prod-4gb`), `aws:SourceAccount` fijo,
`aws:SourceArn` = anchor de ese rol. Prohibido: principal, condición o
sesión derivada del agente SSM (`BakataProdSSMRole`, `aws:userid`
`…:mi-00a0a0f9c8820db5c`, servicio `ssm.amazonaws.com`) y cualquier
principal SSO/federado. Sin `ssm:*`, `ssmmessages:*`, `ec2messages:*`,
`iam:*`, `s3:List*`, `s3:Delete*`, `s3:CopyObject`, wildcard `*`, ni
acceso a latch/closeout/ledger/requests/bucket de backups/otros hosts.
El poller no tiene `sts:` en sus políticas: no puede asumir el ejecutor.

Pendiente de un cambio autorizado aparte: las Deny de bucket del prefijo
(`pending_bucket_guards_not_applied` en la propuesta: escritor extranjero,
escritura no condicional, sin AES256, borrado, slot solo por dispatcher).
Sin esas Deny aplicadas no hay acreditación en vivo (§3, gate A-0).

Validación offline (este incremento):

```bash
python -m unittest scripts.test_bci_host_agent_iam -v
python -m unittest discover -s scripts -p "test_bci_host_agent*.py" -v
```

## 2. Instalación (solo sandbox desechable; nada instalado aquí)

### 2.0 Gates previos (todos obligatorios)

1. Autorización escrita del propietario para: crear anchor/perfiles/
   certificados PKI propios, roles de §1, Deny de bucket, instalar units
   en el sandbox concreto. (Crear roles en la cuenta real para un sandbox
   exige además el entorno aislado que designe A3.)
2. SHA exacto aprobado, `python scripts/bci.py fast` verde en ese SHA y
   paquete generado solo desde ese SHA (Full CI antes de cualquier paso
   en un host real; en sandbox local basta registrar el SHA y el resultado).
3. Sandbox = VM Linux desechable tipo Lightsail, sin tráfico PROD, snapshot
   previo. Nunca el host `bakata-prod-4gb` productivo en este procedimiento.

### 2.1 Layout del paquete (conserva las rutas relativas del repo)

El código reutiliza módulos de `scripts/` y el fallback de `stage`
(`parents[1]/services/intelligence`), así que no se aplana:

```
/opt/bakata-host-agent/                 (root:root, 0755; agente solo lee)
  infra/host-agent/host_agent_*.py      (+ README.md)
  infra/iam/bakata-host-agent-identity.proposed.json  (validación de subconjunto en runtime; sin él, fail-closed)
  scripts/backup_status.py
  scripts/bakata_ops_ssm.py             (solo build_observe_script; sin cliente SSM)
  scripts/bakata_ops_targets.py
  scripts/candidate_remote_s3.py
  scripts/bakata_candidate_runtime_layer.py
  scripts/bakata_release_mounts.py      (si stage lo importa en el SHA fijado)
  services/intelligence/intelligence/composite_runtime.py
```

Instálalo conservando esa ruta relativa. Lista exacta =
la que resulte de revisar los imports del SHA fijado, registrada en el
manifiesto del paso 2.2 (no improvisar ficheros extra).

`PYTHONPATH=/opt/bakata-host-agent/infra/host-agent:/opt/bakata-host-agent/scripts`
(fijado en las units de servicio propuestas; la `.path` no lleva
`PYTHONPATH` porque no ejecuta código).

### 2.2 Generar y verificar el paquete (en el host de construcción, no en el target)

```bash
SHA=<sha-40-exacto-aprobado>
git rev-parse "$SHA^{commit}"
# Construir /opt/bakata-host-agent-pkg-<sha12> desde ese árbol (copia limpia,
# sin .git, sin secretos) y emitir manifiesto de solo lectura:
python - <<'PY'
import hashlib, json, pathlib
root = pathlib.Path("/opt/bakata-host-agent-pkg-<sha12>")
rows = [{"path": str(p.relative_to(root)), "bytes": p.stat().st_size,
         "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
        for p in sorted(root.rglob("*")) if p.is_file()]
pathlib.Path("/opt/bakata-host-agent-pkg-<sha12>.manifest.json").write_text(
    json.dumps(rows, indent=1, sort_keys=True))
print(len(rows), "files")
PY
```

Instalar = copiar el paquete a un directorio nuevo inmutable y apuntar
`/opt/bakata-host-agent` a él (rename atómico del enlace/dir), nunca
sobreescribir in situ: así el rollback (§2.7) es volver al paquete anterior.

### 2.3 Usuario y directorios

```bash
id bakata-agent >/dev/null 2>&1 || useradd --system --no-create-home \
  --shell /usr/sbin/nologin --user-group bakata-agent
install -d -m 0755 -o root -g root /opt/bakata-host-agent
# 0750 root:bakata-agent: el agente solo puede atravesar el directorio y
# leer identity.json (0644 root, §2.4); no puede escribir aquí ni leer los
# .env, que siguen root:root 0600 (§2.5).
install -d -m 0750 -o root -g bakata-agent /etc/bakata/host-agent
# Custodia de políticas: SIEMPRE root:root 0700, con ficheros root
# 0400/0600, bajo el padre root-owned anterior. Nunca bajo
# /var/lib/bakata/host-agent: ese estado es escribible por bakata-agent,
# que podría reemplazar/sustituir la custodia aunque el subdirectorio
# fuera root:root.
install -d -m 0700 -o root -g root /etc/bakata/host-agent/policy
install -d -m 0700 -o bakata-agent -g bakata-agent /var/lib/bakata/host-agent
install -d -m 0700 -o bakata-agent -g bakata-agent /var/lib/bakata/host-agent/claims
install -d -m 0700 -o bakata-agent -g bakata-agent /var/lib/bakata/host-agent/consumed
install -d -m 0700 -o bakata-agent -g bakata-agent /var/lib/bakata/host-agent/quarantine
# Lock del guard local: fichero regular PREEXISTENTE propiedad del agente
# 0600, no creado al vuelo por ninguna unit. La unit root de staging abre
# este mismo fichero en sitio y, en modo root, `LocalState` entrega todo
# lo que crea/reemplaza (high-water, claims, consumed, quarantine, lock si
# lo creara, directorios) al propietario fijado aquí en el aprovisionamiento
# (`bakata-agent`, derivado del propio directorio de estado; sin flag CLI).
# Sin esta preprovisión un stage root dejaría custodia root-owned 0600 que
# el agente no puede leer (EACCES -> `blocked/local-state-invalid`).
install -m 0600 -o bakata-agent -g bakata-agent /dev/null \
  /var/lib/bakata/host-agent/lock
# Custodia compartida que la unit root de staging necesita (§2.6): sin estas
# rutas preexistentes la unit no arranca o stage bloquea fail-closed.
# Son prerrequisito del sandbox acreditado de stage (§3.7), no se crean
# al vuelo ni se improvisan en la ventana.
install -d -m 0755 -o root -g root /srv/bakata/releases
install -d -m 0750 -o root -g root /var/backups/bakata-prod-candidate
install -d -m 0755 -o root -g root /var/lib/bakata/production
# Lock compartido de operaciones: fichero regular root 0600 PREEXISTENTE.
# Bajo ProtectSystem=strict la unit root solo puede escribir esta ruta
# exacta (ReadWritePaths); si el fichero no existe, no lo crea.
[ -e /run/lock/bakata-candidate-ops.lock ] \
  || install -m 0600 -o root -g root /dev/null /run/lock/bakata-candidate-ops.lock
```

Gates verificables de propiedad/modo (registrar la salida en el expediente):

```bash
stat -c '%n %U %a' /etc/bakata/host-agent
#   esperado: root 750
stat -c '%n %U %a' /etc/bakata/host-agent/policy
#   esperado: root 700
stat -c '%n %U %a' /etc/bakata/host-agent/policy/<manifest-digest>.json
#   esperado: root 400 (o 600); nunca bakata-agent ni 0644/0664/0666
stat -c '%n %U %a' /srv/bakata/releases /var/backups/bakata-prod-candidate \
  /var/lib/bakata/production /run/lock/bakata-candidate-ops.lock
#   esperado: releases root 755; backups root 750; production root 755;
#   lock root 600 y fichero regular preexistente
stat -c '%n %U %a' /var/lib/bakata/host-agent /var/lib/bakata/host-agent/lock \
  /var/lib/bakata/host-agent/claims /var/lib/bakata/host-agent/consumed \
  /var/lib/bakata/host-agent/quarantine
#   esperado: bakata-agent 700 (directorios) y bakata-agent 600 (lock);
#   debe seguir igual tras el primer stage root (§3.7)
sudo -u bakata-agent test -r /etc/bakata/host-agent/identity.json
sudo -u bakata-agent test ! -r /etc/bakata/host-agent/<instancia>.env
# Estado compartido usable por AMBOS usuarios antes de habilitar units:
sudo -u bakata-agent test -r /var/lib/bakata/host-agent/lock
sudo -u bakata-agent test -w /var/lib/bakata/host-agent/lock
sudo -u bakata-agent test -w /var/lib/bakata/host-agent/claims
sudo -u bakata-agent test -w /var/lib/bakata/host-agent/consumed
sudo -u bakata-agent test -w /var/lib/bakata/host-agent/quarantine
test -r /var/lib/bakata/host-agent/lock
test -w /var/lib/bakata/host-agent/lock
```

Si el directorio de estado no se aprovisionó como `bakata-agent`, un
`LocalState` root deriva su propietario de sí mismo (root) y el agente
quedará bloqueado fail-closed (`blocked/local-state-invalid`, sin
excepción cruda ni crash-loop): el gate anterior debe dar PASS **antes**
de habilitar cualquier unit. Esta entrega root→agente no toca la custodia
root de políticas (`/etc/bakata/host-agent/policy` sigue root:root 0700,
ficheros root 0400/0600, sin flag que la degrade).

El marcador de activación (`/etc/bakata/runtime-consumes-current`) y el
journal (`/var/lib/bakata/production/release-journal.json`) se **verifican**,
no se crean en este paso: ausentes son estados pinnables (`pending` /
`absent`) registrados en la acreditación de stage; si existen deben ser
fichero regular no-symlink bajo padre root-owned. Crear el marcador a mano
fingiría una activación (`active`) que no ocurrió. El directorio de backups
vacío también bloquea fail-closed: la acreditación de stage exige además
un `backup-*` verificado sembrado en el sandbox (§3.7).

`getent passwd bakata-agent` debe mostrar shell `nologin`, sin home útil y
sin pertenencia a `docker`/grupos privilegiados. El agente nunca escribe
fuera de `/var/lib/bakata/host-agent`; solo la unit root de staging
(`--stage-only`) escribe además `/srv/bakata/releases`, su estado y el lock
compartido, y lee el journal en modo solo lectura. Las unidades
poller/ejecutor no privilegiadas corren con `--no-stage` (§2.6).

### 2.4 Registro de identidad (`identity.json`, root-owned)

Único origen de `host_id`/`epoch` que acepta `host_agent_identity.py`:
JSON canónico, ≤4096 B, campos exactos `schema, host_id, epoch`, sin grupo/
otros escribible y con `st_uid == 0` en POSIX (lo exige el loader):

```bash
EPOCH=<entero-aprovisionado-por-operador>
python3 - "$EPOCH" <<'PY'
import json, pathlib, sys
row = {"schema": "bakata-host-agent-registry-v1",
       "host_id": "bakata-prod-4gb", "epoch": int(sys.argv[1])}
p = pathlib.Path("/etc/bakata/host-agent/identity.json")
p.write_bytes(json.dumps(row, sort_keys=True,
                         separators=(",", ":")).encode())
p.chmod(0o644)
PY
```

(modo `0644` root:root — nunca `0664/0666` — y verificar con
`host_agent_cli.py status` en offline, que no usa AWS ni exige
`--registry` por diseño — `status` no usa el registro, solo lee el
high-water local —, más el gate de
lectura del agente en §3.3 A-4 (directorio `0750 root:bakata-agent` de
§2.3; el `.env` sigue `0600` root e ilegible para el agente). El registro de
identidad completo (fuera del host, en el expediente) añade: epoch, ARN de
ambos roles, ARN de anchor/perfiles, CN por rol, huella SHA-256 del anchor,
SHA del paquete y de cada unit. Ningún secreto en ese registro.

### 2.5 Credenciales de sesión (sin claves largas en el host)

Estado: **implementado offline** (`host_agent_credentials.py`, tests con
signer fake en `scripts/test_bci_host_agent_pollsignal.py`);
**acreditación viva pendiente** (ningún binario real instalado aquí).

Las units fijan `BAKATA_HOST_AGENT_CREDENTIALS_CONFIG` a un fichero de
configuración aprovisionado por el operador (uno por rol:
`/etc/bakata/host-agent/credentials-poller.json` y
`credentials-executor.json`; directorio `0750 root:bakata-agent` de §2.3,
fichero legible solo por root y el agente). Nunca proviene del payload
del slot. Campos exactos: `schema`
(`bakata-host-agent-credentials-v1`), `role` (`poller`|`executor`),
`signer_command` (argv, primer elemento ruta absoluta), `signer_args`
(opcional; placeholders `{certificate}`, `{key}`, `{trust_anchor}`,
`{profile_arn}`, `{role}`, `{ttl_seconds}`), `certificate`, `key`,
`trust_anchor`, `profile_arn` (rutas/ARN por rol), `credentials_file`
(ruta absoluta que el helper mantiene para boto3, p. ej.
`/var/lib/bakata/host-agent/aws-credentials-<rol>`), `ttl_seconds`
(900, único valor aceptado) y `refresh_margin_seconds` (120 por
defecto; el refresco ocurre al quedar ≤120 s). La clave privada del rol
debe ser legible solo por `bakata-agent` (`0600`): el signer corre como
el usuario de la unit; certificado y anchor son públicos (legibles por
el agente). Ningún secreto va en Git ni en esta configuración.

Contrato del signer (lo que A3 debe aprovisionar): un binario real de
Roles Anywhere — el *signing helper* oficial de AWS o un wrapper revisado
y fijado por hash, instalado en una ruta absoluta — invocado **sin
shell** con el argv aprovisionado. Debe imprimir por stdout un único
objeto JSON tipo `credential-process` (`AccessKeyId`,
`SecretAccessKey`, `SessionToken`, `Expiration` ISO-8601 o epoch; se
aceptan también las claves snake_case). Este incremento no inventa ese
binario ni crea anchor/perfiles/certificados: aprovisionarlos (PKI
propia, CN por rol de §1) sigue siendo trabajo A3 bajo autorización.
Procedimiento ejecutable paso a paso (PKI, anchor, roles, perfiles,
helper oficial y configs por rol): `docs/host-agent-signer-accreditation.md`
§1. Ojo al mapearlo al contrato de arriba: `{trust_anchor}` se expande a la
*ruta* del bundle local, así que `--trust-anchor-arn` y `--role-arn` del
helper oficial van como ARN literales por rol en `signer_args` (fijado por
`test_official_signing_helper_argv_shape`).

El helper valida la salida (no vacía, no caducada más allá del margen,
no más longeva que el TTL aprovisionado) y la escribe como fichero de
credenciales compartidas INI `[default]` `0600` atómico (temp en el
mismo directorio, fsync de fichero, rename, fsync de directorio), más un
sidecar de metadatos sin secretos
(`<credentials_file>.metadata.json`: rol, `access_key_id`, expiración).
Al invocarlo (`host_agent_credentials.py ensure --config <fichero>`)
imprime solo metadatos. Dentro del flujo de la unit, `host_agent_cli.py`
asegura el helper antes de construir el cliente S3, apunta
`AWS_SHARED_CREDENTIALS_FILE` al fichero mantenido y, en `poll-signal`
continuo, lo re-asegura antes de cada ciclo reconstruyendo el cliente
si las credenciales rotaron. **Fail-closed**: signer ausente, caída,
salida inválida/caducada o configuración inválida ⇒ error, borrado de
las credenciales gestionadas caducadas y ningún fallback a SSM, IMDS,
perfil por defecto, variables del operador ni `/root/.aws/credentials`.
El entorno del hijo signer se sanitiza (sin `AWS_*` heredado).

### 2.6 Units

```bash
install -m 0644 infra/host-agent/systemd/bakata-host-agent-poller@.service \
  /etc/systemd/system/
install -m 0644 infra/host-agent/systemd/bakata-host-agent-executor@.service \
  /etc/systemd/system/
install -m 0644 infra/host-agent/systemd/bakata-host-agent-signal@.path \
  /etc/systemd/system/
systemctl daemon-reload
systemd-analyze verify /etc/systemd/system/bakata-host-agent-poller@.service
systemd-analyze verify /etc/systemd/system/bakata-host-agent-executor@.service
systemd-analyze verify /etc/systemd/system/bakata-host-agent-signal@.path
```

- Poller: `Type=simple`, continuo, con `--no-stage`. El modo `poll-signal`
  ya está **implementado offline** (lee solo el slot con la sesión del
  poller, escribe `signal.json`/`poller-signal.json` locales solo ante una
  versión `ready` nueva y nunca procesa la entrega); la **acreditación
  viva sigue pendiente** (gate A-2), así que no habilitar la unit hasta
  acreditarla en sandbox autorizado con la identidad y el signer reales
  de §§1/2.5 aprovisionados.
- Ejecutor: `Type=oneshot`, sin timer, con `--no-stage`. El disparo
  automático ya no es un `systemctl start` manual: la unit
  `bakata-host-agent-signal@.path` (**implementada offline, no
  instalada**; su activación en vivo es el gate A-2) vigila
  `PathChanged=/var/lib/bakata/host-agent/signal.json` —exactamente el
  `<state-dir>/signal.json` que escribe `PollSignaler`— con
  `Unit=bakata-host-agent-executor@%i.service`, sin directiva
  `AccuracySec` (systemd 255 la ignora en `[Path]`, ver §4) y
  `WantedBy=multi-user.target`. La cadencia la marca el poller
  (120 s ±15 s), no la `.path`: `PathChanged` es event-driven sobre
  el fichero local y no hay sondeo periódico que estrechar.
  systemd nunca parsea la señal ni ejecuta shell/payload: solo observa
  el cambio del fichero; el ejecutor sigue reclamando desde S3 con su
  sesión propia y revalidando slot/aprobación —la señal local nunca es
  autoridad—. Cada arranque que consume = una sesión de ejecutor nueva
  y estrechada: tras leer la operación del slot, el runtime pide el
  cliente con la session policy exacta de esa operación
  (`host_agent_session_policy.py`, implementado offline) y solo ese
  cliente lee approval/artifact y reclama/recibe; si el proveedor real
  no puede imponerla, bloquea `session-policy-unavailable` sin reclamar
  ni ejecutar (fail-closed, sin fallback al cliente base amplio, que
  solo lee el slot exacto). La imposición efectiva por Roles
  Anywhere/STS sigue siendo gate de acreditación viva (A-2/A-5).
  Sin executor de stage cableado, una entrega
  `release.stage` se rechaza antes de reclamarla: nunca quema una
  operación que no puede ejecutar. El arranque manual
  (`systemctl start bakata-host-agent-executor@sandbox.service`) queda
  como acción del operador solo dentro de la ventana de acreditación y
  cuando no hay fichero de señal (poller no instalado); con señal
  presente pasa por el mismo gate de consumo descrito abajo.
- Anti-bucle del disparo: tras un resultado definitivo, el ejecutor
  deja la marca durable `consumed-signal.json` (identidad exacta de la
  señal, `0600`, fsync de fichero y directorio, vía
  `LocalState.mark_signal_consumed`) además de las barreras existentes
  (high-water, claim, marca de entrada, cuarentena por versión/hash).
  Si la `.path` vuelve a disparar por la misma señal sin cambios, el
  gate de `poll` responde `skipped/signal-already-consumed` **antes**
  de construir cliente S3, sesión o `Agent`: segunda pasada, cero
  re-ejecuciones. Resultados transitorios (no disponible, `busy`,
  bloqueos sin recibo) no marcan consumo y dejan reintento al siguiente
  arranque. Un slot inválido a nivel poll cuarentenado con éxito
  (`quarantine_invalid` verdadero, propagado por `run_poll`) también
  consume la señal, análogo a `idle`: la entrega señalada ya no es el
  slot vigente o quedó en cuarentena por versión/hash y nunca se
  re-parsea; si la cuarentena falla, no hay consumo. El gate lee
  `consumed-signal.json` incondicionalmente antes del cortocircuito
  por ausencia de señal: una marca corrupta falla cerrado (error
  local, sin tocar S3) incluso sin `signal.json`, mientras que el
  `poll` manual legítimo sin señal y sin marca sigue funcionando. El
  ejecutor **nunca borra ni toca `signal.json`**: borrarlo o
  reemplazarlo es en sí un `PathChanged` que re-dispararía la unit en
  bucle; lo deja intacto y el `PollSignaler` solo lo reescribe ante una
  identidad `ready` nueva, que es el siguiente disparo legítimo. La
  unit root de stage (`bakata-host-agent-stage@.service`) no se activa
  por esta vía: sigue separada, con su propio `run --stage-only`.
- Staging root (`bakata-host-agent-stage@.service`, propuesta no instalada
  en este incremento): `Type=simple` como root con `--stage-only` y
  `--policy-root /etc/bakata/host-agent/policy`. Ejecuta **solo**
  `release.stage`; cualquier otro tipo (`observe` incluido) se omite sin
  reclamar, sin cuarentenar y sin marcar. Exige aprovisionados antes los
  gates de §2.3 (custodia compartida completa) y las verificaciones de
  `systemd-analyze verify` equivalentes; el journal queda solo lectura.

### 2.7 Rollback (ensayado en sandbox antes de acreditar)

1. `systemctl stop`/disable de poller, ejecutor y path unit
   (`bakata-host-agent-signal@<instancia>.path`: parar primero el
   watcher para que ninguna señal nueva rearme el ejecutor); verificar
   que no queda sesión de ejecutor (el proceso muere con la unit; las
   credenciales caducan ≤900 s).
2. Repuntar `/opt/bakata-host-agent` al paquete anterior (o retirar el
   enlace); `daemon-reload`. No borrar `/var/lib/bakata/host-agent`:
   high-water, marcas y cuarentena son evidencia y barrera anti-replay.
3. Retirar las units instaladas de este cambio; conservar una copia con hash.
4. En AWS (solo con autorización): deshabilitar perfiles afectados y/o
   aplicar Deny temporal a los roles; subir epoch en el registro antes de
   cualquier reinstalación. Revocar certificado vía CRL si hay sospecha.
5. rollback ≠ reenvío: una operación ya marcada nunca se re-ejecuta al
   volver; se reconcilia por observación (claim/recibo/journal).

## 3. Acreditación PASS/FAIL (sandbox, MVP `observe`)

Alcance inicial: solo `observe` (`host-health`, `release-state`,
`backup-status`). `release.stage` se acredita **después**, cuando su
revisión independiente cierre (§3.8). Acreditar `observe` no acredita
`stage` ni `install`.

### 3.1 Definiciones

- **Ventana válida**: ciclo de sondeo de 4 min con resultado cerrado
  (`idle`/`ready` procesado con recibo, o `unavailable`/`invalid`
  correctamente clasificado y en cuarentena). % válidas = válidas/total.
- **ready→claim**: `claimed_at` del claim menos `not_before` del slot,
  en segundos UTC del recibo/claim (reloj del sandbox sincronizado, skew ≤5 s).
- **Ejecución**: contador del perfil inyectado / entradas de journal del
  sandbox; cada `operation_id` admite como máximo 1.

### 3.2 Gates previos

| Gate | Criterio | PASS si |
|---|---|---|
| A-0 | IAM + bucket | propuesta aprobada aplicada tal cual (readback de roles/trusts/perfiles y Deny de §1 coincide con el JSON; `activation` sigue siendo decisión separada, no un flag en Git) |
| A-1 | Paquete | manifiesto SHA-256 del §2.2 verificado en el host; `bci fast` verde del SHA exacto; estado local vacío y high-water ausente al iniciar |
| A-2 | Split real | modo signal-only del poller **implementado offline** (`poll-signal`; tests `test_bci_host_agent_pollsignal.py`: ready nuevo señala una vez, misma versión no re-señala, idle no señala, inválido bloquea local sin escrituras S3, cero claim/recibo/proceso) y disparo automático **implementado offline** (`bakata-host-agent-signal@.path` + marca `consumed-signal.json`; tests: la `.path` vigila exactamente el `signal.json` de `PollSignaler`, una señal nueva dispara el ejecutor exactamente una vez, el re-disparo con la misma señal no re-ejecuta, sin señal no hay invocación) — **acreditación viva pendiente**: el PASS de este gate exige además ensayarlo en vivo en sandbox autorizado (A-5/A-12; `systemd-analyze verify`/enable de la `.path` y permisos systemd reales incluidos), nunca solo el código offline; un ensayo combinado solo-executor **no** acredita el canal split |
| A-3 | Reloj | `chronyc tracking` (o equiv.) con offset ≤5 s y salto cero durante la ventana |

### 3.3 Procedimiento (registrar inicio/fin UTC y SHA en cada paso)

| Paso | Acción | PASS | FAIL |
|---|---|---|---|
| A-4 humo offline + identidad legible | `host_agent_cli.py status` sin red ni credenciales: imprime high-water local (ninguno al inicio); identidad legible por el agente y entorno no legible: `sudo -u bakata-agent test -r /etc/bakata/host-agent/identity.json` (exit 0) y `sudo -u bakata-agent test ! -r /etc/bakata/host-agent/<instancia>.env` (exit 0; `.env` sigue `0600` root bajo directorio `0750 root:bakata-agent`); gates `stat -c '%n %U %a'` de §2.3 en PASS | exit 0 en los tres, sin llamada AWS (log de red del sandbox vacío) | cualquier intento de red/SSO, identity no legible por el agente, `.env` legible por el agente o modo/propietario distinto del esperado |
| A-5 negativos IAM en vivo | con sesión poller: `PutObject` de claim, `GetObjectVersion` de approval, `GetObject` de claim ajeno → deben dar denegado; con sesión ejecutor: `GetObject` slot de **otro host**, `PutObject` slot, `ListBucket`, `DeleteObject`, `ssm:SendCommand` → denegado; con la sesión estrechada por `operation_id` de §4 (gap 1), `PutObject`/`GetObject` de claim/recibo de **otra** `operation_id`, `GetObjectVersion` de approval/artifact ajenos y cualquier otro prefijo/host → denegado. Registrar código de error + `eventID` de CloudTrail por intento y conteo de versiones antes/después | 100 % denegados y 0 objetos/versiones nuevos | cualquier permitido o creado |
| A-6 observe feliz | publicar en el slot del sandbox una operación `observe/host-health` aprobada (aprobación fijada por VersionId+SHA); esperar al ejecutor; leer recibo | recibo `succeeded`, `deployment_verified=false`, `execution_authorized=false`, perfil y pins correctos; ready→claim p95 ≤180 s en la ventana | recibo ausente/otro estado/misma operación ejecutada 2× |
| A-7 ventana | 7 días en piloto productivo (sandbox largo: mínimo 24 h y ≥360 ciclos) sin detener al agente | ≥99 % ventanas válidas; alerta por ausencia ≤5 min demostrada (matar el poller 6 min y comprobar alerta); p95 ready→claim ≤180 s | cualquier umbral incumplido o ventana sin datos contada como éxito |
| A-8 replay/reinicio | reinyectar la misma entrega 3×; reiniciar el ejecutor entre claim y efecto (crash inyectado tras la marca local); reiniciar el poller | ejecuciones=1, claims=1 versión, recibos=1 versión; tras crash solo recibo `blocked/entry-already-consumed` o reconciliación, nunca 2ª ejecución | cualquier 2ª ejecución o recibo duplicado distinto |
| A-9 hostiles | slot con checksum corrupto, host extranjero, secuencia regresiva, ventana caducada, `operation_id` de otro host | cuarentena por versión/hash o bloqueo cerrado; ejecuciones=0; nada borrado ni movido en S3 | ejecución, parseo repetido sin cuarentena o error tratado como vacío |
| A-10 recursos | medir `MemoryPeak`/`CPUUsageNSec` de cgroup por unit durante A-7 | poller p95 RSS ≤64 MiB y CPU media <1 % vCPU; ejecutor sin OOM ni disco fuera de cuotas | cualquier exceso sostenido (un pico de arranque se anota, no se promedia en silencio) |
| A-11 revocación | deshabilitar perfil poller; comprobar que sesiones nuevas fallan y las vivas caducan ≤900 s; rehabilitar solo por cambio registrado | denegación inmediata de nuevas sesiones; ninguna acción tras caducidad | sesión nueva emitida tras deshabilitar |

### 3.4 Prueba con SSO/SSM deshabilitado (obligatoria, A-12)

En el sandbox desechable (nunca en PROD):

1. `systemctl stop amazon-ssm-agent` y verificar servicio parado.
2. Mover `/root/.aws/credentials` (y caches SSO del usuario operador) fuera
   del alcance del agente, p. ej. `mv /root/.aws/credentials /root/.aws/credentials.disabled-by-accreditation`
   conservando copia sellada para rollback del sandbox; `env -i` con solo
   `PATH`, `PYTHONPATH` y las variables del helper de §2.5 al lanzar la unit.
3. Esperar **más de 900 s** (TTL de la sesión Roles Anywhere y, por
   construcción del ensayo, más que cualquier credencial SSM cacheada que
   pudiera seguir viva al parar el agente), y al menos 2 ciclos de sondeo.
4. Ejecutar A-6 completo (`observe` de punta a punta) en esas condiciones.
5. Consultar CloudTrail en la ventana: 0 eventos `ssm.amazonaws.com`
   atribuidos a la identidad del agente y 0 `SendCommand`/`StartSession`
   del sandbox. (El mantenimiento del agente SSM de emergencia, si el
   sandbox lo tuviera activo por otra vía, se clasifica aparte y no cuenta
   como rutinario; en este ensayo debe estar parado.)
6. PASS solo si A-6 pasa **y** no hay ningún evento SSM atribuido. Si el
   agente depende de `/root/.aws/credentials` o de un token SSO, FAIL y el
   canal no es acreditables hasta arreglar la identidad.

El equivalente offline de este ensayo ya existe y pasa sin AWS
(`SandboxSsmDisabledTests` en `scripts/test_bci_host_agent_pollsignal.py`:
fichero de credenciales por defecto inexistente, `boto3.Session.client`
registrador que falla ante `ssm`/`ssmmessages`, credenciales solo vía
helper fake; flujo publicar → `poll-signal` señala sin claim → el
ejecutor reclama/marca/recibo → segunda pasada no re-señala ni
re-ejecuta). Eso acredita el **código**, no la instalación: el PASS
anterior exige el sandbox vivo descrito arriba.

**Medición de uso rutinario SSM (arnés offline, post-instalación).**
`host_agent_ssm_meter.py` cuenta `SendCommand` (y eventos SSM totales)
en ventanas `(fin-7d, fin]` y `(fin-30d, fin]` a partir de exportaciones
ya obtenidas de CloudTrail/Cost Explorer — sin llamadas AWS propias:

```bash
python infra/host-agent/host_agent_ssm_meter.py \
  --events cloudtrail-ssm-export.json --costs cost-explorer-ssm.json \
  --as-of 2026-12-16T12:00:00+00:00
```

Baseline ya medido antes de la migración: ~8006 `SendCommand`/30 días y
USD 16.214/30 días (el arnés trae esos valores y reporta el delta). La
medición post-migración real (misma consulta, ventana equivalente tras
la instalación autorizada) queda como **gate posterior a la
instalación**: no se afirma ninguna reducción hasta ejecutarla con
datos vivos.

### 3.5 Evidencia esperada (bundle por ensayo, sin secretos ni PII)

- SHA del paquete + manifiesto de hashes (§2.2) y readback IAM (roles,
  trusts, perfiles, Deny) con fecha UTC y `eventID`/consulta CloudTrail.
- `identity.json` (hash), units instaladas (hash), salida de
  `systemd-analyze verify` y `systemd-analyze security` si aplica.
- Por operación: slot VersionId+SHA-256+ETag, approval VersionId+SHA-256,
  claim y recibo VersionId+SHA-256, tiempos, estado/razón cerrados.
- Resultados A-4…A-12 con PASS/FAIL/INCIERTO y fuente; conteos de
  ejecuciones/versiones; métricas de A-7/A-10 con la consulta usada.
- Log saneado de journal (sin tokens, sin payloads completos) y resultado
  del rollback ensayado (§2.7) en el sandbox.

### 3.6 Declarar el canal pull acreditado

Solo cuando **todos** se cumplen a la vez; cualquier FAIL o INCIERTO = no
acreditado (se extiende la ventana, no se baja el umbral):

1. A-0…A-12 en PASS para `observe`, con bundle §3.5 revisado por una
   persona distinta de quien instaló/ejecutó.
2. Full CI verde del SHA exacto instalado y aprobación del propietario.
3. Deny de bucket aplicadas y negativos A-5 en vivo (no solo fixture).
4. Prueba A-12 (SSM parado >900 s, sin credenciales SSM) y revocación A-11.
5. En piloto productivo: A-7 sostenido 7 días (≥99 %, alerta ≤5 min,
   p95 ready→claim ≤180 s) sin operación fuera de catálogo.

La acreditación se declara **por alcance**: «canal pull acreditado para
`observe`» ≠ stage ≠ install. Cada alcance necesita su fila completa.

### 3.7 Stage (bloqueado hasta cerrar su revisión)

Cuando la revisión independiente de `release.stage` cierre y haya Full CI
del SHA exacto, añadir a la tabla anterior, en sandbox con SSM parado
(A-12 repetido): dos artefactos BPR exactos reproducidos con el mismo
resultado; cero y dos candidatos bloquean antes de promover; digest/
política/backup equivocados bloquean; predecesor sigue operativo; máximo
un directorio `<sha>-<manifest>` por SHA; `current` intacto (sin switch,
sin consumo de CID, sin latch). Hasta entonces `release.stage` en vivo
es FAIL por gate, aunque el código offline pase sus tests.

Acreditación del estado compartido root↔agente (dos UID reales, obligatoria
dentro de §3.7): con el aprovisionamiento de §2.3 (directorios y `lock`
`bakata-agent`), ejecutar en orden `observe→stage→observe` con secuencias
crecientes, cada operación exactamente una vez (root solo procesa el
`release.stage`; el agente, los dos `observe`):

1. `observe` (n) como `bakata-agent`: PASS si ejecuta 1 vez y su recibo es
   el único.
2. `release.stage` (n+1) como root: PASS si promueve 1 vez y ningún fichero
   del estado compartido queda root-owned (repetir aquí los `stat`/`test
   -r`/`-w` por ambos usuarios de §2.3).
3. `observe` (n+2) como `bakata-agent`: PASS si ejecuta 1 vez.

PASS global: cero `EACCES`/`PermissionError`, cero
`blocked/local-state-invalid` por ownership, conteos 1/1/1. FAIL: cualquier
fichero root-owned `0600` en `/var/lib/bakata/host-agent`, cualquier
segunda ejecución o cualquier bloqueo de este origen. El equivalente
offline es `test_root_stage_shared_state_two_uids_observe_stage_observe`
(`scripts/test_bci_host_agent.py`): exige euid 0 en Linux (skip honesto en
Windows/usuario normal), procesa la misma secuencia entregando cada
fichero al segundo UID y reabre `LocalState` como ese UID tras cada fase.

## 4. Gaps abiertos (no resueltos por este incremento)

1. Modo `poll-signal` del poller: **implementado offline**
   (`host_agent_poll_signal.py`; señala localmente una vez por versión
   `ready` nueva y bloquea local sin escrituras ante slot inválido/no
   disponible). El disparo local automático del ejecutor desde la señal
   también está **implementado offline, sin instalar**:
   `systemd/bakata-host-agent-signal@.path` (`PathChanged` sobre
   `<state-dir>/signal.json`, `Unit=bakata-host-agent-executor@%i.service`,
   sin directiva `AccuracySec`, `WantedBy=multi-user.target`; sin shell ni payload,
   la señal nunca es autoridad) más la marca durable
   `consumed-signal.json` que hace no-op un re-disparo de la misma señal
   (§2.6). Pendiente: la acreditación viva de A-2 (instalar/verificar/
   habilitar la `.path` en sandbox autorizado y probar permisos systemd
   reales) y, como cambio separado de instalación, nada de esto está
   activado en ningún host. La directiva `AccuracySec` se retiró de
   la unit: systemd 255 la ignora en `[Path]` (`systemd-analyze verify`
   sobre copia temporal avisaba `Unknown key name 'AccuracySec' in
   section 'Path', ignoring`, con salida 0) —`PathChanged` es
   event-driven y no hay sondeo periódico que estrechar—; la cadencia
   la marca el poller (120 s ±15 s), no la `.path`. El verify de la
   instalación autorizada sigue siendo obligatorio (§2.6). Session narrowing por
   `operation_id`: **implementado offline**
   (`host_agent_session_policy.py` genera y valida la policy exacta —
   slot exacto en lectura, approvals/artifacts solo por las claves
   fijadas de la operación, `claims/<operation_id>.json` y
   `receipts/<operation_id>.json` create-only con `If-None-Match`/AES256,
   sin `List`/`Delete` ni otros hosts/prefijos — como subconjunto de la
   identity policy propuesta, sin ningún `Allow` nuevo; el runtime pide
   el cliente estrechado tras leer el slot y, si el proveedor no puede
   imponer la policy, bloquea `session-policy-unavailable` sin reclamar
   ni ejecutar; tests con fake STS/boto3 que registran la policy pedida
   en `scripts/test_bci_host_agent_session_policy.py`). Pendiente: la
   imposición efectiva en vivo por Roles Anywhere/STS (signer/trust/broker
   reales de A3 más acreditación en sandbox) sigue siendo gate de
   acreditación viva (A-2/A-5/A-12), igual que la instalación de units;
   hasta acreditarla, el ejecutor falla cerrado en vez de asumir el rol
   amplio en silencio.
2. Helper de credenciales Roles Anywhere en el host: **implementado
   offline** (`host_agent_credentials.py`, renovación 900 s/120 s, sin
   fallback, tests con signer fake/script temporal). Pendiente de A3:
   aportar el binario signer real (signing helper oficial o wrapper
   revisado, fijado por hash en la configuración aprovisionada de §2.5),
   la PKI/anchor/perfiles por rol y su instalación; sin eso no hay
   acreditación viva de la identidad propia. Procedimiento listo para
   autorización: `docs/host-agent-signer-accreditation.md` §1.
3. Aplicación real de roles/anchor/perfiles/Deny de bucket: requiere
   autorización y readback en vivo; la propuesta validada offline no prueba
   autorización efectiva. La acreditación viva A-12 (SSM parado >900 s sin
   credenciales SSM, conteo CloudTrail == 0, rollback) tiene procedimiento
   exacto y medible en ese mismo documento, §2.
4. Escritor del slot/aprobaciones en Control y autenticación del propietario:
   fuera de alcance aquí (contrato Ed25519 en `docs/host-agent-ed25519-contract.md`).
5. `release.stage` en vivo: condicionado a que cierre su revisión
   independiente (§3.7); este runbook no lo da por acreditado.
