# Bloque 1-B — Change Sets de PKI/IAM y custodia del Host Agent

Estado: **propuesta para revisión. No autoriza ni ejecuta mutaciones.**
Cuenta `765761474007`, región `us-east-1`, host `bakata-prod-4gb`.
Base de contratos: `docs/host-agent-ed25519-contract.md`,
`docs/accreditation-window-plan.md` (§§2–4),
`docs/host-agent-signer-accreditation.md` (§1) y
`infra/host-agent/bakata-host-agent-broker.proposed.json` (`activation:false`).
El registro del propietario se firma offline con
`scripts/offline_registry_sign.py` (este bloque, sin AWS).

Convención: `<...>` es un placeholder que solo se rellena en la ventana
autorizada; 🔒 exige autorización escrita del propietario sobre un SHA exacto
con Full CI verde. Ningún ARN real de anchor/perfil se conoce todavía.

## 0. Resumen y orden

| CS | Tipo | Mutación | ¿Reversible? | Coste incremental |
|---|---|---|---|---|
| 1B-1 | PKI | Trust anchor Roles Anywhere **deshabilitado** | Sí (disable + delete) | ~0 fijo; por credencial |
| 1B-2 | PKI | Perfil Roles Anywhere del broker **deshabilitado** | Sí (disable + delete) | por credencial |
| 1B-3 | IAM | Rol `BakataHostAgentBroker` + trust + inline | Sí (quitar política y borrar rol) | 0 |
| 1B-4 | IAM | Trusts destino de Poller/Executor | Sí (restaurar trust previo por diff) | 0 |
| 1B-5 | Host | Custodia del registro/ancla/floor + PKI del broker | Sí (reinstalar conjunto previo versionado) | 0 |

Orden obligatorio: **1B-5 offline (custodia y firma) → 1B-1 anchor
deshabilitado → 1B-3 rol broker → 1B-4 trusts destino → 1B-2 perfil
deshabilitado → 1B-5 instalación host → habilitar perfil/anchor solo con un GO
posterior y evidencia A-12.** Ningún perfil se habilita en este bloque.

## 1. Placeholders y datos fijos

| Placeholder | Valor / origen |
|---|---|
| `${ACCOUNT}` | `765761474007` (fijo) |
| `${REGION}` | `us-east-1` (fijo) |
| `${TRUST_ANCHOR_ARN}` | `arn:aws:rolesanywhere:${REGION}:${ACCOUNT}:trust-anchor/<TRUST_ANCHOR_ID>` |
| `${PROFILE_ARN}` | `arn:aws:rolesanywhere:${REGION}:${ACCOUNT}:profile/<PROFILE_ID>` |
| `${BROKER_ROLE_ARN}` | `arn:aws:iam::${ACCOUNT}:role/BakataHostAgentBroker` |
| `${POLLER_ROLE_ARN}` | `arn:aws:iam::${ACCOUNT}:role/BakataHostAgentPoller` |
| `${EXECUTOR_ROLE_ARN}` | `arn:aws:iam::${ACCOUNT}:role/BakataHostAgentExecutor` |
| `${BUCKET_ARN}` | `arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3` |
| `${CA_FINGERPRINT_SHA256}` | huella de la CA offline (acta de ceremonia) |
| `${LEAF_FINGERPRINT_SHA256}` | huella de `broker-client.pem` (acta) |
| `${LEAF_SERIAL}` | serial del fichero de seriales custodiado |
| `${REGISTRY_UPDATED_AT}` | `updated_at` de `owner-keys.json` firmado |
| `${REGISTRY_SHA256}` | SHA-256 del `owner-keys.json` canónico |
| `${ANCHOR_SHA256}` | SHA-256 de `anchor.json` |
| `${UPDATED_AT_FLOOR}` | entero de `updated_at_floor.json` |
| `${CA_DAYS}` / `${LEAF_DAYS}` | plazos aprobados (CA larga; hoja ≤ 365 d) |

## 2. Permisos del operador

Dos operadores distintos, cada uno con su mínimo; nunca `AdministratorAccess`.

**Operador AWS** (perfil temporal con MFA, solo durante la ventana; se revoca
al cerrar). Por Change Set:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Sid": "Anchor", "Effect": "Allow",
     "Action": ["rolesanywhere:CreateTrustAnchor", "rolesanywhere:GetTrustAnchor",
                "rolesanywhere:ListTrustAnchors", "rolesanywhere:TagResource",
                "rolesanywhere:EnableTrustAnchor", "rolesanywhere:DisableTrustAnchor",
                "rolesanywhere:DeleteTrustAnchor"],
     "Resource": "*"},
    {"Sid": "Profile", "Effect": "Allow",
     "Action": ["rolesanywhere:CreateProfile", "rolesanywhere:GetProfile",
                "rolesanywhere:ListProfiles", "rolesanywhere:EnableProfile",
                "rolesanywhere:DisableProfile", "rolesanywhere:DeleteProfile"],
     "Resource": "*"},
    {"Sid": "PassBrokerOnly", "Effect": "Allow", "Action": "iam:PassRole",
     "Resource": "${BROKER_ROLE_ARN}",
     "Condition": {"StringEquals": {"iam:PassedToService": "rolesanywhere.amazonaws.com"}}},
    {"Sid": "BrokerRole", "Effect": "Allow",
     "Action": ["iam:CreateRole", "iam:GetRole", "iam:PutRolePolicy",
                "iam:GetRolePolicy", "iam:ListRolePolicies",
                "iam:UpdateAssumeRolePolicy"],
     "Resource": "${BROKER_ROLE_ARN}"},
    {"Sid": "DestinationTrusts", "Effect": "Allow",
     "Action": ["iam:GetRole", "iam:UpdateAssumeRolePolicy"],
     "Resource": ["${POLLER_ROLE_ARN}", "${EXECUTOR_ROLE_ARN}"]},
    {"Sid": "ReadbackOnly", "Effect": "Allow",
     "Action": ["s3:GetBucketPolicy", "s3:GetObject"],
     "Resource": ["${BUCKET_ARN}", "${BUCKET_ARN}/observability/host-agent/bakata-prod-4gb/slot.json"]}
  ]
}
```

`rolesanywhere:*` no admite restricción por ARN antes de crear el recurso; se
compensa con ventana corta, MFA, una sola sesión y evidencia CloudTrail. Se
retira el permiso al cerrar.

**Operador del host**: root local por canal aprobado (consola/SSH auditado; no
SSM), sin usar la sesión del broker. Instala ficheros root y arranca/para units;
no posee claves privadas del propietario.

## 3. Change Sets

### CS-1B-1 🔒 PKI offline y trust anchor deshabilitado

- **Objetivo**: CA exclusiva del Host Agent y anchor de Roles Anywhere con el
  bundle público de esa CA, creado `enabled=false`.
- **Recursos**: CA offline (fuera de AWS), `${TRUST_ANCHOR_ARN}`,
  `anchor-source.json` = `CERTIFICATE_BUNDLE` +
  `sourceData.x509CertificateData` (PEM público).
- **Delta**: `create-trust-anchor --no-enabled --no-crl-dp-revocation-enabled
  --name bakata-host-agent-broker-bakata-prod-4gb` tras el preflight exacto de
  la ayuda/SINOPSIS (`docs/host-agent-signer-accreditation.md` §1.2). Sin
  `enable-trust-anchor` en este bloque.
- **Precondiciones**: ceremonia offline con acta (CA, hoja, seriales,
  huellas); `openssl verify -purpose sslclient` OK; decisión registrada sobre
  CRL/DP.
- **Verificación**: `get-trust-anchor` → `enabled=false`, huella AWS de la CA
  igual a `${CA_FINGERPRINT_SHA256}`, ARN registrado en el expediente.
- **Reversión**: `disable-trust-anchor`, esperar drenaje (perfil deshabilitado),
  `delete-trust-anchor`; no reutilizar serial ni clave. Si hubo sesión, cerrar
  emisores y drenar.
- **STOP**: huella/ARN/CN divergente, anchor activo inesperado, fallo del
  preflight CLI.

### CS-1B-2 🔒 Perfil Roles Anywhere del broker (deshabilitado)

- **Objetivo**: `${PROFILE_ARN}` `bakata-host-agent-broker-bakata-prod-4gb`,
  TTL 900 s, `acceptRoleSessionName=false`, solo `${BROKER_ROLE_ARN}`.
- **Delta**: `create-profile ... --role-arns ${BROKER_ROLE_ARN}
  --duration-seconds 900 --no-accept-role-session-name --no-enabled`.
- **Precondiciones**: CS-1B-1 y CS-1B-3 aplicados; trust del broker con el
  anchor exacto.
- **Verificación**: `get-profile` → ARN/TTL/enabled=false/roleArns exactos.
- **Reversión**: `disable-profile` → `delete-profile`; las sesiones ya emitidas
  (≤900 s) no se revocan con esto: se drenan.
- **STOP**: perfil alternativo, TTL distinto, rol adicional.

### CS-1B-3 🔒 Rol BakataHostAgentBroker (trust + inline)

- **Objetivo**: `${BROKER_ROLE_ARN}`, `MaxSessionDuration=3600`, trust solo
  Roles Anywhere y política inline de lectura del slot exacto + asunción
  estrechada de los dos destinos.
- **Trust exacto**:

```json
{"Version": "2012-10-17", "Statement": [{
  "Sid": "OnlyBrokerCertificate", "Effect": "Allow",
  "Principal": {"Service": "rolesanywhere.amazonaws.com"},
  "Action": ["sts:AssumeRole", "sts:TagSession", "sts:SetSourceIdentity"],
  "Condition": {
    "StringEquals": {
      "aws:SourceAccount": "${ACCOUNT}",
      "aws:PrincipalTag/x509Subject/CN": "bakata-host-agent-broker-bakata-prod-4gb"},
    "ArnEquals": {"aws:SourceArn": "${TRUST_ANCHOR_ARN}"}}}]}
```

- **Inline**: exactamente `ReadExactSlotForPinRecheck`
  (`s3:GetObject` sobre `.../observability/host-agent/bakata-prod-4gb/slot.json`
  con `s3:ResourceAccount=${ACCOUNT}`) y
  `AssumeOnlyNarrowedHostAgentRoles` (`sts:AssumeRole`, `sts:TagSession`,
  `sts:SetSourceIdentity` sobre `${POLLER_ROLE_ARN}` y `${EXECUTOR_ROLE_ARN}`).
  Sin `s3:PutObject/List/Delete/CopyObject`, sin `iam:*`, `ssm:*`, `kms:*`,
  `secretsmanager:*`, sin wildcards en Action/Resource.
- **Delta**: `create-role` + `put-role-policy HostBrokerOnly`.
- **Verificación**: readback de trust/inline y del diff contra
  `infra/host-agent/bakata-host-agent-broker.proposed.json`.
- **Reversión**: `delete-role-policy` → `delete-role` (solo con perfil y anchor
  deshabilitados y sesiones drenadas).
- **STOP**: principal alternativo, permiso de latch/escritura, wildcard.

### CS-1B-4 🔒 Trusts destino Poller/Executor

- **Objetivo**: que ambos roles destino solo confíen en el ARN exacto del
  broker, sin `rolesanywhere.amazonaws.com`, SSM, SSO ni `Federated`.
- **Trust exacto por rol** (Poller y Executor):

```json
{"Version": "2012-10-17", "Statement": [{
  "Sid": "OnlyHostAgentBrokerAssume", "Effect": "Allow",
  "Principal": {"AWS": "${BROKER_ROLE_ARN}"},
  "Action": ["sts:AssumeRole", "sts:TagSession", "sts:SetSourceIdentity"],
  "Condition": {"ArnEquals": {"aws:PrincipalArn": "${BROKER_ROLE_ARN}"}}}]}
```

- **Delta**: `update-assume-role-policy` por rol con el perfil del broker
  deshabilitado. Las políticas base existentes no se tocan; el addendum del
  latch de pull es un CS aparte que exige autorización propia.
- **Verificación**: `get-role` de ambos trusts, exclusión mutua comprobada, y
  que ninguna sesión viva del trust anterior siga emitiendo (drenar).
- **Reversión**: restaurar el trust anterior desde el diff versionado, rol por
  rol (no es transacción entre roles); primero deshabilitar perfil y drenar.
- **STOP**: trust alternativo, cambio concurrente, pérdida del diff previo.

### CS-1B-5 🔒 Custodia del registro/ancla/floor y PKI del broker en el host

- **Objetivo**: instalar el conjunto público firmado y la custodia root del
  broker, sin claves del propietario en el host.
- **Artefactos offline** (máquina offline, custodia 1-A fuera de Git):
  `python scripts/offline_registry_sign.py --custody <DIR> --out <DIR>`
  produce `owner-keys.json`, `anchor.json`, `updated_at_floor.json` y
  `SHA256SUMS`. Una renovación usa `--previous <salida anterior>`; una
  revocación usa `--revoke <propósito>` (efectiva tras el ancla, por defecto
  +3600 s) y nunca se puede levantar. Verificar `SHA256SUMS` antes de copiar.
  `--revoke` retira únicamente las claves heredadas de `--previous` para ese
  propósito (nunca la clave en custodia ni las sucesoras añadidas en la misma
  ejecución) y falla si no hay nada que retirar. Una sucesión (p. ej. set de 3
  claves → 4 claves nuevas) deja ambos sets activos (7) hasta retirar el
  antiguo: usar `--retire-superseded` (o `--revoke` por propósito) con
  `--previous`; el anti-rollback no cambia (`updated_at` y floor solo avanzan,
  una revocación no se levanta). Cada renovación se verifica como un enlace
  `ancla previa → ancla nueva` (la ancla previa contra el registro previo), por lo que se
  admiten renovaciones consecutivas ilimitadas.
- **Instalación en `/etc/bakata/host-agent/`** (root:root; directorio `0755`
  sin escritura de grupo/otros; ficheros `0644` o `0640`):
  `owner-keys.json` (registro canónico), `owner-trust.json`
  (`registry_sha256=${REGISTRY_SHA256}`,
  `registry_updated_at_floor=${UPDATED_AT_FLOOR}`, `max_anchor_age` ≤ 7 días,
  `host_epoch`, `watermark` por `key_id`), `owner-anchor.json` (copia de
  `anchor.json`), `owner-anchor-previous.json` (opcional, cadena). El ancla se
  publica también por el canal externo de Control.
- **Broker**: `/etc/bakata/host-agent-broker/pki/` root `0700`; `broker-ca.pem`
  público `0644`; `broker-client.key` `0600` root; descriptor
  `broker-base-signer` con `${TRUST_ANCHOR_ARN}`/`${PROFILE_ARN}` sustituidos.
  Socket `0660` con grupo dedicado (D-11) si el contrato del broker lo permite.
- **Precondiciones**: CS-1B-1…4 verificados; `owner-keys.json` validado con
  `Registry.from_document`, `verify_anchor` y floor; pines de Control de
  owner/verifier cotejados fuera del host.
- **Verificación**: `sha256sum -c SHA256SUMS`; readback de propietario/modo;
  rechazo probado de un registro anterior (`registry-rollback`), de una
  revocación levantada y de un ancla manipulada; el claim falla cerrado
  mientras falte un fichero.
- **Reversión**: reinstalar el conjunto previo **solo si su floor es menor**;
  si el floor avanzó, se firma uno nuevo más moderno (nunca restaurar un
  registro viejo). Retirar en orden inverso (ancla, trust, registro) y
  conservar la copia externa del ancla. `disable-profile`/`disable-trust-anchor`
  si el broker dejó de emitir.
- **STOP**: material privado fuera de la custodia, huella divergente,
  `SHA256SUMS` no verificable, ancla no verificable, o intención de restaurar
  un registro rehabilitando una clave revocada.

## 4. Coste recurrente esperado (estimación a confirmar en la revisión)

| Componente | Coste incremental esperado |
|---|---|
| Roles IAM y trusts (1B-3, 1B-4) | 0 USD |
| Trust anchor y perfil Roles Anywhere (1B-1, 1B-2) | Sin cargo fijo conocido; se factura por credencial emitida |
| Credenciales del broker | Sesiones de 900 s: como máximo ~96/día y ~2 880/mes por host si está activo de forma continua; con la tarifa pública vigente el orden de magnitud es **< 1 USD/mes** (verificar la página de precios de Roles Anywhere en la revisión) |
| S3 `GetObject` del slot | < 0,01 USD/mes (lecturas por operación) |
| CA y custodia offline | 0 USD en AWS |
| Host Lightsail `bakata-prod-4gb` | Ya existente; sin incremento |

Total incremental esperado: **< 1 USD/mes**, dominado por las credenciales de
Roles Anywhere. No se crea KMS, Secrets Manager, SSM ni NAT.

## 5. Fuera de alcance de este bloque

- Habilitar anchor o perfil, instalar/habilitar units o socket del broker y la
  ventana A-12.
- Guards `Deny` de la bucket policy y la sesión del latch de pull (se
  verifican como precondición, no se modifican aquí).
- Cualquier cambio en `bakata-host-agent-broker.proposed.json`
  (`activation:false` se mantiene) o en las propuestas de identidad por
  servicio.
- Rotación/revocación real de claves Ed25519 o PKI: exigen CS propios.

## 6. STOP globales

- Diff no revisado o ARN/huella/serial distinto del expediente.
- Perfil o anchor habilitado antes de la evidencia A-12.
- Un trust alternativo o un permiso de latch/escritura en el broker.
- Restauración de un registro antiguo, revocación levantada o ancla no
  verificable.
- Material privado, passphrase o datos de cliente fuera de la custodia
  autorizada o en Git/logs.
