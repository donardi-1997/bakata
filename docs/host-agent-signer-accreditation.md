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
| Duración de sesión | 900 s | 900 s |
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

En el sandbox/destino, como `bakata-agent` (la clave privada nace y muere en
el host; nunca viaja). Directorios de §2.3 del runbook ya aprovisionados:

```bash
install -d -m 0700 -o bakata-agent -g bakata-agent /etc/bakata/host-agent/pki
for R in poller executor; do
  runuser -u bakata-agent -- openssl req -newkey rsa:3072 -nodes -sha256 \
    -keyout /etc/bakata/host-agent/pki/$R-client.key \
    -out /etc/bakata/host-agent/pki/$R-client.csr \
    -subj "/CN=bakata-host-agent-$R-bakata-prod-4gb"
done
chmod 0600 /etc/bakata/host-agent/pki/poller-client.key \
           /etc/bakata/host-agent/pki/executor-client.key
```

De vuelta en la máquina offline, firmar un certificado por rol (seriales
únicos del fichero de seriales de la CA, custodiado con ella; anotar cada
serial emitido):

```bash
for R in poller executor; do
  openssl x509 -req -sha256 \
    -in $R-client.csr -CA host-agent-ca.pem -CAkey host-agent-ca.key \
    -CAcreateserial -days <LEAF_DIAS> -out $R-client.pem
done
```

Instalar solo los certificados públicos en el host (la CSR ya no hace falta;
destruir las copias temporales de la máquina offline tras verificar):

```bash
install -m 0644 -o bakata-agent -g bakata-agent poller-client.pem \
  /etc/bakata/host-agent/pki/poller-client.pem
install -m 0644 -o bakata-agent -g bakata-agent executor-client.pem \
  /etc/bakata/host-agent/pki/executor-client.pem
install -m 0644 -o root -g root host-agent-ca.pem \
  /etc/bakata/host-agent/pki/host-agent-ca.pem
for R in poller executor; do
  openssl verify -CAfile /etc/bakata/host-agent/pki/host-agent-ca.pem \
    /etc/bakata/host-agent/pki/$R-client.pem
  openssl x509 -in /etc/bakata/host-agent/pki/$R-client.pem -noout \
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
registrar `aws --version` en el expediente y comprobar que la sinopsis de
`create-trust-anchor` lista `--no-crl-dp-revocation-enabled`. Si el CLI
instalado no la lista, STOP explícito: actualizar el CLI antes de crear el
anchor; no seguir con el JSON como sustituto silencioso salvo decisión
registrada de DP previa, como ya dice el párrafo de la bandera CRL de abajo.

```bash
aws --version  # registrar la versión exacta en el expediente
aws rolesanywhere create-trust-anchor help | \
  grep -F -- '--no-crl-dp-revocation-enabled'
python3 - <<'PY'
import json, pathlib
pem = pathlib.Path("/etc/bakata/host-agent/pki/host-agent-ca.pem").read_text()
doc = {"name": "bakata-host-agent-prod-4gb", "enabled": False,
       "source": {"sourceType": "CERTIFICATE_BUNDLE",
                  "sourceData": {"x509CertificateData": pem}}}
pathlib.Path("/tmp/bakata-ta.json").write_text(json.dumps(doc))
PY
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
  --max-session-duration 900 \
  --query 'Role.[RoleName,Arn,MaxSessionDuration]' --output table
aws iam create-role --role-name BakataHostAgentExecutor \
  --assume-role-policy-document file:///tmp/bakata-executor-trust.json \
  --max-session-duration 900 \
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

PASS de readback: `MaxSessionDuration=900`; trust con principal
`rolesanywhere.amazonaws.com`, `aws:SourceAccount=765761474007`,
`aws:PrincipalTag/x509Subject/CN` exacto por rol y `aws:SourceArn` = anchor
de §1.2 en ambos; policy inline idéntica (JSON canónico) a la de la
propuesta. Comparar con `host_agent_iam.py` offline antes de crear nada.

Después, y solo con su propia autorización, aplicar las seis Deny de bucket
de `pending_bucket_guards_not_applied` en la propuesta:
`DenyForeignHostAgentWriter`, `DenyNonConditionalHostAgentWrite`,
`DenyUnencryptedHostAgentWrite`, `DenyHostAgentDeletion`,
`DenyHostAgentSlotOverwrite`, `DenyForeignHostAgentArtifactWriter`.
Esqueleto obligatorio `get-bucket-policy` → merge conservando las guardas
existentes → `put-bucket-policy`, sobre el bucket literal de la propuesta
(campo `bucket`). Si el JSON aprobado de guardas no está en el expediente,
STOP explícito: no se aplica ninguna Deny y no se habilita ningún perfil.
El `merged` se borra antes del merge y el `put-bucket-policy` va encadenado
al éxito del Python, para que un STOP del merge nunca pueda reaplicar un
merged rancio de un intento anterior.

```bash
BUCKET=bakata-control-storage-packagebucket-e2v3ayi3y7c3  # propuesta: "bucket"
BUCKET_GUARDS_JSON="<EXPEDIENTE>/bucket-guards.approved.json"
export BUCKET BUCKET_GUARDS_JSON
if [ ! -f "$BUCKET_GUARDS_JSON" ]; then
  echo "STOP: $BUCKET_GUARDS_JSON no está en el expediente; no aplicar Deny"
else
  aws s3api get-bucket-policy --bucket "$BUCKET" \
    --query Policy --output text > /tmp/bakata-bucket-before.json || \
    printf '{"Version":"2012-10-17","Statement":[]}\n' \
      > /tmp/bakata-bucket-before.json
  rm -f /tmp/bakata-bucket-merged.json
  python3 - <<'PY' && aws s3api put-bucket-policy --bucket "$BUCKET" \
    --policy file:///tmp/bakata-bucket-merged.json
import json, os, pathlib
before = json.loads(pathlib.Path(
    "/tmp/bakata-bucket-before.json").read_text() or "{}")
guards_doc = json.loads(pathlib.Path(
    os.environ["BUCKET_GUARDS_JSON"]).read_text())
guards = guards_doc["Statement"] \
    if isinstance(guards_doc, dict) and "Statement" in guards_doc \
    else guards_doc
required = ["DenyForeignHostAgentWriter",
            "DenyNonConditionalHostAgentWrite",
            "DenyUnencryptedHostAgentWrite", "DenyHostAgentDeletion",
            "DenyHostAgentSlotOverwrite",
            "DenyForeignHostAgentArtifactWriter"]
before.setdefault("Version", "2012-10-17")
statements = before.setdefault("Statement", [])
by_sid = {stmt.get("Sid"): stmt for stmt in statements}
for guard in guards:  # merge: nunca sustituir ni borrar guardas previas
    sid = guard.get("Sid")
    if sid not in required:
        raise SystemExit(f"STOP: Sid no previsto en la propuesta: {sid!r}")
    if sid in by_sid and by_sid[sid] != guard:
        raise SystemExit(
            f"STOP: {sid} ya existe con contenido distinto; no sobrescribir")
    if sid not in by_sid:
        statements.append(guard)
        by_sid[sid] = guard
missing = [sid for sid in required if sid not in by_sid]
if missing:
    raise SystemExit(f"STOP: faltan guardas aprobadas: {missing}")
pathlib.Path("/tmp/bakata-bucket-merged.json").write_text(
    json.dumps(before))
PY
  aws s3api get-bucket-policy --bucket "$BUCKET" \
    --query Policy --output text > /tmp/bakata-bucket-after.json
  python3 -m json.tool /tmp/bakata-bucket-after.json \
    > /tmp/bakata-bucket-after-pretty.json
  python3 -m json.tool /tmp/bakata-bucket-merged.json \
    > /tmp/bakata-bucket-merged-pretty.json
  diff -u /tmp/bakata-bucket-merged-pretty.json \
          /tmp/bakata-bucket-after-pretty.json
fi
```

PASS solo si el diff de readback es vacío y el `after` conserva intactas
todas las statements previas más las seis Deny. Sin esto, A-0 es FAIL y no
se habilita ningún perfil.

**Evidencia §1.3**: readbacks de ambos roles/policies, diffs contra la
propuesta (vacíos), readback de la bucket policy con las seis Deny.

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

PASS de readback: `durationSeconds=900`, `acceptRoleSessionName=false`,
`enabled=false`, `roleArns` con exactamente un rol (el suyo). La
habilitación es por-role y solo en §1.7:
`aws rolesanywhere update-profile --profile-id <ID> --enabled`.

**Evidencia §1.4**: ambos `profileId`/ARN, readback deshabilitado y, cuando
ocurra, el `update-profile` de habilitación con fecha/hora UTC.

Ojo (brecha conocida, runbook §4): el estrechamiento por `operation_id` del
ejecutor (`render_executor_session`) aún no lo presenta el CLI al crear la
sesión; la sesión de prueba de §1.7 y, hasta que ese cambio exista, la de
acreditación son de cota de prefijo, no de operación exacta. No se acredita
A-0/A-2 en vivo declarando lo contrario.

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
runuser -u bakata-agent -- /usr/local/lib/bakata-host-agent/aws_signing_helper credential-process
# esperado: fallo sin credenciales (uso/error), jamás una sesión; registrar exit != 0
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

Poller (`/etc/bakata/host-agent/credentials-poller.json`, `root:bakata-agent
0640`; el ejecutor, con sus rutas/ARN/perfil/rol y fichero `executor`):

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
  "certificate": "/etc/bakata/host-agent/pki/poller-client.pem",
  "key": "/etc/bakata/host-agent/pki/poller-client.key",
  "trust_anchor": "/etc/bakata/host-agent/pki/host-agent-ca.pem",
  "profile_arn": "<POLLER_PROFILE_ARN>",
  "credentials_file": "/var/lib/bakata/host-agent/aws-credentials-poller",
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

Esperado: configs `root 640`, claves `bakata-agent 600`, certificados y
bundle legibles por el agente, directorio `pki` `bakata-agent 700`.

### 1.7 Sesión de prueba y negativos 🔒 (habilita perfiles uno a uno)

Nota: no existe subcomando CLI `get-session`/`create-session` de Roles
Anywhere (la petición va firmada con X.509); la prueba es helper +
`sts:GetCallerIdentity` + CloudTrail. Por rol, en este orden:

1. Habilitar solo ese perfil (`update-profile --enabled`, §1.4) y registrar
   la hora UTC.
2. Como el usuario de la unit, generar credenciales gestionadas (solo
   imprime metadatos; jamás redirigir la salida a un fichero del expediente):

   ```bash
   date -u +%FT%TZ   # T_ISSUE aprox.
   runuser -u bakata-agent -- /usr/bin/python3 \
     /opt/bakata-host-agent/infra/host-agent/host_agent_credentials.py \
     ensure --config /etc/bakata/host-agent/credentials-poller.json
   date -u +%FT%TZ
   ```

   PASS: exit 0, `role` correcto, `expires_at - T_ISSUE <= 900 s` (y
   `> T_ISSUE + 120 s`), fichero gestionado `0600` y sidecar sin secretos.
3. Identidad de la sesión (sin imprimir claves):

   ```bash
   env -i PATH=/usr/local/bin:/usr/bin:/bin \
     AWS_SHARED_CREDENTIALS_FILE=/var/lib/bakata/host-agent/aws-credentials-poller \
     AWS_CONFIG_FILE=/dev/null \
     runuser -u bakata-agent -- aws sts get-caller-identity \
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
   no fijado: §1.1 no emite ninguno (solo las dos hojas de CN fijado) y no
   debe improvisarse emisión alguna en este paso. Si en el futuro se
   quisiera ese ensayo, haría falta procedimiento propio de
   emisión/destrucción del certificado de prueba aprobado antes de la
   ventana; no se da por exigido ni por ejecutado aquí.
5. Deshabilitar el perfil (`update-profile --no-enabled`), repetir el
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
| Sospecha de compromiso de una hoja | `aws rolesanywhere update-profile --no-enabled` de ese rol **inmediatamente**; `aws rolesanywhere disable-trust-anchor` si el compromiso es de la CA; emitir hoja nueva con CN solo tras nueva autorización; subir `epoch` en `identity.json` antes de reactivar | hora UTC de deshabilitación, epoch nuevo, `eventID` |
| Revocación por CRL | Solo aplica si §1.1 habilitó DP y §1.2 lo activó en el anchor: publicar CRL nuevo con el serial revocado y comprobar que `CreateSession` falla con la hoja revocada | nº de CRL, serial revocado, ensayo de denegación |
| Rotación de anchor | Crear anchor nuevo (§1.2) con la CA/bundle nuevos; actualizar trusts de ambos roles (`aws iam update-assume-role-policy` con el nuevo `aws:SourceArn`), el literal `--trust-anchor-arn` de ambas configs y el bundle local; probar §1.7; deshabilitar el anchor viejo | readbacks, configs con hash, ensayo PASS |
| Sesiones ya emitidas | No son revocables individualmente: caducan en ≤900 s. Registrar la hora de compromiso y la de caducidad máxima; vigilar CloudTrail hasta entonces | ventana de exposición calculada |

## 2. Acreditación viva A-12 (SSM deshabilitado): procedimiento exacto

Objetivo medible: con `amazon-ssm-agent` parado **y** enmascarado, sin
credenciales SSM/SSO alcanzables por el agente, trayectoria
`poll-signal → ejecutor (observe)` completa, y **cero** eventos SSM
atribuibles al sandbox durante toda la ventana. Este procedimiento no se
ejecuta sin autorización; el equivalente offline ya existe
(`SandboxSsmDisabledTests`, flujo completo con signer fake) y acredita el
código, no la instalación. Gates A-0…A-11 deben estar en PASS registrado
antes de abrir esta ventana (A-2 en vivo es precisamente esta ventana unida
a A-5/A-6); el disparo automático local poller→ejecutor sigue pendiente
(runbook §4), así que el arranque del ejecutor en la ventana es una acción
local del operador (`systemctl start`), nunca SSM — registrarlo como tal.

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
ls -la /root/.aws/ 2>/dev/null; ls -la /home/bakata-agent/.aws/ 2>/dev/null || true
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
# Credenciales del operador/root fuera del alcance del agente, en ambos $D:
# cada copia *.accreditation-disabled se sella root:root 0600 (para rollback
# del sandbox; no se borra nada en esta ventana). Sin esto, la copia bajo
# /home/bakata-agent seguiría siendo legible por su propietario.
for D in /root/.aws /home/bakata-agent/.aws; do
  [ -d "$D" ] || continue
  for F in credentials sso; do
    [ -e "$D/$F" ] && mv "$D/$F" "$D/$F.accreditation-disabled"
    if [ -e "$D/$F.accreditation-disabled" ]; then
      chown root:root "$D/$F.accreditation-disabled"
      chmod 0600 "$D/$F.accreditation-disabled"
    fi
  done
done
# Tests explícitos test ! -r para /root Y para /home/bakata-agent, con eco:
runuser -u bakata-agent -- test ! -r /root/.aws/credentials.accreditation-disabled \
  && echo "OK: /root/.aws/credentials.accreditation-disabled no legible por bakata-agent" \
  || echo "FAIL: /root/.aws/credentials.accreditation-disabled legible por bakata-agent"
runuser -u bakata-agent -- test ! -r /root/.aws/sso.accreditation-disabled \
  && echo "OK: /root/.aws/sso.accreditation-disabled no legible por bakata-agent" \
  || echo "FAIL: /root/.aws/sso.accreditation-disabled legible por bakata-agent"
runuser -u bakata-agent -- test ! -r /home/bakata-agent/.aws/credentials.accreditation-disabled \
  && echo "OK: /home/bakata-agent/.aws/credentials.accreditation-disabled no legible por bakata-agent" \
  || echo "FAIL: /home/bakata-agent/.aws/credentials.accreditation-disabled legible por bakata-agent"
runuser -u bakata-agent -- test ! -r /home/bakata-agent/.aws/sso.accreditation-disabled \
  && echo "OK: /home/bakata-agent/.aws/sso.accreditation-disabled no legible por bakata-agent" \
  || echo "FAIL: /home/bakata-agent/.aws/sso.accreditation-disabled legible por bakata-agent"
# Sin enmascarar el resultado: si sandbox.env es legible, FAIL visible de ventana.
env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
  runuser -u bakata-agent -- test ! -r /etc/bakata/host-agent/sandbox.env \
  && echo "OK: sandbox.env no legible por bakata-agent" \
  || echo "FAIL: sandbox.env legible por bakata-agent (FAIL de ventana)"
```

La retirada de ficheros no sustituye al entorno limpio: las units ya fijan
su entorno (§2.6 del runbook) y el CLI aprovisionado neutraliza `AWS_*`
heredado; cualquier ejecución manual en la ventana se hace con `env -i`
solo-`PATH` más `BAKATA_HOST_AGENT_CREDENTIALS_CONFIG` del rol. Si algo
necesitase leer `/root/.aws` o un token SSO, es FAIL inmediato (no se
«arregla» en la ventana).

### 2.3 Espera y flujo (todo dentro de una sola ventana cronometrada)

Todo §2.3 corre en la misma sesión shell que §2.1–§2.2. El poller se arranca
**antes** del `sleep` y sus ciclos durante la espera quedan registrados en
el journal antes de publicar; la publicación va **después** de `T_FLOW`.

```bash
systemctl start bakata-host-agent-poller@sandbox.service
echo "poller arrancado antes del sleep: $(date -u +%FT%TZ)"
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
   Esperar al siguiente ciclo (≤135 s) y leer `signal.json` de §A-2 (solo
   identificadores/hashes): PASS si `signaled=true` una vez, cero
   claims/recibos/procesos, y una segunda lectura no re-señala.
3. Arrancar el ejecutor localmente (acción local registrada, §2 intro):
   `systemctl start bakata-host-agent-executor@sandbox.service`;
   esperar a que termine la unit. PASS si: 1 ejecución, 1 versión de claim,
   1 versión de recibo `succeeded` con `deployment_verified=false` y
   `execution_authorized=false`, `claimed_at - not_before <= 180 s` (p95 de
   A-6/A-7 en esta ventana con una sola muestra: registrar el valor).
4. Segunda pasada sin tocar el slot, disparada así: esperar ≥136 s con el
   poller en marcha (un intervalo máximo completo 120+15 s más margen) y
   releer `signal.json` sin cambio (mismo contenido que tras el paso 2);
   alternativa equivalente, si se registra cuál se usó: reiniciar
   `bakata-host-agent-poller@sandbox.service`
   (`systemctl restart bakata-host-agent-poller@sandbox.service`) y releer
   `signal.json` sin cambio. PASS si no hay re-señal, ni 2ª ejecución, ni
   versiones nuevas de claim/recibo (replay A-8 reducido a esta ventana).
5. **Stage solo si procede**: si la revisión independiente de
   `release.stage` está cerrada y §3.7 del runbook está en PASS en sandbox,
   repetir A-12 con la secuencia `observe(n) → stage(n+1) → observe(n+2)`
   del runbook §3.7 (conteos 1/1/1, cero `EACCES`, `current` intacto, sin
   switch/CID/latch). Si §3.7 no está cerrado, registrar «stage: FAIL por
   gate, no evaluado» — nunca un PASS parcial de stage.
6. Parar poller/ejecutor y asignar `T_CLOSE` al cerrar:

```bash
systemctl stop bakata-host-agent-poller@sandbox.service \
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
  local out_prefix="$1" SRC TOKEN page
  for SRC in ssm.amazonaws.com ssmmessages.amazonaws.com; do
    TOKEN=""; page=0; : > "$out_prefix-$SRC-events.jsonl"
    while :; do
      page=$((page+1))
      if [ -z "$TOKEN" ]; then NEXT=(); else NEXT=(--next-token "$TOKEN"); fi
      aws cloudtrail lookup-events --region us-east-1 \
        --lookup-attributes AttributeKey=EventSource,AttributeValue="$SRC" \
        --start-time "$T_MASK" --end-time "$T_CLOSE" \
        --max-results 50 "${NEXT[@]}" --output json \
        > "$out_prefix-$SRC-page-$page.json"
      jq -c '.Events[]?' "$out_prefix-$SRC-page-$page.json" \
        >> "$out_prefix-$SRC-events.jsonl"
      TOKEN=$(jq -r '.NextToken // empty' \
        "$out_prefix-$SRC-page-$page.json")
      [ -z "$TOKEN" ] && break   # NextToken agotado: paginación completa
    done
    echo "export=$out_prefix src=$SRC pages=$page events=$(wc -l < "$out_prefix-$SRC-events.jsonl")"
  done
}

sleep 300   # espera de entrega de CloudTrail tras T_CLOSE antes de exportar
PREV_HASH=""; attempt=0
while :; do
  attempt=$((attempt+1))
  export_cloudtrail_window "cloudtrail-export$attempt"
  CUR_HASH=$(cat cloudtrail-export$attempt-*-events.jsonl \
    | sha256sum | cut -d' ' -f1)
  echo "cloudtrail-export$attempt sha256=$CUR_HASH"
  if [ -n "$PREV_HASH" ] && [ "$CUR_HASH" = "$PREV_HASH" ]; then
    echo "OK: dos exportaciones consecutivas idénticas"
    break
  fi
  if [ "$attempt" -ge 5 ]; then
    echo "FAIL: exportaciones no estabilizadas; no declarar A12-6 PASS"
    break
  fi
  PREV_HASH="$CUR_HASH"
  sleep 300   # espera de entrega antes de repetir la exportación
done
jq -r '[.EventTime, .EventName, .Username,
  (.Resources[]?.ResourceName // "-")] | @tsv' \
  cloudtrail-export$attempt-*-events.jsonl
```

PASS exige **0 eventos** con el `mi-*` del sandbox o con las identidades del
agente en `[T_MASK, T_CLOSE]`, y solo se declara tras paginar
`lookup-events` hasta agotar `NextToken` en ambas fuentes y obtener dos
exportaciones consecutivas idénticas tras la espera de entrega (si la
exportación no estabiliza, A12-6 no es PASS). Los eventos sobre `mi-*`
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
| A12-3 | Espera cumplida | poller arrancado **antes** del `sleep` de §2.3, ≥2 ciclos de sondeo en el journal de la espera (antes de `T_FLOW`), publicación solo tras `T_FLOW` y `T_FLOW - T_MASK > 900 s` | poller arrancado tras la espera, <2 ciclos, publicación antes de `T_FLOW` o flujo antes de 900 s |
| A12-4 | Poller→señal | 1 señal por versión `ready`, 0 writes S3 del poller, 0 claims/recibos | re-señal, claim/recibo, ejecución desde el poller |
| A12-5 | Ejecutor observe | ejecuciones=1, claims=1 versión, recibos=1 versión, estado cerrado correcto, ready→claim ≤180 s | cualquier desviación o 2ª ejecución en §2.3.4 |
| A12-6 | SSM == 0 en ventana | 0 eventos atribuibles en CloudTrail (§2.4), con `NextToken` agotado en ambas fuentes y dos exportaciones consecutivas idénticas tras espera de entrega | ≥1 evento del sandbox, paginación incompleta o exportaciones sin estabilizar |
| A12-7 | Reloj | offset ≤5 s, sin saltos en la ventana | skew >5 s en cualquier registro |
| A12-8 | Stage (si §3.7 cerrado) | secuencia §2.3.5 con conteos 1/1/1 y `current` intacto | cualquier bloqueo por ownership/ejecución extra; si §3.7 no cerrado: FAIL por gate para stage, sin bloquear el PASS de `observe` |

### 2.6 Rollback de la ventana (ensayado, en orden inverso)

```bash
systemctl stop bakata-host-agent-poller@sandbox.service \
               bakata-host-agent-executor@sandbox.service
# revocar credenciales gestionadas del host (no las claves PKI):
runuser -u bakata-agent -- /usr/bin/python3 \
  /opt/bakata-host-agent/infra/host-agent/host_agent_credentials.py \
  revoke --config /etc/bakata/host-agent/credentials-poller.json
runuser -u bakata-agent -- /usr/bin/python3 \
  /opt/bakata-host-agent/infra/host-agent/host_agent_credentials.py \
  revoke --config /etc/bakata/host-agent/credentials-executor.json
# restaurar credenciales del sandbox y SSM solo dentro del sandbox:
for D in /root/.aws /home/bakata-agent/.aws; do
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
conclusión del job es la medición: el workflow captura `rc=$?`
inmediatamente tras el `timeout 120 docker manifest inspect ...`, antes de
cualquier `if`; si `rc==0` imprime PASS y sale 0, y si no imprime FAIL con
el rc real, vuelca el stderr y sale con ese rc (nada de enmascarar).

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
