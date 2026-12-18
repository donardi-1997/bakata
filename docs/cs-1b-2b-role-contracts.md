# CS-1B-2b — Contratos definitivos de `BakataHostAgentPoller` y `BakataHostAgentExecutor`

Estado: **preparación offline (propuesta). No autoriza ni ejecuta mutaciones.**
Cuenta `765761474007`, región `us-east-1`, host `bakata-prod-4gb`.
Este CS produce **solo este documento**: no crea roles, no modifica el bucket,
no toca Roles Anywhere, IAM de Control ni el host. La creación de los dos roles
queda delimitada en §6 y exige la autorización escrita del propietario sobre el
SHA exacto de este documento con Full CI verde (🔒).

## 0. Alcance, fuentes y supersesión

Diseño reutilizado **exclusivamente** de lo existente (sin permisos nuevos):

| Fuente | Qué se reutiliza |
|---|---|
| `infra/host-agent/bakata-host-agent-broker.proposed.json` (`activation:false`) | Trusts destino solo-broker, addendum latch del ejecutor, lista `prohibited` |
| `infra/iam/bakata-host-agent-identity.proposed.json` (`activation:false`) | Políticas inline de poller/ejecutor y contratos de sesión |
| `infra/host-agent/host_agent_session_policy.py` | Generación y validación de la sesión exacta por operación |
| `infra/host-agent/host_agent_slot.py`, `host_agent_claim.py`, `host_agent_receipt.py`, `host_agent_install.py` | Necesidades S3 reales del código (lecturas y escrituras) |
| `infra/host-agent/host_agent_iam.py`, `host_agent_sts_broker.py` | Validadores offline de ambos contratos |
| `infra/ops-control/storage-template.json` (revisión del candidato `14be6b07`, solo lectura) | Deny guards de bucket del prefijo y del latch |
| `docs/host-agent-operations-runbook.md`, `docs/bakata-prod-dispatch-latch.md` | Operación, unidades y disciplina del latch |
| `docs/block-1b-change-sets.md`, `docs/accreditation-window-plan.md` (§4, D-12) | Marco de Change Set, nombres de política y decisiones D |

**Supersesión (solo roles destino):** para `BakataHostAgentPoller` y
`BakataHostAgentExecutor` este contrato adopta el trust **solo-broker** de
`bakata-host-agent-broker.proposed.json` (`destination_roles`), que supersede
los trusts/perfiles por servicio de Roles Anywhere de
`bakata-host-agent-identity.proposed.json`; ese fichero aprobado/propuesto
**no se modifica**. El origen Roles Anywhere (cuenta, CN y anchor exactos)
permanece **solo** en el trust de `BakataHostAgentBroker` (CS-1B-3).

Datos fijos:

| Dato | Valor |
|---|---|
| Cuenta / región | `765761474007` / `us-east-1` |
| Bucket | `bakata-control-storage-packagebucket-e2v3ayi3y7c3` |
| Prefijo del host | `observability/host-agent/bakata-prod-4gb/` |
| Clave del latch | `observability/releases/production/dispatch-latch.json` |
| `${BROKER_ROLE_ARN}` | `arn:aws:iam::765761474007:role/BakataHostAgentBroker` |
| `${POLLER_ROLE_ARN}` | `arn:aws:iam::765761474007:role/BakataHostAgentPoller` |
| `${EXECUTOR_ROLE_ARN}` | `arn:aws:iam::765761474007:role/BakataHostAgentExecutor` |

Convención: `🔒` exige autorización escrita del propietario sobre un SHA exacto
con Full CI verde; `<...>` es un placeholder que solo se rellena en la ventana
autorizada.

## 1. Trust definitivo (ambos roles destino)

Idéntico documento para `BakataHostAgentPoller` y `BakataHostAgentExecutor`,
cada uno en su propio rol:

```json
{"Version": "2012-10-17", "Statement": [{
  "Sid": "OnlyHostAgentBrokerAssume", "Effect": "Allow",
  "Principal": {"AWS": "arn:aws:iam::765761474007:role/BakataHostAgentBroker"},
  "Action": ["sts:AssumeRole", "sts:TagSession", "sts:SetSourceIdentity"],
  "Condition": {"ArnEquals": {
    "aws:PrincipalArn": "arn:aws:iam::765761474007:role/BakataHostAgentBroker"}}}]}
```

Reglas que fija este trust:

- **Único principal:** el rol `BakataHostAgentBroker`. Se prohíben
  `rolesanywhere.amazonaws.com`, `ssm.amazonaws.com`, SSO, `Federated`,
  `BakataProdSSMRole`, `aws:userid`/`mi-00a0a0f9c8820db5c` y cualquier wildcard
  de principal.
- **`ArnEquals` exacto** sobre `aws:PrincipalArn` igual a `${BROKER_ROLE_ARN}`
  (defensa en profundidad junto al `Principal`).
- **Sin `aws:SourceAccount`** en esta pierna: es una clave de principal de
  servicio y no aplica al encadenado desde un rol; la cuenta/anchor/CN de
  origen ya se exigen en el trust del broker (D-12 / BROKER-D12).
- **Sin `aws:SourceArn`** en los destinos: el anchor no es el emisor de esta
  asunción.
- **Acciones exactas** `sts:AssumeRole`, `sts:TagSession`,
  `sts:SetSourceIdentity`: tagging y propagación de la identidad heredada (ver
  §4); no amplían ningún permiso S3.
- `MaxSessionDuration` del rol **3600 s** (mínimo/defecto de IAM; 900 s no se
  puede crear). El TTL efectivo de **900 s** lo fija el broker
  (`DURATION_SECONDS`/`TTL_SECONDS`) en la sesión encadenada.
- Cualquier otro principal (incluido el propio poller, el ejecutor, una
  identidad SSM o federada) recibe `AccessDenied` del trust: un trust no
  concede permisos, solo limita quién puede asumir.

## 2. Política de permisos definitiva por rol

Todas las condiciones `StringEquals` incluyen
`s3:ResourceAccount: "765761474007"`; el código usa además
`ExpectedBucketOwner=765761474007` en cada lectura/escritura.

### 2.1 `BakataHostAgentPoller` — solo lectura del slot exacto

Política inline `HostAgentBaseOnly` (única sentencia):

```json
{"Version": "2012-10-17", "Statement": [{
  "Sid": "ReadExactSlotOnly", "Effect": "Allow", "Action": "s3:GetObject",
  "Resource": "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/host-agent/bakata-prod-4gb/slot.json",
  "Condition": {"StringEquals": {"s3:ResourceAccount": "765761474007"}}}]}
```

Sesión del poller (`host_agent_iam.render_poller_session`): la **misma**
sentencia única; no hay nada que estrechar.

| Recurso | Acción | Condición | Quién la usa |
|---|---|---|---|
| `.../bakata-prod-4gb/slot.json` | `s3:GetObject` | `s3:ResourceAccount` | `host_agent_slot.SlotReader.read` (`get_object`) |

**No permite:** `s3:PutObject` en ningún recurso (ni claims, ni recibos, ni
slot); `s3:GetObjectVersion` de approvals/artifacts; lectura de claims o
recibos; `s3:List*`, `s3:Delete*`, `s3:CopyObject`; ningún `sts:*` en la
política de identidad o sesión (no puede asumir el ejecutor ni ningún otro
rol); latch, closeout, ledger, backup, otro host u otro prefijo; `ssm:*`,
`iam:*`, `kms:*`.

### 2.2 `BakataHostAgentExecutor` — política base de identidad

Política inline `HostAgentBaseOnly`, siete sentencias exactas:

```json
{"Version": "2012-10-17", "Statement": [
 {"Sid": "ReadExactSlot", "Effect": "Allow", "Action": "s3:GetObject",
  "Resource": "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/host-agent/bakata-prod-4gb/slot.json",
  "Condition": {"StringEquals": {"s3:ResourceAccount": "765761474007"}}},
 {"Sid": "ReadPinnedApprovalVersions", "Effect": "Allow", "Action": "s3:GetObjectVersion",
  "Resource": "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/host-agent/bakata-prod-4gb/approvals/*",
  "Condition": {"StringEquals": {"s3:ResourceAccount": "765761474007"}}},
 {"Sid": "ReadPinnedArtifactVersions", "Effect": "Allow", "Action": "s3:GetObjectVersion",
  "Resource": "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/host-agent/bakata-prod-4gb/artifacts/*",
  "Condition": {"StringEquals": {"s3:ResourceAccount": "765761474007"}}},
 {"Sid": "ReadOwnPrefixClaims", "Effect": "Allow", "Action": "s3:GetObject",
  "Resource": "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/host-agent/bakata-prod-4gb/claims/*",
  "Condition": {"StringEquals": {"s3:ResourceAccount": "765761474007"}}},
 {"Sid": "CreatePrefixClaim", "Effect": "Allow", "Action": "s3:PutObject",
  "Resource": "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/host-agent/bakata-prod-4gb/claims/*",
  "Condition": {"StringEquals": {"s3:ResourceAccount": "765761474007",
    "s3:if-none-match": "*", "s3:x-amz-server-side-encryption": "AES256"}}},
 {"Sid": "ReadOwnPrefixReceipts", "Effect": "Allow", "Action": "s3:GetObject",
  "Resource": "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/host-agent/bakata-prod-4gb/receipts/*",
  "Condition": {"StringEquals": {"s3:ResourceAccount": "765761474007"}}},
 {"Sid": "CreatePrefixReceipt", "Effect": "Allow", "Action": "s3:PutObject",
  "Resource": "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/host-agent/bakata-prod-4gb/receipts/*",
  "Condition": {"StringEquals": {"s3:ResourceAccount": "765761474007",
    "s3:if-none-match": "*", "s3:x-amz-server-side-encryption": "AES256"}}}]}
```

| Recurso | Acción | Condición | Quién la usa |
|---|---|---|---|
| slot exacto | `GetObject` | `s3:ResourceAccount` | `SlotReader.read` |
| `approvals/*` | `GetObjectVersion` | `s3:ResourceAccount` | `ApprovalReader.read` (`VersionId` fijado) |
| `artifacts/*` | `GetObjectVersion` | `s3:ResourceAccount` | `host_agent_stage` (`get_object` con `VersionId`) |
| `claims/*` | `GetObject` | `s3:ResourceAccount` | `ClaimStore.read` |
| `claims/*` | `PutObject` | `if-none-match=*`, `AES256` | `ClaimStore.claim` |
| `receipts/*` | `GetObject` | `s3:ResourceAccount` | `ReceiptStore.read` |
| `receipts/*` | `PutObject` | `if-none-match=*`, `AES256` | `ReceiptStore.publish` |

Esta política es el **máximo del prefijo** del host, no un permiso por
operación: la sesión (§2.3) la estrecha siempre.

### 2.3 `BakataHostAgentExecutor` — sesión estrechada por operación

`host_agent_session_policy.build_session_policy` genera, para la operación ya
leída del slot, exactamente tres sentencias agrupadas (límite STS de 2048
bytes; las políticas legítimas de observe/stage miden 1608/1793 bytes):

```json
{"Version": "2012-10-17", "Statement": [
 {"Sid": "ReadExactObjects", "Effect": "Allow", "Action": "s3:GetObject",
  "Resource": [".../slot.json", ".../claims/${operation_id}.json", ".../receipts/${operation_id}.json"],
  "Condition": {"StringEquals": {"s3:ResourceAccount": "765761474007"}}},
 {"Sid": "ReadPinnedObjectVersions", "Effect": "Allow", "Action": "s3:GetObjectVersion",
  "Resource": [".../approvals/${operation_id}.json", ".../artifacts/${artifact_digest}.zip"],
  "Condition": {"StringEquals": {"s3:ResourceAccount": "765761474007"}}},
 {"Sid": "CreateExactClaimReceipt", "Effect": "Allow", "Action": "s3:PutObject",
  "Resource": [".../claims/${operation_id}.json", ".../receipts/${operation_id}.json"],
  "Condition": {"StringEquals": {"s3:ResourceAccount": "765761474007",
    "s3:if-none-match": "*", "s3:x-amz-server-side-encryption": "AES256"}}}]}
```

Recursos exactos por tipo de operación (`_operation_parts`):

| Operación | `approvals/` | `artifacts/` | claim/recibo |
|---|---|---|---|
| `observe` | `<operation_id>.json` | ninguno | `<operation_id>.json` exactos |
| `release.stage` | `<operation_id>.json` | `<composite_digest>.zip` fijado por parámetros | `<operation_id>.json` exactos |
| `release.install` | `<operation_id>.json` | **ninguno** (el instalador privilegiado fijo tiene su propia identidad) | `<operation_id>.json` exactos |

La sesión **nunca** contiene: otro `operation_id`, `*` en acción o recurso,
`List*`, `Delete*`, `CopyObject`, otro host u otro prefijo. Es válida solo si
cada sentencia está cubierta por la política de identidad (acción, recurso y
condición idénticas; `assert_policy_within_identity`) y si el JSON canónico es
< 2048 bytes; si el proveedor no puede imponerla, el runtime falla cerrado
(`SessionPolicyUnavailable`) y **no** cae a un cliente más amplio.

### 2.4 `BakataHostAgentExecutor` — addendum latch de instalación

Se documenta aquí como parte del contrato definitivo del ejecutor, pero **no**
forma parte de la autorización conjunta de §6: su adjunción es un cambio
separado que exige autorización propia del propietario
(`bakata-host-agent-broker.proposed.json` `blocked_by`;
`docs/block-1b-change-sets.md` §5; `infra/host-agent/README.md` §addendum).
Es una política inline **separada** de `HostAgentBaseOnly`:

```json
{"Version": "2012-10-17", "Statement": [
 {"Sid": "ReadPullLatch", "Effect": "Allow", "Action": "s3:GetObject",
  "Resource": "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/releases/production/dispatch-latch.json",
  "Condition": {"StringEquals": {
    "s3:ResourceAccount": "765761474007",
    "aws:PrincipalTag/bakata:host": "bakata-prod-4gb",
    "aws:PrincipalTag/bakata:service": "stage",
    "aws:PrincipalTag/bakata:purpose": "release-install-latch"}}},
 {"Sid": "CasPullLatch", "Effect": "Allow", "Action": "s3:PutObject",
  "Resource": "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/releases/production/dispatch-latch.json",
  "Condition": {
    "StringEquals": {
      "s3:ResourceAccount": "765761474007",
      "aws:PrincipalTag/bakata:host": "bakata-prod-4gb",
      "aws:PrincipalTag/bakata:service": "stage",
      "aws:PrincipalTag/bakata:purpose": "release-install-latch",
      "s3:x-amz-server-side-encryption": "AES256"},
    "Null": {"s3:if-match": "false"},
    "StringNotEquals": {"s3:if-match": "*"}}}]}
```

- Los tags `bakata:host/service/purpose` los fija el broker en el `AssumeRole`
  de la sesión de install (`_tags`); el código del host no los elige.
- La sesión compuesta de `release.install` (`derive_install_policy`) añade a la
  sesión de §2.3 la lectura del latch (fusionada en `ReadExactObjects`) y el CAS
  con `If-Match` presente, no `*`, `AES256`. Sin el addendum adjunto, la
  intersección identidad∩sesión deniega el latch y el install falla cerrado.
- **No permite:** crear el latch (`If-None-Match`), leer versiones del latch,
  `List*`, `Delete*`, escribir con `If-Match` ausente o `*`, escribir sin
  AES256, ni escribir con tags distintos.
- Bucket: los Deny del candidato (`DenyForeignDispatchLatchWriter`,
  `DenyExecutorLatchWithoutInstallPurpose/StageService/PinnedHost/Match`,
  `DenyUnconditionalDispatchLatchWrite`, `DenyWildcardDispatchLatchMatch`,
  `DenyDualDispatchLatchConditions`, `DenyUnencryptedDispatchWrite`,
  `DenyDispatchDeletion`) son precondición de uso vivo; no se modifican aquí.

### 2.5 Resumen de prohibiciones del ejecutor

**No permite:** `ssm:*`, `ssmmessages:*`, `ec2messages:*`, `iam:*`, `kms:*`,
`secretsmanager:*`; `s3:List*`, `s3:Delete*`, `s3:CopyObject`; `PutObject` en
`slot.json`, `approvals/*` o `artifacts/*`; acceso a otro host, prefijo,
latch fuera del addendum, closeout, ledger, requests o backup; asumir rol
alguno (no hay `sts:*` en su identidad); wildcard de acción o recurso.

## 3. Separación de responsabilidades

- **Poller:** una única lectura del slot exacto. No recibe STS en su política
  (no puede asumir el ejecutor), no escribe S3, no lee approvals/artifacts/
  claims/recibos. Corre continuo con su propio UID (`bakata-poller`) y estado
  privado.
- **Executor:** a demanda, por operación. Solo recibe lo que la sesión
  estrechada del broker pueda necesitar para esa operación: slot, approval
  fijado, artifact fijado (solo `release.stage`), claim/recibo exactos
  create-only; para `release.install`, además el latch con `If-Match` solo si
  el addendum está autorizado. Corre con UID distinto (`bakata-executor`).
- **Broker (fuera de este CS):** conserva la terna base de Roles Anywhere, el
  origen cuenta/CN/anchor, la relectura del slot y la emisión de la sesión
  estrechada; es el único principal de ambos trusts. El rol broker no tiene
  permiso de escritura de datos ni de latch.
- **La session policy solo reduce:** AWS evalúa la intersección entre la
  política de identidad del rol y la de sesión. El validador exige que cada
  `Allow` de sesión esté cubierto exactamente por la identidad (condiciones
  incluidas), así que una sesión no puede añadir un permiso ni relajar
  `if-none-match`/AES256. El addendum latch es la única vía por la que el
  ejecutor ve el latch, y solo la sesión de install lo incluye.
- **Aislamiento mutuo:** el poller no puede asumir el ejecutor; el ejecutor no
  puede asumir nada. Ninguno puede escribir el slot, approvals o artifacts
  (solo el dispatcher de Control, por bucket policy).

## 4. `SourceIdentity` (D-12)

- La sesión base de Roles Anywhere sobre el broker fija la `SourceIdentity`
  de origen. El broker **hereda** esa identidad y al encadenar
  `sts:AssumeRole` hacia poller/ejecutor **no envía ni sobrescribe**
  `SourceIdentity` (`_assume_role_kwargs` no la incluye;
  `host_agent_sts_broker.py` rechaza el campo si aparece en una solicitud;
  `host_agent_credentials.py`/`host_agent_broker_client.py` tampoco la fijan).
- Los trusts destino incluyen `sts:SetSourceIdentity` **solo** para que AWS
  propague la identidad heredada en el encadenado; el broker conserva esa
  acción en su política inline. No se fija ningún valor desde código.
- La atribución de sesión usa el nombre determinista
  (`bakata-ha-<servicio>-<o|s>-<hash>-<emisión>`) y los tags fijos del broker,
  no un override de identidad.
- D-12 sigue requiriendo prueba AWS/CloudTrail en la ventana autorizada
  (`docs/accreditation-window-plan.md`): readback de `sourceIdentity` en
  CloudTrail igual al de la sesión base, nunca un valor distinto.

## 5. Pruebas negativas previstas

### 5.1 Unitarias (offline, sin AWS)

Reutilizan los validadores existentes; sin red ni credenciales:

| Fichero | Negativos existentes/previstos |
|---|---|
| `scripts/test_bci_host_agent_iam.py` | Poller solo slot exacto; poller sin entradas/salidas del ejecutor; sin `PutObject`/`GetObjectVersion`; sin `sts:` en políticas; sin SSM/list/delete/wildcard; sin otro host; escrituras create-only y cifradas; sesión estrechada a una operación; trusts sin principal alternativo |
| `scripts/test_bci_host_agent_session_policy.py` | Sesión que no es exacta o que no está cubierta por la identidad se rechaza; otra `operation_id`, otro host, digest inválido, política > 2048 bytes |
| `scripts/test_bci_host_agent_sts_broker.py` | Trust destino sin `aws:SourceAccount` y con principal exacto; rechazo de `SourceIdentity` en la solicitud y ausencia de `SourceIdentity` en el `AssumeRole` (`assertNotIn("SourceIdentity", call)`); latch de identidad exacto; rechazo de wildcards/acciones prohibidas |
| `scripts/test_bci_host_agent_install.py` | Latch sin `If-Match` o con `If-Match: *` no se escribe; sin ruta `If-None-Match`; CAS perdido exige reconciliación y no reintenta |

Previstos en este CS (se añaden con el cambio que cree los roles, no aquí):
trust destino idéntico al de §1 para ambos roles (una única sentencia,
principal broker, `ArnEquals` exacto, sin `aws:SourceAccount`, sin
`rolesanywhere`/SSM/`Federated`/`aws:userid`/`"*"`); política base del poller
== §2.1; base del ejecutor == §2.2 (7 sentencias, sin latch); addendum == §2.4
si se autoriza; y que el broker nunca emite `SourceIdentity`.

### 5.2 `SimulatePrincipalPolicy` (tras crear los roles; solo lectura)

Advisory, no acreditación: se complementa con un intento real denegado y
CloudTrail en la ventana. `SimulatePrincipalPolicy` **no evalúa trusts**; el
rechazo de principal distinto se prueba con `sts:AssumeRole` real desde una
identidad no-broker (debe ser `AccessDenied`) más los tests de documento.

| Principal | Acción / recurso | Contexto | Esperado |
|---|---|---|---|
| Poller | `s3:GetObject` slot | — | `allowed` |
| Poller | `s3:PutObject` `claims/<op>.json`, `receipts/<op>.json`, slot | `if-none-match=*`, AES256 | `implicitDeny` |
| Poller | `s3:GetObjectVersion` `approvals/<op>.json`, `artifacts/<digest>.zip` | — | `implicitDeny` |
| Poller | `sts:AssumeRole` `${EXECUTOR_ROLE_ARN}` | — | `implicitDeny` |
| Poller | `ssm:SendCommand`, `iam:CreateRole`, `kms:Decrypt`, `s3:ListBucket`, `s3:DeleteObject`, `s3:GetObject`/`PutObject` latch | — | `implicitDeny` |
| Executor | `s3:GetObject` slot/claim/recibo | — | `allowed` |
| Executor | `s3:GetObjectVersion` approval/artifact | `VersionId` fijado | `allowed` |
| Executor | `s3:PutObject` claim/recibo | `if-none-match=*`, AES256 | `allowed` |
| Executor | `s3:PutObject` claim sin `if-none-match` o sin AES256 | — | `implicitDeny` |
| Executor | `s3:PutObject` slot / `approvals/*` / `artifacts/*` | — | `implicitDeny` |
| Executor | `ssm:SendCommand`, `iam:CreateRole`, `kms:Decrypt`, `s3:DeleteObject`, `s3:DeleteObjectVersion`, `s3:ListBucket` | — | `implicitDeny` |
| Executor | `s3:PutObject` latch **sin** `s3:if-match` | tags fijos, AES256 | `implicitDeny` (identidad + bucket Deny) |
| Executor | `s3:PutObject` latch con `s3:if-match=*` | tags fijos, AES256 | `implicitDeny` |
| Executor | `s3:PutObject` latch con ETag exacto | tags fijos, AES256 | `allowed` solo con addendum autorizado |
| Broker | `sts:AssumeRole` `${POLLER_ROLE_ARN}` / `${EXECUTOR_ROLE_ARN}` | — | `allowed` |
| Otro principal (p. ej. `BakataHostAgentPoller` o rol de prueba) | `sts:AssumeRole` `${EXECUTOR_ROLE_ARN}` | — | denegado por trust (prueba real, no simulate) |

## 6. Autorización conjunta delimitada para CS-1B-2b 🔒

**Objetivo:** crear exactamente dos roles IAM nuevos con §1 y §2.1/§2.2
(políticas base, **sin** addendum latch, sin perfil/anchor, sin units, sin
bucket policy).

**Recursos exactos (solo estos):**

| Recurso | Contrato |
|---|---|
| `${POLLER_ROLE_ARN}` | `MaxSessionDuration=3600`; trust §1; inline `HostAgentBaseOnly` §2.1 |
| `${EXECUTOR_ROLE_ARN}` | `MaxSessionDuration=3600`; trust §1; inline `HostAgentBaseOnly` §2.2 |

**Acciones IAM del operador (mínimas; sin `AdministratorAccess`, MFA, una
sesión, retiradas al cerrar):**

```json
{"Version": "2012-10-17", "Statement": [
 {"Sid": "CreateDestinationRoles", "Effect": "Allow",
  "Action": ["iam:CreateRole", "iam:GetRole", "iam:PutRolePolicy",
             "iam:GetRolePolicy", "iam:ListRolePolicies"],
  "Resource": ["${POLLER_ROLE_ARN}", "${EXECUTOR_ROLE_ARN}"]},
 {"Sid": "RollbackOnly", "Effect": "Allow",
  "Action": ["iam:DeleteRolePolicy", "iam:DeleteRole"],
  "Resource": ["${POLLER_ROLE_ARN}", "${EXECUTOR_ROLE_ARN}"]}]}
```

Sin `iam:PassRole`, sin `iam:UpdateAssumeRolePolicy`, sin
`iam:AttachRolePolicy`, sin `iam:CreatePolicy`, sin managed policies, sin
boundary, sin instance profiles. Si cualquiera de los roles ya existe
(cualquier diferencia de trust o política), **STOP**: se replanifica bajo
CS-1B-4; este CS no actualiza nada.

**Precondiciones:** autorización escrita del propietario sobre el SHA exacto
de este documento con Full CI verde; `get-role` → `NoSuchEntity` para ambos;
`BakataHostAgentBroker` planificado/creado con `${BROKER_ROLE_ARN}` reservado;
readback del bucket con los Deny de §2.4 si se va a usar el addendum; diff de
los documentos IAM extraídos de §1/§2.1/§2.2 revisado y congelado por SHA-256.

**Coste incremental:** **0 USD**. Los roles IAM no tienen coste; no se crea KMS,
Secrets Manager, SSM, Roles Anywhere ni credencial alguna, por lo que no hay
coste por credencial en este CS.

**Evidencia (se archiva en el expediente de la ventana):**

1. Antes: `get-role` `NoSuchEntity` de ambos nombres.
2. Aplicación: `create-role --role-name <r> --max-session-duration 3600
   --assume-role-policy-document file://<r>.trust.json`;
   `put-role-policy --role-name <r> --policy-name HostAgentBaseOnly
   --policy-document file://<r>.base.json`.
3. Después: `get-role` (trust byte a byte == §1), `get-role-policy` (base ==
   §2.1/§2.2), `list-role-policies` == `[HostAgentBaseOnly]`,
   `list-attached-role-policies` y `list-instance-profiles-for-role` vacíos,
   `get-role` `MaxSessionDuration=3600`.
4. `simulate-principal-policy` de §5.2 (advisory) y CloudTrail sin eventos
   `AssumeRole` para estos roles (no se emitió ninguna sesión).
5. `eventID` de CloudTrail de `CreateRole`/`PutRolePolicy`, operador ARN, MFA,
   fecha UTC; diff contra los JSON de este documento; conteo de objetos y
   versiones del bucket sin cambios.

**Reversión:** con el broker sin emitir y las sesiones drenadas (≤900 s),
`delete-role-policy --role-name <r> --policy-name HostAgentBaseOnly` y
`delete-role --role-name <r>` para ambos roles. No hay datos que perder: los
roles no contienen objetos ni secretos. Se restaura re-creando desde este
contrato. Orden: ejecutor y poller (no es transacción entre roles); si el
addendum estuviera adjunto, retirarlo primero y verificar su Deny de bucket.

**STOP:** rol existente con contrato distinto; trust con otro principal,
`aws:SourceAccount`, Roles Anywhere/SSM/SSO/`Federated`/wildcard; cualquier
acción o recurso extra (STS en identidad, SSM, IAM, KMS, List/Delete/Copy,
latch sin `If-Match`); managed policy, boundary o instance profile inesperado;
ausencia de autorización SHA/Full CI; falta de los Deny de bucket al pasar a
uso vivo; activación o emisión de sesiones antes de A-12; cualquier error AWS
distinto de `NoSuchEntity` en el preflight.
