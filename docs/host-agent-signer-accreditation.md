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

Generar en la ventana, desde la propuesta aprobada en Git (sin reescribir
políticas a mano), el trust de cada rol sustituyendo el placeholder del
anchor por el **mismo** ARN en ambos, y las inline policies exactas:

```bash
python3 - <<'PY'
import json, pathlib
prop = json.loads(pathlib.Path(
    "infra/iam/bakata-host-agent-identity.proposed.json").read_text())
ta = "<TA_ARN>"
for role in ("poller", "executor"):
    spec = prop["roles"][role]
    trust = json.loads(json.dumps(spec["trust_policy"]).replace(
        "${HostAgentPollerTrustAnchorArn}", ta).replace(
        "${HostAgentExecutorTrustAnchorArn}", ta))
    pathlib.Path(f"/tmp/bakata-{role}-trust.json").write_text(json.dumps(trust))
    pathlib.Path(f"/tmp/bakata-{role}-policy.json").write_text(
        json.dumps(spec["inline_policy"]))
PY
aws iam create-role --role-name BakataHostAgentPoller \
  --assume-role-policy-document file:///tmp/bakata-poller-trust.json \
  --max-session-duration 3600 \
  --query 'Role.[RoleName,Arn,MaxSessionDuration]' --output table
aws iam create-role --role-name BakataHostAgentExecutor \
  --assume-role-policy-document file:///tmp/bakata-executor-trust.json \
  --max-session-duration 3600 \
  --query 'Role.[RoleName,Arn,MaxSessionDuration]' --output table
aws iam put-role-policy --role-name BakataHostAgentPoller \
  --policy-name bakata-host-agent-poller-v1 \
  --policy-document file:///tmp/bakata-poller-policy.json
aws iam put-role-policy --role-name BakataHostAgentExecutor \
  --policy-name bakata-host-agent-executor-v1 \
  --policy-document file:///tmp/bakata-executor-policy.json
for R in BakataHostAgentPoller BakataHostAgentExecutor; do
  aws iam get-role --role-name $R \
    --query 'Role.[RoleName,Arn,MaxSessionDuration,AssumeRolePolicyDocument]' \
    --output json
done
aws iam get-role-policy --role-name BakataHostAgentPoller \
  --policy-name bakata-host-agent-poller-v1 --output json
aws iam get-role-policy --role-name BakataHostAgentExecutor \
  --policy-name bakata-host-agent-executor-v1 --output json
```

PASS de readback: `MaxSessionDuration=3600` — es el **máximo IAM del
rol** (mínimo y valor por defecto de IAM; un máximo de 900 ni siquiera
puede crearse) y **no** es el TTL efectivo: la duración efectiva de
sesión es la del perfil de §1.4, 900 s. Trust con principal
`rolesanywhere.amazonaws.com`, acciones exactamente `sts:AssumeRole`,
`sts:TagSession` y `sts:SetSourceIdentity` (mismo servicio, CN y
anchor; no amplían ningún permiso S3), `aws:SourceAccount=765761474007`,
`aws:PrincipalTag/x509Subject/CN` exacto por rol y `aws:SourceArn` = anchor
de §1.2 en ambos; policy inline idéntica (JSON canónico) a la de la
propuesta. Comparar con `host_agent_iam.py` offline antes de crear nada.

Después, y solo con su propia autorización, aplicar las seis Deny de bucket
de `pending_bucket_guards_not_applied` en la propuesta:
`DenyForeignHostAgentWriter`, `DenyNonConditionalHostAgentWrite`,
`DenyUnencryptedHostAgentWrite`, `DenyHostAgentDeletion`,
`DenyHostAgentSlotOverwrite`, `DenyForeignHostAgentArtifactWriter`.

**Fallo cerrado ante cualquier error de lectura o validación** (el
merge nunca puede borrar una guarda): si la referencia aprobada de
guardas no está en el checkout revisado, STOP explícito sin ningún
`put`. Si `get-bucket-policy` falla por cualquier motivo
(AccessDenied incluido, aunque stdout no venga vacío) o devuelve
salida vacía, JSON roto, `Statement: []` o statements inválidos
(`Action: {}`, `Resource: false`, tipos imposibles), STOP igualmente:
**nunca** se sustituye la política previa por una vacía ni se
prescinde de validarla; la política previa válida se conserva íntegra,
statement a statement, en el merged. Se exige una política previa
válida (JSON con `Version` y lista `Statement` no vacía, Sids únicos,
acción/recurso/principal/condición con tipos válidos). La lectura es
un parser JSON estricto (`object_pairs_hook`): una clave duplicada
en cualquier nivel —en particular dos campos `Statement`, donde el
parser habitual se quedaría solo con el último y perdería una Deny
previa— aborta antes del merge y también en el readback, con cero
puts y la lectura previa conservada íntegra; cada statement debe
llevar exactamente uno de `Principal`/`NotPrincipal` con forma
válida (ambos o ninguno abortan sin put); y el `Id` de la política
previa, si lo hay, se preserva en el merged y se comprueba en el
readback (si no puede preservarse, abortar antes del put). Y las seis
Deny **comparadas en completo** contra la referencia canónica
aprobada incluida en el repo
(`infra/iam/bakata-host-agent-bucket-guards.approved.json`, fijada por
test contra la constante canónica de la herramienta): Sid, `Effect:
Deny`, principal, **acción exacta, recurso exacto y condiciones
exactas** por guarda, no solo el Sid. Una acción cambiada, un recurso
movido a un prefijo ajeno o una condición eliminada abortan con cero
puts, igual que un Sid requerido ya presente con contenido distinto
(conflicto que aborta sin escribir). La secuencia completa —
lectura → validación → merge → escritura → readback — va encadenada
con `&&` dentro del directorio de evidencia del expediente
(`DENY_EVIDENCE_DIR`, exclusivo de esta ventana y **conservado** al
salir, nunca borrado): un `merged` rancio de un intento anterior no
puede existir ni re-aplicarse sin quedar como evidencia del intento. El merge y la verificación
son la herramienta offline `infra/host-agent/host_agent_bucket_guards.py`
(tests en `scripts/test_bci_host_agent_bucket_guards.py`: AccessDenied
—también con stdout no vacío—, salida vacía, JSON roto,
`Statement: []`, conflicto de Sid, acción cambiada, recurso a prefijo
ajeno, condición eliminada, `Action: {}` y `Resource: false`,
claves JSON duplicadas en cualquier nivel (dos `Statement`, dos
`Sid`, también en el readback), statement sin `Principal`/
`NotPrincipal` o con ambos, e `Id` no preservado/no re-verificado
producen cero puts).

La referencia aprobada vive **en el repo**, en
`infra/iam/bakata-host-agent-bucket-guards.approved.json` (documento
`{"Version":"2012-10-17","Statement":[…seis statements completos…]}`):
es la materialización revisada de los nombres y alcances de
`pending_bucket_guards_not_applied`, y la herramienta la compara en
completo contra su referencia canónica embebida (un test fija que
ambas coinciden), así que ni una copia manipulada en el expediente ni
una deriva entre fichero y herramienta pueden dar PASS con guardas
ineficaces. El procedimiento se ejecuta desde el checkout en el SHA
revisado, con esa ruta del repo. Sin el fichero, STOP: no se aplica
ninguna Deny y no se habilita ningún perfil.

**Ventana de escritor exclusivo (obligatoria; `PutBucketPolicy` no
tiene CAS).** El readback final solo prueba que se escribió el
merge, no que nadie cambió la política entre la lectura inicial y
el `put`. Por eso todo el tramo lectura inicial → readback debe
correr dentro de una ventana de escritor exclusivo para *esta*
bucket policy, incluidos los escritores IaC (pipelines de drift/
apply, cualquier automatismo que reponga la plantilla) y cualquier
operador de consola: el propietario de la ventana es el operador
responsable del bucket de storage nombrado en el ticket (persona o
rol de guardia, registrado antes de abrirla, junto con hora UTC de
apertura y ticket), que congela esos escritores durante la ventana
— sin esa acreditación (propietario nombrado + freeze IaC
registrado) el procedimiento aborta con cero puts antes del primer
`get`. La acreditación exigible no es una variable suelta: es un
fichero de atestación JSON (`DENY_FREEZE_ATTESTATION_FILE`, fuera de
Git) vinculado a esta política, con exactamente las claves
`bucket`/`owner`/`ticket`/`freeze_iac_confirmed`/
`window_start_utc`/`window_end_utc`. Esa atestación se captura
**una sola vez** al abrir la ventana: sus bytes y su SHA-256 quedan
conservados inmutables en el expediente y gobiernan todo el
intento, con identidad y vigencia reconfirmadas sobre esa copia
exacta **antes del primer `get`**, **justo antes del `put`** y
**al emitir el veredicto** (mismos bucket/propietario/ticket,
freeze IaC confirmado en `true` y ventana UTC vigente). Una
atestación distinta —aunque también válida para el mismo
bucket/propietario/ticket— aceptada en una comprobación posterior
aborta el intento sin `put` o, tras el `put`, deja el resultado
DESCONOCIDO sin PASS, igual que si la ventana hubiera vencido; si
la atestación falta, expiró o no coincide, se aborta sin `put`. La
evidencia previa se conserva siempre en el expediente
(`DENY_EVIDENCE_DIR` absoluto, fuera de Git, **nuevo y exclusivo**:
privado `0700`, creado con `mkdir` sin `-p` antes del primer
`get` —si ya existe, se aborta sin reutilizarlo—). El destino se
resuelve con `realpath` y se valida **antes de crear el
expediente**: si la ruta resuelta cae dentro de un
worktree/directorio Git (cualquier ancestro con `.git`), se
aborta sin crear nada ni llamar a AWS; la ruta absoluta sola no
basta. Las rutas **resueltas** (directorio de evidencia y fichero
de atestación) se asignan y gobiernan todo el procedimiento; ningún
paso vuelve a la ruta original sin resolver. Snapshot inicial
+ su hash, relectura pre-put + su hash, merged y readback quedan en
ese directorio al terminar — ningún `trap` los borra; los destinos
de evidencia (inicial, merged, relectura y readback) **y sus
ficheros de hash** se reservan en exclusiva real antes del primer
`get` y se recotejan justo antes del `put` (`test ! -e`/`test ! -L`
antes de crear, `noclobber` como `O_EXCL` de respaldo, y tipo
regular sin enlaces antes de escribir: un `-f`/`-w` o un enlace a
un destino inexistente jamás se sigue), así que un destino no
reservable aborta antes de mutar nada; si el directorio no puede
crearse/conservarse, se aborta sin `put`. Cada reconfirmación exige
la coincidencia **triple** —hash capturado al abrir la ventana ==
**copia conservada del hash en el expediente** == bytes
verificados— junto con la identidad y la vigencia (misma fijación
triple para el snapshot inicial), y ese cotejo de la atestación es
el **último control antes del `put`**; si tras el `put` el readback
no puede acreditarse (hash o copia del hash no conservables, o el
par readback/hash conservado no reverifica en el PASS), el
resultado es DESCONOCIDO sin PASS. La acreditación
offline que se guarda en el expediente
(fuera de Git) es: (a) la atestación del propietario (nombre/rol,
ticket, inicio/fin UTC, freeze IaC confirmado), (b) el snapshot
`before.json` con su hash SHA-256 de 64 hex obtenido con `rc==0`
comprobado directamente, y (c) la relectura y comparación del
documento completo **justo antes del `put`**: si la relectura
falla, si el documento completo difiere del snapshot (deriva), si
su hash no coincide, o si la exclusión no puede acreditarse, se
aborta sin put. La ventana se libera solo tras el veredicto del
readback (PASS o FAIL/DESCONOCIDO resuelto), registrando el fin.
El snapshot+hash prueba la igualdad inicial→pre-put; la atestación
del propietario es la que acredita la exclusión en el tramo
final relectura→put, que ningún readback puede probar por sí solo.

```bash
BUCKET=bakata-control-storage-packagebucket-e2v3ayi3y7c3  # propuesta: "bucket"
BUCKET_GUARDS_JSON="infra/iam/bakata-host-agent-bucket-guards.approved.json"
# Ventana de escritor exclusivo: propietario nombrado (operador del
# bucket de storage / rol de guardia) + ticket, con los escritores
# IaC y de consola congelados desde ANTES de la primera lectura
# hasta DESPUÉS del veredicto del readback (ver prosa). Sin esto,
# o sin kit de freeze registrado en el ticket, STOP con cero puts:
DENY_WINDOW_OWNER="${DENY_WINDOW_OWNER:?propietario de la ventana de escritor exclusivo requerido}"
DENY_WINDOW_TICKET="${DENY_WINDOW_TICKET:?ticket de la ventana de escritor exclusivo requerido}"
DENY_FREEZE_ATTESTATION_FILE="${DENY_FREEZE_ATTESTATION_FILE:?fichero de atestación de freeze de la ventana requerido}"
DENY_EVIDENCE_DIR="${DENY_EVIDENCE_DIR:?directorio de evidencia del expediente requerido (fuera de Git)}"
case "$DENY_EVIDENCE_DIR" in
  /*) ;;
  *) echo "STOP: DENY_EVIDENCE_DIR debe ser una ruta absoluta fuera de Git"; exit 1 ;;
esac
# UNA sola atestación de freeze gobierna TODO el intento: al
# abrir la ventana se leen sus bytes una vez, se validan (fichero
# JSON con bucket/propietario/ticket exactos, freeze IaC confirmado
# y ventana UTC vigente) y quedan conservados inmutables en el
# expediente junto a su SHA-256. Cada reconfirmación posterior
# (antes del primer get, justo antes del put y al emitir el
# veredicto) exige que el snapshot conservado y el fichero origen
# sigan siendo exactamente esos bytes (mismo hash) y que la ventana
# siga vigente: una atestación DISTINTA aunque también válida para
# el mismo bucket/propietario/ticket aborta el intento, nunca se
# acepta en la segunda comprobación. Sin atestación válida no hay
# exclusión acreditable: cero gets y cero puts.
capture_freeze_attestation() {
  [ -f "$DENY_FREEZE_ATTESTATION_FILE" ] && [ -s "$DENY_FREEZE_ATTESTATION_FILE" ] || {
    echo "STOP: fichero de atestación de freeze ausente o vacío: $DENY_FREEZE_ATTESTATION_FILE" >&2
    return 1
  }
  python3 - "$DENY_FREEZE_ATTESTATION_FILE" \
      "$WORK/freeze-attestation.json" "$BUCKET" \
      "$DENY_WINDOW_OWNER" "$DENY_WINDOW_TICKET" <<'PY' || return 1
import datetime as dt, hashlib, json, sys

def _no_duplicates(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError("duplicate-json-key")
        row[key] = value
    return row

try:
    raw = open(sys.argv[1], "rb").read()
    if not raw:
        sys.exit(1)
    doc = json.loads(raw.decode("utf-8"),
                     object_pairs_hook=_no_duplicates)
    if type(doc) is not dict or set(doc) != {
            "bucket", "owner", "ticket", "freeze_iac_confirmed",
            "window_start_utc", "window_end_utc"}:
        sys.exit(1)
    if (doc["bucket"] != sys.argv[3] or doc["owner"] != sys.argv[4]
            or doc["ticket"] != sys.argv[5]
            or doc["freeze_iac_confirmed"] is not True):
        sys.exit(1)
    start = dt.datetime.fromisoformat(
        str(doc["window_start_utc"]).replace("Z", "+00:00"))
    end = dt.datetime.fromisoformat(
        str(doc["window_end_utc"]).replace("Z", "+00:00"))
    now = dt.datetime.now(dt.timezone.utc)
    if start.tzinfo is None or end.tzinfo is None or not start <= now <= end:
        sys.exit(1)
    # Conservación exclusiva: el snapshot nace con el expediente y
    # jamás se sobrescribe en este intento.
    with open(sys.argv[2], "xb") as fh:
        fh.write(raw)
    sys.stdout.write(hashlib.sha256(raw).hexdigest())
except Exception:
    sys.exit(1)
PY
}
check_freeze_attestation() {
  # Fijación TRIPLE e independiente de la captura: el hash capturado
  # al abrir la ventana ($DENY_FREEZE_ATTESTATION_SHA256, argv 7),
  # la COPIA CONSERVADA en el expediente
  # (freeze-attestation.json.sha256, argv 6) y los bytes verificados
  # (snapshot conservado y fichero origen) deben coincidir los
  # tres. Alterar solo la copia conservada o solo la variable de
  # captura hace fallar la reconfirmación aunque los bytes sigan
  # intactos, y sustituir el origen por otra atestación válida para
  # el mismo bucket/propietario/ticket también (sus bytes no dan
  # el hash capturado).
  python3 - "$WORK/freeze-attestation.json" \
      "$DENY_FREEZE_ATTESTATION_FILE" "$BUCKET" \
      "$DENY_WINDOW_OWNER" "$DENY_WINDOW_TICKET" \
      "$WORK/freeze-attestation.json.sha256" \
      "$DENY_FREEZE_ATTESTATION_SHA256" <<'PY' || return 1
import datetime as dt, hashlib, json, sys

def _no_duplicates(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError("duplicate-json-key")
        row[key] = value
    return row

try:
    snapshot_raw = open(sys.argv[1], "rb").read()
    origin_raw = open(sys.argv[2], "rb").read()
    conserved = open(sys.argv[6], "r", encoding="utf-8").read().split()
    if not conserved:
        sys.exit(1)
    expected = conserved[0]
    captured = sys.argv[7]
    if (len(expected) != 64
            or any(ch not in "0123456789abcdef" for ch in expected)
            or len(captured) != 64
            or any(ch not in "0123456789abcdef" for ch in captured)):
        sys.exit(1)
    # Triple: captura == copia conservada == bytes verificados.
    if captured != expected:
        sys.exit(1)
    if (hashlib.sha256(snapshot_raw).hexdigest() != expected
            or hashlib.sha256(origin_raw).hexdigest() != expected):
        sys.exit(1)
    doc = json.loads(snapshot_raw.decode("utf-8"),
                     object_pairs_hook=_no_duplicates)
    if type(doc) is not dict or set(doc) != {
            "bucket", "owner", "ticket", "freeze_iac_confirmed",
            "window_start_utc", "window_end_utc"}:
        sys.exit(1)
    if (doc["bucket"] != sys.argv[3] or doc["owner"] != sys.argv[4]
            or doc["ticket"] != sys.argv[5]
            or doc["freeze_iac_confirmed"] is not True):
        sys.exit(1)
    start = dt.datetime.fromisoformat(
        str(doc["window_start_utc"]).replace("Z", "+00:00"))
    end = dt.datetime.fromisoformat(
        str(doc["window_end_utc"]).replace("Z", "+00:00"))
    now = dt.datetime.now(dt.timezone.utc)
    if start.tzinfo is None or end.tzinfo is None or not start <= now <= end:
        sys.exit(1)
except Exception:
    sys.exit(1)
PY
}
# El DESTINO se resuelve y valida ANTES de crear el expediente:
# realpath de DENY_EVIDENCE_DIR (y del fichero de atestación)
# fuera de todo worktree/directorio Git -- cualquier ancestro
# resuelto con `.git` aborta sin crear el expediente y sin
# ninguna llamada; una ruta absoluta dentro del checkout no vale.
# Las rutas RESUELTAS se asignan y gobiernan TODO el procedimiento
# (mkdir, WORK, atestación origen y cada evidencia): ningún paso
# posterior vuelve a la ruta original sin resolver.
resolved_out=$(python3 - "$DENY_EVIDENCE_DIR" "$DENY_FREEZE_ATTESTATION_FILE" <<'PY'
import os, pathlib, sys

def _inside_git_worktree(raw):
    resolved = pathlib.Path(os.path.realpath(raw))
    return any((ancestor / ".git").exists()
               for ancestor in [resolved, *resolved.parents])

resolved_paths = []
for raw in sys.argv[1:]:
    if not os.path.isabs(raw) or _inside_git_worktree(raw):
        sys.exit(1)
    resolved_paths.append(str(pathlib.Path(os.path.realpath(raw))))
print(resolved_paths[0])
print(resolved_paths[1])
PY
) || {
  echo "STOP: DENY_EVIDENCE_DIR o la atestación de freeze resuelve dentro de un worktree/directorio Git (o no es absoluta); abortar antes de crear el expediente, cero puts"
  exit 1
}
DENY_EVIDENCE_DIR_RESOLVED=$(printf '%s\n' "$resolved_out" | sed -n '1p')
DENY_FREEZE_ATTESTATION_FILE_RESOLVED=$(printf '%s\n' "$resolved_out" | sed -n '2p')
case "$DENY_EVIDENCE_DIR_RESOLVED" in
  /*) ;;
  *) echo "STOP: DENY_EVIDENCE_DIR resuelto no es una ruta absoluta válida; abortar sin crear el expediente, cero puts"; exit 1 ;;
esac
case "$DENY_FREEZE_ATTESTATION_FILE_RESOLVED" in
  /*) ;;
  *) echo "STOP: la atestación de freeze resuelta no es una ruta absoluta válida; abortar sin crear el expediente, cero puts"; exit 1 ;;
esac
DENY_EVIDENCE_DIR="$DENY_EVIDENCE_DIR_RESOLVED"
DENY_FREEZE_ATTESTATION_FILE="$DENY_FREEZE_ATTESTATION_FILE_RESOLVED"
# El expediente es NUEVO, privado y exclusivo de este intento: se
# crea con mkdir SIN -p (falla si ya existe: un directorio previo
# jamás se reutiliza) y modo 0700, fuera de Git. La evidencia debe
# poder conservarse ANTES del primer get; si la creación falla, se
# aborta sin tocar la política. Los snapshots quedan en ese
# directorio al terminar (sin trap de borrado).
mkdir -m 0700 -- "$DENY_EVIDENCE_DIR" || {
  echo "STOP: DENY_EVIDENCE_DIR=$DENY_EVIDENCE_DIR ya existe o no pudo crearse como expediente nuevo y exclusivo; abortar sin put"
  exit 1
}
[ -d "$DENY_EVIDENCE_DIR" ] && [ ! -L "$DENY_EVIDENCE_DIR" ] || {
  echo "STOP: DENY_EVIDENCE_DIR no es un directorio regular (sin enlaces); abortar sin put"
  exit 1
}
WORK="$DENY_EVIDENCE_DIR"
# Reserva exclusiva real de cada destino: test -e/-L ANTES de crear
# (un enlace --incluso dangling-- o un destino preexistente jamás
# se sigue ni se trunca), creación con noclobber del shell como
# O_EXCL de respaldo, y comprobación posterior de fichero regular
# SIN seguir enlaces (`test ! -L` + tipo regular) antes de escribir
# nada en ese destino. `noclobber` solo no basta para todo tipo de
# entrada (un symlink a un destino inexistente se seguiría), y un
# `-f`/`-w` a secas sigue enlaces: este par de helpers es la única
# vía de reserva/verificación de evidencias y hashes.
assert_regular_not_link() {
  [ -f "$1" ] && [ ! -L "$1" ]
}
reserve_exclusive_file() {
  [ ! -e "$1" ] && [ ! -L "$1" ] || return 1
  (set -C; : > "$1") || return 1
  [ -f "$1" ] && [ ! -L "$1" ]
}
# Capturar UNA atestación (bytes+hash en el expediente) y cotejarla
# ANTES del primer get: identidad y vigencia de la ÚNICA atestación
# conservada, nunca una lectura fresca del fichero origen.
DENY_FREEZE_ATTESTATION_SHA256=$(capture_freeze_attestation) || {
  echo "STOP: atestación de freeze no vigente/vinculada (bucket+owner+ticket+freeze+ventana); abortar antes del primer get, cero puts"
  exit 1
}
printf '%s' "$DENY_FREEZE_ATTESTATION_SHA256" | grep -Eq '^[0-9a-f]{64}$' || {
  echo "STOP: hash de la atestación de freeze capturada no es 64 hex; abortar antes del primer get, cero puts"
  exit 1
}
# La copia conservada del hash nace en exclusiva (test ! -e/! -L
# antes de crear + noclobber como O_EXCL de respaldo + fichero
# regular sin enlaces después) en formato sha256sum: es una de las
# referencias de la fijación triple (captura == copia == bytes).
[ ! -e "$WORK/freeze-attestation.json.sha256" ] \
  && [ ! -L "$WORK/freeze-attestation.json.sha256" ] || {
  echo "STOP: el destino del hash conservado de la atestación de freeze ya existe o es un enlace; abortar antes del primer get, cero puts"
  exit 1
}
(set -C; printf '%s  %s\n' "$DENY_FREEZE_ATTESTATION_SHA256" \
  "$WORK/freeze-attestation.json" > "$WORK/freeze-attestation.json.sha256") || {
  echo "STOP: no se pudo conservar en exclusiva el hash de la atestación de freeze; abortar antes del primer get, cero puts"
  exit 1
}
assert_regular_not_link "$WORK/freeze-attestation.json.sha256" || {
  echo "STOP: la copia conservada del hash de la atestación de freeze no es un fichero regular sin enlaces; abortar antes del primer get, cero puts"
  exit 1
}
check_freeze_attestation || {
  echo "STOP: atestación de freeze no vigente/vinculada (bucket+owner+ticket+freeze+ventana); abortar antes del primer get, cero puts"
  exit 1
}
# Reservar TODOS los destinos de evidencia (inicial, merged,
# relectura y readback) Y sus ficheros de hash AHORA, en exclusiva
# real (test ! -e/! -L antes de crear + noclobber como O_EXCL de
# respaldo + fichero regular sin enlaces después: un destino
# preexistente o un enlace jamás se sigue ni se trunca en silencio),
# antes de cualquier lectura: si un destino no puede crearse, la
# preparación aborta antes de mutar nada; jamás se descubre tras
# el put.
for evidence_file in before.json merged.json before-reread.json after.json \
    before.json.sha256 before-reread.json.sha256 after.json.sha256; do
  reserve_exclusive_file "$WORK/$evidence_file" || {
    echo "STOP: destino de evidencia $evidence_file no reservable en exclusiva en el expediente; abortar sin put"
    exit 1
  }
done
echo "ventana escritor-exclusivo: owner=$DENY_WINDOW_OWNER ticket=$DENY_WINDOW_TICKET desde=$(date -u +%FT%TZ)"
PUT_STATE=ok
if [ ! -f "$BUCKET_GUARDS_JSON" ] || [ ! -s "$BUCKET_GUARDS_JSON" ]; then
  echo "STOP: $BUCKET_GUARDS_JSON no está (o está vacío) en el checkout revisado; no aplicar Deny"
  exit 1
fi
assert_regular_not_link "$WORK/before.json" || {
  echo "STOP: el destino reservado before.json ya no es un fichero regular sin enlaces; abortar sin put"
  exit 1
}
aws s3api get-bucket-policy --bucket "$BUCKET" \
  --query Policy --output text > "$WORK/before.json" || {
  echo "STOP: get-bucket-policy falló; no sustituir la política previa ni aplicar Deny"
  exit 1
}
assert_regular_not_link "$WORK/before.json" || {
  echo "STOP: before.json dejó de ser un fichero regular sin enlaces tras la lectura; abortar sin put"
  exit 1
}
[ -s "$WORK/before.json" ] || {
  echo "STOP: get-bucket-policy devolvió salida vacía; abortar sin put"
  exit 1
}
# Snapshot acreditado de la lectura inicial: hash con rc comprobado
# directamente (sin pipeline) y exactamente 64 hex. Se guarda en el
# expediente junto a la atestación de la ventana (fuera de Git).
before_hash_out=$(sha256sum -- "$WORK/before.json") || {
  echo "STOP: sha256sum del snapshot inicial falló; abortar sin put"
  exit 1
}
BEFORE_SHA256=${before_hash_out%% *}
printf '%s' "$BEFORE_SHA256" | grep -Eq '^[0-9a-f]{64}$' || {
  echo "STOP: hash del snapshot inicial no es 64 hex; abortar sin put"
  exit 1
}
assert_regular_not_link "$WORK/before.json.sha256" || {
  echo "STOP: el destino reservado before.json.sha256 ya no es un fichero regular sin enlaces; abortar sin put"
  exit 1
}
printf '%s  %s\n' "$BEFORE_SHA256" "$WORK/before.json" \
  > "$WORK/before.json.sha256" || {
  echo "STOP: no se pudo conservar el hash del snapshot inicial en el expediente; abortar sin put"
  exit 1
}
echo "snapshot inicial sha256=$BEFORE_SHA256 owner=$DENY_WINDOW_OWNER ticket=$DENY_WINDOW_TICKET"
assert_regular_not_link "$WORK/merged.json" || {
  echo "STOP: el destino reservado merged.json ya no es un fichero regular sin enlaces; abortar sin put"
  exit 1
}
merge_rc=0
python3 infra/host-agent/host_agent_bucket_guards.py merge \
  --before "$WORK/before.json" --guards "$BUCKET_GUARDS_JSON" \
  --merged "$WORK/merged.json" || merge_rc=$?
if [ "$merge_rc" -ne 0 ]; then
  echo "STOP: validación/merge falló (rc=$merge_rc); cero puts, no aplicar Deny"
  exit 1
fi
assert_regular_not_link "$WORK/merged.json" || {
  echo "STOP: merged.json no es un fichero regular sin enlaces tras el merge; abortar sin put"
  exit 1
}
# Hash del objeto merged FIJADO tras el merge (antes del put): el
# PASS reverifica este mismo hash sobre el fichero conservado, así
# que el objeto contrastado en el readback y en el veredicto es el
# mismo que se pondrá -- no un merged sustituido después.
merged_hash_out=$(sha256sum -- "$WORK/merged.json") || {
  echo "STOP: sha256sum del merged falló; abortar sin put"
  exit 1
}
MERGED_SHA256=${merged_hash_out%% *}
printf '%s' "$MERGED_SHA256" | grep -Eq '^[0-9a-f]{64}$' || {
  echo "STOP: hash del merged no es 64 hex; abortar sin put"
  exit 1
}
# Relectura JUSTO ANTES del put y cotejo del documento completo
# contra el snapshot inicial: cualquier deriva (Version, Id o
# statements, en completo) o relectura fallida aborta con cero
# puts. La exclusión de escritores entre esta relectura y el put
# la acredita la ventana del propietario (atestación del ticket),
# nunca el readback posterior.
assert_regular_not_link "$WORK/before-reread.json" || {
  echo "STOP: el destino reservado before-reread.json ya no es un fichero regular sin enlaces; abortar sin put"
  exit 1
}
aws s3api get-bucket-policy --bucket "$BUCKET" \
  --query Policy --output text > "$WORK/before-reread.json" || {
  echo "STOP: relectura pre-put falló; abortar sin put (deriva o exclusión no acreditable)"
  exit 1
}
assert_regular_not_link "$WORK/before-reread.json" || {
  echo "STOP: before-reread.json dejó de ser un fichero regular sin enlaces tras la relectura; abortar sin put"
  exit 1
}
[ -s "$WORK/before-reread.json" ] || {
  echo "STOP: relectura pre-put vacía; abortar sin put"
  exit 1
}
python3 infra/host-agent/host_agent_bucket_guards.py compare \
  --before "$WORK/before.json" --reread "$WORK/before-reread.json" || {
  echo "STOP: deriva entre snapshot y relectura pre-put; abortar sin put"
  exit 1
}
reread_hash_out=$(sha256sum -- "$WORK/before-reread.json") || {
  echo "STOP: sha256sum de la relectura pre-put falló; abortar sin put"
  exit 1
}
REREAD_SHA256=${reread_hash_out%% *}
printf '%s' "$REREAD_SHA256" | grep -Eq '^[0-9a-f]{64}$' || {
  echo "STOP: hash de la relectura pre-put no es 64 hex; abortar sin put"
  exit 1
}
# La relectura se coteja con fijación TRIPLE: hash capturado al
# leer el snapshot ($BEFORE_SHA256) == COPIA CONSERVADA en el
# expediente (before.json.sha256) == bytes del snapshot conservado
# recotejados == hash de la relectura. Alterar solo la copia o solo
# la variable de captura hace fallar el cotejo aunque los bytes
# sigan intactos.
read -r CONSERVED_BEFORE_SHA256 _before_rest < "$WORK/before.json.sha256" || {
  echo "STOP: no se pudo leer la copia conservada del hash del snapshot inicial; abortar sin put"
  exit 1
}
printf '%s' "$CONSERVED_BEFORE_SHA256" | grep -Eq '^[0-9a-f]{64}$' || {
  echo "STOP: la copia conservada del hash del snapshot inicial no es 64 hex; abortar sin put"
  exit 1
}
before_recheck_out=$(sha256sum -- "$WORK/before.json") || {
  echo "STOP: sha256sum de recotejo del snapshot inicial falló; abortar sin put"
  exit 1
}
BEFORE_RECHECK_SHA256=${before_recheck_out%% *}
[ "$BEFORE_SHA256" = "$CONSERVED_BEFORE_SHA256" ] || {
  echo "STOP: el hash capturado del snapshot inicial no coincide con la copia conservada de su hash; abortar sin put"
  exit 1
}
[ "$BEFORE_RECHECK_SHA256" = "$CONSERVED_BEFORE_SHA256" ] || {
  echo "STOP: la copia conservada del hash no coteja con el snapshot inicial conservado; abortar sin put"
  exit 1
}
[ "$BEFORE_RECHECK_SHA256" = "$BEFORE_SHA256" ] || {
  echo "STOP: el recotejo del snapshot inicial difiere del hash capturado; abortar sin put"
  exit 1
}
[ "$REREAD_SHA256" = "$CONSERVED_BEFORE_SHA256" ] || {
  echo "STOP: hash pre-put difiere de la copia conservada del snapshot inicial; abortar sin put"
  exit 1
}
[ "$REREAD_SHA256" = "$BEFORE_SHA256" ] || {
  echo "STOP: hash pre-put difiere del hash capturado del snapshot inicial; abortar sin put"
  exit 1
}
assert_regular_not_link "$WORK/before-reread.json.sha256" || {
  echo "STOP: el destino reservado before-reread.json.sha256 ya no es un fichero regular sin enlaces; abortar sin put"
  exit 1
}
printf '%s  %s\n' "$REREAD_SHA256" "$WORK/before-reread.json" \
  > "$WORK/before-reread.json.sha256" || {
  echo "STOP: no se pudo conservar el hash de la relectura pre-put en el expediente; abortar sin put"
  exit 1
}
echo "pre-put sin deriva: snapshot==relectura sha256=$BEFORE_SHA256"
# Recotejar que cada destino reservado (evidencia y hashes) sigue
# siendo un fichero regular escribible SIN ser un enlace: `-f`/`-w`
# a secas seguirían un symlink plantado, así que se exige además
# `test ! -L`. Si alguno dejó de serlo (p. ej. el destino del
# readback), la preparación aborta ANTES de mutar, jamás tras.
for evidence_file in before.json merged.json before-reread.json after.json \
    before.json.sha256 before-reread.json.sha256 after.json.sha256; do
  [ ! -L "$WORK/$evidence_file" ] && [ -f "$WORK/$evidence_file" ] \
    && [ -w "$WORK/$evidence_file" ] || {
    echo "STOP: destino de evidencia $evidence_file ya no es reservable (no es fichero regular escribible sin enlaces); abortar sin put"
    exit 1
  }
done
assert_regular_not_link "$WORK/merged.json" || {
  echo "STOP: el destino reservado merged.json ya no es un fichero regular sin enlaces; abortar sin put"
  exit 1
}
[ -d "$WORK" ] && [ ! -L "$WORK" ] || {
  echo "STOP: el directorio verificado del expediente ya no es un directorio regular sin enlaces; abortar sin put"
  exit 1
}
# Reconfirmar la atestación de freeze como ÚLTIMO control antes
# del put: la ventana pudo expirar o perderse entre la relectura
# y la escritura, y el fichero origen pudo sustituirse por OTRA
# atestación válida para el mismo bucket/propietario/ticket.
# Solo la atestación ÚNICA conservada al abrir la ventana
# (captura == copia conservada del hash == bytes en snapshot y
# origen, identidad y ventana aún vigentes) autoriza el put, y
# ningún control queda entre esta reconfirmación y la escritura.
check_freeze_attestation || {
  echo "STOP: reconfirmación pre-put de la atestación de freeze falló (expirada, desvinculada o sustituida por otra distinta a la conservada); abortar sin put"
  exit 1
}
aws s3api put-bucket-policy --bucket "$BUCKET" \
  --policy "file://$WORK/merged.json" || {
  # ACK ambiguo o fallo del put (el merge ya pasó): estado
  # DESCONOCIDO hasta verificar por readback. Nunca se afirma que
  # la política quedó intacta ni que el put no se aplicó: el
  # readback siguiente decide.
  PUT_STATE=unknown
  echo "DESCONOCIDO: ACK del put ambiguo o fallido; verificar por readback antes de afirmar cualquier estado"
}
assert_regular_not_link "$WORK/after.json" || {
  echo "DESCONOCIDO: el destino reservado after.json ya no es un fichero regular sin enlaces tras el put; el readback no puede acreditarse, no hay PASS"
  exit 1
}
aws s3api get-bucket-policy --bucket "$BUCKET" \
  --query Policy --output text > "$WORK/after.json" || {
  echo "DESCONOCIDO: readback get-bucket-policy falló tras el put ambiguo; estado desconocido, no afirmar política intacta"
  exit 1
}
assert_regular_not_link "$WORK/after.json" || {
  echo "DESCONOCIDO: after.json dejó de ser un fichero regular sin enlaces tras el readback; el readback no puede acreditarse, no hay PASS"
  exit 1
}
[ -s "$WORK/after.json" ] || {
  echo "DESCONOCIDO: readback vacío tras el put; estado desconocido"
  exit 1
}
# El objeto contrastado por verify debe ser el merged fijado tras
# el merge y puesto: si el fichero conservado cambió entre el put
# y la verificación, no hay acreditación posible.
merged_recheck_out=$(sha256sum -- "$WORK/merged.json") || {
  echo "DESCONOCIDO: sha256sum de recotejo del merged falló tras el put; el readback no puede acreditarse contra el objeto puesto, no hay PASS"
  exit 1
}
MERGED_RECHECK_SHA256=${merged_recheck_out%% *}
[ "$MERGED_RECHECK_SHA256" = "$MERGED_SHA256" ] || {
  echo "DESCONOCIDO: el merged conservado ya no coincide con el hash fijado tras el merge; el objeto verificado no es el puesto, no hay PASS"
  exit 1
}
python3 infra/host-agent/host_agent_bucket_guards.py verify \
  --merged "$WORK/merged.json" --readback "$WORK/after.json" || {
  echo "DESCONOCIDO/FAIL: el readback no coincide por contenido con el merged; no se afirma política intacta"
  exit 1
}
# El readback también queda conservado en el expediente (snapshot
# inicial, relectura pre-put y readback: ninguno se borra).
after_hash_out=$(sha256sum -- "$WORK/after.json") || {
  echo "DESCONOCIDO: sha256sum del readback falló; el put ya ocurrió y el readback no puede acreditarse; la evidencia queda en $WORK pero no hay PASS"
  exit 1
}
AFTER_SHA256=${after_hash_out%% *}
printf '%s' "$AFTER_SHA256" | grep -Eq '^[0-9a-f]{64}$' || {
  echo "DESCONOCIDO: hash del readback no es 64 hex; el readback no puede acreditarse, no hay PASS"
  exit 1
}
assert_regular_not_link "$WORK/after.json.sha256" || {
  echo "DESCONOCIDO: el destino reservado after.json.sha256 ya no es un fichero regular sin enlaces; el readback no puede acreditarse, no hay PASS"
  exit 1
}
printf '%s  %s\n' "$AFTER_SHA256" "$WORK/after.json" \
  > "$WORK/after.json.sha256" || {
  echo "DESCONOCIDO: no se pudo conservar el hash del readback en el expediente; el readback no puede acreditarse, no hay PASS"
  exit 1
}
assert_regular_not_link "$WORK/after.json" \
  && assert_regular_not_link "$WORK/after.json.sha256" || {
  echo "DESCONOCIDO: el readback o su hash conservado dejaron de ser ficheros regulares sin enlaces; el expediente no acredita el veredicto, no hay PASS"
  exit 1
}
[ -d "$WORK" ] && [ ! -L "$WORK" ] || {
  echo "DESCONOCIDO: el directorio verificado del expediente ya no es un directorio regular sin enlaces; el expediente no acredita el veredicto, no hay PASS"
  exit 1
}
# Reverificación en el PASS del par readback/hash CONSERVADO y del
# objeto merged puesto, leídos desde el expediente en este momento:
# hash capturado del readback == copia conservada
# (after.json.sha256) == recotejo de after.json, y recotejo de
# merged.json == hash fijado tras el merge. Si la acreditación
# posterior falla, el resultado es DESCONOCIDO sin PASS aunque el
# verify anterior coincidiera.
read -r CONSERVED_AFTER_SHA256 _after_rest < "$WORK/after.json.sha256" || {
  echo "DESCONOCIDO: no se pudo leer la copia conservada del hash del readback; no hay PASS"
  exit 1
}
printf '%s' "$CONSERVED_AFTER_SHA256" | grep -Eq '^[0-9a-f]{64}$' || {
  echo "DESCONOCIDO: la copia conservada del hash del readback no es 64 hex; no hay PASS"
  exit 1
}
after_recheck_out=$(sha256sum -- "$WORK/after.json") || {
  echo "DESCONOCIDO: sha256sum de recotejo del readback falló; no hay PASS"
  exit 1
}
AFTER_RECHECK_SHA256=${after_recheck_out%% *}
[ "$AFTER_SHA256" = "$CONSERVED_AFTER_SHA256" ] \
  && [ "$AFTER_RECHECK_SHA256" = "$CONSERVED_AFTER_SHA256" ] \
  && [ "$AFTER_RECHECK_SHA256" = "$AFTER_SHA256" ] || {
  echo "DESCONOCIDO: el par readback/hash conservado no reverifica en el PASS (captura, copia y bytes deben coincidir); no hay PASS"
  exit 1
}
merged_pass_out=$(sha256sum -- "$WORK/merged.json") || {
  echo "DESCONOCIDO: sha256sum de reverificación del merged en el PASS falló; no hay PASS"
  exit 1
}
MERGED_PASS_SHA256=${merged_pass_out%% *}
[ "$MERGED_PASS_SHA256" = "$MERGED_SHA256" ] || {
  echo "DESCONOCIDO: el merged conservado ya no coincide con el hash fijado del objeto puesto; no hay PASS"
  exit 1
}
# Veredicto contra la MISMA atestación conservada: identidad y
# vigencia se reconfirman al emitirlo. Si la ventana venció tras
# el put o la atestación dejó de constar, el resultado es
# DESCONOCIDO, sin PASS, aunque el readback coincida.
check_freeze_attestation || {
  echo "DESCONOCIDO: la atestación de freeze conservada ya no consta vigente/vinculada al emitir el veredicto; estado desconocido, no hay PASS"
  exit 1
}
if [ "$PUT_STATE" = "unknown" ]; then
  echo "PASS verificado por readback tras ACK ambiguo: Deny aplicadas; readback coincide por contenido con el merged"
else
  echo "PASS: Deny aplicadas; readback verificado por contenido"
fi
# La ventana se libera SOLO tras este veredicto del readback.
echo "ventana escritor-exclusivo liberada: owner=$DENY_WINDOW_OWNER ticket=$DENY_WINDOW_TICKET hasta=$(date -u +%FT%TZ)"
```

PASS solo si la verificación de readback sale 0: el `after` conserva
intactas todas las statements previas y contiene las seis Deny con el
contenido aprobado exacto. Si el ACK del put se perdió, el estado es
DESCONOCIDO hasta ese readback: solo un readback que coincide en
completo con el merged convierte el caso en PASS verificado por
readback; cualquier otro resultado es desconocido/FAIL y jamás se
afirma «política intacta» sin readback que lo pruebe. Sin PASS de
readback, A-0 es FAIL y no se habilita ningún perfil.

**Evidencia §1.3**: readbacks de ambos roles/policies, diffs contra la
propuesta (vacíos), readback de la bucket policy con las seis Deny,
atestación de la ventana de escritor exclusivo (propietario, ticket,
inicio/fin UTC, freeze IaC confirmado) y snapshot inicial + relectura
pre-put con sus hashes SHA-256 coincidentes, conservados junto al
readback (y sus tres ficheros `.sha256`) en `DENY_EVIDENCE_DIR` fuera
de Git — destino resuelto con `realpath` y validado fuera de todo
worktree Git antes de crear el expediente (las rutas resueltas
gobiernan todo el procedimiento), destinos de evidencia y
hashes reservados en exclusiva real sin seguir enlaces, y la
atestación única conservada (captura == copia conservada del hash
== bytes en el expediente) se comprueba
antes del primer `get`, se reconfirma como último control justo
antes del `put` y de nuevo al emitir el veredicto del readback;
el PASS reverifica además el par readback + hash conservado y el
merged fijado del objeto puesto, y si esa acreditación posterior
falla el resultado es DESCONOCIDO sin PASS.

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
al asignarla; si la sesión se perdiera, no se continúa hasta recargarlas
como hace §2.4, y eso se registra como incidencia de la ventana.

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

```bash
# Misma sesión shell que §2.1–§2.3. Si se perdió, recargar las marcas
# persistidas en el expediente antes de contar:
A12_MARKS_FILE="${A12_MARKS_FILE:-/root/bakata-a12-marks.env}"
if [ -z "${T_MASK:-}" ] || [ -z "${T_CLOSE:-}" ]; then
  set -a; . "$A12_MARKS_FILE"; set +a
fi
: "${T_MASK:?T_MASK no asignado}" "${T_CLOSE:?T_CLOSE no asignado}"

export_cloudtrail_window() {
  local out_prefix="$1" SRC TOKEN page SEEN_TOKENS NEXT_REQUEST token_rc
  for SRC in ssm.amazonaws.com ssmmessages.amazonaws.com; do
    TOKEN=""; NEXT_REQUEST=""; page=0; SEEN_TOKENS=""; : > "$out_prefix-$SRC-events.jsonl"
    while :; do
      page=$((page+1))
      # Cada página exige éxito explícito de la llamada Y validación
      # estricta antes de tocar el acumulado. `--no-paginate` fija
      # UNA página de servicio por llamada (sin autopaginación del
      # CLI, que fundiría páginas y perdería el NextToken nativo):
      # la paginación la agota este bucle llevando el NextToken
      # nativo como valor opaco dentro de la entrada JSON nativa
      # (--cli-input-json) de la página siguiente. La validación es
      # el ÚNICO validador compartido
      # `host_agent_ssm_meter.parse_cloudtrail_page` con la fuente consultada
      # (este snippet de shell solo lo invoca, sin lógica propia):
      # un único objeto JSON nativo sin claves duplicadas,
      # sin constantes NaN/Infinity, Events de objetos nativos con
      # atribución suficiente (EventId/EventTime/EventSource/
      # EventName nativos -- ReadOnly cadena, AccessKeyId/Username
      # admitidos, sin AwsRegion exterior -- mas CloudTrailEvent
      # estricto con identidad, hora interior == exterior y fuente
      # consultada cotejadas, y Resources validados cuando existen),
      # y NextToken solo ausente o cadena válida sin espacios ni
      # controles. Una página/evento inválido aborta la exportación
      # entera (return 1) antes de cualquier comparación.
      if [ -z "$NEXT_REQUEST" ]; then
        aws cloudtrail lookup-events --no-paginate --region us-east-1 \
          --lookup-attributes AttributeKey=EventSource,AttributeValue="$SRC" \
          --start-time "$T_MASK" --end-time "$T_CLOSE" \
          --max-results 50 --output json \
          > "$out_prefix-$SRC-page-$page.json" || {
          echo "FAIL: lookup-events página $page ($SRC) falló; ABORTAR acreditación"
          return 1
        }
      else
        aws cloudtrail lookup-events --no-paginate --region us-east-1 \
          --cli-input-json "file://$NEXT_REQUEST" --output json \
          > "$out_prefix-$SRC-page-$page.json" || {
          echo "FAIL: lookup-events página $page ($SRC) falló; ABORTAR acreditación"
          return 1
        }
      fi
      page_rc=0
      python3 - "$out_prefix-$SRC-page-$page.json" \
          "$out_prefix-$SRC-page-$page.next-token" \
          "$out_prefix-$SRC-page-$page.request.json" \
          "$SRC" "$T_MASK" "$T_CLOSE" \
          > "$out_prefix-$SRC-page-$page.events.tmp" <<'PY' || page_rc=$?
import json, sys
sys.path.insert(0, "infra/host-agent")
import host_agent_ssm_meter as meter
try:
    raw = open(sys.argv[1], "rb").read()
    events, token = meter.parse_cloudtrail_page(raw, source=sys.argv[4])
except Exception:
    sys.exit(1)
open(sys.argv[2], "wb").write(token.encode("utf-8") if token else b"")
if token:
    # Siguiente página como entrada JSON nativa completa (mismos
    # parámetros que la llamada original, NextToken opaco dentro).
    request = {
        "LookupAttributes": [{"AttributeKey": "EventSource",
                              "AttributeValue": sys.argv[4]}],
        "StartTime": sys.argv[5], "EndTime": sys.argv[6],
        "MaxResults": 50, "NextToken": token}
    open(sys.argv[3], "w", encoding="utf-8").write(
        json.dumps(request, sort_keys=True, separators=(",", ":")))
else:
    open(sys.argv[3], "wb").write(b"")
sys.stdout.buffer.write(
    b"".join(meter.canonical_event(row) + b"\n" for row in events))
PY
      if [ "$page_rc" -ne 0 ]; then
        echo "FAIL: página $page ($SRC) sin JSON único sin duplicadas/.Events objetos atribuibles/NextToken válido; ABORTAR acreditación"
        return 1
      fi
      cat "$out_prefix-$SRC-page-$page.events.tmp" \
        >> "$out_prefix-$SRC-events.jsonl" || {
        echo "FAIL: no se pudo acumular la página $page ($SRC); ABORTAR acreditación"
        return 1
      }
      # Lectura del token SOLO para el control de repetidos, con el
      # rc comprobado DIRECTAMENTE: un único comando en la
      # sustitución, sin centinela concatenado tras la lectura
      # (ese centinela sobreviviría a un fallo de lectura y cerraría
      # la paginación con un falso vacío). El token ya validado no
      # contiene espacios ni controles, así que la sustitución no
      # pierde bytes; el transporte a la página siguiente no usa
      # esta variable sino el fichero de entrada JSON nativo.
      token_rc=0
      TOKEN=$(python3 -c 'import sys; sys.stdout.write(open(sys.argv[1], "rb").read().decode("utf-8"))' \
        "$out_prefix-$SRC-page-$page.next-token") || token_rc=$?
      if [ "$token_rc" -ne 0 ]; then
        echo "FAIL: lectura del NextToken falló en página $page ($SRC) (rc=$token_rc); ABORTAR acreditación"
        return 1
      fi
      if [ -z "$TOKEN" ]; then
        break   # NextToken ausente (validado): paginación completa
      fi
      case " $SEEN_TOKENS " in
        *" $TOKEN "*)
          echo "FAIL: NextToken repetido en página $page ($SRC); ABORTAR acreditación"
          return 1 ;;
      esac
      SEEN_TOKENS="$SEEN_TOKENS $TOKEN"
      NEXT_REQUEST="$out_prefix-$SRC-page-$page.request.json"
      [ -s "$NEXT_REQUEST" ] || {
        echo "FAIL: entrada JSON de la página siguiente ausente en página $page ($SRC); ABORTAR acreditación"
        return 1
      }
      if [ "$page" -ge 10000 ]; then
        echo "FAIL: paginación sin agotar tras $page páginas ($SRC); ABORTAR acreditación"
        return 1
      fi
    done
    # El acumulado también debe ser JSONL válido línea a línea y
    # existir como fichero de esta fuente antes de hashear.
    [ -f "$out_prefix-$SRC-events.jsonl" ] || {
      echo "FAIL: acumulado $SRC ausente; ABORTAR acreditación"
      return 1
    }
    jq -c . "$out_prefix-$SRC-events.jsonl" > /dev/null || {
      echo "FAIL: acumulado $SRC inválido; ABORTAR acreditación"
      return 1
    }
    echo "export=$out_prefix src=$SRC pages=$page events=$(wc -l < "$out_prefix-$SRC-events.jsonl")"
  done
}

hash_events_file() {
  # Huella de UNA fuente, con éxito de lectura comprobado
  # directamente: el rc de `sha256sum` manda (sin pipeline cuyo
  # fallo se pierda; una salida no vacía con rc != 0 --p. ej. 29--
  # NO es un hash válido) y el resultado debe ser exactamente un
  # SHA-256 de 64 hex. Sin fichero, sin rc=0 o sin 64 hex no hay
  # hash y el llamador aborta.
  local out hash
  [ -f "$1" ] || return 1
  out=$(sha256sum -- "$1") || return 1
  hash=${out%% *}
  printf '%s' "$hash" | grep -Eq '^[0-9a-f]{64}$' || return 1
  printf '%s\n' "$hash"
}

sleep 300   # espera de entrega de CloudTrail tras T_CLOSE antes de exportar
PREV_HASH=""; attempt=0
while :; do
  attempt=$((attempt+1))
  export_cloudtrail_window "cloudtrail-export$attempt" || {
    echo "FAIL: exportación $attempt incompleta; A-12 ABORTADO, ningún PASS"
    exit 1
  }
  HASH_SSM=$(hash_events_file \
    "cloudtrail-export$attempt-ssm.amazonaws.com-events.jsonl") || {
    echo "FAIL: sin hash legible de ssm.amazonaws.com; ABORTAR acreditación"
    exit 1
  }
  HASH_SSMMESSAGES=$(hash_events_file \
    "cloudtrail-export$attempt-ssmmessages.amazonaws.com-events.jsonl") || {
    echo "FAIL: sin hash legible de ssmmessages.amazonaws.com; ABORTAR acreditación"
    exit 1
  }
  [ -n "$HASH_SSM" ] && [ -n "$HASH_SSMMESSAGES" ] || {
    echo "FAIL: hash vacío por fuente; ABORTAR acreditación"
    exit 1
  }
  # Comparación por fuente: ambas huellas deben coincidir con las
  # de la exportación previa para declararlas idénticas.
  CUR_HASH="ssm.amazonaws.com=$HASH_SSM ssmmessages.amazonaws.com=$HASH_SSMMESSAGES"
  echo "cloudtrail-export$attempt sha256 por fuente: $CUR_HASH"
  if [ -n "$PREV_HASH" ] && [ "$CUR_HASH" = "$PREV_HASH" ]; then
    echo "OK: dos exportaciones consecutivas completas e idénticas por fuente"
    break
  fi
  if [ "$attempt" -ge 5 ]; then
    echo "FAIL: exportaciones no estabilizadas; A-12 ABORTADO, ningún PASS"
    exit 1
  fi
  PREV_HASH="$CUR_HASH"
  sleep 300   # espera de entrega antes de repetir la exportación
done
# Vista nativa LookupEvents (sin alias): identidad en CloudTrailEvent.
jq -r '[.EventTime, .EventSource, .EventName, .EventId,
  ((.CloudTrailEvent | fromjson | .userIdentity.arn // .userIdentity.principalId // "-")),
  (.Resources[]?.ResourceName // "-")] | @tsv' \
  cloudtrail-export$attempt-*-events.jsonl
```

PASS exige **0 eventos** con el `mi-*` del sandbox o con las identidades del
agente en `[T_MASK, T_CLOSE]`, y solo se declara tras paginar
`lookup-events --no-paginate` hasta agotar `NextToken` en ambas
fuentes y obtener dos exportaciones consecutivas idénticas tras la
espera de entrega (si la exportación no estabiliza, A12-6 no es
PASS). Una sola página fallida o con JSON inválido **aborta la
acreditación entera antes de comparar** (salida no-cero del
procedimiento): cada página debe ser un único objeto JSON nativo
sin claves duplicadas en ningún nivel ni constantes
NaN/Infinity, con `Events` de objetos nativos atribuibles
(el modelo exacto: `EventId`/`EventTime`/`EventSource`/`EventName`,
`ReadOnly` como **cadena**, `AccessKeyId`/`Username` admitidos y
ningún `AwsRegion` exterior inventado, más `CloudTrailEvent`
estricto con identidad, hora interior == exterior, fuente
consultada cotejada y recursos validados cuando existen),
`NextToken` solo ausente o cadena válida sin control no repetida,
transportado como valor opaco en la entrada JSON nativa
(`--cli-input-json`) de la página siguiente — con la lectura del
token para el control de repetidos comprobada por su `rc`
directo, sin centinelas que enmascaren un fallo de lectura como
fin de paginación — y la identidad entre exportaciones se comprueba **por
fuente sobre los bytes canónicos** ya agotadas ambas paginaciones
en dos exportaciones (`ssm.amazonaws.com` y
`ssmmessages.amazonaws.com` por separado) con hashes de 64 hex
cuyo `sha256sum` salió con rc=0 comprobado directamente (una
salida con rc=29 no se acepta aunque no venga vacía) — la misma
lógica, con el mismo validador compartido
`host_agent_ssm_meter.parse_cloudtrail_page`, está implementada
offline en `collect_cloudtrail_events` / `exports_identical` con
dobles de página. A-12 jamás puede dar PASS
con una exportación fallida o parcial, porque comparar
exportaciones incompletas fabricaría un cero falso. Solo se
comparan exportaciones completas y estables. Los negativos
SSM de A-5 se hacen fuera de esta ventana (§2 intro), nunca dentro.
Los eventos sobre `mi-*`
pre-clasificados ajenos en §2.1 se listan aparte con su justificación;
cualquier evento del sandbox, aunque sea de mantenimiento del agente SSM,
es FAIL porque el agente SSM debía estar parado. Factores a no confundir:
la propia consulta
`lookup-events` es `cloudtrail.amazonaws.com`, no cuenta; el meter offline
(`host_agent_ssm_meter.py`) sobre exportaciones de 7/30 días es el gate
longitudinal post-instalación (baseline ~8006 `SendCommand`/30 d), **no** el
PASS de A-12 — en A-12 manda el conteo de ventana.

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
