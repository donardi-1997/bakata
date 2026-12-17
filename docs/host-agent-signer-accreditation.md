# Host Agent — signer real Roles Anywhere, acreditación viva A-12 y revisión PR #634

Estado: **preparación offline**. Este documento no crea ningún rol, anchor,
perfil, certificado ni unit, no llama a AWS y no instala nada. Es el
procedimiento exacto y medible para ejecutar *tras* una autorización escrita
del propietario sobre un SHA exacto con Full CI verde, en un sandbox
desechable. Complementa `docs/host-agent-operations-runbook.md` (§2, §3.4,
§3.7, gates A-0…A-12), que sigue siendo la norma de acreditación; aquí no se
baja ningún umbral.

Convención en todo el documento:

- `<...>` = placeholder que solo se rellena en la ventana autorizada.
- 🔒 = paso que exige autorización específica del propietario (y, en AWS,
  credenciales del operador con permiso mínimo para ese paso). Sin 🔒
  resuelto no se pasa al siguiente paso.
- **Evidencia** = qué guardar en el expediente (fuera de Git). Nunca se
  guardan en Git claves privadas, secretos de sesión, bundles con claves ni
  salidas de credenciales. Los ARN, huellas SHA-256 de certificados públicos,
  seriales, fechas e `eventID` de CloudTrail sí son evidencia registrable.

Datos fijos (de `infra/iam/bakata-host-agent-identity.proposed.json` y el
runbook §1–§2.5; no negociables en la ventana):

| Dato | Poller | Ejecutor |
|---|---|---|
| Rol IAM | `BakataHostAgentPoller` (`arn:aws:iam::765761474007:role/BakataHostAgentPoller`) | `BakataHostAgentExecutor` (`arn:aws:iam::765761474007:role/BakataHostAgentExecutor`) |
| CN del certificado | `bakata-host-agent-poller-bakata-prod-4gb` | `bakata-host-agent-executor-bakata-prod-4gb` |
| Perfil Roles Anywhere | `bakata-host-agent-poller-bakata-prod-4gb` | `bakata-host-agent-executor-bakata-prod-4gb` |
| Duración de sesión (TTL efectivo perfil/STS) | 900 s | 900 s |
| Máximo IAM del rol (`MaxSessionDuration`) | 3600 s (mínimo/default IAM) | 3600 s (mínimo/default IAM) |
| `acceptRoleSessionName` | `false` | `false` |

Cuenta `765761474007`, región `us-east-1`, un único host/prefijo
(`bakata-prod-4gb`, `observability/host-agent/bakata-prod-4gb/`), **un único
trust anchor** para ambos roles (el CN es lo que separa qué rol puede asumir
cada certificado; los dos `${HostAgent...TrustAnchorArn}` de la propuesta se
sustituyen por el mismo ARN, o la ventana no coincide con la propuesta
aprobada).

## 1. Signer real de Roles Anywhere (aprovisionamiento)

Orden obligatorio: **PKI → anchor (deshabilitado) → roles → Deny de bucket
(A-0) → perfiles (deshabilitados) → helper en el host → configs → sesión de
prueba (habilitar un perfil cada vez)**. Ningún perfil se habilita antes de
que existan las Deny de bucket del §3.1 de la propuesta.

### 1.1 PKI propia del Host Agent (ceremonia offline) 🔒

La CA del Host Agent es nueva y propia: no se reutiliza la CA del lector de
Intelligence ni ninguna sesión SSM (propuesta, `blocked_by`). La clave de la
CA **nunca** toca el host, AWS ni Git: vive solo en la máquina offline de la
ceremonia, en fichero `0600` del operador, y se firma en esa máquina.

En la máquina offline (fuera de Git, directorio de trabajo `0700`):

```bash
# CA raíz del Host Agent (una sola vez, generación custodiada)
openssl req -x509 -newkey rsa:4096 -nodes -sha256 \
  -keyout host-agent-ca.key -out host-agent-ca.pem \
  -days <CA_DIAS> -subj "/CN=Bakata Host Agent CA" \
  -addext "basicConstraints=critical,CA:true" \
  -addext "keyUsage=critical,keyCertSign,cRLSign"
chmod 0600 host-agent-ca.key
openssl x509 -in host-agent-ca.pem -noout -fingerprint -sha256
```

En el sandbox/destino, **cada servicio genera su clave como su propio
UID** (la clave privada nace y muere en el host; nunca viaja): el
poller como `bakata-poller`, el ejecutor como `bakata-executor`, y la
unit raíz de staging conserva su propio par **root** con el mismo CN
del ejecutor (el signer de stage se ejecuta como root con custodia
root exclusiva, fuera del estado escribible por el agente). Directorios
de §2.3 del runbook ya aprovisionados:

```bash
install -d -m 0751 -o root -g root /etc/bakata/host-agent/pki
install -d -m 0700 -o bakata-poller -g bakata-poller /etc/bakata/host-agent/pki/poller
install -d -m 0700 -o bakata-executor -g bakata-executor /etc/bakata/host-agent/pki/executor
install -d -m 0700 -o root -g root /etc/bakata/host-agent/pki/stage
runuser -u bakata-poller -- openssl req -newkey rsa:3072 -nodes -sha256 \
  -keyout /etc/bakata/host-agent/pki/poller/poller-client.key \
  -out /etc/bakata/host-agent/pki/poller/poller-client.csr \
  -subj "/CN=bakata-host-agent-poller-bakata-prod-4gb"
runuser -u bakata-executor -- openssl req -newkey rsa:3072 -nodes -sha256 \
  -keyout /etc/bakata/host-agent/pki/executor/executor-client.key \
  -out /etc/bakata/host-agent/pki/executor/executor-client.csr \
  -subj "/CN=bakata-host-agent-executor-bakata-prod-4gb"
openssl req -newkey rsa:3072 -nodes -sha256 \
  -keyout /etc/bakata/host-agent/pki/stage/stage-client.key \
  -out /etc/bakata/host-agent/pki/stage/stage-client.csr \
  -subj "/CN=bakata-host-agent-executor-bakata-prod-4gb"
chmod 0600 /etc/bakata/host-agent/pki/poller/poller-client.key \
           /etc/bakata/host-agent/pki/executor/executor-client.key \
           /etc/bakata/host-agent/pki/stage/stage-client.key
```

De vuelta en la máquina offline, firmar un certificado por par de
claves (seriales únicos del fichero de seriales de la CA, custodiado
con ella; anotar cada serial emitido — stage lleva el CN del ejecutor
con serial distinto):

```bash
for R in poller executor stage; do
  openssl x509 -req -sha256 \
    -in $R-client.csr -CA host-agent-ca.pem -CAkey host-agent-ca.key \
    -CAcreateserial -days <LEAF_DIAS> -out $R-client.pem
done
```

Instalar solo los certificados públicos en el host (la CSR ya no hace falta;
destruir las copias temporales de la máquina offline tras verificar):

```bash
install -m 0644 -o bakata-poller -g bakata-poller poller-client.pem \
  /etc/bakata/host-agent/pki/poller/poller-client.pem
install -m 0644 -o bakata-executor -g bakata-executor executor-client.pem \
  /etc/bakata/host-agent/pki/executor/executor-client.pem
install -m 0644 -o root -g root stage-client.pem \
  /etc/bakata/host-agent/pki/stage/stage-client.pem
install -m 0644 -o root -g root host-agent-ca.pem \
  /etc/bakata/host-agent/pki/host-agent-ca.pem
openssl verify -CAfile /etc/bakata/host-agent/pki/host-agent-ca.pem \
  /etc/bakata/host-agent/pki/poller/poller-client.pem \
  /etc/bakata/host-agent/pki/executor/executor-client.pem \
  /etc/bakata/host-agent/pki/stage/stage-client.pem
for F in poller/poller-client.pem executor/executor-client.pem stage/stage-client.pem; do
  openssl x509 -in /etc/bakata/host-agent/pki/$F -noout \
    -subject -serial -dates -fingerprint -sha256
done
```

Verificación exigible por rol: cadena `OK`, `subject` con **exactamente** el
CN fijado de la tabla (un solo RDN), serial anotado, `notAfter` anotado con
fecha de rotación programada anterior a la caducidad (rotación en §1.8), y
huella SHA-256 del certificado y de la CA anotadas.

CRL: solo si la CA publica un CRL en un distribution point alcanzable se
habilita la revocación por CRL del anchor (§1.2). Si no hay DP publicado, la
revocación efectiva es deshabilitar perfil/anchor (§1.8); no se inventa un
DP. Registrar la decisión en el expediente.

**Evidencia §1.1**: huella SHA-256 de la CA, huella+serial+vigencia de cada
hoja, `openssl verify` de cada rol, fecha de la ceremonia y quién firmó.
Ningún fichero de esta sección entra en Git.

### 1.2 Trust anchor (CA bundle) 🔒

El bundle que se sube a AWS es el PEM público de la CA (más intermedios si
los hubiera; con la raíz de §1.1 basta la raíz). Se crea **deshabilitado**.

Preflight de versión de AWS CLI (obligatorio, antes de crear el anchor):
registrar `aws --version` en el expediente y comprobar **explícitamente**
las dos cosas, en este orden y antes de preparar ningún JSON: (1) que
`aws rolesanywhere create-trust-anchor help` termina con éxito
(`rc == 0` capturado en la misma línea, nunca fiado a un pipeline cuyo
fallo se pierda), con la salida **normalizada** (secuencias ANSI
retiradas con `rc` comprobado directamente: AWS CLI 2.43.7 en WSL
emite la ayuda con ANSI y sin normalizar la extracción por secciones
no ve ni el encabezado `SYNOPSIS` ni el token), y (2) que su salida lista el token **completo**
`--no-crl-dp-revocation-enabled` delimitado por espacio/fin de línea
o por los corchetes de la sinopsis (`[…]`/`--no-crl-…]`, sin aceptar
sufijos: `--no-crl-dp-revocation-enabled-extra` no vale, y una
barra invertida delante tampoco, y un tabulador como delimitador
tampoco: el contrato es el espacio literal, `[`, `]` o fin de línea)
**solo en la sección SINOPSIS**
de la ayuda (extraída antes del grep; una aparición fuera de ella
no vale, como tampoco un prefijo de un token más largo). Si
cualquiera de las dos falla, el
procedimiento sale **no-cero antes de preparar el JSON o crear el
anchor**; no seguir con el JSON como sustituto silencioso salvo
decisión registrada de DP previa, como ya dice el párrafo de la
bandera CRL de abajo.

```bash
aws --version  # registrar la versión exacta en el expediente
rc=0; aws rolesanywhere create-trust-anchor help \
  > /tmp/bakata-ta-help.txt 2>&1 || rc=$?
if [ "$rc" -ne 0 ]; then
  echo "STOP: create-trust-anchor help falló (rc=$rc); no crear el anchor"
  exit 1
fi
# Normalizar la ayuda ANTES de extraer/grepear: AWS CLI 2.43.7 en
# WSL emite ANSI (negrita/color) incluso redirigiendo a fichero, y
# sin retirarlas el awk no reconoce ningún encabezado. El rc de sed
# se comprueba directamente (sin pipeline cuyo fallo se pierda).
sed -e 's/\x1b\[[0-9;:]*[A-Za-z]//g' \
  /tmp/bakata-ta-help.txt > /tmp/bakata-ta-help.clean.txt || {
  echo "STOP: no se pudo normalizar la ayuda de create-trust-anchor (ANSI)"
  exit 1
}
# Solo la SINOPSIS: extraer esa sección (Awk) antes de grepear. El
# token completo debe aparecer delimitado por espacio literal, fin
# de línea o corchetes de la sinopsis; ni barra invertida, ni
# tabulador, ni un sufijo (`--no-crl-dp-revocation-enabled-extra`)
# valen (el grep conserva sus delimitadores literales; el
# `[[:space:]]+` de abajo es solo la separación entre palabras de
# un ENCABEZADO, nunca un delimitador del token). La extracción
# termina con `exit` en el PRIMER encabezado de sección siguiente,
# sea cual sea (DESCRIPTION, OPTIONS, EXAMPLES, GLOBAL OPTIONS,
# SEE ALSO u otro), con separación horizontal variable entre sus
# palabras (espacios o tabuladores): una línea posterior formada
# solo por palabras en mayúsculas es un encabezado, sin lista
# cerrada, y ni siquiera un segundo `SYNOPSIS` posterior reabre
# la extracción.
# La regla de CIERRE va ANTES que la de apertura: si la apertura
# corriera primero, un SEGUNDO encabezado `SYNOPSIS` consecutivo
# (`next` sin `exit`) no eludiría el corte y la extracción seguiría
# hasta el encabezado siguiente, aceptando un token fuera de la
# primera SINOPSIS. Con el cierre primero, cualquier encabezado
# posterior -- incluido otro `SYNOPSIS` -- termina la extracción.
awk 'in_syn && /^[A-Z][A-Z0-9_-]*([[:space:]]+[A-Z][A-Z0-9_-]*)*[[:space:]]*$/{exit}
     /^SYNOPSIS[[:space:]]*$/{in_syn=1; next}
     in_syn' /tmp/bakata-ta-help.clean.txt > /tmp/bakata-ta-synopsis.txt || {
  echo "STOP: no se pudo extraer la SINOPSIS de create-trust-anchor help"
  exit 1
}
[ -s /tmp/bakata-ta-synopsis.txt ] || {
  echo "STOP: la SINOPSIS extraída de create-trust-anchor help está vacía"
  exit 1
}
grep -Eq '(^|[ [])--no-crl-dp-revocation-enabled([] ]|$)' /tmp/bakata-ta-synopsis.txt || {
  echo "STOP: la SINOPSIS no lista el token completo --no-crl-dp-revocation-enabled; actualizar antes de crear el anchor"
  exit 1
}
# El JSON del anchor se genera con éxito comprobado ANTES de
# invocarlo: un fallo al leer el PEM o al escribir el documento
# aborta aquí, nunca se invoca el create ni se crea el anchor.
python3 - <<'PY' || {
  echo "STOP: no se pudo generar el JSON del trust anchor; no crear el anchor"
  exit 1
}
import json, pathlib
pem = pathlib.Path("/etc/bakata/host-agent/pki/host-agent-ca.pem").read_text()
doc = {"name": "bakata-host-agent-prod-4gb", "enabled": False,
       "source": {"sourceType": "CERTIFICATE_BUNDLE",
                  "sourceData": {"x509CertificateData": pem}}}
pathlib.Path("/tmp/bakata-ta.json").write_text(json.dumps(doc))
PY
[ -s /tmp/bakata-ta.json ] || {
  echo "STOP: el JSON del trust anchor no se generó (vacío); no crear el anchor"
  exit 1
}
aws rolesanywhere create-trust-anchor --region us-east-1 \
  --no-crl-dp-revocation-enabled \
  --cli-input-json file:///tmp/bakata-ta.json
rm -f /tmp/bakata-ta.json
```

La bandera CRL va fijada **en el propio `create-trust-anchor`**, no añadida
después: por defecto registrado `--no-crl-dp-revocation-enabled` (equivalente
a `"crlDpRevocationEnabled": false`), que es el caso de §1.1 cuando la CA no
publica CRL en un distribution point alcanzable. Solo si §1.1 documenta un DP
alcanzable y el expediente registra la decisión contraria **antes** de crear
el anchor se sustituye en esa misma llamada por
`--crl-dp-revocation-enabled`. Readback y habilitación (la habilitación es el
paso 🔒, tras §1.3–§1.4 revisados):

```bash
aws rolesanywhere get-trust-anchor --region us-east-1 \
  --trust-anchor-id <TA_ID>   # registrar trustAnchorArn, enabled=false
aws rolesanywhere enable-trust-anchor --region us-east-1 \
  --trust-anchor-id <TA_ID>
aws rolesanywhere get-trust-anchor --region us-east-1 \
  --trust-anchor-id <TA_ID>   # registrar enabled=true y el ARN final
```

**Evidencia §1.2**: `aws --version` registrado (preflight: la sinopsis de
`create-trust-anchor` lista `--no-crl-dp-revocation-enabled`), `TA_ID`, ARN
del anchor, huella de la CA cuyo PEM se subió (debe coincidir con §1.1),
bandera CRL fijada en el propio `create-trust-anchor`
(`crlDpRevocationEnabled` en el readback) y `enabled` antes/después con
fecha UTC.

### 1.3 Roles IAM y Deny de bucket 🔒

**A-0 en vivo.** Aprovisionar `BakataHostAgentPoller` y
`BakataHostAgentExecutor` con la [propuesta IAM revisada](../infra/iam/bakata-host-agent-identity.proposed.json).
Sustituir solo el placeholder del anchor por el ARN de §1.2, validar con
`host_agent_iam.py` y conservar el readback de ambos trusts y políticas
inline. `--max-session-duration 3600` fija el máximo IAM; el perfil
(§1.4) fija el TTL efectivo de 900 s. Cotejar en ambos trusts el
servicio `rolesanywhere.amazonaws.com`, las acciones `sts:AssumeRole`,
`sts:TagSession` y `sts:SetSourceIdentity`, `aws:SourceAccount=765761474007`,
el CN exacto por rol y el mismo `aws:SourceArn` del anchor.

**Merge Deny.** Usar el checkout limpio del SHA revisado con Linux, Git
y boto3 aprovisionados. La única aplicación de la Policy es:

```text
python3 infra/host-agent/host_agent_bucket_apply.py apply \
  --reviewed-sha SHA_REVISADO --attempt ID_UNICO --owner ID_RESPONSABLE \
  --ticket ID_TICKET \
  --attestation /var/lib/bakata/host-agent-policy-operator/attestations/ID_UNICO.json \
  --attestation-sha256 SHA256_APROBADO_POR_CANAL_INDEPENDIENTE
```

Objetivo fijo: `bakata-control-storage-packagebucket-e2v3ayi3y7c3`,
cuenta `765761474007`, región `us-east-1`. La sesión escritora se
aprovisiona antes de invocar; `GetCallerIdentity` debe devolver el ARN
exacto autorizado. Su misma terna se fija en memoria para todos los GET
y el PUT, con `ExpectedBucketOwner`. La Policy y las credenciales no
viajan por argumentos, shell o stdin.

Custodiar en el mismo montaje Linux, fuera de Git,
`/var/lib/bakata/host-agent-policy-operator/{attestations,attempts}` como
directorios `0700` del UID operador. Precrear `attempts/policy.lock`,
regular, vacío, `0600` y del mismo UID. La atestación es regular `0400`
o `0600`, del UID operador. Esquema cerrado:

```json
{
  "schema": "bakata-bucket-policy-freeze-v1",
  "bucket": "bakata-control-storage-packagebucket-e2v3ayi3y7c3",
  "account": "765761474007",
  "region": "us-east-1",
  "owner": "ID_RESPONSABLE",
  "writer_arn": "arn:aws:sts::765761474007:assumed-role/ROL_APROBADO/SESION_APROBADA",
  "ticket": "ID_TICKET",
  "attempt": "ID_UNICO",
  "reviewed_sha": "SHA_REVISADO",
  "window_start_utc": "2026-12-17T12:00:00Z",
  "window_end_utc": "2026-12-17T12:10:00Z",
  "freeze_iac_confirmed": true,
  "freeze_other_writers_confirmed": true,
  "freeze_record": "ID_TICKET/REGISTRO_FREEZE"
}
```

Antes de abrir, verificar independientemente el SHA-256 de los bytes
íntegros, los pines del ticket y la exclusión efectiva de IaC,
automatismos, consola y demás escritores. Mantener el freeze durante
`[inicio, fin)` hasta el veredicto y usar un reloj UTC sincronizado.
`PutBucketPolicy` no tiene CAS: la relectura reduce la ventana de deriva
y el readback comprueba la política observada; la exclusión remota en
ese intervalo es una precondición operativa.

**Garantías por construcción:**

1. Para un intento nuevo, anclar ambas rutas y validar la atestación
   antes del expediente o de AWS. Paseo por descriptores con
   `O_NOFOLLOW`; se rechazan `.`/`..`, barras ambiguas, controles, Git y
   cruces de montaje. `flock` por Policy, `mkdirat` exclusivo y apertura
   inmediata relativa al mismo padre. `fstat` acredita lo abierto y
   cotejado contra la entrada del padre. Todas las reservas, incluidos
   readback y hashes, se crean con `O_CREAT|O_EXCL|O_NOFOLLOW`, `0600`;
   los descriptores conservados gobiernan toda la E/S.
2. Reconfirmar origen y pin de atestación antes del primer GET.
   Conservar el GET exitoso completo; validar JSON sin claves duplicadas
   ni constantes no JSON y las seis Deny exactas de
   `infra/iam/bakata-host-agent-bucket-guards.approved.json`. Ante conflicto
   de Sid, detener. Preservar
   `Version`, `Id` y el multiconjunto de statements, incluidos los sin
   Sid. Repetir GET y exigir igualdad de documento y huella. Cotejar
   pin en memoria, fila de hash y bytes del descriptor. Capturar una
   única vez `B_put` de `merged.json`, UTF-8 con un LF final.
3. Sincronizar la intención antes del último control de freeze. Ese
   control reconfirma anclas, origen, reservas y pines con margen de
   35 s para PUT y readback. Cliente regional dedicado, sin reintentos
   ni redirecciones. El adaptador cuenta el despacho y verifica el
   cuerpo HTTP byte a byte contra `B_put`. El readback coteja `Version`,
   `Id` y multiconjunto sobre los mismos bytes hasheados. Reconfirmar
   atestación, vigencia y sincronización al cerrar.

**Custodia condicionada.** Solo un escritor del padre privado puede
interponer una sustitución previa a `openat` entre `mkdirat` y apertura.
El `fstat` acredita lo efectivamente abierto y cotejado. La custodia
excluye a terceros; no cubre al mismo UID, root o administrador. Tras
el anclaje, las sustituciones por nombre no redirigen la E/S.

| rc | Estado | Evidencia necesaria |
|---:|---|---|
| 0 | `VERIFICADO` | Un envío de `B_put` y readback acreditado en ventana; `ack=normal` para 2xx o `ack=ack-perdido` para pérdida acreditada sin error HTTP. |
| 2 | `ENTRADA_INVÁLIDA` | Invocación, plataforma, checkout, anclaje o atestación inicial inválidos. Cero AWS y ningún expediente autorizado nuevo. |
| 3 | `STOP_SIN_PUT` | Detención preenvío acreditada, registrada y sincronizada. Cero PUT. |
| 4 | `DESCONOCIDO` | Error HTTP explícito aunque el readback concuerde, posible envío sin acreditación, discrepancia, expiración, fallo de custodia/persistencia o cierre no acreditado. No permite declarar «política intacta». |

Conservar `attempts/ID_UNICO`: atestación y pin, snapshots y hashes,
identidades, SHA, objetivo, intención, tiempos, conteos HTTP, request
IDs, ACK y veredicto o evidencia parcial. Reentrar con los mismos
pines solo re-acredita históricamente los artefactos y la ventana
del veredicto registrado, aunque el freeze haya vencido. Una intención
sin cierre tras un crash sigue en 4; jamás se reanuda un PUT. Resolver
nuevos intentos y la liberación del freeze con el propietario en el
ticket. A-0 exige además los readbacks vivos de IAM y no se habilita
ningún perfil sin la acreditación.

### 1.4 Perfiles Roles Anywhere 🔒

Un perfil por rol, cada uno solo con su rol, creados **deshabilitados**:

```bash
aws rolesanywhere create-profile --region us-east-1 \
  --name bakata-host-agent-poller-bakata-prod-4gb \
  --role-arns arn:aws:iam::765761474007:role/BakataHostAgentPoller \
  --duration-seconds 900 --no-accept-role-session-name --no-enabled
aws rolesanywhere create-profile --region us-east-1 \
  --name bakata-host-agent-executor-bakata-prod-4gb \
  --role-arns arn:aws:iam::765761474007:role/BakataHostAgentExecutor \
  --duration-seconds 900 --no-accept-role-session-name --no-enabled
aws rolesanywhere get-profile --region us-east-1 --profile-id <POLLER_PROFILE_ID>
aws rolesanywhere get-profile --region us-east-1 --profile-id <EXECUTOR_PROFILE_ID>
```

PASS de readback: `durationSeconds=900` (TTL efectivo de sesión),
`acceptRoleSessionName=false`, `enabled=false`, `roleArns` con
exactamente un rol (el suyo). La habilitación/deshabilitación es
por-rol, solo en §1.7/§1.8, y usa los comandos dedicados con readback
inmediato (nunca banderas de update sobre el perfil):

```bash
aws rolesanywhere enable-profile --region us-east-1 --profile-id <ID>
aws rolesanywhere get-profile --region us-east-1 --profile-id <ID>  # enabled=true
aws rolesanywhere disable-profile --region us-east-1 --profile-id <ID>
aws rolesanywhere get-profile --region us-east-1 --profile-id <ID>  # enabled=false
```

**Evidencia §1.4**: ambos `profileId`/ARN, readback deshabilitado y,
cuando ocurra, cada `enable-profile`/`disable-profile` con su
readback `enabled` y fecha/hora UTC.

Ojo (brecha conocida, runbook §4): el CLI **sí** presenta la session
policy exacta por `operation_id` al proveedor (`Policy` en la llamada
STS de `host_agent_session_policy.narrowed_s3_client`), pero el signer
de Roles Anywhere **por sí solo no habilita** el `sts:AssumeRole`
posterior ni garantiza que esa `Policy` se imponga: hace falta un
proveedor/broker STS revisado que encadene la sesión del signer con
el AssumeRole estrechado (los trusts de §1.3 ya permiten
`sts:TagSession`/`sts:SetSourceIdentity` para esa atribución, sin
ampliar S3). La sesión de prueba de §1.7 acredita identidad y TTL de
cota de rol/prefijo, **no** el estrechamiento efectivo por operación.
No se acredita A-0/A-2 en vivo declarando lo contrario, y A-12 queda
bloqueado hasta que exista ese proveedor revisado (§2).

### 1.5 Signing helper oficial en el host 🔒 (instalación)

Binario oficial de AWS, fijado por versión y SHA-256 **copiado el mismo día
de la ventana** desde la página oficial de descargas del credential helper
(no fiarse de un hash transcrito en un documento):

```bash
HELPER_VERSION=<version-aprobada>            # p. ej. la vigente en la página oficial
HELPER_SHA256=<sha256-oficial-de-esa-version>
install -d -m 0755 -o root -g root /usr/local/lib/bakata-host-agent
curl --fail --proto '=https' --tlsv1.2 --retry 3 \
  "https://rolesanywhere.amazonaws.com/releases/${HELPER_VERSION}/X86_64/Linux/Amzn2023/aws_signing_helper" \
  -o /tmp/aws_signing_helper.$HELPER_VERSION
printf '%s  %s\n' "$HELPER_SHA256" "/tmp/aws_signing_helper.$HELPER_VERSION" | sha256sum -c -
install -m 0755 -o root -g root "/tmp/aws_signing_helper.$HELPER_VERSION" \
  /usr/local/lib/bakata-host-agent/aws_signing_helper
sha256sum /usr/local/lib/bakata-host-agent/aws_signing_helper  # registrar
runuser -u bakata-poller -- /usr/local/lib/bakata-host-agent/aws_signing_helper credential-process
# esperado: fallo sin credenciales (uso/error), jamás una sesión; registrar exit != 0
# (repetir el ensayo sin args como bakata-executor y como root para stage)
```

Prohibido `--no-verify-ssl` y prohibido cualquier mirror de este binario
distinto de la URL oficial de AWS. Ruta absoluta fijada para todas las
configs aprovisionadas:
`/usr/local/lib/bakata-host-agent/aws_signing_helper`, `root:root 0755`.

**Evidencia §1.5**: versión, SHA-256 oficial usado, SHA-256 del binario
instalado, modo/propietario, salida del ensayo sin args.

### 1.6 Configs aprovisionadas por rol (las que lee `host_agent_credentials.py`)

El contrato ya fijado por el código (runbook §2.5) tiene una trampa que esta
ventana debe respetar: `{trust_anchor}` se expande a la **ruta** del fichero
bundle local (el validador exige ruta absoluta), mientras que el helper
oficial espera tras `--trust-anchor-arn` el **ARN**. No existe placeholder
`{role_arn}` ni `{trust_anchor_arn}` (un test offline,
`test_official_signing_helper_argv_shape`, fija esta forma). Por tanto los
ARN de anchor y de rol van **literales** en `signer_args` de cada config de
rol, y el campo `trust_anchor` apunta al bundle público local de custodia
(§1.1), que no se pasa al helper oficial:

Tres configs, una por servicio, cada una legible solo por su UID
(sin grupos suplementarios en ninguna unit):

| Config | Propietario/modo | `role` | Clave/certificado | `credentials_file` (caché 0600) |
|---|---|---|---|---|
| `credentials-poller.json` | `root:bakata-poller 0640` | `poller` | `pki/poller/poller-client.*` (`bakata-poller 0600`) | `/var/lib/bakata/host-agent-poller/aws-credentials` |
| `credentials-executor.json` | `root:bakata-executor 0640` | `executor` | `pki/executor/executor-client.*` (`bakata-executor 0600`) | `/var/lib/bakata/host-agent/aws-credentials-executor` |
| `credentials-stage.json` | `root:root 0600` | `executor` | `pki/stage/stage-client.*` (`root 0600`, CN ejecutor) | `/var/lib/bakata/host-agent-stage/aws-credentials` (directorio `root:root 0700`, fuera del estado del agente) |

Cada config aprovisionada puede fijar además `owner_uid` (entero:
el uid numérico del servicio en ese host —`bakata-poller`,
`bakata-executor`, o `0` en la de stage—) que el helper exige como
propietario de **ambos** ficheros gestionados (credenciales y
sidecar, regulares sin symlink, modo exactamente `0600`, misma
generación y expiración dentro del TTL de 900 s) al abrirlos; sin
`owner_uid`, en POSIX manda el uid efectivo del proceso de la unit,
que es ese uid de servicio. Las units pasan la ruta por
`--credentials-config` en `ExecStart` (manda sobre el
`EnvironmentFile` de instancia, vacío incluido): poller, executor,
`run` combinado y stage fallan cerrado sin el argumento.

La de poller (las otras dos varían solo en las rutas/ARN/perfil/rol
de la tabla; la de stage usa la ruta y el caché de root de arriba):

```json
{
  "schema": "bakata-host-agent-credentials-v1",
  "role": "poller",
  "signer_command": ["/usr/local/lib/bakata-host-agent/aws_signing_helper"],
  "signer_args": [
    "credential-process",
    "--certificate", "{certificate}",
    "--private-key", "{key}",
    "--region", "us-east-1",
    "--trust-anchor-arn", "<TA_ARN>",
    "--profile-arn", "{profile_arn}",
    "--role-arn", "arn:aws:iam::765761474007:role/BakataHostAgentPoller",
    "--session-duration", "{ttl_seconds}"
  ],
  "certificate": "/etc/bakata/host-agent/pki/poller/poller-client.pem",
  "key": "/etc/bakata/host-agent/pki/poller/poller-client.key",
  "trust_anchor": "/etc/bakata/host-agent/pki/host-agent-ca.pem",
  "profile_arn": "<POLLER_PROFILE_ARN>",
  "credentials_file": "/var/lib/bakata/host-agent-poller/aws-credentials",
  "ttl_seconds": 900,
  "refresh_margin_seconds": 120,
  "region": "us-east-1"
}
```

Sin `--role-session-name` (el perfil tiene `acceptRoleSessionName=false`; si
se pasara, AWS lo denegaría). Validar sin invocar al signer (solo validación,
no crea sesión):

```bash
python3 - <<'PY'
import sys
sys.path.insert(0, "/opt/bakata-host-agent/infra/host-agent")
import host_agent_credentials as c
for rol in ("poller", "executor"):
    cfg = c.load_config(f"/etc/bakata/host-agent/credentials-{rol}.json")
    print(rol, cfg["profile_arn"], cfg["ttl_seconds"], cfg["region"])
PY
stat -c '%n %U %a' /etc/bakata/host-agent/credentials-*.json \
  /etc/bakata/host-agent/pki/*.key /etc/bakata/host-agent/pki/*.pem
```

Esperado: configs poller/executor `root:<servicio> 640` y stage
`root:root 600`; claves `600` de su servicio (stage: root);
certificados y bundle legibles por su servicio; subdirectorios
`pki/<servicio>` `700` de su servicio y `pki` `root 751` (solo
travesía). Comprobar además la denial cruzada de §2.3 del runbook
(`bakata-poller` no lee la config/clave/caché del ejecutor ni de
stage, y viceversa).

### 1.7 Sesión de prueba y negativos 🔒 (habilita perfiles uno a uno)

Nota: no existe subcomando CLI `get-session`/`create-session` de Roles
Anywhere (la petición va firmada con X.509); la prueba es helper +
`sts:GetCallerIdentity` + CloudTrail. Por rol, en este orden:

1. Habilitar solo ese perfil (`enable-profile` + readback
   `enabled=true`, §1.4) y registrar la hora UTC.
2. Como el usuario de la unit, generar credenciales gestionadas (solo
   imprime metadatos; jamás redirigir la salida a un fichero del expediente).
   El ejemplo es el poller; para el ejecutor, `bakata-executor` y su
   config/caché. La sesión de stage se prueba como root con
   `credentials-stage.json` en la ventana de §3.7 del runbook (mismo
   perfil/rol ejecutor, clave root propia):

   ```bash
   date -u +%FT%TZ   # T_ISSUE aprox.
   runuser -u bakata-poller -- /usr/bin/python3 \
     /opt/bakata-host-agent/infra/host-agent/host_agent_credentials.py \
     ensure --config /etc/bakata/host-agent/credentials-poller.json
   date -u +%FT%TZ
   ```

   PASS: exit 0, `role` correcto, `expires_at - T_ISSUE <= 900 s` (y
   `> T_ISSUE + 120 s`), fichero gestionado `0600` y sidecar sin secretos.
3. Identidad de la sesión (sin imprimir claves):

   ```bash
   env -i PATH=/usr/local/bin:/usr/bin:/bin \
     AWS_SHARED_CREDENTIALS_FILE=/var/lib/bakata/host-agent-poller/aws-credentials \
     AWS_CONFIG_FILE=/dev/null \
     runuser -u bakata-poller -- aws sts get-caller-identity \
     --region us-east-1 --output json
   ```

   PASS: `Account=765761474007` y ARN que contiene `role/BakataHostAgent<Poller|Executor>`
   y el serial del certificado por rol (nombre de sesión por defecto al ser
   `acceptRoleSessionName=false`). Registrar el ARN (en expedientes
   internos; truncado fuera de ellos).
4. Negativos (cada uno debe fallar **sin** emitir sesión útil; registrar
   clase de error y `eventID`):
   - certificado/clave del otro rol con este perfil y este rol;
   - certificado de este rol con perfil+rol del otro.

   Explícitamente **no** es un negativo exigido el de un certificado de CN
   no fijado: §1.1 no emite ninguno (solo las hojas de CN fijado:
   poller, ejecutor y stage-con-CN-ejecutor) y no
   debe improvisarse emisión alguna en este paso. Si en el futuro se
   quisiera ese ensayo, haría falta procedimiento propio de
   emisión/destrucción del certificado de prueba aprobado antes de la
   ventana; no se da por exigido ni por ejecutado aquí.
5. Deshabilitar el perfil (`disable-profile` + readback
   `enabled=false`, §1.4), repetir el
   `ensure` de §1.7.2 tras forzar caducidad del fichero gestionado
   (borrar solo el fichero gestionado y su sidecar, nunca la clave):
   PASS si falla cerrado (`signer-failed`/`signer-unavailable`) y no quedan
   credenciales gestionadas. Rehabilitar solo con cambio registrado —
   es el ensayo de A-11 en miniatura.
6. CloudTrail: buscar `rolesanywhere.amazonaws.com` / `CreateSession` en la
   ventana; guardar `eventID`, `userIdentity`, resultado y la hora de cada
   intento (positivos y negativos).

Repetir 1–6 para el ejecutor. PASS global de §1.7: positivos de ambos roles
con identidad y TTL correctos, 100 % de negativos denegados, ningún secreto
en logs/expediente.

### 1.8 Rotación y revocación

| Acción | Procedimiento | Evidencia |
|---|---|---|
| Rotación rutinaria de hoja | §1.1 emitiendo **nuevo par de claves** en el host con el mismo CN (serial nuevo); instalar `<rol>-client-v2.pem/.key`; cambiar `certificate`/`key` en la config de forma atómica (fichero temporal + `install`/rename por root); `ensure` PASS; destruir la clave antigua en el host y anotar serial retirado + fecha | serial nuevo/antiguo, huellas, `ensure` PASS, fecha de destrucción |
| Sospecha de compromiso de una hoja | `aws rolesanywhere disable-profile` de ese rol **inmediatamente** (+ readback `enabled=false`); `aws rolesanywhere disable-trust-anchor` si el compromiso es de la CA; emitir hoja nueva con CN solo tras nueva autorización; subir `epoch` en `identity.json` antes de reactivar | hora UTC de deshabilitación, epoch nuevo, `eventID` |
| Revocación por CRL | Solo aplica si §1.1 habilitó DP y §1.2 lo activó en el anchor: publicar CRL nuevo con el serial revocado y comprobar que `CreateSession` falla con la hoja revocada | nº de CRL, serial revocado, ensayo de denegación |
| Rotación de anchor | Crear anchor nuevo (§1.2) con la CA/bundle nuevos; actualizar trusts de ambos roles (`aws iam update-assume-role-policy` con el nuevo `aws:SourceArn`), el literal `--trust-anchor-arn` de ambas configs y el bundle local; probar §1.7; deshabilitar el anchor viejo | readbacks, configs con hash, ensayo PASS |
| Sesiones ya emitidas | No son revocables individualmente: caducan en ≤900 s. Registrar la hora de compromiso y la de caducidad máxima; vigilar CloudTrail hasta entonces | ventana de exposición calculada |

## 2. Acreditación viva A-12 (SSM deshabilitado): procedimiento exacto

Objetivo medible: con `amazon-ssm-agent` parado **y** enmascarado, sin
credenciales SSM/SSO alcanzables por el agente, trayectoria
`poll-signal → .path → ejecutor (observe)` completa, y **cero** eventos SSM
atribuibles al sandbox durante toda la ventana. Este procedimiento no se
ejecuta sin autorización; el equivalente offline ya existe
(`SandboxSsmDisabledTests`, flujo completo con signer fake) y acredita el
código, no la instalación.

Prerrequisitos **antes** de abrir la ventana (sin circularidad): A-0
(roles/trusts/perfiles/Deny con readback), A-1 (paquete/SHA), A-3
(reloj), el signer de §1 en PASS (identidad y TTL de ambos roles) y
A-2 **offline**. El PASS **en vivo** de A-2 se recoge precisamente
*durante* esta ventana, vía la `.path` (§2.3): no se exige antes un
PASS que depende de la propia ventana. Los negativos SSM de A-5
(`ssm:SendCommand` y afines) se ejecutan **fuera** de la ventana de
cero eventos `[T_MASK, T_CLOSE]` —antes de `T_OPEN` o después de
`T_CLOSE`—, porque dentro contaminarían el conteo que esta ventana
debe dar exactamente cero. Y A-12 queda **bloqueado** hasta que exista
un proveedor/broker revisado que imponga la `Policy` del CLI en el
`sts:AssumeRole` posterior (§1.4): el signer por sí solo no lo
habilita, y sin ese proveedor el ejecutor falla cerrado
(`session-policy-unavailable`) sin ejecutar.

### 2.1 Apertura (registrar hora UTC en cada línea)

**Sesión shell única obligatoria:** §2.1–§2.4 deben correr en la **misma
sesión shell**, porque `T_OPEN`/`T_MASK`/`T_FLOW`/`T_CLOSE` son variables de
esa sesión. Además, cada marca se persiste en el expediente (fuera de Git)
al asignarla; si la sesión se perdiera, cotejar los UTC conservados
contra el expediente antes de pasarlos al colector de §2.4 y registrar
la incidencia de la ventana.

```bash
A12_MARKS_FILE="${A12_MARKS_FILE:-/root/bakata-a12-marks.env}"
: > "$A12_MARKS_FILE"
T_OPEN=$(date -u +%FT%TZ)
printf 'T_OPEN=%s\n' "$T_OPEN" >> "$A12_MARKS_FILE"
echo "T_OPEN=$T_OPEN"
chronyc tracking || timedatectl status      # offset <= 5 s (A-3)
git rev-parse HEAD                           # SHA exacto instalado
sha256sum /opt/bakata-host-agent/infra/host-agent/host_agent_cli.py \
          /etc/systemd/system/bakata-host-agent-poller@.service \
          /etc/systemd/system/bakata-host-agent-executor@.service
systemctl is-active amazon-ssm-agent; systemctl is-enabled amazon-ssm-agent
ls -la /root/.aws/ 2>/dev/null; \
ls -la /home/bakata-poller/.aws/ /home/bakata-executor/.aws/ 2>/dev/null || true
```

Pre-classificar y firmar **antes** de abrir: el `mi-*` del sandbox y los
`mi-*` ajenos excluibles, las identidades asumidas esperadas
(`BakataHostAgentPoller/Executor` con serial de §1.7), el `operation_id` de
observación, su `sequence` y los VersionId iniciales de slot/claims/receipts.

### 2.2 Parada de SSM y retirada de credenciales 🔒

```bash
systemctl stop amazon-ssm-agent
systemctl mask amazon-ssm-agent
T_MASK=$(date -u +%FT%TZ)
printf 'T_MASK=%s\n' "$T_MASK" >> "$A12_MARKS_FILE"
echo "T_MASK=$T_MASK"
systemctl is-active amazon-ssm-agent   # esperado: inactive
systemctl is-enabled amazon-ssm-agent  # esperado: masked
# Credenciales del operador/root fuera del alcance de ambos servicios,
# en cada $D: cada copia *.accreditation-disabled se sella root:root
# 0600 (para rollback del sandbox; no se borra nada en esta ventana).
# Sin esto, una copia bajo un home de servicio seguiría siendo legible
# por su propietario.
for D in /root/.aws /home/bakata-poller/.aws /home/bakata-executor/.aws; do
  [ -d "$D" ] || continue
  for F in credentials sso; do
    [ -e "$D/$F" ] && mv "$D/$F" "$D/$F.accreditation-disabled"
    if [ -e "$D/$F.accreditation-disabled" ]; then
      chown root:root "$D/$F.accreditation-disabled"
      chmod 0600 "$D/$F.accreditation-disabled"
    fi
  done
done
# Tests explícitos test ! -r para AMBOS usuarios de servicio, con eco
# sin enmascarar: cualquier FAIL impreso es FAIL de ventana.
for U in bakata-poller bakata-executor; do
  runuser -u "$U" -- test ! -r /root/.aws/credentials.accreditation-disabled \
    && echo "OK: credentials.accreditation-disabled no legible por $U" \
    || echo "FAIL: credentials.accreditation-disabled legible por $U"
  runuser -u "$U" -- test ! -r /root/.aws/sso.accreditation-disabled \
    && echo "OK: sso.accreditation-disabled no legible por $U" \
    || echo "FAIL: sso.accreditation-disabled legible por $U"
  env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    runuser -u "$U" -- test ! -r /etc/bakata/host-agent/sandbox.env \
    && echo "OK: sandbox.env no legible por $U" \
    || echo "FAIL: sandbox.env legible por $U (FAIL de ventana)"
done
```

La retirada de ficheros no sustituye al entorno limpio: las units ya fijan
su entorno (§2.6 del runbook) y el CLI aprovisionado neutraliza `AWS_*`
heredado; cualquier ejecución manual en la ventana se hace con `env -i`
solo-`PATH` más `BAKATA_HOST_AGENT_CREDENTIALS_CONFIG` del rol. Si algo
necesitase leer `/root/.aws` o un token SSO, es FAIL inmediato (no se
«arregla» en la ventana).

### 2.3 Espera y flujo (todo dentro de una sola ventana cronometrada)

Todo §2.3 corre en la misma sesión shell que §2.1–§2.2. La `.path` se
arma **antes** que el poller (orden de instalación: PathChanged solo
reporta cambios posteriores al armado; el rearmado del poller cubre
el resto, pero el orden correcto sigue siendo exigible) y el poller
se arranca **antes** del `sleep`; sus ciclos durante la espera quedan
registrados en el journal antes de publicar; la publicación va
**después** de `T_FLOW`.

```bash
systemctl start bakata-host-agent-signal@sandbox.path
systemctl is-active bakata-host-agent-signal@sandbox.path  # esperado: active (waiting)
systemctl start bakata-host-agent-poller@sandbox.service
echo "path armada + poller arrancado antes del sleep: $(date -u +%FT%TZ)"
# Espera mínima: >900 s desde T_MASK y >= 2 ciclos de sondeo del poller
# (intervalo por defecto 120 s ±15 s) antes del primer paso del flujo.
sleep 1171   # 901 + 2*135, holgura sobre el mínimo; registrar inicio/fin reales
journalctl -u bakata-host-agent-poller@sandbox.service \
  --since "$T_MASK" --no-pager -o short-iso \
  > poller-journal-during-wait.txt
grep -c '"signaled":' poller-journal-during-wait.txt   # debe ser >= 2
T_FLOW=$(date -u +%FT%TZ)
printf 'T_FLOW=%s\n' "$T_FLOW" >> "$A12_MARKS_FILE"
echo "T_FLOW=$T_FLOW"
```

1. Solo después de `T_FLOW`, publicar (identidad dispatcher del sandbox,
   fuera del agente) la operación `observe/host-health` de §2.1 con approval
   fijada por VersionId+SHA-256. Registrar VersionId del slot nuevo y
   `not_before`.
2. El poller ya está en marcha desde antes del `sleep` (no arrancarlo aquí).
   Esperar al siguiente ciclo (≤135 s) y leer `signal.json` (solo
   identificadores/hashes) en el directorio compartido
   `/var/lib/bakata/host-agent-signal/`: PASS si `signaled=true` una
   vez, cero claims/recibos/procesos del poller antes del disparo, y
   el ejecutor **no** se arranca a mano en este paso. Mientras la
   confirmación de consumo no llegue, el poller rearma la misma
   identidad en ciclos siguientes (`rearmed=true`, con backoff):
   eso es esperado y no cuenta como re-señal de una versión nueva.
3. La `.path` ya armada dispara el ejecutor al cambiar `signal.json`
   (esto es la recogida en vivo de A-2): comprobar en el journal que
   quien activó `bakata-host-agent-executor@sandbox.service` fue la
   unidad `.path` y esperar a que termine. PASS si: 1 ejecución, 1
   versión de claim, 1 versión de recibo `succeeded` con
   `deployment_verified=false` y `execution_authorized=false`,
   `claimed_at - not_before <= 180 s` (p95 de A-6/A-7 en esta ventana
   con una sola muestra: registrar el valor). Un `systemctl start`
   manual del ejecutor solo vale como entrada explícita registrada
   del operador; si se usa, A-2 en vivo por `.path` es FAIL aunque
   el observe funcione.
4. Segunda pasada sin tocar el slot: con el poller en marcha, esperar
   ≥136 s (un intervalo máximo completo 120+15 s más margen) — tras
   la confirmación de consumo el poller deja de rearmar (`rearmed`
   deja de aparecer y `consumed-signal.json` nombra la identidad) —
   y forzar un re-disparo (`systemctl start
   bakata-host-agent-executor@sandbox.service` como arranque espurio
   registrado, o reiniciar el poller y releer). PASS si el gate
   responde `skipped/signal-already-consumed` antes de construir
   sesión, sin 2ª ejecución ni versiones nuevas de claim/recibo
   (replay A-8 reducido a esta ventana).
5. **Stage solo si procede**: si la revisión independiente de
   `release.stage` está cerrada y §3.7 del runbook está en PASS en sandbox,
   repetir A-12 con la secuencia `observe(n) → stage(n+1) → observe(n+2)`
   del runbook §3.7 (conteos 1/1/1, cero `EACCES`, `current` intacto, sin
   switch/CID/latch). Si §3.7 no está cerrado, registrar «stage: FAIL por
   gate, no evaluado» — nunca un PASS parcial de stage.
6. Parar poller/ejecutor y asignar `T_CLOSE` al cerrar:

```bash
systemctl stop bakata-host-agent-signal@sandbox.path \
               bakata-host-agent-poller@sandbox.service \
               bakata-host-agent-executor@sandbox.service
T_CLOSE=$(date -u +%FT%TZ)
printf 'T_CLOSE=%s\n' "$T_CLOSE" >> "$A12_MARKS_FILE"
echo "T_CLOSE=$T_CLOSE"
```

La ventana de medición SSM es `[T_MASK, T_CLOSE]`.

### 2.4 Conteo SSM == 0 (CloudTrail) y coste (meter)

Usar `host_agent_a12.py` del SHA revisado para A12-6. Recuperar los UTC
exactos `T_MASK` y `T_CLOSE` del expediente. Mantener el periodo de
entrega de CloudTrail antes de iniciar la serie. La cuenta, región,
ventana inclusiva y tamaño de página se mantienen fijos. El fichero
de alcance, privado fuera de Git y aprobado en §2.1, tiene este esquema:

```json
{
  "schema": "bakata-a12-scope-v1",
  "sandbox_node": "mi-0123456789abcdef0",
  "agent_roles": [
    "arn:aws:iam::765761474007:role/BakataHostAgentPoller",
    "arn:aws:iam::765761474007:role/BakataHostAgentExecutor"
  ],
  "excluded_nodes": {
    "mi-0fedcba9876543210": "ID_TICKET/REGISTRO_EXCLUSION"
  }
}
```

Invocar con la sesión consultante aprovisionada, conservar stdout en
el expediente privado y comprobar el código de salida directamente.

```text
python3 infra/host-agent/host_agent_a12.py \
  --account 765761474007 --region us-east-1 --page-size 50 \
  --t-mask T_MASK_UTC --t-close T_CLOSE_UTC --scope RUTA_PRIVADA_ALCANCE.json
```

`GetCallerIdentity` obtiene del transporte la identidad consultante antes
de cada exportación, con las mismas credenciales fijadas que usan las
páginas. Debe coincidir con la cuenta y queda incorporada al contexto.
Cada consulta `lookup-events --no-paginate` exige `rc=0` antes de parsear
un JSON UTF-8. Solo la **ausencia** de `NextToken` termina la fuente.
Cuando existe, viaja en el JSON nativo `--cli-input-json` de la página
siguiente sin shell ni archivos de token. Tokens o IDs repetidos, y
cualquier página inválida o parcial, abortan la exportación.

El validador coteja `CloudTrailEvent` con fila nativa, ID `eventID`,
fuente, región, hora exacta con zona, ventana, actor/sesión y recursos.
El colector sella contexto, cadena de huellas, terminación y conteos
para `ssm.amazonaws.com` y `ssmmessages.amazonaws.com`. El comparador
revalida ambas fuentes en el mismo proceso. Los JSON archivados y
hashes calculados fuera del colector son evidencia para revisión; no
autorizan un PASS formal. El informe conserva la procedencia y vista
saneada de ambas exportaciones, huellas de 64 hex con LF y exclusiones
aplicadas con su referencia. No vuelca los payloads de CloudTrail.

Se requieren dos exportaciones consecutivas completas e idénticas por
fuente (300 s entre consultas, hasta cinco exportaciones). También se
exigen cero eventos del sandbox o agente y cero filas sin atribución
o exclusión documentada. Se excluyen nodos ajenos con vínculo de
recurso nativo al alcance aprobado. Cualquier evento del sandbox cuenta,
aunque sea mantenimiento. Hacer A-5 fuera de la ventana. La estabilidad
describe lo observado en la ventana; no prueba ausencia futura de
eventos o de entregas tardías.

`host_agent_ssm_meter.py` sigue siendo la medición longitudinal offline
del uso 7/30 días (baseline ~8006 `SendCommand`/30 d). El PASS de A-12
requiere todos los criterios §2.5, además del resultado del colector.

### 2.5 PASS/FAIL de A-12 (todos deben pasar)

| # | Criterio | PASS | FAIL |
|---|---|---|---|
| A12-1 | SSM parado y enmascarado durante toda la ventana | `inactive`+`masked` en apertura, flujo y cierre | cualquier reactivación o intento de arranque |
| A12-2 | Sin credenciales SSM/SSO alcanzables | tests `! -r` §2.2 en verde; ejecuciones solo con credenciales del helper (sidecars por rol presentes, TTL ≤900) | dependencia de `/root/.aws`, SSO, IMDS o env del operador |
| A12-3 | Espera cumplida | `.path` armada y poller arrancado **antes** del `sleep` de §2.3, ≥2 ciclos de sondeo en el journal de la espera (antes de `T_FLOW`), publicación solo tras `T_FLOW` y `T_FLOW - T_MASK > 900 s` | `.path`/poller arrancados tras la espera, <2 ciclos, publicación antes de `T_FLOW` o flujo antes de 900 s |
| A12-4 | Poller→señal→`.path` (A-2 en vivo) | 1 señal nueva por versión `ready` (`rearmed` solo rearma la misma identidad sin confirmación), 0 writes S3 del poller, y el ejecutor activado por la `.path` sin arranque manual | re-señal de versión nueva, claim/recibo del poller, o ejecutor arrancado a mano para satisfacer el paso |
| A12-5 | Ejecutor observe | ejecuciones=1, claims=1 versión, recibos=1 versión, estado cerrado correcto, ready→claim ≤180 s | cualquier desviación o 2ª ejecución en §2.3.4 |
| A12-6 | SSM == 0 en ventana | 0 eventos atribuibles en CloudTrail (§2.4), con `NextToken` agotado en ambas fuentes, cada página con éxito+JSON válido, y dos exportaciones consecutivas completas idénticas tras espera de entrega | ≥1 evento del sandbox, cualquier página fallida/incompleta, exportación abortada o sin estabilizar; negativos SSM de A-5 dentro de la ventana |
| A12-7 | Reloj | offset ≤5 s, sin saltos en la ventana | skew >5 s en cualquier registro |
| A12-8 | Stage (si §3.7 cerrado) | secuencia §2.3.5 con conteos 1/1/1 y `current` intacto | cualquier bloqueo por ownership/ejecución extra; si §3.7 no cerrado: FAIL por gate para stage, sin bloquear el PASS de `observe` |

### 2.6 Rollback de la ventana (ensayado, en orden inverso)

```bash
systemctl stop bakata-host-agent-signal@sandbox.path \
               bakata-host-agent-poller@sandbox.service \
               bakata-host-agent-executor@sandbox.service
# revocar credenciales gestionadas del host (no las claves PKI), cada
# una como su usuario de servicio:
runuser -u bakata-poller -- /usr/bin/python3 \
  /opt/bakata-host-agent/infra/host-agent/host_agent_credentials.py \
  revoke --config /etc/bakata/host-agent/credentials-poller.json
runuser -u bakata-executor -- /usr/bin/python3 \
  /opt/bakata-host-agent/infra/host-agent/host_agent_credentials.py \
  revoke --config /etc/bakata/host-agent/credentials-executor.json
# restaurar credenciales del sandbox y SSM solo dentro del sandbox:
for D in /root/.aws /home/bakata-poller/.aws /home/bakata-executor/.aws; do
  [ -d "$D" ] || continue
  for F in credentials sso; do
    [ -e "$D/$F.accreditation-disabled" ] && mv "$D/$F.accreditation-disabled" "$D/$F"
  done
done
systemctl unmask amazon-ssm-agent
systemctl start amazon-ssm-agent
```

Si A-12 da FAIL de identidad/signer: además deshabilitar ambos perfiles
(§1.8) antes de reactivar SSM en el sandbox, y no declarar ningún PASS. El
estado local (`/var/lib/bakata/host-agent`: high-water, marcas, cuarentena)
no se borra nunca en rollback; es evidencia y barrera anti-replay.

**Evidencia §2**: bundle del runbook §3.5 más: salidas de §2.1–§2.2 con
horas UTC, `signal.json`, recibo/claim con VersionId+SHA-256, exportaciones
CloudTrail de §2.4 con la consulta literal, tabla §2.5 firmada por persona
distinta de quien ejecutó, y resultado del rollback ensayado.

## 3. Revisión del PR #634 (mirror ECR) — evidencia 2026-12-16

Método: `gh pr view/diff/checks 634` y lectura de los locks en el head.
**No se ha fusionado ni modificado el PR.** Estado literal:
`OPEN`, título *«Draft: verify CI mirror source manifests and isolate
publication access»*, head `e6ada29e2a51ece8899d7a97a3ba1f2e4d460c8a`
(`chatgpt/ci-mirror-publication`), base `chatgpt/c1-runtime-unified`
(`8cc456e51fa7a0f90654da95563bda08a8996f47`), mergeable según GitHub.
30 ficheros en el diff (workflows de diagnóstico, `scripts/ecr_ci_mirror_*`,
`infra/ecr/ci-mirror-*.json`, `docs/ci/mirror-publication.md`).
**Cero cambios a consumidores** (`ci.yml`, `compose.yaml`, Dockerfiles):
el propio cuerpo del PR lo declara («no publication, or CI consumer
changes»).

### 3.1 Qué pulls de Docker Hub hace hoy Full CI (base 27d061c8)

Referencias por digest (implícito `docker.io/library/...` salvo ghcr):

| Referencia | Dónde | Destino espejo en el lock |
|---|---|---|
| `php@sha256:a59cecda…` (índice) ×48 en `ci.yml` (ocurrencias verificadas), ×1 en `bqi-qa-validation.yml` | `docker run` directos en lanes php/commerce/intelligence-preview | `bakata/ci-mirror/php@sha256:ce7b2962…` (hoja amd64) |
| `mariadb@sha256:3142de55…`, `wordpress@sha256:5514072b…` (apache), `wordpress@sha256:fc50189a…` (cli) en `compose.yaml` | `bci-store-prepare`/`bootstrap`: `docker compose up -d db wordpress` y bootstrap de la tienda | `…/mariadb@sha256:1e6006c6…`, `…/wordpress@sha256:c0e9307f…`, `…/wordpress@sha256:e20af0d0…` |
| `python:3.12-slim@sha256:191083cd…` | `services/intelligence/Dockerfile` (lane intelligence build) | `…/python@sha256:4a68d316…` |
| BuildKit vía `docker/setup-buildx-action@v3.11.1` (sin pin de imagen en el repo) | `ci.yml` lanes con buildx | `…/buildkit@sha256:8733a132…` **no** sustituye por sí solo el pull interno de la action (ver G5) |
| `python@sha256:5b5fe805…` | `services/commerce-proxy/Dockerfile` | **fuera del lock** (G6) |
| `wordpress:php8.3-apache@sha256:9b46af6a…` | `infra/research-worker/Dockerfile` | **fuera del lock** (G6; distinta digest que la del compose) |

El lock (`ci-mirror-source-lock.json`, observación 48873625163) publica, si
se ejecutara, **seis hojas amd64 en cinco repos privados e inmutables**
`765761474007.dkr.ecr.us-east-1.amazonaws.com/bakata/ci-mirror/<repo>@<hoja>`
(+ tag inmutable `sha256-<hoja>`): buildkit, mariadb, php, python y wordpress
(apache+cli comparten repo). Los locks candidatos añaden: php Alpine
(`562eb996…`, 0 HIGH/CRITICAL), python Alpine (`fbf2c61c…`, 0, pero exige
añadir `openssl` en el Dockerfile), WP-CLI upstream (`94c0df53…`, 0 en scan
pero **rompe la activación de WooCommerce**), WP FPM Alpine (`684f1445…`,
1 HIGH en `dbus-libs` antes del parche diagnóstico y cambio de topología
Apache→FPM pendiente). Todos con `publication_authorized=false`.

### 3.2 Checks del head (2026-12-12) y qué significan

| Check | Resultado | Motivo literal |
|---|---|---|
| `stage (php|python|mariadb|wordpress-apache|wordpress-cli|buildkit)` ×6 | FAILURE | `ValueError: HIGH/CRITICAL findings` — las seis hojas del lock no pasan su propio gate de escaneo |
| `candidate (buildkit|mariadb|wordpress-apache)` | FAILURE | buildkit `unchanged-known-blocked`; mariadb UBI9 bloqueado (25 HIGH+1 CRITICAL en `gosu`); wordpress FPM bloqueado (1 HIGH) |
| `store (candidate)` | FAILURE | WP-CLI 3.0.1 upstream: falla activación de WooCommerce (faltan tablas `wp_woocommerce_attribute_taxonomies`) |
| `store (baseline)`, `store (derived)`, `php`, `python`, `buildkit`, `mariadb`, `fpm`, `observe`, `inventory`, `unit` ×2 | SUCCESS | diagnósticos derivados/candidatos acotados; `derived` = CLI 2.12.0 antiguo copiado sobre la hoja Alpine limpia |
| `publish`, `preflight` (ECR candidate publication) | SKIPPED | publicación solo por `workflow_dispatch` en `release/ecr-bootstrap` protegido con ECR publisher role; en PR nunca publica |

La documentación del propio PR (`docs/ci/mirror-publication.md`) registra
además derivados reconstruidos con scan limpio en runs diagnósticos
(gosu de MariaDB recompilado, BuildKit recompilado con runc/CNI parcheados,
FPM con `dbus-libs` parcheado): son experimentos en runners desechables,
**no** un conjunto publicable — sin build lock reproducible ni política de
publicación de derivados.

### 3.3 Gaps exactos para eliminar la dependencia de Docker Hub en Full CI

- **G1 — Sin conjunto publicable bajo su propio gate.** Las seis hojas del
  lock están bloqueadas por HIGH/CRITICAL y el publicador las rechaza
  (`verify_reports`). Hace falta decidir y ejecutar una de dos: publicar
  derivados reconstruidos con procedencia/build-lock revisados (el camino
  que la doc del PR viene ensayando), o cambiar el gate con autorización
  explícita (la doc dice «no exception»). Hoy `prepare` no puede producir un
  recibo completo.
- **G2 — WP-CLI upstream no sirve.** 3.0.1 escanea limpio pero rompe
  WooCommerce; la vía verde es el derivado (binario 2.12.0 exacto sobre base
  limpia), que hoy es un `docker build` diagnóstico en el runner, no una
  imagen espejo con procedencia.
- **G3 — WordPress Apache sin hoja limpia.** No hay Apache upstream limpio;
  FPM-Alpine exige cambio de topología (proxy FastCGI, salud, rutas,
  consumidores) además del parche de `dbus-libs` y de fijar la versión
  7.1.5 exacta. Cambiar solo el pin Apache→FPM es incorrecto.
- **G4 — BuildKit/MariaDB limpios solo como derivados.** Recompilaciones de
  `runc`/CNI/`gosu` con Go 1.27.5 y paquetes de host experimentales: falta
  el build lock reproducible (fuentes, toolchains y paquetes fijados por
  digest) y su política de publicación.
- **G5 — Consumidores sin reescribir y auth inexistente.** El PR no toca
  `ci.yml`/`compose.yaml`/Dockerfiles. La reescritura es: los 48 `php@`
  directos y los 3 `image:` de `compose.yaml` y el `FROM` de intelligence
  pasan de índice `docker.io/...@<índice>` a hoja ECR
  `…/bakata/ci-mirror/<repo>@<hoja>`; pero ECR es privado y hoy Full CI no
  tiene lector: hace falta un rol OIDC de solo lectura
  (`ecr:GetAuthorizationToken` + `BatchGetImage`/`GetDownloadUrlForLayer`/
  `Describe*` en los cinco repos, sin más), login en CI antes de los pulls
  y decisión para PRs de forks (sin OIDC no podrán leer ECR privado: o solo
  se exige el mirror en ramas del repo, o se mantiene fallback). El único
  rol definido en el PR es el **publicador** local humano
  (`BakataEcrCiMirrorPublisher`, SSO con `userid` exacto, sin tocarlo aquí).
  Además `setup-buildx-action` descarga su propia imagen `moby/buildkit`
  interna: hay que verificar empíricamente cómo apuntarla al espejo
  (input de imagen del builder) o sustituir su uso; el lock por sí solo no
  elimina ese pull.
- **G6 — Fuera del lock.** `services/commerce-proxy` (`python@5b5fe805…`),
  `infra/research-worker` (`wordpress@9b46af6a…`, digest distinta de la del
  compose), `ghcr.io/dgcosenza/mariadb` y `axllent/mailpit` en composes
  BQI/sandbox, y los tags sin digest de `scripts/compose-receipt-race.yaml`
  seguirían tirando de registros públicos si entran en el alcance de Full CI.
  «Sin Docker Hub» debe definirse como: cero referencias `docker.io`
  (explícitas o implícitas por nombre corto) en los lanes de `ci.yml`
  tras G5, con una lista cerrada y verificable — no «todo el repo».
- **G7 — Base divergente.** La base del PR (`8cc456e5`) no es ancestro de la
  línea actual (`27d061c8`; base común `94d93773`, 161/317 commits por lado).
  En la línea actual `ci.yml` ya no usa `scripts/bci_image_pull.py` (fichero
  de aquella base, ausente aquí) y los pines de `compose.yaml` coinciden hoy,
  pero el PR debe rebasarse a la rama destino real y re-ejecutar sus tests
  en el SHA exacto resultante antes de cualquier publicación.
- **G8 — Publicación no ejecutada ni autorizada.** Repos ECR verificados el 2026-12-11 (no verificado en vivo aquí), según la doc del PR;
  ninguna imagen publicada (job `publish` saltado; el camino local exige
  recibo de aprobación con hash). Sin recibos de publicación no hay
  consumidores que migrar.
- **G9 — Sin Full CI del SHA final.** Por la política de iteración registrada
  en la doc del PR, los checks automáticos de PR no son Full BCI; hace
  falta Full CI verde del SHA exacto que se integre, y repetirlo si el SHA
  cambia (incluido tras el rebase de G7).
- **G10 — Secretos/permisos necesarios, en orden.** (1) Parámetros del
  publicador ya plantillados en el PR (ARN de rol SSO humano exacto +
  `userid`, sin defaults) — autorización aparte, sin ejecutar aquí.
  (2) Rol lector OIDC nuevo para GitHub Actions + variables del repo con su
  ARN (sin secretos de larga vida). (3) Evidencia de publicación por imagen
  (recibo local + re-descarga verificada de cada digest en destino).
  (4) Workflow de consumo en `ci.yml` con login ECR acotado por job y
  `pull_policy`/errores visibles si el lector falla. Ninguno de estos
  (2)–(4) existe en el PR.

Secuencia mínima tras G1–G10: derivados/build-locks cerrados → `prepare`
local con recibo → autorización de publicación → publicar y re-verificar
digests en ECR → rol lector OIDC → reescribir referencias (G5/G6) en un PR
distinto → Full CI del SHA final → recién ahí hablar de independencia.

## 4. Probe de Docker Hub (workflow manual acotado)

Se añade en esta rama `.github/workflows/dockerhub-probe.yml`:
`workflow_dispatch` **solo**, `permissions: contents: read`, un job
`ubuntu-24.04` con `timeout-minutes: 5` que ejecuta **un único**
`docker manifest inspect` (con `timeout 120`) del índice `php@sha256:a59c…`
ya usado por `ci.yml`, sin checkout, sin secretos y sin ejecutar suites; el
resultado se imprime como `DOCKERHUB_PROBE_PASS`/`DOCKERHUB_PROBE_FAIL` y la
conclusión del job es la medición: el workflow usa exactamente
`rc=0; timeout 120 docker manifest inspect ... || rc=$?` antes de
cualquier `if` (el shell `bash -e` por defecto abortaría el paso en un
inspect fallido antes de un `rc=$?` en la línea siguiente, enmascarando
el código real); si `rc==0` imprime PASS y sale 0, y si no imprime FAIL con
el rc real (incluido 124 de timeout), vuelca el stderr y sale con ese rc
(nada de enmascarar). El wrapper está probado offline con stub para
0, fallo ordinario y 124, sin despachar ningún workflow.

Resultado literal del intento (2026-12-16, único despacho, rama
`feat/host-agent-signer-accreditation` en `324fcd1b`): **no ejecutable desde
la rama**. GitHub resuelve `workflow_dispatch` exigiendo el fichero en la
rama por defecto:

```text
$ gh workflow run dockerhub-probe.yml --ref feat/host-agent-signer-accreditation
HTTP 404: workflow dockerhub-probe.yml not found on the default branch
exit=1
```

No se creó ningún run (confirmado con `gh run list --workflow
dockerhub-probe.yml`, mismo 404) y no se re-despachó. El workflow queda
como diseño listo para merge: tras integrarlo en la rama por defecto se
podrá despachar UNA vez con el mismo comando (sin `--ref`, o con la rama
integrable) y su conclusión será la medición. Hasta entonces **no** se
afirma que los pulls de Docker Hub funcionen ni que fallen: eso lo mide el
primer run post-merge, no este intento.

## 5. Qué queda explícitamente sin hacer

Crear anchor/perfiles/roles/certificados/Deny, instalar helper o units,
ejecutar A-12 en vivo, publicar imágenes al mirror ECR, fusionar PR #634 y
despachar Full CI. Tampoco se ha leído ningún secreto: todo lo anterior en
§1–§3 usa placeholders, la propuesta IAM en Git y metadatos públicos del PR.
