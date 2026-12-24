# L4 — SSM de pruebas en el sandbox: expediente mínimo y revisión independiente

Estado: **preparación documental. No autoriza ni ejecuta nada; la ejecución de L4
NO está concedida (§9).** No declara C8 acreditado ni ratifica `C8-AMD-1`, DS u OD.
Sin mutaciones AWS, sin SSM operativo, sin BAB ni BBR. Las únicas consultas AWS de
esta revisión fueron **de solo lectura** (§3.1).
Decisiones del propietario ya tomadas: **Q-L4-1** trail dedicado al sandbox, sin
tocar ningún trail existente; **Q-L4-2** A-12 íntegro, sin retirar el enmascarado
SSM; **Q-L4-3** verificación de solo lectura (§3.1). Regla del propietario sobre
PROD: las comprobaciones IAM respecto de PROD se hacen **EXCLUSIVAMENTE** mediante
`simulate-principal-policy` y lecturas; ninguna operación real contra recursos PROD.
Fecha: 2026-12-18. Cuenta `765761474007`, región `us-east-1`.
Sandbox: `bakata-sbx-c8-sandbox`, Lightsail nano, `3.89.147.155`, sin rol SSM,
**caduca 2026-12-19T19:41Z**.
Acto del expediente único: `ACT-SSM-TEST` (`docs/c8-pending-authorizations-dossier.md` §4).

**Objetivo medible:** durante A-12, con el agente SSM del sandbox parado y
enmascarado **más de 900 s**, obtener **cero eventos SSM atribuibles** en CloudTrail
(criterio A12-6, `docs/broker-unit-and-a12-window.md` §2.6).

## 0. Hallazgos de la revisión (resumen; detalle en §10)

1. **El instrumento previo no veía el tráfico `ssmmessages`.** `cloudtrail
   lookup-events` solo devuelve eventos de **gestión**; `CreateControlChannel`/
   `OpenControlChannel` (`ssmmessages`) y `RequestManagedInstanceRoleToken` son
   **eventos de datos**, no se registran por defecto y no aparecen en el historial.
   Confirmado en lectura (§3.1): 0 eventos `ssmmessages` con el agente PROD
   `Online`. Un «0» así es **vacuo**.
2. **Cobertura de CloudTrail ≠ agente detenido.** Demostrar que el instrumento
   ve eventos (selector + evento provocado visible) **no** demuestra que el agente
   estuviera parado: una lectura provocada no acredita ausencia de actividad. El
   colector exige ambas pruebas, por vías independientes y en toda la ventana (§3.4).
3. **Cero sin cobertura es FAIL, nunca PASS.** `Collector.compare` solo da PASS
   con una `Proof` sellada de cobertura y de agente detenido; sin instrumento, sin
   prueba o con prueba alterada devuelve `audit-coverage-unproven` (§3.3).
4. **Defecto del clasificador corregido:** el latido del nodo PROD
   (`BakataProdSSMRole/mi-…`, sin lista de recursos) se clasificaba `unresolved`
   aunque el nodo estuviera en `excluded_nodes`: **A12-6 daba FAIL falso** en esta
   cuenta compartida (24 latidos en 2 h). Ahora se excluye con motivo, solo para
   los eventos propios del agente (§3.5).
5. **L4 es necesario para A-12 tal como está escrito** (AE-6a): la decisión Q-L4-2
   mantiene A-12 íntegro (§10.2).
6. **Fallos de modo común** relevantes: misma cuenta y mismo CloudTrail que PROD,
   misma persona que configura, ejecuta y cuenta, y huérfanos si el sandbox caduca
   registrado (§10.1).
7. **Segunda revisión independiente (NO-GO de `63f72969`), corregida:** la carrera de
   latencia de CloudTrail se **aplica** en el colector (`LatestDeliveryTime ≥ T_COUNT`
   y `T_COUNT ≥ T_CLOSE + 900 s`); el muestreo del agente arranca en M-1 con la marca
   `t_stop`; la evidencia del agente lleva hash crudo por muestra y una lectura propia
   del servicio; el trail se vigila en `[T_OPEN, T_COUNT]`; la exclusión del nodo PROD
   queda atada a su rol esperado (§3.3–3.6).
8. Esta revisión la hace **el mismo autor**: cumple como revisión crítica, **no**
   como la revisión independiente que exige el runbook §3.6 (§10.5).

## 1. Aislamiento IAM: rol `bakata-sbx-c8-ssm`

### 1.1 Requisitos

| ID | Requisito |
|---|---|
| I-1 | Cero acceso a PROD: sin `BakataProdSSMRole`, sin roles ni recursos PROD, sin el bucket `bakata-control-storage-packagebucket-e2v3ayi3y7c3` ni el sandbox `bakata-sbx-c8-sandbox` |
| I-2 | Trust propio del sandbox |
| I-3 | Mínimo privilegio para un agente híbrido; sin `AmazonSSMManagedInstanceCore` (su política es más amplia) |
| I-4 | Sin `sts:AssumeRole`, `iam:*`, `s3:*`, `kms:*`, `secretsmanager:*`, `ssm:SendCommand`, `ssm:StartSession` ni `lightsail:*` |
| I-5 | Sin rol de PROD modificado: se registran digests antes y después de `BakataProdSSMRole` y del nodo PROD (solo lectura) |

### 1.2 Trust propuesto (a verificar en readback)

<!-- l4-role-trust -->
```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": {"Service": "ssm.amazonaws.com"},
    "Action": "sts:AssumeRole",
    "Condition": {
      "StringEquals": {"aws:SourceAccount": "765761474007"},
      "ArnEquals": {"aws:SourceArn": "arn:aws:ssm:us-east-1:765761474007:*"}
    }
  }]
}
```

**Límite honesto:** el principal de un rol de activación híbrida es el servicio
`ssm.amazonaws.com`; el trust **no puede** distinguir un nodo de otro. El
aislamiento real lo dan: la activación con `RegistrationLimit = 1` y caducidad
corta (§2.2), el secreto del código de activación, los permisos mínimos y el
`Deny`. «Trust propio» significa aquí **rol propio y condiciones de cuenta**, no
un principal exclusivo del sandbox.

### 1.3 Política inline propuesta, acotada por nodo (a validar con simulación)

`ssm:UpdateInstanceInformation` y `ssm:ListInstanceAssociations` admiten el tipo
de recurso `managed-instance` (referencia de autorización de AWS, leída el
2026-12-18). La política **no usa `Resource: "*"` para ellas**. Dos fases, porque
el `mi-…` solo existe tras registrarse:

**Fase 1, antes del registro** (nodo desconocido): acotada por la etiqueta
`bakata:env=sandbox` del nodo y con `Deny` explícito sobre el nodo PROD por ID
(una etiqueta se puede falsear; el `Deny` por ID no).
La propagación de la etiqueta de la activación al nodo **no está verificada**: si
no se propaga, el agente recibe `AccessDenied` y la fase 1 no sirve; se detecta en
la simulación y en el ensayo, nunca ampliando a `*`.

<!-- l4-role-policy-pre-registration -->
```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Sid": "DenyProdNode", "Effect": "Deny", "Action": ["ssm:*"],
     "Resource": "arn:aws:ssm:us-east-1:765761474007:managed-instance/mi-00a0a0f9c8820db5c"},
    {"Sid": "DenyEverythingElseSensitive", "Effect": "Deny",
     "Action": ["sts:*", "iam:*", "s3:*", "kms:*", "secretsmanager:*",
                "lightsail:*", "ssm:SendCommand", "ssm:StartSession",
                "ssm:GetParameter*", "ec2:*"],
     "Resource": "*"},
    {"Sid": "NodeHeartbeatTaggedSandboxOnly", "Effect": "Allow",
     "Action": ["ssm:UpdateInstanceInformation", "ssm:ListInstanceAssociations"],
     "Resource": "arn:aws:ssm:us-east-1:765761474007:managed-instance/*",
     "Condition": {"StringEquals": {"aws:ResourceTag/bakata:env": "sandbox"}}},
    {"Sid": "AgentChannels", "Effect": "Allow",
     "Action": ["ssmmessages:CreateControlChannel", "ssmmessages:CreateDataChannel",
                "ssmmessages:OpenControlChannel", "ssmmessages:OpenDataChannel"],
     "Resource": "*"}
  ]
}
```

**Fase 2, tras el registro** (con el `mi-…` ya leído): se sustituye por la
política de nodo exacto, sin dependencia de etiquetas. `<SANDBOX_NODE_ID>` es un
marcador que se sustituye por el `mi-…` leído; no es un identificador real.

<!-- l4-role-policy-post-registration -->
```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Sid": "DenyProdNode", "Effect": "Deny", "Action": ["ssm:*"],
     "Resource": "arn:aws:ssm:us-east-1:765761474007:managed-instance/mi-00a0a0f9c8820db5c"},
    {"Sid": "DenyEverythingElseSensitive", "Effect": "Deny",
     "Action": ["sts:*", "iam:*", "s3:*", "kms:*", "secretsmanager:*",
                "lightsail:*", "ssm:SendCommand", "ssm:StartSession",
                "ssm:GetParameter*", "ec2:*"],
     "Resource": "*"},
    {"Sid": "NodeHeartbeatExactNode", "Effect": "Allow",
     "Action": ["ssm:UpdateInstanceInformation", "ssm:ListInstanceAssociations"],
     "Resource": "arn:aws:ssm:us-east-1:765761474007:managed-instance/<SANDBOX_NODE_ID>"},
    {"Sid": "AgentChannels", "Effect": "Allow",
     "Action": ["ssmmessages:CreateControlChannel", "ssmmessages:CreateDataChannel",
                "ssmmessages:OpenControlChannel", "ssmmessages:OpenDataChannel"],
     "Resource": "*"}
  ]
}
```

`ssmmessages:*` no admite recurso por nodo: ese `Resource: "*"` es inevitable y
por eso el aislamiento de canales descansa en el trust, la activación y el `Deny`.
Si el agente pide otra acción y recibe `AccessDenied`, **el denegado es un evento
SSM atribuible**: el conjunto mínimo se fija en el ensayo previo a `T_MASK`.

**Protocolo de cambio de política (fase 1 → fase 2, o cualquier ajuste):**
1. Cambio solo antes de `T_OPEN`; ninguno dentro de la ventana (invalida la medición).
2. Cada versión se guarda con su SHA-256 en el acta y se **resimula entera**
   (§1.4 IV-2) antes y después de aplicarla; un cambio sin resimulación no cuenta.
3. Solo se amplía con decisión registrada del propietario; nunca por el atajo de un `AccessDenied`.
4. La relectura (`get-role-policy`) debe ser byte a byte la versión sellada.

### 1.4 Verificación (solo lectura y simulación; **nada real contra PROD**)

Regla del propietario: respecto de PROD solo se admite `simulate-principal-policy`
y lecturas. Ninguna escritura ni llamada real sobre recursos PROD (ni siquiera
para «probar» una denegación).

| # | Comprobación | PASS |
|---|---|---|
| IV-1 | `iam get-role`, `get-role-policy`, `list-attached-role-policies` | Trust y política = §1.2/§1.3 sellada; cero políticas gestionadas |
| IV-2 | `iam simulate-principal-policy` del rol del sandbox contra **cada** acción sensible y recurso PROD: `sts:AssumeRole` sobre `BakataProdSSMRole` y `BakataHostAgentExecutor`, `iam:PassRole`, `s3:*` sobre ambos buckets, `ssm:SendCommand`/`StartSession`/`GetParameter*`/`DeregisterManagedInstance` sobre el nodo PROD `mi-00a0a0f9c8820db5c`, `ssm:UpdateInstanceInformation` sobre el nodo PROD con y sin la etiqueta `bakata:env=sandbox` simulada | `explicitDeny` o `implicitDeny` en todas; `allowed` solo para el propio nodo |
| IV-3 | Lectura (digests) de trust y políticas de `BakataProdSSMRole` y del nodo PROD (`describe-instance-information`, `list-tags-for-resource`) **antes y después** | Idénticos |
| IV-4 | `simulate-principal-policy` de los principales existentes sobre `ssm:SendCommand` contra el ARN del nodo sandbox (solo lectura) y de la activación (`ssm:CreateActivation`, `iam:PassRole` sobre `bakata-sbx-c8-ssm`) | Lista conocida; cualquiera que lo permita se registra como riesgo en §10.1 |
| IV-5 | Enumeración de lo que aplicará al nodo al registrarse (lecturas, §3.1): asociaciones de State Manager, Default Host Management, Quick Setup, ventanas de mantenimiento, líneas base de parches | Ninguna aplica; si alguna aplica, se registra y se excluye del alcance antes de la ventana |

Las pruebas **positivas offline** de aislamiento (el rol del sandbox no puede
actuar sobre PROD) están en `scripts/test_bci_host_agent_a12.py`
(`RoleIsolationTests`): evalúan este mismo documento con un simulador local y no
llaman a AWS. La simulación real de IV-2 las repite contra la cuenta.

## 2. Registro del agente en la instancia del sandbox

### 2.1 Identidad verificable

El sandbox es Lightsail (no EC2): se registra con **activación híbrida**; el nodo
es un `mi-…` de tipo `ManagedInstance`.

| ID | Control |
|---|---|
| R-1 | Activación creada con `IamRole = bakata-sbx-c8-ssm`, `RegistrationLimit = 1`, caducidad ≤ 30 min y etiqueta `bakata:env=sandbox` |
| R-2 | El código de activación es **secreto**: se entrega por entrada estándar **a un bash raíz** (`sudo bash -s`, con el código en la línea que consume `read`; **nunca** como argumento de `sudo`, que lo vuelca a `auth.log` y al journal: S-4 observado el 2026-12-19) y **no** se guarda en Git, en historial de shell ni en logs; solo se registra el `ActivationId`. Tras registrar se hace un escaneo de fugas (`auth.log`, journal, logs del agente, `/tmp`) con el código como patrón por entrada estándar, validado con un control positivo del escáner. Reposición o re-registro del agente (reinstalación, nuevo `mi-…`) **invalida** la medición y obliga a actualizar alcance y política (§1.3) antes de reabrir |
| R-3 | Agente instalado como `.deb` (unidad `amazon-ssm-agent.service`, la que usa el runbook); se registra la URL de origen y el SHA-256 del paquete **antes** de instalar. AWS no publica un SHA-256: el valor publicado es la **firma GPG** (`.deb.sig`) con la clave de la huella `1C5B 395C BE5E 74E2 F1CA 2159 2784 DBF3 88D1 9D46`; firma o huella no válidas = STOP. Usar la URL regional (`s3.<region>.amazonaws.com/amazon-ssm-<region>/latest/…`): el bucket legado `ec2-downloads-windows` sirve un `latest` más antiguo (observado 2026-12-19). **Hallazgo L4 2026-12-19:** el Ubuntu 24.04 de Lightsail trae el agente como **snap** (`amazon-ssm-agent` 3.3.4793.0, activo, sin registrar) y el `preinst` del `.deb` se niega a instalar mientras el snap exista: hay que `snap remove --purge amazon-ssm-agent` antes de instalar y **reinstalar el snap en la reversión** (`snap install amazon-ssm-agent --classic`) para volver a la línea base |
| R-4 | Verificación del nodo: `describe-instance-information` → `ResourceType = ManagedInstance`, **`ActivationId` coincidente** (la identidad del nodo se valida por el `ActivationId` y el `IamRole`, no por la IP), `PingStatus = Online`, etiqueta de entorno; `RegistrationLimit` consumido 1/1. **Hallazgo L4 2026-12-19:** el agente informa su IP **privada** (`172.26.6.183`, Lightsail con NAT), no la pública `3.89.147.155`; `IPAddress` de `describe-instance-information` no sirve como control de identidad. La IP pública solo aparece como `sourceIPAddress` de los eventos de CloudTrail |
| R-5 | Sin credenciales de PROD en el host: `! -e /root/.aws`, sin variables `AWS_*`, sin SSO, sin IMDS (Lightsail no ofrece rol de instancia); la única identidad AWS del agente es la sesión de `bakata-sbx-c8-ssm` |
| R-7 | Antes de crear la activación: inventario base de `describe-activations`, `describe-instance-information` y `list-associations`; tras la reversión, diferencia contra ese inventario. Todo recurso creado lleva `bakata:component=c8-sandbox` y `bakata:temporary=true` (huérfanos localizables por etiqueta común) |
| R-8 | `iam:PassRole` sobre `bakata-sbx-c8-ssm` y `ssm:CreateActivation` solo para la identidad que ejecuta `L4-b`, medido con IV-4; sin Default Host Management ni Quick Setup (IV-5: no están configurados) |
| R-6 | El `mi-…` obtenido se escribe en el fichero de alcance `bakata-a12-scope-v1` (`sandbox_node`) y el nodo PROD en `excluded_nodes` con su registro de exclusión; el rol PROD esperado (`BakataProdSSMRole`) en `excluded_roles` |

### 2.2 Qué no hace el registro

No concede `SendCommand` desde ninguna identidad de Control ni de PROD; no crea
asociaciones, inventario ni parches; no instala nada más que el agente.

## 3. Observabilidad

### 3.1 Lecturas AWS de solo lectura (Q-L4-3 y calibración), 2026-12-18

Perfil de lectura, cuenta `765761474007`, `us-east-1`. Nada se mutó.

| Consulta | Resultado |
|---|---|
| Nivel de instancias gestionadas (`get-service-setting`) | `standard` (valor por defecto) |
| Instancias gestionadas | **1** (ManagedInstance, Online): el nodo PROD |
| Activaciones | Ninguna |
| `describe-trails --include-shadow-trails`; event data stores | **Ninguno** de ambos: la cuenta no tiene trail |
| Selectores de eventos | No hay trail que los tenga: la cuenta **no** registra eventos de datos |
| Asociaciones State Manager; Quick Setup; ventanas de mantenimiento | Ninguna / ninguno / ninguna |
| Default Host Management (`default-ec2-instance-management-role`) | Sin configurar (`$None`, por defecto) |
| `lookup-events` 60 min, `EventSource=ssm.amazonaws.com` | 21 eventos: 11 `UpdateInstanceInformation` (cada ~5 min), `ListInstanceAssociations`, `DescribeInstanceInformation`, `GetServiceSetting` |
| `lookup-events` 60 min, `EventSource=ssmmessages.amazonaws.com` | **0 eventos** con el agente PROD `Online` |
| Sandbox Lightsail `bakata-sbx-c8-sandbox` | running, `nano_3_0`, etiquetado `bakata:temporary=true` |

Hallazgos: (a) el «0» en `ssmmessages` es real y es la prueba de que sin eventos
de datos el instrumento está ciego a esa fuente; (b) en una consulta anterior
se obtuvo 0 en `ssm` por un artefacto de interpolación de argumentos de
PowerShell al pasar `--lookup-attributes`; con el atributo entrecomillado o por
`--cli-input-json` (la forma del colector) el latido sí es visible. Toda
calibración debe hacerse **con el propio colector**, no con la CLI a mano;
(c) la cuenta no tiene trail previo, así que «no modificar el existente» se
cumple por construcción.

### 3.2 Decisión Q-L4-1: trail dedicado (propuesta SIN aplicar)

Un trail propio del sandbox, **solo con selectores de eventos de datos**
(`AWS::SSMMessages::ControlChannel`, `AWS::SSM::ManagedNode`), sin eventos de
gestión (esos se leen del historial de eventos, que ya funciona). No se crea,
modifica ni detiene nada existente.

Selectores avanzados propuestos (`<SANDBOX_NODE_ID>` es marcador):

```json
[
  {"Name": "sbx-ssmmessages-channels", "FieldSelectors": [
    {"Field": "eventCategory", "Equals": ["Data"]},
    {"Field": "resources.type", "Equals": ["AWS::SSMMessages::ControlChannel"]},
    {"Field": "userIdentity.arn",
     "StartsWith": ["arn:aws:sts::765761474007:assumed-role/bakata-sbx-c8-ssm/"]}]},
  {"Name": "sbx-ssm-managednode", "FieldSelectors": [
    {"Field": "eventCategory", "Equals": ["Data"]},
    {"Field": "resources.type", "Equals": ["AWS::SSM::ManagedNode"]},
    {"Field": "resources.ARN",
     "StartsWith": ["arn:aws:ssm:us-east-1:765761474007:managed-instance/<SANDBOX_NODE_ID>"]}]}
]
```

**Por qué no se filtra por ARN de canal:** el ARN de `ControlChannel` es
`arn:aws:ssmmessages:…:control-channel/<uuid>` y **no contiene el nodo**; un
filtro por `resources.ARN` en ese tipo solo puede **ocultar** eventos. El alcance
de canales se logra por `userIdentity.arn` (la sesión asumida del rol del
sandbox). El colector **rechaza** (`selector-filters-control-channel-arn`) un
trail que filtre canales por ARN (se mantiene: en el ensayo del 2026-12-19 el ARN
real fue `control-channel/<mi-…>`, es decir, para nodos híbridos sí contiene el id
del nodo, pero un filtro por ARN sigue pudiendo ocultar eventos y no se relaja).

**Verificado en el ensayo L4 del 2026-12-19 (trail real, `eventVersion 1.11`):**

| Hecho | Observación | Tratamiento en el colector |
|---|---|---|
| Fuente de los eventos de canal | `CreateControlChannel` y `OpenControlChannel` llegan con **`eventSource = ssm.amazonaws.com`** (el tipo de recurso es `AWS::SSMMessages::ControlChannel`); no con `ssmmessages.amazonaws.com` | `DATA_SOURCES` admite ambas fuentes; no se filtra por `eventSource` en los selectores |
| ARN de `ManagedNode` | `arn:aws:ssm:<región>:<cuenta>:managed-instance/<mi-…>` (el selector `StartsWith` por el nodo funciona) | — |
| `RequestManagedInstanceRoleToken` | **`userIdentity.type = Unknown`**, solo `accountId`; sin ARN ni sesión; la evidencia nativa es `resources[0].ARN` (nodo) | Se atribuye al sandbox **solo** si es ese evento, la identidad no tiene más campos que `accountId`/`type`, la cuenta coincide con `recipientAccountId` y `resources` es exactamente un `ManagedNode` (misma región/cuenta) igual a `sandbox_node`; otro nodo excluido = `excluded` (S-1 en ventana); otro nodo = `unresolved`. Cualquier otra forma **aborta con razón precisa** (`unknown-identity-unexpected-event`, `-unexpected-fields`, `-account-mismatch`, `-no-node-evidence`); nunca se ignora. El enlace nodo→rol lo comprueba la lectura propia del servicio (`IamRole` ∈ `agent_roles`, si no `service-read-role-mismatch`) |
| Token en el reinicio | El token del rol **no** se pidió en un reinicio con credenciales en caché (se pidió ~50 s antes, en el refresco periódico); los eventos de canal sí aparecen en cada reinicio. Medido 2026-12-20 (obs14, agente 3.3.6133.0): el refresco es cada 30 min anclado a la última obtención (`Next credential rotation will be in 29.998 min`); el reinicio de M-1 con caché no pidió token y el siguiente refresco cayó fuera de la ventana previa de 13 min | El control del primer reinicio exige eventos de **canal**; el de token se exige en la ventana previa completa (criterio existente). El runner fija una espera previa >30 min (`LEAD_SECONDS = 1920 s`, mínimo 1860 s) para que la ventana `[T_OPEN, T_MASK)` cruce el refresco periódico; no se toca la caché del agente ni el colector |
| `userIdentity.onBehalfOf` | Toda sesión del operador por IAM Identity Center (SSO) lleva `onBehalfOf = {userId, identityStoreArn, identityCenterInstanceArn}` en sus eventos de gestión (`LookupEvents`, `GetTrail*`, `PutEventSelectors`…). El ensayo L4 del 2026-12-19 (`c09cabdd`) abortó con `invalid-page-event-attribution` en la primera página porque el conjunto cerrado de campos de identidad no lo admitía | Se admite **validado, no ignorado** (`fix/a12-meter-identity`): solo en `AssumedRole`; exactamente esas tres claves; `userId` UUID (con prefijo opcional de 10 hex), `identityStoreArn` = `arn:<partición>:identitystore::<cuenta>:identitystore/d-<10 hex>`, `identityCenterInstanceArn` = `arn:<partición>:sso:::instance/ssoins-<16 hex>`, ambas en la partición de la sesión. Si no, FAIL con razón constante: `invalid-identity-on-behalf-of-{type,shape,user-id,identity-store-arn,instance-arn,partition}` (nunca se repite el valor del evento). No cambia la clasificación: la exención `exempt` sigue ligada al ARN/`principalId`/cuenta exactos de la sesión del colector |
| `userIdentity.inScopeOf` | `OpenControlChannel` (y los eventos de canal del nodo) llevan `inScopeOf = {issuerType: "AWS::SSM::ManagedInstance", credentialsIssuedTo: <ARN managed-instance>}` | Se admite **validado**: solo en `AssumedRole`; exactamente esas dos claves; `issuerType` en un conjunto cerrado; `credentialsIssuedTo` = `arn:<partición>:ssm:<región>:<cuenta>:managed-instance/mi-<17 hex>` que **es** la sesión (`assumed-role/<rol>/<mi-…>`), de la misma cuenta y partición. Razones: `invalid-identity-in-scope-of-{type,shape,issuer-type,credentials-issued-to,session-mismatch}` |
| Miembros de identidad desconocidos | — | Cualquier otro miembro de `userIdentity` (aunque acompañe a uno válido) → `invalid-identity-unknown-field`; el conjunto no se abre por pase libre (`**extra`) |
| `RegisterManagedInstance` | Llega con `userIdentity.type = Unknown` y solo `accountId` (ocurre en el registro, antes de que el nodo tenga credenciales de rol) | **No se admite** (el tipo `Unknown` solo se acepta en la lectura de datos del trail, §3.2, para `RequestManagedInstanceRoleToken`). El colector sí consulta `LookupEvents` por `ssm.amazonaws.com`/`ssmmessages.amazonaws.com` en la ventana: un `RegisterManagedInstance` dentro de ella abortaría la exportación (`invalid-page-event-attribution`, falla cerrado). El registro ocurre antes de `T_OPEN`; verificado el 2026-12-19 que la página `ssm` de L4-e lo rechaza por este motivo, y que las páginas con solo `UpdateInstanceInformation` y lecturas del operador sí se aceptan |
| Latencia de selectores | Un reinicio ~80 s después de `put-event-selectors` **no** dejó eventos de datos; los de ~28 min después sí | `SELECTOR_ACTIVATION_S = 600`: ver §3.4 (A) |

Almacenamiento y comandos (**preparados, NO ejecutados**; cada uno exige `L4-c`):

| # | Comando (no aplicado) | Notas |
|---|---|---|
| T-1 | `aws s3api create-bucket` de `bakata-sbx-c8-ssm-trail` (nombre propuesto) + bloqueo de acceso público + SSE-S3 + ciclo de vida de 7 días | Bucket propio con prefijo `bakata-sbx-`; nunca el bucket de PROD |
| T-2 | `aws s3api put-bucket-policy`: `cloudtrail.amazonaws.com` con `s3:GetBucketAcl` y `s3:PutObject` en `AWSLogs/765761474007/*`, condicionado por `aws:SourceArn` = ARN del trail y `s3:x-amz-acl=bucket-owner-full-control` | Lectura del bucket solo para la identidad del colector |
| T-3 | `aws cloudtrail create-trail --name bakata-sbx-c8-ssm-trail --s3-bucket-name bakata-sbx-c8-ssm-trail --no-is-multi-region-trail --no-include-global-service-events --enable-log-file-validation` | Una región, sin eventos globales |
| T-4 | `aws cloudtrail put-event-selectors --trail-name bakata-sbx-c8-ssm-trail --advanced-event-selectors file://selectors.json` | Selectores de arriba; sin selectores de gestión |
| T-5 | `aws cloudtrail start-logging --name bakata-sbx-c8-ssm-trail` | Debe estar logueando **antes** de `T_OPEN` (`StartLoggingTime ≤ T_OPEN`) |

Reversión: V-5 (§5): `stop-logging`, exportar evidencia cruda, `delete-trail`,
vaciar y borrar el bucket. Sin esto no hay huérfano de coste.

**Coste incremental estimado (no verificado):** eventos de datos de CloudTrail
USD 0,10 por 100 000 eventos entregados (tarifa pública leída hoy). El volumen
esperado es de decenas a cientos de eventos por ensayo (aperturas de canal y
tokens de rol por reinicios del agente) ⇒ **< USD 0,01**, más almacenamiento
S3 despreciable por el ciclo de 7 días. SSM: nivel `standard`, un segundo nodo
híbrido sin coste de nivel (tarifa del nivel avanzado no aplicable y no
verificada). El coste de mantener el sandbox es aparte (Lightsail nano ≈ USD 5/mes,
no verificado). No hay otra partida.

**Justificación:** sin eventos de datos el cero en `ssmmessages` es vacuo (§0.1),
y A12-6 no puede cumplirse sin demostrarlo. El trail dedicado es la forma de
medirlo sin tocar infraestructura de PROD; el coste es marginal.

### 3.3 Colector y lector del trail

`infra/host-agent/host_agent_a12.py` ya no confía en `lookup-events` para todo:

| Fuente | Vía | Qué prueba |
|---|---|---|
| Gestión `ssm`/`ssmmessages` | `lookup-events` (historial) | Eventos de gestión |
| Datos (`ssmmessages`, `RequestManagedInstanceRoleToken`) | Lector del trail: `list-objects-v2` + `get-object` sobre el bucket del trail | Eventos de datos; límites estrictos de objetos, bytes y descompresión; solo `eventCategory=Data` de fuentes SSM, cuenta y región propias; id duplicado distinto = abortar |
| Cobertura | `get-trail`, `get-event-selectors`, `get-trail-status` (solo lectura) | Trail del sandbox, `IsLogging`, sin `LatestDeliveryError`, `StartLoggingTime ≤ T_OPEN`, **`LatestDeliveryTime` presente y ≥ `T_COUNT`**, selectores que cubren ambos tipos y la identidad/nodo del sandbox |
| Cobertura sostenida | `lookup-events` con `EventSource=cloudtrail.amazonaws.com` en `[T_OPEN, T_COUNT]` | **Cero** eventos que no sean de solo lectura (`StopLogging`, `StartLogging`, `UpdateTrail`, `PutEventSelectors`, `DeleteTrail`…): una parada y reposición del trail dentro de la ventana dejaría sana la lectura final; si hay alguno, FAIL `trail-changed-in-window`. Las lecturas propias del colector no cuentan. **Asentamiento de selectores:** ninguna mutación en `[T_OPEN − SELECTOR_ACTIVATION_S, T_OPEN)` y `StartLoggingTime ≤ T_OPEN − SELECTOR_ACTIVATION_S`, si no FAIL `selectors-not-settled-before-t-open` |
| Estado del servicio | `ssm describe-instance-information` filtrado por el nodo (solo lectura), tomado por el colector | `ManagedInstance`, `Online` tras `T_RESTORE`, `LastPingDateTime ≥ T_RESTORE` y ≥ cualquier último latido declarado en la evidencia del agente; `IamRole` ∈ `agent_roles` (`service-read-role-mismatch`) |
| Lecturas propias | Los eventos de gestión de las lecturas de solo lectura del propio colector/muestreador (`DescribeInstanceInformation`, `LookupEvents`, `GetTrail*`, `GetEventSelectors`, lecturas de objetos del trail) | Categoría **`exempt`** (aparece en el informe con su motivo, no en `attributable`/`unresolved`): ver §3.5 |

Todas las operaciones del transporte son lecturas (`get-`, `list-`, `lookup-`,
`describe-`); una prueba lo verifica. Las exportaciones llevan sello HMAC, cadena de hashes por
objeto y lista de claves S3; dos exportaciones consecutivas deben ser idénticas.

### 3.4 Cobertura del instrumento frente a agente detenido

Son **dos pruebas distintas** y el colector exige las dos
(`Collector.prove_instrument`); sin ambas la medición se detiene:

**(A) Cobertura (el instrumento vería el evento).**
- ≥ 2 latidos `UpdateInstanceInformation` atribuibles en `[T_OPEN, T_MASK)` y ≥ 1 en
  `[T_RESTORE, T_COUNT]`, leídos con el mismo colector. Con menos, STOP: **«instrumento ciego»**.
- ≥ 1 evento de datos de canal y ≥ 1 de `RequestManagedInstanceRoleToken`
  atribuibles en cada lado. El reinicio del agente al inicio y tras
  `unmask`/`start` (M-1/M-8) provoca los eventos de **canal**; con credenciales
  en caché **no** pide token. El token de rol llega en el refresco periódico
  del agente (medido: cada 30 min, obs14); por eso las esperas previa
  (`LEAD_SECONDS = 1920 s`, mínimo 1860 s) y posterior (`POST_SECONDS = 1920 s`)
  superan ese ciclo.
- **Primer reinicio visto:** ≥ 1 evento de datos de **canal** atribuible dentro de
  `FIRST_RESTART_WINDOW_S` = 300 s tras `T_OPEN` (el reinicio de M-1 se hace justo
  después de registrar `T_OPEN`). Un trail cuyos selectores aún no estaban activos
  deja ese reinicio sin rastro y es un instrumento ciego: FAIL
  `instrument-blind-first-restart`, aunque un reinicio posterior sí se vea.
- **Asentamiento de selectores:** `SELECTOR_ACTIVATION_S` = 600 s entre el último
  `StartLogging`/cambio de selectores del trail y `T_OPEN` (el ensayo mostró que
  80 s no bastan y 28 min sí; 600 s es un margen **no medido**). Antes de fijar
  `T_OPEN` se espera, con reintentos de backoff exponencial acotados (15 s hasta
  120 s) y un tiempo máximo, con el comando de solo lectura
  `python infra/host-agent/host_agent_a12.py await-selectors --account <cuenta>
  --region <región> --trail-name <trail> [--timeout-s 1800]`: devuelve PASS cuando
  han pasado `SELECTOR_ACTIVATION_S` desde el último cambio, y FAIL
  `selector-activation-timeout` si no se alcanza dentro del tiempo máximo. Una
  mutación del trail durante la espera reinicia la cuenta.
- Trail del sandbox verificado según §3.3.

**(B) Agente detenido durante TODA la ventana (evidencia complementaria).**
Una lectura provocada prueba (A), **no** la ausencia de actividad del agente. Por
eso el operador muestrea, a ≤ 120 s, **desde M-1 (`T_OPEN`) hasta `T_COUNT`**, un
registro `bakata-a12-agent-state-v1` (copia cruda de cada salida fuera de Git) con
tres vías independientes. Cada muestra lleva el SHA-256 de la salida cruda del host
y de la del servicio (`raw_sha256`, único por muestra): el revisor las contrasta con
los ficheros guardados. Como las filas normalizadas son **autodeclaradas**, el
colector añade su **propia lectura** del servicio (§3.3) y la cruza con la evidencia:

| Vía | Dato muestreado | Durante la ventana debe ser |
|---|---|---|
| Host | `systemctl is-active/is-enabled`, nº de procesos SSM, nº de conexiones del agente, última línea de log, contador de latidos locales | `inactive`, `masked`, 0, 0, sin línea nueva, contador sin cambio |
| Servicio SSM (lectura) | `describe-instance-information`: `PingStatus`, `LastPingDateTime` | `LastPingDateTime ≤ T_MASK`; `ConnectionLost` pasados 900 s |
| CloudTrail | Cero `UpdateInstanceInformation` atribuibles | 0 (parte del cómputo A12-6) |

Además, controles positivos **antes y después por vías independientes**: unidad
`active` + procesos + conexiones + `Online` + avance de `LastPingDateTime` y de
los latidos locales en ambos lados.

**Transición de parada.** El muestreo corre desde M-1, de modo que hay muestras con
el agente vivo, otras mientras se detiene y otras ya detenido. La marca `t_stop`
(instante inmediatamente anterior a emitir M-3, en el fichero
`bakata-a12-instrument-v1`) separa las fases: antes de `t_stop` todas las muestras
muestran el agente corriendo; entre `t_stop` y `T_MASK` (como máximo 300 s) es la
**transición** y no se exige estado; desde `T_MASK` hasta `T_CLOSE` todas deben
mostrarlo detenido y sin actividad. El contador de latidos locales de referencia es
el de la última muestra anterior a `T_MASK`.

El colector rechaza: series con huecos > 120 s en la ventana, primera muestra a más
de 120 s de `T_OPEN`, última muestra con el agente vivo a más de 120 s de `t_stop`,
ventana ≤ 900 s, cualquier muestra con agente vivo, actividad local o latido de
servicio dentro de `[T_MASK, T_CLOSE]`, contador local que retrocede, hashes crudos
ausentes, mal formados o repetidos, la ausencia de controles y una lectura propia del
servicio que contradiga la evidencia.

### 3.5 Tratamiento de eventos de PROD y `unresolved` (sin contradicción S-1/MC-1)

| Evento | Tratamiento | Efecto |
|---|---|---|
| Latido de fondo del propio nodo PROD (`UpdateInstanceInformation`, `ListInstanceAssociations`) con el nodo en `excluded_nodes` y motivo, **emitido por el rol PROD esperado** (`excluded_roles`: emisor de la sesión y ARN del actor coinciden, misma cuenta) y con `instanceId` igual al nombre de sesión | `excluded` con motivo, listado en el informe | No cuenta; **no** es STOP |
| El mismo latido emitido por **otro rol** (humano o de otra cuenta) con el nombre de sesión del nodo PROD, o sin `excluded_roles` en el alcance | `unresolved`: el nombre de sesión no basta | FAIL / STOP S-6 |
| Cualquier **otro** evento que nombre un nodo excluido (p. ej. `SendCommand` sobre PROD) | Sigue `excluded` en el recuento, pero el veredicto es **FAIL `prod-node-activity-in-window`** | STOP S-1 |
| `unresolved` (no atribuible a sandbox ni a un nodo excluido) | Cuenta como no cero | FAIL / STOP S-6 |
| **Lectura de solo lectura del propio colector/muestreador** (`DescribeInstanceInformation`, `LookupEvents`, `GetTrail`, `GetEventSelectors`, `GetTrailStatus`, lecturas de objetos del trail; lista cerrada): `userIdentity` de sesión asumida con **el ARN, el `principalId` y la cuenta exactos de la identidad que el colector verificó con `GetCallerIdentity`**, `readOnly = true`, y que no nombra más nodo que el del sandbox | Categoría **`exempt`**, con motivo en el informe (`collector-read`); no cuenta | No es STOP. **No** exime: otra identidad (aunque tenga el mismo nombre de rol o esté en otra cuenta), mutaciones (`SendCommand`…), operaciones fuera de la lista, lecturas que nombren un nodo PROD/excluido, ni el rol PROD |
| Evento con **`userIdentity.type = Unknown`** | Solo `RequestManagedInstanceRoleToken` con evidencia de nodo (§3.2); ver allí el tratamiento | Cualquier otra forma aborta con razón precisa |

**Quien muestrea el estado del servicio (§3.4 B) debe usar la misma identidad
asumida con la que corre el colector** (misma sesión de rol/credenciales
congeladas); un muestreo con otra identidad no es `exempt` y rompe A12-6 porque
`DescribeInstanceInformation` queda registrado en CloudTrail dentro de la ventana
(comprobado el 2026-12-19: sin la exención, una lectura filtrada por el nodo sale
`attributable` y una sin filtro `unresolved`).

`excluded_nodes`, `excluded_roles` y el motivo se congelan (digest en el acta) **antes de `T_OPEN`**;
una exclusión añadida después invalida la medición. Así MC-1 (ruido de PROD) no
produce falsos FAIL, S-1 (actividad de PROD) sigue deteniendo, y una exclusión mal
escrita queda visible en el informe.

### 3.6 Exportación de evidencia (antes de V-5)

| Artefacto | Destino | Regla |
|---|---|---|
| JSON del colector (dos exportaciones), páginas, objetos S3 del trail y cadenas de hashes | Expediente privado **fuera de Git** en el equipo del propietario | Hash en el acta; **antes de V-5** (el trail y su bucket se borran) y nunca solo en la instancia |
| Marcas `T_OPEN`, `t_stop`, `T_MASK`, `T_FLOW`, `T_CLOSE`, `T_RESTORE`, `T_COUNT` | Mismo expediente | Persistidas **antes** de reponer SSM; orden `T_OPEN < t_stop ≤ T_MASK ≤ T_CLOSE < T_RESTORE ≤ T_COUNT`, `T_MASK − t_stop ≤ 300 s` |
| Registros `bakata-a12-agent-state-v1` y salidas crudas (cuyo SHA-256 va en cada muestra) | Mismo expediente | Sin código de activación |
| `describe-instance-information` en cada hito | Mismo expediente | Sin código de activación |

**Carrera de latencia de CloudTrail (aplicada por el colector):**
`Instrument.parse` rechaza `T_COUNT < T_CLOSE + 900 s` (`count-before-delivery-margin`);
el trail entrega en bloques de ~5 min y `get-trail-status` debe dar un
`LatestDeliveryTime` **presente y ≥ `T_COUNT`** (`trail-delivery-unproven` si falta,
`trail-delivery-stale` si es anterior) antes de contar. Un cero tomado antes de esa
entrega no vale. Con la entrega posterior a `T_COUNT` y 900 s de margen, un evento
de la ventana ya habría sido entregado salvo un retraso mayor, que sigue siendo un
riesgo residual no eliminado (`T_COUNT` más tardío lo reduce).

## 4. Enmascarar o parar el agente más de 900 s, y restaurar

Se ejecuta **solo en el sandbox** y, dentro de A-12, es el acto `ACT-A12-MASK-SBX`
(AE-6a); L4 no lo concede (§9). **No se retira el enmascarado SSM** (Q-L4-2).

| Paso | Acción | Verificación |
|---|---|---|
| M-1 | Registrar `T_OPEN`; estado: `is-active`, `is-enabled`, `pgrep -a ssm`, reloj `chronyc tracking` ≤ 5 s; **arrancar el muestreo `bakata-a12-agent-state-v1` (§3.4 B), que ya no se interrumpe hasta `T_COUNT`**; **reiniciar el agente** (en los 300 s siguientes a `T_OPEN`) para provocar eventos de datos de control | Marca persistida; primera muestra ≤ 120 s después de `T_OPEN`; `StartLoggingTime ≤ T_OPEN − SELECTOR_ACTIVATION_S` (`await-selectors` antes de fijar `T_OPEN`); eventos de canal del primer reinicio visibles |
| M-2 | Control positivo (§3.4 A): latidos y eventos de datos; el token de rol llega en el refresco periódico (≤ 30 min) dentro de la espera previa | ≥ 2 latidos y ≥ 1 evento de cada familia de datos |
| M-3 | Registrar `t_stop`; `systemctl stop amazon-ssm-agent`; `systemctl mask amazon-ssm-agent` | `inactive` + `masked`; **ningún** proceso `amazon-ssm-agent`, `ssm-agent-worker` ni `ssm-session-worker`. Con el snap retirado (R-3) no hay otra unidad; si el snap estuviera presente, su unidad es `snap.amazon-ssm-agent.amazon-ssm-agent.service` y `systemctl stop/mask amazon-ssm-agent` **no la afecta** (MC-7) |
| M-4 | Retirar y sellar las credenciales SSM de disco (A12-2) | `! -r` en verde |
| M-5 | `T_MASK` = instante en que M-3 y M-4 verifican (≤ 300 s tras `t_stop`); el muestreo **continúa** (no se arranca aquí: ya corre desde M-1); persistir | Marca anterior a cualquier espera |
| M-6 | Esperar `T_MASK + 901 s` como mínimo (referencia 1171 s) | `T_FLOW − T_MASK > 900` |
| M-7 | `T_CLOSE`; persistir marca y muestreo **antes** de reponer | `is-active` = inactive hasta aquí |
| M-8 | `systemctl unmask amazon-ssm-agent`; `systemctl start amazon-ssm-agent` (genera de nuevo eventos de datos); reponer credenciales; `T_RESTORE` | `PingStatus = Online`; latido atribuible y eventos de datos posteriores |
| M-9 | Fijar `T_COUNT ≥ T_CLOSE + 900 s` y `≥ T_RESTORE`; esperar a la entrega del trail; detener el muestreo; exportar (§3.6) | `LatestDeliveryTime ≥ T_COUNT`; sin eventos de cambio del trail en `[T_OPEN, T_COUNT]` |

Sin impacto en PROD por construcción: el nodo PROD `mi-00a0a0f9c8820db5c` no se
toca; solo se leen sus digests (IV-3). Eventos en `[T_RESTORE, …)` quedan fuera
de la ventana contada.

**Contingencia** (restauración fuera de plan): `unmask` y `start` por el canal
SSH del sandbox; la autoridad `SendCommand` sigue cerrada.

## 5. Reversión (independiente de que exista la instancia)

Orden obligatorio; todo es del sandbox:

| # | Paso | Readback |
|---|---|---|
| V-1 | `ssm deregister-managed-instance` del `mi-…` del sandbox | Ausente en `describe-instance-information` |
| V-2 | `ssm delete-activation` (si no caducó) | `describe-activations` sin ella |
| V-3 | En el host: `systemctl stop`, `unmask`, `apt purge amazon-ssm-agent`; borrar el estado de registro (`/var/lib/amazon/ssm`) | Unidad ausente |
| V-4 | Retirar `bakata-sbx-c8-ssm`: borrar política inline, luego rol | `get-role` → `NoSuchEntity` |
| V-4b | **Exportar la evidencia cruda** (§3.6) y verificar su hash | Hash en el acta **antes** de V-5 |
| V-5 | Trail dedicado (Q-L4-1): `stop-logging`, `delete-trail`, vaciar y borrar el bucket del trail | `describe-trails` sin él; bucket ausente |
| V-6 | Verificar PROD sin cambios (IV-3) | Digests idénticos |
| V-7 | Diferencia contra el inventario base (R-7) y búsqueda por etiqueta común `bakata:component=c8-sandbox` | Cero huérfanos (activaciones, nodos, rol, trail, bucket) |

**Huérfanos:** si el sandbox caduca con el agente registrado, el registro, la
activación y el rol **quedan en la cuenta**. V-1, V-2, V-4 y V-5 se hacen por API
y **no dependen del host**; se programan **antes** de la caducidad y se verifican
después. Reposición o re-registro del agente deja un `mi-…` nuevo: el inventario
base (R-7) los detecta por diferencia.

## 6. Criterios PASS / FAIL

| ID | Condición | PASS | FAIL |
|---|---|---|---|
| L4-1 | Aislamiento IAM | IV-1…IV-4 conformes; rol sin acceso a PROD | Cualquier `allowed` sobre recurso PROD; política gestionada adjunta |
| L4-2 | Registro | R-1…R-6 conformes; 1/1 registro | Nodo no identificable, segundo registro, credencial PROD hallada |
| L4-3 | Instrumento válido | `prove_instrument` PASS: cobertura del trail, ≥ 2 latidos antes y ≥ 1 después, eventos de datos de ambos tipos a ambos lados, **y** evidencia de agente detenido toda la ventana | Cualquiera de ellos ausente: «instrumento ciego», sin medición |
| L4-4 | Enmascarado | `inactive` + `masked`, sin procesos, credenciales selladas, > 900 s | Reactivación, proceso residual, espera ≤ 900 s |
| L4-5 | Cero eventos | `attributable = 0` y `unresolved = 0`, ambas fuentes, páginas completas, dos exportaciones idénticas | Algún evento atribuible o no resuelto; página fallida; exportaciones distintas |
| L4-6 | Restauración | `Online` y latido posterior; tiempo medido | Sin latido tras `T_RESTORE` |
| L4-7 | Reversión | V-1…V-6 verificados | Recurso sandbox residual o PROD alterado |

Resultado global: **PASS solo si L4-1…L4-7 son PASS.** Un cero sin cobertura
demostrada es **FAIL**, no PASS parcial: ya no existe un PASS con `ssmmessages`
sin medir.

## 7. Criterios STOP

| # | STOP |
|---|---|
| S-1 | Cualquier evento, error o referencia que implique el nodo PROD, `BakataProdSSMRole` o un recurso PROD, **salvo** el latido de fondo del nodo PROD ya excluido con motivo (§3.5) |
| S-2 | Los digests PROD (IV-3) cambian |
| S-3 | Control positivo = 0 o evidencia de agente detenido incompleta (instrumento ciego) |
| S-4 | El código de activación aparece en un log, historial o ruta persistente |
| S-5 | `RegistrationLimit` superado o segundo nodo registrado |
| S-6 | `unresolved > 0` por ruido de otros nodos que no se puede excluir con motivo |
| S-7 | Skew de reloj > 5 s |
| S-8 | Margen hasta la caducidad insuficiente: quedan menos de 90 min tras `T_COUNT` para la reversión |
| S-9 | Cualquier uso de SSM por operadores durante `[T_MASK, T_CLOSE]` |
| S-11 | Cambio de política, re-registro o reposición del agente dentro de la ventana |
| S-10 | El propietario interrumpe, o falla un paso de reversión: se detiene y se escala, sin reintento ciego |

## 8. Cronología y límite de caducidad

Duración mínima estimada de un **ensayo L4 autónomo** (calibración, sin flujo
del Host Agent): control positivo 15 min, ventana ≥ 20 min, latencia CloudTrail
≥ 15 min, dos exportaciones separadas 300 s, restauración y reversión ≈ **2 h**
(estimación no verificada). La ventana A-12 completa presupuesta 3 h
(`T_CLOSE = T0 + 3 h`) más conteo. Con la caducidad en `2026-12-19T19:41Z`, el
inicio de cualquier ejecución debe dejar ≥ 90 min tras `T_COUNT` (S-8). Un
ensayo L4 autónomo **no sustituye** A-12 y su resultado **no cuenta** como
evidencia de A-12.

### 8.1 Desviaciones observadas en la ejecución L4 (run4, 2026-12-19)

Registro de lo ocurrido; **no modifica ningún criterio de §6/§7** ni rebaja
umbrales. Evidencia fuera de Git en `%TEMP%\opencode\l4-evidence\` (`run4/`,
manifiesto `run4-evidence-manifest.sha256`). Colector: `3ad63a1c`. Resultado de
run4: L4-a…L4-e en PASS. Reconstruido de los ficheros de evidencia; donde la
causa raíz no consta en ellos se indica.

| # | Desviación | Qué ocurrió | Por qué no flexibiliza un criterio | Efecto en A12-4 |
|---|---|---|---|---|
| D-1 | `T_MASK` en segundo entero | `LookupEvents` resuelve a segundos. `T_MASK` real = `04:46:47.907523Z`; la consulta del colector usó `start = 04:46:48.000000Z` (redondeo **hacia arriba**, ventana más corta). La ejecución con el `T_MASK` fraccionario (`run4/L4c-collector-result-strict-tmask-04-46-47.907523.json`) devolvió `FAIL` (`invalid-page-event-attribution`) y **se conserva como evidencia**; no se borró ni se reinterpretó | `T_CLOSE − T_MASK` real = 1300,0 s > 900 s; el redondeo no recorta la espera medida y el intervalo contado `[T_MASK, T_CLOSE]` queda **contenido** en el consultado (el límite superior `05:08:27.918150Z` no se redondeó). Los criterios L4-4/L4-5 se evalúan sobre los marcadores reales | La ventana A12-4 debe fijar `T_MASK` y `T_CLOSE` con redondeo explícito en el acta (inicio ↑, fin sin ampliar) y conservar toda ejecución `FAIL` del colector |
| D-2 | Normalización de decimales (Python 3.10) | El agente emite `last_log` con fracciones de segundo recortadas (p. ej. `…40.4068Z`). Python 3.10.6 (`datetime.fromisoformat`) no admite 4 dígitos fraccionarios (se comprobó: `ERR Invalid isoformat string`). Se rellenó a 6 dígitos (`…40.406800Z`) en `agent-state.json` | Se **preservó el original** (`agent-state.original-unpadded.json`, SHA-256 `056a0baf…3f36`) junto al normalizado (`agent-state.json`, `ee39e2fd…3289`); difieren solo en 73 valores de `last_log` (146 líneas) y el `raw_sha256` de cada muestra sigue apuntando al crudo. Misma instantánea, mismos 73 muestreos, `max_gap_s = 120` | En la ventana: el normalizador debe ser determinista, hacerse **antes** de `prove_instrument` y archivar ambos ficheros con su hash; el colector en 3.10 requiere 3 o 6 dígitos |
| D-3 | Primer intento abortado | Antes de run4 hubo intentos que no completaron L4-d: `retry` (calibración sin parar el agente; `data_names_pre/post: FAIL MeterError: unexpected-trail-record`, 02:36–03:09Z) y `run3` (sin registro del orquestador L4-d; ficheros de depuración `dbg_attrib.py`/`dbg2.py`; retirada completa a 03:47Z). Causa raíz de `run3` **no consta** en la evidencia más allá de la depuración de la atribución de eventos | Un FAIL no se convirtió en PASS por repetir: cada intento se retiró (V-1…V-6) y run4 es un **acto nuevo** con trail, activación y muestreo propios; los resultados de `retry`/`run3` se conservan y no se mezclan con run4 (`broker-unit…` §4.3 punto 6) | Ningún dato de `retry`/`run3` cuenta como evidencia. Todo intento previo de la ventana se archiva y declara |

**Consecuencia para A12-4 (verificada en vivo el 2026-12-19):** L4-e retiró por
completo el instrumento (`describe-trails` = `[]`, rol `bakata-sbx-c8-ssm` →
`NoSuchEntity`, único nodo SSM = PROD, agente `.deb` purgado). La ventana A12-4
no puede abrirse sobre la evidencia de L4: exige recrear rol, registro y trail
(L4-a…L4-c, cada uno con su propia autorización, §9) y **repetir
`prove_instrument` dentro de la ventana** (P-4). L4 acredita el método, no el
estado actual.

### 8.2 IV-5 completada sobre el nodo registrado (2026-12-19T11:37–11:39Z)

La lectura original de IV-5 (`L4a-iv5.txt`, ≈02:24Z, **previa** al registro) se
conserva sin cambios. Se repitió, solo lectura (`get/list/describe`), sobre el
nodo `mi-07ab148bcec2eab4d` ya registrado: **PASS**. Asociaciones (incluidas las
efectivas del nodo), ventanas de mantenimiento, Quick Setup, grupos y estado de
parches, sincronizaciones de datos, órdenes/sesiones/automatizaciones del nodo
y cumplimiento: todos `[]`; Default Host Management `$None`; nivel `standard`;
las 18 líneas base de parches son **gestionadas por AWS** (ninguna propia) y no
se aplican sin asociación, ventana u orden; la única regla EventBridge es la de
ECS; el rol `bakata-sbx-c8-ssm` tiene 0 políticas gestionadas. Tabla,
precisiones y evidencia (`iv5-20261219T1137Z\`, `SHA256SUMS`
`01f2feb3…c671`) en `docs/a12-4-readiness-and-t0.md` §3. **Debe repetirse antes
de `T_MASK` y nunca dentro de `[T_MASK, T_CLOSE]`**: el colector clasifica toda
llamada de gestión SSM como `unresolved` (`retry-classify-check.txt`). No cambia
ningún criterio de §6/§7.

## 9. Autorización de EJECUCIÓN de L4 (NO CONCEDIDA)

Cada sub-acto es un límite independiente, con su propio registro. Aprobar uno no
aprueba otro. Todas las casillas están **en blanco**.

| Sub-acto | Alcance cerrado | Excluye | Reversión | Decisión |
|---|---|---|---|---|
| `L4-a` Rol IAM | Crear `bakata-sbx-c8-ssm` con §1.2/§1.3 | Cualquier recurso o rol PROD; políticas gestionadas | V-4 | ☐ Autorizo ☐ No ☐ Con cambios |
| `L4-b` Activación y registro | §2 en `3.89.147.155` | Otros nodos, `SendCommand`, asociaciones | V-1…V-3 | ☐ Autorizo ☐ No ☐ Con cambios |
| `L4-c` Observabilidad | Trail dedicado al sandbox (Q-L4-1, §3.2, T-1…T-5) | Modificar cualquier trail existente | V-5 | ☐ Autorizo ☐ No ☐ Con cambios |
| `L4-d` Ensayo de enmascarado autónomo | §4 sin flujo del Host Agent, solo calibración | Contar como evidencia A-12; PROD | M-8, V-* | ☐ Autorizo ☐ No ☐ Con cambios |
| `L4-e` Retirada | §5 completa | — | n/a | ☐ Autorizo ☐ No ☐ Con cambios |

El enmascarado **dentro de A-12** es `ACT-A12-MASK-SBX` (AE-6a), con sus gates
propios (suplente, C8) que **L4 no levanta**.

Registro por sub-acto (en blanco): ID, autoriza/ejecuta/verifica, cuenta, región,
host, SHA y digest del insumo, intervalo UTC, rollback autorizado. Un silencio no
aprueba. Esta tabla no es una autorización.

## 10. Revisión crítica independiente del plan

### 10.1 Fallos de modo común

| # | Fallo | Efecto | Mitigación |
|---|---|---|---|
| MC-1 | Misma cuenta y mismo CloudTrail que PROD | Ruido del nodo PROD produce `unresolved` → falso FAIL; una exclusión mal escrita produce falso PASS | `excluded_nodes` con motivo; revisión de la lista antes de abrir; congelación de uso de SSM (S-9) |
| MC-2 | Instrumento ciego a eventos de datos | «Cero» vacuo en `ssmmessages` | Trail dedicado, cobertura demostrada y control positivo (§3.2–3.4) |
| MC-10 | Agente vivo pero invisible, o cobertura sin agente parado | Un evento provocado no prueba silencio del agente | Evidencia de estado del agente por tres vías en toda la ventana (§3.4 B) |
| MC-3 | Latencia o pérdida de CloudTrail | Falso PASS por eventos aún no entregados | `T_COUNT` ≥ `T_CLOSE` + 15 min, dos exportaciones; control positivo posterior |
| MC-4 | La misma persona configura, ejecuta y cuenta, con la misma raíz administrativa (RT-1/RT-5) | Independencia de herramienta, no de voluntad; un error de alcance no lo detecta nadie | Acta con verificador distinto cuando exista suplente; hasta entonces **declarado como límite** |
| MC-5 | El trust no distingue nodos | Cualquier activación con ese rol da identidad al nodo | `RegistrationLimit = 1`, caducidad corta, secreto, etiqueta; **no** se crean otras activaciones |
| MC-6 | Principales existentes con `ssm:SendCommand` sobre `*` | Un nodo nuevo queda direccionable por identidades ajenas | IV-4; registrar y, si procede, cerrar fuera de L4 |
| MC-7 | Nombre de unidad o procesos distintos del esperado (`snap`, binario lanzado a mano) | Enmascarar la unidad equivocada: el agente sigue activo | M-3 exige ausencia de procesos, no solo `masked` |
| MC-8 | Caducidad del sandbox con recursos registrados | Huérfanos en la cuenta | §5, V-1…V-5 por API antes del vencimiento |
| MC-9 | Reloj y `T_MASK` | Evento en vuelo justo en el límite | `T_MASK` solo tras verificar M-3/M-4; eventos con `eventTime` previo se anotan como frontera, no como fallo |

### 10.2 ¿Es L4 necesario para acreditar A-12?

- **Según el texto vigente, sí.** AE-6a exige parar y enmascarar el agente en el
  sandbox entre `T_MASK` y `T_CLOSE`; sin agente no hay nada que enmascarar ni
  restaurar, y A12-1 («SSM parado y enmascarado») no es ejecutable.
- **Evitable solo enmendando A-12**: p. ej. «sandbox sin agente SSM desde el
  inicio». El cero sería trivial y **no probaría** el procedimiento de enmascarar
  y restaurar (el que se aplicaría en PROD con RS-1, no recomendada) ni la
  validez del instrumento. Esa enmienda la decide el propietario; este documento
  no la propone como equivalente.
- **Si se adopta RS-0** (retirada funcional, `SendCommand` cerrado y medido), el
  enmascarado de PROD deja de ser necesario, pero A-12 sigue exigiendo la fila
  A12-1 mientras no se enmiende.

### 10.3 Qué evidencia no se obtiene sin ejecutar L4

| Evidencia | ¿Sin L4? |
|---|---|
| Aislamiento IAM del rol (simulación) | Parcial: solo diseño y simulación, rol aún inexistente |
| Cero eventos con agente real parado > 900 s | **No** |
| Control positivo del instrumento con un nodo del sandbox | **No** |
| Calibración parcial con el latido del nodo PROD (solo lectura) | **Sí**, para `ssm.amazonaws.com`; no cubre `ssmmessages` |
| `mi-…` del sandbox para el fichero de alcance | **No** |
| Comportamiento del agente en Ubuntu/nano: unidad, procesos, tiempo de reconexión | **No** |
| Restauración (`Online`, tiempo) | **No** |
| Visibilidad de eventos de datos | **No** (requiere trail dedicado y agente vivo) |

### 10.4 Pruebas offline sin L4

El clasificador, el comparador, la cobertura, el lector del trail, la evidencia
de agente detenido y el aislamiento IAM tienen pruebas offline en
`scripts/test_bci_host_agent_a12.py`, incluidas las negativas contra falsos PASS
(agente activo sin eventos visibles; trail sin cobertura; sello alterado; objeto
del trail manipulado). Lo que ninguna prueba offline puede cubrir es qué eventos
produce el servicio real, su identidad en `RequestManagedInstanceRoleToken` y su
latencia: eso solo lo resuelve el ensayo L4-d.

### 10.5 Límite de esta revisión

La revisión crítica la realiza el **mismo agente que redactó el plan**: encuentra
fallos de diseño, pero no sustituye la revisión independiente del runbook §3.6 ni
elimina el sesgo de autoría. Debe repetirse por quien no lo redactó antes de
cualquier ejecución.

### 10.6 Decisiones y comprobaciones previas

| ID | Qué | Quién |
|---|---|---|
| Q-L4-1 | Trail dedicado al sandbox, sin tocar el existente | **Resuelta por el propietario** (propuesta en §3.2; ejecución no concedida) |
| Q-L4-2 | A-12 íntegro, sin retirar el enmascarado SSM | **Resuelta por el propietario** |
| Q-L4-3 | Verificación de solo lectura (nivel `standard`, 1 instancia, ningún trail; §3.1) | **Resuelta**; coste de SSM no verificado |
| Q-L4-4 | Mecanismo y hora de la caducidad del sandbox y plan de V-1…V-5 antes de ella | Operador |
| P-1 | Lectura: `describe-trails` y `get-event-selectors` | **Hecha** (§3.1): sin trails |
| P-2 | Revisión independiente del plan | Persona distinta del autor |

## 11. Qué NO hace este documento

No crea roles, activaciones, trails ni instancias; no registra ni enmascara
agentes; no toca PROD; no declara C8 ni A-12 acreditados; no concede ninguna
autorización de ejecución; no sustituye el Full CI del SHA exacto ni la revisión
independiente.

## 12. Fuentes

`docs/broker-unit-and-a12-window.md` (§2.4.A, §2.5, §2.6, §2.9, §4.1);
`docs/c8-pending-authorizations-dossier.md` (§4);
`infra/host-agent/host_agent_a12.py` (`Instrument`, `AgentState`, `Collector.prove_instrument`, `Scope.classify`);
`scripts/test_bci_host_agent_a12.py`;
AWS Systems Manager: «Logging AWS Systems Manager API calls with AWS CloudTrail»
(eventos de datos `ssmmessages` y `RequestManagedInstanceRoleToken`, no incluidos
en el historial de eventos) y «Reference: ec2messages, ssmmessages, and other API
operations» (latido `UpdateInstanceInformation` cada 5 min). Contenido AWS leído
el 2026-12-18; no re-verificado contra la cuenta.
