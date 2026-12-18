# Plan de ventana — acreditación operativa Bakatá host-pull

**Estado al 2026-12-18: preparación y lectura; NO-GO para ejecución.** Candidato
`a33366713b4191f6ecd384801f389cc9a9b31d5e`, [Full CI 50295502194](https://github.com/donardi-1997/bakata/actions/runs/50295502194),
job `checks` `155137705575` en verde. Ese verde cubre el candidato offline; los
cambios de integración y el SHA efectivo para desplegar requieren su propio
Full CI, revisión independiente y BPR de `main` con pines exactos.

**Perímetro:** `production`, cuenta `765761474007`, región `us-east-1`, Lightsail
`bakata-prod-4gb`, nodo SSM histórico `mi-00a0a0f9c8820db5c`, bucket
`bakata-control-storage-packagebucket-e2v3ayi3y7c3`. Una sola cola PROD desde
staging hasta cierre y ledger. Aplican los [gates de Control](control-operations-runbook.md),
los [gates del Host Agent](host-agent-operations-runbook.md) y el
[protocolo A-12](host-agent-signer-accreditation.md). Para identidad se usa el
[broker único](../infra/host-agent/bakata-host-agent-broker.proposed.json);
los perfiles por servicio del procedimiento histórico no se aprovisionan.
Para Gen16 prevalece la [sucesión extraordinaria](bakata-gen16-extraordinary-succession.md)
sobre las secciones históricas del [IAM Gen15](bakata-gen15-recovery-iam.md) y
del [latch](bakata-prod-dispatch-latch.md).

**Autorizaciones:** hoy se permite inventario de solo lectura con SSO `bakata`
ya activo y preparación documental. No se autoriza emitir sesiones STS/PKI,
firmar actos reales, cambiar GitHub/AWS/host, escribir S3, despachar, instalar,
restaurar ni parar/enmascarar SSM. La aprobación del diseño extraordinario del
16-dic cubre el riesgo histórico y el CAS en principio; falta el GO material.
Cada bloque futuro exige un registro escrito con ID de acto, sujeto que
autoriza y ejecuta, verificador, cuenta/región/host y entorno, SHA y digest del
diff/insumo exacto, CID/operación/epoch si aplica, intervalo UTC y rollback
autorizado. Un GO de sandbox no se traslada a PROD. `⟨…⟩` o `$VARIABLE` en los
comandos identifica un insumo por fijar en ese registro. Ejecutar cada línea
por separado con comprobación de retorno; no pegar bloques juntos. Conservar
originales y manifiestos con hash fuera de Git, con ACL; en evidencia
compartida solo resultados saneados. No distribuir ternas ni claves privadas.

**Orden:** 0 → 1 → 2 → 3 (anchor deshabilitado) → 4 → 5 → 6 → 7
(instalación inerte y acreditación en sandbox) → 8 (claim/cercado PROD) →
9 (C15, staging separado, admisión y CAS) → 10 (emisión, deploy, closeout) →
11 (enmascarado PROD). Preparar 1–7 en paralelo donde no haya dependencia de
aprovisionamiento. El A-12 de sandbox precede a los efectos PROD; el
enmascarado definitivo en PROD es el último acto.

## 0. Lectura y evidencia

**Alcance/GO:** inventario ya autorizado y realizado sin `AssumeRole`,
`CreateSession`, `SendCommand` ni acceso de administración al host. Para el
expediente durable, designar un perfil **dedicado de solo lectura** y autorizar
custodia de originales de L15/SSM/CloudTrail por caso, destinatarios y plazo.

| Consulta viva | Resultado observado 2026-12-18 (ventana de inventario 12:38 UTC aprox.) |
|---|---|
| `sts get-caller-identity`; `lightsail get-instance`; `ssm describe-instance-information` | Cuenta esperada; Lightsail `Instance/fa908313-c55c-4283-9b07-30ef3c125155` `running`, `us-east-1a`, Ubuntu 24.04, `medium_3_0`; nodo `Online` con `BakataProdSSMRole`. El inventario no prueba unidades, custodia ni `current` en el host. |
| `iam list-roles`, `get-role`, `list-role-policies`, `get-role-policy`, `list-attached-role-policies` | **No existen** (`NoSuchEntity`) `BakataHostAgentBroker`, `BakataHostAgentPoller`, `BakataHostAgentExecutor`, `BakataControlGen15VerifierObserver`, `BakataReleaseProductionObserverFollow`, `BakataReleaseProductionStagingObserve`. `BakataControlProductionDispatcher`, `BakataControlProductionCloseout`, `BakataControlReleaseRequestIntake`, `BakataReleaseProductionDeploy`, `BakataReleaseProductionExecution`, `BakataReleaseProductionPreflight`, `BakataProdSSMRole`, `bakata-control-host-evidence`, `bakata-control-receipt-publisher` existen. |
| Trust/identidad | Dispatcher confía directamente en `BakataReleaseProductionDeploy`, sin condición de trust ni boundary, y tiene solo `ProductionDispatchCustodyOnly` (sin lectura versionada del dossier/historial ni proyección host-pull). Closeout confía directamente en el rol SSO CodexAdmin, sin condición de trust ni boundary, y `ProductionCloseoutCustodyOnly` permite ledger; no tiene las adiciones del dossier. Deploy OIDC fija repositorio, `main`, `production` y audiencia; **conserva `ssm:SendCommand` directo** y puede asumir el emisor `BakataReleaseProductionExecution`. Preflight tiene trust Deny de todas las asunciones. Los dos roles históricos de host/publicación siguen ligados al `aws:userid` del nodo SSM; no son identidad pull. |
| `rolesanywhere list-trust-anchors`, `list-profiles` | Cuatro anchors y cuatro perfiles; todos son Dropi/Intelligence. **No hay** anchor/perfil de Host Agent (único broker ni variantes por servicio). Material offline Ed25519/CA/hoja: custodia **no acreditada** por este inventario. |
| `s3api get-bucket-policy`, versioning, ownership, encryption, public access block, lifecycle, Object Lock | Versioning `Enabled`, `BucketOwnerEnforced`, cuatro bloqueos públicos, AES256 por defecto, Deny TLS; lifecycle solo de evidencias `current.json` P0/P1/P2/host/billing; Object Lock no configurado. Deny vigentes de intake, history/latch, closeout, receipt y ledger. `DenyForeignDispatchWriter` admite solo al dispatcher para history/latch; no hay guard host-pull ni excepción etiquetada para latch. |
| Lectura corriente y fijada L15; ausencia versionada; SSM `get-command-invocation` del plugin exacto | `generation=15`, `command-recorded`, comando presente, `VersionId=Mt4fXLPRe0tW4NdeRw7RfGzJtINLNicR`; misma versión, ETag y bytes, checksum S3 cotejado. S3 LastModified `2026-12-16T12:34:38Z`; `updated_at` runner `2026-12-16T07:34:35.314932-05:00`. `Bakata-Prod-Deploy` v2, `installProdRelease`, `Failed/2`. Listados exactos de `receipts/<CID15>.json` y `dispatch-closeout/<CID15>.json`: 0 versiones, 0 tombstones, sin truncamiento. El slot pull exacto también sin versiones/tombstones (HEAD 404). Son hechos puntuales, sin `t_corte`, sin prueba de no efecto ni de ausencia de escritores. |
| `ssm describe-document`; GitHub GET de `production` | `Bakata-Prod-Deploy` activo: v1 default, v2 latest; lectura explícita v2 coincide con el hash del binding. `Bakata-Prod-Staging-Observe`: `InvalidDocument`, no existe. GitHub: solo `branch_policy` con `main`, `can_admins_bypass=false`; sin required reviewers ni prevent self-review configurado. |

**Comandos preparados (PowerShell, extracto reproducible):**

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
$B='bakata-control-storage-packagebucket-e2v3ayi3y7c3'
$A='765761474007'
$R='us-east-1'
aws --profile bakata sts get-caller-identity
aws --profile bakata --region $R lightsail get-instance --instance-name bakata-prod-4gb
aws --profile bakata --region $R rolesanywhere list-trust-anchors --query 'trustAnchors[].[name,trustAnchorArn,enabled]'
aws --profile bakata --region $R rolesanywhere list-profiles --query 'profiles[].[name,profileArn,enabled,roleArns]'
aws --profile bakata --region $R s3api get-bucket-policy --bucket $B --expected-bucket-owner $A
aws --profile bakata --region $R s3api list-object-versions --bucket $B --expected-bucket-owner $A --prefix 'observability/host-agent/bakata-prod-4gb/slot.json' --max-keys 1 --no-paginate
.\scripts\gen16-owner-evidence.ps1 -Profile $ReadProfile -OutRoot $RestrictedEvidence -CorrelationId $CID15 -CommandId $CommandId15 -LatchVersionId $L15Version -StartTime $StartUtc -EndTime $EndUtc
```

**Cierre/verificación:** fijar L15 corriente vs. `VersionId`, ETag literal,
hash de bytes, checksum, CID/nonce completos, `request_sha256`, intake,
admisión, pines CI/BPR y origen del `SendCommand` en expediente privado. Fijar
aceptación AWS-side de envío por separado de `updated_at`, LastModified y
hora de ejecución del plugin. Cotejar prefijo exacto, `MaxKeys=1`, ausencia de
marcadores/delimitador en la petición, sin truncamiento, versión ni tombstone
para probar ausencia. **Rollback:** cerrar la consulta, sellar la captura
parcial; no hay estado AWS que restaurar. **STOP:** identidad o versión
distinta, `403`/`404` usado como ausencia, fuente truncada o dato discordante.

## 1. GitHub `production`

**Alcance/GO:** propietario y administrador autorizan el cambio solo en
`donardi-1997/bakata` → `production`: IDs revisores independientes, prevent
self-review, conservar `main` y bloqueo de bypass. Mantener doble opt-in
cerrado. El job protegido debe fijar workflow/ref y entorno en el broker;
OIDC por repositorio/entorno no identifica por sí solo el workflow.

```bash
GH_ENV=repos/donardi-1997/bakata/environments/production
gh api "$GH_ENV"
gh api "$GH_ENV/deployment-branch-policies"
# environment-reviewed.json: wait_timer actual, prevent_self_review=true,
# reviewers=[{type:"User" o "Team",id:<numérico>}], deployment_branch_policy
# {protected_branches:false,custom_branch_policies:true}.
gh api --method PUT "$GH_ENV" --input "$D/environment-reviewed.json"
gh api "$GH_ENV" --jq '{can_admins_bypass, protection_rules, deployment_branch_policy}'
gh api "$GH_ENV/deployment-branch-policies" --jq '.branch_policies'
```

**Cierre/verificación:** capturas antes/después, diff y prueba del gate en job
inerte sin permiso AWS: solicitante no puede aprobar, revisor distinto sí, ref
ajena no pasa, admin no elude. **Rollback:** mantener despacho deshabilitado;
restaurar configuración previa solo en acto administrativo de reversión
autorizado, volver a bloquear la ventana. **STOP:** regla ausente, cambio de
rama, bypass, o job distinto con la misma autoridad.

## 2. Ed25519 y ancla del registro

**Alcance/GO:** A1/propietario ratifican D-E1…E7, identidades inmutables y COI,
dos custodias independientes (propietario y verificador), y un rol de
observador con pins verificables para evidencia fence. Aprobar ceremonia,
publicación por canal separado y protocolo de revocación; ni emisión PKI ni
firma de una operación real en este bloque.

**Comandos preparados:** generar cada clave en la estación offline propia
solo si se aprobó custodia por archivo cifrado; con hardware, adjuntar al
acta el comando del proveedor y su vector compatible. Acreditar las claves
contra los validadores reales y vectores canónicos.

```bash
umask 077
openssl genpkey -algorithm ED25519 -aes-256-cbc -out "$KEY_ID.private.pem"
openssl pkey -in "$KEY_ID.private.pem" -pubout -out "$KEY_ID.public.pem"
openssl pkey -pubin -in "$KEY_ID.public.pem" -outform DER -out "$KEY_ID.public.der"
python3 -m unittest discover -s scripts -p 'test_bci_host_agent_ed25519*.py'
```

**Cierre/verificación:** exportar por `cryptography` los 32 bytes públicos
`Raw` (huella SHA-256 de raw, nunca del PEM/DER). Registrar sujeto, propósito,
`key_id`, vigencia y revocación. Probar `verify_anchor_chain` de
`infra/host-agent/host_agent_ed25519.py` con head firmado, hash del registro,
cadena, antigüedad máxima y floor de `updated_at` persistido fuera del host y
del expediente. Provisionar posteriormente el registro canónico, root-owned,
en `/etc/bakata/host-agent/owner-keys.json`; los pins de recuperación
`owner`/`verifier`/`observer` llegan al adaptador fuera del dossier/runner/host.
El candidato tiene verificador de ancla, pero **el runtime no impone el ancla
independiente ni el floor al admitir claims**. Cerrar ese gap y demostrar
rechazo de restore antiguo/revocación/propósito cruzado antes de PROD.
**Rollback:** suspender y drenar; revocar/rotar con nuevo `key_id`, publicar
registro/ancla nuevos, no restaurar una versión antigua. **STOP:** clave
compartida, conflicto de interés, ancla no verificable, publicación/revocación
no acreditada o formato divergente. Los dominios de Host Agent y de Gen16 no
son intercambiables.

## 3. PKI del broker y anchor deshabilitado

**Alcance/GO:** autorizar CA exclusiva offline, una hoja
`CN=bakata-host-agent-broker-bakata-prod-4gb`, plazos/serial/operador y
decisión CRL/DP (o deshabilitación); autorizar subir solo PEM público y crear
un anchor **deshabilitado** en la cuenta y región de la ventana. En sandbox,
resolver nombres/recursos aislados en un diff revisado antes de usar comandos
con pines PROD. Sin perfiles alternativos ni CA de Dropi/Intelligence.

```bash
# Estación CA offline; umask 077 y seriales custodiados.
openssl req -x509 -newkey rsa:4096 -sha256 -days "$CA_DAYS" \
  -subj '/CN=Bakata Host Agent CA' -keyout broker-ca.key -out broker-ca.pem \
  -addext 'basicConstraints=critical,CA:true' -addext 'keyUsage=critical,keyCertSign,cRLSign'
# En el host autorizado, como root, solo CSR pública sale del host.
install -d -m 0700 -o root -g root /etc/bakata/host-agent-broker/pki
openssl req -newkey rsa:3072 -noenc -sha256 \
  -subj '/CN=bakata-host-agent-broker-bakata-prod-4gb' \
  -keyout /etc/bakata/host-agent-broker/pki/broker-client.key -out "$D/broker-client.csr"
chmod 0600 /etc/bakata/host-agent-broker/pki/broker-client.key
# En estación CA: extfile revisado para hoja CA:false, digitalSignature, clientAuth.
openssl x509 -req -sha256 -in broker-client.csr -CA broker-ca.pem -CAkey broker-ca.key \
  -CAserial "$CA_SERIAL_FILE" -days "$LEAF_DAYS" -extfile "$LEAF_EXT" -out broker-client.pem
openssl verify -purpose sslclient -CAfile broker-ca.pem broker-client.pem
openssl x509 -in broker-client.pem -noout -subject -serial -dates -fingerprint -sha256
# Variante sin DP: preflight exacto de la ayuda/SINOPSIS, signer §1.2.
aws rolesanywhere create-trust-anchor --region us-east-1 --no-enabled \
  --no-crl-dp-revocation-enabled --name "$ANCHOR_NAME" --source "file://$D/anchor-source.json"
aws rolesanywhere get-trust-anchor --region us-east-1 --trust-anchor-id "$ANCHOR_ID"
```

**Cierre/verificación:** `anchor-source.json` = `CERTIFICATE_BUNDLE` y
`sourceData.x509CertificateData` con el PEM público; cotejar huella AWS vs. CA
offline, cadena y clave pública de CSR/hoja, CN único, serial, vigencia y
estado `enabled=false`. Hoja/CA públicas `0644` bajo padre root `0700`;
correspondencia con el [descriptor](../infra/host-agent/broker-base-signer.template.json).
**Rollback:** deshabilitar el anchor, no reusar serial; revocar hoja con CRL si
procede, cerrar emisores y drenar si hubo sesión. **STOP:** fallo de la ayuda
CLI/CRL según el signer, difusión de clave, divergencia de huella/ARN/CN o
anchor activo inesperadamente.

## 4. IAM del Host Agent y perfil Roles Anywhere

**Alcance/GO:** autorizar tres roles nuevos y trusts exactos, las políticas
base sin latch, perfil deshabilitado `bakata-host-agent-broker-bakata-prod-4gb`,
short session 900 s y `acceptRoleSessionName=false`. El broker lee un slot y
encadena a poller/executor; los destinos solo confían en su ARN exacto, sin
`aws:SourceAccount` en esa segunda pierna ni override de `SourceIdentity`.
El origen cuenta/anchor/CN permanece en el trust de Roles Anywhere.

```bash
# Extraer los documentos IAM puros de las propuestas; sustituir el ARN
# del anchor con readback firmado. Verificar diff antes de cada operación.
aws iam create-role --role-name BakataHostAgentBroker --max-session-duration 3600 \
  --assume-role-policy-document "file://$D/broker-trust.json"
aws iam put-role-policy --role-name BakataHostAgentBroker --policy-name HostBrokerOnly \
  --policy-document "file://$D/broker-base.json"
# Para r=BakataHostAgentPoller y BakataHostAgentExecutor: create si ausente;
# para migración autorizada, update del trust completo por rol, con perfil apagado.
aws iam create-role --role-name "$r" --max-session-duration 3600 --assume-role-policy-document "file://$D/$r.trust.json"
aws iam update-assume-role-policy --role-name "$r" --policy-document "file://$D/$r.trust.json"
aws iam put-role-policy --role-name "$r" --policy-name HostAgentBaseOnly --policy-document "file://$D/$r.base.json"
aws rolesanywhere create-profile --region us-east-1 \
  --name bakata-host-agent-broker-bakata-prod-4gb \
  --role-arns arn:aws:iam::765761474007:role/BakataHostAgentBroker \
  --duration-seconds 900 --no-accept-role-session-name --no-enabled
aws rolesanywhere get-profile --region us-east-1 --profile-id "$PROFILE_ID"
```

**Cierre/verificación:** readback de trust/inline/managed/boundary de los
tres roles y ARN/TTL del perfil. No habilitar hasta 5–7; las dos sustituciones
de trust no son transacción entre roles: exclusión y perfil deshabilitado
hasta comprobar ambas. Custodia root del descriptor `0600`, base en memoria,
pares por propósito, socket `AF_UNIX` con `SO_PEERCRED`, UID/GID exactos y sin
credenciales del broker para los clientes. **Rollback:** `disable-profile`,
`disable-trust-anchor`, denegar emisión/efecto y drenar sesiones ya emitidas;
restaurar políticas aprobadas por diff sin reintroducir ingreso lateral ni
roles por servicio. **STOP:** trust alternativo, emisor con latch/escritura
de datos, falta de ARN/huella autorizados o cambio concurrente.

## 5. IAM de Control: dispatcher, closeout, verificador y latch

**Alcance/GO:** aprobar el diff por rol, los sujetos broker/humano y pruebas
en sandbox efectivo. Conservar intake/ledger históricos y el verificador como
principal separado. No habilitar el `SendCommand` de staging-observe como
parte de host-pull. Si se querían leer invocaciones por un rol follow, IAM solo
permite `GetCommandInvocation` con `Resource:"*"` y región; el broker debe
retener la terna y permitir únicamente el comando, nodo y plugin fijados.

| Identidad/sesión | Contrato que debe quedar efectivo |
|---|---|
| Dispatcher ordinario / proyección pull | Rol de custodia existente, trust sin acceso directo de caller a credenciales amplias. Añadir lecturas versionadas de dossier/history/C15 y el scope mínimo pull: referencias del caso, slot exacto con CAS, aprobación/artefacto create-only con versión y verificación; no convertir el rol pull en emisor SSM. |
| Adaptador de recuperación | `BakataControlProductionCloseout` por el Deny del bucket: claim/eventos/blobs y C15 solo para CID15, create-only y AES256, lecturas fijadas, listado exacto; nunca ledger, latch/history **write**, recibos, IAM o SSM. El cierre ordinario conserva un camino separado para ledger; sustituir la vía directa SSO por el broker revisado. |
| Verificador | `BakataControlGen15VerifierObserver`, identidad solo lectura con los Allows efectivos necesarios (latch corriente/versionado, historial/evidencia/recibo/C15 según acto, ausencia exacta), boundary con techo Allow revisado y Deny de escrituras enumeradas, caso exacto, sujeto distinto y MFA verificable. El boundary propuesto solo con `Deny` no concede ninguna lectura basada en identidad. |
| **Sesión restringida de sucesión** | Dispatcher por broker exclusivo, 900 s, CID15/CID16 exactos: GET latch corriente y versión fijada, C15/grant/evidencia fijados y ausencia según llamadas reales, GET versión del intake CID16, PUT create-only de `dispatch-history/<CID16>.json`, PUT único del latch con `If-Match` presente, literal, no `*`, sin `If-None-Match`, AES256. Sin proyección slot, ledger, cierre, borrados ni SSM. Separar cliente escritor del dossier para evento de intento, sin exponer ninguna terna al caller. |
| **Sesión restringida de install del host** | Distinta de la anterior y de `operation`: solo GET/CAS de la clave exacta `observability/releases/production/dispatch-latch.json`, role `BakataHostAgentExecutor`, tags fijos `bakata:host=bakata-prod-4gb`, `bakata:service=stage`, `bakata:purpose=release-install-latch`, con `If-Match` no comodín, sin `If-None-Match`, AES256. Broker solo emite tras relectura de slot fijado, y el instalador liga L16/CID/nonce/digest y transiciona a `reconciliation-required` antes del efecto. IAM no valida JSON ni el ETag aprobado del caso: son puertas de la aplicación. |

**Bloqueos de renderizado/ejecución antes del change set:**

1. Las plantillas `bakata-gen15-{recovery-adapter,verifier-observer,succession}.proposed.json`
   con CID de 64 hex dan 86/86/88 caracteres de `RoleSessionName` (máximo 64).
   Sus políticas inline compactas dan 3523/2744/1802 caracteres, respectivamente
   (STS permite 2048 en total entre inline y ARN de managed session policies).
   Usar nombres deterministas acotados con CID completo en evidencia/política,
   y rediseñar políticas/intersecciones sin ampliar alcance. Medir además
   `PackedPolicySize` con tags reales. No truncar CID de los recursos.
2. Cotejar cada identidad, boundary, session policy y bucket/SCP con llamadas
   reales del SDK (incluidos `GetObjectVersion` de la admisión anterior,
   dossier, latch, C15 e historial de sucesión). Un Allow en session policy no
   crea un Allow de identidad. IAM no comprueba que el caller adjunte la
   policy. El broker construye la policy, conserva ternas, fijación de
   workflow/ref y MFA; probar el contexto real de MFA con SSO/OIDC, no confiar
   en el booleano del JSON. Revisar las claves de condición de S3 en la
   [referencia AWS](https://servicereference.us-east-1.amazonaws.com/v1/s3/s3.json):
   `ListBucketVersions` admite `s3:prefix`, `s3:max-keys` y `s3:delimiter`;
   `s3:key-marker`, `s3:version-id-marker` y `s3:start-after` del borrador no
   figuran en su lista. El cliente exclusivo rechaza esos parámetros y valida
   respuesta/ausencia; probar negativos de paginación y `403` real.
3. Preparar adaptador autenticado y cerca efectiva fuera del dossier; la CLI
   standalone bloquea. `release_host_pull.dispatch_host_pull` está invocado
   por tests; el job productivo existente es SSM. El recibo/admisión pull
   proyecta `verifying`, `deployment_verified=false`. El consumidor/escritor
   terminal `bakata-control-pull-dispatch-closeout-v1` solo está especificado
   en `infra/host-agent/README.md`; falta la integración operativa, incluido
   consumo por ledger/sucesión. No fabricar campos SSM ni usar el workflow
   histórico en lugar del adaptador pull.

**Comandos preparados (una ejecución por documento aprobado; no asumir roles
por CLI de operador):**

```bash
aws accessanalyzer validate-policy --region us-east-1 --policy-type IDENTITY_POLICY \
  --policy-document "file://$D/$r.identity.json"
aws iam get-role --role-name "$r"
aws iam list-role-policies --role-name "$r"
aws iam list-attached-role-policies --role-name "$r"
aws iam update-assume-role-policy --role-name "$r" --policy-document "file://$D/$r.trust-reviewed.json"
aws iam put-role-policy --role-name "$r" --policy-name "$POLICY_NAME" \
  --policy-document "file://$D/$r.identity.json"
# Secuencia separada para el verificador nuevo (fijar ARN de la primera respuesta).
aws iam create-policy --policy-name BakataGen15VerifierReadBoundary \
  --policy-document "file://$D/verifier-boundary.json"
aws iam create-role --role-name BakataControlGen15VerifierObserver --max-session-duration 3600 \
  --permissions-boundary "$VERIFIER_BOUNDARY_ARN" \
  --assume-role-policy-document "file://$D/verifier-trust.json"
aws iam put-role-policy --role-name BakataControlGen15VerifierObserver \
  --policy-name CaseEvidenceRead --policy-document "file://$D/verifier-identity.json"
```

**Cierre/verificación:** readbacks y diff de IAM, CloudTrail de emisión,
MFA/sujeto, tags/SourceIdentity, cuenta y resultado efectivo. Probar sin
policy, tag propósito falso, otro CID/host/operación, ETag viejo/`*`, sin
cifrado, ambas condiciones, no list/delete/recibo/ledger/SSM, y permisos
positivos mínimos, en objetos de sandbox. **Rollback:** bloquear brokers y
drenar antes de revertir cada trust/policy; no volver a una vía amplia activa.
**STOP:** cualquier bypass (incluida asunción directa), límites STS o
condiciones no validadas, falta de caso de prueba efectivo, falta de
adaptador/consumidor productivo o mezcla de roles.

## 6. Bucket: guards host-pull y excepción exacta para install

**Alcance/GO:** autorización de bucket separada, con política previa y
posterior por digest y propietario. Incorporar
[`bakata-host-agent-bucket-guards.approved.json`](../infra/iam/bakata-host-agent-bucket-guards.approved.json)
a la política real conservando guards de dispatch/closeout/receipt/ledger y
versioning/lifecycle. Completar exclusividad de `approvals/*` y `artifacts/*`
del publicador revisado, create-only/AES256, y slot CAS/AES256 (el bloque de
guards existente solo cierra algunas de esas restricciones). Probar A-0.

**La excepción de install es otro GO del mismo bloque.** Separar el Deny
extranjero de history (solo dispatcher) del de la clave única del latch:
permitir únicamente dispatcher o principal exacto executor con los tres
tags, mediante Deny independientes para principal ajeno, tags ausentes o
incorrectos del executor, falta de `If-Match` y presencia de `If-None-Match`
para executor. Retener los Deny generales de comodín, doble condicional,
cifrado y borrado. No añadir un Allow que pretenda vencer un Deny ni una
excepción para el broker, poller, cuenta completa o `dispatch-history/*`.
La sucesión 9 usa el dispatcher bajo los Deny existentes; esta excepción
queda para efecto de install, no para C15/reserva Gen16.

```bash
aws s3api get-bucket-policy --region us-east-1 --bucket "$B" --expected-bucket-owner "$A" --query Policy --output text > "$D/bucket-before.json"
aws accessanalyzer validate-policy --region us-east-1 --policy-type RESOURCE_POLICY \
  --validate-policy-resource-type AWS::S3::Bucket --policy-document "file://$D/bucket-reviewed.json"
diff -u "$D/bucket-before.canonical.json" "$D/bucket-reviewed.canonical.json"
aws s3api put-bucket-policy --region us-east-1 --bucket "$B" --expected-bucket-owner "$A" --policy "file://$D/bucket-reviewed.json"
aws s3api get-bucket-policy --region us-east-1 --bucket "$B" --expected-bucket-owner "$A"
```

**Cierre/verificación:** readback canónico idéntico al aprobado; negativos
de A-0/A-5 con evento/request ID y 0 versiones nuevas; probar escritor/tag
correcto vs. uno incorrecto por vez, history no disponible para executor,
latch bootstrap solo dispatcher, lifecycle intacto. Exigir trazabilidad de
eventos de datos S3 en sandbox antes de interpretar ausencia de eventos.
**Rollback:** deshabilitar entradas y drenar; reponer política anterior solo
con cambio inverso aprobado, readback y sin retirar protección de objetos
nuevos mientras puedan recibir escrituras. **STOP:** drift, cambio a Deny
histórico fuera del delta señalado, condición no soportada o falta de evidencia.

## 7. Paquete, unidades y A-12 de ensayo

**Alcance/GO:** A3/propietario autorizan primero sandbox desechable con cuenta,
host, bucket, artefacto, versiones y ventana propios y luego instalación
inerte en PROD por acto separado. Fijar SHA256 del helper oficial,
arquitectura/versión, hashes del paquete Host Agent y los auxiliares BPR/Control
de §2.1 del runbook. Preparar `boto3`/`cryptography` fijados para `/usr/bin/python3`,
UID/GID sin secundarios, locks compartidos preexistentes, política por release
bajo root, registro y ancla de 2, marker de modo provisionado y configs
`bakata-host-agent-broker-client-v1` en las rutas `credentials-{poller,executor,stage}.json`.
Renderizar descriptor root sustituyendo **solo** los dos ARN de readback de
3–4; instalarlo en `base_signer_config` de `broker.json`. Crear el marker
root `/etc/bakata/host-agent-broker/provisioned` dentro del mismo cambio
revisado. No instalar unit combinada ni encender `install@` por path/timer.

```bash
python3 scripts/bakata_hostagent_package.py build --repository-root . --source-commit "$SHA" --output "$D/host-agent.zip"
python3 scripts/bakata_hostagent_package.py verify --artifact "$D/host-agent.zip" \
  --manifest "$D/host-agent.zip.manifest.json" --sha256 "$PACKAGE_SHA256" --source-commit "$SHA"
python3 scripts/bakata_hostagent_package.py install --artifact "$D/host-agent.zip" \
  --manifest "$D/host-agent.zip.manifest.json" --sha256 "$PACKAGE_SHA256" --destdir "$STAGING" --verify-units
sha256sum -c "$D/helper.SHA256SUMS"
install -m 0755 -o root -g root "$D/aws_signing_helper" /usr/local/lib/bakata-host-agent/aws_signing_helper
# Instalar el enlace revisado /opt/bakata-host-agent, auxiliares, config/PKI
# y las siete units de abajo desde el árbol verificado (systemd/).
for unit in sts-broker.service sts-broker.socket poller@.service executor@.service signal@.path stage@.service install@.service; do
  install -m 0644 -o root -g root "$UNIT_TREE/bakata-host-agent-$unit" /etc/systemd/system/
  systemd-analyze verify "/etc/systemd/system/bakata-host-agent-$unit" || exit 1
done
systemctl daemon-reload
# Solo fase autorizada de arranque de sandbox; slot inicial idle/suspended.
aws rolesanywhere enable-trust-anchor --region us-east-1 --trust-anchor-id "$ANCHOR_ID"
aws rolesanywhere enable-profile --region us-east-1 --profile-id "$PROFILE_ID"
systemctl start bakata-host-agent-sts-broker.socket
systemctl start "bakata-host-agent-signal@$I.path"
systemctl start "bakata-host-agent-poller@$I.service"
```

**Cierre/verificación:** `systemd-analyze verify`/`security`, `systemctl cat`,
`namei -l`, `stat`, identidades/capacidades/ReadWritePaths efectivos y
negativos de lectura cruzada; socket público por modo pero peer autorizado
por credenciales del kernel. En sandbox: A-0, A-2/A-5 reales, A-11 de
revocación+propagación/drenaje, A-12 completo del signer §§2.1–2.6 con
broker único, `observe → stage → observe`, y ensayo extra de install,
rollback y rescate independiente con dos releases exactas. Antes de enmascarar
incluso en sandbox, comprobar vía de recuperación externa; recoger el PASS
de A-2 durante A-12. Los negativos SSM de A-5 quedan fuera de la ventana
de cero eventos. **Rollback:** parar primero `.path`, poller/stage/install y
executor; cerrar socket/servicio, detener emisión, drenar y volver al enlace
anterior verificado, conservando high-water, claims, journal y custodia.
`bakata_hostagent_package.py rollback --destdir "$STAGING" --target "$STAGED_PACKAGE"`
solo para instalación inerte; nunca borra estado PROD. **STOP:** verificación
systemd omitida, helper/binding divergente, fallback SSO/SSM/IMDS o ensayo
de rescate no acreditado. Mantener SSM PROD sin enmascarar.

## 8. Gen15: baseline, claim y cercado del epoch

**Alcance/GO:** autorización separada para la decisión de base, `claim.json`
firmado de CID15 y cierre/drain de emisores. Propietario acepta expresamente el
riesgo de efecto histórico no observado y el claim único no supersedible.
Verificador distinto de propietario, requester, custodios, implementadores y
revisores del caso. Regla: congelar entradas antes del claim; formalizar el
evento fence solo **después** de cerrar y drenar todo. Nada de CAS del latch.

**Comandos preparados:** este es el argv de `scripts/bakata_ops_recovery.py`,
a pasar a `main(argv, closeout_client=…, pinned_keys=…, approval_verifier=…)`
desde el adaptador revisado de 5; standalone devuelve 2. Usar argumentos de
firma desde expediente protegido, sin volcar la línea de invocación a logs.

```text
status --correlation-id ⟨CID15⟩
claim --epoch ⟨e⟩ --owner-id ⟨UUID⟩ --owner-key-id ⟨key_id⟩ --owner-fingerprint ⟨raw-sha256⟩ --owner-signature-b64 ⟨firma⟩ --owner-signed-at ⟨UTC⟩ --clock-anchor-source ⟨origen AWS⟩ --clock-anchor-request-id ⟨requestId⟩ --clock-anchor-digest ⟨sha256⟩ --clock-anchor-observed-at ⟨UTC⟩ --coi ⟨coi.json⟩
fence --case ⟨case.json⟩ --command-id ⟨L15.command_id⟩ --command-status Failed --epoch ⟨e⟩ --control-evidence ⟨sobre.json⟩ --control-closed-by ⟨subject⟩ --control-session-arn ⟨ARN⟩ --control-policy-fingerprint ⟨sha256⟩ --host-evidence ⟨sobre.json⟩ --host-closed-by ⟨subject⟩ --host-session-arn ⟨ARN⟩ --host-policy-fingerprint ⟨sha256⟩
verify-current-state --case ⟨case.json⟩ --baseline-decision ⟨baseline-v2.json⟩ --current-evidence ⟨cut-v2.json⟩ --entries ⟨entries.json⟩ --verifier-id ⟨UUID⟩
```

**Cerraduras a ensayar y revisar antes de `fence`:**

| Dominio | Aplicación preparada y evidencia de drenaje |
|---|---|
| Control/SSM y admin | Cerrar opt-in, emisores directo/encadenado, humanos y break-glass, STS/PKI y delegaciones, `StartSession`/resume/State Manager, jobs y aceptaciones previas. Adjuntar Deny de epoch diffeado sobre emisores y sesiones vigentes (verbo `aws iam put-role-policy` de 5 para roles identificados), completar perímetro para demás principales. Verificar `list-commands --instance-id "$NODE"`, `list-command-invocations --command-id "$COMMAND15"` y asociaciones/sesiones, más auditoría de aceptación y de revocación. Una cancelación o el vencimiento no demuestran drenaje. |
| Pull | `SlotProjection.write_state("suspended", previous=…, host_epoch=…, sequence=…, now=…)` con epoch/secuencia crecientes, o evidencia positiva de que jamás hubo escritor, receptor ni entrega. El slot vacío observado no basta. Detener y reconciliar claims pendientes y sesiones viejas incluso con ACK perdido, cerrar nuevas entradas. |
| Host | Barrera durable cargada antes de habilitar entradas, cerrada al boot si no verifica el epoch. Parar entradas Host Agent/SSM y otros automatismos capaces de efecto bajo las rutas autorizadas; conciliar SSH/consola, timers, hijos, workers, restore, backup y colas. `systemctl list-jobs`, `systemctl list-timers --all`, `readlink -e /srv/bakata/current`, journal, montajes y `flock`/lease/marcadores acreditados. SSM puede quedar instalado/online si el perímetro demuestra cero autoridad de efecto; sin Roles Anywhere/PKI/canal independiente acreditado no atribuir independencia a una observación que viajó por SSM. |
| Publicador y cierre | Deny de identidad **permanente** al publicador, también a sus sesiones, sobre `observability/releases/production/receipts/<CID15>.json`. Mantener separado del bucket y de la futura apertura Gen16. Drenar las fases posteriores a soltar el lock, multipart/colas/PUT iniciados y escritores ordinarios de closeout/ledger/advance/reserve; solo queda la sesión del caso. |

**Cierre/verificación:** decisión `baseline=irreconstructible` v2 del
propietario y firma del verificador con los cinco blobs autenticados
(`historical-admission`, `historical-preflight`, `historical-run-files`,
`historical-host-baseline`, `historical-backup-catalog`), todos no-PASS por
versión/digest/origen/intervalo/motivo. Una muestra posterior es solo
`posterior-non-baseline`; no rehacer la admisión v1. Firmar claim v2 sobre
autorización + L15, reloj AWS-side y COI. Cercar con observaciones Ed25519
que liguen dominio, epoch, `closed_by`, `session_arn`, huella de policy y hash.
Persistir desafío CSPRNG, `t_corte` posterior al drenaje y a las tres anclas,
manifiesto de corte y PASS conjunto: SSM terminal, identidad/quiescencia,
Gen14 real en `current`/journal/montajes/runtime, sin restos Gen15, policy y
backup/restore/timers, ausencia versionada y ledger cuyo último éxito sea
Gen14. **Rollback:** sostener barrera y claim inmutables, reconciliar por
versión; relevo solo con revocación, drenaje y epoch mayor auditado, nunca
TTL/reapertura. **STOP:** fuente histórica recuperable, indicio positivo de
efecto o contradicción (volver al examen PNE ordinario), terminalidad,
reconciliación o exclusión FAIL/INCIERTO.

## 9. Gen16: C15, staging separado, admisión y CAS

Cada fila es un acto GO específico, con el epoch de 8 continuo. El operador
adjunta argv/llamada al adaptador autenticado y evidencia al acta. Una nueva
firma no corrige evidencia insuficiente de estado actual.

| Acto y autorización exacta | Comando preparado / secuencia | Cierre, verificación y STOP/rollback |
|---|---|---|
| **9a C15**: propietario y verificador distintos firman el mismo payload y autorizan solo el cierre de fallo y evento en CID15. | `close-insufficient-evidence --case ⟨case.json⟩ --owner-approval ⟨owner.json⟩ --verifier-approval ⟨verifier.json⟩ --failure-reason ⟨razón-canónica⟩`, por el adaptador. Revalidar corte inmediatamente antes. | Único `dispatch-closeout/<CID15>.json`, `If-None-Match: *`/AES256, `failed-insufficient-evidence`, `FAILED`, `INSUFFICIENT`, `historical_no_effect=not-established`, `execution_authorized=false`; pines C15 y `released-after-insufficient-evidence`. Sin recibo ni ledger. Ante conflicto/ACK perdido releer; no borrar/recrear. C15 no es el grant. |
| **9b Stage + intake CID16**: autorizar solo materializar candidato exacto en staging y crear intake, sin switch. | Proyección de `release.stage` por `release_host_pull.dispatch_host_pull` del adaptador protegido, con aprobación Ed25519 exacta, `operation_id`/nonce de stage distintos de install y permiso del epoch limitado a ese staging. Ejecutar `systemctl start "bakata-host-agent-stage@$I.service"` si ese arranque está autorizado. Intake `requests/<CID16>.json` exclusivamente por el publicador de intake autorizado, create-only, versión/hash. Cerrar y drenar esa excepción después. | `current` Gen14 intacto, stage auténtico, preflight exacto, mismo candidato/bindings, manifiesto `revalidation` posterior, histórico C15 y corte aún válidos. Si `compare`/preflight no tiene productor pull autenticado compatible, STOP; no llamar el documento SSM de staging. Ante fallo, suspender slot, reconciliar residuos por autorización de staging; no seguir al CAS. |
| **9c Grant**: autorización dual sobre plan único y `transport=host-pull`; no SSM alternativo ni efecto de tienda. | `prepare-extraordinary-reservation --case ⟨case.json⟩ --reservation ⟨unsigned.json⟩` emite nonce CSPRNG y blob mint antes de firmas. `RecoveryCoordinator.grant_extraordinary_reservation(pin, reservation=…, owner_approval=…, verifier_approval=…, revalidation_manifest=…, now=…)` por adaptador (no hay subcomando de grant). | Grant create-only `extraordinary-reservation.json` y evento `extraordinary-reservation-committed`. Liga L15, C15, baseline, ambos manifiestos, ventana/epoch/desafío, CID16/nonce/run/attempt nuevos, intake, preflight y pines CI/BPR/artefacto. Vencimiento frena uso, no libera el caso. Compromiso distinto/conflicto: STOP y reconciliar, no editar. |
| **9d CAS material**: propietario autoriza **un** intento `If-Match` al ETag literal de L15 y admisión v2 create-only de CID16, con un dispatcher del caso. | `RecoveryCoordinator.deliver_extraordinary_successor(pin, dispatcher=…, correlation_id=CID16, version_id=INTAKE_VERSION, request_sha256=INTAKE_SHA, run_id=RUN, run_attempt=ATTEMPT, now=…, alert="none", preflight=…)`. Clientes con `retries={"total_max_attempts":1}`; la barrera externa cubre revisión de grant → admisión → evento consumido → PUT; S3 no condiciona un objeto por otro. No usar `successor` de PNE ni `s3api put-object` directo. | Orden durable: admisión `dispatch-history/<CID16>.json` v2 → `extraordinary-reserve-attempted` → único CAS → `extraordinary-reserved`. L16 `reserved`, gen16, `command_id=null`, `execution_authorized=false`; verificar versión/ETag/checksum nuevos, mismos pines/nonce firmados y L15 byte a byte por versión. Ante 409/412/timeout/ACK perdido, solo confirmar por lectura y, si corresponde, reconciliar el evento; sin segundo CAS, ETag refrescado, reutilización de CID/grant, reset a L15 ni salto a Gen17. |

**Firmas y verificación transversal:** para C15 y grant, usar los cuatro
propósitos específicos de [Gen16 §2](bakata-gen16-extraordinary-succession.md#2-doble-aprobación-ed25519-coordinación-con-a1).
`owner.signer_id` coincide con la autorización del claim en ambos actos;
vigencia y revocación se cotejan al firmar y al verificar. Guardar versiones,
digests y pruebas de frontera con pérdida de ACK. L16 confirmada sigue sin
facultad de despacho.

## 10. Activación pull PROD: deploy, rollback y closeout

**Alcance/GO:** autorización de efecto distinta de 9d, fijando L16 y su
admisión, epoch vigente, SHA/CI/BPR, stage verificado, operación y ventana de
install; aprobar rollback al último verificado, plan de backup/restore y
closeout independiente. Exigir A-0…A-12 de sandbox aplicables, gates sobre
instalación/barrera/closeout efectivos y vía de rescate independiente de SSM.
No abrir SSM de emergencia ni restaurar datos implícitamente.

**Comandos preparados / orden:**

1. Adaptador protegido: verificar el evento durable `extraordinary-reserved`
   y confirmar **corriente** L16 y admisión, con pines del caso, corte/
   revalidación, alerta `none`, epoch y stage. El gate de emisión posterior
   a CAS debe implementarse y acreditarse: `require_extraordinary_successor`
   es **pre-CAS** y exige grant sin consumir. Excluir las demás entradas. Pasar
   `dispatch_input=True`, `bco_dispatch_enabled="true"`, `send=None`,
   `operation_type=RELEASE_INSTALL` a `release_host_pull.dispatch_host_pull`
   con `install_pins` de `generation`, `nonce` y único `request_sha256`, y la
   aprobación externa exacta (publicada create-only y releída por versión);
   CAS de `ready` del slot después de verificarla.
2. Desde canal independiente autorizado, `systemctl start
   "bakata-host-agent-install@$I.service"` una vez. Verificar claim propio y
   solo una ejecución; sesión etiquetada CAS lleva latch a
   `reconciliation-required` antes del efecto bajo lock y journal. Recoger
   `journalctl -u "bakata-host-agent-install@$I.service" --since "$T_OPEN"`,
   `readlink -e /srv/bakata/current`, montajes/runtime e indicadores tienda
   en observación independiente; cotejar backup/restore y ausencia de cambio
   comercial. Admitir recibo fijado e instalación autenticada; `verifying`
   sigue sin equivaler a éxito.
3. Adaptador **pendiente** de closeout de 5: verificar L16 y versión posterior
   corriente (ambas fijadas), slot/aprobación/claim/recibo de install,
   post-swap independiente y recibo real `succeeded` de la operación. Crea
   una vez `dispatch-closeout/<CID16>.json` con esquema pull, AES256 y
   `If-None-Match: *`; proyectar al ledger solo `succeeded-verified` y
   reconciliar cierre presente/ledger ausente antes de liberar cola. Este
   paso requiere interfaz productiva revisada: no hay CLI de cierre pull
   disponible en este SHA.

**Cierre/verificación:** versiones/digests de cada escritura y pines de
marcas de efecto, PASS independiente de salud, runtime y closeout/ledger.
**Rollback autorizado:** suspender slot por CAS y bloquear nuevas emisiones,
preservar recibos y consulta del canal. Si hay transacción interrumpida, usar
`scripts/bakata_prod_release_executor.py:recover(current=…, journal=…, smoke=…,
runtime_apply=…, lock_factory=…, marker=…)` mediante el adaptador de rescate
autorizado (§5.1 de Control), con identidad/digest del release previo y política
por release. `recover()` no revierte un journal `succeeded`: para un deploy
ya cerrado, se requiere una operación de rollback autorizada y fijada aparte,
no un reset de L16. Probar puntero, mounts, salud y terminal `rolled-back`;
si no verificable, dejar `reconciliation-required`. Restaurar datos solo con
autorización adicional y receipt de restore drill. **STOP:** desviación de candidato/estado, ACK
ambiguo, guardas o cierre sin acreditar, fallo de salud; reconciliar antes de
cualquier arranque adicional y no registrar éxito por el rollback.

## 11. A-12 final: parada/enmascarado de SSM PROD

**Alcance/GO:** último acto, firmado **después** de verificar recuperación por
canal independiente, rollback ensayado, install/closeout/ledger, y capacidad
de reponer SSM desde acceso fuera de SSM. Autorizar la unidad real de SSM
resuelta por `systemctl list-unit-files '*ssm*'` (incluida variante Snap si
aplica), ventana UTC, negativos fuera del intervalo, y criterios de rescate.
No desregistrar el nodo ni quitar roles o documentos de emergencia.

```bash
# Ejecutar por el canal independiente probado, no dentro de una sesión SSM.
systemctl stop "$SSM_UNIT"
systemctl mask "$SSM_UNIT"
date -u +%FT%TZ                         # registrar T_MASK validado
systemctl is-active "$SSM_UNIT"         # inactive; el código no-cero es esperado
systemctl is-enabled "$SSM_UNIT"        # masked; comprobar texto y estado
systemctl is-active "bakata-host-agent-signal@$I.path" "bakata-host-agent-poller@$I.service"
# Desde consultor de solo lectura separado del host, después de T_CLOSE.
python3 infra/host-agent/host_agent_a12.py --account 765761474007 --region us-east-1 \
  --page-size 50 --t-mask "$T_MASK" --t-close "$T_CLOSE" --scope "$D/a12-scope.json"
```

**Cierre/verificación:** prueba explícita de credenciales SSM/SSO inaccesibles
a los servicios, IAM solo por broker (TTL ≤900 s), `inactive`+`masked` toda
la ventana, esperar **>900 s** y ≥2 ciclos previos del poller, reloj ±5 s,
entrega `observe` separada con señal `.path` real, 1 claim/1 recibo/1 ejecución
en ≤180 s a claim, cero replay. CloudTrail `ssm.amazonaws.com` y
`ssmmessages.amazonaws.com` completas con `NextToken` agotado, 0 eventos
atribuibles y 0 sin clasificar, dos exportaciones consecutivas iguales
separadas 300 s (hasta cinco), alcance/exclusiones aprobados. Firmar informe
A-12 y adjuntar rollback de rescate y medición 7/30 días por separado. Si el
alcance real incluye broker/base y roles históricos del nodo, incluirlos en
la atribución; no omitir eventos de mantenimiento. **Rollback:** suspender
pull, drenar; mediante acceso independiente y GO de contingencia,
`systemctl unmask "$SSM_UNIT"` y `systemctl start "$SSM_UNIT"`, verificar
estado/nodo y mantener cerrada la autoridad de `SendCommand` hasta decisión
separada. **STOP:** dependencia de SSM, fallo del canal independiente,
reinicio del agente, evento dentro de ventana o exportación incompleta; no
declarar acreditación. Un A-12 de sandbox puede comprobar install con SSM
enmascarado; este acto final PROD no retrofecha el enmascarado al deploy.

## Decisiones del propietario pendientes

Ratificar por escrito los acuerdos offline antes del GO correspondiente.
Para los D agrupados, el alcance cotejable es la
[tabla del broker](../infra/host-agent/README.md#broker-and-live-pki);
pedir a Sol MAX/A1 que confirmen el desglose con el diseño de referencia.

| ID | Recomendación mínima | Bloque |
|---|---|---|
| D-E1 | Firma del propietario en toda aprobación que puede crear un claim nuevo; claim/C15/grant Gen16 con propósitos aparte. | 2, 8–10 |
| D-E2 | Custodia hardware/offline titular; ningún delegado implícito; respaldo sellado y umbral solo por acta. | 2 |
| D-E3 | Verificador humano independiente, UUID inmutable y rol lectura separado; nuevo `key_id` al reemplazarlo. Identidad de observador fijada y auditable. | 2, 5 |
| D-E4 | No exigir una clave `host-identity` exportable para este GO; si se requiere firma de host, acto separado de custodia root/no exportable y re-acreditación. No confundir recibo IAM con atestación independiente. | 2, 7 |
| D-E5 | Congelar esquemas canónicos, bytes, `key_id`, dominios y vectores de la implementación vigente (incluida proyección firmada de tiempo/secuencia). | 2, 8 |
| D-E6 | Registro/ancla fuera de banda, floor durable, vigencia y revocación fail-closed ante efecto nuevo (incluso firma previa); preservar evidencia histórica identificada como tal. Fijar plazos y custodios. | 2 |
| D-E7 | Mantener Ed25519 y PKI AWS separados en claves, roles, ceremonias y revocación. | 2–4 |
| D-1 | Ratificar broker Unix único; sin segundo emisor en servicios. | 4, 7 |
| D-2 | Fijar allowlist peer del kernel y UID/GID efectivos; probar no autorizados. | 4, 7 |
| D-3 | Separar poller/ejecutor/stage root y su custodia, sin grupos suplementarios. | 4, 7 |
| D-4 | Ratificar rol/CN/anchor/perfil únicos, nombres reales y origen verificable de ARN. | 3–4 |
| D-5 | Sin `ExternalId` ni boundary opcional para broker host en baseline; ratificar trust/Policy exactos. La boundary del verificador de Control es independiente. | 4–5 |
| D-6 | Ratificar matriz de solicitudes cerrada; el caller no entrega políticas. | 4, 7 |
| D-7 | Fijar pines y relectura del slot por broker antes de estrechar. | 4, 7 |
| D-8 | Desacoplar par base y pares por operación/propósito; sin acceso cruzado. | 4, 7 |
| D-9 | Elegir retención y reconciliación durable del ledger single-flight; ninguna liberación por tiempo. | 4, 7 |
| D-10 | Respuesta del socket solo metadata, pares exclusivamente en custodia validada. | 4, 7 |
| D-11 | Fijar capacidad/compacción, límites de tasa/presupuesto/ventana y quién resuelve `pending`/`uncertain` antes de otra emisión. | 4, 7 |
| D-12 | Diseño cerrado offline: `SourceIdentity` heredada, sin override, origen en trust base. Falta prueba AWS/CloudTrail. | 4, 7 |
| D-13 | Aceptar CA propia, hoja broker, terna base en memoria y revocación/drenaje de la ventana (900 s no basta por sí solo). | 3–4 |
| D-14 | Bloquear legacy en modo provisionado, probar ausencia de fallback. | 7 |
| D-15 | Ratificar root/stage dentro de frontera trusted; capacidades/paths efectivos verificados. | 7 |
| D-16 | Exigir AC-30…32, A-0/A-2/A-5/A-11/A-12 efectivos con evidencia del sandbox. | 5–7, 11 |
| D-17 | Aprobar custodia del descriptor/ARN y orden de migración, perfil apagado hasta verificar todos los trusts/guards. | 3–7 |
| D-18 | Ratificar barreras de tiempo/epoch, reloj y rechazo de replay tras reboot. | 7–11 |

**Próxima decisión:** aprobar exclusivamente remediación de los gates de
integración de 2/5/6 y, separadamente, protección del entorno de 1 y el
sandbox de 3–7. Para Gen16 conservar `record-only` en el flujo SSM histórico;
fijar `host-pull` como único transporte propuesto, y obtener los GO de 8,
9a–d, 10 y 11 en ese orden. No reabrir el portal ni habilitar despacho por
defecto mediante este plan.
