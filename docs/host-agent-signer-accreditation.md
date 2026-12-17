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
`get` —si ya existe, se aborta sin reutilizarlo—). El destino y la
atestación se resuelven y anclan **dentro de un único proceso
Python** que recibe las rutas por `argv` (bytes exactos: sin
`$(realpath …)`, que recortaría saltos de línea finales de una ruta
y la transportaría mal, y sin transmisión por líneas). **No hay
normalización léxica en ninguna parte** (ni `normpath` en el
anclaje ni en las relecturas del origen): los componentes `..`,
`.` y vacíos (dobles barras, barra final) se **rechazan**, de modo
que hay una única interpretación de cada ruta —la ruta exacta
paseada componente a componente por descriptores es, byte a byte,
la misma que abre después el puente `fd 3` del shell y la misma
que releen las reconfirmaciones—, y ningún componente eliminado
por una normalización puede escapar al paseo `O_NOFOLLOW`. Ese
proceso ancla y valida **ambas** rutas **antes de crear el
expediente**: los **padres** de ambas se anclan componente a
componente por descriptor (`O_DIRECTORY|O_NOFOLLOW` relativo al
descriptor anterior: un padre sustituido por un enlace aborta en
esa misma apertura), cada ancestro anclado se comprueba **en su
descriptor** (`fstat`: directorio, propietario uid efectivo o
root, no escribible por grupo/otros salvo directorios con sticky
bit tipo `/tmp` —custodia local verificable del padre de
creación—) y ninguno puede ser un worktree/directorio Git
(cualquier ancestro con `.git` aborta sin crear nada ni llamar a
AWS; la ruta absoluta sola no basta). El origen de la atestación
se abre entonces anclado con `O_NOFOLLOW` —su primer dato de
identidad es el `fstat` del descriptor abierto, cotejado contra
la entrada del padre leída con `getdents` (`scandir` sobre un dup
del descriptor anclado, sin seguir enlaces)— y su **contenido**
se valida en ese mismo proceso (claves exactas,
bucket/propietario/ticket vinculados, freeze confirmado y ventana
vigente): si el origen no valida, el expediente **no se crea**.
Solo con ambas rutas validadas el proceso crea el expediente con
`mkdirat` relativo al padre **anclado** y, **inmediatamente
después**, lo abre con `O_DIRECTORY|O_NOFOLLOW` relativo a ese
mismo padre: la identidad acreditada es la del **directorio
abierto** (`fstat` de ese descriptor como primer dato —nunca un
`stat` por nombre como primer dato—, cotejada después contra la
entrada del padre leída vía `getdents` sin seguir enlaces), junto
al propietario esperado (uid efectivo), el modo `0700` y el
vacío. Por stdout vuelven solo números (identidades); el puente
`fd 3` del shell abre la ruta exacta ya validada y su `fstat(3)`
debe reproducir exactamente la identidad capturada del directorio
creado antes de cualquier uso —una sustitución del expediente
entre el anclaje y esa apertura coteja distinta y aborta con cero
puts y ninguna escritura (aún no se ha escrito nada por fd 3); un
enlace simbólico al **mismo** directorio acreditado reproduce la
misma identidad y el descriptor sigue apuntando al objeto
acreditado—. La identidad capturada del origen se recoteja en
cada reconfirmación: una sustitución del origen —o de sus
padres— entre comprobaciones aborta en esa apertura.
**Ventanas residuales documentadas**: entre el `mkdirat` y la
apertura inmediata solo puede interponer un escritor del padre
anclado, cuya custodia (propietario/modo comprobados en el
descriptor) excluye a terceros —un escritor del **mismo uid**
con escritura sobre ese padre podría sustituir la entrada en esa
ventana, y lo acreditado sería en tal caso el directorio abierto
y cotejado contra `getdents`, vacío, `0700` y del uid esperado,
nunca un destino ajeno seguido por nombre—; entre la salida del
proceso de anclaje y la apertura del puente, la sustitución por
nombre se detecta en el `fstat(3)` de recepción contra la
identidad capturada, sin escritura alguna. Anclado así el expediente a un
**descriptor de directorio** (`exec 3<...`, fd 3):
todas las operaciones de evidencia son nombres relativos a ese
descriptor (`dir_fd=3`) con `O_NOFOLLOW` en la misma apertura que
comprueba —nunca un `test` por nombre separado de una apertura
posterior por nombre— y cada destino reservado registra su
identidad (device+inode del `fstat` de la reserva), que toda
apertura posterior reproduce antes de leer o escribir. Snapshot
inicial + su hash, relectura pre-put + su hash, merged y readback
quedan en ese directorio al terminar — ningún `trap` los borra; los
destinos de evidencia (inicial, merged, relectura y readback) **y
sus ficheros de hash** se reservan en exclusiva real por descriptor
antes del primer `get` (`O_CREAT|O_EXCL|O_NOFOLLOW` relativo a
fd 3) y se recotejan por identidad justo antes del `put`: una
sustitución entre la reserva y cualquier apertura aborta en esa
apertura (enlace: `O_NOFOLLOW`; otro fichero: identidad distinta)
**sin escribir en el destino ajeno**. Cada reconfirmación exige la
coincidencia **triple** —hash capturado al abrir la ventana ==
**copia conservada del hash en el expediente** == bytes
verificados— junto con la identidad y la vigencia (misma fijación
triple para el snapshot inicial). El merged validado se **fija en
memoria antes del último control**: hay una única definición de sus
bytes —los bytes exactos del fichero `merged.json`, incluido el
único salto de línea final que `merge-stdout` emite—; se leen una
vez por descriptor, se coteja su hash (sobre esos bytes íntegros)
contra el fijado tras el merge y la captura en shell usa centinela
(`X` tras la salida de la captura, retirado después) para que la
sustitución de comandos no recorte ese salto final: ESOS bytes
exactos (variable capturada, jamás una reapertura `file://`) son
los que recibe el `put`, byte a byte —lo cotejado es lo puesto—;
ese cotejo de la atestación de freeze es el **último control antes
del `put`**. (El cotejo semántico merged↔readback del veredicto es
un control separado, sobre sus propias lecturas.) Al emitir el veredicto, merged
y readback se leen de nuevo por descriptor con identidad cotejada
y la comparación semántica y el cotejo de hash operan sobre esas
mismas lecturas: cualquier fallo tras el `put` —o una sustitución
de merged/readback detectada allí— es DESCONOCIDO sin PASS. La acreditación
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
case "$DENY_FREEZE_ATTESTATION_FILE" in
  /*) ;;
  *) echo "STOP: DENY_FREEZE_ATTESTATION_FILE debe ser una ruta absoluta fuera de Git"; exit 1 ;;
esac
# ANCLAJE INICIAL (abajo, un único proceso Python): ambas rutas se
# resuelven dentro de ese proceso desde los argv --bytes exactos,
# sin $(realpath ...) que recorte saltos de línea finales ni
# transporte por líneas y SIN normalización léxica alguna
# (componentes "..", "." o vacíos rechazados: la ruta paseada por
# descriptor es la única interpretación, la misma que abre el
# puente fd 3)--, se anclan y validan AMBAS (padres por descriptor
# con custodia comprobada en el descriptor fuera de todo
# worktree/Git; origen de la atestación abierto O_NOFOLLOW y con
# contenido validado) ANTES de crear el expediente --si el origen
# no valida, el expediente NO se crea--. Solo entonces el
# expediente se crea (mkdirat) y se abre INMEDIATAMENTE
# (O_DIRECTORY|O_NOFOLLOW) RELATIVO AL PADRE ANCLADO en ese mismo
# proceso, acreditando identidad del DIRECTORIO ABIERTO (fstat
# como primer dato, cotejado contra la entrada del padre leída
# vía getdents sin seguir enlaces), propietario esperado y modo
# 0700. La identidad capturada del origen se recoteja en cada
# reconfirmación. Solo números (identidades) vuelven por stdout;
# ninguna ruta viaja por líneas.
anchor_rc=0
anchor_out=$(python3 - "$DENY_EVIDENCE_DIR" \
    "$DENY_FREEZE_ATTESTATION_FILE" "$BUCKET" \
    "$DENY_WINDOW_OWNER" "$DENY_WINDOW_TICKET" <<'PY'
import datetime as dt, json, os, stat, sys

expected_uid = os.geteuid()

_FLAGS = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
          | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))

def _no_git(fd):
    # Un ancestro ANCLADO con entrada `.git` (de cualquier tipo)
    # es un worktree/directorio Git: abortar antes de crear nada.
    try:
        os.stat(".git", dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    except OSError:
        sys.exit(1)
    sys.exit(1)

def _custody(fd):
    # Custodia local verificable del ancestro ANCLADO, comprobada
    # EN SU DESCRIPTOR (fstat, nunca por nombre): directorio,
    # propietario uid efectivo o root, y no escribible por
    # grupo/otros salvo sticky (p. ej. /tmp, donde el sticky
    # impide a terceros renombrar/borrar entradas ajenas).
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode):
        sys.exit(1)
    if info.st_uid not in (0, expected_uid):
        sys.exit(1)
    if stat.S_IMODE(info.st_mode) & 0o022 \
            and not (info.st_mode & stat.S_ISVTX):
        sys.exit(1)
    return info

def _no_duplicates(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError("duplicate-json-key")
        row[key] = value
    return row

def _anchored_parent(path):
    """Padre anclado por descriptor + basename, desde `/`.

    Cada componente se abre RELATIVO AL descriptor anterior con
    O_DIRECTORY|O_NOFOLLOW (un padre sustituido por un enlace
    aborta aquí por ELOOP, sin seguirlo), cada ancestro anclado
    se valida fuera de Git y bajo custodia en su descriptor, y NO
    hay normalización léxica: la ruta llega por argv con sus
    bytes exactos y todo componente "..", "." o vacío se rechaza,
    así que la ruta paseada es la única interpretación (la misma
    que abre el puente fd 3); no se resuelve nada en el shell."""
    if not os.path.isabs(path):
        sys.exit(1)
    parts = path.split("/")[1:]
    if not parts or any(part in ("", ".", "..") for part in parts):
        sys.exit(1)
    current = os.open("/", _FLAGS)
    try:
        _no_git(current)
        _custody(current)
        for part in parts[:-1]:
            nxt = os.open(part, _FLAGS, dir_fd=current)
            os.close(current)
            current = nxt
            _no_git(current)
            _custody(current)
        return current, parts[-1]
    except SystemExit:
        raise
    except OSError:
        sys.exit(1)

def _entry_inode(parent_fd, base, directory=True):
    # Entrada del padre leída vía getdents (scandir sobre un DUP
    # del descriptor anclado, que scandir no cierre el original):
    # debe ser el tipo esperado real (no enlace) y su inode el
    # dado: directorio para el expediente, fichero regular para
    # el origen de la atestación.
    scan_fd = os.dup(parent_fd)
    it = os.scandir(scan_fd)
    try:
        for entry in it:
            if entry.name == base:
                if entry.is_symlink() \
                        or (directory
                            and not entry.is_dir(follow_symlinks=False)) \
                        or (not directory
                            and not entry.is_file(follow_symlinks=False)):
                    sys.exit(1)
                return entry.inode()
        sys.exit(1)
    finally:
        it.close()

try:
    # PRIMERO ambas rutas, ANTES de crear el expediente: el origen
    # de la atestación se ancla (padres por descriptor bajo
    # custodia y fuera de Git), se abre O_NOFOLLOW --primer dato
    # de identidad: fstat del descriptor abierto, cotejado contra
    # la entrada del padre vía getdents-- y su CONTENIDO se valida
    # (claves exactas, bucket/propietario/ticket, freeze, ventana
    # vigente) capturando su identidad (device+inode) para
    # recotejarla en cada reconfirmación. Si el origen no valida,
    # el expediente NO se crea.
    att_parent, att_base = _anchored_parent(sys.argv[2])
    try:
        att_fd = os.open(att_base,
                         os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                         | getattr(os, "O_CLOEXEC", 0),
                         dir_fd=att_parent)
        try:
            att_info = os.fstat(att_fd)
            if not stat.S_ISREG(att_info.st_mode):
                sys.exit(1)
            if _entry_inode(att_parent, att_base, directory=False) \
                    != att_info.st_ino \
                    or att_info.st_dev != _custody(att_parent).st_dev:
                sys.exit(1)
            attestation = (att_info.st_dev, att_info.st_ino)
            raw = b""
            while True:
                chunk = os.read(att_fd, 65536)
                if not chunk:
                    break
                raw += chunk
        finally:
            os.close(att_fd)
    finally:
        os.close(att_parent)
    if not raw:
        sys.exit(1)
    att_doc = json.loads(raw.decode("utf-8"),
                         object_pairs_hook=_no_duplicates)
    if type(att_doc) is not dict or set(att_doc) != {
            "bucket", "owner", "ticket", "freeze_iac_confirmed",
            "window_start_utc", "window_end_utc"}:
        sys.exit(1)
    if (att_doc["bucket"] != sys.argv[3]
            or att_doc["owner"] != sys.argv[4]
            or att_doc["ticket"] != sys.argv[5]
            or att_doc["freeze_iac_confirmed"] is not True):
        sys.exit(1)
    att_start = dt.datetime.fromisoformat(
        str(att_doc["window_start_utc"]).replace("Z", "+00:00"))
    att_end = dt.datetime.fromisoformat(
        str(att_doc["window_end_utc"]).replace("Z", "+00:00"))
    att_now = dt.datetime.now(dt.timezone.utc)
    if att_start.tzinfo is None or att_end.tzinfo is None \
            or not att_start <= att_now <= att_end:
        sys.exit(1)
    # Expediente: padre anclado (custodia re-verificada en su
    # descriptor justo antes de crear), mkdirat RELATIVO AL PADRE
    # ANCLADO (sin -p: si ya existe --o el padre es un enlace--
    # aborta) y apertura O_DIRECTORY|O_NOFOLLOW del RECIÉN CREADO
    # INMEDIATAMENTE después y relativa al mismo padre anclado,
    # en este único proceso. La identidad acreditada es la del
    # DIRECTORIO ABIERTO: fstat de ese descriptor como PRIMER dato
    # (nunca un stat por nombre antes), cotejado después contra
    # la entrada del padre leída vía getdents sin seguir enlaces,
    # junto al propietario esperado, el modo 0700 y el vacío.
    parent_fd, base = _anchored_parent(sys.argv[1])
    try:
        _custody(parent_fd)
        os.mkdir(base, 0o700, dir_fd=parent_fd)
        created_fd = os.open(base, _FLAGS, dir_fd=parent_fd)
        try:
            info = os.fstat(created_fd)
            if (not stat.S_ISDIR(info.st_mode)
                    or info.st_uid != expected_uid
                    or stat.S_IMODE(info.st_mode) != 0o700
                    or os.listdir(created_fd)):
                sys.exit(1)
            if _entry_inode(parent_fd, base) != info.st_ino \
                    or info.st_dev != os.fstat(parent_fd).st_dev:
                sys.exit(1)
            created = (info.st_dev, info.st_ino, info.st_uid)
        finally:
            os.close(created_fd)
    finally:
        os.close(parent_fd)
    # Solo NÚMEROS por stdout (identidades), jamás rutas por líneas.
    print("%d %d %d %d %d" % (created[0], created[1], created[2],
                              attestation[0], attestation[1]))
except SystemExit:
    raise
except Exception:
    sys.exit(1)
PY
) || anchor_rc=$?
[ "$anchor_rc" -eq 0 ] || {
  echo "STOP: el anclaje inicial (ambas rutas ancladas y validadas ANTES de crear: padres por descriptor bajo custodia fuera de todo worktree/Git sin componentes .., origen de la atestación O_NOFOLLOW con contenido validado, mkdirat+apertura inmediata del expediente acreditando la identidad del directorio abierto) falló: ruta dentro de un worktree/directorio Git, componente .. rechazado, padre sustituido por enlace o sin custodia, origen de la atestación inválido, expediente ya existente o identidad/modo/propietario discordantes; abortar sin crear el expediente acreditado (si el origen no validó, ni siquiera se creó), cero puts"
  exit 1
}
IFS=' ' read -r DENY_CREATED_DEV DENY_CREATED_INO DENY_CREATED_UID \
  DENY_ATTEST_DEV DENY_ATTEST_INO <<<"$anchor_out" || {
  echo "STOP: la identidad capturada del expediente creado no llegó completa (5 números); abortar sin put"
  exit 1
}
for _anchor_num in "$DENY_CREATED_DEV" "$DENY_CREATED_INO" \
    "$DENY_CREATED_UID" "$DENY_ATTEST_DEV" "$DENY_ATTEST_INO"; do
  case "$_anchor_num" in
    ''|*[!0-9]*) echo "STOP: identidad capturada no numérica; abortar sin put"; exit 1 ;;
  esac
done
# El expediente ya quedó CREADO y acreditado por el proceso de
# anclaje (mkdirat relativo al padre anclado, identidad/propietario/
# modo 0700 del recién creado capturados allí). Nunca se reutiliza
# uno previo (mkdirat sin -p aborta si existe). Los snapshots quedan
# en ese directorio al terminar (sin trap de borrado).
WORK="$DENY_EVIDENCE_DIR"
# CUSTODIA POR DESCRIPTOR: el puente fd 3 del shell abre la RUTA
# EXACTA ya paseada por el anclaje (sin normalización ni
# componentes "..": una única interpretación) y su fstat(3) debe
# reproducir EXACTAMENTE la identidad capturada del DIRECTORIO
# ABIERTO tras el mkdirat (device+inode, propietario esperado,
# modo 0700, vacío) ANTES de cualquier uso -- el fstat de
# recepción contra la identidad capturada es el cotejo del puente,
# sin ningún stat por nombre que acredite contra la entrada
# actual: si el expediente fue sustituido por otro directorio
# entre el anclaje y esta apertura, la identidad coteja distinta
# y se aborta con cero puts y ninguna escritura (nada se ha
# escrito aún por fd 3; un enlace al mismo directorio acreditado
# reproduce la misma identidad).
# A partir de aquí todo el procedimiento opera sobre nombres
# RELATIVOS a ese descriptor (dir_fd=3 en los helpers python) --
# nunca reabre el expediente por nombre --, así que sustituir la
# ruta o cualquier entrada por nombre tras el anclaje no redirige
# las operaciones: un enlace en una entrada aborta por O_NOFOLLOW y
# un fichero regular sustituido aborta por identidad (device+inode
# cotejados contra el fstat de la reserva). No hay ningún `test`
# separado de la apertura: es la MISMA llamada a os.open con
# O_NOFOLLOW la que comprueba y abre.
exec 3<"$DENY_EVIDENCE_DIR" || {
  echo "STOP: no se pudo anclar el expediente a un descriptor de directorio (fd 3); abortar sin put"
  exit 1
}
anchor_rc=0
python3 - "$DENY_CREATED_DEV" "$DENY_CREATED_INO" \
  "$DENY_CREATED_UID" <<'PY' || anchor_rc=$?
import os, stat, sys

dev, ino, uid = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
fd_stat = os.fstat(3)
if not stat.S_ISDIR(fd_stat.st_mode):
    sys.exit(1)
if (fd_stat.st_dev, fd_stat.st_ino) != (dev, ino):
    sys.exit(1)
if fd_stat.st_uid != uid:
    sys.exit(1)
if stat.S_IMODE(fd_stat.st_mode) != 0o700:
    sys.exit(1)
if os.listdir(3):
    sys.exit(1)
PY
[ "$anchor_rc" -eq 0 ] || {
  echo "STOP: el descriptor del expediente (fd 3) no reproduce la identidad capturada del directorio recién creado por mkdirat (device+inode/propietario/modo/vacío): sustitución entre la creación y la apertura; abortar sin put"
  exit 1
}
# Reserva exclusiva POR DESCRIPTOR: cada destino nace con
# O_CREAT|O_EXCL|O_NOFOLLOW relativo a fd 3 (un destino preexistente
# o un enlace --incluso dangling-- aborta, jamás se sigue ni se
# trunca), se coteja que el fstat del descriptor abierto sea un
# fichero regular y se REGISTRA su identidad (device+inode) en
# DENY_FD_DEV/DENY_FD_INO. Toda escritura posterior abre por fd 3
# con O_NOFOLLOW (sin O_CREAT ni O_TRUNC: el destino reservado ya
# existe y está vacío) y aborta si el fstat no reproduce EXACTAMENTE
# la identidad reservada; toda lectura hace lo mismo. Una
# sustitución entre cualquier comprobación y la apertura siguiente
# se detecta en esa misma apertura (ELOOP si es enlace, identidad
# distinta si es otro fichero) y aborta SIN escribir en el destino
# ajeno: los helpers escriben/leen siempre sobre el descriptor ya
# abierto y cotejado, nunca sobre una reapertura por nombre.
declare -A DENY_FD_DEV=() DENY_FD_INO=()
reserve_exclusive_file() {
  local name=$1 out dev ino
  out=$(python3 - "$name" <<'PY'
import os, stat, sys

name = sys.argv[1]
if not stat.S_ISDIR(os.fstat(3).st_mode):
    sys.exit(1)
fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL
             | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_CLOEXEC", 0), 0o600, dir_fd=3)
try:
    info = os.fstat(fd)
    entry = os.stat(name, dir_fd=3, follow_symlinks=False)
    if (not stat.S_ISREG(info.st_mode)
            or (entry.st_dev, entry.st_ino) != (info.st_dev, info.st_ino)
            or not stat.S_ISREG(entry.st_mode)):
        sys.exit(1)
    print("%d %d" % (info.st_dev, info.st_ino))
finally:
    os.close(fd)
PY
) || return 1
  dev=${out%% *}
  ino=${out#* }
  case "$dev" in ''|*[!0-9]*) return 1 ;; esac
  case "$ino" in ''|*[!0-9]*|*' '*) return 1 ;; esac
  [ "$dev" != "$out" ] || return 1
  DENY_FD_DEV[$name]=$dev
  DENY_FD_INO[$name]=$ino
}
verify_reserved_file() {
  python3 - "$1" "${DENY_FD_DEV[$1]}" "${DENY_FD_INO[$1]}" <<'PY'
import os, stat, sys

name, dev, ino = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
if not stat.S_ISDIR(os.fstat(3).st_mode):
    sys.exit(1)
fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_CLOEXEC", 0), dir_fd=3)
try:
    info = os.fstat(fd)
    entry = os.stat(name, dir_fd=3, follow_symlinks=False)
    if (not stat.S_ISREG(info.st_mode)
            or (info.st_dev, info.st_ino) != (dev, ino)
            or (entry.st_dev, entry.st_ino) != (dev, ino)
            or not stat.S_ISREG(entry.st_mode)):
        sys.exit(1)
finally:
    os.close(fd)
PY
}
assert_regular_not_link() {
  verify_reserved_file "$1"
}
write_preserved_file() {
  python3 - "$1" "${DENY_FD_DEV[$1]}" "${DENY_FD_INO[$1]}" "$2" <<'PY'
import os, stat, sys

name, dev, ino = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
data = sys.argv[4].encode("utf-8")
if not data.endswith(b"\n"):
    data += b"\n"
if not stat.S_ISDIR(os.fstat(3).st_mode):
    sys.exit(1)
# Sin O_CREAT ni O_TRUNC: debe ser el destino reservado, vacío.
fd = os.open(name, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_CLOEXEC", 0), dir_fd=3)
try:
    info = os.fstat(fd)
    entry = os.stat(name, dir_fd=3, follow_symlinks=False)
    if (not stat.S_ISREG(info.st_mode) or info.st_size != 0
            or (info.st_dev, info.st_ino) != (dev, ino)
            or (entry.st_dev, entry.st_ino) != (dev, ino)):
        sys.exit(1)
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]
    os.fsync(fd)
finally:
    os.close(fd)
PY
}
preserved_sha256() {
  python3 - "$1" "${DENY_FD_DEV[$1]}" "${DENY_FD_INO[$1]}" <<'PY'
import hashlib, os, stat, sys

name, dev, ino = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
if not stat.S_ISDIR(os.fstat(3).st_mode):
    sys.exit(1)
fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_CLOEXEC", 0), dir_fd=3)
try:
    info = os.fstat(fd)
    entry = os.stat(name, dir_fd=3, follow_symlinks=False)
    if (not stat.S_ISREG(info.st_mode)
            or (info.st_dev, info.st_ino) != (dev, ino)
            or (entry.st_dev, entry.st_ino) != (dev, ino)):
        sys.exit(1)
    data = b""
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        data += chunk
    print(hashlib.sha256(data).hexdigest())
finally:
    os.close(fd)
PY
}
preserved_first_token() {
  python3 - "$1" "${DENY_FD_DEV[$1]}" "${DENY_FD_INO[$1]}" <<'PY'
import os, stat, sys

name, dev, ino = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
if not stat.S_ISDIR(os.fstat(3).st_mode):
    sys.exit(1)
fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_CLOEXEC", 0), dir_fd=3)
try:
    info = os.fstat(fd)
    entry = os.stat(name, dir_fd=3, follow_symlinks=False)
    if (not stat.S_ISREG(info.st_mode)
            or (info.st_dev, info.st_ino) != (dev, ino)
            or (entry.st_dev, entry.st_ino) != (dev, ino)):
        sys.exit(1)
    data = b""
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        data += chunk
    tokens = data.decode("utf-8").split()
    if not tokens:
        sys.exit(1)
    print(tokens[0])
finally:
    os.close(fd)
PY
}
fetch_evidence() {
  python3 - "$1" "${DENY_FD_DEV[$1]}" "${DENY_FD_INO[$1]}" "$BUCKET" <<'PY'
import os, stat, subprocess, sys

name, dev, ino, bucket = (sys.argv[1], int(sys.argv[2]),
                          int(sys.argv[3]), sys.argv[4])
if not stat.S_ISDIR(os.fstat(3).st_mode):
    sys.exit(1)
# Apertura cotejada POR EL DESCRIPTOR (O_NOFOLLOW + identidad
# reservada, destino vacío): el aws hijo escribe sobre ESTE fd ya
# abierto, jamás sobre una reapertura por nombre; una sustitución
# entre la reserva y esta apertura aborta antes de invocar aws y
# sin escribir en el destino ajeno.
fd = os.open(name, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_CLOEXEC", 0), dir_fd=3)
try:
    info = os.fstat(fd)
    entry = os.stat(name, dir_fd=3, follow_symlinks=False)
    if (not stat.S_ISREG(info.st_mode) or info.st_size != 0
            or (info.st_dev, info.st_ino) != (dev, ino)
            or (entry.st_dev, entry.st_ino) != (dev, ino)):
        sys.exit(1)
    rc = subprocess.run(
        ["aws", "s3api", "get-bucket-policy", "--bucket", bucket,
         "--query", "Policy", "--output", "text"],
        stdout=fd).returncode
    os.fsync(fd)
    sys.exit(rc)
finally:
    os.close(fd)
PY
}
# Capturar UNA atestación (bytes+hash en el expediente) y cotejarla
# ANTES del primer get: identidad y vigencia de la ÚNICA atestación
# conservada, nunca una lectura fresca del fichero origen. La copia
# conservada nace RESERVADA en exclusiva por descriptor y se
# escribe por ese descriptor (nunca link abierto por nombre).
reserve_exclusive_file "freeze-attestation.json" || {
  echo "STOP: no se pudo reservar en exclusiva por descriptor la copia conservada de la atestación de freeze; abortar antes del primer get, cero puts"
  exit 1
}
reserve_exclusive_file "freeze-attestation.json.sha256" || {
  echo "STOP: no se pudo reservar en exclusiva por descriptor el hash conservado de la atestación de freeze; abortar antes del primer get, cero puts"
  exit 1
}
capture_freeze_attestation() {
  python3 - "$DENY_FREEZE_ATTESTATION_FILE" "freeze-attestation.json" \
      "${DENY_FD_DEV[freeze-attestation.json]}" \
      "${DENY_FD_INO[freeze-attestation.json]}" "$BUCKET" \
      "$DENY_WINDOW_OWNER" "$DENY_WINDOW_TICKET" \
      "$DENY_ATTEST_DEV" "$DENY_ATTEST_INO" <<'PY' || return 1
import datetime as dt, hashlib, json, os, stat, sys

def _no_duplicates(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError("duplicate-json-key")
        row[key] = value
    return row

def _read_origin(path, dev, ino):
    # Origen ANCLADO: padres por descriptor (O_DIRECTORY|
    # O_NOFOLLOW relativos al anterior) y apertura O_NOFOLLOW del
    # fichero recotejando la identidad capturada en el anclaje
    # inicial. Una sustitución del origen o de un padre aborta.
    # Sin normalización léxica: la ruta exacta del anclaje es la
    # única interpretación; ".."/"."/componentes vacíos abortan.
    if not os.path.isabs(path):
        sys.exit(1)
    parts = path.split("/")[1:]
    if not parts or any(part in ("", ".", "..") for part in parts):
        sys.exit(1)
    flags = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
             | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_CLOEXEC", 0))
    current = os.open("/", flags)
    try:
        for part in parts[:-1]:
            nxt = os.open(part, flags, dir_fd=current)
            os.close(current)
            current = nxt
        fd = os.open(parts[-1],
                     os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_CLOEXEC", 0), dir_fd=current)
        try:
            info = os.fstat(fd)
            entry = os.stat(parts[-1], dir_fd=current,
                            follow_symlinks=False)
            if (not stat.S_ISREG(info.st_mode)
                    or (info.st_dev, info.st_ino) != (dev, ino)
                    or (entry.st_dev, entry.st_ino) != (dev, ino)):
                sys.exit(1)
            data = b""
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                data += chunk
            return data
        finally:
            os.close(fd)
    finally:
        os.close(current)

try:
    if not stat.S_ISDIR(os.fstat(3).st_mode):
        sys.exit(1)
    raw = _read_origin(sys.argv[1], int(sys.argv[8]), int(sys.argv[9]))
    if not raw:
        sys.exit(1)
    doc = json.loads(raw.decode("utf-8"),
                     object_pairs_hook=_no_duplicates)
    if type(doc) is not dict or set(doc) != {
            "bucket", "owner", "ticket", "freeze_iac_confirmed",
            "window_start_utc", "window_end_utc"}:
        sys.exit(1)
    if (doc["bucket"] != sys.argv[5] or doc["owner"] != sys.argv[6]
            or doc["ticket"] != sys.argv[7]
            or doc["freeze_iac_confirmed"] is not True):
        sys.exit(1)
    start = dt.datetime.fromisoformat(
        str(doc["window_start_utc"]).replace("Z", "+00:00"))
    end = dt.datetime.fromisoformat(
        str(doc["window_end_utc"]).replace("Z", "+00:00"))
    now = dt.datetime.now(dt.timezone.utc)
    if start.tzinfo is None or end.tzinfo is None or not start <= now <= end:
        sys.exit(1)
    # Escritura por el descriptor reservado: identidad cotejada,
    # destino vacío, sin seguir enlaces.
    name, dev, ino = sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
    fd = os.open(name, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_CLOEXEC", 0), dir_fd=3)
    try:
        info = os.fstat(fd)
        entry = os.stat(name, dir_fd=3, follow_symlinks=False)
        if (not stat.S_ISREG(info.st_mode) or info.st_size != 0
                or (info.st_dev, info.st_ino) != (dev, ino)
                or (entry.st_dev, entry.st_ino) != (dev, ino)):
            sys.exit(1)
        view = memoryview(raw)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    finally:
        os.close(fd)
    sys.stdout.write(hashlib.sha256(raw).hexdigest())
except SystemExit:
    raise
except Exception:
    sys.exit(1)
PY
}
check_freeze_attestation() {
  # Fijación TRIPLE e independiente de la captura: el hash capturado
  # al abrir la ventana ($DENY_FREEZE_ATTESTATION_SHA256, último
  # argv), la COPIA CONSERVADA en el expediente
  # (freeze-attestation.json.sha256, leída por descriptor) y los
  # bytes verificados (snapshot conservado por descriptor y fichero
  # origen) deben coincidir los tres. Alterar solo la copia
  # conservada o solo la variable de captura hace fallar la
  # reconfirmación aunque los bytes sigan intactos, y sustituir el
  # origen por otra atestación válida para el mismo
  # bucket/propietario/ticket también (sus bytes no dan el hash
  # capturado).
  python3 - "$DENY_FREEZE_ATTESTATION_FILE" "$BUCKET" \
      "$DENY_WINDOW_OWNER" "$DENY_WINDOW_TICKET" \
      "freeze-attestation.json" \
      "${DENY_FD_DEV[freeze-attestation.json]}" \
      "${DENY_FD_INO[freeze-attestation.json]}" \
      "freeze-attestation.json.sha256" \
      "${DENY_FD_DEV[freeze-attestation.json.sha256]}" \
      "${DENY_FD_INO[freeze-attestation.json.sha256]}" \
      "$DENY_FREEZE_ATTESTATION_SHA256" \
      "$DENY_ATTEST_DEV" "$DENY_ATTEST_INO" <<'PY' || return 1
import datetime as dt, hashlib, json, os, stat, sys

def _no_duplicates(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError("duplicate-json-key")
        row[key] = value
    return row

def _read_preserved(name, dev, ino):
    if not stat.S_ISDIR(os.fstat(3).st_mode):
        sys.exit(1)
    fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_CLOEXEC", 0), dir_fd=3)
    try:
        info = os.fstat(fd)
        entry = os.stat(name, dir_fd=3, follow_symlinks=False)
        if (not stat.S_ISREG(info.st_mode)
                or (info.st_dev, info.st_ino) != (dev, ino)
                or (entry.st_dev, entry.st_ino) != (dev, ino)):
            sys.exit(1)
        data = b""
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            data += chunk
        return data
    finally:
        os.close(fd)

def _read_origin(path, dev, ino):
    # Origen ANCLADO: padres por descriptor (O_DIRECTORY|
    # O_NOFOLLOW relativos al anterior) y apertura O_NOFOLLOW del
    # fichero recotejando la identidad capturada en el anclaje
    # inicial, en ESTA reconfirmación. Una sustitución del origen
    # o de un padre aborta aquí.
    # Sin normalización léxica: la ruta exacta del anclaje es la
    # única interpretación; ".."/"."/componentes vacíos abortan.
    if not os.path.isabs(path):
        sys.exit(1)
    parts = path.split("/")[1:]
    if not parts or any(part in ("", ".", "..") for part in parts):
        sys.exit(1)
    flags = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
             | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_CLOEXEC", 0))
    current = os.open("/", flags)
    try:
        for part in parts[:-1]:
            nxt = os.open(part, flags, dir_fd=current)
            os.close(current)
            current = nxt
        fd = os.open(parts[-1],
                     os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_CLOEXEC", 0), dir_fd=current)
        try:
            info = os.fstat(fd)
            entry = os.stat(parts[-1], dir_fd=current,
                            follow_symlinks=False)
            if (not stat.S_ISREG(info.st_mode)
                    or (info.st_dev, info.st_ino) != (dev, ino)
                    or (entry.st_dev, entry.st_ino) != (dev, ino)):
                sys.exit(1)
            data = b""
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                data += chunk
            return data
        finally:
            os.close(fd)
    finally:
        os.close(current)

try:
    snapshot_raw = _read_preserved(sys.argv[5], int(sys.argv[6]),
                                   int(sys.argv[7]))
    conserved_raw = _read_preserved(sys.argv[8], int(sys.argv[9]),
                                    int(sys.argv[10]))
    origin_raw = _read_origin(sys.argv[1], int(sys.argv[12]),
                              int(sys.argv[13]))
    conserved = conserved_raw.decode("utf-8").split()
    if not conserved:
        sys.exit(1)
    expected = conserved[0]
    captured = sys.argv[11]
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
    if (doc["bucket"] != sys.argv[2] or doc["owner"] != sys.argv[3]
            or doc["ticket"] != sys.argv[4]
            or doc["freeze_iac_confirmed"] is not True):
        sys.exit(1)
    start = dt.datetime.fromisoformat(
        str(doc["window_start_utc"]).replace("Z", "+00:00"))
    end = dt.datetime.fromisoformat(
        str(doc["window_end_utc"]).replace("Z", "+00:00"))
    now = dt.datetime.now(dt.timezone.utc)
    if start.tzinfo is None or end.tzinfo is None or not start <= now <= end:
        sys.exit(1)
except SystemExit:
    raise
except Exception:
    sys.exit(1)
PY
}
DENY_FREEZE_ATTESTATION_SHA256=$(capture_freeze_attestation) || {
  echo "STOP: atestación de freeze no vigente/vinculada (bucket+owner+ticket+freeze+ventana); abortar antes del primer get, cero puts"
  exit 1
}
printf '%s' "$DENY_FREEZE_ATTESTATION_SHA256" | grep -Eq '^[0-9a-f]{64}$' || {
  echo "STOP: hash de la atestación de freeze capturada no es 64 hex; abortar antes del primer get, cero puts"
  exit 1
}
# La copia conservada del hash se escribe por su descriptor
# reservado: es una de las referencias de la fijación triple
# (captura == copia == bytes).
freeze_hash_text=$(printf '%s  %s\n' "$DENY_FREEZE_ATTESTATION_SHA256" \
  "freeze-attestation.json")
write_preserved_file "freeze-attestation.json.sha256" "$freeze_hash_text" || {
  echo "STOP: no se pudo conservar por descriptor el hash de la atestación de freeze; abortar antes del primer get, cero puts"
  exit 1
}
check_freeze_attestation || {
  echo "STOP: atestación de freeze no vigente/vinculada (bucket+owner+ticket+freeze+ventana); abortar antes del primer get, cero puts"
  exit 1
}
# Reservar TODOS los destinos de evidencia (inicial, merged,
# relectura y readback) Y sus ficheros de hash AHORA, en exclusiva
# por descriptor (O_CREAT|O_EXCL|O_NOFOLLOW relativo a fd 3, con la
# identidad device+inode registrada), antes de cualquier lectura:
# si un destino no puede crearse, la preparación aborta antes de
# mutar nada; jamás se descubre tras el put.
for evidence_file in before.json merged.json before-reread.json after.json \
    before.json.sha256 before-reread.json.sha256 after.json.sha256; do
  reserve_exclusive_file "$evidence_file" || {
    echo "STOP: destino de evidencia $evidence_file no reservable en exclusiva por descriptor en el expediente; abortar sin put"
    exit 1
  }
done
echo "ventana escritor-exclusivo: owner=$DENY_WINDOW_OWNER ticket=$DENY_WINDOW_TICKET desde=$(date -u +%FT%TZ)"
PUT_STATE=ok
if [ ! -f "$BUCKET_GUARDS_JSON" ] || [ ! -s "$BUCKET_GUARDS_JSON" ]; then
  echo "STOP: $BUCKET_GUARDS_JSON no está (o está vacío) en el checkout revisado; no aplicar Deny"
  exit 1
fi
verify_reserved_file "before.json" || {
  echo "STOP: el destino reservado before.json ya no es el fichero reservado por descriptor (identidad o enlace); abortar sin put"
  exit 1
}
fetch_evidence "before.json" || {
  echo "STOP: get-bucket-policy falló; no sustituir la política previa ni aplicar Deny"
  exit 1
}
verify_reserved_file "before.json" || {
  echo "STOP: before.json dejó de ser el fichero reservado por descriptor tras la lectura; abortar sin put"
  exit 1
}
# Snapshot acreditado de la lectura inicial: los bytes se leen UNA
# vez por el descriptor reservado (O_NOFOLLOW + identidad) y su
# hash se conserva por descriptor en el expediente.
BEFORE_SHA256=$(preserved_sha256 "before.json") || {
  echo "STOP: hash (sha256) del snapshot inicial falló al leerlo por descriptor; abortar sin put"
  exit 1
}
printf '%s' "$BEFORE_SHA256" | grep -Eq '^[0-9a-f]{64}$' || {
  echo "STOP: hash del snapshot inicial no es 64 hex; abortar sin put"
  exit 1
}
before_hash_text=$(printf '%s  %s\n' "$BEFORE_SHA256" "before.json")
write_preserved_file "before.json.sha256" "$before_hash_text" || {
  echo "STOP: no se pudo conservar por descriptor el hash del snapshot inicial en el expediente; abortar sin put"
  exit 1
}
echo "snapshot inicial sha256=$BEFORE_SHA256 owner=$DENY_WINDOW_OWNER ticket=$DENY_WINDOW_TICKET"
# Merge POR DESCRIPTOR: el before se entrega al hijo por un
# descriptor ya abierto y cotejado (/proc/self/fd heredado) y el
# merged sale por stdout hacia el descriptor reservado de
# merged.json, igualmente cotejado -- ninguna reapertura por
# nombre ni reemplazo atómico por nombre toca la evidencia.
merge_evidence() {
  python3 - "before.json" "${DENY_FD_DEV[before.json]}" \
      "${DENY_FD_INO[before.json]}" "merged.json" \
      "${DENY_FD_DEV[merged.json]}" "${DENY_FD_INO[merged.json]}" \
      "$BUCKET_GUARDS_JSON" <<'PY'
import os, stat, subprocess, sys

def _open(name, flags, dev, ino):
    if not stat.S_ISDIR(os.fstat(3).st_mode):
        sys.exit(1)
    fd = os.open(name, flags | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_CLOEXEC", 0), dir_fd=3)
    info = os.fstat(fd)
    entry = os.stat(name, dir_fd=3, follow_symlinks=False)
    if (not stat.S_ISREG(info.st_mode)
            or (info.st_dev, info.st_ino) != (dev, ino)
            or (entry.st_dev, entry.st_ino) != (dev, ino)):
        os.close(fd)
        sys.exit(1)
    return fd, info

bfd, _binfo = _open(sys.argv[1], os.O_RDONLY,
                    int(sys.argv[2]), int(sys.argv[3]))
mfd, minfo = _open(sys.argv[4], os.O_WRONLY,
                   int(sys.argv[5]), int(sys.argv[6]))
try:
    if minfo.st_size != 0:
        sys.exit(1)
    rc = subprocess.run(
        [sys.executable, "infra/host-agent/host_agent_bucket_guards.py",
         "merge-stdout", "--before", "/proc/self/fd/%d" % bfd,
         "--guards", sys.argv[7]],
        stdout=mfd, pass_fds=(bfd,)).returncode
    os.fsync(mfd)
    sys.exit(rc)
finally:
    os.close(bfd)
    os.close(mfd)
PY
}
verify_reserved_file "merged.json" || {
  echo "STOP: el destino reservado merged.json ya no es el fichero reservado por descriptor (identidad o enlace); abortar sin put"
  exit 1
}
merge_rc=0
merge_evidence || merge_rc=$?
if [ "$merge_rc" -ne 0 ]; then
  echo "STOP: validación/merge falló (rc=$merge_rc); cero puts, no aplicar Deny"
  exit 1
fi
verify_reserved_file "merged.json" || {
  echo "STOP: merged.json no es el fichero reservado por descriptor tras el merge; abortar sin put"
  exit 1
}
# Hash del objeto merged FIJADO tras el merge (antes del put): el
# PASS reverifica este mismo hash sobre las lecturas por descriptor
# del fichero conservado, así que el objeto contrastado en el
# readback y en el veredicto es el mismo que se pondrá -- no un
# merged sustituido después.
MERGED_SHA256=$(preserved_sha256 "merged.json") || {
  echo "STOP: hash (sha256) del merged falló al leerlo por descriptor; abortar sin put"
  exit 1
}
printf '%s' "$MERGED_SHA256" | grep -Eq '^[0-9a-f]{64}$' || {
  echo "STOP: hash del merged no es 64 hex; abortar sin put"
  exit 1
}
# Relectura JUSTO ANTES del put y cotejo del documento completo
# contra el snapshot inicial: cualquier deriva (Version, Id o
# statements, en completo) o relectura fallida aborta con cero
# puts. La exclusión de escritores entre esta relectura y el put
# la acredita la ventana del propietario (atestación del ticket),
# nunca el readback posterior. Ambas lecturas se hacen UNA vez por
# descriptor, con identidad cotejada, y el cotejo semántico y los
# hashes operan sobre esas mismas lecturas.
verify_reserved_file "before-reread.json" || {
  echo "STOP: el destino reservado before-reread.json ya no es el fichero reservado por descriptor (identidad o enlace); abortar sin put"
  exit 1
}
fetch_evidence "before-reread.json" || {
  echo "STOP: relectura pre-put falló; abortar sin put (deriva o exclusión no acreditable)"
  exit 1
}
verify_reserved_file "before-reread.json" || {
  echo "STOP: before-reread.json dejó de ser el fichero reservado por descriptor tras la relectura; abortar sin put"
  exit 1
}
compare_preserved() {
  python3 - "before.json" "${DENY_FD_DEV[before.json]}" \
      "${DENY_FD_INO[before.json]}" "before-reread.json" \
      "${DENY_FD_DEV[before-reread.json]}" \
      "${DENY_FD_INO[before-reread.json]}" <<'PY'
import hashlib, os, stat, sys

sys.path.insert(0, "infra/host-agent")
import host_agent_bucket_guards as guards

def _read(name, dev, ino):
    if not stat.S_ISDIR(os.fstat(3).st_mode):
        sys.exit(1)
    fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_CLOEXEC", 0), dir_fd=3)
    try:
        info = os.fstat(fd)
        entry = os.stat(name, dir_fd=3, follow_symlinks=False)
        if (not stat.S_ISREG(info.st_mode)
                or (info.st_dev, info.st_ino) != (dev, ino)
                or (entry.st_dev, entry.st_ino) != (dev, ino)):
            sys.exit(1)
        data = b""
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            data += chunk
        return data
    finally:
        os.close(fd)

try:
    before_raw = _read(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]))
    reread_raw = _read(sys.argv[4], int(sys.argv[5]), int(sys.argv[6]))
    if not before_raw or not reread_raw:
        sys.exit(1)
    before_doc = guards.strict_json_loads(before_raw.decode("utf-8"))
    reread_doc = guards.strict_json_loads(reread_raw.decode("utf-8"))
    if not guards.documents_identical(before_doc, reread_doc):
        sys.exit(1)
    print("%s %s" % (hashlib.sha256(before_raw).hexdigest(),
                     hashlib.sha256(reread_raw).hexdigest()))
except SystemExit:
    raise
except Exception:
    sys.exit(1)
PY
}
compare_out=$(compare_preserved) || {
  echo "STOP: deriva entre snapshot y relectura pre-put (o lectura por descriptor fallida); abortar sin put"
  exit 1
}
BEFORE_RECHECK_SHA256=${compare_out%% *}
REREAD_SHA256=${compare_out#* }
printf '%s' "$BEFORE_RECHECK_SHA256" | grep -Eq '^[0-9a-f]{64}$' || {
  echo "STOP: hash de recotejo del snapshot inicial no es 64 hex; abortar sin put"
  exit 1
}
printf '%s' "$REREAD_SHA256" | grep -Eq '^[0-9a-f]{64}$' || {
  echo "STOP: hash de la relectura pre-put no es 64 hex; abortar sin put"
  exit 1
}
case "$REREAD_SHA256" in *' '*) echo "STOP: el cotejo pre-put no devolvió exactamente dos hashes; abortar sin put"; exit 1 ;; esac
# La relectura se coteja con fijación TRIPLE: hash capturado al
# leer el snapshot ($BEFORE_SHA256) == COPIA CONSERVADA en el
# expediente (before.json.sha256, leída por descriptor) == bytes del
# snapshot conservado recotejados == hash de la relectura. Alterar
# solo la copia o solo la variable de captura hace fallar el cotejo
# aunque los bytes sigan intactos.
CONSERVED_BEFORE_SHA256=$(preserved_first_token "before.json.sha256") || {
  echo "STOP: no se pudo leer por descriptor la copia conservada del hash del snapshot inicial; abortar sin put"
  exit 1
}
printf '%s' "$CONSERVED_BEFORE_SHA256" | grep -Eq '^[0-9a-f]{64}$' || {
  echo "STOP: la copia conservada del hash del snapshot inicial no es 64 hex; abortar sin put"
  exit 1
}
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
reread_hash_text=$(printf '%s  %s\n' "$REREAD_SHA256" "before-reread.json")
write_preserved_file "before-reread.json.sha256" "$reread_hash_text" || {
  echo "STOP: no se pudo conservar por descriptor el hash de la relectura pre-put en el expediente; abortar sin put"
  exit 1
}
echo "pre-put sin deriva: snapshot==relectura sha256=$BEFORE_SHA256"
# Recotejar que cada destino reservado (evidencia y hashes) sigue
# siendo EXACTAMENTE el fichero reservado por descriptor (O_NOFOLLOW
# + identidad device+inode): un enlace o una sustitución plantados
# en cualquier destino abortan ANTES de mutar, jamás tras el put.
for evidence_file in before.json merged.json before-reread.json after.json \
    before.json.sha256 before-reread.json.sha256 after.json.sha256; do
  verify_reserved_file "$evidence_file" || {
    echo "STOP: destino de evidencia $evidence_file ya no es el fichero reservado por descriptor (identidad distinta o enlace: sin enlaces); abortar sin put"
    exit 1
  }
done
# FIJAR EL MERGED QUE SE VA A PONER antes del último control: los
# bytes se leen UNA vez por el descriptor reservado, se coteja su
# hash contra el fijado tras el merge y esa MISMA lectura queda en
# la variable MERGED_CONTENT. Definición ÚNICA de los bytes
# fijados: los bytes exactos del fichero merged.json, incluido el
# único salto de línea final de merge-stdout (el hash cotejado
# incluye ese byte). La sustitución de comandos recorta los saltos
# de línea FINALES, así que la captura lleva centinela (`X` tras la
# salida, retirado justo después): sin él, MERGED_CONTENT perdería
# ese salto y el put recibiría unos bytes DISTINTOS de los
# cotejados. El put entregará esos bytes desde la variable -- jamás
# una reapertura por nombre (file://) del fichero --, así que una
# sustitución posterior del fichero no puede cambiar lo puesto (y
# el veredicto la detectará contra el hash fijado).
capture_merged_content() {
  python3 - "merged.json" "${DENY_FD_DEV[merged.json]}" \
      "${DENY_FD_INO[merged.json]}" "$MERGED_SHA256" <<'PY'
import hashlib, os, stat, sys

name, dev, ino = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
if not stat.S_ISDIR(os.fstat(3).st_mode):
    sys.exit(1)
fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_CLOEXEC", 0), dir_fd=3)
try:
    info = os.fstat(fd)
    entry = os.stat(name, dir_fd=3, follow_symlinks=False)
    if (not stat.S_ISREG(info.st_mode)
            or (info.st_dev, info.st_ino) != (dev, ino)
            or (entry.st_dev, entry.st_ino) != (dev, ino)):
        sys.exit(1)
    data = b""
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        data += chunk
    if not data or hashlib.sha256(data).hexdigest() != sys.argv[4]:
        sys.exit(1)
    sys.stdout.buffer.write(data)
finally:
    os.close(fd)
PY
}
MERGED_CONTENT=$(capture_merged_content && printf 'X') || {
  echo "STOP: el merged fijado no lee por descriptor con la identidad reservada o su hash difiere del fijado tras el merge; abortar sin put"
  exit 1
}
MERGED_CONTENT=${MERGED_CONTENT%X}
[ -n "$MERGED_CONTENT" ] || {
  echo "STOP: el merged capturado por descriptor está vacío; abortar sin put"
  exit 1
}
# Reconfirmar la atestación de freeze como ÚLTIMO control antes
# del put: la ventana pudo expirar o perderse entre la relectura
# y la escritura, y el fichero origen pudo sustituirse por OTRA
# atestación válida para el mismo bucket/propietario/ticket.
# Solo la atestación ÚNICA conservada al abrir la ventana
# (captura == copia conservada del hash == bytes en snapshot y
# origen, identidad y ventana aún vigentes) autoriza el put, y
# ningún control queda entre esta reconfirmación y la escritura:
# el put recibe los bytes ya fijados en $MERGED_CONTENT.
check_freeze_attestation || {
  echo "STOP: reconfirmación pre-put de la atestación de freeze falló (expirada, desvinculada o sustituida por otra distinta a la conservada); abortar sin put"
  exit 1
}
aws s3api put-bucket-policy --bucket "$BUCKET" \
  --policy "$MERGED_CONTENT" || {
  # ACK ambiguo o fallo del put (el merge ya pasó): estado
  # DESCONOCIDO hasta verificar por readback. Nunca se afirma que
  # la política quedó intacta ni que el put no se aplicó: el
  # readback siguiente decide.
  PUT_STATE=unknown
  echo "DESCONOCIDO: ACK del put ambiguo o fallido; verificar por readback antes de afirmar cualquier estado"
}
verify_reserved_file "after.json" || {
  echo "DESCONOCIDO: el destino reservado after.json ya no es el fichero reservado por descriptor tras el put; el readback no puede acreditarse, no hay PASS"
  exit 1
}
fetch_evidence "after.json" || {
  echo "DESCONOCIDO: readback get-bucket-policy falló tras el put ambiguo; estado desconocido, no afirmar política intacta"
  exit 1
}
verify_reserved_file "after.json" || {
  echo "DESCONOCIDO: after.json dejó de ser el fichero reservado por descriptor tras el readback; el readback no puede acreditarse, no hay PASS"
  exit 1
}
# El readback se lee UNA vez por descriptor: su hash se calcula
# sobre esa lectura y se CONSERVA por descriptor en el expediente
# en el mismo paso (snapshot inicial, relectura pre-put y readback:
# ninguno se borra). Cualquier fallo aquí => DESCONOCIDO sin PASS.
capture_after_hash() {
  python3 - "after.json" "${DENY_FD_DEV[after.json]}" \
      "${DENY_FD_INO[after.json]}" "after.json.sha256" \
      "${DENY_FD_DEV[after.json.sha256]}" \
      "${DENY_FD_INO[after.json.sha256]}" <<'PY'
import hashlib, os, stat, sys

def _open(name, flags, dev, ino):
    if not stat.S_ISDIR(os.fstat(3).st_mode):
        sys.exit(1)
    fd = os.open(name, flags | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_CLOEXEC", 0), dir_fd=3)
    info = os.fstat(fd)
    entry = os.stat(name, dir_fd=3, follow_symlinks=False)
    if (not stat.S_ISREG(info.st_mode)
            or (info.st_dev, info.st_ino) != (dev, ino)
            or (entry.st_dev, entry.st_ino) != (dev, ino)):
        os.close(fd)
        sys.exit(1)
    return fd, info

try:
    rfd, _rinfo = _open(sys.argv[1], os.O_RDONLY,
                        int(sys.argv[2]), int(sys.argv[3]))
    try:
        data = b""
        while True:
            chunk = os.read(rfd, 65536)
            if not chunk:
                break
            data += chunk
    finally:
        os.close(rfd)
    if not data:
        sys.exit(1)
    digest = hashlib.sha256(data).hexdigest()
    wfd, winfo = _open(sys.argv[4], os.O_WRONLY,
                       int(sys.argv[5]), int(sys.argv[6]))
    try:
        if winfo.st_size != 0:
            sys.exit(1)
        line = ("%s  %s\n" % (digest, sys.argv[1])).encode("utf-8")
        view = memoryview(line)
        while view:
            view = view[os.write(wfd, view):]
        os.fsync(wfd)
    finally:
        os.close(wfd)
    print(digest)
except SystemExit:
    raise
except Exception:
    sys.exit(1)
PY
}
AFTER_SHA256=$(capture_after_hash) || {
  echo "DESCONOCIDO: el readback no pudo leerse/hash/conservarse por descriptor; el put ya ocurrió y el readback no puede acreditarse; la evidencia queda en $WORK pero no hay PASS"
  exit 1
}
printf '%s' "$AFTER_SHA256" | grep -Eq '^[0-9a-f]{64}$' || {
  echo "DESCONOCIDO: hash del readback no es 64 hex; el readback no puede acreditarse, no hay PASS"
  exit 1
}
# VEREDICTO SOBRE LAS MISMAS LECTURAS: una sola pasada por
# descriptor lee merged, readback y la copia conservada de su hash
# (identidad cotejada en cada apertura), calcula ambos hashes
# sobre esos bytes y hace la comparación SEMÁNTICA completa
# (verify del readback contra el merged) sobre esas mismas
# lecturas. Ningún sha256sum ni verify posterior reabre fichero
# alguno: lo cotejado es exactamente lo leído aquí. Si el merged o
# el readback fueron sustituidos entre la fijación y este momento,
# la identidad o el hash no reproducen los fijados => DESCONOCIDO
# sin PASS, aunque el put recibiera los bytes fijados.
verdict_preserved() {
  python3 - "merged.json" "${DENY_FD_DEV[merged.json]}" \
      "${DENY_FD_INO[merged.json]}" "$MERGED_SHA256" \
      "after.json" "${DENY_FD_DEV[after.json]}" \
      "${DENY_FD_INO[after.json]}" "$AFTER_SHA256" \
      "after.json.sha256" "${DENY_FD_DEV[after.json.sha256]}" \
      "${DENY_FD_INO[after.json.sha256]}" <<'PY'
import hashlib, os, stat, sys

sys.path.insert(0, "infra/host-agent")
import host_agent_bucket_guards as guards

def _read(name, dev, ino):
    if not stat.S_ISDIR(os.fstat(3).st_mode):
        sys.exit(1)
    fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_CLOEXEC", 0), dir_fd=3)
    try:
        info = os.fstat(fd)
        entry = os.stat(name, dir_fd=3, follow_symlinks=False)
        if (not stat.S_ISREG(info.st_mode)
                or (info.st_dev, info.st_ino) != (dev, ino)
                or (entry.st_dev, entry.st_ino) != (dev, ino)):
            sys.exit(1)
        data = b""
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            data += chunk
        return data
    finally:
        os.close(fd)

try:
    merged_raw = _read(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]))
    after_raw = _read(sys.argv[5], int(sys.argv[6]), int(sys.argv[7]))
    conserved_raw = _read(sys.argv[9], int(sys.argv[10]),
                          int(sys.argv[11]))
    tokens = conserved_raw.decode("utf-8").split()
    if not tokens:
        sys.exit(1)
    conserved = tokens[0]
    merged_hash = hashlib.sha256(merged_raw).hexdigest()
    after_hash = hashlib.sha256(after_raw).hexdigest()
    if (merged_hash != sys.argv[4] or after_hash != sys.argv[8]
            or conserved != after_hash):
        sys.exit(1)
    merged_doc = guards.strict_json_loads(merged_raw.decode("utf-8"))
    after_doc = guards.strict_json_loads(after_raw.decode("utf-8"))
    guards.verify_readback(merged_doc, after_doc)
    print("%s %s %s" % (merged_hash, after_hash, conserved))
except SystemExit:
    raise
except Exception:
    sys.exit(1)
PY
}
verdict_out=$(verdict_preserved) || {
  echo "DESCONOCIDO: la reverificación por descriptor del par merged/readback/hash conservado falló al emitir el veredicto (identidad, hash o contenido); no hay PASS"
  exit 1
}
set -- $verdict_out
MERGED_PASS_SHA256=${1:-}
AFTER_RECHECK_SHA256=${2:-}
CONSERVED_AFTER_SHA256=${3:-}
[ -n "${4:-}" ] && {
  echo "DESCONOCIDO: la reverificación del veredicto devolvió un resultado ambiguo; no hay PASS"
  exit 1
}
[ "$MERGED_PASS_SHA256" = "$MERGED_SHA256" ] \
  && [ "$AFTER_RECHECK_SHA256" = "$AFTER_SHA256" ] \
  && [ "$CONSERVED_AFTER_SHA256" = "$AFTER_SHA256" ] || {
  echo "DESCONOCIDO: el par merged/readback/hash conservado no reverifica en el PASS sobre las lecturas por descriptor (fijado, captura, copia y bytes deben coincidir); no hay PASS"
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
exec 3<&-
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
de Git — destino y atestación anclados y validados **ambos antes
de crear el expediente** dentro de un único proceso Python (sin
transporte por líneas que recorte saltos de línea de las rutas y
sin normalización léxica alguna: componentes `..`/`.`/vacíos
rechazados, una única interpretación paseada por descriptor, la
misma que abre el puente fd 3), padres validados fuera de todo
worktree Git y bajo custodia (propietario/modo en el descriptor)
sobre descriptores anclados, origen de la atestación abierto
`O_NOFOLLOW` con contenido validado antes de crear (si no
valida, el expediente ni siquiera nace) y su identidad recotejada
en cada reconfirmación, expediente creado por `mkdirat` relativo
al padre anclado y abierto inmediatamente
`O_DIRECTORY|O_NOFOLLOW` acreditando la identidad del **directorio
abierto** (`fstat` como primer dato, cotejado contra la entrada
del padre vía `getdents` sin seguir enlaces) y
propietario/modo `0700` (el puente fd 3 abre la ruta exacta
validada y su `fstat` de recepción se coteja contra esa identidad
capturada; ventanas residuales mkdirat→apertura y
anclaje→puente documentadas en la prosa de la ventana),
expediente anclado a un descriptor de
directorio (fd 3) con destinos de evidencia y hashes reservados en
exclusiva por descriptor (`O_CREAT|O_EXCL|O_NOFOLLOW`, identidad
device+inode registrada y recotejada en cada apertura), merged
fijado en memoria antes del último control y entregado al `put`
desde esa captura byte a byte (centinela: ni un salto de línea de
más ni de menos frente a los bytes cotejados), y la
atestación única conservada (captura == copia conservada del hash
== bytes en el expediente) se comprueba
antes del primer `get`, se reconfirma como último control justo
antes del `put` y de nuevo al emitir el veredicto del readback;
el veredicto lee merged/readback/hash conservado por descriptor y
compara semántica y hash sobre esas mismas lecturas, y si esa
acreditación posterior falla el resultado es DESCONOCIDO sin PASS.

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
      # estricto con identidad NATIVA por tipo (principalId/ARN con
      # la forma del tipo, accountId de 12 dígitos, y solo las
      # combinaciones vinculadas cuenta+rol+sesión o
      # proveedor+sujeto+cuenta), hora interior == exterior y fuente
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
  # NO es un hash válido) y la salida debe ser exactamente UNA
  # fila cuyo token extraído completo es UN SHA-256 de 64 hex: una
  # salida multilínea con rc=0 (una línea válida dentro de una
  # salida inválida) aborta igual que un rc != 0. La captura lleva
  # centinela para contar filas sin que la sustitución recorte el
  # salto de línea final. Sin fichero, sin rc=0, sin fila única o
  # sin 64 hex no hay hash y el llamador aborta.
  local out hash
  [ -f "$1" ] || return 1
  out=$(sha256sum -- "$1" && printf 'X') || return 1
  out=${out%X}
  case "$out" in
    *$'\n') out=${out%$'\n'} ;;
    *) return 1 ;;
  esac
  case "$out" in
    *$'\n'*) return 1 ;;
  esac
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
