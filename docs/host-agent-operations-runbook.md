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
| Colector y comparador A12-6 | `infra/host-agent/host_agent_a12.py` |
| Arnés offline de conteo SSM 7/30 d | `infra/host-agent/host_agent_ssm_meter.py` |
| Units propuestas (no instaladas) | `infra/host-agent/systemd/bakata-host-agent-poller@.service`, `bakata-host-agent-executor@.service`, `bakata-host-agent-signal@.path` (disparo automático offline del ejecutor, ver §2.6/§4), `bakata-host-agent@.service` (combinada), `bakata-host-agent-stage@.service` (stage root) |
| Contrato Ed25519 (sin claves) | `docs/host-agent-ed25519-contract.md` |

## 1. Identidad IAM propia (resumen)

Dos roles separados, un solo host (`bakata-prod-4gb`), un solo prefijo
(`observability/host-agent/bakata-prod-4gb/`), cuenta `765761474007`,
región `us-east-1`, bucket de Control existente.

| Rol | Sesión | Permiso máximo (identidad) | Sesión estrechada |
|---|---|---|---|
| `BakataHostAgentPoller` | continua, TTL efectivo 900 s (perfil), renovable; máximo IAM del rol 3600 s | `s3:GetObject` **solo** `slot.json` exacto | igual (1 sentencia) |
| `BakataHostAgentExecutor` | a demanda por operación, TTL efectivo 900 s (perfil/STS); máximo IAM del rol 3600 s | `GetObject` slot/claims/receipts del prefijo; `GetObjectVersion` approvals/artifacts; `PutObject` create-only (`If-None-Match: *`, AES256) claims/receipts | sesión estrechada a **una** `operation_id` exacta — slot exacto, approvals/artifacts solo por claves fijadas, claim/recibo exactos create-only (`host_agent_session_policy.build_session_policy`; implementado offline, imposición viva pendiente) |

El máximo IAM del rol es **3600 s** (mínimo y defecto de IAM: un
máximo de 900 s no puede crearse); el TTL efectivo de 900 s lo fijan
la duración del perfil Roles Anywhere y la duración de la sesión STS,
no ese máximo.

Confianza: **solo** Roles Anywhere con trust anchor propio del Host Agent;
CN por rol (`bakata-host-agent-poller-bakata-prod-4gb` /
`bakata-host-agent-executor-bakata-prod-4gb`), `aws:SourceAccount` fijo,
`aws:SourceArn` = anchor de ese rol, y acciones exactamente
`sts:AssumeRole`, `sts:TagSession`, `sts:SetSourceIdentity` (mismo
servicio/CN/anchor; no amplían ningún permiso S3). Prohibido: principal, condición o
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

### 2.3 Usuarios y directorios (separación poller/ejecutor)

Poller y ejecutor son **UID distintos** (`bakata-poller`,
`bakata-executor`), sin grupos suplementarios, cada uno con su estado
privado, su config de credenciales, su clave de signer y su caché de
credenciales inalcanzables para el otro. Lo único compartido son dos
ficheros de identificadores/hashes: `signal.json` (lo escribe el
poller en su directorio compartido; el ejecutor solo lo lee) y
`consumed-signal.json` (lo escribe el ejecutor en el suyo; el poller
solo lo lee). Ningún servicio escribe sobre el estado del otro. La
unit raíz de staging mantiene su propio caché root (abajo) y comparte
con el ejecutor únicamente el directorio de estado del ejecutor
(secuencia dos-UID stage↔ejecutor de §3.7, intacta).

```bash
id bakata-poller >/dev/null 2>&1 || useradd --system --no-create-home \
  --shell /usr/sbin/nologin --user-group bakata-poller
id bakata-executor >/dev/null 2>&1 || useradd --system --no-create-home \
  --shell /usr/sbin/nologin --user-group bakata-executor
install -d -m 0755 -o root -g root /opt/bakata-host-agent
# 0751 root:root: ambos servicios solo pueden *atravesar* (x para
# otros, sin listar) hacia rutas concretas cuya lectura gatea el modo
# del fichero (identity.json 0644 root, §2.4; configs 0640 de su
# servicio, §2.5; .env root:root 0600 ilegible para ambos).
install -d -m 0751 -o root -g root /etc/bakata/host-agent
# Custodia de políticas: SIEMPRE root:root 0700, con ficheros root
# 0400/0600, bajo el padre root-owned anterior. Nunca bajo
# /var/lib/bakata/host-agent: ese estado es escribible por
# bakata-executor, que podría reemplazar/sustituir la custodia aunque
# el subdirectorio fuera root:root.
install -d -m 0700 -o root -g root /etc/bakata/host-agent/policy
# PKI por servicio (claves 0600 de su UID en signer doc §1.1):
# subdirectorio 0700 del servicio; el padre solo deja atravesar.
install -d -m 0751 -o root -g root /etc/bakata/host-agent/pki
install -d -m 0700 -o bakata-poller -g bakata-poller /etc/bakata/host-agent/pki/poller
install -d -m 0700 -o bakata-executor -g bakata-executor /etc/bakata/host-agent/pki/executor
install -d -m 0700 -o root -g root /etc/bakata/host-agent/pki/stage
# Estado privado del EJECUTOR (compartido solo con stage root):
install -d -m 0700 -o bakata-executor -g bakata-executor /var/lib/bakata/host-agent
install -d -m 0700 -o bakata-executor -g bakata-executor /var/lib/bakata/host-agent/claims
install -d -m 0700 -o bakata-executor -g bakata-executor /var/lib/bakata/host-agent/consumed
install -d -m 0700 -o bakata-executor -g bakata-executor /var/lib/bakata/host-agent/quarantine
# Estado privado del POLLER:
install -d -m 0700 -o bakata-poller -g bakata-poller /var/lib/bakata/host-agent-poller
install -d -m 0700 -o bakata-poller -g bakata-poller /var/lib/bakata/host-agent-poller/claims
install -d -m 0700 -o bakata-poller -g bakata-poller /var/lib/bakata/host-agent-poller/consumed
install -d -m 0700 -o bakata-poller -g bakata-poller /var/lib/bakata/host-agent-poller/quarantine
# Directorios compartidos de señal/confirmación: dueño = el único que
# escribe; 0751 deja al otro solo atravesar (x) y leer el fichero
# compartido 0644 de identificadores. Sin escritura cruzada.
install -d -m 0751 -o bakata-poller -g root /var/lib/bakata/host-agent-signal
install -d -m 0751 -o bakata-executor -g root /var/lib/bakata/host-agent-consumed
# Caché de credenciales de stage: root exclusivo, fuera del estado
# escribible por el agente (la config credentials-stage.json de §2.5
# apunta aquí; la unit stage lo lleva en ReadWritePaths).
install -d -m 0700 -o root -g root /var/lib/bakata/host-agent-stage
# Lock del guard local del ejecutor: fichero regular PREEXISTENTE
# propiedad de bakata-executor 0600, no creado al vuelo por ninguna
# unit. La unit root de staging abre este mismo fichero en sitio y,
# en modo root, `LocalState` entrega todo lo que crea/reemplaza
# (high-water, claims, consumed, quarantine, lock si lo creara,
# directorios) al propietario fijado aquí en el aprovisionamiento
# (`bakata-executor`, derivado del propio directorio de estado; sin
# flag CLI). Sin esta preprovisión un stage root dejaría custodia
# root-owned 0600 que el ejecutor no puede leer
# (EACCES -> `blocked/local-state-invalid`).
install -m 0600 -o bakata-executor -g bakata-executor /dev/null \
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
#   esperado: root 751
stat -c '%n %U %a' /etc/bakata/host-agent/policy
#   esperado: root 700
stat -c '%n %U %a' /etc/bakata/host-agent/policy/<manifest-digest>.json
#   esperado: root 400 (o 600); nunca un servicio ni 0644/0664/0666
stat -c '%n %U %a' /etc/bakata/host-agent/pki \
  /etc/bakata/host-agent/pki/poller /etc/bakata/host-agent/pki/executor \
  /etc/bakata/host-agent/pki/stage
#   esperado: root 751 (pki); bakata-poller 700; bakata-executor 700; root 700
stat -c '%n %U %a' /srv/bakata/releases /var/backups/bakata-prod-candidate \
  /var/lib/bakata/production /run/lock/bakata-candidate-ops.lock
#   esperado: releases root 755; backups root 750; production root 755;
#   lock root 600 y fichero regular preexistente
stat -c '%n %U %a' /var/lib/bakata/host-agent /var/lib/bakata/host-agent/lock \
  /var/lib/bakata/host-agent/claims /var/lib/bakata/host-agent/consumed \
  /var/lib/bakata/host-agent/quarantine
#   esperado: bakata-executor 700 (directorios) y bakata-executor 600 (lock);
#   debe seguir igual tras el primer stage root (§3.7)
stat -c '%n %U %a' /var/lib/bakata/host-agent-poller \
  /var/lib/bakata/host-agent-signal /var/lib/bakata/host-agent-consumed \
  /var/lib/bakata/host-agent-stage
#   esperado: bakata-poller 700; bakata-poller 751 (signal);
#   bakata-executor 751 (consumed); root 700 (stage cache)
sudo -u bakata-executor test -r /etc/bakata/host-agent/identity.json
sudo -u bakata-poller test -r /etc/bakata/host-agent/identity.json
sudo -u bakata-poller test ! -r /etc/bakata/host-agent/<instancia>.env
sudo -u bakata-executor test ! -r /etc/bakata/host-agent/<instancia>.env
# Estado del ejecutor usable por bakata-executor Y por root (stage):
sudo -u bakata-executor test -r /var/lib/bakata/host-agent/lock
sudo -u bakata-executor test -w /var/lib/bakata/host-agent/lock
sudo -u bakata-executor test -w /var/lib/bakata/host-agent/claims
sudo -u bakata-executor test -w /var/lib/bakata/host-agent/consumed
sudo -u bakata-executor test -w /var/lib/bakata/host-agent/quarantine
test -r /var/lib/bakata/host-agent/lock
test -w /var/lib/bakata/host-agent/lock
# Separación POSIX por grupos: `id -G <usuario>` debe contener SOLO
# su GID primario (ni un grupo suplementario). `getent passwd` solo
# muestra el GID primario y NO prueba la ausencia de suplementarios;
# si esta comprobación falla, el aprovisionamiento es FAIL y no se
# habilita ninguna unit. La misma regla está fijada offline en
# `host_agent_credentials.group_list_is_primary_only` con dobles
# `id -G` sí/no (`test_service_group_gate_primary_only`).
for svc in bakata-poller bakata-executor; do
  # Ambos rc mandan: un `id` que falla o no devuelve salida es FAIL
  # del gate, nunca un bucle que termina rc=0 con cadenas vacías.
  primary_gid=$(id -g "$svc") || {
    echo "FAIL: uid de $svc sin GID primario (id -g falló)"; exit 1; }
  groups=$(id -G "$svc") || {
    echo "FAIL: uid de $svc sin lista de grupos (id -G falló)"; exit 1; }
  case "$primary_gid" in
    ''|*[!0-9]*)
      echo "FAIL: $svc GID primario no numérico: '$primary_gid'"; exit 1 ;;
  esac
  if [ -z "$groups" ] || [ "$groups" != "$primary_gid" ]; then
    echo "FAIL: $svc grupos='$groups' primario='$primary_gid' (suplementarios prohibidos o sin salida válida)"
    exit 1
  fi
done
# Separación cruzada (ambos sentidos): sin lectura de config/clave/
# caché ajenos y sin escritura en el directorio compartido ajeno.
sudo -u bakata-poller test ! -r /etc/bakata/host-agent/credentials-executor.json
sudo -u bakata-poller test ! -r /etc/bakata/host-agent/pki/executor/executor-client.key
sudo -u bakata-poller test ! -r /var/lib/bakata/host-agent/aws-credentials-executor
sudo -u bakata-poller test ! -w /var/lib/bakata/host-agent-consumed
sudo -u bakata-poller test ! -w /var/lib/bakata/host-agent
sudo -u bakata-executor test ! -r /etc/bakata/host-agent/credentials-poller.json
sudo -u bakata-executor test ! -r /etc/bakata/host-agent/pki/poller/poller-client.key
sudo -u bakata-executor test ! -r /var/lib/bakata/host-agent-poller/aws-credentials
sudo -u bakata-executor test ! -w /var/lib/bakata/host-agent-signal
sudo -u bakata-executor test ! -w /var/lib/bakata/host-agent-poller
```

Si el directorio de estado del ejecutor no se aprovisionó como
`bakata-executor`, un `LocalState` root deriva su propietario de sí
mismo (root) y el ejecutor quedará bloqueado fail-closed
(`blocked/local-state-invalid`, sin excepción cruda ni crash-loop):
el gate anterior debe dar PASS **antes** de habilitar cualquier unit.
Esta entrega root→ejecutor no toca la custodia root de políticas
(`/etc/bakata/host-agent/policy` sigue root:root 0700, ficheros root
0400/0600, sin flag que la degrade).

El marcador de activación (`/etc/bakata/runtime-consumes-current`) y el
journal (`/var/lib/bakata/production/release-journal.json`) se **verifican**,
no se crean en este paso: ausentes son estados pinnables (`pending` /
`absent`) registrados en la acreditación de stage; si existen deben ser
fichero regular no-symlink bajo padre root-owned. Crear el marcador a mano
fingiría una activación (`active`) que no ocurrió. El directorio de backups
vacío también bloquea fail-closed: la acreditación de stage exige además
un `backup-*` verificado sembrado en el sandbox (§3.7).

`getent passwd bakata-poller` y `getent passwd bakata-executor` deben
mostrar shell `nologin`, sin home útil. Eso **no basta** como gate de
separación: el gate vinculante es el bucle `id -G` de arriba —
`id -G <usuario>` debe ser exactamente su GID primario, sin ningún
grupo suplementario (incluidos `docker` o el grupo del otro servicio);
cualquier suplementario es FAIL de aprovisionamiento. El poller solo escribe su estado privado y el directorio de
señal; el ejecutor solo escribe su estado privado y el de consumo;
ninguno escribe sobre el estado del otro. Solo la unit root de
staging (`--stage-only`) escribe además `/srv/bakata/releases`, el
estado compartido del ejecutor, su caché root de credenciales y el
lock compartido, y lee el journal en modo solo lectura. Las unidades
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
lectura de ambos servicios en §3.3 A-4 (directorio `0751 root:root` de
§2.3, solo travesía; el `.env` sigue `0600` root e ilegible para
ambos). El registro de
identidad completo (fuera del host, en el expediente) añade: epoch, ARN de
ambos roles, ARN de anchor/perfiles, CN por rol, huella SHA-256 del anchor,
SHA del paquete y de cada unit. Ningún secreto en ese registro.

### 2.5 Credenciales de sesión (sin claves largas en el host)

Estado: **implementado offline** (`host_agent_credentials.py`, tests con
signer fake en `scripts/test_bci_host_agent_pollsignal.py`);
**acreditación viva pendiente** (ningún binario real instalado aquí).

Las units pasan la ruta de su config **por argumento CLI**
(`--credentials-config /etc/bakata/host-agent/credentials-<rol>.json`
en `ExecStart`), además de fijar
`BAKATA_HOST_AGENT_CREDENTIALS_CONFIG` por `Environment=`: el
argumento manda sobre cualquier valor del `EnvironmentFile` de
instancia (vacío incluido), y `poll-signal`/`run`/stage **fallan
cerrado sin el argumento** antes de construir cliente alguno. Solo
un `poll` manual explícito sin argumento conserva el comportamiento
heredado sin config; ninguna unit aprobada lo omite. Cada fichero de
configuración aprovisionado por el operador es **uno por servicio** y
legible solo por su UID (directorio `0751 root:root` de §2.3, sin
grupos suplementarios): `credentials-poller.json`
(`root:bakata-poller 0640`, legible solo por `bakata-poller`),
`credentials-executor.json` (`root:bakata-executor 0640`, solo por
`bakata-executor`) y `credentials-stage.json` (`root:root 0600`, solo
root: su `role` es `executor` —mismo perfil/rol IAM— pero con clave
`pki/stage/stage-client.key` root y caché
`/var/lib/bakata/host-agent-stage/aws-credentials` en el directorio
root-only §2.3, fuera del estado escribible por el ejecutor). Los
cachés de poller/ejecutor viven en sus estados privados
(`/var/lib/bakata/host-agent-poller/aws-credentials` y
`/var/lib/bakata/host-agent/aws-credentials-executor`). Nunca
proviene del payload del slot. Campos exactos: `schema`
(`bakata-host-agent-credentials-v1`), `role` (`poller`|`executor`),
`signer_command` (argv, primer elemento ruta absoluta), `signer_args`
(opcional; placeholders `{certificate}`, `{key}`, `{trust_anchor}`,
`{profile_arn}`, `{role}`, `{ttl_seconds}`), `certificate`, `key`,
`trust_anchor`, `profile_arn` (rutas/ARN por servicio),
`credentials_file` (ruta absoluta que el helper mantiene),
`ttl_seconds` (900, único valor aceptado), `refresh_margin_seconds`
(120 por defecto; el refresco ocurre al quedar ≤120 s) y
`owner_uid` (opcional: uid numérico de aprovisionamiento que debe
poseer ambos ficheros gestionados — el del servicio poller/ejecutor,
o 0 para el caché root de stage; sin él, en POSIX manda el uid
efectivo del proceso del servicio, que es ese mismo uid dentro de
su unit). La clave
privada de cada servicio debe ser legible solo por su UID (`0600`;
stage: root): el signer corre como el usuario de la unit; certificado
y anchor son públicos (legibles por su servicio). Ningún secreto va en
Git ni en esta configuración.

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
(`<credentials_file>.metadata.json`: rol, `access_key_id`,
expiración y `generation`, el digest de los bytes exactos del
fichero de credenciales).
Al invocarlo (`host_agent_credentials.py ensure --config <fichero>`)
imprime solo metadatos. Dentro del flujo de la unit, `host_agent_cli.py`
neutraliza primero todo el entorno ambiente (`AWS_PROFILE`,
`AWS_DEFAULT_PROFILE`, claves explícitas, endpoints container/web-
identity fuera; `AWS_CONFIG_FILE` fijado al fichero vacío del sistema;
IMDS desactivado), asegura el helper **exigiendo el rol esperado**
(`poller` para `poll-signal`, `executor` para `poll`/`run`/stage) y
lee de vuelta la terna del fichero gestionado validando **ambos**
ficheros al abrirlos: regular, sin symlink, modo exactamente `0600`
(el `0700` también falla) y propietario el uid esperado de
aprovisionamiento por servicio en POSIX, misma generación
(digest del fichero == `generation` del sidecar y access-key
coincidente) y expiración dentro del TTL `(ahora, ahora+900s]` —
una expiración a siete días se rechaza. Esa terna se pasa
**explícitamente** (`aws_access_key_id`/`aws_secret_access_key`/
`aws_session_token`) a las sesiones boto3 base (S3) y STS de la
factory estrechada: nunca `boto3.Session()` con la cadena por
defecto en modo aprovisionado. En `poll-signal` continuo **y** en
`run` (`--stage-only` incluido; también en un `poll` aprovisionado),
el CLI asocia al cliente inicial la generación con la que se
construyó, re-asegura el helper antes de cada ciclo y reconstruye
el cliente base del slot cuando la credencial rota —incluida una
rotación anterior al primer ciclo—; la generación se actualiza
**solo tras** un intercambio (rebuild) exitoso, y si la
construcción del cliente nuevo falla una vez, ese ciclo aborta
unavailable con backoff y se reintenta: nunca se sigue leyendo en
silencio con el cliente anterior. **Fail-closed**: signer ausente, caída, salida
inválida/caducada, configuración inválida, rol inesperado o fichero
gestionado ausente/con custodia inválida ⇒ error (con borrado de las
credenciales gestionadas cuando el helper las invalida) y ningún
fallback a SSM, IMDS, perfil por defecto, variables del operador ni
`/root/.aws/credentials`: con config aprovisionada no se construye
sesión alguna sin la terna del helper. El entorno del hijo signer se
sanitiza (sin `AWS_*` heredado).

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

- Poller: `Type=simple`, continuo, con `--no-stage`, como
  `bakata-poller` con estado/config/clave/caché privados (§2.3/§2.5).
  El modo `poll-signal` ya está **implementado offline** (lee solo el
  slot con la sesión del poller; escribe `signal.json` en el directorio
  compartido de señal y `poller-signal.json` en su estado privado;
  nunca procesa la entrega). Ambas units split pasan
  `--signal-dir /var/lib/bakata/host-agent-signal` y
  `--consumed-signal-dir /var/lib/bakata/host-agent-consumed` con sus
  `--state-dir` privados (§2.3); la **acreditación viva sigue pendiente**
  (gate A-2, recogida en vivo vía `.path` en la ventana A-12 del signer
  doc §2), así que no habilitar la unit hasta acreditarla en sandbox
  autorizado con la identidad y el signer reales de §§1/2.5
  aprovisionados.
- Ejecutor: `Type=oneshot`, sin timer, con `--no-stage`, como
  `bakata-executor` con estado/config/clave/caché privados (§2.3/§2.5;
  su estado `/var/lib/bakata/host-agent` sigue siendo el compartido
  con stage root). El disparo automático ya no es un `systemctl start`
  manual: la unit `bakata-host-agent-signal@.path` (**implementada
  offline, no instalada**; su activación en vivo es el gate A-2)
  vigila `PathChanged=/var/lib/bakata/host-agent-signal/signal.json`
  —exactamente el fichero que escribe `PollSignaler` en el directorio
  compartido de señal— con `Unit=bakata-host-agent-executor@%i.service`,
  sin directiva `AccuracySec` (systemd 255 la ignora en `[Path]`, ver
  §4) y `WantedBy=multi-user.target`. La cadencia la marca el poller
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
- Rearme y anti-bucle del disparo: `signal.json` es el registro
  durable, pero `PathChanged` solo dispara ante cambios
  *posteriores* al armado del watcher. Por eso, mientras una
  identidad `ready` siga vigente y la confirmación de consumo
  (`consumed-signal.json`, en el directorio compartido de consumo)
  no la nombre, el `PollSignaler` **re-escribe la misma identidad**
  en el sondeo normal y al arrancar (con backoff entre rearmados),
  sin depender de que el fichero preexistiera al armar la `.path`
  ni de que la señal llegara durante un oneshot en curso; el
  ejecutor, al arrancar, lee además cualquier señal preexistente
  en su gate. La prueba offline de la llegada durante el oneshot
  (`test_systemd_signal_arriving_during_oneshot_is_not_lost`) es
  una **simulación** de la semántica `PathChanged` por comparación
  de bytes (`simulate_path_unit`), no systemd real: exige que el
  evento perdido durante la primera activación solo se recupere
  tras el rearme del poller escrito **antes** de la segunda
  activación (sin rearme no hay segunda invocación). `signaled=true` marca solo la primera escritura de
  una identidad nueva; los rearmados salen como `rearmed=true`.
  La lectura inicial, bajo guardia y posterior a `prepare` pasan
  por el mismo clasificador de señal. Solo el lector de slot puede
  acreditar lectura completa: longitud positiva acotada, bytes exactos,
  EOF y digest. La versión acreditada distinta retira solo la señal
  anterior (y descarta el `prepare` si aplica). En la misma versión se
  cotejan digest, ETag e identidad. Un slot inválido del par exacto se
  procesa por cuarentena confirmada de clase `slot` + versión + digest
  cuando no hay una entrada pendiente. Una entrega `ready` se confirma
  con el recibo terminal ligado a entrega y claim, o con su cuarentena
  acreditada; el VersionId del recibo no identifica al slot.
  Tras una prueba terminal, el ejecutor recoteja la señal bajo guardia,
  sincroniza la aceptación privada y publica atómicamente
  `consumed-signal.json` (identidad exacta, `0644` en el directorio
  compartido, fsync de fichero y directorio). Una confirmación antigua
  de señal vuelve a pasar por este gate. Las marcas de entrada v1 sin
  `slot_etag` solo migran bajo guardia con claim acreditado de la misma
  versión/digest y pines de aprobación; si falta, quedan pendientes
  y no permiten crear otro claim.
  Si la `.path` vuelve a disparar por la misma señal sin cambios, el
  gate de `poll` responde `skipped/signal-already-consumed` **antes**
  de construir cliente S3, sesión o `Agent`: segunda pasada, cero
  re-ejecuciones. El gate **no consume resultados recuperables**:
  esperas (`operation-not-yet-valid`) y fallos de transporte
  (relectura de slot, lectura de approval o de recibo, ACK ambiguo
  de claim o de publicación de recibo) cierran *pendientes* sin
  recibo ni cuarentena consumible, conservando la identidad exacta
  para el rearmado; un ACK ambiguo nunca transfiere autoridad. Si
  ya existe marca de entrada propia, el reintento concilia primero
  el recibo existente (o sella el recibo `entry-already-consumed`)
  sin volver a reclamar ni ejecutar, y el diagnóstico conserva
  `executed=True` cuando la marca de efecto prueba que el efecto
  ya ocurrió. Lecturas parciales, dicts sin sello, discrepancias en
  la misma versión y cuarentenas fallidas conservan el rearme. El gate lee
  `consumed-signal.json` incondicionalmente antes del cortocircuito
  por ausencia de señal (custodia truncada/corrupta en cualquiera de
  los dos ficheros ⇒ `StateInvalid`, error local sin tocar S3),
  incluso sin `signal.json`, mientras que el `poll` manual legítimo
  sin señal y sin marca sigue funcionando como entrada explícita. El
  ejecutor **nunca borra ni toca `signal.json`**: borrarlo o
  reemplazarlo es en sí un `PathChanged` que re-dispararía la unit en
  bucle; deja intacto el registro y solo el poller lo re-escribe
  (identidad nueva o rearmado sin consumo). La
  unit root de stage (`bakata-host-agent-stage@.service`) no se activa
  por esta vía: sigue separada, con su propio `run --stage-only`.
- Staging root (`bakata-host-agent-stage@.service`, propuesta no instalada
  en este incremento): `Type=simple` como root con `--stage-only`,
  `--policy-root /etc/bakata/host-agent/policy` y
  `BAKATA_HOST_AGENT_CREDENTIALS_CONFIG=/etc/bakata/host-agent/credentials-stage.json`
  (clave y caché exclusivas de root, §2.5; el CLI renueva la credencial
  antes de cada ciclo `run` y sustituye el cliente del slot si rota).
  Ejecuta **solo**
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
   enlace); `daemon-reload`. No borrar `/var/lib/bakata/host-agent` ni
   `/var/lib/bakata/host-agent-poller`: high-water, marcas, custodia
   poller/ejecutor y cuarentena son evidencia y barrera anti-replay.
3. Retirar las units instaladas de este cambio; conservar una copia con hash.
4. En AWS (solo con autorización): deshabilitar perfiles afectados y/o
   aplicar Deny temporal a los roles; subir epoch en el registro antes de
   cualquier reinstalación. Revocar certificado vía CRL si hay sospecha.
5. rollback ≠ reenvío: una operación ya marcada nunca se re-ejecuta al
   volver; se reconcilia por observación (claim/recibo/journal).

### 2.8 Paquete reproducible del Host Agent (offline e inerte)

Herramienta: `scripts/bakata_hostagent_package.py` (solo biblioteca
estándar; no contacta red ni AWS). Produce un artefacto **distinto del
BPR de tienda** con el árbol `infra/host-agent/` de un commit exacto
(30 ficheros en `7de9ec82`: 24 módulos `host_agent_*.py` —incluidos
`host_agent_sdk.py` y `host_agent_clock.py`—, `README.md` y las 5
plantillas de `systemd/`). La allowlist de `systemd/` cubre todas las
plantillas de unidad de ese directorio (`.service`, `.socket`, `.path`,
`.timer`, `.target`, etc., sin dotfiles), de modo que al consolidar con
F1 el broker STS (`bakata-host-agent-sts-broker.socket`) también se
empaqueta. El binario del signer **no** va en este
paquete: se aprovisiona por separado (§2.5 y signer doc §1.5). El
alcance es exactamente ese árbol: quedan fuera secretos, credenciales,
ficheros de estado, `__pycache__` y el resto del repo; los ficheros
auxiliares que §2.1 enumera fuera de `infra/host-agent/` no forman
parte de este artefacto (su provisión sigue siendo el procedimiento
§2.1/§2.2). Las units se embeben tal cual, sin editar.

Construcción determinista (ZIP_STORED, entradas ordenadas, fecha
`1980-01-01T00:00:00Z`, `create_system=3`, modos Unix desde el árbol
git, sin rutas absolutas). Falla cerrado sin artefacto si el commit
no existe, si `HEAD` no coincide con `--source-commit` o si el árbol
de trabajo está sucio. Dos construcciones limpias del mismo commit
producen exactamente el mismo digest, también desde otro checkout:

```bash
SHA=<sha-40-exacto>
python scripts/bakata_hostagent_package.py build \
  --repository-root . --source-commit "$SHA" \
  --output /tmp/bakata-host-agent-package.zip
# genera ademas /tmp/bakata-host-agent-package.zip.manifest.json
python scripts/bakata_hostagent_package.py verify \
  --artifact /tmp/bakata-host-agent-package.zip \
  --manifest /tmp/bakata-host-agent-package.zip.manifest.json \
  --sha256 <digest-del-paquete> --source-commit "$SHA"
```

El ZIP lleva un manifiesto interno canónico
(`BAKATA_HOST_AGENT_MANIFEST.json`, schema
`bakata-host-agent-package-manifest-v1`: commit, tree, ficheros con
SHA-256/bytes/modo y metadatos de construcción reproducible); el
manifiesto externo (schema `...-external-manifest-v1`) añade el
digest del paquete y el del manifiesto interno. `verify` rechaza
cualquier manipulación (byte de contenido o de manifiesto, fichero
extra/ausente, modo alterado, digest distinto) sin instalar nada.

Precisión de garantía: `verify` comprueba **integridad y coherencia
frente al manifiesto embebido** (y frente al externo si se aporta),
no **autenticidad** por sí solo. Un reempaquetado autoconsistente que
recalcule los hashes de su manifiesto interno puede superar `verify`
si no se fija el digest esperado. La autenticidad exige cotejar
`--sha256` con el digest esperado obtenido por un canal confiable
(expediente del commit, manifiesto externo de confianza); por eso se
recomienda usarlo siempre en `verify` y en `install` (`install
--sha256` aplica la misma comprobación y falla
`package-digest-mismatch` antes de crear nada).

Instalación **inerte** en staging (nunca activa nada):

```bash
python scripts/bakata_hostagent_package.py install \
  --artifact /tmp/bakata-host-agent-package.zip \
  --manifest /tmp/bakata-host-agent-package.zip.manifest.json \
  --sha256 <digest-del-paquete> \
  --destdir /tmp/bakata-host-agent-staging --verify-units
# instala solo en
#   <destdir>/opt/bakata-host-agent-<sha12>-<digest12>/
# (directorio nuevo; si existe, aborta conservando el previo)
# --activate-link es opt-in: crea <destdir>/opt/bakata-host-agent-current
```

Bajo ningún concepto escribe fuera del `--destdir`, toca
`/etc/systemd/system` ni ejecuta `daemon-reload`/`enable`/`start`.
Precondición y contrato de `--destdir`: directorio real propiedad
del uid invocador (root para staging de sistema), sin symlinks,
junctions NTFS ni reparse points en ningún componente del camino
(incluidos `<destdir>/opt` y
`<destdir>/opt/.bakata-host-agent-rollbacks`), y en POSIX sin
escritura de grupo ni de otros; la herramienta rechaza
`unsafe-destdir` en vez de seguir enlaces. En Windows los permisos
se confían a las ACL del sistema y se rechazan los reparse points.
La herramienta crea sus propios directorios con modos deterministas
por descriptor, independientes de umask: staging `0700`, destino
final y ancestros propios `0755` (`O_NOFOLLOW|O_DIRECTORY` + `fchmod`
sobre descriptor en POSIX; handle sin seguir reparse points en
Windows). `install` toma un lock exclusivo entre instalaciones en
`<destdir>/opt` y limpia de forma idempotente stagings propios
huérfanos `.bakata-host-agent-install-*` de ejecuciones previas
interrumpidas.
Con `--verify-units` corre `systemd-analyze verify` sobre las units
extraídas en staging solo si el binario está disponible; en Windows
no existe y la verificación se salta con razón registrada en el
recibo (corre en WSL/Linux).

Rollback de una instalación inerte (verifica nombre, manifiesto,
recibo de instalación y hashes antes de borrar; registro durable con
estados `started`/`completed` y reconciliación idempotente —un
reintento completa el mismo registro `started` sin duplicar ni borrar
históricos—, lock exclusivo entre rollbacks concurrentes, `rmtree`
envuelto en `PackageError` conservando el registro reconciliable, y
enlace `current` retirado solo tras el borrado o reconciliado en el
reintento; los registros viven en
`<destdir>/opt/.bakata-host-agent-rollbacks/`):

```bash
python scripts/bakata_hostagent_package.py rollback \
  --destdir /tmp/bakata-host-agent-staging \
  --target /tmp/bakata-host-agent-staging/opt/bakata-host-agent-<sha12>-<digest12>
```

La **activación real** (copiar a las rutas del sistema, `systemd-analyze
verify` en el host, `daemon-reload`, `enable`/`start`, aprovisionar
identidad/PKI/signer) es posterior, separada y exige su propia
autorización: esta herramienta no la realiza ni la incluye como paso
por defecto. Tests: `python -m unittest discover -s scripts -p
"test_bci_host_agent_package.py"` (reproducibilidad, rechazo de
manipulaciones, instalación inerte, gates de build y rollback).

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
| A-2 | Split real | modo signal-only del poller **implementado offline** (`poll-signal` como `bakata-poller`; tests `test_bci_host_agent_pollsignal.py`: ready nuevo señala una vez, misma versión sin consumo se rearma (`rearmed`) con backoff, con consumo deja de rearmar, idle no señala, inválido bloquea local sin escrituras S3, cero claim/recibo/proceso, estados privados separados con solo señal/confirmación compartidas) y disparo automático **implementado offline** (`bakata-host-agent-signal@.path` + marca `consumed-signal.json` + gate que no consume lo recuperable; tests con **simulación offline** de la semántica PathChanged (`simulate_path_unit` compara bytes; **no es systemd real**): señal preexistente al armar no dispara sola y el rearme la recupera, llegada durante un oneshot pierde su evento y el rearme posterior la recupera antes de la segunda activación, y recuperación tras timeout del primer GET disparan exactamente una ejecución, el re-disparo con la misma señal no re-ejecuta, sin señal no hay invocación, `poll` manual explícito intacto (una identidad = como máximo una ejecución en todos los casos)) — **acreditación viva pendiente**: el PASS en vivo de este gate se recoge *durante* la ventana A-12 autorizada (`systemd-analyze verify`/enable de la `.path`, orden de armado y permisos systemd reales incluidos; signer doc §2), sin exigirlo como prerrequisito de esa misma ventana y nunca solo con código offline; un ensayo combinado solo-executor **no** acredita el canal split |
| A-3 | Reloj | `chronyc tracking` (o equiv.) con offset ≤5 s y salto cero durante la ventana |

### 3.3 Procedimiento (registrar inicio/fin UTC y SHA en cada paso)

| Paso | Acción | PASS | FAIL |
|---|---|---|---|
| A-4 humo offline + identidad legible | `host_agent_cli.py status` sin red ni credenciales: imprime high-water local (ninguno al inicio); identidad legible por ambos servicios y entorno no legible: `sudo -u bakata-poller test -r /etc/bakata/host-agent/identity.json` y `sudo -u bakata-executor test -r /etc/bakata/host-agent/identity.json` (exit 0) y `sudo -u bakata-poller test ! -r /etc/bakata/host-agent/<instancia>.env` / `sudo -u bakata-executor test ! -r /etc/bakata/host-agent/<instancia>.env` (exit 0; `.env` sigue `0600` root bajo directorio `0751 root:root`); gates `stat -c '%n %U %a'` y denial cruzada de §2.3 en PASS | exit 0 en todos, sin llamada AWS (log de red del sandbox vacío) | cualquier intento de red/SSO, identity no legible por algún servicio, `.env` legible por un servicio, cruce config/clave/caché legible o modo/propietario distinto del esperado |
| A-5 negativos IAM en vivo | con sesión poller: `PutObject` de claim, `GetObjectVersion` de approval, `GetObject` de claim ajeno → deben dar denegado; con sesión ejecutor: `GetObject` slot de **otro host**, `PutObject` slot, `ListBucket`, `DeleteObject`, `ssm:SendCommand` → denegado; con la sesión estrechada por `operation_id` de §4 (gap 1), `PutObject`/`GetObject` de claim/recibo de **otra** `operation_id`, `GetObjectVersion` de approval/artifact ajenos y cualquier otro prefijo/host → denegado. Registrar código de error + `eventID` de CloudTrail por intento y conteo de versiones antes/después. Los intentos SSM (`ssm:SendCommand`) se ejecutan **fuera** de la ventana de cero eventos de A-12 (antes de abrirla o tras cerrarla), nunca dentro | 100 % denegados y 0 objetos/versiones nuevos | cualquier permitido o creado, o negativos SSM dentro de la ventana A-12 |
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
   del alcance de ambos servicios, p. ej. `mv /root/.aws/credentials /root/.aws/credentials.disabled-by-accreditation`
   conservando copia sellada para rollback del sandbox; `env -i` con solo
   `PATH`, `PYTHONPATH` y las variables del helper de §2.5 al lanzar la unit.
   El procedimiento cronometrado completo (apertura, `.path` armada
   antes del poller, exportación CloudTrail abortiva, negativos SSM
   de A-5 fuera de la ventana) es `docs/host-agent-signer-accreditation.md`
   §2; esta sección es su resumen de gate.
3. Esperar **más de 900 s** (TTL de la sesión Roles Anywhere y, por
   construcción del ensayo, más que cualquier credencial SSM cacheada que
   pudiera seguir viva al parar el agente), y al menos 2 ciclos de sondeo.
4. Ejecutar A-6 completo (`observe` de punta a punta) en esas condiciones.
5. Usar el colector/comparador formal `infra/host-agent/host_agent_a12.py`
   según el signer doc §2.4, con alcance y exclusiones aprobados y
   ventana `[T_MASK,T_CLOSE]`. Verifica identidad de consulta, procedencia
   y terminación para `ssm.amazonaws.com` y `ssmmessages.amazonaws.com`.
   A12-6 requiere dos exportaciones completas consecutivas idénticas y
   cero eventos del sandbox o del agente, incluidos los de mantenimiento.
   Una fila sin atribución ni exclusión documentada impide el PASS.
6. Aplicar todos los criterios A-12 del signer doc §2.5. Ante dependencia
   de `/root/.aws/credentials` o de un token SSO, el gate queda en FAIL.

El equivalente offline de este ensayo ya existe y pasa sin AWS
(`SandboxSsmDisabledTests` en `scripts/test_bci_host_agent_pollsignal.py`:
fichero de credenciales por defecto inexistente, `boto3.Session.client`
registrador que falla ante `ssm`/`ssmmessages`, credenciales solo vía
helper fake; flujo publicar → `poll-signal` señala sin claim → el
ejecutor reclama/marca/recibo → segunda pasada no re-señala ni
re-ejecuta). Eso acredita el **código**, no la instalación: el PASS
anterior exige el sandbox vivo descrito arriba.

A-0 requiere los readbacks vivos del signer doc §1; A-2/A-3/A-5/A-12
requieren la PKI, signer y CRL vigentes, las identidades y el IAM
efectivos, el broker STS que impone la Policy, reloj sincronizado, la
`.path` real, SSM enmascarado durante más de 900 s y las exportaciones
vivas de ambas fuentes. La prueba POSIX local cubre la custodia,
confirmación y rearme; no acredita esas precondiciones remotas.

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
USD 16.214/30 días (el arnés trae esos valores como referencia y reporta
el delta). Sin `--costs` no hay muestra de coste: el arnés devuelve
coste y delta de coste `null` (nunca un delta negativo inventado desde
el baseline). La medición post-migración real (misma consulta, ventana
equivalente tras la instalación autorizada) queda como **gate posterior
a la instalación**: no se afirma ninguna reducción hasta ejecutarla con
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

Acreditación del estado compartido root↔ejecutor (dos UID reales, obligatoria
dentro de §3.7): con el aprovisionamiento de §2.3 (directorios y `lock`
`bakata-executor`; el poller no interviene en esta secuencia), ejecutar
en orden `observe→stage→observe` con secuencias crecientes, cada
operación exactamente una vez (root solo procesa el `release.stage`;
el ejecutor, los dos `observe`; stage usa además su caché root de
credenciales de §2.5, también acreditada aquí):

1. `observe` (n) como `bakata-executor`: PASS si ejecuta 1 vez y su recibo es
   el único.
2. `release.stage` (n+1) como root: PASS si promueve 1 vez y ningún fichero
   del estado compartido queda root-owned (repetir aquí los `stat`/`test
   -r`/`-w` por ambos usuarios de §2.3).
3. `observe` (n+2) como `bakata-executor`: PASS si ejecuta 1 vez.

PASS global: cero `EACCES`/`PermissionError`, cero
`blocked/local-state-invalid` por ownership, conteos 1/1/1. FAIL: cualquier
fichero root-owned `0600` en `/var/lib/bakata/host-agent`, cualquier
segunda ejecución o cualquier bloqueo de este origen. El equivalente
offline es `test_root_stage_shared_state_two_uids_observe_stage_observe`
(`scripts/test_bci_host_agent.py`): exige euid 0 en Linux (skip honesto en
Windows/usuario normal), procesa la misma secuencia entregando cada
fichero al segundo UID y reabre `LocalState` como ese UID tras cada fase.

### 3.8 Segmento stage -> install (ventana A12-4)

`scripts/a12_window_run.py --stage-segment-config C --install-segment-config I`
ejecuta OBS1 (base+1), STAGE (base+2) e INSTALL (base+3), sin OBS2: OBS2
avanzaría el slot y el dispatcher respondería `install-requires-staged-candidate`.
`I` es JSON con `latch` e `install_pins` (rutas relativas a `I`) e
`intake_version_id` (literal) y `verifier_custody` (raíz de custodia propia del
verifier; el owner usa `--custody`). El runner firma de forma interactiva la
aprobación de install y las dos filas del grant sandbox (owner y verifier); si
alguna no puede firmarse, se detiene y restaura SSM. Despacha, comprueba que el
recibo coincide con operation_id y secuencia, y solo entonces inicia
`bakata-host-agent-install@sandbox.service` (`--no-block`), espera su fila de
journal (succeeded, executed, recibo) y verifica que la unit queda inactiva.
La verificación del recibo/ledger en S3 es posterior y manual. No acredita
A12-4 por sí solo.

Checklist manual posterior a la ventana (el runner NO la ejecuta; sin todos los
puntos A12-4 no se acredita):

1. Journal del install (`install-journal.txt`): la fila está ligada por
   `operation_id` y `sequence`, con `state: succeeded`, `executed: true` y recibo.
2. Recibo en S3: localizar la version citada por el journal (o por
   `s3-versions.json`) y comparar su contenido con la operación y el slot.
3. Latch: leer el objeto final y comprobar la fase posterior al install
   (`send-intent` -> estado final) y que no quede una reserva colgada.
4. Slot: `slot.json` final en `bakata-sbx-c8-storage` (la version del install,
   no una nueva entrega `idle`).
5. Pointer y health del host: puntero de `/var/lib/bakata/production` a la
   release instalada y `/var/lib/bakata/status/host-evidence.json` sano.
6. Ledger del host: sin entradas a medias para la correlación del install.

Riesgos abiertos para la ventana en vivo (señalados por la revisión
independiente; no resueltos por este segmento):
- La sesión acotada del broker dura 900 s (`host_agent_sts_broker.py`
  `DURATION_SECONDS = 900`), menos que el `TimeoutStartSec=40min` de la unit:
  un install que termine después puede cambiar la release y no sellar su recibo.
- Un prompt interactivo (aprobación o grant) puede quedar esperando mientras
  SSM está enmascarado; el runner ahora se niega a abrir uno con menos de 120 s
  de ventana, pero no puede acotar un prompt ya abierto.
- Tras un `INSTALL_INTERRUPTED`, una corrida nueva publica `idle` al inicio:
  reconciliar latch y slot antes de volver a publicar.

## 4. Gaps abiertos (no resueltos por este incremento)

1. Modo `poll-signal` del poller: **implementado offline**
   (`host_agent_poll_signal.py`; primera escritura por versión `ready`
   nueva y rearmado con backoff de la misma identidad mientras no
   llegue la confirmación de consumo; bloquea local sin escrituras ante
   slot inválido/no disponible). El disparo local automático del
   ejecutor desde la señal también está **implementado offline, sin
   instalar**: `systemd/bakata-host-agent-signal@.path` (`PathChanged`
   sobre `/var/lib/bakata/host-agent-signal/signal.json`,
   `Unit=bakata-host-agent-executor@%i.service`, sin directiva
   `AccuracySec`, `WantedBy=multi-user.target`; sin shell ni payload, la
   señal nunca es autoridad) más la marca durable
   `consumed-signal.json` que hace no-op un re-disparo de la misma señal
   y el gate que no consume esperas/timeouts recuperables (§2.6).
   Pendiente: la acreditación viva de A-2 (instalar/verificar/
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
