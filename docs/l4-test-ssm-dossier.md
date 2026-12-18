# L4 — SSM de pruebas en el sandbox: expediente mínimo y revisión independiente

Estado: **preparación documental. No autoriza ni ejecuta nada; la ejecución de L4
NO está concedida (§9).** No declara C8 acreditado ni ratifica `C8-AMD-1`, DS u OD.
Sin AWS, SSM, BAB ni BBR en la elaboración de este documento.
Fecha: 2026-12-18. Cuenta `765761474007`, región `us-east-1`.
Sandbox: `bakata-sbx-c8-sandbox`, Lightsail nano, `3.89.147.155`, sin rol SSM,
**caduca 2026-12-19T19:41Z**.
Acto del expediente único: `ACT-SSM-TEST` (`docs/c8-pending-authorizations-dossier.md` §4).

**Objetivo medible:** durante A-12, con el agente SSM del sandbox parado y
enmascarado **más de 900 s**, obtener **cero eventos SSM atribuibles** en CloudTrail
(criterio A12-6, `docs/broker-unit-and-a12-window.md` §2.6).

## 0. Hallazgos de la revisión (resumen; detalle en §10)

1. **El instrumento actual no ve el tráfico `ssmmessages`.** El colector
   `infra/host-agent/host_agent_a12.py` consulta `cloudtrail lookup-events`
   (`:60`, `:139-140`), que solo devuelve eventos de **gestión**. Según AWS,
   `CreateControlChannel`/`OpenControlChannel` (`ssmmessages`) y
   `RequestManagedInstanceRoleToken` son **eventos de datos**: no se registran por
   defecto y no aparecen en el historial de eventos. Un «0» en
   `ssmmessages.amazonaws.com` sería **vacuo** aunque el agente estuviera activo.
2. **Hace falta un control positivo.** Sin demostrar que el mismo colector ve
   eventos con el agente vivo, «cero» no distingue «agente callado» de
   «instrumento ciego».
3. **L4 es necesario para A-12 tal como está escrito** (AE-6a exige parar y
   enmascarar un agente), pero **evitable solo enmendando A-12**, decisión que no
   corresponde a este documento (§10.2).
4. **Fallos de modo común** relevantes: misma cuenta y mismo CloudTrail que PROD,
   misma persona que configura, ejecuta y cuenta, y huérfanos si el sandbox caduca
   registrado (§10.1).
5. Esta revisión la hace **el mismo autor**: cumple como revisión crítica, **no**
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

### 1.3 Política inline propuesta (mínimo a validar en el ensayo)

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Sid": "AgentRuntime", "Effect": "Allow",
     "Action": ["ssm:UpdateInstanceInformation",
                "ssmmessages:CreateControlChannel", "ssmmessages:CreateDataChannel",
                "ssmmessages:OpenControlChannel", "ssmmessages:OpenDataChannel"],
     "Resource": "*"},
    {"Sid": "DenyEverythingElseSensitive", "Effect": "Deny",
     "Action": ["sts:*", "iam:*", "s3:*", "kms:*", "secretsmanager:*",
                "lightsail:*", "ssm:SendCommand", "ssm:StartSession",
                "ssm:GetParameter*", "ec2:*"],
     "Resource": "*"}
  ]
}
```

`Resource: "*"` en `AgentRuntime` es inevitable (esas acciones no admiten
recurso por nodo). Si el agente solicita otra acción (p. ej. `ec2messages:*` o
`ssm:ListInstanceAssociations`) y recibe `AccessDenied`, **el denegado es en sí un
evento SSM atribuible**; por eso el conjunto mínimo se fija **empíricamente en el
ensayo previo a `T_MASK`** y se congela antes de abrir la ventana. Ninguna acción
añadida puede alcanzar PROD.

### 1.4 Verificación (solo lectura, sin mutar)

| # | Comprobación | PASS |
|---|---|---|
| IV-1 | `iam get-role`, `get-role-policy`, `list-attached-role-policies` | Trust y política = §1.2/§1.3; cero políticas gestionadas adjuntas |
| IV-2 | `iam simulate-principal-policy` contra `sts:AssumeRole` sobre `BakataProdSSMRole`, `s3:GetObject` sobre ambos buckets, `ssm:SendCommand` sobre el nodo PROD `mi-00a0a0f9c8820db5c` | `explicitDeny` o `implicitDeny` en todas |
| IV-3 | Digest de trust y políticas de `BakataProdSSMRole` y del nodo PROD (`describe-instance-information`) **antes y después** | Idénticos |
| IV-4 | Revisar qué principales existentes pueden hacer `ssm:SendCommand` sobre `*` (`simulate-principal-policy` sobre el ARN del nodo sandbox, solo lectura) | Lista conocida; cualquiera que lo permita se registra como riesgo en §10.1 |

## 2. Registro del agente en la instancia del sandbox

### 2.1 Identidad verificable

El sandbox es Lightsail (no EC2): se registra con **activación híbrida**; el nodo
es un `mi-…` de tipo `ManagedInstance`.

| ID | Control |
|---|---|
| R-1 | Activación creada con `IamRole = bakata-sbx-c8-ssm`, `RegistrationLimit = 1`, caducidad ≤ 30 min y etiqueta `bakata:env=sandbox` |
| R-2 | El código de activación es **secreto**: se entrega por entrada estándar y **no** se guarda en Git, en historial de shell ni en logs; solo se registra el `ActivationId` |
| R-3 | Agente instalado como `.deb` (unidad `amazon-ssm-agent.service`, la que usa el runbook); se registra la URL de origen y el SHA-256 del paquete (valor a fijar; no verificado aquí) |
| R-4 | Verificación del nodo: `describe-instance-information` → `ResourceType = ManagedInstance`, `IPAddress = 3.89.147.155`, `ActivationId` coincidente, `PingStatus = Online`, etiqueta de entorno; `RegistrationLimit` consumido 1/1 |
| R-5 | Sin credenciales de PROD en el host: `! -e /root/.aws`, sin variables `AWS_*`, sin SSO, sin IMDS (Lightsail no ofrece rol de instancia); la única identidad AWS del agente es la sesión de `bakata-sbx-c8-ssm` |
| R-6 | El `mi-…` obtenido se escribe en el fichero de alcance `bakata-a12-scope-v1` (`sandbox_node`) y el nodo PROD en `excluded_nodes` con su registro de exclusión |

### 2.2 Qué no hace el registro

No concede `SendCommand` desde ninguna identidad de Control ni de PROD; no crea
asociaciones, inventario ni parches; no instala nada más que el agente.

## 3. Observabilidad

### 3.1 Cómo se filtra «por instancia o recurso del sandbox»

`lookup-events` admite **un solo** atributo por llamada. El colector consulta por
`EventSource` (`ssm.amazonaws.com`, `ssmmessages.amazonaws.com`) y **clasifica en
cliente** cada evento como `attributable`, `excluded` o `unresolved`
(`host_agent_a12.py:173-211`):

- `attributable`: lo emite uno de los roles del agente o menciona el `mi-…` del sandbox;
- `excluded`: menciona un nodo de `excluded_nodes` (p. ej. el nodo PROD, con motivo);
- `unresolved`: no se puede atribuir.

El criterio de cero es `attributable == 0` **y** `unresolved == 0` en ambas
fuentes, con paginación agotada y **dos exportaciones consecutivas idénticas**
(`:378`). Para el sandbox, `agent_roles` del fichero de alcance debe incluir
`bakata-sbx-c8-ssm` además de los roles `…SbxC8` del Host Agent. Como segundo
camino independiente se repiten las consultas por `ResourceName = <mi-…>` y por
el nombre de sesión del rol.

### 3.2 Decisión Q-L4-1 sobre eventos de datos (pendiente del propietario)

| Opción | Efecto | Coste |
|---|---|---|
| **A** Solo gestión (estado actual) | Mide `ssm.amazonaws.com` (p. ej. el latido `UpdateInstanceInformation`, cada 5 min según AWS). `ssmmessages` queda **sin medir**; A12-6 no puede declararse cumplido en esa fuente | Ninguno |
| **B** Trail dedicado del sandbox con selectores de eventos de datos para `AWS::SSMMessages::ControlChannel` y `AWS::SSM::ManagedNode` | Hace medible `ssmmessages` y `RequestManagedInstanceRoleToken`; exige un colector que lea el trail (no `lookup-events`) | Recurso nuevo: trail y destino de almacenamiento; tarifa de eventos de datos **a confirmar**; el filtro por ARN de recurso **no está verificado** |
| **C** Modificar el trail existente de la cuenta | **No recomendada**: toca la configuración compartida con PROD | — |

Recomendación: **B**, tras lectura previa (`describe-trails`, `get-event-selectors`)
que confirme si la cuenta ya registra esos eventos de datos. Mientras no se
decida, la medición de `ssmmessages` es **no concluyente**.

### 3.3 Exportación de evidencia

| Artefacto | Destino | Regla |
|---|---|---|
| JSON del colector (dos exportaciones), páginas y `chain_sha256` | Expediente privado **fuera de Git** en el equipo del propietario | Hash registrado en el acta; **nunca solo en la instancia** (se pierde al caducar) |
| Marcas `T_OPEN`, `T_MASK`, `T_FLOW`, `T_CLOSE`, `T_RESTORE`, `T_COUNT` | Mismo expediente | Persistidas **antes** de reponer SSM |
| Salida de `describe-instance-information` en cada hito | Mismo expediente | Sin código de activación |

### 3.4 Control positivo (obligatorio)

Antes de `T_MASK`, con el agente vivo, el **mismo colector** y el mismo alcance
deben devolver ≥ 2 eventos `attributable` en `ssm.amazonaws.com` para la ventana
de los 15 min previos (latido cada 5 min). Si devuelve 0, el instrumento es
inválido: **STOP**, no hay medición.
Tras `T_RESTORE` debe reaparecer ≥ 1 latido atribuible: demuestra que el
instrumento seguía funcionando al cierre.

## 4. Enmascarar o parar el agente más de 900 s, y restaurar

Se ejecuta **solo en el sandbox** y, dentro de A-12, es el acto `ACT-A12-MASK-SBX`
(AE-6a); L4 no lo concede (§9).

| Paso | Acción | Verificación |
|---|---|---|
| M-1 | Registrar `T_OPEN` y estado: `is-active`, `is-enabled`, `pgrep -a ssm`, reloj `chronyc tracking` ≤ 5 s | Marca persistida |
| M-2 | Control positivo (§3.4) | ≥ 2 latidos atribuibles |
| M-3 | `systemctl stop amazon-ssm-agent`; `systemctl mask amazon-ssm-agent` | `inactive` + `masked`; **ningún** proceso `amazon-ssm-agent`, `ssm-agent-worker` ni `ssm-session-worker` |
| M-4 | Retirar y sellar las credenciales SSM de disco (A12-2) | `! -r` en verde |
| M-5 | `T_MASK` = instante en que M-3 y M-4 verifican; persistir | Marca anterior a cualquier espera |
| M-6 | Esperar `T_MASK + 901 s` como mínimo (referencia 1171 s) | `T_FLOW − T_MASK > 900` |
| M-7 | `T_CLOSE`; persistir marca **antes** de reponer | `is-active` = inactive hasta aquí |
| M-8 | Restauración: `systemctl unmask amazon-ssm-agent`; `systemctl start amazon-ssm-agent`; reponer credenciales; `T_RESTORE` | `PingStatus = Online`; latido atribuible posterior |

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
| V-5 | Si hubo trail dedicado (opción B): detener y borrar trail y destino sandbox | `describe-trails` sin él |
| V-6 | Verificar PROD sin cambios (IV-3) | Digests idénticos |

**Huérfanos:** si el sandbox caduca con el agente registrado, el registro, la
activación y el rol **quedan en la cuenta**. V-1, V-2, V-4 y V-5 se hacen por API
y **no dependen del host**; se programan **antes** de la caducidad y se verifican
después.

## 6. Criterios PASS / FAIL

| ID | Condición | PASS | FAIL |
|---|---|---|---|
| L4-1 | Aislamiento IAM | IV-1…IV-4 conformes; rol sin acceso a PROD | Cualquier `allowed` sobre recurso PROD; política gestionada adjunta |
| L4-2 | Registro | R-1…R-6 conformes; 1/1 registro | Nodo no identificable, segundo registro, credencial PROD hallada |
| L4-3 | Instrumento válido | Control positivo ≥ 2 antes y ≥ 1 después; decisión Q-L4-1 tomada | Control positivo = 0, o Q-L4-1 sin decidir y `ssmmessages` declarado cumplido |
| L4-4 | Enmascarado | `inactive` + `masked`, sin procesos, credenciales selladas, > 900 s | Reactivación, proceso residual, espera ≤ 900 s |
| L4-5 | Cero eventos | `attributable = 0` y `unresolved = 0`, ambas fuentes, páginas completas, dos exportaciones idénticas | Algún evento atribuible o no resuelto; página fallida; exportaciones distintas |
| L4-6 | Restauración | `Online` y latido posterior; tiempo medido | Sin latido tras `T_RESTORE` |
| L4-7 | Reversión | V-1…V-6 verificados | Recurso sandbox residual o PROD alterado |

Resultado global: **PASS solo si L4-1…L4-7 son PASS.** L4-3 con
`ssmmessages` sin medir produce, como máximo, **PASS parcial declarado**, nunca
PASS pleno de A12-6.

## 7. Criterios STOP

| # | STOP |
|---|---|
| S-1 | Cualquier evento, error o referencia que implique el nodo PROD, `BakataProdSSMRole` o un recurso PROD |
| S-2 | Los digests PROD (IV-3) cambian |
| S-3 | Control positivo = 0 (instrumento ciego) |
| S-4 | El código de activación aparece en un log, historial o ruta persistente |
| S-5 | `RegistrationLimit` superado o segundo nodo registrado |
| S-6 | `unresolved > 0` por ruido de otros nodos que no se puede excluir con motivo |
| S-7 | Skew de reloj > 5 s |
| S-8 | Margen hasta la caducidad insuficiente: quedan menos de 90 min tras `T_COUNT` para la reversión |
| S-9 | Cualquier uso de SSM por operadores durante `[T_MASK, T_CLOSE]` |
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

## 9. Autorización de EJECUCIÓN de L4 (NO CONCEDIDA)

Cada sub-acto es un límite independiente, con su propio registro. Aprobar uno no
aprueba otro. Todas las casillas están **en blanco**.

| Sub-acto | Alcance cerrado | Excluye | Reversión | Decisión |
|---|---|---|---|---|
| `L4-a` Rol IAM | Crear `bakata-sbx-c8-ssm` con §1.2/§1.3 | Cualquier recurso o rol PROD; políticas gestionadas | V-4 | ☐ Autorizo ☐ No ☐ Con cambios |
| `L4-b` Activación y registro | §2 en `3.89.147.155` | Otros nodos, `SendCommand`, asociaciones | V-1…V-3 | ☐ Autorizo ☐ No ☐ Con cambios |
| `L4-c` Observabilidad | Opción A (sin cambios) u opción B (trail dedicado); Q-L4-1 | Modificar el trail existente (opción C) | V-5 | ☐ A ☐ B ☐ No |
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
| MC-2 | Instrumento ciego a eventos de datos | «Cero» vacuo en `ssmmessages` | Q-L4-1 y control positivo (§3) |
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

El clasificador y el comparador del colector tienen pruebas offline en el
repositorio; no se han re-ejecutado para este documento. Lo que ninguna prueba
offline puede cubrir es qué eventos produce el servicio real y con qué latencia.

### 10.5 Límite de esta revisión

La revisión crítica la realiza el **mismo agente que redactó el plan**: encuentra
fallos de diseño, pero no sustituye la revisión independiente del runbook §3.6 ni
elimina el sesgo de autoría. Debe repetirse por quien no lo redactó antes de
cualquier ejecución.

### 10.6 Decisiones y comprobaciones previas

| ID | Qué | Quién |
|---|---|---|
| Q-L4-1 | Opción A, B o C para eventos de datos | Propietario |
| Q-L4-2 | ¿Se enmienda A-12 para evitar L4? (§10.2) | Propietario |
| Q-L4-3 | Confirmar el nivel de instancias gestionadas de SSM de la cuenta y su coste (no verificado) | Propietario |
| Q-L4-4 | Mecanismo y hora de la caducidad del sandbox y plan de V-1…V-5 antes de ella | Operador |
| P-1 | Lectura: `describe-trails` y `get-event-selectors` | Operador, solo lectura |
| P-2 | Revisión independiente del plan | Persona distinta del autor |

## 11. Qué NO hace este documento

No crea roles, activaciones, trails ni instancias; no registra ni enmascara
agentes; no toca PROD; no declara C8 ni A-12 acreditados; no concede ninguna
autorización de ejecución; no sustituye el Full CI del SHA exacto ni la revisión
independiente.

## 12. Fuentes

`docs/broker-unit-and-a12-window.md` (§2.4.A, §2.5, §2.6, §2.9, §4.1);
`docs/c8-pending-authorizations-dossier.md` (§4);
`infra/host-agent/host_agent_a12.py` (`:60`, `:139-140`, `:173-211`, `:378`);
AWS Systems Manager: «Logging AWS Systems Manager API calls with AWS CloudTrail»
(eventos de datos `ssmmessages` y `RequestManagedInstanceRoleToken`, no incluidos
en el historial de eventos) y «Reference: ec2messages, ssmmessages, and other API
operations» (latido `UpdateInstanceInformation` cada 5 min). Contenido AWS leído
el 2026-12-18; no re-verificado contra la cuenta.
