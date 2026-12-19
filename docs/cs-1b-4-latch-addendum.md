# CS-1B-4 — Addendum del latch de instalación para `BakataHostAgentExecutor`

Estado: **preparación offline (propuesta). No autoriza ni ejecuta mutaciones.**
Cuenta `765761474007`, región `us-east-1`, host `bakata-prod-4gb`.
Este CS produce **solo** este documento, la propuesta JSON
`infra/iam/bakata-host-agent-executor-latch-addendum.proposed.json`
(`activation:false`, `execution_authority:false`) y la prueba offline
`scripts/test_bci_host_agent_latch_addendum.py`. No crea ni modifica roles,
bucket, Roles Anywhere, SSM, unidades ni el host, y no emite sesiones.

> Numeración: este documento usa «CS-1B-4» para el addendum del latch, como
> pide la solicitud. En `docs/block-1b-change-sets.md` §3 «CS-1B-4» designa los
> trusts destino; el addendum allí figura solo como «CS aparte con autorización
> propia» (§3 CS-1B-4, §5) y en `docs/cs-1b-2b-role-contracts.md` §2.4. Al
> integrar, alinear la etiqueta en el expediente de la ventana.

Fuentes (sin permisos nuevos): `docs/cs-1b-2b-role-contracts.md` §2.4 y §6;
`docs/block-1b-change-sets.md` §§3, 5; `infra/ops-control/storage-template.json`
(revisión `14be6b07`); `infra/host-agent/bakata-host-agent-broker.proposed.json`
(`destination_roles.executor.install_latch_inline_policy`);
`infra/iam/bakata-host-agent-identity.proposed.json`;
`infra/host-agent/host_agent_install.py` (`ReleaseLatch`);
`infra/host-agent/host_agent_sts_broker.py` (`_latch_statements`, `_tags`,
`_tag_purpose`). Nota de procedencia: los dos documentos `docs/cs-1b-2b-…` y
`docs/block-1b-change-sets.md` **no existen en `14be6b07`**; se leyeron del
historial git (`a9d43140` y `5879dd34`). Su contenido para §2.2/§2.4 se cotejó
por programa: la base de §2.2 es igual a
`identity.proposed.json › roles.executor.inline_policy` y el addendum de §2.4 es
igual al del broker proposal.

## 1. Alcance exacto

**Dentro:** adjuntar **una** política inline nueva, `HostAgentInstallLatch`, al
rol existente `BakataHostAgentExecutor`
(`arn:aws:iam::765761474007:role/BakataHostAgentExecutor`), con dos sentencias
sobre una única clave:
`arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/releases/production/dispatch-latch.json`.

| Acción | Efecto |
|---|---|
| `iam:PutRolePolicy` (una vez) | Crea `HostAgentInstallLatch` en el rol ejecutor |
| `iam:DeleteRolePolicy` | Reversión (§7) |
| Solo lectura | `iam:GetRole`, `iam:GetRolePolicy`, `iam:ListRolePolicies`, `iam:ListAttachedRolePolicies`, `s3:GetBucketPolicy`, `iam:SimulatePrincipalPolicy`, CloudTrail `LookupEvents` |

**Fuera (no se toca):** `HostAgentBaseOnly` (queda byte a byte igual), trust del
ejecutor, `MaxSessionDuration`, rol poller, rol broker y su inline, Roles
Anywhere (anchor/perfil), bucket policy y sus Deny, unidades/sockets del host,
política de sesión del broker, Control, SSM. Tampoco admite ninguna instalación:
adjuntar el addendum **no** emite sesiones ni habilita `release.install`; eso
sigue sujeto a A-12, al epoch/fence de pull y a un consumidor de closeout de
Control (`broker.proposed.json › blocked_by`).

**Precondición dura:** el rol ejecutor ya existe con el contrato CS-1B-2b
(trust solo-broker; inline `HostAgentBaseOnly` únicamente). Si no, **STOP**: el
addendum no crea el rol.

**Coste incremental:** 0 USD (política IAM inline; sin KMS, Secrets Manager,
SSM, Roles Anywhere ni credenciales nuevas).

## 2. Política inline `HostAgentInstallLatch` (JSON completo)

Idéntica, como JSON parseado, a
`destination_roles.executor.install_latch_inline_policy` del broker proposal y a
`host_agent_sts_broker._latch_statements(identity=True)` (la prueba lo exige).
SHA-256 del JSON canónico (`sort_keys`, separadores `,`/`:`):
`888e7d88cd848dae486b4500c29962a8bb447925b2693f3649a48f63bb8e214a`
(971 bytes).

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ReadPullLatch",
      "Effect": "Allow",
      "Action": "s3:GetObject",
      "Resource": "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/releases/production/dispatch-latch.json",
      "Condition": {
        "StringEquals": {
          "s3:ResourceAccount": "765761474007",
          "aws:PrincipalTag/bakata:host": "bakata-prod-4gb",
          "aws:PrincipalTag/bakata:service": "stage",
          "aws:PrincipalTag/bakata:purpose": "release-install-latch"
        }
      }
    },
    {
      "Sid": "CasPullLatch",
      "Effect": "Allow",
      "Action": "s3:PutObject",
      "Resource": "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/releases/production/dispatch-latch.json",
      "Condition": {
        "StringEquals": {
          "s3:ResourceAccount": "765761474007",
          "aws:PrincipalTag/bakata:host": "bakata-prod-4gb",
          "aws:PrincipalTag/bakata:service": "stage",
          "aws:PrincipalTag/bakata:purpose": "release-install-latch",
          "s3:x-amz-server-side-encryption": "AES256"
        },
        "Null": {
          "s3:if-match": "false"
        },
        "StringNotEquals": {
          "s3:if-match": "*"
        }
      }
    }
  ]
}
```

Comando de aplicación (solo dentro de la ventana autorizada; el JSON se extrae
de `policy_document` de la propuesta y se congela por SHA-256 antes):

```text
aws iam put-role-policy --role-name BakataHostAgentExecutor \
  --policy-name HostAgentInstallLatch --policy-document file://HostAgentInstallLatch.json
```

## 3. Diff respecto de la política base actual

Estado del rol antes → después (el addendum es **estrictamente aditivo**):

| Elemento | Antes | Después |
|---|---|---|
| Inline `HostAgentBaseOnly` | 7 sentencias (`ReadExactSlot`, `ReadPinnedApprovalVersions`, `ReadPinnedArtifactVersions`, `ReadOwnPrefixClaims`, `CreatePrefixClaim`, `ReadOwnPrefixReceipts`, `CreatePrefixReceipt`), SHA-256 canónico de referencia `dcaa592a8b6c5b320a12db83d193296bdd0dca7ad9a0493bcb1f5a0652b5f045` | **Sin cambios** (el hash se re-calcula del readback y debe coincidir con el aplicado en CS-1B-2b) |
| Inline `HostAgentInstallLatch` | no existe | 2 sentencias (`ReadPullLatch`, `CasPullLatch`) |
| Trust, `MaxSessionDuration`, managed/boundary/instance profile | contrato §1 | **Sin cambios** |

```diff
 role BakataHostAgentExecutor
   inline HostAgentBaseOnly            (7 sentencias, sin tocar)
+  inline HostAgentInstallLatch        (nueva)
+    + Allow s3:GetObject  <latch>  [ResourceAccount, tags host/service/purpose]
+    + Allow s3:PutObject  <latch>  [ResourceAccount, tags host/service/purpose,
+                                    SSE=AES256, s3:if-match presente, != "*"]
```

Propiedades comprobadas por la prueba offline: sin Sid común con la base; ninguna
sentencia base cubre la clave del latch (el latch queda en `implicitDeny` con
solo `HostAgentBaseOnly`); base + addendum miden bastante menos que el límite
agregado de 10 240 caracteres de políticas inline de un rol; sin comodines en
`Action`/`Resource`; únicamente `s3:GetObject` y `s3:PutObject`. El validador de
la identidad base (`host_agent_iam._validate_executor_policy`) exige claves bajo
el prefijo del host y **no** se aplica a esta política: por eso va separada y la
base sigue validándose sin cambios.

## 4. Compatibilidad con los Deny S3 vigentes

Los Deny están en `infra/ops-control/storage-template.json` (`PackagePolicy`,
`14be6b07`). Son precondición de uso vivo (se verifican por readback del bucket
efectivo; este CS no los modifica). Cada condición del código/addendum frente a
cada guard:

| Requisito | Deny del bucket | Allow del addendum | Origen en el código | Resultado |
|---|---|---|---|---|
| Solo Dispatcher y Executor escriben el latch | `DenyForeignDispatchLatchWriter` (`ArnNotEquals` `…BakataControlProductionDispatcher`, `…BakataHostAgentExecutor`) | Rol destino = ejecutor; `aws:PrincipalArn` de una sesión de rol es el ARN del rol | Trust solo-broker (§1 del contrato CS-1B-2b) | Compatible |
| `bakata:purpose=release-install-latch` | `DenyExecutorLatchWithoutInstallPurpose` (`StringNotEqualsIfExists`) | Tag exacto en lectura y CAS | `_tag_purpose`: `release.install` → `release-install-latch` | Compatible |
| `bakata:service=stage` | `DenyExecutorLatchWithoutStageService` | Tag exacto en lectura y CAS | `_tags("stage", …)` para la sesión de install (trust `OnlyTaggedBrokerStageOrInstall`) | Compatible |
| `bakata:host=bakata-prod-4gb` | `DenyExecutorLatchWithoutPinnedHost` | Tag exacto en lectura y CAS | `_tags` fija `HOST_ID` | Compatible |
| `If-Match` presente | `DenyExecutorLatchWithoutMatch` (`Null s3:if-match true`), `DenyUnconditionalDispatchLatchWrite` | `Null s3:if-match false` | `put_object(IfMatch=claim["etag"])` | Compatible |
| `If-Match` ≠ `*` | `DenyWildcardDispatchLatchMatch` (`StringEquals s3:if-match *`) | `StringNotEquals s3:if-match *` | ETag exacto del predecesor (`slot.ETAG`) | Compatible |
| Sin `If-None-Match` ni ambos | `DenyInvalidDispatchLatchCreate`, `DenyDualDispatchLatchConditions` | El Allow solo exige `If-Match`; con `If-None-Match` añadido el Deny prevalece | `ReleaseLatch` no tiene ruta de creación | Compatible (Deny ⊇ Allow) |
| SSE `AES256` | `DenyUnencryptedDispatchWrite` (`StringNotEqualsIfExists`) | `s3:x-amz-server-side-encryption=AES256` | `put_object(ServerSideEncryption="AES256")` | Compatible |
| Sin borrado del latch | `DenyDispatchDeletion` | No concede Delete* | — | Compatible |
| Escritura de slot-writer prohibida | `DenyPullSlotWriterLatchWrite` | No aplica al ejecutor | — | Sin interacción |
| TLS | Guard de transporte del bucket (la prueba lo modela con `aws:SecureTransport=false` → `explicitDeny`) | — | boto3 sobre HTTPS | Compatible |

Lectura del latch: **no hay Deny de bucket para `GetObject` del latch**; el
límite de lectura lo imponen solo la identidad (addendum con tags) y la sesión
(`ReadExactObjects` fusionada solo en la sesión de install). Por eso la lectura
se prueba en la matriz de §5 contra identidad y sesión, no contra el bucket.
`ReleaseLatch.read` usa `get_object` sin `VersionId` (`ChecksumMode=ENABLED`),
así que `s3:GetObject` basta y **no** se concede `GetObjectVersion`.

Interacciones a conocer (no se modifican aquí):

- **Fence de pull / epoch:** el `bucket_fence_statement` de
  `bakata-prod-release-fence.proposed.json`, cuando se aplique, deniega
  explícitamente el CAS del ejecutor (cubierto por
  `test_bci_host_agent_release_policy.py`). El addendum no lo evita; es una
  protección adicional, no una dependencia de este CS.
- **Sesión de install:** la sesión del broker añade las mismas dos sentencias
  sin los tags (`_latch_statements()`); la intersección identidad ∩ sesión exige
  este addendum. Sin él, el install falla cerrado (`latch-unavailable`).
- **Precondición de readback:** antes de adjuntar, `s3:GetBucketPolicy` debe
  mostrar **todos** los Sid de la tabla con el contenido del template
  (`DenyForeignDispatchLatchWriter` con el ARN del ejecutor en la lista
  permitida incluido). Si falta uno, STOP: sin el guard el addendum sería la
  única barrera.

## 5. Matriz de pruebas negativas por condición

Evaluador: modelo IAM offline del repositorio. `Identidad` = decisión de
`HostAgentInstallLatch` por sí sola; `Efectiva` = identidad ∩ sesión ∩ bucket.
La columna «Prueba» es el método de `scripts/test_bci_host_agent_latch_addendum.py`
(`P` = positiva de control).

| # | Condición violada | Acción / recurso | Identidad | Efectiva | Prueba |
|---|---|---|---|---|---|
| P | Todas cumplidas (tags install, `If-Match` ETag, AES256, TLS) | `PutObject` y `GetObject` latch | allowed | **allowed** | `test_install_session_reads_and_cas_only_with_all_conditions` |
| 1 | Falta `bakata:host` / `service` / `purpose` | `PutObject` latch | implicitDeny | explicitDeny | `test_cas_denied_per_missing_or_wrong_tag` |
| 2 | `host` / `service` / `purpose` con valor distinto (`slot-read`, `observe`, `release-stage`, service `executor`/`poller`) | `PutObject` latch | implicitDeny | explicitDeny | ídem |
| 3 | `If-Match` ausente | `PutObject` latch | implicitDeny | explicitDeny | `test_cas_denied_per_header_condition` |
| 4 | `If-Match: *` | `PutObject` latch | implicitDeny | explicitDeny | ídem |
| 5 | `If-None-Match: *` (creación) sin `If-Match` | `PutObject` latch | implicitDeny | explicitDeny | ídem |
| 6 | `If-Match` + `If-None-Match` | `PutObject` latch | allowed por identidad (no la excluye) | explicitDeny (`DenyDualDispatchLatchConditions`) | ídem |
| 7 | SSE ausente / `aws:kms` / vacío | `PutObject` latch | implicitDeny (ausente, `aws:kms`) | explicitDeny | ídem |
| 8 | Transporte sin TLS | `PutObject` latch | — | explicitDeny | `test_cas_denied_without_tls_other_account_or_session_scope` |
| 9 | `s3:ResourceAccount` ≠ `765761474007` | `PutObject` latch | implicitDeny | — | ídem |
| 10 | Sesión sin `CasPullLatch` (solo lectura) o sin latch (stage/observe) | `PutObject` latch | allowed | implicitDeny | ídem |
| 11 | Rol sin el addendum (solo `HostAgentBaseOnly`) | `PutObject`/`GetObject` latch | implicitDeny | implicitDeny | `test_cas_without_addendum_or_other_principal_is_denied`, `test_addendum_is_additive_over_the_base_policy` |
| 12 | Otro principal (poller, broker, pull-session-broker, host-pull-approval) | `PutObject` latch | — | explicitDeny (`DenyForeignDispatchLatchWriter`) | ídem |
| 13 | Otra clave: `dispatch-history/*`, `ledger.jsonl`, `slot.json`, `claims/*`, `dispatch-latch.json.bak`, otra | `PutObject` | — | nunca allowed | `test_cas_denied_on_any_other_key` |
| 14 | Lectura con tag ausente/erróneo, o sesión `release-stage` | `GetObject` latch | implicitDeny | implicitDeny | `test_read_denied_per_missing_or_wrong_tag` |
| 15 | Acciones no concedidas: `GetObjectVersion`, `ListBucket`, `ListBucketVersions`, `PutObjectTagging`, `PutObjectAcl`, `GetObjectTagging`, `AbortMultipartUpload` | latch | implicitDeny | implicitDeny | `test_no_version_list_delete_copy_or_other_object_access` |
| 16 | `DeleteObject`, `DeleteObjectVersion` | latch | implicitDeny | explicitDeny (`DenyDispatchDeletion`) | ídem |
| 17 | `ssm:SendCommand`, `iam:CreateRole`, `kms:Decrypt`, `sts:AssumeRole`, `secretsmanager:GetSecretValue` | — | implicitDeny | implicitDeny | ídem |
| 18 | Documento ≠ propuesta del broker / ≠ `_latch_statements(identity=True)`; SHA ≠ declarado; Sid compartido con la base; comodines | — | — | rechazo de la prueba | `test_document_is_exactly_the_validated_broker_addendum`, `test_no_wildcards_and_only_the_two_latch_actions` |
| 19 | Guards de bucket ausentes o con forma distinta a la documentada | — | — | rechazo de la prueba | `test_bucket_deny_guards_present_and_shaped_as_documented` |

Evidencia ya existente que complementa: `test_install_cas_requires_role_session_policy_tags_and_exact_headers`
(release_policy) y `scripts/test_bci_host_agent_install.py` (CAS perdido →
reconciliación, sin ruta `If-None-Match`).

En la ventana autorizada (advisory, solo lectura): repetir las filas 1, 3, 4, 5,
7, 11, 15–17 con `iam:SimulatePrincipalPolicy` sobre el rol real, aportando
`aws:PrincipalTag/bakata:*`, `s3:if-match`/`s3:if-none-match` y
`s3:x-amz-server-side-encryption` como `ContextEntries` y el bucket policy
efectivo como `ResourcePolicy`. `SimulatePrincipalPolicy` no es acreditación y no
evalúa el trust; no se emite ninguna sesión real en este CS (un intento real de
CAS exigiría una sesión del broker, fuera de alcance).

## 6. Autorización delimitada solicitada 🔒

Se solicita al propietario autorización escrita para ejecutar, **una sola vez**,
exactamente esto:

1. `iam:PutRolePolicy` de `HostAgentInstallLatch` con el documento de §2 en
   `BakataHostAgentExecutor`, sin ningún otro recurso ni cambio.

Permisos del operador (perfil temporal con MFA, una sesión, sin
`AdministratorAccess`, retirado al cerrar):

```json
{"Version": "2012-10-17", "Statement": [
 {"Sid": "ExecutorLatchAddendumOnly", "Effect": "Allow",
  "Action": ["iam:GetRole", "iam:PutRolePolicy", "iam:GetRolePolicy",
             "iam:ListRolePolicies", "iam:ListAttachedRolePolicies",
             "iam:DeleteRolePolicy", "iam:SimulatePrincipalPolicy"],
  "Resource": "arn:aws:iam::765761474007:role/BakataHostAgentExecutor"},
 {"Sid": "BucketPolicyReadback", "Effect": "Allow",
  "Action": "s3:GetBucketPolicy",
  "Resource": "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3"}]}
```

Sin `iam:CreateRole`, `iam:UpdateAssumeRolePolicy`, `iam:AttachRolePolicy`,
`iam:CreatePolicy`, `iam:PassRole`, sin tocar poller/broker, sin S3 de datos, sin
SSM/KMS/Secrets Manager. La lectura de CloudTrail (`cloudtrail:LookupEvents`,
recurso `*`, solo lectura) se concede aparte si el propietario no la ejecuta.

**Precondiciones:** (a) autorización escrita sobre el **SHA exacto** de este
documento con Full CI verde para ese SHA; (b) `get-role` del ejecutor con trust
== §1 de CS-1B-2b, `MaxSessionDuration=3600`, `list-role-policies` ==
`[HostAgentBaseOnly]`, `list-attached-role-policies` vacío y `get-role-policy`
de la base == `identity.proposed.json › roles.executor.inline_policy`;
(c) readback de la bucket policy efectiva con todos los guards de §4;
(d) SHA-256 de `HostAgentInstallLatch.json` igual a
`888e7d88cd848dae486b4500c29962a8bb447925b2693f3649a48f63bb8e214a`;
(e) ninguna sesión del ejecutor viva ni emisión del broker en curso (broker sin
activar o sesiones ≤ 900 s drenadas); (f) `python scripts/bci.py fast` y
`python scripts/test_bci_host_agent_latch_addendum.py` verdes en el SHA.

**STOP:** el rol no existe o su contrato difiere; `HostAgentInstallLatch` ya
existe con otro contenido; managed policy, boundary o instance profile
inesperado; falta cualquier guard de §4 o su forma difiere; SHA del documento a
adjuntar distinto; sesión viva del ejecutor; cualquier error AWS distinto de
`NoSuchEntity` en el preflight de la política; ausencia de autorización por SHA
o de Full CI. Nunca se «arregla» un guard de bucket desde este CS.

## 7. Reversión

Con el broker sin emitir sesiones del ejecutor (o drenadas ≤ 900 s):

```text
aws iam delete-role-policy --role-name BakataHostAgentExecutor \
  --policy-name HostAgentInstallLatch
```

Efecto: el ejecutor vuelve exactamente a `HostAgentBaseOnly` (§3); toda sesión
posterior de install pierde lectura y CAS del latch y falla cerrada. No hay datos
que restaurar (la política no contiene objetos ni secretos); se re-aplica desde
§2. No se borra el rol, ni se toca la base ni el bucket. Una sesión ya emitida
puede conservar el permiso hasta su expiración (≤ 900 s): drenar antes de
declarar la reversión efectiva. Si un CAS ya ocurrió, el latch queda en la fase
sucesora y requiere la reconciliación de Control; **retirar el addendum no
revierte el latch**.

## 8. Evidencia de cierre esperada

Archivar en el expediente de la ventana:

1. Antes: `list-role-policies` == `[HostAgentBaseOnly]`;
   `get-role-policy HostAgentInstallLatch` → `NoSuchEntity`; `get-role` (trust,
   `MaxSessionDuration`); hash de la base; `get-bucket-policy` efectivo con los
   Sid de §4 (extracto + SHA-256).
2. Aplicación: el comando `put-role-policy` con el SHA-256 del JSON.
3. Después: `get-role-policy HostAgentInstallLatch` == §2 (canónico
   `888e7d88…214a`); `get-role-policy HostAgentBaseOnly` con hash idéntico al
   «antes»; `list-role-policies` == `[HostAgentBaseOnly, HostAgentInstallLatch]`;
   `list-attached-role-policies` e instance profiles vacíos; trust y
   `MaxSessionDuration` sin cambios.
4. `simulate-principal-policy` (advisory) de §5 con resultados.
5. CloudTrail: `eventID` de `PutRolePolicy`, operador ARN, MFA, UTC;
   **ningún** `AssumeRole` hacia el ejecutor ni `PutObject`/`GetObject` sobre el
   latch durante la ventana; versiones y ETag del latch sin cambios (conteo de
   objetos y versiones del bucket iguales).
6. Resultado de `scripts/test_bci_host_agent_latch_addendum.py`, `fast` y Full CI
   del SHA, y diff de §2 contra la propuesta JSON.
7. Declaración explícita: addendum adjunto **no** equivale a install admitido; el
   CAS vivo queda sin probar hasta la ventana A-12/pull con autorización propia.

## 9. Verificación offline realizada para este documento

- `scripts/test_bci_host_agent_latch_addendum.py`: 12 pruebas OK (documento,
  aditividad, positiva de control y matriz §5 en el modelo IAM del repositorio).
- Regresión sin cambios: `test_bci_host_agent_release_policy` (8),
  `test_bci_host_agent_iam` (37), `test_bci_host_agent_sts_broker` (97, 15
  omitidas) en OK.
- Límite: el evaluador es un modelo propio (no AWS); no hay lectura de AWS, red,
  SSM, Docker, BAB/BBR ni mutaciones. `python scripts/bci.py fast` y Full CI del
  SHA no se ejecutaron en esta preparación y siguen siendo obligatorios antes de
  cualquier integración o autorización.
